"""Pattern functions: (t, n_pixels, params) -> RGB bytes (3 per pixel).

Pure functions of time t (seconds since the pattern started), so they can
be tested without hardware and drive any device. Missing or bad params
fall back to defaults; colours are clamped to 0-255.

  solid    colour
  chase    colour, length (pixels), speed (pixels/s), background
  rainbow  speed (cycles/s), spread (rainbows along the chain)
  twinkle  colour, background, density (0-1, share lit at once),
           speed (twinkles/s per pixel, on average)
"""
import colorsys
import math

BLACK = (0, 0, 0)
WARM = (255, 140, 40)


def _colour(params, key, default):
    value = params.get(key, default)
    try:
        r, g, b = value
        return tuple(max(0, min(255, int(c))) for c in (r, g, b))
    except (TypeError, ValueError):
        return default


def _number(params, key, default, low, high):
    try:
        value = float(params.get(key, default))
    except (TypeError, ValueError):
        return default
    if math.isnan(value):
        return default
    return max(low, min(high, value))


def _frame(colours) -> bytes:
    return bytes(channel for rgb in colours for channel in rgb)


def _blend(a, b, amount):
    return tuple(int(x + (y - x) * amount) for x, y in zip(a, b))


def _hash01(i: int, salt: int) -> float:
    """Stable pseudo-random 0-1 per pixel (same on every run)."""
    x = (i * 2654435761 + salt * 40503) & 0xFFFFFFFF
    x ^= x >> 16
    x = (x * 0x45D9F3B) & 0xFFFFFFFF
    x ^= x >> 16
    return x / 0x100000000


def solid(t, n, params):
    return _frame([_colour(params, "colour", WARM)] * n)


def chase(t, n, params):
    colour = _colour(params, "colour", WARM)
    background = _colour(params, "background", BLACK)
    length = int(_number(params, "length", 8, 1, max(n, 1)))
    speed = _number(params, "speed", 30, -1000, 1000)
    head = int(t * speed) % n if n else 0
    pixels = []
    for i in range(n):
        behind = (head - i) % n
        if behind < length:
            pixels.append(_blend(background, colour, 1 - behind / length))  # fading tail
        else:
            pixels.append(background)
    return _frame(pixels)


def rainbow(t, n, params):
    speed = _number(params, "speed", 0.2, -10, 10)
    spread = _number(params, "spread", 1, 0, 50)
    pixels = []
    for i in range(n):
        hue = (t * speed + spread * i / max(n, 1)) % 1.0
        r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        pixels.append((int(r * 255), int(g * 255), int(b * 255)))
    return _frame(pixels)


def twinkle(t, n, params):
    colour = _colour(params, "colour", (255, 255, 255))
    background = _colour(params, "background", BLACK)
    density = _number(params, "density", 0.1, 0, 1)
    speed = _number(params, "speed", 0.5, 0, 10)
    # Each pixel follows its own sine wave; only the top of the wave lights
    # it, and the threshold sets roughly what share of pixels is lit.
    threshold = math.cos(math.pi * density)
    pixels = []
    for i in range(n):
        rate = speed * (0.5 + _hash01(i, 1))
        wave = math.sin(2 * math.pi * (t * rate + _hash01(i, 2)))
        if threshold < 1 and wave > threshold:
            level = (wave - threshold) / (1 - threshold)
        else:
            level = 0.0
        pixels.append(_blend(background, colour, max(0.0, min(1.0, level))))
    return _frame(pixels)


PATTERNS = {
    "solid": solid,
    "chase": chase,
    "rainbow": rainbow,
    "twinkle": twinkle,
}


def render(definition: dict, t: float, n: int) -> bytes:
    """One frame of a pattern definition ({"type": ..., "params": {...}})."""
    function = PATTERNS[definition["type"]]
    params = definition.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    return function(t, n, params)
