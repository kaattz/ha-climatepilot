"""Standalone browser regression for the sidebar panel.

Run with a Python environment containing Playwright and its Chromium browser:
    python tests/browser/check_panel.py [--preview-dir scratch/panel]

Only the production component runs in the page. All HA inputs below are test
fixtures and all network traffic is blocked.
"""

import argparse
import json
import runpy
from datetime import datetime, timedelta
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
        "gas_meters": {
            "sensor.gas_meter": "total",
            "sensor.other_gas_meter": "total",
            "sensor.compteur_b": "daily",
            "sensor.daily_gas_consumption": "daily",
        },
        "settings": {
            "boiler_entity": "climate.boiler",
            "burner_state_entity": "sensor.burner",
            "dhw_burner_state_entity": None,
            "burner_confirmed": False,
            "outdoor_temperature_entity": "sensor.outdoor",
            "heating_reminder_weather_entity": None,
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
    values["sensor.hotwater"] = state("Burning", friendly_name="生活热水燃烧")
    values["sensor.rinnai_heating_burning_state"] = state("Standby")
    values["sensor.rinnai_hot_water_burning_state"] = state("Standby")
    values["sensor.spare_flame"] = state("idle")
    values["sensor.rinnai_total_hot_water_burning_time"] = state(
        "unknown",
        friendly_name="热水累计燃烧时长",
        unit_of_measurement="min",
        state_class="total_increasing",
    )
    values["sensor.burner_starts"] = state("12", friendly_name="采暖点火次数")
    values["sensor.sun_curtain_lux_learning"] = state("learning")
    values["sensor.vacuum_status"] = state("Standby", friendly_name="扫地机 状态")
    values["sensor.sound_playing_state"] = state("idle", friendly_name="音箱 播放状态")
    values["sensor.water_meter"] = state("22", device_class="water", unit_of_measurement="m³")
    values["sensor.gas_label_only"] = state("12", unit_of_measurement="m³")
    for name, title in (
        ("daily_gas_consumption", "每日用气量"),
        ("gas_month", "本月燃气"),
        ("other_gas_meter", "表二"),
        ("compteur_b", "B"),
        ("gas_year", "年度用量"),
    ):
        values[f"sensor.{name}"] = state(
            "12",
            friendly_name=title,
            device_class="gas",
            unit_of_measurement="m³",
            state_class="total_increasing",
        )
    values["weather.daily"] = state("cloudy", supported_features=3, friendly_name="逐日天气")
    values["weather.hourly"] = state("sunny", supported_features=2)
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
            start = datetime.fromtimestamp(seconds - 240, NOW.tzinfo)
            samples[BURN].append(
                {
                    "lu": start.timestamp(),
                    "s": "360",
                    "a": {
                        "burning": stage == 0,
                        "kind": "heating",
                        "quality": "valid",
                        "current_duration": 0,
                        "heating_started_at": start.isoformat() if stage == 0 else None,
                        "heating_valid_until": (start + timedelta(minutes=30)).isoformat(),
                    },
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


def advisor_fixture(data):
    """Independent read-model fixture. Only the server response authorizes room details."""
    states = data["states"]
    heat = states.get(HEATING) or {}
    attrs = heat.get("attributes", {}) if heat.get("state") != "unavailable" else {}
    controls = attrs.get("heating_controls", {})
    result = {
        "entry_id": controls.get("entry_id", "test-entry"),
        "advisor_revision": attrs.get("advisor_revision", "a1"),
        "overview": attrs.get("summary"),
        "timeline": attrs.get("recent_events", []),
        "switch_revision": controls.get("revision"),
        "rooms": {},
        "items": [],
        "days": [],
        "heating_since": (NOW - timedelta(days=2)).isoformat(),
    }
    for key, dev in data.get("devices", {}).items():
        target = states.get(f"sensor.cp_{key}_effective_setpoint")
        if not target or target["state"] == "unavailable":
            continue
        zid = target["attributes"].get("zone_id", key)
        temp = float(states[f"sensor.cp_{key}_zone_temperature"]["state"])
        value = float(target["state"])
        on = target["attributes"]["hvac_mode"] == "heat"
        request = states[f"binary_sensor.cp_{key}_heat_request"]["state"] == "on"
        status = "off" if not on else "cold" if value - temp >= 1.5 else "ok"
        result["rooms"][zid] = {
            "name": dev.get("name_by_user", dev["name"]),
            "on": on,
            "current": temp,
            "target": value,
            "plan": value,
            "request": request,
            "status": status,
            "legacy_comfort": True,
            "label": {"off": "已关闭", "ok": "已达标", "cold": "低于目标·暂无请求"}[status],
        }
    return result


def render(page: Page, data: dict, report=None) -> None:
    page.locator("climatepilot-panel").evaluate(
        """(panel, [data, result]) => {
            window.advisor = result;
            panel.hass = {...data, callWS: window.callWS};
        }""",
        [data, report if report is not None else advisor_fixture(data)],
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
        window.heatingRequests = [];
        window.advisorRequests = [];
        window.samples = samples;
        window.callWS = async req => {
            if (req.type === "climatepilot/advisor/get") {
                window.advisorRequests.push(req);
                const result = structuredClone(window.advisor);
                if (window.holdRead) await new Promise(r => { window.releaseRead = r; });
                if (window.readError) throw Error("Not authorized");
                return result;
            }
            if (req.type === "climatepilot/heating/set") {
                window.heatingRequests.push(structuredClone(req));
                return new Promise((resolve, reject) => {
                    window.finishHeating = resolve;
                    window.failHeating = reject;
                });
            }
            if (req.type === "history/history_during_period") {
                window.historyRequests.push(req);
                if (window.historyError) throw Error("Recorder offline");
                return samples;
            }
            window.settingsRequests.push(structuredClone(req));
            if (req.type === "climatepilot/settings/get") {
                if (window.loadError) throw {code: "busy", message: "正在处理采暖操作。请稍后再试"};
                const result = structuredClone(saved);
                if (window.legacySettings) delete result.settings.heating_reminder_weather_entity;
                if (window.previousDhw) result.settings.dhw_burner_state_entity = window.previousDhw;
                if (window.strategyFixture) result.settings = structuredClone(window.strategyFixture);
                return result;
            }
            if (req.type === "climatepilot/settings/save") {
                if (window.busy) {
                    saved.revision = "after-switch";
                    saved.settings.weather_feedback_max_trim = 2;
                    throw {code: "busy", message: "采暖开关操作尚未结束"};
                }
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


def advisor_sample(data):
    report = advisor_fixture(data)
    report["overview"] = "观察模式"
    report["rooms"]["living_room"].update(
        current=19,
        target=19,
        plan=22,
        request=False,
        status="ok",
        label="已达标",
        advice="对照温控器设定",
        seconds=3600,
    )
    report["rooms"]["master_bedroom"].update(
        current=19,
        target=21,
        request=False,
        status="cold",
        label="持续偏冷",
        advice="检查温控器",
        seconds=3600,
    )
    report["combinations"] = {
        "stats": [
            {
                "zone_ids": ["living_room", "master_bedroom"],
                "total_seconds": 1800,
                "count": 2,
                "average_seconds": 900,
                "longest_seconds": 1200,
                "share": 1,
            },
            {
                "zone_ids": [],
                "total_seconds": 3600,
                "count": 1,
                "average_seconds": 3600,
                "longest_seconds": 3600,
                "share": 0,
            },
        ]
    }
    report["combination_coverage_complete"] = False
    report["items"] = [
        {
            "category": "local_cold",
            "summary": "主卧温度偏低",
            "advice": "先检查主卧温控器",
            "evidence": "连续 60 分钟",
            "reason": "主卧暂无请求",
            "rooms": ["master_bedroom"],
        },
    ]
    report["days"] = [
        {
            "date": (NOW - timedelta(days=i)).date().isoformat(),
            "today": i == 0,
            "missing": i == 2,
            "reason": "缺少当日资料" if i == 2 else "",
            "rooms": {
                "living_room": {
                    "seconds": 3600,
                    "percent": 100,
                    "cold": 0,
                    "hot": 0,
                    "label": "达标",
                },
                "master_bedroom": {
                    "seconds": 3600,
                    "percent": 0,
                    "cold": 3600,
                    "hot": 0,
                    "label": "当天新发" if i == 0 else "未达持续门槛",
                },
            },
            "heating": 1200,
            "dhw": None,
            "heating_label": "",
            "dhw_label": "未绑定",
            "gas": 1,
            "gas_unit": "m³",
            "gas_at": NOW.replace(hour=0, minute=2).isoformat(),
            "outdoor": 1.3,
            "short": 0,
            "cycles": 0,
        }
        for i in range(8)
    ]
    report["short"] = {
        "week": {
            "start": "2026-12-05",
            "end": "2026-12-11",
            "days": 7,
            "short": 4,
            "cycles": 22,
            "excluded": 1,
            "reason": "中途故障",
        },
        "month": {
            "start": "2026-11-12",
            "end": "2026-12-11",
            "days": 30,
            "excluded": 3,
            "single": {"short": 10, "cycles": 20},
            "multi": {"short": 1, "cycles": 20},
            "reason": "门槛未标定",
            "groups": [],
        },
    }
    return report


def check_room_cards(page: Page, directory: Path | None, name: str) -> None:
    """Keep the schedule, weather suggestion, active target and readback distinct."""
    data = fixture(
        [
            ("living_room", "客厅地暖", 22, 20, True, 43.9, 0),
            ("master_bedroom", "主卧地暖", 22, 20, True, 37.1, 0),
            ("bedroom", "次卧地暖", 22, 18, True, 5.1, 0),
        ]
    )
    states = data["states"]
    states[HEATING]["attributes"]["heating_controls"] = {
        "entry_id": "test-entry",
        "revision": "three-on",
        "phase": "idle",
        "message": "",
        "on": True,
        "restore_count": 3,
        "total_count": 3,
    }
    report = advisor_fixture(data)
    for key, room in report["rooms"].items():
        room.update(plan=19, label="暂时偏冷")
        states[f"sensor.cp_{key}_setpoint_source"]["state"] = "daytime"
        states[f"sensor.cp_{key}_effective_setpoint"]["attributes"].update(
            zone_id=key,
            source="daytime",
            unit_of_measurement="°C",
            daytime={
                "mode": "auto",
                "applied": True,
                "slot": "09:00",
                "end": "17:00",
                "schedule": 19,
                "base": 21,
                "before_restore": 21.5,
                "target": 22,
                "effective": 22,
                "reason": "室温保护 · 提前恢复下一时段",
            },
        )
    render(page, data, report)
    group = page.locator(".rooms")
    cards = group.locator(".room")
    expect(cards.locator("h2")).to_have_text(["客厅地暖", "主卧地暖", "次卧地暖"])
    expect(cards.locator("[role=switch][aria-checked=true]")).to_have_count(3)
    expect(cards.locator(".room-request")).to_have_text(["请求供暖"] * 3)
    expect(cards.locator(".room-comfort")).to_have_text(["暂时偏冷"] * 3)
    expect(cards.locator(".room-reason")).to_have_text(["提前恢复"] * 3)
    expect(cards.locator("details[open]")).to_have_count(0)
    for index, indoor in enumerate(["20°C", "20°C", "18°C"]):
        cols = cards.nth(index).locator(".room-temperatures button")
        expect(cols.locator("small")).to_have_text(["实际室温", "当前目标", "温控设定"])
        expect(cols.locator("b")).to_have_text([indoor, "22°C", "22°C"])
        expect(cols.nth(1).locator("b")).to_have_css("color", "rgb(194, 89, 14)")
    assert "19°C" not in group.inner_text()
    check_layout(page)
    sizes = cards.evaluate_all("els => els.map(el => [el.offsetTop, el.offsetHeight])")
    assert len({top for top, _ in sizes}) == (3 if name == "mobile" else 1), sizes
    if name == "mobile":
        assert max(height for _, height in sizes) <= 160, sizes
    if directory:
        directory.mkdir(parents=True, exist_ok=True)
        group.screenshot(path=directory / f"rooms-{name}.png")

    living = cards.first
    summary = living.locator("summary")
    summary.press("Enter")
    expect(living.locator("details")).to_have_attribute("open", "")
    plan = living.locator(".room-plan")
    expect(plan).to_have_text("原始日程 19°C → 天气调温 21.5°C → 提前恢复 22°C")
    expect(plan).to_have_attribute("data-entity", "sensor.cp_living_room_setpoint_source")
    check_layout(page)
    if directory:
        living.screenshot(path=directory / f"room-expanded-{name}.png")

    # A preview may differ from both the active target and the thermostat's setting.
    effective = states["sensor.cp_living_room_effective_setpoint"]
    daytime = effective["attributes"]["daytime"]
    effective.update(state="19")
    effective["attributes"]["source"] = "schedule"
    states["sensor.cp_living_room_setpoint_source"]["state"] = "schedule"
    daytime.update(mode="preview", applied=False, target=21.5, effective=19, reason="按预报调温")
    render(page, data, report)
    values = living.locator(".room-temperatures b")
    expect(values).to_have_text(["20°C", "19°C", "22°C"])
    expect(living.locator("details")).to_contain_text("预览")
    expect(living.locator(".room-reason")).not_to_contain_text("提前恢复")
    expect(plan).to_have_text("原始日程 19°C")

    # HA converts the temperature-class sensor state to the selected display unit.
    effective.update(state="70.7")
    effective["attributes"].update(source="manual", unit_of_measurement="°F")
    states["sensor.cp_living_room_setpoint_source"]["state"] = "manual"
    daytime.update(mode="auto", target=None, effective=21.5, reason="手动调温优先")
    render(page, data, report)
    expect(living.locator(".room-reason")).to_contain_text("手动")
    expect(values).to_have_text(["20°C", "21.5°C", "22°C"])
    summary.press("Enter")
    for unavailable in ("unknown", "unavailable"):
        effective["state"] = unavailable
        render(page, data, report)
        expect(values).to_have_text(["20°C", "—", "22°C"])
    render(page, fixture())


def check_expired_rooms(page: Page, directory: Path | None, name: str) -> None:
    data = fixture(
        [
            ("living_room", "客厅地暖", 22, 19, True, 45, 0),
            ("master_bedroom", "主卧地暖", 22, 19, True, 45, 0),
            ("bedroom", "次卧地暖", 22, 19, True, 45, 0),
        ]
    )
    data["config"] = {"time_zone": "Asia/Shanghai"}
    report = advisor_fixture(data)
    for room in report["rooms"].values():
        room.update(
            on=None,
            current=None,
            target=None,
            request=None,
            status="unknown",
            label="待确认",
            legacy_comfort=False,
            advice="温控器读数已过期。",
            last_reading={"reported_at": "2026-12-11T16:02:00Z", "target": 20, "current": 18.5},
        )
    report["rooms"]["bedroom"]["last_reading"]["target"] = None
    render(page, data, report)
    expect(page.locator(".badge")).to_have_text(["待确认"] * 3)
    cards = page.locator(".room")
    zones = page.locator(".zone")
    for index in range(3):
        card = cards.nth(index)
        expect(card.locator(".room-temperatures b")).to_have_text(
            ["18.5°C", "22°C", "20°C" if index < 2 else "—"]
        )
        expect(card.locator(".room-temperatures small").first).to_have_text("上次室温")
        expect(card.locator(".room-comfort")).to_have_text("待确认")
        expect(card.locator(".room-request")).to_have_text("请求待确认")
        for area in (zones.nth(index), card):
            expect(area).to_contain_text("2026/12/12 00:02")
            expect(area).to_contain_text("已过期")
    expect(cards.first.locator(".room-temperatures small").last).to_have_text("上次设定")
    expect(zones.first).to_contain_text("上次设定 20.0°C")
    check_layout(page)
    save_preview(page, directory, f"expired-{name}")
    cards.first.locator("summary").click()
    assert cards.first.inner_text().count("2026/12/12 00:02") == 1
    analysis = page.locator("details.card")
    analysis.locator("summary").first.click()
    for area in (cards.first.locator("details"), analysis):
        for text in ("上次设定 20.0°C", "上次室温 18.5°C", "请求待确认", "2026/12/12 00:02"):
            expect(area).to_contain_text(text)
    source = "sensor.living_temperature"
    data["states"][source] = state(18.5, device_class="temperature", unit_of_measurement="°C")
    living = report["rooms"]["living_room"]
    living.update(
        on=True,
        target=22,
        request=True,
        current_source=source,
        last_reading={"reported_at": "2026-12-11T16:02:00Z", "current": 18.5},
    )
    render(page, data, report)
    temperatures = cards.first.locator(".room-temperatures")
    expect(temperatures.locator("b")).to_have_text(["18.5°C", "22°C", "22°C"])
    expect(cards.first.locator(".room-comfort")).to_have_text("待确认")
    expect(cards.first.locator(".comfort-ok, .comfort-hot, .comfort-cold")).to_have_count(0)
    expect(temperatures.locator("button").first).to_have_attribute("data-entity", source)
    expect(cards.first.locator(".room-request")).to_have_text("请求供暖")
    expect(cards.first).to_contain_text("室温上报")
    expect(zones.first).to_contain_text("请求供暖")
    living.update(
        current=19.5,
        request=None,
        status="cold",
        label="暂时偏冷",
        last_reading=None,
        advice="请先检查请求信号。",
    )
    render(page, data, report)
    expect(temperatures.locator("b")).to_have_text(["19.5°C", "22°C", "22°C"])
    expect(cards.first.locator(".room-comfort")).to_have_text("暂时偏冷")
    expect(cards.first.locator(".room-request")).to_have_text("请求待确认")
    expect(zones.first).to_contain_text("请求待确认")
    expect(cards.first).not_to_contain_text("已过期")
    for key, status, label, current in (
        ("master_bedroom", "ok", "温度达标", 22),
        ("bedroom", "hot", "持续偏高", 25),
    ):
        report["rooms"][key].update(
            on=True, current=current, target=22, status=status, label=label, last_reading=None
        )
    for dark, colors in (
        (False, ["rgb(3, 109, 133)", "rgb(23, 120, 80)", "rgb(182, 53, 76)"]),
        (True, ["rgb(100, 227, 243)", "rgb(120, 220, 174)", "rgb(255, 145, 160)"]),
    ):
        render(page, {**data, "themes": {"darkMode": dark}}, report)
        for index, color in enumerate(colors):
            comfort = cards.nth(index).locator("summary .room-comfort")
            expect(comfort).to_have_css("color", color)
            expect(comfort.locator("svg")).to_have_css("color", color)
            expect(zones.nth(index).locator("small span")).to_have_css("color", color)
        water = page.locator(".probes .supply-temp,.probes .return-temp").evaluate_all(
            "els => els.map(el => getComputedStyle(el).color)"
        )
        assert len(water) == 2 and not set(colors).intersection(water)
        expect(cards.first.locator("details p .comfort-cold")).to_have_css("color", colors[0])
        expect(analysis.locator(".comfort-hot")).to_have_css("color", colors[2])
        expect(zones.first).to_contain_text("请求待确认")
    render(page, data)
    expect(page.locator("main:not(.settings)")).not_to_contain_text("上次室温")
    expect(temperatures.locator("b").first).to_have_text("19°C")
    cards.first.locator("summary").click()
    analysis.locator("summary").first.click()


def check_advisor(page: Page, directory: Path | None, name: str) -> None:
    data = fixture()
    data["config"] = {"time_zone": "Asia/Shanghai"}
    states = data["states"]
    states[HEATING]["attributes"]["advisor_revision"] = "a1"
    states["sensor.cp_gas_today"] = state(2)
    states["sensor.cp_cycling_quality"] = state(
        "poor", quality="valid", includes_dhw=False, average_heating_burn_seconds=90
    )
    states["binary_sensor.cp_short_cycle_alert"] = state("on")
    states["sensor.cp_living_room_comfort_verdict"]["attributes"]["reason_codes"] = [
        "below_target_without_demand"
    ]
    report = advisor_sample(data)
    render(page, data, report)
    expect(page.locator(".zone").first).to_contain_text("19.0°C")
    expect(page.locator(".badge").first).to_have_text("已达标")
    living = page.locator(".room").first
    expect(living.locator(".room-temperatures b")).to_have_text(["19°C", "22°C", "19°C"])
    expect(living.locator(".room-comfort")).to_have_text("已达标")
    expect(living.locator(".room-request")).to_have_text("暂无请求")
    expect(living).not_to_contain_text("达标率")
    living.locator("summary").press("Enter")
    expect(living).to_contain_text("原始日程")
    expect(living).to_contain_text("温控器设定 19.0°C")
    expect(living).to_contain_text("对照温控器设定")
    expect(page.locator(".advisor")).to_contain_text("先检查主卧温控器")
    analysis = page.locator("details.card")
    analysis.locator("summary").first.click()
    expect(analysis).to_contain_text("按控制计算目标")
    expect(analysis.locator(".room-stat").filter(has_text="客厅地暖")).to_contain_text("96.2%")
    analysis.get_by_text("为什么", exact=True).press("Enter")
    analysis.get_by_text("每日汇总", exact=True).click()
    analysis.get_by_text("近 24 小时请求组合", exact=True).click()
    expect(page.locator(".daily-row")).to_have_count(8)
    for fact in (
        "主卧暂无请求",
        "连续 60 分钟",
        "2026-12-05",
        "4/22",
        "2026-11-12",
        "10/20",
        "1/20",
        "门槛未标定",
        "缺少当日资料",
        "当天新发",
        "未达持续门槛",
        "未绑定",
        "00:02",
        "1 m³",
        "未知",
        "客厅地暖、主卧地暖",
        "请求覆盖不足",
        "未记录到明确请求",
        "旧口径",
        "回路未核实",
        "90 秒",
    ):
        expect(analysis).to_contain_text(fact)
    expect(analysis).not_to_contain_text("2 m³")
    check_layout(page)
    save_preview(page, directory, f"advisor-{name}")
    panel = page.locator("climatepilot-panel")
    panel.evaluate("p => p.scrollTop=300")
    report["days"][0].update(date="2026-12-13", gas=None, gas_reason="缺少日界读数")
    report["rooms"]["living_room"].update(target=None, status="pending", label="待确认")
    # The last sampled burn began four minutes ago and straddles this confirmation.
    report.update(heating_since=(NOW - timedelta(minutes=2)).isoformat())
    report["rooms"]["living_room"]["legacy_comfort"] = False
    report["combinations"] = None
    data["themes"] = {"darkMode": True}
    render(page, data, report)
    expect(page.locator(".daily-row").first).to_be_visible()
    expect(page.locator(".daily-row").first).to_contain_text("缺少日界读数")
    expect(page.locator(".badge").first).to_have_text("待确认")
    expect(living).not_to_contain_text("96.2%")
    expect(analysis.locator(".room-stat")).to_have_count(1)
    expect(analysis.locator(".room-stat")).to_contain_text("主卧地暖")
    expect(analysis).not_to_contain_text("96.2%")
    expect(analysis).not_to_contain_text("客厅地暖、主卧地暖")
    expect(analysis).to_contain_text("回路未核实")
    expect(page.locator(".chart rect")).to_have_count(0)
    expect(living.locator("details")).to_have_attribute("open", "")
    assert panel.evaluate("p => p.scrollTop") == 300
    check_layout(page)
    report.update(heating_since=None)
    render(page, data, report)
    expect(page.locator(".chart rect")).to_have_count(0)
    expect(page.locator(".chart")).not_to_contain_text("未记录到采暖燃烧")
    page.evaluate("window.historyError = true")
    panel.evaluate("p => p.refresh()")
    expect(page.locator(".chart")).to_contain_text("历史数据读取失败")
    expect(page.locator(".daily-row").first).to_be_visible()
    report.update(
        error="助手暂不可用",
        switch_revision="failed",
        switch_error="未确认开关状态 · 主卧地暖",
        items=[],
    )
    c = {
        "entry_id": "test-entry",
        "phase": "error",
        "revision": "failed",
        "message": "请重试",
        "total_count": 2,
        "restore_count": 2,
        "on": False,
        "retry_stop": True,
    }
    states[HEATING]["attributes"]["heating_controls"] = c
    render(page, data, report)
    expect(page.locator("#heating-note")).to_contain_text("未确认开关状态 · 主卧地暖")
    expect(page.locator(".advisor")).not_to_be_visible()
    render(page, {**data, "user": {"is_admin": False}}, {**report, "switch_error": None})
    expect(page.locator("#heating-note")).not_to_contain_text("主卧地暖")
    expect(page.locator(".advisor")).to_contain_text("操作未完成")
    c.update(revision="success", phase="idle", message="", retry_stop=False)
    render(page, data, report)
    expect(page.locator("#heating-note")).not_to_contain_text("主卧地暖")
    expect(page.locator(".advisor")).to_contain_text("助手暂不可用")
    expect(analysis).not_to_contain_text("检测到短循环")
    assert not page.evaluate("heatingRequests.length || settingsRequests.length")

    page.evaluate("window.loadError = true")
    page.locator("#settings").click()
    expect(page.locator(".settings .error")).to_contain_text("请稍后再试")
    page.locator("#cancel").click()
    page.evaluate("window.loadError = false; window.previousDhw = 'sensor.custom_status'")
    page.locator("#settings").click()
    previous = page.locator('[name="dhw_burner_state_entity"]')
    expect(previous).to_have_value("sensor.custom_status")
    expect(previous.locator("option:checked")).to_contain_text("请核对实体")
    expect(page.locator("#save")).to_be_disabled()
    page.locator("#cancel").click()
    page.evaluate("window.previousDhw = null")
    page.locator("#settings").click()
    confirm = page.locator('[name="burner_confirmed"]')
    expect(confirm).not_to_be_checked()
    burner = page.locator('[name="burner_state_entity"]')
    boiler = page.locator('[name="boiler_entity"]')
    dhw = page.locator('[name="dhw_burner_state_entity"]')

    def choices(field):
        return set(field.locator("option").evaluate_all("options => options.map(o => o.value)"))

    assert choices(burner) == {
        "",
        "sensor.burner",
        "sensor.rinnai_heating_burning_state",
        "sensor.spare_flame",
    }
    assert choices(dhw) == {
        "",
        "sensor.hotwater",
        "sensor.rinnai_hot_water_burning_state",
        "sensor.spare_flame",
    }
    expect(dhw).to_have_value("")
    burner.select_option("sensor.spare_flame")
    assert "sensor.spare_flame" not in choices(dhw)
    expect(confirm).to_be_checked()
    expect(confirm).to_be_disabled()
    burner.select_option("sensor.burner")
    expect(confirm).not_to_be_checked()
    dhw.select_option("sensor.spare_flame")
    assert "sensor.spare_flame" not in choices(burner)
    dhw.select_option("")
    assert "sensor.spare_flame" in choices(burner)
    expect(burner).to_have_value("sensor.burner")
    confirm.check()
    boiler.select_option("climate.living_room")
    expect(confirm).not_to_be_checked()
    expect(confirm).to_be_disabled()
    boiler.select_option("climate.boiler")
    expect(confirm).not_to_be_checked()
    confirm.check()
    expect(page.locator("#save")).to_be_enabled()
    # A stale editor can still submit a conflicting binding. Keep the save guard.
    dhw.evaluate("field => field.add(new Option('旧绑定', 'sensor.burner'))")
    dhw.select_option("sensor.burner")
    page.locator("#save").click()
    expect(page.locator(".settings .error")).to_contain_text("同一")
    dhw.select_option("sensor.hotwater")
    page.evaluate("window.busy=true")
    confirm_click(page, "#save", accept=True)
    expect(page.locator(".settings .error")).to_contain_text("未结束")
    expect(dhw).to_have_value("sensor.hotwater")
    page.evaluate("window.busy=false")
    confirm_click(page, "#save", accept=True)
    expect(page.locator(".settings")).to_be_hidden()
    req = page.evaluate("settingsRequests.at(-1)")
    assert req["revision"] == "after-switch"
    assert req["settings"]["burner_confirmed"] is True
    assert req["settings"]["dhw_burner_state_entity"] == "sensor.hotwater"
    assert req["settings"]["weather_feedback_max_trim"] == 2


def check_burn_history(page: Page) -> None:
    """A Recorder start row can be copied to 10:01 despite ignition at 09:58."""
    confirmed = (NOW - timedelta(days=1)).replace(hour=10, minute=0)
    page.clock.set_fixed_time(confirmed + timedelta(days=1, minutes=1))
    data = fixture()
    report = advisor_fixture(data)
    report["heating_since"] = confirmed.isoformat()
    panel = page.locator("climatepilot-panel")
    chart = page.locator(".chart")

    def at(minutes):
        return confirmed + timedelta(minutes=minutes)

    def row(minutes, **attrs):
        return {
            "lu": at(minutes).timestamp(),
            "s": "360",
            "a": {
                "burning": True,
                "kind": "heating",
                "quality": "valid",
                "current_duration": 0,
                **attrs,
            },
        }

    # Include the copied row, old rows without evidence and a stale observation.
    rows = [
        row(1, heating_started_at=at(-2).isoformat(), heating_valid_until=at(28).isoformat()),
        row(2, burning=False),
        row(3),
        row(4, heating_started_at=at(4).isoformat()),
        row(5, heating_started_at=at(4).isoformat(), heating_valid_until=at(5).isoformat()),
    ]
    page.evaluate(
        "([id, rows]) => { samples[id] = rows; window.historyError = false }", [BURN, rows]
    )
    render(page, data, report)
    panel.evaluate("p => p.refresh()")
    expect(chart.locator('path[fill="none"]')).to_have_count(2)
    expect(chart.locator("rect")).to_have_count(0)
    # A verified later ignition is visible only up to its explicit freshness deadline.
    valid = row(60, heating_started_at=at(60).isoformat(), heating_valid_until=at(90).isoformat())
    page.evaluate("([id, value]) => samples[id].push(value)", [BURN, valid])
    panel.evaluate("p => p.refresh()")
    band = chart.locator("rect")
    expect(band).to_have_count(1)
    for dark in (False, True):
        panel.evaluate("(p, dark) => p.hass = {...p.ha, themes: {darkMode:dark}}", dark)
        blue = "rgb(130, 197, 255)" if dark else "rgb(24, 100, 183)"
        orange = "rgb(246, 155, 82)" if dark else "rgb(217, 107, 22)"
        expect(page.locator(".probes .supply-temp")).to_have_css("color", orange)
        expect(chart.locator(".legend i").first).to_have_css("border-top-color", orange)
        expect(chart.locator('path[fill="none"]').first).to_have_css("stroke", orange)
        expect(page.locator(".probes .return-temp")).to_have_css("color", blue)
        expect(chart.locator(".legend .back")).to_have_css("border-top-color", blue)
        expect(chart.locator('path[fill="none"]').nth(1)).to_have_css("stroke", blue)
        expect(band).to_have_css("fill", "rgba(239, 68, 68, 0.18)")
        expect(chart.locator(".legend .burn")).to_have_css(
            "border-top-color", "rgba(239, 68, 68, 0.18)"
        )
    minutes = band.evaluate(
        "r => 1440 * r.width.baseVal.value / (r.ownerSVGElement.viewBox.baseVal.width - 70)"
    )
    assert abs(minutes - 30) < 0.01, minutes


def check_switch_access(page: Page) -> None:
    """A command response cannot reauthorize names after the next successful read."""
    data = fixture()
    controls = {
        "entry_id": "pilot",
        "phase": "idle",
        "revision": "on",
        "message": "",
        "total_count": 2,
        "restore_count": 2,
        "on": True,
    }
    data["states"][HEATING]["attributes"]["heating_controls"] = controls
    render(page, data)
    page.locator("#whole").click()
    controls.update(
        phase="error", revision="failed", message="开关下发失败 · 请重试", retry_stop=True
    )
    detail = "开关下发失败 · 主卧地暖"
    report = advisor_fixture(data)
    report["switch_error"] = detail
    render(page, data, report)
    page.evaluate("result => finishHeating(result)", {**controls, "message": detail})
    note = page.locator("#heating-note")
    expect(note).to_contain_text(detail)
    report["switch_error"] = None
    del report["rooms"]["master_bedroom"]
    page.evaluate("value => window.advisor = value", report)
    page.clock.fast_forward(21000)
    expect(page.locator(".room")).to_have_count(1)
    expect(note).not_to_contain_text("主卧")
    expect(note).to_contain_text("请重试")
    page.locator("#retry-stop").click()
    page.evaluate("result => finishHeating(result)", {**controls, "message": detail})
    expect(note).not_to_contain_text("主卧")
    render(page, data, {**report, "switch_error": detail, "switch_revision": "earlier"})
    expect(note).not_to_contain_text("主卧")
    page.locator("#retry-stop").click()
    page.evaluate("message => failHeating({code:'heating_failed', message})", detail)
    expect(note).not_to_contain_text("主卧")


def check_advisor_access(page: Page) -> None:
    data = fixture()
    data["user"] = {"id": "partial", "is_admin": False}
    report = advisor_sample(data)
    report["rooms"]["master_bedroom"].update(
        on=None,
        current=None,
        target=None,
        request=None,
        status="unknown",
        last_reading={"reported_at": "2026-12-11T16:02:00Z", "target": 23.5, "current": 17.5},
    )
    render(page, data, report)
    expect(page.locator("main:not(.settings)")).to_contain_text("上次室温 17.5°C")
    page.locator("details.card summary").first.click()
    page.get_by_text("每日汇总", exact=True).click()
    expect(page.locator(".daily-row").first).to_contain_text("主卧")
    # Without another HA state update, the new response removes every restricted item.
    del report["rooms"]["master_bedroom"]
    report.update(items=[], timeline=[], combinations=None)
    for day in report["days"]:
        del day["rooms"]["master_bedroom"]
    page.evaluate("value => window.advisor = value", report)
    page.clock.fast_forward(25000)
    main = page.locator("main:not(.settings)")
    expect(main).not_to_contain_text("主卧")
    expect(main).not_to_contain_text("上次室温")
    expect(main).to_contain_text("客厅")
    expect(page.locator(".daily-row").first).to_be_visible()
    page.evaluate("""() => {
        Object.defineProperty(document, "hidden", {value: true, configurable: true});
        document.dispatchEvent(new Event("visibilitychange"));
    }""")
    expect(main).not_to_contain_text("客厅")
    page.evaluate("""() => {
        window.holdRead = true;
        delete document.hidden;
        document.dispatchEvent(new Event("visibilitychange"));
    }""")
    expect(main).not_to_contain_text("客厅")
    page.evaluate("window.holdRead = false; releaseRead()")
    expect(main).to_contain_text("客厅")
    page.evaluate("window.holdRead = true")
    render(page, data, advisor_sample(data))
    data["states"][HEATING]["attributes"]["advisor_revision"] = "new"
    report["advisor_revision"] = "new"
    page.evaluate("window.holdRead = false")
    render(page, data, report)
    page.evaluate("releaseRead()")
    expect(main).not_to_contain_text("主卧")
    expect(main).to_contain_text("客厅")
    # A pending refresh cannot extend permissions past 30s from its predecessor's start.
    page.evaluate("window.holdRead = true")
    page.clock.fast_forward(21000)
    page.clock.fast_forward(9000)
    expect(main).not_to_contain_text("客厅")
    render(page, {**data, "connected": False}, report)
    page.evaluate("releaseRead()")
    expect(main).not_to_contain_text("客厅")
    page.evaluate("window.holdRead = false")
    render(page, data, report)
    expect(main).to_contain_text("客厅")
    page.evaluate("window.holdRead = true")
    render(page, data, advisor_sample(data))
    data["user"]["id"] = "other"
    page.evaluate("window.holdRead = false")
    render(page, data, report)
    page.evaluate("releaseRead()")
    expect(main).not_to_contain_text("主卧")
    expect(main).to_contain_text("客厅")
    page.evaluate("window.readError = true")
    render(page, data, report)
    expect(main).not_to_contain_text("客厅")


def check_layout(page: Page) -> None:
    overflow = page.locator("climatepilot-panel").evaluate("""panel => {
        const root = panel.shadowRoot;
        return [document.documentElement, panel,
                ...root.querySelectorAll('header,.bar,.room,.overview,.timeline,.chart,.probes,.settings,.heating-reminder,button')]
            .filter(el => el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.className || el.tagName, el.scrollWidth, el.clientWidth]);
    }""")
    assert not overflow, overflow


def check_heating_reminder(page: Page) -> None:
    """The card uses the HA calendar and never reveals hidden room data or sends commands."""
    data = fixture()
    data["config"] = {"time_zone": "Asia/Shanghai"}
    states = data["states"]
    system = "climate.cp_system_thermostat"
    states[system] = state("off", current_temperature=16.7)
    controls = {
        "phase": "idle",
        "on": False,
        "entry_id": "pilot",
        "revision": "1",
        "message": "",
        "total_count": 2,
        "restore_count": 2,
    }
    reminder = {
        "status": "suggest",
        "tomorrow": "2026-12-13",
        "day_after": "2026-12-14",
        "tomorrow_high": 10,
        "day_after_high": 12,
    }
    states[HEATING] = state("paused", heating_controls=controls, heating_reminder=reminder)
    for key in ("living_room", "master_bedroom"):
        states[f"sensor.cp_{key}_effective_setpoint"]["attributes"]["hvac_mode"] = "off"
    card = page.locator(".top .card").first.locator(".heating-reminder")
    expect(card).to_have_count(0)
    paused = advisor_fixture(data)
    paused["items"] = [{"category": "paused", "summary": "房间已关闭，暂停评估"}]  # noqa: RUF001
    render(page, data, paused)
    expect(page.locator(".advisor")).not_to_be_visible()
    expect(page.locator("details.card")).to_contain_text("暂停评估")
    expect(card).to_be_visible()
    expect(card).to_contain_text("建议今天开地暖")
    expect(card).to_contain_text("全屋平均 16.7°C")
    expect(card).to_contain_text("明天最高 10°C")
    expect(card).to_contain_text("后天最高 12°C")
    expect(card.locator("button")).to_have_count(0)
    expect(page.locator("header h1")).to_have_count(1)
    expect(page.locator(".top .card")).to_have_count(2)
    check_layout(page)
    data["config"]["unit_system"] = {"temperature": "°F"}
    states[system] = state("off", current_temperature=62.6)
    render(page, data)
    expect(card).to_contain_text("全屋平均 17.0°C")
    states[system] = state("off", current_temperature=16.7, temperature_unit="°C")
    render(page, data)
    expect(card).to_contain_text("全屋平均 16.7°C")
    # At the same instant, HA in New York is still on the previous day.
    data["config"]["time_zone"] = "America/New_York"
    render(page, data, paused)
    expect(card).to_have_count(0)
    expect(page.locator(".advisor")).to_contain_text("暂停评估")
    reminder.update(tomorrow="2026-12-12", day_after="2026-12-13", notification_error=True)
    data["themes"] = {"darkMode": True}
    render(page, data)
    expect(card).to_contain_text("建议今晚开地暖")
    expect(card).to_contain_text("通知异常")
    check_layout(page)
    data["user"]["is_admin"] = False
    del states[system]
    render(page, data)
    expect(card).not_to_contain_text("全屋平均")
    expect(card).to_contain_text("建议今晚开地暖")
    expect(page.locator("#settings")).to_be_hidden()
    for phase in ("starting", "overrun", "error"):
        controls["phase"] = phase
        render(page, data)
        expect(card).to_have_count(0)
    controls.update(phase="idle", on=True)
    render(page, data)
    expect(card).to_have_count(0)
    attr = states[HEATING]["attributes"]
    attr["heating_reminder"] = {"status": "dismiss_failed", "notification_error": True}
    render(page, data)
    expect(card).to_have_text("旧的开暖通知未能撤下，请忽略")  # noqa: RUF001
    for phase in ("starting", "error"):
        controls["phase"] = phase
        render(page, data)
        expect(card).to_have_count(0)
    controls.update(phase="idle", on=False)
    attr["heating_reminder"] = {"status": "insufficient", "reason": "forecast_incomplete"}
    render(page, data)
    expect(card).to_contain_text("预报不完整")
    expect(card).not_to_contain_text("建议")
    attr["heating_reminder"] = {"status": "insufficient", "reason": "reminder_unavailable"}
    render(page, data)
    expect(card).to_contain_text("暂时无法判断是否需要开暖")
    states[HEATING]["state"] = "unavailable"
    render(page, data)
    expect(card).to_have_count(0)
    render(page, fixture())
    expect(card).to_have_count(0)
    assert not page.evaluate("heatingRequests.length || settingsRequests.length")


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
        executable_suggested=40.5,
        supply_readback_mismatch=True,
        feedback_blocked_reason="等待采暖燃烧确认",
    )
    render(page, data)
    expect(page.locator(".badge")).to_have_text(["已关闭", "暂无请求"])
    expect(page.locator(".room").first).to_contain_text("已关闭")
    expect(page.locator(".room").first.locator(".room-temperatures b").nth(1)).to_have_text("—")
    expect(page.locator(".room-request")).to_have_text(["已关闭", "暂无请求"])
    expect(page.locator(".room").last).to_contain_text("低于目标·暂无请求")
    expect(page.locator(".room .good")).to_have_count(0)
    expect(page.locator(".supply b")).to_have_text("40.5°C")
    expect(page.locator(".supply")).to_contain_text("回读未确认")
    analysis = page.locator("details.card")
    analysis.locator(":scope > summary").click()
    for value in (
        "25.0% · 360 分钟",
        "暂无样本",
        "旧口径",
        "78.0%",
        "本月表计重置",
        "等待采暖燃烧确认",
    ):
        expect(analysis).to_contain_text(value)
    expect(analysis).not_to_contain_text("检测到短循环")
    check_layout(page)

    cycling["attributes"]["includes_dhw"] = True
    render(page, data)
    expect(analysis).to_contain_text("可能包含生活热水")
    expect(analysis).not_to_contain_text("检测到短循环")
    supply.update(
        executable_suggested=None, supply_readback_mismatch=False, supply_readback_pending=True
    )
    month["attributes"]["month_reset"] = False
    bedroom.update(state("underheating", reason_codes=[]))
    cycling["attributes"].update(quality="unknown", includes_dhw=False)
    render(page, data)
    expect(page.locator(".supply b")).to_have_text("—")
    expect(page.locator(".supply")).to_contain_text("等待锅炉回读")
    expect(analysis).to_contain_text("低于目标·暂无请求")
    expect(analysis).not_to_contain_text("检查冷天曲线")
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
    analysis.locator(":scope > summary").click()
    render(page, fixture())


def check_panel(page: Page, directory: Path | None, name: str) -> None:
    rooms = page.locator(".room")
    expect(rooms).to_have_count(2)
    living = rooms.filter(has_text="客厅地暖")
    bedroom = rooms.filter(has_text="主卧地暖")
    expect(rooms.filter(has_text="达标率")).to_have_count(0)
    expect(rooms.locator(".minutes")).to_have_count(0)
    analysis = page.locator("details.card")
    analysis.locator(":scope > summary").click()
    stats = analysis.locator("button.room-stat")
    expect(stats).to_have_count(2)
    living_stats = stats.filter(has_text="客厅地暖")
    bedroom_stats = stats.filter(has_text="主卧地暖")
    expect(living_stats).to_contain_text("96.2%")
    expect(bedroom_stats).to_contain_text("98.1%")
    expect(living_stats.locator(".minutes.hot")).to_contain_text("8")
    expect(bedroom_stats.locator(".minutes:not(.hot)")).to_contain_text("0")
    expect(living_stats).to_have_attribute("data-entity", "sensor.cp_living_room_comfort_verdict")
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
    expect(living_stats.locator(".minutes.hot")).to_have_css("color", "rgb(194, 89, 14)")
    expect(bedroom_stats.locator(".minutes")).to_have_css("color", "rgb(93, 105, 120)")
    check_layout(page)
    analysis.locator(":scope > summary").click()
    expect(page.locator(".overview .tile.active b")).to_have_css("color", "rgb(194, 89, 14)")
    expect(page.locator(".overview .icon.good")).to_have_css("color", "rgb(29, 143, 96)")
    for card in (living, bedroom):
        expect(card.locator(".room-comfort svg")).to_be_visible()
        expect(card.locator(".room-comfort")).to_have_css("color", "rgb(23, 120, 80)")
    for value in ("39.2", "33.1", "6.1"):
        expect(page.locator(".probes")).to_contain_text(value)
    check_layout(page)

    chart = page.locator(".chart")
    expect(chart.locator("svg")).to_be_visible()
    paths = chart.locator('path[fill="none"]')
    expect(paths).to_have_count(2)
    for line, color in zip(paths.all(), ("rgb(217, 107, 22)", "rgb(24, 100, 183)"), strict=True):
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
    assert page.evaluate("historyRequests.length") == len(requests)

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
    expect(living_stats.locator(".minutes.hot")).to_have_count(0)
    expect(living_stats.locator(".minutes")).to_contain_text("0")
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
    expect(stats).to_have_count(0)
    expect(page.locator(".probes").filter(has_text="39.2")).to_have_count(0)
    check_layout(page)

    empty = {"states": {}, "entities": {}, "devices": {}}
    render(page, empty)
    expect(rooms).to_have_count(0)
    expect(page.locator(".probes")).to_have_count(0)
    expect(chart).to_contain_text("暂无可读取")
    expect(chart.locator("svg")).to_have_count(0)
    assert page.evaluate("historyRequests.length") == len(requests)

    page.evaluate("() => { window.historyError = true }")
    render(page, fixture())
    expect(chart).to_contain_text("历史数据读取失败")
    expect(chart.locator("svg")).to_have_count(0)
    page.locator("#weather").click()
    expect(chart.locator("circle")).to_be_visible()
    check_layout(page)


def confirm_click(page: Page, selector: str, *, accept: bool) -> str:
    """Exercise the browser confirmation, including the path that keeps edits."""
    seen = []

    def respond(dialog):
        seen.append((dialog.type, dialog.message))
        if accept:
            dialog.accept()
        else:
            dialog.dismiss()

    page.once("dialog", respond)
    page.locator(selector).click()
    assert [kind for kind, _ in seen] == ["confirm"], (selector, seen)
    return seen[0][1]


def check_heating_switches(page: Page, directory: Path | None, name: str) -> None:
    """Switches follow HA readback, even when the command returns first."""
    panel = page.locator("climatepilot-panel")
    master = page.get_by_role("switch", name="全屋采暖")
    living = page.get_by_role("switch", name="客厅地暖")
    bedroom = page.get_by_role("switch", name="主卧地暖")
    status = page.locator("header [role=status]")
    data = fixture()
    states = data["states"]
    render(page, data)
    expect(master).to_have_count(0)
    controls = {
        "entry_id": "pilot",
        "revision": "off-1",
        "phase": "idle",
        "message": "",
        "on": False,
        "restore_count": 1,
        "total_count": 2,
    }
    states[HEATING]["attributes"]["heating_controls"] = controls
    lounge = states["sensor.cp_living_room_effective_setpoint"]["attributes"]
    lounge.update(zone_id="living", hvac_mode="off")
    bed = states["sensor.cp_master_bedroom_effective_setpoint"]["attributes"]
    bed.update(zone_id="master")
    render(page, {**data, "user": {"is_admin": False}})
    expect(page.get_by_role("switch")).to_have_count(0)
    controls.update(revision="")
    render(page, data)
    expect(page.get_by_role("switch")).to_have_count(0)
    controls.update(revision="off-1", restore_count=0, message="上次参与的房间已失效")
    render(page, data)
    expect(master).to_be_disabled()
    expect(living).to_be_enabled()
    expect(status).to_contain_text("已失效")
    controls.update(restore_count=2, message="房间已开 · 尚未接管")
    render(page, data)
    assert "全部 2 间房" in confirm_click(page, "header [role=switch]", accept=False)
    controls.update(restore_count=1)
    render(page, data)
    expect(master).to_have_attribute("aria-checked", "false")
    expect(living).to_have_attribute("aria-checked", "false")
    expect(bedroom).to_have_attribute("aria-checked", "true")  # idle still participates
    expect(status).to_contain_text("未接管")
    check_layout(page)
    scope = confirm_click(page, "header [role=switch]", accept=False)
    assert all(text in scope for text in ("1 间", "总地暖允许", "主控", "已开启"))
    assert not page.evaluate("heatingRequests")
    before = page.evaluate("panelEvents.length")
    scope = confirm_click(page, ".room:first-child [role=switch]", accept=True)
    assert "客厅地暖" in scope and "已开启" in scope and "协调" in scope
    assert page.evaluate("panelEvents.length") == before
    payload = {"type": "climatepilot/heating/set", "entry_id": "pilot"}
    expect(master).to_be_disabled()
    living.press("Space")
    assert page.evaluate("heatingRequests") == [
        {**payload, "revision": "off-1", "zone_id": "living", "on": True}
    ]
    page.evaluate("result => finishHeating(result)", {**controls, "on": True})
    expect(master).to_have_attribute("aria-checked", "false")
    expect(living).to_be_disabled()
    controls.update(phase="starting", revision="start", message="等待温控器回读")
    render(page, data)
    expect(status).to_contain_text("等待温控器回读")
    expect(living).to_be_disabled()
    # A sticky status row disappears on acknowledgement. With scroll anchoring
    # the card should stay in place even though the header gets shorter.
    if name == "mobile":
        panel.evaluate("el => el.scrollTop = 320")
    position = living.evaluate("el => el.getBoundingClientRect().top")
    controls.update(phase="idle", revision="on-2", message="", on=True)
    lounge.update(hvac_mode="heat")
    data["themes"] = {"darkMode": True}
    render(page, data)
    expect(master).to_have_attribute("aria-checked", "true")
    expect(living).to_have_attribute("aria-checked", "true")
    expect(living).to_be_focused()
    if name == "mobile":
        assert abs(living.evaluate("el => el.getBoundingClientRect().top") - position) < 1
    else:
        assert panel.evaluate("el => el.scrollTop") == 0
    check_layout(page)
    save_preview(page, directory, f"switches-{name}")
    living.press("Enter")
    assert page.evaluate("heatingRequests.at(-1)") == {
        **payload,
        "revision": "on-2",
        "zone_id": "living",
        "on": False,
    }
    page.evaluate("failHeating({message:'配置已变更'})")
    expect(status).to_contain_text("配置已变更")
    expect(master).to_be_enabled()
    living.press("Enter")
    page.evaluate(
        "failHeating({code:'heating_failed',message:'climate.master 不可用或不支持采暖开关'})"
    )
    expect(status).to_contain_text("设备不可用或不支持采暖开关")
    expect(status).not_to_contain_text("climate.master")
    living.press("Enter")
    page.evaluate("failHeating({code:'busy',message:'正在处理主卧地暖'})")
    expect(status).to_contain_text("请稍后重试")
    expect(status).not_to_contain_text("主卧")
    living.press("Enter")
    page.evaluate("failHeating({code:'heating_failed',message:'启动保护中 · 请稍后重试'})")
    expect(status).to_contain_text("启动保护中")
    master.press("Space")
    assert page.evaluate("heatingRequests.at(-1)") == {**payload, "revision": "on-2", "on": False}
    controls.update(phase="overrun", revision="stop", message="等待水泵余转")
    render(page, data)
    page.evaluate("result => finishHeating(result)", controls)
    expect(master).to_be_disabled()
    expect(status).to_contain_text("等待水泵余转")
    controls.update(phase="error", revision="failure", message="开关下发失败 · 请重试")
    render(page, data, {**advisor_fixture(data), "switch_error": "客厅地暖关闭失败"})
    expect(status).to_contain_text("客厅地暖关闭失败")
    expect(master).to_be_enabled()
    controls.update(retry_stop=True, on=False)
    render(page, data)
    page.get_by_role("button", name="重试关闭全屋").click()
    assert page.evaluate("heatingRequests.at(-1)") == {
        **payload,
        "revision": "failure",
        "on": False,
    }
    page.evaluate("result => finishHeating(result)", controls)
    controls.update(retry_stop=False)
    render(page, {**data, "connected": False})
    # Offline controls cannot rehydrate a restricted room name from cached HA states.
    expect(living).to_have_count(0)
    expect(master).to_be_disabled()
    expect(status).to_contain_text("连接")
    bed.update(hvac_mode=None)
    render(page, data)
    expect(bedroom).to_have_count(0)
    expect(page.locator(".room").last).to_contain_text("待确认")
    page.locator("#settings").click()
    expect(master).to_be_hidden()
    field = page.locator('input[name="outdoor_stale_minutes"]')
    field.fill("76")
    controls.update(phase="idle", revision="off-3", message="", on=False)
    render(page, data)
    expect(field).to_have_value("76")
    confirm_click(page, "#back", accept=True)
    confirm_click(page, "header [role=switch]", accept=True)
    assert page.evaluate("heatingRequests.at(-1)") == {**payload, "revision": "off-3", "on": True}
    render(page, {**data, "user": {"is_admin": False}})
    page.evaluate("failHeating({message:'拒绝操作'})")
    expect(status).to_be_hidden()
    empty = fixture([])
    controls.update(total_count=0, restore_count=0)
    empty["states"][HEATING]["attributes"]["heating_controls"] = controls
    render(page, empty)
    expect(master).to_be_disabled()
    expect(status).to_contain_text("配置房间")
    if name == "mobile":
        page.set_viewport_size({"width": 320, "height": 640})
        panel.evaluate("el => el.style.scrollbarGutter = 'stable'")
        check_layout(page)
        assert page.locator(".bar h1").evaluate(
            "el => el.offsetHeight <= el.parentElement.clientHeight"
        )


def check_scroll_refresh(page: Page) -> None:
    """A state update must not clamp the panel to the temporarily empty chart."""
    panel = page.locator("climatepilot-panel")
    page.set_viewport_size({"width": 1080, "height": 650})
    expect(page.locator(".chart svg")).to_be_visible()
    panel.evaluate("el => el.scrollTop = el.scrollHeight")
    bottom = panel.evaluate("el => el.scrollTop")
    assert bottom > 1
    assert page.locator("header").bounding_box()["y"] == panel.bounding_box()["y"]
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


def check_reminder_clock(page: Page) -> None:
    """An open panel should retire yesterday's forecast even without a state event."""
    data = fixture()
    data["config"] = {"time_zone": "Asia/Shanghai"}
    data["states"][HEATING] = state(
        "paused",
        heating_reminder={
            "status": "suggest",
            "tomorrow": "2026-12-13",
            "day_after": "2026-12-14",
            "tomorrow_high": 10,
            "day_after_high": 12,
        },
    )
    render(page, data)
    card = page.locator(".heating-reminder")
    expect(card).to_contain_text("建议今天开地暖")
    page.clock.set_fixed_time(NOW.replace(hour=18, minute=0))
    page.clock.fast_forward(60000)
    expect(card).to_contain_text("建议今晚开地暖")
    page.clock.set_fixed_time(NOW.replace(day=13, hour=0, minute=0))
    page.clock.fast_forward(60000)
    expect(card).to_have_count(0)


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
        panel.evaluate(
            """(el, dark) => {
            document.documentElement.style.cssText = dark ? `
                --primary-background-color: #222730;
                --card-background-color: #2c323c;
                --primary-text-color: #f0f3f7;
                --secondary-text-color: #bac3ce;
                --divider-color: #424b59;` : "";
            el.hass = {...el.ha, themes: {darkMode: dark}};
        }""",
            enabled,
        )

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
    open_group(page, "zones")
    save_preview(page, directory, "rooms-dark")
    page.locator("[data-format]").first.click()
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
        header = page.locator("header").bounding_box()
        curve = page.locator(".curves").bounding_box()
        assert (header["x"], header["width"]) == (curve["x"], curve["width"]), width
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
        open_group(page, group)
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


def open_group(page: Page, key: str) -> None:
    if (
        key in ("zones", "daytime", "companion", "weather")
        and not page.locator(".strategy-tabs").count()
    ):
        page.locator("nav [data-strategy]").click()
    page.locator(f'[data-section="{key}"]').click()


def check_guidance(page: Page, directory: Path | None, name: str) -> None:
    """Exercise draft-only changes, including resets with unrelated edits."""

    def field(key):
        return page.locator(f'.settings [name="{key}"]').first

    def section(key):
        open_group(page, key)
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
    for key, value in (
        ("probe_stale_seconds", "15"),
        ("probe_frozen_seconds", "60"),
        ("delta_t_window_seconds", "60"),
    ):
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
    for key, value in (
        ("supply_design", "40.5"),
        ("supply_eco", "40.5"),
        ("supply_min", "40.2"),
        ("supply_max", "40.8"),
    ):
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
    assert set(field("gas_meter_entity").evaluate("s => [...s.options].map(o => o.value)")) == {
        "",
        "sensor.gas_meter",
        "sensor.other_gas_meter",
        "sensor.daily_gas_consumption",
        "sensor.compteur_b",
    }
    meter = field("gas_meter_entity")
    expect(meter.locator('option[value="sensor.gas_meter"]')).to_contain_text("累计表底")
    expect(meter.locator('option[value="sensor.compteur_b"]')).to_contain_text("每日用量")
    meter.select_option("sensor.compteur_b")
    section("zones")
    section("energy")
    expect(meter).to_have_value("sensor.compteur_b")
    meter.select_option("sensor.gas_meter")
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
    first.locator("[data-format]").click()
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
        open_group(page, key)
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
    weather = page.locator('select[name="heating_reminder_weather_entity"]')
    expect(weather).to_have_value("")
    expect(weather.locator("option")).to_have_count(2)
    expect(settings.get_by_text("能查看采暖状态的账号也能看到明后天最高温")).to_be_visible()
    weather.select_option("weather.daily")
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
    expect(weather).to_have_value("weather.daily")
    section("weather")
    page.locator("[data-preset]").first.click()
    confirm_click(page, "#cancel", accept=True)
    expect(settings).to_be_hidden()
    assert page.evaluate("settingsRequests.length") == 1

    page.locator("#settings").click()
    expect(probe).to_have_value("sensor.pipe_s")
    expect(weather).to_have_value("")
    weather.select_option("weather.daily")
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
    page.locator("[data-format]").first.click()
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
        heating_reminder_weather_entity="weather.daily",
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
    expect(weather).to_have_value("weather.daily")
    weather.select_option("")
    confirm_click(page, "#save", accept=True)
    assert page.evaluate("settingsRequests.at(-1).settings.heating_reminder_weather_entity") is None
    page.evaluate("window.legacySettings = true")
    page.locator("#settings").click()
    expect(weather).to_have_count(0)
    boiler.select_option("climate.living_room")
    page.locator('input[name="verify_min_flow_hydraulics"]').check()
    page.evaluate("() => { window.saveError = true }")
    confirm_click(page, "#save", accept=True)
    assert page.evaluate("settingsRequests.at(-1).settings.verified_boiler_entity") == (
        "climate.living_room"
    )
    assert "heating_reminder_weather_entity" not in page.evaluate(
        "settingsRequests.at(-1).settings"
    )
    confirm_click(page, "#back", accept=True)
    expect(settings).to_be_hidden()
    page.locator("#settings").click()
    expect(probe).to_have_value("sensor.pipe_alt")
    render(page, guest)
    expect(settings).to_be_hidden()
    expect(page.locator("#settings")).to_be_hidden()
    page.evaluate("window.saveError = window.legacySettings = false")


def strategy_fixture():
    data = fixture()
    states = data["states"]
    states["sensor.light"] = state(9100, unit_of_measurement="lx", friendly_name="客厅阳台照度")
    states["weather.hourly"]["attributes"]["friendly_name"] = "和风天气"
    for key, target in (("living_room", 20.5), ("master_bedroom", 21)):
        states[f"sensor.cp_{key}_zone_temperature"]["state"] = "20.6" if target < 21 else "20.2"
        states[f"sensor.cp_{key}_effective_setpoint"]["state"] = "19"
        states[f"sensor.cp_{key}_effective_setpoint"]["attributes"]["daytime"] = {
            "mode": "preview",
            "target": target,
            "slot": "09:00",
            "end": "17:00",
            "backup": False,
            "mean": 6,
            "condition": "晴天",
            "base": 21,
            "schedule": 19,
            "effective": 19,
            "reason": "持续强光，室温正在上升" if target < 21 else "按预报调温",  # noqa: RUF001
            "tomorrow": {
                "slot": "09:00",
                "end": "17:00",
                "backup": True,
                "mean": 10,
                "condition": "阴雨",
                "base": 21.5,
            },
        }
    settings = settings_fixture()["settings"]
    settings["daytime"] = {
        "mode": "preview",
        "preset": "balanced",
        "matrix": None,
        "weather_entity": "weather.hourly",
        "backup_entity": "weather.daily",
        "lux_entity": "sensor.light",
        "protection": 20,
        "weak_lux": 1500,
        "strong_lux": 8000,
        "weak_minutes": 45,
        "strong_minutes": 30,
        "early_restore": True,
        "restore_time": "15:00",
    }
    for i, zone in enumerate(settings["zones"]):
        zone["slots"] = zone["slots"].replace("09:00=19", "09:00=19@weather")
        zone["sun_exposed"] = not i
    return data, settings


def check_strategy(page: Page, directory: Path | None, name: str) -> None:
    """Exercise a previous backend that supports weather but not companion heating."""
    data, settings = strategy_fixture()
    page.evaluate("settings => { window.strategyFixture = settings }", settings)
    render(page, data)
    page.locator("#settings").click()
    open_group(page, "zones")
    expect(page.locator("[data-section=companion]")).to_have_count(0)
    nav = page.locator(".settings nav")
    expect(nav.locator("button")).to_have_count(5)
    assert nav.bounding_box()["y"] < page.locator(".strategy-tabs").bounding_box()["y"]
    expect(page.locator("[data-slot-kind]").nth(1)).to_have_value("weather")
    expect(page.locator("[name=sun_exposed]").first).to_be_checked()
    expect(page.locator("[data-slot-kind]")).to_have_count(8)
    page.locator("[data-add-slot]").first.click()
    expect(page.locator("[data-slot-time]").nth(2)).to_have_value("12:00")
    page.locator("[data-slot-time]").nth(2).fill("09:00")
    expect(page.locator("[data-slot-time]").nth(2)).to_have_js_property(
        "validationMessage", "开始时间不能重复"
    )
    page.locator("[data-del-slot]").nth(2).click()
    expect(page.locator("#save")).to_be_disabled()
    save_preview(page, directory, f"schedule-{name}")
    open_group(page, "daytime")
    expect(page.locator(".day-banner")).to_contain_text("6°C")
    expect(page.locator(".day-rooms")).to_contain_text("20.5°C")
    expect(page.locator(".day-rooms")).to_contain_text("21.5°C")
    expect(page.locator(".day-rooms")).to_contain_text("室温 20.6°C")
    expect(page.locator(".day-readings")).to_contain_text("9100 lx")
    expect(page.locator(".day-readings")).to_contain_text("备用预报 · 阴雨 · 均温 10°C")
    expect(page.locator(".day-banner")).to_contain_text("主预报 · 晴天 · 均温 6°C")
    expect(page.locator("[name=lux_entity] option")).to_have_count(2)
    expect(page.locator("[name=weather_entity] option")).to_have_count(3)
    expect(page.locator("[data-cell]")).to_have_count(0)
    check_layout(page)
    save_preview(page, directory, f"daytime-{name}")
    data["themes"] = {"darkMode": True}
    render(page, data)
    page.locator(".day-grid summary").click()
    page.locator("[name=early_restore]").uncheck()
    expect(page.locator("[name=restore_time]")).to_be_disabled()
    page.locator("[name=early_restore]").check()
    expect(page.locator("[name=restore_time]")).to_be_enabled()
    check_layout(page)
    save_preview(page, directory, f"daytime-dark-{name}")
    data["themes"] = {"darkMode": False}
    render(page, data)
    # Compare all first-use custom drafts with the standalone controller tables.
    matrix_for = runpy.run_path(str(PANEL.parents[1] / "daytime_settings.py"))["matrix_for"]
    for pref in ("eco", "balanced", "comfort"):
        page.locator(f'[data-pref="{pref}"]').click()
        expected = matrix_for({"preset": pref})
        expect(page.locator("[data-cell]")).to_have_count(0)
        example = page.locator(".day-grid .day-help").last
        expect(example).to_contain_text(f"基础目标为 {expected[3][0]}°C")
        expect(example).to_contain_text(f"阴雨时为 {expected[2][2]}°C")
        page.locator('[data-pref="custom"]').click()
        cells = page.locator("[data-cell]")
        expect(cells).to_have_count(15)
        assert cells.evaluate_all("els => els.map(el => el.valueAsNumber)") == [
            value for row in expected for value in row
        ]
        if pref != "comfort":
            confirm_click(page, "#reset-defaults", accept=True)
    cell = page.locator('[data-cell="3,0"]')
    expect(cell).to_have_value("21.5")
    cell.fill("21")
    page.locator('[data-pref="eco"]').click()
    page.locator('[data-pref="custom"]').click()
    expect(cell).to_have_value("21")
    check_layout(page)
    save_preview(page, directory, f"matrix-{name}")
    confirm_click(page, "#reset-defaults", accept=True)
    expect(page.locator('[data-pref="balanced"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator("[name=weather_entity]")).to_have_value("weather.hourly")
    for supply_mode in ("suggest", "apply"):
        open_group(page, "weather")
        page.locator("[name=weather_mode]").select_option(supply_mode)
        for mode in ("off", "preview", "auto"):
            open_group(page, "daytime")
            selected = page.locator(f'[data-day-mode="{mode}"]')
            selected.click()
            open_group(page, "weather")
            expect(page.locator("[name=weather_mode]")).to_have_value(supply_mode)
            open_group(page, "daytime")
            expect(selected).to_have_attribute("aria-pressed", "true")
    open_group(page, "weather")
    expect(page.locator("[name=weather_mode]")).to_have_value("apply")
    expect(page.locator("[name=outdoor_stop]")).to_have_value("10")
    open_group(page, "zones")
    page.locator("[data-slot-kind]").nth(1).select_option("fixed")
    page.locator("[data-slot-kind]").nth(2).select_option("weather")
    page.locator("[data-slot-temp]").nth(2).fill("20")
    confirm_click(page, "#save", accept=True)
    expect(page.locator(".settings")).to_be_hidden()
    saved = page.evaluate("settingsRequests.at(-1).settings")
    assert saved["daytime"]["mode"] == "auto"
    assert saved["zones"][0]["slots"] == "06:00=22 / 09:00=19 / 17:00=20@weather / 23:00=20"
    assert saved["zones"][1] == settings["zones"][1]
    for key, value in settings.items():
        if key not in ("zones", "daytime"):
            assert saved[key] == value


def check_daytime_retry(page: Page) -> None:
    """Retry independent edits, never activate a different room or slot without review."""
    for change in ("rebind", "slots", "activation", "rename"):
        data, settings = strategy_fixture()
        page.evaluate("s => { window.strategyFixture = s }", settings)
        render(page, data)
        page.locator("#settings").click()
        if change == "activation":
            open_group(page, "zones")
            page.locator("[data-slot-kind]").nth(2).select_option("weather")
            settings["daytime"]["mode"] = "auto"
        else:
            open_group(page, "daytime")
            page.locator("[data-day-mode=auto]").click()
            zone = settings["zones"][0]
            if change == "rebind":
                zone["entity_id"] = "climate.study"
            elif change == "slots":
                zone["slots"] = zone["slots"].replace("09:00", "08:00")
            else:
                zone["name"] = "新名称"
        page.evaluate("window.busy = true")
        confirm_click(page, "#save", accept=True)
        expect(page.locator(".settings .error")).to_contain_text("操作尚未结束")
        page.evaluate("s => { window.busy = false; window.strategyFixture = s }", settings)
        confirm_click(page, "#save", accept=True)
        if change != "rename":
            assert page.evaluate("settingsRequests.at(-1).type") == GET_SETTINGS
            expect(page.locator(".settings .error")).to_contain_text("天气调温")
            expect(page.locator(".settings .error")).to_contain_text("核对")
            open_group(page, "zones")
            expect(page.locator("[name=entity_id]").first).to_have_value(
                settings["zones"][0]["entity_id"]
            )
            confirm_click(page, "#save", accept=True)
        expect(page.locator(".settings")).to_be_hidden()
        saved = page.evaluate("settingsRequests.at(-1).settings")
        assert saved["daytime"]["mode"] == "auto"
        assert saved["zones"][0]["entity_id"] == settings["zones"][0]["entity_id"]
        assert saved["zones"][0]["name"] == settings["zones"][0]["name"]
        if change == "activation":
            assert "17:00=22@weather" in saved["zones"][0]["slots"]
        else:
            assert saved["zones"] == settings["zones"]


def check_companion(page: Page, directory: Path | None, name: str) -> None:
    """Verify the single editor, draft-only schematic and real feedback separately."""
    data, settings = strategy_fixture()
    data["states"]["sensor.cp_living_room_effective_setpoint"]["attributes"]["companion"] = {
        "phase": "waiting",
        "reason": "等待温控器请求",
        "normal": 19,
        "target": 19.5,
    }
    settings["zones"].append(
        dict(settings["zones"][1], zone_id="guest", entity_id="climate.guest", name="次卧地暖")
    )
    settings["zones"][0]["aux_load"] = True
    settings["burner_confirmed"] = True
    settings["dhw_burner_state_entity"] = "sensor.rinnai_hot_water_burning_state"
    settings["companion"] = {
        "mode": "off",
        "zone_id": None,
        "trigger_ids": [],
        "cap": 22,
        "window_minutes": 60,
        "burn_minutes": 8,
        "max_minutes": 60,
        "cooldown_minutes": 30,
        "sun_guard": True,
    }
    page.evaluate("settings => { window.strategyFixture = settings }", settings)
    report = advisor_fixture(data)
    report["rooms"]["living_room"].update(target=19.5, request=False)
    render(page, data, report)
    detail = page.locator('[data-detail="room-living_room"]')
    expect(detail).to_contain_text("等待温控器请求")
    expect(detail).to_contain_text("临时目标 19.5°C")
    expect(detail).to_contain_text("设定回读 19.5°C · 暂无请求")
    page.locator("#settings").click()
    open_group(page, "companion")
    expect(page.locator(".settings .strategy-tabs button")).to_have_text(
        ["房间与日程", "天气调温", "陪伴供暖", "锅炉供水"]
    )
    expect(page.locator(".settings > .card")).to_have_count(1)
    expect(page.locator(".settings #save")).to_have_count(1)
    expect(page.locator(".settings")).not_to_contain_text("等待温控器请求")
    expect(page.locator("[data-companion-mode=off]")).to_have_attribute("aria-pressed", "true")
    zone = page.locator("select[name=zone_id]")
    cap = page.locator("input[name=cap]")
    extra = page.locator(".companion-fields details")
    example = page.locator(".companion-preview")
    expect(zone).to_have_value("")
    expect(extra).not_to_have_attribute("open", "")
    zone.select_option("living_room")
    expect(example).not_to_contain_text("陪伴供暖")
    page.locator("[data-companion-mode=smart]").press("Enter")
    expect(example).to_contain_text("低负荷")
    expect(example).to_contain_text("次卧停止请求后")
    expect(example.locator("svg")).to_contain_text("陪伴供暖")
    expect(page.locator("[name=trigger_ids]:checked")).to_have_count(2)
    if page.locator("#show-hints").get_attribute("aria-checked") == "false":
        page.locator("#show-hints").click()
    check_layout(page)
    save_preview(page, directory, f"companion-{name}")
    page.get_by_role("button", name="提高陪伴温度上限").click()
    expect(cap).to_have_value("22.5")
    extra.locator("summary").click()
    expect(extra).to_contain_text("客厅阳台照度")
    page.locator("[name=trigger_ids][value=guest]").uncheck()
    expect(example).to_contain_text("主卧停止请求后")
    page.locator("[name=window_minutes]").fill("90")
    data["themes"] = {"darkMode": True}
    render(page, data)
    expect(page.locator("[name=window_minutes]")).to_have_value("90")
    check_layout(page)
    save_preview(page, directory, f"companion-dark-{name}")
    page.locator("[name=window_minutes]").fill("16")
    page.locator("#save").click()
    expect(page.locator("[name=window_minutes]")).to_have_js_property(
        "validationMessage", "判断窗口必须大于单次燃烧阈值的两倍"
    )
    page.locator("[name=window_minutes]").fill("90")
    page.locator("[data-companion-mode=sync]").click()
    expect(example).not_to_contain_text("低负荷")
    expect(page.locator("[name=window_minutes]")).not_to_be_visible()
    page.locator("[data-companion-mode=smart]").click()
    expect(page.locator("[name=window_minutes]")).to_have_value("90")
    confirm_click(page, "#reset-defaults", accept=True)
    expect(zone).to_have_value("living_room")
    expect(page.locator("[name=trigger_ids]:checked")).to_have_count(1)
    expect(page.locator("[name=window_minutes]")).to_have_value("60")
    expect(cap).to_have_value("22.0")
    open_group(page, "daytime")
    page.locator("[data-pref=comfort]").click()
    page.locator("[name=lux_entity]").select_option("")
    open_group(page, "companion")
    expect(page.locator("[data-companion-mode=smart]")).to_have_attribute("aria-pressed", "true")
    page.locator("#save").click()
    expect(page.locator(".settings .error")).to_contain_text("阳台光照")
    open_group(page, "daytime")
    page.locator("[name=lux_entity]").select_option("sensor.light")
    open_group(page, "companion")
    page.evaluate("() => { window.saveError = true }")
    message = confirm_click(page, "#save", accept=True)
    assert "天气调温" in message and "陪伴供暖" in message and "辅助" in message
    expect(page.locator(".settings .error")).to_be_visible()
    expect(zone).to_have_value("living_room")
    page.evaluate("() => { window.saveError = false }")
    confirm_click(page, "#save", accept=True)
    expect(page.locator(".settings")).to_be_hidden()
    saved = page.evaluate("settingsRequests.at(-1).settings")
    assert saved["companion"] == {
        **settings["companion"],
        "mode": "smart",
        "zone_id": "living_room",
        "trigger_ids": ["master_bedroom"],
    }
    assert saved["daytime"] == {**settings["daytime"], "preset": "comfort"}
    for key, value in settings.items():
        if key not in ("companion", "daytime"):
            assert saved[key] == value
    data["themes"] = {"darkMode": False}
    render(page, data)
    page.evaluate("() => { window.strategyFixture = null }")
    page.locator("#settings").click()
    open_group(page, "zones")
    page.locator(".room-editor details").first.locator("summary").click()
    page.locator("[name=name]").first.fill("南向落地窗客厅 <b>联动</b> 长名称")
    open_group(page, "companion")
    expect(example).to_contain_text("<b>联动</b>")
    expect(example.locator("b").filter(has_text="联动")).to_have_count(0)
    check_layout(page)
    open_group(page, "zones")
    for _ in range(2):
        page.locator(".room-editor details").last.locator("summary").click()
        page.locator(".remove-zone").last.click()
    open_group(page, "companion")
    expect(example).to_contain_text("至少")
    confirm_click(page, "#cancel", accept=True)
    expect(page.locator(".settings")).to_be_hidden()

    # A server-side thermostat replacement must not inherit a stale activation.
    page.locator("#settings").click()
    open_group(page, "companion")
    page.locator("[data-companion-mode=sync]").click()
    page.evaluate("window.busy = true")
    confirm_click(page, "#save", accept=True)
    expect(page.locator(".settings .error")).to_contain_text("操作尚未结束")
    settings["zones"][0]["entity_id"] = "climate.study"
    settings["companion"] = saved["companion"]
    page.evaluate("s => { window.busy = false; window.strategyFixture = s }", settings)
    confirm_click(page, "#save", accept=True)
    expect(page.locator(".settings .error")).to_contain_text("冲突")
    assert page.evaluate("settingsRequests.at(-1).type") == GET_SETTINGS
    expect(page.locator("[data-companion-mode=smart]")).to_have_attribute("aria-pressed", "true")
    page.locator("#cancel").click()
    expect(page.locator(".settings")).to_be_hidden()
    page.evaluate("() => { window.strategyFixture = null }")
    for mode in ("sync", "off"):
        page.locator("#settings").click()
        open_group(page, "companion")
        page.locator(f"[data-companion-mode={mode}]").click()
        confirm_click(page, "#save", accept=True)
        expect(page.locator(".settings")).to_be_hidden()
        expect(page.locator(".overview")).to_be_visible()
        submitted = page.evaluate("settingsRequests.at(-1).settings")
        assert submitted["companion"] == {**saved["companion"], "mode": mode}
        assert submitted["daytime"] == saved["daytime"]
    # A user change clears both the editor and the no-longer-authorised room.
    page.locator("#settings").click()
    open_group(page, "companion")
    expect(page.locator("[data-companion-mode=off]")).to_have_attribute("aria-pressed", "true")
    count = page.evaluate("settingsRequests.length")
    guest = {**data, "user": {"id": "guest", "is_admin": False}}
    restricted = advisor_fixture(guest)
    del restricted["rooms"]["living_room"]
    render(page, guest, restricted)
    expect(page.locator("#settings")).to_be_hidden()
    expect(page.locator(".companion-fields")).to_have_count(0)
    expect(page.locator('[data-detail="room-master_bedroom"]')).to_have_count(1)
    expect(detail).to_have_count(0)
    expect(page.locator("main:not(.settings)")).not_to_contain_text("等待温控器请求")
    assert page.evaluate("settingsRequests.length") == count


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
            check_heating_reminder(page)
            check_hardening(page)
            check_panel(page, args.preview_dir, name)
            page.evaluate("() => { window.historyError = false }")
            check_settings(page, args.preview_dir, name)
            check_heating_switches(page, args.preview_dir, name)
            check_strategy(page, args.preview_dir, name)
            check_daytime_retry(page)
            check_companion(page, args.preview_dir, name)
            assert not errors, errors
            page.close()
            print(f"OK: {name} ({width}x{height})")
            page = browser.new_page(
                viewport={"width": width, "height": height},
                timezone_id="Asia/Shanghai",
                has_touch=name == "mobile",
            )
            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
            mount(page)
            check_room_cards(page, args.preview_dir, name)
            check_expired_rooms(page, args.preview_dir, name)
            check_advisor(page, args.preview_dir, name)
            check_burn_history(page)
            assert not errors, errors
            page.close()
            print(f"OK: advisor, gas, burner binding and switch recovery ({name})")
        page = browser.new_page(timezone_id="Asia/Shanghai")
        page.clock.install(time=NOW)
        mount(page)
        check_switch_access(page)
        check_advisor_access(page)
        page.close()
        print("OK: authorization refresh, expiration and late responses")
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
        page.clock.install(time=NOW)
        mount(page)
        check_scroll_refresh(page)
        print("OK: scroll retained on HA updates")
        check_reminder_clock(page)
        print("OK: heating reminders and midnight rollover")
        print("OK: HA themes, settings draft and full-height panel")
        browser.close()


if __name__ == "__main__":
    main()
