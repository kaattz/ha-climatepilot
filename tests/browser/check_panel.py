"""Standalone browser regression for the sidebar panel.

Run with a Python environment containing Playwright and its Chromium browser:
    python tests/browser/check_panel.py [--preview-dir scratch/panel]

Only the production component runs in the page. All HA inputs below are test
fixtures and all network traffic is blocked.
"""

import argparse
import json
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

PANEL = (
    Path(__file__).resolve().parents[2]
    / "custom_components/climatepilot/frontend/climatepilot-panel.js"
)
HEATING = "sensor.cp_heating_state"
SUPPLY = "sensor.cp_suggested_supply_temp"
RETURN = "sensor.cp_return_temperature"
BURN = "sensor.cp_last_burn_duration"
NOW = datetime.fromisoformat("2026-12-12T08:20:00+08:00")
GET_SETTINGS = "climatepilot/settings/get"
SAVE_SETTINGS = "climatepilot/settings/save"


def state(value, **attributes):
    return {"state": str(value), "attributes": attributes}


def probes(supply, return_temp):
    return {
        "supply": {"entity_id": "sensor.pipe_s", "usable": True, "value": supply},
        "return": {"entity_id": "sensor.pipe_r", "usable": True, "value": return_temp},
    }


def settings_fixture():
    """The complete settings response, with the weather curve flattened for editing."""
    return {
        "entry_id": "test-entry",
        "revision": "rev-1",
        "settings": {
            "boiler_entity": "climate.boiler",
            "burner_state_entity": "sensor.burner",
            "outdoor_temperature_entity": "sensor.outdoor",
            "supply_probe_entity": "sensor.pipe_s",
            "return_temp_entity": "sensor.pipe_r",
            "outdoor_stale_minutes": 90,
            "verify_set_hvac_mode_heating_only": True,
            "verify_set_temperature_is_supply": True,
            "verify_min_flow_hydraulics": True,
            "weather_mode": "apply",
            "weather_feedback_enabled": True,
            "weather_feedback_max_trim": 3,
            "outdoor_design": 0,
            "outdoor_stop": 10,
            "supply_design": 45,
            "supply_eco": 40,
            "supply_min": 35,
            "supply_max": 48,
            "night_offset": -1.5,
            "probe_stale_seconds": 900,
            "probe_frozen_seconds": 3600,
            "delta_t_window_seconds": 3600,
            "condensing_return_c": 55,
            "delta_t_healthy_min": 5,
            "delta_t_healthy_max": 15,
            "probe_max_divergence": 25,
            "short_cycle_seconds": 300,
            "startup_grace": 120,
            "periodic_audit": 900,
            "gas_meter_entity": "sensor.gas_meter",
            "degree_day_base_c": 15.5,
            "zones": [
                {
                    "zone_id": key,
                    "entity_id": f"climate.{key}",
                    "name": name,
                    "mode": "auto",
                    "min_temp": 16,
                    "max_temp": 26,
                    "target_step": 0.5,
                    "tolerance": 0.2,
                    "override_policy": "next_schedule",
                    "override_minutes": 120,
                    "cold_adjustment": False,
                    "aux_load": False,
                    "slots": f"06:00={target} / 09:00=19 / 17:00={target} / 23:00=20",
                }
                for key, name, target in [
                    ("living_room", "客厅地暖", 22),
                    ("master_bedroom", "主卧地暖", 21),
                ]
            ],
        },
    }


def binding_entities():
    values = {}
    for name, label, target in [
        ("boiler", "锅炉采暖", 41),
        ("living_room", "客厅地暖", 22),
        ("master_bedroom", "主卧地暖", 21),
        ("study", "书房地暖", 20),
    ]:
        values[f"climate.{name}"] = state(
            "heat", friendly_name=label, temperature=target, hvac_modes=["off", "heat"]
        )
    for name, label, temp in [
        ("outdoor", "室外温度", 6),
        ("pipe_s", "供水管温度", 39.2),
        ("pipe_r", "回水管温度", 33.1),
        ("pipe_alt", "备用供水探头", 39.5),
    ]:
        values[f"sensor.{name}"] = state(
            temp, friendly_name=label, device_class="temperature", unit_of_measurement="°C"
        )
    values["sensor.burner"] = state("heating", friendly_name="采暖燃烧状态")
    values["sensor.gas_meter"] = state(
        152.7,
        friendly_name="全屋燃气表",
        device_class="gas",
        unit_of_measurement="m³",
        state_class="total_increasing",
    )
    return values


def history():
    """Synthetic five-minute readings in HA's compressed history format."""
    samples = {RETURN: [], BURN: []}
    for index in range(289):
        seconds = NOW.timestamp() - (288 - index) * 300
        stage = index % 12
        supply = [39.2, 40.0, 40.6, 40.9, 40.6, 39.1, 37.7, 36.6, 35.6, 34.9, 34.4, 34.0][stage]
        back = [33.1, 33.2, 33.6, 34.1, 34.6, 34.9, 34.8, 34.5, 34.2, 33.8, 33.5, 33.3][stage]
        samples[RETURN].append({"lu": seconds, "s": str(back), "a": probes(supply, back)})
        if stage in (0, 4):
            samples[BURN].append(
                {
                    "lu": seconds - 240,
                    "s": "360",
                    "a": {"burning": stage == 0, "kind": "heating", "quality": "valid"},
                }
            )
    return samples


