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
        if "vtracer" in joined:
            if "--output" in argv:
                Path(argv[argv.index("--output") + 1]).write_text(
                    '<svg xmlns="http://www.w3.org/2000/svg">'
                    '<path d="M0 0 L10 10"/></svg>',
                    encoding="utf-8",
                )
            return _Result(0, "", "")
        if "potrace" in joined:
            if "-o" in argv:
                Path(argv[argv.index("-o") + 1]).write_text(
                    '<svg xmlns="http://www.w3.org/2000/svg">'
                    '<path d="M0 0 L10 10"/></svg>',
                    encoding="utf-8",
                )
            return _Result(0, "", "")
        if "inkscape" in joined:
            if "--action-list" in argv:
                return _Result(
                    0,
                    "export-do : Do export\n"
                    "select-all : Select all\n"
                    "trace-bitmap : Trace bitmap\n",
                    "",
                )
            target = None
            for token in argv:
                if "export-filename:" in token:
                    target = token.split("export-filename:", 1)[1].split(";", 1)[0]
                elif token.startswith("--export-filename="):
                    target = token.split("=", 1)[1]
            if target:
                Path(target).write_text(
                    '<svg xmlns="http://www.w3.org/2000/svg">'
                    '<path d="M0 0 L10 10"/></svg>',
                    encoding="utf-8",
                )
            return _Result(0, "", "")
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


def _monoline_image(size=(640, 480)) -> Image.Image:
    """모노라인 스모크 흉내: 웜 종이 노이즈 배경 + 다크 선화(가장자리 여백)."""
    width, height = size
    scale = 2
    margin = 56
    big_w, big_h = width * scale, height * scale
    canvas = Image.new("RGB", (big_w, big_h), (242, 236, 226))
    inner = Image.new("RGB", (big_w, big_h), (242, 236, 226))
    draw = ImageDraw.Draw(inner)
    # 선화 필터 흉내: 안쪽 영역에만 사선/원호 스트로크를 그려 테두리는 종이로 남긴다.
    for offset in range(-big_h, big_w + big_h, 64):
        draw.line(
            [(offset, 0), (offset + big_h, big_h)],
            fill=(32, 38, 46),
            width=10,
        )
    for cx in range(margin * scale + 60, (width - margin) * scale, 120):
        for cy in range(margin * scale + 60, (height - margin) * scale, 110):
            draw.ellipse(
                [cx - 36, cy - 36, cx + 36, cy + 36],
                outline=(28, 62, 74),
                width=6,
            )
    box = (
        margin * scale,
        margin * scale,
        (width - margin) * scale,
        (height - margin) * scale,
    )
    canvas.paste(inner.crop(box), box[:2])
    image = canvas.resize((width, height), Image.Resampling.LANCZOS)
    # 결정론 종이 그레인/웜 틴트 — 클린업이 순백으로 스냅해야 하는 배경 노이즈.
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            r, g, b = pixels[x, y]
            noise = ((x * 37 + y * 91) % 25) - 12
            warm = ((x * 13 + y * 17) % 7) - 3
            pixels[x, y] = (
                max(0, min(255, r + noise + warm)),
                max(0, min(255, g + noise)),
                max(0, min(255, b + noise - warm)),
            )
    return image


def _make_monoline_png(path: Path, size=(640, 480)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _monoline_image(size).save(path)
    return path


_PNG_BYTES_CACHE: bytes | None = None


def _png_bytes() -> bytes:
    global _PNG_BYTES_CACHE
    import io

    if _PNG_BYTES_CACHE is None:
        buffer = io.BytesIO()
        _monoline_image().save(buffer, format="PNG")
        _PNG_BYTES_CACHE = buffer.getvalue()
    return _PNG_BYTES_CACHE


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
        # 8GB VRAM 예산 안의 denoise·grain (순백 배경 프리셋은 grain 0 고정)
        assert 0.0 < cfg["denoise"] < 0.5
        if name in visual_hybrid.PURE_WHITE_PRESETS:
            assert cfg["grain"] == 0.0
        else:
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
        ("scribble", "hed/pidi/scribble/ted"),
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


def test_comfy_driver_serializes_workflows_as_list_not_string():
    """원격 드라이버가 워크플로우 JSON을 이중 인코딩해 문자열로 보내지 않는다."""
    workflows = [
        {"1": {"class_type": "LoadImage", "inputs": {"image": "in.png"}}},
        {"1": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}}},
    ]
    code = visual_hybrid.comfy_driver_code(workflows, "/tmp/out.png")
    line = next(row for row in code.splitlines() if row.startswith("wfs = "))
    namespace: dict = {"json": json}
    exec(line, namespace)  # noqa: S102 - 생성된 한 줄 리터럴만 평가한다
    assert namespace["wfs"] == workflows
    assert isinstance(namespace["wfs"], list)


