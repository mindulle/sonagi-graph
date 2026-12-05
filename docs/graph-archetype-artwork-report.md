# 파일럿 선행 강화 보고서 — Image Material Routing & Layout Archetype Diversity

작성: 2026-12-05 · 대상: `mindulle/sonagi-graph` · 브랜치: `mindulle/pilchard` (로컬 커밋만)
범위: **로컬 브랜치 커밋 + 테스트만**. push·PR·배포·GitHub 이슈·`decisions.jsonl`/prod DB 변경 없음.

## 한눈에

| 항목 | 결과 |
| --- | --- |
| Objective 1 (이미지 재료 측정) | `graphs/taste/features.py`에 `classify_artwork_type` + `image_features`/`extract_features` 필드 추가 |
| Objective 2 (라우팅 가드 + 아키타입 다양성) | `--skip-llm` 라우팅 가드, 공간 아키타입 추적/요약, 렌더 플래그 전파 |
| sonagi-assets 정합 (danio) | `ARTWORK_COMPOSITIONS`·`LAYOUT_ARCHETYPES`를 실제 `axes.json`/`render_recipe.py` 키로 정렬 |
| 신규/강화 테스트 | `test_artwork_layout_routing.py` 24개, `test_taste_features.py` +7개 |
| 전체 pytest | **745 passed, 1 skipped, 1 xfailed**, 1 error(기존) — 아래 참고 |

기준선(변경 전) 전체 스위트는 **714 passed, 1 skipped, 1 xfailed, 1 error**였다.
현재는 **745 passed** — 신규/강화 테스트가 더해졌고 기존 실패는 없다.

> 당시 남은 `1 error`는 `test_proxy_limit.py::test_call`의 `worker_id` 픽스처 부재로,
> 이 환경에 `pytest-xdist`가 없어 생기던 **기존/환경 문제**였다. 이번 변경과 무관했고
> 신규·기존 테스트 실패가 아니었다.
>
> **이력 메모(2026-12-05):** `test_proxy_limit.py`는 실 LLM 게이트웨이 부하 측정용
> 스크립트라 CLIProxyAPI 제거와 함께 삭제됐다. 그 결과 이 `1 error`는 더 이상 나오지 않는다.

---

## Objective 1 — 이미지 재료(`artwork_type`) 결정론적 측정

파일: `graphs/taste/features.py`

### 추가 공개 API

- `classify_artwork_metrics(metrics) -> "line_art" | "dense_photo" | None`
  측정 원자료만으로 판정(순수 함수, 파일 불필요).
- `classify_artwork_type(path) -> "line_art" | "dense_photo" | None`
  래스터 파일 경로를 열어 판정. 지원하지 않는 형식·손상·없는 파일은 `None`.

### 특징 출력 확장 (기존 키 보존)

`image_features()`(래스터)와 `svg_features()`(벡터) 모두 아래 키를 **항상** 갖는다.
기존 `safe_extract_features` 소비처(`distill`, `ledger`)는 그대로 동작한다.

```
"artwork_type":    "line_art" | "dense_photo" | None
"artwork_metrics": dict | None   # 래스터만. 판정 근거 원자료
```

`artwork_metrics`(래스터):
`near_paper_ratio`, `mean_saturation`, `saturation_variation`,
`midtone_ratio`, `tone_steps`, `transition_ratio`.

### 판정 규칙(결정론)

래스터에서 6개 신호를 재고, `line_art` 신호가 **4개 이상**이면 `line_art`,
아니면 `dense_photo`:

| 신호 | line_art 조건 | 상수 |
| --- | --- | --- |
| 종이(배경) 비율 | ≥ 0.55 | `ARTWORK_MIN_NEAR_PAPER` |
| 평균 채도 | ≤ 0.22 | `ARTWORK_MAX_MEAN_SATURATION` |
| 채도 변화(σ) | ≤ 0.08 | `ARTWORK_MAX_SATURATION_VARIATION` |
| 중간 톤 비율 | ≤ 0.55 | `ARTWORK_MAX_MIDTONE_RATIO` |
| 톤 단계(16단계) | ≤ 7 | `ARTWORK_MAX_TONE_STEPS` |
| 경계/잉크 비율 | ≥ 0.35 | `ARTWORK_MIN_TRANSITION_RATIO` |

