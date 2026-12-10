"""stage_camera.py — 물리 카메라 프리셋 + 4뷰 재렌더. Blender 4.2 전용 템플릿.

`spec["camera"]`(azimuth_deg·elevation_deg·focal_mm)만 쓴다. 3인칭 시점을
임의로 만들지 않는다 — 뷰 이름별 각도 오프셋은 고정이다.

실행::

    blender --factory-startup --background --python stage_camera.py -- --spec spec.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

VIEW_AZIMUTH_OFFSET = {"front": 0.0, "side": 90.0, "top": 0.0, "three_quarter": 45.0}
VIEW_ELEVATION_OFFSET = {"front": 0.0, "side": 0.0, "top": 74.0, "three_quarter": 12.0}
EXPECTED_MAJOR = (4, 2)


def _args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    return parser.parse_args(argv)


def _load_spec() -> dict:
    return json.loads(Path(_args().spec).read_text(encoding="utf-8"))


def _out_dir(spec: dict) -> Path:
    root = Path(spec.get("remote_dir") or Path(_args().spec).parent)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _check_version(spec: dict) -> None:
    if tuple(bpy.app.version[:2]) == EXPECTED_MAJOR or spec.get("allow_blender_major"):
        return
    raise SystemExit(
        "BlenderVersionMismatch: expected 4.2.x, got " + bpy.app.version_string
    )


def _merge_audit(out_dir: Path, payload: dict) -> None:
    target = out_dir / "audit.json"
    audit: dict = {}
    if target.is_file():
        try:
            audit = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            audit = {}
    audit.update(payload)
    audit["schema"] = 1
    audit["blender_version"] = bpy.app.version_string
    target.write_text(
        json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _setup_render(spec: dict) -> None:
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CUDA"
    scene.cycles.samples = int((spec.get("render") or {}).get("samples", 36))
    scene.cycles.use_denoising = True
    scene.cycles.seed = int(spec["scene"]["seed"])
    scene.render.resolution_x = 768
    scene.render.resolution_y = 576
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.look = "AgX - Medium High Contrast"


def _ensure_camera(spec: dict):
    camera = bpy.context.scene.camera
    if camera is None:
        bpy.ops.object.camera_add(location=(0.0, -4.6, 1.7))
        camera = bpy.context.object
        bpy.context.scene.camera = camera
    camera.data.lens = float(spec["camera"]["focal_mm"])
    camera.data.sensor_width = 36.0
    return camera


def _aim(spec: dict, view: str) -> None:
    camera = _ensure_camera(spec)
    azimuth = math.radians(
        float(spec["camera"]["azimuth_deg"]) + VIEW_AZIMUTH_OFFSET[view]
    )
    elevation = math.radians(
        float(spec["camera"]["elevation_deg"]) + VIEW_ELEVATION_OFFSET[view]
    )
    radius = 4.7
    camera.location = (
        radius * math.cos(elevation) * math.sin(azimuth),
        -radius * math.cos(elevation) * math.cos(azimuth),
        radius * math.sin(elevation) + 1.1,
    )
    direction = Vector((0.0, 0.0, 1.05)) - camera.location
    camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def _render(out_dir: Path, spec: dict) -> float:
    import time

    started = time.monotonic()
    for view in VIEW_AZIMUTH_OFFSET:
        _aim(spec, view)
        bpy.context.scene.render.filepath = str(out_dir / f"{view}.png")
        bpy.ops.render.render(write_still=True)
    return round(time.monotonic() - started, 2)


def main() -> None:
    spec = _load_spec()
    _check_version(spec)
    out_dir = _out_dir(spec)
    if not any(obj.type == "MESH" for obj in bpy.context.scene.objects):
        raise SystemExit("StageMeshMissing: stage_mesh.py를 먼저 실행하라")
    _setup_render(spec)
    seconds = _render(out_dir, spec)
    camera = _ensure_camera(spec)
    previous: dict = {}
    if (out_dir / "audit.json").is_file():
        try:
            previous = json.loads((out_dir / "audit.json").read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}
    render_audit = dict(previous.get("render") or {})
    render_audit.update(
        {
            "engine": "CYCLES",
            "device": "CUDA",
            "denoiser": "OPENIMAGEDENOISE",
            "samples": int((spec.get("render") or {}).get("samples", 36)),
            "resolution": [768, 576],
            "seconds": seconds,
            "camera": {
                "azimuth_deg": float(spec["camera"]["azimuth_deg"]),
                "elevation_deg": float(spec["camera"]["elevation_deg"]),
                "focal_mm": float(camera.data.lens),
            },
        }
    )
    _merge_audit(out_dir, {"render": render_audit})
    print("STAGE_CAMERA_OK")


if __name__ == "__main__":
    main()
