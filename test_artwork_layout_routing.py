"""이미지 재료(artwork_type) 라우팅 · 공간 레이아웃 아키타입 다양성 테스트.

전부 오프라인이다 — 렌더 CLI·ssh·네트워크를 쓰지 않고 argv만 검사한다.

계약:
- `line_art`는 전면 배경(full-bleed) 레이아웃을 절대 고르지 않는다.
- `dense_photo`는 전면 배경 + 페데스탈 + 분할 아키타입을 쓴다.
- 스킨(색·폰트)만 바뀌는 복제와 구분되는 공간 아키타입 다양성이 최소 3개다.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from graphs.profiles import base as profiles_base
from graphs.profiles import diversity
from graphs.profiles import web as web_profile


def _style(idx: int, *, layout: str = "split-cards") -> dict:
    return {
        "id": f"s{idx}",
        "name": f"style-{idx}",
        "tones": ["편집"],
        "axes": {
            "layout": layout,
            "palette": f"palette-{idx}",
            "ornament": f"ornament-{idx}",
            "type": f"type-{idx}",
            "asset": f"asset-{idx}",
        },
    }


def _styles(count: int = 6) -> list:
    return [_style(i) for i in range(1, count + 1)]


def _spec(**overrides) -> dict:
    spec = {
        "seed": "artwork-route",
        "variant_cap": 12,
        "breakpoints": ["desktop"],
        "themes": ["light"],
        "skip_llm": True,
    }
    spec.update(overrides)
    return spec


def _archetypes(variants) -> set:
    found = set()
    for variant in variants:
        archetype = diversity.layout_archetype(variant.get("layout"))
        if archetype:
            found.add(archetype)
    return found


def _line_png(tmp_path: Path) -> Path:
    path = tmp_path / "line.png"
    image = Image.new("RGB", (200, 200), (250, 249, 245))
    draw = ImageDraw.Draw(image)
    for i in range(6):
        draw.line((10, 20 + i * 25, 190, 20 + i * 25), fill=(20, 20, 20), width=2)
    image.save(path)
    return path


def _photo_png(tmp_path: Path) -> Path:
    path = tmp_path / "photo.png"
    image = Image.new("RGB", (200, 200))
    pixel = image.load()
    for y in range(200):
        for x in range(200):
            base = int(30 + 190 * (x / 200) * (y / 200))
            pixel[x, y] = (
                min(255, base + 20),
                min(255, int(base * 0.7) + 30),
                min(255, int(base * 0.4) + 40),
            )
    image.save(path)
    return path


# ---------------------------------------------------------------------------
# 재료 해석 (asset tags / hero metadata / raster path)
# ---------------------------------------------------------------------------


def test_resolve_artwork_type_from_tags_and_metadata(tmp_path):
    assert (
        web_profile.resolve_artwork_type({"tags": ["artwork_type:line_art"]})
        == "line_art"
    )
    assert (
        web_profile.resolve_artwork_type({"hero": {"artwork_type": "dense_photo"}})
        == "dense_photo"
    )
    assert (
        web_profile.resolve_artwork_type(
            {"assets": [{"path": "x.png", "tags": ["artwork_type:dense_photo"]}]}
        )
        == "dense_photo"
    )
    # 아무 신호도 없으면 None(추측하지 않는다).
    assert web_profile.resolve_artwork_type({}) is None


def test_resolve_artwork_type_measures_raster_when_path_available(tmp_path):
    line = _line_png(tmp_path)
    photo = _photo_png(tmp_path)
    assert web_profile.resolve_artwork_type({"raster_path": str(line)}) == "line_art"
    assert (
        web_profile.resolve_artwork_type({"raster_path": str(photo)}) == "dense_photo"
    )


def test_normalize_artwork_type_aliases():
    assert web_profile.normalize_artwork_type("line-art") == "line_art"
    assert web_profile.normalize_artwork_type("etching") == "line_art"
    assert web_profile.normalize_artwork_type("photograph") == "dense_photo"
    assert web_profile.normalize_artwork_type("unknown") is None


# ---------------------------------------------------------------------------
# --skip-llm 폴백 라우팅
# ---------------------------------------------------------------------------


def test_fallback_directions_for_line_art_never_use_full_bleed():
    directions = web_profile.fallback_directions(
        {"tones": ["차분"]}, 5, artwork_type="line_art"
    )
    assert len(directions) == 5
    layouts = [web_profile.composition_layout(d["composition"]) for d in directions]
    for layout in layouts:
        assert diversity.layout_archetype(layout) != diversity.ARCHETYPE_FULL_BLEED
    # 정본 풀(line_art)만 쓴다 — full-bleed 계열이 하나도 없다.
    assert set(layouts) <= set(web_profile.ARTWORK_COMPOSITIONS["line_art"])
    assert "full-bleed-scrim" not in layouts
    # 서로 다른 아키타입이 최소 3개.
    archetypes = {diversity.layout_archetype(layout) for layout in layouts}
    assert len(archetypes) >= 3


def test_fallback_directions_for_dense_photo_include_full_bleed():
    directions = web_profile.fallback_directions(
        {"tones": ["차분"]}, 5, artwork_type="dense_photo"
    )
    compositions = [d["composition"] for d in directions]
    assert "full-bleed-scrim" in compositions
    layouts = [web_profile.composition_layout(c) for c in compositions]
    assert set(layouts) <= set(web_profile.ARTWORK_COMPOSITIONS["dense_photo"])


def test_fallback_direction_legacy_keys_unchanged():
    legacy = web_profile.fallback_direction({"tones": ["차분"]})
    assert set(legacy) == {"title", "description", "motifs", "visual_language"}


# ---------------------------------------------------------------------------
# WebProfile.plan — 재료 라우팅 가드
# ---------------------------------------------------------------------------


def test_plan_line_art_never_selects_full_bleed():
    directions = [
        {"title": "A", "description": "a", "composition": "full-bleed-scrim"},
        {"title": "B", "description": "b", "composition": "split-framed"},
        {"title": "C", "description": "c", "composition": "editorial-overlap"},
        {"title": "D", "description": "d", "composition": "poster-cards"},
    ]
    variants = web_profile.WebProfile().plan(
        {"directions": directions, "tones": ["편집"]},
        _spec(artwork_type="line_art"),
        _styles(),
    )
    assert variants
    layouts = {v["layout"] for v in variants if v.get("layout")}
    assert "full-bleed-scrim" not in layouts
    for layout in layouts:
        assert diversity.layout_archetype(layout) != diversity.ARCHETYPE_FULL_BLEED
    # 프레임·페데스탈·분할 같은 금지 외 아키타입으로 라우팅된다.
    archetypes = _archetypes(variants)
    assert diversity.ARCHETYPE_PEDESTAL in archetypes or (
        diversity.ARCHETYPE_ASYMMETRIC_SPLIT in archetypes
    )


def test_plan_line_art_guards_explicit_layouts():
    variants = web_profile.WebProfile().plan(
        {"directions": [{"title": "A", "description": "a"}], "tones": ["편집"]},
        _spec(artwork_type="line_art", layouts=["full-bleed-scrim", "split-framed"]),
        _styles(),
    )
    layouts = {v["layout"] for v in variants if v.get("layout")}
    assert "full-bleed-scrim" not in layouts
    assert "split-framed" in layouts


def test_plan_dense_photo_uses_full_bleed_and_other_archetypes():
    directions = [
        {"title": "A", "description": "사진 히어로", "composition": "full-bleed-scrim"},
        {"title": "B", "description": "페데스탈", "composition": "gallery-pedestal"},
        {"title": "C", "description": "분할", "composition": "asymmetric-split-4-6"},
        {"title": "D", "description": "벤토", "composition": "modular-bento"},
    ]
    variants = web_profile.WebProfile().plan(
        {"directions": directions, "tones": ["편집"]},
        _spec(artwork_type="dense_photo"),
        _styles(count=8),
    )
    layouts = {v["layout"] for v in variants if v.get("layout")}
    assert "full-bleed-scrim" in layouts
    # 정본 렌더 키(pedestal/bento/4:6 split)가 그대로 렌더 레이아웃으로 나간다.
    assert "gallery-pedestal" in layouts
    assert "modular-bento" in layouts
    assert "asymmetric-split-4-6" in layouts
    archetypes = _archetypes(variants)
    assert diversity.ARCHETYPE_FULL_BLEED in archetypes
    assert diversity.ARCHETYPE_PEDESTAL in archetypes
    assert diversity.ARCHETYPE_ASYMMETRIC_SPLIT in archetypes
    assert diversity.ARCHETYPE_BENTO in archetypes
    assert len(archetypes) >= 3


def test_plan_records_layout_archetype_metadata():
    directions = [
        {"title": "A", "description": "a", "composition": "asymmetric-split-4-6"},
        {"title": "B", "description": "b", "composition": "gallery-pedestal"},
        {"title": "C", "description": "c", "composition": "modular-bento"},
    ]
    profile = web_profile.WebProfile()
    variants = profile.plan(
        {"directions": directions, "tones": ["편집"]},
        _spec(artwork_type="line_art"),
        _styles(count=8),
    )
    assert all("layout_archetype" in v for v in variants if v.get("layout"))
    meta = getattr(profile, "plan_meta", None)
    assert meta and meta["archetype"]["distinct"] >= 3
    assert meta["artwork_type"] == "line_art"


# ---------------------------------------------------------------------------
# 공간 아키타입 다양성 vs 스킨 복제
# ---------------------------------------------------------------------------


def test_archetype_summary_distinguishes_skin_only_clone():
    skin_clone = [
        {"id": "a", "layout": "split-cards", "style": "s1", "theme": "light"},
        {"id": "b", "layout": "split-cards", "style": "s2", "theme": "dark"},
        {"id": "c", "layout": "split-cards", "style": "s3", "theme": "light"},
    ]
    summary = diversity.archetype_summary(skin_clone)
    assert summary["distinct"] == 1
    assert summary["skin_only_clone"] is True

    spatial = [
        {"id": "a", "layout": "full-bleed-scrim"},
        {"id": "b", "layout": "poster-cards"},
        {"id": "c", "layout": "split-framed"},
        {"id": "d", "layout": "bento-index"},
    ]
    summary = diversity.archetype_summary(spatial)
    assert summary["distinct"] >= 3
    assert summary["skin_only_clone"] is False


def test_plan_skip_llm_spreads_distinct_archetypes_not_skin_clones():
    profile = web_profile.WebProfile()
    variants = profile.plan(
        {"tones": ["편집"]},
        _spec(artwork_type="line_art", variant_cap=12),
        _styles(count=12),
    )
    summary = profile.plan_archetype_summary(variants, _styles(count=12))
    # line_art 정본 풀(5개)은 4개 아키타입(asymmetric-split·pedestal·bento·
    # editorial-overlap)을 확보한다 — 라운드로빈으로 cap이 작아도 대표된다.
    assert summary["distinct"] >= 4
    assert summary["skin_only_clone"] is False
    # 모든 변주가 전면 배경을 피한다.
    assert all(
        diversity.layout_archetype(v.get("layout")) != diversity.ARCHETYPE_FULL_BLEED
        for v in variants
    )
    # 모든 레이아웃이 정본 렌더 키다.
    assert {v.get("layout") for v in variants if v.get("layout")} <= set(
        web_profile.ARTWORK_COMPOSITIONS["line_art"]
    )


def test_round_robin_by_direction_keeps_each_archetype_under_tight_cap():
    profile = web_profile.WebProfile()
    variants = profile.plan(
        {"tones": ["편집"]},
        _spec(artwork_type="line_art", variant_cap=5),
        _styles(count=12),
    )
    # cap=5여도 4개 아키타입이 모두 대표된다(앞 방향이 cap을 독식하지 않는다).
    distinct = {diversity.layout_archetype(v.get("layout")) for v in variants} - {None}
    assert len(distinct) >= 4
    assert all(
        diversity.layout_archetype(v.get("layout")) != diversity.ARCHETYPE_FULL_BLEED
        for v in variants
    )


def test_assign_archetype_variety_breaks_duplicate_skeleton():
    # 같은 구도만 반복하는 방향들을 서로 다른 아키타입으로 흩뿌린다.
    directions = [
        {"title": f"d{i}", "description": "x", "composition": "split-framed"}
        for i in range(4)
    ]
    fixed = web_profile.assign_distinct_compositions(
        directions, artwork_type="dense_photo"
    )
    archetypes = {
        diversity.layout_archetype(web_profile.composition_layout(d["composition"]))
        for d in fixed
    }
    assert len(archetypes) >= 3


# ---------------------------------------------------------------------------
# render — 재료 힌트 전파(렌더러가 모르면 보내지 않는다)
# ---------------------------------------------------------------------------


def _recipe(tmp_path: Path) -> Path:
    import json

    recipe = tmp_path / "recipe.json"
    recipe.write_text(
        json.dumps(
            {
                "name": "route",
                "theme": "editorial",
                "canvas": {"width": 1200, "height": "auto"},
                "blocks": [
                    {"type": "header", "brand": "sonagi", "nav": []},
                    {
                        "type": "hero",
                        "title": "제목",
                        "body": "본문",
                        "eyebrow": "EYEBROW",
                        "cta": "읽기",
                        "illustration": "photo-a",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return recipe


def _ctx(tmp_path: Path, spec: dict, calls: list, *, assets_dir: Path = None):
    def fake_run(cmd):
        argv = [str(c) for c in cmd]
        calls.append(argv)
        out_dir = Path(argv[argv.index("--out") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "entry.svg").write_text("<svg></svg>", encoding="utf-8")
        (out_dir / "entry.manifest.json").write_text("{}", encoding="utf-8")
        return ""

    return profiles_base.ProfileContext(
        run_dir=tmp_path,
        out_root=tmp_path,
        assets_dir=assets_dir or (tmp_path / "assets"),
        catalog=tmp_path / "catalog.json",
        tokens=tmp_path / "tokens.json",
        run=fake_run,
        extra={"recipe": str(_recipe(tmp_path)), "spec": spec},
    )


def _variant(**overrides) -> dict:
    variant = {
        "id": "v1",
        "style": "editorial",
        "breakpoint": "desktop",
        "theme": "light",
        "direction_index": 0,
    }
    variant.update(overrides)
    return variant


def test_render_guards_line_art_full_bleed_layout(tmp_path):
    calls: list = []
    ctx = _ctx(tmp_path, {"artwork_type": "line_art"}, calls)
    rendered = web_profile.WebProfile().render(_variant(layout="full-bleed-scrim"), ctx)
    assert rendered is not None
    assert rendered["layout"] != "full-bleed-scrim"
    cmd = calls[0]
    layout_arg = cmd[cmd.index("--layout") + 1]
    assert layout_arg != "full-bleed-scrim"
    assert diversity.layout_archetype(layout_arg) != diversity.ARCHETYPE_FULL_BLEED


def test_render_does_not_send_unknown_artwork_flag(tmp_path):
    """렌더러가 `--artwork-type`을 모르면 CLI에 붙이지 않는다(하위 호환)."""
    calls: list = []
    ctx = _ctx(tmp_path, {"artwork_type": "dense_photo"}, calls)
    web_profile.WebProfile().render(_variant(layout="split-framed"), ctx)
    assert "--artwork-type" not in calls[0]
    # 렌더 결과 메타에는 재료가 남는다(소비처가 읽는다).
    rendered = web_profile.WebProfile().render(_variant(layout="split-framed"), ctx)
    assert rendered["artwork_type"] == "dense_photo"


def test_render_sends_artwork_flag_when_renderer_supports_it(tmp_path):
    assets = tmp_path / "assets"
    scripts = assets / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "render_recipe.py").write_text(
        'ap.add_argument("--artwork-type")\n', encoding="utf-8"
    )
    calls: list = []
    ctx = _ctx(tmp_path, {"artwork_type": "line_art"}, calls, assets_dir=assets)
    web_profile.WebProfile().render(_variant(layout="split-framed"), ctx)
    cmd = calls[0]
    assert "--artwork-type" in cmd
    assert cmd[cmd.index("--artwork-type") + 1] == "line_art"


def test_remote_render_receives_extra_artwork_args(tmp_path):
    from graphs.adapters import remote_assets

    out_dir = tmp_path / "out"
    calls: list = []

    def fake_run(argv, timeout=None):
        calls.append([str(a) for a in argv])
        if argv[0] == "rsync" and str(out_dir) in str(argv[-1]):
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "v1.svg").write_text("<svg></svg>", encoding="utf-8")
        return ""

    remote_assets.render(
        _recipe(tmp_path),
        "sonagi-blog",
        "desktop",
        layout="split-framed",
        extra_args=["--artwork-type", "line_art"],
        out_dir=out_dir,
        paths=remote_assets.RemotePaths(assets_dir=tmp_path),
        run=fake_run,
        sync=False,
        check_assets=False,
    )
    render_cmd = next(
        " ".join(call) for call in calls if "render_recipe.py" in " ".join(call)
    )
    assert "--artwork-type" in render_cmd
    assert "line_art" in render_cmd


# ---------------------------------------------------------------------------
# entry_pack 그래프 --skip-llm 통합 (방향 → 계획 → 아키타입)
# ---------------------------------------------------------------------------


def test_entry_pack_skip_llm_line_art_directions_avoid_full_bleed():
    from graphs import entry_pack_graph as mod

    state = {
        "brief": "선화 컨셉 브랜드 — 차분한",
        "spec": {
            "skip_llm": True,
            "artwork_type": "line_art",
            "variant_cap": 8,
            "breakpoints": ["desktop"],
            "themes": ["light"],
            "seed": "graph-line",
        },
        "ir": {"tones": ["차분"], "media": "web", "purpose": "선화 브랜드"},
    }
    result = mod.direction_node(state)
    assert result["status"] == "directions_fallback"
    assert len(result["directions"]) == web_profile.ARTWORK_DIRECTION_COUNT
    comps = [d["composition"] for d in result["directions"]]
    layouts = [web_profile.composition_layout(c) for c in comps]
    assert all(
        diversity.layout_archetype(layout) != diversity.ARCHETYPE_FULL_BLEED
        for layout in layouts
    )
    # 서로 다른 공간 아키타입 3개 이상.
    archetypes = {diversity.layout_archetype(layout) for layout in layouts}
    assert len(archetypes) >= 3


def test_entry_pack_variants_spread_archetypes_for_line_art(monkeypatch):
    from graphs import entry_pack_graph as mod

    def _registry(_assets_dir):
        return _styles(10)

    monkeypatch.setattr(mod.craft, "load_registry", _registry)
    state = {
        "brief": "선화 브랜드 — 차분한",
        "spec": {
            "skip_llm": True,
            "artwork_type": "line_art",
            "variant_cap": 10,
            "breakpoints": ["desktop"],
            "themes": ["light"],
            "seed": "graph-line-2",
        },
        "ir": {"tones": ["차분"], "media": "web", "purpose": "선화 브랜드"},
    }
    directions = mod.direction_node(state)["directions"]
    state["directions"] = directions
    variants = mod.variants_node(state)["variants"]
    assert variants
    # 모든 변주가 전면 배경을 피한다(라우팅 계약).
    assert all(
        diversity.layout_archetype(v.get("layout")) != diversity.ARCHETYPE_FULL_BLEED
        for v in variants
    )
    distinct = {diversity.layout_archetype(v.get("layout")) for v in variants} - {None}
    assert len(distinct) >= 4
    assert {v.get("layout") for v in variants if v.get("layout")} <= set(
        web_profile.ARTWORK_COMPOSITIONS["line_art"]
    )


# ---------------------------------------------------------------------------
# sonagi-assets 정본 레시피 키 정합성 (danio axes.json / render_recipe.py)
# ---------------------------------------------------------------------------


def test_artwork_composition_pools_match_assets_recipe_keys():
    """--skip-llm 풀이 sonagi-assets render_recipe.py가 렌더하는 키와 일치한다."""
    assert web_profile.ARTWORK_COMPOSITIONS["line_art"] == (
        "asymmetric-split-4-6",
        "gallery-pedestal",
        "modular-bento",
        "split-framed",
        "editorial-overlap",
    )
    assert web_profile.ARTWORK_COMPOSITIONS["dense_photo"] == (
        "full-bleed-scrim",
        "gallery-pedestal",
        "asymmetric-split-4-6",
        "modular-bento",
        "editorial-overlap",
    )
    # line_art 풀에는 전면 배경이 절대 없어야 한다.
    assert "full-bleed-scrim" not in web_profile.ARTWORK_COMPOSITIONS["line_art"]
    for layout in web_profile.ARTWORK_COMPOSITIONS["line_art"]:
        assert diversity.layout_archetype(layout) != diversity.ARCHETYPE_FULL_BLEED


def test_layout_archetype_mapping_matches_assets_schema():
    assert (
        diversity.layout_archetype("asymmetric-split-4-6")
        == diversity.ARCHETYPE_ASYMMETRIC_SPLIT
    )
    assert (
        diversity.layout_archetype("gallery-pedestal") == diversity.ARCHETYPE_PEDESTAL
    )
    assert diversity.layout_archetype("modular-bento") == diversity.ARCHETYPE_BENTO
    assert (
        diversity.layout_archetype("full-bleed-scrim") == diversity.ARCHETYPE_FULL_BLEED
    )
    assert (
        diversity.layout_archetype("split-framed")
        == diversity.ARCHETYPE_ASYMMETRIC_SPLIT
    )
    assert (
        diversity.layout_archetype("editorial-overlap")
        == diversity.ARCHETYPE_EDITORIAL_OVERLAP
    )
    # 기존 스타일 호환 키도 계속 유효하다.
    assert diversity.layout_archetype("poster-cards") == diversity.ARCHETYPE_PEDESTAL
    assert diversity.layout_archetype("bento-index") == diversity.ARCHETYPE_BENTO
    assert diversity.layout_archetype("center-cards") == diversity.ARCHETYPE_CENTER


def test_composition_layout_passes_canonical_keys_through_unfolded():
    """정본 키는 접히지 않고 그대로 렌더 레이아웃으로 나간다(1:1)."""
    assert (
        web_profile.composition_layout("asymmetric-split-4-6") == "asymmetric-split-4-6"
    )
    assert web_profile.composition_layout("gallery-pedestal") == "gallery-pedestal"
    assert web_profile.composition_layout("modular-bento") == "modular-bento"
    # 아키타입 이름도 정본 키로 매핑된다.
    assert web_profile.composition_layout("asymmetric-split") == "asymmetric-split-4-6"
    assert web_profile.composition_layout("pedestal") == "gallery-pedestal"
    assert web_profile.composition_layout("bento") == "modular-bento"


_ASSETS_GOLDEN = Path(
    "/home/ubuntu/orca/workspaces/sonagi-assets/danio/test_data/golden/illustrations/plate-raster.jpg"
)


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


@pytest.mark.skipif(
    not _safe_is_file(_ASSETS_GOLDEN), reason="sonagi-assets golden 미마운트"
)
def test_plate_raster_golden_classifies_as_line_art():
    """sonagi-assets 골든 plate-raster.jpg → line_art (자산 분류기와 동일)."""
    from graphs.taste import features

    assert features.classify_artwork_type(_ASSETS_GOLDEN) == "line_art"
    result = features.extract_features(_ASSETS_GOLDEN)
    assert result["artwork_type"] == "line_art"
    metrics = result["artwork_metrics"]
    # 근거 수치도 안정적이다(깨끗한 바탕 + 얇은 잉크 + 낮은 중간톤).
    assert metrics["near_paper_ratio"] > 0.9
    assert metrics["midtone_ratio"] < 0.1
