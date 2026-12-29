"""
네이버 키워드 파인더 (블랙키위 스타일 대시보드)
실행:  streamlit run app.py   (또는 실행.bat)
"""

import importlib
import os
import io
from html import escape

import pandas as pd
import streamlit as st

import analyzer as _an
import config as _cf
import naver_api as _na
import ocr as _ocr
import region as _rg
import storage as _st

# 프로그램 파일이 업데이트되면 새로고침(F5)만으로 반영되도록 매번 다시 읽는다
for _m in (_na, _cf, _rg, _an, _st, _ocr):
    importlib.reload(_m)

from analyzer import (classify_query, discover, discover_place, discover_region, discover_similar, keyword_detail,
                      sat_level)
from region import parse_region, region_label
from config import load_env, save_env
from naver_api import OpenApiClient, SearchAdClient

st.set_page_config(page_title="네이버 키워드 파인더", page_icon="🔑", layout="wide")

# 브라우저 자동 번역(엣지·크롬)이 화면 글자를 바꾸면 'removeChild' 오류가 난다
# → 페이지가 한국어이고 번역하지 말라고 브라우저에 알린다
import streamlit.components.v1 as _components

_components.html(
    """<script>
    try {
      const d = window.parent.document;
      d.documentElement.lang = "ko";
      d.documentElement.setAttribute("translate", "no");
      d.documentElement.classList.add("notranslate");
      if (!d.querySelector('meta[name="google"]')) {
        const m = d.createElement("meta"); m.name = "google"; m.content = "notranslate";
        d.head.appendChild(m);
      }
    } catch (e) {}
    </script>""",
    height=0,
)

# ---------------------------------------------------------------- 스타일
st.markdown(
    """
<style>
.block-container {padding-top: 1.6rem; max-width: 1400px;}
.kf-head {background:#111; color:#fff; padding:18px 26px; border-radius:14px; margin-bottom:18px;
          display:flex; align-items:center; gap:14px;}
.kf-head b {font-size:22px; letter-spacing:.5px;}
.kf-head span {color:#aaa; font-size:14px;}
.kf-mini {background:#fff; border-radius:12px; box-shadow:0 1px 4px rgba(0,0,0,.08);
          padding:16px 22px; min-height:112px;}
.kf-mini .t {color:#666; font-size:14px;}
.kf-mini .v {font-size:clamp(20px,2vw,26px); margin-top:6px; font-weight:500;}
.kf-card {background:#fff; border-radius:12px; box-shadow:0 1px 4px rgba(0,0,0,.08);
          margin-bottom:18px; overflow:hidden;}
.kf-card .h {padding:16px 24px; border-bottom:1px solid #eee; font-size:17px; font-weight:600;}
.kf-card .h small {color:#999; font-weight:400; font-size:12px; margin-left:6px;}
.kf-card .b {display:flex; flex-wrap:wrap; justify-content:space-around; gap:18px 6px; padding:30px 10px 26px;}
.kf-item {text-align:center; flex:1 1 100px; min-width:0;}
.kf-ic {width:62px; height:62px; border-radius:50%; background:#f1f3f5; margin:0 auto 14px;
        display:flex; align-items:center; justify-content:center; font-size:26px;}
.kf-num {font-size:clamp(22px,2.2vw,32px); font-weight:400; color:#222; white-space:nowrap;}
.kf-sub {font-size:13px; margin-top:2px;}
.kf-lab {color:#888; font-size:14px; margin-top:4px;}
.kf-note {color:#999; font-size:12px; padding:0 24px 14px;}
.kf-grid {display:grid; grid-template-columns:repeat(auto-fill,minmax(270px,1fr)); gap:14px; margin:8px 0 18px;}
.kf-rec {background:#fff; border-radius:12px; box-shadow:0 1px 4px rgba(0,0,0,.08); padding:16px 18px;
         border-top:4px solid #12b886;}
.kf-rec .rk {color:#999; font-size:12px;}
.kf-rec .kw {font-size:18px; font-weight:600; margin:2px 0 10px; word-break:keep-all;}
.kf-rec .sc {float:right; background:#e6fcf5; color:#0ca678; border-radius:20px; padding:2px 10px;
             font-size:13px; font-weight:600;}
.kf-rec .tg {background:#e7f5ff; color:#1971c2; border-radius:10px; padding:1px 7px; font-size:11px; margin-left:4px;}
.kf-chips {display:flex; flex-wrap:wrap; gap:6px; margin:4px 0 14px;}
.kf-chip {background:#fff; border:1px solid #dee2e6; border-radius:16px; padding:4px 11px; font-size:13px;}
.kf-chip b {color:#1971c2; margin-left:4px;}
.kf-rec .sec {font-size:12px; color:#888; margin:10px 0 4px; border-top:1px solid #f1f3f5; padding-top:8px;}
.kf-rec .sec span {color:#bbb;}
.kf-rec .row3 {display:grid; grid-template-columns:repeat(3,1fr); text-align:center;}
.kf-rec .row3 .v {font-size:16px; color:#222;}
.kf-rec .row3 .v.b {font-weight:700;}
.kf-rec .row3 .l {font-size:11px; color:#999;}
.kf-rec .row3 .lv {font-size:11px; font-weight:600;}
</style>
""",
    unsafe_allow_html=True,
)


def fmt(n) -> str:
    try:
        return f"{int(round(n)):,}"
    except (TypeError, ValueError):
        return "-"


def card(title: str, items: list[dict], help_text: str = "", note: str = "") -> str:
    """items: [{icon, value, label, sub, sub_color}]"""
    body = ""
    for it in items:
        sub = ""
        if it.get("sub"):
            sub = f'<div class="kf-sub" style="color:{it.get("sub_color", "#888")}">{escape(it["sub"])}</div>'
        body += (
            f'<div class="kf-item"><div class="kf-ic">{it["icon"]}</div>'
            f'<div class="kf-num">{escape(str(it["value"]))}</div>{sub}'
            f'<div class="kf-lab">{escape(it["label"])}</div></div>'
        )
    small = f"<small>{escape(help_text)}</small>" if help_text else ""
    nt = f'<div class="kf-note">{escape(note)}</div>' if note else ""
    return f'<div class="kf-card"><div class="h">{escape(title)}{small}</div><div class="b">{body}</div>{nt}</div>'


def mini(title: str, value: str, color: str = "#222") -> str:
    return (f'<div class="kf-mini"><div class="t">{escape(title)}</div>'
            f'<div class="v" style="color:{color}">{escape(value)}</div></div>')


def change_text(p):
    if p is None:
        return "", "#888"
    arrow = "▲" if p >= 0 else "▼"
    return f"{abs(p):.1f}% {arrow} 지난달 대비", ("#2f9e44" if p >= 0 else "#fa5252")


def _sat_html(p: float) -> str:
    lv, color = sat_level(p)
    return (f'<div class="v">{p:.2f}%</div><div class="lv" style="color:{color}">{lv}</div>')


def rec_cards(records: list[dict], name_col: str = "키워드", rank_label: str = "추천") -> str:
    """블랙키위처럼: 월간 검색량 / 월간 발행량 / 포화지수 를 PC·모바일·합계, 블로그·카페·전체로 한눈에."""
    html = '<div class="kf-grid">'
    for i, rd in enumerate(records, 1):
        lv, color = sat_level(rd.get("전체 포화(%)", rd.get("포화지수(%)", 0)))
        spaced = str(rd.get("띄어쓰기") or "").startswith("␣")
        title = rd[name_col]
        sub = (f'<div class="rk" style="margin:-6px 0 8px">{escape(rd["키워드"])}</div>'
               if name_col != "키워드" else "")
        if spaced and name_col == "키워드":  # '대구맛집' 보다 '대구 맛집' 으로 쓰는 게 블로그 글이 적다
            sub += (f'<div class="rk" style="margin:-6px 0 8px;color:#1c7ed6">␣ 띄어 쓰기 추천 · 붙여 쓴 '
                    f'‘{escape(str(rd.get("붙여 쓴 형태", "")))}’는 월 블로그 {fmt(rd["붙여 쓴 월 블로그 발행"])}</div>')
        est = "*" if rd.get("추정") else ""
        tag = ('<span class="tg">🔁 비슷한 표현</span>' if rd.get("출처") == "비슷한 표현" else "")
        html += (
            f'<div class="kf-rec" style="border-top-color:{color}">'
            f'<span class="sc">{rd["추천점수"]}점</span><div class="rk">{rank_label} {i}위 {tag}</div>'
            f'<div class="kw">{escape(str(title))}</div>{sub}'
            f'<div class="sec">월간 검색량</div><div class="row3">'
            f'<div><div class="v">{fmt(rd["PC 검색량"])}</div><div class="l">PC</div></div>'
            f'<div><div class="v">{fmt(rd["모바일 검색량"])}</div><div class="l">모바일</div></div>'
            f'<div><div class="v b">{fmt(rd["월간 검색량"])}</div><div class="l">합계</div></div></div>'
            f'<div class="sec">월간 발행량 <span>(최근 30일)</span></div><div class="row3">'
            f'<div><div class="v">{fmt(rd["월 블로그 발행"])}{est}</div><div class="l">블로그</div></div>'
            f'<div><div class="v">{fmt(rd["월 카페 발행"])}</div><div class="l">카페</div></div>'
            f'<div><div class="v b">{fmt(rd["월 전체 발행"])}</div><div class="l">전체</div></div></div>'
            f'<div class="sec">포화지수</div><div class="row3">'
            f'<div>{_sat_html(rd["블로그 포화(%)"])}<div class="l">블로그</div></div>'
            f'<div>{_sat_html(rd["카페 포화(%)"])}<div class="l">카페</div></div>'
            f'<div>{_sat_html(rd["전체 포화(%)"])}<div class="l">전체</div></div></div>'
            f'</div>'
        )
    return html + "</div>"


MONTH_COLS = ["월간 검색량", "PC 검색량", "모바일 검색량", "월 블로그 발행", "월 카페 발행", "월 전체 발행",
              "블로그 포화(%)", "카페 포화(%)", "전체 포화(%)"]
MONTH_CFG = {
    "추천점수": st.column_config.ProgressColumn(format="%d점", min_value=0, max_value=100),
    "월간 검색량": st.column_config.NumberColumn(format="%d"),
    "월 블로그 발행": st.column_config.NumberColumn("월 블로그 발행", format="%d", help="최근 30일 새 블로그 글 수"),
    "월 카페 발행": st.column_config.NumberColumn("월 카페 발행(추정)", format="%d"),
    "월 전체 발행": st.column_config.NumberColumn(format="%d"),
    "블로그 포화(%)": st.column_config.NumberColumn(format="%.2f%%"),
    "카페 포화(%)": st.column_config.NumberColumn(format="%.2f%%"),
    "전체 포화(%)": st.column_config.NumberColumn(format="%.2f%%"),
    "띄어쓰기": st.column_config.TextColumn("띄어쓰기", help="검색량은 같고, 띄어 쓴 형태의 블로그 글이 20% 넘게 적으면 키워드를 띄어 쓴 형태로 바꿔 보여 줍니다"),
    "붙여 쓴 월 블로그 발행": st.column_config.NumberColumn("붙여 쓴 형태 월 블로그 발행", format="%d"),
}
# 띄어쓰기 비교 칸 (네이버 광고 검색량은 띄어쓰기를 구분하지 않아서 같고, 블로그 글 수만 비교한다)
SPACE_COLS = ["띄어쓰기", "붙여 쓴 형태", "붙여 쓴 월 블로그 발행"]


