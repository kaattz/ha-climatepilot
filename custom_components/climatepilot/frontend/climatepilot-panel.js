// ClimatePilot sidebar. HA owns authentication, state subscriptions and entity controls.
const css = `
  :host {
    --canvas: var(--primary-background-color, var(--base-canvas, #F4F6F9));
    --surface: var(--card-background-color, var(--paper-card-background-color, var(--base-card, #FFFFFF)));
    --line: var(--divider-color, var(--base-line, #E5EAF0));
    --ink: var(--primary-text-color, var(--base-ink, #18202A));
    --muted: var(--secondary-text-color, var(--base-muted, #5D6978));
    --time: var(--secondary-text-color, var(--base-time, #8C97A6));
    --icon: var(--secondary-text-color, var(--base-muted, #526071));
    --soft: color-mix(in srgb, var(--ink) 6%, var(--surface));
    --strip: color-mix(in srgb, var(--ink) 3%, var(--surface));
    --outline: color-mix(in srgb, var(--ink) 24%, var(--surface));
    --amber: #D96B16; --hot: #C2590E; --warm: #FFF3E8; --edge: #F8DCBF;
    --jade: #1D8F60; --ok: #177850; --mint: #EAF7F1;
    --return-water: #1864B7; --cold: #036D85; --overheat: #B6354C;
    /* HA can mount this element in an auto-height custom panel. */
    display: block; height: 100vh; height: 100dvh; max-height: 100%; overflow: auto; color-scheme: light;
    background: var(--canvas); color: var(--ink); font: 13px/1.4 system-ui, "PingFang SC", "Microsoft YaHei", sans-serif;
    font-variant-numeric: tabular-nums; container: pilot / inline-size;
  }
  :host([dark]) {
    color-scheme: dark;
    --base-canvas: #232831; --base-card: #2E3541; --base-line: #454E5C;
    --base-ink: #EEF2F7; --base-muted: #BBC5D2; --base-time: #A7B3C2;
    --amber: #F69B52; --hot: #FFB677; --warm: #482F20; --edge: #865334;
    --jade: #4AC28F; --ok: #78DCAE; --mint: #163E31;
    --return-water: #82C5FF; --cold: #64E3F3; --overheat: #FF91A0;
  }
  * { box-sizing: border-box; min-width: 0 }
  h1,h2,h3,p { margin: 0; overflow-wrap: anywhere }
  h1 { font-size: 17px }
  h2 { font-size: 15px; line-height: 1.4 }
  h3 { font-size: 13px }
  button,summary { font: inherit; color: inherit; cursor: pointer; -webkit-tap-highlight-color: transparent }
  button { border: none; background: none; padding: 0; text-align: start }
  button:disabled { cursor: default }
  button:focus-visible,summary:focus-visible,.timeline:focus-visible { outline: 2px solid var(--icon); outline-offset: 2px }
  svg { display: block; width: 16px; height: 16px; flex: none }
  header { position: sticky; top: 0; z-index: 1; background: var(--surface); border-bottom: 1px solid var(--line) }
  header,main { width: calc(100% - 32px); max-width: 1184px; margin-inline: auto }
  .bar,.row,.headline,.zone,.event { display: flex; align-items: center; gap: 9px }
  .bar { height: 46px; padding-inline: 14px }
  #menu { display: grid; place-items: center; width: 40px; height: 40px; border-radius: 50%; color: var(--icon); margin-left: -10px }
  .bar > svg { color: var(--amber); width: 20px; height: 20px }
  .power,.power-unknown { margin-left: auto; flex: none; font-size: 12px; color: var(--muted) }
  .power { display: flex; align-items: center; gap: 7px; min-height: 34px; margin-block: -4px; border-radius: 8px }
  .power span { display: flex; width: 34px; height: 20px; padding: 3px; border-radius: 10px; background: var(--muted) }
  .power span::before { content: ""; width: 14px; border-radius: 50%; background: var(--surface) }
  .power[aria-checked=true] span { justify-content: end; background: var(--amber) }
  .power[aria-disabled=true] { cursor: default; opacity: .6 }
  #whole { font-weight: 600; color: var(--ink) }
  #whole:not([hidden]) + #settings { margin-left: 3px }
  #heating-note { padding: 0 12px 6px; text-align: center; overflow-wrap: anywhere; font-size: 12px; color: var(--muted) }
  #heating-note.error { color: var(--ink); font-weight: 600 }
  main { padding-block: 10px; display: grid; gap: 10px }
  .top,.rooms,.metrics,.tiles { display: grid; gap: 10px }
  .top { grid-template-columns: minmax(0, 43fr) minmax(0, 56fr) }
  .rooms { grid-template-columns: repeat(auto-fit,minmax(min(100%,304px),1fr)); align-items: start }
  .metrics { grid-template-columns: repeat(2,minmax(0,1fr)) }
  .card { padding: 12px 14px; border: 1px solid var(--line); background: var(--surface);
    border-radius: 18px; box-shadow: 0 2px 9px #18202A03 }
  .tile,.icon,.badge { background: var(--surface) }
  .icon { flex: none; display: grid; place-items: center; height: 26px; width: 26px;
    color: var(--icon); background: var(--soft); border-radius: 50% }
  .icon.good { background: var(--mint); color: var(--jade) }
  .icon.fire,.active .icon { background: var(--warm); color: var(--amber) }
  .headline { margin: 7px 0; align-items: center }
  .headline .icon { height: 32px; width: 32px }
  .headline svg { width: 18px; height: 18px }
  .headline h3 { font-size: 16px; line-height: 1.35 }
  .supply { display: block; margin-top: 2px; color: var(--muted); font-size: 12px; line-height: 1.4; overflow-wrap: anywhere }
  .supply b,.zone strong { color: var(--ink) }
  .heating-reminder { margin-block: 7px; padding: 7px 10px; background: var(--soft);
    color: var(--muted); font-size: 12px; line-height: 1.55; border-radius: 9px }
  .heating-reminder.suggest { background: var(--warm); color: var(--ink) }
  .heating-reminder strong { display: block; font-size: 13px }
  .heating-reminder span { display: inline-block }
  .zone { width: 100%; min-height: 25px; padding: 2px; border-radius: 8px; overflow-wrap: anywhere }
  .zone strong { min-width: 16%; max-width: 33%; font-size: 13px }
  .zone small { color: var(--muted); flex: 1; font-size: 12px }
  .badge,.room-request { display: inline-flex; align-items:center; flex: none; font-size: 12px; font-weight: 600;
    padding: 2px 9px; gap: 5px; border-radius: 100px; background: var(--soft); color: var(--muted) }
  .badge::before { content: ""; border-radius: 50%; width: 6px; height: 6px; background: currentColor }
  .badge.heat,.room-request.heat { color: var(--hot); background: var(--warm) }
  .badge.ok { color: var(--ok); background: var(--mint) }
  .history { border-top: 1px solid var(--line); margin-top: 7px; padding-top: 6px; color: var(--muted) }
  .timeline { margin-top: 3px; max-height: 40px; overflow: auto; padding-left: 3px; scrollbar-width: thin }
  .event { position: relative; min-height: 20px; font-size: 12px; overflow-wrap: anywhere }
  .event:first-child { color: var(--ink) }
  .event time { color: var(--time); font: 12px/1.4 ui-monospace,Consolas,monospace; flex: none; margin-left: 14px }
  .event::before { content: ""; position: absolute; left: 0; top: calc(50% - 4px); background: var(--outline);
    width: 8px; height: 8px; border-radius: 50%; box-shadow: 0 0 0 2px var(--surface); z-index: 1 }
  .event.ignition::before { background: var(--amber) }
  .event:not(:last-child)::after { content: ""; position: absolute; left: 3px; height: 100%; top: 50%; width: 2px; background: var(--line) }
  .overview { display: flex; flex-direction: column }
  .tiles { grid-template-columns: repeat(2,minmax(0,1fr)); gap: 6px }
  .overview .tiles { grid-template-columns: repeat(4,minmax(0,1fr)); flex: 1; margin-top: 8px; gap: 8px }
  .tile { display: flex; align-items: center; width: 100%; gap: 8px; border: 1px solid var(--line);
    border-radius: 14px; padding: 6px 10px; line-height: 1.2; overflow-wrap: anywhere }
  .overview .tile { min-height: 57px; padding: 8px }
  .tile small { display:block; color: var(--muted); font-size: 12px; margin-bottom: 2px }
  .tile b { font-size: 16px; font-weight: 650; white-space: nowrap }
  .supply b,.probes b { white-space: nowrap }
  .tile.active { border-color: var(--edge); background: linear-gradient(135deg, color-mix(in srgb, var(--warm) 45%, var(--surface)), var(--surface)) }
  .tile.active b,.room-stat .minutes.hot { color: var(--hot) }
  .comfort-cold { color: var(--cold) }
  .comfort-ok { color: var(--ok) }
  .comfort-hot { color: var(--overheat) }
  .room .row { min-height: 26px; gap: 7px }
  .room .row > svg { width: 24px; height: 24px }
  .room h2 { font-size: 16px }
  .room-request { padding: 2px 8px; gap: 3px }
  .room-request svg { width: 14px; height: 14px }
  .room-temperatures { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); margin: 13px 0 9px }
  .room-temperatures button { text-align: center; border-radius: 0; line-height: 1.25 }
  .room-temperatures button + button { border-left: 1px solid var(--line) }
  .room-temperatures small { display: block; font-size: 12px; color: var(--muted) }
  .room-temperatures b { display: block; font-size: 24px; margin-top: 3px; font-weight: 650; letter-spacing: -.5px }
  .room-temperatures .goal b { color: var(--hot) }
  .room summary,.room-comfort,.room-reason { display: flex; align-items: center; gap: 5px }
  .room summary { min-height: 30px; font-weight: 500; color: var(--muted); overflow-wrap: anywhere; flex-wrap: wrap }
  .room summary::-webkit-details-marker { display: none }
  .room-comfort { font-weight: 600 }
  .room-reason { margin-left: auto; flex: none }
  .room details[open] summary > svg { transform: rotate(180deg) }
  .room details p,.room-stamp { font-size: 12px; line-height: 1.65; margin-top: 4px; color: var(--muted) }
  .room-stamp { flex-basis: 100%; margin-top: 0 }
  .room-plan { width: 100%; font-size: 12px; line-height: 1.65; border-top: 1px solid var(--line); padding-top: 8px; overflow-wrap: anywhere }
  .room-stat { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 18px; width: 100%;
    padding: 9px 0; font-size: 12px; border-bottom: 1px solid var(--line); overflow-wrap: anywhere }
  .room-stat strong { min-width: min(9em,100%); font-size: 13px }
  .room-stat span { color: var(--muted) }
  .empty { color: var(--muted); padding-block: 4px }
  details.card { padding-block: 8px }
  details summary { font-size: 13px; font-weight: 650 }
  details.card h3 { margin-top: 14px }
  details.card h3 + .metrics { margin-top: 0 }
  .metrics { margin-top: 16px; gap: 10px 32px }
  .metrics button { display: flex; justify-content: space-between; gap: 10px; width: 100%; padding-block: 10px; border-bottom: 1px solid var(--line) }
  .metrics span { color: var(--muted); font-size: 12px; overflow-wrap: anywhere }
  .metrics b { text-align: end; overflow-wrap: anywhere }
  .advisor { background: var(--strip); padding: 6px 10px; margin: 6px 0; border-radius: 9px; font-size: 12px }
  .advisor b { margin-right: 8px; font-size: 13px }
  .report { border-top: 1px solid var(--line); margin-top: 10px; overflow-wrap: anywhere }
  .report summary { padding-top: 10px }
  .daily-row,.finding,.window { padding-block: 10px; font-size: 12px; line-height: 1.65 }
  .daily-row + .daily-row,.finding + .finding,.window { border-top: 1px solid var(--line) }
  .daily-row > strong,.finding strong,.window strong { font-size: 13px }
  .daily-row .totals,.window .totals { display: flex; flex-wrap: wrap; gap: 2px 18px; margin-block: 4px; color: var(--muted) }
  .daily-room { display: flex; flex-wrap: wrap; gap: 2px 14px; padding-block: 2px }
  .daily-room strong { min-width: min(9em,100%) }
  .daily-room span:last-child { color: var(--muted) }
  @media (hover:hover) {
    .tile:enabled:hover { border-color: var(--time) }
    .room-temperatures button:enabled:hover,.room-stat:hover { background: var(--soft) }
    #menu:hover,.zone:enabled:hover,.metrics button:enabled:hover { background: var(--soft) }
  }
  @media (max-height: 799px) {
    @container pilot (min-width: 991px) {
      .bar { height: 42px }
      main:not(.settings),.rooms,.top { gap: 6px }
      main:not(.settings) { padding-block: 6px }
      .top .card,.room { padding-block: 8px }
      .history { display: flex; gap: 10px; margin-top: 5px; padding-top: 5px }
      .history h3 { flex: none }
      .timeline { flex: 1; margin-top: 0 }
      .room-temperatures { margin-block: 7px 4px }
      details.card { padding-block: 6px }
    }
  }
  @container pilot (max-width: 1100px) {
    .overview .tile { padding: 6px; gap: 5px }
    .overview .icon { width: 22px; height: 22px }
    .overview .tiles { gap: 6px }
    .card { padding-inline: 10px }
  }
  @container pilot (max-width: 990px) {
    .overview .tiles { grid-template-columns: repeat(2,minmax(0,1fr)) }
    .overview .tile { min-height: 48px }
  }
  @container pilot (max-width: 870px) {
    .top,.metrics { grid-template-columns: minmax(0,1fr) }
    header,main { width: calc(100% - 20px) }
    .bar { padding-inline: 10px }
    .zone { min-height: 32px }
    .timeline { max-height: 65px }
    .overview .tile { padding: 8px; gap: 8px }
    .overview .icon { width: 26px; height: 26px }
    .room summary { min-height: 34px }
    .room-stat { display: grid; grid-template-columns: auto auto auto; gap: 5px 8px }
    .room-stat strong { grid-column: 1/-1 }
  }
  @container pilot (max-width: 490px) {
    #whole:not([hidden]) + #settings span { display: none }
    #whole:not([hidden]) + #settings svg { display: block }
    .power { min-height: 40px; margin-block: -7px }
    .tile { padding: 7px; gap: 6px }
    .zone { gap: 6px }
    .badge { padding-inline: 7px }
    .event { gap: 6px }
  }
  @container pilot (max-width: 355px) {
    .tile .icon { display: none }
    .room-temperatures b { font-size: 20px }
    .room .row { gap: 4px }
    .zone { flex-wrap: wrap }
  }
`;


const paths = {
  menu: "M2 5h20M2 12h20M2 19h20",
  radiator: "M7 5c-1-1 1-2 0-3m5 3c-1-1 1-2 0-3m5 3c-1-1 1-2 0-3M5 8h14q2 0 2 2v9q0 2-2 2H5q-2 0-2-2v-9q0-2 2-2Zm3 0v13m4-13v13m4-13v13",
  sun: "M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0ZM12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.6 1.6m12.8 12.8L20 20M4 20l1.6-1.6M18.4 5.6 20 4",
  thermometer: "M9.5 14V5a2.5 2.5 0 0 1 5 0v9a4.5 4.5 0 1 1-5 0ZM12 10v7",
  calendar: "M6 5h12q2 0 2 2v12q0 2-2 2H6q-2 0-2-2V7q0-2 2-2ZM8 3v4m8-4v4M4 10h16",
  sliders: "M4 7h3m4 0h9M4 12h10m4 0h2M4 17h5m4 0h7M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0m7 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0m-5 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
  layers: "M3 8l9-5 9 5-9 5zM3 12l9 5 9-5M3 16l9 5 9-5",
  water: "M12 3Q6 10 6 14a6 6 0 0 0 12 0q0-4-6-11Z",
  flame: "M12 3c1 6-5 7-5 12a5 5 0 0 0 10 0c0-2-1-4-2-5l-2 2c1-3 1-6-1-9Z",
  fire: "M12 1C14 10 5 9 5 16a7 7 0 0 0 14 0q0-4-3-8 0 3-2 4 2-6-2-11ZM9 16l2-3q0 2 2 2l1-2q3 6-2 6a3 3 0 0 1-3-3Z",
  check: "M5 12l5 5 9-10",
  sofa: "M4 10V7q0-3 3-3h10q3 0 3 3v3M6 14v-2a2 2 0 0 0-4 0v4q0 2 2 2h16q2 0 2-2v-4a2 2 0 0 0-4 0v2ZM5 18v2m14-2v2",
  single: "M4 20v-6l2-5V6q0-2 2-2h8q2 0 2 2v3l2 5v6M6 9h12M4 14h16M4 18h16",
  snow: "M12 2v20M3.34 7l17.32 10M3.34 17 20.66 7M9 4l3 3 3-3M9 20l3-3 3 3M4 11l4-1-1-4m10 12-1-4 4-1M4 13l4 1-1 4M17 6l-1 4 4 1",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 6v6l4 2",
  down: "M5 9l7 7 7-7",
  bed: "M3 19V9q0-2 2-2h14q2 0 2 2v10M3 14h18M6 14v-4h4v4m4 0v-4h4v4",
  room: "M3 11l9-8 9 8M5 10v10h14V10M10 20v-6h4v6",
};
function svg(name) {
  const style = name === "fire" ? 'fill="currentColor" fill-rule="evenodd"' :
    'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"';
  return `<svg viewBox="0 0 24 24" aria-hidden="true" ${style}><path d="${paths[name]}"/></svg>`;
}
const icon = (name, tone = "") => `<span class="icon ${tone}">${svg(name)}</span>`;
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch =>
  ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[ch]);
const num = v => (typeof v === "number" || (typeof v === "string" && v.trim())) &&
  Number.isFinite(Number(v)) ? Number(v) : null;
function format(value, unit = "", digits) {
  const n = num(value);
  return n === null ? "—" : (digits === undefined ? String(n) : n.toFixed(digits)) + unit;
}
const temp = (value, digits = 1) => format(value, "°C", digits);
const names = {
  heating: "采暖中", idle: "无需求", prepare: "准备中", satisfied: "已满足", degraded: "受限",
  coordinate: "协调", observe: "观察", paused: "暂停", on: "开启", off: "关闭",
  schedule: "日程", manual: "手动", fixed_mode: "固定模式", cold_adjustment: "寒潮修正", daytime:"天气调温",
  aux_load: "辅助负载", companion: "陪伴供暖", fallback: "基础设定", ok: "舒适", overheating: "过热", underheating: "欠温",
};
const label = key => Object.hasOwn(names, key) ? names[key] : "—";

function entity(states, id, keepUnknownAttrs = false) {
  const item = states[id];
  const valid = item?.state && !["unknown", "unavailable"].includes(item.state);
  return {
    state: valid ? item.state : null,
    attrs: valid || (keepUnknownAttrs && item?.state === "unknown") ? item.attributes ?? {} : {},
    link: item ? `data-entity="${esc(id)}"` : "disabled",
  };
}
function tile(item, name, symbol, value, tone = "") {
  return `<button class="tile ${tone === "active" ? "active" : ""}" ${item.link}>
    ${icon(symbol, tone === "good" ? "good" : "")}
    <span><small>${name}</small><b>${esc(value)}</b></span></button>`;
}

// HA can still have earlier wording in sensor attributes and timeline entries.
const demandText = value => String(value ?? "").replaceAll("正在要热", "请求供暖").replaceAll("未要热", "暂无请求");

function roomSymbol(title) {
  if (/次卧|guest bedroom/i.test(title)) return "single";
  return /卧|bedroom/i.test(title) ? "bed" : /客厅|living/i.test(title) ? "sofa" : "room";
}

function companionDetail(status, reading) {
  if (!status || status.phase === "off") return "";
  const phases = {idle:"待机", blocked:"暂不参与", trial:"尝试调温", confirming:"等待设定回读",
    waiting:"等待供暖请求", active:"已请求供暖", restoring:"恢复中", restore_blocked:"恢复受阻",
    restored:"已恢复", manual:"手动接管", cooldown:"冷却中"};
  const phase = Object.hasOwn(phases,status.phase) ? phases[status.phase] : "待确认";
  const demand = reading.request === true ? "请求供暖" : reading.request === false ? "暂无请求" : "请求待确认";
  return `<p>陪伴供暖 · ${phase}${status.reason ? " · " + esc(status.reason) : ""}</p>
    <p>正常目标 ${temp(status.normal)} · 临时目标 ${temp(status.target)} · 设定回读 ${temp(reading.target)} · ${demand}</p>`;
}

const phases = {idle:"", starting:"正在开启，等待回读", stopping:"正在关闭，等待回读",
  overrun:"等待水泵余转", error:"操作未完成，请核对设备状态"};

