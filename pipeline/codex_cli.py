"""Codex CLI translation calls with an ordered API-key fallback chain."""
from __future__ import annotations

import os
import json
import logging
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MODEL = "gpt-6-luna"
CODEX_CLI = os.environ.get("CODEX_CLI", "/usr/local/bin/codex")
TIMEOUT_SECONDS = 180
# API fallbacks are opt-in per key and are re-read on each call, so an operator
# can add or remove them without code edits. DeepSeek keeps its historical
# defaults; LongCat's endpoint and model are not assumed, so set
# LONGCAT_BASE_URL and LONGCAT_MODEL next to the key.
# Call order is DeepSeek, then LongCat, then the free-tier providers below.
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
DEEPSEEK_TIMEOUT_SECONDS = 90
LONGCAT_TIMEOUT_SECONDS = 90

# Free-tier fallbacks: Gemini (AI Studio key, no card), Groq (console key, no card),
# and OpenRouter (free model ids rotate, so OPENROUTER_TRANSLATE_MODEL must name one).
# All three speak the OpenAI chat-completions shape and reuse _complete_with_chat_completions.
# They are tried after the paid keys above; to make a free key carry the load, unset the
# paid keys instead of editing this file.
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GEMINI_DEFAULT_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3-flash-preview",
    "gemini-flash-lite-latest",
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
    "gemini-4-hydrogen",
    "gemini-helium",
)
GEMINI_DEFAULT_MODEL = GEMINI_DEFAULT_MODELS[0]
GEMINI_TIMEOUT_SECONDS = 120
GEMINI_MODEL_TIMEOUT_SECONDS = 10
GEMINI_MODEL_ERROR_COOLDOWN_SECONDS = 120
_gemini_model_cooldown_until: dict[str, float] = {}
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"
GROQ_TIMEOUT_SECONDS = 90
FREELLMAPI_DEFAULT_URL = "http://127.0.0.1:3001/v1/chat/completions"
FREELLMAPI_DEFAULT_MODEL = "auto"
FREELLMAPI_TIMEOUT_SECONDS = 30
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_TIMEOUT_SECONDS = 90
CEREBRAS_URL = "https://api.cerebras.ai/v1/chat/completions"
CEREBRAS_DEFAULT_MODEL = "inkling-2-small"
CEREBRAS_TIMEOUT_SECONDS = 90
CEREBRAS_DEFAULT_MAX_RPD = 300
CEREBRAS_USAGE_FILE = "/tmp/teemo-cerebras-usage.json"
MISTRAL_URL = "https://api.mistral.ai/v1/chat/completions"
MISTRAL_DEFAULT_MODEL = "mistral-small-latest"
MISTRAL_TIMEOUT_SECONDS = 90
NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
NVIDIA_DEFAULT_MODEL = "meta/llama-3.1-70b-instruct"
NVIDIA_TIMEOUT_SECONDS = 90

# Low-cost official OpenAI fallback (opt-in per key, re-read on each call like the
# providers above). OPENAI_TRANSLATE_API_KEY wins over the generic OPENAI_API_KEY so
# translation credentials never clash with other jobs sharing the process env.
OPENAI_TRANSLATE_DEFAULT_URL = "https://api.openai.com/v1/chat/completions"
OPENAI_TRANSLATE_URL = OPENAI_TRANSLATE_DEFAULT_URL
OPENAI_TRANSLATE_DEFAULT_MODEL = "gpt-5.4-nano"
OPENAI_TRANSLATE_TIMEOUT_SECONDS = 90

# Local AI (e.g. Qwen4 via Basalt/Ollama/vLLM over private Tailscale) runs first
# when LOCAL_AI_BASE_URL is configured and reachable. An unreachable local PC is
# normal (PC off / gaming / model stopped): it parks only `local_ai` for a short
# offline cooldown, never trips the global circuit breaker, and falls back
# immediately to the cloud API chain; once back online it resumes automatically.
# A cross-process lock serializes requests to single-GPU local servers (e.g.
# Basalt on an 8GB GPU) so live-news and full-article never collide on slots.
LOCAL_AI_DEFAULT_MODEL = "qwen4"
LOCAL_AI_DEFAULT_REASONING_EFFORT = "none"
LOCAL_AI_PROBE_TIMEOUT_SECONDS = 3
LOCAL_AI_PROBE_CACHE_SECONDS = 15
LOCAL_AI_TIMEOUT_SECONDS = 120
LOCAL_AI_OFFLINE_COOLDOWN_SECONDS = 120
LOCAL_AI_LOCK_FILE = "/tmp/teemo-local-ai.lock"

# Per-provider 429 cooldown defaults: a daily-quota (RPD) hit parks only that
# provider for an hour, a per-minute (RPM) hit parks it briefly. The env helpers
# below re-read overrides on each failure so operators can tune them live.
PROVIDER_RPD_COOLDOWN_SECONDS = 3600
PROVIDER_RPM_COOLDOWN_SECONDS = 65
RATE_LIMIT_RPD_COOLDOWN_SECONDS = PROVIDER_RPD_COOLDOWN_SECONDS
RATE_LIMIT_RPM_COOLDOWN_SECONDS = PROVIDER_RPM_COOLDOWN_SECONDS

