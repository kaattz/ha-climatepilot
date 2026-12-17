"""Permission-scoped heating advice. No access to devices, wall clock or storage."""

# Chinese punctuation in the built-in panel messages.
# ruff: noqa: RUF001

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .daily_summary import DAY, DailySummary, Room, Row, Run, joint_key, number


@dataclass(frozen=True, slots=True)
class Calibration:
    """Optional validated thresholds. No deployment calibration means counts only."""

    min_cycles: int
    frequent_ratio: float
    min_difference: float

    def __post_init__(self) -> None:
        if (
            self.min_cycles < 1
            or not 0 < self.frequent_ratio <= 1
            or not 0 < self.min_difference <= 1
        ):
            raise ValueError("Invalid short-cycle calibration")


_LABEL = {
    "ok": "温度达标",
    "cold": "偏冷",
    "hot": "偏高",
    "off": "已关闭",
    "unknown": "读数待确认",
    "pending": "设定待确认",
    "transition": "设定过渡中",
}
_ADVICE = {
    "ok": "以温控器实际设定为准。",
    "off": "房间关闭，暂停舒适评估。",
    "unknown": "检查温控器和室温回读。",
    "pending": "请核对温控器实际设定并等待回读。",
    "transition": "等设定稳定后再判断。",
    "hot": "请先检查日程、实际设定和手动覆盖。",
    "cold": "请检查实际设定、请求和房间供暖情况。",
}
_EXCLUSIONS = {
    "unknown": "资料不全",
    "fault": "燃烧故障",
    "change": "条件变化",
    "changed": "来源变化",
    "unconfirmed": "回路待确认",
    "unbound": "未绑定",
    "conflict": "回路冲突",
    "none": "无请求",
    "late": "事件乱序",
    "burn_late": "采暖事件乱序",
    "mixed": "短烧统计口径混合",
    "limit": "超出每日分组上限",
    "source": "口径不同",
    "incomplete": "周期不完整",
}


@dataclass(frozen=True, slots=True)
class Access:
    ids: set[str]
    check: Callable[[str], bool] | None

    def allows(self, source: str | None) -> bool:
        return self.check is None or bool(source and self.check(source))

    def room(self, key: str, rec: Row) -> bool:
        return (
            key in self.ids
            and bool(rec.get("source"))
            and not rec.get("mixed")
            and self.allows(rec.get("source"))
            and (not rec.get("request_source") or self.allows(rec["request_source"]))
            and (not rec.get("current_source") or self.allows(rec["current_source"]))
        )

    def all_rooms(self, row: Row) -> bool:
        return all(self.room(k, r) for k, r in row["rooms"].items())


def _room_day(r: Row, length: float) -> Row:
    labels = []
    for name, title in (("cold", "偏冷"), ("hot", "超温")):
        marks = [
            text
            for key, text in (("new", "当天新发"), ("carry", "跨日持续"))
            if r.get(name + "_" + key)
        ]
        if marks or r[name]:
            labels.append(title + " · " + ("、".join(marks) or "未达持续门槛"))
    missing = []
    if r["unknown"]:
        missing.append("回读缺失")
    if r["pending"]:
        missing.append("设定待确认")
    if r["transition"]:
        missing.append("过渡期")
    if r["cold_unknown"]:
        missing.append("部分请求未知")
    if sum(r[k] for k in ("seconds", "off", "pending", "unknown", "transition")) + 0.001 < length:
        missing.append("观测有缺口")
    if not r["seconds"] and r["off"]:
        labels.append("房间关闭")
    if not labels and not r["seconds"]:
        labels.append("资料不足")
    return {
        "seconds": r["seconds"],
        "percent": r["ok"] * 100 / r["seconds"] if r["seconds"] else None,
        "cold": r["cold"],
        "hot": r["hot"],
        "label": " · ".join(labels),
        "reason": "、".join(missing),
    }


