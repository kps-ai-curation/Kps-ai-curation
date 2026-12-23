# -*- coding: utf-8 -*-
"""자동 크롤러 통합 실행 — OCIS·EBRD·AIIB·EDCF·ODA·UNGM·KOICA → collect.py.

1) OCIS 포털 MDB API 수집 (최근 --days일, 기본 7일)
2) EBRD ECEPP · AIIB · EDCF · ODA · UNGM 수집
3) KOICA — 공공데이터포털 조달 정보조회 API (KOICA_API_KEY 환경변수/로컬 .env 가 있을 때만 실행, 없으면 건너뜀)
4) collect.py --run-daily — inbox/*.json → 중복( ID·URL·제목 )·제외 국가 규칙 적용 → tenders_extra.json
5) 수집원별 실행 결과(raw_count·filtered_count·kept_count·status·last_run_at·error)를
   - <status-dir>/crawler_status.json  과  crawler_status.py  (data.py 가 읽어 대시보드에 표시)
   - <data-dir>/logs/collect_log.json
   - <workspace>/.work/collect_log.json  (있을 때)
   에 기록한다.

사용 예
  python3 run_crawlers.py                 # 기본(최근 7일) — 평일 아침 파이프라인에서 호출
  python3 run_crawlers.py --days 3
  python3 run_crawlers.py --data-dir /srv/kps-curation/data --status-dir /srv/kps-curation/data --no-dashboard-log
"""
import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _workspace_root():
    """HERE = <workspace>/mini-apps/kps-ai-curation 이면 <workspace>, 아니면 HERE."""
    parent = os.path.dirname(os.path.dirname(HERE))
    return parent if os.path.isdir(os.path.join(parent, ".work")) else HERE