# API fallback order by provider id. TRANSLATION_PROVIDER_ORDER (comma separated)
# reorders this list; unlisted configured providers keep their default place after
# the listed ones. openai_translate leads the default because when its key is set
# it is the cheapest reliable stand-in for a failing Codex CLI.
DEFAULT_PROVIDER_ORDER = (
    "openai_translate", "deepseek", "longcat", "gemini", "groq",
    "freellmapi", "cerebras", "mistral", "nvidia", "openrouter",
)
PROVIDER_ORDER_DEFAULT = DEFAULT_PROVIDER_ORDER

# Circuit breaker and CLI cooldown. Measured on the live VPS: the Codex CLI failed on
# essentially every call (tens of thousands of spawns and log lines in 48h) and provider
# 429 storms were re-walked every collection cycle. The breaker fails fast while providers
# are down or rate-limited instead of hammering them; the CLI cooldown stops relaunching a
# CLI that keeps exiting non-zero. State is per-process: the long-running collector benefits
# fully, and the 10-minute full-article worker re-learns on each run (bounded by design).
BREAKER_FAILURES = max(1, int(os.environ.get("TRANSLATION_BREAKER_FAILURES", "6")))
BREAKER_OPEN_SECONDS = max(0, int(os.environ.get("TRANSLATION_BREAKER_OPEN_SECONDS", "600")))
CLI_COOLDOWN_FAILURES = max(1, int(os.environ.get("CODEX_CLI_COOLDOWN_FAILURES", "3")))
CLI_COOLDOWN_SECONDS = max(0, int(os.environ.get("CODEX_CLI_COOLDOWN_SECONDS", "1800")))

_breaker_lock = threading.Lock()
_consecutive_failures = 0
_breaker_open_until = 0.0
_cli_consecutive_failures = 0
_cli_skip_until = 0.0
# provider key (see _provider_key) -> monotonic expiry; the display name is stored
# alongside the key so either spelling can be looked up.
_provider_cooldowns: dict[str, float] = {}
_local_ai_last_ok = 0.0
_local_ai_thread_lock = threading.Lock()


def _breaker_state() -> tuple[bool, int, bool, int]:
    """Return (breaker_open, seconds_left, skip_cli, consecutive_failures)."""
    now = time.monotonic()
    with _breaker_lock:
        return (now < _breaker_open_until,
                max(0, int(_breaker_open_until - now)),
                now < _cli_skip_until,
                _consecutive_failures)


def _record_cli_failure() -> None:
    global _cli_consecutive_failures, _cli_skip_until
    with _breaker_lock:
        _cli_consecutive_failures += 1
        if _cli_consecutive_failures >= CLI_COOLDOWN_FAILURES and CLI_COOLDOWN_SECONDS > 0:
            _cli_skip_until = time.monotonic() + CLI_COOLDOWN_SECONDS
            _cli_consecutive_failures = 0
            logging.warning(
                "Codex CLI cooldown started for %d seconds after %d consecutive failures",
                CLI_COOLDOWN_SECONDS, CLI_COOLDOWN_FAILURES)


def _record_cli_success() -> None:
    global _cli_consecutive_failures
    with _breaker_lock:
        _cli_consecutive_failures = 0


def _record_success() -> None:
    """Reset the global breaker only.

    Do NOT clear _cli_consecutive_failures here: when Codex CLI is broken and an
    API fallback succeeds, clearing CLI failures prevents Codex CLI cooldown from
    ever engaging, wasting ~5s per request spawning a failing CLI process.
    """
    global _consecutive_failures
    with _breaker_lock:
        _consecutive_failures = 0


def _record_failure() -> None:
    global _consecutive_failures, _breaker_open_until
    with _breaker_lock:
        _consecutive_failures += 1
        if (_consecutive_failures >= BREAKER_FAILURES and BREAKER_OPEN_SECONDS > 0
                and time.monotonic() >= _breaker_open_until):
            _breaker_open_until = time.monotonic() + BREAKER_OPEN_SECONDS
            logging.error(
                "Translation circuit breaker open for %d seconds after %d consecutive failures",
                BREAKER_OPEN_SECONDS, _consecutive_failures)


def _int_env_setting(names: tuple[str, ...], default: int) -> int:
    for name in names:
        raw = os.environ.get(name, "").strip()
        if raw:
            try:
                return max(0, int(raw))
            except ValueError:
                return default
    return default


def daily_cooldown_seconds() -> int:
    """Long park for a daily-quota (RPD) 429; env-tunable, default 3600s."""
    return _int_env_setting((
        "TRANSLATION_PROVIDER_RPD_COOLDOWN_SECONDS",
        "TRANSLATION_PROVIDER_DAILY_COOLDOWN_SECONDS",
        "TRANSLATION_RPD_COOLDOWN_SECONDS",
        "PROVIDER_RPD_COOLDOWN_SECONDS",
        "RPD_COOLDOWN_SECONDS",
    ), PROVIDER_RPD_COOLDOWN_SECONDS)


def rpm_cooldown_seconds() -> int:
    """Short park for a per-minute (RPM) 429; env-tunable, default 65s."""
    return _int_env_setting((
        "TRANSLATION_PROVIDER_RPM_COOLDOWN_SECONDS",
        "TRANSLATION_RPM_COOLDOWN_SECONDS",
        "PROVIDER_RPM_COOLDOWN_SECONDS",
        "RPM_COOLDOWN_SECONDS",
    ), PROVIDER_RPM_COOLDOWN_SECONDS)


