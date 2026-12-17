"""End-to-end pure observers: raw frames in, permission-scoped facts out."""

import json
from datetime import UTC, datetime, timedelta
from itertools import combinations

import pytest
from _engine_loader import load_engine
from test_daily_summary import D, T, ds, frame

adv = load_engine("advisor")
H = timedelta(hours=1)
M = timedelta(minutes=1)


def summary():
    return ds.DailySummary(UTC, max_gap=90000)


def test_report_is_projection_actual_target_unknown_and_partial_visibility():
    s = summary()
    f = frame()
    f["rooms"]["0"].update(target=19, request=False, plan=22)
    f["rooms"]["1"].update(request=True)
    s.observe(T, f)
    before = s.dump()
    a = adv.report(s, T + H)
    assert s.dump() == before
    assert a["rooms"]["0"]["status"] == "ok"
    assert a["items"][0]["category"] == "local_cold"
    assert a["days"][0]["rooms"]["0"]["percent"] == 100
    for opts in ({"pending": True}, {"target": None}, {"current": None}):
        s.observe(T + H, {**f, "rooms": {"0": {**f["rooms"]["0"], **opts}}})
        assert adv.report(s, T + H)["rooms"]["0"]["status"] in ("unknown", "pending")


@pytest.mark.parametrize(
    ("calling", "code"), [(True, "common_heat"), (False, "thermostat"), (None, "request_unknown")]
)
def test_shared_heat_when_continuous(calling, code):
    s = summary()
    f = frame()
    f["rooms"]["1"]["request"] = calling
    s.observe(T, f)
    item = adv.report(s, T + H)["items"][0]
    assert item["category"] == "multi_cold" and item["code"] == code
    assert not item["repeat"]


def test_request_start_later_and_little_overlap():
    s = summary()
    f = frame()
    s.observe(T, f)
    f["rooms"]["1"]["request"] = True
    s.observe(T + 55 * M, f)
    result = adv.report(s, T + H)
    assert result["items"][0]["code"] == "wait_for_heat"
    assert result["rooms"]["1"]["request_seconds"] == 300
    assert adv.report(s, T + 115 * M)["items"][0]["code"] == "common_heat"
    s = summary()
    f["rooms"]["1"]["current"] = 21
    s.observe(T, f)
    f["rooms"]["1"]["current"] = 19
    s.observe(T + 50 * M, f)
    assert adv.report(s, T + H)["items"][0]["category"] != "multi_cold"


def test_no_rooms_off_and_idle():
    s = summary()
    s.observe(T, frame(0))
    assert adv.report(s, T)["items"][0]["category"] == "insufficient"
    f = frame()
    for r in f["rooms"].values():
        r["on"] = False
    s.observe(T + M, f)
    assert adv.report(s, T + H)["items"][0]["category"] == "paused"
    f["rooms"]["0"].update(on=True, request=False)
    s.observe(T + H, f)
    item = adv.report(s, T + 2 * H)["items"][0]
    assert item["code"] == "thermostat"
    assert item["category"] not in ("paused", "local_cold", "healthy")


def test_cold_hot_conflict_and_no_hidden_inference():
    s = summary()
    f = frame()
    f["rooms"]["1"]["current"] = 23
    s.observe(T, f)
    assert adv.report(s, T + H)["items"][0]["code"] == "conflict"
    restricted = adv.report(s, T + H, visible={"0"})
    assert set(restricted["rooms"]) == {"0"}
    assert restricted["items"][0]["code"] != "conflict"
    assert all(item["rooms"] == ["0"] for item in restricted["items"])
    assert "month" not in restricted["short"]


