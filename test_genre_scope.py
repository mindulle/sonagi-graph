"""표면 범위 계약 테스트 — genres.surface_scope/svg_scope + client-bespoke 규칙 (GRAPH-151).

검증 축:
1. 4장르 모두 `surface_scope`·`svg_scope`·`style_separation_rule`·`rights_policy`·
   `hybrid_preset`를 갖고 값이 계약 안에 있다.
2. 장르→화풍 프리셋 매핑이 요구대로다(b2b→b2b-tech-object 등, studio는 두 선택).
3. 검증기는 잘못된 값·장르↔프리셋 불일치·근거 없는 client-bespoke를 거부한다.
4. `client-bespoke` 표면에서만 하우스 토큰·내부 ID·로컬 경로·연락처·대형 일러스트
   SVG 규칙이 켜지고, 내부 표면에서는 0건이다(기존 동작 무변경).
5. AI 시연물 고지 규칙은 `rights_policy=ai_demo_disclosed`일 때만 켜진다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import graphs.design_critique_graph as graph_mod
from graphs.adapters import genres
from graphs.design_critique_rules import evaluate_ruleset_for_candidate

RULES_DIR = Path(graph_mod.DEFAULT_CONFIG_DIR) / "rules"

EXPECTED_PRESET = {
    "b2b-saas": "b2b-tech-object",
    "d2c-commerce": "d2c-product-studio",
    "package-print": "package-material",
    "studio-creative": "editorial-brand",
}


# --------------------------------------------------------------- 장르 계약


def test_all_genres_declare_scope_contract():
    for name in genres.list_recipes():
        recipe = genres.load_recipe(name)
        assert recipe.surface_scope in genres.VALID_SURFACE_SCOPES, name
        assert recipe.svg_scope in genres.VALID_SVG_SCOPES, name
        assert recipe.rights_policy in genres.VALID_RIGHTS_POLICIES, name
        assert recipe.hybrid_preset in genres.VALID_HYBRID_PRESETS, name
        assert recipe.style_separation_rule.strip(), name


def test_genre_hybrid_preset_mapping():
    for name, expected in EXPECTED_PRESET.items():
        assert genres.hybrid_preset_for(name) == expected
    # studio-creative는 브랜드 성격에 따라 care-interior도 허용한다.
    studio = genres.load_recipe("studio-creative")
    assert studio.hybrid_preset in ("editorial-brand", "care-interior")


def test_scope_summary_shape():
    summary = genres.scope_summary("studio-creative")
    assert summary["client_bespoke"] is True
    assert summary["rights_policy"] == "ai_demo_disclosed"
    assert genres.scope_summary("b2b-saas")["client_bespoke"] is False


def _rewrite_recipe(tmp_path: Path, name: str, mutate) -> Path:
    (tmp_path / "registry.json").write_text(
        json.dumps(
            {"version": 1, "recipes": [{"id": name, "file": f"{name}.json"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    data = json.loads((genres.CONFIG_DIR / f"{name}.json").read_text(encoding="utf-8"))
    mutate(data)
    (tmp_path / f"{name}.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    return tmp_path


def test_invalid_surface_scope_rejected(tmp_path):
    def mutate(data):
        data["surface_scope"] = "public-ish"

    root = _rewrite_recipe(tmp_path, "b2b-saas", mutate)
    with pytest.raises(genres.GenreError, match="surface_scope"):
        genres.load_recipe("b2b-saas", root)


def test_svg_scope_must_be_diagrams_only(tmp_path):
    def mutate(data):
        data["svg_scope"] = "free_illustration"

    root = _rewrite_recipe(tmp_path, "b2b-saas", mutate)
    with pytest.raises(genres.GenreError, match="svg_scope"):
        genres.load_recipe("b2b-saas", root)


def test_invalid_rights_policy_rejected(tmp_path):
    def mutate(data):
        data["rights_policy"] = "whatever"

    root = _rewrite_recipe(tmp_path, "b2b-saas", mutate)
    with pytest.raises(genres.GenreError, match="rights_policy"):
        genres.load_recipe("b2b-saas", root)


def test_hybrid_preset_must_match_genre(tmp_path):
    def mutate(data):
        # b2b-saas가 care-interior를 쓸 수는 없다.
        data["hybrid_preset"] = "care-interior"

    root = _rewrite_recipe(tmp_path, "b2b-saas", mutate)
    with pytest.raises(genres.GenreError, match="hybrid_preset"):
        genres.load_recipe("b2b-saas", root)


def test_client_bespoke_needs_style_separation_rule(tmp_path):
    def mutate(data):
        data["surface_scope"] = "client-bespoke"
        data["style_separation_rule"] = "   "

    root = _rewrite_recipe(tmp_path, "d2c-commerce", mutate)
    with pytest.raises(genres.GenreError, match="style_separation_rule"):
        genres.load_recipe("d2c-commerce", root)


def test_scope_keys_optional_for_backward_compat(tmp_path):
    """계약 키가 없어도(기존 레시피) 로드는 통과하고 기본값으로 채운다."""

    def mutate(data):
        for key in genres.SCOPE_KEYS:
            data.pop(key, None)

    root = _rewrite_recipe(tmp_path, "b2b-saas", mutate)
    recipe = genres.load_recipe("b2b-saas", root)
    assert recipe.surface_scope == "internal"
    assert recipe.svg_scope == "diagrams_and_icons_only"
    assert recipe.rights_policy == "client_assets_only"
    # 기본 매핑으로 화풍 프리셋이 채워진다.
    assert recipe.hybrid_preset == "b2b-tech-object"


# ------------------------------------------------------ client-bespoke 규칙


LEAKY_CANDIDATE = {
    "id": "A",
    "rights_policy": "ai_demo_disclosed",
    "source_files": {
        "app/globals.css": ":root{--mds-ink:#221f1a;--accent:#c96f55}",
        "app/page.tsx": (
            "// GRAPH-151 메모\n"
            "const contact = 'mailto:hi@mindulle.dev'\n"
            "export default function Page() { return <p>hi</p> }"
        ),
        "public/hero-illustration.svg": (
            '<svg viewBox="0 0 1200 800">'
            + "".join(f'<path d="M{i} {i}L{i + 12} {i + 8}"/>' for i in range(40))
            + "</svg>"
        ),
    },
}


def _scope_findings(scope: str, candidate=LEAKY_CANDIDATE):
    ruleset = graph_mod.load_ruleset("landing", RULES_DIR, surface_scope=scope)
    findings, _ = evaluate_ruleset_for_candidate(
        candidate, "candidate_a", ruleset, rules_dir=RULES_DIR
    )
    return {f["rule_id"] for f in findings if f["rule_id"].startswith("scope.")}


def test_internal_surface_has_no_scope_findings():
    assert _scope_findings("internal") == set()


def test_client_bespoke_detects_house_token_leak():
    found = _scope_findings("client-bespoke")
    assert "scope.house_token.leak" in found


def test_client_bespoke_detects_internal_id_and_contact_leaks():
    found = _scope_findings("client-bespoke")
    assert "scope.internal_id.leak" in found
    assert "scope.house_contact.leak" in found


def test_client_bespoke_detects_local_path_leak():
    candidate = {
        "id": "A",
        "source_files": {
            "app/deploy.json": '{"cwd": "/home/ubuntu/orca/workspaces/x"}'
        },
    }
    found = _scope_findings("client-bespoke", candidate)
    assert "scope.local_path.leak" in found


def test_client_bespoke_detects_oversized_illustration_svg():
    found = _scope_findings("client-bespoke")
    assert "scope.svg.illustration.oversize" in found


def test_small_diagram_svg_is_not_flagged():
    """도식(작은 노드 수) SVG는 히어로 대형 일러스트가 아니므로 통과한다."""
    diagram = (
        '<svg viewBox="0 0 1200 800">'
        '<rect x="10" y="10" width="100" height="60"/>'
        '<rect x="300" y="10" width="100" height="60"/>'
        '<path d="M110 40 L300 40"/>'
        "</svg>"
    )
    candidate = {"id": "A", "source_files": {"public/flow.svg": diagram}}
    assert "scope.svg.illustration.oversize" not in _scope_findings(
        "client-bespoke", candidate
    )


def test_ai_disclosure_rule_only_when_ai_demo():
    candidate = {
        "id": "A",
        "rights_policy": "ai_demo_disclosed",
        "source_files": {"app/page.tsx": "export default () => <p>공간 안내</p>"},
    }
    # 고지 문구가 없으면 발견.
    assert "scope.ai_disclosure.present" in _scope_findings("client-bespoke", candidate)

    # 고지 문구가 있으면 통과.
    told = {
        "id": "A",
        "rights_policy": "ai_demo_disclosed",
        "source_files": {
            "app/page.tsx": "<p>공간 이미지는 시연용 생성 이미지입니다.</p>"
        },
    }
    assert "scope.ai_disclosure.present" not in _scope_findings("client-bespoke", told)


def test_scope_resolved_from_genre_state():
    """`resolve_surface_scope`가 genre 계약의 surface_scope를 읽는다(장르 없으면 internal)."""
    assert (
        graph_mod.resolve_surface_scope({"genre": "studio-creative"})
        == "client-bespoke"
    )
    assert graph_mod.resolve_surface_scope({"genre": "b2b-saas"}) == "internal"
    assert graph_mod.resolve_surface_scope({}) == "internal"
    # 명시 surface_scope가 장르보다 우선한다.
    assert (
        graph_mod.resolve_surface_scope(
            {"genre": "b2b-saas", "surface_scope": "client-bespoke"}
        )
        == "client-bespoke"
    )


def test_scope_rules_not_applied_to_clean_bespoke_candidate():
    clean = {
        "id": "A",
        "rights_policy": "client_assets_only",
        "source_files": {
            "app/globals.css": ":root{--ink:#2a241f;--forest:#2f483b}",
            "app/page.tsx": "export default () => <main><h1>상담 안내</h1></main>",
        },
    }
    assert _scope_findings("client-bespoke", clean) == set()
