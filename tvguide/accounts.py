"""Local-administered profiles, PIN sessions and isolated text-only playback data.

The CLI/filesystem is the administrative boundary; none of the management helpers
is a viewer-web authorization API. Every initial login requires PIN enrollment
(`setup=True` explicitly); later login always verifies that PIN. Random sessions
are remembered for 30 days, never extended by activity, and only their SHA-256
digests are stored. A browser may discard its cookie earlier if not remembering.

PINs use the standard PBKDF2-HMAC-SHA256 primitive with per-PIN random salts.
History records reported playback/progress, not proof that somebody watched.
Archiving retains the profile and text history, but erases credentials/sessions.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import math
import re
import secrets
import sqlite3
import time


SESSION_SECONDS = 30 * 24 * 60 * 60
AUTH_WINDOW_SECONDS = 15 * 60
AUTH_LOCK_SECONDS = 15 * 60
AUTH_ACCOUNT_LIMIT = 5
AUTH_CLIENT_LIMIT = 20
PIN_ITERATIONS = 600_000
MAX_PROGRESS_SECONDS = 7 * 24 * 60 * 60
DEFAULT_AVATAR = "📺"
_PUBLIC = (
    "id, name, avatar, role, enabled, created_at, archived_at, pin_hash IS NOT NULL AS pin_set,"
    "(SELECT value FROM account_customization WHERE account_id=accounts.id) AS customization"
)


class AccountError(ValueError):
    """A safe, PIN-free error suitable for displaying at an API boundary."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@contextmanager
def _write(conn: sqlite3.Connection):
    """Serialize checks with writes, while respecting callers' transactions."""
    nested = conn.in_transaction
    conn.execute("SAVEPOINT account_write" if nested else "BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if nested:
            conn.execute("ROLLBACK TO account_write")
            conn.execute("RELEASE account_write")
        else:
            conn.rollback()
        raise
    else:
        conn.execute("RELEASE account_write") if nested else conn.commit()


def _text(value, label, maximum=256, *, empty=False):
    if not isinstance(value, str):
        raise AccountError(f"Invalid {label}")
    value = value.strip()
    if (not value and not empty) or len(value) > maximum or any(
        ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value
    ):
        raise AccountError(f"Invalid {label}")
    return value


def _id(account_id):
    if (isinstance(account_id, bool) or not isinstance(account_id, int)
            or not 1 <= account_id <= 2**63 - 1):
        raise AccountError("Invalid account ID")
    return account_id


def _pin(pin):
    if not isinstance(pin, str) or re.fullmatch(r"[0-9]{4,12}", pin) is None:
        raise AccountError("PIN must contain 4–12 digits")
    return pin


def _hash_pin(pin):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("ascii"), salt, PIN_ITERATIONS)
    return f"pbkdf2_sha256${PIN_ITERATIONS}${salt.hex()}${digest.hex()}"


def _verify_pin(pin, stored):
    try:
        _pin(pin)
        scheme, iterations, salt, digest = stored.split("$")
        if scheme != "pbkdf2_sha256" or int(iterations) != PIN_ITERATIONS:
            return False
        calculated = hashlib.pbkdf2_hmac(
            "sha256", pin.encode("ascii"), bytes.fromhex(salt), int(iterations)
        )
        return hmac.compare_digest(calculated, bytes.fromhex(digest))
    except (ValueError, AttributeError, TypeError):
        return False


def _public(row):
    if row is None:
        return None
    result = dict(row)
    result["enabled"] = bool(result["enabled"])
    result["pin_set"] = bool(result["pin_set"])
    result["customization"] = json.loads(result["customization"] or "{}")
    return result


def get_account(conn, account_id):
    """Return a secret-free profile, including disabled/archived state."""
    return _public(conn.execute(
        f"SELECT {_PUBLIC} FROM accounts WHERE id=?", (_id(account_id),)
    ).fetchone())


def list_profiles(conn):
    """The viewer chooser only exposes enabled, non-archived profiles."""
    return [_public(r) for r in conn.execute(
        f"SELECT {_PUBLIC} FROM accounts WHERE enabled=1 AND archived_at IS NULL ORDER BY id"
    )]


def list_history_accounts(conn):
    """Local admin/adult-review inventory, including archived textual profiles."""
    return [_public(r) for r in conn.execute(f"SELECT {_PUBLIC} FROM accounts ORDER BY id")]


def _active(conn, account_id):
    row = conn.execute("SELECT * FROM accounts WHERE id=?", (_id(account_id),)).fetchone()
    if row is None or not row["enabled"] or row["archived_at"] is not None:
        raise AccountError("Account is unavailable", 403)
    return row


