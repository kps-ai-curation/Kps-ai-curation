# -*- coding: utf-8 -*-
"""UNGM(UN 국제조달시장) 공고 자동 수집기 — Python 표준 라이브러리만 사용.

- 흐름: GET https://www.ungm.org/Public/Notice 로 쿠키·RequestVerificationToken 획득
        → POST https://www.ungm.org/Public/Notice/Search (Title 키워드 5종, 15건/페이지, IsActive=true)
        요청 간 1.5초 간격 — 하루 1회·저빈도 호출.
- 파싱: HTML 조각의 div[role=row][data-noticeid] 행(제목·마감·게시일·기관·유형·참조번호·국가)
- 필터: 마감 전(활성) + 발전·터빈·보일러·발전기·엔진 키워드(태양광·하이브리드·WASH 등 제외) + 제외 국가
- id: ungm-<noticeid>, link: https://www.ungm.org/Public/Notice/<noticeid>
- 출력: DATA_DIR/inbox/ungm_YYYYMMDD.json
"""
import argparse
import datetime
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import crawler_common as cc  # noqa: E402

SOURCE_NAME = "UNGM"
GENERATOR = "fetch_ungm.py"
PORTAL_URL = "https://www.ungm.org/Public/Notice"
SEARCH_URL = "https://www.ungm.org/Public/Notice/Search"
NOTICE_URL = "https://www.ungm.org/Public/Notice/%s"
KEYWORDS = ("turbine", "power plant", "boiler", "generator", "O&M")
PAGE_SIZE = 15
DELAY = 1.5
TIMEOUT = 30

INCLUDE_RE = re.compile(
    r"turbine|boiler|power\s*(?:plant|station|generation)|generator|gas\s*(?:engine|turbine|piston)|"
    r"combined\s*cycle|ccgt|steam|hydropower|hydroelectric|\bhydro\s*(?:power|plant)|thermal|coal|"
    r"electricity\s*generation|grid\s*substation|transformer|power\s*system",
    re.I,
)
EXCLUDE_RE = re.compile(
    r"solar|photovoltaic|\bwind\b|hybrid|battery|e-bus|electric\s*bus|\bWASH\b|hydrolog|water\s*(?:supply|treatment)?|"
    r"wastewater|sewage|irrigation|\broad\b|railway|\bvehicle|\bcar\b|truck|laptop|furniture|cleaning|"
    r"rainwater|borehole|mill\b|trailer|panels|air\s*condition|ambulance|kitchen|\bconsultant\b|individual",
    re.I,
)


def _opener():
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    op.addheaders = [("User-Agent", cc.USER_AGENT), ("Accept-Language", "en")]
    return op


def _get_token(op):
    req = urllib.request.Request(PORTAL_URL, headers={
        "User-Agent": cc.USER_AGENT, "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en"})
    with op.open(req, timeout=TIMEOUT) as resp:
        s = resp.read().decode("utf-8", "replace")
    m = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', s)
    if not m:
        raise ValueError("RequestVerificationToken 을 찾지 못했습니다")
    return m.group(1)


def _search(op, token, keyword):
    body = {"PageIndex": 0, "PageSize": PAGE_SIZE, "Title": keyword, "Description": "", "Reference": "",
            "PublishedFrom": "", "PublishedTo": "", "DeadlineFrom": "", "DeadlineTo": "",
            "Countries": [], "Agencies": [], "UNSPSCs": [], "NoticeTypes": [], "SortField": "Deadline",
            "SortAscending": True, "isPicker": False, "IsSustainable": False, "IsActive": True,
            "NoticeDisplayType": None, "NoticeSearchTotalLabelId": "noticeSearchTotal", "TypeOfCompetitions": []}
    req = urllib.request.Request(SEARCH_URL, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "User-Agent": cc.USER_AGENT, "Content-Type": "application/json; charset=UTF-8",
        "Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest",
        "Referer": PORTAL_URL, "RequestVerificationToken": token})
    with op.open(req, timeout=TIMEOUT) as resp:
        return resp.read().decode("utf-8", "replace")


