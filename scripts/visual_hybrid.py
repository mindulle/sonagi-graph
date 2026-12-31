#!/usr/bin/env python3
"""2.5단계 하이브리드 시각 러너 CLI (GRAPH-151 · #144).

`graphs/adapters/visual_hybrid.py`를 감싸는 얇은 CLI다. GPU를 쓰는 실 실행은
사람이 직접 호출할 때만 일어난다 — 계획(`--plan`)·프리셋 목록·워크플로우 덤프는
GPU도 SSH도 건드리지 않는다.

    # 프리셋 목록
    python3 scripts/visual_hybrid.py --list-presets

    # GPU 없이 실행 계획(워크플로우 JSON) 확인
    python3 scripts/visual_hybrid.py --plan --mode refine-tile \
        --preset b2b-tech-object --seed 20261207

    # 실 실행(사람이 GPU 호스트 접근 권한으로 직접)
    python3 scripts/visual_hybrid.py --run \
        --mode refine-tile --preset studio-creative \
        --input draft.png --output out/final.png \
        --prompt "calm counseling interior, soft morning light"

    # 장르 LoRA 슬롯(#151)
    python3 scripts/visual_hybrid.py --run --lora editorial-ink.safetensors:0.85

    # 4모드 확장 — Fooocus 인페인트 합성 / IP-Adapter 스타일 고정 / 모노라인·두들 선화
    python3 scripts/visual_hybrid.py --plan --mode inpaint-composite \
        --preset d2c-product-studio --mask mask.png --inpaint-grow 6 --denoise 0.85
    python3 scripts/visual_hybrid.py --plan --mode style-lock \
        --preset editorial-brand --style-ref ref.png --style-weight 0.65
    python3 scripts/visual_hybrid.py --plan --mode scribble-monoline \
        --preset monoline-illustration --control-type scribble \
        --fast-8step --vectorize-svg
    python3 scripts/visual_hybrid.py --plan --mode scribble-doodle \
        --preset doodle-illustration --fast-8step --vectorize-svg
    python3 scripts/visual_hybrid.py --plan --mode guided-generate \
        --preset object3d-minimal --prompt "matte ceramic arch"
    python3 scripts/visual_hybrid.py --plan --mode guided-generate \
        --preset podium-unmanned --prompt "travertine display plinth"
    python3 scripts/visual_hybrid.py --plan --mode guided-generate \
        --preset gouache-editorial --width 1152 --height 896 \
        --prompt "calm coastal village at dusk, riso gouache landscape"
    python3 scripts/visual_hybrid.py --plan --mode guided-generate \
        --preset watercolor-botanical \
        --prompt "delicate olive branch and ceramic vial on pure white background"
    python3 scripts/visual_hybrid.py --plan --mode guided-generate \
        --preset storybook-scenes --width 1280 --height 704 \
        --prompt "cozy sunlit tea room interior with wooden bookshelves"
    python3 scripts/visual_hybrid.py --plan --mode guided-generate \
        --preset clean3d-icon \
        --prompt "soft pastel matte mint alarm clock icon, blank face, no digits"
    python3 scripts/visual_hybrid.py --plan --mode scribble-monoline \
        --no-lora --prompt "steaming mug"   # 모노라인 LoRA A/B 기준선

    # 기존 모드에 스타일 고정 체이닝
    python3 scripts/visual_hybrid.py --plan --mode refine-tile \
        --preset care-interior --style-ref ref.png --style-weight 0.65

    # 실행 예(사람이 GPU 접근 권한으로 직접)
    python3 scripts/visual_hybrid.py --run --mode inpaint-composite \
        --input product.png --mask mask.png --output out/composite.png
    python3 scripts/visual_hybrid.py --run --mode style-lock \
        --input draft.png --style-ref ref.png --output out/locked.png
    python3 scripts/visual_hybrid.py --run --mode scribble-monoline \
        --preset monoline-illustration --input scribble.png \
        --output out/monoline.png --fast-8step --vectorize-svg
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graphs.adapters import genres, visual_hybrid  # noqa: E402


def _parse_lora(raw: str | None) -> dict | None:
    if not raw:
        return None
    name, _, strength = raw.partition(":")
    try:
        value = float(strength) if strength else 0.8
    except ValueError as exc:
        raise SystemExit(f"--lora 강도를 숫자로 줄 수 없다: {raw!r}") from exc
    if not name.strip().endswith(".safetensors"):
        raise SystemExit(f"--lora 이름은 .safetensors여야 한다: {name!r}")
    if not (0.0 < value <= 2.0):
        raise SystemExit(f"--lora 강도는 0.0 < x <= 2.0 범위여야 한다: {value}")
    return {"name": name.strip(), "strength_model": value, "strength_clip": value}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="2.5단계 하이브리드 시각 러너")
    parser.add_argument(
        "--list-presets", action="store_true", help="프리셋 목록만 출력"
    )
    parser.add_argument(
        "--genre", help="장르 id — hybrid_preset을 자동으로 고른다(b2b-saas 등)"
    )
    parser.add_argument(
        "--plan", action="store_true", help="GPU 없이 워크플로우 계획만 출력"
    )
    parser.add_argument("--run", action="store_true", help="실 실행(GPU 사용)")
    parser.add_argument(
        "--mode",
        choices=visual_hybrid.MODES,
        default="refine-tile",
        help=(
            "refine-tile | upscale-fast | guided-generate | "
            "inpaint-composite | style-lock | scribble-monoline | scribble-doodle"
        ),
    )
    parser.add_argument(
        "--preset",
        choices=visual_hybrid.list_presets(),
        default=None,
        help="화풍 프리셋(없으면 장르에서 유도, 그것도 없으면 d2c-product-studio)",
    )
    parser.add_argument(
        "--input", type=Path, help="1K 초안 또는 ControlNet 가이드 이미지"
    )
    parser.add_argument("--output", type=Path, help="최종 그레이딩 이미지 경로")
    parser.add_argument("--prompt", default="", help="피사체 설명")
    parser.add_argument(
        "--control-type",
        choices=visual_hybrid.CONTROL_TYPES,
        default="depth",
        help="guided-generate의 ControlNet 타입",
    )
    parser.add_argument("--target-width", type=int, default=1920)
    parser.add_argument(
        "--width",
        type=int,
        default=None,
        help=(
            "명시적 확산 폭(512..1280, 32 배수; --height와 함께 지정, "
            "예: 1024/1152/1248)"
        ),
    )
    parser.add_argument(
        "--height",
        type=int,
        default=None,
        help=(
            "명시적 확산 높이(512..1280, 32 배수; --width와 함께 지정, "
            "예: 1024/896/832)"
        ),
    )
    parser.add_argument("--denoise", type=float, default=None)
    parser.add_argument("--seed", type=int, default=visual_hybrid.DEFAULT_SEED)
    parser.add_argument(
        "--draft-source",
        choices=("local", "cloud"),
        default="local",
        help="cloud는 1회만 시도하고 503/타임아웃이면 로컬로 폴백한다",
    )
    parser.add_argument(
        "--lora",
        default=None,
        help="장르 LoRA 슬롯: <파일>.safetensors[:강도] (프리셋 기본 LoRA 오버라이드)",
    )
    parser.add_argument(
        "--no-lora",
        action="store_true",
        help="프리셋 기본 LoRA 비활성화(트리거·LoRA 노드 제외, A/B 기준선용)",
    )
    parser.add_argument(
        "--lora-name",
        default=None,
        help=(
            "LoRA 파일 오버라이드(모노라인·두들·3D 오브제·포디움·구아슈·"
            "수채화·스토리북 장면·클린3D 아이콘 기본값 대체)"
        ),
    )
    parser.add_argument(
        "--lora-strength",
        type=float,
        default=None,
        help=(
            "LoRA strength_model 오버라이드(기본 모노라인/두들 ZavyChromaXL 1.15 · "
            "SDXL Base 1.10, object3d/podium/gouache/watercolor/scenes/clean3d 0.95)"
        ),
    )
    parser.add_argument(
        "--mask",
        type=Path,
        default=None,
        help="inpaint-composite 마스크 PNG(흰색=인페인트 영역, 검정=보존 영역)",
    )
    parser.add_argument(
        "--inpaint-grow",
        type=int,
        default=visual_hybrid.DEFAULT_INPAINT_GROW,
        help="inpaint-composite 마스크 확장 픽셀(0..256)",
    )
    parser.add_argument(
        "--style-ref",
        type=Path,
        default=None,
        help="IP-Adapter ViT-H 스타일 레퍼런스 이미지",
    )
    parser.add_argument(
        "--style-weight",
        type=float,
        default=visual_hybrid.DEFAULT_STYLE_WEIGHT,
        help="IP-Adapter 스타일 강도(0.0 < w <= 1.2, 기본 0.65)",
    )
    parser.add_argument(
        "--fast-8step",
        action="store_true",
        help=(
            "scribble-monoline/scribble-doodle 또는 guided-generate "
            "gouache-editorial/watercolor-botanical/storybook-scenes/clean3d-icon에 "
            "Hyper-SDXL 8-step LoRA 체이닝 + 8 steps/low CFG 적용"
        ),
    )
    parser.add_argument(
        "--vectorize-svg",
        action="store_true",
        help=(
            "실행 시 SVG 동시 출력 — vtracer → potrace → inkscape 자동 폴백 "
            "(계획에는 postprocess로 기록)"
        ),
    )
    args = parser.parse_args(argv)

    if args.list_presets:
        for name in visual_hybrid.list_presets():
            cfg = visual_hybrid.load_preset(name)
            print(
                f"- {name}: ckpt={cfg['checkpoint']} "
                f"denoise={cfg['denoise']} grain={cfg['grain']}"
            )
        return 0

    preset = args.preset
    if preset is None and args.genre:
        try:
            preset = genres.hybrid_preset_for(args.genre)
        except genres.GenreError as exc:
            raise SystemExit(str(exc)) from exc
    if preset is None:
        preset = visual_hybrid.default_preset_for_mode(args.mode)

    lora = _parse_lora(args.lora)

    if args.plan:
        try:
            plan = visual_hybrid.build_plan(
                args.mode,
                preset,
                prompt=args.prompt,
                control_type=args.control_type,
                seed=args.seed,
                denoise=args.denoise,
                target_width=args.target_width,
                width=args.width,
                height=args.height,
                lora=lora,
                mask_path=args.mask,
                inpaint_grow=args.inpaint_grow,
                style_ref=args.style_ref,
                style_weight=args.style_weight,
                fast_8step=args.fast_8step,
                vectorize_svg=args.vectorize_svg,
                lora_name=args.lora_name,
                lora_strength=args.lora_strength,
                no_lora=args.no_lora,
            )
        except visual_hybrid.VisualHybridError as exc:
            print(f"계획 실패: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0

    if not args.run:
        parser.error("--list-presets, --plan, --run 중 하나가 필요하다")
    if not args.input or not args.output:
        parser.error("--run에는 --input과 --output이 필요하다")

    try:
        result = visual_hybrid.run(
            mode=args.mode,
            preset=preset,
            input_path=args.input,
            output_path=args.output,
            prompt=args.prompt,
            control_type=args.control_type,
            target_width=args.target_width,
            width=args.width,
            height=args.height,
            denoise=args.denoise,
            seed=args.seed,
            draft_source=args.draft_source,
            lora=lora,
            mask_path=args.mask,
            inpaint_grow=args.inpaint_grow,
            style_ref=args.style_ref,
            style_weight=args.style_weight,
            fast_8step=args.fast_8step,
            vectorize_svg=args.vectorize_svg,
            lora_name=args.lora_name,
            lora_strength=args.lora_strength,
            no_lora=args.no_lora,
        )
    except visual_hybrid.GpuBusyError as exc:
        print(f"GPU 가드: {exc}", file=sys.stderr)
        return 2
    except visual_hybrid.VisualHybridError as exc:
        print(f"실행 실패: {exc}", file=sys.stderr)
        return 1

    stats = result["stats"]
    print(
        f"FINAL ASSET: {result['path']} size=({stats['width']}x{stats['height']}) "
        f"stddev={stats['stddev']} artwork={result['artwork'].get('artwork_type')}"
    )
    print(f"MANIFEST: {result['manifest']['manifest']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
