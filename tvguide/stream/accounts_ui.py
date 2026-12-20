"""Shared account chrome and the unauthenticated profile picker.

Profiles are configured by the local operator; the browser cannot create or
administer accounts. Profile data is loaded by accounts.js using textContent.
"""
from __future__ import annotations

from html import escape
from urllib.parse import urlsplit

from .tokens import TOKENS_CSS

ACCOUNTS_CSS = r"""
.account-button,.account-panel button,.account-panel input,.account-panel select,
.audio-output{font:inherit;background:var(--panel2);color:var(--text);
 border:1px solid var(--border);border-radius:8px;padding:8px;max-width:100%}
.account-button,.account-panel button{cursor:pointer}
.account-button{white-space:nowrap;max-width:160px;overflow:hidden;text-overflow:ellipsis}
.account-panel{background:var(--panel);color:var(--text);border:1px solid var(--border);
 border-radius:16px;padding:20px;backdrop-filter:blur(16px);font-family:var(--font)}
dialog.account-panel{width:min(560px,94vw);max-height:85dvh;overflow:auto}
dialog.account-panel::backdrop{background:var(--bloom);backdrop-filter:blur(8px)}
.account-panel h1,.account-panel h2{margin:0 0 12px}
.account-panel label{display:grid;gap:6px;margin:12px 0}
.account-panel form{display:grid;gap:6px}
.account-panel button:focus-visible,.account-panel input:focus-visible,
.account-panel select:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.account-panel button[aria-pressed=true]{border-color:var(--accent)}
.account-actions,.profile-grid{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}
.profile-grid button{display:grid;gap:8px;min-width:110px;flex:1}
.profile-avatar{font-size:36px}
.account-muted,.account-history{color:var(--muted);font-size:13px}
.account-history{list-style:none;padding:0;max-height:35dvh;overflow:auto}
.account-history li{border-top:1px solid var(--border);padding:10px 0;white-space:pre-line}
.account-status{min-height:1.5em;color:var(--now)}
.account-login{margin:0;min-height:100dvh;background:var(--bg);color:var(--text);
 font-family:var(--font);display:grid;place-items:center;padding:20px}
.account-login>main{width:min(580px,100%);height:auto;display:block;overflow:visible}
.account-login .brand{color:var(--accent);letter-spacing:2px;font-weight:800;margin-bottom:20px}
.account-panel [hidden]{display:none!important}
.audio-output{font-size:11px;min-width:0;max-width:155px}
header{flex-wrap:wrap}
"""

ACCOUNT_CHROME = r"""
<button id=account-badge class=account-button title="Current profile, viewing history, PIN and switching" type=button>PROFILE</button>
"""

ACCOUNT_DIALOG = r"""
<dialog id=account-dialog class=account-panel aria-labelledby=account-heading>
 <h2 id=account-heading>Your profile</h2>
 <div class=account-actions>
  <button id=account-switch type=button title="Stop playback and sign out before choosing another profile">Switch profile / log out</button>
  <button id=account-close type=button title="Return to the current program">Close</button>
 </div>
 <form id=account-pin-form>
  <h3>Change your PIN</h3>
  <label>Current PIN<input name=old_pin type=password inputmode=numeric autocomplete=current-password required title="Your current profile PIN"></label>
  <label>New PIN<input name=new_pin type=password inputmode=numeric autocomplete=new-password required title="New PIN for this profile"></label>
  <label>Confirm new PIN<input name=confirm_pin type=password inputmode=numeric autocomplete=new-password required title="Repeat the new PIN"></label>
  <button type=submit title="Change your PIN and sign out all sessions for this profile">Save PIN and sign out</button>
 </form>
 <h3>Viewing history</h3>
 <p class=account-muted>Client-reported playback progress, not proof someone watched.</p>
 <label id=history-label hidden>Review profile<select id=history-account title="Adults can review their own or a child's viewing history"></select></label>
 <p id=history-status class=account-muted role=status></p>
 <ol id=account-history class=account-history></ol>
 <button id=history-more type=button hidden title="Review older retained playback records for this profile">Older history</button>
 <p id=account-status class=account-status role=status aria-live=polite></p>
</dialog>
"""


def render_login(next_path: str = "/") -> str:
    """Render a picker, never signup/admin. Only same-origin relative returns."""
    if (not next_path.startswith("/") or next_path.startswith("//")
            or "\\" in next_path or any(ord(char) < 32 for char in next_path)):
        next_path = "/"
    parsed = urlsplit(next_path)
    if parsed.scheme or parsed.netloc:
        next_path = "/"
    return f"""<!doctype html>
<html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>RetroGuide · Choose profile</title>
<style>{TOKENS_CSS}{ACCOUNTS_CSS}</style></head>
<body class=account-login data-next="{escape(next_path, quote=True)}">
<main class=account-panel>
 <div class=brand>RETROGUIDE</div>
 <h1>Who's watching?</h1>
 <p class=account-muted>Choose your profile and enter your PIN.</p>
 <div id=profile-list class=profile-grid aria-label="Configured profiles"></div>
 <form id=login-form hidden>
  <h2 id=login-heading></h2>
  <p id=login-help class=account-muted></p>
  <label>PIN<input id=login-pin type=password inputmode=numeric autocomplete=current-password required title="PIN for the selected profile"></label>
  <label id=login-confirm-label hidden>Confirm PIN<input id=login-confirm type=password inputmode=numeric autocomplete=new-password title="Repeat your new PIN"></label>
  <button type=submit title="Sign in to this profile">Watch TV</button>
 </form>
 <p id=login-status class=account-status role=status aria-live=polite>Loading profiles…</p>
 <p class=account-muted>Profiles are configured by the local operator.</p>
</main><script src="/static/accounts.js"></script></body></html>"""
