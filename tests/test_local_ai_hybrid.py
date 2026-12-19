"""Tests for Local AI (Qwen4) first-priority routing and automatic cloud API fallback."""
from __future__ import annotations

import json
import os
import time
import unittest
from unittest import mock

from pipeline import codex_cli


class _FakeResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self, _limit: int = -1) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class LocalAIHybridTests(unittest.TestCase):
    def setUp(self):
        codex_cli._reset_translation_state()

    def tearDown(self):
        codex_cli._reset_translation_state()

    def test_local_ai_url_normalization(self):
        for raw in (
            "http://100.94.123.40:18080",
            "http://100.94.123.40:18080/",
            "http://100.94.123.40:18080/v1",
            "http://100.94.123.40:18080/v1/",
            "http://100.94.123.40:18080/v1/chat/completions",
        ):
            chat, models = codex_cli._local_ai_urls(raw)
            self.assertEqual(chat, "http://100.94.123.40:18080/v1/chat/completions")
            self.assertEqual(models, "http://100.94.123.40:18080/v1/models")

    def test_local_ai_online_wins_before_codex_and_cloud_apis(self):
        captured_requests = []

        def fake_urlopen(req, timeout=0):
            captured_requests.append((req.get_method(), req.full_url, req.data, timeout))
            if req.full_url.endswith("/v1/models"):
                return _FakeResponse({
                    "data": [{"id": "qwen4", "status": {"value": "loaded"}, "asleep": False}]
                })
            return _FakeResponse({
                "choices": [{"message": {"content": '{"title":"로컬 번역","summary":"완료"}'}}]
            })

        env = {
            "LOCAL_AI_BASE_URL": "http://100.94.123.40:18080",
            "LOCAL_AI_MODEL": "qwen4",
            "OPENAI_TRANSLATE_API_KEY": "sk-should-not-be-called",
        }
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(codex_cli, "urlopen", side_effect=fake_urlopen), \
             mock.patch.object(codex_cli, "_complete_with_codex") as mock_codex, \
             mock.patch.object(codex_cli, "_complete_with_openai_translate") as mock_openai:
            out = codex_cli.complete([{"role": "user", "content": "hi"}])

        self.assertEqual(out, '{"title":"로컬 번역","summary":"완료"}')
        mock_codex.assert_not_called()
        mock_openai.assert_not_called()
        self.assertEqual(len(captured_requests), 2)
        self.assertEqual(captured_requests[0][0], "GET")
        body = json.loads(captured_requests[1][2].decode("utf-8"))
        self.assertEqual(body["model"], "qwen4")
        self.assertEqual(body["reasoning_effort"], "none")

    def test_local_ai_offline_falls_back_immediately_and_parks_only_local_ai(self):
        env = {
            "LOCAL_AI_BASE_URL": "http://100.94.123.40:18080",
            "LOCAL_AI_OFFLINE_COOLDOWN_SECONDS": "120",
            "OPENAI_TRANSLATE_API_KEY": "sk-test-fallback",
        }
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(codex_cli, "_probe_local_ai", side_effect=RuntimeError("connection refused")) as mock_probe, \
             mock.patch.object(codex_cli, "_complete_with_codex", side_effect=RuntimeError("codex unavailable")), \
             mock.patch.object(codex_cli, "_complete_with_openai_translate", return_value='{"title":"API 폴백","summary":""}') as mock_api:
            first = codex_cli.complete([{"role": "user", "content": "one"}])
            second = codex_cli.complete([{"role": "user", "content": "two"}])

        self.assertEqual(first, '{"title":"API 폴백","summary":""}')
        self.assertEqual(second, '{"title":"API 폴백","summary":""}')
        # Probe ran once, parked local_ai for 120s, and second call skipped local_ai completely
        self.assertEqual(mock_probe.call_count, 1)
        self.assertEqual(mock_api.call_count, 2)
        self.assertTrue(codex_cli._provider_in_cooldown("local_ai"))
        breaker_open, _left, _skip, fails = codex_cli._breaker_state()
        self.assertFalse(breaker_open)
        self.assertEqual(fails, 0)

    def test_local_ai_asleep_model_triggers_clean_api_fallback(self):
        def fake_urlopen(req, timeout=0):
            return _FakeResponse({
                "data": [{"id": "qwen4", "status": {"value": "loaded"}, "asleep": True}]
            })

        env = {
            "LOCAL_AI_BASE_URL": "http://100.94.123.40:18080",
            "OPENAI_TRANSLATE_API_KEY": "sk-test-fallback",
        }
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(codex_cli, "urlopen", side_effect=fake_urlopen), \
             mock.patch.object(codex_cli, "_complete_with_codex", side_effect=RuntimeError("codex down")), \
             mock.patch.object(codex_cli, "_complete_with_openai_translate", return_value="api-ok") as mock_api:
            out = codex_cli.complete([{"role": "user", "content": "hi"}])

        self.assertEqual(out, "api-ok")
        self.assertEqual(mock_api.call_count, 1)
        self.assertTrue(codex_cli._provider_in_cooldown("local_ai"))

    def test_local_ai_auto_resumes_after_cooldown_and_rescues_open_cloud_breaker(self):
        env = {
            "LOCAL_AI_BASE_URL": "http://100.94.123.40:18080",
            "LOCAL_AI_OFFLINE_COOLDOWN_SECONDS": "120",
        }
        # Simulate an open cloud circuit breaker while local_ai cooldown has just expired
        with codex_cli._breaker_lock:
            codex_cli._consecutive_failures = 10
            codex_cli._breaker_open_until = time.monotonic() + 300
            codex_cli._provider_cooldowns["local_ai"] = time.monotonic() - 1

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(codex_cli, "_complete_with_local_ai", return_value="local-recovered") as mock_local:
            out = codex_cli.complete([{"role": "user", "content": "back online"}])

        self.assertEqual(out, "local-recovered")
        self.assertEqual(mock_local.call_count, 1)
        self.assertFalse(codex_cli._provider_in_cooldown("local_ai"))
        _open, _left, _skip, fails = codex_cli._breaker_state()
        self.assertEqual(fails, 0)

    def test_local_ai_unloaded_status_allows_lazy_reload(self):
        def fake_urlopen(req, timeout=0):
            if req.full_url.endswith("/v1/models"):
                return _FakeResponse({
                    "data": [{"id": "qwen4", "status": {"value": "unloaded"}, "asleep": False}]
                })
            return _FakeResponse({
                "choices": [{"message": {"content": '{"title":"자동 재로딩 성공","summary":""}'}}]
            })

        env = {"LOCAL_AI_BASE_URL": "http://100.94.123.40:18080"}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(codex_cli, "urlopen", side_effect=fake_urlopen):
            out = codex_cli.complete([{"role": "user", "content": "hi"}])

        self.assertEqual(out, '{"title":"자동 재로딩 성공","summary":""}')

    def test_strip_inline_think_tags(self):
        raw = '<think>internal reasoning</think>\n{"title":"제목","summary":"요약"}'
        self.assertEqual(codex_cli._strip_inline_think(raw), '{"title":"제목","summary":"요약"}')


if __name__ == "__main__":
    unittest.main()
