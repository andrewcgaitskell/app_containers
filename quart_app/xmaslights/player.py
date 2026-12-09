"""Frame loop: stream a pattern to a sender until told to stop.

Stage 4 wires this into the app (one task per device); here it is a plain
coroutine so it can be tested with a fake clock and sender.
"""
import asyncio
import time

from xmaslights.ddp import DdpSender
from xmaslights.govee import GoveeSender


async def open_sender(config, loop=None):
    """(sender, transport) for a DeviceConfig, over a connected UDP socket.
    Close the transport when done."""
    loop = loop or asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        asyncio.DatagramProtocol, remote_addr=(config.host, config.port)
    )
    if config.kind == "ddp":
        return DdpSender(transport, config.count), transport
    return GoveeSender(transport, config.count, max_msgs_per_sec=config.max_msgs_per_sec), transport


async def play(sender, make_frame, fps, stop: asyncio.Event, *,
               clock=time.monotonic, blackout=True, origin=None):
    """Send make_frame(t) at `fps` until `stop` is set or the task is
    cancelled, then call sender.stop(blackout).

    Paced from a monotonic clock: each frame is due one interval after the
    last was due, so timing doesn't drift. sender.show() may return a
    longer hold-off (the Govee message limit), which then sets the gap. If a
    frame is late, the schedule restarts from now instead of sending a
    burst to catch up. If the sender has a ready_at (Govee), the first frame
    waits for it, so switching patterns doesn't break the message limit.

    t is seconds since `origin` (a clock() reading), or since the first
    frame if None. Devices given the same origin show the same point of
    the pattern at the same moment, whatever their frame rates.
    """
    interval = 1 / fps
    try:
        ready_at = getattr(sender, "ready_at", None)
        wait = ready_at - clock() if ready_at else 0
        if wait > 0:
            try:
                await asyncio.wait_for(stop.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
        due = clock()
        if origin is None:
            origin = due
        while not stop.is_set():
            hold = sender.show(make_frame(clock() - origin)) or 0
            due += max(interval, hold)
            delay = due - clock()
            if delay <= 0:
                due = clock()
                delay = 0
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
    finally:
        sender.stop(blackout)
