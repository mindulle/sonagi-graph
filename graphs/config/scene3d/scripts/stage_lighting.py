"""stage_lighting.py — 3점 조명 + 4뷰 재렌더 + 히어로(1200×900). Blender 4.2 템플릿.

조명 값은 `spec["lighting"]`(blender_runner가 `materials.json`의 프리셋을
전개)만 쓴다. 월드 배경은 중성 회색 HDRI 대역을 절차로 만든다(외부 파일 없음).

실행::

    blender --factory-startup --background --python stage_lighting.py -- --spec spec.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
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


def _add_area_light(name: str, location: tuple, energy: float, size: float, color):
    data = bpy.data.lights.new(name, "AREA")
    data.energy = energy
    data.shape = "DISK"
    data.size = size
    data.color = color
    light = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(light)
    light.location = location
    direction = Vector((0.0, 0.0, 1.0)) - light.location
    light.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return light


def _kelvin_to_rgb(kelvin: float) -> tuple:
    temperature = max(1000.0, min(40000.0, float(kelvin))) / 100.0
    if temperature <= 66:
        red = 255.0
        green = 99.4708025861 * math.log(temperature) - 161.1195681661
    else:
        red = 329.698727446 * ((temperature - 60) ** -0.1332047592)
        green = 288.1221695283 * ((temperature - 60) ** -0.0755148492)
    blue = 255.0
    if temperature < 66:
        blue = (
            0.0
            if temperature <= 19
            else 138.5177312231 * math.log(temperature - 10) - 305.0447927307
        )
    return (
        max(0.0, min(1.0, red / 255.0)),
        max(0.0, min(1.0, green / 255.0)),
        max(0.0, min(1.0, blue / 255.0)),
    )


def _setup_world() -> None:
    world = bpy.data.worlds.new("scene3d_world")
    world.use_nodes = True
    background = world.node_tree.nodes.get("Background")
    if background is not None:
        background.inputs[0].default_value = (0.06, 0.065, 0.075, 1.0)
        background.inputs[1].default_value = 0.8
    bpy.context.scene.world = world


def _setup_lights(spec: dict) -> list:
    preset = dict(spec.get("lighting") or {})
    color = _kelvin_to_rgb(preset.get("color_temp_k", 5200))
    key = _add_area_light(
        "key", (-2.6, -2.4, 3.4), float(preset.get("key_energy", 900.0)), 2.4, color
    )
    fill = _add_area_light(
        "fill", (2.8, -2.0, 2.0), float(preset.get("fill_energy", 260.0)), 3.0, color
    )
    rim = _add_area_light(
        "rim", (0.8, 3.2, 2.8), float(preset.get("rim_energy", 420.0)), 1.8, color
    )
    return [
        {"name": "key", "energy": key.data.energy, "size": key.data.size},
        {"name": "fill", "energy": fill.data.energy, "size": fill.data.size},
        {"name": "rim", "energy": rim.data.energy, "size": rim.data.size},
    ]


def _setup_render(spec: dict) -> None:
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CUDA"
    scene.cycles.samples = int((spec.get("render") or {}).get("samples", 64))
    scene.cycles.use_denoising = True
    scene.cycles.seed = int(spec["scene"]["seed"])
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.look = "AgX - Medium High Contrast"


def _aim(spec: dict, view: str) -> None:
    camera = bpy.context.scene.camera
    if camera is None:
        return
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


def main() -> None:
    spec = _load_spec()
    _check_version(spec)
    out_dir = _out_dir(spec)
    _setup_world()
    lights = _setup_lights(spec)
    _setup_render(spec)
    scene = bpy.context.scene
    started = time.monotonic()
    for view in VIEW_AZIMUTH_OFFSET:
        _aim(spec, view)
        scene.render.resolution_x = 768
        scene.render.resolution_y = 576
        scene.render.filepath = str(out_dir / f"{view}.png")
        bpy.ops.render.render(write_still=True)
    _aim(spec, "three_quarter")
    scene.render.resolution_x = 1200
    scene.render.resolution_y = 900
    scene.cycles.samples = int((spec.get("render") or {}).get("samples", 64) * 2)
    scene.render.filepath = str(out_dir / "hero.png")
    bpy.ops.render.render(write_still=True)
    seconds = round(time.monotonic() - started, 2)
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
            "samples": int((spec.get("render") or {}).get("samples", 64) * 2),
            "resolution": [1200, 900],
            "hero_resolution": [1200, 900],
            "seconds": seconds,
        }
    )
    _merge_audit(
        out_dir,
        {
            "lighting": {
                "preset": spec.get("lighting", {}).get("preset_id"),
                "lights": lights,
            },
            "render": render_audit,
            # Blender 프로세스는 자기 VRAM을 측정하지 못한다. 수치는 러너가 채운다.
            "vram": {"peak_mib": None, "after_mib": None},
        },
    )
    print("STAGE_LIGHTING_OK")


if __name__ == "__main__":
    main()
