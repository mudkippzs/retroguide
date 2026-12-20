"""Command-line entry point for headless catalog/schedule operations."""
from __future__ import annotations

import argparse
import json
import sys
import time

from .config import Config, DB_PATH
from .db import connect, init_db


def _progress(msg: str, cur: int, total: int) -> None:
    if total:
        pct = int(cur / total * 100)
        sys.stdout.write(f"\r  [{pct:3d}%] {cur}/{total}  {msg:<60}")
    else:
        sys.stdout.write(f"\r  {msg:<70}")
    sys.stdout.flush()
    if total and cur >= total:
        sys.stdout.write("\n")


def cmd_scan(args, cfg, conn):
    from .scan.indexer import Indexer
    t0 = time.time()
    stats = Indexer(conn, cfg).scan(_progress)
    print(f"\nScan done in {time.time()-t0:.1f}s: {stats}")


def cmd_probe(args, cfg, conn):
    from .scan.indexer import Indexer
    t0 = time.time()
    n = Indexer(conn, cfg).probe_pending(_progress, limit=args.limit)
    print(f"\nProbed {n} files in {time.time()-t0:.1f}s")


def cmd_reindex(args, cfg, conn):
    from .scan.indexer import Indexer
    t0 = time.time()
    stats = Indexer(conn, cfg).reindex_from_db(_progress)
    print(f"\nReindex done in {time.time()-t0:.1f}s: {stats}")


def cmd_enrich(args, cfg, conn):
    from .enrich.enricher import Enricher
    t0 = time.time()
    n = Enricher(conn, cfg).run(
        _progress, limit=args.limit, kind=args.kind, force=args.force)
    print(f"\nEnriched {n} titles in {time.time()-t0:.1f}s")


def cmd_schedule(args, cfg, conn):
    from .schedule.scheduler import Scheduler
    t0 = time.time()
    n = Scheduler(conn, cfg).build(_progress)
    print(f"\nScheduled {n} programs in {time.time()-t0:.1f}s")


def cmd_tag(args, cfg, conn):
    from .enrich.tagging import backfill
    t0 = time.time()
    n = backfill(conn, _progress)
    print(f"\nTagged {n} titles (franchise + holiday/mood) in {time.time()-t0:.1f}s")


def cmd_blurbs(args, cfg, conn):
    from .enrich.enricher import Enricher
    t0 = time.time()
    n = Enricher(conn, cfg).write_program_blurbs(_progress)
    print(f"\nWrote blurbs for {n} programs in {time.time()-t0:.1f}s")


def cmd_serve(args, cfg, conn):
    import time as _time

    from .stream import StreamServer
    port = args.port or cfg.stream.port
    if getattr(args, "bind", None):
        cfg.stream.bind = args.bind
    server = StreamServer(cfg, port=port)
    url = server.start()
    print(f"RetroGuide streaming on {url}")
    print("Open that address from any device on your LAN. Ctrl-C to stop.")
    try:
        while True:
            _time.sleep(3600)
    except KeyboardInterrupt:
        print("\nStopping...")
        server.stop()


def cmd_stats(args, cfg, conn):
    from . import repo
    def one(q):
        return conn.execute(q).fetchone()[0]
    n_files = one("SELECT COUNT(*) FROM media_files")
    n_probed = one("SELECT COUNT(*) FROM media_files WHERE probe_state='done'")
    n_series = one("SELECT COUNT(*) FROM titles WHERE kind='series'")
    n_movies = one("SELECT COUNT(*) FROM titles WHERE kind='movie'")
    n_eps = one("SELECT COUNT(*) FROM episodes")
    n_enriched = one(
        "SELECT COUNT(*) FROM titles WHERE enrich_state='done'")
    n_programs = one("SELECT COUNT(*) FROM programs")
    integrity = repo.catalog_integrity(conn)
    print(f"Database: {DB_PATH}")
    print(f"  media files    : {n_files}")
    print(f"  probed         : {n_probed}")
    print(f"  probe errors   : {integrity['probe_error']}")
    print(f"  missing paths  : {integrity['missing_paths']}")
    print(f"  series         : {n_series}")
    print(f"  movies         : {n_movies}")
    print(f"  movies no meta : {integrity['movies_no_overview']}")
    print(f"  episodes       : {n_eps}")
    print(f"  enriched titles: {n_enriched}")
    print(f"  programs       : {n_programs}")
    print(f"  unplayable     : {integrity['unplayable_programs']}")
    print("  buckets:")
    for row in conn.execute(
        "SELECT bucket, COUNT(*) c FROM titles GROUP BY bucket ORDER BY c DESC"
    ):
        print(f"     {row['bucket'] or '(none)':<18} {row['c']}")


def cmd_doctor(args, cfg, conn):
    """Integrity report with non-zero exit when thresholds are breached."""
    from . import repo
    stats = repo.catalog_integrity(conn)
    print(f"Database: {DB_PATH}")
    for k, v in stats.items():
        print(f"  {k:<22} {v}")
    # Fail when the guide would air dead air. Orphan probe-error rows that are
    # already unlinked from titles/episodes are a warning, not a hard fail.
    hard = stats["missing_paths"] + stats["unplayable_programs"]
    if hard:
        print(f"\nFAIL: {hard} integrity issue(s) — rescan/probe or rebuild schedule")
        return 1
    warns = []
    if stats["probe_error"]:
        warns.append(f"{stats['probe_error']} unreadable files (excluded from schedule)")
    if stats["movies_no_overview"]:
        warns.append(f"{stats['movies_no_overview']} movies lack overview — run enrich")
    if warns:
        print("\nWARN: " + "; ".join(warns))
    else:
        print("\nOK")
    return 0


