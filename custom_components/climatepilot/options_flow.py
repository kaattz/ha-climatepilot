"""Options flow for ClimatePilot — rooms, strategies, heat source, diagnostics.

The options flow edits the **whole** configuration of the single existing config
entry: the entry data created by the wizard is merged with ``entry.options`` and
every step writes the complete merged mapping back, so the coordinator (which
reads ``{**entry.data, **entry.options}``) always sees a consistent picture.

This module also owns the shared option schema fragments and parsers
(:func:`curve_schema`, :func:`validate_curve`, :func:`default_zone_config`,
:func:`parse_schedule_text`, ...) because the initial wizard needs exactly the
same shapes. Keeping them in one place is what stops the wizard and the options
editor from drifting apart — ``config_flow`` imports them from here.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from copy import deepcopy
from datetime import UTC, datetime
from datetime import time as dt_time
from math import isfinite
from typing import Any, Final

import voluptuous as vol
from homeassistant.components.climate.const import ATTR_HVAC_MODES
from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.config_entries import ConfigEntryState, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.helpers import selector

from .const import (
    CIRCUIT_HEATING,
    CONF_BOILER_ENTITY,
    CONF_BURNER_CIRCUIT,
    CONF_BURNER_CONFIRMATION,
    CONF_BURNER_CONFIRMED,
    CONF_BURNER_STATE_ENTITY,
    CONF_CONDENSING_RETURN_C,
    CONF_CONTROL_MODE,
    CONF_CURVE_NIGHT_OFFSET,
    CONF_DEGREE_DAY_BASE_C,
    CONF_DELTA_T_HEALTHY_MAX,
    CONF_DELTA_T_HEALTHY_MIN,
    CONF_DELTA_T_WINDOW_SECONDS,
    CONF_DHW_BURNER_STATE_ENTITY,
    CONF_GAS_METER_ENTITY,
    CONF_HEATING_REMINDER_WEATHER_ENTITY,
    CONF_OUTDOOR_STALE_MINUTES,
    CONF_OUTDOOR_TEMP_ENTITY,
    CONF_PERIODIC_AUDIT,
    CONF_PROBE_FROZEN_SECONDS,
    CONF_PROBE_MAX_DIVERGENCE,
    CONF_PROBE_STALE_SECONDS,
    CONF_RETURN_TEMP_ENTITY,
    CONF_SHORT_CYCLE_SECONDS,
    CONF_STARTUP_GRACE,
    CONF_SUPPLY_PROBE_ENTITY,
    CONF_VERIFY_HEATING_ONLY,
    CONF_VERIFY_MIN_FLOW,
    CONF_VERIFY_SUPPLY_TEMP,
    CONF_WEATHER_CURVE,
    CONF_WEATHER_FEEDBACK_ENABLED,
    CONF_WEATHER_FEEDBACK_MAX_TRIM,
    CONF_WEATHER_MODE,
    CONF_ZONE_ACTION_ENTITY,
    CONF_ZONE_AUX_LOAD,
    CONF_ZONE_COLD_ADJUSTMENT,
    CONF_ZONE_ENTITY,
    CONF_ZONE_ID,
    CONF_ZONE_MAX_TEMP,
    CONF_ZONE_MIN_TEMP,
    CONF_ZONE_MODE,
    CONF_ZONE_MODES,
    CONF_ZONE_NAME,
    CONF_ZONE_OVERRIDE_MINUTES,
    CONF_ZONE_OVERRIDE_POLICY,
    CONF_ZONE_SCHEDULE,
    CONF_ZONE_SLOTS,
    CONF_ZONE_STEP,
    CONF_ZONE_TOLERANCE,
    CONF_ZONES,
    CONTROL_MODES,
    DEFAULT_CONDENSING_RETURN_C,
    DEFAULT_DEGREE_DAY_BASE_C,
    DEFAULT_DELTA_T_HEALTHY_MAX,
    DEFAULT_DELTA_T_HEALTHY_MIN,
    DEFAULT_DELTA_T_WINDOW,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DEFAULT_OVERRIDE_MINUTES,
    DEFAULT_PERIODIC_AUDIT,
    DEFAULT_PROBE_FROZEN_AFTER,
    DEFAULT_PROBE_MAX_DIVERGENCE,
    DEFAULT_PROBE_STALE_AFTER,
    DEFAULT_SHORT_CYCLE_SECONDS,
    DEFAULT_STARTUP_GRACE,
    DEFAULT_TARGET_STEP,
    DEFAULT_WEATHER_FEEDBACK_MAX_TRIM,
    DEFAULT_WEATHER_STALE_AFTER,
    DEFAULT_ZONE_TOLERANCE,
    LEGACY_WEATHER_FEEDBACK_ENABLED,
    OVERRIDE_NEXT_SCHEDULE,
    OVERRIDE_POLICIES,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    WEATHER_MODE_APPLY,
    WEATHER_MODE_SUGGEST,
    ZONE_MODE_AUTO,
    ZONE_MODES,
)
from .daytime_settings import valid_target
from .models import DEFAULT_SLOTS, Schedule, ScheduleSlot, WeatherCurve
from .temperature_arbiter import FIXED_MODE_FALLBACK

_LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Step ids — the keys of ``options.step`` in strings.json and the values of the
# two menus. ``tests/test_translations_sync.py`` asserts that this set and the
# ``async_step_*`` methods of ClimatePilotOptionsFlow stay equal.
# ---------------------------------------------------------------------------
STEP_INIT: Final = "init"
STEP_ZONES: Final = "zones"
STEP_STRATEGIES: Final = "strategies"
STEP_ZONE_MENU: Final = "zone_menu"
STEP_ZONE_DETAIL: Final = "zone_detail"
STEP_SCHEDULE: Final = "schedule"
STEP_HEAT_SOURCE: Final = "heat_source"
STEP_PROBES: Final = "probes"
STEP_DIAGNOSTICS: Final = "diagnostics"
STEP_ENERGY: Final = "energy"

MENU_OPTIONS: Final = [
    STEP_ZONES,
    STEP_STRATEGIES,
    STEP_HEAT_SOURCE,
    STEP_PROBES,
    STEP_DIAGNOSTICS,
    STEP_ENERGY,
]
ZONE_MENU_OPTIONS: Final = [STEP_ZONE_DETAIL, STEP_SCHEDULE]

# ---------------------------------------------------------------------------
# Weather-curve field keys.
#
# The editable fields must match ``models.WeatherCurve`` exactly.
# ``test_translations_sync`` checks the field names and both forms' labels.
# ---------------------------------------------------------------------------
CONF_CURVE_OUTDOOR_DESIGN: Final = "outdoor_design"
CONF_CURVE_OUTDOOR_STOP: Final = "outdoor_stop"
CONF_CURVE_SUPPLY_DESIGN: Final = "supply_design"
CONF_CURVE_SUPPLY_ECO: Final = "supply_eco"
CONF_CURVE_SUPPLY_MIN: Final = "supply_min"
CONF_CURVE_SUPPLY_MAX: Final = "supply_max"

CURVE_FIELD_KEYS: Final = (
    CONF_CURVE_OUTDOOR_DESIGN,
    CONF_CURVE_OUTDOOR_STOP,
    CONF_CURVE_SUPPLY_DESIGN,
    CONF_CURVE_SUPPLY_ECO,
    CONF_CURVE_SUPPLY_MIN,
    CONF_CURVE_SUPPLY_MAX,
    CONF_CURVE_NIGHT_OFFSET,
)

VERIFY_KEYS: Final = (
    CONF_VERIFY_HEATING_ONLY,
    CONF_VERIFY_SUPPLY_TEMP,
    CONF_VERIFY_MIN_FLOW,
)

#: Sensor roles collected next to the boiler entity (all optional). The V0.3
#: strap-on supply probe belongs here too: both flows persist exactly this tuple,
#: and ``test_translations_sync`` derives the expected label set from it, so a new
#: role cannot be added to the form without its translation following.
#:
#: Every role listed here is consumed at runtime. ``CONF_SUPPLY_TEMP_ENTITY``
#: used to be in this tuple and was removed: it was collected and persisted but
#: nothing ever read it, because the supply temperature comes from the boiler
#: climate entity's own ``temperature`` attribute. A field that accepts a value
#: and silently ignores it invites the user to believe they configured something.
BURNER_KEYS: Final = (CONF_BURNER_STATE_ENTITY, CONF_DHW_BURNER_STATE_ENTITY)
BOILER_SENSOR_KEYS: Final = (
    *BURNER_KEYS,
    CONF_RETURN_TEMP_ENTITY,
    CONF_SUPPLY_PROBE_ENTITY,
)

#: The subset of :data:`BOILER_SENSOR_KEYS` that is a temperature reading, and
#: therefore gets a ``device_class: temperature`` selector rather than a generic
#: sensor one. Derived, never restated, so the two cannot drift.
BOILER_TEMPERATURE_KEYS: Final = tuple(key for key in BOILER_SENSOR_KEYS if key not in BURNER_KEYS)

#: The V0.3 external strap-on probe pair (docs/INTERFACES_V0.3.md section 4.5).
#: Both are optional; an installation without them is fully supported and simply
#: reports ``unknown`` for the probe entities. ``CONF_RETURN_TEMP_ENTITY`` is the
#: same physical probe the ΔT engine reads, so it is listed once, here and in
#: ``BOILER_SENSOR_KEYS``.
PROBE_ENTITY_KEYS: Final = (
    CONF_SUPPLY_PROBE_ENTITY,
    CONF_RETURN_TEMP_ENTITY,
)

#: Every tunable V0.3 probe/delta-T threshold, in form order.
PROBE_THRESHOLD_KEYS: Final = (
    CONF_PROBE_STALE_SECONDS,
    CONF_PROBE_FROZEN_SECONDS,
    CONF_DELTA_T_WINDOW_SECONDS,
    CONF_CONDENSING_RETURN_C,
    CONF_DELTA_T_HEALTHY_MIN,
    CONF_DELTA_T_HEALTHY_MAX,
    CONF_PROBE_MAX_DIVERGENCE,
)

# Selector bounds. These are *input* guards only: the real device limits are
# applied by the climate adapter, and a zone's own range is intersected with
# what its thermostat reports.
ZONE_TEMP_MIN: Final = 5.0
ZONE_TEMP_MAX: Final = 35.0
ZONE_STEP_LOW: Final = 0.1
ZONE_STEP_HIGH: Final = 2.0
TOLERANCE_LOW: Final = 0.0
TOLERANCE_HIGH: Final = 2.0
OVERRIDE_MINUTES_MAX: Final = 1440
CURVE_OUTDOOR_LOW: Final = -40.0
CURVE_OUTDOOR_HIGH: Final = 40.0
CURVE_SUPPLY_LOW: Final = 10.0
CURVE_SUPPLY_HIGH: Final = 90.0
STALE_MINUTES_LOW: Final = 10
STALE_MINUTES_HIGH: Final = 1440
SHORT_CYCLE_LOW: Final = 10
SHORT_CYCLE_HIGH: Final = 3600
GRACE_LOW: Final = 0
GRACE_HIGH: Final = 3600
AUDIT_LOW: Final = 60
AUDIT_HIGH: Final = 86400

# Bounds for the degree-day base temperature. Outside this window the figure stops
# describing heating: too low ignores most of the season, too high accrues all
# summer and dilutes the ratio with cooling-season gas that has nothing to do with
# the boiler.
DEGREE_DAY_BASE_LOW: Final = 10.0
DEGREE_DAY_BASE_HIGH: Final = 25.0

# V0.3 probe / delta-T thresholds. Same contract as the bounds above: these are
# *input* guards so the form cannot store a nonsense value; the engines remain
# the authority on how the stored value is used.
PROBE_STALE_LOW: Final = 60
PROBE_STALE_HIGH: Final = 86400
PROBE_FROZEN_LOW: Final = 60
PROBE_FROZEN_HIGH: Final = 86400
DELTA_T_WINDOW_LOW: Final = 300
DELTA_T_WINDOW_HIGH: Final = 86400
CONDENSING_RETURN_LOW: Final = 20.0
CONDENSING_RETURN_HIGH: Final = 70.0
DELTA_T_LOW: Final = -10.0
DELTA_T_HIGH: Final = 40.0
DIVERGENCE_LOW: Final = 0.5
DIVERGENCE_HIGH: Final = 30.0

#: ``HH:MM=温度``. The separator class deliberately accepts the full-width
#: equals sign a Chinese IME produces as well as ASCII ``=``; a decimal comma is
#: accepted for the same reason. Both are load-bearing, hence the noqa.
_SCHEDULE_ITEM = re.compile(
    r"^(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*[=＝]\s*"  # noqa: RUF001
    r"(?P<setpoint>-?\d+(?:[.,]\d+)?)(?P<weather>@weather)?$"
)
_SCHEDULE_SPLIT = re.compile(r"[\n/;]+")


class ScheduleFormatError(ValueError):
    """Raised when the free-text schedule cannot be parsed."""


# ---------------------------------------------------------------------------
# Selector factories
# ---------------------------------------------------------------------------
def climate_selector(*, multiple: bool = False) -> selector.EntitySelector:
    """An entity selector restricted to ``climate`` entities."""
    return selector.EntitySelector(
        selector.EntitySelectorConfig(domain="climate", multiple=multiple)
    )


def sensor_selector(*, device_class: str | None = None) -> selector.EntitySelector:
    """An entity selector restricted to sensors of one device class."""
    config = selector.EntitySelectorConfig(domain="sensor")
    if device_class:
        config["device_class"] = device_class
    return selector.EntitySelector(config)


def control_mode_selector() -> selector.SelectSelector:
    """The system control-mode dropdown."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=CONTROL_MODES,
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key=CONF_CONTROL_MODE,
        )
    )