function heatingRejection(error) {
  // Command errors can outlive room permissions. Cache only public prompts.
  if (error?.code === "busy") return "正在处理采暖操作，请稍后重试";
  if (error?.code === "multiple_entries") return "存在多个采暖系统，请检查配置";
  if (["no_entry", "invalid_zone", "revision_conflict"].includes(error?.code) ||
      error?.message === "配置已变更") return "配置已变更，请刷新后重试";
  if (error?.code !== "heating_failed") return phases.error;
  const message = String(error.message);
  if (message.endsWith("不可用或不支持采暖开关")) return "设备不可用或不支持采暖开关";
  return ["启动保护中 · 请稍后重试", "请先完成热源与最小流量核验", "锅炉已由外部开启 · 请先核对原主控",
    "没有可恢复的房间 · 请单独开启房间", "存在离线或状态未知的房间 · 未改变房间记忆",
    "状态已变化或操作未完成 · 请刷新后重试", "请检查房间配置", "采暖系统正在加载 · 请稍后重试",
    "采暖开关操作尚未完成 · 请稍后重试"].includes(message) ? message : phases.error;
}

function heatingControls(hass) {
  if (!hass.user?.is_admin) return null;
  const c = entity(hass.states, "sensor.cp_heating_state").attrs.heating_controls;
  return c && typeof c.entry_id === "string" && c.entry_id && typeof c.revision === "string" && c.revision &&
    typeof c.on === "boolean" && Object.hasOwn(phases, c.phase) && typeof c.message === "string" &&
    Number.isInteger(c.total_count) && c.total_count >= 0 && Number.isInteger(c.restore_count) &&
    c.restore_count >= 0 && c.restore_count <= c.total_count ? c : null;
}

function roomPower({zone_id, hvac_mode}, title) {
  if (typeof zone_id !== "string" || !zone_id || !["heat","off"].includes(hvac_mode)) {
    return '<small class="power-unknown">开关待确认</small>';
  }
  return `<button class="power" role="switch" aria-label="${esc(title)}" aria-describedby="heating-note"
    data-zone-id="${esc(zone_id)}" aria-checked="${hvac_mode === "heat"}"><span></span></button>`;
}

// The advisor reports °C. HA may have converted the effective-setpoint sensor.
function roomGoal(target) {
  const n = num(target.state);
  const unit = target.attrs.unit_of_measurement;
  if (n === null || (unit && unit !== "°C" && unit !== "°F")) return null;
  return unit === "°F" ? Math.round((n - 32) * 50 / 9) / 10 : n;
}

function roomStats(verdict, title) {
  if (!verdict) return "";
  const a = verdict.attrs;
  const minutes = num(a.overheated_minutes);
  const duty = num(a.demand_duty_pct);
  return `<button class="room-stat" ${verdict.link}><strong>${esc(title)}</strong>
    <span>达标率 ${format(a.compliance_pct, "%", 1)}</span>
    <span class="minutes${minutes > 0 ? " hot" : ""}">超温 ${format(minutes, " 分钟")}</span>
    <span>请求占比 ${duty === null ? "暂无样本" : format(duty, "%", 1) + " · " + format(a.demanding_minutes, " 分钟")}</span>
  </button>`;
}

function room(hass, id, key, controls, reading) {
  const get = suffix => entity(hass.states, `sensor.cp_${key}_${suffix}`);
  const target = entity(hass.states, id, true);
  const current = reading.current_source ? entity(hass.states, reading.current_source) : get("zone_temperature");
  const source = get("setpoint_source");
  const verdict = reading.legacy_comfort && entity(hass.states, `sensor.cp_${key}_comfort_verdict`, true);
  const title = reading.name || key;
  const short = title.replace(/(地暖|采暖)$/, "").trim() || title;
  const off = reading.on === false;
  const request = off ? "已关闭" : reading.request === true ? "请求供暖" :
    reading.request === false ? "暂无请求" : "请求待确认";
  const waiting = reading.target == null || !reading.status || ["pending","unknown"].includes(reading.status);
  const comfortable = !waiting && reading.status === "ok";
  const comfort = off ? "已关闭" : waiting ? "待确认" : reading.label;
  const badge = off || waiting ? comfort : reading.request === false && comfortable ? "已达标" : request;
  const accent = !off && !waiting && ["cold","ok","hot"].includes(reading.status)
    ? "comfort-" + reading.status : "";
  const marked = accent ? `<span class="${accent}">${esc(comfort)}</span>` : esc(comfort);
  const rowStatus = badge === request ? marked : esc(request);
  const tone = badge === "请求供暖" ? "heat" : badge === "已达标" ? "ok" : "";
  const demand = reading.request && reading.request_seconds > 0 && !off ?
    request + " " + elapsed(reading.request_seconds) : request;
  // Past values are for display only. Request and comfort always use the live reading.
  const reported = Date.parse(reading.last_reading?.reported_at);
  const last = Number.isFinite(reported) ? reading.last_reading : null;
  const stamp = last ? (reading.current_source ? "室温上报 " : "上次上报 ") + new Intl.DateTimeFormat("zh-CN", {
    timeZone:hass.config?.time_zone, year:"numeric", month:"2-digit", day:"2-digit",
    hour:"2-digit", minute:"2-digit", hourCycle:"h23",
  }).format(reported) + " · 已过期" : "";
  const pastTarget = reading.target == null && last?.target != null;
  const setLabel = pastTarget ? "上次设定" : "温控器设定";
  const tempLabel = reading.current == null && last?.current != null ? "上次室温" : "实际室温";
  const setTemp = temp(reading.target ?? last?.target);
  const roomTemp = temp(reading.current ?? last?.current);
  const values = setLabel + " " + setTemp + " · " + (last ? tempLabel : "室温") + " " + roomTemp;
  const detail = [esc(demand), !off && marked, esc(values)].filter(Boolean).join(" · ");
  const summary = stamp ? detail + " · " + esc(stamp) : detail;
  const tooltip = [demand, !off && comfort, values, stamp].filter(Boolean).join(" · ");
  const row = off ? "暂停调节" : esc(last ? values : "设定 " + setTemp) + " · " + rowStatus;
  const goal = off ? null : roomGoal(target);
  const day = target.attrs.daytime;
  const origin = target.attrs.source || source.state;
  const weather = goal !== null && origin === "daytime" && day?.mode === "auto" && day.applied;
  const early = weather && day.before_restore != null;
  const reason = off ? "已关闭" : goal === null ? "目标待确认" :
    early ? "提前恢复" : label(origin) === "—" ? "调温详情" : label(origin);
  const steps = ["原始日程 " + degree(reading.plan)];
  if (early) steps.push("天气调温 " + degree(day.before_restore));
  else if (weather && day.base != null && day.base !== goal) steps.push("天气基准 " + degree(day.base));
  if (goal !== null && (origin !== "schedule" || goal !== reading.plan)) steps.push(reason + " " + degree(goal));
  const comfortIcon = {cold:"snow",ok:"check",hot:"flame"}[reading.status];
  const heating = !off && reading.request === true;
  return {
    fact: `<p class="empty">${esc(title)} · ${summary}</p>`,
    stats: roomStats(verdict, title),
    row: `<button class="zone" ${target.link} title="${esc(tooltip)}">
      <strong>${esc(short)}</strong><small>${row}${stamp ? "<br>" + esc(stamp) : ""}</small>
      <span class="badge ${tone}">${esc(badge)}</span></button>`,
    card: `<section class="card room">
      <div class="row">${svg(roomSymbol(title))}<h2>${esc(title)}</h2>
        <span class="room-request${heating ? " heat" : ""}">${heating ? svg("flame") : ""}${request}</span>
        ${controls ? roomPower(target.attrs, title) : ""}</div>
      <div class="room-temperatures">
        <button ${current.link}><small>${tempLabel}</small><b>${degree(reading.current ?? last?.current)}</b></button>
        <button class="goal" ${target.link}><small>当前目标</small><b>${degree(goal)}</b></button>
        <button disabled><small>${pastTarget ? "上次设定" : "温控设定"}</small><b>${degree(reading.target ?? last?.target)}</b></button>
      </div>
      <details data-detail="room-${esc(key)}">
        <summary>
          <span class="room-comfort ${accent}">${accent ? svg(comfortIcon) : ""}${esc(comfort)}</span>
          <span class="room-reason">${svg("clock")}${esc(reason)}</span>${svg("down")}
          ${stamp ? `<span class="room-stamp">${esc(stamp)}</span>` : ""}
        </summary>
        <button class="room-plan" ${source.link}>${esc(steps.join(" → "))}</button>
        ${day ? `<p>${weather ? esc(day.reason) : "天气调温 · " + dayReason(day)}</p>` : ""}
        <p>${detail}</p>
        ${reading.advice ? `<p>${esc(reading.advice)}</p>` : ""}
        ${companionDetail(target.attrs.companion, reading)}
      </details></section>`,
  };
}


function timeline(recent) {
  const events = Array.isArray(recent) ? recent.filter(Boolean).slice(0, 10) : [];
  const ignition = events.findIndex(event => event.category === "burner" && event.burning === true);
  return events.map((event, i) =>
    `<div class="event ${i === ignition ? "ignition" : ""}">
       <time title="${esc(event.at)}">${esc(String(event.at || "").slice(11,16))}</time>
       <span>${esc(demandText(event.summary))}</span></div>`
  ).join("") || '<p class="empty">暂无运行记录</p>';
}

function elapsed(seconds) {
  const n = num(seconds);
  if (n === null) return "未知";
  if (n === 0) return "0 分钟";
  const hours = Math.floor(n/3600), minutes = Math.floor(n/60) % 60;
  return [hours && hours + " 小时", minutes && minutes + " 分钟",
    !hours && n%60 >= 1 && Math.floor(n%60) + " 秒"].filter(Boolean).join(" ") || "不足 1 秒";
}

function gasLabel(day, zone) {
  const date = Date.parse(day.gas_at);
  const at = day.today && Number.isFinite(date) ? new Intl.DateTimeFormat("zh-CN",
    {timeZone:zone, hour:"2-digit", minute:"2-digit", hourCycle:"h23"}).format(date) : "";
  const total = day.gas == null ? "未知" : format(day.gas, " " + (day.gas_unit || "m³"));
  return [total, at && "截至 " + at, day.gas_reason].filter(Boolean).join(" · ");
}

const countLabel = counts => counts?.cycles > 0 && counts.short != null ?
  format(counts.short) + "/" + format(counts.cycles) : "未知";
const totals = lines => `<div class="totals">${lines.filter(Boolean).map(t => `<span>${esc(t)}</span>`).join("")}</div>`;

function dailyRow(day, rooms, zone) {
  const head = `<strong>${esc(day.date)}${day.today ? " · 今天（未结束）" : ""}</strong>`;
  if (day.missing) return `<div class="daily-row">${head} · ${esc(day.reason || "暂无记录")}</div>`;
  const roomRows = Object.entries(day.rooms || {}).map(([id,r]) => {
    if (!Object.hasOwn(rooms,id)) return "";
    const percent = r.seconds > 0 && r.percent != null ? format(r.percent, "%", 1) : "未知";
    return `<div class="daily-room"><strong>${esc(rooms[id].name)}</strong>
      <span>观测 ${elapsed(r.seconds)}</span><span>达标率 ${percent}</span>
      <span>偏冷 ${elapsed(r.cold)}</span><span>超温 ${elapsed(r.hot)}</span>
      <span>${esc([r.label, r.reason].filter(Boolean).join(" · "))}</span></div>`;
  }).join("");
  return `<div class="daily-row">${head}
    ${totals([
      "heating" in day && "采暖燃烧 " + elapsed(day.heating), day.heating_label,
      "cycles" in day && "短烧/完整周期 " + countLabel(day),
      "dhw" in day && "生活热水燃烧 " + elapsed(day.dhw), day.dhw_label,
      "outdoor" in day && "室外均温 " + (day.outdoor == null ? "未知" : temp(day.outdoor)),
      "gas" in day && "全屋用气 " + gasLabel(day, zone),
    ])}
    ${roomRows}${day.reason ? `<p class="empty">${esc(day.reason)}</p>` : ""}</div>`;
}

function cycleWindow(w, days) {
  if (!w) return "";
  const split = g => ["单区 " + countLabel(g.single), "多区 " + countLabel(g.multi)];
  return `<div class="window"><strong>近 ${days} 个完整日 · ${days === 7 ? "采暖短烧" : "同条件对比"}</strong>
    ${totals([`${w.start} 至 ${w.end}`, `有效 ${format(w.days)} 天`,
      ...(days === 7 ? ["短烧/完整周期 " + countLabel(w)] : split(w)), `排除 ${format(w.excluded)} 个`])}
    ${esc(w.reason)}${(w.groups || []).map(g => totals([g.label,...split(g),g.reason])).join("")}</div>`;
}

function roomNames(ids, rooms) {
  return (ids || []).map(key => rooms[key]?.name).filter(Boolean).join("、");
}

function combinations(report) {
  const stats = report?.combinations?.stats;
  if (!stats?.length) return "";
  return `<details class="report" data-detail="combinations"><summary>近 24 小时请求组合</summary>
    ${report.combination_coverage_complete ? "" : '<p class="empty">请求覆盖不足，仅列已观测的请求</p>'}
    ${stats.map(s => `<div class="window">
      <strong>${esc(roomNames(s.zone_ids,report.rooms) || "未记录到明确请求")}</strong>
      ${totals([format(s.count," 次"), "累计 " + elapsed(s.total_seconds),
        s.zone_ids.length && "占请求时长 " + format(s.share * 100,"%",1),
        "平均 " + elapsed(s.average_seconds), "最长 " + elapsed(s.longest_seconds)])}
    </div>`).join("")}</details>`;
}

function analysis(hass, summary, rooms, supply, report) {
  const {states} = hass;
  const zone = hass.config?.time_zone;
  const today = report?.days?.find(d => d.today);
  const cycling = entity(states, "sensor.cp_cycling_quality");
  const days = entity(states, "sensor.cp_degree_days_today", true);
  const month = entity(states, "sensor.cp_gas_per_degree_day", true);
  const monthlyCoverage = num(month.attrs.coverage_this_month);
  const monthlyStatus = month.attrs.month_misaligned ? "本月统计口径变更" :
    month.attrs.month_reset ? "本月表计重置" :
    month.attrs.month_trusted === false ? "本月样本不足" : format(month.state, " m³/°C·d");
  const metric = (item, name, value) =>
    `<button ${item.link}><span>${name}</span><b>${esc(value)}</b></button>`;
  const coverage = num(days.attrs.coverage);
  const old = cycling.attrs;
  const legacy = old.includes_dhw ? "可能包含生活热水" :
    old.quality === "valid" ? format(old.heating_runtime_minutes_24h, " 分钟") : "数据不足";
  return `<details class="card" data-detail="analysis"><summary>运行分析</summary>
    ${rooms.map(r => r.fact).join("")}
    ${report ? `<details class="report" data-detail="reasons"><summary>为什么</summary>
      ${(report.items || []).map(it => `<div class="finding"><strong>${esc(it.summary)}</strong>
        ${it.repeat ? " · 重复出现" : ""}
        <p>${esc([roomNames(it.rooms,report.rooms),it.reason,it.evidence].filter(Boolean).join(" · "))}</p>
        <p>${esc(it.advice)}</p></div>`).join("")}
      ${report.error ? `<p class="empty">${esc(report.error)}</p>` : ""}
      ${cycleWindow(report.short?.week, 7)}${cycleWindow(report.short?.month, 30)}
    </details>` : '<p class="empty">采暖助手暂无可用资料</p>'}
    ${report?.days?.length ? `<details class="report" data-detail="days"><summary>每日汇总</summary>
      ${report.days.some(d => "gas" in d) ? '<p class="empty">全屋用气含生活热水、烹饪等其他负荷。</p>' : ""}
      ${report.days.map(d => dailyRow(d, report.rooms, zone)).join("")}</details>` : ""}
    <div class="metrics">
      ${today && "gas" in today ? metric({link:"disabled"}, "今日全屋用气（含其他负荷）", gasLabel(today,zone)) : ""}
      ${states["sensor.cp_degree_days_today"] ? metric(days, "今日采暖度日", coverage === 0 ? "暂无样本" : format(days.state)) +
        metric(days, "今日室外温度覆盖率", coverage === null ? "—" :
          format(coverage * 100, "%", 1) + (days.attrs.trusted === false ? " · 样本不足" : "")) : ""}
      ${states["sensor.cp_gas_per_degree_day"] ? metric(month, "本月室外温度覆盖率",
        monthlyCoverage === null ? "—" : format(monthlyCoverage * 100, "%", 1)) +
        metric(month, "本月全屋每度日用气", monthlyStatus) : ""}
    </div>
    ${month.attrs.month_misaligned ? `<p class="empty">${energyChangeNote}</p>` : ""}
    ${states["sensor.cp_cycling_quality"] ? `<h3>近 24 小时燃烧统计 · 旧口径</h3>
      <p class="empty">历史回路未核实，可能包含故障或失联中断的周期，仅供参考。</p>
      <div class="metrics">${metric(cycling, "累计时长", legacy)}
        ${metric(cycling, "平均单次时长", old.quality === "valid" && old.includes_dhw === false ?
          format(old.average_heating_burn_seconds," 秒") : "—")}</div>
      ${old.quality === "valid" && old.includes_dhw === false && old.histogram_heating ?
        totals(Object.entries(old.histogram_heating).map(([k,v]) => `${k} · ${format(v)} 次`)) : ""}` : ""}
    ${combinations(report)}
    ${rooms.some(r => r.stats) ? `<h3>近 24 小时房间统计</h3>
      <p class="empty">按控制计算目标统计达标率和超温时长。各项占比只计算有效观测时段。</p>
      ${rooms.map(r => r.stats).join("")}` : ""}
    <p class="empty">${esc(summary)}</p>
    ${supply.attrs.feedback_blocked_reason ? `<p class="empty">${esc(supply.attrs.feedback_blocked_reason)}</p>` : ""}</details>`;
}

const PROBES = "sensor.cp_return_temperature";
const BURNER = "sensor.cp_last_burn_duration";
const SUGGESTION = "sensor.cp_suggested_supply_temp";
// Older backends expose only the continuous suggestion. A null executable
// value on newer versions means there is no confirmed usable setting.
function suggestedTemp(item) {
  if (item.state === null || (item.attrs.quality && item.attrs.quality !== "valid")) return "—";
  if (!Object.hasOwn(item.attrs, "executable_suggested")) return temp(item.state, 0);
  const value = num(item.attrs.executable_suggested);
  return value === null ? "—" : format(value, "°C");
}
const probeValue = side => side?.usable === true ? num(side.value) : null;
function probeRow(states) {
  const pair = states[PROBES];
  const attrs = pair?.attributes;
  if (!attrs?.supply?.entity_id && !attrs?.return?.entity_id) return "";
  const delta = entity(states, "sensor.cp_delta_t");
  const value = side => temp(pair.state === "unavailable" ? null : probeValue(side), 1);
  return `<div class="probes">
    ${attrs.supply?.entity_id ? `<button data-entity="${PROBES}">供水实测 <b class="supply-temp">${value(attrs.supply)}</b></button>` : ""}
    ${attrs.return?.entity_id ? `<button data-entity="${PROBES}">回水实测 <b class="return-temp">${value(attrs.return)}</b></button>` : ""}
    ${attrs.supply?.entity_id && attrs.return?.entity_id ? `<button ${delta.link}>温差 ΔT <b>${temp(delta.state, 1)}</b></button>` : ""}
  </div>`;
}

const reminderReasons = {
  reminder_unavailable:"暂时无法判断是否需要开暖",
  no_rooms:"尚未配置采暖房间",
  room_unavailable:"有房间的地暖开关状态未知",
  missing_temperature:"有房间缺少室温读数",
  forecast_unavailable:"暂时无法读取天气预报",
  forecast_incomplete:"明后天的最高温预报不完整",
  unsupported_unit:"温度单位无法识别",
  boiler_unavailable:"暂时无法确认锅炉采暖状态",
};

function heatingReminder(hass, heat, system) {
  const {heating_reminder:r, heating_controls:c} = heat.attrs;
  if (!r || hass.connected === false || (c && c.phase !== "idle")) return "";
  if (r.status === "dismiss_failed") {
    return '<p class="heating-reminder" role="status">旧的开暖通知未能撤下，请忽略</p>';
  }
  if (c?.on) return "";
  const warning = r.notification_error ? "<strong>HA 通知异常，提醒仅在此显示</strong>" : "";
  if (r.status === "insufficient") {
    const reason = Object.hasOwn(reminderReasons, r.reason) ? reminderReasons[r.reason] : "暂无有效数据";
    return `<p class="heating-reminder" role="status">开暖提醒暂停 · ${reason}${warning}</p>`;
  }
  const highs = [num(r.tomorrow_high), num(r.day_after_high)];
  if (r.status !== "suggest" || highs.includes(null)) return "";
  // Compare calendar dates in HA's zone, including when the browser is abroad.
  const clock = new Intl.DateTimeFormat("en", {timeZone:hass.config?.time_zone,
    year:"numeric", month:"numeric", day:"numeric", hour:"numeric", hourCycle:"h23"});
  const {year,month,day,hour} = Object.fromEntries(clock.formatToParts().map(p => [p.type, Number(p.value)]));
  const date = n => new Date(Date.UTC(year, month - 1, day + n)).toISOString().slice(0,10);
  if (r.tomorrow !== date(1) || r.day_after !== date(2)) return "";

  const current = num(system.attrs.current_temperature);
  const unit = system.attrs.temperature_unit || hass.config?.unit_system?.temperature;
  const average = current === null ? "" :
    `<span>全屋平均 ${temp(unit === "°F" ? (current-32)*5/9 : current)}，</span>`;
  const high = n => temp(n, Number.isInteger(n) ? 0 : 1);
  return `<p class="heating-reminder suggest" role="status">
    <strong>建议${hour >= 18 ? "今晚" : "今天"}开地暖</strong>
    ${average}<span>明天最高 ${high(highs[0])}，</span><span>后天最高 ${high(highs[1])}。</span>${warning}</p>`;
}

