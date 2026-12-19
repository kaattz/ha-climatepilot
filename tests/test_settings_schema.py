"""Panel settings round trips and validation without starting a config flow."""

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er

from custom_components.climatepilot import options_flow as form
from custom_components.climatepilot import settings_schema
from custom_components.climatepilot.settings_schema import apply_settings, export_settings

BOILER = "climate.boiler"
VERIFIED = dict.fromkeys(form.VERIFY_KEYS, True)


@pytest.fixture
def hass():
    states = {
        entity: State(entity, "heat", {"hvac_modes": ["heat", "off"]})
        for entity in [BOILER, "climate.other", "climate.study", "climate.living", "climate.mine"]
    }
    states["climate.invalid"] = State("climate.invalid", "off")
    states["climate.broken"] = State("climate.broken", "unavailable")
    states["sensor.gas"] = State(
        "sensor.gas",
        "100",
        {
            "device_class": "gas",
            "state_class": "total_increasing",
            "unit_of_measurement": "m³",
        },
    )
    states["sensor.out"] = State("sensor.out", "10", {"device_class": "temperature"})
    registry = {"climate.mine": SimpleNamespace(platform="climatepilot")}
    return SimpleNamespace(
        states=states, data={er.DATA_REGISTRY: SimpleNamespace(async_get=registry.get)}
    )


@pytest.fixture
def config(hass):
    zone = form.default_zone_config(hass, "climate.living", set())
    zone.update(
        hvac_action_entity="binary_sensor.valve",
        tolerance=0.123456789,
        schedule={"slots": [{"at": "08:10:25", "days": [0, 2, 4], "setpoint": 22.123456789}]},
    )
    return {
        "boiler_entity": BOILER,
        "burner_state_entity": "sensor.old",
        "control_mode": "observe",
        "heat_source": {"min_off_time": 250},
        "zones": [zone],
        "weather_curve": {"supply_design": 46.123456789, "future_field": 12},
        **VERIFIED,
    }


def test_empty_defaults_and_noop(hass):
    config = {"boiler_entity": BOILER}
    fields = export_settings(hass, config)
    assert fields["weather_mode"] == "suggest"
    assert fields["weather_feedback_enabled"] and fields["weather_feedback_max_trim"] == 3
    assert fields["night_offset"] == 0 and fields["zones"] == []
    assert all(not fields[key] for key in form.VERIFY_KEYS)
    assert apply_settings(hass, config, fields) == config


def test_burner_confirmation_belongs_to_one_binding_and_instant(hass, config):
    fields = export_settings(hass, config)
    assert fields["burner_confirmed"] is False
    assert fields["dhw_burner_state_entity"] is None
    assert "burner_confirmation" not in apply_settings(hass, config, {**fields, "night_offset": -1})
    now = datetime.now(UTC)
    confirmed = apply_settings(hass, config, {"burner_confirmed": True})
    instant = settings_schema.burner_confirmed_at(confirmed)
    assert now <= instant <= datetime.now(UTC)
    assert "burner_confirmed" not in confirmed
    assert export_settings(hass, confirmed)["burner_confirmed"] is True
    assert apply_settings(hass, confirmed, export_settings(hass, confirmed)) == confirmed
    assert settings_schema.burner_confirmed_at({**confirmed, "burner_circuit": "dhw"}) is None
    changed = apply_settings(
        hass, confirmed, {"boiler_entity": "climate.other", "burner_confirmed": True}
    )
    assert settings_schema.burner_confirmed_at(changed) is None
    restored = apply_settings(hass, changed, {"boiler_entity": BOILER})
    assert settings_schema.burner_confirmed_at(restored) is None
    revoked = apply_settings(hass, confirmed, {"burner_confirmed": False})
    assert settings_schema.burner_confirmed_at(revoked) is None
    with pytest.raises(ValueError):
        apply_settings(hass, config, {"burner_confirmation": confirmed["burner_confirmation"]})


def test_burner_roles_accept_plain_sensors_and_never_overlap(hass, config):
    for entity in ["sensor.heat", "sensor.water"]:
        hass.states[entity] = State(entity, "off")
    roles = {"burner_state_entity": "sensor.heat", "dhw_burner_state_entity": "sensor.water"}
    updated = apply_settings(hass, config, roles)
    assert settings_schema.burner_confirmed_at(updated) is not None
    assert export_settings(hass, updated)["dhw_burner_state_entity"] == "sensor.water"
    with pytest.raises(ValueError, match="同一"):
        apply_settings(hass, updated, {"dhw_burner_state_entity": "sensor.heat"})
    cleared = apply_settings(hass, updated, {"burner_state_entity": None})
    assert settings_schema.burner_confirmed_at(cleared) is None
    assert cleared["dhw_burner_state_entity"] == "sensor.water"


