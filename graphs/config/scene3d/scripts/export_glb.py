"""export_glb.py — Draco GLB 익스포트 + 감사 봉인 + consumer.json. Blender 4.2 템플릿.

5 MB 게이트와 2K 텍스처는 서로 당긴다. 그래서 익스포트 프리셋이 **WEBP(q85) +
ORM 채널 패킹**을 기본값으로 강제한다(2K PNG를 그대로 넣으면 5 MB를 쉽게 넘는다).
텍스처를 조용히 지우지 않는다 — 넘치면 `glb.size` 게이트가 실패한다.

출력:
- `scene.glb` (Draco, WEBP, 카메라/조명 미포함)
- `audit.json` (mesh·bbox·materials + `sha256.glb` 봉인)
- `consumer.json` (required_extensions·needs_environment_map·loader_hint)

실행::

    blender --factory-startup --background --python export_glb.py -- --spec spec.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

import bpy

EXPECTED_MAJOR = (4, 2)
GLB_NAME = "scene.glb"
DRACO = "KHR_draco_mesh_compression"
TRANSMISSION = "KHR_materials_transmission"
VOLUME = "KHR_materials_volume"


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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _glb_extensions(path: Path) -> list:
    """익스포트된 GLB의 JSON 청크에서 extensionsUsed를 읽는다(참고용)."""
    raw = path.read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        return []
    chunk_len, chunk_type = struct.unpack("<II", raw[12:20])
    if chunk_type != 0x4E4F534A:
        return []
    try:
        document = json.loads(raw[20 : 20 + chunk_len].decode("utf-8").rstrip("\x00 "))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return []
    return [str(name) for name in (document.get("extensionsUsed") or [])]


def _export(spec: dict, out_path: Path) -> None:
    for obj in bpy.context.scene.objects:
        obj.select_set(obj.type == "MESH")
    export_format = str((spec.get("texture") or {}).get("format") or "WEBP")
    bpy.ops.export_scene.gltf(
        filepath=str(out_path),
        export_format="GLB",
        use_selection=False,
        export_apply=True,
        export_yup=True,
        export_cameras=False,
        export_lights=False,
        export_image_format=export_format,
        export_image_quality=85,
        export_draco_mesh_compression_enable=True,
        export_draco_mesh_compression_level=6,
        export_draco_position_quantization=14,
        export_draco_normal_quantization=10,
        export_draco_texcoord_quantization=12,
    )


def _consumer(extensions: list, materials: list) -> dict:
    has_transmission = any(
        float(item.get("transmission") or 0.0) > 0 for item in materials
    )
    used = list(dict.fromkeys(extensions))
    if has_transmission and TRANSMISSION not in used:
        used.append(TRANSMISSION)
    hint = "GLTFLoader"
    if DRACO in used:
        hint = "DRACOLoader + GLTFLoader"
    needs_environment = bool(TRANSMISSION in used or VOLUME in used)
    if needs_environment:
        hint += " + RoomEnvironment(IBL)"
    return {
        "schema": 1,
        "required_extensions": used,
        "used_extensions": used,
        "needs_environment_map": needs_environment,
        "loader_hint": hint,
        "web_fallback": (
            "transmission 0.9 + roughness 0.15 (materials.json의 web_fallback)"
            if has_transmission
            else None
        ),
    }


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    spec = _load_spec()
    _check_version(spec)
    out_dir = _out_dir(spec)
    glb_path = out_dir / GLB_NAME
    _export(spec, glb_path)
    if not glb_path.is_file():
        raise SystemExit("ExportMissing: " + str(glb_path))
    extensions = _glb_extensions(glb_path)
    materials = list(spec.get("materials") or [])
    consumer = _consumer(extensions, materials)
    _write_json(out_dir / "consumer.json", consumer)

    target = out_dir / "audit.json"
    audit: dict = {}
    if target.is_file():
        try:
            audit = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            audit = {}
    audit["schema"] = 1
    audit["blender_version"] = bpy.app.version_string
    audit["glb"] = {
        "bytes": glb_path.stat().st_size,
        "draco": DRACO in extensions,
        "extensions_used": extensions,
        "name": GLB_NAME,
    }
    audit.setdefault("sha256", {})
    audit["sha256"]["glb"] = _sha256(glb_path)
    _write_json(target, audit)
    print("EXPORT_GLB_OK")


if __name__ == "__main__":
    main()
