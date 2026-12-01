"""MotionAuditGraph — 모션 감사 결과를 위키 리포트로 기록한다.

실행(브라우저 계측·녹화)은 mcp-gateway의 `motion_consistency`·`compare_motion`·
`record_motion`이 맡는다. 이 그래프는 그 결과(audit)와 선호도 A/B 집계(tally),
미디어 URL을 받아 사람이 읽는 리포트로 합성하고 볼트에 저장한다.

입력 예::

    {
      "urls": ["https://blog.sonagi.space/notes"],
      "audit": {"verdict": "PASS", "score": 100, "roles": [...], ...},
      "pair": {"a": "link", "b": "lift-link"},
      "media": {"board": "https://cdn.../board.png", "video": "https://cdn.../x.mp4"}
    }

`audit`는 필수다. `tally`가 없고 `pair`가 있으면 공개 집계 API에서 읽는다.
"""

from __future__ import annotations

import datetime
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, TypedDict

import requests
from langgraph.graph import END, START, StateGraph

from graphs.llm import wiki_dir

REVIEW_DIR = Path(wiki_dir()) / "03_Resources" / "Design_Reviews"
TALLY_URL = "https://demo.sonagi.space/api/vote"
TIMEOUT = 10


class MotionAuditState(TypedDict, total=False):
    urls: List[str]
    audit: Dict[str, Any]
    pair: Dict[str, str]
    tally: Optional[Dict[str, Any]]
    media: Dict[str, str]
    project_name: str
    report: str
    saved_path: Optional[str]
    status: str
    error: Optional[str]


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", value or "Motion")
    return cleaned.strip("_")[:40] or "Motion"


def _urls(value) -> List[str]:
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _valid_audit(audit) -> Dict[str, Any]:
    if not isinstance(audit, dict):
        raise ValueError("audit 객체가 필요합니다(motion_consistency 결과).")
    verdict = str(audit.get("verdict") or "").upper()
    if verdict not in ("PASS", "NEEDS_REVISION"):
        raise ValueError("audit.verdict는 PASS 또는 NEEDS_REVISION이어야 합니다.")
    try:
        score = int(audit.get("score"))
    except (TypeError, ValueError):
        raise ValueError("audit.score는 정수여야 합니다.")
    clean = dict(audit)
    clean["verdict"] = verdict
    clean["score"] = score
    for key in ("roles", "violations", "exceptions"):
        if not isinstance(clean.get(key), list):
            clean[key] = []
    return clean


def _fetch_tally(pair: Dict[str, str]) -> Optional[Dict[str, Any]]:
    a = (pair or {}).get("a")
    b = (pair or {}).get("b")
    if not a or not b or a == b:
        return None
    try:
        response = requests.get(
            TALLY_URL,
            params={"a": a, "b": b},
            headers={"User-Agent": "sonagi-graph/1.0"},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()
        return {
            "a": a,
            "b": b,
            "counts": data.get("counts") or {},
            "total": int(data.get("total") or 0),
        }
    except Exception:  # noqa: BLE001
        return None


def prepare(state: MotionAuditState) -> Dict[str, Any]:
    audit = _valid_audit(state.get("audit"))
    urls = _urls(state.get("urls"))
    pair = state.get("pair") or {}
    tally = state.get("tally")
    if not tally and pair:
        tally = _fetch_tally(pair)
    return {
        "urls": urls,
        "audit": audit,
        "pair": pair,
        "tally": tally,
        "media": state.get("media") or {},
        "project_name": state.get("project_name") or "Motion Audit",
        "status": "prepared",
    }


def _pct(count: int, total: int) -> float:
    return round(count * 1000 / total) / 10 if total else 0.0


def compose_report(state: MotionAuditState) -> Dict[str, Any]:
    audit = state.get("audit") or {}
    urls = state.get("urls") or []
    tally = state.get("tally") or {}
    media = state.get("media") or {}
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    lines = [
        f"# 모션 감사 — {state.get('project_name') or 'Motion Audit'}",
        "",
        f"- 일시: {now}",
        f"- 대상: {', '.join(urls) if urls else '(지정 없음)'}",
        f"- 판정: **{audit.get('verdict')} {audit.get('score')}/100**",
        f"- 전환 요소: {audit.get('total_elements', 0)}개"
        f" (준수 {audit.get('compliant_elements', 0)}"
        f" · 예외 {audit.get('exception_elements', 0)})",
        "",
        "## 역할",
    ]
    for role in audit.get("roles") or []:
        mark = "통과" if role.get("ok") else "위반"
        pairs = ", ".join(role.get("pairs") or []) or "—"
        lines.append(
            f"- {role.get('role')}: {role.get('elements', 0)}개 {pairs} ({mark})"
        )

    if audit.get("violations"):
        lines += ["", "## 위반"]
        for violation in audit["violations"]:
            where = ", ".join(violation.get("samples") or [])
            lines.append(
                f"- {violation.get('reason')} ({violation.get('count', 0)}개)"
                + (f" — {where}" if where else "")
            )

    if audit.get("exceptions"):
        lines += ["", "## 예외"]
        for exception in audit["exceptions"]:
            lines.append(f"- {exception.get('reason')} ({exception.get('count', 0)}개)")

    if tally:
        total = int(tally.get("total") or 0)
        counts = tally.get("counts") or {}
        lines += ["", "## 선호도 A/B", f"- 표본: n={total}"]
        entries = [
            (tally.get("a"), counts.get(tally.get("a")) or 0),
            (tally.get("b"), counts.get(tally.get("b")) or 0),
            ("비슷함", counts.get("tie") or 0),
        ]
        for label, raw_count in entries:
            count = int(raw_count or 0)
            lines.append(f"- {label}: {count} ({_pct(count, total)}%)")
        if total < 20:
            lines.append("- 표본 20 미만이라 참고용입니다.")

    if media:
        lines += ["", "## 미디어"]
        if media.get("board"):
            lines.append(f"- 보드: {media['board']}")
        if media.get("video"):
            lines.append(f"- 영상: {media['video']}")

    lines += [
        "",
        "> 실행 도구: `motion_consistency`, `compare_motion`, `record_motion` (mcp-gateway)",
    ]
    return {"report": "\n".join(lines) + "\n", "status": "reported"}


def save_report(state: MotionAuditState) -> Dict[str, Any]:
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = (
        REVIEW_DIR
        / f"Motion_Audit_{_slug(state.get('project_name', 'Motion'))}_{stamp}.md"
    )
    path.write_text(state.get("report") or "", encoding="utf-8")
    return {"saved_path": str(path), "status": "completed"}


def build_motion_audit_graph(checkpointer=None):
    builder = StateGraph(MotionAuditState)
    builder.add_node("prepare", prepare)
    builder.add_node("compose_report", compose_report)
    builder.add_node("save_report", save_report)
    builder.add_edge(START, "prepare")
    builder.add_edge("prepare", "compose_report")
    builder.add_edge("compose_report", "save_report")
    builder.add_edge("save_report", END)
    return builder.compile(checkpointer=checkpointer)


graph = build_motion_audit_graph()
