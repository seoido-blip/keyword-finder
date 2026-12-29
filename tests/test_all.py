"""
가짜(모의) 네이버 응답으로 핵심 로직을 점검하는 테스트. 실제 API 를 쓰지 않는다.

실행:  python tests/test_all.py      (모두 통과하면 '✅ 전부 통과' 출력)
"""

import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pandas as pd  # noqa: E402

import analyzer  # noqa: E402
import naver_api  # noqa: E402
from naver_api import OpenApiClient, SearchAdClient  # noqa: E402
from region import extract_neighborhoods, keyword_forms, parse_region  # noqa: E402

# 테스트에서는 기다리지 않는다
_real_sleep = naver_api.time.sleep
naver_api.time.sleep = lambda *_: None
naver_api.USE_CACHE = False  # 테스트마다 가짜 응답이 달라서 저장 결과를 쓰지 않는다
analyzer.time.sleep = lambda *_: None


# ---------------------------------------------------------------- 가짜 응답
class R:
    def __init__(self, j, code=200):
        self.j, self.status_code, self.text = j, code, "err"

    def json(self):
        return self.j


def kw_row(k, pc, mo):
    return {"relKeyword": k, "monthlyPcQcCnt": pc, "monthlyMobileQcCnt": mo, "monthlyAvePcClkCnt": 1,
            "monthlyAveMobileClkCnt": 1, "monthlyAvePcCtr": 1, "monthlyAveMobileCtr": 1, "plAvgDepth": 5,
            "compIdx": "중간"}


