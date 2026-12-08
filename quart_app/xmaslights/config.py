"""Device settings from environment variables.

  WLED_HOST, WLED_DDP_PORT (4048), WLED_PIXEL_COUNT (200), WLED_FPS (30)
  GOVEE_HOST, GOVEE_PORT (4003), GOVEE_BULB_COUNT (15), GOVEE_FPS (10),
  GOVEE_MAX_MSGS_PER_SEC (20; 0 = no limit)

Hosts are IP addresses (mDNS names may not resolve in the container). A
device with no host set is left out, so its player never starts. Bad
numbers fall back to the default with a warning, so a typo in compose/.env
doesn't stop the app.
"""
import logging
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class DeviceConfig:
    kind: str  # "ddp" or "govee"
    host: str
    port: int
    count: int  # pixels or bulbs
    fps: float
    max_msgs_per_sec: int = 0  # 0 = no limit (WLED)


# device name -> (kind, env prefix, port var, count var, defaults, limits)
DEVICES = {
    "tree": ("ddp", "WLED", "WLED_DDP_PORT", "WLED_PIXEL_COUNT", (4048, 200, 30), 2000),
    "govee": ("govee", "GOVEE", "GOVEE_PORT", "GOVEE_BULB_COUNT", (4003, 15, 10), 16),
}


def _int(environ, name, default, low, high):
    raw = environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = None
    if value is None or not low <= value <= high:
        logging.warning("%s=%r is not a whole number %d-%d; using %d", name, raw, low, high, default)
        return default
    return value


def load_config(environ=None) -> dict:
    """{device name: DeviceConfig} for each device whose host is set."""
    environ = os.environ if environ is None else environ
    devices = {}
    for name, (kind, prefix, port_var, count_var, defaults, max_count) in DEVICES.items():
        host = environ.get(f"{prefix}_HOST", "").strip()
        if not host:
            continue
        port_default, count_default, fps_default = defaults
        devices[name] = DeviceConfig(
            kind=kind,
            host=host,
            port=_int(environ, port_var, port_default, 1, 65535),
            count=_int(environ, count_var, count_default, 1, max_count),
            fps=_int(environ, f"{prefix}_FPS", fps_default, 1, 60),
            max_msgs_per_sec=(
                _int(environ, "GOVEE_MAX_MSGS_PER_SEC", 20, 0, 1000) if kind == "govee" else 0
            ),
        )
    return devices