- 잉크가 사실상 없는(전부 종이) 이미지·원자료 없음 → **`None`** (없는 판단을 만들지 않는다).
- SVG는 래스터가 아니므로 `artwork_type=None`, `artwork_metrics=None`.
- 같은 파일은 항상 같은 값(테스트로 고정).

### 실측 예 (합성 픽스처)

| 픽스처 | artwork_type | near_paper | mean_sat | midtone | tone_steps | transition |
| --- | --- | --- | --- | --- | --- | --- |
| 선화(흰 종이 + 얇은 검정 선) | `line_art` | 0.96 | 0.00 | 0.00 | 2 | 1.00 |
| 조밀 사진(연속 다색 톤) | `dense_photo` | 0.00 | 0.69 | 0.77 | 14 | 0.72 |

---

## Objective 2 — `--skip-llm` 조립 제약 & 레이아웃 아키타입 다양성

### 1) 이미지→레이아웃 라우팅 가드

`graphs/profiles/web.py`

- `resolve_artwork_type(spec, ir, *, variant=None)` 우선순위:
  1. 변주/명시 `artwork_type`
  2. hero/asset 메타의 `artwork_type`
  3. 자산 태그 `artwork_type:line_art` / `artwork_type:dense_photo`
  4. 로컬 래스터 경로가 있으면 `taste/features.classify_artwork_type`로 측정
  - 어떤 경로로도 판단 불가면 `None`(추측하지 않는다).
- `guard_layout(layout, artwork_type, index=...)`:
  **`line_art` + 전면 배경 아키타입**이면 호환 풀에서 대체 키를 고른다.
- 호환 구도 풀(`ARTWORK_COMPOSITIONS`):
  - `line_art`: `split-framed, editorial-overlap, poster-cards, bento-index, center-cards, asymmetric`
    → 전면 배경(full-bleed) **없음**.
  - `dense_photo`: `full-bleed-scrim, editorial-overlap, poster-cards, split-framed, bento-index`
    → 전면 배경 포함.

#### 라우팅 계약 (테스트로 고정)

- `line_art`는 `--skip-llm` 폴백·계획·렌더 어디서도 `full-bleed-scrim`(또는
  `full_bleed` 아키타입)을 **절대 선택하지 않는다**. 액자/페데스탈/분할/벤토/중앙으로 라우팅.
- `dense_photo`는 전면 배경 + 페데스탈 + 분할을 **실제로 쓴다**.
- `spec.layouts`를 명시해도 `line_art`면 전면 배경은 치환된다.

### 2) 렌더러 플래그 전파 (하위 호환)

- `WebProfile.render`는 `artwork_type`을 계산해 `layout`을 최종 가드한다.
- 렌더 CLI에는 **렌더러가 `--artwork-type`을 알 때만** 플래그를 붙인다
  (`renderer_supports("--artwork-type", assets_dir)` — 스크립트를 읽어 판단, 프로세스당 캐시).
  모르면 보내지 않는다 → 현재 `render_recipe.py`(플래그 없음)에서도 깨지지 않는다.
- 원격 렌더(`graphs/adapters/remote_assets.render`)에 `extra_args`를 추가해
  같은 규약으로 전달(기본값 `None` → 기존 호출 영향 없음).
- 렌더 결과 dict에 `layout`, `artwork_type`을 실어 메타 소비처가 읽게 한다.

### 3) 공간 아키타입 추적 & 스킨 복제 방지

`graphs/profiles/diversity.py`

- 아키타입 정본: `full-bleed, editorial-overlap, asymmetric-split, bento, pedestal, center`.
- `LAYOUT_ARCHETYPES`: 렌더러 layout 키 → 아키타입
  (`split-framed`/`split-cards`/`split-reverse` = asymmetric-split,
  `poster-cards` = pedestal, `bento-index` = bento, `center-cards` = center 등).
- `layout_archetype(value)`, `spatial_archetype(item)`, `archetype_counts`, `archetype_summary`:
  - `distinct`: 서로 다른 블록 기하 수
  - `counts`: 아키타입별 개수
  - `dominant_share`: 최다 아키타입 점유율
  - `skin_only_clone`: 3개 이상인데 아키타입이 하나뿐이면 True (**스킨 복제 감지**)

