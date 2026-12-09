"""Tests for the xmaslights library (issue #4, stage 2). No network: senders
get a fake transport, and open_sender a fake event loop."""
import asyncio
import base64
import json

import pytest

from xmaslights import config, ddp, govee, patterns, player


class FakeTransport:
    def __init__(self):
        self.sent = []

    def sendto(self, data):
        self.sent.append(data)


def ptreal_packets(datagram):
    """The decoded 20-byte packets inside one ptReal message."""
    msg = json.loads(datagram)["msg"]
    assert msg["cmd"] == "ptReal"
    return [base64.b64decode(p) for p in msg["data"]["command"]]


# ------------------------------------------------------------------- DDP

def test_ddp_header_for_200_pixels():
    [packet] = ddp.build_ddp_packets(bytes(600), seq=1)

    assert packet[:10].hex(" ") == "41 01 0b 01 00 00 00 00 02 58"
    assert len(packet) == 610


def test_ddp_splits_long_frames_with_push_only_on_last():
    first, last = ddp.build_ddp_packets(bytes(1800), seq=2)

    assert first[:10].hex(" ") == "40 02 0b 01 00 00 00 00 05 a0"
    assert last[:10].hex(" ") == "41 02 0b 01 00 00 05 a0 01 68"
    assert len(first) - 10 + len(last) - 10 == 1800


def test_ddp_rejects_partial_pixels():
    with pytest.raises(ValueError):
        ddp.build_ddp_packets(bytes(4), seq=1)


def test_ddp_sequence_runs_1_to_15_and_wraps():
    transport = FakeTransport()
    sender = ddp.DdpSender(transport, 1)

    for _ in range(16):
        sender.show(bytes(3))

    assert [p[1] for p in transport.sent] == list(range(1, 16)) + [1]


def test_ddp_stop_blacks_out_every_pixel():
    transport = FakeTransport()
    sender = ddp.DdpSender(transport, 200)

    sender.stop()

    [packet] = transport.sent
    assert packet[10:] == bytes(600)


def test_ddp_stop_without_blackout_sends_nothing():
    transport = FakeTransport()

    ddp.DdpSender(transport, 200).stop(blackout=False)

    assert transport.sent == []


# ----------------------------------------------------------------- Govee

def test_govee_packet_matches_stage_0b_bytes():
    packet = govee.build_govee_packet([0], (255, 0, 0))

    assert packet.hex(" ") == "33 05 15 01 ff 00 00 00 00 00 00 00 01 00 00 00 00 00 00 dc"


@pytest.mark.parametrize(
    "bulbs, mask",
    [([0], "01 00"), ([7], "80 00"), ([8], "00 01"), (range(15), "ff 7f"), ([0, 14], "01 40")],
)
def test_govee_bulb_mask(bulbs, mask):
    packet = govee.build_govee_packet(bulbs, (0, 0, 0))

    assert packet[12:14].hex(" ") == mask


@pytest.mark.parametrize("bulbs", [[0], range(15), [3, 9]])
def test_govee_checksum_is_xor_of_first_19_bytes(bulbs):
    packet = govee.build_govee_packet(bulbs, (12, 200, 7))
    checksum = 0
    for byte in packet[:19]:
        checksum ^= byte

    assert len(packet) == 20
    assert packet[19] == checksum


@pytest.mark.parametrize("index", [-1, 16])
def test_govee_rejects_bulbs_out_of_range(index):
    with pytest.raises(ValueError):
        govee.build_govee_packet([index], (0, 0, 0))


def test_govee_sender_turns_on_then_sends_one_message_per_colour():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3)

    sender.show(bytes([255, 0, 0, 0, 0, 0, 255, 0, 0]))

    turn, *rest = transport.sent
    assert json.loads(turn) == {"msg": {"cmd": "turn", "data": {"value": 1}}}
    assert [ptreal_packets(m) for m in rest] == [
        [govee.build_govee_packet([1], (0, 0, 0))],
        [govee.build_govee_packet([0, 2], (255, 0, 0))],
    ]


