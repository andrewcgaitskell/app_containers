#!/usr/bin/env python3
"""Stage 0 proof for issue #4: stream DDP frames to the WLED tree controller.

Standard library only, no app changes. Run it from anywhere on the home
Wi-Fi (the Pi as pi5ha, the Mac, or the jupyter container):

    python3 notes/xmaslights/ddp_proof.py <wled-ip>
    python3 notes/xmaslights/ddp_proof.py <wled-ip> --step chase --seconds 30
    python3 notes/xmaslights/ddp_proof.py <wled-ip> --dry-run   # print, don't send

Steps (default: all, in order):
  colours  whole string red, then green, then blue, 3 s each.
           If the colours come out wrong, fix WLED's colour order
           (Config > LED Preferences), not this script.
  markers  first pixel red, last pixel blue, and the first and last pixel
           of each 50-pixel string white. Count from the controller end.
           Checks the pixel count and that all 4 strings are joined.
  chase    an 8-pixel warm chase running along the chain.
Ctrl-C or the end of the run sends a blackout frame, then WLED returns to
its own effect after its realtime timeout.

WLED needs "Receive UDP realtime" on (Config > Sync Interfaces; it is by
default) and LED count 200 (Config > LED Preferences).

DDP header (10 bytes, big-endian), as WLED sends and receives it:
  0     flags: version 1 (0x40), plus push (0x01) on a frame's last packet
  1     sequence number, 1-15 (0 means unused)
  2     data type: 0x0B = RGB, 8 bits per channel
  3     destination id: 1 = the default output
  4-7   data offset in bytes
  8-9   data length in bytes
WLED takes at most 1440 data bytes (480 RGB pixels) per packet; 200 pixels
is 600 bytes, so one packet per frame. Longer chains are split here anyway.
"""

import argparse
import math
import socket
import struct
import time

DDP_PORT = 4048
DDP_VERSION_1 = 0x40
DDP_PUSH = 0x01
DDP_TYPE_RGB24 = 0x0B
DDP_ID_DEFAULT = 1
MAX_DATA = 1440

STRING_LENGTH = 50  # pixels per physical string

RED, GREEN, BLUE = (255, 0, 0), (0, 255, 0), (0, 0, 255)
WHITE, BLACK, WARM = (255, 255, 255), (0, 0, 0), (255, 140, 40)


def build_ddp_packets(pixels: bytes, seq: int) -> list:
    """Split one frame of RGB bytes into DDP packets; push on the last."""
    if len(pixels) % 3:
        raise ValueError("pixel data must be whole RGB triples")
    packets = []
    offsets = range(0, max(len(pixels), 1), MAX_DATA)
    for offset in offsets:
        chunk = pixels[offset:offset + MAX_DATA]
        last = offset + MAX_DATA >= len(pixels)
        flags = DDP_VERSION_1 | (DDP_PUSH if last else 0)
        header = struct.pack(
            ">BBBBIH", flags, seq & 0x0F, DDP_TYPE_RGB24, DDP_ID_DEFAULT, offset, len(chunk)
        )
        packets.append(header + chunk)
    return packets


def frame(colours) -> bytes:
    return bytes(channel for rgb in colours for channel in rgb)


def solid(n, rgb):
    return frame([rgb] * n)


def markers(n):
    pixels = [BLACK] * n
    for start in range(0, n, STRING_LENGTH):
        pixels[start] = WHITE
        pixels[min(start + STRING_LENGTH, n) - 1] = WHITE
    pixels[0] = RED
    pixels[-1] = BLUE
    return frame(pixels)


def chase(n, t, length=8, speed=1.5, colour=WARM):
    """speed is in pixels per frame at 30 fps, i.e. about 45 pixels/s."""
    head = int(t * speed * 30) % n
    lit = {(head - i) % n for i in range(length)}
    pixels = []
    for i in range(n):
        if i in lit:
            fade = 1 - ((head - i) % n) / length  # bright head, fading tail
            pixels.append(tuple(int(c * fade) for c in colour))
        else:
            pixels.append(BLACK)
    return frame(pixels)


class Sender:
    def __init__(self, host, port, dry_run):
        self.addr = (host, port)
        self.dry_run = dry_run
        self.seq = 0
        self.sock = None if dry_run else socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def show(self, pixels):
        self.seq = self.seq % 15 + 1
        for packet in build_ddp_packets(pixels, self.seq):
            if self.dry_run:
                print(f"{packet[:10].hex(' ')} | {len(packet) - 10} bytes")
            else:
                self.sock.sendto(packet, self.addr)


def run(sender, make_frame, seconds, fps, label):
    """Send frames from make_frame(t) for `seconds`, paced by a monotonic clock."""
    print(f"{label} ({seconds:g} s)")
    interval = 1 / fps
    start = time.monotonic()
    next_at = start
    while (t := time.monotonic() - start) < seconds:
        sender.show(make_frame(t))
        if sender.dry_run:
            return  # one frame is enough to check the header
        next_at += interval
        delay = next_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_at = time.monotonic()  # fell behind: don't try to catch up


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("host", help="WLED controller IP address")
    parser.add_argument("--port", type=int, default=DDP_PORT)
    parser.add_argument("--pixels", type=int, default=200)
    parser.add_argument("--fps", type=float, default=30)
    parser.add_argument("--step", choices=["all", "colours", "markers", "chase"], default="all")
    parser.add_argument("--seconds", type=float, default=None,
                        help="length of the markers/chase step (default 10/20)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print packet headers instead of sending")
    args = parser.parse_args()

    n = args.pixels
    sender = Sender(args.host, args.port, args.dry_run)
    steps = ["colours", "markers", "chase"] if args.step == "all" else [args.step]
    try:
        for step in steps:
            if step == "colours":
                for name, rgb in (("red", RED), ("green", GREEN), ("blue", BLUE)):
                    run(sender, lambda t, rgb=rgb: solid(n, rgb), 3, args.fps, f"all {name}")
            elif step == "markers":
                run(sender, lambda t: markers(n), args.seconds or 10, args.fps,
                    "markers: first red, last blue, string ends white")
            elif step == "chase":
                run(sender, lambda t: chase(n, t), args.seconds or 20, args.fps, "chase")
    except KeyboardInterrupt:
        print()
    finally:
        sender.show(solid(n, BLACK))
        print("blackout sent")


if __name__ == "__main__":
    main()
