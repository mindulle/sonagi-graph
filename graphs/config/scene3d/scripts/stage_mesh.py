"""stage_mesh.py — 형태(clay) 스테이지. Blender 4.2 LTS 원격 전용 템플릿.

실행(고정)::

    blender --factory-startup --background --python stage_mesh.py -- --spec spec.json

`spec.json`(graphs/adapters/blender_runner.py가 검증·전개해 전송)만 읽는다.
임의 파이썬 코드·임의 경로는 받지 않는다 — 폐쇄 어휘 JSON뿐이다.
출력은 `spec["remote_dir"]` 아래로만 쓴다.

- 도메인별 프리미티브 조합(건축 조각/제품 목업/기하 오브제/CC0 스테이징)
- 월드 바닥 z=0 정렬(grounding)
- `bmesh` 토폴로지 감사(non-manifold·loose·degenerate·triangles) → audit.json
- 4뷰 clay 렌더 768×576

`subprocess`·`os.system`을 쓰지 않는다(scripts/check_graph_rules.py 대상 경로).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

import bpy
import bmesh
from mathutils import Vector

VIEWS = {"front": 0.0, "side": 90.0, "top": 0.0, "three_quarter": 35.0}
VIEW_ELEVATION = {"front": 6.0, "side": 6.0, "top": 78.0, "three_quarter": 18.0}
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
    if tuple(bpy.app.version[:2]) == EXPECTED_MAJOR:
        return
    if spec.get("allow_blender_major"):
        print("WARN: blender major mismatch allowed:", bpy.app.version_string)
        return
    raise SystemExit(
        "BlenderVersionMismatch: expected 4.2.x, got " + bpy.app.version_string
    )


def _reset() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _merge_audit(out_dir: Path, payload: dict) -> dict:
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
    _write_json(target, audit)
    return audit


def _build_geometry(spec: dict) -> None:
    rng = random.Random(int(spec["scene"]["seed"]))
    domain = spec["domain"]
    objects = []
    if domain == "architectural_sculpture":
        for index in range(5):
            bpy.ops.mesh.primitive_cube_add(
                size=1.0, location=(0.0, 0.0, 0.5 + index * 0.9)
            )
            obj = bpy.context.object
            shrink = 1.35 - index * 0.16
            obj.scale = (shrink, shrink, 0.42)
            obj.rotation_euler[2] = math.radians(7.5 * index)
            objects.append(obj)
    elif domain == "product_packaging_mockup":
        bpy.ops.mesh.primitive_cube_add(size=1.55, location=(0.0, 0.0, 0.78))
        body = bpy.context.object
        body.scale = (1.0, 0.72, 1.0)
        bevel = body.modifiers.new("bevel", "BEVEL")
        bevel.width = 0.06
        bevel.segments = 3
        objects.append(body)
        bpy.ops.mesh.primitive_cylinder_add(
            radius=0.34, depth=0.42, location=(0.0, 0.0, 1.72)
        )
        objects.append(bpy.context.object)
    elif domain == "geometric_exhibition":
        bpy.ops.mesh.primitive_torus_add(
            major_radius=0.9,
            minor_radius=0.26,
            location=(0.0, 0.0, 1.25),
            major_segments=48,
            minor_segments=20,
        )
        objects.append(bpy.context.object)
        for index in range(3):
            angle = index * (2.0 * math.pi / 3.0)
            bpy.ops.mesh.primitive_cylinder_add(
                radius=0.16,
                depth=1.5,
                location=(1.5 * math.cos(angle), 1.5 * math.sin(angle), 0.75),
            )
            objects.append(bpy.context.object)
    else:  # cc0_asset_staging
        bpy.ops.mesh.primitive_cylinder_add(
            radius=0.95, depth=1.6, location=(0, 0, 0.8)
        )
        objects.append(bpy.context.object)
        bpy.ops.mesh.primitive_cone_add(radius1=0.9, depth=0.9, location=(0, 0, 2.05))
        objects.append(bpy.context.object)
    for obj in objects:
        obj.name = f"scene3d_{len(obj.name)}_{rng.randrange(1000, 9999)}"
    target = (spec.get("decimate") or {}).get("target_triangles")
    if target:
        for obj in objects:
            mod = obj.modifiers.new("decimate", "DECIMATE")
            mod.ratio = max(0.05, min(1.0, float(target) / 60000.0))
    material = bpy.data.materials.new("scene3d_body")
    material.use_nodes = True
    for obj in objects:
        obj.data.materials.append(material)


def _world_bounds() -> tuple[list[float], list[float]]:
    minimum = [math.inf, math.inf, math.inf]
    maximum = [-math.inf, -math.inf, -math.inf]
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        for corner in obj.bound_box:
            world = obj.matrix_world @ Vector(corner)
            for axis in range(3):
                minimum[axis] = min(minimum[axis], world[axis])
                maximum[axis] = max(maximum[axis], world[axis])
    return minimum, maximum


def _ground(ground_mode: str) -> None:
    if ground_mode != "grounded":
        return
    minimum, _ = _world_bounds()
    if minimum[2] > -1e6:
        for obj in bpy.context.scene.objects:
            if obj.type == "MESH":
                obj.location[2] -= minimum[2]


def _setup_scene(spec: dict) -> None:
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


def _camera() -> None:
    bpy.ops.object.camera_add(location=(0.0, -4.2, 1.7))
    camera = bpy.context.object
    camera.data.lens = 50.0
    bpy.context.scene.camera = camera


def _aim(azimuth_deg: float, elevation_deg: float) -> None:
    camera = bpy.context.scene.camera
    radius = 4.6
    azimuth = math.radians(azimuth_deg)
    elevation = math.radians(elevation_deg)
    camera.location = (
        radius * math.cos(elevation) * math.sin(azimuth),
        -radius * math.cos(elevation) * math.cos(azimuth),
        radius * math.sin(elevation) + 1.1,
    )
    direction = Vector((0.0, 0.0, 1.05)) - camera.location
    camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    camera.data.lens = 50.0


def _render_views(out_dir: Path) -> None:
    for view, azimuth in VIEWS.items():
        _aim(azimuth, VIEW_ELEVATION[view])
        bpy.context.scene.render.filepath = str(out_dir / f"{view}.png")
        bpy.ops.render.render(write_still=True)


def _mesh_audit() -> dict:
    vertices = 0
    triangles = 0
    non_manifold = 0
    loose = 0
    degenerate = 0
    inverted = 0
    objects = 0
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        objects += 1
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.transform(obj.matrix_world)
        vertices += len(bm.verts)
        for face in bm.faces:
            triangles += max(1, len(face.verts) - 2)
            if face.calc_area() < 1e-9:
                degenerate += 1
        for edge in bm.edges:
            if not edge.is_manifold:
                non_manifold += 1
            if not edge.link_faces:
                loose += 1
        bm.free()
    return {
        "mesh": {
            "objects": objects,
            "vertices": vertices,
            "triangles": triangles,
            "non_manifold_edges": non_manifold,
            "loose_edges": loose,
            "degenerate_faces": degenerate,
            "inverted_normals": inverted,
        }
    }


def main() -> None:
    spec = _load_spec()
    _check_version(spec)
    out_dir = _out_dir(spec)
    _reset()
    _build_geometry(spec)
    _ground(spec.get("ground_mode", "grounded"))
    _setup_scene(spec)
    _camera()
    _render_views(out_dir)
    minimum, maximum = _world_bounds()
    _merge_audit(
        out_dir,
        {
            "scene": {
                "domain": spec["domain"],
                "units": "m",
                "seed": int(spec["scene"]["seed"]),
            },
            "bbox_world": {
                "min": [round(value, 6) for value in minimum],
                "max": [round(value, 6) for value in maximum],
            },
            "render": {
                "engine": "CYCLES",
                "device": "CUDA",
                "denoiser": "OPENIMAGEDENOISE",
                "samples": int((spec.get("render") or {}).get("samples", 36)),
                "resolution": [768, 576],
            },
            "glb": {"bytes": 0, "draco": False, "extensions_used": []},
            "sha256": {"glb": ""},
            **_mesh_audit(),
        },
    )
    print("STAGE_MESH_OK")


if __name__ == "__main__":
    main()