def test_unknown_control_type_and_mode_rejected():
    with pytest.raises(visual_hybrid.VisualHybridError):
        visual_hybrid.build_workflows(
            "guided-generate",
            "care-interior",
            work_w=1024,
            work_h=1024,
            prompt="",
            remote_input_name="in.png",
            control_type="not-a-control",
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


# ---------------------------------------------------------------------------
# 8. 3모드 확장 — inpaint-composite · style-lock · scribble-monoline
# ---------------------------------------------------------------------------


def _iter_links(workflow):
    """모든 [node_id, slot] 링크 참조를 (input_name, ref) 쌍으로 꺼낸다."""
    for node_id, node in workflow.items():
        for input_name, value in node.get("inputs", {}).items():
            if (
                isinstance(value, list)
                and len(value) == 2
                and isinstance(value[0], str)
                and isinstance(value[1], int)
            ):
                yield node_id, input_name, value


def _assert_link_integrity(plan):
    for index, workflow in enumerate(plan["workflows"]):
        for node_id, input_name, ref in _iter_links(workflow):
            assert ref[0] in workflow, (
                f"pass {index}: {node_id}.{input_name} -> 없는 노드 {ref}"
            )
            assert ref[1] >= 0
            target = workflow[ref[0]]
            outputs = target.get("outputs")
            if isinstance(outputs, int):
                assert ref[1] < outputs, f"{node_id}.{input_name} slot 범위 초과 {ref}"


def _class_types(plan):
    return {
        node["class_type"]
        for workflow in plan["workflows"]
        for node in workflow.values()
    }


def test_new_modes_and_monoline_preset_registered():
    assert set(visual_hybrid.MODES) >= {
        "refine-tile",
        "upscale-fast",
        "guided-generate",
        "inpaint-composite",
        "style-lock",
        "scribble-monoline",
    }
    assert "scribble" in visual_hybrid.CONTROL_TYPES
    assert "monoline-illustration" in visual_hybrid.list_presets()
    cfg = visual_hybrid.load_preset("monoline-illustration")
    assert cfg["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert cfg["grain"] == 0.0
    assert cfg["lora"]["name"] == "mndl_monoline_sdxl_v1.safetensors"
    assert cfg["lora"]["name"] == visual_hybrid.DEFAULT_MONOLINE_LORA
    assert cfg["lora"]["strength_model"] == 1.15
    assert cfg["lora"]["model_only"] is True
    assert cfg["lora"]["trigger"] == visual_hybrid.DEFAULT_MONOLINE_LORA_TRIGGER
    neg = cfg["neg"]
    for token in (
        "no text",
        "no letters",
        "no words",
        "no typography",
        "no watermark",
        "no logo",
        "photograph",
        "photorealistic",
        "shading",
        "shadows",
        "color",
        "grey",
        "gradient",
    ):
        assert token in neg


def test_inpaint_composite_plan_workflow_matches_gp66_nodes():
    plan = visual_hybrid.build_plan(
        "inpaint-composite", "d2c-product-studio", inpaint_grow=6, denoise=0.85
    )
    _assert_link_integrity(plan)
    assert plan["mask"] == "mask.png"
    assert plan["inpaint_grow"] == 6
    assert plan["denoise"] == 0.85
    wf = plan["workflows"][0]
    by_type = {node["class_type"]: node for node in wf.values()}
    assert by_type["CheckpointLoaderSimple"]["inputs"]["ckpt_name"] == (
        "zavychromaxl_v80.safetensors"
    )
    assert by_type["LoadImageMask"]["inputs"]["image"] == "mask.png"
    assert by_type["LoadImageMask"]["inputs"]["channel"] == "red"
    assert by_type["INPAINT_LoadFooocusInpaint"]["inputs"] == {
        "head": "fooocus_inpaint_head.pth",
        "patch": "inpaint_v26.fooocus.patch",
    }
    assert by_type["INPAINT_ExpandMask"]["inputs"]["grow"] == 6
    assert "INPAINT_VAEEncodeInpaintConditioning" in by_type
    assert "INPAINT_ApplyFooocusInpaint" in by_type
    # ApplyFooocusInpaint는 VAEEncodeInpaintConditioning의 latent_inpaint(slot 2)를
    # 받고, KSampler는 latent_samples(slot 3)를 받는다.
    assert by_type["INPAINT_ApplyFooocusInpaint"]["inputs"]["latent"][1] == 2
    assert by_type["KSampler"]["inputs"]["latent_image"][1] == 3
    assert by_type["KSampler"]["inputs"]["denoise"] == 0.85


def test_style_lock_plan_uses_ipadapter_vit_h_nodes_and_placeholders():
    plan = visual_hybrid.build_plan("style-lock", "editorial-brand", style_weight=0.65)
    _assert_link_integrity(plan)
    assert plan["style_ref"] == "style_ref.png"
    assert plan["style_weight"] == 0.65
    wf = plan["workflows"][0]
    by_type = {node["class_type"]: node for node in wf.values()}
    assert by_type["IPAdapterModelLoader"]["inputs"]["ipadapter_file"] == (
        "ip-adapter_sdxl_vit-h.safetensors"
    )
    assert by_type["CLIPVisionLoader"]["inputs"]["clip_name"] == (
        "clip-vision_vit-h.safetensors"
    )
    adv = by_type["IPAdapterAdvanced"]["inputs"]
    assert adv["weight"] == 0.65
    assert adv["weight_type"] == "style transfer"
    assert adv["ipadapter"][0] == next(
        k for k, v in wf.items() if v["class_type"] == "IPAdapterModelLoader"
    )
    assert adv["clip_vision"][0] == next(
        k for k, v in wf.items() if v["class_type"] == "CLIPVisionLoader"
    )
    assert adv["image"][0] == next(
        k
        for k, v in wf.items()
        if v["class_type"] == "LoadImage" and v["inputs"]["image"] == "style_ref.png"
    )
    # KSampler는 IPAdapterAdvanced 출력 model(slot 0)을 소비한다.
    assert by_type["KSampler"]["inputs"]["model"][0] == next(
        k for k, v in wf.items() if v["class_type"] == "IPAdapterAdvanced"
    )


def test_scribble_monoline_plan_workflow_and_preset():
    plan = visual_hybrid.build_plan(
        "scribble-monoline",
        "monoline-illustration",
        fast_8step=True,
        vectorize_svg=True,
    )
    _assert_link_integrity(plan)
    assert plan["preset"] == "monoline-illustration"
    assert plan["control_type"] == "scribble"
    assert plan["lora"]["name"] == "mndl_monoline_sdxl_v1.safetensors"
    assert plan["lora"]["strength_model"] == 1.15
    assert plan["lora_name"] == "mndl_monoline_sdxl_v1.safetensors"
    assert plan["lora_strength"] == 1.15
    assert plan["postprocess"]["vectorize_svg"] is True
    assert plan["fast_8step"] is True
    wf = plan["workflows"][0]
    assert wf["6"]["class_type"] == "SetUnionControlNetType"
    assert wf["6"]["inputs"]["type"] == "hed/pidi/scribble/ted"
    assert wf["5"]["inputs"]["control_net_name"] == (
        "xinsir-controlnet-union-sdxl-1.0-promax.safetensors"
    )
    assert wf["7"]["inputs"]["strength"] == 0.65
    assert wf["7"]["inputs"]["start_percent"] == 0.0
    assert wf["7"]["inputs"]["end_percent"] == 0.80
    # 모노라인 LoRA는 LoraLoaderModelOnly, 8-step LoRA는 기존 LoraLoader로 체이닝.
    assert wf["90"]["class_type"] == "LoraLoaderModelOnly"
    assert wf["90"]["inputs"]["lora_name"] == ("mndl_monoline_sdxl_v1.safetensors")
    assert wf["90"]["inputs"]["strength_model"] == 1.15
    assert wf["90"]["inputs"]["model"] == ["1", 0]
    assert "clip" not in wf["90"]["inputs"]
    assert wf["91"]["class_type"] == "LoraLoader"
    assert wf["91"]["inputs"]["lora_name"] == ("Hyper-SDXL-8steps-CFG-lora.safetensors")
    assert wf["91"]["inputs"]["model"] == ["90", 0]
    assert wf["9"]["inputs"]["model"] == ["91", 0]
    loras = [
        node
        for node in wf.values()
        if node["class_type"] in ("LoraLoader", "LoraLoaderModelOnly")
    ]
    names = [node["inputs"]["lora_name"] for node in loras]
    assert names == [
        "mndl_monoline_sdxl_v1.safetensors",
        "Hyper-SDXL-8steps-CFG-lora.safetensors",
    ]
    assert wf["9"]["inputs"]["steps"] == 8
    assert wf["9"]["inputs"]["cfg"] <= 2.0
    assert "LoraLoaderModelOnly" in _class_types(plan)
    assert "LoraLoader" in _class_types(plan)


def test_lora_override_replaces_monoline_default():
    plan = visual_hybrid.build_plan(
        "scribble-monoline",
        "monoline-illustration",
        lora={"name": "custom-line.safetensors", "strength_model": 0.7},
    )
    names = [
        node["inputs"]["lora_name"]
        for node in plan["workflows"][0].values()
        if node["class_type"] in ("LoraLoader", "LoraLoaderModelOnly")
    ]
    assert names == ["custom-line.safetensors"]
    node = next(
        node
        for node in plan["workflows"][0].values()
        if node["class_type"] == "LoraLoaderModelOnly"
    )
    assert node["inputs"]["strength_model"] == 0.7


def test_style_ref_chains_on_existing_and_new_modes():
    for mode in ("refine-tile", "guided-generate", "inpaint-composite"):
        plan = visual_hybrid.build_plan(
            mode,
            "care-interior",
            style_ref=Path("ref.png"),
            style_weight=0.6,
        )
        _assert_link_integrity(plan)
        assert plan["style_ref"] == "style_ref.png"
        assert plan["style_weight"] == 0.6
        wf = plan["workflows"][0]
        by_type = {node["class_type"]: node for node in wf.values()}
        assert "IPAdapterAdvanced" in by_type
        assert by_type["IPAdapterAdvanced"]["inputs"]["weight"] == 0.6
        # KSampler model은 IPAdapterAdvanced(또는 inpaint인 경우 ApplyFooocus)에서 이어진다.
        if mode == "inpaint-composite":
            assert by_type["INPAINT_ApplyFooocusInpaint"]["inputs"]["model"][0] == (
                next(k for k, v in wf.items() if v["class_type"] == "IPAdapterAdvanced")
            )
        else:
            assert by_type["KSampler"]["inputs"]["model"][0] == next(
                k for k, v in wf.items() if v["class_type"] == "IPAdapterAdvanced"
            )
    # style-ref가 없으면 기존 워크플로우에 IPAdapter 노드가 없어야 한다.
    plain = visual_hybrid.build_plan("refine-tile", "care-interior")
    assert "IPAdapterAdvanced" not in _class_types(plain)


def test_fail_closed_validation_plan_and_run(tmp_path):
    with pytest.raises(visual_hybrid.VisualHybridError, match="style_weight"):
        visual_hybrid.build_plan("style-lock", "editorial-brand", style_weight=0.0)
    with pytest.raises(visual_hybrid.VisualHybridError, match="style_weight"):
        visual_hybrid.build_plan("refine-tile", "care-interior", style_weight=1.3)
    with pytest.raises(visual_hybrid.VisualHybridError, match="inpaint_grow"):
        visual_hybrid.build_plan(
            "inpaint-composite", "d2c-product-studio", inpaint_grow=-1
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="safetensors"):
        visual_hybrid.build_plan(
            "scribble-monoline",
            "monoline-illustration",
            lora={"name": "bad.bin", "strength_model": 0.8},
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="fast-8step"):
        visual_hybrid.build_plan("guided-generate", "care-interior", fast_8step=True)

    input_png = _make_png(tmp_path / "in.png")
    rec = Recorder(gpu_lines="[]")
    with pytest.raises(visual_hybrid.VisualHybridError, match="mask"):
        visual_hybrid.run(
            mode="inpaint-composite",
            input_path=input_png,
            output_path=tmp_path / "out.png",
            runner=rec,
            paths=visual_hybrid.VisualPaths(assets_dir=tmp_path),
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="마스크"):
        visual_hybrid.run(
            mode="inpaint-composite",
            input_path=input_png,
            output_path=tmp_path / "out.png",
            mask_path=tmp_path / "missing_mask.png",
            runner=rec,
            paths=visual_hybrid.VisualPaths(assets_dir=tmp_path),
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="style-ref"):
        visual_hybrid.run(
            mode="style-lock",
            input_path=input_png,
            output_path=tmp_path / "out.png",
            runner=rec,
            paths=visual_hybrid.VisualPaths(assets_dir=tmp_path),
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="스타일 레퍼런스"):
        visual_hybrid.run(
            mode="style-lock",
            input_path=input_png,
            output_path=tmp_path / "out.png",
            style_ref=tmp_path / "missing_ref.png",
            runner=rec,
            paths=visual_hybrid.VisualPaths(assets_dir=tmp_path),
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="style_weight"):
        visual_hybrid.run(
            mode="style-lock",
            input_path=input_png,
            output_path=tmp_path / "out.png",
            style_ref=input_png,
            style_weight=1.5,
            runner=rec,
            paths=visual_hybrid.VisualPaths(assets_dir=tmp_path),
        )
    # 어떤 거부도 GPU 기동·종료를 건드리지 않았다.
    assert not any("ondemand.sh" in j for j in rec.joined)


def test_run_style_lock_chains_ipadapter_and_writes_manifest(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]")
    ref = _make_png(tmp_path / "ref.png")
    result = visual_hybrid.run(
        mode="style-lock",
        preset="editorial-brand",
        input_path=_make_png(tmp_path / "in.png"),
        output_path=tmp_path / "out.png",
        style_ref=ref,
        style_weight=0.65,
        target_width=640,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["mode"] == "style-lock"
    assert manifest["style_ref"] == str(ref)
    assert manifest["style_weight"] == 0.65
    assert manifest["loras"] == []
    wf = result["plan"]["workflows"][0]
    assert "IPAdapterAdvanced" in {n["class_type"] for n in wf.values()}
    assert rec.stop_calls()
    # style_ref 파일이 원격 input/style_ref.png로 푸시된다.
    assert any("style_ref.png" in j for j in rec.joined)


def test_run_inpaint_composite_pushes_mask_and_stops(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]")
    mask = _make_png(tmp_path / "mask.png", size=(320, 240))
    result = visual_hybrid.run(
        mode="inpaint-composite",
        preset="d2c-product-studio",
        input_path=_make_png(tmp_path / "in.png"),
        output_path=tmp_path / "out.png",
        mask_path=mask,
        inpaint_grow=8,
        denoise=0.9,
        target_width=640,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["mode"] == "inpaint-composite"
    assert manifest["mask"] == str(mask)
    assert manifest["inpaint_grow"] == 8
    assert manifest["denoise"] == 0.9
    assert any("mask.png" in j for j in rec.joined)
    assert "INPAINT_ApplyFooocusInpaint" in _class_types(result["plan"])
    assert rec.stop_calls()


def test_run_scribble_monoline_fast_and_vectorize_mock(
    tmp_path, assets_dir, monkeypatch
):
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: "/usr/bin/vtracer" if name == "vtracer" else None,
    )
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="scribble-monoline",
        preset="monoline-illustration",
        input_path=_make_png(tmp_path / "scribble.png"),
        output_path=tmp_path / "out.png",
        target_width=640,
        fast_8step=True,
        vectorize_svg=True,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["mode"] == "scribble-monoline"
    assert manifest["control_type"] == "scribble"
    assert manifest["fast_8step"] is True
    assert manifest["lora_name"] == "mndl_monoline_sdxl_v1.safetensors"
    assert manifest["lora_strength"] == 1.15
    assert manifest["grain"] == 0.0
    assert manifest["grading"]["monoline_clean"] is True
    assert manifest["grading"]["photo_grading"] is False
    assert manifest["grading"]["paper_grain"] is False
    assert manifest["grading"]["background"] == "#FFFFFF"
    assert manifest["postprocess"]["vectorize_svg"] is True
    assert manifest["postprocess"]["generated"] is True
    assert manifest["postprocess"]["backend"] == "vtracer"
    assert manifest["postprocess"]["tool"] == "vtracer"
    svg_path = Path(manifest["postprocess"]["svg"])
    assert svg_path.is_file()
    assert svg_path.suffix == ".svg"
    assert any("vtracer" in j for j in rec.joined)
    # 모노라인 경로는 사진형 색보정·종이 그레인 CLI를 호출하지 않는다.
    assert not any("photocraft-cli" in j for j in rec.joined)
    assert not any("image_postprocess.py" in j for j in rec.joined)
    # 최종 PNG 모서리 배경은 순백(#FFFFFF)이다.
    output = Image.open(result["path"]).convert("RGB")
    width, height = output.size
    for corner in (
        (0, 0),
        (width - 1, 0),
        (0, height - 1),
        (width - 1, height - 1),
    ):
        assert output.getpixel(corner) == (255, 255, 255)
    saved = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert saved["postprocess"]["generated"] is True
    assert saved["postprocess"]["backend"] == "vtracer"
    assert rec.stop_calls()


def test_run_scribble_vectorize_without_vtracer_is_recorded(
    tmp_path, assets_dir, monkeypatch
):
    monkeypatch.setattr(visual_hybrid.shutil, "which", lambda name: None)
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="scribble-monoline",
        input_path=_make_png(tmp_path / "scribble.png"),
        output_path=tmp_path / "out.png",
        target_width=640,
        vectorize_svg=True,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    post = result["manifest"]["postprocess"]
    assert post["vectorize_svg"] is True
    assert post["generated"] is False
    assert post["backend"] == "none"
    assert post["tool"] == "none"
    assert post["svg"] is None
    assert post["reason"] == "no_vectorizer_found"
    assert [item["backend"] for item in post["attempts"]] == [
        "vtracer",
        "potrace",
        "inkscape",
    ]
    assert all(item["status"] == "not_found" for item in post["attempts"])


# ---------------------------------------------------------------------------
# 9. 순백 클린업 + SVG 벡터화 자동 폴백 회귀
# ---------------------------------------------------------------------------


def test_monoline_preset_grain_is_zero():
    cfg = visual_hybrid.load_preset("monoline-illustration")
    assert cfg["grain"] == 0.0
    # 기존 사진·3D·스토리북 프리셋의 grain은 그대로 유지된다(하위 호환).
    for name in visual_hybrid.list_presets():
        if name in visual_hybrid.PURE_WHITE_PRESETS:
            continue
        assert 0.0 < visual_hybrid.load_preset(name)["grain"] < 0.1


def test_grade_asset_monoline_cleans_white_without_photo_grading(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]")
    raw = _make_monoline_png(tmp_path / "raw_monoline.png")
    out = tmp_path / "clean.png"
    result = visual_hybrid.grade_asset(
        raw,
        out,
        "monoline-illustration",
        mode="scribble-monoline",
        target_width=640,
        seed=20261207,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    joined = rec.joined
    assert not any("photocraft-cli" in j for j in joined)
    assert not any("image_postprocess.py" in j for j in joined)
    assert result["grading"]["monoline_clean"] is True
    assert result["grading"]["photo_grading"] is False
    assert result["grading"]["paper_grain"] is False
    assert result["grading"]["background"] == "#FFFFFF"
    assert result["grading"]["cleanup"]["white_point"] == (
        visual_hybrid.MONOLINE_WHITE_POINT
    )
    image = Image.open(out).convert("RGB")
    width, height = image.size
    assert (width, height) == (640, 480)
    for corner in (
        (0, 0),
        (width - 1, 0),
        (0, height - 1),
        (width - 1, height - 1),
    ):
        assert image.getpixel(corner) == (255, 255, 255)
    assert result["stats"]["background"] == [255, 255, 255]
    # 배경은 순백, 그 위 선화는 남아있다(비-blank 게이트 통과).
    getter = getattr(image, "get_flattened_data", None)
    pixels = list(getter()) if getter is not None else list(image.getdata())
    dark = sum(1 for pixel in pixels if any(channel < 200 for channel in pixel))
    assert dark > 0
    assert (
        result["gate"]["min_content"]
        == (visual_hybrid.MONOLINE_GATE_OVERRIDES["min_content"])
    )


def test_vectorize_prefers_vtracer_over_fallbacks(tmp_path, monkeypatch):
    png = _make_monoline_png(tmp_path / "line.png")
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: f"/usr/bin/{name}",
    )
    rec = Recorder(gpu_lines="[]")
    info = visual_hybrid.vectorize_to_svg(png, runner=rec)
    assert info["backend"] == "vtracer"
    assert info["tool"] == "vtracer"
    assert info["generated"] is True
    svg = Path(info["svg"])
    assert svg == png.with_suffix(".svg")
    assert svg.is_file()
    assert any("vtracer" in j for j in rec.joined)
    assert not any("potrace" in j for j in rec.joined)
    assert not any("inkscape" in j for j in rec.joined)
    assert [item["backend"] for item in info["attempts"]] == ["vtracer"]


def test_vectorize_falls_back_to_potrace_with_binarized_bmp(tmp_path, monkeypatch):
    png = _make_monoline_png(tmp_path / "line.png")
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: "/usr/bin/potrace" if name == "potrace" else None,
    )
    base = Recorder(gpu_lines="[]")
    observed = {}

    def runner(argv, **kwargs):
        argv = [str(a) for a in argv]
        joined = " ".join(argv)
        if "potrace" in joined:
            source = Path(argv[-1])
            observed["exists"] = source.is_file()
            observed["suffix"] = source.suffix
            observed["mode"] = Image.open(source).mode
        return base(argv, **kwargs)

    info = visual_hybrid.vectorize_to_svg(png, runner=runner)
    assert info["backend"] == "potrace"
    assert info["tool"] == "potrace"
    assert info["generated"] is True
    svg = Path(info["svg"])
    assert svg.is_file()
    assert observed == {"exists": True, "suffix": ".bmp", "mode": "1"}
    assert [item["backend"] for item in info["attempts"]] == ["vtracer", "potrace"]
    assert info["attempts"][0]["status"] == "not_found"
    assert info["attempts"][1]["status"] == "ok"
    argv = base.calls[0]["argv"]
    assert "-s" in argv and "-o" in argv
    assert argv[-1].endswith(".bmp")
    assert argv[argv.index("-o") + 1] == str(svg)


def test_vectorize_falls_back_to_inkscape_trace_with_xvfb(tmp_path, monkeypatch):
    png = _make_monoline_png(tmp_path / "line.png")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in ("inkscape", "xvfb-run") else None,
    )
    rec = Recorder(gpu_lines="[]")
    info = visual_hybrid.vectorize_to_svg(png, runner=rec)
    assert info["backend"] == "inkscape"
    assert info["tool"] == "inkscape"
    assert info["generated"] is True
    svg = Path(info["svg"])
    assert svg.is_file()
    assert [item["backend"] for item in info["attempts"]] == [
        "vtracer",
        "potrace",
        "inkscape",
    ]
    assert [item["status"] for item in info["attempts"]] == [
        "not_found",
        "not_found",
        "ok",
    ]
    assert any("inkscape" in j for j in rec.joined)
    assert any("xvfb-run" in j for j in rec.joined)
    assert any("trace-bitmap" in j for j in rec.joined)
    assert any("export-filename:" in j for j in rec.joined)
    assert not any("--export-type=svg" in j for j in rec.joined)


def test_vectorize_inkscape_without_trace_action_fails_cleanly(tmp_path, monkeypatch):
    png = _make_monoline_png(tmp_path / "line.png")
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: "/usr/bin/inkscape" if name == "inkscape" else None,
    )
    base = Recorder(gpu_lines="[]")
    seen = []

    def runner(argv, **kwargs):
        argv = [str(a) for a in argv]
        if "--action-list" in argv:
            seen.append(argv)
            return _Result(
                0,
                "export-do : Do export\nselect-all : Select all\n",
                "",
            )
        return base(argv, **kwargs)

    info = visual_hybrid.vectorize_to_svg(png, runner=runner)
    assert info["generated"] is False
    assert info["backend"] == "none"
    assert info["tool"] == "none"
    assert info["svg"] is None
    assert info["reason"] == "no_tracing_backend"
    assert [item["status"] for item in info["attempts"]] == [
        "not_found",
        "not_found",
        "unsupported",
    ]
    # 액션 조회만 하고 PNG를 SVG로 내보내는 크래시 경로는 호출하지 않는다.
    assert seen and all("--action-list" in argv for argv in seen)
    assert base.calls == []
    assert not png.with_suffix(".svg").exists()


