"""Transport-level isolation tests: no browser preference is an ACL."""
from __future__ import annotations

import http.cookiejar
import json
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from tvguide import accounts
from tvguide.db import connect
from tvguide.stream import server as srv
from helpers import add_movie, add_series
from test_stream_api import api  # noqa: F401 - shared isolated HTTP-server fixture


class Client:
    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def request(self, path, body=None, *, origin=None, raw=False, account_id=None):
        headers = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if origin:
            headers["Origin"] = origin
        if account_id is not None:
            headers["X-Retro-Account"] = str(account_id)
        req = urllib.request.Request(
            self.base + path, headers=headers,
            data=json.dumps(body).encode() if body is not None else None)
        with self.opener.open(req, timeout=10) as response:
            data = response.read()
            return data if raw else json.loads(data)

    def login(self, aid, *, setup=True, pin="2468"):
        return self.request("/api/login", {
            "account_id": aid, "pin": pin, "setup": setup})


def denied(client, path, body=None, code=404, **kwargs):
    with pytest.raises(urllib.error.HTTPError) as exc:
        client.request(path, body, **kwargs)
    assert exc.value.code == code


@pytest.fixture
def household(api, media_root, monkeypatch, tmp_path):  # noqa: F811
    base, db = api
    conn = connect(db)
    adult_id = accounts.create_account(conn, "Adult", role="adult", avatar="🦉")
    kid_id = accounts.create_account(conn, "Kid", role="kid", avatar="🐱")
    other_id = accounts.create_account(conn, "Other kid", role="kid", avatar="🐼")
    series = add_series(conn, media_root, "Mixed Series", "animation", 2)
    movie = add_movie(conn, media_root, "Adult Film")
    eps = list(conn.execute("SELECT id,file_id FROM episodes WHERE title_id=? ORDER BY id",
                            (series,)))
    kids = conn.execute(
        "INSERT INTO channels(slug,name,position) VALUES('kids','Kids',1)").lastrowid
    adult = conn.execute(
        "INSERT INTO channels(slug,name,position) VALUES('adult','Adults',2)").lastrowid
    accounts.set_kids_channel(conn, "kids", True)
    now = time.time()
    programs = []
    for channel, ep, title, name in (
            (kids, eps[0], series, "Allowed episode"),
            (adult, eps[1], series, "Restricted episode")):
        programs.append(conn.execute(
            "INSERT INTO programs(channel_id,start_ts,end_ts,duration_sec,"
            "title_id,episode_id,file_id,kind,display_title,subtitle,daypart) "
            "VALUES(?,?,?,?,?,?,?,'episode',?,'S01','test')",
            (channel, now - 60, now + 1260, 1320, title, ep["id"], ep["file_id"], name)
        ).lastrowid)
    conn.close()
    clients = [Client(base) for _ in range(3)]
    for client, aid in zip(clients, (adult_id, kid_id, other_id)):
        client.login(aid)

    # Do not spawn ffmpeg: exercise authorization and relative media routes
    # using the same manager interface as production.
    cache = tmp_path / "fake-cache"
    cache.mkdir()
    (cache / "index.m3u8").write_bytes(b"#EXTM3U\nv.m3u8\n")
    (cache / "seg_00001.ts").write_bytes(b"media")
    session = SimpleNamespace(
        dir=cache, has_vtt=False, status=lambda: {"alive": True},
        read_file=lambda name: b"media" if name == "seg_00001.ts" else None)
    monkeypatch.setattr(srv.VodManager, "start", lambda *a, **k: session)
    monkeypatch.setattr(srv.VodManager, "get", lambda *a, **k: session)
    monkeypatch.setattr(srv, "english_subtitle", lambda path: (None, None))
    return SimpleNamespace(
        base=base, db=db, adult=clients[0], kid=clients[1], other=clients[2],
        adult_id=adult_id, kid_id=kid_id, other_id=other_id,
        series=series, movie=movie, episodes=[e["id"] for e in eps], programs=programs)


def test_anonymous_login_gate(household):
    h = household
    anon = Client(h.base)
    assert b"pin" in anon.request("/", raw=True).lower()
    profiles = anon.request("/api/accounts")["accounts"]
    assert any(p["id"] == h.kid_id for p in profiles)
    assert all("pin_hash" not in p for p in profiles)
    for path in ("/api/now", "/api/grid", "/api/catalog", "/api/queue",
                 "/api/history", "/api/watch/ep:1", "/c/kids/live.mp4",
                 "/c/kids/index.m3u8", "/c/kids/seg_00001.ts",
                 "/v/ep:1/index.m3u8"):
        denied(anon, path, code=401)


