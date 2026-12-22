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
콘테스트 실전 1페이지 7단계 직선 SOP·플랫폼별 AI 고지/비AI Opt-Out 템플릿은
[`docs/CONTEST_PLAYBOOK.md`](../CONTEST_PLAYBOOK.md) §0·§2.1을 함께 본다.

```
① 레퍼런스 수집 ─▶ ② 디자인 컨트랙트 고정 ─▶ ③ 직접 구현(HTML/CSS/SVG)
                                                    │
       ⑤ Craft CLI 목업 포장 ◀─ ④ 비평/검수 루프 ◀──┘
```

- **②.5 소재 생성(선택)** — 사진 자리가 비어 있으면 `visual_hybrid`로 시연용 실사를
  만든다. 화면 설계가 아니라 사진 자리를 채우는 단계이며, ③ 구현 **전이나 도중**에
  낀다. 표면 계약(`surface_scope`·`svg_scope`·`rights_policy`)은 ②에서 고정한다.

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

`opendevbrowser` 스킬을 로드해 실서비스 화면을 수집한다. 헤드리스 서버에서
`inspiredesign harvest`를 돌릴 때는 `DISPLAY=:99` + `--browser-mode managed`로
**명시 `--url` 4~5개**와 **구체적 제품·섹션 키워드 브리프**를 넣고, JSON 요약만
믿지 말고 `visual-evidence/<id>/viewport.png`를 직접 확인한다
(세부 주의사항은 [`docs/CONTEST_PLAYBOOK.md`](../CONTEST_PLAYBOOK.md) §0). 수집 시 반드시 남긴다:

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

색은 브랜드 토큰(`brand.design_palette` / `sonagi-assets` SSOT) 또는 한국형 15개 업종
도메인 시드(`graphs/config/genres/domain_seeds_kr.json`)에서 가져온다.
임의 hex를 발명하지 않는다. 컨트랙트에 적은 역할 이름만 구현에서 쓴다.

```bash
# 업종별 16 HEX(WCAG AA) + 상업 무료 한글 서체 + 2-패스 자가 반박 블록 생성
python3 -m graphs.adapters.domain_seeds --query "프리미엄 스페셜티 커피 로스터리 상세페이지"
```

구현에 들어가기 전에 `CONTRACT.md`에 **2-패스 자가 반박(2-Pass Self-Rebuttal) 5줄**을
반드시 채워 AI 기본 톤(`#F4F1EA`+`#D97757` 테라코타, 다크 보라/인디고 네온)과
템플릿 크롬 남발을 차단한다([`docs/CONTEST_PLAYBOOK.md`](../CONTEST_PLAYBOOK.md) §0).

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

# 실 실행은 사람이 GPU 접근 권한으로 직접. CI·테스트는 실행하지 않는다
python3 scripts/visual_hybrid.py --run --mode refine-tile --preset care-interior \
  --input draft.png --output out/space.png \
  --prompt "calm counseling interior, soft morning light"
```

- **GPU 가드**: `mindulle-gp66`은 공유 GPU다. 시작 전에 `nvidia-smi`로 외부 연산을
  확인하고, 있으면 `GpuBusyError`로 아무 것도 시작하지 않는다. 끝나면
  `ondemand.sh stop`을 `finally`로 내려 VRAM을 0 MiB로 돌려놓는다.
- **Cloud 503 폴백**: `--draft-source cloud`는 초안을 **한 번만** 요청한다. `503
  No capacity`·타임아웃이면 재시도 없이 로컬 입력으로 즉시 폴백하고, 무엇이었는지
  `draft.reason`(`cloud_ok`·`http_503`·`timeout`…)에 남긴다.
- **장르 LoRA(선택)**: `--lora <파일>.safetensors[:강도]`는 체크포인트 뒤에
  `LoraLoader`를 끼운다. 없으면 기존 경로 그대로다.
- **출처(provenance)**: 산출물 옆 `manifest.json`에 `origin="generated"`, `preset`·
  `checkpoint`·`control_type`·`denoise`·`seed`·`lora`, `output_sha256`,
  `ai_disclosure` 고지 문구를 남긴다.

`rights_policy=ai_demo_disclosed`인 장르에서는 고지 문구가 화면·문서에 있어야
비평 게이트가 통과한다. 로고·일러스트·아이콘 콘테스트처럼 AI가 금지된 곳에는
생성 소재를 쓰지 않는다([`docs/CONTEST_PLAYBOOK.md`](../CONTEST_PLAYBOOK.md) §2).

## ②.7 흑백 뼈대 3안 브레이크 (선택 — `spec.fidelity="wireframe"`)

색·카피·이미지를 입히기 전에 **구조**를 먼저 고정한다. `entry_pack`을
`spec.fidelity="wireframe"`으로 실행하면 서로 다른 아키타입 3안(포스터 히어로·
에디토리얼 스플릿·매거진 그리드)을 1200×900 흑백 SVG로 보여주고, 사람이 1~3개를
고른 뒤에야 변주·렌더로 넘어간다. 2단계 HITL이다.

```bash
# 1단계: 뼈대 3안 승인 → 2단계: 최종 후보 승인
scripts/contest_entry.sh briefs/acme-web.json web
```

- 뼈대는 결정론이다. 4색(`#111111`·`#9a9a9a`·`#d8d8d8`·`#ffffff`)만 쓰고
  `<image>`·그라디언트·필터·외부 폰트·실제 브리프 문장을 넣지 않는다.