def cmd_accounts(args, cfg, conn):
    """Local filesystem access is the sole profile administration authority."""
    from . import accounts
    action = args.account_action
    if action == "sync":
        from .account_file import sync
        result = sync(conn, args.file)
        print(json.dumps({"revision": result["document"]["revision"],
                          "accounts": len(result["document"]["accounts"])}))
    elif action == "list":
        print(json.dumps(accounts.list_history_accounts(conn), ensure_ascii=False, indent=2))
    elif action == "add":
        account_id = accounts.create_account(conn, args.name, args.role, args.avatar)
        print(json.dumps(accounts.get_account(conn, account_id), ensure_ascii=False))
    elif action == "update":
        accounts.update_account(
            conn, args.id, name=args.name, role=args.role, avatar=args.avatar
        )
        print(json.dumps(accounts.get_account(conn, args.id), ensure_ascii=False))
    elif action in ("enable", "disable"):
        accounts.set_enabled(conn, args.id, action == "enable")
        print(f"Account {args.id} {action}d")
    elif action == "archive":
        accounts.archive_account(conn, args.id)
        print(f"Account {args.id} archived; textual history retained")
    elif action == "reset-pin":
        accounts.reset_pin(conn, args.id)
        print(f"Account {args.id} PIN reset; next login requires PIN enrollment")
    elif action == "history":
        print(json.dumps(accounts.history(conn, args.id, args.limit, args.offset),
                         ensure_ascii=False, indent=2))


def cmd_kids_channels(args, cfg, conn):
    from . import accounts
    if args.kids_action == "list":
        print(json.dumps(accounts.list_kids_channels(conn), ensure_ascii=False))
    else:
        accounts.set_kids_channel(conn, args.slug, args.kids_action == "add")
        print(f"Kids channel designation {args.kids_action}: {args.slug}")


def _account_parsers(sub):
    """No PIN command-line arguments: enrollment/change belongs to login APIs."""
    from .accounts import DEFAULT_AVATAR
    ac = sub.add_parser("accounts", help="local-only profile administration")
    actions = ac.add_subparsers(dest="account_action", required=True)
    from .config import ACCOUNTS_PATH
    sync = actions.add_parser("sync", help="apply the authoritative local account JSON")
    sync.add_argument("--file", default=str(ACCOUNTS_PATH))
    actions.add_parser("list", help="list profiles, including disabled and archived")
    add = actions.add_parser("add", help="create a profile awaiting first-login PIN setup")
    add.add_argument("name")
    add.add_argument("--role", choices=("adult", "kid"), default="adult")
    add.add_argument("--avatar", default=DEFAULT_AVATAR)
    update = actions.add_parser("update", help="update profile text or role")
    update.add_argument("id", type=int)
    update.add_argument("--name")
    update.add_argument("--role", choices=("adult", "kid"))
    update.add_argument("--avatar")
    for action in ("enable", "disable", "archive", "reset-pin"):
        command = actions.add_parser(action)
        command.add_argument("id", type=int)
    review = actions.add_parser("history", help="review reported text-only playback history")
    review.add_argument("id", type=int)
    review.add_argument("--limit", type=int, default=200)
    review.add_argument("--offset", type=int, default=0,
                        help="skip already reviewed history rows")
    kc = sub.add_parser("kids-channels", help="explicit local-only kids channel designations")
    kids = kc.add_subparsers(dest="kids_action", required=True)
    kids.add_parser("list")
    for action in ("add", "remove"):
        command = kids.add_parser(action)
        command.add_argument("slug")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="retroguide", description="RetroGuide CLI")
    p.add_argument("--config", default=None, help="path to config.toml")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("scan", help="walk library roots and build the catalog")

    sp = sub.add_parser("probe", help="ffprobe pending files (durations/codecs)")
    sp.add_argument("--limit", type=int, default=None)

    sub.add_parser("reindex", help="rebuild titles/episodes from cached files (fast)")

    se = sub.add_parser("enrich", help="fetch metadata + write retro blurbs")
    se.add_argument("--limit", type=int, default=None)
    se.add_argument("--kind", choices=["series", "movie", "all"], default="all")
    se.add_argument("--force", action="store_true",
                    help="re-enrich titles already marked done (e.g. after enabling TMDB)")

    sub.add_parser("tag", help="tag franchises + holidays for special events")
    sub.add_parser("schedule", help="build the 7-day programming grid")
    sub.add_parser("blurbs", help="write retro-voice blurbs for scheduled programs")
    sub.add_parser("stats", help="show catalog statistics")
    sub.add_parser("doctor", help="catalog integrity check (exit 1 on problems)")

    sv = sub.add_parser("serve", help="stream the live channels to your LAN browser")
    sv.add_argument("--port", type=int, default=None)
    sv.add_argument("--bind", default=None, help="address to listen on (default: config stream.bind)")
    _account_parsers(sub)

    args = p.parse_args(argv)
    from .logsetup import setup_logging
    setup_logging(args.cmd or "cli")
    cfg = Config.load(args.config)
    conn = connect()
    init_db(conn)

    dispatch = {
        "scan": cmd_scan, "probe": cmd_probe, "reindex": cmd_reindex,
        "enrich": cmd_enrich, "tag": cmd_tag, "schedule": cmd_schedule,
        "blurbs": cmd_blurbs, "stats": cmd_stats, "doctor": cmd_doctor,
        "serve": cmd_serve,
        "accounts": cmd_accounts, "kids-channels": cmd_kids_channels,
    }
    from .accounts import AccountError
    try:
        rc = dispatch[args.cmd](args, cfg, conn)
        return int(rc or 0)
    except AccountError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
