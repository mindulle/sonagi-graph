"""glb_audit — GLB v2를 표준 라이브러리만으로 감사한다 (GRAPH-171).

CI에는 Blender도 GPU도 없다. 그래서 **GLB 파일 자체로 확정 가능한 것**만 여기서
판정하고, 확정 불가능한 것은 `None`/`unknown`으로 남겨 게이트가 봉인된
`audit.json` 사이드카를 쓰게 한다.

| 항목 | GLB만으로 | 비고 |
| --- | --- | --- |
| 파일 크기 | 확정 | `Path.stat().st_size` |
| Draco/Meshopt | 확정 | `extensionsUsed`/`extensionsRequired` |
| 내장 텍스처 해상도 | 확정 | PNG IHDR · JPEG SOF · WebP · KTX2 헤더 |
| 외부 `images[].uri` | 확정 | 웹 배포는 자체 포함이어야 한다 |
| 카메라·조명 포함 | 확정 | `cameras` 키 / `KHR_lights_punctual` |
| 삼각면 수 | **비압축만** | Draco/Meshopt는 인덱스가 압축돼 계산 불가 |
| non-manifold·접지 | **불가** | Blender `audit.json` 정본(sha 봉인) |

**금지**: Draco GLB에서 `POSITION.count // 3`으로 삼각면을 계산하는 것. 그 값은
정점 수라 삼각면을 과소평가한다. 압축이면 `triangles=None`,
`triangles_source="unknown"`이다.

사용::

    from graphs.adapters import glb_audit

    info = glb_audit.inspect(Path("out/scene.glb"))
    info.triangles, info.triangles_source, info.extensions_used
    glb_audit.draco_compressed(info)   # True/False
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from graphs.core import artifacts

MAGIC = b"glTF"
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942
DRACO = "KHR_draco_mesh_compression"
MESHOPT = "EXT_meshopt_compression"
LIGHTS = "KHR_lights_punctual"
TRANSMISSION = "KHR_materials_transmission"

#: glTF primitive mode. 4 = TRIANGLES.
MODE_TRIANGLES = 4

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
KTX2_SIGNATURE = b"\xabKTX 20\xbb\r\n\x1a\n"
_JPEG_SOF = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


class GlbParseError(ValueError):
    """GLB v2가 아니거나 잘렸다. 게이트 실패이지 조용한 통과가 아니다."""


@dataclass(frozen=True)
class GlbInfo:
    """GLB 한 파일의 오프라인 감사 결과. 이미지 항목은 dict로 남긴다."""

    bytes: int
    version: int
    extensions_used: Tuple[str, ...]
    extensions_required: Tuple[str, ...]
    triangles: Optional[int]
    triangles_source: str
    vertices: Optional[int]
    meshes: int
    images: Tuple[Dict[str, Any], ...]
    accessors: int
    has_cameras: bool
    has_lights: bool
    bbox_min: Optional[Tuple[float, ...]]
    glb_sha256: str

    @property
    def compressed(self) -> bool:
        return DRACO in self.extensions_used or MESHOPT in self.extensions_used

    def to_dict(self) -> Dict[str, Any]:
        return {
            "bytes": self.bytes,
            "version": self.version,
            "extensions_used": list(self.extensions_used),
            "extensions_required": list(self.extensions_required),
            "triangles": self.triangles,
            "triangles_source": self.triangles_source,
            "vertices": self.vertices,
            "meshes": self.meshes,
            "images": [dict(image) for image in self.images],
            "accessors": self.accessors,
            "has_cameras": self.has_cameras,
            "has_lights": self.has_lights,
            "bbox_min": list(self.bbox_min) if self.bbox_min is not None else None,
            "glb_sha256": self.glb_sha256,
        }


def _read_chunks(raw: bytes) -> Tuple[Dict[str, Any], bytes]:
    if len(raw) < 12:
        raise GlbParseError(f"GLB 헤더가 12바이트보다 짧다: {len(raw)}")
    magic, version, declared = struct.unpack("<4sII", raw[:12])
    if magic != MAGIC:
        raise GlbParseError(f"GLB 매직이 아니다: {magic!r}")
    if version != 2:
        raise GlbParseError(f"GLB v2만 지원한다(받은 버전 {version})")
    if declared > len(raw):
        raise GlbParseError(f"선언 길이 {declared} > 실제 {len(raw)} — 파일이 잘렸다")
    document: Optional[Dict[str, Any]] = None
    binary = b""
    offset = 12
    end = min(declared, len(raw))
    while offset + 8 <= end:
        chunk_len, chunk_type = struct.unpack("<II", raw[offset : offset + 8])
        data_start = offset + 8
        data_end = data_start + chunk_len
        if data_end > end:
            raise GlbParseError(
                f"청크 경계 초과: type=0x{chunk_type:08X} len={chunk_len}"
            )
        data = raw[data_start:data_end]
        if chunk_type == CHUNK_JSON and document is None:
            try:
                document = json.loads(data.decode("utf-8").rstrip("\x00 "))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise GlbParseError(f"JSON 청크 해석 실패: {exc}") from exc
        elif chunk_type == CHUNK_BIN and not binary:
            binary = data
        offset = data_end
    if document is None:
        raise GlbParseError("JSON 청크가 없다")
    return document, binary


def _png_info(data: bytes) -> Optional[Dict[str, Any]]:
    if not data.startswith(PNG_SIGNATURE) or len(data) < 24:
        return None
    width, height = struct.unpack(">II", data[16:24])
    return {"mime": "image/png", "width": width, "height": height}


def _jpeg_info(data: bytes) -> Optional[Dict[str, Any]]:
    if not data.startswith(b"\xff\xd8"):
        return None
    index = 2
    while index + 4 <= len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
            index += 1 if marker == 0xFF else 2
            continue
        segment_len = struct.unpack(">H", data[index + 2 : index + 4])[0]
        if marker in _JPEG_SOF:
            if index + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[index + 5 : index + 9])
            return {"mime": "image/jpeg", "width": width, "height": height}
        index += 2 + segment_len
    return None


def _webp_info(data: bytes) -> Optional[Dict[str, Any]]:
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    kind = data[12:16]
    if kind == b"VP8X":
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return {"mime": "image/webp", "width": width, "height": height}
    if kind == b"VP8L":
        bits = data[21:25]
        width = 1 + (((bits[1] & 0x3F) << 8) | bits[0])
        height = 1 + (
            ((bits[3] & 0x0F) << 10) | (bits[2] << 2) | ((bits[1] & 0xC0) >> 6)
        )
        return {"mime": "image/webp", "width": width, "height": height}
    if kind == b"VP8 ":
        if data[23:26] != b"\x9d\x01\x2a":
            return None
        width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        return {"mime": "image/webp", "width": width, "height": height}
    return None


def _ktx2_info(data: bytes) -> Optional[Dict[str, Any]]:
    if not data.startswith(KTX2_SIGNATURE) or len(data) < 28:
        return None
    # 12바이트 식별자 + vkFormat(12) + typeSize(16) + pixelWidth(20) + pixelHeight(24)
    width, height = struct.unpack("<II", data[20:28])
    return {"mime": "image/ktx2", "width": width, "height": height}


def image_info(data: bytes) -> Optional[Dict[str, Any]]:
    """이미지 바이트에서 MIME·해상도를 읽는다. 모르면 `None`."""
    for reader in (_png_info, _jpeg_info, _webp_info, _ktx2_info):
        info = reader(data)
        if info is not None:
            return info
    return None


def _image_entries(
    document: Dict[str, Any], binary: bytes
) -> Tuple[Dict[str, Any], ...]:
    views = document.get("bufferViews") or []
    entries = []
    for index, image in enumerate(document.get("images") or []):
        entry: Dict[str, Any] = {
            "name": str(image.get("name") or f"image_{index}"),
            "mime": image.get("mimeType"),
            "width": None,
            "height": None,
            "uri": image.get("uri"),
        }
        if entry["uri"] is not None:
            entries.append(entry)
            continue
        view_index = image.get("bufferView")
        if not isinstance(view_index, int) or not (0 <= view_index < len(views)):
            entries.append(entry)
            continue
        view = views[view_index]
        start = int(view.get("byteOffset") or 0)
        length = int(view.get("byteLength") or 0)
        start = max(start, 0)
        payload = binary[start : start + length] if length else b""
        sniffed = image_info(payload)
        if sniffed is not None:
            entry["mime"] = entry["mime"] or sniffed["mime"]
            entry["width"] = sniffed["width"]
            entry["height"] = sniffed["height"]
        entries.append(entry)
    return tuple(entries)


def _node_transforms(document: Dict[str, Any]) -> bool:
    """노드에 변환이 하나라도 있으면 월드 bbox를 GLB만으로 확정할 수 없다."""
    for node in document.get("nodes") or []:
        for key in ("matrix", "translation", "rotation", "scale"):
            if key in node:
                return True
    return False


def _triangles(document: Dict[str, Any]) -> Tuple[Optional[int], str, Optional[int]]:
    accessors = document.get("accessors") or []
    compressed = any(
        name in (document.get("extensionsUsed") or [])
        or name in (document.get("extensionsRequired") or [])
        for name in (DRACO, MESHOPT)
    )

    def count(index: Any) -> Optional[int]:
        if not isinstance(index, int) or not (0 <= index < len(accessors)):
            return None
        value = accessors[index].get("count")
        return int(value) if isinstance(value, int) else None

    total = 0
    vertices = 0
    from_indices = 0
    from_position = 0
    for mesh in document.get("meshes") or []:
        for primitive in mesh.get("primitives") or []:
            if compressed:
                continue
            if int(primitive.get("mode", MODE_TRIANGLES)) != MODE_TRIANGLES:
                continue
            position_index = (primitive.get("attributes") or {}).get("POSITION")
            position_count = count(position_index)
            if position_count is not None:
                vertices += position_count
            indices = primitive.get("indices")
            if indices is not None:
                index_count = count(indices)
                if index_count is None:
                    continue
                total += index_count // 3
                from_indices += index_count // 3
            elif position_count is not None:
                total += position_count // 3
                from_position += position_count // 3
    if compressed:
        return None, "unknown", (vertices or None)
    if total == 0:
        return 0, "none", (vertices or None)
    if from_position and not from_indices:
        return total, "position", vertices
    if from_position and from_indices:
        return total, "mixed", vertices
    return total, "indices", vertices


def _bbox_min(document: Dict[str, Any]) -> Optional[Tuple[float, ...]]:
    if _node_transforms(document):
        return None
    accessors = document.get("accessors") or []
    found: Optional[list[float]] = None
    for mesh in document.get("meshes") or []:
        for primitive in mesh.get("primitives") or []:
            index = (primitive.get("attributes") or {}).get("POSITION")
            if not isinstance(index, int) or not (0 <= index < len(accessors)):
                continue
            minimum = accessors[index].get("min")
            if not isinstance(minimum, list) or not minimum:
                continue
            values = [float(value) for value in minimum]
            if found is None:
                found = values
            else:
                found = [min(a, b) for a, b in zip(found, values)]
    return tuple(found) if found else None


def inspect(path: Path) -> GlbInfo:
    """GLB v2를 파싱한다. 실패는 `GlbParseError`(게이트 실패)."""
    path = Path(path)
    if not path.is_file():
        raise GlbParseError(f"GLB 파일이 없다: {path}")
    raw = path.read_bytes()
    document, binary = _read_chunks(raw)
    triangles, source, vertices = _triangles(document)
    images = _image_entries(document, binary)
    used = tuple(str(name) for name in (document.get("extensionsUsed") or []))
    required = tuple(str(name) for name in (document.get("extensionsRequired") or []))
    extensions_root = document.get("extensions") or {}
    return GlbInfo(
        bytes=len(raw),
        version=2,
        extensions_used=used,
        extensions_required=required,
        triangles=triangles,
        triangles_source=source,
        vertices=vertices,
        meshes=len(document.get("meshes") or []),
        images=images,
        accessors=len(document.get("accessors") or []),
        has_cameras=bool(document.get("cameras")),
        has_lights=bool(LIGHTS in used or LIGHTS in extensions_root),
        bbox_min=_bbox_min(document),
        glb_sha256=artifacts.sha256_file(path),
    )


def draco_compressed(info: GlbInfo) -> bool:
    return DRACO in info.extensions_used or DRACO in info.extensions_required


def meshopt_compressed(info: GlbInfo) -> bool:
    return MESHOPT in info.extensions_used or MESHOPT in info.extensions_required


def compression_extensions(info: GlbInfo) -> Tuple[str, ...]:
    names = [name for name in (DRACO, MESHOPT) if name in info.extensions_used]
    return tuple(names)


__all__ = [
    "DRACO",
    "GlbInfo",
    "GlbParseError",
    "LIGHTS",
    "MESHOPT",
    "TRANSMISSION",
    "compression_extensions",
    "draco_compressed",
    "image_info",
    "inspect",
    "meshopt_compressed",
]
