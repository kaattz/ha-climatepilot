"""Select HA daily gas helpers without treating a midnight reset as a meter replacement."""

from datetime import timedelta
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from test_integration_setup import setup_entry
from test_panel_settings import GET, SAVE, Client

from custom_components.climatepilot.const import DOMAIN

pytest_plugins = ["test_integration_setup"]
GAS = {"device_class": "gas", "state_class": "total_increasing", "unit_of_measurement": "m³"}
TOTAL = "sensor.index_021"


async def helper(hass, name, *, source=TOTAL, cycle="daily", **extra):
    entry = ConfigEntry(
        domain="utility_meter",
        title="Index",
        data={},
        source="user",
        unique_id=None,
        version=1,
        minor_version=1,
        discovery_keys={},
        subentries_data={},
        options={"source": source, "cycle": cycle, "offset": 0, **extra},
    )
    with patch.object(ConfigEntries, "async_setup", return_value=True):
        await hass.config_entries.async_add(entry)
    entity = er.async_get(hass).async_get_or_create(
        "sensor", "utility_meter", name, config_entry=entry, suggested_object_id=name
    )
    midnight = dt_util.start_of_local_day()
    hass.states.async_set(entity.entity_id, "7.45", {**GAS, "last_reset": midnight.isoformat()})
    return entity.entity_id


async def test_only_meter_metadata_matters_and_selection_roundtrips(hass):
    registry = er.async_get(hass)
    source = registry.async_get_or_create("sensor", "esphome", "a", suggested_object_id="index_021")
    hass.states.async_set(TOTAL, "1918", GAS)
    daily = await helper(hass, "compteur_b", source=source.id)
    for cycle in ("weekly", "monthly", "yearly"):
        await helper(hass, cycle, cycle=cycle)
    for key, value in (
        ("tariffs", ["a", "b"]),
        ("delta_values", True),
        ("net_consumption", True),
        ("offset", 1),
        ("source", "sensor.absent"),
    ):
        await helper(hass, key, **{key: value})
    for name, attrs in (
        ("daily_gas_consumption", {"device_class": "water"}),
        ("gas_meter", {"state_class": "measurement"}),
        ("gas_consumption_today", {"state_class": "total"}),
        ("other", {"unit_of_measurement": "m³/h"}),
        ("water", {"device_class": None}),
    ):
        hass.states.async_set("sensor." + name, "12", {**GAS, **attrs})
    await helper(hass, "wrong_source", source="sensor.water")
    entry = await setup_entry(hass, gas_meter_entity=TOTAL)
    client = Client(hass)
    result = (await client.call(GET))["result"]
    assert result["gas_meters"] == {TOTAL: "total", daily: "daily"}
    assert result["settings"]["gas_meter_entity"] == TOTAL
    assert (await client.call(SAVE, **result))["result"] == result
    # A forged option list must never authorize a water sensor.
    bad = {
        **result,
        "gas_meters": {"sensor.water": "daily"},
        "settings": {"gas_meter_entity": "sensor.water"},
    }
    assert not (await client.call(SAVE, **bad))["success"]
    co = hass.data[DOMAIN][entry.entry_id]
    co.note_energy(co._now())
    hass.states.async_set(TOTAL, "1920", GAS)
    co.note_energy(co._now())
    assert co.energy_snapshot()["gas_this_month"] == 2
    saved = await client.call(
        SAVE,
        entry_id=entry.entry_id,
        revision=result["revision"],
        settings={"gas_meter_entity": daily},
    )
    assert saved["success"], saved
    assert entry.options["gas_meter_entity"] == daily
    assert "gas_meters" not in entry.options
    co = hass.data[DOMAIN][entry.entry_id]
    assert co.energy_snapshot()["gas_this_month"] == 2
    assert co.energy_snapshot()["gas_today"] == 7.45
    assert hass.states.get("sensor.cp_gas_today").state == "7.45"


async def test_daily_reading_with_cumulative_trend_and_permissions(hass):
    hass.states.async_set(TOTAL, "1200", GAS)
    daily = await helper(hass, "veinte")
    entry = await setup_entry(hass, gas_meter_entity=daily)
    await hass.async_block_till_done()
    co = hass.data[DOMAIN][entry.entry_id]
    now = co._now()
    co.note_energy(now)
    assert co.energy_snapshot()["gas_today"] == 7.45
    assert co.energy_monitor.snapshot_persist()["meter_entity"] == TOTAL
    assert co.advisor.frame(now)["gas"]["source"] == TOTAL

    def today(hidden=None):
        return co.advisor.report(
            now, set(co.zones), lambda entity: entity != hidden, can_advise=False
        )["days"][0]

    assert today()["gas"] == 7.45
    for denied in (daily, TOTAL):
        assert "gas" not in today(denied)
    with patch.object(co, "async_request_refresh") as refresh:
        hass.states.async_set(daily, "8", {**GAS, "last_reset": now.isoformat()})
        await hass.async_block_till_done()
        assert hass.states.get("sensor.cp_gas_today").state == "8.0"
        assert today()["gas"] == 8
        refresh.assert_not_called()
    for invalid in ("unknown", "unavailable", "-1", "nan", "inf"):
        hass.states.async_set(daily, invalid, {**GAS, "last_reset": now.isoformat()})
        await hass.async_block_till_done()
        assert co.energy_snapshot()["gas_today"] is None
        assert hass.states.get("sensor.cp_gas_today").state == "unknown"
        assert today()["gas"] is None
    # At midnight the helper may still hold yesterday's final value.
    midnight = dt_util.start_of_local_day().replace(day=15)
    co.energy_monitor.restore(None)
    co.note_energy(midnight - timedelta(minutes=1))
    hass.states.async_set(
        daily, "8", {**GAS, "last_reset": (midnight - timedelta(days=1)).isoformat()}
    )
    hass.states.async_set(TOTAL, "1201.5", GAS)
    with patch.object(co, "_now", return_value=midnight):
        co.note_energy(midnight)
        assert co.energy_snapshot()["gas_today"] is None
        hass.states.async_set(daily, "0", {**GAS, "last_reset": midnight.isoformat()})
        co.note_energy(midnight)
        snapshot = co.energy_snapshot()
        assert snapshot["gas_today"] == 0
        assert snapshot["gas_this_month"] == 1.5
        assert not snapshot["month_reset"]


async def test_repointed_helper_pauses_instead_of_mixing_two_counters(hass):
    other = "sensor.replacement"
    hass.states.async_set(TOTAL, "1200", GAS)
    hass.states.async_set(other, "8000", GAS)
    daily = await helper(hass, "a")
    entry = await setup_entry(hass, gas_meter_entity=daily)
    co = hass.data[DOMAIN][entry.entry_id]
    co.note_energy(co._now())
    item = er.async_get(hass).async_get(daily)
    utility = hass.config_entries.async_get_entry(item.config_entry_id)
    hass.config_entries.async_update_entry(utility, options={**utility.options, "source": other})
    hass.states.async_set(TOTAL, "1300", GAS)
    co.note_energy(co._now())
    assert co.energy_snapshot()["gas_this_month"] is None
    assert co.energy_snapshot()["gas_today"] is None
    assert co.advisor.frame(co._now())["gas"]["value"] is None
    assert co.energy_monitor.snapshot_persist()["last_gas_total"] == 1200