def test_vectorize_rejects_image_only_svg_and_deletes_file(tmp_path, monkeypatch):
    png = _make_monoline_png(tmp_path / "line.png")
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: "/usr/bin/vtracer" if name == "vtracer" else None,
    )
    base = Recorder(gpu_lines="[]")

    def runner(argv, **kwargs):
        argv = [str(a) for a in argv]
        joined = " ".join(argv)
        if "vtracer" in joined and "--output" in argv:
            target = Path(argv[argv.index("--output") + 1])
            target.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg">'
                '<image href="data:image/png;base64,AAAA"/></svg>',
                encoding="utf-8",
            )
            return _Result(0, "", "")
        return base(argv, **kwargs)

    info = visual_hybrid.vectorize_to_svg(png, runner=runner)
    assert info["generated"] is False
    assert info["backend"] == "none"
    assert info["tool"] == "none"
    assert info["svg"] is None
    assert info["reason"] == "vectorizer_failed"
    assert [item["status"] for item in info["attempts"]] == [
        "invalid_svg",
        "not_found",
        "not_found",
    ]
    assert info["attempts"][0]["reason"] == "image_only_wrapper"
    assert "image_only_wrapper" in info["attempts"][0]["error"]
    assert not png.with_suffix(".svg").exists()


def test_vectorize_falls_through_after_image_only_svg_to_next_backend(
    tmp_path, monkeypatch
):
    png = _make_monoline_png(tmp_path / "line.png")
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in ("vtracer", "potrace") else None,
    )
    base = Recorder(gpu_lines="[]")

    def runner(argv, **kwargs):
        argv = [str(a) for a in argv]
        joined = " ".join(argv)
        if "vtracer" in joined and "--output" in argv:
            Path(argv[argv.index("--output") + 1]).write_text(
                '<svg xmlns="http://www.w3.org/2000/svg">'
                '<image href="data:image/png;base64,AAAA"/></svg>',
                encoding="utf-8",
            )
            return _Result(0, "", "")
        return base(argv, **kwargs)

    info = visual_hybrid.vectorize_to_svg(png, runner=runner)
    assert info["generated"] is True
    assert info["backend"] == "potrace"
    assert info["tool"] == "potrace"
    assert [item["status"] for item in info["attempts"]] == [
        "invalid_svg",
        "ok",
    ]
    svg = Path(info["svg"])
    assert svg.is_file()
    assert "<path" in svg.read_text(encoding="utf-8")


def test_vectorize_all_backends_missing_records_gracefully(tmp_path, monkeypatch):
    png = _make_monoline_png(tmp_path / "line.png")
    monkeypatch.setattr(visual_hybrid.shutil, "which", lambda name: None)
    rec = Recorder(gpu_lines="[]")
    info = visual_hybrid.vectorize_to_svg(png, runner=rec)
    assert info["backend"] == "none"
    assert info["tool"] == "none"
    assert info["generated"] is False
    assert info["svg"] is None
    assert info["reason"] == "no_vectorizer_found"
    assert [item["backend"] for item in info["attempts"]] == [
        "vtracer",
        "potrace",
        "inkscape",
    ]
    assert all(item["status"] == "not_found" for item in info["attempts"])
    assert rec.calls == []


def test_run_scribble_manifest_records_potrace_fallback(
    tmp_path, assets_dir, monkeypatch
):
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: "/usr/bin/potrace" if name == "potrace" else None,
    )
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="scribble-monoline",
        preset="monoline-illustration",
        input_path=_make_png(tmp_path / "scribble.png"),
        output_path=tmp_path / "out.png",
        target_width=640,
        vectorize_svg=True,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    post = result["manifest"]["postprocess"]
    assert post["backend"] == "potrace"
    assert post["tool"] == "potrace"
    assert post["generated"] is True
    assert Path(post["svg"]).is_file()
    assert any("potrace" in j for j in rec.joined)
    assert not any("vtracer" in j for j in rec.joined)
    assert not any("inkscape" in j for j in rec.joined)
    saved = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert saved["postprocess"]["backend"] == "potrace"
    assert saved["postprocess"]["svg"] == post["svg"]
    assert rec.stop_calls()


# ---------------------------------------------------------------------------
# 10. 커스텀 모노라인 LoRA(mndl_monoline_sdxl_v1) 기본 배선 회귀
# ---------------------------------------------------------------------------

MONOLINE_REQUIRED_NEGATIVE_TOKENS = (
    "no logo",
    "no text",
    "letters",
    "logo",
    "signature",
    "photograph",
    "photorealistic",
    "realistic",
    "3d render",
    "shading",
    "shadows",
    "soft lighting",
    "studio photo",
    "color",
    "grey",
    "gradient",
    "ceramic sheen",
    "specular highlight",
    "reflection",
    "table",
    "background blur",
    "depth of field",
    "watermark",
)


def _lora_loader_nodes(workflow):
    return [
        (node_id, node)
        for node_id, node in workflow.items()
        if node["class_type"] in ("LoraLoader", "LoraLoaderModelOnly")
    ]


@pytest.mark.parametrize(
    "mode,preset",
    [
        ("scribble-monoline", "monoline-illustration"),
        ("guided-generate", "monoline-illustration"),
    ],
)
def test_monoline_default_injects_model_only_lora_trigger_and_negative(mode, preset):
    plan = visual_hybrid.build_plan(
        mode, preset, prompt="steaming espresso mug on a ceramic cup"
    )
    _assert_link_integrity(plan)
    wf = plan["workflows"][0]
    loaders = _lora_loader_nodes(wf)
    assert len(loaders) == 1
    node_id, node = loaders[0]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "mndl_monoline_sdxl_v1.safetensors"
    assert node["inputs"]["strength_model"] == 1.15
    assert node["inputs"]["model"] == ["1", 0]
    assert "clip" not in node["inputs"]
    assert wf["9"]["inputs"]["model"] == [node_id, 0]
    # positive prompt: trigger 선두 + 프롬프트 + 프리셋 접미사
    positive = wf["2"]["inputs"]["text"]
    assert positive.startswith("mndl_monoline, ")
    assert "steaming espresso mug on a ceramic cup" in positive
    assert positive.count("mndl_monoline") == 1
    negative = wf["3"]["inputs"]["text"]
    for token in MONOLINE_REQUIRED_NEGATIVE_TOKENS:
        assert token in negative
    assert wf["7"]["inputs"]["strength"] == 0.65
    assert wf["7"]["inputs"]["end_percent"] == 0.80
    assert plan["lora_name"] == "mndl_monoline_sdxl_v1.safetensors"
    assert plan["lora_strength"] == 1.15


def test_monoline_trigger_injection_is_idempotent():
    plan = visual_hybrid.build_plan(
        "scribble-monoline",
        "monoline-illustration",
        prompt="mndl_monoline espresso mug line art",
    )
    positive = plan["workflows"][0]["2"]["inputs"]["text"]
    assert positive.startswith("mndl_monoline espresso mug line art")
    assert positive.count("mndl_monoline") == 1


def test_monoline_lora_strength_depends_on_checkpoint(monkeypatch):
    assert (
        visual_hybrid.default_monoline_lora_strength("zavychromaxl_v80.safetensors")
        == 1.15
    )
    assert (
        visual_hybrid.default_monoline_lora_strength("sd_xl_base_1.0.safetensors")
        == 1.10
    )
    monkeypatch.setitem(
        visual_hybrid.PRESETS,
        "monoline-illustration",
        {
            **visual_hybrid.PRESETS["monoline-illustration"],
            "checkpoint": "sd_xl_base_1.0.safetensors",
        },
    )
    plan = visual_hybrid.build_plan(
        "scribble-monoline", "monoline-illustration", prompt="mug"
    )
    node = plan["workflows"][0]["90"]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["strength_model"] == 1.10
    assert plan["lora_strength"] == 1.10


