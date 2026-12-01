"""MotionAuditGraph — 감사 결과를 리포트로 합성·저장하는 결정론 테스트."""

import pytest

from graphs import motion_audit_graph as mod


def _audit(verdict="PASS", score=100):
    return {
        "verdict": verdict,
        "score": score,
        "total_elements": 57,
        "compliant_elements": 54,
        "exception_elements": 2,
        "roles": [
            {"role": "line", "elements": 14, "pairs": ["150ms/default"], "ok": True},
            {"role": "move", "elements": 2, "pairs": ["150ms/default"], "ok": verdict == "PASS"},
        ],
        "violations": []
        if verdict == "PASS"
        else [
            {
                "reason": "move 역할에 맞지 않는 시간·커브",
                "count": 1,
                "samples": ["svg.icon"],
            }
        ],
        "exceptions": [{"reason": "@mindulle/ui Button 내부 transition", "count": 2}],
    }


@pytest.fixture(autouse=True)
def review_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "REVIEW_DIR", tmp_path / "Design_Reviews")
    return tmp_path / "Design_Reviews"


def test_pass_report_is_saved(review_dir):
    state = mod.graph.invoke(
        {
            "project_name": "Blog",
            "urls": ["https://blog.sonagi.space/notes"],
            "audit": _audit(),
        }
    )
    assert state["status"] == "completed"
    assert "PASS 100/100" in state["report"]
    assert "line: 14개 150ms/default (통과)" in state["report"]
    path = mod.Path(state["saved_path"])
    assert path.exists()
    assert path.parent == review_dir


def test_violation_report(review_dir):
    state = mod.graph.invoke({"audit": _audit("NEEDS_REVISION", 96)})
    assert "NEEDS_REVISION 96/100" in state["report"]
    assert "## 위반" in state["report"]
    assert "move 역할에 맞지 않는 시간·커브" in state["report"]


def test_tally_is_rendered(review_dir):
    state = mod.graph.invoke(
        {
            "audit": _audit(),
            "tally": {
                "a": "link",
                "b": "lift-link",
                "counts": {"link": 3, "lift-link": 1, "tie": 0},
                "total": 4,
            },
        }
    )
    assert "선호도 A/B" in state["report"]
    assert "link: 3 (75.0%)" in state["report"]
    assert "표본 20 미만" in state["report"]


def test_media_is_rendered(review_dir):
    state = mod.graph.invoke(
        {
            "audit": _audit(),
            "media": {
                "board": "https://cdn.sonagi.space/assets/board.png",
                "video": "https://cdn.sonagi.space/assets/motion.mp4",
            },
        }
    )
    assert "보드: https://cdn.sonagi.space/assets/board.png" in state["report"]
    assert "영상: https://cdn.sonagi.space/assets/motion.mp4" in state["report"]


def test_missing_audit_raises():
    with pytest.raises(ValueError, match="audit"):
        mod.graph.invoke({"urls": ["https://blog.sonagi.space/notes"]})


def test_pair_fetches_tally(monkeypatch, review_dir):
    class Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"counts": {"link": 1, "lift-link": 2, "tie": 0}, "total": 3}

    monkeypatch.setattr(mod.requests, "get", lambda *a, **k: Resp())
    state = mod.graph.invoke(
        {"audit": _audit(), "pair": {"a": "link", "b": "lift-link"}}
    )
    assert "lift-link: 2 (66.7%)" in state["report"]
