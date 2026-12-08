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
                + ControlNet Union(tile/depth/canny/lineart) [+ 장르 LoRA]
                + OmniSR_X2 또는 4x_NMKD 업스케일 → /free → ondemand.sh stop
      │
Stage 3 (후처리) photocraft-cli 색보정 + paper_grain + artwork_classifier
                + mockups.verify_png + manifest.json(출처·프리셋·시드·AI 고지)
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
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import shlex
import shutil
import socket
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from graphs.adapters import mockups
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

#: ControlNet Union에서 depth/canny/lineart를 실제로 태우는 union type.
UNION_CONTROL_TYPES: Dict[str, str] = {
    "depth": "depth",
    "canny": "canny/lineart/anime_lineart/mlsd",
    "lineart": "canny/lineart/anime_lineart/mlsd",
    "tile": "tile",
}

MODES = ("refine-tile", "upscale-fast", "guided-generate")
CONTROL_TYPES = tuple(UNION_CONTROL_TYPES)

#: 8GB VRAM(WSL2 7.8GB RAM) 예산. 실측: 1280px 폭까지 스왑 스래싱 없음.
MAX_DIFFUSION_WIDTH = 1280
MIN_DIFFUSION_WIDTH = 1024
GRID_ALIGN = 64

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
}

#: AI 시연물 고지 문구. `manifest.ai_disclosure`에 그대로 남긴다.
AI_DISCLOSURE = (
    "이미지의 배경·공간·제품 컷은 온디맨드 ComfyUI(SDXL)로 생성한 시연용 "
    "합성 이미지이며 실제 촬영본이 아니다."
)


class VisualHybridError(RuntimeError):
    """러너가 끝까지 가지 못했을 때(SSH·ComfyUI·후처리·게이트)."""


class GpuBusyError(VisualHybridError):
    """공유 GPU에 외부 연산 프로세스가 있어 시작하지 않는다(가드)."""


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


def _remote_argv(paths: VisualPaths, *, inline_code: Optional[str] = None) -> List[str]:
    """로컬 → `ssh <host> wsl -d <distro> -- python3 ...` argv.

    ssh는 argv를 공백으로 이어 원격 셸에 넘기므로, 원격 명령 전체를 **하나의
    셸 인용 문자열**로 만든다(`shlex.quote`). `inline_code`가 있으면 base64로
    감싸 `-c`로 넘기고(바이트 페이로드는 stdin), 없으면 코드가 stdin으로 간다.
    """
    if inline_code is None:
        remote = f"wsl -d {paths.distro} -- python3 -u -"
    else:
        bootstrap = (
            "exec(__import__('base64').b64decode("
            f"{base64.b64encode(inline_code.encode('utf-8')).decode('ascii')!r}"
            ").decode('utf-8'))"
        )
        remote = f"wsl -d {paths.distro} -- python3 -u -c {shlex.quote(bootstrap)}"
    return ["ssh", "-o", "ConnectTimeout=10", paths.ssh_host, remote]


def _ssh_python(
    code: str,
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    payload: Optional[str] = None,
    timeout: float = 120,
    what: str = "원격 파이썬",
) -> str:
    """원격(WSL) 파이썬을 한 번 실행하고 stdout을 돌려준다. 실패는 예외.

    `payload`가 있으면 코드를 base64 `-c`로 넘기고 stdin은 페이로드가 쓴다
    (base64 이미지 업로드). 없으면 코드를 stdin으로 보낸다.
    """
    paths = paths or VisualPaths()
    if payload is None:
        argv = _remote_argv(paths)
        stdin_text: Optional[str] = code
    else:
        argv = _remote_argv(paths, inline_code=code)
        stdin_text = payload
    result = _runner(runner)(
        argv,
        stdin_text=stdin_text,
        timeout=timeout,
        check=False,
    )
    if not _ok(result):
        raise VisualHybridError(
            f"{what} 실패 (종료 코드 {getattr(result, 'returncode', '?')}): "
            f"{_stderr(result).strip()[:400]}"
        )
    return _stdout(result)


