---
title: 레퍼런스-퍼스트 제작 루틴 (상업 장르 공통 진입)
description: >
  상업 외주물을 만들 때 장르 레시피를 여는 공통 절차. 레퍼런스 수집 →
  디자인 컨트랙트 고정 → 직접 구현 → 비평/검수 루프 → Craft CLI 목업 포장.
  에이전트(artisan·sonagi-graph 호출부)와 사람이 같은 순서를 공유한다.
---

# 레퍼런스-퍼스트 제작 루틴

상업 장르 4종(`b2b-saas`, `d2c-commerce`, `package-print`, `studio-creative`)은
모두 이 루틴으로 들어간다. 장르별 차이는 `docs/genres/<장르>.md`와
`graphs/config/genres/<장르>.json`에 있고, **순서는 같다.**

```
① 레퍼런스 수집 ─▶ ② 디자인 컨트랙트 고정 ─▶ ③ 직접 구현(HTML/CSS/SVG)
                                                    │
       ⑤ Craft CLI 목업 포장 ◀─ ④ 비평/검수 루프 ◀──┘
```

## 0. 장르를 먼저 고정한다

레퍼런스를 찾기 전에 장르를 고른다. 장르가 없으면 레퍼런스가 취향 수집으로
흐르고, 컨트랙트가 없다.

```python
from graphs.adapters import genres

genres.list_recipes()          # ['b2b-saas', 'd2c-commerce', 'package-print', 'studio-creative']
recipe = genres.load_recipe("b2b-saas")
recipe.required_proofs         # 채워야 하는 증거
recipe.anti_patterns           # 이 장르에서 하면 안 되는 것
recipe.design_contract         # 그리드·타이포·색 역할의 기본값
genres.mockup_args("b2b-saas") # {'template': 'web_thumb_1200x900', 'inputs': [...]}
```

브리프가 모호하면 `genres.check_brief(장르, 브리프)`로 놓친 증거와 위험한
형용사를 먼저 본다. 이건 판정이 아니라 **작업 전 체크리스트**다.

## ① 레퍼런스 수집 (opendevbrowser / 자산 허브)

증거는 두 곳에서 온다. 둘 다 **라이선스 범위를 기록**하고 쓰는 것이 원칙이다.

| 원천 | 무엇을 얻나 | 도구 |
| --- | --- | --- |
| 자산 허브 (`sonagi-assets`) | 스타일 축·팔레트·타이포 레퍼런스, 큐레이션된 스크린 | `craft.scout_references` / asset hub |
| 실서비스 (public URL) | 경쟁·유사 장르의 실제 화면 구조 | `opendevbrowser` |

### 자산 허브

```python
import craft

brief = craft.parse_brief("B2B SaaS 운영 대시보드 랜딩 — 차분하고 신뢰감 있게")
report = craft.scout_references(brief, items)  # 주제어 + 역할 쿼터
report["references"]   # name·role·score·reason, license_scope=bundle/output만
report["shortfall"]    # 못 채운 역할과 이유 — 억지로 메우지 않는다
```

### opendevbrowser

`opendevbrowser` 스킬을 로드해 실서비스 화면을 수집한다. 수집 시 반드시 남긴다:

- **출처 URL과 캡처 시각**
- **무엇을 참고했는지**(레이아웃·타이포·색·상호작용 중 어느 축인지)
- **그대로 베끼지 않는다**: 구조 원리만 추출하고 카피·이미지·로고는 재사용 금지

레퍼런스 5~8건이면 충분하다. 30건을 모으면 판단이 흐려진다. 장르 축이
흔들릴 때만 한 번 더 모은다.

## ② 디자인 컨트랙트 고정

레퍼런스에서 **값**을 뽑아 컨트랙트로 굳힌다. 컨트랙트는 구현 전에 문서 한 장으로
남기고, 구현 중에 바꾸지 않는다(바꾸려면 이유를 적고 다시 고정).

레시피의 `design_contract`가 기본값을 준다. 프로젝트에 맞게 덮어쓰되, 비운 키는
두지 않는다.

