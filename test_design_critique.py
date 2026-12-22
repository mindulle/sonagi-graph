"""DesignCritiqueGraph 단위 테스트 — LLM 호출은 스텁으로 대체한다.

검증 항목:
1. 스키마 및 출력 JSON에 숫자 점수/평점 필드가 전혀 없다.
2. 공통 4축(brief_fit, concept_logic, form_craft, distinctiveness)이 적용되고 레이아웃 축은 없다.
3. 자산별 축 팩(logo/landing/print/미등록)과 JSON 룰셋이 분리 로드된다.
4. 재료(Class101 인덱스)가 없거나 비어 있어도 최소 입력으로 끝까지 돈다.
5. 축 간 판정이 갈리면 NEEDS_HUMAN으로 떨어진다 (axis_divergence).
6. A/B 자리를 바꿔 재판정한 결론이 뒤집히면(축 다수가 흔들리면) NEEDS_HUMAN으로 떨어진다 (swap_flip_threshold).
   축 소수(전체의 1/3 이하)만 흔들리면 나머지 축의 다수 판정을 유지한다 (majority_with_axis_flips).
7. 모델·프롬프트·경로 설정을 교체할 수 있다.
8. 규칙 위반 후보를 게이트로 떨어뜨리지 않고 판정 층까지 전달한다.
"""

import json
import pytest
from langchain_core.runnables import RunnableLambda

from graphs import design_critique_graph as mod
from graphs.design_critique_graph import (
    AxisJudgementOutput,
    CritiqueFinding,
    CORE_AXIS_IDS,
)


def _extract_axis_id(prompt_value) -> str:
    text = (
        prompt_value.to_string()
        if hasattr(prompt_value, "to_string")
        else str(prompt_value)
    )
    for ax in (
        "brief_fit",
        "concept_logic",
        "form_craft",
        "distinctiveness",
        "logotype",
        "small_scale_legibility",
        "system_extension",
        "copy_hierarchy",
        "states",
        "cta",
    ):
        if f"[{ax}]" in text:
            return ax
    return "unknown"


def _is_swapped_call(prompt_value) -> bool:
    text = (
        prompt_value.to_string()
        if hasattr(prompt_value, "to_string")
        else str(prompt_value)
    )
    marker_a = "[A] 후보:\n"
    marker_b = "\n\n[B] 후보:"
    idx_a = text.find(marker_a)
    if idx_a == -1:
        return False
    start = idx_a + len(marker_a)
    idx_b = text.find(marker_b, start)
    section_a = text[start:idx_b] if idx_b != -1 else text[start:]
    return '"id": "B"' in section_a or '"name": "B"' in section_a


class _StubCritiqueLLM:
    def __init__(self, resolver):
        self.resolver = resolver

    def with_structured_output(self, schema):
        assert schema is AxisJudgementOutput

        def _call(prompt_value):
            axis_id = _extract_axis_id(prompt_value)
            swapped = _is_swapped_call(prompt_value)
            winner, findings = self.resolver(axis_id, swapped, prompt_value)
            return AxisJudgementOutput(
                winner=winner,
                rationale=f"{axis_id} ({'swapped' if swapped else 'forward'}) -> {winner}",
                findings=findings,
            )

        return RunnableLambda(_call)


@pytest.fixture
def install_stub(monkeypatch):
    captured = {"calls": []}

    def _install(resolver):
        def _fake_get_llm(model_name=None, temperature=0.1, timeout=45):
            captured["calls"].append(
                {
                    "model_name": model_name,
                    "temperature": temperature,
                    "timeout": timeout,
                }
            )
            return _StubCritiqueLLM(resolver)

        monkeypatch.setattr(mod, "get_llm", _fake_get_llm)
        return captured

    return _install