def _parse_result(stdout):
    """수집기 표준출력의 마지막 JSON 한 줄을 파싱한다."""
    lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    for line in reversed(lines):
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def _run(cmd, env, timeout=600):
    proc = subprocess.run(cmd, cwd=HERE, env=env, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def _crawler_entry(res, collect_src, days):
    """수집기 결과 + collect.py 반영 결과 → 수집원 상태 레코드."""
    ok = bool(res) and res.get("status") == "성공"
    err = (res or {}).get("error") or ""
    inbox_n = int((res or {}).get("kept_count", 0) or 0)
    if collect_src is not None:
        kept_n = int(collect_src.get("kept_count", collect_src.get("kept", 0)) or 0)
        if collect_src.get("error"):
            err = (err + " | " if err else "") + str(collect_src.get("error"))
    else:
        kept_n = inbox_n
    raw_n = (res or {}).get("raw_count")
    filtered_n = (res or {}).get("filtered_count")
    src = (res or {}).get("source") or ""
    calls = (res or {}).get("calls")
    if src == "OCIS 포털":
        note = ("OCIS MDB API 최근 %s일 · 최신 2페이지 + 키워드 6종 %s회 호출 · 원본 %s건 → 필터 %s건 → 신규 반영 %s건"
                % (days, calls, raw_n, filtered_n, kept_n))
    elif src == "EBRD ECEPP":
        note = ("EBRD ECEPP 공고 테이블 1회 요청 파싱 · 전체 %s건(진행 중·키워드 필터) → 필터 %s건 → 신규 반영 %s건"
                % (raw_n, filtered_n, kept_n))
    elif src == "AIIB":
        note = ("AIIB ppo-data 1회 요청 파싱 · 전체 %s건(Energy·최근 %s일·발전/수력/O&M 키워드 필터) → 필터 %s건 → 신규 반영 %s건"
                % (raw_n, days, filtered_n, kept_n))
    elif src == "EDCF":
        note = ("EDCF 입찰공고 최신 2페이지 파싱 · 전체 %s건(발전/전력/에너지/타당성 키워드 필터) → 필터 %s건 → 신규 반영 %s건"
                % (raw_n, filtered_n, kept_n))
    elif src == "ODA":
        note = ("ODA 입찰정보 1페이지 파싱 · 전체 %s건(진행 중·발전/전력/에너지/O&M/타당성 키워드 필터) → 필터 %s건 → 신규 반영 %s건"
                % (raw_n, filtered_n, kept_n))
    elif src == "UNGM":
        note = ("UNGM 공개검색 POST %s회(Title 키워드 5종, IsActive) · 전체 %s건(활성·발전 키워드 필터) → 필터 %s건 → 신규 반영 %s건"
                % (calls, raw_n, filtered_n, kept_n))
    elif src == "KOICA":
        note = ("KOICA 조달 API(%s년) · 입찰정보 %s건 + 연간 발주계획 %s건 = 원본 %s건(호출 %s회) → 필터 %s건 → 신규 반영 %s건"
                % ((res or {}).get("year") or "", (res or {}).get("bid_count", 0), (res or {}).get("plan_count", 0),
                   raw_n, calls, filtered_n, kept_n))
    else:
        note = "자동 크롤러 실행 결과"
    return {
        "linked": True,
        "status": "성공" if ok else "실패",
        "run_at": (res or {}).get("run_at") or "",
        "last_run_at": (res or {}).get("last_run_at") or (res or {}).get("run_at") or "",
        "raw_count": raw_n,
        "filtered_count": filtered_n,
        "kept_count": kept_n,
        "inbox_count": inbox_n,
        "calls": calls,
        "ids": (res or {}).get("ids") or [],
        "error": err[:300],
        "note": note,
    }


def _write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _write_status_py(path, data):
    # JSON이 아닌 Python 리터럴로 씁니다(true/false/null → True/False/None) — data.py가 import 한다.
    import pprint
    text = ("# -*- coding: utf-8 -*-\n"
            "\"\"\"자동 생성 파일 — run_crawlers.py 가 마지막 실행 결과를 기록한다 (직접 수정 금지).\"\"\"\n"
            "CRAWLER_LOG = " + pprint.pformat(data, width=120, sort_dicts=False) + "\n")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="KPS AI 큐레이션 자동 크롤러 통합 실행 (OCIS 포털 → EBRD ECEPP → AIIB·EDCF·ODA·UNGM·KOICA → collect.py)")
    ap.add_argument("--days", type=int, default=7, help="최근 며칠 등록·게시분까지 수집 (기본 7)")
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR") or os.path.join(HERE, "data"))
    ap.add_argument("--status-dir", default=HERE, help="crawler_status.json/.py 기록 위치 (기본 스크립트 폴더)")
    ap.add_argument("--dashboard-log", default=None,
                    help="대시보드용 collect_log.json 경로 (기본 <workspace>/.work/collect_log.json)")
    ap.add_argument("--no-dashboard-log", action="store_true", help=".work/collect_log.json 기록 생략")
    ap.add_argument("--mirror-dir", default="", help="tenders_extra.json 을 함께 복사할 데이터 폴더(선택)")
    ap.add_argument("--skip-ocis", action="store_true")
    ap.add_argument("--skip-ebrd", action="store_true")
    ap.add_argument("--skip-aiib", action="store_true")
    ap.add_argument("--skip-edcf", action="store_true")
    ap.add_argument("--skip-oda", action="store_true")
    ap.add_argument("--skip-ungm", action="store_true")
    ap.add_argument("--skip-koica", action="store_true")
    ap.add_argument("--no-collect", action="store_true", help="수집만 하고 collect.py 는 호출하지 않음")
    args = ap.parse_args(argv)

    data_dir = os.path.abspath(args.data_dir)
    status_dir = os.path.abspath(args.status_dir)
    env = os.environ.copy()
    env["DATA_DIR"] = data_dir
    env["TZ"] = env.get("TZ") or "Asia/Seoul"
    os.makedirs(data_dir, exist_ok=True)

    def log(msg):
        sys.stderr.write("[run_crawlers] %s\n" % msg)
        sys.stderr.flush()

    started = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log("시작 %s (DATA_DIR=%s, 최근 %d일)" % (started, data_dir, args.days))

    results = []
    jobs = []
    # OCIS 포털은 해외(미국) GitHub Actions IP 에서 요청 8회×2회가 모두 <urlopen error timed out>(3분 08초 소진)
    # — 해외 IP 차단으로 추정된다. Actions(GITHUB_ACTIONS=true) 에서는 자동으로 건너뛰고 EBRD(약 3초)만 수집하며,
    # OCIS 는 국내 IP 로 도는 피클 07:45 사전 준비에서 전수 수집한다. (--skip-ocis 로 수동 지정도 가능)
    in_actions = str(os.environ.get("GITHUB_ACTIONS", "")).lower() == "true"
    skip_ocis = args.skip_ocis or in_actions
    if skip_ocis:
        log("OCIS 포털 건너뜀%s" % (" (GitHub Actions 해외 IP 차단 대응 · --skip-ocis)" if in_actions else " (--skip-ocis)"))
    if not skip_ocis:
        jobs.append(("OCIS 포털", [sys.executable, os.path.join(HERE, "fetch_ocis_mdb.py"), "--days", str(args.days)]))
    if not args.skip_ebrd:
        jobs.append(("EBRD ECEPP", [sys.executable, os.path.join(HERE, "fetch_ebrd_ecepp.py"), "--days", str(args.days)]))
    # 2단계 추가 4곳 — AIIB(해외 호스트) · EDCF/ODA(국내 호스트, 타임아웃 12s) · UNGM(해외 호스트, 키워드 5회)
    #  실패해도 다음 수집원·collect.py 는 계속 진행한다(결과는 소스별 상태로 기록).
    for _label, _script in (("AIIB", "fetch_aiib.py"), ("EDCF", "fetch_edcf.py"),
                            ("ODA", "fetch_oda.py"), ("UNGM", "fetch_ungm.py")):
        if getattr(args, "skip_" + _script[6:-3], False):
            log("%s 건너뜀 (--skip-%s)" % (_label, _script[6:-3]))
            continue
        jobs.append((_label, [sys.executable, os.path.join(HERE, _script), "--days", str(args.days)]))
    # KOICA — 공공데이터포털 공식 API. 인증키는 환경변수 KOICA_API_KEY 또는 로컬 .env 로만 읽는다(코드·공개 저장소에 키 없음).
    #  키가 없는 환경(공개 GitHub Actions 등)에서는 안전하게 건너뛴다.
    if args.skip_koica:
        log("KOICA 건너뜀 (--skip-koica)")
    else:
        try:
            import fetch_koica as _fk
            _koica_key = bool(_fk.load_api_key())
        except Exception as exc:  # noqa: BLE001
            _koica_key = False
            log("KOICA 키 확인 실패(%s)" % exc)
        if _koica_key:
            jobs.append(("KOICA", [sys.executable, os.path.join(HERE, "fetch_koica.py"), "--days", str(args.days)]))
        else:
            log("KOICA 건너뜀 (KOICA_API_KEY 미설정 — 공개 Actions 등 키 없는 환경)")
    for label, cmd in jobs:
        log("실행: %s" % " ".join(os.path.basename(c) if c.endswith(".py") else c for c in cmd[1:]))
        try:
            code, out, err = _run(cmd, env)
            res = _parse_result(out)
            if res is None:
                res = {"source": label, "status": "실패", "run_at": started, "last_run_at": started,
                       "raw_count": None, "filtered_count": None, "kept_count": 0, "ids": [],
                       "error": "결과 JSON 파싱 실패 (exit %s): %s" % (code, (err or out)[-300:].replace("\n", " "))}
            results.append(res)
            if err:
                log(err.rstrip())
            log("→ %s: %s (raw %s · filtered %s · kept %s)" % (
                label, res.get("status"), res.get("raw_count"), res.get("filtered_count"), res.get("kept_count")))
        except Exception as exc:  # noqa: BLE001
            results.append({"source": label, "status": "실패", "run_at": started, "last_run_at": started,
                            "raw_count": None, "filtered_count": None, "kept_count": 0, "ids": [],
                            "error": str(exc)[:300]})
            log("! %s 실행 실패: %s" % (label, exc))

    # collect.py — inbox/*.json 반영(중복·제외 규칙 적용 → tenders_extra.json)
    collect_log = {}
    collect_ok = True
    if not args.no_collect:
        log("collect.py --run-daily --no-mail 실행")
        try:
            code, out, err = _run([sys.executable, os.path.join(HERE, "collect.py"), "--run-daily", "--no-mail"], env)
            if code != 0:
                collect_ok = False
                log("! collect.py 실패 (exit %s): %s" % (code, (err or out)[-300:]))
            else:
                log("collect.py 완료")
            lp = os.path.join(data_dir, "logs", "collect_log.json")
            if os.path.exists(lp):
                with open(lp, encoding="utf-8") as fh:
                    collect_log = json.load(fh)
        except Exception as exc:  # noqa: BLE001
            collect_ok = False
            log("! collect.py 실행 예외: %s" % exc)

    csrc = collect_log.get("sources") or {}
    sources = {}
    for res in results:
        name = res.get("source")
        if not name:
            continue
        sources[name] = _crawler_entry(res, csrc.get(name), args.days)

    ok_count = sum(1 for v in sources.values() if v["status"] == "성공" and not v["error"])
    if not sources:
        overall = "실패"
    elif ok_count == len(sources):
        overall = "성공"
    elif ok_count > 0:
        overall = "부분 성공"
    else:
        overall = "실패"
    if not collect_ok and overall == "성공":
        overall = "부분 성공"

    crawler_status = {
        "run_at": started,
        "last_run_at": started,
        "days": args.days,
        "data_dir": data_dir,
        "status": overall,
        "collect_ok": collect_ok,
        "sources": sources,
        "totals": {
            "raw_count": sum(int(v["raw_count"] or 0) for v in sources.values()),
            "filtered_count": sum(int(v["filtered_count"] or 0) for v in sources.values()),
            "kept_count": sum(int(v["kept_count"] or 0) for v in sources.values()),
        },
    }

    # 1) data.py 가 읽는 상태 파일 (JSON + .py — 미니앱 번들에는 .py만 포함될 수 있음)
    os.makedirs(status_dir, exist_ok=True)
    _write_json(os.path.join(status_dir, "crawler_status.json"), crawler_status)
    _write_status_py(os.path.join(status_dir, "crawler_status.py"), crawler_status)
    log("상태 기록: %s/crawler_status.json|.py" % status_dir)

    # 2) DATA_DIR/logs/collect_log.json — 수집원 상태 + collect 결과
    logs_combined = dict(crawler_status)
    logs_combined["collect"] = {
        "run_at": collect_log.get("run_at"),
        "status": collect_log.get("status"),
        "raw_count": collect_log.get("raw_count"),
        "kept_count": collect_log.get("kept_count"),
        "error": collect_log.get("error", ""),
        "sources": collect_log.get("sources", {}),
    }
    _write_json(os.path.join(data_dir, "logs", "collect_log.json"), logs_combined)

    # 3) .work/collect_log.json — 대시보드(빌드) 로그와 같은 스키마
    if not args.no_dashboard_log:
        dash_path = args.dashboard_log or os.path.join(_workspace_root(), ".work", "collect_log.json")
        dash_dir = os.path.dirname(dash_path)
        if dash_dir and os.path.isdir(dash_dir):
            try:
                sys.path.insert(0, HERE)
                import data as _data  # noqa: WPS433 — 상태 파일 기록 후 새로 읽는다
                cl = _data.COLLECT_LOG
                dash = {
                    "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "run_at": cl.get("run_at"),
                    "last_run_at": cl.get("last_run_at"),
                    "dataset_label": _data.DATASET_LABEL,
                    "status": cl.get("status"),
                    "pipeline": cl.get("pipeline"),
                    "pipeline_label": cl.get("pipeline_label"),
                    "raw_count": cl.get("raw_count"),
                    "filtered_count": cl.get("filtered_count"),
                    "kept_count": cl.get("kept_count"),
                    "unlinked_count": cl.get("unlinked_count"),
                    "error": cl.get("error"),
                    "sources": cl.get("sources"),
                    "crawler_sources": sources,
                }
                _write_json(dash_path, dash)
                log("대시보드 로그 기록: %s" % dash_path)
            except Exception as exc:  # noqa: BLE001
                log("! .work/collect_log.json 기록 실패: %s" % exc)

    # 4) (선택) tenders_extra.json 미러 복사 — 미니앱 데이터 폴더 등
    if args.mirror_dir:
        src = os.path.join(data_dir, "tenders_extra.json")
        try:
            os.makedirs(args.mirror_dir, exist_ok=True)
            if os.path.exists(src):
                shutil.copyfile(src, os.path.join(args.mirror_dir, "tenders_extra.json"))
                log("tenders_extra.json 미러: %s" % args.mirror_dir)
            else:
                log("미러할 tenders_extra.json 없음(%s) — 신규 반영분 없음" % src)
        except OSError as exc:
            log("! 미러 복사 실패: %s" % exc)

    summary = {
        "status": overall,
        "run_at": started,
        "days": args.days,
        "data_dir": data_dir,
        "sources": {k: {kk: v[kk] for kk in ("status", "raw_count", "filtered_count", "kept_count", "error", "last_run_at")}
                    for k, v in sources.items()},
        "totals": crawler_status["totals"],
    }
    log("종료: %s (총 raw %d · filtered %d · kept %d)" % (
        overall, crawler_status["totals"]["raw_count"], crawler_status["totals"]["filtered_count"],
        crawler_status["totals"]["kept_count"]))
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if overall in ("성공", "부분 성공") else 1


if __name__ == "__main__":
    raise SystemExit(main())
