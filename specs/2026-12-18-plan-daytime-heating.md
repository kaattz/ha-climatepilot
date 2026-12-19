# 白天调温实施计划

2026-12-18 · 已确认实施 · [需求](2026-12-18-req-daytime-heating.md) · [设计](2026-12-18-spec-daytime-heating.md)

集成路径相对 `custom_components/climatepilot/`。按已确认的方案与顶部导航参考图，按任务先补失败用例，再做最小实现。验证使用本地隔离数据，不连接真实设备执行调温。

## T0 实施前检查 · REQ-1 至 REQ-6

- `<files>` 本功能需求、设计、现有开暖提醒、房间日程、供水补偿、设置与存储模块，docs/DASHBOARD.md。
- `<action>` 复核现有选项、权限、设备调用、服务响应、时区、重载及存储格式。确认未提交改动和 Python 环境。
- `<verify>` 运行 tests/test_coordinator_smoke.py、test_temperature_arbiter.py、test_heating_reminder.py、test_weather_compensator.py 和 test_panel_settings.py。
- `<done>` 记录旧配置、原日程和设备调用基线，明确已有失败项。

## T1 前端界面预检查与设置校验 · REQ-1、REQ-2、REQ-6

- `<files>` const.py、models.py、daytime_settings.py、options_flow.py、settings_schema.py、panel_settings.py、strings.json、translations/、frontend/climatepilot-panel.js、tests/test_{options_flow,settings_schema,panel_settings,daytime_settings,translations_sync}.py。
- `<action>` 核对天气设置、绑定和子页重置范围。扩展 ScheduleSlot.weather、日程文本标记和直晒属性，独立定义三套预设、自定义矩阵和跨字段校验。通过已有保存链路合并变更，保留曲线与设备核验。
- `<ui-rules>` 仓库无 .agents/rules/frontend-architect.md，依照需求的界面约束与 docs/DASHBOARD.md 独立设置页。
- `<reference>` 现有实体绑定、开暖提醒的逐日能力判断及分房编辑。
- `<reuse>` 现有表单定义、管理员校验、版本冲突处理、HA 选择器、草稿与保存。
- `<verify>` 覆盖旧配置、非管理员、重复源、无小时能力、错误照度单位、非法时段、无天气段、删除及改名、直晒清理、旧日程往返。校验矩阵尺寸、行列顺序、步进、预设边界、切换后保留自定义。保存前后对比供水配置。
- `<done>` 新旧设置可往返，无默认接管，无额外热源写入。

## T2 预报与分房建议 · REQ-2、REQ-3、REQ-5

- `<files>` 新增 daytime_heating.py、tests/test_daytime_heating.py，参考 heating_reminder.py。
- `<action>` 实现预报解析、矩阵选格、实测低温下限、光照计时、分房升温趋势、室温保护、提前恢复和原因输出。异步预取、超时、切源、明日预估和缓存独立于主控制锁。
- `<verify>` 覆盖非整点小时、跨日、温标、缺测、重复点、过期结果、雨量和概率、5/10/13/16℃ 边界、三列天气、预设和自定义。均衡对照 10℃ 阴雨 21.5℃、6℃ 晴天 21℃、预报 14℃ 晴但实测 6℃ 保护至 21℃ 及持续回暖解除。明日预估不引用今日实测。
- `<verify>` 同一强光下对照直晒升温房、拉帘未升温房、背阴房、低温房及已停热房。只允许符合条件的房间从 21℃ 临时调到 20.5℃。覆盖短时遮挡、持续弱光、温度整度上报、单点尖峰、信号失效、供暖请求未知、设备步进、退出防反复及早恢复开关。
- `<done>` 预报可解释，天气数据缺失时不猜值，预览与自动建议一致。

## T3 接入仲裁与恢复 · REQ-3、REQ-4、REQ-5、REQ-6