_DAILY_QUOTA_MARKERS = (
    "requests per day", "request per day", "per day basis", "per-day",
    "free_tier_requests", "free tier requests", "daily quota", "daily limit",
    "quota exceeded", "quota_exceeded", "resource_exhausted", "per day",
)


def _classify_rate_limit_error(message: Any) -> str | None:
    """Classify a provider error as ``daily`` (RPD), ``rpm``, or not rate-limited.

    Daily markers win first: Gemini reports its free-tier ceiling as
    "Quota exceeded ... limit: 500/day" and Groq as a per-day request budget,
    while an RPM hit says "per minute"/RPM. A bare "429"/"rate limit" with no
    daily marker is treated as the short RPM park.
    """
    text = str(message or "")
    lowered = text.casefold()
    if (any(marker in lowered for marker in _DAILY_QUOTA_MARKERS)
            or re.search(r"\brpd\b", lowered)
            or re.search(r"\d\s*/\s*day\b", lowered)):
        return "daily"
    if ("429" in text or "per minute" in lowered or "rate limit" in lowered
            or "rate_limit" in lowered or "too many requests" in lowered
            or re.search(r"\brpm\b", lowered)):
        return "rpm"
    return None


# Aliases for callers/tests that reach for the 429-specific name.
_classify_429 = _classify_rate_limit_error
_rate_limit_kind = _classify_rate_limit_error


def _is_daily_quota_error(message: Any) -> bool:
    return _classify_rate_limit_error(message) == "daily"


def _is_rpm_rate_limit_error(message: Any) -> bool:
    return _classify_rate_limit_error(message) == "rpm"


_PROVIDER_KEY_ALIASES = {
    "openai": "openai_translate",
    "openai_nano": "openai_translate",
    "nano": "openai_translate",
    "openaitranslate": "openai_translate",
    "openai_translate": "openai_translate",
    "qwen4": "local_ai",
    "local": "local_ai",
    "localai": "local_ai",
    "local_ai": "local_ai",
}