def test_govee_sender_skips_unchanged_frames():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3)
    sender.show(bytes(9))
    transport.sent.clear()

    sender.show(bytes(9))

    assert transport.sent == []


def test_govee_sender_combine_sends_one_message():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3, combine=True)
    sender.show(bytes(9))
    transport.sent.clear()

    sender.show(bytes([1, 1, 1, 2, 2, 2, 0, 0, 0]))

    [only] = transport.sent
    assert len(ptreal_packets(only)) == 2


def test_govee_stop_blacks_out_all_bulbs_and_turns_on_again_next_time():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 15)
    sender.show(bytes(45))
    transport.sent.clear()

    sender.stop()
    sender.show(bytes(45))

    assert ptreal_packets(transport.sent[0]) == [govee.build_govee_packet(range(15), (0, 0, 0))]
    assert json.loads(transport.sent[1])["msg"]["cmd"] == "turn"


def test_govee_show_returns_hold_off_for_the_messages_sent():
    sender = govee.GoveeSender(FakeTransport(), 3, max_msgs_per_sec=20)

    # turn + 2 colours = 3 messages at 20/s
    assert sender.show(bytes([255, 0, 0, 0, 0, 0, 255, 0, 0])) == pytest.approx(0.15)
    # nothing changed: no messages, no hold-off
    assert sender.show(bytes([255, 0, 0, 0, 0, 0, 255, 0, 0])) == 0
    # chase step: one bulb off, one on = 2 messages
    assert sender.show(bytes([0, 0, 0, 255, 0, 0, 255, 0, 0])) == pytest.approx(0.1)


def test_govee_rainbow_frame_is_capped_at_the_burst_limit():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 15, max_msgs_per_sec=20)
    sender.show(bytes(45))
    transport.sent.clear()

    hold = sender.show(patterns.rainbow(0, 15, {}))

    assert len(transport.sent) == 2  # not 15 in one burst
    assert hold == pytest.approx(2 / 20)


def test_govee_pending_bulbs_go_in_later_frames_longest_waiting_first():
    """A frame with more colours than the burst limit: the bulbs left out
    go first next time, so reds and yellows aren't always the ones lost."""
    clock = FakeClock()
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 15, max_burst=2, clock=clock)
    frame = patterns.rainbow(0, 15, {})  # 15 different colours
    seen = []

    for _ in range(8):
        clock.now += 0.1
        transport.sent.clear()
        sender.show(frame)
        sent = [p for m in transport.sent if json.loads(m)["msg"]["cmd"] == "ptReal"
                for p in ptreal_packets(m)]
        seen.append({bulb for p in sent for bulb in range(15)
                     if (p[12] | p[13] << 8) >> bulb & 1})

    assert all(len(bulbs) <= 2 for bulbs in seen)
    assert set().union(*seen) == set(range(15))  # every bulb got its turn
    assert len(set().union(*seen[:7])) == 14  # 7 frames x 2: no bulb sent twice yet
    assert sender.state == [tuple(frame[3 * i:3 * i + 3]) for i in range(15)]


def test_govee_burst_limit_is_respected_by_resends():
    clock = FakeClock()
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 15, clock=clock)
    frame = patterns.rainbow(0, 15, {})
    for _ in range(10):
        clock.now += 0.1
        sender.show(frame)
    transport.sent.clear()

    clock.now += 2.5  # resend due
    sender.show(frame)

    assert len(transport.sent) == 2


def test_govee_combine_packs_up_to_12_colours_in_one_message():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 15, combine=True)
    sender.show(bytes(45))
    transport.sent.clear()

    sender.show(patterns.rainbow(0, 15, {}))
    sender.show(patterns.rainbow(0, 15, {}))

    first, second = (len(ptreal_packets(m)) for m in transport.sent)
    assert (first, second) == (12, 3)


def test_govee_message_limit_zero_means_no_hold_off():
    sender = govee.GoveeSender(FakeTransport(), 3, max_msgs_per_sec=0)

    assert sender.show(bytes([1] * 9)) == 0


