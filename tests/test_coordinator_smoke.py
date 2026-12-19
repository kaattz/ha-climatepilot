"""Real-coordinator smoke tests.

Every other test in this suite exercises an engine, a platform or an adapter in
isolation. These build an actual :class:`ClimatePilotCoordinator` on a **real**
Home Assistant instance and run complete evaluation cycles through it.

That distinction matters: three defects reached this repository that no unit
test caught, because each lived in the *wiring* rather than in any single module

* ``HeatSourceConfig.from_dict`` did not exist, so the coordinator's constructor
  raised ``AttributeError`` the moment a config entry was set up;
* ``_apply_capabilities`` bypassed the P0 range intersection, silently widening
  a user's configured room limits back to the device range;
* the coordinator did not pass ``config_entry`` to ``DataUpdateCoordinator``,
  a pattern Home Assistant reports and removes in 2026.8.

All three are only visible when the real object is constructed and driven.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    EVENT_HOMEASSISTANT_CLOSE,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
    RESTART_EXIT_CODE,
)
from homeassistant.core import CoreState, HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import frame

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.climatepilot.const import (
    CONF_AUX_LOAD,
    CONF_BOILER_ENTITY,
    CONF_BURNER_STATE_ENTITY,
    CONF_CONTROL_MODE,
    CONF_HEAT_SOURCE,
    CONF_HEATING_REMINDER_WEATHER_ENTITY,
    CONF_OUTDOOR_STALE_MINUTES,
    CONF_OUTDOOR_TEMP_ENTITY,
    CONF_SYSTEM_NAME,
    CONF_VERIFY_HEATING_ONLY,
    CONF_VERIFY_MIN_FLOW,
    CONF_VERIFY_SUPPLY_TEMP,
    CONF_WEATHER_CURVE,
    CONF_WEATHER_MODE,
    CONF_ZONES,
    CONTROL_MODE_COORDINATE,
    CONTROL_MODE_OBSERVE,
    FEEDBACK_UNAVAILABLE,
    WEATHER_MODE_APPLY,
)
from custom_components.climatepilot.coordinator import (
    ClimatePilotCoordinator,
)

LIVING = "climate.livingroom_floorheating"
MASTER = "climate.master_bedroom_floorheating"
GUEST = "climate.guest_bedroom_floorheating"
BOILER = "climate.rinnai_heating_control"
BURNER = "sensor.heating_burning_state"
OUTDOOR = "sensor.heweather_outside_temperature"

T0 = datetime(2026, 10, 7, 19, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Real Home Assistant instance
# ---------------------------------------------------------------------------


@pytest.fixture()
async def hass(tmp_path):
    """A real, minimal HomeAssistant with the frame helper installed.

    A genuine ``HomeAssistant`` is used rather than a mock so the coordinator's
    real wiring is exercised - the defects this module exists to catch (missing
    ``from_dict``, an unsettable property, a ContextVar-only config entry) only
    appear against the real objects.

    ``climate.set_temperature`` / ``set_hvac_mode`` are registered with a spy
    handler so writes are observable without loading the climate integration.
    """
    instance = HomeAssistant(str(tmp_path))
    frame.async_setup(instance)

    recorded: list[tuple[str, str, dict]] = []

    async def _spy(call):
        recorded.append((call.domain, call.service, dict(call.data)))

    instance.services.async_register("climate", "set_temperature", _spy)
    instance.services.async_register("climate", "set_hvac_mode", _spy)
    instance._climatepilot_calls = recorded
    try:
        yield instance
    finally:
        if instance.state is not CoreState.stopped:
            await instance.async_stop()


def set_state(hass, entity_id, state, attributes=None):
    hass.states.async_set(entity_id, state, attributes or {})


def install_entities(hass):
    """Install the production entity set."""
    hass.states.async_set(
        LIVING,
        "heat",
        {
            "hvac_modes": ["heat", "off"],
            "min_temp": 16.0,
            "max_temp": 26.0,
            "target_temp_step": 0.5,
            "current_temperature": 21.0,
            "temperature": 19.0,
            "hvac_action": "heating",
            "supported_features": 385,
        },
    )
    hass.states.async_set(
        MASTER,
        "heat",
        {
            "hvac_modes": ["heat", "off"],
            "min_temp": 16.0,
            "max_temp": 26.0,
            "target_temp_step": 0.5,
            "current_temperature": 20.5,
            "temperature": 19.0,
            "hvac_action": "heating",
            "supported_features": 385,
        },
    )
    hass.states.async_set(
        GUEST,
        "off",
        {
            "hvac_modes": ["heat", "off"],
            "min_temp": 16.0,
            "max_temp": 26.0,
            "target_temp_step": 0.5,
            "current_temperature": 19.0,
            "temperature": None,
            "hvac_action": "off",
            "supported_features": 385,
        },
    )
    hass.states.async_set(
        BOILER,
        "heat",
        {
            "hvac_modes": ["heat", "auto", "dry", "off"],
            "min_temp": 40,
            "max_temp": 82,
            "target_temp_step": 1,
            "current_temperature": None,
            "temperature": 40,
            "hvac_action": "heating",
            "supported_features": 1,
        },
    )
    hass.states.async_set(BURNER, "Standby", {})
    hass.states.async_set(
        OUTDOOR,
        "8.0",
        {"unit_of_measurement": "°C", "device_class": "temperature"},
    )


def make_entry(options: dict) -> MagicMock:
    entry = MagicMock()
    entry.entry_id = "smoke-entry"
    entry.version = 1
    entry.minor_version = 1
    entry.title = "ClimatePilot"
    entry.data = {CONF_SYSTEM_NAME: "我的家"}
    entry.options = options
    return entry


def full_options(**overrides) -> dict:
    options = {
        CONF_SYSTEM_NAME: "我的家",
        CONF_BOILER_ENTITY: BOILER,
        CONF_BURNER_STATE_ENTITY: BURNER,
        CONF_OUTDOOR_TEMP_ENTITY: OUTDOOR,
        CONF_OUTDOOR_STALE_MINUTES: 90,
        CONF_CONTROL_MODE: CONTROL_MODE_OBSERVE,
        CONF_WEATHER_MODE: WEATHER_MODE_APPLY,
        CONF_WEATHER_CURVE: {
            "outdoor_design": 0.0,
            "supply_design": 45.0,
            "outdoor_stop": 15.0,
            "supply_eco": 40.0,
            "supply_min": 35.0,
            "supply_max": 55.0,
        },
        CONF_HEAT_SOURCE: {"min_on_time": 300, "pump_overrun": 180},
        CONF_AUX_LOAD: {"enabled": True, "delta": 0.5, "max_temperature": 24.0},
        CONF_VERIFY_HEATING_ONLY: False,
        CONF_VERIFY_SUPPLY_TEMP: False,
        CONF_VERIFY_MIN_FLOW: False,
        CONF_ZONES: [
            {
                "zone_id": "living_room",
                "entity_id": LIVING,
                "name": "客厅地暖",
                "min_temp": 16.0,
                "max_temp": 26.0,
                "target_step": 0.5,
                "tolerance": 0.2,
                "schedule": {"slots": [{"at": "06:00:00", "setpoint": 22.0, "days": []}]},
            },
            {
                "zone_id": "master_bedroom",
                "entity_id": MASTER,
                "name": "主卧地暖",
                "min_temp": 16.0,
                "max_temp": 26.0,
                "schedule": {"slots": [{"at": "06:00:00", "setpoint": 22.0, "days": []}]},
            },
        ],
    }
    options.update(overrides)
    return options


def build(hass, **overrides):
    """Construct a real coordinator over a real HomeAssistant."""
    install_entities(hass)
    entry = make_entry(full_options(**overrides))
    coordinator = ClimatePilotCoordinator(hass, entry)
    # Keep tests off the real event loop plumbing.
    coordinator.async_shutdown_listeners = MagicMock()
    return coordinator, entry


async def run_cycle(coordinator, when=T0):
    """Run one full evaluation cycle with the clock pinned to ``when``."""
    with (
        patch.object(coordinator, "_async_restore_state", AsyncMock()),
        patch.object(coordinator, "_async_schedule_save", MagicMock()),
        patch.object(coordinator, "_now", return_value=when),
    ):
        await coordinator._async_update_data()


def pin_clock(coordinator, when=T0):
    """Pin the coordinator's clock so grace/override maths is deterministic."""
    coordinator._now = lambda: when


def calls_to(hass, domain):
    """Service calls recorded by the spy handler, as (service, data) pairs."""
    return [
        (service, data)
        for called_domain, service, data in getattr(hass, "_climatepilot_calls", [])
        if called_domain == domain
    ]


# ---------------------------------------------------------------------------
# Construction - the wiring bugs unit tests missed
# ---------------------------------------------------------------------------


