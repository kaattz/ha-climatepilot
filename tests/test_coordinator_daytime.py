"""Replay real coordinator cycles with local hourly forecast responses."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import SupportsResponse
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from test_coordinator_smoke import (
    BOILER,
    LIVING,
    MASTER,
    OUTDOOR,
    build,
    calls_to,
    full_options,
    pin_clock,
    run_cycle,
)
from test_coordinator_smoke import hass as hass

from custom_components.climatepilot import const as c
from custom_components.climatepilot.daytime_settings import DEFAULT_DAYTIME
from custom_components.climatepilot.sensor import EffectiveSetpointSensor
from custom_components.climatepilot.temperature_arbiter import active_slot_key

NOW = datetime(2026, 12, 18, 9, tzinfo=UTC)
LUX = "sensor.balcony_lux"
WEATHER = "weather.hourly"
ROOM = "living_room"
PROBE = "sensor.knx_same_address"


@pytest.fixture
def forecasts(hass):
    rows = [
        {
            "datetime": (NOW + timedelta(minutes=48, hours=i)).isoformat(),
            "temperature": 6 if i < 24 else 10,
            "condition": "sunny" if i < 24 else "rainy",
        }
        for i in range(32)
    ]
    requests = []

    async def report(call):
        requests.append(call.data)
        return {WEATHER: {"forecast": rows}}

    hass.services.async_register(
        "weather", "get_forecasts", report, supports_response=SupportsResponse.ONLY
    )
    hass.states.async_set(WEATHER, "sunny", {"temperature_unit": "°C", "supported_features": 2})
    return rows, requests


def reading(hass, entity, now=NOW, state="heat", **attrs):
    original = hass.states.get(entity)
    previous = original.attributes if original else {}
    hass.states.async_set(
        entity, state, {**previous, **attrs}, force_update=True, timestamp=now.timestamp()
    )


def system(hass, mode="auto", **overrides):
    options = full_options(
        control_mode="coordinate",
        daytime={**DEFAULT_DAYTIME, "mode": mode, "weather_entity": WEATHER, "lux_entity": LUX},
    )
    options.update(overrides)
    room = options[c.CONF_ZONES][0]
    room["sun_exposed"] = True
    room["schedule"]["slots"] = [
        {"at": "09:00", "setpoint": 19, "weather": True},
        {"at": "17:00", "setpoint": 22},
    ]
    co, _ = build(hass, **options)
    del co.async_shutdown_listeners
    pin_clock(co, NOW)
    co._started_at = NOW - timedelta(hours=1)
    co.async_request_refresh = AsyncMock()
    for entity in (LIVING, MASTER):
        reading(hass, entity, temperature_unit="°C")
    reading(hass, OUTDOOR, state="6")
    reading(hass, LUX, state="7000", unit_of_measurement="lx")
    return co


async def load(hass, co, now=NOW):
    await run_cycle(co, now)
    await hass.async_block_till_done()
    await run_cycle(co, now + timedelta(seconds=2))


def room_writes(hass):
    return [
        data["temperature"]
        for service, data in calls_to(hass, "climate")
        if service == "set_temperature" and data["entity_id"] == LIVING
    ]


@pytest.fixture
def knx(hass):
    climate = SimpleNamespace(
        platform="knx", config_entry_id="bus", unique_id="11/4/4_12/3/4_12/3/4_None"
    )
    probe = SimpleNamespace(config_entry_id="bus", disabled_by=None, device_class="temperature")
    records = {LIVING: climate, PROBE: probe}
    hass.data[er.DATA_REGISTRY] = SimpleNamespace(
        async_get=records.get,
        async_get_entity_id=lambda *key: PROBE if key == ("sensor", "knx", "11/4/4") else None,
    )
    return climate


def telegram(hass, now, value="21", unit="°C"):
    hass.states.async_set(PROBE, value, {"unit_of_measurement": unit}, timestamp=now.timestamp())


@pytest.mark.parametrize("mode", ["auto", "preview"])
async def test_knx_same_value_report_keeps_daytime_target_without_refreshing_panel(
    hass, forecasts, knx, mode
):
    co = system(hass, mode)
    old = NOW - timedelta(hours=1)
    reading(hass, LIVING, old)
    telegram(hass, old)
    telegram(hass, NOW)
    assert hass.states.get(PROBE).last_updated == old
    await load(hass, co)
    assert hass.states.get(LIVING).last_reported == old
    assert co.daytime_status["zones"][ROOM]["target"] == 21
    assert co.daytime_status["zones"][ROOM]["request"] is None
    public = EffectiveSetpointSensor(co, ROOM).extra_state_attributes["daytime"]
    assert "indoor" not in public and PROBE not in str(public)
    assert co.zones[ROOM].manual_override is None
    assert room_writes(hass) == ([21] if mode == "auto" else [])
    if mode == "auto":
        assert co.zones[ROOM].pending_command is not None
        assert co.zones[ROOM].actual_setpoint == 19
    # Only distinct telegram times are evidence, never repeated audit reads.
    for minute in (2, 26, 29, 30):
        now = NOW + timedelta(minutes=minute)
        if minute != 30:
            telegram(hass, now)
        await run_cycle(co, now)
    assert co.daytime_status["zones"][ROOM]["trend"] == 0
    expires = NOW + timedelta(minutes=59)
    await run_cycle(co, expires)
    assert co.daytime_status["zones"][ROOM]["target"] is None
    assert (ROOM in co._daytime_hold) is (mode == "auto")


async def test_knx_conflict_before_dispatch_cancels_weather_write(hass, forecasts, knx):
    co = system(hass)
    reading(hass, LIVING, NOW - timedelta(hours=1))
    telegram(hass, NOW)
    apply = co._async_apply_zone_writes

    async def interrupt(now):
        if ROOM in co.zone_decisions:
            telegram(hass, now, "20")
        await apply(now)

    with patch.object(co, "_async_apply_zone_writes", interrupt):
        await load(hass, co)
    assert hass.states.get(PROBE).state == "20"
    assert not room_writes(hass) and co.zones[ROOM].pending_command is None
    assert ROOM in co._daytime_hold and ROOM not in co.zone_decisions
    assert co.zones[ROOM].effective_setpoint is None
    report = co.daytime_status["zones"][ROOM]
    assert report["target"] is report["effective"] is None
    assert not report["applied"] and report["hold"]
    assert "失效" in report["reason"]
    assert co.comfort[ROOM].verdict == c.COMFORT_UNKNOWN
    await run_cycle(co, NOW + timedelta(seconds=4))
    assert ROOM in co._daytime_hold


async def test_knx_fresh_thermostat_keeps_priority_until_deadline(hass, forecasts, knx):
    co = system(hass)
    reading(hass, LIVING, NOW - timedelta(minutes=29))
    telegram(hass, NOW, "20")
    await load(hass, co)
    info = co.daytime_status["zones"][ROOM]
    assert info["request"] is True and info["target"] == 21
    await run_cycle(co, NOW + timedelta(minutes=1))
    assert ROOM in co._daytime_hold
    telegram(hass, NOW + timedelta(minutes=2))
    await run_cycle(co, NOW + timedelta(minutes=2))
    assert ROOM not in co._daytime_hold


@pytest.mark.parametrize(
    "kind",
    [
        "address",
        "entry",
        "conflict",
        "invalid",
        "offline",
        "unavailable",
        "unit",
        "future",
        "no_target",
    ],
)
async def test_knx_untrusted_report_cannot_unlock_stale_room(hass, forecasts, knx, kind):
    co = system(hass)
    old = NOW - timedelta(minutes=30)
    reading(
        hass,
        LIVING,
        old,
        state="unavailable" if kind == "offline" else "heat",
        temperature=None if kind == "no_target" else 19,
    )
    if kind == "address":
        knx.unique_id = "11/4/5_11/4/4_12/3/4_None"
    elif kind == "entry":
        knx.config_entry_id = "other"
    raw = {"conflict": "21.1", "invalid": "bad", "unavailable": "unavailable"}.get(kind, "21")
    telegram(
        hass,
        NOW + timedelta(minutes=1) if kind == "future" else NOW,
        raw,
        "KX" if kind == "unit" else "°C",
    )
    await load(hass, co)
    assert ROOM in co._daytime_hold and ROOM not in co.zone_decisions
    assert not room_writes(hass)


async def test_knx_confirmation_keeps_external_request_deadline_and_manual_control(
    hass, forecasts, knx
):
    co = system(hass)
    co.zones[ROOM].hvac_action_entity = "binary_sensor.valve"
    old = NOW - timedelta(hours=1)
    reading(hass, "binary_sensor.valve", old, state="on")
    reading(hass, LIVING, old, temperature=21)
    co.zones[ROOM].actual_setpoint = 21
    telegram(hass, NOW, "69.8", "°F")
    await load(hass, co)
    info = co.daytime_status["zones"][ROOM]
    assert info["target"] == 21 and info["request"] is None
    reading(hass, LIVING, NOW + timedelta(minutes=1), temperature=20)
    await run_cycle(co, NOW + timedelta(minutes=1))
    later = NOW + timedelta(minutes=32)
    telegram(hass, later)
    await run_cycle(co, later)
    assert co.zone_decisions[ROOM].source == "manual"
    assert not room_writes(hass)


async def test_preview_matches_disabled_calls_and_auto_only_changes_weather_slot(hass, forecasts):
    sequences = []
    for mode in ("off", "preview", "auto"):
        hass._climatepilot_calls.clear()
        forecasts[1].clear()
        co = system(hass, mode)
        await load(hass, co)
        calls = calls_to(hass, "climate")
        sequences.append((calls, co.compensation.suggested, co.weather.curve))
        assert co.zone_decisions["master_bedroom"].source == "schedule"
        if mode == "off":
            assert forecasts[1] == []
            continue
        assert forecasts[1] == [{"entity_id": WEATHER, "type": "hourly"}]
        info = co.daytime_status["zones"][ROOM]
        assert info["target"] == 21 and info["tomorrow"]["base"] == 21.5
        assert info["outdoor"] == 6 and info["lux"] == 7000
        assert info["applied"] is (mode == "auto")
        assert info["effective"] == (21 if mode == "auto" else 19)
        assert room_writes(hass) == ([21] if mode == "auto" else [])
        if mode == "auto":
            assert "天气调温" in co.zone_summary(ROOM)
        else:
            co.async_request_refresh.assert_not_called()
    assert sequences[0] == sequences[1]
    assert sequences[2][1:] == sequences[0][1:]
    assert [s for s in sequences[2][0] if s[1]["entity_id"] in (BOILER, MASTER)] == sequences[0][0]


async def test_integer_device_preview_keeps_legacy_calls_but_shows_auto_recommendation(
    hass, forecasts
):
    from custom_components.climatepilot.models import Schedule, ScheduleSlot

    for point in forecasts[0]:
        point.update(temperature=10, condition="rainy")
    results = {}
    for mode in ("legacy", "off", "preview", "auto"):
        hass._climatepilot_calls.clear()
        co = system(hass, "off" if mode == "legacy" else mode)
        reading(hass, LIVING, target_temp_step=1)
        co.zone_schedules[ROOM] = Schedule(
            slots=(
                ScheduleSlot(at=NOW.time(), setpoint=20.5, weather=mode != "legacy"),
                ScheduleSlot(at=NOW.replace(hour=17).time(), setpoint=22),
            )
        )
        await load(hass, co)
        results[mode] = room_writes(hass)
        if mode in ("preview", "auto"):
            info = co.daytime_status["zones"][ROOM]
            assert info["base"] == 21.5
            assert info["target"] == 22
    assert results["legacy"] == results["off"] == results["preview"] == [20]
    assert results["auto"] == [22]


async def test_weather_changes_never_release_manual_or_rewrite_timetable(hass, forecasts):
    co = system(hass)
    await load(hass, co)
    schedule = co.zone_schedule(ROOM)
    reading(hass, LIVING, NOW + timedelta(seconds=4), temperature=21)
    await run_cycle(co, NOW + timedelta(seconds=4))
    assert co.zones[ROOM].manual_override is None
    reading(hass, LIVING, NOW + timedelta(minutes=3), temperature=20)
    await run_cycle(co, NOW + timedelta(minutes=3))
    reading(hass, OUTDOOR, NOW + timedelta(minutes=4), state="14")
    await run_cycle(co, NOW + timedelta(minutes=4))
    assert co.zone_decisions[ROOM].source == "manual"
    assert active_slot_key(schedule, NOW) == (NOW.time(), 19)
    assert room_writes(hass) == [21]
    evening = NOW + timedelta(hours=8)
    reading(hass, LIVING, evening)
    await run_cycle(co, evening)
    assert room_writes(hass) == [21, 22]
    assert co.zone_decisions[ROOM].source == "schedule"


@pytest.mark.parametrize("raw", ["unavailable", "bad", "nan", "inf", "10.5", "12"])
async def test_batched_outdoor_events_interrupt_continuous_warming(hass, forecasts, raw):
    for point in forecasts[0]:
        point["temperature"] = 14
    co = system(hass)
    reading(hass, LIVING, current_temperature=21)
    await load(hass, co)
    assert room_writes(hass) == [21]
    start = NOW + timedelta(seconds=4)
    reading(hass, LIVING, start, temperature=21)
    reading(hass, OUTDOOR, start, state="11")
    await run_cycle(co, start)

    stop = async_track_state_change_event(hass, [OUTDOOR], co._handle_state_event)
    try:
        # Both events reach HA before the next debounced control cycle.
        reading(hass, OUTDOOR, start + timedelta(minutes=29), state=raw)
        reading(hass, OUTDOOR, start + timedelta(minutes=29, seconds=1), state="11")
        await hass.async_block_till_done()
    finally:
        stop()
    cutoff = start + timedelta(minutes=30)
    reading(hass, LIVING, cutoff)
    await run_cycle(co, cutoff)
    assert room_writes(hass) == ([21, 19] if raw == "12" else [21])


@pytest.mark.parametrize(
    "kind", ["off", "away", "missing", "stale", "unknown", "paused", "fahrenheit", "no_target"]
)
async def test_skip_room_when_control_or_temperature_unavailable(hass, forecasts, kind):
    co = system(hass)
    if kind != "away":
        co.zones[ROOM].actual_setpoint = 22
        reading(hass, LIVING, temperature=22)
    if kind == "off":
        reading(hass, LIVING, state="off")
    elif kind == "away":
        co.zones[ROOM].mode = "away"
    elif kind == "missing":
        reading(hass, LIVING, current_temperature=None)
    elif kind == "stale":
        reading(hass, LIVING, NOW - timedelta(hours=1))
    elif kind == "unknown":
        reading(hass, LIVING, hvac_action=None)
    elif kind == "fahrenheit":
        reading(hass, LIVING, temperature_unit="°F")
    elif kind == "no_target":
        reading(hass, LIVING, temperature=None)
    else:
        co.control_mode = "paused"
    await load(hass, co)
    info = co.daytime_status["zones"][ROOM]
    assert not info["applied"] and info["reason"]
    assert co.setpoint_source(ROOM) != "daytime" and not room_writes(hass)


async def test_stale_weather_room_cannot_teach_the_boiler_an_unsent_floor(hass, forecasts):
    co = system(hass, weather_feedback_enabled=True)
    co.zones[ROOM].actual_setpoint = 22
    reading(hass, LIVING, temperature=22, current_temperature=21, hvac_action="heating")
    await load(hass, co, NOW + timedelta(hours=2))
    for minute in (0, 15, 30, 45):
        now = NOW + timedelta(hours=2, minutes=minute)
        co._update_comfort(now)
    assert ROOM in co._daytime_hold
    assert co.comfort[ROOM].verdict == c.COMFORT_UNKNOWN
    assert ROOM not in co.zone_decisions
    assert co.zones[ROOM].effective_setpoint is None
    assert "过期" in co.zone_summary(ROOM)
    assert not room_writes(hass)


async def test_pending_weather_never_writes_temporary_floor_and_failure_returns_schedule(
    hass, forecasts
):
    forecasts[0].clear()
    co = system(hass)
    co.zones[ROOM].actual_setpoint = 22
    reading(hass, LIVING, temperature=22)
    await run_cycle(co, NOW)
    assert not room_writes(hass)
    assert co.zones[ROOM].effective_setpoint == 22
    assert ROOM not in co.zone_decisions
    await hass.async_block_till_done()
    await run_cycle(co, NOW + timedelta(seconds=2))
    assert co.daytime_status["zones"][ROOM]["reason"]
    assert room_writes(hass) == [19]


async def test_preview_forecast_and_daylight_callbacks_cannot_run_control(hass, forecasts):
    co = system(hass, "preview")
    co._watch_daylight()
    try:
        await run_cycle(co, NOW)
        await hass.async_block_till_done()
        assert co.daytime_status["zones"][ROOM]["target"] == 21
        previous = calls_to(hass, "climate")
        reading(hass, LUX, state="8250")
        await hass.async_block_till_done()
        assert co.daytime_status["zones"][ROOM]["lux"] == 8250
        co.async_request_refresh.assert_not_called()
        assert calls_to(hass, "climate") == previous
    finally:
        co.async_shutdown_listeners()
    reading(hass, LUX, state="2000")
    await hass.async_block_till_done()
    assert co.daytime_status["zones"][ROOM]["lux"] == 8250


async def test_replacing_the_outdoor_probe_does_not_restore_old_decisions(hass, forecasts):
    co = system(hass)
    await load(hass, co)
    saved = co._state_payload()
    saved["sources"]["outdoor"] = "sensor.replaced"
    forecasts[0].clear()
    replacement = system(hass)
    with patch.object(replacement.store, "async_load", AsyncMock(return_value=saved)):
        await replacement._async_restore_state()
    await load(hass, replacement)
    assert replacement.daytime_status["zones"][ROOM]["target"] is None


async def test_weather_slot_suppresses_auxiliary_heat_and_survives_restart(hass, forecasts):
    co = system(hass)
    co.zones[ROOM].aux_load_enabled = True
    await load(hass, co)
    assert room_writes(hass) == [21]
    assert "aux_load" not in co.zones[ROOM].auto_adjustments
    saved = co._state_payload()
    assert saved["daytime"]
    forecasts[0].clear()
    replacement = system(hass)
    with patch.object(replacement.store, "async_load", AsyncMock(return_value=saved)):
        await replacement._async_restore_state()
    reading(hass, LIVING, temperature=21)
    replacement.zones[ROOM].actual_setpoint = 21
    await load(hass, replacement)
    assert replacement.daytime_status["zones"][ROOM]["target"] == 21
    assert room_writes(hass) == [21]


async def test_shutdown_cancels_hourly_task_and_reconfigure_disables_it(hass, forecasts):
    co = system(hass)
    co.daytime.update(NOW, 6)
    pending = co.async_shutdown_listeners()
    if pending:
        await pending
    assert not forecasts[1]
    co = system(hass)
    await load(hass, co)
    co.entry.options["daytime"] = {"mode": "off"}
    await co.async_reconfigure()
    assert co.daytime is None
    assert co.daytime_status == {"mode": "off", "zones": {}}
