"""Durable, account-gated chat viewing intents using the existing mobile player.

The HTTP handler must apply the normal page/session gate before rendering this
surface and preserve the full /embed query through PIN sign-in. This module
never receives credentials, looks up catalog data on the server, or starts media
while rendering. The browser resolves intent only after RetroAccounts.ready.
"""
from __future__ import annotations

import json
from urllib.parse import parse_qs

from . import mobile

_KEYS = {"q", "episode_id", "title_id", "season", "episode", "episode_name", "binge"}


def _intent(query_string: str) -> dict:
    invalid = {"error": "Invalid viewing link. Search for a title below.", "binge": True}
    try:
        if len(query_string) > 4096:
            return invalid
        args = parse_qs(query_string.removeprefix("?"), keep_blank_values=True, max_num_fields=12)
        if set(args) - _KEYS or any(len(values) != 1 for values in args.values()):
            return invalid
        result: dict = {"binge": True}
        if "binge" in args:
            if args["binge"][0] not in ("0", "1"):
                return invalid
            result["binge"] = args["binge"][0] == "1"
        if "q" in args:
            query = args["q"][0].strip()
            if (not query or len(query) > 200 or any(ord(c) < 32 for c in query)
                    or "://" in query or query.startswith(("/", "\\"))):
                return invalid
            result["q"] = query
        if "episode_name" in args:
            name = args["episode_name"][0].strip()
            if (not name or len(name) > 200 or any(ord(c) < 32 for c in name)
                    or "://" in name or name.startswith(("/", "\\"))):
                return invalid
            result["episode_name"] = name
        for key in ("episode_id", "title_id", "season", "episode"):
            if key not in args:
                continue
            value = args[key][0]
            minimum = 0 if key == "season" else 1
            if not value.isascii() or not value.isdigit() or not minimum <= int(value) <= 2_147_483_647:
                return invalid
            result[key] = int(value)
        if sum(key in result for key in ("q", "episode_id", "title_id")) > 1:
            return invalid
        if any(key in result for key in ("season", "episode", "episode_name")) and "q" not in result:
            return invalid
        return result
    except (ValueError, TypeError):
        return invalid


_STYLE = r"""
/* The mobile player's boot is replaced, not raced or hidden while it plays. */
.app main>.tab,.app>.tabbar,.clock,#era,#crt,#bw{display:none!important}
.app main{padding-bottom:0}
#embed-search{display:grid;gap:12px;padding:14px}
#embed-search h1{font-size:18px;margin:0;color:var(--text)}
#embed-search form{display:flex;gap:8px;flex-wrap:wrap}
#embed-query{flex:1;min-width:120px}
#embed-search input,#embed-search button{font:inherit;color:var(--text);
 background:var(--panel2);border:1px solid var(--border);border-radius:8px;padding:10px}
#embed-search button{cursor:pointer}
#embed-search button:focus-visible,#embed-query:focus-visible{outline:2px solid var(--accent)}
#embed-search label,#embed-status{color:var(--muted);font-size:13px}
#embed-results{display:grid;gap:8px}
#embed-results button{text-align:left;white-space:pre-line}
#embed-results button:disabled{color:var(--muted);cursor:default}
"""

_SURFACE = """
<section id=embed-search aria-labelledby=embed-heading>
 <h1 id=embed-heading>Watch in RetroGuide</h1>
 <form id=embed-form>
  <input id=embed-query type=search maxlength=200 placeholder="Movie or series title"
   aria-label="Movie or series title" title="Search only the library allowed for this profile">
  <button type=submit title="Find titles available to the signed-in RetroGuide profile">Find</button>
 </form>
 <label><input id=embed-binge type=checkbox title="Continue to the next permitted episode when this one ends"> Play next episode</label>
 <p id=embed-status role=status aria-live=polite>Checking RetroGuide profile…</p>
 <div id=embed-results></div>
 <button id=embed-queue type=button title="Play this profile's existing queue, with its repeat and random settings">Play profile queue</button>
</section>
"""

