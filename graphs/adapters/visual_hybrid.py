"""visual_hybrid — 2.5단계 하이브리드 시각 러너 (GRAPH-151 · #144).

`/home/ubuntu/.orca/bots/artisan/scripts/hybrid_visual_pipeline.py`를 저장소 안으로
승격한 것이다. Artisan 봇 스크립트는 `subprocess`를 직접 호출하고 프리셋·워크플로우·
후처리가 한 파일에 섞여 있었다. 여기서는 같은 3단계를 **함수 API**로 나누고,
프로세스 실행은 전부 `graphs/core/exec.py`를 거친다(`scripts/check_graph_rules.py` 통과).

```
Stage 1 (선택)  cloud 1K 초안 ──503/타임아웃──▶ 로컬 가이드로 즉시 폴백(재시도 없음)
      │
Stage 2 (로컬)  mindulle-gp66 WSL2 온디맨드 ComfyUI
                check_gpu_idle → ondemand.sh start → ZavyChromaXL v8.0
                + ControlNet Union(tile/depth/canny/lineart/scribble) [+ 장르 LoRA]
                + Fooocus Inpaint(inpaint-composite) / IP-Adapter ViT-H(style-lock,
                  또는 다른 모드에 --style-ref 체이닝) / Scribble 모노라인·두들
                  (scribble-monoline · scribble-doodle)
                + OmniSR_X2 또는 4x_NMKD 업스케일 → /free → ondemand.sh stop
      │
Stage 3 (후처리) 사진/3D/스토리북 프리셋: photocraft-cli 색보정 + paper_grain
                모노라인·두들: 사진 그레이딩·그레인 생략 + 순백(#FFFFFF) 대비 클린업
                수채화·클린3D 아이콘: 사진 그레이딩·그레인 생략 + 순백(#FFFFFF) 플랫 배경 보존
                + artwork_classifier + mockups.verify_png
                + --vectorize-svg: vtracer → potrace → inkscape 자동 폴백
                + manifest.json(출처·프리셋·시드·AI 고지·벡터 백엔드)
```

## GPU 안전 규칙

이 모듈은 **테스트에서 절대 GPU를 건드리지 않는다.** 모든 SSH·ComfyUI 호출은
`runner` 인자(기본값 `core_exec.run`)로 주입되므로, 단위 테스트는 결정론 목으로
GPU 가드·LoRA 주입·503 폴백·`finally: stop`을 검증한다. 실 GPU를 쓰는 경로는
`scripts/visual_hybrid.py`를 사람이 직접 실행할 때뿐이다.

사용::

    from graphs.adapters import visual_hybrid

    visual_hybrid.list_presets()            # ['b2b-tech-object', ...]
    plan = visual_hybrid.build_plan(mode="refine-tile", preset="b2b-tech-object")
    plan["workflows"]                       # ComfyUI API 워크플로우 2패스

    # 실 실행(사람이 GPU 호스트에서 직접)
    visual_hybrid.run(
        mode="refine-tile",
        preset="b2b-tech-object",
        input_path=Path("draft.png"),
        output_path=Path("out/final.png"),
        prompt="brushed aluminum object",
    )

    # 3모드 확장
    visual_hybrid.build_plan("inpaint-composite", "d2c-product-studio",
                             mask_path=Path("mask.png"), inpaint_grow=6)
    visual_hybrid.build_plan("style-lock", "editorial-brand",
                             style_ref=Path("ref.png"), style_weight=0.65)
    visual_hybrid.build_plan("scribble-monoline", "monoline-illustration",
                             fast_8step=True, vectorize_svg=True)
    visual_hybrid.build_plan("scribble-doodle", "doodle-illustration",
                             fast_8step=True, vectorize_svg=True)
    visual_hybrid.build_plan("guided-generate", "object3d-minimal")
    visual_hybrid.build_plan("guided-generate", "podium-unmanned")
    visual_hybrid.build_plan(
        "guided-generate", "gouache-editorial", width=1152, height=896
    )
    visual_hybrid.build_plan("guided-generate", "watercolor-botanical")
    visual_hybrid.build_plan(
        "guided-generate", "storybook-scenes", width=1280, height=704
    )
    visual_hybrid.build_plan("guided-generate", "clean3d-icon")
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from graphs.adapters import gpu_host, mockups
from graphs.core import artifacts, exec as core_exec

#: argv → 실행 결과. 넘기지 않으면 `core_exec.run`이 실제 프로세스를 띄운다.
Runner = Callable[..., Any]

DEFAULT_SSH_HOST = "mindulle-gp66-windows"
DEFAULT_WSL_DISTRO = "Ubuntu"
DEFAULT_REMOTE_ROOT = "/home/mindulle/comfyui-ondemand"
DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
DEFAULT_CHECKPOINT = "zavychromaxl_v80.safetensors"
DEFAULT_CONTROLNET = "xinsir-controlnet-union-sdxl-1.0-promax.safetensors"
UPSCALER_OPTICAL = "OmniSR_X2_DIV2K.safetensors"
UPSCALER_FAST = "4x_NMKD-Superscale-SP_178000_G.pth"
DEFAULT_PHOTOCRAFT = "photocraft-cli"
DEFAULT_SEED = 20261207

#: GP66 실물 설치 모델/커스텀 노드 자산.
FOOOCUS_HEAD = "fooocus_inpaint_head.pth"
FOOOCUS_PATCH = "inpaint_v26.fooocus.patch"
IPADAPTER_MODEL = "ip-adapter_sdxl_vit-h.safetensors"
CLIP_VISION_MODEL = "clip-vision_vit-h.safetensors"
#: GP66에서 학습·검증한 커스텀 모노라인 LoRA(2026-12, 82MB, sha256 271b1fbe...).
DEFAULT_MONOLINE_LORA = "mndl_monoline_sdxl_v1.safetensors"
MONOLINE_LORA = DEFAULT_MONOLINE_LORA
DEFAULT_MONOLINE_LORA_TRIGGER = "mndl_monoline"
DEFAULT_MONOLINE_LORA_STRENGTH = 1.15
DEFAULT_MONOLINE_LORA_STRENGTH_SDXL_BASE = 1.10

#: GP66에서 학습·검증한 커스텀 두들(Pack D, sonagi-draw 주력) LoRA.
DEFAULT_DOODLE_LORA = "mndl_doodle_sdxl_v1.safetensors"
DOODLE_LORA = DEFAULT_DOODLE_LORA
DEFAULT_DOODLE_LORA_TRIGGER = "mndl_doodle"
DEFAULT_DOODLE_LORA_STRENGTH = 1.15
DEFAULT_DOODLE_LORA_STRENGTH_SDXL_BASE = 1.10

#: GP66에서 학습·검증한 커스텀 미니멀 3D 오브제(Pack C) LoRA.
DEFAULT_OBJECT3D_LORA = "mndl_object3d_sdxl_v1.safetensors"
OBJECT3D_LORA = DEFAULT_OBJECT3D_LORA
DEFAULT_OBJECT3D_LORA_TRIGGER = "mndl_object3d"
DEFAULT_OBJECT3D_LORA_STRENGTH = 0.95

#: GP66에서 학습·검증한 커스텀 무인 포디움(Pack B) LoRA.
DEFAULT_PODIUM_LORA = "mndl_podium_sdxl_v1.safetensors"
PODIUM_LORA = DEFAULT_PODIUM_LORA
DEFAULT_PODIUM_LORA_TRIGGER = "mndl_podium"
DEFAULT_PODIUM_LORA_STRENGTH = 0.95

#: GP66에서 학습·검증한 커스텀 에디토리얼 구아슈(5th Mindulle, --enable_bucket) LoRA.
#: 6컷 ComfyUI 실측(1024x1024 정물 & 1152x896 4:3 리소 풍경 A+, str=1.10 부유물).
DEFAULT_GOUACHE_LORA = "mndl_gouache_sdxl_v1.safetensors"
GOUACHE_LORA = DEFAULT_GOUACHE_LORA
DEFAULT_GOUACHE_LORA_TRIGGER = "mndl_gouache"
DEFAULT_GOUACHE_LORA_STRENGTH = 0.95

#: GP66에서 학습·검증한 커스텀 순백 보태니컬 수채화(6th Mindulle, zavychromaxl_v80, 82MB) LoRA.
DEFAULT_WATERCOLOR_LORA = "mndl_watercolor_sdxl_v1.safetensors"
WATERCOLOR_LORA = DEFAULT_WATERCOLOR_LORA
DEFAULT_WATERCOLOR_LORA_TRIGGER = "mndl_watercolor"
DEFAULT_WATERCOLOR_LORA_STRENGTH = 0.95

#: GP66에서 학습·검증한 커스텀 스토리북 장면·인테리어(7th Mindulle, 16:9/4:3 대응, 82MB) LoRA.
DEFAULT_SCENES_LORA = "mndl_scenes_sdxl_v1.safetensors"
SCENES_LORA = DEFAULT_SCENES_LORA
DEFAULT_SCENES_LORA_TRIGGER = "mndl_scenes"
DEFAULT_SCENES_LORA_STRENGTH = 0.95

#: GP66에서 학습·검증한 커스텀 한국형 소프트 파스텔 클린 3D 아이콘(8th Mindulle, 82MB) LoRA.
DEFAULT_CLEAN3D_LORA = "mndl_clean3d_sdxl_v1.safetensors"
CLEAN3D_LORA = DEFAULT_CLEAN3D_LORA
DEFAULT_CLEAN3D_LORA_TRIGGER = "mndl_clean3d"
DEFAULT_CLEAN3D_LORA_STRENGTH = 0.95

FAST_8STEP_LORA = "Hyper-SDXL-8steps-CFG-lora.safetensors"
#: ControlNet-Union Scribble 검증 캘리브레이션(GP66 16+4장 머그컵 실측).
MONOLINE_CONTROLNET_STRENGTH = 0.65
MONOLINE_CONTROLNET_START = 0.0
MONOLINE_CONTROLNET_END = 0.80
DOODLE_CONTROLNET_STRENGTH = 0.65
DOODLE_CONTROLNET_START = 0.0
DOODLE_CONTROLNET_END = 0.80
#: 모노라인 모드에서 사진 피처·로고/텍스트 누출을 막는 필수 네거티브.
MONOLINE_NEGATIVE_REINFORCEMENT = (
    "no logo, no text, "
    "photograph, photorealistic, realistic, 3d render, shading, shadows, "
    "soft lighting, studio photo, color, grey, gradient, ceramic sheen, "
    "specular highlight, reflection, table, background blur, depth of field, "
    "watermark, text, letters, logo, signature"
)
#: 두들(Pack D) 모드에서 2D 순백 잉크 선화를 지키는 필수 네거티브.
DOODLE_NEGATIVE_REINFORCEMENT = (
    "no logo, no text, "
    "photograph, photorealistic, realistic, 3d render, shading, shadows, "
    "soft lighting, studio photo, color, grey, gradient, halftone, "
    "paper texture, specular highlight, reflection, table background, "
    "watermark, text, letters, logo, signature"
)
#: 미니멀 3D 오브제(Pack C)에서 네온·저가 플라스틱·잡다한 배경·인물·텍스트 차단.
OBJECT3D_NEGATIVE_REINFORCEMENT = (
    "no text, no logo, "
    "neon, neon glow, glossy plastic, cheap plastic, busy background, "
    "cluttered background, people, person, human, hand, "
    "text, letters, logo, watermark, signature"
)
#: 무인 포디움(Pack B)에서 제품·소품·인물·손·잡동사니·텍스트 차단.
PODIUM_NEGATIVE_REINFORCEMENT = (
    "no text, no logo, "
    "product, bottle, cosmetics, jar, box, cup, mug, packaging, "
    "person, people, hand, hands, clutter, props, "
    "text, letters, logo, watermark, signature"
)
#: 에디토리얼 구아슈 2D 화풍을 지키고 실사·3D·애니·네온·해부학 왜곡·텍스트 차단.
GOUACHE_NEGATIVE_REINFORCEMENT = (
    "photograph, photorealistic, realistic photo, 3d render, glossy plastic, "
    "cgi, anime, manga, neon colors, oversaturated, harsh digital airbrush, "
    "extra arms, extra hands, extra fingers, deformed hands, mutated limbs, "
    "watermark, text, letters, logo, signature, blurry, lowres"
)
#: 보태니컬 수채화 순백(#FFFFFF) 플랫 배경을 지키고 실사·3D·배경 오염·종이 텍스처·텍스트 차단.
WATERCOLOR_NEGATIVE_REINFORCEMENT = (
    "no text, no logo, "
    "photograph, photorealistic, realistic photo, 3d render, cgi, glossy plastic, "
    "paper texture, textured background, beige background, cream background, "
    "grey background, busy background, cluttered background, table, vignette, "
    "border, frame, neon colors, oversaturated, harsh digital airbrush, "
    "watermark, text, letters, logo, signature, blurry, lowres"
)
#: 따뜻한 스토리북 수채·구아슈 장면·인테리어 화풍을 지키고 실사·3D·애니·네온·해부학 왜곡·텍스트 차단.
SCENES_NEGATIVE_REINFORCEMENT = (
    "no text, no logo, "
    "photograph, photorealistic, realistic photo, 3d render, cgi, glossy plastic, "
    "anime, manga, neon colors, cold fluorescent lighting, oversaturated, "
    "harsh digital airbrush, extra arms, extra hands, extra fingers, "
    "deformed hands, mutated limbs, watermark, text, letters, logo, signature, "
    "blurry, lowres"
)
#: 한국형 소프트 파스텔 클린 3D 아이콘에서 깨진 텍스트·숫자·라벨·네온·잡다한 배경 차단.
CLEAN3D_NEGATIVE_REINFORCEMENT = (
    "no text, no digits, no numbers, no letters, no typography, no logo, "
    "garbled text, gibberish text, distorted text, numbers, digits, numerals, "
    "letters, words, caption, label, watermark, signature, "
    "neon, neon glow, harsh specular, glossy plastic, cheap plastic, metallic glare, "
    "dark background, busy background, cluttered background, paper texture, "
    "film grain, vignette, photorealistic photo, people, person, human, hand, "
    "blurry, lowres, deformed"
)
#: 원격 input/ 에 고정 파일명으로 밀어올린다(계획 JSON의 placeholder와 동일).
MASK_REMOTE_NAME = "mask.png"
STYLE_REF_REMOTE_NAME = "style_ref.png"

DEFAULT_INPAINT_DENOISE = 0.85
DEFAULT_STYLE_LOCK_DENOISE = 0.55
DEFAULT_INPAINT_GROW = 6
MAX_INPAINT_GROW = 256
DEFAULT_STYLE_WEIGHT = 0.65
MAX_STYLE_WEIGHT = 1.2

#: ControlNet Union에서 depth/canny/lineart/tile/scribble을 실제로 태우는 union type.
#: `comfy/cldm/control_types.py`의 `UNION_CONTROLNET_TYPES` 키와 정확히 일치한다.
UNION_CONTROL_TYPES: Dict[str, str] = {
    "depth": "depth",
    "canny": "canny/lineart/anime_lineart/mlsd",
    "lineart": "canny/lineart/anime_lineart/mlsd",
    "tile": "tile",
    "scribble": "hed/pidi/scribble/ted",
}

MODES = (
    "refine-tile",
    "upscale-fast",
    "guided-generate",
    "inpaint-composite",
    "style-lock",
    "scribble-monoline",
    "scribble-doodle",
)
SCRIBBLE_MODES = ("scribble-monoline", "scribble-doodle")
FAST_8STEP_MODES = ("scribble-monoline", "scribble-doodle")
FAST_8STEP_GUIDED_PRESETS = (
    "gouache-editorial",
    "watercolor-botanical",
    "storybook-scenes",
    "clean3d-icon",
)
PURE_WHITE_LINEART_PRESETS = ("monoline-illustration", "doodle-illustration")
PURE_WHITE_LINEART_MODES = ("scribble-monoline", "scribble-doodle")
PURE_WHITE_FLAT_PRESETS = ("watercolor-botanical", "clean3d-icon")
PURE_WHITE_PRESETS = PURE_WHITE_LINEART_PRESETS + PURE_WHITE_FLAT_PRESETS
CONTROL_TYPES = tuple(UNION_CONTROL_TYPES)

#: 8GB VRAM(WSL2 7.8GB RAM) 예산. 실측: 1280px 폭까지 스왑 스래싱 없음.
MAX_DIFFUSION_WIDTH = 1280
MIN_DIFFUSION_WIDTH = 1024
GRID_ALIGN = 64
#: 명시적 width/height(--enable_bucket SDXL 버킷: 1024x1024, 1152x896, 1248x832 등).
MIN_EXPLICIT_DIM = 512
MAX_EXPLICIT_DIM = MAX_DIFFUSION_WIDTH
EXPLICIT_DIM_ALIGN = 32

#: Stage 3 픽셀 게이트 기본값. `mockups.verify_png`가 소비한다.
DEFAULT_GATE: Dict[str, Any] = {
    "bleed_mode": "full_bleed",
    "min_bytes": 8000,
    "min_stddev": 6.0,
    "min_colors": 32,
    "min_content": 0.20,
    "max_content": 0.995,
    "min_edge_stddev": 0.3,
}

#: 모노라인 선화(순백 배경) 전용 화이트 클린업 파라미터.
#: `monoline-illustration` / `scribble-monoline`은 사진 색보정·종이 그레인을
#: 건너뛰고, 명도 >= WHITE_POINT를 순백(#FFFFFF)으로 스냅하고 그 아래는
#: BLACK_POINT..WHITE_POINT 구간을 선형 대비 스트레치한다.
MONOLINE_WHITE_POINT = 215
MONOLINE_BLACK_POINT = 30

#: 순백 위 선화는 사진보다 콘텐츠 비율이 훨씬 낮고(선 두께), 흑백 2색일 수도 있다.
#: 기본 게이트를 그대로 쓰면 정상 선화가 `min_content`/`min_colors`/엣지 밴드에서
#: 거짓 실패하므로 모노라인 경로에서만 아래 항목을 완화한다.
MONOLINE_GATE_OVERRIDES: Dict[str, Any] = {
    "min_stddev": 2.0,
    "min_colors": 2,
    "min_content": 0.005,
    "min_edge_stddev": 0.0,
}

#: 순백(#FFFFFF) 플랫 배경 위 컬러 수채화·소프트 파스텔 3D 아이콘은 테두리가 순백이라
#: `edge_band_max == 0.0`이고 피사체 면적이 사진보다 작을 수 있다. 컬러 풍부도
#: (`min_stddev`, `min_colors`)는 유지하고 테두리·콘텐츠 하한만 완화한다.
FLAT_WHITE_GATE_OVERRIDES: Dict[str, Any] = {
    "min_content": 0.02,
    "min_edge_stddev": 0.0,
}

#: SVG 벡터화 자동 폴백 우선순위.
VECTORIZE_BACKENDS = ("vtracer", "potrace", "inkscape")
POTRACE_THRESHOLD = 160

#: SVG 결과가 "진짜" 벡터인지 판정할 때 인정하는 도형 요소.
VECTOR_SHAPE_TAGS = ("path", "polygon", "polyline", "rect", "circle")

#: Inkscape CLI `--action-list`에서 찾을 비트맵→패스 추적 액션 이름 후보.
INKSCAPE_TRACE_ACTIONS = ("trace-bitmap", "object-trace", "path-trace")

#: 장르별 화풍 프리셋. `genres.hybrid_preset`가 이 키를 지목한다(#151).
PRESETS: Dict[str, Dict[str, Any]] = {
    "care-interior": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "editorial architectural interior photography, soft natural morning "
            "daylight, tactile linen oak ceramic textures, medium format 50mm lens, "
            "photorealistic, high micro-detail"
        ),
        "neg": (
            "cgi, 3d render, plastic skin, oversaturated, harsh neon, deformed "
            "geometry, watermark, text, logo, blurry"
        ),
        "denoise": 0.24,
        "tile_strength": 0.80,
        "color_balance": {
            "shadows": [-2, 1, 2],
            "midtones": [5, 1, -6],
            "highlights": [4, 0, -5],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -7, "lightness": 2},
        "bright_contrast": {"brightness": 3, "contrast": -4},
        "grain": 0.032,
    },
    "d2c-product-studio": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "high-end commercial product photography, studio softbox rim lighting, "
            "crisp botanical water droplets glass and matte packaging texture, "
            "Phase One IQ4 150MP macro, ultra sharp"
        ),
        "neg": (
            "plastic, cheap cgi, muddy shadows, watermark, deformed bottle, "
            "gibberish text, blurry, low contrast"
        ),
        "denoise": 0.24,
        "tile_strength": 0.82,
        "color_balance": {
            "shadows": [-1, 0, 2],
            "midtones": [2, 0, -2],
            "highlights": [3, 1, -2],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -3, "lightness": 1},
        "bright_contrast": {"brightness": 2, "contrast": 3},
        "grain": 0.018,
    },
    "b2b-tech-object": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "minimalist industrial design object photography, anodized brushed "
            "aluminum and frosted optical glass refraction, clean studio lighting, "
            "Dieter Rams precision, 85mm macro"
        ),
        "neg": (
            "cartoon, sci-fi neon clutter, messy background, watermark, text, "
            "low resolution, noise"
        ),
        "denoise": 0.22,
        "tile_strength": 0.85,
        "color_balance": {
            "shadows": [-2, 0, 4],
            "midtones": [-2, 0, 3],
            "highlights": [0, 0, 2],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -6, "lightness": 1},
        "bright_contrast": {"brightness": 1, "contrast": 4},
        "grain": 0.015,
    },
    "package-material": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "tactile print & packaging studio photography, uncoated cotton paper "
            "fiber texture, subtle blind deboss shadow, natural directional side "
            "window light, crisp edges"
        ),
        "neg": (
            "glossy plastic cgi, warped edges, floating objects, watermark, "
            "blurry, oversaturated"
        ),
        "denoise": 0.23,
        "tile_strength": 0.82,
        "color_balance": {
            "shadows": [0, 0, 1],
            "midtones": [3, 1, -4],
            "highlights": [2, 0, -3],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -5, "lightness": 1},
        "bright_contrast": {"brightness": 2, "contrast": -2},
        "grain": 0.035,
    },
    "editorial-brand": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "Kinfolk Cereal magazine editorial photography, natural directional "
            "light, rich medium format Portra 400 film texture, authentic surface "
            "detail"
        ),
        "neg": (
            "ai sheen, plastic smooth, oversaturated hdr, watermark, text, logo, "
            "deformed"
        ),
        "denoise": 0.26,
        "tile_strength": 0.78,
        "color_balance": {
            "shadows": [-1, 1, 3],
            "midtones": [4, 1, -4],
            "highlights": [3, 0, -4],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -6, "lightness": 1},
        "bright_contrast": {"brightness": 2, "contrast": -2},
        "grain": 0.036,
    },
    "monoline-illustration": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "clean minimalist monoline botanical illustration, single continuous "
            "fine ink line, two-tone limited palette, elegant negative space, "
            "crisp vector-like edges, editorial concept sketch on flat matte paper"
        ),
        "neg": (
            "no text, no letters, no words, no typography, no watermark, no signature, "
            "no logo, photograph, photorealistic, photographic noise, film grain, "
            "heavy gradient, oversaturated, 3d render, blurry, low contrast, clutter, "
            "messy crosshatching, deformed geometry, " + MONOLINE_NEGATIVE_REINFORCEMENT
        ),
        "denoise": 0.26,
        "tile_strength": 0.80,
        "color_balance": {
            "shadows": [0, 0, 0],
            "midtones": [1, 1, 1],
            "highlights": [1, 1, 1],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -10, "lightness": 1},
        "bright_contrast": {"brightness": 2, "contrast": 5},
        # 모노라인은 종이 그레인을 칠하지 않는다 — 순백 배경 위 선화만 남긴다.
        "grain": 0.0,
        "lora": {
            "name": DEFAULT_MONOLINE_LORA,
            "strength_model": DEFAULT_MONOLINE_LORA_STRENGTH,
            "strength_clip": DEFAULT_MONOLINE_LORA_STRENGTH,
            "model_only": True,
            "trigger": DEFAULT_MONOLINE_LORA_TRIGGER,
        },
        "control_type": "scribble",
    },
    "doodle-illustration": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "clean minimalist editorial hand-drawn doodle illustration, playful "
            "black ink pen linework, flat pure white background, simple expressive "
            "shapes, generous negative space, crisp vector-ready edges"
        ),
        "neg": (
            "no text, no letters, no words, no typography, no watermark, no signature, "
            "no logo, photographic noise, film grain, heavy gradient, oversaturated, "
            "blurry, low contrast, clutter, messy crosshatching, deformed geometry, "
            + DOODLE_NEGATIVE_REINFORCEMENT
        ),
        "denoise": 0.26,
        "tile_strength": 0.80,
        "color_balance": {
            "shadows": [0, 0, 0],
            "midtones": [1, 1, 1],
            "highlights": [1, 1, 1],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -10, "lightness": 1},
        "bright_contrast": {"brightness": 2, "contrast": 5},
        # 두들도 순백 배경 위 선화만 남긴다(사진 색보정·종이 그레인 생략).
        "grain": 0.0,
        "lora": {
            "name": DEFAULT_DOODLE_LORA,
            "strength_model": DEFAULT_DOODLE_LORA_STRENGTH,
            "strength_clip": DEFAULT_DOODLE_LORA_STRENGTH,
            "model_only": True,
            "trigger": DEFAULT_DOODLE_LORA_TRIGGER,
        },
        "control_type": "scribble",
    },
    "object3d-minimal": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "minimalist studio 3d object render, matte ceramic stone and frosted "
            "glass surfaces, soft diffused daylight studio lighting, clean solid "
            "neutral backdrop, calm architectural minimalism, crisp geometry"
        ),
        "neg": (
            "ugly, deformed, low resolution, blurry, noisy, oversaturated, "
            + OBJECT3D_NEGATIVE_REINFORCEMENT
        ),
        "denoise": 0.24,
        "tile_strength": 0.82,
        "color_balance": {
            "shadows": [-1, 0, 2],
            "midtones": [0, 0, 1],
            "highlights": [1, 0, 0],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -5, "lightness": 1},
        "bright_contrast": {"brightness": 1, "contrast": 3},
        "grain": 0.015,
        "lora": {
            "name": DEFAULT_OBJECT3D_LORA,
            "strength_model": DEFAULT_OBJECT3D_LORA_STRENGTH,
            "strength_clip": DEFAULT_OBJECT3D_LORA_STRENGTH,
            "model_only": True,
            "trigger": DEFAULT_OBJECT3D_LORA_TRIGGER,
        },
    },
    "podium-unmanned": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "empty minimalist product display podium stage, sculptural travertine "
            "plaster and warm oak plinth, soft architectural daylight shadows, "
            "unoccupied center platform ready for compositing, studio photography"
        ),
        "neg": (
            "ugly, deformed, low resolution, blurry, noisy, oversaturated, "
            + PODIUM_NEGATIVE_REINFORCEMENT
        ),
        "denoise": 0.24,
        "tile_strength": 0.82,
        "color_balance": {
            "shadows": [-1, 0, 2],
            "midtones": [2, 1, -2],
            "highlights": [2, 0, -2],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -4, "lightness": 1},
        "bright_contrast": {"brightness": 2, "contrast": 2},
        "grain": 0.018,
        "lora": {
            "name": DEFAULT_PODIUM_LORA,
            "strength_model": DEFAULT_PODIUM_LORA_STRENGTH,
            "strength_clip": DEFAULT_PODIUM_LORA_STRENGTH,
            "model_only": True,
            "trigger": DEFAULT_PODIUM_LORA_TRIGGER,
        },
    },
    "gouache-editorial": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "flat matte gouache editorial illustration on textured cotton paper, "
            "warm restrained risograph-inspired palette, gentle hand-painted "
            "brushwork, calm balanced editorial composition, generous breathing "
            "room, crisp 2d shapes"
        ),
        "neg": "no text, no logo, " + GOUACHE_NEGATIVE_REINFORCEMENT,
        "denoise": 0.26,
        "tile_strength": 0.80,
        "color_balance": {
            "shadows": [0, 0, 1],
            "midtones": [2, 1, -2],
            "highlights": [2, 0, -2],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -3, "lightness": 1},
        "bright_contrast": {"brightness": 1, "contrast": 1},
        "grain": 0.025,
        "lora": {
            "name": DEFAULT_GOUACHE_LORA,
            "strength_model": DEFAULT_GOUACHE_LORA_STRENGTH,
            "strength_clip": DEFAULT_GOUACHE_LORA_STRENGTH,
            "model_only": True,
            "trigger": DEFAULT_GOUACHE_LORA_TRIGGER,
        },
    },
    "watercolor-botanical": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "delicate watercolor and colored pencil botanical object illustration, "
            "isolated on pure white #FFFFFF flat background, translucent hand-painted "
            "washes, fine botanical pencil outlines, generous clean white margin, "
            "crisp editorial botanical plate"
        ),
        "neg": WATERCOLOR_NEGATIVE_REINFORCEMENT,
        "denoise": 0.26,
        "tile_strength": 0.80,
        "color_balance": {
            "shadows": [0, 0, 0],
            "midtones": [0, 0, 0],
            "highlights": [0, 0, 0],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": 0, "lightness": 0},
        "bright_contrast": {"brightness": 0, "contrast": 0},
        # 순백(#FFFFFF) 플랫 배경을 유지한다 — 사진 색보정·종이 그레인 생략.
        "grain": 0.0,
        "lora": {
            "name": DEFAULT_WATERCOLOR_LORA,
            "strength_model": DEFAULT_WATERCOLOR_LORA_STRENGTH,
            "strength_clip": DEFAULT_WATERCOLOR_LORA_STRENGTH,
            "model_only": True,
            "trigger": DEFAULT_WATERCOLOR_LORA_TRIGGER,
        },
    },
    "storybook-scenes": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "warm natural-light storybook watercolor and gouache editorial scene, "
            "cozy sunlit interior atmosphere, soft dappled window daylight, gentle "
            "hand-painted brushwork, harmonious warm palette, rich narrative depth, "
            "calm balanced widescreen composition"
        ),
        "neg": SCENES_NEGATIVE_REINFORCEMENT,
        "denoise": 0.26,
        "tile_strength": 0.80,
        "color_balance": {
            "shadows": [0, 0, 1],
            "midtones": [3, 1, -3],
            "highlights": [2, 0, -2],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": -3, "lightness": 1},
        "bright_contrast": {"brightness": 1, "contrast": 1},
        "grain": 0.024,
        "lora": {
            "name": DEFAULT_SCENES_LORA,
            "strength_model": DEFAULT_SCENES_LORA_STRENGTH,
            "strength_clip": DEFAULT_SCENES_LORA_STRENGTH,
            "model_only": True,
            "trigger": DEFAULT_SCENES_LORA_TRIGGER,
        },
    },
    "clean3d-icon": {
        "checkpoint": DEFAULT_CHECKPOINT,
        "pos_suffix": (
            "Korean soft pastel matte clean 3d icon object render, smooth clay-like "
            "soft-touch matte surfaces, gentle rounded geometry, blank unmarked "
            "surface without any text or digits, soft diffused studio lighting, "
            "isolated centered on pure white #FFFFFF flat background, clean minimal shadow"
        ),
        "neg": CLEAN3D_NEGATIVE_REINFORCEMENT,
        "denoise": 0.24,
        "tile_strength": 0.82,
        "color_balance": {
            "shadows": [0, 0, 0],
            "midtones": [0, 0, 0],
            "highlights": [0, 0, 0],
            "preserveLuminosity": True,
        },
        "hue_sat": {"hue": 0, "saturation": 0, "lightness": 0},
        "bright_contrast": {"brightness": 0, "contrast": 0},
        # 순백(#FFFFFF) 플랫 배경 + 소프트 파스텔 유지 — 사진 색보정·종이 그레인 생략.
        "grain": 0.0,
        "lora": {
            "name": DEFAULT_CLEAN3D_LORA,
            "strength_model": DEFAULT_CLEAN3D_LORA_STRENGTH,
            "strength_clip": DEFAULT_CLEAN3D_LORA_STRENGTH,
            "model_only": True,
            "trigger": DEFAULT_CLEAN3D_LORA_TRIGGER,
        },
    },
}

#: AI 시연물 고지 문구. `manifest.ai_disclosure`에 그대로 남긴다.
AI_DISCLOSURE = (
    "이미지의 배경·공간·제품 컷은 온디맨드 ComfyUI(SDXL)로 생성한 시연용 "
    "합성 이미지이며 실제 촬영본이 아니다."
)


class VisualHybridError(RuntimeError):
    """러너가 끝까지 가지 못했을 때(SSH·ComfyUI·후처리·게이트)."""


#: 이전 이름 그대로 쓰는 호출부를 위한 **동일 클래스** re-export(#171).
#: `gpu_host.check_gpu_idle()`이 올리는 예외를 `visual_hybrid.GpuBusyError`로 잡는다.
GpuBusyError = gpu_host.GpuBusyError


# ------------------------------------------------------------------ 경로·프리셋


@dataclass(frozen=True)
class VisualPaths:
    """한 실행이 참조하는 원격·로컬 경로. 테스트는 값을 그대로 바꿔 끼운다."""

    ssh_host: str = DEFAULT_SSH_HOST
    distro: str = DEFAULT_WSL_DISTRO
    remote_root: str = DEFAULT_REMOTE_ROOT
    comfy_url: str = DEFAULT_COMFY_URL
    assets_dir: Path = Path(
        os.environ.get("SONAGI_ASSETS_DIR", "/home/ubuntu/sonagi-assets")
    )
    photocraft: str = DEFAULT_PHOTOCRAFT

    @property
    def ondemand(self) -> str:
        return f"{self.remote_root}/ondemand.sh"

    @property
    def input_dir(self) -> str:
        return f"{self.remote_root}/input"

    @property
    def output_dir(self) -> str:
        return f"{self.remote_root}/output"

    def remote_input(self, name: str) -> str:
        return f"{self.input_dir}/{name}"


def list_presets() -> List[str]:
    """사용 가능한 화풍 프리셋 id(정렬). `genres.hybrid_preset`가 이 값을 검증한다."""
    return sorted(PRESETS)


def load_preset(name: str) -> Dict[str, Any]:
    if name not in PRESETS:
        raise VisualHybridError(
            f"프리셋 '{name}'이 없다 (있는 것: {', '.join(list_presets())})"
        )
    return dict(PRESETS[name])


def _runner(runner: Optional[Runner]) -> Runner:
    return runner if runner is not None else core_exec.run


def _ok(result: Any) -> bool:
    if hasattr(result, "ok"):
        return bool(result.ok)
    return getattr(result, "returncode", 0) == 0


def _stdout(result: Any) -> str:
    text = getattr(result, "stdout", "") or ""
    return text if isinstance(text, str) else text.decode("utf-8", "replace")


def _stderr(result: Any) -> str:
    text = getattr(result, "stderr", "") or ""
    return text if isinstance(text, str) else text.decode("utf-8", "replace")


# ------------------------------------------------------------------ SSH 브리지
#
# 실제 구현은 `graphs/adapters/gpu_host.py`(3D와 공유, #171)에 있다. 여기서는
# 오류 타입만 `VisualHybridError`로 번역해 이 모듈의 공개 계약을 유지한다.


def _ssh_python(
    code: str,
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    payload: Optional[str] = None,
    timeout: float = 120,
    what: str = "원격 파이썬",
) -> str:
    """원격(WSL) 파이썬을 한 번 실행하고 stdout을 돌려준다. 실패는 예외."""
    paths = paths or VisualPaths()
    try:
        return gpu_host.ssh_python(
            code,
            paths=paths,
            runner=runner,
            payload=payload,
            timeout=timeout,
            what=what,
        )
    except gpu_host.Scene3DError as exc:
        raise VisualHybridError(str(exc)) from exc


def check_gpu_idle(
    *, paths: Optional[VisualPaths] = None, runner: Optional[Runner] = None
) -> Dict[str, Any]:
    """공유 GPU(`mindulle-gp66`)에 외부 연산 프로세스가 있는지 확인한다.

    있으면 `GpuBusyError`로 **시작 전에** 멈춘다. 조용히 남의 작업을 죽이지 않는다.
    Windows 네이티브 앱까지 보려면 이중 프로브가 필요하다 — 구현은 `gpu_host`가
    소유하고, 이 함수는 기존 시그니처(`{"idle": bool, "procs": [...]}`)만 유지한다.
    """
    paths = paths or VisualPaths()
    try:
        gpu_host.check_gpu_idle(paths=paths, runner=runner)
    except gpu_host.GpuBusyError:
        raise
    except gpu_host.Scene3DError as exc:
        raise VisualHybridError(str(exc)) from exc
    return {"idle": True, "procs": []}


def push_file(
    local_path: Path,
    remote_path: str,
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    timeout: float = 120,
) -> None:
    """로컬 파일을 base64로 감싸 WSL에 쓴다(core/exec는 텍스트만 다룬다)."""
    try:
        gpu_host.push_file(
            local_path,
            remote_path,
            paths=paths or VisualPaths(),
            runner=runner,
            timeout=timeout,
            what="이미지 업로드",
        )
    except gpu_host.Scene3DError as exc:
        raise VisualHybridError(str(exc)) from exc


def pull_file(
    remote_path: str,
    local_path: Path,
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    timeout: float = 120,
) -> Path:
    """WSL 파일을 base64로 받아 로컬에 쓴다."""
    try:
        return gpu_host.pull_file(
            remote_path,
            local_path,
            paths=paths or VisualPaths(),
            runner=runner,
            timeout=timeout,
            what="이미지 다운로드",
        )
    except gpu_host.Scene3DError as exc:
        raise VisualHybridError(str(exc)) from exc


# ------------------------------------------------------------------ Stage 1 초안


@dataclass(frozen=True)
class DraftResult:
    """Stage 1 결과. `used=False`면 로컬 가이드로 폴백했다는 뜻이다."""

    used: bool
    path: Optional[Path] = None
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "used": self.used,
            "path": str(self.path) if self.path else None,
            "reason": self.reason,
        }


#: 클라우드 초안은 **한 번만** 시도한다. 503/타임아웃이면 재시도 없이 폴백한다.
CLOUD_DRAFT_TIMEOUT = 20.0


def fetch_cloud_draft(
    prompt: str,
    out_path: Path,
    *,
    endpoint: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout: float = CLOUD_DRAFT_TIMEOUT,
    fetcher: Optional[Callable[[str, Dict[str, Any], float], bytes]] = None,
) -> DraftResult:
    """Stage 1 클라우드 1K 초안. 실패(503·타임아웃·미설정)는 **즉시 폴백**한다.

    `fetcher(url, payload, timeout) -> bytes`를 주입하면 네트워크 없이 검증한다.
    재시도 루프를 두지 않는 것이 요구사항이다 — 503이 계속 나면 로컬 가이드가 답이다.
    """
    url = endpoint or os.environ.get("SONAGI_IMAGE_GEN_URL", "")
    if not url:
        return DraftResult(used=False, reason="cloud_unconfigured")
    payload = {
        "prompt": prompt,
        "aspect_ratio": "1:1",
        "resolution": "1024",
    }
    key = api_key or os.environ.get("SONAGI_IMAGE_GEN_KEY", "")
    if key:
        payload["api_key"] = key
    fetch = fetcher or _urlopen_bytes
    try:
        data = fetch(url, payload, timeout)
    except urllib.error.HTTPError as exc:
        # 503/429 등은 재시도하지 않는다 — 한 번 실패하면 로컬 가이드로 폴백.
        return DraftResult(used=False, reason=f"http_{exc.code}")
    except (TimeoutError, socket.timeout) as exc:
        return DraftResult(used=False, reason=f"timeout({type(exc).__name__})")
    except urllib.error.URLError as exc:
        reason = "timeout" if "timed out" in str(exc.reason).lower() else "network"
        return DraftResult(used=False, reason=reason)
    except Exception as exc:  # noqa: BLE001 - 클라우드는 언제든 실패할 수 있다
        return DraftResult(used=False, reason=f"draft_error:{type(exc).__name__}")
    if not data:
        return DraftResult(used=False, reason="empty_response")
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return DraftResult(used=True, path=target, reason="cloud_ok")


def _urlopen_bytes(url: str, payload: Mapping[str, Any], timeout: float) -> bytes:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


# ------------------------------------------------------------------ Stage 2 워크플로우


def _diffusion_size(width: int, height: int, target_width: int) -> Tuple[int, int]:
    """8GB VRAM 예산 안의 작업 해상도(64 배수)를 계산한다."""
    work_w = min(max(target_width, MIN_DIFFUSION_WIDTH), MAX_DIFFUSION_WIDTH)
    work_w = max(GRID_ALIGN, (work_w // GRID_ALIGN) * GRID_ALIGN)
    work_h = max(640, (round(height * (work_w / width)) // GRID_ALIGN) * GRID_ALIGN)
    return work_w, work_h


def _validate_explicit_dim(raw: Any, label: str) -> int:
    if isinstance(raw, bool):
        raise VisualHybridError(f"{label}는 정수여야 한다: {raw!r}")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise VisualHybridError(f"{label}는 정수여야 한다: {raw!r}") from exc
    if isinstance(raw, float) and not float(raw).is_integer():
        raise VisualHybridError(f"{label}는 정수여야 한다: {raw!r}")
    if not (MIN_EXPLICIT_DIM <= value <= MAX_EXPLICIT_DIM):
        raise VisualHybridError(
            f"{label}는 {MIN_EXPLICIT_DIM}..{MAX_EXPLICIT_DIM} 범위여야 한다: {value}"
        )
    if value % EXPLICIT_DIM_ALIGN != 0:
        raise VisualHybridError(
            f"{label}는 {EXPLICIT_DIM_ALIGN} 배수여야 한다: {value}"
        )
    return value


def _resolve_work_size(
    source_size: Tuple[int, int],
    target_width: int,
    *,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> Tuple[int, int]:
    """작업 해상도를 결정한다. width/height 지정 시 SDXL 버킷 크기를 그대로 쓴다."""
    if width is None and height is None:
        return _diffusion_size(source_size[0], source_size[1], target_width)
    if width is None or height is None:
        raise VisualHybridError("width와 height는 함께 지정해야 한다")
    return (
        _validate_explicit_dim(width, "width"),
        _validate_explicit_dim(height, "height"),
    )


def _validate_style_weight(style_weight: Any) -> float:
    try:
        weight = float(style_weight)
    except (TypeError, ValueError) as exc:
        raise VisualHybridError(
            f"style_weight는 숫자여야 한다: {style_weight!r}"
        ) from exc
    if not (0.0 < weight <= MAX_STYLE_WEIGHT):
        raise VisualHybridError(
            f"style_weight는 0.0 < weight <= {MAX_STYLE_WEIGHT} 범위여야 한다: {weight}"
        )
    return weight


def _validate_inpaint_grow(inpaint_grow: Any) -> int:
    if isinstance(inpaint_grow, bool):
        raise VisualHybridError(f"inpaint_grow는 정수여야 한다: {inpaint_grow!r}")
    try:
        grow = int(inpaint_grow)
    except (TypeError, ValueError) as exc:
        raise VisualHybridError(
            f"inpaint_grow는 정수여야 한다: {inpaint_grow!r}"
        ) from exc
    if isinstance(inpaint_grow, float) and not float(inpaint_grow).is_integer():
        raise VisualHybridError(f"inpaint_grow는 정수여야 한다: {inpaint_grow!r}")
    if not (0 <= grow <= MAX_INPAINT_GROW):
        raise VisualHybridError(
            f"inpaint_grow는 0..{MAX_INPAINT_GROW} 범위여야 한다: {grow}"
        )
    return grow


def default_preset_for_mode(mode: str) -> str:
    """모드만 주어졌을 때 사용할 기본 프리셋을 결정한다."""
    if mode == "scribble-monoline":
        return "monoline-illustration"
    if mode == "scribble-doodle":
        return "doodle-illustration"
    return "d2c-product-studio"


def default_monoline_lora_strength(checkpoint_name: str) -> float:
    """체크포인트별 검증 LoRA 강도 — ZavyChromaXL 1.15, SDXL Base 1.10."""
    ckpt = str(checkpoint_name or "").lower()
    if "sd_xl_base" in ckpt:
        return DEFAULT_MONOLINE_LORA_STRENGTH_SDXL_BASE
    return DEFAULT_MONOLINE_LORA_STRENGTH


def default_doodle_lora_strength(checkpoint_name: str) -> float:
    """체크포인트별 검증 두들 LoRA 강도 — ZavyChromaXL 1.15, SDXL Base 1.10."""
    ckpt = str(checkpoint_name or "").lower()
    if "sd_xl_base" in ckpt:
        return DEFAULT_DOODLE_LORA_STRENGTH_SDXL_BASE
    return DEFAULT_DOODLE_LORA_STRENGTH


def _preset_lora_profile(
    mode: str, preset: Optional[str], cfg: Mapping[str, Any]
) -> Optional[Dict[str, Any]]:
    """모드·프리셋에 기본 배선된 Mindulle LoRA 프로파일을 돌려준다."""
    checkpoint = str(cfg.get("checkpoint", DEFAULT_CHECKPOINT))
    if mode == "scribble-doodle" or (
        mode != "scribble-monoline" and preset == "doodle-illustration"
    ):
        return {
            "name": DEFAULT_DOODLE_LORA,
            "strength": default_doodle_lora_strength(checkpoint),
            "trigger": DEFAULT_DOODLE_LORA_TRIGGER,
            "model_only": True,
            "expected_preset": "doodle-illustration",
        }
    if mode == "scribble-monoline" or preset == "monoline-illustration":
        return {
            "name": DEFAULT_MONOLINE_LORA,
            "strength": default_monoline_lora_strength(checkpoint),
            "trigger": DEFAULT_MONOLINE_LORA_TRIGGER,
            "model_only": True,
            "expected_preset": "monoline-illustration",
        }
    if preset == "object3d-minimal":
        return {
            "name": DEFAULT_OBJECT3D_LORA,
            "strength": DEFAULT_OBJECT3D_LORA_STRENGTH,
            "trigger": DEFAULT_OBJECT3D_LORA_TRIGGER,
            "model_only": True,
            "expected_preset": "object3d-minimal",
        }
    if preset == "podium-unmanned":
        return {
            "name": DEFAULT_PODIUM_LORA,
            "strength": DEFAULT_PODIUM_LORA_STRENGTH,
            "trigger": DEFAULT_PODIUM_LORA_TRIGGER,
            "model_only": True,
            "expected_preset": "podium-unmanned",
        }
    if preset == "gouache-editorial":
        return {
            "name": DEFAULT_GOUACHE_LORA,
            "strength": DEFAULT_GOUACHE_LORA_STRENGTH,
            "trigger": DEFAULT_GOUACHE_LORA_TRIGGER,
            "model_only": True,
            "expected_preset": "gouache-editorial",
        }
    if preset == "watercolor-botanical":
        return {
            "name": DEFAULT_WATERCOLOR_LORA,
            "strength": DEFAULT_WATERCOLOR_LORA_STRENGTH,
            "trigger": DEFAULT_WATERCOLOR_LORA_TRIGGER,
            "model_only": True,
            "expected_preset": "watercolor-botanical",
        }
    if preset == "storybook-scenes":
        return {
            "name": DEFAULT_SCENES_LORA,
            "strength": DEFAULT_SCENES_LORA_STRENGTH,
            "trigger": DEFAULT_SCENES_LORA_TRIGGER,
            "model_only": True,
            "expected_preset": "storybook-scenes",
        }
    if preset == "clean3d-icon":
        return {
            "name": DEFAULT_CLEAN3D_LORA,
            "strength": DEFAULT_CLEAN3D_LORA_STRENGTH,
            "trigger": DEFAULT_CLEAN3D_LORA_TRIGGER,
            "model_only": True,
            "expected_preset": "clean3d-icon",
        }
    return None


def _validate_lora_strength(raw: Any, label: str = "lora_strength") -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise VisualHybridError(f"{label}가 숫자가 아니다: {raw!r}") from exc
    if not (0.0 < value <= 2.0):
        raise VisualHybridError(f"{label}는 0.0 < x <= 2.0 범위여야 한다: {value}")
    return value


def _validate_lora(lora: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if lora is None:
        return None
    if not isinstance(lora, Mapping):
        raise VisualHybridError(f"lora는 매핑이어야 한다: {lora!r}")
    name = str(lora.get("name") or "").strip()
    if not name:
        raise VisualHybridError("lora 이름이 비어 있다")
    if not name.endswith(".safetensors"):
        raise VisualHybridError(f"lora 이름은 .safetensors여야 한다: {name!r}")
    payload: Dict[str, Any] = {"name": name}
    for key, default in (
        ("strength_model", 0.8),
        ("strength_clip", 0.8),
    ):
        payload[key] = _validate_lora_strength(lora.get(key, default), f"lora {key}")
    if lora.get("model_only"):
        payload["model_only"] = True
    trigger = str(lora.get("trigger") or "").strip()
    if trigger:
        payload["trigger"] = trigger
    return payload


def _resolve_loras(
    mode: str,
    cfg: Mapping[str, Any],
    lora: Optional[Mapping[str, Any]],
    fast_8step: bool,
    *,
    preset: Optional[str] = None,
    lora_name: Optional[str] = None,
    lora_strength: Optional[float] = None,
    no_lora: bool = False,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """명시 LoRA가 없으면 모드·프리셋 기본 LoRA를 쓰고, 8-step이면 체이닝한다."""
    fast_8step_allowed = mode in FAST_8STEP_MODES or (
        mode == "guided-generate" and preset in FAST_8STEP_GUIDED_PRESETS
    )
    if fast_8step and not fast_8step_allowed:
        allowed_presets = "/".join(FAST_8STEP_GUIDED_PRESETS)
        raise VisualHybridError(
            "--fast-8step은 scribble-monoline/scribble-doodle 모드 또는 "
            f"guided-generate {allowed_presets} 프리셋 전용이다"
        )
    if no_lora and (lora is not None or lora_name or lora_strength is not None):
        raise VisualHybridError(
            "--no-lora는 --lora/--lora-name/--lora-strength와 함께 쓸 수 없다"
        )
    override = (
        _validate_lora_strength(lora_strength) if lora_strength is not None else None
    )
    profile = _preset_lora_profile(mode, preset, cfg)

    primary: Optional[Dict[str, Any]] = None
    if no_lora:
        primary = None
    elif lora is not None:
        primary = _validate_lora(lora)
        if primary is not None and profile is not None:
            primary["model_only"] = bool(profile["model_only"])
            primary.setdefault("trigger", profile["trigger"])
    elif lora_name is not None:
        strength = (
            override
            if override is not None
            else (profile["strength"] if profile is not None else 0.8)
        )
        raw_lora: Dict[str, Any] = {
            "name": str(lora_name).strip(),
            "strength_model": strength,
            "strength_clip": strength,
        }
        if profile is not None:
            raw_lora["model_only"] = bool(profile["model_only"])
            raw_lora["trigger"] = profile["trigger"]
        primary = _validate_lora(raw_lora)
    elif profile is not None:
        raw_lora = (
            dict(cfg.get("lora") or {})
            if preset == profile["expected_preset"]
            else {}
        )
        if not str(raw_lora.get("name") or "").strip():
            raw_lora["name"] = profile["name"]
        strength = override if override is not None else profile["strength"]
        raw_lora["strength_model"] = strength
        raw_lora["strength_clip"] = strength
        raw_lora["model_only"] = bool(profile["model_only"])
        raw_lora.setdefault("trigger", profile["trigger"])
        primary = _validate_lora(raw_lora)
    else:
        primary = _validate_lora(cfg.get("lora"))

    if primary is not None and override is not None:
        primary["strength_model"] = override
        primary["strength_clip"] = override
    if primary is None and override is not None:
        raise VisualHybridError("--lora-strength를 쓰려면 LoRA가 있어야 한다")

    loras: List[Dict[str, Any]] = []
    if primary is not None:
        loras.append(primary)
    if fast_8step:
        if primary is None or primary["name"] != FAST_8STEP_LORA:
            loras.append(
                {
                    "name": FAST_8STEP_LORA,
                    "strength_model": 1.0,
                    "strength_clip": 1.0,
                }
            )
    return primary, loras


def _lora_nodes(
    loras: Sequence[Mapping[str, Any]],
    model_ref: Sequence[Any],
    clip_ref: Sequence[Any],
) -> Tuple[List[Any], List[Any], Dict[str, Any]]:
    """LoRA 체인. model_only 항목은 `LoraLoaderModelOnly`로 MODEL만 갱신한다.

    LoRA가 없으면 체크포인트 참조를 그대로 쓴다(기존 경로 무변경).
    """
    model = list(model_ref)
    clip = list(clip_ref)
    nodes: Dict[str, Any] = {}
    for index, lora in enumerate(loras):
        node_id = str(90 + index)
        if lora.get("model_only"):
            nodes[node_id] = {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {
                    "lora_name": str(lora["name"]),
                    "strength_model": float(lora.get("strength_model", 0.8)),
                    "model": list(model),
                },
            }
            model = [node_id, 0]
            continue
        nodes[node_id] = {
            "class_type": "LoraLoader",
            "inputs": {
                "lora_name": str(lora["name"]),
                "strength_model": float(lora.get("strength_model", 0.8)),
                "strength_clip": float(lora.get("strength_clip", 0.8)),
                "model": list(model),
                "clip": list(clip),
            },
        }
        model = [node_id, 0]
        clip = [node_id, 1]
    return model, clip, nodes


def _prepend_trigger(prompt: str, trigger: str) -> str:
    """LoRA 트리거 토큰을 멱등하게 선두에 붙인다."""
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(trigger)}(?![A-Za-z0-9_])"
    if re.search(pattern, prompt):
        return prompt
    return f"{trigger}, {prompt}" if prompt else trigger


_prepend_monoline_trigger = _prepend_trigger


def _reinforce_negative(negative: str, reinforcement: str) -> str:
    """네거티브 프롬프트에 필수 가드레일을 멱등하게 보강한다."""
    if reinforcement in negative:
        return negative
    return (
        f"{negative}, {reinforcement}".strip(", ") if negative else reinforcement
    )


def _reinforce_monoline_negative(negative: str) -> str:
    """모노라인 네거티브에 2D·로고/텍스트 차단 가드레일을 멱등하게 보강한다."""
    return _reinforce_negative(negative, MONOLINE_NEGATIVE_REINFORCEMENT)


def _ipadapter_nodes(
    model_ref: Sequence[Any],
    *,
    style_remote_name: str,
    weight: float,
) -> Tuple[List[Any], Dict[str, Any]]:
    """ComfyUI_IPAdapter_plus 실물 노드로 SDXL ViT-H 모델 조건을 주입한다.

    노드 IDs 20..23을 쓴다(기존 1..11, LoRA 90..과 충돌하지 않는다).
    - 20 LoadImage(style_ref)
    - 21 IPAdapterModelLoader(ip-adapter_sdxl_vit-h.safetensors)
    - 22 CLIPVisionLoader(clip-vision_vit-h.safetensors)
    - 23 IPAdapterAdvanced(weight_type="style transfer", clip_vision=22:0)
    """
    nodes: Dict[str, Any] = {
        "20": {"class_type": "LoadImage", "inputs": {"image": style_remote_name}},
        "21": {
            "class_type": "IPAdapterModelLoader",
            "inputs": {"ipadapter_file": IPADAPTER_MODEL},
        },
        "22": {
            "class_type": "CLIPVisionLoader",
            "inputs": {"clip_name": CLIP_VISION_MODEL},
        },
        "23": {
            "class_type": "IPAdapterAdvanced",
            "inputs": {
                "model": list(model_ref),
                "ipadapter": ["21", 0],
                "image": ["20", 0],
                "weight": float(weight),
                "weight_type": "style transfer",
                "combine_embeds": "concat",
                "start_at": 0.0,
                "end_at": 1.0,
                "embeds_scaling": "V only",
                "clip_vision": ["22", 0],
            },
        },
    }
    return ["23", 0], nodes


def _effective_denoise(
    mode: str, cfg: Mapping[str, Any], denoise: Optional[float]
) -> float:
    if denoise is not None:
        return float(denoise)
    if mode == "inpaint-composite":
        return DEFAULT_INPAINT_DENOISE
    if mode == "style-lock":
        return DEFAULT_STYLE_LOCK_DENOISE
    return float(cfg["denoise"])


def build_workflows(
    mode: str,
    preset: str,
    *,
    work_w: int,
    work_h: int,
    prompt: str,
    remote_input_name: str,
    control_type: str = "depth",
    seed: int = DEFAULT_SEED,
    denoise: Optional[float] = None,
    target_width: int = 1920,
    lora: Optional[Mapping[str, Any]] = None,
    mask_name: Optional[str] = None,
    inpaint_grow: int = DEFAULT_INPAINT_GROW,
    style_ref_name: Optional[str] = None,
    style_weight: float = DEFAULT_STYLE_WEIGHT,
    fast_8step: bool = False,
    lora_name: Optional[str] = None,
    lora_strength: Optional[float] = None,
    no_lora: bool = False,
) -> List[Dict[str, Any]]:
    """ComfyUI API 워크플로우를 만든다. GPU는 건드리지 않는다(순수 함수)."""
    if mode not in MODES:
        raise VisualHybridError(
            f"모드를 알 수 없다: {mode!r} (가능: {', '.join(MODES)})"
        )
    effective_control_type = (
        "scribble" if mode in SCRIBBLE_MODES else control_type
    )
    if effective_control_type not in UNION_CONTROL_TYPES:
        raise VisualHybridError(
            f"control_type을 알 수 없다: {effective_control_type!r} "
            f"(가능: {', '.join(CONTROL_TYPES)})"
        )
    grow = _validate_inpaint_grow(inpaint_grow)
    weight = _validate_style_weight(style_weight)
    cfg = load_preset(preset)
    primary_lora, loras = _resolve_loras(
        mode,
        cfg,
        lora,
        fast_8step,
        preset=preset,
        lora_name=lora_name,
        lora_strength=lora_strength,
        no_lora=no_lora,
    )
    doodle_mode = mode == "scribble-doodle" or (
        mode != "scribble-monoline" and preset == "doodle-illustration"
    )
    monoline_mode = (
        not doodle_mode
        and (mode == "scribble-monoline" or preset == "monoline-illustration")
    )
    pos_prompt = f"{prompt}, {cfg['pos_suffix']}".strip(", ")
    if primary_lora and primary_lora.get("trigger"):
        pos_prompt = _prepend_trigger(pos_prompt, str(primary_lora["trigger"]))
    elif primary_lora and primary_lora.get("model_only"):
        fallback_trigger = (
            DEFAULT_DOODLE_LORA_TRIGGER
            if doodle_mode
            else DEFAULT_MONOLINE_LORA_TRIGGER
        )
        pos_prompt = _prepend_trigger(pos_prompt, fallback_trigger)
    neg_prompt = cfg["neg"]
    if doodle_mode:
        neg_prompt = _reinforce_negative(neg_prompt, DOODLE_NEGATIVE_REINFORCEMENT)
    elif monoline_mode:
        neg_prompt = _reinforce_monoline_negative(neg_prompt)
    elif preset == "object3d-minimal":
        neg_prompt = _reinforce_negative(
            neg_prompt, OBJECT3D_NEGATIVE_REINFORCEMENT
        )
    elif preset == "podium-unmanned":
        neg_prompt = _reinforce_negative(neg_prompt, PODIUM_NEGATIVE_REINFORCEMENT)
    elif preset == "gouache-editorial":
        neg_prompt = _reinforce_negative(neg_prompt, GOUACHE_NEGATIVE_REINFORCEMENT)
    elif preset == "watercolor-botanical":
        neg_prompt = _reinforce_negative(
            neg_prompt, WATERCOLOR_NEGATIVE_REINFORCEMENT
        )
    elif preset == "storybook-scenes":
        neg_prompt = _reinforce_negative(neg_prompt, SCENES_NEGATIVE_REINFORCEMENT)
    elif preset == "clean3d-icon":
        neg_prompt = _reinforce_negative(neg_prompt, CLEAN3D_NEGATIVE_REINFORCEMENT)
    actual_denoise = _effective_denoise(mode, cfg, denoise)
    model_ref, clip_ref, lora_nodes = _lora_nodes(loras, ["1", 0], ["1", 1])

    if mode == "style-lock" and not style_ref_name:
        style_ref_name = STYLE_REF_REMOTE_NAME
    ip_nodes: Dict[str, Any] = {}
    if style_ref_name and mode != "upscale-fast":
        model_ref, ip_nodes = _ipadapter_nodes(
            model_ref, style_remote_name=str(style_ref_name), weight=weight
        )
    if mode == "inpaint-composite" and not mask_name:
        mask_name = MASK_REMOTE_NAME

    if mode == "upscale-fast":
        return [
            {
                "1": {
                    "class_type": "LoadImage",
                    "inputs": {"image": remote_input_name},
                },
                "2": {
                    "class_type": "UpscaleModelLoader",
                    "inputs": {"model_name": UPSCALER_FAST},
                },
                "3": {
                    "class_type": "ImageUpscaleWithModel",
                    "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]},
                },
                "4": {
                    "class_type": "SaveImage",
                    "inputs": {"filename_prefix": "hybrid_fast", "images": ["3", 0]},
                },
            }
        ]

    if mode == "refine-tile":
        up_model = UPSCALER_OPTICAL if target_width <= 2560 else UPSCALER_FAST
        pass1: Dict[str, Any] = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": cfg["checkpoint"]},
            },
            "2": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": pos_prompt, "clip": clip_ref},
            },
            "3": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": neg_prompt, "clip": clip_ref},
            },
            "4": {"class_type": "LoadImage", "inputs": {"image": remote_input_name}},
            "5": {
                "class_type": "ControlNetLoader",
                "inputs": {"control_net_name": DEFAULT_CONTROLNET},
            },
            "6": {
                "class_type": "SetUnionControlNetType",
                "inputs": {"control_net": ["5", 0], "type": "tile"},
            },
            "7": {
                "class_type": "ControlNetApplyAdvanced",
                "inputs": {
                    "positive": ["2", 0],
                    "negative": ["3", 0],
                    "control_net": ["6", 0],
                    "image": ["4", 0],
                    "strength": cfg["tile_strength"],
                    "start_percent": 0.0,
                    "end_percent": 0.90,
                    "vae": ["1", 2],
                },
            },
            "8": {
                "class_type": "VAEEncodeTiled",
                "inputs": {
                    "pixels": ["4", 0],
                    "vae": ["1", 2],
                    "tile_size": 512,
                    "overlap": 64,
                    "temporal_size": 64,
                    "temporal_overlap": 8,
                },
            },
            "9": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": int(seed),
                    "steps": 16,
                    "cfg": 5.5,
                    "sampler_name": "dpmpp_2m_sde",
                    "scheduler": "karras",
                    "denoise": actual_denoise,
                    "model": model_ref,
                    "positive": ["7", 0],
                    "negative": ["7", 1],
                    "latent_image": ["8", 0],
                },
            },
            "10": {
                "class_type": "VAEDecodeTiled",
                "inputs": {
                    "samples": ["9", 0],
                    "vae": ["1", 2],
                    "tile_size": 512,
                    "overlap": 64,
                    "temporal_size": 64,
                    "temporal_overlap": 8,
                },
            },
            "11": {
                "class_type": "SaveImage",
                "inputs": {"filename_prefix": "hybrid_tile_p1", "images": ["10", 0]},
            },
        }
        pass1.update(lora_nodes)
        pass1.update(ip_nodes)
        pass2 = {
            "1": {
                "class_type": "LoadImage",
                "inputs": {"image": "hybrid_pass1_out.png"},
            },
            "2": {
                "class_type": "UpscaleModelLoader",
                "inputs": {"model_name": up_model},
            },
            "3": {
                "class_type": "ImageUpscaleWithModel",
                "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]},
            },
            "4": {
                "class_type": "SaveImage",
                "inputs": {"filename_prefix": "hybrid_tile_p2", "images": ["3", 0]},
            },
        }
        return [pass1, pass2]

    if mode == "inpaint-composite":
        workflow: Dict[str, Any] = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": cfg["checkpoint"]},
            },
            "2": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": pos_prompt, "clip": clip_ref},
            },
            "3": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": neg_prompt, "clip": clip_ref},
            },
            "4": {"class_type": "LoadImage", "inputs": {"image": remote_input_name}},
            "5": {
                "class_type": "LoadImageMask",
                "inputs": {"image": mask_name, "channel": "red"},
            },
            "6": {
                "class_type": "INPAINT_ExpandMask",
                "inputs": {
                    "mask": ["5", 0],
                    "grow": int(grow),
                    "blur": 0,
                    "blur_type": "gaussian",
                },
            },
            "7": {
                "class_type": "INPAINT_LoadFooocusInpaint",
                "inputs": {"head": FOOOCUS_HEAD, "patch": FOOOCUS_PATCH},
            },
            "8": {
                "class_type": "INPAINT_VAEEncodeInpaintConditioning",
                "inputs": {
                    "positive": ["2", 0],
                    "negative": ["3", 0],
                    "vae": ["1", 2],
                    "pixels": ["4", 0],
                    "mask": ["6", 0],
                },
            },
            "9": {
                "class_type": "INPAINT_ApplyFooocusInpaint",
                "inputs": {
                    "model": model_ref,
                    "patch": ["7", 0],
                    "latent": ["8", 2],
                },
            },
            "10": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": int(seed),
                    "steps": 24,
                    "cfg": 6.0,
                    "sampler_name": "dpmpp_2m_sde",
                    "scheduler": "karras",
                    "denoise": actual_denoise,
                    "model": ["9", 0],
                    "positive": ["8", 0],
                    "negative": ["8", 1],
                    "latent_image": ["8", 3],
                },
            },
            "11": {
                "class_type": "VAEDecodeTiled",
                "inputs": {
                    "samples": ["10", 0],
                    "vae": ["1", 2],
                    "tile_size": 512,
                    "overlap": 64,
                    "temporal_size": 64,
                    "temporal_overlap": 8,
                },
            },
            "12": {
                "class_type": "SaveImage",
                "inputs": {"filename_prefix": "hybrid_inpaint", "images": ["11", 0]},
            },
        }
        workflow.update(lora_nodes)
        workflow.update(ip_nodes)
        return [workflow]

    if mode == "style-lock":
        workflow = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": cfg["checkpoint"]},
            },
            "2": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": pos_prompt, "clip": clip_ref},
            },
            "3": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": neg_prompt, "clip": clip_ref},
            },
            "4": {"class_type": "LoadImage", "inputs": {"image": remote_input_name}},
            "5": {
                "class_type": "VAEEncodeTiled",
                "inputs": {
                    "pixels": ["4", 0],
                    "vae": ["1", 2],
                    "tile_size": 512,
                    "overlap": 64,
                    "temporal_size": 64,
                    "temporal_overlap": 8,
                },
            },
            "6": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": int(seed),
                    "steps": 24,
                    "cfg": 6.0,
                    "sampler_name": "dpmpp_2m_sde",
                    "scheduler": "karras",
                    "denoise": actual_denoise,
                    "model": model_ref,
                    "positive": ["2", 0],
                    "negative": ["3", 0],
                    "latent_image": ["5", 0],
                },
            },
            "7": {
                "class_type": "VAEDecodeTiled",
                "inputs": {
                    "samples": ["6", 0],
                    "vae": ["1", 2],
                    "tile_size": 512,
                    "overlap": 64,
                    "temporal_size": 64,
                    "temporal_overlap": 8,
                },
            },
            "8": {
                "class_type": "SaveImage",
                "inputs": {
                    "filename_prefix": "hybrid_style_lock",
                    "images": ["7", 0],
                },
            },
        }
        workflow.update(lora_nodes)
        workflow.update(ip_nodes)
        return [workflow]

    # guided-generate / scribble-monoline / scribble-doodle: 가이드 위에 생성
    workflow = {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": cfg["checkpoint"]},
        },
        "2": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": pos_prompt, "clip": clip_ref},
        },
        "3": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": neg_prompt, "clip": clip_ref},
        },
        "4": {"class_type": "LoadImage", "inputs": {"image": remote_input_name}},
        "5": {
            "class_type": "ControlNetLoader",
            "inputs": {"control_net_name": DEFAULT_CONTROLNET},
        },
        "6": {
            "class_type": "SetUnionControlNetType",
            "inputs": {
                "control_net": ["5", 0],
                "type": UNION_CONTROL_TYPES[effective_control_type],
            },
        },
        "7": {
            "class_type": "ControlNetApplyAdvanced",
            "inputs": {
                "positive": ["2", 0],
                "negative": ["3", 0],
                "control_net": ["6", 0],
                "image": ["4", 0],
                "strength": (
                    DOODLE_CONTROLNET_STRENGTH
                    if doodle_mode
                    else MONOLINE_CONTROLNET_STRENGTH
                    if monoline_mode
                    else 0.78
                ),
                "start_percent": (
                    DOODLE_CONTROLNET_START
                    if doodle_mode
                    else MONOLINE_CONTROLNET_START
                    if monoline_mode
                    else 0.0
                ),
                "end_percent": (
                    DOODLE_CONTROLNET_END
                    if doodle_mode
                    else MONOLINE_CONTROLNET_END
                    if monoline_mode
                    else 0.82
                ),
                "vae": ["1", 2],
            },
        },
        "8": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": work_w, "height": work_h, "batch_size": 1},
        },
        "9": {
            "class_type": "KSampler",
            "inputs": {
                "seed": int(seed),
                "steps": 8 if fast_8step else 24,
                "cfg": 2.0 if fast_8step else 6.0,
                "sampler_name": "dpmpp_2m_sde",
                "scheduler": "karras",
                "denoise": 1.0,
                "model": model_ref,
                "positive": ["7", 0],
                "negative": ["7", 1],
                "latent_image": ["8", 0],
            },
        },
        "10": {
            "class_type": "VAEDecodeTiled",
            "inputs": {
                "samples": ["9", 0],
                "vae": ["1", 2],
                "tile_size": 512,
                "overlap": 64,
                "temporal_size": 64,
                "temporal_overlap": 8,
            },
        },
        "11": {
            "class_type": "SaveImage",
            "inputs": {
                "filename_prefix": (
                    "hybrid_doodle"
                    if mode == "scribble-doodle"
                    else "hybrid_monoline"
                    if mode == "scribble-monoline"
                    else "hybrid_guided"
                ),
                "images": ["10", 0],
            },
        },
    }
    workflow.update(lora_nodes)
    workflow.update(ip_nodes)
    return [workflow]


def build_plan(
    mode: str = "refine-tile",
    preset: Optional[str] = None,
    *,
    prompt: str = "",
    control_type: str = "depth",
    seed: int = DEFAULT_SEED,
    denoise: Optional[float] = None,
    target_width: int = 1920,
    source_size: Tuple[int, int] = (1024, 1024),
    width: Optional[int] = None,
    height: Optional[int] = None,
    lora: Optional[Mapping[str, Any]] = None,
    mask_path: Optional[Path] = None,
    inpaint_grow: int = DEFAULT_INPAINT_GROW,
    style_ref: Optional[Path] = None,
    style_weight: float = DEFAULT_STYLE_WEIGHT,
    fast_8step: bool = False,
    vectorize_svg: bool = False,
    lora_name: Optional[str] = None,
    lora_strength: Optional[float] = None,
    no_lora: bool = False,
) -> Dict[str, Any]:
    """GPU 없이 실행 계획(워크플로우 JSON 포함)을 만든다. 문서·검증·`--plan`용.

    `inpaint-composite`는 `mask_path`가 없어도 placeholder(`mask.png`)로 계획을
    만들 수 있고, `style-lock`도 `style_ref` 없이 placeholder(`style_ref.png`)로
    계획한다. 실제 `run()`은 해당 파일 누락 시 GPU 기동 전에 거부한다.
    """
    if mode not in MODES:
        raise VisualHybridError(
            f"모드를 알 수 없다: {mode!r} (가능: {', '.join(MODES)})"
        )
    if preset is None:
        preset = default_preset_for_mode(mode)
    weight = _validate_style_weight(style_weight)
    grow = _validate_inpaint_grow(inpaint_grow)
    cfg = load_preset(preset)
    primary_lora, loras = _resolve_loras(
        mode,
        cfg,
        lora,
        fast_8step,
        preset=preset,
        lora_name=lora_name,
        lora_strength=lora_strength,
        no_lora=no_lora,
    )
    work_w, work_h = _resolve_work_size(
        source_size, target_width, width=width, height=height
    )
    style_ref_name = (
        STYLE_REF_REMOTE_NAME
        if (mode == "style-lock" or style_ref is not None)
        else None
    )
    mask_name = MASK_REMOTE_NAME if mode == "inpaint-composite" else None
    workflows = build_workflows(
        mode,
        preset,
        work_w=work_w,
        work_h=work_h,
        prompt=prompt,
        remote_input_name="hybrid_stage_input.png",
        control_type=control_type,
        seed=seed,
        denoise=denoise,
        target_width=target_width,
        lora=lora,
        mask_name=mask_name,
        inpaint_grow=grow,
        style_ref_name=style_ref_name,
        style_weight=weight,
        fast_8step=fast_8step,
        lora_name=lora_name,
        lora_strength=lora_strength,
        no_lora=no_lora,
    )
    effective_control_type = (
        "scribble" if mode in SCRIBBLE_MODES else control_type
    )
    return {
        "mode": mode,
        "preset": preset,
        "checkpoint": cfg["checkpoint"],
        "control_type": effective_control_type,
        "denoise": _effective_denoise(mode, cfg, denoise),
        "seed": int(seed),
        "lora": dict(primary_lora) if primary_lora else None,
        "lora_name": primary_lora["name"] if primary_lora else None,
        "lora_strength": (
            float(primary_lora["strength_model"]) if primary_lora else None
        ),
        "loras": [dict(item) for item in loras],
        "target_width": int(target_width),
        "work_size": [work_w, work_h],
        "passes": len(workflows),
        "workflows": workflows,
        "mask": mask_name,
        "inpaint_grow": int(grow) if mask_name else None,
        "style_ref": style_ref_name,
        "style_weight": weight if style_ref_name and mode != "upscale-fast" else None,
        "fast_8step": bool(fast_8step),
        "postprocess": {"vectorize_svg": bool(vectorize_svg)},
    }


def comfy_driver_code(
    workflows: Sequence[Mapping[str, Any]],
    remote_out_path: str,
    *,
    comfy_url: str = DEFAULT_COMFY_URL,
    poll_timeout: float = 300,
) -> str:
    """ComfyUI API를 도는 원격 파이썬 코드. 2패스 사이에 `POST /free`로 VRAM을 비운다.

    `pass1` 결과를 `input/hybrid_pass1_out.png`로 넘겨 광학 업스케일 패스가 같은
    구도를 이어받게 한다(8GB VRAM에서 SDXL+ControlNet을 내리고 업스케일만 돌린다).
    """
    return f"""