def test_monoline_standard_20step_has_only_model_lora():
    plan = visual_hybrid.build_plan(
        "scribble-monoline", "monoline-illustration", prompt="mug"
    )
    wf = plan["workflows"][0]
    loaders = _lora_loader_nodes(wf)
    assert [node["inputs"]["lora_name"] for _, node in loaders] == [
        "mndl_monoline_sdxl_v1.safetensors"
    ]
    assert all(node["class_type"] == "LoraLoaderModelOnly" for _, node in loaders)
    assert wf["9"]["inputs"]["steps"] == 24
    assert wf["9"]["inputs"]["model"] == ["90", 0]


def test_monoline_no_lora_omits_loader_and_trigger_but_keeps_guardrails():
    plan = visual_hybrid.build_plan(
        "scribble-monoline",
        "monoline-illustration",
        prompt="steaming mug",
        no_lora=True,
    )
    wf = plan["workflows"][0]
    assert _lora_loader_nodes(wf) == []
    assert plan["lora"] is None
    assert plan["lora_name"] is None
    assert plan["lora_strength"] is None
    assert plan["loras"] == []
    assert wf["9"]["inputs"]["model"] == ["1", 0]
    positive = wf["2"]["inputs"]["text"]
    assert "mndl_monoline" not in positive
    assert positive.startswith("steaming mug")
    negative = wf["3"]["inputs"]["text"]
    for token in MONOLINE_REQUIRED_NEGATIVE_TOKENS:
        assert token in negative


def test_monoline_custom_lora_name_and_strength_overrides(tmp_path, assets_dir):
    plan = visual_hybrid.build_plan(
        "scribble-monoline",
        "monoline-illustration",
        prompt="mug",
        lora_name="custom_monoline.safetensors",
        lora_strength=0.9,
    )
    node = plan["workflows"][0]["90"]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "custom_monoline.safetensors"
    assert node["inputs"]["strength_model"] == 0.9
    assert plan["lora_name"] == "custom_monoline.safetensors"
    assert plan["lora_strength"] == 0.9

    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="scribble-monoline",
        preset="monoline-illustration",
        input_path=_make_png(tmp_path / "scribble.png"),
        output_path=tmp_path / "out.png",
        target_width=640,
        lora_name="custom_monoline.safetensors",
        lora_strength=0.9,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["lora_name"] == "custom_monoline.safetensors"
    assert manifest["lora_strength"] == 0.9
    saved = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert saved["lora_name"] == "custom_monoline.safetensors"
    assert saved["lora_strength"] == 0.9
    assert rec.stop_calls()


def test_monoline_no_lora_manifest_records_null_and_no_trigger(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="scribble-monoline",
        preset="monoline-illustration",
        input_path=_make_png(tmp_path / "scribble.png"),
        output_path=tmp_path / "out.png",
        target_width=640,
        no_lora=True,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["lora"] is None
    assert manifest["lora_name"] is None
    assert manifest["lora_strength"] is None
    assert manifest["loras"] == []
    wf = result["plan"]["workflows"][0]
    assert _lora_loader_nodes(wf) == []
    assert "mndl_monoline" not in wf["2"]["inputs"]["text"]
    assert rec.stop_calls()


@pytest.mark.parametrize(
    "mode,preset",
    [
        ("inpaint-composite", "d2c-product-studio"),
        ("style-lock", "editorial-brand"),
        ("guided-generate", "care-interior"),
        ("refine-tile", "b2b-tech-object"),
    ],
)
def test_non_monoline_presets_do_not_attach_monoline_lora(mode, preset):
    plan = visual_hybrid.build_plan(
        mode,
        preset,
        prompt="product photograph",
        style_ref=Path("ref.png") if mode == "style-lock" else None,
    )
    _assert_link_integrity(plan)
    assert plan["lora"] is None
    assert plan["lora_name"] is None
    assert plan["lora_strength"] is None
    assert plan["loras"] == []
    for wf in plan["workflows"]:
        assert _lora_loader_nodes(wf) == []
        assert "mndl_monoline" not in json.dumps(wf)
        assert "ceramic sheen" not in json.dumps(wf)


def test_non_monoline_accepts_explicit_lora_name_override():
    plan = visual_hybrid.build_plan(
        "guided-generate",
        "care-interior",
        prompt="interior",
        lora_name="editorial-ink.safetensors",
        lora_strength=0.85,
    )
    wf = plan["workflows"][0]
    loaders = _lora_loader_nodes(wf)
    assert len(loaders) == 1
    node = loaders[0][1]
    assert node["class_type"] == "LoraLoader"
    assert node["inputs"]["lora_name"] == "editorial-ink.safetensors"
    assert node["inputs"]["strength_model"] == 0.85
    assert node["inputs"]["strength_clip"] == 0.85
    assert "mndl_monoline" not in wf["2"]["inputs"]["text"]
    assert "mndl_monoline" not in json.dumps(plan["workflows"])
    assert plan["lora_name"] == "editorial-ink.safetensors"
    assert plan["lora_strength"] == 0.85


def test_no_lora_conflicts_with_lora_override_flags():
    with pytest.raises(visual_hybrid.VisualHybridError, match="no-lora"):
        visual_hybrid.build_plan(
            "scribble-monoline",
            "monoline-illustration",
            no_lora=True,
            lora_name="other.safetensors",
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="no-lora"):
        visual_hybrid.build_plan(
            "scribble-monoline",
            "monoline-illustration",
            no_lora=True,
            lora_strength=1.0,
        )


def test_cli_monoline_lora_override_and_no_lora_flags(capsys):
    from scripts import visual_hybrid as cli

    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "scribble-monoline",
                "--lora-name",
                "custom.safetensors",
                "--lora-strength",
                "0.95",
            ]
        )
        == 0
    )
    plan = json.loads(capsys.readouterr().out)
    assert plan["lora_name"] == "custom.safetensors"
    assert plan["lora_strength"] == 0.95
    node = plan["workflows"][0]["90"]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "custom.safetensors"
    assert node["inputs"]["strength_model"] == 0.95

    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "scribble-monoline",
                "--no-lora",
                "--prompt",
                "mug",
            ]
        )
        == 0
    )
    no_lora_plan = json.loads(capsys.readouterr().out)
    assert no_lora_plan["lora"] is None
    assert no_lora_plan["lora_name"] is None
    assert _lora_loader_nodes(no_lora_plan["workflows"][0]) == []
    assert "mndl_monoline" not in no_lora_plan["workflows"][0]["2"]["inputs"]["text"]


# ---------------------------------------------------------------------------
# 11. 3종 신규 Mindulle LoRA(doodle · object3d · podium) + scribble-doodle 회귀
# ---------------------------------------------------------------------------

DOODLE_REQUIRED_NEGATIVE_TOKENS = (
    "photograph",
    "photorealistic",
    "realistic",
    "3d render",
    "shading",
    "shadows",
    "soft lighting",
    "studio photo",
    "color",
    "grey",
    "gradient",
    "halftone",
    "paper texture",
    "specular highlight",
    "reflection",
    "table background",
    "watermark",
    "text",
    "letters",
    "logo",
    "signature",
)

OBJECT3D_REQUIRED_NEGATIVE_TOKENS = (
    "neon",
    "glossy plastic",
    "busy background",
    "people",
    "text",
    "logo",
)

PODIUM_REQUIRED_NEGATIVE_TOKENS = (
    "product",
    "bottle",
    "cosmetics",
    "jar",
    "box",
    "cup",
    "person",
    "hand",
    "clutter",
    "text",
    "logo",
)


