"""glb_audit 단위 테스트 — 합성 GLB만 쓴다(Blender·GPU·네트워크 0).

검증 축:
1. GLB v2 헤더/청크 파싱과 손상 파일 거부(`GlbParseError`).
2. 비압축 GLB에서만 삼각면 수를 계산한다(인덱스/ POSITION).
3. Draco/Meshopt는 `triangles=None` · `triangles_source="unknown"` — 정점 수를
   삼각면으로 오독하지 않는다.
4. PNG/JPEG/WebP/KTX2 내장 이미지 해상도, 외부 `uri` 노출, 카메라/조명 탐지.
5. `glb_sha256`은 `core/artifacts.sha256_file`과 동일하다.
"""

from __future__ import annotations

import hashlib
import io
import json
import struct

import pytest
from PIL import Image

from graphs.adapters import glb_audit

JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942


# ---------------------------------------------------------------------------
# 합성 GLB 빌더 (다른 테스트가 재사용한다)
# ---------------------------------------------------------------------------


def png_bytes(width: int, height: int, color=(90, 120, 150)) -> bytes:
    image = Image.new("RGB", (width, height), color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def build_glb(document: dict, binary: bytes = b"") -> bytes:
    """GLB v2 바이너리를 조립한다(4바이트 정렬 패딩 포함)."""
    json_bytes = json.dumps(document, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * ((4 - len(json_bytes) % 4) % 4)
    binary_bytes = binary + b"\x00" * ((4 - len(binary) % 4) % 4)
    chunks = struct.pack("<II", len(json_bytes), JSON_CHUNK) + json_bytes
    chunks += struct.pack("<II", len(binary_bytes), BIN_CHUNK) + binary_bytes
    header = struct.pack("<4sII", b"glTF", 2, 12 + len(chunks))
    return header + chunks


def write_glb(path, document: dict, binary: bytes = b""):
    path.write_bytes(build_glb(document, binary))
    return path


def mesh_document(
    *,
    indices: int | None = 36,
    vertices: int = 12,
    vertex_bytes: bytes = b"\x00" * 144,
    index_bytes: bytes = b"\x00" * 72,
    mode: int = 4,
    draco: bool = False,
    meshopt: bool = False,
    cameras: bool = False,
    lights: bool = False,
    nodes: list | None = None,
) -> tuple[dict, bytes]:
    """메시 하나짜리 문서를 만든다. accessors는 [POSITION, (indices)] 순서."""
    accessors = [
        {
            "bufferView": 0,
            "componentType": 5126,
            "count": vertices,
            "type": "VEC3",
            "min": [-0.5, -0.5, 0.0],
            "max": [0.5, 0.5, 1.2],
        }
    ]
    primitive: dict = {"attributes": {"POSITION": 0}, "mode": mode}
    binary = vertex_bytes
    buffer_views = [{"buffer": 0, "byteOffset": 0, "byteLength": len(vertex_bytes)}]
    if indices is not None:
        accessors.append(
            {
                "bufferView": 1,
                "componentType": 5123,
                "count": indices,
                "type": "SCALAR",
            }
        )
        primitive["indices"] = 1
        buffer_views.append(
            {
                "buffer": 0,
                "byteOffset": len(vertex_bytes),
                "byteLength": len(index_bytes),
            }
        )
        binary = vertex_bytes + index_bytes
    document: dict = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
        "meshes": [{"primitives": [primitive]}],
    }
    if nodes is not None:
        document["nodes"] = nodes
    if draco:
        document["extensionsUsed"] = ["KHR_draco_mesh_compression"]
        document["extensionsRequired"] = ["KHR_draco_mesh_compression"]
        primitive["extensions"] = {
            "KHR_draco_mesh_compression": {
                "bufferView": 0,
                "attributes": {"POSITION": 0},
            }
        }
    if meshopt:
        document["extensionsUsed"] = ["EXT_meshopt_compression"]
        document["extensionsRequired"] = ["EXT_meshopt_compression"]
    if cameras:
        document["cameras"] = [{"type": "perspective"}]
    if lights:
        document.setdefault("extensionsUsed", []).append("KHR_lights_punctual")
        document["extensions"] = {"KHR_lights_punctual": {"lights": []}}
    return document, binary


def image_document(payload: bytes, *, mime: str = "image/png") -> tuple[dict, bytes]:
    document = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(payload)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(payload)}],
        "images": [{"name": "albedo", "bufferView": 0, "mimeType": mime}],
        "meshes": [],
    }
    return document, payload


# ---------------------------------------------------------------------------
# 1. 헤더·청크 파싱
# ---------------------------------------------------------------------------


def test_inspect_reads_header_and_counts(tmp_path):
    document, binary = mesh_document(indices=36, vertices=12)
    path = write_glb(tmp_path / "mini.glb", document, binary)
    info = glb_audit.inspect(path)
    assert info.version == 2
    assert info.bytes == path.stat().st_size
    assert info.meshes == 1
    assert info.accessors == 2
    assert info.glb_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_inspect_rejects_bad_magic_and_truncation(tmp_path):
    bad = tmp_path / "bad.glb"
    bad.write_bytes(b"nope" + b"\x00" * 32)
    with pytest.raises(glb_audit.GlbParseError):
        glb_audit.inspect(bad)

    document, binary = mesh_document()
    raw = build_glb(document, binary)
    truncated = tmp_path / "truncated.glb"
    truncated.write_bytes(raw[:10])
    with pytest.raises(glb_audit.GlbParseError):
        glb_audit.inspect(truncated)


def test_inspect_missing_file_raises(tmp_path):
    with pytest.raises(glb_audit.GlbParseError):
        glb_audit.inspect(tmp_path / "missing.glb")