function dashboard(hass, controls, report, readError) {
  const {states} = hass;
  const get = id => entity(states, id);
  const heat = get("sensor.cp_heating_state");
  const system = get("climate.cp_system_thermostat");
  const season = get("switch.cp_heating_season");
  const mode = get("select.cp_control_mode");
  const zones = get("sensor.cp_active_zones");
  const outside = get("sensor.cp_outdoor_temperature");
  const supply = entity(states, SUGGESTION, true);
  const boiler = get("sensor.cp_supply_temperature");
  const active = heat.state === "heating";
  const rooms = [];
  for (const id of Object.keys(states)) {
    const match = /^sensor\.cp_(.+)_effective_setpoint$/.exec(id);
    if (!match) continue;
    const key = states[id].attributes?.zone_id || match[1];
    if (report?.rooms && Object.hasOwn(report.rooms,key)) {
      rooms.push(room(hass, id, match[1], controls, report.rooms[key]));
    }
  }
  const reminder = heatingReminder(hass, heat, system);
  const phase = heat.attrs.heating_controls?.phase;
  const issue = report?.items?.[0];
  const failure = readError || report?.error;
  const priority = phase && phase !== "idle" ? controls ? "" :
    `<p class="advisor" role="status">${esc(phases[phase])}</p>` :
    reminder || (failure || issue ? `<p class="advisor" role="status"><b>${esc(failure || issue.summary)}</b>${failure ? "" : esc(issue.advice)}</p>` : "");
  const full = heat.attrs.supply_summary || supply.attrs.summary;
  const suggested = suggestedTemp(supply);
  const readback = supply.attrs.supply_readback_mismatch ? "回读未确认，暂停自动调温" :
    supply.attrs.supply_readback_pending ? "等待锅炉回读" : "";
  const caption = num(supply.attrs.base_suggested) === null ? esc(full || "暂无供水建议") :
    `室外 ${temp(supply.attrs.outdoor ?? outside.state, 1)} → 曲线 ${temp(supply.attrs.base_suggested, 1)} → 建议 <b>${suggested}</b>`;
  return `<div class="top">
    <section class="card">
      <h2>实时决策与运行时间线</h2>
      <div class="headline">${icon("fire", active ? "fire" : "")}
        <div><h3>${esc(demandText(report?.overview) || (heat.state ? label(heat.state) : "采暖状态不可用"))}</h3>
        <button class="supply" ${supply.link} title="${esc(full)}">${caption}${readback ? " · " + readback : ""}</button></div>
      </div>
      ${priority}
      ${rooms.map(r => r.row).join("") || '<p class="empty">暂无可用房间</p>'}
      <div class="history"><h3>最近动态</h3><div class="timeline" tabindex="0">${timeline(report?.timeline)}</div></div>
    </section>
    <section class="card overview">
      <h2>系统总览</h2>
      <div class="tiles">
        ${tile(heat, "采暖状态", "radiator", label(heat.state), active ? "active" : "")}
        ${tile(system, "全屋采暖总览", "thermometer", temp(system.attrs.temperature, 1))}
        ${tile(season, "采暖季", "calendar", label(season.state), season.state === "on" ? "good" : "")}
        ${tile(mode, "控制模式", "sliders", label(mode.state))}
        ${tile(zones, "需求分区数", "layers", format(zones.state))}
        ${tile(outside, "室外温度", "thermometer", temp(outside.state))}
        ${tile(supply, "建议供水温度", "water", suggested)}
        ${tile(boiler, "锅炉设定水温", "flame", temp(boiler.state))}
      </div>
      ${probeRow(states)}
    </section>
  </div>
  ${rooms.length ? `<div class="rooms">${rooms.map(r => r.card).join("")}</div>` : ""}
  <section class="card curves"><div class="chart-body">
    <div class="row"><h2>采暖曲线</h2>
      <div class="tabs"><button id="history">近 24 小时</button><button id="weather">天气补偿</button></div>
    </div>
    <div class="chart" aria-live="polite"></div></div>
  </section>
  ${analysis(hass, full, rooms, supply, report)}`;
}


const chartCSS = `
  .probes,.tabs,.legend { display: flex; align-items: center; flex-wrap: wrap }
  .probes { margin-top: 8px; justify-content: space-evenly; border-radius: 10px; background: var(--strip); padding: 3px; gap: 2px 10px }
  .probes button { padding: 3px 0; color: var(--muted); font-size: 12px }
  .probes b,.legend b { color: var(--ink) }
  .probes .supply-temp { color: var(--amber) }
  .probes .return-temp { color: var(--return-water) }
  .overview .probes b { font-size: 13px }
  .curves .row { justify-content: space-between; flex-wrap: wrap }
  .tabs { padding: 2px; background: var(--soft); border-radius: 12px }
  .tabs button { padding: 4px 10px; border-radius: 9px; color: var(--muted); font-size: 12px }
  .tabs [aria-pressed=true] { background: var(--surface); color: var(--ink); box-shadow: 0 1px 4px #18202A15; font-weight: 600 }
  .legend { gap: 4px 16px; margin-top: 6px }
  .legend,.chart p { font-size: 12px; color: var(--muted) }
  .legend i { display: inline-block; width: 18px; border-top: 3px solid var(--amber); vertical-align: middle; margin-right: 6px }
  .legend .back { border-color: var(--secondary-line, var(--jade)) }
  .curves { --secondary-line: var(--return-water); --burn-fill: rgb(239 68 68 / 18%); padding-block: 8px }
  .legend .burn { border-top: 9px solid var(--burn-fill) }
  .chart svg { display: block; width: 100%; height: auto; color: var(--muted); font: 11px system-ui,sans-serif }
  .chart .empty { padding-top: 10px }
  @container pilot (min-width: 871px) {
    .chart-body { display: grid; grid-template-columns: auto 1fr auto; gap: 0 18px; align-items: center }
    .curves .row,.chart { display: contents }
    .curves h2 { grid-area: 1/1 }
    .tabs { grid-area: 1/3 }
    .legend { grid-area: 1/2; margin: 0 }
    .chart svg,.chart p { grid-column: 1/-1 }
  }
  @container pilot (max-width:490px) {
    .tabs button { padding: 6px 9px; font-size: 13px }
    .curves .row { gap: 8px }
    .probes button { display: grid; gap: 2px; font-size: 12px; text-align: center }
    .legend { font-size: 12px; gap: 6px 12px }
  }
`;

const DAY = 86400;
function historySeries(data, start, end) {
  const supply = [], back = [], burns = [];
  for (const row of data[PROBES] || []) {
    const at = Math.max(start, row.lu);
    const attrs = row.s === "unavailable" ? null : row.a;
    supply.push([at, probeValue(attrs?.supply)]);
    back.push([at, probeValue(attrs?.return)]);
  }
  const rows = data[BURNER] || [];
  // Recorder can stamp a copied state at the window boundary. Only the
  // observed ignition and its validity deadline establish a heating interval.
  rows.forEach((row, index) => {
    const a = row.a;
    if (row.s === "unavailable" || a?.quality !== "valid" || a.burning !== true || a.kind !== "heating") return;
    const since = Date.parse(a.heating_started_at) / 1000;
    const until = Date.parse(a.heating_valid_until) / 1000;
    const left = Math.max(start, row.lu, since);
    const right = Math.min(end, rows[index + 1]?.lu ?? end, until);
    if (!(right > left)) return;
    const previous = burns.at(-1);
    if (previous?.[1] === left && previous[2] === since) previous[1] = right;
    else burns.push([left, right, since]);
  });
  return {supply, back, burns};
}

function plot(width, start, end, lines, burns, tick, marker, preview = false) {
  const height = preview ? 116 : width < 800 ? 155 : 110;
  let low = Infinity, high = -Infinity;
  for (const series of lines) {
    for (const [, y] of series) {
      if (y === null) continue;
      low = Math.min(low, y);
      high = Math.max(high, y);
    }
  }
  const measured = Number.isFinite(low);
  if (measured) {
    low = Math.floor(low) - 1;
    high = Math.ceil(high) + 1;
  }
  const w = Math.max(220, width);
  const x = t => 44 + (w - 70) * (t - start) / (end - start);
  const y = v => 10 + height * (high - v) / (high - low);
  const parts = [`<svg viewBox="0 0 ${w} ${height + 34}" aria-hidden="true" fill="currentColor">`];
  for (const [a,b] of burns) {
    parts.push(`<rect x="${x(a)}" y="10" width="${Math.max(1,x(b)-x(a))}" height="${height}" fill="var(--burn-fill)"/>`);
  }
  if (measured) {
    for (let i = 0; i <= 4; i++) {
      const v = low + (high-low)*i/4;
      parts.push(`<path d="M44 ${y(v)}H${w-26}" stroke="var(--line)"/>
        <text x="36" y="${y(v)+4}" text-anchor="end">${Number(v.toFixed(1))}°</text>`);
    }
  }
  const ticks = w < 300 ? 3 : w < 500 ? 4 : preview ? 5 : 8;
  for (let i=0; i<=ticks; i++) {
    const t = start + (end-start)*i/ticks;
    parts.push(`<text x="${x(t)}" y="${height + 27}" text-anchor="middle">${esc(tick(t))}</text>`);
  }
  lines.forEach((series, i) => {
    let path = "", drawing = false;
    for (const [t,v] of series) {
      if (v === null) { drawing = false; continue; }
      const point = `${x(t).toFixed(1)} ${y(v).toFixed(1)}`;
      path += drawing ? `L${point}` : `M${point}l0 0`;
      drawing = true;
    }
    parts.push(`<path d="${path}" fill="none" stroke="${i ? "var(--secondary-line, var(--jade))" : "var(--amber)"}"
       stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>`);
  });
  if (marker && marker[0] >= start && marker[0] <= end && marker[1] >= low && marker[1] <= high) {
    parts.push(`<circle cx="${x(marker[0])}" cy="${y(marker[1])}" r="5" fill="${marker[2] ? "var(--jade)" : "var(--amber)"}" stroke="var(--surface)" stroke-width="2"/>`);
  }
  return parts.join("") + "</svg>";
}

function weatherChart(item, width) {
  const {weather_curve: curve, outdoor, feedback_trim, quality} = item.attrs;
  if (item.attrs.reason_codes?.includes("invalid_curve")) {
    return '<p class="empty">曲线参数无效，请核对冷天和暖天的温度设置。</p>';
  }
  const pts = curve?.points;
  if (!Array.isArray(pts) || pts.length < 2) return '<p class="empty">暂无天气补偿曲线</p>';
  const marker = quality === "valid" && num(outdoor) !== null && num(item.state) !== null
    ? [num(outdoor), num(item.state)] : null;
  const bound = item.attrs.reason_codes?.includes("no_supply_slot") ? " · 无可执行档位" :
    item.attrs.at_floor ? " · 已到最低档" : item.attrs.at_ceiling ? " · 已到最高档" : "";
  const status = marker ? `室外 ${temp(marker[0], 1)} → 建议 <b>${suggestedTemp(item)}</b>${bound}` : "当前室外读数不可用";
  return `<div class="legend"><span><i></i>${curve.night ? "夜间" : "日间"}建议供水</span>
      <span>${status}</span><span>室温微调 ${temp(feedback_trim, 1)}</span></div>
    ${plot(width, pts[0][0], pts.at(-1)[0], [pts], [], t => temp(Number(t.toFixed(1))), marker)}
    <p>横轴为室外温度，纵轴为建议供水温度，已计入当前偏移和限温。</p>`;
}

// Match the boiler's legal steps within the configured range. Never clamp
// back to a non-executable boundary (e.g. a 42.5°C limit on a 1°C grid).
function snapSupply(value, low, high, step, origin) {
  if (![value, low, high, step, origin].every(Number.isFinite) || step <= 0 || low > high) return null;
  const index = v => Number(((v - origin) / step).toFixed(9));
  const first = Math.ceil(index(low)), last = Math.floor(index(high));
  if (first > last) return null;
  const chosen = Math.min(last, Math.max(first, Math.floor(index(value) + .5)));
  return Number((origin + chosen * step).toFixed(9));
}

// Preview only. Follow the same two anchors, offsets and bends as sensor._weather_curve.
function curvePreview(draft, saved, attrs, width, invalid) {
  const {outdoor_design:cold, outdoor_stop:warm, supply_design:hot, supply_eco:eco,
    supply_min:min, supply_max:max, night_offset:night, weather_feedback_max_trim:limit} = draft;
  const warning = message => `<strong>曲线预览</strong><p role="status">${message}</p>`;
  if (invalid) return warning("请补全参数并检查输入范围和步长。");
  if (warm <= cold) return warning("暖天室外温度需高于冷天室外温度。");
  if (min >= max) return warning("供水温度下限需低于上限。");
  if (hot < eco) return warning("冷天供水温度不能低于暖天供水温度。");
  if ([hot, eco].some(v => v < min || v > max)) return warning("冷天和暖天供水温度都需在供水上下限内。");

  const sameSource = draft.outdoor_temperature_entity === saved.outdoor_temperature_entity;
  const sameBoiler = draft.boiler_entity === saved.boiler_entity;
  const outdoor = sameSource && attrs.quality === "valid" ? num(attrs.outdoor) : null;
  const sameCurve = ["outdoor_design", "outdoor_stop", "supply_design", "supply_eco", "supply_min", "supply_max", "night_offset"]
    .every(key => draft[key] === saved[key]);
  const trim = sameBoiler && sameCurve && draft.weather_feedback_enabled && outdoor !== null
    ? Math.max(-limit, Math.min(limit, num(attrs.feedback_trim) ?? 0)) : 0;
  const origin = num(attrs.device_min), ceiling = num(attrs.device_max), step = num(attrs.device_step);
  const ready = sameBoiler && origin !== null && ceiling !== null && step > 0;
  const low = ready ? Math.max(min, origin) : min;
  const high = ready ? Math.min(max, ceiling) : max;
  if (ready && snapSupply(low, low, high, step, origin) === null) {
    return warning("供水限值内没有锅炉可用档位，请检查设备范围与步长。");
  }
  const slope = (eco - hot) / (warm - cold);
  if (!Number.isFinite(slope)) return warning("请检查冷天和暖天的室外温度差。");
  const start = Math.min(-20, cold, outdoor ?? cold);
  const end = Math.max(30, warm, outdoor ?? warm);
  const supply = (x, offset) => Math.max(min, Math.min(max, hot + slope*(x-cold) + offset + trim));
  function line(offset) {
    const points = new Set([start, cold, warm, end]);
    if (outdoor !== null) points.add(outdoor);
    if (slope) {
      for (const bound of [min,max]) {
        const bend = cold + (bound - hot - trim - offset) / slope;
        if (bend > start && bend < end) points.add(bend);
      }
    }
    return [...points].sort((a,b) => a-b).map(x => [x,supply(x,offset)]);
  }
  const lines = night ? [line(0), line(night)] : [line(0)];
  const isNight = attrs.weather_curve?.night === true;
  const marker = outdoor === null ? null : [outdoor, supply(outdoor, isNight ? night : 0), isNight && night !== 0];
  const slot = marker && ready ? format(snapSupply(marker[1], low, high, step, origin), "°C") : "待核对设备";
  const status = marker
    ? `<span>室外 ${temp(outdoor)} → ${isNight ? "夜间" : "日间"}曲线 ${temp(marker[1])}</span>
       <span>→ 可执行档位 <b>${slot}</b> · 室温微调 ${temp(trim)}</span>`
    : "当前室外读数不可用，仅展示基础曲线";
  return `<div class="legend"><strong>曲线预览</strong><span><i></i>${night ? "日间" : "日夜相同"}</span>
    ${night ? '<span><i class="back"></i>夜间</span>' : ""}</div>
    ${plot(width, start, end, lines, [], x => Number(x.toFixed(1)) + "°", marker, true)}
    <p aria-live="polite">${status}</p>`;
}

function historyChart(history, width, zone, confirmed) {
  if (!history || history.message) return `<p class="empty">${esc(history?.message || "正在读取采暖历史…")}</p>`;
  const {supply, back, end} = history;
  const from = Date.parse(confirmed) / 1000;
  const burns = history.burns.filter(([, , started]) => started >= from);
  const hasSupply = supply.some(p => p[1] !== null);
  const hasBack = back.some(p => p[1] !== null);
  const clock = new Intl.DateTimeFormat("zh-CN", {hour:"2-digit", minute:"2-digit", timeZone:zone, hour12:false});
  const legend = [
    hasSupply && '<span><i></i>供水实测</span>',
    hasBack && '<span><i class="back"></i>回水实测</span>',
    burns.length && '<span><i class="burn"></i>采暖燃烧时段</span>',
  ].filter(Boolean).join("");
  if (!legend) return '<p class="empty">近 24 小时暂无供回水实测或可核实的采暖燃烧记录</p>';
  return `<div class="legend">${legend}</div>
    ${plot(width, end-DAY, end, [supply, back], burns, t => clock.format(t*1000))}
    <p>${!hasSupply && !hasBack ? "暂无有效水温记录。" : ""}
       ${burns.length ? "阴影仅标出确认用途后的采暖燃烧时段，未标处可能缺少记录。" : "暂无可核实的采暖燃烧历史。"}</p>`;
}



