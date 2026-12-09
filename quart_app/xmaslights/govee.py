"""Per-bulb frames for the Govee H702A string over the LAN API.

Control messages go to UDP port 4003 as {"msg": {"cmd": ..., "data": ...}}
with no reply. Per-bulb colour uses the undocumented ptReal command, whose
data is a list of base64 20-byte packets:
  33 05 15 01 R G B 00 00 00 00 00 mask_lo mask_hi, zero-padded to 19 bytes,
  then the XOR of those 19 bytes.
Bit n of the mask selects bulb n+1, so one packet sets one colour on any
set of bulbs. Confirmed on this string in stage 0b (colour order right,
smooth at 10 fps with 2 messages a frame, i.e. 20 messages/s; faster
failed). A firmware update could break it.
"""
import asyncio
import base64
import json
import time

GOVEE_PORT = 4003
REPLY_PORT = 4002  # the string answers devStatus to this port on the sender
MAX_BULBS = 16  # mask is 16 bits wide


def build_govee_packet(bulbs, rgb) -> bytes:
    """20-byte ptReal packet setting `rgb` on the 0-based bulb indices given."""
    mask = 0
    for index in bulbs:
        if not 0 <= index < MAX_BULBS:
            raise ValueError(f"bulb index {index} out of range")
        mask |= 1 << index
    r, g, b = rgb
    body = bytes([0x33, 0x05, 0x15, 0x01, r, g, b, 0, 0, 0, 0, 0, mask & 0xFF, mask >> 8])
    body = body.ljust(19, b"\x00")
    checksum = 0
    for byte in body:
        checksum ^= byte
    return body + bytes([checksum])


def message(cmd: str, data: dict) -> bytes:
    return json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()


def pt_real(packets) -> bytes:
    return message("ptReal", {"command": [base64.b64encode(p).decode() for p in packets]})


def uniform_colour(frame: bytes, bulb_count: int):
    """The one colour every bulb has in this frame, or None if they differ."""
    first = tuple(frame[0:3])
    for index in range(1, bulb_count):
        if tuple(frame[3 * index:3 * index + 3]) != first:
            return None
    return first