_BOOT = r"""
/* RETROGUIDE_EMBED_BOOT: no live tuning, progress polling, or autoplay on boot. */
const embedIntent = __INTENT__;
const embedQuery = document.getElementById('embed-query');
const embedStatus = document.getElementById('embed-status');
const embedResults = document.getElementById('embed-results');
const embedBinge = document.getElementById('embed-binge');
let embedRequest = 0;
embedBinge.checked = embedIntent.binge;
embedQuery.value = embedIntent.q || '';

// Keep the tested mobile VOD/queue/history/subtitle lifecycle. A single-item
// request suppresses only series auto-next, never alters the shared schedule.
const embedStartPlayer = startPlayer;
startPlayer = function(data, queueMode, fresh, generation){
  embedStartPlayer(embedBinge.checked || queueMode ? data : {...data, next:null}, queueMode, fresh, generation);
};
function embedNormalize(text){
  return String(text || '').normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,' ').trim();
}
function embedButton(text, action, playable=true){
  const button = document.createElement('button');
  button.type = 'button'; button.textContent = text; button.disabled = !playable;
  button.title = playable ? 'Play this item as the current RetroGuide profile' : 'This item has no playable file';
  button.onclick = action; embedResults.append(button);
  return button;
}
async function embedEpisodes(series, filters, sequence){
  embedStatus.textContent = 'Loading permitted episodes…';
  try{
    const detail = await api('/api/catalog/series/'+series.id);
    if(sequence!==embedRequest || RetroAccounts.stopped) return;
    embedResults.replaceChildren();
    let count=0;
    for(const season of detail.seasons || []){
      if(filters.season!==undefined && season.season!==filters.season) continue;
      for(const episode of season.episodes || []){
        if(filters.episode!==undefined && episode.episode!==filters.episode) continue;
        if(filters.episode_name && !embedNormalize(episode.name).includes(embedNormalize(filters.episode_name))) continue;
        count++;
        const label = series.name+' · S'+pad(season.season)+'E'+pad(episode.episode)
          +(episode.name ? ' · '+episode.name : '')+(episode.position ? ' · Resume' : '');
        embedButton(label, ()=>playVOD({episode_id:episode.id}), episode.playable);
      }
    }
    embedStatus.textContent = count ? 'Choose an episode. Only this profile’s allowed episodes appear.'
      : 'No permitted matching episodes. Try another season or title.';
  }catch(e){
    if(sequence===embedRequest && !RetroAccounts.stopped)
      embedStatus.textContent='Episodes unavailable. Try finding the title again.';
  }
}
async function embedResolve(intent){
  const sequence=++embedRequest;
  embedResults.replaceChildren();
  if(RetroAccounts.stopped || !await RetroAccounts.ready || RetroAccounts.stopped) return;
  if(sequence!==embedRequest) return;
  if(intent.error){ embedStatus.textContent=intent.error; return; }
  if(intent.episode_id){
    embedStatus.textContent='Press play to open this episode. RetroGuide checks access before playback.';
    embedButton('Play requested episode', ()=>playVOD({episode_id:intent.episode_id}));
    return;
  }
  const query=embedNormalize(intent.q);
  if(!query && !intent.title_id){ embedStatus.textContent='Find a movie or series, or play your profile queue.'; return; }
  embedStatus.textContent='Searching this profile’s library…';
  try{
    const catalog=await api('/api/catalog');
    if(sequence!==embedRequest || RetroAccounts.stopped) return;
    const matches=[];
    for(const movie of intent.season!==undefined || intent.episode!==undefined || intent.episode_name ? [] : catalog.movies || []){
      if(intent.title_id ? movie.id===intent.title_id : embedNormalize(movie.name).includes(query))
        matches.push({kind:'movie', item:movie});
    }
    if(!intent.title_id){
      for(const series of catalog.series || []){
        if(embedNormalize(series.name).includes(query)) matches.push({kind:'series', item:series});
      }
    }
    const exact=matches.filter(match=>embedNormalize(match.item.name)===query);
    const selected=exact.length ? exact : matches;
    if(selected.length===1 && selected[0].kind==='series'){
      return embedEpisodes(selected[0].item, intent, sequence);
    }
    embedStatus.textContent=selected.length ? 'Choose a title'+(selected.length>30?' (first 30; refine the search)':'')+'. Playback starts only when you pick play.'
      : 'No permitted matching titles. Try a different title.';
    for(const match of selected.slice(0,30)){
      const item=match.item;
      const label=item.name+(item.year?' ('+item.year+')':'')+' · '+(match.kind==='series'?'Episodes':'Play movie');
      const button=embedButton(label, ()=>match.kind==='series'
        ? embedEpisodes(item, intent, ++embedRequest) : playVOD({title_id:item.id}),
        match.kind==='series' || item.playable);
      if(match.kind==='series') button.title='Choose a permitted episode of this series';
    }
  }catch(e){
    if(sequence===embedRequest && !RetroAccounts.stopped)
      embedStatus.textContent='Library unavailable. Retry Find, or open RetroGuide outside the chat.';
  }
}
document.getElementById('embed-form').onsubmit=event=>{
  event.preventDefault();
  const q=embedQuery.value.trim();
  embedResolve(q ? {q} : {});
};
document.getElementById('embed-queue').onclick=async()=>{
  if(!await RetroAccounts.ready || RetroAccounts.stopped) return;
  try{ await playQueue(); }catch(e){ embedStatus.textContent='Queue unavailable. Try again.'; }
};
// The rendered adapter extends the mobile stop callback; do not replace it.
embedResolve(embedIntent);
"""


def render_embed(query_string: str) -> str:
    """Render a durable viewing intent, never an authenticated stream URL."""
    intent = json.dumps(_intent(query_string), ensure_ascii=True).replace("<", "\\u003c")
    page = mobile.render_mobile()
    # Keep one player implementation while explicitly replacing its auto-live
    # bootstrap. Fail visibly on upstream template changes instead of starting
    # an unexpected live stream behind a chat card.
    marker = "(async function init(){"
    stop_marker = "RetroAccounts.registerStop(()=>{"
    if page.count(marker) != 1 or page.count(stop_marker) != 1:
        raise RuntimeError("mobile player bootstrap changed; update the embed adapter")
    before, after = page.split(marker, 1)
    if "})();" not in after:
        raise RuntimeError("mobile player bootstrap terminator missing")
    _, ending = after.split("})();", 1)
    page = before + _BOOT.replace("__INTENT__", intent) + ending
    return (page.replace(stop_marker, stop_marker + """
  document.getElementById('embed-results').replaceChildren();
  document.getElementById('embed-query').value='';
  document.getElementById('embed-status').textContent='RetroGuide profile session ended.';
""", 1)
            .replace("</style>", _STYLE + "\n</style>", 1)
            .replace("<main>", "<main>" + _SURFACE, 1))
