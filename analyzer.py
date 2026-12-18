"""
분석 로직 (화면과 분리 — app.py / cli.py 가 함께 쓴다)

이 파일의 구성
  1) enrich_with_documents  키워드마다 '한 달 기준' 발행량·포화지수를 붙인다
  2) keyword_detail         키워드 하나의 상세(기본 정보 탭) — 검색량, 월 발행량, 이번 달 예상 검색량
  3) discover               🏆 황금 키워드 추천 — 연관 키워드 + 2단계 확장 + 비슷한 표현(근처·밥집…)
  4) discover_region        📍 지역 키워드 — 동네·명소 찾기(블로그 함께 언급으로 검증) + 다른 구·군 비교
  5) discover_place         🏪 업장 키워드 — 업장 이름으로 업종·동네·블로그 특징을 알아내 관련 키워드 추천
  6) run / expand_keywords  예전 방식(여러 시드 → 연관 키워드 표). cli.py 의 --legacy 에서 사용

핵심 지표 (블랙키위 방식, 모두 '한 달' 기준)
  월간 검색량  = PC + 모바일 (검색광고 API, 최근 30일)
  월 블로그 발행 = 최근 30일 새 블로그 글 수 (1,000건 넘으면 발행 속도로 추정 → '추정' 표시)
  월 카페 발행  = 카페 누적 글 × (블로그 최근 30일 ÷ 블로그 누적)  ※ 카페 검색엔 작성일이 없어 추정
  포화지수(%)  = 월 발행량 ÷ 월간 검색량 × 100   → 낮을수록 '찾는 사람은 많은데 글은 적은' 좋은 키워드
  추천점수     = 검색량 점수(50) + 경쟁 점수(50)
"""

from __future__ import annotations

import calendar
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from difflib import SequenceMatcher
from typing import Callable

import pandas as pd

from naver_api import OpenApiClient, SearchAdClient
from region import (GU_OWNERS, GENERIC, SIDO_ALIASES, _other_region_names, _short, extract_neighborhoods, keyword_forms, parse_region, region_label,
                    sibling_keywords)


def grade(saturation: float, recent_mode: bool) -> str:
    """포화지수 → 등급. 기준값은 config 성격이라 여기서 조정하면 된다."""
    # 최근 30일 기준: 검색량 대비 월 발행량 비율(%)
    # 누적 기준: 누적 문서가 검색량의 몇 배인지(%)라 기준을 크게 잡는다
    cuts = [10, 30, 70, 150] if recent_mode else [50, 200, 600, 2000]
    labels = ["🟢 매우좋음", "🟢 좋음", "🟡 보통", "🟠 나쁨", "🔴 매우나쁨"]
    for c, label in zip(cuts, labels):
        if saturation < c:
            return label
    return labels[-1]


def expand_keywords(ad: SearchAdClient, seeds: list[str]) -> pd.DataFrame:
    """시드 키워드 → 연관 키워드 + 검색량. 5개씩 나눠 호출."""
    rows: list[dict] = []
    for i in range(0, len(seeds), 5):
        rows.extend(ad.keyword_tool(seeds[i : i + 5]))
        time.sleep(0.2)
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    seed_set = {s.replace(" ", "") for s in seeds}
    df["시드"] = df["키워드"].isin(seed_set)
    return df.drop_duplicates("키워드").reset_index(drop=True)


# 누적 블로그 글이 이만큼 넘는데 최근 30일 글이 0이면 조회가 잘못된 것으로 본다
SUSPECT_TOTAL = 3000

SAT_EMOJI = {"매우 낮음": "🟢", "낮음": "🟢", "보통": "🟡", "높음": "🟠", "매우 높음": "🔴"}


def enrich_with_documents(
    api: OpenApiClient,
    df: pd.DataFrame,
    count_recent: bool = True,
    include_cafe: bool = True,
    workers: int = 12,
    progress: Callable[[int, int], None] | None = None,
) -> pd.DataFrame:
    """
    각 키워드에 '한 달 기준' 발행량과 포화지수를 붙인다 (블랙키위 방식).
    - 월 블로그 발행 : 최근 30일 동안 새로 올라온 블로그 글 수
    - 월 카페 발행   : 카페 누적 글 × (블로그 최근 30일 ÷ 블로그 누적) 으로 추정 (카페 검색엔 작성일이 없음)
    - 포화지수       : 월 발행량 ÷ 월간 검색량 × 100  (낮을수록 좋음)
    count_recent=False 면 예전 방식(누적 문서 수 기준)으로 빠르게 계산한다.
    """
    keywords = df["키워드"].tolist()
    results: dict[str, dict] = {}

    def work(kw: str) -> tuple[str, dict]:
        out = {"블로그 누적 발행량": None, "카페 누적 발행량": None, "월 블로그 발행": None, "추정": False}
        try:
            out["블로그 누적 발행량"] = api.blog_total(kw)
            if include_cafe:
                out["카페 누적 발행량"] = api.cafe_total(kw)
            if count_recent:
                n, est = api.blog_recent_count(kw)
                if n == 0 and (out["블로그 누적 발행량"] or 0) >= SUSPECT_TOTAL:
                    # 누적 글이 많은데 최근 30일 글이 0 → 날짜순 조회가 비어서 온 것 (0으로 두면 '경쟁 없음' 1위가 됨)
                    raise RuntimeError("최근 30일 글 수를 세지 못함")
                out["월 블로그 발행"], out["추정"] = n, est
        except Exception as e:  # 한 키워드 실패해도 계속
            out["오류"] = str(e)[:120]
        return kw, out

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (kw, out) in enumerate(ex.map(work, keywords), 1):
            results[kw] = out
            if progress:
                progress(i, len(keywords))

    extra = pd.DataFrame.from_dict(results, orient="index")
    if "오류" not in extra.columns:
        extra["오류"] = None
    df = df.join(extra, on="키워드")
    vol = df["월간 검색량"].clip(lower=1)
    btot = df["블로그 누적 발행량"].fillna(0)
    ctot = df["카페 누적 발행량"].fillna(0)

    if count_recent:
        # 날짜순 검색이 누적 문서 수보다 많게 나오는 경우가 있어 누적 수를 넘지 않게 자른다
        blog = df["월 블로그 발행"].fillna(0).clip(upper=btot)
        df["월 블로그 발행"] = blog.astype(int)
        # 카페 추정에 쓰는 '한 달 비율'은 최대 20%로 제한 (추정치가 터무니없이 커지는 것 방지)
        ratio = (blog / btot.where(btot > 0)).fillna(0).clip(upper=0.2)
        cafe = (ctot * ratio).round().astype(int)
        df["월 카페 발행"] = cafe
        df["월 전체 발행"] = (blog + cafe).astype(int)
        df["블로그 포화(%)"] = (blog / vol * 100).round(2)
        df["카페 포화(%)"] = (cafe / vol * 100).round(2)
        df["전체 포화(%)"] = (df["월 전체 발행"] / vol * 100).round(2)
        df["포화지수(%)"] = df["전체 포화(%)"]
        df["경쟁도"] = df["전체 포화(%)"].apply(lambda p: f"{SAT_EMOJI[sat_level(p)[0]]} {sat_level(p)[0]}")
        df["등급"] = df["경쟁도"]
    else:
        df["포화지수(%)"] = (btot / vol * 100).round(1)
        df["등급"] = df["포화지수(%)"].apply(lambda s: grade(s, False))
    df["총 클릭수"] = (df["PC 클릭수"] + df["모바일 클릭수"]).round(1)
    df["모바일 비중(%)"] = (df["모바일 검색량"] / vol * 100).round(0)
    return df


COLUMN_ORDER = [
    "등급", "키워드", "월간 검색량", "PC 검색량", "모바일 검색량", "모바일 비중(%)",
    "월 블로그 발행", "월 카페 발행", "월 전체 발행", "블로그 포화(%)", "카페 포화(%)", "전체 포화(%)",
    "블로그 누적 발행량", "카페 누적 발행량", "포화지수(%)",
    "총 클릭수", "PC 클릭률(%)", "모바일 클릭률(%)", "광고 경쟁", "광고 노출수", "시드", "오류",
]


def tidy(df: pd.DataFrame) -> pd.DataFrame:
    cols = [c for c in COLUMN_ORDER if c in df.columns]
    return df[cols]


def run(
    ad: SearchAdClient,
    api: OpenApiClient,
    seeds: list[str],
    min_volume: int = 100,
    max_keywords: int = 100,
    count_recent: bool = False,
    include_cafe: bool = True,
    progress=None,
) -> pd.DataFrame:
    df = expand_keywords(ad, seeds)
    if df.empty:
        return df
    # 문서 수 조회는 API 호출이 많으므로 검색량 상위 N개만
    df = df[(df["월간 검색량"] >= min_volume) | df["시드"]]
    df = df.sort_values(["시드", "월간 검색량"], ascending=[False, False]).head(max_keywords)
    df = enrich_with_documents(api, df, count_recent, include_cafe, progress=progress)
    return tidy(df.sort_values("포화지수(%)").reset_index(drop=True))


# ---------------------------------------------------------------------------
# 단일 키워드 상세 분석 (블랙키위 '기본 정보' 화면)
# ---------------------------------------------------------------------------

# 월간 발행량 ÷ 월간 검색량 × 100 기준 포화도 구간
SAT_LEVELS = [(10, "매우 낮음", "#12b886"), (30, "낮음", "#40c057"), (50, "보통", "#fab005"),
              (70, "높음", "#fd7e14"), (float("inf"), "매우 높음", "#fa5252")]
GRADE_BY_SAT = [(10, "A"), (30, "B"), (70, "C"), (150, "D"), (float("inf"), "E")]


def sat_level(p: float) -> tuple[str, str]:
    for cut, label, color in SAT_LEVELS:
        if p < cut:
            return label, color
    return SAT_LEVELS[-1][1:]


def keyword_grade(p: float) -> str:
    for cut, g in GRADE_BY_SAT:
        if p < cut:
            return g
    return "E"


def month_search_estimate(api: OpenApiClient, keyword: str, monthly_volume: int, today: date | None = None,
                          rows: list[dict] | None = None) -> dict:
    """
    데이터랩 일별 상대값(최근 60일)을 검색광고 API의 최근 30일 검색량에 맞춰 환산해
    '이번 달 어제까지 검색량'과 '이번 달 말 예상 검색량'을 구한다. (rows 를 미리 받아 왔으면 다시 조회하지 않음)
    """
    today = today or date.today()
    end = today - timedelta(days=1)
    start = end - timedelta(days=59)
    if rows is None:
        rows = api.datalab_trend(keyword, start=start, end=end, unit="date")
    ratio = {r["period"]: float(r["ratio"]) for r in rows}
    days = [end - timedelta(days=i) for i in range(60)]
    val = lambda d: ratio.get(d.strftime("%Y-%m-%d"), 0.0)
    last30 = sum(val(d) for d in days[:30])
    if last30 <= 0:
        return {"ok": False}
    scale = monthly_volume / last30
    month_days = [d for d in days if d.year == today.year and d.month == today.month]
    mtd = sum(val(d) for d in month_days) * scale
    avg7 = sum(val(d) for d in days[:7]) / 7 * scale
    dim = calendar.monthrange(today.year, today.month)[1]
    remaining = dim - len(month_days)
    projected = mtd + avg7 * remaining
    # 지난달 같은 기간 대비 증감
    prev_end = today.replace(day=1) - timedelta(days=1)
    prev_month_total = sum(val(d) for d in days if d.year == prev_end.year and d.month == prev_end.month) * scale
    prev_same = sum(val(d) for d in days if d.year == prev_end.year and d.month == prev_end.month
                    and d.day <= len(month_days)) * scale
    pct = lambda a, b: (a - b) / b * 100 if b else None
    return {
        "ok": True,
        "month": today.month,
        "upto_day": len(month_days),
        "days_in_month": dim,
        "mtd": int(mtd),
        "projected": int(projected),
        "mtd_change": pct(mtd, prev_same),
        "projected_change": pct(projected, prev_month_total),
        "daily": [{"날짜": d.strftime("%Y-%m-%d"), "검색량": round(val(d) * scale)} for d in reversed(days)],
    }


def keyword_detail(ad: SearchAdClient, api: OpenApiClient, keyword: str) -> dict:
    kw = keyword.replace(" ", "")
    # 검색량·블로그·카페·최근 글·트렌드를 한꺼번에 동시에 조회한다 (차례로 하면 기다리는 시간이 모두 더해짐)
    end = date.today() - timedelta(days=1)
    with ThreadPoolExecutor(max_workers=6) as ex:
        f_rel = ex.submit(ad.keyword_tool, [kw])
        f_bt, f_ct = ex.submit(api.blog_total, keyword), ex.submit(api.cafe_total, keyword)
        f_recent = ex.submit(api.blog_recent_count, keyword)
        f_daily = ex.submit(api.datalab_trend, keyword, start=end - timedelta(days=59), end=end, unit="date")
        f_month = ex.submit(api.datalab_trend, keyword, months=12, unit="month")
        f_probe = ex.submit(spacing_probe, api, keyword)
    related = f_rel.result()
    row = next((r for r in related if r["키워드"].replace(" ", "").lower() == kw.lower()), None)
    if row is None:
        row = {"키워드": keyword, "PC 검색량": 0, "모바일 검색량": 0, "월간 검색량": 0,
               "PC 클릭수": 0, "모바일 클릭수": 0, "PC 클릭률(%)": 0, "모바일 클릭률(%)": 0,
               "광고 노출수": 0, "광고 경쟁": "-"}
    vol = row["월간 검색량"]

    blog_total = f_bt.result()
    cafe_total = f_ct.result()
    blog_30, blog_est = f_recent.result()
    # 카페 검색 결과에는 작성일이 없어 → 블로그의 '최근 30일 비율'을 카페 누적량에 적용해 추정
    cafe_30 = int(cafe_total * blog_30 / blog_total) if blog_total else 0
    total_30 = blog_30 + cafe_30

    base = max(vol, 1)
    sat = {"블로그": blog_30 / base * 100, "카페": cafe_30 / base * 100, "전체": total_30 / base * 100}

    d = {
        "keyword": keyword, "row": row, "related": related,
        "blog_total": blog_total, "cafe_total": cafe_total,
        "blog_30": blog_30, "blog_est": blog_est, "cafe_30": cafe_30, "total_30": total_30,
        "sat": sat, "grade": keyword_grade(sat["전체"]),
        "mobile_share": row["모바일 검색량"] / base * 100,
        "clicks": row["PC 클릭수"] + row["모바일 클릭수"],
        "month": {"ok": False}, "trend": [], "trend_error": None,
        "spacing_test": f_probe.result(),
    }
    try:
        daily = f_daily.result()
        d["month"] = month_search_estimate(api, keyword, vol, rows=daily)
        d["trend"] = f_month.result()
    except Exception as e:  # 검색어 트렌드 API를 추가하지 않은 경우 등
        d["trend_error"] = str(e)[:200]
    return d


# ---------------------------------------------------------------------------
# 황금 키워드 자동 추천
# ---------------------------------------------------------------------------


def _norm(s: str) -> str:
    return s.replace(" ", "").lower()


def is_relevant(keyword: str, tokens: list[str], mode: str) -> bool:
    """mode: first(첫 단어=주제 포함) | all(모두 포함) | any(하나라도 포함) | none(거르지 않음)"""
    if mode == "none" or not tokens:
        return True
    k = _norm(keyword)
    if mode == "first":
        return _norm(tokens[0]) in k
    hits = [_norm(t) in k for t in tokens]
    return all(hits) if mode == "all" else any(hits)


RELAX_ORDER = ["all", "first", "any", "none"]


def split_tokens(query: str, related: list[str]) -> list[str]:
    """
    띄어쓰기가 없으면('팔공산맛집') 연관 키워드에 가장 많이 등장하는 앞/뒤 조각으로 나눈다 → ['팔공산', '맛집']
    """
    tokens = [t for t in query.split() if t]
    if len(tokens) > 1 or len(query.strip()) < 4:
        return tokens
    q = _norm(query)
    kws = [_norm(k) for k in related if _norm(k) != q]
    best, best_score = tokens, 0
    for i in range(2, len(q) - 1):
        a, b = q[:i], q[i:]
        ca, cb = sum(a in k for k in kws), sum(b in k for k in kws)
        if ca >= 2 and cb >= 2 and ca + cb > best_score:
            best, best_score = [a, b], ca + cb
    return best