def _provider_key(provider: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", str(provider or "").strip().lower()).strip("_")
    return _PROVIDER_KEY_ALIASES.get(key, key)


def _record_provider_cooldown(provider: str, message_or_kind: Any,
                              seconds: int | None = None) -> str:
    """Park one provider after a 429 or offline event; returns the kind applied."""
    kind = str(message_or_kind or "")
    if kind not in ("daily", "rpm", "offline"):
        kind = _classify_rate_limit_error(message_or_kind) or "rpm"
    if seconds is None:
        if kind == "offline":
            seconds = local_ai_offline_cooldown_seconds()
        elif kind == "daily":
            seconds = daily_cooldown_seconds()
        else:
            seconds = rpm_cooldown_seconds()
    expiry = time.monotonic() + max(0, int(seconds))
    with _breaker_lock:
        _provider_cooldowns[_provider_key(provider)] = expiry
        _provider_cooldowns[str(provider)] = expiry
    logging.warning(
        "%s provider parked for %d seconds after %s hit",
        provider, int(seconds), kind if kind == "offline" else f"{kind} rate-limit")
    return kind


def _provider_cooldown_until(provider: str) -> float:
    now = time.monotonic()
    with _breaker_lock:
        expiry = max(_provider_cooldowns.get(_provider_key(provider), 0.0),
                     _provider_cooldowns.get(str(provider), 0.0))
        if expiry and expiry <= now:
            _provider_cooldowns.pop(_provider_key(provider), None)
            _provider_cooldowns.pop(str(provider), None)
            return 0.0
        return expiry


def _provider_in_cooldown(provider: str) -> bool:
    return _provider_cooldown_until(provider) > time.monotonic()


def _provider_cooldown_remaining(provider: str) -> int:
    return max(0, int(_provider_cooldown_until(provider) - time.monotonic()))


def _clear_provider_cooldown(provider: str) -> None:
    with _breaker_lock:
        _provider_cooldowns.pop(_provider_key(provider), None)
        _provider_cooldowns.pop(str(provider), None)


def _reset_provider_cooldowns() -> None:
    with _breaker_lock:
        _provider_cooldowns.clear()


def _reset_translation_state() -> None:
    """Clear breaker, CLI cooldown, and provider cooldowns (tests / operators)."""
    global _consecutive_failures, _breaker_open_until
    global _cli_consecutive_failures, _cli_skip_until, _local_ai_last_ok
    with _breaker_lock:
        _consecutive_failures = 0
        _breaker_open_until = 0.0
        _cli_consecutive_failures = 0
        _cli_skip_until = 0.0
        _local_ai_last_ok = 0.0
        _provider_cooldowns.clear()


def local_ai_offline_cooldown_seconds() -> int:
    return _int_env_setting(
        ("LOCAL_AI_OFFLINE_COOLDOWN_SECONDS",), LOCAL_AI_OFFLINE_COOLDOWN_SECONDS)


def _local_ai_urls(base_url: str) -> tuple[str, str]:
    """Return (chat_completions_url, models_url) from a base URL or full endpoint."""
    clean = str(base_url or "").strip().rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean, clean[:-len("/chat/completions")] + "/models"
    if clean.endswith("/v1"):
        return clean + "/chat/completions", clean + "/models"
    return clean + "/v1/chat/completions", clean + "/v1/models"


def _local_ai_configured() -> bool:
    return bool(_env_setting("LOCAL_AI_BASE_URL"))


def _probe_local_ai(models_url: str, *, model: str, api_key: str, timeout: int) -> None:
    headers = {"User-Agent": "teemo-news-translation/1.0"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = Request(models_url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(65536).decode("utf-8", errors="replace")
    except HTTPError as exc:
        raise RuntimeError(f"Local AI health probe HTTP {exc.code}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Local AI health probe failed: {exc}") from exc
    try:
        payload = json.loads(raw)
    except ValueError:
        return
    entries = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return
    target = model.strip().casefold()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("id") or "").strip().casefold() != target:
            continue
        if entry.get("asleep") is True:
            raise RuntimeError(f"Local AI model '{model}' is asleep")
        status = entry.get("status")
        if isinstance(status, dict):
            val = str(status.get("value") or "").strip().casefold()
            # Basalt supports automatic lazy-reload from "unloaded" on the next
            # chat request; only reject explicit error/failed/unhealthy states.
            if val and val not in ("loaded", "ready", "unloaded", "loading"):
                raise RuntimeError(f"Local AI model '{model}' not ready (status={val})")
        return


def _strip_inline_think(text: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    return cleaned or text.strip()


def _acquire_local_ai_file_lock():
    """Acquire a cross-process flock on POSIX so multiple services share one local GPU cleanly."""
    lock_path = _env_setting("LOCAL_AI_LOCK_FILE") or LOCAL_AI_LOCK_FILE
    if not lock_path or lock_path.lower() == "none":
        return None
    try:
        import fcntl
    except ImportError:
        return None
    try:
        fh = open(lock_path, "a+", encoding="utf-8")
        try:
            os.chmod(lock_path, 0o666)
        except OSError:
            pass
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return fh
    except OSError:
        return None


def _release_local_ai_file_lock(fh) -> None:
    if fh is None:
        return
    try:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        fh.close()
    except Exception:
        pass


def _complete_with_local_ai(messages: list[dict[str, str]]) -> str:
    global _local_ai_last_ok
    base_url = _env_setting("LOCAL_AI_BASE_URL")
    if not base_url:
        raise RuntimeError("LOCAL_AI_BASE_URL is not configured")
    chat_url, models_url = _local_ai_urls(base_url)
    model = _env_setting("LOCAL_AI_MODEL") or LOCAL_AI_DEFAULT_MODEL
    api_key = _env_setting("LOCAL_AI_API_KEY")
    probe_timeout = max(1, _int_env_setting(
        ("LOCAL_AI_PROBE_TIMEOUT_SECONDS",), LOCAL_AI_PROBE_TIMEOUT_SECONDS))
    probe_cache = _int_env_setting(
        ("LOCAL_AI_PROBE_CACHE_SECONDS",), LOCAL_AI_PROBE_CACHE_SECONDS)
    timeout = max(5, _int_env_setting(
        ("LOCAL_AI_TIMEOUT_SECONDS",), LOCAL_AI_TIMEOUT_SECONDS))
    effort = os.environ.get("LOCAL_AI_REASONING_EFFORT", LOCAL_AI_DEFAULT_REASONING_EFFORT).strip()

    with _local_ai_thread_lock:
        lock_fh = _acquire_local_ai_file_lock()
        try:
            now = time.monotonic()
            with _breaker_lock:
                recently_ok = probe_cache > 0 and (now - _local_ai_last_ok) < probe_cache
            if not recently_ok:
                _probe_local_ai(models_url, model=model, api_key=api_key, timeout=probe_timeout)

            payload_body: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "stream": False,
                "temperature": 0.1,
            }
            if effort and effort.casefold() != "omit":
                payload_body["reasoning_effort"] = effort

            headers = {
                "Content-Type": "application/json",
                "User-Agent": "teemo-news-translation/1.0",
            }
            if api_key:
                headers["Authorization"] = "Bearer " + api_key

            request = Request(
                chat_url,
                data=json.dumps(payload_body, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urlopen(request, timeout=timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except HTTPError as exc:
                detail = _redact(exc.read(2000).decode("utf-8", errors="replace"), api_key)
                raise RuntimeError(
                    f"Local AI returned HTTP {exc.code}: {detail[:500] or exc.reason}"
                ) from exc
            except (URLError, TimeoutError, OSError) as exc:
                raise RuntimeError(f"Local AI request failed: {exc}") from exc
            try:
                content = _strip_inline_think(str(payload["choices"][0]["message"]["content"] or ""))
            except (KeyError, IndexError, TypeError) as exc:
                raise RuntimeError("Local AI returned an unexpected response shape") from exc
            if not content:
                raise RuntimeError("Local AI returned an empty response")
            with _breaker_lock:
                _local_ai_last_ok = time.monotonic()
            return content
        finally:
            _release_local_ai_file_lock(lock_fh)


def _redact(value: str, key: str = "") -> str:
    value = str(value or "")
    if key:
        value = value.replace(key, "[redacted]")
    value = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+", r"\1[redacted]", value)
    value = re.sub(r"(?i)(api[_-]?key\s*[=:]\s*)\S+", r"\1[redacted]", value)
    return value


def _env_setting(name: str) -> str:
    return os.environ.get(name, "").strip()


def _complete_with_chat_completions(url: str, *, api_key: str, key_env: str, model: str,
                                    messages: list[dict[str, str]], timeout: int,
                                    provider: str,
                                    extra_payload: dict[str, Any] | None = None) -> str:
    if not api_key:
        raise RuntimeError(f"{key_env} is not configured")
    payload_body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
    }
    if extra_payload:
        payload_body.update(extra_payload)
    # Reasoning models (gpt-5 nano, o-series) reject temperature and the legacy
    # max_tokens knob outright; omit temperature there and never send max_tokens.
    # Classic chat models (gpt-4.1-nano, gpt-4o-mini, and the other fallbacks
    # sharing this helper) keep the deterministic temperature=0.
    if not model.strip().casefold().startswith(("gpt-5", "o1", "o3", "o4")):
        payload_body["temperature"] = 0
    body = json.dumps(payload_body, ensure_ascii=False).encode("utf-8")
    request = Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + api_key,
            # Cloudflare in front of some providers rejects the default
            # "Python-urllib" fingerprint with HTTP 403 error 1010; an explicit
            # product UA passes while staying honest about the client.
            "User-Agent": "teemo-news-translation/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = _redact(exc.read(2000).decode("utf-8", errors="replace"), api_key)
        raise RuntimeError(
            f"{provider} API returned HTTP {exc.code}: {detail[:500] or exc.reason}"
        ) from exc
    except URLError as exc:
        raise RuntimeError(f"{provider} API request failed: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError(
            f"{provider} API timed out after {timeout} seconds"
        ) from exc
    try:
        content = str(payload["choices"][0]["message"]["content"] or "").strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"{provider} API returned an unexpected response shape") from exc
    if not content:
        raise RuntimeError(f"{provider} API returned an empty response")
    return content


def _complete_with_deepseek(messages: list[dict[str, str]]) -> str:
    return _complete_with_chat_completions(
        DEEPSEEK_URL,
        api_key=_env_setting("DEEPSEEK_API_KEY"),
        key_env="DEEPSEEK_API_KEY",
        model=DEEPSEEK_MODEL,
        messages=messages,
        timeout=DEEPSEEK_TIMEOUT_SECONDS,
        provider="DeepSeek",
    )


def _complete_with_longcat(messages: list[dict[str, str]]) -> str:
    base_url = _env_setting("LONGCAT_BASE_URL")
    if not base_url:
        raise RuntimeError("LONGCAT_BASE_URL is not configured for the LongCat fallback")
    model = _env_setting("LONGCAT_MODEL")
    if not model:
        raise RuntimeError("LONGCAT_MODEL is not configured for the LongCat fallback")
    return _complete_with_chat_completions(
        base_url,
        api_key=_env_setting("LONGCAT_API_KEY"),
        key_env="LONGCAT_API_KEY",
        model=model,
        messages=messages,
        timeout=LONGCAT_TIMEOUT_SECONDS,
        provider="LongCat",
    )


def _gemini_models() -> list[str]:
    """Return ordered, deduplicated Gemini/Gemma model ids for auto-rotation."""
    raw_list = _env_setting("GEMINI_TRANSLATE_MODELS")
    if raw_list:
        candidates = [item.strip() for item in raw_list.split(",") if item.strip()]
    else:
        single = _env_setting("GEMINI_TRANSLATE_MODEL")
        candidates = [single, *GEMINI_DEFAULT_MODELS] if single else list(GEMINI_DEFAULT_MODELS)
    models: list[str] = []
    for name in candidates:
        if name and name not in models:
            models.append(name)
    return models or list(GEMINI_DEFAULT_MODELS)


def _gemini_model_timeout() -> int:
    raw = _env_setting("GEMINI_MODEL_TIMEOUT_SECONDS")
    if raw:
        try:
            value = int(raw)
        except ValueError:
            pass
        else:
            if value > 0:
                return min(value, GEMINI_TIMEOUT_SECONDS)
    return GEMINI_MODEL_TIMEOUT_SECONDS


_THOUGHT_BLOCK_RE = re.compile(r"<thought>.*?</thought>\s*", re.DOTALL | re.IGNORECASE)


def _strip_thought_block(text: str) -> str:
    cleaned = _THOUGHT_BLOCK_RE.sub("", text or "").strip()
    return cleaned or (text or "").strip()


def _complete_with_gemini(messages: list[dict[str, str]]) -> str:
    api_key = _env_setting("GEMINI_API_KEY")
    models = _gemini_models()
    per_model_timeout = _gemini_model_timeout()
    now = time.monotonic()
    active_models = [m for m in models if _gemini_model_cooldown_until.get(m, 0.0) <= now]
    if not active_models:
        active_models = models
    errors: list[str] = []
    for idx, model in enumerate(active_models):
        try:
            content = _complete_with_chat_completions(
                GEMINI_URL,
                api_key=api_key,
                key_env="GEMINI_API_KEY",
                model=model,
                messages=messages,
                timeout=per_model_timeout,
                provider="Gemini",
            )
        except RuntimeError as exc:
            err_text = str(exc).lower()
            if "429" in err_text:
                wait_s = daily_cooldown_seconds() if ("per day" in err_text or "rpd" in err_text) else rpm_cooldown_seconds()
            else:
                wait_s = GEMINI_MODEL_ERROR_COOLDOWN_SECONDS
            with _breaker_lock:
                _gemini_model_cooldown_until[model] = time.monotonic() + wait_s
            logging.warning(
                "Gemini model %s failed (%d/%d), cooling %ds: %s",
                model, idx + 1, len(active_models), wait_s, exc,
            )
            errors.append(f"{model}: {exc}")
            continue
        with _breaker_lock:
            _gemini_model_cooldown_until.pop(model, None)
        cleaned = _strip_thought_block(content)
        if idx > 0:
            logging.info("Gemini rotation succeeded with %s after %d failure(s)", model, idx)
        return cleaned
    raise RuntimeError(
        f"Gemini API failed across {len(active_models)} model(s): " + "; ".join(errors)
    )


def _complete_with_groq(messages: list[dict[str, str]]) -> str:
    return _complete_with_chat_completions(
        GROQ_URL,
        api_key=_env_setting("GROQ_API_KEY"),
        key_env="GROQ_API_KEY",
        model=_env_setting("GROQ_TRANSLATE_MODEL") or GROQ_DEFAULT_MODEL,
        messages=messages,
        timeout=GROQ_TIMEOUT_SECONDS,
        provider="Groq",
    )


def _complete_with_freellmapi(messages: list[dict[str, str]]) -> str:
    return _complete_with_chat_completions(
        _env_setting("FREELLMAPI_BASE_URL") or FREELLMAPI_DEFAULT_URL,
        api_key=_env_setting("FREELLMAPI_API_KEY"),
        key_env="FREELLMAPI_API_KEY",
        model=_env_setting("FREELLMAPI_MODEL") or FREELLMAPI_DEFAULT_MODEL,
        messages=messages,
        timeout=_int_env_setting(("FREELLMAPI_TIMEOUT_SECONDS",), FREELLMAPI_TIMEOUT_SECONDS),
        provider="FreeLLMAPI",
    )


def _complete_with_openrouter(messages: list[dict[str, str]]) -> str:
    model = _env_setting("OPENROUTER_TRANSLATE_MODEL")
    if not model:
        raise RuntimeError(
            "OPENROUTER_TRANSLATE_MODEL is not configured for the OpenRouter fallback"
        )
    return _complete_with_chat_completions(
        OPENROUTER_URL,
        api_key=_env_setting("OPENROUTER_API_KEY"),
        key_env="OPENROUTER_API_KEY",
        model=model,
        messages=messages,
        timeout=OPENROUTER_TIMEOUT_SECONDS,
        provider="OpenRouter",
    )


def _cerebras_max_rpd() -> int:
    raw = _env_setting("CEREBRAS_MAX_RPD")
    if raw:
        try:
            val = int(raw)
        except ValueError:
            pass
        else:
            return max(0, val)
    return CEREBRAS_DEFAULT_MAX_RPD


def _cerebras_check_and_increment_daily_cap() -> tuple[bool, int, int]:
    """Cross-process UTC-day request guard so a card-backed Cerebras key never overspends."""
    limit = _cerebras_max_rpd()
    if limit <= 0:
        return False, 0, 0
    today = time.strftime("%Y-%m-%d", time.gmtime())
    usage_path = Path(_env_setting("CEREBRAS_USAGE_FILE") or CEREBRAS_USAGE_FILE)
    with _breaker_lock:
        count = 0
        try:
            raw = json.loads(usage_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("date") == today:
                count = int(raw.get("count") or 0)
        except Exception:
            count = 0
        if count >= limit:
            return False, count, limit
        new_count = count + 1
        try:
            usage_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = usage_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"date": today, "count": new_count}), encoding="utf-8")
            os.replace(tmp, usage_path)
        except Exception:
            pass
        return True, new_count, limit


def _complete_with_cerebras(messages: list[dict[str, str]]) -> str:
    allowed, count, limit = _cerebras_check_and_increment_daily_cap()
    if not allowed:
        raise RuntimeError(
            f"Cerebras daily safety cap reached (HTTP 429 simulated: {count}/{limit} requests per day)"
        )
    model = _env_setting("CEREBRAS_TRANSLATE_MODEL") or CEREBRAS_DEFAULT_MODEL
    # qwen-3.8-27b saves ~90% output tokens with disable_reasoning=True;
    # inkling-2-small leaks thinking text into content when disabled.
    extra = {"disable_reasoning": True} if model.startswith("qwen") else None
    return _complete_with_chat_completions(
        CEREBRAS_URL,
        api_key=_env_setting("CEREBRAS_API_KEY"),
        key_env="CEREBRAS_API_KEY",
        model=model,
        messages=messages,
        timeout=CEREBRAS_TIMEOUT_SECONDS,
        provider="Cerebras",
        extra_payload=extra,
    )


def _complete_with_mistral(messages: list[dict[str, str]]) -> str:
    return _complete_with_chat_completions(
        MISTRAL_URL,
        api_key=_env_setting("MISTRAL_API_KEY"),
        key_env="MISTRAL_API_KEY",
        model=_env_setting("MISTRAL_TRANSLATE_MODEL") or MISTRAL_DEFAULT_MODEL,
        messages=messages,
        timeout=MISTRAL_TIMEOUT_SECONDS,
        provider="Mistral",
    )


def _complete_with_nvidia(messages: list[dict[str, str]]) -> str:
    return _complete_with_chat_completions(
        NVIDIA_URL,
        api_key=_env_setting("NVIDIA_API_KEY"),
        key_env="NVIDIA_API_KEY",
        model=_env_setting("NVIDIA_TRANSLATE_MODEL") or NVIDIA_DEFAULT_MODEL,
        messages=messages,
        timeout=NVIDIA_TIMEOUT_SECONDS,
        provider="NVIDIA NIM",
    )


def _openai_translate_api_key() -> str:
    """Translation-scoped OpenAI key first, generic OPENAI_API_KEY only as backup."""
    return _env_setting("OPENAI_TRANSLATE_API_KEY") or _env_setting("OPENAI_API_KEY")


def _complete_with_openai_translate(messages: list[dict[str, str]]) -> str:
    api_key = _openai_translate_api_key()
    if not api_key:
        raise RuntimeError("OPENAI_TRANSLATE_API_KEY is not configured for the OpenAI Translate fallback")
    return _complete_with_chat_completions(
        _env_setting("OPENAI_TRANSLATE_BASE_URL") or OPENAI_TRANSLATE_DEFAULT_URL,
        api_key=api_key,
        key_env="OPENAI_TRANSLATE_API_KEY",
        model=_env_setting("OPENAI_TRANSLATE_MODEL") or OPENAI_TRANSLATE_DEFAULT_MODEL,
        messages=messages,
        timeout=_int_env_setting(
            ("OPENAI_TRANSLATE_TIMEOUT_SECONDS",), OPENAI_TRANSLATE_TIMEOUT_SECONDS),
        provider="OpenAI Translate",
    )


_complete_with_openai = _complete_with_openai_translate


def _complete_with_codex(prompt: str, cwd: str | Path | None) -> str:
    workdir = Path(cwd or os.environ.get(
        "TEEMO_CODEX_WORKDIR", str(Path.home() / ".local/share/teemobkk-news-codex")
    )).expanduser().resolve()
    workdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(prefix="codex-response-", suffix=".txt",
                                     dir=workdir, delete=False) as temporary:
        output_path = Path(temporary.name)
    output_path.unlink()
    command = [
        CODEX_CLI, "exec", "--ephemeral", "--model", MODEL,
        "-c", 'model_reasoning_effort="none"',
        "--sandbox", "read-only", "--skip-git-repo-check",
        "--output-last-message", str(output_path),
    ]
    try:
        result = subprocess.run(
            command, input=prompt, cwd=workdir, timeout=TIMEOUT_SECONDS,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            shell=False, check=False,
        )
        if result.returncode:
            raw_detail = "\n".join(part for part in (result.stderr, result.stdout) if part)
            lines = [line.strip() for line in raw_detail.splitlines() if line.strip()]
            useful = [line for line in lines if not (
                line.startswith("OpenAI Codex v") or line.startswith("workdir:")
                or line.startswith("model:") or set(line) <= {"-"}
            )]
            detail = " | ".join(useful or lines) or "no diagnostic output"
            raise RuntimeError(f"Codex CLI exited {result.returncode}: {_redact(detail)[-800:]}")
        output = output_path.read_text(encoding="utf-8", errors="replace").strip()
        if not output:
            raise RuntimeError("Codex CLI returned an empty response")
        return output
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Codex CLI timed out after {TIMEOUT_SECONDS} seconds") from exc
    finally:
        output_path.unlink(missing_ok=True)


def _translation_provider_order() -> list[str]:
    """Provider ids in call order: TRANSLATION_PROVIDER_ORDER first, then defaults."""
    raw = _env_setting("TRANSLATION_PROVIDER_ORDER")
    if not raw:
        return list(DEFAULT_PROVIDER_ORDER)
    ordered: list[str] = []
    for token in re.split(r"[,;|/\s]+", raw):
        key = _provider_key(token)
        if key in DEFAULT_PROVIDER_ORDER and key not in ordered:
            ordered.append(key)
    return ordered or list(DEFAULT_PROVIDER_ORDER)


_provider_order_names = _translation_provider_order


def _configured_api_fallbacks(messages: list[dict[str, str]]) -> list[tuple[str, Callable[[], str]]]:
    """Configured API fallbacks in call order; a provider without an API key is skipped.

    openai_translate is opt-in (only when OPENAI_TRANSLATE_API_KEY or, failing
    that, OPENAI_API_KEY is set) and leads the default order; the
    TRANSLATION_PROVIDER_ORDER env var reorders the configured providers.
    """
    available: dict[str, tuple[str, Callable[[], str]]] = {}
    if _openai_translate_api_key():
        available["openai_translate"] = (
            "OpenAI Translate", lambda: _complete_with_openai_translate(messages))
    if _env_setting("DEEPSEEK_API_KEY"):
        available["deepseek"] = ("DeepSeek", lambda: _complete_with_deepseek(messages))
    if _env_setting("LONGCAT_API_KEY"):
        available["longcat"] = ("LongCat", lambda: _complete_with_longcat(messages))
    if _env_setting("GEMINI_API_KEY"):
        available["gemini"] = ("Gemini", lambda: _complete_with_gemini(messages))
    if _env_setting("GROQ_API_KEY"):
        available["groq"] = ("Groq", lambda: _complete_with_groq(messages))
    if _env_setting("FREELLMAPI_API_KEY"):
        available["freellmapi"] = ("FreeLLMAPI", lambda: _complete_with_freellmapi(messages))
    if _env_setting("CEREBRAS_API_KEY"):
        available["cerebras"] = ("Cerebras", lambda: _complete_with_cerebras(messages))
    if _env_setting("MISTRAL_API_KEY"):
        available["mistral"] = ("Mistral", lambda: _complete_with_mistral(messages))
    if _env_setting("NVIDIA_API_KEY"):
        available["nvidia"] = ("NVIDIA NIM", lambda: _complete_with_nvidia(messages))
    if _env_setting("OPENROUTER_API_KEY") and _env_setting("OPENROUTER_TRANSLATE_MODEL"):
        available["openrouter"] = (
            "OpenRouter", lambda: _complete_with_openrouter(messages))
    ordered_ids = [pid for pid in _translation_provider_order() if pid in available]
    ordered_ids += [pid for pid in DEFAULT_PROVIDER_ORDER
                    if pid in available and pid not in ordered_ids]
    return [available[pid] for pid in ordered_ids]


def complete(messages: list[dict[str, str]], *, cwd: str | Path | None = None) -> str:
    """Try local AI first (when configured & online), then Codex CLI, then API fallbacks.

    An unreachable local AI (PC turned off or Qwen4 stopped) is normal: it parks only
    `local_ai` for a short offline cooldown without tripping the global breaker and
    falls through immediately to the cloud API chain. When local AI comes back online,
    it resumes automatically even if the cloud breaker was open.
    """
    global _local_ai_last_ok
    if _local_ai_configured() and not _provider_in_cooldown("local_ai"):
        try:
            local_output = _complete_with_local_ai(messages)
        except Exception as local_exc:
            with _breaker_lock:
                _local_ai_last_ok = 0.0
            _record_provider_cooldown(
                "Local AI", "offline", seconds=local_ai_offline_cooldown_seconds())
            logging.warning(
                "Local AI unavailable (%s); falling back to cloud/API chain",
                _redact(str(local_exc))[:300],
            )
        else:
            _clear_provider_cooldown("local_ai")
            _record_success()
            logging.info(
                "Local AI (%s) translation succeeded",
                _env_setting("LOCAL_AI_MODEL") or LOCAL_AI_DEFAULT_MODEL,
            )
            return local_output

    breaker_open, seconds_left, skip_cli, failures_seen = _breaker_state()
    if breaker_open:
        raise RuntimeError(
            f"translation circuit breaker open after {failures_seen} consecutive "
            f"failures; retry in {seconds_left}s"
        )
    prompt = "\n\n".join(
        f"{message.get('role', 'user').upper()}:\n{message.get('content', '')}"
        for message in messages
    )
    if skip_cli:
        codex_error: Exception = RuntimeError(
            "Codex CLI skipped during cooldown after consecutive failures")
    else:
        try:
            output = _complete_with_codex(prompt, cwd)
        except Exception as exc:
            codex_error = exc
            _record_cli_failure()
        else:
            _record_cli_success()
            _record_success()
            return output
    fallbacks = _configured_api_fallbacks(messages)
    if not fallbacks:
        _record_failure()
        raise codex_error
    if skip_cli:
        logging.warning("Codex CLI in cooldown; trying API fallback")
    else:
        logging.warning(
            "Codex CLI failed; trying API fallback (error_type=%s)",
            type(codex_error).__name__,
        )
    # A provider parked by a 429 (daily RPD or per-minute RPM) is skipped without
    # being called; only its own cooldown gates it, never the whole chain.
    active_fallbacks = [(name, call) for name, call in fallbacks
                        if not _provider_in_cooldown(name)]
    skipped = [name for name, _call in fallbacks if _provider_in_cooldown(name)]
    if skipped:
        logging.warning(
            "Providers in rate-limit cooldown are skipped: %s", ", ".join(skipped))
    if not active_fallbacks:
        raise RuntimeError(
            f"Codex CLI failed ({_redact(str(codex_error))}); all configured API "
            f"providers are in rate-limit cooldown ({', '.join(skipped)})"
        )
    failures: list[tuple[str, Exception]] = []
    failure_kinds: list[str | None] = []
    for name, call in active_fallbacks:
        try:
            result = call()
        except Exception as fallback_error:
            kind = _classify_rate_limit_error(str(fallback_error))
            if kind is not None:
                _record_provider_cooldown(name, str(fallback_error))
            failure_kinds.append(kind)
            failures.append((name, fallback_error))
            logging.warning(
                "%s fallback failed: %s", name, _redact(str(fallback_error))[:500]
            )
            continue
        _clear_provider_cooldown(name)
        _record_success()
        logging.info("%s fallback succeeded after Codex CLI failure", name)
        return result
    # Rate-limit-only failures park their own providers and must not trip the
    # global breaker: a healthy provider on the next cycle (or later in this
    # same walk) is never blocked by another provider's daily ceiling. Genuine
    # non-rate-limit failures still count toward the breaker as before.
    if any(kind is None for kind in failure_kinds):
        _record_failure()
    else:
        logging.warning(
            "All API fallback failures were rate limits; circuit breaker not tripped")
    safe_codex_error = _redact(str(codex_error))
    safe_failures = "; ".join(
        f"{name} fallback failed ({_redact(str(error))[:500]})"
        for name, error in failures
    )
    last_failure = failures[-1][1]
    raise RuntimeError(
        f"Codex CLI failed ({safe_codex_error}); {safe_failures}"
    ) from last_failure
