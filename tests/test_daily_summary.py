"""Event replay for the independent local-day observer."""

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from _engine_loader import load_engine

ds = load_engine("daily_summary")
T = datetime(2026, 1, 1, tzinfo=UTC)
D = timedelta(days=1)


def frame(n=2):
    return {
        "rooms": {
            str(i): {
                "source": f"climate.room{i}",
                "on": True,
                "request": i == 0,
                "current": 19,
                "target": 21,
                "schedule": "weekdays",
            }
            for i in range(n)
        },
        "outdoor": 5,
        "outdoor_source": "sensor.outdoor",
        "heating": {"source": "sensor.heat", "state": "Standby", "confirmed": True},
        "dhw": {"source": "sensor.tap", "state": "Standby", "confirmed": True},
        "control": "curve_1",
        "can_lower": True,
    }


def test_comfort_intervals_deduplicate_and_restart_never_bridges_gap():
    s = ds.DailySummary(UTC, max_gap=7200)
    f = frame()
    f["rooms"]["0"]["request"] = None
    s.observe(T, f)
    s.observe(T, f)
    s.observe(T + timedelta(hours=1), f)
    s2 = ds.DailySummary(UTC)
    s2.restore(json.loads(json.dumps(s.dump())))
    s2.observe(T + timedelta(hours=4), f)
    row = s2.days["2026-01-01"]
    assert row["rooms"]["0"]["cold_unknown"] == 3600
    assert row["rooms"]["0"]["cold_new"]
    assert row["rooms"]["0"]["cold_off"] == 0
    assert row["outdoor_seconds"] == 3600
    assert s2.runs["0"].cold == (T + timedelta(hours=4)).timestamp()
    assert row["rooms"]["0"]["source"] == "climate.room0"
    assert s2.coverage_since is None


def test_independent_expiry_and_unavailable_target():
    f = frame()
    f["rooms"]["0"].update(request_until=T + timedelta(minutes=5), until=T + timedelta(minutes=15))
    f["rooms"]["1"].update(target=None)
    f["outdoor_until"] = T + timedelta(minutes=10)
    s = ds.DailySummary(UTC)
    s.observe(T, f)
    s.observe(T + timedelta(hours=2), f)
    row = s.days["2026-01-01"]
    assert row["rooms"]["0"]["seconds"] == 900
    assert row["rooms"]["0"]["cold_unknown"] == 600
    assert row["rooms"]["1"]["seconds"] == 0
    assert row["outdoor_seconds"] == 600
    assert row["heating"]["known"] == 1800
    assert s.coverage_since is None


def test_knx_temperature_and_request_expire_on_their_own_boundaries():
    s = ds.DailySummary(UTC)
    f = frame(1)
    minute = timedelta(minutes=1)
    room = f["rooms"]["0"]
    room.update(
        current_source="sensor.room",
        current_until=T + 15 * minute,
        request_source="binary_sensor.valve",
        request_until=T + 5 * minute,
        until=None,
    )
    s.observe(T, f)
    after_request = s.project(T + 5 * minute).rooms["0"]
    assert after_request.request is None and after_request.status == "cold"
    expired = s.project(T + 15 * minute).rooms["0"]
    assert expired.current is None and expired.status == "unknown"
    assert expired.on and expired.target == 21
    room["current_until"] = T + 50 * minute
    s.observe(T + 20 * minute, f)
    view = s.project(T + 25 * minute)
    row = view.days["2026-01-01"]["rooms"]["0"]
    assert row["seconds"] == 1200 and row["unknown"] == 300
    assert row["cold_on"] == 300 and row["cold_unknown"] == 900 and row["cold_off"] == 0
    assert view.runs["0"].cold == (T + 20 * minute).timestamp()
    assert view.runs["0"].calling is None


