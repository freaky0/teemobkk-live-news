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
GEMINI_DEFAULT_MODEL = "gemini-3.5-flash-lite"
GEMINI_TIMEOUT_SECONDS = 120
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"
GROQ_TIMEOUT_SECONDS = 90
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_TIMEOUT_SECONDS = 90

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


def _record_success() -> None:
    global _consecutive_failures, _cli_consecutive_failures
    with _breaker_lock:
        _consecutive_failures = 0
        _cli_consecutive_failures = 0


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
                                    provider: str) -> str:
    if not api_key:
        raise RuntimeError(f"{key_env} is not configured")
    body = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": 0,
        "stream": False,
    }, ensure_ascii=False).encode("utf-8")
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


def _complete_with_gemini(messages: list[dict[str, str]]) -> str:
    return _complete_with_chat_completions(
        GEMINI_URL,
        api_key=_env_setting("GEMINI_API_KEY"),
        key_env="GEMINI_API_KEY",
        model=_env_setting("GEMINI_TRANSLATE_MODEL") or GEMINI_DEFAULT_MODEL,
        messages=messages,
        timeout=GEMINI_TIMEOUT_SECONDS,
        provider="Gemini",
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


def _configured_api_fallbacks(messages: list[dict[str, str]]) -> list[tuple[str, Callable[[], str]]]:
    """Configured API fallbacks in call order; a provider without an API key is skipped."""
    fallbacks: list[tuple[str, Callable[[], str]]] = []
    if _env_setting("DEEPSEEK_API_KEY"):
        fallbacks.append(("DeepSeek", lambda: _complete_with_deepseek(messages)))
    if _env_setting("LONGCAT_API_KEY"):
        fallbacks.append(("LongCat", lambda: _complete_with_longcat(messages)))
    if _env_setting("GEMINI_API_KEY"):
        fallbacks.append(("Gemini", lambda: _complete_with_gemini(messages)))
    if _env_setting("GROQ_API_KEY"):
        fallbacks.append(("Groq", lambda: _complete_with_groq(messages)))
    if _env_setting("OPENROUTER_API_KEY") and _env_setting("OPENROUTER_TRANSLATE_MODEL"):
        fallbacks.append(("OpenRouter", lambda: _complete_with_openrouter(messages)))
    return fallbacks


def complete(messages: list[dict[str, str]], *, cwd: str | Path | None = None) -> str:
    """Try the Codex subscription first, then configured API fallbacks in order.

    The breaker fails fast while every provider is down or rate-limited instead of walking
    the chain (and relaunching the CLI) on every article of every cycle. A CLI in cooldown
    goes straight to the API fallbacks.
    """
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
    failures: list[tuple[str, Exception]] = []
    for name, call in fallbacks:
        try:
            result = call()
        except Exception as fallback_error:
            failures.append((name, fallback_error))
            logging.warning(
                "%s fallback failed: %s", name, _redact(str(fallback_error))[:500]
            )
            continue
        _record_success()
        logging.info("%s fallback succeeded after Codex CLI failure", name)
        return result
    _record_failure()
    safe_codex_error = _redact(str(codex_error))
    safe_failures = "; ".join(
        f"{name} fallback failed ({_redact(str(error))[:500]})"
        for name, error in failures
    )
    last_failure = failures[-1][1]
    raise RuntimeError(
        f"Codex CLI failed ({safe_codex_error}); {safe_failures}"
    ) from last_failure