def _meter(info: Row, today: bool, summary: DailySummary) -> Row:
    reason = ""
    if info.get("changed"):
        reason = "表计或单位发生变化"
    elif info.get("reset"):
        reason = "气表已重置或读数回退"
    elif "start" not in info or (not today and not info.get("end")):
        reason = "缺少午夜气表读数"
    return {
        "gas": None if reason else round(info["value"] - info["start"], 9),
        "gas_unit": info.get("unit"),
        "gas_reason": reason,
        "gas_at": datetime.fromtimestamp(info["at"], summary.timezone).isoformat()
        if "at" in info
        else None,
    }


def _cycle_blocker(row: Row) -> str | None:
    if row.get("burn_late"):
        return "burn_late"
    return "mixed" if row.get("burn_key_mixed") else None


def _day(summary: DailySummary, access: Access, d: date, ts: float, today: bool) -> Row:
    row = summary.days.get(d.isoformat())
    result = {"date": d.isoformat(), "today": today, "rooms": {}, "missing": not row, "reason": ""}
    if not row:
        result["reason"] = "暂无观测记录"
        return result
    length = (ts - summary._midnight(d)) if today else row["length"]
    result["rooms"] = {
        k: _room_day(r, length) for k, r in row["rooms"].items() if access.room(k, r)
    }
    for name, title in (("heating", "采暖"), ("dhw", "生活热水")):
        sig = row[name]
        if sig.get("mixed"):
            continue
        if sig.get("state") == "unbound" and not sig.get("source"):
            result[name] = None
            result[name + "_label"] = title + " · 未绑定"
            continue
        if not access.allows(sig.get("source")):
            continue
        known = sig["known"]
        label = []
        if sig["fault"]:
            label.append(f"故障 {sig['fault'] / 60:.1f} 分钟")
        if sig.get("state") in ("unbound", "unconfirmed", "conflict"):
            label.append(_EXCLUSIONS[sig["state"]])
        if not known:
            label.append("无有效观测")
        elif known + 0.001 < length:
            label.append(f"部分覆盖 {known / 60:.1f} 分钟")
        result[name] = (
            sig["burn"]
            if sig["burn"] or (known and known + 0.001 >= length and not sig["fault"])
            else None
        )
        if name == "heating":
            if blocker := _cycle_blocker(row):
                label.append(_EXCLUSIONS[blocker] + "，已排除该日周期")
                result.update(short=None, cycles=None)
                if blocker == "burn_late":
                    result[name] = None
            else:
                result.update(short=row["short"], cycles=row["cycles"])
            if incomplete := row["excluded"].get("incomplete"):
                label.append(f"排除不完整周期 {incomplete} 个")
        result[name + "_label"] = title + " · " + "、".join(label) if label else ""
    if not row.get("outdoor_mixed") and access.allows(row.get("outdoor_source")):
        seconds = row["outdoor_seconds"]
        result["outdoor"] = row["outdoor_sum"] / seconds if seconds else None
        result["outdoor_seconds"] = seconds
    gas = row["gas"]
    if (
        gas.get("source")
        and access.allows(gas["source"])
        and not gas.get("multiple")
        and all(access.allows(src) for src in gas.get("replacements", ()))
    ):
        result.update(_meter(gas, today, summary))
    reasons = []
    if row["observed"] + 0.001 < length:
        reasons.append("资料不足，部分时段未观测")
    if row.get("joint_limited") and access.all_rooms(row):
        reasons.append("共同异常记录已达上限，部分房间组合证据不足")
    result["reason"] = " · ".join(reasons)
    return result


def _compare(group: Row, calibration: Calibration | None) -> str:
    single = group["single"]
    multi = group["multi"]
    n = min(single["cycles"], multi["cycles"])
    if not n:
        return "缺少相同条件的另一组周期"
    if calibration is None:
        return "对比门槛未标定"
    if n < calibration.min_cycles:
        return "样本不足"
    diff = single["short"] / single["cycles"] - multi["short"] / multi["cycles"]
    if abs(diff) < calibration.min_difference:
        return "差异未达到门槛"
    group["higher"] = "single" if diff > 0 else "multi"
    return "仅此条件下，" + ("单区" if diff > 0 else "多区") + "短烧占比较高"


