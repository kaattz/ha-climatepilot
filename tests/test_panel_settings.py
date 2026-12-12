"""Exercise the settings commands through HA's real websocket dispatcher."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components import frontend, websocket_api
from homeassistant.config_entries import ConfigEntryState
from test_integration_setup import setup_entry

from custom_components.climatepilot.const import CONF_WEATHER_FEEDBACK_MAX_TRIM, DOMAIN
from custom_components.climatepilot.panel import PANEL_PATH

pytest_plugins = ["test_integration_setup"]

GET = "climatepilot/settings/get"
SAVE = "climatepilot/settings/save"


class Client:
    def __init__(self, hass, *, admin=True):
        self.responses = asyncio.Queue()
        self.connection = websocket_api.ActiveConnection(
            Mock(),
            hass,
            self.responses.put_nowait,
            SimpleNamespace(is_admin=admin, name="panel user", id="user"),
            SimpleNamespace(id="token"),
        )

    def send(self, command, **data):
        self.connection.async_handle({"id": self.connection.last_id + 1, "type": command, **data})

    async def receive(self):
        raw = await asyncio.wait_for(self.responses.get(), timeout=5)
        return raw if isinstance(raw, dict) else json.loads(raw)

    async def call(self, command, **data):
        self.send(command, **data)
        return await self.receive()


@pytest.fixture()
async def entry(hass):
    hass.config.components.add("frontend")
    hass.http = SimpleNamespace(async_register_static_paths=AsyncMock())
    return await setup_entry(hass, private_key="not in the panel payload")


async def test_both_commands_are_admin_only(hass, entry):
    client = Client(hass, admin=False)
    revision = entry.modified_at
    read = await client.call(GET)
    write = await client.call(
        SAVE, entry_id=entry.entry_id, revision=revision.isoformat(), settings={}
    )
    assert read["error"]["code"] == write["error"]["code"] == "unauthorized"
    assert entry.modified_at == revision


async def test_no_implicit_entry_choice_when_ambiguous_or_unloaded(hass, entry):
    client = Client(hass)
    with patch.object(hass.config_entries, "async_loaded_entries", return_value=[entry, Mock()]):
        assert (await client.call(GET))["error"]["code"] == "multiple_entries"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await client.call(GET))["error"]["code"] == "no_entry"


async def test_admin_roundtrip_reloads_once_without_unmounting_panel(hass, entry):
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    assert set(payload) == {"entry_id", "revision", "settings"}
    assert "private_key" not in payload["settings"]
    owner = hass.data[frontend.DATA_PANELS][PANEL_PATH]
    before = hass.data[DOMAIN][entry.entry_id]
    manager = hass.config_entries
    with patch.object(manager, "async_reload", wraps=manager.async_reload) as reload_entry:
        unchanged = await client.call(SAVE, **payload)
        assert unchanged["result"] == payload
        reload_entry.assert_not_awaited()
        payload["settings"][CONF_WEATHER_FEEDBACK_MAX_TRIM] = 4.5
        updated = (await client.call(SAVE, **payload))["result"]
        reload_entry.assert_awaited_once_with(entry.entry_id)
    assert updated["revision"] != payload["revision"]
    assert updated["settings"][CONF_WEATHER_FEEDBACK_MAX_TRIM] == 4.5
    assert entry.options[CONF_WEATHER_FEEDBACK_MAX_TRIM] == 4.5
    assert entry.options["private_key"] == "not in the panel payload"
    assert entry.state is ConfigEntryState.LOADED
    assert hass.data[DOMAIN][entry.entry_id] is not before
    assert hass.data[frontend.DATA_PANELS][PANEL_PATH] is owner
    assert (await client.call(GET))["result"] == updated


async def test_invalid_foreign_or_stale_requests_cannot_mutate_entry(hass, entry):
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {CONF_WEATHER_FEEDBACK_MAX_TRIM: 100}
    revision = entry.modified_at
    with patch.object(hass.config_entries, "async_reload") as reload_entry:
        assert (await client.call(SAVE, **payload))["error"]["code"] == "invalid_settings"
        foreign = {**payload, "entry_id": "other"}
        assert (await client.call(SAVE, **foreign))["error"]["code"] == "no_entry"
        assert entry.modified_at == revision
        hass.config_entries.async_update_entry(entry, options={**entry.options, "extra": 1})
        assert (await client.call(SAVE, **payload))["error"]["code"] == "revision_conflict"
        assert entry.options["extra"] == 1
        reload_entry.assert_not_awaited()


@pytest.mark.parametrize(
    ("reload_results", "code"),
    [([False, True], "reload_failed"), ([RuntimeError("load"), False], "rollback_failed")],
)
async def test_failed_reload_restores_original_options(hass, entry, reload_results, code):
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {CONF_WEATHER_FEEDBACK_MAX_TRIM: 4.5}
    before = dict(entry.options)
    with patch.object(
        hass.config_entries, "async_reload", side_effect=reload_results
    ) as reload_entry:
        assert (await client.call(SAVE, **payload))["error"]["code"] == code
        assert reload_entry.await_count == 2
    assert entry.options == before


async def test_failed_start_after_unload_brings_previous_entry_back(hass, entry):
    client = Client(hass)
    owner = hass.data[frontend.DATA_PANELS][PANEL_PATH]
    payload = (await client.call(GET))["result"]
    before = dict(entry.options)
    payload["settings"] = {CONF_WEATHER_FEEDBACK_MAX_TRIM: 5.0}
    manager = hass.config_entries
    original_reload = manager.async_reload

    async def fail_new_config(entry_id):
        if entry.options != before:
            assert await manager.async_unload(entry_id)
            return False
        return await original_reload(entry_id)

    with patch.object(manager, "async_reload", side_effect=fail_new_config) as reload_entry:
        result = await client.call(SAVE, **payload)
        assert result["error"]["code"] == "reload_failed"
        assert reload_entry.await_count == 2
    assert entry.options == before
    assert entry.state is ConfigEntryState.LOADED
    assert hass.data[frontend.DATA_PANELS][PANEL_PATH] is owner


async def test_rollback_does_not_overwrite_an_external_edit(hass, entry):
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {CONF_WEATHER_FEEDBACK_MAX_TRIM: 4.5}

    async def edit_before_failure(_entry_id):
        hass.config_entries.async_update_entry(entry, options={**entry.options, "external": 1})
        return False

    with patch.object(
        hass.config_entries, "async_reload", side_effect=edit_before_failure
    ) as reload_entry:
        result = await client.call(SAVE, **payload)
        assert result["error"]["code"] == "revision_conflict"
        reload_entry.assert_awaited_once()
    assert entry.options["external"] == 1


async def test_queued_saves_recheck_revision_and_disconnect_before_writing(hass, entry):
    first, second = Client(hass), Client(hass)
    payload = (await first.call(GET))["result"]
    payload["settings"] = {CONF_WEATHER_FEEDBACK_MAX_TRIM: 4.0}
    paused, resume = asyncio.Event(), asyncio.Event()

    async def pending_reload(_entry_id):
        paused.set()
        await resume.wait()
        return True

    with patch.object(
        hass.config_entries, "async_reload", side_effect=pending_reload
    ) as reload_entry:
        first.send(SAVE, **payload)
        await asyncio.wait_for(paused.wait(), timeout=5)
        assert (await second.call(GET))["error"]["code"] == "busy"
        second.send(SAVE, **payload)
        disconnected = Client(hass)
        disconnected.send(
            SAVE,
            entry_id=entry.entry_id,
            revision=entry.modified_at.isoformat(),
            settings={CONF_WEATHER_FEEDBACK_MAX_TRIM: 5.0},
        )
        disconnected.connection.async_handle_close()
        resume.set()
        assert (await first.receive())["success"]
        assert (await second.receive())["error"]["code"] == "revision_conflict"
        assert disconnected.responses.empty()
        assert not first.connection.subscriptions and not second.connection.subscriptions
        reload_entry.assert_awaited_once()
    assert entry.options[CONF_WEATHER_FEEDBACK_MAX_TRIM] == 4.0


async def test_switch_boiler_requires_released_request_and_ignores_old_snapshot(hass, entry):
    """A failed stop on the old device must never become a stop on its replacement."""
    client = Client(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    hass.states.async_set("climate.replacement", "off", {"hvac_modes": ["heat", "off"]})
    payload = (await client.call(GET))["result"]
    payload["settings"]["boiler_entity"] = "climate.replacement"
    coordinator.state_machine.note_revoke_failed()
    await coordinator._async_save_state()
    old_revision = entry.modified_at
    refused = await client.call(SAVE, **payload)
    assert refused["error"]["code"] == "active_heat_request"
    assert old_revision == entry.modified_at
    assert hass.data[DOMAIN][entry.entry_id] is coordinator

    # Release happened within the storage debounce window.
    coordinator.state_machine.restore({"state": "idle", "heat_requested": False})
    saved = await client.call(SAVE, **payload)
    assert saved["success"], saved
    updated = hass.data[DOMAIN][entry.entry_id]
    assert updated.boiler_entity == "climate.replacement"
    assert not updated.state_machine.heat_requested


async def test_stale_persisted_request_blocks_panel_reload(hass, entry):
    client = Client(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    payload = (await client.call(GET))["result"]
    payload["settings"]["weather_feedback_max_trim"] = 4.0
    previous = entry.modified_at
    stale = {"heat_source": {"heat_requested": True}}
    with patch.object(coordinator.store, "async_load", return_value=stale):
        result = await client.call(SAVE, **payload)
    assert result["error"]["code"] == "storage_error"
    assert previous == entry.modified_at
    assert hass.data[DOMAIN][entry.entry_id] is coordinator
