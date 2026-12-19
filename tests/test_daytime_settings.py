"""Weather setpoint presets and validated panel-only settings."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from homeassistant.core import State

from custom_components.climatepilot.daytime_settings import DEFAULT_DAYTIME, matrix_for
from custom_components.climatepilot.settings_schema import apply_settings, export_settings


@pytest.fixture
def hass():
    states = {
        "weather.home": State("weather.home", "sunny", {"supported_features": 3}),
        "weather.backup": State("weather.backup", "sunny", {"supported_features": 2}),
        "sensor.light": State("sensor.light", "4000", {"unit_of_measurement": "lx"}),
        "climate.room": State("climate.room", "heat"),
    }
    return SimpleNamespace(states=states)


@pytest.fixture
def config():
    return {
        "boiler_entity": "climate.boiler",
        "weather_curve": {"supply_design": 46, "future_field": 10},
        "heating_reminder_weather_entity": "weather.daily",
        "zones": [{"zone_id": "room", "entity_id": "climate.room"}],
    }


PERIOD = "06:00=22 / 09:00=19@weather / 17:00=22"


@pytest.fixture
def enable():
    return {
        "zones": [{"zone_id": "room", "slots": PERIOD, "sun_exposed": True}],
        "daytime": {
            "mode": "preview",
            "weather_entity": "weather.home",
            "backup_entity": "weather.backup",
            "lux_entity": "sensor.light",
        },
    }


def test_preset_values_and_custom_matrix():
    balanced = matrix_for(DEFAULT_DAYTIME)
    assert balanced == [[19, 19, 20], [19, 20, 20.5], [20, 21, 21.5], [21, 21.5, 22], [22, 22, 22]]
    eco = matrix_for({"preset": "eco"})
    comfort = matrix_for({"preset": "comfort"})
    assert eco == [
        [19, 19, 19.5],
        [19, 19.5, 20],
        [19.5, 20, 21],
        [20.5, 21, 21.5],
        [21.5, 21.5, 22],
    ]
    assert comfort == [
        [19.5, 20, 20.5],
        [20, 20.5, 21],
        [20.5, 21.5, 22],
        [21.5, 22, 22],
        [22, 22, 22],
    ]
    for low, mid, high in zip(eco, balanced, comfort, strict=True):
        assert all(19 <= a <= b <= c <= 22 for a, b, c in zip(low, mid, high, strict=True))
    balanced[0][0] = 18.5
    assert matrix_for({"preset": "custom", "matrix": balanced})[0][0] == 18.5
    assert matrix_for(DEFAULT_DAYTIME)[0][0] == 19


@pytest.mark.parametrize("preset", ["eco", "balanced", "comfort"])
def test_builtin_preset_is_a_valid_independent_custom_seed(hass, config, enable, preset):
    enable["daytime"]["preset"] = preset
    updated = apply_settings(hass, config, enable)
    table = matrix_for(updated["daytime"])
    custom = apply_settings(hass, updated, {"daytime": {"preset": "custom", "matrix": table}})
    assert custom["weather_curve"] == updated["weather_curve"] == config["weather_curve"]
    assert custom["daytime"] == {**updated["daytime"], "preset": "custom", "matrix": table}
    table[0][0] = 10
    assert matrix_for(updated["daytime"]) == custom["daytime"]["matrix"]


def test_preserves_old_settings_and_isolates_boiler_and_reminder(hass, config, enable):
    before = deepcopy(config)
    draft = export_settings(hass, config)
    assert draft["daytime"] == DEFAULT_DAYTIME
    assert draft["daytime"]["mode"] == "off" and draft["daytime"]["matrix"] is None
    assert draft["zones"][0]["sun_exposed"] is False
    assert apply_settings(hass, config, draft) == config
    updated = apply_settings(hass, config, enable)
    assert config == before
    assert updated["weather_curve"] == before["weather_curve"]
    assert updated["heating_reminder_weather_entity"] == "weather.daily"
    assert updated["daytime"] == {**DEFAULT_DAYTIME, **enable["daytime"]}
    assert updated["zones"][0]["sun_exposed"] is True
    assert export_settings(hass, updated)["zones"][0]["slots"] == PERIOD
    hass.states.clear()
    assert apply_settings(hass, updated, export_settings(hass, updated)) == updated
    cleared = apply_settings(hass, updated, {"daytime": {"mode": "off", "backup_entity": ""}})
    assert cleared["daytime"]["backup_entity"] is None
    assert cleared["daytime"]["lux_entity"] == "sensor.light"


def test_custom_table_survives_preset_switch_and_is_not_aliased(hass, config, enable):
    custom = matrix_for(DEFAULT_DAYTIME)
    custom[0][0] = 18.5
    enable["daytime"].update(preset="custom", matrix=custom)
    updated = apply_settings(hass, config, enable)
    custom[0][0] = 10
    switched = apply_settings(hass, updated, {"daytime": {"preset": "comfort"}})
    assert matrix_for(switched["daytime"])[0][0] == 19.5
    draft = export_settings(hass, switched)
    draft["daytime"]["matrix"][0][0] = 10
    restored = apply_settings(hass, switched, {"daytime": {"preset": "custom"}})
    assert matrix_for(restored["daytime"])[0][0] == 18.5


@pytest.mark.parametrize(
    "bad",
    [
        {"weather_entity": "weather.backup"},
        {"weather_entity": None},
        {"backup_entity": "weather.absent"},
        {"lux_entity": ""},
        {"lux_entity": "weather.home"},
        {"weak_lux": -1},
        {"strong_lux": 4500},
        {"weak_minutes": 14},
        {"strong_minutes": 121},
        {"weak_minutes": 15.5},
        {"protection": float("inf")},
        {"protection": 20.2},
        {"early_restore": 1},
        {"restore_time": "24:00"},
        {"restore_time": "9:00"},
        {"mode": "on"},
        {"preset": "custom"},
        {"preset": "unknown"},
        {"matrix": [[20, 20, 20]] * 4},
        {"matrix": [[20, 20]] * 5},
        {"matrix": [[20, 20.1, 21]] * 5},
        {"matrix": [[20, True, 21]] * 5},
        {"matrix": [[20, float("nan"), 21]] * 5},
        {"matrix": [[21, 20, 21]] * 5},
        {"matrix": [[21, 21, 21]] + [[20, 21, 21]] * 4},
        {"supply_design": 60},
    ],
)
def test_invalid_settings_are_rejected_atomically(hass, config, enable, bad):
    before = deepcopy(config)
    enable["daytime"].update(bad)
    with pytest.raises(ValueError, match=r"[一-龥]"):
        apply_settings(hass, config, enable)
    assert config == before


@pytest.mark.parametrize("features", [None, 1, 4, "2", True, -1])
def test_rejects_non_hourly_forecasts(hass, config, enable, features):
    hass.states["weather.home"] = State("weather.home", "sunny", {"supported_features": features})
    with pytest.raises(ValueError, match="逐小时"):
        apply_settings(hass, config, enable)


def test_rejects_wrong_light_units(hass, config, enable):
    hass.states["sensor.light"] = State("sensor.light", "12", {"unit_of_measurement": "W"})
    with pytest.raises(ValueError, match="照度"):
        apply_settings(hass, config, enable)


def test_active_schedule_required_and_sun_flag_cleared(hass, config, enable):
    with pytest.raises(ValueError, match="时段"):
        apply_settings(hass, config, {"daytime": enable["daytime"]})
    with pytest.raises(ValueError, match="直晒"):
        apply_settings(hass, config, {"zones": [{"zone_id": "room", "sun_exposed": True}]})
    updated = apply_settings(hass, config, enable)
    with pytest.raises(ValueError, match="时段"):
        apply_settings(hass, updated, {"zones": []})
    fixed = {"zone_id": "room", "slots": "06:00=20"}
    off = apply_settings(hass, updated, {"zones": [fixed], "daytime": {"mode": "off"}})
    assert not off["zones"][0].get("sun_exposed")
    assert apply_settings(hass, off, {"zones": []})["zones"] == []
