#!/usr/bin/env python3
"""에셋마스터 텔레그램 뉴스 봇 (제목 + 링크만 기계적으로 발행, AI 요약 없음).

- RSS 피드에서 새 기사만 골라 텔레그램 Bot API sendMessage로 전송
- 중복 판정 1차 기준: 제목 정규화 후 유사도(0.8 이상이면 중복), 최근 24시간 게시분과 비교
- 링크 해시는 보조 수단
- 평일 07:00~17:00 (KST) 에만 발행
- 미국 매체(CNBC) 기사는 밤사이 것까지 모아 한국어 번역 제목으로 함께 발행
"""

import difflib
import hashlib
import json
from html import escape as html_escape
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

KST = timezone(timedelta(hours=9))

CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "-1002159660012")
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
STATE_PATH = os.environ.get("STATE_PATH", "state/seen.json")

# 발행 창: 평일(월~금) 07:00 이상 17:00 미만 (KST)
WINDOW_START_HOUR = 7
WINDOW_END_HOUR = 17
WINDOW_WEEKDAYS = {0, 1, 2, 3, 4}  # 월~금

# 한국 증시 휴장일 (KST 날짜 YYYY-MM-DD) — 이 날은 발행 창이어도 발행하지 않는다
KRX_HOLIDAYS = {
    "2026-12-31",  # 연말 휴장
    "2027-01-01",  # 신정
}

FRESHNESS_MINUTES = 30       # 발행 후 30분이 지난 기사는 건너뛴다
FUTURE_TOLERANCE_MINUTES = 10  # 미래 시각으로 찍힌 기사 허용 범위
DEDUP_HOURS = 24             # 중복 비교 대상: 최근 24시간 게시분
DEDUP_RATIO = 0.80           # 제목 유사도 이 값 이상이면 중복
MAX_MESSAGES_PER_RUN = int(os.environ.get("MAX_MESSAGES_PER_RUN", "5"))
US_MAX_MESSAGES_PER_RUN = int(os.environ.get("US_MAX_MESSAGES_PER_RUN", "3"))
US_INTERVAL_MINUTES = int(os.environ.get("US_INTERVAL_MINUTES", "30"))  # 미국 묶음은 30분에 한 번만
US_INTERVAL_MINUTES_EFFECTIVE = max(US_INTERVAL_MINUTES - 4, 5)
US_FRESHNESS_HOURS = 12      # 미국장은 밤에 움직이므로 밤사이 기사를 아침에 모아 보낸다
SEND_INTERVAL_SEC = 60       # 한 실행에서 여러 건이면 1분에 1건
STATE_KEEP = 500             # state에 보관할 최근 게시 기록 수

DRY_RUN = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# name: (feed url, short label)
FEEDS = {
    "yonhap_market": ("https://www.yna.co.kr/rss/market.xml", "연합뉴스 마켓+"),
    "asiae_stock": ("https://www.asiae.co.kr/rss/stock.htm", "아시아경제 증권"),
    "yonhap_economy": ("https://www.yna.co.kr/rss/economy.xml", "연합뉴스 경제"),
    "mk_economy": ("https://www.mk.co.kr/rss/30100041/", "매일경제 경제"),
    "donga_economy": ("https://rss.donga.com/economy.xml", "동아일보 경제"),
    "chosun_economy": ("https://www.chosun.com/arc/outboundfeeds/rss/category/economy/?outputType=xml",
                       "조선일보 경제"),
    "cnbc_markets": ("https://www.cnbc.com/id/20910258/device/rss/rss.html", "CNBC 마켓"),
    "cnbc_top": ("https://www.cnbc.com/id/100003114/device/rss/rss.html", "CNBC 톱뉴스"),
}

# 영어 피드 — 발행 전에 제목을 한국어로 번역한다
US_FEEDS = {"cnbc_markets", "cnbc_top"}