def check_gpu_idle(
    *, paths: Optional[VisualPaths] = None, runner: Optional[Runner] = None
) -> Dict[str, Any]:
    """공유 GPU(`mindulle-gp66`)에 외부 연산 프로세스가 있는지 확인한다.

    있으면 `GpuBusyError`로 **시작 전에** 멈춘다. 조용히 남의 작업을 죽이지 않는다.
    """
    code = (
        "import subprocess, json\n"
        "raw = subprocess.check_output([\n"
        "    'nvidia-smi', '--query-compute-apps=pid,process_name,used_memory',\n"
        "    '--format=csv,noheader'], text=True).strip()\n"
        "print(json.dumps([line for line in raw.splitlines() if line.strip()]))\n"
    )
    out = _ssh_python(
        code, paths=paths, runner=runner, timeout=30, what="GPU 가드 확인"
    ).strip()
    try:
        procs = json.loads(out.splitlines()[-1]) if out else []
    except (json.JSONDecodeError, IndexError):
        raise VisualHybridError(f"nvidia-smi 출력을 해석할 수 없다: {out[:200]}")
    if procs:
        raise GpuBusyError(
            f"mindulle-gp66 GPU에 외부 연산 프로세스가 있다({len(procs)}건: "
            f"{procs[:3]}). 공유 GPU 가드로 중단한다."
        )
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
    data = Path(local_path).read_bytes()
    payload = base64.b64encode(data).decode("ascii")
    code = (
        "import sys, base64, os\n"
        f"p = {remote_path!r}\n"
        "os.makedirs(os.path.dirname(p), exist_ok=True)\n"
        "open(p, 'wb').write(base64.b64decode(sys.stdin.read()))\n"
    )
    _ssh_python(
        code,
        paths=paths,
        runner=runner,
        payload=payload,
        timeout=timeout,
        what="이미지 업로드",
    )


def pull_file(
    remote_path: str,
    local_path: Path,
    *,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    timeout: float = 120,
) -> Path:
    """WSL 파일을 base64로 받아 로컬에 쓴다."""
    code = (
        "import sys, base64\n"
        f"sys.stdout.write(base64.b64encode(open({remote_path!r}, 'rb').read()).decode('ascii'))\n"
    )
    out = _ssh_python(
        code, paths=paths, runner=runner, timeout=timeout, what="이미지 다운로드"
    ).strip()
    if not out:
        raise VisualHybridError(f"원격 산출물이 비었다: {remote_path}")
    target = Path(local_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.write_bytes(base64.b64decode(out))
    except (ValueError, binascii.Error) as exc:
        raise VisualHybridError(f"원격 산출물 디코딩 실패: {exc}") from exc
    return target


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


def _lora_node(
    lora: Optional[Mapping[str, Any]], model_ref: Sequence[Any], clip_ref: Sequence[Any]
) -> Tuple[List[Any], List[Any], Dict[str, Any]]:
    """장르 LoRA 슬롯(#151). 없으면 체크포인트를 그대로 쓴다."""
    if not lora or not lora.get("name"):
        return list(model_ref), list(clip_ref), {}
    node = {
        "class_type": "LoraLoader",
        "inputs": {
            "lora_name": str(lora["name"]),
            "strength_model": float(lora.get("strength_model", 0.8)),
            "strength_clip": float(lora.get("strength_clip", 0.8)),
            "model": list(model_ref),
            "clip": list(clip_ref),
        },
    }
    return ["90", 0], ["90", 1], {"90": node}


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
) -> List[Dict[str, Any]]:
    """ComfyUI API 워크플로우를 만든다. GPU는 건드리지 않는다(순수 함수)."""
    if mode not in MODES:
        raise VisualHybridError(
            f"모드를 알 수 없다: {mode!r} (가능: {', '.join(MODES)})"
        )
    if control_type not in UNION_CONTROL_TYPES:
        raise VisualHybridError(
            f"control_type을 알 수 없다: {control_type!r} "
            f"(가능: {', '.join(CONTROL_TYPES)})"
        )
    cfg = load_preset(preset)
    pos_prompt = f"{prompt}, {cfg['pos_suffix']}".strip(", ")
    neg_prompt = cfg["neg"]
    actual_denoise = cfg["denoise"] if denoise is None else float(denoise)
    model_ref, clip_ref, lora_nodes = _lora_node(lora, ["1", 0], ["1", 1])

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

    # guided-generate: 코드로 그린 Depth/Lineart/Canny 가이드 위에 생성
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
            "class_type": "ControlNetLoader",
            "inputs": {"control_net_name": DEFAULT_CONTROLNET},
        },
        "6": {
            "class_type": "SetUnionControlNetType",
            "inputs": {
                "control_net": ["5", 0],
                "type": UNION_CONTROL_TYPES[control_type],
            },
        },
        "7": {
            "class_type": "ControlNetApplyAdvanced",
            "inputs": {
                "positive": ["2", 0],
                "negative": ["3", 0],
                "control_net": ["6", 0],
                "image": ["4", 0],
                "strength": 0.78,
                "start_percent": 0.0,
                "end_percent": 0.82,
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
                "steps": 24,
                "cfg": 6.0,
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
            "inputs": {"filename_prefix": "hybrid_guided", "images": ["10", 0]},
        },
    }
    workflow.update(lora_nodes)
    return [workflow]