# ---------------------------------------------------------------- 배포 모드 / 비밀번호
def _secrets() -> dict:
    """
    Streamlit Cloud 의 Secrets(비밀 설정). 내 PC 에서 실행할 때는 비어 있다.
    .env 파일 내용을 ENV 항목(따옴표 세 개로 감싼 여러 줄) 안에 통째로 붙여넣어도 읽는다.
    """
    try:
        sec = dict(st.secrets)
    except Exception:
        return {}
    raw = sec.get("ENV")
    if isinstance(raw, str):
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if v and not sec.get(k):
                sec[k] = v
    return sec


SECRETS = _secrets()
DEPLOYED = bool(SECRETS.get("NAVER_AD_API_KEY"))  # 클라우드에 키가 들어 있으면 '공용 사이트' 모드
# Streamlit Cloud 서버에서 실행 중인지 (저장소가 /mount/src 아래에 놓인다)
ON_CLOUD = os.getcwd().startswith("/mount/src") or os.environ.get("HOSTNAME", "") == "streamlit"

if ON_CLOUD and not DEPLOYED:
    # 공용 서버에서 키 입력 칸을 보여 주면 방문자 누구나 키를 바꾸거나 저장할 수 있어 위험하다 → 막는다
    st.error("🔧 관리자 설정이 아직 끝나지 않았습니다. (Streamlit 앱 Settings → Secrets 에 키를 넣어 주세요)")
    st.stop()

if DEPLOYED and SECRETS.get("APP_PASSWORD"):
    if not st.session_state.get("authed"):
        st.markdown('<div class="kf-head"><b>🔑 KEYWORD FINDER</b><span>네이버 키워드 검색량 · 발행량 · 포화지수</span></div>',
                    unsafe_allow_html=True)
        with st.form("login"):
            pw = st.text_input("비밀번호", type="password", placeholder="관리자에게 받은 비밀번호를 입력하세요")
            if st.form_submit_button("들어가기", type="primary"):
                if pw == str(SECRETS["APP_PASSWORD"]):
                    st.session_state["authed"] = True
                    st.rerun()
                st.error("비밀번호가 틀렸습니다.")
        st.stop()


@st.cache_resource
def _shared_cache() -> dict:
    """모든 사용자가 함께 쓰는 결과 저장소 — 같은 키워드는 6시간 동안 다시 조회하지 않아 API 한도를 아낀다."""
    return {}


CACHE_TTL = 6 * 3600


@st.cache_resource
def _executor():
    """검색 한 번에 모든 탭 분석을 동시에 돌리는 작업자 (모든 사용자 공용)"""
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=12)


def cache_has(kind: str, key: tuple) -> bool:
    import time as _t
    hit = _shared_cache().get((kind,) + key)
    return bool(hit and _t.time() - hit[0] < CACHE_TTL)


def take_job(kind: str, opts: tuple, label: str):
    """검색할 때 미리 시작해 둔 분석이 있으면 끝날 때까지 기다렸다가 [결과] 를 돌려준다 (없으면 None)."""
    job = st.session_state.get("jobs", {}).get(kind)
    if not job or job[0] != opts:
        return None
    with st.spinner(label):
        val = job[1].result()  # 오류가 났으면 여기서 다시 일어나 화면에 보인다
    st.session_state["jobs"].pop(kind, None)
    return [val]


def menus_of(text: str) -> tuple:
    return tuple(m.strip() for m in (text or "").replace("·", ",").split(",") if m.strip())


def cached(kind: str, key: tuple, fn):
    import time as _t
    store = _shared_cache()
    k = (kind,) + key
    hit = store.get(k)
    if hit and _t.time() - hit[0] < CACHE_TTL:
        return hit[1]
    val = fn()
    store[k] = (_t.time(), val)
    if len(store) > 500:  # 오래된 것부터 정리
        for old in sorted(store, key=lambda x: store[x][0])[:100]:
            store.pop(old, None)
    return val


# ---------------------------------------------------------------- 사이드바
with st.sidebar:
    if DEPLOYED:
        ad_key, ad_secret, ad_cid = (str(SECRETS["NAVER_AD_API_KEY"]), str(SECRETS["NAVER_AD_SECRET_KEY"]),
                                     str(SECRETS["NAVER_AD_CUSTOMER_ID"]))
        cid, csec = str(SECRETS["NAVER_CLIENT_ID"]), str(SECRETS["NAVER_CLIENT_SECRET"])
        provider = str(SECRETS.get("NAVER_API_PROVIDER", "apihub"))
        st.caption("🌐 공용 사이트 · 같은 키워드는 6시간 동안 저장된 결과를 보여줍니다")
    else:
        env = load_env()
        keys_ready = all(env[k] for k in ["NAVER_AD_API_KEY", "NAVER_AD_SECRET_KEY", "NAVER_AD_CUSTOMER_ID",
                                          "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET"])
        with st.expander("🔐 API 키 설정", expanded=not keys_ready):
            st.markdown("**① 검색광고 API** (검색량)")
            ad_key = st.text_input("API 키 (액세스라이선스)", env["NAVER_AD_API_KEY"], type="password")
            ad_secret = st.text_input("비밀키", env["NAVER_AD_SECRET_KEY"], type="password")
            ad_cid = st.text_input("CUSTOMER_ID", env["NAVER_AD_CUSTOMER_ID"])
            st.markdown("**② 네이버 검색 API** (발행량)")
            providers = {"apihub": "NAVER API HUB (네이버 클라우드)", "developers": "네이버 개발자센터 (기존 키)"}
            provider = st.radio("발급받은 곳", list(providers), format_func=providers.get,
                                index=0 if env["NAVER_API_PROVIDER"] != "developers" else 1)
            cid = st.text_input("Client ID", env["NAVER_CLIENT_ID"], type="password")
            csec = st.text_input("Client Secret", env["NAVER_CLIENT_SECRET"], type="password")
            if st.button("💾 키 저장"):
                save_env({
                    "NAVER_AD_API_KEY": ad_key, "NAVER_AD_SECRET_KEY": ad_secret,
                    "NAVER_AD_CUSTOMER_ID": ad_cid, "NAVER_CLIENT_ID": cid, "NAVER_CLIENT_SECRET": csec,
                    "NAVER_API_PROVIDER": provider,
                })
                st.success("저장했습니다.")

    st.header("⚡ 분석 방식")
    auto_all = st.checkbox("검색할 때 모든 분석을 자동으로 돌리기", value=False, key="auto_all",
                           help="끄면 검색할 때 기본 정보만 보고, 황금·연관·지역·업장 분석은 각 탭의 버튼을 누를 때만 돌아갑니다. "
                                "켜면 편하지만 네이버 하루 한도(25,000회)를 훨씬 빨리 씁니다.")
    st.header("🏆 황금 키워드 추천 옵션")
    deep = st.checkbox("깊게 찾기 (연관의 연관까지)", value=True,
                       help="상위 연관 키워드 5개로 한 번 더 확장해 후보를 넓힙니다.")
    match_opts = {"first": "주제어(첫 단어) 포함", "all": "핵심 단어 모두 포함",
                  "any": "핵심 단어 하나라도 포함", "none": "거르지 않음"}
    match = st.radio("관련성 필터", list(match_opts), format_func=match_opts.get,
                     help="‘팔공산 맛집’ → 주제어 ‘팔공산’, 핵심 단어 ‘팔공산’·‘맛집’. "
                          "띄어쓰기가 없으면 자동으로 나눕니다.")
    min_volume = st.number_input("최소 월간 검색량", 0, 1_000_000, 100, step=50)
    max_keywords = st.slider("발행량을 조회할 후보 수", 10, 150, 40, step=10,
                             help="많을수록 넓게 찾지만 오래 걸립니다(40개 ≈ 30~60초).")
    count_recent = True  # 항상 한 달(최근 30일) 기준 — 블랙키위와 같은 방식
    st.header("📍 지역 키워드 옵션")
    max_hoods = st.slider("동네·명소 키워드 최대 개수", 10, 60, 30, step=5)

# ---------------------------------------------------------------- 결과 기록 (Supabase)
STORE_CFG = SECRETS if SECRETS.get("SUPABASE_URL") else load_env()


@st.cache_resource
def _store_status() -> dict:
    """마지막 기록 결과 (모든 사용자 공용)."""
    return {}


with st.sidebar:
    if _st.is_on(STORE_CFG):
        last = _store_status().get("last")
        if last is None:
            st.caption("🗄️ 결과 기록: 켜짐 · 아직 새로 기록한 결과 없음")
        elif last[1]:
            st.caption(f"🗄️ 결과 기록: 켜짐 · {last[0]} {last[2]} 저장됨")
        else:
            st.caption(f"🗄️ 결과 기록: ⚠️ {last[0]} 저장 실패 — {last[2]}")
    else:
        st.caption("🗄️ 결과 기록: 꺼짐 (Secrets 에 SUPABASE_URL·SUPABASE_KEY 없음)")


def remembered(value, to_rows):
    """새로 조회한 결과를 Supabase 에 쌓아 두고 그대로 돌려준다 (6시간 저장분을 다시 꺼낼 때는 쌓지 않음)."""
    try:
        _st.save(STORE_CFG, to_rows(value), status=_store_status())
    except Exception as e:  # 기록이 안 돼도 분석은 계속한다
        print(f"[supabase] 기록 준비 실패: {e}")
    return value


# ---------------------------------------------------------------- 탭별 분석 옵션 · 동시 실행
def disc_opts(k: str) -> tuple:
    return (k, deep, match, min_volume, max_keywords, count_recent, _an.SPACING_VERSION)


def sim_opts(k: str) -> tuple:
    return (k, min_volume, max_keywords, count_recent, _an.SIMILAR_VERSION)


def reg_opts(k: str) -> tuple:
    return (k, min_volume, max_hoods, count_recent, _an.SPACING_VERSION)


def place_opts(k: str, menus: tuple) -> tuple:
    # 계산 방식(PLACE_VERSION)이 바뀌면 6시간 저장 결과 대신 새로 계산한다
    return (k, min_volume, max_keywords, count_recent, menus, _an.PLACE_VERSION)


def ind_opts(k: str, svcs: tuple) -> tuple:
    return (k, svcs, _an.INDUSTRY_VERSION)


def start_jobs(kw: str, qkind: str) -> dict:
    """
    '모든 분석 자동' 을 켰을 때만: 검색 한 번에 필요한 탭 분석(황금·비슷한·지역·업장)을 동시에 시작한다.
    예전에는 탭이 하나 끝나야 다음 탭을 시작해서 기다리는 시간이 모두 더해졌다.
    """
    if not auto_all:  # 기본: 탭의 버튼을 누를 때만 분석한다 (네이버 하루 한도 절약)
        return {}
    ex, jobs = _executor(), {}

    def clients():
        return SearchAdClient(ad_key, ad_secret, ad_cid), OpenApiClient(cid, csec, provider)

    def go(kind: str, opts: tuple, fn):
        if not cache_has(kind, opts):  # 6시간 안에 같은 분석을 했으면 그 결과를 쓴다
            jobs[kind] = (opts, ex.submit(fn))

    go("disc", disc_opts(kw), lambda: discover(*clients(), kw, deep, match, min_volume, max_keywords, count_recent))
    go("similar", sim_opts(kw), lambda: discover_similar(*clients(), kw, min_volume, max_keywords, count_recent))
    reg = parse_region(kw)
    if qkind == "region" and not (reg and not reg["category"]):
        go("region", reg_opts(kw), lambda: discover_region(*clients(), kw, min(min_volume, 50), max_hoods,
                                                           count_recent))
    if qkind == "place":
        menus = menus_of(st.session_state.get("place_menus", ""))
        svcs = menus_of(st.session_state.get("ind_svcs", ""))
        go("industry", ind_opts(kw, svcs), lambda: _an.discover_industry(*clients(), kw, 100, list(svcs)))
        go("place", place_opts(kw, menus), lambda: discover_place(*clients(), kw, min(min_volume, 30), max_keywords,
                                                                   count_recent, menus=list(menus)))
    return jobs


