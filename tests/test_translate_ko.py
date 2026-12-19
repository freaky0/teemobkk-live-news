import json
import os
import sqlite3
import sys
import subprocess
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import live_news_dashboard as core
from pages.build import page_build
from server import econ_calendar
from deploy.scripts import collect_public
from tools import backfill_translations
from pipeline import codex_cli
from pipeline import translate_ko


def _echo_batch_items(messages):
    """Stand-in model for listing batches: echo every input item back in Korean."""
    payload = json.loads(messages[1]["content"])
    items = [
        {"id": item["id"], "title": f"한국 {item['title']}",
         "summary": f"요약 {item['summary']}"}
        for item in payload["items"]
    ]
    return json.dumps({"items": items}, ensure_ascii=False)


class TranslateOne(unittest.TestCase):
    def test_baht_magnitude_is_preserved_without_currency_conversion(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}):
            with patch.object(translate_ko, "_complete_with_codex", return_value='{"title":"최대 100억 원","summary":"보상 100억 원"}'):
                with patch.object(translate_ko, "_complete_with_deepseek", return_value='{"title":"최대 1억 바트","summary":"보상 1억 바트"}') as deepseek:
                    translated = translate_ko.translate_one(
                        "แจ้งเบาะแส รับรางวัลสูงสุด 100 ล้านบาท",
                        "ผู้แจ้งเบาะแสมีสิทธิ์รับเงิน 100 ล้านบาท",
                    )
        self.assertEqual(translated, {"title": "최대 1억 바트", "summary": "보상 1억 바트"})
        deepseek.assert_called_once()

    def test_changed_baht_magnitude_is_rejected(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}):
            with patch.object(translate_ko, "_complete_with_codex", return_value='{"title":"최대 100억 바트","summary":"보상 100억 바트"}'):
                with patch.object(translate_ko, "_complete_with_deepseek", return_value='{"title":"최대 100억 바트","summary":"보상 100억 바트"}'):
                    self.assertIsNone(translate_ko.translate_one(
                        "รับรางวัลสูงสุด 100 ล้านบาท", "รับเงิน 100 ล้านบาท"
                    ))

    def test_correct_baht_amount_can_include_won_estimate(self):
        translated = {"title": "최대 1억 바트(약 40억 원)", "summary": "보상 1억 바트(약 40억 원)"}
        self.assertTrue(translate_ko._preserves_currency_and_amounts(
            "최대 100 ล้านบาท", "보상 100 ล้านบาท", translated
        ))

    def test_compound_thai_billion_baht_amount_is_preserved(self):
        self.assertTrue(translate_ko._preserves_baht_amounts(
            "1 พันล้านบาท", "10억 바트"
        ))

    def test_compound_korean_baht_magnitude_is_preserved(self):
        self.assertTrue(translate_ko._preserves_baht_amounts(
            "150 ล้านบาท", "1억 5천만 바트"
        ))

    def test_converted_currency_translation_is_rejected(self):
        # translate_one is fail-open per article; the strict backfill gate lives in
        # translate_pending (see BackfillSafety), which fails closed on the same output.
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}):
            with patch.object(translate_ko.shutil, "which", return_value="/usr/local/bin/codex"):
                with patch.object(translate_ko, "_complete_with_codex", return_value='{"title":"100억 원","summary":"100억 원"}'):
                    with patch.object(translate_ko, "_complete_with_deepseek", return_value='{"title":"100억 원","summary":"100억 원"}') as deepseek:
                        self.assertIsNone(translate_ko.translate_one("100 ล้านบาท", "100 ล้านบาท"))
        self.assertEqual(deepseek.call_count, 1)

    def test_codex_adapter_imports_from_repository_root(self):
        from deploy import tg_push

        self.assertTrue(callable(tg_push.codex_complete_translation))

    def test_codex_subscription_is_tried_before_deepseek_fallback(self):
        expected = {"title": "번역 제목", "summary": "번역 요약"}
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}):
            with patch.object(translate_ko.shutil, "which", return_value="/usr/local/bin/codex"):
                with patch.object(translate_ko, "_complete_with_codex", return_value='{"title":"번역 제목","summary":"번역 요약"}') as codex, \
                     patch.object(translate_ko, "_complete_with_deepseek") as deepseek:
                    self.assertEqual(translate_ko.translate_one("Original", "Summary"), expected)
        codex.assert_called_once()
        deepseek.assert_not_called()

    def test_codex_failure_uses_deepseek_fallback(self):
        expected = {"title": "번역 제목", "summary": "번역 요약"}
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}):
            with patch.object(translate_ko.shutil, "which", return_value="/usr/local/bin/codex"):
                with patch.object(translate_ko, "_complete_with_codex", side_effect=RuntimeError("rate limited")), \
                     patch.object(translate_ko, "_complete_with_deepseek", return_value='{"title":"번역 제목","summary":"번역 요약"}') as deepseek:
                    self.assertEqual(translate_ko.translate_one("Original", "Summary"), expected)
        deepseek.assert_called_once()

    def test_explicit_codex_provider_never_uses_api_fallback(self):
        # TG_TRANSLATE_PROVIDER is not a sticky selector: with no DeepSeek key configured
        # a failed Codex request fails open instead of walking an API fallback.
        with patch.dict(os.environ, {"TG_TRANSLATE_PROVIDER": "openai-codex"}):
            os.environ.pop("DEEPSEEK_API_KEY", None)
            with patch.object(translate_ko.shutil, "which", return_value="/usr/local/bin/codex"):
                with patch.object(translate_ko, "_complete_with_codex", side_effect=RuntimeError("rate limited")) as codex, \
                     patch.object(translate_ko, "_complete_with_deepseek") as deepseek:
                    self.assertIsNone(translate_ko.translate_one("Original", "Summary"))
        codex.assert_called_once()
        deepseek.assert_not_called()

    def test_korean_card_uses_translation_and_has_an_original_toggle(self):
        html = page_build._seed_cards([{
            "title": "Market rises 2%", "title_ko": "시장이 2% 상승",
            "summary": "Funds bought BTC.", "summary_ko": "펀드가 비트코인을 매수했다.",
            "link": "https://example.test/story", "published_at": "2026-10-02T01:00:00Z",
            "source": "Example", "source_type": "news", "category": "시장·가격",
        }], False, "ko")
        self.assertIn("시장이 2% 상승", html)
        self.assertIn("원문 보기", html)
        self.assertIn("Market rises 2%", html)
        self.assertIn("Funds bought BTC.", html)
        self.assertNotIn('<span class="original-badge">원문</span>', html)

    def test_korean_untranslated_card_shows_original_badge_and_fallback_text(self):
        html = page_build._seed_cards([{
            "title": "US Treasury weighs new sanctions",
            "title_ko": "",
            "summary": "Officials are reviewing the proposal.",
            "summary_ko": "",
            "link": "https://example.test/story",
            "published_at": "2026-10-02T01:00:00Z",
            "source": "Example",
        }], False, "ko")
        self.assertIn('<span class="original-badge">원문</span>', html)
        self.assertIn(">US Treasury weighs new sanctions</a>", html)
        self.assertIn("Officials are reviewing the proposal.", html)

    def test_korean_publisher_stamp_changes_when_translations_are_backfilled(self):
        original = [{"link": "https://example.test/story", "title_ko": None, "summary_ko": None}]
        translated = [{"link": "https://example.test/story", "title_ko": "번역 제목", "summary_ko": "번역 요약"}]
        self.assertNotEqual(collect_public.digest_of(original), collect_public.digest_of(translated))

    def test_empty_translation_of_a_nonempty_summary_uses_fallback(self):
        expected = {"title": "번역 제목", "summary": "번역 요약"}
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}):
            with patch.object(translate_ko.shutil, "which", return_value="/usr/local/bin/codex"):
                with patch.object(translate_ko, "_complete_with_codex", return_value='{"title":"번역 제목","summary":""}'):
                    with patch.object(translate_ko, "_complete_with_deepseek", return_value='{"title":"번역 제목","summary":"번역 요약"}') as deepseek:
                        self.assertEqual(translate_ko.translate_one("Original", "A nonempty summary"), expected)
        deepseek.assert_called_once()

    def test_invalid_and_failed_translations_fail_open(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}):
            with patch.object(translate_ko.shutil, "which", return_value="/usr/local/bin/codex"):
                with patch.object(translate_ko, "_complete_with_codex", side_effect=RuntimeError("offline")), \
                     patch.object(translate_ko, "_complete_with_deepseek", side_effect=RuntimeError("offline")):
                    self.assertIsNone(translate_ko.translate_one("Original", "Summary"))
                with patch.object(translate_ko, "_complete_with_codex", return_value='not json'), \
                     patch.object(translate_ko, "_complete_with_deepseek", return_value='not json'):
                    self.assertIsNone(translate_ko.translate_one("Original", "Summary"))


