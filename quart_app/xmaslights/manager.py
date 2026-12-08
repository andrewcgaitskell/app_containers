"""Runs one player task per configured device and switches its pattern.

Devices are independent: an error in one device's task is logged and
recorded in status(), and the other keeps running. The page's actions
call activate()/stop() directly (same process), so nothing polls the
database; start() reads each device's active pattern once, so patterns
resume after an app restart.
"""
import asyncio
import logging

from xmaslights import store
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
        self.lock = asyncio.Lock()


class LightManager:
    def __init__(self, configs: dict, opener=open_sender):
        """configs: {device name: DeviceConfig}, from config.load_config()."""
        self.devices = {name: Device(name, cfg) for name, cfg in configs.items()}
        self.opener = opener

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
        for device in self.devices.values():
            device.layout = layouts.get(device.name)
            try:
                device.sender, device.transport = await self.opener(device.config)
            except Exception as e:
                log.exception("xmaslights: couldn't open %s", device.name)
                device.error = f"couldn't open {device.config.host}: {e}"
                continue
            if active.get(device.name):
                await self.activate(device.name, active[device.name])

    def configured(self, name) -> bool:
        return name in self.devices

    async def activate(self, name, definition):
        """Play `definition` on device `name`, replacing what was playing
        without a blackout in between."""
        device = self.devices[name]
        async with device.lock:
            await self._halt(device)
            if device.sender is None:
                device.error = device.error or "device not open"
                return
            device.pattern = definition
            device.error = None
            fps = min(definition.get("fps") or device.config.fps, device.config.fps)
            count = device.config.count
            places = layout_positions(device.layout, count)
            device.stop_event = asyncio.Event()

            def make_frame(t):
                device.frames += 1
                return render(definition, t, count, places)

            device.task = asyncio.create_task(
                self._run(device, make_frame, fps, device.stop_event)
            )

    async def set_layout(self, name, layout):
        """Use `layout` (or None) for device `name`; a playing pattern
        restarts with it straight away."""
        device = self.devices[name]
        device.layout = layout
        if device.pattern is not None and device.task is not None:
            await self.activate(name, device.pattern)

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
            async with device.lock:
                await self._halt(device)
            if device.transport is not None:
                device.transport.close()
                device.transport = None
                device.sender = None

    def status(self) -> dict:
        """{device: {"host", "pattern" (name or None), "running", "error",
        "frames" (rendered since start; should climb while running),
        "layout" (or None)}}"""
        return {
            name: {
                "host": device.config.host,
                "pattern": device.pattern["name"] if device.pattern else None,
                "running": device.task is not None and not device.task.done(),
                "error": device.error,
                "frames": device.frames,
                "layout": device.layout,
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

    async def _run(self, device, make_frame, fps, stop_event):
        try:
            await play(device.sender, make_frame, fps, stop_event, blackout=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("xmaslights: %s player failed", device.name)
            device.error = str(e)
