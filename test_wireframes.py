"""흑백 뼈대 3안 브레이크 테스트 (mindulle/sonagi-graph#161, PR C).

- `wireframes` 어댑터: 계획·렌더·게이트·지문의 결정론과 fail-closed.
- `entry_pack`: `spec.fidelity == "wireframe"` 2단계 HITL 승인 → 선택 아키타입으로
  좁혀진 `variants`.
- 회귀: `fidelity != "wireframe"`은 기존 파이프라인(`WebProfile.plan`)과 동일하고
  뼈대 상태 키를 만들지 않는다(바이트 동일 렌더 지문 포함).
"""

from __future__ import annotations

import copy
import json
import re
import shutil
from pathlib import Path

import pytest

from graphs import entry_pack_graph as mod
from graphs.adapters import wireframes
from graphs.profiles import diversity
from graphs.profiles.web import (
    ARCHETYPE_COMPOSITIONS,
    WebProfile,
    compositions_for_archetypes,
    layouts_for_archetypes,
)

HEX_RE = re.compile(r"#[0-9a-fA-F]{6}")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _write_render(out: Path) -> None:
    """렌더 스텁: out/<name>.svg + manifest."""
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{out.name}.svg").write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="900">'
        f"<!-- {out.name} --></svg>",
        encoding="utf-8",
    )
    (out / f"{out.name}.manifest.json").write_text(
        json.dumps({"id": out.name}), encoding="utf-8"
    )


