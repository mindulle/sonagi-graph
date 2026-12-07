"""GRAPH-152: 상업 장르 레시피 4종 + Craft CLI 헤드리스 목업 템플릿 3종.

오프라인 단위 테스트는 CLI를 스텁으로 바꾼다. `smoke`로 표시한 테스트만 호스트의
설치된 `designcraft-cli`·`photocraft-cli`를 실제로 실행하고, 없으면 skip한다.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from graphs.adapters import genres, mockups

ROOT = Path(__file__).resolve().parent


# ------------------------------------------------------------------ 픽스처


def _shot(
    path: Path,
    size=(400, 600),
    background=(40, 90, 140),
    foreground=(230, 230, 230),
    bars=4,
    margin=0,
):
    """입력 캡처·보드를 흉내 내는 합성 PNG.

    그라데이션 + 막대 + 여백으로 색 수·분산·비-blank를 실제 보드에 가깝게 만든다.
    `margin`이 있으면 가장자리를 배경색으로 남긴다(보드 게이트의 clean_border용).
    """
    from PIL import ImageDraw

    image = Image.new("RGB", size, background)
    width, height = size
    draw = ImageDraw.Draw(image)
    # 가장자리는 매트색으로 평평하게 남기고, 안쪽에만 그라데이션을 깐다.
    inner = (margin, margin, width - margin, height - margin)
    for y in range(inner[1], inner[3]):
        ratio = (y - inner[1]) / max(1, inner[3] - inner[1] - 1)
        tint = tuple(
            int(
                background[channel] * (0.72 + 0.28 * ratio)
                + foreground[channel] * 0.08 * ratio
            )
            for channel in range(3)
        )
        draw.line([(inner[0], y), (inner[2], y)], fill=tint)
    left = margin + int(width * 0.04)
    right = width - margin - int(width * 0.04)
    draw.rectangle([left, margin, right, margin + max(2, height // 14)], fill=foreground)
    for row in range(bars):
        top = int(height * (0.2 + row * (0.66 / bars)))
        draw.rectangle(
            [left, top, right, top + int(height * 0.07)],
            fill=tuple(max(0, value - row * 12) for value in foreground),
        )
        draw.rectangle(
            [
                left,
                top + int(height * 0.08),
                right - int((right - left) * 0.25),
                top + int(height * 0.085),
            ],
            fill=tuple(int(value * 0.6) for value in background),
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "PNG")
    return path

@pytest.fixture
def board_png(tmp_path):
    """가장자리가 매트색인 합성 보드 — clean_border까지 통과한다."""
    path = tmp_path / "board.png"
    _shot(
        path,
        size=(1200, 900),
        background=(244, 241, 234),
        foreground=(38, 66, 104),
        margin=40,
    )
    return path


# ---------------------------------------------------------------- 템플릿 스키마


def test_builtin_templates_exist_and_validate():
    assert mockups.list_templates() == [
        "mobile_board",
        "package_board",
        "web_thumb_1200x900",
    ]
    for name in mockups.list_templates():
        template = mockups.load_template(name)
        assert template.id == name
        assert template.width % 2 == 0 and template.height % 2 == 0
        assert (
            template.sections_missing if hasattr(template, "sections_missing") else True
        )
        # 게이트 크기는 캔버스에서 파생된다
        assert template.gate["width"] == template.width
        assert template.gate["height"] == template.height
        # 모든 텍스트 스타일 색이 스와치로 정의돼 있다
        for style in template.text_styles.values():
            assert style["fill"] in template.swatches


def test_expected_canvases():
    expected = {
        "web_thumb_1200x900": (1200, 900),
        "mobile_board": (1600, 1000),
        "package_board": (1600, 1200),
    }
    for name, size in expected.items():
        template = mockups.load_template(name)
        assert (template.width, template.height) == size


def test_load_missing_template_raises():
    with pytest.raises(mockups.MockupError):
        mockups.load_template("no-such-template")


def test_template_with_unknown_swatch_fails(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "web_thumb_1200x900.json").read_text())
    data["text_styles"]["title"]["fill"] = "undefined-swatch"
    (tmp_path / "web_thumb_1200x900.json").write_text(
        json.dumps(data), encoding="utf-8"
    )
    with pytest.raises(mockups.MockupError, match="스와치"):
        mockups.load_template("web_thumb_1200x900", tmp_path)


def test_template_id_must_match_filename(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "mobile_board.json").read_text())
    data["id"] = "something-else"
    (tmp_path / "mobile_board.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mockups.MockupError, match="파일 이름"):
        mockups.load_template("mobile_board", tmp_path)


# -------------------------------------------------------------- 스크립트 조립


def test_build_script_uses_swatch_names_and_content_flag(tmp_path):
    template = mockups.load_template("web_thumb_1200x900")
    desktop = _shot(tmp_path / "desktop.png", size=(1200, 800))
    mobile = _shot(tmp_path / "mobile.png", size=(390, 844))
    script, meta = mockups.build_script(
        template, inputs={"desktop": str(desktop), "mobile": str(mobile)}
    )

    assert "swatch.create" in script
    assert "style.paragraph.create" in script
    # 원시 hex를 fill/stroke에 직접 쓰지 않는다
    assert '"swatch":"#' not in script
    # 텍스트 스타일 앞에 selection.set {content:true}가 있어야 한다
    assert '"content": true' in script or '"content":true' in script
    assert "style.paragraph.apply" in script
    assert script.strip().endswith("document.inspect {}")
    assert meta["steps"] > 10


def test_build_script_rejects_missing_input(tmp_path):
    template = mockups.load_template("mobile_board")
    with pytest.raises(mockups.MockupError, match="입력 이미지"):
        mockups.build_script(template, inputs={"shot1": str(tmp_path / "nope.png")})


def test_optional_image_can_be_omitted(tmp_path):
    """`optional` 이미지(웹 썸네일의 모바일 뷰포트)는 없으면 그 프레임만 건너뛴다."""
    template = mockups.load_template("web_thumb_1200x900")
    desktop = _shot(tmp_path / "desktop.png", size=(1200, 800))
    script, _ = mockups.build_script(template, inputs={"desktop": str(desktop)})
    assert "mobile" not in script
    assert script.count("file.place") == 1


def test_row_requires_two_inputs(tmp_path):
    template = mockups.load_template("mobile_board")
    shot = _shot(tmp_path / "one.png", size=(390, 844))
    with pytest.raises(mockups.MockupError, match="2장 이상"):
        mockups.build_script(template, inputs={"shot1": str(shot)})


def test_resolve_text_falls_back_to_defaults():
    assert mockups._resolve_text("$title", {}, {"title": "기본"}) == "기본"
    assert (
        mockups._resolve_text("$title", {"title": "넘김"}, {"title": "기본"}) == "넘김"
    )
    assert mockups._as_text(["a", "b"]) == "a\nb"
    with pytest.raises(mockups.MockupError):
        mockups._resolve_text("$missing", {}, {})


def test_place_pins_step_index_not_last(tmp_path):
    """`file.place`는 `$last`가 아니라 `$N.id`를 써야 한다(중간 단계가 changed를 돌려준다)."""
    template = mockups.load_template("web_thumb_1200x900")
    desktop = _shot(tmp_path / "desktop.png", size=(1200, 800))
    mobile = _shot(tmp_path / "mobile.png", size=(390, 844))
    script, _ = mockups.build_script(
        template, inputs={"desktop": str(desktop), "mobile": str(mobile)}
    )
    place_lines = [
        line for line in script.splitlines() if line.startswith("file.place")
    ]
    assert place_lines
    for line in place_lines:
        payload = json.loads(line.split(" ", 1)[1])
        assert payload["frame"].startswith("$")
        assert payload["frame"].endswith(".id")
        assert payload["frame"] != "$last.id"


# --------------------------------------------------------------- 게이트 검증


def test_gate_passes_on_rendered_board(board_png):
    gate = mockups.load_template("web_thumb_1200x900").gate
    result = mockups.verify_png(board_png, gate)
    assert result["ok"], result["checks"]
    assert result["stats"]["width"] == 1200
    assert result["stats"]["height"] == 900


def test_gate_fails_on_wrong_dimensions(tmp_path):
    path = tmp_path / "small.png"
    _shot(path, size=(300, 300))
    gate = mockups.load_template("web_thumb_1200x900").gate
    result = mockups.verify_png(path, gate)
    assert not result["ok"]
    failed = {item["name"] for item in result["checks"] if not item["ok"]}
    assert "dimensions" in failed


def test_gate_fails_on_blank_canvas(tmp_path):
    path = tmp_path / "blank.png"
    Image.new("RGB", (1200, 900), (250, 250, 250)).save(path, "PNG")
    gate = mockups.load_template("web_thumb_1200x900").gate
    result = mockups.verify_png(path, gate)
    assert not result["ok"]
    failed = {item["name"] for item in result["checks"] if not item["ok"]}
    assert "stddev" in failed or "content_ratio" in failed


def test_gate_fails_on_empty_file(tmp_path):
    path = tmp_path / "empty.png"
    path.write_bytes(b"")
    gate = mockups.load_template("web_thumb_1200x900").gate
    result = mockups.verify_png(path, gate)
    assert not result["ok"]
    assert result["checks"][0]["name"] in ("bytes", "decodable")


def test_gate_or_raise_carries_detail(tmp_path):
    path = tmp_path / "small.png"
    _shot(path, size=(100, 100))
    gate = mockups.load_template("web_thumb_1200x900").gate
    with pytest.raises(mockups.MockupGateError) as excinfo:
        mockups.gate_or_raise(path, gate)
    assert excinfo.value.result["checks"]


def test_pixel_stats_reports_background_and_border(board_png):
    stats = mockups.pixel_stats(board_png)
    assert stats["background"] == [244, 241, 234]
    assert stats["border_ratio"] <= 0.5


# ------------------------------------------------------------ 렌더 오케스트레이션


def test_package_smoke_with_stub_cli(tmp_path, monkeypatch):
    """CLI를 스텁으로 바꿔 렌더→게이트→포장 흐름을 결정론으로 확인한다."""
    inputs = {
        f"shot{index}": str(_shot(tmp_path / f"shot{index}.png", size=(390, 844)))
        for index in (1, 2, 3)
    }

    # render_board가 문서·PNG를 만들도록 디자인크래프트 러너만 패치한다.
    def fake_render(
        template_obj,
        *,
        texts=None,
        inputs=None,
        out_dir,
        designcraft=None,
        runner=None,
        log=None,
    ):
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        png = out / f"{template_obj.id}.png"
        _shot(
            png,
            size=(template_obj.width, template_obj.height),
            background=(246, 239, 230),
            foreground=(30, 40, 70),
            margin=60,
        )
        return {
            "png": png,
            "doc": out / f"{template_obj.id}.designcraft",
            "script": out / "s.dc",
            "sizes": {},
            "attempts": [],
            "steps": 1,
        }

    def fake_cli(argv, **kwargs):
        """photocraft-cli WebP 등 후처리를 흉내 낸다(파일을 실제로 만든다)."""
        target = Path(argv[3]) if len(argv) > 3 else None
        if "convert" in argv and target is not None and target.suffix == ".webp":
            Image.open(argv[2]).save(target, "WEBP")
        return SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(mockups, "render_board", fake_render)
    manifest = mockups.package(
        "mobile_board",
        inputs=inputs,
        out_dir=tmp_path / "out",
        runner=fake_cli,
    )
    assert manifest["gate"]["ok"]
    assert Path(manifest["paths"]["png"]).is_file()
    assert Path(manifest["manifest"]).is_file()
    # 반환값이 JSON 직렬화 가능해야 한다(--json 출력)
    json.dumps(manifest)
    written = json.loads(Path(manifest["manifest"]).read_text(encoding="utf-8"))
    assert written["template"] == "mobile_board"


def test_render_board_raises_when_cli_skips(tmp_path, monkeypatch):
    template = mockups.load_template("web_thumb_1200x900")
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1200, 800))),
        "mobile": str(_shot(tmp_path / "m.png", size=(390, 844))),
    }

    def broken_runner(argv, **kwargs):
        return SimpleNamespace(
            stdout=json.dumps({"completed": 0, "error": "boom", "results": []}),
            returncode=1,
        )

    with pytest.raises(mockups.MockupError, match="boom"):
        mockups.render_board(
            template, inputs=inputs, out_dir=tmp_path / "out", runner=broken_runner
        )


def test_render_board_reports_overset_at_floor(tmp_path):
    """오버셋이 최소 크기에서도 안 풀리면 잘린 텍스트를 만들지 않고 멈춘다."""
    template = mockups.load_template("web_thumb_1200x900")
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1200, 800))),
        "mobile": str(_shot(tmp_path / "m.png", size=(390, 844))),
    }
    _, meta = mockups.build_script(template, inputs=inputs)
    title = next(item for item in meta["text_elements"] if item["name"] == "title")
    title_frame_id = 9001

    results = [{} for _ in range(meta["steps"] - 1)]
    results[title["frame_step"]] = {"id": title_frame_id}
    inspect = {
        "spreads": [{"items": [{"id": title_frame_id, "kind": "<text frame>"}]}],
        "stories": [{"frames": [title_frame_id], "overset": True}],
    }
    stdout = json.dumps({"completed": meta["steps"], "results": results + [inspect]})

    def runner(argv, **kwargs):
        return SimpleNamespace(stdout=stdout, returncode=0)

    with pytest.raises(mockups.MockupError, match="오버셋"):
        mockups.render_board(template, inputs=inputs, out_dir=tmp_path / "out", runner=runner)


# ------------------------------------------------------------------ 장르 레시피


def test_genre_registry_and_recipes_validate():
    assert genres.list_recipes() == [
        "b2b-saas",
        "d2c-commerce",
        "package-print",
        "studio-creative",
    ]
    for name in genres.list_recipes():
        recipe = genres.load_recipe(name)
        assert recipe.id == name
        assert recipe.asset_type in ("landing", "print")
        assert len(recipe.sections) >= 4
        assert recipe.required_proofs
        assert recipe.anti_patterns
        assert recipe.design_contract
        assert recipe.mockup_template in mockups.list_templates()


def test_genre_required_topics_covered():
    """#152가 요구한 4장르의 핵심 요소가 레시피에 실제로 있는지 고정한다."""
    required = {
        "b2b-saas": ["ui-showcase", "concept-diagram", "before-after", "metrics"],
        "d2c-commerce": ["lookbook", "ingredients", "proof-reviews", "detail"],
        "package-print": ["dieline", "bleed", "front", "back", "print-gate"],
        "studio-creative": ["selected-work", "dark-light-tension", "interaction-proof"],
    }
    for name, section_ids in required.items():
        recipe = genres.load_recipe(name)
        present = {section["id"] for section in recipe.sections}
        assert set(section_ids) <= present, (name, sorted(set(section_ids) - present))


