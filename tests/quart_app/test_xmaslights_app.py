"""Tests for the xmaslights manager, page and startup (issue #4, stage 4).
No network or Postgres: devices are opened with a fake opener, and the
store runs on FakeTable (conftest.py)."""
import asyncio
import json

import pytest

import main
from blueprints import xmaslights as page
from xmaslights import store
from xmaslights.config import DeviceConfig
from xmaslights.manager import LightManager

LAN = {"client": ("192.168.1.50", 50000)}
TREE = DeviceConfig("ddp", "192.0.2.37", 4048, 10, 30)
GOVEE = DeviceConfig("govee", "192.0.2.38", 4003, 15, 10, 20)
CHASE = {"name": "warm-chase", "type": "chase", "params": {"length": 3}}
SOLID = {"name": "red", "type": "solid", "params": {"colour": [255, 0, 0]}}


class FakeSender:
    def __init__(self, fail=False):
        self.frames = []
        self.stopped = []
        self.fail = fail

    def show(self, frame):
        if self.fail:
            raise OSError("network unreachable")
        self.frames.append(frame)
        return 0

    def stop(self, blackout=True):
        self.stopped.append(blackout)


class FakeTransport:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class Opener:
    """Fake open_sender: records devices, can fail for a given host."""

    def __init__(self, fail_host=None, failing_sender_host=None):
        self.senders = {}
        self.transports = {}
        self.fail_host = fail_host
        self.failing_sender_host = failing_sender_host

    async def __call__(self, config):
        if config.host == self.fail_host:
            raise OSError("no route to host")
        sender = FakeSender(fail=config.host == self.failing_sender_host)
        transport = FakeTransport()
        self.senders[config.host] = sender
        self.transports[config.host] = transport
        return sender, transport


async def settle():
    await asyncio.sleep(0.05)


@pytest.fixture
async def lights():
    managers = []

    async def make(configs, table=None, opener=None):
        opener = opener or Opener()
        manager = LightManager(configs, opener=opener)
        await manager.start(table)
        managers.append(manager)
        return manager, opener

    yield make
    for manager in managers:
        await manager.close()


# --------------------------------------------------------------- manager

async def test_start_opens_devices_but_plays_nothing(lights, table):
    manager, opener = await lights({"tree": TREE, "govee": GOVEE}, table)

    assert set(opener.senders) == {"192.0.2.37", "192.0.2.38"}
    assert {d: s["running"] for d, s in manager.status().items()} == {"tree": False, "govee": False}
    assert table.rows == []  # seeding is main.start_xmaslights' job


async def test_start_resumes_blackout(lights, table):
    await store.set_active(table, "tree", "blackout")

    manager, opener = await lights({"tree": TREE}, table)
    await settle()

    assert manager.status()["tree"]["pattern"] == "blackout"
    assert opener.senders["192.0.2.37"].frames[-1] == bytes(30)


async def test_start_resumes_the_active_pattern(lights, table):
    await store.save_pattern(table, CHASE)
    await store.set_active(table, "tree", "warm-chase")

    manager, opener = await lights({"tree": TREE, "govee": GOVEE}, table)
    await settle()

    assert manager.status()["tree"]["pattern"] == "warm-chase"
    assert manager.status()["tree"]["running"]
    assert opener.senders["192.0.2.37"].frames
    assert not opener.senders["192.0.2.38"].frames


async def test_start_survives_a_broken_database(lights):
    class BrokenPool:
        async def fetch(self, *args):
            raise OSError("connection refused")

    manager, opener = await lights({"tree": TREE}, BrokenPool())

    assert manager.status()["tree"]["running"] is False
    assert "192.0.2.37" in opener.senders


async def test_a_device_that_will_not_open_does_not_stop_the_other(lights):
    manager, _ = await lights({"tree": TREE, "govee": GOVEE}, opener=Opener(fail_host="192.0.2.38"))

    await manager.activate("govee", SOLID)
    await manager.activate("tree", SOLID)
    await settle()

    assert "no route to host" in manager.status()["govee"]["error"]
    assert manager.status()["govee"]["running"] is False
    assert manager.status()["tree"]["running"]


