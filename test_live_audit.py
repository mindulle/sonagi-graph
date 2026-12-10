"""Live Audit Gate 테스트 (Batch 3 / #140).

- 어댑터(`graphs/adapters/live_audit.py`)의 로드·요약·부착·실행 계약
- 스크립트(`scripts/live_design_audit.py`)의 순수 함수(패리티·요약·뷰포트·stddev)
- 실제 headless Chromium 스모크(Playwright 없으면 skip)
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from graphs.adapters import live_audit, zoom_patches


# ---------------------------------------------------------------------------
# 어댑터: 파일 로드·검증
# ---------------------------------------------------------------------------


def _write_report(path: Path, **overrides) -> dict:
    entry = {
        "tag": "home-1440",
        "route": "/",
        "overflow": False,
        "consoleErrors": [],
        "pageErrors": [],
        "brokenImages": [],
        "fontsReady": True,
        "clippingDetected": False,
        "overlaps": [],
        "internalLeaks": [],
        "radiusMismatches": [],
        "koreanWordBreakOk": True,
        "smallTargetsCount": 0,
        "smallTextCount": 0,
        "duplicateH1": False,
        "endStateHeadingOpacityOk": None,
        "stepperSyncOk": None,
        "scrimContrastOk": None,
        "koChromePurityOk": None,
    }
    entry.update(overrides)
    report = {
        "schema_version": "1.0",
        "profile": "dom_static",
        "urls": ["https://example.test/"],
        "entries": [entry],
        "cross_route_parity": {"consistent": True, "deltas": []},
        "summary": {
            "total_entries": 1,
            "passed": True,
            "failure_count": 0,
            "failures": [],
        },
    }
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return report


def test_load_dom_audit_reads_file(tmp_path):
    report_path = tmp_path / "dom_audit.json"
    _write_report(report_path)
    loaded = live_audit.load_dom_audit(report_path)
    assert loaded["schema_version"] == "1.0"
    assert loaded["entries"][0]["tag"] == "home-1440"


def test_load_dom_audit_missing_file_raises(tmp_path):
    with pytest.raises(live_audit.LiveAuditError):
        live_audit.load_dom_audit(tmp_path / "nope.json")


def test_load_dom_audit_invalid_schema_raises(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"entries": "not-a-list"}), encoding="utf-8")
    with pytest.raises(live_audit.LiveAuditError):
        live_audit.load_dom_audit(bad)


def test_load_dom_audit_invalid_json_raises(tmp_path):
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(live_audit.LiveAuditError):
        live_audit.load_dom_audit(bad)


# ---------------------------------------------------------------------------
# 어댑터: 요약(summize)
# ---------------------------------------------------------------------------


def test_summarize_uses_precomputed_summary():
    report = {
        "summary": {"passed": False, "failure_count": 2, "total_entries": 3},
        "entries": [],
    }
    summary = live_audit.summarize_dom_audit(report)
    assert summary == {"passed": False, "failure_count": 2, "total_entries": 3}


def test_summarize_derives_failures_from_entries():
    report = {
        "entries": [
            {"tag": "home-1440", "overflow": True},
            {"tag": "home-390", "consoleErrors": ["boom"]},
            {"tag": "about-1440", "brokenImages": [{"src": "x.png"}]},
            {"tag": "about-390"},
        ]
    }
    summary = live_audit.summarize_dom_audit(report)
    assert summary["total_entries"] == 4
    assert summary["passed"] is False
    checks = {f["check"] for f in summary["failures"]}
    assert checks == {"horizontal_overflow", "console_errors", "broken_images"}


def test_summarize_null_metrics_do_not_fail():
    """측정 안 된(null) 지표는 실패로 세지 않는다."""
    report = {
        "entries": [
            {
                "tag": "home-1440",
                "endStateHeadingOpacityOk": None,
                "stepperSyncOk": None,
                "scrimContrastOk": None,
                "koreanWordBreakOk": None,
            }
        ]
    }
    summary = live_audit.summarize_dom_audit(report)
    assert summary["passed"] is True


def test_summarize_detects_clipping_overlap_and_leak():
    report = {
        "entries": [
            {
                "tag": "home-390",
                "clippingDetected": True,
                "overlaps": [{"a": "x", "b": "y"}],
                "internalLeaks": [{"match": "MDS-42"}],
            }
        ]
    }
    checks = {f["check"] for f in live_audit.summarize_dom_audit(report)["failures"]}
    assert {"viewport_clipping", "text_overlap", "internal_leak"} <= checks


# ---------------------------------------------------------------------------
# 어댑터: 후보 부착
# ---------------------------------------------------------------------------


def test_attach_dom_audit_copies_candidate():
    candidate = {"id": "A", "name": "alpha"}
    audit = {"entries": [{"tag": "home-1440"}], "summary": {"passed": True}}
    out = live_audit.attach_dom_audit(candidate, audit)
    assert out["dom_audit"]["entries"][0]["tag"] == "home-1440"
    assert "dom_audit" not in candidate  # 원본 후보 dict는 바뀌지 않는다
    out["id"] = "B"
    assert candidate["id"] == "A"  # 후보 dict 자체는 분리된 사본


def test_run_live_audit_rejects_unknown_profile():
    with pytest.raises(live_audit.LiveAuditError):
        live_audit.run_live_audit(["https://x.test"], profile="bogus")


def test_run_live_audit_rejects_empty_urls():
    with pytest.raises(live_audit.LiveAuditError):
        live_audit.run_live_audit([])


def test_script_path_points_to_repo_script():
    assert live_audit.SCRIPT_PATH.is_file()
    assert live_audit.SCRIPT_PATH.name == "live_design_audit.py"


def _fake_run_python(captured, payload):
    class _Result:
        ok = True
        failures: list = []

    def _run(script, args, **kwargs):
        captured["args"] = [str(a) for a in args]
        out_index = captured["args"].index("--out")
        Path(captured["args"][out_index + 1]).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        return _Result()

    return _run


def test_run_live_audit_passes_crops_flags(tmp_path, monkeypatch):
    payload = {"entries": [], "summary": {"passed": True}}
    captured = {}
    monkeypatch.setattr(
        live_audit.core_exec, "run_python", _fake_run_python(captured, payload)
    )
    report = live_audit.run_live_audit(
        ["https://x.test"],
        out_dir=tmp_path,
        crops=True,
        viewports=["390x844@2"],
    )
    assert "--crops" in captured["args"]
    assert "--patch-dir" in captured["args"]
    patch_index = captured["args"].index("--patch-dir")
    assert captured["args"][patch_index + 1] == str(tmp_path)
    assert report["summary"]["passed"] is True


def test_run_live_audit_default_omits_crops_flags(tmp_path, monkeypatch):
    payload = {"entries": [], "summary": {"passed": True}}
    captured = {}
    monkeypatch.setattr(
        live_audit.core_exec, "run_python", _fake_run_python(captured, payload)
    )
    live_audit.run_live_audit(["https://x.test"], out_dir=tmp_path)
    assert "--crops" not in captured["args"]
    assert "--patch-dir" not in captured["args"]


# ---------------------------------------------------------------------------
# 스크립트: 순수 함수
# ---------------------------------------------------------------------------


def _load_script_module():
    import importlib.util

    path = Path(__file__).resolve().parent / "scripts" / "live_design_audit.py"
    spec = importlib.util.spec_from_file_location("live_design_audit", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def audit_mod():
    return _load_script_module()


def test_parse_viewports_defaults_and_custom(audit_mod):
    default = audit_mod.parse_viewports([])
    assert [(v[1], v[2]) for v in default] == [(1440, 900), (768, 1024), (390, 844)]
    # 모바일은 기본 DPR 2
    assert default[2][3] == 2
    assert default[0][3] == 1

    custom = audit_mod.parse_viewports(["1024x768", "320x640@2"])
    assert custom == [("1024", 1024, 768, 1), ("320", 320, 640, 2)]


def test_parse_viewports_rejects_bad_format(audit_mod):
    with pytest.raises(ValueError):
        audit_mod.parse_viewports(["1440"])


def test_summarize_audit_flags_measured_failures(audit_mod):
    entries = [
        {"tag": "a", "overflow": True, "smallTargetsCount": 2},
        {"tag": "b", "smallTextCount": 1, "duplicateH1": True},
    ]
    summary = audit_mod.summarize_audit(
        entries, {"consistent": True, "deltas": []}, profile="dom_static"
    )
    checks = {f["check"] for f in summary["failures"]}
    assert {
        "horizontal_overflow",
        "tap_target_size",
        "micro_text",
        "duplicate_h1",
    } <= checks
    assert summary["passed"] is False


def test_summarize_audit_ignores_none_and_passes_clean(audit_mod):
    entries = [
        {
            "tag": "a",
            "overflow": False,
            "endStateHeadingOpacityOk": None,
            "stepperSyncOk": None,
            "scrimContrastOk": None,
            "koChromePurityOk": None,
            "koreanWordBreakOk": None,
            "radiusMismatches": [],
        }
    ]
    summary = audit_mod.summarize_audit(
        entries, {"consistent": True, "deltas": []}, profile="dom_static"
    )
    assert summary["passed"] is True


def test_summarize_audit_webgl_requires_nonblank(audit_mod):
    entries = [{"tag": "a", "webglCanvasOk": False}]
    summary = audit_mod.summarize_audit(
        entries, {"consistent": True, "deltas": []}, profile="webgl"
    )
    assert any(f["check"] == "webgl_canvas" for f in summary["failures"])


def test_summarize_audit_flags_cross_route_parity(audit_mod):
    entries = [{"tag": "a"}]
    parity = {
        "consistent": False,
        "deltas": [{"route": "/x", "diffs": {"headerHeight": {}}}],
    }
    summary = audit_mod.summarize_audit(entries, parity, profile="dom_static")
    assert any(f["check"] == "cross_route_parity" for f in summary["failures"])


def _entry(route, lang="", theme="light", vw=1440, vh=900, frac=0.0, **pm):
    parity = {
        "headerHeight": 64,
        "navLinkCount": 4,
        "bodyFontFamily": "system-ui",
        "bodyFontSize": "16px",
    }
    parity.update(pm)
    return {
        "url": f"https://example.test{route}?lang={lang}"
        if lang
        else f"https://example.test{route}",
        "route": route,
        "lang": lang,
        "theme": theme,
        "viewport": {"width": vw, "height": vh},
        "scrollFraction": frac,
        "parityMetrics": parity,
    }


def test_cross_route_parity_detects_typography_drift(audit_mod):
    entries = [
        _entry("/"),
        _entry("/about", bodyFontFamily="Georgia"),
    ]
    parity = audit_mod.compute_cross_route_parity(entries)
    assert parity["consistent"] is False
    assert parity["deltas"][0]["diffs"]["bodyFontFamily"]["actual"] == "Georgia"


def test_cross_route_parity_detects_header_drift_only_above_threshold(audit_mod):
    # 4px 이내는 허용
    within = audit_mod.compute_cross_route_parity(
        [_entry("/"), _entry("/about", headerHeight=67)]
    )
    assert within["consistent"] is True
    beyond = audit_mod.compute_cross_route_parity(
        [_entry("/"), _entry("/about", headerHeight=80)]
    )
    assert beyond["consistent"] is False
    assert beyond["deltas"][0]["diffs"]["headerHeight"]["actual"] == 80


def test_cross_route_parity_ignores_scrolled_entries(audit_mod):
    entries = [
        _entry("/", frac=0.0),
        _entry("/about", frac=0.5, bodyFontFamily="Georgia"),
    ]
    parity = audit_mod.compute_cross_route_parity(entries)
    assert parity["consistent"] is True


def test_cross_route_parity_skips_single_route(audit_mod):
    parity = audit_mod.compute_cross_route_parity(
        [_entry("/"), _entry("/", vw=390, vh=844)]
    )
    assert parity["consistent"] is True


def _png_bytes(gray_value: int, size: int = 8) -> bytes:
    """단색 grayscale PNG를 만든다(stddev 0)."""
    raw = b"".join(b"\x00" + bytes([gray_value] * size) for _ in range(size))
    compressed = zlib.compress(raw)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", compressed)
        + chunk(b"IEND", b"")
    )


def test_png_stddev_flat_image_is_zero(audit_mod):
    assert audit_mod._png_stddev(_png_bytes(128)) == pytest.approx(0.0, abs=1e-6)


def test_png_stddev_checquered_image_is_positive(audit_mod):
    # 대비가 있는 이미지를 직접 만든다.
    from PIL import Image

    import io

    img = Image.new("L", (16, 16), 0)
    for y in range(16):
        for x in range(16):
            if (x + y) % 2 == 0:
                img.putpixel((x, y), 255)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    assert audit_mod._png_stddev(buf.getvalue()) > 100.0


def test_with_query_param_and_join_route(audit_mod):
    assert (
        audit_mod._with_query_param("https://x.test/a", "lang", "ko")
        == "https://x.test/a?lang=ko"
    )
    assert audit_mod._join_route("https://x.test/", "/about") == "https://x.test/about"
    assert audit_mod._join_route("https://x.test/", "about") == "https://x.test/about"
    assert audit_mod._slug("/about-us") == "about_us"


def test_audit_js_exposes_measured_flags(audit_mod):
    """AUDIT_JS가 측정 여부(null)를 돌려주는 키를 실제로 방출하는지 소스로 확인한다."""
    js = audit_mod.AUDIT_JS
    for key in (
        "radiusChecked",
        "koreanTextCount",
        "smallTargetsCount",
        "motionStateOnlyViolations",
        "keyboardReachable",
        "focusRingVisible",
        "screenreaderNameRoleOk",
        "narrowViewport",
        "scrimHostsCount",
    ):
        assert key in js, key


def test_audit_js_exposes_zoom_regions(audit_mod):
    """#159: 좌표(rect)·scrollY·정규화 regions를 실제로 방출하는지 확인한다."""
    js = audit_mod.AUDIT_JS
    for key in (
        "rectOf",
        "unionRect",
        "scrollY",
        "regions",
        "text_overlap",
        "scrim_contrast",
        "small_target",
        "micro_text",
        "broken_image",
        "clipping",
    ):
        assert key in js, key


