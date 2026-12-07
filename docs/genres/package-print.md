---
title: 장르 레시피 — 패키지 / 인쇄 라벨
description: >
  칼선·도련·안전 여백, 전면/후면 타이포 위계, #138 인쇄 게이트(CMYK·inkcov·폰트
  임베드)까지 묶은 인쇄 패키지 구조.
---

# 패키지 / 인쇄 라벨

- 레시피 정본: [`graphs/config/genres/package-print.json`](../../graphs/config/genres/package-print.json)
- 공통 진입: [`docs/genres/reference-first-routine.md`](reference-first-routine.md)
- 기본 비평 팩: `print`(축 없이 규칙 층) / 기본 목업: `package_board`

## 이 장르의 구매 질문

> "이 시안이 그대로 인쇄에 들어갈 수 있는가, 재단·도련·색에서 사고가 없는가"

화면이 아니라 **인쇄기**를 상대한다. 예쁜 목업보다 재단 안전이 먼저다.

## 섹션 구조

| # | 섹션 | 역할 | 핵심 |
| --- | --- | --- | --- |
| 1 | `dieline` | 칼선·재단 | `dieline`/`fold`/`art`/`barcode` 레이어 |
| 2 | `bleed` | 도련·안전 여백 | 도련 3mm, 안전 4mm |
| 3 | `front` | 전면 타이포 위계 | 브랜드 → 제품명 → 성분 → 고지 |
| 4 | `back` | 후면 정보 블록 | 성분표·보관·제조·바코드 |
| 5 | `print-gate` | #138 인쇄 게이트 | CMYK·inkcov·폰트 임베드 |

### 1. 칼선·재단

전개도를 1:1(mm)로 고정한다. 레이어 이름을 규약대로 분리한다:

- `<g id="dieline">` — 재단선(마젠타)
- `<g id="fold">` — 접힘선
- `<g id="art">` — 미술
- `<g id="barcode">` + 조용영역 rect(`barcode-quiet`)

칼선을 미술 레이어에 합치지 않는다. `print` profile의 `print.layers` 게이트가
이 이름들을 확인한다.

### 2. 도련·안전 여백

- **도련 3mm**: 배경이 재단선 밖으로 넘어가야 재단 오차에서 흰 테두리가 안 생긴다
- **안전 4mm**: 글자·바코드는 재단선 안쪽 4mm로 들인다
- 가이드는 별도 레이어로 두고 인쇄에서 제외한다

### 3. 전면 타이포 위계

위계는 다섯 단:

```
브랜드(로고) → 제품명 → 성분/용량 → 법정 고지 → (여백)
```

- 제품명 8~14mm
- 본문 7~9pt, 법정 고지 6pt 이상
- 역상(반전) 텍스트는 굵기를 1단 올린다(잉크 번짐 대비)

### 4. 후면 정보 블록

좌: 성분표, 우: 취급·보관, 하단: 바코드. 바코드 조용영역을 그래픽으로
침범하지 않는다. 본문 6pt 미만 금지.

### 5. #138 인쇄 게이트

> 이슈: [`mindulle/sonagi-graph#138`](https://github.com/mindulle/sonagi-graph/issues/138)

핸드오프 PDF에서 세 가지를 확인한다(fail closed):

| 게이트 | 도구 | 판정 |
| --- | --- | --- |
| `print.export_check` | `export_print.py --check` | 재단·도련 3mm·안전여백·레이어 |
| `print.inkcov` | `gs -o - -sDEVICE=inkcov` | CMYK 색공간 보고 |
| `print.fonts` | `pdffonts` | `emb=no` 폰트 없음 |

`package_board` 목업은 `print_spec` 후처리로 **같은 검사를 보드와 함께 기록**한다.
호스트에는 `gs`·`pdffonts`가 있어 즉시 돌고, 컨테이너에 도구가 없으면
`skipped`로 남긴다(게이트를 조용히 통과시키지 않는다).

```json
{
  "checks": [
    {"name": "inkcov", "status": "pass", "detail": "CMYK 1.0 1.0 1.0 0.29"},
    {"name": "fonts",  "status": "pass", "detail": "모두 임베드"}
  ]
}
```

`fail`이 하나라도 있으면 `MockupGateError`로 멈춘다.

## 디자인 컨트랙트 기본값

```jsonc
{
  "units": "mm",
  "bleed_mm": 3,
  "safe_mm": 4,
  "grid": { "columns": 6, "gutter_mm": 3, "rule": "안전 여백 안에서만 조판" },
  "type_scale": {
    "display_mm": "제품명 8~14mm",
    "body_pt":    "본문 7~9pt",
    "legal_pt":   "법정 고지 6pt 이상",
    "rule":       "6pt 미만 금지, 역상 텍스트는 굵기 1단 올리기"
  },
  "palette_roles": ["paper", "ink", "accent", "calm"],
  "color": "CMYK 프로세스. 검정 본문 K100, 큰 면적 검정은 리치블랙 여부를 인쇄소와 확인",
  "layers": ["dieline", "fold", "art", "barcode"]
}
```

## 필수 증거

- 칼선 포함 전개도(SVG/PDF)
- 도련 3mm·안전 4mm 가이드
- CMYK 핸드오프 PDF + inkcov 출력
- 폰트 아웃라인 또는 임베드 확인(pdffonts)
- 평량(g/m²)과 마감(무광/유광) 지정

## 하지 말 것

- 화면 RGB 색을 그대로 인쇄로 넘기기
- 도련 없는 풀블리드 — 재단 오차에서 흰 테두리
- 본문 6pt 미만 또는 저대비 회색 본문
- 바코드 조용영역을 그래픽으로 침범
- 게이트 실패(잉크량 초과·폰트 미임베드) 상태로 납품

## 검수·포장

```bash
# 인쇄 게이트 + 프레젠테이션 보드
python3 scripts/mockup_pack.py package_board \
  --input flat=label-flat.png --input detail1=front.png --input detail2=back.png \
  --text title="비 오는 날의 차 — 얼 그레이 50g" \
  --text dimensions="90 × 60 mm · 도련 3 mm · 안전 4 mm" \
  --out out/package
```

결과 디렉터리에 `print_spec.json`(inkcov·폰트 검사), `manifest.json`, 보드 PNG/WebP가
남는다. `package_board` 템플릿은 `flat`을 히어로로 크게, `detail1`·`detail2`를 우측
디테일 컷으로, 치수·도련 배지를 하단에 둔다.

## QA 체크리스트

- [ ] 도련 3mm·안전 4mm가 모든 면에 있다
- [ ] 칼선·접힘·바코드 레이어가 분리됐다
- [ ] inkcov가 CMYK를 보고한다
- [ ] pdffonts에 미임베드 폰트가 없다
- [ ] 전면/후면 정보 위계가 6pt 규칙을 지킨다
