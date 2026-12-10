# design_critique 축 팩 · 7축 루브릭 매핑 (#140 / GRAPH-51)

`design_critique`는 **점수 없이** A/B를 판정한다. 축은 두 층이다.

- **공통 4축**(`packs/common.json`): `brief_fit` · `concept_logic` · `form_craft` · `distinctiveness`
- **자산별 보조 축**(`packs/<asset_type>.json`): logo·landing·portfolio·motion. print는 규칙 층 전용(축 없음).

위키 루브릭은 자산마다 **7축**을 쓴다(공통 + 고유). 구현의 축 id와 위키 문서의 축 이름이
어긋나면 같은 후보가 다른 판정을 받으므로, 아래 표가 **정본 매핑**이다. JSON 팩이 정본이고
이 문서는 해설이다. 둘이 어긋나면 JSON을 고친다.

## 매핑 표 (위키 ↔ 구현)

### logo/packaging — `pack_id: logo` (4 + 3 = 7)

| 위키 축 | 구현 id | 구현 위치 | 비고 |
| --- | --- | --- | --- |
| 브리프 적합 | `brief_fit` | common | |
| 컨셉 논리 | `concept_logic` | common | |
| 조형 완성도 | `form_craft` | common | |
| 타이포그래피 | `logotype` | logo | |
| 재현 내구성 | `reproduction` | `small_scale_legibility` | 16/24/48px 축소 재현. 기계 우선 |
| 시스템 확장 | `system` | `system_extension` | 버전 세트·최소 크기·목업 |
| 차별성 | `distinctiveness` | common | |

### 상세/랜딩 — `pack_id: landing` (4 + 3 = 7)

| 위키 축 | 구현 id | 비고 |
| --- | --- | --- |
| 브리프 적합 | `brief_fit` | |
| 컨셉 논리 | `concept_logic` | |
| 조형 완성도 | `form_craft` | |
| 차별성 | `distinctiveness` | |
| 단일 주장·서사 | `copy_hierarchy` | 위키 `single_claim`+`narrative`를 카피 위계 하나로 합침 |
| 모바일 흐름·시각 위계 | `states` | 위키 `mobile_flow`+`visual_hierarchy` 반응형/상태 대응 |
| 증거·CTA | `cta` | 위키 `proof`를 CTA 설득력에 흡수 |

> 위키의 `customer_fit`·`imagery`는 현재 팩에 1:1 대응 축이 없다. 근거가 이미지·텍스트에
> 고르게 흩어져 있어 공통 4축(`brief_fit`·`form_craft`)과 `states`가 흡수한다. 별도 축이
> 필요해지면 팩에 추가하고 이 표를 갱신한다.

### 포트폴리오 — `pack_id: portfolio` (4 + 7)

위키 [`포트폴리오 A vs B 비교 루브릭`] 7축을 **그대로** 구현 id로 쓴다.

| 위키 축 | 구현 id | 가중(동점 시) |
| --- | --- | --- |
| 직군 적합 | `target_fit` | 1 |
| 선별 | `selection` | 2 |
| 역할 명확성 | `role_clarity` | 3 (하드 제약) |
| 서사 | `narrative` | 4 |
| 시각 완성도 | `visual_craft` | 5 |
| 결과 증거 | `evidence` | 6 |
| 스캔 가능성 | `scannability` | 7 |

게이트 G1(기여도 불명)·G2(열람 불가)·G3(기밀 노출)는 축 판정 전 `REJECT` 후보다.
`role_clarity`에서 한쪽이 팀 작업 역할을 표기하지 않으면 다른 축 다수를 이겨도 승자가 될 수 없다.

### 모션 — `pack_id: motion` (4 + 6)

위키 [`모션 A vs B 비교 루브릭`] 7축 중 `brief_fit`은 공통 4축과 같으므로 고유 6축만 더한다.

| 위키 축 | 구현 id | 기계 특징(`graphs/taste/motion_features.py`) |
| --- | --- | --- |
| 이징 | `easing` | `linear_ratio` (낮을수록 좋음) |
| 스태거 | `stagger` | `stagger_offsets` (0.05초 간격) |
| 사운드 싱크 | `audio_sync` | `audio_offset` (\|값\| ≤ 0.05) |
| 구성 | `composition` | 판독 시간(LLM) |
| 예비동작 | `anticipation` | `overshoot_ratio` (1.02~1.04) |
| 연속성 | `continuity` | `loop_seam_diff` (낮을수록 좋음) |
| 목적 적합 | `brief_fit` | common |

모션 축은 `motion_features` 수치가 양쪽 후보에 있으면 **LLM 없이 결정론으로** 판정한다
(`evaluate_motion_axes`). `easing` 하드 제약(등속 위주는 다른 축 다수를 이겨도 승자 불가)과
`audio_sync` 0.1초 초과 partial reject가 코드에 들어 있다. 수치가 없으면 LLM 판정으로 넘어간다.

## 집계 규칙 (구현)

- 최종 판정은 `A` | `B` | `TIE` | `BOTH_REJECT` | `NEEDS_HUMAN`. 점수·평점 필드는 없다.
- 축 다수결. 축 간 판정이 갈리면 `NEEDS_HUMAN`(`axis_divergence`).
- A↔B 교환 재검에서 흔들린 축이 허용치(`allowed_axis_flips`, 전체 1/3 이하)를 넘으면
  `NEEDS_HUMAN`(`swap_flip_threshold`). 이하면 나머지 다수 판정 유지(`majority_with_axis_flips`).
