"""The look of the dashboard: one stylesheet (served from the bot itself: no fonts or files from the internet are needed)."""

import hashlib

CSS = """
:root {
  color-scheme: dark;
  --bg: #120c2b; --bg2: #1a1240; --card: #221955; --card2: #2a2063; --line: #382d78; --line2: #4a3d92;
  --text: #efebff; --muted: #a9a1da; --faint: #7f77b8;
  --gold: #f7c948; --gold2: #e39a1c; --goldtext: #2b1a00;
  --good: #4fd9a0; --bad: #ff6d80; --warn: #ffc857; --info: #8ab4ff;
  --radius: 14px; --shadow: 0 8px 28px rgba(5, 2, 20, .45);
  --font: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, "Noto Sans", sans-serif, "Apple Color Emoji", "Segoe UI Emoji";
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; font: 16px/1.5 var(--font); color: var(--text);
  background: radial-gradient(1200px 600px at 75% -10%, #3b2a86 0%, transparent 60%), radial-gradient(900px 500px at 0% 0%, #2a1c66 0%, transparent 55%), var(--bg);
  background-attachment: fixed; min-height: 100vh;
}
a { color: var(--gold); text-decoration: none; }
a:hover { text-decoration: underline; }
code { font: .9em var(--mono); background: rgba(255, 255, 255, .08); padding: .1em .4em; border-radius: 6px; }
h1, h2, h3 { line-height: 1.2; margin: 0 0 .5rem; }
h1 { font-size: 1.7rem; } h2 { font-size: 1.25rem; } h3 { font-size: 1rem; }
p { margin: 0 0 .75rem; }
.muted { color: var(--muted); } .faint { color: var(--faint); } .small { font-size: .875rem; }
.wrap { width: min(1180px, 100% - 32px); margin-inline: auto; }

/* header */
.top { position: sticky; top: 0; z-index: 10; background: rgba(18, 12, 43, .88); backdrop-filter: blur(10px); border-bottom: 1px solid var(--line); }
.top .wrap { display: flex; align-items: center; gap: 18px; min-height: 60px; flex-wrap: wrap; padding-block: 8px; }
.brand { display: flex; align-items: center; gap: 10px; font-weight: 800; color: var(--text); letter-spacing: .2px; }
.brand:hover { text-decoration: none; }
.brand .crown { font-size: 1.5rem; filter: drop-shadow(0 2px 6px rgba(247, 201, 72, .45)); }
.brand small { display: block; font-weight: 600; color: var(--muted); font-size: .72rem; letter-spacing: .08em; text-transform: uppercase; }
nav { display: flex; gap: 4px; flex: 1; flex-wrap: wrap; }
nav a { color: var(--muted); padding: 8px 14px; border-radius: 999px; font-weight: 600; }
nav a:hover { color: var(--text); background: rgba(255, 255, 255, .06); text-decoration: none; }
nav a.on { color: var(--goldtext); background: linear-gradient(180deg, var(--gold), var(--gold2)); }
main { padding: 26px 0 60px; }
footer { padding: 20px 0 40px; color: var(--faint); font-size: .85rem; }

/* cards and grids */
.grid { display: grid; gap: 16px; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); }
.grid.tiles { grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); }
.card { background: linear-gradient(180deg, var(--card2), var(--card)); border: 1px solid var(--line); border-radius: var(--radius); padding: 18px 20px; box-shadow: var(--shadow); }
.card h2, .card h3 { display: flex; align-items: center; gap: 8px; }
.card + .card { margin-top: 16px; }
.grid > .card + .card { margin-top: 0; }
.tile { text-align: left; }
.gap { margin-top: 16px; }
.tile .label { color: var(--muted); font-size: .78rem; text-transform: uppercase; letter-spacing: .08em; font-weight: 700; }
.tile .value { font-size: 1.6rem; font-weight: 800; margin-top: 2px; }
.pill { display: inline-flex; align-items: center; gap: 6px; padding: 3px 12px; border-radius: 999px; font-size: .85rem; font-weight: 700; border: 1px solid transparent; }
.pill.good { color: #06301f; background: var(--good); } .pill.bad { color: #3a0510; background: var(--bad); }
.pill.on { color: var(--good); border-color: rgba(79, 217, 160, .45); background: rgba(79, 217, 160, .1); }
.pill.off { color: var(--warn); border-color: rgba(255, 200, 87, .4); background: rgba(255, 200, 87, .08); }
.pill.none { color: var(--faint); border-color: var(--line2); }
.status-text { line-height: 1.65; overflow-wrap: anywhere; }
.status-text strong { color: #fff; }
.page-head { display: flex; align-items: center; gap: 16px; margin-bottom: 20px; flex-wrap: wrap; }
.page-head h1 { margin: 0; }
.page-head .spacer { flex: 1; }
.section-title { margin: 28px 0 12px; display: flex; align-items: baseline; gap: 12px; }
.section-title .muted { font-size: .9rem; font-weight: 500; }

/* servers */
.server { display: flex; gap: 14px; align-items: center; color: var(--text); }
.server:hover { text-decoration: none; border-color: var(--gold); }
.server .meta { min-width: 0; } .server .name { font-weight: 800; overflow-wrap: anywhere; }
ul.plain { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
dl.facts { display: grid; grid-template-columns: max-content 1fr; gap: 6px 18px; margin: 0; }
dl.facts dt { font-weight: 700; color: var(--muted); }
dl.facts dd { margin: 0; overflow-wrap: anywhere; }
td details.more { margin-top: 0; }
.icon { width: 52px; height: 52px; flex: none; border-radius: 16px; background: linear-gradient(135deg, #5a43c4, #2c2070); display: grid; place-items: center; font-weight: 800; color: #fff; overflow: hidden; border: 1px solid var(--line2); }
.icon img { width: 100%; height: 100%; object-fit: cover; display: block; }
.icon.big { width: 72px; height: 72px; border-radius: 20px; font-size: 1.5rem; }
.subnav { display: flex; gap: 6px; flex-wrap: wrap; margin: 0 0 18px; }
.subnav a { padding: 6px 14px; border: 1px solid var(--line2); border-radius: 999px; color: var(--muted); font-weight: 600; font-size: .9rem; }
.subnav a:hover { color: var(--text); border-color: var(--gold); text-decoration: none; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; }
.chip { display: flex; align-items: center; gap: 8px; background: rgba(0, 0, 0, .2); border: 1px solid var(--line); border-radius: 999px; padding: 4px 6px 4px 12px; font-size: .9rem; }

/* forms */
form { margin: 0; }
.field { display: grid; gap: 4px; padding: 12px 0; border-top: 1px solid var(--line); }
.field:first-of-type { border-top: 0; }
.field > label, .field > .lab { font-weight: 700; }
.help { color: var(--muted); font-size: .88rem; }
.field.inline { grid-template-columns: 1fr auto; align-items: center; column-gap: 16px; }
.field.inline .help { grid-column: 1; }
.field.inline .control { grid-row: 1 / span 2; grid-column: 2; }
input[type=number], input[type=password], input[type=text], input[type=datetime-local], select, textarea {
  width: 100%; background: #140e33; color: var(--text); border: 1px solid var(--line2); border-radius: 10px; padding: 9px 12px; font: inherit;
}
input[type=number] { width: 8.5em; }
textarea { resize: vertical; font-family: var(--mono); font-size: .92rem; }
select { min-width: 14em; }
input:focus, select:focus, textarea:focus, button:focus-visible, a:focus-visible, summary:focus-visible { outline: 3px solid rgba(247, 201, 72, .55); outline-offset: 2px; }
.unit { color: var(--muted); margin-left: 8px; }
.switch { display: inline-flex; align-items: center; gap: 10px; cursor: pointer; font-weight: 700; user-select: none; }
.switch input { appearance: none; -webkit-appearance: none; width: 46px; height: 26px; border-radius: 999px; background: #3a3070; border: 1px solid var(--line2); position: relative; cursor: pointer; transition: background .15s; flex: none; margin: 0; }
.switch input::after { content: ""; position: absolute; top: 2px; left: 2px; width: 20px; height: 20px; border-radius: 50%; background: #d8d2ff; transition: transform .15s; }
.switch input:checked { background: var(--good); border-color: var(--good); }
.switch input:checked::after { transform: translateX(20px); background: #06301f; }
.actions { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-top: 14px; }
.btn, button { font: inherit; font-weight: 800; cursor: pointer; border-radius: 12px; padding: 10px 18px; border: 1px solid transparent; color: var(--goldtext); background: linear-gradient(180deg, var(--gold), var(--gold2)); }
.btn:hover, button:hover { filter: brightness(1.07); text-decoration: none; }
.btn.quiet, button.quiet { color: var(--text); background: rgba(255, 255, 255, .07); border-color: var(--line2); }
.btn.danger, button.danger { color: #fff; background: linear-gradient(180deg, #e5485f, #b52a42); }
.btn.disabled, button:disabled { opacity: .5; cursor: not-allowed; filter: none; }
.inline-form { display: inline; }
.notice { border-radius: 12px; padding: 12px 16px; margin-bottom: 16px; border: 1px solid; font-weight: 600; }
.notice.ok { color: #c9ffe9; background: rgba(79, 217, 160, .12); border-color: rgba(79, 217, 160, .5); }
.notice.error { color: #ffd3da; background: rgba(255, 109, 128, .12); border-color: rgba(255, 109, 128, .55); }
.notice.warn { color: #ffefc7; background: rgba(255, 200, 87, .1); border-color: rgba(255, 200, 87, .5); }
.err-text { color: var(--bad); }

.field.wide > label { display: grid; gap: 6px; }
.field h3 { margin: 0 0 8px; }
.field form > label { display: grid; gap: 4px; font-weight: 700; }
.preview { background: #140e33; border: 1px solid var(--line2); border-radius: 12px; padding: 12px 14px; max-width: 34rem; }
.said { white-space: pre-wrap; overflow-wrap: anywhere; }
.embed { position: relative; background: var(--card); border-radius: 8px; overflow: hidden; margin-top: 8px; padding: 0 12px 0 18px; }
.embed .bar { position: absolute; left: 0; top: 0; width: 6px; height: 100%; }
.embed > div { padding: 10px 0; display: grid; gap: 6px; min-width: 0; }

/* tables */
.tablewrap { overflow-x: auto; border-radius: 10px; }
.tablewrap + p { margin-top: 14px; }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; padding: 9px 12px; border-bottom: 1px solid var(--line); vertical-align: middle; }
th { color: var(--muted); font-size: .78rem; text-transform: uppercase; letter-spacing: .08em; }
tr:last-child td { border-bottom: 0; }
td.num { font-variant-numeric: tabular-nums; white-space: nowrap; }
.rules td:first-child { font-weight: 700; }
.rules input[type=number] { width: 6em; }
.rules select { min-width: 0; width: auto; }

/* the log */
.logbox { background: #0d0824; border: 1px solid var(--line); border-radius: 12px; padding: 6px 0; font: .82rem/1.5 var(--mono); overflow-x: auto; }
.logline { display: grid; grid-template-columns: 9.5em 6.5em 1fr; gap: 10px; padding: 2px 14px; white-space: pre-wrap; overflow-wrap: anywhere; }
.logline:hover { background: rgba(255, 255, 255, .04); }
.logline .t { color: var(--faint); } .logline .lv { font-weight: 700; }
.lv.INFO { color: var(--info); } .lv.WARNING { color: var(--warn); } .lv.ERROR, .lv.CRITICAL { color: var(--bad); } .lv.DEBUG { color: var(--faint); }
.logline.ERROR, .logline.CRITICAL { background: rgba(255, 109, 128, .07); }
.logline .src { color: var(--faint); }
.filters { display: flex; gap: 10px; flex-wrap: wrap; align-items: end; margin-bottom: 14px; }
.filters label { display: grid; gap: 4px; font-size: .85rem; color: var(--muted); font-weight: 700; }
.filters select, .filters input[type=text] { width: auto; min-width: 9em; }

/* login */
.login { min-height: 100vh; display: grid; place-items: center; padding: 20px; }
.login .card { width: min(420px, 100%); text-align: center; }
.login .crown { font-size: 3rem; filter: drop-shadow(0 4px 14px rgba(247, 201, 72, .5)); }
.login form { text-align: left; margin-top: 14px; }
.login label { font-weight: 700; display: block; margin-bottom: 6px; }
.login button { width: 100%; margin-top: 14px; }

.dropzone { position: relative; display: grid; place-items: center; text-align: center; min-height: 150px; padding: 22px; border: 2px dashed var(--line2); border-radius: var(--radius); background: rgba(255, 255, 255, .03); transition: border-color .15s, background .15s; }
.dropzone.over, .dropzone:hover { border-color: var(--gold); background: rgba(247, 201, 72, .07); }
.dropzone input[type=file] { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; }
.dropzone .big { font-size: 2.2rem; line-height: 1; }
.dropzone-text { font-weight: 700; margin-top: 6px; }
form.busy .dropzone { opacity: .6; pointer-events: none; }
.steps { list-style: none; padding: 0; margin: 14px 0 0; display: grid; gap: 8px; }
.steps li { display: grid; grid-template-columns: 2em 1fr; gap: 4px 8px; align-items: start; padding: 10px 12px; border: 1px solid var(--line); border-radius: 12px; background: rgba(255, 255, 255, .03); }
.steps .mark { font-size: 1.1rem; text-align: center; }
.steps .note { grid-column: 2; color: var(--muted); font-size: .88rem; }
.steps li.run { border-color: var(--gold); } .steps li.ok .mark { color: var(--good); } .steps li.fail { border-color: rgba(255, 109, 128, .6); } .steps li.fail .mark { color: var(--bad); } .steps li.wait { opacity: .6; }
pre.detail { white-space: pre-wrap; overflow-wrap: anywhere; font-family: var(--mono); font-size: .82rem; background: rgba(0, 0, 0, .3); border: 1px solid var(--line); border-radius: 10px; padding: 10px 12px; margin: 10px 0 0; }
details.more { margin-top: 16px; } details.more summary { cursor: pointer; font-weight: 700; color: var(--muted); } details.more ul { color: var(--muted); }
.checkrow { display: flex; gap: 10px; align-items: center; margin-top: 12px; font-weight: 600; } .checkrow input { width: auto; }

/* health charts and the other version-10 pages */
.grid.charts { grid-template-columns: repeat(auto-fit, minmax(min(100%, 460px), 1fr)); }
.chart { width: 100%; height: auto; display: block; margin-top: 6px; }
.chart text { font: 12px var(--font); fill: var(--muted); }
.chart text.value { fill: var(--text); font-weight: 700; font-size: 13px; }
.chart .grid { stroke: rgba(255, 255, 255, .08); stroke-width: 1; }
.chart .base { stroke: rgba(255, 255, 255, .22); stroke-width: 1; }
.chart .mark { stroke: rgba(255, 200, 87, .55); stroke-width: 1; }
.chart .line { fill: none; stroke: #338ced; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.chart .area { fill: #338ced; opacity: .1; }
.chart .dot { fill: #338ced; stroke: var(--card); stroke-width: 2; }
.chart .hit { fill: transparent; }
.chart .bar { stroke: none; }
.chart.rows { max-width: 640px; }
.page-note { margin-top: 16px; }
.chart .bar.messages, .legend .bar.messages { fill: #338ced; }
.chart .bar.joins, .legend .bar.joins { fill: #00a888; }
.chart .bar.leaves, .legend .bar.leaves { fill: #e76624; }
.chart .bar.voice, .legend .bar.voice { fill: #9887ef; }
ul.legend { display: flex; flex-wrap: wrap; gap: 6px 18px; list-style: none; margin: 4px 0 0; padding: 0; font-size: .9rem; }
ul.legend li { display: flex; align-items: center; gap: 8px; }
ul.legend svg { flex: none; }
.chart .hit:hover { fill: rgba(255, 255, 255, .07); }
.stack { display: grid; gap: 8px; }
.stack input[type=text] { max-width: 22em; }
.actions.tight { margin-top: 0; }
.pager { justify-content: space-between; }
td.reason { overflow-wrap: anywhere; min-width: 12em; }
ol.queue { margin: 0 0 8px; padding-left: 1.4em; color: var(--muted); }
.name { font-weight: 800; overflow-wrap: anywhere; }

@media (max-width: 640px) {
  .chart text { font-size: 18px; }
  .chart text.value { font-size: 19px; }
  h1 { font-size: 1.4rem; }
  .top .wrap { gap: 4px 10px; }
  .top .wrap > form { margin-left: auto; order: 2; }
  .brand { order: 1; }
  nav { order: 3; flex: 1 0 100%; flex-wrap: nowrap; overflow-x: auto; padding-bottom: 2px; }
  nav a { padding: 6px 12px; white-space: nowrap; }
  .field.inline { grid-template-columns: 1fr; }
  .field.inline .control { grid-row: auto; grid-column: 1; margin-top: 4px; }
  .logline { grid-template-columns: 1fr; gap: 0; padding-block: 6px; border-bottom: 1px solid rgba(255, 255, 255, .05); }
  .card { padding: 16px; }
  dl.facts { grid-template-columns: 1fr; gap: 0; }
  dl.facts dd { margin-bottom: 8px; }
}
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
"""

