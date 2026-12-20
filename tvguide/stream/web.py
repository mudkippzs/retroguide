"""The browser app served to LAN devices: player + channel switcher + guide.

Self-contained single page (no external JS/CSS, so it works on a LAN with no
internet). The Python side only injects the initial channel slug; everything
else is driven by the ``/api/now`` and ``/api/schedule/<slug>`` JSON endpoints.
"""
from __future__ import annotations

import json

from .tokens import TOKENS_CSS
from .accounts_ui import ACCOUNTS_CSS, ACCOUNT_CHROME, ACCOUNT_DIALOG

_PAGE = r"""<!doctype html>
<html lang=en>
<head>
<meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name=theme-color content="#070b12">
<title>RetroGuide</title>
<style>
__TOKENS__
__ACCOUNTS_CSS__
*{box-sizing:border-box}
html,body{height:100%}
body{
  margin:0; background:
    radial-gradient(1200px 600px at 80% -10%, var(--bloom), transparent 60%),
    radial-gradient(900px 500px at -10% 110%, rgba(255,94,138,.06), transparent 60%),
    var(--bg);
  color:var(--text); font-family:var(--font);
  -webkit-font-smoothing:antialiased;
}
/* CRT overlay: scanlines + vignette + gentle flicker, gated by data-crt.
   Scoped to the screen only -- the surrounding UI stays crisp. */
.crtfx{position:absolute;inset:0;z-index:2;pointer-events:none;display:none}
html[data-crt="on"] .crtfx{display:block}
html[data-crt="on"] .crtfx::before{content:"";position:absolute;inset:0;
  background:repeating-linear-gradient(rgba(0,0,0,calc(var(--scan)*1.4)) 0 1px,
    transparent 1px 3px);mix-blend-mode:multiply;animation:flick 5s infinite steps(60)}
html[data-crt="on"] .crtfx::after{content:"";position:absolute;inset:0;
  background:radial-gradient(120% 120% at 50% 50%,transparent 58%,rgba(0,0,0,.55) 100%);
  box-shadow:inset 0 0 80px rgba(0,0,0,.5)}
@keyframes flick{0%,100%{opacity:.9}50%{opacity:1}}
html[data-crt="on"] .screen{border-radius:22px/16px}
html[data-crt="on"] .screen video{filter:saturate(1.12) contrast(1.04)}
/* B&W toggle desaturates the picture ONLY (a black-and-white set) */
html[data-bw="on"] .screen video{filter:grayscale(1) contrast(1.08) brightness(1.02)!important}
body::before{content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
  background-image:linear-gradient(rgba(54,224,200,.035) 1px,transparent 1px),
    linear-gradient(90deg,rgba(54,224,200,.035) 1px,transparent 1px);
  background-size:42px 42px; mask-image:radial-gradient(circle at 50% 40%,#000,transparent 85%)}
.app{position:relative;z-index:1;display:flex;flex-direction:column;height:100dvh}

/* ---- HUD top bar ---- */
header{display:flex;align-items:center;gap:14px;padding:12px 18px;
  border-bottom:1px solid var(--border);
  box-shadow:0 1px 0 rgba(54,224,200,.18);backdrop-filter:blur(6px)}
.brand{font-weight:800;letter-spacing:1px;font-size:18px;white-space:nowrap}
.brand b{color:var(--accent)}
.live{display:inline-flex;align-items:center;gap:6px;font-size:10px;font-weight:800;
  letter-spacing:2px;color:var(--now);border:1px solid var(--now);
  padding:3px 8px;border-radius:999px;background:transparent;cursor:pointer;
  font-family:var(--font)}
.live i{width:7px;height:7px;border-radius:50%;background:var(--now);
  box-shadow:0 0 8px var(--now);animation:pulse 1.6s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.25}}
.hdr-mid{flex:1;min-width:0;text-align:center}
.hdr-ch{font-weight:700;font-size:14px}
.hdr-show{color:var(--muted);font-size:12px;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.clock{font-family:var(--mono);
  font-size:15px;color:var(--accent);letter-spacing:1px;white-space:nowrap}
.skin{display:flex;align-items:center;gap:6px}
.skin select{background:var(--panel2);color:var(--text);border:1px solid var(--border);
  border-radius:7px;padding:5px 6px;font-size:11px;font-family:var(--font)}
.tg-btn{background:var(--panel2);color:var(--muted);border:1px solid var(--border);
  border-radius:7px;padding:5px 9px;font-size:11px;font-weight:800;letter-spacing:1px;
  cursor:pointer}
.tg-btn.on{color:var(--on-accent);background:var(--accent);border-color:var(--accent);
  box-shadow:0 0 10px var(--bloom)}
.panel.binge .search{width:100%;margin:0 0 8px;background:var(--panel2);color:var(--text);
  border:1px solid var(--border);border-radius:7px;padding:6px 8px;font-family:var(--font)}
.panel.binge .seg{display:flex;gap:6px;margin-bottom:8px}
.b-row{padding:8px 6px;border-bottom:1px solid var(--border);cursor:pointer}
.b-row:hover{background:var(--now-wash)}
.bt{font-weight:700}
.bs,.bmeta{color:var(--muted);font-size:11px}
.qtools{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
.qtools button,.qbtn{background:var(--panel2);color:var(--text);border:1px solid var(--border);
  border-radius:6px;padding:4px 7px;cursor:pointer;font-size:11px}
.b-back{display:inline-block;margin:6px 0;color:var(--accent);cursor:pointer}

/* ---- main layout ---- */
main{flex:1;min-height:0;display:flex;gap:0;padding:16px;overflow:hidden;
  --side-w:380px}
@media(max-width:920px){main{flex-direction:column;overflow:auto}
  .stage{min-height:auto}.screen{flex:0 0 auto}
  video{height:auto;aspect-ratio:16/9}
  .side-handle{display:none!important}
  .side{position:fixed;top:58px;right:0;bottom:0;z-index:15;
    width:min(92vw,var(--side-w))!important;max-width:100%;
    padding:12px;background:var(--bg);border-left:1px solid var(--border);
    box-shadow:-16px 0 48px rgba(0,0,0,.55);
    transform:translateX(105%);opacity:1;pointer-events:none;
    transition:transform .22s ease}
  main.side-open .side{transform:none;pointer-events:auto;flex:none}}

.stage{flex:1 1 auto;min-width:0;min-height:0;display:flex;flex-direction:column;gap:14px}
.screen{position:relative;flex:1 1 auto;min-height:0;background:#000;
  border:1px solid var(--border);
  border-radius:14px;overflow:hidden;box-shadow:0 0 0 1px rgba(0,0,0,.4),
  0 20px 60px rgba(0,0,0,.55)}
.screen::before,.screen::after{content:"";position:absolute;width:18px;height:18px;
  border:2px solid var(--accent);opacity:.7;z-index:3;pointer-events:none}
.screen::before{top:10px;left:10px;border-right:0;border-bottom:0;border-radius:4px 0 0 0}
.screen::after{bottom:10px;right:10px;border-left:0;border-top:0;border-radius:0 0 4px 0}
video{display:block;width:100%;height:100%;object-fit:contain;background:#000}
.screen .badge{position:absolute;top:12px;right:12px;z-index:4;font-size:10px;
  font-weight:800;letter-spacing:2px;color:#fff;background:rgba(255,94,138,.92);
  padding:4px 9px;border-radius:6px;box-shadow:0 0 14px rgba(255,94,138,.6)}
.screen .bug{position:absolute;top:12px;left:12px;z-index:4;height:38px;width:auto;
  max-width:120px;opacity:.9;filter:drop-shadow(0 2px 6px rgba(0,0,0,.7))}
.clogo{width:22px;height:22px;object-fit:contain;border-radius:4px;flex:0 0 auto}

.nowbar{flex:0 0 auto;background:linear-gradient(180deg,var(--panel2),var(--panel));
  border:1px solid var(--border);border-radius:14px;padding:16px 18px}
.nowbar .eyebrow{font-size:10px;letter-spacing:2px;font-weight:800;color:var(--accent)}
.nowbar h2{margin:6px 0 2px;font-size:21px;font-weight:800;line-height:1.15}
.nowbar .sub{color:var(--muted);font-size:13px}
.nowbar .blurb{margin-top:10px;color:#c7d0de;font-size:13px;line-height:1.5;
  max-height:4.5em;overflow:hidden}
.bar{margin-top:14px;height:6px;border-radius:6px;background:#0a1018;overflow:hidden;
  border:1px solid var(--border)}
.bar > i{display:block;height:100%;width:0;background:linear-gradient(90deg,var(--accent),#7af7e4);
  box-shadow:0 0 10px rgba(54,224,200,.6)}
.times{display:flex;justify-content:space-between;margin-top:6px;font-size:11px;
  color:var(--muted);font-family:"JetBrains Mono",ui-monospace,monospace}

/* ---- side panels (slide-out + resizable) ---- */
.side-handle{flex:0 0 0;width:0;margin:0;padding:0;border:0;opacity:0;
  cursor:col-resize;align-self:stretch;position:relative;touch-action:none;
  transition:opacity .15s,flex-basis .2s,width .2s,margin .2s}
main.side-open .side-handle{flex:0 0 8px;width:8px;margin:0 6px;opacity:1}
.side-handle::after{content:"";position:absolute;top:20%;bottom:20%;left:2px;
  right:2px;border-radius:4px;background:var(--border)}
.side-handle:hover::after,main.resizing .side-handle::after{background:var(--accent);
  box-shadow:0 0 10px var(--bloom)}
main.resizing,main.resizing *{cursor:col-resize!important;user:none!important;
  transition:none!important}
.side{flex:0 0 0;width:0;min-width:0;min-height:0;display:flex;flex-direction:column;
  gap:14px;overflow:hidden;opacity:0;transform:translateX(18px);pointer-events:none;
  transition:width .22s ease,flex-basis .22s ease,opacity .18s ease,transform .22s ease}
main.side-open .side{flex:0 0 var(--side-w);width:var(--side-w);opacity:1;
  transform:none;pointer-events:auto}
.sidetab{position:fixed;top:50%;right:0;z-index:16;transform:translateY(-50%);
  background:var(--panel2);color:var(--accent);border:1px solid var(--border);
  border-right:0;border-radius:10px 0 0 10px;padding:14px 8px;font-size:12px;
  font-weight:800;letter-spacing:1px;cursor:pointer;writing-mode:vertical-rl;
  text-orientation:mixed;box-shadow:-6px 0 20px rgba(0,0,0,.35);display:none}
.sidetab:hover{background:var(--accent);color:var(--on-accent)}
body.side-closed .sidetab{display:block}
.panel{background:var(--panel);border:1px solid var(--border);border-radius:14px;
  display:flex;flex-direction:column;min-height:0;overflow:hidden}
.panel.collapsed{display:none}
.panel > h3{margin:0;padding:12px 15px;font-size:11px;letter-spacing:2px;
  font-weight:800;color:var(--muted);border-bottom:1px solid var(--border);
  display:flex;justify-content:space-between;align-items:center}
.panel .scroll{overflow:auto;padding:8px}
.channels{flex:0 0 auto;max-height:46%}
.guide{flex:1 1 auto}
.side.ch-only .channels,.side.guide-only .guide{flex:1 1 auto;max-height:none}

.chip{display:flex;align-items:center;gap:11px;padding:9px 10px;border-radius:10px;
  cursor:pointer;border:1px solid transparent;transition:.12s}
.chip:hover{background:var(--panel2)}
.chip.active{background:var(--panel2);border-color:var(--ca)}
.chip .barv{width:4px;align-self:stretch;border-radius:3px;background:var(--ca);
  box-shadow:0 0 8px var(--ca);opacity:.85}
.chip .num{font-family:"JetBrains Mono",monospace;font-size:11px;color:var(--muted);
  width:16px;text-align:center}
.chip .meta{flex:1;min-width:0}
.chip .cn{font-weight:700;font-size:13.5px;display:flex;align-items:center;gap:7px}
.chip .cs{color:var(--muted);font-size:11.5px;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.chip .mini{margin-top:5px;height:3px;border-radius:3px;background:#0a1018;overflow:hidden}
.chip .mini > i{display:block;height:100%;width:0;background:var(--ca)}
.onair{font-size:9px;font-weight:800;letter-spacing:1px;color:var(--now);
  border:1px solid var(--now);padding:1px 5px;border-radius:5px}

.daypart{font-size:10px;letter-spacing:2px;font-weight:800;color:var(--accent);
  padding:14px 8px 5px}
.g-row{display:flex;gap:11px;padding:8px;border-radius:9px;border:1px solid transparent}
.g-row.now{background:var(--now-wash);border-color:rgba(255,94,138,.4)}
.g-row .gt{font-family:"JetBrains Mono",monospace;font-size:12px;color:var(--muted);
  width:46px;flex:0 0 auto;padding-top:1px}
.g-row.now .gt{color:var(--now)}
.g-row .gm{flex:1;min-width:0}
.g-row .gtitle{font-size:13.5px;font-weight:600}
.g-row .gsub{font-size:11.5px;color:var(--muted);white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.g-row .gblurb{font-size:11px;color:var(--muted);margin-top:2px;line-height:1.35;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.g-row.missing{opacity:.45}
.g-row.now .gtitle{color:#fff}
.empty{color:var(--muted);font-size:13px;padding:24px;text-align:center}

/* ---- guide view toggle ---- */
.gv{display:flex;gap:4px}
.vb{background:transparent;border:1px solid var(--border);color:var(--muted);
  font-size:9px;font-weight:800;letter-spacing:1px;padding:3px 8px;border-radius:6px;
  cursor:pointer}
.vb.on{color:var(--on-accent);background:var(--accent);border-color:var(--accent)}

/* ---- timeline / EPG grid ---- */
.gridwrap{flex:1 1 auto;overflow:auto;position:relative}
.ginner{position:relative}
.gruler{position:sticky;top:0;height:22px;z-index:5;background:var(--panel);
  border-bottom:1px solid var(--border)}
.gcorner{position:sticky;left:0;display:inline-block;width:96px;height:22px;
  z-index:6;background:var(--panel)}
.gh{position:absolute;top:5px;font-size:10px;color:var(--muted);font-family:var(--mono);
  white-space:nowrap;border-left:1px solid var(--border);padding-left:4px;height:16px}
.glane{position:relative;height:52px;border-top:1px solid var(--border)}
.glabel{position:sticky;left:0;z-index:4;width:96px;height:100%;
  display:flex;align-items:center;gap:6px;padding:0 8px;font-size:11px;
  font-weight:700;background:var(--panel2);border-right:2px solid var(--ca)}
.glabel .gdot{width:4px;align-self:stretch;margin:8px 0;border-radius:2px;
  background:var(--ca);box-shadow:0 0 6px var(--ca)}
.gblock{position:absolute;top:5px;height:42px;overflow:hidden;cursor:pointer;
  background:var(--panel2);border:1px solid var(--ca);border-radius:6px;
  padding:4px 6px;box-sizing:border-box}
.gblock:hover{background:#1b2a3c}
.gblock.now{background:rgba(255,94,138,.12);border-color:var(--now)}
.gblock .gbt{font-size:11px;font-weight:600;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.gblock .gbs{font-size:9.5px;color:var(--muted);white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.gnow{position:absolute;top:22px;width:2px;background:var(--now);z-index:3;
  box-shadow:0 0 8px var(--now)}
/* channel-change static: a brief noise burst flashed over the screen */
.static{position:absolute;inset:0;z-index:6;pointer-events:none;opacity:0;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='2' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E");
  background-size:cover;mix-blend-mode:screen}
.static.go{animation:st .22s steps(3) forwards}
@keyframes st{0%{opacity:.85}100%{opacity:0}}
.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:20;
  background:var(--panel2);border:1px solid var(--accent);color:var(--text);
  padding:10px 16px;border-radius:10px;font-size:13px;opacity:0;transition:.25s;
  box-shadow:0 10px 30px rgba(0,0,0,.5)}
.toast.show{opacity:1}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-thumb{background:#223048;border-radius:8px}
::-webkit-scrollbar-track{background:transparent}
</style>
</head>
<body>
<div class=app>
  <header>
    <div class=brand>RETRO<b>GUIDE</b></div>
    <button class=live id=golive title="Return to the live broadcast clock"><i></i>LIVE</button>
    <div class=hdr-mid>
      <div class=hdr-ch id=hch>&mdash;</div>
      <div class=hdr-show id=hshow></div>
    </div>
    <div class=skin>
      <select id=era title="Broadcast era">
        <option value=70s>70s</option>
        <option value=80s>80s</option>
        <option value=90s>90s</option>
        <option value=00s>00s</option>
      </select>
      <button id=togch class="tg-btn on" title="Channels panel">CH</button>
      <button id=togguide class="tg-btn on" title="TV Guide panel">GUIDE</button>
      <button id=binge class=tg-btn title="Binge mode: browse the library, build a queue, and play on demand">BINGE</button>
      <button id=cc class=tg-btn title="English subtitles">CC</button>
      <button id=bw class=tg-btn title="Black &amp; white picture">B&amp;W</button>
      <button id=crt class=tg-btn title="CRT scanlines">CRT</button>
      <button id=pip class=tg-btn title="Picture in picture">PiP</button>
      <button id=last class=tg-btn title="Last channel: flip between this channel and the previous one (L)">LAST</button>
      <select id=audioout class=audio-output aria-label="Audio output" title="Choose speakers or headphones for playback"><option value="">System audio</option></select>
      <button id=airplay class=tg-btn title="AirPlay: send playback to an Apple TV or speaker">AIR</button>
      <button id=startover class=tg-btn title="Watch this program from the beginning and leave the live clock">START</button>
      __ACCOUNT_CHROME__
    </div>
    <div class=clock id=clock>--:--:--</div>
  </header>
  <main id=main class=side-open>
    <section class=stage>
      <div class=screen>
        <video id=v autoplay controls playsinline></video>
        <div class=static id=static></div>
        <div class=crtfx></div>
        <img class=bug id=bug alt="" style=display:none>
        <span class=badge id=badge style=display:none>ON AIR</span>
      </div>
      <div class=nowbar>
        <div class=eyebrow id=eyebrow>NOW PLAYING</div>
        <h2 id=ntitle>Tuning in&hellip;</h2>
        <div class=sub id=nsub></div>
        <div class=blurb id=nblurb></div>
        <div class=bar><i id=nprog></i></div>
        <div class=times><span id=tstart title="Program start, local clock time"></span><span id=tend title="Program end, local clock time"></span></div>
      </div>
    </section>
    <div class=side-handle id=sidehandle title="Drag to resize"></div>
    <aside class=side id=side>
      <div class="panel channels" id=chpanel>
        <h3>CHANNELS</h3>
        <div class=scroll id=chanlist></div>
      </div>
      <div class="panel binge" id=bingepanel style=display:none>
        <h3>BINGE</h3>
        <input class=search id=bsearch placeholder="Search your library…" title="Filter series and films by name">
        <div class=seg>
          <button id=seg-series class="vb on" title="Browse series">SERIES</button>
          <button id=seg-films class=vb title="Browse films">FILMS</button>
          <button id=seg-queue class=vb title="Show the shared binge queue">QUEUE</button>
        </div>
        <div class=scroll id=bingelist></div>
      </div>
      <div class="panel guide" id=guidepanel>
        <h3><span class=gv><button id=vlist class="vb on">LIST</button><button id=vgrid class=vb>GRID</button></span><span id=guidech style="color:var(--accent)"></span></h3>
        <div class=scroll id=guidelist></div>
        <div class=gridwrap id=gridwrap style=display:none></div>
      </div>
    </aside>
  </main>
</div>
<button class=sidetab id=sidetab title="Show side panels">PANELS</button>
<div class=toast id=toast></div>
__ACCOUNT_DIALOG__
<script src="/static/hls.min.js"></script>
<script src="/static/accounts.js"></script>
<script>
const INITIAL = __INITIAL__;
const $ = s => document.querySelector(s);
const v = $('#v');

// Only Apple devices need HLS -- iOS/iPadOS and macOS Safari can't play our
// open-ended progressive MP4. Everyone else (Windows/Linux/Android, all
// browsers) keeps the lower-latency MP4 path, which starts in ~1s vs HLS's
// multi-second segment buffering. We gate on the *platform*, not just
// canPlayType, because some non-Apple browsers (e.g. Android Chrome) also
// report HLS support but are far happier on MP4.
const _ua = navigator.userAgent || '';
const IS_APPLE =
  /iPad|iPhone|iPod/.test(_ua) ||
  (navigator.platform === 'MacIntel' && (navigator.maxTouchPoints || 0) > 1) ||  // iPadOS
  (/Macintosh/.test(_ua) && /Safari/.test(_ua) && !/Chrome|Chromium|Edg|OPR|Firefox/.test(_ua));
const USE_HLS = __HLS__ && IS_APPLE &&
  (v.canPlayType('application/vnd.apple.mpegurl') !== '' ||
   v.canPlayType('application/x-mpegURL') !== '');
console.info('[RetroGuide] stream path:', USE_HLS ? 'HLS (Apple)' : 'MP4');

/* ---- retro skin (era / CRT / B&W) ---- */
const root = document.documentElement;
function applySkin(){
  root.dataset.era = localStorage.retro_era || "__ERA__";
  root.dataset.crt = localStorage.retro_crt || "__CRT__";
  root.dataset.bw  = localStorage.retro_bw  || "__BW__";
  const era=$('#era'); if(era) era.value=root.dataset.era;
  $('#crt').classList.toggle('on', root.dataset.crt==='on');
  $('#bw').classList.toggle('on', root.dataset.bw==='on');
}
$('#era').onchange = e => { localStorage.retro_era = e.target.value; applySkin(); };
$('#crt').onclick = () => { localStorage.retro_crt = root.dataset.crt==='on'?'off':'on'; applySkin(); };
$('#bw').onclick  = () => { localStorage.retro_bw  = root.dataset.bw==='on'?'off':'on'; applySkin(); };
applySkin();

/* ---- English subtitles (burned in; reloads the stream) ---- */
let subsOn = localStorage.retro_subs === 'on';
function applySubs(){ $('#cc').classList.toggle('on', subsOn); }
$('#cc').onclick = () => {
  subsOn = !subsOn;
  localStorage.retro_subs = subsOn ? 'on' : 'off';
  applySubs();
  reloadCaptions();
  toast(subsOn ? 'Subtitles: English' : 'Subtitles off');
};
applySubs();

/* ---- side panels: slide in/out + resizable width ---- */
const mainEl = $('#main');
const sideEl = $('#side');
const SIDE_MIN = 260, SIDE_MAX = 640, SIDE_DEFAULT = 380;
let chOpen = localStorage.retro_ch_open !== '0';
let guideOpen = localStorage.retro_guide_open !== '0';
function sideWidth(){
  const w = parseInt(localStorage.retro_side_w || SIDE_DEFAULT, 10);
  return Math.max(SIDE_MIN, Math.min(SIDE_MAX, isFinite(w) ? w : SIDE_DEFAULT));
}
function applySide(){
  const open = chOpen || guideOpen;
  mainEl.classList.toggle('side-open', open);
  document.body.classList.toggle('side-closed', !open);
  mainEl.style.setProperty('--side-w', sideWidth() + 'px');
  $('#chpanel').classList.toggle('collapsed', !chOpen);
  $('#guidepanel').classList.toggle('collapsed', !guideOpen);
  sideEl.classList.toggle('ch-only', chOpen && !guideOpen);
  sideEl.classList.toggle('guide-only', guideOpen && !chOpen);
  $('#togch').classList.toggle('on', chOpen);
  $('#togguide').classList.toggle('on', guideOpen);
  localStorage.retro_ch_open = chOpen ? '1' : '0';
  localStorage.retro_guide_open = guideOpen ? '1' : '0';
}
$('#togch').onclick = () => { chOpen = !chOpen; applySide(); };
$('#togguide').onclick = () => { guideOpen = !guideOpen; applySide(); };
$('#sidetab').onclick = () => {
  if(!chOpen && !guideOpen){ chOpen = true; guideOpen = true; }
  applySide();
};
(function wireResize(){
  const handle = $('#sidehandle');
  let dragging = false, startX = 0, startW = 0;
  const onMove = (ev) => {
    if(!dragging) return;
    const x = ev.touches ? ev.touches[0].clientX : ev.clientX;
    const next = Math.max(SIDE_MIN, Math.min(SIDE_MAX, startW - (x - startX)));
    mainEl.style.setProperty('--side-w', next + 'px');
  };
  const onUp = () => {
    if(!dragging) return;
    dragging = false;
    mainEl.classList.remove('resizing');
    localStorage.retro_side_w = String(parseInt(
      getComputedStyle(mainEl).getPropertyValue('--side-w'), 10) || SIDE_DEFAULT);
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('touchmove', onMove);
    window.removeEventListener('touchend', onUp);
  };
  const onDown = (ev) => {
    if(!mainEl.classList.contains('side-open')) return;
    dragging = true;
    mainEl.classList.add('resizing');
    startX = ev.touches ? ev.touches[0].clientX : ev.clientX;
    startW = sideWidth();
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('touchmove', onMove, {passive:false});
    window.addEventListener('touchend', onUp);
    ev.preventDefault();
  };
  handle.addEventListener('pointerdown', onDown);
  handle.addEventListener('touchstart', onDown, {passive:false});
})();
applySide();

/* ---- audio output (feature-detect; never branch on browser name) ---- */
const airBtn = $('#airplay');
const canAirPlay = typeof v.webkitShowPlaybackTargetPicker === 'function';
if (airBtn) {
  if (!canAirPlay) airBtn.style.display = 'none';
  airBtn.onclick = () => {
    try { v.webkitShowPlaybackTargetPicker(); }
    catch (e) { toast('AirPlay unavailable'); }
  };
}
async function applySink(){
  const id = localStorage.retro_sink;
  if (id && typeof v.setSinkId === 'function') { try { await v.setSinkId(id); } catch (e) {} }
}

/* ---- picture-in-picture ---- */
const pipBtn = $('#pip');
if (pipBtn) {
  if (!document.pictureInPictureEnabled) { pipBtn.style.display = 'none'; }
  pipBtn.onclick = async () => {
    try {
      if (document.pictureInPictureElement) await document.exitPictureInPicture();
      else await v.requestPictureInPicture();
    } catch (e) { toast('Picture-in-picture unavailable'); }
  };
}

/* ---- channel-change static burst ---- */
function flashStatic(){
  const s = $('#static'); if(!s) return;
  s.classList.remove('go'); void s.offsetWidth; s.classList.add('go');
}
let CH = [];            // channels from /api/now
let cur = null;         // current slug
let prevSlug = null;
// The authenticated server supplies the allowed channels; never filter by browser identity.
function visibleChannels(){ return CH; }
let skew = 0;           // server_now - client_now (seconds)
let guideCache = null;  // {slug, programs}

function liveNow(){ return Date.now()/1000 + skew; }
function pad(n){ return String(n).padStart(2,'0'); }
function hms(s){ s=Math.max(0, Math.round(s||0)); const h=Math.floor(s/3600), m=Math.floor((s%3600)/60);
  return h? h+'h '+m+'m' : m+'m'; }
async function api(path, body){
  const opt = body===undefined ? {} :
    {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)};
  const r = await fetch(path, opt);
  const j = await r.json().catch(()=>({}));
  if(!r.ok){ const e = new Error(j.error||('HTTP '+r.status)); e.status=r.status; throw e; }
  return j;
}
function fmt(ts){ const d=new Date(ts*1000); return pad(d.getHours())+':'+pad(d.getMinutes()); }
function clamp(x){ return Math.max(0,Math.min(1,x)); }

function toast(msg){ const t=$('#toast'); t.textContent=msg; t.classList.add('show');
  clearTimeout(toast._t); toast._t=setTimeout(()=>t.classList.remove('show'),2200); }

let hlsProgEnd = 0;       // guards the HLS program-boundary reload
let streamLoadWall = 0;   // wall-clock when the current stream's t=0 began
let timeshift = false;    // true after pause / seek / start-over
let shiftBusy = false;
let hlsPlayer = null;
let playbackId = null, playbackProgram = null, shiftProgram = null;
// One generation owns the request, metadata callback and seek polling for a tune.
// LIVE/new-channel must invalidate all three, not just flip `timeshift` back.
let mediaGeneration = 0, metadataListener = null, seekTimer = null, pendingSeek = null;
let mediaReady = false, liveReady = false;
let seekIntentUntil = 0;
// HLS also seeks for latency/buffer recovery after `playing`. Only a gesture
// on the native video controls means the viewer asked to leave the live clock.
['pointerdown','pointerup','touchstart','touchend','keydown'].forEach(name=>
  v.addEventListener(name, ()=>{ seekIntentUntil=Date.now()+3000; }, true));
function currentTransition(generation){
  return !RetroAccounts.stopped && generation === mediaGeneration;
}
function cancelMediaTransition(){
  ++mediaGeneration;
  if(metadataListener) v.removeEventListener('loadedmetadata', metadataListener);
  metadataListener = null;
  clearTimeout(seekTimer); seekTimer = null;
  pendingSeek = null;
  clearTimeout(errTimer); errTimer = null;
  shiftBusy = false; mediaReady = false; liveReady = false;
  seekIntentUntil = 0;
  timeshift = false; shiftProgram = null;
  return mediaGeneration;
}
function onMediaMetadata(generation, callback){
  const listener = () => {
    v.removeEventListener('loadedmetadata', listener);
    if(metadataListener === listener) metadataListener = null;
    if(!currentTransition(generation)) return;
    mediaReady = true;
    callback();
  };
  metadataListener = listener;
  // Subscribe before attaching: native/HLS attachment can produce metadata immediately.
  v.addEventListener('loadedmetadata', listener);
}
function attachMedia(url){
  if(RetroAccounts.stopped) return;
  if(hlsPlayer){ try { hlsPlayer.destroy(); } catch (e) {} hlsPlayer = null; }
  if(window.Hls && Hls.isSupported() && /\.m3u8(\?|$)/.test(url)){
    hlsPlayer = new Hls();
    hlsPlayer.loadSource(url);
    hlsPlayer.attachMedia(v);
  } else {
    v.src = url;
    v.load();
  }
}
let lastResync = 0;       // throttle automatic resyncs
let errDelay = 2500;      // error-retry backoff (grows; capped)
let errTimer = null;
const RESYNC_DRIFT = 12;  // seconds behind live before we re-seek
const RESYNC_MIN_GAP = 45;// don't resync more than this often
const ERR_MAX = 30000;

function currentProgram(){
  const c = CH.find(x=>x.slug===cur);
  return c && c.now;
}
function filePosition(){
  const now = currentProgram();
  if(timeshift) return v.currentTime || 0;
  if(!now) return v.currentTime || 0;
  if(USE_HLS) return v.currentTime || 0;
  const offsetAtLoad = Math.max(0, streamLoadWall - now.start);
  return offsetAtLoad + (v.currentTime || 0);
}
function seekWhenReady(target, pauseAfter, generation){
  const started = Date.now();
  let waitingNotice = false;
  const tick = () => {
    if(!currentTransition(generation) || !timeshift) return;
    seekTimer = null;
    const ready = v.seekable && v.seekable.length
      && v.seekable.end(v.seekable.length-1) >= Math.max(0, target - 0.25);
    if(target <= 0 || ready){
      if(target > 0) { try { v.currentTime = target; } catch (e) {} }
      if(!currentTransition(generation)) return;
      pendingSeek = null;
      if(pauseAfter) v.pause();
      else v.play().catch(()=>{});
      return;
    }
    v.pause();
    if(!waitingNotice && Date.now() - started > 20000){
      waitingNotice = true;
      toast('Preparing playback at the selected position');
    }
    seekTimer = setTimeout(tick, 250);
  };
  tick();
}
async function enterTimeshift(seekTo, pauseAfter, replace = false){
  if(RetroAccounts.stopped || bingeOn || bingePlay) return;
  const now = timeshift && shiftProgram ? shiftProgram : currentProgram();
  if(!now || !now.id || (shiftBusy && !replace)) return;
  // Capture the live-file offset before changing the interpretation of currentTime.
  const target = Math.max(0, seekTo == null ? filePosition() : seekTo);
  const wasTimeshift = timeshift, previousProgram = shiftProgram, wasMediaReady = mediaReady;
  const wasLiveReady = liveReady;
  const generation = cancelMediaTransition();
  shiftBusy = true;
  shiftProgram = {...now};
  timeshift = true;
  pendingSeek = {target, pauseAfter: !!pauseAfter};
  try{
    const r = await fetch('/api/vod/play', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({program_id: now.id, fresh:true, subs: !!subsOn})});
    if(!currentTransition(generation)) return;
    if(!r.ok) throw new Error('vod');
    const j = await r.json();
    if(!currentTransition(generation)) return;
    playbackId = j.playback_id;
    playbackProgram = now.id;
    onMediaMetadata(generation, ()=>seekWhenReady(target, !!pauseAfter, generation));
    attachMedia(j.url);
    applySink();
    toast(seekTo === 0 ? 'Watching from the beginning' : 'Left the live clock');
  }catch(e){
    if(!currentTransition(generation)) return;
    timeshift = wasTimeshift;
    pendingSeek = null;
    shiftProgram = previousProgram; mediaReady = wasMediaReady; liveReady = wasLiveReady;
    toast(replace ? 'Could not reload captions' : 'Could not leave the live clock');
  }finally{ if(currentTransition(generation)) shiftBusy = false; }
}
function reloadCaptions(){
  const seek = pendingSeek || {target: v.currentTime || 0, pauseAfter: v.paused};
  if(bingePlay && bingePlay.key){
    const [kind, id] = bingePlay.key.split('+')[0].split(':');
    const body = kind === 'ep' ? {episode_id: +id} : {title_id: +id};
    playBinge({...body, fresh:true}, bingePlay.queueMode, seek);
  }else if(timeshift && shiftProgram){
    enterTimeshift(seek.target, seek.pauseAfter, true);
  }else if(cur){
    loadVideo(cur);
  }
}
function loadVideo(slug){
  if(RetroAccounts.stopped) return;
  const generation = cancelMediaTransition();
  bingePlay = null;
  playbackProgram = (currentProgram() || {}).id;
  playbackId = RetroAccounts.livePlaybackId(playbackProgram);
  // This load supersedes any pending error-retry; cancel it so we never fire a
  // redundant reload on top of an intentional channel change / transition.
  clearTimeout(errTimer); errTimer = null;
  timeshift = false;
  shiftProgram = null;
  streamLoadWall = liveNow();
  const path = USE_HLS ? '/index.m3u8' : '/live.mp4';
  onMediaMetadata(generation, ()=>{});
  attachMedia(RetroAccounts.mediaUrl('/c/'+slug+path+'?t='+Date.now()+(subsOn?'&subs=1':'')));
  applySink(); v.play().catch(()=>{});
}
v.addEventListener('ended', ()=>{
  if(RetroAccounts.stopped || shiftBusy || !mediaReady) return;
  if(bingePlay){ bingeEnded(); return; }
  if(cur) loadVideo(cur);  // timeshift or live: catch up to whatever is airing now
  refreshNow();
});
v.addEventListener('pause', ()=>{
  if(liveReady && v.paused && !timeshift && !shiftBusy && !v.ended && v.currentTime > 0) enterTimeshift(filePosition(), true);
});
v.addEventListener('seeking', ()=>{
  if(liveReady && !timeshift && !shiftBusy && v.currentTime > 0 && Date.now() <= seekIntentUntil){
    seekIntentUntil=0;
    enterTimeshift(filePosition());
  }
});
$('#golive').onclick = () => { if(cur) loadVideo(cur); toast('Live'); };
$('#startover').onclick = () => enterTimeshift(0);
v.addEventListener('playing',  ()=>{
  errDelay=2500;
  // Initial decoder/HLS seeks and load()-generated pauses are not viewer actions.
  if(mediaReady && !timeshift && !shiftBusy && !RetroAccounts.stopped) liveReady=true;
});  // healthy: reset backoff
v.addEventListener('canplay',  ()=>{ errDelay=2500; });
v.addEventListener('error', ()=>{
  if(RetroAccounts.stopped || !cur) return;
  // Switching channels / reloading aborts the in-flight fetch, which browsers
  // report as MEDIA_ERR_ABORTED (1). That's us, not a failure -- don't back off
  // or schedule a redundant reload (that caused the 5-10s switch stalls).
  if(v.error && v.error.code === 1) return;
  if(timeshift) return;  // a timeshift seek can error until the VOD window catches up
  clearTimeout(errTimer);
  const generation = mediaGeneration;
  errTimer = setTimeout(()=>{ if(currentTransition(generation) && cur) loadVideo(cur); }, errDelay);
  errDelay = Math.min(ERR_MAX, errDelay*2);  // back off so a stuck client can't storm the host
});

// Live-edge resync: a long program can drift behind wall-clock as small
// rebuffers accumulate (the "falls behind after a couple hours" problem).
// Reloading re-seeks to the live offset -- the same fix as switching channel,
// done automatically when drift exceeds the threshold.
function resyncCheck(){
  // HLS players manage the live edge themselves (and currentTime isn't
  // wall-relative for HLS), so this manual re-seek only applies to MP4.
  if(USE_HLS || timeshift) return;
  if(!cur || v.paused || v.seeking || v.readyState<3 || !streamLoadWall) return;
  const wall = liveNow();
  if(wall - lastResync < RESYNC_MIN_GAP) return;
  const expected = wall - streamLoadWall;        // where playback should be
  const drift = expected - v.currentTime;        // positive => behind live
  if(drift > RESYNC_DRIFT){
    lastResync = wall;
    loadVideo(cur);
  }
}

function selectChannel(slug, {play=true}={}){
  if(!slug) return;
  if(!play) cancelMediaTransition();
  if(cur && slug!==cur){
    prevSlug = cur;
    RetroAccounts.storage.set(RetroAccounts.storageKey('prev_ch'), prevSlug);
  }
  if(play && slug!==cur) flashStatic();
  timeshift = false;
  cur = slug;
  history.replaceState(null,'', '/c/'+slug);
  const c = CH.find(x=>x.slug===slug);
  if(c){ $('#hch').textContent = c.name; toast('Tuned to '+c.name);
    const bug=$('#bug');
    if(c.logo){ bug.src='/logo/'+slug; bug.style.display='block'; }
    else { bug.style.display='none'; } }
  document.querySelectorAll('.chip').forEach(el=>
    el.classList.toggle('active', el.dataset.slug===slug));
  if(play) loadVideo(slug);
  renderNow();
  if(view==='grid') renderGrid(false); else loadGuide(slug);
}
function lastChannel(){
  if(!prevSlug || prevSlug===cur) return;
  if(!CH.find(x=>x.slug===prevSlug)){ prevSlug=null; return; }
  selectChannel(prevSlug);
}
$('#last').onclick = lastChannel;

/* ---- channel rail ---- */
function renderChannels(){
  const box = $('#chanlist');
  const vis = visibleChannels();
  const stamp = CH.map(c=>c.slug).join(':');
  if(!box.children.length || box.dataset.count!=stamp){
    box.innerHTML=''; box.dataset.count=stamp;
    vis.forEach((c)=>{
      const i = CH.findIndex(x=>x.slug===c.slug);
      const el=document.createElement('div');
      el.className='chip'; el.dataset.slug=c.slug; el.style.setProperty('--ca',c.accent);
      const badge = c.logo
        ? `<img class=clogo src="/logo/${encodeURIComponent(c.slug)}" alt="">`
        : `<div class=barv></div>`;
      el.innerHTML=`${badge}<div class=num>${i+1}</div>
        <div class=meta><div class=cn>${esc(c.name)}<span class=onair data-air style=display:none>ON AIR</span></div>
        <div class=cs data-show></div><div class=mini><i data-mini></i></div></div>`;
      el.onclick=()=>selectChannel(c.slug);
      box.appendChild(el);
    });
  }
  // update per-chip now text
  [...box.children].forEach(el=>{
    const c=CH.find(x=>x.slug===el.dataset.slug); if(!c) return;
    const now=c.now;
    el.querySelector('[data-show]').textContent = now? now.title+(now.subtitle?' · '+now.subtitle.split(' - ')[0]:'') : 'Off air';
    el.classList.toggle('active', el.dataset.slug===cur);
  });
}

/* ---- now playing ---- */
function renderNow(){
  const c=CH.find(x=>x.slug===cur);
  const now=c&&c.now;
  $('#hch').textContent = c? c.name : '—';
  if(!now){
    $('#eyebrow').textContent='OFF AIR'; $('#ntitle').textContent='Nothing scheduled';
    $('#nsub').textContent=''; $('#nblurb').textContent='';
    $('#hshow').textContent=''; $('#badge').style.display='none';
    $('#tstart').textContent=''; $('#tend').textContent=''; return;
  }
  $('#eyebrow').textContent = (now.daypart||'NOW PLAYING').toUpperCase();
  $('#ntitle').textContent = now.title;
  $('#nsub').textContent = now.subtitle||'';
  $('#nblurb').textContent = now.blurb||'';
  $('#hshow').textContent = now.title + (now.subtitle?' — '+now.subtitle:'');
  $('#badge').style.display='block';
  $('#tstart').textContent = 'Started ' + fmt(now.start);
  $('#tend').textContent = 'Ends ' + fmt(now.end);
}

/* ---- guide for current channel ---- */
async function loadGuide(slug){
  $('#guidech').textContent = (CH.find(x=>x.slug===slug)||{}).name||'';
  try{
    const r=await fetch('/api/schedule/'+slug);
    const j=await r.json();
    guideCache = j; renderGuide();
  }catch(e){}
}
function renderGuide(){
  const box=$('#guidelist'); if(!guideCache){box.innerHTML='';return;}
  const now=liveNow(); let html=''; let lastDay=null;
  guideCache.programs.forEach(p=>{
    if(!p) return;
    if(p.daypart && p.daypart!==lastDay){ html+=`<div class=daypart>${esc(p.daypart.toUpperCase())}</div>`; lastDay=p.daypart; }
    const on = p.start<=now && now<p.end;
    const miss = p.playable===false;
    html+=`<div class="g-row${on?' now':''}${miss?' missing':''}">
      <div class=gt>${fmt(p.start)}</div>
      <div class=gm><div class=gtitle>${esc(p.title)}${on?' <span class=onair>ON AIR</span>':''}${miss?' ⚠':''}</div>
      <div class=gsub>${esc(p.subtitle||'')}</div>
      ${p.blurb?`<div class=gblurb>${esc(p.blurb)}</div>`:''}</div></div>`;
  });
  box.innerHTML = html || '<div class=empty>No upcoming programs.</div>';
}

/* ---- timeline / EPG grid view ---- */
let gridCache = null;
let view = localStorage.retro_view || 'list';
const GPX = 4;          // px per minute
const GLABEL = 96;      // label column width (matches CSS)

function applyView(){
  const grid = view==='grid';
  $('#vlist').classList.toggle('on', !grid);
  $('#vgrid').classList.toggle('on', grid);
  $('#guidelist').style.display = grid ? 'none' : '';
  $('#gridwrap').style.display = grid ? 'block' : 'none';
  if(grid){ loadGrid(true); } else { loadGuide(cur); }
}
$('#vlist').onclick = () => { view='list'; localStorage.retro_view='list'; applyView(); };
$('#vgrid').onclick = () => { view='grid'; localStorage.retro_view='grid'; applyView(); };

async function loadGrid(scroll){
  try{
    const r = await fetch('/api/grid');
    gridCache = await r.json();
    renderGrid(scroll);
  }catch(e){}
}
function tickGrid(){
  if(view!=='grid' || !gridCache) return;
  const now=liveNow();
  const nx=GLABEL+(now-gridCache.origin)/60*GPX;
  const ln=$('#gridwrap .gnow'); if(ln) ln.style.left=nx+'px';
}
function renderGrid(scroll){
  if(!gridCache){ return; }
  const wrap=$('#gridwrap'); const {origin,end,channels}=gridCache;
  const totalMin=(end-origin)/60; const W=GLABEL+totalMin*GPX;
  const x=ts=>GLABEL+(ts-origin)/60*GPX;
  let ruler='<div class=gruler style="width:'+W+'px"><span class=gcorner></span>';
  for(let t=Math.ceil(origin/3600)*3600; t<end; t+=3600){
    const d=new Date(t*1000);
    ruler+='<span class=gh style="left:'+x(t)+'px">'+pad(d.getHours())+':00</span>';
  }
  ruler+='</div>';
  const now=liveNow();
  let lanes='';
  channels.forEach(c=>{
    let blocks='';
    (c.programs||[]).forEach(p=>{
      if(!p) return;
      const on=p.start<=now&&now<p.end;
      const left=x(p.start), w=Math.max(18,(p.end-p.start)/60*GPX);
      const sub=(p.subtitle||'').split(' - ')[0];
      blocks+='<div class="gblock'+(on?' now':'')+'" data-slug="'+c.slug+'" '+
        'style="left:'+left+'px;width:'+w+'px" title="'+esc(p.title)+'">'+
        '<div class=gbt>'+esc(p.title)+'</div><div class=gbs>'+esc(sub)+'</div></div>';
    });
    const logo=c.logo?'<img class=clogo src="/logo/'+encodeURIComponent(c.slug)+'" alt="">':'<span class=gdot></span>';
    lanes+='<div class=glane style="width:'+W+'px;--ca:'+c.accent+'">'+
      '<div class=glabel style="--ca:'+c.accent+'">'+logo+esc(c.name)+'</div>'+blocks+'</div>';
  });
  const nh=22+channels.length*52;
  const nowline='<div class=gnow style="left:'+x(now)+'px;height:'+(nh-22)+'px"></div>';
  wrap.innerHTML='<div class=ginner style="width:'+W+'px">'+ruler+lanes+nowline+'</div>';
  wrap.querySelectorAll('.gblock').forEach(el=>
    el.onclick=()=>selectChannel(el.dataset.slug));
  if(scroll){ wrap.scrollLeft=Math.max(0, x(now)-GLABEL-90); }
}

/* ---- live progress animation ---- */
function animate(){
  const c=CH.find(x=>x.slug===cur); const now=liveNow();
  if(c&&c.now){
    const p=clamp((now-c.now.start)/(c.now.end-c.now.start));
    $('#nprog').style.width=(p*100).toFixed(2)+'%';
    // HLS boundary safety net: ffmpeg's ENDLIST normally fires 'ended', but if
    // that's missed, roll to the next program once wall-clock passes this one.
    if(USE_HLS && !timeshift && now > c.now.end + 0.3 && hlsProgEnd !== c.now.end){
      hlsProgEnd = c.now.end; loadVideo(cur); refreshNow();
    }
  }
  document.querySelectorAll('.chip').forEach(el=>{
    const c=CH.find(x=>x.slug===el.dataset.slug); if(!c) return;
    const air=el.querySelector('[data-air]'), mini=el.querySelector('[data-mini]');
    if(c.now){ air.style.display='inline-block';
      mini.style.width=(clamp((now-c.now.start)/(c.now.end-c.now.start))*100).toFixed(1)+'%'; }
    else { air.style.display='none'; mini.style.width='0'; }
  });
  requestAnimationFrame(animate);
}

/* ---- clock ---- */
function clock(){ const d=new Date((liveNow())*1000);
  $('#clock').textContent=pad(d.getHours())+':'+pad(d.getMinutes())+':'+pad(d.getSeconds());
  tickGrid(); resyncCheck(); }

/* ---- data refresh ---- */
async function refreshNow(){
  try{
    const r=await fetch('/api/now'); const j=await r.json();
    skew = j.server_now - Date.now()/1000;
    CH = j.channels;
    if(!cur){ cur = (INITIAL && CH.find(x=>x.slug===INITIAL))? INITIAL : (CH[0]&&CH[0].slug); }
    renderChannels(); renderNow();
    if(guideCache && guideCache.slug===cur) renderGuide();
    if(view==='grid') loadGrid(false);
  }catch(e){}
}
function esc(s){ return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

/* ---- keyboard: arrows surf, digits tune (multi-digit for 10+) ---- */
let numBuf='', numTimer=null;
function commitNum(){
  clearTimeout(numTimer); numTimer=null;
  if(!numBuf) return;
  const n=parseInt(numBuf,10); numBuf='';
  if(n>=1 && n<=CH.length) selectChannel(CH[n-1].slug);
}
function pushDigit(d){
  if(!numBuf && d==='0') return;         // channels start at 1
  numBuf+=d; toast('CH '+numBuf);
  const total=CH.length, n=parseInt(numBuf,10);
  const canExt=Array.from({length:total},(_,k)=>String(k+1))
    .some(s=>s.startsWith(numBuf) && s.length>numBuf.length);
  clearTimeout(numTimer);
  if(n>total || !canExt){ commitNum(); }
  else { numTimer=setTimeout(commitNum,1100); }
}
document.addEventListener('keydown',e=>{
  if(e.target.tagName==='INPUT' || e.target.tagName==='SELECT') return;
  const vis=visibleChannels();
  const i=vis.findIndex(x=>x.slug===cur);
  if(e.key==='ArrowDown'){ e.preventDefault(); if(vis.length) selectChannel(vis[(i+1)%vis.length].slug); }
  else if(e.key==='ArrowUp'){ e.preventDefault(); if(vis.length) selectChannel(vis[(i-1+vis.length)%vis.length].slug); }
  else if(e.key==='Enter'){ commitNum(); }
  else if(e.key==='l' || e.key==='L' || e.key==='Backspace'){
    e.preventDefault(); lastChannel();
  }
  else if(e.key==='[' || e.key===']'){
    e.preventDefault();
    if(e.key===']'){ chOpen = !chOpen; }
    else { guideOpen = !guideOpen; }
    applySide();
  }
  else if(/^[0-9]$/.test(e.key)){ pushDigit(e.key); }
});

/* ================= BINGE ================= */
let bingeOn = false, bingePlay = null, CAT = null, bingeSeg = 'series', drill = null;
let qRandom = localStorage.retro_qrandom === 'on';
let qRepeat = localStorage.retro_qrepeat === 'on';
let playedIdx = [];
function setBinge(on){
  bingeOn = !!on;
  $('#binge').classList.toggle('on', bingeOn);
  $('#bingepanel').style.display = bingeOn ? '' : 'none';
  $('#chpanel').style.display = bingeOn ? 'none' : '';
  $('#guidepanel').style.display = bingeOn ? 'none' : '';
  if(bingeOn){ cancelMediaTransition(); v.pause(); loadBinge(); }
  else if(cur){ bingePlay = null; loadVideo(cur); }
}
$('#binge').onclick = () => setBinge(!bingeOn);
$('#seg-series').onclick = ()=>{ bingeSeg='series'; drill=null; renderBinge(); };
$('#seg-films').onclick = ()=>{ bingeSeg='films'; drill=null; renderBinge(); };
$('#seg-queue').onclick = ()=>{ bingeSeg='queue'; drill=null; renderBinge(); };
$('#bsearch').oninput = () => renderBinge();
async function loadBinge(){
  if(!CAT){ try{ CAT = await api('/api/catalog'); }catch(e){ return; } }
  renderBinge();
}
function renderBinge(){
  ['series','films','queue'].forEach(n=>$('#seg-'+n).classList.toggle('on', n===bingeSeg));
  const box = $('#bingelist');
  const q = ($('#bsearch').value||'').toLowerCase();
  if(!CAT){ box.innerHTML='<div class=empty>Loading your library…</div>'; return; }
  if(bingeSeg==='queue'){ renderQueue(box); return; }
  if(drill){ renderDrill(box); return; }
  const items = bingeSeg==='series' ? CAT.series : CAT.movies;
  const list = items.filter(x=>!q || x.name.toLowerCase().includes(q));
  box.innerHTML = list.length ? '' : '<div class=empty>Nothing here.</div>';
  list.forEach(it=>{
    const el = document.createElement('div');
    el.className='b-row';
    if(bingeSeg==='series'){
      el.innerHTML = `<div class=bt>${esc(it.name)}</div><div class=bs>${esc([it.year,it.bucket].filter(Boolean).join(' · '))} · ${it.n_playable}/${it.n_episodes} eps</div>`;
      el.onclick = ()=>{ drill=it; renderBinge(); };
    }else{
      const resume = it.position ? ' · RESUME '+hms(it.position) : '';
      el.innerHTML = `<div class=bt>${esc(it.name)}</div><div class=bs>${esc([it.year,hms(it.duration)].filter(Boolean).join(' · '))}${resume}</div>`;
      el.onclick = (ev)=>{
        if(ev.shiftKey){ queueAdd({kind:'film', title_id:it.id}); return; }
        if(it.playable) filmPick(it); else toast('File not available');
      };
      el.title = 'Click to play. Shift-click to add to the queue.';
    }
    box.appendChild(el);
  });
}
async function renderDrill(box){
  box.innerHTML = '<span class=b-back id=bback>‹ Library</span><div class=empty>Loading…</div>';
  $('#bback').onclick = ()=>{ drill=null; renderBinge(); };
  let d;
  try{ d = await api('/api/catalog/series/'+drill.id); }
  catch(e){ box.innerHTML='<div class=empty>Could not load series.</div>'; return; }
  let html = '<span class=b-back id=bback2>‹ Library</span><div class=bt>'+esc(d.name)+'</div>';
  d.seasons.forEach(s=>{
    html += '<div class=bs>SEASON '+(s.season===0?'SPECIALS':s.season)+'</div>';
    s.episodes.forEach(ep=>{
      const resume = ep.position ? ' · RESUME '+hms(ep.position) : '';
      html += `<div class="b-row ep" data-eid="${ep.id}"><div class=bt>E${pad(ep.episode)} — ${esc(ep.name||('Episode '+ep.episode))}</div><div class=bs>${ep.playable?hms(ep.duration):'unavailable'}${resume}</div></div>`;
    });
  });
  box.innerHTML = html;
  $('#bback2').onclick = ()=>{ drill=null; renderBinge(); };
  box.querySelectorAll('.b-row.ep').forEach(el=>{
      el.onclick = (ev)=>{
      const ep = d.seasons.flatMap(s=>s.episodes).find(e=>e.id===+el.dataset.eid);
      if(ev.shiftKey){ queueAdd({kind:'episode', title_id:d.id, episode_id:ep.id}); return; }
      if(!ep.playable){ toast('File not available'); return; }
      episodePick(d, ep);
    };
    el.title = 'Click to play. Shift-click to add to the queue.';
  });
}
function episodePick(series, ep){
  const resume = ep.position ? confirm('Resume from '+hms(ep.position)+'? Cancel plays from the start.') : false;
  playBinge({episode_id: ep.id, fresh: !resume});
}
function filmPick(f){
  const resume = f.position ? confirm('Resume from '+hms(f.position)+'? Cancel plays from the start.') : false;
  playBinge({title_id: f.id, fresh: !resume});
}
async function queueAdd(body){
  try{ await api('/api/queue/add', body); toast('Added to queue'); if(bingeSeg==='queue') renderBinge(); }
  catch(e){ toast('Could not add'); }
}
async function playBinge(body, queueMode, seek = null){
  if(RetroAccounts.stopped) return;
  const generation = cancelMediaTransition();
  pendingSeek = seek;
  try{
    const j = await api('/api/vod/play', {...body, subs: !!subsOn});
    if(!currentTransition(generation)) return;
    playbackId = j.playback_id;
    bingePlay = j; bingePlay.queueMode = !!queueMode;
    timeshift = true;
    const resume = seek ? seek.target : ((!body.fresh && j.position && j.position>30) ? j.position : 0);
    pendingSeek = {target: resume, pauseAfter: !!(seek && seek.pauseAfter)};
    onMediaMetadata(generation, ()=>seekWhenReady(resume, pendingSeek.pauseAfter, generation));
    attachMedia(j.url);
    toast(j.title);
  }catch(e){ if(currentTransition(generation)) toast(e.status===503 ? 'Server busy' : 'Could not play that'); }
}
async function bingeEnded(){
  const generation = mediaGeneration;
  if(bingePlay && bingePlay.key){
    api('/api/watch', {key: bingePlay.key.split('+')[0], position: v.duration||0, duration: v.duration||0, playback_id: playbackId}).catch(()=>{});
  }
  if(bingePlay && bingePlay.queueMode){
    const j = await api('/api/queue/next', {played: playedIdx, random: qRandom, repeat: qRepeat});
    if(!currentTransition(generation)) return;
    if(j.index===null || !j.item){ toast('Queue finished'); bingePlay=null; return; }
    playedIdx.push(j.index);
    const key = j.item.key;
    const body = key.startsWith('ep:') ? {episode_id: +key.split(':')[1], fresh:true} : {title_id: +key.split(':')[1], fresh:true};
    playBinge(body, true);
    return;
  }
  bingePlay = null;
}
async function renderQueue(box){
  let q;
  try{ q = await api('/api/queue'); }catch(e){ box.innerHTML='<div class=empty>Queue unavailable.</div>'; return; }
  let html = `<div class=qtools>
    <button id=qplay title="Play the queue from the top">PLAY</button>
    <button id=qshuffle title="Shuffle the queue">SHUFFLE</button>
    <button id=qrandom title="Pick the next queue item at random">RANDOM</button>
    <button id=qrepeat title="Repeat the queue when it ends">REPEAT</button>
    <button id=qtheme title="Add a few theme-random films">THEME</button>
    <button id=qsave title="Save the current queue under a name">SAVE</button>
    <button id=qload title="Load a saved queue">LOAD</button>
    <button id=qclear title="Clear the queue">CLEAR</button></div>`;
  if(!q.items.length) html += '<div class=empty>Queue is empty.</div>';
  else q.items.forEach(it=>{
    html += `<div class="b-row q" data-iid="${it.id}"><button class=qbtn data-mv="-1" title="Move up">▲</button>
      <button class=qbtn data-mv="1" title="Move down">▼</button>
      <span class=bt>${esc(it.label)}</span>
      <button class=qbtn data-rm="1" title="Remove">✕</button></div>`;
  });
  box.innerHTML = html;
  $('#qplay').onclick = async ()=>{
    playedIdx = [];
    const j = await api('/api/queue/next', {played: [], random: qRandom, repeat: qRepeat});
    if(j.index===null || !j.item){ toast('Queue is empty'); return; }
    playedIdx.push(j.index);
    const key = j.item.key;
    const body = key.startsWith('ep:') ? {episode_id:+key.split(':')[1]} : {title_id:+key.split(':')[1]};
    playBinge(body, true);
  };
  $('#qshuffle').onclick = async ()=>{ await api('/api/queue/shuffle',{}); renderBinge(); };
  $('#qrandom').onclick = ()=>{ qRandom=!qRandom; localStorage.retro_qrandom=qRandom?'on':'off'; renderBinge(); };
  $('#qrepeat').onclick = ()=>{ qRepeat=!qRepeat; localStorage.retro_qrepeat=qRepeat?'on':'off'; renderBinge(); };
  $('#qclear').onclick = async ()=>{ await api('/api/queue/clear',{}); renderBinge(); };
  $('#qsave').onclick = ()=>{ const name=prompt('Save queue as:'); if(name) api('/api/queue/save',{name}).then(()=>toast('Saved')).catch(()=>toast('Name refused')); };
  $('#qload').onclick = async ()=>{
    const j = await api('/api/queue/saved');
    if(!j.saved.length){ toast('No saved queues'); return; }
    const name = prompt('Load which queue?\\n'+j.saved.map(s=>s.name).join('\\n'));
    if(name) api('/api/queue/load',{name}).then(()=>{ renderBinge(); toast('Loaded'); }).catch(()=>toast('Load failed'));
  };
  $('#qtheme').onclick = ()=>{
    const tag = prompt('Theme tag or genre, blank for any films:','');
    if(tag===null) return;
    api('/api/queue/theme-random',{tag: tag||null, kind:'film', n:5})
      .then(j=>{ toast((j.added||0)+' added'); renderBinge(); }).catch(()=>toast('Theme failed'));
  };
  box.querySelectorAll('.b-row.q').forEach(el=>{
    const iid = +el.dataset.iid;
    el.querySelectorAll('[data-mv]').forEach(b=>b.onclick = async e=>{
      e.stopPropagation(); await api('/api/queue/move',{item_id:iid, delta:+b.dataset.mv}); renderBinge();
    });
    el.querySelector('[data-rm]').onclick = async e=>{
      e.stopPropagation(); await api('/api/queue/remove',{item_id:iid}); renderBinge();
    };
  });
}

// These reports describe client playback, not proof a person watched.
function postProgress(){
  if(RetroAccounts.stopped || !RetroAccounts.isPlaying(v) || v.paused || v.ended || v.seeking || v.readyState<3) return;
  if(bingePlay && bingePlay.key){
    api('/api/watch', {key:bingePlay.key.split('+')[0], position:v.currentTime||0,
      duration:Number.isFinite(v.duration)?v.duration:(bingePlay.duration||0), playback_id:playbackId}).catch(()=>{});
    return;
  }
  const now=timeshift && shiftProgram ? shiftProgram : currentProgram();
  if(!cur || !now) return;
  if(playbackProgram!==now.id){ playbackProgram=now.id; playbackId=RetroAccounts.livePlaybackId(now.id); }
  api('/api/viewing', {channel_slug:cur, program_id:now.id, position:filePosition(),
    duration:Math.max(0,now.end-now.start), playback_id:playbackId}).catch(()=>{});
}
RetroAccounts.registerStop(()=>{
  clearTimeout(errTimer); clearTimeout(numTimer);
  cancelMediaTransition();
  if(hlsPlayer){ hlsPlayer.destroy(); hlsPlayer=null; }
  timeshift=false; shiftProgram=null; cur=null; prevSlug=null; bingePlay=null; CAT=null; CH=[];
  guideCache=null; gridCache=null; playedIdx=[];
});
(async function init(){
  if(!await RetroAccounts.ready || RetroAccounts.stopped) return;
  prevSlug=RetroAccounts.storage.get(RetroAccounts.storageKey('prev_ch'));
  await refreshNow();
  if(RetroAccounts.stopped) return;
  selectChannel(cur, {play:true});
  applyView();
  clock(); setInterval(clock,1000);
  setInterval(refreshNow,15000);
  setInterval(postProgress,15000);
  requestAnimationFrame(animate);
})();
</script>
</body>
</html>"""


def render_app(initial_slug: str | None, era: str = "90s",
               crt: bool = True, bw: bool = False, hls: bool = True) -> str:
    return (_PAGE
            .replace("__TOKENS__", TOKENS_CSS)
            .replace("__ACCOUNTS_CSS__", ACCOUNTS_CSS)
            .replace("__ACCOUNT_CHROME__", ACCOUNT_CHROME)
            .replace("__ACCOUNT_DIALOG__", ACCOUNT_DIALOG)
            .replace("__INITIAL__", json.dumps(initial_slug))
            .replace("__ERA__", era)
            .replace("__CRT__", "on" if crt else "off")
            .replace("__BW__", "on" if bw else "off")
            .replace("__HLS__", "true" if hls else "false"))