async def test_coordinator_constructs_with_a_full_configuration(hass):
    """Regression: HeatSourceConfig.from_dict was missing, breaking setup."""
    coordinator, _ = build(hass)
    assert coordinator.system_id == "smoke-entry"
    assert coordinator.name == "我的家"
    assert set(coordinator.zones) == {"living_room", "master_bedroom"}
    assert coordinator.state_machine.capabilities is not None
    # The config entry must be attached, not inferred from a ContextVar.
    assert coordinator.config_entry is not None


async def test_coordinator_constructs_with_an_empty_configuration(hass):
    """A minimal entry (no zones, no heat source) must not crash either."""
    entry = make_entry({CONF_SYSTEM_NAME: "空系统"})
    coordinator = ClimatePilotCoordinator(hass, entry)
    assert coordinator.zones == {}
    assert coordinator.state_machine.capabilities is None
    assert coordinator.active_zone_count == 0


async def test_coordinator_constructs_when_entities_are_missing(hass):
    """A configured entity that no longer exists must degrade, not raise."""
    entry = make_entry(full_options())
    coordinator = ClimatePilotCoordinator(hass, entry)
    assert coordinator.boiler_entity == BOILER
    assert coordinator.zones["living_room"].feedback_quality == FEEDBACK_UNAVAILABLE


async def test_coordinator_accepts_a_real_config_entry_object(hass):
    """The coordinator must work with a genuine ConfigEntry, not just a mock.

    This is what proves ``config_entry=entry`` is accepted by the installed
    Home Assistant: a MagicMock would swallow any signature mismatch.
    """
    from homeassistant.config_entries import ConfigEntry

    entry = ConfigEntry(
        version=1,
        minor_version=1,
        domain="climatepilot",
        title="ClimatePilot",
        data={CONF_SYSTEM_NAME: "我的家"},
        options=full_options(),
        source="user",
        unique_id=None,
        discovery_keys={},
        subentries_data={},
    )
    install_entities(hass)
    coordinator = ClimatePilotCoordinator(hass, entry)
    assert coordinator.config_entry is entry
    assert coordinator.system_id == entry.entry_id
    assert coordinator.name == "我的家"


# ---------------------------------------------------------------------------
# Real cycles
# ---------------------------------------------------------------------------


async def test_observe_mode_never_writes(hass):
    coordinator, _ = build(hass)
    coordinator.control_mode = CONTROL_MODE_OBSERVE

    await run_cycle(coordinator)

    assert calls_to(hass, "climate") == []
    # Decisions are still computed and explainable while observing.
    assert coordinator.zone_decisions
    assert coordinator.compensation is not None


async def test_zone_writes_require_coordinate_mode_and_grace(hass):
    coordinator, _ = build(hass, **{CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE})
    # Startup grace has not elapsed yet.
    coordinator._started_at = T0
    pin_clock(coordinator, T0 + timedelta(seconds=1))
    assert coordinator.writes_enabled is False

    await run_cycle(coordinator, T0 + timedelta(seconds=1))

    assert calls_to(hass, "climate") == []


async def test_coordinate_mode_writes_a_clamped_setpoint(hass):
    """Past the grace period, a coordinate-mode cycle reaches the entity."""
    coordinator, _ = build(hass, **{CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE})
    coordinator._started_at = T0 - timedelta(hours=1)
    pin_clock(coordinator)

    await run_cycle(coordinator)

    writes = calls_to(hass, "climate")
    assert writes, "a coordinate-mode cycle must write the room setpoints"
    for service, data in writes:
        assert service == "set_temperature"
        assert 16.0 <= data["temperature"] <= 26.0, "written targets stay inside P0"


async def test_heat_source_untouched_while_semantics_unverified(hass):
    """The headline safety gate: unverified semantics means no boiler writes."""
    coordinator, _ = build(hass, **{CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE})
    coordinator._started_at = T0 - timedelta(hours=1)
    pin_clock(coordinator)

    caps = coordinator.state_machine.capabilities
    assert caps.semantics_verified is False
    assert coordinator.heat_source_enabled is False

    await run_cycle(coordinator)

    for service, data in calls_to(hass, "climate"):
        assert service != "set_hvac_mode", "the heat source must not be started or stopped"
        assert data.get("entity_id") != BOILER, (
            "no write may reach the boiler while its semantics are unverified"
        )


async def test_heat_source_is_driven_once_semantics_are_verified(hass):
    """With all three attestations the boiler is finally commanded."""
    coordinator, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
        },
    )
    coordinator._started_at = T0 - timedelta(hours=1)
    pin_clock(coordinator)
    assert coordinator.state_machine.capabilities.semantics_verified is True
    assert coordinator.heat_source_enabled is True

    for offset in range(0, 600, 30):
        await run_cycle(coordinator, T0 + timedelta(seconds=offset))

    boiler_writes = [
        (service, data)
        for service, data in calls_to(hass, "climate")
        if data.get("entity_id") == BOILER
    ]
    assert boiler_writes, "a verified system must drive its heat source"
    assert coordinator.heat_decision is not None


async def test_cycle_survives_entity_outage(hass):
    """A full cycle with every entity unavailable must not raise."""
    coordinator, _ = build(hass)
    for entity in (LIVING, MASTER, BOILER, OUTDOOR):
        set_state(hass, entity, "unavailable", {})

    await run_cycle(coordinator)

    assert coordinator.unknown_zone_count == 2
    assert coordinator.active_zone_count == 0
    assert coordinator.degraded is True


# ---------------------------------------------------------------------------
# Range semantics through the real object
# ---------------------------------------------------------------------------


async def test_user_narrowed_range_survives_real_cycles(hass):
    """Regression: the sync must not widen a user's configured room limits."""
    coordinator, _ = build(hass)
    zone = coordinator.zones["living_room"]
    zone.config_min_temp = 18.0
    zone.config_max_temp = 24.0
    zone.refresh_limits()
    assert (zone.min_temp, zone.max_temp) == (18.0, 24.0)

    for offset in range(3):
        await run_cycle(coordinator, T0 + timedelta(seconds=offset * 60))

    assert (zone.min_temp, zone.max_temp) == (18.0, 24.0)


async def test_zone_state_reflects_real_device_values(hass):
    coordinator, _ = build(hass)
    await run_cycle(coordinator)

    zone = coordinator.zones["living_room"]
    assert zone.actual_setpoint == 19.0
    assert zone.current_temperature == 21.0
    assert zone.hvac_action == "heating"
    assert zone.target_step == 0.5
    assert zone.feedback_quality == "valid"


async def test_weather_compensation_runs_in_a_real_cycle(hass):
    coordinator, _ = build(hass)
    await run_cycle(coordinator)

    compensation = coordinator.compensation
    assert compensation is not None
    assert compensation.outdoor == 8.0
    # 0 degrees -> 45, 15 degrees -> 40, so 8 sits between them.
    assert compensation.suggested is not None
    assert 40.0 <= compensation.suggested <= 45.0


async def test_stale_outdoor_reading_never_becomes_zero(hass):
    """Design doc 7: an unusable reading keeps the last confirmed value."""
    coordinator, _ = build(hass)
    await run_cycle(coordinator)
    first = coordinator.compensation.suggested
    assert first is not None

    set_state(hass, OUTDOOR, "unavailable", {})
    await run_cycle(coordinator, T0 + timedelta(minutes=1))

    # It must not suddenly believe it is 0 degrees outside.
    assert coordinator.compensation.suggested == first


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


async def test_resume_auto_clears_overrides(hass):
    coordinator, _ = build(hass)
    zone = coordinator.zones["living_room"]
    coordinator.arbiter.note_external_change(zone, 21.5, T0, policy="indefinite")
    assert zone.manual_override is not None

    with patch.object(coordinator, "_async_save_state", AsyncMock()):
        await coordinator.async_resume_auto("living_room")
    assert zone.manual_override is None


async def test_set_zone_mode_to_auto_clears_the_override(hass):
    coordinator, _ = build(hass)
    zone = coordinator.zones["master_bedroom"]
    coordinator.arbiter.note_external_change(zone, 20.0, T0, policy="indefinite")
    await coordinator.async_set_zone_mode("master_bedroom", "eco")
    assert zone.manual_override is None
    assert zone.mode == "eco"


async def test_supply_request_refused_while_unverified(hass):
    """A manual supply request must respect the same gate as the FSM."""
    coordinator, _ = build(hass)
    await coordinator.async_set_supply_temperature(50.0)
    assert calls_to(hass, "climate") == []