def test_ddp_show_never_holds_off():
    assert ddp.DdpSender(FakeTransport(), 2).show(bytes(6)) == 0


class FakeClock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


def test_govee_resends_the_whole_frame_every_2_seconds():
    clock = FakeClock()
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3, clock=clock)
    black = bytes(9)
    sender.show(black)
    transport.sent.clear()

    clock.now += 1.9
    sender.show(black)
    assert transport.sent == []  # unchanged, resend not due

    clock.now += 0.2
    hold = sender.show(black)
    # one message for all three bulbs, no "turn"
    assert [ptreal_packets(m) for m in transport.sent] == [
        [govee.build_govee_packet([0, 1, 2], (0, 0, 0))]
    ]
    assert hold == pytest.approx(1 / 20)


def test_govee_resend_can_be_turned_off():
    clock = FakeClock()
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3, resend_every=0, clock=clock)
    sender.show(bytes(9))
    transport.sent.clear()

    clock.now += 60
    sender.show(bytes(9))

    assert transport.sent == []


def test_govee_ready_at_is_when_the_hold_off_ends():
    clock = FakeClock(10.0)
    sender = govee.GoveeSender(FakeTransport(), 3, clock=clock)

    sender.show(bytes([255, 0, 0, 0, 0, 0, 255, 0, 0]))  # turn + 2 colours

    assert sender.ready_at == pytest.approx(10.15)

    clock.now = 11.0
    sender.stop()

    assert sender.ready_at == pytest.approx(11.05)


def colorwc(datagram):
    msg = json.loads(datagram)["msg"]
    assert msg["cmd"] == "colorwc"
    return msg["data"]


def test_govee_single_colour_frame_uses_colorwc():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3)

    hold = sender.show(bytes([0, 255, 160] * 3))  # turquoise

    turn, only = transport.sent
    assert json.loads(turn)["msg"]["cmd"] == "turn"
    assert colorwc(only) == {"color": {"r": 0, "g": 255, "b": 160}, "colorTemInKelvin": 0}
    assert hold == pytest.approx(2 / 20)


def test_govee_unchanged_single_colour_sends_nothing_until_resend():
    clock = FakeClock()
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3, clock=clock)
    sender.show(bytes([128, 0, 255] * 3))
    transport.sent.clear()

    sender.show(bytes([128, 0, 255] * 3))
    assert transport.sent == []

    clock.now += 2.5
    sender.show(bytes([128, 0, 255] * 3))
    assert [colorwc(m)["color"] for m in transport.sent] == [{"r": 128, "g": 0, "b": 255}]


def test_govee_black_and_mixed_frames_still_use_ptreal():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3)
    sender.show(bytes([9, 9, 9] * 3))
    transport.sent.clear()

    sender.show(bytes(9))  # all black
    sender.show(bytes([1, 2, 3, 0, 0, 0, 0, 0, 0]))  # mixed: only bulb 0 changes

    assert [ptreal_packets(m) for m in transport.sent] == [
        [govee.build_govee_packet([0, 1, 2], (0, 0, 0))],
        [govee.build_govee_packet([0], (1, 2, 3))],
    ]


def test_govee_mixed_then_single_colour_switches_to_colorwc():
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 3)
    sender.show(bytes([1, 2, 3, 0, 0, 0, 0, 0, 0]))
    transport.sent.clear()

    sender.show(bytes([255, 0, 255] * 3))

    [only] = transport.sent
    assert colorwc(only)["color"] == {"r": 255, "g": 0, "b": 255}


@pytest.mark.parametrize(
    "frame, bulbs, expected",
    [
        (bytes([5, 6, 7] * 4), 4, (5, 6, 7)),
        (bytes([5, 6, 7] * 3 + [5, 6, 8]), 4, None),
        (bytes([5, 6, 7] * 3 + [9, 9, 9]), 3, (5, 6, 7)),  # 4th pixel isn't a bulb
    ],
)
def test_uniform_colour(frame, bulbs, expected):
    assert govee.uniform_colour(frame, bulbs) == expected


