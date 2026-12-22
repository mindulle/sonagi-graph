"""Unit and integration tests for scripts/winner_handoff_pack.py (Track A & Track B)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "winner_handoff_pack.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("winner_handoff_pack", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["winner_handoff_pack"] = mod
    spec.loader.exec_module(mod)
    return mod


whp = _load_module()

HAS_TRACK_B_TOOLCHAIN = all(
    shutil.which(cmd)
    for cmd in ("vectorcraft-cli", "gs", "pdfinfo", "pdffonts", "pdftoppm")
)
HAS_NODE = shutil.which("node") is not None


# =============================================================================
# TRACK B: UNIT TESTS (SPEC VALIDATION, PARSERS, FAIL-CLOSED VERIFY GATES)
# =============================================================================


def test_ean13_check_digit_and_encoding() -> None:
    code, bits = whp.encode_ean13("880984210012")
    assert code == "8809842100129"
    assert len(bits) == 95
    assert bits.startswith("101")
    assert bits.endswith("101")
    assert bits[45:50] == "01010"

    # Rejects wrong check digit
    with pytest.raises(ValueError, match="Invalid EAN-13 check digit"):
        whp.encode_ean13("8809842100120")


def test_validate_print_spec_rejects_bad_margins_bleed_tac_and_k100() -> None:
    spec = whp.default_dripbag_spec()
    assert whp.validate_print_spec(spec) == []

    bad_safe = whp.default_dripbag_spec()
    bad_safe["safe_margin_mm"] = 3.0
    errs = whp.validate_print_spec(bad_safe)
    assert any("Safe margin" in e for e in errs)

    bad_bleed = whp.default_dripbag_spec()
    bad_bleed["bleed_mm"] = 1.5
    errs = whp.validate_print_spec(bad_bleed)
    assert any("Bleed" in e for e in errs)

    bad_tac = whp.default_dripbag_spec()
    bad_tac["swatches"]["RICH_BAD"] = {"c": 90, "m": 85, "y": 80, "k": 85}
    errs = whp.validate_print_spec(bad_tac)
    assert any("TAC" in e and "RICH_BAD" in e for e in errs)

    bad_k100 = whp.default_dripbag_spec()
    bad_k100["swatches"]["K100_TEXT"] = {"c": 40, "m": 30, "y": 30, "k": 100}
    errs = whp.validate_print_spec(bad_k100)
    assert any("K100_TEXT" in e for e in errs)

    bad_spot = whp.default_dripbag_spec()
    del bad_spot["spot_swatches"]["DIELINE_CUT"]
    errs = whp.validate_print_spec(bad_spot)
    assert any("DIELINE_CUT" in e for e in errs)


def test_parsers_pdfinfo_pdffonts_and_gs_inkcov() -> None:
    sample_pdfinfo = """
Title:           test
Pages:           1
MediaBox:            0.00     0.00   336.97   461.56
BleedBox:           18.25    29.45   318.72   443.31
TrimBox:            26.75    37.95   310.22   434.80
PDF version:     1.6
PDF subtype:    PDF/X-4
"""
    meta = whp.parse_pdfinfo_boxes(sample_pdfinfo)
    assert meta["pdf_subtype"] == "PDF/X-4"
    assert meta["pages"] == 1
    assert "TrimBox" in meta["boxes_pt"]
    assert "BleedBox" in meta["boxes_pt"]

    empty_fonts = """
name                                 type              encoding         emb sub uni object ID
------------------------------------ ----------------- ---------------- --- --- --- ---------
"""
    assert whp.parse_pdffonts(empty_fonts) == []

    bad_fonts_raw = """
