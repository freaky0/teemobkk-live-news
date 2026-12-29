"""Market-first public homepage, independent of dashboard templates.

Homepage market-view teasers use the matching sections in the Substack archive API.
Script previews are actual publication images, never reconstructed charts.
"""
import sys
from pathlib import Path

# Repository-root bootstrap: this file lives under pages/build/, but the code is
# imported as pages.build.<module> with the repository root on sys.path.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from html import escape


import json
import re
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from pages.build import theme

_SUBSTACK_POSTS_URL = "https://teemobkk.substack.com/api/v1/posts?limit=50"
# Substack section IDs are taken from the publication's live archive API.
SUBSTACK_PERSPECTIVES_SECTION_ID = 463490  # /s/319 — 관점 분석
SUBSTACK_TRADING_SECTION_ID = 498384       # /s/5d2 — 트레이딩
_CACHE_FILES = {
    SUBSTACK_PERSPECTIVES_SECTION_ID: _REPO_ROOT / "perspectives_cache.json",
    SUBSTACK_TRADING_SECTION_ID: _REPO_ROOT / "trading_cache.json",
}
_CACHE_TTL_SECONDS = 3600
_CACHE_VERSION = 2


class _ParagraphCollector(HTMLParser):
    """Collect paragraph text from Substack HTML without emitting markup."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paragraphs = []
        self._inside_paragraph = False
        self._skip_depth = 0
        self._paragraph = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self._skip_depth += 1
        elif tag == "p" and not self._skip_depth:
            self._inside_paragraph = True
            self._paragraph = []

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"} and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "p" and self._inside_paragraph:
            text = re.sub(r"\s+", " ", " ".join(self._paragraph)).strip()
            if text:
                self.paragraphs.append(text)
            self._inside_paragraph = False
            self._paragraph = []

    def handle_data(self, data):
        if self._inside_paragraph and not self._skip_depth:
            self._paragraph.append(data)


def _body_excerpt(body_html, limit=190):
    parser = _ParagraphCollector()
    try:
        parser.feed(str(body_html or ""))
    except (ValueError, TypeError):
        return ""
    candidates = [
        paragraph for paragraph in parser.paragraphs
        if len(paragraph) >= 40 and not re.match(r"(?i)^by\s+teemobkk\b", paragraph)
    ]
    if not candidates:
        return ""
    excerpt = candidates[0]
    if len(excerpt) > limit:
        excerpt = excerpt[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:—–-") + "…"
    return excerpt


def _safe_cover_image(value):
    image = str(value or "").strip()
    try:
        parsed = urlsplit(image)
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (
        host == "substackcdn.com"
        or host.endswith(".substackcdn.com")
        or host == "substack-post-media.s3.amazonaws.com"
    ):
        return ""
    return image


def _substack_image_html(post):
    image = _safe_cover_image(post.get("image"))
    if not image:
        return ""
    title = escape(str(post.get("title") or ""), quote=True)
    return ('<img class="substack-post-image" src="{}" alt="{}" '
            'loading="lazy" decoding="async">').format(escape(image, quote=True), title)


def _substack_link_attrs(post):
    url = str(post.get("url") or "")
    if url.startswith("https://teemobkk.substack.com/"):
        return ' target="_blank" rel="noopener noreferrer"'
    return ""

INDICATORS = (
    {
        "code": "fpkVFwl2",
        "title": "Teemo Supply and Demand Zone",
        "image": "https://s3.tradingview.com/f/fpkVFwl2_big.png",
        "alt": "Teemo Supply and Demand Zone 지표 적용 예시",
        "description": "수요/공급 구간 자동 식별, S/D Flip 추적, 거래량(HVP) 검증. 핵심 가격대에서 반응을 살펴보는 도구입니다.",
    },
    {
        "code": "e3AY6AxC",
        "title": "Teemo Elliott Wave",
        "image": "https://s3.tradingview.com/e/e3AY6AxC_big.png",
        "alt": "Teemo Elliott Wave 지표 적용 예시",
        "description": "엘리어트 파동 자동 카운팅, 실시간 추적. 파동 구조와 다음 시나리오를 살펴보는 보조 도구로 활용하세요.",
    },
)
INDICATOR_PROFILE_URL = "https://kr.tradingview.com/u/TeemoBKK/#published-scripts"


def _valid_posts(posts):
    return isinstance(posts, list) and all(
        isinstance(post, dict) and post.get("title") and post.get("date")
        and post.get("url", "").startswith("https://teemobkk.substack.com/")
        for post in posts
    )


def _read_cache(section_id):
    try:
        with _CACHE_FILES[section_id].open(encoding="utf-8") as handle:
            cached = json.load(handle)
        if (not isinstance(cached, dict) or cached.get("section_id") != section_id
                or cached.get("version") != _CACHE_VERSION):
            return None
        posts = cached.get("posts")
        return posts if _valid_posts(posts) else None
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _fresh_cache(section_id):
    try:
        if time.time() - _CACHE_FILES[section_id].stat().st_mtime < _CACHE_TTL_SECONDS:
            return _read_cache(section_id)
    except OSError:
        pass
    return None


def _fetch_posts(section_id):
    request = Request(_SUBSTACK_POSTS_URL, headers={"User-Agent": "TeemoBKK homepage builder/1.0"})
    with urlopen(request, timeout=8) as response:
        payload = json.load(response)
    # Substack's archive endpoint currently wraps posts and the cursor in an object.
    # Accept the older bare-list response too, so a format change does not hide content.
    items = payload.get("posts", []) if isinstance(payload, dict) else payload
    posts = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("section_id") != section_id:
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("canonical_url") or "").strip()
        date = str(item.get("post_date") or "")[:10]
        if not title or not url.startswith("https://teemobkk.substack.com/") or len(date) != 10:
            continue
        posts.append({
            "title": title,
            "date": date,
            "url": url,
            "summary": _body_excerpt(item.get("body_html"))
            or str(item.get("subtitle") or item.get("description") or "").strip(),
            "image": _safe_cover_image(item.get("cover_image")),
        })
    posts.sort(key=lambda post: post["date"], reverse=True)
    return posts[:10]


def _write_cache(section_id, posts):
    cache_file = _CACHE_FILES[section_id]
    temporary = cache_file.with_name(cache_file.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump({"fetched_at": int(time.time()), "section_id": section_id,
                       "version": _CACHE_VERSION, "posts": posts},
                      handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        temporary.replace(cache_file)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass


def substack_section_posts(section_id, limit=10):
    """Use a one-hour cache, refreshing it when the caller needs more posts."""
    if section_id not in _CACHE_FILES:
        raise ValueError("unsupported Substack section")
    limit = max(1, min(10, int(limit)))
    fresh = _fresh_cache(section_id)
    if fresh and len(fresh) >= limit:
        return fresh[:limit]
    try:
        posts = _fetch_posts(section_id)
        _write_cache(section_id, posts)
        return posts[:limit]
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return (_read_cache(section_id) or [])[:limit]


def editorial_posts(limit=3):
    """Return posts from the Substack '관점 분석' section only."""
    return substack_section_posts(SUBSTACK_PERSPECTIVES_SECTION_ID, limit)


def trading_posts(limit=10):
    """Return posts from the Substack '트레이딩' section only."""
    return substack_section_posts(SUBSTACK_TRADING_SECTION_ID, limit)

PAGE = r'''<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
__THEME_HEAD__
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>TeemoBKK | 차트보다 먼저 읽는 뉴스</title>
<meta name="description" content="시장이 움직이는 이유를 전합니다. 금리와 정책, 지정학과 수급까지. 트레이더의 경제 뉴스와 시장 관점, 무료 트레이딩뷰 지표.">
<meta name="theme-color" content="#f0f0ee">
<meta name="color-scheme" content="light dark">
<meta property="og:type" content="website">
<meta property="og:locale" content="ko_KR">
<meta property="og:title" content="TeemoBKK | 차트보다 먼저 읽는 뉴스">
<meta property="og:description" content="시장이 움직이는 이유를 전합니다. 금리와 정책, 지정학과 수급까지.">
<meta property="og:url" content="https://teemobkk.io/">
<meta property="og:image" content="https://teemobkk.io/assets/landing/hero-editorial.webp">
<meta name="twitter:card" content="summary_large_image">
<link rel="canonical" href="https://teemobkk.io/">
<meta name="naver-site-verification" content="1a1d59f0d509531c832bc77876bd676c6855bd44" />
<link rel="alternate" type="text/plain" href="https://teemobkk.io/llms.txt" title="LLMs.txt">
<script async src="https://www.googletagmanager.com/gtag/js?id=G-Z79712QLY0"></script>
<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}gtag('js',new Date());gtag('config','G-Z79712QLY0');document.addEventListener('click',function(e){var a=e.target&&e.target.closest?e.target.closest('a[href]'):null;if(!a)return;var h=a.getAttribute('href')||'';if(h.indexOf('aff_id=1178783')>=0)gtag('event','affiliate_click',{partner:'tradingview',link_url:h});else if(h.indexOf('mg7UmOOAw1')>=0)gtag('event','affiliate_click',{partner:'mexc',link_url:h});});</script>
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Organization","name":"TeemoBKK","url":"https://teemobkk.io/","description":"글로벌·태국 실시간 뉴스 한국어 번역(당일 원화 환산 병기), 거시지표·비트코인 관점 블로그, 태국 교민 커뮤니티 및 방콕·파타야 로컬 맛집 가이드."},{"@type":"WebSite","name":"TeemoBKK POST","url":"https://teemobkk.io/","inLanguage":"ko","potentialAction":{"@type":"SearchAction","target":"https://teemobkk.io/thai/community/?q={search_term_string}","query-input":"required name=search_term_string"}}]}</script>
<link rel="icon" href="/favicon.ico" sizes="any">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<style>
__SHARED_THEME_CSS__
/* Warm stone paper, deep ink, and a single editorial green. */
*{box-sizing:border-box}html{scroll-padding-top:96px}body{margin:0;background:var(--bg);color:var(--text);font-family:var(--sans);line-height:1.75;-webkit-font-smoothing:antialiased}a{color:inherit;text-decoration:none}button{font:inherit}a,button{-webkit-tap-highlight-color:transparent}a:focus-visible,button:focus-visible{outline:2px solid var(--accent);outline-offset:3px}a:hover{color:var(--accent)}button{cursor:pointer}[hidden]{display:none!important}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
.wrap{max-width:var(--content);margin:auto;padding-inline:clamp(20px,4vw,40px)}
.skip{position:fixed;left:16px;top:16px;z-index:60;transform:translateY(-160%);padding:11px 16px;border-radius:2px;background:var(--accent);color:#ffffff;font-weight:700;transition:transform .15s ease}
.skip:focus,.skip:focus-visible{transform:none}
.skip:focus-visible{outline:3px solid var(--text);outline-offset:2px}
/* Tossfeed x Uppity Light Magazine Design System */
:root{--mag-bg:#f4f6f9;--mag-card:#ffffff;--mag-ink:#111827;--mag-muted:#525f73;--mag-line:#e2e8f0;--mag-accent:#0b6b4f;--mag-accent-soft:#e8f5ef;--mag-blue:#1b64da;--mag-blue-soft:#eaf2ff}
html:not([data-theme="dark"]){--bg:#f4f6f9;--surface:#ffffff;--surface2:#f8fafc;--text:#111827;--muted:#525f73;--line:#e2e8f0;--accent:#0b6b4f;--accent2:#1b64da}
html:not([data-theme="dark"]) body{background:var(--mag-bg);color:var(--mag-ink)}
html:not([data-theme="dark"]) .site-header,html:not([data-theme="dark"]) header{background:rgba(255,255,255,.94);border-bottom:1px solid var(--mag-line)}
html[data-theme="dark"]{--mag-bg:#0d1117;--mag-card:#161b22;--mag-ink:#f0f6fc;--mag-muted:#9aa5b4;--mag-line:#28313d;--mag-accent:#34d399;--mag-accent-soft:#122d24;--mag-blue:#60a5fa;--mag-blue-soft:#13233b}

.mag-top{padding:clamp(22px,3vw,36px) 0 18px}
.mag-headline-row{display:flex;justify-content:space-between;align-items:flex-end;gap:16px 28px;flex-wrap:wrap;margin-bottom:20px}
.mag-headline-row h1{margin:0;font-size:clamp(2.1rem,4.4vw,3.4rem);line-height:1.12;letter-spacing:-.04em;font-weight:850;color:var(--mag-ink)}
.mag-headline-row h1 .hl{color:var(--mag-accent)}
.mag-lead{margin:8px 0 0;font-size:1rem;line-height:1.58;color:var(--mag-muted);max-width:56ch}
.mag-top-cta{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.mag-top-cta .button.primary{background:var(--mag-accent);border-color:var(--mag-accent);color:#fff;border-radius:10px;padding:12px 18px;font-weight:750}
.mag-top-cta .button.ghost{background:var(--mag-card);border:1px solid var(--mag-line);color:var(--mag-ink);border-radius:10px;padding:12px 16px;font-weight:700}

/* Uppity-style 4-card morning numbers strip */
.mag-kpi-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:0 0 22px}
.mag-kpi{background:var(--mag-card);border:1px solid var(--mag-line);border-radius:14px;padding:14px 16px;display:flex;flex-direction:column;gap:4px;min-width:0}
.mag-kpi-label{font-size:.8rem;font-weight:650;color:var(--mag-muted);display:flex;justify-content:space-between;gap:6px}
.mag-kpi-val{font-size:1.38rem;font-weight:850;letter-spacing:-.03em;font-variant-numeric:tabular-nums;color:var(--mag-ink);line-height:1.2}
.mag-kpi-sub{font-size:.78rem;color:var(--mag-muted);font-variant-numeric:tabular-nums}
.mag-kpi-sub.is-up{color:#059669;font-weight:700}
.mag-kpi-sub.is-down{color:#dc2626;font-weight:700}

/* Tossfeed-style magazine featured lead + 2-column hub */
.mag-desk{display:grid;grid-template-columns:minmax(0,1.72fr) minmax(290px,1fr);gap:20px;align-items:start;margin-bottom:28px}
.mag-main{display:grid;gap:16px;min-width:0}
.mag-card{background:var(--mag-card);border:1px solid var(--mag-line);border-radius:16px;padding:22px}
.mag-card-head{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px}
.mag-card-head h2{margin:0;font-size:1.25rem;font-weight:800;letter-spacing:-.025em;color:var(--mag-ink)}
.mag-more{font-size:.86rem;font-weight:700;color:var(--mag-blue);white-space:nowrap}

/* Featured story #1 */
.mag-lead-story a{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:18px;align-items:center;text-decoration:none;color:inherit}
.mag-lead-story.no-thumb a{grid-template-columns:1fr}
.mag-lead-media{display:block;width:100%;aspect-ratio:16/10;object-fit:cover;border-radius:12px;background:var(--mag-bg);border:1px solid var(--mag-line)}
.mag-lead-copy{display:grid;gap:8px;min-width:0}
.mag-meta-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;font-size:.8rem;color:var(--mag-muted);font-variant-numeric:tabular-nums}
.mag-cat{display:inline-flex;align-items:center;padding:2px 8px;border-radius:6px;background:var(--mag-accent-soft);color:var(--mag-accent);font-weight:750;font-size:.76rem}
.mag-lead-title{font-size:clamp(1.22rem,2vw,1.52rem);font-weight:820;line-height:1.35;letter-spacing:-.025em;color:var(--mag-ink);word-break:keep-all}
.mag-lead-sum{margin:0;font-size:.92rem;line-height:1.58;color:var(--mag-muted);display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.mag-lead-story a:hover .mag-lead-title{color:var(--mag-accent)}

/* Rows 2..8 */
.mag-main .news-list{display:grid;gap:0}
.mag-main .news-row{display:block;border-top:1px solid var(--mag-line);padding:14px 0}
.mag-main .news-row:first-child{border-top:0;padding-top:2px}
.mag-main .news-row:last-child{padding-bottom:2px}
.mag-main .news-row a{display:flex;align-items:center;justify-content:space-between;gap:14px;text-decoration:none;color:inherit}
.mag-main .news-row .ncopy{display:grid;gap:4px;min-width:0;flex:1}
.mag-main .news-row .ntitle{font-size:1.03rem;font-weight:750;line-height:1.42;color:var(--mag-ink);word-break:keep-all}
.mag-main .news-row .nsum{font-size:.86rem;line-height:1.5;color:var(--mag-muted);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;margin:0}
.mag-main .news-row .nthumb{display:block;width:128px;height:80px;flex-shrink:0;object-fit:cover;border-radius:10px;border:1px solid var(--mag-line);background:var(--mag-bg)}
.mag-main .news-row a:hover .ntitle{color:var(--mag-accent)}

/* Right rail */
.mag-rail{display:grid;gap:16px;min-width:0}
.mag-rail-photo{margin:0 0 12px}
.mag-rail-photo img{display:block;width:100%;height:auto!important;max-height:185px;aspect-ratio:16/10;object-fit:cover;border-radius:12px}
.mag-rail-links{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.mag-rail-links a{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:10px 12px;border-radius:10px;background:var(--mag-bg);color:var(--mag-ink);font-size:.92rem;font-weight:700;text-decoration:none}
.mag-rail-links a:hover{background:var(--mag-accent-soft);color:var(--mag-accent)}
.mag-rail-links a span{font-size:.78rem;font-weight:600;color:var(--mag-muted);white-space:nowrap}
.mag-tool-card{background:var(--mag-card);border:1px solid var(--mag-line);border-top:3px solid var(--mag-accent);border-radius:16px;padding:20px}
.mag-tool-card h3{margin:0 0 6px;font-size:1.05rem;font-weight:800;color:var(--mag-ink)}
.mag-tool-card p{margin:0 0 12px;font-size:.86rem;line-height:1.5;color:var(--mag-muted)}
.mag-tool-actions{display:grid;gap:8px}
.mag-tool-actions .button{width:100%;display:flex;justify-content:space-between;align-items:center;border-radius:10px;padding:11px 14px;font-weight:750;font-size:.92rem}
.mag-tool-actions .button.primary{background:var(--mag-accent);border-color:var(--mag-accent);color:#fff}
.mag-tool-actions .button.secondary{background:var(--mag-bg);border:1px solid var(--mag-line);color:var(--mag-ink)}

/* Lower magazine sections */
.mag-section-card{background:var(--mag-card);border:1px solid var(--mag-line);border-radius:16px;padding:24px;margin-bottom:20px}
.mag-section-card .sec-head{margin-bottom:6px}
.mag-section-card .sec-head h2{color:var(--mag-ink)}
.mag-section-card .posts,.mag-section-card .indicators{margin-top:14px}

@media(max-width:960px){
  .mag-kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .mag-desk{grid-template-columns:1fr}
  .mag-lead-story a{grid-template-columns:1fr}
}
@media(max-width:600px){
  .mag-card,.mag-section-card{padding:16px}
  .mag-main .news-row .nthumb{width:92px;height:62px}
  .mag-main .news-row .nsum{display:none}
  .mag-kpi-val{font-size:1.18rem}
}
@media(prefers-reduced-motion:reduce){.button,a{transition:none!important}}

/* Motion is progressive enhancement: content is always immediately visible. */
@keyframes hero-in{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
@media(prefers-reduced-motion:no-preference){
 .hero-copy h1,.hero-copy .intro,.hero-actions,.hero-index{animation:hero-in .7s cubic-bezier(.2,.7,.2,1) both}
 .hero-copy .intro{animation-delay:.08s}
 .hero-actions{animation-delay:.16s}
 .hero-index{animation-delay:.22s}
 @keyframes image-settle{from{transform:scale(1.035)}to{transform:none}}
 .hero-image img{animation:image-settle 1.3s ease both}
}

/* First viewport: what the publication is, in type. */
.hero{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(280px,.65fr);gap:clamp(28px,5vw,72px);align-items:start;padding:clamp(40px,6vw,78px) 0 clamp(36px,5vw,64px)}
.hero-copy{min-width:0}
.hero-aside{min-width:0;display:flex;flex-direction:column;gap:24px}
.hero-image{margin:0;overflow:hidden;background:var(--surface2)}
.hero-image img{display:block;width:100%;height:clamp(140px,14vw,180px);object-fit:cover;object-position:center 42%}
h1{font-size:clamp(38px,6.4vw,76px);line-height:1.02;letter-spacing:-.055em;margin:0;font-weight:800;word-break:keep-all}
h1 .hl{color:var(--accent)}
.intro{max-width:56ch;color:var(--muted);font-size:17px;line-height:1.75;margin:22px 0 30px;word-break:keep-all}
.hero-actions{display:flex;flex-wrap:wrap;gap:10px;margin:0}
.hero-index{list-style:none;margin:0;padding:0;display:grid;gap:18px}
.hero-index a{display:flex;flex-direction:column;gap:4px;padding:0}
.hero-index strong{font-size:17px;font-weight:750;letter-spacing:-.01em}
.hero-index span:last-child{font-size:13.5px;line-height:1.55;color:var(--muted)}
.hero-index a:hover strong{color:var(--accent)}

section{scroll-margin-top:24px}
.section{padding:clamp(42px,5vw,68px) 0}
.sec-head{display:block;margin-bottom:10px}
h2{font-size:clamp(24px,3vw,34px);line-height:1.18;letter-spacing:-.035em;margin:0;font-weight:800}
.section-intro{margin:10px 0 0;color:var(--muted);font-size:17px;max-width:60ch;word-break:keep-all}
.section-link{display:inline-flex;align-items:center;min-height:44px;margin-top:14px;color:var(--accent);font:600 17px/1.5 var(--sans);letter-spacing:0}
.section-link:hover{text-decoration:underline;text-underline-offset:5px}
.news-status{display:flex;flex-wrap:wrap;align-items:center;gap:10px 18px;margin:20px 0 0;color:var(--muted);font-family:var(--sans);font-size:13.5px}
.news-status .live{color:var(--accent)}
.news-new{position:fixed;z-index:140;top:calc(env(safe-area-inset-top,0px) + 4px);left:50%;transform:translateX(-50%);display:inline-flex;align-items:center;justify-content:center;min-height:48px;max-width:calc(100vw - 28px);padding:9px 18px;border:1px solid transparent;border-radius:999px;background:var(--surface2);color:var(--accent);font-family:var(--sans);font-size:14px;font-weight:700;white-space:nowrap;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.24);transition:background .18s ease,color .18s ease,transform .18s ease}
.news-new:hover{background:var(--accent);color:var(--bg);transform:translate(-50%,-1px)}
.news-new[hidden]{display:none}
.news-new:focus-visible{outline:3px solid var(--accent);outline-offset:3px}
.retry{min-height:44px;background:var(--surface2);color:var(--text);border:0;border-radius:2px;padding:7px 14px;font-family:var(--sans);font-size:13.5px}
.retry:hover{background:var(--text);color:var(--bg)}
.news-list{display:grid;gap:16px;margin-top:14px}
.news-row{display:flex;align-items:baseline;gap:16px}
.news-row a{display:flex;align-items:baseline;gap:16px;flex:1;min-width:0}
.news-row a:hover .ntitle{color:var(--accent)}
.ntime{font-family:var(--sans);font-size:13.5px;color:var(--muted);white-space:nowrap;flex-shrink:0}
.ntopic{font-family:var(--sans);font-size:13.5px;color:var(--accent);white-space:nowrap;flex-shrink:0}
.ntitle{font-size:17px;font-weight:600;line-height:1.5;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;word-break:keep-all}
.ntitle .ext{color:var(--muted);font-size:13.5px}
.empty{color:var(--muted);padding:26px 0;font-size:17px}
.loading-line{height:14px;background:var(--surface2);margin:14px 0;border-radius:2px;max-width:88%}
.loading-line.short{max-width:40%;height:11px}
/* The news image is a compact strip below the headlines and the section link. */
.news-strip{position:relative;margin:26px 0 0;height:160px;overflow:hidden;background:var(--surface2)}
.news-strip img{display:block;width:100%;height:100%;object-fit:cover;object-position:center 42%}
.news-strip::after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(23,26,24,0) 38%,rgba(23,26,24,.8))}
.news-strip figcaption{position:absolute;left:0;right:0;bottom:0;z-index:1;padding:12px 16px;color:#f2f2f1;font-size:13.5px;line-height:1.5;word-break:keep-all}
.posts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:24px;margin-top:26px;align-items:stretch}
.post{display:flex;flex-direction:column;padding:20px;background:var(--surface);border:1px solid var(--line);border-radius:var(--radius)}
.post time{display:block;margin:0 0 10px;font:400 13.5px/1.5 var(--sans);color:var(--muted)}
.post h3{font-size:19px;line-height:1.38;letter-spacing:-.025em;margin:0 0 8px;font-weight:750;word-break:keep-all}
.post h3 a:hover{color:var(--accent)}
.post p{font-size:15.5px;color:var(--muted);margin:0;line-height:1.68;display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden;word-break:keep-all}
.post .substack-post-image{display:block;width:100%;aspect-ratio:16/9;max-height:200px;object-fit:cover;border-radius:4px;margin:0 0 14px;background:var(--surface2)}
.post .read{display:inline-flex;align-items:center;min-height:40px;color:var(--accent);font:600 13.5px/1.5 var(--sans);margin-top:auto;padding-top:12px}
.post .read:hover{text-decoration:underline;text-underline-offset:4px}
.note{font-size:13.5px;color:var(--muted);margin-top:22px;max-width:60ch;line-height:1.75}
__INDICATOR_CSS__

/* The phrase and connectors move as one left-to-right sequence. */
.kinetic{background:var(--ink);color:#f2f2f1;padding:clamp(54px,7vw,92px) 0;overflow:hidden}
.kinetic-inner{max-width:var(--content);margin:auto;padding-inline:clamp(20px,4vw,40px)}
.kinetic-flow{display:grid;grid-template-columns:minmax(0,1fr) clamp(44px,5vw,70px) minmax(0,1fr) clamp(44px,5vw,70px) minmax(0,1fr);column-gap:clamp(8px,1vw,16px);align-items:center;list-style:none;margin:0;padding:0}
.kinetic-step{min-width:0;margin:0;overflow:hidden;color:#f2f2f1;font-size:clamp(32px,4.6vw,62px);line-height:1.08;letter-spacing:-.055em;font-weight:800;word-break:keep-all}
.kinetic-copy{display:block}
.kinetic-copy>span{display:block}
.kinetic-arrow{display:flex;align-items:center;justify-content:center;color:var(--accent-bright);font-size:clamp(42px,4.5vw,64px);font-weight:600;line-height:1}
.kinetic-arrow span{display:block;transform-origin:center}
@keyframes kinetic-arrive{
 0%,14%,28%,88%,100%{opacity:1;transform:translate3d(0,0,0) scale(1)}
 18%{opacity:.08;transform:translate3d(var(--kinetic-enter-x,-78px),14px,0) rotate(-4deg) scale(.78)}
 21%{opacity:1;transform:translate3d(14px,-4px,0) rotate(1deg) scale(1.1)}
 24%{transform:translate3d(-4px,0,0) rotate(-.35deg) scale(.99)}
}
@keyframes kinetic-arrow-pulse{
 0%,14%,100%{opacity:.62;transform:scale(.82)}
 20%{opacity:.82;transform:scale(.92)}
 23%{opacity:1;transform:scale(1.24)}
 27%,88%{opacity:.78;transform:scale(1)}
}
@media(prefers-reduced-motion:no-preference){
 .kinetic-copy{animation:kinetic-arrive 6.6s cubic-bezier(.16,1,.3,1) infinite}
 .kinetic-step:nth-child(3) .kinetic-copy{animation-delay:.2s}
 .kinetic-step:nth-child(5) .kinetic-copy{animation-delay:.4s}
 .kinetic-arrow span{animation:kinetic-arrow-pulse 6.6s ease-in-out infinite}
 .kinetic-arrow:nth-child(2) span{animation-delay:.2s}
 .kinetic-arrow:nth-child(4) span{animation-delay:.4s}
}
.about{display:grid;grid-template-columns:1.1fr .9fr;gap:clamp(28px,6vw,72px);padding:clamp(42px,5vw,68px) 0 0}
.about p{color:var(--text);font-size:17px;margin:10px 0;word-break:keep-all;max-width:58ch}
.about h3{font-size:17px;margin:0 0 12px;font-family:var(--sans);letter-spacing:0;text-transform:none;color:var(--text);font-weight:700}
.about ul{list-style:none;padding:0;margin:0;color:var(--muted);font-size:17px}
.about li{margin:10px 0;padding-left:18px;position:relative;line-height:1.65}
.about li::before{content:"";position:absolute;left:0;top:.72em;width:6px;height:6px;border-radius:50%;background:var(--accent)}
@media(max-width:1023px){
 .hero{grid-template-columns:1fr;align-items:start;gap:34px}
 .hero-index{max-width:520px}
 .posts{grid-template-columns:repeat(2,minmax(0,1fr));gap:20px}
 .about{grid-template-columns:1fr;gap:28px}
}
@media(max-width:767px){
 .wrap{padding-inline:20px}
 .hero{padding:32px 0 36px}
 h1{letter-spacing:-.045em}
 .intro{font-size:17px;margin:18px 0 24px}
 .section{padding:34px 0}
 .news-row{gap:10px}
 .news-row a{flex-wrap:wrap;gap:4px 10px}
 .ntime{font-size:13.5px}
 .ntitle{font-size:17px;flex-basis:100%}
 .news-strip{height:120px;margin-top:20px}
 .news-strip figcaption{font-size:13.5px;padding:9px 12px}
 .news-new{top:calc(env(safe-area-inset-top,0px) + 4px);min-height:46px;padding:8px 15px;font-size:13.5px}
 .posts{grid-template-columns:1fr;gap:18px}
 .post{padding:18px}
 .post h3{font-size:19px;line-height:1.38}
 .post p{font-size:15.5px}
 .kinetic{padding:42px 0}
 .kinetic-flow{grid-template-columns:minmax(0,1fr);row-gap:8px}
 .kinetic-step{font-size:clamp(32px,9vw,42px);line-height:1.02;--kinetic-enter-x:-46px}
 .kinetic-copy>span{display:inline}
 .kinetic-arrow{min-height:32px;transform:rotate(90deg)}
}
@media(prefers-reduced-motion:reduce){
 .hero-image img{transform:none;transition:none;animation:none}
 .kinetic-copy{animation:none!important;opacity:1;transform:none}
 *,*::before,*::after{transition:none!important;animation:none!important}
}

/* Page-level duplication of the shared type scale, brand and section rules was retired;
   the newsroom identity now comes from theme.shared_css() once. */
/* Section rhythm and type scale live once above; retired page-level overrides removed. */
</style>
</head>
<body>
<a class="skip" href="#main">본문으로 건너뛰기</a>
__HEADER__

<main id="main">
<div class="wrap">
<section class="mag-top" aria-labelledby="headline">
  <div class="mag-headline-row">
    <div>
      <h1 id="headline">매일 3분, <span class="hl">시장과 태국을 한눈에</span></h1>
      <p class="mag-lead">글로벌 경제·비트코인 실시간 뉴스(당일 원화 환산 병기)부터 방콕·파타야 검증 맛집과 교민 생활정보까지, 매일 아침 열어야 할 핵심만 정리합니다.</p>
    </div>
    <div class="mag-top-cta">
      <a class="button primary" href="/news/ko/">오늘의 시장 뉴스</a>
      <a class="button ghost" href="/thai/">태국 교민 · 맛집</a>
    </div>
  </div>
  __FX_KPI_STRIP__
</section>

<div class="mag-desk">
  <div class="mag-main">
    <article class="mag-card mag-lead-story" id="lead-story" aria-label="지금 가장 주목받는 뉴스" hidden></article>
    <section class="mag-card" id="news" aria-labelledby="news-title">
      <div class="mag-card-head">
        <h2 id="news-title">지금 꼭 봐야 할 경제 뉴스</h2>
        <a class="mag-more" href="/news/ko/">전체 보기 →</a>
      </div>
      <div class="news-status"><span id="update-status" role="status">수집 상태 확인 중</span><button class="news-new" id="news-new" type="button" hidden aria-live="polite" aria-atomic="true"></button><button class="retry" id="retry" type="button" hidden>다시 불러오기</button></div>
      <div class="news-list" id="news-list" aria-busy="true"><div class="loading-line short"></div><div class="loading-line"></div><div class="loading-line"></div></div>
      <noscript><p>뉴스 목록을 불러오려면 자바스크립트가 필요합니다. <a href="/news/ko/">경제 뉴스 페이지에서 확인하세요.</a></p></noscript>
    </section>
  </div>

  <aside class="mag-rail" aria-label="태국 데스크 및 핵심 도구">
    <section class="mag-card">
      <figure class="mag-rail-photo">
        <img src="/assets/landing/hero-editorial.webp" width="1672" height="941" loading="eager" decoding="async" fetchpriority="high" alt="방콕 편집 데스크에서 경제 뉴스와 시장 차트를 함께 살펴보는 장면">
      </figure>
      <div class="mag-card-head" style="margin-bottom:10px">
        <h2 style="font-size:1.1rem">태국 교민 · 여행 데스크</h2>
        <a class="mag-more" href="/thai/">입장 →</a>
      </div>
      <ul class="mag-rail-links">
        <li><a href="/thai/newsroom/">태국 주요 뉴스 요약 <span>한국어 번역 →</span></a></li>
        <li><a href="/thai/community/?category=foodtravel">방콕 · 파타야 맛집 <span>평점 · 지도 →</span></a></li>
        <li><a href="/thai/community/?category=visa">비자 · 체류 정보 <span>경험 공유 →</span></a></li>
        <li><a href="/thai/community/?category=living">집 · 통신 · 은행 <span>생활 질문 →</span></a></li>
      </ul>
    </section>

    <section class="mag-tool-card" aria-label="사용 중인 차트 및 거래 도구">
      <h3>운영자가 쓰는 차트 · 거래 도구</h3>
      <p>아래 제휴 링크로 가입하시면 추가 비용 없이 TeemoBKK 운영에 도움이 됩니다.</p>
      <div class="mag-tool-actions">
        <a class="button primary" href="https://kr.tradingview.com/?aff_id=1178783" target="_blank" rel="sponsored noopener noreferrer"><span>TradingView 시작하기</span><span>↗</span></a>
        <a class="button secondary" href="https://s.mexc.com/referral/mg7UmOOAw1" target="_blank" rel="sponsored noopener noreferrer"><span>MEXC 가입 (코드 3Eqeq)</span><span>↗</span></a>
      </div>
    </section>

    <section class="mag-card">
      <div class="mag-card-head" style="margin-bottom:10px">
        <h2 style="font-size:1.05rem">트레이더 리서치</h2>
      </div>
      <ul class="mag-rail-links">
        <li><a href="/perspectives/">시장 관점 아카이브 <span>시나리오 →</span></a></li>
        <li><a href="/indicators/">무료 트레이딩뷰 지표 <span>도구 →</span></a></li>
        <li><a href="/blog/">트레이딩 블로그 <span>글 목록 →</span></a></li>
        <li><a href="/thai/community/">파트너 · 스폰서 문의 <span>입점 →</span></a></li>
      </ul>
    </section>
  </aside>
</div>

<section class="mag-section-card" id="perspectives" aria-labelledby="perspectives-title">
  <div class="sec-head"><h2 id="perspectives-title">시장 관점</h2></div>
  <p class="section-intro">뉴스와 차트를 어떻게 읽는지, 어떤 조건에서 생각을 바꾸는지 기록합니다.</p>
  <div class="posts">__POSTS__</div>
  <a class="section-link" href="https://teemobkk.substack.com/s/319" target="_blank" rel="noopener noreferrer">Substack 관점 분석 전체 보기 ↗</a> <a class="section-link" href="/blog/">블로그 글 더 보기 →</a>
  <p class="note">각 글은 작성 당시의 개인적인 관점입니다. 가격과 시나리오는 현재 시점과 다를 수 있습니다.</p>
</section>

<section class="mag-section-card" id="indicators" aria-labelledby="indicators-title">
  <div class="sec-head"><h2 id="indicators-title">직접 만든 트레이딩뷰 지표</h2></div>
  <p class="section-intro">차트의 구조와 파동을 살펴보는 도구입니다. 공식 트레이딩뷰 페이지에서 무료로 사용할 수 있습니다.</p>
  <div class="indicators">__INDICATORS__</div>
  <a class="section-link" href="/indicators/">지표 전체 보기 →</a><a class="section-link" href="https://kr.tradingview.com/u/TeemoBKK/#published-scripts" target="_blank" rel="noopener noreferrer me">트레이딩뷰 전체 지표 보기 ↗</a>
  <p class="note">파동 카운팅과 목표 구간은 진행 중인 가격에 따라 달라질 수 있습니다. 사용 조건과 설정은 각 지표 페이지에서 확인하세요.</p>
</section>

<section class="mag-section-card about" aria-labelledby="about-title">
  <div>
    <div class="sec-head"><h2 id="about-title">TeemoBKK에 대하여</h2></div>
    <p>경제 뉴스를 모으고, 시장을 바라보는 관점을 쓰며, 차트에서 사용하는 지표를 만듭니다. 방콕·파타야 교민과 여행자를 위한 태국 뉴스·맛집 커뮤니티도 함께 운영합니다.</p>
    <p>뉴스는 시장의 맥락을 살피는 출발점입니다. 해석과 시나리오는 사실과 구분해 기록하겠습니다.</p>
    <a class="section-link" href="/about/">사이트 소개 보기 →</a> <a class="section-link" href="/thai/community/">파트너 · 스폰서 문의 →</a>
  </div>
  <div>
    <h3>읽기 전에</h3>
    <ul>
      <li>뉴스는 자동 수집한 원문 제목과 출처를 제공합니다.</li>
      <li>시장 관점은 운영자의 개인적인 해석입니다.</li>
      <li>지표는 분석 보조 도구이며 수익을 보장하지 않습니다.</li>
    </ul>
  </div>
</section>
</div>
</main>
__FOOTER__

<script>
(function(){
'use strict';
const list=document.getElementById('news-list'), status=document.getElementById('update-status'), retry=document.getElementById('retry'), newsNew=document.getElementById('news-new');
if(newsNew)document.body.append(newsNew);
let busy=false, hasNews=false, currentNews=[], pendingNews=[], loadedOnce=false;
const fmt=new Intl.DateTimeFormat('ko-KR',{timeZone:'Asia/Bangkok',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
function displayStamp(value){const p=fmt.formatToParts(new Date(value)),get=k=>(p.find(x=>x.type===k)||{}).value||'';
return get('month')+'월 '+get('day')+'일 '+get('hour')+':'+get('minute')+' ICT'}
function cleanTitle(value){return String(value||'').replace(/(?:https?:\/\/|www\.)\S+|\b[a-z0-9.-]+\.(?:com|org|net|rs|co\.th|go\.th)\/\S+|\breut\.rs\S*/gi,'').replace(/\s+-\s+[^-]+$/,'').replace(/\s+/g,' ').trim();}
function safeLink(value){try{const u=new URL(value);return ['http:','https:'].includes(u.protocol)?u.href:null;}catch(e){return null;}}
function newsroomHref(article){if(!article||!article.has_full_text_ko)return '';const id=String(article.article_id||'');return /^[a-f0-9]{64}$/.test(id)?'/thai/newsroom/'+id+'/?presentation=root':'';}
async function ensureNewsroomIds(articles){if(!Array.isArray(articles)||!window.crypto||!crypto.subtle)return articles||[];await Promise.all(articles.map(async article=>{if(!article||/^[a-f0-9]{64}$/.test(String(article.article_id||'')))return;const link=String(article.link||'');if(!link)return;try{const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(link));article.article_id=Array.from(new Uint8Array(digest),byte=>byte.toString(16).padStart(2,'0')).join('');}catch(e){}}));return articles;}
function relevant(a){if(a.category&&a.category!=='일반')return true;return /금리|금값|금 가격|금 선물|은값|원유|유가|물가|고용|실업|관세|중앙은행|연준|증시|주식|채권|환율|달러|실적|비트코인|암호화폐|가상자산|이더리움|인플레|경기|\b(?:stocks?|equities|bonds?|yields?|gold|silver|oil|crude|inflation|payrolls|tariffs?|fed|fomc|gdp|cpi|pce|earnings|bitcoin|crypto|ethereum|etf|forex|rates?|central bank)\b/i.test(String(a.title||''));}
function isKoreanArticle(a){return Boolean(String(a&&a.title_ko||'').trim())||/[\uAC00-\uD7AF]/.test(cleanTitle(a&&a.title));}
function selectNews(articles){const seen=new Set();return articles.filter(a=>{if(a.region!=='글로벌'||!relevant(a))return false;const title=cleanTitle(a.title);const key=title.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');const date=Date.parse(a.published_at);if(key.length<8||!safeLink(a.link)||!Number.isFinite(date)||date>Date.now()+60000||Date.now()-date>86400000||seen.has(key))return false;seen.add(key);return true;}).sort((a,b)=>{const koDiff=Number(isKoreanArticle(b))-Number(isKoreanArticle(a));return koDiff||(Date.parse(b.published_at)-Date.parse(a.published_at));}).slice(0,8);}
function hostOf(u){try{const h=new URL(u).hostname.toLowerCase().replace(/^www[.]/,'');return h}catch(e){return ''}}
function srcLabel(a){if(!a.original_link)return a.source||'';return String(a.original_source||'').trim()||hostOf(a.original_link)||a.source||''}
function esc(s){return String(s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function safeNewsThumb(u){const url=safeLink(u);if(!url)return null;if(/avatar_thumbnail|coinness_og\.webp/i.test(url))return null;return url;}
function render(articles){currentNews=articles.slice();list.replaceChildren();const lead=document.getElementById('lead-story');if(lead)lead.replaceChildren();if(!articles.length){if(lead)lead.hidden=true;const p=document.createElement('p');p.className='empty';p.textContent='최근 24시간에 표시할 뉴스가 없습니다.';list.append(p);hasNews=false;return;}
const first=articles[0];
if(lead&&first){
  const aLink=document.createElement('a');aLink.href=newsroomHref(first)||safeLink(first.original_link||first.link);
  const fThumb=safeNewsThumb(first.image_url);
  if(fThumb){lead.classList.remove('no-thumb');const img=document.createElement('img');img.className='mag-lead-media';img.src=fThumb;img.alt='';img.loading='eager';img.decoding='async';img.referrerPolicy='no-referrer';img.addEventListener('error',()=>{img.remove();lead.classList.add('no-thumb');});aLink.append(img);}else{lead.classList.add('no-thumb');}
  const fCopy=document.createElement('div');fCopy.className='mag-lead-copy';
  const fMeta=document.createElement('div');fMeta.className='mag-meta-row';
  const fCat=document.createElement('span');fCat.className='mag-cat';fCat.textContent=first.category||'경제';
  const fTime=document.createElement('span');fTime.textContent=displayStamp(first.published_at);
  const fSrc=document.createElement('span');fSrc.textContent=srcLabel(first)||'';
  fMeta.append(fCat,fTime);if(fSrc.textContent)fMeta.append(fSrc);
  const fTitle=document.createElement('div');fTitle.className='mag-lead-title';fTitle.textContent=cleanTitle(first.title);
  fCopy.append(fMeta,fTitle);
  const fSumText=String(first.summary_ko||first.summary||'').trim();
  if(fSumText){const fSum=document.createElement('p');fSum.className='mag-lead-sum';fSum.textContent=fSumText;fCopy.append(fSum);}
  aLink.append(fCopy);lead.append(aLink);lead.hidden=false;
}
for(const a of articles.slice(1)){const row=document.createElement('div');row.className='news-row';const link=document.createElement('a');link.href=newsroomHref(a)||safeLink(a.original_link||a.link);
const copy=document.createElement('div');copy.className='ncopy';
const meta=document.createElement('div');meta.className='mag-meta-row';
const topic=document.createElement('span');topic.className='mag-cat';topic.textContent=a.category||'경제';
const time=document.createElement('span');time.textContent=displayStamp(a.published_at);
const src=document.createElement('span');src.textContent=srcLabel(a)||'';
meta.append(topic,time);if(src.textContent)meta.append(src);
const title=document.createElement('span');title.className='ntitle';title.textContent=cleanTitle(a.title);
copy.append(meta,title);
const sumText=String(a.summary_ko||'').trim();
if(sumText&&sumText!==cleanTitle(a.title)){const sum=document.createElement('p');sum.className='nsum';sum.textContent=sumText;copy.append(sum);}
link.append(copy);
const thumbUrl=safeNewsThumb(a.image_url);
if(thumbUrl){const img=document.createElement('img');img.className='nthumb';img.src=thumbUrl;img.alt='';img.loading='lazy';img.decoding='async';img.referrerPolicy='no-referrer';img.addEventListener('error',()=>{img.remove();});link.append(img);}
row.append(link);list.append(row);}hasNews=true;}
function storyKey(article){return String(article.link||article.original_link||article.title+'|'+article.published_at);}
newsNew.addEventListener('click',()=>{if(!pendingNews.length)return;const fresh=new Set(pendingNews.map(storyKey));render(pendingNews.concat(currentNews.filter(article=>!fresh.has(storyKey(article)))).sort((a,b)=>Date.parse(b.published_at)-Date.parse(a.published_at)).slice(0,8));pendingNews=[];newsNew.hidden=true;const first=list.querySelector('.news-row a');if(first){first.setAttribute('tabindex','-1');first.focus({preventScroll:true});first.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'center'});}});
async function refresh(){if(busy)return;busy=true;retry.disabled=true;list.setAttribute('aria-busy','true');const controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),12000);try{const response=await fetch('/api/news?region='+encodeURIComponent('글로벌')+'&hours=24&limit=100&lang=ko',{cache:'no-cache',signal:controller.signal});if(!response.ok)throw new Error('http');const data=await response.json();if(!Array.isArray(data.articles))throw new Error('schema');const incoming=await ensureNewsroomIds(selectNews(data.articles));if(!loadedOnce){loadedOnce=true;render(incoming);}else{const visible=new Set(currentNews.map(storyKey)),queued=new Map(pendingNews.map(article=>[storyKey(article),article]));incoming.forEach(article=>{if(!visible.has(storyKey(article)))queued.set(storyKey(article),article)});if(queued.size){pendingNews=Array.from(queued.values()).sort((a,b)=>Date.parse(b.published_at)-Date.parse(a.published_at)).slice(0,8);newsNew.textContent='새 뉴스 '+pendingNews.length+'건 보기';newsNew.hidden=false;}}const updated=Date.parse(data.updated_at);if(Number.isFinite(updated)&&updated<=Date.now()+60000){const age=Date.now()-updated;status.textContent=(age>35*60000?'! 갱신 지연 · ':'✓ ')+displayStamp(updated);retry.hidden=age<=35*60000;}else{status.textContent='? 수집 시각 확인 불가';retry.hidden=false;}}
catch(error){status.textContent=hasNews?'! 갱신 실패 · 이전 목록 표시 중':'! 뉴스 로드 실패';retry.hidden=false;if(!hasNews){list.replaceChildren();const p=document.createElement('p');p.className='empty';p.textContent='잠시 후 다시 시도해 주세요.';list.append(p);}}
finally{clearTimeout(timeout);busy=false;retry.disabled=false;list.setAttribute('aria-busy','false');}}
retry.addEventListener('click',refresh);refresh();setInterval(()=>{if(!document.hidden)refresh();},120000);
})();
</script>
</body></html>
'''


def stylesheet() -> str:
    """The whole <style> block.

    The Thailand landing shows the same type and motion. Keeping its own copy would let the two
    pages drift, and the site would start to read as two sites.
    """
    start = PAGE.index("<style>")
    end = PAGE.index("</style>") + len("</style>")
    return (PAGE[start:end]
            .replace("__SHARED_THEME_CSS__", theme.shared_css())
            .replace("__INDICATOR_CSS__", theme.INDICATOR_CSS))


display_date = theme.display_date


def render_indicator_cards() -> str:
    cards = []
    for indicator in INDICATORS:
        fields = {key: escape(str(value), quote=True) for key, value in indicator.items()}
        fields["url"] = "https://kr.tradingview.com/script/{}/".format(fields["code"])
        cards.append(
            '<article class="indicator"><a class="chart-open" href="{url}" target="_blank" rel="noopener noreferrer">'
            '<img src="{image}" width="1404" height="1281" loading="lazy" decoding="async" alt="{alt}">'
            '<span class="chart-caption">적용 예시 · 눌러서 지표 페이지로</span></a>'
            '<h3>{title}</h3><p>{description}</p>'
            '<span class="free">무료 공개</span><br><a class="button" href="{url}" target="_blank" rel="noopener noreferrer">'
            '트레이딩뷰에서 보기 ↗</a></article>'.format(**fields)
        )
    return "".join(cards)


def _blog_teaser_summary(markdown: str) -> str:
    """Choose the first market-condition paragraph and flatten it for a short teaser."""
    lines = str(markdown or "").splitlines()
    preferred = False
    fallback = ""
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            heading = line.lstrip("# ").strip()
            if heading == "관점 전환 조건":
                preferred = True
            elif preferred:
                break
            continue
        if not fallback:
            fallback = line
        if preferred:
            text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", line)
            text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
            text = re.sub(r"[*_~]", "", text).replace("\x60", "")
            return " ".join(text.split())[:180]
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", fallback)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*_~]", "", text).replace("\x60", "")
    return " ".join(text.split())[:180]


def _homepage_title(title: str) -> str:
    """Drop only the redundant dated suffix from a homepage headline.

    The full title stays on /blog/<slug>/; the homepage already prints the date
    below the headline, so repeating it in the title only pushes the text wider.
    """
    value = str(title or "")
    shortened = re.sub(r"\s*[|·]\s*\d{1,2}월\s*\d{1,2}일.*$", "", value).strip()
    return shortened or value


def _homepage_post_cards(posts) -> str:
    from urllib.parse import quote

    cards = []
    for post in posts:
        slug = str(post.get("original_slug") or "").strip()
        if slug:
            url = "/blog/{}/".format(quote(slug, safe="-._~"))
        else:
            url = str(post.get("url") or "").strip()
            if not url.startswith("https://teemobkk.substack.com/"):
                continue
        cards.append({
            "date": str(post.get("date") or ""),
            "title": _homepage_title(str(post.get("title") or "")),
            "url": url,
            "summary": str(post.get("summary") or "").strip()
            or _blog_teaser_summary(post.get("body") or ""),
            "image": str(post.get("image") or ""),
        })
    return _render_post_cards(cards[:3])


def _render_post_cards(posts) -> str:
    cards = []
    for post in posts:
        fields = {key: escape(str(value or ""), quote=True) for key, value in post.items()}
        fields["visible_date"] = escape(theme.display_date(str(post.get("date", ""))))
        fields["image_html"] = _substack_image_html(post)
        fields["link_attrs"] = _substack_link_attrs(post)
        is_substack = str(post.get("url") or "").startswith("https://teemobkk.substack.com/")
        fields["read_label"] = "Substack 원문 읽기 ↗" if is_substack else "관점 글 읽기 →"
        cards.append(
            '<article class="post">{image_html}<h3><a href="{url}"{link_attrs}>{title}</a></h3>'
            '<time datetime="{date}">{visible_date}</time>'
            '<p>{summary}</p><a class="read" href="{url}"{link_attrs}>{read_label}</a></article>'.format(**fields)
        )
    return "".join(cards)


SUBSTACK_CARD_CSS = (
    ".substack-post-image{display:block;width:100%;aspect-ratio:16/9;"
    "max-height:240px;object-fit:cover;border-radius:4px;margin:0 0 14px;background:var(--surface2)}"
)


def _standalone_page(title: str, description: str, content: str, extra_css: str = "",
                     active: str = "") -> str:
    safe_title = escape(title)
    enriched_desc = description
    if len(str(enriched_desc or "").strip()) < 75:
        enriched_desc = (
            f"{description} — TeemoBKK에서 실시간 비트코인·금리·거시 뉴스 한국어 번역, "
            "시장 관점, 트레이딩뷰 지표, 태국 교민·맛집 정보를 함께 확인하세요."
        )
    safe_description = escape(enriched_desc)
    page_type = "AboutPage" if active == "about" else "CollectionPage"
    import json as _json
    ld = _json.dumps({
        "@context": "https://schema.org",
        "@type": page_type,
        "name": f"{title} | TeemoBKK",
        "description": enriched_desc,
        "inLanguage": "ko",
        "publisher": {"@type": "Organization", "name": "TeemoBKK", "url": "https://teemobkk.io/"},
    }, ensure_ascii=False).replace("</", "<\\/")
    partner_tools_html = ""
    if active in ("blog", "perspectives", "indicators"):
        partner_tools_html = (
            '<section class="page-partner-tools" aria-label="사용 중인 차트 및 거래 도구">'
            '<h2>운영자가 쓰는 차트 · 거래 도구</h2>'
            '<p>아래 제휴 링크로 가입하시면 추가 비용 없이 TeemoBKK 운영에 도움이 됩니다.</p>'
            '<div class="page-partner-actions">'
            '<a class="page-partner-btn is-primary" href="https://kr.tradingview.com/?aff_id=1178783" '
            'target="_blank" rel="sponsored noopener noreferrer">TradingView 시작하기 ↗</a>'
            '<a class="page-partner-btn" href="https://s.mexc.com/referral/mg7UmOOAw1" '
            'target="_blank" rel="sponsored noopener noreferrer">MEXC 가입하기 ↗ (추천코드 3Eqeq)</a>'
            '</div></section>'
        )
    extra_css = (
        extra_css
        + ".partner-tools,.page-partner-tools{margin:28px 0 12px;padding:18px 20px;"
        "border:1px solid var(--line,rgba(0,0,0,.12));border-left:3px solid var(--accent,#1d4d3a);"
        "border-radius:10px;background:var(--surface2,rgba(0,0,0,.03))}"
        ".partner-tools h3,.page-partner-tools h2{margin:0 0 6px;font-size:1.05rem}"
        ".page-partner-tools p{margin:0 0 12px;opacity:.8;font-size:.9rem}"
        ".page-partner-actions{display:flex;flex-wrap:wrap;gap:10px}"
        ".page-partner-btn{display:inline-flex;align-items:center;padding:9px 14px;"
        "border:1px solid var(--line,rgba(0,0,0,.2));border-radius:7px;font-weight:700;"
        "font-size:.9rem;text-decoration:none;color:inherit}"
        ".page-partner-btn.is-primary{background:var(--accent,#1d4d3a);border-color:var(--accent,#1d4d3a);color:#fff}"
    )
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="description" content="{description}">'
        '<meta name="naver-site-verification" content="1a1d59f0d509531c832bc77876bd676c6855bd44" />'
        '<link rel="alternate" type="text/plain" href="https://teemobkk.io/llms.txt" title="LLMs.txt">'
        '<script async src="https://www.googletagmanager.com/gtag/js?id=G-Z79712QLY0"></script>'
        "<script>window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments);}}gtag('js',new Date());gtag('config','G-Z79712QLY0');document.addEventListener('click',function(e){{var a=e.target&&e.target.closest?e.target.closest('a[href]'):null;if(!a)return;var h=a.getAttribute('href')||'';if(h.indexOf('aff_id=1178783')>=0)gtag('event','affiliate_click',{{partner:'tradingview',link_url:h}});else if(h.indexOf('mg7UmOOAw1')>=0)gtag('event','affiliate_click',{{partner:'mexc',link_url:h}});}});</script>"
        '<script type="application/ld+json">{ld}</script>'
        '<title>{title} | TeemoBKK</title>'
        '<style>{shared_css}{extra_css}{page_css}</style>{head_script}</head><body>'
        '<a class="skip" href="#main">본문으로 건너뛰기</a>{header}'
        '<main class="page-main" id="main"><header class="page-head">'
        '<h1 class="page-title">{title}</h1>'
        '<p class="page-intro">{intro}</p></header>{content}{partner_tools}'
        '<a class="page-back" href="/">← 홈으로</a></main>{footer}</body></html>'
    ).format(
        description=safe_description,
        intro=escape(description),
        title=safe_title,
        ld=ld,
        shared_css=theme.shared_css(),
        extra_css=extra_css,
        page_css=theme.SUBPAGE_CSS,
        head_script=theme.theme_head_script(),
        header=theme.render_header(active),
        content=content,
        partner_tools=partner_tools_html,
        footer=theme.render_footer(),
    )


def render_perspectives_page(posts=None) -> str:
    """Render the market-perspective archive from canonical blog posts."""
    if posts is None:
        from pages.build.page_build import editorial_snapshot_from_blog

        selected = editorial_snapshot_from_blog()[:10]
    else:
        selected = list(posts)[:10]
    entries = []
    for post in selected:
        fields = {key: escape(str(value or ""), quote=True) for key, value in post.items()}
        date = str(post.get("date", ""))
        fields["visible_date"] = escape(theme.display_date(date))
        fields["date"] = escape(date, quote=True)
        fields["image_html"] = _substack_image_html(post)
        fields["link_attrs"] = _substack_link_attrs(post)
        entries.append(
            '<article class="page-post">{image_html}<h2><a href="{url}"{link_attrs}>{title}</a></h2>'
            '<time datetime="{date}">{visible_date}</time>'
            '<p>{summary}</p><a class="read" href="{url}"{link_attrs}>'
            'Substack 원문 읽기 ↗</a></article>'.format(**fields)
        )
    if not entries:
        entries.append('<p class="empty">현재 표시할 관점 글이 없습니다.</p>')
    content = '<div class="page-posts">{}</div>'.format("".join(entries))
    return _standalone_page(
        "시장 관점", "시장 관점은 짧은 요약으로 살펴보고, 전체 글은 블로그에서 읽을 수 있습니다.", content,
        extra_css=SUBSTACK_CARD_CSS,
        active="perspectives",
    )


def blog_markdown_to_html(body: str) -> str:
    """Minimal Markdown → HTML for imported briefing posts (stdlib only).

    Covers what the converted files use: ``#``/``##`` headings, ``**bold**``,
    ``*italic*``, ``>`` quotes, ``-`` lists, paragraphs. Everything is
    HTML-escaped first, so raw HTML in the source can never break the page.
    """
    import re

    blocks = []
    in_list = False
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if line.startswith("- "):
            if not in_list:
                blocks.append("<ul>")
                in_list = True
            blocks.append("<li>%s</li>" % _blog_inline(line[2:]))
            continue
        if in_list:
            blocks.append("</ul>")
            in_list = False
        if not line:
            continue
        if line.startswith("### "):
            blocks.append("<h4>%s</h4>" % _blog_inline(line[4:]))
        elif line.startswith("## "):
            blocks.append("<h3>%s</h3>" % _blog_inline(line[3:]))
        elif line.startswith("# "):
            blocks.append("<h3>%s</h3>" % _blog_inline(line[2:]))
        elif line.startswith("> "):
            blocks.append("<blockquote><p>%s</p></blockquote>" % _blog_inline(line[2:]))
        else:
            blocks.append("<p>%s</p>" % _blog_inline(line))
    if in_list:
        blocks.append("</ul>")
    return "\n".join(blocks)


def _blog_inline(text: str) -> str:
    import re

    safe = escape(text)
    safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
    safe = re.sub(r"\*(.+?)\*", r"<em>\1</em>", safe)
    safe = re.sub(r"`(.+?)`", r"<code>\1</code>", safe)
    return safe


def _render_blog_list(posts) -> str:
    """Render /blog/ list from imported posts (frontmatter date order)."""
    entries = []
    for post in sorted(posts, key=lambda p: str(p.get("date", "")), reverse=True):
        slug = escape(str(post.get("original_slug", "")), quote=True)
        title = escape(str(post.get("title", "")))
        date = escape(str(post.get("date", "")), quote=True)
        visible = escape(theme.display_date(str(post.get("date", ""))))
        entries.append(
            '<article class="page-post"><h2><a href="/blog/{slug}/">{title}</a></h2>'
            '<time datetime="{date}">{visible}</time></article>'.format(
                date=date, visible=visible, slug=slug, title=title))
    if not entries:
        entries.append('<p class="empty">현재 표시할 블로그 글이 없습니다.</p>')
    return _standalone_page(
        "블로그", "공개된 관점 브리핑 글을 모았습니다.",
        '<div class="page-posts">{}</div>'.format("".join(entries)),
        active="blog",
    )


def _render_blog_post(post, body_html: str) -> str:
    """Render one /blog/<slug>/ page. Title/date come from frontmatter."""
    title = str(post.get("title", ""))
    date = str(post.get("date", ""))
    content = (
        '<p class="post-meta"><time datetime="{date}">{visible}</time>'
        ' · 관점 브리핑</p>'
        '<div class="post-body">{body}</div>'
        '<a class="page-back" href="/blog/">← 목록으로</a>'.format(
            date=escape(date, quote=True),
            visible=escape(theme.display_date(date)),
            body=body_html,
        )
    )
    return _standalone_page(title, title, content, active="blog")


def _with_canonical(page: str, url: str) -> str:
    tag = '<link rel="canonical" href="{}">'.format(escape(url, quote=True))
    return page.replace("</head>", tag + "</head>", 1)


def render_blog_list(posts) -> str:
    """Render the blog index with its stable apex-domain canonical URL."""
    return _with_canonical(
        _render_blog_list(posts),
        "https://teemobkk.io/blog/",
    )


def render_trading_blog_list(posts) -> str:
    """Render /blog/ from the Substack '트레이딩' section archive."""
    entries = []
    for post in sorted(posts, key=lambda item: str(item.get("date", "")), reverse=True):
        url = str(post.get("url") or "")
        if not url.startswith("https://teemobkk.substack.com/"):
            continue
        title = escape(str(post.get("title") or ""))
        date = escape(str(post.get("date") or ""), quote=True)
        visible = escape(theme.display_date(str(post.get("date") or "")))
        summary = escape(str(post.get("summary") or ""))
        image_html = _substack_image_html(post)
        entries.append(
            '<article class="page-post">{image_html}<h2><a href="{url}" target="_blank" '
            'rel="noopener noreferrer">{title} ↗</a></h2><time datetime="{date}">'
            '{visible}</time>{summary_html}</article>'.format(
                image_html=image_html, url=escape(url, quote=True), title=title, date=date, visible=visible,
                summary_html='<p>{}</p>'.format(summary) if summary else ""))
    if not entries:
        entries.append('<p class="empty">현재 표시할 트레이딩 글이 없습니다.</p>')
    return _with_canonical(
        _standalone_page(
            "블로그", "Substack 트레이딩 섹션의 최신 글을 모았습니다.",
            '<div class="page-posts">{}</div><a class="section-link" '
            'href="https://teemobkk.substack.com/s/5d2" target="_blank" '
            'rel="noopener noreferrer">Substack 트레이딩 전체 보기 ↗</a>'.format("".join(entries)),
            extra_css=SUBSTACK_CARD_CSS,
            active="blog",
        ),
        "https://teemobkk.io/blog/",
    )


def render_blog_post(post, body_html: str) -> str:
    """Render a post with a host-independent canonical URL."""
    from urllib.parse import quote

    slug = quote(str(post.get("original_slug", "")), safe="-._~")
    return _with_canonical(
        _render_blog_post(post, body_html),
        "https://teemobkk.io/blog/{}/".format(slug),
    )


def render_indicators_page() -> str:
    """Render the complete public TradingView indicator catalogue."""
    content = (
        '<div class="indicators">{}</div>'
        '<a class="page-back" href="{}" target="_blank" rel="noopener noreferrer me">'
        '트레이딩뷰 프로필에서 전체 지표 보기 ↗</a>'
    ).format(render_indicator_cards(), escape(INDICATOR_PROFILE_URL, quote=True))
    return _standalone_page(
        "트레이딩뷰 지표",
        "차트 구조와 파동을 살펴보는 공개 지표입니다. 분석 보조 도구로 활용하세요.",
        content, extra_css=theme.INDICATOR_CSS, active="indicators",
    )


def _render_fx_kpi_strip() -> str:
    """Build an Uppity-style 4-card morning numbers strip from shared daily FX cache."""
    import json
    from pathlib import Path
    fx = {}
    date_label = ""
    for candidate in (Path("/opt/teemo-live-news/fx_rates_krw.json"),):
        try:
            if candidate.is_file():
                raw = json.loads(candidate.read_text(encoding="utf-8"))
                fx = raw.get("krw_per_unit") or {}
                date_label = str(raw.get("date") or "")
                break
        except Exception:
            pass
    thb = float(fx.get("THB") or 0)
    usd = float(fx.get("USD") or 0)
    jpy = float(fx.get("JPY") or 0)
    cny = float(fx.get("CNY") or 0)
    if thb <= 0:
        return ""
    return (
        '<div class="mag-kpi-grid" aria-label="오늘의 환율 및 주요 지표">'
        f'<div class="mag-kpi"><span class="mag-kpi-label"><span>태국 바트 (1 THB)</span><span>{escape(date_label)}</span></span>'
        f'<strong class="mag-kpi-val">{thb:.1f}원</strong>'
        f'<span class="mag-kpi-sub">100바트 ≈ {round(thb * 100):,}원</span></div>'
        f'<div class="mag-kpi"><span class="mag-kpi-label"><span>미국 달러 (1 USD)</span><span>{escape(date_label)}</span></span>'
        f'<strong class="mag-kpi-val">{round(usd):,}원</strong>'
        '<span class="mag-kpi-sub">당일 환율 기준</span></div>'
        f'<div class="mag-kpi"><span class="mag-kpi-label"><span>일본 엔 (100 JPY)</span><span>{escape(date_label)}</span></span>'
        f'<strong class="mag-kpi-val">{round(jpy * 100):,}원</strong>'
        f'<span class="mag-kpi-sub">1위안 ≈ {cny:.1f}원</span></div>'
        '<a class="mag-kpi" href="/news/ko/" style="text-decoration:none">'
        '<span class="mag-kpi-label"><span>실시간 뉴스</span><span>5분 갱신</span></span>'
        '<strong class="mag-kpi-val" style="color:var(--mag-accent)">오늘의 시장 →</strong>'
        '<span class="mag-kpi-sub">글로벌 · BTC · 태국 핵심 요약</span></a>'
        '</div>'
    )


def render_landing(posts=None) -> str:
    selected = [] if posts is None else list(posts)
    if not selected:
        from pages.build.page_build import read_blog_posts

        selected = read_blog_posts()
    cards = _homepage_post_cards(selected[:3])
    return (PAGE.replace('__POSTS__', cards)
            .replace('__FX_KPI_STRIP__', _render_fx_kpi_strip())
            .replace('__SHARED_THEME_CSS__', theme.shared_css())
            .replace('__INDICATOR_CSS__', theme.INDICATOR_CSS)
            .replace('__INDICATORS__', render_indicator_cards())
            .replace('__THEME_HEAD__', theme.theme_head_script())
            .replace('__HEADER__', theme.render_header("home"))
            .replace('__FOOTER__', theme.render_footer()))
