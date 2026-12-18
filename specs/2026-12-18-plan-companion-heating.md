# 陪伴供暖实施计划

2026-12-18 · 已确认与天气调温合并为 0.8.0 · [需求](2026-12-18-req-companion-heating.md) · [设计](2026-12-18-spec-companion-heating.md)

集成文件相对 `custom_components/climatepilot/`。复用当前工作区已完成的天气调温功能。仅操作仓库与隔离测试，保留已有修改。先补关键失败用例再实现，不连接现场设备做控制验证。

## T0 实施前检查 · REQ-1 至 REQ-6

- `<files>` 本功能三份文档、天气调温需求与设计、docs/DASHBOARD.md、aux_load.py、coordinator.py、zone_coordinator.py、settings_schema.py、tests/。
- `<action>` 核对现有改动、旧辅助开关、日照和燃烧来源、回读与恢复路径。记录无陪伴配置时的房间写入、热源调用及设置导出，作为对照组。
- `<verify>` 查看 git status --short，使用仓库现有 Python 测试环境运行 tests/test_aux_load.py、test_coordinator_daytime.py、test_coordinator_smoke.py、test_panel_settings.py、test_heating_switches.py 和 test_advisor_isolation.py。
- `<done>` 旧行为及已有失败明确，有相同输入可用于开关前后对照。

## T1 前端界面预检查与设置契约 · REQ-1、REQ-6

- `<files>` frontend/climatepilot-panel.js、settings_schema.py、options_flow.py、panel_settings.py、新增 companion_settings.py、tests/test_companion_settings.py、test_settings_schema.py、test_options_flow.py、test_panel_settings.py。
- `<action>` 先核对设置分组、房间身份、草稿、权限与设备绑定，再实现默认关闭的独立配置、部分更新、旧配置兼容和跨字段校验。面板与集成选项变更共用检查。
- `<ui-rules>` 当前仓库无 .agents/rules/frontend-architect.md。沿用 docs/DASHBOARD.md 的设置页约定，受控修改策略子页、折叠区和保存提示。无导出或打印。
- `<reference>` 已确认的陪伴供暖参考图、现有天气调温、房间与日程、实体绑定。
- `<reuse>` ClimatePilotPanel、strategyPages、segments、说明开关、草稿、设置校验、管理员保存锁和版本冲突处理。
- `<verify>` 测试旧数据往返、缺失组、非管理员、错误类型、无效数值、选中自身、无触发房间、重名、删除、换绑、来源冲突、关闭和恢复默认值。验证单改本页不会修改天气设置或热源核验。
- `<done>` 所有入口校验一致，新旧接口可共存。通过界面预检查后才开始前端改动。

## T2 独立判断与回放 · REQ-2、REQ-3、REQ-4、REQ-5

- `<files>` 新增 companion_heating.py、companion_window.py、tests/test_companion_heating.py 和 tests/test_companion_window.py，参考 aux_load.py、diagnostics_engine.py、daily_summary.py、daytime_heating.py 和 zone_coordinator.py。
- `<action>` 用外部传入的时间和房间状态实现单房判断、智能燃烧计数、同步触发、日照保护、两档限幅、请求确认、退出和冷却。输出阶段、原因、临时目标与下次检查时间。测试数据只放在测试路径。
- `<verify>` 回放 12 月 18 日的三段采暖与 10:11 热水切换，比较关闭、智能和同步。覆盖恰好 8 分钟、窗口边界、热水先报或后报、长燃烧插入、间隙换房、请求撤销、未知、重复、缺测、重启和跨日。确认不改变原 5 分钟短循环指标。
- `<verify>` 测试 19→19.5→20℃、整度设备、首档即请求、只回读不请求、无剩余档位、上限低于日程、加入后两房请求、第三房加入、冷却、手动接管、强光升温、光照丢失和温控器关闭。
- `<done>` 每段只消费一次，热水切换不能触发，未知不猜值，客厅不能自我维持。无直接设备调用。

## T3 接入控制与恢复 · REQ-2、REQ-3、REQ-4、REQ-5、REQ-6

- `<files>` companion_runtime.py、coordinator.py、advisor_runtime.py、temperature_arbiter.py、zone_coordinator.py、daytime_heating.py、models.py、const.py、switch.py、sensor.py、explain.py、必要的状态存储与卸载入口，tests/test_coordinator_companion.py、test_coordinator_daytime.py、test_zone_coordinator.py、test_temperature_arbiter.py、test_platform_entities.py、test_advisor_isolation.py。
- `<action>` 将原始事件记录与只读诊断分离，正常周期统一仲裁。接入原有温控器写入、回读、限频和定时唤醒。分离正常目标、临时目标、实际动作与恢复责任。实现两种辅助策略互斥，过滤受影响的舒适反馈样本，按现有授权公开状态。
- `<verify>` 对比关闭或未配置时的调用序列。检查开关忙碌、天气时段等待、固定温度、强光修正、手动覆盖、时段切换、供暖请求变化、迟到响应、失败退避、存储失败、恢复受阻、重载与换绑。验证不重放旧命令、回退不覆盖用户新设定、诊断回调无写操作、热源只接收真实请求。
- `<done>` 高风险评审检查点。逐条核对进入、等待、退出和重启，新增策略不能独立发起锅炉命令，不会把单次调温长期保留。与旧辅助负载、天气和热源保护的回归用例通过。