# 제목에 등장하는 회사명만 붙인다. (표시명, 정규식 패턴들) — 오탐 방지용 lookahead 포함
COMPANIES = [
    ("삼성전자", ["삼성전자", "삼전"]),
    ("SK하이닉스", ["SK하이닉스", "SK하닉", "하이닉스"]),
    ("현대차", ["현대차", "현대자동차"]),
    ("기아", [r"기아차", r"기아(?!나|스)"]),
    ("현대모비스", ["현대모비스"]),
    ("NAVER", ["NAVER", "네이버"]),
    ("카카오", ["카카오"]),
    ("셀트리온", ["셀트리온"]),
    ("삼성바이오로직스", ["삼성바이오로직스", "삼바"]),
    ("삼성SDI", ["삼성SDI"]),
    ("삼성물산", ["삼성물산"]),
    ("삼성전기", ["삼성전기"]),
    ("LG에너지솔루션", ["LG에너지솔루션", "LG엔솔"]),
    ("LG화학", ["LG화학"]),
    ("LG전자", ["LG전자"]),
    ("POSCO홀딩스", ["POSCO홀딩스", "포스코홀딩스", "포스코", "POSCO"]),
    ("두산에너빌리티", ["두산에너빌리티"]),
    ("두산로보틱스", ["두산로보틱스"]),
    ("한화에어로스페이스", ["한화에어로스페이스", "한화에어로"]),
    ("HD현대중공업", ["HD현대중공업", "현대중공업"]),
    ("HD현대일렉트릭", ["HD현대일렉트릭", "현대일렉트릭"]),
    ("한국전력", ["한국전력", "한전"]),
    ("KB금융", ["KB금융"]),
    ("신한지주", ["신한지주", "신한금융"]),
    ("하나금융지주", ["하나금융지주", "하나금융"]),
    ("우리금융지주", ["우리금융지주", "우리금융"]),
    ("미래에셋증권", ["미래에셋증권"]),
    ("키움증권", ["키움증권"]),
    ("에코프로비엠", ["에코프로비엠"]),
    ("에코프로", ["에코프로"]),
    ("알테오젠", ["알테오젠"]),
    ("리가켐바이오", ["리가켐바이오"]),
    ("한미약품", ["한미약품"]),
    ("유한양행", ["유한양행"]),
    ("크래프톤", ["크래프톤"]),
    ("엔씨소프트", ["엔씨소프트", "NC소프트"]),
    ("넷마블", ["넷마블"]),
    ("하이브", [r"하이브(?!리드)"]),
    ("SK텔레콤", [r"SK텔레콤", r"SKT(?![A-Za-z])"]),
    ("KT", [r"KT(?![A-Za-z&가-힣])"]),
    ("현대건설", ["현대건설"]),
    ("대우건설", ["대우건설"]),
    ("한온시스템", ["한온시스템"]),
    ("CJ제일제당", [r"CJ제일제당"]),
]


_COMPILED = [(name, [re.compile(p) for p in pats]) for name, pats in COMPANIES]

# 미국 종목 — 영어 제목에서 잡아 한국어 이름으로 표기
US_COMPANIES = [
    ("엔비디아", [r"\bnvidia\b"]),
    ("테슬라", [r"\btesla\b"]),
    ("애플", [r"\bapple\b"]),
    ("마이크로소프트", [r"\bmicrosoft\b"]),
    ("아마존", [r"\bamazon\b"]),
    ("알파벳(구글)", [r"\balphabet\b", r"\bgoogle\b"]),
    ("메타", [r"\bmeta\b"]),
    ("브로드컴", [r"\bbroadcom\b"]),
    ("AMD", [r"\bamd\b"]),
    ("인텔", [r"\bintel\b"]),
    ("마이크론", [r"\bmicron\b"]),
    ("TSMC", [r"\btsmc\b", r"\btaiwan semiconductor\b"]),
    ("퀄컴", [r"\bqualcomm\b"]),
    ("팔란티어", [r"\bpalantir\b"]),
    ("넷플릭스", [r"\bnetflix\b"]),
    ("JP모건", [r"\bjpmorgan\b", r"\bj\.p\. morgan\b"]),
    ("골드만삭스", [r"\bgoldman\b"]),
    ("보잉", [r"\bboeing\b"]),
    ("월마트", [r"\bwalmart\b"]),
    ("벼크셔해서웨이", [r"\bberkshire\b"]),
    ("코인베이스", [r"\bcoinbase\b"]),
    ("오라클", [r"\boracle\b"]),
    ("세일즈포스", [r"\bsalesforce\b"]),
    ("스타벅스", [r"\bstarbucks\b"]),
    ("디즈니", [r"\bdisney\b"]),
    ("코스트코", [r"\bcostco\b"]),
    ("쉬바브", [r"\bcharles schwab\b"]),
]
_US_COMPILED = [(name, [re.compile(p, re.IGNORECASE) for p in pats]) for name, pats in US_COMPANIES]


