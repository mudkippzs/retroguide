"""Revisioned local account configuration shared by the CLI and operator app.

SQLite serializes writers; an advisory sidecar lock protects cooperating file
writers. A transactional publish queue bridges the two stores: after a crash or
failed replace the next operation publishes the already committed document
before accepting another edit. Viewer responses never use this module's data.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile

from . import accounts
from .config import ACCOUNTS_PATH

MAX_FILE_BYTES = 256 * 1024


def _encoded(document):
    return (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise accounts.AccountError("Duplicate account configuration field")
        result[key] = value
    return result


def decode(data):
    try:
        if len(data) > MAX_FILE_BYTES:
            raise ValueError
        document = json.loads(data, object_pairs_hook=_object)
    except (ValueError, UnicodeError, RecursionError):
        raise accounts.AccountError("Invalid account JSON document") from None
    return validate(document)


def _fields(value, required, optional=()):
    if not isinstance(value, dict) or set(value) - set(required) - set(optional):
        raise accounts.AccountError("Unknown or invalid account configuration field")
    if set(required) - set(value):
        raise accounts.AccountError("Missing account configuration field")


def validate(document):
    """Validate the entire snapshot before any mutation; errors contain no values."""
    _fields(document, ("version", "revision", "kids_channels", "accounts"))
    if type(document["version"]) is not int or document["version"] != 1:
        raise accounts.AccountError("Account configuration version must be 1")
    if type(document["revision"]) is not int or not 0 <= document["revision"] < 2**53:
        raise accounts.AccountError("Invalid account configuration revision")
    slugs = document["kids_channels"]
    if not isinstance(slugs, list) or len(slugs) > 1000:
        raise accounts.AccountError("Invalid kids channel designations")
    if any(accounts._slug(slug) != slug for slug in slugs) or len(set(slugs)) != len(slugs):
        raise accounts.AccountError("Invalid or duplicate kids channel designation")
    profiles = document["accounts"]
    if not isinstance(profiles, list) or len(profiles) > 1000:
        raise accounts.AccountError("Invalid account list")
    ids, names = set(), set()
    for profile in profiles:
        _fields(profile, ("id", "username", "pin", "role", "enabled", "channels",
                          "customization"), ("avatar",))
        account_id = accounts._id(profile["id"])
        if account_id >= 2**53 or account_id in ids:
            raise accounts.AccountError("Duplicate or invalid account ID")
        ids.add(account_id)
        name = accounts._text(profile["username"], "username", 80)
        if name != profile["username"] or name.casefold() in names:
            raise accounts.AccountError("Duplicate or invalid username")
        names.add(name.casefold())
        if profile["pin"] is not None:
            accounts._pin(profile["pin"])
        if profile["role"] not in ("adult", "kid"):
            raise accounts.AccountError("Role must be adult or kid")
        if type(profile["enabled"]) is not bool:
            raise accounts.AccountError("Enabled must be a boolean")
        accounts._text(profile.get("avatar", accounts.DEFAULT_AVATAR), "avatar", 128)
        _fields(profile["channels"], ("allowed",))
        policy = "all" if profile["role"] == "adult" else "designated"
        if profile["channels"]["allowed"] != policy:
            raise accounts.AccountError("Adults require all channels; kids require designated channels")
        customization = profile["customization"]
        _fields(customization, (), ("era", "crt", "bw", "default_view"))
        for key in ("crt", "bw"):
            if key in customization and type(customization[key]) is not bool:
                raise accounts.AccountError("Invalid customization boolean")
        if "era" in customization and customization["era"] not in ("70s", "80s", "90s", "00s"):
            raise accounts.AccountError("Invalid customization era")
        if ("default_view" in customization
                and customization["default_view"] not in ("magazine", "grid")):
            raise accounts.AccountError("Invalid customization view")
    try:
        if len(_encoded(document)) > MAX_FILE_BYTES:
            raise ValueError
    except (ValueError, UnicodeError, RecursionError):
        raise accounts.AccountError("Invalid or oversized account configuration") from None
    return document


def _state(conn):
    return conn.execute("SELECT * FROM account_config_state WHERE id=1").fetchone()


def configured_path(conn):
    row = _state(conn)
    return Path(row["path"]) if row else None


def require_legacy_admin(conn):
    if _state(conn):
        raise accounts.AccountError("Accounts are JSON-managed; use accounts sync or account-admin", 409)


@contextmanager
def _lock(path):
    # This operator tool runs on the Linux service host. Import lazily so an
    # unconfigured desktop can still use the existing account implementation.
    import fcntl
    with open(str(path) + ".lock", "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _read(path):
    with path.open("rb") as stream:
        return stream.read(MAX_FILE_BYTES + 1)


def _replace(path, data):
    """Same-directory atomic replacement, including file and directory fsync."""
    fd, temporary = tempfile.mkstemp(prefix=".accounts-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _check_path(row, path):
    if row and row["path"] != str(path):
        raise accounts.AccountError("This database already uses another account file", 409)


def _read_current(conn, path):
    data = _read(path)
    document = decode(data)
    row = _state(conn)
    _check_path(row, path)
    if row and document["revision"] < row["revision"]:
        raise accounts.AccountError("Stale account file revision; reload the latest document", 409)
    return document, _digest(data)


def _queue(conn, path, document, base_digest):
    conn.execute(
        "INSERT INTO account_config_state(id,path,revision,pending_json,base_digest) "
        "VALUES(1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
        "revision=excluded.revision,pending_json=excluded.pending_json,"
        "base_digest=excluded.base_digest",
        (str(path), document["revision"], _encoded(document).decode(), base_digest),
    )


def flush_pending(conn):
    """Retry a committed publish without reapplying stale file contents to SQLite."""
    if conn.in_transaction:
        raise accounts.AccountError("Account file operations require an independent transaction", 409)
    row = _state(conn)
    if not row or row["pending_json"] is None:
        return
    try:
        with accounts._write(conn):
            row = _state(conn)
            if row["pending_json"] is None:
                return
            path = Path(row["path"])
            with _lock(path):
                data = row["pending_json"].encode()
                current = _digest(_read(path))
                if current not in (row["base_digest"], _digest(data)):
                    raise accounts.AccountError(
                        "Account file changed during a committed publish; preserve the edited file "
                        "and restore its previous contents before retrying", 409,
                    )
                if current != _digest(data):
                    _replace(path, data)
                conn.execute(
                    "UPDATE account_config_state SET pending_json=NULL,base_digest=? WHERE id=1",
                    (_digest(data),),
                )
    except OSError:
        raise accounts.AccountError(
            "Account update committed; JSON publish pending. Restore file access and retry sync",
            503,
        ) from None


def stage_pin(conn, account_id, pin):
    """Called inside the same transaction as enrollment/change/reset, never at login."""
    row = _state(conn)
    if not row:
        return
    path = Path(row["path"])
    try:
        with _lock(path):
            if row["pending_json"] is not None:
                document = decode(row["pending_json"])
                base_digest = row["base_digest"]
            else:
                document, base_digest = _read_current(conn, path)
            profile = next((p for p in document["accounts"] if p["id"] == account_id), None)
            if profile is None:
                raise accounts.AccountError("Account was removed from its local configuration", 409)
            profile["pin"] = pin
            document["revision"] += 1
            validate(document)
            _queue(conn, path, document, base_digest)
    except OSError:
        raise accounts.AccountError("Account configuration unavailable; PIN was not changed", 503) from None


def _apply(conn, document):
    present = {p["id"] for p in document["accounts"]}
    # Preflight existing IDs before changing anything, including global policy.
    for profile in document["accounts"]:
        old = accounts.get_account(conn, profile["id"])
        if old and old["archived_at"] is not None:
            raise accounts.AccountError("Archived IDs cannot be reused; choose a new account ID", 409)
    for old in accounts.list_history_accounts(conn):
        if old["id"] not in present and old["archived_at"] is None:
            conn.execute(
                "UPDATE accounts SET enabled=0,pin_hash=NULL,archived_at=? WHERE id=?",
                (accounts.time.time(), old["id"]),
            )
            accounts._revoke(conn, old["id"])
    conn.execute("DELETE FROM kids_channels")
    conn.executemany("INSERT INTO kids_channels VALUES(?)",
                     [(slug,) for slug in document["kids_channels"]])
    for profile in document["accounts"]:
        account_id = profile["id"]
        old = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        pin = profile["pin"]
        pin_changed = ((old is not None and old["pin_hash"] is not None) if pin is None
                       else old is None or not accounts._verify_pin(pin, old["pin_hash"]))
        pin_hash = accounts._hash_pin(pin) if pin_changed and pin is not None else (
            old["pin_hash"] if old else None)
        if pin is None:
            pin_hash = None
        conn.execute(
            "INSERT INTO accounts(id,name,avatar,role,enabled,pin_hash,created_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,"
            "avatar=excluded.avatar,role=excluded.role,enabled=excluded.enabled,"
            "pin_hash=excluded.pin_hash",
            (account_id, profile["username"], profile.get("avatar", accounts.DEFAULT_AVATAR),
             profile["role"], int(profile["enabled"]), pin_hash, accounts.time.time()),
        )
        conn.execute(
            "INSERT INTO account_customization(account_id,value) VALUES(?,?) "
            "ON CONFLICT(account_id) DO UPDATE SET value=excluded.value",
            (account_id, json.dumps(profile["customization"])),
        )
        if pin_changed or not profile["enabled"] or (old and old["role"] != profile["role"]):
            accounts._revoke(conn, account_id)
        if pin_changed:
            conn.execute("DELETE FROM account_auth_attempts WHERE scope=?", (f"account:{account_id}",))


def sync(conn, path=ACCOUNTS_PATH, *, document=None, expected_etag=None):
    """Apply a complete local snapshot atomically, retaining IDs/history on removal.

    Supplying a document is reserved for the separate operator app. Its etag is
    mandatory, covering both revisions and unsynced direct filesystem edits.
    """
    path = Path(path).expanduser().resolve()
    if conn.in_transaction:
        raise accounts.AccountError("Account file operations require an independent transaction", 409)
    if document is not None:
        validate(document)
    flush_pending(conn)
    try:
        with accounts._write(conn):
            with _lock(path):
                current, base_digest = _read_current(conn, path)
                if document is not None:
                    if expected_etag != base_digest or document["revision"] != current["revision"]:
                        raise accounts.AccountError("Account configuration changed; reload before saving", 409)
                    current = document
                _apply(conn, current)
                # Increment only on a changed document (or first adoption).
                state = _state(conn)
                if document is not None or not state or base_digest != state["base_digest"]:
                    current["revision"] += 1
                validate(current)
                _queue(conn, path, current, base_digest)
        flush_pending(conn)
        return read(conn, path)
    except OSError:
        raise accounts.AccountError("Cannot read or lock the local account configuration", 503) from None


def read(conn, path=ACCOUNTS_PATH):
    """Operator-only cleartext snapshot; never expose through the viewer server."""
    path = Path(path).expanduser().resolve()
    flush_pending(conn)
    try:
        with accounts._write(conn):
            with _lock(path):
                document, etag = _read_current(conn, path)
                next_id = max(
                    [p["id"] for p in document["accounts"]]
                    + [p["id"] for p in accounts.list_history_accounts(conn)] + [0]
                ) + 1
                return {"document": document, "etag": etag, "next_id": next_id}
    except OSError:
        raise accounts.AccountError("Cannot read or lock the local account configuration", 503) from None