import json, shutil, time, urllib.error, urllib.request

COMFY = {comfy_url!r}
OUT = {remote_out_path!r}
ROOT = {DEFAULT_REMOTE_ROOT!r}
wfs = json.loads({json.dumps(list(workflows))!r})

def post(path, payload, timeout=30):
    req = urllib.request.Request(
        COMFY + path,
        data=json.dumps(payload).encode(),
        headers={{'Content-Type': 'application/json'}},
    )
    try:
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode('utf-8', 'replace')
        raise RuntimeError('HTTP %d %s: %s' % (exc.code, path, body[:2000]))

last_src = None
for idx, wf in enumerate(wfs):
    if idx > 0:
        # 이전 패스(SDXL + ControlNet) 가중치를 VRAM에서 내린다.
        post('/free', {{'unload_models': True, 'free_memory': True}}, timeout=15)
        if last_src:
            shutil.copy2(last_src, ROOT + '/input/hybrid_pass1_out.png')
    resp = post('/prompt', {{'prompt': wf}})
    pid = resp['prompt_id']
    started = time.time()
    done = False
    while time.time() - started < {int(poll_timeout)}:
        try:
            h = json.loads(
                urllib.request.urlopen(COMFY + '/history/' + pid, timeout=60).read()
            )
        except Exception:
            time.sleep(2.0)
            continue
        if pid in h:
            status = h[pid].get('status', {{}})
            if status.get('status_str') == 'error':
                raise RuntimeError('ComfyUI 실행 오류 pass %d: %s' % (idx, status))
            for _nid, nout in h[pid].get('outputs', {{}}).items():
                if nout.get('images'):
                    info = nout['images'][0]
                    sub = info.get('subfolder', '')
                    last_src = ROOT + '/output/' + (sub + '/' if sub else '') + info['filename']
                    print('PASS_%d_OK in %.1fs -> %s' % (idx + 1, time.time() - started, last_src))
                    done = True
                    break
            if done:
                break
        time.sleep(1.5)
    if not done:
        raise TimeoutError('ComfyUI 패스 %d 시간 초과' % (idx + 1))