def recommend_score(volume: float, saturation: float, recent_mode: bool) -> int:
    """
    추천점수(0~100) = 검색량 점수(최대 50) + 경쟁 점수(최대 50)
    - 검색량 점수: 1천=30, 1만=40, 10만 이상=50 (로그 비례)
    - 경쟁 점수 : 포화지수 0이면 50, 기준값(누적 200% / 30일 30%)이면 25, 높을수록 0에 가까움
    """
    vol_score = 50 * min(1.0, math.log10(max(volume, 1)) / 5)
    ref = 30 if recent_mode else 200
    comp_score = 50 / (1 + max(saturation, 0) / ref)
    return int(round(vol_score + comp_score))


# 업종별로 사람들이 바꿔 쓰는 표현
CATEGORY_SYNONYMS = {
    "맛집": ["밥집", "식당", "음식점", "맛집추천", "맛집베스트", "현지인맛집", "점심", "저녁", "데이트", "가족외식",
           "한식", "고기집", "한정식", "백숙", "오리고기", "브런치"],
    "카페": ["커피", "대형카페", "뷰카페", "신상카페", "카페추천", "디저트", "베이커리", "빵집", "브런치카페", "애견카페"],
    "숙소": ["펜션", "호텔", "모텔", "숙박", "글램핑", "캠핑장", "독채펜션", "풀빌라"],
    "펜션": ["숙소", "독채펜션", "풀빌라", "글램핑", "캠핑장", "숙박", "펜션추천"],
    "술집": ["이자카야", "포차", "호프", "와인바", "룸술집", "분위기좋은술집", "술집추천"],
    "횟집": ["회", "물회", "해산물", "조개구이", "횟집추천", "대게"],
    "가볼만한곳": ["관광지", "볼거리", "놀거리", "데이트코스", "드라이브", "산책", "명소", "여행", "아이와가볼만한곳"],
    "미용실": ["헤어샵", "펌", "염색", "미용실추천", "남자미용실"],
    "병원": ["의원", "병원추천", "피부과", "치과", "정형외과", "한의원"],
}
LOCATION_MODIFIERS = ["근처", "주변", "인근", "앞"]
SUFFIX_MODIFIERS = ["추천", "베스트", "best", "순위", "가성비"]


def variant_keywords(place: str, category: str, limit: int = 40) -> list[str]:
    """
    '팔공산 맛집' → 팔공산근처맛집, 팔공산주변맛집, 팔공산밥집, 팔공산식당, 팔공산맛집추천 …
    사람들이 같은 뜻으로 바꿔서 검색할 만한 표현을 만든다 (검색량은 나중에 조회해서 있는 것만 쓴다).
    """
    p, c = _norm(place), _norm(category)
    out = []
    if c:
        out += [f"{p}{m}{c}" for m in LOCATION_MODIFIERS]
        out += [f"{p}{c}{m}" for m in SUFFIX_MODIFIERS]
        out += [f"{p}{syn}" for syn in CATEGORY_SYNONYMS.get(c, [])]
        out += [f"{p}{m}{syn}" for syn in CATEGORY_SYNONYMS.get(c, [])[:3] for m in LOCATION_MODIFIERS[:2]]
    else:
        out += [f"{p}{x}" for x in ["맛집", "카페", "가볼만한곳", "근처맛집", "주변맛집", "데이트", "드라이브",
                                    "숙소", "펜션", "주차", "날씨", "코스"]]
    seen, res = {_norm(f"{p}{c}")}, []
    for k in out:
        if k not in seen:
            seen.add(k)
            res.append(k)
    return res[:limit]


