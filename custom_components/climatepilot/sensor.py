"""Sensor platform for ClimatePilot.

Every entity reads the coordinator's public surface only (``docs/INTERFACES.md``
section 2.8) and carries a ``translation_key`` that exists in ``strings.json``
under ``entity.sensor``.  Names are never hardcoded so the frontend stays
localisable.

Several sensors publish raw engine constants which ``strings.json`` translates:
``heating_state`` (``FSM_*``), ``setpoint_source`` (``SOURCE_*``) and the V0.2
trio ``comfort_verdict`` (``COMFORT_*``), ``comfort_advice`` (``ADVICE_*``) and
``cycling_quality`` (``QUALITY_*``).  All of them fall back to ``unknown``
instead of inventing a state when an engine has not produced a decision yet, and
every value that could be misread as "zero" is reported as ``None`` rather than
a fabricated number (design doc 6.1, 11).

Shared sensors publish aggregate combinations and room-local comfort evidence.
Named groupings and cross-room inferences require a separate permission check.

V0.3 adds six system-level sensors for the optional external pipe probes: the
return temperature and ΔT readings, plus four diagnostic verdicts
(``delta_t_quality``, ``condensing_regime``, ``hydraulic_verdict``,
``curve_calibration_advice``). They are strictly observation-only - a failed
probe never influences a write - and they publish ``None`` rather than a
substituted value whenever a probe is absent or untrustworthy.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import islice
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change
from homeassistant.util import dt as dt_util

from .advisor_api import public_heating_controls
from .base import (
    ClimatePilotDiagnosticEntity,
    ClimatePilotEntity,
    ClimatePilotZoneEntity,
)
from .const import (
    ADVICE_CHECK_HYDRAULICS,
    ADVICE_CHECK_ROOM_TEMPERATURE,
    ADVICE_NONE,
    ADVICE_RAISE_SUPPLY,
    CALIBRATION_INSUFFICIENT_DATA,
    CALIBRATION_LOWER_CURVE,
    CALIBRATION_NONE,
    CALIBRATION_RAISE_CURVE,
    COMBINATION_NONE,
    COMFORT_OK,
    COMFORT_OVERHEATING,
    COMFORT_UNDERHEATING,
    COMFORT_UNKNOWN,
    CONDENSING_LIKELY,
    CONDENSING_UNKNOWN,
    CONDENSING_UNLIKELY,
    DEFAULT_COMBINATION_WINDOW,
    DOMAIN,
    ENERGY_UNIT_DEGREE_DAYS,
    ENERGY_UNIT_GAS,
    ENERGY_UNIT_GAS_PER_DEGREE_DAY,
    FEEDBACK_VALID,
    FSM_STATES,
    HYDRAULIC_HIGH_FLOW,
    HYDRAULIC_LOW_FLOW,
    HYDRAULIC_OK,
    HYDRAULIC_UNBALANCED,
    HYDRAULIC_UNKNOWN,
    PROBE_QUALITIES,
    QUALITY_FAIR,
    QUALITY_GOOD,
    QUALITY_POOR,
    QUALITY_UNKNOWN,
    SOURCE_AUX_LOAD,
    SOURCE_COLD_ADJUSTMENT,
    SOURCE_COMPANION,
    SOURCE_DAYTIME,
    SOURCE_FALLBACK,
    SOURCE_FIXED_MODE,
    SOURCE_MANUAL,
    SOURCE_SCHEDULE,
)
from .zone_coordinator import zone_request

if TYPE_CHECKING:  # pragma: no cover - typing only
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import ClimatePilotCoordinator
    from .models import WeatherCurve

#: Order mirrors the ``state`` translations in ``strings.json``.
SETPOINT_SOURCES: list[str] = [
    SOURCE_MANUAL,
    SOURCE_FIXED_MODE,
    SOURCE_SCHEDULE,
    SOURCE_COLD_ADJUSTMENT,
    SOURCE_DAYTIME,
    SOURCE_COMPANION,
    SOURCE_AUX_LOAD,
    SOURCE_FALLBACK,
]

#: Order mirrors the ``state`` translations in ``strings.json`` for the V0.2
#: enum sensors.  Publishing a value outside its list would make Home Assistant
#: raise instead of render, so every ``native_value`` below checks membership.
COMFORT_VERDICTS: list[str] = [
    COMFORT_OK,
    COMFORT_OVERHEATING,
    COMFORT_UNDERHEATING,
    COMFORT_UNKNOWN,
]

COMFORT_ADVICE: list[str] = [
    ADVICE_CHECK_ROOM_TEMPERATURE,
    ADVICE_RAISE_SUPPLY,
    ADVICE_CHECK_HYDRAULICS,
    ADVICE_NONE,
]

COMBINATION_CLASSES: list[str] = ["single", "multi", COMBINATION_NONE, "unknown"]

CYCLING_QUALITIES: list[str] = [
    QUALITY_GOOD,
    QUALITY_FAIR,
    QUALITY_POOR,
    QUALITY_UNKNOWN,
]

#: V0.3 probe/delta-T verdict vocabularies (docs/INTERFACES_V0.3.md section 3).
#: ``PROBE_QUALITIES`` is imported rather than restated: the engine owns the
#: severity order and duplicating it here would let the two drift apart.
CONDENSING_REGIMES: list[str] = [
    CONDENSING_LIKELY,
    CONDENSING_UNLIKELY,
    CONDENSING_UNKNOWN,
]

HYDRAULIC_VERDICTS: list[str] = [
    HYDRAULIC_OK,
    HYDRAULIC_LOW_FLOW,
    HYDRAULIC_HIGH_FLOW,
    HYDRAULIC_UNBALANCED,
    HYDRAULIC_UNKNOWN,
]

CALIBRATION_ADVICE: list[str] = [
    CALIBRATION_NONE,
    CALIBRATION_RAISE_CURVE,
    CALIBRATION_LOWER_CURVE,
    CALIBRATION_INSUFFICIENT_DATA,
]


def _burner_snapshot(coordinator: ClimatePilotCoordinator) -> dict[str, Any]:
    """Return the burner diagnostics block, or an empty mapping.

    The block only exists after the first evaluation cycle, so every consumer
    must tolerate its absence instead of assuming "no burns".
    """
    snapshot = coordinator.diagnostics_snapshot or {}
    burner = snapshot.get("burner")
    return burner if isinstance(burner, dict) else {}


def _burner_quality_is_valid(coordinator: ClimatePilotCoordinator) -> bool:
    """Whether the burner reading is trustworthy (design doc 8)."""
    return _burner_snapshot(coordinator).get("quality") == FEEDBACK_VALID


class _SystemDiagnosticSensor(ClimatePilotDiagnosticEntity, SensorEntity):
    """Diagnostic sensor attached to the system device."""


# ---------------------------------------------------------------------------
# System level
# ---------------------------------------------------------------------------


class HeatingStateSensor(ClimatePilotEntity, SensorEntity):
    """Heat-source FSM state (``OBSERVE``/``IDLE``/.../``DEGRADED``)."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = FSM_STATES

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "heating_state")
        self._attr_translation_key = "heating_state"

    @property
    def native_value(self) -> str | None:
        state = self.coordinator.heat_state
        # Never publish a value the enum translation cannot render.
        return state if state in FSM_STATES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self.coordinator.diagnostics_snapshot or {}
        attributes: dict[str, Any] = {
            "summary": self.coordinator.public_heat_summary,
            "heating_controls": public_heating_controls(self.coordinator.heating_controls),
            "advisor_revision": getattr(self.coordinator, "advisor_revision", None),
            "supply_summary": self.coordinator.supply_summary,
            "recent_events": list(islice(reversed(self.coordinator.public_timeline), 15)),
            "active_zones": snapshot.get("active_zones"),
            "unknown_zones": snapshot.get("unknown_zones"),
            "control_mode": snapshot.get("control_mode"),
        }
        if self.coordinator.heating_reminder is not None:
            attributes["heating_reminder"] = self.coordinator.heating_reminder
        decision = self.coordinator.heat_decision
        if decision is not None:
            attributes["decision"] = decision.decision
            attributes["target_mode"] = decision.target_mode
            attributes["target_supply"] = decision.target_supply
            attributes["reason_codes"] = list(decision.reason_codes)
        return attributes


