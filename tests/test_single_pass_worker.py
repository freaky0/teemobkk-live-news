"""Tests for single-pass full-article translation + summary and per-batch save."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from pipeline import codex_cli, full_article_worker
from server import live_news_dashboard as core


class SinglePassFullArticleTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.prev_db = core.DB_FILE
        core.DB_FILE = self.path
        core.init_db()
        with sqlite3.connect(self.path) as conn:
            full_article_worker.ensure_schema(conn)

    def tearDown(self):
        core.DB_FILE = self.prev_db
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.path + suffix)
            except OSError:
                pass

    def _insert_article(self, link: str, title: str, title_ko: str, body: str, post_status: str = "pending"):
        now_iso = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "INSERT INTO articles (link,title,title_ko,summary,summary_ko,source,source_type,"
                "region,category,priority,published_at,collected_at,full_text,post_status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (link, title, title_ko, "orig sum", "기존 목록 요약", "Bangkok Post", "news",
                 core.THAI_REGION, "태국 경제", 3, now_iso, now_iso, body, post_status),
            )
            conn.commit()

    def test_single_pass_translates_and_summarizes_in_one_call_and_skips_resummarize(self):
        body = (
            "The Bank of Thailand approved a 100 million baht relief package for southern flood victims "
            "and said households will receive direct transfers starting next week across three provinces. "
        ) * 5
        self._insert_article(
            "https://example.test/single-pass",
            "BoT approves 100 million baht flood relief",
            "태국중앙은행, 수해 피해 지원 1억 바트 승인",
            body,
        )
        fake_response = json.dumps({
            "summary": "태국중앙은행이 남부 수해 피해 가구를 위해 총 1억 바트 규모의 긴급 구호 패키지를 승인했으며 다음 주부터 3개 주에 순차 지급한다.",
            "full_text": (
                "태국중앙은행은 남부 수해 피해자들을 위해 1억 바트 규모의 구호 패키지를 승인했으며 "
                "다음 주부터 3개 주의 피해 가구에 직접 지원금을 이체할 것이라고 밝혔다. "
            ) * 5,
        }, ensure_ascii=False)

        with mock.patch.object(codex_cli, "complete", return_value=fake_response) as mock_llm:
            saved_tr = full_article_worker.translate_pending(limit=5)
            saved_sm = full_article_worker.summarize_pending(limit=5)

        self.assertEqual(saved_tr, 1)
        self.assertEqual(saved_sm, 0)
        # Exactly 1 LLM call for the entire article (body + grounded summary combined).
        self.assertEqual(mock_llm.call_count, 1)

        with sqlite3.connect(self.path) as conn:
            row = conn.execute(
                "SELECT full_text_ko, summary_ko, full_text_summary_hash, post_status "
                "FROM articles WHERE link=?",
                ("https://example.test/single-pass",),
            ).fetchone()
        self.assertIn("1억 바트", row[0])
        self.assertIn("긴급 구호 패키지", row[1])
        self.assertTrue(row[2])
        self.assertEqual(row[3], "ready")

    def test_single_pass_rejects_repetitive_summary_but_keeps_valid_body(self):
        body = (
            "Tourism arrivals in Phuket surged by 25 percent during the peak winter season as "
            "more direct flights opened from Seoul and European capitals. "
        ) * 5
        title_ko = "푸켓 성수기 관광객 25% 급증"
        self._insert_article(
            "https://example.test/bad-summary",
            "Phuket tourist arrivals surge 25 percent",
            title_ko,
            body,
        )
        fake_response = json.dumps({
            "summary": title_ko,
            "full_text": (
                "서울과 유럽 주요 도시에서 직항 노선이 확대되면서 겨울 성수기 푸켓 관광객이 25% 급증했다. "
            ) * 5,
        }, ensure_ascii=False)

        with mock.patch.object(codex_cli, "complete", return_value=fake_response):
            saved_tr = full_article_worker.translate_pending(limit=5)
        self.assertEqual(saved_tr, 1)

        with sqlite3.connect(self.path) as conn:
            row = conn.execute(
                "SELECT full_text_ko, summary_ko, full_text_summary_hash FROM articles WHERE link=?",
                ("https://example.test/bad-summary",),
            ).fetchone()
        self.assertIn("푸켓 관광객", row[0])
        # Old listing summary untouched and hash stays empty so summarizer repairs only summary.
        self.assertEqual(row[1], "기존 목록 요약")
        self.assertFalse(row[2])


if __name__ == "__main__":
    unittest.main()
