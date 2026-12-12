"""Admin-only sidebar settings using the same config entry as the options flow."""

from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .const import CONF_BOILER_ENTITY, DOMAIN
from .settings_schema import apply_settings, export_settings

_LOGGER = logging.getLogger(__name__)
_SAVE_LOCK = f"{DOMAIN}_settings_save_lock"


@callback
def async_register_settings(hass: HomeAssistant) -> None:
    """Register the two commands once during component setup, not per entry."""
    websocket_api.async_register_command(hass, _get)
    websocket_api.async_register_command(hass, _save)


def settings_busy(hass: HomeAssistant) -> bool:
    """Entry reload during a save must not tear down the calling sidebar."""
    return (lock := hass.data.get(_SAVE_LOCK)) is not None and lock.locked()


def _config(entry: ConfigEntry) -> dict[str, Any]:
    # Nested zone data must not mutate the active entry before validation.
    return deepcopy({**entry.data, **entry.options})


def _result(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    return {
        "entry_id": entry.entry_id,
        "revision": entry.modified_at.isoformat(),
        "settings": export_settings(hass, _config(entry)),
    }


def _active_entry(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> ConfigEntry | None:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "no_entry", "没有正在运行的采暖配置")
    elif len(entries) != 1:
        connection.send_error(
            msg["id"], "multiple_entries", "存在多个采暖系统。无法确定要编辑的配置"
        )
    elif msg.get("entry_id", entries[0].entry_id) != entries[0].entry_id:
        connection.send_error(msg["id"], "no_entry", "原采暖配置已不可用。请重新打开设置")
    else:
        return entries[0]
    return None


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/settings/get"})
@websocket_api.require_admin
@callback
def _get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    if settings_busy(hass):
        connection.send_error(msg["id"], "busy", "正在保存采暖配置。请稍后再试")
    elif entry := _active_entry(hass, connection, msg):
        connection.send_result(msg["id"], _result(hass, entry))


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    try:
        return (
            await hass.config_entries.async_reload(entry.entry_id)
            and entry.state is ConfigEntryState.LOADED
        )
    except Exception:
        _LOGGER.exception("Could not reload ClimatePilot entry %s", entry.entry_id)
        return False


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


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/settings/save",
        vol.Required("entry_id"): str,
        vol.Required("revision"): str,
        vol.Required("settings"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _save(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    # A waiting client may disconnect before acquiring the lock. Once written,
    # however, the reload (or recovery) must finish independently of the socket.
    closed = asyncio.Event()
    request_id = msg["id"]
    connection.subscriptions[request_id] = closed.set
    try:
        async with hass.data.setdefault(_SAVE_LOCK, asyncio.Lock()):
            if closed.is_set() or not (entry := _active_entry(hass, connection, msg)):
                return
            if entry.modified_at.isoformat() != msg["revision"]:
                connection.send_error(
                    request_id, "revision_conflict", "配置已变更。请重新读取后再保存"
                )
                return
            original = _config(entry)
            try:
                options = apply_settings(hass, original, msg["settings"])
            except ValueError as err:
                connection.send_error(request_id, "invalid_settings", str(err))
                return

            failure = None
            if options != original:
                coordinator = hass.data[DOMAIN][entry.entry_id]
                async with coordinator.cycle_lock:
                    if closed.is_set():
                        return
                    if (
                        options.get(CONF_BOILER_ENTITY) != coordinator.boiler_entity
                        and coordinator.state_machine.heat_requested
                    ):
                        connection.send_error(
                            request_id,
                            "active_heat_request",
                            "旧热源仍有采暖请求。请先关闭采暖季并确认请求已撤销后再更换热源",
                        )
                        return
                    if not await coordinator.async_flush_for_reload():
                        connection.send_error(
                            request_id, "storage_error", "无法保存当前采暖状态。配置未修改"
                        )
                        return
                    if closed.is_set():
                        return
                    if (
                        entry.modified_at.isoformat() != msg["revision"]
                        or hass.data.get(DOMAIN, {}).get(entry.entry_id) is not coordinator
                    ):
                        connection.send_error(
                            request_id, "revision_conflict", "配置已变更。请重新读取后再保存"
                        )
                        return
                    failure = await _commit(hass, entry, options)
            if not closed.is_set():
                if failure:
                    connection.send_error(request_id, *failure)
                else:
                    connection.send_result(request_id, _result(hass, entry))
    finally:
        connection.subscriptions.pop(request_id, None)