```jsonc
{
  "genre": "b2b-saas",
  "grid":     { "columns": 12, "gutter_px": 24, "max_content_px": 1200, "section_rhythm_px": [96, 128, 160] },
  "type":     { "display": "clamp(40px,5vw,64px)", "body": "17px/1.65", "meta": "13px/1.4" },
  "palette":  { "background": "...", "surface": "...", "ink": "...", "muted": "...", "accent": "...", "accent-strong": "..." },
  "spacing":  "4px 배수, 섹션 리듬 3단만",
  "motion":   "등장 1회 120~200ms 감속 이징",
  "evidence": ["제품 UI 캡처", "지표 조건", "고객 로고 권한"]
}
```

색은 브랜드 토큰(`brand.design_palette` / `sonagi-assets` SSOT)에서 가져온다.
임의 hex를 발명하지 않는다. 컨트랙트에 적은 역할 이름만 구현에서 쓴다.

### 표면·SVG 계약을 컨트랙트에 함께 적는다 (#151)

장르 레시피의 `surface_scope`·`svg_scope`·`rights_policy`를 그대로 컨트랙트에
옮긴다. 고객 맞춤(`client-bespoke`)이면 구현 전에 하우스 흔적을 지울 목록을
정한다.

```jsonc
{
  "surface_scope": "client-bespoke",
  "svg_scope": "diagrams_and_icons_only",
  "style_separation_rule": "민들레 2px·오프셋 섀도우·모노스페이스 코드 해제.",
  "rights_policy": "ai_demo_disclosed",
  "hybrid_preset": "care-interior"
}
```

- `client-bespoke`면 `--mds-*`·`MDS-*`/`GRAPH-*`·`/home/ubuntu/`·하우스 연락처가
  최종 산출물에 남으면 비평 게이트가 blocker로 떨어뜨린다.
- `svg_scope`가 `diagrams_and_icons_only`이면 히어로·공간·제품 자리를 대형
  일러스트 SVG로 채우지 않는다. 사진 자리는 실사 또는 생성 실사로 채운다.

## ②.5 소재 생성 (선택 — `visual_hybrid`)

공간·제품·질감 사진이 없으면 `graphs/adapters/visual_hybrid.py`로 시연용 실사를
만든다. 정본은 [`docs/DESIGN_PIPELINE.md`](../DESIGN_PIPELINE.md)다.

```bash
python3 scripts/visual_hybrid.py --list-presets
python3 scripts/visual_hybrid.py --plan --genre studio-creative --mode guided-generate
```

산출물은 `origin="generated"` + `ai_disclosure`를 manifest에 남긴다.
`rights_policy=ai_demo_disclosed`인 장르에서는 고지 문구가 화면·문서에 있어야
비평 게이트가 통과한다.

## ③ 직접 구현 (HTML/CSS/SVG)

`entry_pack`의 고정 SVG 스킨을 흉내 내지 않는다. **실제 HTML/CSS/SVG로 직접
구현**한다 — 이게 결선·우승권에 근접한 경로다(`#152` 배경 참조).

- 의미 있는 DOM: 섹션마다 `<section>` + 제목 계층
- 타이포는 컨트랙트의 scale만. 새 clamp를 즉석에서 만들지 않는다
- 도식은 손으로 쓴 SVG(노드 4~6개, 2px 선)
- 이미지 슬롯은 `alt`와 비율(8:10 세로 등)을 먼저 정한다
- 모션은 hover/press만. `prefers-reduced-motion` 대체를 같이 쓴다
- 반응형은 브레이크포인트 3개(모바일/태블릿/데스크톱)로 검증한다

구현 결과는 `sonagi-graph`가 검수할 수 있게 **소스 트리 + 렌더 캡처**를 함께 남긴다.

## ④ 비평/검수 루프 (sonagi-graph #139·#140)

구현물을 두 층으로 검수한다.

