#!/usr/bin/env python3
"""Add the lookup structures the news reader needs for indexed reads.

Creates, idempotently:

* ``article_public_ids(public_id TEXT PRIMARY KEY, link TEXT)`` plus a
  unique index on ``link`` -- lets ``community.news.get_article`` resolve a
  public id to a link in O(1) instead of hashing every row.
* Backfill of that table for articles from the last ``--days`` days (the
  reader only shows 30 days, so 90 days is a comfortable margin).
* ``idx_articles_region_status_published`` on
  ``articles(region, post_status, published_at DESC)``.

Write locks are kept short: the source links are read first, then each
batch of new mappings is committed in its own transaction, and rows that
are already mapped are never rewritten. The database is put in WAL mode
so readers are not blocked behind the backfill.

Usage:
    python add_news_perf_indexes.py [DB_PATH] [--db DB_PATH] [--dry-run]

Without a path, ``$POST_NEWS_DB`` is used. ``--dry-run`` only reports what
would happen and changes nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAPPING_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS article_public_ids("
    "public_id TEXT PRIMARY KEY, link TEXT)"
)
MAPPING_LINK_INDEX_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_article_public_ids_link "
    "ON article_public_ids(link)"
)
ARTICLES_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_articles_region_status_published "
    "ON articles(region, post_status, published_at DESC)"
)
ARTICLES_INDEX_NAME = "idx_articles_region_status_published"


def public_id(link: str) -> str:
    return hashlib.sha256(link.encode("utf-8")).hexdigest()


def resolve_db_path(args: argparse.Namespace) -> Path | None:
    raw = args.db or args.db_option or os.environ.get("POST_NEWS_DB") or ""
    if not raw:
        return None
    return Path(raw).expanduser()


def connect(path: Path, *, read_only: bool) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    else:
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def index_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)
    ).fetchone()
    return row is not None


def window_start(days: int) -> str:
    moment = datetime.now(timezone.utc) - timedelta(days=days)
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def report_plan(conn: sqlite3.Connection, path: Path, days: int) -> int:
    has_articles = table_exists(conn, "articles")
    has_mapping = table_exists(conn, "article_public_ids")
    has_index = index_exists(conn, ARTICLES_INDEX_NAME)
    print(f"database: {path}")
    print(f"dry-run: articles table={'yes' if has_articles else 'MISSING'}")
    print(f"dry-run: article_public_ids table={'exists' if has_mapping else 'would create'}")
    print(f"dry-run: {ARTICLES_INDEX_NAME}={'exists' if has_index else 'would create'}")
    if has_mapping:
        count = conn.execute("SELECT COUNT(*) FROM article_public_ids").fetchone()[0]
        print(f"dry-run: article_public_ids rows={count}")
    if has_articles:
        start = window_start(days)
        total = conn.execute(
            "SELECT COUNT(*) FROM articles WHERE published_at >= ?", (start,)
        ).fetchone()[0]
        print(f"dry-run: articles in last {days}d (published_at >= {start}): {total}")
    print("dry-run: no changes written")
    return 0


def apply_changes(conn: sqlite3.Connection, path: Path, days: int, batch_size: int) -> int:
    if not table_exists(conn, "articles"):
        print(f"error: no articles table in {path}", file=sys.stderr)
        return 2
    mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    print(f"database: {path} (journal_mode={mode})")
    conn.execute(MAPPING_TABLE_SQL)
    conn.execute(MAPPING_LINK_INDEX_SQL)
    conn.execute(ARTICLES_INDEX_SQL)
    print(f"ensured table article_public_ids and index {ARTICLES_INDEX_NAME}")

    start = window_start(days)
    links = [
        row[0]
        for row in conn.execute(
            "SELECT link FROM articles WHERE published_at >= ? "
            "AND link IS NOT NULL AND TRIM(link) <> '' ORDER BY published_at",
            (start,),
        ).fetchall()
    ]
    existing = {row[0] for row in conn.execute("SELECT link FROM article_public_ids").fetchall()}
    pending = [(public_id(link), link) for link in links if link not in existing]
    for offset in range(0, len(pending), batch_size):
        batch = pending[offset:offset + batch_size]
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                "INSERT OR IGNORE INTO article_public_ids(public_id, link) VALUES (?, ?)",
                batch,
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    print(
        f"backfill last {days}d: scanned={len(links)} "
        f"already_mapped={len(links) - len(pending)} inserted={len(pending)}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("db", nargs="?", default="", help="path to news.db")
    parser.add_argument("--db", dest="db_option", default="", help="path to news.db")
    parser.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    parser.add_argument("--days", type=int, default=90, help="backfill window in days (default 90)")
    parser.add_argument("--batch-size", type=int, default=1000, help="rows per write transaction")
    args = parser.parse_args(argv)
    if args.days < 1 or args.batch_size < 1:
        parser.error("--days and --batch-size must be >= 1")

    path = resolve_db_path(args)
    if path is None:
        if args.dry_run:
            print("dry-run: no database path given; would create article_public_ids, "
                  f"backfill last {args.days}d, and index {ARTICLES_INDEX_NAME}")
            print("dry-run: no changes written")
            return 0
        print("error: give a database path or set POST_NEWS_DB", file=sys.stderr)
        return 2
    if path.is_dir():
        print(f"error: {path} is a directory", file=sys.stderr)
        return 2
    if args.dry_run:
        if not path.exists():
            print(f"dry-run: {path} does not exist; would create article_public_ids, "
                  f"backfill last {args.days}d, and index {ARTICLES_INDEX_NAME}")
            print("dry-run: no changes written")
            return 0
        conn = connect(path, read_only=True)
        try:
            return report_plan(conn, path, args.days)
        finally:
            conn.close()
    if not path.exists():
        print(f"error: database not found: {path}", file=sys.stderr)
        return 2
    conn = connect(path, read_only=False)
    try:
        return apply_changes(conn, path, args.days, args.batch_size)
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
