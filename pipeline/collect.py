# -*- coding: utf-8 -*-
"""해외 발전사업정보 AI 큐레이션 — 일일 수집·알림 배치.

수집기(크롤러)와 이 화면 사이의 계약(integration contract)을 정의한다.

    [8대 정보원 수집기]  →  /data/inbox/*.json  →  collect.py --run-daily
                                                     ├─ 정규화·중복 제거
                                                     ├─ 판정(4대 기준 가중) 요약
                                                     ├─ /data/tenders_extra.json (화면 즉시 반영)
                                                     ├─ /data/outbox/YYYYMMDD_alert.eml (메일 초안)
                                                     └─ /data/logs/collect_YYYYMMDD.log

수집기만 정보원별 사정(회원 로그인, PDF/OCR, 게시판 구조)에 맞춰 JSON을 떨어뜨리면
화면·판정·알림은 이 배치가 일관되게 처리한다. LLM 정형 추출은 수집기 쪽에서 수행하고,
그 결과(사업명·국가·발주처·역무·참가자격·근거 문장 등)를 아래 스키마로 넘긴다.

사용 예
  python3 collect.py --sources                 # 8대 정보원·방화벽 허용 대상 확인
  python3 collect.py --input new.json          # 특정 파일 반영
  python3 collect.py --run-daily               # inbox/*.json 전체 반영 + 요약 + 메일 초안
  python3 collect.py --report                  # 반영 없이 현황 요약만

JSON 스키마(필수: id·title·country·plant_type·scope·scope_label·type·round·buyer·link)
{
  "id": "vn-vungang-oh-2028",          # 정보원코드-연도-일련 등 중복 없는 키
  "title": "…OH 터빈 패키지",
  "country": "베트남", "region": "아시아",
  "plant_type": "석탄화력",             # 석탄화력/가스복합/수력/디젤/열병합/송배전/기타
  "scope": "OH", "scope_label": "계획예방정비(OH)",
  "type": "입찰",                       # 입찰/RFP/EOI/GPN/사전공고/사업공고
  "round": "open",                     # open/eoi/notice/pipeline
  "deadline": "2027-01-20",            # 미정이면 ""
  "buyer": "PV Power", "terms": "규모·범위",
  "eligibility": "참가자격", "attachments": "첨부·비고",
  "source": "KETEP",
  "link": "https://…",
  "subs": {"plant": 0.95, "scope": 0.90, "elig": 0.60},   # 4대 기준 중 3개(공고상태는 마감일로 계산)
  "evidence": [{"field": "역무", "quote": "원문 발췌", "note": "판정 메모"}],
  "summary": "처리 결과 요약", "fit": "조건부 검토",
  "cnotes": {"plant": "…", "scope": "…", "elig": "…"},
  "draft": "[요약] …\n[적합도] …\n[자격·라이선스] …\n[리스크] …\n[권고] …"
}
"""
import argparse
import datetime
import glob
import json
import os
import re
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(HERE, "data")
EXTRA_PATH = os.path.join(DATA_DIR, "tenders_extra.json")
INBOX_DIR = os.path.join(DATA_DIR, "inbox")
OUTBOX_DIR = os.path.join(DATA_DIR, "outbox")
LOG_DIR = os.path.join(DATA_DIR, "logs")

# 기준 데이터셋(data.py)이 없는 환경(GitHub Actions 등)에서는 index.html 시드에서 추출한
# DATA_DIR/tenders_snapshot.json 을 기준 데이터셋·설정으로 사용한다(공개 저장소에는 data.py 미탑재).
_SNAPSHOT_DEFAULTS = {
    "threshold": 0.60,
    "review_floor": 0.40,
    "includeKeywords": ["O&M", "LTSA", "Overhaul", "TA", "IPP", "BOO/BOT", "EPC", "RFQ/RFP"],
    "excludeKeywords": ["Transmission", "송변전", "Water supply", "상수도"],
    "excludeCountries": ["시리아", "이라크"],
    "recipients": "",
    "sendTime": "08:00",
    "senderName": "해외발전사업처 사업개발부",
}
try:
    from data import DEFAULT_SETTINGS, SOURCES, TENDERS  # noqa: E402
