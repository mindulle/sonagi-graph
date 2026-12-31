---
title: 하이브리드 시각 파이프라인 · 2.5단계 ComfyUI 러너 (#151 · #144)
description: >
  값(토큰) → 판단(비평) → 납품(목업) 위에 놓이는 소재 생성 단계. 클라우드 초안
  (선택) → 로컬 GP66 온디맨드 ComfyUI → photocraft-cli 그레이딩의 2.5단계 흐름과,
  고객 맞춤(client-bespoke) 표면에서 지켜야 하는 소스·SVG·권리 계약을 고정한다.
---

# 하이브리드 시각 파이프라인

`sonagi-graph`의 디자인 파이프라인은 세 층이다.

```
값    design_token_sync         — 토큰 정본 → 소비처 컴파일 → Figma 변수
판단  design_critique 등         — A/B 비평·검수(점수 없음)
납품  mockups / entry_pack       — Craft CLI 목업 포장
```

이 문서는 그 사이에 끼는 **소재 생성 단계(2.5단계)** 와, 장르 레시피가 선언하는
**표면 범위 계약**을 다룬다. 소재 생성은 화면을 설계하는 일이 아니라, 화면의
사진·공간·제품 자리를 채울 **시연용 실사**를 만드는 일이다.

> 이슈: [`mindulle/sonagi-graph#151`](https://github.com/mindulle/sonagi-graph/issues/151)
> (장르 LoRA·ControlNet 확장), [`#144`](https://github.com/mindulle/sonagi-graph/issues/144)
> (하이브리드 파이프라인 로드맵). 장르 구조 레시피는 [`docs/GENRE_RECIPES.md`](GENRE_RECIPES.md),
> 목업 포장은 [`docs/MOCKUP_PACKAGING.md`](MOCKUP_PACKAGING.md)가 정본이다.

## 1. 2.5단계 흐름

```
Stage 1 (선택)  클라우드 1K 초안 ──503/타임아웃──▶ 즉시 로컬 가이드 폴백(재시도 없음)
      │
Stage 2 (로컬)  mindulle-gp66 WSL2 온디맨드 ComfyUI
      │         check_gpu_idle → ondemand.sh start
      │         → ZavyChromaXL v8.0 + ControlNet Union(tile/depth/canny/lineart/scribble)
      │           [+ 장르 LoRA / Mindulle 8종 LoRA(monoline·doodle·object3d·podium·gouache·watercolor·scenes·clean3d)]
      │         → OmniSR_X2 또는 4x_NMKD 업스케일 → POST /free
      │         → ondemand.sh stop (finally)
Stage 3 (후처리) photocraft-cli 색보정 → paper_grain → artwork_classifier
                → mockups.verify_png 게이트 → manifest.json(출처·AI 고지)
```

### Stage 1 — 클라우드 초안은 **한 번만**

`--draft-source cloud`는 클라우드 이미지 API에 초안을 한 번 요청한다. `503 No
capacity`(2026-12-07 실측 2회)나 타임아웃이면 **재시도하지 않고** 로컬 입력으로
즉시 폴백한다. 재시도 폭풍은 외주 마감을 태우기만 한다.

```
draft.reason ∈ { cloud_ok, http_503, timeout, cloud_unconfigured, network, ... }
```

클라우드가 와도 안 와도 나머지 단계는 같다. 초안은 Stage 2의 **입력**일 뿐이다.

### Stage 2 — GPU는 빌려 쓴다

`mindulle-gp66`은 공유 GPU다. 러너는 시작 전에 `nvidia-smi`로 외부 연산
프로세스를 확인하고, 있으면 `GpuBusyError`로 **아무 것도 시작하지 않는다**.
없으면 `ondemand.sh start` → ComfyUI API 실행 → `ondemand.sh stop`을 `finally`에
둔다. 어떤 실패 경로에서도 GPU는 내려간다(VRAM `0 MiB` 복귀).

8GB VRAM·7.8GB WSL2 RAM 예산 때문에 작업 해상도는 **폭 1280px 이하, 64 배수**로
제한한다. 2패스(tile refine → 광학 업스케일) 사이에는 `POST /free`로 SDXL+ControlNet
가중치를 내려 업스케일만 남긴다.

### Stage 3 — 색·질감·게이트

- `photocraft-cli`로 프리셋별 `colorBalance`·`hueSaturation`·`brightnessContrast`
- `paper_grain`(`image_postprocess.py`)으로 지류 질감
- `artwork_classifier.py`로 선화/사진 판별(라우팅 가드)
- `mockups.verify_png`로 정확한 크기·비-blank·색 수·내용 비율·테두리 게이트
- `manifest.json`에 `origin="generated"`, `preset`, `checkpoint`, `lora`,
  `control_type`, `denoise`, `seed`, `ai_disclosure`를 남긴다

게이트를 통과하지 못하면 조용히 넘기지 않고 `VisualHybridError`로 멈춘다.

## 2. 화풍 프리셋과 장르 매핑

장르 레시피의 `hybrid_preset`가 프리셋을 지목한다(`genres.hybrid_preset_for`).

| 장르 | `hybrid_preset` | 무엇을 그리나 |
| --- | --- | --- |
| `b2b-saas` | `b2b-tech-object` | 아노다이징 알루미늄·프로스트 유리 제품 오브제 |
| `d2c-commerce` | `d2c-product-studio` | 소프트박스 제품 컷·매크로 질감 |
| `package-print` | `package-material` | 무코팅 종이 섬유·블라인드 엠보 |
| `studio-creative` | `editorial-brand` / `care-interior` | 에디토리얼 필름 톤 / 자연광 인테리어 |

`studio-creative`는 클라이언트 업종에 따라 둘 중 하나를 고른다(예: 심리상담·호텔은
`care-interior`, 매거진·패션은 `editorial-brand`).

```python
from graphs.adapters import genres, visual_hybrid

preset = genres.hybrid_preset_for("studio-creative")   # 'editorial-brand'
plan = visual_hybrid.build_plan("refine-tile", preset, prompt="calm interior")
plan["workflows"]      # GPU 없이 워크플로우 JSON 확인
```

## 3. 장르 LoRA 슬롯 (#151)

`build_workflows(..., lora={"name": "...", "strength_model": 0.85})`를 주면
체크포인트 model/clip 뒤에 `LoraLoader` 노드가 삽입되고, KSampler·CLIPTextEncode가
그 출력을 소비한다. LoRA가 없으면 체크포인트를 그대로 쓴다(기존 경로 무변경).
CLI는 `--lora <파일>.safetensors[:강도]`다.

## 3.5. 4모드 확장 — 인페인트 합성 · 스타일 고정 · 모노라인·두들 선화

GP66 실물 설치 자산을 그대로 배선한다. 모든 모드에서 `--plan`은 GPU·SSH 없이
완전한 ComfyUI API 워크플로우 JSON을 만들고, `--run`의 필수 파일 누락·범위 이탈은
**GPU 가드·ComfyUI 기동 전에** `VisualHybridError`로 거부한다.

| 모드 | 필수/선택 인자 | 실물 노드·모델 |
| --- | --- | --- |
| `inpaint-composite` | `--mask <png>` 필수, `--inpaint-grow`(기본 6, 0..256), `--denoise`(기본 0.85) | `LoadImageMask`(red) → `INPAINT_ExpandMask` → `INPAINT_VAEEncodeInpaintConditioning` → `INPAINT_LoadFooocusInpaint`(`fooocus_inpaint_head.pth`+`inpaint_v26.fooocus.patch`) → `INPAINT_ApplyFooocusInpaint` |
| `style-lock` | `--style-ref <png>` 필수, `--style-weight`(기본 0.65, `0 < w <= 1.2`) | `IPAdapterModelLoader`(`ip-adapter_sdxl_vit-h.safetensors`) + `CLIPVisionLoader`(`clip-vision_vit-h.safetensors`) → `IPAdapterAdvanced`(`style transfer`) |
| `scribble-monoline` | 프리셋 `monoline-illustration`, `--fast-8step`, `--vectorize-svg`, `--lora-name`/`--lora-strength`/`--no-lora` | ControlNet Union `SetUnionControlNetType` type `hed/pidi/scribble/ted` (`strength=0.65`, `0.0→0.80`) + `mndl_monoline_sdxl_v1.safetensors`(82MB, GP66 학습, `LoraLoaderModelOnly`, 기본 `strength_model=1.15`) [+ `Hyper-SDXL-8steps-CFG-lora.safetensors` 8 steps/low CFG 체이닝] |
| `scribble-doodle` | 프리셋 `doodle-illustration`(sonagi-draw 주력), `--fast-8step`, `--vectorize-svg`, `--lora-name`/`--lora-strength`/`--no-lora` | ControlNet Union `SetUnionControlNetType` type `hed/pidi/scribble/ted` (`strength=0.65`, `0.0→0.80`) + `mndl_doodle_sdxl_v1.safetensors`(Pack D, GP66 학습, `LoraLoaderModelOnly`, 기본 `strength_model=1.15`) [+ `Hyper-SDXL-8steps-CFG-lora.safetensors` 8 steps/low CFG 체이닝] |


`--style-ref`/`--style-weight`는 `refine-tile`·`guided-generate`·`inpaint-composite`에도
선택 인자로 얹혀 MODEL 출력 뒤에 IP-Adapter가 체이닝된다. `scribble-monoline`의
프리셋 네거티브는 `no text, no letters, no words, no typography, no watermark, ...`에
더해 검증된 2D·로고 차단 가드레일(`no logo, no text, photograph, photorealistic,
realistic, 3d render, shading, shadows, soft lighting, studio photo, color, grey,
gradient, ceramic sheen, specular highlight, reflection, table, background blur,
depth of field, watermark, text, letters, logo, signature`)을 자동으로 보강한다.
`scribble-doodle`/`doodle-illustration` 역시 2D 순백 잉크 선화를 유지하기 위한 전용
네거티브 가드레일(`photograph, photorealistic, realistic, 3d render, shading, shadows,
soft lighting, studio photo, color, grey, gradient, halftone, paper texture, specular
highlight, reflection, table background, watermark, text, letters, logo, signature`)을
자동 보강한다.
LoRA가 활성인 Mindulle 프리셋 생성에서는 긍정 프롬프트 선두에 해당 트리거 토큰
(`mndl_monoline`, `mndl_doodle`, `mndl_object3d`, `mndl_podium`, `mndl_gouache`,
`mndl_watercolor`, `mndl_scenes`, `mndl_clean3d`)을
멱등하게 자동 추가한다(사용자 프롬프트에 이미 있으면 중복하지 않음).
`--vectorize-svg`는 계획에
`postprocess.vectorize_svg: true`를 남기고, 실행 시 `vtracer` → `potrace` →
`inkscape` 순으로 자동 폴백해 `.svg`를 동시 출력하고 사용된 백엔드와 경로를
`manifest.json`의 `postprocess`에 기록한다(모두 없으면 `backend: "none"`과 사유만 기록).
모든 백엔드 산출물은 실제 벡터 도형(`<path>`/`<polygon>`/`<polyline>`/`<rect>`/
`<circle>`) 포함 여부를 검증하며 `<image>` 전용 래퍼나 빈 SVG는 삭제하고 다음
백엔드로 폴백한다. 헤드리스에서 비트맵 추적 액션이 없는 `inkscape` CLI는 GTK를
띄우지 않고 `unsupported`로 깨끗하게 실패한다(필요 시 `xvfb-run`은 지원 액션
조회를 통과한 경우에만 사용).
`monoline-illustration`/`scribble-monoline`과 `doodle-illustration`/`scribble-doodle`
후처리는 사진형 웜 그레이딩·종이 그레인(`grain: 0.0`)을 건너뛰고 순백(`#FFFFFF`)
배경 대비 클린업만 적용한다. `watercolor-botanical`과 `clean3d-icon` 후처리 역시
순백(`#FFFFFF`) 플랫 배경을 유지하기 위해 사진 색보정·종이 그레인(`grain: 0.0`)을
건너뛰되, 옅은 수채 워시·소프트 파스텔 하이라이트가 날아가지 않도록 모노라인 대비
스트레치 대신 원본 색을 보존하는 플랫 화이트 경로(`flat_white_preserve`)를 쓴다.

### 3.6. GP66 커스텀 Mindulle SDXL LoRA 8종

GP66(`/home/mindulle/comfyui-ondemand/models/loras/`)에서 학습·검증한 커스텀 SDXL
LoRA 8종을 프리셋·모드 기본값으로 배선한다. 모두 ComfyUI에서 `LoraLoaderModelOnly`로
MODEL만 갱신하며, 트리거 토큰은 멱등하게 프롬프트 선두에 주입한다.

| 프리셋 / 모드 | LoRA 파일 | 트리거 | 기본 `strength_model` | 후처리 / 가드레일 |
| --- | --- | --- | --- | --- |
| `monoline-illustration` / `scribble-monoline` | `mndl_monoline_sdxl_v1.safetensors` | `mndl_monoline` | `1.15` (ZavyChromaXL) / `1.10` (SDXL Base) | 순백 `#FFFFFF` 클린업(`grain=0.0`), `--vectorize-svg` 폴백, 2D 모노라인 네거티브 |
| `doodle-illustration` / `scribble-doodle` (Pack D · sonagi-draw) | `mndl_doodle_sdxl_v1.safetensors` | `mndl_doodle` | `1.15` (ZavyChromaXL) / `1.10` (SDXL Base) | 순백 `#FFFFFF` 클린업(`grain=0.0`), `--vectorize-svg` 폴백, 2D 두들 네거티브(`halftone`/`paper texture` 차단 포함) |
| `object3d-minimal` (Pack C) | `mndl_object3d_sdxl_v1.safetensors` | `mndl_object3d` | `0.95` | 스튜디오 그레이딩(`grain=0.015`), 네온·저가 플라스틱·잡다한 배경·인물·텍스트/로고 차단 |
| `podium-unmanned` (Pack B) | `mndl_podium_sdxl_v1.safetensors` | `mndl_podium` | `0.95` | 스튜디오 그레이딩(`grain=0.018`), 제품·병·화장품·인물·손·소품·텍스트/로고 차단 |
| `gouache-editorial` (5th · 에디토리얼 구아슈) | `mndl_gouache_sdxl_v1.safetensors` | `mndl_gouache` | `0.95` (ZavyChromaXL 6컷 실측; `1.10`은 부유물 발생) | 에디토리얼 매트 그레이딩(`grain=0.025`), 2D 구아슈 네거티브(실사·3D·애니·네온·에어브러시·해부학 왜곡·텍스트 차단), `--enable_bucket` 정방·가로 해상도 지원 |
| `watercolor-botanical` (6th · 순백 보태니컬 수채화) | `mndl_watercolor_sdxl_v1.safetensors` | `mndl_watercolor` | `0.95` (ZavyChromaXL v8.0, 82MB) | 순백 `#FFFFFF` 플랫 배경 보존(`grain=0.0`, 사진 그레이딩·그레인·대비 크러시 생략), 2D 수채화·색연필 네거티브(배경 오염·종이 텍스처·실사·3D·텍스트 차단) |
| `storybook-scenes` (7th · 따뜻한 스토리북 장면·인테리어) | `mndl_scenes_sdxl_v1.safetensors` | `mndl_scenes` | `0.95` (ZavyChromaXL v8.0, 82MB) | 에디토리얼 매트 그레이딩(`grain=0.024`), 16:9(`1280×704`)·4:3(`1152×896`) 버킷 대응, 따뜻한 자연광 수채·구아슈 네거티브(실사·3D·애니·차가운 형광등·해부학 왜곡·텍스트 차단) |
| `clean3d-icon` (8th · 한국형 소프트 파스텔 클린 3D 아이콘) | `mndl_clean3d_sdxl_v1.safetensors` | `mndl_clean3d` | `0.95` (ZavyChromaXL v8.0, 82MB) | 순백 `#FFFFFF` 플랫 배경 보존(`grain=0.0`, 파스텔 하이라이트 보존), 무표기 표면(`blank unmarked surface`) 가드 + 깨진 텍스트·숫자(`garbled text`/`digits`/`numbers`/`label`) 강력 차단 |

- 모노라인·두들은 체크포인트에 따라 `default_monoline_lora_strength()` /
  `default_doodle_lora_strength()`가 `zavychromaxl_v80.safetensors`=`1.15`,
  `sd_xl_base_1.0.safetensors`=`1.10`을 자동 판정한다.
- `gouache-editorial`은 `--enable_bucket`으로 학습되어 정방(`1024×1024`)뿐 아니라
  가로(`1152×896` 4:3, `1248×832` 3:2) 에디토리얼 구도도 깨끗하게 지원한다.
  `--width`/`--height`(512..1280, 32 배수, 쌍으로 지정)를 넘기면 해당 버킷 크기가
  `EmptyLatentImage`와 입력 준비에 그대로 반영된다. GP66 6컷 ComfyUI 평가에서
  `zavychromaxl_v80.safetensors` + `str=0.95`가 1024×1024 정물과 1152×896 4:3 리소
  풍경 모두 A+를 기록했으며 `str=1.10`은 부유 오브젝트 아티팩트를 유발해 `0.95`로
  고정한다.
- **로컬 SDXL 에디토리얼 인물 프롬프트 가이드**: `gouache-editorial` 등 로컬 SDXL로
  에디토리얼 인물을 그릴 때는 역동적 동작이나 복잡한 손 제스처 대신 **차분한 정적
  포즈**(앉아 독서, 찻잔 곁에 머무르기, 창가 측면·정면 실루엣 등)로 구성한다.
  강화된 해부학 네거티브(`extra arms`, `extra hands`, `extra fingers`,
  `deformed hands`, `mutated limbs`)와 정적 포즈 조합이 손·사지 변형을 안정적으로
  억제한다.
- `--fast-8step`은 `scribble-monoline`·`scribble-doodle` 및 `guided-generate`의
  `gouache-editorial`·`watercolor-botanical`·`storybook-scenes`·`clean3d-icon`
  프리셋에서 `Hyper-SDXL-8steps-CFG-lora.safetensors`
  (8 steps/low CFG)를 유지하면서
  `ckpt → Mindulle LoRA(LoraLoaderModelOnly) → Hyper-SDXL(LoraLoader)`로 체이닝한다.
  표준 24-step 경로에는 Mindulle LoRA만 붙는다.
- `watercolor-botanical`과 `clean3d-icon`은 순백(`#FFFFFF`) 플랫 배경 위 컬러
  일러스트·소프트 파스텔 3D 오브제이므로 Stage 3에서 `photocraft-cli` 색보정과
  `paper_grain`을 생략하고(`grain=0.0`), 모노라인 대비 스트레치 없이 원본 파스텔·워시
  톤을 그대로 유지한다. `clean3d-icon`은 시계·달력·배지 등에 깨진 글자·숫자가
  생기지 않도록 긍정 접미사에 `blank unmarked surface without any text or digits`를
  포함하고 네거티브에 `garbled text`·`digits`·`numbers`·`label` 차단을 자동 보강한다.
- `storybook-scenes`는 따뜻한 자연광 수채·구아슈 장면 및 아늑한 인테리어에 맞춰
  16:9(`1280×704`)·4:3(`1152×896`)·3:2(`1248×832`) 가로 버킷을 지원한다.
- ControlNet-Union Scribble은 `scribble-monoline`·`scribble-doodle` 모두
  `xinsir-controlnet-union-sdxl-1.0-promax.safetensors` +
  `SetUnionControlNetType("hed/pidi/scribble/ted")`, `strength=0.65`,
  `start_percent=0.0`, `end_percent=0.80`으로 고정한다.
- CLI 오버라이드: `--lora-name <파일>.safetensors`, `--lora-strength <float>`,
  `--no-lora`(기본 LoRA·트리거 주입을 끄는 A/B 기준선). `--no-lora`는
  `--lora`/`--lora-name`/`--lora-strength`와 함께 쓸 수 없다.
- 결과 `manifest.json`에는 `lora_name`·`lora_strength`·`work_size`와 기존 `lora`/`loras`가
  함께 기록된다. `inpaint-composite`·`style-lock`·기존 사진 프리셋은 `--lora-name`을
  명시하지 않는 한 LoRA·트리거·가드레일이 100% 기존 경로 그대로다.

```bash
python3 scripts/visual_hybrid.py --plan --mode inpaint-composite \
  --preset d2c-product-studio --mask mask.png --inpaint-grow 6
python3 scripts/visual_hybrid.py --plan --mode style-lock \
  --preset editorial-brand --style-ref ref.png --style-weight 0.65
python3 scripts/visual_hybrid.py --plan --mode scribble-monoline \
  --fast-8step --vectorize-svg
python3 scripts/visual_hybrid.py --plan --mode scribble-doodle \
  --fast-8step --vectorize-svg --prompt "cozy reading lamp"
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --preset object3d-minimal --prompt "matte ceramic geometric arch"
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --preset podium-unmanned --prompt "travertine display plinth"
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --preset gouache-editorial --width 1152 --height 896 \
  --prompt "calm coastal village at dusk, riso gouache landscape"
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --preset gouache-editorial --width 1248 --height 832 --fast-8step \
  --prompt "quiet reader seated by a sunlit window, calm static pose"
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --preset watercolor-botanical \
  --prompt "delicate chamomile sprig and glass perfume vial"
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --preset storybook-scenes --width 1280 --height 704 \
  --prompt "warm sunlit tea room with oak bookshelves and window light"
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --preset clean3d-icon \
  --prompt "soft pastel mint desk clock icon, blank smooth dial"
python3 scripts/visual_hybrid.py --plan --mode scribble-monoline \
  --no-lora --prompt "steaming mug"
python3 scripts/visual_hybrid.py --plan --mode scribble-monoline \
  --lora-name mndl_monoline_sdxl_v1.safetensors --lora-strength 1.15
```

## 4. 표면 범위 계약 (`surface_scope` · `svg_scope`)

장르 레시피 네 장은 이제 표면 계약을 선언한다.

| 키 | 값 | 뜻 |
| --- | --- | --- |
| `surface_scope` | `internal` \| `client-bespoke` | 내부 작업물인가, 고객 맞춤 납품물인가 |
| `svg_scope` | `diagrams_and_icons_only` | SVG는 도식·아이콘 전용(일러스트 키비주얼 금지) |
| `style_separation_rule` | 문장 | 어떤 하우스 스타일을 해제하는지 |
| `rights_policy` | `client_assets_only` \| `ai_demo_disclosed` | 고객 자산만 / AI 시연물 고지 후 사용 |
| `hybrid_preset` | 화풍 프리셋 id | Stage 2 프리셋 |

`client-bespoke`인 장르는 `d2c-commerce`·`package-print`·`studio-creative`다(고객
표면). `b2b-saas`는 `internal`이다. 표면이 `client-bespoke`면 `design_critique`가
`graphs/config/design_critique/rules/client_bespoke.json`의 규칙을 켠다.

| 규칙 | 무엇을 잡나 | 심각도 |
| --- | --- | --- |
| `scope.house_token.leak` | `--mds-*` 하우스 토큰 잔존 | blocker(HIGH) |
| `scope.internal_id.leak` | `MDS-123`·`GRAPH-45` 내부 티켓 | blocker(HIGH) |
| `scope.local_path.leak` | `/home/ubuntu/...` 로컬 경로 | blocker(HIGH) |
| `scope.house_contact.leak` | `mailto:`·`mindulle`/`sonagi` 하우스 URL·핸들 | blocker(HIGH) |
| `scope.svg.illustration.oversize` | 히어로·사진 자리를 대신하는 대형(≥640px) 비도식 SVG | major(MEDIUM) |
| `scope.ai_disclosure.present` | `ai_demo_disclosed`인데 고지 문구 없음 | blocker(HIGH) |

표면이 `internal`이면 이 규칙들은 **켜지지 않는다**(기존 랜딩 규칙 85개 그대로).
비평 그래프는 `genre`(장르 id)나 `surface_scope`를 받아 표면을 정한다.

```python
from graphs.adapters import genres

genres.scope_summary("studio-creative")
# {'genre': 'studio-creative', 'surface_scope': 'client-bespoke',
#  'svg_scope': 'diagrams_and_icons_only', 'rights_policy': 'ai_demo_disclosed',
#  'hybrid_preset': 'editorial-brand', 'client_bespoke': True, ...}
```

### 왜 `svg_scope`가 필요한가

HOSTANDARD 리허설(#143)에서 우승작은 흑백 라인 **일러스트**로 다점포 운영 시스템을
각인시켰다. 그런데 우리가 직접 만든 시안이 히어로를 도형 SVG로 채우면 "사진 자리에
그림"이 되어, 실사 시장(숙소·인테리어·제품)에서는 오히려 신뢰를 잃는다.
그래서 규칙은 이렇게 나뉜다.

- **도식(SVG)** — 4→1 수렴, 계단식 적재, 여정 플로우. 12개 이하 노드. 항상 허용.
- **일러스트(SVG)** — 사진을 대신하는 그림. 히어로·공간·제품 자리에서는 금지.
  그 자리는 실사 또는 **생성 실사**(이 러너의 산출물)로 채운다.

`scope.svg.illustration.oversize`는 viewBox 폭 ≥ 640이면서 그려진 도형 노드가 12개를
넘는 SVG를 잡는다. 작은 아이콘·도식은 통과한다.

## 5. 실행

```bash
# 프리셋 목록
python3 scripts/visual_hybrid.py --list-presets

# GPU 없이 계획만(워크플로우 JSON)
python3 scripts/visual_hybrid.py --plan --mode refine-tile --genre b2b-saas

# 장르 LoRA + ControlNet 조합
python3 scripts/visual_hybrid.py --plan --mode guided-generate \
  --genre studio-creative --control-type canny \
  --lora editorial-ink.safetensors:0.85

# 실 실행(사람이 GPU 접근 권한으로 직접 — 테스트/CI는 절대 실행하지 않는다)
python3 scripts/visual_hybrid.py --run \
  --mode refine-tile --preset care-interior \
  --input draft.png --output out/space.png \
  --prompt "calm counseling room, soft morning light"
```

### GPU 안전 규칙

이 러너의 SSH·ComfyUI 호출은 전부 `runner` 콜백으로 주입된다. 단위 테스트는 결정론
목으로 **GPU 가드·LoRA 주입·503 폴백·`finally: stop`** 을 검증하며, 실 GPU는 절대
건드리지 않는다(`test_visual_hybrid.py`). 실 실행은 사람이 `scripts/visual_hybrid.py
--run`으로 직접 할 때만 일어난다.

## 6. 검증

```bash
python3 scripts/check_graph_rules.py      # graphs/ 직접 subprocess 0
python3 -m pytest test_visual_hybrid.py test_genre_scope.py -q
```

`graphs/adapters/visual_hybrid.py`는 `graphs/core/exec.py`만 거쳐 프로세스를
실행한다(`scripts/check_graph_rules.py` 통과). `design_critique_rules.py`는 여전히
subprocess를 import하지 않는다.
