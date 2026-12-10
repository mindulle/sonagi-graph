"""blender_runner — gp66 온디맨드 Blender 4.2 LTS 4스테이지 러너 (GRAPH-171).

그래프 없이 쓰는 라이브러리다. `run_pipeline()` 한 번으로 clay → camera →
materials → lighting(+히어로) → Draco GLB 익스포트를 원격에서 돌리고 산출물을
로컬로 당긴다. GPU 가드·전송·VRAM 복귀는 `gpu_host`가 소유한다.

## 실행 규약(고정)

```
ssh -o BatchMode=yes -o ConnectTimeout=10 mindulle-gp66-windows \\
  'wsl -d Ubuntu -- /home/mindulle/blender-ondemand/current/blender \\
     --factory-startup --background \\
     --python <remote>/stage_mesh.py -- --spec <remote>/clay_spec.json'
```

- `--factory-startup`: 사용자 애드온·환경설정 비의존(결정론·보안). 오토익스큐트 없음.
- 작업 디렉터리는 `remote_root/runs/<run_id>/` 전용. 공유 호스트를 지우지 않는다.
- 스테이지 타임아웃: 가드 30s·clay 240s·camera 180s·materials 180s·glb 420s.
  타임아웃은 재시도하지 않는다(같은 실패를 두 번 기다리지 않는다).
- 전송 계층만 재시도(ssh 255). Blender 비정상 종료는 결정론적 실패다.

## 임의 코드 실행 차단

LLM·브리프는 파이썬을 쓰지 않는다. `scene_spec`은 `spec_schema.json`(폐쇄 어휘)로
검증하고, 원격에는 저장소 정본 템플릿 5개만 올린다. `--enable-autoexec` 금지.

사용::

    from graphs.adapters import blender_runner as runner

    paths = runner.Scene3DPaths()
    runner.probe(paths=paths)                    # GPU·Blender 버전
    runner.render_stage(stage="clay", spec=spec, run_dir=Path("/tmp/run-1"))
    runner.run_pipeline(spec=spec, run_dir=Path("/tmp/run-1"))
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from graphs.adapters import glb_audit, gpu_host
from graphs.core import artifacts

Runner = Callable[..., Any]

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config" / "scene3d"
SCRIPTS_DIR = CONFIG_DIR / "scripts"
SPEC_SCHEMA_PATH = CONFIG_DIR / "spec_schema.json"
DOMAINS_PATH = CONFIG_DIR / "domains.json"
MATERIALS_PATH = CONFIG_DIR / "materials.json"

STAGES: tuple[str, ...] = ("clay", "camera", "materials", "lighting")
STAGE_TEMPLATES: Dict[str, str] = {
    "clay": "stage_mesh.py",
    "camera": "stage_camera.py",
    "materials": "stage_materials.py",
    "lighting": "stage_lighting.py",
    "glb": "export_glb.py",
}
ALL_TEMPLATES: tuple[str, ...] = (
    "stage_mesh.py",
    "stage_camera.py",
    "stage_materials.py",
    "stage_lighting.py",
    "export_glb.py",
)
STAGE_TIMEOUTS: Dict[str, float] = {
    "guard": 30,
    "clay": 240,
    "camera": 180,
    "materials": 180,
    "lighting": 300,
    "glb": 420,
}
STAGE_SAMPLES: Dict[str, int] = {
    "clay": 36,
    "camera": 36,
    "materials": 48,
    "lighting": 64,
}
RENDER_VIEWS: tuple[str, ...] = ("front", "side", "top", "three_quarter")
HERO_NAME = "hero.png"
GLB_NAME = "scene.glb"
AUDIT_NAME = "audit.json"
CONSUMER_NAME = "consumer.json"

#: `scene_spec.texture` 기본값 — 5 MB 게이트와 2K가 공존하는 유일한 조합.
DEFAULT_TEXTURE = {
    "max_dimension": 2048,
    "format": "WEBP",
    "channel_pack": "ORM",
}


class SceneSpecError(gpu_host.Scene3DError):
    """`scene_spec`이 폐쇄 어휘 스키마를 위반했다(경고가 아니라 거부)."""


class DomainNotAllowed(SceneSpecError):
    """유기적 인물·캐릭터 등 파이프라인 범위 밖 도메인(입구 가드레일)."""


@dataclass(frozen=True)
class Scene3DPaths(gpu_host.GpuHostPaths):
    """gp66 3D 실행 경로. 기본값은 Phase 1 실측 환경 그대로다."""

    blender: str = "current/blender"
    render_views: tuple = RENDER_VIEWS


def _read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(path: Path, payload: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def spec_schema() -> Dict[str, Any]:
    return _read_json(SPEC_SCHEMA_PATH)


def domains_config() -> Dict[str, Any]:
    return _read_json(DOMAINS_PATH)


def materials_config() -> Dict[str, Any]:
    return _read_json(MATERIALS_PATH)


# ------------------------------------------------------------------ 스키마 검증


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, Mapping)
    if expected == "array":
        return isinstance(value, (list, tuple))
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    return True


def _validate_node(value: Any, schema: Mapping[str, Any], path: str) -> None:
    expected = schema.get("type")
    if expected and not _type_ok(value, str(expected)):
        raise SceneSpecError(f"{path}: {expected} 기대, {type(value).__name__} 받음")
    if "enum" in schema and value not in schema["enum"]:
        raise SceneSpecError(f"{path}: 허용 값이 아니다 — {value!r}")
    if isinstance(value, str) and "maxLength" in schema:
        if len(value) > int(schema["maxLength"]):
            raise SceneSpecError(f"{path}: 길이 {len(value)} > {schema['maxLength']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and float(value) < float(schema["minimum"]):
            raise SceneSpecError(f"{path}: {value} < 최소 {schema['minimum']}")
        if "maximum" in schema and float(value) > float(schema["maximum"]):
            raise SceneSpecError(f"{path}: {value} > 최대 {schema['maximum']}")
    if isinstance(value, Mapping) and expected in (None, "object"):
        properties = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in value:
                raise SceneSpecError(f"{path}: 필수 키가 없다 — {key}")
        if schema.get("additionalProperties") is False:
            unknown = [key for key in value if key not in properties]
            if unknown:
                raise SceneSpecError(f"{path}: 허용되지 않은 키 — {unknown}")
        for key, subschema in properties.items():
            if key in value:
                _validate_node(value[key], subschema, f"{path}.{key}")
    if isinstance(value, (list, tuple)) and expected in (None, "array"):
        if "minItems" in schema and len(value) < int(schema["minItems"]):
            raise SceneSpecError(f"{path}: 항목 {len(value)} < {schema['minItems']}")
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            raise SceneSpecError(f"{path}: 항목 {len(value)} > {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for index, item in enumerate(value):
                _validate_node(item, item_schema, f"{path}[{index}]")


def validate_scene_spec(
    spec: Mapping[str, Any], *, schema: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    """`spec`을 폐쇄 어휘 JSON 스키마로 검증한다. 위반은 `SceneSpecError`."""
    if not isinstance(spec, Mapping):
        raise SceneSpecError("spec이 매핑(dict)이 아니다")
    schema = dict(schema) if schema is not None else spec_schema()
    _validate_node(spec, schema, "spec")
    materials = materials_config()
    presets = materials.get("presets") or {}
    for index, entry in enumerate(
        (spec.get("scene_spec") or {}).get("materials") or []
    ):
        preset_id = entry.get("preset_id") if isinstance(entry, Mapping) else None
        if preset_id not in presets:
            raise SceneSpecError(
                f"spec.scene_spec.materials[{index}]: 미지의 재질 프리셋 {preset_id!r}"
                f" (가능: {', '.join(sorted(presets))})"
            )
    lighting = ((spec.get("scene_spec") or {}).get("lighting") or {}).get("preset_id")
    if lighting not in (materials.get("lighting_presets") or {}):
        raise SceneSpecError(
            f"spec.scene_spec.lighting: 미지의 조명 프리셋 {lighting!r}"
            f" (가능: {', '.join(sorted(materials.get('lighting_presets') or {}))})"
        )
    return dict(spec)


def _term_hits(text: str, terms: Sequence[str]) -> List[str]:
    lowered = text.lower()
    hits: List[str] = []
    for term in terms:
        needle = str(term).lower()
        if needle.isascii():
            pattern = r"(?<![a-z])" + re.escape(needle) + r"(?![a-z])"
            if re.search(pattern, lowered):
                hits.append(str(term))
        elif needle in lowered:
            hits.append(str(term))
    return hits


def guard_domain(
    *,
    domain: str,
    brief: str = "",
    allow_organic_character: bool = False,
) -> Dict[str, Any]:
    """입구 가드레일. 인물·캐릭터 절차 생성은 13초를 쓰기 전에 거른다."""
    config = domains_config()
    allowed = config.get("allowed") or {}
    if domain not in allowed:
        raise DomainNotAllowed(
            f"도메인 '{domain}'은 허용목록 밖이다 (가능: {', '.join(sorted(allowed))})"
        )
    hits = _term_hits(brief or "", config.get("reject_terms") or [])
    if hits and not allow_organic_character:
        raise DomainNotAllowed(
            f"{config.get('reject_message', '허용되지 않은 도메인이다.')} "
            f"(매칭: {', '.join(hits)})"
        )
    return {
        "allowed": True,
        "domain": domain,
        "matched": hits,
        "overridden": bool(hits),
        "warning": (
            "allow_organic_character=true — 인물·캐릭터 어휘를 경고와 함께 통과시켰다."
            if hits
            else ""
        ),
        "ground_mode": (allowed.get(domain) or {}).get("ground_mode", "grounded"),
        "profile": (allowed.get(domain) or {}).get("default_profile", "hero"),
    }


def prepare_spec(
    *,
    spec: Mapping[str, Any],
    stage: str,
    remote_dir: str,
    paths: Optional[Scene3DPaths] = None,
) -> Dict[str, Any]:
    """검증된 spec을 원격 템플릿이 소비하는 형태로 전개한다(프리셋 해석 포함)."""
    paths = paths or Scene3DPaths()
    if stage not in STAGE_TEMPLATES:
        raise SceneSpecError(f"미지의 스테이지: {stage}")
    validate_scene_spec(spec)
    config = materials_config()
    presets = config.get("presets") or {}
    lighting_presets = config.get("lighting_presets") or {}
    scene_spec = dict(spec.get("scene_spec") or {})
    resolved = []
    for entry in scene_spec.get("materials") or []:
        preset_id = str(entry["preset_id"])
        preset = dict(presets[preset_id])
        resolved.append({"preset_id": preset_id, "name": preset_id, **preset})
    lighting_id = str((scene_spec.get("lighting") or {})["preset_id"])
    texture = dict(DEFAULT_TEXTURE)
    texture.update(scene_spec.get("texture") or {})
    guard = guard_domain(
        domain=str(spec["domain"]),
        brief=str(scene_spec.get("label") or ""),
        allow_organic_character=bool(spec.get("allow_organic_character")),
    )
    profile = str(spec.get("profile") or guard["profile"])
    ground_mode = str(spec.get("ground_mode") or guard["ground_mode"])
    return {
        "schema": 1,
        "stage": stage,
        "domain": str(spec["domain"]),
        "profile": profile,
        "ground_mode": ground_mode,
        "allow_blender_major": bool(spec.get("allow_blender_major")),
        "scene": {
            "domain": str(spec["domain"]),
            "units": "m",
            "seed": int(scene_spec["seed"]),
        },
        "camera": dict(scene_spec["camera"]),
        "materials": resolved,
        "lighting": {"preset_id": lighting_id, **dict(lighting_presets[lighting_id])},
        "decimate": dict(scene_spec.get("decimate") or {}),
        "texture": texture,
        "textures": [],
        "label": str(scene_spec.get("label") or ""),
        "render": {"samples": STAGE_SAMPLES.get(stage, 64)},
        "remote_dir": remote_dir,
    }


# ------------------------------------------------------------------ 템플릿 전송


def template_digests() -> Dict[str, str]:
    """저장소 정본 템플릿 5개의 sha256(재현성 — manifest.meta.templates)."""
    digests: Dict[str, str] = {}
    for name in ALL_TEMPLATES:
        path = SCRIPTS_DIR / name
        if not path.is_file():
            raise gpu_host.ArtifactMissing(f"Blender 템플릿이 없다: {path}")
        digests[name] = artifacts.sha256_file(path)
    return digests


def push_templates(
    remote_dir: str,
    *,
    paths: Optional[Scene3DPaths] = None,
    runner: Optional[Runner] = None,
    names: Sequence[str] = ALL_TEMPLATES,
) -> Dict[str, str]:
    """정본 템플릿을 원격 실행 디렉터리로 올린다(임의 코드 없음)."""
    paths = paths or Scene3DPaths()
    digests: Dict[str, str] = {}
    for name in names:
        local = SCRIPTS_DIR / name
        if not local.is_file():
            raise gpu_host.ArtifactMissing(f"Blender 템플릿이 없다: {local}")
        gpu_host.push_file(
            local,
            f"{remote_dir}/{name}",
            paths=paths,
            runner=runner,
            what=f"템플릿 업로드({name})",
        )
        digests[name] = artifacts.sha256_file(local)
    return digests


# ------------------------------------------------------------------ 스테이지 실행


def _load_audit(path: Path) -> Dict[str, Any]:
    target = Path(path)
    if not target.is_file():
        raise gpu_host.ArtifactMissing(f"Blender 감사 사이드카가 없다: {target}")
    payload = _read_json(target)
    if not isinstance(payload, dict):
        raise gpu_host.ArtifactMissing(f"audit.json이 객체가 아니다: {target}")
    return payload


def _collect_renders(run_dir: Path, views: Sequence[str]) -> Dict[str, Path]:
    renders: Dict[str, Path] = {}
    missing: List[str] = []
    for view in views:
        candidate = Path(run_dir) / f"{view}.png"
        if not candidate.is_file():
            missing.append(view)
            continue
        renders[view] = candidate
    if missing:
        raise gpu_host.ArtifactMissing(f"렌더가 없다: {missing} (run_dir={run_dir})")
    return renders


def _run_template(
    *,
    stage: str,
    payload: Mapping[str, Any],
    run_dir: Path,
    paths: Scene3DPaths,
    runner: Optional[Runner],
    timeout: Optional[float],
) -> Dict[str, str]:
    run_id = run_dir.name
    remote_dir = payload.get("remote_dir") or paths.remote_run(run_id)
    template = STAGE_TEMPLATES[stage]
    digests = push_templates(remote_dir, paths=paths, runner=runner, names=[template])
    local_spec = _write_json(run_dir / f"{stage}_spec.json", payload)
    gpu_host.push_file(
        local_spec,
        f"{remote_dir}/{local_spec.name}",
        paths=paths,
        runner=runner,
        what=f"{stage} spec 업로드",
    )
    argv = gpu_host.blender_argv(
        paths, f"{remote_dir}/{template}", f"{remote_dir}/{local_spec.name}"
    )
    gpu_host.call(
        argv,
        runner=runner,
        timeout=timeout or STAGE_TIMEOUTS[stage],
        log=run_dir / "commands.jsonl",
        what=f"Blender {stage}",
    )
    return digests


def render_stage(
    *,
    stage: str,
    spec: Mapping[str, Any],
    run_dir: Path,
    paths: Optional[Scene3DPaths] = None,
    runner: Optional[Runner] = None,
    timeout: Optional[float] = None,
    guard: bool = True,
) -> Dict[str, Any]:
    """clay/camera/materials/lighting 한 스테이지를 돌리고 산출물을 당긴다."""
    if stage not in STAGES:
        raise SceneSpecError(f"렌더 스테이지는 {STAGES} 중 하나다: {stage}")
    paths = paths or Scene3DPaths()
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    remote_dir = paths.remote_run(run_dir.name)
    payload = prepare_spec(spec=spec, stage=stage, remote_dir=remote_dir, paths=paths)
    if guard:
        gpu_host.check_gpu_idle(paths=paths, runner=runner)
    started = time.monotonic()
    digests = _run_template(
        stage=stage,
        payload=payload,
        run_dir=run_dir,
        paths=paths,
        runner=runner,
        timeout=timeout,
    )
    gpu_host.pull_tree(remote_dir, run_dir, paths=paths, runner=runner)
    audit = _load_audit(run_dir / AUDIT_NAME)
    renders = _collect_renders(run_dir, paths.render_views)
    hero = run_dir / HERO_NAME
    return {
        "stage": stage,
        "audit": audit,
        "renders": renders,
        "hero": hero if hero.is_file() else None,
        "remote_dir": remote_dir,
        "templates": digests,
        "local_seconds": round(time.monotonic() - started, 2),
    }


def export_glb(
    *,
    spec: Mapping[str, Any],
    run_dir: Path,
    paths: Optional[Scene3DPaths] = None,
    runner: Optional[Runner] = None,
    timeout: Optional[float] = None,
    guard: bool = False,
) -> Dict[str, Any]:
    """Draco GLB를 익스포트하고 `glb_audit.inspect()`로 오프라인 감사한다."""
    paths = paths or Scene3DPaths()
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    remote_dir = paths.remote_run(run_dir.name)
    payload = prepare_spec(spec=spec, stage="glb", remote_dir=remote_dir, paths=paths)
    if guard:
        gpu_host.check_gpu_idle(paths=paths, runner=runner)
    digests = _run_template(
        stage="glb",
        payload=payload,
        run_dir=run_dir,
        paths=paths,
        runner=runner,
        timeout=timeout,
    )
    gpu_host.pull_tree(remote_dir, run_dir, paths=paths, runner=runner)
    candidates = [run_dir / GLB_NAME, *sorted(run_dir.glob("*.glb"))]
    glb_path = next((path for path in candidates if path.is_file()), None)
    if glb_path is None:
        raise gpu_host.ArtifactMissing(f"GLB가 없다: {run_dir}")
    info = glb_audit.inspect(glb_path)
    audit = _load_audit(run_dir / AUDIT_NAME)
    consumer_path = run_dir / CONSUMER_NAME
    consumer = (
        _read_json(consumer_path) if consumer_path.is_file() else consumer_for(info)
    )
    return {
        "stage": "glb",
        "glb": glb_path,
        "audit": audit,
        "glb_info": info,
        "bytes": info.bytes,
        "sha256": info.glb_sha256,
        "consumer": consumer,
        "remote_dir": remote_dir,
        "templates": digests,
    }


def consumer_for(info: glb_audit.GlbInfo) -> Dict[str, Any]:
    """Three.js 소비자 힌트. Draco는 로더 설정이 없으면 **조용히 실패**한다."""
    used = list(info.extensions_used)
    hint = "GLTFLoader"
    if glb_audit.draco_compressed(info):
        hint = "DRACOLoader + GLTFLoader"
    needs_environment = glb_audit.TRANSMISSION in used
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
            if needs_environment
            else None
        ),
    }


def probe(
    *, paths: Optional[Scene3DPaths] = None, runner: Optional[Runner] = None
) -> Dict[str, Any]:
    """GPU·VRAM·ComfyUI·Blender 버전을 한 왕복으로 읽는다(렌더 없음)."""
    return gpu_host.probe_host(paths=paths or Scene3DPaths(), runner=runner)


def run_pipeline(
    *,
    spec: Mapping[str, Any],
    run_dir: Path,
    paths: Optional[Scene3DPaths] = None,
    runner: Optional[Runner] = None,
    guard: bool = True,
    assert_release: bool = True,
) -> Dict[str, Any]:
    """4스테이지 렌더 + GLB 익스포트를 한 번에. GPU 가드는 앞뒤로 검증한다."""
    paths = paths or Scene3DPaths()
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    guard_domain(
        domain=str(spec["domain"]),
        brief=str((spec.get("scene_spec") or {}).get("label") or ""),
        allow_organic_character=bool(spec.get("allow_organic_character")),
    )
    validate_scene_spec(spec)
    idle = gpu_host.check_gpu_idle(paths=paths, runner=runner) if guard else None
    templates = template_digests()
    result: Dict[str, Any] = {
        "run_id": run_dir.name,
        "domain": str(spec["domain"]),
        "profile": str(spec.get("profile") or "hero"),
        "stages": {},
        "templates": templates,
        "guard": idle,
    }
    for stage in STAGES:
        stage_out = render_stage(
            stage=stage,
            spec=spec,
            run_dir=run_dir,
            paths=paths,
            runner=runner,
            guard=False,
        )
        result["stages"][stage] = {
            "audit": stage_out["audit"],
            "renders": stage_out["renders"],
            "hero": stage_out["hero"],
            "local_seconds": stage_out["local_seconds"],
        }
        result["templates"].update(stage_out["templates"])
    exported = export_glb(
        spec=spec, run_dir=run_dir, paths=paths, runner=runner, guard=False
    )
    result.update(
        {
            "glb": exported["glb"],
            "audit": exported["audit"],
            "glb_info": exported["glb_info"],
            "bytes": exported["bytes"],
            "sha256": exported["sha256"],
            "consumer": exported["consumer"],
            "renders": result["stages"]["lighting"]["renders"],
            "hero": result["stages"]["lighting"]["hero"],
        }
    )
    if result["hero"] is None:
        raise gpu_host.ArtifactMissing(f"히어로 렌더가 없다: {run_dir / HERO_NAME}")
    result["vram"] = {
        "before": idle,
        "after": (
            gpu_host.assert_vram_released(paths=paths, runner=runner)
            if assert_release
            else None
        ),
    }
    return result


__all__ = [
    "ALL_TEMPLATES",
    "CONSUMER_NAME",
    "DEFAULT_TEXTURE",
    "DomainNotAllowed",
    "GLB_NAME",
    "HERO_NAME",
    "RENDER_VIEWS",
    "STAGES",
    "STAGE_SAMPLES",
    "STAGE_TEMPLATES",
    "STAGE_TIMEOUTS",
    "Scene3DPaths",
    "SceneSpecError",
    "consumer_for",
    "domains_config",
    "export_glb",
    "guard_domain",
    "materials_config",
    "prepare_spec",
    "probe",
    "push_templates",
    "render_stage",
    "run_pipeline",
    "spec_schema",
    "template_digests",
    "validate_scene_spec",
]
