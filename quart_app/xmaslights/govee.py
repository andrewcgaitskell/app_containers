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
import base64
import json

GOVEE_PORT = 4003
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


class GoveeSender:
    """Sends frames to the Govee string. `transport` is anything with
    sendto(bytes), e.g. an asyncio datagram transport connected to it.

    Only changed bulbs are sent, one ptReal message per colour, or all in
    one message with combine=True (untested on the device so far).

    The string copes with about max_msgs_per_sec messages a second, so
    show() returns how long to wait before the next frame: messages sent /
    max_msgs_per_sec. A chase (2 messages) keeps 10 fps; a rainbow (up to
    15 colours) slows to 1-2 fps. 0 means no limit."""

    def __init__(self, transport, bulb_count: int, combine: bool = False,
                 max_msgs_per_sec: float = 20):
        if not 1 <= bulb_count <= MAX_BULBS:
            raise ValueError(f"bulb_count must be 1-{MAX_BULBS}")
        self.transport = transport
        self.bulb_count = bulb_count
        self.combine = combine
        self.max_msgs_per_sec = max_msgs_per_sec
        self.last = None

    def show(self, frame: bytes) -> float:
        """Send the changes; return the seconds to hold off the next frame."""
        sent = 0
        if self.last is None:
            self.transport.sendto(message("turn", {"value": 1}))
            sent += 1
        packets = [
            build_govee_packet(bulbs, rgb)
            for rgb, bulbs in changed_groups(self.last, frame, self.bulb_count)
        ]
        if packets and self.combine:
            self.transport.sendto(pt_real(packets))
            sent += 1
        else:
            for packet in packets:
                self.transport.sendto(pt_real([packet]))
                sent += 1
        self.last = bytes(frame[:3 * self.bulb_count])
        return sent / self.max_msgs_per_sec if self.max_msgs_per_sec else 0.0

    def stop(self, blackout: bool = True):
        """Set every bulb off (all of them, whatever was sent before)."""
        if blackout:
            black = build_govee_packet(range(self.bulb_count), (0, 0, 0))
            self.transport.sendto(pt_real([black]))
        self.last = None
