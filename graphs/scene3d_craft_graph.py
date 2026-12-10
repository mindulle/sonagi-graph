"""scene3d_craft_graph — Thinking in Blender 4단계 HITL SceneCraft 그래프 (GRAPH-172).

`blender_runner`(gp66 온디맨드 4스테이지)와 `scene3d_audit`(결정론 게이트)를
**상태·HITL·비평**으로 감싼다. 라이브러리(PR 1 / #173)는 그대로 재사용하고 새로
발명하지 않는다. 형태(clay) 잠금 1개 + 납품 승인 1개, 총 2번 멈추는 것이 기본이다.

흐름::

    START
     └ prepare_brief            도메인 가드레일 + 폐쇄 어휘 scene_spec 정규화
       └ stage1_clay            형태만 — 4뷰 clay 렌더 + bmesh 감사
         └ critique_clay        4뷰 VLM 비평 또는 rules_only 폴백
           └ clay_gate          options·digest 기록
             └ clay_hitl   ◀══ INTERRUPT 1 (형태 잠금)
               └ stage2_camera
                 └ stage3_materials
                   └ stage4_lighting_and_glb  3점 조명 + 1200×900 히어로 + Draco GLB
                     └ critique_final          4뷰+히어로 VLM 비평 또는 rules_only
                       └ delivery_gate         options·digest(glb+렌더 sha)
                         └ final_hitl    ◀══ INTERRUPT 2 (납품 승인)
                           └ write_artifacts    core/artifacts 매니페스트
                             └ END

재개 규약은 `interrupt_before=[...]` + `update_state` + `input:None`이다
(`scripts/graph_cli.py::cmd_approve`). 승인값에 `digest`를 넣지 않는다 — 넣으면
`hitl.check`의 stale 비교가 무력화된다.

모드(`spec.hitl`):
    normal(기본)  interrupt_before=["clay_hitl", "final_hitl"]
    strict        ["clay_hitl", "stage3_materials", "final_hitl"]  (카메라 확인 1회 추가)
    auto          인터럽트 없음 — 게이트만 결정론으로 통과, manifest에 hitl="auto"

`auto`는 컴파일 시점에 인터럽트를 없애야 한다(`interrupt_before=[]`). 서버 정본
`graph`는 normal(2-stop)이다.

모델 배정(정적 2티어, `graphs/llm.py::node_model`):
    brief     SCENE3D_BRIEF_LLM_MODEL     저가 텍스트
    critique  SCENE3D_CRITIQUE_LLM_MODEL  상위 비전
    폴백      SCENE3D_LLM_MODEL
    오버라이드 spec.model_roles[role] (가장 강함)

비전이 없거나(`spec.vision == false`) 호출이 이미지 미지원 400/415로 실패하면
**예외를 올리지 않고** `rules_only`로 폴백하고 `critique.reason="vision_unavailable"`을
남긴다. 게이트는 항상 숫자로 돌고 LLM은 additive 의견만 낸다.

사용::

    from langgraph.checkpoint.memory import MemorySaver
    from graphs.scene3d_craft_graph import build_scene3d_craft_graph

    graph = build_scene3d_craft_graph(checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "t1"}}
    graph.invoke({"brief": "기하 전시 오브제", "spec": {"domain": "geometric_exhibition",
                  "profile": "prop", "skip_llm": True}}, cfg)  # clay_hitl에서 멈춤
"""

from __future__ import annotations

import json
import re
from functools import partial
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, TypedDict

from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from graphs import llm as llm_module
from graphs.adapters import blender_runner, scene3d_audit, zoom_patches
from graphs.design_critique_graph import (
    CritiqueFinding,
    attach_image_blocks,
    image_content_blocks,
)
from graphs.core import artifacts, contract, env, hitl

CONFIG_DIR = Path(__file__).resolve().parent / "config" / "scene3d"
PROMPTS_PATH = CONFIG_DIR / "prompts.json"
CRITIQUE_RULES_PATH = CONFIG_DIR / "critique_rules.json"

GRAPH_ENV = "SCENE3D"
OUT_ROOT_GRAPH = "scene3d_craft"
RUN_PREFIX = "scene3d"
DEFAULT_SEED = 20261210

#: `blender_runner.validate_scene_spec`(폐쇄 어휘)가 허용하는 키만 넘긴다.
#: `vision`·`label`처럼 그래프 전용 값은 state에만 두고 원격 spec에는 넣지 않는다.
RUNNER_SPEC_KEYS: Tuple[str, ...] = (
    "domain",
    "profile",
    "hitl",
    "skip_llm",
    "ground_mode",
    "allow_organic_character",
    "allow_blender_major",
    "model_roles",
    "scene_spec",
)

SCENE_SPEC_KEYS: Tuple[str, ...] = (
    "seed",
    "camera",
    "materials",
    "lighting",
    "decimate",
    "texture",
    "label",
)

#: 도메인별 기본 재질. `materials.json`에 없으면 첫 프리셋으로 폴백한다.
DOMAIN_MATERIAL: Dict[str, str] = {
    "architectural_sculpture": "concrete_matte",
    "product_packaging_mockup": "kraft_paper",
    "geometric_exhibition": "frosted_glass",
    "cc0_asset_staging": "brushed_aluminum",
}

#: 자유 브리프 → 도메인 결정론 분류(LLM 없는 경로).
DOMAIN_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "architectural_sculpture": (
        "건축",
        "파빌리온",
        "조각",
        "콘크리트",
        "pavilion",
        "architecture",
    ),
    "product_packaging_mockup": (
        "제품",
        "패키지",
        "목업",
        "박스",
        "package",
        "product",
        "mockup",
    ),
    "geometric_exhibition": (
        "기하",
        "전시",
        "오브제",
        "조형",
        "geometric",
        "exhibition",
    ),
    "cc0_asset_staging": ("cc0", "에셋", "스테이징", "asset", "staging"),
}