@pytest.mark.parametrize("problem", ["request_source", "unknown", "missing", "ok"])
def test_joint_repeat_requires_authorized_qualified_consecutive_days(problem):
    s = summary()
    f = frame()
    for n in range(4):
        t = T + n * D
        for room in f["rooms"].values():
            room.update(current=19, request=True)
        s.observe(t, f)
        for room in f["rooms"].values():
            room["current"] = 21
        if n < 3:
            s.observe(t + 2 * H, f)
    r = s.days["2026-01-02"]["rooms"]["0"]
    if problem == "request_source":
        r["request_source"] = "binary_sensor.previous"
    elif problem == "unknown":
        r["unknown"] = 1
        r["seconds"] -= 1
    elif problem == "missing":
        r["seconds"] -= 1
    current = adv.report(
        s, T + 3 * D + H, can_read=lambda entity: entity != "binary_sensor.previous"
    )
    assert current["items"][0]["repeat"] == (problem == "ok")


@pytest.mark.parametrize("current", [{"0", "1"}, {"2", "3"}, {"0", "3"}])
def test_separate_cold_pairs_retain_only_their_own_repeated_evidence(current):
    s = summary()
    f = frame(4)

    def cold(at, pair):
        for k, r in f["rooms"].items():
            r.update(current=19 if k in pair else 21, request=k in pair)
        s.observe(at, f)

    for day in range(3):
        start = T + day * D
        cold(start, {"0", "1"})
        cold(start + 75 * M, {"2", "3"})
        cold(start + 150 * M, set())
    s.observe(T + 3 * D, f)
    s.restore(json.loads(json.dumps(s.dump())))
    cold(T + 3 * D, current)
    item = adv.report(s, T + 3 * D + H)["items"][0]
    assert item["code"] == "common_heat" and set(item["rooms"]) == current
    assert item["repeat"] == (current != {"0", "3"})


def test_single_group_legacy_archive_still_supports_consecutive_days():
    s = summary()
    f = frame()
    for day in range(3):
        s.observe(T + day * D, f)
        for room in f["rooms"].values():
            room["current"] = 21
        s.observe(T + day * D + 75 * M, f)
        f = frame()
    s.observe(T + 3 * D, f)
    archive = s.dump()
    archive.pop("open_cycle")
    assert list(archive["days"]["2026-01-01"]["joint"]) == ["cold"]
    s.restore(archive)
    s.observe(T + 3 * D, f)
    assert adv.report(s, T + 3 * D + H)["items"][0]["repeat"]


def test_joint_limit_is_visible_only_with_access_to_all_rooms():
    s = summary()
    f = frame(10)
    f["thresholds"] = {"cold_seconds": 30}
    for minute, pair in enumerate(combinations(f["rooms"], 2)):
        for k, r in f["rooms"].items():
            r.update(current=19 if k in pair else 21, request=False)
        s.observe(T + minute * M, f)
    row = s.days["2026-01-01"]
    assert len(row["joint"]) == ds.GROUP_LIMIT
    assert "上限" in adv.report(s, T + H)["days"][0]["reason"]
    assert "上限" not in adv.report(s, T + H, visible={"0"})["days"][0]["reason"]


def test_unbound_tap_and_mixed_meter_permissions():
    s = summary()
    f = frame()
    f.pop("dhw")
    for at, entity in ((T, "sensor.gas_0"), (T + H, "sensor.gas_1")):
        f["gas"] = {"source": entity, "at": at, "value": 20, "unit": "m³"}
        s.observe(at, f)
    full = adv.report(s, T + H, can_read=lambda _: True)["days"][0]
    assert full["dhw"] is None and "未绑定" in full["dhw_label"]
    assert full["gas"] is None and "变化" in full["gas_reason"]
    for hidden in ("sensor.gas_0", "sensor.gas_1"):
        restricted = adv.report(s, T + H, can_read=lambda src, hidden=hidden: src != hidden)[
            "days"
        ][0]
        assert not any(k.startswith("gas") for k in restricted)