def log(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- 시간 처리
def now_kst():
    return datetime.now(KST)


def in_window(now):
    return now.weekday() in WINDOW_WEEKDAYS and WINDOW_START_HOUR <= now.hour < WINDOW_END_HOUR


def parse_pubdate(text):
    if not text:
        return None
    s = text.strip()
    try:
        d = parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=KST)
        return d.astimezone(KST)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            d = datetime.strptime(s, fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=KST)
            return d.astimezone(KST)
        except Exception:
            continue
    return None


# ---------------------------------------------------------------- 제목 정규화
BRACKET_TAG = re.compile(r"^\s*[\[\(【〔<]\s*(?:속보|단독|종합|포토|영상|인터뷰|특징주|마켓|긴급|1보|2보|3보|속보치|사설|분석|표|그래픽|카드|Q&A)\s*[\]\)】〕>]\s*", re.UNICODE)
ANY_BRACKET_TAG = re.compile(r"[\[\(【〔<]\s*(?:속보|단독|종합|포토|영상|인터뷰|특징주|1보|2보|3보|속보치|그래픽|카드)\s*[\]\)】〕>]", re.UNICODE)
QUOTES = re.compile(r"[\"'“”‘’「」『』]", re.UNICODE)

# 회사명 표기 통일 (정규화 문자열에 적용)
ALIASES = [
    ("삼성전자", ["삼전"]),
    ("sk하이닉스", ["sk하닉", "하이닉스"]),
    ("lg에너지솔루션", ["lg엔솔"]),
    ("posco홀딩스", ["포스코홀딩스", "포스코"]),
    ("현대자동차", ["현대차"]),
    ("한국전력공사", ["한전"]),
]


def normalize_title(title):
    """유사도 비교용 정규화: 머리표/특수문자/공백 제거 + 회사명 통일."""
    t = unicodedata.normalize("NFKC", title or "")
    t = t.replace("\n", " ").replace("\t", " ")
    t = QUOTES.sub("", t)
    # 머리표 제거 (여러 개, 문자열 중간 포함)
    prev = None
    while prev != t:
        prev = t
        t = BRACKET_TAG.sub("", t)
        t = ANY_BRACKET_TAG.sub("", t)
    t = t.lower()
    for canonical, variants in ALIASES:
        for v in variants:
            t = t.replace(v, canonical)
    # 한글·영문·숫자만 남긴다
    t = re.sub(r"[^0-9a-z가-힣]", "", t)
    return t


def link_hash(link):
    return hashlib.sha1((link or "").strip().encode("utf-8")).hexdigest()[:16]


