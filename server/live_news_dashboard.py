from __future__ import annotations

import sys
from pathlib import Path

# Repository-root bootstrap: this file is imported as <pkg>.<module>
# with the repository root on sys.path.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import argparse
from contextlib import closing
from server import admin_auth
from server import admin_page
from pipeline import category_rules as taxonomy
from server import econ_calendar
from pipeline import filter_learn
from collectors import google_news
from collectors import bluesky_source
from collectors import sbh_open_news
from collectors import sbh_source
from collectors import telegram_source
from collectors import whitehouse_source
from collectors import mideast_rss
import difflib
import email.utils
import html
from html.parser import HTMLParser
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
_REPO_ROOT = Path(__file__).resolve().parent.parent
ROOT = Path(os.environ.get("TEEMO_DATA_ROOT", str(_REPO_ROOT))).resolve()
DB_FILE = Path(os.environ.get("TEEMO_NEWS_DB_FILE", str(ROOT / "news.db"))).resolve()
PUBLIC_MODE = False
DEFAULT_INTERVAL = 30
RETENTION_HOURS = 24
ARCHIVE_DAYS = 90
# How long a Teemo's Pick phrase may be. It shows as one truncated line in the row and opens in full
# on hover, so the ceiling is about what the operator would ever type, not about the screen.
PICK_NOTE_MAX = 300
DEFAULT_LIMIT = 300
MAX_LIMIT = 1000
ICT = timezone(timedelta(hours=7), name="ICT")
THAI_REGION = "태국"
GLOBAL_REGION = "글로벌"
GENERIC_CATEGORY = "일반"
STATIC_FILES = {
    "/favicon.ico": ("pages/assets/favicon.ico", "image/x-icon"),
    "/assets/landing/hero-editorial.webp": ("assets/landing/hero-editorial.webp", "image/webp"),
    "/assets/landing/news-editorial.webp": ("assets/landing/news-editorial.webp", "image/webp"),
    "/assets/landing/btc-analysis.webp": ("assets/landing/btc-analysis.webp", "image/webp"),
    "/favicon-32.png": ("pages/assets/favicon-32.png", "image/png"),
    "/favicon-16.png": ("pages/assets/favicon-16.png", "image/png"),
    "/apple-touch-icon.png": ("pages/assets/apple-touch-icon.png", "image/png"),
    "/robots.txt": ("pages/assets/robots.txt", "text/plain; charset=utf-8"),
    "/sitemap.xml": ("sitemap.xml", "application/xml; charset=utf-8"),
    "/privacy": ("pages/static/privacy.html", "text/html; charset=utf-8"),
    "/privacy/": ("pages/static/privacy.html", "text/html; charset=utf-8"),
    "/privacy/en": ("pages/static/privacy_en.html", "text/html; charset=utf-8"),
    "/privacy/en/": ("pages/static/privacy_en.html", "text/html; charset=utf-8"),
    "/about": ("pages/static/about/index.html", "text/html; charset=utf-8"),
    "/about/": ("pages/static/about/index.html", "text/html; charset=utf-8"),
    "/perspectives": ("perspectives/index.html", "text/html; charset=utf-8"),
    "/perspectives/": ("perspectives/index.html", "text/html; charset=utf-8"),
    "/indicators": ("indicators/index.html", "text/html; charset=utf-8"),
    "/indicators/": ("indicators/index.html", "text/html; charset=utf-8"),
    "/tradingtalk": ("pages/static/tradingtalk/index.html", "text/html; charset=utf-8"),
    "/tradingtalk/": ("pages/static/tradingtalk/index.html", "text/html; charset=utf-8"),
    "/lab": ("pages/static/lab/index.html", "text/html; charset=utf-8"),
    "/lab/": ("pages/static/lab/index.html", "text/html; charset=utf-8"),
}


def blog_page_path(request_path: str) -> str | None:
    """Map a blog URL to a generated file without accepting paths or file extensions."""
    if request_path in ("/blog", "/blog/"):
        return "blog/index.html"
    if not request_path.startswith("/blog/"):
        return None
    slug = request_path[len("/blog/"):].rstrip("/")
    if not slug or "/" in slug:
        return None
    if any(not (char.isascii() and (char.islower() or char.isdigit() or char == "-"))
           for char in slug):
        return None
    if slug.startswith("-") or slug.endswith("-") or "--" in slug:
        return None
    return f"blog/{slug}/index.html"


USER_AGENT = "TeemoLiveNewsDashboard/1.0 (+local research dashboard)"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