class CalendarNameTranslation(unittest.TestCase):
    def setUp(self):
        self.old_cache = econ_calendar._NAME_TRANSLATION_CACHE.copy()
        econ_calendar._NAME_TRANSLATION_CACHE.clear()

    def tearDown(self):
        econ_calendar._NAME_TRANSLATION_CACHE.clear()
        econ_calendar._NAME_TRANSLATION_CACHE.update(self.old_cache)

    def _completed(self, output, returncode=0):
        return subprocess.CompletedProcess([], returncode, stdout=output, stderr="")

    def test_codex_runs_in_isolated_read_only_subscription_subprocess(self):
        name = "Federal Reserve Interest Rate Decision"
        output = json.dumps({"translations": [{"id": "event-0", "name_ko": "연준 금리 결정"}]}, ensure_ascii=False)
        with patch.object(econ_calendar.subprocess, "run", return_value=self._completed(output)) as run:
            self.assertEqual(econ_calendar.translate_event_names([name]), {name: "연준 금리 결정"})

        command = run.call_args.args[0]
        options = run.call_args.kwargs
        self.assertEqual(command[0], "/usr/local/bin/codex")
        self.assertEqual(command[1], "exec")
        self.assertIn("gpt-6-luna", command)
        self.assertIn("--ephemeral", command)
        self.assertIn("--sandbox", command)
        self.assertIn("read-only", command)
        self.assertNotIn("--ask-for-approval", command)
        # 021: the codex CLI rejects --ask-for-approval, so it is not passed
        self.assertIn("--skip-git-repo-check", command)
        self.assertEqual(command[-1], "-")
        self.assertFalse(options["shell"])
        self.assertTrue(options["capture_output"])
        self.assertEqual(options["timeout"], econ_calendar.CODEX_TIMEOUT_SECONDS)
        self.assertTrue(os.path.basename(options["cwd"]).startswith("teemo-econ-calendar-codex-"))
        self.assertNotEqual(os.path.realpath(options["cwd"]), os.path.realpath(Path(__file__).resolve().parents[1]))
        self.assertIn('"name": "Federal Reserve Interest Rate Decision"', options["input"])

    def test_timeout_leaves_translation_empty(self):
        name = "Consumer Price Index"
        with patch.object(econ_calendar.subprocess, "run", side_effect=subprocess.TimeoutExpired("codex", 45)):
            self.assertEqual(econ_calendar.translate_event_names([name]), {name: ""})

    def test_unavailable_codex_executable_leaves_translation_empty(self):
        name = "Consumer Price Index"
        with patch.object(econ_calendar.subprocess, "run", side_effect=FileNotFoundError("codex")):
            self.assertEqual(econ_calendar.translate_event_names([name]), {name: ""})

    def test_nonzero_exit_and_malformed_json_leave_translation_empty(self):
        name = "Consumer Price Index"
        valid = json.dumps({"translations": [{"id": "event-0", "name_ko": "소비자물가지수"}]}, ensure_ascii=False)
        with patch.object(econ_calendar.subprocess, "run", return_value=self._completed(valid, returncode=1)):
            self.assertEqual(econ_calendar.translate_event_names([name]), {name: ""})
        econ_calendar._NAME_TRANSLATION_CACHE.clear()
        with patch.object(econ_calendar.subprocess, "run", return_value=self._completed("not JSON")):
            self.assertEqual(econ_calendar.translate_event_names([name]), {name: ""})

    def test_missing_or_empty_translated_title_stays_blank(self):
        names = ["Consumer Price Index", "Federal Reserve Decision"]
        output = json.dumps({"translations": [
            {"id": "event-0", "name_ko": "  "},
            {"id": "event-99", "name_ko": "무시할 번역"},
        ]}, ensure_ascii=False)
        with patch.object(econ_calendar.subprocess, "run", return_value=self._completed(output)):
            self.assertEqual(econ_calendar.translate_event_names(names), {name: "" for name in names})

    def _source_patches(self, rows=None):
        if rows is None:
            rows = [{
                "gmt": "08:30", "eventName": "Nonfarm Payrolls", "country": "United States",
                "actual": "", "consensus": "", "previous": "",
            }]
        return (
            patch.object(econ_calendar, "fetch_day", return_value=rows),
            patch.object(econ_calendar, "fetch_earnings", return_value=[]),
            patch.object(econ_calendar.potus_schedule, "fetch", return_value=[]),
            patch.object(econ_calendar, "fed_funds_range", return_value=""),
        )

    def test_scheduled_write_persists_name_ko(self):
        with tempfile.TemporaryDirectory() as directory:
            output_path = os.path.join(directory, "calendar.json")
            patches = self._source_patches()
            with patches[0], patches[1], patches[2], patches[3], \
                 patch.object(econ_calendar, "translate_event_names", return_value={"Nonfarm Payrolls": "고용 보고서"}):
                self.assertGreater(econ_calendar.write(output_path), 0)
            with open(output_path, encoding="utf-8") as handle:
                payload = json.load(handle)
        events = [event for day in payload["days"] for event in day["events"]]
        self.assertTrue(events)
        self.assertTrue(all(event["name_ko"] == "고용 보고서" for event in events))

    def test_translation_exception_does_not_break_collect_and_saves_empty_names(self):
        patches = self._source_patches()
        with patches[0], patches[1], patches[2], patches[3], \
             patch.object(econ_calendar, "translate_event_names", side_effect=RuntimeError("offline")):
            payload = econ_calendar.collect(
                econ_calendar.datetime(2026, 10, 3, 12, tzinfo=econ_calendar.timezone.utc))
        events = [event for day in payload["days"] for event in day["events"]]
        self.assertTrue(events)
        self.assertTrue(all(event["name_ko"] == "" for event in events))

    def test_collect_collapses_case_and_ampersand_release_label_variants(self):
        rows = [
            {"gmt": "08:30", "eventName": "CPI Tokyo Ex Food & Energy", "country": "Japan",
             "actual": "", "consensus": "", "previous": ""},
            {"gmt": "08:30", "eventName": "cpi tokyo ex food and energy", "country": "Japan",
             "actual": "", "consensus": "", "previous": ""},
        ]
        patches = self._source_patches(rows)
        with patches[0], patches[1], patches[2], patches[3], \
             patch.object(econ_calendar, "translate_event_names", return_value={}):
            payload = econ_calendar.collect(
                econ_calendar.datetime(2026, 10, 3, 12, tzinfo=econ_calendar.timezone.utc))
        events = [event for day in payload["days"] for event in day["events"]
                  if event["country"] == "Japan" and "tokyo" in event["name"].casefold()]
        keys = [(event["date"], event["kst"], event["country"]) for event in events]
        self.assertEqual(len(events), 3)
        self.assertEqual(len(keys), len(set(keys)))


