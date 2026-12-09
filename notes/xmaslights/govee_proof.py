#!/usr/bin/env python3
"""Stage 0b proof for issue #4: per-bulb control of the Govee H702A string.

Standard library only, no app changes. Run it from anywhere on the home
Wi-Fi (the Pi as pi5ha, the Mac, or the jupyter container), with LAN
Control switched on for the device in the Govee app:

    python3 notes/xmaslights/govee_proof.py <govee-ip>
    python3 notes/xmaslights/govee_proof.py <govee-ip> --step bounce
    python3 notes/xmaslights/govee_proof.py <govee-ip> --dry-run   # print, don't send

Steps (default: whole, order, bounce):
  status  ask the device for its state (devStatus) and print the reply.
          Needs UDP port 4002 free locally; skipped with a warning if not
          (e.g. if Home Assistant's Govee integration holds it).
  whole   documented commands: turn on, brightness 100, then the whole
          string red, green, blue (colorwc), 2 s each.
  order   undocumented per-bulb ptReal: bulb 1 red, bulb 2 green, bulb 3
          blue, last bulb white, the rest off, for 10 s. Checks colour
          order, that each bulb is addressed, and which end is bulb 1.
  bounce  one bulb travels end to end and back, at shorter and shorter
          delays (0.5 s down to 0.033 s per step). Note the last delay
          that still looks smooth: that sets GOVEE_FPS.
  palette (only on request) mixed colours three ways, 2 s per colour:
          the whole string with the documented colorwc; the whole
          string with ptReal (every bulb the same colour, so it's easy
          to compare); then one colour per bulb with ptReal, held 20 s.
  compare (only on request) for each palette colour (or just --colour
          R,G,B): A = whole string with colorwc for 3 s, then B = the
          same colour with ptReal for 3 s, twice. Note for each colour
          whether B matches A, and if not what it looks like instead.
The run ends with every bulb set to off (ptReal black). Use the Govee app
or `--step whole` to bring the string back.

Protocol (UDP, JSON):
  control   to <ip>:4003, {"msg": {"cmd": ..., "data": ...}}, no reply
  status    devStatus to <ip>:4003, reply to our port 4002
  per bulb  {"msg": {"cmd": "ptReal", "data": {"command": [<base64>, ...]}}}
            each base64 string is a 20-byte packet:
            33 05 15 01 R G B 00 00 00 00 00 mask_lo mask_hi, zero-padded
            to 19 bytes, then the XOR of those 19 bytes. Bit n of the mask
            (mask_lo bits 0-7, mask_hi bits 8-14) selects bulb n+1.
            Undocumented: a firmware update could break it.
"""

import argparse
import base64
import json
import socket
import time

CONTROL_PORT = 4003
REPLY_PORT = 4002

RED, GREEN, BLUE = (255, 0, 0), (0, 255, 0), (0, 0, 255)
WHITE, BLACK, WARM = (255, 255, 255), (0, 0, 0), (255, 140, 40)

BOUNCE_DELAYS = [0.5, 0.3, 0.2, 0.15, 0.1, 0.067, 0.05, 0.033]


def build_govee_packet(bulbs, rgb) -> bytes:
    """20-byte ptReal packet setting `rgb` on the 1-based bulb numbers given."""
    mask = 0
    for bulb in bulbs:
        if not 1 <= bulb <= 16:
            raise ValueError(f"bulb {bulb} out of range")
        mask |= 1 << (bulb - 1)
    body = bytes([0x33, 0x05, 0x15, 0x01, *rgb, 0, 0, 0, 0, 0, mask & 0xFF, mask >> 8])
    body = body.ljust(19, b"\x00")
    checksum = 0
    for byte in body:
        checksum ^= byte
    return body + bytes([checksum])


def message(cmd, data) -> bytes:
    return json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()


def pt_real(packets) -> bytes:
    return message("ptReal", {"command": [base64.b64encode(p).decode() for p in packets]})


class Govee:
    def __init__(self, host, dry_run, combine):
        self.addr = (host, CONTROL_PORT)
        self.dry_run = dry_run
        self.combine = combine
        self.sock = None if dry_run else socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send(self, payload: bytes):
        if self.dry_run:
            print(f"  -> {payload.decode()}")
        else:
            self.sock.sendto(payload, self.addr)

    def set_bulbs(self, changes):
        """changes: list of (bulbs, rgb). One ptReal message per change,
        or all in one message with --combine."""
        packets = [build_govee_packet(bulbs, rgb) for bulbs, rgb in changes]
        if self.dry_run:
            for packet in packets:
                print(f"  ptReal {packet.hex(' ')}")
        if self.combine:
            self.send(pt_real(packets))
        else:
            for packet in packets:
                self.send(pt_real([packet]))


def step_status(govee, host):
    print("status: devStatus")
    if govee.dry_run:
        govee.send(message("devStatus", {}))
        return
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind(("", REPLY_PORT))
    except OSError as e:
        print(f"  skipped: can't listen on UDP {REPLY_PORT} ({e})")
        return
    listener.settimeout(3)
    govee.send(message("devStatus", {}))
    try:
        while True:
            data, (ip, _) = listener.recvfrom(4096)
            if ip == host:
                print(f"  reply: {data.decode(errors='replace')}")
                return
    except socket.timeout:
        print("  no reply in 3 s (is LAN Control on?)")
    finally:
        listener.close()