const settingsCSS = `
  [hidden] { display: none !important }
  #back { margin-left: auto; color: var(--muted); font-size: 13px; padding-block: 10px }
  #settings,.actions button,.room-tools button,#add-zone { border-radius: 10px; border: 1px solid var(--line);
    padding: 6px 10px; font-size: 13px; background: var(--surface); font-weight: 600 }
  #settings { margin-left: auto; display: flex; align-items: center; gap: 8px; color: var(--icon) }
  .settings { grid-template-columns: minmax(0,1fr); align-items: start; padding-top: 0; gap: 16px }
  .settings > .card { border-radius: 14px; padding: 18px 20px }
  .settings nav { display: flex; gap: clamp(8px,3.4cqw,52px); border-bottom: 1px solid var(--line);
    padding-inline: 16px; align-items: stretch; background: var(--canvas) }
  .settings nav button { padding: 13px 5px 11px; font-size: 15px; white-space: nowrap;
    border-bottom: 3px solid transparent; font-weight: 500 }
  .settings nav button:hover { color: var(--hot) }
  .settings nav button[aria-current=true] { color: var(--hot); border-color: var(--amber); font-weight: 700 }
  header:has(#back:not([hidden])) { background: var(--canvas); z-index: 3 }
  #brand { font-size: 19px; font-weight: 700; letter-spacing: -.5px; padding-right: 18px;
    border-right: 1px solid var(--outline); margin-right: 8px; line-height: 1.15 }
  .bar:has(#brand) { height: 55px }
  .bar .heading-logo { width: 25px; height: 25px; color: var(--hot) }
  .segments { display: flex; border-radius: 9px; border: 1px solid var(--outline); background: var(--surface) }
  .settings .segments button { text-align: center; border-radius: 8px; padding: 7px 15px; font-size: 14px;
    flex: 1; white-space: nowrap; color: var(--ink); border: 1px solid transparent; margin: -1px }
  .segments button + button { box-shadow: -1px 0 0 var(--line) }
  .segments button:hover { background: var(--strip) }
  .settings .segments button[aria-pressed=true] { background: var(--warm); color: var(--hot);
    font-weight: 650; border-color: var(--edge); box-shadow: none; z-index: 1 }
  .strategy-tabs { margin-right: auto }
  .settings .strategy-tabs button { padding-inline: 20px }
  .settings .companion-fields { border-top: 1px solid var(--line); padding-top: 18px; margin-top: 16px }
  .companion-fields h2 { font-size: 20px; margin-bottom: 12px }
  .companion-grid { display: grid; grid-template-columns: 43fr 57fr; gap: clamp(16px,3cqw,34px); align-items: stretch }
  .companion-controls { display: grid; align-content: space-between; gap: 18px; padding: 8px 0 }
  .settings .companion-controls :is(label,.control-title) { font-weight: 650; font-size: 16px; display: block; margin-bottom: 8px }
  .settings .companion-controls :is(select,input,.segments button) { min-height: 42px; font-size: 15px }
  .settings .companion-controls .segments button { padding-inline: 4px }
  .settings .companion-controls .segments [aria-pressed=true] { border-color: var(--amber) }
  .companion-controls .segments [aria-pressed=true]::after { content: " ✓" }
  .settings .companion-caption,.companion-preview p { margin-top: 6px; font-size: 13px }
  .companion-select { position: relative }
  .companion-select svg { position: absolute; top: 50%; left: 13px; transform: translateY(-50%);
    color: var(--muted); width: 22px; height: 22px; pointer-events: none }
  .settings .companion-select select { padding-left: 43px }
  .cap-stepper { display: grid; grid-template-columns: 52px 1fr 52px; align-items: stretch; border-radius: 9px;
    border: 1px solid var(--outline); background: var(--surface) }
  .settings .cap-stepper input { text-align: center; border: 0; font-size: 18px; font-weight: 650;
    appearance: textfield; width: 4.5em; padding: 2px 0 2px 1.5em }
  .cap-stepper input::-webkit-inner-spin-button,.cap-stepper input::-webkit-outer-spin-button { appearance: none }
  .cap-stepper span { display: flex; align-items: center; justify-content: center; font-size: 17px; font-weight: 650 }
  .cap-stepper button { text-align: center; font-size: 22px; color: var(--muted); border-right: 1px solid var(--outline) }
  .cap-stepper button:last-child { border-right: 0; border-left: 1px solid var(--outline) }
  .cap-stepper button:enabled:hover { color: var(--hot); background: var(--warm) }
  .cap-stepper button:disabled { opacity: .45 }
  .companion-preview { display: grid; align-content: center; gap: 12px; padding: 15px 20px;
    background: color-mix(in srgb,var(--warm) 46%,var(--surface)); border-radius: 12px }
  .settings .companion-preview h3 { display: flex; align-items: center; justify-content: space-between;
    font-size: 17px; border: 0; padding: 0 }
  .companion-preview h3 span { color: var(--hot); font-size: 13px; font-weight: 500; background: var(--warm);
    border-radius: 14px; padding: 3px 10px }
  .companion-preview svg { width: 100%; height: auto; max-width: 570px; margin-inline: auto;
    --wall: color-mix(in srgb,var(--ink) 60%,var(--surface)); --heated: color-mix(in srgb,var(--warm) 75%,var(--edge)) }
  .companion-preview svg text { font-size: 21px; font-weight: 650; fill: var(--ink); text-anchor: middle }
  .companion-preview svg .plan-state { font-size: 17px; font-weight: 500; fill: var(--muted) }
  .companion-preview svg .plan-on { fill: var(--hot); font-weight: 650 }
  .settings .companion-preview p { text-align: center; margin-top: 0; font-size: 14px }
  .companion-preview .plan-placeholder { padding: 34px 0 }
  .companion-fields details { margin-top: 18px; border: 1px solid var(--outline); border-radius: 10px }
  .companion-fields summary { padding: 11px 14px; display: flex; gap: 10px; align-items: center; font-weight: 650; font-size: 15px }
  .companion-fields summary::-webkit-details-marker { display: none }
  .companion-fields summary::after { content: ""; margin-left: auto; width: 8px; height: 8px; transform: translateY(-2px) rotate(45deg);
    border: solid var(--muted); border-width: 0 1.5px 1.5px 0 }
  .companion-fields details[open] summary::after { transform: translateY(2px) rotate(225deg) }
  .companion-fields summary svg { color: var(--muted); width: 20px; height: 20px }
  .settings .companion-advanced { display: grid; grid-template-columns: 1fr 1fr; padding: 0 16px 16px; gap: 14px }
  .companion-advanced .fields { grid-template-columns: 1fr 1fr }
  .settings .companion-advanced label { font-size: 13px; overflow-wrap: anywhere }
  .settings .companion-advanced input[type=checkbox] { accent-color: var(--hot) }
  .companion-triggers { display: flex; flex-wrap: wrap; gap: 2px 18px; margin-block: 6px }
  .settings .companion-note { margin-top: 12px; color: var(--hot); font-size: 13px }
  .settings .companion-note:empty { display: none }
  .settings-head + p { margin: 10px 0 }
  .settings .day-head { display: flex; gap: 12px; align-items: center; justify-content: space-between; margin-bottom: 14px }
  .settings .day-head h2 { font-size: 20px }
  .day-head .segments { width: min(330px,100%) }
  .settings .day-head .segments button { padding-inline: 5px }
  .settings .day-grid .data-source > label > select { min-height: 37px }
  .settings .room-editor .sun-exposure input { accent-color: var(--hot) }
  .settings .day-banner { border-radius: 9px; background: var(--warm); padding: 13px 16px; line-height: 1.6;
    display: flex; align-items: center; gap: 10px; font-size: 14px; flex-wrap: wrap }
  .day-banner svg { width: 23px; height: 23px; color: var(--hot) }
  .day-banner span { flex: 1 1 280px }
  .day-banner b,.day-rooms b { color: var(--hot); font-weight: 700 }
  .day-banner b { font-size: 17px }
  .day-grid { margin: 20px 0 10px; display: grid; grid-template-columns: minmax(0,41fr) minmax(0,59fr); gap: 24px }
  .day-grid > div + div { border-left: 1px solid var(--line); padding-left: 24px }
  .settings .day-grid h3 { padding: 0; margin-bottom: 14px; border: 0; font-size: 16px }
  .day-grid .data-source { display: grid; gap: 13px; align-content: start }
  .day-grid .data-source h3 { margin: 0 }
  .day-grid .data-source > label,.day-grid .threshold { display: grid; grid-template-columns: 6.5em 1fr; align-items: center;
    font-size: 14px; font-weight: 500; gap: 8px }
  .day-grid .threshold { grid-template-columns: 1fr auto; margin-top: 16px; border-top: 1px solid var(--line); padding-top: 14px }
  .day-grid .threshold input { width: 104px; text-align: center }
  .day-grid select { min-height: 37px }
  .day-grid details { border-top: 1px solid var(--line); padding-top: 14px }
  .day-grid summary { font-weight: 650; font-size: 14px }
  .day-grid .fields { grid-template-columns: 1fr 1fr; margin-top: 12px }
  .day-grid .table-caption { margin-top: 20px; display: flex; align-items: baseline; gap: 10px; justify-content: space-between }
  .settings table { width: 100%; border-collapse: collapse; table-layout: fixed; font-size: 14px }
  .settings th,.settings td { border-bottom: 1px solid var(--line); text-align: center; padding: 9px 4px; overflow-wrap: anywhere }
  .settings th { color: var(--muted); font-size: 12px; font-weight: 550 }
  .settings :is(th,td):first-child { text-align: left }
  .settings table input { text-align: center; padding: 4px 2px }
  .day-rooms small { display: block }
  .day-rooms td:first-child,.day-rooms th:first-child { width: 25% }
  .settings .day-grid .day-readings { display: flex; flex-wrap: wrap; gap: 6px 20px;
    padding: 12px 0; border-block: 1px solid var(--line); font-size: 13px; color: var(--muted) }
  .day-readings b { font-weight: 600; color: var(--ink) }
  .day-rooms td { font-variant-numeric: tabular-nums }
  .settings .day-reason strong { font-weight: 600 }
  .slot-editor .slot-tools { margin-block: 4px }
  .day-reason { background: var(--warm); padding: 10px 12px; margin-top: 12px; border-radius: 8px }
  .settings .day-reason p { color: var(--ink); line-height: 1.7 }
  .settings .matrix td { padding-block: 4px }
  .settings .matrix td:first-child { font-size: 13px }
  .matrix th:first-child { width: 30% }
  .settings .matrix .selected input { background: var(--warm); border-color: var(--amber); color: var(--hot); font-weight: 650 }
  .settings .inline-link { color: var(--hot); font-size: 13px; text-decoration: underline; text-underline-offset: 3px }
  .slot-list { display: grid; gap: 5px }
  .slot-line { display: grid; align-items: center; grid-template-columns: minmax(83px,1fr) minmax(84px,1.08fr) minmax(48px,.74fr) 22px; gap: 5px }
  .settings .slot-line :is(input,select) { padding: 3px 4px; font-size: 12px; min-height: 32px }
  .settings .slot-line input[type=time]::-webkit-calendar-picker-indicator { margin: 0; padding: 0 }
  .slot-line button { text-align: center; font-size: 18px; color: var(--muted) }
  .slot-head { font-size: 11px; color: var(--muted) }
  .slot-tools { display: flex; align-items: center; justify-content: space-between; gap: 8px }
  .slot-tools button { font-size: 12px; font-weight: 600; color: var(--hot) }
  .settings .sun-exposure { display: flex; align-items: center; gap: 6px; font-weight: 500 }
  .sun-exposure input { accent-color: var(--amber) }
  .settings .sun-exposure input:disabled { opacity: .55 }
  .slot-list .slot-error { margin: 4px 0; color: var(--overheat) }
  .settings .slot-note { color: var(--hot); margin-top: 4px }
  .settings .actions { padding-top: 14px; margin-top: 16px }
  .settings .actions button { min-width: 82px; text-align: center; padding: 8px 12px; font-size: 14px }
  .settings .actions #save { color: white; background: #c75003; border-color: #c75003 }
  .settings .actions #save:disabled { opacity: .55 }
  .settings-head { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; margin-bottom: 3px }
  .settings-head h2 { margin-right: auto }
  .settings-head button { font-size: 12px; color: var(--muted); padding: 3px 4px }
  #show-hints { display: flex; align-items: center; gap: 5px }
  #show-hints::after { content: ""; border-radius: 12px; width: 26px; height: 15px;
    background: radial-gradient(circle at 7.5px center,var(--surface) 5px,transparent 6px) var(--outline) }
  #show-hints[aria-checked=true]::after { background-position: 11px 0; background-color: var(--ink) }
  #reset-defaults { border-left: 1px solid var(--line); padding-left: 12px }
  .diagnostic-badge { display: inline-block; padding: 2px 7px; border-radius: 10px; margin-left: 6px;
    font-size: 11px; vertical-align: middle; color: var(--muted); background: var(--soft); font-weight: 500 }
  .settings.no-hints :is(.hint,.day-help) { display: none }
  .settings .day-help { margin-top: 8px }
  .settings .hint { font-size: 11px; font-weight: 400; line-height: 1.35 }
  .settings .range,.settings label { display: grid; align-content: start; gap: 3px; color: var(--ink); font-size: 12px; font-weight: 600 }
  .range .row { gap: 7px }
  .settings h3 small { font-weight: 400 }
  .curve-editor { display: grid; grid-template-columns: minmax(0,44fr) minmax(0,56fr); gap: 16px; align-items: center }
  .curve-preview { padding: 9px 12px; background: var(--strip); border-radius: 12px }
  .curve-preview .legend { margin: 0; gap: 4px 12px }
  .curve-preview b { color: var(--ink) }
  .curve-preview .legend strong { color: var(--ink); margin-right: auto }
  .curve-preview svg { display: block; width: 100%; height: auto; color: var(--muted); font-size: 11px }
  .settings .curve-preview p { margin-top: 3px }
  .curve-preview p span { display: inline-block }
  .curve-fields,.feedback { grid-template-columns: repeat(2,minmax(0,1fr)) }
  .settings .feedback { border-top: 1px solid var(--line); padding-top: 8px; align-items: center }
  @container pilot (max-width:840px) {
    .curve-editor { grid-template-columns: 1fr; gap: 9px }
  }
  .settings p,.settings small { font-size: 12px; color: var(--muted); overflow-wrap: anywhere }
  .settings .error { color: var(--ink); font-weight: 600; border-left: 3px solid var(--ink); padding: 6px 12px; margin-block: 10px }
  .settings .error:empty { display: none }
  .settings fieldset { padding: 0; border: 0; margin: 10px 0 0; width: 100%; min-inline-size: 0 }
  .settings .fields,.zone-list { display: grid; gap: 9px 12px; align-items: start }
  .settings fieldset.fields { grid-template-columns: repeat(auto-fit,minmax(min(100%,260px),1fr)) }
  .settings h3 { grid-column: 1/-1; padding-top: 9px; border-top: 1px solid var(--line) }
  .presets { display: grid; grid-template-columns: repeat(3, minmax(0,1fr)); gap: 8px }
  .presets button { display: grid; gap: 3px; padding: 7px 10px; font-size: 12px;
    border: 1px solid var(--line); border-radius: 10px; font-variant-numeric: tabular-nums }
  .presets strong { font-size: 13px; margin-right: 7px; color: var(--ink) }
  .presets button[aria-pressed=true] { background: var(--soft); border-color: var(--icon) }
  .presets button[aria-pressed=true] strong::before { content: "✓ " }
  .presets button:enabled:hover { border-color: var(--icon) }
  .presets button:disabled { border-style: dashed; color: var(--muted) }
  .settings input,.settings select,.settings textarea { border: 1px solid var(--outline); padding: 5px 8px;
    border-radius: 8px; color: var(--ink); background: var(--surface); width: 100%; font: inherit; font-size: 13px; font-weight: 400; min-height: 31px }
  .settings select { text-overflow: ellipsis }
  .settings input:focus,.settings select:focus,.settings textarea:focus { outline: 2px solid var(--icon); outline-offset: 1px }
  .settings .toggle > span { display: flex; gap: 6px; align-items: center; min-height: 23px }
  .settings .toggle small { padding-left: 21px }
  .settings input[type=checkbox] { accent-color: var(--ink); width: 15px; height: 15px; min-height: 0; margin: 0; flex: none }
  .settings .wide,.settings small,.room-tools { grid-column: 1/-1 }
  .settings textarea { resize: vertical; line-height: 1.4 }
  .zone-list { grid-template-columns: repeat(auto-fit,minmax(min(100%,290px),1fr)); gap: 10px }
  .room-editor { display: grid; gap: 12px; padding: 14px; border: 1px solid var(--line); border-radius: 14px }
  .room-editor strong { font-size: 15px; overflow-wrap: anywhere }
  .room-editor details { border-top: 1px solid var(--line) }
  .room-editor summary { padding: 10px 0 1px; font-size: 12px; color: var(--muted); font-weight: 500 }
  .room-editor details[open] summary { padding-bottom: 12px; color: var(--ink) }
  .room-editor .fields { grid-template-columns: repeat(2,minmax(0,1fr)); gap: 10px 8px }
  .room-editor textarea { font-variant-numeric: tabular-nums; line-height: 1.7 }
  .schedule-presets { display: flex; flex-wrap: wrap; gap: 5px }
  .schedule-presets button { flex: 1; font-size: 12px; text-align: center; min-height: 31px;
    padding: 4px 5px; border-radius: 8px; border: 1px solid var(--line); white-space: nowrap }
  .schedule-presets button:hover,.schedule-presets button[aria-pressed=true] {
    background: var(--soft); border-color: var(--icon) }
  .schedule-presets button[aria-pressed=true] { font-weight: 650 }
  .room-tools { margin-top: 3px; border-top: 1px solid var(--line); padding-top: 10px }
  .help-field { position: relative }
  .no-hints .help-field :is(label,.range) { padding-top: 2px; gap: 5px }
  .no-hints .help-field label > span { padding-right: 21px }
  .field-help { display: none; position: absolute; right: -4px; top: -1px;
    width: 24px; height: 24px; place-items: center; color: var(--muted); border-radius: 50% }
  .field-help::before { content: "?"; display: grid; place-items: center; width: 13px; height: 13px;
    border: 1px solid currentColor; border-radius: 50%; font: 600 11px/1 system-ui }
  .no-hints .field-help { display: grid }
  .field-help:hover,.field-help:focus-visible { background: var(--soft); color: var(--ink) }
  .field-tip { display: none; pointer-events: none; position: absolute; right: 0; top: 25px; z-index: 2; width: max-content;
    max-width: min(240px,100%); background: var(--ink); color: var(--surface);
    border-radius: 9px; font-size: 12px; line-height: 1.6; padding: 8px 11px; box-shadow: 0 3px 12px #0002 }
  .no-hints .field-help[aria-expanded=true] + .field-tip { display: block }
  .actions,.room-tools { display: flex; align-items: center; justify-content: space-between; gap: 10px }
  .room-tools button { font-size: 12px; padding: 4px 8px; color: var(--muted) }
  .actions { border-top: 1px solid var(--line); margin-top: 10px; padding-top: 10px }
  .actions small { flex: 1 }
  #save { color: var(--surface); background: var(--ink); border-color: var(--ink) }
  #save:disabled { opacity: .48 }
  #add-zone { font-size: 12px }
  .notice { color: var(--ink); padding: 12px; background: var(--soft); border-radius: 10px; text-align: center }
  @container pilot (min-width:681px) {
    .settings fieldset.weather-fields { grid-template-columns: repeat(2,minmax(0,1fr)); gap: 6px 12px; margin-top: 6px }
    .settings .curve-fields { gap: 6px 12px }
  }
  @container pilot (max-width:1120px) {
    .settings { gap: 9px }
    .settings > .card { padding: 12px }
    .settings nav button { padding-block: 9px }
    .settings .actions { margin-top: 9px; padding-top: 8px }
    .settings .actions button { padding-block: 6px }
    .room-editor { padding: 10px; gap: 8px }
  }
  @container pilot (max-width:840px) {
    .companion-grid,.settings .companion-advanced { grid-template-columns: 1fr; gap: 14px }
    .companion-preview { padding: 12px; gap: 9px }
    .companion-controls { gap: 13px; padding: 0 }
    .settings .companion-controls :is(label,.control-title) { font-size: 14px; margin-bottom: 6px }
    .companion-fields h2 { font-size: 17px }
    .settings .companion-fields { padding-top: 12px; margin-top: 10px }
    .settings .companion-advanced .toggle > span { min-height: 36px }
    .settings .companion-preview p { font-size: 13px }
    .day-grid { grid-template-columns: 1fr; gap: 18px }
    .day-grid > div + div { padding-left: 0; border-left: 0; border-top: 1px solid var(--line); padding-top: 16px }
    .settings .day-banner { gap: 5px; padding: 10px }
    .settings .day-banner small { width: 100%; margin-left: 28px }
    .settings .day-banner span { flex-basis: 190px }
    .settings .segments button { font-size: 13px; padding-inline: 10px }
  }
  @container pilot (max-width:680px) {
    .presets { grid-template-columns: 1fr; gap: 5px }
    .presets button { display: flex; flex-wrap: wrap; justify-content: space-between;
      align-items: center; min-height: 38px; padding: 6px 8px }
    .settings nav { overflow-x: auto; padding: 0 3px; gap: 13px; justify-content: space-between; scrollbar-width: thin }
    .settings nav button { font-size: 13px; min-height: 38px; flex: none; padding-inline: 0 }
    .strategy-tabs { width: 100% }
    .settings-head:has(.strategy-tabs) { justify-content: flex-end }
    .settings .segments button { padding: 7px 4px }
    .settings .day-head { gap: 6px; flex-wrap: wrap }
    .settings .day-head h2 { font-size: 16px }
    .day-head .segments { width: min(238px,100%) }
    .settings .day-head button { padding-inline: 4px }
    .settings .day-grid h3 { font-size: 15px }
    .settings .room-editor { padding: 10px; gap: 10px }
    .settings .day-grid .data-source > label { grid-template-columns: 5.5em 1fr; font-size: 13px }
    .settings .matrix input { font-size: 13px }
    .settings .day-grid .table-caption { gap: 7px }
    .settings table { font-size: 13px }
    .settings fieldset.fields { grid-template-columns: repeat(2,minmax(0,1fr)); gap: 8px }
    .settings .range,.settings label { font-size: 13px }
    .settings .hint { font-size: 12px }
    .settings .help-field:has(select,.toggle,.range,[name=short_cycle_seconds]),
    .weather-fields > .help-field,.feedback .help-field { grid-column: 1/-1 }
    .settings-head button { min-height: 34px }
    .settings-head h2 { font-size: 14px }
    .settings-head { gap: 2px 5px }
    #reset-defaults { padding-left: 6px }
    .field-help { width: 30px; height: 30px; top: -3px }
    .field-tip { top: 28px }
    .room-editor .fields { grid-template-columns: 1fr }
    .settings input,.settings select,.settings textarea { font-size: 14px; min-height: 38px }
    .settings .toggle { min-height: 30px }
    .settings .actions button,#add-zone { min-height: 36px }
  }
  @container pilot (max-width:580px) {
    .companion-preview svg text { font-size: 24px }
    .companion-preview svg .plan-state { font-size: 22px }
    .bar { gap: 9px }
    #settings { font-size: 12px; padding: 8px 10px; gap: 6px }
    .actions { flex-wrap: wrap; justify-content: end }
    .actions small { flex: 0 0 100% }
  }
  @container pilot (max-width:350px) {
    .settings .strategy-tabs button { font-size: 12px; padding-inline: 1px }
    .settings .companion-controls .segments button { font-size: 12px }
    .companion-preview { padding-inline: 6px }
    .bar { gap: 4px }
    .bar h1 { flex: none }
    #brand { font-size: 16px; padding-right: 7px; margin-right: 5px }
    #back { white-space: nowrap; font-size: 12px }
    .settings nav { gap: 6px; font-size: 12px }
    #settings svg { display: none }
    .settings nav button { font-size: 12px }
  }
`;

