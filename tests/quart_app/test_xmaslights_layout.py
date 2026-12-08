"""Tests for tree geometry (issue #4, stage 5): layouts, the geometry
patterns, layout storage, the manager and the page's layout editor. No
network or Postgres."""
import asyncio
import json

import pytest

from xmaslights import layout, patterns, store
from xmaslights.config import DeviceConfig
from xmaslights.manager import LightManager

TWO_RUNS = {"runs": [{"pixels": 3, "angle": 0, "up": True}, {"pixels": 3, "angle": 180, "up": False}]}


def pixels(frame):
    return [tuple(frame[i:i + 3]) for i in range(0, len(frame), 3)]


def close(a, b, tolerance=2):
    """Colours equal give or take float rounding."""
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


# ---------------------------------------------------------------- layout

def test_validate_fills_defaults_and_wraps_angles():
    clean = layout.validate_layout({"runs": [{"pixels": 5, "angle": 370}], "extra": 1})

    assert clean == {"runs": [{"pixels": 5, "angle": 10, "up": True, "low": 0, "high": 1}]}


def test_validate_allows_empty_runs():
    assert layout.validate_layout({"runs": []}) == {"runs": []}


@pytest.mark.parametrize(
    "bad, message",
    [
        (None, "runs"),
        ({"runs": "x"}, "runs"),
        ({"runs": [5]}, "run 1 must be"),
        ({"runs": [{"pixels": 0}]}, "pixels"),
        ({"runs": [{"pixels": 2.5}]}, "pixels"),
        ({"runs": [{"pixels": True}]}, "pixels"),
        ({"runs": [{"pixels": 5, "up": "yes"}]}, "up"),
        ({"runs": [{"pixels": 5, "angle": "north"}]}, "angle"),
        ({"runs": [{"pixels": 5, "low": 1.5}]}, "low"),
        ({"runs": [{"pixels": 5, "low": 0.8, "high": 0.2}]}, "low must not be above high"),
        ({"runs": [{"pixels": 1500}, {"pixels": 1500}]}, "at most 2000"),
        ({"runs": [{"pixels": 1}] * 101}, "at most 100 runs"),
    ],
)
def test_validate_rejects(bad, message):
    with pytest.raises(layout.LayoutError, match=message):
        layout.validate_layout(bad)


def test_positions_follow_the_zig_zag():
    places = layout.positions(layout.validate_layout(TWO_RUNS), 6)

    heights = [round(h, 3) for h, _, _ in places]
    assert heights == [0.167, 0.5, 0.833, 0.833, 0.5, 0.167]
    assert [a for _, a, _ in places] == [0, 0, 0, 180, 180, 180]
    assert [r for _, _, r in places] == [0, 0, 0, 1, 1, 1]


def test_positions_use_low_and_high():
    run = layout.validate_layout({"runs": [{"pixels": 2, "low": 0.5, "high": 1}]})

    assert [h for h, _, _ in layout.positions(run, 2)] == [0.625, 0.875]


def test_positions_pad_with_none_and_cut_to_length():
    clean = layout.validate_layout(TWO_RUNS)

    assert layout.positions(clean, 8)[6:] == [None, None]
    assert len(layout.positions(clean, 4)) == 4


def test_no_layout_is_one_run_going_up():
    places = layout.positions(None, 4)

    assert [h for h, _, _ in places] == [0.125, 0.375, 0.625, 0.875]
    assert {(a, r) for _, a, r in places} == {(0, 0)}


def test_covered():
    assert layout.covered(layout.validate_layout(TWO_RUNS)) == 6
    assert layout.covered(None) == 0


# -------------------------------------------------------------- patterns

PLACES = layout.positions(layout.validate_layout(TWO_RUNS), 6)


def test_rise_lights_the_band_at_its_height():
    # width 0.4: the centre starts at -0.2 and reaches 0.5 after 0.7 s at 1/s
    frame = pixels(patterns.rise(0.7, 6, {"colour": [200, 0, 0], "width": 0.4, "speed": 1}, PLACES))

    assert close(frame[1], (200, 0, 0)) and close(frame[4], (200, 0, 0))  # height 0.5
    assert frame[0] == frame[5] == (0, 0, 0)  # height 0.167, outside the band