def test_audit_js_exposes_slop_metrics(audit_mod):
    """#160: 슬롭 지표(bodyText·반복 카드 그리드·한글 줄 길이)를 실제로 방출한다."""
    js = audit_mod.AUDIT_JS
    for key in (
        "bodyText",
        "repeatedCardGrids",
        "koreanMaxCharsPerLine",
        "koreanHeadingMaxLines",
    ):
        assert key in js, key


def test_parse_args_crops_opt_in(audit_mod, tmp_path):
    args = audit_mod.parse_args(
        ["--url", "https://x.test", "--crops", "--patch-dir", str(tmp_path / "p")]
    )
    assert args.crops is True
    assert args.patch_dir == tmp_path / "p"

    defaults = audit_mod.parse_args(["--url", "https://x.test"])
    assert defaults.crops is False
    assert defaults.patch_dir is None


# ---------------------------------------------------------------------------
# 실제 headless Chromium 스모크 (Playwright)
# ---------------------------------------------------------------------------


def _playwright_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except Exception:  # pragma: no cover - 환경 의존
        return False
    executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-gpu"],
                executable_path=executable,
            )
            browser.close()
        return True
    except Exception:  # pragma: no cover - 브라우저 바이너리 없음
        return False


PLAYWRIGHT_AVAILABLE = _playwright_available()


