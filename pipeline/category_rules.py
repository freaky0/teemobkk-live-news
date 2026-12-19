"""Category taxonomy and multi-label matching, kept out of the collector core.

A story can belong to more than one axis - a tariff bill is both US policy and Trump - so the
matcher returns every match in priority order instead of stopping at the first one. The first
entry keeps behaving like the old single value: it is what gets stored in `category` and what
decides the importance bonus, so splitting a category does not move scores.

Order is the priority, and a term belongs to the narrowest axis that owns it:

  * `금리` absorbed the whole liquidity vocabulary. A separate `유동성` axis measured 6 rows in a
    24-hour window (0.7%), too thin for a filter chip that mostly returns two or three articles.
  * `달러·국채` was measured as a candidate and dropped for the same reason: with readable terms
    it captured 2 rows. The FX terms that used to sit in the combined category stay in `금리`.
  * Terms that are money *units* are not terms. `달러` matched "2 million 달러" in Korean
    summaries and dragged whale-liquidations into a rates axis; `treasury` alone matched
    "BTC Treasury" (a company's holdings). Both are why this table is narrow.
"""

# Terms that must match a whole word, chosen from measurement rather than taste.
#
# Substring matching stays the default: Korean and Thai have no reliable word breaks, so
# a compound like 규제법 legitimately contains 규제 and a Thai run contains its words
# joined. Latin terms are different — an unbounded hit usually means the term fired
# inside an unrelated word. Counting the enclosing words over one day showed which:
#
#   war  212 substring vs 21 whole-word: warsh(136), toward(30), warns(25), payward(16)
#   ban   92 vs  5: bank(67), banks(27), bitbank(18), banking(13)
#   sec  128 vs 44: security(27), secretary(20), second(18), sector(7)
#   repo  46 vs  4: reports(36), report(22)
#   eth  130 vs 28: whether(15), ethiopia(6), method(4)   (ethereum/ether are separate terms)
#   bill 121 vs 75: billion(66), billionaire(14)
#   gold  55 vs 39: goldman(19), golden(5)
#   rain  17 vs  8: train(7), bahrain(6), training(3), ukraine(2), brain(2)
#   fire   9 vs  4: gas-fired(4), ceasefire(4)
#   dust   7 vs  0: industry(13)          ppi 20 vs 10: shipping(5), dropping(4)
#   hospital 6 vs 1: hospitality(10)      qe   5 vs  0: base64-like feed artefacts
#
# The worst of these was not cosmetic: "warsh" was putting Fed-governor coverage into
# 지정학 instead of the rates categories.
#
# Deliberately NOT listed, because their unbounded hits are the intent:
#   fed→federal(71), institution→institutional(65), iran→iranian(26), russia→russian(15),
#   regulator→regulatory(19), law→lawsuit/lawmaker, market→polymarket, etf→etfflows
BOUNDARY_TERMS = {
    "war", "ban", "sec", "repo", "bill", "gold", "rain", "fire", "travel",
    "dust", "ppi", "qe", "defi", "hospital", "eth", "ether",
    # Short Thai-section acronyms: as substrings these fire inside unrelated words
    # (eta in "details", set in "assets", tat in "status", flu in "influence").
    "eta", "dtv", "ltr", "tm30", "tdac", "boi", "set", "ais", "tat", "flu", "bot",
}

