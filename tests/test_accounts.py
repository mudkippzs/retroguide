"""Account isolation, credential lifecycle and additive migration contracts."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from tvguide import accounts as a
from tvguide import cli
from tvguide.db import SCHEMA, init_db


@pytest.fixture
def adb(tmp_path):
    conn = _open(tmp_path / "accounts.db")
    init_db(conn)
    yield conn
    conn.close()


def _open(path):
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _login(conn, name="Adult", role="adult", pin="7392"):
    account_id = a.create_account(conn, name, role)
    return account_id, a.authenticate(conn, account_id, pin, setup=True)


def _error(status, function, *args, **kwargs):
    with pytest.raises(a.AccountError) as caught:
        function(*args, **kwargs)
    assert caught.value.status == status
    return str(caught.value)


def test_additive_idempotent_migration_preserves_legacy_and_schedule(tmp_path):
    conn = _open(tmp_path / "legacy.db")
    conn.executescript(SCHEMA.split("-- RETROGUIDE profiles")[0])
    conn.execute("INSERT INTO watch_positions VALUES('ep:17',42,600,1)")
    conn.execute("INSERT INTO channels(id,slug,name) VALUES(7,'toonworld','Toon World')")
    conn.execute(
        "INSERT INTO programs(id,channel_id,start_ts,end_ts,duration_sec,display_title) "
        "VALUES(3,7,10,610,600,'Legacy schedule')"
    )
    conn.execute("INSERT INTO meta VALUES('migrate_enrich_state_v1','1')")
    before = dict(conn.execute("SELECT * FROM programs").fetchone())
    init_db(conn)
    account_id = a.create_account(conn, "New profile")
    init_db(conn)
    init_db(conn)
    assert a.get_watch(conn, account_id, "ep:17") is None
    assert tuple(conn.execute("SELECT * FROM watch_positions").fetchone()) == (
        "ep:17", 42, 600, 1
    )
    assert dict(conn.execute("SELECT * FROM programs").fetchone()) == before
    assert a.list_kids_channels(conn) == []
    assert len(a.list_profiles(conn)) == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_profiles_are_public_active_only_and_no_implicit_account(adb):
    assert a.list_profiles(adb) == []
    adult = a.create_account(adb, " A ", avatar="moon")
    kid = a.create_account(adb, "Child", "kid")
    disabled = a.create_account(adb, "Disabled")
    archived = a.create_account(adb, "Archived")
    a.set_enabled(adb, disabled, False)
    a.archive_account(adb, archived)
    profiles = a.list_profiles(adb)
    assert [r["id"] for r in profiles] == [adult, kid]
    assert profiles[0]["name"] == "A"
    assert profiles[0]["avatar"] == "moon"
    assert not profiles[0]["pin_set"]
    assert "pin_hash" not in repr(profiles)
    assert "pin_hash" not in repr(a.list_history_accounts(adb))
    assert len(a.list_history_accounts(adb)) == 4
    assert a.get_account(adb, 99999) is None


def test_first_use_requires_pin_and_explicit_atomic_enrollment(adb):
    account_id = a.create_account(adb, "Adult")
    _error(409, a.authenticate, adb, account_id, "7392")
    _error(400, a.authenticate, adb, account_id, "", setup=True)
    assert not a.get_account(adb, account_id)["pin_set"]
    token = a.authenticate(adb, account_id, "7392", setup=True)
    assert a.session_account(adb, token)["id"] == account_id
    assert a.get_account(adb, account_id)["pin_set"]
    _error(409, a.authenticate, adb, account_id, "1188", setup=True)
    _error(401, a.authenticate, adb, account_id, "1188")
    assert a.authenticate(adb, account_id, "7392") != token
    stored = adb.execute("SELECT pin_hash FROM accounts").fetchone()[0]
    assert stored.startswith(f"pbkdf2_sha256${a.PIN_ITERATIONS}$")
    assert "7392" not in stored


def test_concurrent_first_enrollment_has_exactly_one_winner(tmp_path):
    path = tmp_path / "race.db"
    conn = _open(path)
    init_db(conn)
    account_id = a.create_account(conn, "Race")
    conn.close()
    barrier = threading.Barrier(2)

    def enroll(pin):
        thread_conn = _open(path)
        try:
            barrier.wait(timeout=10)
            try:
                token = a.authenticate(thread_conn, account_id, pin, setup=True)
                return pin, token
            except a.AccountError as exc:
                return pin, exc.status
        finally:
            thread_conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(enroll, ("7392", "1188")))
    winners = [(pin, result) for pin, result in results if isinstance(result, str)]
    assert len(winners) == 1
    assert [r for _, r in results if isinstance(r, int)] == [409]
    conn = _open(path)
    assert a.authenticate(conn, account_id, winners[0][0])
    assert conn.execute("SELECT COUNT(*) FROM account_sessions").fetchone()[0] == 2
    conn.close()


def test_hash_salts_and_random_sessions_are_distinct(adb):
    first, token1 = _login(adb)
    second, token2 = _login(adb, name="Other")
    hashes = [r[0] for r in adb.execute("SELECT pin_hash FROM accounts")]
    assert hashes[0] != hashes[1]
    assert len(token1) == 43 and len(token2) == 43 and token1 != token2
    sessions = [dict(r) for r in adb.execute("SELECT * FROM account_sessions")]
    assert token1 not in repr(sessions) and token2 not in repr(sessions)
    assert {r["account_id"] for r in sessions} == {first, second}
    assert all(r["expires_at"] - r["created_at"] == a.SESSION_SECONDS for r in sessions)


def test_session_expiration_no_sliding_renewal_and_logout(adb, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(a, "time", SimpleNamespace(time=lambda: now[0]))
    account_id, token = _login(adb)
    now[0] += a.SESSION_SECONDS - 1
    assert a.session_account(adb, token)["id"] == account_id
    now[0] += 1
    assert a.session_account(adb, token) is None
    token2 = a.authenticate(adb, account_id, "7392")
    assert adb.execute("SELECT COUNT(*) FROM account_sessions").fetchone()[0] == 1
    a.logout(adb, token2)
    a.logout(adb, token2)
    assert a.session_account(adb, token2) is None


@pytest.mark.parametrize("token", [None, "", 42, "not-a-token", "é" * 43, "x" * 5000])
def test_malformed_sessions_are_fail_closed(adb, token):
    assert a.session_account(adb, token) is None
    a.logout(adb, token)


def test_disable_revokes_all_sessions_and_enable_does_not_restore(adb):
    account_id, token1 = _login(adb)
    token2 = a.authenticate(adb, account_id, "7392")
    a.set_enabled(adb, account_id, False)
    assert a.session_account(adb, token1) is None
    assert a.session_account(adb, token2) is None
    assert adb.execute("SELECT COUNT(*) FROM account_sessions").fetchone()[0] == 0
    _error(403, a.authenticate, adb, account_id, "7392")
    a.set_enabled(adb, account_id, True)
    assert a.session_account(adb, token1) is None
    assert a.authenticate(adb, account_id, "7392")


def test_pin_change_verifies_old_pin_and_revokes_all_sessions(adb):
    account_id, token = _login(adb)
    _error(401, a.change_pin, adb, account_id, "1188", "9933")
    assert a.session_account(adb, token)
    _error(400, a.change_pin, adb, account_id, "7392", "x")
    a.change_pin(adb, account_id, "7392", "9933")
    assert a.session_account(adb, token) is None
    _error(401, a.authenticate, adb, account_id, "7392")
    assert a.authenticate(adb, account_id, "9933")


@pytest.mark.parametrize("stored", [
    "not-an-encoded-hash", "unknown$600000$00$00", "pbkdf2_sha256$600000$nothex$00",
])
def test_corrupt_local_credential_fails_closed_without_exposing_hash(adb, stored):
    account_id = a.create_account(adb, "Adult")
    adb.execute("UPDATE accounts SET pin_hash=? WHERE id=?", (stored, account_id))
    message = _error(401, a.authenticate, adb, account_id, "7392")
    assert message == "Incorrect PIN"


def test_session_rechecks_current_account_state_even_without_revocation(adb):
    account_id, token = _login(adb)
    adb.execute("UPDATE accounts SET enabled=0 WHERE id=?", (account_id,))
    assert a.session_account(adb, token) is None
    adb.execute("UPDATE accounts SET enabled=1,archived_at=1 WHERE id=?", (account_id,))
    assert a.session_account(adb, token) is None


def test_local_reset_revokes_session_and_reopens_enrollment(adb):
    account_id, token = _login(adb)
    a.reset_pin(adb, account_id)
    assert a.session_account(adb, token) is None
    assert not a.get_account(adb, account_id)["pin_set"]
    _error(409, a.authenticate, adb, account_id, "7392")
    assert a.authenticate(adb, account_id, "9933", setup=True)


def test_persistent_account_throttle_survives_reopen_and_client_rotation(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(a, "time", SimpleNamespace(time=lambda: now[0]))
    path = tmp_path / "throttle.db"
    conn = _open(path)
    init_db(conn)
    account_id, _ = _login(conn)
    for i in range(a.AUTH_ACCOUNT_LIMIT):
        _error(401, a.authenticate, conn, account_id, "1188", client_key=str(i))
    conn.close()
    conn = _open(path)
    _error(429, a.authenticate, conn, account_id, "7392", client_key="new-client")
    _error(429, a.change_pin, conn, account_id, "7392", "9933")
    now[0] += a.AUTH_LOCK_SECONDS + 1
    assert a.authenticate(conn, account_id, "7392", client_key="new-client")
    conn.close()


def test_first_enrollment_guesses_are_throttled(adb):
    account_id = a.create_account(adb, "Unenrolled")
    for _ in range(a.AUTH_ACCOUNT_LIMIT):
        _error(400, a.authenticate, adb, account_id, "x", setup=True)
    _error(429, a.authenticate, adb, account_id, "7392", setup=True)
    assert not a.get_account(adb, account_id)["pin_set"]
    assert adb.execute("SELECT COUNT(*) FROM account_sessions").fetchone()[0] == 0


def test_client_budget_across_accounts_and_no_raw_client_storage(adb):
    account_id = a.create_account(adb, "Unenrolled")
    client = "peer-ip-sensitive"
    for i in range(a.AUTH_CLIENT_LIMIT):
        _error(403, a.authenticate, adb, 1000 + i, "7392", setup=True, client_key=client)
    _error(429, a.authenticate, adb, account_id, "7392", setup=True, client_key=client)
    assert client not in repr([tuple(r) for r in adb.execute("SELECT * FROM account_auth_attempts")])
    assert a.authenticate(adb, account_id, "7392", setup=True, client_key="other")


def test_own_pin_change_guesses_share_persistent_account_budget(adb):
    account_id, token = _login(adb)
    for _ in range(a.AUTH_ACCOUNT_LIMIT):
        _error(401, a.change_pin, adb, account_id, "1188", "9933")
    _error(429, a.change_pin, adb, account_id, "7392", "9933")
    _error(429, a.authenticate, adb, account_id, "7392")
    assert a.session_account(adb, token)  # Throttling does not erase existing sessions.
    a.reset_pin(adb, account_id)  # Local recovery resets the account lock.
    assert a.authenticate(adb, account_id, "9933", setup=True)


def test_kids_channels_empty_by_default_explicit_and_stale_state_safe(adb):
    adult = a.create_account(adb, "Adult")
    kid = a.create_account(adb, "Kid", "kid")
    kid_profile = a.get_account(adb, kid)
    assert a.list_kids_channels(adb) == []
    assert not a.channel_allowed(adb, kid_profile, "toonworld")
    assert a.channel_allowed(adb, a.get_account(adb, adult), "toonworld")
    a.set_kids_channel(adb, "toonworld", True)
    a.set_kids_channel(adb, "toonworld", True)
    assert a.list_kids_channels(adb) == ["toonworld"]
    assert a.channel_allowed(adb, kid_profile, "toonworld")
    assert not a.channel_allowed(adb, kid_profile, "other")
    a.set_enabled(adb, kid, False)
    assert not a.channel_allowed(adb, kid_profile, "toonworld")
    a.set_enabled(adb, kid, True)
    a.set_kids_channel(adb, "toonworld", False)
    a.set_kids_channel(adb, "toonworld", False)
    assert not a.channel_allowed(adb, kid_profile, "toonworld")
    a.archive_account(adb, kid)
    a.set_kids_channel(adb, "toonworld", True)
    assert not a.channel_allowed(adb, kid_profile, "toonworld")
    assert not a.channel_allowed(adb, None, "toonworld")
    assert not a.channel_allowed(adb, {"id": 9999}, "toonworld")
    assert not a.channel_allowed(adb, {"id": adult}, "../channel")


def test_role_change_revokes_session_and_rechecks_stale_profile(adb):
    account_id, token = _login(adb)
    stale = a.get_account(adb, account_id)
    a.update_account(adb, account_id, name="Renamed", avatar="star", role="kid")
    assert a.session_account(adb, token) is None
    assert not a.channel_allowed(adb, stale, "toonworld")
    assert a.get_account(adb, account_id)["name"] == "Renamed"
    a.update_account(adb, account_id)  # A no-op remains valid.


def test_watch_positions_and_playback_history_are_account_isolated(adb):
    first = a.create_account(adb, "First")
    second = a.create_account(adb, "Second", "kid")
    adb.execute("INSERT INTO watch_positions VALUES('ep:17',12,100,1)")
    assert a.get_watch(adb, first, "ep:17") is None
    a.set_watch(adb, first, "ep:17", 20, 100)
    a.record_history(adb, first, "ep:17", "Show", "Episode", "toonworld",
                     30, 100, playback_id="session-one")
    a.record_history(adb, first, "ep:17", position=40, duration=100,
                     playback_id="session-one")
    a.record_history(adb, first, "ep:17", "Show", position=1, duration=100,
                     event="server_start", playback_id="session-two")
    a.record_history(adb, second, "ep:17", "Show", position=80, duration=100,
                     playback_id="session-one")
    assert a.get_watch(adb, first, "ep:17") == (40, 100)
    assert a.get_watch(adb, second, "ep:17") == (80, 100)
    assert adb.execute("SELECT position FROM watch_positions").fetchone()[0] == 12
    entries = a.history(adb, first)
    assert len(entries) == 2
    first_session = next(r for r in entries if r["playback_id"] == "session-one")
    assert first_session["title"] == "Show"
    assert first_session["subtitle"] == "Episode"
    assert first_session["channel_slug"] == "toonworld"
    assert first_session["position"] == 40
    assert first_session["evidence"] == "reported_playback_not_verified_viewing"
    assert len(a.history(adb, second)) == 1
    assert len(a.history(adb, first, limit=1)) == 1
    assert a.get_watch(adb, first, "film:999") is None


def test_history_default_playback_id_coalesces_and_positions_can_rewind(adb):
    account_id = a.create_account(adb, "Adult")
    a.record_history(adb, account_id, "film:1", "Movie", position=99, duration=100)
    a.record_history(adb, account_id, "film:1", position=5, duration=100)
    assert len(a.history(adb, account_id)) == 1
    assert a.get_watch(adb, account_id, "film:1") == (5, 100)
    a.set_watch(adb, account_id, "film:1", 110, 100)
    assert a.get_watch(adb, account_id, "film:1") == (100, 100)
    a.set_watch(adb, account_id, "live:1", 100, 0)
    assert a.get_watch(adb, account_id, "live:1") == (100, 0)


def test_history_pagination_and_offset_validation(adb):
    account_id = a.create_account(adb, "History")
    for i in range(3):
        a.record_history(adb, account_id, "film:1", playback_id=f"play-{i}")
    assert len(a.history(adb, account_id, limit=2)) == 2
    assert len(a.history(adb, account_id, offset=2)) == 1
    newest = a.history(adb, account_id)[0]["id"]
    assert len(a.history(adb, account_id, before_id=newest)) == 2
    for invalid in (-1, True, "2", 2**32):
        with pytest.raises(a.AccountError):
            a.history(adb, account_id, offset=invalid)


def test_media_evidence_does_not_create_or_erase_resume_progress(adb):
    account_id = a.create_account(adb, "Adult")
    a.record_history(adb, account_id, "film:1", "Movie", duration=100,
                     event="media_served", playback_id="playback")
    assert a.get_watch(adb, account_id, "film:1") is None
    a.record_history(adb, account_id, "film:1", position=42, duration=100,
                     playback_id="playback")
    a.record_history(adb, account_id, "film:1", event="media_served", playback_id="playback")
    assert a.get_watch(adb, account_id, "film:1") == (42, 100)
    assert a.history(adb, account_id)[0]["position"] == 42
    assert a.history(adb, account_id)[0]["duration"] == 100
    a.record_history(adb, account_id, "film:1", duration=100,
                     event="media_served", playback_id="next-playback")
    assert a.get_watch(adb, account_id, "film:1") == (42, 100)
    a.record_history(adb, account_id, "film:1", position=0, duration=100,
                     event="server_progress", playback_id="next-playback")
    assert a.get_watch(adb, account_id, "film:1") == (0, 100)


def test_archive_retains_text_profile_history_progress_but_erases_credentials(adb):
    account_id, token = _login(adb, name="Remembered")
    a.record_history(adb, account_id, "film:999", "A deleted movie", "Text only",
                     position=20, duration=100)
    a.archive_account(adb, account_id)
    a.archive_account(adb, account_id)
    profile = a.get_account(adb, account_id)
    assert profile["name"] == "Remembered" and profile["archived_at"] is not None
    assert not profile["pin_set"] and not profile["enabled"]
    assert a.list_profiles(adb) == []
    assert a.list_history_accounts(adb)[0]["id"] == account_id
    assert a.history(adb, account_id)[0]["title"] == "A deleted movie"
    assert adb.execute("SELECT position FROM account_watch_positions").fetchone()[0] == 20
    assert adb.execute("SELECT pin_hash FROM accounts").fetchone()[0] is None
    assert a.session_account(adb, token) is None
    _error(403, a.authenticate, adb, account_id, "7392", setup=True)
    _error(409, a.set_enabled, adb, account_id, True)
    _error(409, a.reset_pin, adb, account_id)
    _error(409, a.update_account, adb, account_id, name="Changed")
    _error(403, a.set_watch, adb, account_id, "film:999", 30, 100)
    _error(403, a.record_history, adb, account_id, "film:999", position=30, duration=100)
    assert a.history(adb, account_id)[0]["position"] == 20


def test_disabled_and_unknown_accounts_cannot_write(adb):
    account_id = a.create_account(adb, "Disabled")
    a.set_enabled(adb, account_id, False)
    for inactive in (account_id, 9999):
        _error(403, a.set_watch, adb, inactive, "ep:1", 1, 100)
        _error(403, a.record_history, adb, inactive, "ep:1", position=1, duration=100)
        _error(403, a.get_watch, adb, inactive, "ep:1")
    assert adb.execute("SELECT COUNT(*) FROM account_watch_positions").fetchone()[0] == 0
    assert adb.execute("SELECT COUNT(*) FROM watch_history").fetchone()[0] == 0


@pytest.mark.parametrize("invalid", [
    float("nan"), float("inf"), -float("inf"), -1, a.MAX_PROGRESS_SECONDS + 1,
    True, "20", None, 10 ** 1000,
])
@pytest.mark.parametrize("field", ["position", "duration"])
def test_progress_rejects_nonfinite_negative_unbounded_and_nonnumeric(adb, invalid, field):
    account_id = a.create_account(adb, "Adult")
    values = {"position": 20, "duration": 100}
    values[field] = invalid
    _error(400, a.record_history, adb, account_id, "ep:1", **values)
    _error(400, a.set_watch, adb, account_id, "ep:1", values["position"], values["duration"])
    assert a.history(adb, account_id) == []
    assert a.get_watch(adb, account_id, "ep:1") is None


@pytest.mark.parametrize("kwargs", [
    {"name": ""}, {"name": "x" * 81}, {"name": "bad\nname"},
    {"name": "\ud800"},
    {"name": "Name", "role": "admin"}, {"name": "Name", "avatar": ""},
])
def test_profile_text_and_role_validation(adb, kwargs):
    _error(400, a.create_account, adb, **kwargs)
    assert a.list_profiles(adb) == []


def test_management_and_history_input_validation(adb):
    account_id = a.create_account(adb, "Adult")
    for invalid_id in (0, -1, True, "1", None, 2**63, 10**1000):
        _error(400, a.get_account, adb, invalid_id)
    _error(400, a.create_account, adb, 123)
    _error(400, a.update_account, adb, account_id, role="admin")
    _error(400, a.set_enabled, adb, account_id, "false")
    _error(400, a.set_kids_channel, adb, "toonworld", 1)
    _error(400, a.set_kids_channel, adb, "../bad", True)
    _error(400, a.authenticate, adb, account_id, "7392", setup=1)
    _error(400, a.authenticate, adb, account_id, "7392", client_key=None)
    _error(400, a.authenticate, adb, account_id, "7392", client_key="x" * 1025)
    _error(404, a.update_account, adb, 999)
    _error(404, a.archive_account, adb, 999)
    _error(404, a.history, adb, 999)
    for limit in (0, -1, 1001, "1", True):
        _error(400, a.history, adb, account_id, limit)
    for kwargs in ({"title": "x" * 513}, {"event": ""}, {"key": ""},
                   {"playback_id": ""}, {"subtitle": "line\nbreak"}, {"channel_slug": "/bad"}):
        values = {"key": "ep:1", **kwargs}
        _error(400, a.record_history, adb, account_id, **values)
    assert a.history(adb, account_id) == []


def test_transactions_rollback_partial_writes_and_respect_outer_transaction(adb):
    account_id = a.create_account(adb, "Adult")
    adb.execute("BEGIN")
    a.set_watch(adb, account_id, "ep:1", 20, 100)
    assert adb.in_transaction
    adb.rollback()
    assert a.get_watch(adb, account_id, "ep:1") is None
    with pytest.raises(RuntimeError):
        with a._write(adb):
            adb.execute("UPDATE accounts SET name='Oops' WHERE id=?", (account_id,))
            raise RuntimeError("Rollback")
    assert a.get_account(adb, account_id)["name"] == "Adult"
    adb.execute("BEGIN")
    with pytest.raises(RuntimeError):
        with a._write(adb):
            adb.execute("UPDATE accounts SET name='Oops' WHERE id=?", (account_id,))
            raise RuntimeError("Rollback nested")
    assert a.get_account(adb, account_id)["name"] == "Adult"
    adb.rollback()


@pytest.fixture
def run_cli(tmp_path, monkeypatch):
    """Only temp databases; never call the production connection/config/logger."""
    path = tmp_path / "cli.db"
    monkeypatch.setattr(cli, "connect", lambda: _open(path))
    monkeypatch.setattr(cli.Config, "load", lambda _: SimpleNamespace())
    import tvguide.logsetup
    monkeypatch.setattr(tvguide.logsetup, "setup_logging", lambda _: None)
    return lambda *args: cli.main(list(args))


def test_cli_profile_administration_and_history(run_cli, capsys):
    assert run_cli("accounts", "list") == 0
    assert json.loads(capsys.readouterr().out) == []
    assert run_cli("accounts", "add", "Child", "--role", "kid", "--avatar", "star") == 0
    profile = json.loads(capsys.readouterr().out)
    account_id = str(profile["id"])
    assert profile["role"] == "kid" and not profile["pin_set"]
    assert run_cli("accounts", "update", account_id, "--name", "Renamed", "--role", "adult") == 0
    assert json.loads(capsys.readouterr().out)["name"] == "Renamed"
    assert run_cli("accounts", "disable", account_id) == 0
    assert run_cli("accounts", "enable", account_id) == 0
    assert run_cli("accounts", "reset-pin", account_id) == 0
    capsys.readouterr()
    assert run_cli("accounts", "history", account_id, "--limit", "10") == 0
    assert json.loads(capsys.readouterr().out) == []
    assert run_cli("accounts", "archive", account_id) == 0
    capsys.readouterr()
    assert run_cli("accounts", "list") == 0
    assert json.loads(capsys.readouterr().out)[0]["archived_at"] is not None
    assert run_cli("accounts", "enable", account_id) == 1
    assert "archived" in capsys.readouterr().err


def test_cli_kids_designations_and_clean_errors(run_cli, capsys):
    assert run_cli("kids-channels", "list") == 0
    assert json.loads(capsys.readouterr().out) == []
    assert run_cli("kids-channels", "add", "toonworld") == 0
    capsys.readouterr()
    assert run_cli("kids-channels", "list") == 0
    assert json.loads(capsys.readouterr().out) == ["toonworld"]
    assert run_cli("kids-channels", "remove", "toonworld") == 0
    assert run_cli("accounts", "add", "") == 1
    assert "Invalid name" in capsys.readouterr().err
    with pytest.raises(SystemExit) as caught:
        run_cli("accounts", "add", "NoSecretArgument", "--pin", "7392")
    assert caught.value.code == 2