def test_new_doodle_object3d_podium_presets_and_mode_registered():
    assert "scribble-doodle" in visual_hybrid.MODES
    assert visual_hybrid.default_preset_for_mode("scribble-doodle") == (
        "doodle-illustration"
    )
    assert visual_hybrid.default_preset_for_mode("scribble-monoline") == (
        "monoline-illustration"
    )
    presets = set(visual_hybrid.list_presets())
    assert {"doodle-illustration", "object3d-minimal", "podium-unmanned"} <= presets

    doodle = visual_hybrid.load_preset("doodle-illustration")
    assert doodle["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert doodle["grain"] == 0.0
    assert doodle["lora"]["name"] == "mndl_doodle_sdxl_v1.safetensors"
    assert doodle["lora"]["strength_model"] == 1.15
    assert doodle["lora"]["model_only"] is True
    assert doodle["lora"]["trigger"] == "mndl_doodle"
    for token in DOODLE_REQUIRED_NEGATIVE_TOKENS:
        assert token in doodle["neg"]

    obj3d = visual_hybrid.load_preset("object3d-minimal")
    assert obj3d["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert 0.0 < obj3d["grain"] < 0.1
    assert obj3d["lora"]["name"] == "mndl_object3d_sdxl_v1.safetensors"
    assert obj3d["lora"]["strength_model"] == 0.95
    assert obj3d["lora"]["model_only"] is True
    assert obj3d["lora"]["trigger"] == "mndl_object3d"
    for token in OBJECT3D_REQUIRED_NEGATIVE_TOKENS:
        assert token in obj3d["neg"]

    podium = visual_hybrid.load_preset("podium-unmanned")
    assert podium["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert 0.0 < podium["grain"] < 0.1
    assert podium["lora"]["name"] == "mndl_podium_sdxl_v1.safetensors"
    assert podium["lora"]["strength_model"] == 0.95
    assert podium["lora"]["model_only"] is True
    assert podium["lora"]["trigger"] == "mndl_podium"
    for token in PODIUM_REQUIRED_NEGATIVE_TOKENS:
        assert token in podium["neg"]


@pytest.mark.parametrize(
    "mode,preset",
    [
        ("scribble-doodle", None),
        ("scribble-doodle", "doodle-illustration"),
        ("guided-generate", "doodle-illustration"),
    ],
)
def test_doodle_default_injects_model_only_lora_trigger_controlnet_and_negative(
    mode, preset
):
    plan = visual_hybrid.build_plan(
        mode, preset, prompt="cozy sleeping cat on an open notebook"
    )
    _assert_link_integrity(plan)
    assert plan["preset"] == "doodle-illustration"
    if mode == "scribble-doodle":
        assert plan["control_type"] == "scribble"
    wf = plan["workflows"][0]
    loaders = _lora_loader_nodes(wf)
    assert len(loaders) == 1
    node_id, node = loaders[0]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "mndl_doodle_sdxl_v1.safetensors"
    assert node["inputs"]["strength_model"] == 1.15
    assert node["inputs"]["model"] == ["1", 0]
    assert "clip" not in node["inputs"]
    assert wf["9"]["inputs"]["model"] == [node_id, 0]
    positive = wf["2"]["inputs"]["text"]
    assert positive.startswith("mndl_doodle, ")
    assert "cozy sleeping cat on an open notebook" in positive
    assert positive.count("mndl_doodle") == 1
    assert "mndl_monoline" not in positive
    negative = wf["3"]["inputs"]["text"]
    for token in DOODLE_REQUIRED_NEGATIVE_TOKENS:
        assert token in negative
    if mode == "scribble-doodle":
        assert wf["6"]["inputs"]["type"] == "hed/pidi/scribble/ted"
        assert wf["11"]["inputs"]["filename_prefix"] == "hybrid_doodle"
    assert wf["7"]["inputs"]["strength"] == 0.65
    assert wf["7"]["inputs"]["start_percent"] == 0.0
    assert wf["7"]["inputs"]["end_percent"] == 0.80
    assert plan["lora_name"] == "mndl_doodle_sdxl_v1.safetensors"
    assert plan["lora_strength"] == 1.15


def test_doodle_lora_strength_calibration_and_idempotent_trigger(monkeypatch):
    assert (
        visual_hybrid.default_doodle_lora_strength("zavychromaxl_v80.safetensors")
        == 1.15
    )
    assert (
        visual_hybrid.default_doodle_lora_strength("sd_xl_base_1.0.safetensors")
        == 1.10
    )
    plan_idem = visual_hybrid.build_plan(
        "scribble-doodle",
        "doodle-illustration",
        prompt="mndl_doodle smiling teapot doodle",
    )
    positive = plan_idem["workflows"][0]["2"]["inputs"]["text"]
    assert positive.startswith("mndl_doodle smiling teapot doodle")
    assert positive.count("mndl_doodle") == 1

    monkeypatch.setitem(
        visual_hybrid.PRESETS,
        "doodle-illustration",
        {
            **visual_hybrid.PRESETS["doodle-illustration"],
            "checkpoint": "sd_xl_base_1.0.safetensors",
        },
    )
    plan_base = visual_hybrid.build_plan(
        "scribble-doodle", "doodle-illustration", prompt="teapot"
    )
    node = plan_base["workflows"][0]["90"]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["strength_model"] == 1.10
    assert plan_base["lora_strength"] == 1.10


def test_scribble_doodle_fast_8step_chains_hyper_lora():
    plan = visual_hybrid.build_plan(
        "scribble-doodle",
        "doodle-illustration",
        prompt="coffee cup",
        fast_8step=True,
        vectorize_svg=True,
    )
    _assert_link_integrity(plan)
    wf = plan["workflows"][0]
    assert wf["90"]["class_type"] == "LoraLoaderModelOnly"
    assert wf["90"]["inputs"]["lora_name"] == "mndl_doodle_sdxl_v1.safetensors"
    assert wf["90"]["inputs"]["strength_model"] == 1.15
    assert wf["90"]["inputs"]["model"] == ["1", 0]
    assert wf["91"]["class_type"] == "LoraLoader"
    assert wf["91"]["inputs"]["lora_name"] == "Hyper-SDXL-8steps-CFG-lora.safetensors"
    assert wf["91"]["inputs"]["model"] == ["90", 0]
    assert wf["9"]["inputs"]["model"] == ["91", 0]
    assert wf["9"]["inputs"]["steps"] == 8
    assert wf["9"]["inputs"]["cfg"] <= 2.0
    assert plan["postprocess"]["vectorize_svg"] is True


def test_doodle_pure_white_cleanup_skips_grain_and_vectorizes_svg(
    tmp_path, assets_dir, monkeypatch
):
    monkeypatch.setattr(
        visual_hybrid.shutil,
        "which",
        lambda name: "/usr/bin/potrace" if name == "potrace" else None,
    )
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="scribble-doodle",
        preset="doodle-illustration",
        input_path=_make_png(tmp_path / "rough_sketch.png"),
        output_path=tmp_path / "doodle_out.png",
        prompt="botanical leaf doodle",
        target_width=640,
        vectorize_svg=True,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["mode"] == "scribble-doodle"
    assert manifest["preset"] == "doodle-illustration"
    assert manifest["control_type"] == "scribble"
    assert manifest["lora_name"] == "mndl_doodle_sdxl_v1.safetensors"
    assert manifest["lora_strength"] == 1.15
    assert manifest["grain"] == 0.0
    assert manifest["grading"]["monoline_clean"] is True
    assert manifest["grading"]["photo_grading"] is False
    assert manifest["grading"]["paper_grain"] is False
    assert manifest["grading"]["background"] == "#FFFFFF"
    assert not any("photocraft-cli" in j for j in rec.joined)
    assert not any("image_postprocess.py" in j for j in rec.joined)
    output = Image.open(result["path"]).convert("RGB")
    width, height = output.size
    for corner in (
        (0, 0),
        (width - 1, 0),
        (0, height - 1),
        (width - 1, height - 1),
    ):
        assert output.getpixel(corner) == (255, 255, 255)
    post = manifest["postprocess"]
    assert post["vectorize_svg"] is True
    assert post["backend"] == "potrace"
    assert post["generated"] is True
    assert Path(post["svg"]).is_file()
    assert rec.stop_calls()


def test_grade_asset_doodle_preset_cleans_white_without_photo_grading(
    tmp_path, assets_dir
):
    rec = Recorder(gpu_lines="[]")
    raw = _make_monoline_png(tmp_path / "raw_doodle.png")
    out = tmp_path / "clean_doodle.png"
    result = visual_hybrid.grade_asset(
        raw,
        out,
        "doodle-illustration",
        mode="guided-generate",
        target_width=640,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    assert not any("photocraft-cli" in j for j in rec.joined)
    assert not any("image_postprocess.py" in j for j in rec.joined)
    assert result["grading"]["monoline_clean"] is True
    assert result["grading"]["background"] == "#FFFFFF"
    assert result["stats"]["background"] == [255, 255, 255]


@pytest.mark.parametrize("mode", ["guided-generate", "refine-tile"])
def test_object3d_minimal_preset_wires_lora_trigger_and_negative(mode):
    plan = visual_hybrid.build_plan(
        mode,
        "object3d-minimal",
        prompt="matte ceramic geometric arch",
    )
    _assert_link_integrity(plan)
    wf = plan["workflows"][0]
    loaders = _lora_loader_nodes(wf)
    assert len(loaders) == 1
    node_id, node = loaders[0]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "mndl_object3d_sdxl_v1.safetensors"
    assert node["inputs"]["strength_model"] == 0.95
    assert node["inputs"]["model"] == ["1", 0]
    assert wf["9"]["inputs"]["model"] == [node_id, 0]
    positive = wf["2"]["inputs"]["text"]
    assert positive.startswith("mndl_object3d, ")
    assert positive.count("mndl_object3d") == 1
    negative = wf["3"]["inputs"]["text"]
    for token in OBJECT3D_REQUIRED_NEGATIVE_TOKENS:
        assert token in negative
    assert plan["lora_name"] == "mndl_object3d_sdxl_v1.safetensors"
    assert plan["lora_strength"] == 0.95

    idem = visual_hybrid.build_plan(
        mode,
        "object3d-minimal",
        prompt="mndl_object3d matte ceramic arch",
    )
    idem_pos = idem["workflows"][0]["2"]["inputs"]["text"]
    assert idem_pos.startswith("mndl_object3d matte ceramic arch")
    assert idem_pos.count("mndl_object3d") == 1


@pytest.mark.parametrize("mode", ["guided-generate", "refine-tile"])
def test_podium_unmanned_preset_wires_lora_trigger_and_negative(mode):
    plan = visual_hybrid.build_plan(
        mode,
        "podium-unmanned",
        prompt="travertine stone plinth in warm sunlight",
    )
    _assert_link_integrity(plan)
    wf = plan["workflows"][0]
    loaders = _lora_loader_nodes(wf)
    assert len(loaders) == 1
    node_id, node = loaders[0]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "mndl_podium_sdxl_v1.safetensors"
    assert node["inputs"]["strength_model"] == 0.95
    assert node["inputs"]["model"] == ["1", 0]
    assert wf["9"]["inputs"]["model"] == [node_id, 0]
    positive = wf["2"]["inputs"]["text"]
    assert positive.startswith("mndl_podium, ")
    assert positive.count("mndl_podium") == 1
    negative = wf["3"]["inputs"]["text"]
    for token in PODIUM_REQUIRED_NEGATIVE_TOKENS:
        assert token in negative
    assert plan["lora_name"] == "mndl_podium_sdxl_v1.safetensors"
    assert plan["lora_strength"] == 0.95

    idem = visual_hybrid.build_plan(
        mode,
        "podium-unmanned",
        prompt="mndl_podium empty oak plinth",
    )
    idem_pos = idem["workflows"][0]["2"]["inputs"]["text"]
    assert idem_pos.startswith("mndl_podium empty oak plinth")
    assert idem_pos.count("mndl_podium") == 1


@pytest.mark.parametrize(
    "preset,expected_lora",
    [
        ("object3d-minimal", "mndl_object3d_sdxl_v1.safetensors"),
        ("podium-unmanned", "mndl_podium_sdxl_v1.safetensors"),
    ],
)
def test_object3d_and_podium_run_use_studio_grading_and_record_manifest(
    tmp_path, assets_dir, preset, expected_lora
):
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="guided-generate",
        preset=preset,
        input_path=_make_png(tmp_path / "guide.png"),
        output_path=tmp_path / f"{preset}.png",
        prompt="minimal architectural studio",
        target_width=640,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["preset"] == preset
    assert manifest["lora_name"] == expected_lora
    assert manifest["lora_strength"] == 0.95
    assert manifest["grading"]["monoline_clean"] is False
    assert manifest["grading"]["photo_grading"] is True
    assert manifest["grading"]["paper_grain"] is True
    assert any("photocraft-cli" in j for j in rec.joined)
    assert any("image_postprocess.py" in j for j in rec.joined)
    assert rec.stop_calls()


@pytest.mark.parametrize(
    "mode,preset,trigger,neg_tokens",
    [
        (
            "scribble-doodle",
            "doodle-illustration",
            "mndl_doodle",
            DOODLE_REQUIRED_NEGATIVE_TOKENS,
        ),
        (
            "guided-generate",
            "object3d-minimal",
            "mndl_object3d",
            OBJECT3D_REQUIRED_NEGATIVE_TOKENS,
        ),
        (
            "guided-generate",
            "podium-unmanned",
            "mndl_podium",
            PODIUM_REQUIRED_NEGATIVE_TOKENS,
        ),
    ],
)
def test_new_lora_presets_support_overrides_and_no_lora(
    mode, preset, trigger, neg_tokens
):
    # --lora-name + --lora-strength 오버라이드
    over = visual_hybrid.build_plan(
        mode,
        preset,
        prompt="minimal study",
        lora_name="custom_override.safetensors",
        lora_strength=0.82,
    )
    node = over["workflows"][0]["90"]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "custom_override.safetensors"
    assert node["inputs"]["strength_model"] == 0.82
    assert over["lora_name"] == "custom_override.safetensors"
    assert over["lora_strength"] == 0.82

    # --lora-strength 단독 오버라이드
    tuned = visual_hybrid.build_plan(
        mode,
        preset,
        prompt="minimal study",
        lora_strength=0.88,
    )
    assert tuned["lora_strength"] == 0.88
    assert tuned["workflows"][0]["90"]["inputs"]["strength_model"] == 0.88

    # --no-lora: LoRA 노드·트리거 제외, 가드레일 유지
    disabled = visual_hybrid.build_plan(
        mode,
        preset,
        prompt="minimal study",
        no_lora=True,
    )
    wf = disabled["workflows"][0]
    assert _lora_loader_nodes(wf) == []
    assert disabled["lora"] is None
    assert disabled["lora_name"] is None
    assert disabled["lora_strength"] is None
    assert disabled["loras"] == []
    assert trigger not in wf["2"]["inputs"]["text"]
    negative = wf["3"]["inputs"]["text"]
    for token in neg_tokens:
        assert token in negative

    with pytest.raises(visual_hybrid.VisualHybridError, match="no-lora"):
        visual_hybrid.build_plan(
            mode, preset, no_lora=True, lora_name="conflict.safetensors"
        )


def test_cli_new_modes_and_presets_plan_flags(capsys):
    from scripts import visual_hybrid as cli

    # scribble-doodle 기본 프리셋 자동 선택 + fast-8step
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "scribble-doodle",
                "--fast-8step",
                "--vectorize-svg",
                "--prompt",
                "tiny cactus",
            ]
        )
        == 0
    )
    doodle_plan = json.loads(capsys.readouterr().out)
    assert doodle_plan["preset"] == "doodle-illustration"
    assert doodle_plan["lora_name"] == "mndl_doodle_sdxl_v1.safetensors"
    assert doodle_plan["lora_strength"] == 1.15
    assert doodle_plan["fast_8step"] is True
    assert doodle_plan["postprocess"]["vectorize_svg"] is True

    # object3d-minimal + --lora-strength 오버라이드
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "object3d-minimal",
                "--lora-strength",
                "0.9",
            ]
        )
        == 0
    )
    obj_plan = json.loads(capsys.readouterr().out)
    assert obj_plan["lora_name"] == "mndl_object3d_sdxl_v1.safetensors"
    assert obj_plan["lora_strength"] == 0.9

    # podium-unmanned + --no-lora
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "podium-unmanned",
                "--no-lora",
                "--prompt",
                "limestone stage",
            ]
        )
        == 0
    )
    podium_plan = json.loads(capsys.readouterr().out)
    assert podium_plan["lora"] is None
    assert podium_plan["lora_name"] is None
    assert "mndl_podium" not in podium_plan["workflows"][0]["2"]["inputs"]["text"]


# ---------------------------------------------------------------------------
# 12. 5th Mindulle LoRA(gouache-editorial · mndl_gouache_sdxl_v1) 회귀
# ---------------------------------------------------------------------------

