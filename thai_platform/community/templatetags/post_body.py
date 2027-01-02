import html
import json
import re
from urllib.parse import urlsplit

from django import template
from django.utils.html import format_html, format_html_join, strip_tags
from django.utils.safestring import mark_safe
from django.utils.text import Truncator
from django.urls import reverse

register = template.Library()

_INTERNAL_POST_IMAGE = re.compile(r"/(?:[A-Za-z0-9_-]+/)*community/images/[1-9][0-9]*/\Z")
_INLINE = re.compile(
    r"~~([^~]+)~~"
    r"|!\[([^\]]*)\]\((https?://[^\s)]+|/(?:[A-Za-z0-9_-]+/)*community/images/[1-9][0-9]*/)\)"
    r"|\[([^\]]+)\]\((https?://[^\s)]+)\)"
    r"|\*\*([^*]+)\*\*|\*([^*]+)\*|`([^`]+)`"
    r"|(https?://[^\s<>]+)"
)
_THUMBNAIL_MARKDOWN_IMAGE = re.compile(
    r"!\[[^\]]*\]\((https?://[^\s)]+|/(?:[A-Za-z0-9_-]+/)*community/images/[1-9][0-9]*/)\)"
)
_RAW_IMAGE_URL = re.compile(r"(?<![\w\"'=])https?://[^\s<>]+")
_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif")


def _safe_url(value):
    value = value.rstrip(".,!?;:")
    if _INTERNAL_POST_IMAGE.fullmatch(value):
        return value
    try:
        parts = urlsplit(value)
        if parts.scheme in {"http", "https"} and parts.netloc and not parts.username and not parts.password:
            return value
    except ValueError:
        pass
    return ""


def _inline(value):
    rendered = []
    cursor = 0
    for match in _INLINE.finditer(value):
        if match.start() > cursor:
            rendered.append(format_html("{}", value[cursor:match.start()]))
        strike, image_alt, image_url, link_label, link_url, bold, italic, code, bare_url = match.groups()
        if strike:
            item = format_html("<del>{}</del>", strike)
        elif image_url:
            url = _safe_url(image_url)
            item = format_html(
                '<img src="{}" alt="{}" loading="lazy" decoding="async" referrerpolicy="no-referrer">',
                url,
                image_alt,
            ) if url else format_html("{}", match.group(0))
        elif link_url:
            url = _safe_url(link_url)
            item = format_html(
                '<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>', url, link_label
            ) if url else format_html("{}", match.group(0))
        elif bold:
            item = format_html("<strong>{}</strong>", bold)
        elif italic:
            item = format_html("<em>{}</em>", italic)
        elif code:
            item = format_html("<code>{}</code>", code)
        else:
            url = _safe_url(bare_url)
            path = urlsplit(url).path.lower() if url else ""
            if url and path.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif")):
                item = format_html(
                    '<img src="{}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">', url
                )
            else:
                item = format_html(
                    '<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>',
                    url,
                    bare_url.rstrip(".,!?;:"),
                ) if url else format_html("{}", bare_url)
        rendered.append(item)
        cursor = match.end()
    if cursor < len(value):
        rendered.append(format_html("{}", value[cursor:]))
    return format_html_join("", "{}", ((item,) for item in rendered))


@register.filter
def community_thumbnail(post):
    """Return the first safe inline or attached image for a community-card thumbnail."""
    if not post:
        return ""
    body = html.unescape(str(getattr(post, "display_body", "") or ""))
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"\\\s*\n", "\n", body)
    body = re.sub(r"\\([()[\]:])", r"\1", body)

    match = _THUMBNAIL_MARKDOWN_IMAGE.search(body)
    if match:
        url = _safe_url(match.group(1))
        if url:
            return url
    for match in _RAW_IMAGE_URL.finditer(body):
        if match.start() and body[match.start() - 1] == "(":
            continue
        url = _safe_url(match.group(0))
        if url and urlsplit(url).path.lower().endswith(_IMAGE_EXTENSIONS):
            return url

    for image in post.images.all():
        url = _safe_url(image.image_url) if image.image_url else reverse("post-image", args=[image.pk])
        if url:
            return url
    return ""


