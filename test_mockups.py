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
    draw.rectangle(
        [left, margin, right, margin + max(2, height // 14)], fill=foreground
    )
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
        "loud_cover_1200x1200",
        "mobile_board",
        "package_board",
        "storyboard_1920",
        "studio_banner_1920x240",
        "web_thumb_1200x900",
    ]
    for name in mockups.list_templates():
        template = mockups.load_template(name)
        assert template.id == name
        assert template.engine in mockups.ENGINES
        assert template.width % 2 == 0
        if template.is_dynamic_height:
            assert template.min_height % 2 == 0
            assert template.max_height % 2 == 0
            assert template.gate["height"] == "auto"
        else:
            assert template.height % 2 == 0
            # 게이트 크기는 캔버스에서 파생된다
            assert template.gate["height"] == template.height
        assert template.gate["width"] == template.width
        # 모든 텍스트 스타일 색이 스와치로 정의돼 있다
        for style in template.text_styles.values():
            assert style["fill"] in template.swatches


def test_template_engines_and_bleed_modes():
    engines = {
        "web_thumb_1200x900": "designcraft",
        "mobile_board": "designcraft",
        "package_board": "designcraft",
        "loud_cover_1200x1200": "html",
        "studio_banner_1920x240": "html",
        "storyboard_1920": "html_bundle",
    }
    for name, engine in engines.items():
        template = mockups.load_template(name)
        assert template.engine == engine
        # 신규 3종은 full_bleed, 고정 보드 3종은 framed
        expected_bleed = "framed" if engine == "designcraft" else "full_bleed"
        assert template.gate["bleed_mode"] == expected_bleed

    # full_bleed는 외곽 매트 대신 가장자리 밴드 분산을 요구한다
    cover = mockups.load_template("loud_cover_1200x1200")
    assert cover.gate["min_edge_stddev"] > 0
    assert cover.gate["max_content"] == pytest.approx(0.995)


def test_studio_banner_safe_left_zone():
    template = mockups.load_template("studio_banner_1920x240")
    assert template.safe_left_px == 470
    # 게이트에도 안전 구역이 전파된다
    assert template.gate["safe_left_px"] == 470


def test_storyboard_boards_spec():
    template = mockups.load_template("storyboard_1920")
    ids = [b["id"] for b in template.boards]
    assert ids == ["thumb", "cover", "strategy", "desktop_full", "multiview", "closing"]
    by_id = {b["id"]: b for b in template.boards}
    assert by_id["thumb"]["width"] == 1200 and by_id["thumb"]["height"] == 1200
    # 동적 높이 보드는 height="auto" + min/max/padding을 갖는다
    for dynamic_id in ("desktop_full", "multiview"):
        board = by_id[dynamic_id]
        assert board["height"] == "auto"
        assert board["min_height"] % 2 == 0
        assert board["max_height"] > board["min_height"]
        assert board["padding_bottom"] > 0
    # 파일명 규칙
    assert by_id["cover"]["filename"] == "01-cover-1920x1360"
    assert by_id["desktop_full"]["filename_prefix"] == "03-desktop-full-1920x"
    assert by_id["multiview"]["filename_prefix"] == "04-multiview-mobile-1920x"


def test_expected_canvases():
    expected = {
        "web_thumb_1200x900": (1200, 900),
        "mobile_board": (1600, 1000),
        "package_board": (1600, 1200),
        "loud_cover_1200x1200": (1200, 1200),
        "studio_banner_1920x240": (1920, 240),
    }
    for name, size in expected.items():
        template = mockups.load_template(name)
        assert (template.width, template.height) == size
    # 동적 높이 보드는 height가 min_height로 대체된다
    storyboard = mockups.load_template("storyboard_1920")
    assert storyboard.is_dynamic_height
    assert (storyboard.width, storyboard.height) == (1920, storyboard.min_height)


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


def test_pixel_stats_reports_edge_bands(board_png):
    stats = mockups.pixel_stats(board_png)
    assert set(stats["edge_bands"]) == {"top", "bottom", "left", "right"}
    assert stats["edge_band_max"] == max(stats["edge_bands"].values())


# --------------------------------------------------- bleed_mode · 풀블리드 게이트


def _full_bleed_png(path: Path) -> Path:
    """가장자리까지 콘텐츠가 닿는 풀블리드 PNG(매트 없음)."""
    _shot(
        path,
        size=(1200, 1200),
        background=(17, 20, 25),
        foreground=(226, 181, 108),
        bars=8,
    )
    return path


def test_full_bleed_passes_without_border_and_with_dom_metrics(tmp_path):
    png = _full_bleed_png(tmp_path / "cover.png")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
        "min_edge_stddev": 0.5,
        "require_dom_metrics": True,
    }
    dom = {
        "viewport_width": 1200,
        "viewport_height": 1200,
        "scroll_width": 1200,
        "scroll_height": 1200,
        "clipped": False,
    }
    result = mockups.verify_png(png, gate, dom_metrics=dom)
    assert result["ok"], [c for c in result["checks"] if not c["ok"]]
    names = {c["name"] for c in result["checks"]}
    assert "clean_border" not in names
    assert "edge_band_variance" in names
    assert "no_dom_overflow" in names


