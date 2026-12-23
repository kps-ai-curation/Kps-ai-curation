# -*- coding: utf-8 -*-
"""EBRD ECEPP(유럽부흥개발은행 조달포털) 공고 자동 수집기 — Python 표준 라이브러리만 사용.

- 대상: https://ecepp.ebrd.com/delta/noticeSearch.html?locale=en (정적 HTML, #noticeResultsTable)
  robots.txt 전체 허용. 1회 GET 요청으로 서버렌더 테이블 전체(약 4MB)를 파싱한다.
- 필터: 마감 전·진행 중(Current State=Open 또는 마감일 미경과) + 최근 General Procurement Notice
  + 화력·발전·지역난방·보일러·터빈·O&M 키워드. 송배전·신재생·용수 등 저관련 공고 제외,
  컨설팅(PIU 지원·모니터링 등)은 기술·엔지니어링 키워드가 있을 때만 유지.
- 증분: 기존 수집분(ID·URL·제목) 중복 제외, 제외 국가(기본 시리아·이라크) 제외.
- id: ebrd-<displayNoticeId>, link: https://ecepp.ebrd.com/delta/viewNotice.html?displayNoticeId=<id>
- 출력: DATA_DIR/inbox/ebrd_ecepp_YYYYMMDD.json  (collect.py inbox/*.json 계약 스키마)
- 결과: 표준출력(JSON 1줄) — status, raw_count, filtered_count, kept_count, error …

사용 예
  python3 fetch_ebrd_ecepp.py               # 1회 요청 → inbox/ebrd_ecepp_YYYYMMDD.json
  python3 fetch_ebrd_ecepp.py --days 7 --dry-run
"""
import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import crawler_common as cc  # noqa: E402

SOURCE_NAME = "EBRD ECEPP"
GENERATOR = "fetch_ebrd_ecepp.py"
SEARCH_URL = "https://ecepp.ebrd.com/delta/noticeSearch.html?locale=en"
NOTICE_URL = "https://ecepp.ebrd.com/delta/viewNotice.html?displayNoticeId=%s"
TIMEOUT = 30

INCLUDE_RE = re.compile(
    r"thermal|power\s*(?:plant|station|generation)|turbine|boiler|district\s*heating|\bDH\b|"
    r"\bO&M\b|operation\s*(?:and|&)\s*maintenance|combined\s*cycle|ccgt|\bCHP\b|cogeneration|"
    r"gas\s*(?:engine|piston|turbine|fired)|coal|biomass|heating\s*(?:plant|network|system|facilit)|"
    r"hydropower|hydro\s*power|\bHPP\b|generator",
    re.I,
)
EXCLUDE_RE = re.compile(
    r"transmission|distribution|substation|solar|photovoltaic|\bwind\b|battery|e-bus|electric\s*bus|"
    r"water\s*(?:supply|reservoir|treatment)|wastewater|sewage|irrigation|\broad\b|railway|rail\b|"
    r"airport|\bport\b|hospital|school|smart\s*meter|metering|parking",
    re.I,
)
TECH_RE = re.compile(
    r"technical|engineering|feasibility|design|supervision|owner'?s\s+engineer|technical\s+assistance",
    re.I,
)


# ---------------------------------------------------------------------------
# HTML 파서 — #noticeResultsTable 의 <tr>/<td> 만 수집
# ---------------------------------------------------------------------------
class _NoticeTableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self._in_table = False
        self._table_done = False
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        if self._table_done:
            return
        if tag == "table":
            attr = dict(attrs)
            if attr.get("id") == "noticeResultsTable":
                self._in_table = True
            return
        if not self._in_table:
            return
        if tag == "tr":
            self._row = []
        elif tag == "td" and self._row is not None:
            self._cell = {"parts": [], "href": ""}
        elif tag == "a" and self._cell is not None and not self._cell["href"]:
            href = dict(attrs).get("href") or ""
            if "displayNoticeId=" in href:
                self._cell["href"] = href

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["parts"].append(data)

    def handle_endtag(self, tag):
        if self._table_done or not self._in_table:
            return
        if tag == "td" and self._cell is not None and self._row is not None:
            text = re.sub(r"\s+", " ", "".join(self._cell["parts"])).strip()
            self._row.append((text, self._cell["href"]))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if len(self._row) >= 10:
                self.rows.append(self._row)
            self._row = None
        elif tag == "table":
            self._in_table = False
            self._table_done = True