@register.filter
def community_body(value):
    """Render a safe, intentionally small Markdown subset for community posts."""
    source = html.unescape(str(value or "")).replace("\r\n", "\n").replace("\r", "\n")
    source = re.sub(r"\\\s*\n", "\n", source)
    source = re.sub(r"(?<!\\)\\\s*$", "", source, flags=re.MULTILINE)
    source = re.sub(r"\\([()[\]:])", r"\1", source)
    blocks = []
    paragraph = []
    items = []
    list_kind = None

    def flush_paragraph():
        if paragraph:
            lines = format_html_join(mark_safe("<br>"), "{}", ((_inline(line),) for line in paragraph))
            blocks.append(format_html("<p>{}</p>", lines))
            paragraph.clear()

    def flush_list():
        nonlocal list_kind
        if items:
            rendered_items = format_html_join("", "<li>{}</li>", ((_inline(item),) for item in items))
            blocks.append(format_html("<{}>{}</{}>", list_kind, rendered_items, list_kind))
            items.clear()
        list_kind = None

    for line in source.split("\n"):
        if not line.strip():
            flush_paragraph()
            flush_list()
            continue
        bullet = re.match(r"^\s*[-*]\s+(.+)$", line)
        numbered = re.match(r"^\s*\d+[.)]\s+(.+)$", line)
        if bullet or numbered:
            flush_paragraph()
            kind = "ul" if bullet else "ol"
            if list_kind != kind:
                flush_list()
                list_kind = kind
            items.append((bullet or numbered).group(1))
            continue
        flush_list()
        quote = re.match(r"^\s*>\s?(.*)$", line)
        heading = re.match(r"^\s*(#{1,3})\s+(.+)$", line)
        section = re.match(r"^\s*\[([^\]]{2,100})\]\s*$", line)
        if quote or heading or section:
            flush_paragraph()
            if quote:
                blocks.append(format_html("<blockquote>{}</blockquote>", _inline(quote.group(1))))
            else:
                level = len(heading.group(1)) + 1 if heading else 3
                title = heading.group(2) if heading else section.group(1)
                blocks.append(format_html("<h{}>{}</h{}>", level, _inline(title), level))
            continue
        paragraph.append(line)

    flush_paragraph()
    flush_list()
    return format_html_join("", "{}", ((block,) for block in blocks))


_GOOGLE_RATING_RE = re.compile(
    r"구글\s*(?:지도\s*)?평점\s*(?P<rating>\d(?:\.\d)?)"
    r"(?:\s*(?:[·,|/]|에)\s*(?:리뷰|후기)\s*(?P<count>[\d,]+)\s*개)?"
)
_GOOGLE_COORD_RE = re.compile(r"!3d(?P<lat>-?\d+\.\d+)!4d(?P<lng>-?\d+\.\d+)")
_GOOGLE_COORD_AT_RE = re.compile(r"@(?P<lat>-?\d+\.\d+),(?P<lng>-?\d+\.\d+)")
_PHONE_RE = re.compile(r"(?:전화(?:번호)?\s*(?:는|:)?\s*\(?\s*|Tel\.?\s*:?\s*)(?P<phone>(?:\+66|0)[\d\s\-]{7,13}\d)", re.I)
_PRICE_RANGE_RE = re.compile(r"(?:฿\s*\d[\d,]*(?:\s*[~–\-]\s*\d[\d,]*)?)")
_CUISINE_KEYWORDS = (
    ("한식", "Korean"),
    ("한국음식", "Korean"),
    ("불고기", "Korean"),
    ("삼계탕", "Korean"),
    ("일식", "Japanese"),
    ("오마카세", "Japanese"),
    ("스시", "Japanese"),
    ("사시미", "Japanese"),
    ("베트남", "Vietnamese"),
    ("스테이크하우스", "Steakhouse"),
    ("스테이크", "Steakhouse"),
    ("스페셜티 카페", "Cafe"),
    ("카페", "Cafe"),
    ("태국 전통요리", "Thai"),
    ("태국요리", "Thai"),
    ("북부 태국 요리", "Northern Thai"),
    ("태국 요리", "Thai"),
    ("팟타이", "Thai"),
    ("카오소이", "Thai"),
    ("게살 볶음밥", "Thai Seafood"),
    ("오믈렛", "Thai"),
    ("우동", "Japanese"),
    ("일본식", "Japanese"),
    ("태국식", "Thai"),
    ("똠얌", "Thai"),
    ("짬뽕", "Chinese"),
    ("탕수육", "Chinese"),
    ("중식", "Chinese"),
)
_REGION_LOCALITY = {
    "bangkok": "Bangkok",
    "pattaya": "Pattaya",
    "chiangmai": "Chiang Mai",
    "phuket": "Phuket",
}