GOUACHE_REQUIRED_NEGATIVE_TOKENS = (
    "photograph",
    "photorealistic",
    "realistic photo",
    "3d render",
    "glossy plastic",
    "cgi",
    "anime",
    "manga",
    "neon colors",
    "oversaturated",
    "harsh digital airbrush",
    "extra arms",
    "extra hands",
    "extra fingers",
    "deformed hands",
    "mutated limbs",
    "watermark",
    "text",
    "letters",
    "logo",
    "signature",
    "blurry",
    "lowres",
)


def test_gouache_editorial_preset_registered_with_calibrated_defaults():
    assert "gouache-editorial" in visual_hybrid.list_presets()
    assert visual_hybrid.DEFAULT_GOUACHE_LORA == "mndl_gouache_sdxl_v1.safetensors"
    assert visual_hybrid.DEFAULT_GOUACHE_LORA_TRIGGER == "mndl_gouache"
    assert visual_hybrid.DEFAULT_GOUACHE_LORA_STRENGTH == 0.95

    cfg = visual_hybrid.load_preset("gouache-editorial")
    assert cfg["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert 0.0 < cfg["denoise"] < 0.5
    assert 0.0 < cfg["grain"] < 0.1
    assert cfg["lora"]["name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert cfg["lora"]["strength_model"] == 0.95
    assert cfg["lora"]["model_only"] is True
    assert cfg["lora"]["trigger"] == "mndl_gouache"
    for token in GOUACHE_REQUIRED_NEGATIVE_TOKENS:
        assert token in cfg["neg"]


@pytest.mark.parametrize("mode", ["guided-generate", "refine-tile"])
def test_gouache_editorial_wires_model_only_lora_idempotent_trigger_and_negative(mode):
    plan = visual_hybrid.build_plan(
        mode,
        "gouache-editorial",
        prompt="quiet ceramic teacup and figs on warm linen table",
    )
    _assert_link_integrity(plan)
    wf = plan["workflows"][0]
    loaders = _lora_loader_nodes(wf)
    assert len(loaders) == 1
    node_id, node = loaders[0]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert node["inputs"]["strength_model"] == 0.95
    assert node["inputs"]["model"] == ["1", 0]
    assert "clip" not in node["inputs"]
    assert wf["9"]["inputs"]["model"] == [node_id, 0]

    positive = wf["2"]["inputs"]["text"]
    assert positive.startswith("mndl_gouache, ")
    assert positive.count("mndl_gouache") == 1
    for other in ("mndl_monoline", "mndl_doodle", "mndl_object3d", "mndl_podium"):
        assert other not in positive

    negative = wf["3"]["inputs"]["text"]
    for token in GOUACHE_REQUIRED_NEGATIVE_TOKENS:
        assert token in negative

    assert plan["lora_name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert plan["lora_strength"] == 0.95

    # 트리거 멱등성: 이미 포함돼 있으면 중복 주입하지 않는다.
    idem = visual_hybrid.build_plan(
        mode,
        "gouache-editorial",
        prompt="mndl_gouache quiet ceramic teacup and figs",
    )
    idem_pos = idem["workflows"][0]["2"]["inputs"]["text"]
    assert idem_pos.startswith("mndl_gouache quiet ceramic teacup and figs")
    assert idem_pos.count("mndl_gouache") == 1


@pytest.mark.parametrize(
    "width,height",
    [
        (1024, 1024),
        (1152, 896),  # 4:3 riso landscape
        (1248, 832),  # 3:2 editorial landscape
    ],
)
def test_gouache_editorial_supports_square_and_landscape_bucket_dimensions(
    width, height
):
    plan = visual_hybrid.build_plan(
        "guided-generate",
        "gouache-editorial",
        prompt="calm harbor village at dusk, risograph gouache landscape",
        width=width,
        height=height,
    )
    _assert_link_integrity(plan)
    assert plan["work_size"] == [width, height]
    wf = plan["workflows"][0]
    assert wf["8"]["class_type"] == "EmptyLatentImage"
    assert wf["8"]["inputs"]["width"] == width
    assert wf["8"]["inputs"]["height"] == height
    assert plan["lora_name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert plan["lora_strength"] == 0.95


def test_explicit_dimensions_fail_closed_in_plan_and_run_before_gpu(tmp_path):
    with pytest.raises(visual_hybrid.VisualHybridError, match="함께"):
        visual_hybrid.build_plan(
            "guided-generate", "gouache-editorial", width=1152
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="함께"):
        visual_hybrid.build_plan(
            "guided-generate", "gouache-editorial", height=896
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="32 배수"):
        visual_hybrid.build_plan(
            "guided-generate", "gouache-editorial", width=1150, height=896
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="범위"):
        visual_hybrid.build_plan(
            "guided-generate", "gouache-editorial", width=1536, height=1024
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="정수"):
        visual_hybrid.build_plan(
            "guided-generate", "gouache-editorial", width=True, height=1024
        )

    rec = Recorder(gpu_lines="[]")
    with pytest.raises(visual_hybrid.VisualHybridError, match="32 배수"):
        visual_hybrid.run(
            mode="guided-generate",
            preset="gouache-editorial",
            input_path=_make_png(tmp_path / "guide.png"),
            output_path=tmp_path / "out.png",
            width=1150,
            height=896,
            runner=rec,
            paths=visual_hybrid.VisualPaths(assets_dir=tmp_path),
        )
    # GPU 가드·ComfyUI 기동 전에 차단되어야 한다.
    assert rec.calls == []


def test_gouache_editorial_fast_8step_chains_hyper_lora_and_keeps_other_guards():
    plan = visual_hybrid.build_plan(
        "guided-generate",
        "gouache-editorial",
        prompt="quiet reader seated by a window, calm static pose",
        width=1152,
        height=896,
        fast_8step=True,
    )
    _assert_link_integrity(plan)
    wf = plan["workflows"][0]
    assert wf["90"]["class_type"] == "LoraLoaderModelOnly"
    assert wf["90"]["inputs"]["lora_name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert wf["90"]["inputs"]["strength_model"] == 0.95
    assert wf["90"]["inputs"]["model"] == ["1", 0]
    assert wf["91"]["class_type"] == "LoraLoader"
    assert wf["91"]["inputs"]["lora_name"] == "Hyper-SDXL-8steps-CFG-lora.safetensors"
    assert wf["91"]["inputs"]["model"] == ["90", 0]
    assert wf["91"]["inputs"]["clip"] == ["1", 1]
    assert wf["9"]["inputs"]["model"] == ["91", 0]
    assert wf["2"]["inputs"]["clip"] == ["91", 1]
    assert wf["9"]["inputs"]["steps"] == 8
    assert wf["9"]["inputs"]["cfg"] <= 2.0
    assert plan["fast_8step"] is True
    assert plan["work_size"] == [1152, 896]

    # refine-tile 또는 기존 비-scribble 프리셋은 여전히 fast-8step을 거부한다.
    with pytest.raises(visual_hybrid.VisualHybridError, match="fast-8step"):
        visual_hybrid.build_plan(
            "refine-tile", "gouache-editorial", fast_8step=True
        )
    with pytest.raises(visual_hybrid.VisualHybridError, match="fast-8step"):
        visual_hybrid.build_plan(
            "guided-generate", "object3d-minimal", fast_8step=True
        )


def test_gouache_editorial_supports_lora_overrides_and_no_lora():
    # --lora-name + --lora-strength 오버라이드
    over = visual_hybrid.build_plan(
        "guided-generate",
        "gouache-editorial",
        prompt="warm botanical still life",
        lora_name="custom_gouache_v2.safetensors",
        lora_strength=0.85,
    )
    node = over["workflows"][0]["90"]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "custom_gouache_v2.safetensors"
    assert node["inputs"]["strength_model"] == 0.85
    assert over["lora_name"] == "custom_gouache_v2.safetensors"
    assert over["lora_strength"] == 0.85

    # --lora-strength 단독 오버라이드
    tuned = visual_hybrid.build_plan(
        "guided-generate",
        "gouache-editorial",
        prompt="warm botanical still life",
        lora_strength=0.90,
    )
    assert tuned["lora_name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert tuned["lora_strength"] == 0.90
    assert tuned["workflows"][0]["90"]["inputs"]["strength_model"] == 0.90

    # --no-lora: LoRA 노드·트리거 제외, 2D 구아슈 가드레일 유지
    disabled = visual_hybrid.build_plan(
        "guided-generate",
        "gouache-editorial",
        prompt="warm botanical still life",
        no_lora=True,
    )
    wf = disabled["workflows"][0]
    assert _lora_loader_nodes(wf) == []
    assert disabled["lora"] is None
    assert disabled["lora_name"] is None
    assert disabled["lora_strength"] is None
    assert disabled["loras"] == []
    assert "mndl_gouache" not in wf["2"]["inputs"]["text"]
    negative = wf["3"]["inputs"]["text"]
    for token in GOUACHE_REQUIRED_NEGATIVE_TOKENS:
        assert token in negative

    with pytest.raises(visual_hybrid.VisualHybridError, match="no-lora"):
        visual_hybrid.build_plan(
            "guided-generate",
            "gouache-editorial",
            no_lora=True,
            lora_name="conflict.safetensors",
        )


def test_gouache_editorial_run_records_manifest_and_work_size(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]")
    result = visual_hybrid.run(
        mode="guided-generate",
        preset="gouache-editorial",
        input_path=_make_png(tmp_path / "guide.png"),
        output_path=tmp_path / "gouache_out.png",
        prompt="sunlit coastal pines and terracotta roofs",
        target_width=640,
        width=1152,
        height=896,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    manifest = result["manifest"]
    assert manifest["preset"] == "gouache-editorial"
    assert manifest["mode"] == "guided-generate"
    assert manifest["lora_name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert manifest["lora_strength"] == 0.95
    assert manifest["work_size"] == [1152, 896]
    assert manifest["grading"]["monoline_clean"] is False
    assert manifest["grading"]["photo_grading"] is True
    assert manifest["grading"]["paper_grain"] is True
    assert any("photocraft-cli" in j for j in rec.joined)
    assert any("image_postprocess.py" in j for j in rec.joined)
    assert rec.stop_calls()
    saved = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert saved["lora_name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert saved["lora_strength"] == 0.95
    assert saved["work_size"] == [1152, 896]


def test_cli_gouache_editorial_plan_dimensions_fast8step_and_overrides(capsys):
    from scripts import visual_hybrid as cli

    assert cli.main(["--list-presets"]) == 0
    listed = capsys.readouterr().out
    assert "gouache-editorial" in listed

    # 4:3 landscape plan
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "gouache-editorial",
                "--width",
                "1152",
                "--height",
                "896",
                "--prompt",
                "quiet harbor town at sunset",
            ]
        )
        == 0
    )
    plan_43 = json.loads(capsys.readouterr().out)
    assert plan_43["preset"] == "gouache-editorial"
    assert plan_43["lora_name"] == "mndl_gouache_sdxl_v1.safetensors"
    assert plan_43["lora_strength"] == 0.95
    assert plan_43["work_size"] == [1152, 896]
    assert plan_43["workflows"][0]["8"]["inputs"]["width"] == 1152
    assert plan_43["workflows"][0]["8"]["inputs"]["height"] == 896
    assert plan_43["workflows"][0]["2"]["inputs"]["text"].startswith("mndl_gouache, ")

    # 3:2 landscape + fast-8step + strength override
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "gouache-editorial",
                "--width",
                "1248",
                "--height",
                "832",
                "--fast-8step",
                "--lora-strength",
                "0.9",
            ]
        )
        == 0
    )
    plan_32 = json.loads(capsys.readouterr().out)
    assert plan_32["work_size"] == [1248, 832]
    assert plan_32["lora_strength"] == 0.9
    assert plan_32["fast_8step"] is True
    assert plan_32["workflows"][0]["91"]["inputs"]["lora_name"] == (
        "Hyper-SDXL-8steps-CFG-lora.safetensors"
    )

    # --no-lora on gouache-editorial
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "gouache-editorial",
                "--no-lora",
                "--prompt",
                "botanical still life",
            ]
        )
        == 0
    )
    no_lora_plan = json.loads(capsys.readouterr().out)
    assert no_lora_plan["lora"] is None
    assert no_lora_plan["lora_name"] is None
    assert "mndl_gouache" not in no_lora_plan["workflows"][0]["2"]["inputs"]["text"]

    # --width 단독 지정은 계획 실패(exit 1)
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "gouache-editorial",
                "--width",
                "1152",
            ]
        )
        == 1
    )
    capsys.readouterr()