# ---------------------------------------------------------------------------
# 실제 headless Chromium: P3-lite 슬롭 지표 (#160)
# ---------------------------------------------------------------------------

_SLOP_GRID_CSS = (
    "body{margin:0;font-family:sans-serif}"
    ".grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}"
    ".card{background:#eee;padding:8px}"
)
_SLOP_GRID_SECTION = (
    '<section id="{sid}"><div class="grid">'
    '<div class="card"><h3>하나</h3><p>내용 하나</p></div>'
    '<div class="card"><h3>둘</h3><p>내용 둘</p></div>'
    '<div class="card"><h3>셋</h3><p>내용 셋</p></div>'
    "</div></section>"
)


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_repeated_three_column_grids_two_sections(audit_mod, tmp_path):
    """3열 카드 그리드가 2개 섹션에서 반복되면 repeatedCardGrids에 기록된다."""
    page = tmp_path / "slop_two.html"
    page.write_text(
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        f"<style>{_SLOP_GRID_CSS}</style></head><body><main>"
        + _SLOP_GRID_SECTION.format(sid="s1")
        + _SLOP_GRID_SECTION.format(sid="s2")
        + "</main></body></html>",
        encoding="utf-8",
    )
    report = audit_mod.run_audit(
        [page.as_uri()],
        profile="dom_static",
        viewports=[("1440", 1440, 900, 1)],
        wait_ms=120,
    )
    entry = report["entries"][0]
    grids = entry["repeatedCardGrids"]
    assert len(grids) == 2
    assert {g["signature"] for g in grids} == {"h3+p"}
    assert all(g["cards"] >= 3 and g["columns"] == 3 for g in grids)
    # copy 규칙 입력으로 쓸 bodyText가 함께 방출된다.
    assert "내용 하나" in entry["bodyText"]


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_single_three_column_section_not_flagged(audit_mod, tmp_path):
    """1개 섹션만으로는 repeatedCardGrids가 비어 있다(오탐 방지)."""
    page = tmp_path / "slop_one.html"
    page.write_text(
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        f"<style>{_SLOP_GRID_CSS}</style></head><body><main>"
        + _SLOP_GRID_SECTION.format(sid="s1")
        + "</main></body></html>",
        encoding="utf-8",
    )
    report = audit_mod.run_audit(
        [page.as_uri()],
        profile="dom_static",
        viewports=[("1440", 1440, 900, 1)],
        wait_ms=120,
    )
    assert report["entries"][0]["repeatedCardGrids"] == []


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_korean_measure_flags_long_lines_and_headings(
    audit_mod, tmp_path
):
    page = tmp_path / "korean_long.html"
    page.write_text(
        """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<style>body{margin:0;font-family:sans-serif}</style></head><body><main><section>
<p style="width:380px;font-size:10px;line-height:1.4;word-break:keep-all">민들레 스튜디오는 조용하고 차분한 디자인을 만들며 아주 긴 한국어 본문 문장을 여기에 넣어서 줄 길이를 측정합니다 진짜로 길게 길게 길게 씁니다</p>
<h2 style="width:120px;font-size:16px;line-height:1.4;word-break:keep-all">아주 긴 제목이 여러 줄로 접혀서 네 줄을 넘어가는지 확인하는 긴 제목입니다 정말로 길게 길게 씁니다</h2>
</section></main></body></html>""",
        encoding="utf-8",
    )
    report = audit_mod.run_audit(
        [page.as_uri()],
        profile="dom_static",
        viewports=[("390", 390, 844, 2)],
        wait_ms=120,
    )
    entry = report["entries"][0]
    assert entry["koreanMaxCharsPerLine"] is not None
    assert entry["koreanMaxCharsPerLine"] > 34
    assert entry["koreanHeadingMaxLines"] > 3


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_korean_measure_short_lines_pass(audit_mod, tmp_path):
    page = tmp_path / "korean_short.html"
    page.write_text(
        """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<style>body{margin:0;font-family:sans-serif}</style></head><body><main><section>
<p style="width:200px;font-size:15px;line-height:1.5;word-break:keep-all">짧은 한글 문장입니다. 아주 짧게 씁니다.</p>
<h2 style="width:200px;font-size:18px;line-height:1.4;word-break:keep-all">짧은 제목입니다</h2>
</section></main></body></html>""",
        encoding="utf-8",
    )
    report = audit_mod.run_audit(
        [page.as_uri()],
        profile="dom_static",
        viewports=[("390", 390, 844, 2)],
        wait_ms=120,
    )
    entry = report["entries"][0]
    assert entry["koreanMaxCharsPerLine"] is not None
    assert entry["koreanMaxCharsPerLine"] <= 34
    assert entry["koreanHeadingMaxLines"] <= 3