GLOBAL_RULES: list[tuple[str, list[str]]] = [
    # The vocabulary is exactly the list the combined category carried, so the split on its own
    # moves no score: a story that used to land in the combined rule still lands first in 금리.
    # Candidates that would widen it (`rate cut`, `rate hike`, `fed funds`, `역레포`, `기준금리`)
    # were measured and left out: they pull rate stories out of 거시경제 and 규제·정책, which earn
    # the impact bonus, so 111 rows would drop from 4 stars to 3. That is a separate change with
    # its own measurement, not a side effect of splitting a name.
    ("금리", ["liquidity", "repo", "reverse repo", "qt", "qe", "treasury cash", "bank reserves",
              "real yield", "interest rate", "central bank", "pboc", "ecb", "yuan", "midpoint",
              "interbank", "금리", "유동성", "국채"]),
    ("미국 정책", ["white house", "tariff", "executive order", "strategic reserve",
                   "백악관", "관세"]),
    ("트럼프", ["trump", "미국 대통령", "트럼프"]),
    ("ETF·수급", ["etf", "fund flow", "inflow", "outflow", "blackrock", "fidelity", "institutional buying"]),
    ("규제·정책", ["sec", "cftc", "regulation", "regulator", "law", "bill", "congress", "ban", "sanction", "법안", "규제", "과세", "세금", "당국"]),
    ("지정학", ["war", "iran", "israel", "ukraine", "russia", "china", "taiwan", "middle east", "geopolit", "전쟁", "중동", "지정학", "공습", "미사일", "제재"]),
    ("파생상품·청산", ["liquidation", "funding", "open interest", "options", "futures", "basis", "청산", "펀딩", "미결제약정", "선물"]),
    ("온체인·기관", ["whale", "wallet", "on-chain", "onchain", "exchange reserve", "exchange flow", "institution", "고래", "온체인", "거래소 유입", "거래소"]),
    ("스테이블코인", ["stablecoin", "usdt", "usdc", "depeg", "디페깅", "스테이블코인"]),
    ("X 발언", ["elon musk", "michael saylor", "jack dorsey", "x post", "twitter post", "x.com"]),
    ("주식·원자재", ["s&p 500", "nasdaq", "vix", "oil", "crude", "gold", "copper", "stocks", "원유", "금값", "증시", "급락", "급등"]),
    ("채굴", ["miner", "mining", "hashrate", "difficulty", "채굴", "해시레이트"]),
    ("거시경제", ["fed", "federal reserve", "inflation", "cpi", "ppi", "jobs", "yield", "dollar", "실업", "연준", "물가", "고용", "소비자"]),
    ("시장·가격", ["price", "rally", "crash", "market", "가격", "상승", "하락", "신고가", "신저가", "시가총액"]),
    ("이더리움·알트", ["ethereum", "ether", "solana", "xrp", "altcoin", "defi", "layer 2", "eth"]),
]

# Ordered by how directly it touches a resident's life.
# Terms are lower-case: callers match against lowered text (see classify_article).
THAI_RULES: list[tuple[str, list[str]]] = [
    ("비자·이민", ["visa", "immigration", "work permit", "residence permit", "permanent residence", "residence visa", "extension of stay", "90-day", "overstay", "visa run", "land border", "entry requirement", "비자", "이민", "체류", "워크퍼밋", "วีซ่า", "ตรวจคนเข้าเมือง", "ต่ออายุ",
                   "dtv", "ltr", "tm30", "90일 신고", "비자런", "이민국", "추방", "오버스테이", "무비자", "eta", "tdac", "ตม.", "ใบอนุญาตทำงาน"]),
    ("사고·재난", ["flood", "fire", "wildfire", "crash", "collision", "accident", "explosion", "earthquake", "storm", "drown", "collapse", "killed", "injured", "outbreak", "홍수", "화재", "사고", "폭발", "지진", "태풍", "붕", "사망", "부상", "น้ำท่วม", "ไฟไหม้", "อุบัติเหตุ", "แผ่นดินไหว", "พายุ", "ระเบิด",
                   "교통사고", "산사태", "추락", "총격", "범죄", "사기", "보이스피싱", "마약 단속", "치안", "경보", "scam", "police arrest", "ตำรวจจับ"]),
    ("태국 생활", ["bts", "mrt", "skytrain", "subway", "tollway", "expressway", "traffic", "water outage", "power outage", "blackout", "electricity", "water supply", "dust", "pm2.5", "air quality", "weather", "rain", "heat", "교통", "단수", "정전", "지하철", "미세먼지", "날씨", "폭우", "고속도로", "น้ำไม่ไหล", "ไฟฟ้าดับ", "ฝุ่น", "จราจร", "อากาศ",
                   "스카이트레인", "공항철도", "폭염", "전기요금", "수도요금", "통신", "ais", "true", "dtac", "은행", "프롬프트페이", "promptpay", "임대", "콘도", "병원", "학교", "국제학교", "운전면허", "소비세", "최저임금", "electricity tariff", "condo", "rent", "ค่าไฟ", "ฝุ่น pm2.5", "รถไฟฟ้า"]),
    ("태국 경제", ["baht", "thai economy", "gdp", "inflation", "set index", "bank of thailand", "bot ", "investment", "tax", "export", "tourism revenue", "minimum wage", "경제", "밧", "물가", "투자", "세금", "관세", "최저임금", "수출", "เศรษฐกิจ", "บาท", "ภาษี", "ลงทุน", "เงินเฟ้อ", "ค่าแรง",
                   "바트", "환율", "bot", "중앙은행", "금리", "인플레이션", "부동산", "증시", "set", "boi", "투자청", "고용", "고령화", "세수", "เงินบาท", "ธปท."]),
    ("태국 정치·사회", ["government", "prime minister", "parliament", "senate", "election", "protest", "constitution", "court", "police", "corruption", "party", "cabinet", "정치", "정부", "총리", "의회", "선거", "시위", "경찰", "부패", "탄핵", "รัฐบาล", "นายกรัฐมนตรี", "สภา", "เลือกตั้ง", "ตำรวจ", "ทุจริต",
                   "내각", "국회", "법원", "국경", "법안", "รัฐสภา"]),
    ("태국 관광", ["tourist", "tourism", "hotel", "resort", "travel", "flight", "airport", "songkran", "full moon", "관광", "여행", "호텔", "공항", "항공", "축제", "ท่องเที่ยว", "นักท่องเที่ยว", "โรงแรม", "สนามบิน",
                   "수완나품", "돈므앙", "노선", "푸켓", "치앙마이", "파타야", "크라비", "코사무이", "송크란", "러이끄라통", "입국세", "리조트", "관광객", "suvarnabhumi", "don mueang", "tat", "สุวรรณภูมิ"]),
    ("태국 보건", ["hospital", "health", "dengue", "influenza", "vaccine", "disease", "clinic", "insurance", "medical", "보건", "병원", "의료", "질병", "독감", "백신", "보험", "โรงพยาบาล", "สุขภาพ", "ไข้เลือดออก", "วัคซีน", "ประกัน",
                   "뎅기열", "코로나", "식중독", "보건부", "공중보건", "flu", "ministry of public health", "สาธารณสุข"]),
]

