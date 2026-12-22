# Winner Editable-Source Handoff Runbook (Track A & Track B)

콘테스트(라우드소싱·99designs) 우승 확정 직후 상금 수령용 **편집 가능 원본**을 결정론적·실패-차단(fail-closed) 방식으로 제작·검증·포장하기 위한 표준 운영 절차다.

- **단일 실행 도구**: `scripts/winner_handoff_pack.py`
- **배경 감사 문서**: `design-pipeline-external-audit-2026-12.md` (§3 Track A & Track B)
- **연관 이슈**: `mindulle/sonagi-graph#176`

---

## 0. 호스트 필수 CLI 도구 확인

Track B 인쇄 프리프레스 빌드·검증과 Track A JS 문법 검증에 아래 헤드리스 CLI가 필요하다(GUI·GPU·ComfyUI 불필요).

```bash
vectorcraft-cli --version   # 0.11.0+ (네이티브 CMYK, 별색, 오버프린트, PDF/X-4, .ai)
gs --version                # 9.55+   (inkcov, ink_cov, tiff32nc TAC, tiffsep 분판 검증)
pdfinfo -v                  # poppler (TrimBox / BleedBox / PDF/X-4 메타 검증)
pdffonts -v                 # poppler (아웃라인 잔여 폰트 0건 · Type 3 차단)
pdftoppm -v                 # poppler (300 DPI 검증 PNG 렌더)
inkscape --version          # 선택적 PDF/SVG 패스·레이어 교차 점검
node --version              # figma_console_cleanup.js 문법 검증 (`node --check`)
```

---

## 1. Track B — 패키지 · 라벨 · 인쇄 (`print-cmyk` & `verify-print`)

기존 `export_print.py`의 `SVG → Chromium(RGB) → Ghostscript 사후 CMYK` 경로에서 발생하던 **① 별색 칼선 소실**과 **② 6~12pt 한글 본문 4도 리치블랙 오염**을 원천 차단하기 위해 `vectorcraft-cli`를 **네이티브 CMYK 문서 모드**로 구동한다.

### 1.1 원클릭 빌드 + 자동 검증 실행

```bash
# 기본 프리셋 (한국형 스페셜티 드립백 패키지 라벨 100x140mm + 3mm 도련)
python3 scripts/winner_handoff_pack.py print-cmyk \
  --out-dir /tmp/winner-print-pack \
  --dpi 300 \
  --keep-editable-vc

# 커스텀 패키지 JSON 스펙 사용
python3 scripts/winner_handoff_pack.py print-cmyk \
  --spec path/to/package_spec.json \
  --out-dir /tmp/winner-print-pack \
  --dpi 300
```

### 1.2 산출물 구성

| 파일 | 역할 |
| --- | --- |
| `<stem>_print_x4.pdf` | 인쇄소 직출용 상업 `PDF/X-4` (ISO 15930-7, OCG 레이어 5종, 3mm 도련, 재단선, 오버프린트, 전체 아웃라인) |
| `<stem>_editable.ai` | Adobe Illustrator 편집 호환 원본 (`pdfCompatible=true`, ICC 프로파일 임베드, 네이티브 CMYK, 레이어 5종) |
| `<stem>_editable_text.vectorcraft` | *(선택 `--keep-editable-vc`)* 윤곽선 변환 전 텍스트 수정용 마스터 원본 |
| `<stem>_print_x4_verify_300dpi-1.png` | `pdftoppm -png -r 300` 육안 검수용 300 DPI PNG |
| `HANDOFF_README_KO.txt` | 인쇄소 전달용 한글 작업 지시서 (재단/도련, 레이어 5종, 별색 오버프린트, TAC 수치) |
| `handoff_manifest.json` | 모든 게이트 실측 결과 + 전 파일 SHA-256 체크섬 매니페스트 |

### 1.3 내장 프리프레스 표준 규격 (Fail-Closed)

1. **레이어 5종 분리 (하단 → 상단)**: `art` → `text` → `barcode` → `fold` → `dieline`
2. **별색(Spot Color) + 오버프린트**:
   - `DIELINE_CUT`: `C0 M100 Y0 K0` (`spot=true`, `overprintStroke=true`) — 외곽 칼선 및 노치. 하단 배경을 녹아웃하지 않음.
   - `DIELINE_FOLD`: `C100 M0 Y0 K0` (`spot=true`, 점선 `[4, 3]`, `overprintStroke=true`) — 접힘/실링 안내선.