const energyChangeNote = "更换室外温度实体、燃气表或修改度日基准温度后，本月暂停计算每度日用气量，下月重新统计。";
const sections = {
  bindings: ["实体绑定", "选择热源与测温实体。供回水探头只用于监测，未安装的传感器可留空。"],
  weather: ["锅炉供水", ""],
  companion: ["陪伴供暖", ""],
  daytime: ["天气调温", ""],
  zones: ["房间与日程", "模板仅填入本房间日程，保存后在自动模式生效。所有模板每天重复，包括周末。"],
  probes: ["探头参数", "探头阈值只影响监测与诊断。温差 ΔT 表示供水温度减去回水温度。"],
  diagnostics: ["诊断与恢复", "设置燃烧统计和控制恢复的时间间隔。"],
  energy: ["能耗统计", "全屋用气量可能包含生活热水和烹饪用气。" + energyChangeNote],
};
const checks = {
  verify_set_hvac_mode_heating_only:"已确认关闭采暖不影响生活热水",
  verify_set_temperature_is_supply:"已确认热源设定温度对应采暖供水温度",
  verify_min_flow_hydraulics:"已确认水力条件和最小流量通过验收",
};

// Defaults mirror the integration selectors. Never reset bindings, verification or modes.
const defaults = {
  bindings: {outdoor_stale_minutes:90},
  companion: {cap:22,window_minutes:60,burn_minutes:8,max_minutes:60,cooldown_minutes:30,sun_guard:true},
  daytime: {preset:"balanced",matrix:null,protection:20,weak_lux:1500,weak_minutes:45,
    strong_lux:8000,strong_minutes:30,early_restore:true,restore_time:"15:00"},
  weather: {outdoor_design:0, supply_design:45, outdoor_stop:15, supply_eco:40,
    supply_min:35, supply_max:55, night_offset:0, weather_feedback_enabled:false, weather_feedback_max_trim:3},
  room: {target_step:.5, tolerance:.2, min_temp:16, max_temp:26, override_policy:"next_schedule",
    override_minutes:120, cold_adjustment:false, aux_load:false},
  probes: {probe_stale_seconds:900, probe_frozen_seconds:3600, delta_t_window_seconds:3600,
    condensing_return_c:55, delta_t_healthy_min:5, delta_t_healthy_max:15, probe_max_divergence:25},
  diagnostics: {short_cycle_seconds:300, startup_grace:120, periodic_audit:900},
  energy: {degree_day_base_c:15.5},
};
const hints = {
  boiler_entity:"选择控制采暖供水的热源。",
  burner_state_entity:"选择独立采暖燃烧实体，保存新选择即确认采暖用途。用于统计采暖点火和判断室温微调条件。",
  dhw_burner_state_entity:"选择独立生活热水燃烧状态，留空时显示未知。两路不能使用同一实体。",
  burner_confirmed:"从本次确认开始统计，不追认旧数据。只更换热源时请先保存，再确认原实体。",
  supply_probe_entity:"测量流向房间的水温，可留空。",
  return_temp_entity:"测量流回热源的水温，可留空。",
  outdoor_temperature_entity:"天气补偿使用这只传感器的读数。",
  heating_reminder_weather_entity:"全屋地暖关闭、平均室温不超过 18°C，且明后天最高温都不超过 12°C 时提醒。只提醒，不自动开启。",
  outdoor_stale_minutes:"超时未更新，暂停自动调整供水温度。",
  verify_set_hvac_mode_heating_only:"确认采暖与生活热水可独立控制。",
  verify_set_temperature_is_supply:"确认调节的是供水温度。",
  verify_min_flow_hydraulics:"请根据安装验收结果勾选。",
  weather_mode:"允许下发还需设备核验和协调模式。",
  night_offset:"填 -2 表示夜间降低 2°C，填 0 不降温。",
  outdoor_design:"当地冷天的参考气温。",
  supply_design:"冷天参考气温对应的水温。",
  outdoor_stop:"暖天参考气温，超过后仍按曲线计算。",
  supply_eco:"暖天参考气温对应的水温。",
  supply_min:"建议水温不会低于此值。",
  supply_max:"请按设备和地暖设计上限设置。",
  weather_feedback_enabled:"建议先用静态曲线观察。确认采暖燃烧和水温回读后，再按需开启微调。",
  weather_feedback_max_trim:"限制室温反馈能上调或下调的度数。",
  entity_id:"选择该房间的温控器。",
  name:"总览中显示的名称。",
  mode:"自动模式跟随日程。",
  target_step:"设备最小调温间隔。",
  tolerance:"允许的温度回读误差。",
  min_temp:"最低目标室温。",
  max_temp:"最高目标室温。",
  override_policy:"手动调温后何时恢复。",
  override_minutes:"仅固定时长策略使用。",
  cold_adjustment:"寒潮时允许提高目标。",
  aux_load:"可辅助分担负荷，可能增加用气。不能替代最小流量核验。",
  slots:"06:00=22 表示六点固定 22°C。09:00=19@weather 表示九点起按天气调温，最低 19°C。用换行或 / 分隔，留空恢复默认日程。",
  probe_stale_seconds:"超过此时间未更新，将忽略该探头读数。",
  probe_frozen_seconds:"读数持续不变超过此时间，燃烧时判为卡死。",
  delta_t_window_seconds:"统计最近这段时间的温差，稳定判断至少需要 10 分钟。",
  condensing_return_c:"燃烧时平均回水不高于此值，提示可能冷凝。",
  probe_max_divergence:"供回水温差的绝对值过大时，两只探头都暂不采信。",
  short_cycle_seconds:"单次燃烧短于此时长计一次，排除已识别的生活热水。",
  startup_grace:"启动或重载后，等待设备就绪再恢复正常控制。",
  periodic_audit:"即使没有状态变化，也按此间隔复查并协调设备。",
  gas_meter_entity:"选每日用量时，今日直接读取日表，月统计和历史趋势使用关联的累计表。全屋用气可能包含生活热水和烹饪。",
  degree_day_base_c:"室外温度低于此值时，按温差累计采暖度日。",
};
const hint = key => `<small class="hint">${hints[key]}</small>`;
const diagnosticBadge = '<span class="diagnostic-badge">仅用于诊断</span>';

const schedulePresets = [
  ["恒温舒适", "00:00=21"],
  ["轻度节能", "06:00=21 / 23:00=20"],
  ["工作日节能", "06:00=21 / 09:00=19.5 / 17:00=21 / 23:00=19.5"],
];

const curvePresets = [
  ["温和", "室温常偏高", 42],
  ["默认", "初次设置", 45],
  ["加强", "冷天难达标", 48],
].map(([name, hint, supply]) => ({
  name, hint, points: {outdoor_design: 0, supply_design: supply, outdoor_stop: 15, supply_eco: 40},
}));

const otherBurner = {
  burner_state_entity: "dhw_burner_state_entity",
  dhw_burner_state_entity: "burner_state_entity",
};

function burnerCandidate(key, name, attrs) {
  // Both circuits can report the same Standby/Burning value. Filter by purpose,
  // never by the current reading, and leave confirmation to the administrator.
  if (attrs.unit_of_measurement || attrs.state_class ||
      (attrs.device_class && attrs.device_class !== "enum")) return false;
  if (/累计|时长|次数|温度|功率|\b(total|duration|time|hours?|minutes?|count|starts?|cycles?|temperature|power)\b/.test(name)) return false;
  const signal = /燃烧|火焰|点火|\b(burner|burning|flame|firing|ignition)\b/.test(name) ||
    (Array.isArray(attrs.options) && attrs.options.some(v => /^(burning|flame)$/i.test(v)));
  if (!signal) return false;
  if (/热水|生活用水|\b(dhw|hot ?water|water heating)\b/.test(name)) return key === "dhw_burner_state_entity";
  if (/采暖|供暖|地暖|\b(heating|ch)\b/.test(name)) return key === "burner_state_entity";
  return true;
}

function bindingOptions(hass, data, key, domain = "sensor", temperature = false, meters = {}) {
  const options = {"": domain === "climate" ? "请选择实体" : "未绑定"};
  for (const [id, state] of Object.entries(hass.states)) {
    if (!id.startsWith(domain + ".") || hass.entities?.[id]?.platform === "climatepilot" ||
        (key !== "gas_meter_entity" && id.startsWith(domain + ".cp_"))) continue;
    const attrs = state.attributes || {};
    if (temperature && attrs.device_class !== "temperature") continue;
    const hourly = key === "weather_entity" || key === "backup_entity";
    if (domain === "weather" && !(attrs.supported_features & (hourly ? 2 : 1))) continue;
    if (key === "lux_entity" && !/^(lx|lux)$/i.test(attrs.unit_of_measurement || "")) continue;
    if (otherBurner[key]) {
      const name = (id + " " + (attrs.friendly_name || "")).toLowerCase().replace(/[_-]+/g, " ");
      if (id === data[otherBurner[key]] || !burnerCandidate(key, name, attrs)) continue;
    }
    const label = attrs.friendly_name ? `${attrs.friendly_name} · ${id}` : id;
    if (key === "gas_meter_entity") {
      // Only the server can verify the utility meter's cycle and parent counter.
      if (meters[id] === "daily") options[id] = `每日用量 · ${label}`;
      if (meters[id] === "total") options[id] = `累计表底 · ${label}`;
    } else options[id] = label;
  }
  const selected = data[key];
  if (selected && !Object.hasOwn(options, selected)) options[selected] = `${selected}（请核对实体）`;
  return options;
}

const strategyPages = ["zones", "daytime", "companion", "weather"];
const dayModes = {off:"关闭", preview:"仅预览", auto:"自动调节"};
const dayPreferences = {eco:"节能", balanced:"均衡", comfort:"舒适", custom:"自定义"};
const sky = ["晴天","多云","阴雨"];
const bands = ["T ≥ 16","13 ≤ T < 16","10 ≤ T < 13","5 ≤ T < 10","T < 5"];
const degree = n => format(n, "°C");
const hasWeather = zone => /@weather\b/.test(zone.slots);

function presetMatrix(pref) {
  // A new table for the first custom draft. check_panel compares every cell with matrix_for.
  return {
    eco:      [[19,19,19.5],[19,19.5,20],[19.5,20,21],[20.5,21,21.5],[21.5,21.5,22]],
    balanced: [[19,19,20],[19,20,20.5],[20,21,21.5],[21,21.5,22],[22,22,22]],
    comfort:  [[19.5,20,20.5],[20,20.5,21],[20.5,21.5,22],[21.5,22,22],[22,22,22]],
  }[pref];
}

function segments(title, values, selected, attribute, style = "") {
  return `<div class="segments ${style}" role="group" aria-label="${title}">
    ${Object.entries(values).map(([key, text]) =>
      `<button type="button" data-${attribute}="${key}" aria-pressed="${key === selected}">${text}</button>`
    ).join("")}</div>`;
}

function matrixFields(matrix, today) {
  const rowIndex = today?.mean == null ? -1 : [16,13,10,5].filter(t => today.mean < t).length;
  return `<div class="table-caption"><h3>预报均温 × 天气</h3><small>目标温度 °C</small></div>
    <table class="matrix"><thead><tr><th>均温 T</th>${sky.map(v => `<th>${v}</th>`).join("")}</tr></thead>
    <tbody>${matrix.map((row,i) => `<tr><td>${esc(bands[i])}</td>${row.map((n,j) =>
      `<td class="${i === rowIndex && sky[j] === today.condition ? "selected" : ""}">
        <input type="number" aria-label="${esc(bands[i])} ${sky[j]}" data-cell="${i},${j}"
          min="5" max="35" step="0.5" value="${esc(n)}" required></td>`).join("")}</tr>`).join("")}
    </tbody></table><small>从晴天到阴雨、从暖到冷，目标温度应保持或升高。</small>`;
}

function dayResult(hass, zone) {
  if (!zone.zone_id) return null;
  const standard = `sensor.cp_${zone.zone_id}_effective_setpoint`;
  const id = hass.states[standard] ? standard : Object.keys(hass.states).find(id =>
    id.endsWith("_effective_setpoint") && hass.states[id].attributes?.zone_id === zone.zone_id);
  return id ? entity(hass.states, id, true).attrs.daytime : null;
}

function dayReason(r) {
  const value = r.target != null ? `${r.mode === "preview" ? "预览" : "建议"} ${degree(r.target)} · ` : "";
  return value + esc(r.reason);
}

function forecastLabel(fc) {
  const times = [fc.slot,fc.end].filter(Boolean).map(esc).join("–");
  const source = fc.backup == null ? "" : fc.backup ? "备用预报" : "主预报";
  const mean = degree(Math.round(fc.mean * 10)/10);
  return [times,source,esc(fc.condition),"均温 " + mean].filter(Boolean).join(" · ");
}

function dayReport(hass, settings, saved, readings) {
  const d = settings.daytime;
  const changed = JSON.stringify(d) !== JSON.stringify(saved.daytime) ||
    JSON.stringify(settings.zones) !== JSON.stringify(saved.zones) ||
    settings.outdoor_temperature_entity !== saved.outdoor_temperature_entity;
  const rows = settings.zones.filter(hasWeather).map(zone => ({
    zone, result: changed || d.mode === "off" ? null : dayResult(hass,zone),
  }));
  const current = rows.find(row => row.result?.mean != null);
  const next = rows.find(row => row.result?.next);
  const tomorrow = rows.find(row => row.result?.tomorrow);
  const first = current || next || tomorrow;
  const fc = current?.result ?? next?.result.next ?? tomorrow?.result.tomorrow;
  const outdoor = entity(hass.states, settings.outdoor_temperature_entity);
  const light = entity(hass.states,d.lux_entity);
  const signals = `<span>室外实测 <b>${esc(format(outdoor.state,outdoor.attrs.unit_of_measurement || ""))}</b></span>
    <span>阳台照度 <b>${format(light.state," lx")}</b></span>`;
  const reason = rows.find(row => row.result?.reason)?.result.reason;
  const head = !rows.length ? "请先在「房间与日程」中选择天气调温时段" :
    d.mode === "off" ? "天气调温已关闭，天气时段沿用日程最低温度" :
    changed ? "草稿尚未生效，保存后按各房间时段计算" :
    fc ? `${esc(first.zone.name)} · ${current ? "当前时段" : next ? "下一时段" : "明日预估"} ${forecastLabel(fc)}
      → 基础目标 <b>${degree(fc.base)}</b>` :
    esc(reason || "等待天气调温数据");
  const banner = `${svg(fc?.condition === "晴天" ? "sun" : "thermometer")}<span>${head}</span><small>${d.mode === "preview" ? "仅预览 · " : ""}供水沿用原曲线</small>`;
  const tomorrowBySlot = new Map();
  for (const {zone,result} of rows) {
    if (!result) continue;
    const forecast = result.tomorrow ? forecastLabel(result.tomorrow) : "逐小时预报不足";
    const names = tomorrowBySlot.get(forecast) || [];
    names.push(esc(zone.name));
    tomorrowBySlot.set(forecast,names);
  }
  const outlook = [...tomorrowBySlot].map(([label,names]) =>
    `<p>明日 · ${names.join("、")} · ${label}</p>`).join("");
  const reports = rows.map(({zone,result:r}) => {
    const estimate = r?.next;
    return `<tr><td>${esc(zone.name || "新房间")}<small>${zone.sun_exposed ? "阳光直晒" : "无直晒修正"}</small></td>
      <td>${degree(r?.schedule)}</td>
      <td><b>${degree(r?.target ?? estimate?.base)}</b>${r?.target == null && estimate ? `<small>${esc(estimate.slot)} 预估</small>` : ""}</td>
      <td>${degree(r?.effective)}</td>
      <td>${degree(r?.tomorrow?.base)}${r?.tomorrow ? `<small>${esc(r.tomorrow.slot)}</small>` : ""}</td></tr>`;
  }).join("");
  const reasons = rows.map(({zone,result:r}) => {
    if (!r?.reason) return "";
    const live = readings?.[zone.zone_id];
    const actual = live && live.current != null ? ` · 室温 ${degree(live.current)}` : "";
    const setpoint = live && live.target != null ? ` · 温控器设定 ${degree(live.target)}` : "";
    return `<p><strong>${esc(zone.name)}</strong>${actual}${setpoint} · ${esc(r.reason)}</p>`;
  }).join("");
  const table = `<div class="table-caption"><h3>分房目标</h3>
    <button type="button" class="inline-link" data-open-zones>编辑日程与直晒</button></div>
    ${rows.length ? `<table><thead><tr><th>房间</th><th>日程</th><th>建议</th><th>计划</th><th>明日</th></tr></thead>
    <tbody>${reports}</tbody></table>` : "<p>天气调温时段由各房间的日程决定。</p>"}
    ${reasons ? `<div class="day-reason">${reasons}</div>` : ""}`;
  return {banner, table, signals:signals + outlook, fc};
}

function daytimeFields(hass, settings, saved, readings) {
  const d = settings.daytime;
  const preset = presetMatrix(d.preset);
  const report = dayReport(hass, settings, saved, readings);
  const bind = (key,title,domain) => {
    const options = bindingOptions(hass, d, key, domain);
    return `<label>${title}<select name="${key}">
      ${Object.entries(options).map(([id,text]) => `<option value="${esc(id)}" ${id === (d[key] || "") ? "selected" : ""}>${esc(text)}</option>`).join("")}
      </select></label>`;
  };
  const numeric = (key,title,min,max,step) =>
    `<label class="${key === "protection" ? "threshold" : ""}">${title}<input type="number" name="${key}" min="${min}"
      ${max ? `max="${max}"` : ""} step="${step}" value="${esc(d[key])}" required></label>`;
  return `<div class="day-head"><h2>天气调温</h2>${segments("天气调温模式",dayModes,d.mode,"day-mode")}</div>
    <div class="day-banner" role="status">${report.banner}</div>
    <div class="day-grid">
      <div class="data-source"><h3>数据来源</h3>
        ${bind("weather_entity","天气预报","weather")}
        ${bind("backup_entity","备用预报","weather")}
        ${bind("lux_entity","阳台光照","sensor")}
        <div class="day-readings">${report.signals}</div>
        <p>预报按各房间时段取均温。室外温度沿用实体绑定，日照只修正已标注直晒的房间。</p>
        <p class="day-help">仅预览时，温控器继续执行原日程。自动调节时，优先采用房间手动设定。天气数据不足时沿用日程温度。</p>
        <details><summary>高级设置</summary><div class="fields">
          ${numeric("weak_lux","弱光阈值（lx）",1,null,"any")}
          ${numeric("weak_minutes","弱光持续（分钟）",15,120,1)}
          ${numeric("strong_lux","强光阈值（lx）",1,null,"any")}
          ${numeric("strong_minutes","强光持续（分钟）",15,120,1)}
          <label class="toggle"><span><input type="checkbox" name="early_restore" ${d.early_restore ? "checked" : ""}>冷天提前恢复</span></label>
          <label>恢复时间<input type="time" name="restore_time" value="${esc(d.restore_time)}" ${d.early_restore ? "" : "disabled"} required></label>
          <small>提前使用下一时段较高的目标。恢复时间须落在天气调温时段内。</small>
        </div></details>
      </div>
      <div><h3>温度偏好</h3>${segments("温度偏好",dayPreferences,d.preset,"pref")}
        ${d.preset === "custom" ? matrixFields(d.matrix,report.fc) : `
          <p class="day-help">以${dayPreferences[d.preset]}为例，预报均温 6°C 且晴时，基础目标为 ${degree(preset[3][0])}，10°C 且阴雨时为 ${degree(preset[2][2])}。室温和光照还会影响最终建议。</p>`}
        <div class="day-rooms">${report.table}</div>
        ${numeric("protection","室温保护线（°C）",5,35,.5)}
      </div>
    </div>`;
}

const companionModes = {off:"关闭",smart:"智能陪伴",sync:"同步陪伴"};
const companionHints = {
  off:"按原有采暖策略运行",
  smart:"选定房间单独请求供暖且锅炉负荷低时启动",
  sync:"选定房间单独请求供暖时直接尝试陪伴",
};

function companionRooms(settings) {
  // New zones get their stable identity on save. Never guess it from a name.
  return settings.zones.filter(z => z.zone_id).map(z => {
    const name = z.name || z.entity_id;
    const short = name.replace(/(地暖|采暖)$/, "").trim() || name;
    const duplicate = settings.zones.some(other => other !== z && other.name === name);
    return {...z, short, title:duplicate ? `${name} · ${z.entity_id}` : name};
  });
}