def test_full_bleed_rejects_flat_edges(tmp_path):
    """가장자리 밴드가 완전 평면(단색)이면 풀블리드도 차단한다 — fail-closed."""
    flat = tmp_path / "flat.png"
    Image.new("RGB", (1200, 1200), (24, 26, 30)).save(flat, "PNG")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
        "min_stddev": 0.0,
        "min_colors": 1,
        "min_content": 0.0,
        "min_edge_stddev": 1.5,
    }
    result = mockups.verify_png(flat, gate)
    assert not result["ok"]
    failed = {c["name"] for c in result["checks"] if not c["ok"]}
    assert "edge_band_variance" in failed


def test_full_bleed_relaxes_max_content_but_still_caps(tmp_path):
    """full_bleed는 매트가 없어 content가 0.95를 넘는다 — 기본 상한을 0.995로 완화한다."""
    # 외곽 6px만 매트색, 나머지는 다른 색(예: 실사 캡처) — content_ratio ≈ 0.99
    from PIL import ImageDraw

    image = Image.new("RGB", (1200, 1200), (244, 241, 234))
    draw = ImageDraw.Draw(image)
    draw.rectangle([6, 6, 1193, 1193], fill=(38, 66, 104))
    # 단조롭지 않도록 내부에 밴드를 몇 개 넣어 stddev도 확보한다
    for i in range(12):
        top = 40 + i * 90
        draw.rectangle([40, top, 1160, top + 40], fill=(176, 84, 36))
    dense = tmp_path / "dense.png"
    image.save(dense, "PNG")

    stats = mockups.pixel_stats(dense)
    assert 0.95 < stats["content_ratio"] <= 0.995

    full_bleed_gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
        "max_content": 0.995,
        "min_edge_stddev": 0.0,
    }
    result = mockups.verify_png(dense, full_bleed_gate)
    content = next(c for c in result["checks"] if c["name"] == "content_ratio")
    assert content["ok"]

    # 같은 이미지를 framed 기본 상한(0.95)으로 보면 content_ratio가 실패한다
    framed_gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
        "max_content": 0.95,
        "min_edge_stddev": 0.0,
    }
    framed_result = mockups.verify_png(dense, framed_gate)
    assert not framed_result["ok"]
    assert any(
        c["name"] == "content_ratio" and not c["ok"] for c in framed_result["checks"]
    )


def test_framed_mode_requires_border(board_png):
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 900,
        "bleed_mode": "framed",
    }
    result = mockups.verify_png(board_png, gate)
    assert result["ok"], [c for c in result["checks"] if not c["ok"]]
    names = {c["name"] for c in result["checks"]}
    assert "clean_border" in names
    assert "edge_band_variance" not in names


def test_framed_rejects_full_bleed_image(tmp_path):
    """가장자리에 콘텐츠가 닿으면 framed 게이트의 clean_border가 실패한다."""
    png = _full_bleed_png(tmp_path / "bleed.png")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "framed",
        "border_bg_ratio": 0.9,
    }
    result = mockups.verify_png(png, gate)
    failed = {c["name"] for c in result["checks"] if not c["ok"]}
    assert "clean_border" in failed


def test_unknown_bleed_mode_fails_closed(tmp_path):
    png = _full_bleed_png(tmp_path / "x.png")
    gate = {**mockups.DEFAULT_GATE, "width": 1200, "height": 1200, "bleed_mode": "wide"}
    result = mockups.verify_png(png, gate)
    assert not result["ok"]
    assert result["checks"][0]["name"] == "bleed_mode"


def test_auto_height_unresolved_fails_closed(tmp_path):
    png = _full_bleed_png(tmp_path / "x.png")
    gate = {**mockups.DEFAULT_GATE, "width": 1200, "height": "auto"}
    result = mockups.verify_png(png, gate)
    assert not result["ok"]
    dim = next(c for c in result["checks"] if c["name"] == "dimensions")
    assert dim["detail"] == "unresolved_auto_height"


# ------------------------------------------------------- DOM 오버플로 · 안전 구역


def test_dom_overflow_horizontal_fails(tmp_path):
    png = _full_bleed_png(tmp_path / "x.png")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
    }
    dom = {
        "viewport_width": 1200,
        "viewport_height": 1200,
        "scroll_width": 1240,
        "scroll_height": 1200,
        "clipped": False,
    }
    result = mockups.verify_png(png, gate, dom_metrics=dom)
    failed = {c["name"] for c in result["checks"] if not c["ok"]}
    assert "no_dom_overflow" in failed


def test_dom_overflow_vertical_after_resize_fails(tmp_path):
    """동적 높이 리사이즈 후 scrollHeight가 뷰포트를 넘으면 차단한다."""
    png = _full_bleed_png(tmp_path / "x.png")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
    }
    dom = {
        "viewport_width": 1200,
        "viewport_height": 2400,
        "scroll_width": 1200,
        "scroll_height": 2412,
        "clipped": True,
    }
    result = mockups.verify_png(png, gate, dom_metrics=dom)
    failed = {c["name"] for c in result["checks"] if not c["ok"]}
    assert "no_dom_overflow" in failed