`WebProfile.plan` / `--skip-llm`

- `line_art`/`dense_photo`이고 방향이 하나뿐이면 호환 방향 **4개**로 펼친다
  (`ARTWORK_DIRECTION_COUNT = 4`, `assign_distinct_compositions`가 아키타입 중복 회피).
- 각 변주에 `layout_archetype`·`artwork_type`을 기록하고,
  `WebProfile.plan_meta`에 `archetype` 요약을 남긴다.
- `pack` meta에도 `layout_archetypes`·`artwork_type`을 덧붙인다(기존 스키마는 유지, 추가만).

#### 아키타입 다양성 실측 예

`line_art`, 12 스타일, `--skip-llm` 계획:

```
split-framed ×3   (asymmetric-split)
editorial-overlap ×3 (editorial-overlap)
poster-cards ×3   (pedestal)
bento-index ×3    (bento)
→ distinct = 4, skin_only_clone = False, full-bleed = 0
```

`dense_photo` 폴백 4방향 계획: `full-bleed`, `editorial-overlap`, `pedestal`, `asymmetric-split`
→ distinct ≥ 4.

---

## 테스트

### 신규 `test_artwork_layout_routing.py` (19개)

- 재료 해석: 명시 메타/hero 메타/자산 태그/래스터 측정/None, 별칭 정규화.
- `--skip-llm` 폴백: line_art 전면배경 금지, dense_photo 전면배경 포함, 하위 호환.
- `WebProfile.plan`: line_art 전면배경 미선택, 명시 layout 가드, dense_photo 활용,
  변주 메타(`layout_archetype`).
- 아키타입 다양성: line_art/dense_photo ≥3~4 distinct, 스킨 복제 감지, 매핑 그룹.
- 그래프 통합(`entry_pack_graph`): `direction_node` 4방향·전면배경 없음, `variants_node` ≥3 아키타입.
- 렌더: line_art 전면배경 가드, `--artwork-type`은 렌더러 지원 시에만, 원격 `extra_args` 전파.

### `test_taste_features.py` (+7개)

- line_art ↔ dense_photo 결정론 분류, 경로 기반 `classify_artwork_type`,
  SVG/빈 래스터는 `None`, 원자료 순수 판정, 메트릭 임계 검증.

### 전체 결과

```
740 passed, 1 skipped, 1 xfailed, 1 error
```

- 변화: 기준선 714 → 740 (+26 신규).
- 당시 남은 error 1건: `test_proxy_limit.py::test_call` — `worker_id` 픽스처 부재
  (`pytest-xdist` 미설치 환경 문제). 이번 변경과 무관.
- 이후 `test_proxy_limit.py`는 CLIProxyAPI 제거로 삭제돼 이 error도 사라졌다.

---

## sonagi-assets 정합 (danio `axes.json` / `render_recipe.py`)

읽기 전용 확인: `/home/ubuntu/orca/workspaces/sonagi-assets/danio/styles/axes.json`
(`layout`·`archetype` 축) 및 `scripts/render_recipe.py`(hero 라우팅).

### 정본 레시피 키 (실제 렌더)

| layout 키 | hero | archetype | spatial |
| --- | --- | --- | --- |
| `asymmetric-split-4-6` | `asymmetric-split` | asymmetric-split | split-4-6 |
| `gallery-pedestal` | `gallery-pedestal` | gallery-pedestal | pedestal |
| `modular-bento` | `modular-bento` | modular-bento | bento-grid |
| `full-bleed-scrim` | `full-bleed-scrim` | (전면 배경) | full-bleed-overlay |
| `split-framed` | `split-framed` | (비대칭 분할) | — |
| `editorial-overlap` | `editorial-overlap` | (편집 오버랩) | overlap |

`render_recipe.py` `hero()`가 `gallery-pedestal`·`modular-bento`·`asymmetric-split`를
실제 분기로 렌더하므로, 이전처럼 `poster-cards`/`bento-index`로 **접지 않고 1:1 전달**한다.

### 정렬된 계약

- `ARTWORK_COMPOSITIONS["line_art"] = (asymmetric-split-4-6, gallery-pedestal, modular-bento, split-framed, editorial-overlap)`
  — **전면 배경 없음(full-bleed-scrim/full_bleed 금지)**.