def _fake_run(args, timeout=300):
    argv = [str(arg) for arg in args]
    script = Path(argv[1]).name
    if script == "import_content.py":
        out = Path(argv[argv.index("--out") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text('{"items": []}', encoding="utf-8")
    elif script == "render_recipe.py":
        _write_render(Path(argv[argv.index("--out") + 1]))
    elif script == "lint_render.py":
        return json.dumps({"verdict": "pass", "findings": []})
    return ""


def _fake_convert(svg, out, width, max_height=3000):
    from PIL import Image

    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (120, 90), (255, 255, 255)).save(out, "PNG")


def _fake_jpg(png, out, quality=90):
    Path(out).write_bytes(b"jpg")


STYLES = [
    {"id": f"s{i}", "name": f"style-{i}", "axes": {"palette": "editorial"}}
    for i in range(4)
]


def _render_three(tmp_path: Path, options=None):
    options = options or wireframes.plan_skeletons("차분한 브랜드", {})
    tmp_path.mkdir(parents=True, exist_ok=True)
    paths = []
    for option in options:
        path = tmp_path / f"{option['id']}.svg"
        path.write_text(wireframes.render_skeleton(option), encoding="utf-8")
        paths.append(path)
    return paths


# ---------------------------------------------------------------------------
# 계획
# ---------------------------------------------------------------------------


def test_skeleton_compositions_match_web_canonical_map():
    """뼈대 카탈로그의 composition이 web 정본 매핑과 어긋나지 않는다."""
    for row in wireframes.SKELETONS:
        assert ARCHETYPE_COMPOSITIONS[row["archetype"]] == row["composition"]


def test_plan_default_three_distinct_archetypes():
    options = wireframes.plan_skeletons("차분한 브랜드", {"fidelity": "wireframe"})
    assert [row["skeleton"] for row in options] == [
        "poster-hero",
        "editorial-split",
        "magazine-grid",
    ]
    archetypes = [row["archetype"] for row in options]
    assert len(set(archetypes)) == 3
    # 결정론: 같은 입력이면 같은 계획.
    again = wireframes.plan_skeletons("차분한 브랜드", {"fidelity": "wireframe"})
    assert [row["id"] for row in options] == [row["id"] for row in again]


def test_plan_honors_explore_compositions_and_tops_up():
    options = wireframes.plan_skeletons("x", {"explore_compositions": ["split-framed"]})
    assert len(options) == 3
    assert options[0]["archetype"] == diversity.ARCHETYPE_ASYMMETRIC_SPLIT
    assert len({row["archetype"] for row in options}) == 3


def test_plan_collision_falls_back_to_editorial_overlap(monkeypatch):
    """2안이 같은 골격이면 4번째 아키타입(editorial-overlap)으로 대체한다."""
    monkeypatch.setitem(
        wireframes._LAYOUTS,
        "magazine-grid",
        copy.deepcopy(wireframes._LAYOUTS["poster-hero"]),
    )
    options = wireframes.plan_skeletons("x", {})
    skeletons = [row["skeleton"] for row in options]
    assert len(options) == 3
    assert "editorial-overlap" in skeletons
    assert "magazine-grid" not in skeletons
    assert len({row["archetype"] for row in options}) == 3


def test_plan_raises_when_three_cannot_be_distinct(monkeypatch):
    """모든 골격이 같은 기하이면 조용히 2개로 가지 않고 멈춘다."""
    geometry = copy.deepcopy(wireframes._LAYOUTS["poster-hero"])
    for name in wireframes._LAYOUTS:
        monkeypatch.setitem(wireframes._LAYOUTS, name, copy.deepcopy(geometry))
    with pytest.raises(wireframes.WireframeGateError):
        wireframes.plan_skeletons("x", {})


# ---------------------------------------------------------------------------
# 렌더
# ---------------------------------------------------------------------------


def test_render_is_deterministic():
    option = wireframes.plan_skeletons("차분한 브랜드", {})[0]
    first = wireframes.render_skeleton(option)
    second = wireframes.render_skeleton(option)
    assert first == second
    assert first.startswith("<svg")
    assert 'width="1200"' in first and 'height="900"' in first


def test_render_uses_only_four_colors_and_no_forbidden_elements():
    for option in wireframes.plan_skeletons("브랜드", {}):
        svg = wireframes.render_skeleton(option)
        colors = {match.lower() for match in HEX_RE.findall(svg)}
        assert colors <= {color.lower() for color in wireframes.PALETTE}
        lowered = svg.lower()
        for forbidden in (
            "<image",
            "lineargradient",
            "radialgradient",
            "<filter",
            "@font-face",
            "url(",
        ):
            assert forbidden not in lowered
        for label in re.findall(r"<text[^>]*>([^<]*)</text>", svg):
            assert label.strip().upper() in wireframes.LABEL_ALLOWLIST


# ---------------------------------------------------------------------------
# 게이트
# ---------------------------------------------------------------------------


def test_verify_passes_for_planned_skeletons(tmp_path):
    paths = _render_three(tmp_path)
    result = wireframes.verify_skeletons(paths)
    assert result["ok"] is True
    assert result["count"] == 3
    assert all(check["ok"] for check in result["checks"])
    assert all(value < wireframes.IOU_THRESHOLD for value in result["iou"].values())


def test_verify_fails_closed_on_wrong_count(tmp_path):
    paths = _render_three(tmp_path)[:2]
    result = wireframes.verify_skeletons(paths)
    assert result["ok"] is False
    assert any(check["id"] == "count" and not check["ok"] for check in result["checks"])
    with pytest.raises(wireframes.WireframeGateError):
        wireframes.gate_or_raise(paths)


def test_verify_fails_on_duplicate_structure(tmp_path):
    paths = _render_three(tmp_path)
    shutil.copyfile(paths[0], paths[2])
    result = wireframes.verify_skeletons(paths)
    assert result["ok"] is False
    assert any(
        check["id"] == "distinct" and not check["ok"] for check in result["checks"]
    )


def test_verify_fails_on_leaked_copy(tmp_path):
    paths = _render_three(tmp_path)
    svg = paths[0].read_text(encoding="utf-8")
    leaked = svg.replace(
        "</svg>",
        '<text x="10" y="10" font-size="18" fill="#111111">'
        "차분한 티 브랜드 랜딩</text></svg>",
    )
    paths[0].write_text(leaked, encoding="utf-8")
    result = wireframes.verify_skeletons(paths)
    assert result["ok"] is False
    assert any(
        check["id"] == "labels" and not check["ok"] for check in result["checks"]
    )


def test_verify_fails_on_forbidden_image_and_wrong_size(tmp_path):
    paths = _render_three(tmp_path)
    svg = paths[1].read_text(encoding="utf-8")
    paths[1].write_text(
        svg.replace("</svg>", '<image href="x.png"/></svg>'), encoding="utf-8"
    )
    result = wireframes.verify_skeletons(paths)
    assert result["ok"] is False
    assert any(
        check["id"] == "forbidden_elements" and not check["ok"]
        for check in result["checks"]
    )

    paths = _render_three(tmp_path / "size")
    svg = (
        paths[0]
        .read_text(encoding="utf-8")
        .replace('width="1200" height="900"', 'width="800" height="600"', 1)
    )
    paths[0].write_text(svg, encoding="utf-8")
    result = wireframes.verify_skeletons(paths)
    assert result["ok"] is False
    assert any(
        check["id"] == "dimensions" and not check["ok"] for check in result["checks"]
    )


def test_skeleton_digest_is_stable_and_content_bound(tmp_path):
    paths = _render_three(tmp_path)
    first = wireframes.skeleton_digest(paths)
    second = wireframes.skeleton_digest(paths)
    assert first == second
    paths[2].write_text(paths[2].read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert wireframes.skeleton_digest(paths) != first


# ---------------------------------------------------------------------------
# entry_pack — 옵트인 2단계 HITL
# ---------------------------------------------------------------------------


def _wireframe_spec(**overrides):
    spec = {
        "fidelity": "wireframe",
        "skip_llm": True,
        "skip_knowledge": True,
        "platform": "generic",
        "breakpoints": ["desktop"],
        "themes": ["light"],
        "styles_per_direction": 1,
        "variant_cap": 6,
        "top_n": 6,
        "wireframe_contact_sheet": False,
    }
    spec.update(overrides)
    return spec


def _prepare_entry_pack(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "OUT_ROOT", tmp_path)
    monkeypatch.setattr(mod.craft, "load_registry", lambda _dir: STYLES)
    monkeypatch.setattr(mod, "_run", _fake_run)
    monkeypatch.setattr(mod, "_convert_png", _fake_convert)
    monkeypatch.setattr(mod, "_to_jpg", _fake_jpg)


def test_entry_pack_wireframe_two_stage_hitl(monkeypatch, tmp_path):
    pytest.importorskip("langgraph")
    from langgraph.checkpoint.memory import MemorySaver

    _prepare_entry_pack(monkeypatch, tmp_path)
    graph = mod.build_entry_pack_graph(
        checkpointer=MemorySaver(),
        interrupt_before=["wireframe_hitl", "hitl"],
    )
    config = {"configurable": {"thread_id": "wf-161"}}
    graph.invoke(
        {
            "brief": "차분한 티 브랜드 랜딩 — 구조를 먼저 고른다",
            "run_id": "wf-161",
            "spec": _wireframe_spec(),
        },
        config,
    )

    state = graph.get_state(config)
    assert state.next == ("wireframe_hitl",)
    gate = state.values["wireframe_gate"]
    assert gate["ok"] is True
    options = state.values["options"]
    assert len(options) == 3
    assert all(option["id"].startswith("wf-") for option in options)

    # 1단계: 구조 1개 승인.
    first = options[0]
    graph.update_state(
        config,
        {
            "approval_status": "approved",
            "selection": [first["id"]],
            "digest": gate["digest"],
        },
    )
    graph.invoke(None, config)

    state = graph.get_state(config)
    assert state.next == ("hitl",)
    selection = state.values["wireframe_selection"]
    assert [row["id"] for row in selection] == [first["id"]]
    assert selection[0]["archetype"] == first["archetype"]

    # 선택 밖 아키타입으로 변주가 새지 않는다.
    chosen_layouts = layouts_for_archetypes([row["archetype"] for row in selection])
    for variant in state.values["variants"]:
        assert variant.get("layout") in chosen_layouts
        assert diversity.layout_archetype(variant.get("layout")) == first["archetype"]

    # 2단계: 기존 최종 승인 → 팩/목업까지.
    final_options = state.values["options"]
    graph.update_state(
        config,
        {
            "approval_status": "approved",
            "selection": [final_options[0]["id"]],
        },
    )
    graph.invoke(None, config)
    final = graph.get_state(config)
    assert final.next == ()
    assert final.values.get("entry", {}).get("items")


def test_wireframe_hitl_defaults_to_one_and_binds_digest(tmp_path):
    paths = _render_three(tmp_path)
    digest = wireframes.skeleton_digest(paths)
    base = {
        "fidelity": "wireframe",
        "wireframes": [
            {"id": f"wf-{row['skeleton']}", "archetype": row["archetype"]}
            for row in wireframes.plan_skeletons("x", {})
        ],
        "wireframe_gate": {"ok": True, "digest": digest},
        "digest": digest,
    }
    # 승인했지만 선택이 비어 있으면 기본 1개.
    result = mod.wireframe_hitl_node({**base, "approval_status": "approved"})
    assert result["status"] == "wireframe_selected"
    assert len(result["wireframe_selection"]) == 1

    # 승인 지문이 현재 지문과 다르면 stale → pending.
    stale = mod.wireframe_hitl_node(
        {
            **base,
            "approval_status": "approved",
            "selection": ["wf-poster-hero"],
            "wireframe_gate": {"ok": True, "digest": "ffffffff"},
        }
    )
    assert stale["approval_status"] == "pending"


def test_variants_stay_inside_selected_archetype(monkeypatch):
    monkeypatch.setattr(mod.craft, "load_registry", lambda _dir: STYLES)
    ir = mod.craft.parse_brief("차분한 편집 디자인")
    state = {
        "brief": "차분한 편집 디자인",
        "ir": ir,
        "spec": {
            "seed": "w",
            "skip_llm": True,
            "styles_per_direction": 1,
            "breakpoints": ["desktop"],
            "themes": ["light"],
            "variant_cap": 6,
        },
        "directions": [{"title": "A", "description": "a", "motifs": []}],
        "wireframe_selection": [
            {
                "id": "wf-editorial-split",
                "archetype": "asymmetric-split",
                "composition": "split-framed",
                "label": "에디토리얼 스플릿",
            }
        ],
    }
    result = mod.variants_node(state)
    assert result["spec"]["layouts"] == layouts_for_archetypes(["asymmetric-split"])
    assert result["spec"]["explore_compositions"] == compositions_for_archetypes(
        ["asymmetric-split"]
    )
    for variant in result["variants"]:
        assert diversity.layout_archetype(variant.get("layout")) == "asymmetric-split"


# ---------------------------------------------------------------------------
# 회귀 — 비-wireframe은 기존 파이프라인과 동일
# ---------------------------------------------------------------------------


def test_non_wireframe_matches_preexisting_pipeline(monkeypatch):
    monkeypatch.setattr(mod.craft, "load_registry", lambda _dir: STYLES)
    ir = mod.craft.parse_brief("차분한 편집 디자인")
    spec = {
        "seed": "abc123",
        "styles_per_direction": 2,
        "breakpoints": ["desktop"],
        "themes": ["light"],
        "variant_cap": 12,
    }
    directions = [
        {"title": "A", "description": "a", "motifs": ["m"]},
        {"title": "B", "description": "b", "motifs": []},
    ]
    state = {
        "brief": "차분한 편집 디자인",
        "ir": ir,
        "spec": spec,
        "directions": directions,
    }
    result = mod.variants_node(state)

    # 기존 계획 경로(변경 전과 같은 함수)와 후보 id가 완전히 일치한다.
    expected = WebProfile().plan(
        {**ir, "directions": directions}, result["spec"], STYLES
    )
    assert [variant["id"] for variant in result["variants"]] == [
        variant["id"] for variant in expected
    ]
    # 뼈대 키를 만들지 않고, 구도/레이아웃도 새로 주입하지 않는다.
    assert "wireframes" not in result
    assert "wireframe_selection" not in result
    assert "layouts" not in result["spec"]
    assert result["spec"].get("fidelity") != "wireframe"

    # 라우터도 비-wireframe에서는 기존 경로(variants)로만 간다.
    assert mod._route_after_direction({"spec": spec}) == "variants"
    assert (
        mod._route_after_direction({"spec": {"fidelity": "wireframe"}}) == "wireframe"
    )
    assert mod.route_after_wireframe({"approval_status": "pending"}) == mod.END


def test_non_wireframe_render_manifest_is_byte_identical(monkeypatch, tmp_path):
    """같은 입력 2회 → 변주 id·렌더 SVG·manifest digest가 바이트 동일."""
    monkeypatch.setattr(mod, "OUT_ROOT", tmp_path)
    monkeypatch.setattr(mod.craft, "load_registry", lambda _dir: STYLES)
    monkeypatch.setattr(mod, "_run", _fake_run)

    ir = mod.craft.parse_brief("차분한 티 브랜드 랜딩")
    state = {
        "brief": "차분한 티 브랜드 랜딩",
        "run_id": "entry-regress",
        "ir": ir,
        "spec": {
            "seed": "regress",
            "styles_per_direction": 2,
            "breakpoints": ["desktop"],
            "themes": ["light"],
            "variant_cap": 8,
        },
        "directions": [{"title": "A", "description": "a", "motifs": ["m"]}],
    }

    def once():
        variants = mod.variants_node(state)["variants"]
        rendered = mod.render_node({**state, "variants": variants})
        payload = {
            "ids": [variant["id"] for variant in variants],
            "svg": {
                Path(row["svg"]).name: Path(row["svg"]).read_text(encoding="utf-8")
                for row in rendered["renders"]
            },
            "digest": rendered["manifest_digest"],
        }
        return payload

    first = once()
    second = once()
    assert first == second
    assert first["digest"]
    assert "wireframe" not in json.dumps(first.get("ids"))
