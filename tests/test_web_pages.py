"""Web surfaces: template injection and JS syntax (node --check when present).

A page whose script fails to parse renders chrome but never boots — exactly
the failure node --check catches and pytest alone can't see.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tvguide.stream import accounts_ui, mobile, web

node = shutil.which("node")
needs_node = pytest.mark.skipif(node is None, reason="node not installed")


def _script(page: str) -> str:
    assert "<script>" in page and "</script>" in page
    return page.split("<script>", 1)[1].split("</script>", 1)[0]


def test_desktop_page_injects_tokens():
    page = web.render_app("cinema")
    assert "__TOKENS__" not in page and "__INITIAL__" not in page
    assert "--accent:#36e0c8" in page and '"cinema"' in page


def test_mobile_page_injects_tokens():
    page = mobile.render_mobile()
    assert "__TOKENS__" not in page and "__ERA__" not in page
    assert "--accent:#36e0c8" in page and "tab-binge" in page


def test_desktop_page_labels_air_times():
    page = web.render_app("cinema")
    assert "Program start, local clock time" in page
    assert "Started " in page
    assert "Ends " in page


def test_mobile_page_labels_air_times():
    page = mobile.render_mobile()
    assert "Program start, local clock time" in page
    assert "Started " in page
    assert "Ends " in page


def test_desktop_page_has_binge_mode():
    page = web.render_app("cinema")
    assert "id=binge" in page
    assert "id=bingepanel" in page
    assert "/api/catalog" in page
    assert "/api/queue" in page
    assert "playBinge" in page


@pytest.mark.parametrize("page", [web.render_app("cinema"), mobile.render_mobile()])
def test_pages_use_session_profiles_not_personal_channel_filters(page):
    assert "id=catfilter" not in page
    assert "id=usermode" not in page
    assert "retro_hidden_ch" not in page
    assert "retro_cat" not in page
    assert "/static/accounts.js" in page
    assert "id=account-badge" in page
    assert "id=account-switch" in page
    assert "id=account-pin-form" in page
    assert "id=history-account" in page
    assert "id=account-history" in page
    assert "await RetroAccounts.ready" in page
    assert "RetroAccounts.registerStop" in page
    assert "storageKey('prev_ch')" in page
    assert "not proof" in page


def test_desktop_page_has_timeshift_controls():
    page = web.render_app("cinema")
    assert "id=golive" in page
    assert "id=startover" in page
    assert "enterTimeshift" in page
    assert "program_id" in page
    assert "/static/hls.min.js" in page


def test_mobile_page_has_timeshift_controls():
    page = mobile.render_mobile()
    assert "id=vb-start" in page
    assert "id=vb-live" in page
    assert "enterTimeshift" in page


def test_desktop_page_has_audio_output_controls():
    page = web.render_app("cinema")
    assert "<select id=audioout" in page
    assert "prompt('Audio output" not in page
    assert "webkitShowPlaybackTargetPicker" in page


def test_mobile_page_has_airplay_control():
    page = mobile.render_mobile()
    assert "id=vb-air" in page
    assert "<select id=audioout" in page
    assert "webkitShowPlaybackTargetPicker" in page


def test_desktop_page_has_last_channel_control():
    page = web.render_app("cinema")
    assert "id=last" in page
    assert "storageKey('prev_ch')" in page
    assert "function lastChannel" in page


def test_mobile_page_has_last_channel_control():
    page = mobile.render_mobile()
    assert "id=vb-last" in page
    assert "storageKey('prev_ch')" in page
    assert "function lastChannel" in page


@needs_node
def test_desktop_page_js_parses(tmp_path):
    js = tmp_path / "web.js"
    js.write_text(_script(web.render_app(None)))
    subprocess.run([node, "--check", str(js)], check=True)


@needs_node
def test_mobile_page_js_parses(tmp_path):
    js = tmp_path / "mobile.js"
    js.write_text(_script(mobile.render_mobile()))
    subprocess.run([node, "--check", str(js)], check=True)


def _accounts_script():
    return Path(accounts_ui.__file__).with_name("static").joinpath("accounts.js")


def test_login_is_operator_configured_picker_not_signup():
    page = accounts_ui.render_login("/m")
    assert 'data-next="/m"' in page
    assert "id=profile-list" in page
    assert "id=login-pin" in page
    assert "id=login-confirm" in page
    assert "/static/accounts.js" in page
    assert "local operator" in page
    assert "signup" not in page and "id=admin" not in page
    assert "__" not in page


@pytest.mark.parametrize("path", ["https://example.com", "//example.com", "/\\example.com", "javascript:alert(1)"])
def test_login_rejects_external_next_path(path):
    assert 'data-next="/"' in accounts_ui.render_login(path)


def test_login_escapes_next_path():
    page = accounts_ui.render_login('/?q="><img src=x onerror=alert(1)>')
    assert 'data-next="/?q=&quot;&gt;&lt;img src=x onerror=alert(1)&gt;"' in page


def test_shared_accounts_script_safety_and_audio_contract():
    script = _accounts_script().read_text()
    assert "innerHTML" not in script
    assert "textContent" in script
    assert "getUserMedia" not in script
    for token in ("selectAudioOutput", "enumerateDevices", "devicechange", "setSinkId",
                  "/api/accounts", "/api/session", "/api/login", "/api/logout", "/api/pin",
                  "/api/history/accounts", "/api/history?account_id=", "response.status === 401"):
        assert token in script
    assert "store.set('retro_account_id'" in script
    assert "store.set('pin" not in script
    assert "profile.pin_set" in script
    assert "account.role !== 'adult'" in script
    assert "video.removeAttribute('src')" in script


@pytest.mark.parametrize("page", [web.render_app(None), mobile.render_mobile()])
def test_pages_report_live_and_vod_only_when_playing(page):
    assert "/api/viewing" in page
    assert "/api/watch" in page
    assert "playback_id:" in page
    assert "paused ||" in page
    assert "readyState<3" in page
    assert "account_id:" not in _script(page)
    assert ",15000)" in page or ", 15000)" in page


@needs_node
def test_shared_accounts_js_parses():
    subprocess.run([node, "--check", str(_accounts_script())], check=True)


@needs_node
@pytest.mark.parametrize("scenario", [
    "picker", "session", "audio", "adult", "logout", "cross-tab", "session-change", "history-pages",
    "media-session-change", "media-binding",
])
def test_accounts_script_behavior(tmp_path, scenario):
    """Execute real shared JS against minimal DOM/media doubles, not string checks."""
    harness = tmp_path / "accounts-behavior.js"
    harness.write_text(r"""