- 게이트는 fail-closed다: 정확히 3개·1200×900·4색·금지 요소 0·허용 라벨·
  구조 시그니처 상이(IoU < 0.55). 3개를 못 채우면 `WireframeGateError`로 멈춘다.
- 승인은 3안 SHA-256 지문에 묶인다. 지문이 바뀌면 `stale`로 되돌린다.
- 선택한 아키타입 밖으로 변주가 새지 않도록 `variants`가 `spec.layouts`를 좁힌다.
- `fidelity`가 없으면 기존 경로가 바뀌지 않는다. 구조 카탈로그 정본은
  `graphs/adapters/wireframes.py`, 콘테스트 절차는
  `docs/CONTEST_PLAYBOOK.md §5.3`이다.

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

### 라이브 감사 → 축 팩 순서 (제출·발행 전 필수)

포장하거나 발행하기 **전에** 두 게이트를 순서대로 통과한다.

1. **라이브 감사** — 헤드리스 Chromium으로 실제 렌더를 측정해 `dom_audit.json`을
   만든다. 뷰포트 1440×900·768×1024·390×844, `?lang=ko`, `dark`를 훑는다.

   ```bash
   python3 scripts/live_design_audit.py \
     --url https://preview.example/page --profile dom_static \
     --radius-px 4 --lang ko --theme light \
     --out dom_audit.json --fail-on-gate
   ```

   `--fail-on-gate`가 `summary.passed=false`에서 종료 코드 1을 낸다. 게이트 실패를
   보고만 하고 넘기지 않는다. 미측정 지표는 `null`이며 `not_verified`로 남는다.

2. **축 팩 판정** — 표면에 맞는 팩을 고른다.

   | 표면 | 팩 | REJECT 게이트(축 판정 전 탈락) |
   | --- | --- | --- |
   | 포트폴리오·제출 보드 묶음 | `portfolio` | G1 기여도 불명 · G2 열람 불가 · G3 기밀·개인정보(연락처) 노출 |
   | 모션·영상·UI 모션 | `motion` | G1 스펙 위반 · G2 재생 불가 · G3 안전영역 침범 |

   REJECT 게이트에 걸린 후보는 다른 축에서 이겨도 승자가 될 수 없다. 고친 뒤
   다시 판정한다. `portfolio`의 G3은
   [`docs/CONTEST_PLAYBOOK.md`](../CONTEST_PLAYBOOK.md)의 연락처·외부 링크 금지와
   같은 것을 본다. 점수는 없고, 자리 교환 재검으로 한쪽 쏠림을 확인한다.

## ⑤ Craft CLI 목업 포장

검수를 통과한 구현물을 플랫폼 제출용 보드로 포장한다. **검수 뒤에** 포장한다 —
보드는 검수를 대체하지 않고, 포장을 먼저 하면 구현이 보드에 맞춰 왜곡된다.
헤드리스 Craft CLI만 쓴다(GUI·GPU·ComfyUI 없음).

