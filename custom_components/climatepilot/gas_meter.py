"""Identify whole-house gas inputs by HA meter metadata, independent of labels."""

from __future__ import annotations

from datetime import datetime, timedelta
from math import isfinite

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN


def _gas(state: State | None) -> bool:
    if state is None:
        return False
    attrs = state.attributes
    return (
        attrs.get("device_class") == "gas"
        and attrs.get("state_class") == "total_increasing"
        and attrs.get("unit_of_measurement") in ("m³", "m3")
    )


def cumulative_source(hass: HomeAssistant, selected: str | None) -> str | None:
    """Resolve the persistent meter identity even before its first state at startup."""
    if not selected:
        return None
    registry = hass.data.get(er.DATA_REGISTRY)
    item = registry.async_get(selected) if registry else None
    if not item or item.platform != "utility_meter":
        return selected  # Preserve existing manually configured cumulative meters.
    entry = (
        hass.config_entries.async_get_entry(item.config_entry_id) if item.config_entry_id else None
    )
    if entry is None or entry.domain != "utility_meter":
        return None
    opts = entry.options
    if (
        opts.get("cycle") != "daily"
        or opts.get("offset")
        or opts.get("tariffs")
        or opts.get("delta_values")
        or opts.get("net_consumption")
        or not isinstance(opts.get("source"), str)
    ):
        return None
    source = er.async_resolve_entity_id(registry, opts["source"])
    if not source or not source.startswith("sensor.") or source == selected:
        return None
    parent = registry.async_get(source)
    if parent and parent.platform in ("utility_meter", DOMAIN):
        return None
    return source


def meter_kind(hass: HomeAssistant, state: State) -> str | None:
    """Offer only gas counters and daily helpers whose parent is a gas counter."""
    if not _gas(state):
        return None
    registry = hass.data.get(er.DATA_REGISTRY)
    item = registry.async_get(state.entity_id) if registry else None
    if item and (item.platform == DOMAIN or item.disabled_by):
        return None
    source = cumulative_source(hass, state.entity_id)
    if not source:
        return None
    if source != state.entity_id:
        parent = hass.states.get(source)
        return "daily" if parent and meter_kind(hass, parent) == "total" else None
    if any(
        state.attributes.get(k) is not None for k in ("next_reset", "last_reset", "last_period")
    ):
        return None
    return "total"


def daily_value(state: State | None, now: datetime) -> float | None:
    """A late midnight reset must not expose yesterday's reading as today's usage."""
    if state is None or not _gas(state):
        return None
    today = dt_util.as_local(now).date()
    attrs = state.attributes
    if reset := attrs.get("last_reset"):
        start = dt_util.parse_datetime(str(reset))
        if not start or not start.tzinfo or start > now or dt_util.as_local(start).date() != today:
            return None
    elif end := attrs.get("next_reset"):
        # A newly created utility meter may not have reset for the first time yet.
        stop = dt_util.parse_datetime(str(end))
        if (
            not stop
            or not stop.tzinfo
            or dt_util.as_local(stop).date() != today + timedelta(days=1)
        ):
            return None
    else:
        return None
    try:
        value = float(state.state)
    except (TypeError, ValueError):
        return None
    return round(value, 3) if isfinite(value) and value >= 0 else None