name                                 type              encoding         emb sub uni object ID
------------------------------------ ----------------- ---------------- --- --- --- ---------
ABCDEF+NotoSansKR-Regular            CID TrueType      Identity-H       yes yes yes     12  0
[none]                               Type 3            Custom           yes no  no      18  0
Helvetica                            Type 1            Standard         no  no  no      21  0
"""
    parsed = whp.parse_pdffonts(bad_fonts_raw)
    assert len(parsed) == 3
    assert parsed[0]["type"] == "CID TrueType"
    assert parsed[1]["type"] == "Type 3"
    assert parsed[2]["emb"] == "no"

    inkcov_raw = " 0.77642  0.77642  0.77398  0.34210 CMYK OK\n"
    pages = whp.parse_gs_inkcov(inkcov_raw)
    assert len(pages) == 1
    assert pages[0]["k"] == pytest.approx(0.34210)


def _passing_gate_inputs() -> dict:
    # Exact 100x140mm TrimBox + 3mm BleedBox on all 4 sides
    trim_x0, trim_y0 = 26.75, 37.95
    trim_x1 = trim_x0 + whp.mm_to_pt(100.0)
    trim_y1 = trim_y0 + whp.mm_to_pt(140.0)
    b = whp.mm_to_pt(3.0)
    return {
        "pdfinfo_meta": {
            "pdf_subtype": "PDF/X-4",
            "pages": 1,
            "boxes_pt": {
                "TrimBox": (trim_x0, trim_y0, trim_x1, trim_y1),
                "BleedBox": (trim_x0 - b, trim_y0 - b, trim_x1 + b, trim_y1 + b),
            },
        },
        "fonts": [],
        "inkcov_pages": [{"c": 0.5, "m": 0.4, "y": 0.5, "k": 0.3, "sum": 1.7}],
        "peak_tac_pct": 190.2,
        "prepress_tokens": {
            "has_gts_pdfx": True,
            "separations": ["DIELINE_CUT", "DIELINE_FOLD"],
            "has_overprint_stroke": True,
            "has_overprint_fill": True,
            "has_ocg_layers": True,
            "detected_layers": list(whp.REQUIRED_PRINT_LAYERS),
        },
        "expected_width_mm": 100.0,
        "expected_height_mm": 140.0,
        "expected_bleed_mm": 3.0,
        "max_tac_pct": 300.0,
    }


def test_evaluate_print_gates_pass_and_all_failure_cases() -> None:
    # 1. Clean pass
    ok = whp.evaluate_print_gates(**_passing_gate_inputs())
    assert ok["passed"] is True
    assert ok["failures"] == []

    # 2. TAC > 300% fails closed
    tac_fail_in = _passing_gate_inputs()
    tac_fail_in["peak_tac_pct"] = 335.4
    tac_fail = whp.evaluate_print_gates(**tac_fail_in)
    assert tac_fail["passed"] is False
    assert any("Total Area Coverage" in f for f in tac_fail["failures"])

    # 3. Bleed tolerance mismatch (> ±0.2mm) fails closed
    bleed_fail_in = _passing_gate_inputs()
    tx0, ty0, tx1, ty1 = bleed_fail_in["pdfinfo_meta"]["boxes_pt"]["TrimBox"]
    bleed_fail_in["pdfinfo_meta"]["boxes_pt"]["BleedBox"] = (tx0, ty0, tx1, ty1)
    bleed_fail = whp.evaluate_print_gates(**bleed_fail_in)
    assert bleed_fail["passed"] is False
    assert any("BleedBox" in f for f in bleed_fail["failures"])

    # 4. Unoutlined / Type 3 font fails closed
    font_fail_in = _passing_gate_inputs()
    font_fail_in["fonts"] = [
        {
            "name": "FakeBitmapFont",
            "type": "Type 3",
            "encoding": "Custom",
            "emb": "no",
            "sub": "no",
            "uni": "no",
            "object_id": "10 0",
        }
    ]
    font_fail = whp.evaluate_print_gates(**font_fail_in)
    assert font_fail["passed"] is False
    assert any("Type 3" in f for f in font_fail["failures"])
    assert any("Unembedded" in f for f in font_fail["failures"])
    assert any("unoutlined" in f for f in font_fail["failures"])

    # 5. Missing spot plate or missing overprint fails closed
    spot_fail_in = _passing_gate_inputs()
    spot_fail_in["prepress_tokens"]["separations"] = ["DIELINE_CUT"]
    spot_fail_in["prepress_tokens"]["has_overprint_stroke"] = False
    spot_fail = whp.evaluate_print_gates(**spot_fail_in)
    assert spot_fail["passed"] is False
    assert any("DIELINE_FOLD" in f for f in spot_fail["failures"])
    assert any("Overprint" in f for f in spot_fail["failures"])

    # 6. Missing OCG layers fails closed
    layer_fail_in = _passing_gate_inputs()
    layer_fail_in["prepress_tokens"]["detected_layers"] = ["art", "text"]
    layer_fail = whp.evaluate_print_gates(**layer_fail_in)
    assert layer_fail["passed"] is False
    assert any("OCG layers" in f for f in layer_fail["failures"])


# =============================================================================
# TRACK A: UNIT + INTEGRATION TESTS (WEB-FIGMA-PREP, LEAKS, SLICING, JS SYNTAX)
# =============================================================================


def _make_sample_web_site(
    root: Path,
    *,
    num_sections: int = 4,
    include_local_font_leak: bool = False,
    include_house_token_leak: bool = False,
    missing_image: bool = False,
) -> Path:
    site_dir = root / "site"
    assets_dir = site_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    # Create a real raster image and an SVG icon
    img_path = assets_dir / "hero-photo.png"
    Image.new("RGB", (640, 480), color=(47, 72, 59)).save(img_path)

    svg_path = assets_dir / "badge.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<circle cx="16" cy="16" r="14" fill="#2F483B"/></svg>',
        encoding="utf-8",
    )

    leak_css = ""
    if include_local_font_leak:
        leak_css += """
  @font-face {
    font-family: 'Pretendard';
    src: url('/home/ubuntu/mindulle-design-system/fonts/Pretendard-Regular.ttf') format('truetype');
  }