async def test_aux_load_slot_is_released_when_disabled(hass):
    coordinator, _ = build(hass)
    zone = coordinator.zones["living_room"]
    zone.aux_load_enabled = True
    coordinator.aux_state.zone_switch_at["living_room"] = T0
    coordinator.aux_state.active = True

    await coordinator.async_set_zone_aux_load("living_room", False)
    assert zone.aux_load_enabled is False
    assert "living_room" not in coordinator.aux_state.zone_switch_at
    assert coordinator.aux_state.active is False


async def test_reconfigure_preserves_a_manual_override(hass):
    """Changing options must not silently discard the user's takeover."""
    coordinator, entry = build(hass)
    zone = coordinator.zones["living_room"]
    coordinator.arbiter.note_external_change(zone, 21.5, T0, policy="indefinite")

    new_options = full_options()
    new_options[CONF_SYSTEM_NAME] = "改名后的系统"
    entry.options = new_options
    await coordinator.async_reconfigure()

    assert coordinator.name == "改名后的系统"
    assert coordinator.zones["living_room"].manual_override is not None
    assert coordinator.zones["living_room"].manual_override.value == 21.5


async def test_state_payload_is_serialisable_and_complete(hass):
    coordinator, _ = build(hass)
    coordinator.arbiter.note_external_change(
        coordinator.zones["living_room"], 21.5, T0, policy="fixed_duration"
    )
    payload = coordinator._state_payload()

    assert set(payload) >= {
        "zones",
        "aux_load",
        "zone_coordinator",
        "heat_source",
        "weather",
        "burner",
        "control_mode",
    }
    import json

    json.dumps(payload)  # must be JSON-serialisable for Store
    assert payload["zones"]["living_room"]["manual_override"]["value"] == 21.5


# ---------------------------------------------------------------------------
# V0.5.2 regressions: off-season revoke, read-only supply guard, suggest mode,
# custom action watch, and active FSM wakeup scheduling
# ---------------------------------------------------------------------------


async def test_pause_and_season_off_actually_revokes_boiler_heat_request(hass):
    """P0 regression: pausing / turning heating season off must send ``off``.

    Previously the FSM emitted ``DECISION_REVOKE_HEAT`` and cleared its own
    ``_heat_requested`` flag, while the coordinator skipped the write because
    ``heat_source_enabled`` was False in ``paused`` mode.
    """
    from custom_components.climatepilot.const import CONTROL_MODE_PAUSED

    coordinator, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
        },
    )
    coordinator._started_at = T0 - timedelta(hours=1)
    # Start boiler from ``off`` so our FSM owns the heat request.
    set_state(
        hass,
        BOILER,
        "off",
        {
            "hvac_modes": ["heat", "auto", "dry", "off"],
            "min_temp": 40,
            "max_temp": 82,
            "target_temp_step": 1,
            "current_temperature": None,
            "temperature": 40,
            "hvac_action": "off",
        },
    )

    moment = T0
    for offset in range(0, 420, 30):
        moment = T0 + timedelta(seconds=offset)
        await run_cycle(coordinator, moment)
        if coordinator.state_machine.heat_requested:
            break

    assert coordinator.state_machine.heat_requested is True
    # Boiler is now running in heat mode.
    set_state(
        hass,
        BOILER,
        "heat",
        {
            "hvac_modes": ["heat", "auto", "dry", "off"],
            "min_temp": 40,
            "max_temp": 82,
            "target_temp_step": 1,
            "current_temperature": None,
            "temperature": 42,
            "hvac_action": "heating",
        },
    )
    hass._climatepilot_calls.clear()

    # Turn heating season off -> paused mode.
    coordinator.control_mode = CONTROL_MODE_PAUSED
    await run_cycle(coordinator, moment + timedelta(seconds=10))

    mode_writes = [
        data
        for service, data in calls_to(hass, "climate")
        if service == "set_hvac_mode" and data.get("entity_id") == BOILER
    ]
    assert mode_writes == [{"entity_id": BOILER, "hvac_mode": "off"}]
    assert coordinator.state_machine.heat_requested is False


async def test_failed_revoke_preserves_request_and_retries(hass):
    """If delivering ``off`` fails transiently, keep the obligation and retry."""
    from custom_components.climatepilot.const import CONTROL_MODE_PAUSED

    coordinator, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
        },
    )
    coordinator._started_at = T0 - timedelta(hours=1)
    # Drive FSM into holding our own request.
    attrs = hass.states.get(BOILER).attributes
    set_state(hass, BOILER, "off", attrs)
    moment = T0
    for offset in range(0, 420, 30):
        moment = T0 + timedelta(seconds=offset)
        await run_cycle(coordinator, moment)
        if coordinator.state_machine.heat_requested:
            break
    assert coordinator.state_machine.heat_requested is True

    set_state(hass, BOILER, "heat", attrs)
    # Pause while the adapter write fails.
    coordinator.control_mode = CONTROL_MODE_PAUSED
    with patch.object(coordinator.adapter, "async_set_hvac_mode", AsyncMock(return_value=False)):
        await run_cycle(coordinator, moment + timedelta(seconds=10))

    assert coordinator.state_machine.heat_requested is True
    assert coordinator._revoke_retry_at is not None
    assert "撤销采暖请求失败" in coordinator.heat_summary
    assert not any(event.get("mode") == "off" for event in coordinator.timeline)

    # Next cycle succeeds -> boiler turned off and retry state cleared.
    hass._climatepilot_calls.clear()
    await run_cycle(coordinator, moment + timedelta(seconds=45))
    mode_writes = [
        data
        for service, data in calls_to(hass, "climate")
        if service == "set_hvac_mode" and data.get("entity_id") == BOILER
    ]
    assert mode_writes == [{"entity_id": BOILER, "hvac_mode": "off"}]
    assert coordinator.state_machine.heat_requested is False
    assert coordinator._revoke_retry_at is None


async def test_manual_supply_temperature_refused_in_observe_paused_and_grace(hass):
    """P0 regression: manual supply writes must obey observe/paused/grace gates."""
    from custom_components.climatepilot.const import CONTROL_MODE_PAUSED

    for mode, past_grace in (
        (CONTROL_MODE_OBSERVE, True),
        (CONTROL_MODE_PAUSED, True),
        (CONTROL_MODE_COORDINATE, False),
    ):
        hass._climatepilot_calls.clear()
        coordinator, _ = build(
            hass,
            **{
                CONF_VERIFY_HEATING_ONLY: True,
                CONF_VERIFY_SUPPLY_TEMP: True,
                CONF_VERIFY_MIN_FLOW: True,
                CONF_CONTROL_MODE: mode,
            },
        )
        coordinator._started_at = T0 - timedelta(hours=1) if past_grace else T0
        pin_clock(coordinator, T0 + timedelta(seconds=5))
        await coordinator.async_set_supply_temperature(48.0)
        assert calls_to(hass, "climate") == [], (
            f"supply write should be refused for mode={mode}, past_grace={past_grace}"
        )

    # Coordinate mode past grace with verified semantics IS permitted.
    hass._climatepilot_calls.clear()
    coordinator, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
        },
    )
    coordinator._started_at = T0 - timedelta(hours=1)
    pin_clock(coordinator, T0)
    await coordinator.async_set_supply_temperature(48.0)
    assert calls_to(hass, "climate") == [
        ("set_temperature", {"entity_id": BOILER, "temperature": 48.0})
    ]


async def test_weather_suggest_mode_never_writes_supply_temperature(hass):
    """``weather_mode=suggest`` must compute suggestions without writing boiler temp."""
    from custom_components.climatepilot.const import WEATHER_MODE_SUGGEST

    coordinator, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
            CONF_WEATHER_MODE: WEATHER_MODE_SUGGEST,
        },
    )
    coordinator._started_at = T0 - timedelta(hours=1)
    set_state(
        hass,
        BOILER,
        "off",
        {
            "hvac_modes": ["heat", "auto", "dry", "off"],
            "min_temp": 40,
            "max_temp": 82,
            "target_temp_step": 1,
            "current_temperature": None,
            "temperature": 40,
            "hvac_action": "off",
        },
    )

    for offset in range(0, 420, 30):
        await run_cycle(coordinator, T0 + timedelta(seconds=offset))

    boiler_calls = [
        (service, data)
        for service, data in calls_to(hass, "climate")
        if data.get("entity_id") == BOILER
    ]
    assert any(service == "set_hvac_mode" for service, _ in boiler_calls)
    assert not any(service == "set_temperature" for service, _ in boiler_calls), (
        f"suggest mode must not write boiler supply temperature, saw {boiler_calls}"
    )


