---
title: 장르 레시피 — B2B SaaS / 테크
description: >
  여백·제품 UI·SVG 개념 도식·Before/After·고대비 지표 블록으로 짜는 B2B SaaS
  랜딩 구조. 구매자가 30초 안에 도입 여부를 판단하게 만드는 것이 목표다.
---

# B2B SaaS / 테크

- 레시피 정본: [`graphs/config/genres/b2b-saas.json`](../../graphs/config/genres/b2b-saas.json)
- 공통 진입: [`docs/genres/reference-first-routine.md`](reference-first-routine.md)
- 기본 비평 팩: `landing` / 기본 목업: `web_thumb_1200x900`

## 이 장르의 구매 질문

> "이 제품이 우리 워크플로에 실제로 들어오는가, 도입 비용 대비 무엇이 줄어드는가"

감정이 아니라 **증거**로 답한다. 여백이 곧 신뢰이고, 실제 화면이 주인공이며,
도식은 본문을 대신한다.

## 섹션 구조

| # | 섹션 | 역할 | 핵심 |
| --- | --- | --- | --- |
| 1 | `hero` | 가치 한 문장 + 제품 증거 | 무엇을 하는지 + 바뀌는 지표를 한 화면에 |
| 2 | `ui-showcase` | 제품 UI 쇼케이스 | 실 캡처 + 업무 맥락(표·차트) |
| 3 | `concept-diagram` | SVG 개념 도식 | 4→1 수렴 또는 문제 적층 |
| 4 | `before-after` | Before / After | 같은 과업의 전/후, 측정 기준 1줄 |
| 5 | `metrics` | 고대비 지표 블록 | 숫자 3~4개 + 조건·기간 |
| 6 | `proof-and-cta` | 도입 근거 + 마지막 행동 | 로고 → 인용 → CTA |

### 1. 여백 — 이것이 주 재료다

섹션마다 카드를 채우지 않는다. 레시피의 `section_rhythm_px`(96/128/160)만 쓰고,
컨테이너 폭은 `max_content_px: 1200`을 넘기지 않는다. 카드가 3개 초과로
늘어나면 "빽빽함"이 되어 B2B의 신뢰 신호를 잃는다.

### 2. 제품 UI 쇼케이스

- 실 화면 캡처 또는 실 데이터로 만든 화면이어야 한다(더미 목업 금지)
- 빈 화면·로딩·에러 중 **최소 1개 상태**를 보여준다 — 제품의 성숙도를 증명한다
- 업무 맥락(데이터 표, 차트, 필터)이 보여야 "우리 팀 화면"으로 읽힌다

### 3. SVG 개념 도식

두 패턴 중 하나를 고른다.

- **4→1 수렴**: 흩어진 4개 도구/수작업이 하나로 모인다. 좌우 대칭, 화살표는 1개
- **문제 적층**: 아래로 쌓이는 스택(수작업이 겹겹이). 세로 리듬, 층 3~4개

노드는 4~6개까지만. 2px 선, 라벨은 명사구. 아이콘 클라우드와 3D 아이소메트릭은
쓰지 않는다.

### 4. Before / After

같은 과업을 **같은 크기 프레임**으로 나란히 둔다. Before를 일부러 형편없게
그리지 않는다 — 그건 신뢰를 깎는다. 중앙 구분선 1개, 측정 기준은 한 줄.

### 5. 고대비 지표 블록

숫자 위계를 최상으로. 4열 고정 그리드, 각 지표에 **단위 + 측정 조건 + 기간**.
출처 없는 %는 쓰지 않는다. 지표가 6개를 넘으면 독자가 아무것도 기억하지 못한다.

### 6. 도입 근거 + CTA

사용 권한이 확인된 로고만. 인용은 실명이 원칙이고, 불가하면 직함으로.
보안/컴플라이언스 문구는 **사실만** 쓴다(인증 받은 것만). CTA는 동사로 시작한다.

## 디자인 컨트랙트 기본값

```jsonc
{
  "grid":     { "columns": 12, "gutter_px": 24, "max_content_px": 1200, "section_rhythm_px": [96, 128, 160] },
  "type_scale": {
    "display": "clamp(40px, 5vw, 64px)",
    "h2":      "clamp(28px, 3vw, 40px)",
    "body":    "17px/1.65",
    "meta":    "13px/1.4",
    "rule":    "본문 최소 16px, 표 안 숫자는 tabular-nums"
  },
  "palette_roles": ["background", "surface", "border", "ink", "muted", "accent", "accent-strong"],
  "spacing": "4px 배수. 섹션 간격은 리듬 3단(96/128/160)만 쓴다",
  "contrast": "본문 AA(4.5:1) 이상, 지표 숫자는 AAA 권장",
  "motion": "등장 1회, 120~200ms, 감속 이징. 스크롤 고정 효과는 1곳까지"
}
```

색은 `brand.design_palette()` 또는 `sonagi-assets` SSOT에서 가져온다. 역할 이름만
쓰고 임의 hex를 발명하지 않는다.

## 필수 증거

- 제품 UI 캡처(실 화면 또는 실 데이터 렌더)
- 지표 숫자의 측정 조건·기간
- 고객 로고·인용의 사용 권한 확인
- 도식의 원본 SVG(텍스트 아웃라인 아님)

## 하지 말 것

- 빈 공간을 두려워해 섹션마다 카드를 채우기 — 여백이 이 장르의 주 재료다
- 제품을 일러스트로 대체 — 구매자는 화면을 확인하려 한다
- 조건 없는 % 지표
- 도식에 노드 10개 이상

## 검수·포장

```bash
# 규칙·4축 판정 (팩: landing)
python3 scripts/graph_cli.py run design_critique --input '{
  "brief": "B2B SaaS 운영 대시보드 랜딩",
  "asset_type": "landing",
  "candidate_a": {"id": "A", "image": "out/a.png"},
  "candidate_b": {"id": "B", "image": "out/b.png"}
}' --wait

# 목업 (데스크톱 + 모바일)
python3 scripts/mockup_pack.py web_thumb_1200x900 \
  --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
  --text title="Operations dashboard" --out out/mockup
```

## QA 체크리스트

- [ ] 히어로에서 제품이 무엇인지 5초 안에 읽힌다
- [ ] 데스크톱·모바일 두 뷰포트에서 레이아웃이 깨지지 않는다
- [ ] 지표 4개 이하, 각각 조건이 붙었다
- [ ] 도식이 SVG이고 노드가 6개 이하다
- [ ] CTA 문구가 동사로 시작한다
