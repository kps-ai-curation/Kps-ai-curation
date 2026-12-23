# -*- coding: utf-8 -*-
"""KPS 해외 발전사업정보 AI 큐레이션 — 자동 크롤러 공용 유틸 (Python 표준 라이브러리만 사용).

fetch_ocis_mdb.py / fetch_ebrd_ecepp.py / run_crawlers.py 가 함께 쓰는 기능만 둔다.
  - 식별형 User-Agent, DATA_DIR/inbox 경로
  - 영문 국가명 → 한국어·권역 매핑 (미매핑 시 원문 유지)
  - 기존 수집분(TENDERS·tenders_extra·이전 inbox)과의 ID·URL·제목 중복 키
  - 4대 기준 세부 점수(발전원·역무·참가자격) 초안 추정과 공통 필드 채우기
"""
import datetime
import json
import os
import re
import unicodedata
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))


def data_dir():
    """DATA_DIR 환경변수 또는 mini-apps/kps-ai-curation/data."""
    return os.environ.get("DATA_DIR") or os.path.join(HERE, "data")


def inbox_dir():
    return os.path.join(data_dir(), "inbox")


# 식별 가능한 User-Agent (봇 차단 최소화·문의처 표기)
USER_AGENT = (
    "KPS-Curation-Bot/1.0 (KEPCO KPS Overseas Business Development; "
    "kps-ai-curation.github.io/Kps-ai-curation)"
)

# 제외 국가 기본값 (data.DEFAULT_SETTINGS.excludeCountries 와 동일; settings.json/kv 가 있으면 우선)
DEFAULT_EXCLUDE_COUNTRIES = ("시리아", "이라크")

