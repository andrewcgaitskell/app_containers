"""Where each pixel sits on the tree (issue #4, stage 5).

The strings hang in vertical zig-zag runs: up the tree, across at the top,
down at another angle, and so on. A layout lists the runs in chain order:

  {"runs": [
     {"pixels": 12, "angle": 0,  "up": true},
     {"pixels": 12, "angle": 45, "up": false},
     {"pixels": 10, "angle": 90, "up": true, "low": 0.1, "high": 0.9}
  ]}

  pixels  how many pixels the run has (1-2000)
  angle   degrees round the tree, any number (taken modulo 360)
  up      true if the run starts at the bottom, false if at the top
  low     height of the run's bottom end, 0-1 (default 0, the tree's base)
  high    height of the run's top end, 0-1 (default 1, the tree's top)

positions() turns a layout into one (height, angle, run) per pixel, with
height 0-1 and angle 0-360. Pixels past the end of the layout are None.
With no layout the chain is treated as one run going up at angle 0, so
geometry patterns still do something sensible.
"""

MAX_RUNS = 100
MAX_PIXELS = 2000


class LayoutError(ValueError):
    """A layout that isn't valid; the message says why."""


def _number(run, key, default, low, high, label):
    value = run.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise LayoutError(f"{label}: {key} must be a number")
    if low is not None and not low <= value <= high:
        raise LayoutError(f"{label}: {key} must be from {low} to {high}")
    return value


def validate_layout(layout) -> dict:
    """Return a clean copy of a layout, or raise LayoutError. {"runs": []}
    means no layout."""
    if not isinstance(layout, dict) or not isinstance(layout.get("runs"), list):
        raise LayoutError('layout must be a JSON object with a "runs" list')
    runs = layout["runs"]
    if len(runs) > MAX_RUNS:
        raise LayoutError(f"at most {MAX_RUNS} runs")
    clean, total = [], 0
    for number, run in enumerate(runs, start=1):
        label = f"run {number}"
        if not isinstance(run, dict):
            raise LayoutError(f"{label} must be a JSON object")
        pixels = run.get("pixels")
        if isinstance(pixels, bool) or not isinstance(pixels, int) or not 1 <= pixels <= MAX_PIXELS:
            raise LayoutError(f"{label}: pixels must be a whole number from 1 to {MAX_PIXELS}")
        up = run.get("up", True)
        if not isinstance(up, bool):
            raise LayoutError(f"{label}: up must be true or false")
        low = _number(run, "low", 0, 0, 1, label)
        high = _number(run, "high", 1, 0, 1, label)
        if low > high:
            raise LayoutError(f"{label}: low must not be above high")
        angle = _number(run, "angle", 0, None, None, label) % 360
        total += pixels
        clean.append({"pixels": pixels, "angle": angle, "up": up, "low": low, "high": high})
    if total > MAX_PIXELS:
        raise LayoutError(f"runs add up to {total} pixels; at most {MAX_PIXELS}")
    return {"runs": clean}


def covered(layout) -> int:
    """How many pixels the layout places."""
    return sum(run["pixels"] for run in (layout or {}).get("runs", []))


def positions(layout, n) -> list:
    """[(height 0-1, angle 0-360, run index) or None] for pixels 0..n-1."""
    runs = (layout or {}).get("runs") or [
        {"pixels": n, "angle": 0, "up": True, "low": 0, "high": 1}
    ]
    result = []
    for index, run in enumerate(runs):
        k = run["pixels"]
        for j in range(k):
            fraction = (j + 0.5) / k
            if not run["up"]:
                fraction = 1 - fraction
            height = run["low"] + (run["high"] - run["low"]) * fraction
            result.append((height, run["angle"], index))
    result = result[:n]
    return result + [None] * (n - len(result))