#: state에 파이썬 코드 문자열이 섞여 들어오면 입구에서 막는다(방어선).
PYTHON_CODE_PATTERN = re.compile(
    r"(__import__\s*\(|\bexec\s*\(|\beval\s*\(|\bimport\s+bpy\b|\bsubprocess\s*\.|\bos\s*\.\s*system\s*\(|\bos\s*\.\s*popen\s*\()"
)
PYTHON_FORBIDDEN_KEYS = frozenset(
    {"python", "pyscript", "script", "source_code", "exec", "code"}
)


class Scene3DCraftError(RuntimeError):
    """그래프 계약 위반(도메인·scene_spec·정규화)."""


class SceneBriefOutput(BaseModel):
    """brief 역할의 선택적 보강 결과. 실패해도 결정론 기본값이 정본이다."""

    domain: Optional[str] = Field(default=None, description="허용 도메인 키")
    label: Optional[str] = Field(default=None, description="80자 이하 장면 라벨")


class Scene3DCritiqueOutput(BaseModel):
    """4뷰/히어로 비평 출력. 점수 필드는 없다."""

    findings: List[CritiqueFinding] = Field(default_factory=list)


class Scene3DState(TypedDict, total=False):
    brief: str
    spec: Dict[str, Any]
    domain: str
    domain_guard: Dict[str, Any]
    run_id: str
    run_dir: str
    scene_spec: Dict[str, Any]
    model_roles_used: Dict[str, str]
    warnings: List[str]

    stage1: Dict[str, Any]
    stage2: Dict[str, Any]
    stage3: Dict[str, Any]
    stage4: Dict[str, Any]

    critique_clay: Dict[str, Any]
    critique_final: Dict[str, Any]
    findings: List[Dict[str, str]]

    approval_status: str
    gate: str
    options: List[Dict[str, Any]]
    selection: List[str]
    digest: str
    status: str
    stale_reason: str
    message: str

    clay_gate: Dict[str, Any]
    delivery_gate: Dict[str, Any]

    manifest: Dict[str, Any]
    manifest_path: str


# ---------------------------------------------------------------------------
# 작은 헬퍼
# ---------------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _get(node: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(node, Mapping) or key not in node:
            return None
        node = node[key]
    return node


def _sha_or_none(path: Any) -> Optional[str]:
    if not path:
        return None
    target = Path(str(path))
    return artifacts.sha256_file(target) if target.is_file() else None


def _file_size(path: Any) -> Optional[Tuple[int, int]]:
    from PIL import Image

    if not path:
        return None
    target = Path(str(path))
    if not target.is_file():
        return None
    try:
        with Image.open(target) as image:
            return image.size
    except Exception:  # noqa: BLE001 - 손상 파일은 게이트 실패로 본다
        return None