- `<files>` coordinator.py、temperature_arbiter.py、models.py、const.py、sensor.py、explain.py、必要的存储与卸载入口，tests/test_{coordinator_daytime,coordinator_smoke,temperature_arbiter,platform_entities,zone_coordinator,weather_compensator}.py。
- `<action>` 复用现有室外有效读数和分房供暖请求。仅自动模式下将建议交给原仲裁和房间写入路径。保留日程键、手动覆盖、设备回读及限幅。恢复匹配的当日决定，清理过时任务，输出面板所需的只读状态。
- `<verify>` 对比同输入的关闭、仅预览与旧版设备调用序列。验证自动调节只改变选中房间的目标，真实回读仍走既有控制。不更改供水曲线参数、公式及反馈设置。覆盖重启、切源、外出、关闭、手动、超时、辅助负载和日程切换。
- `<done>` 未产生额外的供水控制入口或手动覆盖。高风险检查点通过后再接入界面。

## T4 设置与预览 · REQ-1、REQ-2、REQ-3、REQ-5

- `<files>` frontend/climatepilot-panel.js、strings.json、translations/、tests/test_panel.py、tests/browser/check_panel.py、docs/DASHBOARD.md。
- `<action>` 按参考图将导航放在上方。“采暖策略”分“房间与日程”“天气调温”“锅炉供水”。区分模式、模板和重置范围。按房间编辑时间段、固定目标或天气最低值及直晒。天气页展示温度偏好、自定义矩阵、预估和修正原因。高级参数折叠，更新使用说明。
- `<ui-rules>` 同 T1。桌面两列、窄屏单列，保留现有导航、焦点、滚动、主题与权限，不新建侧栏、标题栏或弹窗。
- `<reference>` sections、formFields、bindingOptions、room-editor、开暖提醒及房间状态说明。
- `<reuse>` ClimatePilotPanel、现有设置壳、输入控件、帮助、取消与保存按钮、总览卡。
- `<verify>` 浏览器交叉验证两种供水模式和三种房间模式。验证切换保留草稿、只重置当前子页、多页修改提示、顶部导航、按段设置天气模式、取消、矩阵按需展开、错误信息、明日数据不足、非管理员、窄屏及深色主题。结构测试约束现有表单和单一设置壳。
- `<done>` 页面可完整配置，明日预估与实际设定有明确区别，普通账号不可保存。

## T4a 联合回归 1、4、5、6 · REQ-1 至 REQ-6

- `<files>` coordinator.py、daytime_heating.py、frontend/climatepilot-panel.js 及相应分房、天气和面板测试。
- `<action>` 在写入前重查设备状态，拦截换绑或范围冲突，保留低温保护并按实际时长计算预报。
- `<ui-rules>`、`<reference>`、`<reuse>` 沿用 T1、T4 的原设置壳和冲突提示。
- `<verify>` 重放跨房写入时调温或关机、并发换绑、6℃→缺测→10.5℃、09:55–10:55 和剩余不足 3 小时，按 T5 跑对照。
- `<done>` 旧决定不下发，换绑须重新核对，信号恢复不提前解除保护，预报覆盖准确，供水曲线不变。

## T4b 0.8.1 启动回读 · REQ-4、REQ-6

- `<files>` climate_adapter.py、zone_coordinator.py、coordinator.py、对应测试、版本信息与变更记录。
- `<action>` 对照启动时已读和晚到的设定，区分首次同步、命令确认和手动变化，保持已有的覆盖期限与真实回读。
- `<verify>` 重放 HA 启动时不可用、关机空值、20℃、请求供暖和后续改温。覆盖同批变化、用户来源、旧覆盖、写入回声及天气时段，执行 T5 的全量检查和独立复审。
- `<done>` 首报不创建手动覆盖，真实改温继续优先，供水控制保持原样，0.8.1 版本和安装包一致。

## T4c 0.8.2 自动回写 · REQ-4、REQ-5、REQ-6