def test_genre_mockup_mapping():
    assert genres.mockup_args("b2b-saas")["template"] == "web_thumb_1200x900"
    assert genres.mockup_args("d2c-commerce")["template"] == "mobile_board"
    assert genres.mockup_args("package-print")["template"] == "package_board"
    assert genres.mockup_args("studio-creative")["template"] == "web_thumb_1200x900"


def test_missing_genre_raises():
    with pytest.raises(genres.GenreError):
        genres.load_recipe("no-such-genre")


def test_genre_with_duplicate_sections_fails(tmp_path):
    (tmp_path / "registry.json").write_text(
        json.dumps(
            {"version": 1, "recipes": [{"id": "b2b-saas", "file": "b2b-saas.json"}]}
        )
    )
    data = json.loads((genres.CONFIG_DIR / "b2b-saas.json").read_text())
    data["sections"][1]["id"] = data["sections"][0]["id"]
    (tmp_path / "b2b-saas.json").write_text(json.dumps(data))
    with pytest.raises(genres.GenreError, match="중복"):
        genres.load_recipe("b2b-saas", tmp_path)


def test_genre_with_missing_proofs_fails(tmp_path):
    (tmp_path / "registry.json").write_text(
        json.dumps(
            {"version": 1, "recipes": [{"id": "b2b-saas", "file": "b2b-saas.json"}]}
        )
    )
    data = json.loads((genres.CONFIG_DIR / "b2b-saas.json").read_text())
    data["required_proofs"] = []
    (tmp_path / "b2b-saas.json").write_text(json.dumps(data))
    with pytest.raises(genres.GenreError, match="required_proofs"):
        genres.load_recipe("b2b-saas", tmp_path)


