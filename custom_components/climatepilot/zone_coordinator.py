"""Per-zone write coordination for ClimatePilot (design doc 4.4, 4.7).

This module answers two questions, both of which must never be answered by
guessing:

1. **Did the user change the setpoint, or is this our own write echoing back?**
   KNX panels have no Home Assistant user identity, so ``context.user_id`` is
   only a weak hint (design doc 4.4). The reliable signal is the pending-command
   transaction: a readback that matches a write we issued inside its confirmation
   window is our own echo. Without an earlier target, an ordinary first
   reading only establishes the comparison value.
2. **Should this setpoint be written right now?** Writes are throttled per zone,
   retried with bounded backoff, and suppressed while the device is unreachable.

The class is pure Python: the caller (``coordinator``) supplies snapshots and
performs the actual service call.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from .const import (
    DEFAULT_ECHO_GRACE,
    DEFAULT_PENDING_TIMEOUT,
    DEFAULT_WRITE_MIN_INTERVAL,
    DEFAULT_WRITE_RETRY_BACKOFF,
    DEFAULT_WRITE_RETRY_MAX,
    DEFAULT_ZONE_TOLERANCE,
    FEEDBACK_STALE,
    FEEDBACK_UNAVAILABLE,
    FEEDBACK_UNCERTAIN,
    FEEDBACK_VALID,
    HVAC_ACTION_HEATING,
    HVAC_ACTION_OFF,
    HVAC_MODE_HEAT,
    HVAC_MODE_OFF,
    OVERRIDE_NEXT_SCHEDULE,
    REASON_ENTITY_UNAVAILABLE,
    REASON_LATE_ECHO,
    REASON_PANEL_WRITEBACK,
    REASON_THROTTLED,
    REASON_TOLERANCE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    ZONE_MODE_AUTO,
)
from .models import (
    ConfirmedWrite,
    PendingCommand,
    SetpointDecision,
    WriteDecision,
    ZoneState,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .climate_adapter import ClimateSnapshot
    from .temperature_arbiter import TemperatureArbiter


#: Outcome of inspecting a device readback.
SYNC_ECHO = "echo"
SYNC_EXTERNAL = "external"
SYNC_UNCHANGED = "unchanged"
SYNC_UNCERTAIN = "uncertain"

# KNX panels can retransmit a whole-degree value ~200 ms after an
# optimistic half-degree acknowledgement. This is not the 90 s echo window.
PANEL_WRITEBACK_WINDOW = timedelta(milliseconds=500)


def zone_request(zone: ZoneState) -> bool | None:
    """Share one three-state demand signal across control, diagnostics and HA."""
    if zone.feedback_quality != FEEDBACK_VALID or zone.hvac_mode in (
        None,
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    ):
        return None
    if zone.hvac_mode == HVAC_MODE_OFF:
        return False
    if zone.hvac_action is None:
        return None
    return zone.hvac_action == HVAC_ACTION_HEATING


@dataclass(frozen=True, slots=True)
class SyncOutcome:
    """What a readback turned out to be."""

    kind: str
    zone_id: str
    value: float | None
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ZoneWritePlan:
    """The full plan for one zone in one evaluation cycle."""

    zone_id: str
    decision: SetpointDecision | None
    write: WriteDecision | None

    @property
    def should_write(self) -> bool:
        return bool(self.write and self.write.should_write)


class ZoneCoordinator:
    """Owns per-zone write state: pending commands, throttling and retries."""

    def __init__(
        self,
        arbiter: TemperatureArbiter,
        *,
        min_write_interval: float = DEFAULT_WRITE_MIN_INTERVAL,
        pending_timeout: float = DEFAULT_PENDING_TIMEOUT,
        echo_grace: float = DEFAULT_ECHO_GRACE,
        retry_max: int = DEFAULT_WRITE_RETRY_MAX,
        retry_backoff: float = DEFAULT_WRITE_RETRY_BACKOFF,
        default_tolerance: float = DEFAULT_ZONE_TOLERANCE,
    ) -> None:
        self.arbiter = arbiter
        self.min_write_interval = min_write_interval
        self.pending_timeout = pending_timeout
        self.echo_grace = echo_grace
        self.retry_max = retry_max
        self.retry_backoff = retry_backoff
        self.default_tolerance = default_tolerance
        #: zone_id -> monotonic-ish count of consecutive failed attempts
        self._failures: dict[str, int] = {}
        self._next_retry: dict[str, datetime] = {}

    # ------------------------------------------------------------------
    # Reads from the device
    # ------------------------------------------------------------------
    def sync_from_device(
        self,
        zone: ZoneState,
        snapshot: ClimateSnapshot | None,
        now: datetime,
        *,
        user_setpoint: bool = False,
    ) -> SyncOutcome:
        """Fold a device readback into the zone's arbitration state.

        Returns what the readback was, so the coordinator can log or count it.
        """
        if (
            snapshot is None
            or not snapshot.exists
            or snapshot.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, None)
        ):
            # Unknown is *not* "no demand" and must never become a written
            # value (design doc 6.1 / 11).
            zone.feedback_quality = FEEDBACK_UNAVAILABLE
            zone.hvac_action = None
            zone.hvac_mode = None
            return SyncOutcome(
                kind=SYNC_UNCERTAIN,
                zone_id=zone.zone_id,
                value=None,
                reason_codes=(REASON_ENTITY_UNAVAILABLE,),
            )

        zone.hvac_mode = snapshot.state
        zone.hvac_action = (
            HVAC_ACTION_OFF if snapshot.state == HVAC_MODE_OFF else snapshot.hvac_action
        )
        zone.feedback_quality = (
            FEEDBACK_UNCERTAIN
            if zone.hvac_action in (None, STATE_UNKNOWN, STATE_UNAVAILABLE)
            else FEEDBACK_VALID
        )
        zone.current_temperature = snapshot.current_temperature

        value = snapshot.temperature
        if value is None:
            # The device publishes no setpoint (the Rinnai boiler reports
            # ``temperature: null`` for unrelated reasons). Nothing to compare.
            return SyncOutcome(
                kind=SYNC_UNCHANGED,
                zone_id=zone.zone_id,
                value=None,
            )

        previous = zone.actual_setpoint

        # Command ownership and the physical reading are separate. Even a
        # superseded echo changes what the thermostat is actually set to.
        zone.actual_setpoint = value
        command = zone.pending_command or zone.last_command
        trial = zone.trial_command
        observed = snapshot.last_updated or now
        grace = timedelta(seconds=self.echo_grace)
        matches_trial = (
            trial is not None
            and trial.zone_id == zone.zone_id
            and trial.entity_id == snapshot.entity_id == zone.entity_id
            and trial.issued_at <= observed <= min(now, trial.expires_at + grace)
            and trial.matches(value)
        )
        if matches_trial:
            # Consume the original write once, even if a newer write owns
            # last_command or the user has already ended the session.
            zone.trial_command = None
            if user_setpoint and command is not None and command.request_id == trial.request_id:
                zone.last_command = None
        if (
            command is not None
            and not command.confirmed
            and not user_setpoint
            and command.entity_id == snapshot.entity_id == zone.entity_id
            and command.zone_id == zone.zone_id
            and command.matches(value)
        ):
            reported = snapshot.last_updated
            if reported is None or not command.issued_at < reported <= now:
                # A synthetic confirmation time cannot identify a second frame.
                command.automatic_source = None
                reported = now
            superseded = (
                zone.last_external_change is not None
                and zone.last_external_change > command.issued_at
            )
            grace_end = command.expires_at + grace
            if superseded and reported <= grace_end:
                zone.pending_command = None
                command.confirmed = True
                return SyncOutcome(
                    kind=SYNC_UNCHANGED,
                    zone_id=zone.zone_id,
                    value=value,
                    reason_codes=(REASON_LATE_ECHO,),
                )
            # Only a failed call or the exact outstanding companion trial
            # gets a grace period. A late trial may restore, never escalate.
            on_time = zone.pending_command is command and reported <= command.expires_at
            recoverable = command.failed or (
                matches_trial and trial.request_id == command.request_id
            )
            if not superseded and (on_time or (recoverable and reported <= grace_end)):
                return self._accept_echo(zone, command, value, reported)

        # The old trial can update the physical reading only. It owns neither
        # the user's current target nor a pending restore or corrective write.
        if matches_trial and not user_setpoint:
            return SyncOutcome(SYNC_ECHO, zone.zone_id, value, (REASON_LATE_ECHO,))

        if (
            not user_setpoint
            and command is not None
            and self._is_panel_writeback(zone, command, snapshot, previous, now)
        ):
            # The first frame was optimistic. Keep the real reading separate
            # from the plan without confirming an unachieved temperature.
            command.panel_target = value
            zone.last_confirmed_write = None
            return SyncOutcome(SYNC_ECHO, zone.zone_id, value, (REASON_PANEL_WRITEBACK,))

        # KNX can publish its first target long after the entity appears. Treat
        # it like a target available at setup, unless we have a change to resolve.
        if previous is None:
            manual = zone.manual_override
            if manual and manual.is_active(now):
                previous = manual.value
            elif not user_setpoint and command is None and trial is None:
                return SyncOutcome(kind=SYNC_UNCHANGED, zone_id=zone.zone_id, value=value)

        if (
            previous is not None
            and abs(previous - value) <= self._tolerance(zone)
            and not (matches_trial and user_setpoint)
        ):
            return SyncOutcome(kind=SYNC_UNCHANGED, zone_id=zone.zone_id, value=value)

        # --- Genuine external change --------------------------------------
        # Nothing we issued explains this value, so a human moved it: on a KNX
        # panel or in Home Assistant. It becomes a manual override that
        # automatic arbitration must not touch until its policy expires.
        zone.pending_command = None
        if command:
            command.automatic_source = None
            command.panel_target = None
        self.arbiter.note_external_change(
            zone,
            value,
            now,
            policy=zone.manual_override.policy if zone.manual_override else OVERRIDE_NEXT_SCHEDULE,
            source_entity=zone.entity_id,
        )
        return SyncOutcome(kind=SYNC_EXTERNAL, zone_id=zone.zone_id, value=value)

    @staticmethod
    def _is_panel_writeback(
        zone: ZoneState,
        command: PendingCommand,
        snapshot: ClimateSnapshot,
        previous: float | None,
        now: datetime,
    ) -> bool:
        """Recognise one whole-degree retransmission after our exact echo."""
        echo = zone.last_confirmed_write
        observed = snapshot.last_updated
        if not command.automatic_source or echo is None or observed is None:
            return False
        if not command.issued_at < echo.at < observed <= now:
            return False
        return (
            observed - command.issued_at <= PANEL_WRITEBACK_WINDOW
            and command.confirmed
            and not command.failed
            and command.panel_target is None
            and command.zone_id == zone.zone_id
            and command.entity_id == snapshot.entity_id == zone.entity_id
            and zone.mode == ZONE_MODE_AUTO
            and zone.manual_override is None
            and zone.hvac_mode == HVAC_MODE_HEAT
            and zone.target_step == 0.5
            and (zone.last_external_change is None or zone.last_external_change < command.issued_at)
            and echo.request_id == command.request_id
            and echo.target == previous == command.target
            and snapshot.temperature == command.target - 0.5
        )

    @staticmethod
    def panel_writeback_applies(zone: ZoneState, decision: SetpointDecision) -> bool:
        """Release the hold as soon as either the plan or the device changes."""
        command = zone.last_command
        if command is None or command.panel_target is None:
            return False
        if (
            command.automatic_source == decision.source
            and command.target == decision.effective
            and command.panel_target == zone.actual_setpoint
            and command.entity_id == zone.entity_id
            and zone.mode == ZONE_MODE_AUTO
            and (zone.last_external_change is None or zone.last_external_change < command.issued_at)
        ):
            return True
        command.panel_target = None
        return False

    def _accept_echo(
        self,
        zone: ZoneState,
        command: PendingCommand,
        value: float,
        now: datetime,
    ) -> SyncOutcome:
        """Record that a readback confirmed a command we issued."""
        command.confirmed = True
        if zone.pending_command is command:
            zone.pending_command = None
        zone.actual_setpoint = value
        zone.last_confirmed_write = ConfirmedWrite(
            target=value,
            at=now,
            request_id=command.request_id,
            confirmed=True,
        )
        self._failures.pop(zone.zone_id, None)
        self._next_retry.pop(zone.zone_id, None)
        return SyncOutcome(kind=SYNC_ECHO, zone_id=zone.zone_id, value=value)

    # ------------------------------------------------------------------
    # Writes to the device
    # ------------------------------------------------------------------
    def plan_write(
        self,
        zone: ZoneState,
        decision: SetpointDecision,
        now: datetime,
        *,
        enabled: bool,
    ) -> WriteDecision:
        """Decide whether ``decision.effective`` must be sent to ``zone``.

        ``enabled`` is False when the system is observing, paused, or still in
        its startup grace period - the plan then reports why nothing is written.
        """
        target = decision.effective

        if REASON_PANEL_WRITEBACK in decision.reason_codes:
            return WriteDecision(zone.zone_id, zone.entity_id, target, False, decision.reason_codes)

        if not enabled or zone.hvac_mode == HVAC_MODE_OFF:
            return WriteDecision(
                zone_id=zone.zone_id,
                entity_id=zone.entity_id,
                target=target,
                should_write=False,
                reason_codes=(*decision.reason_codes, REASON_THROTTLED),
            )

        if zone.feedback_quality in (FEEDBACK_UNAVAILABLE, FEEDBACK_UNCERTAIN):
            return WriteDecision(
                zone_id=zone.zone_id,
                entity_id=zone.entity_id,
                target=target,
                should_write=False,
                reason_codes=(*decision.reason_codes, REASON_ENTITY_UNAVAILABLE),
            )

        # Already there (within the device's own tolerance)?
        actual = zone.actual_setpoint
        if actual is not None and abs(actual - target) <= self._tolerance(zone):
            self._failures.pop(zone.zone_id, None)
            return WriteDecision(
                zone_id=zone.zone_id,
                entity_id=zone.entity_id,
                target=target,
                should_write=False,
                reason_codes=(*decision.reason_codes, REASON_TOLERANCE),
            )

        # A write we already issued is still awaiting confirmation.
        pending = zone.pending_command
        if pending is not None and pending.blocks_new_write(now):
            return WriteDecision(
                zone_id=zone.zone_id,
                entity_id=zone.entity_id,
                target=target,
                should_write=False,
                reason_codes=(*decision.reason_codes, REASON_THROTTLED),
                retry_at=pending.expires_at,
            )

        # Backoff after failures.
        retry_at = self._next_retry.get(zone.zone_id)
        if retry_at is not None and now < retry_at:
            return WriteDecision(
                zone_id=zone.zone_id,
                entity_id=zone.entity_id,
                target=target,
                should_write=False,
                reason_codes=(*decision.reason_codes, REASON_THROTTLED),
                retry_at=retry_at,
            )

        # Minimum interval between writes for this zone.
        if zone.last_write_at is not None:
            elapsed = (now - zone.last_write_at).total_seconds()
            if elapsed < self.min_write_interval:
                blocked_until = zone.last_write_at + timedelta(seconds=self.min_write_interval)
                return WriteDecision(
                    zone_id=zone.zone_id,
                    entity_id=zone.entity_id,
                    target=target,
                    should_write=False,
                    reason_codes=(*decision.reason_codes, REASON_THROTTLED),
                    retry_at=blocked_until,
                )

        return WriteDecision(
            zone_id=zone.zone_id,
            entity_id=zone.entity_id,
            target=target,
            should_write=True,
            reason_codes=decision.reason_codes,
        )

    def note_write_issued(
        self,
        zone: ZoneState,
        plan: WriteDecision,
        now: datetime,
        request_id: str,
        *,
        trial: bool = False,
    ) -> PendingCommand:
        """Reserve one write, retaining trial attribution across later writes."""
        pending = PendingCommand(
            request_id=request_id,
            zone_id=zone.zone_id,
            entity_id=zone.entity_id,
            target=plan.target,
            issued_at=now,
            expires_at=now + timedelta(seconds=self.pending_timeout),
            tolerance=self._tolerance(zone),
        )
        zone.pending_command = pending
        zone.last_command = pending
        if trial:
            zone.trial_command = pending
        zone.last_write_at = now
        zone.effective_setpoint = plan.target
        return pending

    def note_write_failed(self, zone: ZoneState, now: datetime) -> datetime | None:
        """Record a failed write and return when the next attempt may run.

        The command is marked failed rather than dropped: it stops blocking a
        new command, but its echo is still recognisable as ours. Returns
        ``None`` when the retry budget is exhausted; the zone then waits for a
        genuine readback instead of hammering an unreachable device
        (design doc 4.4.5).
        """
        pending = zone.pending_command
        if pending is not None:
            pending.failed = True

        attempts = self._failures.get(zone.zone_id, 0) + 1
        self._failures[zone.zone_id] = attempts
        if attempts > self.retry_max:
            # Budget exhausted: keep the failed command in last_command so its
            # echo is still recognised, but stop scheduling retries.
            zone.pending_command = None
            return None
        delay = self.retry_backoff * attempts
        retry_at = now + timedelta(seconds=delay)
        self._next_retry[zone.zone_id] = retry_at
        zone.pending_command = None
        return retry_at

    def note_write_succeeded(self, zone: ZoneState) -> None:
        """Clear the failure counter after a service call the bus accepted."""
        self._failures.pop(zone.zone_id, None)
        self._next_retry.pop(zone.zone_id, None)

    # ------------------------------------------------------------------
    # Housekeeping
    # ------------------------------------------------------------------
    def expire_pending(
        self, zones: list[ZoneState], now: datetime, *, mark_stale: bool = True
    ) -> list[str]:
        """Drop pending commands that blew their confirmation window.

        The zone is flagged ``stale`` rather than silently rewritten: a readback
        that never arrived means we do not know the device state.
        """
        stale: list[str] = []
        for zone in zones:
            trial = zone.trial_command
            if trial and now > trial.expires_at + timedelta(seconds=self.echo_grace):
                zone.trial_command = None
            pending = zone.pending_command
            if pending is None:
                continue
            if not pending.is_expired(now):
                continue
            zone.pending_command = None
            if mark_stale and zone.feedback_quality == FEEDBACK_VALID:
                zone.feedback_quality = FEEDBACK_STALE
            stale.append(zone.zone_id)
        return stale

    def restore_commands(
        self, zone: ZoneState, saved: dict, now: datetime, session_id: str | None
    ) -> None:
        """Restore attribution only, never dispatch a stored command again."""

        def recent(key: str) -> PendingCommand | None:
            raw = saved.get(key)
            if not raw or (raw.get("zone_id"), raw.get("entity_id")) != (
                zone.zone_id,
                zone.entity_id,
            ):
                return None
            cmd = PendingCommand.from_dict(raw)
            if cmd.issued_at <= now <= cmd.expires_at + timedelta(seconds=self.echo_grace):
                return cmd
            return None

        latest = recent("last_command")
        trial = recent("trial_command")
        # Earlier 0.8.0 snapshots only stored the most recent write.
        if "trial_command" not in saved and latest and latest.request_id == session_id:
            trial = latest
        manual = zone.manual_override
        if (
            trial
            and not trial.confirmed
            and (
                trial.request_id == session_id or (manual and manual.created_at >= trial.issued_at)
            )
        ):
            zone.trial_command = trial
            zone.last_write_at = trial.issued_at
        # A restore and a trial may both still be in flight at takeover. Give
        # each its own expiry, even if the companion session has already ended.
        if latest and (zone.trial_command or (manual and manual.created_at >= latest.issued_at)):
            zone.last_write_at = latest.issued_at
            if not latest.confirmed:
                zone.last_command = latest

    def mark_unavailable(self, zone: ZoneState) -> None:
        """Freeze a zone whose entity vanished."""
        zone.feedback_quality = FEEDBACK_UNAVAILABLE
        zone.pending_command = None

    def failure_count(self, zone_id: str) -> int:
        return self._failures.get(zone_id, 0)

    def snapshot(self) -> dict[str, object]:
        return {
            "failures": dict(self._failures),
            "next_retry": {k: v.isoformat() for k, v in self._next_retry.items()},
        }

    def restore(self, data: dict[str, object] | None) -> None:
        if not data:
            return
        failures = data.get("failures") or {}
        self._failures = {str(k): int(v) for k, v in failures.items()}
        next_retry = data.get("next_retry") or {}
        self._next_retry = {str(k): datetime.fromisoformat(str(v)) for k, v in next_retry.items()}

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _tolerance(self, zone: ZoneState) -> float:
        return zone.tolerance or self.default_tolerance