shutil.copy2(last_src, OUT)
print('REMOTE_OUT=' + OUT)
""".strip()


def start_comfy(
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    timeout: float = 180,
) -> str:
    """`ondemand.sh start`로 ComfyUI를 깨운다(콜드스타트 ~6s)."""
    paths = paths or VisualPaths()
    code = (
        "import subprocess, sys\n"
        f"r = subprocess.run([{paths.ondemand!r}, 'start'])\n"
        "print('COMFY_START_RC=%d' % r.returncode)\n"
        "sys.exit(r.returncode)\n"
    )
    out = _ssh_python(
        code, paths=paths, runner=runner, timeout=timeout, what="ComfyUI 기동"
    )
    if "COMFY_START_RC=0" not in out:
        raise VisualHybridError(f"ComfyUI 기동을 확인할 수 없다: {out[:300]}")
    return out


def stop_comfy(
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    timeout: float = 120,
) -> str:
    """`ondemand.sh stop` + VRAM 복귀 확인. **`finally`에서 반드시 호출한다.**"""
    paths = paths or VisualPaths()
    code = (
        "import subprocess\n"
        f"subprocess.run([{paths.ondemand!r}, 'stop'], check=False)\n"
        "try:\n"
        "    vram = subprocess.check_output([\n"
        "        'nvidia-smi', '--query-gpu=memory.used',\n"
        "        '--format=csv,noheader'], text=True).strip()\n"
        "except Exception as exc:\n"
        "    vram = 'unknown:' + str(exc)\n"
        "print('VRAM_AFTER_STOP=' + vram)\n"
    )
    return _ssh_python(
        code, paths=paths, runner=runner, timeout=timeout, what="ComfyUI 종료"
    ).strip()


def run_comfy(
    workflows: Sequence[Mapping[str, Any]],
    remote_out_path: str,
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    timeout: float = 900,
) -> str:
    """ComfyUI 드라이버를 원격에서 실행하고 `PASS_n_OK` 진행을 확인한다."""
    paths = paths or VisualPaths()
    code = comfy_driver_code(workflows, remote_out_path, comfy_url=paths.comfy_url)
    out = _ssh_python(
        code, paths=paths, runner=runner, timeout=timeout, what="ComfyUI 실행"
    )
    if f"REMOTE_OUT={remote_out_path}" not in out:
        raise VisualHybridError(f"ComfyUI 산출물 경로를 확인할 수 없다: {out[-400:]}")
    return out


# ------------------------------------------------------------------ Stage 3 후처리


def _assets_script(name: str, assets_dir: Path) -> Optional[Path]:
    candidate = Path(assets_dir) / "scripts" / name
    return candidate if candidate.is_file() else None


def _run_cli(
    argv: Sequence[str],
    *,
    runner: Runner,
    what: str,
    timeout: float = 300,
    log: Any = None,
) -> Any:
    try:
        result = runner(argv, timeout=timeout, check=False, log=log)
    except FileNotFoundError as exc:
        raise VisualHybridError(
            f"{what} 실행 실패 — CLI가 없다({argv[0]}): {exc}"
        ) from exc
    if not _ok(result):
        raise VisualHybridError(
            f"{what} 실패 (종료 코드 {getattr(result, 'returncode', '?')}): "
            f"{_stderr(result).strip()[:400]}"
        )
    return result


def grade_asset(
    raw_png: Path,
    out_path: Path,
    preset: str,
    *,
    mode: Optional[str] = None,
    target_width: int = 0,
    seed: int = DEFAULT_SEED,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    log: Any = None,
    gate: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Stage 3 후처리.

    사진·3D·스토리북 프리셋은 `photocraft-cli` 색보정 → paper_grain → 크기 정렬 →
    판별 → 픽셀 게이트 순으로 돈다. `monoline-illustration`·`doodle-illustration`
    프리셋 또는 `scribble-monoline`·`scribble-doodle` 모드는 사진형 웜 그레이딩·
    종이 그레인을 건너뛰고 순백(`#FFFFFF`) 배경 대비 클린업만 적용한다.
    `watercolor-botanical`·`clean3d-icon` 프리셋은 순백(`#FFFFFF`) 플랫 배경과
    옅은 수채·파스텔 톤을 훼손하지 않도록 색보정·종이 그레인·대비 크러시를 모두
    건너뛰고 원본 색을 보존한다.
    """
    paths = paths or VisualPaths()
    runner = _runner(runner)
    cfg = load_preset(preset)
    raw_png = Path(raw_png)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    monoline_clean = _is_monoline_clean(mode, preset)
    flat_white_clean = (not monoline_clean) and _is_flat_white_clean(preset)
    skip_photo_grading = monoline_clean or flat_white_clean
    grading: Dict[str, Any] = {
        "preset": preset,
        "mode": mode,
        "monoline_clean": monoline_clean,
        "flat_white_clean": flat_white_clean,
        "photo_grading": not skip_photo_grading,
        "paper_grain": not skip_photo_grading,
        "background": "#FFFFFF" if skip_photo_grading else None,
    }

    with tempfile.TemporaryDirectory(prefix="visual-hybrid-") as td:
        td_p = Path(td)
        if monoline_clean:
            # 사진 색보정·종이 그레인 호출 없이 살균 순백 배경만 남긴다.
            grading["cleanup"] = _clean_monoline_white(
                raw_png, out_path, target_width=target_width
            )
        elif flat_white_clean:
            # 순백 플랫 배경 + 옅은 수채·파스텔 톤 보존(색보정·그레인·대비 크러시 생략).
            grading["cleanup"] = _preserve_flat_white(
                raw_png, out_path, target_width=target_width
            )
        else:
            graded = td_p / "graded.png"
            _run_cli(
                [
                    paths.photocraft,
                    "run",
                    str(raw_png),
                    "--cmd",
                    "image.adjustments.colorBalance",
                    "--params",
                    json.dumps(cfg["color_balance"]),
                    "--cmd",
                    "image.adjustments.hueSaturation",
                    "--params",
                    json.dumps(cfg["hue_sat"]),
                    "--cmd",
                    "image.adjustments.brightnessContrast",
                    "--params",
                    json.dumps(cfg["bright_contrast"]),
                    "--out",
                    str(graded),
                ],
                runner=runner,
                what="photocraft 색보정",
                log=log,
            )
            if not graded.is_file():
                raise VisualHybridError(f"photocraft 색보정 산출물이 없다: {graded}")

            grained = td_p / "grained.png"
            script = _assets_script("image_postprocess.py", paths.assets_dir)
            if script is None:
                raise VisualHybridError(
                    "image_postprocess.py를 찾지 못했다 — SONAGI_ASSETS_DIR를 확인하라"
                )
            _run_cli(
                [
                    sys.executable,
                    str(script),
                    str(graded),
                    "--out",
                    str(grained),
                    "--op",
                    "grain",
                    "--strength",
                    str(cfg["grain"]),
                    "--seed",
                    str(int(seed)),
                ],
                runner=runner,
                what="paper_grain",
                log=log,
            )
            if not grained.is_file():
                raise VisualHybridError(f"paper_grain 산출물이 없다: {grained}")

            final_source = grained
            if target_width and target_width > 0:
                stats = mockups.pixel_stats(grained)
                if stats["width"] != target_width:
                    target_h = _even(
                        round(stats["height"] * target_width / stats["width"])
                    )
                    resized = td_p / "final.png"
                    _run_cli(
                        [
                            paths.photocraft,
                            "run",
                            str(grained),
                            "--cmd",
                            "image.crop",
                            "--params",
                            json.dumps(
                                {
                                    "x": 0,
                                    "y": 0,
                                    "width": stats["width"],
                                    "height": stats["height"],
                                    "targetWidth": int(target_width),
                                    "targetHeight": target_h,
                                    "resample": "lanczos",
                                }
                            ),
                            "--out",
                            str(resized),
                        ],
                        runner=runner,
                        what="photocraft 리샘플",
                        log=log,
                    )
                    if not resized.is_file():
                        raise VisualHybridError(
                            f"photocraft 리샘플 산출물이 없다: {resized}"
                        )
                    final_source = resized

            out_path.write_bytes(final_source.read_bytes())

    stats = mockups.pixel_stats(out_path)
    if target_width and stats["width"] != int(target_width):
        # 리샘플이 조용히 목표 폭을 못 맞추면 통과시키지 않는다(납품 규격).
        raise VisualHybridError(
            f"목표 폭 {target_width}px을 맞추지 못했다(실제 {stats['width']}px)"
        )
    resolved_gate: Dict[str, Any] = dict(DEFAULT_GATE)
    if monoline_clean:
        resolved_gate.update(MONOLINE_GATE_OVERRIDES)
    elif flat_white_clean:
        resolved_gate.update(FLAT_WHITE_GATE_OVERRIDES)
    resolved_gate["width"] = stats["width"]
    resolved_gate["height"] = stats["height"]
    if gate:
        resolved_gate.update(gate)
        resolved_gate["width"] = stats["width"]
        resolved_gate["height"] = stats["height"]
    verdict = mockups.verify_png(out_path, resolved_gate)
    if not verdict["ok"]:
        failed = [c["name"] for c in verdict["checks"] if not c["ok"]]
        raise VisualHybridError(f"최종 에셋 픽셀 게이트 실패: {failed}")

    return {
        "path": out_path,
        "stats": stats,
        "gate": resolved_gate,
        "checks": verdict["checks"],
        "grading": grading,
        "artwork": classify_artwork(out_path, paths=paths, runner=runner, log=log),
    }


