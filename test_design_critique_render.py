"""design_critique render 규칙 · portfolio/motion 팩 테스트 (Batch 3 / #140)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langchain_core.runnables import RunnableLambda

from graphs import design_critique_graph as graph_mod
from graphs.design_critique_graph import AxisJudgementOutput
from graphs.design_critique_rules import evaluate_ruleset_for_candidate

RULES_DIR = Path(graph_mod.DEFAULT_CONFIG_DIR) / "rules"
PACKS_DIR = Path(graph_mod.DEFAULT_CONFIG_DIR) / "packs"
LANDING = json.loads((RULES_DIR / "landing.json").read_text(encoding="utf-8"))


class _StubCritiqueLLM:
    """축 판정 LLM 스텁. resolver(axis_id, swapped) -> (winner, findings)."""

    def __init__(self, resolver):
        self.resolver = resolver

    def with_structured_output(self, schema):
        assert schema is AxisJudgementOutput

        def _call(prompt_value):
            text = (
                prompt_value.to_string()
                if hasattr(prompt_value, "to_string")
                else str(prompt_value)
            )
            axis_id = "unknown"
            for line in text.splitlines():
                if line.startswith("현재 판정 축: ["):
                    axis_id = line.split("[", 1)[1].split("]", 1)[0]
                    break
            marker_a = "[A] 후보:\n"
            marker_b = "\n\n[B] 후보:"
            idx_a = text.find(marker_a)
            swapped = False
            if idx_a != -1:
                start = idx_a + len(marker_a)
                idx_b = text.find(marker_b, start)
                section_a = text[start:idx_b] if idx_b != -1 else text[start:]
                swapped = '"id": "B"' in section_a
            winner, findings = self.resolver(axis_id, swapped)
            return AxisJudgementOutput(
                winner=winner,
                rationale=f"{axis_id} -> {winner}",
                findings=findings,
            )

        return RunnableLambda(_call)


@pytest.fixture
def install_stub(monkeypatch):
    captured = {"calls": []}

    def _install(resolver):
        def _fake_get_llm(model_name=None, temperature=0.1, timeout=45):
            captured["calls"].append({"model_name": model_name})
            return _StubCritiqueLLM(resolver)

        monkeypatch.setattr(graph_mod, "get_llm", _fake_get_llm)
        return captured

    return _install


def _eval(candidate, ruleset=LANDING, label="candidate_a"):
    return evaluate_ruleset_for_candidate(
        candidate, label, ruleset, rules_dir=RULES_DIR
    )


def _render_findings(findings):
    return {
        f["rule_id"]
        for f in findings
        if str(f.get("rule_id", "")).startswith("render.")
    }


def _unverified_rule_ids(not_verified):
    return {i["rule_id"] for i in not_verified}


# ---------------------------------------------------------------------------
# render 규칙: dom_audit 유무·지표 유무에 따른 분기
# ---------------------------------------------------------------------------


def test_render_rules_unverified_without_dom_audit():
    findings, not_verified = _eval({"id": "A"})
    assert _render_findings(findings) == set()
    unverified = _unverified_rule_ids(not_verified)
    assert "render.layout.horizontal_overflow" in unverified
    assert all(
        i["reason"] == "requires_render_or_human_verification"
        for i in not_verified
        if i["rule_id"].startswith("render.")
    )


def test_render_rules_pass_clean_dom_audit():
    dom_audit = {
        "profile": "dom_static",
        "entries": [
            {
                "tag": "home-1440",
                "route": "/",
                "overflow": False,
                "scrollWidth": 1440,
                "clientWidth": 1440,
                "consoleErrors": [],
                "pageErrors": [],
                "brokenImages": [],
                "fontsReady": True,
                "radiusChecked": True,
                "radiusMismatches": [],
                "koreanWordBreakOk": True,
                "koreanKeepAllMissing": [],
                "smallTargetsCount": 0,
                "smallTextCount": 0,
                "overlaps": [],
                "duplicateH1": False,
                "h1Count": 1,
                "internalLeaks": [],
                "clippingDetected": False,
                "endStateHeadingOpacityOk": None,
                "stepperSyncOk": None,
                "scrimContrastOk": None,
                "koChromePurityOk": None,
                "smallTextSamples": [],
                "smallTargets": [],
                "motionStateOnlyViolations": [],
            }
        ],
        "cross_route_parity": {"consistent": True, "deltas": []},
    }
    findings, not_verified = _eval({"id": "A", "dom_audit": dom_audit})
    # 깨끗한 감사에는 render 발견이 없다.
    assert _render_findings(findings) == set()
    # 측정된 규칙은 not_verified에 남지 않는다.
    unverified = _unverified_rule_ids(not_verified)
    assert "render.layout.horizontal_overflow" not in unverified
    assert "render.runtime.console_errors" not in unverified
    assert "render.media.broken_images" not in unverified
    # 측정 안 된(null) 지표는 여전히 not_verified다.
    assert "render.scroll.end_state_opacity" in unverified
    assert "render.contrast.translucent_bg" in unverified
    assert "render.i18n.ko_chrome_purity" in unverified
    # webgl 전용 규칙도 이 프로필에서는 not_verified.
    assert "render.webgl.blank_canvas" in unverified


def test_render_rules_emit_findings_for_violations():
    dom_audit = {
        "profile": "dom_static",
        "entries": [
            {
                "tag": "home-390",
                "route": "/",
                "overflow": True,
                "scrollWidth": 480,
                "clientWidth": 390,
                "consoleErrors": ["TypeError: x"],
                "pageErrors": ["boom"],
                "brokenImages": [{"src": "a.png", "alt": ""}],
                "fontsReady": False,
                "radiusChecked": True,
                "radiusMismatches": [{"tag": "BUTTON", "expectedPx": 4, "actualPx": 2}],
                "koreanWordBreakOk": False,
                "koreanKeepAllMissing": [{"tag": "P", "text": "어절 중간 줄바꿈"}],
                "smallTargetsCount": 3,
                "smallTextCount": 2,
                "overlaps": [{"a": "x", "b": "y", "ix": 9, "iy": 5}],
                "duplicateH1": True,
                "h1Count": 2,
                "internalLeaks": [{"pattern": "GRAPH-\\d+", "match": "GRAPH-140"}],
                "clippingDetected": True,
                "motionStateOnlyViolations": [{"kind": "hidden_end_state_heading"}],
            }
        ],
        "cross_route_parity": {
            "consistent": False,
            "deltas": [{"route": "/about", "diffs": {"headerHeight": {}}}],
        },
    }
    findings, _ = _eval({"id": "A", "dom_audit": dom_audit})
    render_ids = _render_findings(findings)
    for rule in (
        "render.layout.horizontal_overflow",
        "render.runtime.console_errors",
        "render.media.broken_images",
        "render.fonts.not_ready",
        "render.css.radius_parity",
        "render.type.korean_keep_all",
        "render.a11y.tap_target_size",
        "render.type.micro_text",
        "render.layout.text_overlap",
        "render.a11y.duplicate_h1",
        "render.content.internal_leak",
        "render.layout.viewport_clipping",
        "render.parity.cross_route",
    ):
        assert rule in render_ids, rule


def test_render_findings_carry_tag_and_fix():
    dom_audit = {
        "profile": "dom_static",
        "entries": [
            {
                "tag": "home-390",
                "route": "/",
                "overflow": True,
                "scrollWidth": 999,
                "clientWidth": 390,
            }
        ],
    }
    findings, _ = _eval({"id": "A", "dom_audit": dom_audit})
    target = [
        f for f in findings if f["rule_id"] == "render.layout.horizontal_overflow"
    ]
    assert target
    f = target[0]
    assert "home-390" in f["location"]
    assert "scrollWidth=999" in f["fix"]
    assert f["severity"] in ("blocker", "major", "minor")


def test_render_rule_not_measured_when_metric_absent():
    """dom_audit은 있지만 해당 지표가 없으면(미측정) 발견을 만들지 않고 not_verified."""
    dom_audit = {
        "profile": "dom_static",
        "entries": [{"tag": "home-1440", "route": "/", "overflow": False}],
    }
    findings, not_verified = _eval({"id": "A", "dom_audit": dom_audit})
    assert _render_findings(findings) == set()
    reasons = {
        i["rule_id"]: i["reason"]
        for i in not_verified
        if i["rule_id"].startswith("render.")
    }
    assert reasons["render.runtime.console_errors"] == "not_measured_in_dom_audit"


def test_render_rule_null_metric_is_not_measured():
    dom_audit = {
        "profile": "dom_static",
        "entries": [
            {
                "tag": "home-1440",
                "route": "/",
                "koreanWordBreakOk": None,
                "scrimContrastOk": None,
                "endStateHeadingOpacityOk": None,
            }
        ],
    }
    findings, not_verified = _eval({"id": "A", "dom_audit": dom_audit})
    assert _render_findings(findings) == set()
    unverified = _unverified_rule_ids(not_verified)
    assert "render.type.korean_keep_all" in unverified
    assert "render.contrast.translucent_bg" in unverified
    assert "render.scroll.end_state_opacity" in unverified


def test_webgl_rule_requires_webgl_profile():
    # dom_static 프로필에서는 canvasCount가 있어도 webgl 규칙은 not_verified
    dom_audit = {
        "profile": "dom_static",
        "entries": [{"tag": "home-1440", "route": "/", "canvasCount": 0}],
    }
    findings, not_verified = _eval({"id": "A", "dom_audit": dom_audit})
    reasons = {
        i["rule_id"]: i["reason"]
        for i in not_verified
        if i["rule_id"].startswith("render.")
    }
    assert reasons["render.webgl.blank_canvas"] == "requires_webgl_profile"


def test_webgl_rule_flags_blank_canvas():
    dom_audit = {
        "profile": "webgl",
        "entries": [
            {
                "tag": "home-1440",
                "route": "/",
                "webglCanvasOk": False,
                "canvasCount": 0,
                "screenshotStddev": 0.1,
            }
        ],
    }
    findings, _ = _eval({"id": "A", "dom_audit": dom_audit})
    assert "render.webgl.blank_canvas" in _render_findings(findings)


def test_webgl_rule_passes_nonblank_canvas():
    dom_audit = {
        "profile": "webgl",
        "entries": [
            {
                "tag": "home-1440",
                "route": "/",
                "webglCanvasOk": True,
                "canvasCount": 1,
                "screenshotStddev": 24.0,
            }
        ],
    }
    findings, not_verified = _eval({"id": "A", "dom_audit": dom_audit})
    assert "render.webgl.blank_canvas" not in _render_findings(findings)
    assert "render.webgl.blank_canvas" not in _unverified_rule_ids(not_verified)


def test_render_exception_route_is_skipped():
    """exceptions glob에 걸리는 라우트는 render 발견을 만들지 않는다."""
    ruleset = {
        "asset_type": "landing",
        "rules": [
            {
                "id": "render.layout.horizontal_overflow",
                "kind": "source",
                "checkable_by": "render",
                "render_check": "horizontal_overflow",
                "jakub_severity": "HIGH",
                "fix": "가로 오버플로 제거",
                "exceptions": [
                    {"glob": "exempt/**", "reason": "테스트", "basis": "test"}
                ],
            }
        ],
    }
    dom_audit = {
        "profile": "dom_static",
        "entries": [
            {
                "tag": "exempt-page",
                "route": "/exempt/page",
                "overflow": True,
                "scrollWidth": 900,
                "clientWidth": 390,
            }
        ],
    }
    findings, _ = _eval({"id": "A", "dom_audit": dom_audit}, ruleset=ruleset)
    assert findings == []


def test_render_rules_via_graph_with_dom_audit(install_stub):
    """그래프 규칙 층에서도 dom_audit이 있으면 render 발견이 findings에 실린다."""
    install_stub(lambda _ax, _sw: ("A" if _sw else "B", []))
    dom_audit = {
        "profile": "dom_static",
        "entries": [
            {
                "tag": "home-1440",
                "route": "/",
                "overflow": True,
                "scrollWidth": 1500,
                "clientWidth": 1440,
            }
        ],
    }
    result = graph_mod.graph.invoke(
        {
            "brief": "랜딩 리뷰",
            "asset_type": "landing",
            "candidate_a": {"id": "A", "dom_audit": dom_audit},
            "candidate_b": {"id": "B"},
        }
    )
    rule_findings = result["rule_results"]["findings"]
    a_locs = [f["location"] for f in rule_findings]
    assert any("render.layout.horizontal_overflow" in loc for loc in a_locs)


# ---------------------------------------------------------------------------
# 팩: portfolio / motion 로드 및 축 세트
# ---------------------------------------------------------------------------


def test_portfolio_pack_loads_seven_axes():
    axes, mode = graph_mod.load_axis_pack("portfolio", PACKS_DIR)
    assert mode == "axes"
    ids = [ax["id"] for ax in axes]
    assert ids == [
        "brief_fit",
        "concept_logic",
        "form_craft",
        "distinctiveness",
        "target_fit",
        "selection",
        "role_clarity",
        "narrative",
        "visual_craft",
        "evidence",
        "scannability",
    ]


def test_motion_pack_loads_six_pack_axes():
    axes, mode = graph_mod.load_axis_pack("motion", PACKS_DIR)
    assert mode == "axes"
    ids = [ax["id"] for ax in axes]
    assert ids == [
        "brief_fit",
        "concept_logic",
        "form_craft",
        "distinctiveness",
        "easing",
        "stagger",
        "audio_sync",
        "composition",
        "anticipation",
        "continuity",
    ]


def test_all_packs_have_valid_ids_and_rubric():
    for name in ("common", "logo", "landing", "portfolio", "motion"):
        data = json.loads((PACKS_DIR / f"{name}.json").read_text(encoding="utf-8"))
        assert data["pack_id"] == name
        for ax in data.get("axes", []):
            assert ax["id"]
            assert ax["label"]
            assert len(ax["rubric"]) > 20


def test_calibration_axes_match_packs():
    from scripts.calibrate_critique import ASSET_PACK_AXES

    assert set(ASSET_PACK_AXES["portfolio"]) == {
        "target_fit",
        "selection",
        "role_clarity",
        "narrative",
        "visual_craft",
        "evidence",
        "scannability",
    }
    assert set(ASSET_PACK_AXES["motion"]) == {
        "easing",
        "stagger",
        "audio_sync",
        "composition",
        "anticipation",
        "continuity",
    }
    # 각 팩 JSON 축 id와 정확히 같다.
    for asset_type, expected in ASSET_PACK_AXES.items():
        if not expected:
            continue
        pack = json.loads(
            (PACKS_DIR / f"{asset_type}.json").read_text(encoding="utf-8")
        )
        assert [ax["id"] for ax in pack["axes"]] == list(expected)


# ---------------------------------------------------------------------------
# 모션 결정론 축 판정 (motion_features)
# ---------------------------------------------------------------------------


def test_evaluate_motion_axes_easing_and_hard_constraint():
    a = {"motion_features": {"linear_ratio": 0.9}}
    b = {"motion_features": {"linear_ratio": 0.1}}
    axes = [{"id": "easing"}]
    verdicts = graph_mod.evaluate_motion_axes(a, b, axes)
    assert verdicts["easing"] == "B"


def test_evaluate_motion_axes_higher_is_better():
    a = {
        "motion_features": {
            "overshoot_ratio": 1.03,
            "stagger_offsets": [0.0, 0.05, 0.10],
        }
    }
    b = {
        "motion_features": {"overshoot_ratio": 1.0, "stagger_offsets": [0.0, 0.0, 0.0]}
    }
    verdicts = graph_mod.evaluate_motion_axes(
        a, b, [{"id": "anticipation"}, {"id": "stagger"}]
    )
    assert verdicts["anticipation"] == "A"
    assert verdicts["stagger"] == "A"


def test_evaluate_motion_axes_audio_threshold():
    axes = [{"id": "audio_sync"}]
    good = {"motion_features": {"audio_offset": 0.02}}
    bad = {"motion_features": {"audio_offset": 0.20}}
    assert graph_mod.evaluate_motion_axes(good, bad, axes)["audio_sync"] == "A"
    assert graph_mod.evaluate_motion_axes(bad, good, axes)["audio_sync"] == "B"


def test_evaluate_motion_axes_missing_features_skip_axis():
    axes = [{"id": "easing"}, {"id": "continuity"}]
    a = {"motion_features": {"linear_ratio": 0.2}}
    b = {"motion_features": {}}
    verdicts = graph_mod.evaluate_motion_axes(a, b, axes)
    assert verdicts == {}


def test_evaluate_motion_axes_tie_on_identical():
    feats = {"linear_ratio": 0.2, "overshoot_ratio": 1.03, "loop_seam_diff": 0.5}
    a = {"motion_features": dict(feats)}
    b = {"motion_features": dict(feats)}
    verdicts = graph_mod.evaluate_motion_axes(
        a, b, [{"id": "easing"}, {"id": "anticipation"}, {"id": "continuity"}]
    )
    assert set(verdicts.values()) == {"TIE"}


def test_attach_motion_features_uses_extractor():
    calls = []

    def fake_extractor(path):
        calls.append(path)
        return {"linear_ratio": 0.2, "source": "frames"}

    candidate = {"id": "A", "motion_path": "/tmp/clip.mp4"}
    out = graph_mod.attach_motion_features(candidate, extractor=fake_extractor)
    assert calls == ["/tmp/clip.mp4"]
    assert out["motion_features"]["linear_ratio"] == 0.2
    assert "motion_features" not in candidate


def test_attach_motion_features_noop_without_path():
    candidate = {"id": "A"}
    assert graph_mod.attach_motion_features(candidate) == candidate


def test_attach_motion_features_keeps_existing():
    feats = {"linear_ratio": 0.3, "source": "video"}
    candidate = {"id": "A", "motion_path": "/x", "motion_features": feats}
    assert graph_mod.attach_motion_features(candidate) is candidate


def test_motion_graph_uses_deterministic_axes(install_stub):
    """motion 팩은 motion_features가 있으면 LLM 없이 결정론으로 판정한다."""
    captured = install_stub(lambda _ax, _sw: ("TIE", []))
    result = graph_mod.graph.invoke(
        {
            "brief": "3초 인트로",
            "asset_type": "motion",
            "candidate_a": {
                "id": "A",
                "motion_features": {"linear_ratio": 0.9, "overshoot_ratio": 1.0},
            },
            "candidate_b": {
                "id": "B",
                "motion_features": {"linear_ratio": 0.1, "overshoot_ratio": 1.03},
            },
        }
    )
    axes = {r["axis_id"]: r for r in result["axis_results"]}
    assert axes["easing"]["deterministic"] is True
    assert axes["easing"]["verdict"] == "B"
    assert axes["anticipation"]["verdict"] == "B"
    assert result["verdict"] == "B"


def test_strip_image_fields_removes_audit_blobs():
    candidate = {
        "id": "A",
        "dom_audit": {"entries": [{"tag": "x"}]},
        "motion_features": {"linear_ratio": 0.2},
        "motion_path": "/x.mp4",
        "image": "/a.png",
        "description": "텍스트",
    }
    stripped = graph_mod.strip_image_fields(candidate)
    assert stripped == {"id": "A", "description": "텍스트"}


# ---------------------------------------------------------------------------
# 룰셋 로드: portfolio/motion은 landing 룰셋으로 폴백
# ---------------------------------------------------------------------------


def test_portfolio_and_motion_rulesets_extend_landing():
    """portfolio/motion은 landing 규칙을 상속하고 고유 규칙만 더한다."""
    landing = graph_mod.load_ruleset("landing", RULES_DIR)
    landing_ids = {rule["id"] for rule in landing["rules"]}
    for asset_type, own_rule in (
        ("portfolio", "portfolio.role.attribution"),
        ("motion", "motion.linear.constant"),
    ):
        ruleset = graph_mod.load_ruleset(asset_type, RULES_DIR)
        assert ruleset.get("asset_type") == asset_type
        assert ruleset.get("extends") == "landing"
        ids = {rule["id"] for rule in ruleset["rules"]}
        # landing 규칙 대부분이 상속된다(자식이 같은 id를 덮어쓰는 경우 제외).
        assert landing_ids <= ids
        assert own_rule in ids
        assert any(rule["id"].startswith("render.") for rule in ruleset["rules"])


def test_ruleset_extends_cycles_and_missing_parent():
    """extends 순환·부모 없음은 규칙을 잃지 않고 자기 자신으로 폴백한다."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        rules_dir = Path(tmp)
        (rules_dir / "a.json").write_text(
            json.dumps(
                {"asset_type": "a", "extends": "b", "rules": [{"id": "a.rule"}]}
            ),
            encoding="utf-8",
        )
        (rules_dir / "b.json").write_text(
            json.dumps(
                {"asset_type": "b", "extends": "a", "rules": [{"id": "b.rule"}]}
            ),
            encoding="utf-8",
        )
        (rules_dir / "orphan.json").write_text(
            json.dumps(
                {
                    "asset_type": "orphan",
                    "extends": "missing",
                    "rules": [{"id": "orphan.rule"}],
                }
            ),
            encoding="utf-8",
        )
        a = graph_mod.load_ruleset("a", rules_dir)
        # 순환은 무한 루프 없이 끊긴다(양쪽 규칙이 모두 유지된다).
        assert {r["id"] for r in a["rules"]} == {"a.rule", "b.rule"}
        orphan = graph_mod.load_ruleset("orphan", rules_dir)
        assert {r["id"] for r in orphan["rules"]} == {"orphan.rule"}