def _clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_fragment(text):
    out, seen = [], set()
    for block in re.split(r'(?=<div role="row"[^>]*data-noticeid=")', text or "")[1:]:
        m = re.search(r'data-noticeid="(\d+)"', block)
        if not m or m.group(1) in seen:
            continue
        nid = m.group(1)
        t = re.search(r'class="ungm-title[^"]*">\s*(.*?)\s*</span>', block, re.S)
        if not t:
            continue
        seen.add(nid)
        dl = re.search(r"resultInfo1 deadline.*?<span>\s*(.*?)\s*</span>", block, re.S)
        ag = re.search(r'resultAgency">\s*<span>(.*?)</span>', block, re.S)
        nt = re.search(r"<label for=[^>]*>(.*?)</label>", block, re.S)
        ref = re.search(r'data-description="Reference">\s*<span>(.*?)</span>', block, re.S)
        plain = re.findall(r'<div role="cell" class="tableCell">\s*<span>\s*(.*?)\s*</span>\s*</div>', block, re.S)
        pub = _clean(plain[0]) if plain else ""
        country = _clean(plain[-1]) if len(plain) >= 2 else ""
        out.append({"id": nid, "title": _clean(t.group(1)), "deadline_raw": _clean(dl.group(1)) if dl else "",
                    "published": pub, "agency": _clean(ag.group(1)) if ag else "",
                    "notice_type": _clean(nt.group(1)) if nt else "", "reference": _clean(ref.group(1)) if ref else "",
                    "country": country})
    return out


def _parse_date(text):
    m = re.search(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})(?:\s+(\d{2}):(\d{2}))?", text or "")
    if not m:
        return "", ""
    dt = datetime.datetime.strptime("%s-%s-%s" % (m.group(1), m.group(2).title(), m.group(3)), "%d-%b-%Y").date()
    return dt.strftime("%Y-%m-%d"), (m.group(4) or "")


def _type_round(nt):
    t = (nt or "").lower()
    if "invitation to bid" in t or "request for quotation" in t or "request for proposal" in t:
        return "입찰", "open"
    if "expression of interest" in t or t.startswith("request for eoi"):
        return "EOI", "eoi"
    if "general procurement notice" in t or "request for information" in t:
        return "사전공고", "notice"
    return "사업공고", "pipeline"


def _plant_scope(text):
    t = text.lower()
    if "coal" in t:
        plant = "석탄화력"
    elif "hydropower" in t or "hydroelectric" in t or re.search(r"\bhydro\s*(?:power|plant)", t):
        plant = "수력"
    elif "gas turbine" in t or "gas engine" in t or "combined cycle" in t or "ccgt" in t:
        plant = "가스복합"
    elif "turbine" in t or "boiler" in t or "steam" in t or "thermal" in t or "power plant" in t or "power station" in t:
        plant = "화력"
    elif "generator" in t:
        plant = "기타"
    else:
        plant = "기타"
    if "overhaul" in t:
        return plant, "OH", "계획예방정비(OH) 후보"
    if re.search(r"operation\s*(?:and|&)\s*maintenance|\bo&m\b|maintenance", t):
        return plant, "O&M", "정비·O&M 후보"
    if re.search(r"supervision|technical|design|consult", t):
        return plant, "TA", "기술자문·감독(TA) 후보"
    if re.search(r"supply|spare\s*parts|procurement of", t):
        return plant, "부품·자재", "기자재·부품 공급 후보"
    return plant, "기타", "자동수집(검토 필요)"


def _to_tender(row):
    title = row["title"]
    typ, rnd = _type_round(row.get("notice_type"))
    plant, scope, scope_label = _plant_scope(title)
    country_kr, region = cc.map_country(row.get("country"))
    deadline, _ = _parse_date(row.get("deadline_raw"))
    return {
        "id": "ungm-%s" % row["id"], "title": title, "country": country_kr or row.get("country") or "미상", "region": region,
        "plant_type": plant, "scope": scope, "scope_label": scope_label, "type": typ, "round": rnd,
        "deadline": deadline, "buyer": row.get("agency") or "UN",
        "terms": " · ".join([b for b in (row.get("notice_type", ""), ("Ref %s" % row["reference"]) if row.get("reference") else "",
                                         ("게시 %s" % row.get("published", "")) if row.get("published") else "",
                                         ("마감 %s" % row.get("deadline_raw", "")) if row.get("deadline_raw") else "") if b])[:300],
        "eligibility": "UNGM 자동 수집 — UN 등록·세부 참가자격은 UNGM 원문 확인 필요",
        "attachments": "UNGM 공고(Notice %s) — 문서는 UNGM 원문 참조" % row["id"],
        "source": SOURCE_NAME, "link": NOTICE_URL % row["id"],
        "subs": cc.guess_subs(plant, scope, is_pipeline=(rnd != "open")),
        "cnotes": {"plant": plant, "scope": scope_label, "elig": "자동 수집 — 원문 확인 필요"},
        "evidence": cc.make_evidence([
            ("발전원", title, "UNGM 자동 수집 (%s · %s)" % (row.get("agency", ""), row.get("notice_type", ""))),
            ("공고상태", "마감 %s · 게시 %s" % (row.get("deadline_raw", ""), row.get("published", "")), "UNGM 게시·마감"),
        ]),
        "summary": "UNGM 자동 수집(%s · %s · 마감 %s) — 원문 확인 후 판정·근거 보강 필요."
                   % (row.get("agency", ""), row.get("notice_type", ""), deadline or row.get("deadline_raw", "")),
        "fit": "자동수집(검토 대상)",
        "draft": cc.make_draft(title, SOURCE_NAME, "마감 %s · 참가자격 자동 미추출 — UNGM 원문 확인 필요" % (deadline or row.get("deadline_raw", ""))),
    }


