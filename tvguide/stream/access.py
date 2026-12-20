"""Shared viewer access policy, independent of transport and UI preferences.

Kids may access only explicitly designated channels and media actually present
on their schedules. A series appearing on a kids channel does not authorize
every episode of that series. Existing category labels are never authority.
"""
from __future__ import annotations

from .. import accounts, repo


def allowed_channels(conn, account) -> list:
    return [c for c in repo.list_channels(conn)
            if accounts.channel_allowed(conn, account, c.slug)]


def allowed_program(conn, account, program) -> bool:
    if program is None:
        return False
    channel = conn.execute("SELECT slug FROM channels WHERE id=?",
                           (program.channel_id,)).fetchone()
    return bool(channel and accounts.channel_allowed(conn, account, channel["slug"]))


def allowed_key(conn, account, key: str) -> bool:
    """Recheck current account state and content permissions on every request."""
    if not isinstance(key, str):
        return False
    kind, sep, raw = key.partition(":")
    if not sep or kind not in ("ep", "film") or not raw.isdigit():
        return False
    current = accounts.get_account(conn, account["id"]) if account else None
    if not current or not current.get("enabled", True) or current.get("archived_at"):
        return False
    if current["role"] == "adult":
        return True
    field = "episode_id" if kind == "ep" else "title_id"
    extra = "" if kind == "ep" else " AND p.episode_id IS NULL"
    rows = conn.execute(
        f"SELECT DISTINCT c.slug FROM programs p JOIN channels c "
        f"ON c.id=p.channel_id WHERE p.{field}=?{extra}", (int(raw),))
    return any(accounts.channel_allowed(conn, current, r["slug"]) for r in rows)


def play_info(conn, key: str):
    kind, _, raw = key.partition(":")
    try:
        ident = int(raw)
    except (ValueError, TypeError):
        return None
    if kind == "ep":
        return repo.episode_play_info(conn, ident)
    if kind == "film":
        return repo.film_play_info(conn, ident)
    return None


def series_detail(conn, account, title_id: int):
    detail = repo.series_detail(conn, title_id)
    if detail is None:
        return None
    seasons = []
    for season in detail["seasons"]:
        episodes = []
        for episode in season["episodes"]:
            key = repo.episode_key(episode["id"])
            if not allowed_key(conn, account, key):
                continue
            pos = accounts.get_watch(conn, account["id"], key)
            episode["watched"] = bool(pos and repo.is_watched(*pos))
            episode["position"] = pos[0] if pos and not episode["watched"] else None
            episodes.append(episode)
        if episodes:
            seasons.append(dict(season, episodes=episodes))
    if not seasons:
        return None
    return dict(detail, seasons=seasons)


def catalog(conn, account) -> dict:
    series = []
    for item in repo.catalog_series(conn):
        detail = series_detail(conn, account, item["id"])
        if detail is None:
            continue
        episodes = [e for s in detail["seasons"] for e in s["episodes"]]
        item.update(n_episodes=len(episodes),
                    n_playable=sum(bool(e["playable"]) for e in episodes),
                    n_watched=sum(bool(e["watched"]) for e in episodes))
        series.append(item)
    movies = []
    for item in repo.catalog_movies(conn):
        key = repo.film_key(item["id"])
        if not allowed_key(conn, account, key):
            continue
        pos = accounts.get_watch(conn, account["id"], key)
        item["watched"] = bool(pos and repo.is_watched(*pos))
        item["position"] = pos[0] if pos and not item["watched"] else None
        movies.append(item)
    return {"series": series, "movies": movies}
