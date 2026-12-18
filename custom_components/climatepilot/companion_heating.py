"""Bounded companion-room trials. No device access or heat-source commands."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import Any

from .const import DEFAULT_ECHO_GRACE, DEFAULT_ZONE_TOLERANCE

REQUEST_WAIT = timedelta(minutes=3)


@dataclass(frozen=True, slots=True)
class CompanionDecision:
    """Only a trial permits writing a temporary target."""

    phase: str
    reason: str
    target: float | None = None
    hold: bool = False
    wake_at: datetime | None = None
    consumed: bool = False


@dataclass(slots=True)
class _Session:
    zone_id: str
    entity_id: str
    trigger_id: str
    normal: float
    step: float
    mode: str
    slot: str
    targets: list[float] = field(default_factory=list)
    request_id: str | None = None
    started_at: datetime | None = None
    ends_at: datetime | None = None
    expires_at: datetime | None = None
    confirmed_at: datetime | None = None
    active: bool = False
    exit_reason: str = ""
    restore_attempts: int = 0


def _finite(*values: float | None) -> bool:
    return all(type(v) in (int, float) and isfinite(v) for v in values)


class CompanionHeating:
    """Evaluate one companion slot after ordinary room targets have been decided.

    The caller supplies a single genuine trigger (excluding this session's own
    request), the current room snapshot and any external protection reason.
    Candidate selection, dispatch, matching echo and heat request are distinct.
    """

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self._session: _Session | None = None
        self._before_dispatch: _Session | None = None
        self._proposal: float | None = None
        self.cooldown_until: datetime | None = None

    @property
    def has_session(self) -> bool:
        return self._session is not None

    @property
    def zone_id(self) -> str | None:
        return self._session.zone_id if self._session else None

    @property
    def entity_id(self) -> str | None:
        return self._session.entity_id if self._session else None

    @property
    def monitored_trigger(self) -> str | None:
        """Stop tracking request interruptions as soon as recovery starts."""
        run = self._session
        return run.trigger_id if run and not run.exit_reason else None

    @property
    def request_id(self) -> str | None:
        return self._session.request_id if self._session else None

    def dispatch_block(
        self,
        now: datetime,
        request_id: str,
        *,
        low_load_until: float | None,
        next_slot: datetime | None,
    ) -> str | None:
        """Recheck the reservation against the clock after all storage awaits."""
        run = self._session
        if not run or run.request_id != request_id or run.exit_reason:
            return "陪伴计划已变化"
        if now >= run.ends_at:
            return "已到最长陪伴时间"
        if now >= run.expires_at:
            return "临时设定回读超时"
        if next_slot is not None and now >= next_slot:
            return "正常时段已改变"
        if (
            len(run.targets) == 1
            and low_load_until is not None
            and now.timestamp() > low_load_until
        ):
            return "低负荷燃烧记录已过期"
        return None

    @property
    def restore_attempts(self) -> int:
        return self._session.restore_attempts if self._session else 0

    def restoring(self) -> None:
        """Count dispatches, including accepted requests that never echo."""
        if self._session and self._session.exit_reason:
            self._session.restore_attempts += 1

    def evaluate(
        self,
        now: datetime,
        *,
        zone_id: str,
        entity_id: str,
        trigger_id: str | None,
        normal: float | None,
        actual: float | None,
        current: float | None,
        step: float | None,
        cap: float | None,
        request: bool | None,
        low_load: bool = False,
        block: str | None = None,
        pending: bool = False,
        manual: bool = False,
        slot: str = "",
        confirmed_id: str | None = None,
        confirmed_at: datetime | None = None,
        can_restore: bool = True,
        tolerance: float = DEFAULT_ZONE_TOLERANCE,
    ) -> CompanionDecision:
        now = now.astimezone(UTC)
        self._proposal = None
        run = self._session
        mode = self.config.get("mode", "off")
        if run and (run.zone_id != zone_id or run.entity_id != entity_id):
            self._stop(now, "房间绑定已更换")
            self._session = None
            return CompanionDecision("restore_blocked", "原温控器已换绑。请核对设定", hold=True)
        if manual:
            self._stop(now, "手动调温优先")
            self._session = None
            return CompanionDecision("manual", "手动调温优先")

        if not run:
            if mode == "off":
                return CompanionDecision("off", "陪伴供暖已关闭")
            if self.cooldown_until and now < self.cooldown_until:
                return CompanionDecision("cooldown", "陪伴冷却中", wake_at=self.cooldown_until)
            self.cooldown_until = None
        if mode not in ("smart", "sync") or zone_id != self.config.get("zone_id"):
            block = "陪伴供暖已关闭或配置已更改"
        elif (
            not trigger_id or trigger_id == zone_id or trigger_id not in self.config["trigger_ids"]
        ):
            block = block or "等待一个触发房间单独请求供暖"
        elif not can_restore or request is None or not _finite(normal, actual, current, step, cap):
            block = block or "等待有效的温控器回读"
        elif step <= tolerance or step > 1 or round(round(normal / step) * step, 3) != normal:
            block = "温控器步进不适合陪伴调温"
        elif run and (run.mode, run.trigger_id, run.normal, run.slot, run.step) != (
            mode,
            trigger_id,
            normal,
            slot,
            step,
        ):
            block = "触发房间、时段或正常目标已改变"
        elif run and run.ends_at and now >= run.ends_at:
            block = "已到最长陪伴时间"
        elif not run or not run.targets:
            if request:
                block = "本房间已在正常请求供暖"
            elif pending or abs(actual - normal) > tolerance:
                block = "等待正常设定回读"
            elif not run and mode == "smart" and not low_load and not block:
                return CompanionDecision("idle", "等待连续两次低负荷燃烧")

        if not block:
            ceiling = min(cap, self.config["cap"])
            limit = min(ceiling, normal + 1)
            if (
                current >= ceiling
                or normal >= ceiling
                or (run and run.targets and run.targets[-1] > limit)
            ):
                block = "已达到陪伴温度上限"
        if block or (run and run.exit_reason):
            self._stop(now, block)
            if self._session:
                return self._recover(now, normal, actual, can_restore, tolerance)
            return CompanionDecision("blocked", block)

        if run and run.targets:
            target = run.targets[-1]
            matching = abs(actual - target) <= tolerance
            if run.confirmed_at is None:
                if matching and confirmed_id == run.request_id:
                    observed = confirmed_at or now
                    if observed <= run.expires_at:
                        run.confirmed_at = observed
                    else:
                        self._stop(now, "临时设定回读超时")
                elif now < run.expires_at:
                    return CompanionDecision(
                        "confirming",
                        "等待临时设定回读",
                        target,
                        True,
                        min(run.expires_at, run.ends_at),
                    )
                else:
                    self._stop(now, "临时设定回读超时")
            if not run.exit_reason:
                if not matching or pending:
                    self._stop(now, "陪伴设定已改变")
                elif request:
                    run.active = True
                    return CompanionDecision(
                        "active", "本房间已请求供暖", target, True, run.ends_at
                    )
                elif run.active:
                    self._stop(now, "本房间已停止请求供暖")
                elif now < run.confirmed_at + REQUEST_WAIT:
                    return CompanionDecision(
                        "waiting",
                        "设定已确认 · 等待本房间请求供暖",
                        target,
                        True,
                        min(run.confirmed_at + REQUEST_WAIT, run.ends_at),
                    )
            if run.exit_reason:
                return self._recover(now, normal, actual, can_restore, tolerance)

        # The reference temperature never tracks the rising room temperature.
        # Every attempt is one device step from the previous *confirmed* target.
        attempts = len(run.targets) if run else 0
        proposal = round(normal + (attempts + 1) * step, 3)
        second = round(normal + 2 * step, 3)
        available = proposal > current or (attempts == 0 and current < second <= limit)
        if attempts >= 2 or proposal > limit or not available or proposal - actual <= tolerance:
            self._stop(now, "本房间未发出供暖请求")
            if self._session:
                return self._recover(now, normal, actual, can_restore, tolerance)
            return CompanionDecision("blocked", "没有可用的陪伴调温档位")
        if not run:
            self._session = _Session(zone_id, entity_id, trigger_id, normal, step, mode, slot)
        self._proposal = proposal
        return CompanionDecision(
            "trial",
            "准备试调" if not attempts else "准备第二档试调",
            target=proposal,
            wake_at=run.ends_at if run else None,
            consumed=not run and mode == "smart",
        )

    def issued(self, now: datetime, request_id: str, expires_at: datetime) -> None:
        """Mark a reserved write just before persisting and dispatching it."""
        run = self._session
        if not run or self._proposal is None:
            raise ValueError("No companion trial is ready to send")
        # A refused pre-dispatch save must leave ownership of the first
        # confirmed step intact when reserving a second step.
        self._before_dispatch = run if run.targets else None
        if not run.targets:
            run.started_at = now.astimezone(UTC)
            run.ends_at = run.started_at + timedelta(minutes=self.config["max_minutes"])
        self._session = replace(
            run,
            request_id=request_id,
            expires_at=expires_at.astimezone(UTC),
            confirmed_at=None,
            targets=[*run.targets, self._proposal],
        )
        self._proposal = None

    def failed(self, now: datetime, reason: str, *, sent: bool = True) -> None:
        """A failed service call may still have reached the thermostat."""
        if not sent:
            self._session = self._before_dispatch
        self._stop(now.astimezone(UTC), reason)

    def _stop(self, now: datetime, reason: str) -> None:
        run = self._session
        self._proposal = None
        if not run or not run.targets:
            self._session = None
        elif not run.exit_reason:
            run.exit_reason = reason
            self.cooldown_until = now + timedelta(minutes=self.config.get("cooldown_minutes", 30))

    def _recover(
        self,
        now: datetime,
        normal: float | None,
        actual: float | None,
        can_restore: bool,
        tolerance: float,
    ) -> CompanionDecision:
        """Allow the normal arbiter through only when attribution is safe."""
        run = self._session
        if not can_restore or not _finite(normal, actual):
            return CompanionDecision(
                "restore_blocked", f"{run.exit_reason} · 等待安全恢复", hold=True
            )
        if abs(actual - run.targets[-1]) <= tolerance:
            # A matching read during recovery can only authorize a return to
            # normal control. It cannot authorize another heating trial.
            run.confirmed_at = run.confirmed_at or now
        if abs(actual - normal) <= tolerance:
            until = run.expires_at + timedelta(seconds=DEFAULT_ECHO_GRACE)
            if run.confirmed_at is None and now < until:
                return CompanionDecision(
                    "restoring", f"{run.exit_reason} · 等待可能的迟到回读", hold=True, wake_at=until
                )
            self._session = None
            return CompanionDecision(
                "restored", f"{run.exit_reason} · 已恢复正常设定", wake_at=self.cooldown_until
            )
        if any(abs(actual - value) <= tolerance for value in (run.normal, *run.targets)):
            return CompanionDecision("restoring", f"{run.exit_reason} · 正在恢复正常设定")
        return CompanionDecision("restore_blocked", "无法确认设定来源。请核对温控器", hold=True)

    def dump(self) -> dict[str, Any]:
        """Unsent trials are ephemeral. Issued ones must survive a restart."""
        payload = {}
        if self.cooldown_until:
            payload["cooldown_until"] = self.cooldown_until.isoformat()
        if self._session and self._session.targets:
            payload["session"] = {
                key: value.isoformat() if isinstance(value, datetime) else value
                for key, value in asdict(self._session).items()
            }
        return payload

    def restore(self, data: dict[str, Any] | None, now: datetime) -> None:
        """Never resume a trial or treat HA downtime as observed heat demand."""
        self._session = None
        self._before_dispatch = None
        self._proposal = None
        data = data or {}
        until = data.get("cooldown_until")
        self.cooldown_until = datetime.fromisoformat(until) if until else None
        saved = data.get("session")
        if saved:
            run = _Session(**saved)
            for key in ("started_at", "ends_at", "expires_at", "confirmed_at"):
                value = saved.get(key)
                if value:
                    setattr(run, key, datetime.fromisoformat(value))
            self._session = run
            self._stop(now.astimezone(UTC), "重启或重新加载后结束陪伴")