class FakeNaver:
    """검색광고(keywordstool) + 블로그/카페 검색을 흉내 낸다."""

    def __init__(self, volumes, related, blog_total, cafe_total=None, recent=None):
        self.volumes, self.related = volumes, related
        self.blog_total_fn = blog_total
        self.cafe_total_fn = cafe_total or (lambda q: blog_total(q) // 2)
        self.recent = recent or {}

    def get(self, url, params=None, headers=None, timeout=None):
        if "keywordstool" in url:
            assert " " not in params["hintKeywords"], "검색광고 API 는 공백을 허용하지 않음"
            ks = []
            for h in params["hintKeywords"].split(","):
                ks += self.related.get(h, [h] if h in self.volumes else [])
            return R({"keywordList": [kw_row(k, *self.volumes[k]) for k in dict.fromkeys(ks)]})
        q = params["query"]
        if params.get("sort") == "date":  # 최근 글: 하루 n개씩
            # 띄어 쓴 형태가 따로 없으면 붙여 쓴 형태와 같게 본다 (실제 API 도 대개 비슷하게 나옴)
            per_day = self.recent.get(q, self.recent.get(q.replace(" ", ""), 0))
            if per_day == 0:
                return R({"total": 0, "items": []})
            start = params["start"]
            today = date.today().toordinal()
            items = [{"postdate": date.fromordinal(today - (start - 1 + i) // per_day).strftime("%Y%m%d")}
                     for i in range(100)]
            return R({"total": 999999, "items": items})
        total = self.cafe_total_fn(q) if "cafe" in url else self.blog_total_fn(q)
        return R({"total": total, "items": []})


# ---------------------------------------------------------------- 테스트들
def test_region_parse():
    cases = {
        "대구 동구 맛집": ("대구", "동구", "맛집"),
        "대구동구맛집": ("대구", "동구", "맛집"),
        "수성구 카페": ("대구", "수성구", "카페"),
        "포항 맛집": ("경북", "포항시", "맛집"),
        "부산 해운대 맛집": ("부산", "해운대구", "맛집"),
    }
    for q, (sd, gu, cat) in cases.items():
        r = parse_region(q)
        assert r and (r["sido"], r["gu"], r["category"]) == (sd, gu, cat), (q, r)
    assert parse_region("팔공산 맛집") is None  # 행정구역이 없으면 None → 블로그 언급으로 추정
    assert keyword_forms("대구", "수성구", "맛집")[0] == "대구수성구맛집"


def test_neighborhood_extract():
    r = parse_region("대구 동구 맛집")
    kws = ["동촌맛집", "대구율하맛집", "부산맛집", "수성구맛집", "대구동구고기맛집", "주변맛집", "해운대맛집", "진천동맛집"]
    names = [n for n, _ in extract_neighborhoods(r, kws)]
    assert "동촌" in names and "율하" in names and "진천동" in names
    for bad in ["부산", "수성구", "고기", "주변", "해운대"]:
        assert bad not in names, bad


def test_variants():
    v = analyzer.variant_keywords("팔공산", "맛집")
    for k in ["팔공산근처맛집", "팔공산주변맛집", "팔공산밥집", "팔공산식당", "팔공산맛집추천"]:
        assert k in v, k
    assert "팔공산맛집" not in v  # 검색어 자체는 제외


def test_monthly_enrichment_matches_blackkiwi():
    """팔공산갓바위: 월 블로그 700, 누적 56,173 → 블랙키위(700/160/860, 1.78%)와 비슷해야 한다."""
    class A:
        def blog_total(self, k): return 56173
        def cafe_total(self, k): return 12000
        def blog_recent_count(self, k): return 700, False
    df = pd.DataFrame([{"키워드": "팔공산갓바위", "PC 검색량": 4020, "모바일 검색량": 35200, "월간 검색량": 39220,
                        "PC 클릭수": 0, "모바일 클릭수": 0}])
    out = analyzer.enrich_with_documents(A(), df).iloc[0]
    assert out["월 블로그 발행"] == 700
    assert 140 <= out["월 카페 발행"] <= 170
    assert abs(out["블로그 포화(%)"] - 1.78) < 0.01
    assert "매우 낮음" in out["경쟁도"]


def test_estimate_caps():
    """날짜순 검색이 누적보다 크게 나와도 카페 추정이 폭주하지 않아야 한다."""
    class A:
        def blog_total(self, k): return 5000
        def cafe_total(self, k): return 400000
        def blog_recent_count(self, k): return 16000, True
    df = pd.DataFrame([{"키워드": "x", "PC 검색량": 1, "모바일 검색량": 1, "월간 검색량": 1000,
                        "PC 클릭수": 0, "모바일 클릭수": 0}])
    out = analyzer.enrich_with_documents(A(), df).iloc[0]
    assert out["월 블로그 발행"] <= 5000
    assert out["월 카페 발행"] <= 400000 * 0.2


def test_retry_and_failure():
    calls = {"flaky": 0}

    class S:
        def get(self, url, params=None, headers=None, timeout=None):
            q = params["query"]
            if q == "bad":
                return R({}, 429)
            if q == "flaky":
                calls["flaky"] += 1
                if calls["flaky"] < 3:
                    return R({}, 429)
            return R({"total": 500, "items": []})
    api = OpenApiClient("i", "c", session=S())
    df = pd.DataFrame([{"키워드": k, "PC 검색량": 1, "모바일 검색량": 1, "월간 검색량": 1000,
                        "PC 클릭수": 0, "모바일 클릭수": 0} for k in ["ok", "bad", "flaky"]])
    out = analyzer.enrich_with_documents(api, df).set_index("키워드")
    assert pd.isna(out.loc["ok", "오류"]) and pd.isna(out.loc["flaky", "오류"])
    assert "429" in out.loc["bad", "오류"]


def test_discover_finds_variants():
    vol = {"팔공산맛집": (1000, 9000), "팔공산카페": (800, 7000), "대구맛집": (20000, 90000), "팔공산": (5000, 30000),
           "팔공산근처맛집": (200, 1500), "팔공산밥집": (40, 300), "팔공산오리고기": (300, 2500)}
    rel = {"팔공산맛집": ["팔공산맛집", "팔공산카페", "대구맛집", "팔공산", "팔공산오리고기"]}
    s = FakeNaver(vol, rel, blog_total=lambda q: 20000, recent={k: 5 for k in vol})
    df, info = analyzer.discover(SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s),
                                 "팔공산 맛집", match="first", min_volume=100)
    found = dict(info["variants"])
    assert "팔공산근처맛집" in found and "팔공산밥집" in found
    assert "대구맛집" not in set(df["키워드"])  # 주제어(팔공산) 없는 키워드는 제외
    assert (df.loc[df["키워드"] == "팔공산근처맛집", "출처"] == "비슷한 표현").all()


def test_region_verification():
    """'대구 동구 X' 가 다른 구보다 많이 언급될 때만 동구 동네로 인정."""
    home = {"동촌": "동구", "율하": "동구", "동성로": "중구", "마산": None}
    vol = {"대구동구맛집": (2000, 9000), "동촌맛집": (800, 6000), "율하맛집": (500, 4000),
           "동성로맛집": (8000, 30000), "마산맛집": (5000, 20000)}
    for g in ["중구", "서구", "남구", "북구", "수성구", "달서구"]:
        vol[f"대구{g}맛집"] = (500, 2000)
    rel = {"대구동구맛집": ["대구동구맛집", "동촌맛집", "율하맛집", "동성로맛집", "마산맛집"]}

    def blog_total(q):
        parts = q.split()
        name = parts[-1]
        h = home.get(name, "동구")
        if len(parts) == 1:
            return 100000
        if len(parts) == 2:
            return 60000 if h else 1000
        return 20000 if parts[1] == h else 3000
    s = FakeNaver(vol, rel, blog_total=blog_total)
    out = analyzer.discover_region(SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s),
                                   "대구 동구 맛집", count_recent=False)
    hoods = set(out["df"].loc[out["df"]["구분"] == "동네·명소", "지역"])
    assert {"동촌", "율하"} <= hoods, hoods
    assert "동성로" not in hoods and "마산" not in hoods
    assert "동성로" in out["rejected"]


def test_place_keywords():
    """'부산 해운대 스미스씨네농장' → 업종·메뉴·후기 특징 + 업장 좌표 근처 명소로 키워드를 만든다."""
    assert analyzer.looks_like_place("부산 해운대 스미스씨네농장")
    assert not analyzer.looks_like_place("부산 해운대 맛집") and not analyzer.looks_like_place("대구 동구 브런치카페")
    assert analyzer.place_category_words("음식점>양식") == ["맛집", "양식"]

    vol = {"해운대맛집": (5000, 40000), "부산해운대구맛집": (300, 2000), "해운대구맛집": (200, 1500),
           "해운대양식": (100, 900), "해운대브런치": (800, 7000), "해운대파스타": (300, 2500),
           "중동맛집": (50, 400), "스미스씨네농장": (40, 300), "스미스씨네농장메뉴": (2, 3),
           "해운대오션뷰맛집": (150, 1200), "서면맛집": (9000, 50000), "해운대": (30000, 200000),
           "달맞이길맛집": (400, 3000), "해운대와인": (100, 600), "해운대오션뷰": (100, 600),
           "해운대스테이크": (200, 1500), "해운대스테이크맛집": (100, 800), "해리단길파스타": (150, 1000),
           "해운대파스타맛집": (200, 1500), "센텀시티맛집": (3000, 20000), "센텀시티근처맛집": (100, 900),
           "센텀시티스테이크": (60, 400), "동백역맛집": (200, 1500), "해리단길맛집": (500, 4000)}
    rel = {"해운대맛집": ["해운대맛집", "해운대오션뷰맛집", "서면맛집", "해운대", "달맞이길맛집"],
           "해운대파스타": ["해운대파스타", "해리단길파스타", "해운대파스타맛집"]}
    # 좌표(위도, 경도): 업장에서 3km 안 = 센텀시티·동백역·해리단길 / 밖 = 달맞이길(3.0km 넘음)·서면
    spots = {"스미스씨네농장": (35.170, 129.150), "센텀시티": (35.169, 129.131), "동백역": (35.161, 129.148),
             "해리단길": (35.164, 129.162), "달맞이길": (35.158, 129.180), "서면": (35.157, 129.059)}

    def item(title, extra=None):
        lat, lon = spots[title]
        return {"title": title, "mapx": str(int(lon * 1e7)), "mapy": str(int(lat * 1e7)), **(extra or {})}
    ours = item("스미스씨네농장", {"category": "음식점>양식", "address": "부산광역시 해운대구 중1동 1234",
                                "roadAddress": "부산 해운대구 해운대로 1"})
    ours["title"] = "<b>스미스씨네농장</b>"
    rivals = [ours,
              {"title": "해운대파스타하우스", "category": "음식점>양식", "address": "부산광역시 해운대구 우동 1"},
              {"title": "서면비스트로", "category": "음식점>양식", "address": "부산광역시 부산진구 부전동 1"}]
    posts = {"스미스씨네농장": ["스미스씨네농장 브런치 파스타 후기 센텀시티 근처", "해운대 스미스씨네농장 브런치 맛집 동백역",
                          "스미스씨네농장 파스타 데이트 센텀시티 데이트", "다른 가게 이야기",
                          "스미스씨네농장 브런치 동백역 근처"],
             "해운대파스타하우스": ["해운대파스타하우스 와인 오션뷰", "해운대파스타하우스 와인 파스타",
                              "해운대파스타하우스 오션뷰 데이트"]}
    home = {"서면": "부산진구", "달맞이길": "해운대구", "해리단길": "해운대구", "센텀시티": "해운대구", "동백역": "해운대구"}

    def blog_total(q):
        parts = q.split()
        if parts[-1] not in home:
            return 3000
        return {1: 10000, 2: 5000}.get(len(parts), 3000 if len(parts) == 3 and parts[1] == home[parts[-1]] else 50)
    fake = FakeNaver(vol, rel, blog_total=blog_total, recent={k: 1 for k in vol})

    class S(FakeNaver):
        def get(self, url, params=None, headers=None, timeout=None):
            if "local" in url:
                assert params["sort"] == "random"
                q = params["query"]
                if "양식" in q or "브런치" in q:
                    return R({"items": rivals})
                for spot in spots:
                    if spot != "스미스씨네농장" and spot in q:
                        return R({"items": [item(spot)]})
                return R({"items": [ours] if "스미스" in q else []})
            if "blog" in url and params.get("display") == 100 and params.get("sort") == "sim":
                ps = posts.get(params["query"], [])
                return R({"total": len(ps), "items": [{"title": t, "description": ""} for t in ps]})
            return fake.get(url, params, headers, timeout)

    s = S(vol, rel, blog_total=blog_total)
    ad, api = SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s)
    out = analyzer.discover_place(ad, api, "부산 해운대 스미스씨네농장", min_volume=50, menus=["스테이크"])
    assert out["name"] == "스미스씨네농장"
    assert out["place"]["category"] == "음식점>양식" and out["region"]["gu"] == "해운대구"
    assert out["region"]["dong"] == "중동" and out["place"]["coords"] == (35.17, 129.15)
    topics = dict(out["topics"])
    assert "브런치" in topics and "파스타" in topics and out["docs"] == 4  # 이름 없는 글은 세지 않는다
    df = out["df"].set_index("키워드")
    for k in ["해운대맛집", "해운대브런치", "해운대파스타", "해운대오션뷰맛집", "스미스씨네농장", "중동맛집"]:
        assert k in df.index, k
    assert "서면맛집" not in df.index  # 다른 동네 연관 키워드는 뺀다
    assert "스미스씨네농장메뉴" not in df.index  # 업장 이름 키워드도 검색량 10 미만은 뺀다
    assert df.loc["해운대맛집", "구분"] == "지역+업종"
    assert df.loc["해운대오션뷰맛집", "구분"] == "연관 키워드"

    # 메뉴: 직접 넣은 메뉴(스테이크) + 후기에 자주 나온 메뉴(브런치·파스타)
    assert out["menus"] == ["스테이크", "브런치", "파스타"], out["menus"]
    assert out["menu_source"]["스테이크"] == "직접 입력" and out["menu_source"]["파스타"] == "후기"
    for k in ["해운대스테이크", "해운대스테이크맛집", "해운대파스타맛집", "해운대브런치"]:
        assert df.loc[k, "구분"] == "지역+메뉴", k
    assert df.loc["해운대스테이크", "메뉴"] == "스테이크"

    # 비슷한 업장: 같은 구 업장만, 후기 공통 특징 중 메뉴가 아닌 것(오션뷰)만 더한다 (와인은 남의 메뉴)
    assert [x["title"] for x in out["similar"]] == ["해운대파스타하우스"]
    sim = {w for w, _ in out["similar_topics"]}
    assert "오션뷰" in sim and "와인" not in sim
    assert df.loc["해운대오션뷰", "구분"] == "지역+비슷한 업장 특징"

    # 주변 명소: 후기 언급(센텀시티·동백역)·연관 키워드(해리단길·달맞이길·서면) 중 업장에서 3km 안만
    near = {x["동네·명소"]: x for x in out["nearby"]}
    assert set(near) == {"센텀시티", "동백역", "해리단길"}, near
    assert near["센텀시티"]["근거"] == "후기에 함께 언급" and near["해리단길"]["근거"] == "연관 키워드"
    assert 1500 < near["센텀시티"]["거리(m)"] < 2000
    assert near["센텀시티"]["대표 키워드"] == "센텀시티맛집" and near["센텀시티"]["월간 검색량"] == 23000
    assert [x["동네·명소"] for x in out["nearby"]][0] == "동백역"  # 가까운 순
    assert any(r.startswith("서면(") for r in out["nearby_rejected"]) and any(
        r.startswith("달맞이길(") for r in out["nearby_rejected"])
    assert df.loc["센텀시티맛집", "구분"] == "주변 명소" and df.loc["센텀시티근처맛집", "구분"] == "주변 명소"
    assert df.loc["센텀시티스테이크", "구분"] == "주변 명소+메뉴" and df.loc["해리단길파스타", "구분"] == "주변 명소+메뉴"
    assert "달맞이길맛집" not in df.index or df.loc["달맞이길맛집", "구분"] != "주변 명소"

    # 지역 없이 업장 이름만 넣어도 업장으로 알아본다
    assert analyzer.is_place_name(api, "스미스씨네농장") and not analyzer.is_place_name(api, "브런치카페")
    out_name = analyzer.discover_place(ad, api, "스미스씨네농장", min_volume=50)
    assert out_name["region"]["gu"] == "해운대구" and "센텀시티" in {x["동네·명소"] for x in out_name["nearby"]}

    # 지역 검색 API 를 못 써도(401 등) 블로그만으로 계속 동작해야 한다 (주변 명소는 블로그 함께 언급으로 확인)
    class NoLocal(S):
        def get(self, url, params=None, headers=None, timeout=None):
            if "local" in url:
                return R({}, 401)
            return super().get(url, params, headers, timeout)
    s2 = NoLocal(vol, rel, blog_total=blog_total)
    out2 = analyzer.discover_place(SearchAdClient("k", "s", "1", session=s2), OpenApiClient("i", "c", session=s2),
                                   "부산 해운대 스미스씨네농장", min_volume=50)
    assert out2["place"] is None and out2["local_error"]
    assert "해운대브런치" in set(out2["df"]["키워드"])
    assert "서면" not in {x["동네·명소"] for x in out2["nearby"]}


