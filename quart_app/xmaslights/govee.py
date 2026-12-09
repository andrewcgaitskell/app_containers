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


def changed_groups(previous, frame: bytes, bulb_count: int) -> list:
    """Bulbs whose colour changed since `previous` (None: all of them),
    grouped by new colour: [((r, g, b), [index, ...]), ...], sorted."""
    groups = {}
    for index in range(bulb_count):
        rgb = tuple(frame[3 * index:3 * index + 3])
        if previous is None or tuple(previous[3 * index:3 * index + 3]) != rgb:
            groups.setdefault(rgb, []).append(index)
    return sorted(groups.items())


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

    Only changed bulbs are sent, one ptReal message per colour, or all in
    one message with combine=True (untested on the device so far). When
    every bulb is the same (non-black) colour, one documented colorwc
    message is sent instead: on this string it renders mixed colours like
    turquoise and purple correctly, which ptReal didn't seem to.

    The string copes with about max_msgs_per_sec messages a second, so
    show() returns how long to wait before the next frame: messages sent /
    max_msgs_per_sec. A chase (2 messages) keeps 10 fps; a rainbow (up to
    15 colours) slows to 1-2 fps. 0 means no limit. ready_at is when the
    next message may go, so a new pattern doesn't start inside the last
    frame's hold-off.

    UDP has no acknowledgement, so a lost message would otherwise never be
    repeated (the next frames are unchanged). Every resend_every seconds
    the whole frame is sent again, grouped by colour: one message for a
    blackout. 0 turns that off."""

    def __init__(self, transport, bulb_count: int, combine: bool = False,
                 max_msgs_per_sec: float = 20, resend_every: float = 2.0,
                 clock=time.monotonic):
        if not 1 <= bulb_count <= MAX_BULBS:
            raise ValueError(f"bulb_count must be 1-{MAX_BULBS}")
        self.transport = transport
        self.bulb_count = bulb_count
        self.combine = combine
        self.max_msgs_per_sec = max_msgs_per_sec
        self.resend_every = resend_every
        self.clock = clock
        self.last = None
        self.full_sent_at = None
        self.ready_at = 0.0

    def _hold(self, sent, now) -> float:
        hold = sent / self.max_msgs_per_sec if self.max_msgs_per_sec else 0.0
        self.ready_at = now + hold
        return hold

    def show(self, frame: bytes) -> float:
        """Send the changes (or everything, when a resend is due); return
        the seconds to hold off the next frame."""
        now = self.clock()
        sent = 0
        if self.last is None:
            self.transport.sendto(message("turn", {"value": 1}))
            sent += 1
        full = self.last is None or (
            self.resend_every and now - self.full_sent_at >= self.resend_every
        )
        if full:
            self.full_sent_at = now
        groups = changed_groups(None if full else self.last, frame, self.bulb_count)
        colour = uniform_colour(frame, self.bulb_count)
        if groups and colour is not None and colour != (0, 0, 0):
            # Every bulb the same colour: the documented colorwc renders
            # mixed colours (turquoise, purple) right; ptReal doesn't seem to.
            r, g, b = colour
            self.transport.sendto(
                message("colorwc", {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0})
            )
            sent += 1
            groups = []
        packets = [build_govee_packet(bulbs, rgb) for rgb, bulbs in groups]
        if packets and self.combine:
            self.transport.sendto(pt_real(packets))
            sent += 1
        else:
            for packet in packets:
                self.transport.sendto(pt_real([packet]))
                sent += 1
        self.last = bytes(frame[:3 * self.bulb_count])
        return self._hold(sent, now)

    def stop(self, blackout: bool = True):
        """Set every bulb off (all of them, whatever was sent before)."""
        if blackout:
            black = build_govee_packet(range(self.bulb_count), (0, 0, 0))
            self.transport.sendto(pt_real([black]))
            self._hold(1, self.clock())
        self.last = None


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
