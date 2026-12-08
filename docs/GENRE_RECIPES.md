# 장르 구조 레시피 — 색인

상업 외주 장르 4종의 **구조 계약**과, 공통 진입 절차(레퍼런스-퍼스트 루틴)를
모아 둔다. 사람은 이 문서에서, 에이전트는 `graphs/config/genres/*.json`에서
읽는다. 두 표현은 같은 내용을 공유한다(JSON이 정본, MD가 해설).

> 이슈: [`mindulle/sonagi-graph#152`](https://github.com/mindulle/sonagi-graph/issues/152)
> 비평 축·규칙은 [`#139`](https://github.com/mindulle/sonagi-graph/issues/139)·
> [`#140`](https://github.com/mindulle/sonagi-graph/issues/140)이 소유한다. 이 레시피는
> 그 팩을 **지목만** 하고 규칙을 복제하지 않는다.

## 공통 진입 — 레퍼런스-퍼스트 루틴

[`docs/genres/reference-first-routine.md`](genres/reference-first-routine.md)

```
① 레퍼런스 수집(opendevbrowser / 자산 허브)
   → ② 디자인 컨트랙트 고정
   → ③ 직접 구현(HTML/CSS/SVG)
   → ④ sonagi-graph 비평/검수(#139·#140)
   → ⑤ Craft CLI 목업 포장
```

## 장르 4종

| 장르 | 문서 | 레시피(JSON) | 비평 팩 | 목업 | 표면 | 화풍 프리셋 |
| --- | --- | --- | --- | --- | --- | --- |
| B2B SaaS / 테크 | [`b2b-saas.md`](genres/b2b-saas.md) | `graphs/config/genres/b2b-saas.json` | landing | `web_thumb_1200x900` | internal | `b2b-tech-object` |
| D2C 커머스 / 뷰티·F&B | [`d2c-commerce.md`](genres/d2c-commerce.md) | `graphs/config/genres/d2c-commerce.json` | landing | `mobile_board` | client-bespoke | `d2c-product-studio` |
| 패키지 / 인쇄 라벨 | [`package-print.md`](genres/package-print.md) | `graphs/config/genres/package-print.json` | print | `package_board` | client-bespoke | `package-material` |
| 스튜디오 / 크리에이티브 | [`studio-creative.md`](genres/studio-creative.md) | `graphs/config/genres/studio-creative.json` | landing | `web_thumb_1200x900` | client-bespoke | `editorial-brand` / `care-interior` |

## 한눈에 보는 장르 차이

| | B2B SaaS | D2C 커머스 | 패키지/인쇄 | 스튜디오 |
| --- | --- | --- | --- | --- |
| 주 재료 | 여백·제품 UI | 화보 리듬·매크로 | 칼선·도련·CMYK | 비대칭·명도 대비 |
| 그리드 | 12·1200·대칭 | 12·1080·모바일 우선 | 6·mm·안전 여백 | 12·1320·비대칭 7/5 |
| 리듬(px) | 96/128/160 | 72/104/136 | mm 조판 | 112/144/176 |
| 색 | 역할 7(저채도) | paper·accent·product-tint | CMYK 프로세스 | paper/dark 두 팩 |
| 모션 | 등장 1회 | 컷 페이드 1회 | 없음(인쇄) | hover/press 1~2 |
| 이기는 지점 | 증거·신뢰 | 감정·구매 불안 제거 | 재단 안전 | 결과물 밀도 |

## 표면·SVG·권리·화풍 계약 (#151)

장르 레시피는 구조 섹션 외에 **표면 계약**을 선언한다. 정본은 각 JSON이고, 이 표는
해설이다.

| 키 | 값 | 뜻 |
| --- | --- | --- |
| `surface_scope` | `internal` \| `client-bespoke` | 내부 작업물 / 고객 맞춤 납품물 |
| `svg_scope` | `diagrams_and_icons_only` | SVG는 도식·아이콘 전용(히어로 일러스트 금지) |
| `style_separation_rule` | 문장 | 어떤 민들레 하우스 스타일을 해제하는지 |
| `rights_policy` | `client_assets_only` \| `ai_demo_disclosed` | 고객 자산만 / AI 시연물 고지 후 사용 |
| `hybrid_preset` | 화풍 프리셋 id | 2.5단계 ComfyUI 화풍 |

`surface_scope`가 `client-bespoke`인 장르(`d2c-commerce`·`package-print`·
`studio-creative`)는 `design_critique`가 하우스 토큰(`--mds-*`)·내부 티켓
(`MDS-*`·`GRAPH-*`)·로컬 경로(`/home/ubuntu/`)·하우스 연락처/URL·비도식 대형
일러스트 SVG 누출을 **blocker/major**로 본다. 내부 표면(`b2b-saas`)에서는 이 규칙이
켜지지 않는다. 규칙 정본은
`graphs/config/design_critique/rules/client_bespoke.json`이며, 흐름·이유는
[`docs/DESIGN_PIPELINE.md`](DESIGN_PIPELINE.md) §4가 정본이다.

```python
from graphs.adapters import genres

genres.scope_summary("studio-creative")
# {'surface_scope': 'client-bespoke', 'svg_scope': 'diagrams_and_icons_only',
#  'rights_policy': 'ai_demo_disclosed', 'hybrid_preset': 'editorial-brand',
#  'client_bespoke': True, ...}
genres.hybrid_preset_for("b2b-saas")   # 'b2b-tech-object'
```

> **SVG 경계**: 도식(4→1 수렴·계단식 적재·여정 플로우, 노드 12개 이하)은 항상
> 허용한다. 히어로·공간·제품 자리를 대신하는 대형 일러스트 SVG는 금지하며, 그
> 자리는 실사 또는 `visual_hybrid`의 생성 실사로 채운다(HOSTANDARD 리허설 #143
> 결론).

## 에이전트 로딩

```python
from graphs.adapters import genres

genres.list_recipes()
recipe = genres.load_recipe("package-print")
recipe.sections              # 섹션 순서·must_include·avoid
recipe.design_contract       # 그리드·타이포·색 역할
recipe.required_proofs       # 채워야 하는 증거
recipe.anti_patterns         # 하지 말 것
recipe.critique              # 어떤 비평 팩을 쓸지
recipe.surface_scope         # 'internal' | 'client-bespoke'
recipe.hybrid_preset         # 'package-material' 등 2.5단계 화풍
genres.scope_summary("package-print") # 표면·SVG·권리·화풍 한 덩어리
genres.mockup_args("package-print")   # {'template': 'package_board', ...}
genres.check_brief("b2b-saas", brief) # 브리프 단계 누락·형용사 경고
```

`load_recipe`는 스키마를 검증한다. 섹션 id 중복, 필수 증거·금지 패턴 누락,
목업 템플릿 참조 오류, 레지스트리↔파일의 `asset_type`/`mockup_template` 불일치는
로드 시점에 `GenreError`로 멈춘다(조용히 넘기지 않음). `package.inputs`가 대상
템플릿의 필수 입력을 모두 담았는지도 함께 확인한다.

## 정본·해설의 분리

- **JSON이 정본**이다. 에이전트·테스트·러너는 JSON을 읽는다
- **MD는 해설**이다. 왜 이 구조인지, 어떤 예시·금지가 있는지 사람에게 설명한다
- 둘이 어긋나면 JSON이 이긴다. MD를 고칠 때는 JSON의 키 이름을 그대로 인용한다