class ActiveZonesSensor(ClimatePilotEntity, SensorEntity):
    """Number of zones with a *real* heating demand (design doc 6.1)."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "active_zones")
        self._attr_translation_key = "active_zones"

    @property
    def native_value(self) -> int | None:
        """Zones asking for heat.

        Read from the diagnostics snapshot so the number always describes the
        same evaluation cycle as the rest of the panel.  ``None`` before the
        first cycle: unknown is not zero.
        """
        value = (self.coordinator.diagnostics_snapshot or {}).get("active_zones")
        return int(value) if isinstance(value, int) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self.coordinator.diagnostics_snapshot or {}
        return {
            "unknown_zones": snapshot.get("unknown_zones"),
            "zone_count": len(self.coordinator.zones),
        }


def _weather_curve(
    curve: WeatherCurve, night: bool, trim: float, outdoor: float | None
) -> dict[str, Any]:
    """Publish the exact clipped line using only its anchors and bends."""
    # Move both anchors by the same trim before applying the curve limits.
    adjusted = replace(
        curve, supply_design=curve.supply_design + trim, supply_eco=curve.supply_eco + trim
    )
    anchors = {curve.outdoor_design, curve.outdoor_stop}
    if outdoor is not None:
        anchors.add(outdoor)
    low, high = min(-20.0, *anchors), max(30.0, *anchors)
    anchors.update((low, high))
    slope = adjusted.slope()
    if slope:
        design = adjusted.supply_design + (adjusted.night_offset if night else 0.0)
        for limit in (curve.supply_min, curve.supply_max):
            bend = curve.outdoor_design + (limit - design) / slope
            if low < bend < high:
                anchors.add(bend)
    points = [[x, adjusted.supply_for(x, night=night)] for x in sorted(anchors)]
    return {**curve.to_dict(), "night": night, "points": points}


class SuggestedSupplyTempSensor(_SystemDiagnosticSensor):
    """Weather-compensation result (design doc 7)."""

    _unrecorded_attributes = frozenset({"weather_curve"})
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "suggested_supply_temp")
        self._attr_translation_key = "suggested_supply_temp"

    @property
    def native_value(self) -> float | None:
        compensation = self.coordinator.compensation
        # No evaluation yet, or a stale reading kept the last safe value.
        return None if compensation is None else compensation.suggested

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        compensation = self.coordinator.compensation
        weather = self.coordinator.weather
        trim = compensation.feedback_trim if compensation else weather.feedback_trim
        caps = self.coordinator.state_machine.capabilities
        attributes = {
            "device_min": caps.min_temp if caps else None,
            "device_max": caps.max_temp if caps else None,
            "device_step": caps.target_step if caps else None,
            "supply_readback_pending": self.coordinator.supply_readback_pending,
            "supply_readback_mismatch": self.coordinator.supply_readback_mismatch,
            "last_commanded_supply": self.coordinator.last_commanded_supply,
            "feedback_blocked_reason": self.coordinator.feedback_blocked_reason,
            "summary": self.coordinator.supply_summary,
            "base_suggested": compensation.base_suggested if compensation else None,
            "feedback_trim": trim,
            "feedback_enabled": weather.feedback_enabled,
            "night_offset": weather.curve.night_offset,
            "weather_curve": _weather_curve(
                weather.curve,
                self.coordinator.weather_night,
                trim,
                compensation.outdoor if compensation else None,
            ),
            "evaluated": compensation is not None,
        }
        if compensation is None:
            return attributes
        return {
            **attributes,
            "outdoor": compensation.outdoor,
            "effective_min": compensation.effective_min,
            "effective_max": compensation.effective_max,
            "executable_suggested": compensation.executable_suggested,
            "at_floor": compensation.at_floor,
            "at_ceiling": compensation.at_ceiling,
            "quality": compensation.quality,
            "should_apply": compensation.should_apply,
            "reason_codes": list(compensation.reason_codes),
            "last_applied": weather.last_applied,
        }


class OutdoorTemperatureSensor(_SystemDiagnosticSensor):
    """Outdoor reading the compensation used."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "outdoor_temperature")
        self._attr_translation_key = "outdoor_temperature"

    @property
    def native_value(self) -> float | None:
        compensation = self.coordinator.compensation
        return None if compensation is None else compensation.outdoor

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        compensation = self.coordinator.compensation
        return {"quality": None if compensation is None else compensation.quality}