```bash
python3 scripts/mockup_pack.py --list

python3 scripts/mockup_pack.py web_thumb_1200x900 \
  --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
  --text title="Operations dashboard" --text subtitle="B2B SaaS · 제품 UI" \
  --out out/web

# 라우드소싱·99designs 1:1 대표 커버 (풀블리드)
python3 scripts/mockup_pack.py loud_cover_1200x1200 \
  --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
  --out out/cover

# 스튜디오 프로필 상단 배너 (좌측 470px 안전 구역)
python3 scripts/mockup_pack.py studio_banner_1920x240 \
  --input mood=studio-mood.png --out out/banner

# 제출 풀 패키지 (1:1 썸네일 + 1920px 세로 보드 + 오버뷰 + WebP)
python3 scripts/mockup_pack.py storyboard_1920 \
  --input desktop=shot-desktop.png --input desktop_full=shot-full.png \
  --input mobile=shot-mobile.png --out out/storyboard
```

| 장르·표면 | 목업 템플릿 | 크기 | 엔진 |
| --- | --- | --- | --- |
| `b2b-saas` | `web_thumb_1200x900` | 1200×900 | `designcraft` |
| `d2c-commerce` | `mobile_board` | 1600×1000 | `designcraft` |
| `package-print` | `package_board` | 1600×1200 | `designcraft` |
| `studio-creative` | `web_thumb_1200x900` | 1200×900 | `designcraft` |
| 라우드소싱·99designs 목록 | `loud_cover_1200x1200` | 1200×1200 | `html` |
| 스튜디오 프로필 상단 | `studio_banner_1920x240` | 1920×240 | `html` |
| 제출 풀 패키지 | `storyboard_1920` | 1920×auto | `html_bundle` |

템플릿은 `graphs/config/mockups/*.json`에 있고, 러너는 `graphs/adapters/mockups.py`다.

### `bleed_mode` 게이트는 fail-closed다

HTML 템플릿 3종(`loud_cover_1200x1200`·`studio_banner_1920x240`·`storyboard_1920`)은
`bleed_mode="full_bleed"`다. 액자형(`framed`) 보드처럼 외곽 매트를 두지 않고 캔버스를
작품 색으로 채우므로 검사가 다르다.

- `content_ratio`는 배경 아닌 픽셀 비율 0.05~**0.995** (전면 배경 허용)
- `edge_band_variance`는 16px 가장자리 밴드 분산 ≥ 0.5(단색 크롭·빈 여백 방지)
- `no_dom_overflow`는 `scrollWidth ≤ viewportWidth`, `scrollHeight ≤ viewportHeight`,
  하단 클리핑 0건 — `storyboard_1920`의 동적 높이 보드에 필수
- `safe_left_zone`은 전경 최소 X ≥ `safe_left_px`(`studio_banner_1920x240` = 470px)
- `dimensions`는 목표 크기와 정확히 일치(`auto` 높이는 렌더 후 확정값)

하나라도 어긋나면 `MockupGateError`로 **멈춘다**. 게이트를 통과하지 못한 PNG는
"보기엔 괜찮다"며 올리지 않는다. 실측값·`dom_metrics`는 `manifest.json`에 남는다.

`storyboard_1920`은 입력 이미지 비율로 높이를 계산한 뒤 Chromium에서
`scrollHeight`와 `.board` 마지막 자식 하단을 실측해 짝수 뷰포트로 다시 캡처한다
(`03-desktop-full-1920x{h}`는 `fullpage`/`scenes4` 모드, `04-multiview-mobile-1920x{h}`).
`scrollHeight > viewportHeight`이거나 자식이 뷰포트 아래로 잘리면 `no_dom_overflow`가
즉시 차단한다. 자세한 문법·게이트는 `docs/MOCKUP_PACKAGING.md`를 본다.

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
- [ ] 표면 계약(`surface_scope`·`svg_scope`·`rights_policy`)을 컨트랙트에 적었다
- [ ] `client-bespoke`면 하우스 토큰·내부 티켓·로컬 경로·연락처가 남지 않았다
- [ ] 제출 표면이면 `portfolio`(또는 `motion`) 팩 REJECT 게이트에 걸린 후보가 없다
- [ ] 목업이 게이트(정확한 크기·비-blank·`bleed_mode`·DOM 오버플로 0)를 통과했다
- [ ] 연락처·제3자 소재 정책을 지켰다(`docs/CONTEST_PLAYBOOK.md`)