# ---------------------------------------------------------------- 검색창
st.markdown('<div class="kf-head"><b>🔑 KEYWORD FINDER</b><span>네이버 키워드 검색량 · 발행량 · 포화지수</span></div>',
            unsafe_allow_html=True)

MODES = ["🔍 키워드 분석", "🗺️ 지도로 주변 키워드 (빠름)"]
mode = st.radio("모드", MODES, horizontal=True, label_visibility="collapsed", key="mode")


def use_place(p: dict):
    """고른 업장의 '이름 + 주소'를 입력칸에 넣고 바로 주변 키워드를 찾는다 (버튼 콜백)"""
    st.session_state["map_text"] = f"{p['title']}\n{p.get('road_address') or p['address']}"
    st.session_state["map_autorun"] = True


def map_mode():
    """네이버 지도 공유 내용(또는 업장 이름) → 업장 근처에서 검색 많은 키워드. 검색량만 봐서 빠르다."""
    # 📷 지도 사진: 끌어다 놓기 · Ctrl+V 붙여넣기 (st.chat_input 이 둘 다 받는다)
    st.markdown("**📷 지도 사진으로 찾기** — 지도 화면을 캡처해서 아래 칸에 **끌어다 놓거나 Ctrl+V로 붙여 넣고** ➤ 를 누르세요")
    with st.container():
        sent = st.chat_input("여기에 지도 사진을 끌어다 놓거나 붙여 넣기 (Ctrl+V)", key="map_pic",
                             accept_file=True, file_type=["png", "jpg", "jpeg", "webp"])
    if sent:
        files = getattr(sent, "files", None) or []
        typed = (getattr(sent, "text", "") or "").strip()
        if files:
            data = files[0].getvalue()
            st.session_state["map_img"] = data
            with st.spinner("사진 속 글자를 읽고 업장을 찾는 중…"):
                try:
                    found = _an.places_from_text(OpenApiClient(cid, csec, provider), _ocr.image_text(data))
                    st.session_state["map_found"], st.session_state["map_ocr_err"] = found, None
                    st.session_state["map_area"] = _an.photo_area(found)
                except Exception as e:
                    st.session_state["map_found"], st.session_state["map_ocr_err"] = [], str(e)
                    st.session_state["map_area"] = None
        elif typed:  # 사진 없이 글자만 보냈으면 업장 이름으로 쓴다
            st.session_state["map_text"] = typed
    if st.session_state.get("map_img"):
        found = st.session_state.get("map_found") or []
        c1, c2 = st.columns([1, 2])
        c1.image(st.session_state["map_img"], use_container_width=True)
        with c2:
            if st.session_state.get("map_ocr_err"):
                st.warning(st.session_state["map_ocr_err"])
            elif not found:
                st.info("사진에서 업장 이름을 찾지 못했어요. 업장 이름이 크게 보이게 캡처하거나, 아래 칸에 이름을 직접 적어 주세요.")
            else:
                if st.session_state.get("map_area"):
                    st.caption(f"📍 사진 속 지역: **{st.session_state['map_area']}** — 아래에 업장 이름만 적어도 이 지역에서 찾아요")
                pick = st.radio("사진에서 찾은 곳 — 내 업장이 있으면 고르세요 (없으면 아래 칸에 이름을 적으세요)", range(len(found)),
                                format_func=lambda i: f"{found[i]['title']} · {found[i]['category'].split('>')[-1]} · "
                                                      f"{found[i]['address']}", key="map_pick")

                st.button("✅ 이 업장으로 찾기", on_click=use_place, args=(found[pick],), type="primary")

    go = st.session_state.pop("map_autorun", False)
    with st.form("map_form", border=False):
        text = st.text_area(
            "네이버 지도 공유 내용 또는 업장 이름", height=110, key="map_text",
            placeholder="네이버 지도 앱에서 업장 → [공유] → [복사] 한 내용을 그대로 붙여 넣으세요.\n"
                        "예)  [네이버 지도]\n      우수 마곡점\n      서울 강서구 마곡중앙로 161\n"
                        "업장 이름만 적어도 돼요 (예: 우수 마곡점)")
        c1, c2, c3 = st.columns([1, 1, 2])
        radius = c1.selectbox("업장에서 거리", [1000, 2000, 3000, 5000], index=2,
                              format_func=lambda m: f"{m // 1000}km 안")
        minv = c2.number_input("최소 월간 검색량", 0, 1_000_000, 1000, step=500)
        menus = c3.text_input("판매 메뉴 (선택)", placeholder="예: 갈비, 냉면 — 쉼표로 구분")
        go = st.form_submit_button("🗺️ 주변 키워드 찾기", type="primary") or go
    if go:
        if not text.strip():
            st.warning("지도 공유 내용이나 업장 이름을 넣어 주세요.")
            return
        area = st.session_state.get("map_area") if st.session_state.get("map_img") else None
        opts = (text.strip(), radius, minv, menus_of(menus), area, _an.NEARBY_VERSION)
        with st.spinner("업장 위치와 주변 키워드 찾는 중… (보통 10~20초)"):
            try:
                out = cached("nearby", opts, lambda: remembered(_an.discover_nearby(
                    SearchAdClient(ad_key, ad_secret, ad_cid), OpenApiClient(cid, csec, provider),
                    text.strip(), radius, minv, list(menus_of(menus)), area),
                    lambda v: _st.rows_from_table("지도 주변 키워드", v["name"], v.get("df"),
                                                  region_label(v["region"]) if v.get("region") else None)))
            except Exception as e:
                st.error(f"오류: {type(e).__name__} {e}")
                return
        st.session_state["near_out"], st.session_state["near_sat"] = out, None

    out = st.session_state.get("near_out")
    if not out:
        st.caption("검색량만 보고 찾아서 빨라요. 블로그 경쟁도(포화지수)는 결과가 나온 뒤 **상위 20개만** 따로 확인할 수 있어요.")
        return
    place, reg = out.get("place"), out.get("region")
    if place:
        st.success(f"🏪 **{place['title']}** · {place['category'] or '업종 정보 없음'} · "
                   f"{place['road_address'] or place['address']}")
    elif out.get("local_error"):
        st.warning("네이버 **지역 검색** API를 쓸 수 없어 업장 위치를 찾지 못했어요. 거리 확인 없이 같은 구 기준으로 찾았어요.")
    elif out.get("suggestions"):
        sug = out["suggestions"]
        st.warning(f"‘{out['input']['name']}’과(와) 이름이 똑같은 업장은 없어요. **혹시 아래 중 하나인가요?**")
        k = st.radio("비슷한 업장", range(len(sug)), key="near_sug", label_visibility="collapsed",
                     format_func=lambda i: f"{sug[i]['title']} · {sug[i]['category'].split('>')[-1]} · "
                                           f"{sug[i]['road_address'] or sug[i]['address']}")
        st.button("✅ 이 업장으로 찾기", on_click=use_place, args=(sug[k],), type="primary", key="near_sug_go")
        st.caption("목록에 없으면 네이버 지도에 나오는 이름 그대로 적거나, 지도 앱 [공유] → [복사] 내용을 붙여 넣어 주세요.")
        return
    else:
        st.warning(f"네이버 지도에서 ‘{out['input']['name']}’ 업장을 찾지 못했어요. 지도에 나오는 이름 그대로 넣거나, "
                   "공유 내용을 통째로 붙여 넣어 주세요.")
    if not reg:
        st.info("업장 위치(시·구)를 알 수 없어 주변 키워드를 만들지 못했어요.")
        return

    spots = out.get("spots") or []
    if spots:
        st.markdown("#### 🗺️ 업장 근처 장소")
        sdf = pd.DataFrame(spots)
        sdf["거리"] = sdf["거리(m)"].map(lambda d: "-" if d is None or pd.isna(d) else
                                      (f"{int(d)}m" if d < 1000 else f"{d / 1000:.1f}km"))
        st.dataframe(sdf[["장소", "거리", "대표 키워드", "대표 검색량", "키워드 수", "근거"]], use_container_width=True,
                     hide_index=True, column_config={"대표 검색량": st.column_config.NumberColumn(format="%d")})
    if out.get("rejected"):
        st.caption(f"🚫 멀어서(또는 위치를 못 찾아서) 뺀 곳: {', '.join(out['rejected'][:15])}")

    df = out["df"]
    if df.empty:
        st.info("근처 장소 이름이 들어간 키워드를 찾지 못했어요. **거리**를 늘려 보세요.")
        return
    show = df.copy()
    show["거리"] = show["거리(m)"].map(lambda d: "구 전체" if d is None or pd.isna(d) else
                                    (f"{int(d)}m" if d < 1000 else f"{d / 1000:.1f}km"))
    cols = ["키워드", "장소", "거리", "월간 검색량", "PC 검색량", "모바일 검색량", "광고 경쟁"]
    cfg = {c: st.column_config.NumberColumn(format="%d") for c in ["월간 검색량", "PC 검색량", "모바일 검색량"]}
    minv = out.get("min_volume", 0)
    over = show[show["기준 이상"]]
    under = show[~show["기준 이상"]]
    if over.empty:
        st.warning(f"월간 검색량 **{minv:,} 이상**인 근처 키워드는 없어요. 대신 근처 키워드를 **검색량 순으로 모두** 보여 드려요.")
        over, under = show, show.iloc[0:0]
    else:
        st.markdown(f"#### 🔎 업장 주변 검색 {minv:,} 이상 키워드 {len(over)}개 (검색량 순)")
    st.dataframe(over[cols], use_container_width=True, hide_index=True, height=min(560, 38 + 35 * len(over)),
                 column_config=cfg)
    if not under.empty:
        with st.expander(f"검색량 {minv:,} 미만 근처 키워드 {len(under)}개 더 보기"):
            st.dataframe(under[cols], use_container_width=True, hide_index=True, column_config=cfg)
    st.caption("검색에 쓴 업종 단어: " + " · ".join(out.get("words") or []) +
               " — 다른 메뉴·업종 키워드도 보고 싶으면 위 **판매 메뉴** 칸에 적어 주세요.")
    buf = io.BytesIO()
    show[cols + ["기준 이상"]].to_excel(buf, index=False, sheet_name="주변키워드")
    st.download_button("⬇️ 엑셀 다운로드 (전체)", buf.getvalue(), f"{out['name']}_주변키워드.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    df = df.loc[over.index]  # 경쟁도는 위 표(기준 이상)에서 확인한다

    st.markdown("#### 📝 블로그 쓰기 좋은지 확인")
    n = min(20, len(df))
    if st.session_state.get("near_sat") is None:
        st.caption(f"검색량 상위 {n}개의 최근 30일 블로그·카페 글 수를 세어 포화지수와 추천점수를 계산해요 (30초~1분).")
        if st.button(f"📝 상위 {n}개 경쟁도 확인", type="primary"):
            bar = st.progress(0.0, text="블로그 글 수 세는 중…")
            sat = cached("nearby_sat", (tuple(df["키워드"].head(n)), n), lambda: _an.nearby_saturation(
                OpenApiClient(cid, csec, provider), df, n,
                progress=lambda d, t: bar.progress(d / t, text=f"블로그 글 수 세는 중… {d}/{t}")))
            bar.empty()
            st.session_state["near_sat"] = sat
            st.rerun()
    else:
        sat = st.session_state["near_sat"]
        st.caption("**찾는 사람은 많은데 글은 적은** 순서 · 모든 숫자는 한 달 기준 · * 표시 = 글이 많아 발행 속도로 추정")
        st.markdown(rec_cards(sat.head(12).to_dict("records")), unsafe_allow_html=True)
        st.dataframe(sat[["추천점수", "경쟁도", "키워드", "장소"] + MONTH_COLS], use_container_width=True,
                     hide_index=True, column_config=MONTH_CFG)


if mode == MODES[1]:
    if not all([ad_key, ad_secret, ad_cid, cid, csec]):
        st.error("API 키가 설정되지 않았습니다. (공용 사이트라면 관리자에게 문의하세요)" if DEPLOYED
                 else "왼쪽 ‘API 키 설정’에 키 5개를 입력하고 저장해 주세요.")
        st.stop()
    map_mode()
    st.stop()
if "pending_query" in st.session_state:
    st.session_state["q"] = st.session_state.pop("pending_query")
    st.session_state["auto_submit"] = True

with st.form("search", border=False):
    c1, c2 = st.columns([5, 1])
    query = c1.text_input("키워드", placeholder="분석할 키워드를 입력하고 Enter (예: 팔공산 맛집)",
                          label_visibility="collapsed", key="q")
    submitted = c2.form_submit_button("🔍 분석", type="primary", use_container_width=True)

if st.session_state.pop("auto_submit", False):
    submitted = True

if submitted:
    if not query.strip():
        st.warning("키워드를 입력해 주세요.")
        st.stop()
    if not all([ad_key, ad_secret, ad_cid, cid, csec]):
        st.error("API 키가 설정되지 않았습니다. (공용 사이트라면 관리자에게 문의하세요)" if DEPLOYED
                 else "왼쪽 ‘API 키 설정’에 키 5개를 입력하고 저장해 주세요.")
        st.stop()
    ad = SearchAdClient(ad_key, ad_secret, ad_cid)
    api = OpenApiClient(cid, csec, provider)
    kw = query.strip()
    # 검색어 종류: 업장·숙소 이름 / 지역·명소+업종 / 상품·주제 → 맞는 탭 분석을 기본 정보와 동시에 시작
    qkind = classify_query(api, kw)
    is_place = qkind == "place"
    st.session_state["qkind"] = qkind
    st.session_state["jobs"] = start_jobs(kw, qkind)
    try:
        with st.spinner(f"‘{query.strip()}’ 분석 중…"):
            detail = cached("detail", (query.strip(), _an.SPACING_VERSION), lambda: remembered(keyword_detail(ad, api, query.strip()), _st.rows_from_detail))
    except Exception as e:
        st.error(f"오류: {type(e).__name__} {e}")
        st.stop()
    st.session_state["detail"] = detail
    # 탭 분석은 버튼을 눌러야 돈다. 자동을 켰거나, 6시간 안에 저장된 결과가 있으면(횟수를 안 씀) 바로 보여 준다
    menus, svcs = (menus_of(st.session_state.get(k, "")) for k in ("place_menus", "ind_svcs"))
    st.session_state["disc_df"] = None
    st.session_state["disc_opts"] = None
    st.session_state["run_disc"] = auto_all or cache_has("disc", disc_opts(kw))
    st.session_state["reg_out"] = None
    st.session_state["reg_opts"] = None
    st.session_state["is_place"] = is_place
    st.session_state["run_reg"] = (auto_all and qkind == "region") or cache_has("region", reg_opts(kw))
    st.session_state["place_out"] = None
    st.session_state["place_opts"] = None
    st.session_state["run_place"] = (auto_all and is_place) or cache_has("place", place_opts(kw, menus))
    st.session_state["run_ind"] = (auto_all and is_place) or cache_has("industry", ind_opts(kw, svcs))
    st.session_state["sim_out"] = None
    st.session_state["sim_opts"] = None
    st.session_state["run_sim"] = auto_all or cache_has("similar", sim_opts(kw))

detail = st.session_state.get("detail")
if not detail:
    st.info("위 검색창에 키워드를 입력하면 블랙키위처럼 검색량·발행량·포화지수를 보여드립니다.")
    st.stop()

row = detail["row"]
tab1, tab2, tab7, tab8, tab6, tab4, tab5, tab3 = st.tabs(["기본 정보", "🏆 황금 키워드 추천", "✍️ 제목 추천",
                                                          "📰 상위 글 분석", "🔁 연관 키워드", "📍 지역 키워드",
                                                          "🏪 업장 키워드", "트렌드 분석"])

# ---------------------------------------------------------------- 탭1: 기본 정보
with tab1:
    st.markdown(f"### {escape(detail['keyword'])}")
    if not auto_all:
        more = {"place": "**🏪 업장 키워드** 탭에서 이 업장에 맞는 키워드를",
                "region": "**📍 지역 키워드** 탭에서 근처 동네 키워드를"}.get(
            st.session_state.get("qkind"), "**🏆 황금 키워드 추천** 탭에서 글이 적고 검색 많은 키워드를")
        st.caption(f"👉 더 깊게 보려면 {more} 찾아보세요. 각 탭의 빨간 버튼을 누를 때만 분석합니다.")
    lvl_total, col_total = sat_level(detail["sat"]["전체"])
    g_color = {"A": "#12b886", "B": "#40c057", "C": "#fab005", "D": "#fd7e14", "E": "#fa5252"}[detail["grade"]]
    m1, m2, m3, m4 = st.columns(4)
    m1.markdown(mini("키워드 등급", detail["grade"], g_color), unsafe_allow_html=True)
    m2.markdown(mini("검색 광고 경쟁", row.get("광고 경쟁") or "-"), unsafe_allow_html=True)
    m3.markdown(mini("월평균 광고 클릭수", fmt(detail["clicks"])), unsafe_allow_html=True)
    m4.markdown(mini("모바일 검색 비중", f"{detail['mobile_share']:.0f}%"), unsafe_allow_html=True)
    if detail.get("spacing_test"):
        with st.expander("🧪 띄어쓰기 시험 (네이버 API 가 띄어쓰기·따옴표를 구분하는지 확인)"):
            st.dataframe(pd.DataFrame(detail["spacing_test"]), use_container_width=True, hide_index=True)
    st.write("")

    left, right = st.columns(2)
    with left:
        st.markdown(card("월간 검색량", [
            {"icon": "🖥️", "value": fmt(row["PC 검색량"]), "label": "PC"},
            {"icon": "📱", "value": fmt(row["모바일 검색량"]), "label": "Mobile"},
            {"icon": "➕", "value": fmt(row["월간 검색량"]), "label": "Total"},
        ], "최근 30일 · 검색광고 API"), unsafe_allow_html=True)

        mo = detail["month"]
        if mo.get("ok"):
            t1, c1_ = change_text(mo["mtd_change"])
            t2, c2_ = change_text(mo["projected_change"])
            st.markdown(card(f"{mo['month']}월 예상 검색량", [
                {"icon": "🔍", "value": fmt(mo["mtd"]), "label": f"{mo['month']}월 {mo['upto_day']}일까지 검색량",
                 "sub": t1, "sub_color": c1_},
                {"icon": "📊", "value": fmt(mo["projected"]),
                 "label": f"{mo['month']}월 {mo['days_in_month']}일까지 예상되는 검색량", "sub": t2, "sub_color": c2_},
            ], "데이터랩 일별 추이로 환산"), unsafe_allow_html=True)
        else:
            st.markdown(card("이번 달 예상 검색량", [
                {"icon": "🔍", "value": "-", "label": "검색어 트렌드 API가 필요합니다"},
            ]), unsafe_allow_html=True)

    with right:
        est = " (추정)" if detail["blog_est"] else ""
        st.markdown(card("월간 콘텐츠 발행량", [
            {"icon": "📝", "value": fmt(detail["blog_30"]), "label": f"블로그{est}"},
            {"icon": "☕", "value": fmt(detail["cafe_30"]), "label": "카페 (추정)"},
            {"icon": "📚", "value": fmt(detail["total_30"]), "label": "전체"},
        ], "최근 30일", note=f"누적 문서 수 · 블로그 {fmt(detail['blog_total'])} / 카페 {fmt(detail['cafe_total'])}"),
            unsafe_allow_html=True)

        items = []
        for name, icon in [("블로그", "📝"), ("카페", "☕"), ("전체", "📚")]:
            p = detail["sat"][name]
            lv, colr = sat_level(p)
            items.append({"icon": icon, "value": f"{p:.2f}%", "label": name, "sub": lv, "sub_color": colr})
        st.markdown(card("콘텐츠 포화 지수", items, "월간 발행량 ÷ 월간 검색량"), unsafe_allow_html=True)

    with st.expander("ℹ️ 지표 설명"):
        st.markdown(
            "- **월간 콘텐츠 발행량(블로그)**: 최근 30일 동안 발행된 블로그 글 수. 1,000건이 넘으면 최신 1,000건의 발행 속도로 환산합니다(추정).\n"
            "- **카페 발행량**: 카페 검색 결과에는 작성일이 없어, 블로그의 ‘최근 30일 비율’을 카페 누적 문서 수에 적용한 추정치입니다.\n"
            "- **포화 지수**: 낮을수록 검색 수요 대비 글이 적어 상위 노출에 유리합니다. "
            "10% 미만 매우 낮음 · 30% 미만 낮음 · 50% 미만 보통 · 70% 미만 높음 · 그 이상 매우 높음.\n"
            "- **키워드 등급**: 전체 포화 지수 기준 A(10% 미만)~E(150% 이상).\n"
            "- **예상 검색량**: 데이터랩 일별 상대값을 최근 30일 검색량에 맞춰 환산하고, 남은 날은 최근 7일 평균으로 채운 값입니다."
        )

# ---------------------------------------------------------------- 탭2: 황금 키워드 추천
with tab2:
    opts = disc_opts(detail["keyword"])
    fresh = st.session_state.get("disc_df") is not None and st.session_state.get("disc_opts") == opts
    if not fresh:
        if st.session_state.get("disc_opts") is not None:
            st.info("옵션이 바뀌었습니다. 다시 찾아 주세요.")
        run_now = st.session_state.pop("run_disc", False)
        if st.button("🏆 황금 키워드 찾기", type="primary") or run_now:
            bar = st.progress(0.0, text="연관 키워드 수집 중…")
            try:
                pre = take_job("disc", opts, "황금 키워드 찾는 중… (다른 탭도 함께 분석하고 있어요)")
                df, info = cached("disc", opts, lambda: remembered(pre[0] if pre else discover(
                    SearchAdClient(ad_key, ad_secret, ad_cid), OpenApiClient(cid, csec, provider),
                    detail["keyword"], deep, match, min_volume, max_keywords, count_recent,
                    progress=lambda d, t: bar.progress(d / t, text=f"발행량 조회 중… {d}/{t}"),
                ), lambda v: _st.rows_from_table("황금 키워드", detail["keyword"], v[0])))
            except Exception as e:
                bar.empty()
                st.error(f"오류: {type(e).__name__} {e}")
                st.stop()
            bar.empty()
            st.session_state["disc_df"], st.session_state["disc_info"] = df, info
            st.session_state["disc_opts"] = opts
            st.rerun()
        else:
            st.caption(f"‘{detail['keyword']}’와 관련된 키워드를 넓게 모아 검색량은 많고 발행량은 적은 순으로 추천합니다.")

    df = st.session_state.get("disc_df")
    info = st.session_state.get("disc_info", {})
    if fresh and df is not None:
        if df.empty:
            st.info("조건에 맞는 키워드가 없습니다. 최소 검색량을 낮추거나 관련성 필터를 ‘거르지 않음’으로 바꿔 보세요.")
        else:
            msg = (f"연관 키워드 {info.get('collected', 0)}개 수집 → 관련 {info.get('relevant', 0)}개 → "
                   f"검색량 상위 {info.get('checked', 0)}개 발행량 조회")
            if info.get("failed"):
                msg += f" · 조회 실패로 제외 {len(info['failed'])}개"
            st.caption(msg)
            toks = info.get("tokens", [])
            if toks:
                st.caption("핵심 단어: " + " · ".join(f"‘{t}’" for t in toks))
            if info.get("relaxed"):
                st.caption(f"⚠️ 관련 키워드가 5개 미만이라 필터를 ‘{match_opts[info['relaxed']]}’(으)로 넓혔습니다.")

            recs = df[~df["시드"]].head(12)
            html = rec_cards(recs.to_dict("records"))
            vars_ = [(k, v) for k, v in info.get("variants", []) if v > 0]
            if vars_:
                st.markdown("#### 🔁 비슷하게 검색하는 표현")
                st.caption("‘근처·주변·밥집·식당·추천’처럼 같은 뜻으로 바꿔 검색하는 표현 중 실제 검색량이 있는 것 (월간 검색량)")
                chips = "".join(f'<span class="kf-chip">{escape(k)}<b>{fmt(v)}</b></span>' for k, v in vars_[:24])
                st.markdown(f'<div class="kf-chips">{chips}</div>', unsafe_allow_html=True)
            st.markdown("#### 🏆 추천 키워드 TOP 12")
            st.caption("모든 숫자는 **한 달 기준**입니다 · 발행량 = 최근 30일 새 글 수 · 포화지수 = 월 발행량 ÷ 월 검색량 "
                       "(낮을수록 경쟁이 적음) · * 표시 = 글이 많아 발행 속도로 추정 · "
                       "**파란 글씨 ␣ = 띄어 쓰면 블로그 글이 더 적어서 띄어 쓴 형태로 보여 준 키워드** (예: 대구맛집 → 대구 맛집)")
            st.markdown(html, unsafe_allow_html=True)

            s1, s2 = st.columns([4, 1])
            pick_kw = s1.selectbox("추천 키워드 자세히 보기", recs["키워드"].tolist(), label_visibility="collapsed")
            if s2.button("🔎 이 키워드 상세 분석", use_container_width=True):
                st.session_state["pending_query"] = pick_kw
                st.rerun()

            st.markdown("#### 전체 후보")
            show = ["추천점수", "경쟁도", "키워드", *SPACE_COLS, "출처"] + MONTH_COLS + ["광고 경쟁"]
            view = df[[c for c in show if c in df.columns]]
            f1, f2 = st.columns([2, 3])
            grades = [g for g in ["🟢 매우 낮음", "🟢 낮음", "🟡 보통", "🟠 높음", "🔴 매우 높음"]
                      if g in set(view["경쟁도"])]
            gp = f1.multiselect("경쟁도 필터", grades, default=grades)
            qq = f2.text_input("키워드 포함 검색", "")
            view = view[view["경쟁도"].isin(gp)]
            if qq:
                view = view[view["키워드"].str.contains(qq, case=False)]
            st.dataframe(view, use_container_width=True, hide_index=True, height=520, column_config=MONTH_CFG)
            d1, d2 = st.columns(2)
            d1.download_button("⬇️ CSV 다운로드", view.to_csv(index=False).encode("utf-8-sig"),
                               f"{detail['keyword']}_황금키워드.csv", "text/csv")
            buf = io.BytesIO()
            view.to_excel(buf, index=False, sheet_name="황금키워드")
            d2.download_button("⬇️ 엑셀 다운로드", buf.getvalue(), f"{detail['keyword']}_황금키워드.xlsx",
                               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            with st.expander("ℹ️ 추천점수 계산 방법"):
                st.markdown(
                    "- **추천점수(100점)** = 검색량 점수(50) + 경쟁 점수(50)\n"
                    "- 검색량 점수: 월 1천 회=30점, 1만 회=40점, 10만 회 이상=50점\n"
                    "- 경쟁 점수: 검색량 대비 글이 적을수록 높음 (포화지수 0%=50점)\n"
                    "- 그래서 **찾는 사람은 꽤 많은데 글은 적은** 키워드가 위로 올라옵니다."
                )

# ---------------------------------------------------------------- 탭6: 비슷한 키워드
with tab6:
    sopts = sim_opts(detail["keyword"])
    sfresh = st.session_state.get("sim_out") is not None and st.session_state.get("sim_opts") == sopts
    if not sfresh:
        run_now = st.session_state.pop("run_sim", False)
        if st.button("🔁 연관 키워드 찾기", type="primary") or run_now:
            bar = st.progress(0.0, text="연관 키워드 모으고 블로그 함께 언급 확인 중… (30초~1분)")
            try:
                pre = take_job("similar", sopts, "연관 키워드 찾는 중…")
                sout = cached("similar", sopts, lambda: remembered(pre[0] if pre else discover_similar(
                    SearchAdClient(ad_key, ad_secret, ad_cid), OpenApiClient(cid, csec, provider),
                    detail["keyword"], min_volume, max_keywords, count_recent,
                    progress=lambda d, t: bar.progress(d / t, text=f"발행량 조회 중… {d}/{t}"),
                ), lambda v: _st.rows_from_table("연관 키워드", detail["keyword"], v[0])))
            except Exception as e:
                bar.empty()
                st.error(f"오류: {type(e).__name__} {e}")
                st.stop()
            bar.empty()
            st.session_state["sim_out"], st.session_state["sim_opts"] = sout, sopts
            st.rerun()
        else:
            st.caption(f"‘{detail['keyword']}’와 함께 검색·언급되는 연관 키워드를 넓게 모아 **검색량은 많고 블로그 글은 적은** 순서로 "
                       "보여줍니다. (예: 보다스테이 → 광안리숙소·광안리호텔 / 단체복 제작 → 반티 제작)")

    sout = st.session_state.get("sim_out")
    if sfresh and sout is not None:
        sdf, sinfo = sout
        if sdf.empty:
            st.info("연관 키워드를 찾지 못했습니다. 왼쪽 ‘최소 월간 검색량’을 낮춰 보세요.")
        else:
            seed = sinfo.get("seed")
            st.caption(f"연관 키워드 {sinfo.get('collected', 0):,}개 중 검색량 많은 {sinfo.get('checked', 0)}개를 블로그에서 확인해 "
                       f"관련 있는 {sinfo.get('similar', len(sdf))}개를 찾고, 그중 {len(sdf)}개의 발행량을 조회했습니다"
                       + (f" · 검색어 ‘{detail['keyword']}’ 월간 검색량 {fmt(seed['월간 검색량'])}" if seed else "")
                       + " · 더 많이 보려면 왼쪽 ‘발행량을 조회할 후보 수’를 늘리세요.")
            mined_found = [k for k in sinfo.get("mined", []) if k in set(sdf["키워드"].map(_an._norm))]
            if mined_found:
                st.markdown("#### 🧴 블로그 글에서 찾은 제품·종류 이름")
                st.caption(f"‘{detail['keyword']}’ 블로그 글에 자주 나오는 이름 중 검색량이 있는 것 (월간 검색량)")
                vol_of = dict(zip(sdf["키워드"].map(_an._norm), sdf["월간 검색량"]))
                chips = "".join(f'<span class="kf-chip">{escape(k)}<b>{fmt(vol_of[k])}</b></span>' for k in mined_found[:30])
                st.markdown(f'<div class="kf-chips">{chips}</div>', unsafe_allow_html=True)
            st.markdown("#### 🏆 검색량 많고 글은 적은 연관 키워드 TOP 12")
            st.caption("추천점수 순(검색량 점수 50 + 경쟁 점수 50) · 모든 숫자는 한 달 기준 · * 표시 = 글이 많아 발행 속도로 추정 · "
                       "**파란 글씨 ␣ = 띄어 쓰면 블로그 글이 더 적어서 띄어 쓴 형태로 보여 준 키워드** (예: 대구맛집 → 대구 맛집)")
            st.markdown(rec_cards(sdf.head(12).to_dict("records")), unsafe_allow_html=True)

            st.markdown("#### 🔎 검색량 많은 순")
            byv = sdf.sort_values("월간 검색량", ascending=False)
            chips = "".join(f'<span class="kf-chip">{escape(k)}<b>{fmt(v)}</b></span>'
                            for k, v in zip(byv["키워드"].head(30), byv["월간 검색량"].head(30)))
            st.markdown(f'<div class="kf-chips">{chips}</div>', unsafe_allow_html=True)

            s1, s2 = st.columns([4, 1])
            pick_kw = s1.selectbox("연관 키워드 자세히 보기", sdf["키워드"].tolist(), label_visibility="collapsed",
                                   key="sim_pick")
            if s2.button("🔎 상세 분석", use_container_width=True, key="sim_go"):
                st.session_state["pending_query"] = pick_kw
                st.rerun()

            st.markdown("#### 전체 목록")
            cols = ["추천점수", "경쟁도", "키워드", *SPACE_COLS, "월간 검색량", "비슷한 근거", "함께 언급(%)"] + MONTH_COLS[1:]
            view = sdf[[c for c in cols if c in sdf.columns]]
            f1, f2 = st.columns([2, 3])
            grades = [g for g in ["🟢 매우 낮음", "🟢 낮음", "🟡 보통", "🟠 높음", "🔴 매우 높음"] if g in set(view["경쟁도"])]
            gp = f1.multiselect("경쟁도 필터 (블로그 글이 적을수록 낮음)", grades, default=grades, key="sim_grade")
            sort_by = f2.radio("정렬", ["추천점수", "월간 검색량", "블로그 포화(%)"], horizontal=True, key="sim_sort")
            view = view[view["경쟁도"].isin(gp)].sort_values(sort_by, ascending=(sort_by == "블로그 포화(%)"))
            st.dataframe(view, use_container_width=True, hide_index=True, height=520,
                         column_config={**MONTH_CFG, "함께 언급(%)": st.column_config.NumberColumn(format="%.1f%%")})
            buf = io.BytesIO()
            view.to_excel(buf, index=False, sheet_name="연관키워드")
            st.download_button("⬇️ 연관 키워드 엑셀 다운로드", buf.getvalue(), f"{detail['keyword']}_연관키워드.xlsx",
                               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            with st.expander("ℹ️ 어떻게 찾나요?"):
                st.markdown(
                    "**후보 모으기**\n"
                    "- 네이버 연관 키워드: 검색어 → 검색량 많은 연관 5개 + ‘검색어 추천·인기·색상·종류·가격·후기’ → "
                    "함께 언급 많은 5개로 한 번 더 (3단계)\n"
                    "- 블로그 글: ‘맥 립스틱’ 글 100개에 자주 나오는 ‘맥 ○○’ 이름(맥 허그미·맥 멀잇오버 …)\n"
                    "**관련 있다고 보는 근거** (하나라도)\n"
                    f"- **함께 언급**: ‘검색어 + 키워드’ 블로그 글 수 ÷ 둘 중 글이 적은 쪽의 글 수 ≥ {_an.SIMILAR_MIN_CO * 100:.0f}% "
                    "(‘맥허그미’는 ‘맥 허그미’처럼 띄어서 찾아요)\n"
                    "- **블로그 글에 자주 나옴**: 검색어 블로그 글 2개 이상에 나온 이름\n"
                    "- **같은 틀 + 연관 반복**: 앞말·뒷말이 같고, 두 단계 이상 연관 키워드에 나옴\n"
                    "결과는 **추천점수 순**(검색량 많고 블로그 글 적은 순)이고, 더 많이 보려면 ‘발행량을 조회할 후보 수’를 늘리세요."
                )

# ---------------------------------------------------------------- 탭4: 지역 키워드
with tab4:
    reg = parse_region(detail["keyword"])
    if reg and not reg["category"]:
        st.info("지역 뒤에 업종을 붙여 검색해 주세요. 예) ‘대구 동구 맛집’, ‘수성구 카페’, ‘팔공산 맛집’")
    elif st.session_state.get("qkind") == "place":
        st.info(f"‘{reg['category'] if reg else detail['keyword']}’은(는) 업종이 아니라 **업장 이름**으로 보여요. "
                "옆의 **🏪 업장 키워드** 탭에서 이 업장에 맞는 키워드를 확인하세요.")
    else:
        if reg:
            st.caption(f"📍 인식된 지역: **{region_label(reg)}** · 업종: **{reg['category']}**")
        else:
            st.caption("📍 검색어에 행정구역 이름이 없어, 블로그 언급으로 어느 지역인지 찾아봅니다.")
        ropts = reg_opts(detail["keyword"])
        rfresh = st.session_state.get("reg_out") is not None and st.session_state.get("reg_opts") == ropts
        if not rfresh:
            run_now = st.session_state.pop("run_reg", False)
            if st.button("📍 지역 키워드 찾기", type="primary") or run_now:
                bar = st.progress(0.0, text="지역 확인·동네 키워드 수집 중… (1~3분)")
                try:
                    pre = take_job("region", ropts, "지역 키워드 찾는 중…")
                    out = cached("region", ropts, lambda: remembered(pre[0] if pre else discover_region(
                        SearchAdClient(ad_key, ad_secret, ad_cid), OpenApiClient(cid, csec, provider),
                        detail["keyword"], min(min_volume, 50), max_hoods, count_recent,
                        progress=lambda d, t: bar.progress(d / t, text=f"동네 확인·발행량 조회 중… {d}/{t}"),
                    ), lambda v: _st.rows_from_table(
                        "지역 키워드", detail["keyword"], (v or {}).get("df"),
                        region_label(v["region"]) if v and v.get("region") else None)))
                except Exception as e:
                    bar.empty()
                    st.error(f"오류: {type(e).__name__} {e}")
                    st.stop()
                bar.empty()
                st.session_state["reg_out"] = out if out is not None else {"region": None}
                st.session_state["reg_opts"] = ropts
                st.rerun()
            else:
                st.caption("같은 지역의 동네·명소 키워드와 다른 구·군 키워드를 찾아 비교합니다. (1~3분)")

        out = st.session_state.get("reg_out")
        if rfresh and out is not None and out.get("region") is None:
            st.info(f"‘{out.get('anchor', detail['keyword'])}’이(가) 어느 지역인지 판단하기 어렵습니다 "
                    "(여러 지역에 흔한 이름일 수 있어요). ‘대구 동구 맛집’처럼 지역을 넣어 검색해 보세요.")
        elif rfresh and out is not None:
            reg = out["region"]
            if reg.get("anchor"):
                st.success(f"📍 ‘{reg['anchor']}’ → **{region_label(reg)}**(으)로 인식했습니다 · 업종: **{reg['category']}**")
            rdf = out["df"]
            if rdf.empty:
                st.info("지역 키워드를 찾지 못했습니다.")
            else:
                cat = reg["category"]
                where = reg["gu"] or reg["sido"]

                hoods = rdf[rdf["구분"] == "동네·명소"]
                st.markdown(f"#### 🏘️ {where} 동네·명소 {cat} 키워드")
                if hoods.empty:
                    st.caption("연관 키워드에서 동네 이름을 찾지 못했습니다.")
                else:
                    st.caption(f"{len(hoods)}개 확인 · 추천점수 순 · 카드 위 이름 = 동네·명소, 아래 = 실제 검색 키워드 · "
                               "* 표시 = 글이 많아 발행 속도로 추정")
                    st.markdown(rec_cards(hoods.head(12).to_dict("records"), name_col="지역", rank_label="동네"),
                                unsafe_allow_html=True)

                if out.get("by_distance"):
                    st.caption(f"📏 ‘{reg.get('anchor')}’ 위치(네이버 지도)에서 {_an.NEARBY_RADIUS_M // 1000}km 안에 있는 "
                               "동네·명소만 넣었어요. 구가 달라도 가까우면 포함합니다.")
                if out.get("rejected"):
                    why = (f"{_an.NEARBY_RADIUS_M // 1000}km 넘게 떨어졌거나 위치를 못 찾아" if out.get("by_distance")
                           else "다른 지역으로 판단해")
                    st.caption(f"🚫 {why} 뺀 곳: {', '.join(out['rejected'][:20])}")
                if out.get("metrics"):
                    with st.expander("🔬 동네 판정 상세 (" + ("지도 거리" if out.get("by_distance") else "블로그 함께 언급 수") + ")"):
                        st.table(pd.DataFrame(out["metrics"]))

                comp = rdf[rdf["구분"] != "동네·명소"].copy()
                if not comp.empty:
                    st.markdown(f"#### 🗺️ {reg['sido']} 구·군별 ‘{cat}’ 비교")
                    best_row = comp.iloc[0]
                    st.caption(f"가장 추천: **{best_row['지역']}** ({best_row['키워드']}, {best_row['추천점수']}점)"
                               + ("" if best_row["구분"] == "내 지역" else " · 내 지역보다 기회가 큽니다"))
                    comp["지역 "] = comp.apply(lambda x: f"⭐ {x['지역']}" if x["구분"] == "내 지역" else x["지역"], axis=1)
                    st.bar_chart(comp.set_index("지역 ")[["월간 검색량"]], height=260, horizontal=True)
                    st.dataframe(comp[["추천점수", "경쟁도", "지역 ", "키워드"] + MONTH_COLS],
                                 use_container_width=True, hide_index=True, column_config=MONTH_CFG)

                s1, s2 = st.columns([4, 1])
                pick_kw = s1.selectbox("지역 키워드 자세히 보기", rdf["키워드"].tolist(), label_visibility="collapsed",
                                       key="reg_pick")
                if s2.button("🔎 상세 분석", use_container_width=True, key="reg_go"):
                    st.session_state["pending_query"] = pick_kw
                    st.rerun()

                cols = ["추천점수", "경쟁도", "구분", "지역", "키워드", *SPACE_COLS] + MONTH_COLS
                full = rdf[[c for c in cols if c in rdf.columns]]
                buf = io.BytesIO()
                full.to_excel(buf, index=False, sheet_name="지역키워드")
                st.download_button("⬇️ 지역 키워드 엑셀 다운로드", buf.getvalue(), f"{detail['keyword']}_지역키워드.xlsx",
                                   "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                st.caption("※ 동네·명소는 네이버 연관 키워드에서 골라낸 뒤, 블로그에서 ‘지역+동네’가 함께 언급되는 횟수로 "
                           "내 지역 것인지 확인했습니다. 경계에 걸친 곳은 섞이거나 빠질 수 있습니다.")

# ---------------------------------------------------------------- 탭5: 업장 키워드
with tab5:
    st.markdown("### 🔥 이 업종에서 내 지역 사람들이 많이 찾는 키워드")
    st.caption("업장의 업종(속눈썹·왁싱·네일 …)과 위치를 알아내서 ‘대구속눈썹연장’, ‘수성구왁싱’처럼 "
               "**지역 + 서비스** 키워드 중 검색량이 많은 것을 찾아요. 블로그 글 수는 세지 않아 빨라요 (10~20초).")
    svc_text = st.text_input("💅 서비스 (선택)", key="ind_svcs",
                             placeholder="예: 속눈썹연장, 왁싱, 젤네일 — 쉼표로 구분. 비워 두면 업종에 맞춰 자동으로 골라요")
    iopts = ind_opts(detail["keyword"], menus_of(svc_text))
    ifresh = st.session_state.get("ind_out") is not None and st.session_state.get("ind_opts") == iopts
    if not ifresh:
        run_now = st.session_state.pop("run_ind", False)
        if st.button("🔥 업종 인기 키워드 찾기", type="primary", key="ind_go") or run_now:
            try:
                pre = take_job("industry", iopts, "업종 인기 키워드 찾는 중…")
                with st.spinner("업종 인기 키워드 찾는 중…"):
                    iout = cached("industry", iopts, lambda: remembered(pre[0] if pre else _an.discover_industry(
                        SearchAdClient(ad_key, ad_secret, ad_cid), OpenApiClient(cid, csec, provider),
                        detail["keyword"], 100, list(menus_of(svc_text))),
                        lambda v: _st.rows_from_table("업종 인기 키워드", detail["keyword"], v.get("df"),
                                                      region_label(v["region"]) if v.get("region") else None)))
            except Exception as e:
                st.error(f"오류: {type(e).__name__} {e}")
                iout = None
            if iout is not None:
                st.session_state["ind_out"], st.session_state["ind_opts"] = iout, iopts
                st.session_state.pop("ind_sat", None)
                ifresh = True
    iout = st.session_state.get("ind_out")
    if ifresh and iout is not None:
        ip, ireg = iout.get("place"), iout.get("region")
        if ip:
            st.success(f"🏪 **{ip['title']}** · {ip['category'] or '업종 정보 없음'} · {ip['road_address'] or ip['address']}")
        elif iout.get("suggestions"):
            st.warning("이 이름의 업장을 정확히 찾지 못했어요. 혹시 이 중에 있나요? 이름을 그대로 검색창에 넣어 주세요: "
                       + ", ".join(f"**{x['title']}**({x.get('address', '')[:15]})" for x in iout["suggestions"]))
        if not ireg:
            st.info("업장 위치를 알 수 없어요. ‘대구 로랑뷰티’처럼 **지역 + 업장 이름**으로 검색해 주세요.")
        else:
            where = " ".join(x for x in [ireg["sido"], ireg["gu"], ireg.get("dong")] if x)
            groups = iout.get("groups") or []
            st.caption(f"📍 위치: **{where}** · 업종: " + (" · ".join(f"**{g}**" + (f"(후기 {n}개)" if n else "")
                                                               for g, n in groups) or "알 수 없음"))
            idf = iout["df"]
            if idf.empty:
                st.info("검색량 100 이상인 업종 키워드를 찾지 못했어요. 위 **💅 서비스** 칸에 하는 서비스를 직접 넣어 보세요.")
            else:
                st.caption(f"찾은 키워드 {len(idf)}개 (검색량 100 이상, 다른 시·도 이름이 붙은 것은 뺐어요)")
                top = idf.head(15)
                st.bar_chart(top.set_index("키워드")[["월간 검색량"]], height=360, horizontal=True)
                icols = ["키워드", "월간 검색량", "PC 검색량", "모바일 검색량", "분야", "지역 단위", "광고 경쟁"]
                st.dataframe(idf[[c for c in icols if c in idf.columns]], use_container_width=True, hide_index=True,
                             height=360, column_config={"월간 검색량": st.column_config.NumberColumn(format="%d")})
                for g in idf["분야"].unique():
                    one = idf[idf["분야"] == g]
                    with st.expander(f"{g} 키워드 {len(one)}개"):
                        st.dataframe(one[[c for c in icols if c in one.columns]], use_container_width=True,
                                     hide_index=True)
                buf = io.BytesIO()
                idf[[c for c in icols if c in idf.columns]].to_excel(buf, index=False, sheet_name="업종키워드")
                st.download_button("⬇️ 업종 인기 키워드 엑셀", buf.getvalue(), f"{detail['keyword']}_업종키워드.xlsx",
                                   "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                n = min(20, len(idf))
                if st.session_state.get("ind_sat") is None:
                    if st.button(f"📝 상위 {n}개 경쟁도 확인 (블로그 글 수 세기, 30초~1분)", key="ind_sat_go"):
                        bar = st.progress(0.0, text="블로그 글 수 세는 중…")
                        st.session_state["ind_sat"] = cached("ind_sat", (tuple(idf["키워드"].head(n)), n),
                                                             lambda: _an.nearby_saturation(
                            OpenApiClient(cid, csec, provider), idf, n,
                            progress=lambda d, t: bar.progress(d / t, text=f"블로그 글 수 세는 중… {d}/{t}")))
                        bar.empty()
                        st.rerun()
                else:
                    isat = st.session_state["ind_sat"]
                    st.caption("**찾는 사람은 많은데 글은 적은** 순서 · 모든 숫자는 한 달 기준")
                    st.markdown(rec_cards(isat.head(12).to_dict("records")), unsafe_allow_html=True)
        st.caption("※ 업종별 서비스 단어는 미리 정해 둔 목록(속눈썹·반영구·왁싱·네일·피부관리·마사지·헤어·운동·병원 등)에서 골라요.")
    st.divider()

    menu_text = st.text_input("🍝 판매 메뉴 (선택)", key="place_menus",
                              placeholder="예: 파스타, 스테이크, 리조또 — 쉼표로 구분. 비워 두면 후기에서 자동으로 찾아요")
    user_menus = menus_of(menu_text)
    popts = place_opts(detail["keyword"], user_menus)
    pfresh = st.session_state.get("place_out") is not None and st.session_state.get("place_opts") == popts
    if not pfresh:
        run_now = st.session_state.pop("run_place", False)
        if st.button("🏪 업장 키워드 찾기", type="primary") or run_now:
            bar = st.progress(0.0, text="업장 정보·블로그 글 확인 중… (1~3분)")
            try:
                pre = take_job("place", popts, "업장 키워드 찾는 중…")
                pout = cached("place", popts, lambda: remembered(pre[0] if pre else discover_place(
                    SearchAdClient(ad_key, ad_secret, ad_cid), OpenApiClient(cid, csec, provider),
                    detail["keyword"], min(min_volume, 30), max_keywords, count_recent,
                    progress=lambda d, t: bar.progress(d / t, text=f"주변 명소 확인·발행량 조회 중… {d}/{t}"),
                    menus=list(user_menus),
                ), lambda v: _st.rows_from_table(
                    "업장 키워드", detail["keyword"], v.get("df"),
                    region_label(v["region"]) if v.get("region") else None)))
            except Exception as e:
                bar.empty()
                st.error(f"오류: {type(e).__name__} {e}")
                st.stop()
            bar.empty()
            st.session_state["place_out"], st.session_state["place_opts"] = pout, popts
            st.rerun()
        else:
            st.caption("검색창에 **업장 이름**(예: ‘스미스씨네농장’ 또는 ‘부산 해운대 스미스씨네농장’)을 넣으면, 그 업장의 업종·위치와 "
                       "블로그 후기에 자주 나오는 메뉴·분위기를 찾아 블로그·플레이스 글에 쓰기 좋은 키워드를 추천합니다.")

    pout = st.session_state.get("place_out")
    if pfresh and pout is not None:
        place, preg = pout.get("place"), pout.get("region")
        if place:
            st.success(f"🏪 **{place['title']}** · {place['category'] or '업종 정보 없음'} · "
                       f"{place['road_address'] or place['address']}")
        elif pout.get("local_error"):
            st.warning("네이버 **지역 검색** API를 쓸 수 없어 업종·주소는 건너뛰고 블로그 글만으로 찾았습니다. "
                       "네이버 클라우드 API HUB의 Application에 ‘검색 > 지역’을 추가하면 더 정확해집니다.")
        else:
            st.info(f"네이버 지역 검색에서 ‘{pout['name']}’ 업장을 찾지 못해 블로그 글만으로 찾았습니다. "
                    "업장 이름을 네이버 지도에 나오는 그대로 적어 보세요.")
        if preg:
            where = " ".join(x for x in [preg["sido"], preg["gu"], preg.get("dong")] if x)
            st.caption(f"📍 위치: **{where}**")
        else:
            st.caption("📍 위치를 알 수 없어 지역 키워드는 만들지 못했습니다. ‘부산 해운대 업장이름’처럼 지역을 함께 넣어 주세요.")

        if pout.get("topics"):
            st.markdown("#### 📝 후기에 자주 나오는 특징")
            st.caption(f"‘{pout['name']}’이(가) 나오는 블로그 글 {pout['docs']}개에서 함께 자주 쓰인 단어 (글 수)")
            chips = "".join(f'<span class="kf-chip">{escape(w)}<b>{c}</b></span>' for w, c in pout["topics"])
            st.markdown(f'<div class="kf-chips">{chips}</div>', unsafe_allow_html=True)

        similar = pout.get("similar") or []
        if similar:
            st.markdown("#### 🏬 같은 지역 비슷한 업장")
            st.caption("네이버 지역 검색으로 찾은 같은 구·비슷한 업종 가게예요. 이 가게들 후기에 공통으로 나오는 특징도 키워드에 넣었어요.")
            st.dataframe(pd.DataFrame([{"업장": s["title"], "업종": s["category"], "주소": s["address"],
                                        "후기에 자주 나오는 단어": ", ".join(s.get("topics", [])[:6])} for s in similar]),
                         use_container_width=True, hide_index=True)
            if pout.get("similar_topics"):
                chips = "".join(f'<span class="kf-chip">{escape(w)}<b>{c}곳</b></span>'
                                for w, c in pout["similar_topics"])
                st.caption("비슷한 업장 후기에 공통으로 나오는 특징 (내 업장 후기에는 적었던 단어 · 나온 업장 수)")
                st.markdown(f'<div class="kf-chips">{chips}</div>', unsafe_allow_html=True)

        nearby = pout.get("nearby") or []
        by_distance = any(x.get("거리(m)") is not None for x in nearby)
        if nearby:
            st.markdown("#### 🗺️ 업장 근처 명소·장소")
            if by_distance:
                st.caption(f"후기에 함께 언급된 장소와 ‘지역 + 업종·메뉴’ 연관 키워드에 나온 장소 중, 네이버 지도에서 "
                           f"**업장으로부터 {_an.NEARBY_RADIUS_M // 1000}km 안**에 있는 곳이에요 (가까운 순). "
                           "근처에 있는 사람들이 많이 찾는 ‘명소 + 맛집·메뉴’ 키워드를 함께 조회했어요.")
            else:
                st.caption("업장 위치(좌표)를 알 수 없어, 블로그에 같은 구와 함께 언급되는지로 확인한 곳이에요.")
            ndf = pd.DataFrame(nearby)
            ndf["거리"] = ndf["거리(m)"].map(lambda d: "-" if d is None or pd.isna(d) else
                                          (f"{int(d)}m" if d < 1000 else f"{d / 1000:.1f}km"))
            st.dataframe(ndf[["동네·명소", "거리", "대표 키워드", "월간 검색량", "근거"]].rename(
                columns={"동네·명소": "명소·장소", "월간 검색량": "대표 키워드 검색량"}),
                use_container_width=True, hide_index=True,
                column_config={"대표 키워드 검색량": st.column_config.NumberColumn(format="%d")})
        if pout.get("nearby_rejected"):
            why = f"업장에서 {_an.NEARBY_RADIUS_M // 1000}km 넘게 떨어졌거나 위치를 못 찾아" if by_distance or not nearby \
                else "다른 구로 판단해"
            st.caption(f"🚫 {why} 뺀 곳: {', '.join(pout['nearby_rejected'][:15])}")

        pdf = pout["df"]
        if pdf.empty:
            st.info("검색량이 있는 관련 키워드를 찾지 못했습니다. 왼쪽 ‘최소 월간 검색량’을 낮춰 보세요.")
        else:
            menus_found = pout.get("menus") or []
            if not menus_found:
                st.info("후기에서 판매 메뉴를 찾지 못했어요. 위 **🍝 판매 메뉴** 칸에 ‘파스타, 스테이크’처럼 직접 넣고 다시 찾아 주세요.")
            elif "메뉴" in pdf.columns:
                src = pout.get("menu_source", {})
                st.markdown("#### 🍝 메뉴별로 주변에서 많이 찾는 키워드")
                st.caption("판매 메뉴: " + " · ".join(f"**{m}**({src.get(m, '')})" for m in menus_found)
                           + " — 메뉴 × 구·동네·주변 명소 키워드와 네이버 연관 키워드 중 검색량이 있는 것")
                mdf = pdf[pdf["메뉴"] != ""]
                if mdf.empty:
                    st.caption("메뉴가 들어간 키워드 중 검색량이 최소 기준 이상인 것이 없어요.")
                else:
                    st.markdown(rec_cards(mdf.head(12).to_dict("records")), unsafe_allow_html=True)
                    for m in menus_found:
                        one = mdf[mdf["메뉴"] == m].sort_values("월간 검색량", ascending=False)
                        if one.empty:
                            continue
                        with st.expander(f"🍽️ {m} 키워드 {len(one)}개 (검색량 순)"):
                            st.dataframe(one[["추천점수", "경쟁도", "구분", "키워드"] + MONTH_COLS],
                                         use_container_width=True, hide_index=True, column_config=MONTH_CFG)
            gen = pdf[pdf["구분"] != "업장 이름"]
            if not gen.empty:
                st.markdown("#### 🏆 이 업장 글에 쓰기 좋은 키워드 TOP 12 (전체)")
                st.caption("메뉴·지역·업종·특징 키워드를 모두 합쳐 **찾는 사람은 많은데 글은 적은** 순서 · 모든 숫자는 한 달 기준 · "
                           "* 표시 = 글이 많아 발행 속도로 추정")
                st.markdown(rec_cards(gen.head(12).to_dict("records")), unsafe_allow_html=True)
            brand = pdf[pdf["구분"] == "업장 이름"].sort_values("월간 검색량", ascending=False)
            if not brand.empty:
                st.markdown("#### 🔎 업장 이름으로 검색하는 키워드")
                st.caption("이미 업장을 아는 손님이 찾는 키워드예요. 제목이나 본문에 함께 넣어 두면 좋아요.")
                st.dataframe(brand[["키워드"] + MONTH_COLS], use_container_width=True, hide_index=True,
                             column_config=MONTH_CFG)

            s1, s2 = st.columns([4, 1])
            pick_kw = s1.selectbox("업장 키워드 자세히 보기", pdf["키워드"].tolist(), label_visibility="collapsed",
                                   key="place_pick")
            if s2.button("🔎 상세 분석", use_container_width=True, key="place_go"):
                st.session_state["pending_query"] = pick_kw
                st.rerun()

            st.markdown("#### 전체 후보")
            cols = ["추천점수", "경쟁도", "구분", "메뉴", "키워드", *SPACE_COLS] + MONTH_COLS + ["광고 경쟁"]
            full = pdf[[c for c in cols if c in pdf.columns]]
            st.dataframe(full, use_container_width=True, hide_index=True, height=480, column_config=MONTH_CFG)
            buf = io.BytesIO()
            full.to_excel(buf, index=False, sheet_name="업장키워드")
            st.download_button("⬇️ 업장 키워드 엑셀 다운로드", buf.getvalue(), f"{detail['keyword']}_업장키워드.xlsx",
                               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            with st.expander("ℹ️ 어떻게 찾나요?"):
                st.markdown(
                    "1. **네이버 지역 검색**으로 업장의 업종(예: 양식)과 주소(구·동네)를 확인합니다.\n"
                    "2. 업장 이름이 들어간 **블로그 글 최대 100개**에서 함께 자주 나오는 메뉴·분위기 단어(브런치, 오션뷰 …)를 셉니다.\n"
                    "3. **같은 구의 비슷한 업장**을 찾아, 그 가게들 후기에 공통으로 나오는 특징 단어를 더합니다.\n"
                    "4. **업장 근처 명소**: 후기에 함께 언급된 장소(‘센텀시티 근처’, ‘동백역’)와 ‘지역 + 업종·메뉴’ 연관 키워드에 "
                    "나온 장소의 위치를 네이버 지도에서 찾아, **업장에서 3km 안**에 있는 곳만 남깁니다. 그 명소로 ‘센텀시티맛집’, "
                    "‘벡스코근처맛집’, ‘동백역파스타’처럼 근처 사람들이 검색하는 키워드를 만듭니다.\n"
                    "5. **지역·동네·주변 명소 × 업종·특징**과 **업장 이름 키워드**(업장명 메뉴·주차 …)의 "
                    "검색량을 조회하고, 관련 있는 연관 키워드도 함께 모읍니다.\n"
                    "6. 최근 30일 발행량으로 포화지수를 계산해 **추천점수** 순으로 보여줍니다.\n"
                    "- **메뉴**: 직접 넣은 메뉴와 후기에 자주 나온 메뉴로 ‘해운대파스타’, ‘달맞이길스테이크’처럼 "
                    "메뉴 × 구·동네·주변 명소 키워드를 만들고, 그 연관 키워드 중 내 지역이 들어간 것도 모읍니다.\n"
                    "- 구분: 지역+메뉴 · 동네+메뉴 · 주변 명소+메뉴 · 메뉴 연관 · 지역+업종 · 지역+특징 · "
                    "지역+비슷한 업장 특징 · 동네+업종/특징 · 주변 명소 · 연관 키워드 · 업장 이름"
                )

# ---------------------------------------------------------------- 탭7: 제목 추천
with tab7:
    st.markdown(f"#### ✍️ ‘{detail['keyword']}’ 블로그 제목 추천")
    st.caption("메인 키워드를 맨 앞에 두고 서브 키워드를 넣되, **지금 상위에 보이는 블로그 제목 100개와 덜 겹치게** 만들어요. "
               "유사율이 0%에 가까울수록 다른 블로그와 다른 제목이에요.")
    with st.form("title_form", border=False):
        t1, t2 = st.columns(2)
        sub_text = t1.text_input("서브 키워드 (선택)", placeholder="예: 대구맛집, 강남맛집, 비우면 연관 키워드에서 골라요")
        extra_text = t2.text_input("넣고 싶은 말 (선택)", placeholder="예: 업장 이름, 메뉴, 모임하기 좋은 곳")
        my_title = st.text_input("내가 생각한 제목 유사율 확인 (선택)", placeholder="예: 대구맛집 동성로맛집 모임 하기 좋은곳")
        tgo = st.form_submit_button("✍️ 제목 추천받기", type="primary")
    topts = (detail["keyword"], menus_of(sub_text), menus_of(extra_text), _an.TITLE_VERSION)
    if tgo:
        with st.spinner("상위 노출 제목을 모으고 제목을 만드는 중… (5~10초)"):
            try:
                st.session_state["title_out"] = cached("titles", topts, lambda: remembered(_an.recommend_titles(
                    SearchAdClient(ad_key, ad_secret, ad_cid), OpenApiClient(cid, csec, provider),
                    detail["keyword"], list(menus_of(sub_text)), list(menus_of(extra_text))), _st.rows_from_titles))
                st.session_state["my_title"] = my_title.strip()
            except Exception as e:
                st.error(f"오류: {type(e).__name__} {e}")
    tout = st.session_state.get("title_out")
    if tout and tout.get("keyword") == detail["keyword"]:
        comps = tout["competitors"]
        mine = st.session_state.get("my_title")
        if mine:
            sim, who = _an.title_score(mine, comps)
            lv = "🟢 낮음" if sim < 30 else "🟡 보통" if sim < 60 else "🔴 높음"
            st.info(f"내 제목 **{mine}** → 유사율 **{sim}%** ({lv})" + (f" · 가장 비슷한 제목: {who}" if who else ""))
        tdf = tout["titles"]
        if tdf.empty:
            st.info("만들 수 있는 제목이 없어요. 서브 키워드나 넣고 싶은 말을 적어 주세요.")
        else:
            st.markdown("##### 🏆 추천 제목 (유사율 낮은 순)")
            st.caption("서브 키워드가 들어간 제목을 먼저 보여 줘요. 표의 제목을 두 번 누르면 복사할 수 있어요.")
            st.dataframe(tdf, use_container_width=True, hide_index=True,
                         column_config={"유사율(%)": st.column_config.ProgressColumn(
                             format="%.1f%%", min_value=0, max_value=100)})
        if tout.get("subs"):
            st.caption("쓴 서브 키워드: " + " · ".join(tout["subs"]))
        if tout.get("crowded"):
            chips = "".join(f'<span class="kf-chip">{escape(w)}<b>{c}</b></span>' for w, c in tout["crowded"])
            st.markdown("##### 🚫 다른 블로그 제목에 많이 쓰인 말 (피하면 유사율이 내려가요)")
            st.markdown(f'<div class="kf-chips">{chips}</div>', unsafe_allow_html=True)
        with st.expander(f"지금 상위에 보이는 블로그 제목 {len(comps)}개"):
            st.dataframe(pd.DataFrame({"제목": comps}), use_container_width=True, hide_index=True)
        st.caption("※ 유사율은 띄어쓰기·기호를 빼고 글자 2개씩 겹치는 정도로 계산한 **추정값**이에요. "
                   "데이터랩툴즈와 숫자가 똑같지는 않지만, 낮을수록 다른 제목과 덜 겹친다는 점은 같아요.")

# ---------------------------------------------------------------- 탭8: 상위 글 분석
with tab8:
    st.markdown(f"#### 📰 ‘{detail['keyword']}’ 상위 블로그 글 분석")
    st.caption("지금 상위에 보이는 블로그 글을 직접 열어 **제목과 본문이 어떻게 쓰였는지** 숫자로 비교해요. "
               "네이버는 순위 기준을 공개하지 않아서, ‘왜 1위인가’를 확정하지는 못하고 **상위 글들의 공통점**을 보여 줘요.")
    c1, c2 = st.columns([1, 3])
    top_n = c1.selectbox("분석할 글 수", [5, 10, 15, 20], index=1)
    if c2.button("📰 상위 글 분석하기", type="primary"):
        with st.spinner("상위 글을 열어 읽는 중… (10~30초)"):
            try:
                st.session_state["top_out"] = cached("top", (detail["keyword"], top_n, _an.TOP_VERSION),
                                                     lambda: remembered(_an.analyze_top_posts(
                                                         OpenApiClient(cid, csec, provider), detail["keyword"], top_n),
                                                         _st.rows_from_top))
            except Exception as e:
                st.error(f"오류: {type(e).__name__} {e}")
    tp = st.session_state.get("top_out")
    if tp and tp.get("keyword") == detail["keyword"]:
        tdf, sm = tp["df"], tp["summary"]
        if tdf.empty:
            st.info("상위 글을 가져오지 못했어요.")
        else:
            m = st.columns(4)
            m[0].metric("제목 맨 앞에 키워드", f"{sm['제목 맨 앞 키워드']}/{sm['글 수']}개")
            m[1].metric("본문 글자 수 (중간값)", f"{sm['본문 글자 수(중간값)']:,}자" if "본문 글자 수(중간값)" in sm else "-")
            m[2].metric("사진 (중간값)", f"{sm['사진 수(중간값)']}장" if "사진 수(중간값)" in sm else "-")
            m[3].metric("지도 넣은 글", f"{sm['지도 넣은 글']}/{sm['본문 읽은 글']}개" if "지도 넣은 글" in sm else "-")
            st.markdown("##### 🔍 상위 글들의 공통점")
            for r in tp["reasons"]:
                st.markdown(f"- {r}")
            st.markdown("##### ✅ 내 글을 쓸 때 기준")
            for g in tp["guide"]:
                st.markdown(f"- {g}")
            if tp.get("title_words"):
                chips = "".join(f'<span class="kf-chip">{escape(w)}<b>{c}</b></span>' for w, c in tp["title_words"])
                st.markdown("##### 🏷️ 상위 글 제목에 함께 쓴 말 (글 수)")
                st.markdown(f'<div class="kf-chips">{chips}</div>', unsafe_allow_html=True)
            st.markdown("##### 📋 글별 자세히")
            cols = [c for c in ["순위", "제목", "블로그", "작성일", "제목 글자 수", "제목 키워드 위치", "본문 글자 수", "사진 수",
                                "본문 키워드 수", "첫 부분에 키워드", "소제목 수", "지도", "동영상", "링크", "본문"]
                    if c in tdf.columns]
            st.dataframe(tdf[cols], use_container_width=True, hide_index=True,
                         column_config={"링크": st.column_config.LinkColumn("링크", display_text="글 열기")})
            if sm.get("본문 읽은 글", 0) < len(tdf):
                st.caption(f"※ {len(tdf) - sm.get('본문 읽은 글', 0)}개 글은 본문을 열지 못해(네이버 블로그가 아니거나 비공개) 제목만 분석했어요.")
            st.caption("※ 순서는 네이버 검색 API의 ‘정확도순’이에요. 네이버 검색 화면(인기글·스마트블록)과 조금 다를 수 있어요. "
                       "블로그 지수·방문자 수·체류 시간처럼 네이버가 공개하지 않는 값은 볼 수 없어요.")

# ---------------------------------------------------------------- 탭3: 트렌드
with tab3:
    if detail["trend_error"]:
        st.warning("검색어 트렌드를 불러오지 못했습니다. 네이버 클라우드 API HUB의 Application에 "
                   f"‘검색어 트렌드’ API가 추가되어 있는지 확인하세요.\n\n{detail['trend_error']}")
    else:
        vol = row["월간 검색량"]
        tr = pd.DataFrame(detail["trend"])
        if not tr.empty:
            # 상대값(최대 100)을 최근 달 = 최근 30일 검색량 기준으로 환산
            # 이번 달은 진행 중이라 값이 작으므로, 직전 완료 월을 최근 30일 검색량에 맞춘다
            ref = tr["ratio"].iloc[-2] if len(tr) >= 2 else tr["ratio"].iloc[-1]
            last = ref or tr["ratio"].max()
            tr["추정 검색량"] = (tr["ratio"] / last * vol).round()
            tr["월"] = tr["period"].str[:7]
            st.subheader("월별 검색량 추이 (최근 12개월)")
            st.bar_chart(tr.set_index("월")["추정 검색량"], height=320)
        mo = detail["month"]
        if mo.get("ok"):
            st.subheader("일별 검색량 추이 (최근 60일)")
            st.line_chart(pd.DataFrame(mo["daily"]).set_index("날짜"), height=300)
        st.caption("데이터랩 상대값을 검색광고 API 검색량에 맞춰 환산한 추정치입니다. "
                   "이번 달은 진행 중이라 월별 막대가 작게 보일 수 있습니다.")
