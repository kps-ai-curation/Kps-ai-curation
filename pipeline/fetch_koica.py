# -*- coding: utf-8 -*-
"""KOICA ODA 조달 정보조회 자동 수집기 — Python 표준 라이브러리만 사용.

- 대상: 공공데이터포털 「한국국제협력단_KOICA ODA 조달 정보조회」(data.go.kr 15158380) 공식 XML API
  End Point: https://apis.data.go.kr/B260003/PrcureService
    · getBidPblancInfoList : KOICA 입찰정보 목록조회 (P_YEAR·P_PAGE_NO·P_PAGE_SIZE)
    · getOrprPlanInfoList  : KOICA 년간 발주 계획 조회 (같은 파라미터)
    (getVltrnCntrctList 수의계약 목록은 입찰 대상이 아니어서 호출하지 않는다)
- 인증키: 환경변수 KOICA_API_KEY → 이 스크립트 옆 .env(KOICA_API_KEY=...) → KOICA_API_KEY_FILE 경로 순.
  키는 코드·로그·inbox JSON·결과 JSON 어디에도 남기지 않는다. 키가 없으면 호출하지 않고 status="건너뜀".
- 필터: 발전·터빈·보일러·가스·석탄·수력·원자력·O&M·정비(overhaul) 키워드
        (태양광·풍력·신재생·전기차·송배전·교육연수 등 제외) + 제외 국가.
- 연간 발주계획은 마감일이 없어 사전공고(pipeline)로 표시한다.
- id: koica-bid-<PBLANC_NO>-<차수>, koica-plan-<발주시기 YYYYMM>-<RNUM>
- 출력: DATA_DIR/inbox/koica_YYYYMMDD.json
"""
import argparse
import datetime
import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import crawler_common as cc  # noqa: E402

SOURCE_NAME = "KOICA"
GENERATOR = "fetch_koica.py"
BASE_URL = "https://apis.data.go.kr/B260003/PrcureService"
OP_BID = "getBidPblancInfoList"
OP_PLAN = "getOrprPlanInfoList"
PORTAL_URL = "https://nebid.koica.go.kr/"
BUYER = "한국국제협력단(KOICA)"
TIMEOUT = 20
PAGE_SIZE = 300
MAX_PAGES = 5

INCLUDE_RE = re.compile(
    r"발전소|발전설비|발전사업|발전기(?!실)|화력|수력|복합화력|터빈|보일러|가스터빈|석탄|열병합|원자력|"
    r"\bO&M\b|overhaul|오버홀|"
    r"power\s*(?:plant|station|generation)|turbine|boiler|thermal|hydroelectric|hydropower|\bcoal\b|generator",
    re.I,
)
EXCLUDE_RE = re.compile(
    r"태양광|풍력|신재생|재생에너지|전기차|전기버스|친환경\s*(?:자동차|교통)|발전기실|전력\s*인입|"
    r"송전|송변전|변전|배전|전력\s*인프라|교육|연수|"
    r"solar|photovoltaic|\bwind\b|electric\s*(?:vehicle|bus)|transmission|distribution|training",
    re.I,
)
CLOSED_RE = re.compile(r"낙찰|개찰|취소|유찰|패찰|종료|마감|완료", re.I)

_KR_REGION = {}
for _en, (_kr, _rg) in cc.COUNTRIES.items():
    if _kr and (_kr not in _KR_REGION or (_rg and not _KR_REGION[_kr])):
        _KR_REGION[_kr] = _rg
_KR_NAMES = sorted([k for k in _KR_REGION if len(k) >= 2], key=len, reverse=True)


def _clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _won(v):
    try:
        return "{:,}".format(int(float(str(v).replace(",", ""))))
    except (TypeError, ValueError):
        return str(v or "")