# ---------------------------------------------------------------------------
# 13. 6th~8th Mindulle LoRA(watercolor-botanical · storybook-scenes · clean3d-icon)
# ---------------------------------------------------------------------------

WATERCOLOR_REQUIRED_NEGATIVE_TOKENS = (
    "no text",
    "no logo",
    "photograph",
    "photorealistic",
    "3d render",
    "paper texture",
    "textured background",
    "beige background",
    "busy background",
    "vignette",
    "watermark",
    "text",
    "logo",
)

SCENES_REQUIRED_NEGATIVE_TOKENS = (
    "no text",
    "no logo",
    "photograph",
    "photorealistic",
    "3d render",
    "anime",
    "manga",
    "neon colors",
    "cold fluorescent lighting",
    "extra arms",
    "deformed hands",
    "watermark",
    "text",
    "logo",
)

CLEAN3D_REQUIRED_NEGATIVE_TOKENS = (
    "no text",
    "no digits",
    "no numbers",
    "no logo",
    "garbled text",
    "gibberish text",
    "distorted text",
    "numbers",
    "digits",
    "numerals",
    "letters",
    "label",
    "neon",
    "glossy plastic",
    "busy background",
    "paper texture",
    "watermark",
)

ALL_MINDULLE_TRIGGERS = (
    "mndl_monoline",
    "mndl_doodle",
    "mndl_object3d",
    "mndl_podium",
    "mndl_gouache",
    "mndl_watercolor",
    "mndl_scenes",
    "mndl_clean3d",
)


