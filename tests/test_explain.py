"""End-user reasons from pure engine decisions, independent of Home Assistant."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

import pytest
from _engine_loader import load_engine

explain = load_engine("explain")
models = load_engine("models")
heat = load_engine("heat_source")
weather = load_engine("weather_compensator")


def test_explanations_are_pure():
    source = Path(explain.__file__).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            assert not any(alias.name.startswith("homeassistant") for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("homeassistant")
    assert not any(call in source for call in ("datetime.now(", "datetime.utcnow(", "time.time("))


def heat_summary(state=None, *reasons, mode="coordinate", active=(), unknown=(), grace=None):
    decision = heat.HeatSourceDecision(state, "none", None, None, 29.2, reasons) if state else None
    return explain.explain_heat_source(
        decision,
        control_mode=mode,
        active_zone_names=active,
        unknown_zone_names=unknown,
        grace_remaining=grace,
    )


def test_heat_modes_and_unavailable_sources():
    assert "首次" in heat_summary()
    assert "观察" in heat_summary(mode="observe")
    assert "暂停" in heat_summary(mode="paused")
    assert "宽限期" in heat_summary("observe", grace=12)
    assert "锅炉失联" in heat_summary("degraded", "entity_unavailable")
    room_failure = heat_summary("degraded", "communication_degraded", unknown=["书房"])
    assert "书房" in room_failure and "锅炉失联" not in room_failure


@pytest.mark.parametrize(
    ("state", "reason", "phrase"),
    [
        ("idle", "demand_debounce", "启动消抖"),
        ("idle", "minimum_off_time", "最小停机间隔"),
        ("prepare", "valve_preopen_wait", "阀门预开"),
        ("heating", "demand_debounce", "关闭消抖"),
        ("satisfied", "pump_overrun", "后循环"),
    ],
)
def test_heat_waits(state, reason, phrase):
    active = ["客厅"] if state == "idle" else []
    summary = heat_summary(state, reason, active=active)
    assert phrase in summary and "30 秒" in summary


def test_heat_demands_and_gates():
    assert "无采暖需求" in heat_summary("idle")
    assert "无采暖需求" in heat_summary("idle", "demand_debounce")
    assert "语义未核验" in heat_summary("observe", "heat_source_semantics_unverified")
    assert "最小流量未核验" in heat_summary("idle", "boiler_min_flow_unverified")
    assert "客厅、主卧" in heat_summary("heating", active=["客厅", "主卧"])
    assert "已撤销" in heat_summary("satisfied")


@pytest.mark.parametrize(
    ("control", "mode", "apply", "phrase"),
    [
        ("observe", "apply", True, "观察模式未写入"),
        ("paused", "apply", True, "暂停模式未写入"),
        ("coordinate", "suggest", False, "仅建议未写入"),
        ("coordinate", "apply", True, "允许下发"),
        ("coordinate", "apply", False, "节流或滞回内暂不下发"),
    ],
)
def test_supply_chain_and_permission(control, mode, apply, phrase):
    result = weather.CompensationResult(
        39, 9, "valid", (), apply, base_suggested=40, feedback_trim=-1
    )
    summary = explain.explain_supply(
        result, control_mode=control, weather_mode=mode, boiler_supply=44, boiler_min_temp=40
    )
    for part in (
        "室外 9.0℃",
        "曲线 40.0℃",
        "室温闭环 -1.0℃",
        "= 39.0℃",
        "下限 40℃",
        "44.0℃",
        phrase,
    ):
        assert part in summary


def test_supply_fallback_and_clamping():
    kwargs = {"control_mode": "coordinate", "weather_mode": "apply", "boiler_supply": None}
    assert "首次" in explain.explain_supply(None, **kwargs)
    stale = weather.CompensationResult(42, None, "stale", (), False)
    assert "维持上次安全建议水温 42.0℃" in explain.explain_supply(stale, **kwargs)
    missing = weather.CompensationResult(None, None, "unavailable", (), False)
    assert "暂无建议水温" in explain.explain_supply(missing, **kwargs)
    clamped = weather.CompensationResult(
        40, 12, "valid", ("room_feedback_conflict_frozen",), False, 40, -1
    )
    message = explain.explain_supply(clamped, **kwargs)
    assert "限幅" in message and "冷热冲突" in message


@pytest.mark.parametrize(
    ("policy", "label"),
    [("next_schedule", "下个日程节点"), ("fixed_duration", "固定时长"), ("indefinite", "一直保持")],
)
def test_manual_zone(policy, label):
    zone = models.ZoneState("room", "climate.room", current_temperature=21.2)
    zone.manual_override = models.ManualOverride(22, datetime(2026, 1, 1, tzinfo=UTC), policy)
    decision = models.SetpointDecision("room", 22, 22, "manual")
    message = explain.explain_zone(zone, decision, demanding=True)
    assert all(token in message for token in ("手动覆盖 22.0℃", label, "当前 21.2℃", "正在要热"))


@pytest.mark.parametrize(
    ("mode", "label"), [("comfort", "舒适"), ("eco", "节能"), ("away", "外出")]
)
def test_fixed_zone(mode, label):
    zone = models.ZoneState("room", "climate.room", mode=mode, current_temperature=22.1)
    decision = models.SetpointDecision("room", 22, 22, "fixed_mode")
    message = explain.explain_zone(zone, decision, demanding=False)
    assert all(token in message for token in ("固定模式", label, "22.0℃", "已达标"))


def test_zone_adjustments_and_feedback():
    zone = models.ZoneState("room", "climate.room", auto_adjustments={"aux_load": 0.5})
    assert "首次" in explain.explain_zone(zone, None, demanding=False)
    combined = models.SetpointDecision("room", 22.5, 21, "cold_adjustment", adjustment_delta=1.5)
    message = explain.explain_zone(zone, combined, demanding=False)
    assert all(
        token in message
        for token in ("日程 21.0℃", "寒潮 +1.0℃", "辅助热负载 +0.5℃", "22.5℃", "反馈不可用")
    )
    zone.current_temperature = 20
    for source in ("schedule", "aux_load"):
        decision = models.SetpointDecision("room", 21.5, 21, source, adjustment_delta=0.5)
        message = explain.explain_zone(zone, decision, demanding=False)
        assert "辅助热负载 +0.5℃" in message and "低于目标" in message
    zone.feedback_quality = "unavailable"
    assert "反馈不可用" in explain.explain_zone(zone, combined, demanding=False)
