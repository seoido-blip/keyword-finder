# CLAUDE.md — 네이버 키워드분석 프로그램 개발 안내

사용자는 한국어로 소통하는 비개발자 마케터다. **설명과 화면 문구는 쉬운 한국어로 쓴다.** 수정하면 반드시 `python tests/test_all.py`를 돌린다.

## 구조
- `app.py` — Streamlit 화면. 탭 6개(기본 정보 / 🏆 황금 키워드 추천 / 🔁 비슷한 키워드 / 📍 지역 키워드 / 🏪 업장 키워드 / 트렌드 분석)
- `analyzer.py` — 분석 로직 (화면과 분리, `cli.py`와 함께 씀)
  - `enrich_with_documents`: 월 발행량·포화지수·경쟁도
  - `keyword_detail`: 기본 정보 + 이번 달 예상 검색량
  - `discover`: 황금 키워드
  - `discover_region`: 지역 키워드
  - `discover_similar`: 비슷한 키워드 ('단체복 제작' → 단체티 제작·반티 제작, '맥 립스틱' → 맥 화장품)
  - `discover_place`: 업장 키워드 ('부산 해운대 스미스씨네농장' → 업종·동네·후기 특징으로 키워드 추천)
- `naver_api.py` — `SearchAdClient`(검색광고 keywordstool, HMAC 서명) / `OpenApiClient`(블로그·카페 검색, 검색어 트렌드)
- `region.py` — 시·도 → 시·군·구 표(2026 기준, 대구 군위군·인천 제물포/영종/검단구 포함), `parse_region`, `extract_neighborhoods`
- `config.py` — `.env` 읽기/쓰기 (로컬 전용). `save_env`는 `SUPABASE_*`처럼 화면에서 안 다루는 줄을 지우지 않는다.
- `storage.py` — 새로 조회한 결과를 Supabase `kw_results` 표에 쌓는다 (`SUPABASE_URL`/`SUPABASE_KEY`가 있을 때만)
  - 프로젝트: `seoido-blip's Project` (ziltjzkrmltmckeqkohy). 다른 앱 표와 같이 쓰므로 이 앱 표는 `kw_` 로 시작한다.
  - 공개 키(anon)에는 INSERT만 허용. SELECT·수정·삭제는 막혀 있다.
  - `app.py`의 `remembered()`가 `cached()` 안에서 불려서, 6시간 캐시에서 꺼낼 때는 다시 쌓지 않는다.

## 외부 API와 제약 (중요)
- **검색광고 API** `https://api.searchad.naver.com/keywordstool`
  - 힌트는 최대 5개이고 **공백을 허용하지 않는다** (붙여서 보냄).
  - 검색량이 10 미만이면 `"< 10"`이 오는데, 5로 처리한다.
- **NAVER API HUB** (`provider="apihub"`, 기본값)
  - 주소: `https://naverapihub.apigw.ntruss.com` — `/search/v1/blog`, `/search/v1/cafearticle`, `/search-trend/v1/search`
  - 인증 헤더: `X-NCP-APIGW-API-KEY-ID` / `X-NCP-APIGW-API-KEY`
  - 2026-07-31부터 개발자센터의 검색 API 신규 발급이 중단됐다. 기존 키(`provider="developers"`, openapi.naver.com)는 2027-06-30까지 동작한다.
- 블로그 검색 한도:
  - `start`는 최대 1,000 → 날짜순으로 최대 1,000건까지만 볼 수 있다.
  - 하루 25,000회.
  - 429나 5xx 응답은 `_search`에서 최대 4번 다시 시도한다.
- **속도** (2026-12 개선):
  - `naver_api`의 `_CACHE`(검색 API, 4,000개)·`_KW_CACHE`(검색광고, 400개)에 조회 결과를 **6시간** 저장한다 → 탭끼리 같은 키워드를 다시 부르지 않는다. `globals()`에서 이어받아 `importlib.reload` 뒤에도 남는다. 날짜순 결과는 `postdate`만, 나머지는 `_KEEP` 칸만 남겨 메모리를 줄인다. 테스트는 `USE_CACHE = False`.
  - 검색 API 동시 요청은 `_HTTP_SLOTS`(10개)로 제한한다. 발행량 조회 작업자 8개, `_lookup`은 5개 묶음을 3개씩 동시에.
  - **검색 한 번에 탭 분석을 동시에 시작**: `app.py`의 `start_jobs`가 검색 버튼을 누르면 황금·연관·지역·업장 분석을 `_executor`(12개)에 바로 넣고, 각 탭은 `take_job`으로 결과를 받는다(진행 막대 대신 스피너). 예전에는 탭 하나가 끝나야 다음 탭을 시작했다. `keyword_detail`도 검색량·블로그·카페·최근 글·트렌드 2개를 동시에 조회한다.
  - `blog_recent_count`: 첫 쪽이 모두 30일 안이면 다음 쪽을 3개씩 동시에 받는다. 결과는 예전 한 쪽씩 세는 방식과 같다(`test_recent_count_same_as_before`).