def test_govee_sender_rejects_too_many_bulbs():
    with pytest.raises(ValueError):
        govee.GoveeSender(FakeTransport(), 17)


# -------------------------------------------------------------- patterns

def pixels(frame):
    return [tuple(frame[i:i + 3]) for i in range(0, len(frame), 3)]


@pytest.mark.parametrize("name", sorted(patterns.PATTERNS))
@pytest.mark.parametrize("n", [1, 15, 200])
def test_every_pattern_gives_3_bytes_per_pixel(name, n):
    for t in (0, 0.5, 123.4):
        assert len(patterns.PATTERNS[name](t, n, {})) == 3 * n


@pytest.mark.parametrize("name", sorted(patterns.PATTERNS))
def test_every_pattern_is_repeatable(name):
    params = {"speed": 2}

    assert patterns.PATTERNS[name](3.7, 50, params) == patterns.PATTERNS[name](3.7, 50, params)


def test_solid():
    assert pixels(patterns.solid(0, 3, {"colour": [1, 2, 3]})) == [(1, 2, 3)] * 3


def test_bad_params_fall_back_to_defaults_and_colours_are_clamped():
    assert pixels(patterns.solid(0, 1, {"colour": "red"})) == [patterns.WARM]
    assert pixels(patterns.solid(0, 1, {"colour": [300, -5, 10]})) == [(255, 0, 10)]
    assert len(patterns.chase(0, 10, {"length": "long", "speed": None})) == 30


def test_chase_head_moves_at_speed_with_fading_tail():
    params = {"colour": [200, 0, 0], "length": 4, "speed": 10}

    frame = pixels(patterns.chase(0.5, 20, params))  # head at pixel 5

    assert frame[5] == (200, 0, 0)
    assert frame[4] == (150, 0, 0)
    assert frame[2] == (50, 0, 0)
    assert frame[1] == (0, 0, 0)
    assert frame[6] == (0, 0, 0)


def test_chase_wraps_round_the_chain():
    frame = pixels(patterns.chase(0, 10, {"colour": [100, 100, 100], "length": 3}))

    assert [i for i, p in enumerate(frame) if p != (0, 0, 0)] == [0, 8, 9]


def test_chase_without_fade_has_only_two_colours():
    params = {"colour": [255, 0, 0], "background": [0, 60, 0], "length": 4, "fade": False}

    frame = pixels(patterns.chase(0.3, 20, params))

    assert set(frame) == {(255, 0, 0), (0, 60, 0)}
    assert frame.count((255, 0, 0)) == 4


def test_chain_relative_chase_matches_on_tree_and_govee():
    params = {"length_share": 0.2, "lap_seconds": 10, "fade": False, "colour": [9, 9, 9]}

    for t in (0, 2.5, 5, 7.5):
        tree = pixels(patterns.chase(t, 50, params))
        bulbs = pixels(patterns.chase(t, 15, params))
        assert tree.count((9, 9, 9)) == 10 and bulbs.count((9, 9, 9)) == 3
        # the head is at the same share of the way along both chains
        tree_head = max(i for i, p in enumerate(tree) if p == (9, 9, 9) and tree[(i + 1) % 50] != p)
        bulb_head = max(i for i, p in enumerate(bulbs) if p == (9, 9, 9) and bulbs[(i + 1) % 15] != p)
        assert abs(tree_head / 50 - bulb_head / 15) < 0.1


def test_chase_lap_seconds_zero_stands_still():
    params = {"lap_seconds": 0, "length": 2, "fade": False, "colour": [1, 1, 1]}

    assert patterns.chase(0, 10, params) == patterns.chase(99, 10, params)