def test_per_room_status_includes_off_transition_and_unknown_request():
    s = summary()
    f = frame(3)
    f["rooms"]["0"]["on"] = False
    f["rooms"]["1"]["transition"] = True
    f["rooms"]["2"]["request"] = None
    s.observe(T, f)
    rooms = adv.report(s, T + H)["rooms"]
    assert rooms["0"]["status"] == "off" and "关闭" in rooms["0"]["advice"]
    assert rooms["1"]["status"] == "transition" and "稳定" in rooms["1"]["advice"]
    assert rooms["2"]["sustained"] and "请求" in rooms["2"]["advice"]


def test_independent_temperature_expires_without_losing_the_thermostat_or_request():
    s = summary()
    f = frame(1)
    r = f["rooms"]["0"]
    r.update(current_source="sensor.room", current_until=T + 30 * M)
    s.observe(T, f)
    expired = adv.report(s, T + 30 * M)["rooms"]["0"]
    assert expired["current"] is None and expired["target"] == 21 and expired["request"]
    assert "室温" in expired["advice"] and "过期" in expired["advice"]
    r.update(current_until=T + 65 * M, pending=True)
    s.observe(T + 35 * M, f)
    waiting = adv.report(s, T + 36 * M)["rooms"]["0"]
    assert waiting["status"] == "pending" and waiting["target"] is None
    assert waiting["current"] == 19 and waiting["request_seconds"] == 36 * 60
    r["on"] = False
    s.observe(T + 37 * M, f)
    off = adv.report(s, T + 38 * M)["rooms"]["0"]
    assert off["status"] == "off" and off["request"] is False
    r.update(on=None, target=None, request=None)
    s.observe(T + 39 * M, f)
    offline = adv.report(s, T + 40 * M)["rooms"]["0"]
    assert offline["current"] == 19 and offline["status"] == "unknown"
    assert offline["on"] is offline["target"] is offline["request"] is None


def test_temperature_source_authorization_survives_archive_and_mixed_day():
    s = summary()
    f = frame()
    s.observe(T, f)
    f["rooms"]["0"].update(current_source="sensor.old", current_until=T + 3 * D)
    s.observe(T + D, f)
    s.observe(T + 2 * D, f)
    f["rooms"]["0"].update(current_source="sensor.new", current_until=T + 4 * D)
    s.observe(T + 2 * D + H, f)
    assert s.runs["0"].cold == (T + 2 * D + H).timestamp()
    s.observe(T + 3 * D, f)
    archive = json.loads(json.dumps(s.dump()))
    assert "current_source" not in archive["days"]["2026-01-01"]["rooms"]["0"]
    s.restore(archive)
    assert not s.warnings
    s.observe(T + 3 * D, f)
    at = T + 3 * D + H
    allowed = adv.report(s, at, can_read=lambda src: src != "sensor.old")
    assert allowed["rooms"]["0"]["current_source"] == "sensor.new"
    assert "current_source" not in allowed["rooms"]["1"]
    today, mixed, previous, legacy = allowed["days"][:4]
    assert "0" in today["rooms"] and "0" in legacy["rooms"]
    assert "0" not in mixed["rooms"] and "0" not in previous["rooms"]
    assert "1" in mixed["rooms"] and "sensor.old" not in json.dumps(allowed)
    full = adv.report(s, at)
    assert "0" not in full["days"][1]["rooms"] and "0" in full["days"][2]["rooms"]
    denied = adv.report(s, at, can_read=lambda src: src != "sensor.new")
    assert "0" not in denied["rooms"] and "month" not in denied["short"]
    assert all("0" not in row["rooms"] for row in denied["days"])
    assert "sensor.new" not in json.dumps(denied)