def load_api_key():
    """KOICA_API_KEY — 환경변수 → 스크립트 옆 .env → KOICA_API_KEY_FILE 경로 순으로 읽는다."""
    key = (os.environ.get("KOICA_API_KEY") or "").strip()
    if key:
        return key
    env_path = os.path.join(HERE, ".env")
    try:
        with open(env_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "KOICA_API_KEY":
                    val = v.strip().strip('"').strip("'")
                    if val:
                        return val
    except OSError:
        pass
    key_file = (os.environ.get("KOICA_API_KEY_FILE") or "").strip()
    if key_file:
        try:
            with open(key_file, encoding="utf-8") as fh:
                val = fh.read().strip()
            if val:
                return val
        except OSError:
            pass
    return ""


def _scrub(text, key):
    """오류 메시지에 인증키가 섞여 나와도 기록·출력하지 않도록 지운다."""
    out = str(text or "")
    if key:
        out = out.replace(key, "***")
        out = out.replace(urllib.parse.quote(key, safe=""), "***")
    return out


def _request(op, key, year, page_no, page_size):
    qs = urllib.parse.urlencode({
        "serviceKey": key, "P_PAGE_NO": str(page_no), "P_PAGE_SIZE": str(page_size), "P_YEAR": str(year),
    })
    url = "%s/%s?%s" % (BASE_URL, op, qs)
    req = urllib.request.Request(url, headers={
        "User-Agent": cc.USER_AGENT, "Accept": "application/xml, text/xml, */*",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
        # 오류 응답도 XML(RESULT_CODE/RESULT_MSG)인 경우가 있어 본문에서 코드·메시지만 뽑는다.
        code = re.search(r"<RESULT_CODE[^>]*>([^<]*)</RESULT_CODE>", body)
        msg = re.search(r"<RESULT_MSG[^>]*>([^<]*)</RESULT_MSG>", body)
        detail = ("%s %s" % (code.group(1).strip() if code else "", msg.group(1).strip() if msg else "")).strip()
        raise RuntimeError("HTTP %s%s" % (exc.code, (" · " + detail) if detail else ""))
    return parse_xml(text)


def parse_xml(text):
    """XML 응답 → {code, msg, total, items}."""
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError as exc:
        raise RuntimeError("XML 파싱 실패: %s" % str(exc)[:120])
    code = (root.findtext(".//RESULT_CODE") or "").strip()
    msg = (root.findtext(".//RESULT_MSG") or "").strip()
    total_raw = (root.findtext("TOTAL_COUNT") or "0").strip()
    try:
        total = int(total_raw)
    except ValueError:
        total = 0
    items = []
    for it in root.findall(".//ITEM"):
        items.append({c.tag: _clean(c.text) for c in it})
    return {"code": code, "msg": msg, "total": total, "items": items}


def _fetch_op(op, key, year, log=None):
    """오퍼레이션 1종을 TOTAL_COUNT 까지 페이지네이션(최대 MAX_PAGES)으로 조회한다."""
    rows, page, calls, total = [], 1, 0, 0
    while page <= MAX_PAGES:
        res = _request(op, key, year, page, PAGE_SIZE)
        calls += 1
        if res["code"] and res["code"] not in ("00", "0"):
            raise RuntimeError("%s %s" % (res["code"], res["msg"]))
        total = res["total"] or total
        rows.extend(res["items"])
        if log:
            log("%s p.%d → %d건 (누적 %d / 전체 %d)" % (op, page, len(res["items"]), len(rows), total))
        if not res["items"] or len(rows) >= total:
            break
        page += 1
    return rows, calls


def _country(name, text):
    raw = _clean(name)
    if raw and raw not in ("해당없음", "국내", "대한민국", "없음", "-"):
        if raw in _KR_REGION:
            return raw, _KR_REGION[raw]
        kr, rg = cc.map_country(raw)
        if kr:
            return kr, _KR_REGION.get(kr, rg)
        return raw, ""
    for kr in _KR_NAMES:
        if kr in (text or ""):
            return kr, _KR_REGION.get(kr, "")
    return "미상", ""


def _plant_scope(text):
    t = (text or "").lower()
    if "석탄" in t or "coal" in t:
        plant = "석탄화력"
    elif re.search(r"수력|hydro", t):
        plant = "수력"
    elif re.search(r"복합|가스터빈|gas\s*turbine|combined\s*cycle|ccgt", t):
        plant = "가스복합"
    elif re.search(r"화력|터빈|보일러|thermal|turbine|boiler|발전소|power\s*plant|power\s*station", t):
        plant = "화력"
    else:
        plant = "기타"
    if re.search(r"overhaul|오버홀|계획예방정비", t):
        return plant, "OH", "계획예방정비(OH) 후보"
    if re.search(r"operation\s*(?:and|&)\s*maintenance|\bo&m\b|유지보수|유지관리|정비|maintenance", t):
        return plant, "O&M", "정비·O&M 후보"
    if re.search(r"기술자문|타당성|감리|설계|기술지원|용역|consult|supervision|design", t):
        return plant, "TA", "기술자문·타당성 조사 후보"
    if re.search(r"기자재|부품|납품|공급|조달|supply|spare", t):
        return plant, "부품·자재", "기자재·부품 공급 후보"
    if re.search(r"시공|건설|설치|공사|construction|install", t):
        return plant, "시공", "시공(Works) 후보"
    return plant, "기타", "자동수집(검토 필요)"


def _bid_link(row):
    pblanc = _clean(row.get("PBLANC_NO"))
    odr = _clean(row.get("PBLANC_ODR")) or "1"
    pop = _clean(row.get("BID_POP_OUT_URL"))
    base = ("https://nebid.koica.go.kr" + pop) if pop.startswith("/") else PORTAL_URL
    sep = "&" if "?" in base else "?"
    return "%s%spblancNo=%s&pblancOdr=%s" % (base, sep, urllib.parse.quote(pblanc), urllib.parse.quote(odr))


def _bid_to_tender(row):
    title = _clean(row.get("BID_NM")) or "KOICA 입찰공고"
    pblanc = _clean(row.get("PBLANC_NO")) or "NA"
    odr = _clean(row.get("PBLANC_ODR")) or "1"
    status = _clean(row.get("BID_PROGRS_STTUS_NM"))
    se = _clean(row.get("PRCURE_SE_NM"))
    detail_se = _clean(row.get("PRCURE_DETAIL_SE_NM"))
    btype = _clean(row.get("PRCURE_BSNS_SE_CD_NM"))
    method = _clean(row.get("CNTRCT_MTH_NM"))
    plant, scope, scope_label = _plant_scope(" ".join([title, se, detail_se, btype]))
    country_kr, region = _country("", title)
    terms = " · ".join([b for b in (
        "KOICA 입찰공고",
        ("공고번호 %s (차수 %s)" % (pblanc, odr)) if pblanc != "NA" else "",
        ("진행상태 %s" % status) if status else "",
        ("조달구분 %s%s" % (se, ("(%s)" % detail_se) if detail_se else "")) if se else "",
        ("계약방법 %s" % method) if method else "",
        ("입찰한도 %s원" % _won(row.get("BID_LMT_AMOUNT"))) if row.get("BID_LMT_AMOUNT") else "",
    ) if b])[:300]
    return {
        "id": "koica-bid-%s-%s" % (pblanc, odr), "title": title[:200], "country": country_kr, "region": region,
        "plant_type": plant, "scope": scope, "scope_label": scope_label, "type": "입찰", "round": "open",
        "deadline": "", "buyer": BUYER, "terms": terms,
        "eligibility": "KOICA 입찰공고 자동 수집 — 참가자격·마감일은 KOICA 원문 공고 확인 필요",
        "attachments": "KOICA 전자조달(nebid) 공고 %s 참조" % pblanc,
        "source": SOURCE_NAME, "link": _bid_link(row),
        "subs": cc.guess_subs(plant, scope, is_pipeline=False),
        "cnotes": {"plant": plant, "scope": scope_label, "elig": "자동 수집 — 원문 확인 필요"},
        "evidence": cc.make_evidence([
            ("발전원", title, "KOICA 공공데이터 조달 API 자동 수집 (%s · %s)" % (se, detail_se)),
            ("공고상태", "진행상태 %s · 공고번호 %s" % (status, pblanc), "KOICA 입찰정보 목록"),
        ]),
        "summary": "KOICA 자동 수집(입찰정보 · %s · %s · 공고번호 %s) — 원문 확인 후 판정·근거 보강 필요."
                   % (se or btype, status or "상태 미표시", pblanc),
        "fit": "자동수집(검토 대상)",
        "draft": cc.make_draft(title, SOURCE_NAME,
                               "마감일·참가자격 자동 미추출 — KOICA 전자조달 원문 확인 필요"),
    }


def _plan_link(ym, rnum):
    return "%s?plan=%s-%s" % (PORTAL_URL, urllib.parse.quote(ym or "0"), urllib.parse.quote(rnum))


def _plan_to_tender(row):
    proj = _clean(row.get("BSNS_NM"))
    scope_txt = _clean(row.get("BID_SCOPE_CN"))
    short = scope_txt if len(scope_txt) <= 90 else scope_txt[:88].rstrip() + "…"
    title = ((proj + " — " + short) if (proj and short) else (proj or short or "KOICA 연간 발주계획"))[:200]
    ym = _clean(row.get("ORPR_ERA_YM"))
    period = ("%s-%s" % (ym[:4], ym[4:6])) if len(ym) == 6 else ym
    rnum = _clean(row.get("RNUM")) or hashlib.md5(title.encode("utf-8")).hexdigest()[:6]
    se = _clean(row.get("PRCURE_SE_CD"))
    trget = _clean(row.get("PRCURE_TRGET_CD"))
    plant, scope, scope_label = _plant_scope(" ".join([proj, scope_txt]))
    country_kr, region = _country(row.get("RECIPCONTY_NM"), " ".join([proj, scope_txt]))
    limits = []
    if row.get("BID_LMT_AMOUNT"):
        limits.append("%s원" % _won(row.get("BID_LMT_AMOUNT")))
    if row.get("BID_LMT_DOLLAR_AMOUNT"):
        limits.append("USD %s" % _won(row.get("BID_LMT_DOLLAR_AMOUNT")))
    terms = " · ".join([b for b in (
        "KOICA 연간 발주계획",
        ("발주시기 %s" % period) if period else "",
        ("조달구분 %s" % se) if se else "",
        trget,
        ("수원국 %s" % country_kr) if country_kr and country_kr != "미상" else "",
        ("예산 %s" % " / ".join(limits)) if limits else "",
        ("사업부서 %s" % _clean(row.get("DEPT_NM"))) if row.get("DEPT_NM") else "",
    ) if b])[:300]
    return {
        "id": "koica-plan-%s-%s" % (ym or "na", rnum), "title": title,
        "country": country_kr, "region": region,
        "plant_type": plant, "scope": scope, "scope_label": scope_label,
        "type": "사전공고", "round": "pipeline", "deadline": "", "buyer": BUYER, "terms": terms,
        "eligibility": "KOICA 연간 발주계획 자동 수집 — 참가자격·발주 일정은 KOICA 원문 확인 필요",
        "attachments": "KOICA 조달정보 API(연간 발주계획) — 상세 공고는 KOICA 전자조달(nebid) 확인",
        "source": SOURCE_NAME, "link": _plan_link(ym, rnum),
        "subs": cc.guess_subs(plant, scope, is_pipeline=True),
        "cnotes": {"plant": plant, "scope": scope_label, "elig": "자동 수집 — 원문 확인 필요"},
        "evidence": cc.make_evidence([
            ("발전원", proj or scope_txt, "KOICA 연간 발주계획 자동 수집 (%s · %s · %s)" % (se, trget, period)),
            ("공고상태", "발주시기 %s" % period, "KOICA 연간 발주계획"),
        ]),
        "summary": "KOICA 자동 수집(연간 발주계획 · 발주시기 %s · %s · 수원국 %s) — 원문 확인 후 판정·근거 보강 필요."
                   % (period, se or "구분 미표시", country_kr),
        "fit": "자동수집(검토 대상)",
        "draft": cc.make_draft(title, SOURCE_NAME,
                               "발주시기 %s · 마감일·참가자격 자동 미추출 — KOICA 원문 확인 필요" % (period or "미정")),
    }


def crawl(days=7, dry_run=False, out_path=None, log=None, year=None, key=None):
    def _log(msg):
        if log:
            log(msg)
    started = cc.now_str()
    year = str(year or datetime.date.today().year)
    out_path = out_path or os.path.join(cc.inbox_dir(), "koica_%s.json" % cc.today_str())
    api_key = key if key is not None else load_api_key()
    if not api_key:
        return {"source": SOURCE_NAME, "generator": GENERATOR, "status": "건너뜀",
                "run_at": started, "last_run_at": started, "days": days, "year": year, "calls": 0,
                "raw_count": None, "filtered_count": None, "kept_count": 0, "bid_count": 0, "plan_count": 0,
                "drops": {}, "ids": [], "out_path": "", "dry_run": bool(dry_run),
                "error": "KOICA_API_KEY 미설정 — 호출 생략"}

    errors, calls = [], 0
    bid_rows, plan_rows = [], []
    try:
        bid_rows, c = _fetch_op(OP_BID, api_key, year, log)
        calls += c
    except Exception as exc:  # noqa: BLE001
        errors.append("입찰정보(%s) 조회 실패: %s" % (OP_BID, _scrub(exc, api_key)[:200]))
    try:
        plan_rows, c = _fetch_op(OP_PLAN, api_key, year, log)
        calls += c
    except Exception as exc:  # noqa: BLE001
        errors.append("연간 발주계획(%s) 조회 실패: %s" % (OP_PLAN, _scrub(exc, api_key)[:200]))

    _log("KOICA %s년 응답: 입찰정보 %d건 · 연간 발주계획 %d건 (호출 %d회)" % (year, len(bid_rows), len(plan_rows), calls))
    known = cc.load_known(exclude_inbox_file=out_path)
    excl = cc.load_exclude_countries()
    drops = {"not_active": 0, "low_relevance": 0, "excluded_country": 0, "duplicate": 0}
    filtered, tenders, kept_ids = 0, [], []
    for kind, rows in (("bid", bid_rows), ("plan", plan_rows)):
        for row in rows:
            if kind == "bid" and CLOSED_RE.search(_clean(row.get("BID_PROGRS_STTUS_NM"))):
                drops["not_active"] += 1
                continue
            text = " ".join([_clean(row.get("BID_NM")), _clean(row.get("BSNS_NM")), _clean(row.get("BID_SCOPE_CN")),
                             _clean(row.get("PRCURE_SE_NM")), _clean(row.get("PRCURE_SE_CD")),
                             _clean(row.get("PRCURE_DETAIL_SE_NM")), _clean(row.get("PRCURE_BSNS_SE_CD_NM"))])
            if not INCLUDE_RE.search(text) or EXCLUDE_RE.search(text):
                drops["low_relevance"] += 1
                continue
            if kind == "bid":
                country_kr, _ = _country("", _clean(row.get("BID_NM")))
            else:
                country_kr, _ = _country(row.get("RECIPCONTY_NM"), text)
            if any(c and (c in country_kr) for c in excl):
                drops["excluded_country"] += 1
                continue
            filtered += 1
            t = _bid_to_tender(row) if kind == "bid" else _plan_to_tender(row)
            if cc.is_known(known, t["id"], t["link"], t["title"]):
                drops["duplicate"] += 1
                continue
            tenders.append(t)
            kept_ids.append(t["id"])

    raw_count = len(bid_rows) + len(plan_rows)
    payload = {"source": SOURCE_NAME, "generator": GENERATOR, "collected_at": cc.now_str(), "days": days, "year": year,
               "raw_count": raw_count, "bid_count": len(bid_rows), "plan_count": len(plan_rows),
               "filtered_count": filtered, "count": len(tenders), "tenders": tenders}
    if not dry_run:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(out_path + ".tmp", out_path)
    else:
        out_path = ""
    failed = bool(errors) and raw_count == 0
    return {"source": SOURCE_NAME, "generator": GENERATOR, "status": "실패" if failed else "성공",
            "run_at": started, "last_run_at": started, "days": days, "year": year, "calls": calls,
            "raw_count": raw_count, "filtered_count": filtered, "kept_count": len(tenders),
            "bid_count": len(bid_rows), "plan_count": len(plan_rows),
            "drops": drops, "ids": kept_ids, "out_path": out_path,
            "error": " | ".join(errors)[:500], "dry_run": bool(dry_run)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="KOICA ODA 조달 정보조회 API 자동 수집기 (stdlib only)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--year", default=None, help="조회 연도 (기본: 올해)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    def log(msg):
        sys.stderr.write("[koica] %s\n" % msg)
    if not load_api_key():
        log("KOICA_API_KEY 미설정 — 호출 생략")
        print(json.dumps(crawl(days=args.days, dry_run=args.dry_run, out_path=args.out, year=args.year), ensure_ascii=False))
        return 0
    log("수집 시작 (%s, 연도 %s)" % (BASE_URL, args.year or datetime.date.today().year))
    res = crawl(days=args.days, dry_run=args.dry_run, out_path=args.out, log=log, year=args.year)
    log("완료: raw %d (입찰 %d · 발주계획 %d) · filtered %d · kept %d · calls %d%s" % (
        res["raw_count"] or 0, res.get("bid_count", 0), res.get("plan_count", 0),
        res["filtered_count"] or 0, res["kept_count"], res["calls"],
        (" · 오류: " + res["error"]) if res["error"] else ""))
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["status"] == "성공" else 1


if __name__ == "__main__":
    raise SystemExit(main())