3. **본문 순수 `K100` + 오버프린트**: 6~12pt 한글표시사항·영양정보·EAN-13 바코드는 `C0 M0 Y0 K100` + `edit.colors.overprintBlack` 적용.
4. **도련 및 안전 여백**: 사방 도련 `3.0 mm` (`±0.2 mm` 허용), 최소 안전 여백 **`4.0 mm` 이상** 강제(위반 시 빌드 단계에서 즉시 차단).
5. **서체 윤곽선화(Outline)**: `document.inspect`로 텍스트 오버플로 0건 확인 후 `type.createOutlines` 실행.

### 1.4 단독 프리프레스 게이트 실행 (`verify-print`)

외부에서 수정한 PDF/X-4를 발주 직전 재검증할 때 사용한다. 게이트 중 하나라도 실패하면 종료 코드 `2`로 즉시 중단된다.

```bash
python3 scripts/winner_handoff_pack.py verify-print \
  /tmp/winner-print-pack/yeomyeong_dripbag_100x140_print_x4.pdf \
  --width-mm 100 \
  --height-mm 140 \
  --bleed-mm 3.0 \
  --max-tac 300 \
  --render-dir /tmp/winner-print-pack/recheck \
  --dpi 300
```

**Fail-Closed 검증 항목 5종**:
- `pdfinfo -box`: `PDF/X-4` 서브타입, `TrimBox` 크기(`±0.2 mm`), `BleedBox = TrimBox + 3 mm` 사방 검증.
- `pdffonts`: 미아웃라인 폰트 `0건`, Type 3 비트맵 폰트 `0건`, 미임베드 폰트 `0건`.
- `gs inkcov` / `ink_cov` / `tiff32nc (-dUseBleedBox -dOverrideICC)`: CMYK 판 확인 + BleedBox 내 최대 잉크량 **`Peak TAC <= 300%`**.
  - *주의*: Ghostscript `inkcov`는 판별 비-제로(non-zero) 면적 비율을 출력하므로, 실제 잉크 합계(TAC)는 `-sDEVICE=tiff32nc -dUseBleedBox -dOverrideICC`로 픽셀 단위 최댓값을 직접 산출한다. 일본식 톰보(재단선)가 BleedBox 외곽 모서리 1px에 맞닿는 `[Registration]`(400%) 경계만 2px(0.34mm) 제외한다.
- `gs tiffsep` + PDF 스트림 점검: `DIELINE_CUT`, `DIELINE_FOLD` 물리 분판 파일 생성 여부, `/OP true` 오버프린트, `/OCProperties` 레이어 보존.
- `pdftoppm -png -r 300`: 300 DPI PNG 렌더 후 육안으로 한글 자소 깨짐·바코드 콰이어트존·재단선 확인.

---

## 2. Track A — 웹 · 랜딩 · 상세페이지 (`web-figma-prep`)

직접 구현한 HTML/CSS 우승작을 **읽기 전용**으로 감사·포장하여, Figma Desktop에서 15분 안에 Auto-Layout `.fig` 원본으로 마감할 수 있는 `winner_pack/` 패키지를 만든다.

### 2.1 자동 패키징 실행

```bash
python3 scripts/winner_handoff_pack.py web-figma-prep \
  --src /path/to/winning-site \
  --out-dir /tmp/winner-web-pack \
  --max-slice-height 6000 \
  --zip
```

- `--entry site/index.html`: 프로젝트 루트에 `index.html`이 없고 하위 디렉터리에 있을 때 명시 가능(기본적으로 `index.html`, `site/index.html`, `dist/index.html`, `public/index.html`을 자동 탐색).
- `--strict-leaks`: 원본 HTML/CSS에 로컬 절대경로(`/home/ubuntu/...`)나 하우스 토큰(`--mds-*`, `MDS-123`, `mindulle`)이 하나라도 있으면 자동 정화 여부와 무관하게 실패 처리.
- `--measure-dom`: 호스트에 Chromium이 있을 때 1440px/390px 헤드리스 DOM 프로브 병행.

### 2.2 자동 생성 산출물 (`winner_pack/`)

