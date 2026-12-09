"""Patterns and active selections, stored in the existing data.mqtt_messages
table (issue #4: no new tables). Rows are written by the app, not MQTT:

  topic                          payload (JSONB)
  xmaslights/pattern/<name>      pattern definition, or {"deleted": true}
  xmaslights/active/<device>     {"pattern": "<name>"} or {"pattern": null}
  xmaslights/layout/<device>     layout (see layout.py); {"runs": []} = none

"blackout" is a built-in pattern (BLACKOUT), not stored: it streams black
at 2 fps, because WLED goes back to its own effect a few seconds after DDP
frames stop. It can be made active like any pattern, so it survives a
restart, but it can't be saved, deleted or listed.

Rows are append-only and the newest row per topic is the current value, so
editing a pattern keeps its history. The MQTT listener stores every message
it sees in the same table, so anything read back is untrusted: rows that
don't validate are ignored.

Every function takes an asyncpg pool (or anything with fetch/execute).
"""
import json
import math
import re

from xmaslights.layout import LayoutError, validate_layout
from xmaslights.patterns import PATTERNS

PATTERN_PREFIX = "xmaslights/pattern/"
ACTIVE_PREFIX = "xmaslights/active/"
LAYOUT_PREFIX = "xmaslights/layout/"
DEVICES = ("tree", "govee")

NAME_RE = re.compile(r"^[a-z0-9-]{1,40}$")

BLACKOUT_NAME = "blackout"
BLACKOUT = {"name": BLACKOUT_NAME, "type": "solid", "params": {"colour": [0, 0, 0]}, "fps": 2}
MAX_PARAMS_JSON = 4096

# All rows under a topic prefix ($1, e.g. 'xmaslights/pattern/%'), oldest
# first; the newest row per topic wins when they are folded in Python.
ROWS_SQL = """
    SELECT topic, payload
    FROM "data".mqtt_messages
    WHERE topic LIKE $1
    ORDER BY received_at, id
"""

INSERT_SQL = """
    INSERT INTO "data".mqtt_messages (topic, payload)
    VALUES ($1, $2)
"""

SEED_PATTERNS = [
    # [255, 140, 40] looked like WLED's default orange; this reads as warm white
    {"name": "warm-white", "type": "solid", "params": {"colour": [255, 180, 110]}},
    {"name": "warm-chase", "type": "chase",
     "params": {"colour": [255, 140, 40], "length": 8, "speed": 30}},
    # Chain-relative and crisp, so it looks alike on the tree and the
    # Govee string and needs only 2 Govee messages a step.
    {"name": "red-green-chase", "type": "chase",
     "params": {"colour": [255, 0, 0], "background": [0, 60, 0],
                "length_share": 0.2, "lap_seconds": 12, "fade": False}},
    {"name": "rainbow", "type": "rainbow", "params": {"speed": 0.2, "spread": 1}},
    {"name": "twinkle", "type": "twinkle",
     "params": {"colour": [255, 255, 255], "background": [10, 5, 0], "density": 0.15}},
    {"name": "ruler", "type": "ruler", "params": {"mode": "index"}},
    {"name": "ruler-runs", "type": "ruler", "params": {"mode": "runs"}},
    {"name": "rising-gold", "type": "rise",
     "params": {"colour": [255, 170, 30], "width": 0.25, "speed": 0.2}},
    {"name": "sweep-red", "type": "sweep",
     "params": {"colour": [255, 0, 0], "background": [0, 30, 0], "width": 90, "speed": 60}},
    {"name": "rainbow-up", "type": "rainbow", "params": {"axis": "height", "speed": 0.3}},
    # One colour at a time, changing slowly: the same on every device, and
    # one Govee message a frame, so it stays smooth there too.
    {"name": "colour-cycle", "type": "rainbow", "params": {"spread": 0, "speed": 0.05}},
]


class PatternError(ValueError):
    """A pattern definition or name that isn't valid; the message says why."""


def validate_pattern(definition) -> dict:
    """Return a clean copy of a pattern definition, or raise PatternError.

    {"name": "a-z0-9-, 1-40 chars", "type": one of PATTERNS,
     "params": {...} (optional, JSON, at most 4 KB), "fps": 1-60 (optional)}
    Other keys are dropped.
    """
    if not isinstance(definition, dict):
        raise PatternError("pattern must be a JSON object")
    name = definition.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise PatternError("name must be 1-40 characters: a-z, 0-9 and -")
    if name == BLACKOUT_NAME:
        raise PatternError(f"{BLACKOUT_NAME!r} is built in; choose another name")
    kind = definition.get("type")
    if kind not in PATTERNS:
        raise PatternError(f"type must be one of: {', '.join(sorted(PATTERNS))}")
    params = definition.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise PatternError("params must be a JSON object")
    try:
        params_json = json.dumps(params, allow_nan=False)
    except (TypeError, ValueError):
        raise PatternError("params must be plain JSON") from None
    if len(params_json) > MAX_PARAMS_JSON:
        raise PatternError(f"params must be at most {MAX_PARAMS_JSON} bytes of JSON")
    clean = {"name": name, "type": kind, "params": json.loads(params_json)}
    if definition.get("fps") is not None:
        fps = definition["fps"]
        if (isinstance(fps, bool) or not isinstance(fps, (int, float))
                or math.isnan(fps) or not 1 <= fps <= 60):
            raise PatternError("fps must be a number from 1 to 60")
        clean["fps"] = fps
    return clean