@pytest.fixture
def good_page(tmp_path):
    page = tmp_path / "good.html"
    page.write_text(
        """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>good</title>
<style>
body{font-family:sans-serif;margin:0;padding:24px}
h1{font-size:32px;word-break:keep-all}
p{font-size:16px;word-break:keep-all;line-height:1.6}
a{display:inline-block;min-width:44px;min-height:44px;padding:10px;border-radius:4px}
button{min-width:44px;min-height:44px;border-radius:4px;font-size:14px}
</style></head><body>
<header><nav><a href="/">홈으로 가기</a></nav></header>
<main><h1>차분한 스튜디오</h1><p>민들레 스튜디오는 조용한 디자인을 만듭니다.</p>
<button>시작하기</button></main></body></html>""",
        encoding="utf-8",
    )
    return page


@pytest.fixture
def bad_page(tmp_path):
    page = tmp_path / "bad.html"
    page.write_text(
        """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>bad</title>
<style>body{margin:0}</style></head><body>
<div style="width:2000px;height:40px">넘치는 블록</div>
<h1>첫 제목</h1><h1>둘째 제목</h1>
<div style="position:relative;height:60px">
  <span style="position:absolute;left:20px;top:10px;font-size:20px">겹치는 텍스트 하나</span>
  <span style="position:absolute;left:24px;top:12px;font-size:20px">겹치는 텍스트 둘</span>
</div>
<img src="missing.png" alt="깨진 이미지">
<p style="font-size:9px">GRAPH-140 MDS-42 /home/ubuntu/secret</p>
<a href="/">x</a>
<script>console.error('boom');</script>
</body></html>""",
        encoding="utf-8",
    )
    return page


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_good_page_passes_core_checks(audit_mod, good_page):
    report = audit_mod.run_audit(
        [good_page.as_uri()],
        profile="dom_static",
        viewports=[("1440", 1440, 900, 1)],
        radius_px=4.0,
        wait_ms=120,
    )
    entry = report["entries"][0]
    assert entry["overflow"] is False
    assert entry["consoleErrors"] == []
    assert entry["pageErrors"] == []
    assert entry["duplicateH1"] is False
    assert entry["h1Count"] == 1
    assert entry["internalLeaks"] == []
    assert entry["brokenImages"] == []
    assert entry["radiusChecked"] is True
    assert entry["radiusMismatches"] == []
    assert entry["koreanWordBreakOk"] is True
    assert entry["smallTextCount"] == 0


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_bad_page_fails_core_checks(audit_mod, bad_page):
    report = audit_mod.run_audit(
        [bad_page.as_uri()],
        profile="dom_static",
        viewports=[("1440", 1440, 900, 1)],
        wait_ms=120,
    )
    entry = report["entries"][0]
    assert entry["overflow"] is True
    assert any("boom" in e for e in entry["consoleErrors"])
    assert entry["duplicateH1"] is True
    assert entry["brokenImages"], "깨진 이미지가 감지되어야 한다"
    assert entry["internalLeaks"], "내부 ID 누출이 감지되어야 한다"
    assert entry["smallTextCount"] > 0

    checks = {f["check"] for f in report["summary"]["failures"]}
    assert {
        "horizontal_overflow",
        "console_errors",
        "broken_images",
        "duplicate_h1",
        "internal_leak",
        "micro_text",
    } <= checks


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_bad_page_records_overlap_rect_and_crops(
    audit_mod, tmp_path, bad_page
):
    """#159: text_overlap rect가 실제 픽셀과 일치하고 네이티브 크롭이 만들어져야 한다."""
    from PIL import Image

    shots = tmp_path / "shots"
    report = audit_mod.run_audit(
        [bad_page.as_uri()],
        profile="dom_static",
        viewports=[("1440", 1440, 900, 1)],
        wait_ms=150,
        crops=True,
        patch_dir=shots,
    )
    entry = report["entries"][0]
    assert entry["dpr"] == 1
    assert entry["scrollY"] == 0
    assert entry.get("fullPageScreenshot")
    assert entry["crops"] is True

    overlaps = entry["overlaps"]
    assert overlaps, "겹치는 텍스트가 감지되어야 한다"
    assert isinstance(overlaps[0].get("rect"), dict)

    regions = [r for r in entry["regions"] if r["kind"] == "text_overlap"]
    assert regions, "text_overlap region이 있어야 한다"
    region = regions[0]
    assert region["w"] > 0 and region["h"] > 0
    assert region["ref"] == "overlaps"

    # rect가 실제 픽셀과 일치하는지: 그 영역 안에 글자(비-흰색) 픽셀이 있어야 한다.
    full = Path(entry["fullPageScreenshot"])
    assert full.is_file()
    with Image.open(full) as image:
        crop = image.crop(
            (
                region["x"],
                region["y"],
                region["x"] + region["w"],
                region["y"] + region["h"],
            )
        )
        assert crop.convert("L").getextrema()[0] < 200

    patches = zoom_patches.crop_patches(
        full, [region], tmp_path / "patches", dpr=entry["viewport"]["dpr"]
    )
    assert len(patches) == 1
    with Image.open(patches[0]["path"]) as patch:
        assert patch.size == (
            patches[0]["box"]["w"],
            patches[0]["box"]["h"],
        )

    offline = zoom_patches.patches_from_audit(report, tmp_path / "offline")
    assert offline, "감사 리포트만으로도 크롭이 재현되어야 한다"
    assert offline[0]["kind"] == "text_overlap"


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_good_page_produces_zero_zoom_regions(
    audit_mod, tmp_path, good_page
):
    shots = tmp_path / "shots"
    report = audit_mod.run_audit(
        [good_page.as_uri()],
        profile="dom_static",
        viewports=[("390", 390, 844, 2)],
        wait_ms=150,
        crops=True,
        patch_dir=shots,
    )
    entry = report["entries"][0]
    assert entry["dpr"] == 2
    assert entry["regions"] == []
    assert zoom_patches.regions_from_audit(report) == []
    assert zoom_patches.patches_from_audit(report, tmp_path / "patches") == []


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_real_chromium_scroll_end_state_detects_hidden_heading(audit_mod, tmp_path):
    page = tmp_path / "scroll.html"
    page.write_text(
        """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<style>body{margin:0;height:3000px;word-break:keep-all}</style></head><body>
<h1 data-act-heading style="opacity:0.2">끝까지 스크롤하면 사라지는 Act 제목</h1>
<div style="height:2900px"></div></body></html>""",
        encoding="utf-8",
    )
    report = audit_mod.run_audit(
        [page.as_uri()],
        profile="dom_static",
        viewports=[("1440", 1440, 900, 1)],
        scroll_fractions=[0.0, 0.96],
        wait_ms=120,
    )
    end_entries = [e for e in report["entries"] if e["scrollFraction"] >= 0.85]
    assert end_entries, "끝 스크롤 항목이 있어야 한다"
    entry = end_entries[0]
    assert entry["endStateHeadingOpacityOk"] is False
    assert entry["lowOpacityHeadings"]
    assert entry["motionStateOnlyViolations"]
    # 시작 상태에서는 끝 상태 지표가 측정되지 않는다(null)
    start = [e for e in report["entries"] if e["scrollFraction"] < 0.85][0]
    assert start["endStateHeadingOpacityOk"] is None


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_run_live_audit_adapter_end_to_end(tmp_path, good_page):
    out_dir = tmp_path / "audit"
    report = live_audit.run_live_audit(
        [good_page.as_uri()],
        profile="dom_static",
        viewports=["1440x900"],
        wait_ms=120,
        out_dir=out_dir,
        check=True,
    )
    assert (out_dir / "dom_audit.json").is_file()
    assert report["summary"]["passed"] is True
    attached = live_audit.attach_dom_audit({"id": "A"}, report)
    assert attached["dom_audit"]["entries"][0]["tag"]


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_run_live_audit_check_false_returns_failing_report(tmp_path, bad_page):
    report = live_audit.run_live_audit(
        [bad_page.as_uri()],
        profile="dom_static",
        viewports=["1440x900"],
        wait_ms=120,
        check=False,
    )
    assert report["summary"]["passed"] is False
    assert report["summary"]["failure_count"] > 0


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_run_live_audit_check_true_raises_on_gate_failure(bad_page):
    with pytest.raises(live_audit.LiveAuditError):
        live_audit.run_live_audit(
            [bad_page.as_uri()],
            profile="dom_static",
            viewports=["1440x900"],
            wait_ms=120,
            check=True,
        )


