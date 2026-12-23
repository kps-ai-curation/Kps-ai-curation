# -*- coding: utf-8 -*-
"""대한민국 ODA 입찰정보 자동 수집기 — Python 표준 라이브러리만 사용.

- 대상: GET https://www.odakorea.go.kr/kor/bbs/calBbsList?bbs_id=kor_007 (1페이지, 정적 HTML)
- 파싱: goDetail('<postSeq>') 행의 제목·기관·기간(YYYY.MM.DD ~ YYYY.MM.DD)
- 필터: 공고기간 진행 중(마감일 >= 오늘) + 발전·전력·에너지·O&M·타당성 키워드
- id: oda-<postSeq>, link: .../calBbsList?bbs_id=kor_007&postSeq=<id> (상세는 POST 레이어)
- 출력: DATA_DIR/inbox/oda_YYYYMMDD.json
"""
import argparse
import datetime
import html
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

SOURCE_NAME = "ODA"
GENERATOR = "fetch_oda.py"
LIST_URL = "https://www.odakorea.go.kr/kor/bbs/calBbsList?bbs_id=kor_007"
LINK_URL = LIST_URL + "&postSeq=%s"
TIMEOUT = 12

INCLUDE_RE = re.compile(
    r"발전|전력|에너지|터빈|보일러|변전|송배전|배전|O&M|정비|overhaul|타당성|수력|화력|복합화력|열병합|"
    r"그리드|\bEMS\b|신재생|플랜트|power|energy|boiler|turbine|hydro",
    re.I,
)
EXCLUDE_RE = re.compile(
    r"병원|의료|보건|간호|철도|고속철도|교통|도로|교량|다리|상수도|하수|관개|농업|대학교|평가전문가|"
    r"세이프가드|국가유산|백서|챌린지|태양광|전기차|연수|기자재|디지털|포렌식|도서관|물재해|해양|농촌|"
    r"O&M|운영|유지관리|자체평가|종료평가|중간평가|사후평가|연구|기획\s*용역|컨설팅",
    re.I,
)

# 한국어 국가명 → (표준명, 권역) — 제목에서 탐지
KO_COUNTRIES = {
    "키르기즈": ("키르기즈스탄", "중앙아시아"), "키르키즈": ("키르기즈스탄", "중앙아시아"),
    "인도네시아": ("인도네시아", "아시아"), "필리핀": ("필리핀", "아시아"), "베트남": ("베트남", "아시아"),
    "캄보디아": ("캄보디아", "아시아"), "우즈베키스탄": ("우즈베키스탄", "중앙아시아"), "우즈벡": ("우즈베키스탄", "중앙아시아"),
    "몽골": ("몽골", "아시아"), "라오스": ("라오스", "아시아"), "네팔": ("네팔", "아시아"),
    "방글라데시": ("방글라데시", "아시아"), "스리랑카": ("스리랑카", "아시아"), "인도": ("인도", "아시아"),
    "파키스탄": ("파키스탄", "아시아"), "태국": ("태국", "아시아"), "미얀마": ("미얀마", "아시아"),
    "카자흐스탄": ("카자흐스탄", "중앙아시아"), "아제르바이잔": ("아제르바이잔", "중앙아시아"),
    "조지아": ("조지아", "중앙아시아"), "타지키스탄": ("타지키스탄", "중앙아시아"), "투르크메니스탄": ("투르크메니스탄", "중앙아시아"),
    "이집트": ("이집트", "아프리카"), "에티오피아": ("에티오피아", "아프리카"), "케냐": ("케냐", "아프리카"),
    "탄자니아": ("탄자니아", "아프리카"), "우간다": ("우간다", "아프리카"), "르완다": ("르완다", "아프리카"),
    "가나": ("가나", "아프리카"), "세네갈": ("세네갈", "아프리카"), "모잠비크": ("모잠비크", "아프리카"),
    "잠비아": ("잠비아", "아프리카"), "나미비아": ("나미비아", "아프리카"), "보츠와나": ("보츠와나", "아프리카"),
    "짐바브웨": ("짐바브웨", "아프리카"), "남아프리카": ("남아프리카공화국", "아프리카"), "나이지리아": ("나이지리아", "아프리카"),
    "볼리비아": ("볼리비아", "중남미"), "페루": ("페루", "중남미"), "콜롬비아": ("콜롬비아", "중남미"),
    "파라과이": ("파라과이", "중남미"), "도미니카": ("도미니카공화국", "중남미"), "과테말라": ("과테말라", "중남미"),
    "엘살바도르": ("엘살바도르", "중남미"), "온두라스": ("온두라스", "중남미"), "에콰도르": ("에콰도르", "중남미"),
    "브라질": ("브라질", "중남미"), "아르헨티나": ("아르헨티나", "중남미"), "칠레": ("칠레", "중남미"),
    "파나마": ("파나마", "중남미"), "코스타리카": ("코스타리카", "중남미"), "자메이카": ("자메이카", "중남미"),
    "피지": ("피지", "오세아니아"), "파푸아뉴기니": ("파푸아뉴기니", "오세아니아"), "사모아": ("사모아", "오세아니아"),
    "동티모르": ("동티모르", "아시아"), "몰디브": ("몰디브", "아시아"), "부탄": ("부탄", "아시아"),
    "아프가니스탄": ("아프가니스탄", "아시아"), "이라크": ("이라크", "중동"), "시리아": ("시리아", "중동"),
    "요르단": ("요르단", "중동"), "예멘": ("예멘", "중동"), "레바논": ("레바논", "중동"), "팔레스타인": ("팔레스타인", "중동"),
    "우크라이나": ("우크라이나", "유럽"), "몰도바": ("몰도바", "유럽"),
}