| 파일 | 역할 |
| --- | --- |
| `html_clean/index.html` (+ `assets/`) | 원본을 건드리지 않고 `/home/ubuntu/...` 로컬 `@font-face` 경로 등을 CDN으로 정화한 `html.to.design` 임포트 전용 클린 HTML |
| `assets/*` | HTML/CSS에서 참조된 모든 래스터·SVG 자산 수집 + 픽셀 크기·포맷·SHA-256·누락/외부핫링크 감사 |
| `section_index.json` | 시맨틱 랜드마크(`header`/`nav`/`main`/`footer`) + 섹션별 Figma 레이어명 + `6000px` 초과 상세페이지 분할 슬라이스 계획 |
| `FONTS_AND_LICENSE_KO.txt` | 사용된 한글/영문 서체별 상업 무료 라이선스(`OFL-1.1`), 공식 다운로드 URL, Figma 권장 치환명 |
| `figma_console_cleanup.js` | `html.to.design` 임포트 직후 `figma-console` MCP `figma_execute`로 실행하는 자동 정리 스크립트(`node --check` 문법 통과 보장) |
| `handoff_manifest.json` | 랜드마크·반응형(`1440px`/`390px`)·누출 감사·Figma Bridge(`9223-9232`) 상태·ZIP 준비도·SHA-256 매니페스트 |

### 2.3 Figma Desktop 우승 당일 수동 3클릭 마무리 절차

`web-figma-prep`이 100% 자동 패키징을 끝낸 뒤, Figma Desktop(Windows/macOS)에서 딱 3단계만 수행한다.

1. **로컬 프리뷰 서빙 & `html.to.design` 임포트 (클릭 1)**:
   ```bash
   python3 -m http.server 8765 --directory /tmp/winner-web-pack/winner_pack/html_clean
   ```
   Figma Desktop → `Plugins > html.to.design` → `http://localhost:8765` 입력 → 뷰포트 `1440px`(Desktop)과 `390px`(Mobile) 임포트(세로 `> 6000px` 상세페이지는 `section_index.json`의 슬라이스 단위로 임포트).
2. **`figma-console` MCP 자동 정리 실행 (클릭 2)**:
   Figma Desktop에서 Desktop Bridge 플러그인을 연결(포트 `9223-9232`, `connectedClients >= 1` 확인)한 뒤, `winner_pack/figma_console_cleanup.js`를 `figma_execute`로 실행한다.
   - 4개 표준 페이지 자동 정렬: `01. Cover`, `02. Desktop (1440)`, `03. Mobile (390)`, `04. Style Guide`
   - 최상위 익명 `Frame N` → 시맨틱 섹션명(`Header`, `01_Hero`, ..., `Footer`) 일괄 변경
   - 모든 한글 텍스트 노드 `textAutoResize = "HEIGHT"` 강제(클리핑 방지) + 0px/잘림 레이어 0건 감사 리포트 반환
3. **`.fig` 로컬 사본 저장 및 ZIP 제출 (클릭 3)**:
   Figma 메뉴 `File > Save local copy...`로 `.fig` 파일을 `winner_pack/` 폴더에 저장한 뒤, `assets/`·`FONTS_AND_LICENSE_KO.txt`와 함께 압축해 콘테스트 우승 납품창에 업로드한다.

---

## 3. 자주 만나는 실패와 즉시 대응

| 실패 메시지 | 원인 | 해결 방법 |
| --- | --- | --- |
| `Text overflow detected before outlining` | 한글 텍스트 프레임 높이/폭이 부족해 글자가 넘침 | 해당 `area` 높이를 늘리거나 행간(`leading`) 조정 후 재실행 |
| `Peak CMYK Total Area Coverage ... exceeds limit 300.0%` | 4도 합계 300% 초과 리치블랙/진색 사용 | 스와치 C+M+Y+K 합을 260~280% 이하로 조정, 본문은 `K100_TEXT` 사용 |
| `BleedBox margins deviate from expected 3.00mm` | 문서 도련 설정 누락 또는 `bleed.useDocument` 미적용 | `bleed_mm >= 3.0` 지정 및 `document.exportPdf {bleed: {useDocument: true}}` 확인 |
| `Source contained N leak(s)` (`scope.local_path.leak`) | HTML에 `/home/ubuntu/...` 등 개발 경로 잔존 | `winner_pack/html_clean/` 정화본 사용 또는 원본 HTML에서 로컬 경로 제거 |
| `figma_desktop_connected: false (connectedClients: 0)` | Bridge 서버(`9223`)는 기동 중이나 Figma Desktop 플러그인 미연결 | Windows/macOS Figma Desktop에서 Desktop Bridge 플러그인 실행 후 재실행 |