| 층 | 그래프 | 무엇을 보나 |
| --- | --- | --- |
| 규칙 층 | `design_critique` 규칙 팩 | 소스 규칙(그리드·타이포·a11y·모션·컬러 토큰) |
| 판정 층 | `design_critique` 4축 | brief_fit·concept_logic·form_craft·distinctiveness |

```bash
# A/B 판정 (점수 없음, 자리 교환 재검)
python3 scripts/graph_cli.py run design_critique --input '{
  "brief": "B2B SaaS 운영 대시보드 랜딩",
  "asset_type": "landing",
  "candidate_a": {"id": "A", "image": "/path/a.png"},
  "candidate_b": {"id": "B", "image": "/path/b.png"}
}' --wait
```

- 규칙·축 정의는 **#139/#140 소유**다. 이 루틴은 팩 선택만 한다
  (`recipe.critique.packs`). 규칙을 여기서 고치지 않는다
- 규칙 층에서 blocker가 나오면 고친 뒤 다시 돌린다. 판정 층은 사람 게이트로 넘긴다
- `render` 규칙은 `candidate["dom_audit"]`가 있으면 **결정론으로** 평가하고, 없거나
  그 지표가 측정되지 않았으면 `not_verified`로 남는다 —
  "검사 못 했으면 발견 아님". 라이브 감사는 `scripts/live_design_audit.py`가 만든다
  (`docs/LIVE_DESIGN_AUDIT.md`)
- 축 팩은 공통 4 + 자산별(logo·landing·portfolio·motion). 7축 루브릭 매핑은
  `docs/DESIGN_CRITIQUE_RUBRIC_MAP.md`가 정본이다

## ⑤ Craft CLI 목업 포장

검수를 통과한 구현물을 플랫폼 제출용 보드로 포장한다. 헤드리스 Craft CLI만
쓴다(GUI·GPU·ComfyUI 없음).

```bash
python3 scripts/mockup_pack.py --list

python3 scripts/mockup_pack.py web_thumb_1200x900 \
  --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
  --text title="Operations dashboard" --text subtitle="B2B SaaS · 제품 UI" \
  --out out/web
```

| 장르 | 목업 템플릿 | 크기 |
| --- | --- | --- |
| `b2b-saas` | `web_thumb_1200x900` | 1200×900 |
| `d2c-commerce` | `mobile_board` | 1600×1000 |
| `package-print` | `package_board` | 1600×1200 |
| `studio-creative` | `web_thumb_1200x900` | 1200×900 |

템플릿은 `graphs/config/mockups/*.json`에 있고, 러너는 `graphs/adapters/mockups.py`다.
자세한 문법·게이트는 `docs/MOCKUP_PACKAGING.md`를 본다.

## 순서를 지키는 이유

- 레퍼런스 없이 구현하면 컨트랙트가 취향이 되고, 검수에서 축이 흔들린다
- 컨트랙트 없이 구현하면 수정 요청이 올 때마다 값이 바뀐다
- 검수 없이 포장하면 목업이 결함을 가린다(보드는 검수를 대체하지 않는다)
- 포장을 먼저 하면 구현이 보드에 맞춰 왜곡된다

## 체크리스트

- [ ] 장르를 골랐고 레시피를 읽었다
- [ ] 레퍼런스 출처·라이선스·참고 축을 기록했다
- [ ] 디자인 컨트랙트를 문서로 고정했다(색은 토큰에서)
- [ ] HTML/CSS/SVG로 직접 구현했고 3브레이크포인트에서 확인했다
- [ ] `design_critique` 규칙 층에서 blocker가 없다
- [ ] `scripts/live_design_audit.py`로 `dom_audit.json`을 만들어 `render` 규칙을 실행했다
      (1440·768·390 + `?lang=ko`·dark) — 미측정(`null`) 항목만 `not_verified`로 남았다
- [ ] `render`·`human` 규칙의 `not_verified`를 사람이 확인했다
- [ ] 목업이 게이트(정확한 크기·비-blank)를 통과했다
- [ ] 연락처·제3자 소재 정책을 지켰다(`docs/CONTEST_PLAYBOOK.md`)
