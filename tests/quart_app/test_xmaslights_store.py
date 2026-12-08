"""Tests for xmaslights.store (issue #4, stage 3). No Postgres: the `table`
fixture (FakeTable in conftest.py) stands in for data.mqtt_messages."""
import json

import pytest

from xmaslights import store


CHASE = {"name": "warm-chase", "type": "chase", "params": {"length": 8}}


# ------------------------------------------------------------ validation

def test_validate_keeps_known_keys_only():
    clean = store.validate_pattern({**CHASE, "fps": 20, "extra": "dropped"})

    assert clean == {**CHASE, "fps": 20}


def test_validate_defaults_missing_params():
    assert store.validate_pattern({"name": "a", "type": "solid"})["params"] == {}


@pytest.mark.parametrize(
    "definition",
    [
        None,
        [],
        {"type": "solid"},
        {"name": "Warm", "type": "solid"},  # upper case
        {"name": "warm_white", "type": "solid"},  # underscore
        {"name": "x" * 41, "type": "solid"},
        {"name": "a", "type": "fireworks"},
        {"name": "a", "type": "solid", "params": [1]},
        {"name": "a", "type": "solid", "params": {"x": float("nan")}},
        {"name": "a", "type": "solid", "params": {"x": "y" * 5000}},
        {"name": "a", "type": "solid", "fps": 0},
        {"name": "a", "type": "solid", "fps": 61},
        {"name": "a", "type": "solid", "fps": "30"},
        {"name": "a", "type": "solid", "fps": True},
        {"deleted": True},
    ],
)
def test_validate_rejects(definition):
    with pytest.raises(store.PatternError):
        store.validate_pattern(definition)


# --------------------------------------------------------- save and list

async def test_save_writes_one_row_on_the_pattern_topic(table):
    saved = await store.save_pattern(table, {**CHASE, "extra": 1})

    assert saved == CHASE
    assert table.rows == [{"topic": "xmaslights/pattern/warm-chase", "payload": json.dumps(CHASE)}]


async def test_list_is_sorted_and_newest_row_wins(table):
    await store.save_pattern(table, {"name": "b", "type": "solid"})
    await store.save_pattern(table, CHASE)
    await store.save_pattern(table, {**CHASE, "params": {"length": 3}})

    patterns = await store.list_patterns(table)

    assert [p["name"] for p in patterns] == ["b", "warm-chase"]
    assert patterns[1]["params"] == {"length": 3}
    assert len(table.rows) == 3  # history kept


async def test_save_rejects_invalid_and_writes_nothing(table):
    with pytest.raises(store.PatternError):
        await store.save_pattern(table, {"name": "a", "type": "nope"})

    assert table.rows == []


async def test_get_pattern(table):
    await store.save_pattern(table, CHASE)

    assert await store.get_pattern(table, "warm-chase") == CHASE
    assert await store.get_pattern(table, "warm") is None


async def test_list_ignores_rows_that_do_not_validate(table):
    await store.save_pattern(table, CHASE)
    table.add("xmaslights/pattern/junk", "not json")
    table.add("xmaslights/pattern/odd", {"name": "odd", "type": "fireworks"})
    table.add("xmaslights/pattern/other-name", {"name": "warm-chase", "type": "solid"})
    table.add("xmaslights/pattern/", {"name": "", "type": "solid"})
    table.add("zigbee2mqtt/xmaslights/pattern/x", {"name": "x", "type": "solid"})

    assert await store.list_patterns(table) == [CHASE]


async def test_list_accepts_payloads_already_decoded(table):
    table.rows.append({"topic": "xmaslights/pattern/a", "payload": {"name": "a", "type": "solid"}})

    assert [p["name"] for p in await store.list_patterns(table)] == ["a"]


# ---------------------------------------------------------------- delete

async def test_delete_hides_the_pattern_and_keeps_history(table):
    await store.save_pattern(table, CHASE)

    assert await store.delete_pattern(table, "warm-chase") is True
    assert await store.list_patterns(table) == []
    assert json.loads(table.rows[-1]["payload"]) == {"deleted": True}


async def test_delete_unknown_pattern_writes_nothing(table):
    assert await store.delete_pattern(table, "missing") is False
    assert table.rows == []


async def test_saving_again_after_delete_brings_it_back(table):
    await store.save_pattern(table, CHASE)
    await store.delete_pattern(table, "warm-chase")

    await store.save_pattern(table, CHASE)

    assert await store.list_patterns(table) == [CHASE]


@pytest.mark.parametrize("name", ["", "Bad", "a/b", "%", None])
async def test_bad_names_are_rejected(table, name):
    with pytest.raises(store.PatternError):
        await store.get_pattern(table, name)