class SupplyTemperatureSensor(_SystemDiagnosticSensor):
    """Supply-temperature value reported by the heat source."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "supply_temperature")
        self._attr_translation_key = "supply_temperature"

    @property
    def native_value(self) -> float | None:
        return self.coordinator.supply_temperature_reading()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        compensation = self.coordinator.compensation
        return {
            "target": None if compensation is None else compensation.suggested,
            "last_applied": self.coordinator.weather.last_applied,
        }


class BurnerStarts24hSensor(_SystemDiagnosticSensor):
    """Burner starts within the trailing 24 hours."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "burner_starts_24h")
        self._attr_translation_key = "burner_starts_24h"

    @property
    def native_value(self) -> int | None:
        value = _burner_snapshot(self.coordinator).get("starts_24h")
        return int(value) if isinstance(value, int) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose whether domestic hot water is mixed into the count.

        Design doc 8: when the device only reports a generic flame state the
        statistics must be labelled "total burns, may include DHW" so a shower
        is never mistaken for floor-heating short cycling.
        """
        burner = _burner_snapshot(self.coordinator)
        return {
            "includes_dhw": burner.get("includes_dhw"),
            "starts_1h": burner.get("starts_1h"),
            "starts_total": burner.get("starts_total"),
            "heating_starts_24h": burner.get("heating_starts_24h"),
            "dhw_starts_24h": burner.get("dhw_starts_24h"),
            "burns_24h": burner.get("burns_24h"),
            "quality": burner.get("quality"),
        }


class LastBurnDurationSensor(_SystemDiagnosticSensor):
    """Duration of the most recent burn, in seconds."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "last_burn_duration")
        self._attr_translation_key = "last_burn_duration"

    @property
    def native_value(self) -> float | None:
        value = _burner_snapshot(self.coordinator).get("last_duration")
        return None if value is None else float(value)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        burner = _burner_snapshot(self.coordinator)
        return {
            "kind": burner.get("kind"),
            "includes_dhw": burner.get("includes_dhw"),
            "burning": burner.get("burning"),
            "quality": burner.get("quality"),
            "current_duration": burner.get("current_duration"),
            "heating_started_at": burner.get("heating_started_at"),
            "heating_valid_until": burner.get("heating_valid_until"),
            "runtime_24h": burner.get("runtime_24h"),
            "short_cycles_24h": burner.get("short_cycles_24h"),
        }


# ---------------------------------------------------------------------------
# System level - V0.2 demand combinations and combustion quality
# ---------------------------------------------------------------------------


def _current_combination(coordinator: ClimatePilotCoordinator) -> str:
    """Classify current requests independently of the historical demand list."""
    requests = [zone_request(zone) for zone in coordinator.zones.values()]
    active = requests.count(True)
    if active >= 2:
        return "multi"
    if not requests or None in requests:
        return "unknown"
    return "single" if active else COMBINATION_NONE


def _dominant_combination(coordinator: ClimatePilotCoordinator) -> str | None:
    report = coordinator.combinations
    if report is None:
        return None
    if report.dominant_key == COMBINATION_NONE:
        return COMBINATION_NONE if coordinator.combination_coverage_complete else "unknown"
    for group in report.stats:
        if group.key == report.dominant_key and group.zone_ids:
            return "multi" if len(group.zone_ids) > 1 else "single"
    return "unknown"


def _combination_attributes(coordinator: ClimatePilotCoordinator) -> dict[str, Any]:
    """Keep the original totals. No named keys or per-group arrays are public."""
    report = coordinator.combinations
    if report is None:
        return {"evaluated": False}
    details = {
        "evaluated": True,
        "dominant_key": _dominant_combination(coordinator),
        "dominant_share": round(report.dominant_share, 4),
        "dominant_threshold": round(report.dominant_threshold, 4),
        "has_dominant_mode": report.has_dominant_mode,
        "current_key": _current_combination(coordinator),
        "current_seconds": round(report.current_seconds, 1),
        "distinct_count": report.distinct_count,
        "total_groups": report.total_groups,
        "total_demand_seconds": round(report.total_demand_seconds, 1),
        "coverage_complete": coordinator.combination_coverage_complete,
    }
    if not details["coverage_complete"]:
        note = (
            "未记录到明确请求"
            if report.dominant_key == COMBINATION_NONE
            else "仅统计已观测到的请求"
        )
        details["coverage_note"] = f"请求覆盖不足 · {note}"
    return details