_KO_DAY_EN = {
    "월": "Monday", "화": "Tuesday", "수": "Wednesday", "목": "Thursday",
    "금": "Friday", "토": "Saturday", "일": "Sunday",
}
_KO_DAY_ORDER = ["월", "화", "수", "목", "금", "토", "일"]
_HOURS_LINE_RE = re.compile(r"영업시간\s*:\s*([^#*]+)")
_DAY_RANGE_RE = re.compile(
    r"^(매일|([월화수목금토일])(?:요일)?\s*~\s*([월화수목금토일])(?:요일)?|([월화수목금토일])(?:요일)?)\s*(.+)$"
)
_TIME_RANGE_RE = re.compile(r"(\d{1,2}:\d{2})\s*~\s*(\d{1,2}:\d{2})")


def _expand_ko_days(a, b):
    ia, ib = _KO_DAY_ORDER.index(a), _KO_DAY_ORDER.index(b)
    if ia <= ib:
        return _KO_DAY_ORDER[ia:ib + 1]
    return _KO_DAY_ORDER[ia:] + _KO_DAY_ORDER[:ib + 1]


def _parse_opening_hours(text):
    text = re.sub(r"\([^)]*\)", " ", str(text or ""))
    specs = []
    for seg in re.split(r"[·]", text):
        m = _DAY_RANGE_RE.match(seg.strip())
        if not m:
            _tms = list(_TIME_RANGE_RE.finditer(seg))
            if _tms:
                for _tm in _tms:
                    for _d in _KO_DAY_ORDER:
                        specs.append({
                            "@type": "OpeningHoursSpecification",
                            "dayOfWeek": _KO_DAY_EN[_d],
                            "opens": _tm.group(1),
                            "closes": _tm.group(2),
                        })
            continue
        if m.group(1) == "매일":
            days = _KO_DAY_ORDER
        elif m.group(2):
            days = _expand_ko_days(m.group(2), m.group(3))
        else:
            days = [m.group(4)]
        for tm in _TIME_RANGE_RE.finditer(m.group(5)):
            for d in days:
                specs.append({
                    "@type": "OpeningHoursSpecification",
                    "dayOfWeek": _KO_DAY_EN[d],
                    "opens": tm.group(1),
                    "closes": tm.group(2),
                })
    return specs



def _detect_cuisine(*texts: str) -> str:
    merged = " ".join(str(t or "") for t in texts)
    for keyword, label in _CUISINE_KEYWORDS:
        if keyword in merged:
            return label
    return ""


def _absolute_url(canonical_url: str, raw_url: str) -> str:
    raw = str(raw_url or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("/") and canonical_url:
        parts = urlsplit(str(canonical_url))
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}{raw}"
    return ""