def test_similar_keywords():
    """'단체복 제작' → 글자가 달라도 함께 언급되는 연관 키워드(단체티 제작·반티 제작)는 찾고, 관련 없는 것(단체 여행)은 뺀다."""
    vol = {"단체복제작": (1000, 5000), "단체티제작": (3000, 12000), "반티제작": (2000, 15000),
           "단체복": (800, 4000), "단체여행": (5000, 20000), "티셔츠제작": (1500, 6000), "현수막제작": (4000, 9000),
           "작은검색": (10, 20)}
    rel = {"단체복제작": ["단체복제작", "단체티제작", "반티제작", "단체복", "단체여행", "현수막제작", "작은검색"],
           "단체티제작": ["단체티제작", "티셔츠제작", "반티제작"], "반티제작": ["반티제작", "현수막제작"]}
    # '단체복 제작' 블로그 글 10,000개 중 후보를 함께 언급한 글 수
    together = {"단체티제작": 4000, "반티제작": 1000, "단체복": 800, "단체여행": 50, "티셔츠제작": 200, "현수막제작": 0}

    def blog_total(q):
        if q == "단체복 제작":
            return 10000
        if q.startswith("단체복 제작 "):
            return together.get(q.split(" ", 2)[2], 0)
        return 10000  # 후보 키워드 혼자 찾은 글 수

    s = FakeNaver(vol, rel, blog_total=blog_total, recent={k: 1 for k in vol})
    df, info = analyzer.discover_similar(SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s),
                                         "단체복 제작", min_volume=100)
    got = df.set_index("키워드")
    assert info["tokens"] == ["단체복", "제작"]
    assert {"단체티제작", "반티제작", "단체복"} <= set(got.index), set(got.index)  # 함께 언급 40%·10%·8%
    assert "단체여행" not in got.index  # 함께 언급 0.5% → 관련 없음
    assert "현수막제작" in got.index and "뒷말 같음(제작)" in got.loc["현수막제작", "비슷한 근거"]  # 같은 틀 + 연관 반복
    # 티셔츠제작: 함께 언급 2%뿐이지만, 함께 언급 많은 키워드(단체티제작)의 연관에 다시 나오고 뒷말(제작)도 같음 → 포함
    assert "티셔츠제작" in got.index and "연관 반복" in got.loc["티셔츠제작", "비슷한 근거"]
    assert "작은검색" not in got.index  # 검색량 기준 미만
    assert "함께 언급 40%" in got.loc["단체티제작", "비슷한 근거"] and got.loc["단체티제작", "함께 언급(%)"] == 40.0
    assert list(df["추천점수"]) == sorted(df["추천점수"], reverse=True)  # 검색량 많고 글 적은 순(추천점수)


