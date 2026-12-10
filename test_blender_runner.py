"""blender_runner 단위 테스트 — gp66·Blender·GPU 없이 100% 오프라인 (GRAPH-171).

검증 축:
1. 폐쇄 어휘 `scene_spec` 검증(키·enum·범위·프리셋)과 도메인 가드레일.
2. 4스테이지 argv(`--factory-startup --background --python ... -- --spec ...`)와
   템플릿 sha 기록.
3. GPU 가드가 바쁘면 **Blender 호출 0회**로 멈춘다.
4. Blender 실패·타임아웃·산출물 누락·전송 상한이 올바른 예외로 분류된다.
5. `run_pipeline` 1회 = 스테이지 5회 호출 + 앞뒤 VRAM 검증, 결정론 유지.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from graphs.adapters import blender_runner, gpu_host
from test_glb_audit import build_glb, mesh_document, png_bytes

REPO = Path(__file__).resolve().parent
SCRIPTS = REPO / "graphs" / "config" / "scene3d" / "scripts"


class Result:
    def __init__(
        self,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
        *,
        timed_out: bool = False,
    ):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def make_tar(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def pipeline_files(
    *,
    missing: tuple[str, ...] = (),
    extra: dict[str, bytes] | None = None,
) -> dict[str, bytes]:
    glb = build_glb(*mesh_document(draco=True))
    audit = {
        "schema": 1,
        "blender_version": "4.2.23 LTS",
        "scene": {"domain": "geometric_exhibition", "units": "m", "seed": 20261210},
        "mesh": {
            "objects": 2,
            "vertices": 1200,
            "triangles": 4200,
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
        "hero.png": png_bytes(120, 90),
    }
    for view in blender_runner.RENDER_VIEWS:
        files[f"{view}.png"] = png_bytes(64, 48)
    for name in missing:
        files.pop(name, None)
    if extra:
        files.update(extra)
    return files


class FakeGpu:
    """probe / release / push / pull / blender를 argv·stdin으로 구분하는 목."""

    def __init__(
        self,
        *,
        files: dict[str, bytes] | None = None,
        apps: tuple = (),
        comfyui: bool = False,
        used_mib: int = 142,
        after_apps: tuple = (),
        after_used_mib: int = 142,
        fail_stage: str | None = None,
        timeout_stage: str | None = None,
        tar_bytes: bytes | None = None,
    ):
        self.files = files if files is not None else pipeline_files()
        self.apps = list(apps)
        self.comfyui = comfyui
        self.used_mib = used_mib
        self.after_apps = list(after_apps)
        self.after_used_mib = after_used_mib
        self.fail_stage = fail_stage
        self.timeout_stage = timeout_stage
        self.calls: list[dict] = []
        self._tar = tar_bytes if tar_bytes is not None else make_tar(self.files)

    # ---- 관측 헬퍼
    def blender_stages(self) -> list[str]:
        stages = []
        for call in self.calls:
            remote = call["argv"][-1]
            if "--python" in remote:
                script = remote.split("--python ")[1].split(" ")[0]
                stages.append(Path(script).name)
        return stages

    def probe_calls(self) -> list[dict]:
        return [call for call in self.calls if "system_stats" in (call["stdin"] or "")]

    def release_calls(self) -> list[dict]:
        return [
            call
            for call in self.calls
            if "nvidia-smi" in (call["stdin"] or "")
            and "system_stats" not in (call["stdin"] or "")
        ]

    def __call__(self, argv, *, stdin_text=None, timeout=300, check=False, log=None):
        argv = [str(arg) for arg in argv]
        stdin = stdin_text or ""
        self.calls.append({"argv": argv, "stdin": stdin_text})
        remote = argv[-1] if argv else ""

        if "SCENE3D_TAR:" in stdin:
            return Result(
                0, "SCENE3D_TAR:" + base64.b64encode(self._tar).decode("ascii")
            )
        if "system_stats" in stdin:
            return Result(
                0,
                json.dumps(
                    {
                        "windows_apps": self.apps,
                        "wsl_apps": [],
                        "vram": {
                            "name": "RTX 3070",
                            "used_mib": self.used_mib,
                            "total_mib": 8192,
                        },
                        "comfyui": self.comfyui,
                        "blender_version": "Blender 4.2.23 LTS",
                    }
                ),
            )
        if "nvidia-smi" in stdin:
            return Result(
                0,
                json.dumps({"apps": self.after_apps, "used_mib": self.after_used_mib}),
            )
        if "base64.b64decode" in stdin:
            return Result(0, "")
        if "--python" in remote:
            script = Path(remote.split("--python ")[1].split(" ")[0]).name
            if self.timeout_stage == script:
                return Result(-9, "", "timeout", timed_out=True)
            if self.fail_stage == script:
                return Result(3, "", "Blender crashed")
            return Result(0, "")
        return Result(0, "")


def scene_spec(**overrides) -> dict:
    spec = {
        "domain": "geometric_exhibition",
        "profile": "prop",
        "hitl": "auto",
        "skip_llm": True,
        "ground_mode": "grounded",
        "scene_spec": {
            "seed": 20261210,
            "camera": {"azimuth_deg": 35, "elevation_deg": 18, "focal_mm": 50},
            "materials": [{"preset_id": "frosted_glass", "slot": "glass"}],
            "lighting": {"preset_id": "three_point_soft"},
            "decimate": {"target_triangles": 24000},
            "texture": {"max_dimension": 2048, "format": "WEBP", "channel_pack": "ORM"},
            "label": "기하 전시 오브제",
        },
    }
    spec.update(overrides)
    return spec


# ---------------------------------------------------------------------------
# 1. 템플릿 정본
# ---------------------------------------------------------------------------


def test_five_templates_exist_without_direct_process_calls():
    for name in blender_runner.ALL_TEMPLATES:
        path = SCRIPTS / name
        assert path.is_file(), name
        text = path.read_text(encoding="utf-8")
        assert "import subprocess" not in text, name
        assert "os.system(" not in text, name
        assert "os.popen(" not in text, name
    assert len(blender_runner.ALL_TEMPLATES) == 5
    assert set(blender_runner.template_digests()) == set(blender_runner.ALL_TEMPLATES)


# ---------------------------------------------------------------------------
# 2. scene_spec 폐쇄 어휘
# ---------------------------------------------------------------------------


def test_validate_scene_spec_accepts_valid():
    spec = scene_spec()
    assert blender_runner.validate_scene_spec(spec)["domain"] == "geometric_exhibition"


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (lambda s: s.update({"unknown_key": 1}), "unknown_key"),
        (lambda s: s.update({"domain": "organic_human"}), "domain"),
        (lambda s: s["scene_spec"]["camera"].update({"focal_mm": 500}), "focal_mm"),
        (lambda s: s["scene_spec"]["materials"].clear(), "materials"),
        (
            lambda s: s["scene_spec"]["materials"].append({"preset_id": "obsidian"}),
            "obsidian",
        ),
        (
            lambda s: s["scene_spec"]["lighting"].update({"preset_id": "moonlight"}),
            "moonlight",
        ),
        (lambda s: s["scene_spec"].update({"extra": True}), "extra"),
        (lambda s: s["scene_spec"].update({"label": "x" * 81}), "label"),
        (lambda s: s["scene_spec"].update({"seed": -1}), "seed"),
    ],
)
def test_validate_scene_spec_rejects(mutate, needle):
    spec = scene_spec()
    mutate(spec)
    with pytest.raises(blender_runner.SceneSpecError) as excinfo:
        blender_runner.validate_scene_spec(spec)
    assert needle in str(excinfo.value)


def test_validate_rejects_non_mapping():
    with pytest.raises(blender_runner.SceneSpecError):
        blender_runner.validate_scene_spec(["not", "a", "dict"])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 3. 도메인 가드레일
# ---------------------------------------------------------------------------


def test_guard_domain_allows_listed_domain():
    guard = blender_runner.guard_domain(
        domain="architectural_sculpture", brief="콘크리트 파빌리온"
    )
    assert guard["allowed"] is True
    assert guard["matched"] == []
    assert guard["overridden"] is False


@pytest.mark.parametrize(
    "brief",
    ["인물 조각을 만들어줘", "a human character portrait", "create a creature figure"],
)
def test_guard_domain_rejects_organic_character(brief):
    with pytest.raises(blender_runner.DomainNotAllowed):
        blender_runner.guard_domain(domain="geometric_exhibition", brief=brief)


def test_guard_domain_override_records_warning():
    guard = blender_runner.guard_domain(
        domain="geometric_exhibition",
        brief="human figure",
        allow_organic_character=True,
    )
    assert guard["overridden"] is True
    assert "human" in guard["matched"]
    assert guard["warning"]


def test_guard_domain_rejects_unknown_domain():
    with pytest.raises(blender_runner.DomainNotAllowed):
        blender_runner.guard_domain(domain="spaceship")


def test_word_boundary_avoids_false_positive():
    guard = blender_runner.guard_domain(
        domain="geometric_exhibition", brief="configured facade study"
    )
    assert guard["matched"] == []


# ---------------------------------------------------------------------------
# 4. prepare_spec — 프리셋 전개
# ---------------------------------------------------------------------------


def test_prepare_spec_resolves_presets_and_texture_defaults():
    payload = blender_runner.prepare_spec(
        spec=scene_spec(), stage="materials", remote_dir="/remote/runs/x"
    )
    material = payload["materials"][0]
    assert material["preset_id"] == "frosted_glass"
    assert material["transmission"] == 1.0
    assert material["ior"] == 1.52
    assert payload["lighting"]["preset_id"] == "three_point_soft"
    assert payload["texture"]["format"] == "WEBP"
    assert payload["texture"]["channel_pack"] == "ORM"
    assert payload["remote_dir"] == "/remote/runs/x"
    assert payload["render"]["samples"] == blender_runner.STAGE_SAMPLES["materials"]


def test_prepare_spec_texture_defaults_when_omitted():
    spec = scene_spec()
    spec["scene_spec"].pop("texture")
    payload = blender_runner.prepare_spec(
        spec=spec, stage="clay", remote_dir="/remote/runs/x"
    )
    assert payload["texture"] == blender_runner.DEFAULT_TEXTURE


def test_prepare_spec_rejects_unknown_stage():
    with pytest.raises(blender_runner.SceneSpecError):
        blender_runner.prepare_spec(spec=scene_spec(), stage="finish", remote_dir="/r")


# ---------------------------------------------------------------------------
# 5. render_stage 성공 경로
# ---------------------------------------------------------------------------


def test_render_stage_runs_blender_with_fixed_argv(tmp_path):
    fake = FakeGpu()
    out = blender_runner.render_stage(
        stage="clay", spec=scene_spec(), run_dir=tmp_path / "run-1", runner=fake
    )
    assert out["audit"]["blender_version"] == "4.2.23 LTS"
    assert set(out["renders"]) == set(blender_runner.RENDER_VIEWS)
    assert all(
        isinstance(path, Path) and path.is_file() for path in out["renders"].values()
    )
    assert out["templates"]["stage_mesh.py"]
    remote = [c["argv"][-1] for c in fake.calls if "--python" in c["argv"][-1]][0]
    assert "--factory-startup" in remote
    assert "--background" in remote
    assert "stage_mesh.py" in remote
    assert "clay_spec.json" in remote
    # 가드 프로브가 Blender 호출보다 먼저다.
    assert fake.calls[0]["argv"][-1].endswith("python3 -u -")


def test_render_stage_lighting_collects_hero(tmp_path):
    fake = FakeGpu()
    out = blender_runner.render_stage(
        stage="lighting", spec=scene_spec(), run_dir=tmp_path / "run-2", runner=fake
    )
    assert out["hero"] is not None and out["hero"].name == "hero.png"


# ---------------------------------------------------------------------------
# 6. GPU 가드
# ---------------------------------------------------------------------------


def test_busy_gpu_stops_before_blender(tmp_path):
    fake = FakeGpu(apps=("999, other_job, 7GiB",))
    with pytest.raises(gpu_host.GpuBusyError):
        blender_runner.render_stage(
            stage="clay", spec=scene_spec(), run_dir=tmp_path / "run-3", runner=fake
        )
    assert fake.blender_stages() == []
    assert fake.release_calls() == []


def test_comfyui_stops_before_blender(tmp_path):
    fake = FakeGpu(comfyui=True)
    with pytest.raises(gpu_host.GpuBusyError):
        blender_runner.render_stage(
            stage="camera", spec=scene_spec(), run_dir=tmp_path / "run-4", runner=fake
        )
    assert fake.blender_stages() == []


# ---------------------------------------------------------------------------
# 7. 실패 분류
# ---------------------------------------------------------------------------


def test_blender_failure_is_classified(tmp_path):
    fake = FakeGpu(fail_stage="stage_camera.py")
    with pytest.raises(gpu_host.BlenderRunError):
        blender_runner.render_stage(
            stage="camera", spec=scene_spec(), run_dir=tmp_path / "run-5", runner=fake
        )


def test_blender_timeout_is_classified(tmp_path):
    fake = FakeGpu(timeout_stage="stage_materials.py")
    with pytest.raises(gpu_host.RenderTimeout):
        blender_runner.render_stage(
            stage="materials",
            spec=scene_spec(),
            run_dir=tmp_path / "run-6",
            runner=fake,
        )


def test_missing_audit_sidecar_fails(tmp_path):
    fake = FakeGpu(files=pipeline_files(missing=("audit.json",)))
    with pytest.raises(gpu_host.ArtifactMissing):
        blender_runner.render_stage(
            stage="clay", spec=scene_spec(), run_dir=tmp_path / "run-7", runner=fake
        )


def test_missing_render_fails(tmp_path):
    fake = FakeGpu(files=pipeline_files(missing=("top.png",)))
    with pytest.raises(gpu_host.ArtifactMissing):
        blender_runner.render_stage(
            stage="clay", spec=scene_spec(), run_dir=tmp_path / "run-8", runner=fake
        )


def test_transfer_cap_propagates(tmp_path, monkeypatch):
    monkeypatch.setenv(gpu_host.MAX_PULL_ENV, "32")
    fake = FakeGpu()
    with pytest.raises(gpu_host.TransferTooLarge):
        blender_runner.render_stage(
            stage="clay", spec=scene_spec(), run_dir=tmp_path / "run-9", runner=fake
        )


def test_domain_guard_runs_before_gpu(tmp_path):
    fake = FakeGpu()
    # 허용 도메인이라도 label이 인물이면 입구에서 멈춘다(13초를 쓰기 전에).
    spec = scene_spec()
    spec["scene_spec"]["label"] = "인물 조각"
    with pytest.raises(blender_runner.DomainNotAllowed):
        blender_runner.run_pipeline(spec=spec, run_dir=tmp_path / "run-11", runner=fake)
    assert fake.calls == []


def test_unknown_domain_guard_runs_before_gpu(tmp_path):
    fake = FakeGpu()
    with pytest.raises(blender_runner.DomainNotAllowed):
        blender_runner.run_pipeline(
            spec=scene_spec(domain="spaceship"),
            run_dir=tmp_path / "run-10",
            runner=fake,
        )
    assert fake.calls == []


# ---------------------------------------------------------------------------
# 8. export_glb
# ---------------------------------------------------------------------------


def test_export_glb_returns_sha_and_consumer(tmp_path):
    files = pipeline_files()
    fake = FakeGpu(files=files)
    out = blender_runner.export_glb(
        spec=scene_spec(), run_dir=tmp_path / "run-12", runner=fake
    )
    assert out["sha256"] == hashlib.sha256(files["scene.glb"]).hexdigest()
    assert out["bytes"] == len(files["scene.glb"])
    assert "DRACOLoader" in out["consumer"]["loader_hint"]
    assert out["glb_info"].compressed is True


def test_export_glb_missing_file_fails(tmp_path):
    fake = FakeGpu(files=pipeline_files(missing=("scene.glb",)))
    with pytest.raises(gpu_host.ArtifactMissing):
        blender_runner.export_glb(
            spec=scene_spec(), run_dir=tmp_path / "run-13", runner=fake
        )


def test_consumer_for_transmission_needs_environment(tmp_path):
    files = pipeline_files()
    fake = FakeGpu(files=files)
    out = blender_runner.export_glb(
        spec=scene_spec(), run_dir=tmp_path / "run-14", runner=fake
    )
    # Pipeline GLB에는 transmission 확장이 없으므로 환경맵 요구가 꺼져 있다.
    assert out["consumer"]["needs_environment_map"] is False


# ---------------------------------------------------------------------------
# 9. run_pipeline
# ---------------------------------------------------------------------------


def test_run_pipeline_runs_all_stages_and_verifies_vram(tmp_path):
    fake = FakeGpu()
    result = blender_runner.run_pipeline(
        spec=scene_spec(), run_dir=tmp_path / "run-20", runner=fake
    )
    assert set(result["stages"]) == set(blender_runner.STAGES)
    assert fake.blender_stages() == [
        "stage_mesh.py",
        "stage_camera.py",
        "stage_materials.py",
        "stage_lighting.py",
        "export_glb.py",
    ]
    assert len(fake.probe_calls()) == 1
    assert len(fake.release_calls()) == 1
    assert result["vram"]["before"]["idle"] is True
    assert result["vram"]["after"]["released"] is True
    assert result["glb"].name == "scene.glb"
    assert set(result["templates"]) >= set(blender_runner.ALL_TEMPLATES)
    assert result["hero"] is not None


def test_run_pipeline_guard_off_skips_probe(tmp_path):
    fake = FakeGpu()
    result = blender_runner.run_pipeline(
        spec=scene_spec(),
        run_dir=tmp_path / "run-21",
        runner=fake,
        guard=False,
        assert_release=False,
    )
    assert fake.probe_calls() == []
    assert fake.release_calls() == []
    assert result["vram"] == {"before": None, "after": None}


def test_run_pipeline_fails_when_vram_not_released(tmp_path):
    fake = FakeGpu(after_used_mib=600)
    with pytest.raises(gpu_host.VramNotReleased):
        blender_runner.run_pipeline(
            spec=scene_spec(), run_dir=tmp_path / "run-22", runner=fake
        )
    assert len(fake.blender_stages()) == 5  # 렌더는 끝까지 돌고 나서 거부한다


def test_run_pipeline_is_deterministic(tmp_path):
    first = blender_runner.run_pipeline(
        spec=scene_spec(), run_dir=tmp_path / "run-30", runner=FakeGpu()
    )
    second = blender_runner.run_pipeline(
        spec=scene_spec(), run_dir=tmp_path / "run-31", runner=FakeGpu()
    )
    assert first["sha256"] == second["sha256"]
    assert first["audit"] == second["audit"]
    assert first["templates"] == second["templates"]


def test_probe_delegates_to_gpu_host():
    fake = FakeGpu()
    info = blender_runner.probe(runner=fake)
    assert info["blender_version"] == "Blender 4.2.23 LTS"
    assert len(fake.calls) == 1
