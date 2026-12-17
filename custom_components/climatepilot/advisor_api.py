"""Per-request projection of private room data for the ClimatePilot panel."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import ClimatePilotCoordinator

_LOGGER = logging.getLogger(__name__)


class RoomAccess:
    """Resolve room sources for one response. Never cache across requests."""

    def __init__(self, co: ClimatePilotCoordinator, user: Any) -> None:
        self._permissions = getattr(user, "permissions", None)
        self._registry = entity_registry.async_get(co.hass)
        self._system_id = co.system_id
        self.visible = {
            key
            for key, zone in co.zones.items()
            if self.sensor_readable(f"{key}_effective_setpoint")
            and self.can_read(zone.entity_id)
            and (not zone.hvac_action_entity or self.can_read(zone.hvac_action_entity))
        }
        self.system = self.sensor_readable("heating_state")
        self.full = bool(self.visible) and self.visible == co.zones.keys()
        self.admin_details = bool(user.is_admin and self.system and self.full)

    def can_read(self, entity: str | None) -> bool:
        return bool(
            entity and self._permissions and self._permissions.check_entity(entity, POLICY_READ)
        )

    def sensor_readable(self, key: str) -> bool:
        entity = self._registry.async_get_entity_id("sensor", DOMAIN, f"{self._system_id}_{key}")
        return self.can_read(entity)


def public_heating_controls(controls: dict[str, Any]) -> dict[str, Any]:
    """Keep retry metadata and the failure category without room names or IDs."""
    if controls["phase"] != "error":
        return dict(controls)
    cause = (controls.get("message") or "").partition(" · ")[0]
    message = {
        "未确认开关状态": "未确认开关状态 · 请核对设备回读后重试",
        "开关下发失败": "开关下发失败 · 请核对设备后重试",
        "锅炉未确认停止": "锅炉未确认停止 · 房间保持开启 · 请检查热源",
        "锅炉由外部开启": "锅炉由外部开启 · 请核对原主控后再关房间",
        "房间记忆保存失败": "房间记忆保存失败 · 未关闭温控器 · 请检查存储后重试",
    }.get(cause, "采暖开关操作未完成 · 请核对设备状态后重试")
    return {**controls, "message": message}


def _project(co: ClimatePilotCoordinator, user: Any) -> dict[str, Any]:
    """Compute and return synchronously. No cached ACL results across requests."""
    now = co._now()
    access = RoomAccess(co, user)
    can_read, sensor_readable = access.can_read, access.sensor_readable
    visible, system, full = access.visible, access.system, access.full
    # This portion remains available even when observation, storage or analysis fails.
    controls = co.heating_controls
    result = {
        "entry_id": co.system_id,
        "advisor_revision": co.advisor_revision,
        "error": None,
        "overview": (co.heat_summary if full else co.public_heat_summary) if system else "",
        "switch_revision": controls["revision"] if system else None,
        "switch_error": controls["message"]
        if (access.admin_details and controls["phase"] == "error")
        else None,
        "timeline": [],
        "zone_sources": {k: co.setpoint_source(k) for k in visible},
        "zone_reason_codes": {k: list(co.zones[k].reason_codes) for k in visible},
        "combinations": co.named_combinations()
        if full and sensor_readable("combinations_24h")
        else None,
        "combination_coverage_complete": bool(full and co.combination_coverage_complete),
        "heating_since": None,
        "rooms": {},
        "days": [],
        "items": [],
        "short": {},
    }
    advisor = co.advisor
    if advisor and advisor.since is not None and can_read(co.burner_entity):
        result["heating_since"] = advisor.since.isoformat()
    if system:
        for event in reversed(co.timeline):
            category = event["category"]
            # A named system event (including a heat-state explanation) can involve
            # more rooms than its payload lists. Require the entire scope.
            named = full or (category == "manual_override" and event.get("zone_id") in visible)
            if category == "burner":
                start = event.get("heating_started_at")
                named = bool(
                    result["heating_since"]
                    and advisor
                    and start
                    and event.get("kind") == "heating"
                    and datetime.fromisoformat(start) >= advisor.since
                )
            result["timeline"].append(dict(event) if named else co.public_event(event))
            if len(result["timeline"]) >= 15:
                break

    if advisor:
        try:
            result.update(
                advisor.report(
                    now,
                    visible,
                    can_read,
                    can_advise=bool(
                        full
                        and system
                        and can_read(co.boiler_entity)
                        and can_read(co.outdoor_entity)
                        and can_read(co.burner_entity)
                    ),
                )
            )
        except Exception:
            _LOGGER.exception("Heating advisor report failed")
            result["error"] = "助手暂不可用"
    else:
        result["error"] = "助手暂不可用"
    for key in visible:
        slot = co.zone_schedule(key).active_slot(now)
        result["rooms"].setdefault(key, {}).update(
            name=co.zones[key].name or key,
            plan=slot.setpoint if slot is not None else None,
            legacy_comfort=sensor_readable(f"{key}_comfort_verdict")
            and co.comfort_source_trusted(key),
        )
    return result


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/advisor/get", vol.Optional("entry_id"): str}
)
@callback
def advisor_get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Resolve the loaded entry and project using this connection's current user."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if len(entries) != 1 or msg.get("entry_id", entries[0].entry_id) != entries[0].entry_id:
        connection.send_error(msg["id"], "no_entry", "采暖配置不可用 · 请刷新页面")
        return
    co = hass.data.get(DOMAIN, {}).get(entries[0].entry_id)
    if not co or co._unloaded:
        connection.send_error(msg["id"], "no_entry", "采暖配置正在重载")
        return
    connection.send_result(msg["id"], _project(co, connection.user))


@callback
def async_register_advisor(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, advisor_get)
