# 라이브 디자인 감사 게이트 (Live Audit Gate)

실제 브라우저(헤드리스 Chromium via Playwright)로 페이지를 열어 **렌더 결과**를
결정론으로 측정하고 `dom_audit.json`을 낸다. 이 결과는 `design_critique`의
`checkable_by: "render"` 규칙이 소비한다(#140). 규칙 정의는
`graphs/config/design_critique/rules/landing.json`이 소유한다.

## 왜 라이브 감사인가

소스 규칙(`grep`·`ast`·`token`)은 코드에 적힌 값만 본다. 실제로 그려진 값은 다를 수 있다.

- 선언 `radius_px: 4` → 계산된 `border-radius: 2px` (토큰 오타·오버라이드)
- 한글 `word-break: keep-all` 누락 → 어절 중간 줄바꿈
- `scrollWidth > clientWidth` 가로 오버플로(100vw·고정 폭)
- `console.error`·`pageerror`·깨진 이미지·폰트 미로딩
- 스크롤 종단에서 주 Act 제목이 `opacity < 0.85`로 사라짐
- 웹폰트/WebGL 캔버스가 빈 화면(stddev < 8.0)

`render` 규칙은 후보 dict에 `dom_audit`이 있을 때만 결정론으로 평가한다. 없거나 그
지표가 측정되지 않았으면 `not_verified`로 분리하고 **발견을 만들지 않는다**
("검사 못 했으면 발견 아님").

## subprocess 0 원칙

`graphs/design_critique_rules.py`는 프로세스를 직접 실행하지 않는다(`scripts/check_graph_rules.py`
가 강제). Playwright 실행은 `scripts/live_design_audit.py`로 격리하고,
`graphs/adapters/live_audit.py`가 `graphs/core/exec.py`를 통해서만 호출한다.

```text
graphs/adapters/live_audit.py  ──core_exec.run_python──▶  scripts/live_design_audit.py  ──▶ Playwright
        │                                                          │
        └── load_dom_audit / summarize_dom_audit ◀── dom_audit.json ┘
```

## 두 가지 캡처 프로필

| 프로필 | 용도 | Chromium 인자 | 스크린샷 |
| --- | --- | --- | --- |
| `webgl` | WebGL/3D 캔버스 페이지 | `--enable-webgl --use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader` | CDP `Page.captureScreenshot` + `<canvas>` 존재 & `stddev >= 8.0` 비공백 |
| `dom_static` | 일반 DOM/CSS/레이아웃 | `--disable-gpu` | (선택) 전체 페이지 PNG |

웹폰트/3D는 로딩이 늦으므로 `webgl`은 기본 대기 2400ms·스크롤 `[0.0, 0.94]`,
`dom_static`은 700ms·스크롤 `[0.0]`을 쓴다.

## 라우트 스윕

```text
viewports: 1440×900@1 · 768×1024@1 · 390×844@2  (+ 320px 이하 = narrow/zoom 체크)
langs:     (없음) · ko · en   → ?lang=ko / ?lang=en
themes:    light · dark
routes:    --route 반복 또는 --crawl(루트에서 내부 링크 발견)
```

각 조합을 독립 컨텍스트로 열어 콘솔·페이지 에러를 수집하고, `tag`(`route-lang-theme-vp-scroll`)로
구분한다. 3개 뷰포트 미만이어도 동작하며, `--viewport`로 임의 조합을 줄 수 있다.

## 검사 항목

| 검사 | dom_audit 키 | 기준 |
| --- | --- | --- |
| 가로 오버플로 | `overflow` | `scrollWidth <= clientWidth` |
| 런타임 에러 | `consoleErrors` / `pageErrors` | `console.error`·`pageerror` 0건 |
| 깨진 이미지 | `brokenImages` | `naturalWidth === 0` 0개 |
| 폰트 로딩 | `fontsReady` | `document.fonts.ready` |
| radius 토큰 정합 | `radiusMismatches` | 계산 `border-radius` vs 선언 `radius_px`(예 4px), `data-radius` 우선 |
| 한글 줄바꿈 | `koreanWordBreakOk` | 한글 요소 `word-break: keep-all` |
| 탭 타깃 | `smallTargetsCount` | 데스크톱 40px·모바일(`<=480`) 44px 이상 |
| 미세 텍스트 | `smallTextCount` | 12px 미만 0개 |
| 텍스트 겹침 | `overlaps` | leaf 텍스트 bounding-box `ix > 8 && iy > 4` |
| 중복 H1 | `duplicateH1` | 보이는 `<h1>` 1개 |
| 내부 누출 | `internalLeaks` | `MDS-\d+`·`GRAPH-\d+`·`/home/ubuntu/` |
| 뷰포트 클리핑 | `clippingDetected` | `scrollHeight <= viewport.height` 또는 overflow hidden 자식 잘림 |
| 한글 크롬 순도 | `koChromePurityOk` | `?lang=ko` 헤더/내비/푸터에 미번역 영문 문구 없음 |
| 스크롤 종단 opacity | `endStateHeadingOpacityOk` | 주 Act 제목 `opacity >= 0.85` (끝까지 스크롤 시) |
| HUD/Pill 동기 | `stepperSyncOk` | HUD 단계 == Pill 활성 단계 |
| 스크림 대비 | `scrimContrastOk` | 스크림/오버레이 위 텍스트 WCAG AA |
| 포커스 링 | `focusRingVisible` | Tab 포커스 시 시인되는 outline/box-shadow |
| 키보드 도달 | `keyboardReachable` | 클릭 div/span에 tabindex/키 핸들러 |
| 접근성 이름 | `screenreaderNameRoleOk` | 인터랙티브 요소 이름 존재 |
| 모션 단독 상태 | `motionStateOnlyViolations` | 종단 숨김 헤딩·스테퍼 불일치 |
| 크로스 라우트 정합 | `cross_route_parity` | 라우트 간 헤더 높이·내비 수·기본 타이포 차이 |
| WebGL 비공백 | `webglCanvasOk` / `screenshotStddev` | webgl 프로필, canvas & stddev ≥ 8.0 |

> 지표가 **측정되지 않은** 항목은 `null`이다(예: 스크림이 없는 페이지의 `scrimContrastOk`,
> 끝까지 스크롤하지 않은 상태의 `endStateHeadingOpacityOk`). `null`은 통과도 실패도 아니다.
> 규칙 층은 `null` 지표를 `not_verified`로 보낸다.

## CLI

```bash
# DOM 감사 + radius 4px 정합
python3 scripts/live_design_audit.py \
  --url https://design.sonagi.space --profile dom_static \
  --radius-px 4 --lang ko --theme light --out dom_audit.json --fail-on-gate

# WebGL 페이지, 라우트 크롤 + 두 뷰포트
python3 scripts/live_design_audit.py \
  --url https://atelier.sonagi.space --profile webgl --crawl \
  --viewport 1440x900 --viewport 390x844 --out dom_audit.json
```

`--fail-on-gate`를 주면 `summary.passed`가 `false`일 때 종료 코드 1. 없으면 보고만 낸다.

## 어댑터

```python
from graphs.adapters import live_audit

report = live_audit.run_live_audit(
    ["https://design.sonagi.space"],
    profile="dom_static", crawl=True, radius_px=4.0,
)
candidate = live_audit.attach_dom_audit({"id": "A"}, report)

# 파일에서 읽기
audit = live_audit.load_dom_audit("dom_audit.json")
live_audit.summarize_dom_audit(audit)  # {'passed': ..., 'failure_count': ..., ...}
```

`run_live_audit(check=True)`는 게이트 실패 시 `LiveAuditError`를 던진다(`check=False`면
보고서를 그대로 반환). `graphs/adapters/__init__.py`가 `live_audit`를 export한다.

## 테스트

- `test_live_audit.py` — 어댑터 요약·부착, 스크립트 순수 함수(`compute_cross_route_parity`,
  `summarize_audit`, `parse_viewports`, `_png_stddev`), 실제 headless Chromium 스모크.
- `test_design_critique.py` — `dom_audit`가 있을 때 render 규칙이 결정론으로 발견을
  만들고, 없거나 미측정이면 `not_verified`로 남는지.
- Playwright는 CI 러너에 없으면 skip한다(스모크는 `pytest.mark.skipif`).

## 컨테이너 요구 도구 (#138)

`langgraph.json`의 `dockerfile_lines`가 이미지에 `ghostscript`(`gs`)·`poppler-utils`
(`pdffonts`)·`chromium`을 설치한다. 인쇄 게이트(§8.2)·Playwright 라이브 감사가 컨테이너에서도
돈다. Playwright 브라우저 바이너리는 별도(`playwright install chromium`)지만, 시스템
Chromium을 `PLAYWRIGHT_CHROMIUM_EXECUTABLE`로 지목할 수 있다. 호스트에는 이미 있다.