- `<files>` models.py、zone_coordinator.py、coordinator.py、const.py、explain.py、companion_runtime.py、分区及回读测试、版本信息和说明。
- `<action>` 在原命令确认链内识别紧随精确回显的面板回写。保留正常来源与实际读数，限制相同目标重发和错误温差反馈。沿用原实体与房间说明。
- `<verify>` 重放客厅 21.5℃ → 21℃ 的同批、分批及处理延迟事件。对照真手动、过窗、缺回显、失败、陪伴、日程切换、首次回读及供水隔离，执行 T5 全套回归和合入后独立复审。
- `<done>` 现场序列保持自动且不循环下发，其他手动操作能接管，安装包与 0.8.2 一致。

## T4d 舒适和节能参数 · REQ-1、REQ-2、REQ-3、REQ-6

- `<files>` daytime_settings.py、climatepilot-panel.js、天气调温单测、面板浏览器回归和使用说明。
- `<action>` 按设计表分别提供节能和舒适基础目标，保留均衡参数。同步预设说明与首次自定义复制，不改配置格式、供水及保护逻辑。
- `<verify>` 对照三套表全部 45 个值，检查跨档顺序、低温保护、今日决策和明日预估、首次复制、切换后保留自定义，执行 T5 检查。
- `<done>` 前后端选用同一套值，旧均衡策略不变。提交至 main 并核对远端，不部署 HA。

## T4e KNX 重复上报 · REQ-3 至 REQ-6

- `<files>` 温控器适配、advisor_runtime.py、coordinator.py、daytime_heating.py、sensor.py 及相关测试。
- `<action>` 提取同组 KNX 识别，旧温控器室温仅用新鲜同值证据确认。趋势沿用真实报告时间。写前冲突当轮撤销，提前恢复时输出恢复前目标供房间卡解释。
- `<verify>` 覆盖正常、同值、跨组、冲突、30 分钟边界、离线、手动、独立请求、预览和日照趋势，执行全量回归并审查供水边界。
- `<done>` 有同源新报告的房间不再误停，失去证据时仍暂停。控制不依赖助手运行状态。

## T4f 0.8.5 启动只读重试 · REQ-4 至 REQ-6

- `<files>` knx_startup.py、coordinator.py、tests/test_knx_startup.py、版本及说明文件。
- `<action>` 在 HA 完成启动后限次补读首个缺失的设定。按注册表确认设定状态地址并复核绑定，收到真实回读后退出。首次缺值期间拦截房间自动设定写入。停止、卸载时清理任务。
- `<verify>` 覆盖启动超时、状态与写入地址不同、恢复与手动调温、重试耗尽、无服务、离线、换绑、非 KNX、热重载、任务取消和固定日程对照。检查宽限结束后仍不盲写，70 分钟缺值不计入舒适度和室温微调。执行 T5。
- `<done>` 重试只发 KNX 读请求。正常房间和锅炉供水逻辑不变，合入本地 0.8.5 后复审。

## T5 分层 Review 与回归 · REQ-1 至 REQ-6

- `<files>` 本轮改动、tests/、docs/DASHBOARD.md。
- `<action>` 产品评审核对阴雨日与手动例外。工程评审核对锁、重载、权限与供水隔离。UI 评审核对草稿和布局。验证评审核对回归、边界与对照组。
- `<verify>` 按仓库环境运行以下命令，保留原有覆盖。
- `<done>` 可复现各项结果，处理影响用户的失败，明确未验证范围。

```powershell
ruff check custom_components/ tests/ tools/
ruff format --check custom_components/ tests/ tools/
C:\Code\ha-verify\venv\Scripts\python.exe -m pytest -q
node --check custom_components/climatepilot/frontend/climatepilot-panel.js
python tests/browser/check_panel.py
```

## 完成前漂移检查 · REQ-1 至 REQ-6

- `<files>` 本功能 req、spec、plan、实现、测试及完成后新增的 specs/2026-12-18-archive-daytime-heating.md。
- `<action>` 逐条对照实现与需求，确认无发布、现场写入、日程改写或额外热源控制。
- `<verify>` 每个编号能追溯到设计章节、实施任务、已执行测试结果和剩余限制。
- `<done>` 消除影响交付的偏差后归档。