def test_history_source_checks_and_mixed_day():
    s = summary()
    f = frame()
    s.observe(T, f)
    s.observe(T + D, f)
    f["rooms"]["0"]["source"] = "climate.replacement"
    s.observe(T + D + H, f)
    s.observe(T + 2 * D, f)
    recent, mixed, old = adv.report(
        s, T + 2 * D + H, can_read=lambda source: source != "climate.room0"
    )["days"][:3]
    assert "0" in recent["rooms"]
    assert "0" not in old["rooms"] and "0" not in mixed["rooms"]
    assert "1" in mixed["rooms"]
    allowed = adv.report(s, T + 2 * D + H)
    assert "0" in allowed["days"][2]["rooms"]
    assert "0" not in allowed["days"][1]["rooms"]
    assert s.days["2026-01-03"]["rooms"]["0"]["source"] == "climate.replacement"
    current_denied = adv.report(s, T + 2 * D + H, can_read=lambda src: src != "climate.replacement")
    assert "0" not in current_denied["rooms"]
    assert all("0" not in row["rooms"] for row in current_denied["days"])


def test_manual_and_fixed_mode_evidence_explains_the_active_observation():
    s = summary()
    f = frame()
    f["rooms"]["0"].update(fixed=True, request=False)
    f["rooms"]["1"].update(manual=True, aux=True)
    s.observe(T, f)
    current = adv.report(s, T + H)
    assert "固定" in current["rooms"]["0"]["advice"]
    assert "手动" in current["rooms"]["1"]["advice"]
    assert "辅助" in current["rooms"]["1"]["advice"]
    item = current["items"][0]
    assert item["start"] == T.isoformat() and item["end"] == (T + H).isoformat()
    assert item["numerator"] == item["denominator"] == 2


def test_gas_observations_and_missing_boundaries():
    s = summary()
    f = frame()
    for t, v in [(T, 90), (T + D, 100), (T + D + 2 * M, 101)]:
        f["gas"] = {"at": t, "value": v, "unit": "m³", "source": "sensor.gas"}
        s.observe(t, f)
    today, yesterday = adv.report(s, T + D + 5 * M)["days"][:2]
    assert today["gas"] == 1 and yesterday["gas"] == 10
    assert datetime.fromisoformat(today["gas_at"]) == T + D + 2 * M
    for t, v in [(T + D + 6 * M, 0), (T + 2 * D + M, 10)]:
        f["gas"].update(at=t, value=v)
        s.observe(t, f)
        today = adv.report(s, t)["days"][0]
        assert today["gas"] is None and today["gas_reason"]
        assert "outdoor" in today


def test_missing_date_and_temperature_totals_are_not_events():
    s = summary()
    f = frame()
    s.observe(T, f)
    f["rooms"]["0"]["current"] = 21
    s.observe(T + H, f)
    for minute in (0, 30, 60):
        f["rooms"]["0"]["current"] = 19
        s.observe(T + D + minute * M, f)
        f["rooms"]["0"]["current"] = 21
        s.observe(T + D + (minute + 20) * M, f)
    s.observe(T + 2 * D, f)
    data = s.dump()
    s = summary()
    s.restore(data)
    s.observe(T + 4 * D, f)
    days = adv.report(s, T + 4 * D + H)["days"]
    assert len(days) == 8 and days[1]["missing"]
    assert days[3]["rooms"]["0"]["cold"] == days[4]["rooms"]["0"]["cold"] == 3600
    assert "未达" in days[3]["rooms"]["0"]["label"]
    assert "新发" in days[4]["rooms"]["0"]["label"]


def hot_day(s, f, start, *, linked=True):
    for r in f["rooms"].values():
        r.update(current=21, request=True)
    f["heating"]["state"] = "Burning" if linked else "Standby"
    s.observe(start, f)
    for r in f["rooms"].values():
        r.update(current=23, request=False)
    f["heating"]["state"] = "Standby"
    s.observe(start + 15 * M, f)
    item = adv.report(s, start + 45 * M)["items"][0]
    for r in f["rooms"].values():
        r.update(current=21, request=False)
    s.observe(start + H, f)
    return item