class PendingTranslations(unittest.TestCase):
    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.previous_db = core.DB_FILE
        core.DB_FILE = self.path
        core.init_db()
        core.insert_articles([{
            "link": "https://example.test/story", "title": "Market rises 2%", "summary": "Funds bought BTC.",
            "source": "Example", "source_type": "news", "region": core.GLOBAL_REGION,
            "category": "시장·가격", "published_at": core.datetime.now(core.timezone.utc).isoformat(),
        }])

    def tearDown(self):
        core.DB_FILE = self.previous_db
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.path + suffix)
            except OSError:
                pass

    def test_pending_translation_persists_success_and_leaves_original(self):
        with patch.object(codex_cli, "complete", return_value=json.dumps(
                {"items": [{"id": "0", "title": "시장이 2% 상승", "summary": "펀드가 비트코인을 매수했다."}]},
                ensure_ascii=False)) as complete:
            self.assertEqual(translate_ko.translate_pending(limit=5), 1)
        complete.assert_called_once()
        request = json.loads(complete.call_args.args[0][1]["content"])
        self.assertEqual(request["items"], [
            {"id": "0", "title": "Market rises 2%", "summary": "Funds bought BTC."}
        ])
        connection = sqlite3.connect(self.path)
        try:
            row = connection.execute("SELECT title, summary, title_ko, summary_ko FROM articles").fetchone()
        finally:
            connection.close()
        self.assertEqual(row, ("Market rises 2%", "Funds bought BTC.", "시장이 2% 상승", "펀드가 비트코인을 매수했다."))

    def test_pending_translation_failure_does_not_raise_or_change_original(self):
        with patch.object(codex_cli, "complete", side_effect=RuntimeError("provider down")):
            self.assertEqual(translate_ko.translate_pending(limit=5), 0)
        connection = sqlite3.connect(self.path)
        try:
            row = connection.execute(
                "SELECT title, title_ko, title_summary_attempted_at FROM articles").fetchone()
        finally:
            connection.close()
        self.assertEqual(row[0], "Market rises 2%")
        self.assertIsNone(row[1])
        # The failed attempt is stamped so the next collection cycle does not re-select it.
        self.assertIsNotNone(row[2])

    def test_retry_stamp_backs_off_scheduled_retranslation(self):
        with patch.object(codex_cli, "complete", side_effect=RuntimeError("provider down")) as complete:
            self.assertEqual(translate_ko.translate_pending(limit=5), 0)
        self.assertEqual(complete.call_count, 1)
        # Second scheduled run inside the retry window: the stamped row is not re-selected.
        with patch.object(codex_cli, "complete", return_value=json.dumps(
                {"items": [{"id": "0", "title": "시장이 2% 상승", "summary": "펀드가 비트코인을 매수했다."}]},
                ensure_ascii=False)) as complete:
            self.assertEqual(translate_ko.translate_pending(limit=5), 0)
        complete.assert_not_called()
        # Once the stamp is older than the retry window, the row is selectable again.
        stale = (datetime.now(timezone.utc)
                 - timedelta(minutes=translate_ko.LISTING_RETRY_MINUTES + 5)).isoformat()
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE articles SET title_summary_attempted_at = ?", (stale,))
            connection.commit()
        with patch.object(codex_cli, "complete", return_value=json.dumps(
                {"items": [{"id": "0", "title": "시장이 2% 상승", "summary": "펀드가 비트코인을 매수했다."}]},
                ensure_ascii=False)) as complete:
            self.assertEqual(translate_ko.translate_pending(limit=5), 1)
        complete.assert_called_once()

    def test_listing_batch_serves_a_full_page_in_one_call(self):
        links = [f"https://example.test/batch-{index:02d}" for index in range(10)]
        with sqlite3.connect(self.path) as connection:
            connection.executemany(
                "INSERT INTO articles (link,title,summary,source,source_type,region,category,priority,published_at,collected_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(link, f"Title {index}", f"Summary {index}", "Example", "news",
                  core.GLOBAL_REGION, "시장·가격", 3,
                  "2026-10-11T00:00:00+00:00", "2026-10-11T00:00:00+00:00")
                 for index, link in enumerate(links)],
            )
            connection.commit()
        with patch.object(codex_cli, "complete", side_effect=_echo_batch_items) as complete:
            self.assertEqual(translate_ko.translate_pending(limit=10), 10)
        # The token-saving contract: 10 articles share one call and one system prompt.
        complete.assert_called_once()
        request = json.loads(complete.call_args.args[0][1]["content"])
        self.assertEqual(len(request["items"]), 10)
        self.assertEqual({item["id"] for item in request["items"]},
                         {str(index) for index in range(10)})
        connection = sqlite3.connect(self.path)
        try:
            translated = connection.execute(
                "SELECT COUNT(*) FROM articles WHERE title_ko LIKE '한국 %'").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(translated, 10)

    def test_korean_rows_pass_through_without_a_model_call(self):
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "INSERT INTO articles (link,title,summary,source,source_type,region,category,priority,published_at,collected_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("https://example.test/already-ko", "이미 한국어인 기사", "이미 한국어인 요약", "Example", "news",
                 core.GLOBAL_REGION, "시장·가격", 3, "2026-10-11T00:00:00+00:00",
                 "2026-10-11T00:00:00+00:00"),
            )
            connection.commit()
        with patch.object(codex_cli, "complete", return_value=json.dumps(
                {"items": [{"id": "0", "title": "시장이 2% 상승", "summary": "펀드가 비트코인을 매수했다."}]},
                ensure_ascii=False)) as complete:
            self.assertEqual(translate_ko.translate_pending(limit=10), 2)
        complete.assert_called_once()
        request = json.loads(complete.call_args.args[0][1]["content"])
        self.assertEqual([item["title"] for item in request["items"]], ["Market rises 2%"])

    def test_codex_invalid_item_does_not_block_later_ingest_translation(self):
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE articles SET title = ?, summary = ?, collected_at = ?",
                ("First invalid", "First summary", "2099-01-02T00:00:00+00:00"),
            )
            connection.execute(
                "INSERT INTO articles (link,title,summary,source,source_type,region,category,priority,published_at,collected_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("https://example.test/next", "Next article", "Next summary", "Example", "news",
                 core.GLOBAL_REGION, "시장·가격", 3, "2026-10-11T00:00:00+00:00",
                 "2099-01-01T00:00:00+00:00"),
            )
        batch_response = json.dumps({"items": [
            {"id": "0", "title": "잘못된 汉字 제목", "summary": "第一項 요약"},
            {"id": "1", "title": "다음 기사", "summary": "다음 요약"},
        ]}, ensure_ascii=False)
        with patch.dict(os.environ, {"TG_TRANSLATE_PROVIDER": "openai-codex"}), \
             patch.object(codex_cli, "complete", return_value=batch_response) as complete:
            self.assertEqual(translate_ko.translate_pending(limit=2), 1)
        # One batch call serves both rows; the CJK item is dropped by the parser, the
        # valid item still saves.
        complete.assert_called_once()
        with sqlite3.connect(self.path) as connection:
            rows = connection.execute(
                "SELECT link,title_ko,summary_ko FROM articles ORDER BY collected_at DESC"
            ).fetchall()
        self.assertEqual(rows[0], ("https://example.test/story", None, None))
        self.assertEqual(rows[1], ("https://example.test/next", "다음 기사", "다음 요약"))

    def test_init_db_adds_translation_columns_to_a_legacy_database(self):
        handle, legacy_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        previous_db = core.DB_FILE
        try:
            connection = sqlite3.connect(legacy_path)
            connection.execute(
                "CREATE TABLE articles (link TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT, "
                "source TEXT, source_type TEXT, region TEXT, category TEXT, categories TEXT, asset TEXT, "
                "priority INTEGER, published_at TEXT NOT NULL, collected_at TEXT, original_source TEXT)"
            )
            connection.execute(
                "INSERT INTO articles (link,title,summary,published_at) VALUES (?,?,?,?)",
                ("https://example.test/legacy", "Legacy title", "Legacy summary",
                 core.datetime.now(core.timezone.utc).isoformat()))
            connection.commit()
            connection.close()
            core.DB_FILE = legacy_path
            core.init_db()
            connection = sqlite3.connect(legacy_path)
            try:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(articles)")}
                row = connection.execute("SELECT title,title_ko,summary_ko FROM articles").fetchone()
            finally:
                connection.close()
            self.assertTrue({"title_ko", "summary_ko"}.issubset(columns))
            self.assertEqual(row, ("Legacy title", None, None))
        finally:
            core.DB_FILE = previous_db
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.unlink(legacy_path + suffix)
                except OSError:
                    pass

    def test_collect_cycle_continues_when_translation_postprocessing_raises(self):
        from unittest.mock import patch

        with patch.object(core, "poll_plan", return_value=([], [])), \
             patch.object(core, "fetch_google_news", return_value=[]), \
             patch.object(core, "fetch_coinness", return_value=([], {"ok": True})), \
             patch.object(core, "fetch_coinness_stock", return_value=([], {"ok": True})), \
             patch.object(core.sbh_source, "fetch_into", return_value=[]), \
             patch.object(core.sbh_open_news, "fetch_into", return_value=[]), \
             patch.object(core.bluesky_source, "fetch_into", return_value=[]), \
             patch.object(core.whitehouse_source, "fetch_into", return_value=[]), \
             patch.object(core.telegram_source, "fetch_into", return_value=[]), \
             patch.object(core.mideast_rss, "fetch_into", return_value=[]), \
             patch.object(translate_ko, "translate_pending", side_effect=RuntimeError("provider outage")):
            result = core.collect_news()
        self.assertIn("inserted_article_count", result)
        self.assertEqual(result["inserted_article_count"], 0)

    def test_korean_query_returns_translation_and_original_fallback(self):
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE articles SET title_ko = ?, summary_ko = ?",
                               ("시장이 2% 상승", "펀드가 비트코인을 매수했다."))
            connection.execute(
                "INSERT INTO articles (link,title,summary,source,source_type,region,category,priority,published_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                ("https://example.test/fallback", "Original fallback", "English summary", "Example", "news",
                 core.GLOBAL_REGION, "시장·가격", 3, core.datetime.now(core.timezone.utc).isoformat()))
        rows, total, _ = core.query_articles(hours=24, region=core.GLOBAL_REGION, lang="ko", limit=10)
        by_link = {row["link"]: row for row in rows}
        self.assertEqual(total, 2)
        self.assertEqual(by_link["https://example.test/story"]["title"], "시장이 2% 상승")
        self.assertEqual(by_link["https://example.test/story"]["original_title"], "Market rises 2%")
        self.assertEqual(by_link["https://example.test/fallback"]["title"], "Original fallback")


