"""scene3d_audit — 3D 납품 게이트를 `core/contract.VerifyResult`로 판정한다 (GRAPH-171).

점수가 아니라 **이슈 목록**이다(비평 그래프의 "점수 없음" 원칙과 같다). GLB로
확정 가능한 항목은 `glb_audit`가, 토폴로지·접지·(압축 시)삼각면 수는 Blender가
남긴 `audit.json` 사이드카가 정본이다. 사이드카는 **glb sha256으로 봉인**되며,
없거나 불일치하면 실패다 — "확인 불가"를 통과로 바꾸지 않는다.

| 게이트 | 조건 | 레벨 |
| --- | --- | --- |
| `glb.size` | ≤ profile.max_bytes(5 MB) | error |
| `glb.size_recommended` | ≤ profile.recommend_bytes | warning |
| `glb.triangles` | hero 30k / prop 10k (봉인 sidecar 우선) | error |
| `glb.texture_dimension` | 모든 내장 이미지 ≤ 2048 | error |
| `glb.texture_small` | 정확히 2048이면 모바일 예산 경고 | warning |
| `glb.compression` | Draco 또는 Meshopt | error |
| `glb.external_uri` | 외부 참조 0건 | error |
| `glb.no_camera_no_light` | 카메라·조명 미포함(Three.js 소유) | error |
| `mesh.non_manifold` | `non_manifold_edges == 0` | error |
| `mesh.loose_or_degenerate` | `loose_edges == 0 and degenerate_faces == 0` | error |
| `mesh.audit_binding` | `audit.sha256.glb == glb.glb_sha256` | error |
| `ground.z_min` | `abs(bbox_world.min[2]) ≤ 0.002` (`floating` 면제) | error |
| `render.views` | front/side/top/three_quarter 4장 | error |
| `render.view_size` | 각 768×576 | error |
| `render.hero` | 1200×900(stage1~3 면제) | error |
| `render.not_blank` | `mockups.verify_png` 통과 | error |
| `material.transmission` | transmission>0이면 ior 1.3~1.8 | warning |
| `provenance` | blender_version·engine·samples·seed·vram | warning |

사용::

    from graphs.adapters import glb_audit, scene3d_audit

    result = scene3d_audit.evaluate(
        audit=audit_dict, glb=glb_audit.inspect(glb_path),
        renders={view: path for view, path in renders.items()},
        hero=hero_path, profile="hero",
    )
    result.ok, result.to_manifest_gates()
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple, Union

from graphs.adapters import glb_audit, mockups
from graphs.core import contract

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config" / "scene3d"
GATES_PATH = CONFIG_DIR / "gates.json"

ERROR = contract.ERROR
WARNING = contract.WARNING

DEFAULT_VIEWS = ("front", "side", "top", "three_quarter")


class Scene3DAuditError(ValueError):
    """게이트 프로파일이 없거나 인자 형식이 틀렸다(파일 판정 실패와 다르다)."""


@dataclass(frozen=True)
class GateRow:
    """게이트 한 줄. `to_manifest_gates()`가 그대로 싣는다."""

    gate: str
    level: str
    ok: bool
    detail: Any

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gate": self.gate,
            "level": self.level,
            "ok": self.ok,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class AuditResult:
    """게이트 묶음. `ok`는 error 레벨 실패가 하나도 없을 때만 True."""

    profile: str
    rows: Tuple[GateRow, ...] = ()
    checks: Tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not any(row.level == ERROR and not row.ok for row in self.rows)

    @property
    def status(self) -> str:
        if not self.ok:
            return "fail"
        if any(not row.ok for row in self.rows):
            return "warn"
        return "pass"

    @property
    def issues(self) -> Tuple[contract.Issue, ...]:
        issues = []
        for row in self.rows:
            if row.ok:
                continue
            message = f"{row.gate}: {row.detail}"
            if row.level == ERROR:
                issues.append(contract.error(row.gate, message))
            else:
                issues.append(contract.warning(row.gate, message))
        return tuple(issues)

    @property
    def result(self) -> contract.VerifyResult:
        return contract.VerifyResult(
            issues=self.issues, checks=self.checks, name="scene3d"
        )

    def to_dict(self) -> Dict[str, Any]:
        payload = self.result.to_dict()
        payload["profile"] = self.profile
        payload["gates"] = self.to_manifest_gates()
        return payload

    def to_manifest_gates(self) -> list:
        """`[{"gate","level","ok","detail"}]` — 순서 고정(L3 결정론)."""
        return [row.to_dict() for row in self.rows]


def load_gates(path: Optional[Path] = None) -> Dict[str, Any]:
    target = Path(path) if path is not None else GATES_PATH
    if not target.is_file():
        raise Scene3DAuditError(f"게이트 정본이 없다: {target}")
    return json.loads(target.read_text(encoding="utf-8"))


def _audit_get(audit: Any, *keys: str) -> Any:
    node: Any = audit
    for key in keys:
        if not isinstance(node, Mapping) or key not in node:
            return None
        node = node[key]
    return node


def _png_size(path: Path) -> Optional[Tuple[int, int]]:
    from PIL import Image

    try:
        with Image.open(path) as image:
            return image.size
    except Exception:  # noqa: BLE001 - 손상 파일은 게이트 실패로 보고한다
        return None


def evaluate(
    *,
    audit: Optional[Mapping[str, Any]],
    glb: Union[Path, glb_audit.GlbInfo],
    renders: Mapping[str, Path],
    hero: Optional[Path] = None,
    profile: str = "hero",
    gates: Optional[Mapping[str, Any]] = None,
    ground_mode: str = "grounded",
    require_hero: bool = True,
) -> AuditResult:
    """GLB + 봉인 sidecar + 렌더로 납품 게이트를 판정한다."""
    gates = dict(gates) if gates is not None else load_gates()
    profiles = gates.get("profiles") or {}
    if profile not in profiles:
        raise Scene3DAuditError(
            f"게이트 프로파일 '{profile}'이 없다 (있는 것: {', '.join(sorted(profiles))})"
        )
    limits = profiles[profile]
    textures_cfg = gates.get("textures") or {}
    render_cfg = gates.get("render") or {}
    max_dimension = int(textures_cfg.get("max_dimension", 2048))
    warn_dimension = int(textures_cfg.get("warn_at_dimension", max_dimension))
    required_views: Sequence[str] = tuple(render_cfg.get("views") or DEFAULT_VIEWS)
    view_w, view_h = (int(value) for value in render_cfg.get("view_size", (768, 576)))
    hero_w, hero_h = (int(value) for value in render_cfg.get("hero_size", (1200, 900)))
    tolerance = float((gates.get("grounding") or {}).get("tolerance_m", 0.002))
    ior_low, ior_high = (
        float(value)
        for value in ((gates.get("materials") or {}).get("ior_range") or (1.3, 1.8))
    )

    info = glb if isinstance(glb, glb_audit.GlbInfo) else glb_audit.inspect(Path(glb))
    rows: list[GateRow] = []
    checks: list[str] = []

    def add(gate: str, ok: bool, detail: Any, level: str = ERROR) -> None:
        rows.append(GateRow(gate, level, bool(ok), detail))

    # ---- GLB 자체로 확정되는 항목
    max_bytes = int(limits.get("max_bytes", 5242880))
    add("glb.size", info.bytes <= max_bytes, {"bytes": info.bytes, "max": max_bytes})
    recommend = int(limits.get("recommend_bytes", 3145728))
    add(
        "glb.size_recommended",
        info.bytes <= recommend,
        {"bytes": info.bytes, "recommend": recommend},
        level=WARNING,
    )

    sealed_triangles = _audit_get(audit, "mesh", "triangles")
    if info.triangles is not None:
        triangles = int(info.triangles)
        triangles_source = f"glb.{info.triangles_source}"
    elif isinstance(sealed_triangles, int):
        triangles = int(sealed_triangles)
        triangles_source = "audit.mesh"
    else:
        triangles = None
        triangles_source = "unknown"
    checks.append(f"triangles_source={triangles_source}")
    max_triangles = int(limits.get("max_triangles", 30000))
    add(
        "glb.triangles",
        triangles is not None and triangles <= max_triangles,
        {
            "triangles": triangles,
            "max": max_triangles,
            "source": triangles_source,
        },
    )

    embedded = [image for image in info.images if image.get("uri") is None]
    dims = [(image.get("width"), image.get("height")) for image in embedded]
    if not embedded:
        add("glb.texture_dimension", True, "no_textures")
        add("glb.texture_small", True, "no_textures", level=WARNING)
        max_texture = 0
    else:
        unknown = [
            {"name": image.get("name")}
            for image, size in zip(embedded, dims)
            if not isinstance(size[0], int) or not isinstance(size[1], int)
        ]
        max_texture = max(
            (max(size) for size in dims if isinstance(size[0], int)), default=0
        )
        if unknown:
            add(
                "glb.texture_dimension",
                False,
                {"unknown_dimensions": unknown},
            )
        else:
            add(
                "glb.texture_dimension",
                max_texture <= max_dimension,
                {"max_dimension": max_texture, "limit": max_dimension},
            )
        add(
            "glb.texture_small",
            max_texture < warn_dimension,
            {"max_dimension": max_texture, "warn_at": warn_dimension},
            level=WARNING,
        )

    compression = tuple(gates.get("compression", {}).get("required_any") or ())
    has_compression = any(name in info.extensions_used for name in compression)
    add(
        "glb.compression",
        has_compression,
        {
            "extensions_used": list(info.extensions_used),
            "required_any": list(compression),
        },
    )

    external = [
        image.get("name") for image in info.images if image.get("uri") is not None
    ]
    add("glb.external_uri", not external, {"external_images": external})

    export_cfg = gates.get("export") or {}
    forbid_cameras = bool(export_cfg.get("forbid_cameras", True))
    forbid_lights = bool(export_cfg.get("forbid_lights", True))
    camera_light_ok = True
    if forbid_cameras and info.has_cameras:
        camera_light_ok = False
    if forbid_lights and info.has_lights:
        camera_light_ok = False
    add(
        "glb.no_camera_no_light",
        camera_light_ok,
        {"cameras": info.has_cameras, "lights": info.has_lights},
    )

    # ---- 봉인 sidecar 정본
    expected_sha = _audit_get(audit, "sha256", "glb")
    add(
        "mesh.audit_binding",
        bool(expected_sha) and expected_sha == info.glb_sha256,
        {
            "audit_sha256": expected_sha,
            "glb_sha256": info.glb_sha256,
            "has_audit": audit is not None,
        },
    )

    non_manifold = _audit_get(audit, "mesh", "non_manifold_edges")
    add(
        "mesh.non_manifold",
        isinstance(non_manifold, int) and non_manifold == 0,
        {"non_manifold_edges": non_manifold},
    )
    loose = _audit_get(audit, "mesh", "loose_edges")
    degenerate = _audit_get(audit, "mesh", "degenerate_faces")
    add(
        "mesh.loose_or_degenerate",
        isinstance(loose, int)
        and isinstance(degenerate, int)
        and loose == 0
        and degenerate == 0,
        {"loose_edges": loose, "degenerate_faces": degenerate},
    )

    if ground_mode == "floating":
        add("ground.z_min", True, "floating(exempt)")
    else:
        z_min = _audit_get(audit, "bbox_world", "min")
        ground_ok = (
            isinstance(z_min, list)
            and len(z_min) >= 3
            and isinstance(z_min[2], (int, float))
            and abs(float(z_min[2])) <= tolerance
        )
        add(
            "ground.z_min",
            ground_ok,
            {
                "z_min": z_min[2]
                if isinstance(z_min, list) and len(z_min) >= 3
                else None,
                "tolerance": tolerance,
            },
        )

    # ---- 렌더
    render_paths = {name: Path(path) for name, path in (renders or {}).items()}
    missing_views = [
        view for view in required_views if not render_paths.get(view, Path()).is_file()
    ]
    add("render.views", not missing_views, {"missing": missing_views})

    size_bad = []
    for view in required_views:
        path = render_paths.get(view)
        if path is None or not path.is_file():
            continue
        size = _png_size(path)
        if size != (view_w, view_h):
            size_bad.append({"view": view, "size": list(size) if size else None})
    add(
        "render.view_size",
        not size_bad,
        {"expected": [view_w, view_h], "bad": size_bad},
    )

    if not require_hero:
        add("render.hero", True, "exempt(stage1-3)")
    elif hero is None or not Path(hero).is_file():
        add("render.hero", False, {"hero": str(hero) if hero else None})
    else:
        hero_size = _png_size(Path(hero))
        add(
            "render.hero",
            hero_size == (hero_w, hero_h),
            {
                "expected": [hero_w, hero_h],
                "size": list(hero_size) if hero_size else None,
            },
        )

    blank_gate = {
        "bleed_mode": "full_bleed",
        "width": view_w,
        "height": view_h,
        "min_bytes": int(render_cfg.get("min_bytes", 8000)),
        "min_stddev": float(render_cfg.get("min_stddev", 6.0)),
        "min_colors": int(render_cfg.get("min_colors", 32)),
        # 렌더는 3D 장면 전체가 화면을 채운다. "비-blank"의 신호는 stddev·색수·
        # 바이트다(콘텐츠 비율 상한은 목업 전용 게이트라 여기서는 열어 둔다).
        "max_content": 1.0,
    }
    blank_failures = []
    for name, path in render_paths.items():
        if not path.is_file():
            continue
        gate = dict(blank_gate)
        if name == "hero":
            gate["width"], gate["height"] = hero_w, hero_h
            gate["min_bytes"] = 20000
        verdict = mockups.verify_png(path, gate)
        if not verdict["ok"]:
            failed = [item["name"] for item in verdict["checks"] if not item["ok"]]
            blank_failures.append({"view": name, "failed": failed})
    add("render.not_blank", not blank_failures, {"failures": blank_failures})

    # ---- 재질·출처 경고
    transmission_bad = []
    for material in _audit_get(audit, "materials") or []:
        if not isinstance(material, Mapping):
            continue
        try:
            transmission = float(material.get("transmission") or 0.0)
        except (TypeError, ValueError):
            transmission = 0.0
        if transmission <= 0:
            continue
        ior = material.get("ior")
        if not isinstance(ior, (int, float)) or not (ior_low <= float(ior) <= ior_high):
            transmission_bad.append(
                {"name": material.get("name"), "transmission": transmission, "ior": ior}
            )
    add(
        "material.transmission",
        not transmission_bad,
        {"bad": transmission_bad, "ior_range": [ior_low, ior_high]},
        level=WARNING,
    )

    provenance = {
        "blender_version": _audit_get(audit, "blender_version"),
        "engine": _audit_get(audit, "render", "engine"),
        "samples": _audit_get(audit, "render", "samples"),
        "seed": _audit_get(audit, "scene", "seed"),
        "vram": _audit_get(audit, "vram"),
    }
    missing_provenance = [key for key, value in provenance.items() if value is None]
    add(
        "provenance",
        not missing_provenance,
        {"missing": missing_provenance},
        level=WARNING,
    )

    return AuditResult(profile=profile, rows=tuple(rows), checks=tuple(checks))


__all__ = [
    "AuditResult",
    "GATES_PATH",
    "GateRow",
    "Scene3DAuditError",
    "evaluate",
    "load_gates",
]
