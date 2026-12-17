"""
네이버 공식 API 클라이언트

1) 네이버 검색광고 API (keywordstool)
   - 월간 PC/모바일 검색량, 클릭수, 클릭률, 광고 경쟁정도, 연관 키워드
   - 발급: https://searchad.naver.com → 도구 → API 사용 관리
2) 네이버 검색 API (블로그/카페 검색)
   - 블로그/카페 누적 문서 수, 최근 발행 글 날짜
   - 발급: 네이버 클라우드 플랫폼 콘솔 → NAVER API HUB → Application 등록
     (2026-07-31부터 개발자센터 신규 발급 중단. 기존 개발자센터 키도 provider="developers"로 사용 가능)
3) 검색어 트렌드 API - 선택 (같은 Application 에 추가)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import requests

TIMEOUT = 15

# ---------------------------------------------------------------------------
# 조회 결과 저장 (6시간) — 같은 키워드의 검색량·발행량을 탭마다 다시 조회하지 않도록.
# app.py 가 이 모듈을 매번 다시 읽어도(importlib.reload) 저장한 값이 사라지지 않게 globals() 에서 이어받는다.
# 테스트에서는 USE_CACHE = False 로 끈다.
# ---------------------------------------------------------------------------
USE_CACHE = True
CACHE_TTL = 6 * 3600
_CACHE: dict = globals().get("_CACHE") or {}        # 검색 API (작은 값, 최대 4,000개)
_KW_CACHE: dict = globals().get("_KW_CACHE") or {}  # 검색광고 연관 키워드 (큰 값, 최대 400개)
_LOCK = globals().get("_LOCK") or threading.Lock()
# 검색 API 동시 요청 수 제한 (너무 많이 몰리면 429 오류)
_HTTP_SLOTS = globals().get("_HTTP_SLOTS") or threading.BoundedSemaphore(12)


def _remember(store: dict, key, fn, limit: int):
    if not USE_CACHE:
        return fn()
    hit = store.get(key)
    now = time.time()
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1]
    val = fn()  # 오류가 나면 저장하지 않는다
    with _LOCK:
        store[key] = (now, val)
        if len(store) > limit:
            for old in sorted(store, key=lambda k: store[k][0])[: len(store) // 5]:
                store.pop(old, None)
    return val


def clear_cache() -> None:
    _CACHE.clear()
    _KW_CACHE.clear()


_KEEP = ("title", "description", "link", "postdate", "bloggername", "category", "address", "roadAddress", "mapx", "mapy")


def _to_int(value) -> int:
    """검색광고 API는 검색량이 적으면 '< 10' 문자열을 준다 → 5로 간주."""
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        v = value.replace(",", "").strip()
        if v.startswith("<"):
            return 5
        try:
            return int(float(v))
        except ValueError:
            return 0
    return 0


def _to_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------------------
# 1. 검색광고 API
# ---------------------------------------------------------------------------
class SearchAdClient:
    BASE_URL = "https://api.searchad.naver.com"

    def __init__(self, api_key: str, secret_key: str, customer_id: str, session=None):
        self.api_key = api_key
        self.secret_key = secret_key
        self.customer_id = str(customer_id)
        self.session = session or requests.Session()

    def _headers(self, method: str, uri: str) -> dict:
        ts = str(int(time.time() * 1000))
        message = f"{ts}.{method}.{uri}"
        sig = hmac.new(self.secret_key.encode(), message.encode(), hashlib.sha256).digest()
        return {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Timestamp": ts,
            "X-API-KEY": self.api_key,
            "X-Customer": self.customer_id,
            "X-Signature": base64.b64encode(sig).decode(),
        }

    def keyword_tool(self, hint_keywords: list[str]) -> list[dict]:
        """힌트 키워드(최대 5개)로 연관 키워드 + 월간 검색량 조회. (6시간 저장)"""
        # 검색광고 API는 키워드 안의 공백을 허용하지 않음
        hints = [k.replace(" ", "") for k in hint_keywords if k.strip()][:5]
        return [dict(r) for r in _remember(_KW_CACHE, ("kw", tuple(hints)), lambda: self._keyword_tool(hints), 400)]

    def _keyword_tool(self, hints: list[str]) -> list[dict]:
        uri = "/keywordstool"
        params = {"hintKeywords": ",".join(hints), "showDetail": "1"}
        for attempt in range(4):
            r = self.session.get(
                self.BASE_URL + uri, params=params, headers=self._headers("GET", uri), timeout=TIMEOUT
            )
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(1.0 * (attempt + 1))
                continue
            break
        if r.status_code != 200:
            raise RuntimeError(f"검색광고 API 오류 {r.status_code}: {r.text[:300]}")
        rows = []
        for item in r.json().get("keywordList", []):
            pc = _to_int(item.get("monthlyPcQcCnt"))
            mo = _to_int(item.get("monthlyMobileQcCnt"))
            rows.append(
                {
                    "키워드": item.get("relKeyword", ""),
                    "PC 검색량": pc,
                    "모바일 검색량": mo,
                    "월간 검색량": pc + mo,
                    "PC 클릭수": _to_float(item.get("monthlyAvePcClkCnt")),
                    "모바일 클릭수": _to_float(item.get("monthlyAveMobileClkCnt")),
                    "PC 클릭률(%)": _to_float(item.get("monthlyAvePcCtr")),
                    "모바일 클릭률(%)": _to_float(item.get("monthlyAveMobileCtr")),
                    "광고 노출수": _to_float(item.get("plAvgDepth")),
                    "광고 경쟁": item.get("compIdx", ""),
                }
            )
        return rows


# ---------------------------------------------------------------------------
# 2. 검색 API (블로그 / 카페)
# ---------------------------------------------------------------------------
class OpenApiClient:
    """
    provider="apihub"     : NAVER API HUB (네이버 클라우드 플랫폼) — 2026-07-31 이후 신규 발급은 여기서만 가능
    provider="developers" : 기존 네이버 개발자센터 키 (2027-06-30까지 동작)
    """

    ENDPOINTS = {
        "apihub": {
            "base": "https://naverapihub.apigw.ntruss.com",
            "blog": "/search/v1/blog",
            "cafearticle": "/search/v1/cafearticle",
            "local": "/search/v1/local",
            "trend": "/search-trend/v1/search",
            "id_header": "X-NCP-APIGW-API-KEY-ID",
            "secret_header": "X-NCP-APIGW-API-KEY",
        },
        "developers": {
            "base": "https://openapi.naver.com",
            "blog": "/v1/search/blog.json",
            "cafearticle": "/v1/search/cafearticle.json",
            "local": "/v1/search/local.json",
            "trend": "/v1/datalab/search",
            "id_header": "X-Naver-Client-Id",
            "secret_header": "X-Naver-Client-Secret",
        },
    }

    def __init__(self, client_id: str, client_secret: str, provider: str = "apihub", session=None):
        self.session = session or requests.Session()
        self.ep = self.ENDPOINTS.get(provider, self.ENDPOINTS["apihub"])
        self.headers = {
            self.ep["id_header"]: client_id.strip(),
            self.ep["secret_header"]: client_secret.strip(),
        }

    def _search(self, kind: str, query: str, display=1, start=1, sort="sim") -> dict:
        """검색 API 한 번 호출 (6시간 저장 · 필요한 칸만 남김)"""
        key = (self.ep["base"], kind, query, display, start, sort)
        return _remember(_CACHE, key, lambda: self._search_raw(kind, query, display, start, sort), 4000)

    def _search_raw(self, kind: str, query: str, display=1, start=1, sort="sim") -> dict:
        # 너무 빨리 부르면(429) 또는 일시 오류(5xx)면 잠깐 쉬었다가 최대 4번 다시 시도
        for attempt in range(5):
            try:
                with _HTTP_SLOTS:
                    r = self.session.get(
                        self.ep["base"] + self.ep[kind],
                        params={"query": query, "display": display, "start": start, "sort": sort},
                        headers=self.headers,
                        timeout=TIMEOUT,
                    )
            except requests.RequestException as e:
                if attempt == 4:
                    raise RuntimeError(f"검색 API 연결 오류: {e}")
                time.sleep(0.5 * (attempt + 1))
                continue
            if r.status_code == 200:
                j = r.json()
                keep = ("postdate",) if sort == "date" else _KEEP  # 날짜순은 작성일만 쓴다
                j["items"] = [{k: it[k] for k in keep if k in it} for it in j.get("items", [])]
                return j
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(0.6 * (attempt + 1))
                continue
            raise RuntimeError(f"검색 API 오류 {r.status_code}: {r.text[:300]}")

    def blog_total(self, query: str) -> int:
        return int(self._search("blog", query).get("total", 0))

    def cafe_total(self, query: str) -> int:
        return int(self._search("cafearticle", query).get("total", 0))

    def blog_items(self, query: str, display: int = 100) -> list[dict]:
        """정확도순 블로그 글(제목·요약). 업장 이름과 함께 자주 쓰이는 단어를 찾을 때 쓴다."""
        return self._search("blog", query, display=display).get("items", [])

    def local_search(self, query: str, display: int = 5) -> list[dict]:
        """
        지역(업장) 검색: 업장 이름, 업종(category 예: '음식점>양식'), 지번·도로명 주소.
        API HUB 에서는 Application 에 '검색 > 지역' 이 추가돼 있어야 한다. (최대 5개)
        """
        # 지역 검색의 정확도순은 'random' (블로그의 'sim' 을 보내면 오류)
        return self._search("local", query, display=min(display, 5), sort="random").get("items", [])

    def blog_recent_count(self, query: str, days: int = 30, max_pages: int = 10) -> tuple[int, bool]:
        """
        최근 N일 블로그 발행량.
        날짜순 100개씩 최대 1,000개까지 확인한다(API 한도). 첫 쪽이 모두 N일 안이면 다음 쪽들을 3개씩 동시에 받는다.
        1,000개가 모두 N일 이내면 발행 속도로 추정하고 is_estimate=True 를 돌려준다.
        """
        cutoff = date.today() - timedelta(days=days)

        def page(p: int) -> list[dict]:
            return self._search("blog", query, display=100, start=p * 100 + 1, sort="date").get("items", [])

        def scan(items: list[dict]) -> tuple[int, bool, date | None]:
            """(N일 안 글 수, 여기서 끝났는지, 가장 오래된 날짜)"""
            c, oldest = 0, None
            for it in items:
                try:
                    d = datetime.strptime(it.get("postdate", ""), "%Y%m%d").date()
                except ValueError:
                    continue
                if d < cutoff:
                    return c, True, oldest
                c += 1
                oldest = d
            return c, len(items) < 100, oldest

        first = page(0)
        if not first:  # 날짜순 첫 쪽이 비면 한 번 더 (저장해 둔 빈 결과는 쓰지 않음)
            first = self._search_raw("blog", query, display=100, start=1, sort="date").get("items", [])
        if not first:
            return 0, False
        c, stop, o = scan(first)
        if stop:
            return c, False
        # 글은 날짜순이라 'N일 안 글로 꽉 찬 쪽'은 앞쪽에만 있다 → 모든 쪽을 다 받지 않고
        # 띄엄띄엄(3·6·9쪽) 먼저 받아 끝나는 구간을 찾은 뒤 그 구간만 받는다. (쪽 10개 → 4~6개)
        got: dict[int, tuple[int, bool, date | None]] = {0: (c, stop, o)}
        last = max_pages - 1

        def fetch(ps: list[int]) -> None:
            ps = [p for p in ps if p not in got]
            if not ps:
                return
            with ThreadPoolExecutor(max_workers=len(ps)) as ex:
                for p, items in zip(ps, ex.map(page, ps)):
                    got[p] = scan(items) if items else (0, True, None)

        probes = sorted({p for p in (3, 6, last) if 0 < p <= last})
        fetch(probes)
        prev = 0
        for p in probes:
            if got[p][1]:  # 이 쪽에서 끝남 → prev+1 ~ p-1 사이만 더 받는다
                fetch(list(range(prev + 1, p)))
                break
            prev = p
        count, oldest = 0, None
        for p in range(max_pages):
            c, stop, o = got.get(p, (100, False, None))  # 사이의 받지 않은 쪽은 꽉 찬 쪽
            count, oldest = count + c, o or oldest
            if stop:
                return count, False
        # 1,000개를 다 봤는데도 N일 이내 → 발행 속도로 환산 (경과 시간을 소수 일 단위로)
        if oldest is None:
            return count, False
        elapsed = (datetime.now() - datetime.combine(oldest, datetime.min.time())).total_seconds() / 86400
        return int(count * days / max(elapsed, 0.25)), True

    def datalab_trend(self, keyword: str, months: int = 12, start: date | None = None,
                      end: date | None = None, unit: str = "month") -> list[dict]:
        """상대 검색량 추이(기간 내 최대값=100). unit: date | week | month"""
        end = end or date.today()
        start = start or (end - timedelta(days=months * 31))
        body = {
            "startDate": start.strftime("%Y-%m-%d"),
            "endDate": end.strftime("%Y-%m-%d"),
            "timeUnit": unit,
            "keywordGroups": [{"groupName": keyword, "keywords": [keyword]}],
        }
        r = self.session.post(
            self.ep["base"] + self.ep["trend"],
            json=body,
            headers={**self.headers, "Content-Type": "application/json"},
            timeout=TIMEOUT,
        )
        if r.status_code != 200:
            raise RuntimeError(f"검색어 트렌드 API 오류 {r.status_code}: {r.text[:300]}")
        results = r.json().get("results", [])
        return results[0].get("data", []) if results else []


# ---------------------------------------------------------------------------
# 3. 블로그 글 본문 (상위 글 분석용) — 검색 API 에는 본문이 없어서 글 화면(HTML)을 직접 받는다
# ---------------------------------------------------------------------------
_POST_CACHE: dict = globals().get("_POST_CACHE", {})


def blog_post_html(link: str, session=None) -> str:
    """'https://blog.naver.com/아이디/글번호' → 본문 HTML (네이버 블로그가 아니면 빈 문자열, 6시간 저장)"""
    import re
    m = re.search(r"blog\.naver\.com/([A-Za-z0-9_\-]+)/(\d+)", link or "") or \
        re.search(r"blogId=([A-Za-z0-9_\-]+).*?logNo=(\d+)", link or "")
    if not m:
        return ""
    url = f"https://blog.naver.com/PostView.naver?blogId={m.group(1)}&logNo={m.group(2)}&redirect=Dlog&widgetTypeCall=true"

    def get():
        r = (session or requests).get(url, timeout=TIMEOUT, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/131.0 Safari/537.36", "Referer": "https://blog.naver.com/"})
        if r.status_code != 200:
            raise RuntimeError(f"글을 열지 못했어요 ({r.status_code})")
        return r.text
    return _remember(_POST_CACHE, url, get, 60)