"""
    if include_house_token_leak:
        leak_css += "  .bad { color: var(--mds-ink-primary); } /* GRAPH-176 */\n"

    sections_html = []
    for i in range(1, num_sections + 1):
        img_tag = ""
        if i == 1:
            img_tag = '<img src="./assets/hero-photo.png" alt="대표 히어로 사진"/>'
        elif i == 2 and missing_image:
            img_tag = '<img src="./assets/does-not-exist.jpg" alt="누락 이미지"/>'
        elif i == 2:
            img_tag = '<img src="./assets/badge.svg" alt="배지 아이콘"/>'
        sections_html.append(
            f'<section id="sec-{i}" class="sec-pad"><h2>섹션 {i} 제목</h2>{img_tag}</section>'
        )

    html = f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>샘플 브랜드 랜딩 페이지</title>
  <style>
{leak_css}
    :root {{
      --bg: #FBF9F5;
      --ink: #22201E;
      --accent: #2F483B;
      --font-sans: 'Pretendard', 'Noto Sans KR', sans-serif;
    }}
    html {{ word-break: keep-all; }}
    body {{ overflow-x: clip; font-family: var(--font-sans); }}
    @media (max-width: 640px) {{ .wrap {{ padding: 0 20px; }} }}
  </style>
</head>
<body>
  <header><nav><a href="#sec-1">소개</a></nav></header>
  <main>
    {"".join(sections_html)}
  </main>
  <footer>샘플 브랜드</footer>
</body>
</html>
"""
    (site_dir / "index.html").write_text(html, encoding="utf-8")
    return root


