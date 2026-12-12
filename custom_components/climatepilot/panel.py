"""Optional sidebar panel shared by all ClimatePilot entries."""

from __future__ import annotations

import asyncio
import logging
from hashlib import sha256
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.setup import async_when_setup

from .const import DOMAIN
from .panel_settings import settings_busy

_LOGGER = logging.getLogger(__name__)
PANEL_PATH = "climate-pilot"
PANEL_ELEMENT = "climatepilot-panel"
MODULE_PATH = Path(__file__).parent / "frontend" / f"{PANEL_ELEMENT}.js"
MODULE_URL = f"/api/{DOMAIN}/{MODULE_PATH.name}"

_LOCK = f"{DOMAIN}_panel_lock"
_PENDING = f"{DOMAIN}_panel_pending"
_OWNER = f"{DOMAIN}_panel_owner"
_HTTP = f"{DOMAIN}_panel_http"


def _module_version() -> str:
    """Invalidate the browser's module cache when the packaged script changes."""
    return sha256(MODULE_PATH.read_bytes()).hexdigest()[:12]


async def _frontend_ready(hass: HomeAssistant, _domain: str) -> None:
    hass.data.pop(_PENDING, None)
    if hass.data.get(DOMAIN):
        await async_setup_panel(hass)


async def async_setup_panel(hass: HomeAssistant) -> None:
    """Keep the optional UI independent of heating setup, including on headless HA."""
    if not getattr(hass, "config", None):
        return
    if frontend.DOMAIN not in hass.config.components:
        if not hass.data.get(_PENDING):
            hass.data[_PENDING] = True
            async_when_setup(hass, frontend.DOMAIN, _frontend_ready)
        return
    if not getattr(hass, "http", None):
        _LOGGER.warning("Cannot load ClimatePilot sidebar without HTTP")
        return

    async with hass.data.setdefault(_LOCK, asyncio.Lock()):
        panels = hass.data.get(frontend.DATA_PANELS, {})
        if PANEL_PATH in panels:
            if panels[PANEL_PATH] is not hass.data.get(_OWNER):
                _LOGGER.warning("Sidebar path /%s is already in use", PANEL_PATH)
            return
        try:
            version = await hass.async_add_executor_job(_module_version)
            # HA has no static route removal API. Reuse this single-file route
            # across config entry reloads, even after panel registration failed.
            if hass.data.get(_HTTP) is not hass.http:
                await hass.http.async_register_static_paths(
                    [StaticPathConfig(MODULE_URL, str(MODULE_PATH), cache_headers=False)]
                )
                hass.data[_HTTP] = hass.http
            if not hass.data.get(DOMAIN):
                return  # Last entry unloaded while the asset was being prepared.
            await panel_custom.async_register_panel(
                hass,
                frontend_url_path=PANEL_PATH,
                webcomponent_name=PANEL_ELEMENT,
                module_url=f"{MODULE_URL}?v={version}",
                sidebar_title="采暖总览",
                sidebar_icon="mdi:radiator",
                require_admin=False,
            )
            hass.data[_OWNER] = hass.data[frontend.DATA_PANELS][PANEL_PATH]
        except Exception:
            _LOGGER.exception("Failed to register ClimatePilot sidebar at /%s", PANEL_PATH)


@callback
def async_unload_panel(hass: HomeAssistant) -> None:
    """Only remove the exact panel we registered, never another owner's panel."""
    if settings_busy(hass):
        return
    owner = hass.data.pop(_OWNER, None)
    if owner is not None and hass.data.get(frontend.DATA_PANELS, {}).get(PANEL_PATH) is owner:
        frontend.async_remove_panel(hass, PANEL_PATH)
