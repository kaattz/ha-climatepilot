"""Exercise the settings commands through HA's real websocket dispatcher."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

import pytest
from homeassistant.components import frontend, websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from test_integration_setup import setup_entry

from custom_components.climatepilot.const import CONF_WEATHER_FEEDBACK_MAX_TRIM, DOMAIN
from custom_components.climatepilot.options_flow import VERIFY_KEYS, ClimatePilotOptionsFlow
from custom_components.climatepilot.panel import PANEL_PATH

pytest_plugins = ["test_integration_setup"]

GET = "climatepilot/settings/get"
SAVE = "climatepilot/settings/save"
HEATING = "climatepilot/heating/set"


class Client:
    def __init__(self, hass, *, admin=True):
        self.responses = asyncio.Queue()
        # Newer HA requires the remote address even for an in-process client.
        connection_options = (
            {"remote": None} if hasattr(websocket_api.ActiveConnection, "remote") else {}
        )
        self.connection = websocket_api.ActiveConnection(
            Mock(),
            hass,
            self.responses.put_nowait,
            SimpleNamespace(
                is_admin=admin,
                name="panel user",
                id="user",
                permissions=SimpleNamespace(check_entity=lambda *_: True),
            ),
            SimpleNamespace(id="token"),
            **connection_options,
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


async def test_panel_commands_are_admin_only(hass, entry):
    client = Client(hass, admin=False)
    revision = entry.modified_at
    read = await client.call(GET)
    write = await client.call(
        SAVE, entry_id=entry.entry_id, revision=revision.isoformat(), settings={}
    )
    switch = await client.call(HEATING, entry_id=entry.entry_id, revision="r1", on=True)
    for response in (read, write, switch):
        assert response["error"]["code"] == "unauthorized"
    assert entry.modified_at == revision


@pytest.mark.parametrize("phase", ["starting", "stopping", "overrun"])
async def test_both_settings_paths_block_confirmation_and_rebase_only_on_retry(hass, entry, phase):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    flow = ClimatePilotOptionsFlow()
    flow.hass, flow.handler, flow.flow_id, flow.context = hass, entry.entry_id, "flow", {}
    form = await flow.async_step_heat_source()
    draft = form["data_schema"]({"burner_confirmed": True, "night_offset": -1})
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {"burner_confirmed": True}
    with (
        patch.object(type(coordinator), "heating_controls", new_callable=PropertyMock) as controls,
        patch.object(hass.config_entries, "async_reload", return_value=True) as reload_entry,
    ):
        controls.return_value = {"phase": phase}
        busy = await flow.async_step_heat_source(draft)
        assert busy["errors"] == {"base": "busy"}
        assert busy["data_schema"]({})["burner_confirmed"] is True
        assert busy["data_schema"]({})["night_offset"] == -1
        assert (await client.call(SAVE, **payload))["error"]["code"] == "busy"
        assert entry.modified_at.isoformat() == payload["revision"]
        assert "burner_confirmation" not in entry.options
        reload_entry.assert_not_awaited()
        controls.return_value = {"phase": "idle"}
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "control_mode": "coordinate"}
        )
        assert (await client.call(SAVE, **payload))["error"]["code"] == "revision_conflict"
        assert "burner_confirmation" not in entry.options
        saved = await flow.async_step_heat_source(draft)
        assert saved["type"] == "create_entry", saved
        assert entry.options["control_mode"] == "coordinate"
        assert entry.options["weather_curve"]["night_offset"] == -1
        assert "burner_confirmation" in entry.options
        reload_entry.assert_awaited_once()


async def test_options_stale_confirmation_must_be_reviewed_after_rebinding(hass, entry):
    flow = ClimatePilotOptionsFlow()
    flow.hass, flow.handler, flow.flow_id, flow.context = hass, entry.entry_id, "flow", {}
    form = await flow.async_step_heat_source()
    draft = form["data_schema"]({"burner_confirmed": True, "night_offset": -1})
    options = {**entry.options, "burner_state_entity": "sensor.other"}
    hass.config_entries.async_update_entry(entry, options=options)
    result = await flow.async_step_heat_source(draft)
    assert result["errors"] == {"base": "revision_conflict"}
    fields = result["data_schema"]({})
    assert fields["burner_state_entity"] == "sensor.other"
    assert fields["burner_confirmed"] is False
    assert fields["night_offset"] == -1
    assert entry.options == options


async def test_panel_boiler_change_invalidates_native_draft_verification(hass, entry):
    flow = ClimatePilotOptionsFlow()
    flow.hass, flow.handler, flow.flow_id, flow.context = hass, entry.entry_id, "flow", {}
    form = await flow.async_step_heat_source()
    draft = form["data_schema"](
        {**dict.fromkeys(VERIFY_KEYS, True), "burner_confirmed": True, "night_offset": -1}
    )
    hass.states.async_set("climate.replacement", "off", {"hvac_modes": ["heat", "off"]})
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {"boiler_entity": "climate.replacement"}
    assert (await client.call(SAVE, **payload))["success"]

    conflict = await flow.async_step_heat_source(draft)
    assert conflict["errors"] == {"base": "revision_conflict"}
    fields = conflict["data_schema"]({})
    assert fields["boiler_entity"] == "climate.replacement"
    assert fields["night_offset"] == -1 and fields["burner_confirmed"] is False
    assert all(fields[key] is False for key in VERIFY_KEYS)
    assert (await flow.async_step_heat_source(fields))["type"] == "create_entry"
    assert all(entry.options[key] is False for key in VERIFY_KEYS)
    assert "burner_confirmation" not in entry.options


async def test_stop_already_changed_mode_busy_takes_precedence_over_version(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    flow = ClimatePilotOptionsFlow()
    flow.hass, flow.handler, flow.flow_id, flow.context = hass, entry.entry_id, "flow", {}
    form = await flow.async_step_energy()
    draft = form["data_schema"]({"degree_day_base_c": 16})
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {"burner_confirmed": True}
    coordinator._set_control_mode("paused")
    with (
        patch.object(type(coordinator), "heating_controls", new_callable=PropertyMock) as controls,
        patch.object(hass.config_entries, "async_reload", return_value=True) as reload_entry,
    ):
        controls.return_value = {"phase": "overrun"}
        assert (await client.call(SAVE, **payload))["error"]["code"] == "busy"
        busy = await flow.async_step_energy(draft)
        assert busy["errors"] == {"base": "busy"}
        assert busy["data_schema"]({})["degree_day_base_c"] == 16
        reload_entry.assert_not_awaited()
        controls.return_value = {"phase": "idle"}
        saved = await flow.async_step_energy(draft)
        assert saved["type"] == "create_entry"
        assert entry.options["control_mode"] == "paused"
        assert entry.options["degree_day_base_c"] == 16
        assert "burner_confirmation" not in entry.options
        reload_entry.assert_awaited_once()


async def test_confirmation_cannot_predate_flush_and_actual_write(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {"burner_confirmed": True}
    flushed = []

    async def flush():
        assert coordinator.cycle_lock.locked()
        flushed.append(datetime.now(UTC))
        return True

    with (
        patch.object(coordinator, "async_flush_for_reload", side_effect=flush),
        patch.object(hass.config_entries, "async_reload", return_value=True),
    ):
        assert (await client.call(SAVE, **payload))["success"]
    instant = datetime.fromisoformat(entry.options["burner_confirmation"]["confirmed_at"])
    assert instant >= flushed[0]


async def test_both_editors_recheck_switch_phase_under_cycle_lock(hass, entry):
    co = hass.data[DOMAIN][entry.entry_id]
    flow = ClimatePilotOptionsFlow()
    flow.hass, flow.handler, flow.flow_id, flow.context = hass, entry.entry_id, "flow", {}
    form = await flow.async_step_heat_source()
    draft = form["data_schema"]({"burner_confirmed": True})
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {"burner_confirmed": True}
    with (
        patch.object(type(co), "heating_controls", new_callable=PropertyMock) as controls,
        patch.object(hass.config_entries, "async_reload") as reload_entry,
    ):
        controls.side_effect = lambda: {"phase": "stopping" if co.cycle_lock.locked() else "idle"}
        assert (await client.call(SAVE, **payload))["error"]["code"] == "busy"
        assert (await flow.async_step_heat_source(draft))["errors"] == {"base": "busy"}
        assert entry.modified_at.isoformat() == payload["revision"]
        reload_entry.assert_not_awaited()


async def test_panel_reload_failure_does_not_confirm_a_legacy_burner(hass, entry):
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    assert payload["settings"]["burner_confirmed"] is False
    payload["settings"] = {"burner_confirmed": True}
    with patch.object(hass.config_entries, "async_reload", side_effect=[False, True]):
        assert (await client.call(SAVE, **payload))["error"]["code"] == "reload_failed"
    assert "burner_confirmation" not in entry.options


async def test_native_options_flow_reload_once_and_save_preserves_new_mode(hass, entry):
    manager = hass.config_entries
    menu = await manager.options.async_init(entry.entry_id)
    form = await manager.options.async_configure(menu["flow_id"], {"next_step_id": "heat_source"})
    draft = form["data_schema"]({"burner_confirmed": True})
    coordinator = hass.data[DOMAIN][entry.entry_id]
    with patch.object(type(coordinator), "heating_controls", new_callable=PropertyMock) as controls:
        controls.return_value = {"phase": "starting"}
        result = await manager.options.async_configure(menu["flow_id"], draft)
        assert result["errors"] == {"base": "busy"}
    coordinator._set_control_mode("coordinate")
    with patch.object(manager, "async_reload", wraps=manager.async_reload) as reload_entry:
        saved = await manager.options.async_configure(menu["flow_id"], draft)
        await hass.async_block_till_done()
        assert saved["type"] == "create_entry"
        reload_entry.assert_awaited_once_with(entry.entry_id)
    assert entry.options["control_mode"] == "coordinate"
    assert hass.data[DOMAIN][entry.entry_id].control_mode == "coordinate"
    assert (
        entry.options["burner_confirmation"]["burner_state_entity"]
        == entry.options["burner_state_entity"]
    )


async def test_reminder_source_requires_admin_and_rolls_back_on_reload_failure(hass, entry):
    key = "heating_reminder_weather_entity"
    hass.states.async_set("weather.home", "rainy", {"supported_features": 1})
    client = Client(hass)
    payload = (await client.call(GET))["result"]
    assert payload["settings"][key] is None
    payload["settings"] = {key: "weather.home"}
    before = dict(entry.options)
    regular = Client(hass, admin=False)
    assert (await regular.call(SAVE, **payload))["error"]["code"] == "unauthorized"
    with patch.object(hass.config_entries, "async_reload", side_effect=[False, True]):
        assert (await client.call(SAVE, **payload))["error"]["code"] == "reload_failed"
    assert entry.options == before


async def test_companion_settings_require_admin_and_reject_stale_drafts(hass, entry):
    client = Client(hass)
    draft = (await client.call(GET))["result"]
    assert draft["settings"]["companion"]["mode"] == "off"
    selection = {
        "mode": "sync",
        "zone_id": "living_room",
        "trigger_ids": ["master_bedroom"],
        "sun_guard": False,
    }
    draft["settings"] = {"companion": selection}
    regular = Client(hass, admin=False)
    assert (await regular.call(SAVE, **draft))["error"]["code"] == "unauthorized"
    assert "companion" not in entry.options
    result = (await client.call(SAVE, **draft))["result"]
    assert result["settings"]["companion"] == entry.options["companion"]
    assert entry.options["companion"]["mode"] == "sync"
    assert entry.options["aux_load"]["enabled"] is True
    assert (await client.call(SAVE, **draft))["error"]["code"] == "revision_conflict"
    result["settings"] = {"companion": {"mode": "off"}}
    with patch.object(hass.config_entries, "async_reload", side_effect=[False, True]):
        assert (await client.call(SAVE, **result))["error"]["code"] == "reload_failed"
    assert entry.options["companion"]["mode"] == "sync"


async def test_no_implicit_entry_choice_when_ambiguous_or_unloaded(hass, entry):
    client = Client(hass)
    request = {"entry_id": entry.entry_id, "revision": "r1", "on": False}
    with patch.object(hass.config_entries, "async_loaded_entries", return_value=[entry, Mock()]):
        assert (await client.call(GET))["error"]["code"] == "multiple_entries"
        assert (await client.call(HEATING, **request))["error"]["code"] == "multiple_entries"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await client.call(GET))["error"]["code"] == "no_entry"
    assert (await client.call(HEATING, **request))["error"]["code"] == "no_entry"


async def test_heating_command_passes_only_bound_targets_and_control_revision(hass, entry):
    client = Client(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    zone_id = next(iter(coordinator.zones))
    snapshot = coordinator.heating_controls
    assert snapshot["entry_id"] == entry.entry_id
    revision = snapshot["revision"]
    request = {"entry_id": snapshot["entry_id"], "revision": revision, "on": True}
    controls = {"revision": "r2", "phase": "starting"}
    with patch.object(
        coordinator, "async_set_heating", new=AsyncMock(return_value=controls)
    ) as switch:
        assert (await client.call(HEATING, **request))["result"] == controls
        switch.assert_awaited_once_with(on=True, zone_id=None, revision=revision)
        switch.reset_mock()
        request.update(zone_id=zone_id, on=False, revision="r2")
        switch.side_effect = HomeAssistantError("房间状态已更新")
        result = await client.call(HEATING, **request)
        switch.assert_awaited_once_with(on=False, zone_id=zone_id, revision="r2")
        assert result["error"] == {"code": "heating_failed", "message": "房间状态已更新"}


async def test_heating_rejects_foreign_targets_and_untyped_commands(hass, entry):
    client = Client(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    request = {"entry_id": entry.entry_id, "revision": "r1", "on": True}
    with patch.object(coordinator, "async_set_heating", new=AsyncMock()) as switch:
        for invalid in (
            {"on": 1},
            {"on": "false"},
            {"revision": 1},
            {"zone_id": ""},
            {"zone_id": None},
            {"entity_id": "climate.unknown"},
            {"zone_id": "climate.other"},
            {"entry_id": "foreign"},
        ):
            result = await client.call(HEATING, **{**request, **invalid})
            assert not result["success"], invalid
        switch.assert_not_awaited()


async def test_immediate_heating_failure_respects_the_same_read_scope_as_the_advisor(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    room = coordinator.zones["master_bedroom"]
    client = Client(hass)
    denied = {room.entity_id}
    client.connection.user.permissions = SimpleNamespace(
        check_entity=lambda entity, _: entity not in denied
    )
    request = {"entry_id": entry.entry_id, "revision": "r1", "on": True}
    coordinator._heating.error = f"未确认开关状态 · {room.name} · 请核对后重试"
    controls = coordinator.heating_controls
    error = HomeAssistantError("设备不可用或不支持采暖开关")
    with patch.object(coordinator, "async_set_heating", new=AsyncMock()) as switch:
        switch.return_value = controls
        projected = (await client.call(HEATING, **request))["result"]
        assert projected["revision"] == controls["revision"]
        assert room.name not in projected["message"] and "未确认开关状态" in projected["message"]
        view = (await client.call("climatepilot/advisor/get"))["result"]
        assert view["switch_revision"] == projected["revision"] and view["switch_error"] is None
        switch.side_effect = error
        generic = (await client.call(HEATING, **request))["error"]["message"]
        assert generic == "采暖开关操作未完成 · 请核对设备状态后重试"
        denied.clear()
        assert (await client.call(HEATING, **request))["error"]["message"] == str(error)
        switch.side_effect = None
        assert (await client.call(HEATING, **request))["result"] == projected
        view = (await client.call("climatepilot/advisor/get"))["result"]
        assert view["switch_error"] == controls["message"]


async def test_partial_stop_timeout_survives_settings_reload_without_replay(hass, entry):
    co = hass.data[DOMAIN][entry.entry_id]
    client = Client(hass)
    living = co.zones["living_room"]
    master = co.zones["master_bedroom"]
    hass.states.async_set(co.boiler_entity, "off", {"hvac_modes": ["heat", "off"]})
    result = await client.call(
        HEATING, entry_id=entry.entry_id, revision=co.heating_controls["revision"], on=False
    )
    assert result["result"]["phase"] == "stopping"
    hass.states.async_set(living.entity_id, "off", {"hvac_modes": ["heat", "off"]})
    with patch.object(co, "_now", return_value=co._now() + timedelta(minutes=3)):
        await co.async_refresh()
    before = co.heating_controls
    assert before["phase"] == "error" and before["retry_stop"]
    assert master.name in before["message"] and living.name not in before["message"]

    count = len(hass._spy_calls)
    payload = (await client.call(GET))["result"]
    payload["settings"] = {CONF_WEATHER_FEEDBACK_MAX_TRIM: 4.0}
    assert (await client.call(SAVE, **payload))["success"]
    restored = hass.data[DOMAIN][entry.entry_id]
    assert restored is not co and len(hass._spy_calls) == count
    after = restored.heating_controls
    assert after["phase"] == "error" and after["retry_stop"] and after["restore_count"] == 2
    view = (await client.call("climatepilot/advisor/get"))["result"]
    assert view["switch_revision"] == after["revision"]
    assert view["switch_error"] == before["message"]
    client.connection.user.permissions = SimpleNamespace(
        check_entity=lambda entity, _: entity != master.entity_id
    )
    limited = (await client.call("climatepilot/advisor/get"))["result"]
    assert limited["switch_error"] is None and master.name not in str(limited)


async def test_unload_during_switch_does_not_leave_an_orphan_sidebar(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    revision = coordinator.heating_controls["revision"]

    async def unload(**kwargs):
        assert await hass.config_entries.async_unload(entry.entry_id)
        raise HomeAssistantError("采暖系统已卸载")

    with patch.object(coordinator, "async_set_heating", side_effect=unload):
        result = await Client(hass).call(
            HEATING, entry_id=entry.entry_id, revision=revision, on=True
        )
        assert result["error"]["code"] == "heating_failed"
        assert PANEL_PATH not in hass.data[frontend.DATA_PANELS]


async def test_heating_blocks_repeat_and_prevents_rebinding_during_overrun(hass, entry):
    first, second = Client(hass), Client(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    request = {"entry_id": entry.entry_id, "revision": "r1", "on": False}
    payload = (await first.call(GET))["result"]
    payload["settings"] = {CONF_WEATHER_FEEDBACK_MAX_TRIM: 4.0}
    paused, resume = asyncio.Event(), asyncio.Event()

    async def stop(**kwargs):
        assert not coordinator.cycle_lock.locked()
        paused.set()
        await resume.wait()
        return {"phase": "overrun"}

    with (
        patch.object(coordinator, "async_set_heating", side_effect=stop) as switch,
        patch.object(type(coordinator), "heating_controls", new_callable=PropertyMock) as controls,
        patch.object(hass.config_entries, "async_reload") as reload_entry,
    ):
        controls.return_value = {"phase": "overrun"}
        first.send(HEATING, **request)
        await asyncio.wait_for(paused.wait(), timeout=5)
        try:
            assert (await second.call(HEATING, **request))["error"]["code"] == "busy"
            second.send(SAVE, **payload)
        finally:
            resume.set()
        assert (await first.receive())["success"]
        assert (await second.receive())["error"]["code"] == "busy"
        switch.assert_awaited_once()
        reload_entry.assert_not_awaited()
        assert entry.modified_at.isoformat() == payload["revision"]


@pytest.mark.parametrize("phase", ["idle", "starting"])
async def test_saves_do_not_queue_behind_a_switch_that_finishes_idle(hass, entry, phase):
    co = hass.data[DOMAIN][entry.entry_id]
    flow = ClimatePilotOptionsFlow()
    flow.hass, flow.handler, flow.flow_id, flow.context = hass, entry.entry_id, "flow", {}
    form = await flow.async_step_heat_source()
    draft = form["data_schema"]({"burner_confirmed": True, "night_offset": -1})
    command, editor = Client(hass), Client(hass)
    payload = (await editor.call(GET))["result"]
    payload["settings"] = {"burner_confirmed": True}
    started, finish = asyncio.Event(), asyncio.Event()

    async def switch(**kwargs):
        # The command may still be waiting for the cycle lock before setting its phase.
        started.set()
        await finish.wait()
        controls.return_value = {"phase": "idle"}
        return controls.return_value

    with (
        patch.object(co, "async_set_heating", side_effect=switch),
        patch.object(type(co), "heating_controls", new_callable=PropertyMock) as controls,
        patch.object(hass.config_entries, "async_reload", return_value=True) as reload_entry,
    ):
        controls.return_value = {"phase": phase}
        command.send(HEATING, entry_id=entry.entry_id, revision="r1", on=True)
        await asyncio.wait_for(started.wait(), timeout=5)
        native = asyncio.create_task(flow.async_step_heat_source(draft))
        panel = asyncio.create_task(editor.call(SAVE, **payload))
        try:
            _, pending = await asyncio.wait({native, panel}, timeout=1)
        finally:
            finish.set()
        assert (await command.receive())["success"]
        native_result, panel_result = await asyncio.gather(native, panel)
        assert not pending, (native_result, panel_result)
        assert panel_result["error"]["code"] == "busy"
        assert native_result["errors"] == {"base": "busy"}
        assert native_result["data_schema"]({})["night_offset"] == -1
        assert native_result["data_schema"]({})["burner_confirmed"] is True
        assert entry.modified_at.isoformat() == payload["revision"]
        reload_entry.assert_not_awaited()
        co._set_control_mode("coordinate")
        assert (await flow.async_step_heat_source(draft))["type"] == "create_entry"
        assert entry.options["control_mode"] == "coordinate"
        reload_entry.assert_awaited_once()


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
        switch = await second.call(HEATING, entry_id=entry.entry_id, revision="r1", on=True)
        assert switch["error"]["code"] == "busy"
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