class GoveeSender:
    """Sends frames to the Govee string. `transport` is anything with
    sendto(bytes), e.g. an asyncio datagram transport connected to it.

    The sender remembers what it last sent to each bulb and only sends
    bulbs that differ, one ptReal message per colour. combine=True puts
    several colours in one message; on this H702A that left stray bulbs
    lit (govee_proof.py --step bounce --combine), so leave it off. When every
    bulb is the same (non-black) colour, one documented colorwc message is
    sent instead.

    The string drops messages sent in a burst: a 15-colour rainbow frame
    sent at once showed only its first few colours. So at most max_burst
    messages go per frame; bulbs that didn't fit stay pending and go in
    the next frames, the longest-waiting first, so every bulb gets a turn.
    show() returns how long to wait before the next frame (messages sent /
    max_msgs_per_sec; 0 means no limit), and ready_at is when the next
    message may go, so a new pattern doesn't start inside that wait.

    UDP has no acknowledgement, so every resend_every seconds all bulbs
    are marked unknown and sent again (one message for a blackout). 0
    turns that off."""

    MAX_PACKETS_PER_MESSAGE = 12  # other Govee lights dropped 24, took 18

    def __init__(self, transport, bulb_count: int, combine: bool = False,
                 max_msgs_per_sec: float = 20, resend_every: float = 2.0,
                 max_burst: int = 2, clock=time.monotonic):
        if not 1 <= bulb_count <= MAX_BULBS:
            raise ValueError(f"bulb_count must be 1-{MAX_BULBS}")
        self.transport = transport
        self.bulb_count = bulb_count
        self.combine = combine
        self.max_msgs_per_sec = max_msgs_per_sec
        self.resend_every = resend_every
        self.max_burst = max(1, max_burst)
        self.clock = clock
        self.state = None  # per bulb: colour last sent, or None if unknown
        self.sent_at = [0.0] * bulb_count
        self.full_sent_at = None
        self.ready_at = 0.0

    def _hold(self, sent, now) -> float:
        hold = sent / self.max_msgs_per_sec if self.max_msgs_per_sec else 0.0
        self.ready_at = now + hold
        return hold

    def _send(self, payload):
        self.transport.sendto(payload)

    def show(self, frame: bytes) -> float:
        """Send what differs (within the burst limit); return the seconds to
        hold off the next frame."""
        now = self.clock()
        sent = 0
        if self.state is None:
            self._send(message("turn", {"value": 1}))
            sent += 1
            self.state = [None] * self.bulb_count
            self.full_sent_at = now
        elif self.resend_every and now - self.full_sent_at >= self.resend_every:
            self.state = [None] * self.bulb_count
            self.full_sent_at = now
        target = [tuple(frame[3 * i:3 * i + 3]) for i in range(self.bulb_count)]
        changed = [i for i in range(self.bulb_count) if self.state[i] != target[i]]
        if not changed:
            return self._hold(sent, now)

        colour = uniform_colour(frame, self.bulb_count)
        if colour is not None and colour != (0, 0, 0):
            # Every bulb the same colour: one documented colorwc message.
            r, g, b = colour
            self._send(message("colorwc", {"color": {"r": r, "g": g, "b": b},
                                           "colorTemInKelvin": 0}))
            self.state = [colour] * self.bulb_count
            self.sent_at = [now] * self.bulb_count
            return self._hold(sent + 1, now)

        groups = {}
        for i in changed:
            groups.setdefault(target[i], []).append(i)
        # Longest-waiting bulbs first; colour order only breaks ties.
        order = sorted(groups.items(), key=lambda g: (min(self.sent_at[i] for i in g[1]), g[0]))
        if self.combine:
            batch = order[:self.MAX_PACKETS_PER_MESSAGE]
            self._send(pt_real([build_govee_packet(bulbs, rgb) for rgb, bulbs in batch]))
            sent += 1
        else:
            batch = order[:self.max_burst]
            for rgb, bulbs in batch:
                self._send(pt_real([build_govee_packet(bulbs, rgb)]))
                sent += 1
        for rgb, bulbs in batch:
            for i in bulbs:
                self.state[i] = rgb
                self.sent_at[i] = now
        return self._hold(sent, now)

    def stop(self, blackout: bool = True):
        """Set every bulb off (all of them, whatever was sent before)."""
        if blackout:
            black = build_govee_packet(range(self.bulb_count), (0, 0, 0))
            self._send(pt_real([black]))
            self._hold(1, self.clock())
        self.state = None


class _ReplyProtocol(asyncio.DatagramProtocol):
    def __init__(self, host, loop):
        self.host = host
        self.reply = loop.create_future()

    def datagram_received(self, data, addr):
        if addr[0] == self.host and not self.reply.done():
            self.reply.set_result(data)


def parse_status(data: bytes) -> dict:
    """The data of a devStatus reply, or {} if it isn't one we understand.
    The reply is untrusted: only its shape is checked, nothing is run."""
    try:
        msg = json.loads(data).get("msg")
    except (ValueError, AttributeError):
        return {}
    if isinstance(msg, dict) and msg.get("cmd") == "devStatus" and isinstance(msg.get("data"), dict):
        return msg["data"]
    return {}


async def query_status(host, port=GOVEE_PORT, reply_port=REPLY_PORT, timeout=2.0):
    """Ask the string for its status. Returns the reply's data ({} if it
    answered with something unexpected), or None if it didn't answer in
    `timeout` seconds, which usually means LAN Control is off in the Govee
    app or the address is wrong. Raises OSError if reply_port can't be
    bound (e.g. another program, such as Home Assistant's Govee
    integration, is listening on it)."""
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        lambda: _ReplyProtocol(host, loop), local_addr=("0.0.0.0", reply_port)
    )
    try:
        transport.sendto(message("devStatus", {}), (host, port))
        return parse_status(await asyncio.wait_for(protocol.reply, timeout))
    except asyncio.TimeoutError:
        return None
    finally:
        transport.close()
