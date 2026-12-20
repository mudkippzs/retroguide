"""Live media URLs keep the login that created them across shared-cookie changes."""
from concurrent.futures import ThreadPoolExecutor
import itertools
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from tvguide import accounts, repo
from tvguide.db import connect
from tvguide.stream import server as srv
from test_account_api import Client, denied, household  # noqa: F401 - shared isolated fixtures
from test_stream_api import api  # noqa: F401 - dependency of household


@pytest.fixture
def live(household, monkeypatch):  # noqa: F811
    h = household
    conn = connect(h.db)
    programs = {slug: repo.get_program(conn, pid)
                for slug, pid in zip(("kids", "adult"), h.programs)}
    conn.close()
    calls = []
    playlist = (
        b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
        b"#EXTINF:4,\nseg_00001.ts\n"
        b"#EXTINF:4,\nseg_00002.ts?existing=value\n"
    )

    def fake_playlist(manager, slug, subs=False):
        calls.append(("playlist", slug, subs))
        return playlist

    def fake_segment(manager, slug, name):
        calls.append(("segment", slug, name))
        return b"encoded-media", programs[slug]

    monkeypatch.setattr(srv.HlsManager, "playlist", fake_playlist)
    monkeypatch.setattr(srv.HlsManager, "segment_with_program", fake_segment)
    return SimpleNamespace(h=h, programs=programs, calls=calls, playlist=playlist)


def _session(client):
    result = client.request("/api/session")
    assert result["account"]
    assert isinstance(result["media_session"], str) and len(result["media_session"]) == 32
    return result["media_session"]


def _url(key, resource="index.m3u8", slug="kids"):
    return f"/c/{slug}/{resource}?" + urlencode({"media_session": key})


def _history(h, account_id):
    return h.adult.request(f"/api/history?account_id={account_id}")["history"]


def test_session_poll_returns_stable_login_bound_media_identity(live):
    h = live.h
    key = _session(h.kid)
    assert {_session(h.kid) for _ in range(5)} == {key}
    assert _session(h.other) != key
    assert _session(h.adult) not in (key, _session(h.other))
    anonymous = Client(h.base)
    assert anonymous.request("/api/session") == {"account": None, "media_session": None}


def test_concurrent_initial_session_polls_share_one_identity(live):
    h = live.h
    # This account has logged in but has never requested /api/session.
    cookie = next(c for c in h.kid.jar if c.name == "retro_session")

    def poll(_):
        client = Client(h.base)
        client.jar.set_cookie(cookie)
        return _session(client)

    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = list(pool.map(poll, range(16)))
    assert len(set(keys)) == 1
    assert _session(h.kid) == keys[0]


@pytest.mark.parametrize("resource", ["live.mp4", "index.m3u8", "seg_00001.ts"])
def test_cookie_only_unknown_and_duplicate_live_identities_fail_closed(live, resource):
    h = live.h
    denied(h.kid, f"/c/kids/{resource}")
    denied(h.kid, _url("unknown", resource))
    key = _session(h.kid)
    denied(h.kid, _url(key, resource) + "&media_session=" + key)
    denied(h.kid, _url("", resource))
    assert not live.calls
    assert _history(h, h.kid_id) == []


@pytest.mark.parametrize("resource", ["live.mp4", "index.m3u8", "seg_00001.ts"])
def test_old_live_url_denied_after_cookie_switch_without_new_account_history(live, resource):
    h = live.h
    old_key = _session(h.kid)
    old_url = _url(old_key, resource)
    # The same browser now carries another profile's login cookie.
    h.kid.login(h.other_id, setup=False)
    denied(h.kid, old_url)
    new_key = _session(h.kid)
    assert new_key != old_key
    assert not live.calls
    assert _history(h, h.other_id) == []
    assert h.kid.request(_url(new_key, "seg_00001.ts"), raw=True) == b"encoded-media"
    assert len(_history(h, h.other_id)) == 1
    assert _history(h, h.kid_id) == []


@pytest.mark.parametrize("resource", ["live.mp4", "index.m3u8", "seg_00001.ts"])
def test_old_live_url_denied_for_new_login_to_same_account(live, resource):
    h = live.h
    old_key = _session(h.kid)
    h.kid.login(h.kid_id, setup=False)
    denied(h.kid, _url(old_key, resource))
    new_key = _session(h.kid)
    assert new_key != old_key
    assert h.kid.request(_url(new_key, "seg_00001.ts"), raw=True) == b"encoded-media"


