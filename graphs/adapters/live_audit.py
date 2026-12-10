"""live_audit — 정본 Playwright 라이브 디자인 감사 어댑터 (Batch 3).

`graphs/design_critique_rules.py`의 `subprocess 0` 원칙을 깨지 않도록,
브라우저(Playwright) 실행은 `scripts/live_design_audit.py`로 격리하고
이 모듈은 `graphs/core/exec.py`를 통해서만 해당 스크립트를 호출한다.

사용::

    from graphs.adapters import live_audit

    report = live_audit.run_live_audit(
        ["https://design.sonagi.space"],
        profile="dom_static",
        crawl=True,
        radius_px=4.0,
    )
    candidate = live_audit.attach_dom_audit({"id": "A"}, report)
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from graphs.core import exec as core_exec

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "live_design_audit.py"
VALID_PROFILES = ("dom_static", "webgl")
DEFAULT_VIEWPORTS: Tuple[str, ...] = ("1440x900@1", "768x1024@1", "390x844@2")


class LiveAuditError(RuntimeError):
    """라이브 DOM 감사 실행 또는 게이트 검증 실패."""


def load_dom_audit(path: str | Path) -> Dict[str, Any]:
    """디스크의 `dom_audit.json` 파일을 읽어 검증한다."""
    target = Path(path)
    if not target.is_file():
        raise LiveAuditError(f"dom_audit 파일을 찾을 수 없습니다: {target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LiveAuditError(f"dom_audit JSON 파싱 실패 ({target}): {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise LiveAuditError(f"유효하지 않은 dom_audit 스키마입니다: {target}")
    return data


def summarize_dom_audit(dom_audit: Mapping[str, Any]) -> Dict[str, Any]:
    """`dom_audit` 리포트에서 결정론적 요약 정보를 추출한다."""
    summary = dom_audit.get("summary")
    if isinstance(summary, dict) and "passed" in summary:
        return dict(summary)
    entries = dom_audit.get("entries") or []
    failures: List[Dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        tag = str(entry.get("tag", "unknown"))
        if entry.get("overflow"):
            failures.append({"tag": tag, "check": "horizontal_overflow"})
        if entry.get("consoleErrors") or entry.get("pageErrors"):
            failures.append({"tag": tag, "check": "console_errors"})
        if entry.get("brokenImages"):
            failures.append({"tag": tag, "check": "broken_images"})
        if entry.get("clippingDetected"):
            failures.append({"tag": tag, "check": "viewport_clipping"})
        if entry.get("overlaps"):
            failures.append({"tag": tag, "check": "text_overlap"})
        if entry.get("internalLeaks"):
            failures.append({"tag": tag, "check": "internal_leak"})
    return {
        "total_entries": len(entries),
        "passed": len(failures) == 0,
        "failure_count": len(failures),
        "failures": failures,
    }


def attach_dom_audit(
    candidate: Mapping[str, Any],
    dom_audit: Mapping[str, Any],
) -> Dict[str, Any]:
    """후보 dict에 `dom_audit`을 사본으로 부착한다."""
    out = dict(candidate)
    out["dom_audit"] = dict(dom_audit)
    return out


def run_live_audit(
    urls: Sequence[str],
    *,
    profile: str = "dom_static",
    viewports: Sequence[str] = DEFAULT_VIEWPORTS,
    routes: Optional[Sequence[str]] = None,
    crawl: bool = False,
    langs: Optional[Sequence[str]] = None,
    themes: Optional[Sequence[str]] = None,
    scroll_fractions: Optional[Sequence[float]] = None,
    radius_px: Optional[float] = None,
    min_webgl_stddev: float = 8.0,
    out_dir: Optional[str | Path] = None,
    shots_dir: Optional[str | Path] = None,
    crops: bool = False,
    patch_dir: Optional[str | Path] = None,
    wait_ms: Optional[int] = None,
    wait_until: str = "domcontentloaded",
    timeout: float = 180.0,
    check: bool = True,
) -> Dict[str, Any]:
    """`graphs.core.exec`를 통해 `scripts/live_design_audit.py`를 실행하고 `dom_audit`을 반환한다.

    `crops=True`면 감사 스크립트가 뷰포트마다 스크롤 0의 full-page PNG를 남기고
    `regions`(문서 좌표)를 기록한다(#159). `patch_dir`를 주지 않으면 `out_dir`을 쓴다.
    기본값(`crops=False`)은 기존 동작과 완전히 같다.
    """
    if profile not in VALID_PROFILES:
        raise LiveAuditError(f"지원하지 않는 audit profile입니다: {profile!r}")
    if not urls:
        raise LiveAuditError("감사할 URL이 최소 1개 필요합니다.")

    resolved_patch_dir = patch_dir
    if crops and resolved_patch_dir is None and out_dir is not None:
        resolved_patch_dir = out_dir

    def _run_with_out(audit_file: Path) -> Dict[str, Any]:
        args: List[str] = []
        for u in urls:
            args.extend(["--url", str(u)])
        args.extend(["--profile", profile])
        for vp in viewports:
            args.extend(["--viewport", str(vp)])
        if routes:
            for r in routes:
                args.extend(["--route", str(r)])
        if crawl:
            args.append("--crawl")
        if langs:
            for lang in langs:
                args.extend(["--lang", str(lang)])
        if themes:
            for theme in themes:
                args.extend(["--theme", str(theme)])
        if scroll_fractions:
            for frac in scroll_fractions:
                args.extend(["--scroll-fraction", str(frac)])
        if radius_px is not None:
            args.extend(["--radius-px", str(radius_px)])
        args.extend(["--min-webgl-stddev", str(min_webgl_stddev)])
        args.extend(["--out", str(audit_file)])
        if shots_dir is not None:
            args.extend(["--shots-dir", str(shots_dir)])
        if crops:
            args.append("--crops")
        if resolved_patch_dir is not None:
            args.extend(["--patch-dir", str(resolved_patch_dir)])
        if wait_ms is not None:
            args.extend(["--wait-ms", str(wait_ms)])
        args.extend(["--wait-until", wait_until])

        res = core_exec.run_python(SCRIPT_PATH, args, timeout=timeout, check=False)
        if not res.ok:
            raise LiveAuditError(core_exec.format_failure(res))
        report = load_dom_audit(audit_file)
        if check and not report.get("summary", {}).get("passed", False):
            failures = report.get("summary", {}).get("failures", [])
            raise LiveAuditError(
                f"라이브 디자인 감사 게이트 실패 ({len(failures)}건): {failures[:5]}"
            )
        return report

    if out_dir is not None:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        return _run_with_out(out_path / "dom_audit.json")

    with tempfile.TemporaryDirectory() as tmpdir:
        return _run_with_out(Path(tmpdir) / "dom_audit.json")