def test_crisp_chase_on_govee_needs_two_messages_a_step_and_never_falls_behind():
    clock = FakeClock()
    transport = FakeTransport()
    sender = govee.GoveeSender(transport, 15, clock=clock)
    params = {"colour": [255, 0, 0], "background": [0, 60, 0],
              "length_share": 0.2, "lap_seconds": 12, "fade": False}
    sender.show(patterns.chase(0, 15, params))

    for step in range(1, 120):  # 12 s at 10 fps, under the 2 s resend
        clock.now += 0.1
        transport.sent.clear()
        frame = patterns.chase(step / 10, 15, params)
        sender.show(frame)
        assert len(transport.sent) <= 2
        assert sender.state == [tuple(frame[3 * i:3 * i + 3]) for i in range(15)]


def test_rainbow_starts_red_and_spreads_hues():
    frame = pixels(patterns.rainbow(0, 6, {}))

    assert frame[0] == (255, 0, 0)
    assert len(set(frame)) == 6


def test_twinkle_density_zero_is_all_background():
    params = {"density": 0, "background": [1, 2, 3]}

    assert set(pixels(patterns.twinkle(5, 100, params))) == {(1, 2, 3)}


def test_twinkle_density_sets_roughly_the_share_lit():
    lit = [
        sum(p != (0, 0, 0) for p in pixels(patterns.twinkle(t / 10, 200, {"density": 0.2})))
        for t in range(50)
    ]

    assert 0.1 < sum(lit) / (50 * 200) < 0.3


def test_render_uses_the_definition_type_and_params():
    frame = patterns.render({"type": "solid", "params": {"colour": [9, 9, 9]}}, 0, 2)

    assert frame == bytes([9] * 6)


def test_render_tolerates_missing_or_bad_params():
    assert len(patterns.render({"type": "rainbow"}, 0, 4)) == 12
    assert len(patterns.render({"type": "chase", "params": [1, 2]}, 0, 4)) == 12


def test_render_unknown_type_raises():
    with pytest.raises(KeyError):
        patterns.render({"type": "fireworks"}, 0, 4)


# ---------------------------------------------------------------- config

def test_no_hosts_means_no_devices():
    assert config.load_config({}) == {}


def test_defaults_when_only_hosts_are_set():
    devices = config.load_config({"WLED_HOST": "192.0.2.37", "GOVEE_HOST": " 192.0.2.38 "})

    assert devices == {
        "tree": config.DeviceConfig("ddp", "192.0.2.37", 4048, 200, 30),
        "govee": config.DeviceConfig("govee", "192.0.2.38", 4003, 15, 10, 20),
    }


def test_numbers_are_read_and_bad_ones_fall_back():
    devices = config.load_config({
        "WLED_HOST": "192.0.2.37",
        "WLED_PIXEL_COUNT": "50",
        "WLED_FPS": "fast",
        "GOVEE_HOST": "192.0.2.38",
        "GOVEE_BULB_COUNT": "20",  # over the 16-bulb mask
        "GOVEE_PORT": "4004",
    })

    assert devices["tree"].count == 50
    assert devices["tree"].fps == 30
    assert devices["govee"].count == 15
    assert devices["govee"].port == 4004


@pytest.mark.parametrize("raw, expected", [("10", 10), ("0", 0), ("lots", 20), ("-1", 20)])
def test_govee_message_limit_is_read(raw, expected):
    devices = config.load_config(
        {"WLED_HOST": "192.0.2.37", "GOVEE_HOST": "192.0.2.38", "GOVEE_MAX_MSGS_PER_SEC": raw}
    )

    assert devices["govee"].max_msgs_per_sec == expected
    assert devices["tree"].max_msgs_per_sec == 0


# ---------------------------------------------------------------- player

class RecordingSender:
    def __init__(self, stop_after=None, stop_event=None):
        self.frames = []
        self.stopped = []
        self.stop_after = stop_after
        self.stop_event = stop_event

    def show(self, frame):
        self.frames.append(frame)
        if self.stop_after and len(self.frames) >= self.stop_after:
            self.stop_event.set()

    def stop(self, blackout=True):
        self.stopped.append(blackout)


