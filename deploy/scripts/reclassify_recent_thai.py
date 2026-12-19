#!/usr/bin/env python3
"""Reclassify recent Thai articles using the upgraded 3-language taxonomy and hide definite noise.

Safe & idempotent:
- Re-evaluates recent `region='태국'` articles using both original and Korean titles/summaries.
- Only updates `category` and `categories` when they actually change.
- Non-destructively inserts definite `is_thai_noise_article()` hits into `hidden_links`.
- Defaults to dry-run; pass `--apply` to write changes.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pipeline import category_rules as taxonomy  # noqa: E402


def analyze_and_apply(db_path: Path, days: int = 30, apply: bool = False) -> dict:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(articles)").fetchall()}
        has_orig_source = "original_source" in columns
        has_orig_link = "original_link" in columns
        has_title_ko = "title_ko" in columns
        has_summary_ko = "summary_ko" in columns

        select_cols = [
            "link",
            "title",
            "summary",
            "source",
            "original_source" if has_orig_source else "'' AS original_source",
            "original_link" if has_orig_link else "'' AS original_link",
            "title_ko" if has_title_ko else "'' AS title_ko",
            "summary_ko" if has_summary_ko else "'' AS summary_ko",
            "category",
            "categories",
            "post_status" if "post_status" in columns else "'' AS post_status",
            "published_at",
        ]
        rows = conn.execute(
            f"SELECT {', '.join(select_cols)} FROM articles "
            "WHERE region = '태국' AND published_at >= ? "
            "AND NOT EXISTS (SELECT 1 FROM hidden_links h WHERE h.link = articles.link)",
            (cutoff,),
        ).fetchall()

        before_all = Counter()
        after_all = Counter()
        before_ready = Counter()
        after_ready = Counter()
        cat_updates: list[tuple[str, str, str]] = []
        noise_rows: list[tuple[str, str, str]] = []

        for r in rows:
            title = r["title"] or ""
            summary = r["summary"] or ""
            title_ko = r["title_ko"] or ""
            summary_ko = r["summary_ko"] or ""
            src = r["original_source"] or r["source"] or ""
            lnk = r["original_link"] or r["link"] or ""
            old_cat = (r["category"] or "").strip() or taxonomy.GENERIC_CATEGORY
            old_cats = (r["categories"] or "").strip()
            is_ready = (r["post_status"] in ("ready", "legacy")) and bool(title_ko.strip())

            before_all[old_cat] += 1
            if is_ready:
                before_ready[old_cat] += 1

            is_noise = (
                taxonomy.is_thai_noise_article(title, summary, src, lnk)
                or (title_ko and taxonomy.is_thai_noise_article(title_ko, summary_ko, src, lnk))
            )
            if is_noise:
                noise_rows.append((r["link"], title_ko or title, now_iso))
                continue

            combined = " ".join(part for part in (title, summary, title_ko, summary_ko) if part)
            new_list = taxonomy.classify_categories(text=combined, region="태국")
            new_cat = new_list[0]
            new_cats = taxonomy.join_categories(new_list)

            after_all[new_cat] += 1
            if is_ready:
                after_ready[new_cat] += 1

            if new_cat != old_cat or new_cats != old_cats:
                cat_updates.append((new_cat, new_cats, r["link"]))

        if apply:
            with conn:
                if cat_updates:
                    conn.executemany(
                        "UPDATE articles SET category = ?, categories = ? WHERE link = ?",
                        cat_updates,
                    )
                if noise_rows:
                    conn.executemany(
                        "INSERT OR IGNORE INTO hidden_links (link, title, hidden_at) VALUES (?, ?, ?)",
                        noise_rows,
                    )

        return {
            "days": days,
            "total_scanned": len(rows),
            "cat_updates": len(cat_updates),
            "noise_hidden": len(noise_rows),
            "noise_samples": [t[:80] for _, t, _ in noise_rows[:12]],
            "before_all": dict(before_all),
            "after_all": dict(after_all),
            "before_ready": dict(before_ready),
            "after_ready": dict(after_ready),
            "applied": apply,
        }
    finally:
        conn.close()


def _pct(counter: dict, key: str) -> str:
    tot = sum(counter.values())
    if not tot:
        return "0.0%"
    return f"{counter.get(key, 0)}/{tot} ({counter.get(key, 0) * 100.0 / tot:.1f}%)"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    res = analyze_and_apply(args.db, days=args.days, apply=args.apply)
    mode = "APPLIED" if res["applied"] else "DRY-RUN"
    print(f"[{mode}] window={res['days']}d scanned={res['total_scanned']} "
          f"reclassified={res['cat_updates']} noise_hidden={res['noise_hidden']}")
    print(f"  All Thai 일반:   {_pct(res['before_all'], '일반')} -> {_pct(res['after_all'], '일반')}")
    print(f"  Ready Thai 일반: {_pct(res['before_ready'], '일반')} -> {_pct(res['after_ready'], '일반')}")
    print("  Ready Thai breakdown (before -> after):")
    cats = sorted(set(res["before_ready"]) | set(res["after_ready"]))
    for c in cats:
        print(f"    {c:12s}: {res['before_ready'].get(c, 0):5d} -> {res['after_ready'].get(c, 0):5d}")
    if res["noise_samples"]:
        print("  Noise samples:")
        for s in res["noise_samples"]:
            print(f"    - {s}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