def parse_table(html):
    """HTML → 공고 행 목록(dict). displayNoticeId 가 있는 행만."""
    parser = _NoticeTableParser()
    parser.feed(html)
    parser.close()
    out = []
    for cells in parser.rows:
        texts = [c[0] for c in cells]
        href = cells[0][1]
        m = re.search(r"displayNoticeId=(\d+)", href or "")
        if not m:
            continue
        meta_raw = texts[9].strip()
        if meta_raw.startswith("[") and meta_raw.endswith("]"):
            meta_raw = meta_raw[1:-1]
        meta = [x.strip() for x in meta_raw.split(",")]
        out.append({
            "id": m.group(1),
            "title": texts[0],
            "notice_type": texts[1],
            "exercise": texts[2],
            "published": texts[3],
            "closing": texts[4],
            "state": texts[5],
            "pub_date": texts[6],
            "pub_sort": texts[7],
            "close_sort": texts[8],
            "meta_raw": meta_raw,
            "meta": meta,
        })
    return out


# ---------------------------------------------------------------------------
# 변환 도우미
# ---------------------------------------------------------------------------
def _dmy_to_iso(text):
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})", text or "")
    if not m:
        return ""
    return "%s-%s-%s" % (m.group(3), m.group(2), m.group(1))


def _meta_get(row, back_idx, default=""):
    meta = row.get("meta") or []
    if len(meta) >= abs(back_idx) and len(meta) >= 8:
        val = meta[back_idx]
        if val:
            return val
    return default


def _row_country(row):
    meta = row.get("meta") or []
    if len(meta) >= 8 and meta[2]:
        return meta[2]
    title = row.get("title") or ""
    if ":" in title:
        return title.split(":", 1)[0].strip()
    return ""


def _plant_type(text):
    t = text.lower()
    if "coal" in t:
        return "석탄화력"
    if "combined cycle" in t or "ccgt" in t or "gas turbine" in t or "gas engine" in t or "gas piston" in t:
        return "가스복합"
    if "hydropower" in t or "hydro power" in t or "hydroelectric" in t or re.search(r"\bhpps?\b", t):
        return "수력"
    if "district heating" in t or "boiler" in t or "heating plant" in t or "chp" in t or "cogeneration" in t:
        return "열병합"
    if "thermal" in t:
        return "화력"
    return "기타"


def _scope_and_label(row, text, head_text):
    t = text.lower()
    h = head_text.lower()
    category = _meta_get(row, -5, "").lower()
    if re.search(r"overhaul", h):
        return "OH", "계획예방정비(OH) 후보"
    if re.search(r"operation\s*(?:and|&)\s*maintenance|\bo&m\b|maintenance", h + " " + t):
        return "O&M", "정비·O&M 후보"
    if category.startswith("consult"):
        return "TA", "기술자문(TA) 후보"
    if category.startswith("goods"):
        label = "수력 터빈·발전기 공급" if ("hydropower" in t or "hydro power" in t or re.search(r"\bhpps?\b", t)) else "기자재 공급 후보"
        return "부품·자재", label
    if "district heating" in t and category.startswith("works"):
        return "성능개선", "지역난방 설비 개선공사"
    if re.search(r"upgrade|rehabilitation|reconstruction|modernization|refurbish", h):
        return "성능개선", "성능개선·복구 후보"
    if category.startswith("works") or "construction" in h:
        return "시공", "시공(Works) 후보"
    return "기타", "자동수집(검토 필요)"