def _is_monoline_clean(mode: Optional[str], preset: str) -> bool:
    """사진형 색보정·종이 그레인을 건너뛰는 순백 선화(모노라인·두들) 경로인가."""
    return (
        mode in PURE_WHITE_LINEART_MODES
        or preset in PURE_WHITE_LINEART_PRESETS
    )


def _is_flat_white_clean(preset: str) -> bool:
    """순백(#FFFFFF) 플랫 배경 위 컬러 에셋(수채화·클린3D) 보존 경로인가."""
    return preset in PURE_WHITE_FLAT_PRESETS


def _preserve_flat_white(
    raw_png: Path,
    out_path: Path,
    *,
    target_width: int = 0,
) -> Dict[str, Any]:
    """순백(#FFFFFF) 플랫 배경 컬러 에셋 보존 — 색보정·그레인·대비 스트레치 없음.

    보태니컬 수채화(`watercolor-botanical`)와 소프트 파스텔 3D(`clean3d-icon`)는
    옅은 워시·파스텔 하이라이트 명도가 높아 모노라인 대비 클린업(`white_point=215`)을
    쓰면 하이라이트가 날아간다. 투명 채널이 있으면 순백 위에 합성하고, 목표 폭이
    다를 때만 LANCZOS로 리샘플한다.
    """
    from PIL import Image

    raw_png = Path(raw_png)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(raw_png) as source:
        if source.mode in ("RGBA", "LA") or (
            source.mode == "P" and "transparency" in source.info
        ):
            rgba = source.convert("RGBA")
            canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            canvas.alpha_composite(rgba)
            rgb = canvas.convert("RGB")
        else:
            rgb = source.convert("RGB")
    width, height = rgb.size
    resized = False
    if target_width and target_width > 0 and width != int(target_width):
        target_w = int(target_width)
        target_h = _even(round(height * target_w / width))
        rgb = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
        width, height = rgb.size
        resized = True
    rgb.save(out_path)
    return {
        "cleanup": "flat_white_preserve",
        "background": "#FFFFFF",
        "resized": resized,
        "width": width,
        "height": height,
    }