def _python_payload(value: Any, path: str = "state") -> Optional[str]:
    """state 어딘가에 들어온 파이썬 코드 문자열을 찾는다. 없으면 None."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_str = str(key)
            if key_str.lower() in PYTHON_FORBIDDEN_KEYS:
                return f"{path}.{key_str}"
            found = _python_payload(item, f"{path}.{key_str}")
            if found:
                return found
        return None
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found = _python_payload(item, f"{path}[{index}]")
            if found:
                return found
        return None
    if isinstance(value, str) and PYTHON_CODE_PATTERN.search(value):
        return path
    return None


def _path_str(value: Any) -> Optional[str]:
    return str(value) if value is not None else None


def _serialize_stage(result: Mapping[str, Any]) -> Dict[str, Any]:
    """`blender_runner` 결과를 state/manifest에 안전한 JSON 값으로 바꾼다."""
    renders = result.get("renders") or {}
    hero = result.get("hero")
    return {
        "stage": result.get("stage"),
        "audit": result.get("audit") or {},
        "renders": {str(view): str(path) for view, path in renders.items()},
        "hero": _path_str(hero),
        "templates": dict(result.get("templates") or {}),
    }


# ---------------------------------------------------------------------------
# 1. prepare_brief — 입구 가드레일 + 정규화
# ---------------------------------------------------------------------------


def _materials_config() -> Dict[str, Any]:
    return blender_runner.materials_config()


def _default_scene_spec(*, domain: str, profile: str, label: str) -> Dict[str, Any]:
    config = _materials_config()
    presets = config.get("presets") or {}
    lighting_presets = config.get("lighting_presets") or {}
    preset = DOMAIN_MATERIAL.get(domain)
    if preset not in presets:
        preset = sorted(presets)[0] if presets else "plaster_chalk"
    lighting = "three_point_soft"
    if lighting not in lighting_presets:
        lighting = (
            sorted(lighting_presets)[0] if lighting_presets else "three_point_soft"
        )
    target = 8000 if profile == "prop" else 24000
    return {
        "seed": DEFAULT_SEED,
        "camera": {"azimuth_deg": 35, "elevation_deg": 18, "focal_mm": 50},
        "materials": [{"preset_id": preset, "slot": "body"}],
        "lighting": {"preset_id": lighting},
        "decimate": {"target_triangles": target},
        "texture": {"max_dimension": 2048, "format": "WEBP", "channel_pack": "ORM"},
        "label": (label or domain)[:80],
    }


def _normalize_scene_spec(
    *, domain: str, profile: str, label: str, provided: Any
) -> Dict[str, Any]:
    """결정론 기본값 위에 사용자 값을 얕게 병합한다(폐쇄 어휘 유지)."""
    spec = _default_scene_spec(domain=domain, profile=profile, label=label)
    if not isinstance(provided, Mapping):
        return spec
    for key in SCENE_SPEC_KEYS:
        if key not in provided:
            continue
        value = provided[key]
        current = spec.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            spec[key] = {**current, **dict(value)}
        else:
            spec[key] = value
    return spec


def _classify_domain(brief: str) -> Optional[str]:
    lowered = (brief or "").lower()
    for domain, needles in DOMAIN_KEYWORDS.items():
        if any(needle.lower() in lowered for needle in needles):
            return domain
    return None


def _brief_llm_output(
    state: Mapping[str, Any], *, llm_factory: Optional[Any]
) -> Dict[str, Any]:
    """brief 역할의 선택적 보강. 실패하면 빈 dict(결정론 기본값이 정본)."""
    spec = state.get("spec") or {}
    if bool(spec.get("skip_llm", False)):
        return {}
    brief = str(state.get("brief") or "").strip()
    if not brief:
        return {}
    try:
        model = _build_llm("brief", state, llm_factory)
        structured = model.with_structured_output(SceneBriefOutput)
        template = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "너는 3D 파이프라인의 브리프 분류기다. 허용 도메인 키만 고른다: "
                    "architectural_sculpture, product_packaging_mockup, "
                    "geometric_exhibition, cc0_asset_staging.",
                ),
                ("human", "브리프: {brief}"),
            ]
        )
        result = structured.invoke(
            ChatPromptValue(messages=template.format_messages(brief=brief))
        )
        payload: Dict[str, Any] = {}
        if getattr(result, "domain", None):
            payload["domain"] = str(result.domain).strip()
        if getattr(result, "label", None):
            payload["label"] = str(result.label).strip()[:80]
        return payload
    except Exception:  # noqa: BLE001 - 분류 실패는 결정론 기본값으로 흡수한다
        return {}


def prepare_brief_node(
    state: Scene3DState,
    *,
    llm_factory: Optional[Any] = None,
) -> Dict[str, Any]:
    """도메인 가드레일, 파이썬 거부, `scene_spec` 정규화, 실행 디렉터리 생성."""
    brief = str(state.get("brief") or "")
    spec_in = dict(state.get("spec") or {})

    python_hit = _python_payload({"brief": brief, "spec": spec_in})
    if python_hit:
        result = contract.VerifyResult(
            issues=(
                contract.error(
                    "scope.python_not_allowed",
                    f"state에 파이썬 코드 문자열이 들어왔다({python_hit}). 브리프·spec은 JSON만 쓴다.",
                    field=python_hit,
                ),
            ),
            name="scene3d_craft",
        )
        raise contract.ContractError(result)

    domain = str(spec_in.get("domain") or "").strip()
    brief_extra: Dict[str, Any] = {}
    if not domain:
        brief_extra = _brief_llm_output(state, llm_factory=llm_factory)
        domain = brief_extra.get("domain") or _classify_domain(brief) or ""
    if not domain:
        result = contract.VerifyResult(
            issues=(
                contract.error(
                    "domain.missing",
                    "도메인을 정할 수 없다. spec.domain을 넘기거나 허용 도메인 단어를 브리프에 써라.",
                    field="spec.domain",
                ),
            ),
            name="scene3d_craft",
        )
        raise contract.ContractError(result)

    try:
        guard = blender_runner.guard_domain(
            domain=domain,
            brief=brief,
            allow_organic_character=bool(spec_in.get("allow_organic_character")),
        )
    except blender_runner.DomainNotAllowed as exc:
        result = contract.VerifyResult(
            issues=(
                contract.error(
                    "domain.not_allowed",
                    str(exc),
                    field="spec.domain",
                ),
            ),
            name="scene3d_craft",
        )
        raise contract.ContractError(result) from exc

    label = str(brief_extra.get("label") or spec_in.get("label") or brief or domain)
    profile = str(spec_in.get("profile") or guard["profile"] or "hero")
    if profile not in ("hero", "prop"):
        raise Scene3DCraftError(f"profile은 hero|prop 이다: {profile!r}")
    scene_spec = _normalize_scene_spec(
        domain=domain,
        profile=profile,
        label=label,
        provided=spec_in.get("scene_spec"),
    )

    normalized: Dict[str, Any] = {
        "domain": domain,
        "profile": profile,
        "hitl": str(spec_in.get("hitl") or "normal"),
        "skip_llm": bool(spec_in.get("skip_llm", False)),
        "ground_mode": str(
            spec_in.get("ground_mode") or guard["ground_mode"] or "grounded"
        ),
        "scene_spec": scene_spec,
        "vision": bool(spec_in.get("vision", True)),
    }
    for key in ("allow_organic_character", "allow_blender_major"):
        if key in spec_in:
            normalized[key] = bool(spec_in[key])
    if isinstance(spec_in.get("model_roles"), Mapping):
        normalized["model_roles"] = dict(spec_in["model_roles"])

    runner_spec = {
        key: normalized[key] for key in RUNNER_SPEC_KEYS if key in normalized
    }
    try:
        blender_runner.validate_scene_spec(runner_spec)
    except blender_runner.SceneSpecError as exc:
        result = contract.VerifyResult(
            issues=(
                contract.error("scene_spec.invalid", str(exc), field="spec.scene_spec"),
            ),
            name="scene3d_craft",
        )
        raise contract.ContractError(result) from exc

    run_dir = artifacts.create_run_dir(env.out_root(OUT_ROOT_GRAPH), prefix=RUN_PREFIX)
    warnings: List[str] = []
    if guard.get("warning"):
        warnings.append(str(guard["warning"]))
    if guard.get("overridden"):
        warnings.append(
            "allow_organic_character=true — 인물·캐릭터 어휘를 경고와 함께 통과시켰다."
        )

    model_roles = llm_module.resolve_model_roles(
        ["brief", "critique"],
        graph_env=GRAPH_ENV,
        overrides=normalized.get("model_roles"),
    )
    return {
        "brief": brief,
        "spec": normalized,
        "domain": domain,
        "domain_guard": guard,
        "scene_spec": scene_spec,
        "run_id": run_dir.name,
        "run_dir": str(run_dir),
        "model_roles_used": model_roles,
        "warnings": warnings,
        "status": "prepared",
    }


# ---------------------------------------------------------------------------
# 2~3. stage 렌더 (blender_runner 위임)
# ---------------------------------------------------------------------------


def _runner_spec(state: Mapping[str, Any]) -> Dict[str, Any]:
    spec = state.get("spec") or {}
    out = {key: spec[key] for key in RUNNER_SPEC_KEYS if key in spec}
    out["domain"] = state.get("domain") or spec.get("domain")
    out["scene_spec"] = state.get("scene_spec") or spec.get("scene_spec")
    return out


def _render(
    state: Scene3DState, stage: str, *, runner: Optional[Any]
) -> Dict[str, Any]:
    result = blender_runner.render_stage(
        stage=stage,
        spec=_runner_spec(state),
        run_dir=Path(state["run_dir"]),
        runner=runner,
    )
    return _serialize_stage(result)


def stage1_clay_node(state: Scene3DState, *, runner: Optional[Any]) -> Dict[str, Any]:
    """형태만. 클레이 4뷰 + bmesh 토폴로지 감사."""
    return {"stage1": _render(state, "clay", runner=runner), "status": "clay_rendered"}


def stage2_camera_node(state: Scene3DState, *, runner: Optional[Any]) -> Dict[str, Any]:
    return {
        "stage2": _render(state, "camera", runner=runner),
        "status": "camera_rendered",
    }


def stage3_materials_node(
    state: Scene3DState, *, runner: Optional[Any]
) -> Dict[str, Any]:
    return {
        "stage3": _render(state, "materials", runner=runner),
        "status": "materials_rendered",
    }


def stage4_lighting_and_glb_node(
    state: Scene3DState, *, runner: Optional[Any]
) -> Dict[str, Any]:
    """3점 조명 + 1200×900 히어로 + Draco GLB + glb_audit + consumer.json."""
    lighting = _render(state, "lighting", runner=runner)
    exported = blender_runner.export_glb(
        spec=_runner_spec(state),
        run_dir=Path(state["run_dir"]),
        runner=runner,
    )
    info = exported.get("glb_info")
    stage4 = {
        **lighting,
        "glb": _path_str(exported.get("glb")),
        "glb_info": info.to_dict() if hasattr(info, "to_dict") else (info or {}),
        "glb_sha256": exported.get("sha256"),
        "glb_bytes": exported.get("bytes"),
        "consumer": exported.get("consumer") or {},
        "audit": exported.get("audit") or lighting.get("audit") or {},
    }
    return {"stage4": stage4, "status": "delivered_glb"}


# ---------------------------------------------------------------------------
# 4. 결정론 게이트 (clay / delivery)
# ---------------------------------------------------------------------------


def _gate_cfg_row(gates: Mapping[str, Any], profile: str) -> Mapping[str, Any]:
    profiles = gates.get("profiles") or {}
    return profiles.get(profile) or profiles.get("hero") or {}


def _clay_gate_result(state: Mapping[str, Any]) -> scene3d_audit.AuditResult:
    """clay 단계 게이트. GLB가 아직 없으므로 audit + 렌더만으로 판정한다."""
    from graphs.adapters import mockups  # noqa: PLC0415 - 게이트에서만 쓴다

    spec = state.get("spec") or {}
    profile = str(spec.get("profile") or "hero")
    stage = state.get("stage1") or {}
    audit = stage.get("audit") or {}
    renders = {str(k): Path(str(v)) for k, v in (stage.get("renders") or {}).items()}
    gates = scene3d_audit.load_gates()
    limits = _gate_cfg_row(gates, profile)
    render_cfg = gates.get("render") or {}
    view_w, view_h = (int(value) for value in render_cfg.get("view_size", (768, 576)))
    tolerance = float((gates.get("grounding") or {}).get("tolerance_m", 0.002))
    max_triangles = int(limits.get("max_triangles", 30000))

    rows: List[scene3d_audit.GateRow] = []
    checks: List[str] = []

    def add(gate: str, ok: bool, detail: Any, level: str = contract.ERROR) -> None:
        rows.append(scene3d_audit.GateRow(gate, level, bool(ok), detail))

    mesh = audit.get("mesh") if isinstance(audit, Mapping) else None
    non_manifold = _get(mesh, "non_manifold_edges")
    add(
        "mesh.non_manifold",
        isinstance(non_manifold, int) and non_manifold == 0,
        {"non_manifold_edges": non_manifold},
    )
    loose = _get(mesh, "loose_edges")
    degenerate = _get(mesh, "degenerate_faces")
    add(
        "mesh.loose_or_degenerate",
        isinstance(loose, int)
        and isinstance(degenerate, int)
        and loose == 0
        and degenerate == 0,
        {"loose_edges": loose, "degenerate_faces": degenerate},
    )
    triangles = _get(mesh, "triangles")
    checks.append("triangles_source=audit.mesh")
    add(
        "glb.triangles",
        isinstance(triangles, int) and triangles <= max_triangles,
        {"triangles": triangles, "max": max_triangles, "source": "audit.mesh"},
    )
    if str(spec.get("ground_mode") or "grounded") == "floating":
        add("ground.z_min", True, "floating(exempt)")
    else:
        z_min = _get(audit, "bbox_world", "min")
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

    required_views = tuple(render_cfg.get("views") or blender_runner.RENDER_VIEWS)
    missing = [
        view for view in required_views if not renders.get(view, Path()).is_file()
    ]
    add("render.views", not missing, {"missing": missing})
    bad_sizes = []
    for view in required_views:
        path = renders.get(view)
        if path is None or not path.is_file():
            continue
        size = _file_size(path)
        if size != (view_w, view_h):
            bad_sizes.append({"view": view, "size": list(size) if size else None})
    add(
        "render.view_size",
        not bad_sizes,
        {"expected": [view_w, view_h], "bad": bad_sizes},
    )

    blank_gate = {
        "bleed_mode": "full_bleed",
        "width": view_w,
        "height": view_h,
        "min_bytes": int(render_cfg.get("min_bytes", 8000)),
        "min_stddev": float(render_cfg.get("min_stddev", 6.0)),
        "min_colors": int(render_cfg.get("min_colors", 32)),
        "max_content": 1.0,
    }
    blank_failures = []
    for name, path in renders.items():
        if not path.is_file():
            continue
        verdict = mockups.verify_png(path, blank_gate)
        if not verdict["ok"]:
            failed = [item["name"] for item in verdict["checks"] if not item["ok"]]
            blank_failures.append({"view": name, "failed": failed})
    add("render.not_blank", not blank_failures, {"failures": blank_failures})

    provenance = {
        "blender_version": _get(audit, "blender_version"),
        "engine": _get(audit, "render", "engine"),
        "samples": _get(audit, "render", "samples"),
        "seed": _get(audit, "scene", "seed"),
        "vram": _get(audit, "vram"),
    }
    missing_provenance = [key for key, value in provenance.items() if value is None]
    add(
        "provenance",
        not missing_provenance,
        {"missing": missing_provenance},
        level=contract.WARNING,
    )

    return scene3d_audit.AuditResult(
        profile=profile, rows=tuple(rows), checks=tuple(checks)
    )


def _gate_result(state: Mapping[str, Any], *, final: bool) -> scene3d_audit.AuditResult:
    spec = state.get("spec") or {}
    profile = str(spec.get("profile") or "hero")
    if not final:
        return _clay_gate_result(state)
    stage = state.get("stage4") or {}
    hero = stage.get("hero")
    return scene3d_audit.evaluate(
        audit=stage.get("audit") or {},
        glb=Path(str(stage.get("glb"))),
        renders={str(k): Path(str(v)) for k, v in (stage.get("renders") or {}).items()},
        hero=Path(str(hero)) if hero else None,
        profile=profile,
        ground_mode=str(spec.get("ground_mode") or "grounded"),
    )


def _gate_dict(result: scene3d_audit.AuditResult) -> Dict[str, Any]:
    return {
        "profile": result.profile,
        "ok": result.ok,
        "status": result.status,
        "checks": list(result.checks),
        "gates": result.to_manifest_gates(),
        "issues": [issue.to_dict() for issue in result.issues],
    }


def _promote_findings(
    result: scene3d_audit.AuditResult, rules: Mapping[str, Any]
) -> List[Dict[str, Any]]:
    promote = rules.get("promote") or {}
    default = rules.get("default") or {}
    findings: List[Dict[str, Any]] = []
    for row in result.rows:
        if row.ok or row.level != contract.ERROR:
            continue
        rule = promote.get(row.gate) or default
        findings.append(
            {
                "severity": str(rule.get("severity") or "minor"),
                "location": str(rule.get("location") or row.gate),
                "fix": str(rule.get("fix") or "게이트 지적을 확인하라."),
                "code": row.gate,
            }
        )
    return findings


# ---------------------------------------------------------------------------
# 5. 4뷰 VLM 비평 / rules_only 폴백
# ---------------------------------------------------------------------------


def _build_llm(role: str, state: Mapping[str, Any], llm_factory: Optional[Any]) -> Any:
    spec = state.get("spec") or {}
    overrides = (
        spec.get("model_roles")
        if isinstance(spec.get("model_roles"), Mapping)
        else None
    )
    if llm_factory is not None:
        return llm_factory(role, graph_env=GRAPH_ENV, overrides=overrides)
    return llm_module.node_model(role, graph_env=GRAPH_ENV, overrides=overrides)


def _is_vision_error(exc: BaseException) -> bool:
    for attr in ("status_code", "http_status", "code"):
        if getattr(exc, attr, None) in (400, 415):
            return True
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) in (400, 415):
        return True
    text = str(exc).lower()
    return any(
        token in text
        for token in ("image", "vision", "unsupported", "content type", "multimodal")
    )


def _critique_images(
    state: Mapping[str, Any], *, final: bool
) -> Tuple[List[Tuple[str, Path]], List[str]]:
    """(이름, 경로) 목록과 경고를 만든다. 4뷰(+히어로) + 선택적 확대 패치."""
    stage = state.get("stage4" if final else "stage1") or {}
    renders = {str(k): Path(str(v)) for k, v in (stage.get("renders") or {}).items()}
    images: List[Tuple[str, Path]] = []
    for view in blender_runner.RENDER_VIEWS:
        if view in renders and renders[view].is_file():
            images.append((f"{view} view", renders[view]))
    hero = stage.get("hero")
    if final and hero and Path(str(hero)).is_file():
        images.append(("hero view", Path(str(hero))))
    warnings: List[str] = []
    prompts = _read_json(PROMPTS_PATH) if PROMPTS_PATH.is_file() else {}
    max_patches = int(prompts.get("max_zoom_patches", 1) or 0)
    if max_patches > 0 and images:
        source = renders.get("three_quarter") or renders.get("front") or images[0][1]
        try:
            size = _file_size(source)
            if size:
                width, height = size
                region = {
                    "kind": "silhouette",
                    "tag": "center",
                    "x": int(width * 0.25),
                    "y": int(height * 0.25),
                    "w": int(width * 0.5),
                    "h": int(height * 0.5),
                }
                patches = zoom_patches.crop_patches(
                    source,
                    [region],
                    Path(state["run_dir"]) / "critique_patches",
                    max_patches=max_patches,
                )
                for patch in patches:
                    images.append(("zoom patch", Path(str(patch["path"]))))
        except Exception as exc:  # noqa: BLE001 - 확대는 additive다
            warnings.append(f"zoom_patches 생략: {exc}")
    return images, warnings


def _vlm_findings(
    state: Mapping[str, Any],
    *,
    final: bool,
    result: scene3d_audit.AuditResult,
    llm_factory: Optional[Any],
) -> List[Dict[str, Any]]:
    prompts = _read_json(PROMPTS_PATH)
    images, _warnings = _critique_images(state, final=final)
    if not images:
        raise Scene3DCraftError("비평할 렌더가 없다")
    label = "final" if final else "clay"
    candidate = {
        "images": [str(path) for _name, path in images],
        "image_labels": [name for name, _path in images],
    }
    max_images = max(int(prompts.get("max_attach_images", 6) or 6), len(images))
    blocks = image_content_blocks(candidate, label, Path.cwd(), max_images=max_images)
    prompt = ChatPromptTemplate.from_messages(
        [("system", str(prompts["system"])), ("human", str(prompts["user"]))]
    )
    gate_issues = json.dumps(
        [issue.to_dict() for issue in result.issues], ensure_ascii=False
    )
    messages = prompt.format_messages(
        brief=str(state.get("brief") or ""),
        domain=str(state.get("domain") or ""),
        stage=label,
        gate_issues=gate_issues or "[]",
    )
    messages = attach_image_blocks(messages, blocks)
    model = _build_llm("critique", state, llm_factory)
    structured = model.with_structured_output(Scene3DCritiqueOutput)
    output = structured.invoke(ChatPromptValue(messages=messages))
    findings = []
    for finding in getattr(output, "findings", []) or []:
        if hasattr(finding, "model_dump"):
            findings.append(finding.model_dump())
        elif isinstance(finding, Mapping):
            findings.append(dict(finding))
    return findings


def _critique(
    state: Scene3DState, *, final: bool, llm_factory: Optional[Any]
) -> Dict[str, Any]:
    result = _gate_result(state, final=final)
    rules = (
        _read_json(CRITIQUE_RULES_PATH)
        if CRITIQUE_RULES_PATH.is_file()
        else {"promote": {}, "default": {}}
    )
    rules_findings = _promote_findings(result, rules)
    spec = state.get("spec") or {}
    base = {"gate_status": result.status, "rules_findings": rules_findings}

    if bool(spec.get("skip_llm", False)):
        return {
            **base,
            "mode": "rules_only",
            "reason": "skip_llm",
            "findings": rules_findings,
        }
    if spec.get("vision", True) is False:
        return {
            **base,
            "mode": "rules_only",
            "reason": "vision_unavailable",
            "findings": rules_findings,
        }
    try:
        findings = _vlm_findings(
            state, final=final, result=result, llm_factory=llm_factory
        )
        return {**base, "mode": "vlm", "reason": "", "findings": findings}
    except Exception as exc:  # noqa: BLE001 - 비전 실패는 절대 그래프를 죽이지 않는다
        reason = "vision_unavailable" if _is_vision_error(exc) else "llm_error"
        return {
            **base,
            "mode": "rules_only",
            "reason": reason,
            "findings": rules_findings,
        }


def critique_clay_node(
    state: Scene3DState, *, llm_factory: Optional[Any] = None
) -> Dict[str, Any]:
    critique = _critique(state, final=False, llm_factory=llm_factory)
    return {
        "critique_clay": critique,
        "findings": critique["findings"],
        "status": "clay_critiqued",
    }


def critique_final_node(
    state: Scene3DState, *, llm_factory: Optional[Any] = None
) -> Dict[str, Any]:
    critique = _critique(state, final=True, llm_factory=llm_factory)
    return {
        "critique_final": critique,
        "findings": critique["findings"],
        "status": "final_critiqued",
    }


# ---------------------------------------------------------------------------
# 6. 게이트 노드 (options·digest 기록)
# ---------------------------------------------------------------------------


def _digest_entry(state: Mapping[str, Any], *, final: bool) -> str:
    stage = state.get("stage4" if final else "stage1") or {}
    renders = {
        str(view): _sha_or_none(path)
        for view, path in (stage.get("renders") or {}).items()
    }
    if not final:
        return artifacts.sha256_json(
            {"stage": "clay", "renders": renders, "audit": stage.get("audit")}
        )
    return artifacts.sha256_json(
        {
            "stage": "final",
            "glb_sha256": _sha_or_none(stage.get("glb")),
            "hero": _sha_or_none(stage.get("hero")),
            "renders": renders,
            "glb_audit": stage.get("glb_info"),
            "audit": stage.get("audit"),
        }
    )


def clay_digest(state: Mapping[str, Any]) -> str:
    return _digest_entry(state, final=False)


def final_digest(state: Mapping[str, Any]) -> str:
    return _digest_entry(state, final=True)


def clay_gate_node(state: Scene3DState) -> Dict[str, Any]:
    result = _clay_gate_result(state)
    digest = clay_digest(state)
    stage = state.get("stage1") or {}
    options = [
        {
            "id": "clay",
            "label": "형태 잠금",
            "renders": stage.get("renders") or {},
            "audit_summary": {
                "triangles": _get(stage.get("audit"), "mesh", "triangles"),
                "non_manifold_edges": _get(
                    stage.get("audit"), "mesh", "non_manifold_edges"
                ),
            },
            "gate_status": result.status,
        }
    ]
    return {
        **hitl.pending(gate="clay", options=options, digest=digest),
        "clay_gate": {**_gate_dict(result), "digest": digest},
        "status": "clay_gated",
    }


def delivery_gate_node(state: Scene3DState) -> Dict[str, Any]:
    result = _gate_result(state, final=True)
    digest = final_digest(state)
    stage = state.get("stage4") or {}
    options = [
        {
            "id": "deliver",
            "label": "납품 승인",
            "glb": stage.get("glb"),
            "glb_sha256": stage.get("glb_sha256"),
            "hero": stage.get("hero"),
            "renders": stage.get("renders") or {},
            "gate_status": result.status,
        }
    ]
    return {
        **hitl.pending(gate="deliver", options=options, digest=digest),
        "delivery_gate": {**_gate_dict(result), "digest": digest},
        "status": "delivery_gated",
    }


# ---------------------------------------------------------------------------
# 7. HITL 노드 (interrupt_before 대상)
# ---------------------------------------------------------------------------


def clay_hitl_node(state: Scene3DState) -> Dict[str, Any]:
    """형태 잠금 승인. 지문이 바뀌었거나 렌더가 사라지면 stale로 끝낸다."""
    spec = state.get("spec") or {}
    if str(spec.get("hitl") or "normal") == "auto":
        return {
            "approval_status": hitl.APPROVED,
            "selection": ["clay"],
            "status": "clay_approved",
        }
    recorded = state.get("digest")
    current = clay_digest(state)
    result = hitl.check(
        state, digest=current, allowed=["clay"], require_selection=False
    )
    if result.status == hitl.REJECTED:
        return {"status": "rejected"}
    if result.status == hitl.STALE:
        return {"status": "stale", "stale_reason": result.reason}
    if result.approved():
        return {
            "approval_status": hitl.APPROVED,
            "selection": ["clay"],
            "status": "clay_approved",
        }
    return {
        **hitl.pending(
            gate="clay",
            options=state.get("options") or [],
            digest=recorded,
        ),
        "status": "clay_pending",
    }


def final_hitl_node(state: Scene3DState) -> Dict[str, Any]:
    """납품 승인. 승인 없이는 write_artifacts에 도달하지 않는다."""
    spec = state.get("spec") or {}
    if str(spec.get("hitl") or "normal") == "auto":
        return {
            "approval_status": hitl.APPROVED,
            "selection": ["deliver"],
            "status": "final_approved",
        }
    recorded = state.get("digest")
    current = final_digest(state)
    result = hitl.check(
        state, digest=current, allowed=["deliver"], require_selection=False
    )
    if result.status == hitl.REJECTED:
        return {"status": "rejected"}
    if result.status == hitl.STALE:
        return {"status": "stale", "stale_reason": result.reason}
    if result.approved():
        return {
            "approval_status": hitl.APPROVED,
            "selection": ["deliver"],
            "status": "final_approved",
        }
    return {
        **hitl.pending(
            gate="deliver",
            options=state.get("options") or [],
            digest=recorded,
        ),
        "status": "final_pending",
    }


def route_after_clay_hitl(state: Scene3DState) -> str:
    return "stage2_camera" if state.get("status") == "clay_approved" else END


def route_after_final_hitl(state: Scene3DState) -> str:
    return "write_artifacts" if state.get("status") == "final_approved" else END


# ---------------------------------------------------------------------------
# 8. write_artifacts — core/artifacts 매니페스트
# ---------------------------------------------------------------------------


def _critique_summary(critique: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "mode": critique.get("mode"),
        "reason": critique.get("reason"),
        "gate_status": critique.get("gate_status"),
        "findings": list(critique.get("findings") or []),
    }


def _commands_summary() -> List[Dict[str, str]]:
    rows = [
        {"stage": stage, "template": blender_runner.STAGE_TEMPLATES[stage]}
        for stage in (*blender_runner.STAGES, "glb")
    ]
    return rows


def write_artifacts_node(state: Scene3DState) -> Dict[str, Any]:
    """manifest.json을 남긴다(승인 뒤에만 도달한다)."""
    run_dir = Path(str(state["run_dir"]))
    stage4 = state.get("stage4") or {}
    clay_gate = state.get("clay_gate") or {}
    delivery_gate = state.get("delivery_gate") or {}
    spec = state.get("spec") or {}

    gates: List[Dict[str, Any]] = []
    for row in clay_gate.get("gates") or []:
        gates.append({**dict(row), "group": "clay"})
    for row in delivery_gate.get("gates") or []:
        gates.append({**dict(row), "group": "deliver"})
    gate_ok = bool(clay_gate.get("ok")) and bool(delivery_gate.get("ok"))
    error_fail = any(
        row.get("level") == contract.ERROR and not row.get("ok") for row in gates
    )
    status = "ok" if gate_ok and not error_fail else "failed"

    entries: List[Dict[str, Any]] = []
    for view, path in (stage4.get("renders") or {}).items():
        entries.append(
            artifacts.artifact_entry(
                str(path), root=run_dir, extra={"role": f"view:{view}"}
            )
        )
    hero = stage4.get("hero")
    if hero and Path(str(hero)).is_file():
        entries.append(
            artifacts.artifact_entry(str(hero), root=run_dir, extra={"role": "hero"})
        )
    glb = stage4.get("glb")
    if glb and Path(str(glb)).is_file():
        entries.append(
            artifacts.artifact_entry(str(glb), root=run_dir, extra={"role": "glb"})
        )
    for name in ("audit.json", "consumer.json"):
        candidate = run_dir / name
        if candidate.is_file():
            entries.append(
                artifacts.artifact_entry(candidate, root=run_dir, extra={"role": name})
            )

    brief = str(state.get("brief") or "")
    manifest = artifacts.build_manifest(
        run_id=str(state.get("run_id") or run_dir.name),
        kind="scene3d_craft",
        inputs={
            "brief_sha256": artifacts.sha256_bytes(brief.encode("utf-8")),
            "spec_sha256": artifacts.sha256_json(
                {
                    "domain": state.get("domain"),
                    "profile": spec.get("profile"),
                    "scene_spec": state.get("scene_spec"),
                }
            ),
        },
        artifacts=entries,
        gates=gates,
        commands=_commands_summary(),
        status=status,
        meta={
            "blender_version": _get(stage4.get("audit"), "blender_version"),
            "templates": blender_runner.template_digests(),
            "model_roles_used": dict(state.get("model_roles_used") or {}),
            "hitl": str(spec.get("hitl") or "normal"),
            "domain": state.get("domain"),
            "profile": spec.get("profile"),
            "scene_spec": state.get("scene_spec"),
            "warnings": list(state.get("warnings") or []),
            "critique": {
                "clay": _critique_summary(state.get("critique_clay") or {}),
                "final": _critique_summary(state.get("critique_final") or {}),
            },
            "consumer": stage4.get("consumer") or {},
            "digests": {
                "clay": clay_gate.get("digest"),
                "final": delivery_gate.get("digest"),
            },
        },
    )
    path = artifacts.write_manifest(run_dir, manifest)
    return {"manifest": manifest, "manifest_path": str(path), "status": "delivered"}


# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------


def build_scene3d_craft_graph(
    checkpointer: Optional[Any] = None,
    interrupt_before: Optional[Sequence[str]] = None,
    *,
    runner: Optional[Any] = None,
    llm_factory: Optional[Any] = None,
):
    """`scene3d_craft` StateGraph를 조립한다. `runner`·`llm_factory`는 테스트 주입점."""
    builder = StateGraph(Scene3DState)

    builder.add_node(
        "prepare_brief", partial(prepare_brief_node, llm_factory=llm_factory)
    )
    builder.add_node("stage1_clay", partial(stage1_clay_node, runner=runner))
    builder.add_node(
        "critique_clay", partial(critique_clay_node, llm_factory=llm_factory)
    )
    builder.add_node("clay_gate", clay_gate_node)
    builder.add_node("clay_hitl", clay_hitl_node)
    builder.add_node("stage2_camera", partial(stage2_camera_node, runner=runner))
    builder.add_node("stage3_materials", partial(stage3_materials_node, runner=runner))
    builder.add_node(
        "stage4_lighting_and_glb", partial(stage4_lighting_and_glb_node, runner=runner)
    )
    builder.add_node(
        "critique_final", partial(critique_final_node, llm_factory=llm_factory)
    )
    builder.add_node("delivery_gate", delivery_gate_node)
    builder.add_node("final_hitl", final_hitl_node)
    builder.add_node("write_artifacts", write_artifacts_node)

    builder.add_edge(START, "prepare_brief")
    builder.add_edge("prepare_brief", "stage1_clay")
    builder.add_edge("stage1_clay", "critique_clay")
    builder.add_edge("critique_clay", "clay_gate")
    builder.add_edge("clay_gate", "clay_hitl")
    builder.add_conditional_edges(
        "clay_hitl",
        route_after_clay_hitl,
        {"stage2_camera": "stage2_camera", END: END},
    )
    builder.add_edge("stage2_camera", "stage3_materials")
    builder.add_edge("stage3_materials", "stage4_lighting_and_glb")
    builder.add_edge("stage4_lighting_and_glb", "critique_final")
    builder.add_edge("critique_final", "delivery_gate")
    builder.add_edge("delivery_gate", "final_hitl")
    builder.add_conditional_edges(
        "final_hitl",
        route_after_final_hitl,
        {"write_artifacts": "write_artifacts", END: END},
    )
    builder.add_edge("write_artifacts", END)

    if interrupt_before is None:
        interrupt_before = ["clay_hitl", "final_hitl"]
    return builder.compile(
        checkpointer=checkpointer, interrupt_before=list(interrupt_before)
    )


#: LangGraph 서버 진입점(normal = 2-stop). strict는 `stage3_materials`를 추가한다.
#: `hitl="auto"`는 컴파일 시 `interrupt_before=[]`로 별도 빌드한다.
graph = build_scene3d_craft_graph()


__all__ = [
    "CONFIG_DIR",
    "CRITIQUE_RULES_PATH",
    "GRAPH_ENV",
    "PROMPTS_PATH",
    "RUNNER_SPEC_KEYS",
    "Scene3DCraftError",
    "Scene3DCritiqueOutput",
    "Scene3DState",
    "build_scene3d_craft_graph",
    "clay_digest",
    "clay_gate_node",
    "clay_hitl_node",
    "critique_clay_node",
    "critique_final_node",
    "delivery_gate_node",
    "final_digest",
    "final_hitl_node",
    "graph",
    "prepare_brief_node",
    "route_after_clay_hitl",
    "route_after_final_hitl",
    "stage1_clay_node",
    "stage2_camera_node",
    "stage3_materials_node",
    "stage4_lighting_and_glb_node",
    "write_artifacts_node",
]