def test_knx_held_state_survives_temperature_updates_but_not_an_observer_gap():
    s = ds.DailySummary(UTC)
    f = frame(1)
    room = f["rooms"]["0"]
    room.update(current_source="sensor.room", until=None, request_until=None)
    for offset in (0, 25, 50):
        at = T + timedelta(minutes=offset)
        room["current_until"] = at + timedelta(minutes=30)
        s.observe(at, f)
    view = s.project(T + timedelta(hours=1))
    assert view.rooms["0"].status == "cold" and view.rooms["0"].request is True
    assert view.days["2026-01-01"]["rooms"]["0"]["cold_on"] == 3600
    after_gap = s.project(at + timedelta(minutes=30)).rooms["0"]
    assert after_gap.current is after_gap.target is after_gap.on is after_gap.request is None


def test_contiguous_refresh_and_simultaneous_changes_keep_the_same_run():
    s = ds.DailySummary(UTC)
    f = frame()
    s.observe(T, f)
    for minutes in (10, 40, 70):
        # A new read begins precisely when the old interval expires.
        t = T + timedelta(minutes=minutes)
        s.observe(t, f)
    assert s.runs["0"].cold == T.timestamp()
    assert s.project(t + timedelta(minutes=30)).rooms["0"].status == "unknown"


def test_zero_length_change_does_not_break_real_run_or_create_a_cycle():
    s = ds.DailySummary(UTC)
    f = frame()
    s.observe(T, f)
    t = T + timedelta(minutes=5)
    for value, heat in [(None, "Burning"), (True, "Standby")]:
        f["rooms"]["0"]["request"] = value
        f["heating"]["state"] = heat
        s.observe(t, f)
    s.observe(t + timedelta(minutes=1), f)
    assert s.days["2026-01-01"]["starts"] == 0
    assert s.runs["0"].calling == T.timestamp()


@pytest.mark.parametrize(("month", "day", "hours"), [(3, 8, 23), (11, 1, 25)])
def test_dst_real_elapsed_time(month, day, hours):
    tz = ZoneInfo("America/New_York")
    t = datetime(2026, month, day, tzinfo=tz)
    s = ds.DailySummary(tz, max_gap=90001)
    s.observe(t, frame())
    s.observe(t + D, frame())
    row = s.days[t.date().isoformat()]
    assert row["length"] == row["rooms"]["0"]["seconds"] == hours * 3600
    assert row["degree_days"] == pytest.approx((15.5 - 5) * hours / 24)


def test_midnight_marks_first_threshold_then_continuation_and_restart():
    s = ds.DailySummary(UTC, max_gap=100000)
    f = frame(10)
    f["rooms"]["1"]["request"] = True
    for k in range(2, 10):
        f["rooms"][str(k)]["current"] = 21
    start = T + D - timedelta(minutes=30)
    s.observe(start, f)
    for minutes, value in [(10, 18), (15, 21), (60, 21)]:
        f["rooms"]["2"].update(current=value, request=value == 18)
        s.observe(start + timedelta(minutes=minutes), f)
    yesterday, today = s.days.values()
    assert yesterday["rooms"]["0"]["cold"] == today["rooms"]["0"]["cold"] == 1800
    assert not yesterday["rooms"]["0"].get("cold_new")
    assert today["rooms"]["0"]["cold_new"]
    assert not yesterday["joint"]
    assert today["joint"]["calling"]["members"] == ["0", "1"]
    assert len(today["joint"]) == 2
    f["rooms"]["0"]["current"] = 21
    s.observe(T + 2 * D + timedelta(minutes=5), f)
    third = s.days["2026-01-03"]["rooms"]["0"]
    assert third["cold_carry"] and not third.get("cold_new")
    f["rooms"]["0"]["current"] = 19
    s.observe(T + 2 * D + timedelta(minutes=10), f)
    s.observe(T + 2 * D + timedelta(minutes=70), f)
    assert third["cold_carry"] and third["cold_new"]


def test_joint_groups_reached_between_observations_do_not_depend_on_sample_rate():
    s = ds.DailySummary(UTC, max_gap=7200)
    f = frame(3)
    f["rooms"]["2"]["current"] = 21
    s.observe(T, f)
    f["rooms"]["2"]["current"] = 19
    s.observe(T + timedelta(minutes=20), f)
    s.observe(T + timedelta(minutes=90), f)
    joint = s.days["2026-01-01"]["joint"]
    assert [event["members"] for event in joint.values()] == [["0", "1"], ["0", "1", "2"]]
    assert joint["cold"]["end"] == (T + timedelta(minutes=80)).timestamp()


