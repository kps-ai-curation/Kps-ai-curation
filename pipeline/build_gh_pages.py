# -*- coding: utf-8 -*-
"""GitHub Pages 정적 빌드 생성기.

[작업공간 모드(기본)]  mini-apps/kps-ai-curation/index.html 을 복사하면서
 1) data.py 의 기준 데이터(공고·수집원·기본 설정·수집 실행 로그)를 window.__STATIC_SEED__ 로 내장
 2) /api/* 가 없는 정적 호스팅에서 localStorage 로 동작하는 fetch 폴백을 주입
 3) robots noindex 메타(누락 시 자동 보강)와 robots.txt 를 함께 출력하고,
    실제 수집 실행 로그를 .work/collect_log.json 으로 매 빌드마다 갱신한다.
 원본 파일은 건드리지 않는다.

[저장소(repo) 모드]  GitHub Actions 등 저장소 안에서 실행할 때(data.py·소스 페이지 없음):
  --extract-seed : 현재 루트 index.html 의 window.__STATIC_SEED__ 를 DATA_DIR/tenders_snapshot.json 으로 추출
  --repo-mode    : 크롤러 결과(tenders_extra·crawler_status)를 현재 시드에 병합해
                   index.html·robots.txt·collect_log.json 재빌드
"""
import argparse
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT, "mini-apps", "kps-ai-curation")
OUT_DIR = os.path.join(ROOT, ".work", "gh-pages")
PREV_STATE = os.path.join(ROOT, ".work", "prev_snapshot.json")
APP_PREV_JSON = os.path.join(SRC_DIR, "prev_snapshot.json")


# ---------------------------------------------------------------------------
# 전일 대비 변동(1차) — 이전 기준일 스냅샷(ids·deadlines) 관리
# ---------------------------------------------------------------------------
def _snapshot_of(tenders, at="", label=""):
    ids, deadlines = [], {}
    for t in tenders or []:
        tid = str(t.get("id") or "")
        if not tid:
            continue
        ids.append(tid)
        deadlines[tid] = t.get("deadline") or ""
    return {"at": at or "", "label": label or "", "ids": ids, "deadlines": deadlines}


def _snap_changed(a, b):
    """두 스냅샷의 공고 ID 집합 또는 마감일이 다른지 비교한다."""
    if not a or not b:
        return True
    if set(a.get("ids") or []) != set(b.get("ids") or []):
        return True
    da, db = a.get("deadlines") or {}, b.get("deadlines") or {}
    for k in set(da) | set(db):
        if (da.get(k) or "") != (db.get(k) or ""):
            return True
    return False


def _prev_meta(baseline, on):
    return {
        "prev_snapshot": {"at": baseline.get("at", ""), "label": baseline.get("label", ""),
                          "ids": list(baseline.get("ids") or [])},
        "prev_deadlines": dict(baseline.get("deadlines") or {}),
        "prev_on": on,
    }