// The drawing illustrates the draft. Never infer device feedback from it.
function companionExample(c, rooms) {
  const target = rooms.find(z => z.zone_id === c.zone_id);
  const other = rooms.filter(z => z !== target);
  const trigger = other.findLast(z => c.trigger_ids.includes(z.zone_id));
  const idle = other.find(z => z !== trigger);
  const active = c.mode !== "off";
  const heading = `<h3>运行示例${active && trigger && target ?
    `<span>${c.mode === "smart" ? "低负荷" : "单间请求"}</span>` : ""}</h3>`;
  const missing = rooms.length < 2 ? "请先在「房间与日程」中保存至少两个房间" :
    !target ? "选择陪伴房间后查看联动示例" :
    !trigger ? "请在高级设置中选择触发房间" : "";
  if (missing) return heading + `<p class="plan-placeholder">${missing}</p>`;
  const title = (zone,x,y,state,on) => {
    const letters = Array.from(zone.short);
    return `<g transform="translate(${x} ${y})"><title>${esc(zone.title)}</title>
      <text>${esc(letters.length > 4 ? letters.slice(0,3).join("") + "…" : zone.short)}</text>
      <text class="plan-state${on ? " plan-on" : ""}" y="26">${state}</text></g>`;
  };
  const bed = `<g fill="var(--surface)" stroke="var(--wall)" stroke-linejoin="round">
    <rect x="25" y="28" width="74" height="87" rx="5"/>
    <rect x="30" y="32" width="30" height="23" rx="5"/><rect x="64" y="32" width="30" height="23" rx="5"/>
    <rect x="25" y="46" width="74" height="58" rx="5"/></g>`;
  const sofa = `<g fill="var(--surface)" stroke="var(--wall)" stroke-linejoin="round">
    <rect x="314" y="35" width="207" height="52" rx="5"/><rect x="470" y="35" width="51" height="157" rx="5"/>
    <path fill="none" d="M314 47h189q6 0 6 6v126h-39M470 87V47M418 87V47M366 87V47M470 88h39m-39 46h39"/>
    <rect x="303" y="35" width="12" height="52" rx="5"/><rect x="470" y="180" width="51" height="12" rx="5"/>
    <rect x="374" y="106" width="62" height="43" rx="6"/>
    <circle cx="501" cy="231" r="13"/><path fill="none" d="M501 231q-7-15 0-27q7 12 0 27q14-19 23-13q-7 11-23 13q16-7 24 6q-13 1-24-6q10 10 5 21q-10-5-5-21q-10 16-21 9q1-8 21-9q-16-1-21-16q12-2 21 16"/></g>`;
  const origin = idle ? 144 : 73;
  const pipe = `fill="none" stroke="var(--amber)" opacity=".58" stroke-width="1.3"`;
  const caption = active ? `${trigger.short}停止请求后，${target.short}恢复原设定` :
    `${trigger.short}单独请求供暖，${target.short}保持原设定`;
  return heading + `<svg viewBox="0 0 560 284" role="img" aria-label="${esc(trigger.title)}请求供暖，${esc(target.title)}${active ? "陪伴供暖" : "待机"}">
    <rect x="1" y="1" width="558" height="282" fill="var(--outline)" stroke="var(--wall)"/>
    <g stroke="var(--wall)">
      <rect x="8" y="8" width="222" height="${idle ? 130 : 268}" fill="${idle ? "var(--strip)" : "var(--heated)"}"/>
      ${idle ? '<rect x="8" y="146" width="222" height="130" fill="var(--heated)"/>' : ""}
      <rect x="238" y="8" width="314" height="268" fill="${active ? "var(--heated)" : "var(--strip)"}"/>
      <path fill="var(--surface)" d="M51 1h122v7H51zM51 276h122v7H51zM299 1h140v7H299zM552 48h7v92h-7z"/>
    </g>
    ${idle ? bed + title(idle,159,65,"待机",false) : ""}
    <g transform="translate(0 ${origin})">
      <path ${pipe} d="M120 39h83a10 10 0 0 0 0-20H33q-16 0-16 15v65q0 17 16 17h161a9 9 0 0 0 0-18h-89"/>
      ${bed}${title(trigger,159,62,"请求供暖",true)}
    </g>
    ${active ? `<path ${pipe} d="M247 206V38q0-16 16-16h255q20 0 20 18v209q0 14-15 14H272a10 10 0 0 1 0-20h184a10 10 0 0 0 0-20H294M345 50h-66a10 10 0 0 0 0 20h45m128 24H275a11 11 0 0 0 0 22h167"/>
      <path d="M217 ${origin+69}h29m-7-7 7 7-7 7" stroke="var(--amber)" fill="none" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>` : ""}
    ${sofa}${title(target,327,168,active ? "陪伴供暖" : "待机",active)}
  </svg><p>${esc(caption)}</p>`;
}

function companionLight(hass, settings) {
  const source = settings.daytime?.lux_entity;
  if (!source) return "请先在「天气调温」中选择阳台光照";
  const sensor = hass.states[source];
  const value = num(sensor?.state);
  const age = Date.now() - Date.parse(sensor?.last_reported || sensor?.last_updated);
  const usable = value !== null && value >= 0 && /^(lx|lux)$/i.test(sensor?.attributes?.unit_of_measurement) &&
    !(age >= 1800000 || age < 0);
  return (sensor?.attributes?.friendly_name || source) + " · " + (usable ? format(value," lx") : "读数不可用");
}

function companionIssue(settings, saved) {
  const c = settings.companion;
  if (!c || c.mode === "off") return "";
  const room = settings.zones.find(z => z.zone_id && z.zone_id === c.zone_id);
  if (!room) return "请在「陪伴供暖」中选择已保存的房间";
  if (!c.trigger_ids.length) return "请在「陪伴供暖 → 高级设置」中选择触发房间";
  for (const id of [c.zone_id,...c.trigger_ids]) {
    const z = settings.zones.find(z => z.zone_id === id);
    if (!z || z.entity_id !== saved.zones.find(old => old.zone_id === id)?.entity_id) {
      return "关联房间已移除或换绑，请在「陪伴供暖」中改选或关闭";
    }
  }
  if (c.cap == null || c.cap < room.min_temp || c.cap > room.max_temp)
    return `请将陪伴温度上限设在 ${degree(room.min_temp)} 至 ${degree(room.max_temp)} 之间`;
  if (c.mode === "smart" && (!settings.burner_state_entity || !settings.burner_confirmed || !settings.dhw_burner_state_entity))
    return "智能陪伴需要在「实体绑定」中确认采暖燃烧来源，并绑定生活热水燃烧来源";
  if (c.sun_guard && !settings.daytime?.lux_entity)
    return "日照保护需要在「天气调温」中选择阳台光照";
  return "";
}

function companionFields(hass, settings, saved) {
  const c = settings.companion;
  const rooms = companionRooms(settings);
  const target = rooms.find(z => z.zone_id === c.zone_id);
  const options = rooms.map(z =>
    `<option value="${esc(z.zone_id)}" ${z === target ? "selected" : ""}>${esc(z.title)}</option>`);
  const triggers = rooms.filter(z => z !== target);
  for (const id of c.trigger_ids) {
    if (!rooms.some(z => z.zone_id === id)) triggers.push({zone_id:id,title:"已移除 · " + id});
  }
  const minutes = (k,title,min,max) => `<label>${title}（分钟）<input type="number" name="${k}" value="${esc(c[k])}"
    min="${min}" max="${max}" step="1" required></label>`;
  return `<h2>陪伴供暖</h2>
    <div class="companion-grid">
      <div class="companion-controls">
        <div><span class="control-title">陪伴模式</span>
          ${segments("陪伴模式",companionModes,c.mode,"companion-mode")}
          <p class="companion-caption">${companionHints[c.mode]}</p></div>
        <div><label for="companion-room">陪伴房间</label>
          <div class="companion-select">${svg(roomSymbol(target?.name || ""))}
            <select id="companion-room" name="zone_id"><option value="">${!target && c.zone_id ? "原房间已移除，请重选" : "请选择房间"}</option>${options.join("")}</select>
          </div></div>
        <div><label for="companion-cap">陪伴温度上限</label>
          <div class="cap-stepper">
            <button type="button" data-adjust="-1" aria-label="降低陪伴温度上限">−</button>
            <span><input type="number" id="companion-cap" name="cap" value="${c.cap == null ? "" : format(c.cap,"",c.cap % .5 ? undefined : 1)}" min="5" max="35" step="0.5" required>°C</span>
            <button type="button" data-adjust="1" aria-label="提高陪伴温度上限">＋</button>
          </div><p class="companion-caption">${esc(target?.short || "陪伴房间")}达到上限后，退出陪伴</p>
          <p class="day-help">每次最多试调两档，合计不超过 1°C。上限不改变正常日程。</p></div>
      </div>
      <div class="companion-preview" aria-live="polite">${companionExample(c,rooms)}</div>
    </div>
    <p class="companion-note" role="status">${esc(companionIssue(settings,saved))}</p>
    <details><summary><svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M2 5h4m5 0h11M2 12h12m5 0h3M2 19h5m5 0h10"/><circle cx="8.5" cy="5" r="2.5"/><circle cx="16.5" cy="12" r="2.5"/><circle cx="9.5" cy="19" r="2.5"/></svg>高级设置</summary>
      <div class="companion-advanced">
        <div><strong>触发房间</strong>
          <div class="companion-triggers">${target ? triggers.map(z =>
            `<label class="toggle"><span><input type="checkbox" name="trigger_ids" value="${esc(z.zone_id)}"
              ${c.trigger_ids.includes(z.zone_id) ? "checked" : ""}>${esc(z.title)}</span></label>`).join("") : "<small>先选择陪伴房间</small>"}</div>
          <label class="toggle"><span><input name="sun_guard" type="checkbox" ${c.sun_guard ? "checked" : ""}>日照保护</span></label>
          <small class="companion-light">${esc(companionLight(hass,settings))}</small>
          <p class="day-help">沿用「天气调温」的强光条件。强光下升温或趋势不明时暂停陪伴。手动调温和关机始终优先。</p>
        </div>
        <div class="fields">
          ${c.mode === "smart" ? minutes("window_minutes","判断窗口",15,180) + minutes("burn_minutes","单次燃烧阈值",1,15) +
            "<small>窗口内连续两次采暖燃烧均短于阈值才尝试陪伴，排除生活热水切换。</small>" : ""}
          ${minutes("max_minutes","最长陪伴",5,180)}
          ${minutes("cooldown_minutes","退出后冷却",5,180)}
          <small>冷却只暂停新的陪伴，正常供暖不受影响。额外供暖可能增加用气。</small>
        </div>
      </div>
    </details>`;
}

// Keep the integration's text format as the sole schedule draft. An invalid
// text edit must remain visible and editable instead of silently losing rows.
function scheduleRows(text) {
  const rows = [];
  for (const item of text.split(/[\n/;]+/).map(v => v.trim()).filter(Boolean)) {
    const match = /^(\d{1,2}):(\d{2})\s*[=＝]\s*(-?\d+(?:[.,]\d+)?)(@weather)?$/.exec(item);
    if (!match || +match[1] > 23 || +match[2] > 59) return null;
    rows.push({time:match[1].padStart(2,"0") + ":" + match[2], temp:match[3].replace(",","."), weather:!!match[4]});
  }
  return rows;
}

function slotLine({time,temp,weather}) {
  return `<div class="slot-line" data-slot>
    <input data-slot-time type="time" aria-label="开始时间" value="${esc(time)}" required>
    <select data-slot-kind aria-label="${time} 调温方式"><option value="fixed">固定温度</option>
      <option value="weather" ${weather ? "selected" : ""}>天气调温</option></select>
    <input data-slot-temp type="number" aria-label="${time} ${weather ? "最低温度" : "固定温度"}"
      ${weather ? 'min="5" max="35" step="0.5"' : 'step="any"'} value="${esc(temp)}" required>
    <button type="button" data-del-slot aria-label="删除 ${time} 时段">×</button></div>`;
}

function slotFields(data) {
  const rows = scheduleRows(data.slots);
  const raw = !rows?.length;
  return `<div class="slot-editor"><div class="slot-tools">
    <b>每日时间与温度</b><button type="button" data-format>${raw ? "时间表" : "文本编辑"}</button></div>
    <div class="slot-list" ${raw ? "hidden" : ""}>
      <div class="slot-line slot-head"><span>开始</span><span>调温方式</span><span>温度 °C</span></div>
      ${rows?.map(slotLine).join("") || ""}
      <div class="slot-tools"><button type="button" data-add-slot>＋ 添加时段</button><small>天气时段填写最低温度</small></div>
    </div>
    <div class="slot-text" ${raw ? "" : "hidden"}><label>每日时间与温度<textarea name="slots" rows="2" placeholder="06:00=22 / 22:00=19">${esc(data.slots)}</textarea>${hint("slots")}</label></div>
    <p class="slot-note" role="status"></p>
  </div>`;
}

function formFields(hass, data, section, meters) {
  function number(key, title, min, max, step = "any", minutes = false) {
    const scale = minutes ? 60 : 1;
    const value = data[key] == null ? "" : minutes ? Number((data[key] / scale).toFixed(6)) : data[key];
    const badge = key === "short_cycle_seconds" ? diagnosticBadge : "";
    return `<label><span>${title}${badge}</span><input type="number" name="${key}" min="${min/scale}" max="${max/scale}"
      ${minutes ? "data-minutes" : ""} step="${step}" value="${value}" required>${hint(key)}</label>`;
  }
  function duration(key, title, min, max) {
    return number(key, title + "（分钟）", min, max, "any", true);
  }
  function toggle(key, title) {
    return `<label class="toggle"><span><input name="${key}" type="checkbox" ${data[key] ? "checked" : ""}>${title}</span>${hint(key)}</label>`;
  }
  function choice(key, title, options, required = true) {
    return `<label class="${key === "entity_id" ? "wide" : ""}">${title}<select name="${key}" ${required ? "required" : ""}>
      ${Object.entries(options).map(([id, text]) =>
        `<option value="${esc(id)}" ${id === (data[key] ?? "") ? "selected" : ""}>${esc(text)}</option>`).join("")}
    </select>${hint(key)}</label>`;
  }
  function binding(key, title, domain = "sensor", temperature = false) {
    return choice(key, title, bindingOptions(hass, data, key, domain, temperature, meters), domain === "climate");
  }
  switch (section) {
    case "bindings": return [
      binding("boiler_entity", "采暖热源", "climate"),
      binding("burner_state_entity", "采暖燃烧实体"),
      Object.hasOwn(data, "burner_confirmed") ?
        toggle("burner_confirmed", "确认此实体用于采暖燃烧") : "",
      Object.hasOwn(data, "dhw_burner_state_entity") ?
        binding("dhw_burner_state_entity", "生活热水燃烧实体（可选）") : "",
      binding("supply_probe_entity", "供水温度探头", "sensor", true),
      binding("return_temp_entity", "回水温度探头", "sensor", true),
      binding("outdoor_temperature_entity", "室外温度", "sensor", true),
      number("outdoor_stale_minutes", "室外读数有效期（分钟）", 10, 1440),
      Object.hasOwn(data, "heating_reminder_weather_entity") ?
        binding("heating_reminder_weather_entity", "开暖提醒天气源", "weather") +
        "<small>选择逐日天气预报后启用开暖提醒，清空可停用。启用后，能查看采暖状态的账号也能看到明后天最高温。</small>" : "",
      "<h3>设备核验</h3><small>请按实际设备逐项确认。更换热源后需要重新核验。</small>",
      ...Object.entries(checks).map(([key,title]) => toggle(key,title)),
    ].join("");
    case "weather": return [
      choice("weather_mode", "天气补偿模式", {suggest:"仅建议",apply:"允许下发"}),
      number("night_offset", "夜间供水降温（°C）", -10, 0, .5),
      "<h3>供水曲线 <small>室外温度 → 供水温度 · 点选模板填入，保存后生效</small></h3>",
      `<div class="presets wide" role="group" aria-label="供水曲线模板">
        ${curvePresets.map(({name, points}, i) => `<button type="button" data-preset="${i}">
          <span><strong>${name}</strong><small></small></span>
          <span>${points.outdoor_design}° → ${points.supply_design}° · ${points.outdoor_stop}° → ${points.supply_eco}°</span>
        </button>`).join("")}
      </div>`,
      '<div class="curve-editor wide"><div class="fields curve-fields">',
      number("outdoor_design", "冷天室外温度（°C）", -40, 40),
      number("supply_design", "冷天供水温度（°C）", 10, 90),
      number("outdoor_stop", "暖天室外温度（°C）", -40, 40),
      number("supply_eco", "暖天供水温度（°C）", 10, 90),
      number("supply_min", "供水温度下限（°C）", 10, 90),
      number("supply_max", "供水温度上限（°C）", 10, 90),
      '</div><div class="curve-preview"></div></div>',
      '<div class="fields feedback wide">',
      toggle("weather_feedback_enabled", "按室温偏差微调供水温度"),
      number("weather_feedback_max_trim", "室温反馈最大调节幅度（°C）", 1, 6, .5),
      "</div>",
    ].join("");
    case "zones": return data.zones.map((zone,i) =>
      `<div class="room-editor" data-zone="${i}">
        <div class="row">${icon(roomSymbol(zone.name))}<strong>${esc(zone.name || "新房间")}</strong></div>
        ${formFields(hass, zone, "room")}
        ${data.companion && data.companion.mode !== "off" && zone.aux_load ?
          "<small>陪伴供暖已接管辅助调温。关闭陪伴后恢复原规则。</small>" : ""}
      </div>`).join("");
    case "room": return [
      choice("mode", "运行模式", {auto:"自动（日程）",comfort:"舒适",eco:"节能",away:"外出",manual:"手动"}),
      `<div class="schedule-presets" role="group" aria-label="每日作息模板">
        ${schedulePresets.map(([name, slots], i) =>
          `<button type="button" data-schedule="${i}" aria-pressed="${data.slots === slots}" title="${slots}">${name}</button>`).join("")}
      </div>`,
      slotFields(data),
      Object.hasOwn(data,"sun_exposed") ? `<label class="sun-exposure"><input type="checkbox" name="sun_exposed" ${data.sun_exposed ? "checked" : ""} ${hasWeather(data) ? "" : "disabled"}>阳光直晒</label>` : "",
      `<details ${data.entity_id && data.name ? "" : "open"}><summary>温控器与高级设置</summary><div class="fields">`,
      binding("entity_id", "温控器", "climate"),
      `<label class="wide">房间名称<input type="text" name="name" value="${esc(data.name)}" required>${hint("name")}</label>`,
      number("target_step", "温控器步进（°C）", .1, 2),
      number("tolerance", "回读容差（°C）", 0, 2),
      number("min_temp", "允许下限（°C）", 5, 35),
      number("max_temp", "允许上限（°C）", 5, 35),
      choice("override_policy", "手动调温后恢复", {next_schedule:"下个日程节点",fixed_duration:"固定时长后",indefinite:"手动恢复"}),
      number("override_minutes", "固定时长（分钟）", 0, 1440),
      toggle("cold_adjustment", "允许寒潮室温修正"),
      toggle("aux_load", "允许作为辅助热负载"),
      '<div class="room-tools"><small>移除后保留原设备</small><button class="remove-zone" type="button">移除房间</button></div>',
      "</div></details>",
    ].join("");
    case "probes": return [
      duration("probe_stale_seconds", "读数过期", 60, 86400),
      duration("probe_frozen_seconds", "燃烧时读数卡死", 60, 86400),
      duration("delta_t_window_seconds", "温差滚动窗口", 300, 86400),
      number("condensing_return_c", "冷凝判据回水温度（°C）", 20, 70),
      `<div class="range" role="group" aria-label="健康温差范围">健康温差范围（°C）
        <div class="row">${["min","max"].map((side,i) => {
          const key = "delta_t_healthy_" + side;
          return `<input type="number" name="${key}" aria-label="健康温差${i ? "上" : "下"}限" min="-10" max="40" step="any"
            value="${esc(data[key])}" required>`;
        }).join("至")}</div><small class="hint">稳定运行时，供水与回水的合理温差范围。</small></div>`,
      number("probe_max_divergence", "最大允许偏差（°C）", .5, 30),
    ].join("");
    case "diagnostics": return [
      duration("short_cycle_seconds", "短循环阈值", 10, 3600),
      duration("startup_grace", "启动宽限期", 0, 3600),
      duration("periodic_audit", "周期一致性校验", 60, 86400),
    ].join("");
    case "energy": return binding("gas_meter_entity","全屋燃气表（m³）") +
      number("degree_day_base_c","采暖度日基准温度（°C）",10,25);
  }
}