def test_web_figma_prep_end_to_end_and_js_syntax(tmp_path: Path) -> None:
    src_root = _make_sample_web_site(
        tmp_path / "input",
        num_sections=10,  # >6000px triggers slicing!
        include_local_font_leak=True,
    )
    out_dir = tmp_path / "out"

    manifest = whp.run_web_figma_prep(
        src=src_root,
        out_dir=out_dir,
        max_slice_height_px=6000,
        strict_leaks=False,
        create_zip=True,
        probe_figma=False,
        measure_dom=False,
    )

    pack_dir = out_dir / "winner_pack"
    assert (pack_dir / "handoff_manifest.json").is_file()
    assert (pack_dir / "FONTS_AND_LICENSE_KO.txt").is_file()
    assert (pack_dir / "figma_console_cleanup.js").is_file()
    assert (pack_dir / "section_index.json").is_file()
    assert (pack_dir / "slices").is_dir()

    # Landmarks & long detail page slicing (>6000px)
    assert manifest["landmarks"]["header"] is True
    assert manifest["landmarks"]["footer"] is True
    assert manifest["landmarks"]["section_count"] == 10
    assert manifest["slice_plan"]["needs_slicing"] is True
    assert manifest["slice_plan"]["slice_count"] >= 2

    # Assets collected with dimensions & SHA-256
    assert manifest["assets"]["collected_count"] == 2
    assert manifest["assets"]["missing"] == []
    by_name = {Path(a["packed_path"]).name: a for a in manifest["assets"]["collected"]}
    assert by_name["hero-photo.png"]["width_px"] == 640
    assert by_name["hero-photo.png"]["height_px"] == 480
    assert by_name["badge.svg"]["viewBox"] == "0 0 32 32"

    # Leak audit detected source local font leak and sanitized packaged HTML
    assert manifest["leak_audit"]["source_leak_count"] >= 1
    assert manifest["leak_audit"]["packaged_leak_count"] == 0

    # Fonts license file contains commercial-free Pretendard & Noto Sans KR
    fonts_txt = (pack_dir / "FONTS_AND_LICENSE_KO.txt").read_text(encoding="utf-8")
    assert "Pretendard" in fonts_txt
    assert "SIL Open Font License 1.1" in fonts_txt

    # Generated JS contains all 4 required delivery pages & textAutoResize="HEIGHT"
    js_src = (pack_dir / "figma_console_cleanup.js").read_text(encoding="utf-8")
    for page_name in ("01. Cover", "02. Desktop (1440)", "03. Mobile (390)", "04. Style Guide"):
        assert page_name in js_src
    assert 'textAutoResize = "HEIGHT"' in js_src

    if HAS_NODE:
        assert manifest["figma_cleanup_script"]["node_syntax_check"]["passed"] is True
        proc = subprocess.run(
            ["node", "--check", str(pack_dir / "figma_console_cleanup.js")],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr

    # Zip bundle created and non-empty
    zip_path = out_dir / manifest["zip_bundle"]["path"]
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert "winner_pack/figma_console_cleanup.js" in names
        assert "winner_pack/FONTS_AND_LICENSE_KO.txt" in names
        assert "winner_pack/assets/hero-photo.png" in names


def test_web_figma_prep_fails_closed_on_unresolved_house_leak_and_missing_asset(
    tmp_path: Path,
) -> None:
    src_leak = _make_sample_web_site(
        tmp_path / "leak_site",
        include_house_token_leak=True,
    )
    with pytest.raises(whp.HandoffGateError, match="Unresolved leaks"):
        whp.run_web_figma_prep(
            src=src_leak,
            out_dir=tmp_path / "out_leak",
            probe_figma=False,
        )

    src_missing = _make_sample_web_site(
        tmp_path / "missing_site",
        missing_image=True,
    )
    with pytest.raises(whp.HandoffGateError, match="Missing local assets"):
        whp.run_web_figma_prep(
            src=src_missing,
            out_dir=tmp_path / "out_missing",
            probe_figma=False,
        )


def test_web_figma_prep_strict_leaks_rejects_auto_sanitized_source(tmp_path: Path) -> None:
    src_root = _make_sample_web_site(
        tmp_path / "strict_site",
        include_local_font_leak=True,
    )
    with pytest.raises(whp.HandoffGateError, match="Strict leak mode"):
        whp.run_web_figma_prep(
            src=src_root,
            out_dir=tmp_path / "out_strict",
            strict_leaks=True,
            probe_figma=False,
        )


# =============================================================================
# TRACK B: LIVE END-TO-END INTEGRATION TEST (RUNS WHEN HOST PRINT TOOLS EXIST)
# =============================================================================


@pytest.mark.skipif(
    not HAS_TRACK_B_TOOLCHAIN,
    reason="Requires vectorcraft-cli, gs, pdfinfo, pdffonts, and pdftoppm on PATH",
)
def test_print_cmyk_end_to_end_live_integration(tmp_path: Path) -> None:
    out_dir = tmp_path / "print_out"
    manifest = whp.run_print_cmyk(out_dir=out_dir, dpi=150)

    assert manifest["track"] == "track_b_print_cmyk"
    assert manifest["verification"]["passed"] is True
    assert manifest["verification"]["failures"] == []

    checks = manifest["verification"]["checks"]
    assert checks["pdfx4"]["passed"] is True
    assert checks["geometry"]["passed"] is True
    assert checks["fonts"]["total_fonts"] == 0
    assert checks["cmyk_tac"]["passed"] is True
    assert checks["cmyk_tac"]["peak_tac_pct"] <= 300.0
    assert checks["spot_and_overprint"]["passed"] is True
    assert "DIELINE_CUT" in checks["spot_and_overprint"]["found_separations"]
    assert "DIELINE_FOLD" in checks["spot_and_overprint"]["found_separations"]
    assert checks["layers"]["passed"] is True

    # Files exist with non-empty SHA-256
    assert (out_dir / "yeomyeong_dripbag_100x140_print_x4.pdf").is_file()
    assert (out_dir / "yeomyeong_dripbag_100x140_editable.ai").is_file()
    assert (out_dir / "HANDOFF_README_KO.txt").is_file()
    assert (out_dir / "handoff_manifest.json").is_file()
    assert len(manifest["verification"]["verification_pngs"]) == 1
    assert manifest["ai_info"]["color_mode"] == "cmyk"
    assert manifest["ai_info"]["fonts"] == []

    # Verify standalone CLI `verify-print` returns exit code 0 on the generated PDF
    rc = whp.main(
        [
            "verify-print",
            str(out_dir / "yeomyeong_dripbag_100x140_print_x4.pdf"),
            "--width-mm",
            "100",
            "--height-mm",
            "140",
            "--bleed-mm",
            "3.0",
            "--max-tac",
            "300",
        ]
    )
    assert rc == 0

    # Verify standalone CLI `verify-print` fails closed (exit code 2) if max-tac is impossibly low
    rc_fail = whp.main(
        [
            "verify-print",
            str(out_dir / "yeomyeong_dripbag_100x140_print_x4.pdf"),
            "--width-mm",
            "100",
            "--height-mm",
            "140",
            "--bleed-mm",
            "3.0",
            "--max-tac",
            "50",
        ]
    )
    assert rc_fail == 2
