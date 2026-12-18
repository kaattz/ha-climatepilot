"""Companion heating settings and stable room references."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from . import const as c
from .daytime_settings import valid_target

DEFAULT_COMPANION: dict[str, Any] = {
    "mode": "off",
    "zone_id": None,
    "trigger_ids": [],
    "cap": 22,
    "window_minutes": 60,
    "burn_minutes": 8,
    "max_minutes": 60,
    "cooldown_minutes": 30,
    "sun_guard": True,
}


def merge_companion(before: dict[str, Any], submitted: Any) -> dict[str, Any]:
    """Merge a partial panel edit without retaining references to the draft."""
    if not isinstance(submitted, dict) or submitted.keys() - DEFAULT_COMPANION.keys():
        raise ValueError("陪伴供暖设置包含无效参数")
    values = deepcopy({**DEFAULT_COMPANION, **before, **submitted})
    if values["mode"] not in ("off", "sync", "smart"):
        raise ValueError("陪伴模式无效")
    if not isinstance(values["sun_guard"], bool):
        raise ValueError("日照保护必须是开关值")
    if not valid_target(values["cap"]):
        raise ValueError("陪伴温度上限范围为 5 至 35℃。每次调节 0.5℃")
    target, triggers = values["zone_id"], values["trigger_ids"]
    if target is not None and (not isinstance(target, str) or not target.strip()):
        raise ValueError("陪伴房间编号无效")
    if (
        not isinstance(triggers, list)
        or any(not isinstance(key, str) or not key.strip() for key in triggers)
        or len(triggers) != len(set(triggers))
        or target in triggers
    ):
        raise ValueError("触发房间编号无效、重复或包含陪伴房间")
    for key, label, low, high in (
        ("window_minutes", "观察时长", 15, 180),
        ("burn_minutes", "单次燃烧时长", 1, 15),
        ("max_minutes", "最长陪伴时间", 5, 180),
        ("cooldown_minutes", "冷却时间", 5, 180),
    ):
        value = values[key]
        if type(value) not in (int, float) or not low <= value <= high or not value.is_integer():
            raise ValueError(f"{label}应为 {low} 至 {high} 分钟的整数")
        values[key] = int(value)
    if values["window_minutes"] <= 2 * values["burn_minutes"]:
        raise ValueError("观察时长须大于单次燃烧时长的两倍")
    return values


def _rooms(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Match the coordinator's fallback ID on legacy room entries."""
    return {
        zone.get(c.CONF_ZONE_ID) or zone[c.CONF_ZONE_ENTITY].split(".", 1)[-1]: zone
        for zone in config.get(c.CONF_ZONES) or []
        if isinstance(zone, dict) and zone.get(c.CONF_ZONE_ENTITY)
    }


def check_companion_rooms(original: dict[str, Any], candidate: dict[str, Any]) -> None:
    """Reject a transfer to a different thermostat, even when the room ID survived."""
    values = candidate["companion"]
    target, triggers = values.get("zone_id"), values.get("trigger_ids", [])
    old, rooms = _rooms(original), _rooms(candidate)
    available = {
        key
        for key in old.keys() & rooms.keys()
        if old[key][c.CONF_ZONE_ENTITY] == rooms[key][c.CONF_ZONE_ENTITY]
    }
    if values.get("mode", "off") == "off":
        # Do not let a removed room's ID quietly reappear on a later device.
        if target and target not in available:
            values["zone_id"] = None
        if triggers:
            values["trigger_ids"] = [key for key in triggers if key in available]
        return
    if not target or not triggers:
        raise ValueError("请选择一个陪伴房间和至少一个触发房间")
    if not {target, *triggers} <= available:
        raise ValueError("陪伴或触发房间已移除、换绑或尚未保存。请重新选择房间或关闭陪伴供暖")
    room = rooms[target]
    minimum = room.get(c.CONF_ZONE_MIN_TEMP, c.DEFAULT_MIN_TEMP)
    maximum = room.get(c.CONF_ZONE_MAX_TEMP, c.DEFAULT_MAX_TEMP)
    if not minimum <= values.get("cap", DEFAULT_COMPANION["cap"]) <= maximum:
        raise ValueError("陪伴温度上限必须在陪伴房间允许的温度范围内")
