"""Companion heating is opt-in and follows the actual room and sensor bindings."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from homeassistant.core import State

from custom_components.climatepilot.settings_schema import apply_settings, export_settings

SYNC = {"mode": "sync", "zone_id": "hall", "trigger_ids": ["single"], "sun_guard": False}
SMART = {**SYNC, "mode": "smart"}
SIGNALS = {"burner_state_entity": "sensor.ch", "dhw_burner_state_entity": "sensor.dhw"}


@pytest.fixture
def hass():
    states = {
        entity: State(entity, "heat")
        for entity in ("climate.boiler", "climate.lr", "climate.bed", "climate.other")
    }
    states.update({entity: State(entity, "Standby") for entity in SIGNALS.values()})
    states["sensor.lux"] = State("sensor.lux", "2000", {"unit_of_measurement": "lx"})
    return SimpleNamespace(states=states)


@pytest.fixture
def config():
    return {
        "boiler_entity": "climate.boiler",
        "zones": [
            {"zone_id": "hall", "name": "同名", "entity_id": "climate.lr", "max_temp": 23.0},
            {"zone_id": "single", "name": "同名", "entity_id": "climate.bed"},
        ],
        "weather_curve": {"supply_design": 46, "future_field": 10},
        "aux_load": {"enabled": True},
        "daytime": {"mode": "off", "weak_minutes": 50},
    }


def test_legacy_settings_have_independent_defaults_and_unchanged_roundtrip(hass, config):
    settings = export_settings(hass, config)
    assert settings["companion"] == {
        "mode": "off",
        "zone_id": None,
        "trigger_ids": [],
        "sun_guard": True,
        "cap": 22,
        "window_minutes": 60,
        "burn_minutes": 8,
        "max_minutes": 60,
        "cooldown_minutes": 30,
    }
    assert apply_settings(hass, config, settings) == config
    settings["companion"]["trigger_ids"].append("hall")
    assert export_settings(hass, config)["companion"]["trigger_ids"] == []


def test_only_companion_changes_and_unknown_saved_values_stay_private(hass, config):
    original = deepcopy(config)
    draft = deepcopy(SYNC)
    result = apply_settings(hass, config, {"companion": draft})
    assert config == original and result == {**original, "companion": result["companion"]}
    draft["trigger_ids"].clear()
    result["companion"]["internal"] = True
    patch = {"cap": 22.5, "max_minutes": 30}
    changed = apply_settings(hass, result, {"companion": patch})
    assert changed["companion"] == {**result["companion"], **patch}
    exported = export_settings(hass, changed)
    assert "internal" not in exported["companion"]
    exported["companion"]["trigger_ids"].clear()
    assert changed["companion"]["trigger_ids"] == ["single"]


@pytest.mark.parametrize(
    "bad",
    [
        {"mode": "auto"},
        {"zone_id": ["hall"]},
        {"zone_id": None},
        {"zone_id": "missing"},
        {"trigger_ids": []},
        {"trigger_ids": "single"},
        {"trigger_ids": ["hall"]},
        {"trigger_ids": ["single", "single"]},
        {"trigger_ids": [1]},
        {"trigger_ids": ["old"]},
        {"sun_guard": 0},
        {"cap": 20.1},
        {"cap": True},
        {"cap": float("nan")},
        {"cap": 23.5},
        {"cap": 15.5},
        {"max_minutes": 4},
        {"max_minutes": 181},
        {"cooldown_minutes": 0},
        {"cooldown_minutes": 12.5},
        {"burn_minutes": 16},
        {"burn_minutes": True},
        {"window_minutes": 14},
        {"window_minutes": 181},
        {"window_minutes": 16, "burn_minutes": 8},
        {"weather_curve": {}},
    ],
)
def test_invalid_settings_are_rejected_atomically(hass, config, bad):
    original = deepcopy(config)
    with pytest.raises(ValueError, match=r"[一-龥]"):
        apply_settings(hass, config, {"companion": {**SYNC, **bad}})
    assert config == original


def test_room_removal_and_rebinding_require_explicit_reselection_or_off(hass, config):
    enabled = apply_settings(hass, config, {"companion": SYNC})
    rows = export_settings(hass, enabled)["zones"]
    for changed in (
        rows[:1],
        rows[1:],
        [{**rows[0], "entity_id": "climate.other"}, rows[1]],
        [rows[0], {**rows[1], "entity_id": "climate.other"}],
    ):
        with pytest.raises(ValueError, match="房间"):
            apply_settings(hass, enabled, {"zones": changed})
        off = apply_settings(hass, enabled, {"zones": changed, "companion": {"mode": "off"}})
        assert off["companion"]["mode"] == "off"
        assert not off["companion"]["zone_id"] or not off["companion"]["trigger_ids"]
    with pytest.raises(ValueError, match="上限"):
        apply_settings(hass, enabled, {"zones": [{**rows[0], "max_temp": 21}, rows[1]]})
    added = apply_settings(
        hass,
        enabled,
        {"zones": [rows[1], {**rows[0], "name": "新名称"}, {"entity_id": "climate.other"}]},
    )
    assert added["companion"] == enabled["companion"]
    selected = apply_settings(
        hass,
        added,
        {"zones": [{"zone_id": "other"}, rows[0]], "companion": {"trigger_ids": ["other"]}},
    )
    assert selected["companion"]["trigger_ids"] == ["other"]


def test_only_previously_saved_ids_can_be_selected_and_stale_ids_are_pruned(hass, config):
    # A guessed or deleted ID must not acquire a new thermostat on a later save.
    stale = {**SYNC, "mode": "off", "trigger_ids": ["single", "other"]}
    off = apply_settings(hass, config, {"companion": stale})
    assert off["companion"]["trigger_ids"] == ["single"]
    changed = {"zones": [*export_settings(hass, off)["zones"], {"entity_id": "climate.other"}]}
    with pytest.raises(ValueError, match="房间"):
        apply_settings(
            hass, off, {**changed, "companion": {"mode": "sync", "trigger_ids": ["other"]}}
        )
    enabled = apply_settings(hass, off, {**changed, "companion": {"mode": "sync"}})
    assert enabled["companion"]["trigger_ids"] == ["single"]


def test_recheck_existing_sources_on_activation(hass, config):
    bound = apply_settings(hass, config, {**SIGNALS, "daytime": {"lux_entity": "sensor.lux"}})
    hass.states["sensor.lux"] = State("sensor.lux", "15", {"unit_of_measurement": "W"})
    with pytest.raises(ValueError, match="照度"):
        apply_settings(hass, bound, {"companion": {**SYNC, "sun_guard": True}})
    del hass.states["sensor.ch"]
    with pytest.raises(ValueError, match="采暖"):
        apply_settings(hass, bound, {"companion": SMART})


def test_sun_guard_uses_daytime_light_without_requiring_a_forecast(hass, config):
    guard = {"companion": {**SYNC, "sun_guard": True}}
    with pytest.raises(ValueError, match="照度"):
        apply_settings(hass, config, guard)
    enabled = apply_settings(hass, config, {**guard, "daytime": {"lux_entity": "sensor.lux"}})
    assert enabled["daytime"]["mode"] == "off"
    with pytest.raises(ValueError, match="照度"):
        apply_settings(hass, enabled, {"daytime": {"lux_entity": None}})
    hass.states.clear()
    assert apply_settings(hass, enabled, export_settings(hass, enabled)) == enabled
    result = apply_settings(
        hass, enabled, {"companion": {"mode": "off"}, "daytime": {"lux_entity": None}}
    )
    assert result["companion"]["mode"] == "off"


def test_smart_requires_distinct_confirmed_sources_in_merged_config(hass, config):
    with pytest.raises(ValueError, match="采暖"):
        apply_settings(hass, {**config, **SIGNALS}, {"companion": SMART})
    with pytest.raises(ValueError, match="生活热水"):
        apply_settings(hass, config, {"burner_state_entity": "sensor.ch", "companion": SMART})
    active = apply_settings(hass, config, {**SIGNALS, "companion": SMART})
    assert active["companion"]["mode"] == "smart"
    with pytest.raises(ValueError, match="采暖"):
        apply_settings(hass, active, {"burner_confirmed": False})
    with pytest.raises(ValueError, match="生活热水"):
        apply_settings(hass, active, {"dhw_burner_state_entity": None})
    with pytest.raises(ValueError, match="同一"):
        apply_settings(hass, active, {"dhw_burner_state_entity": "sensor.ch"})
    hass.states.clear()
    assert apply_settings(hass, active, export_settings(hass, active)) == active
    off = apply_settings(
        hass, active, {"companion": {"mode": "off"}, "dhw_burner_state_entity": None}
    )
    assert off["companion"]["mode"] == "off"
    assert off["burner_confirmation"] == active["burner_confirmation"]
