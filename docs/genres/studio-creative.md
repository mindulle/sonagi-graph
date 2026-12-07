---
title: 장르 레시피 — 스튜디오 / 크리에이티브
description: >
  비대칭 그리드·다크/라이트 편집 대비·통제된 모션 증거로 짜는 스튜디오 포트폴리오
  구조. 작업 자체를 포트폴리오로 파는 장르다.
---

# 스튜디오 / 크리에이티브

- 레시피 정본: [`graphs/config/genres/studio-creative.json`](../../graphs/config/genres/studio-creative.json)
- 공통 진입: [`docs/genres/reference-first-routine.md`](reference-first-routine.md)
- 기본 비평 팩: `landing` / 기본 목업: `web_thumb_1200x900`

## 이 장르의 구매 질문

> "이 팀이 우리 문제를 다르게 볼 수 있는가, 실제 결과물의 밀도는 어떤가"

작업 자체가 상품이다. 자기소개가 아니라 **결과물**로 시작한다.

## 섹션 구조

| # | 섹션 | 역할 | 핵심 |
| --- | --- | --- | --- |
| 1 | `statement` | 오프닝 스테이트먼트 | 한 문장 + 대표 작업 1개 |
| 2 | `selected-work` | 선별 작업 | 프로젝트 3~6개 + 역할·연도 |
| 3 | `dark-light-tension` | 다크/라이트 대비 | 전환 1~2회 |
| 4 | `case-study` | 케이스 스터디(선택) | 문제 → 접근 → 결과 |
| 5 | `interaction-proof` | 모션 증거 | hover 1회 / 2~3초 루프 1개 |
| 6 | `contact` | 연락 | 실제 연락 수단 |

### 1. 비대칭 그리드

7/5 또는 8/4 분할을 기본으로, 좌우 대칭은 1섹션까지만. 여백을 의도적으로
남긴다. `max_content_px: 1320`, `section_rhythm_px`(112/144/176).

### 2. 다크/라이트 편집 대비

라이트 본문 → 다크 케이스 스터디 → 라이트 클로즈. 섹션마다 명도를 뒤집으면
피로하고, 다크 위 저대비 회색 본문은 a11y 규칙에 걸린다. 전환에서 텍스트
대비(AA)를 유지한다.

### 3. 선별 작업

프로젝트 3~6개에 역할·연도·클라이언트(공개 허용 시)를 붙인다. 썸네일만
나열하면 맥락이 사라진다. 비공개 클라이언트 실명은 노출하지 않는다.

### 4. 케이스 스터디

문제 → 접근 → 결과의 3단. 각 단계에 텍스트 + 증거 1개. 최종 목업만 크게
두지 않는다 — 과정이 판단 근거다.

### 5. 모션/인터랙션 증거

모션은 장식이 아니라 **증거**다. hover 1회 재생 또는 2~3초 루프 1개.
`prefers-reduced-motion`에서 transform을 제거한다. 스크롤 잭킹은 쓰지 않는다.

### 6. 연락

실제 연락 수단(이메일/폼). 연락처를 이미지로만 두면 검색·복사가 안 된다.

## 디자인 컨트랙트 기본값

```jsonc
{
  "grid": {
    "columns": 12, "gutter_px": 28, "max_content_px": 1320,
    "asymmetry": "7/5 또는 8/4 분할 기본, 좌우 대칭은 1섹션까지",
    "section_rhythm_px": [112, 144, 176]
  },
  "type_scale": {
    "display": "clamp(44px, 7vw, 96px)",
    "h2":      "clamp(28px, 3.4vw, 44px)",
    "body":    "17px/1.6",
    "meta":    "12px/1.4 uppercase + 자간 0.06em",
    "rule":    "대문자 라벨에는 반드시 자간을 준다"
  },
  "palette_roles": ["paper", "ink", "muted", "accent", "dark-surface", "dark-ink"],
  "spacing": "8px 배수. 비대칭 여백을 의도적으로 남긴다",
  "motion": "120~220ms, 감속 이징. hover/press만. prefers-reduced-motion에서 transform 제거",
  "contrast": "다크 섹션 본문도 AA 이상 유지"
}
```

색은 브랜드 토큰에서. 다크/라이트 두 팔레트 모두 같은 `palette_roles` 이름을 쓴다.

## 필수 증거

- 대표 작업 3개 이상의 실제 결과물
- 프로젝트별 역할·연도
- 모션 증거(짧은 클립 또는 인터랙티브 데모)
- 클라이언트 공개 허용 여부

## 하지 말 것

- 전부 대칭 카드 그리드 — 스튜디오가 템플릿처럼 보인다
- 모션을 장식으로 남발 — 신뢰가 아니라 피로
- 다크 섹션에서 저대비 본문
- 자기소개 문단으로 첫 화면을 채우기
- 클라이언트 실명·비공개 작업 무단 노출

## 검수·포장

```bash
python3 scripts/graph_cli.py run design_critique --input '{
  "brief": "스튜디오 포트폴리오 — 비대칭 편집, 다크/라이트 대비",
  "asset_type": "landing",
  "candidate_a": {"id": "A", "image": "out/studio-a.png"},
  "candidate_b": {"id": "B", "image": "out/studio-b.png"}
}' --wait

python3 scripts/mockup_pack.py web_thumb_1200x900 \
  --input desktop=home.png --input mobile=home-mobile.png \
  --text title="Studio index 2026" --out out/mockup
```

## QA 체크리스트

- [ ] 첫 화면에서 태도와 대표 작업이 동시에 보인다
- [ ] 작업마다 역할·연도가 붙었다
- [ ] 다크/라이트 전환에서 텍스트 대비가 유지된다
- [ ] 모션이 1~2곳으로 제한됐고 reduced-motion 대체가 있다
- [ ] 비대칭 그리드가 모바일에서 무너지지 않는다