def test_kids_channels_invisible_in_all_metadata(household):
    h = household
    assert [c["slug"] for c in h.kid.request("/api/now")["channels"]] == ["kids"]
    assert [c["slug"] for c in h.kid.request("/api/grid")["channels"]] == ["kids"]
    assert {c["slug"] for c in h.adult.request("/api/now")["channels"]} == {"kids", "adult"}
    for path in ("/api/schedule/adult", "/api/schedule/adult/",
                 "/api/schedule/adult//", "/c/adult/now.json", "/c/adult",
                 "/c//adult/now.json", "/c//adult/live.mp4",
                 "/c//adult/index.m3u8", "/c//adult/seg_00001.ts",
                 "/logo/adult", "/logo/adult/", "/c/adult/live.mp4", "/c/adult/index.m3u8",
                 "/c/adult/seg_00001.ts", f"/api/program/{h.programs[1]}"):
        denied(h.kid, path)
    assert h.kid.request(f"/api/program/{h.programs[0]}")["title"] == "Allowed episode"


def test_kids_catalog_vod_and_queue_cannot_leak_other_episodes(household):
    h = household
    catalog = h.kid.request("/api/catalog")
    assert not catalog["movies"]
    assert catalog["series"][0]["n_episodes"] == 1
    detail = h.kid.request(f"/api/catalog/series/{h.series}")
    assert [e["id"] for s in detail["seasons"] for e in s["episodes"]] == h.episodes[:1]
    denied(h.kid, "/api/vod/play", {"episode_id": h.episodes[1]})
    denied(h.kid, "/api/vod/play", {"program_id": h.programs[1]})
    denied(h.kid, "/api/vod/play", {"title_id": h.movie})
    denied(h.kid, "/api/queue/add", {"kind": "film", "title_id": h.movie})
    h.kid.request("/api/queue/add", {"kind": "series", "title_id": h.series})
    queue = h.kid.request("/api/queue")
    assert [x["key"] for x in queue["expanded"]] == [f"ep:{h.episodes[0]}"]
    assert queue["items"][0]["n_files"] == 1
    assert h.other.request("/api/queue")["items"] == []


def test_vod_grant_is_bound_to_login_and_rechecked(household):
    h = household
    vod = h.kid.request("/api/vod/play", {"program_id": h.programs[0]})
    url = vod["url"]
    assert h.kid.request(url, raw=True).startswith(b"#EXTM3U")
    denied(h.other, url)
    denied(h.adult, url)
    denied(h.kid, f"/v/ep:{h.episodes[0]}/index.m3u8")
    assert h.kid.request(url.replace("index.m3u8", "seg_00001.ts"), raw=True) == b"media"
    conn = connect(h.db)
    accounts.set_kids_channel(conn, "kids", False)
    conn.close()
    denied(h.kid, url)
    assert not h.kid.request("/api/now")["channels"]


def test_vod_delivery_and_progress_share_one_history_observation(household):
    h = household
    vod = h.kid.request("/api/vod/play", {"program_id": h.programs[0]})
    segment = vod["url"].replace("index.m3u8", "seg_00001.ts")
    h.kid.request(segment, raw=True)
    key = f"ep:{h.episodes[0]}"
    h.kid.request("/api/watch", {
        "key": key, "position": 123, "duration": vod["duration"],
        "playback_id": vod["playback_id"]})
    h.kid.request(segment, raw=True)
    rows = h.adult.request(f"/api/history?account_id={h.kid_id}")["history"]
    assert len(rows) == 1
    assert rows[0]["key"] == key and rows[0]["position"] == 123
    assert rows[0]["event"] == "media_served"
    assert h.kid.request("/api/watch/" + key)["position"] == 123


def test_progress_is_account_scoped_and_history_is_adult_reviewable(household):
    h = household
    key = f"ep:{h.episodes[0]}"
    h.kid.request("/api/watch", {"key": key, "position": 42, "duration": 1320})
    assert h.kid.request("/api/watch/" + key)["position"] == 42
    assert h.other.request("/api/watch/" + key)["position"] is None
    detail = h.other.request(f"/api/catalog/series/{h.series}")
    assert detail["seasons"][0]["episodes"][0]["position"] is None
    rows = h.adult.request(f"/api/history?account_id={h.kid_id}")["history"]
    assert rows and rows[0]["key"] == key
    assert rows[0]["title"] == "Mixed Series"
    denied(h.kid, f"/api/history?account_id={h.other_id}", code=403)
    denied(h.kid, "/api/history/accounts", code=403)
    assert h.adult.request("/api/history/accounts")["accounts"]
    denied(h.kid, "/api/watch", {"key": f"ep:{h.episodes[1]}",
                               "position": 1, "duration": 1320})
    denied(h.kid, "/api/watch", {"key": key, "position": float("nan"),
                               "duration": 1320}, code=400)


def test_no_viewer_account_can_administer_and_csrf_is_denied(household):
    h = household
    for client in (h.adult, h.kid):
        for path in ("/api/accounts/create", "/api/accounts/delete",
                     "/api/accounts/enable", "/api/kids-channels"):
            denied(client, path, {"role": "adult", "enabled": True})
    denied(h.adult, "/api/queue/clear", {}, origin="https://attacker.invalid", code=403)