except Exception:  # noqa: BLE001 — data.py 없음(스냅샷 모드)
    DEFAULT_SETTINGS = dict(_SNAPSHOT_DEFAULTS)
    SOURCES, TENDERS = [], []
    try:
        with open(os.path.join(DATA_DIR, "tenders_snapshot.json"), encoding="utf-8") as _fh:
            _snap = json.load(_fh)
        TENDERS = list(_snap.get("tenders") or [])
        SOURCES = list(_snap.get("sources") or [])
        for _k, _v in (_snap.get("settings") or {}).items():
            if _k in DEFAULT_SETTINGS and _v is not None:
                DEFAULT_SETTINGS[_k] = _v
    except (OSError, ValueError, TypeError):
        pass

WEIGHTS = {"plant": 0.20, "scope": 0.35, "elig": 0.30, "status": 0.15}
REQUIRED = ("id", "title", "country", "plant_type", "scope", "scope_label", "type", "round", "buyer", "link")


# ---------------------------------------------------------------- 판정 (화면과 동일 규칙)
def _today():
    return datetime.date.today()


def _dday(t, today=None):
    today = today or _today()
    raw = t.get("deadline") or ""
    if not raw:
        return None
    try:
        y, m, d = (int(x) for x in raw.split("-")[:3])
        return (datetime.date(y, m, d) - today).days
    except (TypeError, ValueError):
        return None


def status_score(t, today=None):
    if t.get("round") == "open":
        d = _dday(t, today)
        if d is None:
            return 0.65
        if d < 0:
            return 0.10
        if d <= 3:
            return 0.35
        if d <= 7:
            return 0.60
        if d <= 14:
            return 0.85
        return 0.95
    return 0.65


def status_label(t, today=None):
    if t.get("round") == "open":
        d = _dday(t, today)
        return "마감" if (d is not None and d < 0) else "접수중"
    if t.get("round") == "eoi":
        return "접수중"
    return "예고"


def score_of(t, today=None):
    subs = t.get("subs") or {}
    s = (float(subs.get("plant", .35)) * WEIGHTS["plant"] + float(subs.get("scope", .35)) * WEIGHTS["scope"]
         + float(subs.get("elig", .35)) * WEIGHTS["elig"] + status_score(t, today) * WEIGHTS["status"])
    return round(s + 1e-9, 2)


def rules_hit(t, settings):
    text = " ".join(str(t.get(k, "")) for k in ("title", "scope_label", "terms", "plant_type")).lower()
    kw = next((k for k in settings.get("excludeKeywords", []) if k and str(k).lower() in text), None)
    country = next((c for c in settings.get("excludeCountries", [])
                    if c and (c in str(t.get("country", "")) or c in str(t.get("region", "")))), None)
    return kw, country


def bucket_of(t, settings, today=None):
    kw, country = rules_hit(t, settings)
    if kw or country:
        return "excluded"
    s = score_of(t, today)
    if s >= float(settings.get("threshold", 0.60)):
        return "watch"
    if s >= float(settings.get("review_floor", 0.40)):
        return "review"
    return "archive"


# ---------------------------------------------------------------- 저장소
def _load_settings():
    merged = dict(DEFAULT_SETTINGS)
    path = os.path.join(DATA_DIR, "settings.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                merged.update({k: v for k, v in json.load(fh).items() if k in DEFAULT_SETTINGS})
        except (OSError, ValueError):
            pass
    # 화면(백엔드)이 저장한 설정이 있으면 그 값을 우선한다.
    try:
        import sqlite3
        con = sqlite3.connect(os.path.join(DATA_DIR, "curation.db"), timeout=5)
        row = con.execute("SELECT value FROM kv WHERE key='settings'").fetchone()
        con.close()
        if row:
            merged.update({k: v for k, v in json.loads(row[0]).items() if k in DEFAULT_SETTINGS})
    except Exception:
        pass
    return merged


def _load_extra():
    try:
        with open(EXTRA_PATH, encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return []
    items = payload.get("tenders") if isinstance(payload, dict) else payload
    return items if isinstance(items, list) else []


def _save_extra(items):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = EXTRA_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "tenders": items},
                  fh, ensure_ascii=False, indent=1)
    os.replace(tmp, EXTRA_PATH)


