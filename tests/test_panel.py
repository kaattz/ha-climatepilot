"""The sidebar uses HA's real panel registry and shares one static route."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components import frontend, panel_custom
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import HomeAssistant

from custom_components.climatepilot import async_unload_entry, panel
from custom_components.climatepilot.const import DOMAIN


@pytest.fixture()
async def hass(tmp_path, monkeypatch):
    instance = HomeAssistant(str(tmp_path))
    instance.data[DOMAIN] = {"first": object()}
    instance.http = SimpleNamespace(async_register_static_paths=AsyncMock())
    script = tmp_path / "climatepilot-panel.js"
    script.write_text("// version 1", encoding="utf-8")
    monkeypatch.setattr(panel, "MODULE_PATH", script)
    try:
        yield instance
    finally:
        await instance.async_stop()


def current_panel(hass):
    return hass.data.get(frontend.DATA_PANELS, {}).get("climate-pilot")


async def test_unload_keeps_shared_panel_until_last_successful_unload(hass):
    hass.config.components.add("frontend")
    hass.config_entries = SimpleNamespace(
        async_unload_platforms=AsyncMock(side_effect=[True, False, True])
    )
    hass.data[DOMAIN] = {"first": Mock(), "second": Mock()}
    await panel.async_setup_panel(hass)
    shared = current_panel(hass)
    assert shared is not None
    assert await async_unload_entry(hass, SimpleNamespace(entry_id="first"))
    assert current_panel(hass) is shared
    second = SimpleNamespace(entry_id="second")
    assert not await async_unload_entry(hass, second)
    assert current_panel(hass) is shared
    assert await async_unload_entry(hass, second)
    assert current_panel(hass) is None


async def test_concurrent_registration_and_cache_invalidation(hass):
    hass.config.components.add("frontend")
    await asyncio.gather(panel.async_setup_panel(hass), panel.async_setup_panel(hass))
    route = hass.http.async_register_static_paths
    route.assert_awaited_once()
    (asset,) = route.await_args.args[0]
    assert asset.url_path == "/api/climatepilot/climatepilot-panel.js"
    assert asset.path == str(panel.MODULE_PATH)
    assert not asset.cache_headers
    registered = current_panel(hass)
    assert registered.sidebar_title == "采暖总览"
    assert registered.sidebar_icon == "mdi:radiator"
    assert registered.require_admin is False
    settings = registered.config["_panel_custom"]
    assert settings["name"] == "climatepilot-panel"
    assert settings["module_url"].startswith(asset.url_path + "?v=")
    assert not settings["embed_iframe"] and not settings["trust_external"]

    panel.async_unload_panel(hass)
    assert current_panel(hass) is None
    panel.MODULE_PATH.write_text("// version 2", encoding="utf-8")
    await panel.async_setup_panel(hass)
    assert current_panel(hass).config["_panel_custom"]["module_url"] != settings["module_url"]
    route.assert_awaited_once()


@pytest.mark.parametrize("still_loaded", [True, False])
async def test_frontend_starting_late_respects_last_unload(hass, still_loaded):
    await panel.async_setup_panel(hass)
    await panel.async_setup_panel(hass)
    assert current_panel(hass) is None
    if not still_loaded:
        hass.data[DOMAIN].clear()
        panel.async_unload_panel(hass)
    hass.config.components.add("frontend")
    hass.bus.async_fire(EVENT_COMPONENT_LOADED, {"component": "frontend"})
    await hass.async_block_till_done()
    assert (current_panel(hass) is not None) is still_loaded
    assert hass.http.async_register_static_paths.await_count == int(still_loaded)


@pytest.mark.parametrize("replace_after_setup", [True, False])
async def test_another_panels_path_is_never_overwritten_or_removed(hass, replace_after_setup):
    hass.config.components.add("frontend")
    if replace_after_setup:
        await panel.async_setup_panel(hass)
    frontend.async_register_built_in_panel(
        hass, "other", frontend_url_path="climate-pilot", update=True
    )
    await panel.async_setup_panel(hass)
    panel.async_unload_panel(hass)
    assert current_panel(hass).component_name == "other"
    assert hass.http.async_register_static_paths.await_count == int(replace_after_setup)


async def test_failed_panel_does_not_break_heating_or_duplicate_static_path(hass, caplog):
    hass.config.components.add("frontend")
    with patch.object(panel_custom, "async_register_panel", side_effect=ValueError("conflict")):
        await panel.async_setup_panel(hass)
    assert "Failed to register ClimatePilot sidebar" in caplog.text
    assert current_panel(hass) is None
    await panel.async_setup_panel(hass)
    assert current_panel(hass) is not None
    hass.http.async_register_static_paths.assert_awaited_once()


async def test_no_http_server_or_asset_does_not_publish_broken_link(hass, caplog):
    hass.config.components.add("frontend")
    hass.http = None
    await panel.async_setup_panel(hass)
    assert "without HTTP" in caplog.text
    hass.http = SimpleNamespace(async_register_static_paths=AsyncMock(side_effect=OSError()))
    await panel.async_setup_panel(hass)
    assert "Failed to register ClimatePilot sidebar" in caplog.text
    assert current_panel(hass) is None
