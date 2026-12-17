"""Local dates, current room readbacks and single-notification behaviour."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from homeassistant.components import persistent_notification
from homeassistant.core import SupportsResponse, callback
from test_coordinator_smoke import BOILER, LIVING, MASTER, calls_to, pin_clock
from test_coordinator_smoke import hass as hass
from test_heating_switches import mode, setup

from custom_components.climatepilot import heating_reminder as reminder
from custom_components.climatepilot.const import CONF_HEATING_REMINDER_WEATHER_ENTITY

NOW = datetime(2026, 12, 16, 19, tzinfo=timezone(timedelta(hours=8)))
ROOMS = [("off", 17, "°C"), ("off", 17, "°C"), ("off", 16, "°C")]


def days(first=10, second=12):
    return [
        {"datetime": "2026-12-18", "temperature": second},
        {"datetime": "2026-12-16T16:00:00Z", "temperature": first, "templow": 1},
        {"datetime": "2026-12-16T15:59:59Z", "temperature": 22},
    ]


def result(rooms=ROOMS, rows=None, unit="°C", boiler="off", blocked=False):
    forecast = reminder.daily_forecast(days() if rows is None else rows, unit, NOW)
    return reminder.evaluate(rooms, boiler, blocked, forecast)


def test_local_day_selection_and_public_summary():
    assert result() == {
        "status": "suggest",
        "tomorrow": "2026-12-17",
        "day_after": "2026-12-18",
        "tomorrow_high": 10,
        "day_after_high": 12,
    }


@pytest.mark.parametrize(
    ("temps", "highs", "suggest"),
    [
        ([18, 18], (12, 12), True),
        ([16, 20], (9, 12), True),
        ([18, 18.01], (12, 12), False),
        ([17, 17], (12.01, 11), False),
        ([17], (11, 13), False),
    ],
)
def test_unrounded_thresholds(temps, highs, suggest):
    output = result([("off", t, "°C") for t in temps], days(*highs))
    assert (output is not None) == suggest


def test_fahrenheit_boundaries():
    report = result([("off", 64.4, "°F")], days(50, 53.6), "°F")
    assert report["tomorrow_high"] == pytest.approx(10)
    assert report["day_after_high"] == pytest.approx(12)
    assert result([("off", 65, "°F")]) is None


@pytest.mark.parametrize(
    "rows",
    [
        [],
        days()[:1],
        [*days(), days()[1]],
        [*days(), days(13)[1]],
        days(None),
        days(False),
        days(float("nan")),
        days(float("inf")),
        days("11"),
        [{"datetime": "not-a-date", "temperature": 11}, days()[1]],
        [{"datetime": "2026-12-18T12:00:00", "temperature": 9}, days()[1]],
    ],
)
def test_incomplete_or_ambiguous_days(rows):
    assert result(rows=rows) == {"status": "insufficient", "reason": "forecast_incomplete"}


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"rooms": []}, "no_rooms"),
        ({"rooms": [*ROOMS, ("unavailable", 5, "°C")]}, "room_unavailable"),
        ({"rooms": [*ROOMS, ("off", None, "°C")]}, "missing_temperature"),
        ({"rooms": [("off", 17, None)]}, "unsupported_unit"),
        ({"boiler": "unknown"}, "boiler_unavailable"),
        ({"unit": None}, "unsupported_unit"),
    ],
)
def test_missing_inputs_are_explicit(kwargs, reason):
    assert result(**kwargs) == {"status": "insufficient", "reason": reason}


def test_switching_any_room_or_boiler_on_blocks_advice():
    assert result(blocked=True) is None
    assert result(rooms=[*ROOMS, ("heat", 17, "°C")]) is None
    assert result(boiler="heat") is None


WEATHER = "weather.daily"


def source(hass, state="rainy"):
    hass.states.async_set(WEATHER, state, {"temperature_unit": "°C", "supported_features": 1})


def install(hass, *, control_mode="observe", enabled=True):
    co = setup(
        hass,
        control_mode=control_mode,
        **{
            CONF_HEATING_REMINDER_WEATHER_ENTITY: WEATHER if enabled else None,
        },
    )
    del co.async_shutdown_listeners  # use the real lifecycle after build()
    pin_clock(co, NOW)
    for entity in (LIVING, MASTER):
        attrs = dict(hass.states.get(entity).attributes)
        hass.states.async_set(
            entity, "off", {**attrs, "current_temperature": 17, "temperature_unit": "°C"}
        )
    source(hass)
    return co


@pytest.fixture
def weather(hass):
    report = {"days": days(), "calls": [], "added": [], "removed": []}

    async def forecasts(call):
        report["calls"].append(dict(call.data))
        if "waiting" in report:
            report["waiting"].set()
            await report["continue"].wait()
        if "error" in report:
            raise report["error"]
        return {WEATHER: {"forecast": report["days"]}}

    @callback
    def notification(kind, values):
        report[kind.value].extend(values.values())

    hass.services.async_register(
        "weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY
    )
    remove = persistent_notification.async_register_callback(hass, notification)
    yield report
    remove()


@pytest.mark.parametrize("control_mode", ["paused", "observe", "coordinate"])
async def test_start_without_panel_and_rearm_only_after_two_warm_highs(hass, weather, control_mode):
    co = install(hass, control_mode=control_mode)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert co.heating_reminder == result()
    assert len(weather["added"]) == 1
    assert weather["calls"] == [{"entity_id": WEATHER, "type": "daily"}]
    original = weather["added"][0]
    assert "17" not in original["message"]
    assert "weather." not in original["message"]
    persistent_notification.async_dismiss(hass, original["notification_id"])
    for highs in [(10, 10), (13, 12), (11, 9)]:
        weather["days"] = days(*highs)
        co.reminder.refresh()
        co.reminder.refresh()
        await hass.async_block_till_done()
    assert len(weather["calls"]) == 4
    assert len(weather["added"]) == 1
    weather["days"] = days(13, 14)
    co.reminder.refresh()
    await hass.async_block_till_done()
    assert co.heating_reminder is None
    weather["days"] = days()
    co.reminder.refresh()
    await hass.async_block_till_done()
    assert len(weather["added"]) == 2
    assert weather["added"][1]["notification_id"] == original["notification_id"]
    mode(hass, MASTER, "heat", "idle")
    await hass.async_block_till_done()
    assert co.heating_reminder is None
    assert len(weather["removed"]) == 2
    assert len(weather["calls"]) == 6
    co.async_shutdown_listeners()


async def test_restart_and_outage_do_not_reissue(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert co.async_shutdown_listeners() is None
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert co.heating_reminder == result()
    assert len(weather["added"]) == 1
    source(hass, "unavailable")
    await hass.async_block_till_done()
    assert co.heating_reminder["reason"] == "forecast_unavailable"
    source(hass)
    await hass.async_block_till_done()
    assert co.heating_reminder == result()
    assert len(weather["added"]) == 1
    co.async_shutdown_listeners()


async def test_pending_forecast_does_not_block_control_or_resurrect_advice(hass, weather):
    co = install(hass)
    weather.update(waiting=asyncio.Event(), **{"continue": asyncio.Event()})
    co.async_setup_listeners()
    await asyncio.wait_for(weather["waiting"].wait(), 2)
    mode(hass, LIVING, "heat")
    await asyncio.wait_for(co._async_update_data(), 2)
    weather["continue"].set()
    await hass.async_block_till_done()
    assert co.heating_reminder is None
    assert not weather["added"]
    assert not calls_to(hass, "climate")
    co.async_shutdown_listeners()


async def test_failed_forecast_replaces_cached_advice(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    weather["error"] = TimeoutError()
    co.reminder.refresh()
    await hass.async_block_till_done()
    assert co.heating_reminder["reason"] == "forecast_unavailable"
    assert len(weather["removed"]) == 1
    co.async_shutdown_listeners()


async def test_failed_reservation_leaves_panel_and_blocks_delivery(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    with patch.object(co.reminder.store, "async_save", return_value=None):
        await hass.async_block_till_done()
    assert co.heating_reminder == {**result(), "notification_error": True}
    assert not weather["added"]
    co.async_shutdown_listeners()


async def test_midnight_changes_dates_without_dismissing_unread_notice(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    pin_clock(co, NOW + timedelta(hours=5))
    weather["days"] = [
        {"datetime": "2026-12-18T03:00:00Z", "temperature": 9},
        {"datetime": "2026-12-19T03:00:00Z", "temperature": 8},
    ]
    weather["waiting"] = asyncio.Event()
    weather["continue"] = asyncio.Event()
    co.reminder.refresh()
    await asyncio.wait_for(weather["waiting"].wait(), 2)
    assert co.heating_reminder.get("tomorrow") != "2026-12-17"
    assert not weather["removed"]
    weather["continue"].set()
    await hass.async_block_till_done()
    assert co.heating_reminder["tomorrow"] == "2026-12-18"
    assert co.heating_reminder["day_after_high"] == 8
    assert len(weather["added"]) == 1
    assert not weather["removed"]
    co.async_shutdown_listeners()


@pytest.mark.parametrize("change", ["open", "unload", "rebind"])
async def test_recheck_between_reserving_and_sending(hass, weather, change):
    co = install(hass)
    co.async_setup_listeners()
    store = co.reminder.store
    save = store.async_save
    began = asyncio.Event()
    release = asyncio.Event()

    async def delayed(value):
        await save(value)
        if value:
            began.set()
            await release.wait()

    with patch.object(store, "async_save", side_effect=delayed):
        await asyncio.wait_for(began.wait(), 3)
        if change == "unload":
            pending = co.async_shutdown_listeners()
            assert pending is not None
        elif change == "open":
            mode(hass, LIVING, "heat")
        else:
            co.entry.options = {
                **co.entry.options,
                CONF_HEATING_REMINDER_WEATHER_ENTITY: "weather.new",
            }
        release.set()
        if change == "unload":
            await pending
        await hass.async_block_till_done()
    assert not weather["added"]
    assert await store.async_load() is False
    if change != "unload":
        co.async_shutdown_listeners()


async def test_unavailable_room_never_uses_retained_temperature(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert co.heating_reminder == result()
    hass.states.async_set(MASTER, "unavailable")
    await hass.async_block_till_done()
    assert co.heating_reminder == {"status": "insufficient", "reason": "room_unavailable"}
    assert len(weather["removed"]) == 1
    co.async_shutdown_listeners()


async def test_grace_and_external_heat_suppress_reminders(hass, weather):
    co = install(hass)
    co._started_at = NOW
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert not weather["added"]
    pin_clock(co, NOW + timedelta(minutes=10))
    mode(hass, BOILER, "heat")
    await hass.async_block_till_done()
    assert not weather["added"]
    assert co.heating_reminder is None
    co.async_shutdown_listeners()


async def test_notification_error_does_not_repeat_or_hide_suggestion(hass, weather):
    co = install(hass)
    with patch.object(
        persistent_notification, "async_create", side_effect=RuntimeError("delivery")
    ):
        co.async_setup_listeners()
        await hass.async_block_till_done()
    assert co.heating_reminder == {**result(), "notification_error": True}
    co.reminder.recheck()
    await hass.async_block_till_done()
    assert not weather["added"]
    co.async_shutdown_listeners()


async def test_unload_during_weather_fetch(hass, weather):
    co = install(hass)
    weather["waiting"] = asyncio.Event()
    weather["continue"] = asyncio.Event()
    co.async_setup_listeners()
    await asyncio.wait_for(weather["waiting"].wait(), 2)
    co.async_shutdown_listeners()
    weather["continue"].set()
    await hass.async_block_till_done()
    assert not weather["added"]
    assert co.heating_reminder is None


async def test_climate_entities_use_ha_display_unit_if_omitted(hass, weather):
    co = install(hass)
    for entity in (LIVING, MASTER):
        hass.states.async_set(entity, "off", {"current_temperature": 16})
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert co.heating_reminder == result()
    assert len(weather["added"]) == 1
    co.async_shutdown_listeners()


async def test_unread_notice_survives_unrelated_settings_reload_during_grace(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert len(weather["added"]) == 1
    co.entry.options = {**co.entry.options, "outdoor_stale_minutes": 120}
    assert co.async_shutdown_listeners() is None
    co = install(hass)
    co._started_at = NOW
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert co.heating_reminder is None
    assert not weather["removed"]
    assert len(weather["added"]) == 1
    co.entry.options = {**co.entry.options, CONF_HEATING_REMINDER_WEATHER_ENTITY: None}
    co.async_shutdown_listeners()
    assert len(weather["removed"]) == 1


async def test_dismiss_failure_visible_until_recovery(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    with patch.object(persistent_notification, "async_dismiss", side_effect=OSError):
        mode(hass, LIVING, "heat")
        await hass.async_block_till_done()
    assert co.heating_reminder == {"status": "dismiss_failed", "notification_error": True}
    co.reminder.recheck()
    await hass.async_block_till_done()
    assert co.heating_reminder is None
    assert len(weather["removed"]) == 1
    co.async_shutdown_listeners()


async def test_failed_observation_removes_advice_without_affecting_control(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    assert co.heating_reminder == result()
    with patch.object(co.reminder, "_report", side_effect=RuntimeError("observer failure")):
        await co._async_update_data()
        await hass.async_block_till_done()
    assert len(weather["removed"]) == 1
    assert co.heating_reminder == {"status": "insufficient", "reason": "reminder_unavailable"}
    co.reminder.recheck()
    await hass.async_block_till_done()
    assert co.heating_reminder == result()
    assert not calls_to(hass, "climate")
    assert len(weather["added"]) == 1
    co.async_shutdown_listeners()


async def test_actual_query_timeout_does_not_leave_an_old_suggestion(hass, weather):
    co = install(hass)
    co.async_setup_listeners()
    await hass.async_block_till_done()
    weather["waiting"] = asyncio.Event()
    weather["continue"] = asyncio.Event()
    with patch.object(reminder, "FORECAST_TIMEOUT", 0.05):
        co.reminder.refresh()
        await asyncio.wait_for(hass.async_block_till_done(), 2)
    assert weather["waiting"].is_set()
    assert co.heating_reminder["reason"] == "forecast_unavailable"
    assert len(weather["removed"]) == 1
    co.async_shutdown_listeners()