- 카페 검색 결과에는 **작성일이 없다** → 월 카페 발행량은 블로그 비율로 추정하고, 그 비율은 최대 20%로 제한한다.

## 핵심 계산 규칙 (실데이터로 맞춘 값 — 바꿀 때 주의)
- 월 블로그 발행:
  - 날짜순으로 30일 안의 글을 센다.
  - 1,000건이 넘으면 `count × 30 / 경과일(소수)`로 추정한다.
  - 결과가 누적 문서 수를 넘지 않게 자른다.
- 포화지수 = 월 발행 ÷ 월 검색 × 100.
  - `sat_level`: 10/30/50/70% 기준으로 매우 낮음~매우 높음.
  - 팔공산갓바위로 검증했다 (블랙키위와 일치).
- 추천점수 = `50·min(1, log10(검색량)/5) + 50/(1 + 포화/30)`.
- 조회에 실패한 키워드(`오류` 칸이 있음)는 추천에서 **빼야 한다.** 빼지 않으면 0으로 잡혀 1위가 되는 버그가 있었다.
- **동네 판정** (`verify_neighborhoods`, 대구 동구 실측으로 맞춤):
  - ① '시도 X' ÷ 'X' ≥ 20%. 키워드에 시도명이 붙어 있으면 8%, 시도만 입력했으면 30%.
  - ② 구까지 입력했다면: '시도 내구 X'가 다른 구 중 최다 대비 90% 이상이고, 'X' 전체의 5% 이상.
  - 마산, 진해, 왜관, 언양, 조치원, 동성로(중구) 같은 오판을 이 기준으로 걸렀다.
- **명소 지역 추정** (`infer_region`):
  - 17개 시·도 중 '시도 X'가 가장 많고, 단독 대비 15% 이상이며, 2위의 1.3배 이상이어야 채택한다.
  - 구도 같은 방식으로 정한다 (예: 팔공산 → 대구 동구).
- **비슷한 표현**: `CATEGORY_SYNONYMS`, `LOCATION_MODIFIERS`, `SUFFIX_MODIFIERS`. 업종을 추가할 때는 여기를 고친다.
- **업장 키워드** (`discover_place`):
  - `looks_like_place`: 지역 뒤 글자에서 업종·특징 단어(`TOPIC_VOCAB`)를 지우고 2자 이상 남으면 업장 이름으로 본다. 이때는 지역 키워드 대신 업장 키워드를 자동 실행한다.
  - 네이버 **지역 검색**(`local_search`, API HUB `/search/v1/local`, 정렬은 `random`)으로 업종·주소·동네를 얻는다. API가 없거나 실패해도 블로그만으로 계속한다.
  - 업장 이름이 실제로 들어간 블로그 글(정확도순 100개)에서 `TOPIC_VOCAB` 단어를 글 10개 중 1개 이상 나온 것만 특징으로 쓴다.
  - **판매 메뉴**: 화면의 '판매 메뉴' 칸(직접 입력, 우선) + 후기 특징 중 `MENU_VOCAB` 단어, 최대 8개. 메뉴마다 구 형태(`keyword_forms`)·`메뉴+맛집`·동네·주변 명소 키워드를 만들고, '해운대파스타맛집' 같은 메뉴 연관 키워드 중 내 지역·주변 명소 이름이 있는 것을 '메뉴 연관'으로 넣는다. 메뉴 키워드는 발행량 조회 30자리를 따로 챙긴다. 결과 표의 `메뉴` 칸에 어느 메뉴인지 적는다.
  - **6시간 저장 결과**: `PLACE_VERSION`을 캐시 키에 넣는다. 업장 키워드 계산을 바꾸면 이 숫자를 올려야 사이트에 바로 반영된다 (안 올리면 같은 검색어는 예전 결과가 나온다).
  - **비슷한 업장** (`find_similar_places`): '구 + 세부업종/특징/대표업종'으로 지역 검색(최대 3번+동네 1번)해 **같은 구** 업장만 최대 6곳. 각 업장 후기 특징 중 메뉴가 아닌 단어 가운데 2곳 이상(3곳 미만이면 1곳)에 나오고 내 업장 특징에 없는 단어를 최대 6개 더한다 → 구분 '지역+비슷한 업장 특징'.
  - **업장 근처 명소** (좌표 기준): 지역 검색의 `mapx/mapy`(경도·위도×10⁷)로 업장 좌표를 얻는다. 후보는 ① 후기 글에서 `mentioned_places`('센텀시티 근처', '동백역', 'X 맛집' 등, 글 2개 이상) ② '지역+대표업종'·'지역+메뉴' 연관 키워드의 `extract_neighborhoods`(검색량 ≥ 최소). 최대 20개를 `locate_place`로 지도 위치를 찾아 `NEARBY_RADIUS_M`(3km) 안만 남긴다(가까운 순 10곳, 구가 달라도 됨). 명소마다 `명소+업종`·`명소근처+업종`·`명소주변+업종`·`명소+메뉴`·`명소+특징` 키워드를 만든다. 좌표가 없으면(API 없음·옛 좌표계) 예전처럼 `verify_neighborhoods`로 같은 구인지 확인한다. 내 구 이름('해운대')·동네·업장명·특징어는 뺀다.
  - **업장 이름만 입력**('스미스씨네농장'): `is_place_name`이 지역 검색 결과에 같은 이름이 있으면 업장으로 보고 업장 키워드를 자동 실행한다.
  - 후보 = 지역 형태(`keyword_forms`) × (업종어 + 특징어 + 비슷한 업장 특징어) + 동네×단어 + 주변 명소×특징 + 업장명(+메뉴·주차…). 연관 키워드는 내 지역·주변 명소 이름과 업종·특징 단어가 함께 있을 때만 넣는다.
  - '우동'처럼 메뉴 이름과 같은 동네(`GENERIC`)는 뺀다. 업장 이름 키워드는 검색량 10 이상, 나머지는 최소 검색량(최대 30) 이상.
  - **실제 키로는 아직 확인하지 못했다.** 실데이터로 맞춘 기준이 아니다.