def title_similarity(a, b):
    """정규화된 제목 두 개의 유사도 (0~1)."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def is_duplicate(item, history, batch_norms):
    """중복이면 (True, 이유) 반환. 1차 기준은 제목, 링크 해시는 보조."""
    norm = item["norm"]
    h = item["hash"]
    # 1) 링크 해시 (보조 수단)
    for rec in history:
        if rec.get("h") == h:
            return True, f"링크 중복({h})"
    # 2) 제목 유사도 (1차 기준) — 최근 24시간 게시분
    for rec in history:
        ratio = title_similarity(norm, rec.get("t", ""))
        if ratio >= DEDUP_RATIO:
            return True, f"제목 유사도 {ratio:.2f} (기존: {rec.get('title','')[:40]})"
    # 3) 같은 실행 안의 다른 피드 기사와 비교
    for other_norm, other_title in batch_norms:
        ratio = title_similarity(norm, other_norm)
        if ratio >= DEDUP_RATIO:
            return True, f"동시 수집 중복 {ratio:.2f} (같은 실행: {other_title[:40]})"
    return False, ""


# ---------------------------------------------------------------- 필터
EXCLUDE_PATTERNS = [
    "부고", "인사말", "인사발령", "동정", "포토", "화보", "날씨", "운세",
    "기부", "봉사", "캠페인", "위촉", "협약식",
]
# [부산소식] [대구소식] 처럼 지역 소식 머리표가 붙은 연합뉴스 지역 기사
REGION_TAG = re.compile(r"^\[\s*[가-힣]{2,6}\s*소식\s*\]")
# 연합뉴스 지역 기사("부산 11월 고용률…") — '경기'는 다른 뜻이 많아 제외 목록에서 뺀다
REGION_PREFIX = re.compile(
    r"^(?:부산|대구|인천|광주|대전|울산|세종|충북|충남|전북|전남|경북|경남|강원|제주)\s")


def is_excluded(title):
    if REGION_TAG.search(title) or REGION_PREFIX.search(title):
        return True
    low = title.lower()
    for p in EXCLUDE_PATTERNS:
        if p.lower() in low:
            return True
    return False


# 주식·경제와 무관한 섹션 링크는 통째로 버린다
EXCLUDE_LINK_PATTERNS = ["/startup_story/"]


def is_excluded_link(link):
    low = (link or "").lower()
    return any(p in low for p in EXCLUDE_LINK_PATTERNS)


def detect_companies(title):
    found = []
    for name, patterns in _COMPILED:
        for p in patterns:
            if p.search(title):
                if name not in found:
                    found.append(name)
                break
    # '기아'가 '기아차'와 중복되거나 긴 이름에 포함된 경우 정리
    cleaned = []
    for name in found:
        if any(name != other and name in other for other in found):
            continue
        cleaned.append(name)
    return cleaned


# ---------------------------------------------------------------- RSS 수집
def fetch_feed(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def translate_ko(text):
    """영어 제목을 한국어로 바꾼다. 실패하면 None."""
    if not text:
        return None
    q = urllib.parse.urlencode({"client": "gtx", "sl": "en", "tl": "ko", "dt": "t", "q": text})
    req = urllib.request.Request("https://translate.googleapis.com/translate_a/single?" + q,
                                 headers={"User-Agent": UA})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            out = "".join(seg[0] for seg in payload[0] if seg and seg[0])
            out = strip_html(out).strip()
            if out:
                return out
        except Exception as exc:
            log(f"[warn] 번역 실패({attempt + 1}): {exc}")
            time.sleep(2)
    return None


def detect_us_companies(title):
    found = []
    for name, patterns in _US_COMPILED:
        for p in patterns:
            if p.search(title):
                found.append(name)
                break
    return found


# 미국 뉴스는 '대형주·시장을 움직이는 것'만 고른다
US_MARKET_KEYWORDS = [
    "dow", "s&p", "nasdaq", "futures", "fed", "federal reserve", "fomc",
    "rate cut", "rate hike", "inflation", "cpi", "jobs report", "payrolls",
    "treasury", "yields", "tariff", "export control", "selloff", "sell-off",
    "rally", "wall street", "stock market", "big tech", "semiconductor",
    "bank of japan", "ecb", "oil prices", "bitcoin",
]
US_MOVE_KEYWORDS = [
    "surge", "soar", "jump", "skyrocket", "sink", "plunge", "tumble", "slump",
    "slide", "fall", "falls", "fell", "rise", "rises", "climb", "gain", "gains",
    "drop", "drops", "record high", "record low", "crash", "selloff",
    "beat", "beats", "miss", "misses", "guidance", "forecast", "earnings",
    "results", "layoff", "layoffs", "bankrupt", "acquisition", "merger", "buyout", "ipo",
    "halt", "halted", "recall", "lawsuit", "probe", "antitrust", "approval",
]
US_EXCLUDE = [
    "cramer", "price target", "upgrade", "downgrade", "rating", "top picks",
    "here's what", "how to invest", "401(k)", "retirement", "credit card",
    "personal finance", "health", "travel", "recipe",
]


def _kw(pattern):
    # 단어 경계로만 매칭한다 ("fed"가 "federal"에 걸리는 것을 막는다)
    return re.compile(r"(?<![a-z])" + pattern + r"(?![a-z])", re.IGNORECASE)


_US_MARKET_RE = [_kw(re.escape(k)) for k in US_MARKET_KEYWORDS]
_US_MOVE_RE = [_kw(re.escape(k)) for k in US_MOVE_KEYWORDS]
_US_EXCLUDE_RE = [_kw(re.escape(k)) for k in US_EXCLUDE]


def us_is_notable(title):
    if any(r.search(title) for r in _US_EXCLUDE_RE):
        return False
    if any(r.search(title) for r in _US_MARKET_RE):
        return True
    if detect_us_companies(title) and any(r.search(title) for r in _US_MOVE_RE):
        return True
    return False


def strip_html(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    text = (text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                .replace("&quot;", '"').replace("&#39;", "'").replace("&apos;", "'")
                .replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", text).strip()


def collect_items(now):
    items = []
    for key, (url, label) in FEEDS.items():
        try:
            raw = fetch_feed(url)
            root = ET.fromstring(raw)
        except Exception as exc:  # 피드 하나가 죽어도 나머지는 계속
            log(f"[warn] feed 실패 {label}: {exc}")
            continue
        count = 0
        for node in root.iter("item"):
            title = strip_html(node.findtext("title") or "")
            link = (node.findtext("link") or "").strip()
            pub = parse_pubdate(node.findtext("pubDate"))
            if not title or not link or not pub:
                continue
            is_us = key in US_FEEDS
            age_min = (now - pub).total_seconds() / 60.0
            if age_min > (US_FRESHNESS_HOURS * 60 if is_us else FRESHNESS_MINUTES):
                continue
            if age_min < -FUTURE_TOLERANCE_MINUTES:
                continue
            if is_excluded(title) or is_excluded_link(link):
                continue
            if is_us and not us_is_notable(title):
                continue
            items.append({
                "feed": label,
                "title": title,
                "link": link,
                "pub": pub,
                "hash": link_hash(link),
                "norm": normalize_title(title),
                "us": is_us,
            })
            count += 1
        log(f"[feed] {label}: 후보 {count}건")
    return items


# ---------------------------------------------------------------- state
def load_state():
    if not os.path.exists(STATE_PATH):
        return {"version": 2, "sent": []}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "sent" not in data:
            return {"version": 2, "sent": []}
        return data
    except Exception as exc:
        log(f"[warn] state 읽기 실패({exc}) — 빈 상태로 시작")
        return {"version": 2, "sent": []}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH) or ".", exist_ok=True)
    state["sent"] = state["sent"][-STATE_KEEP:]
    state["updated_at"] = now_kst().isoformat(timespec="seconds")
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def recent_history(state, now):
    cutoff = now - timedelta(hours=DEDUP_HOURS)
    out = []
    for rec in state.get("sent", []):
        try:
            at = datetime.fromisoformat(rec.get("at", ""))
            if at.tzinfo is None:
                at = at.replace(tzinfo=KST)
        except Exception:
            continue
        if at >= cutoff:
            out.append(rec)
    return out


# ---------------------------------------------------------------- 텔레그램
def esc(text):
    return html_escape(text or "", quote=False)


def build_message(item):
    if item.get("us"):
        ko = translate_ko(item["title"])
        label = esc(ko or item["title"])
        lines = [f'🇺🇸 <a href="{esc(item["link"])}">{label}</a>']
        if ko and ko != item["title"]:
            lines.append(esc(item["title"]))
        comps = detect_us_companies(item["title"])
        if comps:
            lines.append("관련종목: " + esc(", ".join(comps)))
        return "\n".join(lines)

    lines = [f'<a href="{esc(item["link"])}">{esc(item["title"])}</a>']
    comps = detect_companies(item["title"])
    if comps:
        lines.append("관련종목: " + esc(", ".join(comps)))
    return "\n".join(lines)


def send_message(text, retry=True):
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "false",
        "disable_notification": "false",
    }).encode("utf-8")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not payload.get("ok"):
            log(f"[telegram] 전송 실패: {payload.get('description')}")
            return None
        return payload["result"]["message_id"]
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(body)
        except Exception:
            payload = {}
        if exc.code == 429 and retry:
            wait = int(payload.get("parameters", {}).get("retry_after", 5) or 5)
            wait = min(wait, 30)
            log(f"[telegram] 429 rate limit — {wait}초 후 1회 재시도")
            time.sleep(wait)
            return send_message(text, retry=False)
        log(f"[telegram] HTTP {exc.code}: {payload.get('description', body[:200])}")
        return None
    except Exception as exc:
        if retry:
            log(f"[telegram] 오류({exc}) — 5초 후 1회 재시도")
            time.sleep(5)
            return send_message(text, retry=False)
        log(f"[telegram] 오류({exc}) — 포기")
        return None


# ---------------------------------------------------------------- main
def main():
    now = now_kst()
    log(f"[start] {now.isoformat(timespec='seconds')} KST (DRY_RUN={DRY_RUN}, MAX={MAX_MESSAGES_PER_RUN})")

    today = now.strftime("%Y-%m-%d")
    if today in KRX_HOLIDAYS:
        log(f"[skip] 휴장일({today}) — 종료")
        return 0

    if not in_window(now):
        log("[skip] 발행 창(평일 07:00~17:00 KST) 밖 — 종료")
        return 0

    if not BOT_TOKEN:
        log("[error] TELEGRAM_BOT_TOKEN 없음 — 종료")
        return 1

    state = load_state()
    history = recent_history(state, now)
    log(f"[state] 최근 24시간 게시 기록 {len(history)}건")

    candidates = collect_items(now)
    if not candidates:
        log("[done] 새 후보 없음")
        return 0

    kr = sorted([c for c in candidates if not c.get("us")], key=lambda x: x["pub"])
    us = sorted([c for c in candidates if c.get("us")], key=lambda x: x["pub"])

    # 미국 묶음은 30분에 한 번만 내보낸다 (10분 회차 중 3회에 1회)
    last_us = state.get("last_us_at")
    if us and last_us:
        try:
            gap = (now - datetime.fromisoformat(last_us)).total_seconds() / 60.0
        except ValueError:
            gap = US_INTERVAL_MINUTES
        if gap < US_INTERVAL_MINUTES_EFFECTIVE:
            log(f"[us] 마지막 발행 {gap:.0f}분 전 — 다음 30분 회차까지 미국 뉴스 보류")
            us = []
    if len(kr) > MAX_MESSAGES_PER_RUN:
        log(f"[limit] 국내 후보 {len(kr)}건 중 최신 {MAX_MESSAGES_PER_RUN}건만 발행")
        kr = kr[-MAX_MESSAGES_PER_RUN:]
    if len(us) > US_MAX_MESSAGES_PER_RUN:
        log(f"[limit] 미국 후보 {len(us)}건 중 최신 {US_MAX_MESSAGES_PER_RUN}건만 발행")
        us = us[-US_MAX_MESSAGES_PER_RUN:]
    candidates = sorted(kr + us, key=lambda x: x["pub"])

    sent_this_run = []
    batch_norms = []  # (norm, title)
    skipped = 0
    failures = 0

    for idx, item in enumerate(candidates):
        dup, reason = is_duplicate(item, history + sent_this_run, batch_norms)
        if dup:
            log(f"[dup] {item['title'][:60]} — {reason}")
            skipped += 1
            continue

        text = build_message(item)
        if DRY_RUN:
            log(f"[dry-run] 발행 예정:\n{text}\n---")
            sent_this_run.append({"h": item["hash"], "t": item["norm"],
                                  "title": item["title"], "at": now.isoformat(timespec="seconds"),
                                  "link": item["link"], "msg_id": None, "feed": item["feed"]})
            batch_norms.append((item["norm"], item["title"]))
            continue

        if sent_this_run:
            time.sleep(SEND_INTERVAL_SEC)

        msg_id = send_message(text)
        if msg_id is None:
            failures += 1
            # 연속 실패면 조용히 종료
            log("[stop] 전송 실패 — 이번 실행 종료")
            break

        sent_at = now_kst()
        rec = {"h": item["hash"], "t": item["norm"], "title": item["title"],
               "at": sent_at.isoformat(timespec="seconds"), "link": item["link"],
               "msg_id": msg_id, "feed": item["feed"]}
        state["sent"].append(rec)
        sent_this_run.append(rec)
        batch_norms.append((item["norm"], item["title"]))
        save_state(state)
        log(f"[sent] msg_id={msg_id} {sent_at.isoformat(timespec='seconds')} {item['title'][:60]}")
        log(f"        https://t.me/asset_master2/{msg_id}")

    if not DRY_RUN and any(r.get("feed") in {FEEDS[k][1] for k in US_FEEDS} for r in sent_this_run):
        state["last_us_at"] = now_kst().isoformat(timespec="seconds")
        save_state(state)

    if not DRY_RUN and sent_this_run:
        save_state(state)

    log(f"[done] 발행 {len(sent_this_run)}건 / 중복 제외 {skipped}건 / 실패 {failures}건")
    return 0


if __name__ == "__main__":
    sys.exit(main())
