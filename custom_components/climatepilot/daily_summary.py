"""Bounded local-day statistics for the read-only heating observer.

The integration supplies complete snapshots *before* debouncing. Times inside the
observer are absolute seconds. Only date assignment and display use local time.
Snapshots and continuous runs never cross a process restart.
"""

from __future__ import annotations

import json
from copy import copy, deepcopy
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from hashlib import blake2s
from itertools import pairwise
from math import floor, isfinite
from typing import Any

from .const import (
    CIRCUIT_DHW,
    CIRCUIT_HEATING,
    DEFAULT_DEGREE_DAY_BASE_C,
    DEFAULT_OVERHEAT_DELTA,
    DEFAULT_OVERHEAT_DWELL,
    DEFAULT_SHORT_CYCLE_SECONDS,
    DEFAULT_UNDERHEAT_DELTA,
    DEFAULT_UNDERHEAT_DWELL,
)
from .diagnostics_engine import classify_burner_state, is_error_state

GROUP_LIMIT = 32
RETENTION = 30
DAY = timedelta(days=1)
Row = dict[str, Any]


def number(value: Any) -> float | None:
    if type(value) in (int, float) and isfinite(value):
        return float(value)
    return None


def _stamp(value: Any) -> float | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        return value.timestamp() if value.tzinfo is not None else None
    return number(value)


def _key(*values: Any) -> str:
    return blake2s(json.dumps(values, sort_keys=True).encode(), digest_size=12).hexdigest()