async def test_custom_hvac_action_entity_is_watched_on_control_path(hass):
    """Zones using a separate demand entity must wake up when that entity flips."""
    opts = full_options()
    opts[CONF_ZONES][0]["hvac_action_entity"] = "binary_sensor.living_valve_demand"
    coordinator, _ = build(hass, **{CONF_ZONES: opts[CONF_ZONES]})

    control_watched: set[str] = set()

    def _capture(_hass, entity_ids, callback_fn):
        if callback_fn == coordinator._handle_state_event:
            control_watched.update(entity_ids)
        return MagicMock()

    with (
        patch(
            "custom_components.climatepilot.coordinator.async_track_state_change_event",
            _capture,
        ),
        patch(
            "custom_components.climatepilot.coordinator.async_track_time_interval",
            MagicMock(),
        ),
        patch(
            "custom_components.climatepilot.coordinator.async_call_later",
            MagicMock(return_value=MagicMock()),
        ),
    ):
        coordinator.async_setup_listeners()

    assert "binary_sensor.living_valve_demand" in control_watched


async def test_coordinator_schedules_active_wakeup_for_fsm_waits(hass):
    """FSM waits must schedule ``async_call_later`` instead of waiting 15 minutes."""
    coordinator, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
        },
    )
    # Use real listener shutdown so we also verify timer cleanup.
    coordinator.async_shutdown_listeners = ClimatePilotCoordinator.async_shutdown_listeners.__get__(
        coordinator
    )
    coordinator._started_at = T0 - timedelta(hours=1)
    pin_clock(coordinator, T0)

    scheduled: list[tuple[float, MagicMock]] = []

    def _fake_call_later(_hass, delay, _action):
        cancel = MagicMock()
        scheduled.append((delay, cancel))
        return cancel

    with (
        patch(
            "custom_components.climatepilot.coordinator.async_track_state_change_event",
            MagicMock(return_value=MagicMock()),
        ),
        patch(
            "custom_components.climatepilot.coordinator.async_track_time_interval",
            MagicMock(return_value=MagicMock()),
        ),
        patch(
            "custom_components.climatepilot.coordinator.async_call_later",
            _fake_call_later,
        ),
    ):
        coordinator.async_setup_listeners()
        # First cycle enters demand_on_debounce (60s) -> must schedule ~60.5s wakeup.
        await run_cycle(coordinator, T0)
        assert scheduled, "FSM wait must arm an active wakeup timer"
        delay, cancel_handle = scheduled[-1]
        assert 55.0 <= delay <= 65.0

        coordinator.async_shutdown_listeners()
        cancel_handle.assert_called_once()


@pytest.mark.parametrize(
    ("mode", "stale", "writes"),
    [
        (None, False, True),
        ("apply", False, True),
        ("suggest", False, False),
        ("apply", True, False),
    ],
)
async def test_ignition_recalibrates_before_heat_only_with_fresh_permission(
    hass, mode, stale, writes
):
    c, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
            CONF_WEATHER_MODE: mode,
        },
    )
    c._started_at = T0 - timedelta(hours=1)
    assert c.weather.feedback_enabled
    assert c.weather.mode == (mode or WEATHER_MODE_APPLY)
    set_state(hass, OUTDOOR, "15")
    hass.states.get(OUTDOOR).last_updated = T0 - timedelta(hours=2 if stale else 0)
    attrs = {**hass.states.get(BOILER).attributes, "temperature": 52}
    set_state(hass, BOILER, "off", attrs)
    c.weather.note_applied(40, T0)
    for offset in (0, 60, 240):
        await run_cycle(c, T0 + timedelta(seconds=offset))
    assert c.heat_decision.decision == "request_heat"
    assert c.compensation.suggested == 40 and not c.compensation.should_apply
    calls = [
        (svc, data.get("temperature"))
        for svc, data in calls_to(hass, "climate")
        if data.get("entity_id") == BOILER
    ]
    expected = [("set_temperature", 40)] if writes else []
    assert calls == [*expected, ("set_hvac_mode", None)]
    assert [e["category"] for e in c.timeline if e["category"] in ("supply", "heat_command")] == (
        ["supply"] if writes else []
    ) + ["heat_command"]
    if writes:
        event = next(e for e in c.timeline if e["category"] == "supply")
        assert (event["old_supply"], event["new_supply"]) == (52, 40)
        assert "已下发 40.0" in c.supply_summary and "暂不下发" not in c.supply_summary
    set_state(hass, BOILER, "heat", attrs)
    hass._climatepilot_calls.clear()
    await run_cycle(c, T0 + timedelta(minutes=5))
    assert not [d for svc, d in calls_to(hass, "climate") if d.get("entity_id") == BOILER]


async def test_decisions_are_bounded_and_identical_heartbeats_are_quiet(hass):
    from custom_components.climatepilot.climate import ClimatePilotSystemThermostat
    from custom_components.climatepilot.sensor import (
        EffectiveSetpointSensor,
        HeatingStateSensor,
        SuggestedSupplyTempSensor,
    )

    c, _ = build(hass)
    pin_clock(c)
    events = []

    async def capture(event):
        events.append(dict(event.data))

    unsubscribe = hass.bus.async_listen("climatepilot_decision", capture)
    try:
        await run_cycle(c)
        initial = len(c.timeline)
        await run_cycle(c, T0 + timedelta(seconds=5))
        assert len(c.timeline) == initial
        c.control_mode = "paused"
        await run_cycle(c, T0 + timedelta(seconds=10))
        await run_cycle(c, T0 + timedelta(seconds=15))
        await hass.async_block_till_done()
        assert events == c.public_timeline
        assert [e["category"] for e in events].count("control_mode") == 1
    finally:
        unsubscribe()
    for i in range(33):
        c._record_event(T0, "test", str(i))
    assert len(c.timeline) == 30 and "timeline" not in c._state_payload()
    attrs = HeatingStateSensor(c).extra_state_attributes
    assert [event["summary"] for event in list(c.timeline)[-15:]] == [str(i) for i in range(18, 33)]
    assert attrs["recent_events"] == list(reversed(c.public_timeline))[:15]
    thermostat = ClimatePilotSystemThermostat(c).extra_state_attributes
    assert attrs["summary"] == thermostat["summary"] == c.public_heat_summary
    assert attrs["supply_summary"] == thermostat["supply_summary"] == c.supply_summary
    assert SuggestedSupplyTempSensor(c).extra_state_attributes["summary"] == c.supply_summary
    assert EffectiveSetpointSensor(c, "living_room").extra_state_attributes[
        "summary"
    ] == c.zone_summary("living_room")


async def test_burner_edges_on_diagnostic_path_and_manual_lifecycle(hass):
    c, _ = build(hass)
    pin_clock(c)
    await run_cycle(c)
    for seconds, state in [(10, "heating"), (20, "heating"), (80, "Standby"), (90, "Standby")]:
        pin_clock(c, T0 + timedelta(seconds=seconds))
        set_state(hass, BURNER, state)
        await c._async_refresh_diagnostic_probes()
    burns = [e for e in c.timeline if e["category"] == "burner"]
    assert [e["burning"] for e in burns] == [True, False]
    assert burns[-1]["duration"] == 70 and burns[-1]["kind"] == "heating"
    zone = c.zones["living_room"]
    c.arbiter.note_external_change(
        zone, 21, T0, policy="fixed_duration", duration=timedelta(minutes=3)
    )
    for seconds in (100, 120, 180, 190):
        await run_cycle(c, T0 + timedelta(seconds=seconds))
    assert [e["target"] for e in c.timeline if e["category"] == "manual_override"] == [21, None]


@pytest.mark.parametrize(
    ("mode", "elapsed"), [("observe", 300), ("paused", 300), ("coordinate", 10)]
)
async def test_thermostat_refuses_when_zone_writes_disabled(hass, mode, elapsed):
    from custom_components.climatepilot.climate import ClimatePilotSystemThermostat

    c, _ = build(hass, **{CONF_CONTROL_MODE: mode})
    pin_clock(c)
    c._started_at = T0 - timedelta(seconds=elapsed)
    await ClimatePilotSystemThermostat(c).async_set_temperature(temperature=23)
    assert all(z.manual_override is None for z in c.zones.values())
    assert not c.timeline and not hass._climatepilot_calls