def test_check_brief_flags_vague_adjectives():
    result = genres.check_brief("b2b-saas", "예쁘고 화려하게 다채롭게 만들어줘")
    assert result["warnings"]
    assert result["genre"] == "b2b-saas"


def test_check_brief_matches_evidence():
    recipe = genres.load_recipe("b2b-saas")
    result = genres.check_brief(
        "b2b-saas", "제품 UI 캡처와 지표 숫자, 고객 로고 권한까지 확보했다"
    )
    assert result["matched_proofs"]
    assert len(result["matched_proofs"]) + len(result["missing_proofs"]) == len(
        recipe.required_proofs
    )


# ------------------------------------------------------- 실장비 스모크 (선택)


HAS_CRAFT = bool(shutil.which("designcraft-cli") and shutil.which("photocraft-cli"))
smoke = pytest.mark.skipif(
    not HAS_CRAFT,
    reason="designcraft-cli·photocraft-cli가 없어 실장비 스모크를 건너뛴다",
)


def _sample_inputs(template_id: str, directory: Path):
    spec = {
        "web_thumb_1200x900": {
            "desktop": ((1200, 900), (246, 248, 250), (38, 66, 104)),
            "mobile": ((390, 844), (250, 247, 242), (176, 84, 36)),
        },
        "mobile_board": {
            "shot1": ((390, 844), (250, 247, 242), (176, 84, 36)),
            "shot2": ((390, 844), (38, 66, 104), (240, 240, 240)),
            "shot3": ((390, 844), (246, 239, 230), (120, 60, 30)),
        },
        "package_board": {
            "flat": ((1200, 800), (240, 235, 228), (40, 40, 40)),
            "detail1": ((800, 600), (176, 84, 36), (250, 250, 250)),
            "detail2": ((800, 600), (38, 66, 104), (250, 250, 250)),
        },
    }[template_id]
    paths = {}
    for name, (size, background, foreground) in spec.items():
        path = directory / f"{template_id}-{name}.png"
        _shot(path, size=size, background=background, foreground=foreground)
        paths[name] = str(path)
    return paths


@smoke
@pytest.mark.parametrize(
    "template_id,size",
    [
        ("web_thumb_1200x900", (1200, 900)),
        ("mobile_board", (1600, 1000)),
        ("package_board", (1600, 1200)),
    ],
)
def test_smoke_templates_render_exact_png(tmp_path, template_id, size):
    inputs = _sample_inputs(template_id, tmp_path)
    manifest = mockups.package(template_id, inputs=inputs, out_dir=tmp_path / "out")
    png = Path(manifest["paths"]["png"])
    assert png.is_file()
    with Image.open(png) as image:
        assert image.size == size
    assert manifest["gate"]["ok"], manifest["gate"]["checks"]
    assert manifest["gate"]["stats"]["stddev"] > 0
    assert png.stat().st_size >= mockups.load_template(template_id).gate["min_bytes"]
    # 큰 바이너리는 저장소에 커밋하지 않는다 — tmp_path에만 만든다
    assert tmp_path in png.parents


@smoke
def test_smoke_cli_lists_templates(tmp_path):
    script = ROOT / "scripts" / "mockup_pack.py"
    result = subprocess.run(
        [shutil.which("python3") or "python3", str(script), "--list"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "web_thumb_1200x900" in result.stdout