class DominantZoneCombinationSensor(ClimatePilotEntity, SensorEntity):
    """The size class of the most frequent observed demand combination."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = COMBINATION_CLASSES

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "dominant_zone_combination")
        self._attr_translation_key = "dominant_zone_combination"

    @property
    def native_value(self) -> str | None:
        return _dominant_combination(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return _combination_attributes(self.coordinator)


class ZoneCombinationCountSensor(ClimatePilotEntity, SensorEntity):
    """How many different demand combinations the window contained.

    Not diagnostic either: it answers "is my heating running one stable pattern
    or scattering across many?", which is exactly the kind of thing the
    zone-combination analysis exists to surface.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "zone_combination_count")
        self._attr_translation_key = "zone_combination_count"

    @property
    def native_value(self) -> int | None:
        report = self.coordinator.combinations
        return None if report is None else report.distinct_count

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return _combination_attributes(self.coordinator)


class Combinations24hSensor(_SystemDiagnosticSensor):
    """Demand time accumulated inside the combination window, in seconds.

    The state is *demand time*, not the combination count: ``zone_combination_count``
    already publishes the count, and two entities repeating one number is noise
    on a dashboard. Demand time can back a duration statistic.
    """

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "combinations_24h")
        self._attr_translation_key = "combinations_24h"

    @property
    def native_value(self) -> float | None:
        report = self.coordinator.combinations
        return None if report is None else report.total_demand_seconds

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show the aggregate report and the duration in minutes."""
        report = self.coordinator.combinations
        if report is None:
            return {"evaluated": False}
        attributes = _combination_attributes(self.coordinator)
        attributes["total_demand_minutes"] = round(report.total_demand_seconds / 60.0, 1)
        attributes["window_seconds"] = DEFAULT_COMBINATION_WINDOW
        return attributes


class CyclingQualitySensor(_SystemDiagnosticSensor):
    """Combustion quality grade over the diagnostics window (``QUALITY_*``).

    Diagnostic because it grades the *boiler's* behaviour from burner
    statistics - it is troubleshooting evidence, not a reading of the house.
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CYCLING_QUALITIES

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "cycling_quality")
        self._attr_translation_key = "cycling_quality"

    @property
    def native_value(self) -> str | None:
        quality = self.coordinator.cycling_quality
        return quality if quality in CYCLING_QUALITIES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the reasoning and the per-grade counts it was based on."""
        burner = _burner_snapshot(self.coordinator)
        runtime = burner.get("heating_runtime_24h")
        return {
            "reason": self.coordinator.cycling_quality_reason,
            "histogram_heating": burner.get("histogram_heating"),
            "heating_runtime_24h": runtime,
            "heating_runtime_minutes_24h": (
                round(runtime / 60.0, 1) if isinstance(runtime, (int, float)) else None
            ),
            "average_heating_burn_seconds": burner.get("average_heating_burn_seconds"),
            "grade_heating_24h": burner.get("grade_heating_24h"),
            # DHW burns are graded too, but they are explicitly excluded from
            # ``cycling_quality`` - a shower must not make the heating look bad.
            "grade_dhw_24h": burner.get("grade_dhw_24h"),
            "heating_starts_24h": burner.get("heating_starts_24h"),
            "dhw_starts_24h": burner.get("dhw_starts_24h"),
            "includes_dhw": burner.get("includes_dhw"),
            "quality": burner.get("quality"),
        }


class UnexplainedBurns24hSensor(_SystemDiagnosticSensor):
    """Ignitions in the window with no zone demanding heat (design doc 8)."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "unexplained_burns_24h")
        self._attr_translation_key = "unexplained_burns_24h"

    @property
    def native_value(self) -> int | None:
        """The count, or ``None`` while the burner reading is untrustworthy.

        Zero unexplained burns and "we cannot see the burner" must not look the
        same on a dashboard, so a reading that is not ``valid`` reports unknown.
        """
        if not _burner_quality_is_valid(self.coordinator):
            return None
        return self.coordinator.unexplained_burns

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        burner = _burner_snapshot(self.coordinator)
        return {
            # V0.1 spelling of the same measurement, kept so an existing
            # automation reading this attribute does not break.
            "burns_without_demand_24h": burner.get("burns_without_demand_24h"),
            "demand_active": burner.get("demand_active"),
            "burns_24h": burner.get("burns_24h"),
            "heating_starts_24h": burner.get("heating_starts_24h"),
            "dhw_starts_24h": burner.get("dhw_starts_24h"),
            "cycling_quality": burner.get("cycling_quality"),
            "quality": burner.get("quality"),
        }


# ---------------------------------------------------------------------------
# System level - V0.3 external pipe probes and delta-T diagnostics
#
# HARD CONSTRAINT (docs/INTERFACES_V0.3.md section 1): a temperature difference
# is **not** heat power. These entities describe flow and condensing *regimes*
# indirectly; none of them may be read as thermal output or efficiency. The
# engines stamp ``is_power_measurement = False`` and
# ``REASON_NOT_A_POWER_MEASUREMENT`` into their exports and the entities carry
# that straight through to the UI.
#
# The probe entities are monitoring/optimisation inputs only: a failed probe
# never changes a write decision, so none of them can make the heating worse.
#
# "No probe installed" is not "the entity is broken": both readings below
# publish ``None`` (state ``unknown``) while ``available`` stays True, so an
# installation without external probes shows a calm unknown rather than a fault.
# ---------------------------------------------------------------------------


def _probe_assessment(coordinator: ClimatePilotCoordinator, side: str) -> Any:
    """Return one side of the probe pair, or ``None`` before the first cycle."""
    pair = coordinator.probes
    if pair is None:
        return None
    return pair.supply if side == "supply" else pair.return_