def _counts() -> Row:
    return {"short": 0, "cycles": 0}


def _window(
    s: DailySummary, access: Access, today: date, grouped: bool, cal: Calibration | None
) -> Row:
    size = 30 if grouped else 7
    result = {
        "start": (today - timedelta(days=size)).isoformat(),
        "end": (today - DAY).isoformat(),
        "days": 0,
        "gap_seconds": 0,
        **_counts(),
    }
    groups = {}
    if grouped:
        result.update(single=_counts(), multi=_counts())
    reasons = Counter()
    for i in range(1, size + 1):
        d = today - i * DAY
        row = s.days.get(d.isoformat())
        if (
            not row
            or not access.allows(row["heating"].get("source"))
            or row["heating"].get("mixed")
        ):
            result["gap_seconds"] += s._midnight(d + DAY) - s._midnight(d)
            continue
        if grouped and (
            not access.all_rooms(row)
            or row.get("outdoor_mixed")
            or not access.allows(row.get("outdoor_source"))
        ):
            result["gap_seconds"] += row["length"]
            continue
        reasons.update(row["excluded"])
        blocker = _cycle_blocker(row)
        if (
            blocker
            or row.get("burn_key") != s.burn_key
            or (
                grouped
                and (
                    row.get("group_key_mixed")
                    or row.get("group_key") != s.group_key
                    or row.get("unmatched")
                )
            )
        ):
            reasons[blocker or row.get("unmatched", "source")] += row["cycles"]
            result["gap_seconds"] += row["length"]
            continue
        result["gap_seconds"] += max(0, row["length"] - row["heating"]["known"])
        if not grouped:
            result["short"] += row["short"]
            result["cycles"] += row["cycles"]
            result["days"] += int(row["heating"]["known"] > 0)
            continue
        included = 0
        for kind in ("unknown", "change", "none"):
            reasons[kind] += row["counts"].get(kind, [0, 0])[1]
        for key, g in row["groups"].items():
            group = groups.setdefault(
                key, {"label": g["label"], "single": _counts(), "multi": _counts()}
            )
            for mode in ("single", "multi"):
                quick, total = g[mode]
                included += total
                for target in (result, group[mode], result[mode]):
                    target["short"] += quick
                    target["cycles"] += total
        result["days"] += int(included > 0)
    result["excluded"] = sum(reasons.values())
    result["ratio"] = result["short"] / result["cycles"] if result["cycles"] else None
    notes = []
    if result["gap_seconds"] > 0:
        notes.append(f"观测缺口 {result['gap_seconds'] / 3600:.1f} 小时")
    notes.extend(f"{_EXCLUSIONS.get(k, '资料不全')} {n} 个" for k, n in reasons.items() if n)
    if grouped:
        for group in groups.values():
            group["reason"] = _compare(group, cal)
        result["groups"] = list(groups.values())
        notes.append("只在同条件内比较，合计数不代表趋势")
        if not any(g["single"]["cycles"] and g["multi"]["cycles"] for g in groups.values()):
            notes.append("缺少可比的单区和多区周期")
    if cal is None:
        notes.append("判断门槛未标定，仅列事实")
    elif not grouped:
        if result["cycles"] < cal.min_cycles:
            notes.append("完整周期不足")
        else:
            result["frequent"] = result["ratio"] >= cal.frequent_ratio
    result["reason"] = " · ".join(notes)
    return result


