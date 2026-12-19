"""Admin-only sidebar settings and heating controls."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .advisor_api import RoomAccess, public_heating_controls
from .const import CONF_BOILER_ENTITY, CONF_BURNER_CONFIRMATION, DOMAIN
from .gas_meter import meter_kind
from .settings_schema import apply_settings, export_settings

_LOGGER = logging.getLogger(__name__)
_SAVE_LOCK = f"{DOMAIN}_settings_save_lock"
_SETTINGS_RELOAD = f"{DOMAIN}_settings_reload"
_ACTIVE_SWITCH = f"{DOMAIN}_active_switch"
_HEATING_BUSY = ("busy", "采暖开关操作尚未结束。请稍后再保存")


@callback
def async_register_settings(hass: HomeAssistant) -> None:
    """Register panel commands once during component setup, not per entry."""
    websocket_api.async_register_command(hass, _get)
    websocket_api.async_register_command(hass, _save)
    websocket_api.async_register_command(hass, _set_heating)


def settings_busy(hass: HomeAssistant) -> bool:
    """Only a settings reload should keep the sidebar mounted across unload."""
    return hass.data.get(_SETTINGS_RELOAD, False)


def _panel_busy(hass: HomeAssistant) -> bool:
    return (lock := hass.data.get(_SAVE_LOCK)) is not None and lock.locked()


def heating_busy(hass: HomeAssistant, entry_id: str) -> bool:
    """Cover the command holding the save lock and any later device readback."""
    if hass.data.get(_ACTIVE_SWITCH) == entry_id:
        return True
    coordinator = hass.data.get(DOMAIN, {}).get(entry_id)
    return coordinator is not None and coordinator.heating_controls["phase"] in {
        "starting",
        "stopping",
        "overrun",
    }


def _config(entry: ConfigEntry) -> dict[str, Any]:
    # Nested zone data must not mutate the active entry before validation.
    return deepcopy({**entry.data, **entry.options})


def _result(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    meters = {
        state.entity_id: kind
        for state in hass.states.async_all("sensor")
        if (kind := meter_kind(hass, state))
    }
    return {
        "entry_id": entry.entry_id,
        "revision": entry.modified_at.isoformat(),
        "settings": export_settings(hass, _config(entry)),
        **({"gas_meters": meters} if meters else {}),
    }


def _active_entry(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> ConfigEntry | None:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "no_entry", "没有正在运行的采暖配置")
    elif len(entries) != 1:
        connection.send_error(
            msg["id"], "multiple_entries", "存在多个采暖系统。无法确定要操作的配置"
        )
    elif msg.get("entry_id", entries[0].entry_id) != entries[0].entry_id:
        connection.send_error(msg["id"], "no_entry", "原采暖配置已不可用。请刷新页面")
    else:
        return entries[0]
    return None


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/settings/get"})
@websocket_api.require_admin
@callback
def _get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    if _panel_busy(hass):
        connection.send_error(msg["id"], "busy", "正在处理采暖操作。请稍后再试")
    elif entry := _active_entry(hass, connection, msg):
        connection.send_result(msg["id"], _result(hass, entry))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/heating/set",
        vol.Required("entry_id"): str,
        vol.Required("revision"): vol.All(str, vol.Length(min=1)),
        vol.Required("on"): bool,
        vol.Optional("zone_id"): vol.All(str, vol.Length(min=1)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _set_heating(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Do not queue a switch behind a config reload or an in-flight command."""
    request_id = msg["id"]
    if _panel_busy(hass):
        connection.send_error(request_id, "busy", "正在处理采暖操作。请稍后再试")
        return
    async with hass.data.setdefault(_SAVE_LOCK, asyncio.Lock()):
        if not (entry := _active_entry(hass, connection, msg)):
            return
        coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
        if coordinator is None:
            connection.send_error(request_id, "no_entry", "采暖配置已不可用。请刷新页面")
            return
        zone_id = msg.get("zone_id")
        if zone_id is not None and zone_id not in coordinator.zones:
            connection.send_error(request_id, "invalid_zone", "房间不存在。请刷新页面")
            return
        hass.data[_ACTIVE_SWITCH] = entry.entry_id
        try:
            # The coordinator revalidates the control revision under its cycle lock.
            controls = await coordinator.async_set_heating(
                on=msg["on"], zone_id=zone_id, revision=msg["revision"]
            )
        except HomeAssistantError as err:
            message = (
                str(err)
                if RoomAccess(coordinator, connection.user).admin_details
                else "采暖开关操作未完成 · 请核对设备状态后重试"
            )
            connection.send_error(request_id, "heating_failed", message)
            return
        finally:
            hass.data.pop(_ACTIVE_SWITCH, None)
        connection.send_result(request_id, public_heating_controls(controls))


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data[_SETTINGS_RELOAD] = True
    try:
        return (
            await hass.config_entries.async_reload(entry.entry_id)
            and entry.state is ConfigEntryState.LOADED
        )
    except Exception:
        _LOGGER.exception("Could not reload ClimatePilot entry %s", entry.entry_id)
        return False
    finally:
        hass.data.pop(_SETTINGS_RELOAD, None)