def test_require_dom_metrics_fails_without_metrics(tmp_path):
    png = _full_bleed_png(tmp_path / "x.png")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
        "require_dom_metrics": True,
    }
    result = mockups.verify_png(png, gate)
    failed = {c["name"] for c in result["checks"] if not c["ok"]}
    assert "no_dom_overflow" in failed


def test_safe_left_zone_enforced(tmp_path):
    png = _full_bleed_png(tmp_path / "banner.png")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
        "safe_left_px": 470,
        "min_edge_stddev": 0.0,
    }
    ok_dom = {
        "viewport_width": 1200,
        "viewport_height": 1200,
        "scroll_width": 1200,
        "scroll_height": 1200,
        "clipped": False,
        "min_content_left": 470.0,
    }
    result = mockups.verify_png(png, gate, dom_metrics=ok_dom)
    safe = next(c for c in result["checks"] if c["name"] == "safe_left_zone")
    assert safe["ok"]

    bad_dom = dict(ok_dom, min_content_left=320.0)
    result_bad = mockups.verify_png(png, gate, dom_metrics=bad_dom)
    failed = {c["name"] for c in result_bad["checks"] if not c["ok"]}
    assert "safe_left_zone" in failed


def test_safe_left_zone_fails_when_missing(tmp_path):
    png = _full_bleed_png(tmp_path / "banner.png")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
        "safe_left_px": 470,
        "min_edge_stddev": 0.0,
    }
    dom = {
        "viewport_width": 1200,
        "viewport_height": 1200,
        "scroll_width": 1200,
        "scroll_height": 1200,
        "clipped": False,
    }
    result = mockups.verify_png(png, gate, dom_metrics=dom)
    failed = {c["name"] for c in result["checks"] if not c["ok"]}
    assert "safe_left_zone" in failed


def test_gate_or_raise_carries_dom_failure_detail(tmp_path):
    png = _full_bleed_png(tmp_path / "x.png")
    gate = {
        **mockups.DEFAULT_GATE,
        "width": 1200,
        "height": 1200,
        "bleed_mode": "full_bleed",
    }
    dom = {
        "viewport_width": 1200,
        "viewport_height": 1200,
        "scroll_width": 1200,
        "scroll_height": 1300,
        "clipped": True,
    }
    with pytest.raises(mockups.MockupGateError) as excinfo:
        mockups.gate_or_raise(png, gate, dom_metrics=dom)
    assert any(c["name"] == "no_dom_overflow" for c in excinfo.value.result["checks"])


# ------------------------------------------------ 템플릿 스키마(신규 3종) 오류


def test_html_template_requires_html_template_field(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "loud_cover_1200x1200.json").read_text())
    data["html_template"] = ""
    path = tmp_path / "loud_cover_1200x1200.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mockups.MockupError, match="html_template"):
        mockups.load_template("loud_cover_1200x1200", tmp_path)


def test_unknown_engine_rejected(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "loud_cover_1200x1200.json").read_text())
    data["engine"] = "canvas2d"
    path = tmp_path / "loud_cover_1200x1200.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mockups.MockupError, match="engine"):
        mockups.load_template("loud_cover_1200x1200", tmp_path)


def test_designcraft_engine_cannot_be_auto_height(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "web_thumb_1200x900.json").read_text())
    data["canvas"]["height"] = "auto"
    path = tmp_path / "web_thumb_1200x900.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mockups.MockupError, match="auto"):
        mockups.load_template("web_thumb_1200x900", tmp_path)


def test_unknown_bleed_mode_rejected_at_load(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "loud_cover_1200x1200.json").read_text())
    data["gate"]["bleed_mode"] = "edge"
    path = tmp_path / "loud_cover_1200x1200.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mockups.MockupError, match="bleed_mode"):
        mockups.load_template("loud_cover_1200x1200", tmp_path)


def test_odd_min_height_rejected(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "storyboard_1920.json").read_text())
    data["canvas"]["min_height"] = 661
    path = tmp_path / "storyboard_1920.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mockups.MockupError, match="min_height"):
        mockups.load_template("storyboard_1920", tmp_path)


def test_html_bundle_requires_boards(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "storyboard_1920.json").read_text())
    data["boards"] = []
    path = tmp_path / "storyboard_1920.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mockups.MockupError, match="boards"):
        mockups.load_template("storyboard_1920", tmp_path)


def test_html_bundle_board_odd_height_rejected(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "storyboard_1920.json").read_text())
    data["boards"][1]["height"] = 1361
    path = tmp_path / "storyboard_1920.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mockups.MockupError, match="boards\\[1\\]"):
        mockups.load_template("storyboard_1920", tmp_path)


# --------------------------------------------------- HTML 보드 빌더(순수 함수)


