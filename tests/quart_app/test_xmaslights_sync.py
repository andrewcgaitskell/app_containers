"""Tests for synced patterns and the Govee status check. The status query
is tested against a fake device on 127.0.0.1; nothing else touches the
network, and no test talks to Postgres."""
import asyncio
import json
import socket

import pytest

from xmaslights import govee, player, store
from xmaslights.config import DeviceConfig
from xmaslights.manager import LightManager

TREE = DeviceConfig("ddp", "192.0.2.37", 4048, 10, 30)
GOVEE = DeviceConfig("govee", "192.0.2.38", 4003, 15, 10, 20)
CYCLE = next(p for p in store.SEED_PATTERNS if p["name"] == "colour-cycle")
SOLID = {"name": "red", "type": "solid", "params": {"colour": [255, 0, 0]}}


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


class Ticks:
    """A clock that only moves when told to."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
async def make_manager():
    made = []

    async def make(configs=None, table=None, **kwargs):
        kwargs.setdefault("opener", opener)
        manager = LightManager(configs or {"tree": TREE, "govee": GOVEE}, **kwargs)
        await manager.start(table)
        made.append(manager)
        return manager

    yield make
    for manager in made:
        await manager.close()


# ------------------------------------------------------------ play origin

async def test_play_counts_t_from_a_given_origin():
    stop = asyncio.Event()
    times = []

    def make_frame(t):
        times.append(t)
        stop.set()
        return b""

    class Sender(FakeSender):
        pass

    await player.play(Sender(), make_frame, fps=10, stop=stop, clock=lambda: 50.0, origin=42.0)

    assert times == [8.0]


# ------------------------------------------------------------------ sync

async def test_playing_a_running_pattern_joins_its_clock(make_manager):
    clock = Ticks()
    manager = await make_manager(clock=clock)

    await manager.activate("tree", CYCLE)
    clock.now += 7
    await manager.activate("govee", CYCLE)

    assert manager.devices["govee"].origin == manager.devices["tree"].origin == 1000.0


async def test_a_different_pattern_gets_its_own_clock(make_manager):
    clock = Ticks()
    manager = await make_manager(clock=clock)

    await manager.activate("tree", CYCLE)
    clock.now += 7
    await manager.activate("govee", SOLID)

    assert manager.devices["govee"].origin == 1007.0


async def test_an_edited_pattern_does_not_join_the_old_clock(make_manager):
    clock = Ticks()
    manager = await make_manager(clock=clock)
    await manager.activate("tree", CYCLE)
    clock.now += 7

    await manager.activate("govee", {**CYCLE, "params": {"spread": 0, "speed": 0.5}})

    assert manager.devices["govee"].origin == 1007.0


async def test_activate_all_starts_every_device_on_one_clock(make_manager):
    clock = Ticks()
    manager = await make_manager(clock=clock)
    await manager.activate("tree", SOLID)
    clock.now += 3

    await manager.activate_all(CYCLE)

    assert {d.origin for d in manager.devices.values()} == {1003.0}
    assert {s["pattern"] for s in manager.status().values()} == {"colour-cycle"}


async def test_restart_resumes_devices_in_step(make_manager, table):
    await store.save_pattern(table, CYCLE)
    await store.save_pattern(table, SOLID)
    await store.set_active(table, "tree", "colour-cycle")
    await store.set_active(table, "govee", "red")

    manager = await make_manager(table=table, clock=Ticks())

    assert manager.devices["tree"].origin == manager.devices["govee"].origin == 1000.0


async def test_changing_layout_keeps_the_clock(make_manager):
    clock = Ticks()
    manager = await make_manager(clock=clock)
    await manager.activate_all(CYCLE)
    clock.now += 5

    await manager.set_layout("tree", {"runs": [{"pixels": 10, "angle": 0, "up": False,
                                                "low": 0, "high": 1}]})

    assert manager.devices["tree"].origin == manager.devices["govee"].origin == 1000.0


async def test_synced_devices_show_the_same_colour_at_the_same_moment():
    """colour-cycle is one colour at a time; with a shared origin both
    devices render the same colour for the same moment, whatever their
    pixel counts."""
    from xmaslights.patterns import render

    tree_frame = render(CYCLE, 12.3, 10)
    govee_frame = render(CYCLE, 12.3, 15)

    assert set(tree_frame[i:i + 3] for i in range(0, 30, 3)) == {govee_frame[:3]}
    assert set(govee_frame[i:i + 3] for i in range(0, 45, 3)) == {govee_frame[:3]}


# --------------------------------------------------------- status check

async def test_monitor_reports_answering_and_not_answering(make_manager):
    replies = [{"onOff": 1}, None]

    async def checker(config):
        return replies.pop(0) if replies else None

    manager = await make_manager(checker=checker, check_every=0.01)
    await asyncio.sleep(0.005)
    first = manager.status()["govee"]["answering"]
    await asyncio.sleep(0.03)

    assert first is True
    assert manager.status()["govee"]["answering"] is False
    assert manager.status()["tree"]["answering"] is None  # WLED isn't checked


async def test_monitor_reports_a_check_that_cannot_run(make_manager):
    async def checker(config):
        raise OSError("address already in use")

    manager = await make_manager(checker=checker, check_every=0.01)
    await asyncio.sleep(0.005)

    assert manager.status()["govee"]["answering"] is None
    assert manager.status()["govee"]["check_error"] == "address already in use"


async def test_checks_can_be_turned_off(make_manager):
    async def checker(config):
        raise AssertionError("should not be called")

    manager = await make_manager(checker=checker, check_every=0)
    await asyncio.sleep(0.01)

    assert manager.devices["govee"].monitor is None


async def test_close_stops_the_monitor(make_manager):
    calls = []

    async def checker(config):
        calls.append(1)
        return {}

    manager = await make_manager(checker=checker, check_every=0.01)
    await asyncio.sleep(0.005)
    await manager.close()
    count = len(calls)
    await asyncio.sleep(0.03)

    assert len(calls) == count


@pytest.mark.parametrize(
    "data, expected",
    [
        (b'{"msg": {"cmd": "devStatus", "data": {"onOff": 1}}}', {"onOff": 1}),
        (b'{"msg": {"cmd": "scan", "data": {}}}', {}),
        (b"not json", {}),
        (b"[1, 2]", {}),
        (b'{"msg": {"cmd": "devStatus", "data": "x"}}', {}),
    ],
)
def test_parse_status(data, expected):
    assert govee.parse_status(data) == expected


@pytest.fixture
async def fake_govee():
    """A UDP socket on 127.0.0.1 standing in for the string: it answers
    devStatus with `reply` (None: stays silent) to wherever it came from."""
    loop = asyncio.get_running_loop()
    received = []

    class Device(asyncio.DatagramProtocol):
        reply = b'{"msg": {"cmd": "devStatus", "data": {"onOff": 1, "brightness": 80}}}'

        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            received.append(json.loads(data))
            if self.reply is not None:
                self.transport.sendto(self.reply, addr)

    transport, device = await loop.create_datagram_endpoint(Device, local_addr=("127.0.0.1", 0))
    device.port = transport.get_extra_info("sockname")[1]
    device.received = received
    yield device
    transport.close()


async def test_query_status_gets_the_reply(fake_govee):
    data = await govee.query_status("127.0.0.1", port=fake_govee.port, reply_port=0, timeout=1)

    assert data == {"onOff": 1, "brightness": 80}
    assert fake_govee.received == [{"msg": {"cmd": "devStatus", "data": {}}}]


async def test_query_status_none_when_silent(fake_govee):
    fake_govee.reply = None

    assert await govee.query_status("127.0.0.1", port=fake_govee.port, reply_port=0, timeout=0.1) is None


async def test_query_status_raises_when_the_reply_port_is_taken(fake_govee):
    taken = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    taken.bind(("0.0.0.0", 0))
    try:
        with pytest.raises(OSError):
            await govee.query_status("127.0.0.1", port=fake_govee.port,
                                     reply_port=taken.getsockname()[1], timeout=0.1)
    finally:
        taken.close()


# ------------------------------------------------------------------ page

@pytest.fixture
async def site(app, table, make_manager):
    app.config["PG_POOL"] = table
    await store.save_pattern(table, CYCLE)
    manager = await make_manager(table=table)
    app.config["XMASLIGHTS"] = manager
    return manager


async def test_play_on_both(client, site, table):
    resp = await client.post("/xmaslights/api/activate", form={"device": "all", "pattern": "colour-cycle"})

    assert resp.status_code == 303
    active = await store.get_active(table)
    assert active["tree"]["name"] == active["govee"]["name"] == "colour-cycle"
    assert site.devices["tree"].origin == site.devices["govee"].origin


async def test_play_on_both_unknown_pattern_changes_nothing(client, site, table):
    rows = len(table.rows)

    resp = await client.post("/xmaslights/api/activate", form={"device": "all", "pattern": "missing"})

    assert resp.status_code == 400
    assert len(table.rows) == rows


async def test_play_on_both_needs_a_light(client, app, table):
    app.config["PG_POOL"] = table
    await store.save_pattern(table, CYCLE)

    resp = await client.post("/xmaslights/api/activate", form={"device": "all", "pattern": "colour-cycle"})

    assert resp.status_code == 400
    assert "no lights are set up" in await resp.get_data(as_text=True)


async def test_page_has_play_on_both_only_with_two_lights(client, app, table, make_manager):
    app.config["PG_POOL"] = table
    await store.save_pattern(table, CYCLE)
    app.config["XMASLIGHTS"] = await make_manager({"tree": TREE})

    html = await (await client.get("/xmaslights")).get_data(as_text=True)
    assert "Play on both" not in html

    app.config["XMASLIGHTS"] = await make_manager()
    html = await (await client.get("/xmaslights")).get_data(as_text=True)
    assert "Play on both" in html


@pytest.mark.parametrize(
    "answering, check_error, text",
    [
        (False, None, "check LAN Control is on in the Govee app"),
        (True, None, "Answering on the LAN"),
        (None, "address already in use", "Status check unavailable: address already in use"),
    ],
)
async def test_page_shows_the_govee_check(client, site, answering, check_error, text):
    site.devices["govee"].answering = answering
    site.devices["govee"].check_error = check_error

    html = await (await client.get("/xmaslights")).get_data(as_text=True)

    assert text in html


def test_colour_cycle_starter_is_valid():
    assert store.validate_pattern(CYCLE)["params"]["spread"] == 0