# A generic visa or immigration story belongs in the Thai section only when the text also names
# Thailand or a Thai place. Latin terms use the shared whole-word rule; Korean and Thai stay substrings.
THAI_CONTEXT_REQUIRED: dict[str, tuple[str, ...]] = {
    "비자·이민": (
        "thailand", "thai", "bangkok", "phuket", "chiang mai", "pattaya", "samui",
        "태국", "방콕", "푸껫", "푸켓", "치앙마이", "파타야", "사무이", "코사무이",
        "ประเทศไทย", "ไทย", "กรุงเทพ", "ภูเก็ต", "เชียงใหม่", "พัทยา", "สมุย",
        # Inherently Thai instruments/abbreviations: the term itself is the context,
        # so a plain "DTV 비자 안내" headline is not dropped for lacking the word 태국.
        "dtv", "tm30", "tdac", "ltr", "90일 신고", "ตม.",
    ),
}

GENERIC_CATEGORY = "일반"


def term_hits(text: str, term: str) -> bool:
    """Match a category keyword: whole-word for the ambiguous ones, substring otherwise."""
    import re
    term = term.strip()
    if not term:
        return False
    if term in BOUNDARY_TERMS:
        return re.search(r"\b" + re.escape(term) + r"s?\b", text) is not None
    return term in text


def is_latin_term(term: str) -> bool:
    """True when every character is Latin/punctuation/digit - i.e. the term has word breaks.

    Korean and Thai runs have no reliable word breaks, so a boundary rule cannot be applied to
    them; a mixed term is treated as one of those, because it contains one.
    """
    return all(ord(char) < 0x2E80 for char in term)


# Only curated, unambiguous event-name equivalents. Ordinary typed searches are unchanged.
TREND_ALIASES = {
    "trump": ("trump", "트럼프", "ทรัมป์"),
    "bitcoin": ("bitcoin", "비트코인", "บิตคอยน์"),
}