# ---------------------------------------------------------------------------
# 영문 국가명 → (한국어, 권역)
# ---------------------------------------------------------------------------
COUNTRIES = {
    # 중동
    "Jordan": ("요르단", "중동"), "Iraq": ("이라크", "중동"), "Syria": ("시리아", "중동"),
    "Lebanon": ("레바논", "중동"), "Saudi Arabia": ("사우디아라비아", "중동"),
    "United Arab Emirates": ("아랍에미리트", "중동"), "Oman": ("오만", "중동"),
    "Qatar": ("카타르", "중동"), "Kuwait": ("쿠웨이트", "중동"), "Bahrain": ("바레인", "중동"),
    "Yemen": ("예멘", "중동"), "Iran": ("이란", "중동"), "Israel": ("이스라엘", "중동"),
    "Türkiye": ("튀르키예", "중동"), "Turkey": ("튀르키예", "중동"), "Turkiye": ("튀르키예", "중동"),
    "Palestine": ("팔레스타인", "중동"), "West Bank and Gaza": ("팔레스타인", "중동"),
    # 남아시아
    "India": ("인도", "아시아"), "Pakistan": ("파키스탄", "아시아"), "Bangladesh": ("방글라데시", "아시아"),
    "Sri Lanka": ("스리랑카", "아시아"), "Nepal": ("네팔", "아시아"), "Bhutan": ("부탄", "아시아"),
    "Maldives": ("몰디브", "아시아"), "Afghanistan": ("아프가니스탄", "아시아"),
    # 동아시아·동남아
    "China": ("중국", "아시아"), "Taiwan": ("대만", "아시아"), "Japan": ("일본", "아시아"),
    "South Korea": ("한국", "아시아"), "Mongolia": ("몽골", "아시아"),
    "Vietnam": ("베트남", "아시아"), "Thailand": ("태국", "아시아"), "Malaysia": ("말레이시아", "아시아"),
    "Indonesia": ("인도네시아", "아시아"), "Philippines": ("필리핀", "아시아"),
    "Cambodia": ("캄보디아", "아시아"), "Laos": ("라오스", "아시아"), "Myanmar": ("미얀마", "아시아"),
    "Singapore": ("싱가포르", "아시아"), "Timor-Leste": ("동티모르", "아시아"),
    "Papua New Guinea": ("파푸아뉴기니", "오세아니아"),
    # 중앙아시아·코카서스
    "Kazakhstan": ("카자흐스탄", "중앙아시아"), "Uzbekistan": ("우즈베키스탄", "중앙아시아"),
    "Kyrgyzstan": ("키르기스스탄", "중앙아시아"), "Tajikistan": ("타지키스탄", "중앙아시아"),
    "Turkmenistan": ("투르크메니스탄", "중앙아시아"), "Azerbaijan": ("아제르바이잔", "중앙아시아"),
    "Armenia": ("아르메니아", "중앙아시아"), "Georgia": ("조지아", "중앙아시아"),
    # 유럽
    "Moldova": ("몰도바", "유럽"), "Ukraine": ("우크라이나", "유럽"), "Belarus": ("벨라루스", "유럽"),
    "Russia": ("러시아", "유럽"), "Poland": ("폴란드", "유럽"), "Romania": ("루마니아", "유럽"),
    "Bulgaria": ("불가리아", "유럽"), "Serbia": ("세르비아", "유럽"), "Croatia": ("크로아티아", "유럽"),
    "Bosnia and Herzegovina": ("보스니아헤르체고비나", "유럽"),
    "North Macedonia": ("북마케도니아", "유럽"), "Montenegro": ("몬테네그로", "유럽"),
    "Albania": ("알바니아", "유럽"), "Kosovo": ("코소보", "유럽"), "Slovenia": ("슬로베니아", "유럽"),
    "Slovakia": ("슬로바키아", "유럽"), "Czech Republic": ("체코", "유럽"), "Hungary": ("헝가리", "유럽"),
    "Austria": ("오스트리아", "유럽"), "Germany": ("독일", "유럽"), "France": ("프랑스", "유럽"),
    "United Kingdom": ("영국", "유럽"), "Italy": ("이탈리아", "유럽"), "Spain": ("스페인", "유럽"),
    "Portugal": ("포르투갈", "유럽"), "Netherlands": ("네덜란드", "유럽"), "Belgium": ("벨기에", "유럽"),
    "Switzerland": ("스위스", "유럽"), "Sweden": ("스웨덴", "유럽"), "Norway": ("노르웨이", "유럽"),
    "Denmark": ("덴마크", "유럽"), "Finland": ("핀란드", "유럽"), "Ireland": ("아일랜드", "유럽"),
    "Greece": ("그리스", "유럽"), "Cyprus": ("키프로스", "유럽"), "Malta": ("몰타", "유럽"),
    "Lithuania": ("리투아니아", "유럽"), "Latvia": ("라트비아", "유럽"), "Estonia": ("에스토니아", "유럽"),
    # 아프리카
    "Egypt": ("이집트", "아프리카"), "Morocco": ("모로코", "아프리카"), "Algeria": ("알제리", "아프리카"),
    "Tunisia": ("튀니지", "아프리카"), "Libya": ("리비아", "아프리카"), "Sudan": ("수단", "아프리카"),
    "Ethiopia": ("에티오피아", "아프리카"), "Kenya": ("케냐", "아프리카"), "Tanzania": ("탄자니아", "아프리카"),
    "Uganda": ("우간다", "아프리카"), "Rwanda": ("르완다", "아프리카"), "Nigeria": ("나이지리아", "아프리카"),
    "Ghana": ("가나", "아프리카"), "Senegal": ("세네갈", "아프리카"), "Côte d'Ivoire": ("코트디부아르", "아프리카"),
    "Cameroon": ("카메룬", "아프리카"), "DR Congo": ("콩고민주공화국", "아프리카"), "Congo": ("콩고", "아프리카"),
    "Angola": ("앙골라", "아프리카"), "Zambia": ("잠비아", "아프리카"), "Zimbabwe": ("짐바브웨", "아프리카"),
    "Mozambique": ("모잠비크", "아프리카"), "Malawi": ("말라위", "아프리카"), "Botswana": ("보츠와나", "아프리카"),
    "Namibia": ("나미비아", "아프리카"), "South Africa": ("남아프리카공화국", "아프리카"),
    "Madagascar": ("마다가스카르", "아프리카"), "Mali": ("말리", "아프리카"), "Burkina Faso": ("부르키나파소", "아프리카"),
    "Niger": ("니제르", "아프리카"), "Chad": ("차드", "아프리카"), "Somalia": ("소말리아", "아프리카"),
    "Djibouti": ("지부티", "아프리카"), "Eritrea": ("에리트레아", "아프리카"), "South Sudan": ("남수단", "아프리카"),
    "Mauritania": ("모리타니", "아프리카"), "Gabon": ("가봉", "아프리카"), "Guinea": ("기니", "아프리카"),
    "Sierra Leone": ("시에라리온", "아프리카"), "Liberia": ("라이베리아", "아프리카"), "Benin": ("베냉", "아프리카"),
    "Togo": ("토고", "아프리카"), "Gambia": ("감비아", "아프리카"), "Burundi": ("부룬디", "아프리카"),
    "Lesotho": ("레소토", "아프리카"), "Eswatini": ("에스와티니", "아프리카"), "Cabo Verde": ("카보베르데", "아프리카"),
    # 아메리카
    "United States": ("미국", "북미"), "Canada": ("캐나다", "북미"), "Mexico": ("멕시코", "중남미"),
    "Brazil": ("브라질", "중남미"), "Argentina": ("아르헨티나", "중남미"), "Chile": ("칠레", "중남미"),
    "Peru": ("페루", "중남미"), "Colombia": ("콜롬비아", "중남미"), "Ecuador": ("에콰도르", "중남미"),
    "Bolivia": ("볼리비아", "중남미"), "Paraguay": ("파라과이", "중남미"), "Uruguay": ("우루과이", "중남미"),
    "Venezuela": ("베네수엘라", "중남미"), "Panama": ("파나마", "중남미"), "Costa Rica": ("코스타리카", "중남미"),
    "Guatemala": ("과테말라", "중남미"), "Honduras": ("온두라스", "중남미"), "El Salvador": ("엘살바도르", "중남미"),
    "Nicaragua": ("니카라과", "중남미"), "Dominican Republic": ("도미니카공화국", "중남미"),
    "Jamaica": ("자메이카", "중남미"), "Haiti": ("아이티", "중남미"), "Cuba": ("쿠바", "중남미"),
    "Trinidad and Tobago": ("트리니다드토바고", "중남미"), "Bahamas": ("바하마", "중남미"),
    "Barbados": ("바베이도스", "중남미"), "Belize": ("벨리즈", "중남미"), "Guyana": ("가이아나", "중남미"),
    "Suriname": ("수리남", "중남미"),
    # 오세아니아
    "Australia": ("호주", "오세아니아"), "New Zealand": ("뉴질랜드", "오세아니아"), "Fiji": ("피지", "오세아니아"),
    "Samoa": ("사모아", "오세아니아"), "Solomon Islands": ("솔로몬제도", "오세아니아"),
    "Vanuatu": ("바누아투", "오세아니아"), "Tonga": ("통가", "오세아니아"),
    # 다국가
    "Regional": ("다지역", "다지역"), "Multi-country": ("다지역", "다지역"),
}

