"""zoom_patches 오프라인 단위 테스트 (P2a / #159).

Playwright·Chromium 없이 합성 PNG + 손수 만든 `dom_audit` dict로 돈다:
우선순위·IoU 중복 제거·네이티브 픽셀 정확도·용량/장수 상한·축 스코프.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from graphs import design_critique_graph as graph_mod
from graphs.adapters import zoom_patches as zp


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _png(path: Path, size=(300, 300), color=(255, 255, 255)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


def _marker_png(path: Path, box, size=(300, 300), color=(255, 0, 0)) -> Path:
    """`box`(device px, left/top/right/bottom)에 단색 사각형을 그린 PNG."""
    img = Image.new("RGB", size, (255, 255, 255))
    left, top, right, bottom = box
    for x in range(max(0, left), min(size[0], right)):
        for y in range(max(0, top), min(size[1], bottom)):
            img.putpixel((x, y), color)
    img.save(path)
    return path


def _region(kind, x, y, w, h, rid=None, **extra):
    data = {
        "id": rid or f"{kind}-1",
        "kind": kind,
        "x": x,
        "y": y,
        "w": w,
        "h": h,
        "text": extra.pop("text", kind),
        "ref": extra.pop("ref", ""),
    }
    data.update(extra)
    return data


def _audit(*entries):
    return {"schema_version": "1.0", "profile": "dom_static", "entries": list(entries)}


def _entry(tag="home-1440", regions=None, dpr=1, screenshot=None, **extra):
    entry = {"tag": tag, "route": "/", "dpr": dpr, "regions": list(regions or [])}
    if screenshot is not None:
        entry["fullPageScreenshot"] = str(screenshot)
    entry.update(extra)
    return entry


# ---------------------------------------------------------------------------
# regions_from_audit
# ---------------------------------------------------------------------------


def test_priority_ordering_is_deterministic():
    regions = [
        _region("clipping", 5, 500, 10, 10, "clipping-1"),
        _region("broken_image", 4, 400, 10, 10, "broken_image-1"),
        _region("micro_text", 3, 300, 10, 10, "micro_text-1"),
        _region("small_target", 2, 200, 10, 10, "small_target-1"),
        _region("scrim_contrast", 1, 100, 10, 10, "scrim_contrast-1"),
        _region("text_overlap", 0, 0, 10, 10, "text_overlap-1"),
    ]
    picked = zp.regions_from_audit(_audit(_entry(regions=regions)), max_patches=10)
    assert [r["kind"] for r in picked] == list(zp.REGION_KINDS)


def test_regions_sorted_by_y_then_x_within_kind():
    regions = [
        _region("text_overlap", 50, 200, 20, 10, "text_overlap-2"),
        _region("text_overlap", 10, 100, 20, 10, "text_overlap-1"),
        _region("text_overlap", 90, 100, 20, 10, "text_overlap-3"),
    ]
    picked = zp.regions_from_audit(_audit(_entry(regions=regions)), max_patches=10)
    assert [r["id"] for r in picked] == [
        "text_overlap-1",
        "text_overlap-3",
        "text_overlap-2",
    ]


def test_iou_dedupe_keeps_larger_region():
    bigger = _region("text_overlap", 10, 10, 100, 100, "text_overlap-big")
    smaller = _region("text_overlap", 12, 12, 96, 96, "text_overlap-small")
    picked = zp.regions_from_audit(
        _audit(_entry(regions=[smaller, bigger])), max_patches=10
    )
    assert len(picked) == 1
    assert picked[0]["id"] == "text_overlap-big"
    assert picked[0]["w"] == 100


def test_dedupe_does_not_collapse_across_viewport_screenshots(tmp_path):
    a = _png(tmp_path / "a.png")
    b = _png(tmp_path / "b.png")
    same = _region("text_overlap", 10, 10, 50, 50, "text_overlap-1")
    audit = _audit(
        _entry("home-1440", [same], screenshot=a),
        _entry("home-390", [dict(same)], dpr=2, screenshot=b),
    )
    picked = zp.regions_from_audit(audit, max_patches=10)
    assert len(picked) == 2
    assert {r["tag"] for r in picked} == {"home-1440", "home-390"}


def test_kinds_filter_and_max_patches_cap():
    regions = [
        _region("text_overlap", 0, 0, 20, 20, "text_overlap-1"),
        _region("text_overlap", 0, 100, 20, 20, "text_overlap-2"),
        _region("small_target", 0, 200, 20, 20, "small_target-1"),
    ]
    audit = _audit(_entry(regions=regions))
    assert [
        r["kind"] for r in zp.regions_from_audit(audit, kinds=["small_target"])
    ] == ["small_target"]
    assert len(zp.regions_from_audit(audit, max_patches=2)) == 2


def test_legacy_fields_derive_regions_without_regions_array():
    audit = _audit(
        {
            "tag": "home-1440",
            "overlaps": [
                {
                    "a": "겹침 A",
                    "b": "겹침 B",
                    "ix": 10,
                    "iy": 10,
                    "rect": {"x": 10, "y": 20, "w": 30, "h": 20},
                }
            ],
            "smallTargets": [{"tag": "A", "rect": {"x": 1, "y": 2, "w": 3, "h": 4}}],
        }
    )
    picked = zp.regions_from_audit(audit)
    assert {r["kind"] for r in picked} == {"text_overlap", "small_target"}
    assert picked[0]["x"] == 10


def test_viewport_space_region_is_converted_to_document_space():
    audit = _audit(
        _entry(
            regions=[
                _region("text_overlap", 10, 20, 30, 40, space="viewport", scrollY=100)
            ]
        )
    )
    picked = zp.regions_from_audit(audit)
    assert picked[0]["y"] == 120  # 20 + scrollY(100)


def test_empty_audit_returns_no_regions():
    assert zp.regions_from_audit({}) == []
    assert zp.regions_from_audit(_audit()) == []
    assert zp.regions_from_audit(_audit(_entry(regions=[]))) == []


# ---------------------------------------------------------------------------
# crop_patches: 네이티브 픽셀 정확도
# ---------------------------------------------------------------------------


def test_crop_native_pixel_accuracy_margin(tmp_path):
    # 마커는 CSS rect(40,50,30,20)와 정확히 일치한다.
    page = _marker_png(tmp_path / "page.png", (40, 50, 70, 70))
    region = _region("text_overlap", 40, 50, 30, 20)
    patches = zp.crop_patches(page, [region], tmp_path / "out", dpr=1, margin=24)
    assert len(patches) == 1
    box = patches[0]["box"]
    assert (box["x"], box["y"], box["w"], box["h"]) == (16, 26, 78, 68)

    with Image.open(patches[0]["path"]) as crop:
        assert crop.size == (78, 68)
        # 마커가 크롭 안 같은 상대 위치에 있다 = 좌표 변환이 픽셀과 일치.
        assert crop.getpixel((24, 24)) == (255, 0, 0)
        assert crop.getpixel((0, 0)) == (255, 255, 255)


def test_crop_dpr_two_scales_to_native_device_pixels(tmp_path):
    # CSS (40,50)-(70,70) at dpr=2 -> device (80,100)-(140,140)
    page = _marker_png(tmp_path / "page2x.png", (80, 100, 140, 140), size=(600, 600))
    region = _region("small_target", 40, 50, 30, 20)
    patches = zp.crop_patches(
        page, [region], tmp_path / "out", dpr=2, margin=0, min_size=1
    )
    box = patches[0]["box"]
    assert (box["x"], box["y"], box["w"], box["h"]) == (80, 100, 60, 40)
    with Image.open(patches[0]["path"]) as crop:
        assert crop.size == (60, 40)
        assert crop.getpixel((0, 0)) == (255, 0, 0)


def test_crop_min_size_expansion(tmp_path):
    page = _png(tmp_path / "page.png")
    region = _region("micro_text", 100, 100, 10, 10)
    patches = zp.crop_patches(
        page, [region], tmp_path / "out", dpr=1, margin=0, min_size=48
    )
    box = patches[0]["box"]
    assert box["w"] == 48 and box["h"] == 48

    # 이미지 경계 밖으로 나가는 rect도 이미지 안으로 클램프된다.
    edge = _region("micro_text", 295, 295, 20, 20, "micro_text-2")
    edge_patches = zp.crop_patches(
        page, [edge], tmp_path / "out2", dpr=1, margin=0, min_size=48
    )
    edge_box = edge_patches[0]["box"]
    assert edge_box["x"] + edge_box["w"] <= 300
    assert edge_box["y"] + edge_box["h"] <= 300


def test_crop_empty_regions_returns_zero(tmp_path):
    page = _png(tmp_path / "page.png")
    assert zp.crop_patches(page, [], tmp_path / "out") == []


def test_crop_filenames_are_deterministic(tmp_path):
    page = _png(tmp_path / "page.png")
    regions = [
        _region("text_overlap", 10, 10, 20, 20),
        _region("micro_text", 40, 40, 20, 20),
    ]
    patches = zp.crop_patches(page, regions, tmp_path / "out")
    assert [Path(p["path"]).name for p in patches] == [
        "page-text_overlap-1.png",
        "page-micro_text-2.png",
    ]
    assert all(Path(p["path"]).is_file() for p in patches)


# ---------------------------------------------------------------------------
# patches_from_audit: 뷰포트/DPR 그룹
# ---------------------------------------------------------------------------


def test_patches_from_audit_groups_by_screenshot_and_dpr(tmp_path):
    desktop = _marker_png(tmp_path / "desk.png", (40, 50, 70, 70))
    mobile = _marker_png(tmp_path / "mob.png", (20, 40, 40, 60), size=(600, 600))
    audit = _audit(
        _entry(
            "home-1440",
            [_region("text_overlap", 40, 50, 30, 20, "text_overlap-1")],
            screenshot=desktop,
        ),
        _entry(
            "home-390",
            [_region("text_overlap", 100, 20, 10, 10, "text_overlap-2")],
            dpr=2,
            screenshot=mobile,
        ),
    )
    patches = zp.patches_from_audit(audit, tmp_path / "out", max_patches=3)
    assert len(patches) == 2
    by_tag = {p["tag"]: p for p in patches}
    assert by_tag["home-1440"]["dpr"] == 1
    assert by_tag["home-390"]["dpr"] == 2
    # CSS x=100 at dpr 2 -> device 200, minus margin 24 = 176.
    assert by_tag["home-390"]["box"]["x"] == 176


def test_patches_from_audit_skips_missing_screenshots(tmp_path):
    audit = _audit(
        _entry(
            "home-1440",
            [_region("text_overlap", 10, 10, 20, 20)],
            screenshot=tmp_path / "nope.png",
        )
    )
    assert zp.patches_from_audit(audit, tmp_path / "out") == []


# ---------------------------------------------------------------------------
# attach_zoom_patches: 상한·라벨·메타데이터
# ---------------------------------------------------------------------------


def _patches(tmp_path, count=1):
    patches = []
    for idx in range(1, count + 1):
        path = tmp_path / f"home-1440-text_overlap-{idx}.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n")
        patches.append(
            {
                "id": f"text_overlap-{idx}",
                "kind": "text_overlap",
                "tag": "home-1440",
                "label": f"측정된 결함 후보 — 확대 패치 {idx} (text_overlap)",
                "path": str(path),
                "box": {"x": 0, "y": 0, "w": 10, "h": 10},
                "dpr": 1,
            }
        )
    return patches


def test_attach_adds_honest_labels_and_metadata(tmp_path):
    patches = _patches(tmp_path, 2)
    out = zp.attach_zoom_patches({"id": "A"}, patches)
    assert out["image_labels"] == [
        "측정된 결함 후보 — 확대 패치 1 (text_overlap)",
        "측정된 결함 후보 — 확대 패치 2 (text_overlap)",
    ]
    assert all("확정" not in label for label in out["image_labels"])
    assert len(out["zoom_patches"]) == 2
    assert out["images"] == [p["path"] for p in patches]


def test_attach_respects_max_images_per_candidate(tmp_path):
    full = _png(tmp_path / "full.png", size=(10, 10))
    patches = _patches(tmp_path, 5)
    out = zp.attach_zoom_patches({"id": "A"}, patches, full_png=full)
    assert len(out["images"]) == zp.MAX_IMAGES_PER_CANDIDATE == 4
    assert len(out["image_labels"]) == 4
    assert out["images"][0] == str(full)  # full-page first, then 3 crops


def test_attach_omits_oversized_full_page(tmp_path):
    full = tmp_path / "huge.png"
    full.write_bytes(b"0" * (zp.MAX_IMAGE_BYTES + 1))
    patches = _patches(tmp_path, 1)
    out = zp.attach_zoom_patches({"id": "A"}, patches, full_png=full)
    assert out["images"] == [patches[0]["path"]]
    assert out["image_labels"] == [patches[0]["label"]]


def test_attach_without_patches_keeps_candidate_shape():
    candidate = {"id": "A", "images": ["a.png"], "image_labels": ["x"]}
    out = zp.attach_zoom_patches(candidate, [])
    assert out["zoom_patches"] == []
    assert out["images"] == ["a.png"]  # 기존 필드는 건드리지 않는다
    assert candidate == {"id": "A", "images": ["a.png"], "image_labels": ["x"]}


def test_attach_bytes_full_page_is_materialized(tmp_path):
    patches = _patches(tmp_path, 1)
    png_bytes = (
        (tmp_path / "tiny.png").read_bytes()
        if (tmp_path / "tiny.png").is_file()
        else None
    )
    page = _png(tmp_path / "tiny.png", size=(8, 8))
    png_bytes = page.read_bytes()
    out = zp.attach_zoom_patches({"id": "A"}, patches, full_png=png_bytes)
    assert len(out["images"]) == 2
    assert Path(out["images"][0]).name == "full-page.png"


def test_without_zoom_patches_restores_base_images(tmp_path):
    patches = _patches(tmp_path, 1)
    candidate = zp.attach_zoom_patches({"id": "A", "images": ["base.png"]}, patches)
    stripped = zp.without_zoom_patches(candidate)
    assert stripped["images"] == ["base.png"]
    assert "zoom_patches" not in stripped and "image_labels" not in stripped
    assert zp.has_zoom_patches(candidate) is True
    assert zp.has_zoom_patches(stripped) is False


# ---------------------------------------------------------------------------
# patch_digest
# ---------------------------------------------------------------------------


def test_patch_digest_is_deterministic_and_path_independent(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    patch_a = {
        "id": "text_overlap-1",
        "kind": "text_overlap",
        "tag": "home-1440",
        "path": str(a / "home-1440-text_overlap-1.png"),
        "box": {"x": 1, "y": 2, "w": 3, "h": 4},
    }
    patch_b = dict(patch_a, path=str(b / "home-1440-text_overlap-1.png"))
    assert zp.patch_digest([patch_a]) == zp.patch_digest([patch_b])
    assert zp.patch_digest([patch_a]) == zp.patch_digest([patch_a])
    changed = dict(patch_a, box={"x": 9, "y": 2, "w": 3, "h": 4})
    assert zp.patch_digest([patch_a]) != zp.patch_digest([changed])
    assert len(zp.patch_digest([patch_a])) == 64


# ---------------------------------------------------------------------------
# 크리틱 결선: 설정 기본값·축 스코프·라벨·prepare_context
# ---------------------------------------------------------------------------


def test_settings_defaults_keep_zoom_off():
    settings = graph_mod.resolve_settings({})
    assert settings.zoom_patches is False
    assert settings.max_zoom_patches == 3
    assert settings.zoom_patch_axes == ("form_craft", "distinctiveness")
    assert settings.swap_patch_check is False


def test_settings_parse_zoom_axes_string():
    settings = graph_mod.resolve_settings(
        {"zoom_patches": True, "zoom_patch_axes": "form_craft, concept_logic"}
    )
    assert settings.zoom_patches is True
    assert settings.zoom_patch_axes == ("form_craft", "concept_logic")


def test_axis_candidate_view_scopes_zoom_patches(tmp_path):
    patches = _patches(tmp_path, 1)
    candidate = zp.attach_zoom_patches({"id": "A"}, patches)
    settings = graph_mod.resolve_settings({"zoom_patches": True})
    assert graph_mod.axis_candidate_view(candidate, "form_craft", settings) is candidate
    scoped_out = graph_mod.axis_candidate_view(candidate, "brief_fit", settings)
    assert "zoom_patches" not in scoped_out
    # swap 재판정은 swap_patch_check=False면 패치를 붙이지 않는다.
    swap_view = graph_mod.axis_candidate_view(
        candidate, "form_craft", settings, swapped=True
    )
    assert "zoom_patches" not in swap_view

    settings_swap = graph_mod.resolve_settings(
        {"zoom_patches": True, "swap_patch_check": True}
    )
    assert (
        graph_mod.axis_candidate_view(
            candidate, "form_craft", settings_swap, swapped=True
        )
        is candidate
    )


def test_image_content_blocks_honors_image_labels(tmp_path):
    page = _png(tmp_path / "p.png", size=(4, 4))
    blocks = graph_mod.image_content_blocks(
        {"images": [str(page), str(page)], "image_labels": ["라벨 하나", "라벨 둘"]},
        "A",
        tmp_path,
    )
    texts = [b["text"] for b in blocks if b["type"] == "text"]
    assert texts == ["[A] 라벨 하나", "[A] 라벨 둘"]


def test_image_content_blocks_falls_back_to_default_label(tmp_path):
    page = _png(tmp_path / "p.png", size=(4, 4))
    blocks = graph_mod.image_content_blocks({"images": [str(page)]}, "B", tmp_path)
    texts = [b["text"] for b in blocks if b["type"] == "text"]
    assert texts == ["[B] 첨부 이미지 1"]


def test_prepare_context_attaches_patches_offline(tmp_path):
    page = _marker_png(tmp_path / "page.png", (40, 50, 70, 70))
    audit = _audit(
        _entry(
            "home-1440",
            [_region("text_overlap", 40, 50, 30, 20, "text_overlap-1")],
            screenshot=page,
        )
    )
    result = graph_mod.prepare_context(
        {
            "asset_type": "unknown_type",
            "candidate_a": {"id": "A", "dom_audit": audit},
            "candidate_b": {"id": "B"},
            "config": {
                "zoom_patches": True,
                "zoom_patch_dir": str(tmp_path / "patches"),
            },
        }
    )
    cand_a = result["candidate_a"]
    assert cand_a["zoom_patches"]
    assert cand_a["images"][0] == str(page)  # full page 먼저
    assert len(cand_a["images"]) == 2
    assert cand_a["image_labels"][1].startswith("측정된 결함 후보")
    assert "dom_audit" not in json.dumps(graph_mod.strip_image_fields(cand_a))
    # 후보 B는 감사 자료가 없으므로 그대로다.
    assert result["candidate_b"] == {"id": "B"}


def test_prepare_context_zoom_off_leaves_candidates_unchanged(tmp_path):
    page = _png(tmp_path / "page.png")
    audit = _audit(
        _entry("home-1440", [_region("text_overlap", 1, 1, 10, 10)], screenshot=page)
    )
    candidate = {"id": "A", "dom_audit": audit}
    result = graph_mod.prepare_context(
        {"asset_type": "unknown_type", "candidate_a": candidate, "config": {}}
    )
    assert result["candidate_a"] == candidate
    assert "zoom_patches" not in result["candidate_a"]


def test_prepare_context_without_png_does_not_attach(tmp_path):
    audit = _audit(
        _entry(
            "home-1440",
            [_region("text_overlap", 1, 1, 10, 10)],
            screenshot=tmp_path / "missing.png",
        )
    )
    result = graph_mod.prepare_context(
        {
            "asset_type": "unknown_type",
            "candidate_a": {"id": "A", "dom_audit": audit},
            "config": {"zoom_patches": True, "zoom_patch_dir": str(tmp_path)},
        }
    )
    assert "zoom_patches" not in result["candidate_a"]


def test_render_finding_carries_region_id():
    from graphs.design_critique_rules import evaluate_ruleset_for_candidate

    rules_dir = Path(graph_mod.DEFAULT_CONFIG_DIR) / "rules"
    landing = json.loads((rules_dir / "landing.json").read_text(encoding="utf-8"))
    candidate = {
        "id": "A",
        "dom_audit": _audit(
            _entry(
                "home-1440",
                [_region("text_overlap", 10, 20, 30, 40, "text_overlap-1")],
                overlaps=[
                    {"a": "x", "b": "y", "rect": {"x": 10, "y": 20, "w": 30, "h": 40}}
                ],
            )
        ),
    }
    findings, _ = evaluate_ruleset_for_candidate(
        candidate, "candidate_a", landing, rules_dir=rules_dir
    )
    overlap = [f for f in findings if f.get("rule_id") == "render.layout.text_overlap"]
    assert overlap
    assert overlap[0].get("region_id") == "text_overlap-1"