def test_ceil_even():
    assert mockups._ceil_even(1200) == 1200
    assert mockups._ceil_even(1201) == 1202
    assert mockups._ceil_even(0) == 2
    assert mockups._ceil_even(1199.2) == 1200


def test_build_loud_cover_html_inlines_inputs_and_headline(tmp_path):
    desktop = _shot(tmp_path / "desktop.png", size=(1440, 900))
    mobile = _shot(tmp_path / "mobile.png", size=(390, 844))
    template = mockups.load_template("loud_cover_1200x1200")
    html = mockups.build_loud_cover_html(
        template,
        inputs={"desktop": str(desktop), "mobile": str(mobile)},
        texts={**template.defaults, "title": "브랜드의 서사를\n*작동하는 웹*으로."},
    )
    assert desktop.resolve().as_uri() in html
    assert mobile.resolve().as_uri() in html
    # 강조·줄바꿈이 HTML로 변환된다
    assert "<em>작동하는 웹</em>" in html
    assert "1200px" in html and "height: 1200px" in html


def test_build_loud_cover_escapes_text(tmp_path):
    desktop = _shot(tmp_path / "desktop.png", size=(1440, 900))
    template = mockups.load_template("loud_cover_1200x1200")
    html = mockups.build_loud_cover_html(
        template,
        inputs={"desktop": str(desktop)},
        texts={"title": "<script>alert(1)</script>", "eyebrow": "A & B"},
    )
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert "A &amp; B" in html


def test_build_studio_banner_html_marks_safe_content(tmp_path):
    template = mockups.load_template("studio_banner_1920x240")
    html = mockups.build_studio_banner_html(
        template, inputs={}, texts={**template.defaults}
    )
    # 안전 구역 기준 요소가 측정 훅으로 표시된다
    assert html.count("data-safe-content") >= 2
    # safe_left_px가 좌측 패딩으로 반영된다
    assert "padding: 0 100px 0 470px" in html
    assert "1920px" in html and "240px" in html


def test_build_storyboard_boards_fullpage(tmp_path):
    template = mockups.load_template("storyboard_1920")
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1440, 900))),
        "mobile": str(_shot(tmp_path / "m.png", size=(390, 844))),
        "desktop_full": str(_shot(tmp_path / "f.png", size=(1440, 3600))),
    }
    boards = mockups.build_storyboard_boards(
        template, inputs=inputs, texts={**template.defaults}
    )
    ids = [b["id"] for b in boards]
    assert ids == ["thumb", "cover", "strategy", "desktop_full", "multiview", "closing"]
    desktop_full = next(b for b in boards if b["id"] == "desktop_full")
    assert desktop_full["auto_height"] is True
    assert desktop_full["b3_mode"] == "fullpage"
    # 초기 높이는 full height(3600) 기반으로 min 이상
    assert desktop_full["height"] >= desktop_full["min_height"]
    # 클로징·커버는 고정 높이
    assert next(b for b in boards if b["id"] == "cover")["height"] == 1360
    assert next(b for b in boards if b["id"] == "closing")["height"] == 660


def test_build_storyboard_boards_scenes4(tmp_path):
    template = mockups.load_template("storyboard_1920")
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1440, 900))),
        "scene1": str(_shot(tmp_path / "s1.png", size=(1440, 1200))),
        "scene2": str(_shot(tmp_path / "s2.png", size=(1440, 1200))),
        "scene3": str(_shot(tmp_path / "s3.png", size=(1440, 1200))),
        "scene4": str(_shot(tmp_path / "s4.png", size=(1440, 1200))),
    }
    boards = mockups.build_storyboard_boards(
        template,
        inputs=inputs,
        texts={**template.defaults, "b3_mode": "auto"},
    )
    desktop_full = next(b for b in boards if b["id"] == "desktop_full")
    assert desktop_full["b3_mode"] == "scenes4"
    assert "SCENE 01" in desktop_full["html"]


def test_build_storyboard_scenes4_requires_inputs(tmp_path):
    template = mockups.load_template("storyboard_1920")
    inputs = {"desktop": str(_shot(tmp_path / "d.png", size=(1440, 900)))}
    with pytest.raises(mockups.MockupError, match="scenes4"):
        mockups.build_storyboard_boards(
            template,
            inputs=inputs,
            texts={**template.defaults, "b3_mode": "scenes4"},
        )


def test_build_html_jobs_dispatch(tmp_path):
    desktop = str(_shot(tmp_path / "d.png", size=(1440, 900)))
    mobile = str(_shot(tmp_path / "m.png", size=(390, 844)))
    cover = mockups.load_template("loud_cover_1200x1200")
    jobs = mockups.build_html_jobs(cover, inputs={"desktop": desktop, "mobile": mobile})
    assert len(jobs) == 1 and jobs[0]["id"] == cover.id
    assert jobs[0]["bleed_mode"] == "full_bleed"
    assert jobs[0]["auto_height"] is False

    banner = mockups.load_template("studio_banner_1920x240")
    jobs_b = mockups.build_html_jobs(banner, inputs={})
    assert jobs_b[0]["safe_left_px"] == 470


