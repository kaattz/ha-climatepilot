"""Bridge raw HA observations to one bounded companion decision per control cycle."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_state_report_event,
)

from . import const as c
from .companion_heating import CompanionHeating
from .companion_settings import DEFAULT_COMPANION
from .companion_window import BurnWindow
from .daytime_heating import Room, valid_illuminance
from .daytime_settings import DEFAULT_DAYTIME
from .diagnostics_engine import classify_burner_state, is_error_state
from .models import PendingCommand, SetpointDecision
from .options_flow import burner_confirmed_at
from .zone_coordinator import zone_request

if TYPE_CHECKING:
    from .coordinator import ClimatePilotCoordinator

_LOGGER = logging.getLogger(__name__)
MAX_AGE = 2 * c.DEFAULT_PERIODIC_AUDIT


class CompanionRuntime:
    """No boiler commands, no changes to schedules, no decisions in the diagnostic path."""

    def __init__(self, co: ClimatePilotCoordinator, options: dict[str, Any]) -> None:
        self.co = co
        self.config = {**DEFAULT_COMPANION, **(options.get("companion") or {})}
        self.day = {**DEFAULT_DAYTIME, **(options.get("daytime") or {})}
        self.enabled = self.config["mode"] != "off"
        self.smart = self.config["mode"] == "smart"
        self.confirmed = burner_confirmed_at(options) if self.smart else None
        self.water = options.get(c.CONF_DHW_BURNER_STATE_ENTITY)
        self.lux = self.day["lux_entity"] if self.config["sun_guard"] else None
        self.engine = CompanionHeating(self.config)
        self.window = BurnWindow(self.config["window_minutes"], self.config["burn_minutes"])
        self.status: dict[str, dict] = {}
        self.hold: str | None = None
        self.trial: str | None = None
        self.excluded: str | None = None
        self._normal: SetpointDecision | None = None
        self._wake: float | None = None
        self._unsubs = []
        self._strong = None
        self._room = Room({})
        self._reports: dict[str, float] = {}
        self._raw = {}
        self._sources = {
            s for z in co.zones.values() for s in (z.entity_id, z.hvac_action_entity) if s
        }
        self._sources.update(s for s in (self.lux, co.boiler_entity) if s)
        if self.smart:
            self._sources.update(s for s in (co.burner_entity, self.water) if s)
        self._snapshot = ()
        self._restore_stamp = None
        self._interrupted: str | None = None
        self._requested = False
        self._trial_until: float | None = None

    def start(self) -> None:
        if self.enabled and self._sources:
            self._sample(self.co._now())
            for listen in (async_track_state_change_event, async_track_state_report_event):
                self._unsubs.append(
                    listen(self.co.hass, sorted(self._sources), self._observe_event)
                )

    def stop(self) -> None:
        while self._unsubs:
            self._unsubs.pop()()

    def _stamp(self) -> tuple:
        devices = tuple(
            (k, s.last_updated if (s := self.co.hass.states.get(k)) else None)
            for k in self._sources
        )
        return devices, tuple(zone.control_stamp for zone in self.co.zones.values())

    def _until(self, at: float) -> None:
        self._wake = min(at, self._wake) if self._wake is not None else at

    def delay(self, now: datetime) -> float | None:
        if self._wake is not None:
            return max(0.0, self._wake - now.timestamp())
        return None

    @callback
    def _observe_event(self, event) -> None:
        # Capture short-lived changes before normal coordinator debouncing. Only
        # an eligible pair or a changed protection needs another control cycle.
        if self.co._unloaded or not self._unsubs:
            return
        data = event.data
        entity = data["entity_id"]
        new = data.get("new_state")
        now = event.time_fired
        old = self.window.deadline
        if self.engine.monitored_trigger or (self.smart and not self.engine.has_session):
            _, problem = self._sample(now, entity, new)
            if self.engine.monitored_trigger and problem and not self._interrupted:
                # Only the control cycle may decide whether to cancel or restore.
                self._interrupted = problem
                self.co.hass.async_create_task(self.co.async_request_refresh())
                return
        if entity == self.lux and "old_state" in data:
            self.co.hass.async_create_task(self.co.async_request_refresh())
        elif self.window.deadline and old != self.window.deadline:
            self._until(self.window.deadline)
            self.co._schedule_next_wakeup(self.co._now())

    @staticmethod
    def _flame(state, kind: str) -> bool | None:
        if not state or is_error_state(state.state):
            return None
        on, reported, known = classify_burner_state(state.state, circuit=kind)
        return on if known and (not on or reported == kind) else None

    def _sample(self, now: datetime, changed=None, value=None) -> tuple[str | None, str | None]:
        co = self.co
        ts = now.timestamp()
        states = {}
        # HA can deliver a burst after its state machine already contains the
        # last telegram. Apply raw events one at a time, then resync on audit.
        if changed:
            self._raw[changed] = value
        for key in self._sources:
            if not changed:
                self._raw[key] = co.hass.states.get(key)
            state = self._raw.get(key)
            if state:
                report = (
                    (ts if key == changed else self._reports.get(key, ts))
                    if changed
                    else state.last_reported.timestamp()
                )
                previous = self._reports.get(key, report)
                if report - previous >= MAX_AGE or report < previous:
                    self.window.reset()
                    if key == self.lux:
                        self._strong = None
                    self._room.samples.clear()
                self._reports[key] = report
                if not 0 <= ts - report < MAX_AGE:
                    state = None
                elif not changed:
                    self._until(report + MAX_AGE)
            states[key] = state

        demands = []
        problem = None
        for zid, zone in co.zones.items():
            state = states.get(zone.entity_id)
            if not state or state.state not in ("heat", "off"):
                problem = "房间状态无效或已过期"
                break
            if state.state == "off":
                if zid == self.config["zone_id"]:
                    problem = "陪伴房间已关闭"
                continue
            action = state.attributes.get("hvac_action")
            if zone.hvac_action_entity:
                src = states.get(zone.hvac_action_entity)
                action = src.state if src else None
            token = str(action).lower().strip()
            if token in ("on", "heating", "heat", "1", "true"):
                demands.append(zid)
            elif token not in ("off", "idle", "0", "false"):
                problem = "房间请求未知"
                break
        others = [z for z in demands if z != self.config["zone_id"]]
        trigger = (
            others[0] if len(others) == 1 and others[0] in self.config["trigger_ids"] else None
        )
        if changed and self.engine.monitored_trigger:
            # A complete withdrawal and resumption can land in one HA refresh.
            # Only a request added after our first dispatch may join the trigger.
            requesting = self.config["zone_id"] in demands
            if trigger != self.engine.monitored_trigger:
                problem = problem or "原房间单独请求已中断"
            elif requesting and not self.engine.request_id:
                problem = "本房间已在正常请求供暖"
            elif self._requested and not requesting:
                problem = "本房间已停止请求供暖"
            self._requested = requesting
        if self.smart:
            boiler = states.get(co.boiler_entity)
            flame = self._flame(states.get(co.burner_entity), c.CIRCUIT_HEATING)
            dhw = self._flame(states.get(self.water), c.CIRCUIT_DHW)
            if not self.confirmed or now < self.confirmed or flame is None or dhw is None:
                problem = "等待两路有效且独立的燃烧信号"
            elif not boiler or boiler.state != "heat":
                problem = "锅炉采暖未开启或状态未知"
            elif dhw and not self.engine.request_id:
                problem = "生活热水正在燃烧"
            blocked = (
                problem
                or dhw
                or not co.writes_enabled
                or self.engine.has_session
                or (self.engine.cooldown_until and now < self.engine.cooldown_until)
            )
            self.window.observe(ts, trigger if not blocked and len(demands) == 1 else None, flame)
            if not changed and (end := self.window.deadline) and end > ts:
                self._until(end)
        return trigger, problem

    def _solar(self, zone, now: datetime) -> str | None:
        if not self.config["sun_guard"]:
            return None
        state = self.co.hass.states.get(self.lux) if self.lux else None
        lux = valid_illuminance(state, now)
        current = self.co.hass.states.get(zone.entity_id)
        trend = None
        if (
            current
            and zone.current_temperature is not None
            and self.co._fresh_room_state(current, now)
        ):
            trend = self._room.trend(now, current.last_reported, zone.current_temperature)
        else:
            self._room.samples.clear()
        if lux is None or lux < self.day["strong_lux"]:
            self._strong = None
            return "日照保护等待有效照度" if lux is None else None
        self._strong = self._strong or now
        until = self._strong + timedelta(minutes=self.day["strong_minutes"])
        if now < until:
            self._until(until.timestamp())
        elif trend is None or trend >= 0.3:
            return "日照保护 · 持续强光且室温上升或趋势不明"
        return None

    def evaluate(self, now: datetime) -> None:
        self.hold = self.trial = self.excluded = self._wake = None
        self.status.clear()
        if not self.enabled and not self.engine.has_session:
            return
        co = self.co
        key = self.engine.zone_id or self.config["zone_id"]
        zone = co.zones.get(key)
        if not zone or (self.engine.entity_id and self.engine.entity_id != zone.entity_id):
            _LOGGER.warning("Companion thermostat binding changed; check the previous setpoint")
            self.engine.restore(None, now)
            self.window.reset()
            return
        trigger, block = self._sample(now)
        if self.engine.has_session:
            block = block or self._interrupted
            if (
                not self.engine.request_id
                and self._trial_until
                and now.timestamp() > self._trial_until
            ):
                block = "低负荷燃烧记录已过期"
        self._interrupted = None
        sun = self._solar(zone, now) if self.enabled else None
        request = zone_request(zone)
        normal = self._normal = co.zone_decisions.get(key)
        expected = normal.effective if normal else None
        snapshot = co.adapter.snapshot(zone.entity_id)
        state = co.hass.states.get(zone.entity_id)
        fresh = (
            co._fresh_room_state(state, now)
            and state.attributes.get("temperature_unit", co.hass.config.units.temperature_unit)
            == "°C"
        )
        if zone.hvac_action_entity:
            fresh = fresh and co._fresh_room_state(co.hass.states.get(zone.hvac_action_entity), now)
        usable = bool(
            fresh
            and co.writes_enabled
            and not co._heating.pending
            and co.heat_state != c.FSM_DEGRADED
            and zone.hvac_mode == "heat"
            and key not in co._heating.closing
            and key not in co._daytime_hold
            and request is not None
            and normal
            and snapshot.temperature is not None
        )
        weather = co.daytime_status.get("zones", {}).get(key, {})
        if not usable:
            block = "等待有效回读或采暖控制恢复"
        elif c.REASON_PANEL_WRITEBACK in zone.reason_codes:
            block = "温控器回写与计划不同 · 暂停陪伴"
        elif sun:
            block = sun
        elif normal.source == c.SOURCE_COLD_ADJUSTMENT or (
            weather.get("applied") and weather.get("companion_blocked")
        ):
            block = "已有温度修正生效"
        elif trigger and (
            zone_request(co.zones[trigger]) is not True
            or co.zones[trigger].mode != c.ZONE_MODE_AUTO
            or trigger in co._heating.closing
            or trigger in co._daytime_hold
        ):
            block = "触发房间状态不适用"
        if block:
            self.window.reset()
        confirmed = zone.last_confirmed_write
        result = self.engine.evaluate(
            now,
            zone_id=key,
            entity_id=zone.entity_id,
            trigger_id=trigger,
            normal=expected,
            actual=snapshot.temperature,
            current=snapshot.current_temperature,
            step=snapshot.target_step or zone.target_step,
            cap=zone.max_temp,
            request=request,
            block=block,
            pending=bool(zone.pending_command),
            can_restore=usable,
            tolerance=zone.tolerance,
            confirmed_id=confirmed.request_id if confirmed else None,
            confirmed_at=confirmed.at if confirmed else None,
            manual=zone.mode != c.ZONE_MODE_AUTO
            or bool(zone.manual_override and zone.manual_override.is_active(now)),
            slot=str((co._zone_slot_keys.get(key), normal.source if normal else None)),
            low_load=self.window.ready(now.timestamp()),
        )
        self._requested = result.target is not None and request is True
        if result.consumed:
            self._trial_until = self.window.valid_until
            self.window.reset()
        if result.wake_at and result.wake_at > now:
            self._until(result.wake_at.timestamp())
        self.status[key] = {
            "phase": result.phase,
            "reason": result.reason,
            "normal": expected,
            "target": result.target,
            "actual": snapshot.temperature,
            "request": request,
        }
        if result.hold:
            self.hold = key
        elif result.phase == "restoring":
            self._restore_stamp = state.last_updated
            if (
                self.engine.restore_attempts > co.zone_coordinator.retry_max
                and not zone.pending_command
            ):
                self.hold = key
                self.status[key].update(
                    phase="restore_blocked", reason="恢复未获确认 · 请核对温控器设定"
                )
        if self.engine.has_session:
            self.excluded = key
        if result.phase == "trial":
            self.trial = key
            self._snapshot = self._stamp()
        if result.target is not None:
            zone.effective_setpoint = result.target
            zone.reason_codes = (c.SOURCE_COMPANION,)
            co.zone_decisions[key] = SetpointDecision(
                key,
                result.target,
                expected,
                c.SOURCE_COMPANION,
                zone.reason_codes,
                result.target - expected,
            )
            if weather:
                weather["effective"] = result.target

    def allow_restore(self, zone, now) -> bool:
        """A previous room write may have yielded to a newer user action."""
        info = self.status.get(zone.zone_id)
        if not info or info["phase"] != "restoring":
            return True
        state = self.co.hass.states.get(zone.entity_id)
        if not state or state.last_updated != self._restore_stamp or not self.co.writes_enabled:
            self._until(now.timestamp() + 1)
            return False
        self.engine.restoring()
        return True

    def _cancel_trial(self, now, zone, reason, sent=False):
        self.engine.failed(now, reason, sent=sent)
        self.status[zone.zone_id].update(
            phase="restoring" if self.engine.has_session else "blocked", reason=reason, target=None
        )
        self.co.zone_decisions[zone.zone_id] = self._normal
        zone.effective_setpoint = self._normal.effective
        zone.reason_codes = self._normal.reason_codes
        weather = self.co.daytime_status.get("zones", {}).get(zone.zone_id, {})
        if weather:
            weather["effective"] = self._normal.effective
        self.trial = None
        if self.engine.has_session:
            self._until(now.timestamp() + 1)

    async def ensure_saved(self, zone, command: PendingCommand, now: datetime) -> bool:
        """Persist attribution before a trial. Recheck physical inputs after the await."""
        self.engine.issued(now, command.request_id, command.expires_at)
        await self.co._async_save_state()
        data = await self.co.store.async_load()
        saved = data.get("zones", {}).get(zone.zone_id, {})
        if (
            saved.get("trial_command") != command.to_dict()
            or data.get("companion") != self.engine.dump()
        ):
            self._cancel_trial(now, zone, "无法保存恢复信息 · 已暂停试调")
            return False
        dispatch = self.co._now()
        block = self.engine.dispatch_block(
            dispatch,
            command.request_id,
            low_load_until=self._trial_until,
            next_slot=self.co.zone_schedule(zone.zone_id).next_transition(now),
        )
        if block:
            self._cancel_trial(dispatch, zone, block)
            return False
        if (
            self._interrupted
            or self._snapshot != self._stamp()
            or not self.co.writes_enabled
            or self.co._unloaded
        ):
            self._cancel_trial(dispatch, zone, "设备状态已变化 · 取消本次试调")
            return False
        # Storage time cannot count toward the minimum interval between real
        # service calls. The reservation and session deadlines stay fixed.
        command.issued_at = zone.last_write_at = dispatch
        self.status[zone.zone_id].update(phase="confirming", reason="等待临时设定回读")
        self._until(command.expires_at.timestamp())
        return True

    def write_failed(self, zone, now):
        if self.trial == zone.zone_id:
            self._cancel_trial(now, zone, "陪伴设定下发失败 · 等待核对", sent=True)