def discover(
    ad: SearchAdClient,
    api: OpenApiClient,
    query: str,
    deep: bool = True,
    match: str = "any",
    min_volume: int = 100,
    max_check: int = 60,
    count_recent: bool = True,
    progress=None,
) -> tuple[pd.DataFrame, dict]:
    q = _norm(query)
    rows: dict[str, dict] = {r["키워드"]: r for r in ad.keyword_tool([query])}
    first_round = len(rows)
    tokens = split_tokens(query, list(rows))

    # 2단계 확장(관련 상위 연관 키워드 5개를 다시 힌트로)과 3단계 비슷한 표현 조회는 서로 기다릴 필요가 없어 동시에 한다
    seeds = sorted(
        (r for r in rows.values() if _norm(r["키워드"]) != q and is_relevant(r["키워드"], tokens, match)),
        key=lambda r: r["월간 검색량"], reverse=True,
    )[:5] if deep else []
    vrows: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        deep_job = ex.submit(ad.keyword_tool, [s["키워드"] for s in seeds]) if seeds else None
        var_job = ex.submit(_lookup, ad, variant_keywords(tokens[0], "".join(tokens[1:])), vrows) if tokens else None
        if deep_job:
            for r in deep_job.result():
                rows.setdefault(r["키워드"], r)
        if var_job:
            var_job.result()

    # 3) 비슷한 표현(근처·주변·밥집·식당 …)
    variants_found: list[dict] = []
    if tokens:
        place = tokens[0]
        cat = "".join(tokens[1:])
        vset = {_norm(v) for v in variant_keywords(place, cat)}
        for k, r in vrows.items():
            if k in vset:
                variants_found.append(r)
            rows.setdefault(r["키워드"], r)
    source = {}
    for r in variants_found:
        source[r["키워드"]] = "비슷한 표현"

    df = pd.DataFrame(list(rows.values()))
    info = {"tokens": tokens, "collected": len(df), "first_round": first_round, "relaxed": None,
            "variants": sorted(((r["키워드"], r["월간 검색량"]) for r in variants_found),
                               key=lambda x: x[1], reverse=True)}
    if df.empty:
        return df, info

    # 관련 키워드가 너무 적으면(5개 미만) 필터를 한 단계씩 풀어 준다
    used = match
    for mode in RELAX_ORDER[RELAX_ORDER.index(match):]:
        used = mode
        rel = df[df["키워드"].apply(lambda k: is_relevant(k, tokens, mode))]
        if len(rel) >= 5:
            break
    if used != match:
        info["relaxed"] = used
    info["relevant"] = len(rel)

    cand = rel[(rel["월간 검색량"] >= min_volume) | (rel["키워드"].map(_norm) == q)]
    top = cand.sort_values("월간 검색량", ascending=False).head(max_check)
    # 비슷한 표현은 검색량 순위에 밀려 빠지지 않도록 따로 챙긴다 (최소 검색량의 절반 이상, 최대 20개)
    vk = {k for k, v in info["variants"] if v >= max(min_volume // 2, 10)}
    extra = rel[rel["키워드"].isin(vk) & ~rel["키워드"].isin(top["키워드"])].sort_values(
        "월간 검색량", ascending=False).head(20)
    cand = pd.concat([top, extra]).copy()
    info["checked"] = len(cand)
    if cand.empty:
        return cand, info
    cand["시드"] = cand["키워드"].map(_norm) == q
    cand["출처"] = cand["키워드"].map(lambda k: source.get(k, "연관 키워드"))

    out = enrich_with_documents(api, cand, count_recent, True, progress=progress)
    info["failed"] = out.loc[out["오류"].notna(), "키워드"].tolist()
    out = out[out["오류"].isna()].copy()  # 조회 실패한 키워드는 0으로 잘못 추천되지 않게 뺀다
    out["추천점수"] = [
        recommend_score(v, s, count_recent) for v, s in zip(out["월간 검색량"], out["포화지수(%)"])
    ]
    out = out.sort_values("추천점수", ascending=False).reset_index(drop=True)
    out = check_spacing(api, out, spacing_words(query, tokens))  # '맥허그미' vs '맥 허그미'
    return out, info


# ---------------------------------------------------------------------------
# 지역 키워드: 같은 지역 동네·명소 + 같은 시·도 다른 구·군 비교
# ---------------------------------------------------------------------------


def _lookup(ad: SearchAdClient, hints: list[str], rows: dict[str, dict]) -> list[dict]:
    """힌트를 5개씩 묶어(묶음 3개씩 동시에) 조회해 rows(정규화 키워드 → 행)에 모으고, 이번에 받은 행을 돌려준다."""
    def one(batch_hints: list[str]) -> list[dict]:
        try:
            return ad.keyword_tool(batch_hints)
        except RuntimeError:
            # 묶음 중 하나가 문제면 하나씩 다시 (검색 이력이 없는 형태 등은 건너뛴다)
            out = []
            for h in batch_hints:
                try:
                    out += ad.keyword_tool([h])
                except RuntimeError:
                    pass
            return out

    batches = [hints[i:i + 5] for i in range(0, len(hints), 5)]
    got: list[dict] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        for batch in ex.map(one, batches):  # 결과는 힌트 순서대로 합친다
            for r in batch:
                rows.setdefault(_norm(r["키워드"]), r)
            got.extend(batch)
    return got


def verify_neighborhoods(api: OpenApiClient, r: dict, cands: list[tuple[str, str]], progress=None,
                         workers: int = 12) -> tuple[list[tuple[str, str]], list[str]]:
    """
    블로그 검색 결과 수로 동네·명소가 내 지역 것인지 확인한다. (실데이터로 맞춘 기준)
    ① '대구 X' 글이 'X' 글의 20% 이상 (키워드에 '대구'가 붙어 있으면 8%, 시·도만 입력했으면 30%)
       → 다른 도시(해운대·탕정·조치원 …) 제외
    ② 구까지 입력했다면
       - '대구 동구 X' 글이 다른 구('대구 수성구 X' …)보다 가장 많거나 90% 이상이고
       - 'X' 전체 글 중 '대구 동구 X'가 5% 이상 → 마산·진해·왜관·언양 같은 인근 도시 제외
    """
    from region import REGIONS

    cache: dict[str, int] = {}

    def total(q: str) -> int:
        if q not in cache:
            try:
                cache[q] = api.blog_total(q)
            except Exception:
                cache[q] = 0
        return cache[q]

    sido, gu = r["sido"], r["gu"]
    gus = [g for g in REGIONS.get(sido, []) if not (sido == "인천" and g in ("중구", "동구"))]
    n = max(len(cands), 1)

    def check(h):
        name, kw = h
        alone, with_sido = total(name), total(f"{sido} {name}")
        sido_ratio = with_sido / alone * 100 if alone else 0
        m = {"동네": name, "단독 글수": f"{alone:,}", "시도 비율": f"{sido_ratio:.1f}%"}
        # 키워드 자체에 시·도 이름이 붙어 있으면(대구혁신도시맛집) 흔한 이름이라도 8%, 아니면 20%(시·도만 입력 시 30%)
        need = 8 if _norm(kw).startswith(sido) else (20 if gu else 30)
        ok = alone > 0 and sido_ratio >= need
        if ok and gu and gus:
            counts = {g: total(f"{sido} {g} {name}") for g in gus}
            mine = counts.get(gu, 0)
            top_g = max(counts, key=counts.get)
            gu_ratio = mine / alone * 100
            share = mine / counts[top_g] * 100 if counts[top_g] else 0
            m.update({"구 비율": f"{gu_ratio:.1f}%", "가장 많이 언급된 구": top_g, "최다 대비": f"{share:.0f}%"})
            ok = share >= 90 and gu_ratio >= 5
        m["판정"] = "✅ 포함" if ok else "🚫 제외"
        return h, ok, m

    keep, rejected, metrics = [], [], []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (h, ok, m) in enumerate(ex.map(check, cands), 1):
            (keep if ok else rejected).append(h if ok else h[0])
            metrics.append(m)
            if progress:  # 화면 갱신은 메인 스레드에서만
                progress(i, n)
    verify_neighborhoods.last_metrics = metrics
    return keep, rejected


def split_suffix(text: str) -> tuple[str, str]:
    """'광안리맛집' → ('광안리', '맛집'), '해운대오션뷰맛집' → ('해운대', '오션뷰맛집'). 업종 단어로 끝나지 않으면 ('', '')"""
    t = _norm(text)
    ends = [w for w in set(TOPIC_VOCAB) | {"숙소", "맛집", "카페", "가볼만한곳"}
            if len(w) >= 2 and t.endswith(w) and len(t) - len(w) >= 2]
    if not ends:
        return "", ""
    w = min(ends, key=len)  # 가장 짧은 업종 단어부터 떼고('맛집'), 앞부분에 붙은 특징('오션뷰')은 한 번 더 뗀다
    head = t[: -len(w)]
    h2, c2 = split_suffix(head)
    return (h2, c2 + w) if h2 else (head, w)


def verify_by_distance(api: OpenApiClient, sido: str, center: tuple[float, float], cands: list[tuple[str, str]],
                       radius: int) -> tuple[list[tuple[str, str]], list[str]]:
    """동네·명소 후보의 지도 위치를 찾아 center 에서 radius(m) 안인 것만 남긴다."""
    names = [h[0] for h in cands]
    with ThreadPoolExecutor(max_workers=10) as ex:
        spots = list(ex.map(lambda n: locate_place(api, sido, n), names))
    keep, rejected, metrics = [], [], []
    for h, pos in zip(cands, spots):
        d = _dist_m(center, pos) if pos else None
        ok = d is not None and d <= radius
        (keep if ok else rejected).append(h if ok else h[0])
        metrics.append({"동네": h[0], "거리": "-" if d is None else f"{d / 1000:.1f}km", "판정": "✅ 포함" if ok else "🚫 제외"})
    verify_by_distance.last_metrics = metrics
    return keep, rejected


def infer_region(api: OpenApiClient, place: str, category: str) -> dict | None:
    """
    행정구역 이름이 없는 명소·동네(팔공산, 성수동 …)가 어느 시·도/구·군인지
    블로그에 함께 언급되는 횟수로 알아낸다.
    """
    from region import REGIONS

    def total(q: str) -> int:
        try:
            return api.blog_total(q)
        except Exception:
            return 0

    alone = total(place)
    if alone <= 0:
        return None
    sidos = list(REGIONS)
    with ThreadPoolExecutor(max_workers=10) as ex:
        counts = dict(zip(sidos, ex.map(lambda sd: total(f"{sd} {place}"), sidos)))
    ranked = sorted(counts, key=counts.get, reverse=True)
    best, second = ranked[0], ranked[1]
    if counts[best] / alone < 0.15 or counts[best] < 1.3 * counts[second]:
        return None  # 여러 지역에 흔한 이름이면 판단하지 않는다
    gus = [g for g in REGIONS[best] if not (best == "인천" and g in ("중구", "동구"))]
    gu = None
    if gus:
        with ThreadPoolExecutor(max_workers=10) as ex:
            gc = dict(zip(gus, ex.map(lambda g: total(f"{best} {g} {place}"), gus)))
        gr = sorted(gc, key=gc.get, reverse=True)
        if gc[gr[0]] > 0 and (len(gr) == 1 or gc[gr[0]] >= 1.3 * gc[gr[1]]):
            gu = gr[0]
    return {"sido": best, "gu": gu, "category": category, "anchor": place}


def discover_region(
    ad: SearchAdClient,
    api: OpenApiClient,
    query: str,
    min_volume: int = 50,
    max_neighborhoods: int = 30,
    count_recent: bool = True,
    progress=None,
) -> dict | None:
    rows: dict[str, dict] = {}
    r = parse_region(query)
    related: list[dict] = []
    if r and not r["gu"] and r["category"] and not _only_category_words(r["category"]):
        # '부산 광안리 맛집': 시·도 뒤가 '명소 + 업종' → 명소(광안리)로 구를 추정
        anchor, cat = split_suffix(r["category"])
        if anchor and cat:
            guess = infer_region(api, anchor, cat)
            r = guess if guess and guess["sido"] == r["sido"] else {"sido": r["sido"], "gu": None, "category": cat,
                                                                    "anchor": anchor}
    if r is None:
        # 행정구역 이름이 없으면(팔공산 맛집) 명소 이름으로 지역을 추정
        related = _lookup(ad, [query], rows)
        toks = split_tokens(query, [x["키워드"] for x in related])
        if len(toks) < 2:
            return None
        r = infer_region(api, toks[0], "".join(toks[1:]))
        if r is None:
            return {"region": None, "anchor": toks[0]}
    if not r["category"]:
        return None

    # 1) 내 지역 키워드의 연관 키워드 → 동네·명소 후보
    own_forms = keyword_forms(r["sido"], r["gu"], r["category"])
    related += _lookup(ad, own_forms, rows)
    hoods = extract_neighborhoods(r, [x["키워드"] for x in related])
    # 2단계: 검색량 많은 동네 키워드 5개로 한 번 더 확장
    top = sorted(hoods, key=lambda h: rows.get(_norm(h[1]), {}).get("월간 검색량", 0), reverse=True)[:5]
    if top:
        more = _lookup(ad, [h[1] for h in top], rows)
        known = {h[0] for h in hoods}
        hoods += [h for h in extract_neighborhoods(r, [x["키워드"] for x in more]) if h[0] not in known]

    center = None
    if r.get("anchor"):
        # '광안리 맛집'처럼 명소로 검색했으면 그 명소 연관 키워드에서도 주변 동네를 찾는다
        more = _lookup(ad, [f"{r['anchor']}{r['category']}"], rows)
        known = {h[0] for h in hoods}
        hoods += [h for h in extract_neighborhoods(r, [x["키워드"] for x in more]) if h[0] not in known]
        hoods = [h for h in hoods if _norm(h[0]) != _norm(r["anchor"])]  # 검색한 명소 자체는 뺀다
        try:
            center = locate_place(api, r["sido"], r["anchor"])
        except Exception:
            center = None

    cand = sorted({h[0]: h for h in hoods}.values(),
                  key=lambda h: rows.get(_norm(h[1]), {}).get("월간 검색량", 0), reverse=True)
    cand = [h for h in cand if rows.get(_norm(h[1]), {}).get("월간 검색량", 0) >= min_volume][:max_neighborhoods + 10]
    if center:
        # 1-2) 명소 검색: 지도 위치로 명소에서 가까운 동네만 (구가 달라도 가까우면 포함)
        hoods, rejected = verify_by_distance(api, r["sido"], center, cand, NEARBY_RADIUS_M)
    else:
        # 1-2) 구·군 검색: 동네가 정말 내 지역 것인지 블로그 '함께 언급' 횟수로 확인 (대구 동구 실측으로 맞춘 기준)
        hoods, rejected = verify_neighborhoods(api, r, cand, progress)

    # 2) 같은 시·도의 다른 구·군 (형태별 검색량 중 가장 큰 것을 대표로)
    sibs = sibling_keywords(r)
    _lookup(ad, [f for _, forms in sibs for f in forms if _norm(f) not in rows], rows)

    def best(forms):
        cands = [rows[_norm(f)] for f in forms if _norm(f) in rows]
        return max(cands, key=lambda x: x["월간 검색량"]) if cands else None

    items = []
    own = best(own_forms)
    if own:
        items.append({**own, "구분": "내 지역", "지역": region_label(r)})
    for label, forms in sibs:
        b = best(forms)
        if b:
            items.append({**b, "구분": "다른 구·군", "지역": label})
    hood_items = []
    for name, kw in hoods:
        row = rows.get(_norm(kw))
        if row and row["월간 검색량"] >= min_volume:
            hood_items.append({**row, "구분": "동네·명소", "지역": name})
    hood_items = sorted(hood_items, key=lambda x: x["월간 검색량"], reverse=True)[:max_neighborhoods]

    df = pd.DataFrame(items + hood_items)
    if df.empty:
        return {"region": r, "df": df, "rejected": rejected}
    df = df.drop_duplicates("키워드").reset_index(drop=True)
    df = enrich_with_documents(api, df, count_recent, True, progress=progress)
    df = df[df["오류"].isna()].copy()
    df["추천점수"] = [recommend_score(v, s, count_recent) for v, s in zip(df["월간 검색량"], df["포화지수(%)"])]
    metrics = getattr(verify_by_distance if center else verify_neighborhoods, "last_metrics", [])
    df = check_spacing(api, df.sort_values("추천점수", ascending=False).reset_index(drop=True), spacing_words(query))
    return {"region": r, "df": df,
            "rejected": rejected, "metrics": metrics, "by_distance": bool(center)}


# ---------------------------------------------------------------------------
# 업장 키워드: '부산 해운대 스미스씨네농장' → 그 업장과 관련 있는 지역·업종·특징 키워드
# ---------------------------------------------------------------------------

_TAG = re.compile(r"<[^>]+>")

# 업장 이름 뒤에 붙여 검색하는 말 (업장 이름 키워드)
BRAND_SUFFIXES = ["메뉴", "가격", "후기", "주차", "예약", "위치", "웨이팅", "영업시간"]

# 네이버 지역 검색 업종(category) → 사람들이 검색할 때 쓰는 대표 업종어 (앞에서부터 먼저 맞는 것)
PLACE_GROUPS = [
    (("카페", "디저트", "베이커리", "제과", "빵"), "카페"),
    (("숙박", "펜션", "호텔", "모텔", "게스트하우스", "캠핑", "글램핑", "리조트"), "숙소"),
    (("술집", "주점", "이자카야", "포장마차", "호프", "와인", "바(BAR)"), "술집"),
    (("미용", "헤어"), "미용실"),
    (("병원", "의원", "치과", "한의원", "피부과"), "병원"),
    (("음식점", "식당", "요리", "한식", "양식", "중식", "일식", "분식", "뷔페", "고기", "육류", "해산물"), "맛집"),
    (("여행", "명소", "관광", "공원", "테마파크", "체험", "농장", "박물관", "전시"), "가볼만한곳"),
]

# 메뉴 이름 (후기에서 이 단어가 나오면 '판매 메뉴'로 본다)
MENU_VOCAB = set("""
파스타 스테이크 리조또 피자 라자냐 뇨끼 샐러드 함박스테이크 수제버거 버거 샌드위치 브런치 에그베네딕트 팬케이크 프렌치토스트
토마호크 티본 안심 등심 채끝 립아이 바베큐 폭립 감바스 까르보나라 알리오올리오 봉골레 로제파스타 크림파스타 화덕피자
와인 하이볼 칵테일 맥주 수제맥주 사케 위스키 커피 라떼 아인슈페너 디저트 케이크 크로플 빙수 마카롱 베이글 소금빵 크루아상 타르트 젤라또
삼겹살 목살 항정살 소고기 한우 갈비 돼지갈비 갈비찜 불고기 오리고기 백숙 닭갈비 치킨 족발 보쌈 곱창 막창 대창 양꼬치
국밥 돼지국밥 냉면 밀면 칼국수 수제비 해장국 감자탕 순대국 설렁탕 곰탕 육개장 비빔밥 쌈밥 보리밥 한정식 김밥 떡볶이
초밥 스시 오마카세 사시미 물회 모듬회 대게 킹크랩 조개구이 장어 전복 해물탕 아구찜 해물찜 라멘 우동 소바 돈까스 텐동 규동
짜장면 짬뽕 탕수육 마라탕 마라샹궈 훠궈 딤섬 쌀국수 분짜 팟타이 커리 타코 부리토 샤브샤브 뷔페
""".split())

# 블로그 글에서 '업장 특징'으로 셀 단어들 (메뉴·분위기·상황). 위치를 뜻하는 말은 뺀다.
_NOT_TOPIC = {"주변", "내주변", "근처", "내근처", "동네", "우리동네", "요즘", "근교", "전국", "국내", "서울근교", "지역",
              "시내", "시외", "현재위치", "여기", "유명한", "맛있는", "인생", "숨은", "줄서는", "회", "바", "룸", "앞"}
TOPIC_VOCAB = sorted(
    (GENERIC | set(CATEGORY_SYNONYMS) | {w for ws in CATEGORY_SYNONYMS.values() for w in ws}
     | {"오션뷰", "바다뷰", "뷰맛집", "루프탑", "테라스", "키즈", "키즈카페", "아이랑", "애견동반", "반려견동반",
        "스테이크", "수제버거", "버거", "와인", "농장", "체험", "가볼만한곳", "데이트코스", "기념일", "분위기좋은"}
     | MENU_VOCAB)
    - _NOT_TOPIC,
    key=len, reverse=True,
)


def _clean(s: str) -> str:
    return _TAG.sub("", s or "").replace("&amp;", "&")


def place_category_words(category: str) -> list[str]:
    """'음식점>이탈리아음식' → ['맛집', '이탈리아음식'] / '카페,디저트>베이커리' → ['카페', '디저트', '베이커리']"""
    parts = [p.strip() for p in re.split(r"[>,]", category or "") if p.strip()]
    base = next((word for keys, word in PLACE_GROUPS if any(k in p for p in parts for k in keys)), None)
    out = [base] if base else []
    for p in parts:
        w = _norm(p).replace("전문점", "").replace("요리", "")
        if 2 <= len(w) <= 8 and w not in ("음식점", "식당", "여행", "명소", "숙박") and w not in out:
            out.append(w)
    return out


def _dong_of(address: str) -> str | None:
    """'부산광역시 해운대구 우동 1234' → '우동' ('중1동' → '중동', '종로1가' → '종로')"""
    for t in (address or "").split()[1:]:
        if re.fullmatch(r"[가-힣]+\d*(동|읍|면|가)", t) and not t.endswith(("시", "군", "구")):
            return re.sub(r"\d*가$", "", t) if t.endswith("가") else re.sub(r"\d+", "", t)
    return None


def _coords(it: dict) -> tuple[float, float] | None:
    """지역 검색의 mapx·mapy(경도·위도 × 10,000,000) → (위도, 경도). 옛 좌표계(KATEC)면 None."""
    try:
        x, y = float(it.get("mapx", "")), float(it.get("mapy", ""))
    except (TypeError, ValueError):
        return None
    if x > 1e8 and y > 1e7:
        lon, lat = x / 1e7, y / 1e7
        if 120 < lon < 135 and 30 < lat < 40:  # 한국 범위
            return lat, lon
    return None


def _dist_m(a: tuple[float, float], b: tuple[float, float]) -> int:
    """두 좌표 사이 거리(m)"""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return int(2 * 6371000 * math.asin(math.sqrt(h)))


def find_place(api: OpenApiClient, query: str, name: str) -> dict | None:
    """네이버 지역 검색으로 업장을 찾아 업종·주소·동네·좌표를 돌려준다. 이름이 맞는 업장이 없으면 None."""
    items = api.local_search(query)
    if not items and _norm(query) != _norm(name):
        items = api.local_search(name)
    n = _norm(name)
    for it in items:
        t = _norm(_clean(it.get("title")))
        if n and t and (n in t or t in n):
            return _place_info(it)
    return None


def _place_info(it: dict) -> dict:
    """지역 검색 결과 한 건 → 업장 정보(업종·주소·구·동네·좌표)"""
    addr = it.get("address") or it.get("roadAddress") or ""
    pr = parse_region(addr) or {}
    return {"title": _clean(it.get("title")), "category": it.get("category", ""), "address": addr,
            "road_address": it.get("roadAddress", ""), "sido": pr.get("sido"), "gu": pr.get("gu"),
            "dong": _dong_of(it.get("address", "")), "link": it.get("link", ""), "coords": _coords(it)}


def find_place_loose(api: OpenApiClient, query: str, name: str, area: str | None = None) -> tuple[dict | None, list[dict]]:
    """
    이름을 조금 다르게 적어도 업장을 찾는다 ('다츠이카신사' → '타츠이카 신사점').
      ① 그대로 · 사진에서 알아낸 지역(area)을 붙여서 · 끝 1~2글자를 뗀 이름으로 지역 검색
      ② 이름이 들어 있으면 바로 채택, 아니면 글자가 60% 이상 같은 업장 채택
    못 찾으면 (None, 비슷한 업장 후보 최대 5곳)
    """
    n = _norm(name)
    qs = [query] + ([f"{area} {name}"] if area else []) + [name]
    for cut in (1, 2):
        if len(n) - cut >= 3:
            qs += ([f"{area} {n[:-cut]}"] if area else []) + [n[:-cut]]
    items, seen = [], set()
    for q in dict.fromkeys(qs):
        try:
            got = api.local_search(q)
        except Exception:
            if not items and q == qs[0]:
                raise
            continue
        for it in got:
            t = _norm(_clean(it.get("title")))
            if t and t not in seen:
                seen.add(t)
                items.append(it)
            if n and t and (n in t or t in n):
                return _place_info(it), []
    def score(it):
        t = _norm(_clean(it.get("title")))
        near = 0.1 if area and _norm(area) in _norm(it.get("address", "") + it.get("roadAddress", "")) else 0
        return SequenceMatcher(None, n, t).ratio() + near
    ranked = sorted(items, key=score, reverse=True)
    if ranked and score(ranked[0]) >= 0.6:
        return _place_info(ranked[0]), []
    return None, [_place_info(it) for it in ranked[:5]]


def _place_match(api: OpenApiClient, query: str) -> str:
    """지역 검색 결과 업장 이름이 검색어와 같으면 'exact', 검색어로 시작하면('보다스테이 광안리점') 'prefix', 아니면 ''"""
    q = _norm(query)
    if len(q) < 2 or _only_category_words(q):
        return ""
    try:
        items = api.local_search(query)
    except Exception:
        return ""
    titles = [_norm(_clean(it.get("title"))) for it in items]
    if q in titles:
        return "exact"
    # '보다스테이 광안리점·해운대점'처럼 결과 대부분이 검색어로 시작해야 업장 이름으로 본다
    # ('단체복 제작'은 '단체복제작소' 하나만 그렇고 나머지는 다른 가게 → 업장 이름 아님)
    starts = sum(t.startswith(q) for t in titles)
    if len(q) >= 3 and starts and starts * 2 > len(titles) and not (len(titles) == 1 and len(titles[0]) - len(q) <= 1):
        return "prefix"
    return ""


def is_place_name(api: OpenApiClient, query: str) -> bool:
    """'스미스씨네농장', '보다스테이'처럼 업장·숙소 이름이면 True (지역 검색에 그 이름의 업장이 있음)"""
    return bool(_place_match(api, query))


# 이 단어로 끝나면 '명소 + 업종' 검색으로 본다 (광안리 맛집, 해운대 숙소)
CATEGORY_WORDS = (set(CATEGORY_SYNONYMS) | {w for ws in CATEGORY_SYNONYMS.values() for w in ws}
                  | {"호텔", "모텔", "게스트하우스", "리조트", "레스토랑", "식당", "술집", "놀거리", "데이트"})


def classify_query(api: OpenApiClient, query: str) -> str:
    """
    검색어 종류를 정한다 → 어떤 탭 분석을 자동으로 돌릴지.
      'place'   업장·숙소 이름 (스미스씨네농장, 보다스테이, 부산 해운대 스미스씨네농장) → 업장 키워드(지도 좌표 기준 주변)
      'region'  지역·명소 + 업종 (대구 동구 맛집, 광안리 숙소, 부산 광안리 맛집) → 지역 키워드(주변 동네)
      'keyword' 그 밖의 상품·주제 (맥 립스틱, 단체복 제작) → 연관 키워드 위주
    """
    r = parse_region(query)
    rest = r["category"] if r else _norm(query)
    if r and not rest:
        return "region"
    if _only_category_words(rest):
        return "region" if r else "keyword"
    m = _place_match(api, query) or (_place_match(api, rest) if r else "")
    if m == "exact":
        return "place"
    head, tail = split_suffix(rest)
    if head and any(tail.endswith(w) for w in CATEGORY_WORDS):
        return "region"  # 명소 + 업종 (광안리 맛집)
    if m or r:
        return "place"  # 업장 이름으로 시작하는 업장이 있거나, 지역 뒤에 알 수 없는 이름이 붙음
    return "keyword"


def place_docs(api: OpenApiClient, name: str) -> list[str]:
    """업장 이름이 실제로 들어간 블로그 글(정확도순 최대 100개)의 제목+요약 (띄어쓰기 유지)"""
    n = _norm(name)
    docs = []
    for it in api.blog_items(name, 100):
        d = _clean(f"{it.get('title', '')} {it.get('description', '')}")
        if n in _norm(d):
            docs.append(d)
    return docs


def place_topics(api: OpenApiClient, name: str, limit: int = 8,
                 docs: list[str] | None = None) -> tuple[list[tuple[str, int]], int]:
    """
    업장 이름이 들어간 블로그 글에서 함께 자주 나오는 메뉴·분위기 단어를 센다.
    → [('브런치', 31), ('파스타', 22), ...], 이름이 실제로 나온 글 수
    """
    n = _norm(name)
    docs = place_docs(api, name) if docs is None else docs
    norm_docs = [_norm(d).replace(n, " ") for d in docs]
    if not norm_docs:
        return [], 0
    need = max(2, len(norm_docs) // 10)  # 글 10개 중 1개 이상에 나와야 특징으로 본다
    counts = {w: sum(w in d for d in norm_docs) for w in TOPIC_VOCAB}
    ranked = sorted(((w, c) for w, c in counts.items() if c >= need), key=lambda x: x[1], reverse=True)
    # 짧은 단어가 더 긴 특징어 안에 들어 있기만 하면(카페 ⊂ 브런치카페) 긴 쪽만 남긴다
    out: list[tuple[str, int]] = []
    for w, c in ranked:
        if not any(w in o and c <= oc for o, oc in out):
            out.append((w, c))
    return out[:limit], len(norm_docs)


_PLACE_CUE = re.compile(r"([가-힣A-Za-z]{2,8}?)(역|\s?(?:근처|주변|인근|앞|맛집|데이트|핫플|가볼만한곳))")


def mentioned_places(docs: list[str], name: str, min_docs: int = 2) -> list[tuple[str, int]]:
    """
    후기 글에서 '센텀시티 근처', '동백역 3번 출구', '마린시티 맛집'처럼 장소로 쓰인 말을 찾는다.
    → [('센텀시티', 5), ('동백역', 3)] (나온 글 수)
    """
    n = _norm(name)
    counts: dict[str, int] = {}
    for d in docs:
        found = set()
        for word, cue in _PLACE_CUE.findall(d):
            w = _norm(word) + ("역" if cue == "역" else "")
            if len(w) < 2 or n in w or w in n or w in GENERIC or _only_category_words(w):
                continue
            found.add(w)
        for w in found:
            counts[w] = counts.get(w, 0) + 1
    return sorted(((w, c) for w, c in counts.items() if c >= min_docs), key=lambda x: x[1], reverse=True)


def locate_place(api: OpenApiClient, sido: str, name: str) -> tuple[float, float] | None:
    """'센텀시티' → 지역 검색으로 찾은 좌표 (이름이 들어간 결과만)"""
    n = _norm(name)
    for q in (f"{sido} {name}", name):
        try:
            items = api.local_search(q)
        except Exception:
            return None
        for it in items:
            if n in _norm(_clean(it.get("title"))):
                c = _coords(it)
                if c:
                    return c
    return None


def _category_like(text: str) -> bool:
    t = _norm(text)
    return any(w in t for w in TOPIC_VOCAB if len(w) >= 2)


def _only_category_words(text: str) -> bool:
    """'브런치카페', '가성비맛집' 처럼 업종·특징 단어만으로 이뤄졌으면 True ('스미스씨네농장'은 False)"""
    t = _norm(text)
    for w in TOPIC_VOCAB + ["추천", "베스트", "best", "순위"]:
        t = t.replace(w, "")
    return len(t) <= 1


def looks_like_place(query: str) -> bool:
    """'부산 해운대 스미스씨네농장' 처럼 지역 뒤가 업종이 아니라 업장 이름으로 보이면 True"""
    r = parse_region(query)
    return bool(r and r["category"] and len(r["category"]) >= 2 and not _only_category_words(r["category"]))


def _gu_word(gu: str) -> str:
    """'해운대구' → '해운대', '포항시' → '포항', '동구' → '동구'"""
    return gu[:-1] if gu.endswith("구") and len(gu) >= 4 else _short(gu)


def find_similar_places(api: OpenApiClient, name: str, sido: str, gu: str | None, dong: str | None,
                        cat_words: list[str], topic_words: list[str], limit: int = 6) -> list[dict]:
    """
    같은 지역·비슷한 업종의 다른 업장을 네이버 지역 검색으로 찾는다.
    예) 스미스씨네농장(해운대구, 양식) → '해운대 양식', '해운대 브런치', '해운대 맛집' 으로 검색해 해운대구 업장만
    """
    loc = _gu_word(gu) if gu else sido
    words = cat_words[1:] + topic_words[:1] + cat_words[:1]
    queries = list(dict.fromkeys(f"{loc} {w}" for w in words if w))[:3]
    if dong and cat_words:
        queries.append(f"{loc} {dong} {cat_words[-1]}")
    n, seen, out = _norm(name), set(), []
    for q in queries:
        for it in api.local_search(q):
            title = _clean(it.get("title"))
            t = _norm(title)
            if not t or n in t or t in n or t in seen:
                continue
            pr = parse_region(it.get("address") or it.get("roadAddress") or "") or {}
            if pr.get("sido") != sido or (gu and pr.get("gu") != gu):
                continue  # 다른 구 업장은 비교 대상이 아니다
            seen.add(t)
            out.append({"title": title, "category": it.get("category", ""),
                        "address": it.get("roadAddress") or it.get("address", ""),
                        "dong": _dong_of(it.get("address", ""))})
            if len(out) >= limit:
                return out
    return out


PLACE_VERSION = 7  # 업장 키워드 계산 방식이 바뀌면 올린다 (화면의 6시간 저장 결과를 새로 계산하게 함)



NEARBY_RADIUS_M = 3000  # '근처'로 보는 거리 (업장에서 직선 3km)
_MENU_LABELS = {"지역+메뉴", "동네+메뉴", "주변 명소+메뉴", "메뉴 연관"}


def discover_place(
    ad: SearchAdClient,
    api: OpenApiClient,
    query: str,
    min_volume: int = 30,
    max_check: int = 60,
    count_recent: bool = True,
    progress=None,
    menus: list[str] | None = None,
) -> dict:
    """
    업장 이름(+지역)으로 그 업장 블로그·플레이스 글에 쓰기 좋은 키워드를 찾는다.
      1) 네이버 지역 검색 → 업종(양식·카페 …), 주소(구·동네)
      2) 업장 이름이 나온 블로그 글 → 판매 메뉴(파스타·스테이크 …)와 분위기 단어(오션뷰·데이트 …)
         + 사용자가 직접 넣은 메뉴(menus)
      3) 비슷한 업장(같은 구·비슷한 업종) 후기에 공통으로 나오는 특징 단어
      4) 주변 동네·명소: '해운대 맛집'·'해운대 파스타' 연관 키워드에서 찾고 블로그 함께 언급으로 같은 구인지 확인
      5) 메뉴 × (구·동네·주변 명소) 키워드와 그 연관 키워드 → 메뉴를 찾는 사람이 실제로 많이 검색하는 키워드
      6) 지역 × 업종·특징 + 업장 이름(메뉴·주차 …) 키워드
      7) 발행량·포화지수·추천점수
    """
    r = parse_region(query)
    name = _norm(r["category"]) if r and r["category"] else _norm(query)
    out: dict = {"query": query, "name": name, "place": None, "local_error": None, "topics": [], "docs": 0,
                 "words": [], "menus": [], "menu_source": {}, "region": None, "similar": [], "similar_topics": [],
                 "nearby": [], "nearby_rejected": [], "df": pd.DataFrame(), "info": {}, "version": PLACE_VERSION}
    if not name:
        return out

    try:
        place = find_place(api, query, name)
    except Exception as e:  # 지역 검색 API 를 추가하지 않은 경우 등 → 블로그만으로 계속
        place, out["local_error"] = None, str(e)[:200]
    out["place"] = place

    sido = (r or {}).get("sido") or (place or {}).get("sido")
    gu = (r or {}).get("gu") or ((place or {}).get("gu") if (place or {}).get("sido") == sido else None)
    dong = (place or {}).get("dong")
    if dong and (dong in GENERIC or len(dong) < 2):  # '우동'처럼 메뉴 이름과 같은 동네는 헷갈려서 뺀다
        dong = None
    if sido:
        out["region"] = {"sido": sido, "gu": gu, "dong": dong}

    try:
        docs = place_docs(api, name)
    except Exception:
        docs = []
    topics, ndocs = place_topics(api, name, limit=14, docs=docs)
    out["topics"], out["docs"] = topics, ndocs

    # 판매 메뉴: 직접 넣은 것 먼저, 그다음 후기에 자주 나온 메뉴 이름
    user_menus = [_norm(m) for m in (menus or []) if _norm(m)]
    auto_menus = [w for w, _ in topics if w in MENU_VOCAB]
    menu_words = list(dict.fromkeys(user_menus + auto_menus))[:8]
    out["menus"] = menu_words
    out["menu_source"] = {m: ("직접 입력" if m in user_menus else "후기") for m in menu_words}

    cat_words = place_category_words((place or {}).get("category", ""))
    own_words = list(dict.fromkeys(cat_words + [w for w, _ in topics if w not in MENU_VOCAB]))[:10]

    # 3) 비슷한 업장: 같은 지역·같은 업종 가게들의 후기에 공통으로 자주 나오는 특징
    similar: list[dict] = []
    sim_topics: list[tuple[str, int]] = []
    if sido:
        try:
            similar = find_similar_places(api, name, sido, gu, dong, cat_words,
                                          menu_words[:1] + [w for w, _ in topics])
        except Exception:
            similar = []
        counter: dict[str, int] = {}
        for s in similar:
            try:
                t, n = place_topics(api, s["title"], limit=10)
            except Exception:
                t, n = [], 0
            s["topics"], s["docs"] = [w for w, _ in t], n
            for w in s["topics"]:
                counter[w] = counter.get(w, 0) + 1
        need = 2 if len(similar) >= 3 else 1  # 업장 2곳 이상에서 공통으로 나와야 쓴다
        # 남의 가게 메뉴는 내 메뉴가 아니므로 특징(분위기·상황) 단어만 가져온다
        sim_topics = sorted(((w, c) for w, c in counter.items()
                             if c >= need and w not in own_words and w not in MENU_VOCAB),
                            key=lambda x: x[1], reverse=True)[:6]
    out["similar"], out["similar_topics"] = similar, sim_topics

    words = own_words + [w for w, _ in sim_topics]
    if not words and not menu_words:
        words = ["맛집", "카페", "가볼만한곳"]
    out["words"] = words
    base_set = set(cat_words)
    sim_set = {w for w, _ in sim_topics}

    def label_of(where: str, w: str) -> str:
        return f"{where}+" + ("업종" if w in base_set else "비슷한 업장 특징" if w in sim_set else "특징")

    rows: dict[str, dict] = {}
    menu_short = {m: keyword_forms(sido, gu, m)[-1] for m in menu_words} if sido else {}

    # 4) 주변 명소·장소: 업장 좌표에서 가까운 곳만 (네이버 지도 거리 기준)
    #    후보 ① 후기 글에 '센텀시티 근처', '동백역' 처럼 함께 언급된 장소
    #         ② '해운대 맛집'·'해운대 파스타' 연관 키워드에 나오는 동네·명소
    nearby_info: list[dict] = []
    nearby_rejected: list[str] = []
    base = cat_words[0] if cat_words else None
    here = (place or {}).get("coords")
    if sido:
        gw = _gu_word(gu) if gu else ""
        # 내 업장·내 동네·내 구·시도 이름 자체('해운대')는 '주변' 명소가 아니다
        skip = {name} | ({dong} if dong else set()) | set(SIDO_ALIASES.get(sido, []))
        if gu:
            skip |= {_norm(gu), _norm(gw)}

        def is_feature(h: str) -> bool:
            """'(해운대)오션뷰'처럼 특징·메뉴 단어뿐이면 장소가 아니다 ('해운대역'은 장소로 둔다)"""
            t = _norm(h)
            t = t[len(gw):] if gw and t.startswith(gw) and len(t) > len(gw) else t
            hit = False
            for w in TOPIC_VOCAB:
                if w in t:
                    t, hit = t.replace(w, ""), True
            return hit and len(t) <= 1

        cands: dict[str, str] = {}  # 이름 → 근거
        for w, _c in mentioned_places(docs, name):
            cands.setdefault(w, "후기에 함께 언급")
        hoods: list[tuple[str, str]] = []
        if gu and base:
            related = _lookup(ad, keyword_forms(sido, gu, base), rows)
            hoods += extract_neighborhoods({"sido": sido, "gu": gu, "category": base}, [x["키워드"] for x in related])
        if gu and menu_words:
            related = _lookup(ad, [menu_short[m] for m in menu_words[:5]], rows)
            for m in menu_words[:5]:
                hoods += extract_neighborhoods({"sido": sido, "gu": gu, "category": m}, [x["키워드"] for x in related])
        vol_of = lambda h: rows.get(_norm(h[1]), {}).get("월간 검색량", 0)  # noqa: E731
        for h in sorted(hoods, key=vol_of, reverse=True):
            if vol_of(h) >= min_volume:
                cands.setdefault(h[0], "연관 키워드")
        cands = {k: v for k, v in cands.items() if _norm(k) not in skip and name not in _norm(k) and not is_feature(k)}
        cand_names = list(cands)[:20]

        if here and cand_names:
            # 좌표가 있으면: 지역 검색으로 각 후보의 위치를 찾아 업장에서 가까운 곳만 남긴다
            with ThreadPoolExecutor(max_workers=5) as ex:
                spots = list(zip(cand_names, ex.map(lambda c: locate_place(api, sido, c), cand_names)))
            for c, pos in spots:
                d = _dist_m(here, pos) if pos else None
                if d is not None and d <= NEARBY_RADIUS_M:
                    nearby_info.append({"동네·명소": c, "거리(m)": d, "근거": cands[c]})
                else:
                    nearby_rejected.append(f"{c}({d / 1000:.1f}km)" if d is not None else f"{c}(위치 못 찾음)")
            nearby_info.sort(key=lambda x: x["거리(m)"])
            nearby_info = nearby_info[:10]
        elif gu and cand_names:
            # 좌표가 없으면(지역 검색 API 없음 등): 블로그에 '시도 구 X'가 함께 언급되는지로 같은 구인지 확인
            pairs = [(c, f"{c}{base or ''}") for c in cand_names[:12]]
            keep, nearby_rejected = verify_neighborhoods(api, {"sido": sido, "gu": gu, "category": base or ""},
                                                         pairs, progress)
            nearby_info = [{"동네·명소": c, "거리(m)": None, "근거": cands[c]} for c, _ in keep]
    nearby = [x["동네·명소"] for x in nearby_info]
    out["nearby_rejected"] = nearby_rejected

    # 키워드 후보 만들기 (먼저 넣은 구분이 남는다 → 메뉴를 먼저)
    hints: list[str] = []
    kind: dict[str, str] = {}

    def add(k: str, label: str):
        k = _norm(k)
        if k and k not in kind:
            kind[k] = label
            hints.append(k)

    # 5) 메뉴 × 지역·동네·주변 명소
    for m in menu_words:
        if sido:
            for f in keyword_forms(sido, gu, m) + keyword_forms(sido, gu, f"{m}맛집")[-2:]:
                add(f, "지역+메뉴")
        if dong:
            add(f"{dong}{m}", "동네+메뉴")
        for n in nearby[:8]:
            add(f"{n}{m}", "주변 명소+메뉴")

    # 6) 지역 × 업종·특징
    loc_names: list[str] = []
    if sido:
        for w in words:
            for f in keyword_forms(sido, gu, w):
                add(f, label_of("지역", w))
        loc_names = list(SIDO_ALIASES.get(sido, [sido]))
        if gu:
            loc_names += [gu, _gu_word(gu)]
    if dong:
        for w in words[:6]:
            add(f"{dong}{w}", label_of("동네", w))
        loc_names.append(dong)
    feature_words = [w for w in words if w not in base_set][:3]
    for n in nearby:
        # '센텀시티맛집', '벡스코근처맛집', '동백역주변맛집' 처럼 근처 사람들이 검색하는 형태
        if base:
            for f in (f"{n}{base}", f"{n}근처{base}", f"{n}주변{base}"):
                add(f, "주변 명소")
        for w in feature_words:
            add(f"{n}{w}", "주변 명소")
        loc_names.append(n)
    add(name, "업장 이름")
    for s in BRAND_SUFFIXES:
        add(f"{name}{s}", "업장 이름")
    if gu:
        add(f"{_gu_word(gu)}{name}", "업장 이름")

    _lookup(ad, [h for h in hints if h not in rows], rows)
    # 연관 키워드도 넓게: 업장 이름 + 대표 지역 업종 키워드 + 메뉴 지역 키워드
    seeds = [name] + [h for h in hints if kind[h] == "지역+업종"][:4]
    seeds += [menu_short[m] for m in menu_words[5:]] + [f"{menu_short[m]}맛집" for m in menu_words[:5]]
    _lookup(ad, [s for s in seeds if s], rows)

    # 주변 명소마다 가장 많이 검색되는 키워드
    for x in nearby_info:
        n = _norm(x["동네·명소"])
        ks = [k for k in kind if k.startswith(n) and k in rows]
        top_k = max(ks, key=lambda k: rows[k]["월간 검색량"], default=None)
        x["대표 키워드"] = rows[top_k]["키워드"] if top_k else ""
        x["월간 검색량"] = rows[top_k]["월간 검색량"] if top_k else 0
    out["nearby"] = nearby_info

    loc_names = sorted({_norm(x) for x in loc_names if x}, key=len, reverse=True)
    menu_norm = [_norm(m) for m in menu_words]
    picked = []
    for k, row in rows.items():
        label = kind.get(k)
        if label is None:  # 연관 키워드로 들어온 것은 관련 있을 때만
            has_loc = any(loc in k for loc in loc_names)
            if name in k:
                label = "업장 이름"
            elif has_loc and any(m in k for m in menu_norm):
                label = "메뉴 연관"
            elif has_loc and (any(_norm(w) in k for w in words) or _category_like(k)):
                label = "연관 키워드"
            else:
                continue
        vol = row["월간 검색량"]
        if (label == "업장 이름" and vol >= 10) or vol >= min_volume:
            picked.append({**row, "구분": label})

    out["info"] = {"hints": len(hints), "collected": len(rows), "picked": len(picked)}
    if not picked:
        return out
    df = pd.DataFrame(picked).drop_duplicates("키워드")
    by_vol = lambda d: d.sort_values("월간 검색량", ascending=False)  # noqa: E731
    brand = by_vol(df[df["구분"] == "업장 이름"]).head(10)
    menu = by_vol(df[df["구분"].isin(_MENU_LABELS)]).head(30)  # 메뉴 키워드는 따로 자리를 챙긴다
    rest = by_vol(df[~df["구분"].isin(_MENU_LABELS | {"업장 이름"})]).head(max_check)
    df = pd.concat([brand, menu, rest]).reset_index(drop=True)
    df["메뉴"] = df["키워드"].map(lambda k: next((m for m in menu_norm if m in _norm(k)), ""))
    df["시드"] = False
    df = enrich_with_documents(api, df, count_recent, True, progress=progress)
    out["info"]["failed"] = df.loc[df["오류"].notna(), "키워드"].tolist()
    df = df[df["오류"].isna()].copy()
    df["추천점수"] = [recommend_score(v, s, count_recent) for v, s in zip(df["월간 검색량"], df["포화지수(%)"])]
    out["df"] = check_spacing(api, df.sort_values("추천점수", ascending=False).reset_index(drop=True),
                              spacing_words(query))
    return out


# ---------------------------------------------------------------------------
# 🔥 업종 인기 키워드: 업장 이름 → 그 업종에서 내 지역 사람들이 많이 검색하는 키워드
#   ('대구로랑뷰티본점' → 대구속눈썹연장·대구왁싱·수성구네일 …). 블로그 글 수를 세지 않아 빠르다.
# ---------------------------------------------------------------------------

INDUSTRY_VERSION = 2
# (업종 이름, 이 말이 업종·업장 이름에 있으면 해당, 사람들이 지역과 함께 검색하는 서비스 단어)
INDUSTRY_GROUPS = [
    ("속눈썹", ("속눈썹", "래쉬", "뷰티", "아이래쉬"),
     ["속눈썹연장", "속눈썹펌", "래쉬리프트", "속눈썹", "속눈썹샵", "남자속눈썹펌"]),
    ("반영구·눈썹", ("반영구", "눈썹문신", "아트메이크업", "뷰티", "타투"),
     ["반영구", "눈썹문신", "반영구눈썹", "남자눈썹문신", "아이라인문신", "입술문신", "헤어라인문신", "두피문신", "눈썹왁싱"]),
    ("왁싱", ("왁싱", "제모", "뷰티"),
     ["왁싱", "왁싱샵", "브라질리언왁싱", "남자왁싱", "여자왁싱", "겨드랑이왁싱", "제모"]),
    ("네일", ("네일", "뷰티", "패디"),
     ["네일", "네일샵", "젤네일", "네일아트", "패디큐어", "손톱케어", "발각질", "내성발톱"]),
    ("피부관리", ("피부", "에스테틱", "뷰티", "관리실", "스킨"),
     ["피부관리", "피부관리실", "여드름관리", "모공관리", "에스테틱", "아쿠아필", "리프팅", "얼굴축소", "경락", "다이어트관리"]),
    ("마사지", ("마사지", "스웨디시", "타이", "스파", "경락", "테라피"),
     ["마사지", "타이마사지", "스파", "발마사지", "스웨디시", "커플마사지", "아로마마사지", "경락마사지"]),
    ("헤어", ("미용실", "헤어", "미용", "살롱", "바버"),
     ["미용실", "헤어샵", "남자미용실", "펌", "남자펌", "염색", "탈색", "매직", "두피관리", "커트", "바버샵", "다운펌"]),
    ("메이크업", ("메이크업",), ["메이크업", "웨딩메이크업", "헤어메이크업", "메이크업샵"]),
    ("운동", ("필라테스", "요가", "헬스", "피트니스", "PT", "체육", "짐"),
     ["필라테스", "요가", "헬스장", "PT", "개인PT", "크로스핏", "바디프로필", "다이어트"]),
    ("피부과", ("피부과",), ["피부과", "레이저토닝", "보톡스", "필러", "리프팅", "여드름치료", "점빼기", "제모"]),
    ("성형", ("성형",), ["성형외과", "쌍꺼풀", "코성형", "눈성형", "지방흡입", "안면윤곽"]),
    ("치과", ("치과",), ["치과", "임플란트", "치아교정", "치아미백", "사랑니발치", "라미네이트"]),
    ("한의원", ("한의원",), ["한의원", "다이어트한약", "추나", "교통사고한의원", "침"]),
    ("사진", ("사진", "스튜디오", "포토"), ["사진관", "프로필사진", "증명사진", "가족사진", "바디프로필", "셀프사진관"]),
    ("반려동물", ("애견", "반려", "펫", "동물"), ["애견미용", "애견호텔", "애견카페", "동물병원", "고양이호텔"]),
]


def _industry_groups(text: str, docs: list[str]) -> list[tuple[str, list[str], int]]:
    """업종·업장 이름(text)과 후기 글(docs)로 이 업장이 속한 업종들을 고른다 → [(업종, 서비스 단어, 후기에 나온 글 수)]"""
    t = _norm(text)
    nd = [_norm(d) for d in docs]
    hit = []
    for label, keys, services in INDUSTRY_GROUPS:
        by_name = any(_norm(k) in t for k in keys)
        n_docs = sum(1 for d in nd if any(_norm(w) in d for w in services + [label]))
        if by_name or n_docs >= max(3, len(nd) // 10):
            hit.append((label, services, n_docs, by_name))
    # '미용'(예: 업종 '미용>속눈썹')으로만 걸린 미용실은 다른 업종이 맞으면 후기에 나올 때만 남긴다.
    # 업장 이름의 '뷰티'는 뷰티 업종 전체(속눈썹·왁싱·네일 …)로 본다 (사용자 요청: 로랑뷰티 → 속눈썹연장·왁싱)
    direct = [h for h in hit if any(_norm(k) in t for k in h_keys(h[0]) if k != "미용")]
    if direct:
        hit = [h for h in hit if h in direct or h[2] >= 3]
    specific = lambda h: any(_norm(k) in t for k in h_keys(h[0]) if k not in ("뷰티", "미용"))  # noqa: E731
    hit.sort(key=lambda h: (specific(h), h[2]), reverse=True)  # 업종에 딱 맞는 것('속눈썹') 먼저
    return [(label, services, n) for label, services, n, _ in hit]


def h_keys(label: str) -> tuple:
    return next(keys for lb, keys, _ in INDUSTRY_GROUPS if lb == label)


def discover_industry(ad: SearchAdClient, api: OpenApiClient, query: str, min_volume: int = 100,
                      services: list[str] | None = None) -> dict:
    """
    업장 이름 → 업종(속눈썹·왁싱·네일 …)과 위치(시·도·구·동네)를 알아낸 뒤,
    '지역 + 서비스' 형태와 그 연관 키워드 중 검색량이 많은 것을 모은다.
    services: 화면에서 직접 넣은 서비스 단어 (먼저 쓴다)
    """
    r = parse_region(query)
    name = _norm(r["category"]) if r and r["category"] else _norm(query)
    out: dict = {"query": query, "name": name, "place": None, "suggestions": [], "local_error": None,
                 "region": None, "groups": [], "services": [], "df": pd.DataFrame(), "info": {},
                 "version": INDUSTRY_VERSION}
    if not name:
        return out
    try:
        place, out["suggestions"] = find_place_loose(api, query, name, (r or {}).get("sido"))
    except Exception as e:
        place, out["local_error"] = None, str(e)[:200]
    out["place"] = place
    sido = (r or {}).get("sido") or (place or {}).get("sido")
    gu = (r or {}).get("gu") or ((place or {}).get("gu") if (place or {}).get("sido") == sido else None)
    dong = (place or {}).get("dong")
    if dong and (dong in GENERIC or len(dong) < 2):
        dong = None
    if not sido:
        return out
    out["region"] = {"sido": sido, "gu": gu, "dong": dong}

    try:
        docs = place_docs(api, (place or {}).get("title") and _norm(_clean(place["title"])) or name)
    except Exception:
        docs = []
    groups = _industry_groups(f"{(place or {}).get('category', '')} {name}", docs)
    out["groups"] = [(label, n) for label, _, n in groups]

    user = [_norm(x) for x in (services or []) if _norm(x)]
    svc_group: dict[str, str] = {u: "직접 입력" for u in user}
    for label, svcs, _ in groups:
        for w in svcs:
            svc_group.setdefault(_norm(w), label)
    if not groups and not user:  # 아는 업종이 아니면 업종 이름(맛집·카페 …)으로
        for w in place_category_words((place or {}).get("category", ""))[:3]:
            svc_group.setdefault(_norm(w), "업종")
    svcs = list(svc_group)
    out["services"] = svcs
    if not svcs:
        return out

    # 지역 이름 (키워드에 이 중 하나가 있어야 '내 지역' 키워드)
    gw = _gu_word(gu) if gu else ""
    levels: list[tuple[str, str]] = [(a, "시·도") for a in SIDO_ALIASES.get(sido, [sido])] + [(sido, "시·도")]
    if gu:
        levels += [(gu, "구·군"), (gw, "구·군")]
        if gu.endswith(("구", "군", "시")) and len(gu) >= 3 and len(GU_OWNERS.get(gu, [])) == 1:
            levels.append((gu[:-1], "구·군"))
    if dong:
        levels.append((dong, "동네"))
        if dong.endswith("동") and len(dong) >= 3:
            levels.append((dong[:-1], "동네"))
    levels = sorted({(_norm(n), lv) for n, lv in levels if len(_norm(n)) >= 2}, key=lambda x: len(x[0]), reverse=True)
    loc_names = [n for n, _ in levels]

    hints: list[str] = []
    for i, w in enumerate(svcs[:40]):
        forms = [f"{sido}{w}"] + (keyword_forms(sido, gu, w) if gu else [])
        if dong and i < 12:
            forms.append(f"{dong}{w}")
        hints += forms
    hints = list(dict.fromkeys(_norm(h) for h in hints))
    rows: dict[str, dict] = {}
    _lookup(ad, hints, rows)

    vocab = sorted(set(svcs) | {_norm(k) for label, _, _ in groups for k in h_keys(label)} - {"뷰티"},
                   key=len, reverse=True)
    others = _other_region_names_safe(sido, "", loc_names)
    # 같은 시·도의 다른 구 이름 ('서구' 업장인데 '달서구속눈썹'이 '서구'로 잡히지 않게)
    from region import REGIONS
    other_gus = {_norm(x) for g in REGIONS.get(sido, []) if g != gu for x in (g, _gu_word(g))}
    picked = []
    for k, row in rows.items():
        if row["월간 검색량"] < min_volume or (name and name in k):
            continue
        loc = next(((n, lv) for n, lv in levels if n in k), None)
        w = next((v for v in vocab if v in k), None)
        if not loc or not w or any(_norm(o) in k for o in others if _norm(o) not in loc[0]):
            continue
        if any(o in k and loc[0] in o and o != loc[0] for o in other_gus):
            continue  # 다른 구 키워드
        field = svc_group.get(w) or next((label for label, svs, _ in groups
                                          if w in {_norm(x) for x in svs} | {_norm(x) for x in h_keys(label)}), "업종")
        picked.append({**row, "분야": field, "서비스": w, "지역 단위": loc[1]})
    out["info"] = {"hints": len(hints), "collected": len(rows), "picked": len(picked), "docs": len(docs)}
    if picked:
        df = pd.DataFrame(picked).drop_duplicates("키워드").sort_values("월간 검색량", ascending=False)
        out["df"] = df.reset_index(drop=True)
    return out


# ---------------------------------------------------------------------------
# 🗺️ 지도 주변 키워드: 네이버 지도 공유 내용(또는 업장 이름) → 업장 근처에서 검색 많은 키워드
#   블로그 글 수를 세지 않고 검색광고 검색량과 지역 검색 좌표만 써서 빠르다 (보통 10~20초).
# ---------------------------------------------------------------------------

NEARBY_VERSION = 3  # 계산 방식이 바뀌면 올린다 (화면의 6시간 저장 결과를 새로 계산하게 함)
_URL = re.compile(r"https?://\S+")


def parse_map_input(text: str) -> dict:
    """
    네이버 지도 [공유] → [복사] 내용, 또는 업장 이름 한 줄을 읽는다.
      '[네이버 지도]\\n우수 마곡점\\n서울 강서구 마곡중앙로 1\\nhttps://naver.me/abc'
        → {'name': '우수 마곡점', 'address': '서울 강서구 마곡중앙로 1', 'url': 'https://naver.me/abc'}
    """
    url = next(iter(_URL.findall(text or "")), "")
    lines = []
    for ln in _URL.sub(" ", text or "").splitlines():
        ln = ln.strip().strip("[]").strip()
        if ln and not re.fullmatch(r"(네이버\s*지도|NAVER\s*Map|naver\s*map)", ln, re.I):
            lines.append(ln)
    name = lines[0] if lines else ""
    address = next((ln for ln in lines[1:] if parse_region(ln)), "")
    return {"name": name, "address": address, "url": url}


_PHOTO_LATER = ("아파트", "학교", "거리", "골목", "교통", "지하철", "행정", "주민센터", "충전소", "주유소", "은행", "공원",
                "주차장", "교회", "병원", "의원", "약국", "관공서")


def places_from_text(api: OpenApiClient, text: str, limit: int = 10) -> list[dict]:
    """
    지도 사진에서 읽은 글자(OCR) → 네이버 지역 검색에 실제로 있는 업장·장소만 골라 돌려준다.
      - 읽은 글자는 틀린 것이 많아서, 지역 검색 결과 이름과 맞는 줄만 쓴다 ('TATSU IKA' 같은 영문 간판도).
      - 같은 이름이 다른 동네에도 있어서, 찾은 곳들이 **가장 많이 모인 곳에서 2.5km 안**만 남긴다.
      - 음식점·카페 같은 업장이 먼저, 아파트·학교·역 같은 곳은 뒤로.
    결과마다 'gu'(구)가 있어 화면에서 사진 속 지역으로 쓴다.
    """
    lines = [re.sub(r"[^가-힣A-Za-z0-9 ]", " ", ln) for ln in (text or "").splitlines()]
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in lines]
    hint = next((parse_region(ln) for ln in lines if parse_region(ln) and parse_region(ln).get("gu")), None)
    cands: list[str] = []
    for ln in lines:
        n = _norm(ln)
        korean = len(re.findall(r"[가-힣]", n)) >= 2
        latin = not korean and len(re.findall(r"[a-z]", n)) >= 4
        if 2 <= len(n) <= 20 and (korean or latin) and not _only_category_words(n) \
                and not parse_region(ln) and n not in cands:
            cands.append(ln if latin else n)  # 영문은 띄어쓰기를 살려 찾는다 (TATSU IKA)
    cands = cands[:30]

    def look(c: str) -> dict | None:
        cn = _norm(c)
        qs = ([f"{_gu_word(hint['gu'])} {c}"] if hint else []) + [c]
        for q in qs:
            try:
                items = api.local_search(q)
            except Exception:
                return None
            for it in items:
                t = _clean(it.get("title"))
                tn = _norm(t)
                # 영문 간판(TATSU IKA)은 한글 이름과 비교할 수 없어 첫 결과를 쓴다 (먼 곳은 아래에서 걸러짐)
                if tn and (cn in tn or (tn in cn and len(tn) >= 3) or (c != cn and it is items[0])):
                    info = _place_info(it)
                    return {"title": t, "category": it.get("category", ""),
                            "address": it.get("roadAddress") or it.get("address", ""), "read": c,
                            "gu": info["gu"], "coords": info["coords"]}
        return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        found = [p for p in ex.map(look, cands) if p]
    # 가장 많이 모인 곳(다른 곳과 2.5km 안에 있는 수가 가장 많은 곳) 둘레만 남긴다
    pts = [p for p in found if p.get("coords")]
    if len(pts) >= 3:
        center = max(pts, key=lambda p: sum(_dist_m(p["coords"], q["coords"]) <= 2500 for q in pts))["coords"]
        found = [p for p in found if not p.get("coords") or _dist_m(center, p["coords"]) <= 2500]
    seen, out = set(), []
    for p in sorted(found, key=lambda p: any(w in p["category"] for w in _PHOTO_LATER)):
        if p["title"] not in seen:
            seen.add(p["title"])
            out.append(p)
    return out[:limit]


def photo_area(found: list[dict]) -> str | None:
    """사진에서 찾은 곳들이 가장 많이 속한 구 ('강남구')"""
    gus = [p["gu"] for p in found if p.get("gu")]
    return max(set(gus), key=gus.count) if gus else None


def _stations_near(api: OpenApiClient, queries: list[str]) -> list[str]:
    """'마곡동 역' 같은 지역 검색 결과에서 지하철역 이름('마곡나루역')을 뽑는다."""
    out: list[str] = []
    for q in queries:
        try:
            items = api.local_search(q)
        except Exception:
            continue
        for it in items:
            if "지하철" not in it.get("category", "") and "역" not in _clean(it.get("title")):
                continue
            m = re.match(r"([가-힣A-Za-z0-9]{1,10}역)", _clean(it.get("title")).replace(" ", ""))
            if m and m.group(1) not in out:
                out.append(m.group(1))
    return out


# 지역 검색 세부 업종 → 사람들이 검색할 때 쓰는 말 ('한식>생선회' → 횟집)
_DETAIL_WORDS = {"생선회": "횟집", "회": "횟집", "해산물": "횟집", "수산": "횟집", "육류": "고기집", "고기": "고기집",
                 "돼지고기구이": "고기집", "소고기구이": "고기집", "이자카야": "술집", "요리주점": "술집", "치킨": "치킨",
                 "국밥": "국밥", "중식": "중국집", "일식": "일식", "초밥": "초밥", "베이커리": "빵집"}


def _dong_short(name: str, others: set[str]) -> str | None:
    """'월성동' → '월성' (다른 지역 이름과 겹치면 None: '진천동' → '진천'은 충북 진천과 헷갈림)"""
    if name.endswith("동") and len(name) >= 3:
        s = re.sub(r"\d+$", "", name[:-1])
        if len(s) >= 2 and s not in others:
            return s
    return None


def _locate(api: OpenApiClient, sido: str, gu: str | None, name: str) -> tuple[float, float] | None:
    """
    장소 이름 → 좌표. 같은 시·도 결과만 쓴다 (다른 지방 '대곡동'을 잡지 않게).
    동네('월성동')는 이름이 든 업장이 없어도 지번 주소에 그 동이 있는 업장 위치를 쓴다.
    """
    n = _norm(name)
    is_dong = bool(re.search(r"[동읍면리가]$", n)) and not n.endswith("역")
    qs = [f"{sido} {name}"] + ([f"{sido} {gu} {name}", f"{sido} {name} 행정복지센터"] if is_dong and gu else [])
    for q in qs:
        try:
            items = api.local_search(q)
        except Exception:
            return None
        for it in items:
            addr = it.get("address") or it.get("roadAddress") or ""
            pr = parse_region(addr) or {}
            if pr.get("sido") and pr.get("sido") != sido:
                continue
            c = _coords(it)
            if not c:
                continue
            if n in _norm(_clean(it.get("title"))):
                return c
            if is_dong and n in [re.sub(r"\d+", "", t) for t in (it.get("address") or "").split()]:
                return c
    return None


def discover_nearby(
    ad: SearchAdClient,
    api: OpenApiClient,
    text: str,
    radius_m: int = NEARBY_RADIUS_M,
    min_volume: int = 1000,
    menus: list[str] | None = None,
    area: str | None = None,
) -> dict:
    """
    area: 지도 사진에서 알아낸 지역('강남구') — 업장 이름만 넣었을 때 같은 이름의 다른 지역 업장을 피한다.
    업장 근처(반경 radius_m)의 동네·역·명소 이름이 들어간 키워드를 월간 검색량 순으로 모은다.
      1) 지역 검색으로 업장 좌표·업종·주소
      2) 주변 장소 후보: 내 동네·동네 이름 역('상인동' → 상인역) + '구·동네 + 업종' 연관 키워드의 동네·명소 + 근처 지하철역
      3) 후보마다 지도 위치를 찾아 반경 안만 남긴다 (같은 시·도 결과만)
      4) 장소 × (업종·세부 업종·메뉴) 키워드와 그 연관 키워드 중 장소 이름과 업종 단어가 함께 있는 것
    결과 df 에는 검색량 50 이상을 모두 담고, '기준 이상' 칸으로 min_volume 이상인지 표시한다.
    """
    info = parse_map_input(text)
    raw_name = info["name"]
    r = parse_region(info["address"] or raw_name) or {}
    # 주소가 따로 있으면 첫 줄이 업장 이름, 한 줄만 넣었으면 '부산 해운대 스미스씨네농장'처럼 지역을 떼고 이름만
    name = _norm(raw_name) if info["address"] else _norm(r.get("category") or raw_name)
    out: dict = {"input": info, "name": name, "place": None, "local_error": None, "region": None,
                 "spots": [], "rejected": [], "df": pd.DataFrame(), "base": None, "words": [],
                 "min_volume": min_volume, "suggestions": [], "version": NEARBY_VERSION}
    if not name:
        return out

    query = f"{r['gu'] or r['sido']} {raw_name}" if info["address"] and r else raw_name
    try:
        place, out["suggestions"] = find_place_loose(api, query, name, None if info["address"] else area)
    except Exception as e:
        place, out["local_error"] = None, str(e)[:200]
    out["place"] = place
    if place is None and out["suggestions"]:
        return out  # 화면에서 '혹시 이 업장인가요?' 로 고르게 한다
    sido = (place or {}).get("sido") or r.get("sido")
    gu = (place or {}).get("gu") or r.get("gu")
    dong = (place or {}).get("dong")
    if dong and (dong in GENERIC or len(dong) < 2):
        dong = None
    here = (place or {}).get("coords")
    if not sido:
        return out
    out["region"] = {"sido": sido, "gu": gu, "dong": dong}
    others = set(_other_region_names(sido))

    cat_words = place_category_words((place or {}).get("category", ""))
    base = cat_words[0] if cat_words else "맛집"
    out["base"] = base
    menu_words = list(dict.fromkeys(_norm(m) for m in (menus or []) if _norm(m)))[:4]
    detail = [_DETAIL_WORDS[w] for w in cat_words[1:] if w in _DETAIL_WORDS]
    words = list(dict.fromkeys([base] + detail + menu_words + cat_words[1:3]))[:6]
    out["words"] = words
    gw = _gu_word(gu) if gu else ""
    dshort = _dong_short(dong, others) if dong else None

    # 1차: 구·동네 + 업종·메뉴 연관 키워드 → 주변 동네·명소 이름
    rows: dict[str, dict] = {}
    hints = keyword_forms(sido, gu, base)
    if dong:
        hints += [f"{dong}{base}"] + ([f"{dshort}{base}", f"{dshort}역{base}"] if dshort else [])
    hints += [keyword_forms(sido, gu, w)[-1] for w in words[1:3]]
    _lookup(ad, list(dict.fromkeys(hints)), rows)
    cands: dict[str, str] = {}
    if dong:
        cands[dong] = "업장이 있는 동네"
    if dshort:
        cands[f"{dshort}역"] = "동네 이름 역"
    if gu:
        kws = [x["키워드"] for x in rows.values()]
        for w in words[:3]:
            for h, _k in extract_neighborhoods({"sido": sido, "gu": gu, "category": w}, kws):
                cands.setdefault(h, "연관 키워드")
    st_q = [f"{dong} 지하철역" if dong else "", f"{gw} 지하철역" if gw else ""]
    for s in _stations_near(api, [q for q in st_q if q]):
        cands.setdefault(s, "근처 지하철역")
    skip = set(SIDO_ALIASES.get(sido, [])) | ({_norm(gu), _norm(gw)} if gu else set()) | {name}
    names = [c for c in cands if _norm(c) not in skip and name not in _norm(c) and _norm(c) not in others][:30]

    # 2차: 지도 위치로 반경 안만
    spots: list[dict] = []
    rejected: list[str] = []
    if here:
        with ThreadPoolExecutor(max_workers=6) as ex:
            pos = list(ex.map(lambda c: here if c == dong else _locate(api, sido, gu, c), names))
        for c, p in zip(names, pos):
            d = _dist_m(here, p) if p else None
            if d is not None and d <= radius_m:
                spots.append({"장소": c, "거리(m)": d, "근거": cands[c]})
            else:
                rejected.append(f"{c}({d / 1000:.1f}km)" if d is not None else f"{c}(위치 못 찾음)")
        spots.sort(key=lambda x: x["거리(m)"])
    else:  # 좌표가 없으면 거리 확인 없이 같은 구 연관 키워드에 나온 곳만
        spots = [{"장소": c, "거리(m)": None, "근거": cands[c]} for c in names[:12]]
    spots = spots[:15]
    out["rejected"] = rejected

    # 3차: 장소(+'월성동'→'월성') × 업종·세부 업종·메뉴 → 검색량 + 연관 키워드
    forms: list[tuple[str, dict]] = []  # (키워드에 나오는 이름, 장소)
    for sp in spots:
        forms.append((_norm(sp["장소"]), sp))
        sh = _dong_short(sp["장소"], others)
        if sh:
            forms.append((sh, sp))
    hints = [f"{f}{w}" for f, _sp in forms for w in words[:4]]
    _lookup(ad, [h for h in dict.fromkeys(hints) if _norm(h) not in rows], rows)

    # 장소 이름(긴 것 먼저) + 업종·메뉴·특징 단어가 함께 있는 키워드만
    forms.sort(key=lambda x: len(x[0]), reverse=True)
    gu_forms = [g for g in {gw, _norm(gu or "")} if g]
    word_norm = [_norm(w) for w in words]
    picked = []
    for k, row in rows.items():
        vol = row["월간 검색량"]
        if vol < 50:
            continue
        sp = next((sp for f, sp in forms if f in k), None)
        if sp is None and not any(g in k for g in gu_forms):
            continue
        if not (any(w in k for w in word_norm) or _category_like(k)):
            continue
        if any(o in k for o in _other_region_names_safe(sido, k, [f for f, _ in forms] + gu_forms)):
            continue
        picked.append({**row, "장소": sp["장소"] if sp else f"{gu} 전체",
                       "거리(m)": sp["거리(m)"] if sp else None, "기준 이상": vol >= min_volume})
    for sp in spots:  # 장소마다 대표 키워드 (기준 미만이어도 보여 준다)
        ks = [p for p in picked if p["장소"] == sp["장소"]]
        top = max(ks, key=lambda p: p["월간 검색량"], default=None)
        sp["키워드 수"] = len(ks)
        sp["대표 키워드"] = top["키워드"] if top else ""
        sp["대표 검색량"] = top["월간 검색량"] if top else 0
    out["spots"] = spots
    if picked:
        out["df"] = (pd.DataFrame(picked).drop_duplicates("키워드")
                     .sort_values("월간 검색량", ascending=False).reset_index(drop=True))
    return out


def _other_region_names_safe(sido: str, k: str, mine: list[str]) -> list[str]:
    """'부산송정맛집'처럼 다른 시·도 이름이 붙은 키워드를 거르기 위한 이름들 (내 장소 이름과 겹치는 것은 뺀다)"""
    others = [a for s, al in SIDO_ALIASES.items() if s != sido for a in al if len(a) >= 2]
    return [o for o in others if not any(o in _norm(m) for m in mine)]


def nearby_saturation(api: OpenApiClient, df: pd.DataFrame, top: int = 20, progress=None) -> pd.DataFrame:
    """지도 주변 키워드 중 검색량 상위 top개만 최근 30일 발행량·포화지수·추천점수를 붙인다 (오래 걸리는 부분만 따로)."""
    sub = df.head(top).copy()
    sub["시드"] = False
    sub = enrich_with_documents(api, sub, True, True, progress=progress)
    sub = sub[sub["오류"].isna()].copy()
    sub["추천점수"] = [recommend_score(v, s, True) for v, s in zip(sub["월간 검색량"], sub["포화지수(%)"])]
    return sub.sort_values("추천점수", ascending=False).reset_index(drop=True)


# ---------------------------------------------------------------------------
# 비슷한 키워드: '단체복 제작' → 단체티 제작·반티 제작 / '맥 립스틱' → 맥 화장품·맥 틴트
# ---------------------------------------------------------------------------

SIMILAR_VERSION = 7  # 계산 방식이 바뀌면 올린다 (화면의 6시간 저장 결과를 새로 계산하게 함)
SIMILAR_MIN_CO = 0.05  # 두 키워드 중 글이 적은 쪽 블로그 글의 5% 이상이 둘을 함께 쓰면 연관 키워드로 본다
SIMILAR_POOL = 150     # 함께 언급을 확인할 후보 수 (연관 키워드 중 검색량 많은 순)
# 검색광고 API 에 이 말을 붙여 한 번 더 물어보면 제품·종류 이름(맥립스틱추천 → 맥칠리·맥루비우 …)이 많이 나온다
SIMILAR_HINT_SUFFIXES = ["추천", "인기", "색상", "종류", "가격", "후기"]
# 블로그에서 '맥 ○○'를 캐낼 때 제품 이름이 아닌 말
_PHRASE_STOP = set("""
추천 후기 가격 색상 리뷰 인기 신상 정품 세일 할인 구매 사용 컬러 제품 브랜드 공식 매장 면세점 백화점 온라인 사이트 이벤트 선물
종류 순위 비교 정리 모음 발색 테스트 리스트 신제품 출시 한정 세트 기획 구성 정보 소개 사진 영상 내돈내산 솔직 데일리
""".split())
_JOSA = ("으로", "에서", "에게", "까지", "부터", "처럼", "보다", "이랑", "랑", "을", "를", "이", "가", "은", "는", "의", "도", "에", "와",
         "과", "로", "만")


def mine_phrases(docs: list[str], head: str, min_docs: int = 2) -> list[tuple[str, int]]:
    """
    블로그 글에서 '맥 허그미', '맥 멀잇오버'처럼 앞말(head) 뒤에 자주 붙는 이름을 캐낸다.
    → [('맥허그미', 5), ('맥멀잇오버', 3)] (나온 글 수)
    """
    pat = re.compile(re.escape(head) + r"\s?([가-힣A-Za-z]{2,10})")
    counts: dict[str, int] = {}
    for d in docs:
        found = set()
        for w in pat.findall(d):
            for j in _JOSA:  # '허그미를' → '허그미'
                if w.endswith(j) and len(w) - len(j) >= 2:
                    w = w[: -len(j)]
                    break
            w = _norm(w)
            if len(w) >= 2 and w not in _PHRASE_STOP and not any(w.startswith(s) for s in _PHRASE_STOP):
                found.add(f"{head}{w}")
        for k in found:
            counts[k] = counts.get(k, 0) + 1
    return sorted(((k, c) for k, c in counts.items() if c >= min_docs), key=lambda x: x[1], reverse=True)


def discover_similar(
    ad: SearchAdClient,
    api: OpenApiClient,
    query: str,
    min_volume: int = 100,
    max_check: int = 40,
    count_recent: bool = True,
    progress=None,
) -> tuple[pd.DataFrame, dict]:
    """
    검색어와 함께 검색·언급되는 연관 키워드를 넓게 모아, 검색량은 많고 발행량은 적은 순(추천점수)으로 고른다.
    후보 모으기
      - 검색광고 연관 키워드: 검색어 → 검색량 상위 5개 + '검색어+추천·인기·색상·종류·가격·후기' → 함께 언급 많은 5개 (3단계)
      - 블로그 글에서 캐낸 이름: '맥 립스틱' 글에 자주 나오는 '맥 ○○'(맥 허그미·맥 멀잇오버 …)
    관련 있다고 보는 근거 (하나라도)
      ① 함께 언급: '검색어 + 후보' 블로그 글 수 ÷ (검색어·후보 중 글이 적은 쪽의 글 수) ≥ 5%
         (검색광고 키워드는 붙여 쓰므로 '맥허그미' → '맥 허그미'처럼 띄어서 찾는다)
      ② 블로그 글에 자주 나옴: 검색어 블로그 글 2개 이상에 나온 이름
      ③ 같은 틀(앞말·뒷말이 같음) + 연관 반복(두 단계 이상 연관에 나옴)
    """
    q = _norm(query)
    info: dict = {"seed": None, "tokens": [], "collected": 0, "checked": 0, "mined": []}
    first = ad.keyword_tool([query])
    rows = {_norm(r["키워드"]): r for r in first}
    info["seed"] = rows.get(q)
    tokens = [_norm(t) for t in split_tokens(query, [r["키워드"] for r in first])]
    info["tokens"] = tokens
    seen = {k: 1 for k in rows}

    def absorb(got: list[dict], asked: list[str]) -> list[str]:
        """새로 받은 연관 키워드를 모은다. 물어본 힌트 자신이 되돌아온 것은 '연관 반복'으로 세지 않는다."""
        asked_n = {_norm(a) for a in asked}
        new = []
        for r in got:
            k = _norm(r["키워드"])
            if k in asked_n and k in rows:
                continue
            if k in rows:
                seen[k] = seen.get(k, 0) + 1
            else:
                rows[k], seen[k] = r, 1
                new.append(k)
        return new

    # 2단계: 검색량 상위 연관 5개 + 검색어에 '추천·인기·색상…'을 붙인 힌트
    top = sorted((r for k, r in rows.items() if k != q), key=lambda r: r["월간 검색량"], reverse=True)[:5]
    hints = [t["키워드"] for t in top] + [f"{q}{s}" for s in SIMILAR_HINT_SUFFIXES]
    absorb(_lookup(ad, hints, {}), hints)

    # 블로그 글에서 '맥 ○○' 이름 캐내기 → 검색량 조회
    try:
        docs = [_clean(f"{it.get('title', '')} {it.get('description', '')}") for it in api.blog_items(query, 100)]
    except Exception:
        docs = []
    mined: dict[str, int] = {}
    if len(tokens) >= 2:
        mined.update(dict(mine_phrases(docs, tokens[0])))
    mined.pop(q, None)
    if mined:
        absorb(_lookup(ad, list(mined)[:40], {}), list(mined)[:40])
    info["mined"] = sorted(mined, key=mined.get, reverse=True)
    info["collected"] = len(rows)

    def frame(k: str) -> str:
        if len(tokens) >= 2 and k != q:
            if k.startswith(tokens[0]) and not k.endswith(tokens[-1]):
                return f"앞말 같음({tokens[0]})"
            if k.endswith(tokens[-1]) and not k.startswith(tokens[0]):
                return f"뒷말 같음({tokens[-1]})"
        return ""

    def spaced(k: str) -> str:
        """'맥허그미' → '맥 허그미' (블로그에는 띄어 쓰는 경우가 많다)"""
        for t in tokens:
            if k.startswith(t) and len(k) > len(t):
                return f"{t} {k[len(t):]}"
        return rows[k]["키워드"] if k in rows else k

    def pick(ks: list[str], n: int) -> list[str]:
        ks = [k for k in ks if k != q and k in rows and rows[k]["월간 검색량"] >= min_volume]
        ks.sort(key=lambda k: (k in mined, bool(frame(k)), seen.get(k, 0) >= 2, rows[k]["월간 검색량"]), reverse=True)
        return ks[:n]

    cands = pick(list(rows), max(SIMILAR_POOL, max_check))
    if not cands:
        return pd.DataFrame(), info

    try:
        base = api.blog_total(query)
    except Exception:
        base = 0

    def co(k: str) -> float:
        """함께 언급 비율 = '검색어 + 후보' 글 수 ÷ 둘 중 글이 적은 쪽의 글 수"""
        if not base:
            return 0.0
        try:
            s_ = spaced(k)
            both, alone = api.blog_total(f"{query} {s_}"), api.blog_total(s_)
            return min(1.0, both / max(1, min(base, alone)))
        except Exception:
            return 0.0

    with ThreadPoolExecutor(max_workers=12) as ex:
        cos = dict(zip(cands, ex.map(co, cands)))

    # 3단계: 함께 언급이 많은 연관 키워드 5개로 한 번 더 넓혀서, 새로 나온 키워드도 확인한다
    strong = sorted((k for k in cands if cos[k] >= SIMILAR_MIN_CO),
                    key=lambda k: cos[k] * math.log10(max(rows[k]["월간 검색량"], 10)), reverse=True)[:5]
    if strong:
        asked = [rows[k]["키워드"] for k in strong]
        fresh = pick(absorb(ad.keyword_tool(asked), asked), SIMILAR_POOL // 2)
        with ThreadPoolExecutor(max_workers=12) as ex:
            cos.update(zip(fresh, ex.map(co, fresh)))
        cands += fresh
    info["collected"], info["checked"] = len(rows), len(cands)

    keep = []
    for k in cands:
        fr, rep, c, m = frame(k), seen.get(k, 0) >= 2, cos[k], mined.get(k, 0)
        if c >= SIMILAR_MIN_CO or m or (fr and rep):
            why = [x for x in [f"블로그 글에 자주 나옴({m}개)" if m else "",
                               f"함께 언급 {c * 100:.0f}%" if c >= SIMILAR_MIN_CO else "", fr,
                               "연관 반복" if rep else ""] if x]
            keep.append({**rows[k], "함께 언급(%)": round(c * 100, 1), "비슷한 근거": " · ".join(why)})
    info["similar"] = len(keep)
    if not keep:
        return pd.DataFrame(), info
    # 발행량 조회는 max_check 개: 블로그에서 캐낸 이름을 절반까지 먼저 챙기고, 나머지는 검색량 많은 순
    kdf = pd.DataFrame(keep).sort_values("월간 검색량", ascending=False)
    is_mined = kdf["키워드"].map(lambda x: _norm(x) in mined)
    first_half = kdf[is_mined].head(max_check // 2)
    df = pd.concat([first_half, kdf[~kdf.index.isin(first_half.index)]]).head(max_check).reset_index(drop=True)
    df["시드"] = False
    df = enrich_with_documents(api, df, count_recent, True, progress=progress)
    info["failed"] = df.loc[df["오류"].notna(), "키워드"].tolist()
    df = df[df["오류"].isna()].copy()
    df["추천점수"] = [recommend_score(v, s, count_recent) for v, s in zip(df["월간 검색량"], df["포화지수(%)"])]
    # 검색량은 많고 발행량은 적은 순 = 추천점수 순
    df = df.sort_values(["추천점수", "월간 검색량"], ascending=False).reset_index(drop=True)
    return check_spacing(api, df, spacing_words(query, tokens)), info


# ---------------------------------------------------------------------------
# 띄어쓰기 비교: '맥허그미' 와 '맥 허그미' 중 블로그 글이 적은(경쟁이 덜한) 쪽을 알려 준다
# 네이버 광고 검색량은 띄어쓰기를 구분하지 않으므로 같고, 블로그 글 수만 달라진다.
# ---------------------------------------------------------------------------
SPACING_VERSION = 5   # 띄어쓰기 비교 방식이 바뀌면 올린다 (6시간 저장 결과를 새로 계산하게 함)
SPACING_GAP = 0.8     # 한쪽 글이 다른 쪽의 80% 미만이면 그쪽이 낫다고 본다 (그 사이는 '비슷함')
SPACING_LIMIT = 20    # 추천 순 상위 몇 개까지 띄어 쓴 형태를 확인할지 (API 호출 절약)
SPACING_FORMS = 3     # 키워드 하나에 비교해 볼 띄어쓰기 형태 수


def space_form(keyword: str, words) -> str:
    """
    알고 있는 단어(검색어 단어·지역·업종·특징어)를 기준으로 키워드를 띄어 쓴다.
    '맥허그미' → '맥 허그미', '해운대파스타맛집' → '해운대 파스타 맛집'. 나눌 곳이 없으면 ''.
    """
    raw = keyword.replace(" ", "")
    k = raw.lower()
    ws = sorted({_norm(w) for w in words if w and _norm(w)}, key=len, reverse=True)
    cuts, start, end = [], 0, len(k)
    # 뒤에서부터 아는 단어 떼기 ('단체티제작' → '단체티 제작'). 긴 단어부터, 남는 말이 2자 이상일 때만
    while True:
        w = next((w for w in ws if k[start:end].endswith(w) and end - start - len(w) >= 2), None)
        if not w:
            break
        end -= len(w)
        cuts.append(end)
    while k[start:end] not in ws:  # 앞에서부터 떼기 ('맥허그미' → '맥 허그미'). 남은 말이 아는 단어면 그만
        w = next((w for w in ws if k.startswith(w, start) and end - start - len(w) >= 2), None)
        if not w:
            break
        start += len(w)
        cuts.append(start)
    cuts.sort()
    if not cuts:
        return ""
    bounds = [0] + cuts + [len(k)]
    return " ".join(raw[a:b] for a, b in zip(bounds, bounds[1:]) if a < b)


def spacing_words(query: str, tokens: list[str] | None = None) -> list[str]:
    """띄어쓰기 기준으로 쓸 단어: 검색어 단어(한 글자 '맥'도) + 지역 이름 + 업종·특징·꾸밈말 (두 글자 이상)"""
    from region import REGIONS
    common = (CATEGORY_WORDS | set(TOPIC_VOCAB) | MENU_VOCAB | set(LOCATION_MODIFIERS) | set(SUFFIX_MODIFIERS)
              | set(SIMILAR_HINT_SUFFIXES) | set(BRAND_SUFFIXES) | {"제작", "업체", "가격", "할인", "판매"})
    places = set(SIDO_ALIASES) | {a for al in SIDO_ALIASES.values() for a in al} | {_short(g) for gs in REGIONS.values() for g in gs} | {_gu_word(g) for gs in REGIONS.values() for g in gs}
    words = [t for t in (tokens or []) + query.split() if t]
    return words + [w for w in common | places if len(w) >= 2]


def space_forms(keyword: str, words, limit: int = SPACING_FORMS) -> list[str]:
    """
    띄어 쓰는 방법 여러 가지. '부산해운대암소갈비' → 다 띄운 '부산 해운대 암소 갈비' 와
    한 군데씩 붙인 '부산 해운대 암소갈비', '부산해운대 암소 갈비', '부산 해운대암소 갈비' …
    """
    full = space_form(keyword, words)
    if not full:
        return []
    parts = full.split(" ")
    forms = [full]
    for j in range(len(parts) - 2, -1, -1):  # 뒤쪽부터 한 군데씩 붙이기 ('암소 갈비' → '암소갈비' 먼저)
        merged = parts[:j] + [parts[j] + parts[j + 1]] + parts[j + 2:]
        if len(merged) > 1:
            forms.append(" ".join(merged))
    return list(dict.fromkeys(forms))[:limit]


def check_spacing(api: OpenApiClient, df: pd.DataFrame, words, limit: int = SPACING_LIMIT,
                  workers: int = 12) -> pd.DataFrame:
    """
    상위 키워드마다 띄어 쓴 여러 형태('부산 해운대 암소갈비', '부산 해운대 암소 갈비' …)의 최근 30일 블로그 글을
    직접 세어, 가장 적은 형태가 붙여 쓴 형태보다 20% 넘게 적으면 **키워드를 띄어 쓴 형태로 바꾸고**
    발행량·포화지수·추천점수도 그 형태 기준으로 다시 계산한다. ('대구맛집' → '대구 맛집')
    붙인 칸: '띄어쓰기'('␣ 띄어 쓰기 추천' 또는 ''), '붙여 쓴 형태', '붙여 쓴 월 블로그 발행'
    """
    if df is None or df.empty or "키워드" not in df.columns:
        return df
    df = df.copy()
    recent = "월 블로그 발행" in df.columns and df["월 블로그 발행"].notna().any()
    col = "월 블로그 발행" if recent else "블로그 누적 발행량"
    df["띄어쓰기"], df["붙여 쓴 형태"], df["붙여 쓴 월 블로그 발행"] = "", "", None
    if col not in df.columns:
        return df
    jobs = {}
    for i, kw in df["키워드"].head(limit).items():
        fs = space_forms(kw, words)
        if fs:
            jobs[i] = fs

    def month(s: str):
        try:
            total = api.blog_total(s)
            if not recent:
                return total
            n, _ = api.blog_recent_count(s)
            if n == 0 and total >= SUSPECT_TOTAL:
                return None  # 세지 못한 형태는 비교에서 뺀다 ('제주 도항공권' 0개 오판)
            return min(n, total)
        except Exception:
            return None

    # 누적 글 수는 띄어쓰기와 상관없이 같게 나오는 경우가 많아서, 형태마다 최근 30일 글을 직접 센다
    forms = sorted({f for fs in jobs.values() for f in fs})
    with ThreadPoolExecutor(max_workers=workers) as ex:
        counts = dict(zip(forms, ex.map(month, forms)))
    changed = False
    for i, fs in jobs.items():
        ok = [f for f in fs if counts.get(f) is not None]
        cur = df.at[i, col]
        if not ok or cur is None or pd.isna(cur):
            continue
        best = min(ok, key=lambda f: (counts[f], fs.index(f)))
        n = int(counts[best])
        if n >= cur * SPACING_GAP:
            continue  # 띄어 써도 별 차이 없음 → 붙여 쓴 그대로 둔다
        df.at[i, "붙여 쓴 형태"], df.at[i, "붙여 쓴 월 블로그 발행"] = df.at[i, "키워드"], int(cur)
        df.at[i, "키워드"], df.at[i, "띄어쓰기"] = best, "␣ 띄어 쓰기 추천"
        df.at[i, col] = n
        changed = True
        if recent and "월간 검색량" in df.columns:  # 띄어 쓴 형태 기준으로 포화지수·추천점수 다시 계산
            vol = max(df.at[i, "월간 검색량"], 1)
            cafe = df.at[i, "월 카페 발행"] if "월 카페 발행" in df.columns and not pd.isna(df.at[i, "월 카페 발행"]) else 0
            df.at[i, "월 전체 발행"] = int(n + cafe)
            df.at[i, "블로그 포화(%)"] = round(n / vol * 100, 2)
            sat = round((n + cafe) / vol * 100, 2)
            df.at[i, "전체 포화(%)"] = df.at[i, "포화지수(%)"] = sat
            lv = sat_level(sat)[0]
            df.at[i, "경쟁도"] = df.at[i, "등급"] = f"{SAT_EMOJI[lv]} {lv}"
            if "추천점수" in df.columns:
                df.at[i, "추천점수"] = recommend_score(df.at[i, "월간 검색량"], sat, True)
            df.at[i, "추정"] = False
    if changed and "추천점수" in df.columns:
        df = df.sort_values("추천점수", ascending=False, kind="stable").reset_index(drop=True)
    return df


def spacing_probe(api: OpenApiClient, keyword: str) -> list[dict]:
    """
    시험용: 네이버 검색 API 가 띄어쓰기·따옴표를 구분하는지 본다. (블랙키위는 '부산해운대암소갈비' 3,000 /
    '부산 해운대 암소갈비' 1,500 처럼 다르게 나오는데, API 는 거의 같게 나와서)
    붙여 쓴 / 띄어 쓴 / "붙여 쓴" / "띄어 쓴" 네 가지의 누적·최근 30일 블로그 글 수를 센다.
    """
    glued = keyword.replace(" ", "")
    spaced = keyword.strip() if " " in keyword.strip() else space_form(glued, spacing_words(keyword))
    qs = [glued] + ([spaced] if spaced and spaced != glued else [])
    qs += [f'"{q}"' for q in qs]

    def one(q: str) -> dict:
        try:
            total = api.blog_total(q)
            n, est = api.blog_recent_count(q)
            return {"검색어": q, "누적": total, "최근 30일": min(n, total), "추정": est}
        except Exception as e:
            return {"검색어": q, "오류": str(e)[:100]}
    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            return list(ex.map(one, qs))
    except Exception:
        return []


# ---------------------------------------------------------------------------
# ✍️ 블로그 제목 추천: 메인 키워드 + 서브 키워드를 넣되, 상위 노출된 다른 블로그 제목과 덜 겹치게
#   (데이터랩툴즈의 '제목 유사율'과 같은 생각 — 공식은 공개돼 있지 않아 글자 2개씩 겹치는 정도로 추정한다)
# ---------------------------------------------------------------------------

TITLE_VERSION = 1

# 업종별 제목 끝말 (다른 블로그 제목에 많이 쓰인 말은 자동으로 뒤로 밀린다)
TITLE_PHRASES = {
    "맛집": ["모임 하기 좋은 곳", "웨이팅 없이 다녀온 곳", "부모님 모시고 간 곳", "회식 장소로 딱인 곳", "재방문 의사 생긴 곳",
           "점심 메뉴 고민 끝", "현지인이 아끼는 곳", "가족 외식 장소", "단체석 넓은 곳", "주차 편한 곳",
           "저녁 한 끼 든든한 곳", "친구랑 수다 떨기 좋은 곳", "메뉴 하나하나 정성 가득", "첫 방문 솔직 기록", "포장도 되는 곳"],
    "카페": ["조용히 작업하기 좋은 곳", "디저트 맛있는 곳", "사진 잘 나오는 곳", "주차 편한 곳", "창가 자리 예쁜 곳",
           "케이크 맛집", "대화하기 좋은 곳", "아이랑 가기 좋은 곳", "오래 머물기 좋은 곳", "원두 고르는 재미"],
    "숙소": ["가족 여행 숙소", "가성비 좋은 숙소", "조식 괜찮은 곳", "뷰가 좋은 숙소", "주차 편한 숙소",
           "깨끗한 객실 후기", "커플 여행 숙소", "아이랑 묵기 좋은 곳", "체크인부터 체크아웃까지", "위치 좋은 숙소"],
    "기본": ["직접 써 본 솔직 기록", "고르기 전에 꼭 볼 것", "처음 사는 분께", "한 달 써 본 기록", "실패 없는 선택법",
           "장단점 정리", "가격 비교 정리", "알아두면 좋은 점", "꼼꼼하게 비교한 기록", "선택 기준 정리"],
}


def _bigrams(s: str) -> list[str]:
    t = re.sub(r"[^가-힣a-z0-9]", "", _norm(s))
    return [t[i:i + 2] for i in range(len(t) - 1)]


def title_similarity(a: str, b: str) -> float:
    """두 제목이 얼마나 비슷한지(%) — 띄어쓰기·기호를 빼고 글자 2개씩 묶어 겹치는 비율 (같은 묶음은 개수까지 센다)"""
    x, y = _bigrams(a), _bigrams(b)
    if not x or not y:
        return 0.0
    from collections import Counter
    common = sum((Counter(x) & Counter(y)).values())
    return round(2 * common / (len(x) + len(y)) * 100, 1)


def title_score(title: str, others: list[str]) -> tuple[float, str]:
    """다른 블로그 제목들과의 유사율 — 가장 비슷한 제목과의 값(%)과 그 제목"""
    best, who = 0.0, ""
    for o in others:
        s = title_similarity(title, o)
        if s > best:
            best, who = s, o
    return best, who


def _title_kind(keyword: str) -> str:
    k = _norm(keyword)
    if any(w in k for w in ("카페", "디저트", "베이커리", "빵집")):
        return "카페"
    if any(w in k for w in ("숙소", "펜션", "호텔", "모텔", "게스트하우스", "리조트", "글램핑", "캠핑")):
        return "숙소"
    if any(w in k for w in ("맛집", "식당", "밥집", "횟집", "술집")) or any(m in k for m in MENU_VOCAB if len(m) >= 2):
        return "맛집"
    return "기본"


def recommend_titles(ad: SearchAdClient | None, api: OpenApiClient, keyword: str, subs: list[str] | None = None,
                     extras: list[str] | None = None, n: int = 10, min_sub_volume: int = 300) -> dict:
    """
    메인 키워드(대구맛집)로 상위 노출된 블로그 제목 100개를 모아, 그 제목들과 덜 겹치는 제목을 만든다.
      - 메인 키워드는 맨 앞, 서브 키워드 1~2개 (직접 넣은 것 먼저, 없으면 검색광고 연관 키워드 중 검색량 많은 것)
      - 끝말은 업종별 문구 + 직접 넣은 특징(업장 이름·메뉴 …)
      - 유사율 = 다른 제목 중 가장 비슷한 것과의 비율(%). 낮을수록 좋다
    """
    main = keyword.strip()
    mn = _norm(main)
    out: dict = {"keyword": main, "titles": pd.DataFrame(), "competitors": [], "subs": [], "crowded": [],
                 "version": TITLE_VERSION}
    if not mn:
        return out

    # 1) 상위 노출 제목 (정확도순 = 지금 상위에 보이는 글)
    titles = []
    for q in dict.fromkeys([main, mn]):
        for it in api.blog_items(q, 100):
            t = _clean(it.get("title", ""))
            if t and t not in titles:
                titles.append(t)
    out["competitors"] = titles

    # 2) 서브 키워드
    subs = [s.strip() for s in (subs or []) if s.strip()]
    if ad is not None and len(subs) < 4:
        try:
            rel = ad.keyword_tool([mn])
        except Exception:
            rel = []
        auto = [r["키워드"] for r in sorted(rel, key=lambda r: r["월간 검색량"], reverse=True)
                if r["월간 검색량"] >= min_sub_volume and mn not in _norm(r["키워드"]) and _norm(r["키워드"]) not in mn]
        for a in auto:
            if len(subs) >= 6:
                break
            if all(_norm(a) not in _norm(s) and _norm(s) not in _norm(a) for s in subs):
                subs.append(a)
    out["subs"] = subs

    # 3) 다른 제목에 많이 쓰인 말 (피하면 유사율이 내려간다)
    words: dict[str, int] = {}
    for t in titles:
        for w in set(re.findall(r"[가-힣A-Za-z0-9]{2,}", t)):
            if _norm(w) != mn:
                words[w] = words.get(w, 0) + 1
    out["crowded"] = sorted(words.items(), key=lambda x: x[1], reverse=True)[:15]

    # 4) 후보 만들기
    phrases = [e.strip() for e in (extras or []) if e.strip()] + TITLE_PHRASES[_title_kind(main)]
    cands: dict[str, dict] = {}

    def add(parts: list[str], used: list[str], phrase: str):
        t = " ".join(p for p in parts if p)
        if 15 <= len(t) <= 40 and t not in cands:
            cands[t] = {"used": used, "phrase": phrase}

    for p in phrases:
        add([main, p], [], p)
        for i, s1 in enumerate(subs):
            add([main, s1, p], [s1], p)
            for s2 in subs[i + 1:]:
                add([main, s1, s2, p], [s1, s2], p)

    rows = []
    for t, c in cands.items():
        sim, who = title_score(t, titles)
        rows.append({"추천 제목": t, "유사율(%)": sim, "가장 비슷한 제목": who, "서브 키워드": ", ".join(c["used"]),
                     "글자 수": len(t), "_n": len(c["used"]), "_phrase": c["phrase"]})
    if not rows:
        return out
    df = pd.DataFrame(rows)
    # 서브 키워드가 1~2개 들어간 제목을 먼저, 그다음 유사율 낮은 순
    df["_order"] = df["유사율(%)"] - df["_n"].clip(upper=2) * 3
    df = df.sort_values(["_order", "글자 수"]).reset_index(drop=True)
    # 같은 끝말·같은 서브 키워드만 반복되지 않게 고른다
    pick, seen_p, seen_s = [], {}, {}
    for _, r in df.iterrows():
        if seen_p.get(r["_phrase"], 0) >= 1 or seen_s.get(r["서브 키워드"], 0) >= 2:
            continue
        pick.append(r)
        seen_p[r["_phrase"]] = seen_p.get(r["_phrase"], 0) + 1
        seen_s[r["서브 키워드"]] = seen_s.get(r["서브 키워드"], 0) + 1
        if len(pick) >= n:
            break
    out["titles"] = pd.DataFrame(pick)[["추천 제목", "유사율(%)", "서브 키워드", "글자 수", "가장 비슷한 제목"]]
    return out


# ---------------------------------------------------------------------------
# 📰 상위 글 분석: 큰 키워드로 상위에 보이는 블로그 글의 제목·본문이 어떻게 쓰였는지 숫자로 비교
#   (네이버는 순위 기준을 공개하지 않는다 → '왜 1위인가'를 확정하지 않고 상위 글들의 공통점을 보여 준다)
# ---------------------------------------------------------------------------

TOP_VERSION = 1


def parse_post(html: str, keyword: str) -> dict:
    """블로그 글 HTML → 본문 글자 수·사진·소제목·지도·동영상·링크 수, 본문 키워드 반복 수"""
    import html as _h
    if not html:
        return {}
    start = next((html.find(m) for m in ("se-main-container", "postViewArea", "post-view") if html.find(m) >= 0), 0)
    end = min([i for i in (html.find(m, start) for m in ("post_footer_contents", "wrap_postcomment", "post-btn",
                                                         "area_sympathy")) if i > start] or [len(html)])
    body = html[start:end]
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", body)
    text = _h.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text).strip()
    paras = [p for p in re.split(r"\s{2,}|\n", _h.unescape(re.sub(r"(?i)</p>|<br\s*/?>", "\n", body))) if p.strip()]
    kn = _norm(keyword)
    flat = _norm(text)
    imgs = len(re.findall(r"se-image-resource|se_mediaImage|class=\"se-sticker", body)) - \
        len(re.findall(r"class=\"se-sticker", body))
    if imgs <= 0:
        imgs = len(re.findall(r"<img[^>]+(postfiles|blogfiles|phinf)", body))
    first = _norm(text[:300])
    return {
        "본문 글자 수": len(text.replace(" ", "")),
        "사진 수": max(imgs, 0),
        "소제목 수": len(re.findall(r"se-section-sectionTitle|se-quotation", body)),
        "지도": bool(re.search(r"se-placesMap|se-map|se_map", body)),
        "동영상": bool(re.search(r"se-video|se_mediaVideo|se-oembed", body)),
        "링크": len(re.findall(r"se-oglink|se_og", body)),
        "본문 키워드 수": flat.count(kn) if kn else 0,
        "첫 부분에 키워드": bool(kn and kn in first),
        "_paras": len(paras),
    }


def analyze_top_posts(api: OpenApiClient, keyword: str, n: int = 10, fetch=None) -> dict:
    """
    키워드로 상위에 보이는 블로그 글 n개(검색 API 정확도순)의 제목과 본문을 분석한다.
    fetch: 글 링크 → HTML (테스트에서 바꿔 끼운다). 본문을 못 받은 글은 제목만 분석한다.
    """
    from naver_api import blog_post_html
    fetch = fetch or blog_post_html
    kw = keyword.strip()
    kn = _norm(kw)
    items = api.blog_items(kw, n)[:n]

    def one(args):
        i, it = args
        title = _clean(it.get("title", ""))
        tn = _norm(title)
        pos = tn.find(kn) if kn else -1
        row = {"순위": i, "제목": title, "블로그": it.get("bloggername", ""),
               "작성일": (lambda d: f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else d)(it.get("postdate", "")),
               "제목 글자 수": len(title),
               "제목 키워드 위치": "맨 앞" if pos == 0 else "중간·뒤" if pos > 0 else
               ("띄어서 포함" if all(_norm(w) in tn for w in kw.split()) and " " in kw else "없음"),
               "링크": it.get("link", ""), "본문": "못 읽음"}
        try:
            info = parse_post(fetch(it.get("link", "")), kw)
        except Exception:
            info = {}
        if info and info["본문 글자 수"] > 50:
            row.update({k: v for k, v in info.items() if not k.startswith("_")})
            row["본문"] = "읽음"
        return row

    with ThreadPoolExecutor(max_workers=5) as ex:
        rows = list(ex.map(one, enumerate(items, 1)))
    df = pd.DataFrame(rows)
    out = {"keyword": kw, "df": df, "summary": {}, "reasons": [], "guide": [], "title_words": [],
           "version": TOP_VERSION}
    if df.empty:
        return out

    # 제목에 함께 쓰인 말
    words: dict[str, int] = {}
    for t in df["제목"]:
        for w in set(re.findall(r"[가-힣A-Za-z0-9]{2,}", t)):
            if _norm(w) != kn and _norm(w) not in kn:
                words[w] = words.get(w, 0) + 1
    out["title_words"] = sorted(words.items(), key=lambda x: x[1], reverse=True)[:15]

    total = len(df)
    front = int((df["제목 키워드 위치"] == "맨 앞").sum())
    has_kw = int((df["제목 키워드 위치"] != "없음").sum())
    s = {"글 수": total, "제목 평균 글자 수": round(df["제목 글자 수"].mean()), "제목에 키워드": has_kw,
         "제목 맨 앞 키워드": front}
    read = df[df["본문"] == "읽음"] if "본문 글자 수" in df.columns else df.iloc[0:0]
    s["본문 읽은 글"] = len(read)
    reasons = [f"제목: {total}개 중 {has_kw}개가 키워드를 넣었고, {front}개는 **맨 앞**에 두었어요. "
               f"평균 {s['제목 평균 글자 수']}자예요."]
    guide = [f"제목은 {max(15, s['제목 평균 글자 수'] - 5)}~{s['제목 평균 글자 수'] + 5}자, "
             f"‘{kw}’를 {'맨 앞에' if front * 2 >= total else '제목 안에'} 넣기"]
    if out["title_words"]:
        common = ", ".join(w for w, c in out["title_words"][:5] if c * 3 >= total)
        if common:
            reasons.append(f"제목에 함께 많이 쓴 말: {common} → 사람들이 같이 찾는 말이에요 (그대로 쓰면 제목 유사율은 올라가요).")
    if len(read):
        med = lambda c: int(read[c].median())  # noqa: E731
        s.update({"본문 글자 수(중간값)": med("본문 글자 수"), "사진 수(중간값)": med("사진 수"),
                  "본문 키워드 수(중간값)": med("본문 키워드 수"), "소제목 수(중간값)": med("소제목 수"),
                  "지도 넣은 글": int(read["지도"].sum()), "동영상 넣은 글": int(read["동영상"].sum()),
                  "첫 부분에 키워드": int(read["첫 부분에 키워드"].sum())})
        r = len(read)
        reasons.append(f"본문: 읽은 {r}개 글의 중간값은 **{s['본문 글자 수(중간값)']:,}자**, 사진 **{s['사진 수(중간값)']}장**, "
                       f"본문에 키워드 **{s['본문 키워드 수(중간값)']}번**이에요.")
        if s["지도 넣은 글"] * 2 >= r:
            reasons.append(f"{r}개 중 {s['지도 넣은 글']}개가 **장소(지도)**를 넣었어요 → 위치 정보가 있는 글을 좋게 보는 것으로 보여요.")
        if s["첫 부분에 키워드"] * 2 >= r:
            reasons.append(f"{r}개 중 {s['첫 부분에 키워드']}개가 **글 첫 부분**에 키워드를 썼어요.")
        if s["동영상 넣은 글"] * 3 >= r:
            reasons.append(f"{r}개 중 {s['동영상 넣은 글']}개가 동영상을 넣었어요.")
        guide += [f"본문 {s['본문 글자 수(중간값)']:,}자 안팎 (상위 글 중간값)",
                  f"사진 {s['사진 수(중간값)']}장 안팎, 직접 찍은 사진으로",
                  f"본문에 ‘{kw}’ {max(2, s['본문 키워드 수(중간값)'])}번 안팎 — 억지로 반복하지 말고 자연스럽게",
                  "첫 문단에 키워드와 무엇을 다룬 글인지 쓰기"]
        if s["지도 넣은 글"] * 2 >= r:
            guide.append("장소(지도) 넣기")
        if s["소제목 수(중간값)"] >= 2:
            guide.append(f"소제목·인용구로 {s['소제목 수(중간값)']}개 정도 나누기")
    dates = pd.to_datetime(df["작성일"], errors="coerce").dropna()
    if len(dates):
        recent = int((dates >= pd.Timestamp(date.today() - timedelta(days=90))).sum())
        s["최근 3개월 글"] = recent
        reasons.append(f"작성일: {len(dates)}개 중 {recent}개가 최근 3개월 글이에요"
                       + (" → 최신 글이 잘 올라오는 키워드예요." if recent * 2 >= len(dates)
                          else " → 오래된 글도 계속 상위에 있어요. 블로그 자체의 힘(꾸준함·전문성)이 큰 키워드로 보여요."))
    out["summary"], out["reasons"], out["guide"] = s, reasons, guide
    return out