def _assert_no_numeric_scores(obj, path="root"):
    forbidden_keys = {"score", "scores", "rating", "ratings", "points", "total_score"}
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert k.lower() not in forbidden_keys, (
                f"Forbidden score field at {path}.{k}"
            )
            _assert_no_numeric_scores(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _assert_no_numeric_scores(item, f"{path}[{i}]")


def test_schema_has_no_score_fields():
    assert "score" not in AxisJudgementOutput.model_fields
    assert "score" not in CritiqueFinding.model_fields
    assert set(CritiqueFinding.model_fields.keys()) == {"severity", "location", "fix"}


def test_minimal_input_empty_materials_completes(install_stub):
    def resolver(axis_id, swapped, _pv):
        winner = "B" if swapped else "A"
        return winner, [
            CritiqueFinding(
                severity="minor",
                location=f"candidate_b:{axis_id}",
                fix="대비를 조금 더 선명하게 정리하세요.",
            )
        ]

    install_stub(resolver)
    result = mod.graph.invoke(
        {
            "brief": "차분한 스튜디오 브랜드",
            "asset_type": "unknown_type",
            "candidate_a": {"id": "A"},
            "candidate_b": {"id": "B"},
        }
    )

    out = result["output"]
    _assert_no_numeric_scores(out)
    assert result["materials"] == []
    assert [ax["id"] for ax in result["active_axes"]] == list(CORE_AXIS_IDS)
    assert "layout" not in [ax["id"] for ax in result["active_axes"]]
    assert out["verdict"] == "A"
    assert out["verdict_reason"] == "consensus"
    assert out["swap_consistent"] is True
    assert len(out["findings"]) == 4


def test_axis_divergence_triggers_needs_human(install_stub):
    """축 간 판정이 갈릴 때(A vs B) NEEDS_HUMAN으로 떨어지는 경로를 검증한다."""

    def resolver(axis_id, swapped, _pv):
        if axis_id == "concept_logic":
            # 이 축만 일관되게 B를 선택 (정방향 B, 역방향 A -> 원래 B)
            winner = "A" if swapped else "B"
        else:
            # 나머지 축은 일관되게 A를 선택 (정방향 A, 역방향 B -> 원래 A)
            winner = "B" if swapped else "A"
        return winner, []

    install_stub(resolver)
    result = mod.graph.invoke(
        {
            "brief": "로고 리뉴얼",
            "asset_type": "logo",
            "candidate_a": {"id": "A", "format": "svg"},
            "candidate_b": {"id": "B", "format": "svg"},
        }
    )

    out = result["output"]
    _assert_no_numeric_scores(out)
    assert out["swap_consistent"] is True
    assert out["verdict"] == "NEEDS_HUMAN"
    assert out["verdict_reason"] == "axis_divergence"


def test_ab_swap_reversal_triggers_needs_human(install_stub):
    """모든 축이 위치 편향으로 뒤집히면(허용치 초과) NEEDS_HUMAN이 된다."""

    def resolver(_axis_id, _swapped, _pv):
        # 자리를 바꿔도 무조건 첫 번째 슬롯("A")을 고르는 위치 편향 모델
        return "A", []

    install_stub(resolver)
    result = mod.graph.invoke(
        {
            "brief": "랜딩 페이지",
            "asset_type": "landing",
            "candidate_a": {"id": "A"},
            "candidate_b": {"id": "B"},
        }
    )

    out = result["output"]
    assert out["forward_verdict"] == "A"
    assert out["swapped_verdict_mapped"] == "B"
    assert out["swap_consistent"] is False
    assert len(out["axis_swap_flips"]) > out["allowed_axis_flips"]
    assert out["verdict"] == "NEEDS_HUMAN"
    assert out["verdict_reason"] == "swap_flip_threshold"


def test_minority_axis_flip_keeps_pair_verdict(install_stub):
    """7축 중 1축만 흔들리면 페어 판정은 유지하고, 흔들린 축만 기권으로 남긴다."""

    def resolver(axis_id, swapped, _pv):
        # logotype 축만 자리 순서에 따라 답이 바뀐다(정방향 A, 역방향 A -> 원래 B)
        if axis_id == "logotype":
            return "A", []
        return ("B" if swapped else "A"), []

    install_stub(resolver)
    result = mod.graph.invoke(
        {
            "brief": "로고 리뉴얼",
            "asset_type": "logo",
            "candidate_a": {"id": "A"},
            "candidate_b": {"id": "B"},
        }
    )

    out = result["output"]
    assert out["axis_swap_flips"] == ["logotype"]
    assert out["allowed_axis_flips"] == mod.allowed_axis_flips(7)
    assert out["forward_verdict"] == "A"
    assert out["verdict"] == "A"
    assert out["verdict_reason"] == "majority_with_axis_flips"
    flipped = [ax for ax in out["axes"] if ax["axis_id"] == "logotype"][0]
    assert flipped["verdict"] == "NEEDS_HUMAN"


def test_axis_flip_threshold_triggers_needs_human(install_stub):
    """허용치(7축 중 2개)를 넘는 3개 축이 흔들리면 사람에게 넘긴다."""

    flaky = {"logotype", "distinctiveness", "system_extension"}

    def resolver(axis_id, swapped, _pv):
        if axis_id in flaky:
            return "A", []
        return ("B" if swapped else "A"), []

    install_stub(resolver)
    result = mod.graph.invoke(
        {
            "brief": "로고 리뉴얼",
            "asset_type": "logo",
            "candidate_a": {"id": "A"},
            "candidate_b": {"id": "B"},
        }
    )

    out = result["output"]
    assert sorted(out["axis_swap_flips"]) == sorted(flaky)
    assert out["allowed_axis_flips"] == 2
    assert out["verdict"] == "NEEDS_HUMAN"
    assert out["verdict_reason"] == "swap_flip_threshold"


def test_aggregate_axis_verdicts_treats_abstain_as_minority():
    """기권 축은 집계에서 빠지고, 남은 축이 한 방향이면 그 판정이 유지된다."""
    assert mod.aggregate_axis_verdicts(["A", "A", "NEEDS_HUMAN"]) == "A"
    assert mod.aggregate_axis_verdicts(["NEEDS_HUMAN"]) == "NEEDS_HUMAN"
    assert mod.aggregate_axis_verdicts(["A", "B"]) == "NEEDS_HUMAN"
    assert mod.aggregate_axis_verdicts(["TIE", "TIE"]) == "TIE"
    assert mod.allowed_axis_flips(7) == 2
    assert mod.allowed_axis_flips(4) == 1


def test_asset_packs_and_rules_without_gate_drop(install_stub):
    """logo 팩(4+3=7축)과 규칙 층 위반이 있어도 후보를 떨어뜨리지 않고 판정한다."""
    install_stub(lambda _ax, swapped, _pv: ("A" if swapped else "B", []))

    result = mod.graph.invoke(
        {
            "brief": "핀테크 로고",
            "asset_type": "logo",
            "candidate_a": {"id": "A", "format": "png", "min_size_px": 12},
            "candidate_b": {"id": "B", "format": "svg", "min_size_px": 24},
        }
    )

    axis_ids = [ax["id"] for ax in result["active_axes"]]
    assert axis_ids == [
        "brief_fit",
        "concept_logic",
        "form_craft",
        "distinctiveness",
        "logotype",
        "small_scale_legibility",
        "system_extension",
    ]
    assert len(result["rule_results"]["findings"]) == 2
    assert result["verdict"] == "B"


def test_print_asset_uses_rules_only_without_judgement_axes(install_stub):
    captured = install_stub(lambda _ax, _sw, _pv: ("TIE", []))

    result = mod.graph.invoke(
        {
            "brief": "명함 인쇄",
            "asset_type": "print",
            "candidate_a": {
                "id": "A",
                "bleed_mm": 3,
                "color_mode": "CMYK",
                "paper_weight_gsm": 300,
            },
            "candidate_b": {
                "id": "B",
                "bleed_mm": 0,
                "color_mode": "RGB",
                "paper_weight_gsm": 300,
            },
        }
    )

    assert result["pack_mode"] == "rules_only"
    assert result["active_axes"] == []
    assert captured["calls"] == []
    assert result["verdict"] == "A"
    assert any(f["location"] == "candidate_b:print_bleed" for f in result["findings"])
    assert any(f["location"] == "candidate_b:color_mode" for f in result["findings"])


def test_configurable_model_prompt_and_material_index(install_stub, tmp_path):
    mat_file = tmp_path / "materials.json"
    mat_file.write_text(
        json.dumps(
            [{"id": "m1", "tags": ["minimal"], "note": "여백 참고"}], ensure_ascii=False
        ),
        encoding="utf-8",
    )

    seen_prompts = []

    def resolver(_ax, swapped, pv):
        seen_prompts.append(pv.to_string())
        return ("B" if swapped else "A"), []

    captured = install_stub(resolver)

    result = mod.graph.invoke(
        {
            "brief": "미니멀 로고",
            "asset_type": "other",
            "tags": ["minimal"],
            "candidate_a": {"id": "A"},
            "candidate_b": {"id": "B"},
            "config": {
                "model_name": "custom-critique-model",
                "system_template": "CUSTOM_PROMPT [{axis_id}] {rubric}",
                "material_index_path": str(mat_file),
            },
        }
    )

    assert len(result["materials"]) == 1
    assert all(c["model_name"] == "custom-critique-model" for c in captured["calls"])
    assert any("CUSTOM_PROMPT" in p for p in seen_prompts)
    assert any("여백 참고" in p for p in seen_prompts)


def test_rules_schema_and_40_plus_executable_rules():
    """GRAPH-48: 실행 가능 규칙 40개 이상, checkable_by/exceptions 필수, severity_map.json 데이터화."""
    from pathlib import Path
    from graphs.design_critique_rules import (
        VALID_CHECKABLE_BY,
        VALID_RULE_KINDS,
        load_severity_map,
        normalize_rule_kind,
        resolve_severity,
    )

    rules_dir = Path(mod.DEFAULT_CONFIG_DIR) / "rules"
    sev_map = load_severity_map(rules_dir)
    assert sev_map["map"]["HIGH"] == "blocker"
    assert sev_map["map"]["MEDIUM"] == "major"
    assert sev_map["map"]["LOW"] == "minor"

    landing = json.loads((rules_dir / "landing.json").read_text(encoding="utf-8"))
    executable = [
        r for r in landing["rules"] if r.get("checkable_by") in ("grep", "ast", "token")
    ]
    assert len(executable) >= 40, (
        f"Expected >= 40 executable rules, got {len(executable)}"
    )

    for fname in ("landing.json", "logo.json", "print.json"):
        data = json.loads((rules_dir / fname).read_text(encoding="utf-8"))
        for rule in data["rules"]:
            assert normalize_rule_kind(rule) in VALID_RULE_KINDS
            assert rule.get("checkable_by") in VALID_CHECKABLE_BY
            assert isinstance(rule.get("exceptions"), list)
            for exc in rule["exceptions"]:
                assert "glob" in exc and "reason" in exc and "basis" in exc
            assert resolve_severity(rule, sev_map) in ("blocker", "major", "minor")


def test_backward_compat_attribute_rule_without_kind():
    """kind가 없는 기존 attribute 룰셋도 하위 호환되어 정상 평가된다."""
    from graphs.design_critique_rules import evaluate_ruleset_for_candidate

    legacy_ruleset = {
        "asset_type": "legacy",
        "rules": [
            {
                "id": "legacy_bleed",
                "field": "bleed_mm",
                "op": "gte",
                "value": 3,
                "when_present": False,
                "severity": "blocker",
                "location": "bleed",
                "fix": "도련 3mm 필요",
            }
        ],
    }
    findings, not_verified = evaluate_ruleset_for_candidate(
        {"id": "A", "bleed_mm": 1}, "candidate_a", legacy_ruleset
    )
    assert len(findings) == 1
    assert findings[0]["severity"] == "blocker"
    assert findings[0]["location"] == "candidate_a:bleed"
    assert not_verified == []


def test_render_and_human_rules_separated_into_not_verified(install_stub):
    """render·human·copy 규칙은 실행하지 않고 not_verified로 분리하며 findings에 넣지 않는다."""
    install_stub(lambda _ax, swapped, _pv: ("A" if swapped else "B", []))

    result = mod.graph.invoke(
        {
            "brief": "랜딩 리뷰",
            "asset_type": "landing",
            "candidate_a": {
                "id": "A",
                "source_files": {"app/page.tsx": "<main><h1>Hello</h1></main>"},
            },
            "candidate_b": {
                "id": "B",
                "source_files": {"app/page.tsx": "<main><h1>World</h1></main>"},
            },
        }
    )

    out = result["output"]
    _assert_no_numeric_scores(out)
    not_verified = out["rules"]["not_verified"]
    assert len(not_verified) > 0
    assert all(
        item["checkable_by"] in ("render", "human", "copy") for item in not_verified
    )
    # 카피 입력이 없으면 copy 규칙도 발견이 아니라 not_verified로 남는다.
    copy_unverified = [i for i in not_verified if i["checkable_by"] == "copy"]
    assert copy_unverified
    assert all(i["reason"] == "no_copy_input" for i in copy_unverified)
    finding_locs = [f["location"] for f in out["rules"]["findings"]]
    assert not any("render." in loc or "human." in loc for loc in finding_locs)


def test_source_rules_grep_ast_token_and_exceptions(tmp_path):
    """grep/ast/token 규칙 평가와 exceptions(path glob) 면제 동작을 검증한다."""
    from pathlib import Path
    from graphs.design_critique_rules import evaluate_ruleset_for_candidate

    rules_dir = Path(mod.DEFAULT_CONFIG_DIR) / "rules"
    landing = json.loads((rules_dir / "landing.json").read_text(encoding="utf-8"))

    candidate = {
        "id": "A",
        "source_files": {
            "app/Bad.tsx": '<div onClick={() => {}} className="transition-all"></div>',
            "app/Exempted.test.tsx": '<div onClick={() => {}} className="transition-all"></div>',
            "app/icons/libraryIcons.tsx": '<svg><path fill="#ff0000" /></svg>',
            "app/icons/bad.svg": '<svg><path fill="#123456" /></svg>',
            "app/tokens/theme.css": ":root { --accent: oklch(65% 0.2 250); --error: oklch(60% 0.2 255); --text: #777777; --bg: #888888; }",
        },
    }

    findings, not_verified = evaluate_ruleset_for_candidate(
        candidate, "candidate_a", landing, rules_dir=rules_dir
    )
    locs = [f["location"] for f in findings]
    rule_ids = {f.get("rule_id") for f in findings}

    assert "a11y.click.div" in rule_ids
    assert "motion.transition.all" in rule_ids
    assert "ui.svg.hardcoded.ast" in rule_ids
    assert "ui.svg.viewbox.ast" in rule_ids
    assert "color.token.oklch.hue_collision" in rule_ids
    assert "color.token.contrast.aa" in rule_ids

    # exceptions에 걸린 파일은 발견을 만들지 않는다.
    assert not any("Exempted.test.tsx" in loc for loc in locs)
    assert not any("libraryIcons.tsx" in loc for loc in locs)
    # dom_audit이 없으면 render 23개 + human 6개 = 29개 규칙이 not_verified로 분리된다.
    assert {item["checkable_by"] for item in not_verified} == {"render", "human"}
    assert len(not_verified) == 29
    render_unverified = [i for i in not_verified if i["checkable_by"] == "render"]
    assert all(
        i["reason"]
        in {
            "requires_render_or_human_verification",
            "not_measured_in_dom_audit",
            "requires_webgl_profile",
            "unsupported_render_check",
        }
        for i in render_unverified
    )


def test_no_subprocess_in_design_critique():
    """subprocess 0 원칙: design_critique_graph와 design_critique_rules는 subprocess를 import하지 않는다."""
    from pathlib import Path
    from graphs.design_critique_rules import evaluate_ruleset_for_candidate

    root = Path(__file__).resolve().parent
    ruleset = {
        "asset_type": "py_check",
        "rules": [
            {
                "id": "no_subprocess",
                "kind": "source",
                "checkable_by": "ast",
                "ast_check": "no_subprocess",
                "path_globs": ["**/*.py"],
                "severity": "blocker",
                "fix": "subprocess 사용 금지",
                "exceptions": [],
            }
        ],
    }
    files = {
        "graphs/design_critique_graph.py": (
            root / "graphs" / "design_critique_graph.py"
        ).read_text(encoding="utf-8"),
        "graphs/design_critique_rules.py": (
            root / "graphs" / "design_critique_rules.py"
        ).read_text(encoding="utf-8"),
    }
    findings, _ = evaluate_ruleset_for_candidate(
        {"id": "repo", "source_files": files}, "repo", ruleset
    )
    assert findings == []


def test_false_positive_tuning_autofocus_and_stop_propagation():
    """오탐 보강: TS autoFocus?: boolean 타입 선언과 stopPropagation 래퍼 div는 발견하지 않는다."""
    from pathlib import Path
    from graphs.design_critique_rules import evaluate_ruleset_for_candidate

    rules_dir = Path(mod.DEFAULT_CONFIG_DIR) / "rules"
    landing = json.loads((rules_dir / "landing.json").read_text(encoding="utf-8"))
    candidate = {
        "id": "A",
        "source_files": {
            "components/SearchBar.tsx": "type Props = { autoFocus?: boolean; };\nexport function SearchBar({ autoFocus }: Props) { return <input autoFocus={false} />; }",
            "components/Row.tsx": '<div onClick={(e) => e.stopPropagation()}><button type="button">Copy</button></div>',
        },
    }
    findings, _ = evaluate_ruleset_for_candidate(
        candidate, "candidate_a", landing, rules_dir=rules_dir
    )
    rule_ids = {f.get("rule_id") for f in findings}
    assert "a11y.autofocus.prop" not in rule_ids
    assert "a11y.click.div" not in rule_ids


def test_false_positive_tuning_graph_50_four_cases():
    """GRAPH-50 오탐 4종 정리 및 정상 탐지 2건 유지 회귀 테스트."""
    from pathlib import Path
    from graphs.design_critique_rules import evaluate_ruleset_for_candidate

    rules_dir = Path(mod.DEFAULT_CONFIG_DIR) / "rules"
    landing = json.loads((rules_dir / "landing.json").read_text(encoding="utf-8"))

    candidate = {
        "id": "A",
        "source_files": {
            # 1) Next.js 템플릿 자산은 제외, 커스텀 SVG는 유지
            "public/file.svg": '<svg><path fill="#666" /></svg>',
            "public/globe.svg": '<svg><path fill="#666" /></svg>',
            "public/next.svg": '<svg><path fill="#000" /></svg>',
            "public/vercel.svg": '<svg><path fill="#000" /></svg>',
            "public/window.svg": '<svg><path fill="#666" /></svg>',
            "public/custom-badge.svg": '<svg><path fill="#123456" /></svg>',
            # 2) type.allcaps.tracking: 인라인 letterSpacing 인식, 무자간은 유지
            "components/BacklinksSection.tsx": (
                "export const H = () => <h3 style={{\n"
                "  textTransform: 'uppercase',\n"
                "  letterSpacing: '0.05em',\n"
                "}}>Backlinks</h3>;"
            ),
            "components/WiredCopyNoteShape.tsx": (
                "export const N = () => <div style={{ fontSize: '10px', textTransform: 'uppercase' }}>NOTE</div>;"
            ),
            "components/ZeroTracking.tsx": (
                "export const Z = () => <div style={{ textTransform: 'uppercase', letterSpacing: '0' }}>ZERO</div>;"
            ),
            # 3) ui.hover.media_query: 색상/피드백 전용 hover 제외, 내용 노출(display) hover만 유지 (GRAPH-139)
            "app/globals.css": (
                "a:hover { color: var(--brand); }\n"
                ".link:hover,\n.prose a:hover {\n  color: #fff;\n  background-color: #1991b9;\n}\n"
                ".card:hover { transform: translateY(-2px); }\n"
                ".tip:hover .tip-body {\n  display: block;\n}\n"
            ),
            # 4) ui.icon.hardcoded: 데이터 상수 SVG 문자열 제외, JSX UI 아이콘 유지
            "src/AssetDrawer.tsx": (
                "const SAMPLES = [\n"
                '  { label: \'star\', svg: \'<svg viewBox="0 0 24 24" fill="#f59e0b"><path d="M0 0"/></svg>\' },\n'
                "];\n"
                'export const ChromeIcon = () => <svg viewBox="0 0 24 24" fill="#ef4444"><path d="M0 0"/></svg>;\n'
            ),
            # 정상 동작 유지: transition-all
            "components/ReadingProgress.tsx": (
                'export const Bar = () => <div className="h-1 transition-all duration-150" />;'
            ),
        },
    }

    findings, _ = evaluate_ruleset_for_candidate(
        candidate, "candidate_a", landing, rules_dir=rules_dir
    )
    locs = [f["location"] for f in findings]

    # 1) Next.js 템플릿 자산 5종 제외, 커스텀 SVG는 탐지
    for tmpl in ("file.svg", "globe.svg", "next.svg", "vercel.svg", "window.svg"):
        assert not any(f"public/{tmpl}" in loc for loc in locs), (
            f"{tmpl} should be excluded"
        )
    assert any("public/custom-badge.svg" in loc for loc in locs)

    # 2) 인라인 letterSpacing 면제, 무자간(WiredCopyNoteShape, ZeroTracking) 탐지
    assert not any("BacklinksSection.tsx" in loc for loc in locs)
    assert any(
        f.get("rule_id") == "type.allcaps.tracking"
        and "WiredCopyNoteShape.tsx" in f["location"]
        for f in findings
    )
    assert any(
        f.get("rule_id") == "type.allcaps.tracking"
        and "ZeroTracking.tsx" in f["location"]
        for f in findings
    )

    # 3) 색상/피드백 hover 제외, 내용 노출(display) hover만 탐지
    hover_locs = [
        f["location"] for f in findings if f.get("rule_id") == "ui.hover.media_query"
    ]
    assert len(hover_locs) == 1 and hover_locs[0].endswith("app/globals.css:8")

    # 4) 데이터 상수 SVG(2행) 제외, JSX UI 아이콘(4행)만 탐지
    icon_locs = [
        f["location"] for f in findings if f.get("rule_id") == "ui.icon.hardcoded"
    ]
    assert any(loc.endswith("src/AssetDrawer.tsx:4") for loc in icon_locs) and not any(
        "src/AssetDrawer.tsx:2" in loc for loc in icon_locs
    )

    # 정상 동작 유지: ReadingProgress.tsx transition-all
    assert any(
        f.get("rule_id") == "motion.transition.all"
        and "ReadingProgress.tsx" in f["location"]
        for f in findings
    )


# --------------------------------------------------------------------------- #
# GRAPH-139: 4대 오탐 유형 소거 + 정상 2건 유지 회귀
# --------------------------------------------------------------------------- #


def _landing_ruleset():
    from pathlib import Path

    rules_dir = Path(mod.DEFAULT_CONFIG_DIR) / "rules"
    landing = json.loads((rules_dir / "landing.json").read_text(encoding="utf-8"))
    return rules_dir, landing


def _eval(candidate, landing, rules_dir):
    from graphs.design_critique_rules import evaluate_ruleset_for_candidate

    findings, _ = evaluate_ruleset_for_candidate(
        candidate, "candidate_a", landing, rules_dir=rules_dir
    )
    return findings


def test_graph_139_framework_scaffold_excluded_even_without_scope_entry():
    """Next.js 스타터 자산은 룰셋 scope에 없어도 기본 제외된다(GRAPH-139 유형 1)."""
    rules_dir, landing = _landing_ruleset()
    # scope에서 public/*.svg 제외를 지워도 프로그램 기본값이 잡아야 한다.
    landing = dict(landing)
    landing["scope"] = {
        "exclude": [p for p in landing["scope"]["exclude"] if "/public/" not in p]
    }
    starters = {
        f"public/{name}.svg": '<svg viewBox="0 0 24 24"><path fill="#000" d="M0 0"/></svg>'
        for name in ("file", "globe", "next", "vercel", "window")
    }
    starters["public/custom-badge.svg"] = '<svg><path fill="#123456" d="M0 0"/></svg>'
    # 이름이 같아도 public/이 아니면 템플릿 자산이 아니다.
    starters["assets/logo/next.svg"] = '<svg><path fill="#000" d="M0 0"/></svg>'

    locs = [
        f["location"]
        for f in _eval({"id": "A", "source_files": starters}, landing, rules_dir)
    ]

    for name in ("file", "globe", "next", "vercel", "window"):
        assert not any(f"public/{name}.svg" in loc for loc in locs)
    assert any("public/custom-badge.svg" in loc for loc in locs)
    assert any("assets/logo/next.svg" in loc for loc in locs)


def test_graph_139_inline_letter_spacing_recognized():
    """인라인 letterSpacing/letter-spacing·스프레드 상수(양수)는 면제한다(GRAPH-139 유형 2)."""
    rules_dir, landing = _landing_ruleset()
    files = {
        # 직접 style 객체
        "components/Direct.tsx": (
            'export const D = () => <p className="uppercase" '
            "style={{ letterSpacing: '0.14em' }}>X</p>;"
        ),
        # 여러 줄에 걸친 style 객체
        "components/Multi.tsx": (
            "export const M = () => (\n"
            '  <div className="uppercase"\n'
            "    style={{\n"
            "      color: 'var(--c)',\n"
            "      letterSpacing: '0.05em',\n"
            "    }}>Y</div>\n"
            ");"
        ),
        # 스프레드 상수(MICRO 패턴)
        "components/Spread.tsx": (
            "const MICRO = { letterSpacing: '0.18em' };\n"
            'export const S = () => <div style={{ ...MICRO }} className="uppercase">Z</div>;'
        ),
        # 스프레드가 다른 상수를 다시 스프레드
        "components/Nested.tsx": (
            "const MICRO = { letterSpacing: '0.18em' };\n"
            "const RULE = { color: 'red', ...MICRO };\n"
            'export const N = () => <div style={RULE} className="uppercase">N</div>;'
        ),
        # CSS-ish letter-spacing
        "components/Css.tsx": (
            'export const C = () => <span className="uppercase" '
            "style={{ 'letter-spacing': '0.1em' }}>C</span>;"
        ),
    }
    findings = _eval({"id": "A", "source_files": files}, landing, rules_dir)
    tracking = [f for f in findings if f.get("rule_id") == "type.allcaps.tracking"]
    assert tracking == []


def test_graph_139_tracking_true_positive_and_zero_values_kept():
    """자간이 없거나 0이면 계속 발견한다(GRAPH-139 정상 동작 유지)."""
    rules_dir, landing = _landing_ruleset()
    files = {
        "components/WiredCopyNoteShape.tsx": (
            "export const N = () => <div style={{ fontSize: '10px', "
            "textTransform: 'uppercase' }}>NOTE</div>;"
        ),
        "components/Zero.tsx": (
            "const Z = { letterSpacing: '0' };\n"
            'export const ZC = () => <div style={{ ...Z }} className="uppercase">Z</div>;'
        ),
        "components/Normal.tsx": (
            'export const NR = () => <p className="uppercase" '
            "style={{ letterSpacing: 'normal' }}>N</p>;"
        ),
        "components/Negative.tsx": (
            'export const NG = () => <p className="uppercase" '
            "style={{ letterSpacing: '-0.02em' }}>N</p>;"
        ),
    }
    findings = _eval({"id": "A", "source_files": files}, landing, rules_dir)
    locs = [
        f["location"] for f in findings if f.get("rule_id") == "type.allcaps.tracking"
    ]
    assert any("WiredCopyNoteShape.tsx" in loc for loc in locs)
    assert any("Zero.tsx" in loc for loc in locs)
    assert any("Normal.tsx" in loc for loc in locs)
    assert any("Negative.tsx" in loc for loc in locs)


def test_graph_139_hover_color_and_feedback_exempt_disclosure_flagged():
    """색/피드백만 바꾸는 hover는 면제하고, 내용 노출 hover만 발견한다(GRAPH-139 유형 3)."""
    rules_dir, landing = _landing_ruleset()
    css = "\n".join(
        [
            "a:hover { color: var(--brand); }",  # 1: 색 전용 → 면제
            ".link:hover { text-decoration: underline; }",  # 2: 밑줄 → 면제
            ".btn:hover { background-color: red; opacity: .9; }",  # 3: 배경/불투명도 → 면제
            ".card:hover { transform: translateY(-2px); }",  # 4: 미세 이동 → 면제
            ".tip:hover .tip-body {",  # 5: 내용 노출 → 발견
            "  display: block;",
            "}",
            ".panel:hover > .panel-extra {",  # 8: visibility 노출 → 발견
            "  visibility: visible;",
            "}",
            ".acc:hover .acc-body {",  # 11: max-height 노출 → 발견
            "  max-height: 400px;",
            "}",
            ".meta:hover {",  # 14: grid-template → 발견
            "  grid-template-rows: 1fr;",
            "}",
        ]
    )
    findings = _eval(
        {"id": "A", "source_files": {"app/globals.css": css}}, landing, rules_dir
    )
    lines = {
        int(f["location"].rsplit(":", 1)[1])
        for f in findings
        if f.get("rule_id") == "ui.hover.media_query"
    }
    assert lines == {5, 8, 11, 14}


def test_graph_139_icon_data_svg_exempt_chrome_icon_flagged():
    """데이터 상수/템플릿 SVG는 면제하고, JSX UI 크롬 아이콘은 발견한다(GRAPH-139 유형 4)."""
    rules_dir, landing = _landing_ruleset()
    files = {
        # 단일행 문자열 데이터 SVG → 면제
        "src/Palette.tsx": (
            "const SAMPLES = [\n"
            "  { label: 'star', svg: '<svg viewBox=\"0 0 24 24\" "
            'fill="#f59e0b"><path d="M0 0"/></svg>\' },\n'
            "];\n"
        ),
        # 여러 줄 백틱 템플릿 데이터 SVG → 면제
        "src/AssetDrawer.tsx": (
            "const STICKERS = [\n"
            "  {\n"
            "    svg: `\n"
            '<svg viewBox="0 0 24 24" fill="#ef4444">\n'
            '  <path d="M0 0" />\n'
            "</svg>`,\n"
            "  },\n"
            "];\n"
        ),
        # JSX UI 크롬 아이콘 → 발견
        "src/Toolbar.tsx": (
            'export const T = () => <svg viewBox="0 0 24 24" '
            'fill="#ef4444"><path d="M0 0" /></svg>;'
        ),
        # JSX 자식 path에 하드코딩된 hex → 발견
        "src/Inner.tsx": (
            'export const I = () => <svg viewBox="0 0 24 24">'
            '<path fill="#123456" d="M0 0" /></svg>;'
        ),
    }
    findings = _eval({"id": "A", "source_files": files}, landing, rules_dir)
    locs = [f["location"] for f in findings if f.get("rule_id") == "ui.icon.hardcoded"]
    assert not any("Palette.tsx" in loc for loc in locs)
    assert not any("AssetDrawer.tsx" in loc for loc in locs)
    assert any("Toolbar.tsx" in loc for loc in locs)
    assert any("Inner.tsx" in loc for loc in locs)


def test_graph_139_preserved_true_positive_transition_all():
    """`transition-all` 폭 애니메이션은 계속 발견한다(정상 동작 유지)."""
    rules_dir, landing = _landing_ruleset()
    files = {
        "components/ReadingProgress.tsx": (
            'export const Bar = () => <div className="h-full w-full '
            "transition-all duration-150\" style={{ width: '10%' }} />;"
        ),
    }
    findings = _eval({"id": "A", "source_files": files}, landing, rules_dir)
    assert any(
        f.get("rule_id") == "motion.transition.all"
        and "ReadingProgress.tsx" in f["location"]
        for f in findings
    )


# --------------------------------------------------------------------------- #
# 비전 입력 (GRAPH-49): 후보 이미지는 라벨 붙은 블록으로, 경로는 텍스트에서 제거
# --------------------------------------------------------------------------- #


class _VisionCaptureLLM:
    """프롬프트 값을 그대로 모으는 스텁. 이미지 블록 검사용."""

    def __init__(self, sink):
        self.sink = sink

    def with_structured_output(self, schema):
        assert schema is AxisJudgementOutput

        def _call(prompt_value):
            self.sink.append(prompt_value)
            return AxisJudgementOutput(
                winner="TIE", rationale="vision stub", findings=[]
            )

        return RunnableLambda(_call)


def _install_vision_capture(monkeypatch):
    captured = []
    monkeypatch.setattr(
        mod,
        "get_llm",
        lambda model_name=None, temperature=0.1, timeout=45: _VisionCaptureLLM(
            captured
        ),
    )
    return captured


def _write_png(path, color):
    from PIL import Image

    Image.new("RGB", (24, 24), color).save(path)
    return path


def _human_content(prompt_value):
    messages = getattr(prompt_value, "messages", None) or []
    humans = [m for m in messages if getattr(m, "type", "") == "human"]
    assert humans, "human 메시지가 없습니다"
    return humans[-1].content


def _text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(
        block.get("text", "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _image_urls(content):
    if isinstance(content, str):
        return []
    return [
        block["image_url"]["url"]
        for block in content
        if isinstance(block, dict) and block.get("type") == "image_url"
    ]


def test_images_are_labeled_blocks_and_paths_are_stripped(tmp_path, monkeypatch):
    a_png = _write_png(tmp_path / "a.png", (200, 30, 30))
    b_png = _write_png(tmp_path / "b.png", (30, 30, 200))
    captured = _install_vision_capture(monkeypatch)

    result = mod.graph.invoke(
        {
            "brief": "비전 테스트",
            "asset_type": "unknown_type",
            "candidate_a": {"id": "A", "image": str(a_png)},
            "candidate_b": {"id": "B", "image": str(b_png)},
            "config": {"swap_check": False},
        }
    )

    assert result["output"]["verdict"] == "TIE"
    assert len(captured) == 4  # 4 core axes, swap off
    for prompt_value in captured:
        content = _human_content(prompt_value)
        assert isinstance(content, list)
        text = _text_of(content)
        assert str(a_png) not in text and "a.png" not in text
        assert str(b_png) not in text and "b.png" not in text
        assert '"image":' not in text
        urls = _image_urls(content)
        assert len(urls) == 2
        assert all(url.startswith("data:image/png;base64,") for url in urls)
        labels = [
            block["text"]
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        assert labels[-2:] == ["[A] 첨부 이미지 1", "[B] 첨부 이미지 1"]


def test_images_follow_candidate_when_slots_swap(tmp_path, monkeypatch):
    a_png = _write_png(tmp_path / "a.png", (255, 0, 0))
    b_png = _write_png(tmp_path / "b.png", (0, 0, 255))
    captured = _install_vision_capture(monkeypatch)

    mod.graph.invoke(
        {
            "brief": "스왑",
            "asset_type": "unknown_type",
            "candidate_a": {"id": "A", "image": str(a_png)},
            "candidate_b": {"id": "B", "image": str(b_png)},
        }
    )

    a_url = mod.resolve_image_url(str(a_png), tmp_path)
    b_url = mod.resolve_image_url(str(b_png), tmp_path)
    seen_swapped = 0
    for prompt_value in captured:
        content = _human_content(prompt_value)
        text = _text_of(content)
        urls = _image_urls(content)
        assert len(urls) == 2
        # 첫 슬롯(B)의 텍스트가 "id": "B"면 스왑 호출이다.
        swapped = '"id": "B"' in text.split("[B] 후보:")[0]
        if swapped:
            seen_swapped += 1
            assert urls[0] == b_url
            assert urls[1] == a_url
        else:
            assert urls[0] == a_url
            assert urls[1] == b_url
    assert seen_swapped == 4


def test_missing_image_yields_needs_human_with_reason(tmp_path, monkeypatch):
    _install_vision_capture(monkeypatch)
    result = mod.graph.invoke(
        {
            "brief": "없는 파일",
            "asset_type": "unknown_type",
            "candidate_a": {"id": "A", "image": str(tmp_path / "nope.png")},
            "candidate_b": {"id": "B"},
            "config": {"swap_check": False},
        }
    )

    assert result["verdict"] == "NEEDS_HUMAN"
    rationales = [ax["rationale"] for ax in result["output"]["axes"]]
    assert all("이미지 파일이 없습니다" in r for r in rationales)
    assert all(ax["verdict"] == "NEEDS_HUMAN" for ax in result["output"]["axes"])


def test_image_helper_rejects_svg_and_passes_data_uri(tmp_path):
    from graphs.design_critique_graph import CritiqueImageError

    svg = tmp_path / "mark.svg"
    svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    with pytest.raises(CritiqueImageError):
        mod.resolve_image_url(str(svg), tmp_path)

    data_uri = "data:image/png;base64,AAAA"
    assert mod.resolve_image_url(data_uri, tmp_path) == data_uri
    assert mod.resolve_image_url({"url": "https://example.com/a.png"}, tmp_path) == (
        "https://example.com/a.png"
    )


def test_text_only_candidates_keep_string_content(tmp_path, monkeypatch):
    captured = _install_vision_capture(monkeypatch)
    mod.graph.invoke(
        {
            "brief": "텍스트만",
            "asset_type": "unknown_type",
            "candidate_a": {"id": "A"},
            "candidate_b": {"id": "B"},
            "config": {"swap_check": False},
        }
    )
    assert captured
    assert all(isinstance(_human_content(pv), str) for pv in captured)


def test_too_many_images_returns_needs_human(tmp_path, monkeypatch):
    _install_vision_capture(monkeypatch)
    pngs = [str(_write_png(tmp_path / f"{i}.png", (i, 0, 0))) for i in range(5)]
    result = mod.graph.invoke(
        {
            "brief": "이미지 5장",
            "asset_type": "unknown_type",
            "candidate_a": {"id": "A", "images": pngs},
            "candidate_b": {"id": "B"},
            "config": {"swap_check": False},
        }
    )
    assert result["verdict"] == "NEEDS_HUMAN"
    assert any("넘습니다" in ax["rationale"] for ax in result["output"]["axes"])


# ---------------------------------------------------------------------------
# P3-lite AI 슬롭 결정론 규칙 (#160)
# ---------------------------------------------------------------------------

SLOP_RULE_IDS = {
    "writing.claim.unmeasured_stat",
    "layout.cards.repeated_three_column",
    "type.korean.measure",
    "palette.cliche.ai_default_terracotta",
    "chrome.eyebrow.overuse",
    "chrome.cta_arrow.overuse",
    "chrome.unmotivated_numbering",
}


def _rules_dir():
    from pathlib import Path

    return Path(mod.DEFAULT_CONFIG_DIR) / "rules"


def _slop_ruleset():
    return mod.load_ruleset("landing", _rules_dir())


def _slop_eval(candidate):
    from graphs.design_critique_rules import evaluate_ruleset_for_candidate

    return evaluate_ruleset_for_candidate(
        candidate, "candidate_a", _slop_ruleset(), rules_dir=_rules_dir()
    )


def _rule_findings(findings, rule_id):
    return [f for f in findings if f.get("rule_id") == rule_id]


def test_slop_ruleset_inherited_by_landing_without_blocker_promotion():
    """slop.json은 landing에 상속되고, 3개 규칙 모두 blocker로 승격되지 않는다."""
    from graphs.design_critique_rules import (
        VALID_CHECKABLE_BY,
        load_severity_map,
        resolve_severity,
    )

    rules_dir = _rules_dir()
    slop = json.loads((rules_dir / "slop.json").read_text(encoding="utf-8"))
    assert slop["asset_type"] == "landing"
    assert {r["id"] for r in slop["rules"]} == SLOP_RULE_IDS

    sev_map = load_severity_map(rules_dir)
    for rule in slop["rules"]:
        assert rule["checkable_by"] in VALID_CHECKABLE_BY
        assert isinstance(rule["exceptions"], list)
        assert resolve_severity(rule, sev_map) in ("major", "minor")

    landing = mod.load_ruleset("landing", rules_dir)
    assert landing.get("extends") == "slop"
    assert SLOP_RULE_IDS <= {r["id"] for r in landing["rules"]}

    # portfolio·client_bespoke도 landing 경유로 slop 규칙을 상속한다.
    for asset_type in ("portfolio", "client_bespoke"):
        ids = {r["id"] for r in mod.load_ruleset(asset_type, rules_dir)["rules"]}
        assert SLOP_RULE_IDS <= ids


def test_copy_rule_flags_ungrounded_percent_and_rating():
    findings, not_verified = _slop_eval(
        {"id": "A", "copy_text": "고객 만족도 98% 달성, 평점 5.0"}
    )
    copy_findings = _rule_findings(findings, "writing.claim.unmeasured_stat")
    assert len(copy_findings) == 2
    assert [f["location"] for f in copy_findings] == [
        "candidate_a:copy:unmeasured_stat:1",
        "candidate_a:copy:unmeasured_stat:2",
    ]
    assert all(f["severity"] == "major" for f in copy_findings)
    assert "writing.claim.unmeasured_stat" not in {i["rule_id"] for i in not_verified}


def test_copy_rule_flags_star_rating_and_korean_units():
    findings, _ = _slop_eval(
        {"id": "A", "copy_text": "★★★★★ 최고 평점, 누적 사용자 10만명 돌파"}
    )
    copy_findings = _rule_findings(findings, "writing.claim.unmeasured_stat")
    assert len(copy_findings) == 2
    fixes = " ".join(f["fix"] for f in copy_findings)
    assert "★★★★★" in fixes
    assert "10만" in fixes


@pytest.mark.parametrize(
    "text",
    [
        "2025년 1분기 설문 기준 만족도 98%",
        "출처: 내부 조사 누적 사용자 10만명",
        "3개월 기간 평균 평점 5.0",
        "as of 2025-01 측정 전환율 12%",
    ],
)
def test_copy_rule_accepts_grounded_stats(text):
    findings, _ = _slop_eval({"id": "A", "copy_text": text})
    assert _rule_findings(findings, "writing.claim.unmeasured_stat") == []


def test_copy_rule_uses_dom_audit_body_text_when_copy_text_absent():
    findings, not_verified = _slop_eval(
        {
            "id": "A",
            "dom_audit": {
                "entries": [
                    {"tag": "home-390", "bodyText": "재구매율 87%를 달성했습니다."}
                ]
            },
        }
    )
    copy_findings = _rule_findings(findings, "writing.claim.unmeasured_stat")
    assert len(copy_findings) == 1
    assert copy_findings[0]["location"] == "candidate_a:copy:unmeasured_stat:1"
    assert "writing.claim.unmeasured_stat" not in {i["rule_id"] for i in not_verified}


def test_copy_rule_without_input_is_not_verified():
    findings, not_verified = _slop_eval({"id": "A"})
    assert _rule_findings(findings, "writing.claim.unmeasured_stat") == []
    item = [i for i in not_verified if i["rule_id"] == "writing.claim.unmeasured_stat"]
    assert item
    assert item[0]["checkable_by"] == "copy"
    assert item[0]["reason"] == "no_copy_input"


def test_copy_text_takes_priority_over_dom_body_text():
    findings, _ = _slop_eval(
        {
            "id": "A",
            "copy_text": "2025년 설문 기준 만족도 98%",
            "dom_audit": {"entries": [{"tag": "home", "bodyText": "만족도 98%"}]},
        }
    )
    assert _rule_findings(findings, "writing.claim.unmeasured_stat") == []


def test_repeated_card_grid_flags_two_sections():
    findings, not_verified = _slop_eval(
        {
            "id": "A",
            "dom_audit": {
                "entries": [
                    {
                        "tag": "home-1440",
                        "repeatedCardGrids": [
                            {"signature": "h3+p", "cards": 3},
                            {"signature": "img+h3+p", "cards": 3},
                        ],
                    }
                ]
            },
        }
    )
    hits = _rule_findings(findings, "layout.cards.repeated_three_column")
    assert len(hits) == 1
    assert hits[0]["severity"] == "minor"
    assert "3열 카드 반복 섹션 2개" in hits[0]["fix"]
    assert "layout.cards.repeated_three_column" not in {
        i["rule_id"] for i in not_verified
    }


def test_repeated_card_grid_single_section_metric_passes():
    # AUDIT_JS는 1개 섹션만 있으면 빈 배열을 돌려준다 → 측정됐고 위반 없음.
    findings, not_verified = _slop_eval(
        {
            "id": "A",
            "dom_audit": {"entries": [{"tag": "home", "repeatedCardGrids": []}]},
        }
    )
    assert _rule_findings(findings, "layout.cards.repeated_three_column") == []
    assert "layout.cards.repeated_three_column" not in {
        i["rule_id"] for i in not_verified
    }


def test_repeated_card_grid_missing_metric_is_not_verified():
    findings, not_verified = _slop_eval(
        {"id": "A", "dom_audit": {"entries": [{"tag": "home"}]}}
    )
    assert _rule_findings(findings, "layout.cards.repeated_three_column") == []
    assert "layout.cards.repeated_three_column" in {i["rule_id"] for i in not_verified}


def test_korean_measure_flags_long_body_lines():
    findings, _ = _slop_eval(
        {
            "id": "A",
            "dom_audit": {
                "entries": [
                    {
                        "tag": "home-390",
                        "koreanMaxCharsPerLine": 41.2,
                        "koreanHeadingMaxLines": 2,
                    }
                ]
            },
        }
    )
    hits = _rule_findings(findings, "type.korean.measure")
    assert len(hits) == 1
    assert hits[0]["severity"] == "major"
    assert "41.2자/줄 > 34" in hits[0]["fix"]


def test_korean_measure_flags_long_headings():
    findings, _ = _slop_eval(
        {
            "id": "A",
            "dom_audit": {
                "entries": [
                    {
                        "tag": "home-390",
                        "koreanMaxCharsPerLine": 22.0,
                        "koreanHeadingMaxLines": 4,
                    }
                ]
            },
        }
    )
    hits = _rule_findings(findings, "type.korean.measure")
    assert len(hits) == 1
    assert "제목 최대 4줄 > 3" in hits[0]["fix"]


def test_korean_measure_short_lines_pass():
    findings, not_verified = _slop_eval(
        {
            "id": "A",
            "dom_audit": {
                "entries": [
                    {
                        "tag": "home-390",
                        "koreanMaxCharsPerLine": 24.0,
                        "koreanHeadingMaxLines": 2,
                    }
                ]
            },
        }
    )
    assert _rule_findings(findings, "type.korean.measure") == []
    assert "type.korean.measure" not in {i["rule_id"] for i in not_verified}


def test_korean_measure_missing_metrics_is_not_verified():
    findings, not_verified = _slop_eval(
        {
            "id": "A",
            "dom_audit": {
                "entries": [
                    {
                        "tag": "home-390",
                        "koreanMaxCharsPerLine": None,
                        "koreanHeadingMaxLines": None,
                    }
                ]
            },
        }
    )
    assert _rule_findings(findings, "type.korean.measure") == []
    assert "type.korean.measure" in {i["rule_id"] for i in not_verified}
