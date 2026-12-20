"""Execute the real page transition functions with controllable media/network events."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tvguide.stream import mobile, web

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def _function(script: str, name: str, following: str) -> str:
    start = script.index(f"function {name}(")
    if script[start - 6:start] == "async ":
        start -= 6
    return script[start:script.index(following, start)]


def _playback_source(layout: str) -> str:
    page = web.render_app(None) if layout == "desktop" else mobile.render_mobile()
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]
    if layout == "desktop":
        block = script[script.index("let hlsProgEnd"):script.index("/* ---- channel rail")]
        extras = (
            _function(script, "setBinge", "$('#binge').onclick")
            + _function(script, "playBinge", "async function bingeEnded")
        )
    else:
        block = script[script.index("let errDelay"):script.index("function renderChannels")]
        extras = (
            _function(script, "playVOD", "async function playQueue")
            + _function(script, "startPlayer", "function postWatch")
            + script[script.index("pv.addEventListener('error'"):script.index("$('#pcc').onclick")]
            + script[script.index("$('#pcc').onclick"):script.index("function closePlayer")]
            + _function(script, "closePlayer", "$('#pclose').onclick")
        )
    cc = "$('#cc').onclick" if layout == "desktop" else "$('#vb-cc').onclick"
    begin = script.index(cc)
    extras += script[begin:script.index("\n};", begin) + 3]
    stop = script[script.index("RetroAccounts.registerStop"):script.index("(async function init")]
    return block + extras + stop


_HARNESS = r"""
const assert = require('node:assert/strict');
let network = [], timers = new Map(), nextTimer = 1, notices = [], stopHook, initEvents = false;
let synchronousMetadata = false, destroyed = 0, refreshed = 0;
const controls = new Map();
const $ = selector => {
  if(!controls.has(selector)) controls.set(selector, {
    style:{}, classList:{toggle(){},add(){},remove(){}}, hidden:true, textContent:''
  });
  return controls.get(selector);
};
const document = {querySelectorAll(){return [];}};
const history = {replaceState(){}};
const window = {};
const localStorage = {};
function setTimeout(fn, delay){ const id=nextTimer++; timers.set(id,{fn,delay}); return id; }
function clearTimeout(id){ timers.delete(id); }
const setInterval=setTimeout, clearInterval=clearTimeout;
function deferred(){
  let resolve,reject;
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});
  return {promise,resolve,reject};
}
async function fetch(path, options){
  const headers=deferred(), body=deferred();
  const req={path,options,headers,body};
  network.push(req);
  return headers.promise;
}
async function api(path, body){
  const response=await fetch(path,{body:JSON.stringify(body)});
  if(!response.ok) throw Error('request failed');
  return response.json();
}
function respond(req, data={url:'/vod/start.m3u8'}){
  data={playback_id:'vod-grant-1',...data};
  req.headers.resolve({ok:true,json:()=>req.body.promise});
  req.body.resolve(data);
}
async function flush(){ for(let i=0;i<12;i++) await Promise.resolve(); }
class Media {
  constructor(){
    this.listeners=new Map();this._time=0;this.paused=true;this.ended=false;
    this.seeking=false;this.readyState=0;this.src='';this.plays=0;this.pauses=0;
    this.loads=[];this.seeks=[];
    this.seekable={length:1,end:()=>1000};
  }
  addEventListener(name, fn){
    if(!this.listeners.has(name))this.listeners.set(name,new Set());
    this.listeners.get(name).add(fn);
  }
  removeEventListener(name,fn){this.listeners.get(name)?.delete(fn);}
  emit(name){ for(const fn of [...(this.listeners.get(name)||[])]) fn({target:this}); }
  get currentTime(){return this._time;}
  set currentTime(value){this._time=value;this.seeks.push(value);this.emit('seeking');}
  load(){
    this.loads.push(this.src);this._time=0;this.readyState=0;this.paused=true;
    if(initEvents){
      this._time=42;this.emit('pause');this.emit('seeking');this._time=0;
    }
    if(synchronousMetadata)this.metadata();
  }
  metadata(){this.readyState=3;this.emit('loadedmetadata');}
  play(){this.plays++;this.paused=false;return Promise.resolve();}
  pause(){this.pauses++;const changed=!this.paused;this.paused=true;if(changed)this.emit('pause');}
  removeAttribute(){this.src='';}
}
const video = new Media(), pv = new Media();
const v=video, lv=video;
const Hls=class {
  static isSupported(){return true;}
  loadSource(url){this.url=url;}
  attachMedia(media){this.media=media;media.src=this.url;media.load();}
  destroy(){destroyed++;if(this.media){this.media.emit('pause');this.media.emit('seeking');}}
};
if(HLS)window.Hls=Hls;
const USE_HLS=HLS, LIVE_HLS=HLS;
let CH=[
  {slug:'one',name:'One',now:{id:1,start:1000,end:2000}},
  {slug:'two',name:'Two',now:{id:2,start:1000,end:2000}}
];
let cur=LAYOUT==='desktop'?'one':null,curSlug='one',prevSlug=null;
let bingeOn=false,bingePlay=null,subsOn=false,view='list',tab='live',CAT=null;
let guideCache=null,gridCache=null,playedIdx=[],numTimer=null,watchTimer=null,statusTimer=null;
const RetroAccounts={
  stopped:false,playbackId:()=>String(Math.random()),
  mediaUrl:path=>path+'&media_session=live-grant',
  livePlaybackId:id=>'live-grant:'+id,
  storage:{set(){}},storageKey:x=>x,registerStop(fn){stopHook=fn;}
};
function liveNow(){return 1200;}
function toast(message){notices.push(message);}
function applySink(){}
function applySubs(){}
function refreshNow(){refreshed++;}
function renderNow(){}
function loadGuide(){}
function renderGrid(){}
function flashStatic(){}
function loadBinge(){}
function pollStatus(){}
function postWatch(){}
function hms(value){return String(value);}
function keyToBody(){return {title_id:10};}
function bingeEnded(){}
"""

_SCENARIOS = r"""
const loadLiveNow=()=>LAYOUT==='desktop'?loadVideo(cur):loadLive(curSlug);
const liveButton=()=>$(LAYOUT==='desktop'?'#golive':'#vb-live').onclick();
const startButton=()=>$(LAYOUT==='desktop'?'#startover':'#vb-start').onclick();
function livePlaying(){
  video.metadata();video._time=10;video.paused=false;video.emit('playing');
}
function pendingMetadata(){return [...(video.listeners.get('loadedmetadata')||[])];}
function assertLive(slug='one'){
  assert.ok(video.src.startsWith('/c/'+slug+'/'),video.src);
  assert.equal(timeshift,false);
}
async function scenario(){
  initEvents=true;
  loadLiveNow();
  assert.ok(video.src.includes('media_session=live-grant'));
  assert.equal(LAYOUT==='desktop'?playbackId:livePlaybackId,'live-grant:1');
  assert.equal(network.length,0,'source replacement must not open VOD');
  if(CASE==='initial-events'){
    video._time=40;
    video.emit('playing'); // A stale playing event cannot arm an uninitialised source.
    video.emit('seeking');video.emit('pause');
    assert.equal(network.length,0);
    video.metadata();
    video.emit('seeking');video.emit('pause');
    assert.equal(network.length,0,'metadata alone is still initialisation');
    video.paused=false;video.emit('playing');
    video.emit('pause'); // Queued load()-pause, but the new source is no longer paused.
    assert.equal(network.length,0);
    video.pause();
    assert.equal(network.length,1,'an actual viewer pause must leave the live clock');
    respond(network[0]);await flush();video.metadata();
    assert.equal(video.paused,true);
    assert.equal(video.currentTime,HLS?40:240);
    return;
  }
  livePlaying();
  if(CASE==='late-internal-seek'){
    video._time=35;video.emit('seeking');video.emit('seeked');video.emit('playing');
    assert.equal(network.length,0,'decoder/latency seeks after playing are not viewer intent');
    assertLive();
    video.emit('pointerdown');video._time=20;video.emit('seeking');
    assert.equal(network.length,1,'a native-control seek still leaves the live clock');
    respond(network[0]);await flush();video.metadata();
    assert.equal(timeshift,true);
  }else if(CASE==='pending-response'||CASE==='pending-json'||CASE==='cc-reload'){
    const pending=enterTimeshift(0);
    if(CASE==='pending-json'){
      network[0].headers.resolve({ok:true,json:()=>network[0].body.promise});
      await flush();
    }
    if(CASE==='cc-reload'){subsOn=true;loadLiveNow();}
    else liveButton();
    const liveSrc=video.src;
    respond(network[0]);await pending;
    assert.equal(video.src,liveSrc);assertLive();assert.equal(shiftBusy,false);
    if(CASE==='cc-reload')assert.ok(video.src.includes('&subs=1'));
    video.metadata();assert.equal(video.currentTime,0);
  }else if(CASE==='metadata'){
    startButton();respond(network[0]);await flush();
    const old=pendingMetadata()[0];
    assert.equal(pendingMetadata().length,1);
    liveButton();
    assert.equal(pendingMetadata().length,1,'only the new live metadata listener survives');
    video._time=300;
    old();video.metadata();
    assert.equal(video.currentTime,300);assertLive();
    assert.equal(network.length,1);
  }else if(CASE==='seek-poll'){
    const pending=enterTimeshift(150,true);
    respond(network[0]);await pending;
    video.seekable={length:0};video.metadata();
    const [timerId,timer]=[...timers][0];
    assert.equal(timer.delay,250);
    liveButton();
    assert.equal(timers.has(timerId),false,'LIVE cancels the polling timeout');
    startButton(); // timeshift is true again; a boolean-only guard would now admit the old poll.
    const pauses=video.pauses,plays=video.plays;
    video.seekable={length:1,end:()=>1000};
    timer.fn();
    assert.equal(video.seeks.length,0);assert.equal(video.pauses,pauses);assert.equal(video.plays,plays);
    respond(network[1]);await flush();video.metadata();
    assert.equal(video.currentTime,0);assert.equal(video.paused,false);
  }else if(CASE==='rapid-tune'){
    const first=enterTimeshift(0);
    liveButton();const second=enterTimeshift(0);
    selectChannel('two');const third=enterTimeshift(0);
    assert.equal(network.length,3);
    respond(network[1],{url:'/vod/stale-two.m3u8'});await second;
    respond(network[0],{url:'/vod/stale-one.m3u8'});await first;
    assert.ok(video.src.startsWith('/c/two/'),video.src);
    assert.equal(timeshift,true,'the latest START remains active while old replies finish');
    assert.equal(shiftBusy,true,'stale finally must not release the latest request');
    respond(network[2],{url:'/vod/latest.m3u8'});await third;
    assert.equal(video.src,'/vod/latest.m3u8');
    video.metadata();assert.equal(video.currentTime,0);
    assert.equal(network[2].options.body.includes('"program_id":2'),true);
  }else if(CASE==='viewer-seek'){
    video.emit('pointerdown');
    video._time=35;video.emit('seeking');
    assert.equal(network.length,1);
    respond(network[0]);await flush();video.metadata();
    assert.equal(LAYOUT==='desktop'?playbackId:livePlaybackId,'vod-grant-1');
    assert.equal(video.currentTime,HLS?35:235);
    assert.equal(video.paused,false);assert.equal(network.length,1,'programmatic VOD seek must not recurse');
    video.ended=true;video.emit('ended');
    assertLive();assert.equal(refreshed,1,'timeshift program-end catches up to live');
  }else if(CASE==='stale-failure'){
    const first=enterTimeshift(0);
    liveButton();const second=enterTimeshift(0);
    network[0].headers.reject(Error('old request failed'));await first;
    assert.equal(timeshift,true);assert.equal(shiftBusy,true);assert.equal(notices.includes('Could not leave the live clock'),false);
    respond(network[1]);await second;video.metadata();
    assert.equal(video.currentTime,0);
  }else if(CASE==='pending-stop'){
    const pending=enterTimeshift(0),src=video.src;
    RetroAccounts.stopped=true;stopHook();
    respond(network[0]);await pending;
    assert.equal(video.src,src);assert.equal(pendingMetadata().length,0);
    assert.equal(shiftBusy,false);
  }else if(CASE==='stop'){
    startButton();respond(network[0]);await flush();
    const old=pendingMetadata()[0],plays=video.plays;
    RetroAccounts.stopped=true;stopHook();
    assert.equal(pendingMetadata().length,0);
    old();video.metadata();assert.equal(video.plays,plays);
    assert.equal(timers.size,0);
  }else if(CASE==='sync-metadata'){
    synchronousMetadata=true;
    const pending=enterTimeshift(60,true);
    respond(network[0]);await pending;
    assert.equal(video.currentTime,60,'subscribe before attach, not after metadata fired');
    assert.equal(video.paused,true);assert.equal(pendingMetadata().length,0);
  }else if(CASE==='binge-cancel'){
    if(LAYOUT==='desktop'){
      startButton();
      setBinge(true);
      const binge=playBinge({title_id:10});
      respond(network[0]);await flush();assertLive();
      respond(network[1],{url:'/vod/binge.m3u8',position:80});await binge;
      assert.equal(playbackId,'vod-grant-1');
      const old=pendingMetadata()[0];
      liveButton();old();video.metadata();
      assertLive();assert.equal(video.currentTime,0);
    }else{
      startButton();
      const binge=playVOD({title_id:10});
      respond(network[0]);await flush();assertLive();
      respond(network[1],{url:'/vod/binge.m3u8',position:80,key:'film:10'});await binge;
      assert.equal(vodPlaybackId,'vod-grant-1');
      const old=[...pv.listeners.get('loadedmetadata')][0],plays=pv.plays;
      pv.error={code:2};pv.emit('error');
      const [retryId,retry]=[...timers].find(([,timer])=>timer.delay===2500);
      closePlayer();
      assert.equal(timers.has(retryId),false);
      old();retry.fn();pv.metadata();
      assert.equal(pv.plays,plays);assert.equal(pv.seeks.length,0);
      assert.equal(network.length,2);
    }
  }else if(CASE==='binge-response'){
    const pending=LAYOUT==='desktop'?playBinge({title_id:10}):playVOD({title_id:10});
    liveButton();
    respond(network[0],{url:'/vod/stale-binge.m3u8',position:80});await pending;
    assertLive();assert.equal(pv.src,'');
  }else if(CASE==='cc-live'){
    $(LAYOUT==='desktop'?'#cc':'#vb-cc').onclick();
    assertLive();assert.equal(network.length,0);
    assert.ok(video.src.includes('&subs=1'));
  }else if(CASE==='cc-paused'||CASE==='cc-playing'||CASE==='cc-slot-boundary'||CASE==='cc-failure'){
    const pending=enterTimeshift(147,CASE!=='cc-playing');
    respond(network[0]);await pending;video.metadata();
    video._time=173;
    if(CASE==='cc-slot-boundary')CH[0].now={id:99,start:2000,end:3000};
    $(LAYOUT==='desktop'?'#cc':'#vb-cc').onclick();
    assert.equal(network.length,2);
    assert.equal(JSON.parse(network[1].options.body).program_id,1,'CC retains the detached programme');
    assert.equal(JSON.parse(network[1].options.body).subs,true);
    if(CASE==='cc-failure'){
      const source=video.src;
      network[1].headers.reject(Error('caption variant unavailable'));await flush();
      assert.equal(timeshift,true);assert.equal(video.src,source);
      assert.equal(shiftProgram.id,1);assert.equal(video.currentTime,173);
      assert.equal(video.paused,true);assert.equal(mediaReady,true);
      return;
    }
    respond(network[1]);await flush();video.metadata();
    assert.equal(timeshift,true);assert.equal(video.currentTime,173);
    assert.equal(video.paused,CASE!=='cc-playing');
  }else if(CASE==='cc-pending'||CASE==='cc-metadata'||CASE==='cc-poll'||CASE==='cc-slow'){
    const pending=enterTimeshift(185,true);
    if(CASE!=='cc-pending'){
      respond(network[0]);await pending;
      if(CASE==='cc-poll'||CASE==='cc-slow'){video.seekable={length:0};video.metadata();}
    }
    if(CASE==='cc-slow'){
      const now=Date.now;Date.now=()=>now()+21000;
      const timer=[...timers.values()].find(t=>t.delay===250);
      timer.fn();Date.now=now;
      assert.equal(video.seeks.length,0,'slow transcodes must not force a clamped, incorrect seek');
      assert.equal(video.paused,true);
    }
    $(LAYOUT==='desktop'?'#cc':'#vb-cc').onclick();
    assert.equal(network.length,2,'CC supersedes an unfinished caption variant');
    respond(network[1]);await flush();
    if(CASE==='cc-pending'){respond(network[0],{url:'/vod/stale.m3u8'});await pending;}
    video.seekable={length:1,end:()=>1000};video.metadata();
    assert.equal(video.currentTime,185);assert.equal(video.paused,true);
    assert.equal(timeshift,true);assert.notEqual(video.src,'/vod/stale.m3u8');
  }else if(CASE==='cc-vod'){
    const pending=LAYOUT==='desktop'?playBinge({title_id:10},true):playVOD({title_id:10},true);
    respond(network[0],{url:'/vod/film.m3u8',key:'film:10',subs:'bitmap'});await pending;
    const media=LAYOUT==='desktop'?video:pv;
    media.metadata();media._time=12;media.pause();
    $(LAYOUT==='desktop'?'#cc':'#pcc').onclick();
    const req=network.filter(r=>r.path==='/api/vod/play')[1];
    assert.equal(JSON.parse(req.options.body).title_id,10);
    assert.equal(JSON.parse(req.options.body).subs,true);
    respond(req,{url:'/vod/film-subs.m3u8',key:'film:10+subs',subs:'burn',position:0});await flush();
    media.metadata();
    assert.equal(media.currentTime,12,'caption reload must not use a stale or thresholded resume');
    assert.equal(media.paused,true);
    assert.equal((LAYOUT==='desktop'?bingePlay:cur).queueMode,true);
  }else if(CASE==='retry-cancel'){
    video.error={code:2};video.emit('error');
    const [timerId,timer]=[...timers][0];
    startButton();
    assert.equal(timers.has(timerId),false);
    const loads=video.loads.length;
    timer.fn();
    assert.equal(video.loads.length,loads);
    respond(network[0]);await flush();video.metadata();
    assert.equal(timeshift,true);
  }else throw Error('Unknown case '+CASE);
}
scenario().catch(error=>{console.error(error);process.exitCode=1;});
"""


@pytest.mark.parametrize("layout", ["desktop", "mobile"])
@pytest.mark.parametrize("hls", [False, True], ids=["native", "hlsjs"])
@pytest.mark.parametrize("case", [
    "initial-events", "pending-response", "pending-json", "metadata", "seek-poll",
    "rapid-tune", "viewer-seek", "stale-failure", "stop", "sync-metadata",
    "binge-cancel", "binge-response", "retry-cancel", "cc-reload", "pending-stop", "late-internal-seek",
    "cc-live", "cc-paused", "cc-playing", "cc-slot-boundary", "cc-pending", "cc-metadata", "cc-poll",
    "cc-vod", "cc-failure", "cc-slow",
])
def test_playback_transition_behavior(tmp_path, layout, hls, case):
    js = tmp_path / "transitions.js"
    prefix = f"const LAYOUT={json.dumps(layout)}, HLS={json.dumps(hls)}, CASE={json.dumps(case)};\n"
    js.write_text(prefix + _HARNESS + _playback_source(layout) + _SCENARIOS)
    result = subprocess.run([NODE, str(js)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