def _clean_monoline_white(
    raw_png: Path,
    out_path: Path,
    *,
    target_width: int = 0,
    white_point: int = MONOLINE_WHITE_POINT,
    black_point: int = MONOLINE_BLACK_POINT,
) -> Dict[str, Any]:
    """순백(#FFFFFF) 배경 대비 클린업 — Pillow만 쓴다(외부 CLI 없음).

    종이 그레인·웜 틴트로 오염된 배경(명도 >= white_point)을 순백으로 스냅하고,
    선화 픽셀은 black_point..white_point 구간을 선형으로 스트레치해 칼같이
    떨어뜨린다. 목표 폭이 주어지면 LANCZOS로 먼저 리샘플한다.
    """
    from PIL import Image

    raw_png = Path(raw_png)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not 0 <= black_point < white_point <= 255:
        raise VisualHybridError(
            "모노라인 클린업 임계값이 잘못됐다: "
            f"black={black_point} white={white_point}"
        )
    with Image.open(raw_png) as source:
        rgb = source.convert("RGB")
    width, height = rgb.size
    resized = False
    if target_width and target_width > 0 and width != int(target_width):
        target_w = int(target_width)
        target_h = _even(round(height * target_w / width))
        rgb = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
        width, height = rgb.size
        resized = True

    white_mask = rgb.convert("L").point(
        lambda value: 255 if value >= white_point else 0
    )
    span = white_point - black_point
    lut = [
        0
        if value <= black_point
        else 255
        if value >= white_point
        else int(round((value - black_point) * 255 / span))
        for value in range(256)
    ]
    leveled = rgb.point(lut * 3)
    pure_white = Image.new("RGB", rgb.size, (255, 255, 255))
    cleaned = Image.composite(pure_white, leveled, white_mask)
    cleaned.save(out_path)
    return {
        "cleanup": "white_background_contrast",
        "background": "#FFFFFF",
        "white_point": int(white_point),
        "black_point": int(black_point),
        "resized": resized,
        "width": width,
        "height": height,
    }