def test_live_grant_is_not_shared_by_separate_logins_to_same_account(live):
    h = live.h
    first_key = _session(h.kid)
    second = Client(h.base)
    second.login(h.kid_id, setup=False)
    second_key = _session(second)
    assert first_key != second_key
    denied(second, _url(first_key, "seg_00001.ts"))
    denied(h.kid, _url(second_key, "seg_00001.ts"))
    assert h.kid.request(_url(first_key, "seg_00001.ts"), raw=True) == b"encoded-media"
    assert second.request(_url(second_key, "seg_00001.ts"), raw=True) == b"encoded-media"


@pytest.mark.parametrize("resource", ["live.mp4", "index.m3u8", "seg_00001.ts"])
def test_live_identity_does_not_authorize_restricted_channels(live, resource):
    h = live.h
    kid_key = _session(h.kid)
    denied(h.kid, _url(kid_key, resource, slug="adult"))
    denied(h.kid, _url(_session(h.adult), resource))
    assert not live.calls
    assert _history(h, h.kid_id) == []


@pytest.mark.parametrize("revoke", ["designation", "disable", "archive", "pin", "reset", "logout"])
def test_live_access_rechecks_channel_and_login_revocation(live, revoke):
    h = live.h
    key = _session(h.kid)
    url = _url(key, "seg_00001.ts")
    assert h.kid.request(url, raw=True) == b"encoded-media"
    before = len(_history(h, h.kid_id))
    conn = connect(h.db)
    try:
        if revoke == "designation":
            accounts.set_kids_channel(conn, "kids", False)
        elif revoke == "disable":
            accounts.set_enabled(conn, h.kid_id, False)
        elif revoke == "archive":
            accounts.archive_account(conn, h.kid_id)
        elif revoke == "pin":
            accounts.change_pin(conn, h.kid_id, "2468", "8642")
        elif revoke == "reset":
            accounts.reset_pin(conn, h.kid_id)
        else:
            h.kid.request("/api/logout", {})
    finally:
        conn.close()
    denied(h.kid, url, code=404 if revoke == "designation" else 401)
    assert len(_history(h, h.kid_id)) == before


def test_playlist_propagates_original_identity_and_preserves_existing_query(live):
    h = live.h
    key = _session(h.kid)
    playlist = h.kid.request(_url(key), raw=True).decode()
    segments = [line for line in playlist.splitlines() if line and not line.startswith("#")]
    assert len(segments) == 2
    for segment in segments:
        assert parse_qs(urlparse(segment).query)["media_session"] == [key]
        assert h.kid.request("/c/kids/" + segment, raw=True) == b"encoded-media"
    assert parse_qs(urlparse(segments[1]).query)["existing"] == ["value"]
    assert "#EXT-X-TARGETDURATION:4" in playlist
    assert len(_history(h, h.kid_id)) == 1


def test_vod_and_live_grant_types_cannot_be_substituted(live):
    h = live.h
    live_key = _session(h.kid)
    vod = h.kid.request("/api/vod/play", {"program_id": h.programs[0]})
    for resource in ("live.mp4", "index.m3u8", "seg_00001.ts"):
        denied(h.kid, _url(vod["playback_id"], resource))
    for resource in ("index.m3u8", "status", "seg_00001.ts"):
        denied(h.kid, f"/v/{live_key}/{resource}")
    assert h.kid.request(vod["url"], raw=True).startswith(b"#EXTM3U")
    assert h.kid.request(_url(live_key, "seg_00001.ts"), raw=True) == b"encoded-media"


def test_actual_cached_program_snapshot_not_reused_schedule_row_controls_history(live):
    h = live.h
    key = _session(h.kid)
    snapshot = live.programs["kids"]
    conn = connect(h.db)
    # Reuse the slot id for another catalog episode while an old encoder's
    # buffered segment remains available. Its snapshot, not this row, is truth.
    conn.execute(
        "UPDATE programs SET display_title='Replacement B',episode_id=? WHERE id=?",
        (h.episodes[1], h.programs[0]))
    conn.close()
    assert h.kid.request(_url(key, "seg_00001.ts"), raw=True) == b"encoded-media"
    rows = _history(h, h.kid_id)
    assert len(rows) == 1
    assert rows[0]["title"] == snapshot.display_title == "Allowed episode"
    assert rows[0]["key"] == f"ep:{h.episodes[0]}"
    assert rows[0]["channel_slug"] == "kids"
    assert rows[0]["playback_id"].endswith(f":{key}:{snapshot.id}")