def test_build_html_jobs_requires_input(tmp_path):
    cover = mockups.load_template("loud_cover_1200x1200")
    with pytest.raises(mockups.MockupError, match="desktop"):
        mockups.build_html_jobs(cover, inputs={})


def test_dynamic_height_html_uses_min_height_and_padding(tmp_path):
    template = mockups.load_template("storyboard_1920")
    inputs = {"desktop": str(_shot(tmp_path / "d.png", size=(1440, 900)))}
    boards = mockups.build_storyboard_boards(
        template, inputs=inputs, texts={**template.defaults}
    )
    multiview = next(b for b in boards if b["id"] == "multiview")
    # 동적 보드 HTML은 min-height로 시작하고 padding-bottom을 갖는다
    assert f"min-height: {multiview['min_height']}px" in multiview["html"]
    assert f"{multiview['padding_bottom']}px" in multiview["html"]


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
        mockups.render_board(
            template, inputs=inputs, out_dir=tmp_path / "out", runner=runner
        )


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


# ---------------------------------------------------- 실패 경로·회귀 가드


def test_text_op_fill_overrides_style(tmp_path):
    """오퍼레이션 fill이 스타일 기본색을 덮어쓴다(package_board 배지 회귀)."""
    template = mockups.load_template("package_board")
    inputs = {
        "flat": str(_shot(tmp_path / "flat.png", size=(1200, 800))),
        "detail1": str(_shot(tmp_path / "d1.png")),
        "detail2": str(_shot(tmp_path / "d2.png")),
    }
    script, _ = mockups.build_script(template, inputs=inputs)
    badge_style = next(
        line for line in script.splitlines() if '"name": "badge"' in line
    )
    payload = json.loads(badge_style.split(" ", 1)[1])
    assert payload["chars"]["fill"] == "paper"


def test_load_template_rejects_undefined_stroke_swatch(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "web_thumb_1200x900.json").read_text())
    for op in data["layout"]:
        if op.get("name") == "mobile":
            op["stroke"] = {"swatch": "undefined", "weight": 3}
    (tmp_path / "web_thumb_1200x900.json").write_text(json.dumps(data))
    with pytest.raises(mockups.MockupError, match="stroke"):
        mockups.load_template("web_thumb_1200x900", tmp_path)


def test_load_template_rejects_row_caption_style(tmp_path):
    data = json.loads((mockups.TEMPLATES_DIR / "mobile_board.json").read_text())
    for op in data["layout"]:
        if op.get("op") == "row":
            op["caption"]["style"] = "missing"
    (tmp_path / "mobile_board.json").write_text(json.dumps(data))
    with pytest.raises(mockups.MockupError, match="caption"):
        mockups.load_template("mobile_board", tmp_path)


def test_missing_cli_raises_mockup_error(tmp_path):
    """설치되지 않은 CLI는 traceback이 아니라 MockupError로 정규화한다."""
    template = mockups.load_template("web_thumb_1200x900")
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1200, 800))),
        "mobile": str(_shot(tmp_path / "m.png", size=(390, 844))),
    }
    with pytest.raises(mockups.MockupError, match="설치"):
        mockups.render_board(
            template,
            inputs=inputs,
            out_dir=tmp_path / "out",
            designcraft="/nonexistent/designcraft-cli",
        )


def test_partial_script_output_fails_closed(tmp_path):
    template = mockups.load_template("web_thumb_1200x900")
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1200, 800))),
        "mobile": str(_shot(tmp_path / "m.png", size=(390, 844))),
    }
    _, meta = mockups.build_script(template, inputs=inputs)
    stdout = json.dumps(
        {
            "completed": meta["steps"] - 5,
            "results": [{} for _ in range(meta["steps"] - 5)],
        }
    )

    def runner(argv, **kwargs):
        return SimpleNamespace(stdout=stdout, returncode=0)

    with pytest.raises(mockups.MockupError, match="단계만"):
        mockups.render_board(
            template, inputs=inputs, out_dir=tmp_path / "out", runner=runner
        )


def test_overset_check_fails_closed_without_inspect(tmp_path):
    """inspect 결과가 없으면 '오버셋 없음'으로 넘기지 않고 멈춘다."""
    template = mockups.load_template("web_thumb_1200x900")
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1200, 800))),
        "mobile": str(_shot(tmp_path / "m.png", size=(390, 844))),
    }
    _, meta = mockups.build_script(template, inputs=inputs)
    stdout = json.dumps(
        {"completed": meta["steps"], "results": [{} for _ in range(meta["steps"])]}
    )

    def runner(argv, **kwargs):
        return SimpleNamespace(stdout=stdout, returncode=0)

    with pytest.raises(mockups.MockupError, match="오버셋을 확인"):
        mockups.render_board(
            template, inputs=inputs, out_dir=tmp_path / "out", runner=runner
        )