def text_matches(text: str, needle: str) -> bool:
    """The one rule for a term the reader typed, shared by the server and the page script.

    A Latin term matches as a whole word (with the optional plural s the taxonomy already uses), so
    "AI" stops matching "said" and "Thailand". Measured: 'ai' as a plain substring matched 3,720
    rows in one window where the whole word matched 599. A Korean or Thai term stays a substring:
    their writing has no spaces between words, so a boundary test would drop real matches.

    A multi-word phrase is matched as a phrase, with boundaries only at its ends - the trend strip
    only offers a phrase when it appears joined in the title, because a clicked term that is not
    literally there returns nothing.
    """
    import re
    text = str(text or "").lower()
    needle = str(needle or "").strip().lower()
    if not needle:
        return False
    if needle.startswith("trend:"):
        aliases = TREND_ALIASES.get(needle[6:])
        return bool(aliases) and any(text_matches(text, alias) for alias in aliases)
    if not is_latin_term(needle):
        return needle in text
    body = re.escape(needle)
    tail = "s?" if " " not in needle else ""
    return re.search(r"(?<![a-z0-9])" + body + tail + r"(?![a-z0-9])", text) is not None


def match_all(text: str, rules: list[tuple[str, list[str]]]) -> list[str]:
    """Every matching category, in the table's priority order. Empty when nothing matches."""
    matched = []
    for name, terms in rules:
        if not any(term_hits(text, term) for term in terms):
            continue
        context_terms = THAI_CONTEXT_REQUIRED.get(name, ())
        if context_terms and not any(text_matches(text, term) for term in context_terms):
            continue
        matched.append(name)
    return matched


def rules_for(region: str, thai_region: str) -> list[tuple[str, list[str]]]:
    return THAI_RULES if region == thai_region else GLOBAL_RULES


def classify_categories(title=None, summary: str = "", *, region=None, thai_region: str = "태국",
                        text: str | None = None) -> list[str]:
    """All matching categories for one article, in Thai-table priority order (or [GENERIC])."""
    if isinstance(title, dict):
        body = text if text is not None else " ".join(
            str(title.get(key) or "") for key in ("title", "summary", "source"))
    else:
        body = text if text is not None else f"{title or ''} {summary or ''}"
    rules = rules_for(region, thai_region) if region is not None else THAI_RULES
    return match_all(str(body).lower(), rules) or [GENERIC_CATEGORY]


def classify_article(title=None, summary: str = "", source: str = "", link: str = "",
                     *, region=None, thai_region: str = "태국", text: str | None = None) -> str:
    """First matching category for a Thai article, or GENERIC_CATEGORY.

    Pure helper wrapping the same match_all/rules_for path the dashboard uses, so
    collectors and the Thai filter cannot drift apart. `source`/`link` are accepted
    for symmetry with is_thai_noise_article; classification itself uses title+summary.
    """
    if isinstance(title, dict):
        return classify_categories(title, region=region, thai_region=thai_region, text=text)[0]
    return classify_categories(title, summary, region=region, thai_region=thai_region, text=text)[0]


# --- Thai non-resident noise -------------------------------------------------
# Deliberately narrow, combination-based rules (a source/domain match plus the
# offending content, or two content markers together). A current-news article
# that merely mentions Britannica/Wikipedia/Vietnam in passing must stay False.

_ENCYCLOPEDIA_MARKERS = (
    "britannica", "브리태니커", "wikipedia.org", "wikimedia.org", "위키백과", "history.com",
)
_ENCYCLOPEDIA_SUFFIX_NAMES = ("britannica", "브리태니커", "wikipedia", "위키백과", "history.com")

_FOREIGN_NAVY_MARKERS = (
    "royal navy of oman", "royal oman navy", "oman navy",
    "오만 왕립 해군", "오만 왕립해군", "오만 해군",
)
_VESSEL_MARKERS = (
    "lcm", "landing craft", "vessel", "warship", "선박 명명", "함정 명명", "군함 명명", "선박을 명명",
)
_VESSEL_NAMING_MARKERS = ("naming", "named", "명명")

_VIETNAM_PROMO_MARKERS = (
    "vietnamplus", "vietnam+", "vietnam.vn", "vietnamnet", "baoquocte",
)
_CEREMONIAL_FRIENDSHIP_MARKERS = (
    "문화유산 우정", "문화 유산", "문화유산", "우정 엮다", "우정", "의전성 친선", "친선",
    "cultural heritage", "friendship", "ceremonial",
)

