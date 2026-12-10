"""scene3d_audit 게이트 매트릭스 — 합성 GLB/PNG만 쓴다(Blender·GPU 0).

검증 축:
1. 기준선 통과(5 MB·30k·2048·Draco·봉인 sidecar)와 경계값(±1).
2. "확인 불가"를 통과로 바꾸지 않는다 — 사이드카 없음/해시 불일치는 실패.
3. Draco는 봉인된 `audit.mesh.triangles`를 쓰고 출처를 `checks`에 남긴다.
4. 외부 URI·카메라/조명·미압축·non-manifold·접지·렌더 누락/크기/단색이 실패한다.
5. `to_manifest_gates()`는 순서가 고정된 결정론 리스트다.
"""

from __future__ import annotations

import copy
import json
import struct
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from graphs.adapters import glb_audit, scene3d_audit
from graphs.core import artifacts
from test_glb_audit import JSON_CHUNK, BIN_CHUNK, build_glb, png_bytes

MAX_BYTES = 5242880
VIEW_SIZE = (768, 576)
HERO_SIZE = (1200, 900)


# ---------------------------------------------------------------------------
# 픽스처 빌더
# ---------------------------------------------------------------------------


def make_render(path: Path, size=VIEW_SIZE) -> Path:
    """비-blank(그라데이션+선) 렌더를 만든다. 게이트가 요구하는 최소 신호만."""
    width, height = size
    path.parent.mkdir(parents=True, exist_ok=True)
    seed = Image.new("RGB", (96, 72))
    pixels = seed.load()
    for y in range(72):
        for x in range(96):
            pixels[x, y] = (
                35 + (200 * x) // 96,
                55 + (140 * y) // 72,
                90 + (110 * ((x * 3 + y * 2) % 64)) // 64,
            )
    image = seed.resize((width, height), Image.Resampling.BICUBIC)
    draw = ImageDraw.Draw(image)
    for x in range(0, width, max(8, width // 40)):
        draw.line([(x, 0), (x, height)], fill=(20, 26, 34), width=max(1, width // 240))
    image.save(path)
    return path


def make_glb(
    path: Path,
    *,
    texture: int | None = 1024,
    draco: bool = True,
    cameras: bool = False,
    lights: bool = False,
    external_uri: bool = False,
    indices: int = 36,
    pad_to: int | None = None,
) -> Path:
    payload = png_bytes(texture, texture) if texture else b""
    document: dict = {"asset": {"version": "2.0"}}
    binary_parts: list[bytes] = []
    buffer_views: list[dict] = []
    accessors: list[dict] = []
    offset = 0

    if payload:
        buffer_views.append(
            {"buffer": 0, "byteOffset": offset, "byteLength": len(payload)}
        )
        binary_parts.append(payload)
        offset += len(payload)
        document["images"] = [
            {"name": "albedo", "bufferView": 0, "mimeType": "image/png"}
        ]
    if external_uri:
        document.setdefault("images", []).append(
            {"name": "outside", "uri": "https://example.com/outside.png"}
        )

    vertex_bytes = b"\x00" * 144
    index_bytes = b"\x00" * 72
    buffer_views.append(
        {"buffer": 0, "byteOffset": offset, "byteLength": len(vertex_bytes)}
    )
    accessors.append(
        {
            "bufferView": len(buffer_views) - 1,
            "componentType": 5126,
            "count": 12,
            "type": "VEC3",
            "min": [-0.5, -0.5, 0.0],
            "max": [0.5, 0.5, 1.2],
        }
    )
    binary_parts.append(vertex_bytes)
    offset += len(vertex_bytes)
    buffer_views.append(
        {"buffer": 0, "byteOffset": offset, "byteLength": len(index_bytes)}
    )
    accessors.append(
        {
            "bufferView": len(buffer_views) - 1,
            "componentType": 5123,
            "count": indices,
            "type": "SCALAR",
        }
    )
    binary_parts.append(index_bytes)
    offset += len(index_bytes)
    document["bufferViews"] = buffer_views
    document["accessors"] = accessors
    document["meshes"] = [
        {"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}
    ]
    if draco:
        document["extensionsUsed"] = ["KHR_draco_mesh_compression"]
        document["extensionsRequired"] = ["KHR_draco_mesh_compression"]
    if cameras:
        document["cameras"] = [{"type": "perspective"}]
    if lights:
        document.setdefault("extensionsUsed", []).append("KHR_lights_punctual")
        document["extensions"] = {"KHR_lights_punctual": {"lights": []}}

    raw = build_glb(document, b"".join(binary_parts))
    if pad_to is not None:
        assert pad_to >= len(raw)
        raw = raw + b"\x00" * (pad_to - len(raw))
    path.write_bytes(raw)
    return path


def audit_payload(glb_sha: str) -> dict:
    return {
        "schema": 1,
        "blender_version": "4.2.23 LTS",
        "scene": {"domain": "architectural_sculpture", "units": "m", "seed": 20261210},
        "mesh": {
            "objects": 3,
            "vertices": 6800,
            "triangles": 12536,
            "non_manifold_edges": 0,
            "loose_edges": 0,
            "degenerate_faces": 0,
            "inverted_normals": 0,
        },
        "bbox_world": {"min": [-0.5, -0.5, 0.0], "max": [0.5, 0.5, 1.2]},
        "materials": [
            {
                "name": "frosted_glass",
                "transmission": 1.0,
                "ior": 1.52,
                "roughness": 0.08,
                "metallic": 0.0,
            }
        ],
        "textures": [{"name": "orm", "width": 1024, "height": 1024}],
        "render": {
            "engine": "CYCLES",
            "device": "CUDA",
            "denoiser": "OPENIMAGEDENOISE",
            "samples": 64,
            "resolution": [768, 576],
            "seconds": 13.7,
        },
        "vram": {"peak_mib": 423, "after_mib": 142},
        "glb": {
            "bytes": 39000,
            "draco": True,
            "extensions_used": ["KHR_draco_mesh_compression"],
        },
        "sha256": {"glb": glb_sha},
    }


class Scene:
    """GLB + 봉인 sidecar + 렌더 4장 + 히어로 한 벌."""

    def __init__(self, root: Path, **glb_kwargs):
        self.root = root
        self.glb = make_glb(root / "scene.glb", **glb_kwargs)
        self.audit = audit_payload(artifacts.sha256_file(self.glb))
        self.renders = {
            view: make_render(root / f"{view}.png", VIEW_SIZE)
            for view in scene3d_audit.DEFAULT_VIEWS
        }
        self.hero = make_render(root / "hero.png", HERO_SIZE)

    def evaluate(self, **kwargs):
        params = {
            "audit": self.audit,
            "glb": self.glb,
            "renders": self.renders,
            "hero": self.hero,
            "profile": "hero",
        }
        params.update(kwargs)
        return scene3d_audit.evaluate(**params)

    def reseal(self):
        self.audit["sha256"]["glb"] = artifacts.sha256_file(self.glb)


@pytest.fixture()
def scene(tmp_path) -> Scene:
    return Scene(tmp_path)


def codes(result: scene3d_audit.AuditResult) -> set:
    return {issue.code for issue in result.issues}


def row(result: scene3d_audit.AuditResult, gate: str) -> scene3d_audit.GateRow:
    for item in result.rows:
        if item.gate == gate:
            return item
    raise AssertionError(f"게이트 {gate} 없음: {[r.gate for r in result.rows]}")


# ---------------------------------------------------------------------------
# 1. 기준선
# ---------------------------------------------------------------------------


def test_baseline_passes(scene):
    result = scene.evaluate()
    assert result.ok is True
    assert result.status == "pass"
    assert result.profile == "hero"
    assert "triangles_source=audit.mesh" in result.checks
    assert result.result.name == "scene3d"


def test_baseline_requires_draco_sealed_triangles(scene):
    # Draco GLB이므로 glb.triangles는 None — 봉인된 audit.mesh.triangles(12536)를 쓴다.
    result = scene.evaluate()
    detail = row(result, "glb.triangles").detail
    assert detail["triangles"] == 12536
    assert detail["source"] == "audit.mesh"


def test_uncompressed_glb_triangles_take_glb_value(scene):
    scene.glb = make_glb(scene.root / "plain.glb", draco=False, indices=36)
    scene.reseal()
    scene.audit["mesh"]["triangles"] = 99999  # 봉인값이 틀려도 GLB가 확정한다
    result = scene.evaluate(glb=scene.glb)
    detail = row(result, "glb.triangles").detail
    assert detail["triangles"] == 12
    assert detail["source"] == "glb.indices"
    assert "glb.compression" in codes(result)  # 미압축 자체는 실패


# ---------------------------------------------------------------------------
# 2. 크기 경계
# ---------------------------------------------------------------------------


def test_glb_size_boundary(scene):
    scene.glb = make_glb(scene.root / "exact.glb", pad_to=MAX_BYTES)
    scene.reseal()
    ok = scene.evaluate(glb=scene.glb)
    assert row(ok, "glb.size").ok is True

    scene.glb = make_glb(scene.root / "over.glb", pad_to=MAX_BYTES + 1)
    scene.reseal()
    over = scene.evaluate(glb=scene.glb)
    assert over.ok is False
    assert "glb.size" in codes(over)


def test_recommended_size_is_warning_only(scene):
    scene.glb = make_glb(scene.root / "big.glb", pad_to=4 * 1024 * 1024)
    scene.reseal()
    result = scene.evaluate(glb=scene.glb)
    assert result.ok is True
    assert result.status == "warn"
    assert [
        issue.level for issue in result.issues if issue.code == "glb.size_recommended"
    ] == ["warning"]


# ---------------------------------------------------------------------------
# 3. 삼각면 경계 — 30k/10k
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "profile,value,expected",
    [
        ("hero", 30000, True),
        ("hero", 30001, False),
        ("prop", 10000, True),
        ("prop", 10001, False),
    ],
)
def test_triangle_boundaries(scene, profile, value, expected):
    scene.audit["mesh"]["triangles"] = value
    result = scene.evaluate(profile=profile)
    assert row(result, "glb.triangles").ok is expected


# ---------------------------------------------------------------------------
# 4. 텍스처 — 2048 경계, 외부 uri
# ---------------------------------------------------------------------------


def test_texture_2048_is_warning_not_error(scene):
    scene.glb = make_glb(scene.root / "tex2k.glb", texture=2048)
    scene.reseal()
    result = scene.evaluate(glb=scene.glb)
    assert result.ok is True
    assert result.status == "warn"
    assert row(result, "glb.texture_dimension").ok is True
    assert row(result, "glb.texture_small").ok is False


def test_texture_over_2048_fails(scene):
    scene.glb = make_glb(scene.root / "tex_over.glb", texture=2049)
    scene.reseal()
    result = scene.evaluate(glb=scene.glb)
    assert result.ok is False
    assert "glb.texture_dimension" in codes(result)


def test_external_uri_fails(scene):
    scene.glb = make_glb(scene.root / "uri.glb", external_uri=True)
    scene.reseal()
    result = scene.evaluate(glb=scene.glb)
    assert "glb.external_uri" in codes(result)


# ---------------------------------------------------------------------------
# 5. 카메라·조명·압축
# ---------------------------------------------------------------------------


def test_camera_and_light_are_rejected(scene):
    scene.glb = make_glb(scene.root / "cam.glb", cameras=True, lights=True)
    scene.reseal()
    result = scene.evaluate(glb=scene.glb)
    assert "glb.no_camera_no_light" in codes(result)
    detail = row(result, "glb.no_camera_no_light").detail
    assert detail == {"cameras": True, "lights": True}


# ---------------------------------------------------------------------------
# 6. 봉인 sidecar — "확인 불가"를 통과로 바꾸지 않는다
# ---------------------------------------------------------------------------


def test_audit_hash_mismatch_fails(scene):
    scene.audit["sha256"]["glb"] = "0" * 64
    result = scene.evaluate()
    assert result.ok is False
    assert "mesh.audit_binding" in codes(result)


def test_missing_audit_sidecar_fails(scene):
    result = scene.evaluate(audit=None)
    assert result.ok is False
    assert "mesh.audit_binding" in codes(result)
    assert "mesh.non_manifold" in codes(result)
    # 삼각면은 GLB/사이드카 둘 다 없으므로 None이지 통과가 아니다.
    assert row(result, "glb.triangles").ok is False


def test_audit_without_hash_fails(scene):
    scene.audit.pop("sha256")
    result = scene.evaluate()
    assert "mesh.audit_binding" in codes(result)


# ---------------------------------------------------------------------------
# 7. 토폴로지
# ---------------------------------------------------------------------------


def test_non_manifold_and_loose_degenerate_fail(scene):
    scene.audit["mesh"]["non_manifold_edges"] = 1
    scene.audit["mesh"]["loose_edges"] = 2
    scene.audit["mesh"]["degenerate_faces"] = 3
    result = scene.evaluate()
    assert "mesh.non_manifold" in codes(result)
    assert "mesh.loose_or_degenerate" in codes(result)


# ---------------------------------------------------------------------------
# 8. 접지
# ---------------------------------------------------------------------------


def test_grounding_fails_when_off_floor(scene):
    scene.audit["bbox_world"]["min"] = [-0.5, -0.5, -0.4]
    result = scene.evaluate()
    assert "ground.z_min" in codes(result)


def test_floating_mode_exempts_grounding(scene):
    scene.audit["bbox_world"]["min"] = [-0.5, -0.5, -0.4]
    result = scene.evaluate(ground_mode="floating")
    assert "ground.z_min" not in codes(result)
    assert result.ok is True


# ---------------------------------------------------------------------------
# 9. 렌더
# ---------------------------------------------------------------------------


def test_missing_render_view_fails(scene):
    scene.renders.pop("top")
    result = scene.evaluate(renders=dict(scene.renders))
    assert "render.views" in codes(result)
    assert row(result, "render.views").detail == {"missing": ["top"]}


def test_wrong_render_size_fails(scene):
    scene.renders["side"] = make_render(scene.root / "side_bad.png", (768, 577))
    result = scene.evaluate(renders=dict(scene.renders))
    assert "render.view_size" in codes(result)


def test_blank_render_fails(scene):
    blank = scene.root / "blank.png"
    Image.new("RGB", VIEW_SIZE, (255, 255, 255)).save(blank)
    scene.renders["front"] = blank
    result = scene.evaluate(renders=dict(scene.renders))
    assert "render.not_blank" in codes(result)


def test_missing_hero_fails_and_can_be_exempted(scene):
    result = scene.evaluate(hero=None)
    assert "render.hero" in codes(result)
    exempt = scene.evaluate(hero=None, require_hero=False)
    assert "render.hero" not in codes(exempt)
    assert row(exempt, "render.hero").detail == "exempt(stage1-3)"


def test_hero_wrong_size_fails(scene):
    scene.hero = make_render(scene.root / "hero_small.png", (768, 576))
    result = scene.evaluate(hero=scene.hero)
    assert "render.hero" in codes(result)


# ---------------------------------------------------------------------------
# 10. 재질·출처 경고
# ---------------------------------------------------------------------------


def test_transmission_without_ior_is_warning(scene):
    scene.audit["materials"] = [{"name": "glass", "transmission": 1.0, "ior": None}]
    result = scene.evaluate()
    assert result.ok is True
    assert "material.transmission" in codes(result)
    assert result.status == "warn"


def test_transmission_ior_out_of_range_is_warning(scene):
    scene.audit["materials"] = [{"name": "glass", "transmission": 1.0, "ior": 2.4}]
    result = scene.evaluate()
    assert "material.transmission" in codes(result)


def test_missing_provenance_is_warning(scene):
    scene.audit["render"].pop("samples")
    result = scene.evaluate()
    assert result.ok is True
    assert "provenance" in codes(result)
    assert row(result, "provenance").detail == {"missing": ["samples"]}


# ---------------------------------------------------------------------------
# 11. 결정론 · manifest
# ---------------------------------------------------------------------------


def test_manifest_gates_are_ordered_and_deterministic(scene):
    first = scene.evaluate().to_manifest_gates()
    second = scene.evaluate().to_manifest_gates()
    assert first == second
    assert [item["gate"] for item in first][:3] == [
        "glb.size",
        "glb.size_recommended",
        "glb.triangles",
    ]
    for item in first:
        assert set(item) == {"gate", "level", "ok", "detail"}
    assert json.dumps(first)  # 직렬화 가능


def test_unknown_profile_raises(scene):
    with pytest.raises(scene3d_audit.Scene3DAuditError):
        scene.evaluate(profile="nope")


def test_load_gates_matches_config():
    gates = scene3d_audit.load_gates()
    assert gates["profiles"]["hero"]["max_bytes"] == 5242880
    assert gates["render"]["view_size"] == [768, 576]


def test_result_to_dict_roundtrip(scene):
    payload = scene.evaluate().to_dict()
    assert payload["status"] == "pass"
    assert payload["ok"] is True
    assert "gates" in payload