class ReturnTemperatureSensor(ClimatePilotEntity, SensorEntity):
    """Return-pipe temperature from the optional external probe.

    ``device_class`` is plain ``TEMPERATURE`` (not ``TEMPERATURE_DELTA``): this
    is an absolute pipe temperature, so a unit conversion to °F must apply. It
    is also *not* the boiler's own return reading - it is the strap-on probe
    (design doc 12, V0.3).
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "return_temperature")
        self._attr_translation_key = "return_temperature"

    @property
    def native_value(self) -> float | None:
        """The reading, or ``None`` when no usable probe reported one.

        ``None`` covers both "no probe configured" and "probe not trustworthy"
        (missing, stale, frozen, or the DS18B20 85 °C sentinel). Rendering any of
        those as a number would invent a pipe temperature that was never
        measured - the 85 °C sentinel in particular reads like a very hot return
        pipe and would look like a real measurement.
        """
        assessment = _probe_assessment(self.coordinator, "return")
        return None if assessment is None else assessment.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Carry the probe pair's own export so the verdict is explainable."""
        pair = self.coordinator.probes
        if pair is None:
            return {"evaluated": False}
        attributes = dict(pair.as_dict())
        attributes["evaluated"] = True
        return attributes


class DeltaTSensor(ClimatePilotEntity, SensorEntity):
    """Supply-minus-return temperature difference.

    ``TEMPERATURE_DELTA`` is the correct device class rather than
    ``TEMPERATURE``: a difference converts between °C and K one-to-one, whereas
    ``TEMPERATURE`` would apply an offset and turn 8 °C into 46.4 °F. Home
    Assistant validates the unit against the class, so ``°C`` is accepted here.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE_DELTA
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "delta_t")
        self._attr_translation_key = "delta_t"

    @property
    def native_value(self) -> float | None:
        report = self.coordinator.delta_t
        return None if report is None else report.delta_t

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Ship the engine's full report, including the "not power" marker.

        ``is_power_measurement`` is always ``False`` and is published verbatim so
        neither a human nor a dashboard template can mistake ΔT for heat output.
        """
        report = self.coordinator.delta_t
        if report is None:
            return {"evaluated": False}
        attributes = dict(report.as_dict())
        attributes["evaluated"] = True
        return attributes


class DeltaTQualitySensor(_SystemDiagnosticSensor):
    """Worst probe quality behind the current ΔT (``PROBE_*``).

    Diagnostic: it grades the *instrumentation*, which is troubleshooting
    evidence rather than a reading of the house.

    All five ``PROBE_QUALITIES`` values are published verbatim
    (docs/INTERFACES_V0.3.md section 3). One of them, ``PROBE_UNAVAILABLE``, was
    formerly the literal ``"unavailable"``, which Home Assistant reserves for a
    broken entity - publishing it made a healthy sensor on a probe-less
    installation indistinguishable from a dead one. That collision was fixed at
    the source in ``const.py`` (the value is now ``"probe_unavailable"``) and is
    guarded by ``tests/test_contracts.py``, so this entity no longer needs to
    work around it.
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = PROBE_QUALITIES

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "delta_t_quality")
        self._attr_translation_key = "delta_t_quality"

    @property
    def native_value(self) -> str | None:
        report = self.coordinator.delta_t
        quality = None if report is None else report.quality
        # Never publish a value the enum translation cannot render.
        if quality not in PROBE_QUALITIES:
            return None
        return quality

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        report = self.coordinator.delta_t
        pair = self.coordinator.probes
        if report is None:
            return {"evaluated": False}
        attributes: dict[str, Any] = {
            "evaluated": True,
            "samples": report.samples,
            "reason_codes": list(report.reason_codes),
        }
        if pair is not None:
            attributes["supply_quality"] = pair.supply.quality
            attributes["return_quality"] = pair.return_.quality
            attributes["both_usable"] = pair.both_usable
            attributes["divergence"] = pair.divergence
        return attributes


class CondensingRegimeSensor(_SystemDiagnosticSensor):
    """Whether the return temperature suggests a condensing regime.

    An **indirect** indicator from return temperature only; it is not an
    efficiency measurement (design doc 12, V0.3 delivery standard).
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CONDENSING_REGIMES

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "condensing_regime")
        self._attr_translation_key = "condensing_regime"

    @property
    def native_value(self) -> str | None:
        report = self.coordinator.delta_t
        regime = None if report is None else report.condensing
        return regime if regime in CONDENSING_REGIMES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        report = self.coordinator.delta_t
        if report is None:
            return {"evaluated": False}
        return {
            "evaluated": True,
            "is_power_measurement": False,
            "stable_seconds": report.stable_seconds,
            "samples": report.samples,
            "reason_codes": list(report.reason_codes),
        }


class HydraulicVerdictSensor(_SystemDiagnosticSensor):
    """Indirect hydraulic reading from the settled ΔT (``HYDRAULIC_*``).

    A low ΔT on a fixed-speed pump usually means **excessive flow or a bypass
    short-circuit**, and a high ΔT means **insufficient flow**. Both are
    hydraulic signals, not "good/bad efficiency", which is why the verdict is
    worded that way and never as a performance score.
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = HYDRAULIC_VERDICTS

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "hydraulic_verdict")
        self._attr_translation_key = "hydraulic_verdict"

    @property
    def native_value(self) -> str | None:
        report = self.coordinator.delta_t
        verdict = None if report is None else report.hydraulic
        return verdict if verdict in HYDRAULIC_VERDICTS else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        report = self.coordinator.delta_t
        if report is None:
            return {"evaluated": False}
        return {
            "evaluated": True,
            "delta_t": report.delta_t,
            "average": report.average,
            "minimum": report.minimum,
            "maximum": report.maximum,
            "trend_per_hour": report.trend_per_hour,
            "stable_seconds": report.stable_seconds,
            "samples": report.samples,
            "is_power_measurement": False,
            "reason_codes": list(report.reason_codes),
        }


class CurveCalibrationAdviceSensor(_SystemDiagnosticSensor):
    """Advisory only: what to consider doing to the weather curve.

    The curve belongs to the user's configuration and is **never** changed
    automatically - this entity is a suggestion they may act on (design doc 7,
    V0.3: calibrate the weather-compensation parameters from real data, advice
    only, never applied automatically).
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CALIBRATION_ADVICE

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "curve_calibration_advice")
        self._attr_translation_key = "curve_calibration_advice"

    @property
    def native_value(self) -> str | None:
        report = self.coordinator.delta_t
        advice = None if report is None else report.calibration
        return advice if advice in CALIBRATION_ADVICE else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        report = self.coordinator.delta_t
        if report is None:
            return {"evaluated": False}
        return {
            "evaluated": True,
            "advisory_only": True,
            "stable_seconds": report.stable_seconds,
            "samples": report.samples,
            "quality": report.quality,
            "reason_codes": list(report.reason_codes),
        }