def test_similar_mines_product_names():
    """'맥 립스틱' → 블로그 글에 자주 나오는 '맥 허그미·맥 멀잇오버·맥 셀아웃'을 찾는다 (검색광고 연관에 없어도)."""
    vol = {"맥립스틱": (3000, 20000), "맥화장품": (2000, 12000), "맥허그미": (800, 6000), "맥멀잇오버": (300, 2500),
           "맥셀아웃": (200, 1800), "맥북": (30000, 90000), "립스틱추천": (4000, 30000)}
    rel = {"맥립스틱": ["맥립스틱", "맥화장품", "립스틱추천", "맥북"]}
    posts = ["맥 허그미 발색 후기", "맥 립스틱 추천 맥 허그미 맥 멀잇오버", "맥 멀잇오버 맥 셀아웃 비교", "맥 셀아웃 데일리 맥 허그미"]

    def blog_total(q):
        table = {"맥 립스틱": 100000, "맥 허그미": 5000, "맥 립스틱 맥 허그미": 3000, "맥 멀잇오버": 2000,
                 "맥 립스틱 맥 멀잇오버": 900, "맥 셀아웃": 1500, "맥 립스틱 맥 셀아웃": 600, "맥 화장품": 50000,
                 "맥 립스틱 맥 화장품": 8000, "맥 북": 400000, "맥 립스틱 맥 북": 100, "립스틱추천": 80000,
                 "맥 립스틱 립스틱추천": 9000}
        return table.get(q, 0)
    fake = FakeNaver(vol, rel, blog_total=blog_total, recent={k: 1 for k in vol})

    class S(FakeNaver):
        def get(self, url, params=None, headers=None, timeout=None):
            if "blog" in url and params.get("display") == 100 and params.get("sort") == "sim":
                return R({"items": [{"title": t, "description": ""} for t in posts]})
            return fake.get(url, params, headers, timeout)
    s = S(vol, rel, blog_total=blog_total)
    df, info = analyzer.discover_similar(SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s),
                                         "맥 립스틱", min_volume=100)
    got = df.set_index("키워드")
    assert {"맥허그미", "맥멀잇오버", "맥셀아웃"} <= set(got.index), set(got.index)
    assert "블로그 글에 자주 나옴" in got.loc["맥허그미", "비슷한 근거"]
    assert got.loc["맥허그미", "함께 언급(%)"] == 60.0  # '맥 허그미'(띄어 쓴 말)로 찾은 글 5,000개 중 3,000개
    assert "맥화장품" in got.index  # 함께 언급 16%
    assert "맥북" not in got.index  # 맥 립스틱 글과 거의 같이 안 나옴
    assert set(info["mined"]) >= {"맥허그미", "맥멀잇오버", "맥셀아웃"}


def test_spacing_check():
    """'맥허그미'보다 '맥 허그미'로 쓴 블로그 글이 적으면 '맥 허그미'를 추천 표기로 보여 준다."""
    w = analyzer.spacing_words("맥 립스틱", ["맥", "립스틱"])
    assert analyzer.space_form("맥허그미", w) == "맥 허그미"
    assert analyzer.space_form("단체티제작", w) == "단체티 제작"
    assert analyzer.space_form("해운대파스타맛집", w) == "해운대 파스타 맛집"
    assert analyzer.space_form("반티", w) == ""  # 나눌 곳이 없음

    class Api:
        recent = {"맥 허그미": 50, "맥 셀아웃": 300, "맥 멀잇오버": 95}

        def blog_total(self, q):
            return 10000

        def blog_recent_count(self, q):
            return self.recent[q], False
    df = pd.DataFrame({"키워드": ["맥허그미", "맥셀아웃", "맥멀잇오버", "반티"], "월 블로그 발행": [200, 100, 100, 40],
                       "월 카페 발행": [10, 10, 10, 10], "월간 검색량": [1000, 1000, 1000, 1000], "추천점수": [70, 69, 68, 67]})
    out = analyzer.check_spacing(Api(), df, w)
    r = out[out["키워드"] == "맥 허그미"].iloc[0]  # 띄어 쓴 형태로 바뀌고 숫자도 그 기준
    assert r["띄어쓰기"].endswith("띄어 쓰기 추천") and r["붙여 쓴 형태"] == "맥허그미"
    assert r["월 블로그 발행"] == 50 and r["붙여 쓴 월 블로그 발행"] == 200 and r["월 전체 발행"] == 60
    assert r["추천점수"] > 70  # 경쟁이 줄어 점수가 오름
    keep = set(out.loc[out["띄어쓰기"] == "", "키워드"])
    assert keep == {"맥셀아웃", "맥멀잇오버", "반티"}  # 별 차이 없거나 붙여 쓰는 게 나으면 그대로

    # 누적 글 수가 같아도 최근 30일 글을 형태마다 세어 가장 적은 형태를 고른다
    w2 = analyzer.spacing_words("부산카페", ["부산", "카페"])
    assert "부산 해운대 암소갈비" in analyzer.space_forms("부산해운대암소갈비", w2)

    class Api2:
        def blog_total(self, q):
            return 50000

        def blog_recent_count(self, q):
            return {"부산 해운대 암소갈비": 1500}.get(q, 3100), False
    df2 = pd.DataFrame({"키워드": ["부산해운대암소갈비"], "월 블로그 발행": [3000]})
    r = analyzer.check_spacing(Api2(), df2, w2).iloc[0]
    assert r["키워드"] == "부산 해운대 암소갈비" and r["월 블로그 발행"] == 1500, r.to_dict()


def test_classify_query():
    """검색어 종류: 업장·숙소 이름 / 지역·명소 + 업종 / 상품·주제"""
    titles = {"스미스씨네농장": ["스미스씨네농장"], "보다스테이": ["보다스테이 광안리점", "보다스테이 해운대점"],
              "광안리 숙소": ["광안리숙소 바다뷰", "광안리 호텔"], "맥 립스틱": [],
              "단체복 제작": ["단체복제작소", "부산유니폼", "반티몰"]}

    class S:
        def get(self, url, params=None, headers=None, timeout=None):
            if "local" in url:
                return R({"items": [{"title": t} for t in titles.get(params["query"], [])]})
            return R({"total": 0, "items": []})
    api = OpenApiClient("i", "c", session=S())
    want = {"스미스씨네농장": "place", "보다스테이": "place", "부산 해운대 스미스씨네농장": "place",
            "광안리 숙소": "region", "부산 광안리 맛집": "region", "대구 동구 맛집": "region", "팔공산 맛집": "region",
            "맥 립스틱": "keyword", "단체복 제작": "keyword"}
    for q, k in want.items():
        assert analyzer.classify_query(api, q) == k, (q, analyzer.classify_query(api, q))
    assert analyzer.split_suffix("해운대오션뷰맛집") == ("해운대", "오션뷰맛집")
    titles["단체복 제작"] = ["단체복제작소"]  # 결과가 하나뿐이고 '소'만 붙은 이름이면 업장으로 보지 않는다
    assert analyzer.classify_query(api, "단체복 제작") == "keyword"


def test_region_by_distance():
    """'광안리 맛집' 처럼 명소로 검색하면 지도 거리로 주변 동네를 고른다 (구가 달라도 가까우면 포함)."""
    vol = {"광안리맛집": (3000, 20000), "부산수영구맛집": (500, 3000), "수영구맛집": (800, 5000), "수영맛집": (300, 2000),
           "민락맛집": (400, 3000), "센텀맛집": (2000, 15000), "서면맛집": (9000, 50000)}
    for g in ["중구", "서구", "동구", "영도구", "부산진구", "동래구", "남구", "북구", "해운대구", "사하구", "금정구",
              "강서구", "연제구", "사상구", "기장군"]:
        vol[f"부산{g}맛집"] = (300, 1000)
    rel = {"광안리맛집": ["광안리맛집", "민락맛집", "센텀맛집", "서면맛집"], "부산수영구맛집": ["부산수영구맛집", "민락맛집"]}
    spots = {"광안리": (35.153, 129.118), "민락": (35.155, 129.130), "센텀": (35.169, 129.131), "서면": (35.157, 129.059)}

    def blog_total(q):
        if q == "광안리":
            return 100000
        if q.endswith("광안리"):
            return {"부산 광안리": 60000, "부산 수영구 광안리": 30000}.get(q, 100)
        return 3000
    fake = FakeNaver(vol, rel, blog_total=blog_total)

    class S(FakeNaver):
        def get(self, url, params=None, headers=None, timeout=None):
            if "local" in url:
                for name, (lat, lon) in spots.items():
                    if params["query"].endswith(name):
                        return R({"items": [{"title": name, "mapx": str(int(lon * 1e7)), "mapy": str(int(lat * 1e7))}]})
                return R({"items": []})
            return fake.get(url, params, headers, timeout)
    s = S(vol, rel, blog_total=blog_total)
    out = analyzer.discover_region(SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s),
                                   "광안리 맛집", count_recent=False)
    assert out["region"]["gu"] == "수영구" and out["by_distance"]
    hoods = set(out["df"].loc[out["df"]["구분"] == "동네·명소", "지역"])
    assert {"민락", "센텀"} <= hoods, hoods  # 센텀은 해운대구지만 광안리에서 2km 남짓
    assert "서면" not in hoods and "서면" in out["rejected"]  # 5km 넘게 떨어짐