def _fact(room: Room, run: Run, raw: Row, ts: float, s: DailySummary) -> Row:
    start = {"ok": run.okay, "hot": run.hot, "cold": run.cold}.get(room.status)
    seconds = ts - start if start is not None else 0
    request_seconds = ts - run.request if run.request is not None else 0
    label = _LABEL[room.status]
    advice = _ADVICE[room.status]
    if room.status in ("unknown", "pending"):
        if ts >= raw["until"]:
            advice = (
                "房间观测已过期，请检查上报。"
                if room.current_source
                else "温控器读数已过期，请检查上报。"
            )
        elif (
            room.current_source
            and ts >= raw["current_until"]
            and room.on
            and room.target is not None
        ):
            advice = "室温读数已过期，请检查室温传感器上报。"
        elif raw.get("problem"):
            advice = raw["problem"]
    sustained = False
    if room.status in ("cold", "hot"):
        sustained = seconds >= s.limits[room.status + "_seconds"]
        label = ("持续" if sustained else "暂时") + label
        if room.status == "cold":
            if room.request is None:
                advice = "请先检查请求信号。"
            elif not room.request:
                advice = "请先检查温控器、实际设定和日程。"
            elif not sustained:
                advice = "请继续观察室温和供暖请求。"
    if start is not None and room.status != "ok":
        advice = f"已持续 {int(seconds // 60)} 分钟。" + advice
    modes = [
        title
        for key, title in (("manual", "手动覆盖"), ("fixed", "固定目标"), ("aux", "辅助负载"))
        if raw.get(key)
    ]
    if modes:
        advice = "、".join(modes) + "。" + advice
    return {
        "status": room.status,
        "current": room.current,
        **({"current_source": room.current_source} if room.current_source else {}),
        "target": room.target,
        "on": room.on,
        "request": room.request,
        "name": raw.get("name"),
        "plan": number(raw.get("plan")),
        "label": label,
        "advice": advice,
        "seconds": seconds,
        "request_seconds": request_seconds,
        "sustained": sustained,
    }


def _streak(
    s: DailySummary, today: date, ids: list[str], kind: str, access: Access, *, linked: bool = False
) -> tuple[list[str], int]:
    """Keep rooms sharing the same consecutive dates, without enumerating subsets."""
    counts = dict.fromkeys(ids, 0)
    selected = []
    best = common = 0
    for offset in range(1, 8):
        day = today - offset * DAY
        row = s.days.get(day.isoformat())
        if not row or row["observed"] + 0.001 < row["length"]:
            counts = dict.fromkeys(ids, 0)
            continue
        if kind == "cold" and len(ids) > 1:
            members = sorted(ids)
            event = row["joint"].get(joint_key(row["joint"], kind, members), {})
            if event.get("first") != day.isoformat() or event.get("members") != members:
                counts = dict.fromkeys(ids, 0)
                continue
        if linked and (
            row.get("control_mixed")
            or row.get("burn_late")
            or row.get("control") != s.control
            or s.changed is None
            or s._midnight(day) < s.changed
            or not access.allows(row["heating"].get("source"))
        ):
            counts = dict.fromkeys(ids, 0)
            continue
        for k in ids:
            r = row["rooms"].get(k)
            if (
                not r
                or not access.room(k, r)
                or r.get("policy") != s.rooms[k].policy
                or r.get("changed")
                or r["unknown"]
                or r["pending"]
                or r["seconds"] + r["off"] + r["transition"] + 0.001 < row["length"]
                or not r.get(kind + "_new")
                or (linked and not r.get("linked"))
            ):
                counts[k] = 0
            else:
                counts[k] += 1
        common = max(common, min(counts.values()))
        if kind == "hot":
            group = [k for k in ids if counts[k] >= 3]
            if len(group) >= 2:
                days = min(counts[k] for k in group)
                if (len(group), days) > (len(selected), best):
                    selected, best = group, days
    return (selected, best) if selected else (ids, common)


def _finding(
    category: str,
    code: str,
    summary: str,
    advice: str,
    ids: list[str],
    reason: str = "",
    evidence: str = "",
    repeat: bool = False,
) -> Row:
    return {
        "category": category,
        "code": code,
        "summary": summary,
        "advice": advice,
        "rooms": ids,
        "reason": reason,
        "evidence": evidence,
        "repeat": repeat,
    }