def _even(value: int) -> int:
    return value if value % 2 == 0 else value + 1


def classify_artwork(
    png: Path,
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    log: Any = None,
) -> Dict[str, Any]:
    """`artwork_classifier.py`(sonagi-assets)로 선화/사진 판별 결과를 남긴다.

    분류기는 1차 가드다 — 실패해도 에셋을 버리지 않고 `artwork_type: "unknown"`을
    기록한다(라우팅 판단은 호출부 몫).
    """
    paths = paths or VisualPaths()
    script = _assets_script("artwork_classifier.py", paths.assets_dir)
    if script is None:
        return {"artwork_type": "unknown", "note": "classifier_missing"}
    result = _run_cli(
        [sys.executable, str(script), str(png), "--json"],
        runner=_runner(runner),
        what="artwork_classifier",
        log=log,
    )
    text = _stdout(result).strip()
    try:
        payload = json.loads(text[text.find("{") : text.rfind("}") + 1])
    except (json.JSONDecodeError, ValueError):
        return {"artwork_type": "unknown", "note": "classifier_output_unparsed"}
    rows = payload if isinstance(payload, list) else [payload]
    if not rows:
        return {"artwork_type": "unknown", "note": "classifier_empty"}
    return dict(rows[0])


def build_manifest(
    *,
    preset: str,
    mode: str,
    control_type: str,
    denoise: float,
    seed: int,
    lora: Optional[Mapping[str, Any]],
    target_width: int,
    draft: Mapping[str, Any],
    artwork: Mapping[str, Any],
    output: Path,
    source: Optional[Path] = None,
    style_ref: Optional[Path] = None,
    style_weight: Optional[float] = None,
    mask: Optional[Path] = None,
    inpaint_grow: Optional[int] = None,
    loras: Optional[Sequence[Mapping[str, Any]]] = None,
    fast_8step: bool = False,
    postprocess: Optional[Mapping[str, Any]] = None,
    grading: Optional[Mapping[str, Any]] = None,
    work_size: Optional[Sequence[int]] = None,
) -> Dict[str, Any]:
    """출처를 남긴다. `origin="generated"` + AI 고지는 필수다."""
    cfg = load_preset(preset)
    manifest: Dict[str, Any] = {
        "schema": 1,
        "origin": "generated",
        "preset": preset,
        "mode": mode,
        "checkpoint": cfg["checkpoint"],
        "controlnet": DEFAULT_CONTROLNET,
        "control_type": control_type,
        "denoise": float(denoise),
        "seed": int(seed),
        "lora": dict(lora) if lora else None,
        "lora_name": str(lora["name"]) if lora else None,
        "lora_strength": float(lora["strength_model"]) if lora else None,
        "loras": [dict(item) for item in loras] if loras else [],
        "target_width": int(target_width),
        "draft": dict(draft),
        "artwork_classifier": dict(artwork),
        "ai_disclosure": AI_DISCLOSURE,
        "output": str(output),
        "output_sha256": artifacts.sha256_file(output),
        "style_ref": str(style_ref) if style_ref else None,
        "style_weight": float(style_weight) if style_ref and style_weight else None,
        "mask": str(mask) if mask else None,
        "inpaint_grow": int(inpaint_grow) if inpaint_grow is not None else None,
        "fast_8step": bool(fast_8step),
        "grain": float(cfg.get("grain", 0.0)),
        "grading": dict(grading) if grading else None,
        "postprocess": dict(postprocess) if postprocess else {"vectorize_svg": False},
    }
    if work_size is not None:
        manifest["work_size"] = [int(work_size[0]), int(work_size[1])]
    if source is not None:
        manifest["source"] = str(source)
    return manifest


