"""A tiny HTTP server that streams the *currently airing* program of a channel
to any browser on the LAN.

The desktop player stays the source of truth for the schedule; this just lets
you tune in from a phone/laptop/TV without the server's screen. Each channel
behaves like a real broadcast: you join at the wall-clock offset (you miss the
start), and when a program ends the page auto-advances to the next one.

Implementation notes
---------------------
* No extra dependencies -- stdlib ``http.server`` + ``ffmpeg`` (already a
  project dependency for probing).
* The video endpoint shells out to ffmpeg, input-seeks to the live offset and
  pipes a fragmented MP4 (``frag_keyframe+empty_moov``) straight to the
  response, which every modern browser plays progressively with no JS shim.
* Transcoding to H.264/AAC is on by default so HEVC/10-bit files (which
  browsers can't decode) still play. Flip ``[stream].transcode = false`` to
  remux instead when your library is already browser-friendly.
"""
from __future__ import annotations

import json
import hashlib
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse

from ..config import Config
from ..db import connect
from .. import accounts, repo
from ..binge import playlist, account_playlist
from ..schedule.dayparts import channel_category
from . import mobile, web
from . import access
from .hls import HlsManager
from .media import encode_chain, english_audio_map, english_subtitle
from .procutil import kill_proc
from .vod import VodManager, valid_key

_ICON_PATH = os.path.join(os.path.dirname(__file__), "assets", "icon.png")

_MOBILE_UA_RE = re.compile(r"iPhone|iPod|iPad|Android.*Mobile", re.I)

log = logging.getLogger("tvguide.stream")

_SEG_RE = re.compile(r"^seg_\d{1,6}\.ts$")
_LIVE_CACHE_KEY = "__live_media__"

# How long a single response write may block on a stalled/half-open client
# before we tear the stream down (and reap its ffmpeg). Generous enough to
# survive normal buffering pauses; bounded so a slept iPad can't pin a thread.
_WRITE_TIMEOUT_SEC = 120


class _StreamState:
    """Shared, thread-safe accounting for live transcodes: a concurrency cap
    plus a registry so every ffmpeg can be reaped on shutdown."""

    def __init__(self, max_streams: int):
        self.max_streams = max(1, int(max_streams))
        self._sem = threading.BoundedSemaphore(self.max_streams)
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()
        self._grants: dict[str, dict] = {}

    def grant(self, token: str, account_id: int, info: dict,
              cache_key: str, channel_slug=None) -> str:
        """Bind cached media to one login, not just a guessable content id."""
        key = secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            self._prune_grants(now)
            self._grants[key] = {
                "kind": "vod",
                "session": hashlib.sha256(token.encode()).hexdigest(),
                "account_id": account_id, "info": dict(info),
                "cache_key": cache_key, "channel_slug": channel_slug,
                "expires": now + max(86400, info["duration"] * 2),
            }
        return key

    def _prune_grants(self, now):
        """Caller holds the lock. Never evict an unexpired live login identity."""
        self._grants = {k: v for k, v in self._grants.items()
                        if v["expires"] > now}
        if len(self._grants) >= 4096:
            oldest_vod = next((k for k, v in self._grants.items()
                               if v["kind"] == "vod"), None)
            if oldest_vod is not None:
                self._grants.pop(oldest_vod)

    def live_grant(self, token: str, account_id: int) -> str:
        """One opaque identity per login, stable across concurrent session polls.

        This is not a bearer login credential: every use also requires its exact
        valid cookie and current channel permission. Expiry is fixed, not sliding.
        Live identities cannot be evicted by VOD traffic while still unexpired.
        """
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        with self._lock:
            for key, grant in self._grants.items():
                if (grant["kind"] == "live" and grant["expires"] > now
                        and grant["account_id"] == account_id
                        and secrets.compare_digest(grant["session"], digest)):
                    return key
            self._prune_grants(now)
            key = secrets.token_urlsafe(24)
            self._grants[key] = {
                "kind": "live", "session": digest, "account_id": account_id,
                "info": {}, "cache_key": _LIVE_CACHE_KEY, "channel_slug": None,
                "expires": now + accounts.SESSION_SECONDS,
            }
            return key

    def get_grant(self, key: str, token: str, account_id: int, *, kind="vod"):
        with self._lock:
            grant = self._grants.get(key)
            if (grant and grant["kind"] == kind and grant["expires"] > time.time()
                    and grant["account_id"] == account_id
                    and secrets.compare_digest(
                        grant["session"], hashlib.sha256(token.encode()).hexdigest())):
                return grant
        return None

    def try_acquire(self) -> bool:
        return self._sem.acquire(blocking=False)

    def release(self) -> None:
        try:
            self._sem.release()
        except ValueError:
            pass

    def register(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.add(proc)

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)

    @property
    def active(self) -> int:
        with self._lock:
            return len(self._procs)

    def kill_all(self) -> None:
        with self._lock:
            procs = list(self._procs)
            self._procs.clear()
        for proc in procs:
            kill_proc(proc)
        if procs:
            log.info("reaped %d inflight transcode(s) on shutdown", len(procs))


