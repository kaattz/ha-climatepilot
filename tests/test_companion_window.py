"""Use the recorded timings, plus boundaries that must never start a boost."""

import pytest

from custom_components.climatepilot.companion_window import BurnWindow


def test_two_complete_burns_and_five_seconds_for_hot_water():
    window = BurnWindow(60, 8)
    # 13:29:25-13:34:56, then 13:59:54-14:05:50.
    for t, flame in [(0, False), (1, True), (332, False), (1830, True), (2186, False)]:
        window.observe(t, "guest", flame)
        assert not window.ready(t)
    assert not window.ready(2190.9)
    assert window.ready(2191.1)
    assert not window.ready(3608)
    window.reset()
    assert not window.ready(2192)


@pytest.mark.parametrize(
    "event", ["dhw_first", "dhw_second", "fault", "master", "two", "gap", "backwards", "withdraw"]
)
def test_an_interrupted_pair_does_not_count(event):
    w = BurnWindow(60, 8)
    w.observe(0, "guest", False)
    w.observe(1, "guest", True)
    w.observe(101, "guest", False)
    w.observe(201, "guest", True)
    if event == "dhw_first":
        w.observe(215, None, None)
    elif event == "backwards":
        w.observe(190, "guest", False)
    elif event == "gap":
        w.reset()
    elif event not in ("dhw_second",):
        w.observe(214, "master" if event == "master" else None, None if event == "fault" else True)
    w.observe(216, "guest", False)
    if event == "dhw_second":
        w.observe(217, None, False)
    w.observe(224, "guest", False)
    assert not w.ready(224)


@pytest.mark.parametrize(
    ("t", "duration", "expected"),
    [(3601, 479, True), (3601.1, 479, False), (1600, 480, False), (1600, 481, False)],
)
def test_first_start_to_last_stop(t, duration, expected):
    w = BurnWindow(60, 8)
    for stamp, flame in [(0, False), (1, True), (201, False), (t - duration, True), (t, False)]:
        w.observe(stamp, "guest", flame)
    assert w.ready(t + 6) == expected


def test_burning_on_start_and_identical_events():
    w = BurnWindow(60, 8)
    for stamp, flame in [
        (0, True),
        (112, False),
        (201, True),
        (201, True),
        (302, False),
        (302, False),
    ]:
        w.observe(stamp, "guest", flame)
    assert not w.ready(308)