# ---------------------------------------------------------------- active

async def test_activate_and_read_back(table):
    await store.save_pattern(table, CHASE)

    await store.set_active(table, "tree", "warm-chase")

    assert table.rows[-1] == {
        "topic": "xmaslights/active/tree",
        "payload": json.dumps({"pattern": "warm-chase"}),
    }
    assert await store.get_active(table) == {"tree": CHASE, "govee": None}


async def test_stop_with_none(table):
    await store.save_pattern(table, CHASE)
    await store.set_active(table, "govee", "warm-chase")

    await store.set_active(table, "govee", None)

    assert (await store.get_active(table))["govee"] is None


async def test_each_device_has_its_own_pattern(table):
    await store.save_pattern(table, CHASE)
    await store.save_pattern(table, {"name": "rainbow", "type": "rainbow"})
    await store.set_active(table, "tree", "warm-chase")
    await store.set_active(table, "govee", "rainbow")
    await store.set_active(table, "tree", "rainbow")

    active = await store.get_active(table)

    assert active["tree"]["name"] == "rainbow"
    assert active["govee"]["name"] == "rainbow"


async def test_active_follows_pattern_edits(table):
    await store.save_pattern(table, CHASE)
    await store.set_active(table, "tree", "warm-chase")

    await store.save_pattern(table, {**CHASE, "params": {"length": 2}})

    assert (await store.get_active(table))["tree"]["params"] == {"length": 2}


async def test_deleted_active_pattern_reads_as_stopped(table):
    await store.save_pattern(table, CHASE)
    await store.set_active(table, "tree", "warm-chase")

    await store.delete_pattern(table, "warm-chase")

    assert (await store.get_active(table))["tree"] is None


@pytest.mark.parametrize(
    "device, name", [("lamp", None), ("tree", "missing"), ("tree", "Bad Name")]
)
async def test_set_active_rejects_unknown_device_or_pattern(table, device, name):
    with pytest.raises(store.PatternError):
        await store.set_active(table, device, name)

    assert table.rows == []


@pytest.mark.parametrize(
    "payload", ["not json", [1], {"pattern": 5}, {"pattern": "missing"}, {}]
)
async def test_invalid_active_rows_read_as_stopped(table, payload):
    await store.save_pattern(table, CHASE)
    table.add("xmaslights/active/tree", payload)

    assert (await store.get_active(table))["tree"] is None


# ------------------------------------------------------------------ seed

async def test_seed_inserts_valid_patterns_once(table):
    assert await store.seed_patterns(table) == len(store.SEED_PATTERNS)
    assert await store.seed_patterns(table) == 0

    names = [p["name"] for p in await store.list_patterns(table)]
    assert names == sorted(p["name"] for p in store.SEED_PATTERNS)


async def test_seed_does_not_return_after_patterns_are_deleted(table):
    await store.seed_patterns(table)
    for pattern in store.SEED_PATTERNS:
        await store.delete_pattern(table, pattern["name"])

    assert await store.seed_patterns(table) == 0
    assert await store.list_patterns(table) == []


# -------------------------------------------------------------- blackout

async def test_blackout_is_built_in_and_not_listed(table):
    assert await store.get_pattern(table, "blackout") == store.BLACKOUT
    assert await store.list_patterns(table) == []


async def test_blackout_can_be_made_active(table):
    await store.set_active(table, "govee", "blackout")

    assert (await store.get_active(table))["govee"] == store.BLACKOUT


async def test_blackout_cannot_be_saved_or_deleted(table):
    with pytest.raises(store.PatternError, match="built in"):
        await store.save_pattern(table, {"name": "blackout", "type": "solid"})
    with pytest.raises(store.PatternError, match="built in"):
        await store.delete_pattern(table, "blackout")

    assert table.rows == []


async def test_stored_rows_cannot_override_blackout(table):
    table.add("xmaslights/pattern/blackout", {"name": "blackout", "type": "rainbow"})
    await store.set_active(table, "tree", "blackout")

    assert (await store.get_active(table))["tree"] == store.BLACKOUT


async def test_seed_adds_new_starters_but_leaves_existing_and_deleted_ones(table):
    edited = {"name": "warm-white", "type": "solid", "params": {"colour": [1, 2, 3]}}
    await store.save_pattern(table, edited)
    await store.save_pattern(table, {"name": "rainbow", "type": "rainbow"})
    await store.delete_pattern(table, "rainbow")

    added = await store.seed_patterns(table)

    names = {p["name"] for p in await store.list_patterns(table)}
    assert added == len(store.SEED_PATTERNS) - 2
    assert "rainbow" not in names
    assert await store.get_pattern(table, "warm-white") == edited