def lan_ip() -> str:
    """Best-effort primary LAN address (no traffic is actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _english_audio_map(path: str) -> str:
    return english_audio_map(path)


def _ffmpeg_cmd(path: str, offset: float, duration: float, transcode: bool,
                subs: bool = False, tmpdir: str | None = None,
                normalize_audio: bool = True) -> list[str]:
    # Input-seek (-ss before -i) is fast and frame-accurate enough for TV.
    pre, post = encode_chain(path, transcode, subs, tmpdir,
                             normalize_audio=normalize_audio)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *pre]
    if offset > 1:
        cmd += ["-ss", f"{offset:.3f}"]
    cmd += ["-i", path]
    if duration > 0:
        # When subs are burned we use -copyts (so libass stays in sync), which
        # makes -t measure against absolute timestamps -- use -to(end) instead.
        cmd += ["-to", f"{offset + duration:.3f}"] if pre else ["-t", f"{duration:.3f}"]
    cmd += post
    cmd += [
        "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
        "-f", "mp4", "pipe:1",
    ]
    return cmd


def _now_program(conn, slug: str):
    """Return (channel, program, offset, remaining) for the live moment.

    Advances past unplayable/missing files so the stream never starts ffmpeg
    on a dead path.
    """
    channel = next((c for c in repo.list_channels(conn) if c.slug == slug), None)
    if channel is None:
        return None, None, 0.0, 0.0
    now = time.time()
    prog = repo.program_at(conn, channel.id, now)
    if prog is not None and not prog.playable:
        prog = repo.next_playable(conn, channel.id, prog.end_ts)
    if prog is None or not prog.path or not os.path.isfile(prog.path):
        return channel, None, 0.0, 0.0
    offset = max(0.0, now - prog.start_ts) if prog.start_ts <= now else 0.0
    remaining = max(0.0, prog.end_ts - now) if prog.end_ts > now else prog.duration_sec
    return channel, prog, offset, remaining


def _prog_dict(prog) -> dict | None:
    if prog is None:
        return None
    return {
        "id": prog.id,
        "title": prog.display_title,
        "subtitle": prog.subtitle,
        "blurb": prog.blurb,
        "daypart": prog.daypart,
        "kind": prog.kind,
        "start": prog.start_ts,
        "end": prog.end_ts,
        "duration": prog.duration_sec,
        "playable": bool(getattr(prog, "playable", True)),
        "title_id": prog.title_id,
        "episode_id": prog.episode_id,
    }


def _bind_live_playlist(data: bytes, media_session: str) -> bytes:
    """Keep generated segment URLs bound to the playlist's original login."""
    lines = []
    for line in data.decode("utf-8").splitlines(keepends=True):
        uri = line.strip()
        parsed = urlparse(uri)
        if not parsed.scheme and not parsed.netloc and _SEG_RE.fullmatch(parsed.path):
            query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                     if k != "media_session"]
            query.append(("media_session", media_session))
            line = line.replace(uri, parsed._replace(query=urlencode(query)).geturl(), 1)
        lines.append(line)
    return "".join(lines).encode("utf-8")