def _normalize(item):
    if not isinstance(item, dict) or any(not item.get(k) for k in REQUIRED):
        return None, [k for k in REQUIRED if not item.get(k)] if isinstance(item, dict) else ["object"]
    t = dict(item)
    for k, v in (("region", ""), ("deadline", ""), ("terms", ""), ("eligibility", ""), ("attachments", ""),
                 ("source", "미지정"), ("summary", "신규 수집분 — 담당자 검토 대기"), ("fit", "신규"),
                 ("draft", "[요약] 신규 수집분 — 정형 추출·판정 근거 보강 필요")):
        t.setdefault(k, v)
    t.setdefault("evidence", [])
    t.setdefault("cnotes", {})
    subs = t.get("subs") or {}
    t["subs"] = {"plant": float(subs.get("plant", .35)), "scope": float(subs.get("scope", .35)),
                 "elig": float(subs.get("elig", .35))}
    return t, []


def _url_key(url):
    u = str(url or "").strip().lower()
    if not u:
        return ""
    u = re.sub(r"^[a-z]+://", "", u)
    if u.startswith("www."):
        u = u[4:]
    return u.rstrip("/")


def _title_key(title):
    t = unicodedata.normalize("NFKC", str(title or "").lower())
    return re.sub(r"[^0-9a-z가-힣]+", "", t)


def ingest(paths, settings, log, stats=None):
    if stats is None:
        stats = {}

    def stat_of(src):
        return stats.setdefault(src or "미지정", {"raw": 0, "kept": 0, "skipped": 0, "filtered": 0, "errors": []})

    extra = _load_extra()
    base = list(TENDERS) + list(extra)
    seen = {t.get("id") for t in base}
    seen_urls = {_url_key(t.get("link")) for t in base if _url_key(t.get("link"))}
    seen_titles = {_title_key(t.get("title")) for t in base if _title_key(t.get("title"))}
    added, skipped = [], []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, ValueError) as exc:
            log("  ! 읽기 실패 %s (%s)" % (path, exc))
            stat_of("__file__")["errors"].append("%s: %s" % (os.path.basename(path), exc))
            continue
        items = payload.get("tenders") if isinstance(payload, dict) else payload
        for item in (items if isinstance(items, list) else []):
            src = item.get("source") if isinstance(item, dict) else "미지정"
            stat = stat_of(src)
            stat["raw"] += 1
            t, missing = _normalize(item)
            if t is None:
                stat["skipped"] += 1
                why = "필수값 누락 " + ",".join(missing)
                stat["errors"].append("%s: %s" % ((item.get("id") if isinstance(item, dict) else "?"), why))
                skipped.append((item.get("id") if isinstance(item, dict) else "?", why))
                continue
            if t["id"] in seen:
                stat["skipped"] += 1
                skipped.append((t["id"], "중복(ID)"))
                continue
            if _url_key(t.get("link")) and _url_key(t.get("link")) in seen_urls:
                stat["skipped"] += 1
                skipped.append((t["id"], "중복(URL)"))
                continue
            if _title_key(t.get("title")) and _title_key(t.get("title")) in seen_titles:
                stat["skipped"] += 1
                skipped.append((t["id"], "중복(제목)"))
                continue
            # 제외 국가(시리아·이라크 등) · 제외 키워드 규칙 — 신규 수집분은 반영하지 않는다
            kw, country = rules_hit(t, settings)
            if kw or country:
                stat["skipped"] += 1
                stat["filtered"] += 1
                why = ("제외 국가(%s)" % country) if country else ("제외 키워드(%s)" % kw)
                skipped.append((t["id"], "규칙 제외 — " + why))
                continue
            seen.add(t["id"])
            seen_urls.add(_url_key(t.get("link")))
            seen_titles.add(_title_key(t.get("title")))
            added.append(t)
            stat["kept"] += 1
    if added:
        _save_extra(extra + added)
    for tid, why in skipped:
        log("  - 제외 %s (%s)" % (tid, why))
    return added, skipped