async def test_a_failing_player_is_reported_and_the_other_keeps_running(lights):
    opener = Opener(failing_sender_host="192.0.2.38")
    manager, _ = await lights({"tree": TREE, "govee": GOVEE}, opener=opener)

    await manager.activate("govee", SOLID)
    await manager.activate("tree", CHASE)
    await settle()

    assert manager.status()["govee"]["error"] == "network unreachable"
    assert manager.status()["govee"]["running"] is False
    assert manager.status()["tree"]["running"]


async def test_switching_patterns_does_not_black_out(lights):
    manager, opener = await lights({"tree": TREE})
    sender = opener.senders["192.0.2.37"]

    await manager.activate("tree", CHASE)
    await settle()
    await manager.activate("tree", SOLID)
    await settle()

    assert sender.stopped == [False]
    assert sender.frames[-1] == bytes([255, 0, 0] * 10)
    assert manager.status()["tree"]["pattern"] == "red"


async def test_stop_halts_without_blackout(lights):
    manager, opener = await lights({"tree": TREE})
    sender = opener.senders["192.0.2.37"]
    await manager.activate("tree", CHASE)
    await settle()

    await manager.stop("tree")

    assert sender.stopped == [False]
    status = manager.status()["tree"]
    assert status.pop("frames") > 0
    assert status == {
        "host": "192.0.2.37", "pattern": None, "running": False, "error": None, "layout": None,
        "answering": None, "check_error": None,
    }


async def test_blackout_keeps_streaming_black_at_2_fps(lights, monkeypatch):
    seen = []
    real_play = __import__("xmaslights.player", fromlist=["play"]).play

    async def spy_play(sender, make_frame, fps, stop, **kwargs):
        seen.append(fps)
        await real_play(sender, make_frame, fps, stop, **kwargs)

    monkeypatch.setattr("xmaslights.manager.play", spy_play)
    manager, opener = await lights({"tree": TREE})

    await manager.activate("tree", dict(store.BLACKOUT))
    await settle()

    assert seen == [2]
    assert manager.status()["tree"]["running"]
    assert opener.senders["192.0.2.37"].frames[-1] == bytes(30)


async def test_pattern_fps_is_capped_by_the_device(lights, monkeypatch):
    seen = []

    async def fake_play(sender, make_frame, fps, stop, **kwargs):
        seen.append(fps)

    monkeypatch.setattr("xmaslights.manager.play", fake_play)
    manager, _ = await lights({"govee": GOVEE})

    await manager.activate("govee", {**SOLID, "fps": 60})
    await manager.activate("govee", {**SOLID, "fps": 5})
    await manager.activate("govee", SOLID)
    await settle()

    assert seen == [10, 5, 10]


async def test_close_stops_without_blackout_and_closes_sockets(table):
    opener = Opener()
    manager = LightManager({"tree": TREE}, opener=opener)
    await manager.start()
    await manager.activate("tree", CHASE)
    await settle()

    await manager.close()

    assert opener.senders["192.0.2.37"].stopped == [False]
    assert opener.transports["192.0.2.37"].closed
    assert manager.status()["tree"]["running"] is False


# ------------------------------------------------------------------ page

@pytest.fixture
async def site(app, table, lights):
    """App with a tree (no Govee) set up, on a FakeTable with one pattern."""
    app.config["PG_POOL"] = table
    await store.save_pattern(table, CHASE)
    manager, opener = await lights({"tree": TREE}, table)
    app.config["XMASLIGHTS"] = manager
    return manager, opener.senders["192.0.2.37"]


async def test_page_lists_devices_and_patterns(client, site):
    resp = await client.get("/xmaslights", scope_base=LAN)
    html = await resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert "warm-chase" in html
    assert "Play on Tree" in html
    assert "Play on Govee" not in html
    assert "not set up: set GOVEE_HOST" in html