CSS_VERSION = hashlib.sha256(CSS.encode("utf-8")).hexdigest()[:10]


RESTART_JS = """(function () {
  var started = Date.now();
  function check() {
    fetch('/restarting?ping=' + Date.now(), { cache: 'no-store' }).then(function (reply) {
      if (reply.ok && Date.now() - started > 12000) { location.href = '/'; } else { setTimeout(check, 3000); }
    }).catch(function () { setTimeout(check, 3000); });
  }
  setTimeout(check, 4000);
})();
"""


UPDATE_JS = """(function () {
  var form = document.getElementById('upload-form');
  if (!form) { return; }
  var input = form.querySelector('input[type=file]');
  var zone = form.querySelector('.dropzone');
  var text = form.querySelector('.dropzone-text');
  function go() {
    if (!input.files || !input.files.length) { return; }
    text.textContent = 'Uploading ' + input.files[0].name + ' ...';
    form.classList.add('busy');
    form.submit();
  }
  input.addEventListener('change', go);
  ['dragenter', 'dragover'].forEach(function (name) { zone.addEventListener(name, function () { zone.classList.add('over'); }); });
  ['dragleave', 'drop'].forEach(function (name) { zone.addEventListener(name, function () { zone.classList.remove('over'); }); });
})();
"""