# ------------------------------------------------------------------ 2.5단계 실행


def run(
    *,
    mode: str = "refine-tile",
    preset: Optional[str] = None,
    input_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
    prompt: str = "",
    control_type: str = "depth",
    target_width: int = 1920,
    width: Optional[int] = None,
    height: Optional[int] = None,
    denoise: Optional[float] = None,
    seed: int = DEFAULT_SEED,
    draft_source: str = "local",
    lora: Optional[Mapping[str, Any]] = None,
    mask_path: Optional[Path] = None,
    inpaint_grow: int = DEFAULT_INPAINT_GROW,
    style_ref: Optional[Path] = None,
    style_weight: float = DEFAULT_STYLE_WEIGHT,
    fast_8step: bool = False,
    vectorize_svg: bool = False,
    lora_name: Optional[str] = None,
    lora_strength: Optional[float] = None,
    no_lora: bool = False,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    fetcher: Optional[Callable[..., bytes]] = None,
    log: Any = None,
) -> Dict[str, Any]:
    """Stage 1(선택) → Stage 2(ComfyUI) → Stage 3(후처리)를 한 번에 돈다.

    `finally`에서 항상 `ondemand.sh stop`을 호출한다. GPU가 바쁘면 시작 전에
    `GpuBusyError`로 멈추고 아무 것도 건드리지 않는다. 모드별 필수 파일 누락
    (`inpaint-composite`의 mask, `style-lock`의 style_ref)과 범위 이탈은
    **GPU 가드·ComfyUI 기동 전에** `VisualHybridError`로 거부한다.
    """
    paths = paths or VisualPaths()
    runner = _runner(runner)
    if mode not in MODES:
        raise VisualHybridError(
            f"모드를 알 수 없다: {mode!r} (가능: {', '.join(MODES)})"
        )
    if preset is None:
        preset = default_preset_for_mode(mode)
    if not input_path or not output_path:
        raise VisualHybridError("input_path와 output_path가 필요하다")
    input_path = Path(input_path)
    output_path = Path(output_path)
    if not input_path.is_file():
        raise VisualHybridError(f"입력 이미지가 없다: {input_path}")

    # Fail-closed 가드 — GPU를 건드리기 전에 검증한다.
    _validate_style_weight(style_weight)
    _validate_inpaint_grow(inpaint_grow)
    _validate_lora(lora)
    if width is not None or height is not None:
        _resolve_work_size((1024, 1024), target_width, width=width, height=height)
    cfg = load_preset(preset)
    _resolve_loras(
        mode,
        cfg,
        lora,
        fast_8step,
        preset=preset,
        lora_name=lora_name,
        lora_strength=lora_strength,
        no_lora=no_lora,
    )
    if mode == "inpaint-composite":
        if mask_path is None:
            raise VisualHybridError(
                "--mode inpaint-composite에는 --mask가 필요하다(흰색=인페인트 영역)"
            )
        mask_path = Path(mask_path)
        if not mask_path.is_file():
            raise VisualHybridError(f"마스크 이미지가 없다: {mask_path}")
    elif mask_path is not None:
        mask_path = Path(mask_path)
        if not mask_path.is_file():
            raise VisualHybridError(f"마스크 이미지가 없다: {mask_path}")
    if mode == "style-lock":
        if style_ref is None:
            raise VisualHybridError("--mode style-lock에는 --style-ref가 필요하다")
        style_ref = Path(style_ref)
        if not style_ref.is_file():
            raise VisualHybridError(f"스타일 레퍼런스 이미지가 없다: {style_ref}")
    elif style_ref is not None:
        style_ref = Path(style_ref)
        if not style_ref.is_file():
            raise VisualHybridError(f"스타일 레퍼런스 이미지가 없다: {style_ref}")

    # 공유 GPU 가드 — 시작 전에 확인한다(남의 작업을 죽이지 않는다).
    check_gpu_idle(paths=paths, runner=runner)

    work_dir = Path(tempfile.mkdtemp(prefix="visual-hybrid-run-"))
    draft = DraftResult(used=False, reason="local_only")
    try:
        # Stage 1 — 클라우드 초안은 실패해도 로컬 입력으로 계속 간다(재시도 없음).
        stage_source = input_path
        if draft_source == "cloud":
            draft = fetch_cloud_draft(
                prompt, work_dir / "cloud-draft.png", fetcher=fetcher
            )
            if draft.used and draft.path is not None:
                stage_source = draft.path

        work = _prepare_input(
            stage_source,
            mode,
            target_width,
            work_dir=work_dir,
            width=width,
            height=height,
        )
        mask_prepared: Optional[Path] = None
        if mode == "inpaint-composite" and mask_path is not None:
            mask_prepared = _prepare_mask(
                mask_path, work["width"], work["height"], work_dir=work_dir
            )
        draft_info = draft.to_dict()

        remote_in_name = "hybrid_stage_input.png"
        remote_out = f"/tmp/hybrid_stage_out_{seed}.png"
        plan = build_plan(
            mode,
            preset,
            prompt=prompt,
            control_type=control_type,
            seed=seed,
            denoise=denoise,
            target_width=target_width,
            source_size=(work["width"], work["height"]),
            width=width,
            height=height,
            lora=lora,
            mask_path=mask_path,
            inpaint_grow=inpaint_grow,
            style_ref=style_ref,
            style_weight=style_weight,
            fast_8step=fast_8step,
            vectorize_svg=vectorize_svg,
            lora_name=lora_name,
            lora_strength=lora_strength,
            no_lora=no_lora,
        )

        try:
            start_comfy(paths=paths, runner=runner)
            push_file(
                work["path"],
                paths.remote_input(remote_in_name),
                paths=paths,
                runner=runner,
            )
            if mask_prepared is not None:
                push_file(
                    mask_prepared,
                    paths.remote_input(MASK_REMOTE_NAME),
                    paths=paths,
                    runner=runner,
                )
            if style_ref is not None and mode != "upscale-fast":
                push_file(
                    style_ref,
                    paths.remote_input(STYLE_REF_REMOTE_NAME),
                    paths=paths,
                    runner=runner,
                )
            run_comfy(plan["workflows"], remote_out, paths=paths, runner=runner)
            raw_comfy = pull_file(
                remote_out, work_dir / "comfy_out.png", paths=paths, runner=runner
            )
            graded = grade_asset(
                raw_comfy,
                output_path,
                preset,
                mode=mode,
                target_width=target_width,
                seed=seed,
                paths=paths,
                runner=runner,
                log=log,
            )
            postprocess: Dict[str, Any] = {"vectorize_svg": bool(vectorize_svg)}
            if vectorize_svg:
                postprocess.update(
                    vectorize_to_svg(output_path, runner=runner, log=log)
                )
                if postprocess.get("svg"):
                    graded["svg_path"] = postprocess["svg"]
        finally:
            # 어떤 경로로 끝나든 GPU를 내린다 — shared GPU 규약.
            stop_comfy(paths=paths, runner=runner)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    manifest = build_manifest(
        preset=preset,
        mode=mode,
        control_type=plan["control_type"],
        denoise=plan["denoise"],
        seed=seed,
        lora=plan["lora"],
        target_width=target_width,
        draft=draft_info,
        artwork=graded["artwork"],
        output=output_path,
        source=input_path,
        style_ref=style_ref if mode != "upscale-fast" else None,
        style_weight=plan.get("style_weight"),
        mask=mask_path if mode == "inpaint-composite" else None,
        inpaint_grow=plan.get("inpaint_grow"),
        loras=plan.get("loras"),
        fast_8step=fast_8step,
        postprocess=postprocess,
        grading=graded.get("grading"),
        work_size=plan.get("work_size"),
    )
    manifest_path = output_path.with_name("manifest.json")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    manifest["manifest"] = str(manifest_path)
    graded["manifest"] = manifest
    graded["plan"] = plan
    return graded