def _type_round(row):
    nt = (row.get("notice_type") or "").lower()
    state = (row.get("state") or "").lower()
    if "invitation for tenders" in nt or "invitation for prequalification" in nt:
        return "입찰", ("open" if state == "open" else "notice")
    if "request for proposals" in nt:
        return "RFP", ("open" if state == "open" else "notice")
    if "expression" in nt and "interest" in nt:
        return "EOI", "eoi"
    if "general procurement notice" in nt:
        return "사전공고", "notice"
    if "contract award" in nt or "shortlist" in nt or "addendum" in nt or "prequalified" in nt:
        return "사업공고", "pipeline"
    return ("입찰", "open") if state == "open" else ("사업공고", "pipeline")


def _to_tender(row):
    nid = row["id"]
    title = row.get("title") or ""
    head_text = " ".join([title, row.get("exercise") or ""])
    text = " ".join([head_text, row.get("meta_raw") or ""])
    country_kr, region = cc.map_country(_row_country(row))
    typ, rnd = _type_round(row)
    plant = _plant_type(text)
    scope, scope_label = _scope_and_label(row, text, head_text)
    deadline = _dmy_to_iso(row.get("closing") or "")
    buyer = _meta_get(row, -3, "EBRD") or "EBRD"
    project = (row.get("meta") or [""])[0] if row.get("meta") else ""
    ref = _meta_get(row, -6, "")
    category = _meta_get(row, -5, "")
    method = _meta_get(row, -4, "")
    sector = _meta_get(row, -2, "")
    subs = cc.guess_subs(plant, scope, is_pipeline=(rnd != "open"))
    terms_bits = [
        ("프로젝트: %s" % project) if project else "",
        ("Ref %s" % ref) if ref else "",
        category,
        method,
        ("Sector: %s" % sector) if sector else "",
    ]
    closing_txt = row.get("closing") or "N/A"
    return {
        "id": "ebrd-%s" % nid,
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
        "terms": " · ".join([b for b in terms_bits if b])[:300],
        "eligibility": "EBRD ECEPP 자동 수집 — 세부 참가자격은 ECEPP 원문 공고에서 확인 필요",
        "attachments": "EBRD ECEPP 공고(displayNoticeId=%s) — 입찰서류는 ECEPP 등록 후 열람" % nid,
        "source": SOURCE_NAME,
        "link": NOTICE_URL % nid,
        "subs": subs,
        "cnotes": {
            "plant": plant,
            "scope": scope_label,
            "elig": "자동 수집 — ECEPP 원문 확인 필요",
        },
        "evidence": cc.make_evidence([
            ("발전원", title, "EBRD ECEPP 자동 수집 (%s · %s)" % (row.get("notice_type") or "", row.get("state") or "")),
            ("역무", row.get("meta_raw") or title, "게시 %s · 마감 %s" % (row.get("pub_date") or "", closing_txt)),
        ]),
        "summary": "EBRD ECEPP 자동 수집(%s · 마감 %s) — 원문 확인 후 판정·근거 보강 필요."
                   % (row.get("notice_type") or "공고", closing_txt),
        "fit": "자동수집(검토 대상)",
        "draft": cc.make_draft(title, SOURCE_NAME, "마감 %s · 참가자격 자동 미추출 — ECEPP 원문 확인 필요" % closing_txt),
    }