# --- Explicit advertisements / advertorials / travel-package spam ------------
_EXPLICIT_AD_TAGS = (
    "[advertorial]", "(advertorial)", "[sponsored]", "(sponsored)",
    "[광고 기사]", "[광고성 기사]", "[유료광고]", "[유료 광고]", "[광고]", "[협찬]",
    "[pr]", "ข่าวประชาสัมพันธ์", "sponsored content", "paid post",
)
_AD_SPAM_PUBLISHERS = (
    "판다랭크", "pandarank",
)
_PACKAGE_AD_MARKERS = (
    "노팁/노옵션", "노팁·노옵션", "노팁 노옵션", "노팁/노쇼핑", "노쇼핑/노옵션",
    "상당혜택", "상당 혜택", "1타 특강",
)
_GOLF_MARKERS = (
    "골프장", "골프 딜", "골프투어", "라운드", "라운딩", "그린피",
    "golf course", "green fee", "golf deal", "สนามกอล์ฟ", "ออกรอบ", "กรีนฟี",
)
_PROMO_MARKERS = (
    "프로모션", "특가", "딜 제안", "평일 요금", "할인 캠페인",
    "promotion", "flash sale", "special deal", "โปรโมชั่น", "โปรฯ", "ดีล",
)
_BLACK_FRIDAY_DEAL_MARKERS = (
    "블랙 프라이데이 특가", "블랙프라이데이 특가", "블랙 프라이데이 항공권 특가",
    "블랙프라이데이 항공권 특가", "black friday deal", "black friday sale",
    "black friday flight deal", "black friday promo",
)
_GOV_NEWS_EXEMPT_MARKERS = (
    "정부", "태국관광청", "경찰", "체포", "검거", "사기", "보상판매", "법안", "내각",
    "government", "police", "arrest", "scam", "fraud", "รัฐบาล", "ตำรวจ", "จับกุม",
)


def _mentions_publisher_suffix(title_lower: str, names: tuple[str, ...]) -> bool:
    return any(sep + name in title_lower
               for name in names for sep in ("- ", "| ", "– ", "— ", ": "))


def is_thai_noise_article(title=None, summary: str = "", source: str = "", link: str = "") -> bool:
    """True only for definite non-resident noise in the Thai feed.

    Blocks exactly three shapes: encyclopaedia/history-education publishers
    (Britannica/Wikipedia/History.com by source, domain, or title suffix),
    foreign-navy vessel naming/delivery publicity unrelated to Thai residents
    (e.g. LCM vessels for the Royal Navy of Oman), and foreign state-promotional
    ceremonial-friendship items (e.g. VietnamPlus cultural-heritage pieces).
    Everything else is False, so Thai news is never dropped on a passing mention.
    """
    if isinstance(title, dict):
        summary = str(title.get("summary") or summary)
        source = str(title.get("original_source") or title.get("source") or source)
        link = str(title.get("link") or link)
        title = title.get("title") or ""
    title_text = str(title or "").lower()
    body_text = f"{title_text} {summary or ''}".lower()
    publisher_text = f"{source or ''} {link or ''}".lower()

    # 1. Encyclopaedia / history-education publisher.
    if any(marker in publisher_text for marker in _ENCYCLOPEDIA_MARKERS):
        return True
    if _mentions_publisher_suffix(title_text, _ENCYCLOPEDIA_SUFFIX_NAMES):
        return True

    # 2. Foreign navy / defence-export vessel publicity (Thai Navy news is exempt:
    # only the named foreign navies and LCM-style naming combinations qualify).
    has_foreign_navy = any(marker in body_text for marker in _FOREIGN_NAVY_MARKERS)
    has_vessel = any(marker in body_text for marker in _VESSEL_MARKERS)
    if has_foreign_navy and has_vessel:
        return True
    if ("lcm" in body_text and ("vessel" in body_text or "landing craft" in body_text)
            and any(marker in body_text for marker in _VESSEL_NAMING_MARKERS)):
        return True

    # 3. Other-country promotional outlet + ceremonial-friendship content.
    is_vietnam_promo = (
        any(marker in publisher_text for marker in _VIETNAM_PROMO_MARKERS)
        or _mentions_publisher_suffix(title_text, ("vietnam+", "vietnamplus", "vietnam.vn"))
    )
    if is_vietnam_promo and any(marker in body_text for marker in _CEREMONIAL_FRIENDSHIP_MARKERS):
        return True

    # 4. Explicit advertorials, sponsored posts, travel-package / golf / sale ads.
    if any(tag in title_text for tag in _EXPLICIT_AD_TAGS):
        return True
    if any(pub in publisher_text for pub in _AD_SPAM_PUBLISHERS) or _mentions_publisher_suffix(title_text, _AD_SPAM_PUBLISHERS):
        return True
    if any(marker in body_text for marker in _PACKAGE_AD_MARKERS):
        return True
    if any(marker in body_text for marker in _BLACK_FRIDAY_DEAL_MARKERS):
        return True
    if "특가 모음" in title_text and any(k in title_text for k in ("항공권", "호텔", "리조트", "여행", "투어")):
        return True
    if ("노랑풍선" in title_text or "하나투어" in title_text or "모두투어" in title_text or "참좋은여행" in title_text) and any(k in title_text for k in ("프로모션", "특가", "할인", "기획전")):
        return True
    if any(g in body_text for g in _GOLF_MARKERS) and any(p in body_text for p in _PROMO_MARKERS):
        if not any(exempt in body_text for exempt in _GOV_NEWS_EXEMPT_MARKERS):
            return True
    return False