def test_sweep_lights_the_side_it_faces():
    params = {"colour": [0, 0, 250], "width": 90, "speed": 90}

    at_0 = pixels(patterns.sweep(0, 6, params, PLACES))
    at_180 = pixels(patterns.sweep(2, 6, params, PLACES))

    assert at_0[:3] == [(0, 0, 250)] * 3 and at_0[3:] == [(0, 0, 0)] * 3
    assert at_180[:3] == [(0, 0, 0)] * 3 and at_180[3:] == [(0, 0, 250)] * 3


@pytest.mark.parametrize("name", ["rise", "sweep"])
def test_unplaced_pixels_show_background(name):
    places = layout.positions(layout.validate_layout(TWO_RUNS), 8)

    frame = pixels(patterns.PATTERNS[name](0.7, 8, {"background": [1, 2, 3], "width": 360}, places))

    assert frame[6:] == [(1, 2, 3)] * 2


def test_ruler_counts_from_one():
    frame = pixels(patterns.ruler(0, 20, {}))

    assert frame[0] == patterns.RED
    assert frame[4] == frame[14] == patterns.DIM  # 5th and 15th
    assert frame[9] == frame[19] == patterns.WHITE  # 10th and 20th
    assert frame[1] == (0, 0, 0)


def test_ruler_runs_marks_each_run_bottom_green_top_red():
    places = layout.positions(layout.validate_layout(TWO_RUNS), 7)

    frame = pixels(patterns.ruler(0, 7, {"mode": "runs"}, places))

    assert frame == [
        patterns.GREEN, patterns.DIM, patterns.RED,  # run 1 goes up
        patterns.RED, patterns.DIM, patterns.GREEN,  # run 2 comes down
        (0, 0, 0),  # not in the layout
    ]


def test_rainbow_by_height_matches_pixels_at_the_same_height():
    frame = pixels(patterns.rainbow(0, 6, {"axis": "height"}, PLACES))

    assert close(frame[0], frame[5]) and close(frame[1], frame[4])
    assert not close(frame[0], frame[1])


def test_rainbow_by_chain_ignores_the_layout():
    assert patterns.rainbow(0, 6, {}, PLACES) == patterns.rainbow(0, 6, {})


def test_render_passes_positions():
    definition = {"type": "ruler", "params": {"mode": "runs"}}

    assert patterns.render(definition, 0, 6, PLACES) == patterns.ruler(0, 6, {"mode": "runs"}, PLACES)


# ----------------------------------------------------------------- store

async def test_layout_round_trip_and_clear(table):
    saved = await store.save_layout(table, "tree", TWO_RUNS)

    assert (await store.get_layouts(table)) == {"tree": saved, "govee": None}
    assert table.rows[-1]["topic"] == "xmaslights/layout/tree"

    await store.save_layout(table, "tree", {"runs": []})

    assert (await store.get_layouts(table))["tree"] is None


@pytest.mark.parametrize("device, bad", [("tree", {"runs": [{"pixels": 0}]}), ("lamp", TWO_RUNS)])
async def test_save_layout_rejects(table, device, bad):
    with pytest.raises(store.PatternError):
        await store.save_layout(table, device, bad)

    assert table.rows == []


@pytest.mark.parametrize("payload", ["not json", {"runs": [{"pixels": -1}]}, [1]])
async def test_invalid_stored_layouts_read_as_none(table, payload):
    table.add("xmaslights/layout/tree", payload)

    assert (await store.get_layouts(table))["tree"] is None


def test_starter_patterns_include_the_measuring_aids():
    names = {p["name"] for p in store.SEED_PATTERNS}

    assert {"ruler", "ruler-runs", "rising-gold", "sweep-red", "rainbow-up"} <= names
    for pattern in store.SEED_PATTERNS:
        store.validate_pattern(pattern)


# --------------------------------------------------------------- manager

TREE = DeviceConfig("ddp", "192.0.2.37", 4048, 6, 30)