def weather_mode_selector() -> selector.SelectSelector:
    """The weather-compensation suggest/apply dropdown."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[WEATHER_MODE_SUGGEST, WEATHER_MODE_APPLY],
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key=CONF_WEATHER_MODE,
        )
    )


def zone_mode_selector() -> selector.SelectSelector:
    """The per-room mode dropdown."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=ZONE_MODES,
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key=CONF_ZONE_MODE,
        )
    )


def override_policy_selector() -> selector.SelectSelector:
    """The manual-override restore policy dropdown."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=OVERRIDE_POLICIES,
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key=CONF_ZONE_OVERRIDE_POLICY,
        )
    )


def number_field(
    key: str,
    current: Any,
    *,
    default: float,
    minimum: float,
    maximum: float,
    step: float,
    unit: str | None = None,
    mode: selector.NumberSelectorMode = selector.NumberSelectorMode.BOX,
) -> tuple[vol.Marker, selector.NumberSelector]:
    """Build a number field that shows the stored value and falls back to a default."""
    value = _as_float(current)
    if value is None:
        value = default
    config = selector.NumberSelectorConfig(min=minimum, max=maximum, step=step, mode=mode)
    if unit:
        config["unit_of_measurement"] = unit
    return (
        vol.Required(key, default=value, description={"suggested_value": value}),
        selector.NumberSelector(config),
    )


def _optional_entity_field(
    key: str, current: Any, entity_selector: selector.EntitySelector
) -> tuple[vol.Marker, Any]:
    """Build an optional entity field; blank input becomes ``None``."""
    kwargs: dict[str, Any] = {}
    if current:
        kwargs["default"] = current
        kwargs["description"] = {"suggested_value": current}
    return vol.Optional(key, **kwargs), vol.Any(None, entity_selector)


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Entity validation helpers
# ---------------------------------------------------------------------------
def burner_errors(
    hass: HomeAssistant, config: Mapping[str, Any], original: Mapping[str, Any]
) -> dict[str, str]:
    """Validate new state sensors without breaking offline legacy bindings."""
    heating = config.get(CONF_BURNER_STATE_ENTITY)
    if heating and heating == config.get(CONF_DHW_BURNER_STATE_ENTITY):
        return {CONF_DHW_BURNER_STATE_ENTITY: "duplicate_burner"}
    for key in BURNER_KEYS:
        entity = config.get(key)
        if (
            entity
            and entity != original.get(key)
            and (
                not isinstance(entity, str)
                or not entity.startswith("sensor.")
                or hass.states.get(entity) is None
            )
        ):
            return {key: "invalid_burner"}
    if (
        config.get(CONF_BURNER_CONFIRMED)
        and heating
        and config.get(CONF_BURNER_CIRCUIT, CIRCUIT_HEATING) != CIRCUIT_HEATING
    ):
        return {CONF_BURNER_CONFIRMED: "wrong_circuit"}
    return {}


def _burner_binding(config: Mapping[str, Any]) -> dict[str, Any]:
    return {
        CONF_BOILER_ENTITY: config.get(CONF_BOILER_ENTITY),
        CONF_BURNER_STATE_ENTITY: config.get(CONF_BURNER_STATE_ENTITY),
        CONF_BURNER_CIRCUIT: config.get(CONF_BURNER_CIRCUIT, CIRCUIT_HEATING),
    }


def burner_confirmed_at(config: Mapping[str, Any]) -> datetime | None:
    """Only an explicit, timestamped confirmation for this exact circuit is evidence."""
    saved = config.get(CONF_BURNER_CONFIRMATION)
    binding = _burner_binding(config)
    if (
        not isinstance(saved, Mapping)
        or not all(binding.values())
        or binding[CONF_BURNER_CIRCUIT] != CIRCUIT_HEATING
        or any(saved.get(key) != value for key, value in binding.items())
        or config.get(CONF_BURNER_STATE_ENTITY) == config.get(CONF_DHW_BURNER_STATE_ENTITY)
    ):
        return None
    try:
        instant = datetime.fromisoformat(saved.get("confirmed_at"))
    except (TypeError, ValueError):
        return None
    return instant.astimezone(UTC) if instant.tzinfo is not None else None


def update_burner_confirmation(original: Mapping[str, Any], options: dict[str, Any]) -> None:
    """Record a new selection or explicit opt-in. Never carry a grant across bindings."""
    checked = options.pop(CONF_BURNER_CONFIRMED, None)
    binding = _burner_binding(options)
    changed = binding != _burner_binding(original)
    was_confirmed = burner_confirmed_at(original) is not None
    if not changed and (checked is None or checked == was_confirmed):
        return
    selected = binding[CONF_BURNER_STATE_ENTITY] != original.get(CONF_BURNER_STATE_ENTITY)
    if (
        all(binding.values())
        and binding[CONF_BURNER_CIRCUIT] == CIRCUIT_HEATING
        and (selected or (checked is True and not changed))
    ):
        options[CONF_BURNER_CONFIRMATION] = {
            **binding,
            "confirmed_at": datetime.now(UTC).isoformat(),
        }
    elif CONF_BURNER_CONFIRMATION in options:
        # An options override must also mask an old record in entry.data.
        options[CONF_BURNER_CONFIRMATION] = None


def supports_forecast(hass: HomeAssistant, entity_id: str, feature: WeatherEntityFeature) -> bool:
    """Check the selected entity's capability without fetching a forecast."""
    if not isinstance(entity_id, str) or not entity_id.startswith("weather."):
        return False
    state = hass.states.get(entity_id)
    features = state.attributes.get(ATTR_SUPPORTED_FEATURES) if state else None
    return (
        isinstance(features, int)
        and not isinstance(features, bool)
        and features > 0
        and bool(features & feature)
    )


