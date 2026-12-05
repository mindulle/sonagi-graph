"""모션 하나를 크리틱에 넣고 JSON을 돌려준다.

stdin: {"name": "...", "code": "..."}
stdout: motion_critique JSON
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for line in open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")):
    line = line.strip()
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k, v)
if os.environ.get("MOTION_CRITIC_BASE"):
    os.environ["OPENAI_BASE_URL"] = os.environ["MOTION_CRITIC_BASE"]

import graphs.visual_consistency_graph as vcg
from graphs.llm import chat_model

vcg.get_llm = lambda model_name=None, temperature=0.1: chat_model(
    "VISUAL_LLM_MODEL", default_model=model_name, temperature=temperature, timeout=180, max_retries=0
)

payload = json.load(sys.stdin)
G = "cubic-bezier(0.15,0.85,0.35,1)"
state = {
    "project_name": payload.get("name") or "motion",
    "brand_tokens": {"ease": G, "duration": {"fast": "100ms", "base": "150ms", "slow": "250ms"}},
    "motions": [{"name": payload.get("name") or "motion", "code_snippet": payload["code"]}],
}
out = vcg.motion_dynamics_critic(state).get("motion_critique", {})
json.dump(out, sys.stdout, ensure_ascii=False)