def test_logout_and_pin_change_revoke_login(household):
    h = household
    h.kid.request("/api/logout", {})
    denied(h.kid, "/api/now", code=401)
    h.kid.login(h.kid_id, setup=False)
    second_login = Client(h.base)
    second_login.login(h.kid_id, setup=False)
    h.kid.request("/api/pin", {"old_pin": "2468", "new_pin": "8642"})
    denied(second_login, "/api/now", code=401)
    denied(h.kid, "/api/now", code=401)
    h.kid.login(h.kid_id, setup=False, pin="8642")
    assert h.kid.request("/api/session")["account"]["id"] == h.kid_id


def test_live_progress_uses_server_metadata_and_checks_program_channel(household):
    h = household
    h.kid.request("/api/viewing", {
        "channel_slug": "kids", "program_id": h.programs[0], "position": 120,
        "title": "UNTRUSTED TITLE", "account_id": h.other_id})
    rows = h.adult.request(f"/api/history?account_id={h.kid_id}")["history"]
    assert rows[0]["title"] == "Allowed episode"
    assert not h.other.request("/api/history")["history"]
    denied(h.kid, "/api/viewing", {
        "channel_slug": "kids", "program_id": h.programs[1], "position": 120})


def test_stale_tab_cannot_attribute_progress_to_new_cookie_account(household):
    h = household
    denied(h.other, "/api/watch", {
        "key": f"ep:{h.episodes[0]}", "position": 42, "duration": 1320},
        account_id=h.kid_id, code=401)
    assert not h.other.request("/api/history")["history"]


def test_stale_tab_logout_does_not_revoke_new_cookie_account(household):
    h = household
    denied(h.other, "/api/logout", {}, account_id=h.kid_id, code=401)
    assert h.other.request("/api/session")["account"]["id"] == h.other_id
    h.other.request("/api/logout", {}, account_id=h.other_id)
    assert h.other.request("/api/session")["account"] is None


def test_archive_revokes_access_but_adults_can_review_preserved_text(household):
    h = household
    h.kid.request("/api/viewing", {
        "channel_slug": "kids", "program_id": h.programs[0], "position": 60})
    conn = connect(h.db)
    before = conn.execute("SELECT COUNT(*) FROM programs").fetchone()[0]
    accounts.archive_account(conn, h.kid_id)
    assert conn.execute("SELECT COUNT(*) FROM programs").fetchone()[0] == before
    conn.close()
    denied(h.kid, "/api/now", code=401)
    assert h.kid.request("/api/session")["account"] is None
    assert all(p["id"] != h.kid_id for p in h.kid.request("/api/accounts")["accounts"])
    archived = next(p for p in h.adult.request("/api/history/accounts")["accounts"]
                    if p["id"] == h.kid_id)
    assert archived["archived_at"] and not archived["enabled"]
    assert h.adult.request(f"/api/history?account_id={h.kid_id}")["history"]


def test_disable_then_enable_does_not_restore_revoked_cookie(household):
    h = household
    conn = connect(h.db)
    accounts.set_enabled(conn, h.kid_id, False)
    accounts.set_enabled(conn, h.kid_id, True)
    conn.close()
    denied(h.kid, "/api/catalog", code=401)
    h.kid.login(h.kid_id, setup=False)
    assert h.kid.request("/api/now")["channels"]


def test_embed_preserves_intent_through_login_and_reuses_authenticated_player(household):
    h = household
    anon = Client(h.base)
    page = anon.request("/embed?q=Adult+Film&binge=1", raw=True).decode()
    assert 'data-next="/embed?q=Adult+Film&amp;binge=1"' in page
    assert "RETROGUIDE_EMBED_BOOT" not in page
    page = h.kid.request("/embed?q=Adult+Film&binge=1", raw=True).decode()
    assert "RETROGUIDE_EMBED_BOOT" in page
    assert "(async function init(){" not in page
    assert h.kid.request("/api/catalog")["movies"] == []


def test_adult_can_page_through_all_retained_history_while_new_activity_arrives(household):
    h = household
    for i in range(3):
        h.kid.request("/api/viewing", {
            "channel_slug": "kids", "program_id": h.programs[0],
            "position": i + 1, "playback_id": f"view-{i}"})
    path = f"/api/history?account_id={h.kid_id}&limit=2"
    first = h.adult.request(path)
    assert first["has_more"] and len(first["history"]) == 2
    cursor = first["history"][-1]["id"]
    h.kid.request("/api/viewing", {
        "channel_slug": "kids", "program_id": h.programs[0],
        "position": 10, "playback_id": "new-during-review"})
    second = h.adult.request(path + f"&before_id={cursor}")
    assert len(second["history"]) == 1 and not second["has_more"]
    assert second["history"][0]["id"] < cursor
    denied(h.other, path + f"&before_id={cursor}", code=403)
    denied(h.adult, path + "&offset=-1", code=400)
    denied(h.adult, f"/api/history?account_id={h.kid_id}&limit=1001", code=400)
    denied(h.adult, path + "&before_id=0", code=400)
