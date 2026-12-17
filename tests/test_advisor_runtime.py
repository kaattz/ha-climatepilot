"""Exercise real HA state events and the permission boundary of the read-only panel."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.helpers import entity_registry as er
from homeassistant.util.file import WriteError
from test_integration_setup import BOILER, BURNER, LIVING, MASTER, OUTDOOR, options, setup_entry
from test_panel_settings import Client

from custom_components.climatepilot.const import DOMAIN

pytest_plugins = ["test_integration_setup"]
READ = "climatepilot/advisor/get"
WATER = "sensor.dhw_firing"
GAS = "sensor.meter"
VALVE = "binary_sensor.valve"
KNX_CLIMATE_ID = "11/4/4_12/3/4_12/3/4_None"
KNX_SENSOR_ID = "11/4/4"
CELSIUS = {"unit_of_measurement": "°C", "device_class": "temperature"}


async def _knx_source(hass, thermostat=MASTER, *, mismatch=None):
    """Register separate KNX objects without loading the KNX integration or a bus."""

    async def entry():
        item = ConfigEntry(
            domain="knx",
            title="KNX",
            data={},
            options={},
            source="user",
            unique_id=None,
            version=1,
            minor_version=1,
            discovery_keys={},
            subentries_data={},
        )

        with patch.object(ConfigEntries, "async_setup", return_value=True):
            await hass.config_entries.async_add(item)
        return item

    config = await entry()
    registry = er.async_get(hass)
    climate = registry.async_get_or_create(
        "climate",
        "generic_thermostat" if mismatch == "platform" else "knx",
        KNX_SENSOR_ID if mismatch == "format" else KNX_CLIMATE_ID,
        config_entry=config,
        suggested_object_id=thermostat.split(".")[1],
    )
    assert climate.entity_id == thermostat
    device_class = "humidity" if mismatch == "class" else "temperature"
    sensor = registry.async_get_or_create(
        "sensor",
        "knx",
        "12/3/4" if mismatch == "address" else KNX_SENSOR_ID,
        config_entry=await entry() if mismatch == "entry" else config,
        suggested_object_id="independent_probe",
        original_device_class=device_class,
        disabled_by=er.RegistryEntryDisabler.USER if mismatch == "disabled" else None,
    )
    hass.states.async_set(sensor.entity_id, "17.5", {**CELSIUS, "device_class": device_class})
    return sensor.entity_id


async def _system(hass):
    zones = options()["zones"]
    zones[0]["hvac_action_entity"] = VALVE
    hass.states.async_set(VALVE, "on")
    hass.states.async_set(WATER, "Standby")
    hass.states.async_set(GAS, "434", {"unit_of_measurement": "m³"})
    entry = await setup_entry(
        hass,
        zones=zones,
        gas_meter_entity=GAS,
        dhw_burner_state_entity=WATER,
        burner_confirmation={
            "boiler_entity": BOILER,
            "burner_state_entity": BURNER,
            "burner_circuit": "heating",
            "confirmed_at": (datetime.now(UTC) - timedelta(days=2)).isoformat(),
        },
    )
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


async def test_rapid_raw_changes_preserved_and_independent_of_control(hass):
    co = await _system(hass)
    runtime = co.advisor
    assert runtime.error is None
    observed = []
    original = runtime.summary.observe

    def track(now, frame):
        observed.append(frame)
        original(now, frame)

    with (
        patch.object(runtime.summary, "observe", side_effect=track),
        patch.object(co, "_async_run_cycle", wraps=co._async_run_cycle) as cycle,
    ):
        hass.states.async_set(WATER, "Burning")
        hass.states.async_set(GAS, "435", {"unit_of_measurement": "m³"})
        hass.states.async_set(WATER, "Error")
        await hass.async_block_till_done()
        cycle.assert_not_called()
        assert [f["dhw"]["state"] for f in observed][:3] == ["Burning", "Burning", "Error"]
        assert [f["gas"]["value"] for f in observed][:3] == [434, 435, 435]
        assert observed[0]["heating"]["confirmed"] is True
        assert observed[0]["dhw"]["confirmed"] is True
        hass.states.async_set(VALVE, "unknown")
        hass.states.async_set(VALVE, "on")
        await hass.async_block_till_done()
        assert [f["rooms"]["living_room"]["request"] for f in observed[3:5]] == [None, True]
    assert "advisor" not in co._state_payload()


async def test_same_value_reports_do_not_move_the_original_ignition(hass):
    co = await _system(hass)
    start = co._now().replace(hour=12) + timedelta(days=1)
    for i, state in enumerate(("Standby", "Burning", "Burning", "Standby")):
        for entity in (WATER, BURNER):
            hass.states.async_set(entity, state, timestamp=start.timestamp() + i)
    await hass.async_block_till_done()
    day = co.advisor.summary.days[start.date().isoformat()]
    assert day["dhw"]["burn"] == 2
    assert day["cycles"] == 1 and day["duration"] == 2


async def test_same_value_midnight_gas_report_after_audit_still_sets_boundary(hass):
    co = await _system(hass)
    midnight = co._now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    attrs = {"unit_of_measurement": "m³"}
    hass.states.async_set(GAS, "100", attrs, timestamp=midnight.timestamp() - 60)
    await hass.async_block_till_done()
    with patch.object(co, "_now", return_value=midnight):
        co.advisor.recheck()
    hass.states.async_set(GAS, "100", attrs, timestamp=midnight.timestamp())
    hass.states.async_set(GAS, "101", attrs, timestamp=midnight.timestamp() + 120)
    await hass.async_block_till_done()
    report = co.advisor.report(
        midnight + timedelta(minutes=2), set(co.zones), lambda _: True, can_advise=False
    )
    assert report["days"][0]["gas"] == 1


async def test_heating_chart_and_timeline_require_an_observed_start_after_confirmation(hass):
    co = await _system(hass)
    since = co._now().replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=1)
    co.advisor.since = since
    client = Client(hass)

    async def read(offset, state):
        at = since + timedelta(minutes=offset)
        with patch.object(co, "_now", return_value=at):
            hass.states.async_set(BURNER, state, timestamp=at.timestamp())
            await hass.async_block_till_done()
            return hass.states.get("sensor.cp_last_burn_duration").attributes

    await read(-3, "Standby")
    await read(-2, "Burning")
    assert not (await read(1, "Burning")).get("heating_started_at")
    await read(2, "Standby")
    timeline = (await client.call(READ))["result"]["timeline"]
    events = [e for e in timeline if e["category"] == "burner"]
    assert events and all(e["summary"] == "燃烧状态已变化" for e in events)

    active = await read(3, "Burning")
    start = since + timedelta(minutes=3)
    assert datetime.fromisoformat(active["heating_started_at"]) == start
    assert datetime.fromisoformat(active["heating_valid_until"]) == start + timedelta(minutes=30)
    assert not (await read(4, "Standby")).get("heating_started_at")
    timeline = (await client.call(READ))["result"]["timeline"]
    events = [e for e in timeline if e["category"] == "burner"]
    assert "采暖熄火" in events[0]["summary"] and events[1]["summary"] == "采暖点火"
    await read(5, "Burning")
    assert not (await read(6, "Error")).get("heating_started_at")
    assert not (await read(7, "Burning")).get("heating_started_at")


async def test_late_heating_fault_does_not_replace_the_newer_standby(hass):
    co = await _system(hass)
    runtime = co.advisor
    start = co._now().replace(hour=12) + timedelta(days=1)
    for offset, state in [(0, "Standby"), (10, "Burning"), (100, "Standby"), (50, "Error")]:
        hass.states.async_set(BURNER, state, timestamp=start.timestamp() + offset)
    await hass.async_block_till_done()
    at = start + timedelta(seconds=101)
    with patch.object(co, "_now", return_value=at):
        runtime.recheck()
    assert runtime.frame(at)["heating"]["state"] == "Standby"
    report = runtime.report(at, set(co.zones), lambda _: True, can_advise=False)
    assert report["days"][0]["short"] is None


async def test_real_store_write_failure_withdraws_history_until_next_success(hass):
    co = await _system(hass)
    journal = co.advisor.journal
    with patch.object(journal.store, "_async_write_data", side_effect=WriteError("disk full")):
        co.advisor.persist()
        await journal.worker
        failed = (await Client(hass).call(READ))["result"]
        assert "保存失败" in (failed["error"] or "")
        assert not failed["days"] and failed["rooms"]
    co.advisor.persist()
    await journal.worker
    recovered = (await Client(hass).call(READ))["result"]
    assert recovered["error"] is None and recovered["days"]


async def test_actual_readback_units_missing_data_and_config_identity(hass):
    co = await _system(hass)
    runtime = co.advisor
    attrs = {"temperature": 68, "current_temperature": 65.3, "temperature_unit": "°F"}
    hass.states.async_set(LIVING, "heat", attrs)
    hass.states.async_set(OUTDOOR, "32", {"unit_of_measurement": "°F"})
    await hass.async_block_till_done()
    current = runtime.frame(co._now())
    room = current["rooms"]["living_room"]
    assert room["current"] == 18.5 and room["target"] == 20
    assert current["outdoor"] == 0
    assert current["can_lower"] is False
    assert room["request_source"] == VALVE
    co.zones["living_room"].name = "改了名字"
    assert runtime.frame(co._now())["control"] == current["control"]
    hass.states.async_set(LIVING, "heat", {"current_temperature": 19})
    hass.states.async_set(MASTER, "heat", {"temperature": 20, "temperature_unit": "?"})
    await hass.async_block_till_done()
    fresh = runtime.frame(co._now())
    assert fresh["rooms"]["living_room"]["target"] is None
    assert fresh["rooms"]["master_bedroom"]["target"] is None
    view = (await Client(hass).call(READ))["result"]
    assert "实际设定" in view["rooms"]["living_room"]["advice"]
    assert "温标" in view["rooms"]["master_bedroom"]["advice"]
    late = runtime.frame(co._now() + timedelta(days=1))
    assert late["rooms"]["living_room"]["current"] is None
    assert late["rooms"]["living_room"]["request"] is None
    expired = runtime.report(
        co._now() + timedelta(days=1), set(co.zones), lambda _: True, can_advise=False
    )
    assert "过期" in expired["rooms"]["living_room"]["advice"]
    last = expired["rooms"]["living_room"]["last_reading"]
    assert last["current"] == 19 and last["target"] is None
    assert "last_reading" not in expired["rooms"]["master_bedroom"]


@pytest.mark.parametrize(
    "mismatch", ["platform", "format", "address", "entry", "class", "disabled"]
)
async def test_knx_unmatched_sensor_preserves_thermostat_reading_and_deadline(hass, mismatch):
    sensor = await _knx_source(hass, mismatch=mismatch)
    co = await _system(hass)
    now = co._now()
    room = co.advisor.frame(now)["rooms"]["master_bedroom"]
    assert room.get("current_source") != sensor
    assert room["current"] == 20.5
    expired = co.advisor.frame(now + timedelta(hours=1))["rooms"]["master_bedroom"]
    assert expired["current"] is expired["target"] is expired["on"] is expired["request"] is None


async def test_knx_same_value_reports_refresh_only_the_independent_temperature(hass):
    sensor = await _knx_source(hass)
    co = await _system(hass)
    start = (co._now() + timedelta(days=1)).replace(hour=12, microsecond=0)
    runtime = co.advisor

    def read(at):
        return runtime.report(at, set(co.zones), lambda _: True, can_advise=False)["rooms"][
            "master_bedroom"
        ]

    with (
        patch.object(co, "_now", return_value=start),
        patch.object(co, "_async_run_cycle", wraps=co._async_run_cycle) as cycle,
    ):
        hass.states.async_set(sensor, "17.5", CELSIUS, timestamp=start.timestamp())
        await hass.async_block_till_done()
        cycle.assert_not_called()

    expires = start + timedelta(minutes=30)
    frame = runtime.frame(start)["rooms"]["master_bedroom"]
    assert frame["current_source"] == sensor and frame["current_until"] == expires
    assert frame["until"] is frame["request_until"] is None
    fresh = read(expires - timedelta(seconds=1))
    assert fresh["on"] is fresh["request"] is True
    assert fresh["target"] == 19 and fresh["current"] == 17.5
    assert fresh["status"] == "cold" and fresh["current_source"] == sensor
    with patch.object(co, "_now", return_value=expires - timedelta(minutes=1)):
        runtime.recheck()
    stale = read(expires)
    assert stale["on"] is stale["request"] is True and stale["target"] == 19
    assert stale["current"] is None and stale["status"] == "unknown"
    last = stale["last_reading"]
    assert last["current"] == 17.5 and last.get("target") is None
    assert datetime.fromisoformat(last["reported_at"]) == start
    later = expires + timedelta(seconds=5)
    with patch.object(co, "_now", return_value=later):
        hass.states.async_set(sensor, "17.5", CELSIUS, timestamp=later.timestamp())
        await hass.async_block_till_done()
    resumed = read(later)
    assert resumed["current"] == 17.5 and resumed["status"] == "cold"
    assert "last_reading" not in resumed


async def test_knx_external_request_expires_independently_and_does_not_block_comfort(hass):
    sensor = await _knx_source(hass, LIVING)
    co = await _system(hass)
    at = (co._now() + timedelta(days=1)).replace(hour=12, microsecond=0)
    with patch.object(co, "_now", return_value=at):
        hass.states.async_set(
            sensor, "62.6", {**CELSIUS, "unit_of_measurement": "°F"}, timestamp=at.timestamp()
        )
        await hass.async_block_till_done()
        room = (await Client(hass).call(READ))["result"]["rooms"]["living_room"]
        assert room["current"] == 17 and room["target"] == 19
        assert room["status"] == "cold" and room["request"] is None
        assert co.advisor.frame(at)["rooms"]["living_room"]["request_until"] < at


async def test_knx_independent_sources_do_not_replace_missing_fields(hass):
    sensor = await _knx_source(hass)
    co = await _system(hass)
    co._started_at -= timedelta(hours=1)
    co.zones["master_bedroom"].mode = "manual"  # Avoid the daily 06:00 transition window.
    client = Client(hass)

    async def room():
        await hass.async_block_till_done()
        return (await client.call(READ))["result"]["rooms"]["master_bedroom"]

    for value, unit in [("unavailable", "°C"), ("invalid", "°C"), ("17.5", "?")]:
        hass.states.async_set(sensor, value, {**CELSIUS, "unit_of_measurement": unit})
        missing = await room()
        assert missing["current"] is None and missing["status"] == "unknown"
        assert missing["on"] is missing["request"] is True and missing["target"] == 19
    with patch.object(co.zones["master_bedroom"], "pending_command", MagicMock()):
        hass.states.async_set(sensor, "17.5", CELSIUS)
        pending = await room()
        assert pending["status"] == "pending" and pending["target"] is None
        assert pending["current"] == 17.5 and pending["request"] is True
    hass.states.async_set(MASTER, "heat", {"temperature": 19})
    unknown = await room()
    assert unknown["request"] is None and unknown["status"] == "cold"
    hass.states.async_set(MASTER, "heat", {"hvac_action": "idle"})
    unset = await room()
    assert unset["target"] is None and unset["current"] == 17.5
    assert unset["request"] is False and unset["status"] == "pending"
    hass.states.async_set(MASTER, "unavailable")
    offline = await room()
    assert offline["current"] == 17.5 and offline["on"] is offline["request"] is None
    assert offline["target"] is None and offline["status"] == "unknown"
    hass.states.async_set(MASTER, "off", {"temperature": 19, "hvac_action": "heating"})
    off = await room()
    assert off["on"] is off["request"] is False and off["status"] == "off"


async def test_knx_sensor_rebinding_replaces_listener_and_excludes_mixed_history(hass):
    sensor = await _knx_source(hass)
    co = await _system(hass)
    replacement = "sensor.reassigned_probe"
    er.async_get(hass).async_update_entity(sensor, new_entity_id=replacement)
    hass.states.async_set(replacement, "21.25", CELSIUS)
    co.advisor.recheck()
    hass.states.async_set(replacement, "21.5", CELSIUS)
    hass.states.async_set(sensor, "29", CELSIUS)
    await hass.async_block_till_done()
    view = (await Client(hass).call(READ))["result"]
    room = view["rooms"]["master_bedroom"]
    assert room["current_source"] == replacement and room["current"] == 21.5
    assert "master_bedroom" not in view["days"][0]["rooms"]


async def test_knx_sensor_revocation_hides_live_expired_and_historical_values(hass):
    sensor = await _knx_source(hass)
    co = await _system(hass)
    user = Client(hass, admin=False)
    allowed = (await user.call(READ))["result"]
    room = allowed["rooms"]["master_bedroom"]
    assert room["current_source"] == sensor and room["current"] == 17.5
    assert "master_bedroom" in allowed["days"][0]["rooms"]
    user.connection.user.permissions = SimpleNamespace(
        check_entity=lambda entity, _: entity != sensor
    )
    for at in (co._now(), co._now() + timedelta(hours=1)):
        with patch.object(co, "_now", return_value=at):
            restricted = (await user.call(READ))["result"]
        details = restricted["rooms"].get("master_bedroom", {})
        assert (
            not {"current", "current_source", "last_reading", "status", "advice"} & details.keys()
        )
        assert all("master_bedroom" not in day["rooms"] for day in restricted["days"])
        assert sensor not in json.dumps(restricted)


async def test_expired_readings_are_display_only_until_same_value_report(hass):
    co = await _system(hass)
    runtime = co.advisor
    start = (co._now() + timedelta(days=1)).replace(hour=12, microsecond=0)
    attrs = {"temperature": 68, "current_temperature": 65.3, "temperature_unit": "°F"}
    hass.states.async_set(LIVING, "heat", attrs, timestamp=start.timestamp())
    hass.states.async_set(VALVE, "on", timestamp=start.timestamp())
    await hass.async_block_till_done()

    def read(at, denied=None):
        return runtime.report(at, set(co.zones), lambda src: src != denied, can_advise=False)

    expires = start + timedelta(minutes=30)
    fresh = read(expires - timedelta(seconds=1))["rooms"]["living_room"]
    assert fresh["target"] == 20 and fresh["current"] == 18.5 and fresh["request"] is True
    assert "last_reading" not in fresh
    expired = read(expires)
    room = expired["rooms"]["living_room"]
    assert room["status"] == "unknown"
    assert room["target"] is room["current"] is room["request"] is room["on"] is None
    last = room["last_reading"]
    assert datetime.fromisoformat(last["reported_at"]) == start
    assert last["target"] == 20 and last["current"] == 18.5
    assert expired["items"][0]["code"] == "readback"
    for entity in (LIVING, VALVE):
        assert "living_room" not in read(expires, entity)["rooms"]

    later = expires + timedelta(minutes=5)
    with patch.object(co, "_now", return_value=later):
        runtime.recheck()
        runtime.recheck()
    checked = read(later)
    assert checked["rooms"]["living_room"] == room
    assert (
        checked["days"][0]["rooms"]["living_room"]["seconds"]
        == (expired["days"][0]["rooms"]["living_room"]["seconds"])
    )
    assert "last_reading" not in runtime.frame(later)["rooms"]["living_room"]
    hass.states.async_set(LIVING, "heat", attrs, timestamp=later.timestamp())
    await hass.async_block_till_done()
    resumed = read(later)["rooms"]["living_room"]
    assert resumed["target"] == 20 and resumed["current"] == 18.5
    assert "last_reading" not in resumed and resumed["request"] is None


async def test_expired_readings_skip_pending_targets_and_unavailable_sources(hass):
    co = await _system(hass)
    attrs = {"temperature": 21, "current_temperature": 18}
    hass.states.async_set(LIVING, "off", attrs)
    hass.states.async_set(MASTER, "unavailable", attrs)
    await hass.async_block_till_done()
    at = co._now() + timedelta(hours=1)
    with patch.object(co, "_now", return_value=at):
        client = Client(hass)
        rooms = (await client.call(READ))["result"]["rooms"]
        assert rooms["living_room"]["last_reading"]["target"] == 21
        assert "last_reading" not in rooms["master_bedroom"]
        with patch.object(co.zones["living_room"], "pending_command", MagicMock()):
            last = (await client.call(READ))["result"]["rooms"]["living_room"]["last_reading"]
            assert last["target"] is None and last["current"] == 18


async def test_websocket_rechecks_user_filters_before_sending_and_leaves_switch_live(hass):
    co = await _system(hass)
    co._record_event(
        co._now(),
        "manual_override",
        "主卧地暖 · 手动设为 21℃",
        {"zone_id": "master_bedroom", "target": 21},
    )
    co._heating.error = "未确认开关状态 · 主卧地暖"
    admin = Client(hass)
    user = Client(hass, admin=False)
    denied = {MASTER}
    user.connection.user.permissions = SimpleNamespace(
        check_entity=lambda entity, _: entity not in denied
    )
    response = await user.call(READ)
    assert response["success"], response
    data = response["result"]
    assert set(data["rooms"]) == {"living_room"}
    assert data["switch_error"] is None
    assert data["combinations"] is None
    assert data["rooms"]["living_room"]["target"] == 19
    assert data["rooms"]["living_room"]["plan"] == 22
    assert len(data["days"]) == 8
    assert "master_bedroom" not in json.dumps(data)
    assert "主卧" not in json.dumps(data, ensure_ascii=False)
    denied.update({LIVING, WATER, GAS})
    redacted = (await user.call(READ))["result"]
    assert not redacted["rooms"]
    assert all("dhw" not in day and "gas" not in day for day in redacted["days"])
    assert not (await admin.call(READ, entry_id="stale"))["success"]
    data = (await admin.call(READ))["result"]
    assert "主卧" in data["timeline"][0]["summary"]
    assert set(data["rooms"]) == {"living_room", "master_bedroom"}
    assert data["combinations"] is not None
    assert data["heating_since"]
    with patch.object(co.advisor, "report", side_effect=RuntimeError("analysis down")):
        view = (await admin.call(READ))["result"]
        assert view["error"] and view["items"] == []
        assert "主卧" in view["switch_error"]
        assert view["switch_revision"] == co.heating_controls["revision"]
        assert view["rooms"]["living_room"]["name"] == "客厅地暖"


async def test_shared_timeline_never_carries_private_details(hass):
    co = await _system(hass)
    events = []
    unsub = hass.bus.async_listen("climatepilot_decision", lambda event: events.append(event.data))
    try:
        co._record_event(
            co._now(),
            "manual_override",
            "主卧地暖 · 21℃",
            {"zone_id": "master_bedroom", "target": 21},
        )
        co._record_event(
            co._now(), "system_target", "全屋目标 20℃", {"targets": {"master_bedroom": 20}}
        )
        co._record_event(co._now(), "heat_state", "主卧地暖正在要热", {"new_state": "heating"})
        await hass.async_block_till_done()
        assert len(events) == 3
        for output in [events, list(co.public_timeline)]:
            encoded = json.dumps(output, ensure_ascii=False)
            assert "主卧" not in encoded and "master_bedroom" not in encoded
            assert "target" not in output[-3] and "targets" not in output[-2]
        assert "主卧" in co.timeline[-1]["summary"]
    finally:
        unsub()


async def test_rebinding_cannot_expose_restored_named_history_or_stale_comfort(hass):
    co = await _system(hass)
    entry = co.entry
    before = (await Client(hass).call(READ))["result"]
    assert before["rooms"]["living_room"]["legacy_comfort"]
    assert before["combinations"] is not None
    await co.async_flush_for_reload()
    replacement = "climate.new_living_room"
    hass.states.async_set(replacement, "heat", {"temperature": 18, "current_temperature": 18})
    zones = [dict(z) for z in entry.options["zones"]]
    zones[0]["entity_id"] = replacement
    hass.config_entries.async_update_entry(entry, options={**entry.options, "zones": zones})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    client = Client(hass, admin=False)
    client.connection.user.permissions = SimpleNamespace(
        check_entity=lambda entity, _: entity != LIVING
    )
    after = (await client.call(READ))["result"]
    assert after["advisor_revision"] != before["advisor_revision"]
    assert after["rooms"]["living_room"]["target"] == 18
    assert not after["rooms"]["living_room"]["legacy_comfort"]
    assert after["combinations"] is None
    assert not after["combination_coverage_complete"]
    assert "living_room" not in after["days"][0]["rooms"]


async def test_control_archive_owns_binding_history_when_advisor_misses_a_rebind(hass):
    co = await _system(hass)
    entry = co.entry
    replacement = "climate.new_living_room"
    hass.states.async_set(replacement, "heat", {"temperature": 18, "current_temperature": 27})

    async def rebind(current, entity):
        assert await current.async_flush_for_reload()
        zones = [dict(z) for z in entry.options["zones"]]
        zones[0]["entity_id"] = entity
        hass.config_entries.async_update_entry(entry, options={**entry.options, "zones": zones})
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        return hass.data[DOMAIN][entry.entry_id]

    # B saved its observations only to the control archive. A's independent
    # journal cannot establish the origin of the restored 24 h readings.
    with patch("custom_components.climatepilot.advisor_store.AdvisorStore.save"):
        second = await rebind(co, replacement)
        second.comfort_analyser.note(
            "living_room", current=27, target=18, demanding=True, now=second._now()
        )
        last = await rebind(second, LIVING)
    assert last.comfort["living_room"].max_over >= 9
    assert not last.comfort_source_trusted("living_room")
    assert last.comfort_source_trusted("master_bedroom")
    assert not last.named_combinations_trusted
    client = Client(hass, admin=False)
    client.connection.user.permissions = SimpleNamespace(
        check_entity=lambda entity, _: entity != replacement
    )
    hidden = (await client.call(READ))["result"]
    assert not hidden["rooms"]["living_room"]["legacy_comfort"]
    assert hidden["combinations"] is None
    again = await rebind(last, LIVING)
    assert not again.comfort_source_trusted("living_room")
    later = again._now() + timedelta(hours=25)
    with patch.object(again, "_now", return_value=later):
        assert not again.comfort_source_trusted("living_room")  # cached report still contains B
        await again._async_run_cycle()
        assert again.comfort_source_trusted("living_room")
        assert again.named_combinations_trusted
        assert again.comfort["living_room"].max_over < 9
        # The legacy tracker may keep the same active IDs across a source change.
        # Its unbounded current run must not identify activity before this binding.
        again.combinations = replace(again.combinations, current_seconds=27 * 3600)
        report = (await client.call(READ))["result"]
        assert report["combinations"]["current_seconds"] <= 25 * 3600 + 1
        assert again.combinations.current_seconds == 27 * 3600


async def test_shutdown_drains_storage_and_isolates_previous_generation(hass):
    co = await _system(hass)
    runtime = co.advisor
    revision = co.advisor_revision
    runtime.persist()
    await hass.async_block_till_done()
    assert await runtime.journal.load()
    with patch.object(runtime.summary, "observe", side_effect=RuntimeError("broken observation")):
        await co._async_run_cycle()
        await hass.async_block_till_done()
        assert runtime.error
    assert await hass.config_entries.async_reload(co.system_id)
    await hass.async_block_till_done()
    new = hass.data[DOMAIN][co.system_id]
    assert new.advisor_revision != revision
    assert new.advisor.error is None
    runtime.summary.observe = MagicMock()
    runtime.recheck()
    runtime.summary.observe.assert_not_called()


async def test_failed_observation_breaks_open_burn_and_room_continuity(hass):
    co = await _system(hass)
    runtime = co.advisor
    now = co._now()
    frame = runtime.frame(now)
    frame["heating"]["state"] = "Standby"
    with patch.object(runtime, "frame", return_value=frame) as read:
        runtime._sample(now)
        frame["heating"]["state"] = "Burning"
        runtime._sample(now + timedelta(seconds=1))
        assert runtime.summary.project(now + timedelta(seconds=2)).cycle
        read.side_effect = ValueError("missed observation")
        runtime._sample(now + timedelta(seconds=3))
        assert runtime.error
        read.side_effect = None
        frame["heating"]["state"] = "Standby"
        resumed = now + timedelta(minutes=1)
        runtime._sample(resumed)
        assert not runtime.error
        view = runtime.summary.project(resumed)
        row = view.days[resumed.date().isoformat()]
        assert row["cycles"] == 0
        assert view.coverage_since in (None, resumed.timestamp())


async def test_curve_evidence_tracks_device_capabilities(hass):
    co = await _system(hass)
    now = co._now()
    before = co.advisor.frame(now)["control"]
    caps = co.state_machine.capabilities
    for key, value in (("target_step", 2.5), ("min_temp", 31.5), ("max_temp", 57.5)):
        co.state_machine.update_capabilities(replace(caps, **{key: value}))
        assert co.advisor.frame(now)["control"] != before
    co.state_machine.update_capabilities(caps)
    assert co.advisor.frame(now)["control"] == before
