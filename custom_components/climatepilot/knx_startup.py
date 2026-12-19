"""Bounded, read-only recovery of missing KNX thermostat targets at HA startup."""

from __future__ import annotations

import asyncio
import logging
import re
from asyncio import sleep
from typing import NamedTuple

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .climate_adapter import ClimateAdapter
from .const import HVAC_MODE_HEAT, STATE_UNAVAILABLE, STATE_UNKNOWN
from .models import ZoneState

_LOGGER = logging.getLogger(__name__)

# KNX YAML climate unique_id: room state, target state, target write, shift write.
_GROUP = r"(?:[0-9]|[12][0-9]|3[01])/[0-7]/(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])"
_CLIMATE = re.compile(rf"{_GROUP}_(?P<target>{_GROUP})(?:_(?:{_GROUP}|None)){{2}}")


class TargetBinding(NamedTuple):
    config_entry_id: str
    unique_id: str
    address: str


def knx_target_binding(hass: HomeAssistant, entity_id: str) -> TargetBinding | None:
    """Only the target *state* group is a valid read destination."""
    registry = hass.data.get(er.DATA_REGISTRY)
    entry = registry.async_get(entity_id) if registry and entity_id.startswith("climate.") else None
    if not entry or entry.platform != "knx" or not entry.config_entry_id or entry.disabled_by:
        return None
    match = _CLIMATE.fullmatch(entry.unique_id)
    if not match or match["target"] == "0/0/0":
        return None
    return TargetBinding(entry.config_entry_id, entry.unique_id, match["target"])


async def async_read_missing_targets(adapter: ClimateAdapter, zones: dict[str, ZoneState]) -> None:
    """Let HA process replies normally. A successful read call only queues a telegram."""
    hass = adapter.hass
    pending = {
        zone_id: (zone.entity_id, binding)
        for zone_id, zone in zones.items()
        if zone.actual_setpoint is None and (binding := knx_target_binding(hass, zone.entity_id))
    }
    # Space out reads during startup bus traffic. Allow a final response window.
    for attempt, delay in enumerate((15, 30, 45, 5), start=1):
        if not pending:
            return
        await sleep(delay)
        sent = set()
        for zone_id, (entity_id, binding) in list(pending.items()):
            if hass.is_stopping:
                return
            zone = zones.get(zone_id)
            if (
                zone is None
                or zone.entity_id != entity_id
                or zone.actual_setpoint is not None
                or knx_target_binding(hass, entity_id) != binding
            ):
                del pending[zone_id]
                continue
            state = adapter.snapshot(entity_id)
            if state.state in (None, STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            if state.temperature is not None:
                del pending[zone_id]
                continue
            if state.state != HVAC_MODE_HEAT or binding.address in sent:
                continue
            if attempt == 4:
                _LOGGER.warning("KNX startup target still missing for %s after retries", entity_id)
                continue
            if not hass.services.has_service("knx", "read"):
                continue
            sent.add(binding.address)
            try:
                async with asyncio.timeout(3):
                    await hass.services.async_call(
                        "knx", "read", {"address": binding.address}, blocking=True
                    )
            except Exception as err:
                _LOGGER.warning("KNX target read %d failed for %s: %s", attempt, entity_id, err)