def create_account(conn, name, role="adult", avatar=DEFAULT_AVATAR):
    name = _text(name, "name", 80)
    avatar = _text(avatar, "avatar", 128)
    if role not in ("adult", "kid"):
        raise AccountError("Role must be adult or kid")
    with _write(conn):
        from .account_file import require_legacy_admin
        require_legacy_admin(conn)
        return conn.execute(
            "INSERT INTO accounts(name,avatar,role,created_at) VALUES(?,?,?,?)",
            (name, avatar, role, time.time()),
        ).lastrowid


def update_account(conn, account_id, *, name=None, role=None, avatar=None):
    """Local administration only; role changes revoke every remembered session."""
    values = {}
    if name is not None:
        values["name"] = _text(name, "name", 80)
    if avatar is not None:
        values["avatar"] = _text(avatar, "avatar", 128)
    if role is not None:
        if role not in ("adult", "kid"):
            raise AccountError("Role must be adult or kid")
        values["role"] = role
    with _write(conn):
        from .account_file import require_legacy_admin
        require_legacy_admin(conn)
        row = _manageable(conn, account_id)
        if values:
            conn.execute(
                f"UPDATE accounts SET {','.join(k + '=?' for k in values)} WHERE id=?",
                (*values.values(), account_id),
            )
        if role is not None and role != row["role"]:
            _revoke(conn, account_id)


def _manageable(conn, account_id):
    row = get_account(conn, account_id)
    if row is None:
        raise AccountError("Account not found", 404)
    if row["archived_at"] is not None:
        raise AccountError("Account is archived", 409)
    return row


def _revoke(conn, account_id):
    conn.execute("DELETE FROM account_sessions WHERE account_id=?", (account_id,))


def set_enabled(conn, account_id, enabled):
    if not isinstance(enabled, bool):
        raise AccountError("Enabled must be a boolean")
    with _write(conn):
        from .account_file import require_legacy_admin
        require_legacy_admin(conn)
        _manageable(conn, account_id)
        conn.execute("UPDATE accounts SET enabled=? WHERE id=?", (int(enabled), account_id))
        if not enabled:
            _revoke(conn, account_id)


def archive_account(conn, account_id):
    """Idempotent soft deletion; textual history and progress stay attributed."""
    with _write(conn):
        from .account_file import require_legacy_admin
        require_legacy_admin(conn)
        row = get_account(conn, account_id)
        if row is None:
            raise AccountError("Account not found", 404)
        conn.execute(
            "UPDATE accounts SET enabled=0,pin_hash=NULL,archived_at=COALESCE(archived_at,?) "
            "WHERE id=?", (time.time(), account_id),
        )
        _revoke(conn, account_id)


def reset_pin(conn, account_id):
    """Local recovery only. The next login must explicitly enroll a new PIN."""
    from .account_file import flush_pending, stage_pin
    with _write(conn):
        _manageable(conn, account_id)
        stage_pin(conn, account_id, None)
        conn.execute("UPDATE accounts SET pin_hash=NULL WHERE id=?", (account_id,))
        _revoke(conn, account_id)
        conn.execute("DELETE FROM account_auth_attempts WHERE scope=?", (f"account:{account_id}",))
    if not conn.in_transaction:
        flush_pending(conn)


def _scopes(account_id, client_key):
    if not isinstance(client_key, str) or len(client_key) > 1024:
        raise AccountError("Invalid client identity")
    return [
        (f"account:{account_id}", AUTH_ACCOUNT_LIMIT),
        ("client:" + hashlib.sha256(client_key.encode()).hexdigest(), AUTH_CLIENT_LIMIT),
    ]


def _blocked(conn, scopes, now):
    for scope, _ in scopes:
        row = conn.execute(
            "SELECT blocked_until FROM account_auth_attempts WHERE scope=?", (scope,)
        ).fetchone()
        if row and row["blocked_until"] > now:
            return True
    return False


def _failed(conn, scopes, now):
    for scope, limit in scopes:
        row = conn.execute(
            "SELECT * FROM account_auth_attempts WHERE scope=?", (scope,)
        ).fetchone()
        fresh = row is None or now - row["window_start"] >= AUTH_WINDOW_SECONDS
        failures = 1 if fresh else row["failures"] + 1
        window_start = now if fresh else row["window_start"]
        blocked_until = now + AUTH_LOCK_SECONDS if failures >= limit else 0
        conn.execute(
            "INSERT INTO account_auth_attempts(scope,failures,window_start,blocked_until) "
            "VALUES(?,?,?,?) ON CONFLICT(scope) DO UPDATE SET failures=excluded.failures,"
            "window_start=excluded.window_start,blocked_until=excluded.blocked_until",
            (scope, failures, window_start, blocked_until),
        )