def fetch_html(timeout=TIMEOUT):
    req = urllib.request.Request(LIST_URL, headers={
        "User-Agent": cc.USER_AGENT, "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "ko,en"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        cs = resp.headers.get_content_charset() or "utf-8"
    return raw.decode(cs, errors="replace")


def parse_page(text):
    rows, seen = [], set()
    for block in re.split(r"<tr", text):
        m = re.search(r"goDetail\('(\d+)'\)", block)
        if not m or m.group(1) in seen:
            continue
        seq = m.group(1)
        t = re.search(r"goDetail\('" + seq + r"'\)[^>]*>(.*?)</a>", block, re.S)
        if not t:
            continue
        title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t.group(1)))).strip()
        ag = re.search(r'<p class="breakAll">(.*?)</p>', block, re.S)
        period = re.search(r"(\d{4}\.\d{2}\.\d{2})\s*~\s*(\d{4}\.\d{2}\.\d{2})", block)
        seen.add(seq)
        rows.append({
            "id": seq, "title": title,
            "agency": re.sub(r"\s+", " ", html.unescape(ag.group(1))).strip() if ag else "",
            "start": period.group(1).replace(".", "-") if period else "",
            "end": period.group(2).replace(".", "-") if period else "",
        })
    return rows


def _country(title):
    for key, val in KO_COUNTRIES.items():
        if key in title:
            return val
    return ("미상", "")


def _to_tender(row):
    title = row["title"]
    plant = "기타"
    if "수력" in title:
        plant = "수력"
    elif "석탄" in title:
        plant = "석탄화력"
    elif re.search(r"복합|가스터빈", title):
        plant = "가스복합"
    elif re.search(r"발전|화력|터빈|보일러|전력|에너지|그리드|\bEMS\b", title):
        plant = "화력"
    scope = "O&M" if re.search(r"O&M|정비|유지관리", title) else ("TA" if re.search(r"타당성|조사|기술지원", title) else "기타")
    country_kr, region = _country(title)
    return {
        "id": "oda-%s" % row["id"], "title": title, "country": country_kr, "region": region,
        "plant_type": plant, "scope": scope,
        "scope_label": {"O&M": "정비·O&M 후보", "TA": "타당성조사·기술용역 후보"}.get(scope, "자동수집(검토 필요)"),
        "type": "입찰", "round": "open", "deadline": row.get("end", ""),
        "buyer": row.get("agency") or "대한민국 ODA (odakorea.go.kr)",
        "terms": " · ".join([b for b in ("ODA 입찰정보", ("공고기간 %s ~ %s" % (row.get("start", ""), row.get("end", ""))) if row.get("end") else "") if b])[:300],
        "eligibility": "ODA 자동 수집 — 세부 참가자격은 ODA 원문 공고 확인 필요",
        "attachments": "ODA 입찰정보 상세(게시물 %s) 참조" % row["id"],
        "source": SOURCE_NAME, "link": LINK_URL % row["id"],
        "subs": cc.guess_subs(plant, scope, is_pipeline=False),
        "cnotes": {"plant": plant, "scope": row.get("agency", ""), "elig": "자동 수집 — 원문 확인 필요"},
        "evidence": cc.make_evidence([
            ("발전원", title, "ODA 입찰정보 자동 수집 (기관 %s)" % row.get("agency", "")),
            ("공고상태", "공고기간 %s ~ %s" % (row.get("start", ""), row.get("end", "")), "ODA 게시 기간"),
        ]),
        "summary": "ODA 자동 수집(%s · 마감 %s) — 원문 확인 후 판정·근거 보강 필요." % (row.get("agency", "공고"), row.get("end", "")),
        "fit": "자동수집(검토 대상)",
        "draft": cc.make_draft(title, SOURCE_NAME, "마감 %s · 참가자격 자동 미추출 — ODA 원문 확인 필요" % row.get("end", "")),
    }


def crawl(days=7, dry_run=False, out_path=None, log=None, raw_html=None):
    def _log(msg):
        if log:
            log(msg)
    started = cc.now_str()
    out_path = out_path or os.path.join(cc.inbox_dir(), "oda_%s.json" % cc.today_str())
    today = datetime.date.today().strftime("%Y-%m-%d")
    errors, rows, calls = [], [], 0
    try:
        text = raw_html if raw_html is not None else fetch_html()
        calls = 0 if raw_html is not None else 1
        rows = parse_page(text)
        _log("ODA 입찰정보 파싱: %d건" % len(rows))
    except Exception as exc:  # noqa: BLE001
        errors.append("ODA 요청·파싱 실패: %s" % exc)
    known = cc.load_known(exclude_inbox_file=out_path)
    excl = cc.load_exclude_countries()
    drops = {"not_active": 0, "low_relevance": 0, "excluded_country": 0, "duplicate": 0}
    filtered, tenders, kept_ids = 0, [], []
    for row in rows:
        if row.get("end") and row["end"] < today:
            drops["not_active"] += 1
            continue
        if not INCLUDE_RE.search(row.get("title", "")) or EXCLUDE_RE.search(row.get("title", "")):
            drops["low_relevance"] += 1
            continue
        country_kr, _ = _country(row.get("title", ""))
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
    ap = argparse.ArgumentParser(description="대한민국 ODA 입찰정보 자동 수집기 (stdlib only)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    def log(msg):
        sys.stderr.write("[oda] %s\n" % msg)
    log("수집 시작 (%s)" % LIST_URL)
    res = crawl(days=args.days, dry_run=args.dry_run, out_path=args.out, log=log)
    log("완료: raw %d · filtered %d · kept %d%s" % (res["raw_count"], res["filtered_count"], res["kept_count"],
                                                   (" · 오류: " + res["error"]) if res["error"] else ""))
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["status"] == "성공" else 1


if __name__ == "__main__":
    raise SystemExit(main())