class FakeSender:
    def __init__(self):
        self.frames = []

    def show(self, frame):
        self.frames.append(frame)
        return 0

    def stop(self, blackout=True):
        pass


class FakeTransport:
    def close(self):
        pass


async def opener(config):
    return FakeSender(), FakeTransport()


RUNS_RULER = {"name": "ruler-runs", "type": "ruler", "params": {"mode": "runs"}}


async def test_manager_loads_layout_at_start_and_uses_it(table):
    await store.save_layout(table, "tree", TWO_RUNS)
    manager = LightManager({"tree": TREE}, opener=opener)
    await manager.start(table)
    try:
        await manager.activate("tree", RUNS_RULER)
        await asyncio.sleep(0.05)

        sender = manager.devices["tree"].sender
        assert pixels(sender.frames[-1])[3] == patterns.RED  # run 2 starts at the top
        assert manager.status()["tree"]["layout"]["runs"][1]["angle"] == 180
    finally:
        await manager.close()


async def test_set_layout_restarts_a_playing_pattern(table):
    manager = LightManager({"tree": TREE}, opener=opener)
    await manager.start(table)
    try:
        await manager.activate("tree", RUNS_RULER)
        await asyncio.sleep(0.05)
        sender = manager.devices["tree"].sender
        assert pixels(sender.frames[-1])[3] == patterns.DIM  # no layout: one run up

        await manager.set_layout("tree", layout.validate_layout(TWO_RUNS))
        await asyncio.sleep(0.05)

        assert pixels(sender.frames[-1])[3] == patterns.RED
        assert manager.status()["tree"]["pattern"] == "ruler-runs"
    finally:
        await manager.close()


# ------------------------------------------------------------------ page

@pytest.fixture
async def site(app, table):
    app.config["PG_POOL"] = table
    manager = LightManager({"tree": TREE}, opener=opener)
    await manager.start(table)
    app.config["XMASLIGHTS"] = manager
    yield manager
    await manager.close()


async def test_page_offers_an_example_layout(client, site):
    html = await (await client.get("/xmaslights")).get_data(as_text=True)

    assert "no layout: the chain runs straight up" in html
    assert "Save layout" in html
    assert "Edit layout" in html


async def test_save_layout_from_the_page(client, site, table):
    resp = await client.post(
        "/xmaslights/api/layout", form={"device": "tree", "layout": json.dumps(TWO_RUNS)}
    )
    html = await (await client.get("/xmaslights")).get_data(as_text=True)

    assert resp.status_code == 303
    assert (await store.get_layouts(table))["tree"]["runs"][1]["up"] is False
    assert site.status()["tree"]["layout"] is not None
    assert "places 6 of 6 pixels" in html


async def test_clearing_the_layout_from_the_page(client, site):
    await client.post("/xmaslights/api/layout", form={"device": "tree", "layout": json.dumps(TWO_RUNS)})

    await client.post("/xmaslights/api/layout", form={"device": "tree", "layout": '{"runs": []}'})

    assert site.status()["tree"]["layout"] is None


@pytest.mark.parametrize(
    "form, message",
    [
        ({"device": "tree", "layout": "{oops"}, "valid JSON"),
        ({"device": "tree", "layout": '{"runs": [{"pixels": 0}]}'}, "pixels must be"),
        ({"device": "govee", "layout": json.dumps(TWO_RUNS)}, "set GOVEE_HOST"),
    ],
)
async def test_layout_errors_show_on_the_page(client, site, table, form, message):
    resp = await client.post("/xmaslights/api/layout", form=form)

    assert resp.status_code == 400
    assert message in await resp.get_data(as_text=True)
    assert table.rows == [] or all("layout" not in r["topic"] for r in table.rows)


def test_example_layout_shares_out_the_pixels():
    from blueprints.xmaslights import example_layout

    example = example_layout(50)

    assert [r["pixels"] for r in example["runs"]] == [13, 13, 12, 12]
    assert [r["angle"] for r in example["runs"]] == [0, 90, 180, 270]
    assert [r["up"] for r in example["runs"]] == [True, False, True, False]
    assert layout.validate_layout(example)