def test_overset_shrink_retries_and_records_attempts(tmp_path):
    """오버셋이면 크기를 줄여 다시 조립하고, 통과 시 attempts에 이력이 남는다."""
    template = mockups.load_template("web_thumb_1200x900")
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1200, 800))),
        "mobile": str(_shot(tmp_path / "m.png", size=(390, 844))),
    }
    _, meta = mockups.build_script(template, inputs=inputs)
    title = next(item for item in meta["text_elements"] if item["name"] == "title")
    title_id = 9001
    calls = []

    def runner(argv, **kwargs):
        calls.append(kwargs.get("stdin_text", ""))
        attempt = len(calls)
        results = [{} for _ in range(meta["steps"] - 1)]
        results[title["frame_step"]] = {"id": title_id}
        inspect = {
            "spreads": [{"items": [{"id": title_id, "kind": "<text frame>"}]}],
            "stories": [{"frames": [title_id], "overset": attempt == 1}],
        }
        return SimpleNamespace(
            stdout=json.dumps(
                {"completed": meta["steps"], "results": results + [inspect]}
            ),
            returncode=0,
        )

    png = tmp_path / "out" / "web_thumb_1200x900.png"

    def fake_export(argv, **kwargs):
        if "run" in argv and "--export" in argv:
            _shot(
                png,
                size=(template.width, template.height),
                background=(244, 241, 234),
                margin=40,
            )
        return SimpleNamespace(stdout="", returncode=0)

    import graphs.adapters.mockups as mockups_module

    original = mockups_module._call_cli

    def dispatch(runner_fn, argv, what, **kwargs):
        if "script" in argv:
            return original(runner_fn, argv, what, **kwargs)
        return fake_export(argv, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(mockups_module, "_call_cli", dispatch)
        result = mockups.render_board(
            template, inputs=inputs, out_dir=tmp_path / "out", runner=runner
        )

    assert len(calls) == 2
    assert result["sizes"]["title"] < title["base_size"]
    assert [item["overset"] for item in result["attempts"]] == [["title"], []]


def test_print_spec_marks_export_failure_as_fail(tmp_path):
    """PDF 내보내기 실패는 '도구 없음(skipped)'이 아니라 fail이다."""
    template = mockups.load_template("package_board")

    def runner(argv, **kwargs):
        if "run" in argv and "--export" in argv:
            raise RuntimeError("export exploded")
        return SimpleNamespace(stdout="", returncode=0)

    spec = mockups._print_spec(
        template,
        template.extras,
        designcraft="designcraft-cli",
        doc=tmp_path / "d.designcraft",
        runner=runner,
        log=None,
    )
    assert spec is not None
    assert spec["checks"][0]["name"] == "pdf"
    assert spec["checks"][0]["status"] == "fail"


def test_print_spec_parses_inkcov_and_fonts(tmp_path, monkeypatch):
    template = mockups.load_template("package_board")
    doc = tmp_path / "d.designcraft"
    pdf = tmp_path / "d.pdf"

    # 러너 환경에 gs·pdffonts가 없다고 가정한다 — 도구 발견을 고정한다.
    monkeypatch.setattr(
        mockups.shutil,
        "which",
        lambda name: (
            "/usr/bin/gs"
            if name == "gs"
            else ("/usr/bin/pdffonts" if name == "pdffonts" else None)
        ),
    )

    def runner(argv, **kwargs):
        if "run" in argv and "--export" in argv:
            pdf.write_bytes(b"%PDF-1.4 test")
        elif "inkcov" in " ".join(argv):
            return SimpleNamespace(
                stdout=" 1.00000  1.00000  1.00000  0.25 CMYK OK\n", returncode=0
            )
        elif "pdffonts" in argv[0]:
            return SimpleNamespace(
                stdout="name type encoding emb sub uni object ID\n---- ---- -------- --- --- --- ---------\nFont One CID Identity-H yes yes yes 3 0\n",
                returncode=0,
            )
        return SimpleNamespace(stdout="", returncode=0)

    spec = mockups._print_spec(
        template,
        template.extras,
        designcraft="designcraft-cli",
        doc=doc,
        runner=runner,
        log=None,
    )
    names = {check["name"]: check for check in spec["checks"]}
    assert names["inkcov"]["status"] == "pass"
    assert names["fonts"]["status"] == "pass"
    assert names["inkcov"]["cmyk"] == [1.0, 1.0, 1.0, 0.25]


def test_postprocess_extra_passes_args_to_script(tmp_path, monkeypatch):
    """postprocess extra는 image_postprocess.py에 인자를 올바르게 넘긴다(회귀)."""
    png = tmp_path / "board.png"
    _shot(png, size=(200, 200))
    script = tmp_path / "image_postprocess.py"
    script.write_text("print('ok')\n")
    captured = {}

    def fake_run_python(script_path, args=(), **kwargs):
        captured["script"] = str(script_path)
        captured["args"] = list(args)
        target = Path(args[args.index("--out") + 1])
        _shot(target, size=(200, 200))
        return SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(mockups.core_exec, "run_python", fake_run_python)
    produced = mockups._maybe_postprocess(
        png,
        [
            {
                "kind": "postprocess",
                "op": "grain",
                "script": str(script),
                "name": "grain",
            }
        ],
        photocraft="photocraft-cli",
        runner=lambda *a, **k: SimpleNamespace(stdout="", returncode=0),
        log=None,
    )
    assert captured["script"] == str(script)
    assert captured["args"][0] == str(png)
    assert "--op" in captured["args"]
    assert Path(produced["grain"]).is_file()


def test_genre_inputs_must_cover_template(tmp_path):
    (tmp_path / "registry.json").write_text(
        json.dumps(
            {
                "version": 1,
                "recipes": [{"id": "d2c-commerce", "file": "d2c-commerce.json"}],
            }
        )
    )
    data = json.loads((genres.CONFIG_DIR / "d2c-commerce.json").read_text())
    data["package"]["inputs"] = ["shot1", "shot2"]  # shot3 누락
    (tmp_path / "d2c-commerce.json").write_text(json.dumps(data))
    with pytest.raises(genres.GenreError, match="필수 입력"):
        genres.load_recipe("d2c-commerce", tmp_path)


def test_genre_critique_asset_type_must_match(tmp_path):
    (tmp_path / "registry.json").write_text(
        json.dumps(
            {"version": 1, "recipes": [{"id": "b2b-saas", "file": "b2b-saas.json"}]}
        )
    )
    data = json.loads((genres.CONFIG_DIR / "b2b-saas.json").read_text())
    data["critique"]["asset_type"] = "print"
    (tmp_path / "b2b-saas.json").write_text(json.dumps(data))
    with pytest.raises(genres.GenreError, match="critique.asset_type"):
        genres.load_recipe("b2b-saas", tmp_path)


def test_mockup_args_extras_are_informative():
    args = genres.mockup_args("package-print")
    assert args["template"] == "package_board"
    # package()는 extras 인자를 받지 않는다 — 템플릿 extras를 별도 키로 노출한다
    assert "template_extras" in args
    assert "print_spec" in args["template_extras"]


# ------------------------------------------------------- 실장비 스모크 (선택)


HAS_CRAFT = bool(shutil.which("designcraft-cli") and shutil.which("photocraft-cli"))


def _has_playwright() -> bool:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return False
    return True


HAS_PLAYWRIGHT = _has_playwright()
smoke = pytest.mark.skipif(
    not HAS_CRAFT,
    reason="designcraft-cli·photocraft-cli가 없어 실장비 스모크를 건너뛴다",
)
html_smoke = pytest.mark.skipif(
    not (HAS_CRAFT and HAS_PLAYWRIGHT),
    reason="Craft CLI·Playwright(Chromium)가 없어 HTML 스모크를 건너뛴다",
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
        "loud_cover_1200x1200": {
            "desktop": ((1440, 900), (246, 248, 250), (38, 66, 104)),
            "mobile": ((390, 844), (250, 247, 242), (176, 84, 36)),
        },
        "studio_banner_1920x240": {
            "mood": ((1920, 480), (24, 20, 16), (212, 163, 89)),
        },
        "storyboard_1920": {
            "desktop": ((1440, 900), (246, 248, 250), (38, 66, 104)),
            "mobile": ((390, 844), (250, 247, 242), (176, 84, 36)),
            "desktop_full": ((1440, 3000), (246, 248, 250), (38, 66, 104)),
            "mood": ((1200, 800), (32, 36, 44), (212, 163, 89)),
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


# --------------------------------------------- HTML/Playwright 실장비 스모크


@html_smoke
def test_smoke_loud_cover_renders_full_bleed(tmp_path):
    inputs = _sample_inputs("loud_cover_1200x1200", tmp_path)
    out = tmp_path / "out"
    manifest = mockups.package("loud_cover_1200x1200", inputs=inputs, out_dir=out)
    png = Path(manifest["paths"]["png"])
    assert png.is_file()
    with Image.open(png) as image:
        assert image.size == (1200, 1200)
    assert manifest["engine"] == "html"
    assert manifest["gate"]["ok"], [
        c for c in manifest["gate"]["checks"] if not c["ok"]
    ]
    check_names = {c["name"] for c in manifest["gate"]["checks"]}
    assert "edge_band_variance" in check_names
    assert "clean_border" not in check_names
    # DOM 오버플로 0건
    dom = manifest["dom_metrics"]
    assert dom["no_dom_overflow"] is True
    assert dom["scroll_width"] <= dom["viewport_width"]
    assert dom["scroll_height"] <= dom["viewport_height"]
    # WebP 경량본도 생성된다
    assert "webp" in manifest["paths"]
    assert Path(manifest["paths"]["webp"]).is_file()


@html_smoke
def test_smoke_studio_banner_safe_left_zone(tmp_path):
    inputs = _sample_inputs("studio_banner_1920x240", tmp_path)
    manifest = mockups.package(
        "studio_banner_1920x240", inputs=inputs, out_dir=tmp_path / "out"
    )
    png = Path(manifest["paths"]["png"])
    with Image.open(png) as image:
        assert image.size == (1920, 240)
    assert manifest["gate"]["ok"], [
        c for c in manifest["gate"]["checks"] if not c["ok"]
    ]
    safe = next(c for c in manifest["gate"]["checks"] if c["name"] == "safe_left_zone")
    assert safe["ok"]
    assert manifest["dom_metrics"]["min_content_left"] >= 470


@html_smoke
def test_smoke_storyboard_renders_six_boards_with_no_clipping(tmp_path):
    inputs = _sample_inputs("storyboard_1920", tmp_path)
    out = tmp_path / "out"
    manifest = mockups.package("storyboard_1920", inputs=inputs, out_dir=out)
    assert manifest["engine"] == "html_bundle"

    boards = manifest["boards"]
    assert set(boards) == {
        "thumb",
        "cover",
        "strategy",
        "desktop_full",
        "multiview",
        "closing",
    }
    expected_sizes = {
        "thumb": (1200, 1200),
        "cover": (1920, 1360),
        "strategy": (1920, 1480),
        "closing": (1920, 660),
    }
    for bid, size in expected_sizes.items():
        png = Path(boards[bid]["png"])
        with Image.open(png) as image:
            assert image.size == size, f"{bid} size"
        assert boards[bid]["gate"]["ok"], [
            c for c in boards[bid]["gate"]["checks"] if not c["ok"]
        ]

    # 동적 높이 보드: 렌더 후 높이가 짝수이고 min_height 이상, DOM 오버플로 0건
    for bid in ("desktop_full", "multiview"):
        rec = boards[bid]
        width, height = rec["canvas"]
        assert width == 1920
        assert height % 2 == 0
        template = mockups.load_template("storyboard_1920")
        spec = next(b for b in template.boards if b["id"] == bid)
        assert height >= int(spec["min_height"])
        dom = rec["dom_metrics"]
        assert dom["no_dom_overflow"] is True, f"{bid} clipped"
        assert dom["scroll_height"] <= dom["viewport_height"], f"{bid} vertical clip"
        assert dom["scroll_width"] <= dom["viewport_width"], f"{bid} horizontal clip"
        # 마지막 자식이 뷰포트 안에 들어온다(하단 잘림 0)
        assert dom["last_child_bottom"] <= dom["viewport_height"] + 1.0
        png = Path(rec["png"])
        with Image.open(png) as image:
            assert image.size == (width, height)
        # WebP 경량본도 함께 생성된다
        assert rec["webp"] and Path(rec["webp"]).is_file()

    # 오버뷰 시트와 파일명 규칙
    assert "overview" in manifest["paths"]
    assert Path(manifest["paths"]["overview"]).is_file()
    assert Path(manifest["paths"]["thumb_png"]).name == "00-thumb-1200x1200.png"
    desktop_png = Path(manifest["paths"]["desktop_full_png"])
    assert desktop_png.name.startswith("03-desktop-full-1920x")
    assert desktop_png.name.endswith(".png")
    assert Path(manifest["paths"]["multiview_png"]).name.startswith(
        "04-multiview-mobile-1920x"
    )
    assert manifest["gate"]["ok"] is True


@html_smoke
def test_smoke_storyboard_scenes4_mode(tmp_path):
    """`b3_mode=scenes4`는 장면 입력 4장으로 동적 높이 보드를 만든다."""
    inputs = {
        "desktop": str(_shot(tmp_path / "d.png", size=(1440, 900))),
        "mobile": str(_shot(tmp_path / "m.png", size=(390, 844))),
        "scene1": str(_shot(tmp_path / "s1.png", size=(1440, 1100))),
        "scene2": str(_shot(tmp_path / "s2.png", size=(1440, 1100))),
        "scene3": str(_shot(tmp_path / "s3.png", size=(1440, 1100))),
        "scene4": str(_shot(tmp_path / "s4.png", size=(1440, 1100))),
    }
    manifest = mockups.package(
        "storyboard_1920",
        inputs=inputs,
        texts={"b3_mode": "scenes4"},
        out_dir=tmp_path / "out",
    )
    desktop = manifest["boards"]["desktop_full"]
    assert desktop["mode"] == "scenes4"
    assert desktop["gate"]["ok"]
    assert desktop["dom_metrics"]["no_dom_overflow"] is True
    assert desktop["canvas"][1] % 2 == 0
    assert desktop["canvas"][1] >= 1200


@html_smoke
def test_smoke_cli_renders_html_template(tmp_path):
    script = ROOT / "scripts" / "mockup_pack.py"
    result = subprocess.run(
        [
            shutil.which("python3") or "python3",
            str(script),
            "loud_cover_1200x1200",
            "--sample",
            "--out",
            str(tmp_path / "cli-out"),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["template"] == "loud_cover_1200x1200"
    assert payload["gate"]["ok"] is True


def test_font_css_skips_unreadable_font_dir(monkeypatch):
    from pathlib import Path as _Path

    def raise_permission(self):
        raise PermissionError("restricted font dir")

    monkeypatch.setattr(_Path, "is_dir", raise_permission)
    css = mockups._font_css()
    assert "@font-face" not in css
    assert "Pretendard" in css
