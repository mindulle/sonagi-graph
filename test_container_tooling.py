"""그래프 컨테이너 요구 도구 테스트 (#138 / GRAPH-19).

`langgraph.json`의 `dockerfile_lines`가 인쇄 게이트(gs·pdffonts)와 라이브 감사(chromium)에
필요한 도구를 이미지에 넣는지, 그리고 등록 그래프 계약이 깨지지 않는지 검증한다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
LANGGRAPH_JSON = ROOT / "langgraph.json"

TOOL_PACKAGES = ("ghostscript", "poppler-utils", "chromium")
# 각 패키지가 제공하는 바이너리(#138 완료 기준).
TOOL_BINARIES = {
    "ghostscript": "gs",
    "poppler-utils": "pdffonts",
    "chromium": "chromium",
}


def _load_langgraph() -> dict:
    return json.loads(LANGGRAPH_JSON.read_text(encoding="utf-8"))


def _dockerfile_lines() -> list[str]:
    return _load_langgraph().get("dockerfile_lines", [])


def _apt_line() -> str:
    lines = [line for line in _dockerfile_lines() if "apt-get install" in line]
    assert lines, "dockerfile_lines에 apt-get install 줄이 없다"
    return " ".join(lines)


def test_langgraph_json_parses():
    data = _load_langgraph()
    assert isinstance(data.get("graphs"), dict)
    assert data["dependencies"] == ["."]


def test_dockerfile_installs_print_and_audit_tools():
    apt = _apt_line()
    for package in TOOL_PACKAGES:
        assert package in apt, f"{package} 패키지가 dockerfile_lines에 없다"


def test_dockerfile_keeps_existing_runtime_tools():
    apt = _apt_line()
    for package in ("openssh-client", "rsync", "fonts-nanum"):
        assert package in apt, f"기존 필수 패키지 {package}가 빠졌다"


def test_dockerfile_cleans_apt_lists():
    apt = _apt_line()
    assert "rm -rf /var/lib/apt/lists/*" in apt


def test_dockerfile_packages_and_binaries_are_consistent():
    """도구 패키지 → 바이너리 매핑이 문서화된 대로다."""
    assert set(TOOL_BINARIES) == set(TOOL_PACKAGES)
    assert TOOL_BINARIES["ghostscript"] == "gs"
    assert TOOL_BINARIES["poppler-utils"] == "pdffonts"
    assert TOOL_BINARIES["chromium"] == "chromium"


def test_registered_graphs_match_expected_count():
    data = _load_langgraph()
    graphs = data["graphs"]
    # 16개 등록(AGENTS.md·GRAPH_REGISTRY.md와 동기). 신규 그래프 추가 시 함께 올린다.
    assert len(graphs) == 16
    for name, ref in graphs.items():
        assert re.match(r"^\./graphs/[\w]+_graph\.py:graph$", ref), (name, ref)


def test_design_critique_and_registry_graphs_registered():
    graphs = _load_langgraph()["graphs"]
    assert graphs["design_critique"] == "./graphs/design_critique_graph.py:graph"
    assert graphs["motion_audit"] == "./graphs/motion_audit_graph.py:graph"
    assert graphs["visual_consistency"] == "./graphs/visual_consistency_graph.py:graph"


def test_graph_entrypoints_exist():
    graphs = _load_langgraph()["graphs"]
    for name, ref in graphs.items():
        module_path = ROOT / ref.split(":", 1)[0].lstrip("./")
        assert module_path.is_file(), f"{name} 그래프 파일이 없다: {module_path}"


@pytest.mark.skipif(
    not all(__import__("shutil").which(binary) for binary in TOOL_BINARIES.values()),
    reason="호스트에 gs/pdffonts/chromium 중 일부가 없음",
)
def test_host_tools_available_for_smoke():
    """호스트(개발·CI 러너)에서 세 바이너리가 실제로 실행되는지 스모크."""
    import subprocess

    version_flags = {"gs": "--version", "pdffonts": "-v", "chromium": "--version"}
    for binary in TOOL_BINARIES.values():
        result = subprocess.run(
            [binary, version_flags[binary]],
            capture_output=True,
            text=True,
            timeout=30,
        )
        combined = (result.stdout or "") + (result.stderr or "")
        assert combined.strip(), f"{binary} 실행 출력이 비었다"
