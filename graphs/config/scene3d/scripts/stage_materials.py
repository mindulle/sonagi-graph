"""stage_materials.py — PBR 프리셋 적용 + 4뷰 재렌더. Blender 4.2 전용 템플릿.

재질 값은 `spec["materials"]`(blender_runner가 `materials.json`에서 전개)만 쓴다.
Blender 4.x의 Principled BSDF 소켓 이름 변경(`Specular` → `Specular IOR Level`,
`Transmission` → `Transmission Weight`)을 **능동 탐색**으로 흡수한다.

실행::

    blender --factory-startup --background --python stage_materials.py -- --spec spec.json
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


def _socket(bsdf, *names):
    """Blender 버전별 소켓 이름을 능동 탐색한다(4.2/4.5 공존)."""
    for name in names:
        for socket in bsdf.inputs:
            if socket.name == name or socket.name.startswith(name):
                return socket
    return None


def _set_socket(bsdf, value, *names) -> None:
    socket = _socket(bsdf, *names)
    if socket is None:
        print("WARN: socket missing:", names)
        return
    try:
        socket.default_value = value
    except (TypeError, ValueError) as exc:
        print("WARN: socket set failed:", names, exc)


def _apply_material(material: dict) -> None:
    name = str(material.get("name") or material.get("preset_id") or "material")
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is None:
        return
    color = material.get("base_color") or [0.7, 0.7, 0.7]
    _set_socket(
        bsdf, (float(color[0]), float(color[1]), float(color[2]), 1.0), "Base Color"
    )
    _set_socket(bsdf, float(material.get("metallic") or 0.0), "Metallic")
    _set_socket(bsdf, float(material.get("roughness") or 0.5), "Roughness")
    transmission = float(material.get("transmission") or 0.0)
    if transmission > 0:
        # 4.2: "Transmission Weight" / 4.0 이하: "Transmission"
        _set_socket(bsdf, transmission, "Transmission")
        _set_socket(bsdf, float(material.get("ior") or 1.45), "IOR")
        _set_socket(bsdf, 0.0, "Specular IOR Level")
    mat["scene3d_transmission"] = transmission


def _assign(materials: list) -> list:
    resolved = []
    for index, entry in enumerate(materials):
        _apply_material(entry)
        resolved.append(
            {
                "name": entry.get("name") or entry.get("preset_id"),
                "transmission": float(entry.get("transmission") or 0.0),
                "ior": float(entry.get("ior") or 1.45),
                "roughness": float(entry.get("roughness") or 0.5),
                "metallic": float(entry.get("metallic") or 0.0),
            }
        )
    mesh_objects = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    for obj_index, obj in enumerate(mesh_objects):
        entry = materials[obj_index % len(materials)] if materials else None
        if entry is None:
            continue
        name = str(entry.get("name") or entry.get("preset_id") or "material")
        mat = bpy.data.materials.get(name)
        if mat is not None:
            obj.data.materials.clear()
            obj.data.materials.append(mat)
    return resolved


def _setup_render(spec: dict) -> None:
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CUDA"
    scene.cycles.samples = int((spec.get("render") or {}).get("samples", 48))
    scene.cycles.use_denoising = True
    scene.cycles.seed = int(spec["scene"]["seed"])
    scene.render.resolution_x = 768
    scene.render.resolution_y = 576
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
    materials = list(spec.get("materials") or [])
    if not materials:
        raise SystemExit("MaterialPresetMissing: spec.materials가 비었다")
    resolved = _assign(materials)
    _setup_render(spec)
    for view in VIEW_AZIMUTH_OFFSET:
        _aim(spec, view)
        bpy.context.scene.render.filepath = str(out_dir / f"{view}.png")
        bpy.ops.render.render(write_still=True)
    _merge_audit(
        out_dir,
        {
            "materials": resolved,
            "textures": list(spec.get("textures") or []),
        },
    )
    print("STAGE_MATERIALS_OK")


if __name__ == "__main__":
    main()