# ---------------------------------------------------------------------------
# Zone level
# ---------------------------------------------------------------------------


_ROOM_COMPANION_REASONS = {
    "本房间已在正常请求供暖",
    "等待正常设定回读",
    "等待有效的温控器回读",
    "等待有效回读或采暖控制恢复",
    "温控器步进不适合陪伴调温",
    "已有温度修正生效",
    "已达到陪伴温度上限",
    "没有可用的陪伴调温档位",
    "准备试调",
    "准备第二档试调",
    "等待临时设定回读",
    "设定已确认",
    "等待本房间请求供暖",
    "本房间已请求供暖",
    "本房间未发出供暖请求",
    "本房间已停止请求供暖",
    "手动调温优先",
    "已到最长陪伴时间",
    "陪伴设定已改变",
    "临时设定回读超时",
    "陪伴设定下发失败",
    "等待核对",
    "无法保存恢复信息",
    "已暂停试调",
    "等待安全恢复",
    "等待可能的迟到回读",
    "正在恢复正常设定",
    "已恢复正常设定",
    "恢复未获确认",
    "请核对温控器设定",
    "无法确认设定来源。请核对温控器",
}


def _public_companion(status: dict[str, Any]) -> dict[str, Any]:
    """Keep raw signals and cross-room explanations out of shared state and history."""
    detail = {key: status[key] for key in ("phase", "normal", "target") if key in status}
    reason = status.get("reason", "")
    if all(part in _ROOM_COMPANION_REASONS for part in reason.split(" · ")):
        detail["reason"] = reason
    elif detail.get("phase") == "blocked":
        detail["reason"] = "陪伴条件未满足"
    return detail


class EffectiveSetpointSensor(ClimatePilotZoneEntity, SensorEntity):
    """The single arbitrated setpoint for a zone (design doc 4)."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: ClimatePilotCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "effective_setpoint")
        self._attr_translation_key = "effective_setpoint"

    @property
    def native_value(self) -> float | None:
        decision = self.coordinator.zone_decisions.get(self._zone_id)
        if decision is not None:
            return decision.effective
        return self.zone.effective_setpoint

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Explain the value (design doc 10.3)."""
        decision = self.coordinator.zone_decisions.get(self._zone_id)
        attributes: dict[str, Any] = {
            "zone_id": self._zone_id,
            "summary": self.coordinator.zone_summary(self._zone_id),
            "hvac_mode": self.zone.hvac_mode,
            "actual_setpoint": self.zone.actual_setpoint,
            "feedback_quality": self.zone.feedback_quality,
        }
        # Keep each preview on its own room. Do not publish raw readings,
        # other rooms, or the administrator's entity bindings.
        status = getattr(self.coordinator, "daytime_status", {})
        room = status.get("zones", {}).get(self._zone_id)
        if room and status.get("mode") in ("preview", "auto"):
            forecast = ("slot", "end", "backup", "mean", "condition", "base")
            public = (
                *forecast,
                "reason",
                "schedule",
                "before_restore",
                "target",
                "effective",
                "applied",
            )
            detail = {key: room[key] for key in public if key in room}
            detail["mode"] = status["mode"]
            for key in ("next", "tomorrow"):
                if upcoming := room.get(key):
                    detail[key] = {k: upcoming[k] for k in forecast if k in upcoming}
            attributes["daytime"] = detail
        companion = getattr(self.coordinator, "companion", None)
        if companion and self._zone_id in companion.status:
            attributes["companion"] = _public_companion(companion.status[self._zone_id])
        if decision is not None:
            attributes.update(
                {
                    "base": decision.base,
                    "source": decision.source,
                    "adjustment_delta": decision.adjustment_delta,
                    "clamped": decision.clamped,
                    "reason_codes": list(decision.reason_codes),
                    "explanation": decision.explanation,
                }
            )
        return attributes


class SetpointSourceSensor(ClimatePilotZoneEntity, SensorEntity):
    """Which actor owns the effective setpoint (``SOURCE_*``)."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SETPOINT_SOURCES

    def __init__(self, coordinator: ClimatePilotCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "setpoint_source")
        self._attr_translation_key = "setpoint_source"

    @property
    def native_value(self) -> str | None:
        source = self.coordinator.setpoint_source(self._zone_id)
        return source if source in SETPOINT_SOURCES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"reason_codes": self.coordinator.reason_codes_for(self._zone_id)}


class ZoneTemperatureSensor(ClimatePilotZoneEntity, SensorEntity):
    """Measured room temperature as reported by the thermostat."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: ClimatePilotCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "zone_temperature")
        self._attr_translation_key = "zone_temperature"

    @property
    def native_value(self) -> float | None:
        return self.zone.current_temperature

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self.zone
        return {
            "hvac_action": zone.hvac_action,
            "hvac_mode": zone.hvac_mode,
            "feedback_quality": zone.feedback_quality,
            "tolerance": zone.tolerance,
        }