@pytest.mark.parametrize("fault", ["unavailable", "Error", "33", "dhw"])
def test_heating_interrupted_once_and_dhw_runs_independently(fault):
    s = ds.DailySummary(UTC)
    f = frame()
    for seconds, heat in [
        (0, "Standby"),
        (5, "Burning"),
        (95, fault),
        (105, "Burning"),
        (120, "Standby"),
    ]:
        f["heating"]["state"] = heat
        f["dhw"]["state"] = "Burning" if 0 < seconds < 120 else "Standby"
        s.observe(T + timedelta(seconds=seconds), f)
    row = s.days["2026-01-01"]
    assert row["heating"]["burn"] == 105
    assert row["dhw"]["burn"] == 115
    assert row["starts"] == 1 and row["cycles"] == row["short"] == 0
    assert sum(row["excluded"].values()) == 1
    assert row["heating"]["fault"] == (10 if fault in ("33", "Error") else 0)


def test_cross_confirmation_burn_never_complete_and_threshold_is_strict():
    s = ds.DailySummary(UTC)
    f = frame()
    f["heating"]["since"] = (T + timedelta(seconds=60)).isoformat()
    for seconds, state in [
        (0, "Burning"),
        (60, "Burning"),
        (120, "Standby"),
        (130, "Burning"),
        (430, "Standby"),
    ]:
        f["heating"]["state"] = state
        s.observe(T + timedelta(seconds=seconds), f)
    row = s.days["2026-01-01"]
    assert row["heating"]["burn"] == 360
    assert row["starts"] == row["cycles"] == 1
    assert row["short"] == 0


def test_cross_day_ignition_and_end_have_different_owners():
    s = ds.DailySummary(UTC)
    f = frame()
    for seconds, state in [(-90, "Standby"), (-60, "Burning"), (0, "Burning"), (80, "Standby")]:
        f["heating"]["state"] = state
        f["dhw"]["state"] = "unavailable"
        s.observe(T + D + timedelta(seconds=seconds), f)
    a, b = s.days.values()
    assert (a["starts"], a["cycles"], a["heating"]["burn"]) == (1, 0, 60)
    assert (b["starts"], b["cycles"], b["short"], b["duration"], b["heating"]["burn"]) == (
        0,
        1,
        1,
        140,
        80,
    )


@pytest.mark.parametrize(
    ("field", "changed", "kind"),
    [
        ("request", None, "unknown"),
        ("request", True, "change"),
        ("on", False, "change"),
        ("target", 22, "change"),
    ],
)
def test_transient_middle_changes_dont_survive_as_stable_group(field, changed, kind):
    s = ds.DailySummary(UTC)
    f = frame()
    initial = f["rooms"]["1"][field]
    for seconds, state, value in [
        (0, "Standby", initial),
        (1, "Burning", initial),
        (2, "Burning", changed),
        (2.2, "Burning", initial),
        (10, "Standby", initial),
    ]:
        f["heating"]["state"] = state
        f["rooms"]["1"][field] = value
        s.observe(T + timedelta(seconds=seconds), f)
    row = s.days["2026-01-01"]
    assert row["short"] == row["cycles"] == 1
    assert not row["groups"] and row["counts"][kind] == [1, 1]


def test_out_of_order_invalidates_group_not_confirmed_total():
    s = ds.DailySummary(UTC)
    f = frame()
    for sec, state in [(0, "Standby"), (5, "Burning"), (15, "Standby")]:
        f["heating"]["state"] = state
        s.observe(T + timedelta(seconds=sec), f)
    f["rooms"]["1"]["request"] = True
    s.observe(T + timedelta(seconds=8), f)
    row = s.days["2026-01-01"]
    assert row["cycles"] == 1 and row["unmatched"]


