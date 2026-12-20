"""Account-isolated binge queues without changing the legacy playlist schema.

Internal names reserve ``__account_<positive integer>__:``. Queue names and
percent-encoded saved names occupy separate namespaces. Legacy/global lists are
never adopted. This module is for account-facing callers; ``playlist`` remains
the local operator API. Account existence/authentication belongs to the caller.
"""
from __future__ import annotations

from contextlib import contextmanager
from itertools import count
import sqlite3
import time
from urllib.parse import quote, unquote

from . import playlist
from .playlist import Item, QueueItem, item_stats as item_stats, next_index as next_index

_SAVEPOINTS = count()
_SAVED = "saved:"


def _prefix(account_id: int) -> str:
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("account_id must be a positive integer")
    return f"__account_{account_id}__:"


def _saved_name(account_id: int, name: str) -> str:
    prefix = _prefix(account_id)
    if not isinstance(name, str):
        raise ValueError("pick a real name for the playlist")
    name = name.strip()
    if (not name or name.casefold() == playlist.QUEUE_NAME
            or name.casefold().startswith("__account_")):
        raise ValueError("pick a non-reserved name for the playlist")
    return prefix + _SAVED + quote(name, safe="")


@contextmanager
def _atomic(conn: sqlite3.Connection):
    """Atomic in autocommit mode; never commit a caller's outer transaction."""
    name = f"account_playlist_{next(_SAVEPOINTS)}"
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException:
        conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
        conn.execute(f"RELEASE SAVEPOINT {name}")
        raise
    else:
        conn.execute(f"RELEASE SAVEPOINT {name}")


def ensure_queue(conn: sqlite3.Connection, account_id: int) -> int:
    """Create exactly one account queue, including concurrent first use."""
    name = _prefix(account_id) + playlist.QUEUE_NAME
    # Write first: inside a savepoint this also serializes read/replace work.
    conn.execute(
        "INSERT INTO playlists(name, created_at) VALUES(?, ?) "
        "ON CONFLICT(name) DO NOTHING", (name, time.time()))
    return int(conn.execute(
        "SELECT id FROM playlists WHERE name=?", (name,)).fetchone()["id"])


def items(conn: sqlite3.Connection, account_id: int) -> list[Item]:
    return playlist.items(conn, playlist_id=ensure_queue(conn, account_id))


def expand(conn: sqlite3.Connection, account_id: int) -> list[QueueItem]:
    return playlist.expand(conn, playlist_id=ensure_queue(conn, account_id))


def add(conn: sqlite3.Connection, account_id: int, kind: str, title_id: int,
        season: int | None = None, episode_id: int | None = None) -> None:
    with _atomic(conn):
        playlist.add(conn, kind, title_id, season, episode_id,
                     playlist_id=ensure_queue(conn, account_id))


def remove(conn: sqlite3.Connection, account_id: int, item_id: int) -> None:
    conn.execute(
        "DELETE FROM playlist_items WHERE id=? AND playlist_id=?",
        (item_id, ensure_queue(conn, account_id)))


def move(conn: sqlite3.Connection, account_id: int, item_id: int, delta: int) -> None:
    with _atomic(conn):
        playlist.move(conn, item_id, delta,
                      playlist_id=ensure_queue(conn, account_id))


def shuffle(conn: sqlite3.Connection, account_id: int) -> None:
    with _atomic(conn):
        playlist.shuffle(conn, playlist_id=ensure_queue(conn, account_id))


def clear(conn: sqlite3.Connection, account_id: int) -> None:
    playlist.clear(conn, playlist_id=ensure_queue(conn, account_id))


def _copy(conn: sqlite3.Connection, source: int, target: int) -> None:
    conn.execute(
        "INSERT INTO playlist_items(playlist_id, position, kind, title_id, "
        "season, episode_id) "
        "SELECT ?, position, kind, title_id, season, episode_id "
        "FROM playlist_items WHERE playlist_id=? ORDER BY position, id",
        (target, source))


def save_as(conn: sqlite3.Connection, account_id: int, name: str) -> None:
    """Atomically replace only this account's named snapshot."""
    internal_name = _saved_name(account_id, name)
    with _atomic(conn):
        qid = ensure_queue(conn, account_id)
        conn.execute(
            "INSERT INTO playlists(name, created_at) VALUES(?, ?) "
            "ON CONFLICT(name) DO UPDATE SET created_at=excluded.created_at",
            (internal_name, time.time()))
        pid = conn.execute(
            "SELECT id FROM playlists WHERE name=?", (internal_name,)).fetchone()["id"]
        playlist.clear(conn, playlist_id=pid)
        _copy(conn, qid, pid)


def load(conn: sqlite3.Connection, account_id: int, name: str) -> None:
    """Atomically replace this account's queue; missing names leave it intact."""
    internal_name = _saved_name(account_id, name)
    with _atomic(conn):
        qid = ensure_queue(conn, account_id)
        row = conn.execute(
            "SELECT id FROM playlists WHERE name=?", (internal_name,)).fetchone()
        if row is None:
            raise KeyError(name)
        playlist.clear(conn, playlist_id=qid)
        _copy(conn, row["id"], qid)


def list_saved(conn: sqlite3.Connection, account_id: int) -> list[tuple[str, int, float]]:
    prefix = _prefix(account_id) + _SAVED
    # Equality on the prefix is intentional: underscores are LIKE wildcards.
    rows = conn.execute(
        "SELECT p.name, p.created_at, COUNT(i.id) AS n "
        "FROM playlists p LEFT JOIN playlist_items i ON i.playlist_id=p.id "
        "WHERE substr(p.name, 1, ?)=? GROUP BY p.id "
        "ORDER BY p.created_at DESC, p.id DESC", (len(prefix), prefix)).fetchall()
    saved = []
    for row in rows:
        encoded = row["name"][len(prefix):]
        try:
            name = unquote(encoded, errors="strict")
            # Do not expose malformed/noncanonical internal names as user lists.
            if _saved_name(account_id, name) != row["name"]:
                continue
        except (ValueError, UnicodeError):
            continue
        saved.append((name, row["n"], row["created_at"]))
    return saved


def delete_saved(conn: sqlite3.Connection, account_id: int, name: str) -> None:
    conn.execute("DELETE FROM playlists WHERE name=?",
                 (_saved_name(account_id, name),))


def theme_random(conn: sqlite3.Connection, account_id: int, *,
                 tag: str | None = None, bucket: str | None = None,
                 kind: str = "film", n: int = 5) -> int:
    with _atomic(conn):
        return playlist.theme_random(
            conn, tag=tag, bucket=bucket, kind=kind, n=n,
            playlist_id=ensure_queue(conn, account_id))