class OverrideRemainingSensor(ClimatePilotZoneEntity, SensorEntity):
    """Remaining time of a fixed-duration manual override."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: ClimatePilotCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "override_remaining")
        self._attr_translation_key = "override_remaining"

    @property
    def native_value(self) -> float | None:
        """Minutes left, or ``None`` when the override has no deadline.

        ``next_schedule`` and ``indefinite`` overrides carry no expiry, so they
        honestly report unknown instead of a made-up countdown.
        """
        override = self.zone.manual_override
        if override is None:
            return None
        remaining = override.remaining(dt_util.now())
        if remaining is None:
            return None
        return round(remaining.total_seconds() / 60.0, 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        override = self.zone.manual_override
        if override is None:
            return {"active": False}
        return {
            "active": True,
            "value": override.value,
            "policy": override.policy,
            "until": override.until.isoformat() if override.until else None,
            "source_entity": override.source_entity,
        }


class ComfortVerdictSensor(ClimatePilotZoneEntity, SensorEntity):
    """Whether the room is actually comfortable (``COMFORT_*``).

    Not diagnostic: "is this room too warm or too cold" is the single most
    user-facing judgement the integration makes.
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = COMFORT_VERDICTS

    def __init__(self, coordinator: ClimatePilotCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "comfort_verdict")
        self._attr_translation_key = "comfort_verdict"

    @property
    def native_value(self) -> str:
        """A sampled verdict, or ``unknown`` when the room has none yet.

        A room the analyser has not seen is *not* uncomfortable and its entity is
        *not* broken - it is simply unmeasured, which is exactly what the
        ``unknown`` state (and its translation) exists to say.
        """
        verdict = self.public_comfort
        if verdict is None or verdict["verdict"] not in COMFORT_VERDICTS:
            return COMFORT_UNKNOWN
        return verdict["verdict"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Explain this room's verdict with its own observations."""
        attributes = self.public_comfort
        if attributes is None:
            return {"evaluated": False}
        attributes["hvac_mode"] = self.zone.hvac_mode
        attributes["evaluated"] = True
        return attributes


class ComfortAdviceSensor(ClimatePilotZoneEntity, SensorEntity):
    """What to do about the verdict (``ADVICE_*``).

    Kept as its own entity rather than an attribute of ``comfort_verdict`` so it
    can be shown - and translated - on its own, and so an automation can trigger
    on a specific advice code without parsing attributes.
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = COMFORT_ADVICE

    def __init__(self, coordinator: ClimatePilotCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, zone_id, "comfort_advice")
        self._attr_translation_key = "comfort_advice"

    @property
    def native_value(self) -> str | None:
        """The advice code, or ``none`` when there is nothing to advise."""
        if not self.coordinator.comfort_source_trusted(self._zone_id):
            return None
        verdict = self.public_comfort
        if verdict is None or verdict["advice"] not in COMFORT_ADVICE:
            return ADVICE_NONE
        return verdict["advice"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        verdict = self.public_comfort
        if verdict is None:
            return {"evaluated": False}
        return {
            "evaluated": True,
            "verdict": verdict["verdict"],
            "average_deviation": round(verdict["average_deviation"], 2),
            "reason_codes": verdict["reason_codes"],
        }


# ---------------------------------------------------------------------------
# V0.5 gas and degree-days
#
# An instrument, not a verdict. These entities report what the meter and the
# outdoor sensor actually did; none of them claims the integration saved anything,
# and none of them can influence the boiler - there is no write path from here.
# ---------------------------------------------------------------------------


class _EnergySensor(_SystemDiagnosticSensor):
    """Shared behaviour for the gas/degree-day readings.

    Two things are handled once, because both are load-bearing:

    ``native_value`` returns whatever the engine produced, including ``None``.
    ``None`` reaches Home Assistant as "unknown", which is what a missing reading
    means. Substituting 0 would claim a measurement that was never made.

    ``_attr_state_class`` is set on each subclass. Without it the recorder purges
    the history after its retention window - 30 days on the reference installation -
    so there would be nothing left to compare month over month, which is the entire
    purpose of the feature.
    """

    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: ClimatePilotCoordinator, key: str) -> None:
        super().__init__(coordinator, key)

    def _reading(self, name: str) -> Any:
        return self.coordinator.energy_snapshot().get(name)

    @property
    def _scope_attributes(self) -> dict[str, Any]:
        """Declare that these numbers are not heating-only.

        The gas meter on the reference installation serves the boiler, domestic
        hot water and the hob. Without this stated on the entity itself, a figure
        like ``m3 per degree-day`` reads as boiler efficiency when it also contains
        cooking. Mirrors the V0.3 convention that put an explicit
        ``is_power_measurement = False`` on the probe entities.
        """
        return {"scope": "whole_house", "includes_dhw_and_cooking": True}


class GasTodaySensor(_EnergySensor):
    """Gas used since midnight, or ``None`` if no reading was available."""

    _attr_translation_key = "gas_today"
    _attr_native_unit_of_measurement = ENERGY_UNIT_GAS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "gas_today")

    async def async_added_to_hass(self) -> None:
        """Publish daily changes immediately without running a heating cycle."""
        await super().async_added_to_hass()
        meter = self.coordinator.gas_meter_entity
        if not meter or meter == self.coordinator.gas_total_entity:
            return

        @callback
        def refresh(_: Any) -> None:
            self.async_write_ha_state()

        self.async_on_remove(async_track_state_change_event(self.hass, [meter], refresh))
        self.async_on_remove(
            async_track_time_change(self.hass, refresh, hour=0, minute=0, second=0)
        )

    @property
    def native_value(self) -> float | None:
        return self._reading("gas_today")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            **self._scope_attributes,
            "meter_entity": self.coordinator.gas_meter_entity,
            # The readings go `unknown` both when no gas has been used yet and when
            # the meter entity has gone missing, which on its own is not
            # diagnosable. This says which.
            "meter_available": self.coordinator.gas_meter_available,
        }


class GasYesterdaySensor(_EnergySensor):
    """Gas used over the last complete day.

    ``measurement`` rather than ``total_increasing``: this is a finished daily
    total that is replaced each midnight, so a running-sum interpretation would
    integrate the daily figures and report a value that grows without bound.
    """

    _attr_translation_key = "gas_yesterday"
    _attr_native_unit_of_measurement = ENERGY_UNIT_GAS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "gas_yesterday")

    @property
    def native_value(self) -> float | None:
        return self._reading("gas_yesterday")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._scope_attributes


class GasThisMonthSensor(_EnergySensor):
    """Gas used since the first of the month."""

    _attr_translation_key = "gas_this_month"
    _attr_native_unit_of_measurement = ENERGY_UNIT_GAS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "gas_this_month")

    @property
    def native_value(self) -> float | None:
        return self._reading("gas_this_month")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {**self._scope_attributes, "previous_month": self._reading("gas_previous_month")}


class DegreeDaysTodaySensor(_EnergySensor):
    """Heating degree-days accumulated since midnight.

    This is a temperature difference integrated over time, not a temperature, so no
    device class is set: ``temperature`` would trigger Home Assistant's unit
    conversion and turn it into a nonsense figure.
    """

    _attr_translation_key = "degree_days_today"
    _attr_native_unit_of_measurement = ENERGY_UNIT_DEGREE_DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "degree_days_today")

    @property
    def native_value(self) -> float | None:
        return self._reading("degree_days_today")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Publish the base temperature and how much of the day was observed.

        The base is a convention - 15.5 here, 18.3 in US practice - so the reading
        cannot be interpreted without it. Coverage qualifies the number: a day with
        a sensor outage is a real measurement of a shorter period, and saying so is
        better than hiding it or silently trusting it.
        """
        return {
            "base_c": self._reading("base_c"),
            "coverage": self._reading("coverage_today"),
            "trusted": self._reading("degree_days_trusted"),
        }


class DegreeDaysThisMonthSensor(_EnergySensor):
    """Heating degree-days accumulated since the first of the month."""

    _attr_translation_key = "degree_days_this_month"
    _attr_native_unit_of_measurement = ENERGY_UNIT_DEGREE_DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "degree_days_this_month")

    @property
    def native_value(self) -> float | None:
        return self._reading("degree_days_this_month")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "base_c": self._reading("base_c"),
            "coverage_this_month": self._reading("coverage_this_month"),
            "month_trusted": self._reading("month_degree_days_trusted"),
        }


