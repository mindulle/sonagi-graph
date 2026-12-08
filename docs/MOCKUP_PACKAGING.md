# Craft CLI · Headless HTML 목업 패키징

검수를 통과한 구현물을 플랫폼 제출용 보드로 포장하는 도구. **GUI·GPU·ComfyUI를
쓰지 않는다** — 고정 레이아웃 보드는 `designcraft-cli`(레이아웃) +
`photocraft-cli`(래스터)로, 풀블리드 1:1 커버·배너·`1920px` 멀티보드
스토리보드는 Headless Chromium(Playwright) + `photocraft-cli`로 렌더한다.
`vectorcraft-cli`는 SVG 변환이 필요한 다른 경로에서 쓰며 이 목업 파이프라인은
호출하지 않는다.

> 이슈: [`mindulle/sonagi-graph#152`](https://github.com/mindulle/sonagi-graph/issues/152) · Batch 1 패키징 승격

## 템플릿 6종

| id | 크기 | 엔진 | 무엇을 넣나 | 용도 |
| --- | --- | --- | --- | --- |
| `web_thumb_1200x900` | 1200×900 | `designcraft` | 데스크톱 + 모바일, 제목·부제·메타 (4:3 매트) | 4:3 보드 / 1:1 크롭 |
| `mobile_board` | 1600×1000 | `designcraft` | 모바일 2~3컷 + 컷 캡션 | 반응형/상세페이지 쇼케이스 |
| `package_board` | 1600×1200 | `designcraft` | 라벨 전개도 + 디테일 컷 + 치수·도련 배지 | 패키지/라벨 제안 |
| `loud_cover_1200x1200` | 1200×1200 | `html` | 브랜드 풀블리드 배경 + 헤드라인 + 데스크톱/모바일 목업 | 라우드소싱·99designs 1:1 대표 커버 |
| `studio_banner_1920x240` | 1920×240 | `html` | 좌측 470px 안전 구역(`safe_left_px`) + 스펙 카드·필 | 스튜디오 프로필 상단 배너 |
| `storyboard_1920` | 1920×auto | `html_bundle` | 1:1 커버 + `1920px` 세로 보드 5장(`fullpage`/`scenes4`) + 오버뷰 + WebP | 라우드소싱·Behance·노트폴리오 풀 패키지 |

템플릿 정의는 `graphs/config/mockups/*.json`, 러너는 `graphs/adapters/mockups.py`,
CLI는 `scripts/mockup_pack.py`다.

## 실행

```bash
# 템플릿 목록
python3 scripts/mockup_pack.py --list

# 구조 확인 (레이아웃·보드·게이트·후처리)
python3 scripts/mockup_pack.py --describe storyboard_1920

# 고정 보드 포장 (DesignCraft CLI)
python3 scripts/mockup_pack.py web_thumb_1200x900 \
  --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
  --text title="Operations dashboard" \
  --text subtitle="B2B SaaS · 제품 UI · 데스크톱 + 모바일" \
  --out out/web

# 1:1 풀블리드 커버 + 1920px 세로 스토리보드 (--spec JSON 또는 --input/--text 조합)
python3 scripts/mockup_pack.py loud_cover_1200x1200 \
  --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
  --text title="브랜드의 서사를\n*작동하는 웹*으로." \
  --out out/cover

python3 scripts/mockup_pack.py storyboard_1920 \
  --spec project-spec.json \
  --input desktop=shot-desktop.png --input desktop_full=shot-full.png \
  --input mobile=shot-mobile.png --out out/storyboard

# 샘플 입력으로 스모크 (임시 PNG를 만들어 쓴다)
python3 scripts/mockup_pack.py storyboard_1920 --sample --out /tmp/mockups/storyboard
```

결과 디렉터리:

```
out/web/
  web_thumb_1200x900.png        # 게이트 통과한 1200×900 보드
  web_thumb_1200x900.webp       # 플랫폼 업로드용 경량본
  web_thumb_1200x900_thumb_1x1.png  # 99designs 1:1 크롭
  web_thumb_1200x900.designcraft    # 재현 가능한 원본 문서
  manifest.json                 # 크기·해시·게이트 상세·입력
```

## 검증한 CLI 문법 (2026-12-07, 호스트 설치본)

문법은 **추측하지 않고 실제 설치본으로 확인**했다. 틀리면 `designcraft-cli`가
`unknown attribute`/`unknown command`로 즉시 실패한다.

### vectorcraft-cli

```bash
vectorcraft-cli convert in.svg out.png --scale 2
vectorcraft-cli run --in in.svg --cmd document.inspect \
  --cmd file.export --params '{"path":"out.png","scale":1}'
```

- `--cmd ID --params '{...}'` 형식이다. **`--cmd ID={json}`은 없다**(designcraft와 다르다)
- 구조는 `document.inspect`로 받는다(`info`·`bench`는 0.11에 없다)

### designcraft-cli

```bash
designcraft-cli run --cmd 'file.new={"width":1200,"height":900}' \
  --cmd 'swatch.create={"name":"Ink","color":"#14161a"}' \
  --cmd 'frame.create={"rect":[0,0,1200,900]}' \
  --cmd 'object.fill={"swatch":"Ink","ids":["$1.id"]}' \
  --scale 1 --export out.png
```

- **`--cmd ID={json}`** 형식이다. `--params`가 없다(vectorcraft와 다르다)
- 색은 반드시 `swatch.create`로 만든 **이름**을 쓴다. fill/stroke에 원시 hex를
  넣는 파라미터가 없다 — 템플릿의 `swatches`가 이 이름들을 만든다
- 텍스트 스타일 순서: `style.paragraph.create` → 프레임 생성 →
  `selection.set {content:true}` → `style.paragraph.apply {clearOverrides:true}`
- 텍스트 스타일 색 키는 `chars.fill`(이름)이다. `fillColor`·`color`는 거부된다
- 폰트 크기 키는 `size`다. `fontSize`·`pointSize`는 거부된다
- `script` 파일은 `ID {json}` 한 줄씩이고, `$N.path`(0-based 단계 인덱스)로
  앞 단계 결과를 참조한다. **`$last`는 `changed`만 돌려주는 단계 뒤에서 깨진다** —
  `file.place`처럼 id가 필요한 곳은 `$N.id`로 단계 인덱스를 직접 지정한다
- `run`은 기본 **2배 스케일**로 내보낸다. 정확한 목표 크기는
  `run --in doc --scale 1 --export out.png`
- `font.list`로 폰트 대체 여부를 확인할 수 있다. Inter·Source Sans/Serif는 번들,
  한글은 `Noto Sans CJK KR`(설치)을 쓴다

### photocraft-cli

```bash
photocraft-cli convert in.png out.webp --quality 90
photocraft-cli run in.png --cmd image.imageSize \
  --params '{"width":1200,"height":900,"resample":"lanczos"}' \
  --out out.png --format png
```

- 리샘플 기본값은 **bicubic**이다. 다운스케일은 `"resample":"lanczos"`를 명시한다
- 색 관련 명령(`image.mode.*`)은 stdout에 `null`을 흘린다 — 성공 판정은
  **파일 픽셀**로 한다(모달리티·크기 확인)
- `image.crop`의 `targetWidth`/`targetHeight`(둘 다)로 크롭+리샘플을 한 번에 한다

## 검증 게이트 (`bleed_mode` · 동적 높이)

`mockups.verify_png(path, gate, dom_metrics=...)`가 확인하는 것:

| 검사 | 규칙 | 적용 모드 |
| --- | --- | --- |
| `bytes` | `min_bytes` 이상(기본 4000) — 빈 파일 방지 | 공통 |
| `dimensions` | 목표 크기와 **정확히** 일치(`auto` 높이는 렌더 후 확정값으로 검사) | 공통 |
| `stddev` | 색 분산 `min_stddev` 이상 — 단색 캔버스(blank) 방지 | 공통 |
| `colors` | 고유 색 `min_colors` 이상 | 공통 |
| `content_ratio` | 배경이 아닌 픽셀 비율(`framed` 기본 0.05~0.95, `full_bleed` 최대 0.995) | 공통 |
| `clean_border` | 외곽 테두리가 배경색 비율 `border_bg_ratio`(0.9) 이상 | `framed` |
| `edge_band_variance` | 16px 가장자리 밴드 최대 분산이 `min_edge_stddev`(0.5) 이상 | `full_bleed` |
| `no_dom_overflow` | `scrollWidth <= viewportWidth`, `scrollHeight <= viewportHeight`, 하단 클리핑 0건 | HTML 엔진 (`dom_metrics`) |
| `safe_left_zone` | 전경 콘텐츠 최소 X 좌표 ≥ `safe_left_px` (`studio_banner_1920x240` = 470px) | `safe_left_px` 지정 시 |

게이트를 통과하지 못하면 `MockupGateError`로 **멈춘다**(조용히 넘기지 않음).
`manifest.json`에 검사별 `ok`·실측값·`dom_metrics`가 남는다.

### 동적 높이 (`height: "auto"`)

`storyboard_1920`의 `03-desktop-full-1920x{dynamic_h}`(`fullpage` 또는 `scenes4` 모드)와
`04-multiview-mobile-1920x{dynamic_h}`는 입력 이미지 비율로 초기 높이를 계산한 뒤,
Chromium에서 `document.documentElement.scrollHeight`와 `.board` 마지막 자식 하단 좌표를
실측해 짝수(`_ceil_even`) 뷰포트로 맞춰 재캡처한다. `scrollHeight > viewportHeight`이거나
자식 요소가 뷰포트 아래로 잘리면 `no_dom_overflow` 게이트가 즉시 차단한다.

## 텍스트 오버셋 자동 축소

제목이 프레임을 넘치면(오버셋) `mockups`가 **스크립트를 다시 조립하며** 해당
텍스트의 `size`를 0.85배씩 줄여 최대 4회 재시도한다. 템플릿의 `fit.min_size`가
하한을 정한다(`max_size`/`step`은 문서화용 예약 필드이며 현재 렌더에는 쓰지 않는다).
하한까지 줄여도 안 들어가거나 `document.inspect` 결과로 오버셋을 확인할 수 없으면
`MockupError`로 멈춘다 — 잘린 텍스트를 납품하지 않는다(확인 불가도 통과시키지 않음).

## 후처리

템플릿 `extras`로 지정한다.

| kind | 하는 일 | 도구 |
| --- | --- | --- |
| `webp` | WebP 경량본(`quality`) | photocraft-cli |
| `photocraft_crop` | 1:1 등 비율 크롭·리샘플(`size`, `resample`) | photocraft-cli |
| `postprocess` | 지류 질감·디더 등 결정론 후처리 | `image_postprocess.py` |
| `print_spec` | PDF + inkcov·폰트 검사 기록 | designcraft-cli + gs/pdffonts |

`image_postprocess.py`는 `SONAGI_IMAGE_POSTPROCESS` 또는
`SONAGI_ASSETS_DIR/scripts/image_postprocess.py`에서 찾는다.

## 환경변수

| 변수 | 기본 | 뜻 |
| --- | --- | --- |
| `DESIGNCRAFT_BIN` | `designcraft-cli` | 레이아웃 CLI |
| `PHOTOCRAFT_BIN` | `photocraft-cli` | 래스터 CLI |
| `SONAGI_IMAGE_POSTPROCESS` | (탐색) | `image_postprocess.py` 경로 |
| `SONAGI_ASSETS_DIR` | `/home/ubuntu/sonagi-assets` | 후처리 스크립트 탐색 루트 |

## 테스트

```bash
# 오프라인 단위 테스트(CLI 없이 스키마·스크립트·게이트)
python3 -m pytest test_mockups.py -q -k "not smoke"

# 호스트 실장비 스모크(CLI가 있을 때만 실행, 없으면 skip)
python3 -m pytest test_mockups.py -q -k smoke
```

`test_mockups.py`는 스키마·게이트·오버셋 축소를 스텁으로 검증한다. 실장비
스모크는 `designcraft-cli`·`photocraft-cli`가 PATH에 있을 때만 고정 보드 3종을,
`Playwright(Chromium)`까지 있으면 HTML 보드 3종(`loud_cover_1200x1200`·
`studio_banner_1920x240`·`storyboard_1920`)과 `scenes4` 모드를 임시 디렉터리에
렌더해 크기·비-blank·DOM 오버플로 0건·동적 높이 비클리핑을 확인한다. 큰
바이너리는 커밋하지 않는다.

| 테스트 묶음 | 확인하는 것 |
| --- | --- |
| 스키마 | 6종 템플릿 로드·engine/bleed_mode 전파·동적 높이 검증(홀수·min>max 거부) |
| `bleed_mode` 게이트 | `framed`(clean_border) vs `full_bleed`(edge_band_variance·max_content 0.995) |
| DOM 게이트 | `no_dom_overflow` 가로/세로/리사이즈 후 클리핑, `require_dom_metrics` 누락 fail-closed |
| 안전 구역 | `safe_left_zone`이 `min_content_left`를 `safe_left_px`와 비교, 누락 시 실패 |
| 보드 빌더 | `build_loud_cover_html`·`build_studio_banner_html`·`build_storyboard_boards`(fullpage·scenes4) |
| 실장비 스모크 | 3종 고정 + 3종 HTML 실제 렌더·manifest·WebP·오버뷰 생성 |