class BackfillSafety(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tempdir.name, "news.db")
        self.original_db_file = core.DB_FILE
        core.DB_FILE = self.path
        self.links = [
            "https://example.test/oldest",
            "https://example.test/middle",
            "https://example.test/newest",
        ]
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute(
                "CREATE TABLE articles (link TEXT PRIMARY KEY, title TEXT, summary TEXT, "
                "title_ko TEXT, summary_ko TEXT, source TEXT, region TEXT, "
                "published_at TEXT, collected_at TEXT)"
            )
            connection.executemany(
                "INSERT INTO articles (link, title, summary, published_at, collected_at) VALUES (?, ?, ?, ?, ?)",
                [
                    (link, f"Title {index}", f"Summary {index}", published_at, published_at)
                    for link, index, published_at in zip(
                        self.links,
                        range(3),
                        ["2026-09-30T00:00:00+00:00", "2026-10-01T00:00:00+00:00", "2026-10-02T00:00:00+00:00"],
                    )
                ],
            )
            connection.commit()

    def tearDown(self):
        core.DB_FILE = self.original_db_file
        self.tempdir.cleanup()

    def test_codex_failure_aborts_backfill_batch_without_api_fallback(self):
        with patch.dict(os.environ, {"TG_TRANSLATE_PROVIDER": "openai-codex"}):
            with patch.object(codex_cli, "complete", side_effect=RuntimeError("codex down")) as complete:
                with patch.object(translate_ko, "_complete_with_deepseek") as deepseek:
                    with self.assertRaisesRegex(RuntimeError, "codex down"):
                        translate_ko.translate_pending(limit=5, throttle_seconds=0, links=[self.links[0]])
        complete.assert_called_once()
        deepseek.assert_not_called()

    def test_cli_uses_explicit_database_and_forces_codex_provider(self):
        batches = []

        def translate_selected(links, limit, throttle_seconds):
            self.assertEqual(os.environ.get("TG_TRANSLATE_PROVIDER"), "openai-codex")
            self.assertEqual(core.DB_FILE, self.path)
            self.assertEqual(limit, len(links))
            self.assertEqual(throttle_seconds, 0)
            batches.append(links)
            with closing(sqlite3.connect(self.path)) as connection:
                connection.executemany(
                    "UPDATE articles SET title_ko = ?, summary_ko = ? WHERE link = ?",
                    [("제목", "요약", link) for link in links],
                )
                connection.commit()
            return len(links)

        with patch.dict(os.environ, {"TG_TRANSLATE_PROVIDER": "openai"}):
            with patch.object(sys, "argv", [
                "backfill_translations.py", "--db", self.path, "--batch-size", "2",
                "--max-rows", "2", "--throttle", "0",
            ]):
                with patch.object(translate_ko, "translate_pending", side_effect=translate_selected):
                    result = backfill_translations.main()

        self.assertEqual(result, 0)
        self.assertEqual(batches, [list(reversed(self.links))[:2]])
        self.assertEqual([link for _, link in backfill_translations.pending_batch(3)], self.links[:1])

    def test_backfill_ignores_articles_without_source_text(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute(
                "INSERT INTO articles (link, title, summary, published_at, collected_at) VALUES (?, ?, ?, ?, ?)",
                ("https://example.test/empty", "", "", "2026-09-01T00:00:00+00:00", "2026-09-01T00:00:00+00:00"),
            )
            connection.commit()
        self.assertEqual(backfill_translations.pending_count(), 3)
        self.assertEqual(len(backfill_translations.pending_batch(10)), 3)

    def test_validate_database_closes_its_read_only_connection(self):
        connection = Mock()
        connection.execute.side_effect = [
            [("articles",)],
            [(index, name) for index, name in enumerate((
                "link", "title", "summary", "published_at", "title_ko", "summary_ko"
            ))],
        ]
        with patch.object(backfill_translations.sqlite3, "connect", return_value=connection):
            self.assertEqual(
                backfill_translations.validate_database(Path(self.path)), Path(self.path)
            )
        connection.close.assert_called_once_with()

    def test_ingest_default_translates_newest_article_first(self):
        batch_response = json.dumps(
            {"items": [{"id": "0", "title": "최신 제목", "summary": "최신 요약"}]},
            ensure_ascii=False)
        with patch.dict(os.environ, {"TG_TRANSLATE_PROVIDER": "openai-codex"}):
            with patch.object(codex_cli, "complete", return_value=batch_response) as complete:
                count = translate_ko.translate_pending(limit=1, throttle_seconds=0)
        self.assertEqual(count, 1)
        complete.assert_called_once()
        request = json.loads(complete.call_args.args[0][1]["content"])
        self.assertEqual(request["items"][0]["title"], "Title 2")
        with closing(sqlite3.connect(self.path)) as connection:
            translated = connection.execute("SELECT link FROM articles WHERE title_ko IS NOT NULL").fetchall()
        self.assertEqual([row[0] for row in translated], [self.links[-1]])

    def test_backfill_batches_newest_incomplete_articles_first(self):
        first = backfill_translations.pending_batch(2)
        newest_first = list(reversed(self.links))
        self.assertEqual([link for _, link in first], newest_first[:2])
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executemany(
                "UPDATE articles SET title_ko = ?, summary_ko = ? WHERE link = ?",
                [("제목", "요약", link) for link in newest_first[:2]],
            )
            connection.commit()
        second = backfill_translations.pending_batch(2)
        self.assertEqual([link for _, link in second], self.links[:1])

    def test_backfill_translates_selected_links_newest_first(self):
        requests = []

        def respond(messages):
            requests.append(json.loads(messages[1]["content"]))
            return json.dumps({"items": [
                {"id": item["id"], "title": f"한국어 제목 {item['id']}", "summary": "한국어 요약"}
                for item in json.loads(messages[1]["content"])["items"]
            ]}, ensure_ascii=False)

        with patch.dict(os.environ, {"TG_TRANSLATE_PROVIDER": "openai-codex"}):
            with patch.object(codex_cli, "complete", side_effect=respond):
                count = translate_ko.translate_pending(
                    limit=3, links=self.links, throttle_seconds=0
                )

        self.assertEqual(count, 3)
        self.assertEqual(len(requests), 1)
        self.assertEqual(
            [item["title"] for item in requests[0]["items"]],
            ["Title 2", "Title 1", "Title 0"],
        )
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                "SELECT link, title_ko FROM articles ORDER BY published_at DESC").fetchall()
        self.assertEqual(rows, [
            (self.links[2], "한국어 제목 0"),
            (self.links[1], "한국어 제목 1"),
            (self.links[0], "한국어 제목 2"),
        ])

    def test_backfill_repairs_rows_with_either_translation_field_missing(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("UPDATE articles SET title_ko = ? WHERE link = ?", ("기존 제목", self.links[0]))
            connection.commit()
        batch_response = json.dumps(
            {"items": [{"id": "0", "title": "새 제목", "summary": "새 요약"}]},
            ensure_ascii=False)
        with patch.dict(os.environ, {"TG_TRANSLATE_PROVIDER": "openai-codex"}):
            with patch.object(codex_cli, "complete", return_value=batch_response):
                count = translate_ko.translate_pending(links=[self.links[0]], throttle_seconds=0)
        self.assertEqual(count, 1)
        with closing(sqlite3.connect(self.path)) as connection:
            row = connection.execute("SELECT title_ko, summary_ko FROM articles WHERE link = ?", (self.links[0],)).fetchone()
        self.assertEqual(row, ("새 제목", "새 요약"))


if __name__ == "__main__":
    unittest.main()
