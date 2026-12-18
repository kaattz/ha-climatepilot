"""Hourly forecasts and room-only suggestions for weather-enabled schedule slots.

The controller polls update() without waiting for a service. A slot's forecast is
fixed when it starts. Live observations can adjust that target, never the schedule.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta
from math import fsum, isclose, isfinite
from statistics import median
from typing import TYPE_CHECKING, Any

from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.const import UnitOfLength, UnitOfTemperature
from homeassistant.util.unit_conversion import DistanceConverter, TemperatureConverter

from .daytime_settings import DEFAULT_DAYTIME, floor_on_device, matrix_for
from .models import Schedule

if TYPE_CHECKING:
    from .coordinator import ClimatePilotCoordinator

_LOGGER = logging.getLogger(__name__)
MINUTE = timedelta(minutes=1)
HOUR = 60 * MINUTE
DAY = 24 * HOUR
SKY = ("晴天", "多云", "阴雨")
type Period = tuple[datetime, datetime]
type Hours = dict[datetime, tuple[float, int]]
type Report = dict[str, Any]


def _number(value: Any) -> bool:
    return type(value) in (int, float) and isfinite(value)


def _column(point: Report, rain_unit: str) -> int | None:
    condition = point.get("condition")
    rain = point.get("precipitation")
    chance = point.get("precipitation_probability")
    clouds = point.get("cloud_coverage")
    if not isinstance(condition, str):
        condition = ""
    if _number(rain):
        rain = (
            DistanceConverter.convert(rain, rain_unit, UnitOfLength.MILLIMETERS)
            if rain_unit in ("in", "mm")
            else None
        )
    if not _number(clouds) or not 0 <= clouds <= 100:
        clouds = None
    if (
        condition
        in {"rainy", "pouring", "lightning-rainy", "snowy", "snowy-rainy", "hail", "cloudy", "fog"}
        or (_number(rain) and rain >= 0.1)
        or (_number(chance) and 60 <= chance <= 100)
        or (clouds is not None and clouds >= 70)
    ):
        return 2
    if condition == "sunny" or (clouds is not None and clouds <= 30):
        return 0
    if clouds is not None or condition in {
        "partlycloudy",
        "windy",
        "windy-variant",
        "clear-night",
        "lightning",
        "exceptional",
    }:
        return 1
    return None


def _hour(stamp: datetime) -> datetime:
    return stamp.replace(minute=0, second=0, microsecond=0)


def hourly(rows: Any, unit: str | None, now: datetime, rain_unit: str = "mm") -> Hours:
    """One forecast per local hour even for :48 or repeated records."""
    if (
        not isinstance(rows, list)
        or not isinstance(unit, str)
        or unit not in TemperatureConverter.VALID_UNITS
    ):
        return {}
    hours: Hours = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("datetime"), str):
            continue
        temp = row.get("temperature")
        col = _column(row, rain_unit)
        if not _number(temp) or col is None:
            continue
        try:
            stamp = datetime.fromisoformat(row["datetime"])
            if stamp.tzinfo is None:
                continue
            local = _hour(stamp.astimezone(now.tzinfo))
            celsius = TemperatureConverter.convert(temp, unit, UnitOfTemperature.CELSIUS)
        except (ValueError, OverflowError):
            continue
        if isfinite(celsius):
            # Remove only floating point conversion noise, not matrix precision.
            hours.setdefault(local, (round(celsius, 12), col))
    return hours


@dataclass(frozen=True)
class Forecast:
    mean: float
    column: int
    source: str

    @property
    def row(self) -> int:
        return sum(self.mean < limit for limit in (16, 13, 10, 5))

    def report(self, period: Period, matrix: list, backup_entity: str | None) -> Report:
        start, end = period
        return {
            "date": start.date().isoformat(),
            "slot": start.strftime("%H:%M"),
            "end": end.strftime("%H:%M"),
            "source": self.source,
            "backup": self.source == backup_entity,
            "mean": self.mean,
            "condition": SKY[self.column],
            "base": matrix[self.row][self.column],
        }


def summarize(hours: Hours, period: Period, now: datetime, entity: str) -> Forecast | None:
    """Weight each local forecast hour by its overlap with the usable slot."""
    start, end = period
    first = max(now, start)
    if first >= end or (first > start and end - first < 3 * HOUR):
        return None
    durations = [timedelta()] * len(SKY)
    weighted = []
    hour = _hour(first)
    while hour < end:
        if hour in hours:
            temp, column = hours[hour]
            overlap = min(end, hour + HOUR) - max(first, hour)
            durations[column] += overlap
            weighted.append(temp * (overlap // timedelta.resolution))
        hour += HOUR
    covered = sum(durations, timedelta())
    if 3 * covered < 2 * (end - first):
        return None
    sunny, _, rainy = durations
    column = 2 if 2 * rainy >= covered else 0 if 3 * sunny >= 2 * covered else 1
    return Forecast(fsum(weighted) / (covered // timedelta.resolution), column, entity)


def _periods(schedule: Schedule, now: datetime) -> list[Period]:
    """Active, remaining today and tomorrow. Keep cross-midnight end dates."""
    periods = []
    for offset in (-1, 0, 1):
        day = now.date() + offset * DAY
        for slot in schedule.sorted_slots():
            if not slot.weather or not slot.applies_to(day.weekday()):
                continue
            start = datetime.combine(day, slot.at, now.tzinfo)
            end = schedule.next_transition(start)
            if end and end > now:
                periods.append((start, end))
    return periods


@dataclass
class Room:
    """Durable flags are separate from observations that need uninterrupted service."""

    identity: dict
    period: Period | None = None
    forecast: Forecast | None = None
    protected: bool = False
    weak: bool = False
    weak_used: bool = False
    solar_used: bool = False
    warm_since: datetime | None = None
    reduced_from: float | None = None
    samples: deque[tuple[datetime, float]] = field(default_factory=deque)

    def trend(self, now: datetime, reported: datetime | None, indoor: float) -> float | None:
        """Require several distinct room reports near both ends of the window."""
        start = now - 30 * MINUTE
        while self.samples and self.samples[0][0] < start:
            self.samples.popleft()
        if (
            reported
            and start <= reported <= now
            and (not self.samples or reported > self.samples[-1][0])
        ):
            self.samples.append((reported, indoor))
        before = [v for t, v in self.samples if t <= start + 5 * MINUTE]
        after = [v for t, v in self.samples if t >= now - 5 * MINUTE]
        if min(len(before), len(after)) < 2:
            return None
        # Two reports straddling a single jump cannot establish a new level.
        if (len(before) == 2 and before[0] != before[1]) or (
            len(after) == 2 and after[0] != after[1]
        ):
            return None
        return round(median(after) - median(before), 3)

    def snapshot(self) -> Report:
        return {
            "identity": self.identity,
            "start": self.period[0].isoformat() if self.period else None,
            "forecast": asdict(self.forecast) if self.forecast else None,
            "protected": self.protected,
            "weak": self.weak,
            "weak_used": self.weak_used,
            "solar_used": self.solar_used,
        }


def valid_illuminance(state, now: datetime) -> float | None:
    """Use actual report time for both weather adjustment and companion protection."""
    if not state or str(state.attributes.get("unit_of_measurement")).lower() not in ("lx", "lux"):
        return None
    reported = getattr(state, "last_reported", None)
    if not reported or not 0 <= (now - reported).total_seconds() <= 1800:
        return None
    try:
        lux = float(state.state)
    except (ValueError, TypeError):
        return None
    return lux if isfinite(lux) and lux >= 0 else None


class DaytimeHeating:
    """Per-entry runtime. Only the existing arbiter may apply a suggestion."""

    def __init__(self, co: ClimatePilotCoordinator, config: Report) -> None:
        self.co = co
        self.config = {**DEFAULT_DAYTIME, **config}
        self.matrix = matrix_for(self.config)
        self._rooms: dict[str, Room] = {}
        self._saved: dict[str, Report] = {}
        self._saved_lux_at: float | None = None
        self._forecasts: dict[Period, Forecast] = {}
        self._fetch: asyncio.Task | None = None
        self._last_query: datetime | None = None
        self._prepared_at: datetime | None = None
        self._lux_report: datetime | None = None
        self._closed = False
        self._last_update: datetime | None = None
        self._since: dict[str, datetime] = {}
        self.cold = False
        self.outdoor: float | None = None
        self.lux: float | None = None

    def stop(self) -> asyncio.Task | None:
        self._closed = True
        if self._fetch and not self._fetch.done():
            self._fetch.cancel()
            return self._fetch
        return None

    def dump(self) -> Report:
        rooms = {z: r.snapshot() for z, r in self._rooms.items()}
        return {
            "config": self.config,
            "date": self._last_update.date().isoformat() if self._last_update else None,
            "rooms": rooms,
            "lux_report": self._lux_report.timestamp()
            if self.lux is not None and self._lux_report
            else None,
            "cold": self.cold,
        }

    def restore(self, data: Report | None) -> None:
        if (
            isinstance(data, dict)
            and data.get("date") == self.co._now().date().isoformat()
            and data.get("config") == self.config
            and isinstance(data.get("rooms"), dict)
        ):
            self.cold = data.get("cold") is True
            self._saved = dict(data["rooms"])
            self._saved_lux_at = data.get("lux_report")

    def _room(
        self, zid: str, schedule: Schedule, now: datetime, sun: bool, period: Period | None
    ) -> Room:
        identity = {
            "day": now.date().isoformat(),
            "schedule": schedule.to_dict(),
            "sun": sun,
            "entity": self.co.zones[zid].entity_id,
        }
        room = self._rooms.get(zid)
        if not room or room.identity != identity:
            previous = room
            room = self._rooms[zid] = Room(identity, period)
            # Reset daily flags at midnight, but a running slot still owns its
            # forecast. Refetching its last few hours can falsely cause a setback.
            if (
                previous
                and period
                and previous.period == period
                and {**previous.identity, "day": identity["day"]} == identity
            ):
                room.forecast = previous.forecast
            saved = self._saved.pop(zid, None)
            if isinstance(saved, dict) and saved.get("identity") == identity:
                room.protected = saved.get("protected") is True
                room.weak_used = saved.get("weak_used") is True
                room.solar_used = saved.get("solar_used") is True
                if period and saved.get("start") == period[0].isoformat():
                    room.weak = (
                        saved.get("weak") is True
                        and self.lux is not None
                        and _number(self._saved_lux_at)
                        and 0 <= now.timestamp() - self._saved_lux_at <= 1800
                    )
                    fc = saved.get("forecast")
                    if (
                        isinstance(fc, dict)
                        and _number(fc.get("mean"))
                        and type(fc.get("column")) is int
                        and 0 <= fc["column"] <= 2
                        and isinstance(fc.get("source"), str)
                        and fc["source"]
                        in (self.config["weather_entity"], self.config["backup_entity"])
                    ):
                        room.forecast = Forecast(fc["mean"], fc["column"], fc["source"])
        if period != room.period:
            room.period = period
            room.forecast = None
            room.weak = False
            room.reduced_from = None
            room.warm_since = None
            room.samples.clear()
        return room

    async def _read(self, entity: str, now: datetime) -> Hours:
        state = self.co.hass.states.get(entity)
        if not state or state.state in ("unavailable", "unknown"):
            return {}
        features = state.attributes.get("supported_features")
        if not isinstance(features, int) or not features & WeatherEntityFeature.FORECAST_HOURLY:
            return {}
        try:
            async with asyncio.timeout(15):
                response = await self.co.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": entity, "type": "hourly"},
                    blocking=True,
                    return_response=True,
                )
            return hourly(
                response[entity]["forecast"],
                state.attributes.get("temperature_unit"),
                now,
                state.attributes.get("precipitation_unit", "mm"),
            )
        except Exception:
            _LOGGER.warning("Unable to load hourly weather for %s", entity, exc_info=True)
            return {}

    async def _query(self, now: datetime, periods: set[Period]) -> None:
        ready: dict[Period, Forecast] = {}
        for entity in (self.config["weather_entity"], self.config["backup_entity"]):
            if not entity or len(ready) == len(periods):
                break
            hours = await self._read(entity, now)
            if self._closed or self._fetch is not asyncio.current_task():
                return
            for period in periods - ready.keys():
                if fc := summarize(hours, period, now, entity):
                    ready[period] = fc
        if self._closed:
            return
        completed = self.co._now()
        if _hour(completed) == _hour(now):
            self._forecasts = ready
            self._prepared_at = now
        self._fetch = None
        # A prefetch can finish just after a slot starts. Wake its waiting rooms
        # even if the late result had to be discarded and queried again.
        if self.config["mode"] == "auto" and any(
            start <= completed < end for start, end in periods
        ):
            await self.co.async_request_refresh()
        elif self.config["mode"] == "preview" and (
            refresh := getattr(self.co, "refresh_daytime_preview", None)
        ):
            refresh()

    def _read_lux(self, now: datetime) -> float | None:
        entity = self.config["lux_entity"]
        state = self.co.hass.states.get(entity) if entity else None
        lux = valid_illuminance(state, now)
        if lux is None:
            return None
        reported = state.last_reported
        if self._lux_report and not 0 <= (reported - self._lux_report).total_seconds() <= 1800:
            # A new report can hide a 30+ minute outage between controller cycles.
            for key in ("weak", "bright", "strong", "dim"):
                self._since.pop(key, None)
            for room in self._rooms.values():
                room.weak = False
                room.reduced_from = None
        self._lux_report = reported
        return lux

    def interrupt_warming(self, raw: str | None) -> None:
        """Keep brief interruptions visible even if a warmer report wins the debounce."""
        try:
            value = float(raw) if raw is not None else None
        except ValueError:
            value = None
        if value is None or not isfinite(value) or value < 11:
            self._since.pop("warm", None)

    def update(self, now: datetime, outdoor: float | None) -> None:
        """Run once per control cycle. No awaiting forecast requests in the control lock."""
        if self._closed or self.config["mode"] == "off":
            return
        if self._last_update and (now - self._last_update > 30 * MINUTE or now < self._last_update):
            self._since.clear()
            for room in self._rooms.values():
                room.samples.clear()
                room.warm_since = room.reduced_from = None
        self._last_update = now
        self.lux = lux = self._read_lux(now)
        self.outdoor = outdoor if _number(outdoor) else None
        weak = self.config["weak_lux"]
        strong = self.config["strong_lux"]
        for key, active in (
            ("warm", self.outdoor is not None and self.outdoor >= 11),
            ("weak", lux is not None and lux < weak),
            ("bright", lux is not None and lux > weak * 1.5),
            ("strong", lux is not None and lux >= strong),
            ("dim", lux is not None and lux < strong / 2),
        ):
            if active:
                self._since.setdefault(key, now)
            else:
                self._since.pop(key, None)
        if now - self._since.get("warm", now) >= 30 * MINUTE:
            self.cold = False
        elif self.outdoor is not None and self.outdoor < 10:
            self.cold = True
        if self._fetch and not self._fetch.done():
            return
        periods = {p for zid in self.co.zones for p in _periods(self.co.zone_schedule(zid), now)}
        if not periods:
            return
        # Include a prefetch one hour before a non-integral slot boundary.
        last = self._last_query
        if (
            last
            and _hour(last) == _hour(now)
            and not any(last < start - HOUR <= now for start, _ in periods)
        ):
            return
        self._last_query = now
        self._fetch = self.co.hass.async_create_task(self._query(now, periods), eager_start=False)

    def decide(
        self,
        zone_id: str,
        now: datetime,
        schedule: Schedule,
        *,
        indoor: float | None,
        request: bool | None,
        sun_exposed: bool,
        step: float,
        skip: str | None = None,
    ) -> Report:
        """Produce a read-only suggestion. None leaves the original arbitration intact."""
        report: Report = {
            "target": None,
            "next": None,
            "tomorrow": None,
            "slot": None,
            "lux": self.lux,
            "outdoor": self.outdoor,
            "indoor": indoor,
            "request": request,
            "preset": self.config["preset"],
            "waiting": False,
        }
        if self._closed or self.config["mode"] == "off":
            return {**report, "reason": "天气调温已关闭"}
        slot = schedule.active_slot(now)
        report["schedule"] = slot.setpoint if slot else None
        period = None
        for p in _periods(schedule, now):
            if p[0] <= now:
                period = p
                continue
            key = "next" if p[0].date() == now.date() else "tomorrow"
            if report[key] is None and (preview := self._forecasts.get(p)):
                report[key] = preview.report(p, self.matrix, self.config["backup_entity"])
        room = self._room(zone_id, schedule, now, sun_exposed, period)
        if not period or not slot:
            return {**report, "reason": skip or "当前为固定温度时段"}
        report["slot"] = period[0].strftime("%H:%M")
        if (
            not room.forecast
            and self._prepared_at
            and period[0] - HOUR <= self._prepared_at <= now
            and now <= max(period[0], self._prepared_at) + HOUR
        ):
            # Long-range previews are informational until the slot is prefetched.
            room.forecast = self._forecasts.get(period)
        if room.forecast:
            report.update(room.forecast.report(period, self.matrix, self.config["backup_entity"]))
        if skip or not _number(indoor):
            room.reduced_from = room.warm_since = None
            room.samples.clear()
            return {**report, "reason": skip or "房间实温无效"}
        if not room.forecast:
            waiting = bool(self._fetch and not self._fetch.done())
            return {
                **report,
                "waiting": waiting,
                "reason": "正在获取逐小时预报" if waiting else "时段预报不足 · 沿用日程",
            }
        signal = self.co.hass.states.get(self.co.zones[zone_id].entity_id)
        trend = room.trend(now, getattr(signal, "last_reported", None), indoor)
        report["trend"] = trend
        reasons = ["使用备用预报"] if room.forecast.source == self.config["backup_entity"] else []
        base = report["base"]
        fc = room.forecast

        def sustained(name: str, minutes: int) -> bool:
            return now - max(period[0] - HOUR, self._since.get(name, now)) >= minutes * MINUTE

        if self.lux is None:
            room.weak = False
            reasons.append("照度无效或过期")
        elif sun_exposed:
            if room.weak and sustained("bright", self.config["weak_minutes"]):
                room.weak = False
            if (
                not room.weak_used
                and fc.column < 2
                and sustained("weak", self.config["weak_minutes"])
            ):
                room.weak = room.weak_used = True
            if room.weak:
                base = self.matrix[fc.row][fc.column + 1]
                reasons.append("持续弱光")
        guard = self.config["protection"]
        if self.cold:
            report["cold_floor"] = floor_on_device(max(self.matrix[3][0], guard), step)
            if base < report["cold_floor"]:
                reasons.append("室外低温保护")
            base = max(base, report["cold_floor"])
        if self.outdoor is None:
            reasons.append("室外实测无效")
        if indoor < guard:
            room.protected = True
        if room.protected:
            if indoor >= guard + 0.5:
                room.warm_since = room.warm_since or now
                if now - room.warm_since >= 30 * MINUTE:
                    room.protected = False
            else:
                room.warm_since = None
        if room.protected:
            base = max(base, floor_on_device(guard, step))
            reasons.append("室温保护")
        base = max(base, floor_on_device(slot.setpoint, step))
        following = schedule.active_slot(period[1])
        restore = datetime.combine(
            period[0].date(), time.fromisoformat(self.config["restore_time"]), now.tzinfo
        )
        if restore < period[0]:
            restore += DAY
        early = (
            self.config["early_restore"]
            and restore <= now < period[1]
            and (fc.mean < 5 or (fc.mean < 13 and fc.column == 2))
            and following
            and not following.weather
            and following.setpoint > base
        )
        if early:
            base = following.setpoint
            reasons.append("提前恢复下一时段")
        allowed = (
            sun_exposed
            and not room.protected
            and not room.weak
            and not early
            and self.lux is not None
            and self.outdoor is not None
            and request is not None
            and base - 0.5 >= max(guard, slot.setpoint)
            and step > 0
            and isclose(0.5 / step, round(0.5 / step))
            and isclose(base / step, round(base / step))
        )
        if room.reduced_from is not None:
            if (
                not allowed
                or room.reduced_from != base
                or sustained("dim", 20)
                or indoor < base - 0.5
                or (trend is not None and trend < 0)
            ):
                room.reduced_from = None
        elif (
            allowed
            and not room.solar_used
            and request
            and sustained("strong", self.config["strong_minutes"])
            and base - 0.5 <= indoor <= base
            and trend is not None
            and trend >= 0.3
        ):
            room.reduced_from = base
            room.solar_used = True
        if room.reduced_from is not None:
            base -= 0.5
            reasons.append("持续强光且室温上升 · 临时降低 0.5℃")
        report["companion_blocked"] = bool(early or room.reduced_from is not None or room.weak)
        return {**report, "target": base, "reason": " · ".join(reasons) or "按天气与时段保底温度"}