def supports_daily_forecast(hass: HomeAssistant, entity_id: str) -> bool:
    """Daily reminder forecasts are independent of hourly room adjustment."""
    return supports_forecast(hass, entity_id, WeatherEntityFeature.FORECAST_DAILY)


def error_key_for_climate(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return an error key when ``entity_id`` cannot be used as a heat source."""
    state = hass.states.get(entity_id)
    if state is None:
        return "boiler_not_found"
    if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return "boiler_unavailable"
    if not state.attributes.get(ATTR_HVAC_MODES):
        # Without hvac_modes there is no way to know whether "off" is safe to
        # send, so the entity must not be accepted as a controllable heat
        # source (design doc 6.3 / 14).
        return "no_hvac_modes"
    return None


def zone_selection_errors(
    hass: HomeAssistant, entity_ids: list[str], boiler_entity: str | None
) -> dict[str, str]:
    """Validate a room selection, returning ``{field: error_key}``."""
    if len(set(entity_ids)) != len(entity_ids):
        return {CONF_ZONES: "zone_duplicate"}
    if boiler_entity and boiler_entity in entity_ids:
        return {CONF_ZONES: "zone_is_boiler"}
    for entity_id in entity_ids:
        if hass.states.get(entity_id) is None:
            return {CONF_ZONES: "zone_not_found"}
    return {}


# ---------------------------------------------------------------------------
# Per-zone configuration
# ---------------------------------------------------------------------------
def zone_id_from_entity(entity_id: str) -> str:
    """Derive a stable zone id from a climate entity id."""
    object_id = entity_id.split(".", 1)[-1] or entity_id
    cleaned = re.sub(r"[^a-z0-9_]+", "_", object_id.lower()).strip("_")
    return cleaned or "zone"


def _unique_zone_id(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    suffix = 2
    while f"{base}_{suffix}" in taken:
        suffix += 1
    return f"{base}_{suffix}"


def default_zone_config(hass: HomeAssistant, entity_id: str, taken_ids: set[str]) -> dict[str, Any]:
    """Build the initial per-zone options block for ``entity_id``.

    The shape is the contract the coordinator parses (``_build_zones`` /
    ``Schedule.from_dict``); keep it exactly as documented in
    docs/INTERFACES.md and echoed by the Lead's interface note.
    """
    state = hass.states.get(entity_id)
    attributes: Mapping[str, Any] = state.attributes if state is not None else {}

    zone_id = _unique_zone_id(zone_id_from_entity(entity_id), taken_ids)
    name = str(attributes.get("friendly_name") or "").strip()
    if not name:
        name = zone_id.replace("_", " ").title()

    step = _as_float(attributes.get("target_temp_step"))
    if step is None or step <= 0:
        step = DEFAULT_TARGET_STEP

    return {
        CONF_ZONE_ID: zone_id,
        CONF_ZONE_ENTITY: entity_id,
        CONF_ZONE_NAME: name,
        CONF_ZONE_MODE: ZONE_MODE_AUTO,
        CONF_ZONE_MIN_TEMP: float(DEFAULT_MIN_TEMP),
        CONF_ZONE_MAX_TEMP: float(DEFAULT_MAX_TEMP),
        CONF_ZONE_STEP: float(step),
        CONF_ZONE_TOLERANCE: float(DEFAULT_ZONE_TOLERANCE),
        CONF_ZONE_OVERRIDE_POLICY: OVERRIDE_NEXT_SCHEDULE,
        CONF_ZONE_OVERRIDE_MINUTES: int(DEFAULT_OVERRIDE_MINUTES),
        CONF_ZONE_COLD_ADJUSTMENT: False,
        CONF_ZONE_AUX_LOAD: False,
        CONF_ZONE_ACTION_ENTITY: None,
        CONF_ZONE_SCHEDULE: Schedule(slots=DEFAULT_SLOTS).to_dict(),
        CONF_ZONE_MODES: dict(FIXED_MODE_FALLBACK),
    }


def zone_entries(config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the mutable zone dicts of a merged configuration."""
    raw = config.get(CONF_ZONES) or []
    return [zone for zone in raw if isinstance(zone, dict)]


def find_zone(config: Mapping[str, Any], zone_id: str) -> dict[str, Any] | None:
    """Return the mutable options dict of ``zone_id`` (or ``None``)."""
    for zone in zone_entries(config):
        if str(zone.get(CONF_ZONE_ID) or "") == zone_id:
            return zone
    return None


def zone_entity_ids(config: Mapping[str, Any]) -> list[str]:
    """Return the configured climate entity ids, in order."""
    return [
        str(zone[CONF_ZONE_ENTITY]) for zone in zone_entries(config) if zone.get(CONF_ZONE_ENTITY)
    ]


def zone_choices(config: Mapping[str, Any]) -> list[selector.SelectOptionDict]:
    """Return ``SelectSelector`` options, one per configured room."""
    return [
        selector.SelectOptionDict(
            value=str(zone.get(CONF_ZONE_ID) or ""),
            label=str(zone.get(CONF_ZONE_NAME) or zone.get(CONF_ZONE_ID) or ""),
        )
        for zone in zone_entries(config)
        if zone.get(CONF_ZONE_ID)
    ]


# ---------------------------------------------------------------------------
# Schedule text <-> models.Schedule
# ---------------------------------------------------------------------------
def parse_schedule_text(text: str | None) -> tuple[ScheduleSlot, ...]:
    """Parse ``HH:MM=温度`` with an optional ``@weather`` suffix.

    Returns the slots sorted by time; on a repeated time the last entry wins.
    Empty text resets to :data:`models.DEFAULT_SLOTS`, because
    ``Schedule.from_dict`` treats "no slots" as "use the default schedule" — the
    flow must not write a shape the model would silently reinterpret.

    Raises:
        ScheduleFormatError: when an item is malformed or its time is invalid.
    """
    raw = (text or "").strip()
    if not raw:
        return DEFAULT_SLOTS

    parsed: dict[dt_time, ScheduleSlot] = {}
    for item in _SCHEDULE_SPLIT.split(raw):
        item = item.strip()
        if not item:
            continue
        match = _SCHEDULE_ITEM.match(item)
        if match is None:
            raise ScheduleFormatError(item)
        hour = int(match.group("hour"))
        minute = int(match.group("minute"))
        if hour > 23 or minute > 59:
            raise ScheduleFormatError(item)
        at = dt_time(hour, minute)
        value = float(match.group("setpoint").replace(",", "."))
        weather = bool(match.group("weather"))
        if not isfinite(value) or (weather and not valid_target(value)):
            raise ScheduleFormatError(item)
        parsed[at] = ScheduleSlot(at=at, setpoint=value, weather=weather)

    if not parsed:
        raise ScheduleFormatError(raw)

    return tuple(sorted(parsed.values()))


def schedule_config(slots: tuple[ScheduleSlot, ...]) -> dict[str, Any]:
    """Wrap slots in the ``CONF_ZONE_SCHEDULE`` shape (``{"slots": [...]}``)."""
    return Schedule(slots=tuple(slots)).to_dict()


def format_schedule_text(slots: tuple[ScheduleSlot, ...]) -> str:
    """Render slots back into editable ``HH:MM=温度`` text."""
    return " / ".join(
        f"{slot.at:%H:%M}={slot.setpoint:g}{'@weather' if slot.weather else ''}" for slot in slots
    )


def has_weather_slot(zone: Mapping[str, Any]) -> bool:
    """The room schedule is the single source of weather participation."""
    return any(slot.weather for slot in Schedule.from_dict(zone.get(CONF_ZONE_SCHEDULE)).slots)


def needs_weather_slot(config: Mapping[str, Any]) -> bool:
    """Check this on both save paths so removing rooms cannot orphan an active strategy."""
    return (config.get("daytime") or {}).get("mode", "off") != "off" and not any(
        has_weather_slot(zone) for zone in zone_entries(config)
    )


def zone_schedule_text(zone: Mapping[str, Any]) -> str:
    """Return the editable schedule text of one zone options block."""
    schedule = Schedule.from_dict(zone.get(CONF_ZONE_SCHEDULE))
    return format_schedule_text(schedule.sorted_slots())


# ---------------------------------------------------------------------------
# Weather curve
# ---------------------------------------------------------------------------
def default_weather_mode(config: Mapping[str, Any]) -> str:
    """New and legacy entries default to apply only after all three checks."""
    return WEATHER_MODE_APPLY if all(config.get(k) for k in VERIFY_KEYS) else WEATHER_MODE_SUGGEST


class _StrictBooleanSelector(selector.BooleanSelector):
    """Reject malformed input before HA can coerce a string like 'false' to True."""

    def __call__(self, data: Any) -> bool:
        if not isinstance(data, bool):
            raise vol.Invalid("Expected a boolean")
        return data


def curve_defaults(config: Mapping[str, Any]) -> dict[str, float]:
    """Return the current curve as a plain dict (model defaults when unset)."""
    return WeatherCurve.from_dict(config.get(CONF_WEATHER_CURVE)).to_dict()


def curve_schema(config: Mapping[str, Any]) -> vol.Schema:
    """Number fields for the linear weather-compensation curve."""
    curve = curve_defaults(config)
    outdoor = {"minimum": CURVE_OUTDOOR_LOW, "maximum": CURVE_OUTDOOR_HIGH, "step": 0.5}
    supply = {"minimum": CURVE_SUPPLY_LOW, "maximum": CURVE_SUPPLY_HIGH, "step": 0.5}
    night = {"minimum": -10.0, "maximum": 0.0, "step": 0.5}
    fields: dict[Any, Any] = {}
    for key, bounds, mode in (
        (CONF_CURVE_OUTDOOR_DESIGN, outdoor, selector.NumberSelectorMode.BOX),
        (CONF_CURVE_OUTDOOR_STOP, outdoor, selector.NumberSelectorMode.BOX),
        (CONF_CURVE_SUPPLY_DESIGN, supply, selector.NumberSelectorMode.SLIDER),
        (CONF_CURVE_SUPPLY_ECO, supply, selector.NumberSelectorMode.SLIDER),
        (CONF_CURVE_SUPPLY_MIN, supply, selector.NumberSelectorMode.SLIDER),
        (CONF_CURVE_SUPPLY_MAX, supply, selector.NumberSelectorMode.SLIDER),
        (CONF_CURVE_NIGHT_OFFSET, night, selector.NumberSelectorMode.SLIDER),
    ):
        marker, field = number_field(
            key,
            curve.get(key),
            default=float(curve.get(key, 0.0)),
            unit="°C",
            mode=mode,
            **bounds,
        )
        fields[marker] = field
    return vol.Schema(fields)


def curve_from_input(user_input: Mapping[str, Any]) -> dict[str, float]:
    """Extract the curve from a submitted form, keeping model field names."""
    curve = curve_defaults({})
    for key in CURVE_FIELD_KEYS:
        value = _as_float(user_input.get(key))
        if value is not None:
            curve[key] = value
    return curve


def validate_curve(curve: Mapping[str, Any]) -> str | None:
    """Return ``invalid_curve`` when the curve cannot produce a usable slope.

    ``WeatherCurve`` clamps to ``[supply_min, supply_max]``, so a design or eco
    point outside that window would be silently flattened — reject it instead of
    storing a curve that does not mean what the user typed.
    """
    outdoor_design = _as_float(curve.get(CONF_CURVE_OUTDOOR_DESIGN))
    outdoor_stop = _as_float(curve.get(CONF_CURVE_OUTDOOR_STOP))
    supply_design = _as_float(curve.get(CONF_CURVE_SUPPLY_DESIGN))
    supply_eco = _as_float(curve.get(CONF_CURVE_SUPPLY_ECO))
    supply_min = _as_float(curve.get(CONF_CURVE_SUPPLY_MIN))
    supply_max = _as_float(curve.get(CONF_CURVE_SUPPLY_MAX))
    night = _as_float(curve.get(CONF_CURVE_NIGHT_OFFSET, 0.0))
    if night is None or not -10.0 <= night <= 0.0 or night % 0.5:
        return "invalid_curve"

    if None in (
        outdoor_design,
        outdoor_stop,
        supply_design,
        supply_eco,
        supply_min,
        supply_max,
    ):
        return "invalid_curve"

    assert outdoor_design is not None and outdoor_stop is not None
    assert supply_design is not None and supply_eco is not None
    assert supply_min is not None and supply_max is not None

    if outdoor_stop <= outdoor_design:
        return "invalid_curve"
    if supply_max <= supply_min or supply_design < supply_eco:
        return "invalid_curve"
    if not supply_min <= supply_design <= supply_max:
        return "invalid_curve"
    if not supply_min <= supply_eco <= supply_max:
        return "invalid_curve"
    return None


# ---------------------------------------------------------------------------
# Whole-form schemas shared with the config flow
# ---------------------------------------------------------------------------
def boiler_schema(config: Mapping[str, Any]) -> vol.Schema:
    """Heat-source entity plus the optional diagnostic sensors and probes.

    ``CONF_RETURN_TEMP_ENTITY`` appears once, in :data:`PROBE_ENTITY_KEYS`: it is
    the same physical strap-on return probe the ΔT engine reads, so collecting it
    twice under two different roles would let the two disagree.
    """
    boiler = config.get(CONF_BOILER_ENTITY)
    boiler_kwargs: dict[str, Any] = {}
    if boiler:
        boiler_kwargs = {
            "default": boiler,
            "description": {"suggested_value": boiler},
        }
    fields: dict[Any, Any] = {vol.Required(CONF_BOILER_ENTITY, **boiler_kwargs): climate_selector()}

    for key in BURNER_KEYS:
        marker, field = _optional_entity_field(key, config.get(key), sensor_selector())
        fields[marker] = field

    for key in BOILER_TEMPERATURE_KEYS:
        marker, field = _optional_entity_field(
            key, config.get(key), sensor_selector(device_class="temperature")
        )
        fields[marker] = field
    return vol.Schema(fields)


def verify_schema(config: Mapping[str, Any]) -> vol.Schema:
    """The three device-semantics attestations (default: not confirmed)."""
    return vol.Schema(
        {
            vol.Required(key, default=bool(config.get(key, False))): selector.BooleanSelector()
            for key in VERIFY_KEYS
        }
    )


def outdoor_schema(config: Mapping[str, Any]) -> vol.Schema:
    """Outdoor temperature source and its staleness threshold."""
    marker, field = _optional_entity_field(
        CONF_OUTDOOR_TEMP_ENTITY,
        config.get(CONF_OUTDOOR_TEMP_ENTITY),
        sensor_selector(device_class="temperature"),
    )
    stale, stale_field = number_field(
        CONF_OUTDOOR_STALE_MINUTES,
        config.get(CONF_OUTDOOR_STALE_MINUTES),
        default=float(DEFAULT_WEATHER_STALE_AFTER),
        minimum=STALE_MINUTES_LOW,
        maximum=STALE_MINUTES_HIGH,
        step=5,
        unit="min",
    )
    return vol.Schema({marker: field, stale: stale_field})


def probes_schema(config: Mapping[str, Any]) -> vol.Schema:
    """The seven V0.3 probe/delta-T thresholds (docs/INTERFACES_V0.3.md 4.5).

    Grouped by what they tune: how long a reading stays believable (stale,
    frozen), then how the ΔT verdicts are drawn (window, condensing return,
    healthy band, pair divergence).
    """
    stale, stale_field = number_field(
        CONF_PROBE_STALE_SECONDS,
        config.get(CONF_PROBE_STALE_SECONDS),
        default=float(DEFAULT_PROBE_STALE_AFTER),
        minimum=PROBE_STALE_LOW,
        maximum=PROBE_STALE_HIGH,
        step=30,
        unit="s",
    )
    frozen, frozen_field = number_field(
        CONF_PROBE_FROZEN_SECONDS,
        config.get(CONF_PROBE_FROZEN_SECONDS),
        default=float(DEFAULT_PROBE_FROZEN_AFTER),
        minimum=PROBE_FROZEN_LOW,
        maximum=PROBE_FROZEN_HIGH,
        step=60,
        unit="s",
    )
    window, window_field = number_field(
        CONF_DELTA_T_WINDOW_SECONDS,
        config.get(CONF_DELTA_T_WINDOW_SECONDS),
        default=float(DEFAULT_DELTA_T_WINDOW),
        minimum=DELTA_T_WINDOW_LOW,
        maximum=DELTA_T_WINDOW_HIGH,
        step=300,
        unit="s",
    )
    condensing, condensing_field = number_field(
        CONF_CONDENSING_RETURN_C,
        config.get(CONF_CONDENSING_RETURN_C),
        default=float(DEFAULT_CONDENSING_RETURN_C),
        minimum=CONDENSING_RETURN_LOW,
        maximum=CONDENSING_RETURN_HIGH,
        step=1,
        unit="°C",
        mode=selector.NumberSelectorMode.SLIDER,
    )
    healthy_min, healthy_min_field = number_field(
        CONF_DELTA_T_HEALTHY_MIN,
        config.get(CONF_DELTA_T_HEALTHY_MIN),
        default=float(DEFAULT_DELTA_T_HEALTHY_MIN),
        minimum=DELTA_T_LOW,
        maximum=DELTA_T_HIGH,
        step=0.5,
        unit="°C",
        mode=selector.NumberSelectorMode.SLIDER,
    )
    healthy_max, healthy_max_field = number_field(
        CONF_DELTA_T_HEALTHY_MAX,
        config.get(CONF_DELTA_T_HEALTHY_MAX),
        default=float(DEFAULT_DELTA_T_HEALTHY_MAX),
        minimum=DELTA_T_LOW,
        maximum=DELTA_T_HIGH,
        step=0.5,
        unit="°C",
        mode=selector.NumberSelectorMode.SLIDER,
    )
    divergence, divergence_field = number_field(
        CONF_PROBE_MAX_DIVERGENCE,
        config.get(CONF_PROBE_MAX_DIVERGENCE),
        default=float(DEFAULT_PROBE_MAX_DIVERGENCE),
        minimum=DIVERGENCE_LOW,
        maximum=DIVERGENCE_HIGH,
        step=0.5,
        unit="°C",
    )
    return vol.Schema(
        {
            stale: stale_field,
            frozen: frozen_field,
            window: window_field,
            condensing: condensing_field,
            healthy_min: healthy_min_field,
            healthy_max: healthy_max_field,
            divergence: divergence_field,
        }
    )


def validate_delta_t_range(config: Mapping[str, Any]) -> str | None:
    """Return ``invalid_delta_t_range`` when the healthy band is inverted.

    ``healthy_min >= healthy_max`` would make every settled ΔT either "low flow"
    or "high flow" and never "ok", so the verdict would be permanently wrong
    rather than merely misconfigured. Rejected at the form, exactly like the
    weather curve's own range check.
    """
    healthy_min = _as_float(config.get(CONF_DELTA_T_HEALTHY_MIN))
    healthy_max = _as_float(config.get(CONF_DELTA_T_HEALTHY_MAX))
    if healthy_min is None or healthy_max is None:
        return "invalid_delta_t_range"
    if healthy_min >= healthy_max:
        return "invalid_delta_t_range"
    return None


def diagnostics_schema(config: Mapping[str, Any]) -> vol.Schema:
    """Short-cycle threshold and recovery timings."""
    short_cycle, short_cycle_field = number_field(
        CONF_SHORT_CYCLE_SECONDS,
        config.get(CONF_SHORT_CYCLE_SECONDS),
        default=float(DEFAULT_SHORT_CYCLE_SECONDS),
        minimum=SHORT_CYCLE_LOW,
        maximum=SHORT_CYCLE_HIGH,
        step=10,
        unit="s",
    )
    grace, grace_field = number_field(
        CONF_STARTUP_GRACE,
        config.get(CONF_STARTUP_GRACE),
        default=float(DEFAULT_STARTUP_GRACE),
        minimum=GRACE_LOW,
        maximum=GRACE_HIGH,
        step=10,
        unit="s",
    )
    audit, audit_field = number_field(
        CONF_PERIODIC_AUDIT,
        config.get(CONF_PERIODIC_AUDIT),
        default=float(DEFAULT_PERIODIC_AUDIT),
        minimum=AUDIT_LOW,
        maximum=AUDIT_HIGH,
        step=60,
        unit="s",
    )
    return vol.Schema({short_cycle: short_cycle_field, grace: grace_field, audit: audit_field})


def energy_schema(config: Mapping[str, Any]) -> vol.Schema:
    """Gas metering and degree-day settings.

    Two fields, both optional in effect. An empty gas meter switches the whole
    feature off - no entities are created and no state is read - so a system
    without a meter is unaffected by its existence.

    "Empty" means ``None``, which is what the entity picker submits when nothing
    is selected. An empty string is rejected, exactly as it is for the six other
    optional entity fields in this integration; the UI never produces one, and
    special-casing it here would make this field behave unlike the rest.
    """
    gas_meter, gas_meter_field = _optional_entity_field(
        CONF_GAS_METER_ENTITY,
        config.get(CONF_GAS_METER_ENTITY),
        sensor_selector(),
    )
    base, base_field = number_field(
        CONF_DEGREE_DAY_BASE_C,
        config.get(CONF_DEGREE_DAY_BASE_C),
        default=float(DEFAULT_DEGREE_DAY_BASE_C),
        minimum=DEGREE_DAY_BASE_LOW,
        maximum=DEGREE_DAY_BASE_HIGH,
        step=0.1,
        unit="\u00b0C",
    )
    return vol.Schema({gas_meter: gas_meter_field, base: base_field})


def zone_detail_schema(zone: Mapping[str, Any]) -> vol.Schema:
    """Fields of one room's strategy editor."""
    min_temp, min_field = number_field(
        CONF_ZONE_MIN_TEMP,
        zone.get(CONF_ZONE_MIN_TEMP),
        default=float(DEFAULT_MIN_TEMP),
        minimum=ZONE_TEMP_MIN,
        maximum=ZONE_TEMP_MAX,
        step=0.5,
        unit="°C",
        mode=selector.NumberSelectorMode.SLIDER,
    )
    max_temp, max_field = number_field(
        CONF_ZONE_MAX_TEMP,
        zone.get(CONF_ZONE_MAX_TEMP),
        default=float(DEFAULT_MAX_TEMP),
        minimum=ZONE_TEMP_MIN,
        maximum=ZONE_TEMP_MAX,
        step=0.5,
        unit="°C",
        mode=selector.NumberSelectorMode.SLIDER,
    )
    step_key, step_field = number_field(
        CONF_ZONE_STEP,
        zone.get(CONF_ZONE_STEP),
        default=float(DEFAULT_TARGET_STEP),
        minimum=ZONE_STEP_LOW,
        maximum=ZONE_STEP_HIGH,
        step=0.1,
        unit="°C",
    )
    tolerance, tolerance_field = number_field(
        CONF_ZONE_TOLERANCE,
        zone.get(CONF_ZONE_TOLERANCE),
        default=float(DEFAULT_ZONE_TOLERANCE),
        minimum=TOLERANCE_LOW,
        maximum=TOLERANCE_HIGH,
        step=0.05,
        unit="°C",
    )
    minutes, minutes_field = number_field(
        CONF_ZONE_OVERRIDE_MINUTES,
        zone.get(CONF_ZONE_OVERRIDE_MINUTES),
        default=float(DEFAULT_OVERRIDE_MINUTES),
        minimum=0,
        maximum=OVERRIDE_MINUTES_MAX,
        step=5,
        unit="min",
    )
    return vol.Schema(
        {
            vol.Required(
                CONF_ZONE_NAME,
                default=str(zone.get(CONF_ZONE_NAME) or ""),
                description={"suggested_value": zone.get(CONF_ZONE_NAME)},
            ): selector.TextSelector(),
            vol.Required(
                CONF_ZONE_MODE,
                default=str(zone.get(CONF_ZONE_MODE) or ZONE_MODE_AUTO),
            ): zone_mode_selector(),
            min_temp: min_field,
            max_temp: max_field,
            step_key: step_field,
            tolerance: tolerance_field,
            vol.Required(
                CONF_ZONE_OVERRIDE_POLICY,
                default=str(zone.get(CONF_ZONE_OVERRIDE_POLICY) or OVERRIDE_NEXT_SCHEDULE),
            ): override_policy_selector(),
            minutes: minutes_field,
            vol.Required(
                CONF_ZONE_COLD_ADJUSTMENT,
                default=bool(zone.get(CONF_ZONE_COLD_ADJUSTMENT, False)),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_ZONE_AUX_LOAD,
                default=bool(zone.get(CONF_ZONE_AUX_LOAD, False)),
            ): selector.BooleanSelector(),
        }
    )


def heat_source_schema(config: Mapping[str, Any]) -> vol.Schema:
    """Shared heat-source bindings, curve, feedback and verification fields."""
    reminder_key, reminder_field = _optional_entity_field(
        CONF_HEATING_REMINDER_WEATHER_ENTITY,
        config.get(CONF_HEATING_REMINDER_WEATHER_ENTITY),
        selector.EntitySelector(
            selector.EntitySelectorConfig(
                filter=selector.EntityFilterSelectorConfig(
                    domain="weather",
                    supported_features=["weather.WeatherEntityFeature.FORECAST_DAILY"],
                )
            )
        ),
    )
    feedback = config.get(CONF_WEATHER_FEEDBACK_ENABLED, LEGACY_WEATHER_FEEDBACK_ENABLED)
    max_trim = config.get(CONF_WEATHER_FEEDBACK_MAX_TRIM, DEFAULT_WEATHER_FEEDBACK_MAX_TRIM)
    trim_key, trim_field = number_field(
        CONF_WEATHER_FEEDBACK_MAX_TRIM,
        max_trim,
        default=DEFAULT_WEATHER_FEEDBACK_MAX_TRIM,
        minimum=1.0,
        maximum=6.0,
        step=0.5,
        unit="°C",
        mode=selector.NumberSelectorMode.SLIDER,
    )
    return vol.Schema(
        {
            **boiler_schema(config).schema,
            vol.Required(
                CONF_BURNER_CONFIRMED,
                default=config.get(CONF_BURNER_CONFIRMED, burner_confirmed_at(config) is not None),
            ): _StrictBooleanSelector(),
            **outdoor_schema(config).schema,
            reminder_key: reminder_field,
            vol.Required(
                CONF_WEATHER_MODE,
                default=config.get(CONF_WEATHER_MODE) or default_weather_mode(config),
            ): weather_mode_selector(),
            **curve_schema(config).schema,
            vol.Required(CONF_WEATHER_FEEDBACK_ENABLED, default=feedback): _StrictBooleanSelector(),
            trim_key: trim_field,
            **verify_schema(config).schema,
        }
    )


# ---------------------------------------------------------------------------
# Options flow
# ---------------------------------------------------------------------------
class ClimatePilotOptionsFlow(OptionsFlowWithReload):
    """Edit rooms, strategies, heat source and diagnostics of the one entry.

    A loaded entry is saved and reloaded under the panel's switch lock. An
    unloaded entry still uses the standard Home Assistant options flow.
    """

    def __init__(self) -> None:
        """Initialise per-run scratch state (no hass access is possible here)."""
        self._working: dict[str, Any] | None = None
        self._original: dict[str, Any] = {}
        self._revision = ""
        self._retry_busy = False
        self._zone_id: str | None = None

    # -- configuration access ------------------------------------------
    @property
    def config(self) -> dict[str, Any]:
        """The merged configuration this flow edits.

        A deepcopy is essential: a step may abort or fail validation, and the
        entry's own mapping must never be mutated as a side effect.
        """
        if self._working is None:
            entry = self.config_entry
            self._original = {**entry.data, **entry.options}
            self._revision = entry.modified_at.isoformat()
            self._working = deepcopy(self._original)
        return self._working

    def _refresh_draft(self) -> bool:
        """Keep edits to unchanged fields. Require review for concurrent edits."""
        entry = self.config_entry
        latest = {**entry.data, **entry.options}
        changed = {
            key
            for key in latest.keys() | self._original.keys()
            if latest.get(key) != self._original.get(key)
        }
        draft = self.config
        if (
            _burner_binding(latest) != _burner_binding(self._original)
            or CONF_BURNER_CONFIRMATION in changed
        ):
            draft.pop(CONF_BURNER_CONFIRMED, None)
            # A check in the draft belongs to the device shown on that form.
            if CONF_BOILER_ENTITY in changed or draft.get(CONF_BOILER_ENTITY) != latest.get(
                CONF_BOILER_ENTITY
            ):
                changed.update(VERIFY_KEYS)
            changed.update(_burner_binding(latest))
        for key in changed:
            if key in latest:
                draft[key] = deepcopy(latest[key])
            else:
                draft.pop(key, None)
        self._original = latest
        self._revision = entry.modified_at.isoformat()
        return self._retry_busy and changed == {CONF_CONTROL_MODE}

    async def _save(self, step: str) -> ConfigFlowResult:
        """Do not allow a settings reload to interrupt a heating switch."""
        from .panel_settings import async_save_options, heating_busy
        from .settings_schema import check_companion

        entry = self.config_entry
        failure = None
        stale = self._revision != entry.modified_at.isoformat()
        if entry.state is not ConfigEntryState.NOT_LOADED and heating_busy(
            self.hass, entry.entry_id
        ):
            failure = "busy"
        elif (
            stale
            and (self._retry_busy or entry.state is ConfigEntryState.NOT_LOADED)
            and not self._refresh_draft()
        ):
            failure = "revision_conflict"
        if not failure and step in (STEP_ZONES, STEP_SCHEDULE) and needs_weather_slot(self.config):
            # Retrying after a rejected removal must retain the original room
            # identities, weather slots and sun exposure settings.
            self.config[CONF_ZONES] = deepcopy(zone_entries(self._original))
            failure = "daytime_schedule_required"
        if not failure:
            options = deepcopy(self.config)
            update_burner_confirmation(self._original, options)
            try:
                check_companion(self.hass, self._original, options)
            except ValueError:
                self._working = deepcopy(self._original)
                failure = "companion_conflict"
        if not failure:
            if entry.state is ConfigEntryState.NOT_LOADED:
                return self.async_create_entry(title="", data=options)
            error = await async_save_options(self.hass, entry, self._revision, options)
            if error is None:
                # The HA options manager skips its own update/reload for data=None.
                return self.async_create_entry(title="", data=None)  # type: ignore[arg-type]
            failure = error[0]
            if failure == "revision_conflict":
                self._refresh_draft()
        self._retry_busy = failure == "busy"
        form = await getattr(self, f"async_step_{step}")()
        form["errors"] = {"base": failure}
        return form

    # -- menu ----------------------------------------------------------
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the settings menu."""
        return self.async_show_menu(step_id=STEP_INIT, menu_options=MENU_OPTIONS)

    # -- zones ---------------------------------------------------------
    async def async_step_zones(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Add or remove the coordinated room thermostats."""
        config = self.config
        errors: dict[str, str] = {}

        if user_input is not None:
            selected = [e for e in (user_input.get(CONF_ZONES) or []) if e]
            errors = zone_selection_errors(self.hass, selected, config.get(CONF_BOILER_ENTITY))
            if not errors:
                self._replace_zones(selected)
                return await self._save(STEP_ZONES)

        current = zone_entity_ids(config)
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_ZONES,
                    default=current,
                    description={"suggested_value": current},
                ): vol.Any(None, climate_selector(multiple=True))
            }
        )
        return self.async_show_form(step_id=STEP_ZONES, data_schema=schema, errors=errors)

    def _replace_zones(self, selected: list[str]) -> None:
        """Keep the options of surviving rooms and default the new ones."""
        assert self._working is not None
        existing = {
            str(zone[CONF_ZONE_ENTITY]): zone
            for zone in zone_entries(self._working)
            if zone.get(CONF_ZONE_ENTITY)
        }
        taken = {zone[CONF_ZONE_ID] for zone in existing.values() if zone.get(CONF_ZONE_ID)}
        zones: list[dict[str, Any]] = []
        for entity_id in selected:
            zone = existing.get(entity_id)
            if zone is None:
                zone = default_zone_config(self.hass, entity_id, taken)
            taken.add(str(zone.get(CONF_ZONE_ID) or ""))
            zones.append(zone)
        self._working[CONF_ZONES] = zones

    # -- strategies ----------------------------------------------------
    async def async_step_strategies(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the room whose strategy is edited next."""
        choices = zone_choices(self.config)
        if not choices:
            # Nothing to tune yet — send the user where rooms are added.
            return await self.async_step_zones()

        if user_input is not None:
            self._zone_id = str(user_input[CONF_ZONE_ID])
            return await self.async_step_zone_menu()

        schema = vol.Schema(
            {
                vol.Required(CONF_ZONE_ID): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=choices,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(step_id=STEP_STRATEGIES, data_schema=schema)

    async def async_step_zone_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose between the strategy fields and the daily schedule."""
        if self._selected_zone() is None:
            return await self.async_step_strategies()
        return self.async_show_menu(step_id=STEP_ZONE_MENU, menu_options=ZONE_MENU_OPTIONS)

    async def async_step_zone_detail(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit name, mode, range, step, tolerance and override policy."""
        zone = self._selected_zone()
        if zone is None:
            return await self.async_step_strategies()

        errors: dict[str, str] = {}
        if user_input is not None:
            minimum = float(user_input[CONF_ZONE_MIN_TEMP])
            maximum = float(user_input[CONF_ZONE_MAX_TEMP])
            if minimum >= maximum:
                errors["base"] = "invalid_range"
            else:
                zone.update(
                    {
                        CONF_ZONE_NAME: str(user_input[CONF_ZONE_NAME]).strip()
                        or str(zone.get(CONF_ZONE_ID)),
                        CONF_ZONE_MODE: str(user_input[CONF_ZONE_MODE]),
                        CONF_ZONE_MIN_TEMP: minimum,
                        CONF_ZONE_MAX_TEMP: maximum,
                        CONF_ZONE_STEP: float(user_input[CONF_ZONE_STEP]),
                        CONF_ZONE_TOLERANCE: float(user_input[CONF_ZONE_TOLERANCE]),
                        CONF_ZONE_OVERRIDE_POLICY: str(user_input[CONF_ZONE_OVERRIDE_POLICY]),
                        CONF_ZONE_OVERRIDE_MINUTES: int(user_input[CONF_ZONE_OVERRIDE_MINUTES]),
                        CONF_ZONE_COLD_ADJUSTMENT: bool(user_input[CONF_ZONE_COLD_ADJUSTMENT]),
                        CONF_ZONE_AUX_LOAD: bool(user_input[CONF_ZONE_AUX_LOAD]),
                    }
                )
                return await self._save(STEP_ZONE_DETAIL)

        return self.async_show_form(
            step_id=STEP_ZONE_DETAIL,
            data_schema=zone_detail_schema(zone),
            errors=errors,
        )

    # -- schedule ------------------------------------------------------
    async def async_step_schedule(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the daily schedule as ``HH:MM=温度`` text."""
        zone = self._selected_zone()
        if zone is None:
            return await self.async_step_strategies()

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                slots = parse_schedule_text(user_input.get(CONF_ZONE_SLOTS))
            except ScheduleFormatError as err:
                _LOGGER.debug("climatepilot: rejected schedule item %r", err)
                errors[CONF_ZONE_SLOTS] = "invalid_schedule"
            else:
                if user_input.get(CONF_ZONE_SLOTS) != zone_schedule_text(zone):
                    zone[CONF_ZONE_SCHEDULE] = schedule_config(slots)
                    if not any(slot.weather for slot in slots):
                        zone.pop("sun_exposed", None)
                return await self._save(STEP_SCHEDULE)

        current = zone_schedule_text(zone)
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_ZONE_SLOTS,
                    default=current,
                    description={"suggested_value": current},
                ): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True, type=selector.TextSelectorType.TEXT)
                )
            }
        )
        return self.async_show_form(step_id=STEP_SCHEDULE, data_schema=schema, errors=errors)

    def _selected_zone(self) -> dict[str, Any] | None:
        """Return the room chosen in the strategies step, if it still exists."""
        if self._zone_id is None:
            return None
        return find_zone(self.config, self._zone_id)

    # -- heat source ---------------------------------------------------
    async def async_step_heat_source(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the boiler, its sensors, the curve and the attestations."""
        config = self.config
        errors: dict[str, str] = {}
        feedback = config.get(CONF_WEATHER_FEEDBACK_ENABLED, LEGACY_WEATHER_FEEDBACK_ENABLED)
        max_trim = config.get(CONF_WEATHER_FEEDBACK_MAX_TRIM, DEFAULT_WEATHER_FEEDBACK_MAX_TRIM)

        if user_input is not None:
            boiler = user_input[CONF_BOILER_ENTITY]
            boiler_error = error_key_for_climate(self.hass, boiler)
            curve = curve_from_input(user_input)
            curve_error = validate_curve(curve)
            enabled = user_input.get(CONF_WEATHER_FEEDBACK_ENABLED, feedback)
            trim = _as_float(user_input.get(CONF_WEATHER_FEEDBACK_MAX_TRIM, max_trim))
            if not isinstance(enabled, bool):
                errors[CONF_WEATHER_FEEDBACK_ENABLED] = "invalid_feedback"
            if trim is None or not 1.0 <= trim <= 6.0 or trim % 0.5:
                errors[CONF_WEATHER_FEEDBACK_MAX_TRIM] = "invalid_feedback"
            if boiler_error:
                errors[CONF_BOILER_ENTITY] = boiler_error
            errors.update(burner_errors(self.hass, {**config, **user_input}, self._original))
            if curve_error:
                errors["base"] = curve_error

            outdoor = user_input.get(CONF_OUTDOOR_TEMP_ENTITY) or None
            if outdoor is not None and self.hass.states.get(outdoor) is None:
                errors[CONF_OUTDOOR_TEMP_ENTITY] = "outdoor_not_found"
            reminder = user_input.get(CONF_HEATING_REMINDER_WEATHER_ENTITY) or None
            if (
                reminder is not None
                and reminder != config.get(CONF_HEATING_REMINDER_WEATHER_ENTITY)
                and not supports_daily_forecast(self.hass, reminder)
            ):
                errors[CONF_HEATING_REMINDER_WEATHER_ENTITY] = "invalid_reminder_weather"

            if not errors:
                same_boiler = boiler == config.get(CONF_BOILER_ENTITY)
                config[CONF_BOILER_ENTITY] = boiler
                config[CONF_BURNER_CONFIRMED] = same_boiler and user_input.get(
                    CONF_BURNER_CONFIRMED
                )
                for key in BOILER_SENSOR_KEYS:
                    config[key] = user_input.get(key) or None
                config[CONF_OUTDOOR_TEMP_ENTITY] = outdoor
                config[CONF_HEATING_REMINDER_WEATHER_ENTITY] = reminder
                config[CONF_OUTDOOR_STALE_MINUTES] = float(user_input[CONF_OUTDOOR_STALE_MINUTES])
                config[CONF_WEATHER_MODE] = str(user_input[CONF_WEATHER_MODE])
                config[CONF_WEATHER_FEEDBACK_ENABLED] = enabled
                config[CONF_WEATHER_FEEDBACK_MAX_TRIM] = trim
                config[CONF_WEATHER_CURVE] = curve
                for key in VERIFY_KEYS:
                    config[key] = same_boiler and bool(user_input.get(key, False))
                return await self._save(STEP_HEAT_SOURCE)

        schema = heat_source_schema(config)
        return self.async_show_form(step_id=STEP_HEAT_SOURCE, data_schema=schema, errors=errors)

    # -- probes --------------------------------------------------------
    async def async_step_probes(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Edit the V0.3 probe and delta-T thresholds."""
        config = self.config

        if user_input is not None:
            candidate = {key: float(user_input[key]) for key in PROBE_THRESHOLD_KEYS}
            error = validate_delta_t_range(candidate)
            if error:
                # Re-render with the submitted values still selected, so the user
                # can see which pair was rejected instead of retyping everything.
                return self.async_show_form(
                    step_id=STEP_PROBES,
                    data_schema=probes_schema({**config, **candidate}),
                    errors={"base": error},
                )
            config.update(candidate)
            return await self._save(STEP_PROBES)

        return self.async_show_form(step_id=STEP_PROBES, data_schema=probes_schema(config))

    # -- diagnostics ---------------------------------------------------
    async def async_step_diagnostics(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the short-cycle threshold and the recovery timings."""
        config = self.config
        if user_input is not None:
            config[CONF_SHORT_CYCLE_SECONDS] = float(user_input[CONF_SHORT_CYCLE_SECONDS])
            config[CONF_STARTUP_GRACE] = float(user_input[CONF_STARTUP_GRACE])
            config[CONF_PERIODIC_AUDIT] = float(user_input[CONF_PERIODIC_AUDIT])
            return await self._save(STEP_DIAGNOSTICS)

        return self.async_show_form(
            step_id=STEP_DIAGNOSTICS, data_schema=diagnostics_schema(config)
        )

    # -- energy ---------------------------------------------------------
    async def async_step_energy(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Edit the gas meter and the degree-day base temperature.

        Clearing the meter stores ``None`` rather than an empty string, so the
        coordinator has one unambiguous "off" value to test. The schema rejects
        ``""`` before this runs, matching the other optional entity fields.
        """
        config = self.config

        if user_input is not None:
            meter = user_input.get(CONF_GAS_METER_ENTITY)
            config[CONF_GAS_METER_ENTITY] = str(meter) if meter else None
            config[CONF_DEGREE_DAY_BASE_C] = float(
                user_input.get(CONF_DEGREE_DAY_BASE_C, DEFAULT_DEGREE_DAY_BASE_C)
            )
            return await self._save(STEP_ENERGY)

        return self.async_show_form(step_id=STEP_ENERGY, data_schema=energy_schema(config))


__all__ = [
    "BOILER_SENSOR_KEYS",
    "BOILER_TEMPERATURE_KEYS",
    "CURVE_FIELD_KEYS",
    "MENU_OPTIONS",
    "PROBE_ENTITY_KEYS",
    "PROBE_THRESHOLD_KEYS",
    "STEP_DIAGNOSTICS",
    "STEP_HEAT_SOURCE",
    "STEP_INIT",
    "STEP_PROBES",
    "STEP_SCHEDULE",
    "STEP_STRATEGIES",
    "STEP_ZONES",
    "STEP_ZONE_DETAIL",
    "STEP_ZONE_MENU",
    "VERIFY_KEYS",
    "ZONE_MENU_OPTIONS",
    "ClimatePilotOptionsFlow",
    "ScheduleFormatError",
    "climate_selector",
    "control_mode_selector",
    "curve_defaults",
    "curve_from_input",
    "curve_schema",
    "default_zone_config",
    "diagnostics_schema",
    "energy_schema",
    "error_key_for_climate",
    "find_zone",
    "format_schedule_text",
    "heat_source_schema",
    "number_field",
    "outdoor_schema",
    "parse_schedule_text",
    "probes_schema",
    "schedule_config",
    "validate_curve",
    "validate_delta_t_range",
    "verify_schema",
    "weather_mode_selector",
    "zone_choices",
    "zone_detail_schema",
    "zone_entity_ids",
    "zone_entries",
    "zone_schedule_text",
    "zone_selection_errors",
]