def _check_name(name):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise PatternError("name must be 1-40 characters: a-z, 0-9 and -")


def _check_device(device):
    if device not in DEVICES:
        raise PatternError(f"device must be one of: {', '.join(DEVICES)}")


def _decode(payload):
    """asyncpg returns JSONB as text unless a codec is set; accept both."""
    if isinstance(payload, (str, bytes)):
        try:
            return json.loads(payload)
        except ValueError:
            return None
    return payload


async def _latest(pool, prefix) -> dict:
    """{topic suffix: decoded payload} of the newest row per topic."""
    latest = {}
    for row in await pool.fetch(ROWS_SQL, prefix + "%"):
        latest[row["topic"][len(prefix):]] = _decode(row["payload"])
    return latest


async def _insert(pool, topic, payload):
    await pool.execute(INSERT_SQL, topic, json.dumps(payload))


async def list_patterns(pool) -> list:
    """Current, valid, not-deleted patterns, sorted by name."""
    patterns = []
    for name, payload in (await _latest(pool, PATTERN_PREFIX)).items():
        try:
            pattern = validate_pattern(payload)
        except PatternError:
            continue  # deleted, damaged, or not ours
        if pattern["name"] == name:
            patterns.append(pattern)
    return sorted(patterns, key=lambda p: p["name"])


async def get_pattern(pool, name):
    """The current definition of one pattern (or the built-in blackout),
    or None."""
    _check_name(name)
    if name == BLACKOUT_NAME:
        return dict(BLACKOUT)
    for pattern in await list_patterns(pool):
        if pattern["name"] == name:
            return pattern
    return None


async def save_pattern(pool, definition) -> dict:
    """Create or replace a pattern (the new row wins). Returns it, cleaned."""
    pattern = validate_pattern(definition)
    await _insert(pool, PATTERN_PREFIX + pattern["name"], pattern)
    return pattern


async def delete_pattern(pool, name) -> bool:
    """Mark a pattern deleted. False if there was no such pattern. Devices
    still pointing at it then show as stopped."""
    _check_name(name)
    if name == BLACKOUT_NAME:
        raise PatternError(f"{BLACKOUT_NAME!r} is built in and can't be deleted")
    if await get_pattern(pool, name) is None:
        return False
    await _insert(pool, PATTERN_PREFIX + name, {"deleted": True})
    return True


async def set_active(pool, device, name):
    """Make `name` the active pattern on `device`, or stop it with None.
    Raises PatternError for an unknown device or pattern."""
    _check_device(device)
    if name is not None and await get_pattern(pool, name) is None:
        raise PatternError(f"no pattern called {name!r}")
    await _insert(pool, ACTIVE_PREFIX + device, {"pattern": name})


async def get_active(pool) -> dict:
    """{device: active pattern definition or None} for every device. A
    device whose pattern was deleted, or whose row isn't valid, is None."""
    selections = await _latest(pool, ACTIVE_PREFIX)
    patterns = {p["name"]: p for p in await list_patterns(pool)}
    patterns[BLACKOUT_NAME] = dict(BLACKOUT)
    active = {}
    for device in DEVICES:
        payload = selections.get(device)
        name = payload.get("pattern") if isinstance(payload, dict) else None
        active[device] = patterns.get(name) if isinstance(name, str) else None
    return active


async def save_layout(pool, device, layout) -> dict:
    """Save a device's layout ({"runs": []} clears it). Returns it, cleaned.
    Raises PatternError for an unknown device or invalid layout."""
    _check_device(device)
    try:
        clean = validate_layout(layout)
    except LayoutError as e:
        raise PatternError(str(e)) from None
    await _insert(pool, LAYOUT_PREFIX + device, clean)
    return clean


async def get_layouts(pool) -> dict:
    """{device: layout or None} for every device. Empty or invalid layouts
    read as None."""
    saved = await _latest(pool, LAYOUT_PREFIX)
    layouts = {}
    for device in DEVICES:
        try:
            layout = validate_layout(saved.get(device))
        except LayoutError:
            layout = None
        layouts[device] = layout if layout and layout["runs"] else None
    return layouts


async def seed_patterns(pool) -> int:
    """Insert each starter pattern whose name has never been used: no row
    at all, deleted or not. New starters added to the code arrive on the
    next start; ones you deleted or edited are left alone. Returns how
    many were inserted."""
    existing = await _latest(pool, PATTERN_PREFIX)
    added = 0
    for pattern in SEED_PATTERNS:
        if pattern["name"] not in existing:
            await save_pattern(pool, pattern)
            added += 1
    return added