def test_recent_count_same_as_before():
    """최근 30일 글 수: 쪽을 동시에 받아도 예전처럼 한 쪽씩 센 값과 같아야 한다 (1,000개 넘으면 추정)."""
    from datetime import datetime, timedelta

    def reference(api, q, days=30, max_pages=10):
        cutoff = date.today() - timedelta(days=days)
        count, oldest = 0, None
        for page in range(max_pages):
            items = api._search("blog", q, display=100, start=page * 100 + 1, sort="date").get("items", [])
            if not items:
                return count, False
            for it in items:
                d = datetime.strptime(it["postdate"], "%Y%m%d").date()
                if d < cutoff:
                    return count, False
                count, oldest = count + 1, d
            if len(items) < 100:
                return count, False
        el = (datetime.now() - datetime.combine(oldest, datetime.min.time())).total_seconds() / 86400
        return int(count * days / max(el, 0.25)), True

    rates = {"a": 0, "b": 1, "c": 3, "d": 10, "e": 33, "f": 60, "g": 5, "h": 8, "i": 13, "j": 18, "k": 22, "l": 26, "m": 31}
    s = FakeNaver({}, {}, blog_total=lambda q: 999999, recent=rates)
    api = OpenApiClient("i", "c", session=s)
    for q, per_day in rates.items():
        assert api.blog_recent_count(q) == reference(api, q), (q, per_day, api.blog_recent_count(q), reference(api, q))
    assert api.blog_recent_count("f")[1] is True and api.blog_recent_count("c")[1] is False


def test_zero_recent_on_big_keyword_is_error():
    """누적 글이 많은데 날짜순 조회가 비어 최근 글 0 → '경쟁 없음' 1위가 되지 않게 오류로 뺀다 (제주도펜션 실사용)."""
    class S:
        def get(self, url, params=None, headers=None, timeout=None):
            if params.get("sort") == "date":
                return R({"total": 913408, "items": []})
            return R({"total": 913408, "items": []})
    api = OpenApiClient("i", "c", session=S())
    df = pd.DataFrame([{"키워드": "제주도펜션", "월간 검색량": 22910, "PC 검색량": 5410, "모바일 검색량": 17500,
                        "PC 클릭수": 1.0, "모바일 클릭수": 1.0}])
    out = analyzer.enrich_with_documents(api, df)
    assert out.loc[0, "오류"], out.to_dict("records")
    # 띄어쓰기: '제주도항공권' 은 '제주 도항공권' 이 아니라 '제주도 항공권'
    assert analyzer.space_form("제주도항공권", analyzer.spacing_words("제주 서귀포 맛집", ["제주", "서귀포", "맛집"])) == "제주도 항공권"


def test_industry_keywords_from_place():
    """'대구로랑뷰티본점' → 업종(속눈썹·왁싱)과 위치로 '대구속눈썹연장'·'대구왁싱' 같은 검색 많은 키워드 (블로그 글 수는 세지 않음)."""
    vols = {"대구속눈썹연장": 9000, "대구왁싱": 7000, "서구속눈썹": 1200, "평리동왁싱": 300, "대구네일": 20000,
            "부산왁싱": 9999, "대구로랑뷰티": 500, "대구맛집": 90000, "대구속눈썹펌": 4000, "대구브라질리언왁싱": 2500, "달서구속눈썹": 999}

    class Ad:
        def keyword_tool(self, hints):
            out = []
            for h in hints:
                out.append({"키워드": h, "월간 검색량": vols.get(h, 5), "PC 검색량": 1, "모바일 검색량": 1})
            if any("왁싱" in h for h in hints):  # 연관 키워드로 들어오는 것들
                out += [{"키워드": k, "월간 검색량": v, "PC 검색량": 1, "모바일 검색량": 1} for k, v in vols.items()]
            return out

    class Api:
        def local_search(self, q, display=5):
            return [{"title": "로랑뷰티 본점", "category": "미용>속눈썹", "address": "대구광역시 서구 평리동 1-2",
                     "roadAddress": "대구광역시 서구 국채보상로 1"}]

        def blog_items(self, q, n=100):
            return [{"title": f"로랑뷰티 본점 후기 {i}", "description": "브라질리언 왁싱 하고 속눈썹연장도 했어요"}
                    for i in range(10)]

    out = analyzer.discover_industry(Ad(), Api(), "대구로랑뷰티본점", min_volume=100)
    assert out["place"]["title"] == "로랑뷰티 본점" and out["region"]["gu"] == "서구", out["region"]
    labels = [g for g, _ in out["groups"]]
    assert "속눈썹" in labels and "왁싱" in labels, labels      # 업종 이름 + 후기
    assert "헤어" not in labels, labels                         # '미용'만으로는 미용실로 보지 않는다
    ks = out["df"]["키워드"].tolist()
    for k in ("대구속눈썹연장", "대구왁싱", "서구속눈썹", "평리동왁싱", "대구브라질리언왁싱"):
        assert k in ks, (k, ks)
    assert "부산왁싱" not in ks and "대구맛집" not in ks and "대구로랑뷰티" not in ks, ks
    assert ks[0] == "대구네일"  # 검색량 순 ('뷰티' 업장이라 네일도 뷰티 업종으로 본다)
    assert labels[0] == "속눈썹"  # 업종에 딱 맞는 것 먼저
    assert "달서구속눈썹" not in ks  # 서구 업장인데 달서구는 다른 구
    row = out["df"].set_index("키워드").loc["평리동왁싱"]
    assert row["지역 단위"] == "동네" and row["분야"] == "왁싱"


def test_cache_reuses_results():
    """같은 조회는 한 번만 부른다 (탭마다 다시 조회하지 않게)."""
    calls = {"n": 0}

    class S:
        def get(self, url, params=None, headers=None, timeout=None):
            calls["n"] += 1
            return R({"total": 123, "items": [{"title": "t", "bloggerlink": "빼도 되는 칸"}]})
    naver_api.USE_CACHE = True
    naver_api.clear_cache()
    try:
        api = OpenApiClient("i", "c", session=S())
        assert api.blog_total("캐시시험") == 123 and api.blog_total("캐시시험") == 123
        assert calls["n"] == 1
        assert api.blog_items("캐시시험", 100) == [{"title": "t"}]  # 필요한 칸만 남긴다
    finally:
        naver_api.clear_cache()
        naver_api.USE_CACHE = False