def valid_names() -> set[str]:
    return ({GENERIC_CATEGORY}
            | {name for name, _ in GLOBAL_RULES}
            | {name for name, _ in THAI_RULES})


def retire(name: str) -> str:
    """Map a name the table no longer offers onto the axis that replaced it.

    Renaming a combined category (유동성·금리 -> 금리, 미국 정책·트럼프 -> 미국 정책 + 트럼프) leaves
    that name behind in every row stored before the change, in a published file merged forward, and
    in any cache. A renamed name is recognised by its parts: a combined name whose words include a
    current axis belongs to that axis. Nothing is hard-coded, so the next rename is covered too, and
    an unrecognised name is left alone rather than guessed at.
    """
    name = str(name or "").strip()
    if not name or name in valid_names():
        return name
    for part in name.split("·"):
        part = part.strip()
        if part in valid_names():
            return part
    return name


def detect_lang(text: str) -> str:
    """Dominant script of a piece of article text: "ko", "th", "en", or "" when there is no letter.

    Used as the lang attribute on a card so a browser translates the right language. The value is
    per element, not per card: 2% of stored rows have a headline in one language and a summary in
    another (measured: 9 of 400), and one lang for both makes the translator flip the wrong half.
    """
    ko = th = latin = 0
    for char in text or "":
        code = ord(char)
        if 0xAC00 <= code <= 0xD7A3:
            ko += 1
        elif 0x0E00 <= code <= 0x0E7F:
            th += 1
        elif char.isalpha():
            latin += 1
    if not (ko or th or latin):
        return ""
    if th >= ko and th >= latin:
        return "th"
    return "ko" if ko > latin else "en"


def join_categories(names: list[str]) -> str:
    """Store the list in one column with commas.

    No stored category value contains a comma (checked in tests/test_categories.py), so a
    comma-joined string can be matched with a delimiter-safe LIKE instead of a substring one.
    """
    return ",".join(names)


def split_categories(stored: str | list | None, fallback: str | None = None) -> list[str]:
    """Read the column back into a list, tolerating rows written before the column existed.

    Accepts the stored comma-joined string *or* a list that has already been split. The DB layer
    hands callers a list, while a row read straight out of the table is a string, and a helper that
    accepted only the string turned the list into its own repr (a card whose chip read "['일반']"
    instead of 일반).

    Each name is passed through retire(), so a name from before a rename is normalised wherever it
    is read: a stored row, a published file merged forward, or a browser cache.
    """
    if isinstance(stored, (list, tuple)):
        names = [str(name) for name in stored if name]
    else:
        names = [part for part in str(stored or "").split(",") if part]
    if not names:
        names = [str(fallback)] if fallback else [GENERIC_CATEGORY]
    out: list[str] = []
    for name in names:
        current = retire(name)
        if current and current not in out:
            out.append(current)
    return out or [GENERIC_CATEGORY]
