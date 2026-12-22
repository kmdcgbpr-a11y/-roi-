/* 面板样式：以字符串形式注入 Shadow DOM，避免宿主页面样式干扰
   颜色全部走 CSS 变量：中性色 / 语义色在这里定义（浅色 + 深色两套），
   主题强调色（--accent*）由 panel.js 按用户设置内联写到 .qf-wrap 上 */
globalThis.QFPanelCSS = `
:host { all: initial; }
* { box-sizing: border-box; }
.qf-wrap {
  --bg: #ffffff; --bg-soft: #f7f8fb; --surface: #ffffff; --surface-2: #f4f6fa;
  --ink: #1f2430; --ink-2: #344054; --ink-3: #101828; --muted: #667085; --faint: #98a2b3;
  --line: #e6e9f0; --line-soft: #eef1f6; --input-line: #d5dbe6;
  --ok: #15803d; --ok-soft: #dcfce7; --ok-line: #bbf7d0; --ok-ink: #166534;
  --warn: #b45309; --warn-soft: #fff3d6; --warn-line: #fde08a; --warn-ink: #8a5300;
  --bad: #b91c1c; --bad-soft: #ffe4e2; --bad-line: #fecaca; --bad-ink: #991b1b;
  --purple: #6d28d9; --purple-soft: #ede9fe;
  --accent: #2563eb; --accent-strong: #1d4ed8; --accent-soft: #eff6ff; --accent-line: #bfdbfe; --accent-ink: #1d4ed8; --accent-contrast: #ffffff; --accent-ring: rgba(37,99,235,.16);
  --toast-bg: rgba(17,24,39,.94); --toast-ink: #ffffff;
  --shadow: 0 18px 50px rgba(15,23,42,.16), 0 0 0 1px rgba(15,23,42,.05);
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif; font-size: 13px; line-height: 1.5; color: var(--ink);
}
.qf-wrap[data-theme="dark"] {
  --bg: #141a24; --bg-soft: #1a2130; --surface: #1b2333; --surface-2: #222c3f;
  --ink: #e6edf7; --ink-2: #cdd7e5; --ink-3: #f1f5fb; --muted: #9aa7bd; --faint: #7c8aa2;
  --line: #2a3548; --line-soft: #222c3d; --input-line: #36445c;
  --ok: #4ade80; --ok-soft: #12301f; --ok-line: #1f5133; --ok-ink: #86efac;
  --warn: #fbbf24; --warn-soft: #33270e; --warn-line: #5a431a; --warn-ink: #fcd34d;
  --bad: #f87171; --bad-soft: #3a1a1c; --bad-line: #5c2a2e; --bad-ink: #fca5a5;
  --purple: #c4b5fd; --purple-soft: #2a2350;
  --toast-bg: rgba(230,237,247,.95); --toast-ink: #111827;
  --shadow: 0 18px 50px rgba(0,0,0,.5), 0 0 0 1px rgba(255,255,255,.06);
}

.qf-bubble { position: fixed; right: 24px; bottom: 96px; width: 54px; height: 54px; border-radius: 50%; background: var(--accent); color: var(--accent-contrast); display: flex; align-items: center; justify-content: center; box-shadow: 0 8px 22px var(--accent-ring); cursor: pointer; user-select: none; font-weight: 700; font-size: 15px; letter-spacing: 1px; transition: transform .15s ease, background .15s ease; z-index: 2147483646; }
.qf-bubble:hover { transform: scale(1.06); background: var(--accent-strong); }
.qf-bubble-badge { position: absolute; top: -4px; right: -4px; min-width: 18px; height: 18px; padding: 0 4px; border-radius: 9px; background: var(--bad); color: #fff; font-size: 11px; line-height: 18px; text-align: center; font-weight: 600; box-shadow: 0 0 0 2px var(--bg); }

.qf-panel { position: fixed; right: 20px; top: 72px; width: 452px; max-width: calc(100vw - 24px); background: var(--bg); border-radius: 16px; box-shadow: var(--shadow); display: flex; flex-direction: column; overflow: hidden; z-index: 2147483647; }
.qf-panel.hidden { display: none; }

.qf-head { background: var(--surface); color: var(--ink); border-bottom: 1px solid var(--line); padding: 11px 12px 11px 14px; display: flex; align-items: center; justify-content: space-between; cursor: move; user-select: none; }
.qf-brand { display: flex; align-items: center; gap: 9px; min-width: 0; }
.qf-logo { width: 30px; height: 30px; border-radius: 9px; background: var(--accent); color: var(--accent-contrast); display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 15px; flex: none; }
.qf-brand b { display: block; font-size: 14px; font-weight: 600; letter-spacing: .2px; color: var(--ink); }
.qf-brand small { display: block; font-size: 11px; color: var(--muted); margin-top: 1px; white-space: nowrap; }
.qf-head-btns { display: flex; align-items: center; gap: 6px; flex: none; }
.qf-icon { width: 26px; height: 26px; border-radius: 8px; border: 1px solid transparent; background: var(--surface-2); color: var(--ink-2); cursor: pointer; font-size: 14px; line-height: 1; display: inline-flex; align-items: center; justify-content: center; font-family: inherit; }
.qf-icon:hover { background: var(--accent-soft); color: var(--accent-ink); }
.qf-theme-dot { width: 26px; height: 26px; border-radius: 50%; border: 1px solid var(--line); background: var(--surface); display: inline-flex; align-items: center; justify-content: center; cursor: pointer; padding: 0; flex: none; }
.qf-theme-dot:hover { border-color: var(--accent); }
.qf-theme-dot i { display: block; width: 13px; height: 13px; border-radius: 50%; background: var(--accent); }

.qf-theme-pop { position: absolute; top: 54px; right: 12px; width: 250px; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; box-shadow: var(--shadow); padding: 10px 12px 11px; z-index: 30; }
.qf-theme-pop .ttl { font-size: 12px; font-weight: 600; color: var(--ink-2); margin-bottom: 7px; }
.qf-swatches { display: flex; flex-wrap: wrap; gap: 6px; }
.qf-swatch { width: 22px; height: 22px; border-radius: 50%; border: 2px solid var(--surface); box-shadow: 0 0 0 1px var(--line); cursor: pointer; padding: 0; flex: none; }
.qf-swatch.on { box-shadow: 0 0 0 2px var(--accent); }
.qf-theme-row { display: flex; align-items: center; gap: 6px; margin-top: 10px; }
.qf-theme-row input[type="color"] { width: 30px; height: 26px; padding: 0; border: 1px solid var(--input-line); border-radius: 7px; background: var(--surface); cursor: pointer; flex: none; }
.qf-theme-row .qf-inp { padding: 5px 7px; font-size: 12px; }
.qf-theme-row .btn { padding: 6px 8px; font-size: 11.5px; }
.qf-theme-seg { display: flex; gap: 4px; margin-top: 10px; }
.qf-theme-seg button { flex: 1; border: 1px solid var(--input-line); background: var(--surface); color: var(--ink-2); border-radius: 8px; padding: 6px 4px; font-size: 11.5px; cursor: pointer; font-family: inherit; white-space: nowrap; }
.qf-theme-seg button:hover { border-color: var(--accent); color: var(--accent-ink); }
.qf-theme-seg button.on { background: var(--accent-soft); border-color: var(--accent); color: var(--accent-ink); font-weight: 600; }

.qf-tabs { display: flex; gap: 2px; padding: 0 8px; border-bottom: 1px solid var(--line-soft); background: var(--bg-soft); }
.qf-tab { position: relative; border: 0; background: transparent; padding: 9px 10px 8px; font-size: 13px; color: var(--muted); cursor: pointer; border-bottom: 2px solid transparent; font-family: inherit; white-space: nowrap; }
.qf-tab:hover { color: var(--accent-ink); }
.qf-tab.active { color: var(--accent-ink); font-weight: 600; border-bottom-color: var(--accent); }
.qf-tab-badge { display: inline-block; min-width: 16px; height: 16px; line-height: 16px; padding: 0 4px; margin-left: 3px; border-radius: 8px; background: var(--surface-2); color: var(--ink-2); font-size: 10.5px; font-weight: 600; vertical-align: 1px; }
.qf-tab-badge.hot { background: var(--accent); color: var(--accent-contrast); }
.qf-tab-badge.warn { background: var(--warn-soft); color: var(--warn); }

.qf-body { padding: 12px 14px 14px; overflow-y: auto; max-height: min(66vh, 640px); min-height: 180px; background: var(--bg); }
.qf-body::-webkit-scrollbar { width: 8px; }
.qf-body::-webkit-scrollbar-thumb { background: var(--input-line); border-radius: 4px; }

.qf-foot { border-top: 1px solid var(--line-soft); background: var(--bg-soft); padding: 7px 14px; font-size: 11.5px; color: var(--muted); display: flex; justify-content: space-between; gap: 8px; }
.qf-foot b { color: var(--ink); font-weight: 600; }

.qf-sec { margin-bottom: 12px; }
.qf-sec:last-child { margin-bottom: 0; }
.qf-sec-title { font-size: 12px; font-weight: 600; color: var(--ink-2); margin: 0 0 7px; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.qf-sec-title span.hint { font-weight: 400; color: var(--faint); font-size: 11.5px; }

.qf-btns { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }
.btn { font-family: inherit; font-size: 12.5px; line-height: 1; padding: 8px 12px; border-radius: 8px; border: 1px solid var(--input-line); background: var(--surface); color: var(--ink-2); cursor: pointer; white-space: nowrap; transition: all .12s ease; }
.btn:hover { border-color: var(--accent); color: var(--accent-ink); background: var(--accent-soft); }
.btn:active { transform: translateY(1px); }
.btn.primary { background: var(--accent); border-color: var(--accent); color: var(--accent-contrast); font-weight: 600; }
.btn.primary:hover { background: var(--accent-strong); border-color: var(--accent-strong); color: var(--accent-contrast); }
.btn.soft { background: var(--accent-soft); border-color: var(--accent-line); color: var(--accent-ink); }
.btn.soft:hover { background: var(--accent-soft); border-color: var(--accent); }
.btn.warn { background: var(--warn-soft); border-color: var(--warn-line); color: var(--warn); }
.btn.warn:hover { background: var(--warn-soft); border-color: var(--warn); }
.btn.danger { background: var(--bad-soft); border-color: var(--bad-line); color: var(--bad); }
.btn.danger:hover { background: var(--bad-soft); border-color: var(--bad); }
.btn.sm { padding: 6px 9px; font-size: 12px; border-radius: 7px; }
.btn.block { width: 100%; justify-content: center; }
.btn.qf-need, .btn.primary.qf-need { background: var(--bad-soft); border-color: var(--bad); color: var(--bad-ink); font-weight: 700; }
.btn.qf-need:hover, .btn.primary.qf-need:hover { background: var(--bad-soft); border-color: var(--bad); color: var(--bad-ink); filter: brightness(.97); }
.btn:disabled { opacity: .45; cursor: not-allowed; filter: grayscale(.2); }
.btn:disabled:hover { border-color: var(--input-line); color: var(--ink-2); background: var(--surface); }
.btn.primary:disabled:hover { background: var(--accent); border-color: var(--accent); color: var(--accent-contrast); }

.qf-card { border: 1px solid var(--line); border-radius: 12px; padding: 10px 11px; background: var(--surface); margin-bottom: 8px; }
.qf-card:last-child { margin-bottom: 0; }
.qf-card.sel { border-color: var(--accent); background: var(--accent-soft); box-shadow: 0 0 0 1px var(--accent) inset; }
.qf-card.click { cursor: pointer; }
.qf-card.click:hover { border-color: var(--accent-line); }

.qf-split { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.qf-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.qf-grow { flex: 1; min-width: 0; }
.qf-name { font-weight: 600; font-size: 12.8px; color: var(--ink-3); word-break: break-all; }
.qf-muted { color: var(--muted); font-size: 12px; }
.qf-small { font-size: 11.5px; color: var(--faint); }
.qf-mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11.5px; }
.qf-ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.qf-mt6 { margin-top: 6px; } .qf-mt10 { margin-top: 10px; } .qf-mb6 { margin-bottom: 6px; } .qf-mb10 { margin-bottom: 10px; }

.qf-badge { display: inline-flex; align-items: center; height: 19px; padding: 0 8px; border-radius: 999px; font-size: 11px; font-weight: 600; white-space: nowrap; line-height: 1; }
.qf-badge.blue { background: var(--accent-soft); color: var(--accent-ink); }
.qf-badge.amber { background: var(--warn-soft); color: var(--warn); }
.qf-badge.red { background: var(--bad-soft); color: var(--bad); }
.qf-badge.green { background: var(--ok-soft); color: var(--ok); }
.qf-badge.gray { background: var(--surface-2); color: var(--ink-2); }
.qf-badge.purple { background: var(--purple-soft); color: var(--purple); }

.qf-alert { border-radius: 10px; padding: 9px 11px; font-size: 12.2px; border: 1px solid; margin-bottom: 9px; line-height: 1.55; }
.qf-alert:last-child { margin-bottom: 0; }
.qf-alert b { font-weight: 600; }
.qf-alert.info { background: var(--accent-soft); border-color: var(--accent-line); color: var(--accent-ink); }
.qf-alert.ok { background: var(--ok-soft); border-color: var(--ok-line); color: var(--ok-ink); }
.qf-alert.warn { background: var(--warn-soft); border-color: var(--warn-line); color: var(--warn-ink); }
.qf-alert.danger { background: var(--bad-soft); border-color: var(--bad-line); color: var(--bad-ink); }

.qf-empty { text-align: center; color: var(--faint); padding: 26px 10px; font-size: 12.5px; line-height: 1.8; }
.qf-empty b { display: block; color: var(--muted); font-size: 13px; margin-bottom: 2px; }

.qf-group { display: flex; align-items: center; gap: 10px; padding: 9px 11px; border: 1px solid var(--line); border-radius: 12px; background: var(--surface); cursor: pointer; margin-bottom: 7px; transition: all .12s ease; }
.qf-group:hover { border-color: var(--accent-line); background: var(--bg-soft); }
.qf-group.sel { border-color: var(--accent); background: var(--accent-soft); box-shadow: 0 0 0 1px var(--accent) inset; }
.qf-radio { width: 15px; height: 15px; border-radius: 50%; border: 1.5px solid var(--input-line); flex: none; display: flex; align-items: center; justify-content: center; }
.qf-group.sel .qf-radio { border-color: var(--accent); }
.qf-group.sel .qf-radio::after { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--accent); }

.qf-mat-list { max-height: 210px; overflow-y: auto; border: 1px solid var(--line-soft); border-radius: 10px; padding: 4px; background: var(--bg-soft); }
.qf-mat { display: flex; align-items: center; gap: 7px; padding: 5px 7px; border-radius: 6px; font-size: 12px; }
.qf-mat:hover { background: var(--accent-soft); }
.qf-mat .id { font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 11.5px; color: var(--ink); }
.qf-dot { width: 7px; height: 7px; border-radius: 50%; flex: none; }
.qf-dot.ok { background: var(--ok); } .qf-dot.warn { background: var(--warn); } .qf-dot.red { background: var(--bad); } .qf-dot.gray { background: var(--faint); }

.qf-inp, .qf-textarea, .qf-select { width: 100%; font-family: inherit; font-size: 12.5px; color: var(--ink); border: 1px solid var(--input-line); border-radius: 8px; padding: 7px 9px; background: var(--surface); outline: none; transition: border-color .12s ease, box-shadow .12s ease; }
.qf-inp:focus, .qf-textarea:focus, .qf-select:focus { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-ring); }
.qf-inp.err, .qf-textarea.err { border-color: var(--bad); background: var(--bad-soft); }
.qf-textarea { min-height: 86px; resize: vertical; line-height: 1.5; }
.qf-select { padding: 6px 8px; }
.qf-label { display: block; font-size: 11.5px; color: var(--muted); margin-bottom: 3px; }
.qf-field { margin-bottom: 8px; }
.qf-field.manual { background: var(--warn-soft); border: 1px solid var(--warn-line); border-radius: 10px; padding: 8px 9px 9px; margin-bottom: 7px; }
.qf-field.manual .qf-label { color: var(--warn-ink); font-weight: 600; }
.qf-field .suggest { font-weight: 400; color: var(--warn); margin-left: 4px; }
.qf-grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }

.qf-check { display: flex; align-items: flex-start; gap: 7px; font-size: 12.3px; color: var(--ink-2); cursor: pointer; padding: 6px 0; }
.qf-check input { margin: 2px 0 0; accent-color: var(--accent); width: 14px; height: 14px; flex: none; }

.qf-plan { display: flex; align-items: center; gap: 8px; padding: 6px 8px; border-radius: 8px; font-size: 12.3px; }
.qf-plan:hover { background: var(--bg-soft); }
.qf-plan input { accent-color: var(--accent); }
.qf-plan { align-items: flex-start; }
.qf-plan input { margin-top: 2px; }
.qf-plan .nm { flex: 1; min-width: 0; font-size: 12px; line-height: 1.4; word-break: break-all; }
.qf-plan .qf-small, .qf-plan .qf-badge { margin-top: 1px; flex: none; }

.qf-kv { display: grid; grid-template-columns: 82px 1fr; gap: 4px 8px; font-size: 12.3px; }
.qf-kv .k { color: var(--muted); }
.qf-kv .v { color: var(--ink-3); word-break: break-all; }

.qf-log { display: grid; grid-template-columns: 62px 34px 1fr; gap: 6px; padding: 6px 4px; border-bottom: 1px dashed var(--line-soft); font-size: 12px; align-items: start; }
.qf-log:last-child { border-bottom: 0; }
.qf-log .t { color: var(--faint); font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 11px; padding-top: 1px; }
.qf-log .lv { font-size: 10.5px; font-weight: 700; text-align: center; border-radius: 4px; padding: 1px 0; margin-top: 1px; }
.qf-log .lv.info { background: var(--surface-2); color: var(--ink-2); }
.qf-log .lv.ok { background: var(--ok-soft); color: var(--ok); }
.qf-log .lv.warn { background: var(--warn-soft); color: var(--warn); }
.qf-log .lv.error { background: var(--bad-soft); color: var(--bad); }
.qf-log .a { font-weight: 600; color: var(--ink); }
.qf-log .d { color: var(--muted); word-break: break-all; }

.qf-fillres { margin: 6px 0 0; padding: 0; list-style: none; font-size: 12px; }
.qf-fillres li { display: flex; gap: 6px; align-items: baseline; padding: 2px 0; }
.qf-fillres .st { flex: none; width: 44px; font-size: 10.5px; font-weight: 700; }
.qf-fillres .st.filled { color: var(--ok); } .qf-fillres .st.not_found { color: var(--warn); } .qf-fillres .st.unsupported, .qf-fillres .st.readonly, .qf-fillres .st.mismatch { color: var(--bad); } .qf-fillres .st.skipped { color: var(--muted); }

.qf-toast { position: absolute; left: 50%; bottom: 46px; transform: translate(-50%, 8px); background: var(--toast-bg); color: var(--toast-ink); padding: 8px 15px; border-radius: 999px; font-size: 12.3px; opacity: 0; pointer-events: none; transition: all .18s ease; max-width: 88%; text-align: center; z-index: 5; }
.qf-toast.show { opacity: 1; transform: translate(-50%, 0); }

.qf-divider { height: 1px; background: var(--line-soft); margin: 11px 0; }
.qf-tag { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px; background: var(--surface-2); color: var(--ink-2); font-size: 11.5px; font-family: ui-monospace, Menlo, Consolas, monospace; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.qf-raw { font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 11px; color: var(--ink-2); white-space: pre-wrap; word-break: break-all; background: var(--bg-soft); border: 1px solid var(--line-soft); border-radius: 8px; padding: 8px; max-height: 160px; overflow: auto; }

.qf-tabs { overflow-x: auto; scrollbar-width: none; }
.qf-tabs::-webkit-scrollbar { display: none; }
.qf-tab { padding: 9px 7px 8px; font-size: 12.5px; }
.qf-chip { border: 1px solid var(--input-line); background: var(--surface); color: var(--ink-2); border-radius: 999px; padding: 3px 10px; font-size: 11.5px; cursor: pointer; font-family: inherit; white-space: nowrap; }
.qf-chip:hover { border-color: var(--accent); color: var(--accent-ink); }
.qf-chip.active { background: var(--accent-soft); border-color: var(--accent); color: var(--accent-ink); font-weight: 600; }
.qf-record-hit { padding: 7px 8px; border: 1px solid var(--line-soft); border-radius: 10px; background: var(--bg-soft); }
.qf-dash-item { padding: 6px 0; border-bottom: 1px dashed var(--line-soft); }
.qf-dash-item:last-child { border-bottom: 0; }
.qf-icon.qf-icon-wide { width: auto; padding: 0 9px; font-size: 12px; font-weight: 600; }

/* 流速监控（v1.10.0） */
.qf-mon-flow { display: flex; align-items: center; gap: 8px; }
.qf-mon-flow .qf-grow { min-width: 0; }
.qf-mon-speed { font-size: 18px; font-weight: 700; color: var(--ink-3); font-variant-numeric: tabular-nums; letter-spacing: -.2px; line-height: 1.2; }
.qf-card.qf-mon-card-bad { border-color: var(--bad-line); box-shadow: inset 3px 0 0 var(--bad); }
.qf-card.qf-mon-del-plan { border-color: var(--warn-line); box-shadow: inset 3px 0 0 var(--warn); }
.qf-mon-delchk { cursor: pointer; white-space: nowrap; gap: 4px; }
.qf-mon-delchk input { accent-color: var(--bad); margin: 0; }
.qf-mon-bad { color: var(--bad); }
.qf-spark { flex: none; display: block; overflow: visible; }
.qf-spark .base { stroke: var(--line); stroke-width: 1; }
.qf-spark .curve { fill: none; stroke: var(--accent); stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
.qf-mon-card-bad .qf-spark .curve { stroke: var(--bad); }
.qf-mon-nospark { flex: none; width: 118px; text-align: right; line-height: 1.35; }
.qf-bar { height: 4px; border-radius: 2px; background: var(--surface-2); overflow: hidden; margin-top: 4px; }
.qf-bar i { display: block; height: 100%; border-radius: 2px; background: var(--accent); }
.qf-bar.warn i { background: var(--warn); }
.qf-bar.bad i { background: var(--bad); }
/* v1.11.0：状态徽标可点筛选 / 动作标注 / 待删素材 */
button.qf-mon-st { border: 0; cursor: pointer; font-family: inherit; }
button.qf-mon-st:hover { filter: brightness(.97); }
button.qf-mon-st.active { box-shadow: 0 0 0 2px var(--accent); }
.qf-spark .mark { stroke: var(--warn); stroke-width: 1; stroke-dasharray: 2 2; }
.qf-mon-card-bad .qf-spark .mark { stroke: var(--warn); }
.qf-mon-marks { margin-top: 6px; padding-top: 6px; border-top: 1px dashed var(--line-soft); }
.qf-mon-mark { font-size: 11.5px; line-height: 1.65; color: var(--ink-2); display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; padding: 2px 0; }
.qf-mon-mark b { color: var(--ink-3); font-weight: 600; white-space: nowrap; }
.qf-mon-mark .qf-ok { color: var(--ok); }
.qf-mon-mark .qf-bad { color: var(--bad); }
.qf-mon-mat { display: flex; align-items: flex-start; gap: 6px; font-size: 12px; line-height: 1.5; padding: 3px 0; cursor: pointer; word-break: break-all; color: var(--ink-2); }
.qf-mon-mat input { flex: none; margin-top: 2px; accent-color: var(--accent); }

/* v1.14.0：追投前缺 ROI / 出价 → 面板内补填弹窗 */
.qf-ask-mask { position: absolute; inset: 0; z-index: 30; display: flex; align-items: center; justify-content: center; padding: 14px; background: rgba(15,23,42,.42); border-radius: 16px; }
.qf-ask { width: 100%; max-width: 384px; padding: 12px 13px; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; box-shadow: 0 14px 36px rgba(15,23,42,.24); }
.qf-ask-inp { width: 100%; font-size: 15px; padding: 8px 10px; font-variant-numeric: tabular-nums; }
.qf-inp.qf-need, .qf-ask-inp.qf-need { border-color: var(--bad); box-shadow: 0 0 0 3px var(--bad-soft); }
.qf-ask-err { color: var(--bad); min-height: 16px; margin-top: 4px; }

@media (prefers-reduced-motion: reduce) {
  .qf-wrap *, .qf-wrap *::before, .qf-wrap *::after { transition: none !important; animation: none !important; }
}
`;