_ALIASES = {
    "Syrian Arab Republic": "Syria", "UAE": "United Arab Emirates",
    "Kyrgyz Republic": "Kyrgyzstan", "Kyrgyz": "Kyrgyzstan",
    "Viet Nam": "Vietnam", "Lao PDR": "Laos", "Lao People's Democratic Republic": "Laos",
    "China, People's Republic of": "China", "People's Republic of China": "China", "PRC": "China",
    "Taiwan, China": "Taiwan", "Chinese Taipei": "Taiwan",
    "Korea, Republic of": "South Korea", "Republic of Korea": "South Korea", "Korea": "South Korea",
    "Russian Federation": "Russia", "Czechia": "Czech Republic",
    "Bosnia And Herzegovina": "Bosnia and Herzegovina", "Bosnia & Herzegovina": "Bosnia and Herzegovina",
    "Macedonia": "North Macedonia", "FYR Macedonia": "North Macedonia",
    "Moldova, Republic of": "Moldova", "Republic of Moldova": "Moldova",
    "United Republic of Tanzania": "Tanzania", "Cote d'Ivoire": "Côte d'Ivoire", "Ivory Coast": "Côte d'Ivoire",
    "Congo, Democratic Republic of": "DR Congo", "Democratic Republic of the Congo": "DR Congo",
    "DRC": "DR Congo", "Congo, Republic of": "Congo", "Republic of Congo": "Congo",
    "Republic of the Congo": "Congo", "Congo, The Republic of": "Congo",
    "Arab Republic of Egypt": "Egypt", "Egypt, Arab Republic of": "Egypt",
    "Iran, Islamic Republic of": "Iran", "Islamic Republic of Iran": "Iran",
    "Trinidad & Tobago": "Trinidad and Tobago", "United States of America": "United States", "USA": "United States",
    "Hong Kong, China": "China", "Hong Kong SAR, China": "China", "Macao, China": "China",
}