# ---------------------------------------------------------------------------
# 수집
# ---------------------------------------------------------------------------
def fetch_html(timeout=TIMEOUT):
    req = urllib.request.Request(
        SEARCH_URL,
        headers={
            "User-Agent": cc.USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


def crawl(days=7, dry_run=False, out_path=None, log=None, html=None):
    def _log(msg):
        if log:
            log(msg)

    started = cc.now_str()
    now = datetime.datetime.now()
    today_key = now.strftime("%Y%m%d%H%M")
    cutoff_date = (now - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    out_path = out_path or os.path.join(cc.inbox_dir(), "ebrd_ecepp_%s.json" % cc.today_str())

    errors = []
    rows = []
    if html is None:
        try:
            html = fetch_html()
            _log("공고 목록 1회 요청 완료 (%d bytes)" % len(html.encode("utf-8", "ignore")))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            errors.append("ECEPP 요청 실패: %s" % exc)
            html = ""
    if html:
        try:
            rows = parse_table(html)
            _log("테이블 행 파싱 완료: %d건" % len(rows))
        except Exception as exc:  # noqa: BLE001
            errors.append("테이블 파싱 실패: %s" % exc)

    known = cc.load_known(exclude_inbox_file=out_path)
    exclude_countries = cc.load_exclude_countries()

    drops = {"not_active": 0, "low_relevance": 0, "consultant": 0, "excluded_country": 0, "duplicate": 0}
    filtered = 0
    tenders = []
    kept_ids = []

    for row in rows:
        state = (row.get("state") or "").strip().lower()
        notice_type = (row.get("notice_type") or "").lower()
        close_sort = row.get("close_sort") or ""
        is_open = (state == "open") or (close_sort and close_sort >= today_key)
        is_gpn = ("general procurement notice" in notice_type)
        pub_iso = _dmy_to_iso(row.get("pub_date") or "")
        is_recent_gpn = is_gpn and pub_iso and pub_iso >= cutoff_date
        if not (is_open or is_recent_gpn):
            drops["not_active"] += 1
            continue

        text = " ".join([row.get("title") or "", row.get("exercise") or "", row.get("meta_raw") or ""])
        if not INCLUDE_RE.search(text) or EXCLUDE_RE.search(text):
            drops["low_relevance"] += 1
            continue
        category = _meta_get(row, -5, "").lower()
        if category.startswith("consult") and not TECH_RE.search(" ".join([row.get("title") or "", row.get("exercise") or ""])):
            drops["consultant"] += 1
            continue

        country_kr, _region = cc.map_country(_row_country(row))
        if any(c and (c in country_kr) for c in exclude_countries):
            drops["excluded_country"] += 1
            continue
        filtered += 1

        tid = "ebrd-%s" % row["id"]
        link = NOTICE_URL % row["id"]
        dup = cc.is_known(known, tid, link, row.get("title") or "")
        if dup:
            drops["duplicate"] += 1
            continue

        tenders.append(_to_tender(row))
        kept_ids.append(tid)

    out_payload = {
        "source": SOURCE_NAME,
        "generator": GENERATOR,
        "collected_at": cc.now_str(),
        "days": days,
        "search_url": SEARCH_URL,
        "raw_count": len(rows),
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

    failed = bool(errors) and not rows
    result = {
        "source": SOURCE_NAME,
        "generator": GENERATOR,
        "status": "실패" if failed else "성공",
        "run_at": started,
        "last_run_at": started,
        "days": days,
        "calls": 1 if html is not None else 0,
        "raw_count": len(rows),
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
    ap = argparse.ArgumentParser(description="EBRD ECEPP 공고 자동 수집기 (stdlib only)")
    ap.add_argument("--days", type=int, default=7, help="최근 GPN 게시분 기준 일수 (기본 7)")
    ap.add_argument("--dry-run", action="store_true", help="inbox 파일을 쓰지 않고 결과만 출력")
    ap.add_argument("--out", default=None, help="출력 JSON 경로 지정 (기본 DATA_DIR/inbox/ebrd_ecepp_YYYYMMDD.json)")
    args = ap.parse_args(argv)

    def log(msg):
        sys.stderr.write("[ebrd] %s\n" % msg)
        sys.stderr.flush()

    log("수집 시작 (%s, 최근 %d일)" % (SEARCH_URL, args.days))
    result = crawl(days=args.days, dry_run=args.dry_run, out_path=args.out, log=log)
    log("완료: raw %d · filtered %d · kept %d%s"
        % (result["raw_count"], result["filtered_count"], result["kept_count"],
           (" · 오류: " + result["error"]) if result["error"] else ""))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "성공" else 1


if __name__ == "__main__":
    raise SystemExit(main())