async def test_page_works_with_no_lights_set_up(client, table, app):
    app.config["PG_POOL"] = table

    resp = await client.get("/xmaslights")

    assert resp.status_code == 200
    assert "not set up: set WLED_HOST" in await resp.get_data(as_text=True)


async def test_activate_from_the_lan(client, site, table):
    manager, sender = site

    resp = await client.post(
        "/xmaslights/api/activate", form={"device": "tree", "pattern": "warm-chase"}, scope_base=LAN
    )
    await settle()

    assert resp.status_code == 303
    assert resp.headers["Location"].endswith("/xmaslights")
    assert (await store.get_active(table))["tree"]["name"] == "warm-chase"
    assert manager.status()["tree"]["running"]
    assert sender.frames


async def test_activate_keeps_streaming_after_the_request(client, site):
    manager, sender = site

    await client.post("/xmaslights/api/activate", form={"device": "tree", "pattern": "warm-chase"})
    await asyncio.sleep(0.3)

    # 30 fps for 0.3 s: about 9 frames, not just the first one
    assert len(sender.frames) >= 6, len(sender.frames)
    assert manager.status()["tree"]["frames"] == len(sender.frames)


@pytest.mark.parametrize(
    "form, message",
    [
        ({"device": "tree", "pattern": "missing"}, "no pattern called"),
        ({"device": "govee", "pattern": "warm-chase"}, "set GOVEE_HOST"),
        ({"device": "lamp", "pattern": "warm-chase"}, "device must be one of"),
        ({"pattern": "warm-chase"}, "device must be one of"),
    ],
)
async def test_activate_errors_show_on_the_page(client, site, table, form, message):
    rows_before = len(table.rows)

    resp = await client.post("/xmaslights/api/activate", form=form)

    assert resp.status_code == 400
    assert message in await resp.get_data(as_text=True)
    assert len(table.rows) == rows_before


async def test_stop_clears_the_active_pattern_without_blackout(client, site, table):
    manager, sender = site
    await client.post("/xmaslights/api/activate", form={"device": "tree", "pattern": "warm-chase"})
    await settle()

    resp = await client.post("/xmaslights/api/stop", form={"device": "tree"})

    assert resp.status_code == 303
    assert (await store.get_active(table))["tree"] is None
    assert sender.stopped == [False]


async def test_blackout_plays_the_built_in_pattern_and_is_saved(client, site, table):
    manager, sender = site
    await client.post("/xmaslights/api/activate", form={"device": "tree", "pattern": "warm-chase"})
    await settle()

    resp = await client.post("/xmaslights/api/blackout", form={"device": "tree"})
    await settle()

    assert resp.status_code == 303
    assert manager.status()["tree"]["pattern"] == "blackout"
    assert manager.status()["tree"]["running"]
    assert sender.frames[-1] == bytes(30)
    assert (await store.get_active(table))["tree"]["name"] == "blackout"


@pytest.mark.parametrize(
    "path, form",
    [
        ("/xmaslights/api/patterns", {"definition": json.dumps(store.BLACKOUT)}),
        ("/xmaslights/api/patterns/blackout/delete", {}),
    ],
)
async def test_blackout_cannot_be_saved_or_deleted(client, site, path, form):
    resp = await client.post(path, form=form)

    assert resp.status_code == 400
    assert "built in" in await resp.get_data(as_text=True)


async def test_save_new_pattern(client, site, table):
    definition = json.dumps({"name": "blue", "type": "solid", "params": {"colour": [0, 0, 255]}})

    resp = await client.post("/xmaslights/api/patterns", form={"definition": definition})

    assert resp.status_code == 303
    assert await store.get_pattern(table, "blue")


@pytest.mark.parametrize(
    "definition, message",
    [("{not json", "valid JSON"), ('{"name": "x", "type": "fireworks"}', "type must be one of")],
)
async def test_save_errors_show_on_the_page(client, site, definition, message):
    resp = await client.post("/xmaslights/api/patterns", form={"definition": definition})

    assert resp.status_code == 400
    assert message in await resp.get_data(as_text=True)