def write_collect_log(log_path, stats, status, log):
    """수집 실행 로그를 JSON으로 기록한다 — 화면 설정·수집원 탭의 로그 표시와 같은 필드."""
    errors = []
    for name, v in stats.items():
        if v["errors"]:
            errors.append("%s: %s" % (name, "; ".join(v["errors"])))
    raw_total = sum(v["raw"] for v in stats.values())
    kept_total = sum(v["kept"] for v in stats.values())
    run_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    payload = {
        "run_at": run_at,
        "last_run_at": run_at,
        "status": status,
        "raw_count": raw_total,
        "kept_count": kept_total,
        "error": " | ".join(errors)[:500],
        "sources": {
            name: {
                "status": "정상" if not v["errors"] else ("부분 성공" if v["kept"] or v["raw"] else "실패"),
                "raw_count": v["raw"],
                "kept_count": v["kept"],
                "skipped": v["skipped"],
                "filtered_count": v.get("filtered", 0),
                "last_run_at": run_at,
                "error": "; ".join(v["errors"])[:300],
            }
            for name, v in stats.items()
        },
    }
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    tmp = log_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, log_path)
    log("수집 로그 기록: %s (원본 %d건 · 반영 %d건 · 상태 %s)" % (log_path, raw_total, kept_total, status))
    return payload


# ---------------------------------------------------------------- 요약·메일
def summarize(settings, today=None):
    today = today or _today()
    tenders = TENDERS + [t for t in (_normalize(x)[0] for x in _load_extra()) if t]
    cnt = {"watch": [], "review": [], "archive": [], "excluded": []}
    for t in tenders:
        cnt[bucket_of(t, settings, today)].append(t)
    due = sorted([t for t in cnt["watch"] + cnt["review"]
                  if t.get("round") == "open" and _dday(t, today) is not None and 0 <= _dday(t, today) <= 7],
                 key=lambda t: _dday(t, today))
    watch = sorted(cnt["watch"], key=lambda t: -score_of(t, today))
    return {"tenders": tenders, "cnt": cnt, "due": due, "watch": watch, "today": today}


def report_lines(s, settings):
    today = s["today"]
    c = s["cnt"]
    out = []
    out.append("[해외 발전사업정보 AI 큐레이션] %s 일일 수집·판정 요약" % today.strftime("%Y-%m-%d"))
    out.append("수집 %d건 · 관심공고(≥%.2f) %d건 · 검토 대상 %d건 · 보관 %d건 · 규칙 필터 제외 %d건"
               % (len(s["tenders"]), float(settings.get("threshold", .6)), len(c["watch"]),
                  len(c["review"]), len(c["archive"]), len(c["excluded"])))
    out.append("")
    out.append("■ 관심공고 (확률 높은 순)")
    if s["watch"]:
        for i, t in enumerate(s["watch"][:10], 1):
            out.append("  %d) %.2f | %s | %s" % (i, score_of(t), t.get("country", ""), t.get("title", "")))
            out.append("     %s · %s · %s" % (status_label(t), t.get("scope_label", ""), t.get("source", "")))
    else:
        out.append("  없음")
    out.append("")
    out.append("■ 마감 임박 (D-7 이내)")
    if s["due"]:
        for t in s["due"]:
            out.append("  · %s %s (D-%d, %s)" % (t.get("country", ""), t.get("title", ""), _dday(t), t.get("buyer", "")))
    else:
        out.append("  해당 없음")
    out.append("")
    out.append("※ 판정은 4대 기준(발전원 20%·역무 35%·참가자격 30%·공고상태 15%) 가중 합이며,")
    out.append("  마감일·참가자격은 입찰 전 발주처 원문에서 재확인해야 합니다.")
    return out