def _workspace_prev(tenders, stamp, label):
    """작업공간 빌드: .work/prev_snapshot.json 상태를 읽어 비교 기준 스냅샷을 정하고 갱신한다.

    - 데이터(ID·마감일)가 이전 빌드와 달라졌으면 직전 빌드 스냅샷을 새 기준일 스냅샷으로 삼는다.
    - 같은 날 같은 데이터로 다시 빌드하면(재빌드) 기존 기준을 그대로 유지한다.
    - 날이 바뀌고 데이터 변화가 없으면 기준을 현재 데이터로 올려 신규 0건으로 표시한다.
    """
    cur = _snapshot_of(tenders, stamp, label)
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    try:
        with open(PREV_STATE, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        state = None
    if isinstance(state, dict) and isinstance(state.get("current"), dict) and isinstance(state.get("baseline"), dict):
        if _snap_changed(state["current"], cur):
            baseline, on = state["current"], today
        elif state.get("on") == today:
            baseline, on = state["baseline"], today
        else:
            baseline, on = state["current"], today
    else:
        baseline, on = cur, today
    try:
        with open(PREV_STATE, "w", encoding="utf-8") as fh:
            json.dump({"on": on, "baseline": baseline, "current": cur}, fh, ensure_ascii=False, indent=1)
    except OSError:
        pass
    # 미니앱 백엔드(app.py)가 같은 기준 스냅샷을 읽도록 기록한다
    app_prev = {"at": baseline.get("at", ""), "label": baseline.get("label", ""), "on": on,
                "ids": list(baseline.get("ids") or []), "deadlines": dict(baseline.get("deadlines") or {})}
    try:
        with open(APP_PREV_JSON, "w", encoding="utf-8") as fh:
            json.dump(app_prev, fh, ensure_ascii=False, indent=1)
    except OSError:
        pass
    # 미니앱 백엔드에는 .py 파일만 함께 업로드되므로 같은 내용을 파이썬 모듈로도 기록한다
    try:
        import pprint
        with open(os.path.join(SRC_DIR, "prev_snapshot.py"), "w", encoding="utf-8") as fh:
            fh.write("# -*- coding: utf-8 -*-\n"
                     "\"\"\"자동 생성 파일 — build_gh_pages.py 가 기록한 전일 대비 비교 기준 스냅샷 (직접 수정 금지).\"\"\"\n"
                     "PREV_SNAPSHOT = " + pprint.pformat(app_prev, width=120, sort_dicts=False) + "\n")
    except OSError:
        pass
    return _prev_meta(baseline, on)


# 자동 크롤러(run_crawlers.py → collect.py)가 추가한 신규 공고(tenders_extra.json)를
# 기준 데이터셋 뒤에 병합한다 — mini-app 백엔드(app.py)와 같은 규칙(필수값·id 중복 제외).
_EXTRA_REQUIRED = ("id", "title", "country", "plant_type", "scope", "scope_label", "type", "round", "buyer", "link")

ROBOTS_META = '<meta name="robots" content="noindex,nofollow">'
ROBOTS_TXT = "User-agent: *\nDisallow: /\n"

# 공개 페이지(공개 저장소·GitHub Pages)에는 개인·내부 정보를 싣지 않는다.
#  - 수신자 이메일: 공용 DB(Firebase kps_curation_shared/settings)에서만 읽는다
#  - 사내 조직명: 공개 화면에서는 일반 표현으로 바꾼다
PUBLIC_REDACT = {
    "사내 발전정비기술센터": "사내 발전정비 기술",
    "발전정비기술센터": "사내 발전정비 기술",
}

SEED_LINE_RE = re.compile(r"^window\.__STATIC_SEED__ = (.*);\s*$", re.M)


def _clean_tender(item):
    if not isinstance(item, dict) or any(not item.get(k) for k in _EXTRA_REQUIRED):
        return None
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
    return t


def _load_extra_tenders(base_ids, data_dir=None):
    ddir = data_dir or os.environ.get("DATA_DIR") or os.path.join(SRC_DIR, "data")
    path = os.path.join(ddir, "tenders_extra.json")
    try:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return []
    items = payload.get("tenders") if isinstance(payload, dict) else payload
    out, seen = [], set(base_ids)
    for item in (items if isinstance(items, list) else []):
        t = _clean_tender(item)
        if t is None or t["id"] in seen:
            continue
        seen.add(t["id"])
        out.append(t)
    return out


def _build_workspace_inject(prev=None):
    """작업공간(소스+data.py) 모드 — 미니앱 원본 index.html 에 시드·폴백을 주입할 문자열."""
    if SRC_DIR not in sys.path:
        sys.path.insert(0, SRC_DIR)
    import data  # noqa: E402
    extra = _load_extra_tenders({t["id"] for t in data.TENDERS})
    settings = dict(data.DEFAULT_SETTINGS)
    settings["recipients"] = ""
    meta = {
        "dataset_stamp": data.DATASET_STAMP,
        "dataset_label": data.DATASET_LABEL,
        "count": len(data.TENDERS) + len(extra),
        "extra": len(extra),
        "storage": "static-embed",
        "collect_log": data.COLLECT_LOG,
    }
    if prev:
        meta.update(prev)
    seed = {
        "tenders": list(data.TENDERS) + extra,
        "sources": data.SOURCES,
        "settings": settings,
        "weights": data.WEIGHTS,
        "meta": meta,
        "gonogo": getattr(data, "GONOGO", {}) or {},
    }
    seed_json = json.dumps(seed, ensure_ascii=False, separators=(",", ":"))
    for _from, _to in PUBLIC_REDACT.items():
        seed_json = seed_json.replace(_from, _to)
    return (
        "<script>\n/* 정적 빌드 시드 — data.py 기준 데이터 내장 */\n"
        + "window.__STATIC_SEED__ = " + seed_json + ";\n"
        + "</script>\n<script>\n"
        + FALLBACK_JS
        + "</script>\n<script>\n"
    )

FALLBACK_JS = r"""
/* ---- GitHub Pages 정적 폴백: 서버 API가 없으면 내장 시드 + localStorage 사용 ---- */
(function(){
  "use strict";
  var SEED = window.__STATIC_SEED__ || {};
  var LS_FB  = "kps_curation_feedback_v1";
  var LS_SET = "kps_curation_settings_v1";
  var LS_RV  = "kps_curation_reviews_v1";
  var RV_STATUSES = ["미검토", "검토 중", "참여 검토", "패스"];
  var FB_BASE = "https://kps-ai-curation-default-rtdb.firebaseio.com/kps_curation_shared";
  var nativeFetch = window.fetch ? window.fetch.bind(window) : null;
  var serverMode = null;   /* null=미확인, true=사내 API, false=로컬/Firebase */

  function readLS(k){
    try{ var v = localStorage.getItem(k); return v ? JSON.parse(v) : null; }catch(e){ return null; }
  }
  function writeLS(k, v){
    try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){}
  }
  function pad(n){ return (n < 10 ? "0" : "") + n; }
  function stamp(){
    var d = new Date();
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }
  function reply(obj, status){
    var code = status || 200;
    if(window.Response){
      return Promise.resolve(new Response(JSON.stringify(obj), {
        status: code, headers: {"Content-Type": "application/json; charset=utf-8"}
      }));
    }
    return Promise.resolve({ ok: code >= 200 && code < 300, status: code,
      json: function(){ return Promise.resolve(obj); } });
  }
  function localLoad(){
    var stored = readLS(LS_SET) || {};
    var saved = stored.settings || stored;   /* 이전 형식 호환 */
    var settings = Object.assign({}, SEED.settings || {}, saved);
    if(stored.saved_at) settings.savedAt = stored.saved_at;
    return {
      tenders: SEED.tenders || [],
      sources: SEED.sources || [],
      settings: settings,
      feedback: readLS(LS_FB) || {},
      reviews: readLS(LS_RV) || {},
      weights: SEED.weights || {},
      meta: Object.assign({}, SEED.meta || {}, {storage: "localStorage"}),
      gonogo: SEED.gonogo || null
    };
  }
  function bodyOf(init){
    try{ return JSON.parse((init && init.body) || "{}") || {}; }catch(e){ return {}; }
  }
  function fbGet(sub){
    if(!nativeFetch) return Promise.resolve(null);
    return nativeFetch(FB_BASE + (sub || "") + ".json?t=" + Date.now()).then(function(r){
      return r.ok ? r.json() : null;
    }).catch(function(){ return null; });
  }
  /* 공용 DB 쓰기 — PUT 은 노드를 통째로 갈아엎고, PATCH 는 보낸 항목만 바꿔 다른 사람의 변경을 살려 둔다 */
  function fbWrite(sub, val, method){
    if(!nativeFetch) return Promise.resolve(false);
    return nativeFetch(FB_BASE + (sub || "") + ".json", {
      method: method || "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(val)
    }).then(function(r){ return !!r.ok; }).catch(function(){ return false; });
  }
  /* 2차 협업 — reviews/{noticeId} 별도 노드. 권한 거절(401/403)과 기타 실패를 구분해 돌려준다 */
  function fbSend(sub, val, method){
    if(!nativeFetch) return Promise.resolve({ok: false, status: 0, error: "offline"});
    var opt = {method: method || "PUT", headers: {"Content-Type": "application/json"}};
    if(val !== undefined) opt.body = JSON.stringify(val);
    return nativeFetch(FB_BASE + (sub || "") + ".json", opt).then(function(r){
      var err = r.ok ? "" : ((r.status === 401 || r.status === 403) ? "permission_denied" : "shared_save_failed");
      return {ok: !!r.ok, status: r.status, error: err};
    }).catch(function(){ return {ok: false, status: 0, error: "firebase_unreachable"}; });
  }
  /* 로컬 캐시와 공용 DB 리뷰를 updatedAt 이 최신인 쪽으로 합친다 */
  function mergeRv(local, remote){
    var out = {};
    Object.keys(local || {}).forEach(function(k){
      out[k] = Object.assign({}, local[k], {storage: "local"});
    });
    Object.keys(remote || {}).forEach(function(k){
      var r = remote[k];
      if(!r || typeof r !== "object" || !r.status) return;
      var l = out[k];
      if(!l || (parseInt(r.updatedAt, 10) || 0) >= (parseInt(l.updatedAt, 10) || 0))
        out[k] = Object.assign({}, r, {storage: "firebase-shared", error: ""});
    });
    return out;
  }
  /* 화면에서 온 설정을 형식·범위에 맞게 다듬는다 (값 검증은 화면 코드와 규칙 양쪽에 같은 기준으로) */
  function buildSettings(s, base){
    var cur = Object.assign({}, base || {});
    ["threshold", "review_floor"].forEach(function(k){
      var v = parseFloat(s[k]);
      if(!isNaN(v)) cur[k] = Math.round(v * 100) / 100;
    });
    ["includeKeywords", "excludeKeywords", "excludeCountries"].forEach(function(k){
      if(!Array.isArray(s[k])) return;
      var out = [];
      s[k].slice(0, 12).forEach(function(x){
        var t = String(x).trim().slice(0, 40);
        if(t && out.indexOf(t) < 0) out.push(t);
      });
      cur[k] = out;
    });
    if(typeof s.recipients === "string") cur.recipients = s.recipients.trim().slice(0, 500);
    if(typeof s.sendTime === "string")
      cur.sendTime = s.sendTime.trim().slice(0, 5) || (SEED.settings || {}).sendTime || "08:00";
    if(Array.isArray(s.customSources)){
      var csOut = [], seenU = {};
      s.customSources.slice(0, 30).forEach(function(x){
        if(!x || typeof x !== "object") return;
        var nm = String(x.name || "").trim().slice(0, 40);
        var u = String(x.url || "").trim().slice(0, 300);
        if(!nm || !/^https?:\/\//i.test(u)) return;
        if(seenU[u.toLowerCase()]) return;
        seenU[u.toLowerCase()] = 1;
        csOut.push({
          name: nm,
          full: String(x.full || u).trim().slice(0, 300),
          url: u,
          note: String(x.note || "").trim().slice(0, 120),
          addedAt: String(x.addedAt || stamp()).trim().slice(0, 20),
          status: "추가됨"
        });
      });
      cur.customSources = csOut;
    }
    if(typeof cur.threshold !== "number") cur.threshold = 0.6;
    if(typeof cur.review_floor !== "number") cur.review_floor = 0.4;
    if(cur.review_floor >= cur.threshold)
      cur.review_floor = Math.max(0.10, Math.round((cur.threshold - 0.20) * 100) / 100);
    return cur;
  }
  function handleLocal(path, init){
    if(/api\/load$/.test(path)){
      return fbGet("").then(function(remote){
        var d = localLoad();
        if(remote && typeof remote === "object"){
          if(remote.settings){
            d.settings = Object.assign({}, SEED.settings || {}, remote.settings);
            writeLS(LS_SET, {settings: d.settings, saved_at: remote.settings.savedAt || ""});
          }
          if(remote.feedback){
            d.feedback = remote.feedback;
            writeLS(LS_FB, d.feedback);
          }
          d.reviews = mergeRv(readLS(LS_RV) || {}, remote.reviews || {});
          writeLS(LS_RV, d.reviews);
          d.meta = Object.assign({}, d.meta, {storage: "firebase-shared"});
        }
        if(!d.reviews) d.reviews = readLS(LS_RV) || {};
        return reply(d);
      });
    }

    if(/api\/reviews$/.test(path)){
      var rvm = String((init && init.method) || "GET").toUpperCase();
      if(rvm === "GET"){
        return fbGet("/reviews").then(function(rem){
          var cache0 = readLS(LS_RV) || {};
          if(rem && typeof rem === "object"){
            var merged = mergeRv(cache0, rem);
            writeLS(LS_RV, merged);
            return reply({ok: true, reviews: merged, storage: "firebase-shared"});
          }
          return reply({ok: true, reviews: cache0, storage: "localStorage"});
        });
      }
      var rb = bodyOf(init);
      var rtid = String(rb.tender_id || "").trim();
      var rstatus = String(rb.status || "").trim();
      var rvIds = (SEED.tenders || []).map(function(t){ return t.id; });
      if(rvIds.indexOf(rtid) < 0 || RV_STATUSES.indexOf(rstatus) < 0)
        return reply({ok: false, error: "bad_request"}, 400);
      var rcache = readLS(LS_RV) || {};
      if(rstatus === "미검토"){
        delete rcache[rtid];
        writeLS(LS_RV, rcache);
        return fbSend("/reviews/" + encodeURIComponent(rtid), undefined, "DELETE").then(function(res){
          return reply({ok: res.ok, review: null, storage: res.ok ? "firebase-shared" : "local", error: res.ok ? "" : res.error});
        });
      }
      var ritem = {status: rstatus,
                   memo: String(rb.memo || "").trim().slice(0, 200),
                   by: String(rb.by || "").trim().slice(0, 20),
                   at: String(rb.at || "").trim().slice(0, 20),
                   updatedAt: parseInt(rb.updatedAt, 10) || Date.now()};
      rcache[rtid] = Object.assign({}, ritem, {storage: "local", error: ""});
      writeLS(LS_RV, rcache);
      return fbSend("/reviews/" + encodeURIComponent(rtid), ritem, "PUT").then(function(res){
        if(res.ok){
          rcache[rtid] = Object.assign({}, ritem, {storage: "firebase-shared", error: ""});
          writeLS(LS_RV, rcache);
          return reply({ok: true, review: Object.assign({tender_id: rtid}, ritem), storage: "firebase-shared"});
        }
        rcache[rtid] = Object.assign({}, ritem, {storage: "local", error: res.error || "shared_save_failed"});
        writeLS(LS_RV, rcache);
        /* 공용 DB에 못 쓰면 조용히 성공이라고 답하지 않는다 — 화면은 '이 PC에만 저장됨'을 표시한다 */
        return reply({ok: false, error: res.error || "shared_save_failed",
                      review: Object.assign({tender_id: rtid}, ritem), storage: "local"});
      });
    }

    if(/api\/feedback$/.test(path)){
      var b = bodyOf(init);
      var tid = String(b.tender_id || "").trim();
      var verdict = String(b.verdict || "").trim();
      var reason = String(b.reason || "").slice(0, 400);
      var ids = (SEED.tenders || []).map(function(t){ return t.id; });
      if(ids.indexOf(tid) < 0 || ["적합", "부적합", "보류"].indexOf(verdict) < 0)
        return reply({ok: false, error: "bad_request"}, 400);
      var fb = readLS(LS_FB) || {};
      var at = stamp();
      var item = {verdict: verdict, reason: reason, at: at, by: "부서 공유(웹)"};
      fb[tid] = item;
      writeLS(LS_FB, fb);
      var outItem = Object.assign({tender_id: tid}, item);
      return fbWrite("/feedback/" + encodeURIComponent(tid), item, "PUT").then(function(ok){
        if(ok) return reply({ok: true, feedback: outItem, storage: "firebase-shared"});
        /* 공용 DB에 못 쓰면 성공이라고 답하지 않는다 — 화면은 '이 PC에만 저장됨'으로 표시한다 */
        return reply({ok: false, error: "shared_save_failed", feedback: outItem, storage: "local"});
      });
    }

    if(/api\/settings$/.test(path)){
      var s = bodyOf(init);
      var stored = readLS(LS_SET) || {};
      var localBase = Object.assign({}, SEED.settings || {}, stored.settings || stored);
      var cur = buildSettings(s, localBase);
      var at = stamp();
      cur.savedAt = at;
      writeLS(LS_SET, {settings: cur, saved_at: at});
      /* 공용 DB의 현재 값과 비교해 바뀐 항목만 PATCH — 두 사람이 동시에 저장해도 서로의 항목이 사라지지 않는다 */
      return fbGet("/settings").then(function(rem){
        var remote = (rem && typeof rem === "object") ? Object.assign({}, SEED.settings || {}, rem) : null;
        var base = remote || localBase;
        var patch = {}, changed = [];
        Object.keys(cur).forEach(function(k){
          if(k === "savedAt") return;
          if(JSON.stringify(cur[k]) !== JSON.stringify(base[k])){ patch[k] = cur[k]; changed.push(k); }
        });
        if(!changed.length)
          return reply({ok: true, settings: cur, saved_at: at, changed: changed, storage: remote ? "firebase-shared" : "localStorage"});
        return fbWrite("/settings", patch, "PATCH").then(function(ok){
          if(ok) return reply({ok: true, settings: cur, saved_at: at, changed: changed, storage: "firebase-shared"});
          return reply({ok: false, error: "shared_save_failed", settings: cur, saved_at: at, changed: changed, storage: "local"});
        });
      });
    }
    return null;
  }

  window.fetch = function(input, init){
    var url = typeof input === "string" ? input : (input && input.url) || "";
    var path = url.split("?")[0].split("#")[0];
    var isApi = /(^|\/)api\/(load|feedback|settings|reviews)$/.test(path);
    if(!isApi) return nativeFetch ? nativeFetch(input, init) : reply({ok: false}, 500);
    if(serverMode === false || !nativeFetch) return handleLocal(path, init) || reply({ok: false}, 500);
    return nativeFetch(input, init).then(function(res){
      var ct = "";
      try{ ct = (res.headers && res.headers.get && res.headers.get("Content-Type")) || ""; }catch(e){}
      if(!res.ok || ct.indexOf("json") < 0){
        serverMode = false;
        return handleLocal(path, init) || res;
      }
      serverMode = true;
      return res;
    }).catch(function(){
      serverMode = false;
      return handleLocal(path, init) || reply({ok: false, error: "offline"}, 503);
    });
  };
})();
"""

def _read_seed(site_root):
    path = os.path.join(site_root, "index.html")
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    m = SEED_LINE_RE.search(html)
    if not m:
        raise SystemExit("index.html 에서 window.__STATIC_SEED__ 를 찾지 못했습니다: %s" % path)
    return path, html, json.loads(m.group(1))


def _extract_seed(site_root, data_dir):
    """repo 모드 1단계 — 현재 index.html 의 시드를 DATA_DIR/tenders_snapshot.json 으로 추출한다.
    (collect.py·crawler_common.py 가 data.py 없이도 기존 공고와 중복을 거르고 설정을 쓰도록)"""
    _path, _html, seed = _read_seed(site_root)
    os.makedirs(data_dir, exist_ok=True)
    out = os.path.join(data_dir, "tenders_snapshot.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(seed, fh, ensure_ascii=False)
    print("snapshot:", out, "tenders:", len(seed.get("tenders") or []), "sources:", len(seed.get("sources") or []))
    return seed


def _repo_mode(site_root, data_dir):
    """repo 모드 최종 — 크롤러 결과(tenders_extra·crawler_status)를 현재 index.html 시드에 병합해 재빌드."""
    path, html, seed = _read_seed(site_root)
    tenders = list(seed.get("tenders") or [])
    base_ids = {t.get("id") for t in tenders}
    extra = _load_extra_tenders(base_ids, data_dir=data_dir)
    tenders.extend(extra)

    crawler = {}
    try:
        with open(os.path.join(data_dir, "crawler_status.json"), encoding="utf-8") as fh:
            crawler = json.load(fh)
    except (OSError, ValueError):
        crawler = {}
    csrc = crawler.get("sources") if isinstance(crawler, dict) else None
    csrc = csrc if isinstance(csrc, dict) else {}

    sources = list(seed.get("sources") or [])
    for s in sources:
        c = csrc.get(s.get("name"))
        if not isinstance(c, dict):
            continue
        ok = (c.get("status") == "성공") and not c.get("error")
        partial = (c.get("status") == "성공") and bool(c.get("error"))
        s["linked"] = True
        s["status"] = ("자동 연동(정상)" if ok else ("자동 연동(부분 성공)" if partial else "자동 연동(오류)"))
        s["last"] = c.get("last_run_at") or c.get("run_at") or s.get("last") or ""
        s["raw"] = c.get("raw_count")
        s["kept"] = c.get("kept_count", 0)
        s["new"] = c.get("kept_count", 0) or 0
        s["error"] = c.get("error") or ""
        s["note"] = c.get("note") or "자동 크롤러 연동 — fetch 스크립트·실행 로그 기준"

    unlinked = len([s for s in sources if s.get("linked") is False or s.get("status") == "미연동"])
    meta = dict(seed.get("meta") or {})
    run_at = (crawler.get("run_at") if csrc else None) or meta.get("dataset_stamp") or ""
    errors = ["%s: %s" % (n, c.get("error")) for n, c in csrc.items() if isinstance(c, dict) and c.get("error")]
    raw_total = sum(int(c.get("raw_count") or 0) for c in csrc.values() if isinstance(c, dict)) if csrc else None
    filt_total = sum(int(c.get("filtered_count") or 0) for c in csrc.values() if isinstance(c, dict)) if csrc else None
    overall = crawler.get("status") if (csrc and crawler.get("status")) else "성공"

    prev_extra = int(meta.get("extra") or 0)
    prev_stamp = meta.get("dataset_stamp") or ""
    prev_label = meta.get("dataset_label") or ""
    pre_snap = _snapshot_of(list(seed.get("tenders") or []), prev_stamp, prev_label)
    meta["count"] = len(tenders)
    meta["extra"] = prev_extra + len(extra)
    if extra and run_at:
        meta["dataset_stamp"] = run_at
    cur_snap = _snapshot_of(tenders, meta.get("dataset_stamp") or prev_stamp, meta.get("dataset_label") or prev_label)

    # 전일 대비 변동(1차): 이번 실행에서 데이터가 바뀌었으면 직전 데이터를 새 비교 기준으로 삼는다.
    # (같은 날 재실행으로 변화가 없으면 기존 기준 유지, 날이 바뀌었으면 현재 기준으로 올림)
    ex_ps = meta.get("prev_snapshot") if isinstance(meta.get("prev_snapshot"), dict) else None
    ex_dl = meta.get("prev_deadlines") if isinstance(meta.get("prev_deadlines"), dict) else {}
    ex_base = None
    if ex_ps and isinstance(ex_ps.get("ids"), list):
        ex_base = {"at": ex_ps.get("at", ""), "label": ex_ps.get("label", ""),
                   "ids": list(ex_ps.get("ids")), "deadlines": dict(ex_dl or {})}
    run_day = str(run_at or "")[:10] or datetime.datetime.now().strftime("%Y-%m-%d")
    if _snap_changed(pre_snap, cur_snap):
        baseline, prev_on = pre_snap, run_day
    elif ex_base and meta.get("prev_on") == run_day:
        baseline, prev_on = ex_base, run_day
    else:
        baseline, prev_on = pre_snap, run_day
    meta.update(_prev_meta(baseline, prev_on))
    prev_log = meta.get("collect_log") or {}
    collect_log = {
        "run_at": run_at,
        "last_run_at": run_at,
        "status": overall,
        "pipeline": "daily-web-curation+auto-crawler" if csrc else prev_log.get("pipeline", "daily-web-curation"),
        "pipeline_label": ("평일 아침 웹 검색·원문 대조 + 자동 크롤러 7종(OCIS 포털·EBRD ECEPP·AIIB·EDCF·ODA·UNGM·KOICA)" if csrc
                           else prev_log.get("pipeline_label", "")),
        "raw_count": raw_total,
        "filtered_count": filt_total,
        "kept_count": len(tenders),
        "unlinked_count": unlinked,
        "error": " | ".join(errors)[:500],
        "sources": {
            s.get("name"): {
                "linked": s.get("linked"), "status": s.get("status"), "run_at": s.get("last"),
                "last_run_at": s.get("last"), "raw_count": s.get("raw"), "kept_count": s.get("kept"),
                "error": s.get("error", ""),
            } for s in sources
        },
    }
    meta["collect_log"] = collect_log
    seed["tenders"] = tenders
    seed["sources"] = sources
    seed["meta"] = meta

    seed_json = json.dumps(seed, ensure_ascii=False, separators=(",", ":"))
    for _from, _to in PUBLIC_REDACT.items():
        seed_json = seed_json.replace(_from, _to)
    new_line = "window.__STATIC_SEED__ = " + seed_json + ";"
    html_out, replaced = SEED_LINE_RE.subn(lambda _m: new_line, html, count=1)
    if not replaced:
        raise SystemExit("시드 줄을 교체하지 못했습니다")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html_out)
    with open(os.path.join(site_root, "robots.txt"), "w", encoding="utf-8") as fh:
        fh.write(ROBOTS_TXT)
    log = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "run_at": collect_log["run_at"],
        "last_run_at": collect_log["last_run_at"],
        "dataset_label": meta.get("dataset_label"),
        "status": collect_log["status"],
        "pipeline": collect_log["pipeline"],
        "pipeline_label": collect_log["pipeline_label"],
        "raw_count": collect_log["raw_count"],
        "filtered_count": collect_log["filtered_count"],
        "kept_count": collect_log["kept_count"],
        "unlinked_count": collect_log["unlinked_count"],
        "error": collect_log["error"],
        "sources": collect_log["sources"],
        "crawler_sources": csrc,
    }
    log_path = os.path.join(site_root, "collect_log.json")
    with open(log_path, "w", encoding="utf-8") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=1)
    print("rebuilt:", path, len(html_out), "bytes · tenders", len(tenders), "(+%d)" % len(extra))
    print("written:", os.path.join(site_root, "robots.txt"), log_path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="GitHub Pages 정적 빌드 생성기")
    ap.add_argument("--repo-mode", action="store_true", help="저장소의 기존 index.html 시드를 패치해 재빌드(Actions 파이프라인용)")
    ap.add_argument("--extract-seed", action="store_true", help="repo 모드 1단계 — index.html 시드를 DATA_DIR/tenders_snapshot.json 으로 추출")
    ap.add_argument("--site-root", default=ROOT, help="repo 모드에서 index.html·robots.txt·collect_log.json 위치")
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR") or os.path.join(SRC_DIR, "data"))
    args = ap.parse_args(argv)

    if args.extract_seed:
        _extract_seed(os.path.abspath(args.site_root), os.path.abspath(args.data_dir))
        return 0
    if args.repo_mode:
        _repo_mode(os.path.abspath(args.site_root), os.path.abspath(args.data_dir))
        return 0

    if SRC_DIR not in sys.path:
        sys.path.insert(0, SRC_DIR)
    import data  # noqa: E402
    _extra = _load_extra_tenders({t["id"] for t in data.TENDERS})
    inject = _build_workspace_inject(_workspace_prev(
        list(data.TENDERS) + _extra, data.DATASET_STAMP, data.DATASET_LABEL))

    src = os.path.join(SRC_DIR, "index.html")
    with open(src, encoding="utf-8") as fh:
        html = fh.read()
    marker = "<script>\n(function(){\n  \"use strict\";"
    if marker not in html:
        raise SystemExit("앱 스크립트 시작 지점을 찾지 못했습니다")
    if not re.search(r'<meta\s+name=["\']robots["\'][^>]*noindex', html, re.I):
        if "</head>" not in html:
            raise SystemExit("</head> 를 찾지 못해 robots 메타를 넣지 못했습니다")
        html = html.replace("</head>", "  " + ROBOTS_META + "\n</head>", 1)
    out = html.replace(marker, inject + "(function(){\n  \"use strict\";", 1)
    os.makedirs(OUT_DIR, exist_ok=True)
    dst = os.path.join(OUT_DIR, "index.html")
    with open(dst, "w", encoding="utf-8") as fh:
        fh.write(out)
    with open(os.path.join(OUT_DIR, "robots.txt"), "w", encoding="utf-8") as fh:
        fh.write(ROBOTS_TXT)
    log = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "run_at": data.COLLECT_LOG.get("run_at"),
        "last_run_at": data.COLLECT_LOG.get("last_run_at"),
        "dataset_label": data.DATASET_LABEL,
        "status": data.COLLECT_LOG.get("status"),
        "pipeline": data.COLLECT_LOG.get("pipeline"),
        "pipeline_label": data.COLLECT_LOG.get("pipeline_label"),
        "raw_count": data.COLLECT_LOG.get("raw_count"),
        "filtered_count": data.COLLECT_LOG.get("filtered_count"),
        "kept_count": data.COLLECT_LOG.get("kept_count"),
        "unlinked_count": data.COLLECT_LOG.get("unlinked_count"),
        "error": data.COLLECT_LOG.get("error"),
        "sources": data.COLLECT_LOG.get("sources"),
        "crawler_sources": (data.CRAWLER_STATUS or {}).get("sources", {}),
    }
    log_path = os.path.join(ROOT, ".work", "collect_log.json")
    with open(log_path, "w", encoding="utf-8") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=1)
    print("written:", dst, len(out), "bytes")
    print("written:", os.path.join(OUT_DIR, "robots.txt"))
    print("written:", log_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