const vm = require('node:vm'), fs = require('node:fs'), assert = require('node:assert/strict');
const scenario = process.argv[3], calls = [], stored = new Map(), redirects = [], listeners = {}, intervals = [];
const profile = {id:7, name:'<img src=x onerror=alert(1)>', avatar:'🐱', role:'kid', pin_set:false};
if(scenario==='adult') profile.role='adult';
class El {
  constructor(){ this.children=[]; this.dataset={}; this.value=''; this.hidden=false; this.options=this.children; this.events={}; }
  set innerHTML(value){ throw Error('Unsafe HTML rendering'); }
  append(...els){ this.children.push(...els); }
  replaceChildren(...els){ this.children.splice(0, this.children.length, ...els); }
  add(el){ this.children.push(el); }
  setAttribute(k,v){ this[k]=v; }
  addEventListener(k,fn){ this.events[k]=fn; }
  querySelector(){ return new El(); }
  querySelectorAll(){ return this.children; }
  reset(){ resets++; }
  focus(){}
  showModal(){ this.open=true; }
  close(){ this.open=false; }
}
let resets=0, pauses=0, clears=0, loads=0, stopCalls=0, chosen=0, sink=[], logoutFailures=1;
const ids = {}, el = id => ids[id] || (ids[id] = new El());
const video = {pause(){pauses++;}, removeAttribute(){clears++;}, load(){loads++;},
  async setSinkId(id){sink.push(id);}};