def write_mail(lines, settings):
    from email.message import EmailMessage
    os.makedirs(OUTBOX_DIR, exist_ok=True)
    msg = EmailMessage()
    today = _today()
    watch_n = sum(1 for ln in lines if ln.startswith("  ") and "|" in ln and ")" in ln[:6])
    msg["Subject"] = "[해외사업정보] %s 신규 관심공고 %d건" % (today.strftime("%m/%d"), watch_n)
    msg["From"] = "kps-ai-curation@kps.co.kr"
    msg["To"] = settings.get("recipients") or ""
    msg.set_content("\n".join(lines))
    path = os.path.join(OUTBOX_DIR, today.strftime("%Y%m%d") + "_alert.eml")
    with open(path, "wb") as fh:
        fh.write(bytes(msg))
    return path


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="해외 발전사업정보 AI 큐레이션 — 일일 수집·알림 배치")
    ap.add_argument("--input", action="append", default=[], help="반영할 수집 결과 JSON 경로(여러 번 지정 가능)")
    ap.add_argument("--run-daily", action="store_true", help="inbox/*.json 전체 반영 + 요약 + 메일 초안 생성")
    ap.add_argument("--report", action="store_true", help="반영 없이 현황 요약만 출력")
    ap.add_argument("--sources", action="store_true", help="8대 정보원과 방화벽 허용 대상 출력")
    ap.add_argument("--no-mail", action="store_true", help="메일 초안(.eml) 생성 생략")
    args = ap.parse_args(argv)

    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    log_path = os.path.join(LOG_DIR, _today().strftime("collect_%Y%m%d.log"))

    def log(msg):
        line = "[%s] %s" % (datetime.datetime.now().strftime("%H:%M:%S"), msg)
        print(line)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    if args.sources:
        print("%d대 정보원 · 방화벽 허용 대상" % len(SOURCES))
        for s in SOURCES:
            print("  - %-11s %s" % (s["name"], s["url"]))
        print("  (원문 추적용 발주처 포털은 공고별 링크 참조 — README의 허용 목록 참조)")
        return 0

    settings = _load_settings()
    paths = list(args.input)
    if args.run_daily:
        os.makedirs(INBOX_DIR, exist_ok=True)
        paths += sorted(glob.glob(os.path.join(INBOX_DIR, "*.json")))

    log("수집·판정 배치 시작 (DATA_DIR=%s)" % DATA_DIR)
    stats = {}
    added = []
    if paths:
        added, _ = ingest(paths, settings, log, stats)
        log("신규 반영 %d건 / 처리 파일 %d개" % (len(added), len(paths)))
        for t in added:
            log("  + [%s] %s (%.2f, %s)" % (t["country"], t["title"][:48], score_of(t), bucket_of(t, settings)))
    else:
        log("반영할 수집 결과 없음(inbox 비어 있음)")

    try:
        errs = [1 for v in stats.values() if v["errors"]]
        raw_total = sum(v["raw"] for v in stats.values())
        kept_total = sum(v["kept"] for v in stats.values())
        run_status = "성공" if not errs else ("부분 성공" if (raw_total or kept_total) else "실패")
        write_collect_log(os.path.join(LOG_DIR, "collect_log.json"), stats, run_status, log)
    except Exception as exc:  # noqa: BLE001
        log("! 수집 로그 기록 실패: %s" % exc)

    s = summarize(settings)
    lines = report_lines(s, settings)
    print("\n".join(lines))
    if not args.no_mail:
        try:
            log("메일 초안 생성: %s" % write_mail(lines, settings))
        except Exception as exc:  # noqa: BLE001
            log("! 메일 초안 생성 실패: %s" % exc)
    log("배치 종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