def fixture(rooms=None):
    """HA frontend data for the two-room design, with optional replacement rooms."""
    if rooms is None:
        rooms = [
            ("living_room", "客厅地暖", 22.0, 21.6, True, 96.2, 8),
            ("master_bedroom", "主卧地暖", 21.0, 21.1, False, 98.1, 0),
        ]
    events = [
        {
            "at": "2026-12-12T08:16:01+08:00",
            "category": "burner",
            "summary": "采暖点火",
            "burning": True,
            "kind": "heating",
        },
        {
            "at": "2026-12-12T08:15:44+08:00",
            "category": "heat_command",
            "summary": "已下发采暖请求",
            "mode": "heat",
        },
        {
            "at": "2026-12-12T08:15:43+08:00",
            "category": "supply",
            "summary": "下发供水温度 43.0℃ → 41.0℃",
            "old_supply": 43,
            "new_supply": 41,
        },
    ]
    states = {
        HEATING: state(
            "heating",
            summary="客厅正在要热，维持采暖请求。",  # noqa: RUF001
            supply_summary=(
                "室外 6.0℃ → 曲线 42.0℃ + 室温闭环 -1.0℃ = 41.0℃，锅炉设定 41.0℃，已下发 41.0℃。"  # noqa: RUF001
            ),
            recent_events=events,
            active_zones=1,
            control_mode="coordinate",
        ),
        "climate.cp_system_thermostat": state("heat", temperature=22.0, hvac_action="heating"),
        "switch.cp_heating_season": state("on"),
        "select.cp_control_mode": state("coordinate"),
        "sensor.cp_active_zones": state(1),
        "sensor.cp_outdoor_temperature": state(6.0, quality="valid"),
        SUPPLY: state(
            41,
            quality="valid",
            base_suggested=42,
            outdoor=6,
            feedback_enabled=True,
            feedback_trim=-1,
            device_min=40,
            device_max=82,
            device_step=1,
            effective_min=40,
            effective_max=48,
            executable_suggested=41,
            weather_curve={
                "points": [[-20, 48], [-8, 48], [6, 41], [18, 35], [30, 35]],
                "night": False,
            },
        ),
        "sensor.cp_supply_temperature": state(41),
        RETURN: state(33.1, **probes(39.2, 33.1)),
        BURN: state(360, burning=True, kind="heating", quality="valid"),
        "sensor.cp_delta_t": state(6.1),
    }
    bindings = binding_entities()
    states.update(bindings)
    entities = {eid: {"entity_id": eid, "platform": "test"} for eid in bindings}
    devices = {}
    for key, name, target, temp, demand, pct, minutes in rooms:
        status = "正在要热" if demand else "已达标"
        sensors = {
            f"sensor.cp_{key}_effective_setpoint": state(
                target,
                friendly_name=f"{name} 有效目标",
                summary=f"日程 {target:.1f}℃，当前 {temp:.1f}℃，{status}",  # noqa: RUF001
                source="schedule",
                hvac_mode="heat",
                feedback_quality="valid",
            ),
            f"sensor.cp_{key}_zone_temperature": state(
                temp, hvac_action="heating" if demand else "idle", feedback_quality="valid"
            ),
            f"sensor.cp_{key}_setpoint_source": state("schedule"),
            f"sensor.cp_{key}_comfort_verdict": state(
                "ok", compliance_pct=pct, overheated_minutes=minutes
            ),
            f"binary_sensor.cp_{key}_heat_request": state("on" if demand else "off"),
        }
        devices[key] = {"id": key, "name": name}
        for eid in sensors:
            entities[eid] = {"entity_id": eid, "device_id": key, "platform": "climatepilot"}
        states.update(sensors)
    for eid, item in states.items():
        item["entity_id"] = eid
        entities.setdefault(eid, {"entity_id": eid, "platform": "climatepilot"})
    return {"states": states, "entities": entities, "devices": devices, "user": {"is_admin": True}}


def render(page: Page, data: dict) -> None:
    page.locator("climatepilot-panel").evaluate(
        "(panel, data) => { panel.hass = {...data, callWS: window.callWS}; }", data
    )