def test_expired_request_does_not_support_curve_advice_even_after_a_real_overlap():
    s = summary()
    f = frame()
    f["rooms"]["0"].update(current_source="sensor.room", request_source="binary_sensor.valve")
    for day in range(3):
        hot_day(s, f, T + day * D)
    today = T + 3 * D
    f["rooms"]["0"]["request_until"] = today + 30 * M
    item = hot_day(s, f, today)
    assert item["code"] == "check_rooms" and item["repeat"]


@pytest.mark.parametrize(
    "change", ["control", "source", "same", "revert", "no_link", "limit", "missing_day"]
)
def test_repeat_and_curve_advice_never_inherit_old_control(change):
    s = summary()
    f = frame()
    for day in range(3):
        item = hot_day(s, f, T + day * D, linked=day != 1 or change != "missing_day")
        assert item["code"] != "check_curve" and not item["repeat"]
    if change in ("control", "revert"):
        f["control"] = "curve_2"
        s.observe(T + 3 * D, f)
        if change == "revert":
            f["control"] = "curve_1"
    if change == "source":
        f["rooms"]["0"]["source"] = "climate.new"
    if change == "same":
        f["rooms"]["0"]["name"] = "renamed"
    if change == "limit":
        f["can_lower"] = False
    item = hot_day(s, f, T + 3 * D + M, linked=change != "no_link")
    assert (item["code"] == "check_curve") == (change == "same")
    if change in ("no_link", "limit", "missing_day"):
        assert item["repeat"]
    if change == "control":
        for day in range(4, 7):
            hot_day(s, f, T + day * D)
        assert hot_day(s, f, T + 7 * D)["code"] == "check_curve"


@pytest.mark.parametrize("third_requests", [True, False])
def test_first_hot_day_does_not_change_the_verified_pair(third_requests):
    s = summary()
    f = frame(3)
    for day in range(4):
        start = T + day * D
        for k, r in f["rooms"].items():
            r.update(current=21, request=k != "2" or third_requests)
        f["heating"]["state"] = "Burning"
        s.observe(start, f)
        for k, r in f["rooms"].items():
            r.update(current=23 if k != "2" or day == 3 else 21, request=False)
        f["heating"]["state"] = "Standby"
        s.observe(start + 15 * M, f)
        if day < 3:
            for r in f["rooms"].values():
                r["current"] = 21
            s.observe(start + H, f)
    items = adv.report(s, start + H)["items"]
    assert items[0]["code"] == "check_curve" and items[0]["rooms"] == ["0", "1"]
    assert items[0]["repeat"] and "连续 3" in items[0]["evidence"]
    assert items[1]["rooms"] == ["2"] and items[1]["code"] != "check_curve"
    assert not items[1]["repeat"]
    restricted = adv.report(s, start + H, visible={"0", "1"})
    assert all(i["code"] != "check_curve" for i in restricted["items"])


def test_different_three_day_runs_are_not_joint_curve_evidence():
    s = summary()
    f = frame()
    for day in range(7):
        start = T + day * D
        for r in f["rooms"].values():
            r.update(current=21, request=True)
        f["heating"]["state"] = "Burning"
        s.observe(start, f)
        for k, r in f["rooms"].items():
            hot = day == 6 or (k == "0") == (day < 3)
            r.update(current=23 if hot else 21, request=False)
        f["heating"]["state"] = "Standby"
        s.observe(start + 15 * M, f)
        if day < 6:
            for r in f["rooms"].values():
                r["current"] = 21
            s.observe(start + H, f)
    result = adv.report(s, T + 6 * D + H)
    assert all(i["code"] != "check_curve" for i in result["items"])


