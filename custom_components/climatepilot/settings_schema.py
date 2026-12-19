"""Flat, editable panel settings backed by the integration's own form selectors."""

from __future__ import annotations

from copy import deepcopy
from math import isfinite
from typing import Any

import voluptuous as vol
from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from . import const as c
from . import options_flow as form
from .base import entity_id_for
from .companion_settings import DEFAULT_COMPANION, check_companion_rooms, merge_companion
from .daytime_settings import DEFAULT_DAYTIME, merge_daytime
from .gas_meter import meter_kind
from .options_flow import burner_confirmed_at as burner_confirmed_at

type Settings = dict[str, Any]


def _fields(*schemas: vol.Schema) -> dict[str, tuple[Any, Any]]:
    """Share defaults and field validators without opening a config flow."""
    return {
        marker.schema: (field, None if marker.default is vol.UNDEFINED else marker.default())
        for schema in schemas
        for marker, field in schema.schema.items()
    }


_SYSTEM = _fields(
    form.heat_source_schema({}),
    form.probes_schema({}),
    form.diagnostics_schema({}),
    form.energy_schema({}),
)
_ROOM = _fields(form.zone_detail_schema({}))
_ROOM["sun_exposed"] = (selector.BooleanSelector(), False)
_SENSORS = (*form.BOILER_SENSOR_KEYS, c.CONF_OUTDOOR_TEMP_ENTITY, c.CONF_GAS_METER_ENTITY)


def _zone_settings(zone: Settings) -> Settings:
    entity = zone[c.CONF_ZONE_ENTITY]
    return {
        c.CONF_ZONE_ID: zone.get(c.CONF_ZONE_ID) or entity.split(".", 1)[-1],
        c.CONF_ZONE_ENTITY: entity,
        **{key: zone.get(key, default) for key, (_, default) in _ROOM.items()},
        c.CONF_ZONE_SLOTS: form.zone_schedule_text(zone),
    }


def export_settings(hass: HomeAssistant, config: Settings) -> Settings:
    """Expose only editable fields, never the entire entry or runtime state."""
    settings = {key: config.get(key, default) for key, (_, default) in _SYSTEM.items()}
    settings[c.CONF_BURNER_CONFIRMED] = burner_confirmed_at(config) is not None
    settings.update(form.curve_defaults(config))
    settings[c.CONF_WEATHER_MODE] = config.get(c.CONF_WEATHER_MODE) or form.default_weather_mode(
        config
    )
    settings[c.CONF_ZONES] = [_zone_settings(zone) for zone in form.zone_entries(config)]
    for group, defaults in (("daytime", DEFAULT_DAYTIME), ("companion", DEFAULT_COMPANION)):
        values = config.get(group) or {}
        settings[group] = {
            key: deepcopy(values.get(key, default)) for key, default in defaults.items()
        }
    return settings


def _changes(fields: dict[str, tuple[Any, Any]], before: Settings, submitted: Settings) -> Settings:
    """Validate changed fields only. Old device precision need not fit a new selector."""
    if submitted.keys() - before.keys():
        raise ValueError("包含不允许修改的配置项")
    result = {}
    for key, value in submitted.items():
        if key not in fields:
            continue
        field, _ = fields[key]
        if isinstance(field, selector.BooleanSelector) and not isinstance(value, bool):
            raise ValueError(f"{key} 必须是开关值")
        if isinstance(field, selector.NumberSelector) and type(value) not in (int, float):
            raise ValueError(f"{key} 必须是数字")
        if key in (*_SENSORS, c.CONF_HEATING_REMINDER_WEATHER_ENTITY) and value == "":
            value = None
        if value == before[key]:
            continue
        try:
            value = field(value)
        except (vol.Invalid, OverflowError, TypeError, ValueError) as err:
            raise ValueError(f"{key} 的值无效或超出范围") from err
        if isinstance(field, selector.NumberSelector) and not isfinite(value):
            raise ValueError(f"{key} 必须是有限数字")
        result[key] = value
    return result


def _check_climate(hass: HomeAssistant, entity: str) -> None:
    if (
        not isinstance(entity, str)
        or not valid_entity_id(entity)
        or not entity.startswith("climate.")
    ):
        raise ValueError("请选择有效的温控实体")
    registry = getattr(hass, "data", {}).get(er.DATA_REGISTRY)
    entry = registry.async_get(entity) if registry else None
    if entity == entity_id_for("climate", "system_thermostat") or (
        entry is not None and entry.platform == c.DOMAIN
    ):
        raise ValueError("不能将智暖领航自己的温控器绑定为热源或房间")


