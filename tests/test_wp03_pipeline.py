"""WP-03 boundary tests: OpenAI nano provider, 429 RPD/RPM split, priority queue,
and duplicate-summary detection. Existing Batch A/B/C contracts live in
tests/test_translate_ko.py and must keep passing alongside these.
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import live_news_dashboard as core
from pipeline import codex_cli
from pipeline import full_article_worker
from pipeline import translate_ko

MESSAGES = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hello"}]


class _FakeResponse:
    """Minimal urlopen response stand-in returning one chat completion."""

    def __init__(self, content):
        self._body = json.dumps(
            {"choices": [{"message": {"content": content}}]}, ensure_ascii=False
        ).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _capture_openai(captured):
    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {k.title(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _FakeResponse('{"title": "번역 제목", "summary": "번역 요약"}')

    return fake_urlopen


def _echo_batch_items(messages):
    payload = json.loads(messages[1]["content"])
    items = [
        {"id": item["id"], "title": f"한국 {item['title']}",
         "summary": f"요약 {item['summary']}"}
        for item in payload["items"]
    ]
    return json.dumps({"items": items}, ensure_ascii=False)


class OpenAITranslateProviderTests(unittest.TestCase):
    def setUp(self):
        codex_cli._reset_translation_state()

    def tearDown(self):
        codex_cli._reset_translation_state()

    def test_openai_nano_mock_success_after_codex_failure_without_temperature(self):
        captured = {}
        env = {"OPENAI_TRANSLATE_API_KEY": "sk-translate-test"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "_complete_with_codex",
                             side_effect=RuntimeError("codex down")), \
                patch.object(codex_cli, "urlopen", side_effect=_capture_openai(captured)):
            result = codex_cli.complete(MESSAGES)
        self.assertEqual(result, '{"title": "번역 제목", "summary": "번역 요약"}')
        self.assertEqual(captured["url"], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(captured["body"]["model"], "gpt-5.4-nano")
        # gpt-5 reasoning models reject temperature (and legacy max_tokens).
        self.assertNotIn("temperature", captured["body"])
        self.assertNotIn("max_tokens", captured["body"])
        self.assertEqual(captured["headers"].get("Authorization"), "Bearer sk-translate-test")
        # The JSON title/summary contract survives the provider round-trip.
        self.assertEqual(translate_ko._parse_translation(result),
                         {"title": "번역 제목", "summary": "번역 요약"})

    def test_gpt41_nano_keeps_temperature_zero(self):
        captured = {}
        env = {"OPENAI_TRANSLATE_API_KEY": "sk-x", "OPENAI_TRANSLATE_MODEL": "gpt-4.1-nano"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "urlopen", side_effect=_capture_openai(captured)):
            codex_cli._complete_with_openai_translate(MESSAGES)
        self.assertEqual(captured["body"]["model"], "gpt-4.1-nano")
        self.assertEqual(captured["body"]["temperature"], 0)

    def test_translate_key_wins_over_generic_openai_key(self):
        captured = {}
        env = {"OPENAI_TRANSLATE_API_KEY": "sk-translate", "OPENAI_API_KEY": "sk-generic"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "urlopen", side_effect=_capture_openai(captured)):
            codex_cli._complete_with_openai_translate(MESSAGES)
        self.assertEqual(captured["headers"].get("Authorization"), "Bearer sk-translate")

    def test_generic_openai_key_is_used_when_translate_key_absent(self):
        captured = {}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-generic"}, clear=True), \
                patch.object(codex_cli, "urlopen", side_effect=_capture_openai(captured)):
            codex_cli._complete_with_openai_translate(MESSAGES)
        self.assertEqual(captured["headers"].get("Authorization"), "Bearer sk-generic")

    def test_openai_provider_inactive_without_any_key(self):
        with patch.dict(os.environ, {}, clear=True):
            names = [name for name, _call in codex_cli._configured_api_fallbacks(MESSAGES)]
            self.assertEqual(names, [])
            with self.assertRaisesRegex(RuntimeError, "OPENAI_TRANSLATE_API_KEY"):
                codex_cli._complete_with_openai_translate(MESSAGES)

    def test_default_order_puts_openai_translate_first_when_configured(self):
        env = {"OPENAI_TRANSLATE_API_KEY": "sk-x", "DEEPSEEK_API_KEY": "ds",
               "GEMINI_API_KEY": "gm", "GROQ_API_KEY": "gq"}
        with patch.dict(os.environ, env, clear=True):
            names = [name for name, _call in codex_cli._configured_api_fallbacks(MESSAGES)]
        self.assertEqual(names, ["OpenAI Translate", "DeepSeek", "Gemini", "Groq"])

    def test_provider_order_env_reorders_configured_providers(self):
        env = {"OPENAI_TRANSLATE_API_KEY": "sk-x", "DEEPSEEK_API_KEY": "ds",
               "GEMINI_API_KEY": "gm",
               "TRANSLATION_PROVIDER_ORDER": "gemini, openai_translate, deepseek"}
        with patch.dict(os.environ, env, clear=True):
            names = [name for name, _call in codex_cli._configured_api_fallbacks(MESSAGES)]
        self.assertEqual(names, ["Gemini", "OpenAI Translate", "DeepSeek"])

    def test_custom_openai_model_and_base_url_env(self):
        captured = {}
        env = {"OPENAI_TRANSLATE_API_KEY": "sk-x",
               "OPENAI_TRANSLATE_MODEL": "gpt-4o-mini",
               "OPENAI_TRANSLATE_BASE_URL": "https://example.test/v1/chat/completions"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "urlopen", side_effect=_capture_openai(captured)):
            codex_cli._complete_with_openai_translate(MESSAGES)
        self.assertEqual(captured["url"], "https://example.test/v1/chat/completions")
        self.assertEqual(captured["body"]["model"], "gpt-4o-mini")
        self.assertEqual(captured["body"]["temperature"], 0)


class RateLimitCooldownTests(unittest.TestCase):
    def setUp(self):
        codex_cli._reset_translation_state()

    def tearDown(self):
        codex_cli._reset_translation_state()

    def test_classify_daily_vs_rpm(self):
        daily = "Gemini API returned HTTP 429: Quota exceeded, limit: 500/day (free_tier_requests)"
        self.assertEqual(codex_cli._classify_rate_limit_error(daily), "daily")
        self.assertTrue(codex_cli._is_daily_quota_error(daily))
        rpm = "Groq API returned HTTP 429: Rate limit reached, requests per minute exceeded"
        self.assertEqual(codex_cli._classify_rate_limit_error(rpm), "rpm")
        self.assertTrue(codex_cli._is_rpm_rate_limit_error(rpm))
        self.assertIsNone(codex_cli._classify_rate_limit_error("provider down"))

    def test_rpd_failure_parks_only_that_provider_and_next_provider_succeeds(self):
        env = {"GEMINI_API_KEY": "gm", "GROQ_API_KEY": "gq"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "_complete_with_codex",
                             side_effect=RuntimeError("codex down")), \
                patch.object(codex_cli, "_complete_with_gemini",
                             side_effect=RuntimeError(
                                 "Gemini API returned HTTP 429: Quota exceeded, "
                                 "requests per day (free_tier_requests)")) as gemini, \
                patch.object(codex_cli, "_complete_with_groq",
                             return_value='{"title": "제목", "summary": "요약"}') as groq:
            result = codex_cli.complete(MESSAGES)
            self.assertEqual(result, '{"title": "제목", "summary": "요약"}')
            gemini.assert_called_once()
            groq.assert_called_once()
            # Only Gemini is parked (long daily park); Groq stays usable and the
            # global breaker was never tripped by Gemini's daily ceiling.
            self.assertTrue(codex_cli._provider_in_cooldown("Gemini"))
            self.assertFalse(codex_cli._provider_in_cooldown("Groq"))
            remaining = codex_cli._provider_cooldown_remaining("Gemini")
            self.assertGreater(remaining, 3000)
            self.assertLessEqual(remaining, 3600)
            self.assertFalse(codex_cli._breaker_state()[0])
            # Second cycle: Gemini is skipped entirely, Groq serves again.
            gemini.reset_mock()
            groq.reset_mock()
            self.assertEqual(codex_cli.complete(MESSAGES), '{"title": "제목", "summary": "요약"}')
            gemini.assert_not_called()
            groq.assert_called_once()

    def test_rpm_failure_gets_the_short_cooldown(self):
        env = {"GROQ_API_KEY": "gq", "GEMINI_API_KEY": "gm"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "_complete_with_codex",
                             side_effect=RuntimeError("codex down")), \
                patch.object(codex_cli, "_complete_with_gemini",
                             return_value='{"title": "제목", "summary": "요약"}'), \
                patch.object(codex_cli, "_complete_with_groq",
                             side_effect=RuntimeError(
                                 "Groq API returned HTTP 429: requests per minute")):
            # Groq is configured after Gemini in the default order, so drive the
            # cooldown recorder directly for the exact-duration assertion.
            kind = codex_cli._record_provider_cooldown(
                "Groq", "Groq API returned HTTP 429: requests per minute exceeded")
            self.assertEqual(kind, "rpm")
            remaining = codex_cli._provider_cooldown_remaining("Groq")
            self.assertGreater(remaining, 0)
            self.assertLessEqual(remaining, 65)
            self.assertFalse(codex_cli._provider_in_cooldown("Gemini"))

    def test_all_daily_failures_do_not_trip_global_breaker(self):
        env = {"GEMINI_API_KEY": "gm", "GROQ_API_KEY": "gq"}
        daily = "HTTP 429: Quota exceeded for metric, requests per day"
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "_complete_with_codex",
                             side_effect=RuntimeError("codex down")), \
                patch.object(codex_cli, "_complete_with_gemini",
                             side_effect=RuntimeError(daily)), \
                patch.object(codex_cli, "_complete_with_groq",
                             side_effect=RuntimeError(daily)):
            with self.assertRaisesRegex(RuntimeError, "Gemini fallback failed"):
                codex_cli.complete(MESSAGES)
        self.assertTrue(codex_cli._provider_in_cooldown("Gemini"))
        self.assertTrue(codex_cli._provider_in_cooldown("Groq"))
        breaker_open, _left, _skip_cli, failures = codex_cli._breaker_state()
        self.assertFalse(breaker_open)
        self.assertEqual(failures, 0)

    def test_non_rate_limit_failures_still_count_toward_breaker(self):
        env = {"GEMINI_API_KEY": "gm"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "_complete_with_codex",
                             side_effect=RuntimeError("codex down")), \
                patch.object(codex_cli, "_complete_with_gemini",
                             side_effect=RuntimeError("provider down")):
            with self.assertRaisesRegex(RuntimeError, "Gemini fallback failed"):
                codex_cli.complete(MESSAGES)
        self.assertEqual(codex_cli._breaker_state()[3], 1)
        self.assertFalse(codex_cli._provider_in_cooldown("Gemini"))

    def test_openai_translate_serves_when_free_providers_are_daily_capped(self):
        env = {"OPENAI_TRANSLATE_API_KEY": "sk-x", "GEMINI_API_KEY": "gm"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_cli, "_complete_with_codex",
                             side_effect=RuntimeError("codex down")), \
                patch.object(codex_cli, "_complete_with_openai_translate",
                             return_value='{"title": "제목", "summary": "요약"}') as nano, \
                patch.object(codex_cli, "_complete_with_gemini") as gemini:
            self.assertEqual(codex_cli.complete(MESSAGES), '{"title": "제목", "summary": "요약"}')
        nano.assert_called_once()
        gemini.assert_not_called()  # nano leads the default fallback order

    def test_daily_cooldown_seconds_env_override(self):
        with patch.dict(os.environ, {"TRANSLATION_PROVIDER_RPD_COOLDOWN_SECONDS": "7200"}):
            self.assertEqual(codex_cli.daily_cooldown_seconds(), 7200)
        with patch.dict(os.environ, {"TRANSLATION_PROVIDER_RPM_COOLDOWN_SECONDS": "30"}):
            self.assertEqual(codex_cli.rpm_cooldown_seconds(), 30)

    def test_cerebras_daily_safety_cap_blocks_after_limit(self):
        handle, path = tempfile.mkstemp(suffix=".json")
        os.close(handle)
        os.unlink(path)
        try:
            env = {
                "CEREBRAS_API_KEY": "csk-test",
                "CEREBRAS_MAX_RPD": "2",
                "CEREBRAS_USAGE_FILE": path,
            }
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(codex_cli, "_complete_with_chat_completions", return_value="ok") as chat:
                self.assertEqual(codex_cli._complete_with_cerebras(MESSAGES), "ok")
                self.assertEqual(codex_cli._complete_with_cerebras(MESSAGES), "ok")
                with self.assertRaisesRegex(RuntimeError, r"safety cap reached.*2/2"):
                    codex_cli._complete_with_cerebras(MESSAGES)
                self.assertEqual(chat.call_count, 2)
        finally:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass

    def test_gemini_rotation_falls_back_across_default_models(self):
        codex_cli._gemini_model_cooldown_until.clear()
        calls = []

        def fake_chat(*args, **kwargs):
            calls.append((kwargs["model"], kwargs["timeout"]))
            if kwargs["model"] in ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite"):
                raise RuntimeError("Gemini API returned HTTP 429: quota")
            return '<thought>internal</thought>\n{"title": "방콕 교통", "summary": "요약"}'

        with patch.dict(os.environ, {"GEMINI_API_KEY": "gm"}, clear=True), \
                patch.object(codex_cli, "_complete_with_chat_completions", side_effect=fake_chat):
            out = codex_cli._complete_with_gemini(MESSAGES)
        self.assertEqual(out, '{"title": "방콕 교통", "summary": "요약"}')
        self.assertEqual(
            calls,
            [
                ("gemini-3.1-flash-lite", codex_cli.GEMINI_MODEL_TIMEOUT_SECONDS),
                ("gemini-3.5-flash-lite", codex_cli.GEMINI_MODEL_TIMEOUT_SECONDS),
                ("gemini-3.8-flash", codex_cli.GEMINI_MODEL_TIMEOUT_SECONDS),
            ],
        )
        # Second call skips the two cooled-down models and hits gemini-3.8-flash immediately.
        calls.clear()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "gm"}, clear=True), \
                patch.object(codex_cli, "_complete_with_chat_completions", side_effect=fake_chat):
            codex_cli._complete_with_gemini(MESSAGES)
        self.assertEqual(calls, [("gemini-3.8-flash", codex_cli.GEMINI_MODEL_TIMEOUT_SECONDS)])
        codex_cli._gemini_model_cooldown_until.clear()

    def test_gemini_rotation_env_overrides_and_all_fail(self):
        codex_cli._gemini_model_cooldown_until.clear()
        with patch.dict(os.environ, {"GEMINI_TRANSLATE_MODELS": "a, b, a, c"}, clear=True):
            self.assertEqual(codex_cli._gemini_models(), ["a", "b", "c"])
        with patch.dict(os.environ, {"GEMINI_TRANSLATE_MODEL": "gemma-4-26b-a4b-it"}, clear=True):
            models = codex_cli._gemini_models()
            self.assertEqual(models[0], "gemma-4-26b-a4b-it")
            self.assertEqual(models[-2:], ["gemini-4-hydrogen", "gemini-helium"])
            self.assertEqual(len(models), len(set(models)))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "gm", "GEMINI_TRANSLATE_MODELS": "m1,m2"}, clear=True), \
                patch.object(codex_cli, "_complete_with_chat_completions",
                             side_effect=RuntimeError("HTTP 429: quota")):
            with self.assertRaisesRegex(RuntimeError, r"failed across 2 model\(s\).*m1:.*HTTP 429.*m2:"):
                codex_cli._complete_with_gemini(MESSAGES)


class DuplicateSummaryTests(unittest.TestCase):
    def test_exact_duplicate_after_normalization(self):
        self.assertTrue(translate_ko.is_duplicate_summary(
            "태국, 비자 연장! Rule changes", "태국 비자 연장 rule changes"))

    def test_contained_summary_is_duplicate(self):
        self.assertTrue(translate_ko.is_duplicate_summary(
            "비자 연장 규칙 변경", "태국 비자 연장 규칙 변경 소식이 전해졌다"))

    def test_near_duplicate_at_or_above_threshold(self):
        # One changed final syllable: similarity ~= 0.96, neither contains the other.
        self.assertTrue(translate_ko.is_duplicate_summary(
            "정부는 다음 달부터 비자 갱신 수수료를 인상한다고 밝혔다",
            "정부는 다음 달부터 비자 갱신 수수료를 인상한다고 밝힌다"))

    def test_different_summary_is_not_duplicate(self):
        self.assertFalse(translate_ko.is_duplicate_summary(
            "태국 비자 연장 규칙이 바뀐다",
            "방콕 호텔 예약이 늘고 항공편 운항이 확대된다는 소식이다"))

    def test_empty_side_is_not_duplicate(self):
        self.assertFalse(translate_ko.is_duplicate_summary("", "요약"))
        self.assertFalse(translate_ko.is_duplicate_summary("제목", ""))
        self.assertFalse(translate_ko.is_duplicate_summary("", ""))


class ListingPriorityTests(unittest.TestCase):
    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.previous_db = core.DB_FILE
        core.DB_FILE = self.path
        core.init_db()

    def tearDown(self):
        core.DB_FILE = self.previous_db
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.path + suffix)
            except OSError:
                pass

    def _insert(self, link, title, category, priority, published_at):
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "INSERT INTO articles (link,title,summary,source,source_type,region,"
                "category,priority,published_at,collected_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (link, title, f"Summary {link}", "Example", "news", core.GLOBAL_REGION,
                 category, priority, published_at, published_at),
            )
            connection.commit()

    def _translated_links(self):
        with sqlite3.connect(self.path) as connection:
            return [row[0] for row in connection.execute(
                "SELECT link FROM articles WHERE title_ko IS NOT NULL")]

    def test_core_category_beats_newer_generic_even_with_lower_priority(self):
        self._insert("https://example.test/generic", "Generic news", "일반", 5,
                     "2026-10-12T00:00:00+00:00")
        self._insert("https://example.test/visa", "Visa extension news", "비자·이민", 1,
                     "2026-10-11T00:00:00+00:00")
        with patch.object(codex_cli, "complete", side_effect=_echo_batch_items):
            self.assertEqual(translate_ko.translate_pending(limit=1), 1)
        self.assertEqual(self._translated_links(), ["https://example.test/visa"])

    def test_priority_desc_wins_within_core_category(self):
        self._insert("https://example.test/new-low", "New visa low", "비자·이민", 1,
                     "2026-10-12T00:00:00+00:00")
        self._insert("https://example.test/old-high", "Old visa high", "비자·이민", 5,
                     "2026-10-11T00:00:00+00:00")
        with patch.object(codex_cli, "complete", side_effect=_echo_batch_items):
            self.assertEqual(translate_ko.translate_pending(limit=1), 1)
        self.assertEqual(self._translated_links(), ["https://example.test/old-high"])

    def test_every_core_category_beats_generic(self):
        for index, category in enumerate(translate_ko.CORE_CATEGORIES):
            self._insert(f"https://example.test/core-{index}", f"Core {index} title",
                         category, 1, "2026-10-11T00:00:00+00:00")
        self._insert("https://example.test/generic-new", "Generic newest", "일반", 5,
                     "2026-10-13T00:00:00+00:00")
        with patch.object(codex_cli, "complete", side_effect=_echo_batch_items):
            self.assertEqual(translate_ko.translate_pending(limit=5), 5)
        translated = set(self._translated_links())
        self.assertEqual(len(translated), 5)
        self.assertNotIn("https://example.test/generic-new", translated)

    def test_fresh_24h_article_beats_stale_core_backlog(self):
        from datetime import datetime, timezone
        fresh_iso = datetime.now(timezone.utc).isoformat()
        self._insert("https://example.test/old-core", "Old visa story", "비자·이민", 5,
                     "2026-10-11T00:00:00+00:00")
        self._insert("https://example.test/fresh-generic", "Fresh breaking news", "일반", 1,
                     fresh_iso)
        with patch.object(codex_cli, "complete", side_effect=_echo_batch_items):
            self.assertEqual(translate_ko.translate_pending(limit=1), 1)
        self.assertEqual(self._translated_links(), ["https://example.test/fresh-generic"])

    def test_pending_order_falls_back_without_category_columns(self):
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute(
                "CREATE TABLE articles (link TEXT PRIMARY KEY, title TEXT, "
                "published_at TEXT, collected_at TEXT)")
            self.assertEqual(
                translate_ko._pending_order_by(connection),
                "collected_at DESC, published_at DESC, link DESC")
        finally:
            connection.close()


class FullArticlePriorityTests(unittest.TestCase):
    def test_priority_order_by_prefers_core_then_priority(self):
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute(
                "CREATE TABLE articles (link TEXT PRIMARY KEY, region TEXT, "
                "category TEXT, priority INTEGER, published_at TEXT)")
            connection.executemany(
                "INSERT INTO articles VALUES (?,?,?,?,?)",
                [
                    ("https://example.test/generic", core.THAI_REGION, "일반", 5,
                     "2026-10-12T00:00:00+00:00"),
                    ("https://example.test/life", core.THAI_REGION, "태국 생활", 1,
                     "2026-10-11T00:00:00+00:00"),
                ],
            )
            order_by = full_article_worker._priority_order_by(connection)
            self.assertIn("비자·이민", order_by)
            self.assertIn("COALESCE(priority, 0) DESC", order_by)
            rows = full_article_worker.select_region_balanced_rows(
                connection, "link", "1=1", [], "1=1", (), order_by, 1)
            self.assertEqual([row[0] for row in rows], ["https://example.test/life"])
        finally:
            connection.close()

    def test_priority_order_by_falls_back_without_columns(self):
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute(
                "CREATE TABLE articles (link TEXT PRIMARY KEY, region TEXT, published_at TEXT)")
            self.assertEqual(full_article_worker._priority_order_by(connection),
                             "published_at DESC, link DESC")
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
