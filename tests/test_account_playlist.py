"""Account queues and snapshots must never fall back to global playlist state."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Barrier

import pytest

from helpers import add_movie, add_series
from tvguide.binge import account_playlist as scoped
from tvguide.binge import playlist


def _titles(conn, account_id):
    return [item.title_id for item in scoped.items(conn, account_id)]


def _dump(conn):
    return (
        [tuple(row) for row in conn.execute("SELECT * FROM playlists ORDER BY id")],
        [tuple(row) for row in conn.execute("SELECT * FROM playlist_items ORDER BY id")],
    )


def test_queues_expansion_and_legacy_are_isolated(tmp_db, media_root):
    first = add_movie(tmp_db, media_root, "First")
    second = add_movie(tmp_db, media_root, "Second")
    playlist.add(tmp_db, "film", first)
    playlist.save_as(tmp_db, "Shared name")
    legacy_queue_id = playlist.items(tmp_db)[0].id
    scoped.add(tmp_db, 1, "film", second)
    scoped.save_as(tmp_db, 1, "Shared name")
    scoped.remove(tmp_db, 1, legacy_queue_id)
    scoped.move(tmp_db, 1, legacy_queue_id, 1)

    assert _titles(tmp_db, 1) == [second]
    assert _titles(tmp_db, 2) == []
    assert [item.title_id for item in scoped.expand(tmp_db, 1)] == [second]
    assert scoped.expand(tmp_db, 2) == []
    assert scoped.list_saved(tmp_db, 2) == []
    with pytest.raises(KeyError):
        scoped.load(tmp_db, 2, "Shared name")
    scoped.delete_saved(tmp_db, 2, "Shared name")
    assert scoped.list_saved(tmp_db, 1)[0][0] == "Shared name"
    assert [item.title_id for item in playlist.items(tmp_db)] == [first]
    scoped.clear(tmp_db, 1)
    scoped.load(tmp_db, 1, "Shared name")
    assert _titles(tmp_db, 1) == [second]
    assert [item.title_id for item in playlist.items(tmp_db)] == [first]
    playlist.load(tmp_db, "Shared name")
    assert [item.title_id for item in playlist.items(tmp_db)] == [first]


def test_remove_move_and_shuffle_only_touch_own_queue(tmp_db, media_root):
    movies = [add_movie(tmp_db, media_root, f"Film {i}") for i in range(3)]
    for tid in movies:
        scoped.add(tmp_db, 1, "film", tid)
        scoped.add(tmp_db, 2, "film", tid)
    scoped.save_as(tmp_db, 1, "Protected snapshot")
    saved_id = tmp_db.execute(
        "SELECT i.id FROM playlist_items i JOIN playlists p ON p.id=i.playlist_id "
        "WHERE p.name LIKE '%saved:%' ORDER BY i.id").fetchone()["id"]
    own = scoped.items(tmp_db, 1)
    other = scoped.items(tmp_db, 2)
    scoped.remove(tmp_db, 1, other[0].id)
    scoped.move(tmp_db, 1, other[0].id, -1)
    scoped.remove(tmp_db, 1, saved_id)
    scoped.move(tmp_db, 1, saved_id, 1)
    scoped.move(tmp_db, 1, own[2].id, -100)
    assert _titles(tmp_db, 1) == [movies[2], movies[0], movies[1]]
    scoped.shuffle(tmp_db, 1)
    assert sorted(_titles(tmp_db, 1)) == sorted(movies)
    assert scoped.items(tmp_db, 2) == other
    assert scoped.list_saved(tmp_db, 1)[0][1] == 3
    scoped.remove(tmp_db, 1, own[0].id)
    assert len(scoped.items(tmp_db, 1)) == 2
    scoped.clear(tmp_db, 1)
    assert scoped.items(tmp_db, 1) == []
    assert scoped.items(tmp_db, 2) == other


def test_saved_names_collisions_replacement_and_deletion(tmp_db, media_root):
    first = add_movie(tmp_db, media_root, "First")
    second = add_movie(tmp_db, media_root, "Second")
    names = ["Friday", "雪 / 100%:🥳", "a/b", "a%2Fb", "saved:Friday"]
    for account_id, tid in [(1, first), (11, second)]:
        scoped.add(tmp_db, account_id, "film", tid)
        for name in names:
            scoped.save_as(tmp_db, account_id, name)
        assert {name for name, _, _ in scoped.list_saved(tmp_db, account_id)} == set(names)
        assert all(n == 1 and created > 0
                   for _, n, created in scoped.list_saved(tmp_db, account_id))
    scoped.clear(tmp_db, 1)
    scoped.add(tmp_db, 1, "film", second)
    scoped.save_as(tmp_db, 1, " Friday ")
    assert len(scoped.list_saved(tmp_db, 1)) == len(names)
    scoped.clear(tmp_db, 1)
    scoped.load(tmp_db, 1, " Friday ")
    assert _titles(tmp_db, 1) == [second]
    scoped.clear(tmp_db, 11)
    scoped.load(tmp_db, 11, "Friday")
    assert _titles(tmp_db, 11) == [second]
    scoped.delete_saved(tmp_db, 1, "Friday")
    scoped.delete_saved(tmp_db, 1, "Friday")  # Idempotent.
    assert "Friday" not in {name for name, _, _ in scoped.list_saved(tmp_db, 1)}
    assert "Friday" in {name for name, _, _ in scoped.list_saved(tmp_db, 11)}
    before = _dump(tmp_db)
    with pytest.raises(KeyError):
        scoped.load(tmp_db, 1, "Friday")
    assert _dump(tmp_db) == before


@pytest.mark.parametrize("name", ["", "  ", "__queue__", " __QUEUE__ ",
                                  "__account_2__:saved:Friday", "__ACCOUNT_1__:x", None])
@pytest.mark.parametrize("operation", [scoped.save_as, scoped.load, scoped.delete_saved])
def test_rejects_reserved_or_confusing_names(tmp_db, name, operation):
    before = _dump(tmp_db)
    with pytest.raises(ValueError):
        operation(tmp_db, 1, name)
    assert _dump(tmp_db) == before


@pytest.mark.parametrize("account_id", [0, -1, True, False, 1.0, "1", None])
def test_every_entrypoint_rejects_invalid_account_id(tmp_db, account_id):
    calls = [
        lambda: scoped.ensure_queue(tmp_db, account_id),
        lambda: scoped.items(tmp_db, account_id),
        lambda: scoped.expand(tmp_db, account_id),
        lambda: scoped.add(tmp_db, account_id, "film", 1),
        lambda: scoped.remove(tmp_db, account_id, 1),
        lambda: scoped.move(tmp_db, account_id, 1, 1),
        lambda: scoped.shuffle(tmp_db, account_id),
        lambda: scoped.clear(tmp_db, account_id),
        lambda: scoped.save_as(tmp_db, account_id, "Saved"),
        lambda: scoped.load(tmp_db, account_id, "Saved"),
        lambda: scoped.list_saved(tmp_db, account_id),
        lambda: scoped.delete_saved(tmp_db, account_id, "Saved"),
        lambda: scoped.theme_random(tmp_db, account_id),
    ]
    before = _dump(tmp_db)
    for call in calls:
        with pytest.raises(ValueError):
            call()
    assert _dump(tmp_db) == before


def test_saved_listing_uses_literal_prefix_and_canonical_encoding(tmp_db):
    for name in [
        "__account_1__:saved:Good%20name",
        "__account_11__:saved:Other",
        "xxaccountx1xx:saved:Wildcard match",
        "__account_1__:saved:%FF",
        "__account_1__:saved:%zz",
        "__account_1__:saved:%61",
        "__account_1__:saved:__queue__",
        "__account_1__:saved:",
        "__account_1__:__queue__",
        "Legacy",
    ]:
        tmp_db.execute("INSERT INTO playlists(name,created_at) VALUES(?,1)", (name,))
    assert scoped.list_saved(tmp_db, 1) == [("Good name", 0, 1)]


@pytest.mark.parametrize("isolation_level", [None, ""])
@pytest.mark.parametrize("operation", ["save", "load"])
def test_replace_failure_rolls_back_every_row(tmp_db, media_root, isolation_level, operation):
    first, second, third = [
        add_movie(tmp_db, media_root, f"Film {i}") for i in range(3)]
    scoped.add(tmp_db, 1, "film", first)
    scoped.save_as(tmp_db, 1, "Snapshot")
    scoped.clear(tmp_db, 1)
    scoped.add(tmp_db, 1, "film", second)
    scoped.add(tmp_db, 1, "film", third)
    if operation == "load":
        scoped.save_as(tmp_db, 1, "Snapshot")
        scoped.clear(tmp_db, 1)
        scoped.add(tmp_db, 1, "film", first)
    qid = scoped.ensure_queue(tmp_db, 1)
    target = qid if operation == "load" else tmp_db.execute(
        "SELECT id FROM playlists WHERE name='__account_1__:saved:Snapshot'").fetchone()["id"]
    tmp_db.execute(
        f"CREATE TRIGGER fail_copy BEFORE INSERT ON playlist_items "
        f"WHEN NEW.playlist_id={target} AND NEW.title_id={third} "
        "BEGIN SELECT RAISE(ABORT, 'copy failed'); END")
    tmp_db.commit()
    tmp_db.isolation_level = isolation_level
    if isolation_level is not None:
        tmp_db.execute("BEGIN")
        tmp_db.execute("INSERT INTO meta(key,value) VALUES('outer','keep')")
    before = _dump(tmp_db)
    in_transaction = tmp_db.in_transaction
    with pytest.raises(sqlite3.IntegrityError, match="copy failed"):
        if operation == "save":
            scoped.save_as(tmp_db, 1, "Snapshot")
        else:
            scoped.load(tmp_db, 1, "Snapshot")
    assert _dump(tmp_db) == before
    assert tmp_db.in_transaction == in_transaction
    if in_transaction:
        assert tmp_db.execute("SELECT value FROM meta WHERE key='outer'").fetchone()[0] == "keep"


def test_success_does_not_commit_outer_transaction(tmp_db, media_root):
    tid = add_movie(tmp_db, media_root, "Film")
    tmp_db.commit()
    tmp_db.execute("BEGIN")
    scoped.add(tmp_db, 1, "film", tid)
    scoped.save_as(tmp_db, 1, "Snapshot")
    scoped.load(tmp_db, 1, "Snapshot")
    assert tmp_db.in_transaction
    tmp_db.rollback()
    assert _dump(tmp_db) == ([], [])


def test_missing_load_does_not_leave_new_queue(tmp_db):
    tmp_db.isolation_level = None
    with pytest.raises(KeyError):
        scoped.load(tmp_db, 1, "Missing")
    assert _dump(tmp_db) == ([], [])
    assert not tmp_db.in_transaction


def test_failed_initial_save_leaves_no_partial_snapshot(tmp_db, media_root):
    tid = add_movie(tmp_db, media_root, "Film")
    scoped.add(tmp_db, 1, "film", tid)
    qid = scoped.ensure_queue(tmp_db, 1)
    tmp_db.execute(
        f"CREATE TRIGGER fail_copy BEFORE INSERT ON playlist_items "
        f"WHEN NEW.playlist_id != {qid} "
        "BEGIN SELECT RAISE(ABORT, 'copy failed'); END")
    tmp_db.commit()
    tmp_db.isolation_level = None
    before = _dump(tmp_db)
    with pytest.raises(sqlite3.IntegrityError, match="copy failed"):
        scoped.save_as(tmp_db, 1, "New")
    assert _dump(tmp_db) == before
    assert scoped.list_saved(tmp_db, 1) == []
    assert not tmp_db.in_transaction


def test_theme_random_and_shared_helpers(tmp_db, media_root):
    movie = add_movie(tmp_db, media_root, "Horror", tags=["horror"])
    series = add_series(tmp_db, media_root, "Sitcom", "sitcom", 0,
                        seasons=2, eps_per_season=2)
    assert scoped.theme_random(tmp_db, 1, tag="horror", n=4) == 1
    assert scoped.theme_random(tmp_db, 2, bucket="sitcom", kind="episode", n=2) == 1
    assert _titles(tmp_db, 1) == [movie]
    assert _titles(tmp_db, 2) == [series]
    scoped.add(tmp_db, 1, "season", series, season=2)
    assert len(scoped.expand(tmp_db, 1)) == 3
    assert scoped.item_stats is playlist.item_stats
    assert scoped.next_index is playlist.next_index
    assert scoped.item_stats(tmp_db, scoped.items(tmp_db, 1)[1])[0] == 2
    with pytest.raises(ValueError, match="unknown item kind"):
        scoped.add(tmp_db, 1, "invalid", movie)


def test_concurrent_queue_creation_appends_and_saved_replacement(tmp_db, media_root):
    tid = add_movie(tmp_db, media_root, "Film")
    tmp_db.commit()
    path = tmp_db.execute("PRAGMA database_list").fetchone()["file"]
    barrier = Barrier(4)

    def worker(_):
        conn = sqlite3.connect(path, isolation_level=None, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            barrier.wait(timeout=10)
            for _ in range(5):
                scoped.add(conn, 1, "film", tid)
                scoped.save_as(conn, 1, "Shared")
            return scoped.ensure_queue(conn, 1)
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(worker, range(4)))
    assert len(set(ids)) == 1
    assert len(scoped.items(tmp_db, 1)) == 20
    positions = [row[0] for row in tmp_db.execute(
        "SELECT position FROM playlist_items WHERE playlist_id=? ORDER BY position",
        (ids[0],))]
    assert positions == list(range(20))
    assert [(name, n) for name, n, _ in scoped.list_saved(tmp_db, 1)] == [("Shared", 20)]
    scoped.load(tmp_db, 1, "Shared")
    assert _titles(tmp_db, 1) == [tid] * 20
    assert scoped.list_saved(tmp_db, 2) == []
