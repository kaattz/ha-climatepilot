"""Panel switches exercised with a real HA state machine and controlled device echoes."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from test_coordinator_smoke import (
    BOILER,
    LIVING,
    MASTER,
    T0,
    calls_to,
    run_cycle,
    set_state,
    verified_controller,
)
from test_coordinator_smoke import hass as hass

from custom_components.climatepilot import const as c
from custom_components.climatepilot.models import ManualOverride

L = "living_room"
M = "master_bedroom"


def mode(hass, entity, value, action=None):
    attrs = dict(hass.states.get(entity).attributes)
    attrs["hvac_action"] = action or ("off" if value == "off" else "idle")
    set_state(hass, entity, value, attrs)


def setup(hass, **kwargs):
    hass.config_entries = MagicMock()
    co = verified_controller(
        hass, **{c.CONF_CONTROL_MODE: "observe", c.CONF_WEATHER_MODE: "suggest", **kwargs}
    )
    for entity in (BOILER, LIVING, MASTER):
        mode(hass, entity, "off")
    co._loaded = True
    return co


def written(hass):
    return [
        (d["entity_id"], d["hvac_mode"])
        for service, d in calls_to(hass, "climate")
        if service == "set_hvac_mode"
    ]


async def switch(co, on, key=None, *, echo=True, revision=None):
    real = co.adapter.async_set_hvac_mode

    async def send(entity, target):
        ok = await real(entity, target)
        if ok and echo:
            mode(co.hass, entity, target)
        return ok

    with (
        patch.object(co.adapter, "async_set_hvac_mode", side_effect=send),
    ):
        return await co.async_set_heating(
            on=on, zone_id=key, revision=revision or co.heating_controls["revision"]
        )


async def test_first_start_all_idle_rooms_reopen_subset_after_reload(hass):
    co = setup(hass)
    assert co.heating_controls["restore_count"] == 2
    await switch(co, True)
    assert set(written(hass)) == {(LIVING, "heat"), (MASTER, "heat")}
    assert co.control_mode == "coordinate"
    assert co.weather.mode == "suggest"
    assert co.heating_controls["on"]
    assert not co.state_machine.heat_requested
    assert {
        d["entity_id"] for service, d in calls_to(hass, "climate") if service == "set_temperature"
    } == {LIVING, MASTER}
    await switch(co, False, M)
    assert written(hass)[-1] == (MASTER, "off")
    assert co.heating_controls["on"]
    await switch(co, False)
    assert co.control_mode == "paused"
    assert not co.heating_controls["on"]
    assert co.heating_controls["restore_count"] == 1
    count = len(written(hass))
    replacement = setup(hass)
    await replacement._async_restore_state()
    await run_cycle(replacement)
    assert len(written(hass)) == count  # restart never opens rooms
    await switch(replacement, True)
    assert written(hass)[count:] == [(LIVING, "heat")]


async def test_individual_start_and_last_room_off_reset_selection_to_all(hass):
    co = setup(hass)
    await switch(co, True, L)
    assert written(hass) == [(LIVING, "heat")]
    await switch(co, False, L)
    assert co.control_mode == "paused"
    await switch(co, True)
    assert set(written(hass)[-2:]) == {(LIVING, "heat"), (MASTER, "heat")}


async def test_replaced_or_missing_room_does_not_expand_to_everyone(hass):
    co = setup(hass)
    await switch(co, True, M)
    await switch(co, False)
    mode(hass, MASTER, "unavailable")
    with pytest.raises(HomeAssistantError, match=r"^设备不可用或不支持采暖开关$"):
        await switch(co, True)
    del co.zones[M]
    with pytest.raises(HomeAssistantError):
        await switch(co, True)
    assert all(entity != LIVING for entity, _ in written(hass))


async def test_unconfirmed_command_times_out_and_stale_click_is_rejected(hass):
    co = setup(hass)
    old = co.heating_controls["revision"]
    result = await switch(co, True, L, echo=False)
    assert result["phase"] == "starting"
    assert not result["on"]
    with pytest.raises(HomeAssistantError):
        await switch(co, True, L, revision=old)
    await run_cycle(co, T0 + timedelta(minutes=4))
    assert co.heating_controls["phase"] == "error"
    assert written(hass) == [(LIVING, "heat")]


@pytest.mark.parametrize(
    "reason", ["grace", "verification", "outside", "empty", "stale", "unknown"]
)
async def test_refused_start_does_not_change_control_or_devices(hass, reason):
    co = setup(hass, **({c.CONF_VERIFY_MIN_FLOW: False} if reason == "verification" else {}))
    rev = co.heating_controls["revision"]
    if reason == "grace":
        co._started_at = T0
    elif reason == "outside":
        mode(hass, BOILER, "heat")
    elif reason == "empty":
        co.zones.clear()
    elif reason == "stale":
        mode(hass, MASTER, "heat")
    with pytest.raises(HomeAssistantError):
        await switch(
            co,
            True,
            "arbitrary" if reason == "unknown" else None,
            revision=rev if reason == "stale" else None,
        )
    assert co.control_mode == "observe"
    assert not calls_to(hass, "climate")


async def owned(hass):
    co = setup(hass)
    await switch(co, True)
    mode(hass, LIVING, "heat", "heating")
    for seconds in (0, 60, 241):
        await run_cycle(co, T0 + timedelta(seconds=seconds))
    assert co.state_machine.heat_requested
    mode(hass, BOILER, "heat", "heating")
    hass._climatepilot_calls.clear()
    co._now = lambda: T0 + timedelta(seconds=250)
    return co


async def test_off_waits_for_boiler_echo_then_overrun_and_survives_restart(hass):
    co = await owned(hass)
    start = co._now()
    await switch(co, False, echo=False)
    assert written(hass) == [(BOILER, "off")]
    await run_cycle(co, start + timedelta(seconds=20))
    assert written(hass) == [(BOILER, "off")]
    mode(hass, BOILER, "off")
    await run_cycle(co, start + timedelta(seconds=30))
    assert co.heating_controls["phase"] == "overrun"
    await co._async_save_state()
    clone = verified_controller(hass, control_mode="paused")
    mode(hass, BOILER, "off")
    await clone._async_restore_state()
    await run_cycle(clone, start + timedelta(seconds=205))
    assert written(hass) == [(BOILER, "off")]
    await run_cycle(clone, start + timedelta(seconds=211))
    assert set(written(hass)[1:]) == {(LIVING, "off"), (MASTER, "off")}


async def test_other_room_request_keeps_boiler_running(hass):
    co = await owned(hass)
    mode(hass, MASTER, "heat", "heating")
    await switch(co, False, L)
    assert written(hass) == [(LIVING, "off")]
    assert co.control_mode == "coordinate" and co.state_machine.heat_requested


async def test_failed_revoke_does_not_close_rooms(hass):
    co = await owned(hass)
    with patch.object(co.adapter, "async_set_hvac_mode", AsyncMock(return_value=False)) as call:
        await switch(co, False)
        call.assert_awaited_once_with(BOILER, "off")
    assert co.state_machine.heat_requested
    assert co.heating_controls["phase"] == "stopping"
    assert not written(hass)


async def test_partial_stop_retry_keeps_original_selection(hass):
    co = setup(hass)
    await switch(co, True)
    real = co.adapter.async_set_hvac_mode

    async def partial(entity, target):
        if entity == MASTER:
            return False
        return await real(entity, target)

    with patch.object(co.adapter, "async_set_hvac_mode", side_effect=partial):
        result = await switch(co, False)
    assert result["phase"] == "error" and "主卧" in result["message"]
    assert result["retry_stop"] and not result["on"]
    count = len(written(hass))
    await switch(co, False)
    await switch(co, False)
    assert written(hass)[count:] == [(MASTER, "off")]
    await switch(co, True)
    assert set(written(hass)[-2:]) == {(LIVING, "heat"), (MASTER, "heat")}


@pytest.mark.parametrize("changed", [None, "boiler", "thermostat", "action"])
async def test_partial_stop_recovery_requires_original_sources(hass, changed):
    co = setup(hass)
    await switch(co, True)
    await switch(co, False, echo=False)
    mode(hass, LIVING, "off")
    await run_cycle(co, T0 + timedelta(minutes=3))
    failed = co.heating_controls
    assert failed["retry_stop"] and "主卧" in failed["message"]
    count = len(written(hass))
    restored = setup(hass, control_mode="paused")
    mode(hass, MASTER, "heat")
    if changed == "boiler":
        restored.boiler_entity = "climate.other_boiler"
    if changed == "thermostat":
        restored.zones[M].entity_id = "climate.other_master"
    if changed == "action":
        restored.zones[M].hvac_action_entity = "binary_sensor.other_master"
    await restored._async_restore_state()
    await run_cycle(restored)
    controls = restored.heating_controls
    assert len(written(hass)) == count
    if changed:
        assert not controls["retry_stop"] and "主卧" not in controls["message"]
        return
    assert controls["phase"] == "error" and controls["retry_stop"]
    assert controls["message"] == failed["message"]
    assert controls["restore_count"] == 2
    done = await switch(restored, False)
    assert written(hass)[count:] == [(MASTER, "off")]
    assert done["phase"] == "idle" and not done["retry_stop"] and not done["message"]
    assert done["revision"] != controls["revision"] and done["restore_count"] == 2
    await switch(restored, True)
    assert set(written(hass)[-2:]) == {(LIVING, "heat"), (MASTER, "heat")}


async def test_partial_start_retries_only_missing_room(hass):
    co = setup(hass)
    real = co.adapter.async_set_hvac_mode

    async def partial(entity, target):
        return False if entity == MASTER else await real(entity, target)

    with patch.object(co.adapter, "async_set_hvac_mode", side_effect=partial):
        result = await switch(co, True)
    assert result["phase"] == "error" and co.control_mode == "observe"
    assert written(hass) == [(LIVING, "heat")]
    await switch(co, True)
    assert written(hass) == [(LIVING, "heat"), (MASTER, "heat")]


async def test_stop_save_failure_still_revokes_owned_heat(hass):
    co = await owned(hass)
    with patch.object(co.store, "async_save", AsyncMock()):
        result = await switch(co, False)
    assert "保存失败" in result["message"]
    assert written(hass) == [(BOILER, "off")]
    assert co.control_mode == "paused"


async def test_external_heat_never_closed_and_offline_preserves_selection(hass):
    co = setup(hass)
    await switch(co, True, L)
    mode(hass, MASTER, "unknown")
    with pytest.raises(HomeAssistantError):
        await switch(co, False)
    assert co.heating_controls["restore_count"] == 1
    mode(hass, MASTER, "off")
    mode(hass, BOILER, "heat")
    result = await switch(co, False)
    assert "外部" in result["message"]
    assert written(hass) == [(LIVING, "heat")]


async def test_corrupt_memory_needs_explicit_room_and_rebinding_is_not_replayed(hass):
    co = setup(hass)
    with patch.object(co.store, "async_load", return_value={"heating_switches": {"members": []}}):
        await co._async_restore_state()
    assert co.heating_controls["phase"] == "error"
    with pytest.raises(HomeAssistantError):
        await switch(co, True)
    await switch(co, True, L)
    await switch(co, False)
    co.zones[L].entity_id = "climate.new_lounge"
    with pytest.raises(HomeAssistantError):
        await switch(co, True)
    assert written(hass) == [(LIVING, "heat"), (LIVING, "off")]


async def test_delayed_echo_respects_manual_override_and_mode_lock(hass):
    co = setup(hass)
    co.zones[L].manual_override = ManualOverride(
        23.0, T0, "fixed_duration", T0 + timedelta(hours=2)
    )
    await switch(co, True, L, echo=False)
    with pytest.raises(HomeAssistantError):
        await co.async_set_control_mode("coordinate")
    assert co.control_mode == "observe"
    mode(hass, LIVING, "heat")
    await run_cycle(co, T0 + timedelta(seconds=5))
    assert co.heating_controls["on"]
    assert [d["temperature"] for s, d in calls_to(hass, "climate") if s == "set_temperature"] == [
        23.0
    ]


async def test_only_active_path_waits_even_if_another_room_is_idle(hass):
    co = await owned(hass)
    start = co._now()
    result = await switch(co, False, L)
    assert result["phase"] == "stopping"
    assert written(hass) == [(BOILER, "off")]
    await run_cycle(co, start + timedelta(seconds=1))
    assert co.heating_controls["phase"] == "overrun"
    await run_cycle(co, start + timedelta(seconds=182))
    assert written(hass) == [(BOILER, "off"), (LIVING, "off")]
    assert co.control_mode == "coordinate" and not co.state_machine.heat_requested


async def test_pause_cancels_takeover_even_if_echo_arrives_later(hass):
    co = setup(hass)
    await switch(co, True, L, echo=False)
    with patch.object(co, "async_request_refresh", AsyncMock()):
        await co.async_set_control_mode("paused")
    mode(hass, LIVING, "heat", "heating")
    await run_cycle(co, T0 + timedelta(seconds=10))
    assert co.control_mode == "paused" and not co.heating_controls["on"]
    assert written(hass) == [(LIVING, "heat")]


async def test_stop_echo_clears_persisted_intent_before_reload(hass):
    co = setup(hass)
    await switch(co, True, M)
    await switch(co, False, echo=False)
    assert "stop" in (await co.store.async_load())["heating_switches"]
    mode(hass, MASTER, "off")
    await run_cycle(co, T0 + timedelta(seconds=5))
    saved = (await co.store.async_load())["heating_switches"]
    assert "stop" not in saved and saved["members"] == {M: MASTER}


async def test_late_boiler_echo_after_timeout_still_gets_full_overrun(hass):
    co = await owned(hass)
    start = co._now()
    await switch(co, False, echo=False)
    await run_cycle(co, start + timedelta(seconds=125))
    assert co.heating_controls["phase"] == "error"
    mode(hass, BOILER, "off")
    co._now = lambda: start + timedelta(seconds=200)
    result = await switch(co, False)
    assert result["phase"] == "overrun"
    await run_cycle(co, start + timedelta(seconds=379))
    assert written(hass) == [(BOILER, "off")]
    await run_cycle(co, start + timedelta(seconds=381))
    assert set(written(hass)[1:]) == {(LIVING, "off"), (MASTER, "off")}
