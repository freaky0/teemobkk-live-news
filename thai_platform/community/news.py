"""Strictly read-only projection of the existing Thai news database.

No collector imports, ORM registration, migration, translation or source fetch.
An unavailable visibility policy fails closed on every read path.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta, timezone as dt_timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.html import strip_tags

class NewsUnavailable(Exception):
    pass

@dataclass(frozen=True)
class NewsPage:
    items: list
    total: int
    page: int
    page_size: int = 20
    categories: tuple = ()
    category: str = ''
    region_groups: tuple = ()
    region_group: str = ''

    @property
    def has_next(self):
        return self.page * self.page_size < self.total

    @property
    def has_previous(self):
        return self.page > 1


def public_id(link):
    return sha256(link.encode('utf-8')).hexdigest()


def safe_url(value):
    try:
        parsed = urlsplit(value)
        return bool(parsed.scheme in ('http','https') and parsed.hostname and not parsed.username and not parsed.password and not any(ord(c)<33 for c in value))
    except (TypeError,ValueError):
        return False


_SAFE_LINK_RE = re.compile(r'^https?://[A-Za-z0-9.-]+(?::[0-9]*)?(?:[/?#].*)?$', re.IGNORECASE | re.DOTALL)
_CONTROL_OR_SPACE_RE = re.compile(r'[\x00-\x20]')


def _link_is_safe(value):
    """safe_url() with a fast accept path for ordinary publisher URLs.

    The regex only accepts links that provably satisfy safe_url() (http(s)
    scheme, non-empty ASCII host, optional numeric port, no userinfo in the
    authority, no control/space characters anywhere); everything else is
    decided by safe_url() itself, so the contract is unchanged.
    """
    if not isinstance(value, str) or _CONTROL_OR_SPACE_RE.search(value):
        return safe_url(value)
    if _SAFE_LINK_RE.match(value):
        return True
    return safe_url(value)


# --- Short-lived process-local cache for the expensive COUNT / category scans ---
# Keys embed the configured DB path plus the DB/WAL file stat, so a changed
# database (collector write, test fixture insert) is a different key even
# inside the TTL window. The TTL only bounds staleness when the file stat
# somehow stays identical.
_NEWS_CACHE = {}
_NEWS_CACHE_LOCK = threading.Lock()
_NEWS_CACHE_TTL_SECONDS = 30
_CACHE_MISS = object()
# Only publish articles to the Thai/community site once BOTH title and body
# translation are complete, so clicking any card always opens a substantive read.
MIN_COMPLETE_BODY_CHARS = 200


def clear_news_cache():
    with _NEWS_CACHE_LOCK:
        _NEWS_CACHE.clear()


def _db_cache_token():
    value = getattr(settings, 'POST_NEWS_DB', '') or ''
    token = [str(value)]
    for suffix in ('', '-wal'):
        try:
            stat = Path(str(value) + suffix).expanduser().stat()
            token.append((stat.st_mtime_ns, stat.st_size))
        except (OSError, ValueError):
            token.append(None)
    return tuple(token)


def _cache_get(key):
    with _NEWS_CACHE_LOCK:
        entry = _NEWS_CACHE.get(key)
        if entry is None or entry[0] <= time.monotonic():
            return _CACHE_MISS
        return entry[1]


def _cache_put(key, value):
    with _NEWS_CACHE_LOCK:
        if len(_NEWS_CACHE) > 512:
            now = time.monotonic()
            for stale in [k for k, entry in _NEWS_CACHE.items() if entry[0] <= now]:
                del _NEWS_CACHE[stale]
        _NEWS_CACHE[key] = (time.monotonic() + _NEWS_CACHE_TTL_SECONDS, value)


def _hidden_fingerprint():
    ids = _hidden_article_ids()
    digest = sha256('\n'.join(sorted(ids)).encode('utf-8')).hexdigest()
    return (len(ids), digest)


def _cache_key(kind, clause, params, extra=()):
    # visibility() params are [region, lower, upper, *hidden_sources]; the
    # moving time bounds must not be part of the key or it would never hit.
    semantic = (params[0],) + tuple(params[3:]) if len(params) >= 3 else tuple(params)
    return (kind, _db_cache_token(), clause, semantic, extra)


def _utc_bound(value, suffix=''):
    if timezone.is_naive(value):
        value = value.replace(tzinfo=dt_timezone.utc)
    return value.astimezone(dt_timezone.utc).strftime('%Y-%m-%dT%H:%M:%S') + suffix


def _normalized_text(text):
    return ''.join(ch.lower() for ch in (text or '') if ch.isalnum())


def clean_summary(title, summary):
    """Drop a summary that is just the title repeated.

    Titles and summaries come from different collector fields, but some rows
    store the headline again as the summary. Compare with whitespace and
    punctuation removed so ``"속보: 제목!"`` and ``"속보 제목"`` count as the
    same text; a leading title repetition is stripped instead of blanking a
    summary that still carries real content after it.
    """
    clean_title = strip_tags(title or '').strip()
    clean_text = strip_tags(summary or '').strip()
    if not clean_text:
        return ''
    norm_title = _normalized_text(clean_title)
    norm_summary = _normalized_text(clean_text)
    if not norm_title or not norm_summary:
        return clean_text
    if norm_summary == norm_title:
        return ''
    if len(norm_title) >= 2 and norm_summary.startswith(norm_title):
        consumed = 0
        cut = len(clean_text)
        for index, char in enumerate(clean_text):
            if char.isalnum():
                consumed += 1
                if consumed == len(norm_title):
                    cut = index + 1
                    break
        remainder = re.sub(r'^[^\w]+', '', clean_text[cut:], flags=re.UNICODE).strip()
        if len(_normalized_text(remainder)) < 4:
            return ''
        return remainder
    if len(norm_title) >= 2 and norm_title in norm_summary and len(norm_title) * 5 >= len(norm_summary) * 4:
        return ''
    return clean_text


_dedupe_summary = clean_summary
dedupe_summary = clean_summary


@contextmanager
def open_news():
    value = getattr(settings,'POST_NEWS_DB','')
    if not value:
        raise NewsUnavailable('News is not configured.')
    conn = None
    try:
        # mode=ro refuses creation and writes. query_only is an additional guard.
        path = Path(value).expanduser().resolve(strict=True)
        conn = sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        deadline = time.monotonic()+5
        conn.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
        conn.create_function('public_id',1,public_id,deterministic=True)
        conn.create_function('safe_url',1,safe_url,deterministic=True)
        yield conn
    except (sqlite3.Error,OSError,ValueError,TypeError) as exc:
        raise NewsUnavailable('News cannot be read safely.') from exc
    finally:
        if conn is not None:
            conn.close()


def _hidden_article_ids():
    """Return article IDs hidden by Thai platform operators."""
    from .models import HiddenNewsArticle
    return frozenset(HiddenNewsArticle.objects.values_list('article_id', flat=True))


def _normalize_source_name(name):
    return re.sub(r'[^a-z0-9가-힣]+', ' ', str(name or '').casefold()).strip()


def _source_is_hidden(source, original_source, hidden_sources):
    if not hidden_sources:
        return False
    norm_hidden = [_normalize_source_name(s) for s in hidden_sources if _normalize_source_name(s)]
    for candidate in (source, original_source):
        norm_cand = _normalize_source_name(candidate)
        if not norm_cand:
            continue
        for blocked in norm_hidden:
            if norm_cand == blocked or norm_cand.startswith(blocked + ' '):
                return True
    return False


_INFER_CATEGORY_RULES = (
    ('금리', re.compile(r'금리|연준|fed\b|fomc|국채|수익률|중앙은행|boj|ecb|기준금리|채권', re.I)),
    ('ETF·수급', re.compile(r'\betf\b|유입|유출|순매수|순매도|펀드|운용사', re.I)),
    ('주식·원자재', re.compile(r'증시|주식|s&p|나스닥|nasdaq|다우|코스피|니케이|실적|배당|유가|원유|브렌트|금값|은값|구리|원자재|천연가스', re.I)),
    ('스테이블코인', re.compile(r'스테이블코인|stablecoin|usdt|usdc|테더', re.I)),
    ('이더리움·알트', re.compile(r'이더리움|\beth\b|솔라나|\bsol\b|xrp|리플|도지코인|알트코인|altcoin', re.I)),
    ('규제·정책', re.compile(r'규제|관세|법안|위원회|승인|sec\b|cftc|의회|대통령|백악관|정부|세금|과세|제재', re.I)),
    ('지정학', re.compile(r'전쟁|공습|미사일|드론|휴전|외교|안보|유엔|이란|이스라엘|러시아|우크라이나|대만|중국군', re.I)),
    ('거시경제', re.compile(r'인플레|물가|cpi|pce|gdp|고용|실업|무역|수출|수입|환율|달러|엔화|바트|경기|성장률|제조업', re.I)),
    ('시장·가격', re.compile(r'비트코인|\bbtc\b|암호화폐|가상자산|코인|급등|급락|상승|하락|돌파|저항선|지지선', re.I)),
)


def infer_category(title, category=''):
    current = (category or '').strip()
    if current and current != '일반':
        return current
    text = strip_tags(title or '').strip()
    for label, pattern in _INFER_CATEGORY_RULES:
        if pattern.search(text):
            return label
    return current or '일반'


def visibility(conn, region='태국'):
    required={'articles','hidden_links','settings','filter_rules','filter_hits','filter_keeps'}
    tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not required.issubset(tables):
        raise NewsUnavailable('Required visibility policy is unavailable.')
    # Read only this non-secret setting; never enumerate service settings.
    row=conn.execute("SELECT value FROM settings WHERE name='hidden_sources'").fetchone()
    try:
        off=json.loads(row[0]) if row else []
    except (ValueError,TypeError) as exc:
        raise NewsUnavailable('Visibility policy is invalid.') from exc
    if not isinstance(off,list) or not all(isinstance(s,str) for s in off):
        raise NewsUnavailable('Visibility policy is invalid.')
    now=timezone.now()
    article_cols={r[1] for r in conn.execute('PRAGMA table_info(articles)')}
    # Plain ISO-8601 UTC string comparison: both 'Z' and '+00:00' timestamps
    # sort lexicographically, so this range can use the
    # (region, published_at DESC) indexes instead of a date-function full scan.
    # Lower bound is second precision with no suffix (every suffixed form of
    # that second sorts after it); the upper bound is now+1minute with a 'Z'
    # suffix so a timestamp at the exact cut-off second in either 'Z' or
    # '+00:00' form still compares <= upper.
    lower=_utc_bound(now-timedelta(days=30))
    upper=_utc_bound(now+timedelta(minutes=1),suffix='Z')
    conditions=[
        'a.region = ?',
        "a.post_status IN ('ready','legacy')",
        "TRIM(COALESCE(a.title_ko,'')) <> ''",
        # Cheap SQL pre-filter only. The exact safe_url() contract (userinfo,
        # control characters, non-http schemes, missing host) is enforced in
        # Python on fetched rows / counted rows by the callers below.
        "a.link LIKE 'http%'",
        'a.published_at >= ? AND a.published_at <= ?',
        'NOT EXISTS (SELECT 1 FROM hidden_links h WHERE h.link=a.link)',
        'NOT EXISTS (SELECT 1 FROM filter_hits h JOIN filter_rules r ON r.id=h.rule_id WHERE h.link=a.link AND r.enabled=1 AND NOT EXISTS (SELECT 1 FROM filter_keeps k WHERE k.link=a.link))',
    ]
    if 'full_text_ko' in article_cols:
        conditions.append("TRIM(COALESCE(a.summary_ko,'')) <> ''")
        conditions.append(f"length(TRIM(COALESCE(a.full_text_ko,''))) >= {MIN_COMPLETE_BODY_CHARS}")
    else:
        conditions.append("(TRIM(COALESCE(a.summary,'')) = '' OR TRIM(COALESCE(a.summary_ko,'')) <> '')")
    params=[region,lower,upper]
    if off:
        conditions.append('a.source NOT IN ('+','.join('?' for _ in off)+')')
        params.extend(off)
        if 'original_source' in article_cols:
            conn.create_function(
                'source_is_hidden',
                2,
                lambda src, orig: 1 if _source_is_hidden(src, orig, off) else 0,
            )
            conditions.append('source_is_hidden(a.source, a.original_source) = 0')
    hidden_ids=_hidden_article_ids()
    if hidden_ids:
        conn.create_function('platform_hidden',1,lambda link: 1 if public_id(link) in hidden_ids else 0)
        conditions.append('platform_hidden(a.link) = 0')
    return conditions,params


def _exact_visible_count(conn, clause, params, extra=()):
    """COUNT(*) over rows that also pass safe_url() in Python, TTL-cached."""
    key = _cache_key('count', clause, params, extra)
    cached = _cache_get(key)
    if cached is not _CACHE_MISS:
        return cached
    rows = conn.execute('SELECT a.link FROM articles a WHERE ' + clause, params).fetchall()
    total = sum(1 for row in rows if _link_is_safe(row['link']))
    _cache_put(key, total)
    return total


def _visible_categories(conn, clause, params, extra=()):
    """Distinct categories of safe visible rows, TTL-cached (SQLite NOCASE order)."""
    key = _cache_key('categories', clause, params, extra)
    cached = _cache_get(key)
    if cached is not _CACHE_MISS:
        return cached
    rows = conn.execute(
        "SELECT a.link, TRIM(COALESCE(a.category,'')) AS category FROM articles a WHERE " + clause,
        params,
    ).fetchall()
    categories = tuple(sorted(
        {row['category'] for row in rows if row['category'] and _link_is_safe(row['link'])},
        key=lambda value: value.lower(),
    ))
    _cache_put(key, categories)
    return categories


def _select_visible(conn, fields, clause, params, skip=0, limit=20):
    """Fetch ``limit`` safe rows after skipping ``skip`` safe rows.

    SQL OFFSET advances over unfiltered rows while Python counts only safe
    rows toward the offset, so pagination stays exact even when unsafe rows
    are interleaved. Batching bounds how many rows are held at once.
    """
    collected = []
    sql_offset = 0
    remaining_skip = skip
    batch = 1000 if limit > 100 else max(limit * 2, 20)
    while len(collected) < limit:
        chunk = conn.execute(
            'SELECT ' + fields + ' FROM articles a WHERE ' + clause
            + ' ORDER BY a.published_at DESC,a.link LIMIT ? OFFSET ?',
            list(params) + [batch, sql_offset],
        ).fetchall()
        if not chunk:
            break
        sql_offset += len(chunk)
        for row in chunk:
            if not _link_is_safe(row['link']):
                continue
            if remaining_skip > 0:
                remaining_skip -= 1
                continue
            collected.append(row)
            if len(collected) >= limit:
                break
        if len(chunk) < batch:
            break
    return collected


FIELDS='a.link,a.title_ko,a.summary_ko,a.source,a.original_source,a.category,a.published_at'

# The public feed stores Thai-wide articles, not province metadata. Match the
# places named in the Korean headline or summary and expose a small, curated set
# of regional groups. Keep aliases here so the groups can be expanded safely.
REGION_GROUPS = (
    ('north', '북부'),
    ('central', '중부'),
    ('south', '남부'),
)
REGION_ALIASES = {
    'north': (
        '북부', '북부 태국', '태국 북부', 'Northern Thailand',
        '치앙마이', 'Chiang Mai', 'Chiangmai',
        '치앙라이', 'Chiang Rai', 'Chiangrai',
        '람빵', '람팡', 'Lampang', '람푼', 'Lamphun',
        '매홍손', 'Mae Hong Son', '파야오', 'Phayao', '프래', 'Phrae',
    ),
    'central': (
        '중부', '중부 태국', '태국 중부', 'Central Thailand',
        '방콕', 'Bangkok', '논타부리', 'Nonthaburi', '파타야', 'Pattaya',
        '촌부리', 'Chonburi', 'Chon Buri',
        '사뭇쁘라깐', '사뭇프라칸', 'Samut Prakan',
        '빠툼타니', '빠툼 타니', 'Pathum Thani',
        '아유타야', 'Ayutthaya', '나콘빠톰', '나콘파톰', 'Nakhon Pathom',
    ),
    'south': (
        '남부', '남부 태국', '태국 남부', 'Southern Thailand',
        '푸껫', '푸켓', 'Phuket', '끄라비', '크라비', 'Krabi',
        '핫야이', 'Hat Yai', 'Hatyai', '송클라', 'Songkhla',
        '코사무이', '꼬사무이', 'Koh Samui', 'Ko Samui',
        '수랏타니', 'Surat Thani', '팡아', '팡응아', 'Phang Nga',
        '뜨랑', '트랑', 'Trang', '나콘시탐마랏', 'Nakhon Si Thammarat',
        '사툰', 'Satun', '파타니', '빠따니', 'Pattani', '얄라', 'Yala',
        '나라티왓', 'Narathiwat',
    ),
}


_TRAILING_PUBLISHER_RE = re.compile(r'\s+[-|–—]\s+([^|–—-]{2,40})$')
_CRYPTO_SOURCE_TOKENS = (
    'bitcoin', 'btc', 'crypto', 'coin', 'ethereum', 'defi', 'the block',
    'decrypt', 'bloomingbit', 'kucoin', 'binance', 'bitbo', 'weex',
    'glassnode', 'santiment', 'whale', 'tokenpost', 'messari', 'dailycoin',
    '코인데스크', '코인니스', '비트코인', '크립토', '데일리코인',
)
_CRYPTO_CATEGORIES = frozenset({
    '이더리움·알트', '스테이블코인', '온체인·기관', '채굴',
})
_CRYPTO_TEXT_RE = re.compile(
    r'bitcoin|비트코인|\bbtc\b|ethereum|이더리움|\beth\b|crypto|크립토|'
    r'가상자산|가상화폐|암호화폐|solana|솔라나|xrp|리플|stablecoin|스테이블코인|'
    r'coinbase|코인베이스|binance|바이낸스|defi|디파이|altcoin|알트코인|'
    r'usdt|usdc|blockchain|블록체인|satoshi|사토시|halving|반감기|'
    r'dogecoin|도지코인|memecoin|밈코인|hyperliquid|하이퍼리퀴드|'
    r'microstrategy|비트마인|bitmine|채굴|온체인|on-chain|토큰화|디지털 자산',
    re.I,
)
_GEO_SOURCES = frozenset({'sbhnews', 'al jazeera', 'mehr news', 'isna', 'irna'})
_MACRO_KEYWORD_RE = re.compile(
    r'금리|연준|fed\b|fomc|인플레|cpi|pce|gdp|고용|관세|국채|수익률|달러|환율|바트|엔화|'
    r'유가|원유|천연가스|금값|은값|구리|원자재|증시|주식|s&p|나스닥|nasdaq|다우|코스피|니케이|'
    r'실적|배당|ipo|인수|합병|중앙은행|boj|ecb|무역|수출|수입|부동산|은행|대출|펀드|etf',
    re.I,
)
_GLOBAL_MAX_CRYPTO_PER_PAGE = 4
_GLOBAL_MAX_GEO_PER_PAGE = 4
_GLOBAL_MAX_PER_SOURCE_PER_PAGE = 2
_GLOBAL_POOL_MAX_ROWS = 600


def clean_title(title, source=''):
    """Strip redundant trailing publisher suffixes like ' - 비트코인 매거진'."""
    text = strip_tags(title or '').strip()
    match = _TRAILING_PUBLISHER_RE.search(text)
    if not match:
        return text
    suffix = match.group(1).strip()
    prefix = text[:match.start()].strip()
    if len(prefix) < 12:
        return text
    norm_suffix = _normalized_text(suffix)
    norm_source = _normalized_text(source)
    if not norm_suffix:
        return text
    is_known_suffix = (
        (norm_source and (norm_suffix in norm_source or norm_source in norm_suffix))
        or any(tok in suffix.lower() for tok in (
            'news', 'times', 'post', 'magazine', 'finance', 'yahoo', 'kucoin',
            'bitbo', 'coin', 'crypto', '매거진', '코인', '브리핑', '파이낸스',
            '프라임엑스비티', '블루밍비트', '토큰포스트', '저널', '리포트', '트레이딩뷰',
        ))
    )
    return prefix if is_known_suffix else text


def _global_topic_bucket(row):
    """Classify a global article row into 'crypto', 'geo', or 'macro'."""
    row_keys = row.keys()
    asset = (row['asset'] if 'asset' in row_keys else '') or ''
    category = (row['category'] or '').strip()
    source = ((row['original_source'] or row['source'] or '')).strip().lower()
    title = (row['title_ko'] or '').strip()
    if asset.upper() in {'BTC', 'ETH', 'SOL', 'XRP'} or category in _CRYPTO_CATEGORIES:
        return 'crypto'
    if any(tok in source for tok in _CRYPTO_SOURCE_TOKENS):
        return 'crypto'
    if _CRYPTO_TEXT_RE.search(title):
        return 'crypto'
    if category == '지정학' or (source in _GEO_SOURCES and not _MACRO_KEYWORD_RE.search(title)):
        return 'geo'
    return 'macro'


def _title_tokens(title):
    cleaned = clean_title(title)
    return {tok for tok in re.findall(r'[0-9A-Za-z가-힣]{2,}', cleaned.lower()) if len(tok) >= 2}


def _is_near_duplicate_title(title, seen_titles, seen_token_sets):
    norm = _normalized_text(clean_title(title))
    if not norm:
        return False
    prefix = norm[:28]
    if len(prefix) >= 24 and prefix in seen_titles:
        return True
    tokens = _title_tokens(title)
    if len(tokens) >= 4:
        for prev in seen_token_sets:
            union = len(tokens | prev)
            if union and len(tokens & prev) / union >= 0.72:
                return True
    return False


def _select_balanced_global(conn, fields, clause, params, skip=0, limit=20):
    """Select balanced global economic articles with topic/source caps and dedupe."""
    pool_size = _GLOBAL_POOL_MAX_ROWS if (skip + limit) <= _GLOBAL_POOL_MAX_ROWS else min((skip + limit) * 2, 1200)
    pool = _select_visible(conn, fields, clause, params, skip=0, limit=pool_size)
    if not pool:
        return []

    # Deduplicate near-identical headlines while preserving newest-first order.
    unique_rows = []
    seen_prefixes = set()
    seen_token_sets = []
    for row in pool:
        title = row['title_ko'] or ''
        if _is_near_duplicate_title(title, seen_prefixes, seen_token_sets):
            continue
        norm = _normalized_text(clean_title(title))
        if len(norm) >= 24:
            seen_prefixes.add(norm[:28])
        toks = _title_tokens(title)
        if len(toks) >= 4:
            seen_token_sets.append(toks)
        unique_rows.append((row, _global_topic_bucket(row)))

    buckets = {'macro': [], 'geo': [], 'crypto': []}
    for row, bucket in unique_rows:
        buckets[bucket].append(row)

    # Assign into deterministic pages of `page_size` so page 1 and page 2 never overlap.
    page_size = max(1, min(int(limit), 20))
    needed_total = skip + page_size
    arranged = []
    used_links = set()

    while len(arranged) < needed_total:
        page_rows = []
        source_counts = {}
        bucket_counts = {'macro': 0, 'geo': 0, 'crypto': 0}

        def pick_from(bucket_name, quota, ignore_source_cap=False):
            picked = 0
            for candidate in buckets[bucket_name]:
                if len(page_rows) >= page_size or bucket_counts[bucket_name] >= quota:
                    break
                link = candidate['link']
                if link in used_links:
                    continue
                src = (candidate['original_source'] or candidate['source'] or '').strip().lower()
                if not ignore_source_cap and src and source_counts.get(src, 0) >= _GLOBAL_MAX_PER_SOURCE_PER_PAGE:
                    continue
                used_links.add(link)
                page_rows.append(candidate)
                bucket_counts[bucket_name] += 1
                if src:
                    source_counts[src] = source_counts.get(src, 0) + 1
                picked += 1
            return picked

        macro_target = max(0, page_size - _GLOBAL_MAX_CRYPTO_PER_PAGE - _GLOBAL_MAX_GEO_PER_PAGE)
        pick_from('macro', macro_target)
        pick_from('geo', _GLOBAL_MAX_GEO_PER_PAGE)
        pick_from('crypto', _GLOBAL_MAX_CRYPTO_PER_PAGE)

        # Backfill remaining slots: macro first, then geo, then crypto.
        for bname in ('macro', 'geo', 'crypto'):
            if len(page_rows) >= page_size:
                break
            pick_from(bname, page_size)
        for bname in ('macro', 'geo', 'crypto'):
            if len(page_rows) >= page_size:
                break
            pick_from(bname, page_size, ignore_source_cap=True)

        if not page_rows:
            break
        page_rows.sort(key=lambda r: (r['published_at'] or '', r['link']), reverse=True)
        arranged.extend(page_rows)

    return arranged[skip:skip + limit]


def projection_fields(conn, include_full_text=False):
    columns={row['name'] for row in conn.execute('PRAGMA table_info(articles)')}
    source_url=(
        "CASE WHEN safe_url(a.original_link)=1 THEN a.original_link ELSE a.link END AS source_url"
        if 'original_link' in columns else 'a.link AS source_url'
    )
    if 'image_url' in columns:
        image="CASE WHEN safe_url(a.image_url)=1 AND lower(a.image_url) LIKE 'https://%' THEN a.image_url ELSE '' END AS image_url"
    else:
        image="'' AS image_url"
    if 'video_url' in columns:
        video="CASE WHEN safe_url(a.video_url)=1 AND lower(a.video_url) LIKE 'https://%' THEN a.video_url ELSE '' END AS video_url"
    else:
        video="'' AS video_url"
    asset_col = "a.asset AS asset" if 'asset' in columns else "'' AS asset"
    fields=FIELDS+','+asset_col+','+source_url+','+image+','+video
    if include_full_text:
        full_text="a.full_text_ko" if 'full_text_ko' in columns else "''"
        fields+=','+full_text+' AS full_text'
    return fields


def project_video(value):
    """Return a playable URL only for direct files and explicitly supported embeds."""
    if not safe_url(value):
        return {'kind':'','url':'','embed_url':''}
    parsed=urlsplit(value)
    if parsed.scheme.lower()!='https':
        return {'kind':'','url':'','embed_url':''}
    host=(parsed.hostname or '').lower().rstrip('.')
    path_parts=[part for part in parsed.path.split('/') if part]
    suffix=Path(parsed.path).suffix.lower()
    if suffix in {'.mp4','.m4v','.webm','.ogv','.ogg'}:
        return {'kind':'file','url':value,'embed_url':''}

    video_id=''
    if host in {'youtube.com','www.youtube.com','m.youtube.com','youtube-nocookie.com','www.youtube-nocookie.com','youtu.be'}:
        if host=='youtu.be' and path_parts:
            video_id=path_parts[0]
        elif path_parts and path_parts[0] in {'embed','v','shorts','live'} and len(path_parts)>1:
            video_id=path_parts[1]
        elif path_parts and path_parts[0]=='watch':
            video_id=parse_qs(parsed.query).get('v',[''])[0]
        if re.fullmatch(r'[A-Za-z0-9_-]{11}',video_id):
            return {'kind':'embed','url':'','embed_url':'https://www.youtube-nocookie.com/embed/'+video_id}
    if host in {'vimeo.com','www.vimeo.com','player.vimeo.com'} and path_parts:
        video_id=path_parts[-1] if path_parts[-1].isdigit() else ''
        if video_id:
            return {'kind':'embed','url':'','embed_url':'https://player.vimeo.com/video/'+video_id}
    return {'kind':'','url':'','embed_url':''}


def _normalize_image_url(value):
    url = (value or '').strip()
    if url.startswith('https://mpics-cdn.mgronline.com/'):
        return 'https://mpics2.mgronline.com/' + url[len('https://mpics-cdn.mgronline.com/'):]
    return url


def project(row):
    published=parse_datetime(row['published_at'])
    if published and timezone.is_naive(published):
        published=published.replace(tzinfo=dt_timezone.utc)
    video=project_video(row['video_url'] or '')
    source=(row['original_source'] or row['source'] or '').strip()
    title=clean_title(row['title_ko'], source=source)
    article = {
        'id':public_id(row['link']),
        'title':title,
        'summary':clean_summary(title,row['summary_ko'] or ''),
        'source':source,
        'category':infer_category(title, row['category']),
        'published_at':published,
        'source_url':row['source_url'],
        'image_url':_normalize_image_url(row['image_url']),
        'video_kind':video['kind'],
        'video_url':video['url'],
        'video_embed_url':video['embed_url'],
    }
    if 'full_text' in row.keys():
        article['full_text']=strip_tags(row['full_text'] or '').strip()
    return article


def list_articles(page=1,query='',page_size=20,category='',region_group='',include_categories=False,region='태국'):
    page=max(1,min(int(page),10000))
    page_size=max(1,min(int(page_size),20))
    if region not in {'태국','글로벌'}:
        raise ValueError('Unsupported news region.')
    with open_news() as conn:
        conn.execute('BEGIN') # Consistent policy, count and rows in one read snapshot.
        conditions,params=visibility(conn,region=region)
        fields=projection_fields(conn)
        hidden_extra=_hidden_fingerprint()
        if include_categories:
            categories=_visible_categories(conn,' AND '.join(conditions),params,extra=hidden_extra)
        else:
            categories=()
        category=category.strip()[:200] if isinstance(category,str) else ''
        if category not in categories:
            category=''
        region_group=region_group.strip() if isinstance(region_group,str) else ''
        if region_group not in REGION_ALIASES:
            region_group=''
        if query:
            needle='%'+query[:200].replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
            conditions.append("(a.title_ko LIKE ? ESCAPE '\\' OR a.summary_ko LIKE ? ESCAPE '\\')")
            params.extend([needle,needle])
        if category:
            conditions.append("TRIM(COALESCE(a.category,'')) = ?")
            params.append(category)
        if region_group:
            aliases=REGION_ALIASES[region_group]
            conditions.append('('+' OR '.join(
                "COALESCE(a.title_ko,'') LIKE ? ESCAPE '\\' OR COALESCE(a.summary_ko,'') LIKE ? ESCAPE '\\'"
                for _ in aliases
            )+')')
            for alias in aliases:
                needle='%'+alias.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
                params.extend((needle,needle))
        clause=' AND '.join(conditions)
        total=_exact_visible_count(conn,clause,params,extra=hidden_extra)
        if region=='글로벌' and not query and not category:
            rows=_select_balanced_global(conn,fields,clause,params,skip=(page-1)*page_size,limit=page_size)
        else:
            rows=_select_visible(conn,fields,clause,params,skip=(page-1)*page_size,limit=page_size)
        region_groups=REGION_GROUPS if region=='태국' else ()
        return NewsPage([project(row) for row in rows],total,page,page_size,categories,category,region_groups,region_group)


def get_article(article_id, include_full_text=False):
    if len(article_id)!=64 or any(c not in '0123456789abcdef' for c in article_id):
        return None
    with open_news() as conn:
        conn.execute('BEGIN')
        fields=projection_fields(conn,include_full_text=include_full_text)
        # Fast path: an indexed public_id (articles.public_id column or the
        # article_public_ids mapping table) resolves the link in O(1); the
        # visibility policy is then checked for that single row. When the
        # mapping is absent or has no entry yet (e.g. an article collected
        # after the last backfill) fall back to the SHA-256 UDF scan so the
        # public contract is unchanged.
        found_link = None
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(articles)')}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'public_id' in columns:
            hit = conn.execute('SELECT a.link FROM articles a WHERE a.public_id=?', (article_id,)).fetchone()
            if hit:
                found_link = hit['link']
        if found_link is None and 'article_public_ids' in tables:
            hit = conn.execute('SELECT link FROM article_public_ids WHERE public_id=?', (article_id,)).fetchone()
            if hit:
                found_link = hit['link']
        # The same database contains Thai-local and root/global news. The newsroom
        # listing stays Thai-focused, while a root story can reuse this member detail
        # page, likes, and comments through its stable public ID.
        if found_link is not None:
            for region in ('태국','글로벌'):
                conditions, params = visibility(conn, region=region)
                conditions.append('a.link=?')
                row = conn.execute(
                    'SELECT ' + fields + ' FROM articles a WHERE ' + ' AND '.join(conditions),
                    params + [found_link],
                ).fetchone()
                if row:
                    return project(row) if _link_is_safe(row['link']) else None
            return None
        for region in ('태국','글로벌'):
            conditions,params=visibility(conn,region=region)
            conditions.append('public_id(a.link)=?')
            row=conn.execute(
                'SELECT '+fields+' FROM articles a WHERE '+' AND '.join(conditions),
                params+[article_id],
            ).fetchone()
            if row and _link_is_safe(row['link']):
                return project(row)
        return None


def sitemap_article_count():
    with open_news() as conn:
        conn.execute('BEGIN')
        conditions,params=visibility(conn)
        return _exact_visible_count(conn,' AND '.join(conditions),params,extra=_hidden_fingerprint())


def sitemap_articles(limit=50000, offset=0):
    limit=max(1,min(int(limit),50000))
    offset=max(0,int(offset))
    with open_news() as conn:
        conn.execute('BEGIN')
        conditions,params=visibility(conn)
        rows=_select_visible(
            conn,'a.link,a.published_at',' AND '.join(conditions),params,
            skip=offset,limit=limit,
        )
        return [
            {'id':public_id(row['link']),'published_at':parse_datetime(row['published_at'])}
            for row in rows
        ]
