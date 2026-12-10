#!/usr/bin/env python3
"""owner: mindulle / expires: 2026-12-31 / purpose: gp66 3D 러너 1회 스모크(가드 → 4스테이지 → 결정론 게이트)

사람이 GPU 호스트(gp66)에 접속 가능한 환경에서만 실행한다. CI·테스트는 이
스크립트를 돌리지 않는다(ssh·Blender·GPU 필요). 만료일 규칙은
`docs/GRAPH_REGISTRY.md` §7.3.

사용::

    python3 scripts/expiring/gp66_scene3d_probe.py --guard-only
    python3 scripts/expiring/gp66_scene3d_probe.py \
        --domain geometric_exhibition --out /tmp/scene3d-probe

종료 코드: 0 = 게이트 통과, 1 = 게이트 실패/실행 실패.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from graphs.adapters import blender_runner, gpu_host, scene3d_audit  # noqa: E402


def default_spec(domain: str) -> dict:
    domains = blender_runner.domains_config()["allowed"]
    entry = domains[domain]
    return {
        "domain": domain,
        "profile": entry["default_profile"],
        "ground_mode": entry["ground_mode"],
        "skip_llm": True,
        "scene_spec": {
            "seed": 20261210,
            "camera": {"azimuth_deg": 35, "elevation_deg": 18, "focal_mm": 50},
            "materials": [{"preset_id": "concrete_matte"}],
            "lighting": {"preset_id": "three_point_soft"},
            "decimate": {"target_triangles": 24000},
            "texture": {"max_dimension": 2048, "format": "WEBP", "channel_pack": "ORM"},
            "label": entry["label"],
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="gp66 3D 러너 스모크(사람 전용)")
    parser.add_argument(
        "--domain", default="geometric_exhibition", help="domains.json의 허용 도메인"
    )
    parser.add_argument("--out", default="/tmp/scene3d-probe", help="로컬 산출물 루트")
    parser.add_argument(
        "--guard-only", action="store_true", help="GPU 가드/프로브만 확인하고 끝낸다"
    )
    parser.add_argument(
        "--allow-organic-character",
        action="store_true",
        help="인물·캐릭터 어휘를 경고와 함께 통과(권장하지 않음)",
    )
    args = parser.parse_args(argv)

    paths = blender_runner.Scene3DPaths()
    spec = default_spec(args.domain)
    spec["allow_organic_character"] = args.allow_organic_character

    print("== probe ==")
    print(json.dumps(blender_runner.probe(paths=paths), ensure_ascii=False, indent=2))
    if args.guard_only:
        idle = gpu_host.check_gpu_idle(paths=paths)
        print("== guard ==")
        print(json.dumps(idle, ensure_ascii=False, indent=2))
        return 0

    run_dir = Path(args.out) / "run-probe"
    print(f"== pipeline → {run_dir} ==")
    result = blender_runner.run_pipeline(spec=spec, run_dir=run_dir, paths=paths)
    audit = result["audit"]
    verdict = scene3d_audit.evaluate(
        audit=audit,
        glb=result["glb"],
        renders=result["renders"],
        hero=result["hero"],
        profile=spec["profile"],
        ground_mode=spec["ground_mode"],
    )
    print("== gates ==")
    print(json.dumps(verdict.to_dict(), ensure_ascii=False, indent=2))
    print("== summary ==")
    print(
        json.dumps(
            {
                "run_dir": str(run_dir),
                "glb": str(result["glb"]),
                "bytes": result["bytes"],
                "sha256": result["sha256"],
                "consumer": result["consumer"],
                "vram": result["vram"],
                "ok": verdict.ok,
                "status": verdict.status,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
