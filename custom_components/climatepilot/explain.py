"""Short, deterministic descriptions of the controller's decisions."""

# Full-width punctuation is intentional in the Chinese UI strings.
# ruff: noqa: RUF001

from __future__ import annotations

from collections.abc import Sequence
from math import ceil

from . import const as c
from .heat_source import HeatSourceDecision
from .models import SetpointDecision, ZoneState
from .weather_compensator import CompensationResult

_POLICIES = {
    c.OVERRIDE_NEXT_SCHEDULE: "下个日程节点",
    c.OVERRIDE_FIXED_DURATION: "固定时长",
    c.OVERRIDE_INDEFINITE: "一直保持",
}
_MODES = {c.ZONE_MODE_COMFORT: "舒适", c.ZONE_MODE_ECO: "节能", c.ZONE_MODE_AWAY: "外出"}


def _remaining(seconds: float | None) -> str:
    return "" if seconds is None else f"，还需 {max(0, ceil(seconds))} 秒"


def explain_heat_source(
    decision: HeatSourceDecision | None,
    *,
    control_mode: str,
    active_zone_names: Sequence[str],
    unknown_zone_names: Sequence[str],
    grace_remaining: float | None = None,
) -> str:
    """Describe demand and the gate or timer currently controlling the heat request."""
    reasons = decision.reason_codes if decision else ()
    if control_mode == c.CONTROL_MODE_PAUSED:
        if c.REASON_ENTITY_UNAVAILABLE in reasons:
            return "暂停模式，锅炉失联，尚未撤销采暖请求"
        return "暂停模式，停止协调采暖"
    if decision and decision.state == c.FSM_DEGRADED:
        faults = []
        if c.REASON_ENTITY_UNAVAILABLE in reasons:
            faults.append("锅炉失联")
        if unknown_zone_names:
            faults.append("分区失联（" + "、".join(unknown_zone_names) + "）")
        return "降级运行，" + ("，".join(faults) or "设备反馈不可用")
    if control_mode != c.CONTROL_MODE_COORDINATE:
        return "观察模式，仅监测，不控制锅炉"
    if grace_remaining is not None and grace_remaining > 0:
        return "启动宽限期" + _remaining(grace_remaining)
    if decision is None:
        return "等待首次采暖评估"

    gates = []
    if c.REASON_HEAT_SOURCE_SEMANTICS_UNVERIFIED in reasons:
        gates.append("锅炉控制语义未核验")
    if c.REASON_BOILER_MIN_FLOW_UNVERIFIED in reasons:
        gates.append("最小流量未核验")
    if gates:
        return "，".join(gates) + "，暂不启动采暖"
    wait = _remaining(decision.wait_seconds)
    demand = "、".join(active_zone_names) + "正在要热" if active_zone_names else ""
    if decision.state == c.FSM_PREPARE:
        return "阀门预开中" + wait
    if decision.state == c.FSM_HEATING:
        if c.REASON_DEMAND_DEBOUNCE in reasons:
            return "需求已消失，等待关闭消抖" + wait
        if c.REASON_MIN_ON_TIME in reasons:
            return "分区反馈不完整，等待最小运行时间" + wait
        return (demand + "，" if demand else "") + "维持采暖请求"
    if decision.state == c.FSM_SATISFIED:
        if c.REASON_PUMP_OVERRUN in reasons:
            return "水泵后循环" + wait
        return "需求已满足，已撤销采暖请求"
    if decision.state == c.FSM_OBSERVE:
        return "观察模式，仅监测，不控制锅炉"
    if c.REASON_MIN_OFF_TIME in reasons:
        return "等待最小停机间隔" + wait
    if c.REASON_DEMAND_DEBOUNCE in reasons and demand:
        return demand + "，等待启动消抖" + wait
    return "当前无采暖需求"


