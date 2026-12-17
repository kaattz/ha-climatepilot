"""Regression coverage for request, room comfort and burner evidence."""

from datetime import timedelta

import pytest
from test_coordinator_smoke import (
    BOILER,
    BURNER,
    GUEST,
    LIVING,
    MASTER,
    T0,
    build,
    calls_to,
    full_options,
    run_cycle,
    set_state,
)
from test_coordinator_smoke import hass as hass

from custom_components.climatepilot import const as c
from custom_components.climatepilot.zone_coordinator import zone_request


def active_system(hass):
    options = full_options()
    options[c.CONF_ZONES].append({"zone_id": "guest", "entity_id": GUEST})
    options.update(
        {
            c.CONF_VERIFY_HEATING_ONLY: True,
            c.CONF_VERIFY_SUPPLY_TEMP: True,
            c.CONF_VERIFY_MIN_FLOW: True,
            c.CONF_CONTROL_MODE: c.CONTROL_MODE_COORDINATE,
        }
    )
    coordinator, _ = build(hass, **options)
    coordinator._started_at = T0 - timedelta(hours=1)
    return coordinator


async def test_custom_signal_must_be_known_and_cannot_mask_device_failure(hass):
    coordinator = active_system(hass)
    room = coordinator.zones["living_room"]
    set_state(hass, LIVING, "heat", {"current_temperature": 18, "temperature": 20})
    await run_cycle(coordinator)
    assert room.feedback_quality == c.FEEDBACK_UNCERTAIN
    assert zone_request(room) is None and coordinator.unknown_zone_count == 1
    room.hvac_action_entity = "binary_sensor.room_valve"
    for token, expected in [
        ("on", True),
        ("idle", False),
        ("unexpected", None),
        ("unavailable", None),
    ]:
        set_state(hass, room.hvac_action_entity, token)
        await run_cycle(coordinator)
        assert zone_request(room) is expected
        assert coordinator.unknown_zone_count == int(expected is None)
    set_state(hass, LIVING, "unavailable")
    set_state(hass, room.hvac_action_entity, "on")
    await run_cycle(coordinator)
    assert room.feedback_quality == c.FEEDBACK_UNAVAILABLE
    assert zone_request(room) is None


@pytest.mark.parametrize("owned", [False, True])
@pytest.mark.parametrize("others_active", [False, True])
async def test_partial_loss_only_revokes_owned_heat(hass, owned, others_active):
    coordinator = active_system(hass)
    if owned:
        attrs = hass.states.get(BOILER).attributes
        set_state(hass, BOILER, "off", attrs)
        for seconds in range(0, 421, 30):
            await run_cycle(coordinator, T0 + timedelta(seconds=seconds))
            if coordinator.state_machine.heat_requested:
                break
        set_state(hass, BOILER, "heat", attrs)
    assert coordinator.state_machine.heat_requested == owned
    hass._climatepilot_calls.clear()
    set_state(hass, GUEST, "unavailable")
    if not others_active:
        for room in [LIVING, MASTER]:
            set_state(hass, room, "off")
    for minutes in (10, 20):
        await run_cycle(coordinator, T0 + timedelta(minutes=minutes))
        assert coordinator.degraded and not coordinator.state_machine.heat_requested
        assert coordinator.unknown_zone_count == 1
        assert coordinator.active_zone_count == (2 if others_active else 0)
    commands = [
        data["hvac_mode"]
        for service, data in calls_to(hass, "climate")
        if service == "set_hvac_mode" and data["entity_id"] == BOILER
    ]
    assert commands == (["off"] if owned else [])


async def test_room_off_excludes_stale_request_and_target_from_writes_and_comfort(hass):
    coordinator = active_system(hass)
    zone = coordinator.zones["living_room"]
    zone.hvac_action_entity = "binary_sensor.room_valve"
    set_state(hass, zone.hvac_action_entity, "on")
    set_state(
        hass,
        LIVING,
        "off",
        {
            "hvac_action": "heating",
            "temperature": 25,
            "current_temperature": 18,
        },
    )
    for minutes in (0, 65):
        await run_cycle(coordinator, T0 + timedelta(minutes=minutes))
    assert zone_request(zone) is False
    assert coordinator.unknown_zone_count == 0
    assert "已关闭" in coordinator.zone_summary(zone.zone_id)
    assert not any(data["entity_id"] == LIVING for _, data in calls_to(hass, "climate"))
    verdict = coordinator.comfort_for(zone.zone_id)
    assert verdict.verdict == c.COMFORT_UNKNOWN and verdict.advice == c.ADVICE_NONE
    assert verdict.compliance_ratio is None and verdict.demand_duty_ratio is None
    assert verdict.below_target_no_demand_seconds == 0


async def test_unconfirmed_and_dhw_flames_cannot_qualify_heating(hass):
    coordinator = active_system(hass)
    for minute, (state, verified) in enumerate(
        [
            ("Burning", True),
            ("unavailable", False),
            ("Standby", False),
            ("dhw", False),
        ]
    ):
        set_state(hass, BURNER, state)
        await run_cycle(coordinator, T0 + timedelta(minutes=minute))
        assert coordinator._is_heating_burn(coordinator.diagnostics_snapshot["burner"]) is verified


async def test_expired_flame_recovery_does_not_republish_last_duration(hass):
    coordinator = active_system(hass)
    for minute, state in [
        (0, "Standby"),
        (1, "Burning"),
        (6, "Standby"),
        (7, "Burning"),
        (8, "unavailable"),
        (28, "Standby"),
    ]:
        set_state(hass, BURNER, state)
        coordinator._update_burner_diagnostics(T0 + timedelta(minutes=minute))
    burns = [e for e in coordinator.timeline if e["category"] == "burner"]
    assert [event["duration"] for event in burns] == [None, 300, None]