@pytest.mark.parametrize("source", [None, "sensor.heat", "climate.room1"])
def test_late_burner_fault_invalidates_totals_but_late_room_only_invalidates_groups(source):
    s = summary()
    f = frame()
    for sec, state in [(0, "Standby"), (10, "Burning"), (100, "Standby")]:
        f["heating"]["state"] = state
        s.observe(T + timedelta(seconds=sec), f)
    late = {**f, "heating": {**f["heating"], "state": "Error"}}
    if source:
        late["event_source"] = source
    for _ in range(2):
        s.observe(T + timedelta(seconds=50), late)
    s.observe(T + D, f)
    result = adv.report(s, T + D)
    day = result["days"][1]
    week, month = result["short"]["week"], result["short"]["month"]
    assert month["cycles"] == 0 and month["excluded"] == 1
    if source == "climate.room1":
        assert day["short"] == day["cycles"] == week["cycles"] == week["short"] == 1
        assert week["excluded"] == 0
    else:
        assert day["short"] is day["cycles"] is None and "乱序" in day["heating_label"]
        assert week["short"] == week["cycles"] == 0 and week["excluded"] == 1
        assert "乱序" in week["reason"]


def test_late_fault_before_midnight_invalidates_only_the_crossing_end_day():
    s = summary()
    f = frame()
    for minute, state in [(-2, "Standby"), (-1, "Burning"), (1, "Standby")]:
        f["heating"]["state"] = state
        s.observe(T + D + minute * M, f)
    for minute, state in [(0, "Standby"), (1, "Burning"), (2, "Standby")]:
        f["heating"]["state"] = state
        s.observe(T + 2 * D + minute * M, f)
    f["heating"]["state"] = "Error"
    s.observe(T + D - M / 2, f)
    result = adv.report(s, T + 3 * D)
    assert result["days"][2]["short"] is None
    assert result["days"][1]["short"] == result["short"]["week"]["short"] == 1


def test_mixed_threshold_day_retains_duration_but_never_combines_cycle_counts():
    s = summary()
    f = frame()
    for minute, threshold in [(0, 300), (10, 180)]:
        f["short_seconds"] = threshold
        for delta, state in [(0, "Standby"), (1, "Burning"), (5, "Standby")]:
            f["heating"]["state"] = state
            s.observe(T + (minute + delta) * M, f)
    s.observe(T + D, f)
    result = adv.report(s, T + D)
    day = result["days"][1]
    assert day["heating"] == 480 and day["short"] is day["cycles"] is None
    assert "混合" in day["heating_label"]
    for window in result["short"].values():
        assert window["cycles"] == 0 and window["excluded"] == 2
        assert "混合" in window["reason"]


def test_windows_use_distinct_denominators_and_no_double_exclusions():
    s = summary()
    f = frame()

    def burn(t, kind, duration):
        f["rooms"]["1"]["request"] = kind
        for at, state in ((t, "Standby"), (t + M, "Burning"), (t + M + duration, "Standby")):
            f["heating"]["state"] = state
            s.observe(at, f)

    burn(T, False, M)
    for day, quick in [(1, (8, 0)), (29, (2, 1))]:
        for i in range(20):
            burn(T + day * D + 10 * i * M, i >= 10, M if i % 10 < quick[int(i >= 10)] else 5 * M)
    burn(T + 29 * D + 200 * M, None, M)
    burn(T + 29 * D + 210 * M, None, 5 * M)
    for i, state in enumerate(("Burning", "Error", "Standby")):
        f["heating"]["state"] = state
        s.observe(T + 29 * D + (220 + i) * M, f)
    burn(T + 31 * D, False, M)
    result = adv.report(s, T + 31 * D + H)
    week = result["short"]["week"]
    month = result["short"]["month"]
    assert week["start"] == "2026-01-25" and month["start"] == "2026-01-02"
    assert week["end"] == month["end"] == "2026-01-31"
    assert (week["short"], week["cycles"], week["excluded"]) == (4, 22, 1)
    assert month["single"] == {"short": 10, "cycles": 20}
    assert month["multi"] == {"short": 1, "cycles": 20}
    assert month["excluded"] == 3 and len(month["groups"]) == 1
    assert "未标定" in month["reason"]
    assert all(item["category"] != "short_cycle" for item in result["items"])
    assert json.dumps(result, allow_nan=False)
    calibrated = adv.Calibration(min_cycles=10, frequent_ratio=0.1, min_difference=0.2)
    valid = adv.report(s, T + 31 * D + H, calibration=calibrated)
    assert valid["short"]["month"]["groups"][0]["higher"] == "single"
    assert not next(i for i in valid["items"] if i["category"] == "short_cycle")["repeat"]