def authenticate(conn, account_id, pin, setup=False, client_key=""):
    """Enroll atomically or verify a PIN, then return a new raw bearer token.

    The server supplies a stable client key (e.g. peer IP, not a request-chosen
    header). Failures consume independent account and client budgets, including
    malformed/first-enrollment attempts. Errors are raised *after* committing the
    failure counter. Call with no outer transaction for durable auth throttling.
    """
    from .account_file import flush_pending, stage_pin
    _id(account_id)
    if not isinstance(setup, bool):
        raise AccountError("Setup must be a boolean")
    scopes = _scopes(account_id, client_key)
    error = None
    token = None
    with _write(conn):
        now = time.time()
        if _blocked(conn, scopes, now):
            error = AccountError("Too many PIN attempts; try again later", 429)
        else:
            try:
                row = _active(conn, account_id)
                _pin(pin)
                if row["pin_hash"] is None:
                    if not setup:
                        raise AccountError("PIN setup required", 409)
                    stage_pin(conn, account_id, pin)
                    conn.execute(
                        "UPDATE accounts SET pin_hash=? WHERE id=? AND pin_hash IS NULL",
                        (_hash_pin(pin), account_id),
                    )
                elif setup:
                    raise AccountError("PIN is already set; sign in normally", 409)
                elif not _verify_pin(pin, row["pin_hash"]):
                    raise AccountError("Incorrect PIN", 401)
            except AccountError as exc:
                _failed(conn, scopes, now)
                error = exc
            else:
                token = secrets.token_urlsafe(32)
                conn.execute("DELETE FROM account_sessions WHERE expires_at<=?", (now,))
                conn.execute(
                    "INSERT INTO account_sessions(token_hash,account_id,created_at,expires_at) "
                    "VALUES(?,?,?,?)",
                    (_token_hash(token), account_id, now, now + SESSION_SECONDS),
                )
                conn.execute(
                    "DELETE FROM account_auth_attempts WHERE scope=?", (scopes[0][0],)
                )
    if error:
        raise error
    if not conn.in_transaction:
        flush_pending(conn)
    return token