def test_reminder_source_roundtrip_rebind_and_clear(hass, config):
    key = "heating_reminder_weather_entity"
    config["outdoor_temperature_entity"] = "sensor.out"
    assert export_settings(hass, config)[key] is None
    current = config
    for source in ("weather.home", "weather.other"):
        hass.states[source] = State(source, "rainy", {"supported_features": 1})
        current = apply_settings(hass, current, {key: source})
        assert current == {**config, key: source}
        del hass.states[source]
        assert apply_settings(hass, current, export_settings(hass, current)) == current
    assert apply_settings(hass, current, {key: ""}) == {**config, key: None}


@pytest.mark.parametrize("features", [0, 2, 4, None, "1", True, -1])
def test_reminder_rejects_missing_or_invalid_daily_support(hass, config, features):
    source = "weather.bad"
    hass.states[source] = State(source, "rainy", {"supported_features": features})
    with pytest.raises(ValueError, match="逐日预报"):
        apply_settings(hass, config, {"heating_reminder_weather_entity": source})


@pytest.mark.parametrize("enabled", [False, True])
def test_feedback_switch_is_preserved_and_reverse_slope_rejected(hass, config, enabled):
    config["weather_feedback_enabled"] = enabled
    assert export_settings(hass, config)["weather_feedback_enabled"] is enabled
    assert apply_settings(hass, config, {"night_offset": -1})["weather_feedback_enabled"] is enabled
    with pytest.raises(ValueError, match="冷天供水"):
        apply_settings(hass, config, {"supply_design": 39.5})


def test_full_roundtrip_preserves_offline_bindings_and_hidden_values(hass, config):
    hass.states.clear()
    payload = export_settings(hass, config)
    assert payload["weather_mode"] == "apply"
    assert "control_mode" not in payload and "heat_source" not in payload
    assert "future_field" not in payload and "hvac_action_entity" not in payload["zones"][0]
    assert apply_settings(hass, config, payload) == config
    before = deepcopy(config)
    payload.update(short_cycle_seconds=180, night_offset=-1.5)
    payload["zones"][0]["name"] = "书房"
    updated = apply_settings(hass, config, payload)
    assert config == before
    assert updated["zones"][0] == {**config["zones"][0], "name": "书房"}
    assert updated["weather_curve"] == {**config["weather_curve"], "night_offset": -1.5}
    assert updated["heat_source"] == config["heat_source"]
    assert updated["short_cycle_seconds"] == 180


def test_heat_source_verification_requires_explicit_values(hass, config):
    update = {"boiler_entity": "climate.other"}
    carried = {**export_settings(hass, config), **update}
    with pytest.raises(ValueError, match="重新核验"):
        apply_settings(hass, config, carried)
    with pytest.raises(ValueError, match="重新核验"):
        apply_settings(hass, config, {**carried, "verified_boiler_entity": BOILER})
    confirmed = apply_settings(hass, config, {**carried, "verified_boiler_entity": "climate.other"})
    assert "verified_boiler_entity" not in confirmed
    assert all(confirmed[key] for key in form.VERIFY_KEYS)
    updated = apply_settings(hass, config, update)
    assert all(updated[key] is False for key in form.VERIFY_KEYS)
    assert export_settings(hass, updated)["weather_mode"] == "suggest"
    updated = apply_settings(hass, updated, {**VERIFIED, "weather_mode": "suggest"})
    assert all(updated[key] for key in form.VERIFY_KEYS)
    assert updated["weather_mode"] == "suggest"


def test_existing_burner_cannot_be_confirmed_while_replacing_the_boiler(hass, config):
    change = {"boiler_entity": "climate.other", "burner_confirmed": True}
    updated = apply_settings(hass, config, change)
    assert settings_schema.burner_confirmed_at(updated) is None
    confirmed = apply_settings(hass, updated, {"burner_confirmed": True})
    assert settings_schema.burner_confirmed_at(confirmed) is not None