def test_nearby_from_map():
    """네이버 지도 공유 내용 → 업장 반경 안 장소 이름이 들어간 키워드만 검색량 순으로 (블로그 글은 세지 않는다)"""
    share = "[네이버 지도]\n우수 마곡점\n서울 강서구 마곡중앙로 161\nhttps://naver.me/xyz"
    info = analyzer.parse_map_input(share)
    assert info == {"name": "우수 마곡점", "address": "서울 강서구 마곡중앙로 161", "url": "https://naver.me/xyz"}
    assert analyzer.parse_map_input("스미스씨네농장")["name"] == "스미스씨네농장"

    vol = {"서울강서구맛집": (1000, 7000), "마곡맛집": (5000, 38000), "발산역맛집": (2000, 17000),
           "마곡나루맛집": (1500, 12000), "홍대맛집": (9000, 90000), "부산송정맛집": (2000, 20000),
           "마곡동맛집": (100, 800), "마곡날씨": (3000, 30000), "마곡나루역맛집": (1000, 8000),
           "마곡회식맛집": (100, 500)}
    rel = {"서울강서구맛집": ["서울강서구맛집", "마곡맛집", "발산역맛집", "마곡나루맛집", "홍대맛집", "부산송정맛집"],
           "마곡맛집": ["마곡맛집", "마곡날씨", "마곡회식맛집", "마곡나루역맛집"]}
    spots = {"마곡나루역": (37.567, 126.827), "마곡나루": (37.567, 126.827), "발산역": (37.558, 126.838),
             "홍대": (37.557, 126.924), "마곡": (37.560, 126.832)}
    ours = {"title": "우수 <b>마곡점</b>", "category": "음식점>한식", "address": "서울특별시 강서구 마곡동 757",
            "roadAddress": "서울 강서구 마곡중앙로 161", "mapx": str(int(126.830 * 1e7)), "mapy": str(int(37.560 * 1e7))}
    base = FakeNaver(vol, rel, blog_total=lambda q: 100, recent={k: 1 for k in vol})
    asked = []

    class S(FakeNaver):
        def get(self, url, params=None, headers=None, timeout=None):
            if "local" in url:
                q = params["query"]
                if "우수" in q:
                    return R({"items": [ours]})
                if q == "마곡동 역":
                    return R({"items": [{"title": "마곡나루역 9호선", "category": "교통,수송>지하철,전철",
                                         "mapx": "1268270000", "mapy": "375670000"}]})
                for name in sorted(spots, key=len, reverse=True):
                    if name in q:
                        lat, lon = spots[name]
                        return R({"items": [{"title": name, "mapx": str(int(lon * 1e7)), "mapy": str(int(lat * 1e7))}]})
                return R({"items": []})
            if "keywordstool" not in url:
                asked.append(params["query"])
            return base.get(url, params, headers, timeout)

    s = S(vol, rel, blog_total=lambda q: 100)
    ad, api = SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s)
    out = analyzer.discover_nearby(ad, api, share, radius_m=3000, min_volume=1000)
    assert out["place"]["title"] == "우수 마곡점" and out["region"]["dong"] == "마곡동"
    names = {x["장소"] for x in out["spots"]}
    assert {"마곡나루역", "발산역", "마곡"} <= names and "홍대" not in names
    assert any(x.startswith("홍대") for x in out["rejected"])
    df = out["df"]
    kws = df[df["기준 이상"]]["키워드"].tolist()
    assert kws[0] == "마곡맛집" and "발산역맛집" in kws and "마곡나루역맛집" in kws
    for bad in ["홍대맛집", "부산송정맛집", "마곡날씨", "마곡회식맛집", "마곡동맛집"]:  # 먼 곳·다른 지역·업종 없음·1,000 미만
        assert bad not in kws, bad
    # 기준(1,000) 미만이어도 근처 키워드면 따로 담아 둔다 (화면에서 '기준 미만'으로 보여 줌)
    assert set(df[~df["기준 이상"]]["키워드"]) == {"마곡동맛집", "마곡회식맛집"}
    assert not asked, "지도 주변 키워드는 블로그 글을 세지 않아야 빠르다"
    top = analyzer.nearby_saturation(api, out["df"], top=3)
    assert len(top) == 3 and "추천점수" in top.columns


def test_nearby_seafood_sangin():
    """오늘의수산 상인직영점(대구 달서구 상인동, 한식>생선회) → 상인역맛집·상인동맛집·월성동맛집·상인동횟집이 나와야 한다"""
    vol = {"대구달서구맛집": (2000, 15000), "달서구맛집": (2000, 18000), "달서맛집": (500, 3000),
           "상인동맛집": (1500, 9000), "상인맛집": (300, 2000), "상인역맛집": (1200, 8000),
           "월성동맛집": (1000, 7000), "월성맛집": (200, 1500), "상인동횟집": (300, 1700), "월성동횟집": (100, 600),
           "진천동맛집": (500, 3000), "진천맛집": (3000, 20000), "대곡동맛집": (300, 2000), "달서구횟집": (300, 2000),
           "대구달서구횟집": (100, 500), "달서횟집": (100, 400)}
    rel = {"대구달서구맛집": ["대구달서구맛집", "월성동맛집", "진천동맛집", "대곡동맛집"],
           "상인동맛집": ["상인동맛집", "상인동횟집", "진천맛집"]}
    ours = {"title": "오늘의수산 더프리미엄 상인직영점", "category": "한식>생선회",
            "address": "대구광역시 달서구 상인동 1554", "roadAddress": "대구광역시 달서구 월곡로51길 31",
            "mapx": str(int(128.537 * 1e7)), "mapy": str(int(35.818 * 1e7))}

    def at(title, lat, lon, addr):
        return {"title": title, "address": addr, "mapx": str(int(lon * 1e7)), "mapy": str(int(lat * 1e7))}
    local = {
        "대구 상인역": [at("상인역 대구1호선", 35.818, 128.540, "대구광역시 달서구 상인동 1")],
        # 월성동: 이름이 든 업장은 없지만 지번 주소가 월성동인 가게가 나온다
        "대구 월성동": [at("행복약국", 35.826, 128.528, "대구광역시 달서구 월성동 1234")],
        "대구 진천동": [at("진천동 행정복지센터", 35.813, 128.523, "대구광역시 달서구 진천동 1")],
        # 대곡동: 대구가 아닌 결과만 나오면 쓰지 않는다
        "대구 대곡동": [at("대곡동 주민센터", 35.5, 127.0, "경상남도 진주시 대곡면 1")],
    }
    base = FakeNaver(vol, rel, blog_total=lambda q: 100)

    class S(FakeNaver):
        def get(self, url, params=None, headers=None, timeout=None):
            if "local" in url:
                q = params["query"]
                if "오늘의수산" in q:
                    return R({"items": [ours]})
                return R({"items": local.get(q, [])})
            return base.get(url, params, headers, timeout)

    s = S(vol, rel, blog_total=lambda q: 100)
    ad, api = SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s)
    out = analyzer.discover_nearby(ad, api, "오늘의수산 더프리미엄 상인직영점", radius_m=3000, min_volume=1000)
    assert out["region"] == {"sido": "대구", "gu": "달서구", "dong": "상인동"}
    assert "횟집" in out["words"]
    names = {x["장소"] for x in out["spots"]}
    assert {"상인동", "상인역", "월성동", "진천동"} <= names and "대곡동" not in names, names
    df = out["df"]
    kws = df["키워드"].tolist()
    for k in ["상인동맛집", "상인역맛집", "월성동맛집", "상인동횟집", "월성맛집"]:
        assert k in kws, k
    assert "진천맛집" not in kws  # '진천'만 쓰면 충북 진천군
    assert "대곡동맛집" not in kws


def test_places_from_photo_text():
    """지도 사진에서 읽은 글자(틀린 글자 섞임) → 지역 검색에 실제로 있는 업장만, 업장 먼저 지하철역 뒤로"""
    ocr = "마곡나루역\n우수 마곡점\n@@ 3분 ㅁ\n서울 강서구 마곡중앙로 161\n맛집\n럭키마트오\nLG아트센터"
    db = {"우수마곡점": {"title": "우수 <b>마곡점</b>", "category": "음식점>한식", "roadAddress": "서울 강서구 마곡중앙로 161"},
          "마곡나루역": {"title": "마곡나루역 9호선", "category": "교통,수송>지하철,전철", "roadAddress": "서울 강서구 마곡동"},
          "lg아트센터": {"title": "LG아트센터 서울", "category": "문화,예술>공연장", "roadAddress": "서울 강서구 마곡중앙로 136"}}
    asked = []

    class S:
        def get(self, url, params=None, headers=None, timeout=None):
            q = params["query"]
            asked.append(q)
            n = q.replace(" ", "").lower().removeprefix("강서구").removeprefix("강서")
            return R({"items": [db[n]] if n in db else []})

    api = OpenApiClient("i", "c", session=S())
    got = analyzer.places_from_text(api, ocr)
    titles = [p["title"] for p in got]
    assert titles == ["우수 마곡점", "LG아트센터 서울", "마곡나루역 9호선"], titles
    assert got[0]["address"] == "서울 강서구 마곡중앙로 161"
    assert any(q.startswith("강서") and q.endswith("우수마곡점") for q in asked), asked  # 사진에 주소가 보이면 그 구 이름을 붙여 찾는다
    assert not any("맛집" == q for q in asked)  # 업종 단어만 있는 줄은 찾지 않는다