_COUNTRY_LOWER = {k.lower(): k for k in COUNTRIES}
_ALIAS_LOWER = {k.lower(): v for k, v in _ALIASES.items()}


def map_country(raw):
    """영문 국가명 → (한국어명, 권역). 매핑 없으면 (원문, '')."""
    text = (raw or "").strip().strip(",")
    if not text or text.lower() in ("none", "null", "n/a", "global", "world"):
        return (text, "")
    key = text if text in COUNTRIES else _ALIASES.get(text)
    if key is None:
        low = text.lower()
        key = _COUNTRY_LOWER.get(low)
        if key is None and low in _ALIAS_LOWER:
            key = _ALIAS_LOWER[low]
    if key is None:
        # "Country: X" 형태나 부가 꼬리표가 붙은 경우 제거 후 재시도
        cleaned = re.sub(r"\(.*?\)", "", text).strip()
        if cleaned != text:
            return map_country(cleaned)
        return (text, "")
    return COUNTRIES[key]


def combine_countries(raw_list, fallback=""):
    """국가 문자열 목록을 '한국어명' 또는 'A·B' 형태로 합친다."""
    koreans, regions = [], []
    for raw in raw_list:
        if not raw:
            continue
        kr, rg = map_country(raw)
        if kr and kr not in koreans:
            koreans.append(kr)
        if rg and rg not in regions:
            regions.append(rg)
    if not koreans:
        return (fallback, "")
    country = "·".join(koreans)
    if len(koreans) > 2:
        country = "%s 등 %d개국" % (koreans[0], len(koreans))
    region = regions[0] if regions else ""
    return (country, region)


# ---------------------------------------------------------------------------
# 중복 비교 키
# ---------------------------------------------------------------------------
def norm_url(url):
    u = (url or "").strip()
    if not u:
        return ""
    try:
        p = urlsplit(u)
        host = p.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        path = p.path.rstrip("/").lower()
        query = p.query.lower()
        return host + path + ("?" + query if query else "")
    except Exception:  # noqa: BLE001
        return u.lower()


def norm_title(title):
    t = unicodedata.normalize("NFKC", title or "").lower()
    return re.sub(r"[^0-9a-z가-힣]+", "", t)


def load_known(exclude_inbox_file=None):
    """기존 수집분(data.TENDERS · tenders_extra.json · 이전 inbox/*.json)의 ID·URL·제목 키."""
    ids, urls, titles = set(), set(), set()
    items = []
    try:
        import data as _data  # noqa: WPS433 — 같은 폴더의 기준 데이터셋
        items.extend(getattr(_data, "TENDERS", []) or [])
    except Exception:  # noqa: BLE001 — data.py 없는 환경(GitHub Actions 등)
        pass
    # data.py 가 없으면 index.html 시드에서 추출한 스냅샷(DATA_DIR/tenders_snapshot.json)을 읽는다
    try:
        with open(os.path.join(data_dir(), "tenders_snapshot.json"), encoding="utf-8") as fh:
            snap = json.load(fh)
        its = snap.get("tenders") if isinstance(snap, dict) else snap
        if isinstance(its, list):
            items.extend(its)
    except (OSError, ValueError):
        pass
    extra_path = os.path.join(data_dir(), "tenders_extra.json")
    try:
        with open(extra_path, encoding="utf-8") as fh:
            payload = json.load(fh)
        its = payload.get("tenders") if isinstance(payload, dict) else payload
        if isinstance(its, list):
            items.extend(its)
    except (OSError, ValueError):
        pass
    idir = inbox_dir()
    try:
        names = sorted(n for n in os.listdir(idir) if n.endswith(".json"))
    except OSError:
        names = []
    for name in names:
        fp = os.path.join(idir, name)
        if exclude_inbox_file and os.path.abspath(fp) == os.path.abspath(exclude_inbox_file):
            continue
        try:
            with open(fp, encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, ValueError):
            continue
        its = payload.get("tenders") if isinstance(payload, dict) else payload
        if isinstance(its, list):
            items.extend(its)
    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("id"):
            ids.add(str(it["id"]))
        if it.get("link"):
            urls.add(norm_url(it["link"]))
        if it.get("title"):
            titles.add(norm_title(it["title"]))
    return {"ids": ids, "urls": urls, "titles": titles}