- `ARTWORK_COMPOSITIONS["dense_photo"] = (full-bleed-scrim, gallery-pedestal, asymmetric-split-4-6, modular-bento, editorial-overlap)`.
- `LAYOUT_ARCHETYPES`: `asymmetric-split-4-6→asymmetric-split`, `gallery-pedestal→pedestal`,
  `modular-bento→bento`, `full-bleed-scrim→full-bleed`, `split-framed→asymmetric-split`,
  `editorial-overlap→editorial-overlap`. 기존 `poster-cards→pedestal`, `bento-index→bento`,
  `center-cards→center` 등 호환 별칭도 유지.
- `COMPOSITION_LAYOUTS`: 아키타입 이름(`asymmetric-split`/`pedestal`/`bento`)도 정본 키로
  매핑해 방향이 자연 이름을 써도 실제 레시피가 나가게 한다.

### 아키타입 다양성 보강 (라운드로빈)

방향별 변주를 앞에서부터 채우면 cap이 작을 때 앞 방향이 슬롯을 독식해 뒤 아키타입이
사라졌다(line_art가 4개 아키타입인데 3개만 나옴). `diversity.round_robin_by_direction`으로
방향별 첫 후보를 먼저 번갈아 놓아, `variant_cap`이 작아도 line_art 4개 아키타입이
모두 대표된다. `ARTWORK_DIRECTION_COUNT=5`로 올려 5개 정본 풀을 모두 순환한다.

| 재료 | 실제 변주 레이아웃 | distinct 아키타입 |
| --- | --- | --- |
| line_art (cap 12) | `asymmetric-split-4-6`, `gallery-pedestal`, `modular-bento`, `split-framed`, `editorial-overlap` | 4 |
| dense_photo (cap 12) | `full-bleed-scrim`, `gallery-pedestal`, `asymmetric-split-4-6`, `modular-bento`, `editorial-overlap` | 5 |

### `classify_artwork_type` 검증 — `plate-raster.jpg`

경로: `/home/ubuntu/orca/workspaces/sonagi-assets/danio/test_data/golden/illustrations/plate-raster.jpg`
(과제에 적힌 `test_data/golden/plate-raster.jpg`가 아니라 `illustrations/` 하위에 있다.)

- 결과: **`line_art`** ✅ (sonagi-assets `scripts/artwork_classifier.py`도 동일하게 `line_art`, dense_score=0.0)
- 메트릭: `near_paper_ratio=0.9833`, `mean_saturation=0.1625`, `saturation_variation=0.0822`,
  `midtone_ratio=0.0097`, `tone_steps=13`, `transition_ratio=1.0`
- line_art 신호 6개 중 4개 충족(배경 비율↑·평균 채도↓·중간톤↓·경계 비율↑) → 임계(≥4) 통과.
- 두 분류기가 일치하므로 **harmonize 불필요**. 골든 회귀 테스트로 고정
  (`test_plate_raster_golden_classifies_as_line_art`, sonagi-assets 미마운트 시 skip).

---

## 변경 파일

```
graphs/taste/features.py        # Objective 1: classify_artwork_type + 메트릭
graphs/profiles/diversity.py    # 아키타입 정본/추적/요약 + round_robin_by_direction
graphs/profiles/web.py          # 재료 해석, 라우팅 가드, 계획/렌더 전파, 메타, 정본 키 정렬
graphs/entry_pack_graph.py      # --skip-llm 방향/변주 통합
graphs/adapters/remote_assets.py# extra_args 전파
test_taste_features.py          # +7 (artwork_type)
test_artwork_layout_routing.py  # 24 (라우팅/아키타입/정본키 정합/golden)
```

`uv.lock`과 `sonagi_graph.egg-info/`는 이번 작업 이전부터 있던 변경이라 커밋에서 제외한다.

## 하지 않은 것

- push / PR / 컨테이너 재배포 / GitHub 이슈 코멘트 / `decisions.jsonl`·prod DB 수정 **없음**.
- `/home/ubuntu/orca/workspaces/sonagi-assets/danio/styles/axes.json` 및 `render_recipe.py`는
  **읽기 전용**으로만 확인(수정 없음).