@pytest.mark.parametrize(("target", "expected"), [(28, 24), (12, 18), (22.5, 22.5)])
async def test_thermostat_writes_clamped_target_and_respects_existing_p1(hass, target, expected):
    from custom_components.climatepilot.climate import ClimatePilotSystemThermostat

    zones = full_options()[CONF_ZONES]
    zones[0].update(min_temp=18, max_temp=24, override_policy="fixed_duration", override_minutes=45)
    c, _ = build(hass, **{CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE, CONF_ZONES: zones})
    pin_clock(c)
    c._started_at = T0 - timedelta(hours=1)
    held = c.arbiter.note_external_change(c.zones["master_bedroom"], 19, T0, policy="indefinite")
    thermostat = ClimatePilotSystemThermostat(c)
    thermostat.entity_id = "climate.cp_system_thermostat"
    with patch.object(c, "async_request_refresh", AsyncMock()) as refresh:
        await thermostat.async_set_temperature(temperature=target)
        refresh.assert_awaited_once()
    await run_cycle(c)
    living = c.zones["living_room"]
    assert living.manual_override.value == living.effective_setpoint == expected
    assert living.manual_override.until == T0 + timedelta(minutes=45)
    assert living.manual_override.source_entity == thermostat.entity_id
    assert c.zones["master_bedroom"].manual_override is held
    assert [
        d["temperature"]
        for svc, d in calls_to(hass, "climate")
        if svc == "set_temperature" and d["entity_id"] == LIVING
    ] == [expected]
    assert any(event["category"] == "system_target" for event in c.timeline)
    with (
        patch.object(c, "async_request_refresh", AsyncMock()),
        patch.object(c, "_async_save_state", AsyncMock()),
    ):
        await c.async_resume_auto("living_room")
    assert c.timeline[-1]["target"] is None


async def test_failed_calibration_does_not_start_heat_at_old_temperature(hass):
    c, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
        },
    )
    pin_clock(c)
    c._started_at = T0 - timedelta(hours=1)
    set_state(hass, BOILER, "off", {**hass.states.get(BOILER).attributes, "temperature": 52})
    with patch.object(c.adapter, "async_set_supply_temperature", AsyncMock(return_value=False)):
        for offset in (0, 60, 240, 270):
            await run_cycle(c, T0 + timedelta(seconds=offset))
    assert not c.state_machine.heat_requested
    assert "校准失败" in c.heat_summary and "下发失败" in c.supply_summary
    assert not any(d.get("entity_id") == BOILER for _, d in calls_to(hass, "climate"))
    assert [e["category"] for e in c.timeline].count("heat_start_failed") == 1
    await run_cycle(c, T0 + timedelta(seconds=300))
    assert c.state_machine.heat_requested and "失败" not in c.heat_summary


async def test_feedback_uses_same_cycle_comfort_and_freezes_on_conflict(hass):
    from types import SimpleNamespace

    from custom_components.climatepilot.const import (
        COMFORT_OVERHEATING,
        COMFORT_UNDERHEATING,
        REASON_FEEDBACK_CONFLICT,
    )

    # Match the initial room readbacks. Changing them after setup is a manual override.
    zones = full_options()[CONF_ZONES]
    for zone in zones:
        zone["schedule"]["slots"][0]["setpoint"] = 19.0
    c = verified_controller(hass, **{CONF_ZONES: zones})
    set_state(hass, BURNER, "Burning")
    set_state(hass, BOILER, "heat", {**hass.states.get(BOILER).attributes, "temperature": 41})
    cold = SimpleNamespace(verdict=COMFORT_UNDERHEATING)
    hot = SimpleNamespace(
        verdict=COMFORT_OVERHEATING, advice="lower_supply_temperature", last_demand_at=T0
    )
    with patch.object(
        c.comfort_analyser, "verdicts", return_value={"living_room": hot}
    ) as verdicts:
        await run_cycle(c)
        assert c.feedback_blocked_reason is None
        assert c.compensation.feedback_trim == -1
        verdicts.return_value = {"living_room": hot, "master_bedroom": cold}
        await run_cycle(c, T0 + timedelta(hours=1))
    assert c.compensation.feedback_trim == -1
    assert REASON_FEEDBACK_CONFLICT in c.compensation.reason_codes


def verified_controller(hass, **extra):
    coordinator, _ = build(
        hass,
        **{
            CONF_VERIFY_HEATING_ONLY: True,
            CONF_VERIFY_SUPPLY_TEMP: True,
            CONF_VERIFY_MIN_FLOW: True,
            CONF_CONTROL_MODE: CONTROL_MODE_COORDINATE,
            **extra,
        },
    )
    coordinator._started_at = T0 - timedelta(hours=1)
    pin_clock(coordinator)
    return coordinator


def _rinnai(hass, initial=40, **options):
    """The integration ignores temperature writes in standby without raising."""
    c = verified_controller(hass, **options)
    registry = {BOILER: SimpleNamespace(platform="rinnai")}
    hass.data[er.DATA_REGISTRY] = SimpleNamespace(async_get=registry.get)
    # Already at the room targets: no unrelated thermostat echo timers.
    for entity in (LIVING, MASTER):
        set_state(hass, entity, "heat", {**hass.states.get(entity).attributes, "temperature": 22})
    attrs = {**hass.states.get(BOILER).attributes, "temperature": initial}
    set_state(hass, BOILER, "off", attrs)
    set_state(hass, OUTDOOR, "12")  # 41 °C
    hass.states.get(OUTDOOR).last_updated = T0
    return c, attrs


def _boiler_calls(hass):
    return [
        (svc, data.get("temperature", data.get("hvac_mode")))
        for svc, data in calls_to(hass, "climate")
        if data["entity_id"] == BOILER
    ]


async def _ignite(c):
    for sec in (0, 60, 240):
        await run_cycle(c, T0 + timedelta(seconds=sec))


RESTART_AT = T0 + timedelta(minutes=6)


async def _heating_before_shutdown(hass):
    co, attrs = _rinnai(hass, 41)
    await _ignite(co)
    set_state(hass, BOILER, "heat", attrs)
    await run_cycle(co, RESTART_AT)
    assert co.state_machine.heat_requested
    hass._climatepilot_calls.clear()
    pin_clock(co, RESTART_AT)
    del co.async_shutdown_listeners
    co.store.async_save = AsyncMock()
    with patch.object(co, "_start_advisor"):
        co.async_setup_listeners()
    return co


async def _stop_with_knx_teardown(hass, case="supervisor"):
    """Play the HA service, STOP event, then KNX going away before the boiler."""
    if case != "cold":
        hass.set_state(CoreState.running)
    co = await _heating_before_shutdown(hass)
    try:
        if case != "core":
            hass.bus.async_fire(
                EVENT_CALL_SERVICE,
                {
                    "domain": "homeassistant",
                    "service": "restart",
                    "service_data": {"safe_mode": case == "safe_mode"},
                },
            )
            await hass.async_block_till_done()
        if case == "stop":
            hass.bus.async_fire(EVENT_CALL_SERVICE, {"domain": "homeassistant", "service": "stop"})
            await hass.async_block_till_done()
        if case == "expired":
            pin_clock(co, RESTART_AT + timedelta(seconds=121))
        if case == "paused":
            co.control_mode = "paused"
        async with co.cycle_lock:
            if case == "queued":
                set_state(hass, LIVING, "unavailable")
                await asyncio.sleep(0)
            if case == "cold":
                hass.exit_code = RESTART_EXIT_CODE
            elif case != "running":
                hass.exit_code = RESTART_EXIT_CODE if case in {"core", "safe_mode"} else 0
                hass.set_state(CoreState.stopping)
                hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        set_state(hass, LIVING, "unavailable")
        set_state(hass, MASTER, "unavailable")
        await hass.async_block_till_done()
        # An audit or refresh already queued on the cycle lock must also be safe.
        await co._async_update_data()
        if case not in {"core", "supervisor"}:
            assert _boiler_calls(hass) == [("set_hvac_mode", "off")]
            return None
        assert not _boiler_calls(hass)
        assert co.state_machine.heat_requested and co.state_machine.last_off_at is None
        saved = co.store.async_save.await_args.args[0]
        assert saved["heat_source"]["heat_requested"]
        return saved
    finally:
        co.async_shutdown_listeners()
        hass.set_state(CoreState.not_running)
        hass.exit_code = 0


@pytest.mark.parametrize(
    "case", ["cold", "running", "queued", "paused", "stop", "safe_mode", "expired"]
)
async def test_restart_intent_alone_does_not_bypass_protection(hass, case):
    await _stop_with_knx_teardown(hass, case)


@pytest.mark.parametrize("supervisor", [False, True])
async def test_restart_keeps_heat_through_real_ha_close(hass, supervisor):
    """A refresh after final writes must not undo STOP's healthy handoff."""
    hass.set_state(CoreState.running)
    co = await _heating_before_shutdown(hass)
    phases = []

    async def teardown(_event):
        set_state(hass, LIVING, "unavailable")

    async def final_write(_event):
        phases.append(hass.state)
        pin_clock(co, RESTART_AT + timedelta(seconds=22))
        await co._async_update_data()

    async def close(_event):
        phases.append(hass.state)
        pin_clock(co, RESTART_AT + timedelta(seconds=23))
        set_state(hass, MASTER, "unavailable")
        await asyncio.sleep(0)
        await co._async_update_data()
        await co._async_save_state()
        phases.append("saved")

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, teardown)
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_FINAL_WRITE, final_write)
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, close)
    try:
        if supervisor:
            hass.bus.async_fire(
                EVENT_CALL_SERVICE, {"domain": "homeassistant", "service": "restart"}
            )
            await hass.async_block_till_done()
        await hass.async_stop(0 if supervisor else RESTART_EXIT_CODE)
        assert phases == [CoreState.final_write, CoreState.not_running, "saved"]
        assert not _boiler_calls(hass)
        assert co.state_machine.heat_requested and co.state_machine.last_off_at is None
        saves = co.store.async_save.await_args_list
        assert len(saves) >= 2
        for save in saves:
            assert save.args[0]["restart_heat_at"] == RESTART_AT.timestamp()
            assert save.args[0]["heat_source"]["heat_requested"]
    finally:
        co.async_shutdown_listeners()