- 7축 자산(logo·landing·portfolio)은 `allowed_axis_flips(7) == 2`, 6축(motion)은 `2`,
  4축(공통만)은 `1`.

## 캘리브레이션

`scripts/calibrate_critique.py`의 `ASSET_PACK_AXES`가 이 표의 보조 축을 그대로 갖는다.
portfolio(7)·motion(6)을 포함해 자산 유형 5종이 검증된다. 픽스처는 `fixtures/`의
`ctrl_portfolio_*`·`ctrl_motion_*`이다. 사람 gold를 20쌍까지 늘리는 것은 실제 자료가
확보될 때 한다(현재 통제 쌍 8 + 실제 1 + portfolio 8 + motion 8 = **labeled 24쌍**, 목표 20쌍 충족).

```bash
python3 scripts/calibrate_critique.py --validate-only
python3 scripts/calibrate_critique.py --results <결과.json 또는 디렉터리>
```

## AI 슬롭 결정론 규칙 — `rules/slop.json` (#160)

장르 JSON의 `anti_patterns`에 산문으로만 있던 "근거 없는 지표·3열 카드 반복·모바일 한글
줄 길이"를 기계 판정으로 승격한 P3-lite 룰셋이다. `landing.json`이 `"extends": "slop"`을
선언하므로 `landing`·`portfolio`·`motion`·`client_bespoke`가 모두 상속한다. 세 규칙 모두
초기에는 `major`/`minor`이며 **blocker로 승격하지 않는다**(오탐 데이터 확보 전).

| 규칙 id | `checkable_by` | 심각도 | 판정 입력 | 발견 조건 |
| --- | --- | --- | --- | --- |
| `writing.claim.unmeasured_stat` | `copy` | `major` (MEDIUM) | `candidate["copy_text"]` → `dom_audit.entries[].bodyText` | `%`, `1,000`, `10만/3배/5명`, `5.0`, `★★★★★`가 같은 문장 또는 ±40자 안에 근거 용어(`출처·기준·기간·조사·설문·평균·n=·as of·측정·기록`) 없이 등장 |
| `layout.cards.repeated_three_column` | `render` | `minor` (LOW) | `dom_audit.entries[].repeatedCardGrids` | 3등분 트랙 그리드 + 카드 3개 이상 + 동일 내부 태그 시그니처(`h3+p`, `img+h3+p`, `icon+h3+p`)가 **2개 이상 섹션**에서 반복 |
| `type.korean.measure` | `render` | `major` (MEDIUM) | `dom_audit.entries[].koreanMaxCharsPerLine`·`koreanHeadingMaxLines` | 390px 모바일에서 본문 `> 34자/줄` 또는 `h1~h3` 제목 `> 3줄` |

### `copy` 규칙 종류

기존 규칙 엔진은 `attribute`·`source(grep/ast/token)`·`render`·`human`만 지원했다.
`copy`는 `graphs/design_critique_rules.py`의 `_evaluate_copy_rule()`이 담당하는 순수
함수 분기이며 `subprocess`를 쓰지 않는다.

- 입력 우선순위: `candidate["copy_text"]` → `dom_audit.entries[].bodyText`.
- 둘 다 없으면 **발견이 아니라 `not_verified`**(`reason: no_copy_input`)다. "검사 못 했으면
  발견 아님" 원칙을 copy에도 그대로 적용한다.
- 위치 표기: `candidate_a:copy:unmeasured_stat:<n>` (`n`은 1부터 증가).

### 측정 한계 (정직한 범위)

- `bodyText`는 `document.body.innerText` 앞 20,000자만 저장한다. 아주 긴 페이지의 하단
  카피는 검사 범위 밖이다.
- `repeatedCardGrids`는 `section`/`[data-section]` 기준으로만 센다. 한 섹션만 반복되면
  지표는 빈 배열이며, 발견을 만들지 않는다. 이는 1섹션 오탐을 막기 위한 의도다.
- `koreanMaxCharsPerLine`은 블록의 `height / lineHeight` 근사와 글자 수로 계산한다
  (글자별 `Range` 측정은 느리다). 폰트·자간·`clamp()`에 따라 ±1줄 오차가 있을 수 있어
  `34자` 임계값은 보수적으로 잡았다. 고아 단어(`orphan_words`)는 계속 `human` 규칙이다.
- 한글 지표는 `vw <= 500`(모바일)에서만 방출된다. 데스크톱 전용 감사만 있으면
  `type.korean.measure`는 `not_verified`다.

## 하지 않는 것

- 위키에만 있는 축(예: landing `customer_fit`·`imagery`)을 근거 없이 기계 판정하지 않는다.
- 8~20쌍으로 루브릭 문구를 미세 조정하지 않는다. 판별력이 없어 개선과 착시를 구분할 수 없다.
- `dom_audit`·`motion_features` 원본을 LLM 프롬프트에 넣지 않는다. 규칙 층과 결정론 축이
  직접 소비하고, 프롬프트에는 이미지·텍스트 속성만 넣는다.
- portfolio·motion 룰셋(`rules/portfolio.json`·`rules/motion.json`)은 `extends: landing`으로
  웹 규칙을 상속하고 자산 고유 규칙만 더한다. 규칙을 복제하지 않는다. `landing`은 다시
  `extends: slop`으로 P3-lite 슬롭 규칙을 상속한다(위 절).