async def test_editing_a_playing_pattern_updates_the_lights(client, site):
    manager, sender = site
    await client.post("/xmaslights/api/activate", form={"device": "tree", "pattern": "warm-chase"})
    await settle()

    edited = {"name": "warm-chase", "type": "solid", "params": {"colour": [0, 9, 0]}}
    await client.post("/xmaslights/api/patterns", form={"definition": json.dumps(edited)})
    await settle()

    assert sender.frames[-1] == bytes([0, 9, 0] * 10)


async def test_delete_stops_devices_playing_it(client, site, table):
    manager, sender = site
    await client.post("/xmaslights/api/activate", form={"device": "tree", "pattern": "warm-chase"})
    await settle()

    resp = await client.post("/xmaslights/api/patterns/warm-chase/delete")

    assert resp.status_code == 303
    assert await store.get_pattern(table, "warm-chase") is None
    assert manager.status()["tree"]["running"] is False


@pytest.mark.parametrize("name", ["missing", "Bad"])
async def test_delete_unknown_or_bad_name(client, site, name):
    resp = await client.post(f"/xmaslights/api/patterns/{name}/delete")

    assert resp.status_code == 400


@pytest.mark.parametrize(
    "path",
    ["/xmaslights/api/activate", "/xmaslights/api/stop", "/xmaslights/api/blackout",
     "/xmaslights/api/patterns", "/xmaslights/api/patterns/warm-chase/delete"],
)
async def test_actions_are_post_only(client, site, path):
    assert (await client.get(path)).status_code == 405


async def test_status_json(client, site):
    resp = await client.get("/xmaslights/api/status", scope_base=LAN)
    data = await resp.get_json()

    assert data["devices"]["tree"]["host"] == "192.0.2.37"
    # seeding is main.start_xmaslights' job, so only the saved pattern
    assert [p["name"] for p in data["patterns"]] == ["warm-chase"]


async def test_landing_page_links_to_the_lights(client, pool):
    html = await (await client.get("/")).get_data(as_text=True)

    assert 'href="/xmaslights"' in html


# --------------------------------------------------------------- startup

async def test_startup_with_no_hosts_still_seeds_patterns(app, table, monkeypatch):
    async def pool():
        return table

    monkeypatch.setattr(main, "load_config", lambda: {})
    monkeypatch.setattr(main, "get_pool", pool)

    await main.start_xmaslights()

    assert app.config["XMASLIGHTS"].devices == {}
    assert len(await store.list_patterns(table)) == len(store.SEED_PATTERNS)


async def test_startup_seeds_then_resumes(app, table, monkeypatch):
    opener = Opener()

    async def pool():
        return table

    monkeypatch.setattr(main, "load_config", lambda: {"tree": TREE})
    monkeypatch.setattr(main, "get_pool", pool)
    monkeypatch.setattr(main, "LightManager", lambda configs: LightManager(configs, opener=opener))
    await store.set_active(table, "tree", "blackout")

    await main.start_xmaslights()
    try:
        assert len(await store.list_patterns(table)) == len(store.SEED_PATTERNS)
        assert app.config["XMASLIGHTS"].status()["tree"]["pattern"] == "blackout"
    finally:
        await app.config["XMASLIGHTS"].close()


async def test_startup_without_database_still_opens_devices(app, monkeypatch):
    opener = Opener()

    async def no_pool():
        raise OSError("connection refused")

    monkeypatch.setattr(main, "load_config", lambda: {"tree": TREE})
    monkeypatch.setattr(main, "get_pool", no_pool)
    monkeypatch.setattr(main, "LightManager", lambda configs: LightManager(configs, opener=opener))

    async with app.app_context():
        await main.start_xmaslights()
    try:
        assert "192.0.2.37" in opener.senders
        assert app.config["XMASLIGHTS"].status()["tree"]["running"] is False
    finally:
        await app.config["XMASLIGHTS"].close()


def test_page_module_uses_the_shared_device_list():
    assert set(page.DEVICE_LABELS) == set(store.DEVICES)