def _diagnose(
    s: DailySummary,
    today: date,
    ts: float,
    access: Access,
    facts: Row,
    all_visible: bool,
    week: Row | None,
    history: bool,
    can_advise: bool,
) -> list[Row]:
    if not facts:
        return [
            _finding("insufficient", "no_rooms", "暂无可评估的房间", "请核对房间配置和权限。", [])
        ]
    if all_visible and all(not r["on"] and r["on"] is not None for r in facts.values()):
        return [_finding("paused", "all_off", "房间已关闭，暂停评估", "", list(facts))]
    cold = [k for k, r in facts.items() if r["status"] == "cold" and r["sustained"]]
    hot = [k for k, r in facts.items() if r["status"] == "hot" and r["sustained"]]
    unknown = [k for k, r in facts.items() if r["status"] in ("unknown", "pending")]
    items = []
    if unknown:
        items.append(
            _finding(
                "insufficient",
                "readback",
                "房间回读待确认",
                "请核对温控器的状态、实际设定和室温。",
                unknown,
            )
        )
    if not all_visible:
        for k in cold + hot:
            items.append(
                _finding("observation", "room_only", facts[k]["label"], facts[k]["advice"], [k])
            )
        return items
    if cold and hot:
        items.append(
            _finding(
                "observation",
                "conflict",
                "房间冷热不一致，请先核对设定和请求",
                "先查偏冷房间的请求和设定，再查偏热房间的日程及手动覆盖。",
                cold + hot,
                "不建议调整全屋水温。",
            )
        )
    elif cold:
        unset = [k for k in cold if s.rooms[k].request is None]
        idle = [k for k in cold if s.rooms[k].request is False]
        demand = [
            k
            for k in cold
            if s.runs[k].calling is not None and ts - s.runs[k].calling >= s.limits["cold_seconds"]
        ]
        compared = any(
            run.okay is not None and ts - run.okay >= s.limits["cold_seconds"]
            for run in s.runs.values()
        )
        category = "multi_cold" if len(cold) > 1 else "local_cold" if compared else "observation"
        reason = "" if category != "observation" else "缺少同期达标的对照房间。"
        if unset:
            code, advice = "request_unknown", "请先核对偏冷房间的请求信号。"
        elif idle:
            code, advice = "thermostat", "先检查未请求房间的温控器、实际设定和日程。"
        elif len(demand) >= 2:
            code, advice = "common_heat", "请核对实际采暖燃烧和供水回读。"
        elif len(cold) > 1 or not demand:
            code, advice = (
                "wait_for_heat",
                "共同请求时长不足，请继续观察。" if len(cold) > 1 else "请求刚开始，请继续观察。",
            )
        else:
            code, advice = "room_heat", "请检查该房间的温控器与供暖情况。"
        common = min(facts[k]["seconds"] for k in cold)
        evidence = f"持续偏冷 {int(common // 60)} 分钟"
        if len(demand) >= 2:
            duration = min(ts - s.runs[k].calling for k in demand)
            evidence += f"，其中 {len(demand)} 间共同请求 {int(duration // 60)} 分钟"
            if idle or unset:
                advice += "再核对持续请求房间的采暖燃烧和供水回读。"
        count = _streak(s, today, cold, "cold", access)[1] if history else 0
        items.append(
            _finding(
                category,
                code,
                f"{len(cold)} 间房持续偏冷",
                advice,
                cold,
                reason,
                evidence,
                count >= 3,
            )
        )
    elif hot:
        supported = [
            k
            for k in hot
            if s.runs[k].linked
            and not s.rooms[k].restricted
            and (not s.rooms[k].current_source or s.rooms[k].request is not None)
        ]
        eligible = (
            history
            and can_advise
            and week is not None
            and not unknown
            and s.frame.get("can_lower") is True
            and len(supported) >= 2
            and not s.days.get(today.isoformat(), {}).get("burn_late")
        )
        if eligible:
            scope, repeats = _streak(s, today, supported, "hot", access, linked=True)
            eligible = repeats >= 3
        if not eligible:
            scope, repeats = _streak(s, today, hot, "hot", access) if history else (hot, 0)
        code = "check_curve" if eligible else "check_rooms"
        explanation = (
            "已核实本次及连续三日各房的请求与采暖燃烧重叠。"
            if eligible
            else "当前缺少连续供暖证据或调温条件不满足。"
        )
        advice = (
            "可评估天气补偿曲线，先核对舒适目标。"
            if eligible
            else "请先检查实际设定、日程和手动覆盖。"
        )
        items.append(
            _finding(
                "overheat" if len(scope) > 1 else "observation",
                code,
                f"{len(scope)} 间房持续偏高",
                advice,
                scope,
                explanation,
                f"近 7 日最多连续 {repeats} 个合格日" if repeats else "",
                repeats >= 3,
            )
        )
        for k in hot:
            if k not in scope:
                items.append(
                    _finding(
                        "observation",
                        "room_only",
                        facts[k]["label"],
                        facts[k]["advice"],
                        [k],
                        repeat=_streak(s, today, [k], "hot", access)[1] >= 3,
                    )
                )
    if week and week.get("frequent"):
        items.append(
            _finding(
                "short_cycle",
                "frequent",
                "近期采暖短烧较频繁",
                "请对照各房间的供暖时段，必要时请专业人员核查设备与水路。",
                [],
                "不凭短烧建议调温。",
                f"{week['start']} 至 {week['end']} · {week['short']}/{week['cycles']}",
            )
        )
    if not items:
        active = [r for r in facts.values() if r["on"] is not False]
        if any(r["request"] is None for r in active):
            items.append(
                _finding(
                    "insufficient",
                    "request_unknown",
                    "请求信号待确认",
                    "请检查温控器或独立请求实体。",
                    [],
                )
            )
        elif (
            active
            and all(
                r["status"] == "ok" and r["seconds"] >= s.limits["cold_seconds"] for r in active
            )
            and week
            and week.get("frequent") is False
            and not week["gap_seconds"]
        ):
            items.append(
                _finding(
                    "healthy",
                    "comfortable",
                    "已评估房间近期温度达标",
                    "当前无需处理。",
                    list(facts),
                )
            )
        else:
            items.append(
                _finding(
                    "insufficient",
                    "observe",
                    "正在积累有效观测",
                    "请查看各房间的实际设定和请求。",
                    [],
                )
            )
    return items