def _make_pastel_on_pure_white_png(
    path: Path, size=(640, 480), *, rgba: bool = False
) -> Path:
    """순백(#FFFFFF) 플랫 배경 위에 옅은 수채·파스텔 컬러 피사체를 그린 픽스처."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "RGBA" if rgba else "RGB"
    bg = (255, 255, 255, 0) if rgba else (255, 255, 255)
    image = Image.new(mode, size, bg)
    draw = ImageDraw.Draw(image)
    # 옅은 파스텔 하이라이트(명도 > 215 — 모노라인 white_point=215이면 날아갈 색)
    pastel_pink = (242, 224, 230, 255) if rgba else (242, 224, 230)
    pastel_mint = (224, 240, 234, 255) if rgba else (224, 240, 234)
    width, height = size
    cx, cy = width // 2, height // 2
    draw.ellipse([cx - 140, cy - 140, cx + 140, cy + 140], fill=pastel_pink)
    draw.ellipse([cx - 40, cy - 110, cx + 125, cy + 65], fill=pastel_mint)
    # 중앙 피사체 내부에 세밀한 수채 워시 결을 채워 min_bytes/min_colors/min_stddev 통과
    pixels = image.load()
    for dy in range(-95, 95):
        for dx in range(-95, 95):
            if dx * dx + dy * dy <= 90 * 90:
                grain = ((dx * 37 + dy * 91) % 31) - 15
                r = max(40, min(245, 165 + (dx // 2) + grain))
                g = max(40, min(245, 145 + (dy // 2) - (grain // 2)))
                b = max(40, min(245, 175 + ((dx * 3 + dy * 5) % 45)))
                color = (r, g, b, 255) if rgba else (r, g, b)
                pixels[cx + dx, cy + dy] = color
    # 파스텔 하이라이트 보존 검증용 패치(명도 ~230 > MONOLINE_WHITE_POINT=215)
    draw.rectangle([cx - 125, cy - 15, cx - 95, cy + 15], fill=pastel_pink)
    image.save(path)
    return path


def test_loras_6_7_8_constants_and_presets_registered():
    assert visual_hybrid.DEFAULT_WATERCOLOR_LORA == "mndl_watercolor_sdxl_v1.safetensors"
    assert visual_hybrid.WATERCOLOR_LORA == "mndl_watercolor_sdxl_v1.safetensors"
    assert visual_hybrid.DEFAULT_WATERCOLOR_LORA_TRIGGER == "mndl_watercolor"
    assert visual_hybrid.DEFAULT_WATERCOLOR_LORA_STRENGTH == 0.95

    assert visual_hybrid.DEFAULT_SCENES_LORA == "mndl_scenes_sdxl_v1.safetensors"
    assert visual_hybrid.SCENES_LORA == "mndl_scenes_sdxl_v1.safetensors"
    assert visual_hybrid.DEFAULT_SCENES_LORA_TRIGGER == "mndl_scenes"
    assert visual_hybrid.DEFAULT_SCENES_LORA_STRENGTH == 0.95

    assert visual_hybrid.DEFAULT_CLEAN3D_LORA == "mndl_clean3d_sdxl_v1.safetensors"
    assert visual_hybrid.CLEAN3D_LORA == "mndl_clean3d_sdxl_v1.safetensors"
    assert visual_hybrid.DEFAULT_CLEAN3D_LORA_TRIGGER == "mndl_clean3d"
    assert visual_hybrid.DEFAULT_CLEAN3D_LORA_STRENGTH == 0.95

    presets = set(visual_hybrid.list_presets())
    assert {"watercolor-botanical", "storybook-scenes", "clean3d-icon"} <= presets
    assert {"watercolor-botanical", "clean3d-icon"} == set(
        visual_hybrid.PURE_WHITE_FLAT_PRESETS
    )

    wc = visual_hybrid.load_preset("watercolor-botanical")
    assert wc["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert wc["grain"] == 0.0
    assert wc["lora"]["name"] == "mndl_watercolor_sdxl_v1.safetensors"
    assert wc["lora"]["strength_model"] == 0.95
    assert wc["lora"]["model_only"] is True
    assert wc["lora"]["trigger"] == "mndl_watercolor"
    assert "#FFFFFF" in wc["pos_suffix"]
    for token in WATERCOLOR_REQUIRED_NEGATIVE_TOKENS:
        assert token in wc["neg"]

    scenes = visual_hybrid.load_preset("storybook-scenes")
    assert scenes["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert 0.0 < scenes["grain"] < 0.1
    assert scenes["lora"]["name"] == "mndl_scenes_sdxl_v1.safetensors"
    assert scenes["lora"]["strength_model"] == 0.95
    assert scenes["lora"]["model_only"] is True
    assert scenes["lora"]["trigger"] == "mndl_scenes"
    for token in SCENES_REQUIRED_NEGATIVE_TOKENS:
        assert token in scenes["neg"]

    c3d = visual_hybrid.load_preset("clean3d-icon")
    assert c3d["checkpoint"] == "zavychromaxl_v80.safetensors"
    assert c3d["grain"] == 0.0
    assert c3d["lora"]["name"] == "mndl_clean3d_sdxl_v1.safetensors"
    assert c3d["lora"]["strength_model"] == 0.95
    assert c3d["lora"]["model_only"] is True
    assert c3d["lora"]["trigger"] == "mndl_clean3d"
    # 깨진 텍스트/숫자 방지 긍정 가드레일(blank surface / without any text or digits)
    assert "blank unmarked surface" in c3d["pos_suffix"]
    assert "without any text or digits" in c3d["pos_suffix"]
    for token in CLEAN3D_REQUIRED_NEGATIVE_TOKENS:
        assert token in c3d["neg"]


@pytest.mark.parametrize(
    "preset,lora_file,trigger,sample_prompt,neg_tokens",
    [
        (
            "watercolor-botanical",
            "mndl_watercolor_sdxl_v1.safetensors",
            "mndl_watercolor",
            "chamomile flower stem and glass bottle",
            WATERCOLOR_REQUIRED_NEGATIVE_TOKENS,
        ),
        (
            "storybook-scenes",
            "mndl_scenes_sdxl_v1.safetensors",
            "mndl_scenes",
            "cozy sunlit bakery corner with wooden shelves",
            SCENES_REQUIRED_NEGATIVE_TOKENS,
        ),
        (
            "clean3d-icon",
            "mndl_clean3d_sdxl_v1.safetensors",
            "mndl_clean3d",
            "soft pastel mint calendar icon",
            CLEAN3D_REQUIRED_NEGATIVE_TOKENS,
        ),
    ],
)
@pytest.mark.parametrize("mode", ["guided-generate", "refine-tile"])
def test_loras_6_7_8_wire_model_only_lora_idempotent_trigger_and_negative(
    mode, preset, lora_file, trigger, sample_prompt, neg_tokens
):
    plan = visual_hybrid.build_plan(mode, preset, prompt=sample_prompt)
    _assert_link_integrity(plan)
    wf = plan["workflows"][0]
    loaders = _lora_loader_nodes(wf)
    assert len(loaders) == 1
    node_id, node = loaders[0]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == lora_file
    assert node["inputs"]["strength_model"] == 0.95
    assert node["inputs"]["model"] == ["1", 0]
    assert "clip" not in node["inputs"]
    assert wf["9"]["inputs"]["model"] == [node_id, 0]

    positive = wf["2"]["inputs"]["text"]
    assert positive.startswith(f"{trigger}, ")
    assert positive.count(trigger) == 1
    for other in ALL_MINDULLE_TRIGGERS:
        if other != trigger:
            assert other not in positive

    negative = wf["3"]["inputs"]["text"]
    for token in neg_tokens:
        assert token in negative

    assert plan["lora_name"] == lora_file
    assert plan["lora_strength"] == 0.95

    # 트리거 멱등성: 사용자 프롬프트에 이미 있으면 중복 주입하지 않는다.
    idem = visual_hybrid.build_plan(mode, preset, prompt=f"{trigger} {sample_prompt}")
    idem_pos = idem["workflows"][0]["2"]["inputs"]["text"]
    assert idem_pos.startswith(f"{trigger} {sample_prompt}")
    assert idem_pos.count(trigger) == 1


@pytest.mark.parametrize(
    "width,height",
    [
        (1024, 1024),  # 1:1
        (1152, 896),  # 4:3 storybook interior
        (1248, 832),  # 3:2 editorial scene
        (1280, 704),  # 16:9 widescreen storybook scene
    ],
)
def test_storybook_scenes_supports_widescreen_and_43_bucket_dimensions(width, height):
    plan = visual_hybrid.build_plan(
        "guided-generate",
        "storybook-scenes",
        prompt="warm sunlit reading room interior with tea kettle",
        width=width,
        height=height,
    )
    _assert_link_integrity(plan)
    assert plan["work_size"] == [width, height]
    wf = plan["workflows"][0]
    assert wf["8"]["class_type"] == "EmptyLatentImage"
    assert wf["8"]["inputs"]["width"] == width
    assert wf["8"]["inputs"]["height"] == height
    assert plan["lora_name"] == "mndl_scenes_sdxl_v1.safetensors"
    assert plan["lora_strength"] == 0.95


@pytest.mark.parametrize(
    "preset,lora_file",
    [
        ("watercolor-botanical", "mndl_watercolor_sdxl_v1.safetensors"),
        ("storybook-scenes", "mndl_scenes_sdxl_v1.safetensors"),
        ("clean3d-icon", "mndl_clean3d_sdxl_v1.safetensors"),
    ],
)
def test_loras_6_7_8_fast_8step_chains_hyper_lora_and_rejects_refine_tile(
    preset, lora_file
):
    plan = visual_hybrid.build_plan(
        "guided-generate",
        preset,
        prompt="botanical study",
        fast_8step=True,
    )
    _assert_link_integrity(plan)
    wf = plan["workflows"][0]
    assert wf["90"]["class_type"] == "LoraLoaderModelOnly"
    assert wf["90"]["inputs"]["lora_name"] == lora_file
    assert wf["90"]["inputs"]["strength_model"] == 0.95
    assert wf["90"]["inputs"]["model"] == ["1", 0]
    assert wf["91"]["class_type"] == "LoraLoader"
    assert wf["91"]["inputs"]["lora_name"] == "Hyper-SDXL-8steps-CFG-lora.safetensors"
    assert wf["91"]["inputs"]["model"] == ["90", 0]
    assert wf["91"]["inputs"]["clip"] == ["1", 1]
    assert wf["9"]["inputs"]["model"] == ["91", 0]
    assert wf["2"]["inputs"]["clip"] == ["91", 1]
    assert wf["9"]["inputs"]["steps"] == 8
    assert wf["9"]["inputs"]["cfg"] <= 2.0
    assert plan["fast_8step"] is True

    with pytest.raises(visual_hybrid.VisualHybridError, match="fast-8step"):
        visual_hybrid.build_plan("refine-tile", preset, fast_8step=True)


@pytest.mark.parametrize(
    "preset,lora_file,trigger,neg_tokens",
    [
        (
            "watercolor-botanical",
            "mndl_watercolor_sdxl_v1.safetensors",
            "mndl_watercolor",
            WATERCOLOR_REQUIRED_NEGATIVE_TOKENS,
        ),
        (
            "storybook-scenes",
            "mndl_scenes_sdxl_v1.safetensors",
            "mndl_scenes",
            SCENES_REQUIRED_NEGATIVE_TOKENS,
        ),
        (
            "clean3d-icon",
            "mndl_clean3d_sdxl_v1.safetensors",
            "mndl_clean3d",
            CLEAN3D_REQUIRED_NEGATIVE_TOKENS,
        ),
    ],
)
def test_loras_6_7_8_support_overrides_and_no_lora(
    preset, lora_file, trigger, neg_tokens
):
    # lora_name + lora_strength 오버라이드
    over = visual_hybrid.build_plan(
        "guided-generate",
        preset,
        prompt="minimal study",
        lora_name="custom_v2.safetensors",
        lora_strength=0.82,
    )
    node = over["workflows"][0]["90"]
    assert node["class_type"] == "LoraLoaderModelOnly"
    assert node["inputs"]["lora_name"] == "custom_v2.safetensors"
    assert node["inputs"]["strength_model"] == 0.82
    assert over["lora_name"] == "custom_v2.safetensors"
    assert over["lora_strength"] == 0.82
    assert over["workflows"][0]["2"]["inputs"]["text"].startswith(f"{trigger}, ")

    # lora_strength 단독 오버라이드
    tuned = visual_hybrid.build_plan(
        "guided-generate",
        preset,
        prompt="minimal study",
        lora_strength=0.88,
    )
    assert tuned["lora_name"] == lora_file
    assert tuned["lora_strength"] == 0.88
    assert tuned["workflows"][0]["90"]["inputs"]["strength_model"] == 0.88

    # 명시 lora dict 오버라이드
    explicit = visual_hybrid.build_plan(
        "guided-generate",
        preset,
        prompt="minimal study",
        lora={"name": "explicit_alt.safetensors", "strength_model": 0.77},
    )
    assert explicit["lora_name"] == "explicit_alt.safetensors"
    assert explicit["lora_strength"] == 0.77
    assert explicit["workflows"][0]["90"]["class_type"] == "LoraLoaderModelOnly"

    # --no-lora: LoRA 노드·트리거 제외, 네거티브 가드레일은 유지
    disabled = visual_hybrid.build_plan(
        "guided-generate",
        preset,
        prompt="minimal study",
        no_lora=True,
    )
    wf = disabled["workflows"][0]
    assert _lora_loader_nodes(wf) == []
    assert disabled["lora"] is None
    assert disabled["lora_name"] is None
    assert disabled["lora_strength"] is None
    assert disabled["loras"] == []
    assert trigger not in wf["2"]["inputs"]["text"]
    negative = wf["3"]["inputs"]["text"]
    for token in neg_tokens:
        assert token in negative

    with pytest.raises(visual_hybrid.VisualHybridError, match="no-lora"):
        visual_hybrid.build_plan(
            "guided-generate",
            preset,
            no_lora=True,
            lora_name="conflict.safetensors",
        )


@pytest.mark.parametrize("preset", ["watercolor-botanical", "clean3d-icon"])
def test_grade_asset_flat_white_presets_skip_photo_grading_and_preserve_pastels(
    tmp_path, assets_dir, preset
):
    rec = Recorder(gpu_lines="[]")
    raw = _make_pastel_on_pure_white_png(tmp_path / f"raw_{preset}.png")
    out = tmp_path / f"out_{preset}.png"
    result = visual_hybrid.grade_asset(
        raw,
        out,
        preset,
        mode="guided-generate",
        target_width=640,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    # 순백 플랫 배경 보존: photocraft-cli·paper_grain을 절대 호출하지 않는다.
    assert not any("photocraft-cli" in j for j in rec.joined)
    assert not any("image_postprocess.py" in j for j in rec.joined)
    assert result["grading"]["monoline_clean"] is False
    assert result["grading"]["flat_white_clean"] is True
    assert result["grading"]["photo_grading"] is False
    assert result["grading"]["paper_grain"] is False
    assert result["grading"]["background"] == "#FFFFFF"
    assert result["grading"]["cleanup"]["cleanup"] == "flat_white_preserve"
    assert result["gate"]["min_edge_stddev"] == 0.0
    assert result["gate"]["min_content"] == (
        visual_hybrid.FLAT_WHITE_GATE_OVERRIDES["min_content"]
    )
    assert result["gate"]["min_colors"] == visual_hybrid.DEFAULT_GATE["min_colors"]

    image = Image.open(out).convert("RGB")
    width, height = image.size
    # 모서리는 순백(#FFFFFF) 유지
    for corner in (
        (0, 0),
        (width - 1, 0),
        (0, height - 1),
        (width - 1, height - 1),
    ):
        assert image.getpixel(corner) == (255, 255, 255)
    # 옅은 파스텔 하이라이트(명도 > 215)가 순백으로 날아가지 않고 정확히 보존된다.
    pastel_sample = image.getpixel((width // 2 - 110, height // 2))
    assert pastel_sample == (242, 224, 230)


def test_grade_asset_flat_white_composites_rgba_onto_pure_white(tmp_path, assets_dir):
    rec = Recorder(gpu_lines="[]")
    raw = _make_pastel_on_pure_white_png(tmp_path / "raw_rgba.png", rgba=True)
    out = tmp_path / "out_rgba.png"
    result = visual_hybrid.grade_asset(
        raw,
        out,
        "watercolor-botanical",
        mode="guided-generate",
        target_width=320,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
    )
    image = Image.open(out).convert("RGB")
    assert image.size == (320, 240)
    assert image.getpixel((0, 0)) == (255, 255, 255)
    assert result["grading"]["cleanup"]["resized"] is True


@pytest.mark.parametrize(
    "preset,expected_lora,expect_flat_white",
    [
        ("watercolor-botanical", "mndl_watercolor_sdxl_v1.safetensors", True),
        ("storybook-scenes", "mndl_scenes_sdxl_v1.safetensors", False),
        ("clean3d-icon", "mndl_clean3d_sdxl_v1.safetensors", True),
    ],
)
def test_loras_6_7_8_run_records_manifest_and_postprocessing_mode(
    tmp_path, assets_dir, preset, expected_lora, expect_flat_white
):
    rec = Recorder(gpu_lines="[]")
    kwargs = {}
    if preset == "storybook-scenes":
        kwargs = {"width": 1280, "height": 704}
    result = visual_hybrid.run(
        mode="guided-generate",
        preset=preset,
        input_path=_make_png(tmp_path / "guide.png"),
        output_path=tmp_path / f"{preset}.png",
        prompt="mindulle studio test subject",
        target_width=640,
        runner=rec,
        paths=visual_hybrid.VisualPaths(assets_dir=assets_dir),
        **kwargs,
    )
    manifest = result["manifest"]
    assert manifest["preset"] == preset
    assert manifest["lora_name"] == expected_lora
    assert manifest["lora_strength"] == 0.95
    assert manifest["grading"]["monoline_clean"] is False
    assert manifest["grading"]["flat_white_clean"] is expect_flat_white
    assert manifest["grading"]["photo_grading"] is (not expect_flat_white)
    assert manifest["grading"]["paper_grain"] is (not expect_flat_white)
    if expect_flat_white:
        assert manifest["grain"] == 0.0
        assert manifest["grading"]["background"] == "#FFFFFF"
        assert not any("photocraft-cli" in j for j in rec.joined)
        assert not any("image_postprocess.py" in j for j in rec.joined)
    else:
        assert manifest["grain"] > 0.0
        assert manifest["work_size"] == [1280, 704]
        assert any("photocraft-cli" in j for j in rec.joined)
        assert any("image_postprocess.py" in j for j in rec.joined)
    assert rec.stop_calls()


def test_existing_loras_1_to_5_no_regression():
    expected = [
        (
            "scribble-monoline",
            "monoline-illustration",
            "mndl_monoline_sdxl_v1.safetensors",
            "mndl_monoline",
            1.15,
            0.0,
        ),
        (
            "scribble-doodle",
            "doodle-illustration",
            "mndl_doodle_sdxl_v1.safetensors",
            "mndl_doodle",
            1.15,
            0.0,
        ),
        (
            "guided-generate",
            "object3d-minimal",
            "mndl_object3d_sdxl_v1.safetensors",
            "mndl_object3d",
            0.95,
            0.015,
        ),
        (
            "guided-generate",
            "podium-unmanned",
            "mndl_podium_sdxl_v1.safetensors",
            "mndl_podium",
            0.95,
            0.018,
        ),
        (
            "guided-generate",
            "gouache-editorial",
            "mndl_gouache_sdxl_v1.safetensors",
            "mndl_gouache",
            0.95,
            0.025,
        ),
    ]
    for mode, preset, lora_file, trigger, strength, grain in expected:
        cfg = visual_hybrid.load_preset(preset)
        assert cfg["grain"] == grain
        plan = visual_hybrid.build_plan(mode, preset, prompt="regression check")
        _assert_link_integrity(plan)
        assert plan["lora_name"] == lora_file
        assert plan["lora_strength"] == strength
        pos = plan["workflows"][0]["2"]["inputs"]["text"]
        assert pos.startswith(f"{trigger}, ")
        assert "mndl_watercolor" not in pos
        assert "mndl_scenes" not in pos
        assert "mndl_clean3d" not in pos


def test_cli_loras_6_7_8_plan_flags_and_list_presets(capsys):
    from scripts import visual_hybrid as cli

    assert cli.main(["--list-presets"]) == 0
    listed = capsys.readouterr().out
    for name in ("watercolor-botanical", "storybook-scenes", "clean3d-icon"):
        assert name in listed

    # #6 watercolor-botanical
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "watercolor-botanical",
                "--prompt",
                "delicate lavender sprig",
            ]
        )
        == 0
    )
    wc_plan = json.loads(capsys.readouterr().out)
    assert wc_plan["preset"] == "watercolor-botanical"
    assert wc_plan["lora_name"] == "mndl_watercolor_sdxl_v1.safetensors"
    assert wc_plan["lora_strength"] == 0.95
    assert wc_plan["workflows"][0]["2"]["inputs"]["text"].startswith(
        "mndl_watercolor, "
    )

    # #7 storybook-scenes 16:9 + fast-8step
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "storybook-scenes",
                "--width",
                "1280",
                "--height",
                "704",
                "--fast-8step",
                "--prompt",
                "sunlit tea house interior",
            ]
        )
        == 0
    )
    sc_plan = json.loads(capsys.readouterr().out)
    assert sc_plan["preset"] == "storybook-scenes"
    assert sc_plan["lora_name"] == "mndl_scenes_sdxl_v1.safetensors"
    assert sc_plan["work_size"] == [1280, 704]
    assert sc_plan["fast_8step"] is True
    assert sc_plan["workflows"][0]["91"]["inputs"]["lora_name"] == (
        "Hyper-SDXL-8steps-CFG-lora.safetensors"
    )

    # #8 clean3d-icon + --lora-strength override + --no-lora
    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "clean3d-icon",
                "--lora-strength",
                "0.9",
                "--prompt",
                "pastel lavender alarm clock",
            ]
        )
        == 0
    )
    c3d_plan = json.loads(capsys.readouterr().out)
    assert c3d_plan["preset"] == "clean3d-icon"
    assert c3d_plan["lora_name"] == "mndl_clean3d_sdxl_v1.safetensors"
    assert c3d_plan["lora_strength"] == 0.9
    assert "garbled text" in c3d_plan["workflows"][0]["3"]["inputs"]["text"]

    assert (
        cli.main(
            [
                "--plan",
                "--mode",
                "guided-generate",
                "--preset",
                "clean3d-icon",
                "--no-lora",
                "--prompt",
                "pastel teacup",
            ]
        )
        == 0
    )
    no_lora_plan = json.loads(capsys.readouterr().out)
    assert no_lora_plan["lora"] is None
    assert no_lora_plan["lora_name"] is None
    assert "mndl_clean3d" not in no_lora_plan["workflows"][0]["2"]["inputs"]["text"]
    assert "no digits" in no_lora_plan["workflows"][0]["3"]["inputs"]["text"]
