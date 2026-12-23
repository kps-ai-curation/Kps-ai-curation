# -*- coding: utf-8 -*-
"""OCIS 포털(해외건설통합정보서비스) MDB 발주정보 자동 수집기 — Python 표준 라이브러리만 사용.

- 대상: POST https://ocis.go.kr/business/api/getMDBBusinessList (무인증 JSON, clctGrpCd=MDB)
- 수집 전략: 최신 등록순 상위 1~2페이지(limit 50) + 핵심 발전/O&M 키워드 6종만 순차 호출.
  전체 57,409건 순회 금지. 요청 간 1.5초 간격, 식별형 User-Agent.
- 증분: 최근 N일(--days, 기본 7일) 등록분만. 기존 수집분(ID·URL·제목) 중복 제외.
- 제외: 제외 국가(기본 시리아·이라크), 송배전·신재생·용수 등 저관련 공고, 개인 컨설턴트 모집.
- 출력: DATA_DIR/inbox/ocis_mdb_YYYYMMDD.json  (collect.py inbox/*.json 계약 스키마)
- 결과: 표준출력(JSON 1줄) — status, raw_count, filtered_count, kept_count, error …
  진행 로그는 표준오류(stderr)로 출력한다.

사용 예
  python3 fetch_ocis_mdb.py                 # 최근 7일 → inbox/ocis_mdb_YYYYMMDD.json
  python3 fetch_ocis_mdb.py --days 3        # 최근 3일
  python3 fetch_ocis_mdb.py --dry-run       # 파일 쓰지 않고 결과만 출력
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import crawler_common as cc  # noqa: E402

SOURCE_NAME = "OCIS 포털"
GENERATOR = "fetch_ocis_mdb.py"
API_URL = "https://ocis.go.kr/business/api/getMDBBusinessList"
REFERER = "https://ocis.go.kr/business/listMDBBusiness"

# 소수 쿼리만 호출 (57,409건 전체 순회 금지)
KEYWORD_QUERIES = ("power plant", "thermal", "turbine", "boiler", "O&M", "maintenance")
LATEST_PAGES = 2        # 최신 등록순 상위 2페이지
PAGE_LIMIT = 50
KEYWORD_LIMIT = 30
REQUEST_DELAY = 1.5     # 요청 간 1~2초
TIMEOUT = 10

INCLUDE_RE = re.compile(
    r"power\s*(?:plant|station|generation)|thermal|turbine|boiler|\bO&M\b|"
    r"operation\s*(?:and|&)\s*maintenance|overhaul|combined\s*cycle|ccgt|\bchp\b|cogeneration|"
    r"gas\s*(?:engine|piston|turbine|fired)|coal|hydropower|hydro\s*power|hydroelectric|"
    r"electricity\s*generation|power\s*sector",
    re.I,
)
EXCLUDE_RE = re.compile(
    r"transmission|distribution|substation|solar|photovoltaic|\bwind\b|battery|e-bus|electric\s*bus|"
    r"water\s*(?:supply|reservoir|treatment)|wastewater|sewage|irrigation|\broad\b|railway|rail\b|"
    r"airport|\bport\b|hospital|school|smart\s*meter|metering|feasibility\s+stud|pre-feasibility|"
    r"due\s+diligence",
    re.I,
)
CONSULTANT_RE = re.compile(r"\bexpert\b|\bspecialist\b|\bconsultant\b|\badvisor\b", re.I)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def _post_json(body, timeout=TIMEOUT):
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=payload,
        headers={
            "Content-Type": "application/json; charset=UTF-8",
            "Accept": "application/json",
            "User-Agent": cc.USER_AGENT,
            "Referer": REFERER,
            "Origin": "https://ocis.go.kr",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("예상하지 못한 응답 형식")
    return data


def _call_with_retry(body, log):
    last_exc = None
    for attempt in (1, 2):
        try:
            return _post_json(body)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc:
            last_exc = exc
            log("  ! OCIS API 요청 실패(시도 %d/2): %s" % (attempt, exc))
            if attempt == 1:
                time.sleep(2.0)
    raise last_exc


# ---------------------------------------------------------------------------
# 항목 분류·매핑
# ---------------------------------------------------------------------------
def _plant_type(text):
    t = text.lower()
    if "coal" in t:
        return "석탄화력"
    if "combined cycle" in t or "ccgt" in t or "gas turbine" in t or "gas-fired" in t or "gas fired" in t:
        return "가스복합"
    if "hydropower" in t or "hydro power" in t or "hydroelectric" in t:
        return "수력"
    if "district heating" in t or "heating plant" in t or "boiler" in t:
        return "열병합"
    if "thermal" in t or "power station" in t or "power plant" in t:
        return "화력"
    return "기타"


def _scope(text, round_):
    t = text.lower()
    if "overhaul" in t:
        return "OH", "계획예방정비(OH) 후보"
    if ("operation and maintenance" in t or "o&m" in t or "maintenance" in t):
        return "O&M", "정비·O&M 후보"
    if "supply" in t or "procurement of" in t:
        return "부품·자재", "기자재 공급 후보"
    if "technical services" in t or "technical assistance" in t or "consulting" in t or "consultancy" in t:
        return "TA", "기술용역(TA) 후보"
    if "rehabilitation" in t or "reconstruction" in t or "modernization" in t or "upgrade" in t:
        return "성능개선", "성능개선·복구 후보"
    if "construction" in t or "works" in t:
        return "시공", "시공 후보"
    if round_ == "pipeline":
        return "기타", "사업공고(파이프라인)"
    return "기타", "자동수집(검토 필요)"


def _type_round(subtitl):
    s = (subtitl or "").lower()
    m = re.search(r"type:\s*([^,]+)", s)
    tval = m.group(1).strip() if m else ""
    if "invitation for bid" in tval or tval == "bid":
        return "입찰", "open"
    if "request for proposal" in tval or tval == "rfp":
        return "RFP", "open"
    if "expression of interest" in tval or "eoi" in tval:
        return "EOI", "eoi"
    if "prequalification" in tval or "pqq" in tval:
        return "입찰", "open"
    if "general procurement" in tval or tval == "gpn":
        return "사전공고", "notice"
    return "사업공고", "pipeline"


def _link(item):
    url = (item.get("urlAddr") or "").strip()
    dmn = (item.get("dmnNm") or "").strip()
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if dmn and url:
        return "https://" + dmn + (url if url.startswith("/") else "/" + url)
    if dmn:
        return "https://" + dmn
    return "https://ocis.go.kr/business/listMDBBusiness"


def _reg_date(item):
    ms = item.get("regDt")
    ymd = (item.get("ymdInfo") or "").strip()
    if ymd:
        return ymd.replace("/", "-")
    if isinstance(ms, (int, float)) and ms > 0:
        return datetime.datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d")
    return ""


def _to_tender(item):
    """OCIS MDB 레코드 → collect.py inbox 스키마."""
    sn = item.get("sn")
    title = (item.get("titl") or "").strip()
    sub = (item.get("subTitl") or "").strip()
    src = (item.get("srcInfo") or item.get("dmnNm") or SOURCE_NAME).strip()
    country_kr, region = cc.map_country(item.get("ntn1Info"))
    text = title + " " + sub
    typ, rnd = _type_round(sub)
    plant = _plant_type(text)
    scope, scope_label = _scope(text, rnd)
    deadline = ""
    ymd = _reg_date(item)
    link = _link(item)
    buyer = (item.get("coNm") or item.get("dpNm") or src or item.get("dmnNm") or SOURCE_NAME)
    buyer = str(buyer).strip() or SOURCE_NAME
    subs = cc.guess_subs(plant, scope, is_pipeline=(rnd in ("pipeline", "notice")))
    status_txt = (re.search(r"status:\s*([^,]+)", sub, re.I).group(1).strip()
                  if re.search(r"status:\s*([^,]+)", sub, re.I) else "")
    terms_bits = [b for b in ("출처 %s" % src, sub, ("OCIS 등록 %s" % ymd) if ymd else "") if b]
    return {
        "id": "ocis-%s" % sn,
        "title": title,
        "country": country_kr or "미상",
        "region": region,
        "plant_type": plant,
        "scope": scope,
        "scope_label": scope_label,
        "type": typ,
        "round": rnd,
        "deadline": deadline,
        "buyer": buyer,
        "terms": " · ".join(terms_bits)[:300],
        "eligibility": "OCIS MDB 자동 수집 — 세부 참가자격 미추출, 원문 공고 확인 필요",
        "attachments": "OCIS MDB 자동 수집 — 원문 링크 참조",
        "source": SOURCE_NAME,
        "link": link,
        "subs": subs,
        "cnotes": {
            "plant": plant,
            "scope": scope_label,
            "elig": "자동 수집 — 원문 확인 필요",
        },
        "evidence": cc.make_evidence([
            ("발전원", title, "OCIS MDB 자동 수집 (%s · %s)" % (src, status_txt or "상태 미표기")),
            ("공고상태", sub or title, "OCIS 등록 %s" % (ymd or "미확인")),
        ]),
        "summary": "OCIS MDB 자동 수집(%s · %s) — 원문 확인 후 판정·근거 보강 필요." % (src, status_txt or "상태 미표기"),
        "fit": "자동수집(검토 대상)",
        "draft": cc.make_draft(title, SOURCE_NAME, "마감일·참가자격 자동 미추출 — 원문 링크 확인 필요"),
    }


# ---------------------------------------------------------------------------
# 수집
# ---------------------------------------------------------------------------
def crawl(days=7, dry_run=False, out_path=None, delay=REQUEST_DELAY, log=None):
    def _log(msg):
        if log:
            log(msg)

    started = cc.now_str()
    now_dt = datetime.datetime.now()
    cutoff_ms = int((now_dt - datetime.timedelta(days=days)).timestamp() * 1000)
    out_path = out_path or os.path.join(cc.inbox_dir(), "ocis_mdb_%s.json" % cc.today_str())

    plan = []
    for page in range(LATEST_PAGES):
        plan.append(("(최신등록)", "", page * PAGE_LIMIT, PAGE_LIMIT))
    for q in KEYWORD_QUERIES:
        plan.append(("키워드:%s" % q, q, 0, KEYWORD_LIMIT))

    raw_items = {}
    calls = 0
    errors = []
    for idx, (label, query, offset, limit) in enumerate(plan):
        if idx > 0:
            time.sleep(delay)
        body = {
            "titl": query,
            "srcInfo": "",
            "offset": offset,
            "limit": limit,
            "orderByColumn": "REG_DT",
            "orderByOrder": "DESC",
            "clctGrpCd": "MDB",
        }
        calls += 1
        try:
            payload = _call_with_retry(body, _log)
        except Exception as exc:  # noqa: BLE001
            errors.append("%s 호출 실패: %s" % (label, exc))
            continue
        rows = payload.get("data") or []
        _log("  - %s → %d건 (recordsTotal %s)" % (label, len(rows), payload.get("recordsTotal")))
        for it in rows:
            if not isinstance(it, dict):
                continue
            sn = it.get("sn")
            if sn is None:
                continue
            raw_items.setdefault(sn, it)

    known = cc.load_known(exclude_inbox_file=out_path)
    exclude_countries = cc.load_exclude_countries()

    drops = {"old": 0, "low_relevance": 0, "excluded_country": 0, "consultant": 0, "duplicate": 0}
    filtered = 0
    tenders = []
    kept_ids = []

    for sn, item in raw_items.items():
        reg_ms = item.get("regDt")
        if isinstance(reg_ms, (int, float)) and reg_ms > 0 and reg_ms < cutoff_ms:
            drops["old"] += 1
            continue
        title = (item.get("titl") or "").strip()
        sub = (item.get("subTitl") or "").strip()
        text = title + " " + sub
        low = text.lower()

        # 1) 저관련·개인 컨설턴트·중단 공고 제외
        if "status: cancelled" in low or "status: dropped" in low or "status: closed" in low:
            drops["low_relevance"] += 1
            continue
        if not INCLUDE_RE.search(text) or EXCLUDE_RE.search(text):
            drops["low_relevance"] += 1
            continue
        if "type: individual" in low or CONSULTANT_RE.search(title):
            drops["consultant"] += 1
            continue

        # 2) 제외 국가 규칙 (기본 시리아·이라크)
        country_kr, _region = cc.map_country(item.get("ntn1Info"))
        if any(c and (c in country_kr) for c in exclude_countries):
            drops["excluded_country"] += 1
            continue
        filtered += 1

        # 3) 기존 수집분과 중복(ID·URL·제목)
        tid = "ocis-%s" % sn
        link = _link(item)
        dup = cc.is_known(known, tid, link, title)
        if dup:
            drops["duplicate"] += 1
            continue

        tenders.append(_to_tender(item))
        kept_ids.append(tid)

    out_payload = {
        "source": SOURCE_NAME,
        "generator": GENERATOR,
        "collected_at": cc.now_str(),
        "days": days,
        "api_calls": calls,
        "raw_count": len(raw_items),
        "filtered_count": filtered,
        "count": len(tenders),
        "tenders": tenders,
    }
    if not dry_run:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        tmp = out_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(out_payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, out_path)
    else:
        out_path = ""

    failed_all = (calls > 0 and not raw_items and bool(errors))
    result = {
        "source": SOURCE_NAME,
        "generator": GENERATOR,
        "status": "실패" if failed_all else "성공",
        "run_at": started,
        "last_run_at": started,
        "days": days,
        "calls": calls,
        "raw_count": len(raw_items),
        "filtered_count": filtered,
        "kept_count": len(tenders),
        "drops": drops,
        "ids": kept_ids,
        "out_path": out_path,
        "error": " | ".join(errors)[:500],
        "dry_run": bool(dry_run),
    }
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="OCIS 포털 MDB 발주정보 자동 수집기 (stdlib only)")
    ap.add_argument("--days", type=int, default=7, help="최근 며칠 등록분까지 수집할지 (기본 7)")
    ap.add_argument("--dry-run", action="store_true", help="inbox 파일을 쓰지 않고 결과만 출력")
    ap.add_argument("--out", default=None, help="출력 JSON 경로 지정 (기본 DATA_DIR/inbox/ocis_mdb_YYYYMMDD.json)")
    args = ap.parse_args(argv)

    def log(msg):
        sys.stderr.write("[ocis] %s\n" % msg)
        sys.stderr.flush()

    log("수집 시작 (최근 %d일, API %s)" % (args.days, API_URL))
    result = crawl(days=args.days, dry_run=args.dry_run, out_path=args.out, log=log)
    log("완료: raw %d · filtered %d · kept %d · calls %d%s"
        % (result["raw_count"], result["filtered_count"], result["kept_count"], result["calls"],
           (" · 오류: " + result["error"]) if result["error"] else ""))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "성공" else 1


if __name__ == "__main__":
    raise SystemExit(main())
