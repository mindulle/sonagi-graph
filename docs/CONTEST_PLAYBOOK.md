# 콘테스트 플레이북 — 99designs · 라우드소싱

콘테스트 엔트리를 만들고 제출할 때 지키는 규칙. 실행 방법은
`routines/contest-entry.md`, 렌더 경로는 `docs/REMOTE_RENDER.md`를 본다.
보드·커버·배너 포장은 [`docs/MOCKUP_PACKAGING.md`](MOCKUP_PACKAGING.md),
표면 계약·2.5단계 소재는 [`docs/DESIGN_PIPELINE.md`](DESIGN_PIPELINE.md),
레퍼런스-퍼스트 공통 절차는 [`docs/genres/reference-first-routine.md`](genres/reference-first-routine.md),
라이브 감사는 [`docs/LIVE_DESIGN_AUDIT.md`](LIVE_DESIGN_AUDIT.md)가 정본이다.

> 플랫폼 약관은 바뀐다. 제출 직전에 콘테스트 브리프와 플랫폼 고객센터의 최신
> 안내를 다시 읽는다. 이 문서는 그때 확인할 항목을 고정한다.

## 0. 1페이지 7단계 직선 콘테스트 SOP (#176)

16개 LangGraph 그래프와 전체 스킬을 콘테스트 중에 다 열지 않는다. 실전에서는
**현역 그래프 2개(+선택 1개)와 핵심 스킬 5개만** 쓰고, 나머지 13개 도메인·인프라
그래프는 동결·무시한다.

- **현역 핵심 그래프 (2개 + 선택 1개)**
  1. `entry_pack` (`spec.fidelity="wireframe"` 흑백 3안 구조 브레이크 및 `print` 엔트리 검증용; 웹 최종 시안을 고정 SVG 스킨으로 뽑지 않음)
  2. `design_critique` (규칙 층 `landing`+`slop`+`client_bespoke` + A/B 무점수 4축 자리 교환 재검 + `zoom_patches.py` 확대 크롭)
  - *(선택)* `copywriting_craft` — 브리프 카피 클리셰 제거가 필요할 때만
- **콘테스트 중 동결·무시 그래프 (13개)**: `error_triage`, `market_intelligence`, `design_ops`, `design_token_sync`, `video_ops`, `editorial_verification`, `visual_consistency`, `motion_audit`(모션 콘테스트 제외), `knowledge_harvester`, `source_verification`, `taste_distill`, `fact_verification`, `scene3d_craft`(3D 콘테스트 제외).
- **현역 핵심 스킬 (5개)**: `sonagi-contest-sprint` · `opendevbrowser-design-agent` · `sonagi-ui-ops` · `mindulle-figma-standard` · `sonagi-print-ops`(인쇄 트랙 한정).

| 단계 | 목표 (권장 시간) | 단일 도구 / 명령 | 산출물 & 통과 게이트 |
| --- | --- | --- | --- |
| **1. Brief Intake** | 사실·제약·금지·장르 고정 (10분 하드스톱) | `sonagi-contest-sprint` (`intake.md`) + `genres.check_brief()` | 5칸 인테이크 + 장르 1종(`b2b-saas`/`d2c-commerce`/`package-print`/`studio-creative`) + AI 허용 여부 Go/No-Go |
| **2. Reference Harvest** | 경쟁·유사 실서비스 구조 근거 확보 (15분) | `DISPLAY=:99 npx opendevbrowser inspiredesign harvest --browser-mode managed` (명시 `--url` 4~5개 + 구체 제품 키워드 브리프) | `ready=true`, `ranked-references.json`, `visual-evidence/*/viewport.png` 직접 육안 확인 → 차용 3줄 / 배제 3줄 |
| **3. Wireframe 3-Way** | 색·카피 전 구조 3안 비교·잠금 (10분) | `graphs/adapters/wireframes.py` 또는 `entry_pack` (`spec.fidelity="wireframe"`) | 1200×900 흑백 3안 SVG(IoU < 0.55, SHA-256 지문 잠금) → **사람이 1안 선택·잠금** |
| **4. Domain Seed + 2-Pass Self-Rebuttal Contract** | 업종 토큰·한글 서체·카피·안티슬롭 확정 (20분) | `python3 -m graphs.adapters.domain_seeds --query "<브리프>"` → `CONTRACT.md` | 16 HEX(WCAG AA ≥ 4.5:1) + 상업 무료 서체 + `surface_scope="client-bespoke"` + **2-패스 자가 반박 5줄** 완료 |
| **5. Bespoke Build + Hybrid Visual** | 직접 구현 + 빈 사진 슬롯만 실사 보강 (2~4시간) | **Track A(웹/상세)**: HTML/CSS/SVG 섹션 분할 구현(1440/768/390) + AI 허용 시 `visual_hybrid.py` 1~3컷<br>**Track B(패키지/인쇄)**: `vectorcraft-cli`·`designcraft-cli` 네이티브 CMYK·별색 칼선 | 반응형 실구현물 + 3뷰포트 캡처 / 또는 `dieline`·`fold`·`art`·`barcode` 레이어 분리 전개도 |
| **6. Crop Critique Gate** | 결정론 결함 차단 + 확대 크롭 비평 (20분) | `scripts/live_design_audit.py --fail-on-gate` → `zoom_patches.py` → `design_critique` (`slop.json` + `client_bespoke.json` + A/B 4축 자리 교환 재검) | `blocker 0건` + 안티슬롭 경고 점검 + 확대 크롭 3장 육안 확인 + 하우스·연락처 누출 0건 |
| **7. Contest Board & Winner Source Handoff** | 제출 보드 포장(20분) + 우승 시 편집 원본 납품(1시간) | **출품**: `scripts/mockup_pack.py` (`loud_cover_1200x1200` + `storyboard_1920`)<br>**우승 납품**: Track A(`html.to.design` → `figma-console` → `.fig`) / Track B(Craft CLI 네이티브 CMYK·별색·아웃라인 PDF/X-4 + `.ai` → 10분 분판 검수) | 픽셀·DOM 게이트 통과 PNG 보드 + 동결 `manifest.json` / 우승 후 편집 원본 `.zip` |