def _binarize_for_potrace(
    png_path: Path, out_bmp: Path, *, threshold: int = POTRACE_THRESHOLD
) -> Path:
    """potrace 입력용 흑백 `.bmp` 이진화(PIL). 검은 선화=전경, 흰 배경=후경."""
    from PIL import Image

    with Image.open(png_path) as image:
        if image.mode in ("RGBA", "LA") or (
            image.mode == "P" and "transparency" in image.info
        ):
            rgba = image.convert("RGBA")
            canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            canvas.alpha_composite(rgba)
            gray = canvas.convert("L")
        else:
            gray = image.convert("L")
    binary = gray.point(lambda value: 0 if value < threshold else 255).convert(
        "1", dither=Image.Dither.NONE
    )
    binary.save(out_bmp)
    return out_bmp


def _remove_file(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _validate_svg_output(svg_path: Path) -> Tuple[bool, str]:
    """생성된 SVG가 실제 벡터 도형을 담고 있는지 검증한다.

    `<image>`만 있는 래퍼(비트맵 임베드)나 도형이 없는 빈 SVG는 거부한다.
    반환값은 `(ok, reason)` — 실패 사유는 `image_only_wrapper`,
    `no_vector_paths`, `unreadable` 중 하나다.
    """
    try:
        text = svg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False, "unreadable"
    lowered = text.lower()
    prefix = r"<\s*(?:[a-z0-9_.-]+:)?"
    has_shape = any(
        re.search(prefix + tag + r"\b", lowered) for tag in VECTOR_SHAPE_TAGS
    )
    has_image = re.search(prefix + r"image\b", lowered) is not None
    if has_shape:
        return True, ""
    if has_image:
        return False, "image_only_wrapper"
    return False, "no_vector_paths"


def _inkscape_trace_action(
    executable: str,
    *,
    runner: Runner,
    log: Any = None,
) -> Optional[str]:
    """Inkscape CLI가 비트맵→패스 추적 액션을 지원하는지 조회한다.

    Inkscape 1.1 등 구버전 CLI는 `tracebitmap` 액션이 없어 PNG를 열어
    `<image>`로 감싼 SVG만 내보낸다. 액션이 없으면 None을 돌려주고 호출측이
    GUI/GTK를 띄우지 않고 깨끗하게 실패 처리한다.
    """
    try:
        result = runner([executable, "--action-list"], timeout=30, check=False, log=log)
    except Exception:  # noqa: BLE001 - 조회 실패는 미지원으로 처리
        return None
    if not _ok(result):
        return None
    names: List[str] = []
    for line in _stdout(result).splitlines():
        if ":" not in line:
            continue
        name = line.split(":", 1)[0].strip()
        if name:
            names.append(name)
    for candidate in INKSCAPE_TRACE_ACTIONS:
        if candidate in names:
            return candidate
    for name in names:
        if "trace" in name and "bitmap" in name:
            return name
    return None


def vectorize_to_svg(
    png_path: Path,
    *,
    out_path: Optional[Path] = None,
    runner: Optional[Runner] = None,
    log: Any = None,
) -> Dict[str, Any]:
    """PNG를 SVG로 벡터화한다 — `vtracer` → `potrace` → `inkscape` 자동 폴백.

    사용 가능한 첫 백엔드를 쓰고, 생성된 `.svg`가 실제 벡터 도형(`<path>`
    등)을 포함하고 `<image>` 전용 래퍼가 아닌지 검증한 뒤 결과를
    manifest.postprocess에 남긴다. 검증 실패한 `.svg`는 삭제하고 다음
    백엔드로 넘어간다. 모두 없거나 실패하면 예외 대신 `generated=False`와
    사유를 기록한다.
    """
    png_path = Path(png_path)
    svg_path = Path(out_path) if out_path else png_path.with_suffix(".svg")
    if svg_path.parent and not svg_path.parent.exists():
        svg_path.parent.mkdir(parents=True, exist_ok=True)
    runner = _runner(runner)
    info: Dict[str, Any] = {
        "enabled": True,
        "backend": "none",
        "tool": "none",
        "generated": False,
        "svg": None,
        "attempts": [],
    }
    for backend in VECTORIZE_BACKENDS:
        executable = shutil.which(backend)
        if not executable:
            info["attempts"].append({"backend": backend, "status": "not_found"})
            continue
        _remove_file(svg_path)
        attempt: Dict[str, Any] = {
            "backend": backend,
            "status": "ok",
            "executable": executable,
        }
        try:
            if backend == "vtracer":
                _run_cli(
                    [
                        executable,
                        "--input",
                        str(png_path),
                        "--output",
                        str(svg_path),
                    ],
                    runner=runner,
                    what="vtracer SVG 벡터화",
                    log=log,
                )
            elif backend == "potrace":
                with tempfile.TemporaryDirectory(prefix="vectorize-potrace-") as td:
                    bmp_path = _binarize_for_potrace(
                        png_path, Path(td) / "potrace_input.bmp"
                    )
                    _run_cli(
                        [
                            executable,
                            "-s",
                            "-o",
                            str(svg_path),
                            str(bmp_path),
                        ],
                        runner=runner,
                        what="potrace SVG 벡터화",
                        log=log,
                    )
            else:  # inkscape
                action = _inkscape_trace_action(executable, runner=runner, log=log)
                if not action:
                    attempt["status"] = "unsupported"
                    attempt["error"] = (
                        "inkscape CLI에 비트맵→패스 추적 액션이 없다 "
                        "(--action-list에 trace-bitmap/object-trace 없음). "
                        "vtracer 또는 potrace를 설치하라."
                    )
                    info["attempts"].append(attempt)
                    continue
                actions = (
                    f"select-all;{action};export-type:svg;export-plain-svg;"
                    f"export-filename:{svg_path};export-do"
                )
                inkscape_argv = [
                    executable,
                    str(png_path),
                    "--actions",
                    actions,
                ]
                if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                    xvfb_run = shutil.which("xvfb-run")
                    if not xvfb_run:
                        attempt["status"] = "unsupported"
                        attempt["error"] = (
                            "headless 환경에 xvfb-run이 없어 inkscape "
                            "추적을 실행할 수 없다"
                        )
                        info["attempts"].append(attempt)
                        continue
                    inkscape_argv = [xvfb_run, "-a", *inkscape_argv]
                _run_cli(
                    inkscape_argv,
                    runner=runner,
                    what="inkscape SVG 벡터화",
                    log=log,
                )
        except Exception as exc:  # noqa: BLE001 - 다음 백엔드로 폴백한다
            attempt["status"] = "failed"
            attempt["error"] = str(exc)[:300]
            _remove_file(svg_path)
            info["attempts"].append(attempt)
            continue
        if not svg_path.is_file():
            attempt["status"] = "no_output"
            info["attempts"].append(attempt)
            continue
        valid, invalid_reason = _validate_svg_output(svg_path)
        if not valid:
            attempt["status"] = "invalid_svg"
            attempt["reason"] = invalid_reason
            attempt["error"] = (
                f"벡터 도형이 없는 SVG다({invalid_reason}) — "
                "<image> 래퍼/빈 SVG는 거부하고 파일을 삭제한다"
            )
            _remove_file(svg_path)
            info["attempts"].append(attempt)
            continue
        info["attempts"].append(attempt)
        info["backend"] = backend
        info["tool"] = backend
        info["generated"] = True
        info["svg"] = str(svg_path)
        return info
    statuses = {item["status"] for item in info["attempts"]}
    if statuses == {"not_found"}:
        info["reason"] = "no_vectorizer_found"
    elif statuses and statuses <= {"not_found", "unsupported"}:
        info["reason"] = "no_tracing_backend"
    else:
        info["reason"] = "vectorizer_failed"
    return info


def _prepare_mask(
    mask_path: Path,
    width: int,
    height: int,
    *,
    work_dir: Optional[Path] = None,
) -> Path:
    """마스크를 작업 해상도에 맞춘다(흰색=255→채널 red 마스크 1.0=인페인트 영역)."""
    from PIL import Image

    root = work_dir or Path(tempfile.mkdtemp(prefix="visual-mask-"))
    target = root / "prep_mask.png"
    with Image.open(mask_path) as image:
        image.convert("L").resize((width, height), Image.Resampling.LANCZOS).save(
            target
        )
    return target


def _prepare_input(
    source: Path,
    mode: str,
    target_width: int,
    *,
    work_dir: Optional[Path] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> Dict[str, Any]:
    """Stage 2 입력을 8GB 예산(≤1280px 폭, 64 배수 또는 명시 버킷)으로 맞춘다."""
    stats = mockups.pixel_stats(source)
    src_w, src_h = stats["width"], stats["height"]
    if mode in (
        "refine-tile",
        "guided-generate",
        "inpaint-composite",
        "style-lock",
        "scribble-monoline",
        "scribble-doodle",
    ):
        work_w, work_h = _resolve_work_size(
            (src_w, src_h), target_width, width=width, height=height
        )
    else:
        work_w, work_h = src_w, src_h
    if (work_w, work_h) == (src_w, src_h):
        return {"path": source, "width": work_w, "height": work_h}
    # Pillow는 이미 mockups가 쓰는 의존성이다(별도 바이너리 없음).
    from PIL import Image

    root = work_dir or Path(tempfile.mkdtemp(prefix="visual-prep-"))
    target = root / "prep_in.png"
    with Image.open(source) as image:
        image.convert("RGB").resize((work_w, work_h), Image.Resampling.LANCZOS).save(
            target
        )
    return {"path": target, "width": work_w, "height": work_h}