@pytest.mark.parametrize("reason", ["healthy", "pause", "revoke_failure", "stop", "safe_mode"])
async def test_restart_queued_refresh_rechecks_safety_at_close(hass, reason):
    co = await _heating_before_shutdown(hass)
    try:
        hass.exit_code = RESTART_EXIT_CODE
        hass.set_state(CoreState.stopping)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        assert co.store.async_save.await_args.args[0]["restart_heat_at"] == RESTART_AT.timestamp()
        hass.set_state(CoreState.final_write)
        async with co.cycle_lock:
            refresh = hass.async_create_task(co._async_update_data())
            await asyncio.sleep(0)
            assert not refresh.done()
            if reason == "pause":
                co.control_mode = "paused"
            elif reason == "revoke_failure":
                co._revoke_failures = 1
            elif reason in {"stop", "safe_mode"}:
                hass.bus.async_fire(
                    EVENT_CALL_SERVICE,
                    {
                        "domain": "homeassistant",
                        "service": "stop" if reason == "stop" else "restart",
                        "service_data": {"safe_mode": reason == "safe_mode"},
                    },
                )
            hass.set_state(CoreState.not_running)
            set_state(hass, LIVING, "unavailable")
            await asyncio.sleep(0)
        await refresh
        await hass.async_block_till_done()
        if reason == "healthy":
            assert not _boiler_calls(hass)
            assert co._state_payload()["restart_heat_at"] == RESTART_AT.timestamp()
            return
        assert _boiler_calls(hass) == [("set_hvac_mode", "off")]
        saved = co.store.async_save.await_args.args[0]
        assert "restart_heat_at" not in saved
        assert not saved["heat_source"]["heat_requested"]
    finally:
        co.async_shutdown_listeners()
        hass.exit_code = 0
    restored = await _resume_heat(hass, saved)
    assert not restored._restart_waiting and not restored.state_machine.heat_requested
    assert _boiler_calls(hass) == [("set_hvac_mode", "off")]


async def test_restart_explicit_stop_cancels_saved_marker_without_another_refresh(hass):
    co = await _heating_before_shutdown(hass)
    try:
        hass.set_state(CoreState.stopping)
        hass.exit_code = RESTART_EXIT_CODE
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        assert "restart_heat_at" in co.store.async_save.await_args.args[0]
        hass.set_state(CoreState.final_write)
        hass.bus.async_fire(EVENT_CALL_SERVICE, {"domain": "homeassistant", "service": "stop"})
        await hass.async_block_till_done()
        saved = co.store.async_save.await_args.args[0]
        assert "restart_heat_at" not in saved
        # No command was sent. Retain responsibility for revoking the live request.
        assert saved["heat_source"]["heat_requested"] and not _boiler_calls(hass)
    finally:
        co.async_shutdown_listeners()
        hass.set_state(CoreState.not_running)
        hass.exit_code = 0
    restored = await _resume_heat(hass, saved)
    assert not restored._restart_waiting
    assert _boiler_calls(hass) == [("set_hvac_mode", "off")]


async def _resume_heat(hass, saved, *, knx_first=False, read_only=False, **options):
    co = verified_controller(hass, **options)
    co._started_at = RESTART_AT + timedelta(seconds=50)
    pin_clock(co, co._started_at)
    disk = saved.copy()

    async def save(payload):
        nonlocal disk
        if not read_only:
            disk = payload.copy()

    co.store.async_load = AsyncMock(side_effect=lambda: disk.copy())
    co.store.async_save = AsyncMock(side_effect=save)
    if knx_first:
        set_state(hass, BOILER, "unavailable")
    for room in (LIVING, MASTER):
        set_state(hass, room, "off" if knx_first else "unavailable")
    await co._async_update_data()
    return co


@pytest.mark.parametrize("case", ["core", "supervisor"])
async def test_restart_boiler_back_before_knx_keeps_owned_heat(hass, case):
    saved = await _stop_with_knx_teardown(hass, case)
    co = await _resume_heat(hass, saved)
    start = co._started_at
    assert not _boiler_calls(hass)
    assert co.active_zone_count == 0 and co.unknown_zone_count == 2
    assert co.state_machine.heat_requested
    for state, attrs in (
        ("off", {"temperature": None}),
        ("off", {"temperature": 22}),
        ("heat", {"temperature": 22}),
    ):
        for room in (LIVING, MASTER):
            set_state(hass, room, state, attrs)
        await run_cycle(co, start + timedelta(seconds=5))
    install_entities(hass)
    await run_cycle(co, start + timedelta(seconds=12))
    assert co.active_zone_count == 2
    assert co.state_machine.heat_requested and co.state_machine.last_off_at is None
    assert not _boiler_calls(hass)
    set_state(hass, MASTER, "unavailable")
    await run_cycle(co, start + timedelta(seconds=13))
    assert _boiler_calls(hass) == [("set_hvac_mode", "off")]


async def test_restart_knx_off_before_boiler_then_incomplete_action(hass):
    """Field order: KNX off at +0, boiler heat at +14, room actions at +25."""
    saved = await _stop_with_knx_teardown(hass)
    co = await _resume_heat(hass, saved, knx_first=True)
    start = co._started_at
    set_state(hass, BOILER, "heat", {"temperature": 41})
    await run_cycle(co, start + timedelta(seconds=14))
    set_state(hass, LIVING, "heat", {"temperature": 22})
    await run_cycle(co, start + timedelta(seconds=25))
    install_entities(hass)
    await run_cycle(co, start + timedelta(seconds=26))
    assert not _boiler_calls(hass)
    assert co.state_machine.heat_requested and co.state_machine.last_off_at is None
    assert co.active_zone_count == 2


@pytest.mark.parametrize("grace", [30, 120, 300])
async def test_restart_missing_room_protection_has_fixed_deadline(hass, grace):
    saved = await _stop_with_knx_teardown(hass)
    co = await _resume_heat(hass, saved, startup_grace=grace)
    end = co._started_at + timedelta(seconds=min(grace, 120))
    await run_cycle(co, end - timedelta(seconds=1))
    assert not _boiler_calls(hass)
    assert 1 <= co._next_wakeup_delay(end - timedelta(seconds=1)) <= 2
    await run_cycle(co, end)
    assert _boiler_calls(hass) == [("set_hvac_mode", "off")]
    assert not co.state_machine.heat_requested


@pytest.mark.parametrize("reason", ["pause", "second_loss", "off_then_lost"])
async def test_restart_one_room_pending_cannot_mask_stop_or_new_loss(hass, reason):
    saved = await _stop_with_knx_teardown(hass)
    co = await _resume_heat(hass, saved)
    if reason == "off_then_lost":
        set_state(hass, LIVING, "off", {"temperature": 22})
    else:
        set_state(hass, LIVING, "heat", {"hvac_action": "heating", "temperature": 22})
    await run_cycle(co, co._started_at + timedelta(seconds=1))
    assert not _boiler_calls(hass)
    if reason == "pause":
        co.control_mode = "paused"
    else:
        set_state(hass, LIVING, "unavailable")
    await run_cycle(co, co._started_at + timedelta(seconds=2))
    assert _boiler_calls(hass) == [("set_hvac_mode", "off")]


@pytest.mark.parametrize(
    "case", ["legacy", "stale", "future", "malformed", "room", "consumed", "read_only"]
)
async def test_restart_only_fresh_matching_handoff_can_delay_protection(hass, case):
    saved = await _stop_with_knx_teardown(hass)
    if case == "legacy":
        del saved["restart_heat_at"]
    elif case == "stale":
        saved["restart_heat_at"] -= 121
    elif case == "future":
        saved["restart_heat_at"] += 300
    elif case == "malformed":
        saved["restart_heat_at"] = "bad"
    elif case == "room":
        saved["stat_sources"]["bindings"]["living_room"][0] = GUEST
    elif case == "consumed":
        first = await _resume_heat(hass, saved)
        assert not _boiler_calls(hass)
        saved = first.store.async_save.await_args.args[0]
        assert "restart_heat_at" not in saved
    co = await _resume_heat(hass, saved, read_only=case == "read_only")
    assert _boiler_calls(hass) == [("set_hvac_mode", "off")]
    assert not co.state_machine.heat_requested