def crawl(days=7, dry_run=False, out_path=None, log=None, fragments=None):
    def _log(msg):
        if log:
            log(msg)
    started = cc.now_str()
    today = datetime.date.today().strftime("%Y-%m-%d")
    out_path = out_path or os.path.join(cc.inbox_dir(), "ungm_%s.json" % cc.today_str())
    errors, rows, calls = [], [], 0
    if fragments is None:
        try:
            op = _opener()
            token = _get_token(op)
            calls = 1
            fragments = []
            for kw in KEYWORDS:
                time.sleep(DELAY)
                try:
                    fragments.append(_search(op, token, kw))
                    calls += 1
                    _log("Title='%s' 검색 완료" % kw)
                except Exception as exc:  # noqa: BLE001
                    errors.append("UNGM '%s' 검색 실패: %s" % (kw, exc))
        except Exception as exc:  # noqa: BLE001
            errors.append("UNGM 포털 토큰 취득 실패: %s" % exc)
            fragments = []
    seen = set()
    for frag in fragments:
        for row in parse_fragment(frag):
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            rows.append(row)
    _log("UNGM 활성 공고 파싱: %d건" % len(rows))
    known = cc.load_known(exclude_inbox_file=out_path)
    excl = cc.load_exclude_countries()
    drops = {"not_active": 0, "low_relevance": 0, "excluded_country": 0, "duplicate": 0}
    filtered, tenders, kept_ids = 0, [], []
    for row in rows:
        deadline, _ = _parse_date(row.get("deadline_raw"))
        if deadline and deadline < today:
            drops["not_active"] += 1
            continue
        if not INCLUDE_RE.search(row.get("title", "")) or EXCLUDE_RE.search(row.get("title", "")):
            drops["low_relevance"] += 1
            continue
        country_kr, _ = cc.map_country(row.get("country"))
        if any(c and (c in country_kr) for c in excl):
            drops["excluded_country"] += 1
            continue
        filtered += 1
        t = _to_tender(row)
        if cc.is_known(known, t["id"], t["link"], t["title"]):
            drops["duplicate"] += 1
            continue
        tenders.append(t)
        kept_ids.append(t["id"])
    payload = {"source": SOURCE_NAME, "generator": GENERATOR, "collected_at": cc.now_str(), "days": days,
               "raw_count": len(rows), "filtered_count": filtered, "count": len(tenders), "tenders": tenders}
    if not dry_run:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(out_path + ".tmp", out_path)
    else:
        out_path = ""
    failed = bool(errors) and not rows
    return {"source": SOURCE_NAME, "generator": GENERATOR, "status": "실패" if failed else "성공",
            "run_at": started, "last_run_at": started, "days": days, "calls": calls,
            "raw_count": len(rows), "filtered_count": filtered, "kept_count": len(tenders),
            "drops": drops, "ids": kept_ids, "out_path": out_path,
            "error": " | ".join(errors)[:500], "dry_run": bool(dry_run)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="UNGM 공고 자동 수집기 (stdlib only)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    def log(msg):
        sys.stderr.write("[ungm] %s\n" % msg)
    log("수집 시작 (%s, 키워드 %d종)" % (PORTAL_URL, len(KEYWORDS)))
    res = crawl(days=args.days, dry_run=args.dry_run, out_path=args.out, log=log)
    log("완료: raw %d · filtered %d · kept %d · calls %d%s" % (res["raw_count"], res["filtered_count"], res["kept_count"],
                                                             res["calls"], (" · 오류: " + res["error"]) if res["error"] else ""))
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["status"] == "성공" else 1


if __name__ == "__main__":
    raise SystemExit(main())
