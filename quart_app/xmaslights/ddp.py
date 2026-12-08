"""DDP frames for the WLED tree controller.

DDP header (10 bytes, big-endian), as WLED sends and receives it:
  0     flags: version 1 (0x40), plus push (0x01) on a frame's last packet
  1     sequence number, 1-15 (0 means unused)
  2     data type: 0x0B = RGB, 8 bits per channel
  3     destination id: 1 = the default output
  4-7   data offset in bytes
  8-9   data length in bytes
WLED takes at most 1440 data bytes (480 RGB pixels) per packet, so longer
frames are split, with push only on the last packet.
"""
import struct

DDP_PORT = 4048
DDP_VERSION_1 = 0x40
DDP_PUSH = 0x01
DDP_TYPE_RGB24 = 0x0B
DDP_ID_DEFAULT = 1
MAX_DATA = 1440


def build_ddp_packets(pixels: bytes, seq: int) -> list:
    """Split one frame of RGB bytes into DDP packets; push on the last."""
    if len(pixels) % 3:
        raise ValueError("pixel data must be whole RGB triples")
    packets = []
    for offset in range(0, max(len(pixels), 1), MAX_DATA):
        chunk = pixels[offset:offset + MAX_DATA]
        last = offset + MAX_DATA >= len(pixels)
        flags = DDP_VERSION_1 | (DDP_PUSH if last else 0)
        header = struct.pack(
            ">BBBBIH", flags, seq & 0x0F, DDP_TYPE_RGB24, DDP_ID_DEFAULT, offset, len(chunk)
        )
        packets.append(header + chunk)
    return packets


class DdpSender:
    """Sends frames to WLED. `transport` is anything with sendto(bytes),
    e.g. an asyncio datagram transport connected to the controller."""

    def __init__(self, transport, pixel_count: int):
        self.transport = transport
        self.pixel_count = pixel_count
        self.seq = 0

    def show(self, frame: bytes) -> float:
        """Send one frame; returns 0 (WLED needs no hold-off between frames)."""
        self.seq = self.seq % 15 + 1  # 1..15, never 0
        for packet in build_ddp_packets(frame, self.seq):
            self.transport.sendto(packet)
        return 0.0

    def stop(self, blackout: bool = True):
        """Blackout, or just stop sending and let WLED return to its own
        effect after its realtime timeout."""
        if blackout:
            self.show(bytes(3 * self.pixel_count))