def report(
    summary: DailySummary,
    now: datetime,
    *,
    visible: set[str] | None = None,
    can_read: Callable[[str], bool] | None = None,
    history: bool = True,
    can_advise: bool = True,
    calibration: Calibration | None = None,
) -> Row:
    """Read a consistent view. All detailed records pass source checks before use."""
    s = summary.project(now)
    ts = now.timestamp()
    today = now.astimezone(s.timezone).date()
    access = Access(set(s.rooms) if visible is None else visible, can_read)
    facts = {}
    for key, room in s.rooms.items():
        raw = s.frame["rooms"][key]
        if access.room(key, raw):
            facts[key] = _fact(room, s.runs[key], raw, ts, s)
    full = set(s.rooms) == set(facts)
    # Historical permission cannot substitute for permission on today's binding.
    access = Access(set(facts), can_read)
    days = []
    short = {}
    if history:
        days = [_day(s, access, today - offset * DAY, ts, not offset) for offset in range(8)]
        if access.allows(s.heating.source):
            short["week"] = _window(s, access, today, False, calibration)
            if full and access.allows(s.frame.get("outdoor_source")):
                short["month"] = _window(s, access, today, True, calibration)
    items = _diagnose(s, today, ts, access, facts, full, short.get("week"), history, can_advise)
    for item in items:
        if item["category"] == "short_cycle":
            week = short["week"]
            item.update(
                start=week["start"],
                end=week["end"],
                numerator=week["short"],
                denominator=week["cycles"],
            )
        else:
            # Common duration and affected count within this authorized view only.
            duration = min((facts[k]["seconds"] for k in item["rooms"]), default=0)
            item.update(
                start=datetime.fromtimestamp(ts - duration, s.timezone).isoformat(),
                end=now.astimezone(s.timezone).isoformat(),
                numerator=len(item["rooms"]),
                denominator=len(facts),
            )
    return {"rooms": facts, "items": items, "days": days, "short": short}