def explain_supply(
    compensation: CompensationResult | None,
    *,
    weather_mode: str,
    control_mode: str,
    boiler_supply: float | None,
    boiler_min_temp: float | None = None,
    execution_status: str | None = None,
) -> str:
    """Show the weather calculation and permissions, without claiming a successful write."""
    if compensation is None:
        return "等待首次天气补偿评估"
    target = compensation.suggested
    if compensation.quality != c.FEEDBACK_VALID or compensation.outdoor is None or target is None:
        fallback = "暂无建议水温" if target is None else f"维持上次安全建议水温 {target:.1f}℃"
        return f"室外温度不可用或已过期，{fallback}"

    base = compensation.base_suggested
    trim = compensation.feedback_trim
    text = f"室外 {compensation.outdoor:.1f}℃ → 曲线 {base if base is not None else target:.1f}℃"
    if trim:
        text += f" + 室温闭环 {trim:+.1f}℃"
    # The displayed baseline is clamped. Trimming happens before clamping,
    # so an equality would be misleading at the ends of the curve.
    if base is not None and abs(base + trim - target) > 1e-9:
        text += f" → 曲线限幅后 {target:.1f}℃"
    else:
        text += f" = {target:.1f}℃"
    if boiler_min_temp is not None and target <= boiler_min_temp:
        text += f"（受锅炉下限 {boiler_min_temp:g}℃ 限制）"
    if compensation.executable_suggested is not None:
        text += f" → 可设 {compensation.executable_suggested:g}℃"
    if c.REASON_FEEDBACK_CONFLICT in compensation.reason_codes:
        text += "，房间冷热冲突，冻结微调"
    if boiler_supply is not None:
        text += f"，锅炉设定 {boiler_supply:.1f}℃"
    if control_mode == c.CONTROL_MODE_PAUSED:
        status = "暂停模式未写入"
    elif control_mode != c.CONTROL_MODE_COORDINATE:
        status = "观察模式未写入"
    elif execution_status:
        status = execution_status
    elif weather_mode != c.WEATHER_MODE_APPLY:
        status = "仅建议未写入"
    elif compensation.should_apply:
        status = "允许下发"
    else:
        status = "节流或滞回内暂不下发"
    return f"{text}，{status}"


def explain_zone(zone: ZoneState, decision: SetpointDecision | None, *, demanding: bool) -> str:
    """Describe the selected setpoint separately from actual room feedback."""
    if zone.hvac_mode == c.HVAC_MODE_OFF:
        return "温控器已关闭，暂停该区调节与舒适统计"
    if decision is None:
        return "等待首次房间评估"
    target = decision.effective
    if decision.source == c.SOURCE_MANUAL:
        text = f"手动覆盖 {target:.1f}℃"
        if zone.manual_override:
            policy = zone.manual_override.policy
            text += f"（恢复策略：{_POLICIES.get(policy, policy)}）"
    elif decision.source == c.SOURCE_COMPANION:
        text = f"陪伴供暖 {target:.1f}℃（正常目标 {decision.base:.1f}℃）"
    elif decision.source == c.SOURCE_DAYTIME:
        text = f"天气调温 {target:.1f}℃（日程最低 {decision.base:.1f}℃）"
    else:
        if decision.source == c.SOURCE_FIXED_MODE or zone.mode in _MODES:
            source = f"固定模式（{_MODES.get(zone.mode, zone.mode)}）"
        elif decision.source == c.SOURCE_FALLBACK:
            source = "基础设定"
        else:
            source = "日程"
        text = f"{source} {decision.base:.1f}℃"
        # The arbiter keeps the base source for auxiliary load and only
        # reports a combined delta when both corrections apply.
        delta = decision.adjustment_delta
        if decision.source == c.SOURCE_COLD_ADJUSTMENT:
            aux = zone.auto_adjustments.get(c.SOURCE_AUX_LOAD, 0.0)
            text += f" + 寒潮 {delta - aux:+.1f}℃"
        else:
            aux = delta
        if aux:
            text += f" + 辅助热负载 {aux:+.1f}℃"
        if delta or target != decision.base or aux:
            text += f" → {target:.1f}℃"
    if c.REASON_PANEL_WRITEBACK in decision.reason_codes:
        text += f"，温控器回写 {zone.actual_setpoint:.1f}℃，暂停重复下发"
    if zone.feedback_quality != c.FEEDBACK_VALID or zone.current_temperature is None:
        return text + "，反馈不可用"
    if demanding:
        state = "正在要热"
    elif zone.current_temperature < target - zone.tolerance:
        state = "低于目标，未要热"
    else:
        state = "已达标"
    return f"{text}，当前 {zone.current_temperature:.1f}℃，{state}"