const deviceEvents = {};
let outputs=[{kind:'audiooutput',deviceId:'headphones',label:''}], mediaSession='live-session-7';
const context = {
  console, setTimeout, clearTimeout, Promise, Date, Math, Number, String, Error, URL, Request, Headers,
  setInterval(fn){intervals.push(fn);return intervals.length;},
  crypto:{randomUUID(){return 'playback-test';}},
  Option:function(text,value){this.textContent=text;this.value=String(value);},
  HTMLMediaElement:function(){},
  navigator:{mediaDevices:{
    async enumerateDevices(){return outputs;},
    async selectAudioOutput(){chosen++;return {deviceId:'speaker',label:'Speakers'};},
    addEventListener(k,fn){deviceEvents[k]=fn;}
  }},
  localStorage:{getItem:k=>stored.get(k)||null,setItem:(k,v)=>stored.set(k,v),removeItem:k=>stored.delete(k)},
  location:{pathname:'/m',href:'http://localhost/m',origin:'http://localhost',replace(path){redirects.push(path);}},
  document:{
    body:{dataset:{next:'/m'}},
    getElementById(id){if(id==='profile-list' && scenario!=='picker')return null; return el(id);},
    createElement(){return new El();},
    querySelectorAll(selector){return selector==='video'?[video]:[];},
    addEventListener(k,fn){listeners[k]=fn;}
  },
  addEventListener(k,fn){listeners[k]=fn;},
  async fetch(path,opt={}){
    calls.push([path,opt.body ? JSON.parse(opt.body) : null,opt.headers]);
    let data={},status=200;
    if(path==='/api/accounts') data={accounts:[profile]};
    if(path==='/api/login') data={ok:true,account:profile};
    if(path==='/api/session') data={account:profile,media_session:mediaSession};
    if(path==='/api/history/accounts') data={accounts:[profile,{id:9,name:'Old profile',archived:true,enabled:false}]};
    if(path.startsWith('/api/history?')) data={history:[{title:profile.name,position:30,duration:100}]};
    if(path.startsWith('/api/history?') && scenario==='history-pages') {
      const older=path.includes('before_id=');
      data={history:[{id:older?3:4,title:older?'Earlier':profile.name,position:30,duration:100}],has_more:!older};
    }
    if(path==='/api/logout' && logoutFailures-->0) throw Error('Network failed');
    if(path==='/unauthorized') status=401;
    return {ok:status===200,status,async json(){return JSON.parse(JSON.stringify(data));}};
  }
};
context.HTMLMediaElement.prototype.setSinkId = async function(){};
context.window=context;
stored.set('retro_prev_ch','adult-old'); stored.set('retro_hidden_ch','{}');
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[2],'utf8'),context);
const flush=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  await context.RetroAccounts.ready; await flush();
  assert.equal(stored.has('retro_prev_ch'),false);
  assert.equal(stored.has('retro_hidden_ch'),false);
  assert.equal(context.RetroAccounts.isPlaying(video),false);
  listeners.playing({target:video});
  assert.equal(context.RetroAccounts.isPlaying(video),true);
  listeners.waiting({target:video});
  assert.equal(context.RetroAccounts.isPlaying(video),false);
  if(scenario==='picker'){
    const button=el('profile-list').children[0];
    assert.equal(button.children[1].textContent,profile.name);
    button.onclick();
    assert.equal(el('login-confirm-label').hidden,false);
    assert.equal(stored.get('retro_account_id'),'7');
    el('login-pin').value='1234';el('login-confirm').value='0000';
    await el('login-form').onsubmit({preventDefault(){}});
    assert.equal(calls.some(([p])=>p==='/api/login'),false);
    el('login-confirm').value='1234';
    await el('login-form').onsubmit({preventDefault(){}});
    const body=calls.find(([p])=>p==='/api/login')[1];
    assert.deepEqual(body,{account_id:7,pin:'1234',setup:true});
    assert.deepEqual(redirects,['/m']);
    assert.equal([...stored.values()].includes('1234'),false);
    assert.ok(resets>0);
  } else if(scenario==='session'){
    assert.equal(context.RetroAccounts.storageKey('prev_ch'),'retro_account_7_prev_ch');
    await context.fetch('/api/example');
    assert.equal(calls.find(([p])=>p==='/api/example')[2].get('X-Retro-Account'),'7');
    await el('account-badge').onclick();
    assert.equal(el('history-label').hidden,true);
    await flush();
    assert.equal(calls.some(([p])=>p==='/api/history/accounts'),false);
    assert.equal(el('account-history').children[0].textContent.startsWith(profile.name),true);
    context.RetroAccounts.registerStop(()=>stopCalls++);
    await assert.rejects(context.fetch('/unauthorized'));
    assert.equal(context.RetroAccounts.stopped,true);
    assert.equal(stopCalls,1); assert.equal(pauses,1); assert.equal(clears,1);assert.equal(loads,1);
    assert.equal(redirects[0],'/m');
    await assert.rejects(context.fetch('/api/now'));
    assert.equal(calls.some(([p])=>p==='/api/now'),false);
    listeners.play({target:video}); assert.equal(pauses,2);
  } else if(scenario==='audio') {
    assert.equal(chosen,0);
    assert.equal(el('audioout').options.find(o=>o.value==='headphones').textContent,'Audio output 1');
    el('audioout').value='__choose__'; await el('audioout').onchange();
    assert.equal(chosen,1); assert.equal(stored.get('retro_sink'),'speaker');
    assert.equal(sink.at(-1),'speaker');
    outputs=[]; await deviceEvents.devicechange();
    assert.equal(sink.at(-1),''); assert.equal(stored.get('retro_sink'),'');
  } else if(scenario==='adult') {
    await el('account-badge').onclick(); await flush();
    assert.equal(el('history-label').hidden,false);
    assert.equal(el('history-account').options[1].textContent,'Old profile (archived)');
    el('history-account').onchange({target:{value:'9'}}); await flush();
    assert.ok(calls.some(([p])=>p==='/api/history?account_id=9'));
    const form=el('account-pin-form');
    form.elements={old_pin:{value:'1234'},new_pin:{value:'5678'},confirm_pin:{value:'5678'}};
    await form.onsubmit({preventDefault(){},target:form});
    assert.deepEqual(calls.find(([p])=>p==='/api/pin')[1],{old_pin:'1234',new_pin:'5678'});
    assert.equal(context.RetroAccounts.stopped,true);
    assert.equal(redirects[0],'/m');
    assert.equal([...stored.values()].some(value=>value==='1234'||value==='5678'),false);
  } else if(scenario==='history-pages') {
    await el('account-badge').onclick(); await flush();
    assert.equal(el('history-more').hidden,false);
    await el('history-more').onclick();
    assert.ok(calls.some(([p])=>p==='/api/history?account_id=7&before_id=4'));
    assert.equal(el('account-history').children.length,2);
    assert.equal(el('history-more').hidden,true);
  } else if(scenario==='logout') {
    context.RetroAccounts.registerStop(()=>stopCalls++);
    await el('account-switch').onclick();
    assert.equal(context.RetroAccounts.stopped,true);
    assert.equal(redirects.length,0);
    assert.equal(context.document.body.inert,false);
    assert.ok(el('account-status').textContent.includes('Playback is stopped'));
    await el('account-switch').onclick();
    assert.equal(stopCalls,1); assert.equal(pauses,1);
    assert.deepEqual(redirects,['/m']);
  } else if(scenario==='cross-tab') {
    listeners.storage({key:'retro_session_epoch'});
    assert.equal(context.RetroAccounts.stopped,true);
    assert.equal(pauses,1);assert.equal(clears,1);
    assert.deepEqual(redirects,['/m']);
  } else if(scenario==='session-change') {
    profile.id=8;
    await intervals[0]();
    assert.equal(context.RetroAccounts.stopped,true);
    assert.deepEqual(redirects,['/m']);
  } else if(scenario==='media-session-change') {
    mediaSession='new-login-to-same-profile';
    await intervals[0]();
    assert.equal(context.RetroAccounts.stopped,true);
    assert.deepEqual(redirects,['/m']);
  } else if(scenario==='media-binding') {
    assert.equal(context.RetroAccounts.mediaUrl('/c/kids/index.m3u8?subs=1'),
      '/c/kids/index.m3u8?subs=1&media_session=live-session-7');
    assert.equal(context.RetroAccounts.livePlaybackId(42),'live-session-7:42');
    assert.throws(()=>context.RetroAccounts.mediaUrl('https://elsewhere.invalid/c/kids/live.mp4'));
    listeners.storage({key:'retro_session_epoch'});
    assert.throws(()=>context.RetroAccounts.mediaUrl('/c/kids/live.mp4'));
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
""")
    subprocess.run([node, str(harness), str(_accounts_script()), scenario],
                   check=True, timeout=15)