def test_place_name_typo_and_photo_area():
    """'다츠이카신사'(실제 이름 '타츠이카 신사점')도 찾고, 사진 후보는 사진 속 동네에 모인 곳만"""
    def it(title, cat, addr, lat, lon):
        return {"title": title, "category": cat, "address": addr, "roadAddress": addr,
                "mapx": str(int(lon * 1e7)), "mapy": str(int(lat * 1e7))}
    tatsu = it("타츠이카 신사점", "음식점>일식", "서울특별시 강남구 신사동 501", 37.524, 127.022)
    db = {
        "강남구다츠이카": [tatsu],  # 끝 두 글자를 떼고 사진 속 지역을 붙이면 나온다
        "tatsuika": [tatsu],
        "압구정로데오거리": [it("압구정로데오거리", "거리,골목", "서울특별시 강남구 신사동", 37.527, 127.039)],
        "신구중학교": [it("신구중학교", "중학교", "서울특별시 강남구 신사동 1", 37.522, 127.026)],
        "위드어나드": [it("위드어나드", "카페,디저트", "서울특별시 금천구 시흥대로 1", 37.46, 126.90)],
        "사동행정복지센터": [it("사동행정복지센터", "행정복지센터", "경기도 안산시 상록구 1", 37.29, 126.86)],
    }

    class S:
        def get(self, url, params=None, headers=None, timeout=None):
            return R({"items": db.get(params["query"].replace(" ", "").lower(), [])})

    api = OpenApiClient("i", "c", session=S())
    place, sug = analyzer.find_place_loose(api, "다츠이카신사", "다츠이카신사", area="강남구")
    assert place and place["title"] == "타츠이카 신사점" and place["gu"] == "강남구", (place, sug)

    ocr = "위드어나드\n압구정로데오거리\nTATSU IKA\n신구중학교\n사동행정복지센터"
    found = analyzer.places_from_text(api, ocr)
    titles = [p["title"] for p in found]
    assert titles[0] == "타츠이카 신사점", titles  # 음식점이 먼저, 영문 간판도 읽는다
    assert "위드어나드" not in titles and "사동행정복지센터" not in titles  # 사진 밖 먼 곳은 뺀다
    assert analyzer.photo_area(found) == "강남구"

    # 비슷한 이름도 없으면 후보만 돌려준다
    db["없는가게"] = [it("전혀다른식당", "음식점>한식", "서울특별시 강남구 신사동 9", 37.52, 127.02)]
    place, sug = analyzer.find_place_loose(api, "없는가게", "없는가게")
    assert place is None and sug[0]["title"] == "전혀다른식당"


def test_title_recommend():
    """대구맛집 → 메인 키워드 맨 앞 + 서브 키워드, 상위 노출 제목과 덜 겹치는 순"""
    assert analyzer.title_similarity("대구맛집 막창", "대구 맛집 막창") == 100.0  # 띄어쓰기는 상관없다
    assert analyzer.title_similarity("대구맛집", "서울카페") == 0.0
    top = ["대구맛집 추천 베스트 10 내돈내산", "대구맛집 동성로 맛집 추천", "대구맛집 막창 맛집 내돈내산 후기",
           "대구 맛집 가성비 좋은 곳 추천", "대구맛집 모임 하기 좋은 곳 추천"]
    vol = {"대구맛집": (5000, 60000), "동성로맛집": (3000, 30000), "대구막창": (2000, 20000),
           "대구맛집추천": (1000, 9000), "대명동맛집": (300, 2000), "대구날씨": (100, 100)}
    rel = {"대구맛집": list(vol)}
    base = FakeNaver(vol, rel, blog_total=lambda q: 100)

    class S(FakeNaver):
        def get(self, url, params=None, headers=None, timeout=None):
            if "blog" in url and params.get("display") == 100:
                return R({"total": 100, "items": [{"title": t, "description": ""} for t in top]})
            return base.get(url, params, headers, timeout)

    s = S(vol, rel, blog_total=lambda q: 100)
    ad, api = SearchAdClient("k", "s", "1", session=s), OpenApiClient("i", "c", session=s)
    out = analyzer.recommend_titles(ad, api, "대구맛집", subs=["성주막창"], extras=["가성비 좋은 곳 추천"])
    assert out["subs"][0] == "성주막창"  # 직접 넣은 서브 키워드 먼저
    assert "동성로맛집" in out["subs"] and "대구맛집추천" not in out["subs"]  # 메인을 그대로 품은 말은 빼기
    assert "대구날씨" not in out["subs"]  # 검색량 적은 말 빼기
    df = out["titles"]
    assert 1 <= len(df) <= 10 and all(t.startswith("대구맛집 ") for t in df["추천 제목"])
    assert (df["서브 키워드"] != "").all()
    assert "추천" in dict(out["crowded"])  # 다른 제목에 많이 쓰인 말
    # 다른 블로그 제목을 그대로 따라 한 끝말은 유사율이 높아 뒤로 밀린다
    copied = analyzer.title_score("대구맛집 가성비 좋은 곳 추천", top)[0]
    assert df["유사율(%)"].iloc[0] < copied


def test_top_posts_analysis():
    """대구맛집 상위 글 → 제목 키워드 위치·본문 글자 수·사진·지도·키워드 반복을 세고 공통점을 정리"""
    def post(words, imgs, map_=True):
        body = "".join(f'<div class="se-module se-module-image"><img class="se-image-resource" src="x"></div>'
                       for _ in range(imgs))
        body += '<div class="se-section-sectionTitle">메뉴</div>'
        body += "".join(f"<p class=\"se-text-paragraph\">{w}</p>" for w in words)
        if map_:
            body += '<div class="se-module se-placesMap">지도</div>'
        return f'<html><script>var 대구맛집=1;</script><div class="se-main-container">{body}</div>' \
               f'<div class="post_footer_contents">대구맛집 대구맛집</div></html>'
    pages = {"https://blog.naver.com/a/1": post(["대구맛집 막창 다녀왔어요", "고기가 맛있어요 " * 50, "대구맛집 추천"], 20),
             "https://blog.naver.com/b/2": post(["오늘은 막창", "대구 맛집 소개 " * 30], 10, map_=False),
             "https://blog.naver.com/c/3": ""}
    today = date.today().strftime("%Y%m%d")
    items = [{"title": "<b>대구맛집</b> 성주막창 모임", "link": "https://blog.naver.com/a/1", "postdate": today,
              "bloggername": "먹방일기"},
             {"title": "동성로 대구 맛집 추천", "link": "https://blog.naver.com/b/2", "postdate": "20200101"},
             {"title": "막창 후기", "link": "https://blog.naver.com/c/3", "postdate": today}]

    class S:
        def get(self, url, params=None, headers=None, timeout=None):
            return R({"total": 3, "items": items})

    api = OpenApiClient("i", "c", session=S())
    out = analyzer.analyze_top_posts(api, "대구맛집", fetch=lambda link: pages[link])
    df = out["df"].set_index("순위")
    assert df.loc[1, "제목 키워드 위치"] == "맨 앞" and df.loc[2, "제목 키워드 위치"] == "중간·뒤"
    assert df.loc[3, "제목 키워드 위치"] == "없음" and df.loc[3, "본문"] == "못 읽음"
    assert df.loc[1, "사진 수"] == 20 and bool(df.loc[1, "지도"]) and not df.loc[2, "지도"]
    assert df.loc[1, "본문 키워드 수"] == 2  # 스크립트·글 아래 영역의 '대구맛집'은 세지 않는다
    assert df.loc[2, "본문 키워드 수"] == 30  # 띄어 쓴 '대구 맛집'도 센다
    assert bool(df.loc[1, "첫 부분에 키워드"]) and df.loc[1, "소제목 수"] == 1
    assert df.loc[1, "블로그"] == "먹방일기"
    s = out["summary"]
    assert s["본문 읽은 글"] == 2 and s["제목 맨 앞 키워드"] == 1 and s["최근 3개월 글"] == 2
    assert out["reasons"] and out["guide"]


