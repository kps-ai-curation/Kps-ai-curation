# -*- coding: utf-8 -*-
"""EDCF(한국수출입은행 대외경제협력기금) 입찰공고 자동 수집기 — Python 표준 라이브러리만 사용.

- 대상: GET https://www.edcfkorea.go.kr/fe/HPHFFE065M01?boardtypeid=162&isIframe=&pagesize=10&currentpage=N
  (정적 HTML, 최신 1~2페이지 = 10건/페이지. 페이지 이동은 currentpage 파라미터)
- 파싱: div.notice-list-item 의 span[title=번호/분류/사업분야/국가/사업명/공고일]
- 필터: 발전·전력·에너지·터빈·보일러·변전·송배전·O&M·타당성 키워드(병원·철도·PMA 등 저관련 제외)
- id: edcf-<boardid>, link: https://www.edcfkorea.go.kr/fe/HPHFFE066M01?boardtypeid=162&boardid=<id>
- 출력: DATA_DIR/inbox/edcf_YYYYMMDD.json
"""
import argparse
import html
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import crawler_common as cc  # noqa: E402

SOURCE_NAME = "EDCF"
GENERATOR = "fetch_edcf.py"
BASE = "https://www.edcfkorea.go.kr"
LIST_URL = BASE + "/fe/HPHFFE065M01?boardtypeid=162&isIframe=&pagesize=10&currentpage=%d"
DETAIL_URL = BASE + "/fe/HPHFFE066M01?boardtypeid=162&boardid=%s"
MAX_PAGES = 2
TIMEOUT = 12
DELAY = 1.0

INCLUDE_RE = re.compile(
    r"발전|전력|에너지|터빈|보일러|변전|송배전|배전|O&M|정비|overhaul|타당성|\bF/S\b|수력|화력|복합화력|열병합|"
    r"신재생|태양광|풍력|그리드|\bEMS\b|전기\b|플랜트|power|energy|boiler|turbine|hydro",
    re.I,
)
EXCLUDE_RE = re.compile(
    r"병원|의료|보건|간호|철도|고속철도|교통|도로|교량|다리|상수도|하수|관개|농업|대학교|평가전문가|"
    r"\bPMA\b|Project Management Advisor|세이프가드|바이옴|유전체|환경사회영향|보육|교육|컨설턴트 입찰",
    re.I,
)


def fetch_html(page, timeout=TIMEOUT, jar=None):
    import http.cookiejar
    jar = jar if jar is not None else CookieJar()
    req = urllib.request.Request(LIST_URL % page, headers={
        "User-Agent": cc.USER_AGENT, "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "ko,en", "Referer": BASE + "/fe/HPHFFE065M01"})
    ops = [urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)),
           urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar),
                                       urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))]
    last = None
    for op in ops:
        try:
            with op.open(req, timeout=timeout) as resp:
                raw = resp.read()
                cs = resp.headers.get_content_charset() or "utf-8"
            return raw.decode(cs, errors="replace")
        except (ssl.SSLCertVerificationError, urllib.error.URLError) as exc:
            # 일부 서버 노드가 중간 인증서를 빠뜨림 → 공개 목록 페이지(무인증·무전송)에 한해 완화 재시도
            if isinstance(getattr(exc, "reason", exc), ssl.SSLCertVerificationError):
                last = exc
                continue
            raise
    raise last


