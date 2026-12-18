"""Combined strategy on a local HA test instance, without external devices."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from test_coordinator_daytime import LUX, NOW, ROOM, reading, room_writes
from test_coordinator_daytime import forecasts as forecasts
from test_coordinator_smoke import (
    BOILER,
    BURNER,
    LIVING,
    MASTER,
    build,
    full_options,
    pin_clock,
    run_cycle,
)
from test_coordinator_smoke import hass as hass

from custom_components.climatepilot import const as c
from custom_components.climatepilot.daytime_settings import DEFAULT_DAYTIME
from custom_components.climatepilot.options_flow import update_burner_confirmation

WATER = "sensor.hot_water_burning_state"


def setup_house(hass, mode="sync", *, guard=False, weather=False, daytime_mode=None):
    settings = {
        "mode": mode,
        "zone_id": ROOM,
        "trigger_ids": ["master_bedroom"],
        "cap": 22,
        "max_minutes": 60,
        "burn_minutes": 8,
        "window_minutes": 60,
        "cooldown_minutes": 30,
        "sun_guard": guard,
    }
    options = full_options(
        control_mode="coordinate",
        companion=settings,
        dhw_burner_state_entity=WATER,
        burner_circuit="heating",
        burner_confirmed=True,
        daytime={
            **DEFAULT_DAYTIME,
            "mode": daytime_mode or ("auto" if weather else "off"),
            "weather_entity": "weather.hourly",
            "lux_entity": LUX,
        },
    )
    options[c.CONF_ZONES][0]["schedule"]["slots"] = [
        {"at": "09:00", "setpoint": 19, "weather": weather},
        {"at": "17:00", "setpoint": 22},
    ]
    update_burner_confirmation({}, options)
    options[c.CONF_BURNER_CONFIRMATION]["confirmed_at"] = (NOW - timedelta(hours=1)).isoformat()
    co, _ = build(hass, **options)
    pin_clock(co, NOW)
    co._started_at = NOW - timedelta(hours=1)
    co.async_request_refresh = AsyncMock()
    saved = {}

    async def persist(data):
        saved.clear()
        saved.update(deepcopy(data))

    co.store.async_save = AsyncMock(side_effect=persist)
    co.store.async_load = AsyncMock(side_effect=lambda: deepcopy(saved))
    reading(hass, LIVING, temperature_unit="°C", current_temperature=19, hvac_action="idle")
    reading(hass, MASTER, temperature_unit="°C")
    reading(hass, BOILER)
    reading(hass, BURNER, state="Standby")
    reading(hass, WATER, state="Standby")
    reading(hass, LUX, state="1000", unit_of_measurement="lx")
    return co


async def test_sync_waits_for_feedback_then_exits_without_a_reverse_call(hass):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    assert room_writes(hass) == [19.5]
    assert co.setpoint_source(ROOM) == "companion"
    assert co.active_zone_count == 1
    when = NOW + timedelta(seconds=3)
    reading(hass, LIVING, when, temperature=19.5)
    await run_cycle(co, when)
    assert co.companion.status[ROOM]["phase"] == "waiting"
    await run_cycle(co, when + timedelta(seconds=181))
    assert room_writes(hass) == [19.5, 20]
    when += timedelta(seconds=184)
    reading(hass, LIVING, when, temperature=20, hvac_action="heating")
    await run_cycle(co, when)
    assert co.companion.status[ROOM]["phase"] == "active" and co.active_zone_count == 2
    when += timedelta(seconds=65)
    reading(hass, MASTER, when, hvac_action="idle")
    await run_cycle(co, when)
    assert room_writes(hass) == [19.5, 20, 19]
    reading(hass, LIVING, when + timedelta(seconds=1), temperature=19, hvac_action="idle")
    await run_cycle(co, when + timedelta(seconds=1))
    assert not co.companion.engine.has_session
    assert co.zones[ROOM].manual_override is None


@pytest.mark.parametrize("interrupt", ["none", "hot", "other", "unknown", "boiler", "stale"])
async def test_smart_observes_two_complete_cycles_and_system_interlocks(hass, interrupt):
    co = setup_house(hass, "smart")
    for sec, on in [(0, False), (1, True), (332, False), (800, False), (1000, True), (1356, False)]:
        when = NOW + timedelta(seconds=sec)
        reading(hass, BURNER, when, state="Heating Water" if on else "Standby")
        if sec == 800 and interrupt == "other":
            reading(hass, MASTER, when, hvac_action="idle")
        if sec == 800 and interrupt == "unknown":
            reading(hass, WATER, when, state="unavailable")
        if sec == 800 and interrupt == "boiler":
            reading(hass, BOILER, when, state="off")
        if sec == 1000:
            reading(hass, MASTER, when, hvac_action="heating")
            reading(hass, BOILER, when)
            reading(hass, WATER, when, state="Standby")
        if sec == 1356 and interrupt == "stale":
            reading(hass, LIVING, when - timedelta(minutes=31))
        await run_cycle(co, when)
    assert room_writes(hass) == []
    if interrupt == "hot":
        reading(hass, WATER, when + timedelta(seconds=1), state="Heating Water")
    await run_cycle(co, when + timedelta(seconds=6))
    assert room_writes(hass) == ([19.5] if interrupt == "none" else [])


async def test_companion_solar_protection_without_weather_mode(hass):
    co = setup_house(hass, guard=True)
    reading(hass, LUX, state="unavailable")
    await run_cycle(co, NOW)
    assert not room_writes(hass)
    assert "照" in co.companion.status[ROOM]["reason"]
    assert co.daytime is None


async def test_write_ahead_storage_failure_prevents_boost(hass):
    co = setup_house(hass)
    co.store.async_save = AsyncMock()
    await run_cycle(co, NOW)
    assert not room_writes(hass)
    assert co.zones[ROOM].pending_command is None
    assert "保存" in co.companion.status[ROOM]["reason"]


async def test_user_takes_over_during_companion(hass):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    when = NOW + timedelta(seconds=3)
    reading(hass, LIVING, when, temperature=21)
    await run_cycle(co, when)
    assert co.setpoint_source(ROOM) == "manual"
    assert room_writes(hass) == [19.5]


async def test_weather_is_the_base_for_companion_not_the_schedule_floor(hass, forecasts):
    co = setup_house(hass, weather=True)
    await run_cycle(co, NOW)
    await hass.async_block_till_done()
    await run_cycle(co, NOW + timedelta(seconds=1))
    assert room_writes(hass) == [21]
    when = NOW + timedelta(seconds=4)
    reading(hass, LIVING, when, temperature=21)
    await run_cycle(co, when)
    await run_cycle(co, NOW + timedelta(seconds=68))
    assert room_writes(hass) == [21, 21.5]
    assert co.companion.status[ROOM]["normal"] == 21
    assert co.zone_schedule(ROOM).active_slot(when).setpoint == 19


async def test_restart_unwinds_an_issued_trial_instead_of_replaying(hass):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    saved = await co.store.async_load()
    assert saved["companion"]["session"]["targets"] == [19.5]
    other = setup_house(hass, "off")
    other.store.async_load = AsyncMock(return_value=saved)
    await other._async_restore_state()
    when = NOW + timedelta(seconds=65)
    reading(hass, LIVING, when, temperature=19.5, hvac_action="heating")
    await run_cycle(other, when)
    assert room_writes(hass) == [19.5, 19]
    assert other.zones[ROOM].manual_override is None
    assert other.companion.status[ROOM]["phase"] == "restoring"


async def test_state_change_during_persistence_invalidates_the_trial(hass):
    co = setup_house(hass)
    save = co.store.async_save

    async def interrupted(payload):
        await save(payload)
        reading(hass, MASTER, NOW + timedelta(seconds=1), hvac_action="idle")

    co.store.async_save = interrupted
    await run_cycle(co, NOW)
    assert room_writes(hass) == []
    assert not co.companion.engine.has_session
    assert co.zones[ROOM].last_command is None
    saved = await co.store.async_load()
    assert "companion" not in saved and saved["zones"][ROOM]["last_command"] is None


async def test_strong_sun_with_rising_room_prevents_trial_without_weather_slot(hass):
    co = setup_house(hass, guard=True)
    for minutes in (0, 3, 15, 27, 30):
        when = NOW + timedelta(minutes=minutes)
        reading(hass, LIVING, when, current_temperature=18.5 if minutes < 15 else 19)
        reading(hass, MASTER, when, hvac_action="heating" if minutes == 30 else "idle")
        reading(hass, LUX, when, state="10000")
        await run_cycle(co, when)
    assert room_writes(hass) == []
    assert "强光" in co.companion.status[ROOM]["reason"]


async def test_raw_sensor_observer_survives_batched_events_without_direct_writes(hass):
    co = setup_house(hass, "smart")
    await run_cycle(co, NOW)
    co.companion.start()
    try:
        for sec, state in [
            (1, "Heating Water"),
            (210, "Standby"),
            (350, "Heating Water"),
            (600, "Standby"),
        ]:
            reading(hass, BURNER, NOW + timedelta(seconds=sec), state=state)
        await hass.async_block_till_done()
        assert room_writes(hass) == []
        assert co.companion.window.deadline == NOW.timestamp() + 605
        await run_cycle(co, NOW + timedelta(seconds=606))
        assert room_writes(hass) == [19.5]
    finally:
        co.companion.stop()


async def test_smart_ignores_hot_water_when_thermostat_is_throttled(hass):
    co = setup_house(hass, "smart")
    for sec, state in [
        (0, "Standby"),
        (1, "Heating Water"),
        (210, "Standby"),
        (350, "Heating Water"),
        (600, "Standby"),
    ]:
        when = NOW + timedelta(seconds=sec)
        reading(hass, BURNER, when, state=state)
        await run_cycle(co, when)
    co.zones[ROOM].last_write_at = when
    await run_cycle(co, when + timedelta(seconds=6))
    assert co.companion.trial == ROOM and not room_writes(hass)
    reading(hass, WATER, when + timedelta(seconds=10), state="Heating Water")
    await run_cycle(co, when + timedelta(seconds=61))
    assert not room_writes(hass) and not co.companion.engine.has_session


@pytest.mark.parametrize("interruption", ["none", "withdraw", "dhw", "expired", "other_request"])
async def test_smart_revalidates_the_pair_until_first_dispatch(hass, interruption):
    co = setup_house(hass, "smart")
    if interruption == "expired":
        co.companion.window.window = 900
    await run_cycle(co, NOW)
    co.companion.start()
    try:
        for sec, on in [(1, True), (210, False), (550, True), (890, False)]:
            reading(
                hass,
                BURNER,
                NOW + timedelta(seconds=sec),
                state="Heating Water" if on else "Standby",
            )
        await hass.async_block_till_done()
        co.zones[ROOM].last_write_at = NOW + timedelta(seconds=890)
        await run_cycle(co, NOW + timedelta(seconds=896))
        assert co.companion.trial == ROOM and not room_writes(hass)
        when = NOW + timedelta(seconds=897)
        back = when + timedelta(milliseconds=250)
        if interruption == "withdraw":
            reading(hass, MASTER, when, hvac_action="idle")
            reading(hass, MASTER, back, hvac_action="heating")
        elif interruption == "dhw":
            reading(hass, WATER, when, state="Heating Water")
            reading(hass, WATER, back, state="Standby")
        elif interruption == "other_request":
            reading(hass, LIVING, when, hvac_action="heating")
            reading(hass, LIVING, back, hvac_action="idle")
        await hass.async_block_till_done()
        await run_cycle(co, NOW + timedelta(seconds=951))
        await run_cycle(co, NOW + timedelta(seconds=953))
        assert room_writes(hass) == ([19.5] if interruption == "none" else [])
        assert co.companion.engine.has_session is (interruption == "none")
    finally:
        co.companion.stop()


@pytest.mark.parametrize("phase", ["confirming", "waiting", "active", "companion_stops", "normal"])
async def test_batched_request_changes_end_issued_trial_without_restarting(hass, phase):
    co = setup_house(hass)
    co.companion.start()
    try:
        await run_cycle(co, NOW)
        if phase != "confirming":
            when = NOW + timedelta(seconds=1)
            reading(
                hass,
                LIVING,
                when,
                temperature=19.5,
                hvac_action="idle" if phase == "waiting" else "heating",
            )
            await hass.async_block_till_done()
            await run_cycle(co, when)
        when = NOW + timedelta(seconds=61)
        back = when + timedelta(milliseconds=250)
        if phase == "normal":
            reading(hass, MASTER, when, current_temperature=20)
        else:
            entity = LIVING if phase == "companion_stops" else MASTER
            reading(hass, entity, when, hvac_action="idle")
            reading(hass, entity, back, hvac_action="heating")
        if phase == "confirming":
            reading(hass, LIVING, back, temperature=19.5, hvac_action="heating")
        await hass.async_block_till_done()
        await run_cycle(co, NOW + timedelta(seconds=63))
        if phase == "normal":
            assert room_writes(hass) == [19.5] and co.companion.status[ROOM]["phase"] == "active"
            return
        assert room_writes(hass) == [19.5, 19]
        assert co.companion.status[ROOM]["phase"] == "restoring"
        # The companion observer has nothing left to cancel during recovery.
        co.async_request_refresh.reset_mock()
        reading(hass, MASTER, NOW + timedelta(seconds=64), hvac_action="idle")
        await hass.async_block_till_done()
        co.async_request_refresh.assert_not_called()
        when = NOW + timedelta(seconds=65)
        reading(hass, MASTER, when, hvac_action="heating")
        reading(hass, LIVING, when, temperature=19, hvac_action="idle")
        await hass.async_block_till_done()
        await run_cycle(co, when)
        await run_cycle(co, NOW + timedelta(seconds=250))
        assert co.companion.status[ROOM]["phase"] == "cooldown"
        assert room_writes(hass) == [19.5, 19]
    finally:
        co.companion.stop()


@pytest.mark.parametrize(
    ("mode", "weather", "suggestion"), [("preview", True, 21), ("auto", False, None)]
)
@pytest.mark.parametrize("cancel", [False, True])
async def test_non_applied_weather_reports_final_plan_and_keeps_suggestion(
    hass, forecasts, mode, weather, suggestion, cancel
):
    co = setup_house(hass, weather=weather, daytime_mode=mode)
    reading(hass, MASTER, hvac_action="idle")
    await run_cycle(co, NOW)
    await hass.async_block_till_done()
    when = NOW + timedelta(seconds=2)
    reading(hass, MASTER, when, hvac_action="heating")
    if cancel:
        co.store.async_save = AsyncMock()
    await run_cycle(co, when)
    report = co.daytime_status["zones"][ROOM]
    expected = 19 if cancel else 19.5
    assert report["target"] == report["requested"] == suggestion and not report["applied"]
    assert report["effective"] == co.zone_decisions[ROOM].effective == expected
    assert room_writes(hass) == ([] if cancel else [19.5])


@pytest.mark.parametrize("accepted", [False, True])
async def test_restore_has_finite_budget_even_when_service_accepts_but_never_echoes(hass, accepted):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    when = NOW + timedelta(seconds=2)
    reading(hass, LIVING, when, temperature=19.5, hvac_action="heating")
    await run_cycle(co, when)
    co.adapter.async_set_temperature = AsyncMock(return_value=accepted)
    co.zone_coordinator.retry_max = 1
    for i in range(1, 6):
        when = NOW + timedelta(seconds=i * 100)
        reading(hass, MASTER, when, hvac_action="idle")
        await run_cycle(co, when)
    writes = [
        args.args[1]
        for args in co.adapter.async_set_temperature.await_args_list
        if args.args[0] == LIVING
    ]
    assert writes == [19, 19]
    assert co.companion.status[ROOM]["phase"] == "restore_blocked"
    reading(hass, LIVING, when + timedelta(seconds=2), temperature=21)
    await run_cycle(co, when + timedelta(seconds=2))
    assert co.setpoint_source(ROOM) == "manual"


async def test_restore_rechecks_thermostat_after_another_room_write(hass):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    when = NOW + timedelta(seconds=2)
    reading(hass, LIVING, when, temperature=19.5, hvac_action="heating")
    await run_cycle(co, when)
    when = NOW + timedelta(seconds=100)
    reading(hass, MASTER, when, hvac_action="idle")
    co.zones[ROOM] = co.zones.pop(ROOM)

    async def write(entity, target):
        assert entity == MASTER
        reading(hass, LIVING, when + timedelta(seconds=1), temperature=21)
        return True

    co.adapter.async_set_temperature = AsyncMock(side_effect=write)
    await run_cycle(co, when)
    assert co.adapter.async_set_temperature.await_count == 1
    await run_cycle(co, when + timedelta(seconds=2))
    assert co.setpoint_source(ROOM) == "manual"