def test_scoring():
    good = analyzer.recommend_score(39220, 2.19, True)
    bad = analyzer.recommend_score(39220, 300, True)
    tiny = analyzer.recommend_score(30, 2.19, True)
    assert good > bad and good > tiny


def test_storage_rows():
    import tempfile
    import config
    import storage
    df = pd.DataFrame([{"키워드": "팔공산맛집", "월간 검색량": 1200, "월 전체 발행": 30, "포화지수(%)": 2.5,
                        "경쟁도": "🟢 매우 낮음", "추천점수": 81, "지역": "대구 동구", "PC 검색량": float("nan")}])
    rows = storage.rows_from_table("지역 키워드", "팔공산 맛집", df)
    assert rows[0]["monthly_volume"] == 1200 and rows[0]["score"] == 81 and rows[0]["region"] == "대구 동구"
    assert rows[0]["data"]["PC 검색량"] is None  # NaN 은 비워서 보낸다
    assert storage.rows_from_table("황금 키워드", "x", pd.DataFrame()) == []
    # 제목 추천·상위 글 분석도 기록한다
    tr = storage.rows_from_titles({"keyword": "대구맛집", "subs": ["성주막창"], "crowded": [("추천", 3)], "competitors": ["a"],
                                   "titles": pd.DataFrame([{"추천 제목": "대구맛집 성주막창 모임", "유사율(%)": 21.5,
                                                            "서브 키워드": "성주막창", "글자 수": 12, "가장 비슷한 제목": "a"}])})
    assert tr[0]["kind"] == "제목 추천" and tr[0]["keyword"] == "대구맛집 성주막창 모임" and tr[0]["competition"] == "유사율 21.5%"
    assert tr[0]["data"]["서브 키워드 목록"] == ["성주막창"]
    tp = storage.rows_from_top({"keyword": "대구맛집", "summary": {"글 수": 1}, "reasons": ["r"], "guide": ["g"],
                                "title_words": [], "df": pd.DataFrame([{"순위": 1, "제목": "대구맛집 막창", "본문 글자 수": 2300,
                                                                        "지도": True}])})
    assert [r["keyword"] for r in tp] == ["(요약)", "대구맛집 막창"] and tp[1]["monthly_posts"] == 2300
    assert tp[0]["data"]["공통점"] == ["r"] and tp[1]["score"] == 1
    assert storage.rows_from_titles({"keyword": "x", "titles": pd.DataFrame()}) == []
    assert storage.save({}, rows) is False  # 주소·키가 없으면 아무것도 안 한다
    # 화면의 '키 저장'이 .env 의 SUPABASE 줄을 지우면 안 된다
    with tempfile.TemporaryDirectory() as d:
        env = os.path.join(d, ".env")
        with open(env, "w", encoding="utf-8") as f:
            f.write("NAVER_AD_API_KEY=a\nSUPABASE_URL=https://x.supabase.co\nSUPABASE_KEY=k\n")
        config.save_env({"NAVER_AD_API_KEY": "b"}, env)
        v = config.load_env(env)
        assert v["NAVER_AD_API_KEY"] == "b" and v["SUPABASE_URL"] == "https://x.supabase.co" and v["SUPABASE_KEY"] == "k"


def test_app_runs_analysis_only_on_button():
    """화면: 검색만 하면 기본 정보만, 탭 분석은 버튼을 누를 때만 돈다. '모두 자동'을 켜면 예전처럼 함께 돈다."""
    try:
        from streamlit.testing.v1 import AppTest
    except ImportError:
        return
    import requests
    calls = []
    fake = FakeNaver({"맥립스틱": (3000, 9000), "맥립스틱추천": (500, 1500)},
                     {"맥립스틱": ["맥립스틱", "맥립스틱추천"]}, lambda q: 5000, recent={"맥립스틱": 60, "맥립스틱추천": 3})

    def get(self, url, params=None, **kw):
        calls.append(url)
        if "/local" in url:
            return R({"total": 0, "items": []})
        return fake.get(url, params=params)

    def post(self, url, **kw):
        calls.append(url)
        return R({"results": [{"data": []}]})

    old = requests.Session.get, requests.Session.post
    no_sleep, naver_api.time.sleep = naver_api.time.sleep, _real_sleep  # 화면 시험기는 진짜 sleep 이 필요하다
    requests.Session.get, requests.Session.post = get, post
    try:
        path = os.path.join(os.path.dirname(__file__), "..", "app.py")

        def start():
            at = AppTest.from_file(path, default_timeout=20)
            for k in ["NAVER_AD_API_KEY", "NAVER_AD_SECRET_KEY", "NAVER_AD_CUSTOMER_ID", "NAVER_CLIENT_ID",
                      "NAVER_CLIENT_SECRET"]:
                at.secrets[k] = "1"
            return at.run()

        def search(at):
            at.text_input(key="q").set_value("맥 립스틱")
            next(b for b in at.button if b.label == "🔍 분석").click()
            at.run()
            assert not at.exception, at.exception

        def state(at, k):
            return at.session_state[k] if k in at.session_state else None

        at = start()
        naver_api._CACHE.clear(), naver_api._KW_CACHE.clear()
        calls.clear()
        search(at)
        basic = len(calls)
        assert at.session_state["detail"] and basic < 45, basic
        for k in ["disc_df", "sim_out", "reg_out", "place_out", "ind_out"]:
            assert state(at, k) is None, k
        assert not at.session_state["jobs"]
        labels = [b.label for b in at.button]
        for b in ["🏆 황금 키워드 찾기", "🔁 연관 키워드 찾기", "📍 지역 키워드 찾기", "🏪 업장 키워드 찾기",
                  "🔥 업종 인기 키워드 찾기"]:
            assert b in labels, b
        # 황금 버튼 → 황금만 돈다
        next(b for b in at.button if b.label == "🏆 황금 키워드 찾기").click()
        at.run()
        assert not at.exception and state(at, "disc_df") is not None and state(at, "sim_out") is None
        # 같은 키워드를 다시 검색하면 저장된 황금 결과는 바로 보인다
        search(at)
        assert state(at, "disc_df") is not None and state(at, "sim_out") is None
        # 모두 자동을 켜면 연관 키워드도 함께
        at.checkbox(key="auto_all").check()
        at.run()
        search(at)
        assert state(at, "sim_out") is not None
        print(f"     (기본 검색 한 번에 네이버 호출 {basic}번)")
    finally:
        requests.Session.get, requests.Session.post = old
        naver_api.time.sleep = no_sleep


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ✅ {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ❌ {t.__name__}: {e!r}")
    print("✅ 전부 통과" if not failed else f"❌ {failed}개 실패")
    sys.exit(1 if failed else 0)
