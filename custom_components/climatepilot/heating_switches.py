"""Explicit panel commands. Only the existing heat-source FSM controls the boiler."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError

from .const import CONTROL_MODE_COORDINATE, CONTROL_MODE_PAUSED, HVAC_MODE_HEAT, HVAC_MODE_OFF

if TYPE_CHECKING:
    from .coordinator import ClimatePilotCoordinator

ECHO_TIMEOUT = timedelta(seconds=120)


@dataclass
class Operation:
    rooms: dict[str, str]
    on: bool
    deadline: datetime
    hold: bool = False
    wait_off: bool = False
    until: datetime | None = None
    sent: bool = False
    whole: bool = False


def _bindings(data: Any) -> dict[str, str]:
    if not isinstance(data, dict) or not all(
        isinstance(k, str) and k and isinstance(v, str) and v for k, v in data.items()
    ):
        raise ValueError
    return dict(data)


def _time(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError
    return stamp


class HeatingSwitches:
    """Advance a single operation on state changes or deadlines under cycle_lock."""

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        self.co = coordinator
        self.members: dict[str, str] | None = {}
        self.pending: Operation | None = None
        self.error = ""
        self._failed_stop: dict[str, Any] | None = None
        self.off_confirmed_at: datetime | None = None
        self.sequence = 0

    @property
    def closing(self) -> dict[str, str]:
        return self.pending.rooms if self.pending and not self.pending.on else {}

    @property
    def hold_boiler(self) -> bool:
        return bool(self.pending and self.pending.hold)

    def wakeup(self, now: datetime) -> float:
        op = self.pending
        assert op
        if op.wait_off and not self.co.state_machine.heat_requested:
            # A synchronous OFF echo may not produce a second state event.
            return min(5.0, (op.deadline - now).total_seconds())
        return ((op.until or op.deadline) - now).total_seconds()

    def _rooms(self) -> dict[str, str]:
        return {k: z.entity_id for k, z in self.co.zones.items()}

    def _stop_sources(self) -> dict[str, Any]:
        return {
            "boiler": self.co.boiler_entity,
            "rooms": self.co.room_bindings(),
        }

    @property
    def retry_stop(self) -> bool:
        return self._failed_stop is not None

    def _selected(self) -> dict[str, str]:
        if self.members is None:
            return {}
        rooms = self._rooms()
        if not self.members:
            return rooms
        return {k: v for k, v in self.members.items() if rooms.get(k) == v}

    def status(self) -> dict[str, Any]:
        co = self.co
        rooms = self._rooms()
        modes = {k: co.adapter.snapshot(v).state for k, v in rooms.items()}
        boiler = co.adapter.snapshot(co.boiler_entity).state if co.boiler_entity else None
        active = HVAC_MODE_HEAT in modes.values()
        on = active and co.control_mode == CONTROL_MODE_COORDINATE
        phase = "error" if self.error else "idle"
        message = self.error
        op = self.pending
        if op:
            if op.on:
                phase, message = "starting", "正在开启 · 等待温控器回读"
            elif op.until:
                phase, message = "overrun", "水泵余转中 · 结束后关闭房间"
            elif op.wait_off:
                phase, message = "stopping", "等待锅炉确认停止采暖 · 房间暂时保持开启"
                if co._revoke_failures:
                    message = "撤销采暖请求失败 · 正在重试 · 房间保持开启"
            else:
                phase, message = "stopping", "正在关闭 · 等待温控器回读"
        elif not message and active and not on:
            message = "房间已开 · 尚未接管"
        elif not message and self.members and not self._selected():
            message = "上次参与的房间已失效 · 请单独开启房间"
        state = (
            co.system_id,
            str(co.entry.modified_at),
            co.control_mode,
            rooms,
            modes,
            boiler,
            co.state_machine.heat_requested,
            self.members,
            self.sequence,
            phase,
            message,
        )
        return {
            "entry_id": co.system_id,
            "revision": sha256(repr(state).encode()).hexdigest()[:24],
            "on": on,
            "phase": phase,
            "message": message,
            "retry_stop": self.retry_stop and active,
            "restore_count": len(self._selected()),
            "total_count": len(rooms),
        }

    def snapshot(self) -> dict[str, Any]:
        # Startup must never replay an instruction to open a room.
        data: dict[str, Any] = {"members": self.members}
        if self._failed_stop is not None:
            data["failed_stop"] = self._failed_stop
        if self.off_confirmed_at:
            data["off_confirmed_at"] = self.off_confirmed_at.isoformat()
        op = self.pending
        if op and not op.on:
            data["stop"] = {
                "whole": op.whole,
                "boiler": self.co.boiler_entity,
                "rooms": op.rooms,
                "deadline": op.deadline.isoformat(),
                "hold": op.hold,
                "wait_off": op.wait_off,
                "until": op.until.isoformat() if op.until else None,
                "sent": op.sent,
            }
        return data

    def restore(self, data: Any) -> None:
        try:
            self.members = _bindings(data["members"])
            if "off_confirmed_at" in data:
                self.off_confirmed_at = _time(data["off_confirmed_at"])
            if "failed_stop" in data:
                # Failure details are passive. Only an explicit retry starts a new stop.
                failure = data["failed_stop"]
                if "stop" in data:
                    raise ValueError
                if failure["sources"] == self._stop_sources():
                    reason, failed = failure["reason"], failure["rooms"]
                    if (
                        not isinstance(reason, str)
                        or not reason
                        or not isinstance(failed, list)
                        or any(k not in self.members or k not in self.co.zones for k in failed)
                    ):
                        raise ValueError
                    self.error = self._failure_message(reason, failed)
                    self._failed_stop = failure
                return
            if "stop" not in data:
                return
            stop = data["stop"]
            rooms = _bindings(stop["rooms"])
            configured = self._rooms()
            if (
                not rooms
                or stop["boiler"] != self.co.boiler_entity
                or any(configured.get(k) != v for k, v in rooms.items())
                or any(type(stop[k]) is not bool for k in ("hold", "wait_off", "sent", "whole"))
            ):
                raise ValueError
            self.pending = Operation(
                rooms,
                False,
                _time(stop["deadline"]),
                stop["hold"],
                stop["wait_off"],
                _time(stop["until"]) if stop["until"] is not None else None,
                stop["sent"],
                stop["whole"],
            )
        except (KeyError, TypeError, ValueError):
            self.members = None
            self.error = "房间记忆异常或绑定已变化 · 请检查设备后单独选择房间"

    def _check_start(self, targets: dict[str, str]) -> None:
        co = self.co
        if not targets:
            raise HomeAssistantError("没有可恢复的房间 · 请单独开启房间")
        if not co._grace_elapsed:
            raise HomeAssistantError("启动保护中 · 请稍后重试")
        caps = co.state_machine.capabilities
        if not caps or not caps.semantics_verified or not caps.min_flow_verified:
            raise HomeAssistantError("请先完成热源与最小流量核验")
        boiler = co.adapter.snapshot(caps.entity_id)
        if boiler.state == HVAC_MODE_HEAT and not co.state_machine.heat_requested:
            raise HomeAssistantError("锅炉已由外部开启 · 请先核对原主控")
        for entity in (caps.entity_id, *targets.values()):
            snap = co.adapter.snapshot(entity)
            if snap.state not in (HVAC_MODE_HEAT, HVAC_MODE_OFF) or not {
                HVAC_MODE_HEAT,
                HVAC_MODE_OFF,
            }.issubset(snap.hvac_modes):
                raise HomeAssistantError("设备不可用或不支持采暖开关")

    async def async_command(self, on: bool, zone_id: str | None, revision: str) -> None:
        co = self.co
        if self.pending or revision != self.status()["revision"]:
            raise HomeAssistantError("状态已变化或操作未完成 · 请刷新后重试")
        rooms = self._rooms()
        if not rooms or (zone_id is not None and zone_id not in rooms):
            raise HomeAssistantError("请检查房间配置")
        modes = {k: co.adapter.snapshot(v).state for k, v in rooms.items()}
        active = {k: rooms[k] for k, m in modes.items() if m == HVAC_MODE_HEAT}
        now = co._now()
        if on:
            targets = {zone_id: rooms[zone_id]} if zone_id else self._selected()
            self._check_start(targets)
            self.pending = Operation(targets, True, now + ECHO_TIMEOUT)
        else:
            if any(m not in (HVAC_MODE_HEAT, HVAC_MODE_OFF) for m in modes.values()):
                raise HomeAssistantError("存在离线或状态未知的房间 · 未改变房间记忆")
            if zone_id and zone_id not in active:
                return
            targets = {zone_id: rooms[zone_id]} if zone_id else active
            if not targets and not co.state_machine.heat_requested:
                return
            # A failed whole-house stop can leave only some rooms on. Keep
            # the original selection when finishing that same shutdown.
            retry = self.retry_stop and active.items() <= self._selected().items()
            if active and not retry:
                self.members = (
                    active if not zone_id else {k: v for k, v in active.items() if k != zone_id}
                )
            last = targets == active
            self.pending = Operation(
                targets, False, now + ECHO_TIMEOUT, hold=last, whole=zone_id is None
            )
            if last and co.control_mode != CONTROL_MODE_PAUSED:
                co._set_control_mode(CONTROL_MODE_PAUSED)
        self.sequence += 1
        self.error = ""
        self._failed_stop = None
        if not on and not await co.async_flush_for_reload():
            self._fail("房间记忆保存失败 · 未关闭温控器 · 请检查存储后重试")

    def _failure_message(self, reason: str, failed: list[str]) -> str:
        if not failed:
            return reason
        names = "、".join(self.co.zones[k].name or k for k in failed)
        return f"{reason} · {names} · 请核对后重试"

    def _fail(self, reason: str, rooms: list[str] | None = None) -> None:
        failed = rooms or []
        if self.pending and self.pending.whole:
            self._failed_stop = {
                "sources": self._stop_sources(),
                "reason": reason,
                "rooms": failed,
            }
        self.error = self._failure_message(reason, failed)
        self.pending = None

    def cancel_start(self) -> None:
        if self.pending and self.pending.on:
            self._fail("协调已暂停 · 开启命令已发出 · 请核对房间状态")

    def _ready_to_close(self, op: Operation, now: datetime) -> bool:
        co = self.co
        fsm = co.state_machine
        if not op.hold and not any(
            k not in op.rooms and co._zone_demands_heat(z) for k, z in co.zones.items()
        ):
            op.hold = True
        boiler = co.adapter.snapshot(co.boiler_entity).state if co.boiler_entity else None
        if boiler == HVAC_MODE_HEAT and not (fsm.heat_requested or op.wait_off):
            self._fail("锅炉由外部开启 · 请核对原主控后再关房间")
            return False
        if not op.hold and boiler in (HVAC_MODE_OFF, HVAC_MODE_HEAT):
            return True
        op.hold = True
        if fsm.heat_requested:
            op.wait_off = True
        if fsm.heat_requested or boiler != HVAC_MODE_OFF:
            if now >= op.deadline:
                self._fail("锅炉未确认停止 · 房间保持开启 · 请检查热源")
            return False
        if not op.until and (op.wait_off or fsm.last_off_at):
            op.wait_off = False
            op.until = (self.off_confirmed_at or now) + timedelta(seconds=fsm.pump_overrun)
        if op.until and now < op.until:
            return False
        op.until = None
        return True

    async def async_advance(self, now: datetime) -> None:
        co = self.co
        # Revocation can also come from the season switch or a normal cycle.
        # A late OFF echo must not consume the pump's circulation interval.
        revoked = co.state_machine.last_off_at
        if revoked and co.boiler_entity and not co.state_machine.heat_requested:
            if co.adapter.snapshot(co.boiler_entity).state != HVAC_MODE_OFF:
                self.off_confirmed_at = None
            elif self.off_confirmed_at is None or self.off_confirmed_at < revoked:
                self.off_confirmed_at = now
        op = self.pending
        if not op:
            return
        target = HVAC_MODE_HEAT if op.on else HVAC_MODE_OFF
        if not op.sent:
            if not op.on and not self._ready_to_close(op, now):
                return
            failed = []
            for k, entity in op.rooms.items():
                if co.adapter.snapshot(entity).state == target:
                    continue
                if not await co.adapter.async_set_hvac_mode(entity, target):
                    failed.append(k)
            op.sent = True
            op.deadline = now + ECHO_TIMEOUT
            await co._async_sync_zones(now)
            if failed:
                self._fail("开关下发失败", failed)
                return
        waiting = [k for k, v in op.rooms.items() if co.adapter.snapshot(v).state != target]
        if waiting:
            if now >= op.deadline:
                self._fail("未确认开关状态", waiting)
            return
        if op.on:
            try:
                self._check_start(op.rooms)
            except HomeAssistantError as err:
                self._fail(str(err))
                return
            if co.control_mode != CONTROL_MODE_COORDINATE:
                co._set_control_mode(CONTROL_MODE_COORDINATE)
            self.members = {
                k: v
                for k, v in self._rooms().items()
                if co.adapter.snapshot(v).state == HVAC_MODE_HEAT
            }
        self.pending = None
