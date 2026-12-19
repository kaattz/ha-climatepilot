"""Replay room writes and real HA state events across control cycle boundaries."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import Context
from homeassistant.helpers.event import async_track_state_change_event
from test_coordinator_companion import setup_house
from test_coordinator_daytime import NOW, ROOM, reading, room_writes, system
from test_coordinator_daytime import forecasts as forecasts
from test_coordinator_smoke import BURNER, LIVING, MASTER, pin_clock, run_cycle
from test_coordinator_smoke import hass as hass

from custom_components.climatepilot.coordinator import ClimatePilotCoordinator


def at(seconds):
    return NOW + timedelta(seconds=seconds)


async def _weather_write(hass, forecasts):
    for row in forecasts[0]:
        row.update(temperature=10, condition="rainy")
    co = system(hass)
    reading(hass, LIVING, temperature=22, current_temperature=20)
    co._build_zones(co.entry.options)
    await run_cycle(co, NOW)
    await hass.async_block_till_done()
    await run_cycle(co, at(2))
    assert room_writes(hass) == [21.5]
    return co


@pytest.mark.parametrize("batched", [True, False])
async def test_panel_writeback_after_exact_weather_echo(hass, forecasts, batched):
    co = await _weather_write(hass, forecasts)
    stop = async_track_state_change_event(hass, [LIVING], co._handle_state_event)
    try:
        reading(hass, LIVING, at(2.025), temperature=21.5)
        if not batched:
            await hass.async_block_till_done()
            await run_cycle(co, at(2.1))
        reading(hass, LIVING, at(2.228), temperature=21)
        reading(hass, LIVING, at(3), hvac_action="idle")
        await hass.async_block_till_done()
        await run_cycle(co, at(6))
        zone = co.zones[ROOM]
        assert zone.manual_override is None and zone.mode == "auto"
        assert zone.last_external_change is None and zone.pending_command is None
        assert zone.actual_setpoint == 21 and zone.effective_setpoint == 21.5
        assert co.setpoint_source(ROOM) == "daytime"
        assert "回写" in co.zone_summary(ROOM)
        report = co.daytime_status["zones"][ROOM]
        assert report["target"] == 21.5 and "回写" in report["reason"]
        assert not any(e["category"] == "manual_override" for e in co.timeline)
        await run_cycle(co, at(180))
        assert room_writes(hass) == [21.5]
        assert co.comfort[ROOM].verdict == "unknown"
        await run_cycle(co, at(8 * 3600))
        assert co.setpoint_source(ROOM) == "schedule"
        assert room_writes(hass) == [21.5, 22]
    finally:
        stop()


@pytest.mark.parametrize("turns", [(21.5,), (20.5, 20, 21, 21.5)])
async def test_panel_user_return_to_original_target_in_same_batch(hass, forecasts, turns):
    co = await _weather_write(hass, forecasts)
    stop = async_track_state_change_event(hass, [LIVING], co._handle_state_event)
    try:
        reading(hass, LIVING, at(2.025), temperature=21.5)
        reading(hass, LIVING, at(2.228), temperature=21)
        for index, value in enumerate(turns):
            reading(hass, LIVING, at(3 + index * 0.2), temperature=value)
        await hass.async_block_till_done()
        await run_cycle(co, at(6))
        zone = co.zones[ROOM]
        assert zone.manual_override.value == zone.actual_setpoint == 21.5
        assert co.setpoint_source(ROOM) == "manual"
        await run_cycle(co, at(180))
        assert room_writes(hass) == [21.5]
    finally:
        stop()


@pytest.mark.parametrize("change", ["user", "late", "no_echo", "higher", "larger", "subsequent"])
async def test_manual_input_still_wins_after_automatic_half_degree(hass, forecasts, change):
    co = await _weather_write(hass, forecasts)
    stop = async_track_state_change_event(hass, [LIVING], co._handle_state_event)
    try:
        if change != "no_echo":
            reading(hass, LIVING, at(2.025), temperature=21.5)
        value = {"higher": 22, "larger": 20}.get(change, 21)
        when = at(2.501 if change == "late" else 2.228)
        hass.states.async_set(
            LIVING,
            "heat",
            {**hass.states.get(LIVING).attributes, "temperature": value},
            timestamp=when.timestamp(),
            context=Context(user_id="resident") if change == "user" else None,
        )
        await hass.async_block_till_done()
        await run_cycle(co, at(6))
        zone = co.zones[ROOM]
        if change == "subsequent":
            assert zone.manual_override is None
            value = 20.5
            reading(hass, LIVING, at(9), temperature=value)
            await hass.async_block_till_done()
            await run_cycle(co, at(10))
        assert zone.manual_override.value == zone.actual_setpoint == value
        assert co.setpoint_source(ROOM) == "manual"
        assert room_writes(hass) == [21.5]
    finally:
        stop()


def _half_degree_schedule(hass):
    co = system(hass, "off")
    co.entry.options["zones"][0]["schedule"]["slots"] = [
        {"at": "09:00", "setpoint": 21.5},
        {"at": "10:00", "setpoint": 21.5},
        {"at": "17:00", "setpoint": 22},
    ]
    co._build_zones(co.entry.options)
    return co


@pytest.mark.parametrize("release", ["slot", "target"])
async def test_panel_writeback_at_boundary_expires_with_plan(hass, release):
    co = _half_degree_schedule(hass)
    await run_cycle(co, NOW)
    assert room_writes(hass) == [21.5]
    reading(hass, LIVING, at(0.025), temperature=21.5)
    await run_cycle(co, at(0.1))
    reading(hass, LIVING, at(0.5), temperature=21)
    await run_cycle(co, at(3))
    await run_cycle(co, at(80))
    zone = co.zones[ROOM]
    assert zone.manual_override is None and zone.last_confirmed_write is None
    assert room_writes(hass) == [21.5]
    if release == "slot":
        await run_cycle(co, at(3600))
        assert room_writes(hass) == [21.5, 21.5]
    else:
        # Change the effective target without changing the slot key.
        reading(hass, LIVING, at(119), min_temp=22)
        await run_cycle(co, at(120))
        assert room_writes(hass) == [21.5, 22]
    assert "回写" not in co.zone_summary(ROOM)


@pytest.mark.parametrize("kind", ["failed", "trial"])
async def test_failed_and_companion_writes_do_not_mask_external_changes(hass, kind):
    if kind == "failed":
        co = _half_degree_schedule(hass)
        co.adapter.async_set_temperature = AsyncMock(return_value=False)
        target = 21.5
    else:
        co = setup_house(hass)
        target = 19.5
    await run_cycle(co, NOW)
    assert co.zones[ROOM].last_command.target == target
    reading(hass, LIVING, at(0.025), temperature=target)
    await run_cycle(co, at(0.1))
    reading(hass, LIVING, at(0.228), temperature=target - 0.5)
    await run_cycle(co, at(3))
    assert co.zones[ROOM].manual_override.value == target - 0.5


@pytest.mark.parametrize("first", ["off", "heat", "unavailable", "unknown", "ready"])
async def test_restart_late_knx_target_keeps_weather_automatic(hass, forecasts, first):
    """HA may load the integration before KNX has a usable setpoint."""
    original = system(hass)
    saved = original._state_payload()
    if first == "ready":
        reading(hass, LIVING, temperature=20)
    else:
        stale = 24 if first in ("unavailable", "unknown") else None
        reading(hass, LIVING, state=first, temperature=stale)
    co = ClimatePilotCoordinator(hass, original.entry)
    co.store.async_load = AsyncMock(return_value=saved)
    co.async_request_refresh = AsyncMock()
    co._started_at = NOW
    pin_clock(co, NOW)
    await co._async_update_data()
    zone = co.zones[ROOM]
    if first != "ready":
        assert zone.actual_setpoint is None
        reading(hass, LIVING, at(10), state="off", temperature=None)
        await run_cycle(co, at(10))
        reading(hass, LIVING, at(40), state=first if first == "off" else "heat", temperature=20)
        await run_cycle(co, at(40))
    reading(hass, LIVING, at(41), temperature=20)
    await run_cycle(co, at(41))
    assert zone.actual_setpoint == 20
    assert zone.mode == "auto" and zone.manual_override is None
    assert zone.last_external_change is None
    assert not room_writes(hass)
    await run_cycle(co, at(121))
    await hass.async_block_till_done()
    await run_cycle(co, at(123))
    assert co.setpoint_source(ROOM) == "daytime"
    assert room_writes(hass) == [21]


@pytest.mark.parametrize("ready", [False, True])
@pytest.mark.parametrize("target", [21, 22])
async def test_restart_compares_restored_override_with_first_live_target(hass, ready, target):
    original = system(hass, "off")
    saved = original.arbiter.note_external_change(
        original.zones[ROOM], 21, at(-60), policy="fixed_duration", duration=timedelta(minutes=30)
    )
    reading(hass, LIVING, temperature=target if ready else None)
    co = ClimatePilotCoordinator(hass, original.entry)
    co.store.async_load = AsyncMock(return_value=original._state_payload())
    co._started_at = NOW
    pin_clock(co, NOW)
    await co._async_update_data()
    reading(hass, LIVING, at(40), temperature=target)
    await run_cycle(co, at(40))
    zone = co.zones[ROOM]
    assert zone.actual_setpoint == zone.manual_override.value == zone.effective_setpoint == target
    if target == saved.value:
        assert zone.manual_override.until == saved.until
    assert not room_writes(hass)


@pytest.mark.parametrize("change", ["none", "knx", "user", "knx_then_offline"])
async def test_first_target_and_manual_change_in_one_refresh(hass, change):
    original = system(hass, "off")
    reading(hass, LIVING, state="off", temperature=None)
    co = ClimatePilotCoordinator(hass, original.entry)
    co._started_at = NOW
    co.async_request_refresh = AsyncMock()
    stop = async_track_state_change_event(hass, [LIVING], co._handle_state_event)
    try:
        if change == "user":
            hass.states.async_set(
                LIVING,
                "heat",
                {"temperature": 22},
                context=Context(user_id="resident"),
                timestamp=at(40).timestamp(),
            )
        else:
            reading(hass, LIVING, at(40), temperature=20)
            if change in ("knx", "knx_then_offline"):
                reading(hass, LIVING, at(41), temperature=22)
        if change == "knx_then_offline":
            reading(hass, LIVING, at(42), state="unavailable", temperature=None)
        else:
            reading(hass, LIVING, at(42), hvac_action="heating")
        await hass.async_block_till_done()
        await run_cycle(co, at(43))
        zone = co.zones[ROOM]
        if change == "none":
            assert zone.manual_override is None and zone.mode == "auto"
        else:
            assert co.setpoint_source(ROOM) == "manual"
            assert zone.manual_override.value == 22
        assert not room_writes(hass)
    finally:
        stop()


@pytest.mark.parametrize("change", ["setpoint", "off", "system", "away", "unchanged"])
async def test_weather_rechecks_later_room_before_writing(hass, forecasts, change):
    co = system(hass)
    co.zones[ROOM] = co.zones.pop(ROOM)
    await run_cycle(co, NOW)
    await hass.async_block_till_done()
    calls = []

    async def write(entity, value):
        calls.append((entity, value))
        if entity == MASTER:
            if change == "setpoint":
                reading(hass, LIVING, at(101), temperature=23)
            elif change == "off":
                reading(hass, LIVING, at(101), state="off")
            elif change == "system":
                await co.async_set_system_target_temperature(23)
            elif change == "away":
                await co.async_set_zone_mode(ROOM, "away")
        return True

    co.adapter.async_set_temperature = write
    await run_cycle(co, at(100))
    assert calls[0] == (MASTER, 22)
    if change == "unchanged":
        assert calls[1:] == [(LIVING, 21)]
        return
    assert len(calls) == 1
    assert co.zones[ROOM].last_command is None
    await run_cycle(co, at(102))
    if change == "off":
        assert co.zones[ROOM].hvac_mode == "off"
    elif change == "away":
        assert co.zones[ROOM].mode == "away"
    else:
        assert co.zones[ROOM].manual_override.value == 23
    assert (LIVING, 21) not in calls


@pytest.mark.parametrize("stopped", [False, True])
async def test_on_time_echo_processed_after_timeout(hass, stopped):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    request = co.zones[ROOM].pending_command.request_id
    reading(hass, LIVING, at(89), temperature=19.5, hvac_action="heating")
    if stopped:
        reading(hass, MASTER, at(90), hvac_action="idle")
    await run_cycle(co, at(91))
    zone = co.zones[ROOM]
    assert zone.manual_override is None
    assert zone.last_confirmed_write.request_id == request
    assert zone.last_confirmed_write.at == at(89)
    assert co.companion.status[ROOM]["phase"] == ("restoring" if stopped else "active")
    assert room_writes(hass) == ([19.5, 19] if stopped else [19.5])


async def test_temperature_event_time_survives_later_action_only_update(hass):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    stop = async_track_state_change_event(hass, [LIVING], co._handle_state_event)
    try:
        reading(hass, LIVING, at(89), temperature=19.5)
        reading(hass, LIVING, at(91), hvac_action="heating")
        await hass.async_block_till_done()
        await run_cycle(co, at(92))
        assert co.companion.status[ROOM]["phase"] == "active"
        assert co.zones[ROOM].last_confirmed_write.at == at(89)
    finally:
        stop()


@pytest.mark.parametrize("kind", ["trial", "user", "outside_grace"])
async def test_only_unclaimed_late_trial_in_recovery_window_can_be_restored(hass, kind):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    await run_cycle(co, at(91))
    assert co.companion.status[ROOM]["phase"] == "restoring"
    when = at(401 if kind == "outside_grace" else 104)
    attrs = {**hass.states.get(LIVING).attributes, "temperature": 19.5}
    hass.states.async_set(
        LIVING,
        "heat",
        attrs,
        timestamp=when.timestamp(),
        context=Context(user_id="user") if kind == "user" else None,
    )
    await run_cycle(co, when)
    override = co.zones[ROOM].manual_override
    if kind == "trial":
        assert override is None
        assert room_writes(hass) == [19.5, 19]
    else:
        assert override.value == 19.5
        assert room_writes(hass) == [19.5]


@pytest.mark.parametrize("batched", [False, True])
async def test_superseded_echo_updates_actual_without_cancelling_manual_target(hass, batched):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    stop = async_track_state_change_event(hass, [LIVING], co._handle_state_event)
    try:
        reading(hass, LIVING, at(1), temperature=21)
        if not batched:
            await hass.async_block_till_done()
            await run_cycle(co, at(1))
        reading(hass, LIVING, at(5), temperature=19.5)
        await hass.async_block_till_done()
        await run_cycle(co, at(5))
        zone = co.zones[ROOM]
        assert zone.actual_setpoint == 19.5
        assert zone.manual_override.value == zone.effective_setpoint == 21
        assert room_writes(hass) == [19.5]
        await run_cycle(co, at(61))
        assert room_writes(hass) == [19.5, 21]
    finally:
        stop()


async def test_old_target_can_be_selected_by_user_after_grace(hass):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    reading(hass, LIVING, at(1), temperature=21)
    await run_cycle(co, at(1))
    reading(hass, LIVING, at(700), temperature=19.5)
    await run_cycle(co, at(700))
    assert co.zones[ROOM].manual_override.value == 19.5
    assert room_writes(hass) == [19.5]


@pytest.mark.parametrize("change", ["system", "away", "expired"])
async def test_trial_still_eligible_after_storage_await(hass, change):
    co = setup_house(hass, "smart")
    co.companion.window.window = 900
    for sec, on in [(0, False), (1, True), (210, False), (550, True), (900, False)]:
        reading(hass, BURNER, at(sec), state="Heating Water" if on else "Standby")
        await run_cycle(co, at(sec))
    persist = co.store.async_save
    interrupted = False

    async def during_save(data):
        nonlocal interrupted
        await persist(data)
        if not interrupted and data.get("companion", {}).get("session"):
            interrupted = True
            if change == "system":
                await co.async_set_system_target_temperature(23)
            elif change == "away":
                await co.async_set_zone_mode(ROOM, "away")
            else:
                co._now.return_value = at(908)

    co.store.async_save = during_save
    await run_cycle(co, at(906))
    assert interrupted
    assert not room_writes(hass)
    assert not co.companion.engine.has_session
    assert co.zones[ROOM].last_command is None
    assert "companion" not in await co.store.async_load()


@pytest.mark.parametrize("dispatch", [299, 300, 301])
async def test_second_trial_rechecks_session_deadline_after_save(hass, dispatch):
    co = setup_house(hass)
    co.companion.config["max_minutes"] = 5
    await run_cycle(co, NOW)
    reading(hass, LIVING, at(89), temperature=19.5)
    await run_cycle(co, at(89))
    zone = co.zones[ROOM]
    first_id = zone.last_confirmed_write.request_id
    persist = co.store.async_save
    delayed = False

    async def delayed_save(data):
        nonlocal delayed
        await persist(data)
        session = data.get("companion", {}).get("session", {})
        if not delayed and session.get("targets") == [19.5, 20]:
            delayed = True
            co._now.return_value = at(dispatch)

    co.store.async_save = delayed_save
    await run_cycle(co, at(269))
    assert delayed
    saved = await co.store.async_load()
    session = saved["companion"]["session"]
    if dispatch < 300:
        assert room_writes(hass) == [19.5, 20]
        assert session["targets"] == [19.5, 20]
        assert zone.pending_command.request_id == session["request_id"] != first_id
        reading(hass, LIVING, at(300), temperature=20)
        await run_cycle(co, at(300))
        assert co.companion.status[ROOM]["phase"] == "restoring"
        await run_cycle(co, at(330))
        assert room_writes(hass) == [19.5, 20]
        await run_cycle(co, at(359))
        assert room_writes(hass) == [19.5, 20, 19]
        return

    assert room_writes(hass) == [19.5]
    assert zone.pending_command is None
    assert session["targets"] == [19.5]
    assert session["request_id"] == zone.last_command.request_id == first_id
    assert saved["zones"][ROOM]["last_command"]["request_id"] == first_id
    await run_cycle(co, at(dispatch + 1))
    assert room_writes(hass) == [19.5, 19]
    assert zone.manual_override is None


async def _restore_before_second_echo(hass, *, confirm=True):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    reading(hass, LIVING, at(1), temperature=19.5)
    await run_cycle(co, at(1))
    await run_cycle(co, at(182))
    reading(hass, MASTER, at(183), hvac_action="idle")
    await run_cycle(co, at(183))
    await run_cycle(co, at(274))
    assert room_writes(hass) == [19.5, 20, 19]
    if confirm:
        reading(hass, LIVING, at(276), temperature=19)
        await run_cycle(co, at(276))
    return co


@pytest.mark.parametrize("manual", [False, True])
async def test_second_trial_echo_arriving_after_restore_confirmation(hass, manual):
    co = await _restore_before_second_echo(hass)
    hass.states.async_set(
        LIVING,
        "heat",
        {**hass.states.get(LIVING).attributes, "temperature": 20},
        timestamp=at(277).timestamp(),
        context=Context(user_id="user") if manual else None,
    )
    await run_cycle(co, at(277))
    await run_cycle(co, at(335))
    if manual:
        assert co.zones[ROOM].manual_override.value == 20
        assert room_writes(hass) == [19.5, 20, 19]
    else:
        assert co.zones[ROOM].manual_override is None
        assert room_writes(hass) == [19.5, 20, 19, 19]


@pytest.mark.parametrize("batched", [False, True])
@pytest.mark.parametrize("kind", ["late_echo", "explicit_user", "outside_grace"])
async def test_second_trial_echo_after_restore_preserves_new_manual_target(hass, batched, kind):
    co = await _restore_before_second_echo(hass)
    stop = async_track_state_change_event(hass, [LIVING], co._handle_state_event)
    try:
        reading(hass, LIVING, at(276.5), temperature=22)
        if not batched:
            await hass.async_block_till_done()
            await run_cycle(co, at(276.5))
            assert co.zones[ROOM].manual_override.value == 22
        # Second step at 182 s, confirmation window 90 s, echo grace 300 s.
        reported = 573 if kind == "outside_grace" else 277
        hass.states.async_set(
            LIVING,
            "heat",
            {**hass.states.get(LIVING).attributes, "temperature": 20},
            timestamp=at(reported).timestamp(),
            context=Context(user_id="user") if kind == "explicit_user" else None,
        )
        await hass.async_block_till_done()
        await run_cycle(co, at(reported))
        zone = co.zones[ROOM]
        desired = 22 if kind == "late_echo" else 20
        assert zone.actual_setpoint == 20
        assert zone.manual_override.value == zone.effective_setpoint == desired
        assert room_writes(hass) == [19.5, 20, 19]
        await run_cycle(co, at(max(335, reported + 1)))
        expected = [19.5, 20, 19, 22] if kind == "late_echo" else [19.5, 20, 19]
        assert room_writes(hass) == expected
    finally:
        stop()


@pytest.mark.parametrize("restart", [False, True])
async def test_late_trial_does_not_confirm_or_cancel_newer_manual_write(hass, restart):
    co = await _restore_before_second_echo(hass)
    reading(hass, LIVING, at(277), temperature=22)
    await run_cycle(co, at(277))
    if restart:
        saved = await co.store.async_load()
        co = setup_house(hass, "off")
        pin_clock(co, at(278))
        reading(hass, MASTER, at(278), hvac_action="idle")
        reading(hass, LIVING, at(278), temperature=22)
        co.store.async_load = AsyncMock(return_value=saved)
        await co._async_restore_state()
        await run_cycle(co, at(278))
    reading(hass, LIVING, at(280), temperature=20)
    await run_cycle(co, at(280))
    zone = co.zones[ROOM]
    assert zone.manual_override.value == 22
    assert zone.actual_setpoint == 20
    assert zone.last_confirmed_write.target == 19
    await run_cycle(co, at(335))
    assert room_writes(hass) == [19.5, 20, 19, 22]
    reading(hass, LIVING, at(336), temperature=22)
    await run_cycle(co, at(336))
    # After that one echo a later panel change to 20 is genuine, even on KNX.
    reading(hass, LIVING, at(337), temperature=20)
    await run_cycle(co, at(337))
    assert zone.manual_override.value == 20


@pytest.mark.parametrize("restart", [False, True])
async def test_recovery_and_trial_echoes_after_manual_takeover(hass, restart):
    co = await _restore_before_second_echo(hass, confirm=False)
    reading(hass, LIVING, at(275), temperature=22)
    await run_cycle(co, at(275))
    if restart:
        saved = await co.store.async_load()
        co = setup_house(hass, "off")
        pin_clock(co, at(276))
        reading(hass, MASTER, at(276), hvac_action="idle")
        reading(hass, LIVING, at(276), temperature=22)
        co.store.async_load = AsyncMock(return_value=saved)
        await co._async_restore_state()
        await run_cycle(co, at(276))
    for sec, target in [(277, 19), (278, 20)]:
        reading(hass, LIVING, at(sec), temperature=target)
        await run_cycle(co, at(sec))
        assert co.zones[ROOM].actual_setpoint == target
        assert co.zones[ROOM].manual_override.value == 22
    await run_cycle(co, at(335))
    assert room_writes(hass) == [19.5, 20, 19, 22]


async def test_trial_cannot_cross_a_schedule_transition_during_storage(hass):
    co = setup_house(hass)
    start = at(8 * 3600 - 10)
    for entity in (LIVING, MASTER):
        reading(hass, entity, start)
    persist = co.store.async_save

    async def delayed(data):
        await persist(data)
        if data.get("companion", {}).get("session"):
            co._now.return_value = start + timedelta(seconds=11)

    co.store.async_save = delayed
    await run_cycle(co, start)
    assert room_writes(hass) == []
    assert co.zones[ROOM].last_command is None
    assert not co.companion.engine.has_session


async def test_explicit_same_value_retires_both_references_to_the_trial(hass):
    co = setup_house(hass)
    await run_cycle(co, NOW)
    hass.states.async_set(
        LIVING,
        "heat",
        {**hass.states.get(LIVING).attributes, "temperature": 19.5},
        timestamp=at(1).timestamp(),
        context=Context(user_id="user"),
    )
    await run_cycle(co, at(1))
    assert co.zones[ROOM].manual_override.value == 19.5
    for sec, target in [(5, 21), (8, 19.5)]:
        reading(hass, LIVING, at(sec), temperature=target)
        await run_cycle(co, at(sec))
        assert co.zones[ROOM].manual_override.value == target
    await run_cycle(co, at(61))
    assert room_writes(hass) == [19.5]