def step_whole(govee):
    print("whole: turn on, brightness 100")
    govee.send(message("turn", {"value": 1}))
    govee.send(message("brightness", {"value": 100}))
    for name, (r, g, b) in (("red", RED), ("green", GREEN), ("blue", BLUE)):
        print(f"whole: all {name} (2 s)")
        govee.send(message("colorwc", {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0}))
        if not govee.dry_run:
            time.sleep(2)


def step_order(govee, n):
    print(f"order: bulb 1 red, 2 green, 3 blue, {n} white, rest off (10 s)")
    govee.set_bulbs([
        (range(4, n), BLACK),
        ([1], RED),
        ([2], GREEN),
        ([3], BLUE),
        ([n], WHITE),
    ])
    if not govee.dry_run:
        time.sleep(10)


def step_bounce(govee, n, passes):
    path = list(range(1, n + 1)) + list(range(n - 1, 1, -1))  # 1..n..2, then repeats
    govee.set_bulbs([(range(1, n + 1), BLACK)])
    previous = None
    for delay in BOUNCE_DELAYS:
        print(f"bounce: {delay:.3f} s per step (~{1 / delay:.0f} fps), {passes} passes")
        for bulb in path * passes + [1]:
            changes = [([bulb], WARM)]
            if previous is not None and previous != bulb:
                changes.insert(0, ([previous], BLACK))
            govee.set_bulbs(changes)
            previous = bulb
            if govee.dry_run:
                return  # one step is enough to check the packets
            time.sleep(delay)


PALETTE = [
    ("red", (255, 0, 0)),
    ("orange", (255, 100, 0)),
    ("yellow", (255, 255, 0)),
    ("green", (0, 255, 0)),
    ("turquoise", (0, 255, 160)),
    ("cyan", (0, 255, 255)),
    ("blue", (0, 0, 255)),
    ("purple", (128, 0, 255)),
    ("magenta", (255, 0, 255)),
    ("pink", (255, 60, 120)),
    ("warm white", (255, 180, 110)),
]


def step_palette(govee, n):
    govee.send(message("turn", {"value": 1}))
    for name, (r, g, b) in PALETTE:
        print(f"palette, whole string (colorwc): {name} {r},{g},{b} (2 s)")
        govee.send(message("colorwc", {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0}))
        if not govee.dry_run:
            time.sleep(2)
    for name, rgb in PALETTE:
        print(f"palette, whole string (ptReal): {name} {rgb[0]},{rgb[1]},{rgb[2]} (2 s)")
        govee.set_bulbs([(range(1, n + 1), rgb)])
        if govee.dry_run:
            break  # one is enough to check the packet
        time.sleep(2)
    print("palette, one colour per bulb (ptReal), 20 s:")
    changes = []
    for bulb in range(1, n + 1):
        name, rgb = PALETTE[(bulb - 1) % len(PALETTE)]
        print(f"  bulb {bulb:2}: {name} {rgb[0]},{rgb[1]},{rgb[2]}")
        changes.append(([bulb], rgb))
    govee.set_bulbs(changes)
    if not govee.dry_run:
        time.sleep(20)


def step_compare(govee, n, colours):
    govee.send(message("turn", {"value": 1}))
    for name, (r, g, b) in colours:
        for round_ in (1, 2):
            print(f"{name} {r},{g},{b}  A colorwc (3 s)")
            govee.send(message("colorwc", {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0}))
            if not govee.dry_run:
                time.sleep(3)
            print(f"{name} {r},{g},{b}  B ptReal  (3 s)")
            govee.set_bulbs([(range(1, n + 1), (r, g, b))])
            if govee.dry_run:
                break
            time.sleep(3)


def parse_colour(text):
    try:
        r, g, b = (int(part) for part in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("colour must be R,G,B, e.g. 0,255,160") from None
    if not all(0 <= c <= 255 for c in (r, g, b)):
        raise argparse.ArgumentTypeError("each value must be 0-255")
    return (r, g, b)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("host", help="Govee string IP address")
    parser.add_argument("--bulbs", type=int, default=15)
    parser.add_argument("--step",
                        choices=["default", "status", "whole", "order", "bounce", "palette",
                                 "compare"],
                        default="default")
    parser.add_argument("--passes", type=int, default=2, help="bounce passes per delay")
    parser.add_argument("--colour", type=parse_colour, action="append",
                        help="R,G,B to compare (repeatable; default: the palette)")
    parser.add_argument("--combine", action="store_true",
                        help="send each step's packets in one ptReal message")
    parser.add_argument("--dry-run", action="store_true",
                        help="print messages and packets instead of sending")
    args = parser.parse_args()

    n = args.bulbs
    govee = Govee(args.host, args.dry_run, args.combine)
    steps = ["whole", "order", "bounce"] if args.step == "default" else [args.step]
    try:
        for step in steps:
            if step == "status":
                step_status(govee, args.host)
            elif step == "whole":
                step_whole(govee)
            elif step == "order":
                step_order(govee, n)
            elif step == "bounce":
                step_bounce(govee, n, args.passes)
            elif step == "palette":
                step_palette(govee, n)
            elif step == "compare":
                colours = [(f"colour {i + 1}", c) for i, c in enumerate(args.colour or [])]
                step_compare(govee, n, colours or PALETTE)
    except KeyboardInterrupt:
        print()
    finally:
        if args.step != "status":
            print("all bulbs off")
            govee.set_bulbs([(range(1, n + 1), BLACK)])


if __name__ == "__main__":
    main()
