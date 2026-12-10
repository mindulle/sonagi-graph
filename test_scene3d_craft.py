"""scene3d_craft 그래프 테스트 — GPU·Blender·SSH·LLM 없이 100% 오프라인 (GRAPH-172).

검증 등급(`docs/GRAPH_REGISTRY.md` §3):
- L0: 임포트가 부작용(파일·네트워크) 없이 끝난다.
- L1: 입구 가드레일(도메인·파이썬), 정적 2티어 모델 해석, 비전 폴백.
- L2: 목 러너로 4단계 E2E, `MemorySaver` 2-stop HITL, 거절, stale.
- L3: 같은 입력 두 번 → 같은 `manifest_digest`(픽셀 해시는 비교하지 않는다).

`FakeGpu`는 PR 1(`test_blender_runner.py`)의 recorder를 그대로 재사용한다.
Blender는 한 번도 실행되지 않고, tar 응답만 실제 산출물처럼 꾸민다.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver
from PIL import Image, ImageDraw

import graphs.llm as llm
import graphs.scene3d_craft_graph as scene3d
from graphs.adapters import blender_runner
from graphs.core import artifacts, contract
from test_blender_runner import FakeGpu
from test_glb_audit import build_glb, mesh_document

VIEW_SIZE = (768, 576)
HERO_SIZE = (1200, 900)


# ---------------------------------------------------------------------------
# 픽스처 빌더 — 비-blank 그라데이션 PNG + 봉인된 Draco GLB
# ---------------------------------------------------------------------------


def render_bytes(size=VIEW_SIZE) -> bytes:
    """게이트(stddev·색수·바이트)를 통과하는 그라데이션 렌더."""
    width, height = size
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
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def scene_files(*, missing=(), triangles=4200, extra=None) -> dict[str, bytes]:
    glb = build_glb(*mesh_document(draco=True))
    audit = {
        "schema": 1,
        "blender_version": "4.2.23 LTS",
        "scene": {"domain": "geometric_exhibition", "units": "m", "seed": 20261210},
        "mesh": {
            "objects": 2,
            "vertices": 1200,
            "triangles": triangles,
            "non_manifold_edges": 0,
            "loose_edges": 0,
            "degenerate_faces": 0,
            "inverted_normals": 0,
        },
        "bbox_world": {"min": [-0.5, -0.5, 0.0], "max": [0.5, 0.5, 1.2]},
        "materials": [{"name": "frosted_glass", "transmission": 1.0, "ior": 1.52}],
        "render": {"engine": "CYCLES", "samples": 64, "resolution": [768, 576]},
        "vram": {"peak_mib": 423, "after_mib": 142},
        "glb": {"bytes": len(glb), "draco": True},
        "sha256": {"glb": hashlib.sha256(glb).hexdigest()},
    }
    files: dict[str, bytes] = {
        "audit.json": json.dumps(audit).encode("utf-8"),
        "consumer.json": json.dumps(
            {
                "schema": 1,
                "required_extensions": ["KHR_draco_mesh_compression"],
                "used_extensions": ["KHR_draco_mesh_compression"],
                "needs_environment_map": False,
                "loader_hint": "DRACOLoader + GLTFLoader",
            }
        ).encode("utf-8"),
        "scene.glb": glb,
        "hero.png": render_bytes(HERO_SIZE),
    }
    for view in blender_runner.RENDER_VIEWS:
        files[f"{view}.png"] = render_bytes(VIEW_SIZE)
    for name in missing:
        files.pop(name, None)
    if extra:
        files.update(extra)
    return files


def auto_spec(**overrides) -> dict:
    spec = {
        "domain": "geometric_exhibition",
        "profile": "prop",
        "skip_llm": True,
        "hitl": "auto",
        "ground_mode": "grounded",
    }
    spec.update(overrides)
    return spec


def payload(**spec_overrides) -> dict:
    return {"brief": "기하 전시 오브제", "spec": auto_spec(**spec_overrides)}


@pytest.fixture
def env_out(monkeypatch, tmp_path):
    out = tmp_path / "scene3d-out"
    monkeypatch.setenv("SONAGI_SCENE3D_OUT", str(out))
    return out


def _graph(*, checkpointer=None, interrupt_before=None, runner=None, llm_factory=None):
    return scene3d.build_scene3d_craft_graph(
        checkpointer=checkpointer,
        interrupt_before=interrupt_before,
        runner=runner,
        llm_factory=llm_factory,
    )


def _auto_run(files=None, **spec_overrides):
    runner = FakeGpu(files=files if files is not None else scene_files())
    graph = _graph(interrupt_before=[], runner=runner)
    state = graph.invoke(
        payload(**spec_overrides), {"configurable": {"thread_id": "auto"}}
    )
    return state, runner


def _two_stop(files=None):
    runner = FakeGpu(files=files if files is not None else scene_files())
    graph = _graph(checkpointer=MemorySaver(), runner=runner)
    config = {"configurable": {"thread_id": "hitl"}}
    state = graph.invoke(payload(hitl="normal"), config)
    return graph, config, state, runner


# ---------------------------------------------------------------------------
# L0 — 부작용 없는 임포트
# ---------------------------------------------------------------------------


def test_l0_import_has_no_side_effects(monkeypatch, tmp_path):
    out = tmp_path / "import-out"
    monkeypatch.setenv("SONAGI_SCENE3D_OUT", str(out))
    module = importlib.reload(scene3d)
    assert module.graph is not None
    assert not out.exists(), "임포트가 실행 디렉터리를 만들면 안 된다"
    assert module.env.out_root("scene3d_craft") == out


def test_l0_registered_graph_entrypoint_exists():
    root = Path(__file__).resolve().parent
    data = json.loads((root / "langgraph.json").read_text(encoding="utf-8"))
    assert data["graphs"]["scene3d_craft"] == "./graphs/scene3d_craft_graph.py:graph"
    assert (root / "graphs" / "scene3d_craft_graph.py").is_file()


# ---------------------------------------------------------------------------
# L1 — 입구 가드레일 / 모델 역할 / 비전 폴백
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "brief", ["인물 조각을 만들어줘", "a human character portrait"]
)
def test_l1_rejects_organic_character(env_out, brief):
    with pytest.raises(contract.ContractError) as excinfo:
        scene3d.prepare_brief_node(
            {
                "brief": brief,
                "spec": {"domain": "geometric_exhibition", "skip_llm": True},
            }
        )
    assert "domain" in str(excinfo.value)


def test_l1_rejects_raw_python_in_state(env_out):
    with pytest.raises(contract.ContractError) as excinfo:
        scene3d.prepare_brief_node(
            {
                "brief": "기하 오브제",
                "spec": {
                    "domain": "geometric_exhibition",
                    "skip_llm": True,
                    "code": "import bpy\nbpy.ops.mesh.primitive_cube_add()",
                },
            }
        )
    assert "python_not_allowed" in str(excinfo.value)


def test_l1_organic_override_records_warning(env_out):
    result = scene3d.prepare_brief_node(
        {
            "brief": "human figure sculpture",
            "spec": {
                "domain": "geometric_exhibition",
                "skip_llm": True,
                "allow_organic_character": True,
            },
        }
    )
    assert result["domain_guard"]["overridden"] is True
    assert result["warnings"]


def test_l1_resolve_model_roles_env_and_override(monkeypatch):
    monkeypatch.setenv("SCENE3D_BRIEF_LLM_MODEL", "cheap-x")
    monkeypatch.setenv("SCENE3D_CRITIQUE_LLM_MODEL", "strong-y")
    roles = llm.resolve_model_roles(["brief", "critique"], graph_env="SCENE3D")
    assert roles == {"brief": "cheap-x", "critique": "strong-y"}

    monkeypatch.delenv("SCENE3D_BRIEF_LLM_MODEL")
    monkeypatch.delenv("SCENE3D_CRITIQUE_LLM_MODEL")
    monkeypatch.setenv("SCENE3D_LLM_MODEL", "graph-z")
    roles = llm.resolve_model_roles(["brief", "critique"], graph_env="SCENE3D")
    assert roles == {"brief": "graph-z", "critique": "graph-z"}

    resolved = llm.resolve_model_role(
        "critique",
        graph_env="SCENE3D",
        overrides={"critique": "override-w"},
    )
    assert resolved["model"] == "override-w"
    assert resolved["source"] == "override"


def test_l1_vision_disabled_falls_back_to_rules_only(env_out):
    state, _runner = _auto_run(skip_llm=False, vision=False)
    critique = state["critique_clay"]
    assert critique["mode"] == "rules_only"
    assert critique["reason"] == "vision_unavailable"
    assert "findings" in critique


class _VisionError(Exception):
    status_code = 400


def test_l1_vision_unsupported_error_falls_back(env_out, fake_chat_model):
    def boom(schema, _text):
        raise _VisionError("image_url content type unsupported for this model")

    fake_chat_model.set(scene3d.Scene3DCritiqueOutput.__name__, boom)
    state, _runner = _auto_run(skip_llm=False)
    critique = state["critique_clay"]
    assert critique["mode"] == "rules_only"
    assert critique["reason"] == "vision_unavailable"


def test_l1_vlm_critique_uses_findings(env_out, fake_chat_model):
    from graphs.design_critique_graph import CritiqueFinding

    def handler(schema, _text):
        return schema(
            findings=[
                CritiqueFinding(
                    severity="major",
                    location="front:silhouette",
                    fix="하단 실루엣이 무겁다. decimate 뒤 접지를 다시 확인하라.",
                )
            ]
        )

    fake_chat_model.set(scene3d.Scene3DCritiqueOutput.__name__, handler)
    state, _runner = _auto_run(skip_llm=False)
    critique = state["critique_clay"]
    assert critique["mode"] == "vlm"
    assert critique["reason"] == ""
    assert critique["findings"][0]["location"] == "front:silhouette"


# ---------------------------------------------------------------------------
# L2 — 오프라인 E2E
# ---------------------------------------------------------------------------


def test_l2_auto_e2e_writes_manifest(env_out):
    state, runner = _auto_run()
    assert state["status"] == "delivered"
    assert runner.blender_stages() == [
        "stage_mesh.py",
        "stage_camera.py",
        "stage_materials.py",
        "stage_lighting.py",
        "export_glb.py",
    ]
    manifest = artifacts.read_manifest(Path(state["run_dir"]))
    assert manifest["kind"] == "scene3d_craft"
    assert manifest["status"] == "ok"
    assert manifest["gates"], "게이트 배열이 비면 안 된다"
    assert all(row["ok"] for row in manifest["gates"]), manifest["gates"]
    assert manifest["meta"]["hitl"] == "auto"
    assert manifest["meta"]["blender_version"] == "4.2.23 LTS"
    assert manifest["meta"]["templates"], "템플릿 sha256이 기록돼야 한다"
    assert manifest["meta"]["model_roles_used"]["critique"]
    assert len(manifest["commands"]) == len(blender_runner.STAGES) + 1
    assert manifest["meta"]["critique"]["clay"]["mode"] == "rules_only"
    roles = {row["role"] for row in manifest["artifacts"]}
    assert {"glb", "hero", "audit.json"} <= roles
    assert {f"view:{view}" for view in blender_runner.RENDER_VIEWS} <= roles


def test_l2_two_stop_hitl_reaches_write_artifacts(env_out):
    graph, config, state, _runner = _two_stop()
    snapshot = graph.get_state(config)
    assert "clay_hitl" in snapshot.next
    assert snapshot.values["status"] == "clay_gated"
    assert snapshot.values["options"][0]["id"] == "clay"
    run_dir = Path(snapshot.values["run_dir"])

    graph.update_state(config, {"approval_status": "approved", "selection": ["clay"]})
    graph.invoke(None, config)
    snapshot = graph.get_state(config)
    assert "final_hitl" in snapshot.next
    assert snapshot.values["status"] == "delivery_gated"
    assert snapshot.values["options"][0]["id"] == "deliver"

    graph.update_state(
        config, {"approval_status": "approved", "selection": ["deliver"]}
    )
    result = graph.invoke(None, config)
    assert result["status"] == "delivered"
    manifest = artifacts.read_manifest(run_dir)
    assert manifest["meta"]["hitl"] == "normal"
    assert manifest["status"] == "ok"


def test_l2_clay_rejection_writes_no_artifacts(env_out):
    graph, config, state, _runner = _two_stop()
    run_dir = Path(state["run_dir"])
    graph.update_state(config, {"approval_status": "rejected", "reason": "형태 불량"})
    graph.invoke(None, config)
    final = graph.get_state(config)
    assert final.values["status"] == "rejected"
    assert not (run_dir / "manifest.json").exists()


def test_l2_final_rejection_writes_no_artifacts(env_out):
    graph, config, state, _runner = _two_stop()
    run_dir = Path(state["run_dir"])
    graph.update_state(config, {"approval_status": "approved", "selection": ["clay"]})
    graph.invoke(None, config)
    graph.update_state(config, {"approval_status": "rejected", "reason": "납품 거절"})
    graph.invoke(None, config)
    final = graph.get_state(config)
    assert final.values["status"] == "rejected"
    assert not (run_dir / "manifest.json").exists()


def test_l2_deleted_render_on_resume_is_stale(env_out):
    graph, config, state, _runner = _two_stop()
    run_dir = Path(state["run_dir"])
    (run_dir / "front.png").unlink()
    graph.update_state(config, {"approval_status": "approved", "selection": ["clay"]})
    graph.invoke(None, config)
    final = graph.get_state(config)
    assert final.values["status"] == "stale"
    assert final.values.get("stale_reason")
    assert not (run_dir / "manifest.json").exists()


def test_l2_modified_glb_on_resume_is_stale(env_out):
    graph, config, state, _runner = _two_stop()
    run_dir = Path(state["run_dir"])
    graph.update_state(config, {"approval_status": "approved", "selection": ["clay"]})
    graph.invoke(None, config)
    with (run_dir / "scene.glb").open("ab") as handle:
        handle.write(b"tampered")
    graph.update_state(
        config, {"approval_status": "approved", "selection": ["deliver"]}
    )
    graph.invoke(None, config)
    final = graph.get_state(config)
    assert final.values["status"] == "stale"
    assert not (run_dir / "manifest.json").exists()


def test_l2_strict_mode_adds_camera_checkpoint(env_out):
    runner = FakeGpu(files=scene_files())
    graph = _graph(
        checkpointer=MemorySaver(),
        interrupt_before=["clay_hitl", "stage3_materials", "final_hitl"],
        runner=runner,
    )
    config = {"configurable": {"thread_id": "strict"}}
    graph.invoke(payload(hitl="strict"), config)
    graph.update_state(config, {"approval_status": "approved", "selection": ["clay"]})
    graph.invoke(None, config)
    assert "stage3_materials" in graph.get_state(config).next


# ---------------------------------------------------------------------------
# L3 — 결정론 (manifest/audit JSON만, 픽셀 해시는 비교하지 않는다)
# ---------------------------------------------------------------------------


def test_l3_two_runs_share_manifest_digest(env_out):
    first, _ = _auto_run()
    second, _ = _auto_run()
    m1 = artifacts.read_manifest(Path(first["run_dir"]))
    m2 = artifacts.read_manifest(Path(second["run_dir"]))
    # 픽셀 해시가 아니라 manifest의 안정 키만 비교한다(Cycles/OIDN 버전 의존).
    assert artifacts.manifest_digest(m1) == artifacts.manifest_digest(m2)
    assert m1["gates"] == m2["gates"]
