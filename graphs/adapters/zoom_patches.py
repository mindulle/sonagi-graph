"""zoom_patches — 라이브 감사 좌표 → 원본 해상도 확대 크롭 패치 (P2a / #159).

`scripts/live_design_audit.py`가 남긴 `dom_audit`의 좌표(`regions`)를 읽어
PIL로 **네이티브 해상도** 크롭 PNG를 만든다. VLM에 "어디를 봐야 하는지"를
픽셀로 보여 주는 것이 목적이며, 확대 패치는 **확정 결함이 아니라 측정된 결함
후보**다(라벨 문구도 그렇게 쓴다).

설계 경계:

- `graphs/**`는 프로세스를 직접 실행하지 않는다(`scripts/check_graph_rules.py`).
  이 모듈은 PIL만 쓰며 `subprocess`·Playwright가 없다.
- 좌표는 감사 스크립트가 기록한 **문서 좌표계 CSS px**(`rect.top + scrollY`)다.
  네이티브 PNG는 `device_px = round(css_px * dpr)`로 자른다.
  `space="viewport"`인 region은 `y + scrollY`로 보정한다.
- 하드 상한은 `design_critique_graph`와 같은 값이다:
  `MAX_IMAGE_BYTES = 8MB`, `MAX_IMAGES_PER_CANDIDATE = 4`, 패치 `3장`.

사용::

    from graphs.adapters import zoom_patches

    regions = zoom_patches.regions_from_audit(dom_audit, max_patches=3)
    patches = zoom_patches.patches_from_audit(dom_audit, out_dir, max_patches=3)
    candidate = zoom_patches.attach_zoom_patches(candidate, patches, full_png=png)
    zoom_patches.patch_digest(patches)
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from PIL import Image

#: 후보당 이미지 하드 상한(`design_critique_graph.MAX_IMAGES_PER_CANDIDATE`와 동일).
MAX_IMAGES_PER_CANDIDATE = 4
#: data URI로 넣을 수 있는 최대 이미지 크기(8MB).
MAX_IMAGE_BYTES = 8 * 1024 * 1024
#: 기본 확대 패치 수 상한.
MAX_PATCHES = 3
#: 크롭 여백(네이티브 px).
DEFAULT_MARGIN = 24
#: 크롭 최소 크기(네이티브 px).
DEFAULT_MIN_SIZE = 48

#: kind 우선순위. dict 삽입 순서가 곧 우선순위다.
KIND_PRIORITY: Dict[str, int] = {
    "text_overlap": 0,
    "scrim_contrast": 1,
    "small_target": 2,
    "micro_text": 3,
    "broken_image": 4,
    "clipping": 5,
}
REGION_KINDS: Tuple[str, ...] = tuple(KIND_PRIORITY)

#: IoU가 이 값 이상이면 같은 결함으로 보고 큰 rect만 남긴다.
DEDUPE_IOU = 0.6


def _slug(value: Any) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_-]+", "_", str(value or "").strip()).strip("_")
    return cleaned or "page"


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and not math.isnan(float(value)):
        return int(round(float(value)))
    return None


def _rect_of(item: Mapping[str, Any]) -> Optional[Tuple[int, int, int, int]]:
    """region/dict에서 (x, y, w, h)를 꺼낸다. `rect` 하위 dict도 허용한다."""
    rect = item.get("rect")
    source: Mapping[str, Any] = rect if isinstance(rect, Mapping) else item
    x = _as_int(source.get("x", source.get("left")))
    y = _as_int(source.get("y", source.get("top")))
    w = _as_int(source.get("w", source.get("width")))
    h = _as_int(source.get("h", source.get("height")))
    if None in (x, y, w, h):
        return None
    if w <= 0 and h <= 0:
        return None
    return x, y, w, h


def _document_box(
    region: Mapping[str, Any], fallback_scroll_y: Optional[float] = None
) -> Optional[Tuple[int, int, int, int]]:
    """region을 문서 좌표계 CSS px로 정규화한다.

    감사 스크립트는 문서 좌표(`rect.top + scrollY`)를 기록하므로 기본은 그대로 쓴다.
    `space="viewport"`인 입력은 `y + scrollY`로 보정한다(수동/구버전 dict 호환).
    """
    box = _rect_of(region)
    if box is None:
        return None
    x, y, w, h = box
    if str(region.get("space") or "document") == "viewport":
        raw_scroll = region.get("scrollY", fallback_scroll_y)
        scroll = _as_int(raw_scroll) or 0
        y += scroll
    return x, y, w, h


def _iou(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _entries(dom_audit: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    raw = dom_audit.get("entries") if isinstance(dom_audit, Mapping) else None
    if isinstance(raw, list):
        return [e for e in raw if isinstance(e, Mapping)]
    return [dom_audit] if isinstance(dom_audit, Mapping) and dom_audit else []


def _derive_regions(entry: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """`regions`가 없는 구버전 `dom_audit`에서 좌표를 복원한다(하위 호환)."""
    derived: List[Dict[str, Any]] = []

    for item in entry.get("overlaps") or []:
        if not isinstance(item, Mapping):
            continue
        rect = item.get("rect")
        if not isinstance(rect, Mapping):
            rect = None
            a_rect = item.get("aRect")
            b_rect = item.get("bRect")
            if isinstance(a_rect, Mapping) and isinstance(b_rect, Mapping):
                ax, ay = _as_int(a_rect.get("x")) or 0, _as_int(a_rect.get("y")) or 0
                bx, by = _as_int(b_rect.get("x")) or 0, _as_int(b_rect.get("y")) or 0
                right = max(
                    ax + (_as_int(a_rect.get("w")) or 0),
                    bx + (_as_int(b_rect.get("w")) or 0),
                )
                bottom = max(
                    ay + (_as_int(a_rect.get("h")) or 0),
                    by + (_as_int(b_rect.get("h")) or 0),
                )
                rect = {"x": min(ax, bx), "y": min(ay, by), "w": right, "h": bottom}
        if rect is None:
            continue
        derived.append(
            {
                "kind": "text_overlap",
                "rect": rect,
                "text": f"{item.get('a', '')} × {item.get('b', '')}",
                "ref": "overlaps",
            }
        )

    for item in entry.get("scrimContrastFailures") or []:
        if isinstance(item, Mapping):
            derived.append(
                {
                    "kind": "scrim_contrast",
                    "rect": item.get("rect") or item,
                    "text": item.get("text"),
                    "ref": "scrimContrastFailures",
                }
            )
    for item in entry.get("smallTargets") or []:
        if isinstance(item, Mapping):
            derived.append(
                {
                    "kind": "small_target",
                    "rect": item.get("rect") or item,
                    "text": item.get("text"),
                    "ref": "smallTargets",
                }
            )
    for item in entry.get("smallTextSamples") or []:
        if isinstance(item, Mapping):
            derived.append(
                {
                    "kind": "micro_text",
                    "rect": item.get("rect") or item,
                    "text": item.get("text"),
                    "ref": "smallTextSamples",
                }
            )
    for item in entry.get("brokenImages") or []:
        if isinstance(item, Mapping) and isinstance(item.get("rect"), Mapping):
            derived.append(
                {
                    "kind": "broken_image",
                    "rect": item.get("rect"),
                    "text": item.get("alt") or item.get("src"),
                    "ref": "brokenImages",
                }
            )
    for key in ("clippedContainers", "belowFoldClipped"):
        for item in entry.get(key) or []:
            if isinstance(item, Mapping) and isinstance(item.get("rect"), Mapping):
                derived.append(
                    {
                        "kind": "clipping",
                        "rect": item.get("rect"),
                        "text": item.get("text") or item.get("tag"),
                        "ref": key,
                    }
                )
    return derived


def _entry_dpr(entry: Mapping[str, Any]) -> float:
    for candidate in (entry.get("dpr"), (entry.get("viewport") or {}).get("dpr")):
        if isinstance(candidate, (int, float)) and candidate > 0:
            return float(candidate)
    return 1.0


def regions_from_audit(
    dom_audit: Mapping[str, Any],
    *,
    kinds: Optional[Sequence[str]] = None,
    max_patches: int = MAX_PATCHES,
) -> List[Dict[str, Any]]:
    """`dom_audit`에서 확대 크롭할 region 목록을 결정론으로 고른다.

    - 우선순위: `text_overlap > scrim_contrast > small_target > micro_text >
      broken_image > clipping`
    - 겹치는 region은 IoU >= 0.6이면 큰 것만 남긴다.
    - 정렬: `(priority, y, x, id)`.
    - `kinds`를 주면 그 kind만 고른다.
    """
    allowed = set(kinds) if kinds else set(REGION_KINDS)
    candidates: List[Dict[str, Any]] = []

    for entry in _entries(dom_audit):
        tag = str(entry.get("tag") or entry.get("route") or "page")
        screenshot = entry.get("fullPageScreenshot")
        screenshot = str(screenshot) if screenshot else None
        dpr = _entry_dpr(entry)
        scroll_y = entry.get("scrollY")

        raw_regions = entry.get("regions")
        if isinstance(raw_regions, list) and raw_regions:
            items: List[Mapping[str, Any]] = [
                r for r in raw_regions if isinstance(r, Mapping)
            ]
        else:
            items = _derive_regions(entry)

        for item in items:
            kind = str(item.get("kind") or "")
            if kind not in allowed or kind not in KIND_PRIORITY:
                continue
            box = _document_box(
                item, scroll_y if isinstance(scroll_y, (int, float)) else None
            )
            if box is None:
                continue
            x, y, w, h = box
            region_id = str(item.get("id") or "")
            if not region_id:
                region_id = (
                    f"{kind}-{sum(1 for c in candidates if c['kind'] == kind) + 1}"
                )
            candidates.append(
                {
                    "id": region_id,
                    "kind": kind,
                    "x": x,
                    "y": y,
                    "w": w,
                    "h": h,
                    "text": str(item.get("text") or "")[:48],
                    "ref": str(item.get("ref") or ""),
                    "tag": tag,
                    "scrollY": int(scroll_y)
                    if isinstance(scroll_y, (int, float))
                    else None,
                    "dpr": dpr,
                    "screenshot": screenshot,
                    "space": "document",
                }
            )

    # 같은 결함을 여러 항목이 가리키면 큰 rect만 남긴다.
    ordered = sorted(
        candidates,
        key=lambda r: (
            -(r["w"] * r["h"]),
            KIND_PRIORITY[r["kind"]],
            r["y"],
            r["x"],
            r["id"],
        ),
    )
    kept: List[Dict[str, Any]] = []
    for region in ordered:
        rect = (region["x"], region["y"], region["w"], region["h"])
        if any(
            k.get("screenshot") == region.get("screenshot")
            and _iou(rect, (k["x"], k["y"], k["w"], k["h"])) >= DEDUPE_IOU
            for k in kept
        ):
            continue
        kept.append(region)

    kept.sort(key=lambda r: (KIND_PRIORITY[r["kind"]], r["y"], r["x"], r["id"]))
    limit = max(0, int(max_patches))
    return kept[:limit]


def _read_png_bytes(png: Any) -> bytes:
    if isinstance(png, (bytes, bytearray)):
        return bytes(png)
    target = Path(str(png))
    return target.read_bytes()


def _device_box(
    region: Mapping[str, Any],
    width: int,
    height: int,
    *,
    dpr: float,
    margin: int,
    min_size: int,
) -> Optional[Tuple[int, int, int, int]]:
    box = _document_box(region)
    if box is None:
        return None
    x, y, w, h = box
    left = int(round(x * dpr)) - int(margin)
    top = int(round(y * dpr)) - int(margin)
    right = int(round((x + w) * dpr)) + int(margin)
    bottom = int(round((y + h) * dpr)) + int(margin)

    left = max(0, min(left, width))
    top = max(0, min(top, height))
    right = max(0, min(right, width))
    bottom = max(0, min(bottom, height))
    if right <= left or bottom <= top:
        return None

    min_size = max(1, int(min_size))
    if right - left < min_size:
        grow = min_size - (right - left)
        left = max(0, left - grow // 2)
        right = min(width, left + min_size)
        if right - left < min_size:
            left = max(0, right - min_size)
    if bottom - top < min_size:
        grow = min_size - (bottom - top)
        top = max(0, top - grow // 2)
        bottom = min(height, top + min_size)
        if bottom - top < min_size:
            top = max(0, bottom - min_size)

    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def crop_patches(
    png: Any,
    regions: Sequence[Mapping[str, Any]],
    out_dir: Any,
    *,
    dpr: float = 1,
    margin: int = DEFAULT_MARGIN,
    min_size: int = DEFAULT_MIN_SIZE,
    max_patches: int = MAX_PATCHES,
) -> List[Dict[str, Any]]:
    """네이티브 해상도로 region을 잘라 PNG로 저장하고 패치 메타데이터를 돌려준다.

    `png`는 파일 경로 또는 PNG bytes다. `dpr`은 `png`가 만들어진 device scale이다
    (뷰포트마다 다르면 `patches_from_audit`이 그룹별로 호출한다).
    """
    if not regions:
        return []
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    raw = _read_png_bytes(png)
    with Image.open(io.BytesIO(raw)) as image:
        image.load()
        width, height = image.size
        scale = float(dpr) if isinstance(dpr, (int, float)) and dpr > 0 else 1.0
        patches: List[Dict[str, Any]] = []
        for region in list(regions)[: max(0, int(max_patches))]:
            if not isinstance(region, Mapping):
                continue
            box = _device_box(
                region,
                width,
                height,
                dpr=scale,
                margin=margin,
                min_size=min_size,
            )
            if box is None:
                continue
            kind = str(region.get("kind") or "region")
            tag = _slug(region.get("tag"))
            filename = f"{tag}-{kind}-{len(patches) + 1}.png"
            path = target_dir / filename
            image.crop(box).save(path, format="PNG")
            index = len(patches) + 1
            patches.append(
                {
                    "id": str(region.get("id") or f"{kind}-{index}"),
                    "kind": kind,
                    "tag": tag,
                    "label": (f"측정된 결함 후보 — 확대 패치 {index} ({kind})"),
                    "path": str(path),
                    "box": {
                        "x": box[0],
                        "y": box[1],
                        "w": box[2] - box[0],
                        "h": box[3] - box[1],
                    },
                    "dpr": scale,
                }
            )
    return patches


def patches_from_audit(
    dom_audit: Mapping[str, Any],
    out_dir: Any,
    *,
    kinds: Optional[Sequence[str]] = None,
    max_patches: int = MAX_PATCHES,
    margin: int = DEFAULT_MARGIN,
    min_size: int = DEFAULT_MIN_SIZE,
) -> List[Dict[str, Any]]:
    """`dom_audit`의 region을 뷰포트별 full-page PNG에 맞춰 잘라 패치를 만든다.

    뷰포트마다 DPR과 스크린샷이 다르므로 region의 `screenshot`/`dpr`로 그룹화해
    각 PNG에 정확한 배율로 자른다. 스크린샷 경로가 없는 region은 건너뛴다.
    """
    regions = regions_from_audit(dom_audit, kinds=kinds, max_patches=max_patches)
    if not regions:
        return []

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for region in regions:
        screenshot = region.get("screenshot")
        if not screenshot or not Path(str(screenshot)).is_file():
            continue
        groups.setdefault(str(screenshot), []).append(region)

    patches: List[Dict[str, Any]] = []
    for screenshot in sorted(groups):
        remaining = max(0, int(max_patches) - len(patches))
        if remaining == 0:
            break
        group = groups[screenshot]
        dpr = group[0].get("dpr") or 1
        patches.extend(
            crop_patches(
                screenshot,
                group,
                out_dir,
                dpr=dpr,
                margin=margin,
                min_size=min_size,
                max_patches=remaining,
            )
        )
    return patches[: max(0, int(max_patches))]


def _ref_size(ref: Any) -> Optional[int]:
    """이미지 참조의 바이트 크기(파일이면 stat, bytes면 len)."""
    if isinstance(ref, (bytes, bytearray)):
        return len(ref)
    try:
        path = Path(str(ref))
        if path.is_file():
            return path.stat().st_size
    except OSError:
        return None
    return None


def _materialize_full_png(full_png: Any, patches: Sequence[Mapping[str, Any]]) -> Any:
    """full-page 참조를 파일 경로로 만든다. bytes면 첫 패치 옆에 저장한다.

    저장은 8MB 이하일 때만 한다(그 이상은 첨부 자체가 불가능하므로 의미가 없다).
    """
    if full_png is None:
        return None
    if isinstance(full_png, (str, Path)):
        return Path(str(full_png))
    if isinstance(full_png, (bytes, bytearray)):
        if len(full_png) > MAX_IMAGE_BYTES or not patches:
            return None
        first = Path(str(patches[0].get("path") or ""))
        if not first.parent.is_dir():
            return None
        target = first.parent / "full-page.png"
        target.write_bytes(bytes(full_png))
        return target
    return None


def attach_zoom_patches(
    candidate: Mapping[str, Any],
    patches: Sequence[Mapping[str, Any]],
    *,
    full_png: Any = None,
) -> Dict[str, Any]:
    """후보 dict에 `zoom_patches`/`image_labels`/`images`를 결정론으로 부착한다.

    하드 상한: `MAX_IMAGES_PER_CANDIDATE = 4` — `[full, *patches][:4]`.
    full-page PNG가 8MB를 넘으면 풀페이지 첨부를 생략하고 크롭만 남긴다.
    라벨은 "확정 결함"이 아니라 **측정된 결함 후보**라고 정직하게 쓴다.
    """
    out = dict(candidate)
    if not patches:
        out.setdefault("zoom_patches", [])
        return out

    base_images = candidate.get("images")
    if isinstance(base_images, (list, tuple)):
        out.setdefault("_base_images", list(base_images))

    full_ref = _materialize_full_png(full_png, patches)
    images: List[Any] = []
    labels: List[str] = []
    if full_ref is not None:
        size = _ref_size(full_ref)
        if size is not None and size <= MAX_IMAGE_BYTES:
            images.append(str(full_ref))
            labels.append("전체 페이지 스크린샷 (참고용)")
    for patch in patches:
        path = patch.get("path")
        if not path:
            continue
        images.append(str(path))
        labels.append(str(patch.get("label") or "측정된 결함 후보"))

    images = images[:MAX_IMAGES_PER_CANDIDATE]
    labels = labels[:MAX_IMAGES_PER_CANDIDATE]

    metadata: List[Dict[str, Any]] = []
    for patch in patches:
        metadata.append(
            {
                "id": patch.get("id"),
                "kind": patch.get("kind"),
                "tag": patch.get("tag"),
                "label": patch.get("label"),
                "path": patch.get("path"),
                "box": patch.get("box"),
                "dpr": patch.get("dpr"),
            }
        )

    out["images"] = images
    out["image_labels"] = labels
    out["zoom_patches"] = metadata
    return out


def without_zoom_patches(candidate: Mapping[str, Any]) -> Dict[str, Any]:
    """확대 패치를 뺀 후보 사본. `zoom_patch_axes` 밖의 축 판정에 쓴다."""
    out = dict(candidate)
    if "zoom_patches" not in out and "image_labels" not in out:
        return out
    out.pop("image_labels", None)
    out.pop("zoom_patches", None)
    base = out.pop("_base_images", None)
    if base is not None:
        out["images"] = base
    else:
        out.pop("images", None)
    return out


def has_zoom_patches(candidate: Mapping[str, Any]) -> bool:
    return bool(candidate.get("zoom_patches"))


def patch_digest(patches: Sequence[Mapping[str, Any]]) -> str:
    """패치 목록의 결정론 SHA-256 digest. HITL/스냅샷 비교에 쓴다.

    절대 경로(임시 디렉터리)는 digest에 넣지 않는다 — 파일명만 쓴다.
    """
    payload: List[Dict[str, Any]] = []
    for patch in patches:
        box = patch.get("box") or {}
        payload.append(
            {
                "id": str(patch.get("id") or ""),
                "kind": str(patch.get("kind") or ""),
                "tag": str(patch.get("tag") or ""),
                "file": Path(str(patch.get("path") or "")).name,
                "box": {
                    "x": _as_int(box.get("x")) or 0,
                    "y": _as_int(box.get("y")) or 0,
                    "w": _as_int(box.get("w")) or 0,
                    "h": _as_int(box.get("h")) or 0,
                },
            }
        )
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
