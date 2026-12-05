"""mindulle/sonagi-graph#145 — 방향 구도 기획 · 변주별 레이아웃 해방 테스트.

- `ConceptOutput`/폴백 방향의 구도 필드(하위 호환 포함)
- `WebProfile.plan()`이 spec.layouts 유무에 따라 구도를 바인딩/존중하는지
- `--raster-policy`/`--raster-soft-contrast`가 렌더 CLI(로컬·원격)까지 전파되는지
"""

from __future__ import annotations

import json
from pathlib import Path

from graphs.adapters import remote_assets
from graphs.profiles import base as profiles_base
from graphs.profiles import diversity
from graphs.profiles import web as web_profile
from graphs.profiles.base import ConceptDirection, ConceptOutput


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


def _spec(**overrides) -> dict:
    spec = {
        "seed": "unlock-145",
        "variant_cap": 8,
        "breakpoints": ["desktop"],
        "themes": ["light"],
    }
    spec.update(overrides)
    return spec


def _recipe(tmp_path: Path, illustration: str = "photo-a") -> Path:
    recipe = tmp_path / "recipe.json"
    recipe.write_text(
        json.dumps(
            {
                "name": "unlock",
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
                        "illustration": illustration,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return recipe


# ---------------------------------------------------------------------------
# 스키마 · 폴백
# ---------------------------------------------------------------------------


def test_concept_direction_composition_fields_are_optional():
    legacy = ConceptDirection(title="미니멀", description="설명")
    assert legacy.composition is None
    assert legacy.image_role is None
    assert legacy.scrim_mood is None

    out = ConceptOutput(
        directions=[
            {
                "title": "사진 히어로",
                "description": "풀블리드",
                "composition": "full-bleed-scrim",
                "image_role": "hero-atmosphere",
                "scrim_mood": "dark-vignette",
            }
        ]
    )
    assert out.directions[0].composition == "full-bleed-scrim"
    assert out.directions[0].image_role == "hero-atmosphere"
    assert out.directions[0].scrim_mood == "dark-vignette"


def test_fallback_direction_keeps_legacy_keys_and_cycles_compositions():
    ir = {"tones": ["차분"], "media": "web", "purpose": "차분한 랜딩"}

    legacy = web_profile.fallback_direction(ir)
    assert set(legacy) == {"title", "description", "motifs", "visual_language"}

    many = web_profile.fallback_directions(ir, 3)
    assert len(many) == 3
    assert len({d["composition"] for d in many}) == 3
    assert all(d["composition"] for d in many)


def test_assign_distinct_compositions_repairs_duplicate_llm_output():
    directions = [
        {"title": "A", "description": "a", "composition": "full-bleed-scrim"},
        {"title": "B", "description": "b", "composition": "full-bleed-scrim"},
        {"title": "C", "description": "c", "composition": "not-a-composition"},
    ]
    fixed = web_profile.assign_distinct_compositions(directions)
    compositions = [d["composition"] for d in fixed]
    assert compositions[0] == "full-bleed-scrim"
    assert len(set(compositions)) == 3
    assert all(c in web_profile.COMPOSITION_LAYOUTS for c in compositions)


def test_composition_layout_mapping_is_valid_axes_key():
    assert web_profile.composition_layout("split") == "split-cards"
    assert web_profile.composition_layout("asymmetric") == "asymmetric-list"
    assert web_profile.composition_layout("poster") == "poster-cards"
    assert web_profile.composition_layout("center") == "center-cards"
    assert web_profile.composition_layout("full-bleed-scrim") == "full-bleed-scrim"
    assert web_profile.composition_layout("unknown") is None


# ---------------------------------------------------------------------------
# WebProfile.plan — 구도 바인딩
# ---------------------------------------------------------------------------


def test_plan_binds_per_direction_composition_when_layouts_omitted():
    directions = [
        {
            "title": "A",
            "description": "사진 히어로",
            "composition": "full-bleed-scrim",
            "image_role": "hero-atmosphere",
            "scrim_mood": "dark-vignette",
        },
        {
            "title": "B",
            "description": "편집 오버랩",
            "composition": "editorial-overlap",
            "image_role": "focal-subject",
            "scrim_mood": "clean-card",
        },
    ]
    variants = web_profile.WebProfile().plan(
        {"directions": directions, "tones": ["편집"]},
        _spec(),
        [_style(1), _style(2)],
    )
    by_direction: dict = {}
    for variant in variants:
        by_direction.setdefault(variant["direction"], set()).add(variant["layout"])
    assert by_direction == {
        "A": {"full-bleed-scrim"},
        "B": {"editorial-overlap"},
    }
    # 서로 다른 구도가 실제로 다른 layout 키로 렌더된다.
    assert {v["layout"] for v in variants} == {"full-bleed-scrim", "editorial-overlap"}
    assert {v["image_role"] for v in variants} == {"hero-atmosphere", "focal-subject"}


def test_plan_assigns_distinct_default_compositions_for_multiple_directions():
    directions = [
        {"title": "A", "description": "a", "motifs": []},
        {"title": "B", "description": "b", "motifs": []},
    ]
    variants = web_profile.WebProfile().plan(
        {"directions": directions, "tones": ["편집"]}, _spec(), [_style(1), _style(2)]
    )
    by_direction: dict = {}
    for variant in variants:
        by_direction.setdefault(variant["direction"], set()).add(variant["layout"])
    assert by_direction["A"] == {"full-bleed-scrim"}
    assert by_direction["B"] == {"editorial-overlap"}


def test_plan_honors_explicit_layouts_over_direction_composition():
    directions = [
        {
            "title": "A",
            "description": "a",
            "composition": "full-bleed-scrim",
        }
    ]
    variants = web_profile.WebProfile().plan(
        {"directions": directions, "tones": ["편집"]},
        _spec(layouts=["poster-cards", "split-framed"]),
        [_style(1), _style(2)],
    )
    assert {v["layout"] for v in variants} == {"poster-cards", "split-framed"}
    assert all(v["layout"] != "full-bleed-scrim" for v in variants)


def test_plan_single_direction_without_composition_keeps_legacy_skeleton():
    directions = [{"title": "A", "description": "a", "motifs": []}]
    variants = web_profile.WebProfile().plan(
        {"directions": directions, "tones": ["편집"]}, _spec(), [_style(1)]
    )
    assert variants
    assert all("layout" not in variant for variant in variants)


def test_plan_hero_illustrations_vary_per_direction_and_pick_preserve():
    directions = [
        {"title": "A", "description": "a", "composition": "full-bleed-scrim"},
        {"title": "B", "description": "b", "composition": "editorial-overlap"},
    ]
    variants = web_profile.WebProfile().plan(
        {"directions": directions, "tones": ["편집"]},
        _spec(
            hero_illustrations=["photo-tea", "photo-leaf"],
            styles_per_direction=1,
            variant_cap=2,
        ),
        [_style(1), _style(2)],
    )
    picks = {v["direction"]: v["hero_illustration"] for v in variants}
    assert picks == {"A": "photo-tea", "B": "photo-leaf"}
    # 사진 자산은 다크에서도 보존이 기본이다.
    assert all(v["raster_policy"] == "preserve" for v in variants)


def test_diversity_preserves_distinct_compositions_for_same_style():
    style = _style(1)
    candidates = [
        {
            "id": "style-1-full-bleed-scrim-desktop-light",
            "style": "style-1",
            "style_id": "s1",
            "layout": "full-bleed-scrim",
            "composition": "full-bleed-scrim",
            "breakpoint": "desktop",
            "theme": "light",
        },
        {
            "id": "style-1-editorial-overlap-desktop-light",
            "style": "style-1",
            "style_id": "s1",
            "layout": "editorial-overlap",
            "composition": "editorial-overlap",
            "breakpoint": "desktop",
            "theme": "light",
        },
        {
            "id": "style-1-split-framed-desktop-light",
            "style": "style-1",
            "style_id": "s1",
            "layout": "split-framed",
            "composition": "split-framed",
            "breakpoint": "desktop",
            "theme": "light",
        },
    ]
    picked = diversity.select_diverse_variants(
        candidates,
        cap=3,
        style_lookup={"s1": style, "style-1": style},
        min_distance=0.25,
    )
    assert [p["layout"] for p in picked] == [
        "full-bleed-scrim",
        "editorial-overlap",
        "split-framed",
    ]


# ---------------------------------------------------------------------------
# render — raster CLI 전파
# ---------------------------------------------------------------------------


def _ctx(tmp_path: Path, extra: dict, calls: list) -> profiles_base.ProfileContext:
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
        assets_dir=tmp_path / "assets",
        catalog=tmp_path / "catalog.json",
        tokens=tmp_path / "tokens.json",
        run=fake_run,
        extra=extra,
    )


def _variant(**overrides) -> dict:
    variant = {
        "id": "v1",
        "style": "editorial",
        "breakpoint": "desktop",
        "theme": "light",
    }
    variant.update(overrides)
    return variant


def test_render_passes_raster_policy_and_soft_contrast_from_spec(tmp_path: Path):
    calls: list = []
    ctx = _ctx(
        tmp_path,
        {
            "recipe": str(_recipe(tmp_path)),
            "spec": {"raster_policy": "preserve", "raster_soft_contrast": 0.15},
        },
        calls,
    )
    rendered = web_profile.WebProfile().render(_variant(), ctx)
    assert rendered is not None
    cmd = calls[0]
    assert cmd[cmd.index("--raster-policy") + 1] == "preserve"
    assert cmd[cmd.index("--raster-soft-contrast") + 1] == "0.15"


def test_render_defaults_to_preserve_for_hero_atmosphere(tmp_path: Path):
    calls: list = []
    ctx = _ctx(tmp_path, {"recipe": str(_recipe(tmp_path)), "spec": {}}, calls)
    web_profile.WebProfile().render(_variant(image_role="hero-atmosphere"), ctx)
    cmd = calls[0]
    assert cmd[cmd.index("--raster-policy") + 1] == "preserve"
    assert "--raster-soft-contrast" not in cmd


def test_render_leaves_raster_flags_untouched_when_unset(tmp_path: Path):
    calls: list = []
    ctx = _ctx(tmp_path, {"recipe": str(_recipe(tmp_path))}, calls)
    web_profile.WebProfile().render(_variant(), ctx)
    assert "--raster-policy" not in calls[0]
    assert "--raster-soft-contrast" not in calls[0]


def test_render_uses_variant_recipe_when_hero_illustration_changes(tmp_path: Path):
    calls: list = []
    ctx = _ctx(tmp_path, {"recipe": str(_recipe(tmp_path))}, calls)
    web_profile.WebProfile().render(_variant(hero_illustration="photo-b"), ctx)
    cmd = calls[0]
    recipe_arg = Path(cmd[cmd.index("--recipe") + 1])
    assert recipe_arg.name == "recipe-v1.json"
    payload = json.loads(recipe_arg.read_text(encoding="utf-8"))
    hero = next(b for b in payload["blocks"] if b["type"] == "hero")
    assert hero["illustration"] == "photo-b"


def test_remote_assets_render_passes_raster_flags(tmp_path: Path):
    recipe = _recipe(tmp_path)
    out_dir = tmp_path / "out"
    calls: list = []

    def fake_run(argv, timeout=None):
        calls.append([str(a) for a in argv])
        if argv[0] == "rsync" and str(out_dir) in str(argv[-1]):
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "v1.svg").write_text("<svg></svg>", encoding="utf-8")
        return ""

    remote_assets.render(
        recipe,
        "sonagi-blog",
        "desktop",
        dark=True,
        layout="full-bleed-scrim",
        raster_policy="preserve",
        raster_soft_contrast=0.15,
        out_dir=out_dir,
        paths=remote_assets.RemotePaths(assets_dir=tmp_path),
        run=fake_run,
        sync=False,
        check_assets=False,
    )
    render_cmd = next(
        " ".join(call) for call in calls if "render_recipe.py" in " ".join(call)
    )
    assert "--layout full-bleed-scrim" in render_cmd
    assert "--raster-policy preserve" in render_cmd
    assert "--raster-soft-contrast 0.15" in render_cmd
    assert "--dark" in render_cmd