- **연관 키워드** (`discover_similar`, 화면 탭 이름 '🔁 연관 키워드'):
  - 황금 키워드의 '주제어 포함' 필터로는 글자가 다른 연관 키워드(보다스테이→광안리숙소, 단체복→반티)가 빠져서 따로 만들었다.
  - 후보 = 검색어 연관 키워드 + 검색량 상위 5개의 연관 키워드(검색량 ≥ 최소). 같은 틀·연관 반복·검색량 순으로 최대 `SIMILAR_POOL`(150)개 확인.
  - 근거: ① **함께 언급** = `blog_total('검색어 후보') ÷ blog_total('검색어')` ≥ `SIMILAR_MIN_CO`(3%) ② 앞말·뒷말이 같음 ③ 두 단계 연관에 모두 나옴. ① 또는 ②+③이면 남긴다.
  - v1(블로그 상위 50개 글 주소 겹침 6%)은 너무 엄격해 보다스테이에서 1,201개 중 2개만 나왔다 → v2로 바꿈.
  - 발행량은 검색량 많은 순 `max_check`개만 조회하고, 결과는 **추천점수 순**(검색량↑·발행량↓). 6시간 저장 결과 구분은 `SIMILAR_VERSION`.
  - **실제 키로는 아직 확인하지 못했다.** 3% 기준은 정한 값이다.

## Streamlit 주의점 (실제로 겪은 문제)
- **진행 막대는 메인 스레드에서만 갱신한다.** ThreadPoolExecutor 안에서 `bar.progress`를 부르면 빈 메시지 예외가 난다.
- **브라우저 자동 번역**(엣지/크롬)이 화면을 바꾸면 `NotFoundError: removeChild`가 난다. `app.py` 맨 위의 `<html lang="ko" translate="no">` 주입 코드를 지우지 말 것.
- `app.py`는 실행할 때마다 `importlib.reload`로 하위 모듈을 다시 읽는다. 파일을 고친 뒤 F5만 누르면 반영된다.
- 배포 모드:
  - Secrets에 키가 있으면 `DEPLOYED`가 된다 → 비밀번호(`APP_PASSWORD`) 화면이 나오고, 키 입력 칸은 숨긴다.
  - Secrets의 `ENV = """…"""`에 .env 내용을 통째로 넣어도 읽는다.
  - **클라우드인데 키가 없으면 키 입력 칸을 보여 주지 말고 멈춘다.** 방문자가 서버의 .env를 덮어쓸 수 있기 때문.
- `cached()`(st.cache_resource 위의 dict)는 같은 키워드 결과를 6시간 동안 모든 사용자가 함께 쓴다 → API 한도 절약.

## 배포
- GitHub: `seoido-blip/keyword-finder` (public, main 브랜치)
  - 푸시하면 Streamlit Community Cloud(https://naver-keyword-finder.streamlit.app)가 1~2분 안에 자동 반영한다.
- 키와 비밀번호는 Streamlit 앱 **Settings → Secrets**에만 둔다. 저장소에 `.env`를 올리지 않는다 (`.gitignore`).
- Python 3.12, `requirements.txt` (streamlit≥1.37 — `bar_chart(horizontal=True)` 때문).

## Windows 실행
- `실행.bat`: `python -m pip`, `python -m streamlit`을 쓴다.
  - Scripts 폴더가 PATH에 없을 수 있어서다.
- 첫 실행 때 Streamlit이 이메일을 묻지 않도록 `%USERPROFILE%\.streamlit\credentials.toml`을 미리 만든다.
- bat 파일은 CRLF로 쓰고, 리디렉션은 `>nul`로 쓴다.
