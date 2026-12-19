"""Daytime room target preferences and validation independent of HA state."""

from __future__ import annotations

import re
from copy import deepcopy
from math import ceil
from typing import Any

DEFAULT_DAYTIME: dict[str, Any] = {
    "mode": "off",
    "weather_entity": None,
    "backup_entity": None,
    "lux_entity": None,
    "preset": "balanced",
    "matrix": None,
    "protection": 20,
    "weak_lux": 1500,
    "weak_minutes": 45,
    "strong_lux": 8000,
    "strong_minutes": 30,
    "early_restore": True,
    "restore_time": "15:00",
}

# Rows start at 16, 13, 10 and 5 °C, then below 5 °C. Columns are sunny, cloudy, rainy.
_PRESETS = {
    "eco": ((19, 19, 19.5), (19, 19.5, 20), (19.5, 20, 21), (20.5, 21, 21.5), (21.5, 21.5, 22)),
    "balanced": ((19, 19, 20), (19, 20, 20.5), (20, 21, 21.5), (21, 21.5, 22), (22, 22, 22)),
    "comfort": ((19.5, 20, 20.5), (20, 20.5, 21), (20.5, 21.5, 22), (21.5, 22, 22), (22, 22, 22)),
}


def floor_on_device(value: float, step: float) -> float:
    """A 20.5 °C minimum on an integer thermostat must not snap down to 20 °C."""
    if step <= 0:
        return value
    return round(ceil(round(value / step, 9)) * step, 3)


def matrix_for(config: dict[str, Any]) -> list[list[float]]:
    """Return a fresh table so that switching presets preserves any custom edits."""
    preset = config.get("preset", "balanced")
    if preset == "custom":
        return deepcopy(config["matrix"])
    return [list(row) for row in _PRESETS[preset]]


def valid_target(value: Any) -> bool:
    """Match the supported room temperature range and half-degree step."""
    return type(value) in (int, float) and 5 <= value <= 35 and value % 0.5 == 0


def _check_matrix(matrix: Any) -> None:
    if (
        not isinstance(matrix, list)
        or len(matrix) != 5
        or any(not isinstance(row, list) or len(row) != 3 for row in matrix)
    ):
        raise ValueError("自定义温度表需要 5 行 3 列")
    for index, row in enumerate(matrix):
        for column, value in enumerate(row):
            if not valid_target(value):
                raise ValueError("自定义温度范围为 5 至 35℃。每次调节 0.5℃")
            if (column and row[column - 1] > value) or (
                index and matrix[index - 1][column] > value
            ):
                raise ValueError("从晴到阴雨、从暖到冷的目标温度不能降低")


def merge_daytime(before: dict[str, Any], submitted: Any) -> dict[str, Any]:
    """Validate a partial change against the exported settings, without mutating either."""
    if not isinstance(submitted, dict) or submitted.keys() - DEFAULT_DAYTIME.keys():
        raise ValueError("天气调温设置包含无效参数")
    values = deepcopy({**before, **submitted})
    if values["mode"] not in ("off", "preview", "auto"):
        raise ValueError("天气调温模式无效")
    if values["preset"] not in (*_PRESETS, "custom"):
        raise ValueError("温度偏好无效")
    if values["matrix"] is not None or values["preset"] == "custom":
        _check_matrix(values["matrix"])
    if not valid_target(values["protection"]):
        raise ValueError("室温保护线范围为 5 至 35℃。每次调节 0.5℃")
    for key in ("weak_lux", "strong_lux"):
        value = values[key]
        if type(value) not in (int, float) or not 0 < value < float("inf"):
            raise ValueError("照度阈值必须为正数")
    if values["strong_lux"] <= 3 * values["weak_lux"]:
        raise ValueError("强光阈值必须大于弱光阈值的 3 倍")
    for key in ("weak_minutes", "strong_minutes"):
        value = values[key]
        if type(value) not in (int, float) or not 15 <= value <= 120 or not value.is_integer():
            raise ValueError("光照持续时间应为 15 至 120 分钟的整数")
        values[key] = int(value)
    if not isinstance(values["early_restore"], bool):
        raise ValueError("提前恢复必须是开关值")
    restore = values["restore_time"]
    if not isinstance(restore, str) or not re.fullmatch(
        r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", restore
    ):
        raise ValueError("提前恢复时间应为 HH:MM")
    for key in ("weather_entity", "backup_entity", "lux_entity"):
        if values[key] == "":
            values[key] = None
        if values[key] is not None and not isinstance(values[key], str):
            raise ValueError("天气调温实体无效")
    if values["backup_entity"] and values["backup_entity"] == values["weather_entity"]:
        raise ValueError("备用预报不能与主预报相同")
    if values["mode"] != "off" and (not values["weather_entity"] or not values["lux_entity"]):
        raise ValueError("启用天气调温需要逐小时预报和阳台照度")
    return values
