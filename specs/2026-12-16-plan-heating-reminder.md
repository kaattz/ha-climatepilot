# 开暖提醒实施计划

2026-12-16 · 已确认 · [需求](2026-12-16-req-heating-reminder.md) · [设计](2026-12-16-spec-heating-reminder.md) · [验收](2026-12-16-archive-heating-reminder.md)

基于工作区 v0.6.2 的采暖开关。下文集成文件均相对 `custom_components/climatepilot/`。先写失败用例，完成对应最小实现后重跑。这里的验证命令用于实施阶段。

## T0 实施前检查 · REQ-1～5

- `<files>` 上述需求与设计、docs/DASHBOARD.md、heating_switches.py、coordinator.py、climate_adapter.py、options_flow.py、settings_schema.py、panel_settings.py、store.py、sensor.py。
- `<action>` 核对当前未提交的开关实现、设置校验接口、状态同步、存储和卸载时机。明确预报和通知不进入控制锁。保留原工作区改动。
- `<verify>` 运行 tests/test_heating_switches.py、tests/test_coordinator_smoke.py 和 tests/test_panel_settings.py，确定同一组输入下无提醒的控制调用基线。
- `<done>` 能复现全关、房间待机及观察模式，明确可复用的生命周期和对照用例。

## 前端界面预检查 · REQ-1、3、5

- `<files>` docs/DASHBOARD.md、frontend/climatepilot-panel.js、tests/browser/check_panel.py。
- `<action>` 编写界面前核对提醒插入位置、数据可见性、设置保存和取消路径。
- `<ui-rules>` 本库无 .agents/rules/frontend-architect.md。遵守需求的界面约束及 docs/DASHBOARD.md 的采暖开关、独立设置页。
- `<reference>` ClimatePilotPanel、dashboard()、binding()、set hass() 和已有供水回读提示。
- `<reuse>` 现有页头、实时决策卡、主题、表单、帮助、滚动与焦点恢复。
- `<verify>` 对照浏览器测试定位原卡片、标题和设置入口，检查管理员和普通账号差异。
- `<done>` 明确首屏只有一条开暖建议，不遮挡开关进度或异常，无新页面和操作入口。

## 任务与需求追踪

| 步骤 | `<files>` | `<action>` | `<verify>` | `<done>` |
|---|---|---|---|---|
| T1 · REQ-1 | const.py、options_flow.py、settings_schema.py、strings.json、translations/{en,zh-Hans}.json、tests/test_options_flow.py、tests/test_settings_schema.py、tests/test_panel_settings.py、tests/test_translations_sync.py | 复用热源设置表单，单独校验可选逐日天气实体和清空操作 | 测旧配置、换绑、无逐日能力、错误域、无权限、取消、重载失败回滚，运行翻译同步测试 | 两个设置入口一致，不改变实时探头、曲线或控制模式 |
| T2 · REQ-2、5 | 新增 heating_reminder.py、tests/test_heating_reminder.py | 实现本地日历选日、温度换算、完整回读检查和纯判断函数 | 固定时间测试 17/17/16、18℃ 等号、舍入、单日超标、跨日、乱序、缺日、单位、空房、掉线、待机、观察、暂停、切换和外部供暖 | 未知不当全关，不能用缺项均温或旧预报发通知 |
| T3 · REQ-2～5 | heating_reminder.py、coordinator.py、__init__.py、sensor.py、tests/test_heating_reminder.py、tests/test_coordinator_smoke.py、tests/test_platform_entities.py | 接后台预报、监听和卸载、独立通知记忆、单条通知与系统摘要 | 测无页面、连续刷新、手动清除、开房撤下、短暂回暖、两天回暖后再降温、重启、并发、换源、卸载迟到、存储与通知失败。比对启用和停用时设备调用 | 不重复、不残留，天气超时不阻塞控制，提醒异常能看见 |
| T4 · REQ-1、3、5 | frontend/climatepilot-panel.js、tests/browser/check_panel.py | 按前端预检查的 `<ui-rules>`、`<reference>`、`<reuse>` 接入绑定和卡内文案 | 断言卡内位置、入口数量、缺数据、普通账号受限、旧后端、深浅主题、手机、键盘、刷新、草稿取消、开房消失 | 显示真实依据，清除旧提示，不增加开关或设备调用 |
| T5 · REQ-1～5 | docs/DASHBOARD.md、README.md、CHANGELOG.md、下列测试 | 说明选源、阈值、重置、权限和异常，跑回归 | 执行下列命令，逐条核对需求 | 如实记录结果和未验证项，无部署或实机通知 |

## 分层 Review

- 产品评审在 T2 后核对均衡规则、提醒措辞、暂停与待机边界。
- 工程评审在 T3 后核对锁、权限、回暖去重、迟到响应和设备调用对照。发现控制差异先解决再接界面。
- UI 评审在 T4 后核对现有布局、受限账号、数据失效和提醒撤下。
- 验证评审在 T5 后核对失败分支、对照组、回归覆盖及文档。

```powershell
ruff check custom_components/ tests/
C:\Code\ha-verify\venv\Scripts\python.exe -m pytest -q
node --check custom_components/climatepilot/frontend/climatepilot-panel.js
$env:PYTHONPATH = python -m site --user-site
C:\Code\ha-verify\venv\Scripts\python.exe tests/browser/check_panel.py
```

## 完成前漂移检查 · REQ-1～5

- `<files>` 本功能 req、spec、plan、代码与测试，完成后新增 specs/2026-12-16-archive-heating-reminder.md。
- `<action>` 逐项对照需求、设计、任务和实际行为，核对未加入自动开暖、调温、手机推送或其他控制。
- `<verify>` 每条需求可定位到已执行用例和结果，核对故障与权限分支、同输入设备对照。
- `<done>` 解决影响交付的偏差，列明剩余限制后归档。
