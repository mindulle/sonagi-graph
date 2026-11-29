"""GRAPH-56: 레이아웃 아키타입 기반 배치 실험 지원 테스트."""

from __future__ import annotations

import json
from pathlib import Path

import craft
from graphs.adapters import remote_assets
from graphs.profiles import base as profiles_base
from graphs.profiles import diversity
from graphs.profiles import web as web_profile


def _make_style(idx: int, layout: str = "split-cards", palette: str = "warm") -> dict:
    return {
        "id": f"s{idx}",
        "name": f"style-{idx}",
        "tones": ["편집"],
        "axes": {
            "layout": layout,
            "palette": palette,
            "ornament": "none",
            "type": "sans",
            "asset": f"asset-{idx}",
        },
    }


def test_plan_variants_with_layouts_and_backward_compat():
    styles = [_make_style(1), _make_style(2)]
    brief = {"purpose": "편집 블로그", "tones": ["편집"]}

    # 기존 동작(layouts 미지정) 유지
    legacy = craft.plan_variants(brief, styles, limit=2, breakpoints=("desktop",), themes=("light",))
    assert [v["id"] for v in legacy] == ["style-1-desktop-light", "style-2-desktop-light"]
    assert all("layout" not in v for v in legacy)

    # 다중 layout 지정
    layouts = ("editorial-3col", "asymmetric-2col", "bento-index")
    multi = craft.plan_variants(
        brief,
        styles,
        limit=1,
        breakpoints=("desktop",),
        themes=("light",),
        layouts=layouts,
    )
    assert [v["id"] for v in multi] == [
        "style-1-editorial-3col-desktop-light",
        "style-1-asymmetric-2col-desktop-light",
        "style-1-bento-index-desktop-light",
    ]
    assert [v["layout"] for v in multi] == list(layouts)


def test_layouts_only_apply_at_desktop_breakpoint():
    """모바일·태블릿은 레이아웃 아키타입을 적용하지 않는다 (GRAPH-58)."""
    styles = [_make_style(1)]
    brief = {"purpose": "편집 블로그", "tones": ["편집"]}
    variants = craft.plan_variants(
        brief,
        styles,
        limit=1,
        breakpoints=("desktop", "mobile"),
        themes=("light", "dark"),
        layouts=("editorial-3col", "asymmetric-2col"),
    )
    desktop = [v for v in variants if v["breakpoint"] == "desktop"]
    mobile = [v for v in variants if v["breakpoint"] == "mobile"]
    assert len(desktop) == 4
    assert {v["layout"] for v in desktop} == {"editorial-3col", "asymmetric-2col"}
    assert len(mobile) == 2
    assert all("layout" not in v for v in mobile)
    assert [v["id"] for v in mobile] == [
        "style-1-mobile-light",
        "style-1-mobile-dark",
    ]
    assert len({v["id"] for v in variants}) == len(variants)


def test_diversity_keeps_same_style_with_different_layouts():
    styles = [_make_style(1, layout="split-cards", palette="warm")]
    layouts = [
        "editorial-3col",
        "asymmetric-2col",
        "bento-index",
        "sidebar-rail",
        "single-column-focus",
    ]
    candidates = [
        {
            "id": f"style-1-{lay}-desktop-light",
            "style": "style-1",
            "style_id": "s1",
            "layout": lay,
            "breakpoint": "desktop",
            "theme": "light",
        }
        for lay in layouts
    ]
    picked = diversity.select_diverse_variants(
        candidates,
        cap=5,
        style_lookup={"s1": styles[0], "style-1": styles[0]},
        min_distance=0.25,
    )
    assert len(picked) == 5
    assert [p["layout"] for p in picked] == layouts


def test_web_profile_plan_and_render_passes_layout_and_content_slots(tmp_path: Path):
    styles = [_make_style(1), _make_style(2)]
    directions = [{"title": "편집", "description": "신문형", "motifs": []}]
    layouts = ["editorial-3col", "asymmetric-2col", "bento-index"]

    variants = web_profile.WebProfile().plan(
        {"directions": directions, "tones": ["편집"]},
        {
            "seed": "g56",
            "variant_cap": 6,
            "layouts": layouts,
            "breakpoints": ["desktop"],
            "themes": ["light"],
        },
        styles,
    )
    assert len(variants) == 6
    assert {v["layout"] for v in variants} == set(layouts)

    recorded_cmds = []

    def fake_run(cmd):
        recorded_cmds.append([str(c) for c in cmd])
        out_dir = Path(cmd[cmd.index("--out") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "entry.svg").write_text("<svg></svg>", encoding="utf-8")
        return ""

    ctx = profiles_base.ProfileContext(
        run_dir=tmp_path,
        out_root=tmp_path,
        assets_dir=tmp_path / "assets",
        catalog=tmp_path / "catalog.json",
        tokens=tmp_path / "tokens.json",
        run=fake_run,
        extra={
            "content_slots": {
                "name": "blog-home",
                "masthead": {"brand": "sonagi.space", "nav": ["글", "정원", "소개"]},
                "lead": {"title": "대표 에세이", "cta": "전문 읽기", "body": "요약"},
                "feed": {"title": "최근 글", "items": [{"title": "글 1", "body": "설명 1"}]},
                "side_notes": {"text": "사이드 노트 인용", "author": "소나기"},
                "archive": {"title": "아카이브", "cta": "전체 보기"},
            }
        },
    )

    rendered = web_profile.WebProfile().render(variants[0], ctx)
    assert rendered is not None
    assert rendered["layout"] == variants[0]["layout"]

    recipe_data = json.loads((tmp_path / "recipe.json").read_text(encoding="utf-8"))
    block_types = [b["type"] for b in recipe_data["blocks"]]
    assert block_types == ["header", "hero", "features", "quote", "cta"]

    cmd = recorded_cmds[0]
    assert "--layout" in cmd
    assert cmd[cmd.index("--layout") + 1] == variants[0]["layout"]


def test_remote_assets_render_includes_layout_flag(tmp_path: Path):
    recipe = tmp_path / "recipe.json"
    recipe.write_text('{"name":"test","theme":"editorial","canvas":{"width":1200,"height":"auto"},"blocks":[]}', encoding="utf-8")
    out_dir = tmp_path / "out"
    calls = []

    def fake_run(argv, timeout=None):
        calls.append(list(argv))
        if argv[0] == "rsync" and str(out_dir) in argv[-1]:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "test.svg").write_text("<svg></svg>", encoding="utf-8")
        return ""

    paths = remote_assets.RemotePaths(assets_dir=tmp_path)
    remote_assets.render(
        recipe,
        "sonagi-blog",
        "desktop",
        dark=True,
        layout="bento-index",
        out_dir=out_dir,
        paths=paths,
        run=fake_run,
        sync=False,
        check_assets=False,
    )
    ssh_cmds = [" ".join(c) for c in calls if "--layout" in " ".join(c)]
    assert len(ssh_cmds) == 1
    assert "--layout bento-index" in ssh_cmds[0]
    assert "--dark" in ssh_cmds[0]