def _apply_zones(hass: HomeAssistant, config: Settings, rows: list[Settings]) -> list[Settings]:
    if not isinstance(rows, list):
        raise ValueError("房间配置必须是列表")
    existing = {_zone_settings(z)[c.CONF_ZONE_ID]: z for z in form.zone_entries(config)}
    taken = set(existing)
    seen = set()
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("房间配置格式错误")
        zid = row.get(c.CONF_ZONE_ID, "")
        if not isinstance(zid, str) or (zid and (zid not in existing or zid in seen)):
            raise ValueError("房间编号重复或不存在")
        zone = existing.get(zid, {})
        entity = row.get(c.CONF_ZONE_ENTITY, zone.get(c.CONF_ZONE_ENTITY))
        _check_climate(hass, entity)
        if entity != zone.get(c.CONF_ZONE_ENTITY) and hass.states.get(entity) is None:
            raise ValueError(f"找不到房间温控实体 {entity}")
        if not zid:
            zone = form.default_zone_config(hass, entity, taken)
            zid = zone[c.CONF_ZONE_ID]
            taken.add(zid)
        seen.add(zid)
        before = _zone_settings(zone)
        changes = _changes(_ROOM, before, row)
        if c.CONF_ZONE_NAME in changes:
            changes[c.CONF_ZONE_NAME] = changes[c.CONF_ZONE_NAME].strip() or zid
        if c.CONF_ZONE_OVERRIDE_MINUTES in changes:
            minutes = changes[c.CONF_ZONE_OVERRIDE_MINUTES]
            if not minutes.is_integer():
                raise ValueError("手动覆盖时长必须为整数分钟")
            changes[c.CONF_ZONE_OVERRIDE_MINUTES] = int(minutes)
        merged = {**before, **changes}
        if merged[c.CONF_ZONE_MIN_TEMP] >= merged[c.CONF_ZONE_MAX_TEMP]:
            raise ValueError("房间最低温度必须小于最高温度")
        text = row.get(c.CONF_ZONE_SLOTS, before[c.CONF_ZONE_SLOTS])
        if text != before[c.CONF_ZONE_SLOTS]:
            if not isinstance(text, str):
                raise ValueError("日程必须是文本")
            try:
                slots = form.parse_schedule_text(text)
            except form.ScheduleFormatError as err:
                raise ValueError(
                    "请检查日程时间和温度。天气调温最低温范围为 5 至 35℃。每次调节 0.5℃"
                ) from err
            changes[c.CONF_ZONE_SCHEDULE] = form.schedule_config(slots)
        if entity != zone[c.CONF_ZONE_ENTITY]:
            changes[c.CONF_ZONE_ID] = zid
            changes[c.CONF_ZONE_ENTITY] = entity
        updated = {**zone, **changes}
        if updated.get("sun_exposed") and not form.has_weather_slot(updated):
            if changes.get("sun_exposed"):
                raise ValueError("开启阳光直晒前请先设置该房间的天气调温时段")
            updated.pop("sun_exposed")
        result.append(updated)
    return result


def _check_daytime_sources(hass: HomeAssistant, before: Settings, values: Settings) -> None:
    """Check new bindings and mode activation. Unrelated saves work with offline sensors."""
    enabling = values["mode"] != "off" and values["mode"] != before["mode"]
    for key in ("weather_entity", "backup_entity"):
        entity = values[key]
        if (
            entity
            and (enabling or entity != before[key])
            and (
                not valid_entity_id(entity)
                or not form.supports_forecast(hass, entity, WeatherEntityFeature.FORECAST_HOURLY)
            )
        ):
            raise ValueError("请选择支持逐小时预报的天气实体")
    light = values["lux_entity"]
    if light and (enabling or light != before["lux_entity"]):
        _check_light(hass, light)


def _check_light(hass: HomeAssistant, light: str) -> None:
    state = (
        hass.states.get(light) if valid_entity_id(light) and light.startswith("sensor.") else None
    )
    if state is None or str(state.attributes.get("unit_of_measurement")).lower() not in (
        "lx",
        "lux",
    ):
        raise ValueError("请选择单位为 lx 或 lux 的阳台照度传感器")


def check_companion(hass: HomeAssistant, original: Settings, candidate: Settings) -> None:
    """Validate the final bindings after room edits and burner confirmation in either editor."""
    values = candidate.get("companion")
    if not values:
        return
    check_companion_rooms(original, candidate)
    mode = values.get("mode", "off")
    if mode == "off":
        return
    before = original.get("companion") or {}
    if values.get("sun_guard", True):
        light = (candidate.get("daytime") or {}).get("lux_entity")
        if not light:
            raise ValueError("请在天气调温中选择阳台照度传感器或关闭陪伴供暖的日照保护")
        if before.get("mode", "off") == "off" or not before.get("sun_guard", True):
            _check_light(hass, light)
    if mode == "smart":
        if burner_confirmed_at(candidate) is None:
            raise ValueError("智能陪伴需要在实体绑定中确认独立的采暖燃烧信号")
        if not candidate.get(c.CONF_DHW_BURNER_STATE_ENTITY):
            raise ValueError("智能陪伴需要在实体绑定中选择独立的生活热水燃烧信号")
        if before.get("mode") != "smart" and form.burner_errors(hass, candidate, {}):
            raise ValueError("请在实体绑定中检查采暖和生活热水燃烧信号")


