"""Regression tests for missing KNX target feedback on Home Assistant startup."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from test_coordinator_smoke import (
    LIVING,
    MASTER,
    T0,
    calls_to,
    full_options,
    install_entities,
    make_entry,
    run_cycle,
)
from test_coordinator_smoke import hass as hass

from custom_components.climatepilot import knx_startup
from custom_components.climatepilot.coordinator import ClimatePilotCoordinator
from custom_components.climatepilot.sensor import EffectiveSetpointSensor


def reading(hass, entity=LIVING, *, state="heat", temperature=None):
    attrs = dict(hass.states.get(entity).attributes)
    hass.states.async_set(entity, state, {**attrs, "temperature": temperature})


def registration(uid="11/4/4_12/3/4_12/5/4_None"):
    return SimpleNamespace(platform="knx", unique_id=uid, config_entry_id="bus", disabled_by=None)


@pytest.fixture
def rooms(hass):
    install_entities(hass)
    reading(hass)
    records = {LIVING: registration(), MASTER: registration("11/4/1_12/3/1_12/5/1_None")}
    hass.data[er.DATA_REGISTRY] = SimpleNamespace(
        async_get=records.get, async_get_entity_id=lambda *_: None
    )
    return records


def coordinator(hass, grace=120):
    options = full_options(control_mode="coordinate", startup_grace=grace)
    co = ClimatePilotCoordinator(hass, make_entry(options))
    co._start_advisor = MagicMock()
    co.async_request_refresh = AsyncMock()
    return co


async def start(hass, co):
    await run_cycle(co, dt_util.now())
    co.async_setup_listeners()
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()


async def shutdown(co):
    if pending := co.async_shutdown_listeners():
        await pending


@pytest.fixture
def delays(monkeypatch):
    waits = []

    async def advance(seconds):
        waits.append(seconds)
        await asyncio.sleep(0)

    monkeypatch.setattr(knx_startup, "sleep", advance)
    return waits


async def finish(co):
    if co._knx_read_task is not None:
        async with asyncio.timeout(2):
            await co._knx_read_task
    await co.hass.async_block_till_done()


@pytest.mark.parametrize("core_state", [CoreState.not_running, CoreState.running])
async def test_missing_target_never_writes_schedule_to_get_feedback(hass, rooms, core_state):
    # Settings reload creates a fresh coordinator while HA is already running.
    hass.set_state(core_state)
    co = coordinator(hass, grace=0)
    await run_cycle(co, dt_util.now())
    assert co.zones["living_room"].actual_setpoint is None
    assert calls_to(hass, "climate") == [
        ("set_temperature", {"entity_id": MASTER, "temperature": 22.0})
    ]
    reading(hass, temperature=20)
    await run_cycle(co, dt_util.now())
    assert calls_to(hass, "climate")[-1] == (
        "set_temperature",
        {"entity_id": LIVING, "temperature": 22.0},
    )


async def test_missing_fixed_target_cannot_influence_comfort_or_boiler_feedback(hass, rooms):
    options = full_options(
        control_mode="coordinate",
        startup_grace=0,
        verify_set_hvac_mode_heating_only=True,
        verify_set_temperature_is_supply=True,
        verify_min_flow_hydraulics=True,
        weather_feedback_enabled=True,
    )
    options["zones"] = options["zones"][:1]
    attrs = dict(hass.states.get(LIVING).attributes)
    hass.states.async_set(LIVING, "heat", {**attrs, "current_temperature": 18})
    co = ClimatePilotCoordinator(hass, make_entry(options))
    co._started_at = T0
    co._now = lambda: T0
    await run_cycle(co, T0)
    burner = {"state_known": True, "burning": True, "kind": "heating"}
    for minute in range(5, 71, 5):
        now = T0 + timedelta(minutes=minute)
        co._update_comfort(now)
    assert co._zone_demands_heat(co.zones["living_room"])
    assert co._feedback_window(now, burner) == (0, 0, "等待可用于微调的供暖请求")
    assert co.comfort["living_room"].samples == 0
    sensor = EffectiveSetpointSensor(co, "living_room")
    assert sensor.native_value is None
    assert "设定回读" in sensor.extra_state_attributes["summary"]
    assert co.setpoint_source("living_room") is None


async def test_startup_reads_only_status_then_accepts_real_target(hass, rooms, delays):
    calls = []

    async def read(call):
        calls.append(dict(call.data))
        reading(hass, temperature=22)

    hass.services.async_register("knx", "read", read)
    co = coordinator(hass)
    try:
        await start(hass, co)
        await finish(co)
        await run_cycle(co, dt_util.now())
        zone = co.zones["living_room"]
        assert calls == [{"address": "12/3/4"}]
        assert zone.actual_setpoint == 22 and zone.manual_override is None
        assert not calls_to(hass, "climate")
        reading(hass, temperature=21)
        await hass.async_block_till_done()
        await run_cycle(co, dt_util.now())
        assert zone.manual_override.value == 21
    finally:
        await shutdown(co)


@pytest.mark.parametrize("outcome", ["no_reply", "not_ready", "no_service", "timeout"])
async def test_bounded_failure_and_late_recovery(hass, rooms, delays, caplog, outcome):
    calls = []

    async def read(call):
        calls.append((sum(delays), dict(call.data)))
        if outcome == "not_ready":
            raise HomeAssistantError("KNX not loaded yet")
        if outcome == "timeout":
            raise TimeoutError

    if outcome != "no_service":
        hass.services.async_register("knx", "read", read)
    reading(hass, MASTER, temperature=22)
    co = coordinator(hass, grace=0)
    try:
        await start(hass, co)
        await finish(co)
        times = [] if outcome == "no_service" else [15, 45, 90]
        assert calls == [(second, {"address": "12/3/4"}) for second in times]
        assert "target still missing" in caplog.text
        await run_cycle(co, dt_util.now())
        zone = co.zones["living_room"]
        assert zone.actual_setpoint is None and zone.pending_command is None
        reading(hass, temperature=22)
        await hass.async_block_till_done()
        await run_cycle(co, dt_util.now())
        assert zone.actual_setpoint == 22 and zone.manual_override is None
        assert not calls_to(hass, "climate")
    finally:
        await shutdown(co)


@pytest.mark.parametrize(
    "case",
    [
        "ready",
        "hot_reload",
        "off",
        "unavailable",
        "non_knx",
        "disabled",
        "ui",
        "no_state",
        "out_of_range",
        "broadcast",
        "new_entry",
        "changed_group",
        "removed",
        "spontaneous",
        "stop",
    ],
)
async def test_never_probe_an_ineligible_or_changed_room(hass, rooms, delays, case):
    if case == "ready":
        reading(hass, temperature=22)
    elif case == "hot_reload":
        hass.set_state(CoreState.running)
    elif case in ("off", "unavailable"):
        reading(hass, state=case)
    elif case == "non_knx":
        rooms[LIVING].platform = "other"
    elif case == "disabled":
        rooms[LIVING].disabled_by = "user"
    elif case in ("ui", "no_state", "out_of_range", "broadcast"):
        rooms[LIVING].unique_id = {
            "ui": "opaque-id",
            "no_state": "11/4/4_None_12/3/4_None",
            "out_of_range": "11/4/4_12/8/4_12/3/4_None",
            "broadcast": "11/4/4_0/0/0_12/3/4_None",
        }[case]

    calls = []

    async def read(call):
        calls.append(dict(call.data))

    hass.services.async_register("knx", "read", read)
    co = coordinator(hass)
    try:
        await run_cycle(co, dt_util.now())
        co.async_setup_listeners()
        assert not calls
        if case != "hot_reload":
            hass.set_state(CoreState.running)
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        if case == "new_entry":
            rooms[LIVING].config_entry_id = "other"
        elif case == "changed_group":
            rooms[LIVING].unique_id = "11/4/4_12/3/6_12/5/4_None"
        elif case == "removed":
            co.entry.options["zones"] = co.entry.options["zones"][1:]
            await co.async_reconfigure()
        elif case == "spontaneous":
            reading(hass, temperature=22)
        elif case == "stop":
            hass.set_state(CoreState.stopping)
        await finish(co)
        assert not calls and not calls_to(hass, "climate")
    finally:
        if case == "stop":
            hass.set_state(CoreState.running)
        await shutdown(co)


async def test_offline_attribute_is_not_a_first_readback(hass, rooms, delays):
    reading(hass, state="unavailable", temperature=24)
    reading(hass, MASTER)
    rooms[MASTER].unique_id = "11/4/1_12/3/4_None_12/7/1"
    calls = []

    async def read(call):
        calls.append((sum(delays), call.data["address"]))
        if len(calls) == 1:
            reading(hass, MASTER, temperature=22)
            reading(hass)
        else:
            reading(hass, temperature=22)

    hass.services.async_register("knx", "read", read)
    co = coordinator(hass)
    try:
        await start(hass, co)
        await finish(co)
        assert calls == [(15, "12/3/4"), (45, "12/3/4")]
        assert not calls_to(hass, "climate")
    finally:
        await shutdown(co)


async def test_same_group_read_once_per_round_until_reply(hass, rooms, delays):
    reading(hass, MASTER)
    rooms[MASTER].unique_id = "11/4/1_12/3/4_None_12/7/1"
    calls = []

    async def read(call):
        calls.append((sum(delays), call.data["address"]))
        if len(calls) == 2:
            reading(hass, temperature=22)
            reading(hass, MASTER, temperature=21)

    hass.services.async_register("knx", "read", read)
    co = coordinator(hass)
    try:
        await start(hass, co)
        await finish(co)
        assert calls == [(15, "12/3/4"), (45, "12/3/4")]
        assert not calls_to(hass, "climate")
    finally:
        await shutdown(co)


async def test_unload_cancels_in_flight_read_and_remaining_attempts(hass, rooms, delays):
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def read(call):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    hass.services.async_register("knx", "read", read)
    co = coordinator(hass)
    await start(hass, co)
    async with asyncio.timeout(2):
        await entered.wait()
        await shutdown(co)
    assert cancelled.is_set() and delays == [15]
    assert not calls_to(hass, "climate")
