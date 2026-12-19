"""Read HA states before the control debounce. No services or control writes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_state_report_event,
    async_track_time_change,
)
from homeassistant.util.unit_conversion import TemperatureConverter

from . import const as c
from .advisor import report
from .advisor_store import AdvisorStore, JournalStorage
from .daily_summary import DailySummary
from .heating_reminder import _celsius
from .options_flow import burner_confirmed_at
from .weather_compensator import WeatherReading, snap_supply

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .coordinator import ClimatePilotCoordinator

_LOGGER = logging.getLogger(__name__)
# Two normal audits can bridge polling jitter. Reading the cache never refreshes a device.
_MAX_AGE = 2 * c.DEFAULT_PERIODIC_AUDIT
_MAX_BUFFER = 256
_SAVE_DELAY = 30


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def _temperature(value: Any, unit: Any) -> float | None:
    raw = _number(value)
    if raw is None or not isinstance(unit, str) or unit not in TemperatureConverter.VALID_UNITS:
        return None
    return _number(_celsius(raw, unit))


def _signature(*values: Any) -> str:
    raw = json.dumps(values, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class _Reading:
    """HA reuses a State and mutates last_reported on same-value updates."""

    state: str
    attributes: Mapping[str, Any]
    last_updated: datetime
    last_reported: datetime


def _until(state: _Reading | None) -> datetime | None:
    return state.last_reported.astimezone(UTC) + timedelta(seconds=_MAX_AGE) if state else None


def _fresh(state: _Reading | None, now: datetime) -> bool:
    return bool(
        state
        and state.state not in ("unknown", "unavailable")
        and 0 <= now.timestamp() - state.last_reported.timestamp() < _MAX_AGE
    )


def _request(token: Any) -> bool | None:
    token = str(token).strip().lower()
    if token in ("on", "heat", "heating", "true", "1"):
        return True
    if token in ("off", "idle", "false", "0"):
        return False
    return None


def _knx_temperature(hass: HomeAssistant, thermostat: str) -> str | None:
    """KNX YAML climates use the room-temperature group address as their first ID."""
    registry = hass.data.get(er.DATA_REGISTRY)
    climate = registry.async_get(thermostat) if registry else None
    if not climate or climate.platform != "knx" or not climate.config_entry_id:
        return None
    match = re.fullmatch(r"(\d+/\d+/\d+)(?:_(?:\d+/\d+/\d+|None)){3}", climate.unique_id)
    if not match:
        return None
    entity = registry.async_get_entity_id("sensor", "knx", match[1])
    sensor = registry.async_get(entity) if entity else None
    if not sensor or sensor.disabled_by or sensor.config_entry_id != climate.config_entry_id:
        return None
    kind = sensor.device_class or sensor.original_device_class
    if not kind and (state := hass.states.get(entity)):
        kind = state.attributes.get("device_class")
    return entity if kind == "temperature" else None


class AdvisorRuntime:
    """One observer per config entry. Keep state while loading, never wait on a device path."""

    def __init__(self, co: ClimatePilotCoordinator) -> None:
        self.co = co
        self.hass = co.hass
        self.summary = DailySummary(co._now().tzinfo, max_gap=_MAX_AGE)
        self.journal = AdvisorStore(
            self.hass, JournalStorage(self.hass, 1, f"{c.DOMAIN}_advisor_{co.system_id}")
        )
        self._subscriptions: list[CALLBACK_TYPE] = []
        self._state_listeners: list[CALLBACK_TYPE] = []
        self._room_sensors: dict[str, str] = {}
        self._timer: CALLBACK_TYPE | None = None
        self._loading: asyncio.Task | None = None
        self._buffer: list[tuple[datetime, dict]] = []
        self._ready = False
        self._closed = False
        self.error: str | None = None
        self._states: dict[str, _Reading | None] = {}
        self.config = {**co.entry.data, **co.entry.options}
        self.since = burner_confirmed_at(self.config)
        self.water = self.config.get(c.CONF_DHW_BURNER_STATE_ENTITY)
        self._outdoor_age = 60 * float(
            self.config.get(c.CONF_OUTDOOR_STALE_MINUTES, c.DEFAULT_WEATHER_STALE_AFTER)
        )

    def _watch(self) -> set[str]:
        co = self.co
        ids = {
            co.outdoor_entity,
            co.gas_meter_entity,
            co.gas_total_entity,
            co.burner_entity,
            self.water,
            co.boiler_entity,
        }
        for zone in co.zones.values():
            ids.update((zone.entity_id, zone.hvac_action_entity))
        ids.update(self._room_sensors.values())
        return {key for key in ids if key}

    def _remember(self, key: str, state: State | None, at: datetime | None = None) -> None:
        if state is None:
            self._states[key] = None
            return
        reported = at or state.last_reported
        previous = self._states.get(key)
        if previous and reported < previous.last_reported:
            return
        self._states[key] = _Reading(state.state, state.attributes, state.last_updated, reported)

    def _sync(self) -> None:
        # Resolve on audits as well as startup: KNX can load after the advisor.
        self._room_sensors = {
            key: sensor
            for key, zone in self.co.zones.items()
            if (sensor := _knx_temperature(self.hass, zone.entity_id))
        }
        watched = self._watch()
        if watched != self._states.keys():
            while self._state_listeners:
                self._state_listeners.pop()()
            for key in self._states.keys() - watched:
                del self._states[key]
            if watched:
                for track in (async_track_state_change_event, async_track_state_report_event):
                    self._state_listeners.append(track(self.hass, sorted(watched), self._changed))
        for key in watched:
            self._remember(key, self.hass.states.get(key))

    @callback
    def start(self) -> None:
        self._sync()
        self._subscriptions.append(
            async_track_time_change(self.hass, self.recheck, minute=list(range(0, 60, 5)), second=0)
        )
        self._loading = self.hass.async_create_task(self._restore(), eager_start=False)
        self._sample(self.co._now())

    async def _restore(self) -> None:
        data = await self.journal.load()
        if self._closed:
            return
        try:
            self.summary.restore(data)
            if self.summary.warnings:
                _LOGGER.warning("Heating advisor archive: %s", self.summary.warnings)
            for now, frame in self._buffer:
                self.summary.observe(now, frame)
            self._ready = True
            # Record the source generation immediately, even if another settings
            # reload happens before the first coalesced periodic save.
            self.persist()
        except Exception:
            self.error = "助手历史加载失败"
            _LOGGER.exception("Heating advisor initialization failed")
        finally:
            self._buffer.clear()

    @callback
    def _changed(self, event: Event) -> None:
        if self._closed:
            return
        # Reading all of hass.states here could collapse several telegrams into the last one.
        key = event.data["entity_id"]
        if key not in self._states:
            return
        self._remember(key, event.data["new_state"], event.time_fired)
        self._sample(event.time_fired.astimezone(self.summary.timezone), key)

    @callback
    def recheck(self, _now: datetime | None = None) -> None:
        if self._closed:
            return
        try:
            self._sync()
            self._sample(self.co._now())
        except Exception:
            self.error = "助手暂不可用"
            self._buffer.clear()
            _LOGGER.exception("Could not refresh heating advisor inputs")

    def _sample(self, now: datetime, source: str | None = None) -> None:
        try:
            frame = self.frame(now)
            if source:
                frame["event_source"] = source
            if not self._ready:
                if len(self._buffer) >= _MAX_BUFFER:
                    self._buffer.clear()
                    self.error = "助手加载期间观测中断"
                    _LOGGER.warning("Advisor load queue overflow; dropping incomplete interval")
                self._buffer.append((now, frame))
                return
            if self.error:
                self.summary.interrupt()
            self.summary.observe(now, frame)
            self.error = None
            self._queue_save()
        except Exception:
            if not self.error:
                _LOGGER.exception("Heating advisor observation failed")
            self._buffer.clear()
            self.error = "助手暂不可用"

    def _queue_save(self) -> None:
        if self._timer is None:
            self._timer = async_call_later(self.hass, _SAVE_DELAY, self.persist)

    @callback
    def persist(self, _now: datetime | None = None) -> None:
        if self._timer:
            self._timer()
            self._timer = None
        if self._ready and not self._closed and not self.error:
            self.journal.save(self.summary.dump)

    def stop(self) -> asyncio.Task | None:
        """Disarm callbacks before the entry goes away. Join only from the unload path."""
        self._closed = True
        while self._state_listeners:
            self._state_listeners.pop()()
        while self._subscriptions:
            self._subscriptions.pop()()
        if self._timer:
            self._timer()
            self._timer = None
        return self.journal.stop()

    def _room(self, key: str, now: datetime) -> dict[str, Any]:
        co = self.co
        zone = co.zones[key]
        state = self._states.get(zone.entity_id)
        sensor = self._room_sensors.get(key)
        # KNX climate reports changes, while the matching sensor reports every
        # temperature telegram. Its reports must never confirm a pending write.
        valid = (
            _fresh(state, now)
            if not sensor
            else (
                state is not None and state.state in ("heat", "off") and state.last_reported <= now
            )
        )
        attrs = state.attributes if valid else {}
        unit = attrs.get("temperature_unit", self.hass.config.units.temperature_unit)
        mode = state.state if valid else None
        on = True if mode == "heat" else False if mode == "off" else None
        measurement = self._states.get(sensor) if sensor else state
        if sensor:
            current = (
                _temperature(measurement.state, measurement.attributes.get("unit_of_measurement"))
                if measurement and _fresh(measurement, now)
                else None
            )
        else:
            current = _temperature(attrs.get("current_temperature"), unit)
        target = _temperature(attrs.get("temperature"), unit)
        problem = None
        if state is None or state.state in ("unknown", "unavailable"):
            problem = "温控器不可用 · 请检查设备连接。"
        elif not valid:
            problem = "温控器读数已过期或时间异常 · 请检查上报。"
        elif on and (not isinstance(unit, str) or unit not in TemperatureConverter.VALID_UNITS):
            problem = "温标无法识别 · 请检查温控器单位。"
        elif on and target is None:
            problem = "实际设定缺失或无效 · 请检查温控器回读。"
        elif on and sensor and current is None:
            problem = "独立室温传感器读数无效或已过期 · 请检查传感器上报。"
        elif on and current is None:
            problem = "室温读数缺失或无效 · 请检查温控器回读。"
        request_state = state
        token = attrs.get("hvac_action")
        if zone.hvac_action_entity:
            request_state = self._states.get(zone.hvac_action_entity)
            token = request_state.state if _fresh(request_state, now) else None
        schedule = co.zone_schedule(key)
        hour_ago = (now.astimezone(UTC) - timedelta(hours=1)).astimezone(now.tzinfo)
        transition = schedule.next_transition(hour_ago)
        return {
            "source": zone.entity_id,
            **({"current_source": sensor} if sensor else {}),
            "request_source": zone.hvac_action_entity,
            "on": on,
            "request": _request(token) if on else (False if on is False else None),
            "current": current,
            "target": target,
            "problem": problem,
            "until": None if sensor else _until(state),
            "current_until": _until(measurement),
            "request_until": _until(request_state)
            if zone.hvac_action_entity or not sensor
            else None,
            "pending": zone.pending_command is not None,
            "manual": bool(zone.manual_override and zone.manual_override.is_active(now)),
            "fixed": zone.mode != c.ZONE_MODE_AUTO,
            "aux": zone.aux_load_enabled or key == co.companion.excluded,
            "transition": not co._grace_elapsed
            or bool(
                transition
                and transition.timestamp() <= now.timestamp()
                and zone.mode == c.ZONE_MODE_AUTO
            ),
            "schedule": _signature(schedule.to_dict(), zone.mode, co.zone_modes_fixed[key]),
        }

    def _can_lower(self, now: datetime) -> bool:
        co = self.co
        outcome = co.compensation
        caps = co.state_machine.capabilities
        boiler = self._states.get(co.boiler_entity)
        if (
            not co.heat_source_enabled
            or co.weather.mode != c.WEATHER_MODE_APPLY
            or co.supply_readback_pending
            or co.supply_readback_mismatch
            or co.degraded
            or not _fresh(boiler, now)
            or not outcome
            or outcome.quality != c.FEEDBACK_VALID
            or outcome.at_floor
            or outcome.executable_suggested is None
            or not caps
            or not caps.target_step
            or caps.min_temp is None
            or outcome.effective_min is None
            or outcome.effective_max is None
        ):
            return False
        actual = _number(boiler.attributes.get("temperature"))
        applied = co.weather.last_applied
        sent = co.weather.snapshot().get("last_applied_at")
        if (
            actual is None
            or applied is None
            or not sent
            or abs(actual - applied) >= caps.target_step / 2
        ):
            return False
        if not 0 <= now.timestamp() - datetime.fromisoformat(sent).timestamp() <= 86400:
            return False
        lower = snap_supply(
            applied - caps.target_step,
            outcome.effective_min,
            outcome.effective_max,
            caps.target_step,
            origin=caps.min_temp,
        )
        return lower is not None and lower < applied

    def frame(self, now: datetime) -> dict[str, Any]:
        co = self.co
        caps = co.state_machine.capabilities
        outside = self._states.get(co.outdoor_entity)
        value = (
            _temperature(outside.state, outside.attributes.get("unit_of_measurement"))
            if outside
            else None
        )
        at = outside.last_updated.astimezone(UTC) if outside else None
        reading = WeatherReading(value, at, c.FEEDBACK_VALID)
        gas_source = co.gas_total_entity
        gas = self._states.get(gas_source)
        collision = bool(self.water and self.water == co.burner_entity)

        def signal(source: str | None, confirmed: bool, since: datetime | None) -> dict:
            state = self._states.get(source)
            return {
                "source": source,
                "confirmed": confirmed and not collision,
                "since": since.isoformat() if since else None,
                "state": state.state if _fresh(state, now) else None,
                "until": _until(state),
            }

        return {
            "rooms": {k: self._room(k, now) for k in co.zones},
            "heating": signal(co.burner_entity, bool(self.since), self.since),
            "dhw": signal(self.water, bool(self.water), None),
            "outdoor_source": co.outdoor_entity,
            "outdoor": co.weather.valid_outdoor(reading, now.astimezone(UTC)),
            "outdoor_until": at + timedelta(seconds=self._outdoor_age) if at else None,
            "gas": {
                "source": gas_source,
                "value": _number(gas.state) if gas else None,
                "unit": gas.attributes.get("unit_of_measurement") if gas else None,
                "at": gas.last_reported if gas else None,
            },
            "control": _signature(
                co.boiler_entity,
                (caps.min_temp, caps.max_temp, caps.target_step, caps.semantics_verified)
                if caps
                else None,
                co.control_mode,
                co.weather.mode,
                co.weather.curve.to_dict(),
                co.weather.feedback_enabled,
                self.config.get(c.CONF_WEATHER_FEEDBACK_MAX_TRIM),
                self.config.get(c.CONF_HEAT_SOURCE),
                co.outdoor_entity,
                co.burner_entity,
                self.since,
            ),
            "can_lower": self._can_lower(now),
            "short_seconds": float(
                self.config.get(c.CONF_SHORT_CYCLE_SECONDS, c.DEFAULT_SHORT_CYCLE_SECONDS)
            ),
            "base_c": float(self.config.get(c.CONF_DEGREE_DAY_BASE_C, c.DEFAULT_DEGREE_DAY_BASE_C)),
        }

    def heating_evidence(self, now: datetime, burner: dict) -> dict[str, str]:
        """Match a legacy observation to a verified raw ignition, never infer it from duration."""
        if not self.since or not self._ready or self.error or self._closed:
            return {}
        reading = self._states.get(self.co.burner_entity)
        if not _fresh(reading, now) or not burner.get("last_started_at"):
            return {}
        start = self.summary.active_heating_start
        if not burner["burning"]:
            interval = self.summary.last_heating_interval
            if not interval or not reading or interval[1] != reading.last_reported.timestamp():
                return {}
            start = interval[0]
        legacy = datetime.fromisoformat(burner["last_started_at"])
        if start is None or not self.since.timestamp() <= start <= legacy.timestamp():
            return {}
        evidence = {"heating_started_at": datetime.fromtimestamp(start, UTC).isoformat()}
        if burner["burning"] and (until := _until(reading)):
            evidence["heating_valid_until"] = until.isoformat()
        return evidence

    def report(
        self, now: datetime, visible: set[str], can_read: Callable[[str], bool], *, can_advise: bool
    ) -> dict:
        if self.error or not self._ready:
            return {"error": self.error or "助手正在加载", "rooms": {}, "items": [], "days": []}
        result = report(
            self.summary,
            now,
            visible=visible,
            can_read=can_read,
            history=not self.journal.error,
            can_advise=can_advise,
        )
        # Only decorate authorized facts after diagnosis. Never extend a sample's lifetime.
        meter = self.co.gas_meter_entity
        source = self.co.gas_total_entity
        if meter and meter != source:
            for day in result["days"]:
                if not day["today"] or "gas" not in day:
                    continue
                if not source or not can_read(meter) or not can_read(source):
                    for key in ("gas", "gas_unit", "gas_reason", "gas_at"):
                        day.pop(key, None)
                    continue
                value = self.co.daily_gas_value(now)
                reading = self.hass.states.get(meter)
                day.update(
                    gas=value,
                    gas_unit="m³",
                    gas_at=reading.last_reported.isoformat()
                    if reading and value is not None
                    else None,
                    gas_reason="" if value is not None else "每日用量暂不可用",
                )
        for key, room in result["rooms"].items():
            zone = self.co.zones[key]
            if self.summary.rooms[key].source != zone.entity_id:
                continue
            if sensor := room.get("current_source"):
                reading = self._states.get(sensor)
                if (
                    room["current"] is None
                    and reading
                    and now.timestamp() - reading.last_reported.timestamp() >= _MAX_AGE
                ):
                    value = _temperature(
                        reading.state, reading.attributes.get("unit_of_measurement")
                    )
                    if value is not None:
                        room["last_reading"] = {
                            "reported_at": reading.last_reported.isoformat(),
                            "current": value,
                        }
                continue
            if room["status"] != "unknown":
                continue
            state = self._states.get(zone.entity_id)
            if (
                not state
                or state.state not in ("heat", "off")
                or now.timestamp() - state.last_reported.timestamp() < _MAX_AGE
            ):
                continue
            attrs = state.attributes
            unit = attrs.get("temperature_unit", self.hass.config.units.temperature_unit)
            current = _temperature(attrs.get("current_temperature"), unit)
            target = (
                _temperature(attrs.get("temperature"), unit)
                if zone.pending_command is None
                else None
            )
            if current is not None or target is not None:
                room["last_reading"] = {
                    "reported_at": state.last_reported.isoformat(),
                    "current": current,
                    "target": target,
                }
        if self.journal.error:
            result["error"] = self.journal.error
        elif self.summary.warnings:
            result["error"] = "部分助手历史不可用"
        return result