def build_plan(
    mode: str = "refine-tile",
    preset: str = "d2c-product-studio",
    *,
    prompt: str = "",
    control_type: str = "depth",
    seed: int = DEFAULT_SEED,
    denoise: Optional[float] = None,
    target_width: int = 1920,
    source_size: Tuple[int, int] = (1024, 1024),
    lora: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """GPU 없이 실행 계획(워크플로우 JSON 포함)을 만든다. 문서·검증·`--plan`용."""
    work_w, work_h = _diffusion_size(source_size[0], source_size[1], target_width)
    cfg = load_preset(preset)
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
    )
    return {
        "mode": mode,
        "preset": preset,
        "checkpoint": cfg["checkpoint"],
        "control_type": control_type,
        "denoise": cfg["denoise"] if denoise is None else float(denoise),
        "seed": int(seed),
        "lora": dict(lora) if lora else None,
        "target_width": int(target_width),
        "work_size": [work_w, work_h],
        "passes": len(workflows),
        "workflows": workflows,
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
import json, shutil, time, urllib.request

COMFY = {comfy_url!r}
OUT = {remote_out_path!r}
ROOT = {DEFAULT_REMOTE_ROOT!r}
wfs = json.loads({json.dumps(json.dumps(list(workflows)))!r})

def post(path, payload, timeout=30):
    req = urllib.request.Request(
        COMFY + path,
        data=json.dumps(payload).encode(),
        headers={{'Content-Type': 'application/json'}},
    )
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())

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
    target_width: int = 0,
    seed: int = DEFAULT_SEED,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    log: Any = None,
    gate: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """photocraft-cli 색보정 → paper_grain → 크기 정렬 → 판별 → 픽셀 게이트."""
    paths = paths or VisualPaths()
    runner = _runner(runner)
    cfg = load_preset(preset)
    raw_png = Path(raw_png)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="visual-hybrid-") as td:
        td_p = Path(td)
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
                target_h = _even(round(stats["height"] * target_width / stats["width"]))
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
    resolved_gate = dict(DEFAULT_GATE)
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
        "artwork": classify_artwork(out_path, paths=paths, runner=runner, log=log),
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
        "target_width": int(target_width),
        "draft": dict(draft),
        "artwork_classifier": dict(artwork),
        "ai_disclosure": AI_DISCLOSURE,
        "output": str(output),
        "output_sha256": artifacts.sha256_file(output),
    }
    if source is not None:
        manifest["source"] = str(source)
    return manifest


# ------------------------------------------------------------------ 2.5단계 실행


def run(
    *,
    mode: str = "refine-tile",
    preset: str = "d2c-product-studio",
    input_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
    prompt: str = "",
    control_type: str = "depth",
    target_width: int = 1920,
    denoise: Optional[float] = None,
    seed: int = DEFAULT_SEED,
    draft_source: str = "local",
    lora: Optional[Mapping[str, Any]] = None,
    paths: Optional[VisualPaths] = None,
    runner: Optional[Runner] = None,
    fetcher: Optional[Callable[..., bytes]] = None,
    log: Any = None,
) -> Dict[str, Any]:
    """Stage 1(선택) → Stage 2(ComfyUI) → Stage 3(후처리)를 한 번에 돈다.

    `finally`에서 항상 `ondemand.sh stop`을 호출한다. GPU가 바쁘면 시작 전에
    `GpuBusyError`로 멈추고 아무 것도 건드리지 않는다.
    """
    paths = paths or VisualPaths()
    runner = _runner(runner)
    if not input_path or not output_path:
        raise VisualHybridError("input_path와 output_path가 필요하다")
    input_path = Path(input_path)
    output_path = Path(output_path)
    if not input_path.is_file():
        raise VisualHybridError(f"입력 이미지가 없다: {input_path}")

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

        work = _prepare_input(stage_source, mode, target_width, work_dir=work_dir)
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
            lora=lora,
        )
        cfg = load_preset(preset)
        actual_denoise = cfg["denoise"] if denoise is None else float(denoise)

        try:
            start_comfy(paths=paths, runner=runner)
            push_file(
                work["path"],
                paths.remote_input(remote_in_name),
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
                target_width=target_width,
                seed=seed,
                paths=paths,
                runner=runner,
                log=log,
            )
        finally:
            # 어떤 경로로 끝나든 GPU를 내린다 — shared GPU 규약.
            stop_comfy(paths=paths, runner=runner)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    manifest = build_manifest(
        preset=preset,
        mode=mode,
        control_type=control_type,
        denoise=actual_denoise,
        seed=seed,
        lora=lora,
        target_width=target_width,
        draft=draft_info,
        artwork=graded["artwork"],
        output=output_path,
        source=input_path,
    )
    manifest_path = output_path.with_name("manifest.json")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    manifest["manifest"] = str(manifest_path)
    graded["manifest"] = manifest
    graded["plan"] = plan
    return graded


def _prepare_input(
    source: Path,
    mode: str,
    target_width: int,
    *,
    work_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Stage 2 입력을 8GB 예산(≤1280px 폭, 64 배수)으로 줄인다."""
    stats = mockups.pixel_stats(source)
    width, height = stats["width"], stats["height"]
    if mode in ("refine-tile", "guided-generate"):
        work_w, work_h = _diffusion_size(width, height, target_width)
    else:
        work_w, work_h = width, height
    if (work_w, work_h) == (width, height):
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
