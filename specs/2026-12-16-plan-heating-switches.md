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

### T6 林内启动校温 · REQ-4

- `<files>` coordinator.py、tests/test_coordinator_smoke.py、docs/DASHBOARD.md，必要时复用 climate_adapter.py 的能力读取。
- `<action>` 按 T0 复核状态机归属、原水温保护和定时唤醒。测试先复现待机拒写，再按 §2.1 限定启动顺序、延迟确认和失败处理。
- `<verify>` 定向运行 tests/test_coordinator_smoke.py、tests/test_heat_source.py、tests/test_heating_switches.py，再执行末节全量检查。覆盖 40→41℃、42→41℃、52→41℃ 先开后调、同温、旧温越界或缺失、开机失败与超时、延迟回读、人工改温、停暖、失联、设温失败及回读不符。对照普通锅炉、仅建议和观察模式。
- `<done>` 设备回读 heat 前不写林内水温，确认后按需写一次。异常可见且可撤销，不影响原控制门槛。执行下方分层评审与漂移检查。

### T7 正常重启保留自有采暖请求 · REQ-4

- `<files>` coordinator.py、tests/test_coordinator_smoke.py、docs/DASHBOARD.md，复用 heat_source.py、store.py 和原有期限唤醒。
- `<action>` 复核 §2.2 的停止事件和恢复路径。先复现重启退出、锅炉先上线和 KNX 分步回读，区分受控重启与真实失联。锁内保存一次性标记，启动时核对来源并限时恢复。高风险检查点为请求归属、到期唤醒、停暖优先及保存失败。
- `<verify>` 定向运行 tests/test_coordinator_smoke.py、tests/test_heat_source.py、tests/test_heating_switches.py，再运行末节全量检查。对照普通停机、冷启动、运行中失联、恢复后再掉线、长期离线、丢失或过期标记、设备换绑、外部采暖和明确停暖。
- `<done>` 正常重启不因临时下线写 off、不重放 heat、不产生虚假停机计时。原请求可撤销，失联恢复规则可验证。按下方产品、工程、界面及验证四层 Review 和漂移检查归档。现场部署另行安排。

#### T7 补充 · 0.8.6 最后关闭阶段

- `<files>` coordinator.py、tests/test_coordinator_smoke.py、版本文件与发布说明。
- `<action>` 复现 STOP、最终写入、CLOSE 全过程，在旧进程保留正常重启凭据，逐次检查原有安全条件。沿用一次性存储字段与 120 秒时限。
- `<verify>` 用 Core 和 Supervisor 两种重启路径验证延迟刷新、晚到下线与重复保存，对照冷启动、正常停机、安全模式、暂停、撤销重试和已发生的掉线。执行 T7 定向和全量检查，合入后独立复审。
- `<done>` 全程不误写 off、不重发 heat、不产生停机计时、不刷新标记时间。安全条件不满足时照常撤销，检查最后一次存档和下一次启动均未沿用失效标记。供水曲线和启动宽限不变。

## 分层 Review 与完成前漂移检查

T1、T2 后复核请求归属、关闭时序、重启与部分失败。T3 后核对权限与并发。T4 后核对主题和操作反馈。逐条对照 REQ-1～5、设计、实现和测试，确认既有人工优先及控制保护保留。完成后归档。

```powershell
ruff check custom_components/ tests/
C:\Code\ha-verify\venv\Scripts\python.exe -m pytest -q
node --check custom_components/climatepilot/frontend/climatepilot-panel.js
$env:PYTHONPATH = python -m site --user-site
C:\Code\ha-verify\venv\Scripts\python.exe tests/browser/check_panel.py
```