@pytest.mark.parametrize("case", ["external", "boiler"])
async def test_restart_never_claims_external_heat(hass, case):
    saved = await _stop_with_knx_teardown(hass)
    if case == "external":
        saved["heat_source"]["heat_requested"] = False
    else:
        saved["sources"]["boiler"] = "climate.other"
    co = await _resume_heat(hass, saved)
    await run_cycle(co, co._started_at + timedelta(seconds=121))
    assert not co.state_machine.heat_requested
    assert not _boiler_calls(hass)


@pytest.mark.parametrize("initial", [40, 42, 52])
async def test_rinnai_waits_for_heat_then_calibrates_once_even_inside_hysteresis(hass, initial):
    c, attrs = _rinnai(hass, initial)
    c.weather.note_applied(41, T0)
    await _ignite(c)
    assert c.compensation.executable_suggested == 41 and not c.compensation.should_apply
    assert _boiler_calls(hass) == [("set_hvac_mode", "heat")]
    assert c.state_machine.heat_requested and not c.supply_readback_pending
    assert "等待" in c.heat_summary and c.heat_state == "prepare"
    assert 120 <= c._next_wakeup_delay(T0 + timedelta(seconds=240)) <= 121
    await run_cycle(c, T0 + timedelta(seconds=245))
    assert not any(e["category"] == "supply" for e in c.timeline)
    set_state(hass, BOILER, "heat", attrs)
    for sec in (250, 260, 421):
        await run_cycle(c, T0 + timedelta(seconds=sec))
    assert _boiler_calls(hass) == [("set_hvac_mode", "heat"), ("set_temperature", 41)]
    assert c.last_commanded_supply_at == T0 + timedelta(seconds=250)
    assert c.supply_readback_pending and not c.supply_readback_mismatch
    set_state(hass, BOILER, "heat", {**attrs, "temperature": 41})
    await run_cycle(c, T0 + timedelta(seconds=425))
    assert not c.supply_readback_pending and not c.supply_readback_mismatch
    assert c.heat_state == "heating"
    events = [e["category"] for e in c.timeline if e["category"] in ("heat_command", "supply")]
    assert events == ["heat_command", "supply"]


@pytest.mark.parametrize("initial", [56, None, 39, 40.5])
async def test_rinnai_never_starts_with_out_of_range_or_invalid_setting(hass, initial):
    c, attrs = _rinnai(hass, initial)
    await _ignite(c)
    await run_cycle(c, T0 + timedelta(seconds=245))
    assert not _boiler_calls(hass) and not c.state_machine.heat_requested
    assert "水温" in c.heat_summary and not c.supply_readback_pending
    assert [e["category"] for e in c.timeline].count("heat_start_failed") == 1
    set_state(hass, BOILER, "off", {**attrs, "temperature": 41})
    await run_cycle(c, T0 + timedelta(seconds=250))
    set_state(hass, BOILER, "heat", {**attrs, "temperature": 41})
    await run_cycle(c, T0 + timedelta(seconds=255))
    assert _boiler_calls(hass) == [("set_hvac_mode", "heat")]


async def test_rinnai_timeout_does_not_keep_starting_or_claim_a_supply_write(hass):
    c, _ = _rinnai(hass)
    await _ignite(c)
    for sec in (360, 361, 900):
        await run_cycle(c, T0 + timedelta(seconds=sec))
    assert _boiler_calls(hass) == [("set_hvac_mode", "heat")]
    assert "超时" in c.heat_summary and c.heat_state != "heating"
    assert c.last_commanded_supply is None and not c.supply_readback_mismatch
    assert [e["category"] for e in c.timeline].count("heat_start_failed") == 1


@pytest.mark.parametrize("stop", ["pause", "fault"])
async def test_rinnai_revokes_a_late_mode_echo_after_stop(hass, stop):
    c, attrs = _rinnai(hass)
    await _ignite(c)
    if stop == "pause":
        c.control_mode = "paused"
    else:
        set_state(hass, MASTER, "unavailable")
    await run_cycle(c, T0 + timedelta(seconds=241))
    assert c.state_machine.heat_requested
    set_state(hass, BOILER, "heat", attrs)
    await run_cycle(c, T0 + timedelta(seconds=250))
    assert _boiler_calls(hass) == [("set_hvac_mode", "heat"), ("set_hvac_mode", "off")]
    assert not c.state_machine.heat_requested


@pytest.mark.parametrize(
    ("mode", "initial", "starts"),
    [
        ("apply", 56, False),
        ("apply", None, False),
        ("apply", 40, True),
        ("suggest", 40, True),
    ],
)
async def test_rinnai_stale_weather_keeps_range_guard_without_setting_supply(
    hass, mode, initial, starts
):
    c, attrs = _rinnai(hass, initial, weather_mode=mode)
    set_state(hass, OUTDOOR, "unavailable")
    await _ignite(c)
    if starts:
        set_state(hass, BOILER, "heat", attrs)
        await run_cycle(c, T0 + timedelta(seconds=245))
    assert _boiler_calls(hass) == ([("set_hvac_mode", "heat")] if starts else [])


async def test_rinnai_uses_latest_weather_and_stops_at_unconfirmed_supply(hass):
    c, attrs = _rinnai(hass)
    await _ignite(c)
    set_state(hass, OUTDOOR, "6")
    hass.states.get(OUTDOOR).last_updated = T0 + timedelta(seconds=241)
    set_state(hass, BOILER, "heat", attrs)
    for sec in (242, 422, 600):
        await run_cycle(c, T0 + timedelta(seconds=sec))
    assert _boiler_calls(hass) == [("set_hvac_mode", "heat"), ("set_temperature", 43)]
    assert c.supply_readback_mismatch and not c.supply_readback_pending


@pytest.mark.parametrize("change", ["pause", "fault", "idle", "manual", "weather", "suggest"])
async def test_rinnai_rechecks_conditions_during_start(hass, change):
    c, attrs = _rinnai(hass)
    await _ignite(c)
    if change == "pause":
        c.control_mode = "paused"
    elif change == "fault":
        set_state(hass, LIVING, "unavailable")
    elif change == "idle":
        for entity in (LIVING, MASTER):
            idle = {**hass.states.get(entity).attributes, "hvac_action": "idle"}
            set_state(hass, entity, "heat", idle)
    elif change == "manual":
        attrs["temperature"] = 44
    elif change == "weather":
        set_state(hass, OUTDOOR, "unavailable")
    elif change == "suggest":
        c.weather = c._build_weather(full_options(weather_mode="suggest"))
    set_state(hass, BOILER, "heat", attrs)
    for sec in (241, 245):
        await run_cycle(c, T0 + timedelta(seconds=sec))
    expected = [("set_hvac_mode", "heat")]
    if change in ("pause", "fault"):
        expected.append(("set_hvac_mode", "off"))
    assert _boiler_calls(hass) == expected
    assert c.last_commanded_supply is None


async def test_rinnai_standby_manual_write_never_turns_on_heat(hass):
    c, _ = _rinnai(hass)
    with pytest.raises(HomeAssistantError, match="采暖"):
        await c.async_set_supply_temperature(41)
    assert not _boiler_calls(hass) and not c.supply_readback_pending


async def test_rinnai_failed_heat_request_does_not_start_supply_wait(hass):
    c, _ = _rinnai(hass)
    with patch.object(c.adapter, "async_set_hvac_mode", AsyncMock(return_value=False)):
        await _ignite(c)
    assert not _boiler_calls(hass)
    assert not c.state_machine.heat_requested and not c.supply_readback_pending
    assert "失败" in c.heat_summary


async def test_rinnai_failed_supply_after_heat_can_still_revoke(hass):
    c, attrs = _rinnai(hass)
    await _ignite(c)
    set_state(hass, BOILER, "heat", attrs)
    write = AsyncMock(return_value=False)
    with patch.object(c.adapter, "async_set_supply_temperature", write):
        for sec in (242, 244):
            await run_cycle(c, T0 + timedelta(seconds=sec))
        write.assert_awaited_once_with(BOILER, 41)
    assert c.state_machine.heat_requested and not c.supply_readback_pending
    assert "失败" in c.supply_summary
    c.control_mode = "paused"
    await run_cycle(c, T0 + timedelta(seconds=250))
    assert _boiler_calls(hass) == [("set_hvac_mode", "heat"), ("set_hvac_mode", "off")]


