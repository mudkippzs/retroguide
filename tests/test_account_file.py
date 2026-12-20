"""Disposable-data account JSON lifecycle, concurrency and crash recovery."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import threading

import pytest

from tvguide import account_file as af, accounts, cli
from tvguide.config import ACCOUNTS_PATH
from tvguide.db import init_db
from test_accounts import _open


def profile(account_id=1, **values):
    return {
        "id": account_id, "username": f"Viewer {account_id}", "pin": "0123",
        "role": "adult", "enabled": True, "channels": {"allowed": "all"},
        "customization": {"era": "90s", "crt": True}, **values,
    }


def document(*profiles, revision=0, kids=()):
    return {"version": 1, "revision": revision, "kids_channels": list(kids),
            "accounts": list(profiles)}


def write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "PIN_ITERATIONS", 1000)
    path = tmp_path / "accounts.json"
    db = tmp_path / "accounts.db"
    conn = _open(db)
    init_db(conn)
    write(path, document(profile(), profile(2, role="kid", channels={"allowed": "designated"})))
    yield conn, path, db
    conn.close()


def error(status, func, *args, **kwargs):
    with pytest.raises(accounts.AccountError) as caught:
        func(*args, **kwargs)
    assert caught.value.status == status
    return str(caught.value)


def test_default_account_path_uses_retroguide_config_directory():
    assert ACCOUNTS_PATH.name == "accounts.json"
    assert ACCOUNTS_PATH.parent.name == "RetroGuide"


def test_sync_adopts_stable_ids_and_is_idempotent_without_rehash_or_logout(local):
    conn, path, _ = local
    legacy = accounts.create_account(conn, "Legacy")
    accounts.record_history(conn, legacy, "ep:1", "Retained title", position=30, duration=60)
    result = af.sync(conn, path)
    token = accounts.authenticate(conn, 1, "0123")
    before = dict(conn.execute("SELECT * FROM accounts WHERE id=1").fetchone())
    bytes_before = path.read_bytes()
    assert result["document"]["revision"] == 1
    af.sync(conn, path)
    af.sync(conn, path)
    assert dict(conn.execute("SELECT * FROM accounts WHERE id=1").fetchone()) == before
    assert path.read_bytes() == bytes_before
    assert accounts.session_account(conn, token)
    assert accounts.history(conn, 1)[0]["title"] == "Retained title"
    assert accounts.get_watch(conn, 1, "ep:1") == (30, 60)
    assert accounts.get_account(conn, 1)["customization"] == {"era": "90s", "crt": True}
    assert "0123" not in repr(accounts.list_profiles(conn))
    assert "pin_hash" not in repr(accounts.list_history_accounts(conn))
    assert af.configured_path(conn) == path
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_roles_empty_kids_policy_and_disabled_state(local):
    conn, path, _ = local
    af.sync(conn, path)
    adult, kid = accounts.get_account(conn, 1), accounts.get_account(conn, 2)
    assert accounts.channel_allowed(conn, adult, "toonworld")
    assert not accounts.channel_allowed(conn, kid, "toonworld")
    current = af.read(conn, path)
    current["document"]["kids_channels"] = ["audited"]
    current["document"]["accounts"][1]["enabled"] = False
    af.sync(conn, path, document=current["document"], expected_etag=current["etag"])
    assert [p["id"] for p in accounts.list_profiles(conn)] == [1]
    assert accounts.list_kids_channels(conn) == ["audited"]
    assert not accounts.channel_allowed(conn, kid, "audited")
    assert accounts.get_account(conn, 2)["pin_set"]
    error(403, accounts.authenticate, conn, 2, "0123")


@pytest.mark.parametrize("mutate", [
    lambda d: d.pop("accounts"),
    lambda d: d.update(version=True),
    lambda d: d.update(revision=-1),
    lambda d: d.update(revision=True),
    lambda d: d.update(extra="not-supported"),
    lambda d: d.update(kids_channels=None),
    lambda d: d.update(kids_channels=["bad/slug"]),
    lambda d: d.update(kids_channels=["same", "same"]),
    lambda d: d.update(accounts="not-a-list"),
    lambda d: d["accounts"].append(deepcopy(d["accounts"][0])),
    lambda d: d["accounts"][1].update(username=d["accounts"][0]["username"].upper()),
    lambda d: d["accounts"][1].update(id=True),
    lambda d: d["accounts"][1].update(pin=1234),
    lambda d: d["accounts"][1].update(pin="not-a-pin"),
    lambda d: d["accounts"][1].update(username="unsafe\nname"),
    lambda d: d["accounts"][1].update(avatar="\ud800"),
    lambda d: d["accounts"][1].update(role="admin"),
    lambda d: d["accounts"][1].update(enabled=1),
    lambda d: d["accounts"][1].update(channels={"allowed": "all"}),
    lambda d: d["accounts"][0].update(channels={"allowed": "designated"}),
    lambda d: d["accounts"][1].update(customization={"pin": "must-not-leak"}),
    lambda d: d["accounts"][1].update(customization={"crt": 1}),
    lambda d: d["accounts"][1].update(customization={"era": "future"}),
    lambda d: d["accounts"][1].update(customization={"default_view": "unknown"}),
])
def test_invalid_snapshot_never_partially_applies(local, mutate):
    conn, path, _ = local
    af.sync(conn, path)
    before = [dict(r) for r in conn.execute("SELECT * FROM accounts")]
    value = json.loads(path.read_text())
    value["kids_channels"] = ["changed"]
    value["accounts"][0]["username"] = "Should not apply"
    mutate(value)
    write(path, value)
    error(400, af.sync, conn, path)
    assert [dict(r) for r in conn.execute("SELECT * FROM accounts")] == before
    assert accounts.list_kids_channels(conn) == []


@pytest.mark.parametrize("data", [
    b"not-json", b"\xff", b'{"version":1,"version":1}', b"[" * 2000,
    b" " * (af.MAX_FILE_BYTES + 1),
])
def test_malformed_duplicate_oversized_and_deep_json_rejected(data):
    error(400, af.decode, data)


def test_valid_fields_cannot_bypass_whole_document_size_limit():
    profiles = [
        profile(i, username=f"{i} " + "x" * 70, avatar="x" * 128)
        for i in range(1, 1001)
    ]
    error(400, af.validate, document(*profiles))


def test_missing_source_and_outer_transactions_do_not_mutate_storage(local):
    conn, path, _ = local
    assert af.configured_path(conn) is None
    conn.execute("BEGIN")
    af.stage_pin(conn, 1, "0123")  # Unmanaged callers do not require a file.
    error(409, af.sync, conn, path)
    error(409, af.flush_pending, conn)
    error(409, af.read, conn, path)
    conn.rollback()
    path.unlink()
    error(503, af.sync, conn, path)
    error(503, af.read, conn, path)
    assert accounts.list_profiles(conn) == []


def test_atomic_replace_failure_cleans_temporary_file_without_touching_original(local, monkeypatch):
    _, path, _ = local
    before = path.read_bytes()
    monkeypatch.setattr(af.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk failure")))
    with pytest.raises(OSError):
        af._replace(path, b"not published")
    assert path.read_bytes() == before
    assert list(path.parent.glob(".accounts-*")) == []


def test_file_pin_null_requires_setup_and_sync_reset_revokes_session(local):
    conn, path, _ = local
    value = json.loads(path.read_text())
    value["accounts"][0]["pin"] = None
    write(path, value)
    af.sync(conn, path)
    assert not accounts.get_account(conn, 1)["pin_set"]
    token = accounts.authenticate(conn, 1, "0909", setup=True)
    current = af.read(conn, path)
    current["document"]["accounts"][0]["pin"] = None
    af.sync(conn, path, document=current["document"], expected_etag=current["etag"])
    assert accounts.session_account(conn, token) is None
    assert not accounts.get_account(conn, 1)["pin_set"]


def test_pin_write_requires_available_profile_in_valid_local_file(local):
    conn, path, _ = local
    af.sync(conn, path)
    before = path.read_bytes()
    current = json.loads(before)
    current["accounts"].pop(0)
    write(path, current)
    error(409, accounts.change_pin, conn, 1, "0123", "0042")
    path.unlink()
    error(503, accounts.change_pin, conn, 1, "0123", "0042")
    path.write_bytes(before)
    assert accounts.authenticate(conn, 1, "0123")


def test_newer_pin_change_coalesces_durably_while_file_publish_pending(local, monkeypatch):
    conn, path, _ = local
    af.sync(conn, path)
    original = af._replace
    monkeypatch.setattr(af, "_replace", lambda *_: (_ for _ in ()).throw(OSError()))
    error(503, accounts.change_pin, conn, 1, "0123", "0042")
    error(503, accounts.change_pin, conn, 1, "0042", "0909")
    monkeypatch.setattr(af, "_replace", original)
    af.sync(conn, path)
    assert json.loads(path.read_text())["accounts"][0]["pin"] == "0909"
    assert accounts.authenticate(conn, 1, "0909")


def test_remove_archives_history_and_prevents_id_reuse(local):
    conn, path, _ = local
    af.sync(conn, path)
    token = accounts.authenticate(conn, 1, "0123")
    accounts.record_history(conn, 1, "film:9", "Text survives", position=10, duration=20)
    current = af.read(conn, path)
    current["document"]["accounts"].pop(0)
    af.sync(conn, path, document=current["document"], expected_etag=current["etag"])
    row = accounts.get_account(conn, 1)
    assert row["archived_at"] is not None and not row["enabled"] and not row["pin_set"]
    assert accounts.session_account(conn, token) is None
    assert accounts.history(conn, 1)[0]["title"] == "Text survives"
    assert conn.execute("SELECT position FROM account_watch_positions WHERE account_id=1").fetchone()[0] == 10
    assert af.read(conn, path)["next_id"] == 3
    current = af.read(conn, path)
    current["document"]["accounts"].append(profile())
    current["document"]["kids_channels"] = ["not-applied"]
    error(409, af.sync, conn, path, document=current["document"], expected_etag=current["etag"])
    assert accounts.list_kids_channels(conn) == []


def test_pin_changes_and_setup_are_readable_and_stale_file_cannot_revert(local):
    conn, path, _ = local
    af.sync(conn, path)
    stale = path.read_bytes()
    token = accounts.authenticate(conn, 1, "0123")
    accounts.change_pin(conn, 1, "0123", "0042")
    assert json.loads(path.read_text())["accounts"][0]["pin"] == "0042"
    assert accounts.session_account(conn, token) is None
    latest = path.read_bytes()
    path.write_bytes(stale)
    error(409, af.sync, conn, path)
    assert accounts.authenticate(conn, 1, "0042")
    path.write_bytes(latest)
    af.sync(conn, path)
    accounts.reset_pin(conn, 1)
    assert json.loads(path.read_text())["accounts"][0]["pin"] is None
    accounts.authenticate(conn, 1, "0909", setup=True)
    assert json.loads(path.read_text())["accounts"][0]["pin"] == "0909"
    af.sync(conn, path)
    assert accounts.authenticate(conn, 1, "0909")


def test_failed_json_publish_is_durable_and_retry_never_resets_committed_pin(local, monkeypatch):
    conn, path, db = local
    af.sync(conn, path)
    original = af._replace
    monkeypatch.setattr(af, "_replace", lambda *_: (_ for _ in ()).throw(OSError("disk unavailable")))
    error(503, accounts.change_pin, conn, 1, "0123", "0042")
    assert json.loads(path.read_text())["accounts"][0]["pin"] == "0123"
    assert conn.execute("SELECT pending_json FROM account_config_state").fetchone()[0]
    other = _open(db)
    try:
        assert accounts._verify_pin("0042", other.execute(
            "SELECT pin_hash FROM accounts WHERE id=1").fetchone()[0])
        monkeypatch.setattr(af, "_replace", original)
        af.sync(other, path)
        assert json.loads(path.read_text())["accounts"][0]["pin"] == "0042"
        assert accounts.authenticate(other, 1, "0042")
        assert other.execute("SELECT pending_json FROM account_config_state").fetchone()[0] is None
    finally:
        other.close()


def test_crash_after_replace_is_retried_without_reverting_or_duplicate_accounts(local, monkeypatch):
    conn, path, _ = local
    original = af._replace

    def replace_then_fail(*args):
        original(*args)
        raise OSError("directory flush failed")

    monkeypatch.setattr(af, "_replace", replace_then_fail)
    error(503, af.sync, conn, path)
    monkeypatch.setattr(af, "_replace", original)
    af.sync(conn, path)
    assert len(accounts.list_profiles(conn)) == 2
    assert json.loads(path.read_text())["revision"] == 1


def test_unsynchronized_manual_edit_during_pending_publish_is_not_overwritten(local, monkeypatch):
    conn, path, _ = local
    af.sync(conn, path)
    original = af._replace
    monkeypatch.setattr(af, "_replace", lambda *_: (_ for _ in ()).throw(OSError()))
    old = path.read_bytes()
    error(503, accounts.change_pin, conn, 1, "0123", "0042")
    edited = json.loads(old)
    edited["accounts"][0]["username"] = "Concurrent filesystem edit"
    write(path, edited)
    monkeypatch.setattr(af, "_replace", original)
    error(409, af.sync, conn, path)
    assert json.loads(path.read_text())["accounts"][0]["username"] == "Concurrent filesystem edit"
    path.write_bytes(old)  # Preserve the external edit separately before recovery.
    af.sync(conn, path)
    assert json.loads(path.read_text())["accounts"][0]["pin"] == "0042"


def test_sql_failure_rolls_back_full_snapshot_and_leaves_file_untouched(local):
    conn, path, _ = local
    af.sync(conn, path)
    current = af.read(conn, path)
    current["document"]["accounts"][0]["username"] = "Should roll back"
    current["document"]["accounts"][1]["username"] = "Trigger"
    current["document"]["kids_channels"] = ["should-roll-back"]
    conn.execute(
        "CREATE TRIGGER reject_update BEFORE UPDATE ON accounts "
        "WHEN NEW.name='Trigger' BEGIN SELECT RAISE(ABORT,'test failure'); END"
    )
    before = path.read_bytes()
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        af.sync(conn, path, document=current["document"], expected_etag=current["etag"])
    assert path.read_bytes() == before
    assert accounts.get_account(conn, 1)["name"] == "Viewer 1"
    assert accounts.list_kids_channels(conn) == []


def test_concurrent_pin_and_sync_keep_latest_pin_and_history(local):
    conn, path, db = local
    af.sync(conn, path)
    barrier = threading.Barrier(2)

    def change():
        connection = _open(db)
        try:
            barrier.wait(timeout=10)
            accounts.change_pin(connection, 1, "0123", "0042")
        finally:
            connection.close()

    def sync():
        connection = _open(db)
        try:
            barrier.wait(timeout=10)
            # A pending publish may briefly require a retry; it cannot reapply
            # the stale file, and no retry may discard the viewer's new PIN.
            for _ in range(3):
                try:
                    af.sync(connection, path)
                except accounts.AccountError as exc:
                    assert exc.status == 409
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(change), pool.submit(sync)]
        for future in futures:
            future.result(timeout=15)
    af.sync(conn, path)
    assert json.loads(path.read_text())["accounts"][0]["pin"] == "0042"
    assert accounts.authenticate(conn, 1, "0042")


def test_stale_admin_etag_and_different_source_are_rejected(local):
    conn, path, _ = local
    af.sync(conn, path)
    current = af.read(conn, path)
    accounts.change_pin(conn, 1, "0123", "0042")
    error(409, af.sync, conn, path, document=current["document"], expected_etag=current["etag"])
    other = path.with_name("another.json")
    write(other, document(profile(99)))
    error(409, af.sync, conn, other)
    assert [p["id"] for p in accounts.list_profiles(conn)] == [1, 2]


def test_legacy_admin_cannot_silently_diverge_from_authoritative_file(local):
    conn, path, _ = local
    af.sync(conn, path)
    for function, args in (
        (accounts.create_account, ("Divergent",)),
        (accounts.update_account, (1,)),
        (accounts.set_enabled, (1, False)),
        (accounts.archive_account, (1,)),
        (accounts.set_kids_channel, ("toonworld", True)),
    ):
        error(409, function, conn, *args)
    assert len(accounts.list_profiles(conn)) == 2
    assert accounts.list_kids_channels(conn) == []


def test_cli_sync_uses_only_temp_storage_and_never_prints_pins(local, monkeypatch, capsys):
    _, path, db = local
    import tvguide.logsetup
    monkeypatch.setattr(cli, "connect", lambda: _open(db))
    monkeypatch.setattr(cli.Config, "load", lambda _: None)
    monkeypatch.setattr(tvguide.logsetup, "setup_logging", lambda _: None)
    assert cli.main(["accounts", "sync", "--file", str(path)]) == 0
    output = capsys.readouterr().out
    assert json.loads(output) == {"revision": 1, "accounts": 2}
    assert "0123" not in output
    path.write_text("invalid")
    assert cli.main(["accounts", "sync", "--file", str(path)]) == 1
    assert "Invalid account JSON" in capsys.readouterr().err
