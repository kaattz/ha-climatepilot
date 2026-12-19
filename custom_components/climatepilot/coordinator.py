"""Runtime coordination for ClimatePilot.

``ClimatePilotCoordinator`` is the only place that performs I/O. It wires the
pure engines (arbiter, zone coordinator, weather compensator, heat-source state
machine, burner diagnostics) to Home Assistant's state machine and services,
and it owns what the platform entities read.

Everything the engines decide is derived from the design document
``Heating Coordinator 技术设计方案 V1.0``:

* one effective setpoint per zone, manual overrides always win;
* the heat source is only started/stopped when its semantics were verified;
* a stale outdoor reading keeps the last confirmed safe supply temperature;
* unknown/unavailable states are never interpreted as "no demand".
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STOP, RESTART_EXIT_CODE
from homeassistant.core import CALLBACK_TYPE, CoreState, Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .advisor_runtime import AdvisorRuntime
from .aux_load import AuxLoadController, AuxLoadState
from .climate_adapter import ClimateAdapter, ClimateSnapshot, knx_temperature_entity
from .comfort_diagnostics import ComfortAnalyser, ComfortVerdict
from .companion_runtime import CompanionRuntime
from .const import (
    ADVICE_LOWER_SUPPLY,
    CIRCUIT_HEATING,
    COMFORT_OVERHEATING,
    COMFORT_UNDERHEATING,
    CONF_AUX_LOAD,
    CONF_BOILER_ENTITY,
    CONF_BURNER_CIRCUIT,
    CONF_BURNER_STATE_ENTITY,
    CONF_CONDENSING_RETURN_C,
    CONF_CONTROL_MODE,
    CONF_DEGREE_DAY_BASE_C,
    CONF_DELTA_T_HEALTHY_MAX,
    CONF_DELTA_T_HEALTHY_MIN,
    CONF_DELTA_T_WINDOW_SECONDS,
    CONF_GAS_METER_ENTITY,
    CONF_HEAT_SOURCE,
    CONF_HEATING_REMINDER_WEATHER_ENTITY,
    CONF_OUTDOOR_STALE_MINUTES,
    CONF_OUTDOOR_TEMP_ENTITY,
    CONF_PROBE_FROZEN_SECONDS,
    CONF_PROBE_MAX_DIVERGENCE,
    CONF_PROBE_STALE_SECONDS,
    CONF_RETURN_TEMP_ENTITY,
    CONF_SHORT_CYCLE_SECONDS,
    CONF_SUPPLY_PROBE_ENTITY,
    CONF_SYSTEM_NAME,
    CONF_VERIFY_HEATING_ONLY,
    CONF_VERIFY_MIN_FLOW,
    CONF_VERIFY_SUPPLY_TEMP,
    CONF_WEATHER_CURVE,
    CONF_WEATHER_FEEDBACK_ENABLED,
    CONF_WEATHER_FEEDBACK_MAX_TRIM,
    CONF_WEATHER_MODE,
    CONF_ZONE_OVERRIDE_MINUTES,
    CONF_ZONE_OVERRIDE_POLICY,
    CONF_ZONES,
    CONTROL_MODE_COORDINATE,
    CONTROL_MODE_OBSERVE,
    CONTROL_MODE_PAUSED,
    DECISION_DEGRADED,
    DECISION_NONE,
    DECISION_REQUEST_HEAT,
    DECISION_REVOKE_HEAT,
    DEFAULT_COMBINATION_WINDOW,
    DEFAULT_COMFORT_WINDOW,
    DEFAULT_CONDENSING_RETURN_C,
    DEFAULT_DEGREE_DAY_BASE_C,
    DEFAULT_DELTA_T_HEALTHY_MAX,
    DEFAULT_DELTA_T_HEALTHY_MIN,
    DEFAULT_DELTA_T_WINDOW,
    DEFAULT_NAME,
    DEFAULT_PERIODIC_AUDIT,
    DEFAULT_PROBE_FROZEN_AFTER,
    DEFAULT_PROBE_MAX_DIVERGENCE,
    DEFAULT_PROBE_STALE_AFTER,
    DEFAULT_SHORT_CYCLE_SECONDS,
    DEFAULT_STARTUP_GRACE,
    DEFAULT_TARGET_STEP,
    DEFAULT_WEATHER_FEEDBACK_MAX_TRIM,
    DEFAULT_WEATHER_STALE_AFTER,
    DOMAIN,
    FEEDBACK_UNAVAILABLE,
    FEEDBACK_UNCERTAIN,
    FEEDBACK_VALID,
    FSM_DEGRADED,
    FSM_HEATING,
    FSM_PREPARE,
    FSM_STATES,
    HVAC_ACTION_HEATING,
    HVAC_MODE_HEAT,
    HVAC_MODE_OFF,
    LEGACY_WEATHER_FEEDBACK_ENABLED,
    OVERRIDE_NEXT_SCHEDULE,
    QUALITY_UNKNOWN,
    REASON_CONTROL_PAUSED,
    REASON_DEGRADED,
    REASON_ENTITY_UNAVAILABLE,
    REASON_OBSERVE_MODE,
    REASON_PANEL_WRITEBACK,
    REASON_RECOVERY_GRACE,
    SOURCE_DAYTIME,
    SOURCE_SCHEDULE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    WEATHER_MODE_APPLY,
    WEATHER_MODE_SUGGEST,
    ZONE_MODE_AUTO,
)
from .daytime_heating import DaytimeHeating
from .delta_t_diagnostics import DeltaTDiagnostics, DeltaTReport
from .diagnostics_engine import KIND_HEATING, BurnerStats
from .energy_monitor import EnergyMonitor
from .explain import explain_heat_source, explain_supply, explain_zone
from .gas_meter import cumulative_source, daily_value
from .heat_source import (
    BoilerCapabilities,
    HeatSourceConfig,
    HeatSourceDecision,
    HeatSourceInput,
    HeatSourceStateMachine,
)
from .heating_reminder import HeatingReminder, _celsius
from .heating_switches import ECHO_TIMEOUT, HeatingSwitches
from .knx_startup import async_read_missing_targets, knx_target_binding
from .models import (
    AuxLoadConfig,
    Schedule,
    SetpointDecision,
    WeatherCurve,
    ZoneState,
)
from .probe_monitor import (
    ProbeMonitor,
    ProbePairAssessment,
    ProbeReading,
)
from .store import ClimatePilotStore
from .temperature_arbiter import TemperatureArbiter, active_slot_key
from .weather_compensator import CompensationResult, WeatherCompensator, WeatherReading, snap_supply
from .zone_combinations import CombinationReport, ZoneCombinationTracker
from .zone_coordinator import ZoneCoordinator, zone_request

_LOGGER = logging.getLogger(__name__)
RESTART_WINDOW = 120  # seconds, independent of a longer configured startup grace
_WAITING_KNX_TARGET = "等待温控器首次设定回读"

#: Debounce for the event-driven path (design doc 2: 15-minute polling replaced
#: by events plus a period consistency check).
REFRESH_DEBOUNCE = 2.0

#: Bounded retry policy when revoking our own heat request fails to reach the
#: boiler (e.g. a transient bus error). We retry a few times rather than either
#: giving up silently or hammering an unreachable device forever.
REVOKE_RETRY_MAX = 3
REVOKE_RETRY_INTERVAL = 30.0

#: Safety floor and margin for scheduled wakeups so an event-loop timer never
#: tight-loops or fires milliseconds before a state-machine deadline expires.
WAKEUP_MIN_DELAY = 1.0
WAKEUP_MARGIN = 0.5


@dataclass(slots=True)
class _RinnaiStart:
    """One accepted heat request, not yet confirmed by the climate entity."""

    previous_supply: float
    deadline: datetime


class ClimatePilotCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinate every zone and the heat source of one heating system."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.system_id = entry.entry_id
        self.adapter = ClimateAdapter(hass)

        options: dict[str, Any] = {**entry.data, **entry.options}
        self.system_name: str = options.get(CONF_SYSTEM_NAME) or DEFAULT_NAME
        self.boiler_entity: str | None = options.get(CONF_BOILER_ENTITY)
        self.outdoor_entity: str | None = options.get(CONF_OUTDOOR_TEMP_ENTITY)
        self.burner_entity: str | None = options.get(CONF_BURNER_STATE_ENTITY)

        self.control_mode: str = options.get(CONF_CONTROL_MODE, CONTROL_MODE_OBSERVE)

        # --- engines -----------------------------------------------------
        self.arbiter = TemperatureArbiter()
        self.zone_coordinator = ZoneCoordinator(self.arbiter)
        self.weather = self._build_weather(options)
        self.burner_circuit = options.get(CONF_BURNER_CIRCUIT, CIRCUIT_HEATING)
        self.burner = self._build_burner(options)

        capabilities = self._build_capabilities(options)
        self.state_machine = HeatSourceStateMachine(
            HeatSourceConfig.from_dict(options.get(CONF_HEAT_SOURCE)),
            capabilities=capabilities,
        )
        self.aux_controller = AuxLoadController(AuxLoadConfig.from_dict(options.get(CONF_AUX_LOAD)))

        # --- V0.2 diagnostics engines ------------------------------------
        self.combinations_tracker = ZoneCombinationTracker()
        self.comfort_analyser = ComfortAnalyser()

        # --- V0.3 external pipe probes ------------------------------------
        # These are monitoring/optimisation inputs only. They never gate a
        # write: a failed probe degrades the diagnostics, never the heating
        # (design doc 8, V0.3 delivery standard).
        self.probe_monitor = ProbeMonitor(
            stale_after=float(options.get(CONF_PROBE_STALE_SECONDS, DEFAULT_PROBE_STALE_AFTER)),
            frozen_after=float(options.get(CONF_PROBE_FROZEN_SECONDS, DEFAULT_PROBE_FROZEN_AFTER)),
            max_divergence=float(
                options.get(CONF_PROBE_MAX_DIVERGENCE, DEFAULT_PROBE_MAX_DIVERGENCE)
            ),
        )
        self.delta_t_engine = DeltaTDiagnostics(
            window=float(options.get(CONF_DELTA_T_WINDOW_SECONDS, DEFAULT_DELTA_T_WINDOW)),
            healthy_min=float(options.get(CONF_DELTA_T_HEALTHY_MIN, DEFAULT_DELTA_T_HEALTHY_MIN)),
            healthy_max=float(options.get(CONF_DELTA_T_HEALTHY_MAX, DEFAULT_DELTA_T_HEALTHY_MAX)),
            condensing_return_c=float(
                options.get(CONF_CONDENSING_RETURN_C, DEFAULT_CONDENSING_RETURN_C)
            ),
        )
        self.return_probe_entity: str | None = options.get(CONF_RETURN_TEMP_ENTITY)
        self.supply_probe_entity: str | None = options.get(CONF_SUPPLY_PROBE_ENTITY)

        self._startup_grace = float(options.get("startup_grace", DEFAULT_STARTUP_GRACE))
        self._audit_interval = float(options.get("periodic_audit", DEFAULT_PERIODIC_AUDIT))
        outdoor_stale_seconds = (
            float(options.get(CONF_OUTDOOR_STALE_MINUTES, DEFAULT_WEATHER_STALE_AFTER)) * 60.0
        )

        # --- V0.5 gas / degree-day metering ------------------------------
        #
        # Strictly a read-only instrument. It observes the gas meter and the
        # outdoor temperature and never feeds back into arbitration, the state
        # machine, or any write - so nothing here can influence the boiler.
        #
        # ``gas_meter_entity`` is stored as given even when the entity does not
        # exist, and :attr:`energy_enabled` depends only on configuration.
        # Keeping the raw value means a temporarily missing sensor does not erase
        # the user's configuration.
        self.gas_meter_entity: str | None = options.get(CONF_GAS_METER_ENTITY) or None
        self._gas_total_entity = cumulative_source(hass, self.gas_meter_entity)
        self.energy_monitor = EnergyMonitor(
            base_c=float(options.get(CONF_DEGREE_DAY_BASE_C, DEFAULT_DEGREE_DAY_BASE_C)),
            meter_entity=self._gas_total_entity,
            outdoor_entity=self.outdoor_entity,
            max_gap_seconds=max(self._audit_interval * 2.0, outdoor_stale_seconds),
        )

        self.store = ClimatePilotStore(hass, self.system_id)

        # --- runtime state ----------------------------------------------
        self.zones: dict[str, ZoneState] = {}
        self.zone_schedules: dict[str, Schedule] = {}
        self.zone_decisions: dict[str, SetpointDecision] = {}
        self.zone_modes_fixed: dict[str, dict[str, float]] = {}
        self.heat_decision: HeatSourceDecision | None = None
        self.compensation: CompensationResult | None = None
        self.weather_night = False
        self.aux_state = AuxLoadState()
        self.diagnostics_snapshot: dict[str, Any] = {}
        self.timeline: deque[dict[str, Any]] = deque(maxlen=30)
        self._previous_control_mode = self.control_mode
        self._previous_burning: bool | None = None
        self._supply_status: str | None = None
        self._start_failure: str | None = None
        self._rinnai_start: _RinnaiStart | None = None
        self._startup_supply_hold: str | None = None
        self.last_commanded_supply: float | None = None
        self.last_commanded_supply_at: datetime | None = None
        self.supply_readback_mismatch = False
        self.feedback_blocked_reason: str | None = None
        self._previous_overrides: dict[str, float] = {}

        #: V0.2 diagnostics, refreshed every evaluation cycle.
        self.combinations: CombinationReport = self.combinations_tracker.report(dt_util.now())
        self.comfort: dict[str, ComfortVerdict] = {}

        #: V0.3 probe diagnostics. A ``None`` value is meaningful: it says "no
        #: usable probe", which is different from "the pipe is cold". Seeded
        #: with empty readings so the properties are never ``None`` before the
        #: first cycle.
        self.probes: ProbePairAssessment = self.probe_monitor.assess_pair(
            ProbeReading(entity_id="", value=None, updated_at=None),
            ProbeReading(entity_id="", value=None, updated_at=None),
            dt_util.now(),
        )
        self.delta_t: DeltaTReport = self.delta_t_engine.report(dt_util.now())

        self._zone_slot_keys: dict[str, tuple[Any, ...] | None] = {}
        self._started_at: datetime = dt_util.now()
        self._ha_startup = hass.state in (CoreState.not_running, CoreState.starting)
        self._knx_read_task: asyncio.Task[None] | None = None
        self._stop_intent: tuple[datetime, bool] | None = None
        self._restart_shutdown_at: datetime | None = None
        self._restart_cancelled = False
        self._pending_room_loss = False
        # Rooms awaiting their first action, with the latest mode seen in this boot.
        self._restart_waiting: dict[str, str | None] = {}
        self._unsubscribers: list[CALLBACK_TYPE] = []
        self.cycle_lock = asyncio.Lock()
        self._heating = HeatingSwitches(self)
        self.advisor: AdvisorRuntime | None = None
        self.advisor_revision = uuid.uuid4().hex
        self._comfort_since: dict[str, float] = {}
        self._combinations_since = 0.0
        self._stats_at: datetime | None = None
        self.reminder: HeatingReminder | None = None
        self.heating_reminder: dict[str, Any] | None = None
        self.daytime: DaytimeHeating | None = None
        self.daytime_status: dict[str, Any] = {}
        self._sun_exposed: set[str] = set()
        self._daytime_hold: set[str] = set()
        self._daytime_unsub: CALLBACK_TYPE | None = None
        self._unloaded = False
        self._listeners_active = False
        self._next_wakeup_unsub: CALLBACK_TYPE | None = None
        self._zone_retry_deadlines: list[datetime] = []
        # Heating switches can resync rooms after an immediate mode echo.
        # Writes must use the same read that fed arbitration, including that resync.
        self._room_reads: dict[str, ClimateSnapshot] = {}
        self._setpoint_events: dict[str, list[State]] = {}
        self._loaded = False
        self._supply_dirty = False
        self._revoke_failures = 0
        self._revoke_retry_at: datetime | None = None
        self._save_debouncer: Debouncer | None = None

        super().__init__(
            hass,
            _LOGGER,
            # Passed explicitly rather than relying on the ContextVar: Home
            # Assistant reports that pattern and breaks it in 2026.8.
            config_entry=entry,
            name=f"{DOMAIN}:{self.system_name}",
            update_interval=timedelta(seconds=self._audit_interval),
            request_refresh_debouncer=Debouncer(
                hass,
                _LOGGER,
                cooldown=REFRESH_DEBOUNCE,
                immediate=True,
            ),
        )
        # ``name`` belongs to DataUpdateCoordinator (it is the logger label), so
        # the human-facing system name is kept separately rather than shadowing
        # it - otherwise the device would be called "climatepilot:<name>".
        self.name = self.system_name

        self._build_zones(options)
        self.companion = CompanionRuntime(self, options)

    # ------------------------------------------------------------------
    # Configuration helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _semantics_verified(options: dict[str, Any]) -> bool:
        """All three device-semantics attestations must be true (6.3, 14)."""
        return all(
            bool(options.get(key))
            for key in (
                CONF_VERIFY_HEATING_ONLY,
                CONF_VERIFY_SUPPLY_TEMP,
                CONF_VERIFY_MIN_FLOW,
            )
        )

    @staticmethod
    def _build_burner(options: dict[str, Any]) -> BurnerStats:
        return BurnerStats(
            short_cycle_seconds=float(
                options.get(CONF_SHORT_CYCLE_SECONDS, DEFAULT_SHORT_CYCLE_SECONDS)
            ),
            # Which circuit the burner sensor watches. The Rinnai integration
            # exposes one sensor per circuit using the *same* value vocabulary,
            # so "Heating Water" on the space-heating sensor means the heating
            # circuit is firing - a fact the raw string cannot convey.
            circuit=options.get(CONF_BURNER_CIRCUIT, CIRCUIT_HEATING),
        )

    def _sources(self) -> dict[str, str | None]:
        """Track which observations can be reused after changing an entity."""
        return {
            "boiler": self.boiler_entity,
            "outdoor": self.outdoor_entity,
            "burner": self.burner_entity,
            "circuit": self.burner_circuit,
            "supply": self.supply_probe_entity,
            "return": self.return_probe_entity,
        }

    def _changed_sources(self, saved: Any) -> set[str]:
        if not isinstance(saved, dict):
            return set()
        return {k for k, v in self._sources().items() if saved.get(k, v) != v}

    def _build_weather(self, options: dict[str, Any]) -> WeatherCompensator:
        apply = self._semantics_verified(options) and options.get(CONF_WEATHER_MODE) in (
            None,
            WEATHER_MODE_APPLY,
        )
        return WeatherCompensator(
            WeatherCurve.from_dict(options.get(CONF_WEATHER_CURVE)),
            stale_after=float(options.get(CONF_OUTDOOR_STALE_MINUTES, DEFAULT_WEATHER_STALE_AFTER)),
            mode=WEATHER_MODE_APPLY if apply else WEATHER_MODE_SUGGEST,
            feedback_enabled=bool(
                options.get(CONF_WEATHER_FEEDBACK_ENABLED, LEGACY_WEATHER_FEEDBACK_ENABLED)
            ),
            feedback_max_trim=float(
                options.get(CONF_WEATHER_FEEDBACK_MAX_TRIM, DEFAULT_WEATHER_FEEDBACK_MAX_TRIM)
            ),
        )

    def _build_capabilities(self, options: dict[str, Any]) -> BoilerCapabilities | None:
        if not self.boiler_entity:
            return None
        snapshot = self.adapter.snapshot(self.boiler_entity)
        return BoilerCapabilities(
            entity_id=self.boiler_entity,
            min_temp=snapshot.min_temp,
            max_temp=snapshot.max_temp,
            target_step=snapshot.target_step or 0.0,
            hvac_modes=snapshot.hvac_modes,
            semantics_verified=self._semantics_verified(options),
            min_flow_verified=bool(options.get(CONF_VERIFY_MIN_FLOW)),
        )

    def _build_zones(self, options: dict[str, Any]) -> None:
        self.zones.clear()
        self.zone_schedules.clear()
        self.zone_modes_fixed.clear()
        self._sun_exposed.clear()
        self._daytime_hold.clear()
        for raw in options.get(CONF_ZONES) or []:
            if not isinstance(raw, dict) or not raw.get("entity_id"):
                continue
            zone_id = str(raw.get("zone_id") or raw["entity_id"].split(".", 1)[-1])
            snapshot = self.adapter.snapshot(str(raw["entity_id"]))
            zone = self.adapter.to_zone_state({**raw, "zone_id": zone_id}, snapshot)
            zone.override_policy = raw.get(CONF_ZONE_OVERRIDE_POLICY) or OVERRIDE_NEXT_SCHEDULE
            zone.override_minutes = raw.get(CONF_ZONE_OVERRIDE_MINUTES)
            self.zones[zone_id] = zone
            self.zone_schedules[zone_id] = Schedule.from_dict(raw.get("schedule"))
            if raw.get("sun_exposed") is True:
                self._sun_exposed.add(zone_id)
            self.zone_modes_fixed[zone_id] = {
                str(k): float(v) for k, v in (raw.get("modes") or {}).items()
            }
            self._zone_slot_keys[zone_id] = None

        config = options.get("daytime") or {}
        self.daytime = (
            DaytimeHeating(self, config) if config.get("mode") in ("preview", "auto") else None
        )
        self.daytime_status = {"mode": config.get("mode", "off"), "zones": {}}

    @property
    def zone_ids(self) -> list[str]:
        return list(self.zones)

    def zone_schedule(self, zone_id: str) -> Schedule:
        return self.zone_schedules.get(zone_id) or Schedule()

    @property
    def writes_enabled(self) -> bool:
        """Zone writes are allowed only in coordinate mode and past the grace."""
        return self.control_mode == CONTROL_MODE_COORDINATE and self._grace_elapsed

    @property
    def heat_source_enabled(self) -> bool:
        """Heat-source writes additionally require verified semantics."""
        if not self.writes_enabled:
            return False
        caps = self.state_machine.capabilities
        return bool(caps and caps.semantics_verified)

    def _now(self) -> datetime:
        """The single clock this coordinator reads.

        Every time-dependent decision goes through here so the recovery grace
        period, the override deadlines and the evaluation cycle can never
        disagree about what time it is - and so the whole control loop can be
        driven deterministically in tests.
        """
        return dt_util.now()

    @property
    def _grace_elapsed(self) -> bool:
        return (self._now() - self._started_at).total_seconds() >= self._startup_grace

    @property
    def heat_state(self) -> str:
        if self._rinnai_start and self.state_machine.state == FSM_HEATING:
            return FSM_DEGRADED if self._start_failure else FSM_PREPARE
        return self.state_machine.state if self.state_machine else FSM_DEGRADED

    @property
    def active_zone_count(self) -> int:
        return sum(1 for z in self.zones.values() if self._zone_demands_heat(z))

    @property
    def unknown_zone_count(self) -> int:
        return sum(zone_request(z) is None for z in self.zones.values())

    @property
    def heat_summary(self) -> str:
        return self._heat_summary_at(self._now())

    @property
    def public_heat_summary(self) -> str:
        """Shared states may expose aggregate counts, never private names."""
        return self._heat_summary_at(self._now(), public=True)

    def room_bindings(self) -> dict[str, list[str | None]]:
        """Identify both inputs that establish each room's observed demand."""
        return {k: [z.entity_id, z.hvac_action_entity] for k, z in self.zones.items()}

    def _stat_sources(self) -> dict[str, Any]:
        """Persist provenance with the observations it protects, independent of the advisor."""
        return {
            "bindings": self.room_bindings(),
            "comfort": {k: self._comfort_since.get(k, 0.0) for k in self.zones},
            "combinations": self._combinations_since,
        }

    def _restore_stat_sources(self, saved: Any) -> None:
        now = self._now().timestamp()
        current = self.room_bindings()
        previous = saved if isinstance(saved, dict) else {}
        bindings = previous.get("bindings")
        rooms = previous.get("comfort")

        def since(same: bool, value: Any) -> float:
            # Zero means a clean start. Ambiguous legacy samples age out in one window.
            return value if same and type(value) in (float, int) and 0 <= value <= now else now

        self._comfort_since = {
            key: since(
                isinstance(bindings, dict) and bindings.get(key) == binding,
                rooms.get(key) if isinstance(rooms, dict) else None,
            )
            for key, binding in current.items()
        }
        self._combinations_since = since(bindings == current, previous.get("combinations"))

    def _window_trusted(self, since: float, window: float) -> bool:
        # Match the local-time cutoff of the cached report, including DST transitions.
        return not since or (
            self._stats_at is not None
            and (self._stats_at - timedelta(seconds=window)).timestamp() >= since
        )

    def comfort_source_trusted(self, zone_id: str) -> bool:
        return self._window_trusted(self._comfort_since.get(zone_id, 0.0), DEFAULT_COMFORT_WINDOW)

    @property
    def named_combinations_trusted(self) -> bool:
        """The legacy report only retains zone IDs, not historical source permissions."""
        if any(not self.zones.keys() >= set(stat.zone_ids) for stat in self.combinations.stats):
            return False
        return self._window_trusted(self._combinations_since, DEFAULT_COMBINATION_WINDOW)

    def named_combinations(self) -> dict[str, Any] | None:
        if self.combinations is None or not self.named_combinations_trusted:
            return None
        result = self.combinations.as_dict()
        # Unlike the window totals the active run can predate the current binding.
        if self._combinations_since and self._stats_at:
            age = self._stats_at.timestamp() - self._combinations_since
            result["current_seconds"] = min(result["current_seconds"], round(age, 1))
        return result

    @property
    def combination_coverage_complete(self) -> bool:
        if not self.advisor or self.advisor.error:
            return False
        since = self.advisor.summary.coverage_since
        return since is not None and self._now().timestamp() - since >= DEFAULT_COMBINATION_WINDOW

    def _heat_summary_at(self, now: datetime, *, public: bool = False) -> str:
        if self._start_failure:
            return self._start_failure
        if self._revoke_failures and self.state_machine.heat_requested:
            return "撤销采暖请求失败 · 尚未确认停止"
        if self._rinnai_start and self.heat_state == FSM_PREPARE:
            return "已请求采暖 · 等待锅炉确认开启"
        if self._startup_supply_hold and self.heat_state == FSM_HEATING:
            return self._startup_supply_hold
        active = [z.name or z.zone_id for z in self.zones.values() if self._zone_demands_heat(z)]
        unknown = [z.name or z.zone_id for z in self.zones.values() if zone_request(z) is None]
        if public:
            active = [f"{len(active)} 个房间"] if active else []
            unknown = [f"{len(unknown)} 个房间"] if unknown else []
        remaining = self._startup_grace - (now - self._started_at).total_seconds()
        return explain_heat_source(
            self.heat_decision,
            control_mode=self.control_mode,
            active_zone_names=active,
            unknown_zone_names=unknown,
            grace_remaining=max(0.0, remaining),
        )

    @property
    def supply_summary(self) -> str:
        caps = self.state_machine.capabilities
        status = self._supply_status
        if self.control_mode == CONTROL_MODE_COORDINATE and not status:
            if not self._grace_elapsed:
                status = "启动宽限期未写入"
            elif self.degraded:
                status = "降级运行未写入"
        return explain_supply(
            self.compensation,
            weather_mode=self.weather.mode,
            control_mode=self.control_mode,
            boiler_supply=self.supply_temperature_reading(),
            boiler_min_temp=caps.min_temp if caps else None,
            execution_status=status,
        )

    def zone_summary(self, zone_id: str) -> str:
        zone = self.zones[zone_id]
        if zone_id in self._daytime_hold:
            report = self.daytime_status.get("zones", {}).get(zone_id)
            return report["reason"] if report else _WAITING_KNX_TARGET
        return explain_zone(
            zone, self.zone_decisions.get(zone_id), demanding=self._zone_demands_heat(zone)
        )

    @staticmethod
    def public_event(event: dict[str, Any]) -> dict[str, Any]:
        """Keep shared event text independent of every room and its setpoint."""
        category = event["category"]
        if category in {
            "control_mode",
            "heat_command",
            "heat_start_failed",
            "supply",
            "supply_mismatch",
        }:
            return dict(event)
        summary = {
            "manual_override": "房间手动设置已变化",
            "system_target": "房间目标已更新",
            "heat_state": "采暖运行状态已变化",
            "burner": "燃烧状态已变化",
        }.get(category, "运行状态已更新")
        return {"at": event["at"], "category": category, "summary": summary}

    @property
    def public_timeline(self) -> list[dict[str, Any]]:
        return [self.public_event(event) for event in self.timeline]

    def _record_event(
        self, now: datetime, category: str, summary: str, details: dict[str, Any] | None = None
    ) -> None:
        event = {"at": now.isoformat(), "category": category, "summary": summary, **(details or {})}
        self.timeline.append(event)
        if (bus := getattr(self.hass, "bus", None)) is not None:
            bus.async_fire(f"{DOMAIN}_decision", self.public_event(event))

    def _record_control_mode(self, now: datetime) -> None:
        if self.control_mode != self._previous_control_mode:
            labels = {"coordinate": "协调", "observe": "观察", "paused": "暂停"}
            self._record_event(
                now,
                "control_mode",
                f"切换到{labels.get(self.control_mode, self.control_mode)}模式",
                {"old_mode": self._previous_control_mode, "new_mode": self.control_mode},
            )
            self._previous_control_mode = self.control_mode

    def _record_overrides(self, now: datetime, *, resumed: bool = False) -> None:
        current = {}
        for zid, zone in self.zones.items():
            override = zone.manual_override
            value = override.value if override else None
            if value is not None:
                current[zid] = value
            if value == self._previous_overrides.get(zid):
                continue
            change = (
                f"手动设为 {value:.1f}℃"
                if value is not None
                else ("已恢复自动" if resumed else "手动覆盖到期")
            )
            self._record_event(
                now,
                "manual_override",
                f"{zone.name or zid} · {change}",
                {"zone_id": zid, "target": value},
            )
        self._previous_overrides = current

    def _note_supply_write(self, now: datetime, previous: float | None, target: float) -> None:
        self._startup_supply_hold = None
        self.last_commanded_supply = target
        self.last_commanded_supply_at = now
        self.supply_readback_mismatch = False
        if previous != target:
            old = f"{previous:.1f}℃" if previous is not None else "未知"
            self._record_event(
                now,
                "supply",
                f"下发供水温度 {old} → {target:.1f}℃",
                {"old_supply": previous, "new_supply": target},
            )

    @property
    def supply_readback_pending(self) -> bool:
        return self.last_commanded_supply_at is not None

    def _refresh_boiler(self, now: datetime) -> ClimateSnapshot | None:
        """Observe the current capability set before computing an executable target."""
        caps = self.state_machine.capabilities
        if caps is None:
            return None
        snapshot = self.adapter.snapshot(caps.entity_id)
        caps = replace(
            caps,
            min_temp=snapshot.min_temp,
            max_temp=snapshot.max_temp,
            target_step=snapshot.target_step or 0.0,
            hvac_modes=snapshot.hvac_modes,
        )
        self.state_machine.update_capabilities(caps)
        if self.last_commanded_supply is not None:
            self._check_supply_readback(now, snapshot)
        return snapshot

    def _check_supply_readback(self, now: datetime, snapshot: ClimateSnapshot) -> None:
        target = self.last_commanded_supply
        assert target is not None
        sent = self.last_commanded_supply_at
        current = snapshot.temperature
        if snapshot.state in (STATE_UNKNOWN, STATE_UNAVAILABLE) or not snapshot.exists:
            current = None
        if current is not None and abs(current - target) < (snapshot.target_step or 0.01) / 2:
            if sent is not None or self.supply_readback_mismatch:
                self.weather.note_applied(target, sent or now)
            self.last_commanded_supply_at = None
            self.supply_readback_mismatch = False
            return
        if sent is not None and (now - sent).total_seconds() < 180:
            self._supply_status = f"已下发 {target:g}℃ · 等待回读"
            return
        self.last_commanded_supply_at = None
        reason = "回读不可用" if current is None else "回读与下发不一致"
        self._supply_status = f"锅炉{reason} · 暂停自动调温"
        if not self.supply_readback_mismatch:
            self._record_event(now, "supply_mismatch", self._supply_status)
        self.supply_readback_mismatch = True

    def setpoint_source(self, zone_id: str) -> str | None:
        decision = self.zone_decisions.get(zone_id)
        return decision.source if decision else None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @callback
    def async_setup_listeners(self) -> None:
        """Start watching entities and the periodic audit.

        A plain callback rather than a coroutine: registering listeners is
        synchronous work, and making it ``async`` invited a caller to forget the
        ``await`` - which silently left the integration deaf to every state
        change.

        Listeners are split by responsibility so diagnostic sampling rate can
        never disturb control timing:

        * ``control_watched`` drives full arbitration, zone writes and heat-source
          evaluation (debounced to coalesce KNX telegram bursts).
        * ``diagnostic_watched`` (external pipe probes and dedicated burner-state
          sensors) updates only burner/probe/ΔT diagnostics and never runs
          arbitration, the heat-source FSM, or any device write.
        """
        control_watched: set[str] = {z.entity_id for z in self.zones.values()}
        for zone in self.zones.values():
            if zone.hvac_action_entity:
                control_watched.add(zone.hvac_action_entity)
        if self.boiler_entity:
            control_watched.add(self.boiler_entity)
        if self.outdoor_entity:
            control_watched.add(self.outdoor_entity)

        diagnostic_watched: set[str] = set()
        for diag_entity in (
            self.supply_probe_entity,
            self.return_probe_entity,
            self.burner_entity,
        ):
            if diag_entity:
                diagnostic_watched.add(diag_entity)
        # Avoid double-triggering if a diagnostic entity also lives in the
        # control set (e.g. a shared entity id).
        diagnostic_watched -= control_watched

        self._save_debouncer = Debouncer(
            self.hass,
            _LOGGER,
            cooldown=10,
            immediate=False,
            function=self._async_save_state,
        )
        self._unsubscribers.append(
            self.hass.bus.async_listen(EVENT_CALL_SERVICE, self._handle_stop_intent)
        )
        self._unsubscribers.append(
            self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._async_save_for_restart)
        )

        # Register the independent raw observer before any debounced control callback.
        self._start_advisor()
        self.companion.start()
        if control_watched:
            self._unsubscribers.append(
                async_track_state_change_event(
                    self.hass, sorted(control_watched), self._handle_state_event
                )
            )

        if diagnostic_watched:
            self._unsubscribers.append(
                async_track_state_change_event(
                    self.hass, sorted(diagnostic_watched), self._handle_diagnostic_event
                )
            )

        self._unsubscribers.append(
            async_track_time_interval(
                self.hass, self._handle_audit, timedelta(seconds=self._audit_interval)
            )
        )
        self._unloaded = False
        self._listeners_active = True
        if self._ha_startup:
            self._unsubscribers.append(async_at_started(self.hass, self._start_knx_reads))
        self._watch_daylight()
        self._schedule_next_wakeup(self._now())
        key = CONF_HEATING_REMINDER_WEATHER_ENTITY
        if weather_entity := self.entry.options.get(key, self.entry.data.get(key)):
            try:
                self.reminder = HeatingReminder(self, weather_entity)
                self.reminder.start()
            except Exception:
                _LOGGER.exception("Could not start heating reminder")
                if self.reminder:
                    self.reminder.stop()
                    self.reminder = None
                self.heating_reminder = {"status": "insufficient", "reason": "reminder_unavailable"}

    @callback
    def _start_knx_reads(self, hass: HomeAssistant) -> None:
        if self._listeners_active and not hass.is_stopping:
            self._knx_read_task = hass.async_create_background_task(
                async_read_missing_targets(self.adapter, self.zones),
                f"{DOMAIN} KNX startup reads",
            )

    def _start_advisor(self) -> None:
        try:
            self.advisor = AdvisorRuntime(self)
            self.advisor.start()
        except Exception:
            _LOGGER.exception("Could not start the read-only heating advisor")
            if self.advisor:
                self.advisor.stop()
            self.advisor = None

    @callback
    def async_shutdown_listeners(self) -> asyncio.Future | None:
        """Detach immediately. Only the integration unload joins independent tasks."""
        self._unloaded = True
        self._listeners_active = False
        self.companion.stop()
        self._cancel_next_wakeup()
        while self._unsubscribers:
            self._unsubscribers.pop()()
        self._debounced_refresh.async_cancel()
        if self._save_debouncer is not None:
            self._save_debouncer.async_cancel()
        pending = []
        if self._knx_read_task is not None:
            self._knx_read_task.cancel()
            pending.append(asyncio.gather(self._knx_read_task, return_exceptions=True))
            self._knx_read_task = None
        if self._daytime_unsub:
            self._daytime_unsub()
            self._daytime_unsub = None
        if self.daytime and (fetch := self.daytime.stop()):
            pending.append(asyncio.gather(fetch, return_exceptions=True))
        if self.reminder and (notification := self.reminder.stop()):
            pending.append(notification)
        if self.advisor and (writer := self.advisor.stop()):
            pending.append(writer)
        return asyncio.gather(*pending) if pending else None

    # ------------------------------------------------------------------
    # Event plumbing
    # ------------------------------------------------------------------
    @callback
    def _handle_stop_intent(self, event: Event) -> None:
        """Supervisor can handle restart without setting Core's restart exit code."""
        data = event.data
        if data.get("domain") != "homeassistant" or data.get("service") not in ("restart", "stop"):
            return
        restart = data["service"] == "restart" and not (data.get("service_data") or {}).get(
            "safe_mode"
        )
        self._stop_intent = self._now(), restart
        if not restart and self._restart_shutdown_at is not None and not self._restart_cancelled:
            # The healthy handoff may already be on disk and no refresh may follow.
            self._restart_cancelled = True
            self.hass.async_create_task(self._async_save_shutdown_state())

    def _normal_restart(self) -> bool:
        # HA clears is_stopping before CLOSE. Only this process's confirmed
        # STOP distinguishes the last queued refresh from a cold startup.
        if self._restart_shutdown_at is not None:
            return not self._restart_cancelled and not self.hass.is_running
        # A service call alone may fail configuration validation.
        if not self.hass.is_stopping:
            return False
        if self._stop_intent is not None:
            at, restart = self._stop_intent
            if 0 <= (self._now() - at).total_seconds() <= RESTART_WINDOW:
                return restart
        return self.hass.exit_code == RESTART_EXIT_CODE

    def _can_keep_heat(self) -> bool:
        return (
            self.control_mode == CONTROL_MODE_COORDINATE
            and self.state_machine.heat_requested
            and not self._heating.pending
            and not self._heating.retry_stop
            and not self._revoke_failures
        )

    def _preserve_heat_at_shutdown(self) -> bool:
        return (
            self._normal_restart()
            and self._can_keep_heat()
            and self.heat_state == FSM_HEATING
            and not self._pending_room_loss
            and not self.unknown_zone_count
        )

    async def _async_save_for_restart(self, _event: Event) -> None:
        """Include commands newer than the last debounced save in HA's final write."""
        if self._restart_shutdown_at is not None or not self._normal_restart():
            return
        # Record only the restart before waiting for the lock. Each refresh
        # and save must still check ownership, pending stops and prior loss.
        self._restart_shutdown_at = self._now()
        await self._async_save_shutdown_state()

    async def _async_save_shutdown_state(self) -> None:
        async with self.cycle_lock:
            if self._loaded and not self._unloaded:
                await self._async_save_state()

    @callback
    def _handle_state_event(self, event: Event) -> None:
        """Schedule a debounced control refresh via DataUpdateCoordinator."""
        # A real outage can be queued behind the cycle lock before HA stops.
        if not self.hass.is_stopping and not self._normal_restart():
            entity = event.data["entity_id"]
            state = event.data.get("new_state")
            if self.daytime and entity == self.outdoor_entity:
                self.daytime.interrupt_warming(state.state if state else None)
            old = event.data.get("old_state")
            if (
                state is not None
                and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
                and state.attributes.get("temperature") is not None
                and (
                    old is None
                    or old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
                    or state.attributes.get("temperature") != old.attributes.get("temperature")
                )
                and any(
                    z.entity_id == entity
                    and (z.actual_setpoint is None or z.last_command or z.trial_command)
                    for z in self.zones.values()
                )
            ):
                # Keep the echo and panel writeback, then the last two turns
                # of the dial. The user can turn back to the original target.
                changes = self._setpoint_events.setdefault(entity, [])
                if len(changes) == 4:
                    del changes[2]
                changes.append(state)
            if (state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)) and any(
                entity in (zone.entity_id, zone.hvac_action_entity) for zone in self.zones.values()
            ):
                self._pending_room_loss = True
        self.hass.async_create_task(self.async_request_refresh())

    async def _async_debounced_refresh(self) -> None:
        """Coalesce bursts of KNX telegrams into one evaluation cycle."""
        await self.async_request_refresh()

    @callback
    def _handle_diagnostic_event(self, event: Event) -> None:
        """Schedule a read-only burner/probe diagnostic sample without touching control."""
        self.hass.async_create_task(self._async_refresh_diagnostic_probes())

    async def _async_refresh_diagnostic_probes(self) -> None:
        """Refresh burner and V0.3 probe diagnostics on a sensor update.

        Strictly read-only and decoupled from the control loop: never runs
        zone sync, arbitration, heat-source FSM evaluation, energy metering, or
        any service call.
        """
        if not self._loaded:
            return
        now = self._now()
        burner_snapshot = self._update_burner_diagnostics(now)
        burning = self._is_heating_burn(burner_snapshot)
        self._async_update_v03_diagnostics(now, burning=burning)
        self.async_update_listeners()
        self._async_schedule_save()

    @callback
    def _handle_audit(self, now: datetime) -> None:
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _handle_scheduled_wakeup(self, _now: datetime) -> None:
        """Fire when the earliest FSM / grace / retry / override deadline arrives."""
        self._next_wakeup_unsub = None
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _cancel_next_wakeup(self) -> None:
        if self._next_wakeup_unsub is not None:
            self._next_wakeup_unsub()
            self._next_wakeup_unsub = None

    def _next_wakeup_delay(self, now: datetime) -> float | None:
        """Return seconds until the earliest control deadline, or ``None``.

        Only schedules a wakeup when a real time boundary (FSM wait, startup
        grace, write retry, pending echo expiry, fixed override expiry, or a
        schedule switch point) falls strictly earlier than the periodic audit
        interval - otherwise the audit timer already covers it.
        """
        delays: list[float] = []
        if (delay := self.companion.delay(now)) is not None:
            delays.append(delay + WAKEUP_MARGIN)
        if self._heating.pending:
            delays.append(self._heating.wakeup(now))

        if (
            self.heat_decision is not None
            and self.heat_decision.wait_seconds is not None
            and self.heat_decision.wait_seconds > 0.0
        ):
            delays.append(self.heat_decision.wait_seconds + WAKEUP_MARGIN)

        if self.control_mode == CONTROL_MODE_COORDINATE and not self._grace_elapsed:
            grace_left = self._startup_grace - (now - self._started_at).total_seconds()
            if grace_left > 0.0:
                delays.append(grace_left + WAKEUP_MARGIN)

        if self._revoke_retry_at is not None:
            retry_left = (self._revoke_retry_at - now).total_seconds()
            delays.append(max(WAKEUP_MIN_DELAY, retry_left + WAKEUP_MARGIN))

        if self.last_commanded_supply_at is not None:
            remaining = 180 - (now - self.last_commanded_supply_at).total_seconds()
            delays.append(max(WAKEUP_MIN_DELAY, remaining + WAKEUP_MARGIN))

        if self._rinnai_start and now < self._rinnai_start.deadline:
            delays.append((self._rinnai_start.deadline - now).total_seconds() + WAKEUP_MARGIN)

        for deadline in self._zone_retry_deadlines:
            remaining = (deadline - now).total_seconds()
            if remaining > 0.0:
                delays.append(remaining + WAKEUP_MARGIN)

        for zone_id, zone in self.zones.items():
            if zone.pending_command is not None:
                pending_left = (zone.pending_command.expires_at - now).total_seconds()
                if pending_left > 0.0:
                    delays.append(pending_left + WAKEUP_MARGIN)

            override = zone.manual_override
            if override is not None and override.until is not None:
                override_left = (override.until - now).total_seconds()
                if override_left > 0.0:
                    delays.append(override_left + WAKEUP_MARGIN)

            needs_schedule_tick = (zone.mode == ZONE_MODE_AUTO and override is None) or (
                override is not None and override.policy == OVERRIDE_NEXT_SCHEDULE
            )
            if needs_schedule_tick:
                nxt = self.zone_schedule(zone_id).next_transition(now)
                if nxt is not None:
                    slot_left = (nxt - now).total_seconds()
                    if slot_left > 0.0:
                        delays.append(slot_left + WAKEUP_MARGIN)

        if not delays:
            return None

        best = max(WAKEUP_MIN_DELAY, min(delays))
        if best >= self._audit_interval:
            return None
        return best

    @callback
    def _schedule_next_wakeup(self, now: datetime) -> None:
        """Arm (or clear) the single on-demand wakeup timer."""
        self._cancel_next_wakeup()
        if not self._listeners_active:
            return
        delay = self._next_wakeup_delay(now)
        if delay is None:
            return
        self._next_wakeup_unsub = async_call_later(self.hass, delay, self._handle_scheduled_wakeup)

    # ------------------------------------------------------------------
    # Main cycle
    # ------------------------------------------------------------------
    async def _async_update_data(self) -> dict[str, Any]:
        """Keep an in-flight heat command and a panel reload mutually exclusive."""
        async with self.cycle_lock:
            if self._unloaded:
                return self.data or {}
            # KNX tears down before the boiler. Ignore that refresh *before*
            # syncing zones or letting the FSM relinquish our live request.
            if self._preserve_heat_at_shutdown():
                return self.data or {}
            return await self._async_run_cycle()

    async def _async_run_cycle(self, *, panel_command: bool = False) -> dict[str, Any]:
        """Run one full evaluation cycle."""
        if not self._loaded:
            await self._async_restore_state()
            self._loaded = True

        now = self._now()
        pending = self._heating.snapshot() if self._heating.pending else None
        companion_before = self.companion.engine.dump()
        try:
            self._record_control_mode(now)
            await self._async_sync_zones(now)
            self._pending_room_loss = False
            await self._heating.async_advance(now)
            self._async_arbitrate_zones(now)
            self.companion.evaluate(now)
            self._record_overrides(now)
            await self._async_apply_zone_writes(now)
            self._update_comfort(now)
            self._supply_status = None
            boiler = self._refresh_boiler(now)
            burner = self._update_burner_diagnostics(now)
            await self._async_evaluate_weather(now, burner)
            previous_state = self.heat_state
            await self._async_evaluate_heat_source(now, boiler)
            if previous_state != self.heat_state:
                self._record_event(
                    now,
                    "heat_state",
                    self._heat_summary_at(now),
                    {"old_state": previous_state, "new_state": self.heat_state},
                )

            self._async_update_diagnostics(now, burner)
        except Exception as err:
            _LOGGER.exception("ClimatePilot evaluation cycle failed")
            raise UpdateFailed(str(err)) from err

        # A delayed echo can finish a stop long after the WS handler returned.
        # Neither reload nor CLOSE can wait for a debounced save after a revoke.
        if (
            panel_command
            or self._restart_shutdown_at is not None
            or (pending is not None and pending != self._heating.snapshot())
            or companion_before != self.companion.engine.dump()
        ):
            await self._async_save_state()
        else:
            self._async_schedule_save()
        # Storage and service calls may have consumed the remaining trial time.
        self._schedule_next_wakeup(self._now() if self.companion.engine.has_session else now)
        if self.reminder:
            self.reminder.recheck()
        if self.advisor:
            # A first (immediate) refresh can finish before the next raw event in this
            # batch. Keep its context sample behind all already-dispatched state changes.
            self.hass.loop.call_soon(self.advisor.recheck)
        return {
            "zones": self.zones,
            "heat_state": self.heat_state,
            "control_mode": self.control_mode,
        }

    def _sync_room_reading(
        self, zone: ZoneState, snapshot: ClimateSnapshot, state: State | None, now: datetime
    ) -> None:
        self.zone_coordinator.sync_from_device(
            zone,
            snapshot,
            now,
            user_setpoint=state is not None and state.context.user_id is not None,
        )

    async def _async_sync_zones(self, now: datetime) -> None:
        self._room_reads.clear()
        events, self._setpoint_events = self._setpoint_events, {}
        for zone in self.zones.values():
            state = self.hass.states.get(zone.entity_id)
            snapshot = self.adapter.snapshot(zone.entity_id)
            self._room_reads[zone.zone_id] = snapshot
            if snapshot.exists:
                self._apply_capabilities(zone, snapshot)
            # Drain both the baseline and a following change, even if the
            # thermostat has gone offline by the time we read its live state.
            awaiting_target = zone.actual_setpoint is None
            for change in events.get(zone.entity_id, ()):
                command = zone.last_command or zone.trial_command
                if (
                    (command is None and not awaiting_target)
                    or (command is not None and change.last_updated < command.issued_at)
                    or change.last_updated > now
                ):
                    continue
                reading = self.adapter.snapshot_from_state(zone.entity_id, change)
                self._sync_room_reading(zone, reading, change, now)
            self._sync_room_reading(zone, snapshot, state, now)
            self._update_custom_demand(zone)

        # Drain the control queue before expiring a command. The live snapshot
        # above has already established the quality of the current feedback.
        stale = self.zone_coordinator.expire_pending(
            list(self.zones.values()), now, mark_stale=False
        )
        for zone_id in stale:
            _LOGGER.warning(
                "Zone %s did not confirm a setpoint write within the window",
                zone_id,
            )

    @staticmethod
    def _apply_capabilities(zone: ZoneState, snapshot: ClimateSnapshot) -> None:
        """Adopt the device's reported range and step.

        The device range is recorded separately from the user's configured
        range and the two are then intersected by ``refresh_limits()``. Writing
        ``min_temp``/``max_temp`` directly here would discard the narrowing the
        user configured - a room limited to 18-30 °C on a 16-26 °C thermostat
        must stay 18-26 °C, not silently widen back to 16-26 °C.
        """
        if snapshot.min_temp is not None:
            zone.device_min_temp = snapshot.min_temp
        if snapshot.max_temp is not None:
            zone.device_max_temp = snapshot.max_temp
        zone.refresh_limits()
        if snapshot.target_step:
            zone.target_step = snapshot.target_step
        elif not zone.target_step:
            zone.target_step = DEFAULT_TARGET_STEP
        zone.supports_action = snapshot.hvac_action is not None

    def _update_custom_demand(self, zone: ZoneState) -> None:
        """Adaptation mode: an explicit request entity replaces hvac_action.

        Not every KNX thermostat publishes a trustworthy ``hvac_action``. For
        those, design doc 6.1 allows a dedicated request object / binary sensor
        to be configured instead.
        """
        if (
            not zone.hvac_action_entity
            or zone.hvac_mode == HVAC_MODE_OFF
            or zone.feedback_quality == FEEDBACK_UNAVAILABLE
        ):
            return
        state = self.hass.states.get(zone.hvac_action_entity)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            # An unreadable request entity is *unknown*, never "no demand".
            zone.hvac_action = None
            zone.feedback_quality = FEEDBACK_UNAVAILABLE
            return
        token = state.state.strip().lower()
        if token in ("on", "heat", "heating", "true", "1"):
            zone.hvac_action = HVAC_ACTION_HEATING
        elif token in ("off", "idle", "false", "0"):
            zone.hvac_action = "idle"
        else:
            zone.hvac_action = None
            zone.feedback_quality = FEEDBACK_UNCERTAIN
            return
        zone.feedback_quality = FEEDBACK_VALID

    def _watch_daylight(self) -> None:
        if self._daytime_unsub:
            self._daytime_unsub()
            self._daytime_unsub = None
        if self.daytime and (entity := self.daytime.config["lux_entity"]):
            self._daytime_unsub = async_track_state_change_event(
                self.hass, [entity], self._handle_daylight
            )

    @callback
    def _handle_daylight(self, event: Event) -> None:
        if self._unloaded or not self.daytime:
            return
        if self.daytime.config["mode"] == "preview":
            self.refresh_daytime_preview()
        elif any(room["slot"] for room in self.daytime_status["zones"].values()):
            self._handle_state_event(event)
        else:
            # Sample pre-slot light without disturbing normal control outside a weather slot.
            self._sample_daytime(self._now())

    @callback
    def refresh_daytime_preview(self) -> None:
        """Publish forecast results without starting a control cycle."""
        if self._unloaded or not self.daytime or self.daytime.config["mode"] != "preview":
            return
        now = self._now()
        self._sample_daytime(now)
        reports = {
            zid: self._daytime_room(zone, self.zone_schedule(zid), now)
            for zid, zone in self.zones.items()
        }
        self.daytime_status = {"mode": "preview", "zones": reports}
        self.async_update_listeners()

    def _sample_daytime(self, now: datetime) -> None:
        if self.daytime:
            outdoor = self.weather.valid_outdoor(self._outdoor_reading(now), now)
            self.daytime.update(now, outdoor)

    @staticmethod
    def _fresh_room_state(state: State | None, now: datetime) -> bool:
        return bool(
            state
            and state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            and 0 <= (now - state.last_reported).total_seconds() < 2 * DEFAULT_PERIODIC_AUDIT
        )

    def _daytime_reported_at(
        self, state: State | None, indoor: float | None, now: datetime
    ) -> datetime | None:
        """A matching KNX telegram confirms only the panel's unchanged room temperature."""
        if (
            not state
            or state.state != HVAC_MODE_HEAT
            or indoor is None
            or state.last_reported > now
        ):
            return None
        if self._fresh_room_state(state, now):
            return state.last_reported
        entity = knx_temperature_entity(self.hass, state.entity_id)
        sensor = self.hass.states.get(entity) if entity else None
        if not sensor or not self._fresh_room_state(sensor, now):
            return None
        unit = sensor.attributes.get("unit_of_measurement")
        if not isinstance(unit, str) or unit not in TemperatureConverter.VALID_UNITS:
            return None
        try:
            value = _celsius(float(sensor.state), unit)
        except (TypeError, ValueError, OverflowError):
            return None
        return sensor.last_reported if value == indoor else None

    def _daytime_room(self, zone: ZoneState, schedule: Schedule, now: datetime) -> dict[str, Any]:
        """Validate current thermostat data independently of any saved room history."""
        engine = self.daytime
        assert engine is not None
        state = self.hass.states.get(zone.entity_id)
        snapshot = self.adapter.snapshot(zone.entity_id)
        unit = (
            state.attributes.get("temperature_unit", self.hass.config.units.temperature_unit)
            if state
            else None
        )
        reported_at = self._daytime_reported_at(state, snapshot.current_temperature, now)
        valid = (
            reported_at is not None
            and unit == "°C"
            and snapshot.temperature is not None
            and zone.feedback_quality == FEEDBACK_VALID
        )
        # A temperature telegram says nothing about a separate demand channel.
        demand = self.hass.states.get(zone.hvac_action_entity) if zone.hvac_action_entity else state
        request = zone_request(zone) if self._fresh_room_state(demand, now) else None
        skip = None
        if zone.manual_override and zone.manual_override.is_active(now):
            skip = "手动调温优先"
        elif zone.mode != ZONE_MODE_AUTO:
            skip = "房间未使用自动日程"
        elif snapshot.state == HVAC_MODE_OFF or zone.zone_id in self._heating.closing:
            skip = "温控器已关闭或正在关闭"
        elif snapshot.state != HVAC_MODE_HEAT or not valid:
            skip = "温控器读数无效或已过期"
        elif engine.config["mode"] == "auto" and (
            not self.writes_enabled or self.heat_state == FSM_DEGRADED
        ):
            skip = "系统暂停、观察或处于保护状态"
        report = engine.decide(
            zone.zone_id,
            now,
            schedule,
            indoor=snapshot.current_temperature if valid else None,
            reported_at=reported_at,
            request=request,
            sun_exposed=zone.zone_id in self._sun_exposed,
            step=zone.target_step,
            skip=skip,
        )
        requested = report["target"]
        if requested is not None:
            report["target"] = zone.round_target(requested)
            if report["target"] != requested:
                report["reason"] += " · 已按房间范围和温控器步进调整"
        return {
            **report,
            "requested": requested,
            "effective": zone.effective_setpoint,
            "applied": False,
            "hold": bool(skip or report["waiting"]),
        }

    def _hold_room_target(self, zone: ZoneState, report: dict[str, Any] | None) -> None:
        """Withdraw a decision before this cycle's comfort and feedback calculations."""
        self._daytime_hold.add(zone.zone_id)
        self.zone_decisions.pop(zone.zone_id, None)
        zone.effective_setpoint = zone.actual_setpoint if report and report["waiting"] else None
        zone.reason_codes = ()
        if report is not None:
            report.update(hold=True, applied=False, effective=zone.effective_setpoint)

    def _async_arbitrate_zones(self, now: datetime) -> None:
        cold_delta = self._cold_adjustment_delta(now)
        self._daytime_hold.clear()
        self._sample_daytime(now)
        reports = {}
        automatic = self.daytime is not None and self.daytime.config["mode"] == "auto"
        for zone_id, zone in self.zones.items():
            schedule = self.zone_schedule(zone_id)

            # Release next_schedule overrides exactly at a switch point.
            key = active_slot_key(schedule, now)
            previous_key = self._zone_slot_keys.get(zone_id)
            command = zone.last_command
            if command and key != previous_key:
                command.automatic_source = None
                command.panel_target = None
            if (
                previous_key is not None
                and key != previous_key
                and self.arbiter.note_schedule_transition(zone, now)
            ):
                _LOGGER.debug(
                    "Released schedule-bound manual override for zone %s",
                    zone_id,
                )
            self._zone_slot_keys[zone_id] = key

            # Release an elapsed hold before choosing the weather target, so the
            # underlying minimum is never issued for a single intervening cycle.
            if automatic and zone.manual_override and not zone.manual_override.is_active(now):
                self.arbiter.expire_overrides([zone], now)

            base_decision = self.arbiter.arbitrate(zone, now, schedule=schedule)
            zone.base_setpoint = base_decision.effective
            report = self._daytime_room(zone, schedule, now) if self.daytime else None
            # A reload must not turn missing KNX feedback into a blind schedule
            # write or an unconfirmed temperature error for the boiler.
            if (
                zone.hvac_mode == HVAC_MODE_HEAT
                and zone.actual_setpoint is None
                and knx_target_binding(self.hass, zone.entity_id)
            ):
                self._release_auxiliary(zone)
                self._hold_room_target(zone, report)
                if report is not None:
                    report.update(reason=_WAITING_KNX_TARGET, target=None, requested=None)
                    reports[zone_id] = report
                continue
            use_weather = (
                automatic
                and report is not None
                and report["slot"] is not None
                and zone.mode == ZONE_MODE_AUTO
                and not zone.manual_override
            )
            if use_weather or self.companion.enabled or self.companion.engine.has_session:
                self._release_auxiliary(zone)
                aux_delta = 0.0
            else:
                aux_delta = self._aux_delta(zone, now, base_decision.effective)
            # Neither a pending forecast nor a stale reading authorizes a setback.
            if use_weather and report["hold"]:
                self._hold_room_target(zone, report)
                reports[zone_id] = report
                continue

            decision = self.arbiter.arbitrate(
                zone,
                now,
                schedule=schedule,
                daytime_target=report["requested"] if use_weather else None,
                daytime_fallback=use_weather and report["requested"] is None,
                cold_adjustment=(
                    cold_delta if zone.cold_adjustment_enabled and not use_weather else 0.0
                ),
                aux_delta=aux_delta,
            )
            if self.zone_coordinator.panel_writeback_applies(zone, decision):
                decision = replace(
                    decision, reason_codes=(*decision.reason_codes, REASON_PANEL_WRITEBACK)
                )
                if report is not None:
                    report["reason"] = f"温控器回写 {zone.actual_setpoint:.1f}℃ · 暂停重复下发"
            zone.effective_setpoint = decision.effective
            zone.reason_codes = decision.reason_codes
            self.zone_decisions[zone_id] = decision
            if report is not None:
                report["effective"] = decision.effective
                report["applied"] = decision.source == SOURCE_DAYTIME
                reports[zone_id] = report

        if self.daytime:
            self.daytime_status = {"mode": self.daytime.config["mode"], "zones": reports}
        released = self.arbiter.expire_overrides(list(self.zones.values()), now)
        for zone_id in released:
            _LOGGER.info("Manual override for zone %s expired", zone_id)

    def _cold_adjustment_delta(self, now: datetime) -> float:
        """Optional room-target bump during a cold snap (design doc 5.2).

        Deliberately independent from the weather *water* compensation: raising
        both at once double-counts the same cold weather.
        """
        if not self.arbiter.config.cold_adjustment_enabled_by_default:
            return 0.0
        if self.compensation is None or self.compensation.outdoor is None:
            return 0.0
        threshold = self.weather.curve.outdoor_design
        if self.compensation.outdoor <= threshold:
            return self.arbiter.config.cold_adjustment_delta
        return 0.0

    def _aux_delta(self, zone: ZoneState, now: datetime, base_target: float) -> float:
        """Bounded auxiliary-load delta, referenced to the *base* target.

        Only one zone may hold the auxiliary slot at a time: the first eligible
        zone in configuration order wins, so a second eligible room cannot turn
        the load into an unbounded whole-house boost.
        """
        eligible = [
            z
            for z in self.zones.values()
            if z.aux_load_enabled
            and z.manual_override is None
            and self.aux_controller.config.enabled
        ]
        holder_id = eligible[0].zone_id if eligible else None
        in_use = holder_id == zone.zone_id

        other_demand = sum(
            1
            for other in self.zones.values()
            if other.zone_id != zone.zone_id and self._zone_demands_heat(other)
        )

        decision = self.aux_controller.evaluate(
            self.aux_state,
            zone,
            now,
            other_demand=other_demand,
            base_target=base_target,
            override=zone.manual_override,
            in_use=in_use,
        )
        if decision.active:
            zone.auto_adjustments["aux_load"] = decision.delta
            return decision.delta
        zone.auto_adjustments.pop("aux_load", None)
        return 0.0

    async def _async_apply_zone_writes(self, now: datetime) -> None:
        self._zone_retry_deadlines.clear()
        if not self.writes_enabled:
            return
        controls = {key: zone.control_stamp for key, zone in self.zones.items()}
        for zone_id, zone in self.zones.items():
            if (
                zone_id in self._heating.closing
                or zone_id in self._daytime_hold
                or zone_id == self.companion.hold
            ):
                continue
            decision = self.zone_decisions.get(zone_id)
            if decision is None:
                continue
            plan = self.zone_coordinator.plan_write(zone, decision, now, enabled=True)
            if not plan.should_write:
                if plan.retry_at is not None:
                    self._zone_retry_deadlines.append(plan.retry_at)
                continue

            # Earlier service calls can yield to a wall thermostat or system
            # target change. A stale plan must never reserve a new command.
            if self._unloaded or not self.writes_enabled:
                return
            if controls[zone_id] != zone.control_stamp or self._room_reads.get(
                zone_id
            ) != self.adapter.snapshot(zone.entity_id):
                self._zone_retry_deadlines.append(now + timedelta(seconds=1))
                continue
            # A KNX temperature report can change while the climate snapshot stays put.
            report = self.daytime_status.get("zones", {}).get(zone_id)
            if (
                self.daytime_status.get("mode") == "auto"
                and report
                and report["slot"]
                and decision.source in (SOURCE_DAYTIME, SOURCE_SCHEDULE)
                and self._daytime_reported_at(
                    self.hass.states.get(zone.entity_id), zone.current_temperature, self._now()
                )
                is None
            ):
                report.update(target=None, requested=None, reason="室温读数失效 · 等待重新计算")
                self._hold_room_target(zone, report)
                self._zone_retry_deadlines.append(now + timedelta(seconds=1))
                continue
            if not self.companion.allow_restore(zone, now):
                continue
            request_id = uuid.uuid4().hex
            trial = zone_id == self.companion.trial
            previous = (
                zone.pending_command,
                zone.last_command,
                zone.last_write_at,
                zone.trial_command,
            )
            # A previous room's service call can outlast the entire panel
            # response window. Date a normal write at its own dispatch.
            issued_at = now if trial else self._now()
            command = self.zone_coordinator.note_write_issued(
                zone, plan, issued_at, request_id, trial=trial
            )
            if trial and not await self.companion.ensure_saved(zone, command, now):
                zone.pending_command, zone.last_command, zone.last_write_at, zone.trial_command = (
                    previous
                )
                # Revoke the reservation synchronously, even if there was no
                # session at the start and end of this cycle.
                await self._async_save_state()
                continue
            ok = await self.adapter.async_set_temperature(zone.entity_id, plan.target)
            if ok:
                if (
                    not trial
                    and zone_id != self.companion.excluded
                    and zone.mode == ZONE_MODE_AUTO
                    and decision.source in (SOURCE_DAYTIME, SOURCE_SCHEDULE)
                    and not zone.auto_adjustments
                    and plan.target % 1 == 0.5
                ):
                    command.automatic_source = decision.source
                self.zone_coordinator.note_write_succeeded(zone)
                _LOGGER.debug(
                    "Set %s to %.1f (%s)",
                    zone.entity_id,
                    plan.target,
                    ",".join(plan.reason_codes),
                )
            else:
                self.companion.write_failed(zone, now)
                retry_at = self.zone_coordinator.note_write_failed(zone, now)
                if retry_at is not None:
                    self._zone_retry_deadlines.append(retry_at)
                _LOGGER.warning(
                    "Write to %s failed (%s); %s",
                    zone.entity_id,
                    ",".join(plan.reason_codes),
                    f"retrying at {retry_at}" if retry_at else "retry budget exhausted",
                )

    def _comfort_counts(self) -> tuple[int, int]:
        underheating = sum(
            1 for verdict in self.comfort.values() if verdict.verdict == COMFORT_UNDERHEATING
        )
        overheating = sum(
            1 for verdict in self.comfort.values() if verdict.verdict == COMFORT_OVERHEATING
        )

        return underheating, overheating

    def _feedback_window(
        self, now: datetime, burner: dict[str, Any]
    ) -> tuple[int, int, str | None]:
        """Count only attributable room errors; frozen windows cannot decay trim."""
        if not self.weather.feedback_enabled:
            return 0, 0, None
        if not self.heat_source_enabled or self.weather.mode != WEATHER_MODE_APPLY:
            return 0, 0, "当前模式不执行室温微调"
        if self.unknown_zone_count or self.supply_readback_pending or self.supply_readback_mismatch:
            return 0, 0, "等待分区或供水回读确认"
        if not self.burner_entity or not burner.get("state_known"):
            return 0, 0, "缺少独立采暖燃烧信号"
        burning = self._is_heating_burn(burner)
        if not burning:
            ended = burner.get("last_ended_at")
            if (
                burner.get("burning")
                or burner.get("last_duration_kind") != KIND_HEATING
                or not ended
                or not 0 <= (now - datetime.fromisoformat(ended)).total_seconds() <= 1800
            ):
                return 0, 0, "等待有效采暖燃烧"

        under = over = active = 0
        hour_ago = now - timedelta(hours=1)
        for key, verdict in self.comfort.items():
            zone = self.zones.get(key)
            if (
                zone is None
                or key in self._daytime_hold
                or REASON_PANEL_WRITEBACK in zone.reason_codes
                or key == self.companion.excluded
                or zone.hvac_mode != HVAC_MODE_HEAT
                or zone.mode != ZONE_MODE_AUTO
                or zone.aux_load_enabled
                or zone.feedback_quality != FEEDBACK_VALID
                or (zone.manual_override and zone.manual_override.is_active(now))
            ):
                continue
            transition = self.zone_schedule(key).next_transition(hour_ago)
            if transition and transition <= now:
                continue
            requesting = self._zone_demands_heat(zone)
            if requesting:
                active += 1
                if verdict.verdict == COMFORT_UNDERHEATING:
                    under += 1
            if (
                verdict.verdict == COMFORT_OVERHEATING
                and verdict.advice == ADVICE_LOWER_SUPPLY
                and verdict.last_demand_at is not None
                and hour_ago <= verdict.last_demand_at <= now
            ):
                over += 1
        if not active and not over:
            return 0, 0, "等待可用于微调的供暖请求"
        return under, over, None

    async def _async_evaluate_weather(self, now: datetime, burner: dict[str, Any]) -> None:
        under, over, blocked = self._feedback_window(now, burner)
        self.feedback_blocked_reason = blocked
        caps = self.state_machine.capabilities
        self.weather_night = self._is_night(now)
        self.compensation = self.weather.evaluate(
            self._outdoor_reading(now),
            now,
            night=self.weather_night,
            underheating_zones=under,
            overheating_zones=over,
            feedback_allowed=blocked is None and caps is not None,
            device_min=caps.min_temp if caps else None,
            device_max=caps.max_temp if caps else None,
            device_step=caps.target_step if caps else None,
        )
        if (
            caps
            and self.compensation.quality == FEEDBACK_VALID
            and (self.compensation.executable_suggested is None)
        ):
            if "invalid_curve" in self.compensation.reason_codes:
                self._supply_status = "曲线方向错误 · 请检查冷暖供水"
            elif caps.min_temp is None or caps.max_temp is None or caps.target_step <= 0:
                self._supply_status = "等待热源温度范围和步长就绪"
            else:
                self._supply_status = "供水范围内无可用档位 · 暂停写入"

    def _outdoor_reading(self, now: datetime) -> WeatherReading:
        if not self.outdoor_entity:
            from .const import FEEDBACK_UNAVAILABLE as _UNAVAILABLE

            return WeatherReading(value=None, updated_at=None, quality=_UNAVAILABLE)

        state = self.hass.states.get(self.outdoor_entity)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return WeatherReading(value=None, updated_at=None, quality=FEEDBACK_UNAVAILABLE)
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            return WeatherReading(value=None, updated_at=None, quality=FEEDBACK_UNAVAILABLE)
        return WeatherReading(value=value, updated_at=state.last_updated, quality="valid")

    def _is_night(self, now: datetime) -> bool:
        cfg = self.aux_controller.config
        return cfg.is_night(now.timetz().replace(tzinfo=None))

    def _is_rinnai(self, entity_id: str) -> bool:
        registry = getattr(self.hass, "data", {}).get(er.DATA_REGISTRY)
        entry = registry.async_get(entity_id) if registry else None
        return entry is not None and entry.platform == "rinnai"

    def _check_rinnai_start(self, snapshot: ClimateSnapshot) -> str | None:
        """Standby rejects set_temperature. Only start at an allowed existing setting."""
        current = snapshot.temperature
        if current is None or snapshot.min_temp is None or snapshot.max_temp is None:
            return "锅炉设定水温无法确认 · 暂未启动采暖"
        curve = self.weather.curve
        legal = snap_supply(
            current,
            max(curve.supply_min, snapshot.min_temp),
            min(curve.supply_max, snapshot.max_temp),
            snapshot.target_step or 0,
            origin=snapshot.min_temp,
        )
        if legal != current:
            return f"锅炉设定水温 {current:g}℃ 不在允许档位内 · 暂未启动采暖"
        return None

    def _waiting_for_restart_feedback(self, now: datetime) -> bool:
        """Protect only a room's first readback, never a second outage."""
        if not self._restart_waiting:
            return False
        remaining = (
            min(self._startup_grace, RESTART_WINDOW) - (now - self._started_at).total_seconds()
        )
        if remaining <= 0 or not self._can_keep_heat():
            self._restart_waiting.clear()
            return False
        missing = False
        for key, zone in self.zones.items():
            if key not in self._restart_waiting:
                if zone_request(zone) is None:
                    self._restart_waiting.clear()
                    return False
                continue
            # KNX can publish off, then heat, then its first action. A lost
            # mode after either of those reports is already a new outage.
            if zone.hvac_mode is None and self._restart_waiting[key] is not None:
                self._restart_waiting.clear()
                return False
            self._restart_waiting[key] = zone.hvac_mode
            if zone_request(zone) is None:
                missing = True
            elif zone.hvac_mode != HVAC_MODE_OFF:
                del self._restart_waiting[key]
        if not missing:
            return False
        self.heat_decision = HeatSourceDecision(
            state=self.heat_state,
            decision=DECISION_NONE,
            target_mode=None,
            target_supply=None,
            wait_seconds=remaining,
            reason_codes=(REASON_RECOVERY_GRACE,),
        )
        return True

    async def _async_evaluate_heat_source(
        self, now: datetime, snapshot: ClimateSnapshot | None
    ) -> None:
        if self._waiting_for_restart_feedback(now):
            return
        caps = self.state_machine.capabilities
        boiler_available = True
        boiler_mode: str | None = None
        if snapshot is not None:
            boiler_available = snapshot.exists and snapshot.state not in (
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
            )
            boiler_mode = snapshot.state

        has_demand = self.active_zone_count > 0
        self.state_machine.note_demand_change(now, has_demand)

        # During startup grace we must not advance the FSM into a brand-new
        # heating request that will be suppressed by writes_enabled, or the FSM
        # would record ``heat_requested=True`` without ever sending ``heat``.
        # If we already hold a restored heat request, keep the real mode so a
        # pause or zone fault can still safely revoke it.
        eval_mode = CONTROL_MODE_PAUSED if self._heating.hold_boiler else self.control_mode
        if (
            eval_mode == CONTROL_MODE_COORDINATE
            and not self._grace_elapsed
            and not self.state_machine.heat_requested
        ):
            eval_mode = CONTROL_MODE_OBSERVE

        starting = self._rinnai_start
        if starting and boiler_mode == HVAC_MODE_OFF and now < starting.deadline:
            # The old 'off' is not a stop confirmation. Preserve ownership until
            # the echo so a pause/fault can revoke even a late start.
            self.heat_decision = HeatSourceDecision(
                state=FSM_PREPARE,
                decision=DECISION_NONE,
                target_mode=None,
                target_supply=None,
                wait_seconds=None,
                reason_codes=("awaiting_heat_confirmation",),
            )
            self._supply_status = "等待锅炉确认开启后再调温"
            return

        data = HeatSourceInput(
            now=now,
            active_zones=self.active_zone_count,
            unknown_zones=self.unknown_zone_count,
            control_mode=eval_mode,
            boiler_mode=boiler_mode,
            boiler_available=boiler_available,
            zones_faulted=self.unknown_zone_count > 0,
        )
        # A new request bypasses interval/hysteresis only. Rinnai accepts a
        # supply write only after heat mode, so defer that exception to its echo.
        compensation = self.compensation
        supply = None
        previous_failure = self._start_failure
        self._start_failure = None
        rinnai = caps is not None and self._is_rinnai(caps.entity_id)
        confirmed = False
        if starting and snapshot and boiler_mode == HVAC_MODE_HEAT:
            self._rinnai_start = None
            confirmed = rinnai and now < starting.deadline
            if snapshot.temperature is None:
                self._startup_supply_hold = "开机时无法读取锅炉设定水温 · 暂停自动调温"
            elif snapshot.temperature != starting.previous_supply:
                self._startup_supply_hold = "开机时锅炉设定水温已变化 · 暂停自动调温"
        if self._startup_supply_hold:
            self._supply_status = self._startup_supply_hold
        if (
            self.weather.mode == WEATHER_MODE_APPLY
            and compensation is not None
            and compensation.quality == FEEDBACK_VALID
            and compensation.executable_suggested is not None
            and not self.supply_readback_pending
            and not self.supply_readback_mismatch
            and not self._startup_supply_hold
            and (not rinnai or has_demand)
            and (not starting or confirmed)
            and (
                compensation.should_apply
                or confirmed
                or boiler_mode != HVAC_MODE_HEAT
                or self.state_machine.state != FSM_HEATING
            )
        ):
            supply = compensation.executable_suggested
        # The FSM optimistically records ownership when it requests heat.
        # If either startup call fails, restore the pre-request timers and
        # ownership so we never claim to have started heating.
        before_start = self.state_machine.snapshot() if boiler_mode != HVAC_MODE_HEAT else None
        decision = self.state_machine.evaluate(data, supply=supply)
        self.heat_decision = decision
        if not self.state_machine.heat_requested:
            self._rinnai_start = None
            self._startup_supply_hold = None

        if caps is None:
            return

        # Channel A — safety revoke. Withdrawing our own heat request (e.g.
        # off-season pause, faulted zones, or all actuators closed) must still
        # reach the boiler even when ``control_mode == paused`` or startup grace
        # has not elapsed, as long as device semantics were verified.
        if (
            decision.decision == DECISION_REVOKE_HEAT
            and decision.target_mode == HVAC_MODE_OFF
            and caps.semantics_verified
        ):
            if boiler_mode == HVAC_MODE_OFF:
                self._revoke_failures = 0
                self._revoke_retry_at = None
                return
            ok = await self.adapter.async_set_hvac_mode(caps.entity_id, HVAC_MODE_OFF)
            if ok:
                self._record_event(
                    now, "heat_command", "已下发撤销采暖请求", {"mode": HVAC_MODE_OFF}
                )
                self._revoke_failures = 0
                self._revoke_retry_at = None
                _LOGGER.info(
                    "Heat source %s -> %s (%s)",
                    caps.entity_id,
                    HVAC_MODE_OFF,
                    ",".join(decision.reason_codes),
                )
            else:
                self.state_machine.note_revoke_failed()
                self._revoke_failures += 1
                if self._revoke_failures <= REVOKE_RETRY_MAX:
                    self._revoke_retry_at = now + timedelta(seconds=REVOKE_RETRY_INTERVAL)
                    _LOGGER.warning(
                        "Failed to revoke heat request on %s (%s); retrying at %s",
                        caps.entity_id,
                        ",".join(decision.reason_codes),
                        self._revoke_retry_at,
                    )
                else:
                    self._revoke_retry_at = None
                    _LOGGER.warning(
                        "Failed to revoke heat request on %s (%s); retry budget exhausted",
                        caps.entity_id,
                        ",".join(decision.reason_codes),
                    )
            return

        if not self.state_machine.heat_requested:
            self._revoke_failures = 0
            self._revoke_retry_at = None

        # Channel B — active heating / supply writes require full coordinate
        # permission (coordinate mode, grace elapsed, semantics verified).
        if not self.heat_source_enabled:
            return

        if decision.decision == DECISION_DEGRADED:
            return

        assert snapshot is not None
        if self._rinnai_start:
            # The FSM would request heat on every refresh until the mode changes.
            # Retain ownership for a possible revoke, even after a missed echo.
            if now >= self._rinnai_start.deadline:
                self._start_failure = "锅炉开启确认超时 · 请核对采暖模式"
                if self._start_failure != previous_failure:
                    self._record_event(now, "heat_start_failed", self._start_failure)
            self.heat_decision = replace(
                decision,
                state=self.heat_state,
                decision=DECISION_NONE,
                target_mode=None,
                target_supply=None,
            )
            return

        defer_supply = (
            decision.decision == DECISION_REQUEST_HEAT
            and boiler_mode == HVAC_MODE_OFF
            and self.weather.mode == WEATHER_MODE_APPLY
            and rinnai
        )
        if (
            decision.decision == DECISION_REQUEST_HEAT
            and self.weather.mode == WEATHER_MODE_APPLY
            and compensation is not None
            and compensation.quality == FEEDBACK_VALID
            and compensation.executable_suggested is None
        ):
            self._start_failure = "无可用供水档位 · 本轮未启动采暖"
        elif defer_supply:
            self._start_failure = self._check_rinnai_start(snapshot)
            decision = self.heat_decision = replace(decision, target_supply=None)

        if decision.target_supply is not None and self._supply_is_new(decision.target_supply):
            ok = await self.adapter.async_set_supply_temperature(
                caps.entity_id, decision.target_supply
            )
            if ok:
                self._note_supply_write(now, snapshot.temperature, decision.target_supply)
                self._supply_status = f"已下发 {decision.target_supply:.1f}℃ · 等待回读"
                _LOGGER.debug(
                    "Supply temperature set to %.1f (%s)",
                    decision.target_supply,
                    ",".join(decision.reason_codes),
                )
            else:
                self._supply_status = "供水温度下发失败"
                if decision.decision == DECISION_REQUEST_HEAT:
                    self._start_failure = "水温校准失败 · 本轮未启动采暖"
                elif confirmed:
                    self._startup_supply_hold = "采暖已开 · 供水温度下发失败 · 请核对后手动设温"
                    self._record_event(now, "supply_mismatch", self._startup_supply_hold)

        if (
            decision.target_mode is not None
            and decision.target_mode != boiler_mode
            and not self._start_failure
        ):
            ok = await self.adapter.async_set_hvac_mode(caps.entity_id, decision.target_mode)
            if ok:
                if defer_supply:
                    assert snapshot.temperature is not None
                    self._rinnai_start = _RinnaiStart(snapshot.temperature, now + ECHO_TIMEOUT)
                    self.heat_decision = replace(decision, state=FSM_PREPARE)
                    self._supply_status = "等待锅炉确认开启后再调温"
                self._record_event(
                    now, "heat_command", "已下发采暖请求", {"mode": decision.target_mode}
                )
                _LOGGER.info(
                    "Heat source %s -> %s (%s)",
                    caps.entity_id,
                    decision.target_mode,
                    ",".join(decision.reason_codes),
                )
            else:
                self._start_failure = "采暖请求下发失败"

        if self._start_failure and before_start is not None:
            self.state_machine.restore(before_start)
            self.heat_decision = HeatSourceDecision(
                state=self.heat_state,
                decision=DECISION_NONE,
                target_mode=None,
                target_supply=None,
                wait_seconds=None,
                reason_codes=("heat_start_failed",),
            )
            if self._start_failure != previous_failure:
                self._record_event(now, "heat_start_failed", self._start_failure)
                _LOGGER.warning("Heating start failed: %s", self._start_failure)

    def _supply_is_new(self, target: float) -> bool:
        snapshot = self.adapter.snapshot(self.state_machine.capabilities.entity_id)  # type: ignore[union-attr]
        current = snapshot.temperature
        if current is None:
            return True
        step = snapshot.target_step or 1.0
        return abs(current - target) >= step / 2

    # ------------------------------------------------------------------
    # V0.2 diagnostics
    # ------------------------------------------------------------------
    def _update_comfort(self, now: datetime) -> None:
        """Assess the current room targets before taking a feedback step."""
        # --- per-zone comfort --------------------------------------------
        for zone_id, zone in self.zones.items():
            if (
                zone_id in self._daytime_hold
                or REASON_PANEL_WRITEBACK in zone.reason_codes
                or zone_id == self.companion.excluded
                or zone.hvac_mode == HVAC_MODE_OFF
                or zone_request(zone) is None
            ):
                # No trustworthy reading: the analyser records nothing and
                # reports "unknown" rather than inventing a temperature.
                current: float | None = None
            else:
                current = zone.current_temperature

            self.comfort_analyser.note(
                zone_id,
                current=current,
                target=zone.effective_setpoint,
                demanding=self._zone_demands_heat(zone),
                now=now,
            )

        # Drop zones that were removed from the options, so a renamed or
        # deleted room cannot leave a stale verdict behind.
        for stale_id in set(self.comfort_analyser.verdicts(now)) - set(self.zones):
            self.comfort_analyser.drop_zone(stale_id)

        self.comfort = self.comfort_analyser.verdicts(now)

    def _async_update_v02_diagnostics(self, now: datetime) -> None:
        """Refresh the read-only combinations, probe and energy reports."""
        # --- zone combinations -------------------------------------------
        demanding = sorted(
            zone_id for zone_id, zone in self.zones.items() if self._zone_demands_heat(zone)
        )
        self.combinations_tracker.note_demand(demanding, now)
        self.combinations = self.combinations_tracker.report(now)
        self._stats_at = now

        self._async_update_v03_diagnostics(now)
        # V0.5 metering rides the same audit tick. No separate timer: 15 minutes
        # is ample resolution for an integral over days, and one fewer scheduled
        # callback is one fewer thing that can misbehave.
        if self.energy_enabled:
            self.note_energy(now)

    def _async_update_v03_diagnostics(self, now: datetime, *, burning: bool | None = None) -> None:
        """Refresh the external pipe-probe diagnostics.

        Strictly observation-only, by design: the V0.3 delivery standard is that
        a failed probe must not affect core heating. Nothing here feeds back
        into arbitration, the state machine, or any write - the probes exist to
        explain *why* the system behaves as it does, and to suggest a curve
        calibration the user may choose to apply.

        ``None`` is carried through rather than substituted: an absent reading
        means "no usable probe", which must never be rendered as a cold pipe.
        """
        if burning is None:
            burning = self._is_heating_burn(self.diagnostics_snapshot.get("burner") or {})

        supply_reading = self._probe_reading(self.supply_probe_entity)
        return_reading = self._probe_reading(self.return_probe_entity)

        self.probes = self.probe_monitor.assess_pair(
            supply_reading, return_reading, now, burning=burning
        )

        # The delta-T engine only sees values that survived the probe checks.
        supply_value = self.probes.supply.value if self.probes.supply.usable else None
        return_value = self.probes.return_.value if self.probes.return_.usable else None

        underheating, overheating = self._comfort_counts()
        self.delta_t_engine.note(
            supply=supply_value,
            return_=return_value,
            burning=burning,
            active_zones=self.active_zone_count,
            now=now,
            underheating_zones=underheating,
            overheating_zones=overheating,
        )
        self.delta_t = self.delta_t_engine.report(now)

    def _probe_reading(self, entity_id: str | None) -> ProbeReading:
        """Read one probe entity into a raw, un-judged reading.

        Deliberately does not interpret: sentinel rejection, range checks and
        staleness belong to the probe monitor, so the policy lives in one place
        and is testable without Home Assistant.
        """
        if not entity_id:
            return ProbeReading(entity_id="", value=None, updated_at=None, raw=None)

        state = self.hass.states.get(entity_id)
        if state is None:
            return ProbeReading(entity_id=entity_id, value=None, updated_at=None)

        raw = state.state
        if raw in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return ProbeReading(entity_id=entity_id, value=None, updated_at=None, raw=raw)

        try:
            value = float(raw)
        except (TypeError, ValueError):
            return ProbeReading(entity_id=entity_id, value=None, updated_at=None, raw=raw)

        return ProbeReading(
            entity_id=entity_id,
            value=value,
            updated_at=state.last_updated,
            raw=raw,
        )

    @property
    def probe_fault(self) -> bool:
        """True when any *configured* probe is not usable.

        An unconfigured probe is not a fault: most installations have no
        external probes at all, and reporting a permanent fault would train the
        user to ignore the flag.
        """
        if self.supply_probe_entity and not self.probes.supply.usable:
            return True
        return bool(self.return_probe_entity and not self.probes.return_.usable)

    @property
    def probes_configured(self) -> bool:
        return bool(self.supply_probe_entity or self.return_probe_entity)

    # ------------------------------------------------------------------
    # V0.5 gas / degree-day metering (read-only)
    # ------------------------------------------------------------------
    @property
    def energy_enabled(self) -> bool:
        """Whether the gas-metering entities should exist at all.

        A configured meter is the only condition. **Deliberately not** "and the
        meter entity currently resolves", which is what this used to be:

        Home Assistant loads integrations in an arbitrary order, so on some boots
        another integration's sensor does not exist yet when this one sets up.
        Requiring it meant the six entities were never created on those boots - and
        the failure is quiet and long-lived, because the entities are already in the
        registry: Home Assistant shows them as ``restored`` and ``unavailable``
        until something happens to reload this entry.

        A stale entity id is therefore accepted here and handled where it belongs.
        ``note_energy`` reads the state each cycle and passes ``None`` through when
        it is missing, which the engine already renders as "unknown" rather than a
        fabricated zero. The entities exist and honestly report nothing; they do not
        disappear. The config flow validates the entity when it is chosen, so a typo
        is caught there.
        """
        return bool(self.gas_meter_entity)

    @property
    def gas_total_entity(self) -> str | None:
        """Pin one counter per monitor. Pause on helper changes until a reload."""
        if self.gas_meter_entity != self._gas_total_entity and (
            cumulative_source(self.hass, self.gas_meter_entity) != self._gas_total_entity
        ):
            return None
        return self._gas_total_entity

    def note_energy(self, now: datetime) -> None:
        """Feed one observation to the energy monitor.

        Called once per audit cycle. Read-only by construction: it reads two
        entities and updates an in-memory accumulator, and there is no path from
        here to a service call.
        """
        gas_total: float | None = None
        if source := self.gas_total_entity:
            state = self.hass.states.get(source)
            # The sentinel check overlaps with the ``float`` below and a test
            # cannot currently tell them apart: ``float`` already rejects the
            # strings "unavailable" and "unknown", so deleting this line changes no
            # behaviour today. It stays because it states the intent directly rather
            # than relying on an exception for control flow, and because a state
            # string that *does* parse - "nan", "inf" - would otherwise reach the
            # engine. Those are caught there by ``_finite``, so the two defences
            # overlap deliberately rather than by accident.
            if state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                try:
                    gas_total = float(state.state)
                except (TypeError, ValueError):
                    gas_total = None

        outdoor = self.weather.valid_outdoor(self._outdoor_reading(now), now)
        self.energy_monitor.note(now, outdoor_temp=outdoor, gas_total=gas_total)

    def energy_snapshot(self) -> dict[str, Any]:
        """Current gas and degree-day readings, for the sensor platform."""
        now = self._now()
        snapshot = self.energy_monitor.snapshot(now)
        if self.gas_meter_entity and self.gas_meter_entity != self._gas_total_entity:
            snapshot["gas_today"] = self.daily_gas_value(now)
            if not self.gas_total_entity:
                snapshot["gas_this_month"] = snapshot["gas_per_degree_day"] = None
        return snapshot

    def daily_gas_value(self, now: datetime) -> float | None:
        """Don't mix today's reading with history after a helper has been rebound."""
        if not self.gas_total_entity or not self.gas_meter_entity:
            return None
        return daily_value(self.hass.states.get(self.gas_meter_entity), now)

    @property
    def gas_meter_available(self) -> bool:
        """Whether the configured meter can currently be read.

        Published on the entities as an attribute so a genuinely missing or
        renamed meter is diagnosable rather than merely silent. The readings go
        ``unknown`` either way, which on its own cannot distinguish "no gas used
        yet" from "the sensor is gone".
        """
        if not self.gas_meter_entity:
            return False
        if self.gas_meter_entity != self.gas_total_entity:
            return self.daily_gas_value(self._now()) is not None
        state = self.hass.states.get(self.gas_meter_entity)
        return state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)

    def _restore_energy(self, data: Any) -> None:
        """Restore the accumulator, tolerating anything the store hands back."""
        self.energy_monitor.restore(data if isinstance(data, dict) else None)

    @property
    def cycling_quality(self) -> str:
        """Combustion quality grade over the diagnostics window."""
        burner_snapshot = self.diagnostics_snapshot.get("burner") or {}
        return str(burner_snapshot.get("cycling_quality", QUALITY_UNKNOWN))

    @property
    def cycling_quality_reason(self) -> str:
        burner_snapshot = self.diagnostics_snapshot.get("burner") or {}
        return str(burner_snapshot.get("cycling_quality_reason", ""))

    @property
    def unexplained_burns(self) -> int:
        """Ignitions in the last 24 h with no zone demanding heat."""
        burner_snapshot = self.diagnostics_snapshot.get("burner") or {}
        return int(burner_snapshot.get("unexplained_burns_24h", 0))

    def comfort_for(self, zone_id: str) -> ComfortVerdict | None:
        return self.comfort.get(zone_id)

    def _update_burner_diagnostics(self, now: datetime) -> dict[str, Any]:
        """Feed the burner statistics and return this cycle's fresh snapshot.

        A dedicated burner-state sensor (the Rinnai integration exposes one per
        circuit) is preferred over the boiler's own ``hvac_action``, because it
        lets heating burns be told apart from domestic-hot-water burns.
        """
        source: str | None = None
        if self.burner_entity:
            state = self.hass.states.get(self.burner_entity)
            source = state.state if state is not None else None
        elif self.boiler_entity:
            source = self.adapter.snapshot(self.boiler_entity).hvac_action

        # The burner correlation needs to know whether *we* were asking for
        # heat, so it must be told before the state is fed in - otherwise a
        # demand-less ignition would be attributed to a live demand.
        self.burner.note_demand(now, self.active_zone_count > 0)
        self.burner.note_state(source, now)
        burner_snapshot = self.burner.snapshot(now)
        # Publish the fresh burner block before V0.3 probes run so ignition /
        # flame-off transitions are visible on the *same* cycle, never one cycle late.
        burning = burner_snapshot["burning"]
        if burner_snapshot["state_known"]:
            evidence = {}
            if self.advisor and (burning or self._previous_burning):
                try:
                    evidence = self.advisor.heating_evidence(now, burner_snapshot)
                except Exception:
                    _LOGGER.exception("Could not verify heating interval for display")
                if burning:
                    burner_snapshot.update(evidence)
            # Reconnecting after an expired interval does not prove an edge.
            edge = "last_started_at" if burning else "last_ended_at"
            if (
                self._previous_burning is not None
                and self._previous_burning != burning
                and burner_snapshot[edge] == now.isoformat()
            ):
                kind = burner_snapshot["kind" if burning else "last_duration_kind"]
                label = {"heating": "采暖", "dhw": "生活热水"}.get(kind, "未分类")
                duration = None if burning else burner_snapshot["last_duration"]
                summary = f"{label}点火" if burning else f"{label}熄火"
                if duration is not None:
                    summary += f" · 燃烧 {duration:.0f} 秒"
                self._record_event(
                    now,
                    "burner",
                    summary,
                    {"burning": burning, "kind": kind, "duration": duration, **evidence},
                )
            self._previous_burning = burning
        self.diagnostics_snapshot["burner"] = burner_snapshot
        return burner_snapshot

    def _async_update_diagnostics(
        self, now: datetime, burner_snapshot: dict[str, Any] | None = None
    ) -> None:
        """Feed burner, V0.2 comfort/combination, V0.3 probe and V0.5 energy diagnostics."""
        if burner_snapshot is None:
            burner_snapshot = self._update_burner_diagnostics(now)
        self._async_update_v02_diagnostics(now)

        self.diagnostics_snapshot = {
            "burner": burner_snapshot,
            "heat_state": self.heat_state,
            "heat_decision": self.heat_decision.decision if self.heat_decision else None,
            "active_zones": self.active_zone_count,
            "unknown_zones": self.unknown_zone_count,
            "control_mode": self.control_mode,
            "zones": {
                zid: {
                    "effective_setpoint": zone.effective_setpoint,
                    "actual_setpoint": zone.actual_setpoint,
                    "current_temperature": zone.current_temperature,
                    "source": self.zone_decisions[zid].source
                    if zid in self.zone_decisions
                    else None,
                    "reason_codes": list(zone.reason_codes),
                    "feedback_quality": zone.feedback_quality,
                    "manual_override": zone.manual_override is not None,
                }
                for zid, zone in self.zones.items()
            },
        }

    # ------------------------------------------------------------------
    # Demand detection
    # ------------------------------------------------------------------
    @staticmethod
    def _is_heating_burn(snapshot: dict[str, Any]) -> bool:
        """Unknown or hot-water combustion must not qualify a heating sample."""
        return bool(
            snapshot.get("state_known")
            and snapshot.get("burning")
            and snapshot.get("kind") == KIND_HEATING
        )

    @staticmethod
    def _zone_demands_heat(zone: ZoneState) -> bool:
        """``heat`` mode is *not* demand; only a real heating action is."""
        return zone_request(zone) is True

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    async def _async_restore_state(self) -> None:
        data = await self.store.async_load()
        if self.store.load_failed is True or "heating_switches" in data:
            self._heating.restore(data.get("heating_switches"))
        if not data:
            return
        stored_zones = data.get("zones") or {}
        self.companion.engine.restore(data.get("companion"), self._now())
        for zone_id, payload in stored_zones.items():
            zone = self.zones.get(zone_id)
            if zone is None or payload.get("entity_id", zone.entity_id) != zone.entity_id:
                continue
            override = payload.get("manual_override")
            if override:
                from .models import ManualOverride

                restored = ManualOverride.from_dict(override)
                # A fixed-duration override keeps its absolute expiry, so a
                # restart recomputes the remaining time instead of extending it.
                if restored.is_active(self._now()):
                    zone.manual_override = restored
                    # The constructor saw a live snapshot, not a previous
                    # reading. Compare it with the restored target in sync,
                    # just as we do when KNX reports after startup.
                    zone.actual_setpoint = None
                    self._previous_overrides[zone_id] = restored.value
            confirmed = payload.get("last_confirmed_write")
            if confirmed:
                from .models import ConfirmedWrite

                zone.last_confirmed_write = ConfirmedWrite.from_dict(confirmed)
            external = payload.get("last_external_change")
            if external:
                zone.last_external_change = datetime.fromisoformat(external)
            engine = self.companion.engine
            session_id = (
                engine.request_id
                if (engine.zone_id, engine.entity_id) == (zone_id, zone.entity_id)
                else None
            )
            self.zone_coordinator.restore_commands(zone, payload, self._now(), session_id)

        self.aux_controller.restore(self.aux_state, data.get("aux_load"), self._now())
        self.zone_coordinator.restore(data.get("zone_coordinator"))
        changed = self._changed_sources(data.get("sources"))
        if self.daytime and "outdoor" not in changed:
            self.daytime.restore(data.get("daytime"))
        if "boiler" not in changed:
            self.state_machine.restore(data.get("heat_source"))
        if "restart_heat_at" in data:
            await self._async_consume_restart(data)
        if not changed.intersection({"boiler", "outdoor", "burner", "circuit"}):
            self.weather.restore(data.get("weather"))
        if not changed.intersection({"boiler", "burner", "circuit"}):
            self.burner.restore(data.get("burner"))
        # V0.2 diagnostics. Restoring them matters practically: a restart would
        # otherwise reset the burner history and make the system look like it
        # had just been commissioned, hiding exactly the cycling problems the
        # diagnostics exist to surface.
        self.combinations_tracker.restore(data.get("combinations"))
        self.comfort_analyser.restore(data.get("comfort"))
        if data.get("comfort") or data.get("combinations"):
            self._restore_stat_sources(data.get("stat_sources"))
        if not changed.intersection({"supply", "return"}):
            self.probe_monitor.restore(data.get("probes"))
        if not changed.difference({"outdoor"}):
            self.delta_t_engine.restore(data.get("delta_t"))
        # V0.5 metering. A restart a few times a day is normal, and losing the
        # day's progress each time would make the daily figure depend on uptime
        # rather than on the boiler.
        self._restore_energy(data.get("energy"))
        _LOGGER.info("Restored ClimatePilot state for %d zones", len(stored_zones))

    async def _async_consume_restart(self, data: dict[str, Any]) -> None:
        """Accept a healthy handoff once. Boiler discovery can later be slower than KNX."""
        at = data.pop("restart_heat_at")
        await self.store.async_save(data)
        # Store logs I/O failures without raising. Do not extend the exception on reload.
        saved = await self.store.async_load()
        if "restart_heat_at" in saved or saved.get("heat_source") != data.get("heat_source"):
            _LOGGER.error("Could not consume restart marker, keeping normal fault protection")
            return
        sources = data.get("sources")
        stats = data.get("stat_sources")
        now = self._now().timestamp()
        if (
            type(at) in (int, float)
            and now - RESTART_WINDOW <= at <= now
            and self._can_keep_heat()
            and self.heat_state == FSM_HEATING
            and self.boiler_entity
            and isinstance(sources, dict)
            and sources.get("boiler") == self.boiler_entity
            and isinstance(stats, dict)
            and stats.get("bindings") == self.room_bindings()
        ):
            self._restart_waiting = dict.fromkeys(self.zones)

    def _async_schedule_save(self) -> None:
        if self._save_debouncer is not None:
            self._save_debouncer.async_schedule_call()

    async def async_flush_for_reload(self) -> bool:
        """Never hand off a stale heat request when unload cancels a delayed save."""
        await self._async_save_state()
        # Periodic saves intentionally log storage failures without raising.
        # A configuration reload must not restore an earlier request instead.
        saved = await self.store.async_load()
        return (
            saved.get("heat_source") == self.state_machine.snapshot()
            and saved.get("heating_switches") == self._heating.snapshot()
            and saved.get("companion", {}) == self.companion.engine.dump()
            and all(
                saved.get("zones", {}).get(key, {}).get("trial_command")
                == (zone.trial_command.to_dict() if zone.trial_command else None)
                for key, zone in self.zones.items()
            )
        )

    async def _async_save_state(self) -> None:
        await self.store.async_save(self._state_payload())

    def _state_payload(self) -> dict[str, Any]:
        now = self._now()
        payload = {
            "zones": {zid: zone.to_dict() for zid, zone in self.zones.items()},
            "aux_load": self.aux_state.to_dict(),
            "zone_coordinator": self.zone_coordinator.snapshot(),
            "sources": self._sources(),
            "heat_source": self.state_machine.snapshot(),
            "heating_switches": self._heating.snapshot(),
            "weather": self.weather.snapshot(),
            "burner": self.burner.snapshot(now),
            "stat_sources": self._stat_sources(),
            "combinations": self.combinations_tracker.snapshot(),
            "comfort": self.comfort_analyser.snapshot(),
            "probes": self.probe_monitor.snapshot(),
            "delta_t": self.delta_t_engine.snapshot(),
            "energy": self.energy_monitor.snapshot_persist(),
            "control_mode": self.control_mode,
        }
        if self.daytime:
            payload["daytime"] = self.daytime.dump()
        if companion := self.companion.engine.dump():
            payload["companion"] = companion
        if self._preserve_heat_at_shutdown():
            payload["restart_heat_at"] = (self._restart_shutdown_at or now).timestamp()
        return payload

    # ------------------------------------------------------------------
    # Commands used by entities and services
    # ------------------------------------------------------------------
    @property
    def heating_controls(self) -> dict[str, Any]:
        return self._heating.status()

    async def async_set_heating(
        self, *, on: bool, zone_id: str | None, revision: str
    ) -> dict[str, Any]:
        async with self.cycle_lock:
            if self._unloaded or not self._loaded:
                raise HomeAssistantError("采暖系统正在加载 · 请稍后重试")
            await self._heating.async_command(on, zone_id, revision)
            data = await self._async_run_cycle(panel_command=True)
            self.async_set_updated_data(data)
            return self.heating_controls

    def _set_control_mode(self, mode: str) -> None:
        self.control_mode = mode
        self._record_control_mode(self._now())
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_CONTROL_MODE: mode}
        )

    async def async_set_control_mode(self, mode: str) -> None:
        async with self.cycle_lock:
            if self._unloaded or (self._heating.pending and mode != CONTROL_MODE_PAUSED):
                raise HomeAssistantError("采暖开关操作尚未完成 · 请稍后重试")
            if mode == CONTROL_MODE_PAUSED:
                self._heating.cancel_start()
            self._set_control_mode(mode)
        await self.async_request_refresh()

    async def async_resume_auto(self, zone_id: str | None = None) -> None:
        now = self._now()
        targets = (
            [self.zones[zone_id]]
            if zone_id and zone_id in self.zones
            else list(self.zones.values())
        )
        for zone in targets:
            self.arbiter.resume_auto(zone, now)
        self._record_overrides(now, resumed=True)
        await self.async_request_refresh()
        await self._async_save_state()

    async def async_set_zone_mode(self, zone_id: str, mode: str) -> None:
        zone = self.zones.get(zone_id)
        if zone is None:
            return
        if mode != "manual":
            now = self._now()
            self.arbiter.resume_auto(zone, now)
            self._record_overrides(now, resumed=True)
        zone.mode = mode
        await self.async_request_refresh()

    def _release_auxiliary(self, zone: ZoneState) -> None:
        self.aux_state.zone_switch_at.pop(zone.zone_id, None)
        zone.auto_adjustments.pop("aux_load", None)
        self.aux_state.active = any(v is not None for v in self.aux_state.zone_switch_at.values())

    async def async_set_zone_aux_load(self, zone_id: str, enabled: bool) -> None:
        """Enable/disable a zone as the auxiliary heat load.

        Switching this off immediately releases the auxiliary slot so the room
        returns to its own target (design doc 5.3, 13.8).
        """
        zone = self.zones.get(zone_id)
        if zone is None:
            return
        zone.aux_load_enabled = enabled
        if not enabled:
            self._release_auxiliary(zone)
        await self.async_request_refresh()

    async def async_reconfigure(self) -> None:
        """Rebuild runtime state after the options were changed.

        The arbitration state (manual overrides, pending commands, burner
        history) is deliberately preserved: reloading options must not silently
        discard a user's override (design doc 4.3, 11).
        """
        options: dict[str, Any] = {**self.entry.data, **self.entry.options}
        previous_sources = self._sources()
        previous_daytime = self.daytime.dump() if self.daytime else None
        previous_companion = self.companion.engine.dump()
        self.companion.stop()
        if self.daytime and (fetch := self.daytime.stop()):
            await asyncio.gather(fetch, return_exceptions=True)
        if self.advisor:
            writer = self.advisor.stop()
            self.advisor = None
            if writer:
                await writer
        self.advisor_revision = uuid.uuid4().hex
        self.timeline.clear()
        previous_stats = self._stat_sources()
        self._restart_waiting.clear()
        self.system_name = options.get(CONF_SYSTEM_NAME) or self.system_name
        self.name = self.system_name
        self.boiler_entity = options.get(CONF_BOILER_ENTITY)
        self.outdoor_entity = options.get(CONF_OUTDOOR_TEMP_ENTITY)
        self.burner_entity = options.get(CONF_BURNER_STATE_ENTITY)
        self.return_probe_entity = options.get(CONF_RETURN_TEMP_ENTITY)
        self.supply_probe_entity = options.get(CONF_SUPPLY_PROBE_ENTITY)
        self.gas_meter_entity = options.get(CONF_GAS_METER_ENTITY) or None
        self._gas_total_entity = cumulative_source(self.hass, self.gas_meter_entity)
        self.control_mode = options.get(CONF_CONTROL_MODE, self.control_mode)
        previous_weather = self.weather.snapshot()
        self.weather = self._build_weather(options)
        self.burner_circuit = options.get(CONF_BURNER_CIRCUIT, CIRCUIT_HEATING)
        changed = self._changed_sources(previous_sources)
        if not changed.intersection({"boiler", "outdoor", "burner", "circuit"}):
            self.weather.restore(previous_weather)
        else:
            self.compensation = None
            self.feedback_blocked_reason = None
        if changed.intersection({"boiler", "burner", "circuit"}):
            self.burner = self._build_burner(options)
            self._previous_burning = None
            self.diagnostics_snapshot.pop("burner", None)
        if changed.intersection({"supply", "return"}):
            self.probe_monitor.restore(None)
        if changed.difference({"outdoor"}):
            self.delta_t_engine.restore(None)

        previous_energy = self.energy_monitor.snapshot_persist()
        outdoor_stale_seconds = (
            float(options.get(CONF_OUTDOOR_STALE_MINUTES, DEFAULT_WEATHER_STALE_AFTER)) * 60.0
        )
        self.energy_monitor = EnergyMonitor(
            base_c=float(options.get(CONF_DEGREE_DAY_BASE_C, DEFAULT_DEGREE_DAY_BASE_C)),
            meter_entity=self._gas_total_entity,
            outdoor_entity=self.outdoor_entity,
            max_gap_seconds=max(self._audit_interval * 2.0, outdoor_stale_seconds),
        )
        self.energy_monitor.restore(previous_energy)

        # A new boiler must never inherit ownership of the old request.
        previous_fsm = self.state_machine
        self.state_machine = HeatSourceStateMachine(
            HeatSourceConfig.from_dict(options.get(CONF_HEAT_SOURCE)),
            capabilities=self._build_capabilities(options),
        )
        if "boiler" not in changed:
            self.state_machine.restore(previous_fsm.snapshot())
        else:
            self.last_commanded_supply = self.last_commanded_supply_at = None
            self.supply_readback_mismatch = False
            self._supply_status = self._start_failure = None
            self._rinnai_start = self._startup_supply_hold = None

        # Rebuild zones, carrying over the arbitration state of zones whose
        # thermostat did not change. ``previous`` must be a copy: ``_build_zones``
        # clears ``self.zones`` in place, so holding the dict itself would leave
        # nothing to carry across and silently drop every manual override.
        previous = dict(self.zones)
        self._build_zones(options)
        self.companion = CompanionRuntime(self, options)
        self.companion.engine.restore(previous_companion, self._now())
        if self.daytime and "outdoor" not in changed:
            self.daytime.restore(previous_daytime)
        self._restore_stat_sources(previous_stats)
        for zone_id, zone in self.zones.items():
            old = previous.get(zone_id)
            if old is None or old.entity_id != zone.entity_id:
                self._zone_slot_keys[zone_id] = None
                continue
            zone.manual_override = old.manual_override
            zone.pending_command = old.pending_command
            zone.last_command = old.last_command
            zone.trial_command = old.trial_command
            zone.last_confirmed_write = old.last_confirmed_write
            zone.last_external_change = old.last_external_change
            zone.last_write_at = old.last_write_at
            zone.actual_setpoint = old.actual_setpoint

        if self._listeners_active:
            self._start_advisor()
            self.companion.start()
            self._watch_daylight()
        await self.async_request_refresh()

    async def async_set_zone_fixed_target(self, zone_id: str, mode: str, value: float) -> None:
        self.zone_modes_fixed.setdefault(zone_id, {})[mode] = value
        await self.async_request_refresh()

    async def async_set_system_target_temperature(
        self, temperature: float, *, source_entity: str | None = None
    ) -> None:
        """Use the room arbitration path, respecting every existing manual hold."""
        if not self.writes_enabled:
            _LOGGER.warning(
                "System target refused: mode=%s, grace_elapsed=%s",
                self.control_mode,
                self._grace_elapsed,
            )
            return
        now = self._now()
        targets = {}
        for zone in self.zones.values():
            if zone.manual_override is not None:
                continue
            clamped = max(zone.min_temp, min(temperature, zone.max_temp))
            self.arbiter.note_external_change(
                zone,
                clamped,
                now,
                policy=zone.override_policy,
                source_entity=source_entity,
                duration=timedelta(minutes=zone.override_minutes)
                if zone.override_minutes
                else None,
            )
            targets[zone.zone_id] = clamped
        if targets:
            self._record_overrides(now)
            self._record_event(
                now,
                "system_target",
                f"全屋目标 {temperature:.1f}℃ · 已应用到 {len(targets)} 个房间",
                {"targets": targets},
            )
        await self.async_request_refresh()

    async def async_set_supply_temperature(self, temperature: float) -> None:
        """Explicit supply-temperature request from the number entity/service."""
        async with self.cycle_lock:
            if not self._unloaded:
                await self._set_manual_supply(temperature)

    async def _set_manual_supply(self, temperature: float) -> None:
        now = self._now()
        snapshot = self._refresh_boiler(now)
        caps = self.state_machine.capabilities
        if caps is None or snapshot is None:
            _LOGGER.warning("No heat source configured; supply request ignored")
            return
        if snapshot.state == HVAC_MODE_OFF and self._is_rinnai(caps.entity_id):
            raise HomeAssistantError("林内锅炉采暖未开启 · 无法设置供水温度")
        if not self.heat_source_enabled or not self.state_machine.can_write_supply:
            _LOGGER.warning(
                "Supply temperature write refused: control_mode=%s, grace_elapsed=%s, "
                "semantics_verified=%s, heat_state=%s",
                self.control_mode,
                self._grace_elapsed,
                caps.semantics_verified,
                self.heat_state,
            )
            return
        if (
            not snapshot.exists
            or snapshot.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            or caps.min_temp is None
            or caps.max_temp is None
            or caps.target_step <= 0
        ):
            _LOGGER.warning("Supply write refused: incomplete device capabilities")
            return
        curve = self.weather.curve
        target = snap_supply(
            temperature,
            max(curve.supply_min, caps.min_temp),
            min(curve.supply_max, caps.max_temp),
            caps.target_step,
            origin=caps.min_temp,
        )
        if target is None:
            _LOGGER.warning("Supply write refused: no legal setpoint")
            return
        if self.supply_readback_pending and self.last_commanded_supply == target:
            return
        previous = self.supply_temperature_reading()
        if await self.adapter.async_set_supply_temperature(caps.entity_id, target):
            self._rinnai_start = None
            self._note_supply_write(now, previous, target)
            self._schedule_next_wakeup(now)
            self._supply_status = f"手动下发 {target:.1f}℃ · 等待回读"
            self.async_update_listeners()

    async def async_reassess(self) -> None:
        await self.async_request_refresh()

    # ------------------------------------------------------------------
    # Diagnostics for the binary sensors
    # ------------------------------------------------------------------
    @property
    def short_cycle_alert(self) -> bool:
        snap = self.diagnostics_snapshot.get("burner") or {}
        return bool(snap.get("short_cycle_alert"))

    @property
    def degraded(self) -> bool:
        return self.heat_state == FSM_DEGRADED or self.unknown_zone_count > 0

    def reason_codes_for(self, zone_id: str) -> list[str]:
        decision = self.zone_decisions.get(zone_id)
        return list(decision.reason_codes) if decision else []

    def supply_temperature_reading(self) -> float | None:
        if not self.boiler_entity:
            return None
        snapshot = self.adapter.snapshot(self.boiler_entity)
        return snapshot.temperature


# Re-exported for the platform layer and the full integration test suite.
__all__ = [
    "FSM_STATES",
    "REASON_CONTROL_PAUSED",
    "REASON_DEGRADED",
    "REASON_ENTITY_UNAVAILABLE",
    "REASON_OBSERVE_MODE",
    "REASON_RECOVERY_GRACE",
    "ClimatePilotCoordinator",
]