### Step 2 실전 주의사항 (`opendevbrowser inspiredesign harvest` Caveats)

ARM64 헤드리스 호스트에서 `inspiredesign harvest`를 돌릴 때 아래 4가지를 반드시 지킨다:

1. **`DISPLAY=:99` 명시**: 기본 셸에 `DISPLAY`가 비어 있으므로 `DISPLAY=:99`를 붙여 `--browser-mode managed`로 실행한다(Chrome 확장 연결 없이 18~24초 내 완료).
2. **명시 URL 4~5개 입력 (`--url`)**: 쿠키/동의 모달이 뜨는 사이트는 `cookie_or_consent_modal`로 자동 탈락한다. 최소 3개 채택을 확보하려면 URL을 4~5개 함께 넣는다.
3. **구체적 제품·섹션 키워드 브리프**: `"Evaluate B2B SaaS layout..."` 같은 추상 메타 문장은 `off_brief_reference`(`ready=false`)로 차단된다. 실제 업종·제품 기능·핵심 섹션 키워드를 넣는다.
4. **JSON 요약만 믿지 말고 `viewport.png`를 직접 확인**: `ranked-references.json` 요약 필드에 상단 DOM 텍스트가 잘려 들어갈 수 있으며, 캡처 해상도는 `780×493` 축소 뷰포트 1장이다. 시각 판단은 `visual-evidence/<id>/viewport.png`를 직접 보고, 세밀한 1440px 리듬은 `live_design_audit.py`나 `opendevbrowser screenshot`으로 보강한다.

### Step 4 필수 게이트 — 2-패스 자가 반박 (`CONTRACT.md` 5줄 블록)

코드를 1줄이라도 쓰기 전에 `python3 -m graphs.adapters.domain_seeds --query "<브리프>"`로
업종 시드(`graphs/config/genres/domain_seeds_kr.json`)를 뽑고, 아래 **5줄 자가 반박 블록**을
`CONTRACT.md`에 채워 고정한다:

```markdown
### 2-Pass Self-Rebuttal (구현 전 필수 5줄)
1. **Pass 1 고유성 점검**: 이 팔레트·레이아웃·서체 조합은 비슷한 다른 의뢰에도 그대로 나올 AI 기본값이 아닌가? → (근거)
2. **Pass 2 의도적 이탈 1건**: 업종 시드 기본값에서 이 의뢰의 실제 물성·차별점에 맞춰 무엇을 왜 바꿨는가? → (변경점과 이유)
3. **대담함 단일 포인트 (Chanel Rule)**: 시선을 잡는 대담한 요소 1곳만 남기고 나머지 장식(ALL-CAPS 아이브로우·CTA `→`·비순차 `01/02/03`·중복 카드)은 덜어냈는가? → (확인)
4. **시각 클리셰 차단 확인**: `#F4F1EA`+`#D97757` 테라코타 기본 톤, `#0B0B0B`+보라/인디고 네온, 3열 아이콘 카드 반복, 근거 없는 `%` 수치가 0건인가? → (확인)
5. **권리·표면 분리 확인**: `client-bespoke` 표면에서 하우스 토큰(`--mds-*`)·연락처·외부 링크가 없고, AI 사용 여부(`client_assets_only` vs `ai_demo_disclosed`)가 브리프와 일치하는가? → (확인)
```

---

## 1. 기본 원칙

- 플랫폼이 요구한 이미지·장수·비율·형식은 **그대로** 올린다. 미리보기 링크나
  목업으로 대체하지 않는다.
- 제출 단계에서는 플랫폼이 요구한 형식만 올린다(보통 PNG/JPG, 로고는 벡터일 수
  있다). 요구하지 않은 편집 원본(SVG·AI·PDF)은 수상·결제 전에 넘기지 않는다.
- 엔트리·미리보기·프로필 어디에도 연락처를 넣지 않는다. 이메일, 전화, SNS,
  메신저 ID, QR이 해당한다. 포트폴리오 URL은 플랫폼 정책이 예외로 두는 경우가
  있지만, 우리는 내부 원칙으로 넣지 않는다.
- 같은 작품을 서로 다른 콘테스트에 재사용하지 않는다(내부 원칙). 플랫폼은
  참여작이 독창적이고 제3자 권리를 침해하지 않는다고 요구한다.

> 아래 §3~§5의 패키징·표면 계약·검증 게이트는 이 원칙을 **대체하지 않고 강화한다**.
> 보드를 예쁘게 만드는 일과 연락처·외부 링크·AI 고지 규칙을 지키는 일은 별개이며,
> 어느 한쪽도 다른 쪽의 예외가 되지 않는다.

## 2. 플랫폼 규칙

### 99designs

| 항목 | 규칙 | 확인 |
|---|---|---|
| 제출 형식 | JPG·PNG·GIF. 콘테스트별 픽셀·용량 상한이 있으니 업로드 화면의 안내를 따른다 | [What should I upload](https://support.99designs.com/hc/en-us/articles/204761815-What-should-I-upload-when-entering-a-contest-) |
| 썸네일 | 목록 노출용 1:1 비율. 잘라도 핵심이 보이게 만든다 | [Prepare entries](https://support.99designs.com/hc/en-us/articles/204761735-How-do-I-prepare-my-design-entries-for-contests) |
| 연락처 | 엔트리·댓글·프로필에 개인 연락처를 올릴 수 없다 | [Non-Circumvention Policy](https://support.99designs.com/hc/en-us/articles/360022405192-Non-Circumvention-Policy) |
| 외부 거래 | 플랫폼 밖에서 의뢰자와 직접 거래하지 않는다 | 같은 정책 |
| 제3자 소재 | 로고·일러스트·아이콘 콘테스트에는 스톡·제3자 이미지를 쓸 수 없다 | [Third-Party Material Policy](https://support.99designs.com/hc/en-us/articles/204109579-Third-Party-Material-Policy) |
| 생성형 AI | 로고·일러스트·버튼/아이콘 콘테스트에서는 AI 사용이 금지된다. 그 외에는 콘테스트·의뢰자가 허용한 범위에서만 쓰고 사용 사실을 밝힌다 | [AI in contests](https://support.99designs.com/hc/en-us/articles/28799850704532-Can-I-use-generative-AI-in-Design-Contests) |
| 권리 | 우승작 선정·결제 후 플랫폼 절차에 따라 권리가 이전된다. 탈락작의 권리 귀속은 콘테스트 약관을 확인한다 | 콘테스트 약관 |

### 라우드소싱

| 항목 | 규칙 | 확인 |
|---|---|---|
| 제출 형식 | 참여 단계에서는 썸네일과 상세 이미지를 올린다(형식은 브리프에서 확인한다). 로고·일러스트는 벡터를 요구할 수 있다 | [참여 시 유의사항](https://help.loud.kr/hc/ko/articles/4414096307865-%EC%BD%98%ED%85%8C%EC%8A%A4%ED%8A%B8-%EC%B0%B8%EC%97%AC-%EC%8B%9C-%EC%9C%A0%EC%9D%98%ED%95%A0-%EB%B6%80%EB%B6%84%EC%9D%80-%EB%AC%B4%EC%97%87%EC%9D%B8%EA%B0%80%EC%9A%94) |
| 원본 파일 | 우승작으로 선정되면 플랫폼이 지정한 방법으로 고해상도 원본을 업로드한다 | [콘테스트 이용약관](https://help.loud.kr/hc/ko/articles/42054012912025) |
| 권리 | 의뢰자는 우승작만 사용할 수 있다. 탈락작 저작권은 참여자에게 있다 | [참여작 사용](https://help.loud.kr/hc/ko/articles/4413987982489) |
| 생성형 AI | AI 원본 리소스의 저작권은 양도할 수 없다. 2차 창작물만 양도·활용할 수 있다 | [AI 참여 주의](https://designercenter.loud.kr/hc/ko/articles/29053537968025) |
| 직접 거래 | 플랫폼 밖 연락·거래는 약관 위반이 될 수 있다 | [콘테스트 이용약관](https://help.loud.kr/hc/ko/articles/42054012912025) |

> 99designs의 픽셀·용량 수치는 고객센터 문서마다 표현이 다르다. 숫자를 외우지
> 말고 제출 화면에 표시된 상한을 그대로 따른다.

### 2.1 플랫폼 제출용 AI 고지 / 비AI Opt-Out 복사 템플릿 (#176)

브리프의 AI 허용 여부에 따라 아래 두 트랙 중 하나를 골라 작품 설명란에 그대로
복사해 붙여 넣는다. 로고·일러스트·아이콘 등 생성형 AI 금지 콘테스트에서는
**반드시 트랙 2 (100% Non-AI Opt-Out)**만 사용한다.

#### 트랙 1 — AI-Hybrid 투명 고지 (3줄 템플릿, AI 허용 콘테스트 전용)

**라우드소싱 (한국어 3줄)**
```text
[제작 방식 안내] 본 시안의 일부 배경/무드 보조 이미지에만 상업적 사용이 허용된 생성형 AI 베이스 소재를 활용했습니다.
전체 레이아웃 설계, 한국어 타이포그래피(상업 무료 OFL 서체), 벡터 도식/칼선 및 코드 조판은 100% 직접 작업한 2차 창작물입니다.
우승 확정 시 의뢰자께서 자유롭게 수정·발주하실 수 있는 편집 가능 원본(Figma .fig 또는 네이티브 CMYK .ai/PDF/X-4)과 사용 폰트 안내서를 함께 납품합니다.
```

**99designs (English 3-Line Template)**
```text
[Process Disclosure] Commercial-safe generative AI base imagery was used strictly for supporting mood/background visual slots as permitted by this brief.
All layout architecture, typography (100% commercially free OFL fonts), vector diagrams/dielines, and HTML/CSS or print composition are 100% original human-authored work.
Upon selection, complete editable source files (Figma .fig or native CMYK .ai/PDF/X-4) and font license documentation will be delivered cleanly for full production use.
```

#### 트랙 2 — 100% Non-AI Opt-Out 트랙 (AI 금지·비AI 선호 콘테스트 전용)

**라우드소싱 (한국어 3줄)**
```text
[100% 비AI 제작 안내] 본 시안은 생성형 AI 이미지를 일절 사용하지 않았습니다(Generative AI 0%).
의뢰자 제공 사진 및 상업적 라이선스가 확인된 스톡 소재만을 바탕으로, 맞춤 한글 타이포그래피·기하학 벡터 도식·2D 모션(스타일 #6/#7)을 100% 직접 설계·조판했습니다.
우승 확정 시 권리 분쟁 우려 없는 편집 가능 원본 파일과 사용 소재·상업 무료 서체 출처 명세를 모두 함께 전달드립니다.
```

**99designs (English 3-Line Template)**
```text
[100% Non-AI Original Track] Zero generative AI imagery or assets were used anywhere in this entry (0% AI).
This design relies exclusively on client-provided photography / verified licensed stock paired with bespoke typography, original geometric vector diagrams, and 2D motion craftsmanship (Styles #6/#7).
Upon selection, clean editable source files along with full font and licensed-asset provenance notes will be handed over without rights ambiguity.
```

## 3. 시각 패키징 — 제출 화면에 올릴 보드

콘테스트는 "작품 파일"만 받지 않는다. 목록용 1:1 썸네일, 상세 보드, 프로필
배너까지 한 묶음으로 본다. 이 묶음을 만드는 정본은
[`docs/MOCKUP_PACKAGING.md`](MOCKUP_PACKAGING.md)이고, 여기서는 콘테스트에서
어떤 템플릿을 쓰는지만 고정한다.

```bash
python3 scripts/mockup_pack.py --list

# 1:1 풀블리드 대표 커버 (라우드소싱·99designs 목록 그리드)
python3 scripts/mockup_pack.py loud_cover_1200x1200 \
  --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
  --text title="브랜드의 서사를\n*작동하는 웹*으로." --out out/cover

# 스튜디오 프로필 상단 배너 (좌측 470px 안전 구역)
python3 scripts/mockup_pack.py studio_banner_1920x240 \
  --input mood=studio-mood.png --out out/banner

# 제출 풀 패키지: 1:1 썸네일 + 1920px 세로 보드 + 오버뷰 + WebP
python3 scripts/mockup_pack.py storyboard_1920 \
  --input desktop=shot-desktop.png --input desktop_full=shot-full.png \
  --input mobile=shot-mobile.png --out out/storyboard
```

| 표면 | 템플릿 | 크기 | 무엇을 올리나 |
| --- | --- | --- | --- |
| 콘테스트 목록 썸네일 | `loud_cover_1200x1200` | 1200×1200 | 브랜드 색으로 꽉 채운 1:1 대표 커버 + 핵심 카피 + 데스크톱/모바일 목업 |
| 스튜디오·프로필 상단 | `studio_banner_1920x240` | 1920×240 | 좌측 470px를 비운 배너 + 스튜디오 정체성·스펙 필 |
| 제출 풀 패키지 | `storyboard_1920` | 1920×auto | 1:1 썸네일 + 1920px 세로 보드 5장(동적 높이 2장 포함) + 오버뷰 시트 + WebP |

`storyboard_1920`은 **동적 높이**다. 입력 이미지 비율로 높이를 계산한 뒤
Chromium에서 `scrollHeight`와 마지막 자식 하단을 실측해 짝수 높이로 다시
캡처한다. `03-desktop-full-1920x{h}`·`04-multiview-mobile-1920x{h}`가 여기
해당하고, `fullpage`·`scenes4` 두 모드를 쓴다.

### `bleed_mode` 게이트는 fail-closed다

세 HTML 템플릿은 모두 `bleed_mode="full_bleed"`다. 액자형(`framed`) 보드처럼
외곽에 매트를 두지 않고 캔버스를 작품 색으로 채우므로, 검사 항목이 다르다.

| 검사 | `full_bleed`에서 보는 것 |
| --- | --- |
| `dimensions` | 목표 크기와 정확히 일치(`auto` 높이는 렌더 후 확정값) |
| `content_ratio` | 배경 아닌 픽셀 비율이 0.05~**0.995** (전면 배경 허용) |
| `edge_band_variance` | 16px 가장자리 밴드 분산 ≥ 0.5 — 단색 크롭·빈 여백 방지 |
| `no_dom_overflow` | `scrollWidth ≤ viewportWidth`, `scrollHeight ≤ viewportHeight`, 하단 클리핑 0건 |
| `safe_left_zone` | 전경 최소 X ≥ `safe_left_px` (`studio_banner_1920x240` = 470px) |
| `stddev`·`colors`·`bytes` | 비-blank·색 수·최소 용량(공통) |

하나라도 어긋나면 `MockupGateError`로 **멈춘다**. 게이트를 통과하지 못한 PNG를
"보기엔 괜찮다"며 올리지 않는다. 실측값과 `dom_metrics`는 `manifest.json`에
남으므로, 제출 기록과 함께 보관한다.

> 보드는 검수를 대체하지 않는다. §5의 검증 게이트를 통과한 구현물만 포장한다.
> 포장을 먼저 하면 구현이 보드에 맞춰 왜곡된다.

포장 결과물 중 **플랫폼이 요구한 이미지(PNG/JPG/WebP)만** 올린다. 재현 원본
(`*.designcraft`), `manifest.json`, 합성 소재의 `manifest.json`은 내부 기록용이며
수상·결제 전에는 넘기지 않는다(§1·§7). `manifest.json`은 제출 기록과 함께
보관하되 업로드 목록에는 넣지 않는다.

## 4. 표면 계약과 2.5단계 소재

콘테스트 출품작의 표면은 **의뢰자에게 보이는 표면**이다. 내부 작업물과 같은
규칙으로 만들면 하우스 토큰·내부 티켓·로컬 경로가 새어 나간다. 그래서 장르
레시피의 표면 계약을 출품작에도 그대로 적용하고, 출품작은 `client-bespoke`로
취급한다.

| 키 | 값 | 콘테스트에서의 뜻 |
| --- | --- | --- |
| `surface_scope` | `client-bespoke` | 의뢰자·플랫폼에 보이는 표면. 하우스 흔적을 지운다 |
| `svg_scope` | `diagrams_and_icons_only` | SVG는 도식·아이콘 전용. 히어로·공간·제품 자리를 대형 일러스트 SVG로 채우지 않는다 |
| `rights_policy` | `client_assets_only` \| `ai_demo_disclosed` | 고객 자산만 / AI 시연물 고지 후 사용 |
| `style_separation_rule` | 문장 | 어떤 민들레 하우스 스타일(2px 선·오프셋 섀도우·모노스페이스 코드 등)을 해제하는지 |
| `hybrid_preset` | 화풍 프리셋 id | 2.5단계 소재 생성 프리셋 |

`client-bespoke` 표면에서 `--mds-*` 하우스 토큰, `MDS-*`·`GRAPH-*` 내부 티켓,
`/home/ubuntu/` 로컬 경로, 하우스 연락처·URL이 최종 산출물에 남으면
`design_critique`가 blocker로 떨어뜨린다. 규칙 정본은
`graphs/config/design_critique/rules/client_bespoke.json`, 흐름은
[`docs/DESIGN_PIPELINE.md`](DESIGN_PIPELINE.md) §4다.

> **기본 텍스트 주의**: `studio_banner_1920x240`의 기본 카피에는 하우스 스튜디오
> 이름이 들어 있다. 고객 출품작을 포장할 때는 `--text`로 의뢰 브랜드 카피로
> 덮어쓴다. 하우스 이름·연락처·URL이 보드에 남으면 하우스 누출 규칙에 걸린다.

### ②.5단계 — 시연용 실사 만들기 (`visual_hybrid`)

공간·제품·질감 사진이 없으면 `scripts/visual_hybrid.py`로 시연용 실사를 만든다.
이 단계는 화면을 설계하는 일이 아니라 **사진 자리를 채우는 일**이다.

```bash
# 프리셋 목록 / GPU 없이 계획만
python3 scripts/visual_hybrid.py --list-presets
python3 scripts/visual_hybrid.py --plan --mode refine-tile --genre studio-creative

# 장르 LoRA + ControlNet (계획 확인)
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --genre studio-creative --control-type canny --lora editorial-ink.safetensors:0.85

# 실 실행 — 사람이 GPU 접근 권한으로 직접. CI·테스트는 절대 실행하지 않는다
python3 scripts/visual_hybrid.py --run --mode refine-tile --preset care-interior \
  --input draft.png --output out/space.png \
  --prompt "calm counseling room, soft morning light"
```

- **GPU 가드**: `mindulle-gp66`은 공유 GPU다. 시작 전에 `nvidia-smi`로 외부 연산
  프로세스를 확인하고, 있으면 `GpuBusyError`로 **아무 것도 시작하지 않는다**.
  끝나면 `ondemand.sh stop`을 `finally`로 내려 VRAM을 0 MiB로 돌려놓는다.
- **Cloud 503 폴백**: `--draft-source cloud`는 초안을 **한 번만** 요청한다.
  `503 No capacity`나 타임아웃이면 재시도하지 않고 로컬 입력으로 즉시 폴백한다.
  `draft.reason`에 `cloud_ok`·`http_503`·`timeout` 중 무엇이었는지 남는다.
- **장르 LoRA (선택)**: `--lora <파일>.safetensors[:강도]`는 체크포인트 뒤에
  `LoraLoader`를 끼운다. 없으면 기존 경로 그대로다.
- **출처(provenance)**: 산출물 옆 `manifest.json`에 `origin="generated"`,
  `preset`·`checkpoint`·`control_type`·`denoise`·`seed`·`lora`, `output_sha256`,
  그리고 `ai_disclosure` 고지 문구가 남는다.

`rights_policy=ai_demo_disclosed`인 표면에서는 화면·문서에 AI 고지가 있어야
비평 게이트가 통과한다. 고지는 `manifest.json`의 `ai_disclosure` 문구를 그대로
쓰고, 플랫폼 신고 절차(§2)와 어긋나지 않는지 제출 전에 확인한다. 로고·일러스트·
버튼/아이콘 콘테스트처럼 AI가 금지된 곳에는 생성 소재를 쓰지 않는다.

## 5. 제출 전 검증 게이트

포장 전에 두 층으로 검증한다. 순서를 바꾸지 않는다: **규칙 층 blocker → 라이브
감사 → 축 판정(사람) → 포장 → 제출**.

### 5.1 라이브 감사 (`scripts/live_design_audit.py`)

소스 규칙은 코드에 적힌 값만 본다. 실제 브라우저 렌더를 헤드리스 Chromium으로
열어 `dom_audit.json`을 만든다.

```bash
python3 scripts/live_design_audit.py \
  --url https://preview.example/page --profile dom_static \
  --radius-px 4 --lang ko --theme light \
  --out dom_audit.json --fail-on-gate
```

- 뷰포트 1440×900·768×1024·390×844, `?lang=ko`, `dark`를 기본으로 훑는다.
- `overflow`·`consoleErrors`·`brokenImages`·`koreanWordBreakOk`·`smallTargetsCount`·
  `internalLeaks`·`keyboardReachable` 같은 항목을 결정론으로 측정한다.
- `--fail-on-gate`는 `summary.passed=false`일 때 종료 코드 1이다. 게이트 실패를
  "보고만" 하고 넘기지 않는다.
- 측정하지 못한 항목은 `null`이다. `null`은 통과도 실패도 아니며, 규칙 층이
  `not_verified`로 분리한다("검사 못 했으면 발견 아님"). 사람이 따로 확인한다.

정본은 [`docs/LIVE_DESIGN_AUDIT.md`](LIVE_DESIGN_AUDIT.md)다.

### 5.2 `design_critique` — `portfolio`·`motion` 팩

제출 표면에 맞는 축 팩을 고른다. 공통 4축(brief_fit·concept_logic·form_craft·
distinctiveness) 위에 얹는다. 점수는 없다.

| 표면 | 팩 | 축 | REJECT 게이트 |
| --- | --- | --- | --- |
| 포트폴리오·제출 보드 묶음 | `portfolio` | target_fit·selection·role_clarity·narrative·visual_craft·evidence·scannability | G1 기여도 불명 · G2 열람 불가 · G3 기밀·개인정보 노출 |
| 모션 자산(영상·UI 모션) | `motion` | easing·stagger·audio_sync·composition·anticipation·continuity | G1 스펙 위반 · G2 재생 불가 · G3 안전영역 침범 |

```bash
python3 scripts/graph_cli.py run design_critique --input '{
  "brief": "핸드메이드 티 브랜드 랜딩 — 차분하고 고급스러운",
  "asset_type": "landing",
  "genre": "studio-creative",
  "candidate_a": {"id": "A", "image": "/path/a.png"},
  "candidate_b": {"id": "B", "image": "/path/b.png"}
}' --wait
```

- REJECT 게이트가 걸린 후보는 다른 축에서 이겨도 승자가 될 수 없다. 먼저 고친다.
- `portfolio`의 G3은 §1·§8의 연락처·외부 링크 금지와 같은 것을 본다: 제출물에
  기밀·개인정보·연락처가 섞이면 축 판정 전에 탈락이다.
- 축 팩은 규칙을 복제하지 않는다. 규칙·축 정의는 `#139`/`#140`이 소유하고,
  이 플레이북은 **어떤 팩을 언제 쓰는지**만 정한다.
- `dom_audit.json`이 있으면 `render` 규칙이 결정론으로 평가되고, 없거나 미측정이면
  `not_verified`로 남는다.

### 5.3 흑백 뼈대 3안 브레이크 (`entry_pack`, `spec.fidelity="wireframe"`)

스킨·카피·이미지를 입히기 전에 **구조**부터 고르는 옵트인 단계다. 렌더 12장을
보기 전에 서로 다른 구조 3안을 흑백으로 비교하고, 고른 아키타입 안에서만 변주한다.

```jsonc
// spec.json — 옵트인은 이 한 줄뿐이다
{ "spec": { "fidelity": "wireframe", "platform": "99designs" } }
```

```bash
scripts/contest_entry.sh briefs/acme-web.json web
# 1단계: 흑백 뼈대 3안 승인 (1~3개 구조 id)
# 2단계: 선택된 구조 안에서 만든 최종 후보 승인 (기존 1단계와 같은 모양)
```

- 뼈대는 1200×900 흑백 SVG 3개다. 팔레트는 `#111111`·`#9a9a9a`·`#d8d8d8`·
  `#ffffff` 4값뿐이고, `<image>`·그라디언트·필터·외부 폰트·실제 브리프 문장을
  쓰지 않는다. 허용 라벨은 `HERO`·`NAV`·`BODY`·`VISUAL`·`GRID`·`PROOF`·`CTA`·
  `FOOTER` 같은 구조 이름뿐이다.
- 게이트는 **fail-closed**다. 정확히 3개·정확한 크기·4색·금지 요소 0·라벨 허용·
  구조 시그니처 상이(정규화 IoU < 0.55) 중 하나라도 어긋나면 `WireframeGateError`로
  멈춘다. 3개를 못 채우면 2개로 조용히 진행하지 않는다.
- 승인은 3안 지문(SHA-256)에 묶인다. 멈춘 사이 파일이 바뀌면 `stale`로 되돌린다.
- 승인 뒤 변주는 **선택된 아키타입으로 좁혀진다**. `assign_distinct_compositions()`가
  선택 밖 구도로 새지 않도록 `spec.layouts`를 명시한다.
- `fidelity`가 없거나 `"wireframe"`이 아니면 기존 1단계 HITL 경로가 **바이트
  동일**로 돈다. LLM·네트워크·Chromium 없이 `skip_llm`에서도 결정론으로 계획된다.
- 구조 선택의 최종 결정은 카탈로그(`graphs/adapters/wireframes.py`)가 한다. LLM
  방향 텍스트는 라벨로만 쓴다 — "전부 중앙 카드"로 수렴하는 것을 막는 단계다.
- `sonagi-draw` 푸시는 아직 없다. 3안 비교 시트는 기존 콘택트 시트 헬퍼를 재사용한다.

## 6. 파일 이름 규칙

팩 안의 파일 이름은 그래프가 정한다. 사람이 붙이는 이름은 브리프·런 기록에 쓴다.

```
<platform>_<brand-slug>_<profile>_<seed>
예: 99designs_sonagi-tea_web_4f2a1c
```

- `platform`은 소문자 슬러그(`99designs`, `loudsourcing`).
- `brand-slug`는 공백 없이(`sonagi-tea`).
- `profile`은 `web`·`print`·`brand`.
- `seed`는 `spec.seed`. 입력이 같으면 자동 seed도 같다. 입력을 바꿔 재실행할 때
  같은 값을 고정하면 계보를 유지할 수 있다.

팩 파일 이름은 profile마다 다르다. web은 `<variant-id>.png`·`.jpg`, print는
`<id>-front.png`·`<id>.jpg`, brand는 `mark-<width>.png`·`mark.jpg`다. 제출 화면에서
이름을 바꿔야 하면 플랫폼 규칙을 따르되, 로컬 팩과 manifest는 원래 이름을 보존한다.

## 7. 보존

| 대상 | 보존 |
|---|---|
| 제출한 팩 (`pack/` 안의 `entry.md` 포함, `manifest.json`) | 수상 결과가 나올 때까지 삭제 금지 |
| 수상작 팩 | 영구 보관. 외부 아카이브에 `manifest.json`과 함께 복사 |
| 탈락작 팩 | 플랫폼 약관의 사용 제한 확인 후 정리. 내부 기준 30일은 로컬 보관 |
| 제출 기록 | thread_id, run_id, manifest digest, 플랫폼 URL, 제출 시각 |

- 배포의 `/home/ubuntu/entry_pack`(또는 `SONAGI_OUT_ROOT`·`SONAGI_ENTRY_OUT`)은
  자동 정리되지 않는다. 디스크가 차면 오래된 런부터 지우되, 제출·수상 팩은 먼저
  다른 경로로 옮긴다.
- `show`가 출력하는 manifest의 `sha256`·`digest`와 `manifest_digest`를 기록한다.
  이 값이 "무엇을 냈는지"를 증명하는 핵심 기록이다. 팩만 복사하고 manifest를
  빠뜨리지 않는다.
- 원본 SVG는 수상 전까지 공개 저장소·CDN에 올리지 않는다.

## 8. 외부 링크 주의

- 엔트리 이미지·설명·댓글에 포트폴리오, 노션, 드라이브, 개인 사이트 링크를 넣지
  않는다. 플랫폼은 이를 외부 거래 유도로 볼 수 있다.
- 미리보기 링크는 내부 리뷰용으로만 쓴다. 플랫폼이 요구한 이미지를 대신하지
  않으며, 제출 화면에는 올리지 않는다.
- 링크가 꼭 필요한 콘테스트라면 브리프에 허용 여부가 적혀 있는지 먼저 확인한다.
  허용되지 않았으면 텍스트 설명으로 대체한다.
- QR 코드도 연락처·외부 링크와 같게 취급한다.

## 9. 제출 전 체크리스트

- [ ] 콘테스트 브리프의 필수 이미지·장수·비율·형식을 다시 읽었다
- [ ] print·brand: `meta.json`의 `gates_ok`가 `true`이고 `ok: false` gate가 없다
- [ ] brand: `pdf: false`가 아니라면 `mark.pdf`가 있다 (`brand.pdf` skipped는 정상)
- [ ] web: `items` 수가 승인한 selection 수와 같고 PNG/JPG가 0바이트가 아니다
- [ ] print: entry 모드는 재단 크기·레이어·바코드·렌더 크기 gate를, handoff 모드는 도련·PDF gate를 통과했다
- [ ] brand: `outlined.svg`에 텍스트·스타일이 없고 아이콘 크기가 모두 있다
- [ ] `entry.md`의 방향·스타일·테마가 브리프와 맞는다
- [ ] 이미지에 이메일·전화·SNS·QR·외부 URL이 없다
- [ ] 플랫폼이 요구한 이미지를 모두 준비했다 (미리보기 링크로 대체하지 않았다)
- [ ] 플랫폼이 요구하지 않은 원본 파일은 올리지 않았다
- [ ] 생성형 AI 사용 여부를 플랫폼 절차대로 밝혔다 (`manifest.json`의 `ai_disclosure` 문구와 일치)
- [ ] AI가 금지된 콘테스트(로고·일러스트·아이콘)에 생성 소재를 쓰지 않았다
- [ ] 보드·커버·배너가 `bleed_mode`·`no_dom_overflow`·`safe_left_zone` 게이트를 통과했다
- [ ] 보드에 `MINDULLE STUDIO` 같은 하우스 이름·연락처·URL이 남지 않았다(기본 카피를 덮어썼다)
- [ ] `design_critique` `portfolio`(또는 `motion`) 팩의 REJECT 게이트에 걸린 후보가 없다
- [ ] 제출할 팩과 `manifest.json`을 백업했다
- [ ] thread_id·run_id·digest·플랫폼 URL을 기록했다

## 10. 제출 후

1. 플랫폼에서 수정 요청이 오면 같은 `spec.seed`로 재실행해 계보를 유지한다.
2. 수상하면 원본 전달 절차를 플랫폼 안에서만 진행한다.
3. 탈락하면 팩을 바로 지우지 말고, 플랫폼의 비사용 조항과 내부 보존 기간을 확인한다.
4. 같은 브랜드로 다음 콘테스트를 준비할 때는 이전 팩의 `entry.md`와 `meta.json`을
   읽어 방향이 겹치지 않게 한다.