RSS_SOURCES = [
    ("CoinDesk", "crypto", "https://www.coindesk.com/arc/outboundfeeds/rss"),
    ("Cointelegraph", "crypto", "https://cointelegraph.com/rss"),
    ("The Block", "crypto", "https://www.theblock.co/rss.xml"),
    ("CryptoSlate", "crypto", "https://cryptoslate.com/feed/"),
    ("Decrypt", "crypto", "https://decrypt.co/feed"),
    ("Bitcoin Magazine", "crypto", "https://bitcoinmagazine.com/.rss/full/"),
    ("Protos", "crypto", "https://protos.com/feed/"),
    ("SEC", "official", "https://www.sec.gov/news/pressreleases.rss"),
    ("Federal Reserve", "official", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("Fed Speeches", "official", "https://www.federalreserve.gov/feeds/speeches.xml"),
    ("ECB", "official", "https://www.ecb.europa.eu/rss/press.html"),
    ("Bank of England", "official", "https://www.bankofengland.co.uk/rss/news"),
    # Macro and market wires. Measured on the day they were added: 7-50 items each, newest within
    # a day, so they are alive rather than cached shells (tools/probe_sources.py).
    ("MarketWatch", "news", "https://feeds.marketwatch.com/marketwatch/topstories/"),
    ("CNBC Finance", "news", "https://www.cnbc.com/id/10000664/device/rss/rss.html"),
    ("Investing.com", "news", "https://www.investing.com/rss/news.rss"),
    ("Seeking Alpha", "news", "https://seekingalpha.com/market_currents.xml"),
    ("FinancialJuice", "breaking", "https://www.financialjuice.com/feed.ashx?xy=rss"),
]

# The last real answer per source, so a source that is skipped this cycle keeps showing what it
# actually said the last time it was asked.
_last_source_status: dict[str, Any] = {}
_cycle = {"count": 0}

# FinancialJuice is the priority breaking-news feed. Poll it once per collector cycle (normally
# every 60 seconds), ahead of the other feeds, and back off only after an actual failure/429.
# A successful response includes a rolling RSS window, so the next successful cycle catches up
# after a transient outage. FXStreet was dropped: it answers 403 from the deployed host.
SLOW_SOURCES: dict[str, int] = {}
_FINANCIALJUICE_MIN_POLL_SECONDS = 60
_FINANCIALJUICE_MAX_BACKOFF_SECONDS = 300
_financialjuice_poll: dict[str, Any] = {
    "next_poll_at": 0.0,
    "consecutive_failures": 0,
    "last_success_at": "",
    "last_inserted_at": "",
}

# 태국 교민용 일반 뉴스. 영문 매체와 태국어 매체를 함께 수집한다.
#
# 후보는 2026-09-26에 배포 호스트에서 직접 실측했다(VPS에서 60초마다 가져오는 입장이 기준 —
# 집에서는 200인데 호스트에서 403인 곳이 여럿이라 시험 위치가 결과를 바꾼다). 각 줄의 숫자는
# 하루 발행량 / 그중 이미 창에 있던 기사 / 순증이다. 24시간 동안의 실측:
#
#   태국어 매체  MGR Online 20/0/20 · Prachachat 30/0/30 ·
#                Thaiger Thai 20/0/20
#   교민·영문    ASEAN NOW Thailand 15/0/15 · The Thaiger 8/1/7 · The Pattaya News 8/0/8 ·
#                Chiang Rai Times 10/0/10 · Thai Examiner 5/0/5 · Kaohoon International 10/0/10
#   생활·지역    TAT Newsroom 1/0/1 · Phuket Express 1/0/1 · Hua Hin Today (느림) ·
#                Bangkok Post Breaking 10/8/2
# The Standard's general feed returned malformed XML in the 2026-11-06 source audit; use its
# business-category feed instead.
#
# 영문 태국 매체는 Google News와 크게 겹친다(Bangkok Post는 10건이 10건 모두 이미 창에 있었다).
# 순증이 작은 곳은 그래도 태국 탭의 출처가 Google News 한 곳뿐이던 상태를 깨는 값이 있고,
# 태국어 매체는 겹침이 0이다 - 중복 판정 키가 태국 문자를 지워 빈 키가 되기 때문이며,
# 이는 중복 차단이 태국어 기사에는 사실상 걸리지 않는다는 뜻이기도 하다.
#
# 호스트에서 막혀 못 넣은 곳(집에서는 200): Thairath(403, 아래 기존 줄), khaosod.co.th(401),
# kaohoon.com(403), tnnthailand.com(403), immigration.go.th·disaster.go.th·bangkok.go.th(403),
# pattayamail.com(양쪽 403). tmd.go.th·air4thai.pcd.go.th는 인증서가 깨져 있다.
# 죽은 피드: Coconuts Bangkok(최신 829일 전), Chiang Mai Citylife(1143일), Isaan Record(5567일),
# Nation Thailand(RSS 없음), Thai PBS World(파싱 불가), BenarNews·Phuket News·Samui Times(404).
THAI_RSS_SOURCES = [
    ("Bangkok Post", "thai", "https://www.bangkokpost.com/rss/data/topstories.xml"),
    ("Bangkok Post Business", "thai", "https://www.bangkokpost.com/rss/data/business.xml"),
    ("Thailand Business News", "thai", "https://www.thailand-business-news.com/feed/"),
    ("Bangkok Post Breaking", "thai", "https://www.bangkokpost.com/rss/data/breakingnews.xml"),
    ("Khaosod English", "thai", "https://www.khaosodenglish.com/feed/"),
    ("Thai Enquirer", "thai", "https://www.thaienquirer.com/feed/"),
    ("Prachatai English", "thai", "https://prachataienglish.com/feed/"),
    ("The Thaiger", "thai", "https://thethaiger.com/feed"),
    ("The Pattaya News", "thai", "https://thepattayanews.com/feed/"),
    ("Chiang Rai Times", "thai", "https://www.chiangraitimes.com/feed/"),
    ("Thai Examiner", "thai", "https://www.thaiexaminer.com/feed"),
    ("Kaohoon International", "thai", "https://www.kaohooninternational.com/feed"),
    ("ASEAN NOW Thailand", "thai", "https://aseannow.com/rss/44-thailand-news.xml"),
    ("TAT Newsroom", "thai", "https://www.tatnews.org/feed/"),
    ("Phuket Express", "thai", "https://thephuketexpress.com/feed/"),
    ("Hua Hin Today", "thai", "https://www.huahintoday.com/feed/"),
    ("Thairath", "thai", "https://www.thairath.co.th/rss/news"),
    ("Matichon", "thai", "https://www.matichon.co.th/feed"),
    ("MGR Online", "thai", "https://mgronline.com/store/rss/index.xml"),
    ("Prachachat", "thai", "https://www.prachachat.net/feed"),
    ("The Standard", "thai", "https://thestandard.co/category/business/feed/"),
    ("Thaiger Thai", "thai", "https://thethaiger.com/th/feed"),
]


def poll_plan(turn: int) -> tuple[list[tuple[str, str, str, str]], list[tuple[str, str, str, str]]]:
    """Which RSS jobs this cycle asks, and which sit the cycle out.

    A source absent from SLOW_SOURCES is asked every single cycle; one in it is asked every Nth
    cycle. The test of that is `turn % N == 0`, and getting it wrong is silent in a way worth
    writing down: the interval-1 case divides by 1, so `turn % 1 == 1` never matches - every
    source without a slower poll was left out of every cycle for six days (2026-09-20 to
    09-26) while the operator panel carried them as `ok: true, count: 0` under "slower poll:
    not asked this cycle". Only FinancialJuice, the one source with an interval of 5, was
    fetched at all.
    """
    jobs = [(source, source_type, url, GLOBAL_REGION) for source, source_type, url in RSS_SOURCES]
    jobs += [(source, source_type, url, THAI_REGION) for source, source_type, url in THAI_RSS_SOURCES]
    asked = [job for job in jobs if turn % max(1, SLOW_SOURCES.get(job[0], 1)) == 0]
    sat_out = [job for job in jobs if job not in asked]
    return asked, sat_out


COINNESS_BREAKING_URL = "https://api.coinness.com/feed/v2/breaking-news"
COINNESS_STOCK_URL = "https://api.coinness.com/feed/v1/stock-breaking-news"
SBH_SITEMAP_URL = "https://www.sbhnews.com/sitemap.xml"
SBH_SITEMAP_TTL = 600
_sbh_sitemap_cache: dict[str, Any] = {"at": 0.0, "urls": []}

GOOGLE_QUERIES = [
    ("Google News · 글로벌 증시", "(S&P 500 OR Nasdaq OR Wall Street earnings OR Dow Jones) when:2d"),
    ("Google News · 금리·달러", "(Federal Reserve OR interest rates OR Treasury yield OR DXY) when:2d"),
    ("Google News · 원자재·금·유가", "(gold price OR crude oil OR Brent OR copper OR commodities) when:2d"),
    ("Google News · 환율·아시아경제", "(USD THB OR Japanese yen OR BOJ OR China economy OR ECB) when:2d"),
    ("Google News · 유동성", "(central bank OR Treasury OR inflation OR CPI OR PCE OR GDP) when:2d"),
    ("Google News · 미국 정책·트럼프", "(Trump tariff OR White House economy OR US trade policy) when:2d"),
    ("Google News · ETF", "(S&P 500 ETF OR Nasdaq ETF OR bond ETF OR gold ETF OR bitcoin ETF) when:2d"),
    ("Google News · 지정학", "(oil price OR Strait of Hormuz OR Middle East trade OR sanctions) when:2d"),
    ("Google News · 한국경제", "(KOSPI OR Bank of Korea OR 원달러 환율 OR 한국 수출) when:2d"),
    ("Google News · Bitcoin", "bitcoin when:2d"),
    ("Google News · 파생상품", "bitcoin liquidation when:2d"),
    ("Google News · 온체인·기관", "bitcoin onchain when:2d"),
    ("Google News · 스테이블코인", "bitcoin stablecoin USDT USDC liquidity when:2d"),
    ("Google News · X 발언", "bitcoin Saylor OR Musk OR Dorsey when:2d"),
]

# 태국 관련 구글 뉴스. 한국어 쿼리는 태국 관련 항목만 남기도록 제목 필터를 건다.
THAI_GOOGLE_QUERIES = [
    ("Google News · 태국", "Thailand when:1d", ()),
    ("Google News · 방콕", "Bangkok when:1d", ()),
    ("Google News · 태국 교민", "태국 when:2d", ("태국", "방콕", "치앙마이", "푸껫", "파타야", "태국인")),
]

# 태국 탭에서 걸러낼 저품질·비태국 매체. 구글뉴스 제목 뒤에 붙는 매체명으로 판별한다.
THAI_BLOCK_TERMS = ("calgary roughnecks", "specialtimes", "vietnam.vn", "vietnamnet", "vnexpress", "baoquocte")

def fetch_bytes(url: str, timeout: int = 12) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml, application/json, text/xml, */*"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def clean_text(value: str) -> str:
    value = html.unescape(value or "")
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def first_text(node: ET.Element, names: tuple[str, ...]) -> str:
    for name in names:
        found = node.find(name)
        if found is not None and found.text:
            return clean_text(found.text)
    return ""


class _RSSBodyParser(HTMLParser):
    """Extract readable paragraphs from an RSS article body without retaining markup."""

    BLOCKS = {"address", "blockquote", "br", "dd", "div", "h1", "h2", "h3", "h4",
              "li", "ol", "p", "section", "table", "tr", "ul"}
    EXCLUDED = {"aside", "button", "figcaption", "footer", "form", "header", "iframe",
                "nav", "noscript", "script", "style", "svg", "template"}
    EXCLUDED_HINT_RE = re.compile(
        r"(?:share|social|advert|related|recommend|subscribe|newsletter|author|breadcrumb|"
        r"sidebar|comment|footer|header|navigation|widget|popular|trending|promo|caption|outbrain)", re.I
    )

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[tuple[str, bool]] = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        values = {key.lower(): value or "" for key, value in attrs}
        labels = " ".join(values.get(key, "") for key in ("id", "class", "aria-label", "role"))
        excluded = tag in self.EXCLUDED or bool(self.EXCLUDED_HINT_RE.search(labels))
        self.stack.append((tag, excluded))
        if excluded:
            self.skip_depth += 1
        if tag in self.BLOCKS:
            self._break()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        index = next((i for i in range(len(self.stack) - 1, -1, -1)
                      if self.stack[i][0] == tag), None)
        if index is not None:
            removed = self.stack[index:]
            del self.stack[index:]
            self.skip_depth = max(0, self.skip_depth - sum(1 for _tag, excluded in removed if excluded))
        if tag in self.BLOCKS:
            self._break()

    def handle_data(self, data):
        text = data.strip()
        if text and not self.skip_depth:
            self.parts.append(text + " ")

    def _break(self):
        if not self.skip_depth and (not self.parts or self.parts[-1] != "\n"):
            self.parts.append("\n")


class _RSSImageParser(HTMLParser):
    """Collect image candidates from article HTML supplied by RSS feeds."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.images: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = {key.lower(): value or "" for key, value in attrs}
        if tag == "img":
            candidates = []
            for item in (values.get("data-lazy-srcset") or values.get("srcset") or "").split(","):
                bits = item.strip().rsplit(None, 1)
                if not bits or not bits[0]:
                    continue
                width = 0
                if len(bits) == 2:
                    match = re.fullmatch(r"(\d+)w", bits[1])
                    if match:
                        width = int(match.group(1))
                candidates.append((width, bits[0]))
            self.images.extend(url for _width, url in sorted(candidates, reverse=True))
            for key in ("data-orig-file", "data-lazy-src", "data-src", "data-original", "src"):
                if values.get(key):
                    self.images.append(values[key])
        elif tag == "link" and "image_src" in values.get("rel", "").lower() and values.get("href"):
            self.images.append(values["href"])


def rss_article_body(markup: str) -> str:
    parser = _RSSBodyParser()
    try:
        parser.feed(str(markup or ""))
        parser.close()
    except Exception:
        return ""
    raw = html.unescape("".join(parser.parts)).replace("\xa0", " ")
    paragraphs = [re.sub(r"\s+", " ", part).strip() for part in raw.splitlines()]
    return "\n\n".join(part for part in paragraphs if part)[:50000].strip()


def rss_article_image(item: ET.Element, content_markup: str, base_url: str) -> str:
    candidates: list[str] = []
    for node in item.iter():
        local_name = node.tag.rsplit("}", 1)[-1].lower()
        if local_name not in {"thumbnail", "content", "enclosure"}:
            continue
        media_type = str(node.attrib.get("type") or "").lower()
        medium = str(node.attrib.get("medium") or "").lower()
        if (media_type and not media_type.startswith("image/")) or (medium and medium != "image"):
            continue
        candidate = node.attrib.get("url") or node.attrib.get("href") or ""
        if candidate:
            candidates.append(candidate)
    image_parser = _RSSImageParser()
    try:
        image_parser.feed(content_markup or "")
        image_parser.close()
    except Exception:
        pass
    candidates.extend(image_parser.images)
    for candidate in candidates:
        resolved = _absolute_media_url(candidate, base_url)
        if resolved:
            return resolved
    return ""


def parse_date(value: str) -> str:
    if not value:
        return ""
    # Some feeds use YYYYMMDDhhmmss, while RSS commonly uses RFC 822 or ISO 8601.
    if re.fullmatch(r"\d{14}", value.strip()):
        try:
            return datetime.strptime(value.strip(), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            return ""
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone(timezone.utc).isoformat()
        except ValueError:
            return ""


def _retry_after_seconds(error: Exception) -> int:
    """Read an HTTP Retry-After value when an upstream sends one."""
    headers = getattr(error, "headers", None)
    value = headers.get("Retry-After", "") if headers else ""
    if not value:
        return 0
    try:
        return max(0, int(value.strip()))
    except (AttributeError, TypeError, ValueError):
        try:
            retry_at = email.utils.parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0, int((retry_at.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            return 0


def parse_rss(payload: bytes, source: str, source_type: str, region: str = "글로벌") -> list[dict[str, Any]]:
    root = ET.fromstring(payload)
    entries = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
    output = []
    for item in entries:
        title = first_text(item, ("title", "{http://www.w3.org/2005/Atom}title"))
        link = first_text(item, ("link", "{http://www.w3.org/2005/Atom}link"))
        if not link:
            link_node = item.find("{http://www.w3.org/2005/Atom}link")
            link = link_node.attrib.get("href", "") if link_node is not None else ""
        summary = first_text(item, ("description", "summary", "{http://www.w3.org/2005/Atom}summary", "{http://www.w3.org/2005/Atom}content"))
        published = first_text(item, ("pubDate", "published", "updated", "{http://www.w3.org/2005/Atom}published", "{http://www.w3.org/2005/Atom}updated"))
        # Google News names the publisher in <source>, and that name is the only one the feed
        # carries for the story: the row is filed under the collecting query ("Google News · ETF")
        # because that is what the source filter addresses, so the publisher name is kept apart in
        # its own field instead of replacing it. Feeds that carry no <source> leave it empty and the
        # page falls back to the hostname of the resolved link.
        original_source = first_text(item, ("source", "{http://www.w3.org/2005/Atom}source"))
        if title and link:
            article = make_article(title, link, summary, parse_date(published), source, source_type,
                                   region, original_source)
            content_node = item.find("{http://purl.org/rss/1.0/modules/content/}encoded")
            if content_node is None:
                content_node = item.find("{http://www.w3.org/2005/Atom}content")
            content_markup = str(content_node.text or "") if content_node is not None else ""
            image_markup = content_markup
            for summary_tag in ("description", "{http://www.w3.org/2005/Atom}summary"):
                summary_node = item.find(summary_tag)
                if summary_node is not None and summary_node.text:
                    image_markup += "\n" + str(summary_node.text)
            if content_markup:
                body = rss_article_body(content_markup)
                # Some feeds repeat the same short teaser in description and content:encoded.
                # Only treat a meaningfully longer body as source text for full translation.
                if len(body) >= max(500, int(len(article["summary"]) * 1.25)):
                    article["full_text"] = body
            article["image_url"] = rss_article_image(item, image_markup, link)
            output.append(article)
    return output


def canonical_link(link: str) -> str:
    """Drop tracking parameters that would turn one article into several rows.

    FinancialJuice serves the same story as ?xy=rss, ?xy=free, ?xy=1 or with no query at
    all, and which variant a request gets back varies from request to request. The link
    is the table's primary key, so without this the same story is stored once per variant
    and separated by whole collection cycles, which no in-cycle title check can catch.
    """
    link = (link or "").strip()
    if re.match(r"^https?://(?:www\.)?financialjuice\.com/news/", link, re.I):
        return link.split("?", 1)[0].split("#", 1)[0]
    return link


def make_article(title: str, link: str, summary: str, published: str, source: str, source_type: str,
                 region: str = "글로벌", original_source: str = "") -> dict[str, Any]:
    link = canonical_link(link)
    title = re.sub(r"^FinancialJuice:\s*", "", title or "")
    text = f"{title} {summary}".lower()
    categories = taxonomy.match_all(text, taxonomy.rules_for(region, THAI_REGION)) or [GENERIC_CATEGORY]
    category = categories[0]
    if region == "태국":
        asset = "태국"
        priority = 2
        if category in {"태국 정치·사회", "태국 경제"}:
            priority += 1
        if category in {"비자·이민", "사고·재난"}:
            priority += 2
        if source_type == "official":
            priority += 1
        if any(word in text for word in ("urgent", "breaking", "warning", "alert", "속보", "긴급", "경보")):
            priority += 1
    else:
        if "bitcoin" in text or "btc" in text or "비트코인" in text:
            asset = "BTC"
        elif "ethereum" in text or " ether " in f" {text} " or re.search(r"(?<![a-z])eth(?![a-z])", text):
            asset = "ETH"
        else:
            asset = "시장"
        priority = 3
        if source_type == "official":
            priority += 2
        # No blanket bonus for breaking-news feeds. FinancialJuice, SBHNews and CoinNess
        # stamp *every* item as breaking, which pinned a whole source at the top band no
        # matter what it published (measured: 100% of each source's day at 4+; after this
        # change the same sources sit at 17-40%). The per-article keyword check below
        # carries the real urgency signal.
        if category in {"ETF·수급", "규제·정책", "거시경제", "지정학"}:
            priority += 1
        if any(word in text for word in ("breaking", "urgent", "hack", "approval", "approved", "소식")):
            priority += 1
    return {
        "title": clean_text(title),
        "summary": clean_text(summary)[:800],
        "link": link.strip(),
        "source": source,
        # The publisher's own name from the feed, kept beside `source` rather than replacing it.
        "original_source": clean_text(original_source),
        "source_type": source_type,
        "region": region,
        "category": category,
        "categories": categories,
        "asset": asset,
        "priority": min(priority, 5),
        "published_at": published,
        "collected_at": datetime.now(timezone.utc).isoformat(),
    }


def fetch_google_news(source: str, query: str, region: str = "글로벌", require_terms: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    korean = any("\uac00" <= char <= "\ud7a3" for char in query)
    params = urllib.parse.urlencode({"q": query, "hl": "ko" if korean else "en-US", "gl": "KR" if korean else "US", "ceid": "KR:ko" if korean else "US:en"})
    url = f"https://news.google.com/rss/search?{params}"
    try:
        fetched = parse_rss(fetch_bytes(url), source, "aggregated", region)
    except Exception as exc:
        logging.warning("Google News failed (%s): %s", query, exc)
        return []
    if require_terms:
        fetched = [article for article in fetched if any(term in f"{article['title']} {article['summary']}" for term in require_terms)]
    if region == "태국":
        fetched = [article for article in fetched if not any(block in article["title"].lower() for block in THAI_BLOCK_TERMS)]
        # Definite non-resident noise (encyclopaedia/history sites, foreign-navy
        # vessel publicity, other-country ceremonial-friendship promos). Thai-only:
        # the global feed path above is untouched.
        fetched = [article for article in fetched if not taxonomy.is_thai_noise_article(
            article.get("title", ""), article.get("summary", ""),
            f"{article.get('source', '')} {article.get('original_source', '')}",
            article.get("link", ""))]
    return fetched


def _coinness_items(url: str, source: str, limit: int, link_path: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    target = f"{url}?limit={limit}"
    try:
        request = urllib.request.Request(target, headers={"User-Agent": USER_AGENT, "Accept": "application/json", "Origin": "https://coinness.com", "Referer": "https://coinness.com/"})
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
        items = data if isinstance(data, list) else data.get("items", [])
        output = []
        for item in items:
            title = clean_text(item.get("title", ""))
            # CoinNess sends no link for either feed, so the article URL is built per feed:
            # breaking news lives at /news/{id}, stock news at /stock-news/{id}/quote.
            link = (item.get("link") or "").strip() or "https://coinness.com/" + link_path.format(item_id=item.get("id", ""))
            if title and link:
                article = make_article(title, link, item.get("content", ""), parse_date(item.get("publishAt", "")), source, "breaking")
                if item.get("isImportant"):
                    article["priority"] = min(article["priority"] + 1, 5)
                output.append(article)
        return output, {"ok": True, "count": len(output), "fetched": len(items), "url": target}
    except Exception as exc:
        logging.warning("CoinNess failed (%s): %s", source, exc)
        return [], {"ok": False, "count": 0, "url": target, "error": str(exc)[:180]}


def fetch_coinness(limit: int = 30) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return _coinness_items(COINNESS_BREAKING_URL, "CoinNess", limit, "news/{item_id}")


def fetch_coinness_stock(limit: int = 30) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return _coinness_items(COINNESS_STOCK_URL, "CoinNess Stock", limit, "stock-news/{item_id}/quote")


def _sbh_recent_urls() -> list[str]:
    now = time.monotonic()
    if now - _sbh_sitemap_cache["at"] < SBH_SITEMAP_TTL and _sbh_sitemap_cache["urls"]:
        return _sbh_sitemap_cache["urls"]
    payload = fetch_bytes(SBH_SITEMAP_URL, timeout=25).decode("utf-8", errors="replace")
    locs = re.findall(r"<loc>(https://www\.sbhnews\.com/news/[^<]+)</loc>", payload)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=RETENTION_HOURS)
    kst = timezone(timedelta(hours=9), name="KST")
    recent = []
    for loc in locs:
        match = re.search(r"(\d{4})-(\d{2})-(\d{2})-(AM|PM)-(\d{2})-(\d{2})$", loc)
        if not match:
            continue
        year, mon, day, meridiem, hour, minute = match.groups()
        hour = int(hour) % 12 + (12 if meridiem == "PM" else 0)
        try:
            published = datetime(int(year), int(mon), int(day), hour, int(minute), tzinfo=kst).astimezone(timezone.utc)
        except ValueError:
            continue
        if published >= cutoff:
            recent.append((published, loc))
    recent.sort(reverse=True)
    urls = [loc for _, loc in recent]
    _sbh_sitemap_cache["at"] = now
    _sbh_sitemap_cache["urls"] = urls
    return urls


def _sbh_parse_page(payload: bytes) -> tuple[str, str, str]:
    text = payload.decode("utf-8", errors="replace")
    match = re.search(r'<script type="application/ld\+json">(.*?)</script>', text, re.S)
    if not match:
        return "", "", ""
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return "", "", ""
    if isinstance(data, list):
        data = next((entry for entry in data if isinstance(entry, dict) and entry.get("@type") == "NewsArticle"), {})
    if not isinstance(data, dict):
        return "", "", ""
    return clean_text(data.get("headline", "")), clean_text(data.get("description", "")), data.get("datePublished", "") or ""


def fetch_sbhnews(max_pages: int = 8) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        urls = _sbh_recent_urls()
    except Exception as exc:
        logging.warning("SBHNews sitemap failed: %s", exc)
        return [], {"ok": False, "count": 0, "url": SBH_SITEMAP_URL, "error": str(exc)[:180]}
    try:
        seen = existing_links()
    except Exception:
        seen = set()
    pending = [url for url in urls if url not in seen][:max_pages]

    def load(url: str) -> tuple[str, tuple[str, str, str]]:
        try:
            return url, _sbh_parse_page(fetch_bytes(url, timeout=10))
        except Exception as exc:
            logging.warning("SBHNews page failed (%s): %s", url, exc)
            return url, ("", "", "")

    output: list[dict[str, Any]] = []
    if pending:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for url, (headline, description, published) in pool.map(load, pending):
                if headline:
                    output.append(make_article(headline, url, description, parse_date(published), "SBHNews", "breaking"))
    return output, {"ok": True, "count": len(output), "scanned": len(urls), "pending": len(pending), "url": SBH_SITEMAP_URL}


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9가-힣]", "", title.lower())


# Only remove a publisher suffix that matches the row's known publisher. A generic " - tail" rule
# can erase meaningful parts of headlines (for example, "... - after talks continue").
_PUBLISHER_ALIASES = {
    "新华网": ("Xinhua",),
    "xinhua": ("新华网",),
}


def dedupe_key(title: str, publisher: str = "") -> str:
    """The identity two copies of one story share.

    Measured on the live Thailand window (300 rows, 2026-09-26): the same wire story arrived as
    "Thailand issues warning of heavy rain" from Global Times, from english.news.cn twice under two
    different Google links, and from Xinhua. Their headlines are identical once the trailing outlet
    name is removed, which is what this key does before comparing anything.
    """
    text = str(title or "")
    publisher_names = [str(publisher or "").strip()]
    publisher_names.extend(_PUBLISHER_ALIASES.get(publisher_names[0].casefold(), ()))
    for name in publisher_names:
        if name:
            text = re.sub(r"\s*[-\u2013\u2014|]\s*" + re.escape(name) + r"\s*$", "", text,
                          flags=re.IGNORECASE)
    return normalize_title(text)


def publisher_url(link: str) -> str:
    """A story identity taken from a link that is the publisher's own: no query, no fragment.

    An aggregator link is not an identity - Google hands the same article out under several of them
    - so it answers "" here and the caller falls back to the title key.
    """
    link = canonical_link(link or "")
    if not link or google_news.is_aggregator(link):
        return ""
    return link.split("#", 1)[0].split("?", 1)[0]


def _story_identity(article: dict[str, Any], resolved: str = "") -> tuple[str, str]:
    """(title key, publisher url) for a row; the publisher url is "" when the story has none."""
    key = dedupe_key(str(article.get("title") or ""), str(article.get("original_source") or ""))
    url = publisher_url(str(article.get("link") or "")) or str(resolved or "")
    return key, url.split("#", 1)[0].split("?", 1)[0] if url else ""


def dedupe(articles: list[dict[str, Any]], limit: int | None = None) -> list[dict[str, Any]]:
    from pipeline import semantic_event
    articles = sorted(articles, key=lambda item: (item.get("published_at", ""), item["priority"]), reverse=True)
    kept: list[dict[str, Any]] = []
    seen_links: set[str] = set()
    urls: set[str] = set()
    keys: list[str] = []
    for article in articles:
        link = canonical_link(article["link"])
        key, url = _story_identity(article)
        if link in seen_links:
            continue
        if url and url in urls:
            continue
        if key and any(_similar_title(key, old) for old in keys):
            continue
        if any(semantic_event.same_event(article, old) for old in kept):
            continue
        seen_links.add(link)
        if url:
            urls.add(url)
        keys.append(key)
        article["link"] = link
        kept.append(article)
    return kept if limit is None else kept[:limit]


def _similar_title(key: str, old: str) -> bool:
    # quick_ratio is an upper bound on ratio, so it safely prefilters the expensive compare.
    matcher = difflib.SequenceMatcher(None, key, old)
    return matcher.quick_ratio() >= 0.88 and matcher.ratio() >= 0.88


def dedupe_by_region(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    thai = [article for article in articles if article.get("region") == THAI_REGION]
    other = [article for article in articles if article.get("region") != THAI_REGION]
    return dedupe(other) + dedupe(thai)


def stored_identities(hours: int = RETENTION_HOURS) -> dict[str, tuple[set[str], set[str]]]:
    """{region: (title keys, publisher urls)} of the stories already stored inside the window.

    Per region on purpose: the same story is filed under both the global and the Thailand view, and
    each tab is meant to show it - the two views are not duplicates of each other.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours)))).isoformat()
    with DB_LOCK, db_connect() as connection:
        rows = connection.execute(
            "SELECT link, title, region, original_source FROM articles WHERE published_at >= ?",
            (cutoff,)).fetchall()
        try:
            resolved = google_news.load(connection)
        except sqlite3.Error:
            resolved = {}
    known: dict[str, tuple[set[str], set[str]]] = {}
    for row in rows:
        region = str(row["region"] or GLOBAL_REGION)
        keys, urls = known.setdefault(region, (set(), set()))
        key, url = _story_identity({"title": row["title"], "link": row["link"],
                                    "original_source": row["original_source"]},
                                   resolved.get(str(row["link"] or ""), ""))
        if key:
            keys.add(key)
        if url:
            urls.add(url)
    return known


def _identity_equal(key: str, url: str, keys: set[str], urls: set[str]) -> bool:
    """Whether this story is already in the set: the same link identity, or the same headline.

    The headline compare is exact and the fuzzy one is only used by the in-cycle dedupe, so two
    different stories that merely share a topic ("Flooding hits Bangkok…" and "Bangkok Flood Risk
    Rises…", measured 0.55 apart) stay two stories.
    """
    if url and url in urls:
        return True
    return bool(key) and key in keys


def drop_already_stored(articles: list[dict[str, Any]],
                        hours: int = RETENTION_HOURS) -> list[dict[str, Any]]:
    """The same story, seen again in a later cycle, is not stored twice.

    The link is the table's key, so an identical link could never be inserted twice - what got
    through was the same story arriving under a second Google link for the same article, or from a
    second outlet carrying the same wire copy. Measured on the live Thailand window: 52 of 300 rows
    (17%) repeated a story that was already there.
    """
    known = stored_identities(hours)
    kept: list[dict[str, Any]] = []
    for article in articles:
        region = str(article.get("region") or GLOBAL_REGION)
        keys, urls = known.setdefault(region, (set(), set()))
        key, url = _story_identity(article)
        if _identity_equal(key, url, keys, urls):
            continue
        if key:
            keys.add(key)
        if url:
            urls.add(url)
        kept.append(article)
    return kept


def dedupe_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same screen dedupe, applied to rows on their way out to a reader.

    Rows arrive newest first, and the newest copy is the one kept. This runs on the read paths that
    feed a screen - the API the pages read and the published JSON - so the duplicates already in the
    database stop being shown, while nothing is deleted and the push path keeps its own selection.
    """
    from pipeline import semantic_event
    seen: dict[str, tuple[set[str], set[str]]] = {}
    seen_links: dict[str, set[str]] = {}
    seen_events: dict[str, list[dict[str, Any]]] = {}
    out: list[dict[str, Any]] = []
    for item in items:
        region = str(item.get("region") or GLOBAL_REGION)
        keys, urls = seen.setdefault(region, (set(), set()))
        links = seen_links.setdefault(region, set())
        link = canonical_link(str(item.get("link") or ""))
        priority_source = str(item.get("source") or "") == "FinancialJuice"
        if link and link in links:
            continue
        key, url = _story_identity(item, str(item.get("original_link") or ""))
        events = seen_events.setdefault(region, [])
        # Keep FinancialJuice's own alert visible even when another publisher carries a similar
        # headline. The feed is the priority source for time-sensitive economic releases; merging it
        # away would hide the very alert its fast lane is intended to preserve.
        if not priority_source:
            if _identity_equal(key, url, keys, urls):
                continue
            if any(semantic_event.same_event(item, previous) for previous in events):
                continue
        if link:
            links.add(link)
        if key:
            keys.add(key)
        if url:
            urls.add(url)
        out.append(item)
        events.append(item)
    return out


def keep_recent(articles: list[dict[str, Any]], hours: int = RETENTION_HOURS) -> list[dict[str, Any]]:
    """Keep only articles with a parseable publication time inside the rolling window."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    ceiling = now + timedelta(hours=1)
    kept = []
    for article in articles:
        value = article.get("published_at", "")
        try:
            published = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            published = published.astimezone(timezone.utc)
            if published > ceiling:
                # Some feeds mislabel local time; a far-future stamp would pin the card to the top forever.
                published = now
                article["published_at"] = now.isoformat()
            if published >= cutoff:
                kept.append(article)
        except (AttributeError, ValueError):
            continue
    return kept


DB_LOCK = threading.Lock()


def _kwmatch(text: str, needle: str) -> int:
    """SQL-callable wrapper for the shared term rule, so the filter runs inside the query.

    Filtering in Python after the query would break LIMIT/OFFSET: the page count comes from a COUNT
    over the same WHERE clause.
    """
    return 1 if taxonomy.text_matches(text, needle) else 0


def db_connect() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_FILE, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.create_function("kwmatch", 2, _kwmatch, deterministic=True)
    return connection


_ORIGINALS: dict[str, Any] = {"loaded_at": 0.0, "map": {}}
ORIGINALS_TTL_SECONDS = 300


def original_links() -> dict[str, str]:
    """Cached {Google News link: publisher url} for the pages that read the feed.

    The resolution itself happens outside the collector (publish job and the repair tool);
    here it is only read, at most once every five minutes, so a reader request never waits
    on Google. A read failure keeps the previous map rather than dropping every link back
    to the aggregator.
    """
    if time.monotonic() - _ORIGINALS["loaded_at"] < ORIGINALS_TTL_SECONDS:
        return _ORIGINALS["map"]
    try:
        with db_connect() as connection:
            fresh = google_news.load(connection)
    except sqlite3.Error:
        return _ORIGINALS["map"]
    _ORIGINALS["loaded_at"] = time.monotonic()
    _ORIGINALS["map"] = fresh
    return fresh


def init_db() -> None:
    with DB_LOCK, closing(db_connect()) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS articles ("
            "link TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT, source TEXT, source_type TEXT, "
            "region TEXT, category TEXT, categories TEXT, asset TEXT, priority INTEGER, "
            "published_at TEXT NOT NULL, collected_at TEXT)"
        )
        # A database created before multi-label matching has no `categories` column. Add it and
        # leave the old rows blank rather than guessing at them: split_categories() falls back to
        # `category`, and tools/retag_categories.py recomputes the archive from the stored text.
        columns = {row[1] for row in connection.execute("PRAGMA table_info(articles)")}
        if "categories" not in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN categories TEXT")
        # The publisher's own name from the feed, for the rows whose Google News link has been
        # resolved. A database written before this column existed keeps NULL for every old row:
        # the page then falls back to the hostname of the resolved link, which needs no backfill.
        if "original_source" not in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN original_source TEXT")
        if "title_ko" not in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN title_ko TEXT")
        if "summary_ko" not in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN summary_ko TEXT")
        # The publisher's own representative image (og:image), fetched after insert. Rows
        # collected before this column existed keep NULL: the page falls back to the
        # per-category image, which needs no backfill.
        if "image_url" not in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN image_url TEXT")
        # A video URL is optional; old rows remain NULL and are filled by the same
        # best-effort media pass as article images. The reader checks for this column.
        if "video_url" not in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN video_url TEXT")
        if "media_checked_at" not in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN media_checked_at TEXT")
        # RSS feeds can include full article text and lead images when publishers
        # block direct article-page requests. Store these fields on the shared row.
        if "full_text" not in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN full_text TEXT")
        # No index on `categories`: the filter is a contains-match, which no index can serve.
        for column in ("published_at", "region", "category", "source", "priority"):
            connection.execute(f"CREATE INDEX IF NOT EXISTS idx_articles_{column} ON articles({column})")
        # Hiding is a filter on every read path, not a delete: the row stays, so the same story
        # cannot come back through a different filter, and a wrong call can be undone. The link is
        # the key because that is what the collector and the reader both treat as the story.
        connection.execute(
            "CREATE TABLE IF NOT EXISTS hidden_links ("
            "link TEXT PRIMARY KEY, title TEXT, hidden_at TEXT)"
        )
        # What the operator has picked out. Separate from priority and the star rating on purpose:
        # those are computed from the text, this is a judgement, and a reader is meant to see the
        # difference. The sort order never consults it either - a quiet hour must not look like a
        # feed that stopped moving.
        connection.execute(
            "CREATE TABLE IF NOT EXISTS picked_links ("
            "link TEXT PRIMARY KEY, note TEXT, picked_at TEXT)"
        )
        # Operator settings that have to survive a restart. The collector holds the refresh interval
        # in memory and an update restarts it, so a change made from /admin used to be forgotten the
        # next time the service came up - the operator had to notice and set it again.
        connection.execute(
            "CREATE TABLE IF NOT EXISTS settings ("
            "name TEXT PRIMARY KEY, value TEXT, changed_at TEXT)"
        )
        # A pattern that keeps a story off the pages. Kept apart from hidden_links because the
        # reason is different: hiding is one judgement about one story, a rule is a judgement that
        # keeps being applied. The stories a rule catches are recorded in filter_hits, so turning
        # the rule off gives all of them back - filtering never becomes a silent delete.
        connection.execute(
            "CREATE TABLE IF NOT EXISTS filter_rules ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, pattern TEXT NOT NULL UNIQUE, kind TEXT,"
            "origin TEXT, enabled INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0,"
            "created_at TEXT, last_hit_at TEXT)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS filter_hits ("
            "link TEXT PRIMARY KEY, rule_id INTEGER, matched_at TEXT)"
        )
        # A story a rule caught that the operator chose to keep. Without this the only way to be
        # right about a false positive would be to give up the rule, and a rule that is mostly
        # right is worth more than one that catches nothing.
        connection.execute(
            "CREATE TABLE IF NOT EXISTS filter_keeps ("
            "link TEXT PRIMARY KEY, kept_at TEXT)"
        )
        connection.commit()


def insert_articles(articles: list[dict[str, Any]]) -> int:
    rows = [
        (
            article.get("link", ""), article.get("title", ""), article.get("summary", ""),
            article.get("source", ""), article.get("source_type", ""), article.get("region", GLOBAL_REGION),
            article.get("category", GENERIC_CATEGORY), taxonomy.join_categories(
                article.get("categories") or [article.get("category", GENERIC_CATEGORY)]),
            article.get("asset", ""), int(article.get("priority", 3)),
            article.get("published_at", ""), article.get("collected_at", ""),
            article.get("original_source", ""),
            article.get("image_url", ""), article.get("full_text", ""),
        )
        for article in articles
        if article.get("link") and article.get("published_at")
    ]
    if not rows:
        return 0
    with DB_LOCK, db_connect() as connection:
        before = connection.total_changes
        connection.executemany(
            "INSERT OR IGNORE INTO articles (link, title, summary, source, source_type, region, category, categories, asset, priority, published_at, collected_at, original_source, image_url, full_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        inserted = connection.total_changes - before
        # A row collected before this column existed - or one whose feed had not published a
        # publisher name yet - carries a blank name, and INSERT OR IGNORE would leave it blank for
        # good. The name therefore moves one way only: from empty to filled, and only for the row's
        # own link. Everything else about the row is left alone, and `source` is never part of this
        # update - it is the query identity the source filter, the source pills and the push history
        # address a story by, so a publisher name must not be able to rewrite it.
        backfills = [
            (str(article.get("original_source") or "").strip(), str(article.get("link") or ""))
            for article in articles
            if str(article.get("original_source") or "").strip() and article.get("link")
        ]
        if backfills:
            connection.executemany(
                "UPDATE articles SET original_source = ? "
                "WHERE link = ? AND (original_source IS NULL OR TRIM(original_source) = '')",
                backfills,
            )
            filled = connection.total_changes - before - inserted
            if filled:
                logging.info("publisher names backfilled: %d", filled)
        # The rules are asked about the stories in the same breath as the insert, so a filtered
        # story is registered and skipped in one transaction and cannot show up in between.
        _record_filter_hits(connection, rows)
        return inserted


def backfill_feed_metadata(articles: list[dict[str, Any]]) -> int:
    """Fill empty image/body fields from RSS for previously stored stories."""
    metadata: dict[str, tuple[str, str]] = {}
    for article in articles:
        link = str(article.get("link") or "").strip()
        if not link:
            continue
        image_url = _absolute_media_url(article.get("image_url", ""), link)
        body = str(article.get("full_text") or "").strip()
        previous = metadata.get(link, ("", ""))
        metadata[link] = (image_url or previous[0], body if len(body) > len(previous[1]) else previous[1])
    rows = [(image_url, body, link, image_url, body)
            for link, (image_url, body) in metadata.items() if image_url or body]
    if not rows:
        return 0
    hidden = hidden_sources()
    with DB_LOCK, db_connect() as connection:
        before = connection.total_changes
        visibility = (
            "link=? AND link NOT IN (SELECT link FROM hidden_links) "
            "AND link NOT IN (SELECT h.link FROM filter_hits h JOIN filter_rules r ON r.id=h.rule_id "
            "WHERE r.enabled=1 AND h.link NOT IN (SELECT link FROM filter_keeps))"
        )
        if hidden:
            visibility += " AND source NOT IN (" + ",".join("?" for _ in hidden) + ")"
        for image_url, body, link, has_image, has_body in rows:
            connection.execute(
                "UPDATE articles SET "
                "image_url = CASE WHEN TRIM(COALESCE(image_url,''))='' THEN NULLIF(?, '') ELSE image_url END, "
                "full_text = CASE WHEN TRIM(COALESCE(full_text,''))='' THEN NULLIF(?, '') ELSE full_text END "
                "WHERE " + visibility + " AND ((TRIM(COALESCE(image_url,''))='' AND ?<>'') "
                "OR (TRIM(COALESCE(full_text,''))='' AND ?<>''))",
                (image_url, body, link, *hidden, has_image, has_body),
            )
        connection.commit()
        return connection.total_changes - before


class _ArticleMediaParser(HTMLParser):
    """Read only simple publisher media hints; never execute or preserve markup."""

    IMAGE_KEYS = ("og:image:secure_url", "og:image", "twitter:image", "twitter:image:src")
    VIDEO_KEYS = ("og:video:secure_url", "og:video:url", "og:video", "twitter:player", "twitter:player:stream")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.images: dict[str, str] = {}
        self.inline_images: list[str] = []
        self.link_images: list[str] = []
        self.videos: dict[str, str] = {}
        self.video_sources: list[str] = []
        self.video_posters: list[str] = []
        self.in_video = False

    def handle_starttag(self, tag, attrs):
        values = {key.lower(): value or "" for key, value in attrs}
        if tag == "meta":
            key = (values.get("property") or values.get("name") or "").lower()
            content = values.get("content", "").strip()
            if key in self.IMAGE_KEYS and content:
                self.images.setdefault(key, content)
            if key in self.VIDEO_KEYS and content:
                self.videos.setdefault(key, content)
        elif tag == "link" and "image_src" in values.get("rel", "").lower() and values.get("href"):
            self.link_images.append(values["href"])
        elif tag == "img":
            srcset = values.get("data-lazy-srcset") or values.get("srcset") or ""
            candidates = []
            for item in srcset.split(","):
                bits = item.strip().rsplit(None, 1)
                if not bits or not bits[0]:
                    continue
                width = 0
                if len(bits) == 2:
                    match = re.fullmatch(r"(\d+)w", bits[1])
                    if match:
                        width = int(match.group(1))
                candidates.append((width, bits[0]))
            self.inline_images.extend(url for _width, url in sorted(candidates, reverse=True))
            for key in ("data-orig-file", "data-lazy-src", "data-src", "data-original", "src"):
                if values.get(key):
                    self.inline_images.append(values[key])
        elif tag == "video":
            self.in_video = True
            if values.get("poster"):
                self.video_posters.append(values["poster"])
            if values.get("src"):
                self.video_sources.append(values["src"])
        elif tag == "source" and self.in_video and values.get("src"):
            self.video_sources.append(values["src"])
        elif tag == "iframe" and values.get("src"):
            self.video_sources.append(values["src"])

    def handle_endtag(self, tag):
        if tag == "video":
            self.in_video = False


def _absolute_media_url(value: str, base_url: str) -> str:
    value = html.unescape(str(value or "")).strip()
    if not value:
        return ""
    candidate = urllib.parse.urljoin(base_url, value)
    try:
        parsed = urllib.parse.urlsplit(candidate)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password
                or any(ord(char) < 33 for char in candidate)):
            return ""
        if parsed.scheme == "http":
            parsed = parsed._replace(scheme="https")
            candidate = urllib.parse.urlunsplit(parsed)
        # MGR Online RSS emits mpics-cdn.mgronline.com (HTTP 404); their live
        # og:image host serves the exact same asset path on mpics2.mgronline.com.
        if parsed.hostname and parsed.hostname.lower() == "mpics-cdn.mgronline.com":
            candidate = urllib.parse.urlunsplit(parsed._replace(netloc="mpics2.mgronline.com"))
    except (TypeError, ValueError):
        return ""
    return candidate


def parse_article_media(markup: str, base_url: str) -> dict[str, str]:
    """Extract a still image and one video source from bounded publisher HTML."""
    parser = _ArticleMediaParser()
    parser.feed(markup or "")
    parser.close()
    image_candidates = list(parser.video_posters)
    image_candidates.extend(parser.images.get(key, "") for key in parser.IMAGE_KEYS)
    image_candidates.extend(parser.link_images)
    image_candidates.extend(parser.inline_images)
    video_candidates = [parser.videos.get(key, "") for key in parser.VIDEO_KEYS]
    video_candidates.extend(parser.video_sources)

    def first_valid(candidates):
        for value in candidates:
            resolved = _absolute_media_url(value, base_url)
            if resolved:
                return resolved
        return ""

    def supported_video(value):
        resolved = _absolute_media_url(value, base_url)
        if not resolved:
            return ""
        parsed = urllib.parse.urlsplit(resolved)
        if parsed.scheme != "https":
            return ""
        host = (parsed.hostname or "").lower().rstrip(".")
        suffix = os.path.splitext(parsed.path.lower())[1]
        if suffix in {".mp4", ".m4v", ".webm", ".ogv", ".ogg"}:
            return resolved
        parts = [part for part in parsed.path.split("/") if part]
        video_id = ""
        if host == "youtu.be" and parts:
            video_id = parts[0]
        elif host in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtube-nocookie.com", "www.youtube-nocookie.com"}:
            if parts and parts[0] == "watch":
                video_id = urllib.parse.parse_qs(parsed.query).get("v", [""])[0]
            elif len(parts) > 1 and parts[0] in {"embed", "v", "shorts", "live"}:
                video_id = parts[1]
        if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtube-nocookie.com", "www.youtube-nocookie.com", "youtu.be"}:
            return resolved if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) else ""
        if host in {"vimeo.com", "www.vimeo.com", "player.vimeo.com"} and parts and parts[-1].isdigit():
            return resolved
        return ""

    video_url = ""
    for candidate in video_candidates:
        video_url = supported_video(candidate)
        if video_url:
            break
    return {
        "image_url": first_valid(image_candidates),
        "video_url": video_url,
    }


def fetch_article_media(url: str, timeout: int = 5) -> dict[str, Any]:
    """Best-effort parse of a publisher page, bounded to 256 KiB and one request."""
    try:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password):
            return {"image_url": "", "video_url": "", "checked": False}
        request = urllib.request.Request(url, headers={
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "th-TH,th;q=0.9,en-US;q=0.8,en;q=0.7",
        })
        with urllib.request.urlopen(request, timeout=timeout) as response:
            markup = response.read(262144).decode("utf-8", errors="ignore")
    except Exception:
        return {"image_url": "", "video_url": "", "checked": False}
    media = parse_article_media(markup, response.url)
    return {**media, "checked": True}


# Matches <meta property="og:image" content="..."> and the name= variant some
# publishers emit. The first plausible absolute http(s) URL wins.
_OG_IMAGE_RE = re.compile(
    r'<meta\s[^>]*?(?:property|name)\s*=\s*["\']og:image["\'][^>]*?content\s*=\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_OG_IMAGE_REV = re.compile(
    r'<meta\s[^>]*?content\s*=\s*["\']([^"\']+)["\'][^>]*?(?:property|name)\s*=\s*["\']og:image["\']',
    re.IGNORECASE,
)


def fetch_og_image(url: str, timeout: int = 5) -> str:
    """The publisher's representative image for one article URL.

    Best-effort by design: any failure (network, parse, no tag) returns "" and the
    caller falls back to the per-category image. Only the document head is read -
    the regexes run on the first 64 KB, so a huge page cannot stall the cycle.
    """
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            head = response.read(65536).decode("utf-8", errors="ignore")
    except Exception:
        return ""
    for pattern in (_OG_IMAGE_RE, _OG_IMAGE_REV):
        match = pattern.search(head)
        if match:
            candidate = html.unescape(match.group(1)).strip()
            if candidate.startswith(("http://", "https://")):
                return candidate
            if candidate.startswith("//"):
                return "https:" + candidate
    return ""


def backfill_article_media(limit: int = 10) -> int:
    """Best-effort fill of the publisher poster and playable video metadata.

    Runs after collection, never downloads the video itself, and inspects at most
    a bounded HTML prefix per article. A successful check with no video is marked
    complete; failed requests can be retried after a day.
    """
    try:
        cached = original_links()
    except Exception:
        cached = {}
    retry_before = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat()
    with DB_LOCK, db_connect() as connection:
        rows = connection.execute(
            "SELECT link FROM articles WHERE media_checked_at IS NULL OR media_checked_at < ? "
            "ORDER BY CASE WHEN TRIM(COALESCE(image_url,''))='' THEN 0 ELSE 1 END, "
            "collected_at DESC, published_at DESC LIMIT ?",
            (retry_before, max(1, int(limit))),
        ).fetchall()
    targets = []
    for (link,) in rows:
        link = str(link or "")
        if not link:
            continue
        resolved = ""
        try:
            resolved = google_news.original_for(link, cached) or ""
        except Exception:
            resolved = ""
        targets.append((link, resolved if resolved and resolved != link else link))
    if not targets:
        return 0

    def fetch_one(item: tuple[str, str]) -> tuple[str, dict[str, Any]]:
        link, url = item
        media = fetch_article_media(url)
        if url != link and (not media.get("image_url") or not media.get("checked")):
            fallback = fetch_article_media(link)
            media = {
                "image_url": media.get("image_url") or fallback.get("image_url", ""),
                "video_url": media.get("video_url") or fallback.get("video_url", ""),
                "checked": bool(media.get("checked") or fallback.get("checked")),
            }
        return link, media

    found: list[tuple[str, dict[str, str]]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        found.extend(pool.map(fetch_one, targets))
    checked_at = datetime.now(timezone.utc).isoformat()
    with DB_LOCK, db_connect() as connection:
        before = connection.total_changes
        for link, media in found:
            if media.get("checked"):
                if media.get("image_url"):
                    connection.execute(
                        "UPDATE articles SET image_url = ? WHERE link = ? AND TRIM(COALESCE(image_url,'')) = ''",
                        (media["image_url"], link),
                    )
                connection.execute(
                    "UPDATE articles SET video_url = ?, media_checked_at = ? WHERE link = ?",
                    (media.get("video_url", ""), checked_at, link),
                )
            else:
                connection.execute(
                    "UPDATE articles SET media_checked_at = ? WHERE link = ?",
                    (checked_at, link),
                )
        return connection.total_changes - before


def backfill_article_images(limit: int = 10) -> int:
    """Compatibility wrapper for callers that used the former image-only pass."""
    return backfill_article_media(limit)


def prune_archive(days: int = ARCHIVE_DAYS) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with DB_LOCK, db_connect() as connection:
        before = connection.total_changes
        connection.execute("DELETE FROM articles WHERE published_at < ?", (cutoff,))
        return connection.total_changes - before


def existing_links(hours: int = RETENTION_HOURS) -> set[str]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with DB_LOCK, db_connect() as connection:
        return {row[0] for row in connection.execute("SELECT link FROM articles WHERE published_at >= ?", (cutoff,))}


def archive_stats() -> dict[str, Any]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=RETENTION_HOURS)).isoformat()
    with DB_LOCK, db_connect() as connection:
        total = connection.execute("SELECT COUNT(*) FROM articles").fetchone()[0] or 0
        recent = connection.execute("SELECT COUNT(*) FROM articles WHERE published_at >= ?", (cutoff,)).fetchone()[0] or 0
        oldest = connection.execute("SELECT MIN(published_at) FROM articles").fetchone()[0]
        # Stored and hidden are two different numbers on purpose: the operator's archive count is
        # what the database holds, and the hidden count is what readers are not being shown.
        hidden = connection.execute("SELECT COUNT(*) FROM hidden_links").fetchone()[0] or 0
        translated = connection.execute("SELECT COUNT(*) FROM articles WHERE title_ko IS NOT NULL").fetchone()[0] or 0
    return {"archived_total": int(total), "window_total": int(recent), "oldest_published_at": oldest,
            "archive_days": ARCHIVE_DAYS, "hidden_total": int(hidden),
            "translation": {"translated": int(translated), "total": int(total)}}


USAGE_SNAPSHOT = Path("/opt/model-usage-dashboard/usage_snapshot.json")


def _fmt_tok(n: float) -> str:
    if n >= 1_000_000_000:
        return "%.1fB tok" % (n / 1_000_000_000)
    if n >= 1_000_000:
        return "%.1fM tok" % (n / 1_000_000)
    if n >= 1_000:
        return "%.1fK tok" % (n / 1_000)
    return "%d tok" % int(n)


def model_usage_summary() -> dict[str, Any]:
    """Compact summary of /opt/model-usage-dashboard/usage_snapshot.json for the admin page.

    Returns provider -> headline string. Missing/unreadable snapshot yields an error note.
    """
    try:
        data = json.loads(USAGE_SNAPSHOT.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"error": "스냅샷을 읽지 못했습니다: %s" % str(exc)[:80]}
    out: dict[str, Any] = {"collected_at": data.get("collected_at", "")}
    # Hermes: total tokens across all time
    h = data.get("hermes", {})
    if h.get("status") == "ok":
        t = h.get("total", {})
        n = (t.get("input_tokens", 0) or 0) + (t.get("output_tokens", 0) or 0) + (t.get("cached_input_tokens", 0) or 0)
        out["hermes"] = _fmt_tok(n)
    else:
        out["hermes"] = "미제공"
    # Codex: plan usage (may be unconnected on this host)
    c = data.get("codex", {})
    out["codex"] = "연결 안됨" if c.get("status") != "ok" else _fmt_tok(c.get("total_tokens", 0))
    # LongCat: total calls/tokens
    lc = data.get("longcat", {})
    if lc.get("status") == "ok":
        t = lc.get("totals", {})
        n = (t.get("input_tokens", 0) or 0) + (t.get("output_tokens", 0) or 0)
        out["longcat"] = _fmt_tok(n)
    else:
        out["longcat"] = "미제공"
    # OpenAI API: key validity (usage needs admin key)
    o = data.get("openai", {})
    out["openai"] = "키 유효" if o.get("key_valid") else "미제공"
    # OpenRouter: remaining credits
    orr = data.get("openrouter", {})
    if orr.get("status") == "ok":
        out["openrouter"] = "$%.2f 남음" % (orr.get("credits_remaining_usd", 0) or 0)
    else:
        out["openrouter"] = "미제공"
    return out


def picked_links(limit: int = 500) -> list[dict[str, Any]]:
    """Everything the operator has picked, newest first, with the headline from the archive."""
    with DB_LOCK, db_connect() as connection:
        rows = connection.execute(
            "SELECT p.link, COALESCE(NULLIF(a.title, ''), ''), a.source, a.published_at, p.note, p.picked_at "
            "FROM picked_links p LEFT JOIN articles a ON a.link = p.link "
            "ORDER BY p.picked_at DESC LIMIT ?", (int(limit),)).fetchall()
    return [{"link": row[0], "title": row[1] or "", "source": row[2] or "", "published_at": row[3] or "",
             "note": row[4] or "", "picked_at": row[5] or ""} for row in rows]


def pick_map() -> dict[str, str]:
    """The picks as {link: note}, for marking rows on their way out.

    A map rather than a join: the picks are a few dozen rows and the article query is the hot path,
    so the marking costs one small read instead of another clause on every page of the feed.
    """
    with DB_LOCK, db_connect() as connection:
        return {row[0]: (row[1] or "") for row in connection.execute("SELECT link, note FROM picked_links")}


def pick_link(link: str, note: str = "") -> int:
    when = datetime.now(timezone.utc).isoformat()
    with DB_LOCK, db_connect() as connection:
        connection.execute(
            "INSERT INTO picked_links (link, note, picked_at) VALUES (?, ?, ?) "
            "ON CONFLICT(link) DO UPDATE SET note = excluded.note, picked_at = excluded.picked_at",
            (link, note, when))
        return connection.execute("SELECT COUNT(*) FROM picked_links").fetchone()[0] or 0


def unpick_link(link: str) -> int:
    with DB_LOCK, db_connect() as connection:
        connection.execute("DELETE FROM picked_links WHERE link = ?", (link,))
        return connection.execute("SELECT COUNT(*) FROM picked_links").fetchone()[0] or 0


def setting_get(name: str) -> str | None:
    """A stored operator setting, or None when it has never been set."""
    with DB_LOCK, db_connect() as connection:
        row = connection.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
    return None if row is None else row[0]


def setting_set(name: str, value: str) -> None:
    when = datetime.now(timezone.utc).isoformat()
    with DB_LOCK, db_connect() as connection:
        connection.execute(
            "INSERT INTO settings (name, value, changed_at) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET value = excluded.value, changed_at = excluded.changed_at",
            (name, str(value), when))
    logging.info("setting %s = %s", name, value)


HIDDEN_SOURCES = "hidden_sources"


def hidden_sources() -> list[str]:
    """The sources the operator has switched off, as stored.

    Kept in the settings table rather than one of its own: it is a single list, it changes only when
    a person changes it, and the row that records when it changed is already there.
    """
    raw = setting_get(HIDDEN_SOURCES)
    try:
        values = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(values, list):
        return []
    return sorted({str(value).strip() for value in values if str(value).strip()})


def set_source_hidden(source: str, hidden: bool) -> list[str]:
    """Switch one source off or back on, and answer with the whole list as it now stands."""
    name = str(source or "").strip()
    current = hidden_sources()
    if not name:
        return current
    if hidden and name not in current:
        current.append(name)
    elif not hidden and name in current:
        current.remove(name)
    setting_set(HIDDEN_SOURCES, json.dumps(sorted(current), ensure_ascii=False))
    return sorted(current)

def _looks_like_link(value: str) -> bool:
    """Whether a string can be the key of a stored story.

    The link is the primary key on both tables, so this keeps a typo or a stray string from
    becoming a permanent hidden entry that nothing matches - and the same guard runs before an
    unhide, so a wrong call cannot silently do nothing.
    """
    if not value.startswith(("http://", "https://")) or len(value) > 2000:
        return False
    # A scheme with nothing behind it, or nothing that could be a host, is not a link.
    return len(value.split("://", 1)[1]) >= 4


def hide_link(link: str, title: str = "") -> int:
    """Stop showing one story. The row stays; every read path skips it."""
    when = datetime.now(timezone.utc).isoformat()
    with DB_LOCK, db_connect() as connection:
        connection.execute(
            "INSERT INTO hidden_links (link, title, hidden_at) VALUES (?, ?, ?) "
            "ON CONFLICT(link) DO UPDATE SET title = excluded.title, hidden_at = excluded.hidden_at",
            (link, title, when))
        return connection.execute("SELECT COUNT(*) FROM hidden_links").fetchone()[0] or 0


def unhide_link(link: str) -> int:
    with DB_LOCK, db_connect() as connection:
        connection.execute("DELETE FROM hidden_links WHERE link = ?", (link,))
        return connection.execute("SELECT COUNT(*) FROM hidden_links").fetchone()[0] or 0


def hidden_links(limit: int = 200) -> list[dict[str, Any]]:
    """What is hidden, newest first, with the title from the article row when it is still there.

    The archived row is kept, so a hidden story is usually still joinable back to its headline -
    which is what makes the restore list readable instead of a list of URLs.
    """
    with DB_LOCK, db_connect() as connection:
        rows = connection.execute(
            "SELECT h.link, COALESCE(NULLIF(h.title, ''), a.title, ''), a.source, a.published_at, h.hidden_at "
            "FROM hidden_links h LEFT JOIN articles a ON a.link = h.link "
            "ORDER BY h.hidden_at DESC LIMIT ?", (int(limit),)).fetchall()
    return [{"link": row[0], "title": row[1] or "", "source": row[2] or "", "published_at": row[3] or "",
             "hidden_at": row[4] or ""} for row in rows]


# ── 거르는 규칙 ─────────────────────────────────────────────────────────
# The operator hides stories one at a time and the same shapes keep coming back: a digest that is
# posted every hour, an ad for a casino, a wire that reposts its sports desk. A rule is that shape,
# written down once. Stories a rule catches are registered as usual and then skipped on every read
# path, so the only thing a rule changes is what a reader sees - and every catch is listed, so a
# wrong rule is visible instead of quietly eating the feed.

def _rule_regex(pattern: str) -> "re.Pattern[str]":
    """One rule as a regular expression. A Latin word has to start a word.

    'casino' must not fire inside 'fascinating', or the rule cannot be turned on. Korean has no word
    boundary to use - particles attach to the noun ("에어드롭이", "에어드롭은") - so it is matched as
    a plain substring.
    """
    text = (pattern or "").strip().lower()
    if re.match(r"^[0-9a-z]", text):
        return re.compile(r"(?<![0-9a-z])" + re.escape(text))
    return re.compile(re.escape(text))


def filter_rules(enabled_only: bool = False) -> list[dict[str, Any]]:
    """The rules. Switched-on first, then the ones that have caught the most."""
    sql = ("SELECT id, pattern, kind, origin, enabled, hits, created_at, last_hit_at FROM filter_rules")
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY enabled DESC, hits DESC, id DESC"
    with DB_LOCK, db_connect() as connection:
        rows = connection.execute(sql).fetchall()
    return [{"id": row[0], "pattern": row[1] or "", "kind": row[2] or "phrase", "origin": row[3] or "operator",
             "enabled": bool(row[4]), "hits": int(row[5] or 0), "created_at": row[6] or "",
             "last_hit_at": row[7] or ""} for row in rows]


def _record_filter_hits(connection: sqlite3.Connection, rows: list[tuple]) -> int:
    """Try the switched-on rules against the rows and record what they catch.

    Called with the rows handed to the insert, so the check happens where registration happens and
    the counting is idempotent: a story the collector sees again is already recorded and is not
    counted twice. One rule per story - the panel reads as "this rule caught this", which is what
    makes a rule judgeable.
    """
    rules = connection.execute("SELECT id, pattern FROM filter_rules WHERE enabled = 1").fetchall()
    if not rules:
        return 0
    matchers = [(row[0], _rule_regex(row[1])) for row in rules]
    when = datetime.now(timezone.utc).isoformat()
    added = 0
    for row in rows:
        link, title, summary = row[0], row[1] or "", row[2] or ""
        if not link:
            continue
        blob = (title + " " + summary).lower()
        for rule_id, rx in matchers:
            if not rx.search(blob):
                continue
            cursor = connection.execute(
                "INSERT OR IGNORE INTO filter_hits (link, rule_id, matched_at) VALUES (?, ?, ?)",
                (link, rule_id, when))
            if cursor.rowcount:
                connection.execute(
                    "UPDATE filter_rules SET hits = hits + 1, last_hit_at = ? WHERE id = ?", (when, rule_id))
                added += 1
            break
    return added


def rescan_filters() -> int:
    """Run the switched-on rules over the window the pages show.

    Turning a rule on has to act on what is already there, or the first day of a filter looks like
    nothing happened. The scan covers the retention window, which is exactly what a reader can see.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=RETENTION_HOURS)).isoformat()
    with DB_LOCK, db_connect() as connection:
        enabled = [row[0] for row in connection.execute("SELECT id FROM filter_rules WHERE enabled = 1")]
        if not enabled:
            connection.execute("DELETE FROM filter_hits WHERE rule_id IN (SELECT id FROM filter_rules)")
            return 0
        connection.execute("DELETE FROM filter_hits WHERE rule_id IN (SELECT id FROM filter_rules WHERE enabled = 0)")
        rows = connection.execute("SELECT link, title, summary FROM articles WHERE published_at >= ?",
                                  (cutoff,)).fetchall()
        connection.execute("DELETE FROM filter_hits")
        return _record_filter_hits(connection, [tuple(r) for r in rows])


def add_filter_rule(pattern: str, kind: str = "phrase", origin: str = "operator",
                    enabled: bool = False) -> dict[str, Any]:
    """Add one rule. A pattern that is already there is left as it is."""
    text = (pattern or "").strip().lower()[:200]
    if not text:
        raise ValueError("empty pattern")
    when = datetime.now(timezone.utc).isoformat()
    with DB_LOCK, db_connect() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO filter_rules (pattern, kind, origin, enabled, hits, created_at) "
            "VALUES (?, ?, ?, ?, 0, ?)", (text, kind or "phrase", origin or "operator", 1 if enabled else 0, when))
        row = connection.execute("SELECT id, enabled FROM filter_rules WHERE pattern = ?", (text,)).fetchone()
    if row and row[1]:
        rescan_filters()
    return {"id": row[0], "pattern": text, "enabled": bool(row[1])}


def set_filter_rule(rule_id: int, enabled: "bool | None" = None, pattern: "str | None" = None) -> dict[str, Any]:
    """Switch a rule on or off, or reword it. Either way the catches are recomputed.

    A rule that is switched off gives its stories back - that is the whole point of recording them.
    """
    with DB_LOCK, db_connect() as connection:
        if pattern is not None:
            text = (pattern or "").strip().lower()[:200]
            if not text:
                raise ValueError("empty pattern")
            connection.execute("UPDATE filter_rules SET pattern = ? WHERE id = ?", (text, int(rule_id)))
        if enabled is not None:
            connection.execute("UPDATE filter_rules SET enabled = ? WHERE id = ?",
                               (1 if enabled else 0, int(rule_id)))
        row = connection.execute("SELECT id, pattern, enabled FROM filter_rules WHERE id = ?",
                                 (int(rule_id),)).fetchone()
    if row is None:
        raise ValueError("no such rule")
    if row[2]:
        rescan_filters()
    else:
        with DB_LOCK, db_connect() as connection:
            connection.execute("DELETE FROM filter_hits WHERE rule_id = ?", (int(rule_id),))
    return {"id": row[0], "pattern": row[1], "enabled": bool(row[2])}


def delete_filter_rule(rule_id: int) -> int:
    """Remove a rule. Its catches come back with it."""
    with DB_LOCK, db_connect() as connection:
        connection.execute("DELETE FROM filter_hits WHERE rule_id = ?", (int(rule_id),))
        connection.execute("DELETE FROM filter_rules WHERE id = ?", (int(rule_id),))
        return connection.execute("SELECT COUNT(*) FROM filter_rules").fetchone()[0] or 0


def keep_caught(link: str, keep: bool = True) -> int:
    """Keep one story a rule caught. The rule stays; this story does not go through it."""
    with DB_LOCK, db_connect() as connection:
        if keep:
            connection.execute(
                "INSERT INTO filter_keeps (link, kept_at) VALUES (?, ?) "
                "ON CONFLICT(link) DO UPDATE SET kept_at = excluded.kept_at",
                (link, datetime.now(timezone.utc).isoformat()))
        else:
            connection.execute("DELETE FROM filter_keeps WHERE link = ?", (link,))
        return connection.execute("SELECT COUNT(*) FROM filter_keeps").fetchone()[0] or 0


def caught_links(limit: int = 80) -> list[dict[str, Any]]:
    """What the rules caught, newest first, with the rule that caught it - the review list."""
    with DB_LOCK, db_connect() as connection:
        rows = connection.execute(
            "SELECT h.link, COALESCE(NULLIF(a.title, ''), ''), a.source, a.published_at, "
            "       r.pattern, r.id, h.matched_at "
            "FROM filter_hits h JOIN filter_rules r ON r.id = h.rule_id "
            "LEFT JOIN articles a ON a.link = h.link "
            "WHERE h.link NOT IN (SELECT link FROM filter_keeps) "
            "ORDER BY h.matched_at DESC LIMIT ?", (int(limit),)).fetchall()
        kept = connection.execute("SELECT COUNT(*) FROM filter_keeps").fetchone()[0] or 0
    return [{"link": row[0], "title": row[1] or "", "source": row[2] or "", "published_at": row[3] or "",
             "pattern": row[4] or "", "rule_id": row[5], "matched_at": row[6] or "", "kept_total": kept}
            for row in rows]


def learn_filter_rules(limit: int = 8) -> list[dict[str, Any]]:
    """Propose rules from the stories the operator has hidden by hand.

    The proposals arrive switched off, with what each would catch, because the decision to filter a
    whole shape of story is the operator's and a rule that is on by default is one that is never
    read.
    """
    with DB_LOCK, db_connect() as connection:
        hidden_titles = [row[0] or "" for row in connection.execute(
            "SELECT COALESCE(NULLIF(h.title, ''), a.title, '') FROM hidden_links h "
            "LEFT JOIN articles a ON a.link = h.link")]
        kept_texts = [(row[0] or "") + " " + (row[1] or "") for row in connection.execute(
            "SELECT title, summary FROM articles WHERE link NOT IN (SELECT link FROM hidden_links)")]
        existing = [(_rule_regex(row[0]), row[0]) for row in
                    connection.execute("SELECT pattern FROM filter_rules")]
    proposals = filter_learn.derive(hidden_titles, kept_texts, exclude={p for _, p in existing}, limit=limit)

    def covered(title: str) -> bool:
        return any(rx.search(title.lower()) for rx, _ in existing)

    # A proposal that says what a rule already says is not worth the operator's attention: pressing
    # learn twice must not keep growing the list with weaker wordings of the same shape. The check
    # runs as each one is added, so a phrase and the words inside it cannot both arrive.
    added = []
    for proposal in proposals:
        rx = _rule_regex(proposal["pattern"])
        if not any(rx.search(title.lower()) and not covered(title) for title in hidden_titles):
            continue
        added.append(add_filter_rule(proposal["pattern"], kind=proposal.get("kind", "phrase"), origin="learned"))
        existing.append((rx, proposal["pattern"]))
    return added


def _as_list(value: Any) -> list[str]:
    """One value or several, always as a list of non-empty strings.

    The API takes a repeated parameter for the axes that AND (`q`, `category`) and for the one that
    ORs (`source`): a query string can carry one value or many, so both shapes land here.
    """
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value or "").strip()
    return [text] if text else []


def query_articles(hours: int = RETENTION_HOURS, region: str = "", category: Any = "", source: Any = "",
                   source_type: str = "", minimum_priority: int = 0, text: Any = "",
                   picked_only: bool = False,
                   limit: int = DEFAULT_LIMIT, offset: int = 0, lang: str = "",
                   require_korean_translation: bool = False) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
    """Articles in the window, with every selected condition applied.

    `category` and `text` accept one value or a list, and a list means ALL of them: that is what a
    reader means by selecting several things. `source` accepts a list too but matches ANY of them,
    because a row has exactly one source and requiring two would always return nothing.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max(1, min(int(hours), 24 * ARCHIVE_DAYS)))).isoformat()
    where = ["published_at >= ?"]
    params: list[Any] = [cutoff]
    # Korean public article links resolve in the Thai newsroom, which only exposes complete
    # Korean records. Keep untranslated rows out of the public Korean feed so their titles never
    # point to a detail page that cannot exist yet. Admins keep the full queue for monitoring.
    if require_korean_translation:
        where.append("TRIM(COALESCE(title_ko, '')) <> ''")
        where.append("(TRIM(COALESCE(summary, '')) = '' OR TRIM(COALESCE(summary_ko, '')) <> '')")
    # A hidden story is skipped on every read path, with no opt-out: the operator's own filters must
    # not be able to bring back the row that was hidden, or hiding would only work on the screen it
    # was done from. The restore path reads hidden_links directly instead.
    where.append("link NOT IN (SELECT link FROM hidden_links)")
    # A story a rule caught is skipped on every read path, exactly like a hidden one, and a story
    # the operator chose to keep is not skipped even though a rule caught it. The rule is joined
    # in rather than trusted: a rule that was switched off must not keep stories off the page
    # because a row was left behind somewhere.
    where.append("link NOT IN (SELECT h.link FROM filter_hits h JOIN filter_rules r ON r.id = h.rule_id "
                 "WHERE r.enabled = 1 AND h.link NOT IN (SELECT link FROM filter_keeps))")
    # A switched-off source is skipped on every read path, for the same reason a hidden story is: the
    # switch has to mean the same thing on the deployed pages as on the screen it was flipped from.
    # That also means a hidden source leaves the operator's own feed, so the way back is the source
    # list - the switch - rather than a filter that could bring the rows in again.
    off = hidden_sources()
    if off:
        where.append("source NOT IN (%s)" % ", ".join("?" * len(off)))
        params.extend(off)
    if region:
        where.append("region = ?")
        params.append(region)
    for value in _as_list(category):
        # A story can carry several categories, so the filter matches the list, not the first value:
        # a tariff bill filed under 미국 정책 must still answer a 트럼프 filter. The stored string is
        # wrapped in commas and the needle carries them too, so 금리 cannot match inside a longer
        # name. ESCAPE keeps a % or _ in a category name from acting as a wildcard. Several selected
        # categories are separate clauses, so they are ANDed.
        where.append("(',' || COALESCE(NULLIF(categories, ''), category) || ',') LIKE ? ESCAPE '\\'")
        params.append("%," + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ",%")
    sources = _as_list(source)
    if sources:
        where.append("source IN (%s)" % ", ".join("?" * len(sources)))
        params.extend(sources)
    if source_type:
        where.append("source_type = ?")
        params.append(source_type)
    if minimum_priority:
        where.append("priority >= ?")
        params.append(int(minimum_priority))
    if picked_only:
        # The reader's view of what the operator picked. It filters and never sorts: a pick is a
        # judgement about a story, not a rank, and pinning picked rows would leave the top of the
        # feed unchanged for hours on a quiet day.
        where.append("link IN (SELECT link FROM picked_links)")
    for term in _as_list(text):
        # Two conditions per term on purpose. LIKE is a byte-level prefilter SQLite can reject a row
        # with, and kwmatch then applies the real rule only to the rows that survive it. Measured on
        # the whole archive (13,264 rows, three terms): 498 ms with kwmatch alone, because every row
        # called into Python for every term.
        # A % or _ inside the term only makes the prefilter more permissive, which is safe: it can
        # let a row through to the real rule, never reject one that rule would accept.
        aliases = taxonomy.TREND_ALIASES.get(term[6:].lower()) if term.lower().startswith("trend:") else None
        prefilter = aliases or (term,)
        where.append("(" + " OR ".join("(title LIKE ? OR summary LIKE ?)" for _ in prefilter) +
                     ") AND (kwmatch(title, ?) OR kwmatch(summary, ?))")
        for alias in prefilter:
            needle = f"%{alias}%"
            params.extend([needle, needle])
        params.extend([term, term])
    clause = " AND ".join(where)
    with DB_LOCK, db_connect() as connection:
        total = connection.execute(f"SELECT COUNT(*) FROM articles WHERE {clause}", params).fetchone()[0] or 0
        rows = connection.execute(
            f"SELECT * FROM articles WHERE {clause} ORDER BY published_at DESC, priority DESC LIMIT ? OFFSET ?",
            params + [max(1, min(int(limit), MAX_LIMIT)), max(0, int(offset))],
        ).fetchall()
        region_counts = {row["region"]: row["n"] for row in connection.execute(
            "SELECT region, COUNT(*) AS n FROM articles WHERE published_at >= ? GROUP BY region", (cutoff,))}
    # The column is a comma-joined string on disk; the API and the page both want the list, and
    # every row written before the column existed falls back to its single stored value.
    picks = pick_map()
    items = []
    for row in rows:
        raw_row = dict(row)
        # Full translated article text is served by the authenticated detail route,
        # never by the public feed JSON. Expose only a boolean completeness flag so
        # root pages link to /thai/newsroom/<id>/ only when the full article is ready.
        item = {key: value for key, value in raw_row.items()
                if key not in {"full_text", "full_text_ko"}}
        item["has_full_text_ko"] = len(str(raw_row.get("full_text_ko") or "").strip()) >= 200
        item["categories"] = taxonomy.split_categories(item.get("categories"), item.get("category"))
        item["lang"] = taxonomy.detect_lang(item.get("title") or "")
        item["summary_lang"] = taxonomy.detect_lang(item.get("summary") or "")
        if lang == "ko":
            item["original_title"] = item.get("title") or ""
            item["original_summary"] = item.get("summary") or ""
            item["title"] = item.get("title_ko") or item["original_title"]
            item["summary"] = item.get("summary_ko") or item["original_summary"]
            if item.get("title_ko"):
                item["lang"] = "ko"
            if item.get("summary_ko"):
                item["summary_lang"] = "ko"
        # The operator's judgement travels with the row, note and all, because the badge is for
        # readers: a pick is only worth something if the person reading the page can see it.
        note = picks.get(item.get("link"))
        item["picked"] = note is not None
        item["pick_note"] = note or ""
        items.append(item)
    return items, int(total), {str(k): int(v) for k, v in region_counts.items()}


def collect_news() -> dict[str, Any]:
    articles: list[dict[str, Any]] = []
    status: dict[str, Any] = {}
    # A source on a slower poll is left out of this cycle entirely; its previous status is carried
    # over below, so the operator's panel shows the last real answer instead of a false failure.
    _cycle["count"] += 1
    turn = _cycle["count"]
    rss_jobs, held_over = poll_plan(turn)
    # FinancialJuice gets a dedicated fast lane. Fetch and persist it before waiting for the
    # slower RSS, Google News, CoinNess, and media work later in this cycle.
    financialjuice_job = next((job for job in rss_jobs if job[0] == "FinancialJuice"), None)
    rss_jobs = [job for job in rss_jobs if job[0] != "FinancialJuice"]
    google_jobs = [(source, query, GLOBAL_REGION, ()) for source, query in GOOGLE_QUERIES]
    google_jobs += [(source, query, THAI_REGION, terms) for source, query, terms in THAI_GOOGLE_QUERIES]

    def run_rss(job: tuple[str, str, str, str]) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
        source, source_type, url, region = job
        if source == "FinancialJuice":
            remaining = _financialjuice_poll["next_poll_at"] - time.monotonic()
            if remaining > 0:
                held = dict(_last_source_status.get(source) or {"ok": False, "count": 0, "url": url})
                held.update({"deferred": True, "retry_in_seconds": int(remaining + 0.999),
                             "last_success_at": _financialjuice_poll["last_success_at"],
                             "last_inserted_at": _financialjuice_poll["last_inserted_at"],
                             "note": "upstream backoff" if _financialjuice_poll["consecutive_failures"] else "minimum poll interval"})
                return source, held, []
        try:
            fetched = parse_rss(fetch_bytes(url), source, source_type, region)
            info: dict[str, Any] = {"ok": True, "count": len(fetched), "url": url,
                                    "fetched_at": datetime.now(timezone.utc).isoformat()}
            published = [str(item.get("published_at") or "") for item in fetched if item.get("published_at")]
            if published:
                info["newest_published_at"] = max(published)
            if source == "FinancialJuice":
                _financialjuice_poll["consecutive_failures"] = 0
                _financialjuice_poll["last_success_at"] = info["fetched_at"]
                _financialjuice_poll["next_poll_at"] = time.monotonic() + _FINANCIALJUICE_MIN_POLL_SECONDS
                info.update({"last_success_at": info["fetched_at"], "last_inserted_at": _financialjuice_poll["last_inserted_at"],
                             "consecutive_failures": 0})
            return source, info, fetched
        except Exception as exc:
            logging.warning("RSS failed (%s): %s", source, exc)
            info = {"ok": False, "count": 0, "url": url, "error": str(exc)[:180],
                    "failed_at": datetime.now(timezone.utc).isoformat()}
            if source == "FinancialJuice":
                failures = int(_financialjuice_poll["consecutive_failures"]) + 1
                _financialjuice_poll["consecutive_failures"] = failures
                backoff = min(_FINANCIALJUICE_MAX_BACKOFF_SECONDS,
                              _FINANCIALJUICE_MIN_POLL_SECONDS * (2 ** min(failures - 1, 4)))
                retry_after = _retry_after_seconds(exc)
                delay = max(backoff, retry_after)
                _financialjuice_poll["next_poll_at"] = time.monotonic() + delay
                info.update({"consecutive_failures": failures, "retry_in_seconds": delay,
                             "retry_after_seconds": retry_after,
                             "last_success_at": _financialjuice_poll["last_success_at"],
                             "last_inserted_at": _financialjuice_poll["last_inserted_at"]})
            return source, info, []

    def run_google(job: tuple[str, str, str, tuple[str, ...]]) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
        source, query, region, require_terms = job
        fetched = fetch_google_news(source, query, region, require_terms)
        info: dict[str, Any] = {"ok": bool(fetched), "count": len(fetched), "query": query}
        if region == THAI_REGION:
            info["region"] = THAI_REGION
        return source, info, fetched

    financialjuice_fresh_count = 0
    financialjuice_inserted_count = 0
    if financialjuice_job is not None:
        source, info, items = run_rss(financialjuice_job)
        status[source] = info
        _last_source_status[source] = info
        if info.get("ok") and not info.get("deferred"):
            # Never let cross-publisher similarity heuristics suppress this priority feed. Keep
            # every recent FinancialJuice item, removing only duplicate URLs from this same payload;
            # INSERT OR IGNORE still prevents an already-stored link from appearing twice.
            timestamp_fallback_count = 0
            for item in items:
                if not item.get("published_at"):
                    item["published_at"] = item.get("collected_at") or datetime.now(timezone.utc).isoformat()
                    timestamp_fallback_count += 1
            recent = keep_recent(items)
            unique_by_link: list[dict[str, Any]] = []
            seen_links: set[str] = set()
            for item in recent:
                link = canonical_link(str(item.get("link") or ""))
                if not link or link in seen_links:
                    continue
                seen_links.add(link)
                item["link"] = link
                unique_by_link.append(item)
            financialjuice_fresh_count = len(recent)
            financialjuice_inserted_count = insert_articles(unique_by_link)
            if financialjuice_inserted_count:
                _financialjuice_poll["last_inserted_at"] = datetime.now(timezone.utc).isoformat()
            info.update({"recent_count": len(recent), "inserted_count": financialjuice_inserted_count,
                         "timestamp_fallback_count": timestamp_fallback_count,
                         "last_inserted_at": _financialjuice_poll["last_inserted_at"],
                         "newest_published_at": max((str(item.get("published_at") or "") for item in recent), default="")})
            logging.info("FinancialJuice fast lane fetched=%d recent=%d inserted=%d newest=%s",
                         len(items), len(recent), financialjuice_inserted_count,
                         info.get("newest_published_at", ""))

    with ThreadPoolExecutor(max_workers=10) as pool:
        rss_results = list(pool.map(run_rss, rss_jobs))
    with ThreadPoolExecutor(max_workers=4) as pool:
        google_results = list(pool.map(run_google, google_jobs))
    for source, info, items in rss_results + google_results:
        status[source] = info
        _last_source_status[source] = info
        articles.extend(items)
    # Sources on a slower poll: carry the last real answer forward, and label it so the panel and the
    # log do not read a skipped cycle as a failure.
    for source, _kind, url, _region in held_over:
        held = dict(_last_source_status.get(source) or {"ok": True, "count": 0, "url": url})
        held["note"] = "slower poll: not asked this cycle"
        status[source] = held
    coinness, coinness_status = fetch_coinness()
    articles.extend(coinness)
    status["CoinNess"] = coinness_status
    coinness_stock, coinness_stock_status = fetch_coinness_stock()
    articles.extend(coinness_stock)
    status["CoinNess Stock"] = coinness_stock_status
    articles.extend(sbh_source.fetch_into(status))
    articles.extend(sbh_open_news.fetch_into(status))
    articles.extend(bluesky_source.fetch_into(status))
    articles.extend(whitehouse_source.fetch_into(status))
    articles.extend(telegram_source.fetch_into(status))
    articles.extend(mideast_rss.fetch_into(status))
    fresh_articles = keep_recent(articles)
    # Twice: inside the cycle, and against what the window already holds - the same wire story
    # arriving in a later cycle under another outlet's link is the repetition a reader notices.
    deduped = drop_already_stored(dedupe_by_region(fresh_articles))
    inserted = financialjuice_inserted_count + insert_articles(deduped)
    try:
        feed_metadata_updated = backfill_feed_metadata(fresh_articles)
        if feed_metadata_updated:
            logging.info("RSS article images/bodies backfilled: %d", feed_metadata_updated)
    except Exception:
        logging.exception("RSS article metadata backfill failed; collection continues")
    # Translation is deliberately best-effort: if providers are unavailable, originals stay readable
    # and the next collection cycle can retry the pending rows.
    if os.environ.get("TEEMO_TRANSLATE_KO_ENABLED", "1").strip().lower() not in {"0", "false", "no"}:
        try:
            from pipeline import translate_ko
            translated = translate_ko.translate_pending(limit=translate_ko.COLLECT_BATCH)
            if translated:
                logging.info("Korean translations saved: %d", translated)
        except Exception:
            logging.exception("Korean translation post-processing failed; collection continues")
    # Publisher images and video links are best-effort: a missing media hint leaves the
    # existing card fallback intact, and the next scheduled check can retry failures.
    try:
        media_updated = backfill_article_media(limit=10)
        if media_updated:
            logging.info("Article media saved: %d", media_updated)
    except Exception:
        logging.exception("Article media backfill failed; collection continues")
    if inserted:
        prune_archive()
    _, window_total, region_counts = query_articles(hours=RETENTION_HOURS, limit=1)
    result = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "updated_at_ict": datetime.now(ICT).strftime("%Y-%m-%d %H:%M:%S ICT"),
        "window_hours": RETENTION_HOURS,
        "fresh_article_count": financialjuice_fresh_count + len(fresh_articles),
        "inserted_article_count": inserted,
        "article_count": window_total,
        "region_counts": region_counts,
        "sources": status,
        "archive": archive_stats(),
    }
    logging.info("Cycle fresh=%d inserted=%d window=%d", len(fresh_articles), inserted, window_total)
    return result


class NewsState:
    def __init__(self, interval: int):
        self.interval = max(10, interval)
        self.lock = threading.Lock()
        self.data: dict[str, Any] = {"updated_at": None, "updated_at_ict": None, "window_hours": RETENTION_HOURS, "article_count": 0, "region_counts": {}, "sources": {}, "archive": {}}
        try:
            init_db()
            # A stored interval wins over the command line: the operator changed it from the page,
            # and the flag is only the default a fresh install starts from.
            stored = setting_get("interval_seconds")
            if stored:
                self.interval = max(10, min(600, int(stored)))
                logging.info("Refresh interval restored from settings: %ds", self.interval)
            _, total, counts = query_articles(hours=RETENTION_HOURS, limit=1)
            self.data.update({"article_count": total, "region_counts": counts, "archive": archive_stats(), "updated_at_ict": "restored from archive"})
            logging.info("Archive restored: %d articles inside %dh window", total, RETENTION_HOURS)
        except Exception:
            logging.exception("Archive restore failed")

    def set_interval(self, interval: int) -> int:
        self.interval = max(10, min(600, int(interval)))
        # Written down as well as held: the service is restarted by every update, and an interval the
        # operator chose should not quietly revert to the command-line default when that happens.
        setting_set("interval_seconds", str(self.interval))
        return self.interval

    def refresh(self) -> None:
        try:
            data = collect_news()
            with self.lock:
                self.data = data
        except Exception:
            logging.exception("Collection cycle failed")

    def loop(self) -> None:
        while True:
            started = time.monotonic()
            self.refresh()
            time.sleep(max(1, self.interval - (time.monotonic() - started)))

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return json.loads(json.dumps(self.data))

    def query(self, **filters: Any) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
        return query_articles(**filters)


class Handler(BaseHTTPRequestHandler):
    # The operator document, rendered once per process on the first request that asks for it.
    _admin_html: str = ""

    state: NewsState

    def end_headers(self) -> None:
        # Permit index.html to work even when the user opens the file directly.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        super().end_headers()

    def send_json(self, payload: dict[str, Any], cookie: str = "") -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self) -> dict[str, Any] | None:
        """The request body as JSON, or None when it is too large or not JSON."""
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            return None
        if length < 0 or length > admin_auth.MAX_BODY:
            return None
        if not length:
            return {}
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def session_cookie(self) -> str:
        return admin_auth.cookie_header(admin_auth.issue_token(), admin_auth.is_secure(self))

    def clear_session_cookie(self) -> str:
        return admin_auth.clear_cookie(admin_auth.is_secure(self))

    def is_admin(self) -> bool:
        """Whether this request carries an admin session, checked per request.

        The deployment runs in read-only public mode; a session upgrades that request only, so the
        operator sees what an anonymous visitor does not, in the same process.
        """
        return admin_auth.authenticated(self)

    def handle_session(self, request_path: str) -> None:
        """Login and logout: the only writes that must work on the public deployment.

        Without them there is no way to obtain a session at all, so they are answered before the
        session check rather than after it.
        """
        ip = admin_auth.client_ip(self)
        if request_path == "/api/logout":
            admin_auth.revoke(admin_auth.token_from_cookie(self.headers.get("Cookie", "")))
            logging.info("admin logout ip=%s", ip)
            self.send_json({"ok": True}, cookie=self.clear_session_cookie())
            return
        if not admin_auth.login_allowed(ip):
            logging.warning("admin login refused (too many attempts) ip=%s", ip)
            self.send_error(429, "Too many attempts")
            return
        payload = self.read_json_body()
        if payload is None:
            self.send_error(400, "Invalid JSON")
            return
        if not admin_auth.is_configured():
            # Nothing to compare against: answer like a wrong password, and say so in the log.
            admin_auth.note_failure(ip)
            logging.warning("admin login refused (no password file at %s) ip=%s",
                            admin_auth.PASSWORD_FILE, ip)
            self.send_error(401, "Wrong password")
            return
        if not admin_auth.check_password(str(payload.get("password") or "")):
            admin_auth.note_failure(ip)
            logging.warning("admin login failed ip=%s", ip)
            self.send_error(401, "Wrong password")
            return
        admin_auth.note_success(ip)
        logging.info("admin login ok ip=%s", ip)
        self.send_json({"ok": True}, cookie=self.session_cookie())

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.end_headers()

    def serve_admin(self) -> None:
        """Answer /admin: the login box, or the operator's dashboard for a session.

        This is the only place the operator page is handed out. It is not on disk, so it is not part
        of what the reverse proxy serves to everybody, and the anonymous answer carries no dashboard
        markup at all - a stranger reading the response learns nothing about the page behind it.
        """
        if not self.is_admin():
            body = admin_page.login_page().encode("utf-8")
        else:
            # Built once and kept: the document changes only when the code does, and every request
            # would otherwise re-render the whole page.
            if not Handler._admin_html:
                Handler._admin_html = admin_page.operator_page()
            body = Handler._admin_html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def serve_hidden(self) -> None:
        """What has been hidden, for the restore list. The operator's view, so a session is needed."""
        if PUBLIC_MODE and not self.is_admin():
            self.send_error(404)
            return
        rows = hidden_links()
        self.send_json({"hidden": rows, "total": len(rows),
                        "hidden_total": archive_stats().get("hidden_total", 0)})

    def serve_picks(self) -> None:
        """What the operator has picked. Public on purpose: the badge is the whole point.

        This is the one operator-made list a reader sees, so it answers without a session - the
        write that fills it is what needs one.
        """
        rows = picked_links()
        self.send_json({"picked": rows, "total": len(rows)})

    def serve_filters(self) -> None:
        """The rules and what they caught, for the operator page."""
        if PUBLIC_MODE and not self.is_admin():
            self.send_error(404)
            return
        self.send_json({"rules": filter_rules(), "caught": caught_links()})

    def do_GET(self) -> None:
        request_path = urllib.parse.urlsplit(self.path).path
        if request_path in ("/admin", "/admin/"):
            self.serve_admin()
            return
        if request_path == "/api/hidden":
            self.serve_hidden()
            return
        if request_path == "/api/filters":
            self.serve_filters()
            return
        if request_path == "/api/picks":
            self.serve_picks()
            return
        if request_path == "/api/calendar":
            # Served, not read from a committed file: the indicator tab has to move on its own
            # the way the news feed does. The payload is cached in the collector process, so a
            # page that polls it costs nothing until the cache expires.
            try:
                self.send_json(econ_calendar.cached_payload())
            except Exception:
                logging.exception("calendar build failed")
                self.send_json({"days": [], "errors": ["달력 소스를 불러오지 못했습니다"]})
            return
        if request_path == "/api/news":
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)

            def pick(name: str) -> str:
                return (params.get(name, [""])[0] or "").strip()

            def pick_all(name: str) -> list[str]:
                """Every value of a repeatable parameter, in order.

                `?q=trump&q=tariff` means both terms, and `?category=A&category=B` means both
                categories - that is the AND a reader expects from selecting several things. The
                axes keep their own meaning: several sources match any of them.
                """
                return [str(value).strip() for value in params.get(name, []) if str(value).strip()]

            def number(name: str, default: int) -> int:
                try:
                    return int(pick(name) or default)
                except ValueError:
                    return default

            hours = max(1, min(number("hours", RETENTION_HOURS), 24 * ARCHIVE_DAYS))
            limit = max(1, min(number("limit", DEFAULT_LIMIT), MAX_LIMIT))
            offset = max(0, number("offset", 0))
            minimum_priority = max(0, min(number("priority", 0), 5))
            filters = {
                "hours": hours, "region": pick("region"), "category": pick_all("category"),
                "source": pick_all("source"), "source_type": pick("source_type"),
                "minimum_priority": minimum_priority, "text": pick_all("q"),
                "picked_only": pick("picked") in ("1", "true", "yes"),
                "lang": "ko" if pick("lang") == "ko" else "",
                "require_korean_translation": pick("lang") == "ko" and not self.is_admin(),
            }
            articles, total, region_counts = self.state.query(**filters, limit=limit, offset=offset)
            # The reader is sent to the publisher, the operator keeps the stored link: the row's
            # primary key is the Google News URL, and hide/pick/push all identify a story by it,
            # so it is never rewritten - the resolved URL rides alongside as `original_link`.
            cached = original_links()
            if cached:
                for article in articles:
                    link = str(article.get("link") or "")
                    original = google_news.original_for(link, cached)
                    if original != link:
                        article["original_link"] = original
            # A reader should not meet one story twice: the duplicates already stored (a second
            # Google link for the same article, a second outlet carrying the same wire copy) are
            # dropped here, newest copy first, and nothing is deleted from the database. The
            # published JSON gets the same treatment, so a screen that reads either one agrees.
            articles = dedupe_rows(articles)
            payload = dict(self.state.snapshot())
            payload.update({
                "hours": hours, "limit": limit, "offset": offset, "total": total, "returned": len(articles),
                "has_more": offset + len(articles) < total,
                "archived_total": payload.get("archive", {}).get("archived_total", 0),
                # Echoed joined by commas: the response shape stays what a reader of the API already
                # expects, and several values are visible instead of silently dropped.
                # The operator's page shows this in its interval control, so the control reflects
                # what the collector is actually doing rather than what the page was built with.
                "interval_seconds": self.state.interval,
                "filter": {"region": filters["region"], "category": ",".join(filters["category"]),
                           "source": ",".join(filters["source"]), "source_type": filters["source_type"],
                           "priority": minimum_priority, "q": ",".join(filters["text"])},
                "region_counts": region_counts or payload.get("region_counts", {}),
                "articles": articles,
            })
            if PUBLIC_MODE and not self.is_admin():
                for key in ("sources", "archive", "archived_total", "fresh_article_count", "inserted_article_count",
                            "interval_seconds"):
                    payload.pop(key, None)
            self.send_json(payload)
            return
        if request_path == "/api/stats":
            if PUBLIC_MODE and not self.is_admin():
                self.send_error(404)
                return
            self.send_json({"archive": archive_stats(), "updated_at_ict": self.state.snapshot().get("updated_at_ict")})
            return
        if request_path == "/api/usage":
            if PUBLIC_MODE and not self.is_admin():
                self.send_error(404)
                return
            self.send_json(model_usage_summary())
            return
        if request_path == "/api/status":
            data = self.state.snapshot()
            payload = {"updated_at_ict": data.get("updated_at_ict"), "window_hours": data.get("window_hours", RETENTION_HOURS),
                       "article_count": data.get("article_count", 0), "region_counts": data.get("region_counts", {})}
            # The collection state, the retention counts and the refresh interval are the operator's
            # view; an anonymous visitor gets the clock and the counts, which the page needs. The
            # deployment in read-only mode used to answer with all of it (measured: sources and
            # archive present in the anonymous response).
            if not (PUBLIC_MODE and not self.is_admin()):
                rules = filter_rules()
                payload.update({"interval_seconds": self.state.interval, "archive": data.get("archive", {}),
                                "sources": data.get("sources", {}),
                                "hidden_sources": hidden_sources(),
                                "filter_rules": rules,
                                "filter_enabled": sum(1 for r in rules if r["enabled"])})
            self.send_json(payload)
            return
        static = STATIC_FILES.get(request_path)
        if static is None:
            blog_path = blog_page_path(request_path)
            if blog_path is not None:
                static = (blog_path, "text/html; charset=utf-8")
        if static:
            filename, content_type = static
            if filename.startswith(("pages/static/", "pages/assets/")):
                target = _REPO_ROOT / filename
                if not target.exists():
                    target = ROOT / filename
            else:
                target = ROOT / filename
                if not target.exists():
                    target = _REPO_ROOT / filename
            if target.exists():
                data = target.read_bytes()
                is_html = content_type.startswith("text/html")
                if is_html:
                    from pages.build import theme
                    data = theme.with_donation(data.decode("utf-8")).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", "no-cache" if is_html else "public, max-age=86400")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_error(404)
            return
        path = "/index.html" if request_path in {"/", ""} else request_path
        if path == "/index.html":
            body = (ROOT / "index.html").read_bytes()
            if PUBLIC_MODE and not self.is_admin():
                body = body.replace(b"<script>", b"<script>window.__PUBLIC__=true;", 1)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if request_path.startswith('/api/'):
            self.send_error(404)
            return
        not_found = _REPO_ROOT / 'pages' / 'static' / '404.html'
        if not not_found.exists():
            not_found = ROOT / 'pages' / 'static' / '404.html'
        body = not_found.read_bytes()
        self.send_response(404)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Robots-Tag', 'noindex')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        request_path = urllib.parse.urlsplit(self.path).path
        # Login and logout are answered before the session check: they are how a session is obtained.
        if request_path in ("/api/login", "/api/logout"):
            self.handle_session(request_path)
            return
        # A write needs a session whenever this server is public, and whenever the request arrived
        # over TLS - the second condition means a deployment that forgot --public, but sits behind
        # the TLS proxy, still refuses writes instead of trusting the flag. A local server (no
        # --public, plain http, loopback) keeps its previous behaviour, which is the operator's own
        # machine.
        if PUBLIC_MODE or admin_auth.is_secure(self):
            allowed, why = admin_auth.write_request_ok(self)
            if not allowed:
                logging.warning("write refused (%s) %s ip=%s", why, request_path,
                                admin_auth.client_ip(self))
                self.send_error(401, "Admin session required")
                return
        payload = self.read_json_body()
        if payload is None:
            self.send_error(400, "Invalid JSON")
            return
        if request_path == "/api/settings":
            try:
                interval = self.state.set_interval(int(payload.get("interval", DEFAULT_INTERVAL)))
            except (TypeError, ValueError):
                self.send_error(400, "Invalid interval")
                return
            response = {"ok": True, "interval_seconds": interval}
        elif request_path == "/api/source":
            # Switching a whole source on or off. The answer carries the whole list back, because
            # that list is what the operator page draws its switches from.
            source = str(payload.get("source") or "").strip()
            if not source:
                self.send_error(400, "Invalid source")
                return
            hidden = bool(payload.get("hidden"))
            pushed = set_source_hidden(source, hidden)
            logging.info("source %s by the operator: %s ip=%s",
                         "hidden" if hidden else "shown", source, admin_auth.client_ip(self))
            response = {"ok": True, "source": source, "hidden": hidden, "hidden_sources": pushed}
        elif request_path == "/api/filter":
            # One endpoint for the rules, because every action ends in the same answer: the list
            # the panel draws from. `learn` reads the stories the operator hid by hand and proposes
            # rules from them; the proposals arrive switched off.
            action = str(payload.get("action") or "").strip()
            try:
                if action == "add":
                    add_filter_rule(str(payload.get("pattern") or ""),
                                    kind="word" if payload.get("kind") == "word" else "phrase")
                elif action == "set":
                    set_filter_rule(int(payload.get("id") or 0),
                                    enabled=payload.get("enabled"),
                                    pattern=payload.get("pattern"))
                elif action == "delete":
                    delete_filter_rule(int(payload.get("id") or 0))
                elif action == "keep":
                    link = str(payload.get("link") or "").strip()
                    if not _looks_like_link(link):
                        self.send_error(400, "Invalid link")
                        return
                    keep_caught(link, bool(payload.get("keep", True)))
                elif action == "learn":
                    learn_filter_rules()
                else:
                    self.send_error(400, "Unknown filter action")
                    return
            except (TypeError, ValueError) as exc:
                self.send_error(400, "Invalid filter: %s" % exc)
                return
            logging.info("admin filter %s ip=%s", action, admin_auth.client_ip(self))
            rules = filter_rules()
            response = {"ok": True, "rules": rules, "caught": caught_links(),
                        "filter_enabled": sum(1 for r in rules if r["enabled"])}
        elif request_path in ("/api/hide", "/api/unhide", "/api/pick", "/api/unpick"):
            # One story changes state. The link identifies it, so it is the only thing that has to
            # be right; the title and the note are carried along so the operator's lists read as
            # headlines and phrases rather than as URLs.
            link = str(payload.get("link") or "").strip()
            if not _looks_like_link(link):
                self.send_error(400, "Invalid link")
                return
            if request_path == "/api/hide":
                total = hide_link(link, str(payload.get("title") or "")[:500])
            elif request_path == "/api/unhide":
                total = unhide_link(link)
            elif request_path == "/api/pick":
                total = pick_link(link, str(payload.get("note") or "").strip()[:PICK_NOTE_MAX])
            else:
                total = unpick_link(link)
            logging.info("admin %s %s ip=%s", request_path.rsplit("/", 1)[-1], link,
                         admin_auth.client_ip(self))
            # Both counts go back, because the two lists are two different lengths and the page
            # shows both of them.
            response = {"ok": True, "count": total,
                        "hidden_total": archive_stats().get("hidden_total", 0),
                        "picked_total": len(pick_map())}
        else:
            self.send_error(404)
            return
        logging.info("admin write %s ip=%s", request_path, admin_auth.client_ip(self))
        self.send_json(response)

    def log_message(self, fmt: str, *args: Any) -> None:
        logging.info("%s - %s", self.address_string(), fmt % args)


def main() -> None:
    parser = argparse.ArgumentParser(description="무료 RSS/API 기반 실시간 암호화폐·거시 뉴스 대시보드")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1", help="bind address; 0.0.0.0 to allow LAN access")
    parser.add_argument("--public", action="store_true", help="read-only public mode")
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL, help="갱신 간격(초), 기본 30")
    args = parser.parse_args()
    global PUBLIC_MODE
    PUBLIC_MODE = bool(args.public)
    state = NewsState(args.interval)
    Handler.state = state
    threading.Thread(target=state.loop, daemon=True, name="news-collector").start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    logging.info("Dashboard: http://%s:%d (public=%s)", args.host, args.port, PUBLIC_MODE)
    logging.info("Refresh interval: %d seconds", state.interval)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("Stopping dashboard")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
