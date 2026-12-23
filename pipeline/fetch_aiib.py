# -*- coding: utf-8 -*-
"""AIIB 조달정보 자동 수집기 — Python 표준 라이브러리만 사용.

- 대상: GET https://www.aiib.org/en/opportunities/business/project-procurement/_common/ppo-data-all.js
  (약 456KB, `var ppoData = [ {id:"Dec 23 , 2026", cd, mb, pj, ds, cr, sd, pc, st, ct, tp, dc}, ... ]`)
- 필터: Energy 섹터 + 최근 --days일 게시분 + 발전·터빈·수력·O&M 키워드(INCLUDE/NOT EXCLUDE) + 제외 국가.
- id: aiib-<해시 10자>, link: https://www.aiib.org + dc(문서 경로) 또는 목록 페이지.
- 출력: DATA_DIR/inbox/aiib_YYYYMMDD.json
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import crawler_common as cc  # noqa: E402

SOURCE_NAME = "AIIB"
GENERATOR = "fetch_aiib.py"
DATA_URL = "https://www.aiib.org/en/opportunities/business/project-procurement/_common/ppo-data-all.js"
LIST_URL = "https://www.aiib.org/en/opportunities/business/project-procurement/list.html"
SITE = "https://www.aiib.org"
TIMEOUT = 30

INCLUDE_RE = re.compile(
    r"hydro|turbine|boiler|\bO&M\b|operation\s*(?:and|&)\s*maintenance|overhaul|combined\s*cycle|ccgt|"
    r"power\s*(?:plant|station|generation)|thermal|gas\s*(?:engine|turbine|piston|fired)|coal|"
    r"generator|steam\s*turbine|electricity\s*generation|power\s*sector|grid\s*scale\s*battery",
    re.I,
)
EXCLUDE_RE = re.compile(
    r"transmission|distribution|substation|solar|photovoltaic|\bwind\b|battery|e-bus|electric\s*bus|"
    r"water\s*(?:supply|reservoir|treatment)|wastewater|sewage|irrigation|\broad\b|railway|rail\b|"
    r"airport|\bport\b|hospital|school|smart\s*meter|metering|audit|road\b",
    re.I,
)


def fetch_js(timeout=TIMEOUT):
    req = urllib.request.Request(DATA_URL, headers={
        "User-Agent": cc.USER_AGENT, "Accept": "application/javascript,*/*",
        "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_ppo(text):
    """관대한 파서 — 값 안의 이스케이프되지 않은 따옴표(예: "Ch":)가 일부 있어 레코드 단위로 키 경계 분할."""
    body = text[text.index("[") + 1:text.rindex("]")]
    norm = re.sub(r"\}\s*,\s*\{id:\"", "}\x00{id:\"", body)
    out = []
    for chunk in norm.split("\x00"):
        chunk = chunk.strip()
        if not chunk.startswith("{id:\""):
            continue
        parts = re.split(r',(cd|mb|pj|ds|cr|sd|pc|st|ct|tp|dc):"', chunk)
        rec = {"id": parts[0][len("{id:\""):].rstrip('"')}
        for i in range(1, len(parts), 2):
            rec[parts[i]] = parts[i + 1].rstrip("}").rstrip('"')
        out.append(rec)
    return out


def _pdate(text):
    t = re.sub(r"\s+", " ", (text or "").replace(",", " , ")).strip()
    for fmt in ("%b %d , %Y", "%B %d , %Y"):
        try:
            return datetime.datetime.strptime(t, fmt).date()
        except ValueError:
            pass
    return None


def _type_round(tp):
    t = (tp or "").lower()
    if "invitation for tenders" in t or "specific procurement notice" in t or "pre-qualification" in t:
        return "입찰", "open"
    if "expression of interest" in t or "eoi" in t:
        return "EOI", "eoi"
    if "general procurement notice" in t:
        return "사전공고", "notice"
    return "사업공고", "pipeline"


def _plant(text):
    t = text.lower()
    if "coal" in t:
        return "석탄화력"
    if "hydro" in t:
        return "수력"
    if "combined cycle" in t or "gas turbine" in t or "gas engine" in t:
        return "가스복합"
    if "turbine" in t or "boiler" in t or "thermal" in t or "power plant" in t or "power station" in t:
        return "화력"
    return "기타"


def _scope(text):
    t = text.lower()
    if "overhaul" in t:
        return "OH", "계획예방정비(OH) 후보"
    if re.search(r"operation\s*(?:and|&)\s*maintenance|\bo&m\b|maintenance", t):
        return "O&M", "정비·O&M 후보"
    if re.search(r"technical|supervision|design|consult", t):
        return "TA", "기술자문(TA) 후보"
    return "기타", "자동수집(검토 필요)"


def _to_tender(rec):
    title = (rec.get("pj") or "AIIB").strip()
    ds = (rec.get("ds") or "").strip()
    if ds:
        title = "%s — %s" % (title, ds[:90])
    text = " ".join([title, rec.get("ds") or "", rec.get("tp") or ""])
    typ, rnd = _type_round(rec.get("tp"))
    plant = _plant(text)
    scope, scope_label = _scope(text)
    country_kr, region = cc.map_country(rec.get("mb"))
    dc = (rec.get("dc") or "").strip()
    link = (SITE + dc) if dc.startswith("/") else LIST_URL
    key = hashlib.md5(("|".join([rec.get("id", ""), rec.get("pj", ""), rec.get("tp", ""), dc])).encode()).hexdigest()[:10]
    buyer = "Asian Infrastructure Investment Bank (AIIB)"
    terms = " · ".join([b for b in (rec.get("st", "").strip(), rec.get("ct", "").strip(), rec.get("tp", "").strip(),
                                    ("게시 %s" % rec.get("id", "").strip())) if b])
    return {
        "id": "aiib-%s" % key, "title": title, "country": country_kr or "미상", "region": region,
        "plant_type": plant, "scope": scope, "scope_label": scope_label, "type": typ, "round": rnd,
        "deadline": "", "buyer": buyer, "terms": terms[:300],
        "eligibility": "AIIB 자동 수집 — 세부 참가자격은 AIIB 원문 확인 필요",
        "attachments": "AIIB 공고·문서 링크 참조",
        "source": SOURCE_NAME, "link": link,
        "subs": cc.guess_subs(plant, scope, is_pipeline=(rnd != "open")),
        "cnotes": {"plant": plant, "scope": scope_label, "elig": "자동 수집 — 원문 확인 필요"},
        "evidence": cc.make_evidence([
            ("발전원", title, "AIIB ppo-data 자동 수집 (%s · %s)" % (rec.get("st", ""), rec.get("tp", ""))),
            ("공고상태", rec.get("id", ""), "AIIB 게시일"),
        ]),
        "summary": "AIIB 자동 수집(%s · %s) — 원문 확인 후 판정·근거 보강 필요." % (rec.get("tp", "공고"), rec.get("id", "")),
        "fit": "자동수집(검토 대상)",
        "draft": cc.make_draft(title, SOURCE_NAME, "마감일·참가자격 자동 미추출 — AIIB 원문 확인 필요"),
    }


def crawl(days=7, dry_run=False, out_path=None, log=None, raw_text=None):
    def _log(msg):
        if log:
            log(msg)
    started = cc.now_str()
    cutoff = datetime.datetime.now().date() - datetime.timedelta(days=days)
    out_path = out_path or os.path.join(cc.inbox_dir(), "aiib_%s.json" % cc.today_str())
    errors, rows, calls = [], [], 0
    try:
        text = raw_text if raw_text is not None else fetch_js()
        calls = 0 if raw_text is not None else 1
        rows = parse_ppo(text)
        _log("ppo-data 파싱: %d건" % len(rows))
    except Exception as exc:  # noqa: BLE001
        errors.append("AIIB 요청·파싱 실패: %s" % exc)
    known = cc.load_known(exclude_inbox_file=out_path)
    excl = cc.load_exclude_countries()
    drops = {"non_energy": 0, "old": 0, "low_relevance": 0, "excluded_country": 0, "duplicate": 0}
    filtered, tenders, kept_ids = 0, [], []
    for rec in rows:
        if (rec.get("st") or "").strip().lower() != "energy":
            drops["non_energy"] += 1
            continue
        d = _pdate(rec.get("id"))
        if d is not None and d < cutoff:
            drops["old"] += 1
            continue
        text = " ".join([rec.get("pj") or "", rec.get("ds") or "", rec.get("tp") or ""])
        if not INCLUDE_RE.search(text) or EXCLUDE_RE.search(text):
            drops["low_relevance"] += 1
            continue
        country_kr, _ = cc.map_country(rec.get("mb"))
        if any(c and (c in country_kr) for c in excl):
            drops["excluded_country"] += 1
            continue
        filtered += 1
        t = _to_tender(rec)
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
    ap = argparse.ArgumentParser(description="AIIB 조달정보 자동 수집기 (stdlib only)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    def log(msg):
        sys.stderr.write("[aiib] %s\n" % msg)
    log("수집 시작 (%s, 최근 %d일)" % (DATA_URL, args.days))
    res = crawl(days=args.days, dry_run=args.dry_run, out_path=args.out, log=log)
    log("완료: raw %d · filtered %d · kept %d%s" % (res["raw_count"], res["filtered_count"], res["kept_count"],
                                                   (" · 오류: " + res["error"]) if res["error"] else ""))
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["status"] == "성공" else 1


if __name__ == "__main__":
    raise SystemExit(main())
