# v0.6.2 全屋和房间开关实施计划

2026-12-16 · 已确认。配套 [需求](2026-12-16-req-heating-switches.md) 与 [设计](2026-12-16-spec-heating-switches.md)。集成路径相对 custom_components/climatepilot/。

## T0 实施前检查

- `<files>` 本版需求、设计、AGENTS.md 约束、v0.6.1 保护方案、coordinator.py、heat_source.py、zone_coordinator.py、climate_adapter.py、store.py、panel_settings.py、settings_schema.py、switch.py、select.py、climate.py、tests/test_contracts.py。
- `<action>` 核对现有控制入口、回读、手动覆盖、停暖、调度、存档和权限。确认不接管用户其他自动化，不变更 v0.7 草案。
- `<verify>` 检查基线、已有回归和关键接口，标明新增控制边界。
- `<done>` 明确新开关与采暖季、观察模式、天气补偿互相独立的语义。

## 前端界面预检查

- `<files>` docs/DASHBOARD.md、frontend/climatepilot-panel.js、tests/browser/check_panel.py。
- `<action>` 检查现有标题、房间卡、点击代理、刷新与草稿。
- `<ui-rules>` 仓库没有 .agents/rules/frontend-architect.md，按需求的界面约束、docs/DASHBOARD.md 和既有双语义色执行。
- `<reference>` ClimatePilotPanel、.bar、room()、.row、.zone、set hass()。
- `<reuse>` 原侧栏与标题栏、设置入口、房间卡片、HA 主题、滚动区、表单和弹窗，不另建页面壳。
- `<verify>` 对照桌面和手机布局、滚动与 HA 权限测试，检查按钮没有嵌套。
- `<done>` 操作区域和实体详情互不触发，设置草稿保持隔离。

## 任务和验收

| 任务 | `<files>` | `<action>` | `<verify>` | `<done>` |
|---|---|---|---|---|
| T1 · REQ-2、3 | coordinator.py、房间选择逻辑、tests/test_heating_switches.py | 测试先行，保存已开启而非正在请求的房间，兼容旧存档。关前立即保存并确认，存储异常显式提示且不阻止自有请求的安全撤销 | 首次、独立全关、总关重开、重启、已达标、空配置、增删、换绑、未知、保存失败 | 首次或明确空集合全选，已有选择精确恢复，离线和损坏不扩选 |
| T2 · REQ-2～5 | coordinator.py、heat_source.py、相关模式入口、tests/test_heat_source.py、tests/test_coordinator_smoke.py、tests/test_heating_switches.py | 实现显式开关、锁内复核、回读与超时、冻结待关房间温度写入、停止与余转唤醒、避免误认外部请求 | 仅一间开启、另一间真实请求、全部空闲、外部采暖、撤销失败、回读延迟、部分失败、重启和暂停、重复命令、保留手动目标与天气仅建议 | 没有真实请求不点火，停止不抢外部控制，不在等待时持锁，错误可见 |
| T3 · REQ-1、5 | panel_settings.py、sensor.py、tests/test_panel_settings.py、tests/test_platform_entities.py | 管理员操作独立接口，绑定真实 zone_id，检查配置版本、实际状态及并发 | 普通账号、替换实体、旧请求、配置重载、重复点击、多系统、并发写入 | 无权限无写入，无覆盖配置，关键状态可读 |
| T4 · REQ-1～5 | frontend/climatepilot-panel.js、tests/browser/check_panel.py | 加入总开关与各房开关，显示回读状态、开关影响、待确认与失败。沿用预检查的 `<ui-rules>`、`<reference>`、`<reuse>` | 桌面、手机、主题、键盘、权限、回读、断线、失败、滚动、草稿；前端无直接气候服务调用 | 页面不跳顶，操作不串房，未确认不显示成功 |
| T5 · 全部 | manifest.json、CHANGELOG.md、docs/DASHBOARD.md、README.md | 说明首次全选、恢复范围、旧自动化冲突和实际设备限制 | 运行下列命令，复核存档与新旧入口 | 验证通过后记录交付边界，不自动提交或部署 |

## 分层 Review 与完成前漂移检查

T1、T2 后复核请求归属、关闭时序、重启与部分失败。T3 后核对权限与并发。T4 后核对主题和操作反馈。逐条对照 REQ-1～5、设计、实现和测试，确认既有人工优先及控制保护保留。完成后归档。

```powershell
ruff check custom_components/ tests/
C:\Code\ha-verify\venv\Scripts\python.exe -m pytest -q
node --check custom_components/climatepilot/frontend/climatepilot-panel.js
$env:PYTHONPATH = python -m site --user-site
C:\Code\ha-verify\venv\Scripts\python.exe tests/browser/check_panel.py
```