def test_no_false_zero_or_stale_history():
    s = summary()
    f = frame()
    s.observe(T, f)
    f["heating"]["state"] = "Error"
    s.observe(T + M, f)
    s.observe(T + D, f)
    row = adv.report(s, T + D)["days"][1]
    assert row["heating"] is None and "故障" in row["heating_label"]
    assert row["dhw"] == 0
    no_history = adv.report(s, T + D, history=False)
    assert not no_history["days"] and not no_history["short"]


@pytest.mark.parametrize("source", ["third", "one", "dhw", "manual", "both"])
def test_each_hot_room_needs_its_own_overlap(source):
    s = summary()
    f = frame(3)
    for day in range(4):
        start = T + day * D
        for key, r in f["rooms"].items():
            r.update(
                current=21,
                request=key == "2" or (source != "third" and (source != "one" or key == "0")),
            )
        f["heating"]["state"] = "Standby" if source == "dhw" else "Burning"
        f["dhw"]["state"] = "Burning"
        f["rooms"]["1"]["manual"] = source == "manual"
        s.observe(start, f)
        for key in ("0", "1"):
            f["rooms"][key].update(current=23, request=False)
        f["heating"]["state"] = "Standby"
        s.observe(start + 15 * M, f)
        item = adv.report(s, start + 50 * M)["items"][0]
        assert (item["code"] == "check_curve") == (source == "both" and day == 3)
        for key in ("0", "1"):
            f["rooms"][key]["current"] = 21
        s.observe(start + H, f)
        assert all(p["code"] != "check_curve" for p in adv.report(s, start + 2 * H)["items"])


@pytest.mark.parametrize("mismatch", ["weather", "target", "enabled", "time"])
def test_thirty_mismatched_days_are_still_incomparable(mismatch):
    s = summary()
    f = frame(3)
    for day in range(30):
        for multi in (False, True):
            f["rooms"]["1"]["request"] = multi
            f["rooms"]["2"]["on"] = not (multi and mismatch == "enabled")
            f["rooms"]["0"]["target"] = 22 if multi and mismatch == "target" else 21
            f["outdoor"] = -5 if multi and mismatch == "weather" else 10
            start = T + day * D + (8 * H if multi and mismatch == "time" else int(multi) * H)
            for delta, state in ((0, "Standby"), (1, "Burning"), (8 if multi else 2, "Standby")):
                f["heating"]["state"] = state
                s.observe(start + delta * M, f)
    s.observe(T + 30 * D, f)
    cal = adv.Calibration(min_cycles=10, frequent_ratio=0.75, min_difference=0.2)
    report = adv.report(s, T + 30 * D + H, calibration=cal)
    month = report["short"]["month"]
    assert len(month["groups"]) == 2 and month["cycles"] == 60
    assert not any(g.get("higher") for g in month["groups"])
    assert "缺少可比" in month["reason"]


def test_one_cycle_with_unvalidated_minimum_cannot_imply_healthy():
    s = summary()
    f = frame()
    for r in f["rooms"].values():
        r["current"] = 21
    for t, state in (
        (T, "Standby"),
        (T + M, "Burning"),
        (T + 7 * M, "Standby"),
        (T + D, "Standby"),
    ):
        f["heating"]["state"] = state
        s.observe(t, f)
    assert all(item["category"] != "healthy" for item in adv.report(s, T + D + H)["items"])