def _increment(counts: Row, key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


def joint_key(joint: Row, kind: str, members: list[str]) -> str:
    """Keep the original v1 slot for the first group of each kind."""
    if kind not in joint or joint[kind]["members"] == members:
        return kind
    return _key(kind, members)


def _room_sources(raw: Row) -> list[str | None]:
    """Keep the original policy and comparison keys for rooms without a separate probe."""
    sources = [raw.get("source"), raw.get("request_source")]
    if raw.get("current_source"):
        sources.append(raw["current_source"])
    return sources


@dataclass(frozen=True, slots=True)
class Room:
    source: str | None
    request_source: str | None
    current_source: str | None
    on: bool | None
    request: bool | None
    current: float | None
    target: float | None
    status: str
    policy: str
    manual: bool
    restricted: bool

    @classmethod
    def read(cls, raw: Row, ts: float, limits: Row) -> Room:
        fresh = ts < raw["until"]
        on = raw.get("on") if fresh else None
        request = raw.get("request") if fresh and ts < raw["request_until"] else None
        current = number(raw.get("current")) if ts < raw["current_until"] else None
        target = number(raw.get("target")) if fresh else None
        if raw.get("current_source") and (on is None or raw.get("pending")):
            target = None
        if on is False:
            status = "off"
            request = False
        elif on is not True:
            status = "unknown"
            request = None
        elif raw.get("pending") or target is None:
            status = "pending"
            target = None
        elif current is None:
            status = "unknown"
        elif raw.get("transition"):
            status = "transition"
        elif target - current >= limits["cold"]:
            status = "cold"
        elif current - target >= limits["hot"]:
            status = "hot"
        else:
            status = "ok"
        return cls(
            raw.get("source"),
            raw.get("request_source"),
            raw.get("current_source"),
            on,
            request,
            current,
            target,
            status,
            _key(*_room_sources(raw), raw.get("schedule"), limits),
            bool(raw.get("manual")),
            any(raw.get(key) for key in ("manual", "fixed", "aux")),
        )


@dataclass(frozen=True, slots=True)
class Circuit:
    source: str | None
    key: str
    state: str

    @classmethod
    def read(cls, raw: Row, ts: float, kind: str) -> Circuit:
        source = raw.get("source")
        since = _stamp(raw.get("since"))
        vocab = raw.get("state")
        confirmed = raw.get("confirmed") is True and (since is None or since <= ts)
        if not source:
            state = "unbound"
        elif not confirmed:
            state = "unconfirmed"
        elif ts >= raw["until"]:
            state = "unknown"
        elif is_error_state(vocab):
            state = "fault"
        else:
            burning, reported, known = classify_burner_state(vocab, circuit=kind)
            if not known:
                state = "unknown"
            elif burning:
                state = "on" if reported == kind else "conflict"
            else:
                state = "off"
        return cls(source, _key(source, confirmed, since), state)


@dataclass(slots=True)
class Run:
    """Transient per-room evidence. Rebuilt from observations, never restored."""

    cold: float | None = None
    hot: float | None = None
    calling: float | None = None
    request: float | None = None
    okay: float | None = None
    overlap: float | None = None
    linked: bool = False

    def update(self, room: Room, ts: float) -> None:
        for name, active in (
            ("cold", room.status == "cold"),
            ("hot", room.status == "hot"),
            ("okay", room.status == "ok"),
            ("request", room.request is True),
            ("calling", room.status == "cold" and room.request is True),
        ):
            if not active:
                setattr(self, name, None)
            elif getattr(self, name) is None:
                setattr(self, name, ts)
        if self.hot is None or room.restricted:
            self.linked = False
        if room.restricted or room.status not in ("hot", "cold", "ok"):
            self.overlap = None


def _empty_room(room: Room) -> Row:
    return {
        "source": room.source,
        "request_source": room.request_source,
        **({"current_source": room.current_source} if room.current_source else {}),
        "policy": room.policy,
        "seconds": 0,
        "ok": 0,
        "hot": 0,
        "cold": 0,
        "cold_on": 0,
        "cold_off": 0,
        "cold_unknown": 0,
        "request": 0,
        "manual": 0,
        "off": 0,
        "unknown": 0,
        "pending": 0,
        "transition": 0,
        "overlap": 0,
    }


def _empty_signal() -> Row:
    return {"known": 0, "burn": 0, "fault": 0}


@dataclass(slots=True)
class Cycle:
    start: float
    members: tuple[str, ...] | None = None
    condition: str | None = None
    rejected: str | None = None
    label: str = ""

    def track(
        self, rooms: dict[str, Room], outdoor: float | None, local: datetime, group_source: str
    ) -> None:
        if any(
            r.on is None or r.request is None or (r.on and r.target is None) for r in rooms.values()
        ):
            self.rejected = "unknown"
            return
        if self.rejected == "unknown":
            return
        members = tuple(sorted(k for k, r in rooms.items() if r.request))
        if self.members is not None and self.members != members:
            self.rejected = "change"
        self.members = members
        if outdoor is None:
            self.rejected = "unknown"
            return
        band = floor(outdoor / 2) * 2
        slot = local.hour // 4 * 4
        targets = sorted((k, r.target) for k, r in rooms.items() if r.on)
        group = _key(group_source, targets, band, slot)
        if self.condition and self.condition != group:
            self.rejected = "change"
        self.condition = group
        self.label = (
            f"{band} 至 {band + 2} ℃ · {slot:02d}-{slot + 4:02d} 时 · 开启 {len(targets)} 间"
        )

    def finish(self, row: Row, ts: float, threshold: float) -> None:
        duration = ts - self.start
        if duration <= 0:
            return
        short = int(duration < threshold)
        row["duration"] += duration
        row["cycles"] += 1
        row["short"] += short
        n = len(self.members or ())
        kind = self.rejected or ("none" if n == 0 else "single" if n == 1 else "multi")
        count = row["counts"].setdefault(kind, [0, 0])
        count[0] += short
        count[1] += 1
        if kind not in ("single", "multi") or not self.condition:
            return
        groups = row["groups"]
        if len(groups) >= GROUP_LIMIT and self.condition not in groups:
            row["unmatched"] = "limit"
            return
        group = groups.setdefault(
            self.condition, {"label": self.label, "single": [0, 0], "multi": [0, 0]}
        )
        group[kind][0] += short
        group[kind][1] += 1


def _sample(frame: Row, ts: float, gap: float) -> Row:
    """Take ownership of the few mutable fields. No references to live states."""
    expires = ts + gap

    def until(value: Any) -> float:
        bound = _stamp(value)
        return min(bound, expires) if bound is not None else expires

    rooms = {
        k: {
            **r,
            "until": until(r.get("until")),
            "request_until": until(r.get("request_until")),
            "current_until": until(
                r.get("current_until") if r.get("current_source") else r.get("until")
            ),
        }
        for k, r in frame.get("rooms", {}).items()
    }
    result = {
        **frame,
        "rooms": rooms,
        "outdoor_until": until(frame.get("outdoor_until")),
        "gas": dict(frame.get("gas") or {}),
    }
    for key in ("heating", "dhw"):
        signal = frame.get(key) or {}
        result[key] = {**signal, "until": until(signal.get("until"))}
    return result


def _limits(frame: Row) -> Row:
    defaults = {
        "cold": DEFAULT_UNDERHEAT_DELTA,
        "cold_seconds": DEFAULT_UNDERHEAT_DWELL,
        "hot": DEFAULT_OVERHEAT_DELTA,
        "hot_seconds": DEFAULT_OVERHEAT_DWELL,
    }
    for name, value in frame.get("thresholds", {}).items():
        if name in defaults and number(value) is not None and value > 0:
            defaults[name] = value
    return defaults


class DailySummary:
    """A single configuration entry. Advancing uses [start, end) intervals."""

    def __init__(self, timezone: tzinfo, *, max_gap: float = 1800) -> None:
        self.timezone = timezone
        self.max_gap = max_gap
        self._days: dict[str, Row] = {}
        self.rooms: dict[str, Room] = {}
        self._runs: dict[str, Run] = {}
        self._coverage_since: float | None = None
        self.sources: dict[str, list[str | None]] = {}
        self.warnings: list[str] = []
        self.frame: Row = {}
        self.limits = _limits({})
        self.heating = Circuit(None, "", "unbound")
        self.dhw = Circuit(None, "", "unbound")
        self.outdoor: float | None = None
        self.cycle: Cycle | None = None
        self.last_heating_interval: tuple[float, float] | None = None
        self.short_seconds = DEFAULT_SHORT_CYCLE_SECONDS
        self.control = ""
        self.changed: float | None = None
        self.burn_key = ""
        self.group_key = ""
        self.cursor: float | None = None
        self._pending: Row | None = None
        self._active = False

    @property
    def days(self) -> dict[str, Row]:
        self._flush()
        return self._days

    @property
    def runs(self) -> dict[str, Run]:
        self._flush()
        return self._runs

    @property
    def active_heating_start(self) -> float | None:
        """Only an observed, uninterrupted standby-to-heating edge proves a start."""
        self._flush()
        return self.cycle.start if self.cycle else None

    @property
    def coverage_since(self) -> float | None:
        self._flush()
        return self._coverage_since

    def _local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, self.timezone)

    def _midnight(self, d: date) -> float:
        return datetime.combine(d, time.min, self.timezone).timestamp()

    def _day(self, ts: float) -> Row:
        d = self._local(ts).date()
        key = d.isoformat()
        if key not in self._days:
            cutoff = (d - timedelta(days=RETENTION)).isoformat()
            self._days = {k: v for k, v in self._days.items() if cutoff <= k <= key}
            self._days[key] = {
                "date": key,
                "length": self._midnight(d + DAY) - self._midnight(d),
                "observed": 0,
                "rooms": {},
                "joint": {},
                "heating": _empty_signal(),
                "dhw": _empty_signal(),
                "gas": {},
                "outdoor_seconds": 0,
                "outdoor_sum": 0,
                "degree_days": 0,
                "starts": 0,
                "cycles": 0,
                "short": 0,
                "duration": 0,
                "counts": {},
                "groups": {},
                "excluded": {},
            }
        return self._days[key]

    def observe(self, now: datetime, frame: Row) -> None:
        """Record a full event. Coalesce simultaneous snapshots before charging time."""
        if now.tzinfo is None:
            raise ValueError("observation time must be timezone aware")
        ts = now.timestamp()
        if self.cursor != ts:
            self._flush()
        if self.cursor is not None and ts < self.cursor:
            self._late(ts, frame)
            return
        if self.cursor is not None and ts > self.cursor:
            self._advance(ts, receiving=True)
        self.cursor = ts
        self._pending = _sample(frame, ts, self.max_gap)

    def _late(self, ts: float, frame: Row) -> None:
        """A room event can spoil grouping. A burner event can also spoil totals."""
        source = frame.get("event_source")
        heat = Circuit.read(_sample(frame, ts, self.max_gap)["heating"], ts, CIRCUIT_HEATING)
        burner = source == heat.source if source else heat.state in ("unknown", "fault", "conflict")
        day = self._local(ts).date().isoformat()
        for key, row in self._days.items():
            # A cycle crossing midnight is counted on its end date.
            if key != day and not (key > day and row.get("crossed_from", ts + 1) <= ts):
                continue
            row["unmatched"] = "late"
            if burner and heat.source == row["heating"].get("source"):
                row["burn_late"] = True
        if self.cycle and self.cycle.start <= ts:
            if burner and heat.source == self.heating.source:
                _increment(self._day(self.cursor)["excluded"], "late")
                self.cycle = None
            else:
                self.cycle.rejected = "unknown"

    def interrupt(self) -> None:
        """Keep sealed totals but never connect a later reading across a failed sample."""
        self._flush()
        if self.cycle and self.cursor is not None:
            _increment(self._day(self.cursor)["excluded"], "incomplete")
        self._active = False
        self._runs.clear()
        self._coverage_since = None
        self.cycle = None
        self.last_heating_interval = None
        self.burn_key = ""

    def _flush(self) -> None:
        """Apply the last complete frame at the cursor, once per event timestamp."""
        if self._pending is None or self.cursor is None:
            return
        self.frame, self._pending = self._pending, None
        self._install(self.cursor)
        self._gas(self.cursor)
        self._active = True

    def project(self, now: datetime) -> DailySummary:
        """Evaluate a read at now without extending the observer's expiry deadlines."""
        self._flush()
        result = copy(self)
        result._days = self._days.copy()
        if self.cursor is not None:
            key = self._local(self.cursor).date().isoformat()
            if key in result.days:
                result.days[key] = deepcopy(result.days[key])
        result._runs = deepcopy(self._runs)
        result.cycle = copy(self.cycle)
        result.sources = self.sources.copy()
        if self.cursor is not None and now.timestamp() > self.cursor:
            result._advance(now.timestamp())
        return result

    def _advance(self, end: float, *, receiving: bool = False) -> None:
        start = self.cursor
        if start is None or not self._active:
            self.cursor = end
            return
        frame = self.frame
        deadlines = {frame[k]["until"] for k in ("heating", "dhw")}
        deadlines.add(frame["outdoor_until"])
        for r in frame["rooms"].values():
            deadlines.update((r["until"], r["request_until"], r["current_until"]))
        # There is nothing to integrate beyond the last known deadline.
        # Leave outage dates absent, including after a prolonged clock jump.
        stop = min(end, max(deadlines))
        while start < stop:
            local = self._local(start)
            slot = datetime.combine(
                local.date(), time(local.hour // 4 * 4), self.timezone
            ) + timedelta(hours=4)
            boundary = min(stop, slot.timestamp(), *(t for t in deadlines if t > start))
            self._charge(start, boundary)
            start = boundary
            if start in deadlines and (start < end or not receiving):
                self._install(start)
        self.cursor = end

    def _install(self, ts: float) -> None:
        f = self.frame
        row = self._day(ts)
        self.limits = _limits(f)
        rooms = {k: Room.read(r, ts, self.limits) for k, r in f["rooms"].items()}
        sources = {k: _room_sources(r) for k, r in f["rooms"].items()}
        heat = Circuit.read(f["heating"], ts, CIRCUIT_HEATING)
        tap = Circuit.read(f["dhw"], ts, CIRCUIT_DHW)
        short = number(f.get("short_seconds")) or DEFAULT_SHORT_CYCLE_SECONDS
        burn_key = _key(heat.key, short)
        group_key = _key(burn_key, f.get("outdoor_source"), sources)
        control = _key(f.get("control"), heat.key, {k: r.policy for k, r in rooms.items()})
        if self.control != control:
            self.changed = ts
        for name, value in (("control", control), ("burn_key", burn_key), ("group_key", group_key)):
            if row.setdefault(name, value) != value:
                row[name + "_mixed"] = True
        if not rooms or sources != self.sources or any(r.request is None for r in rooms.values()):
            self._coverage_since = None
        if (
            rooms
            and self._coverage_since is None
            and all(r.request is not None for r in rooms.values())
        ):
            self._coverage_since = ts
        runs = {}
        for k, r in rooms.items():
            prior = self.rooms.get(k)
            run = self._runs.get(k, Run())
            if not prior or r.policy != prior.policy:
                run = Run()
            elif prior.target != r.target:
                # An independent request can span a pending or changed target.
                run = Run(request=run.request if r.current_source else None)
            if self.control != control:
                run.linked = False
                run.overlap = None
            run.update(r, ts)
            runs[k] = run
            self._room_day(row, k, r)
        self.sources = sources
        self._runs = runs
        self.rooms = rooms
        self.short_seconds = short
        self._burn_edge(row, ts, heat, burn_key)
        self.control = control
        self.burn_key = burn_key
        self.group_key = group_key
        self.heating = heat
        self.dhw = tap
        self.outdoor = number(f.get("outdoor")) if ts < f["outdoor_until"] else None
        self._sources(row)

    def _sources(self, row: Row) -> None:
        for name, circuit in (("heating", self.heating), ("dhw", self.dhw)):
            signal = row[name]
            if signal.setdefault("source", circuit.source) != circuit.source:
                signal["mixed"] = True
            signal["state"] = circuit.state
        outdoor = self.frame.get("outdoor_source")
        if row.setdefault("outdoor_source", outdoor) != outdoor:
            row["outdoor_mixed"] = True

    @staticmethod
    def _room_day(row: Row, k: str, r: Room) -> Row:
        rec = row["rooms"].setdefault(k, _empty_room(r))
        if (
            rec["source"] != r.source
            or rec["request_source"] != r.request_source
            or rec.get("current_source") != r.current_source
        ):
            rec["mixed"] = True
        if rec["policy"] != r.policy:
            rec["changed"] = True
        return rec

    def _burn_edge(self, row: Row, ts: float, heat: Circuit, key: str) -> None:
        before = self.heating
        same = self.burn_key == key
        if self.cycle and (not same or heat.state != "on"):
            if same and heat.state == "off":
                self.last_heating_interval = self.cycle.start, ts
                if self._local(self.cycle.start).date() < self._local(ts).date():
                    row["crossed_from"] = self.cycle.start
                self.cycle.finish(row, ts, self.short_seconds)
            else:
                _increment(row["excluded"], heat.state if same else "changed")
            self.cycle = None
        if same and before.state == "off" and heat.state == "on":
            self.last_heating_interval = None
            row["starts"] += 1
            self.cycle = Cycle(ts)

    def _gas(self, ts: float) -> None:
        raw = self.frame["gas"]
        source = raw.get("source")
        d = self._local(ts).date()
        row = self._day(ts)["gas"]
        if row.setdefault("source", source) != source:
            row["changed"] = True
            if source:
                replacements = row.setdefault("replacements", [])
                if source not in replacements:
                    if len(replacements) < 3:
                        replacements.append(source)
                    else:
                        row["multiple"] = True
        at = _stamp(raw.get("at"))
        value = number(raw.get("value"))
        if not source or value is None or value < 0 or at is None or at > ts:
            return
        if not raw.get("unit") or at < self._midnight(d):
            return
        if row.get("at", -1) >= at:
            return
        if at == self._midnight(d):
            row["start"] = value
            yesterday = self.days.get((d - DAY).isoformat())
            if yesterday:
                prev = yesterday["gas"]
                if prev.get("source") == source and prev.get("unit") == raw["unit"]:
                    if value < prev.get("value", value):
                        prev["reset"] = True
                    prev.update(value=value, at=at, end=True)
        if value < row.get("value", value):
            row["reset"] = True
        if row.setdefault("unit", raw["unit"]) != raw["unit"]:
            row["changed"] = True
        row.update(value=value, at=at)

    def _charge(self, start: float, end: float) -> None:
        row = self._day(start)
        elapsed = end - start
        if not row["observed"]:
            self._sources(row)
            row.setdefault("control", self.control)
            row.setdefault("group_key", self.group_key)
            row.setdefault("burn_key", self.burn_key)
        row["observed"] += elapsed
        for key, signal in (("heating", self.heating), ("dhw", self.dhw)):
            rec = row[key]
            if signal.state in ("off", "on"):
                rec["known"] += elapsed
                if signal.state == "on":
                    rec["burn"] += elapsed
            elif signal.state == "fault":
                rec["fault"] += elapsed
            else:
                rec["gap"] = signal.state
        if self.outdoor is not None:
            row["outdoor_seconds"] += elapsed
            row["outdoor_sum"] += elapsed * self.outdoor
            base = number(self.frame.get("base_c"))
            row["degree_days"] += (
                elapsed
                * max(0, (DEFAULT_DEGREE_DAY_BASE_C if base is None else base) - self.outdoor)
                / 86400
            )
        if self.cycle:
            self.cycle.track(self.rooms, self.outdoor, self._local(start), self.group_key)
        for key, room in self.rooms.items():
            self._comfort(row, key, room, start, end)
        self._joint(start, end)

    def _comfort(self, row: Row, key: str, room: Room, start: float, end: float) -> None:
        record = self._room_day(row, key, room)
        elapsed = end - start
        record[room.status] += elapsed
        if room.status in ("cold", "hot", "ok"):
            record["seconds"] += elapsed
        if room.manual:
            record["manual"] += elapsed
        if room.request:
            record["request"] += elapsed
        run = self._runs[key]
        if (
            room.request
            and not room.restricted
            and room.status in ("ok", "cold", "hot")
            and self.heating.state == "on"
        ):
            run.overlap = end
            record["overlap"] += elapsed
            record["last_overlap"] = end
        if room.status == "cold":
            field = (
                "cold_unknown"
                if room.request is None
                else "cold_on"
                if room.request
                else "cold_off"
            )
            record[field] += elapsed
        else:
            if room.status != "hot":
                return
        direction = room.status
        began = getattr(run, direction)
        threshold = began + self.limits[direction + "_seconds"]
        if start < threshold <= end:
            # A crossing at exactly midnight belongs to the next date even
            # though all seconds in [start,end) belong to the previous one.
            hit = self._room_day(self._day(threshold), key, room)
            hit[direction + "_new"] = True
            if direction == "hot":
                run.linked = (
                    run.overlap is not None
                    and run.overlap > threshold - 3600
                    and not room.restricted
                )
                if run.linked:
                    hit["linked"] = True
        elif threshold <= start and self._local(threshold).date() < self._local(start).date():
            record[direction + "_carry"] = True
        if run.calling is not None and end - run.calling >= self.limits["cold_seconds"]:
            record["under"] = True

    def _joint(self, start: float, end: float) -> None:
        dwell = self.limits["cold_seconds"]
        for kind in ("cold", "calling"):
            reached = {
                k: began + dwell
                for k, run in self._runs.items()
                if (began := getattr(run, kind)) is not None and began + dwell <= end
            }
            # Multiple groups can reach the threshold between two readings.
            boundaries = sorted({max(start, ts) for ts in reached.values()})
            for at, until in pairwise([*boundaries, end]):
                members = sorted(k for k, ts in reached.items() if ts <= at)
                if len(members) < 2:
                    continue
                first = max(reached[k] for k in members)
                row = self._day(at)
                joint = row["joint"]
                key = joint_key(joint, kind, members)
                entry = joint.get(key)
                if not entry and len(joint) >= GROUP_LIMIT:
                    row["joint_limited"] = True
                    break
                if not entry or entry["start"] != first - dwell:
                    entry = {
                        "members": members,
                        "start": first - dwell,
                        "first": self._local(first).date().isoformat(),
                        "count": (entry or {}).get("count", 0) + 1,
                    }
                    joint[key] = entry
                entry["end"] = until

    def dump(self) -> Row:
        """An open cycle leaves only a marker for one exclusion on restart."""
        return {
            "version": 1,
            "days": deepcopy(self.days),
            "cursor": self.cursor,
            "open_cycle": self.cycle is not None,
            "control": self.control,
            "changed": self.changed,
        }

    def restore(self, data: Row | None) -> None:
        self.__init__(self.timezone, max_gap=self.max_gap)
        if data is None or data == {}:
            return
        if (
            not isinstance(data, dict)
            or data.get("version") != 1
            or not isinstance(data.get("days"), dict)
        ):
            self.warnings.append("助手存档版本或内容无效")
            return
        self.cursor = number(data.get("cursor"))
        if self.cursor is None:
            if data["days"]:
                self.warnings.append("助手存档时间无效")
            return
        try:
            d = self._local(self.cursor).date()
        except (OverflowError, OSError, ValueError):
            self.cursor = None
            self.warnings.append("助手存档时间无效")
            return
        for offset in range(RETENTION, -1, -1):
            key = (d - offset * DAY).isoformat()
            if key not in data["days"]:
                continue
            raw = data["days"][key]
            try:
                _validate(key, raw)
            except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                self.warnings.append(f"{key} 的助手摘要已损坏")
            else:
                self.days[key] = deepcopy(raw)
        if data.get("open_cycle") is True and d.isoformat() in self._days:
            _increment(self._days[d.isoformat()]["excluded"], "incomplete")
        if isinstance(data.get("control"), str):
            self.control = data["control"]
            self.changed = number(data.get("changed"))


def _validate(key: str, row: Row) -> None:
    """Reject one damaged record without invalidating unrelated dates."""

    def valid_numbers(rec: Row, names: str) -> None:
        if any(number(rec[k]) is None or rec[k] < 0 for k in names.split()):
            raise ValueError("invalid duration or count")

    def valid_pair(pair: list[int]) -> None:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(type(n) is int for n in pair)
            or not 0 <= pair[0] <= pair[1]
        ):
            raise ValueError("invalid short-cycle counts")

    if row["date"] != key or row["short"] > row["cycles"] or len(row["groups"]) > GROUP_LIMIT:
        raise ValueError("invalid date or counters")
    if "crossed_from" in row and number(row["crossed_from"]) is None:
        raise ValueError("invalid cycle start")
    if len(row["joint"]) > GROUP_LIMIT:
        raise ValueError("too many joint events")
    valid_numbers(row, "length observed starts cycles short duration outdoor_seconds degree_days")
    if number(row["outdoor_sum"]) is None or not isinstance(row["gas"], dict):
        raise ValueError("invalid meter")
    for field in ("start", "value", "at"):
        if field in row["gas"] and number(row["gas"][field]) is None:
            raise ValueError("invalid meter")
    gas = row["gas"]
    if "start" in gas and ("value" not in gas or "at" not in gas):
        raise ValueError("incomplete meter reading")
    sources = [row.get("outdoor_source"), gas.get("source"), *gas.get("replacements", ())]
    for event in row["joint"].values():
        if not isinstance(event["members"], list) or not isinstance(event["first"], str):
            raise ValueError("invalid joint event")
        valid_numbers(event, "start count end")
    for signal in ("heating", "dhw"):
        valid_numbers(row[signal], "known burn fault")
        sources.append(row[signal].get("source"))
    for rec in row["rooms"].values():
        valid_numbers(
            rec,
            "seconds ok cold hot unknown pending transition off cold_unknown cold_on cold_off "
            "manual request overlap",
        )
        sources.extend((rec["source"], rec["request_source"]))
        if "current_source" in rec:
            if not rec["current_source"]:
                raise ValueError("missing room temperature source")
            sources.append(rec["current_source"])
        if not isinstance(rec["policy"], str):
            raise ValueError("invalid source")
    if any(src is not None and not isinstance(src, str) for src in sources):
        raise ValueError("invalid source")
    for pair in row["counts"].values():
        valid_pair(pair)
    for count in row["excluded"].values():
        if number(count) is None or count < 0:
            raise ValueError("invalid exclusions")
    for group in row["groups"].values():
        valid_pair(group["single"])
        valid_pair(group["multi"])
        if not isinstance(group["label"], str):
            raise ValueError("invalid group")