async def _commit(
    hass: HomeAssistant, entry: ConfigEntry, options: dict[str, Any]
) -> tuple[str, str] | None:
    """Commit once, rolling back only our own update if reloading fails."""
    previous = dict(entry.options)
    if not hass.config_entries.async_update_entry(entry, options=options):
        return None
    written_at = entry.modified_at
    loaded = await _reload(hass, entry)
    if (
        hass.config_entries.async_get_entry(entry.entry_id) is not entry
        or entry.modified_at != written_at
    ):
        return "revision_conflict", "重载期间配置已被修改。请重新读取"
    if loaded:
        return None

    _LOGGER.error("Reload failed for %s, restoring previous options", entry.entry_id)
    hass.config_entries.async_update_entry(entry, options=previous)
    if not await _reload(hass, entry):
        return "rollback_failed", "原配置已还原。重载仍失败。请检查集成日志"
    return "reload_failed", "新配置重载失败。已恢复原配置。请重新读取"


async def _save_options(
    hass: HomeAssistant,
    entry: ConfigEntry,
    revision: str,
    candidate: Callable[[dict[str, Any]], dict[str, Any]],
    closed: asyncio.Event | None = None,
) -> tuple[str, str] | None:
    """Both editors use the switch lock, then the cycle lock, through reload."""
    conflict = ("revision_conflict", "配置已变更。请重新读取后再保存")
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None:
        return conflict
    async with coordinator.cycle_lock:
        if closed and closed.is_set():
            return None
        if heating_busy(hass, entry.entry_id):
            return _HEATING_BUSY
        if entry.modified_at.isoformat() != revision:
            return conflict
        original = _config(entry)
        try:
            options = candidate(original)
        except ValueError as err:
            return "invalid_settings", str(err)
        if options == original:
            return None
        if (
            options.get(CONF_BOILER_ENTITY) != coordinator.boiler_entity
            and coordinator.state_machine.heat_requested
        ):
            return (
                "active_heat_request",
                "旧热源仍有采暖请求。请先关闭采暖季并确认请求已撤销后再更换热源",
            )
        if not await coordinator.async_flush_for_reload():
            return "storage_error", "无法保存当前采暖状态。配置未修改"
        if closed and closed.is_set():
            return None
        if (
            entry.modified_at.isoformat() != revision
            or hass.data.get(DOMAIN, {}).get(entry.entry_id) is not coordinator
        ):
            return conflict
        # A queued save or slow flush cannot backdate a new grant.
        confirmed = options.get(CONF_BURNER_CONFIRMATION)
        if confirmed and confirmed != original.get(CONF_BURNER_CONFIRMATION):
            confirmed["confirmed_at"] = datetime.now(UTC).isoformat()
        return await _commit(hass, entry, options)


async def async_save_options(
    hass: HomeAssistant, entry: ConfigEntry, revision: str, options: dict[str, Any]
) -> tuple[str, str] | None:
    """Commit a native options flow before returning success to Home Assistant."""
    async with hass.data.setdefault(_SAVE_LOCK, asyncio.Lock()):
        return await _save_options(hass, entry, revision, lambda _: options)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/settings/save",
        vol.Required("entry_id"): str,
        vol.Required("revision"): str,
        vol.Required("settings"): dict,
        # A client may echo GET. Never trust or persist its proposed choices.
        vol.Optional("gas_meters"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _save(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    if heating_busy(hass, msg["entry_id"]):
        connection.send_error(msg["id"], *_HEATING_BUSY)
        return
    # A waiting client may disconnect before acquiring the lock. Once written,
    # however, the reload (or recovery) must finish independently of the socket.
    closed = asyncio.Event()
    request_id = msg["id"]
    connection.subscriptions[request_id] = closed.set
    try:
        async with hass.data.setdefault(_SAVE_LOCK, asyncio.Lock()):
            if closed.is_set() or not (entry := _active_entry(hass, connection, msg)):
                return
            failure = await _save_options(
                hass,
                entry,
                msg["revision"],
                lambda original: apply_settings(hass, original, msg["settings"]),
                closed,
            )
            if not closed.is_set():
                if failure:
                    connection.send_error(request_id, *failure)
                else:
                    connection.send_result(request_id, _result(hass, entry))
    finally:
        connection.subscriptions.pop(request_id, None)