async def test_heating_reminder_keeps_control_sequence_with_slow_forecast(hass):
    """Compare real room, boiler mode and supply writes with the observer on/off."""
    import asyncio

    weather = "weather.test_forecast"
    set_state(hass, weather, "cloudy", {"temperature_unit": "°C", "supported_features": 1})
    loading = asyncio.Event()
    release = asyncio.Event()
    lock_states = []

    async def forecast(call):
        lock_states.append(co.cycle_lock.locked())
        loading.set()
        await release.wait()
        return {
            weather: {
                "forecast": [
                    {"datetime": "2026-10-08", "temperature": 7},
                    {"datetime": "2026-10-09", "temperature": 10},
                ]
            }
        }

    hass.services.async_register(
        "weather", "get_forecasts", forecast, supports_response=SupportsResponse.ONLY
    )
    sequences = []
    for source in (None, weather):
        co = verified_controller(hass, **{CONF_HEATING_REMINDER_WEATHER_ENTITY: source})
        del co.async_shutdown_listeners
        set_state(hass, BOILER, "off", {**hass.states.get(BOILER).attributes, "temperature": 52})
        hass._climatepilot_calls.clear()
        co.async_setup_listeners()
        if source:
            await asyncio.wait_for(loading.wait(), 2)
        else:
            assert co.reminder is None
        try:
            async with asyncio.timeout(4):
                for seconds in (0, 61, 241):
                    await run_cycle(co, T0 + timedelta(seconds=seconds))
        finally:
            if source:
                release.set()
        await hass.async_block_till_done()
        sequences.append(calls_to(hass, "climate"))
        co.async_shutdown_listeners()
    assert lock_states == [False]
    assert sequences[0] == sequences[1]
    assert {data["entity_id"] for _, data in sequences[0]} == {BOILER, LIVING, MASTER}
    assert {service for service, _ in sequences[0]} == {"set_hvac_mode", "set_temperature"}


async def test_late_boiler_and_live_step_recovery(hass):
    options = full_options(
        verify_set_hvac_mode_heating_only=True,
        verify_set_temperature_is_supply=True,
        verify_min_flow_hydraulics=True,
        control_mode="coordinate",
    )
    c = ClimatePilotCoordinator(hass, make_entry(options))
    c._started_at = T0 - timedelta(hours=1)
    pin_clock(c)
    install_entities(hass)
    attrs = dict(hass.states.get(BOILER).attributes)
    set_state(hass, BOILER, "off", {"temperature": 52})
    await run_cycle(c)
    await c.async_set_supply_temperature(34)
    assert not [d for _, d in calls_to(hass, "climate") if d["entity_id"] == BOILER]
    assert c.compensation.executable_suggested is None
    set_state(hass, BOILER, "off", {**attrs, "temperature": 52})
    set_state(hass, OUTDOOR, "20")
    for sec in (1, 61, 241):
        await run_cycle(c, T0 + timedelta(seconds=sec))
    assert c.state_machine.capabilities.min_temp == 40
    assert c.compensation.executable_suggested == 40
    assert c.state_machine.heat_requested
    assert any(
        d.get("temperature") == 40 for _, d in calls_to(hass, "climate") if d["entity_id"] == BOILER
    )
    set_state(hass, BOILER, "heat", {**attrs, "target_temp_step": 2})
    await run_cycle(c, T0 + timedelta(seconds=242))
    assert c.state_machine.capabilities.target_step == 2
    assert c.state_machine.heat_requested


async def test_supply_command_readback_and_external_change(hass):
    c = verified_controller(hass)
    await c.async_set_supply_temperature(42.5)
    assert c.supply_readback_pending
    await c.async_set_supply_temperature(43)
    assert len(calls_to(hass, "climate")) == 1
    assert c.weather.last_applied is None
    assert 180 <= c._next_wakeup_delay(T0) < 182
    assert calls_to(hass, "climate")[-1][1]["temperature"] == 43
    attrs = dict(hass.states.get(BOILER).attributes)
    set_state(hass, BOILER, "heat", {**attrs, "temperature": 43})
    await run_cycle(c, T0 + timedelta(seconds=15))
    assert c.weather.last_applied == 43
    assert not c.supply_readback_pending
    set_state(hass, BOILER, "heat", {**attrs, "temperature": 49})
    await run_cycle(c, T0 + timedelta(hours=1))
    assert c.supply_readback_mismatch
    assert "回读" in c.supply_summary
    assert len([d for _, d in calls_to(hass, "climate") if d["entity_id"] == BOILER]) == 1


@pytest.mark.parametrize("reading", [40, None])
async def test_unconfirmed_supply_never_repeats_or_blocks_safety_revoke(hass, reading):
    c = verified_controller(hass)
    await c.async_set_supply_temperature(46)
    attrs = dict(hass.states.get(BOILER).attributes)
    set_state(hass, BOILER, "heat", {**attrs, "temperature": reading})
    for sec in (1, 90, 180, 3600):
        await run_cycle(c, T0 + timedelta(seconds=sec))
    assert c.weather.last_applied is None
    assert c.supply_readback_mismatch
    assert ("不可用" if reading is None else "不一致") in c.supply_summary
    assert len([d for _, d in calls_to(hass, "climate") if d["entity_id"] == BOILER]) == 1
    await c.async_set_supply_temperature(44)
    assert c.supply_readback_pending and not c.supply_readback_mismatch
    set_state(hass, BOILER, "heat", {**attrs, "temperature": 44})
    await run_cycle(c, T0 + timedelta(seconds=3610))
    assert c.weather.last_applied == 44


async def test_invalid_slots_block_new_request_bypass(hass):
    curve = {**full_options()[CONF_WEATHER_CURVE], "supply_min": 40.2, "supply_max": 40.8}
    c = verified_controller(hass, weather_curve=curve)
    attrs = dict(hass.states.get(BOILER).attributes)
    set_state(hass, BOILER, "off", {**attrs, "temperature": 52})
    for sec in (0, 60, 240, 270):
        await run_cycle(c, T0 + timedelta(seconds=sec))
    await c.async_set_supply_temperature(40.5)
    assert not [d for _, d in calls_to(hass, "climate") if d["entity_id"] == BOILER]
    assert not c.state_machine.heat_requested
    assert "档位" in c.supply_summary


@pytest.mark.parametrize(
    ("mode", "weather", "state"),
    [
        ("observe", "apply", "Burning"),
        ("paused", "apply", "Burning"),
        ("coordinate", "suggest", "Burning"),
        ("coordinate", "apply", "Standby"),
        ("coordinate", "apply", "unavailable"),
    ],
)
async def test_feedback_frozen_without_control_and_credible_heat(hass, mode, weather, state):
    from types import SimpleNamespace

    c = verified_controller(hass, control_mode=mode, weather_mode=weather)
    set_state(hass, BURNER, state)
    hot = SimpleNamespace(
        verdict="overheating", advice="lower_supply_temperature", last_demand_at=T0
    )
    with patch.object(c.comfort_analyser, "verdicts", return_value={"living_room": hot}):
        for hour in range(7):
            at = T0 + timedelta(hours=hour)
            hass.states.get(OUTDOOR).last_updated = at
            hot.last_demand_at = at
            await run_cycle(c, at)
            assert c.compensation.feedback_trim == 0
            assert c.feedback_blocked_reason


async def test_mismatch_allows_revoke_of_owned_request(hass):
    c = verified_controller(hass)
    attrs = {**hass.states.get(BOILER).attributes, "temperature": 52}
    set_state(hass, BOILER, "off", attrs)
    for sec in (0, 60, 240):
        await run_cycle(c, T0 + timedelta(seconds=sec))
    assert c.supply_readback_pending and c.state_machine.heat_requested
    set_state(hass, BOILER, "heat", attrs)
    hass._climatepilot_calls.clear()
    c.control_mode = "paused"
    await run_cycle(c, T0 + timedelta(seconds=430))
    assert c.supply_readback_mismatch and not c.state_machine.heat_requested
    commands = [d for _, d in calls_to(hass, "climate") if d["entity_id"] == BOILER]
    assert [d.get("hvac_mode") for d in commands] == ["off"]


async def test_recent_schedule_reduction_does_not_lower_supply(hass):
    from types import SimpleNamespace

    zones = full_options()[CONF_ZONES]
    for room in zones:
        room["schedule"]["slots"].append({"at": "18:45:00", "setpoint": 19, "days": []})
    c = verified_controller(hass, zones=zones)
    set_state(hass, BURNER, "Burning")
    hot = SimpleNamespace(
        verdict="overheating", advice="lower_supply_temperature", last_demand_at=T0
    )
    with patch.object(c.comfort_analyser, "verdicts", return_value={"living_room": hot}):
        await run_cycle(c)
    assert c.compensation.feedback_trim == 0
    assert c.feedback_blocked_reason