def mount(page: Page) -> None:
    page.route("**/*", lambda route: route.abort())
    page.clock.set_fixed_time(NOW)
    page.set_content(
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
        <style>html,body{height:100%;margin:0}</style>
        <body><climatepilot-panel></climatepilot-panel></body></html>"""
    )
    page.evaluate(
        """([samples, saved]) => {
        window.historyRequests = [];
        window.settingsRequests = [];
        window.callWS = async req => {
            if (req.type === "history/history_during_period") {
                window.historyRequests.push(req);
                if (window.historyError) throw Error("Recorder offline");
                return samples;
            }
            window.settingsRequests.push(structuredClone(req));
            if (req.type === "climatepilot/settings/get") return structuredClone(saved);
            if (req.type === "climatepilot/settings/save") {
                if (window.saveError) throw {code: "invalid_settings", message: "设置保存失败"};
                saved = {entry_id: req.entry_id, revision: "rev-2", settings: structuredClone(req.settings)};
                return structuredClone(saved);
            }
            throw Error("Unexpected WS call: " + req.type);
        };
        window.panelEvents = [];
        for (const type of ['hass-more-info', 'hass-toggle-menu']) {
            document.addEventListener(type, event =>
                window.panelEvents.push([type, event.detail?.entityId ?? null]));
        }
    }""",
        [history(), settings_fixture()],
    )
    page.add_script_tag(
        content=PANEL.read_text(encoding="utf-8") + "\nwindow.testSnap = snapSupply;",
        type="module",
    )
    page.wait_for_function("!!customElements.get('climatepilot-panel')", timeout=5000)
    render(page, fixture())


def check_layout(page: Page) -> None:
    overflow = page.locator("climatepilot-panel").evaluate("""panel => {
        const root = panel.shadowRoot;
        return [document.documentElement, panel,
                ...root.querySelectorAll('.room,.overview,.timeline,.chart,.probes,.settings,button')]
            .filter(el => el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.className || el.tagName, el.scrollWidth, el.clientWidth]);
    }""")
    assert not overflow, overflow


def check_hardening(page: Page) -> None:
    """Use the backend step vectors, then exercise degraded data and diagnostics."""
    vectors = Path(__file__).resolve().parents[1] / "fixtures/supply_steps.json"
    rows = json.loads(vectors.read_text(encoding="utf-8"))
    actual = page.evaluate(
        "rows => rows.map(r => testSnap(r.value, r.low, r.high, r.step, r.origin))", rows
    )
    assert actual == [row["expected"] for row in rows], actual

    data = fixture()
    states = data["states"]
    states["sensor.cp_living_room_effective_setpoint"]["attributes"]["hvac_mode"] = "off"
    states["sensor.cp_living_room_comfort_verdict"]["attributes"].update(
        demand_duty_pct=25, demanding_minutes=360
    )
    bedroom = states["sensor.cp_master_bedroom_comfort_verdict"]
    bedroom["attributes"].update(reason_codes=["below_target_without_demand"], demand_duty_pct=None)
    states["sensor.cp_master_bedroom_zone_temperature"]["state"] = "19"
    cycling = states["sensor.cp_cycling_quality"] = state(
        "poor", quality="valid", includes_dhw=False
    )
    states["binary_sensor.cp_short_cycle_alert"] = state("on")
    month = states["sensor.cp_gas_per_degree_day"] = state(
        "unknown", coverage_this_month=0.78, month_trusted=False, month_reset=True
    )
    supply = states[SUPPLY]["attributes"]
    supply.update(
        executable_suggested=40.5, supply_readback_mismatch=True,
        feedback_blocked_reason="等待采暖燃烧确认",
    )
    render(page, data)
    expect(page.locator(".badge")).to_have_text(["已关闭", "暂无请求"])
    expect(page.locator(".room").first).to_contain_text("已关闭")
    expect(page.locator(".room").last).to_contain_text("低于目标·暂无请求")
    expect(page.locator(".room .good")).to_have_count(0)
    expect(page.locator(".supply b")).to_have_text("40.5°C")
    expect(page.locator(".supply")).to_contain_text("回读未确认")
    analysis = page.locator("details.card")
    analysis.locator("summary").click()
    for value in ("25.0% · 360 分钟", "暂无样本", "检测到短循环", "78.0%", "本月表计重置",
                  "等待采暖燃烧确认"):
        expect(analysis).to_contain_text(value)
    check_layout(page)

    cycling["attributes"]["includes_dhw"] = True
    render(page, data)
    expect(analysis).to_contain_text("可能包含生活热水")
    expect(analysis).not_to_contain_text("检测到短循环")
    supply.update(executable_suggested=None, supply_readback_mismatch=False,
                  supply_readback_pending=True)
    month["attributes"]["month_reset"] = False
    bedroom.update(state("underheating", reason_codes=[]))
    cycling["attributes"].update(quality="unknown", includes_dhw=False)
    render(page, data)
    expect(page.locator(".supply b")).to_have_text("—")
    expect(page.locator(".supply")).to_contain_text("等待锅炉回读")
    expect(analysis).to_contain_text("有房间欠温")
    expect(analysis).to_contain_text("本月样本不足")
    expect(analysis).to_contain_text("数据不足")
    expect(analysis).not_to_contain_text("检测到短循环")
    month["attributes"].update(month_misaligned=True, month_trusted=True, coverage_this_month=1)
    render(page, data)
    expect(analysis).to_contain_text("本月统计口径变更")
    expect(analysis).to_contain_text("下月重新统计")
    month["attributes"].update(month_misaligned=False, meter_reset_detected=True)
    month["state"] = "0.75"
    render(page, data)
    expect(analysis).to_contain_text("0.75 m³/°C·d")
    expect(analysis).not_to_contain_text("本月表计重置")
    analysis.locator("summary").click()
    render(page, fixture())


def check_panel(page: Page, directory: Path | None, name: str) -> None:
    rooms = page.locator(".room")
    expect(rooms).to_have_count(2)
    living = rooms.filter(has_text="客厅地暖")
    bedroom = rooms.filter(has_text="主卧地暖")
    expect(living).to_contain_text("96.2%")
    expect(bedroom).to_contain_text("98.1%")
    expect(living.locator(".minutes.hot")).to_contain_text("8")
    expect(bedroom.locator(".minutes:not(.hot)")).to_contain_text("0")
    expect(page.locator(".badge.heat")).to_have_text("请求供暖")
    expect(page.locator(".headline h3")).to_contain_text("客厅请求供暖")
    assert "请求供暖" in page.locator(".zone").first.get_attribute("title")
    expect(page.locator(".badge.ok")).to_contain_text("已达标")
    expect(page.locator(".overview .tile.active")).to_contain_text("采暖中")
    expect(page.locator(".overview .icon.good")).to_be_visible()
    expect(page.locator(".event.ignition")).to_contain_text("采暖点火")
    expect(page.locator(".timeline")).to_contain_text("08:16")
    expect(page.locator(".badge.heat")).to_have_css("color", "rgb(194, 89, 14)")
    expect(page.locator(".badge.ok")).to_have_css("color", "rgb(23, 120, 80)")
    expect(living.locator(".minutes.hot")).to_have_css("color", "rgb(194, 89, 14)")
    expect(bedroom.locator(".minutes")).to_have_css("color", "rgb(93, 105, 120)")
    expect(page.locator(".overview .tile.active b")).to_have_css("color", "rgb(194, 89, 14)")
    expect(page.locator(".overview .icon.good")).to_have_css("color", "rgb(29, 143, 96)")
    expect(living.locator(".icon.good")).to_be_visible()
    expect(bedroom.locator(".icon.good")).to_be_visible()
    for value in ("39.2", "33.1", "6.1"):
        expect(page.locator(".probes")).to_contain_text(value)
    check_layout(page)

    chart = page.locator(".chart")
    expect(chart.locator("svg")).to_be_visible()
    paths = chart.locator('path[fill="none"]')
    expect(paths).to_have_count(2)
    for line, color in zip(paths.all(), ("rgb(217, 107, 22)", "rgb(29, 143, 96)"), strict=True):
        expect(line).to_have_css("stroke", color)
        expect(line).to_have_css("stroke-dasharray", "none")
        assert line.evaluate("line => line.getTotalLength()") > 0
    expect(chart.locator("rect").first).to_be_visible()
    requests = page.evaluate("historyRequests")
    assert requests and requests[0]["type"] == "history/history_during_period", requests
    assert set(requests[0]["entity_ids"]) == {RETURN, BURN}
    assert requests[0]["no_attributes"] is False
    start = datetime.fromisoformat(requests[0]["start_time"])
    end = datetime.fromisoformat(requests[0]["end_time"])
    assert (end - start).total_seconds() == 86400
    save_preview(page, directory, name)
    page.locator("#weather").click()
    expect(page.locator("#weather")).to_have_attribute("aria-pressed", "true")
    expect(chart).to_contain_text("日间建议供水")
    expect(paths).to_have_count(1)
    expect(chart.locator("circle")).to_be_visible()
    check_layout(page)
    save_preview(page, directory, "weather" if name == "desktop" else "weather-mobile")
    stale = fixture()
    attrs = stale["states"][SUPPLY]["attributes"]
    attrs.update(executable_suggested=None, reason_codes=["no_supply_slot"])
    render(page, stale)
    expect(chart).to_contain_text("无可执行档位")
    stale["states"][SUPPLY]["state"] = "unknown"
    attrs["reason_codes"] = ["invalid_curve"]
    render(page, stale)
    expect(chart).to_contain_text("曲线参数无效")
    stale = fixture()
    stale["states"][SUPPLY]["attributes"]["quality"] = "stale"
    render(page, stale)
    expect(chart.locator("circle")).to_have_count(0)
    expect(chart).to_contain_text("室外读数不可用")
    page.locator("#history").click()
    expect(paths).to_have_count(2)
    assert page.evaluate("historyRequests.length") == 1

    page.locator(f'button[data-entity="{HEATING}"]').click()
    page.locator("button#menu").click()
    assert page.evaluate("panelEvents") == [["hass-more-info", HEATING], ["hass-toggle-menu", None]]

    changed = fixture()
    events = changed["states"][HEATING]["attributes"]["recent_events"]
    events.extend(events * 4)
    changed["states"]["sensor.cp_living_room_zone_temperature"]["state"] = "22.4"
    changed["states"]["binary_sensor.cp_living_room_heat_request"]["state"] = "off"
    changed["states"]["sensor.cp_living_room_comfort_verdict"]["attributes"][
        "overheated_minutes"
    ] = 0
    render(page, changed)
    expect(page.locator(".timeline .event")).to_have_count(10)
    expect(page.locator(".event.ignition")).to_have_count(1)
    expect(living).to_contain_text("22.4")
    expect(living.locator(".minutes.hot")).to_have_count(0)
    expect(page.locator(".badge.heat")).to_have_count(0)

    new_room = ("study", "书房地暖", 20.0, 20.1, False, 99.0, 0)
    extra = fixture([new_room])
    for key in ("states", "entities", "devices"):
        changed[key].update(extra[key])
    render(page, changed)
    expect(rooms).to_have_count(3)
    expect(rooms.filter(has_text="书房地暖")).to_be_visible()
    check_layout(page)
    render(page, extra)
    expect(rooms).to_have_count(1)
    expect(living).to_have_count(0)
    expect(bedroom).to_have_count(0)
    extra["devices"]["study"]["name_by_user"] = "书房 <阁楼> & 楼梯"
    render(page, extra)
    expect(rooms).to_contain_text("书房 <阁楼> & 楼梯")
    check_layout(page)

    offline = fixture()
    for item in offline["states"].values():
        item["state"] = "unavailable"
    render(page, offline)
    expect(page.locator(".badge.heat,.badge.ok,.tile.active,.icon.good")).to_have_count(0)
    expect(page.locator(".overview")).not_to_contain_text("采暖中")
    expect(page.locator(".timeline").filter(has_text="采暖点火")).to_have_count(0)
    expect(rooms.filter(has_text="96.2%")).to_have_count(0)
    expect(page.locator(".probes").filter(has_text="39.2")).to_have_count(0)
    check_layout(page)

    empty = {"states": {}, "entities": {}, "devices": {}}
    render(page, empty)
    expect(rooms).to_have_count(0)
    expect(page.locator(".probes")).to_have_count(0)
    expect(chart).to_contain_text("暂无可读取")
    expect(chart.locator("svg")).to_have_count(0)
    assert page.evaluate("historyRequests.length") == 1

    page.evaluate("() => { window.historyError = true }")
    render(page, fixture())
    expect(chart).to_contain_text("历史数据读取失败")
    expect(chart.locator("svg")).to_have_count(0)
    page.locator("#weather").click()
    expect(chart.locator("circle")).to_be_visible()
    check_layout(page)


def confirm_click(page: Page, selector: str, *, accept: bool) -> None:
    """Exercise the browser confirmation, including the path that keeps edits."""
    seen = []

    def respond(dialog):
        seen.append(dialog.type)
        if accept:
            dialog.accept()
        else:
            dialog.dismiss()

    page.once("dialog", respond)
    page.locator(selector).click()
    assert seen == ["confirm"], (selector, seen)


def check_scroll_refresh(page: Page) -> None:
    """A state update must not clamp the panel to the temporarily empty chart."""
    panel = page.locator("climatepilot-panel")
    page.set_viewport_size({"width": 1080, "height": 650})
    expect(page.locator(".chart svg")).to_be_visible()
    panel.evaluate("el => el.scrollTop = el.scrollHeight")
    bottom = panel.evaluate("el => el.scrollTop")
    assert bottom > 1
    for position in (bottom, bottom // 2):
        panel.evaluate("(el, top) => el.scrollTop = top", position)
        for n in (2, 1, 0):
            data = fixture()
            data["states"]["sensor.cp_active_zones"] = state(n)
            render(page, data)
            expect(page.locator(".overview .tile").nth(4).locator("b")).to_have_text(str(n))
            assert panel.evaluate("el => el.scrollTop") == position
    page.locator("#settings").click()
    expect(page.locator("#cancel")).to_be_visible()
    render(page, fixture())
    page.locator("#back").click()
    assert panel.evaluate("el => el.scrollTop") == bottom // 2


def check_theme(page: Page, directory: Path | None) -> None:
    """HA custom panels may have no definite parent height."""
    panel = page.locator("climatepilot-panel")
    page.add_style_tag(content="html,body{height:auto}")
    page.set_viewport_size({"width": 1408, "height": 940})

    def check_height():
        assert panel.evaluate("""el => el.clientHeight === innerHeight &&
            document.documentElement.scrollHeight === innerHeight""")
        check_layout(page)

    def set_dark(enabled):
        panel.evaluate("""(el, dark) => {
            document.documentElement.style.cssText = dark ? `
                --primary-background-color: #222730;
                --card-background-color: #2c323c;
                --primary-text-color: #f0f3f7;
                --secondary-text-color: #bac3ce;
                --divider-color: #424b59;` : "";
            el.hass = {...el.ha, themes: {darkMode: dark}};
        }""", enabled)

    check_height()
    expect(panel).to_have_css("background-color", "rgb(244, 246, 249)")
    set_dark(True)
    check_height()
    expect(panel).to_have_css("background-color", "rgb(34, 39, 48)")
    expect(page.locator(".overview")).to_have_css("background-color", "rgb(44, 50, 60)")
    expect(page.locator(".room h2").first).to_have_css("color", "rgb(240, 243, 247)")
    expect(page.locator(".badge.heat")).to_have_css("color", "rgb(255, 182, 119)")
    expect(page.locator(".badge.ok")).to_have_css("color", "rgb(120, 220, 174)")
    save_preview(page, directory, "theme-dark")
    page.locator("#settings").click()
    field = page.locator('input[name="outdoor_stale_minutes"]')
    expect(field).to_be_visible()
    check_height()
    expect(field).to_have_css("color-scheme", "dark")
    expect(field).to_have_css("background-color", "rgb(44, 50, 60)")
    expect(page.locator(".settings label").first).to_have_css("color", "rgb(240, 243, 247)")
    expect(page.locator(".settings .hint").first).to_have_css("color", "rgb(186, 195, 206)")
    save_preview(page, directory, "theme-settings")
    page.locator('[data-section="zones"]').click()
    save_preview(page, directory, "rooms-dark")
    page.locator(".help-field:has(textarea) .field-help").first.hover()
    save_preview(page, directory, "rooms-help")
    page.locator('[data-section="weather"]').click()
    expect(page.locator(".curve-preview circle")).to_be_visible()
    save_preview(page, directory, "weather-dark")
    page.locator('[data-section="bindings"]').click()
    field.fill("75")
    set_dark(False)
    expect(field).to_be_focused()
    expect(field).to_have_value("75")
    expect(field).to_have_css("color-scheme", "light")
    expect(field).to_have_css("background-color", "rgb(255, 255, 255)")
    assert page.evaluate("settingsRequests.map(req => req.type)") == [GET_SETTINGS]
    check_height()
    page.set_viewport_size({"width": 390, "height": 640})
    check_height()
    assert panel.evaluate("el => el.scrollHeight > el.clientHeight")
    panel.evaluate("el => el.scrollTop = el.scrollHeight")
    expect(page.locator("#save")).to_be_in_viewport(ratio=1)


def check_compact(page: Page, directory: Path | None) -> None:
    """Three rooms and the raw HA precisions seen on the wall display."""
    data = fixture(
        [
            ("living_room", "客厅地暖", 25, 19, False, 46.3, 0),
            ("master_bedroom", "主卧地暖", 22.5, 19, False, 45.4, 14.2),
            ("bedroom", "次卧地暖", 25, 19, False, 47.0, 0),
        ]
    )
    states = data["states"]
    states[HEATING] = state("observe", summary="观察模式，仅监测，不控制锅炉", recent_events=[])  # noqa: RUF001
    states["select.cp_control_mode"] = state("observe")
    states["sensor.cp_active_zones"] = state(0)
    states["climate.cp_system_thermostat"]["attributes"]["temperature"] = 25
    states["sensor.cp_outdoor_temperature"] = state(14.3125)
    states["sensor.cp_supply_temperature"] = state(40)
    states[SUPPLY] = state(
        40.22916666667,
        outdoor=14.3125,
        base_suggested=40.22916666667,
        quality="valid",
        feedback_trim=0,
        weather_curve={"points": [[-20, 50], [14.3125, 40.22916666667], [30, 35]]},
    )
    for key, item in states.items():
        if key.endswith("_effective_setpoint"):
            item["attributes"].update(source="manual", summary="低于目标，未要热")  # noqa: RUF001
        if key.endswith("_setpoint_source"):
            item["state"] = "manual"
    render(page, data)
    panel = page.locator("climatepilot-panel")
    expect(page.locator(".overview .tile").nth(5).locator("b")).to_have_text("14.3°C")
    expect(page.locator(".overview .tile").nth(6).locator("b")).to_have_text("40°C")
    expect(page.locator(".overview .tile").nth(7).locator("b")).to_have_text("40.0°C")
    expect(page.locator(".supply b")).to_have_text("40°C")
    expect(page.locator(".badge")).to_have_text(["暂无请求"] * 3)
    assert "暂无请求" in page.locator(".zone").first.get_attribute("title")
    expect(page.locator(".overview .tile b").first).to_have_css("font-size", "16px")
    page.locator("#weather").click()
    expect(page.locator(".legend b")).to_have_text("40°C")
    page.locator("#history").click()
    for width, height in [(1408, 815), (1280, 720), (1080, 720), (390, 844), (320, 640)]:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        check_layout(page)
        if width >= 1080:
            states[HEATING]["attributes"]["recent_events"] = fixture()["states"][HEATING][
                "attributes"
            ]["recent_events"]
            render(page, data)
            layout = panel.evaluate("""panel => {
                const root = panel.shadowRoot;
                const rects = [...root.querySelectorAll('.room')].map(e => e.getBoundingClientRect());
                const tile = root.querySelector('.overview .tile').getBoundingClientRect();
                return [new Set(rects.map(r => r.top)).size, tile.width, tile.height,
                        panel.scrollHeight - panel.clientHeight];
            }""")
            assert layout[0] == 1 and layout[1] <= 155 and layout[2] <= 90, (width, layout)
            assert layout[3] <= 1, (width, layout)
        states[HEATING]["attributes"]["recent_events"] = []
        render(page, data)
        if directory and width in (1408, 390):
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=directory / f"compact-{width}.png")

    page.set_viewport_size({"width": 1080, "height": 720})
    page.locator("#settings").click()
    for group in ("bindings", "weather", "probes", "diagnostics", "energy", "zones"):
        page.locator(f'[data-section="{group}"]').click()
        if group == "zones":
            page.locator("#add-zone").click()
            page.locator("select[name=entity_id]").last.select_option("climate.study")
            page.locator("input[name=name]").last.fill("书房地暖")
            page.locator("[data-zone] summary").last.click()
            tops = page.locator("[data-zone]").evaluate_all(
                "els => els.map(el => el.getBoundingClientRect().top)"
            )
            assert len(tops) == 3 and len(set(tops)) == 1, tops
        check_layout(page)
        expect(page.locator(".hint:visible")).to_have_count(0)
        helpers = page.locator(".field-help")
        expect(helpers).to_have_count(page.locator(".hint").count())
        expect(helpers.first).to_be_visible()
        if group == "probes":
            pair = page.locator(".help-field:has(.range)")
            expect(pair.locator(".field-help")).to_have_count(1)
            pair.locator(".field-help").hover()
            expect(pair.get_by_role("tooltip")).to_contain_text("合理温差范围")
            page.locator(".settings h2").hover()
        label = page.locator(".settings label").first
        expect(label).to_have_css("font-size", "12px")
        expect(label).to_have_css("font-weight", "600")
        expect(label.locator(".hint")).to_have_css("font-size", "11px")
        expect(label.locator(".hint")).to_have_css("font-weight", "400")
        expect(label.locator("input, select")).to_have_css("font-weight", "400")
        assert panel.evaluate("el => el.scrollHeight <= el.clientHeight + 1"), group
        expect(page.locator("#save")).to_be_in_viewport(ratio=1)
        if directory and group in ("bindings", "zones", "weather", "diagnostics", "probes"):
            page.screenshot(path=directory / f"compact-{group}.png")
        page.locator("#show-hints").click()
        expect(label.locator(".hint")).to_be_visible()
        expect(helpers.first).to_be_hidden()
        check_layout(page)
        assert panel.evaluate("el => el.scrollHeight <= el.clientHeight + 1"), group
        page.locator("#show-hints").click()


def check_guidance(page: Page, directory: Path | None, name: str) -> None:
    """Exercise draft-only changes, including resets with unrelated edits."""
    def field(key):
        return page.locator(f'.settings [name="{key}"]').first

    def section(key):
        page.locator(f'[data-section="{key}"]').click()
        check_layout(page)
        expect(page.locator(".settings")).not_to_contain_text("undefined")

    hints = page.locator("#show-hints")
    expect(hints).to_have_attribute("aria-checked", "false")
    expect(page.locator(".hint").first).to_be_hidden()
    outdoor = page.get_by_role("button", name="室外读数有效期")
    if name == "mobile":
        outdoor.tap()
    else:
        outdoor.hover()
    expect(page.locator('[role="tooltip"]:visible')).to_contain_text("超时未更新")
    hints.click()
    expect(page.locator(".hint").first).to_be_visible()
    expect(outdoor).to_be_hidden()
    field("outdoor_stale_minutes").fill("45")
    hints.click()
    expect(page.locator(".hint").first).to_be_hidden()
    section("probes")
    expect(hints).to_have_attribute("aria-checked", "false")
    hints.click()
    expect(page.locator(".hint").first).to_be_visible()
    expect(page.locator(".diagnostic-badge")).to_have_text("仅用于诊断")
    expect(page.locator(".range input")).to_have_count(2)
    if name == "mobile":
        expect(page.locator(".range")).to_have_css("font-size", "13px")
        expect(page.locator(".range .hint")).to_have_css("font-size", "12px")
    for key, value in (("probe_stale_seconds", "15"), ("probe_frozen_seconds", "60"),
                       ("delta_t_window_seconds", "60")):
        expect(field(key)).to_have_value(value)
    save_preview(page, directory, f"probes-{name}")
    field("probe_stale_seconds").fill("2.5")
    field("delta_t_healthy_min").fill("4")
    confirm_click(page, "#reset-defaults", accept=False)
    expect(field("probe_stale_seconds")).to_have_value("2.5")
    confirm_click(page, "#reset-defaults", accept=True)
    expect(field("probe_stale_seconds")).to_have_value("15")
    expect(field("delta_t_healthy_min")).to_have_value("5")
    section("diagnostics")
    expect(page.locator("label:has(.diagnostic-badge) input")).to_have_attribute(
        "name", "short_cycle_seconds"
    )
    expect(field("short_cycle_seconds")).to_have_value("5")
    expect(field("startup_grace")).to_have_value("2")
    expect(field("periodic_audit")).to_have_value("15")
    field("startup_grace").fill("0")
    section("bindings")
    expect(field("outdoor_stale_minutes")).to_have_value("45")
    confirm_click(page, "#reset-defaults", accept=True)
    expect(field("outdoor_stale_minutes")).to_have_value("90")
    expect(field("supply_probe_entity")).to_have_value("sensor.pipe_alt")
    section("diagnostics")
    expect(field("startup_grace")).to_have_value("0")
    confirm_click(page, "#reset-defaults", accept=True)
    expect(field("startup_grace")).to_have_value("2")
    section("weather")
    chart = page.locator(".curve-preview")
    expect(chart.locator("circle")).to_be_visible()
    expect(chart).to_contain_text("待核对设备")
    section("bindings")
    field("boiler_entity").select_option("climate.boiler")
    section("weather")
    expect(chart).to_contain_text("日间曲线 41.0°C")
    expect(chart.locator("b")).to_have_text("41°C")
    expect(chart).to_contain_text("室温微调 -1.0°C")
    expect(chart.locator('path[fill="none"]')).to_have_count(2)
    field("supply_design").fill("47")
    expect(chart).to_contain_text("日间曲线 42.8°C")
    expect(chart.locator("b")).to_have_text("43°C")
    expect(chart).to_contain_text("室温微调 0.0°C")
    field("outdoor_stop").fill("0")
    expect(chart).to_contain_text("需高于")
    expect(chart.locator("circle")).to_have_count(0)
    field("outdoor_stop").fill("10")
    field("supply_design").fill("39")
    expect(chart).to_contain_text("不能低于")
    for key, value in (("supply_design", "40.5"), ("supply_eco", "40.5"),
                       ("supply_min", "40.2"), ("supply_max", "40.8")):
        field(key).fill(value)
    expect(chart).to_contain_text("没有锅炉可用档位")
    field("supply_max").fill("48")
    field("supply_min").fill("35")
    field("supply_eco").fill("40")
    field("supply_design").fill("45")
    field("night_offset").fill("-2")
    updated = fixture()
    attrs = updated["states"][SUPPLY]["attributes"]
    attrs["weather_curve"]["night"] = True
    render(page, updated)
    expect(chart).to_contain_text("夜间曲线 40.0°C")
    expect(chart.locator("b")).to_have_text("40°C")
    expect(chart).to_contain_text("室温微调 0.0°C")
    expect(chart.locator("circle")).to_have_css("fill", "rgb(29, 143, 96)")
    field("weather_feedback_enabled").uncheck()
    expect(chart.locator("b")).to_have_text("40°C")
    field("night_offset").fill("-6")
    expect(chart).to_contain_text("夜间曲线 36.0°C")
    expect(chart.locator("b")).to_have_text("40°C")
    field("supply_min").fill("40")
    expect(chart).to_contain_text("夜间曲线 40.0°C")
    expect(chart.locator("b")).to_have_text("40°C")
    attrs["quality"] = "stale"
    render(page, updated)
    expect(chart).to_contain_text("当前室外读数不可用")
    expect(chart.locator("circle")).to_have_count(0)
    expect(chart.locator("svg")).to_be_visible()
    render(page, fixture())
    confirm_click(page, "#reset-defaults", accept=True)
    expect(chart.locator('path[fill="none"]')).to_have_count(1)
    expect(field("weather_mode")).to_have_value("apply")
    expect(field("weather_feedback_enabled")).not_to_be_checked()
    expect(field("supply_max")).to_have_value("55")
    section("energy")
    expect(page.locator(".settings")).to_contain_text("本月暂停计算每度日用气量")
    field("degree_day_base_c").fill("17")
    confirm_click(page, "#reset-defaults", accept=True)
    expect(field("degree_day_base_c")).to_have_value("15.5")
    expect(field("gas_meter_entity")).to_have_value("sensor.gas_meter")
    section("zones")
    expect(hints).to_have_attribute("aria-checked", "true")
    expect(page.locator(".settings")).to_contain_text("每天重复")
    hints.click()
    field("mode").select_option("comfort")
    first = page.locator("[data-zone]").first
    other = page.locator("[data-zone]").last.locator("[name=slots]")
    original = other.input_value()
    for label, schedule_text in [
        ("恒温舒适", "00:00=21"),
        ("轻度节能", "06:00=21 / 23:00=20"),
        ("工作日节能", "06:00=21 / 09:00=19.5 / 17:00=21 / 23:00=19.5"),
    ]:
        first.get_by_role("button", name=label).click()
        expect(field("slots")).to_have_value(schedule_text)
        expect(other).to_have_value(original)
        expect(field("mode")).to_have_value("comfort")
    field("slots").fill("07:00=21")
    expect(first.locator("[data-schedule][aria-pressed=true]")).to_have_count(0)
    expect(first.locator("strong")).to_have_text("客厅地暖")
    expect(first.locator("summary")).to_be_visible()
    expect(field("override_minutes")).to_be_hidden()
    schedule = first.locator(".help-field:has(textarea)")
    help_button = schedule.get_by_role("button", name="每日时间与温度说明")
    tip = schedule.locator('[role="tooltip"]')
    expect(switch := page.locator("#show-hints")).to_have_attribute("aria-checked", "false")
    if name == "mobile":
        help_button.tap()
        expect(tip).to_be_visible()
        field("slots").tap()
    else:
        help_button.hover()
        expect(tip).to_be_visible()
        expect(tip).to_contain_text("06:00=22")
        field("slots").hover()
        expect(tip).to_be_hidden()
        field("slots").focus()
        page.keyboard.press("Tab")
        expect(help_button).to_be_focused()
        expect(tip).to_be_visible()
        page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    switch.click()
    expect(schedule.locator(".hint")).to_be_visible()
    expect(help_button).to_be_hidden()
    switch.click()
    first.locator("summary").click()
    expect(field("override_minutes")).to_be_visible()
    field("override_minutes").fill("30")
    first.locator("summary").click()
    expect(field("override_minutes")).to_have_value("30")
    expect(field("slots")).to_have_value("07:00=21")
    confirm_click(page, "#reset-defaults", accept=True)
    expect(field("override_minutes")).to_have_value("120")
    expect(field("mode")).to_have_value("comfort")
    expect(field("slots")).to_have_value("07:00=21")
    expect(field("entity_id")).to_have_value("climate.living_room")
    assert page.evaluate("settingsRequests.length") == 1


def check_presets(page: Page, directory: Path | None, name: str) -> None:
    presets = page.locator("[data-preset]")
    selected = page.locator('[data-preset][aria-pressed="true"]')
    design = page.locator("[name=supply_design]")
    low = page.locator("[name=supply_min]")
    high = page.locator("[name=supply_max]")
    expect(presets).to_have_count(3)
    expect(selected).to_have_count(0)
    for index, supply in enumerate((42, 45, 48)):
        presets.nth(index).click()
        expect(presets.nth(index)).to_have_attribute("aria-pressed", "true")
        expect(selected).to_have_count(1)
        expect(design).to_have_value(str(supply))
        expect(page.locator("[name=outdoor_design]")).to_have_value("0")
        expect(page.locator("[name=outdoor_stop]")).to_have_value("15")
        expect(page.locator("[name=supply_eco]")).to_have_value("40")
        expect(page.locator("[name=weather_mode]")).to_have_value("apply")
        expect(page.locator("[name=night_offset]")).to_have_value("-2")
        expect(low).to_have_value("35")
        expect(high).to_have_value("48")
    check_layout(page)
    low.fill("41")
    expect(page.locator("[data-preset]:disabled")).to_have_count(3)
    low.fill("35")
    high.fill("45")
    expect(presets.last).to_be_disabled()
    expect(presets.last).to_contain_text("超出供水范围")
    expect(presets.nth(1)).to_be_enabled()
    high.fill("48")
    presets.nth(1).click()
    save_preview(page, directory, f"presets-{name}")
    design.fill("44")
    expect(selected).to_have_count(0)
    assert SAVE_SETTINGS not in page.evaluate("settingsRequests.map(req => req.type)")


def check_settings(page: Page, directory: Path | None, name: str) -> None:
    visible_fields = set()

    def section(key):
        page.locator(f'button[data-section="{key}"]').click()
        visible_fields.update(
            page.locator(".settings [name]").evaluate_all("nodes => nodes.map(n => n.name)")
        )
        check_layout(page)

    guest = fixture()
    guest["user"]["is_admin"] = False
    render(page, guest)
    expect(page.locator("#settings")).to_be_hidden()
    assert not page.evaluate("settingsRequests")

    render(page, fixture())
    page.locator("#settings").click()
    settings = page.locator(".settings")
    expect(settings).to_be_visible()
    assert page.evaluate("settingsRequests.map(req => req.type)") == [GET_SETTINGS]
    expect(page.locator("#save")).to_be_disabled()
    section("bindings")
    probe = page.locator('select[name="supply_probe_entity"]')
    expect(probe).to_have_value("sensor.pipe_s")
    save_preview(page, directory, "settings" if name == "desktop" else "settings-mobile")
    boiler = page.locator('select[name="boiler_entity"]')
    expect(boiler.locator('option[value="climate.cp_system_thermostat"]')).to_have_count(0)
    expect(probe.locator('option[value="sensor.gas_meter"]')).to_have_count(0)
    checks = page.locator('input[name^="verify_"]:checked')
    expect(checks).to_have_count(3)
    boiler.select_option("climate.study")
    expect(checks).to_have_count(0)
    probe.select_option("sensor.pipe_alt")
    expect(page.locator("#save")).to_be_enabled()
    check_guidance(page, directory, name)
    section("bindings")
    confirm_click(page, "#cancel", accept=False)
    expect(probe).to_have_value("sensor.pipe_alt")
    section("weather")
    page.locator("[data-preset]").first.click()
    confirm_click(page, "#cancel", accept=True)
    expect(settings).to_be_hidden()
    assert page.evaluate("settingsRequests.length") == 1

    page.locator("#settings").click()
    expect(probe).to_have_value("sensor.pipe_s")
    expect(boiler).to_have_value("climate.boiler")
    expect(checks).to_have_count(3)
    probe.select_option("sensor.pipe_alt")
    section("weather")
    expect(page.locator("[name=supply_design]")).to_have_value("45")
    expect(page.locator("[name=outdoor_stop]")).to_have_value("10")
    page.locator('[name="night_offset"]').fill("-2")
    check_presets(page, directory, name)
    section("diagnostics")
    page.locator('[name="short_cycle_seconds"]').fill("6")
    page.locator('[name="startup_grace"]').fill("1.5")
    page.locator('[name="periodic_audit"]').fill("10")
    section("energy")
    page.locator('[name="degree_day_base_c"]').fill("16")
    section("probes")
    page.locator('[name="probe_stale_seconds"]').fill("20")
    page.locator('[name="probe_frozen_seconds"]').fill("45")
    page.locator('[name="delta_t_window_seconds"]').fill("30")
    section("zones")
    slots = page.locator('textarea[name="slots"]')
    expect(slots).to_have_count(2)
    new_slots = "06:00=21 / 22:00=19"
    slots.first.fill(new_slots)
    page.locator("#add-zone").click()
    expect(slots).to_have_count(3)
    page.locator(".remove-zone").last.click()
    expect(slots).to_have_count(2)
    page.locator("#add-zone").click()
    page.locator('select[name="entity_id"]').last.select_option("climate.study")
    page.locator('input[name="name"]').last.fill("书房")
    page.locator("[data-zone]").last.get_by_role("button", name="轻度节能").click()
    check_layout(page)

    # A live HA state change must not reset unsaved input.
    updated = fixture()
    updated["states"][RETURN]["state"] = "34.1"
    render(page, updated)
    expect(slots.first).to_have_value(new_slots)
    last = page.locator("[data-zone]").last
    expect(last.locator("strong")).to_have_text("书房")
    last.locator("[name=min_temp]").fill("1")
    last.locator("summary").click()
    page.locator("#save").click()
    expect(last.locator("[name=min_temp]")).to_be_visible()
    last.locator("[name=min_temp]").fill("16")
    section("bindings")
    expect(probe).to_have_value("sensor.pipe_alt")
    confirm_click(page, "#save", accept=False)
    assert SAVE_SETTINGS not in page.evaluate("settingsRequests.map(req => req.type)")
    page.evaluate("() => { window.saveError = true }")
    confirm_click(page, "#save", accept=True)
    expect(settings.locator(".error")).to_be_visible()
    expect(probe).to_have_value("sensor.pipe_alt")
    expect(page.locator("#save")).to_be_enabled()
    check_layout(page)
    page.evaluate("() => { window.saveError = false }")
    confirm_click(page, "#save", accept=True)
    expect(settings).to_be_hidden()
    expect(page.locator(".overview")).to_be_visible()

    requests = page.evaluate("settingsRequests")
    saves = [req for req in requests if req["type"] == SAVE_SETTINGS]
    assert len(saves) == 2 and saves[0] == saves[1], requests
    assert saves[1]["entry_id"] == "test-entry" and saves[1]["revision"] == "rev-1"
    saved = saves[1]["settings"]
    expected = settings_fixture()["settings"]
    expected.update(
        supply_probe_entity="sensor.pipe_alt",
        night_offset=-2,
        supply_design=44,
        outdoor_stop=15,
        short_cycle_seconds=360,
        startup_grace=90,
        periodic_audit=600,
        probe_frozen_seconds=2700,
        delta_t_window_seconds=1800,
        degree_day_base_c=16,
        probe_stale_seconds=1200,
    )
    zones = saved.pop("zones")
    old_zones = expected.pop("zones")
    assert visible_fields == set(expected) | (set(old_zones[0]) - {"zone_id"})
    old_zones[0]["slots"] = new_slots
    assert saved == expected, saved
    assert len(zones) == 3 and zones[:2] == old_zones, zones
    assert zones[-1]["zone_id"] == ""
    assert zones[-1]["entity_id"] == "climate.study"
    assert zones[-1]["name"] == "书房"
    assert zones[-1]["slots"] == "06:00=21 / 23:00=20"

    page.locator("#settings").click()
    expect(probe).to_have_value("sensor.pipe_alt")
    boiler.select_option("climate.living_room")
    page.locator('input[name="verify_min_flow_hydraulics"]').check()
    page.evaluate("() => { window.saveError = true }")
    confirm_click(page, "#save", accept=True)
    assert page.evaluate("settingsRequests.at(-1).settings.verified_boiler_entity") == (
        "climate.living_room"
    )
    confirm_click(page, "#back", accept=True)
    expect(settings).to_be_hidden()
    page.locator("#settings").click()
    expect(probe).to_have_value("sensor.pipe_alt")
    render(page, guest)
    expect(settings).to_be_hidden()
    expect(page.locator("#settings")).to_be_hidden()


def save_preview(page: Page, directory: Path | None, name: str) -> None:
    if not directory:
        return
    directory.mkdir(parents=True, exist_ok=True)
    # The HA panel scrolls internally. Resize to include the lower cards.
    viewport = page.viewport_size
    height = page.locator("climatepilot-panel").evaluate("el => el.scrollHeight")
    page.set_viewport_size({**viewport, "height": height})
    page.screenshot(path=directory / f"{name}.png")
    page.set_viewport_size(viewport)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview-dir", type=Path)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for name, width, height in [("desktop", 1440, 900), ("mobile", 390, 844)]:
            page = browser.new_page(
                viewport={"width": width, "height": height},
                timezone_id="Asia/Shanghai",
                device_scale_factor=2,
                has_touch=name == "mobile",
            )
            errors = []
            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
            mount(page)
            check_hardening(page)
            check_panel(page, args.preview_dir, name)
            page.evaluate("() => { window.historyError = false }")
            check_settings(page, args.preview_dir, name)
            assert not errors, errors
            page.close()
            print(f"OK: {name} ({width}x{height})")
        page = browser.new_page(
            viewport={"width": 1408, "height": 815}, timezone_id="Asia/Shanghai"
        )
        mount(page)
        check_compact(page, args.preview_dir)
        print("OK: compact three-room layout and temperature precision")
        page.close()
        page = browser.new_page(timezone_id="Asia/Shanghai")
        mount(page)
        check_theme(page, args.preview_dir)
        page.close()
        page = browser.new_page(timezone_id="Asia/Shanghai")
        mount(page)
        check_scroll_refresh(page)
        print("OK: scroll retained on HA updates")
        print("OK: HA themes, settings draft and full-height panel")
        browser.close()


if __name__ == "__main__":
    main()