def test_live_media_and_client_progress_share_playback_history_identity(live):
    h = live.h
    key = _session(h.kid)
    assert h.kid.request(_url(key, "seg_00001.ts"), raw=True) == b"encoded-media"
    h.kid.request("/api/viewing", {
        "channel_slug": "kids", "program_id": h.programs[0], "position": 42,
        "playback_id": f"{key}:{h.programs[0]}",
    })
    assert h.kid.request(_url(key, "seg_00001.ts"), raw=True) == b"encoded-media"
    rows = _history(h, h.kid_id)
    assert len(rows) == 1 and rows[0]["position"] == 42


def test_live_identity_fixed_expiry_and_vod_capacity_do_not_rotate_active_identity(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(srv, "time", SimpleNamespace(time=lambda: now[0]))
    state = srv._StreamState(1)
    key = state.live_grant("login", 1)
    expires = state.get_grant(key, "login", 1, kind="live")["expires"]
    now[0] += 10
    assert state.live_grant("login", 1) == key
    assert state.get_grant(key, "login", 1, kind="live")["expires"] == expires
    for i in range(4100):
        state.grant("login", 1, {"duration": 100}, f"ep:{i}")
    assert state.live_grant("login", 1) == key
    assert state.get_grant(key, "login", 1) is None
    now[0] = expires
    assert state.get_grant(key, "login", 1, kind="live") is None
    assert state.live_grant("login", 1) != key


@pytest.fixture
def mp4(live, monkeypatch):
    """Finite fake encoder, with a hook before its second chunk is read."""
    events = SimpleNamespace(before_second=lambda: None, spawned=0, killed=0)

    class Output:
        def __init__(self):
            self.reads = 0

        def read(self, n):
            self.reads += 1
            if self.reads == 1:
                return b"first-chunk"
            if self.reads == 2:
                events.before_second()
                return b"second-chunk"
            return b""

        def close(self):
            pass

    class Process:
        pid = 12345

        def __init__(self, *args, **kwargs):
            events.spawned += 1
            self.stdout = Output()

        def poll(self):
            return 0

    def kill(proc):
        events.killed += 1

    clock = itertools.count(100.0, 3.0)
    monkeypatch.setattr(srv, "subprocess", SimpleNamespace(Popen=Process, PIPE=-1, DEVNULL=-3))
    monkeypatch.setattr(srv, "_ffmpeg_cmd", lambda *args, **kwargs: ["fake-encoder"])
    monkeypatch.setattr(srv, "kill_proc", kill)
    monkeypatch.setattr(srv, "time", SimpleNamespace(time=time.time, monotonic=lambda: next(clock)))
    return events


def test_current_mp4_requires_identity_and_streams_normally(live, mp4):
    h = live.h
    key = _session(h.kid)
    denied(h.kid, "/c/kids/live.mp4")
    assert mp4.spawned == 0
    assert h.kid.request(_url(key, "live.mp4"), raw=True) == b"first-chunksecond-chunk"
    assert mp4.spawned == mp4.killed == 1
    assert len(_history(h, h.kid_id)) == 1
    assert h.adult.request("/api/health")["active_streams"] == 0


@pytest.mark.parametrize("revoke", ["switch", "same-account-login", "disable", "pin", "designation"])
def test_continuous_mp4_stops_on_captured_login_or_channel_revocation(live, mp4, revoke):
    h = live.h
    key = _session(h.kid)

    def before_second():
        if revoke in ("switch", "same-account-login"):
            h.kid.login(h.other_id if revoke == "switch" else h.kid_id, setup=False)
            return
        conn = connect(h.db)
        try:
            if revoke == "disable":
                accounts.set_enabled(conn, h.kid_id, False)
            elif revoke == "pin":
                accounts.change_pin(conn, h.kid_id, "2468", "8642")
            else:
                accounts.set_kids_channel(conn, "kids", False)
        finally:
            conn.close()

    mp4.before_second = before_second
    assert h.kid.request(_url(key, "live.mp4"), raw=True) == b"first-chunk"
    assert mp4.spawned == mp4.killed == 1
    assert _history(h, h.other_id) == []
    assert h.adult.request("/api/health")["active_streams"] == 0
