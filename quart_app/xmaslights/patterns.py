"""Pattern functions: (t, n_pixels, params, positions) -> RGB bytes.

Pure functions of time t (seconds since the pattern started), so they can
be tested without hardware and drive any device. Missing or bad params
fall back to defaults; colours are clamped to 0-255. Frames are 3 bytes
(R, G, B) per pixel.

positions is layout.positions(): (height 0-1, angle 0-360, run) per pixel,
or None for a pixel the layout doesn't place. Patterns that don't use it
ignore it; with no layout it treats the chain as one run going up.

  solid    colour
  chase    colour, length (pixels), speed (pixels/s), background,
           fade (true: the tail fades; false: crisp, two colours only).
           lap_seconds (time for the head to go the whole chain) and
           length_share (tail as a share of the chain, 0-1) override
           speed and length, so one pattern looks the same on 50 pixels
           and 15 bulbs. Crisp, chain-relative chases suit the Govee
           string: each step changes just 2 bulbs.
  rainbow  speed (cycles/s), spread (rainbows along the axis),
           axis ("chain", "height" or "angle")
  twinkle  colour, background, density (0-1, share lit at once),
           speed (twinkles/s per pixel, on average)
  rise     colour, background, width (share of the tree's height),
           speed (tree heights/s; negative falls)
  sweep    colour, background, width (degrees), speed (degrees/s;
           negative turns the other way)
  ruler    measuring aid. mode "index" (default): the first pixel red,
           the 10th, 20th, 30th... white, the 5th, 15th... dim white,
           the rest off, so you can count along the chain. mode "runs": each run's bottom
           pixel green, top pixel red, the rest of the run dim, so you
           can check a layout.
"""
import colorsys
import math

from xmaslights.layout import positions as layout_positions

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


def solid(t, n, params, positions=None):
    return _frame([_colour(params, "colour", WARM)] * n)


def chase(t, n, params, positions=None):
    colour = _colour(params, "colour", WARM)
    background = _colour(params, "background", BLACK)
    if "length_share" in params:
        length = max(1, round(n * _number(params, "length_share", 0.2, 0, 1)))
    else:
        length = int(_number(params, "length", 8, 1, max(n, 1)))
    length = min(length, max(n, 1))
    if "lap_seconds" in params:
        lap = _number(params, "lap_seconds", 10, -3600, 3600)
        speed = n / lap if lap else 0
    else:
        speed = _number(params, "speed", 30, -1000, 1000)
    fade = params.get("fade", True) is not False
    head = int(t * speed) % n if n else 0
    pixels = []
    for i in range(n):
        behind = (head - i) % n
        if behind >= length:
            pixels.append(background)
        elif fade:
            pixels.append(_blend(background, colour, 1 - behind / length))
        else:
            pixels.append(colour)
    return _frame(pixels)


def _axis_value(axis, i, n, place):
    """0-1 along the chosen axis; unplaced pixels fall back to the chain."""
    if place is not None and axis == "height":
        return place[0]
    if place is not None and axis == "angle":
        return place[1] / 360
    return i / max(n, 1)


def rainbow(t, n, params, positions=None):
    speed = _number(params, "speed", 0.2, -10, 10)
    spread = _number(params, "spread", 1, 0, 50)
    axis = params.get("axis", "chain")
    places = _places(positions, n)
    pixels = []
    for i in range(n):
        hue = (t * speed + spread * _axis_value(axis, i, n, places[i])) % 1.0
        r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        pixels.append((int(r * 255), int(g * 255), int(b * 255)))
    return _frame(pixels)


def twinkle(t, n, params, positions=None):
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


def _places(positions, n):
    """positions, or the no-layout default, padded/cut to n pixels."""
    if positions is None:
        positions = layout_positions(None, n)
    return (list(positions) + [None] * n)[:n]


def _band(distance, width):
    """1 at the band's centre, fading to 0 at width/2 either side."""
    half = width / 2
    return max(0.0, 1 - abs(distance) / half) if half > 0 else 0.0


def rise(t, n, params, positions=None):
    colour = _colour(params, "colour", WARM)
    background = _colour(params, "background", BLACK)
    width = _number(params, "width", 0.2, 0.01, 2)
    speed = _number(params, "speed", 0.25, -10, 10)
    # The band's centre runs from below the base to above the top, then
    # starts again, so it enters and leaves the tree smoothly.
    span = 1 + width
    centre = (t * speed) % span - width / 2
    pixels = []
    for place in _places(positions, n):
        if place is None:
            pixels.append(background)
            continue
        pixels.append(_blend(background, colour, _band(place[0] - centre, width)))
    return _frame(pixels)


def sweep(t, n, params, positions=None):
    colour = _colour(params, "colour", WARM)
    background = _colour(params, "background", BLACK)
    width = _number(params, "width", 60, 1, 360)
    speed = _number(params, "speed", 90, -3600, 3600)
    centre = (t * speed) % 360
    pixels = []
    for place in _places(positions, n):
        if place is None:
            pixels.append(background)
            continue
        distance = (place[1] - centre + 180) % 360 - 180  # shortest way round
        pixels.append(_blend(background, colour, _band(distance, width)))
    return _frame(pixels)


DIM = (40, 40, 40)
RED, GREEN, WHITE = (255, 0, 0), (0, 255, 0), (255, 255, 255)


def ruler(t, n, params, positions=None):
    if params.get("mode") == "runs":
        places = _places(positions, n)
        ends = {}
        for i, place in enumerate(places):
            if place is not None:
                low, high = ends.get(place[2], (i, i))
                if place[0] < places[low][0]:
                    low = i
                if place[0] > places[high][0]:
                    high = i
                ends[place[2]] = (low, high)
        pixels = [DIM if place is not None else BLACK for place in places]
        for low, high in ends.values():
            pixels[low] = GREEN
            pixels[high] = RED
        return _frame(pixels)
    pixels = []
    for number in range(1, n + 1):  # counted from 1, as you'd count them
        if number == 1:
            pixels.append(RED)
        elif number % 10 == 0:
            pixels.append(WHITE)
        elif number % 5 == 0:
            pixels.append(DIM)
        else:
            pixels.append(BLACK)
    return _frame(pixels)


PATTERNS = {
    "solid": solid,
    "chase": chase,
    "rainbow": rainbow,
    "twinkle": twinkle,
    "rise": rise,
    "sweep": sweep,
    "ruler": ruler,
}


def render(definition: dict, t: float, n: int, positions=None) -> bytes:
    """One frame of a pattern definition ({"type": ..., "params": {...}})."""
    function = PATTERNS[definition["type"]]
    params = definition.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    return function(t, n, params, positions)