def test_restart_excludes_open_cycle_once_without_restarting_it():
    s = ds.DailySummary(UTC)
    f = frame()
    s.observe(T, f)
    f["heating"]["state"] = "Burning"
    s.observe(T + timedelta(seconds=10), f)
    payload = json.loads(json.dumps(s.dump()))
    assert not s.days["2026-01-01"]["excluded"]
    s.restore(payload)
    assert s.days["2026-01-01"]["excluded"] == {"incomplete": 1}
    s.observe(T + timedelta(seconds=30), f)
    f["heating"]["state"] = "Standby"
    s.observe(T + timedelta(seconds=60), f)
    s.restore(s.dump())
    row = s.days["2026-01-01"]
    assert row["excluded"] == {"incomplete": 1}
    assert row["starts"] == 1 and row["cycles"] == row["short"] == 0
    assert row["heating"]["burn"] == 30


def test_active_heating_start_requires_a_known_edge_and_clears_on_late_fault():
    s = ds.DailySummary(UTC)
    f = frame()
    for sec, state in [(0, "Burning"), (5, "Standby"), (10, "Burning"), (30, "Burning")]:
        f["heating"]["state"] = state
        s.observe(T + timedelta(seconds=sec), f)
        assert s.active_heating_start == (T.timestamp() + 10 if sec >= 10 else None)
    f["heating"]["state"] = "Error"
    s.observe(T + timedelta(seconds=20), f)
    assert s.active_heating_start is None
    f["heating"]["state"] = "Standby"
    s.observe(T + timedelta(seconds=50), f)
    row = s.days["2026-01-01"]
    assert not row["cycles"] and sum(row["excluded"].values()) == 1


def test_bad_record_isolated():
    s = ds.DailySummary(UTC)
    s.observe(T, frame())
    s.observe(T + D, frame())
    payload = s.dump()
    payload["days"]["2026-01-01"]["rooms"]["0"]["seconds"] = "oops"
    s2 = ds.DailySummary(UTC)
    s2.restore(payload)
    assert list(s2.days) == ["2026-01-02"] and s2.warnings
    s2.restore(None)
    assert not s2.days


@pytest.mark.parametrize("bad", ["joint", "request_source", "meter", "counts"])
def test_bad_record_cannot_disable_resolution_of_the_next_day(bad):
    s = ds.DailySummary(UTC)
    s.observe(T, frame())
    s.observe(T + D, frame())
    payload = s.dump()
    row = payload["days"]["2026-01-01"]
    if bad == "joint":
        row["joint"] = None
    elif bad == "meter":
        row["gas"]["start"] = 0
    elif bad == "request_source":
        del row["rooms"]["0"]["request_source"]
    else:
        row["rooms"]["0"].pop("manual")
    s.restore(payload)
    assert s.warnings and list(s.days) == ["2026-01-02"]


def test_outage_after_expiry_leaves_unobserved_dates_empty():
    s = ds.DailySummary(UTC)
    s.observe(T, frame())
    s.observe(T + 4 * D, frame())
    assert list(s.days) == ["2026-01-01", "2026-01-05"]
    assert s.days["2026-01-01"]["observed"] == 1800
    assert s.coverage_since == (T + 4 * D).timestamp()


@pytest.mark.parametrize("count", [1, 3, 6, 10])
def test_storage_limit_rollover_and_size(count):
    s = ds.DailySummary(UTC, max_gap=90000)
    f = frame(count)
    if count > 1:
        f["rooms"]["1"]["request"] = True
    for d in range(32):
        start = T + d * D
        for group in range(ds.GROUP_LIMIT + 1):
            f["rooms"]["0"]["target"] = 20 + group / 10
            for dt, state in [(0, "Standby"), (2, "Burning"), (12, "Standby")]:
                f["heating"]["state"] = state
                s.observe(start + timedelta(seconds=group * 30 + dt), f)
        f["rooms"]["0"]["current"] = None
        s.observe(start + timedelta(hours=2), f)
        f["rooms"]["0"]["current"] = 18
        s.observe(start + timedelta(hours=3), f)
    assert len(s.days) == 31 and "2026-01-01" not in s.days
    for row in s.days.values():
        assert len(row["groups"]) == ds.GROUP_LIMIT and row["unmatched"]
        assert row["cycles"] == ds.GROUP_LIMIT + 1
        assert bool(row["joint"]) == (count > 1)
    print(count, len(json.dumps(s.dump(), separators=(",", ":")).encode()))