# ---------------------------------------------------------------------------
# CLI: --fail-on-gate 종료 코드
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_cli_fail_on_gate_exit_codes(audit_mod, tmp_path, good_page, bad_page):
    good_out = tmp_path / "good.json"
    assert (
        audit_mod.main(
            [
                "--url",
                good_page.as_uri(),
                "--viewport",
                "1440x900",
                "--wait-ms",
                "120",
                "--out",
                str(good_out),
                "--fail-on-gate",
            ]
        )
        == 0
    )

    bad_out = tmp_path / "bad.json"
    assert (
        audit_mod.main(
            [
                "--url",
                bad_page.as_uri(),
                "--viewport",
                "1440x900",
                "--wait-ms",
                "120",
                "--out",
                str(bad_out),
                "--fail-on-gate",
            ]
        )
        == 1
    )
    assert json.loads(bad_out.read_text(encoding="utf-8"))["summary"]["passed"] is False


@pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium 미설치")
def test_cli_cli_reports_without_gate_flag(audit_mod, tmp_path, bad_page):
    out = tmp_path / "bad.json"
    assert (
        audit_mod.main(
            [
                "--url",
                bad_page.as_uri(),
                "--viewport",
                "1440x900",
                "--wait-ms",
                "120",
                "--out",
                str(out),
            ]
        )
        == 0
    )