def is_known(known, tid, link, title):
    if tid and tid in known["ids"]:
        return "ID"
    nu = norm_url(link)
    if nu and nu in known["urls"]:
        return "URL"
    nt = norm_title(title)
    if nt and nt in known["titles"]:
        return "제목"
    return ""


def load_exclude_countries():
    """제외 국가 목록 — settings.json / curation.db(kv) 우선, 없으면 기본값(시리아·이라크)."""
    exclude = list(DEFAULT_EXCLUDE_COUNTRIES)
    try:
        path = os.path.join(data_dir(), "settings.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                s = json.load(fh)
            if isinstance(s.get("excludeCountries"), list):
                exclude = [str(x) for x in s["excludeCountries"] if str(x).strip()]
    except (OSError, ValueError):
        pass
    try:
        import sqlite3
        db = os.path.join(data_dir(), "curation.db")
        if os.path.exists(db):
            con = sqlite3.connect(db, timeout=5)
            row = con.execute("SELECT value FROM kv WHERE key='settings'").fetchone()
            con.close()
            if row:
                s = json.loads(row[0])
                if isinstance(s.get("excludeCountries"), list):
                    exclude = [str(x) for x in s["excludeCountries"] if str(x).strip()]
    except Exception:  # noqa: BLE001
        pass
    return exclude


# ---------------------------------------------------------------------------
# 점수 초안·공통 필드
# ---------------------------------------------------------------------------
PLANT_SCORE = {
    "석탄화력": 0.85, "가스복합": 0.85, "가스터빈": 0.80, "화력": 0.80, "수력": 0.55,
    "열병합": 0.50, "디젤": 0.35, "기타": 0.30,
}
SCOPE_SCORE = {
    "O&M": 0.70, "OH": 0.75, "성능개선": 0.50, "시공": 0.35,
    "부품·자재": 0.35, "부품": 0.35, "TA": 0.30, "기타": 0.30,
}


def guess_subs(plant_type, scope, is_pipeline=False):
    """4대 기준 중 3개(발전원·역무·참가자격) 초안 점수. 공고상태는 collect.py가 마감일로 계산."""
    plant = PLANT_SCORE.get(plant_type, 0.30)
    scope_s = SCOPE_SCORE.get(scope, 0.30)
    elig = 0.40 if is_pipeline else 0.45
    return {"plant": plant, "scope": scope_s, "elig": elig}


def make_evidence(rows):
    out = []
    for field, quote, note in rows:
        quote = re.sub(r"\s+", " ", str(quote or "")).strip()[:300]
        if quote:
            out.append({"field": field, "quote": quote, "note": note})
    return out


def make_draft(title, source, note):
    return (
        "[요약] %s (출처: %s)\n"
        "[적합도] 자동 수집분 — 담당자 원문 검토 필요\n"
        "[자격·라이선스] 원문 공고에서 참가자격·라이선스 조건 확인 필요\n"
        "[리스크] %s\n"
        "[권고] 원문 링크 확인 후 판정·근거 보강"
    ) % (title, source, note)


def today_str():
    return datetime.datetime.now().strftime("%Y%m%d")


def now_str():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