async def test_play_sends_frames_until_stopped_then_blacks_out():
    stop = asyncio.Event()
    sender = RecordingSender(stop_after=3, stop_event=stop)

    await player.play(sender, lambda t: b"abc", fps=1000, stop=stop)

    assert sender.frames == [b"abc"] * 3
    assert sender.stopped == [True]


async def test_play_passes_elapsed_time_from_the_clock():
    stop = asyncio.Event()
    sender = RecordingSender(stop_after=3, stop_event=stop)
    ticks = iter(range(100, 200))
    times = []

    def make_frame(t):
        times.append(t)
        return b""

    await player.play(sender, make_frame, fps=1000, stop=stop, clock=lambda: next(ticks))

    # start reads 100; each frame reads the clock once for t, once for the
    # delay (late here, so once more to restart the schedule).
    assert times == [1, 4, 7]


@pytest.mark.parametrize("hold, expected_gap", [(0, 0.1), (0.05, 0.1), (0.75, 0.75)])
async def test_play_waits_for_the_longer_of_frame_interval_and_hold_off(
    monkeypatch, hold, expected_gap
):
    stop = asyncio.Event()
    timeouts = []

    async def fake_wait_for(awaitable, timeout):
        awaitable.close()
        timeouts.append(timeout)
        if len(timeouts) == 2:
            stop.set()
        raise asyncio.TimeoutError

    class HoldingSender(RecordingSender):
        def show(self, frame):
            super().show(frame)
            return hold

    monkeypatch.setattr(player.asyncio, "wait_for", fake_wait_for)
    sender = HoldingSender()

    await player.play(sender, lambda t: b"", fps=10, stop=stop, clock=lambda: 0.0)

    # clock stands still, so each wait is the whole gap, added up
    assert timeouts == [pytest.approx(expected_gap), pytest.approx(2 * expected_gap)]


async def test_play_waits_for_the_senders_ready_at_before_the_first_frame(monkeypatch):
    stop = asyncio.Event()
    timeouts = []

    async def fake_wait_for(awaitable, timeout):
        awaitable.close()
        timeouts.append(timeout)
        if len(timeouts) == 2:
            stop.set()
        raise asyncio.TimeoutError

    monkeypatch.setattr(player.asyncio, "wait_for", fake_wait_for)
    sender = RecordingSender()
    sender.ready_at = 5.3

    await player.play(sender, lambda t: b"x", fps=10, stop=stop, clock=lambda: 5.0)

    assert timeouts[0] == pytest.approx(0.3)  # the old frame's hold-off
    assert sender.frames == [b"x"]


async def test_play_sends_nothing_if_stopped_while_waiting_for_ready_at():
    stop = asyncio.Event()
    stop.set()
    sender = RecordingSender()
    sender.ready_at = 1e12

    await player.play(sender, lambda t: b"x", fps=10, stop=stop)

    assert sender.frames == []
    assert sender.stopped == [True]


async def test_play_stops_sender_when_cancelled():
    sender = RecordingSender()
    task = asyncio.create_task(
        player.play(sender, lambda t: b"", fps=1000, stop=asyncio.Event(), blackout=False)
    )
    await asyncio.sleep(0.01)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert sender.frames
    assert sender.stopped == [False]


class FakeLoop:
    def __init__(self):
        self.calls = []

    async def create_datagram_endpoint(self, factory, remote_addr):
        self.calls.append(remote_addr)
        return FakeTransport(), factory()


@pytest.mark.parametrize("kind, cls", [("ddp", ddp.DdpSender), ("govee", govee.GoveeSender)])
async def test_open_sender_connects_to_the_device(kind, cls):
    loop = FakeLoop()
    device = config.DeviceConfig(kind, "192.0.2.1", 1234, 10, 10)

    sender, transport = await player.open_sender(device, loop=loop)

    assert isinstance(sender, cls)
    if kind == "govee":
        assert sender.max_msgs_per_sec == 0
    assert sender.transport is transport
    assert loop.calls == [("192.0.2.1", 1234)]