@register.filter
def community_jsonld(post, canonical_url=""):
    """Emit safe schema.org JSON-LD for a community post detail page."""
    if not post:
        return ""
    url = str(canonical_url or "").strip()
    title = " ".join(strip_tags(str(getattr(post, "display_title", "") or "")).split())
    body_plain = " ".join(strip_tags(str(getattr(post, "display_body", "") or "")).split())
    body_plain = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", body_plain)
    body_plain = " ".join(body_plain.split())
    description = Truncator(body_plain).chars(260)
    thumb = _absolute_url(url, community_thumbnail(post))
    created = getattr(post, "created_at", None)
    updated = getattr(post, "updated_at", None) or created
    author_obj = getattr(post, "author", None)
    membership = getattr(author_obj, "membership", None) if author_obj else None
    author_name = (
        getattr(membership, "nickname_key", "")
        or getattr(author_obj, "username", "")
        or "TeemoBKK"
    )

    if getattr(post, "category", "") == "foodtravel" and str(getattr(post, "place_name", "") or "").strip():
        data = {
            "@context": "https://schema.org",
            "@type": "Restaurant",
            "name": str(post.place_name).strip(),
            "description": description or title,
            "inLanguage": "ko",
        }
        if url:
            data["url"] = url
        if thumb:
            data["image"] = thumb
        if created is not None:
            data["datePublished"] = created.isoformat()
        if updated is not None:
            data["dateModified"] = updated.isoformat()
        region_key = str(getattr(post, "place_region", "") or getattr(post, "region", "") or "").strip()
        locality = _REGION_LOCALITY.get(region_key, "")
        if locality:
            data["address"] = {
                "@type": "PostalAddress",
                "addressLocality": locality,
                "addressCountry": "TH",
            }
        place_url_raw = str(getattr(post, "place_url", "") or "")
        coord_match = _GOOGLE_COORD_RE.search(place_url_raw) or _GOOGLE_COORD_AT_RE.search(place_url_raw)
        if coord_match:
            try:
                data["geo"] = {
                    "@type": "GeoCoordinates",
                    "latitude": float(coord_match.group("lat")),
                    "longitude": float(coord_match.group("lng")),
                }
            except ValueError:
                pass
        map_url = str(getattr(post, "google_maps_link_url", "") or "").strip()
        if map_url:
            data["hasMap"] = map_url
        note = str(getattr(post, "place_note", "") or "")
        cuisine = _detect_cuisine(title, note)
        if cuisine:
            data["servesCuisine"] = cuisine
        phone_match = _PHONE_RE.search(body_plain) or _PHONE_RE.search(note)
        if phone_match:
            data["telephone"] = phone_match.group("phone").strip()
        price_match = _PRICE_RANGE_RE.search(note) or _PRICE_RANGE_RE.search(body_plain)
        if price_match:
            data["priceRange"] = price_match.group(0).strip()
        rating_match = _GOOGLE_RATING_RE.search(note) or _GOOGLE_RATING_RE.search(body_plain)
        if rating_match:
            try:
                rating_val = float(rating_match.group("rating"))
                if 1.0 <= rating_val <= 5.0:
                    agg = {
                        "@type": "AggregateRating",
                        "ratingValue": rating_val,
                        "bestRating": 5,
                        "worstRating": 1,
                    }
                    count_raw = rating_match.group("count")
                    if count_raw:
                        count_val = int(count_raw.replace(",", ""))
                        if count_val > 0:
                            agg["reviewCount"] = count_val
                            data["aggregateRating"] = agg
            except ValueError:
                pass
        hours_match = _HOURS_LINE_RE.search(body_plain)
        if hours_match:
            _specs = _parse_opening_hours(hours_match.group(1))
            if _specs:
                data["openingHoursSpecification"] = _specs
    else:
        data = {
            "@context": "https://schema.org",
            "@type": "DiscussionForumPosting",
            "headline": title,
            "text": Truncator(body_plain).chars(600),
            "inLanguage": "ko",
            "author": {"@type": "Person", "name": str(author_name)},
        }
        if url:
            data["url"] = url
        if thumb:
            data["image"] = thumb
        if created is not None:
            data["datePublished"] = created.isoformat()
        if updated is not None:
            data["dateModified"] = updated.isoformat()
        helpful = getattr(post, "helpful_count", None)
        if isinstance(helpful, int) and helpful >= 0:
            data["interactionStatistic"] = {
                "@type": "InteractionCounter",
                "interactionType": "https://schema.org/LikeAction",
                "userInteractionCount": helpful,
            }

    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return mark_safe(f'<script type="application/ld+json">{payload}</script>')