class ClimatePilotPanel extends HTMLElement {
  constructor() {
    super();
    const root = this.attachShadow({mode:"open"});
    root.innerHTML = `<style>${css}${chartCSS}${settingsCSS}</style>
      <header><div class="bar"><button id="menu" aria-label="切换侧边栏">${svg("menu")}</button>
        ${svg("radiator")}<h1>采暖总览</h1>
        <button class="power" id="whole" role="switch" aria-describedby="heating-note" hidden>全屋采暖<span></span></button>
        <button id="settings" hidden aria-label="参数与实体">${svg("sliders")}<span>参数与实体</span></button>
        <button id="back" hidden>返回总览</button></div>
        <p id="heating-note" role="status" hidden><span></span> <button id="retry-stop" hidden>重试关闭全屋</button></p></header>
      <div role="status" class="notice" hidden></div>
      <main></main><main class="settings" hidden></main>`;
    this.main = root.querySelector("main");
    this.editor = root.querySelector(".settings");
    this.editor.classList.add("no-hints");
    this.settingsButton = root.querySelector("#settings");
    this.whole = root.querySelector("#whole");
    this.heatingNote = root.querySelector("#heating-note");
    this.retryStop = root.querySelector("#retry-stop");
    this.retryStop.onclick = () => this.setHeating(this.retryStop);
    this.backButton = root.querySelector("#back");
    this.backButton.onclick = () => this.cancelEditor();
    this.settingsButton.onclick = () => this.openEditor();
    this.editor.addEventListener("input", event => this.editField(event.target));
    this.editor.addEventListener("click", event => this.editorClick(event.target.closest("button")));
    this.resize = new ResizeObserver(() => this.draw());
    root.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      if (button.matches(".power")) {
        this.setHeating(button);
        return;
      }
      if (["weather","history"].includes(button.id)) {
        this.tab = button.id;
        this.draw();
        return;
      }
      const entityId = button.dataset.entity;
      if (button.id !== "menu" && !entityId) return;
      this.dispatchEvent(new CustomEvent(entityId ? "hass-more-info" : "hass-toggle-menu", {
        bubbles:true, composed:true, detail:entityId ? {entityId} : {},
      }));
    });
  }


  syncHeating() {
    const c = this.controls;
    const note = this.heatingNote;
    const priority = this.main.querySelector(".heating-reminder,.advisor");
    if (priority) priority.hidden = !!this.heatingRequest || !!this.heatingError;
    this.whole.hidden = !c || !this.editor.hidden;
    if (this.whole.hidden) {
      note.firstElementChild.textContent = "";
      note.hidden = true;
      return;
    }
    this.whole.setAttribute("aria-checked", String(c.on));
    const offline = this.ha.connected === false;
    const busy = ["starting","stopping","overrun"].includes(c.phase);
    const blocked = offline || !!this.heatingRequest || busy || !c.total_count;
    for (const button of this.shadowRoot.querySelectorAll(".power")) {
      const noSelection = button === this.whole && !c.on && !c.restore_count;
      button.setAttribute("aria-disabled", String(blocked || noSelection));
    }
    const detail = c.phase === "error" && c.revision === this.report?.switch_revision
      ? this.report.switch_error : "";
    const message = offline ? "与 HA 连接中断，请等待重连" :
      !c.total_count ? "请先在「参数与实体」中配置房间" :
      busy ? c.message || phases[c.phase] :
      this.heatingRequest ? "等待设备回读…" :
      detail || this.heatingError || c.message || phases[c.phase] ||
      (!c.on && !c.restore_count ? "上次参与的房间已失效，请单独开启房间" : "");
    note.classList.toggle("error", !!this.heatingError || c.phase === "error");
    this.retryStop.hidden = c.retry_stop !== true || c.phase !== "error";
    this.retryStop.disabled = blocked;
    if (note.firstElementChild.textContent !== message) note.firstElementChild.textContent = message;
    note.hidden = !message;
  }

  async setHeating(button) {
    const c = this.controls;
    if (!c || !this.editor.hidden || this.heatingRequest) return;
    const retry = button === this.retryStop;
    if (retry ? button.hidden || button.disabled : button.getAttribute("aria-disabled") !== "false") return;
    const on = !retry && button.getAttribute("aria-checked") !== "true";
    const zone_id = button.dataset.zoneId;
    if (on && !c.on) {
      const scope = zone_id ? `开启「${button.getAttribute("aria-label")}」` :
        c.restore_count === c.total_count ? `开启全部 ${c.total_count} 间房` :
        `恢复上次参与的 ${c.restore_count} 间房（共 ${c.total_count} 间）`;
      if (!window.confirm(`${scope}，进入协调模式。已开启的房间也将由 ClimatePilot 接管。\n请先停用原地暖主控，并打开「总地暖允许」。本操作不会代你切换它们。\n确认开启？`)) return;
    }
    const request = {type:"climatepilot/heating/set", entry_id:c.entry_id, revision:c.revision, on};
    if (zone_id) request.zone_id = zone_id;
    this.heatingRequest = request;
    this.heatingError = "";
    this.syncHeating();
    try {
      const result = await this.ha.callWS(request);
      if (this.heatingRequest !== request) return;
      // The service can return before HA publishes a device's actual mode.
      if (result.phase === "error") {
        // Named failures belong only to the current, authorized advisor response.
        this.finishHeating(this.controls.revision === request.revision && this.controls.phase !== "error"
          ? phases.error : "");
        this.readAdvisor();
      } else if (this.controls.revision !== request.revision) {
        this.finishHeating();
      } else {
        this.readbackTimer = setTimeout(() => this.finishHeating("未收到回读，请核对设备状态"), 30000);
      }
    } catch (error) {
      if (this.heatingRequest === request) this.finishHeating(heatingRejection(error));
    }
  }

  finishHeating(error = "") {
    clearTimeout(this.readbackTimer);
    this.readbackTimer = null;
    this.heatingRequest = null;
    this.heatingError = error;
    this.syncHeating();
  }

  async openEditor() {
    if (!this.ha.user?.is_admin || !this.editor.hidden) return;
    this.shadowRoot.querySelector(".notice").hidden = true;
    this.overviewScroll = this.scrollTop;
    this.main.hidden = this.settingsButton.hidden = true;
    this.editor.hidden = false;
    this.syncHeating();
    this.backButton.hidden = false;
    this.scrollTop = 0;
    this.shadowRoot.querySelector("h1").innerHTML = '<span id="brand">ClimatePilot</span>设置';
    this.shadowRoot.querySelector(".bar > svg").outerHTML = svg("flame").replace("<svg ", '<svg class="heading-logo" ');
    this.editor.innerHTML = '<div class="card">正在读取配置…</div>';
    const session = this.session = {};
    try {
      const result = await this.ha.callWS({type:"climatepilot/settings/get"});
      if (this.session !== session) return;
      this.snapshot = result;
      this.recheck = false;
      this.draft = structuredClone(result.settings);
      this.section = "bindings";
      this.renderEditor();
    } catch (error) {
      if (this.session !== session) return;
      this.editor.innerHTML = `<div class="card wide"><p role="alert" class="error">${esc(error?.message || "配置读取失败")}</p>
        <div class="actions"><button id="cancel">返回总览</button></div></div>`;
    }
  }

  cancelEditor() {
    if (!this.saving && (!this.dirty || window.confirm("放弃全部未保存的修改？"))) this.closeEditor();
  }

  closeEditor() {
    this.backButton.hidden = true;
    this.backButton.disabled = false;
    this.session = this.draft = this.snapshot = null;
    this.saving = false;
    this.preview = null;
    this.editor.replaceChildren();
    this.editor.hidden = true;
    this.main.hidden = false;
    this.syncHeating();
    this.settingsButton.hidden = !this.ha?.user?.is_admin;
    this.shadowRoot.querySelector("h1").textContent = "采暖总览";
    this.shadowRoot.querySelector(".bar > svg").outerHTML = svg("radiator");
    this.draw();
    this.scrollTop = this.overviewScroll || 0;
  }

  get dirty() {
    return this.draft && JSON.stringify(this.draft) !== JSON.stringify(this.snapshot.settings);
  }

  renderEditor() {
    const [title, description] = sections[this.section];
    const strategy = strategyPages.includes(this.section);
    const pages = Object.fromEntries(strategyPages.filter(k => !["daytime","companion"].includes(k) || this.draft[k])
      .map(k => [k, sections[k][0]]));
    const style = {zones:"zone-list",weather:"fields weather-fields",daytime:"day-fields",companion:"companion-fields"};
    const nav = ["bindings","strategy","probes","diagnostics","energy"];
    this.editor.innerHTML = `<nav aria-label="设置分组">
      ${nav.map(key => key === "strategy" ?
        `<button data-strategy aria-current="${strategy}">采暖策略</button>` :
        `<button data-section="${key}" aria-current="${key === this.section}">${sections[key][0]}</button>`).join("")}
      </nav>
      <section class="card">
        <div class="settings-head">
          ${strategy ? segments("采暖策略",pages,this.section,"section","strategy-tabs") :
            `<h2>${title}${this.section === "probes" ? diagnosticBadge : ""}</h2>`}
          <button type="button" role="switch" id="show-hints" aria-checked="${!this.editor.classList.contains("no-hints")}">参数说明</button>
          <button type="button" id="reset-defaults">恢复默认值</button>
        </div>${description ? `<p>${description}</p>` : ""}
        <fieldset class="${style[this.section] || "fields"}">
          ${this.section === "daytime" ? daytimeFields(this.ha,this.draft,this.snapshot.settings,this.report?.rooms) :
            this.section === "companion" ? companionFields(this.ha,this.draft,this.snapshot.settings) :
            formFields(this.ha, this.draft, this.section, this.snapshot.gas_meters)}
        </fieldset>
        <p role="alert" class="error"></p>
        <div class="actions"><small>保存全部分组后会重新加载采暖配置</small>
          ${this.section === "zones" ? '<button id="add-zone" type="button">＋ 添加房间</button>' : ""}
          <button id="cancel">取消</button><button id="save" ${this.dirty ? "" : "disabled"}>保存设置</button>
        </div>
      </section>`;
    this.setupFieldHelp();
    if (this.section === "zones") {
      for (const card of this.editor.querySelectorAll("[data-zone]")) this.syncSlotNote(card);
    }
    this.syncPresets();
    this.syncBurnerConfirmation();
    this.syncCompanion();
  }

  syncBurnerConfirmation(bindingEdited = false) {
    const confirmation = this.editor.querySelector("[name=burner_confirmed]");
    if (!confirmation) return;
    const base = this.snapshot.settings;
    const selected = this.draft.burner_state_entity;
    const fresh = !!selected && selected !== base.burner_state_entity;
    confirmation.disabled = !selected || fresh || this.draft.boiler_entity !== base.boiler_entity;
    if (bindingEdited) {
      confirmation.checked = this.draft.burner_confirmed = fresh || (!confirmation.disabled && base.burner_confirmed);
    }
  }

  setupFieldHelp() {
    for (const hint of this.editor.querySelectorAll(".hint")) {
      const label = hint.parentElement;
      const field = label.querySelector("[name]");
      const wrapper = document.createElement("div");
      wrapper.className = "help-field" + (label.matches(".wide,.room-editor .toggle") ? " wide" : "");
      label.before(wrapper);
      wrapper.append(label);
      const help = document.createElement("button");
      help.type = "button";
      help.className = "field-help";
      const title = label.getAttribute("aria-label") || label.firstChild.textContent.replace("仅用于诊断", "").trim();
      help.setAttribute("aria-label", title + "说明");
      const tip = document.createElement("span");
      tip.id = `tip-${label.closest("[data-zone]")?.dataset.zone ?? this.section}-${field.name}`;
      tip.className = "field-tip";
      tip.setAttribute("role", "tooltip");
      tip.textContent = hint.textContent;
      help.setAttribute("aria-describedby", tip.id);
      wrapper.append(help, tip);
      const show = active => help.setAttribute("aria-expanded", String(active));
      show(false);
      help.onpointerenter = e => { if (e.pointerType === "mouse") show(true); };
      help.onpointerleave = e => { if (e.pointerType === "mouse") show(false); };
      help.onfocus = () => { if (help.matches(":focus-visible")) show(true); };
      help.onblur = () => show(false);
      help.onclick = e => {
        if (e.pointerType === "touch") {
          const open = help.getAttribute("aria-expanded") === "true";
          help.focus({preventScroll:true});
          show(!open);
        } else show(true);
      };
      help.onkeydown = e => { if (e.key === "Escape") show(false); };
    }
  }

  syncPresets() {
    if (this.section !== "weather") return;
    this.draw();
    const {supply_min: min, supply_max: max} = this.draft;
    for (const button of this.editor.querySelectorAll("[data-preset]")) {
      const {points, hint} = curvePresets[button.dataset.preset];
      const valid = min !== null && max !== null && min < max;
      button.disabled = !valid || points.supply_eco < min || points.supply_design > max;
      button.querySelector("small").textContent = !valid ? "请核对上下限" :
        button.disabled ? "超出供水范围" : hint;
      const matches = Object.entries(points).every(([key, value]) => this.draft[key] === value);
      button.setAttribute("aria-pressed", String(matches && !button.disabled));
    }
  }

  updateReport() {
    if (this.draft && this.section === "companion") {
      const light = this.editor.querySelector(".companion-light");
      if (light) light.textContent = companionLight(this.ha,this.draft);
      return;
    }
    if (!this.draft || this.section !== "daytime") return;
    const report = dayReport(this.ha,this.draft,this.snapshot.settings,this.report?.rooms);
    const signals = this.editor.querySelector(".day-readings");
    if (signals && signals.innerHTML !== report.signals) signals.innerHTML = report.signals;
    const banner = this.editor.querySelector(".day-banner");
    const rooms = this.editor.querySelector(".day-rooms");
    if (banner && banner.innerHTML !== report.banner) banner.innerHTML = report.banner;
    if (rooms && rooms.innerHTML !== report.table) rooms.innerHTML = report.table;
  }

  syncSlotNote(card) {
    const room = this.draft.zones[card.dataset.zone];
    const sun = card.querySelector("[name=sun_exposed]");
    if (sun) {
      sun.disabled = !hasWeather(room);
      if (sun.disabled && scheduleRows(room.slots)?.length) sun.checked = room.sun_exposed = false;
    }
    const note = card.querySelector(".slot-note");
    const r = dayResult(this.ha,room);
    note.textContent = !hasWeather(room) ? "" :
      room.mode !== "auto" ? "切回自动模式后执行天气调温" :
      this.draft.daytime?.mode === "off" ? "天气调温已关闭，按最低温度执行" :
      JSON.stringify(room) !== JSON.stringify(this.snapshot.settings.zones[card.dataset.zone]) ||
        JSON.stringify(this.draft.daytime) !== JSON.stringify(this.snapshot.settings.daytime) ? "保存后按新日程计算" :
      r?.target != null ? `${r.slot} · ${r.mode === "preview" ? "预览" : "建议"} ${degree(r.target)} · 计划 ${degree(r.effective)}` :
      r?.next ? `${r.next.slot} · 预估 ${degree(r.next.base)}` : r?.reason || "等待预报";
  }

  editSlot(card) {
    const lines = [...card.querySelectorAll("[data-slot]")];
    const times = new Set();
    const text = lines.map(line => {
      const start = line.querySelector("[data-slot-time]");
      const weather = line.querySelector("[data-slot-kind]").value === "weather";
      const input = line.querySelector("[data-slot-temp]");
      input.step = weather ? "0.5" : "any";
      input.min = weather ? "5" : "";
      input.max = weather ? "35" : "";
      input.setAttribute("aria-label", `${start.value} ${weather ? "最低温度" : "固定温度"}`);
      start.setCustomValidity(times.has(start.value) ? "开始时间不能重复" : "");
      times.add(start.value);
      return `${start.value}=${input.value}${weather ? "@weather" : ""}`;
    });
    const field = card.querySelector("[name=slots]");
    field.value = text.join(" / ");
    this.editField(field);
  }

  slotAction(button) {
    const card = button.closest("[data-zone]");
    const list = card.querySelector(".slot-list");
    const source = card.querySelector(".slot-text");
    const field = source.querySelector("textarea");
    if (button.hasAttribute("data-format")) {
      if (list.hidden) {
        const rows = scheduleRows(field.value);
        if (!rows?.length) {
          field.setCustomValidity("请填写有效的时间和温度，例如 09:00=19@weather");
          field.reportValidity();
          return;
        }
        list.querySelectorAll("[data-slot]").forEach(el => el.remove());
        list.querySelector(".slot-tools").insertAdjacentHTML("beforebegin", rows.map(slotLine).join(""));
        this.editSlot(card);
      }
      list.hidden = !list.hidden;
      source.hidden = !list.hidden;
      for (const input of list.querySelectorAll("input,select")) input.disabled = list.hidden;
      button.textContent = list.hidden ? "时间表" : "文本编辑";
    } else if (button.hasAttribute("data-add-slot")) {
      const used = new Set([...list.querySelectorAll("[data-slot-time]")].map(f => f.value));
      const next = Array.from({length:24},(_,i) => String((i+12)%24).padStart(2,"0") + ":00")
        .find(t => !used.has(t)) || "";
      const later = [...list.querySelectorAll("[data-slot]")].find(line => line.querySelector("[data-slot-time]").value > next);
      const anchor = later || button.parentElement;
      anchor.insertAdjacentHTML("beforebegin",slotLine({time:next,temp:20,weather:false}));
      this.editSlot(card);
      anchor.previousElementSibling.querySelector("[data-slot-time]").focus();
    } else if (list.querySelectorAll("[data-slot]").length > 1) {
      button.closest("[data-slot]").remove();
      this.editSlot(card);
    } else {
      card.querySelector(".slot-note").textContent = "每日时间表至少保留一个时段";
    }
  }

  editDaytime(input) {
    const day = this.draft.daytime;
    const value = input.type === "number" ? num(input.value) :
      input.type === "checkbox" ? input.checked : input.value || null;
    if (input.dataset.cell) {
      const [i,j] = input.dataset.cell.split(",");
      day.matrix[i][j] = value;
    } else {
      day[input.name] = value;
      if (input.name === "early_restore") this.editor.querySelector("[name=restore_time]").disabled = !value;
    }
    this.editor.querySelector("#save").disabled = !this.dirty;
    this.updateReport();
  }

  syncCompanion() {
    if (this.section !== "companion") return;
    const c = this.draft.companion;
    const find = s => this.editor.querySelector(s);
    const zone = this.draft.zones.find(z => z.zone_id === c.zone_id);
    const bound = c.mode !== "off" && zone;
    find("[data-adjust='-1']").disabled = c.cap != null && c.cap - .5 < (bound ? zone.min_temp : 5);
    find("[data-adjust='1']").disabled = c.cap != null && c.cap + .5 > (bound ? zone.max_temp : 35);
    find(".companion-note").textContent = companionIssue(this.draft,this.snapshot.settings);
    find("[name=window_minutes]")?.setCustomValidity(c.window_minutes <= 2*c.burn_minutes ?
      "判断窗口必须大于单次燃烧阈值的两倍" : "");
  }

  redrawCompanion(selector) {
    const open = this.editor.querySelector(".companion-fields details").open;
    this.renderEditor();
    this.editor.querySelector(".companion-fields details").open = open;
    this.editor.querySelector(selector).focus({preventScroll:true});
  }

  editCompanion(input) {
    const c = this.draft.companion;
    const rooms = companionRooms(this.draft);
    if (input.name === "zone_id") {
      const first = !c.zone_id;
      c.zone_id = input.value || null;
      c.trigger_ids = c.zone_id ? rooms.map(z => z.zone_id)
        .filter(id => id !== c.zone_id && (first || c.trigger_ids.includes(id))) : [];
      return this.redrawCompanion("#companion-room");
    }
    if (input.name === "trigger_ids") {
      c.trigger_ids = [...this.editor.querySelectorAll("[name=trigger_ids]:checked")].map(el => el.value);
      this.editor.querySelector(".companion-preview").innerHTML = companionExample(c,rooms);
    } else {
      c[input.name] = input.type === "checkbox" ? input.checked : num(input.value);
    }
    this.syncCompanion();
    this.editor.querySelector("#save").disabled = !this.dirty;
  }

  editField(input) {
    if (!this.draft || this.saving) return;
    if (input.closest("[data-slot]")) return this.editSlot(input.closest("[data-zone]"));
    if (this.section === "daytime") return this.editDaytime(input);
    if (this.section === "companion") return this.editCompanion(input);
    if (!input.name) return;
    const zone = input.closest("[data-zone]");
    const obj = zone ? this.draft.zones[Number(zone.dataset.zone)] : this.draft;
    let value = input.value;
    if (input.type === "number") {
      value = num(value);
      if (input.hasAttribute("data-minutes") && value !== null) {
        const seconds = value * 60;
        value = Math.abs(seconds - Math.round(seconds)) < .00004 ? Math.round(seconds) : Number(seconds.toFixed(8));
      }
    }
    if (input.type === "checkbox") value = input.checked;
    if (input.tagName === "SELECT" && !value) value = null;
    obj[input.name] = value;
    const peer = otherBurner[input.name];
    if (peer) {
      const select = this.editor.querySelector(`select[name="${peer}"]`);
      const options = bindingOptions(this.ha, this.draft, peer);
      select?.replaceChildren(...Object.entries(options).map(([id, text]) =>
        new Option(text, id, false, id === (this.draft[peer] ?? ""))));
    }
    if (["boiler_entity","burner_state_entity"].includes(input.name)) this.syncBurnerConfirmation(true);
    if (zone) this.syncSlotNote(zone);
    if (input.name === "slots") {
      input.setCustomValidity("");
      for (const button of zone.querySelectorAll("[data-schedule]")) {
        button.setAttribute("aria-pressed", String(schedulePresets[button.dataset.schedule][1] === value));
      }
    }
    if (input.name === "boiler_entity") {
      for (const key of Object.keys(checks)) {
        this.draft[key] = false;
        this.editor.querySelector(`[name="${key}"]`).checked = false;
      }
    }
    if (input.name === "entity_id" && !obj.zone_id && !obj.name && value) {
      const attrs = this.ha.states[value]?.attributes || {};
      obj.name = attrs.friendly_name || value.split(".")[1];
      zone.querySelector("[name=name]").value = obj.name;
      const step = num(attrs.target_temp_step);
      if (step >= .1 && step <= 2) {
        obj.target_step = step;
        zone.querySelector("[name=target_step]").value = step;
      }
    }
    if (zone && ["name", "entity_id"].includes(input.name)) {
      zone.querySelector("strong").textContent = obj.name || "新房间";
      zone.querySelector(".icon").innerHTML = svg(roomSymbol(obj.name));
    }
    this.syncPresets();
    this.editor.querySelector("#save").disabled = !this.dirty;
  }

  editorClick(button) {
    if (!button || this.saving) return;
    if (button.id === "cancel") {
      this.cancelEditor();
    } else if (button.id === "show-hints") {
      const show = !this.editor.classList.toggle("no-hints");
      button.setAttribute("aria-checked", String(show));
      this.draw();
    } else if (button.matches("[data-format],[data-add-slot],[data-del-slot]")) {
      this.slotAction(button);
    } else if (button.dataset.companionMode) {
      const invalid = this.editor.querySelector(".companion-advanced [name=window_minutes]:invalid,.companion-advanced [name=burn_minutes]:invalid");
      if (invalid) {
        invalid.closest("details").open = true;
        invalid.reportValidity();
        return;
      }
      this.draft.companion.mode = button.dataset.companionMode;
      this.redrawCompanion("[data-companion-mode][aria-pressed=true]");
    } else if (button.dataset.adjust) {
      const input = this.editor.querySelector("#companion-cap");
      if (!input.value) input.value = defaults.companion.cap;
      else input.stepUp(Number(button.dataset.adjust));
      input.value = input.valueAsNumber.toFixed(1);
      this.editCompanion(input);
    } else if (button.dataset.pref || button.dataset.dayMode) {
      const d = this.draft.daytime;
      if (button.dataset.dayMode) d.mode = button.dataset.dayMode;
      else {
        if (button.dataset.pref === "custom" && !d.matrix) d.matrix = presetMatrix(d.preset);
        d.preset = button.dataset.pref;
      }
      this.renderEditor();
    } else if (button.id === "reset-defaults") {
      const text = {
        bindings:"仅恢复室外读数有效期，保留绑定和核验。",
        weather:"恢复曲线、供水上下限、夜间降温和室温反馈，保留补偿模式。",
        daytime:"恢复均衡偏好和保护参数，清除自定义矩阵，保留模式、绑定、房间日程和供水曲线。",
        companion:"恢复温度上限、时间参数和日照保护，保留陪伴模式与房间选择。",
        zones:"恢复所有房间的温控参数和覆盖策略，保留房间、实体、模式和日程。",
        energy:"仅恢复采暖度日基准温度，保留燃气表。",
      }[this.section] || "只影响当前分组。";
      if (!window.confirm(`恢复「${sections[this.section][0]}」默认值？${text}保存后生效。`)) return;
      if (this.section === "zones") {
        for (const zone of this.draft.zones) Object.assign(zone, defaults.room);
      } else if (["daytime","companion"].includes(this.section)) {
        Object.assign(this.draft[this.section],defaults[this.section]);
      } else {
        Object.assign(this.draft, defaults[this.section]);
      }
      this.renderEditor();
    } else if (button.dataset.section || button.matches("[data-strategy],[data-open-zones]")) {
      const invalid = this.editor.querySelector(".slot-list :invalid");
      if (invalid) {
        invalid.reportValidity();
        return;
      }
      this.section = button.dataset.section || "zones";
      this.renderEditor();
      this.scrollTop = 0;
      this.editor.querySelector(`[data-section="${this.section}"]`)?.focus({preventScroll:true});
    } else if (button.dataset.schedule !== undefined) {
      const field = button.closest("[data-zone]").querySelector("[name=slots]");
      const card = button.closest("[data-zone]");
      field.value = schedulePresets[button.dataset.schedule][1];
      const list = card.querySelector(".slot-list");
      list.querySelectorAll("[data-slot]").forEach(el => el.remove());
      list.querySelector(".slot-tools").insertAdjacentHTML("beforebegin",scheduleRows(field.value).map(slotLine).join(""));
      this.editField(field);
    } else if (button.dataset.preset !== undefined && !button.disabled) {
      const {points} = curvePresets[button.dataset.preset];
      for (const [key, value] of Object.entries(points)) {
        this.editor.querySelector(`[name="${key}"]`).value = value;
      }
      Object.assign(this.draft, points);
      this.syncPresets();
      this.editor.querySelector("#save").disabled = !this.dirty;
    } else if (button.id === "add-zone") {
      this.draft.zones.push({
        zone_id:"", entity_id:"", name:"", mode:"auto", ...defaults.room,
        ...(this.draft.daytime ? {sun_exposed:false} : {}),
        slots:"06:00=22 / 09:00=19 / 17:00=22 / 23:00=20",
      });
      this.renderEditor();
      this.editor.querySelectorAll("[name=entity_id]")[this.draft.zones.length-1].focus();
    } else if (button.classList.contains("remove-zone")) {
      const index = Number(button.closest("[data-zone]").dataset.zone);
      this.draft.zones.splice(index, 1);
      this.renderEditor();
    } else if (button.id === "save") {
      this.saveEditor();
    }
  }

  // A completed switch can revise the configuration. Preserve independent edits,
  // but never apply an old confirmation to a different boiler or sensor.
  rebaseSettings(latest) {
    const base = this.snapshot.settings;
    if (latest.entry_id !== this.snapshot.entry_id) throw Error("采暖系统已切换，请重新打开设置");
    const merged = structuredClone(latest.settings);
    const same = (a,b) => JSON.stringify(a) === JSON.stringify(b);
    let conflict = false;
    for (const [key,value] of Object.entries(this.draft)) {
      if (same(value,base[key])) continue;
      if (same(base[key],merged[key])) merged[key] = value;
      else if (!same(value,merged[key])) conflict = true;
    }
    // Review an automatic plan if neither editor saw this combination of
    // weather settings, sources and participating thermostats before saving.
    const weatherPlan = s => [
      s.daytime, s.outdoor_temperature_entity,
      s.zones.filter(hasWeather).map(z => [z.zone_id,z.entity_id,z.mode,z.slots,z.sun_exposed]).sort(),
    ];
    const daytimeConflict = merged.daytime?.mode === "auto" &&
      !same(weatherPlan(merged),weatherPlan(this.draft)) && !same(weatherPlan(merged),weatherPlan(latest.settings));
    const bindingChanged = ["boiler_entity","burner_state_entity"].some(k => base[k] !== latest.settings[k]);
    // A zone can keep its ID when the bound thermostat changes. Never apply a
    // stale companion choice to the new thermostat during an automatic retry.
    const c = this.draft.companion;
    if (c && c.mode !== "off" && !same(c,base.companion)) {
      const identity = (settings,id) => settings.zones.find(z => z.zone_id === id)?.entity_id;
      const rebound = [c.zone_id,...c.trigger_ids].some(id => identity(base,id) !== identity(latest.settings,id));
      if (rebound || bindingChanged || base.dhw_burner_state_entity !== latest.settings.dhw_burner_state_entity ||
          base.daytime?.lux_entity !== latest.settings.daytime?.lux_entity) {
        merged.companion = latest.settings.companion;
        conflict = true;
      }
    }
    if (bindingChanged) {
      for (const key of ["boiler_entity","burner_state_entity","burner_confirmed",...Object.keys(checks)]) {
        merged[key] = latest.settings[key];
      }
      this.section = "bindings";
    }
    this.draft = merged;
    if (["daytime","companion"].includes(this.section) && !merged[this.section]) this.section = "zones";
    this.snapshot = latest;
    this.recheck = false;
    if (conflict || bindingChanged || daytimeConflict || !this.dirty) {
      this.renderEditor();
      throw Error(bindingChanged ? "热源或燃烧实体已变更，请重新确认用途" :
        daytimeConflict ? "天气调温与其他页面的修改冲突，请核对自动调节的房间、温控器和日程后再保存" :
        conflict ? "部分设置已在其他页面更改，冲突项已显示最新值，请核对后再保存" : "设置已是最新值");
    }
  }

  async saveEditor() {
    if (!this.dirty || this.saving || !this.ha.user?.is_admin) return;
    const error = this.editor.querySelector(".error");
    if (this.draft.burner_state_entity &&
        this.draft.burner_state_entity === this.draft.dhw_burner_state_entity) {
      error.textContent = "采暖和生活热水不能使用同一燃烧实体";
      error.scrollIntoView({block:"nearest"});
      return;
    }
    if (this.heatingRequest || ["starting","stopping","overrun"].includes(this.controls?.phase)) {
      this.recheck = true;
      error.textContent = "采暖开关操作尚未结束，请稍后再保存";
      error.scrollIntoView({block:"nearest"});
      return;
    }
    const invalid = this.editor.querySelector(":invalid:not(fieldset)");
    if (invalid) {
      const details = invalid.closest("details");
      if (details) details.open = true;
      invalid.reportValidity();
      return;
    }
    const {settings} = this.snapshot;
    const issue = companionIssue(this.draft,settings);
    if (issue) {
      error.textContent = issue;
      error.scrollIntoView({block:"nearest"});
      return;
    }
    const removed = settings.zones.filter(old => !this.draft.zones.some(z => z.zone_id === old.zone_id));
    const warning = removed.length ? `将停止协调：${removed.map(z => z.name).join("、")}。` : "";
    const changed = key => JSON.stringify(settings[key]) !== JSON.stringify(this.draft[key]);
    const edited = [changed("zones") && "房间与日程", changed("daytime") && "天气调温",
      changed("companion") && "陪伴供暖",
      [...Object.keys(defaults.weather),"weather_mode"].some(changed) && "锅炉供水"].filter(Boolean);
    const scope = edited.length ? `涉及${edited.join("、")}。` : "";
    const aux = this.draft.companion && this.draft.companion.mode !== "off" && this.draft.zones.some(z => z.aux_load)
      ? "陪伴期间暂停原辅助负载，关闭后恢复原规则。" : "";
    if (!window.confirm(`${warning}${scope}${aux}保存全部修改并重新加载采暖配置？`)) return;
    const session = this.session;
    this.saving = this.backButton.disabled = true;
    this.editor.querySelector(".error").textContent = "";
    for (const el of this.editor.querySelectorAll("button,fieldset")) el.disabled = true;
    this.editor.querySelector("#save").textContent = "正在保存…";
    try {
      if (this.recheck) {
        const latest = await this.ha.callWS({type:"climatepilot/settings/get"});
        if (this.session !== session) return;
        this.rebaseSettings(latest);
      }
      const {entry_id, revision} = this.snapshot;
      const submitted = {...this.draft};
      if (submitted.boiler_entity !== this.snapshot.settings.boiler_entity && Object.keys(checks).some(k => submitted[k])) {
        submitted.verified_boiler_entity = submitted.boiler_entity;
      }
      await this.ha.callWS({type:"climatepilot/settings/save", entry_id, revision, settings:submitted});
      if (this.session !== session) return;
      this.closeEditor();
      const notice = this.shadowRoot.querySelector(".notice");
      notice.textContent = "采暖设置已保存";
      notice.hidden = false;
      clearTimeout(this.noticeTimer);
      this.noticeTimer = setTimeout(() => { notice.hidden = true; }, 4500);
    } catch (error) {
      if (this.session !== session) return;
      this.saving = this.backButton.disabled = false;
      if (["busy", "revision_conflict"].includes(error?.code)) this.recheck = true;
      const alert = this.editor.querySelector(".error");
      alert.textContent = error?.message || "保存失败，请重新读取配置并核对结果。";
      for (const el of this.editor.querySelectorAll("button,fieldset")) el.disabled = false;
      this.syncPresets();
      this.syncCompanion();
      this.editor.querySelector("#save").textContent = "保存设置";
      this.editor.querySelector("#save").disabled = !this.dirty;
      alert.scrollIntoView({block:"nearest"});
    }
  }

  connectedCallback() {
    this.resize.observe(this);
    this.sources = null;
    this.visibility = () => {
      this.clearAdvisor();
      if (this.ha) this.hass = this.ha;
    };
    document.addEventListener("visibilitychange", this.visibility);
    if (this.ha) this.visibility();
    this.timer = setInterval(() => this.refresh(), 300000);
    this.scheduleReminderClock();
  }

  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this.visibility);
    clearInterval(this.timer);
    clearTimeout(this.reminderTimer);
    this.clearAdvisor();
    this.finishHeating();
    if (this.ha) this.renderDashboard();
    this.resize.disconnect();
    this.request = null;
    this.sources = null;
  }

  clearAdvisor() {
    clearTimeout(this.renew);
    clearTimeout(this.expire);
    this.read = this.report = null;
    this.readError = "";
    this.heatingError = "";
  }

  async readAdvisor() {
    const ha = this.ha;
    if (!this.isConnected || document.hidden || ha?.connected === false || !ha?.callWS) return;
    clearTimeout(this.renew);
    const request = this.read = {};
    const start = performance.now();
    const query = {type:"climatepilot/advisor/get"};
    if (this.entryId) query.entry_id = this.entryId;
    // A new request cannot extend the previous response's authorization.
    this.renew = setTimeout(() => this.readAdvisor(), 20000);
    try {
      const result = await ha.callWS(query);
      if (this.read !== request) return;
      const remaining = 30000 - (performance.now() - start);
      if (remaining <= 0 || document.hidden || !result?.rooms ||
          (this.entryId && this.entryId !== result.entry_id) ||
          (this.configId && this.configId !== result.advisor_revision)) {
        throw Error("Advisor response expired");
      }
      this.report = result;
      this.readError = "";
      clearTimeout(this.expire);
      this.expire = setTimeout(() => {
        this.report = null;
        this.heatingError = "";
        this.readError = "采暖助手授权已过期，正在重新核验";
        this.renderDashboard();
      }, remaining);
    } catch {
      if (this.read !== request) return;
      clearTimeout(this.expire);
      this.report = null;
      this.heatingError = "";
      this.readError = "采暖助手暂不可用，请检查连接和查看权限";
    }
    this.renderDashboard();
  }

  scheduleReminderClock() {
    // Recheck the HA date and evening wording even if no entities have changed.
    clearTimeout(this.reminderTimer);
    if (this.isConnected && this.main.querySelector(".heating-reminder.suggest")) {
      this.reminderTimer = setTimeout(() => { this.hass = this.ha; }, 60000 - Date.now() % 60000);
    }
  }

  set hass(hass) {
    if (!hass?.states) return;
    this.toggleAttribute("dark", Boolean(hass.themes?.darkMode));
    const before = this.ha;
    const account = before?.user?.id !== hass.user?.id || before?.user?.is_admin !== hass.user?.is_admin;
    const heat = hass.states["sensor.cp_heating_state"];
    const configId = heat?.attributes?.advisor_revision;
    const entryId = heat?.attributes?.heating_controls?.entry_id;
    const changed = this.entryId !== entryId || this.configId !== configId;
    const online = hass.connected !== false && !document.hidden && this.isConnected;
    // Each read covers both the visible sensors and the restricted detail lists.
    const sensors = Object.keys(hass.states).filter(id => id.includes(".cp_"));
    const removed = this.sensors?.some(id => !hass.states[id]);
    const update = sensors.some(id => hass.states[id] !== before?.states[id]);
    this.sensors = sensors;
    if (account || changed || removed || !online) this.clearAdvisor();
    this.entryId = entryId;
    this.configId = configId;
    this.ha = hass;
    if ((account || !hass.user?.is_admin) && !this.editor.hidden) this.closeEditor();
    if (this.draft && (changed || hass.connected === false)) this.recheck = true;
    if (this.draft && update) {
      for (const card of this.editor.querySelectorAll("[data-zone]")) this.syncSlotNote(card);
    }
    this.settingsButton.hidden = !hass.user?.is_admin || !this.editor.hidden;
    const previous = this.controls;
    this.controls = heatingControls(hass);
    if (account || changed || hass.connected === false || !this.controls || this.controls.entry_id !== previous?.entry_id ||
        (this.readbackTimer && this.controls.revision !== this.heatingRequest.revision)) {
      this.finishHeating();
    } else if (this.controls.revision !== previous.revision) {
      this.heatingError = "";
    }
    const ids = [PROBES, BURNER].filter(id => hass.states[id]);
    const sources = ids.join(",");
    if (account || changed || this.sources !== sources) {
      this.sources = sources;
      this.ids = ids;
      this.history = null;
      this.request = null;
      this.refresh();
    }
    if (online && (!this.read || update)) this.readAdvisor();
    this.renderDashboard();
  }

  renderDashboard() {
    this.updateReport();
    const markup = dashboard(this.ha, this.controls, this.report, this.readError);
    if (this.markup !== markup) {
      const open = new Set([...this.main.querySelectorAll("details[open]")].map(d => d.dataset.detail));
      const scroll = this.main.querySelector(".timeline")?.scrollTop;
      const focus = this.shadowRoot.activeElement;
      const index = [...this.main.querySelectorAll("button,summary,.timeline")].indexOf(focus);
      // Keep the plotted height through a state refresh, before any layout read
      // can clamp the user's scroll position to an empty chart.
      const curves = this.main.querySelector(".curves");
      this.main.innerHTML = markup;
      if (curves) this.main.querySelector(".curves").replaceWith(curves);
      this.markup = markup;
      for (const detail of this.main.querySelectorAll("details")) detail.open = open.has(detail.dataset.detail);
      this.main.querySelector(".timeline").scrollTop = scroll || 0;
      if (index >= 0) {
        const next = focus.dataset.zoneId ?
          [...this.main.querySelectorAll(".power")].find(el => el.dataset.zoneId === focus.dataset.zoneId) :
          this.main.querySelectorAll("button,summary,.timeline")[index];
        if (next && next.dataset.entity === focus.dataset.entity && next.dataset.zoneId === focus.dataset.zoneId) {
          next.focus({preventScroll:true});
        }
      }
    }
    this.scheduleReminderClock();
    this.syncHeating();
    this.draw();
  }

  async refresh() {
    if (!this.isConnected || !this.ha || this.request) return;
    if (!this.ids.length || !this.ha.callWS) {
      this.history = {message:"暂无可读取的供回水或燃烧历史"};
      this.draw();
      return;
    }
    const request = this.request = {};
    const end = Date.now() / 1000;
    try {
      const result = await this.ha.callWS({
        type:"history/history_during_period", entity_ids:this.ids,
        start_time:new Date((end-DAY)*1000).toISOString(), end_time:new Date(end*1000).toISOString(),
        include_start_time_state:true, significant_changes_only:false, minimal_response:false, no_attributes:false,
      });
      if (request !== this.request) return;
      this.history = {end, ...historySeries(result, end-DAY, end)};
    } catch (error) {
      if (request !== this.request) return;
      this.history = {message:"历史数据读取失败，请检查 HA 历史记录和实体访问权限。"};
      console.warn("ClimatePilot history unavailable", error);
    } finally {
      if (this.request === request) this.request = null;
    }
    this.draw();
  }

  draw() {
    if (!this.editor.hidden) {
      const preview = this.editor.querySelector(".curve-preview");
      if (!preview) return;
      const attrs = entity(this.ha.states, SUGGESTION, true).attrs;
      const invalid = !!this.editor.querySelector("input:invalid") ||
        Object.keys(defaults.weather).some(key => this.draft[key] == null);
      const html = curvePreview(this.draft, this.snapshot.settings, attrs, preview.clientWidth - 24, invalid);
      if (this.preview?.node !== preview || this.preview.html !== html) {
        preview.innerHTML = html;
        this.preview = {node:preview, html};
      }
      return;
    }
    const chart = this.main.querySelector(".chart");
    if (!chart || !this.ha || this.main.hidden) return;
    const width = chart.parentElement.clientWidth;
    // The configured curve exists even before the first outdoor reading.
    const item = entity(this.ha.states, SUGGESTION, true);
    const tab = this.tab || (this.ids.length ? "history" : "weather");
    for (const button of this.main.querySelectorAll(".tabs button")) {
      button.setAttribute("aria-pressed", String(button.id === tab));
    }
    const zone = this.ha.config?.time_zone;
    const data = tab === "history" ? this.history : this.ha.states[SUGGESTION];
    const confirmed = this.report?.heating_since;
    if (this.last?.chart === chart && this.last.width === width && this.last.tab === tab &&
        this.last.data === data && this.last.zone === zone && this.last.confirmed === confirmed) return;
    chart.innerHTML = tab === "history" ? historyChart(this.history, width, zone, confirmed) : weatherChart(item, width);
    this.last = {chart, width, tab, data, zone, confirmed};
  }
}

if (!customElements.get("climatepilot-panel")) {
  customElements.define("climatepilot-panel", ClimatePilotPanel);
}