def _token_hash(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def session_account(conn, token):
    if not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None:
        return None
    row = conn.execute(
        "SELECT account_id FROM account_sessions WHERE token_hash=? AND expires_at>?",
        (_token_hash(token), time.time()),
    ).fetchone()
    if row is None:
        return None
    account = get_account(conn, row["account_id"])
    if not account or not account["enabled"] or account["archived_at"] is not None:
        return None
    return account


def logout(conn, token):
    if not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None:
        return
    with _write(conn):
        conn.execute("DELETE FROM account_sessions WHERE token_hash=?", (_token_hash(token),))


def change_pin(conn, account_id, old_pin, new_pin):
    """Verify the current PIN with the account throttle; revoke all sessions."""
    from .account_file import flush_pending, stage_pin
    _id(account_id)
    scopes = [(f"account:{account_id}", AUTH_ACCOUNT_LIMIT)]
    error = None
    with _write(conn):
        now = time.time()
        if _blocked(conn, scopes, now):
            error = AccountError("Too many PIN attempts; try again later", 429)
        else:
            try:
                row = _active(conn, account_id)
                if not _verify_pin(old_pin, row["pin_hash"]):
                    raise AccountError("Incorrect PIN", 401)
                _pin(new_pin)
            except AccountError as exc:
                _failed(conn, scopes, now)
                error = exc
            else:
                stage_pin(conn, account_id, new_pin)
                conn.execute(
                    "UPDATE accounts SET pin_hash=? WHERE id=?", (_hash_pin(new_pin), account_id)
                )
                _revoke(conn, account_id)
                conn.execute("DELETE FROM account_auth_attempts WHERE scope=?", (scopes[0][0],))
    if error:
        raise error
    if not conn.in_transaction:
        flush_pending(conn)


def _slug(slug):
    slug = _text(slug, "channel", 128)
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", slug) is None:
        raise AccountError("Invalid channel")
    return slug


def channel_allowed(conn, account_dict, slug):
    """Re-read state so stale public dictionaries cannot bypass disable/archive."""
    try:
        slug = _slug(slug)
        account = get_account(conn, account_dict["id"])
    except (AccountError, KeyError, TypeError):
        return False
    if not account or not account["enabled"] or account["archived_at"] is not None:
        return False
    if account["role"] == "adult":
        return True
    return conn.execute(
        "SELECT 1 FROM kids_channels WHERE channel_slug=?", (slug,)
    ).fetchone() is not None


def set_kids_channel(conn, slug, enabled):
    """Local operator designation only; never inferred from channel branding."""
    slug = _slug(slug)
    if not isinstance(enabled, bool):
        raise AccountError("Enabled must be a boolean")
    with _write(conn):
        from .account_file import require_legacy_admin
        require_legacy_admin(conn)
        if enabled:
            conn.execute("INSERT OR IGNORE INTO kids_channels(channel_slug) VALUES(?)", (slug,))
        else:
            conn.execute("DELETE FROM kids_channels WHERE channel_slug=?", (slug,))


def list_kids_channels(conn):
    return [r["channel_slug"] for r in conn.execute(
        "SELECT channel_slug FROM kids_channels ORDER BY channel_slug"
    )]


def _progress(position, duration):
    values = []
    for value in (position, duration):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AccountError("Invalid playback progress")
        try:
            value = float(value)
        except (OverflowError, ValueError):
            raise AccountError("Invalid playback progress") from None
        if not math.isfinite(value) or not 0 <= value <= MAX_PROGRESS_SECONDS:
            raise AccountError("Invalid playback progress")
        values.append(value)
    position, duration = values
    return (min(position, duration) if duration else position), duration


def get_watch(conn, account_id, key):
    _active(conn, account_id)
    key = _text(key, "playback key", 256)
    row = conn.execute(
        "SELECT position,duration FROM account_watch_positions WHERE account_id=? AND key=?",
        (account_id, key),
    ).fetchone()
    return (row["position"], row["duration"]) if row else None


def _set_watch(conn, account_id, key, position, duration, now):
    conn.execute(
        "INSERT INTO account_watch_positions(account_id,key,position,duration,updated_at) "
        "VALUES(?,?,?,?,?) ON CONFLICT(account_id,key) DO UPDATE SET "
        "position=excluded.position,duration=excluded.duration,updated_at=excluded.updated_at",
        (account_id, key, position, duration, now),
    )


def set_watch(conn, account_id, key, pos, duration):
    key = _text(key, "playback key", 256)
    pos, duration = _progress(pos, duration)
    with _write(conn):
        _active(conn, account_id)
        _set_watch(conn, account_id, key, pos, duration, time.time())


def record_history(conn, account_id, key, title="", subtitle="", channel_slug=None,
                   position=0, duration=0, event="client_progress", playback_id=None):
    """Upsert one textual row per account/playback/key.

    Supply a fresh playback_id for each playback session. Omitted IDs coalesce
    reports for the same key; no media is copied or referenced by a foreign key.
    Event is descriptive evidence only and must be fixed by the server, not trusted
    as a claim of verified viewing. Only ``client_progress`` / ``server_progress``
    update resume and last reported progress. Evidence-only observations such as
    ``media_served`` must not reset a resume position to their default zero.
    Concurrent writes reject disabled accounts within the write transaction.
    """
    key = _text(key, "playback key", 256)
    playback_id = key if playback_id is None else _text(playback_id, "playback ID", 256)
    title = _text(title, "title", 512, empty=True)
    subtitle = _text(subtitle, "subtitle", 512, empty=True)
    event = _text(event, "event", 64)
    is_progress = event in ("client_progress", "server_progress")
    if channel_slug is not None:
        channel_slug = _slug(channel_slug)
    position, duration = _progress(position, duration)
    with _write(conn):
        _active(conn, account_id)
        now = time.time()
        conn.execute(
            "INSERT INTO watch_history(account_id,key,playback_id,title,subtitle,channel_slug,"
            "position,duration,event,evidence,started_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(account_id,playback_id,key) DO UPDATE SET "
            "title=CASE WHEN excluded.title='' THEN watch_history.title ELSE excluded.title END,"
            "subtitle=CASE WHEN excluded.subtitle='' THEN watch_history.subtitle ELSE excluded.subtitle END,"
            "channel_slug=COALESCE(excluded.channel_slug,watch_history.channel_slug),"
            "position=CASE WHEN ? THEN excluded.position ELSE watch_history.position END,"
            "duration=CASE WHEN ? THEN excluded.duration ELSE watch_history.duration END,"
            "event=excluded.event,"
            "updated_at=excluded.updated_at",
            (account_id, key, playback_id, title, subtitle, channel_slug, position, duration, event,
             "reported_playback_not_verified_viewing", now, now, is_progress, is_progress),
        )
        if is_progress:
            _set_watch(conn, account_id, key, position, duration, now)


def history(conn, account_id, limit=200, offset=0, *, before_id=None):
    """Text-only review remains available after disabling or archiving a profile."""
    if get_account(conn, account_id) is None:
        raise AccountError("Account not found", 404)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise AccountError("History limit must be between 1 and 1000")
    if (isinstance(offset, bool) or not isinstance(offset, int)
            or not 0 <= offset <= 2**31 - 1):
        raise AccountError("Invalid history offset")
    clause = ""
    params = [account_id]
    if before_id is not None:
        _id(before_id)
        clause = " AND id<?"
        params.append(before_id)
    params.extend((limit, offset))
    return [dict(r) for r in conn.execute(
        "SELECT * FROM watch_history WHERE account_id=?" + clause +
        " ORDER BY id DESC LIMIT ? OFFSET ?", params,
    )]