def apply_settings(hass: HomeAssistant, config: Settings, settings: Settings) -> Settings:
    """Return a complete validated copy. No mutation, service calls or persistence."""
    if not isinstance(settings, dict):
        raise ValueError("设置必须是对象")
    settings = dict(settings)
    verified_boiler = settings.pop("verified_boiler_entity", None)
    before = export_settings(hass, config)
    changes = _changes(_SYSTEM, before, settings)
    merged = {**before, **changes}
    boiler = merged[c.CONF_BOILER_ENTITY]
    _check_climate(hass, boiler)
    if c.CONF_BOILER_ENTITY in changes:
        if form.error_key_for_climate(hass, boiler):
            raise ValueError("热源不存在、不可用或缺少运行模式")
        # Sending an unchanged form with a new boiler ID is not re-verification.
        if any(settings.get(key) for key in form.VERIFY_KEYS) and verified_boiler != boiler:
            raise ValueError("更换热源后请重新核验新设备的控制能力")
        for key in form.VERIFY_KEYS:
            changes[key] = settings.get(key, False)
    if changes.keys() & set(form.VERIFY_KEYS) and c.CONF_WEATHER_MODE in settings:
        changes[c.CONF_WEATHER_MODE] = merged[c.CONF_WEATHER_MODE]
    reminder = changes.get(c.CONF_HEATING_REMINDER_WEATHER_ENTITY)
    if reminder is not None and not form.supports_daily_forecast(hass, reminder):
        raise ValueError("请选择支持逐日预报的天气实体")
    for key in _SENSORS:
        entity = changes.get(key)
        if entity is None:
            continue
        state = hass.states.get(entity)
        if not entity.startswith("sensor.") or state is None:
            raise ValueError(f"找不到传感器 {entity}")
        if key == c.CONF_GAS_METER_ENTITY and not meter_kind(hass, state):
            raise ValueError("请选择累计燃气表或由累计燃气表生成的每日用量")
        if key in (*form.BOILER_TEMPERATURE_KEYS, c.CONF_OUTDOOR_TEMP_ENTITY) and (
            state.attributes.get("device_class") != "temperature"
        ):
            raise ValueError(f"{entity} 不是温度传感器")
    curve = {key: changes.pop(key) for key in form.CURVE_FIELD_KEYS if key in changes}
    if curve:
        if form.validate_curve(merged):
            raise ValueError("请检查天气曲线的温度范围和夜间偏移。冷天供水不能低于暖天供水")
        changes[c.CONF_WEATHER_CURVE] = {**(config.get(c.CONF_WEATHER_CURVE) or {}), **curve}
    if (
        c.CONF_WEATHER_FEEDBACK_MAX_TRIM in changes
        and changes[c.CONF_WEATHER_FEEDBACK_MAX_TRIM] % 0.5
    ):
        raise ValueError("最大修正应以 0.5℃ 为步长")
    if changes.keys() & set(form.PROBE_THRESHOLD_KEYS) and form.validate_delta_t_range(merged):
        raise ValueError("健康温差下限必须小于上限")

    result = deepcopy(config)
    result.update(changes)
    if errors := form.burner_errors(hass, result, config):
        reason = next(iter(errors.values()))
        raise ValueError(
            {
                "duplicate_burner": "采暖和生活热水不能使用同一燃烧实体",
                "invalid_burner": "请选择有效的燃烧状态传感器",
                "wrong_circuit": "生活热水回路不能确认为采暖燃烧",
            }[reason]
        )
    form.update_burner_confirmation(config, result)
    if c.CONF_ZONES in settings and (c.CONF_ZONES in config or settings[c.CONF_ZONES] != []):
        result[c.CONF_ZONES] = _apply_zones(hass, result, settings[c.CONF_ZONES])
    entities = form.zone_entity_ids(result)
    if boiler in entities or len(set(entities)) != len(entities):
        raise ValueError("房间温控实体不能重复或与热源相同")
    if "daytime" in settings:
        daytime = merge_daytime(before["daytime"], settings["daytime"])
        if daytime != before["daytime"]:
            _check_daytime_sources(hass, before["daytime"], daytime)
            result["daytime"] = {**(result.get("daytime") or {}), **daytime}
    if form.needs_weather_slot(result):
        raise ValueError("启用天气调温需要至少一个房间设置天气调温时段")
    if "companion" in settings:
        companion = merge_companion(before["companion"], settings["companion"])
        if companion != before["companion"]:
            result["companion"] = {**(result.get("companion") or {}), **companion}
    check_companion(hass, config, result)
    return result
