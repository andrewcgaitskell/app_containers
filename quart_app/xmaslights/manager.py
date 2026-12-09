"""Runs one player task per configured device and switches its pattern.

Devices are independent: an error in one device's task is logged and
recorded in status(), and the other keeps running. The page's actions
call activate()/stop() directly (same process), so nothing polls the
database; start() reads each device's active pattern once, so patterns
resume after an app restart.

Devices playing the same pattern share a time origin, so they show the
same point of it at the same moment (e.g. one colour changing on the tree
and the Govee string together). Playing a pattern that another device is
already running joins its clock; activate_all() starts all devices on one.

Each Govee device is also asked for its status every check_every seconds,
because it never acknowledges frames: status() reports whether it answers.
"""
import asyncio
import logging
import time

from xmaslights import store
from xmaslights.govee import query_status
from xmaslights.layout import positions as layout_positions
from xmaslights.patterns import render
from xmaslights.player import open_sender, play

log = logging.getLogger(__name__)


class Device:
    def __init__(self, name, config):
        self.name = name
        self.config = config
        self.sender = None
        self.transport = None
        self.pattern = None  # active definition, or None
        self.task = None
        self.stop_event = None
        self.error = None
        self.frames = 0  # frames rendered since the app started
        self.layout = None  # layout.py layout, or None
        self.origin = None  # clock() reading the pattern's t counts from
        self.answering = None  # Govee: answered the last status check?
        self.check_error = None  # Govee: why the check couldn't run
        self.monitor = None
        self.lock = asyncio.Lock()


class LightManager:
    def __init__(self, configs: dict, opener=open_sender, checker=None,
                 check_every: float = 60, clock=time.monotonic):
        """configs: {device name: DeviceConfig}, from config.load_config().
        checker(config) -> reply or None asks a Govee device for its status
        (default: govee.query_status); check_every 0 turns checks off."""
        self.devices = {name: Device(name, cfg) for name, cfg in configs.items()}
        self.opener = opener
        self.checker = checker or (lambda config: query_status(config.host, config.port))
        self.check_every = check_every
        self.clock = clock

    async def start(self, pool=None):
        """Open each device and resume its layout and active pattern from
        the store. Never raises: a device or database that fails is logged,
        and that device starts stopped."""
        active, layouts = {}, {}
        if pool is not None and self.devices:
            try:
                layouts = await store.get_layouts(pool)
                active = await store.get_active(pool)
            except Exception:
                log.exception("xmaslights: couldn't read patterns; starting stopped")
        origin = self.clock()  # resumed patterns start in step
        for device in self.devices.values():
            if device.config.kind == "govee" and self.check_every:
                device.monitor = asyncio.create_task(self._monitor(device))
            device.layout = layouts.get(device.name)
            try:
                device.sender, device.transport = await self.opener(device.config)
            except Exception as e:
                log.exception("xmaslights: couldn't open %s", device.name)
                device.error = f"couldn't open {device.config.host}: {e}"
                continue
            if active.get(device.name):
                await self.activate(device.name, active[device.name], origin=origin)

    def configured(self, name) -> bool:
        return name in self.devices

    async def activate(self, name, definition, origin=None):
        """Play `definition` on device `name`, replacing what was playing
        without a blackout in between. With no origin, join the clock of
        another device already playing the same pattern, else start now."""
        device = self.devices[name]
        async with device.lock:
            await self._halt(device)
            if device.sender is None:
                device.error = device.error or "device not open"
                return
            if origin is None:
                origin = self._shared_origin(device, definition)
            device.pattern = definition
            device.origin = origin
            device.error = None
            fps = min(definition.get("fps") or device.config.fps, device.config.fps)
            count = device.config.count
            places = layout_positions(device.layout, count)
            device.stop_event = asyncio.Event()

            def make_frame(t):
                device.frames += 1
                return render(definition, t, count, places)

            device.task = asyncio.create_task(
                self._run(device, make_frame, fps, device.stop_event, origin)
            )

    async def activate_all(self, definition):
        """Play `definition` on every device, on one clock."""
        origin = self.clock()
        for name in self.devices:
            await self.activate(name, definition, origin=origin)

    def _shared_origin(self, device, definition):
        for other in self.devices.values():
            if (other is not device and other.pattern == definition
                    and other.task is not None and not other.task.done()):
                return other.origin
        return self.clock()

    async def set_layout(self, name, layout):
        """Use `layout` (or None) for device `name`; a playing pattern
        restarts with it straight away."""
        device = self.devices[name]
        device.layout = layout
        if device.pattern is not None and device.task is not None:
            await self.activate(name, device.pattern, origin=device.origin)

    async def stop(self, name):
        """Stop sending to device `name`: WLED returns to its own effect
        after a few seconds, and the Govee bulbs stay as they are. For
        lights off, activate store.BLACKOUT instead."""
        device = self.devices[name]
        async with device.lock:
            await self._halt(device)
            device.pattern = None

    async def close(self):
        """App shutdown: stop every player without a blackout (WLED shows
        its default preset until the app is back) and close the sockets."""
        for device in self.devices.values():
            if device.monitor is not None:
                device.monitor.cancel()
                await asyncio.wait({device.monitor})
                device.monitor = None
            async with device.lock:
                await self._halt(device)
            if device.transport is not None:
                device.transport.close()
                device.transport = None
                device.sender = None

    def status(self) -> dict:
        """{device: {"host", "pattern" (name or None), "running", "error",
        "frames" (rendered since start; should climb while running),
        "layout" (or None), "answering" (Govee: True/False, None if not
        checked yet or not a Govee), "check_error" (why it couldn't check)}}"""
        return {
            name: {
                "host": device.config.host,
                "pattern": device.pattern["name"] if device.pattern else None,
                "running": device.task is not None and not device.task.done(),
                "error": device.error,
                "frames": device.frames,
                "layout": device.layout,
                "answering": device.answering,
                "check_error": device.check_error,
            }
            for name, device in self.devices.items()
        }

    async def _halt(self, device):
        """Stop the running task, if any, without a blackout."""
        if device.task is None:
            return
        device.stop_event.set()
        done, _ = await asyncio.wait({device.task}, timeout=2)
        if not done:
            device.task.cancel()
            await asyncio.wait({device.task})
        device.task = None

    async def _monitor(self, device):
        """Ask a Govee device for its status every check_every seconds."""
        while True:
            try:
                answered = await self.checker(device.config) is not None
                if device.answering is not False and not answered:
                    log.warning("xmaslights: %s isn't answering (LAN Control off?)", device.name)
                device.answering, device.check_error = answered, None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                device.answering, device.check_error = None, str(e)
            await asyncio.sleep(self.check_every)

    async def _run(self, device, make_frame, fps, stop_event, origin=None):
        try:
            await play(device.sender, make_frame, fps, stop_event, blackout=False,
                       origin=origin)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("xmaslights: %s player failed", device.name)
            device.error = str(e)