def _span(block, title):
    m = re.search(r'<span[^>]*title="' + title + r'"[^>]*>(.*?)</span>', block, re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip()


def parse_page(text):
    out = []
    for block in re.findall(r'<div class="notice-list-item">(.*?)</div>\s*(?=<div class="notice-list-item">|</div>)',
                            text, re.S):
        m = re.search(r"boardid=(\d+)", block)
        if not m:
            continue
        out.append({
            "id": m.group(1),
            "kind": _span(block, "분류"),
            "field": _span(block, "사업분야"),
            "country": _span(block, "국가"),
            "title": _span(block, "사업명"),
            "date": _span(block, "공고일"),
        })
    return out


def _iso_date(text):
    m = re.search(r"(\d{4})\.(\d{2})\.(\d{2})", text or "")
    return "%s-%s-%s" % m.groups() if m else ""


def _to_tender(row):
    title = row["title"]
    text = " ".join([title, row.get("field", ""), row.get("kind", "")])
    plant = "기타"
    if "수력" in text:
        plant = "수력"
    elif "석탄" in text:
        plant = "석탄화력"
    elif "복합" in text or "가스터빈" in text or "가스터빈" in text:
        plant = "가스복합"
    elif re.search(r"발전|화력|터빈|보일러|전력|에너지", text):
        plant = "화력"
    scope = "기타"
    if "O&M" in text or "정비" in text or "유지관리" in text:
        scope = "O&M"
    elif "타당성" in text or "F/S" in text:
        scope = "TA"
    date = _iso_date(row.get("date"))
    country_kr, region = cc.map_country(row.get("country")) if re.match(r"[A-Za-z]", row.get("country", "")) else (row.get("country", ""), "")
    return {
        "id": "edcf-%s" % row["id"], "title": title, "country": country_kr or "미상", "region": region,
        "plant_type": plant, "scope": scope,
        "scope_label": {"O&M": "정비·O&M 후보", "TA": "타당성조사·기술용역 후보"}.get(scope, "자동수집(검토 필요)"),
        "type": "입찰", "round": "open", "deadline": "", "buyer": "EDCF (한국수출입은행 대외경제협력기금)",
        "terms": " · ".join([b for b in (row.get("kind", ""), row.get("field", ""), ("공고일 %s" % date) if date else "") if b])[:300],
        "eligibility": "EDCF 자동 수집 — 세부 참가자격은 EDCF 원문 공고 확인 필요",
        "attachments": "EDCF 상세 공고(게시물 %s) 참조" % row["id"],
        "source": SOURCE_NAME, "link": DETAIL_URL % row["id"],
        "subs": cc.guess_subs(plant, scope, is_pipeline=False),
        "cnotes": {"plant": plant, "scope": row.get("field", ""), "elig": "자동 수집 — 원문 확인 필요"},
        "evidence": cc.make_evidence([
            ("발전원", title, "EDCF 입찰공고 자동 수집 (%s · %s)" % (row.get("kind", ""), row.get("field", ""))),
        ]),
        "summary": "EDCF 자동 수집(%s · %s) — 원문 확인 후 판정·근거 보강 필요." % (row.get("kind", "공고"), row.get("field", "")),
        "fit": "자동수집(검토 대상)",
        "draft": cc.make_draft(title, SOURCE_NAME, "마감일·참가자격 자동 미추출 — EDCF 원문 확인 필요"),
    }


def crawl(days=7, dry_run=False, out_path=None, log=None, pages_text=None):
    def _log(msg):
        if log:
            log(msg)
    started = cc.now_str()
    out_path = out_path or os.path.join(cc.inbox_dir(), "edcf_%s.json" % cc.today_str())
    errors, rows, calls = [], [], 0
    texts = pages_text if pages_text is not None else []
    if pages_text is None:
        jar = CookieJar()
        for page in range(1, MAX_PAGES + 1):
            if page > 1:
                time.sleep(DELAY)
            calls += 1
            got = None
            last = None
            for attempt in (1, 2, 3):
                try:
                    got = fetch_html(page, jar=jar)
                    break
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    if attempt < 3:
                        time.sleep(1.0)
            if got is not None:
                texts.append(got)
            else:
                errors.append("EDCF page %d 실패: %s" % (page, last))
    seen_ids = set()
    for text in texts:
        for row in parse_page(text):
            if row["id"] in seen_ids:
                continue
            seen_ids.add(row["id"])
            rows.append(row)
    _log("EDCF 공고 파싱: %d건 (요청 %d페이지)" % (len(rows), calls or len(texts)))
    known = cc.load_known(exclude_inbox_file=out_path)
    excl = cc.load_exclude_countries()
    drops = {"low_relevance": 0, "excluded_country": 0, "duplicate": 0}
    filtered, tenders, kept_ids = 0, [], []
    for row in rows:
        text = " ".join([row.get("title", ""), row.get("field", ""), row.get("kind", "")])
        if not INCLUDE_RE.search(text) or EXCLUDE_RE.search(text):
            drops["low_relevance"] += 1
            continue
        country_kr, _ = cc.map_country(row.get("country"))
        if any(c and (c in (country_kr or row.get("country", ""))) for c in excl):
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
    ap = argparse.ArgumentParser(description="EDCF 입찰공고 자동 수집기 (stdlib only)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    def log(msg):
        sys.stderr.write("[edcf] %s\n" % msg)
    log("수집 시작 (%s, 최대 %d페이지)" % (LIST_URL % 1, MAX_PAGES))
    res = crawl(days=args.days, dry_run=args.dry_run, out_path=args.out, log=log)
    log("완료: raw %d · filtered %d · kept %d%s" % (res["raw_count"], res["filtered_count"], res["kept_count"],
                                                   (" · 오류: " + res["error"]) if res["error"] else ""))
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["status"] == "성공" else 1


if __name__ == "__main__":
    raise SystemExit(main())