## T4 设置页与使用说明 · REQ-1、REQ-4 至 REQ-6

- `<files>` frontend/climatepilot-panel.js、strings.json、translations/、docs/DASHBOARD.md、tests/test_panel.py、tests/test_translations_sync.py、tests/browser/check_panel.py。
- `<action>` 按图新增第四个策略子页，位置在天气调温与锅炉供水之间。实现三个主控件、随草稿变化的户型示例、高级折叠区、独立重置和共用保存。房间详情分别显示实际状态、原因和恢复情况。
- `<ui-rules>` 同 T1。示例与运行状态明确分隔，左侧参数、右侧示例、下方高级设置和底部操作区。手机单列。保留原页头、滚动区、主题和键盘焦点。
- `<reference>` 用户确认的参考图、现有天气调温和房间控件。
- `<reuse>` 原导航、设置卡、分段选择、房间数据、受控说明、草稿切页与保存重载逻辑。户型示意用本地矢量绘制，不嵌入整张参考图。
- `<verify>` 结构测试核对单一页面壳、子页顺序和保存入口。在持续终端会话用现有浏览器脚本检查桌面、窄屏、浅深主题、键盘、长名称、房间不足、三模式示例、草稿切换、取消、重置、保存失败、旧后端和非管理员权限。
- `<done>` 默认只需操作三个主控件。示例不写设备、不展示虚构实时数据，保存后配置可读回。

## T4a 联合回归 2、3、7、8、9 · REQ-2 至 REQ-6

- `<files>` coordinator.py、zone_coordinator.py、companion_heating.py、companion_runtime.py、sensor.py 和对应房间、陪伴、实体测试。
- `<action>` 区分设定回报时间和处理时间，分开保存手动意图与实际读数，处理派发前后请求中断，限制公开属性并同步最终计划。
- `<verify>` 重放 89 秒回报、91 秒处理，手动后旧值回读，限频中断后再请求，预览与试调叠加和撤回，检查普通房间实体输出并按 T5 全量复核。
- `<done>` 及时回读不被误判，临时目标能恢复，实际值不失真，没有沿用中断前的燃烧记录或泄露其它设备状态。

## T4b 统一试调时限与回读归属 · REQ-4、REQ-5

- `<files>` companion_heating.py、companion_runtime.py、models.py、zone_coordinator.py、coordinator.py 和 tests/test_zone_write_races.py。
- `<action>` 在房间写入层统一识别当前命令、尚未确认的试调以及手动改温。按原房间和设备保留一条未确认试调，保存后按实际时钟检查本轮截止、命令期限、日程和首档低负荷记录。
- `<verify>` 回放 5 分钟上限下第 299、300、301 秒完成保存，恢复后同批和分批收到手动 22℃、第二档迟到 20℃，再测明确手动操作、宽限到期、取消与重启。按 T5 复审、跑全量并验证安装包。
- `<done>` 到期后不再加档，未发命令可撤销，已发命令的迟到回读不丢失手动目标，不误确认后续写入。

## T5 分层 Review 与回归 · REQ-1 至 REQ-6

- `<files>` 本轮修改、tests/、docs/DASHBOARD.md、manifest.json、pyproject.toml、README.md、CHANGELOG.md、两套功能文档和本地 0.8.0 安装包。
- `<action>` 产品评审检查卧室优先、客厅舒适和同步模式边界。工程评审检查事件时序、状态恢复、权限与旧策略兼容。UI 评审对照确认图。验证评审核对原行为对照组和异常路径。
- `<verify>` 执行下列仓库检查。核对智能触发次数、每次尝试目标、实际请求与恢复结果。以后若另行授权现场对照，在类似天气和日程下按卧室单独请求小时比较采暖点火次数、单次燃烧时长、次卧欠温及客厅过热，单列生活热水干扰。
- `<done>` 原覆盖保留，失败与未验证部分明确。离线回放不作为实际减少点火、节气或阀门开启的证明。

```powershell
ruff check custom_components/ tests/ tools/
ruff format --check custom_components/ tests/ tools/
C:\Code\ha-verify\venv\Scripts\python.exe -m pytest -q
node --check custom_components/climatepilot/frontend/climatepilot-panel.js
python tests/browser/check_panel.py
```

## T6 完成前漂移检查 · REQ-1 至 REQ-6

- `<files>` 需求、设计、计划、实现、测试和实施后新增的 specs/2026-12-18-archive-companion-heating.md。
- `<action>` 按需求追踪表逐项比对已批准范围、实现和测试，检查未引入热源参数修改、现场操作、额外控制入口或越权数据。
- `<verify>` 每条 REQ 均能追溯到设计、任务与验证结果。核对当前差异不会覆盖原天气调温改动。
- `<done>` 处理影响用户的偏差后记录交付内容、验证结果和剩余限制，再归档。