def test_edit_every_non_room_group(hass, config):
    data = {
        "weather_mode": "suggest",
        "weather_feedback_enabled": False,
        "weather_feedback_max_trim": 1.5,
        "outdoor_stale_minutes": 45,
        "outdoor_temperature_entity": "sensor.out",
        "return_temp_entity": "sensor.out",
        "gas_meter_entity": "sensor.gas",
        "degree_day_base_c": 17.5,
        "startup_grace": 160,
        "periodic_audit": 600,
        "delta_t_healthy_min": 3,
        "probe_frozen_seconds": 120,
    }
    changed = apply_settings(hass, config, data)
    assert changed == {**config, **data}
    cleared = apply_settings(hass, changed, {"gas_meter_entity": "", "return_temp_entity": None})
    assert cleared["gas_meter_entity"] is None and cleared["return_temp_entity"] is None


def test_rebind_preserves_id_and_creates_unique_id_before_old_room(hass, config):
    room = export_settings(hass, config)["zones"][0]
    room.update(
        entity_id="climate.study",
        mode="away",
        override_minutes=30,
        aux_load=True,
        slots="17:00=21.5\n06:00=22 / 23:00=18",
    )
    rows = [{"zone_id": "", "entity_id": "climate.living"}, room]
    changed = apply_settings(hass, config, {"zones": rows})
    new, existing = changed["zones"]
    assert new["zone_id"] == "living_2"
    assert new["mode"] == "auto" and new["aux_load"] is False
    assert existing["zone_id"] == "living" and existing["entity_id"] == "climate.study"
    assert existing["hvac_action_entity"] == "binary_sensor.valve"
    assert existing["mode"] == "away" and existing["aux_load"] is True
    assert existing["override_minutes"] == 30
    assert form.zone_schedule_text(existing) == "06:00=22 / 17:00=21.5 / 23:00=18"
    assert apply_settings(hass, changed, {"zones": []})["zones"] == []


@pytest.mark.parametrize(
    "patch",
    [
        {"control_mode": "coordinate"},
        {"weather_curve": {}},
        {"heat_source": {}},
        {"weather_mode": "bad"},
        {"night_offset": 0.5},
        {"night_offset": -0.75},
        {"supply_min": 55},
        {"outdoor_stop": -10},
        {"startup_grace": -10},
        {"degree_day_base_c": float("nan")},
        {"probe_stale_seconds": float("inf")},
        {"short_cycle_seconds": True},
        {"weather_feedback_enabled": "false"},
        {"weather_feedback_max_trim": 2.1},
        {"delta_t_healthy_min": 15},
        {"gas_meter_entity": "climate.study"},
        {"return_temp_entity": "sensor.gas"},
        {"burner_state_entity": "sensor.missing"},
        {"boiler_entity": "climate.missing"},
        {"boiler_entity": "climate.invalid"},
        {"boiler_entity": "climate.broken"},
        {"boiler_entity": "climate.mine"},
        {"boiler_entity": "climate.cp_system_thermostat"},
        {"boiler_entity": "climate.living"},
        {"zones": None},
        {"zones": [None]},
        {"zones": [{"zone_id": "living"}, {"zone_id": "living"}]},
        {"zones": [{"zone_id": "living"}, {"entity_id": "climate.living"}]},
        {"zones": [{"zone_id": "other", "entity_id": "climate.other"}]},
        {"verify_min_flow_hydraulics": 1},
    ],
)
def test_invalid_or_hidden_values_cannot_mutate_entry(hass, config, patch):
    before = deepcopy(config)
    with pytest.raises(ValueError, match=r"[一-龥]"):
        apply_settings(hass, config, patch)
    assert config == before


@pytest.mark.parametrize(
    "patch",
    [
        {"entity_id": "climate.mine"},
        {"entity_id": "climate.cp_system_thermostat"},
        {"entity_id": BOILER},
        {"entity_id": "sensor.out"},
        {"entity_id": "climate.missing"},
        {"mode": "invalid"},
        {"override_policy": "bad"},
        {"override_minutes": 1.5},
        {"min_temp": 30},
        {"target_step": 0},
        {"tolerance": 3},
        {"aux_load": 1},
        {"slots": "24:00=22"},
        {"slots": []},
        {"schedule": {}},
        {"modes": {}},
    ],
)
def test_invalid_room(hass, config, patch):
    with pytest.raises(ValueError, match=r"[一-龥]"):
        apply_settings(hass, config, {"zones": [{"zone_id": "living", **patch}]})
