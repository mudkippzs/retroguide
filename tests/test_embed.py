"""Exercise the actual embed bootstrap with mocked authorized API responses."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from urllib.parse import urlencode

import pytest

from tvguide.stream import embed

NODE = shutil.which("node")
_HARNESS = r"""
const vm=require('node:vm');
const input=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
class Element{
  constructor(){this.children=[];this.textContent='';this.value='';this.checked=false;}
  append(node){this.children.push(node);}
  replaceChildren(){this.children=[];}
}
const elements={};
const element=id=>elements[id] || (elements[id]=new Element());
let resolveReady;
const calls=[], plays=[], started=[];
const ready=new Promise(resolve=>{resolveReady=resolve;});
const accounts={ready,stopped:!!input.stopped};
const ctx=vm.createContext({
  document:{getElementById:element,createElement:()=>new Element()},
  RetroAccounts:accounts,
  startPlayer:(data,queue,fresh)=>started.push({data,queue,fresh}),
  playVOD:body=>plays.push(body),
  playQueue:()=>plays.push({queue:true}),
  pad:n=>String(n).padStart(2,'0'),
  api:async path=>{
    calls.push(path);
    if(input.fail) throw new Error('offline');
    return input.responses[path] || {};
  },
});
vm.runInContext(input.script,ctx);
const tick=async()=>{for(let i=0;i<5;i++) await new Promise(resolve=>setImmediate(resolve));};
(async()=>{
  await tick();
  const beforeReady=[...calls];
  resolveReady(input.ready===false?null:{id:7,role:'kid'});
  await tick();
  if(input.click!==undefined){const button=element('embed-results').children[input.click];if(button&&!button.disabled)await button.onclick();}
  if(input.queue) await element('embed-queue').onclick();
  if(input.submit!==undefined){
    element('embed-query').value=input.submit;
    element('embed-form').onsubmit({preventDefault(){}});
  }
  await tick();
  if(input.start)ctx.startPlayer(input.start,false,false);
  if(input.stop)vm.runInContext(input.stop,ctx);
  console.log(JSON.stringify({beforeReady,calls,plays,started,
    status:element('embed-status').textContent,
    query:element('embed-query').value,
    buttons:element('embed-results').children.map(button=>({text:button.textContent,disabled:button.disabled}))
  }));
})().catch(error=>{console.error(error);process.exit(1);});
"""


def _boot(query=""):
    page = embed.render_embed(query)
    return page.split("/* RETROGUIDE_EMBED_BOOT:", 1)[1].split("</script>", 1)[0].split("*/", 1)[1]


def _run(query="", **kwargs):
    if NODE is None:
        pytest.skip("node not installed")
    data = {"script": _boot(query), "responses": {}, **kwargs}
    out = subprocess.run([NODE, "-e", _HARNESS], input=json.dumps(data),
                         capture_output=True, text=True, timeout=10, check=True)
    return json.loads(out.stdout)


def test_embed_reuses_player_and_replaces_auto_live_boot():
    page = embed.render_embed("q=Film&binge=1")
    assert "(async function init(){" not in page
    assert "RETROGUIDE_EMBED_BOOT" in page
    assert "if(curSlug){ selectChannel(curSlug); }" not in page
    assert "/static/accounts.js" in page
    assert "/static/hls.min.js" in page
    assert "id=account-badge" in page and "id=embed-search" in page
    assert "function playVOD(" in page and "function playQueue(" in page
    assert "await RetroAccounts.ready" in page
    assert "RetroAccounts.registerStop" in page
    assert "localStorage" not in _boot()


def test_render_does_not_reflect_unknown_credentials_or_script_tags():
    query = urlencode({"q": "</script><script>alert('x')</script>"})
    page = embed.render_embed(query)
    assert "</script><script>alert" not in page
    assert "\\u003c/script>" in page
    boot = _boot("q=Film&pin=PRIVATE&session=SECRET")
    assert "PRIVATE" not in boot and "SECRET" not in boot
    assert embed._intent("q=x&q=y").get("error")


@pytest.mark.parametrize("query", [
    "episode_id=-1", "episode_id=0", "episode_id=2147483648", "episode_id=1&title_id=2",
    "title_id=2&season=1", "q=&binge=1", "q=x&binge=yes", "q=%00secret",
    "q=https://example.com", "q=/path", "q=" + "a" * 201, "a=1&" * 20,
])
def test_invalid_intents_fail_closed(query):
    assert embed._intent(query).get("error")


def test_zero_special_season_and_unicode_titles_are_valid():
    assert embed._intent("q=Show&season=0&episode=1&binge=0") == {
        "q": "Show", "season": 0, "episode": 1, "binge": False,
    }
    data = _run(urlencode({"q": "進撃の巨人"}),
                responses={"/api/catalog": {"series": [], "movies": [
                    {"id": 8, "name": "進撃の巨人", "playable": True},
                ]}})
    assert len(data["buttons"]) == 1


def test_no_catalog_or_playback_before_account_ready_and_no_boot_autoplay():
    data = _run("q=Film", responses={"/api/catalog": {"movies": [
        {"id": 5, "name": "Film", "playable": True},
    ]}})
    assert data["beforeReady"] == []
    assert data["calls"] == ["/api/catalog"]
    assert data["plays"] == []
    assert data["buttons"][0]["text"] == "Film · Play movie"
    assert _run("q=Film", ready=False)["calls"] == []
    assert _run("q=Film", stopped=True)["calls"] == []


def test_disambiguation_never_plays_until_clicked():
    data = _run("q=Film", responses={"/api/catalog": {"movies": [
        {"id": 5, "name": "Film", "year": 1980, "playable": True},
        {"id": 6, "name": "Film", "year": 2000, "playable": True},
    ]}}, click=1)
    assert len(data["buttons"]) == 2
    assert data["plays"] == [{"title_id": 6}]


def test_episode_filters_only_resolve_authorized_series_and_episodes():
    data = _run("q=Show&season=2&episode=3", responses={
        "/api/catalog": {"series": [{"id": 4, "name": "Show"}],
                         "movies": [{"id": 10, "name": "Show", "playable": True}]},
        "/api/catalog/series/4": {"seasons": [
            {"season": 1, "episodes": [{"id": 1, "episode": 3, "playable": True}]},
            {"season": 2, "episodes": [{"id": 23, "episode": 3, "name": "<b>Title</b>", "playable": True}]},
        ]},
    }, click=0)
    assert len(data["buttons"]) == 1
    assert "S02E03" in data["buttons"][0]["text"]
    assert "<b>Title</b>" in data["buttons"][0]["text"]  # assigned as textContent
    assert data["plays"] == [{"episode_id": 23}]


def test_episode_can_be_requested_by_name_without_numbers():
    data = _run("q=Futurama&episode_name=Space+Pilot+3000", responses={
        "/api/catalog": {"series": [{"id": 4, "name": "Futurama"}]},
        "/api/catalog/series/4": {"seasons": [{"season": 1, "episodes": [
            {"id": 1, "episode": 1, "name": "Space Pilot 3000", "playable": True},
            {"id": 2, "episode": 2, "name": "The Series Has Landed", "playable": True},
        ]}]},
    }, click=0)
    assert len(data["buttons"]) == 1
    assert "Space Pilot 3000" in data["buttons"][0]["text"]
    assert data["plays"] == [{"episode_id": 1}]


def test_durable_ids_wait_for_play_and_missing_movies_remain_unavailable():
    data = _run("episode_id=42", click=0)
    assert data["calls"] == []
    assert data["plays"] == [{"episode_id": 42}]
    missing = _run("title_id=42")
    assert missing["plays"] == [] and missing["buttons"] == []


def test_binge_uses_existing_next_semantics_and_queue():
    start = {"title": "Show", "next": {"episode_id": 2}}
    single = _run("episode_id=1&binge=0", start=start)
    assert single["started"][0]["data"]["next"] is None
    binge = _run("episode_id=1&binge=1", start=start, queue=True)
    assert binge["started"][0]["data"]["next"] == {"episode_id": 2}
    assert binge["plays"] == [{"queue": True}]


def test_embed_extends_mobile_stop_callback_to_clear_private_results():
    page = embed.render_embed("q=Film")
    stop = page.split("RetroAccounts.registerStop(()=>{", 1)[1].split("clearTimeout", 1)[0]
    data = _run("q=Film", responses={"/api/catalog": {"movies": [
        {"id": 5, "name": "Film", "playable": True},
    ]}}, stop=stop)
    assert data["buttons"] == []
    assert data["query"] == ""
    assert "session ended" in data["status"]


def test_empty_invalid_offline_and_refined_search_have_visible_states():
    assert "Find a movie" in _run()["status"]
    assert "Invalid viewing link" in _run("q=x&token=secret")["status"]
    assert "Library unavailable" in _run("q=x", fail=True)["status"]
    data = _run("q=x", submit="Other", responses={"/api/catalog": {"movies": [
        {"id": 4, "name": "Other", "playable": False},
    ]}})
    assert data["buttons"] == [{"text": "Other · Play movie", "disabled": True}]


def test_generated_scripts_parse():
    if NODE is None:
        pytest.skip("node not installed")
    for script in re.findall(r"<script>(.*?)</script>", embed.render_embed("q=Film"), re.S):
        subprocess.run([NODE, "--check"], input=script, text=True,
                       capture_output=True, timeout=10, check=True)


def test_template_drift_fails_instead_of_running_live(monkeypatch):
    monkeypatch.setattr(embed.mobile, "render_mobile", lambda: "<html>No player boot</html>")
    with pytest.raises(RuntimeError, match="bootstrap changed"):
        embed.render_embed("q=Film")
