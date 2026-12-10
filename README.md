# 해외 발전사업정보 AI 큐레이션 (웹 화면)

한전KPS 해외발전사업처 사업개발부용 **『해외 발전사업정보 AI 큐레이션』** 화면의 정적 배포본입니다.
PC 웹 브라우저에서 바로 열 수 있도록 서버 없이 동작하도록 빌드했습니다.

- 배포 주소: https://hyungwoo86-stack.github.io/Kps-ai-curation/
- 기준 데이터: 2026.12.10 수집분 22건(접수 중 17건 + 초기 파이프라인·EOI 5건) · 8대 정보원(ADB 제외, Eskom 남아공 추가) (`data.py`의 `TENDERS`·`SOURCES`·`DEFAULT_SETTINGS`를 `window.__STATIC_SEED__`로 내장)
- 원본(피클 앱·사내서버용): `mini-apps/kps-ai-curation/`

## 서버 없이 동작하는 방식

`https://hyungwoo86-stack.github.io` 에는 Flask 백엔드(`/api/load`, `/api/feedback`, `/api/settings`)가 없으므로,
페이지가 자동으로 폴백합니다.

1. `/api/load` 가 실패(404)하면 내장 시드(`window.__STATIC_SEED__`)로 데이터를 채웁니다.
2. 적합/부적합/보류 피드백과 알림·판정 설정은 브라우저 `localStorage`에 저장되어 새로고침해도 유지됩니다.
   - `kps_curation_feedback_v1` — 담당자 판정(공고별)
   - `kps_curation_settings_v1` — 임계값·키워드·제외 국가·수신자 이메일 목록(부서원 여러 명)·발송시각
3. 같은 주소라도 다른 PC·브라우저에서는 그 브라우저에 저장된 값만 보입니다. (서버 공유 저장 아님)

사내서버(`python3 app.py`)에 같은 파일을 올리면 `/api/*` 가 살아 있는 경우 그쪽을 우선 사용합니다.
원본 `mini-apps/kps-ai-curation/index.html` 은 손대지 않았습니다.

## 화면

대시보드 · 관심공고 · 검토 대상 · 전체 공고 · 보고서/내보내기(Excel .xlsx) · 설정. 전부 클라이언트에서 동작합니다.

설정 화면의 **수신자 이메일**은 칩(chip) 목록으로 관리합니다 — 이메일을 입력하고 `추가`(또는 Enter)로 넣고 `×`로 빼며, 쉼표로 구분해 여러 개를 한 번에 붙여넣을 수도 있습니다. 저장하면 일일 08:00 메일 수신자와 보고서 화면의 발송 대상에 함께 반영됩니다.

목록 내려받기는 외부 라이브러리 없이 페이지 안에서 OOXML(.xlsx)을 직접 만들어 저장하므로, 인터넷이 막힌 사내망 문서함에서도 그대로 열립니다.