def _make_handler(cfg: Config, state: _StreamState, hls: HlsManager,
                  vod: VodManager):
    class Handler(BaseHTTPRequestHandler):
        # HTTP/1.0 -> body is delimited by connection close, so we can stream
        # an unknown-length response without chunked encoding.
        protocol_version = "HTTP/1.0"

        def log_message(self, fmt, *args):  # route access log to our logger
            log.debug("%s %s", self.address_string(), fmt % args)

        # -- helpers -------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _read_json(self) -> dict | None:
            """Parse a JSON POST body; sends 400 and returns None on junk."""
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                self._send_json({"error": "application/json required"}, 415)
                return None
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0 or n > 1_000_000:
                self._send_json({"error": "bad body"}, 400)
                return None
            try:
                data = json.loads(self.rfile.read(n))
            except (ValueError, UnicodeDecodeError):
                self._send_json({"error": "bad json"}, 400)
                return None
            if not isinstance(data, dict):
                self._send_json({"error": "bad json"}, 400)
                return None
            return data

        def _session_token(self):
            try:
                cookies = SimpleCookie(self.headers.get("Cookie", ""))
                value = cookies.get("retro_session")
                return value.value if value else ""
            except Exception:
                return ""

        def _account(self):
            conn = connect()
            try:
                return accounts.session_account(conn, self._session_token())
            finally:
                conn.close()

        def _require_account(self, *, page=False):
            self.account = self._account()
            if self.account:
                # Another tab may have switched the shared cookie since this
                # page loaded. Do not attribute its stale progress/actions to
                # the newly authenticated viewer.
                expected = self.headers.get("X-Retro-Account")
                if expected is not None and expected != str(self.account["id"]):
                    self._send_json({"error": "profile changed; sign in again"}, 401)
                    return False
                return True
            if page:
                from .accounts_ui import render_login
                self._send(200, render_login(next_path=self.path).encode(),
                           "text/html; charset=utf-8")
            else:
                self._send_json({"error": "sign in required"}, 401)
            return False

        def _allowed_channel(self, slug):
            conn = connect()
            try:
                return accounts.channel_allowed(conn, self.account, slug)
            finally:
                conn.close()

        def _require_live_media(self, slug):
            # Native HLS/MP4 requests cannot send X-Retro-Account. A cookie alone
            # may now belong to a different tab's login, so never upgrade an old
            # URL implicitly to whichever profile currently owns that cookie.
            keys = parse_qs(urlparse(self.path).query).get("media_session", [])
            if (len(keys) != 1
                    or state.get_grant(keys[0], self._session_token(),
                                       self.account["id"], kind="live") is None
                    or not self._allowed_channel(slug)):
                self._send(404, b"gone", "text/plain")
                return False
            self.live_media_key = keys[0]
            return True

        def _cookie_json(self, token="", account=None):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "private, no-store")
            cookie = (f"retro_session={token}; Path=/; HttpOnly; SameSite=Lax; "
                      + ("Max-Age=2592000" if token else "Max-Age=0"))
            if self.headers.get("X-Forwarded-Proto") == "https":
                cookie += "; Secure"
            self.send_header("Set-Cookie", cookie)
            body = json.dumps({"ok": True, "account": account}).encode()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _login(self):
            body = self._read_json()
            if body is None:
                return
            conn = connect()
            try:
                old_token = self._session_token()
                token = accounts.authenticate(
                    conn, int(body["account_id"]), str(body.get("pin", "")),
                    setup=body.get("setup") is True,
                    client_key=self.client_address[0])
                # A switch cannot leave the browser's prior session usable.
                accounts.logout(conn, old_token)
                account = accounts.session_account(conn, token)
            finally:
                conn.close()
            self._cookie_json(token, account)

        def _logout(self):
            conn = connect()
            try:
                accounts.logout(conn, self._session_token())
            finally:
                conn.close()
            self._cookie_json()

        def _change_pin(self):
            body = self._read_json()
            if body is None:
                return
            conn = connect()
            try:
                accounts.change_pin(conn, self.account["id"],
                                    str(body.get("old_pin", "")),
                                    str(body.get("new_pin", "")))
            finally:
                conn.close()
            self._cookie_json()

        def _history(self, parsed):
            conn = connect()
            try:
                if parsed.path == "/api/history/accounts":
                    if self.account["role"] != "adult":
                        return self._send_json({"error": "adult account required"}, 403)
                    return self._send_json({"accounts": accounts.list_history_accounts(conn)})
                aid = int(parse_qs(parsed.query).get(
                    "account_id", [self.account["id"]])[0])
                if aid != self.account["id"] and self.account["role"] != "adult":
                    return self._send_json({"error": "adult account required"}, 403)
                query = parse_qs(parsed.query)
                limit = int(query.get("limit", [200])[0])
                offset = int(query.get("offset", [0])[0])
                before_id = int(query["before_id"][0]) if "before_id" in query else None
                if not 1 <= limit <= 500:
                    return self._send_json({"error": "invalid history limit"}, 400)
                rows = accounts.history(conn, aid, limit + 1, offset, before_id=before_id)
                return self._send_json({"history": rows[:limit],
                                        "has_more": len(rows) > limit,
                                        "offset": offset, "limit": limit})
            finally:
                conn.close()

        # -- routing -------------------------------------------------------
        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            subs = parse_qs(parsed.query).get("subs", ["0"])[0] == "1"
            try:
                if path == "/api/health":
                    return self._api_health()
                if path == "/api/accounts":
                    conn = connect()
                    try:
                        return self._send_json({"accounts": accounts.list_profiles(conn)})
                    finally:
                        conn.close()
                if path == "/api/session":
                    account = self._account()
                    media_session = (state.live_grant(self._session_token(), account["id"])
                                     if account else None)
                    return self._send_json({"account": account,
                                            "media_session": media_session})
                if path in ("/static/accounts.js", "/static/accounts.css"):
                    return self._account_static(path.rsplit("/", 1)[-1])
                public = ("/manifest.webmanifest", "/icon.png", "/static/hls.min.js")
                is_page = path in ("/", "/index.html", "/m", "/d", "/login", "/embed") or (
                    path.startswith("/c/") and len(path.strip("/").split("/")) == 2)
                if path not in public and not self._require_account(page=is_page):
                    return
                if path in ("/api/history", "/api/history/accounts"):
                    return self._history(parsed)
                if path == "/embed":
                    from .embed import render_embed
                    return self._send(200, render_embed(parsed.query).encode(),
                                      "text/html; charset=utf-8")
                if path == "/login":
                    return self._app()
                # Channel resources, including logos and deep links, are
                # authorized before looking up or revealing any metadata.
                slug = None
                if path.startswith("/c/"):
                    channel_parts = [p for p in path.split("/") if p]
                    slug = channel_parts[1] if len(channel_parts) >= 2 else ""
                elif path.startswith("/api/schedule/"):
                    slug = path[len("/api/schedule/"):].strip("/")
                elif path.startswith("/logo/"):
                    slug = path[len("/logo/"):].strip("/")
                if slug and not self._allowed_channel(slug):
                    return self._send(404, b"Not found", "text/plain")
                if path in ("/", "/index.html"):
                    # Phones land on ROAMER; desktops keep the HUD. /m and /d
                    # force either surface explicitly.
                    if _MOBILE_UA_RE.search(self.headers.get("User-Agent", "")):
                        return self._mobile_app()
                    return self._app()
                if path == "/m":
                    return self._mobile_app()
                if path == "/d":
                    return self._app()
                if path == "/manifest.webmanifest":
                    return self._send(200, mobile.render_manifest(),
                                      "application/manifest+json")
                if path == "/icon.png":
                    return self._icon()
                if path == "/static/hls.min.js":
                    return self._static_hls()
                if path == "/api/now":
                    return self._api_now()
                if path == "/api/grid":
                    return self._api_grid()
                if path.startswith("/api/schedule/"):
                    return self._api_schedule(path[len("/api/schedule/"):])
                if path.startswith("/api/program/"):
                    return self._api_program(path[len("/api/program/"):])
                if path.startswith("/logo/"):
                    return self._logo(path[len("/logo/"):])
                if path == "/api/health":
                    return self._api_health()
                if path == "/api/catalog":
                    return self._api_catalog()
                if path.startswith("/api/catalog/series/"):
                    return self._api_series(path[len("/api/catalog/series/"):])
                if path == "/api/queue":
                    return self._api_queue()
                if path == "/api/queue/saved":
                    return self._api_queue_saved()
                if path.startswith("/api/watch/"):
                    return self._api_watch_get(path[len("/api/watch/"):])
                parts = [p for p in path.split("/") if p]
                if len(parts) >= 2 and parts[0] == "c":
                    slug = parts[1]
                    if len(parts) == 2:
                        return self._app(slug)
                    if parts[2] == "now.json":
                        return self._now_json(slug)
                    if parts[2] == "live.mp4":
                        return self._live(slug, subs)
                    if parts[2] == "index.m3u8":
                        return self._hls_playlist(slug, subs)
                    if _SEG_RE.match(parts[2]):
                        return self._hls_segment(slug, parts[2])
                if len(parts) == 3 and parts[0] == "v":
                    return self._vod_file(parts[1], parts[2])
                self._send(404, b"Not found", "text/plain")
            except (BrokenPipeError, ConnectionResetError):
                pass
            except accounts.AccountError as exc:
                self._send_json({"error": str(exc)}, exc.status)
            except (ValueError, KeyError, TypeError) as exc:
                self._send_json({"error": "bad request"}, getattr(exc, "status", 400))
            except Exception:  # noqa: BLE001 - never let a worker thread die silently
                log.exception("request handler error for %s", self.path)

        def do_POST(self):  # noqa: N802
            path = urlparse(self.path).path
            try:
                origin = self.headers.get("Origin")
                if origin and urlparse(origin).netloc != self.headers.get("Host"):
                    return self._send_json({"error": "cross-origin request denied"}, 403)
                if path == "/api/login":
                    return self._login()
                if path == "/api/logout":
                    if self.headers.get("X-Retro-Account") is not None and not self._require_account():
                        return
                    return self._logout()
                if not self._require_account():
                    return
                if path == "/api/pin":
                    return self._change_pin()
                if path == "/api/viewing":
                    return self._api_viewing()
                if path == "/api/vod/play":
                    return self._api_vod_play()
                if path == "/api/watch":
                    return self._api_watch_set()
                if path.startswith("/api/queue/"):
                    return self._api_queue_action(
                        path[len("/api/queue/"):])
                self._send(404, b"Not found", "text/plain")
            except (BrokenPipeError, ConnectionResetError):
                pass
            except accounts.AccountError as exc:
                self._send_json({"error": str(exc)}, exc.status)
            except (ValueError, KeyError, TypeError) as exc:
                self._send_json({"error": "bad request"}, getattr(exc, "status", 400))
            except Exception:  # noqa: BLE001
                log.exception("request handler error for %s", self.path)

        def _app(self, slug: str | None = None):
            ui = cfg.ui
            page = web.render_app(slug, era=ui.era, crt=ui.crt, bw=ui.bw,
                                  hls=cfg.stream.hls)
            self._send(200, page.encode(), "text/html; charset=utf-8")

        def _mobile_app(self):
            ui = cfg.ui
            page = mobile.render_mobile(era=ui.era, crt=ui.crt, bw=ui.bw)
            self._send(200, page.encode(), "text/html; charset=utf-8")

        def _account_static(self, name):
            path = os.path.join(os.path.dirname(__file__), "static", name)
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._send(404, b"missing", "text/plain")
            self._send(200, data, "text/css" if name.endswith(".css")
                       else "application/javascript; charset=utf-8")

        def _static_hls(self):
            path = os.path.join(os.path.dirname(__file__), "static", "hls.min.js")
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._send(404, b"missing", "text/plain")
            self._send(200, data, "application/javascript; charset=utf-8")

        def _icon(self):
            try:
                with open(_ICON_PATH, "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._send(404, b"No icon", "text/plain")
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def _api_now(self):
            conn = connect()
            try:
                now = time.time()
                channels = []
                for c in access.allowed_channels(conn, self.account):
                    prog = repo.program_at(conn, c.id, now)
                    after = prog.end_ts if prog else now
                    nxt = repo.next_program(conn, c.id, after)
                    channels.append({
                        "slug": c.slug, "name": c.name, "accent": c.accent,
                        "tagline": c.tagline, "logo": bool(c.logo),
                        "category": channel_category(c.slug),
                        "now": _prog_dict(prog), "next": _prog_dict(nxt),
                    })
            finally:
                conn.close()
            self._send_json({"server_now": now, "channels": channels})

        def _logo(self, slug: str):
            slug = slug.strip("/").split("?")[0]
            if not self._allowed_channel(slug):
                return self._send(404, b"No logo", "text/plain")
            conn = connect()
            try:
                ch = next(
                    (c for c in repo.list_channels(conn) if c.slug == slug), None)
            finally:
                conn.close()
            if ch is None or not ch.logo or not os.path.isfile(ch.logo):
                return self._send(404, b"No logo", "text/plain")
            ctype = mimetypes.guess_type(ch.logo)[0] or "image/png"
            try:
                with open(ch.logo, "rb") as fh:
                    self._send(200, fh.read(), ctype)
            except OSError:
                self._send(404, b"No logo", "text/plain")

        def _api_grid(self):
            """All channels' programs over a window, for the timeline EPG."""
            conn = connect()
            try:
                now = time.time()
                origin = now - 3600          # 1h of history
                end = now + 12 * 3600        # 12h horizon
                channels = []
                for c in access.allowed_channels(conn, self.account):
                    progs = repo.programs_for(conn, c.id, origin, end)
                    channels.append({
                        "slug": c.slug, "name": c.name, "accent": c.accent,
                        "logo": bool(c.logo),
                        "programs": [_prog_dict(p) for p in progs],
                    })
            finally:
                conn.close()
            self._send_json({"server_now": now, "origin": origin, "end": end,
                             "channels": channels})

        def _api_schedule(self, slug: str):
            slug = slug.strip("/")
            if not self._allowed_channel(slug):
                return self._send(404, b"No such channel", "text/plain")
            conn = connect()
            try:
                channel = next(
                    (c for c in repo.list_channels(conn) if c.slug == slug), None)
                if channel is None:
                    return self._send(404, b"No such channel", "text/plain")
                now = time.time()
                progs = repo.programs_for(
                    conn, channel.id, now - 2 * 3600, now + 18 * 3600)
                items = [_prog_dict(p) for p in progs]
            finally:
                conn.close()
            self._send_json({
                "server_now": now, "slug": channel.slug, "name": channel.name,
                "accent": channel.accent, "tagline": channel.tagline,
                "programs": items,
            })

        def _api_program(self, raw_id: str):
            """Title/episode details for the guide detail panel."""
            try:
                pid = int(raw_id.strip("/"))
            except ValueError:
                return self._send(404, b"Bad id", "text/plain")
            conn = connect()
            try:
                prog = repo.get_program(conn, pid)
                if (prog is None or not prog.title_id
                        or not access.allowed_program(conn, self.account, prog)):
                    return self._send(404, b"Not found", "text/plain")
                details = repo.get_title_details(
                    conn, prog.title_id, prog.episode_id)
            finally:
                conn.close()
            if details is None:
                return self._send(404, b"Not found", "text/plain")
            self._send_json({
                "id": prog.id,
                "title": prog.display_title,
                "subtitle": prog.subtitle,
                "blurb": prog.blurb or details.blurb,
                "overview": details.episode_overview or details.overview,
                "cast": details.cast,
                "genres": details.genres,
                "year": details.year,
                "rating": details.rating,
                "poster": details.poster_path,
                "franchise": details.franchise,
                "tags": details.tags,
                "playable": prog.playable,
            })

        def _now_json(self, slug: str):
            if not self._allowed_channel(slug):
                return self._send(404, b"Not found", "text/plain")
            conn = connect()
            try:
                _, prog, offset, remaining = _now_program(conn, slug)
            finally:
                conn.close()
            data = {"title": "", "subtitle": "", "remaining": 0}
            if prog is not None:
                data = {
                    "title": prog.display_title,
                    "subtitle": prog.subtitle,
                    "remaining": int(remaining),
                    "offset": int(offset),
                }
            self._send_json(data)

        # -- ROAMER: health / catalog / queue / vod / watch -----------------
        def _api_health(self):
            conn = connect()
            try:
                bounds = repo.schedule_bounds(conn)
            finally:
                conn.close()
            self._send_json({
                "ok": True,
                "active_streams": state.active,
                "max_streams": state.max_streams,
                "schedule_end": bounds[1] if bounds else None,
                "server_now": time.time(),
            })

        def _api_catalog(self):
            conn = connect()
            try:
                data = access.catalog(conn, self.account)
            finally:
                conn.close()
            self._send_json(data)

        def _api_series(self, raw_id: str):
            try:
                tid = int(raw_id.strip("/"))
            except ValueError:
                return self._send(404, b"Bad id", "text/plain")
            conn = connect()
            try:
                detail = access.series_detail(conn, self.account, tid)
            finally:
                conn.close()
            if detail is None:
                return self._send(404, b"Not found", "text/plain")
            self._send_json(detail)

        @staticmethod
        def _queue_item_dict(it) -> dict:
            return {"id": it.id, "kind": it.kind, "title_id": it.title_id,
                    "season": it.season, "episode_id": it.episode_id,
                    "label": it.label}

        @staticmethod
        def _expanded_dict(qi) -> dict:
            key = (repo.episode_key(qi.episode_id) if qi.episode_id
                   else repo.film_key(qi.title_id))
            return {"key": key, "title": qi.display_title,
                    "subtitle": qi.subtitle, "duration": qi.duration_sec}

        def _api_queue(self):
            conn = connect()
            try:
                items = []
                for it in account_playlist.items(conn, self.account["id"]):
                    if not self._queue_item_allowed(conn, it):
                        continue
                    if self.account["role"] == "adult":
                        n, secs = playlist.item_stats(conn, it)
                    else:
                        detail = (access.series_detail(conn, self.account, it.title_id)
                                  if it.kind != "film" else None)
                        eps = [e for s in (detail or {}).get("seasons", [])
                               if it.kind != "season" or s["season"] == it.season
                               for e in s["episodes"]
                               if (it.kind != "episode" or e["id"] == it.episode_id)
                               and e["playable"]]
                        n, secs = len(eps), sum(e["duration"] or 0 for e in eps)
                        if it.kind == "film":
                            n, secs = playlist.item_stats(conn, it)
                    d = self._queue_item_dict(it)
                    d.update({"n_files": n, "seconds": secs})
                    items.append(d)
                expanded = [self._expanded_dict(qi)
                            for qi in self._queue_expanded(conn)]
            finally:
                conn.close()
            self._send_json({"items": items, "expanded": expanded})

        def _api_queue_saved(self):
            conn = connect()
            try:
                saved = [{"name": n, "items": c, "created_at": ts}
                         for n, c, ts in account_playlist.list_saved(
                             conn, self.account["id"])]
            finally:
                conn.close()
            self._send_json({"saved": saved})

        def _api_queue_action(self, action: str):
            body = self._read_json()
            if body is None:
                return
            action = action.strip("/")
            conn = connect()
            try:
                aid = self.account["id"]
                if action == "add":
                    from types import SimpleNamespace
                    item = SimpleNamespace(
                        kind=str(body.get("kind", "")), title_id=int(body["title_id"]),
                        season=body.get("season"), episode_id=body.get("episode_id"))
                    if not self._queue_item_allowed(conn, item):
                        return self._send_json({"error": "not found"}, 404)
                    account_playlist.add(conn, aid, item.kind, item.title_id,
                                         season=item.season, episode_id=item.episode_id)
                elif action == "remove":
                    account_playlist.remove(conn, aid, int(body["item_id"]))
                elif action == "move":
                    account_playlist.move(conn, aid, int(body["item_id"]),
                                          int(body.get("delta", 0)))
                elif action == "shuffle":
                    account_playlist.shuffle(conn, aid)
                elif action == "clear":
                    account_playlist.clear(conn, aid)
                elif action == "save":
                    account_playlist.save_as(conn, aid, str(body.get("name", "")))
                elif action == "load":
                    account_playlist.load(conn, aid, str(body.get("name", "")))
                elif action == "delete":
                    account_playlist.delete_saved(conn, aid, str(body.get("name", "")))
                elif action == "theme-random":
                    if self.account["role"] == "adult":
                        added = account_playlist.theme_random(
                            conn, aid, tag=body.get("tag"), bucket=body.get("bucket"),
                            kind=body.get("kind", "film"),
                            n=max(1, min(50, int(body.get("n", 5)))))
                    else:
                        added = self._kids_random(conn, body)
                    return self._send_json({"added": added})
                elif action == "next":
                    return self._api_queue_next(conn, body)
                else:
                    return self._send_json({"error": "unknown action"}, 404)
                conn.commit()
            except (KeyError, ValueError, TypeError) as exc:
                return self._send_json({"error": str(exc) or "bad request"},
                                       400)
            finally:
                conn.close()
            self._send_json({"ok": True})

        def _queue_item_allowed(self, conn, it):
            if it.kind == "episode":
                row = conn.execute("SELECT title_id FROM episodes WHERE id=?",
                                   (it.episode_id,)).fetchone()
                return bool(row and row["title_id"] == it.title_id and
                            access.allowed_key(conn, self.account,
                                               repo.episode_key(it.episode_id)))
            if it.kind == "film":
                return access.allowed_key(conn, self.account, repo.film_key(it.title_id))
            if it.kind not in ("series", "season"):
                return False
            detail = access.series_detail(conn, self.account, it.title_id)
            return bool(detail and any(
                s["episodes"] for s in detail["seasons"]
                if it.kind != "season" or s["season"] == it.season))

        def _queue_expanded(self, conn):
            return [qi for qi in account_playlist.expand(conn, self.account["id"])
                    if access.allowed_key(
                        conn, self.account, repo.episode_key(qi.episode_id)
                        if qi.episode_id else repo.film_key(qi.title_id))]

        def _kids_random(self, conn, body):
            import random
            catalog = access.catalog(conn, self.account)
            picks = catalog["movies"] if body.get("kind", "film") == "film" else catalog["series"]
            random.shuffle(picks)
            added = 0
            for item in picks:
                title = conn.execute("SELECT tags,bucket FROM titles WHERE id=?",
                                     (item["id"],)).fetchone()
                if body.get("bucket") and title["bucket"] != body["bucket"]:
                    continue
                if body.get("tag") and body["tag"] not in json.loads(title["tags"] or "[]"):
                    continue
                if body.get("kind", "film") == "film":
                    account_playlist.add(conn, self.account["id"], "film", item["id"])
                else:
                    detail = access.series_detail(conn, self.account, item["id"])
                    eps = [e for s in detail["seasons"] for e in s["episodes"]
                           if e["playable"]]
                    if not eps:
                        continue
                    account_playlist.add(conn, self.account["id"], "episode",
                                         item["id"], episode_id=random.choice(eps)["id"])
                added += 1
                if added >= max(1, min(50, int(body.get("n", 5)))):
                    break
            return added

        def _api_queue_next(self, conn, body: dict):
            """Server-side repeat/random advance so the logic stays in one
            place (binge.playlist.next_index)."""
            expanded = self._queue_expanded(conn)
            played = {int(i) for i in body.get("played", [])
                      if str(i).lstrip("-").isdigit()}
            idx = playlist.next_index(
                played, len(expanded),
                randomize=bool(body.get("random")),
                repeat=bool(body.get("repeat")))
            item = self._expanded_dict(expanded[idx]) if idx is not None else None
            return self._send_json({"index": idx, "item": item})

        def _api_vod_play(self):
            body = self._read_json()
            if body is None:
                return
            conn = connect()
            try:
                channel_slug = None
                if body.get("program_id") is not None:
                    prog = repo.get_program(conn, int(body["program_id"]))
                    if not access.allowed_program(conn, self.account, prog):
                        return self._send_json({"error": "not playable"}, 404)
                    channel_slug = conn.execute(
                        "SELECT slug FROM channels WHERE id=?", (prog.channel_id,)
                    ).fetchone()["slug"]
                    if prog.episode_id:
                        info = repo.episode_play_info(conn, int(prog.episode_id))
                    elif prog.title_id:
                        info = repo.film_play_info(conn, int(prog.title_id))
                    else:
                        info = None
                elif body.get("episode_id") is not None:
                    info = repo.episode_play_info(conn, int(body["episode_id"]))
                elif body.get("title_id") is not None:
                    info = repo.film_play_info(conn, int(body["title_id"]))
                else:
                    return self._send_json({"error": "program_id, episode_id or title_id "
                                            "required"}, 400)
                if info is None:
                    return self._send_json({"error": "not playable"}, 404)
                if not access.allowed_key(conn, self.account, info["key"]):
                    return self._send_json({"error": "not playable"}, 404)
                kind, _si = english_subtitle(info["path"])
                burn = bool(body.get("subs")) and kind is not None
                key = info["key"] + ("+subs" if burn else "")
                sess = vod.start(key, info["path"], info["duration"])
                if sess is None:
                    return self._send_json({"error": "server busy"}, 503)
                pos_dur = accounts.get_watch(conn, self.account["id"], info["key"])
                position = None
                if pos_dur and not repo.is_watched(*pos_dur):
                    position = pos_dur[0]
                nxt = (repo.next_episode_info(conn, info["episode_id"])
                       if info["episode_id"] else None)
                if nxt and not access.allowed_key(conn, self.account, nxt["key"]):
                    nxt = None
                grant_key = state.grant(self._session_token(), self.account["id"],
                                        info, key, channel_slug)
            finally:
                conn.close()
            self._send_json({
                "key": key,
                "url": f"/v/{grant_key}/index.m3u8",
                "status_url": f"/v/{grant_key}/status",
                "playback_id": grant_key,
                "title": info["title"], "subtitle": info["subtitle"],
                "duration": info["duration"],
                "position": position,
                # native = real iOS CC menu via WebVTT; burn = bitmap subs
                # burned into a +subs variant; none = no subtitles on file.
                "subs": "burn" if burn else ("native" if sess.has_vtt
                                             else ("bitmap" if kind == "bitmap"
                                                   else "none")),
                "next": ({"episode_id": nxt["episode_id"],
                          "title": nxt["title"], "subtitle": nxt["subtitle"]}
                         if nxt else None),
            })

        def _vod_file(self, key: str, name: str):
            grant = state.get_grant(key, self._session_token(), self.account["id"])
            if grant is None:
                return self._send(404, b"gone", "text/plain")
            conn = connect()
            try:
                if (not access.allowed_key(conn, self.account, grant["info"]["key"])
                        or (grant["channel_slug"] and not accounts.channel_allowed(
                            conn, self.account, grant["channel_slug"]))):
                    return self._send(404, b"gone", "text/plain")
            finally:
                conn.close()
            sess = vod.get(grant["cache_key"])
            if sess is None:
                return self._send(404, b"gone", "text/plain")
            if name == "index.m3u8":
                try:
                    data = (sess.dir / "index.m3u8").read_bytes()
                except OSError:
                    data = None
                ctype = "application/vnd.apple.mpegurl"
            elif name == "status":
                return self._send_json(sess.status())
            else:
                data = sess.read_file(name)
                ctype = ("application/vnd.apple.mpegurl" if name.endswith(".m3u8")
                         else "text/vtt" if name.endswith(".vtt")
                         else "video/mp2t")
            if data is None:
                return self._send(404, b"gone", "text/plain")
            if name.endswith(".ts"):
                conn = connect()
                try:
                    info = grant["info"]
                    accounts.record_history(
                        conn, self.account["id"], info["key"],
                        title=info["title"], subtitle=info["subtitle"],
                        channel_slug=grant["channel_slug"], duration=info["duration"],
                        event="media_served",
                        playback_id=self._history_id(key, info["key"]))
                finally:
                    conn.close()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def _api_watch_get(self, key: str):
            key = key.strip("/")
            if not valid_key(key):
                return self._send_json({"error": "bad key"}, 400)
            conn = connect()
            try:
                if not access.allowed_key(conn, self.account, key):
                    return self._send_json({"error": "not found"}, 404)
                pos = accounts.get_watch(conn, self.account["id"], key)
            finally:
                conn.close()
            self._send_json({"position": pos[0], "duration": pos[1]}
                            if pos else {"position": None})

        def _api_watch_set(self):
            body = self._read_json()
            if body is None:
                return
            key = str(body.get("key", ""))
            if not valid_key(key):
                return self._send_json({"error": "bad key"}, 400)
            try:
                position = float(body["position"])
                duration = float(body["duration"])
            except (KeyError, ValueError, TypeError):
                return self._send_json({"error": "position/duration required"},
                                       400)
            conn = connect()
            try:
                if not access.allowed_key(conn, self.account, key):
                    return self._send_json({"error": "not found"}, 404)
                info = access.play_info(conn, key)
                if not info:
                    return self._send_json({"error": "not found"}, 404)
                if not math.isfinite(position) or not math.isfinite(duration):
                    return self._send_json({"error": "invalid progress"}, 400)
                duration = info["duration"]
                position = max(0, min(position, duration))
                accounts.set_watch(conn, self.account["id"], key, position, duration)
                accounts.record_history(
                    conn, self.account["id"], key, title=info["title"],
                    subtitle=info["subtitle"], position=position, duration=duration,
                    event="client_progress",
                    playback_id=self._history_id(body.get("playback_id"), key))
            finally:
                conn.close()
            self._send_json({"ok": True})

        def _history_id(self, supplied, key):
            # A client cannot merge another login's observations by choosing
            # the same playback id. No raw bearer credential is persisted.
            digest = hashlib.sha256(self._session_token().encode()).hexdigest()[:20]
            suffix = str(supplied or key)[:100]
            return f"{digest}:{suffix}"

        def _api_viewing(self):
            body = self._read_json()
            if body is None:
                return
            slug = str(body.get("channel_slug", ""))
            if not self._allowed_channel(slug):
                return self._send_json({"error": "not found"}, 404)
            conn = connect()
            try:
                if body.get("program_id") is not None:
                    prog = repo.get_program(conn, int(body["program_id"]))
                    row = conn.execute("SELECT id FROM channels WHERE slug=?",
                                       (slug,)).fetchone()
                    if (not prog or not row or prog.channel_id != row["id"]
                            or not access.allowed_program(conn, self.account, prog)):
                        return self._send_json({"error": "not found"}, 404)
                else:
                    _, prog, _, _ = _now_program(conn, slug)
                if not prog:
                    return self._send_json({"error": "off air"}, 404)
                position = float(body.get("position", 0))
                if not math.isfinite(position):
                    return self._send_json({"error": "invalid progress"}, 400)
                self._observe_program(
                    conn, prog, slug, "client_progress",
                    position=max(0, min(position, prog.duration_sec)),
                    playback_id=body.get("playback_id"))
            finally:
                conn.close()
            self._send_json({"ok": True})

        def _observe_program(self, conn, prog, slug, event, position=0, playback_id=None):
            key = (repo.episode_key(prog.episode_id) if prog.episode_id
                   else repo.film_key(prog.title_id))
            media_key = getattr(self, "live_media_key", None)
            default_playback = f"{media_key}:{prog.id}" if media_key else f"{slug}:{prog.id}"
            accounts.record_history(
                conn, self.account["id"], key, title=prog.display_title,
                subtitle=prog.subtitle or "", channel_slug=slug,
                position=position, duration=prog.duration_sec, event=event,
                playback_id=self._history_id(playback_id, default_playback))

        def _hls_playlist(self, slug: str, subs: bool = False):
            if not self._require_live_media(slug):
                return
            data = hls.playlist(slug, subs)
            if data is None:
                self.send_response(503)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Retry-After", "3")
                self.send_header("Content-Length", "9")
                self.end_headers()
                try:
                    self.wfile.write(b"not ready")
                except OSError:
                    pass
                return
            data = _bind_live_playlist(data, self.live_media_key)
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def _hls_segment(self, slug: str, name: str):
            if not self._require_live_media(slug):
                return
            data, prog = hls.segment_with_program(slug, name)
            if data is None:
                return self._send(404, b"gone", "text/plain")
            conn = connect()
            try:
                if prog:
                    self._observe_program(conn, prog, slug, "media_served")
            finally:
                conn.close()
            self._send(200, data, "video/mp2t")

        def _live(self, slug: str, subs: bool = False):
            if not self._require_live_media(slug):
                return
            conn = connect()
            try:
                _, prog, offset, remaining = _now_program(conn, slug)
            finally:
                conn.close()
            if prog is None or not prog.path:
                # Nothing on now: short response, the page retries shortly.
                return self._send(503, b"Off air", "text/plain")

            client = self.address_string()
            # Cap concurrent transcodes so a misbehaving/looping client (e.g.
            # iOS retrying an unsupported stream) can't overrun the host.
            if not state.try_acquire():
                log.warning("stream busy (%d/%d) - rejecting %s for %s",
                            state.active, state.max_streams, client, slug)
                self.send_response(503)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Retry-After", "3")
                self.send_header("Content-Length", "11")
                self.end_headers()
                try:
                    self.wfile.write(b"server busy")
                except OSError:
                    pass
                return

            # Subtitles are burned in, which needs a scratch dir (for a clean
            # symlink so libass never has to escape the real path).
            subdir = tempfile.mkdtemp(prefix="rg-sub-") if subs else None
            cmd = _ffmpeg_cmd(prog.path, offset, remaining,
                              cfg.stream.transcode, subs=subs, tmpdir=subdir,
                              normalize_audio=cfg.stream.normalize_audio)
            # start_new_session => its own process group, so _kill_proc can take
            # down ffmpeg and any helper it spawned in one shot (no orphans).
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0, start_new_session=True)
            state.register(proc)
            log.info("stream start client=%s ch=%s pid=%s offset=%ds \"%s\" (%d/%d active)",
                     client, slug, proc.pid, int(offset), prog.display_title,
                     state.active, state.max_streams)
            # A stalled/half-open client must not pin this thread + ffmpeg
            # forever; a blocked write will raise after the timeout.
            try:
                self.connection.settimeout(_WRITE_TIMEOUT_SEC)
            except OSError:
                pass

            sent = 0
            t0 = time.monotonic()
            last_check = 0
            try:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Cache-Control", "no-cache, no-store")
                self.end_headers()
                while True:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    if time.monotonic() - last_check > 2:
                        # Continuous MP4 has no next segment request on which
                        # to enforce disable/logout or permission changes.
                        current = self._account()
                        if (not current or not self._allowed_channel(slug)
                                or state.get_grant(
                                    self.live_media_key, self._session_token(),
                                    self.account["id"], kind="live") is None):
                            break
                        conn = connect()
                        try:
                            self._observe_program(
                                conn, prog, slug, "media_served",
                                position=min(prog.duration_sec, offset +
                                             time.monotonic() - t0))
                        finally:
                            conn.close()
                        last_check = time.monotonic()
                    self.wfile.write(chunk)
                    sent += len(chunk)
            except (BrokenPipeError, ConnectionResetError, socket.timeout):
                pass  # viewer left / changed channel / went to sleep
            except OSError as exc:
                log.debug("stream write error client=%s ch=%s: %s", client, slug, exc)
            finally:
                rc = proc.poll()
                kill_proc(proc)
                try:
                    proc.stdout.close()
                except OSError:
                    pass
                state.unregister(proc)
                state.release()
                if subdir:
                    shutil.rmtree(subdir, ignore_errors=True)
                log.info("stream end   client=%s ch=%s pid=%s sent=%.1fMB %.0fs rc=%s (%d active)",
                         client, slug, proc.pid, sent / 1e6,
                         time.monotonic() - t0, rc, state.active)

    return Handler


class StreamServer:
    """Run the LAN stream server in a background daemon thread."""

    def __init__(self, cfg: Config, port: int | None = None):
        self.cfg = cfg
        self.port = port or cfg.stream.port
        self.bind = cfg.stream.bind
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._state = _StreamState(cfg.stream.max_streams)
        self._hls = HlsManager(cfg, self._state)
        self._vod = VodManager(cfg, self._state)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def active_streams(self) -> int:
        return self._state.active

    def url(self) -> str:
        return f"http://{lan_ip()}:{self.port}/"

    def start(self) -> str:
        if self.running:
            return self.url()
        handler = _make_handler(self.cfg, self._state, self._hls, self._vod)
        self._httpd = ThreadingHTTPServer((self.bind, self.port), handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="retroguide-stream", daemon=True)
        self._thread.start()
        url = self.url()
        log.info("stream server up on %s:%s (%s) max_streams=%d transcode=%s",
                 self.bind, self.port, url, self.cfg.stream.max_streams,
                 self.cfg.stream.transcode)
        return url

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        # Tear down HLS + VOD sessions, then reap any inflight transcodes.
        self._hls.stop_all()
        self._vod.stop_all()
        self._state.kill_all()
        self._thread = None
        log.info("stream server stopped")