# ---------------------------------------------------------------------------
# 2. 비압축 삼각면 수
# ---------------------------------------------------------------------------


def test_triangles_from_indices(tmp_path):
    document, binary = mesh_document(indices=36, vertices=12)
    info = glb_audit.inspect(write_glb(tmp_path / "a.glb", document, binary))
    assert info.triangles == 12
    assert info.triangles_source == "indices"
    assert info.vertices == 12


def test_triangles_from_position_when_no_indices(tmp_path):
    document, binary = mesh_document(indices=None, vertices=9)
    info = glb_audit.inspect(write_glb(tmp_path / "b.glb", document, binary))
    assert info.triangles == 3
    assert info.triangles_source == "position"


def test_non_triangle_mode_is_not_counted_as_triangle(tmp_path):
    document, binary = mesh_document(indices=36, mode=1)
    info = glb_audit.inspect(write_glb(tmp_path / "c.glb", document, binary))
    assert info.triangles == 0
    assert info.triangles_source == "none"


# ---------------------------------------------------------------------------
# 3. 압축 — 정점 수를 삼각면으로 오독하지 않는다
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["draco", "meshopt"])
def test_compressed_glb_has_unknown_triangles(tmp_path, kind):
    document, binary = mesh_document(indices=36, vertices=12, **{kind: True})
    info = glb_audit.inspect(write_glb(tmp_path / f"{kind}.glb", document, binary))
    assert info.triangles is None
    assert info.triangles_source == "unknown"
    assert info.compressed is True


def test_compression_helpers(tmp_path):
    document, binary = mesh_document(draco=True)
    info = glb_audit.inspect(write_glb(tmp_path / "draco.glb", document, binary))
    assert glb_audit.draco_compressed(info) is True
    assert glb_audit.meshopt_compressed(info) is False
    assert glb_audit.compression_extensions(info) == (glb_audit.DRACO,)


# ---------------------------------------------------------------------------
# 4. 내장 이미지 — MIME·해상도·외부 uri
# ---------------------------------------------------------------------------


def test_embedded_png_dimensions(tmp_path):
    payload = png_bytes(320, 240)
    document, binary = image_document(payload)
    info = glb_audit.inspect(write_glb(tmp_path / "png.glb", document, binary))
    assert info.images[0]["mime"] == "image/png"
    assert (info.images[0]["width"], info.images[0]["height"]) == (320, 240)
    assert info.images[0]["uri"] is None


def test_external_uri_is_exposed(tmp_path):
    document = {
        "asset": {"version": "2.0"},
        "images": [{"name": "outside", "uri": "https://example.com/a.png"}],
        "meshes": [],
    }
    info = glb_audit.inspect(write_glb(tmp_path / "uri.glb", document))
    assert info.images[0]["uri"] == "https://example.com/a.png"
    assert info.images[0]["width"] is None


def test_jpeg_header_dimensions():
    def jpeg_header(width: int, height: int) -> bytes:
        return (
            b"\xff\xd8"
            + b"\xff\xc0"
            + struct.pack(">H", 17)
            + b"\x08"
            + struct.pack(">HH", height, width)
            + b"\x03"
            + b"\x00" * 9
        )

    info = glb_audit.image_info(jpeg_header(640, 480))
    assert info is not None
    assert (info["mime"], info["width"], info["height"]) == ("image/jpeg", 640, 480)


def test_webp_vp8x_dimensions():
    header = (
        b"RIFF"
        + struct.pack("<I", 30)
        + b"WEBP"
        + b"VP8X"
        + struct.pack("<I", 10)
        + b"\x00" * 4
        + (1024 - 1).to_bytes(3, "little")
        + (768 - 1).to_bytes(3, "little")
    )
    info = glb_audit.image_info(header)
    assert info is not None
    assert (info["mime"], info["width"], info["height"]) == ("image/webp", 1024, 768)


def test_ktx2_dimensions():
    header = (
        b"\xabKTX 20\xbb\r\n\x1a\n"
        + struct.pack("<II", 0, 1)
        + struct.pack("<II", 2048, 2048)
    )
    info = glb_audit.image_info(header)
    assert info is not None
    assert (info["mime"], info["width"], info["height"]) == ("image/ktx2", 2048, 2048)


def test_unknown_image_bytes_return_none():
    assert glb_audit.image_info(b"not an image") is None


# ---------------------------------------------------------------------------
# 5. 카메라·조명
# ---------------------------------------------------------------------------


def test_cameras_and_lights_detected(tmp_path):
    document, binary = mesh_document(cameras=True, lights=True)
    info = glb_audit.inspect(write_glb(tmp_path / "cl.glb", document, binary))
    assert info.has_cameras is True
    assert info.has_lights is True


# ---------------------------------------------------------------------------
# 6. bbox — 단일 루트/항등 변환일 때만 accessor min을 쓴다
# ---------------------------------------------------------------------------


def test_bbox_min_without_transforms(tmp_path):
    document, binary = mesh_document()
    info = glb_audit.inspect(write_glb(tmp_path / "bbox.glb", document, binary))
    assert info.bbox_min == (-0.5, -0.5, 0.0)


def test_bbox_min_none_when_nodes_have_transforms(tmp_path):
    document, binary = mesh_document(nodes=[{"translation": [0, 0, 2]}])
    info = glb_audit.inspect(write_glb(tmp_path / "bbox2.glb", document, binary))
    assert info.bbox_min is None


def test_glb_info_to_dict_is_json_serialisable(tmp_path):
    document, binary = mesh_document(draco=True, cameras=True)
    info = glb_audit.inspect(write_glb(tmp_path / "dict.glb", document, binary))
    payload = json.loads(json.dumps(info.to_dict()))
    assert payload["triangles"] is None
    assert payload["has_cameras"] is True
