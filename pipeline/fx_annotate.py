"""Deterministic KRW conversion annotations for translated Korean news text.

Uses daily cached exchange rates from https://open.er-api.com/v6/latest/KRW
(no API key required). Fail-open: when no cached or live rate is available,
input text is returned unchanged so translation never fails on FX outages.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
import urllib.request
from typing import Mapping

FX_API_URL = "https://open.er-api.com/v6/latest/KRW"
FX_TIMEOUT_SECONDS = 6
_LOCK = threading.Lock()
_MEMORY_CACHE: tuple[str, dict[str, float]] | None = None

# Scale multipliers for Korean numeric phrases (e.g. "1억 5,000만", "2.5조").
_SCALE: dict[str, int] = {
    "조": 1_000_000_000_000,
    "억": 100_000_000,
    "천만": 10_000_000,
    "백만": 1_000_000,
    "십만": 100_000,
    "만": 10_000,
    "천": 1_000,
    "백": 100,
    "십": 10,
}

_AMOUNT_PART_RE = re.compile(
    r"(?P<number>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>천만|백만|십만|조|억|만|천|백|십)?"
)
_AMOUNT_EXPR = r"(?:\d[\d,]*(?:\.\d+)?\s*(?:천만|백만|십만|조|억|만|천|백|십)?\s*)+"

# Order matters: qualified dollar names before bare "달러".
_CURRENCY_SPECS: tuple[tuple[str, str], ...] = (
    (r"싱가포르\s*달러|SGD", "SGD"),
    (r"호주\s*달러|AUD", "AUD"),
    (r"홍콩\s*달러|HKD", "HKD"),
    (r"대만\s*달러|TWD", "TWD"),
    (r"캐나다\s*달러|CAD", "CAD"),
    (r"바트|THB|฿", "THB"),
    (r"위안화?|CNY|RMB", "CNY"),
    (r"엔화?|JPY", "JPY"),
    (r"유로|EUR", "EUR"),
    (r"파운드|GBP", "GBP"),
    (r"달러|USD", "USD"),
    (r"VND", "VND"),
)

_UNIT_PATTERN = "|".join(f"(?P<u{i}>{pat})" for i, (pat, _code) in enumerate(_CURRENCY_SPECS))
_UNIT_CODES = {f"u{i}": code for i, (_pat, code) in enumerate(_CURRENCY_SPECS)}

# Match a numeric amount followed by a foreign currency unit.
# Avoid matching inside unrelated Korean words (e.g. "엔진", "엔지니어") while
# allowing common particles/suffixes immediately after the unit.
_MONEY_RE = re.compile(
    rf"(?<![\d.,])(?P<amount>{_AMOUNT_EXPR})(?:{_UNIT_PATTERN})"
    r"(?=(?:[\s.,;:!?)\]\"'”’·/\-]|$|(?:은|는|이|가|을|를|에|의|로|으로|와|과|만|도|다|라|며|고|자|인|짜리|가량|정도|이상|이하|미만|초과|대|씩|까지|부터|내외|선|규모|상당|어치|치|권)))",
)

# Skip annotation when a parenthetical KRW estimate already immediately follows.
_ALREADY_KRW_RE = re.compile(r"^\s*\([^)]{0,40}(?:원화|한화|원|KRW)[^)]{0,20}\)")

# "파운드" in Korean is ambiguous between GBP currency and weight (lbs).
_LB_TO_KG = 0.45359237
_ALREADY_KG_RE = re.compile(r"^\s*\([^)]{0,24}(?:kg|킬로그램)[^)]{0,12}\)", re.I)
_POUND_WEIGHT_CONTEXT_RE = re.compile(
    r"체중|몸무게|계체|계체량|무게|중량|감량|증량|체급|복싱|격투기|ufc|mma|권투|"
    r"챔피언|파이터|헤비급|미들급|웰터급|라이트급|페더급|밴텀급|플라이급|"
    r"kg|킬로그램|lbs?|lb\.?|파운드급|벤치프레스|데드리프트|스쿼트|리프트|중량의",
    re.I,
)


def _cache_path() -> Path:
    explicit = os.environ.get("FX_RATES_CACHE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    data_root = os.environ.get("TEEMO_DATA_ROOT", "/opt/teemo-live-news").strip()
    return Path(data_root) / "fx_rates_krw.json"


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _load_disk_cache(path: Path) -> tuple[str, dict[str, float]] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        date_str = str(raw.get("date") or "")
        rates_raw = raw.get("krw_per_unit") or {}
        if not isinstance(rates_raw, dict) or not rates_raw:
            return None
        rates = {str(k).upper(): float(v) for k, v in rates_raw.items() if float(v) > 0}
        return (date_str, rates) if rates else None
    except Exception:
        return None


def _save_disk_cache(path: Path, date_str: str, rates: dict[str, float]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"date": date_str, "krw_per_unit": rates}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except Exception as exc:
        logging.warning("FX rate cache save failed: %s", str(exc)[:120])


def _fetch_live_rates() -> dict[str, float] | None:
    url = os.environ.get("FX_API_URL", FX_API_URL).strip() or FX_API_URL
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "teemo-news-translation/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=FX_TIMEOUT_SECONDS) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        logging.warning("FX rate fetch failed: %s", str(exc)[:120])
        return None
    if not isinstance(payload, dict) or payload.get("result") != "success":
        return None
    raw_rates = payload.get("rates")
    if not isinstance(raw_rates, dict):
        return None
    krw_per_unit: dict[str, float] = {}
    for code, per_krw in raw_rates.items():
        try:
            val = float(per_krw)
        except (TypeError, ValueError):
            continue
        if val > 0:
            krw_per_unit[str(code).upper()] = 1.0 / val
    return krw_per_unit or None


def get_daily_rates(*, allow_network: bool = True) -> dict[str, float]:
    """Return mapping of currency code -> KRW per 1 unit, cached once per UTC day."""
    global _MEMORY_CACHE
    today = _today_utc()
    path = _cache_path()
    with _LOCK:
        if _MEMORY_CACHE is not None and _MEMORY_CACHE[0] == today:
            return _MEMORY_CACHE[1]
        disk = _load_disk_cache(path)
        if disk is not None and disk[0] == today:
            _MEMORY_CACHE = disk
            return disk[1]
        if allow_network and os.environ.get("FX_ANNOTATE_DISABLE_NETWORK", "").strip() != "1":
            live = _fetch_live_rates()
            if live:
                _save_disk_cache(path, today, live)
                _MEMORY_CACHE = (today, live)
                return live
        # Fail-open: reuse stale cache if network is unavailable.
        if disk is not None:
            _MEMORY_CACHE = (disk[0], disk[1])
            return disk[1]
        if _MEMORY_CACHE is not None:
            return _MEMORY_CACHE[1]
        return {}


def _parse_korean_amount(raw: str) -> float:
    total = 0.0
    for part in _AMOUNT_PART_RE.finditer(raw):
        number_str = part.group("number").replace(",", "")
        try:
            number = float(number_str)
        except ValueError:
            continue
        scale = part.group("scale") or ""
        total += number * _SCALE.get(scale, 1)
    return total


def format_krw_approx(krw: float) -> str:
    """Format a KRW value cleanly for Korean news parenthetical display."""
    if krw <= 0:
        return ""
    if krw >= 1_000_000_000_000:
        # Round to nearest 100M KRW (억).
        eok_total = round(krw / 100_000_000)
        jo, eok = divmod(eok_total, 10_000)
        if eok:
            return f"{jo:,}조 {eok:,}억 원"
        return f"{jo:,}조 원"
    if krw >= 10_000_000_000:
        # >= 100억: round to nearest 억.
        eok = round(krw / 100_000_000)
        return f"{eok:,}억 원"
    if krw >= 100_000_000:
        # 1억 ~ 99억: round to nearest 1,000만 (0.1억) for concise reading.
        man1000_total = round(krw / 10_000_000)
        eok, rem_1000man = divmod(man1000_total, 10)
        if rem_1000man:
            return f"{eok:,}억 {rem_1000man * 1000:,}만 원"
        return f"{eok:,}억 원"
    if krw >= 10_000:
        man = round(krw / 10_000)
        return f"{man:,}만 원"
    if krw >= 100:
        won = int(round(krw / 10.0) * 10)
        return f"{won:,}원"
    return f"{int(round(krw)):,}원"


def annotate_krw(
    text: str,
    *,
    rates: Mapping[str, float] | None = None,
    allow_network: bool = True,
) -> str:
    """Append '(약 한화 ...)' after foreign-currency amounts in translated Korean text."""
    if not text:
        return text
    if os.environ.get("FX_ANNOTATE_ENABLED", "1").strip() == "0":
        return text
    active_rates = rates if rates is not None else get_daily_rates(allow_network=allow_network)
    if not active_rates:
        return text

    def _replace(match: re.Match[str]) -> str:
        full = match.group(0)
        end = match.end()
        if _ALREADY_KRW_RE.match(text[end:]):
            return full
        code = ""
        for group_name, cur_code in _UNIT_CODES.items():
            if match.group(group_name) is not None:
                code = cur_code
                break
        if not code:
            return full
        if code == "GBP" and "파운드" in full:
            ctx_start = max(0, match.start() - 60)
            ctx_end = min(len(text), end + 60)
            if _POUND_WEIGHT_CONTEXT_RE.search(text[ctx_start:ctx_end]):
                if _ALREADY_KG_RE.match(text[end:]):
                    return full
                pounds = _parse_korean_amount(match.group("amount"))
                if pounds <= 0:
                    return full
                kg = pounds * _LB_TO_KG
                return f"{full}(약 {kg:.1f}kg)"
        rate = active_rates.get(code)
        if not rate or rate <= 0:
            return full
        amount = _parse_korean_amount(match.group("amount"))
        if amount <= 0:
            return full
        formatted = format_krw_approx(amount * rate)
        if not formatted:
            return full
        return f"{full}(약 한화 {formatted})"

    return _MONEY_RE.sub(_replace, text)