class GasPerDegreeDaySensor(_EnergySensor):
    """Gas used per degree-day this month: a comparable figure, not an efficiency.

    This is the number a user can watch across months to see whether the house is
    using more or less gas for the same weather. It is deliberately not called an
    efficiency: the meter is whole-house, so the value also contains hot water and
    cooking, and those do not scale with outdoor temperature at all.

    ``None`` when there are no degree-days - dividing by zero would report either
    perfect efficiency (0) or an unusable infinity.
    """

    _attr_translation_key = "gas_per_degree_day"
    _attr_native_unit_of_measurement = ENERGY_UNIT_GAS_PER_DEGREE_DAY
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ClimatePilotCoordinator) -> None:
        super().__init__(coordinator, "gas_per_degree_day")

    @property
    def native_value(self) -> float | None:
        return self._reading("gas_per_degree_day")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            **self._scope_attributes,
            # Mirrors `is_power_measurement = False` on the V0.3 probe entities: an
            # explicit marker so no consumer can mistake this for boiler performance.
            "is_efficiency_measurement": False,
            "coverage_this_month": self._reading("coverage_this_month"),
            "month_trusted": self._reading("month_degree_days_trusted"),
            "month_misaligned": self._reading("month_misaligned"),
            "month_reset": self._reading("month_reset"),
            "meter_reset_detected": self._reading("meter_reset_detected"),
            "base_c": self._reading("base_c"),
            "gas_this_month": self._reading("gas_this_month"),
            "degree_days_this_month": self._reading("degree_days_this_month"),
        }


# ---------------------------------------------------------------------------
# Platform setup
# ---------------------------------------------------------------------------


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the ClimatePilot sensor entities."""
    coordinator: ClimatePilotCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[SensorEntity] = [
        HeatingStateSensor(coordinator),
        ActiveZonesSensor(coordinator),
        SuggestedSupplyTempSensor(coordinator),
        OutdoorTemperatureSensor(coordinator),
        SupplyTemperatureSensor(coordinator),
        BurnerStarts24hSensor(coordinator),
        LastBurnDurationSensor(coordinator),
        DominantZoneCombinationSensor(coordinator),
        ZoneCombinationCountSensor(coordinator),
        Combinations24hSensor(coordinator),
        CyclingQualitySensor(coordinator),
        UnexplainedBurns24hSensor(coordinator),
        ReturnTemperatureSensor(coordinator),
        DeltaTSensor(coordinator),
        DeltaTQualitySensor(coordinator),
        CondensingRegimeSensor(coordinator),
        HydraulicVerdictSensor(coordinator),
        CurveCalibrationAdviceSensor(coordinator),
    ]

    for zone_id in coordinator.zone_ids:
        entities.extend(
            (
                EffectiveSetpointSensor(coordinator, zone_id),
                SetpointSourceSensor(coordinator, zone_id),
                ZoneTemperatureSensor(coordinator, zone_id),
                OverrideRemainingSensor(coordinator, zone_id),
                ComfortVerdictSensor(coordinator, zone_id),
                ComfortAdviceSensor(coordinator, zone_id),
            )
        )

    # V0.5 gas metering is opt-in: with no meter configured the six entities are
    # not created at all, so a system without one sees no permanently-unknown
    # sensors and pays nothing for the feature's existence.
    if coordinator.energy_enabled:
        entities.extend(
            (
                GasTodaySensor(coordinator),
                GasYesterdaySensor(coordinator),
                GasThisMonthSensor(coordinator),
                DegreeDaysTodaySensor(coordinator),
                DegreeDaysThisMonthSensor(coordinator),
                GasPerDegreeDaySensor(coordinator),
            )
        )

    async_add_entities(entities)
