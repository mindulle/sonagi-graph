"""visual_hybrid 러너 단위 테스트 — GPU·SSH 없이 결정론 목으로만 검증한다 (GRAPH-151).

이 파일은 **실 GPU를 절대 건드리지 않는다.** 모든 SSH·ComfyUI 호출은 `runner`
콜백으로 대체되고, 픽스처가 실제 PNG 바이트를 만들고 스텁 스크립트를 둔다.

검증 축:
1. 프리셋·워크플로우 계획이 순수 함수이고 GPU 호출이 0이다.
2. 장르 LoRA 슬롯(#151)이 LoraLoader 노드로 주입되고 model/clip 참조가 바뀐다.
3. ControlNet Union 타입(depth/canny/lineart/tile)이 올바르게 매핑된다.
4. GPU 가드가 외부 프로세스를 보면 `GpuBusyError`로 **시작 전에** 멈춘다.
5. Stage 1 클라우드 503/타임아웃은 재시도 없이 즉시 로컬 폴백한다.
6. 어떤 실패 경로에서도 `finally`가 `ondemand.sh stop`을 부른다.
7. Stage 3가 manifest에 출처(origin/preset/checkpoint/lora/denoise/seed/AI 고지)를 남긴다.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from graphs.adapters import visual_hybrid


# ---------------------------------------------------------------------------
# 공용 픽스처 — 가짜 CLI/스크립트가 실제 파일을 남기도록 argv를 해석한다
# ---------------------------------------------------------------------------


def _out_arg(argv) -> Path:
    argv = [str(a) for a in argv]
    if "--out" in argv:
        return Path(argv[argv.index("--out") + 1])
    return Path(argv[-1])


def _make_png(path: Path, size=(640, 480)) -> Path:
    """게이트(min_colors 32·min_stddev 6)를 통과하는 그라데이션+선 사진 흉내."""
    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = size
    image = Image.new("RGB", size)
    pixels = image.load()
    for y in range(height):
        for x in range(0, width, 2):
            r = 40 + int(180 * x / max(1, width))
            g = 60 + int(120 * y / max(1, height))
            b = 120 + int(90 * ((x + y) % 97) / 97)
            for dx in (0, 1):
                if x + dx < width:
                    pixels[x + dx, y] = (r, g, b)
    draw = ImageDraw.Draw(image)
    for x in range(0, width, 24):
        draw.line([(x, 0), (x, height)], fill=(30, 40, 60), width=2)
    image.save(path)
    return path


class Recorder:
    """argv·stdin을 기록하는 runner. 호출 순서대로 남긴다."""

    def __init__(self, *, gpu_lines: str = "", fail: str = ""):
        self.calls = []
        self.gpu_lines = gpu_lines
        self.fail = fail

    def __call__(self, argv, *, stdin_text=None, timeout=300, check=False, log=None):
        argv = [str(a) for a in argv]
        self.calls.append({"argv": argv, "stdin": stdin_text})
        joined = " ".join(argv)
        haystack = joined + "\n" + (stdin_text or "")
        if self.fail and self.fail in haystack:
            return _Result(1, "", "boom")
        if "nvidia-smi" in (stdin_text or ""):
            return _Result(0, self.gpu_lines or "[]", "")
        if "ondemand.sh" in (stdin_text or "") and "stop" in (stdin_text or ""):
            return _Result(0, "VRAM_AFTER_STOP=0 MiB\n", "")
        if "ondemand.sh" in (stdin_text or "") and "start" in (stdin_text or ""):
            return _Result(0, "COMFY_START_RC=0\n", "")
        if "REMOTE_OUT=" in (stdin_text or ""):
            marker = (stdin_text or "").split("OUT = ")[1].split("\n")[0].strip("'\"")
            return _Result(0, f"PASS_1_OK\nREMOTE_OUT={marker}\n", "")
        if base64.b64encode(b"\x89PNG").decode() in (stdin_text or "")[:40]:
            return _Result(0, "", "")
        if "base64.b64encode(open(" in (stdin_text or ""):
            payload = base64.b64encode(_png_bytes()).decode("ascii")
            return _Result(0, payload, "")
        if (
            "photocraft-cli" in joined
            or "image_postprocess.py" in joined
            or ("artwork_classifier.py" in joined)
        ):
            out = _out_arg(argv)
            if "artwork_classifier.py" in joined:
                return _Result(
                    0,
                    json.dumps(
                        [
                            {
                                "path": str(out),
                                "artwork_type": "dense_photo",
                                "dense_score": 0.9,
                            }
                        ]
                    ),
                    "",
                )
            _make_png(out)
            return _Result(0, json.dumps({"ok": True}), "")
        return _Result(0, "", "")

    # 편의
    @property
    def joined(self):
        return [" ".join(c["argv"]) + "\n" + (c["stdin"] or "") for c in self.calls]

    def stop_calls(self):
        return [
            c
            for c in self.calls
            if "ondemand.sh" in (c["stdin"] or "") and "stop" in (c["stdin"] or "")
        ]


def _png_bytes() -> bytes:
    import io

    image = Image.new("RGB", (32, 32), (120, 130, 140))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class _Result:
    def __init__(self, returncode: int, stdout: str, stderr: str):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

    @property
    def ok(self):
        return self.returncode == 0


@pytest.fixture()
def assets_dir(tmp_path) -> Path:
    scripts = tmp_path / "assets" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "image_postprocess.py").write_text("# stub\n", encoding="utf-8")
    (scripts / "artwork_classifier.py").write_text("# stub\n", encoding="utf-8")
    return tmp_path / "assets"


# ---------------------------------------------------------------------------
# 1. 순수 함수 계획 — GPU 호출 0
# ---------------------------------------------------------------------------


def test_presets_cover_genre_hybrid_presets():
    from graphs.adapters import genres

    assert set(visual_hybrid.list_presets()) >= set(genres.VALID_HYBRID_PRESETS)
    for name in visual_hybrid.list_presets():
        cfg = visual_hybrid.load_preset(name)
        assert cfg["checkpoint"].endswith(".safetensors")
        # 8GB VRAM 예산 안의 denoise·grain
        assert 0.0 < cfg["denoise"] < 0.5
        assert 0.0 < cfg["grain"] < 0.1


def test_build_plan_is_pure_and_bounded():
    rec = Recorder()
    plan = visual_hybrid.build_plan(
        "refine-tile", "b2b-tech-object", prompt="brushed aluminum", target_width=1920
    )
    # 계획만 만들고 아무 프로세스도 띄우지 않는다.
    assert rec.calls == []
    assert plan["passes"] == 2
    assert plan["checkpoint"] == "zavychromaxl_v80.safetensors"
    work_w, work_h = plan["work_size"]
    assert work_w <= visual_hybrid.MAX_DIFFUSION_WIDTH
    assert work_w % visual_hybrid.GRID_ALIGN == 0
    assert "xinsir-controlnet-union" in json.dumps(plan["workflows"])


def test_plan_uses_optical_upscaler_for_2k_and_fast_for_4k():
    two_k = visual_hybrid.build_plan("refine-tile", "care-interior", target_width=1920)
    assert visual_hybrid.UPSCALER_OPTICAL in json.dumps(two_k["workflows"])
    four_k = visual_hybrid.build_plan("refine-tile", "care-interior", target_width=3840)
    assert visual_hybrid.UPSCALER_FAST in json.dumps(four_k["workflows"])


# ---------------------------------------------------------------------------
# 2. LoRA 슬롯 + ControlNet Union 타입 (#151)
# ---------------------------------------------------------------------------


def test_lora_slot_injects_loader_node():
    lora = {"name": "editorial-ink.safetensors", "strength_model": 0.85}
    wf = visual_hybrid.build_workflows(
        "guided-generate",
        "editorial-brand",
        work_w=1024,
        work_h=1024,
        prompt="ink illustration",
        remote_input_name="in.png",
        lora=lora,
    )[0]
    assert wf["90"]["class_type"] == "LoraLoader"
    assert wf["90"]["inputs"]["lora_name"] == "editorial-ink.safetensors"
    assert wf["90"]["inputs"]["strength_model"] == 0.85
    # KSampler는 LoRA 출력(model/clip)을 소비한다.
    assert wf["9"]["inputs"]["model"] == ["90", 0]
    assert wf["2"]["inputs"]["clip"] == ["90", 1]


def test_lora_slot_absent_keeps_checkpoint_refs():
    wf = visual_hybrid.build_workflows(
        "guided-generate",
        "editorial-brand",
        work_w=1024,
        work_h=1024,
        prompt="x",
        remote_input_name="in.png",
    )[0]
    assert "90" not in wf
    assert wf["9"]["inputs"]["model"] == ["1", 0]


@pytest.mark.parametrize(
    "control_type,expected",
    [
        ("depth", "depth"),
        ("tile", "tile"),
        ("canny", "canny/lineart/anime_lineart/mlsd"),
        ("lineart", "canny/lineart/anime_lineart/mlsd"),
    ],
)
def test_union_control_type_mapping(control_type, expected):
    wf = visual_hybrid.build_workflows(
        "guided-generate",
        "care-interior",
        work_w=1024,
        work_h=1024,
        prompt="x",
        remote_input_name="in.png",
        control_type=control_type,
    )[0]
    assert wf["6"]["inputs"]["type"] == expected


def test_unknown_control_type_and_mode_rejected():
    with pytest.raises(visual_hybrid.VisualHybridError):
        visual_hybrid.build_workflows(
            "guided-generate",
            "care-interior",
            work_w=1024,
            work_h=1024,
            prompt="",
            remote_input_name="in.png",
            control_type="scribble",
        )
    with pytest.raises(visual_hybrid.VisualHybridError):
        visual_hybrid.build_plan("not-a-mode", "care-interior")


# ---------------------------------------------------------------------------
# 3. GPU 가드 — 시작 전 거부
# ---------------------------------------------------------------------------


def test_gpu_guard_refuses_when_occupied():
    rec = Recorder(gpu_lines='["1234, python, 5GiB"]')
    with pytest.raises(visual_hybrid.GpuBusyError):
        visual_hybrid.check_gpu_idle(runner=rec)
    assert rec.stop_calls() == []  # 아무 것도 시작·종료하지 않는다


def test_gpu_guard_passes_when_idle():
    rec = Recorder(gpu_lines="[]")
    assert visual_hybrid.check_gpu_idle(runner=rec)["idle"] is True


def test_run_refuses_before_starting_comfy(tmp_path):
    rec = Recorder(gpu_lines='["999, other_job, 7GiB"]')
    with pytest.raises(visual_hybrid.GpuBusyError):
        visual_hybrid.run(
            input_path=_make_png(tmp_path / "in.png"),
            output_path=tmp_path / "out.png",
            runner=rec,
        )
    assert not any("ondemand.sh" in j and "start" in j for j in rec.joined)


# ---------------------------------------------------------------------------
# 4. Stage 1 클라우드 503/타임아웃 — 재시도 없는 폴백
# ---------------------------------------------------------------------------


def test_cloud_draft_503_falls_back_without_retry(tmp_path):
    attempts = []

    def fetcher(url, payload, timeout):
        attempts.append(url)
        import urllib.error

        raise urllib.error.HTTPError(url, 503, "No capacity available", {}, None)

    result = visual_hybrid.fetch_cloud_draft(
        "interior", tmp_path / "draft.png", endpoint="http://cloud/x", fetcher=fetcher
    )
    assert result.used is False
    assert result.reason == "http_503"
    assert len(attempts) == 1  # 재시도 폭풍 없음
    assert not (tmp_path / "draft.png").exists()


def test_cloud_draft_timeout_falls_back(tmp_path):
    def fetcher(url, payload, timeout):
        raise TimeoutError("timed out")

    result = visual_hybrid.fetch_cloud_draft(
        "interior", tmp_path / "draft.png", endpoint="http://cloud/x", fetcher=fetcher
    )
    assert result.used is False
    assert result.reason.startswith("timeout")


def test_cloud_draft_unconfigured_is_local(tmp_path, monkeypatch):
    monkeypatch.delenv("SONAGI_IMAGE_GEN_URL", raising=False)
    result = visual_hybrid.fetch_cloud_draft("x", tmp_path / "d.png")
    assert result.used is False
    assert result.reason == "cloud_unconfigured"


def test_cloud_draft_success_writes_png(tmp_path):
    png = _png_bytes()

    result = visual_hybrid.fetch_cloud_draft(
        "x", tmp_path / "d.png", endpoint="http://cloud/x", fetcher=lambda *a: png
    )
    assert result.used is True
    assert result.path.read_bytes() == png


# ---------------------------------------------------------------------------
# 5. finally: stop — 모든 실패 경로
# ---------------------------------------------------------------------------


def test_run_calls_stop_in_finally_on_success(tmp_path, assets_dir, monkeypatch):
    monkeypatch.setenv("SONAGI_ASSETS_DIR", str(assets_dir))
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="refine-tile",
        preset="b2b-tech-object",
        input_path=_make_png(tmp_path / "in.png"),
        output_path=tmp_path / "out.png",
        prompt="object",
        target_width=640,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    assert rec.stop_calls(), "성공 경로에서도 ondemand.sh stop을 호출해야 한다"
    assert result["path"].exists()


def test_run_calls_stop_when_comfy_fails(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]", fail="/prompt")
    with pytest.raises(visual_hybrid.VisualHybridError):
        visual_hybrid.run(
            input_path=_make_png(tmp_path / "in.png"),
            output_path=tmp_path / "out.png",
            runner=rec,
            paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
        )
    assert rec.stop_calls(), "ComfyUI 실패해도 GPU를 내려야 한다"


def test_run_calls_stop_when_grading_fails(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]", fail="photocraft-cli")
    with pytest.raises(visual_hybrid.VisualHybridError):
        visual_hybrid.run(
            input_path=_make_png(tmp_path / "in.png"),
            output_path=tmp_path / "out.png",
            runner=rec,
            paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
        )
    assert rec.stop_calls()


# ---------------------------------------------------------------------------
# 6. manifest 출처
# ---------------------------------------------------------------------------


def test_manifest_records_provenance(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        preset="editorial-brand",
        mode="guided-generate",
        input_path=_make_png(tmp_path / "in.png"),
        output_path=tmp_path / "out.png",
        prompt="warm interior",
        control_type="depth",
        target_width=640,
        seed=1234,
        lora={"name": "editorial-ink.safetensors", "strength_model": 0.8},
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["origin"] == "generated"
    assert manifest["preset"] == "editorial-brand"
    assert manifest["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert manifest["control_type"] == "depth"
    assert manifest["seed"] == 1234
    assert manifest["lora"]["name"] == "editorial-ink.safetensors"
    assert 0 < manifest["denoise"] < 0.5
    assert manifest["ai_disclosure"]
    assert manifest["output_sha256"]
    # manifest.json이 실제로 디스크에 남는다.
    saved = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert saved["origin"] == "generated"


def test_run_cloud_draft_unconfigured_falls_back_to_local(tmp_path, assets_dir):
    """클라우드가 미설정이면 로컬 입력을 그대로 쓰고 manifest.draft에 사유를 남긴다."""
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="refine-tile",
        preset="d2c-product-studio",
        input_path=_make_png(tmp_path / "in.png"),
        output_path=tmp_path / "out.png",
        target_width=640,
        draft_source="cloud",
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    assert result["manifest"]["draft"]["used"] is False
    assert result["manifest"]["draft"]["reason"] == "cloud_unconfigured"
    # 폴백 후에도 ComfyUI는 로컬 입력으로 정상 실행·종료된다.
    assert rec.stop_calls()


# ---------------------------------------------------------------------------
# 7. Stage 3 게이트 — 빈 이미지는 거부
# ---------------------------------------------------------------------------


def test_grade_asset_rejects_blank_output(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]")
    raw = tmp_path / "raw.png"
    Image.new("RGB", (640, 480), (255, 255, 255)).save(raw)

    # photocraft 결과를 그대로 단색으로 두면 게이트가 실패해야 한다.
    def flat_runner(argv, *, stdin_text=None, timeout=300, check=False, log=None):
        out = _out_arg(argv)
        joined = " ".join(str(a) for a in argv)
        if "artwork_classifier.py" in joined:
            return _Result(0, json.dumps([{"artwork_type": "line_art"}]), "")
        Image.new("RGB", (640, 480), (255, 255, 255)).save(out)
        return _Result(0, "", "")

    with pytest.raises(visual_hybrid.VisualHybridError, match="게이트"):
        visual_hybrid.grade_asset(
            raw,
            tmp_path / "out.png",
            "care-interior",
            target_width=640,
            runner=flat_runner,
            paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
        )
