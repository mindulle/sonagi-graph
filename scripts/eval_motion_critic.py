"""모션 크리틱 평가 — 라벨된 10개 샘플로 정밀도·재현율을 잰다.

    OPENAI_API_BASE=http://127.0.0.1:38107/v1 .venv/bin/python scripts/eval_motion_critic.py

전제: 한 번에 모션 하나만 넣는다. 여러 개를 묶으면 판정이 흔들린다
(docs/motion-critic-eval.md 참조).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

if "OPENAI_API_BASE" not in os.environ:
    os.environ["OPENAI_API_BASE"] = "http://127.0.0.1:38107/v1"

import graphs.visual_consistency_graph as vcg
from graphs.llm import chat_model


def _llm(model_name=None, temperature=0.1):
    return chat_model(
        "VISUAL_LLM_MODEL",
        default_model=model_name,
        temperature=temperature,
        timeout=180,
        max_retries=0,
    )


vcg.get_llm = _llm

G = "cubic-bezier(0.15,0.85,0.35,1)"
D = "cubic-bezier(0.4,0,0.2,1)"
O = "cubic-bezier(0,0,0.2,1)"

SAMPLES = [
    ("good-01-link", False, f".link{{transition:background-size 150ms {D}}} .link:hover{{background-size:100% 1px}}"),
    ("good-02-lift", False, f".card{{transition:transform 250ms {G}}} .card:hover{{transform:translateY(-4px)}}"),
    ("good-03-fade", False, f".panel{{transition:opacity 150ms {O},transform 150ms {O}}} .panel[data-state=out]{{opacity:0;transform:translateY(6px)}}"),
    ("good-04-reveal", False, f".reveal{{opacity:0;transform:translateY(8px);transition:opacity 250ms {O},transform 250ms {O}}} .reveal[data-visible=true]{{opacity:1;transform:none}}"),
    ("good-05-focus", False, "a:focus-visible{outline:2px solid var(--brand);outline-offset:2px}"),
    ("bad-06-linear", True, ".panel{transition:transform 300ms linear} .panel:hover{transform:translateY(-4px)}"),
    ("bad-07-long", True, f".card{{transition:transform 500ms {G}}} .card:hover{{transform:translateY(-4px)}}"),
    ("bad-08-scale", True, f".tile{{transition:transform 200ms {G}}} .tile:hover{{transform:scale(1.05)}}"),
    ("bad-09-all", True, f".row{{transition:all 150ms {D}}} .row:hover{{opacity:.8}}"),
    ("bad-10-easeinout", True, ".box{transition:transform 250ms ease-in-out} .box:hover{transform:translateY(-4px)}"),
]

BRAND = {"ease": G, "duration": {"fast": "100ms", "base": "150ms", "slow": "250ms"}}


def main():
    rows = []
    for name, expected_bad, code in SAMPLES:
        state = {
            "project_name": "motion-critic-eval",
            "brand_tokens": BRAND,
            "motions": [{"name": name, "code_snippet": code}],
        }
        c = vcg.motion_dynamics_critic(state).get("motion_critique", {})
        flaws = c.get("detected_flaws") or []
        # 점수보다 결함 목록이 신호가 좋다(경계 점수 70 사례).
        predicted_bad = bool(flaws) or bool(c.get("has_linear_motion"))
        rows.append(
            {
                "name": name,
                "expected_bad": expected_bad,
                "predicted_bad": predicted_bad,
                "score": c.get("score"),
                "flaws": flaws,
            }
        )
        print(
            f"{name:18} exp={'BAD' if expected_bad else 'OK ':3} "
            f"pred={'BAD' if predicted_bad else 'OK ':3} score={c.get('score')} flaws={len(flaws)}",
            flush=True,
        )

    tp = sum(1 for r in rows if r["expected_bad"] and r["predicted_bad"])
    fp = sum(1 for r in rows if not r["expected_bad"] and r["predicted_bad"])
    tn = sum(1 for r in rows if not r["expected_bad"] and not r["predicted_bad"])
    fn = sum(1 for r in rows if r["expected_bad"] and not r["predicted_bad"])
    precision = tp / (tp + fp) if tp + fp else 0
    recall = tp / (tp + fn) if tp + fn else 0
    print(f"\nTP={tp} FP={fp} TN={tn} FN={fn} precision={precision:.2f} recall={recall:.2f}")
    print(json.dumps(rows, ensure_ascii=False, indent=1))
    return 0 if fp == 0 and fn == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
