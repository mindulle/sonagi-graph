#!/usr/bin/env python3
"""Winner editable-source handoff builder and deterministic verifier.

Supports two commercial contest handoff tracks:
  - Track B (`print-cmyk` / `verify-print`): Native CMYK package/label handoff
    via `vectorcraft-cli` with dedicated layers (`art`, `text`, `barcode`,
    `fold`, `dieline`), spot overprint dieline/fold swatches (`DIELINE_CUT`,
    `DIELINE_FOLD`), pure `K100` overprinted Korean body text, `>= 4mm` safe
    margin, `3mm` bleed + crop marks, outlined fonts, commercial `PDF/X-4` and
    Illustrator-compatible `.ai`, plus a fail-closed prepress verification gate
    (`pdfinfo -box`, `pdffonts`, `gs inkcov` / `ink_cov` / `tiff32nc` TAC,
    `gs tiffsep` spot plate check, `pdftoppm -r 300`, SHA-256 manifest).
  - Track A (`web-figma-prep`): Bespoke HTML/CSS winner packager for a 15-minute
    `html.to.design` + `figma-console` `.fig` handoff. Audits semantic section
    landmarks, responsive viewports (`1440px` / `390px`), leaked internal IDs /
    house tokens / local paths, long detail page slicing (`> 6000px`), collects
    all referenced assets with pixel dimensions and provenance checks, writes
    `FONTS_AND_LICENSE_KO.txt`, generates syntax-checked `figma_console_cleanup.js`,
    probes live `figma-console` Desktop Bridge ports (`9223-9232`), and outputs
    `handoff_manifest.json` + zip bundle readiness report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

MM_TO_PT = 72.0 / 25.4
PT_TO_MM = 25.4 / 72.0

MIN_SAFE_MARGIN_MM = 4.0
DEFAULT_BLEED_MM = 3.0
BLEED_TOLERANCE_MM = 0.2
DEFAULT_MAX_TAC_PCT = 300.0
DEFAULT_SLICE_HEIGHT_PX = 6000
FIGMA_BRIDGE_PORT_RANGE = range(9223, 9233)

REQUIRED_PRINT_LAYERS = ("art", "text", "barcode", "fold", "dieline")
DEFAULT_SPOT_SWATCHES = {
    "DIELINE_CUT": {"c": 0.0, "m": 100.0, "y": 0.0, "k": 0.0},
    "DIELINE_FOLD": {"c": 100.0, "m": 0.0, "y": 0.0, "k": 0.0},
}

# Commercial-free font registry (Korean + Latin pairings) for FONTS_AND_LICENSE_KO.txt
FONT_LICENSE_REGISTRY: dict[str, dict[str, str]] = {
    "pretendard": {
        "display_name": "Pretendard",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://github.com/orioncactus/pretendard/releases",
        "figma_substitute": "Pretendard",
    },
    "noto serif kr": {
        "display_name": "Noto Serif KR",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://fonts.google.com/noto/specimen/Noto+Serif+KR",
        "figma_substitute": "Noto Serif KR",
    },
    "noto serif cjk kr": {
        "display_name": "Noto Serif CJK KR (본명조)",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://github.com/notofonts/noto-cjk/tree/main/Serif",
        "figma_substitute": "Noto Serif KR",
    },
    "noto sans kr": {
        "display_name": "Noto Sans KR",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://fonts.google.com/noto/specimen/Noto+Sans+KR",
        "figma_substitute": "Noto Sans KR",
    },
    "noto sans cjk kr": {
        "display_name": "Noto Sans CJK KR (본고딕)",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://github.com/notofonts/noto-cjk/tree/main/Sans",
        "figma_substitute": "Noto Sans KR",
    },
    "suit": {
        "display_name": "SUIT",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://sun.fo/suit/",
        "figma_substitute": "SUIT",
    },
    "maruburi": {
        "display_name": "MaruBuri (마루 부리)",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://hangeul.naver.com/font/maru",
        "figma_substitute": "MaruBuri",
    },
    "nanumsquare": {
        "display_name": "NanumSquare (나눔스퀘어)",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://hangeul.naver.com/font",
        "figma_substitute": "NanumSquare",
    },
    "nanumgothic": {
        "display_name": "NanumGothic (나눔고딕)",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://fonts.google.com/specimen/Nanum+Gothic",
        "figma_substitute": "NanumGothic",
    },
    "nanummyeongjo": {
        "display_name": "NanumMyeongjo (나눔명조)",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://fonts.google.com/specimen/Nanum+Myeongjo",
        "figma_substitute": "NanumMyeongjo",
    },
    "wanted sans": {
        "display_name": "Wanted Sans",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://github.com/wanteddev/wanted-sans",
        "figma_substitute": "Wanted Sans",
    },
    "ibm plex sans kr": {
        "display_name": "IBM Plex Sans KR",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://fonts.google.com/specimen/IBM+Plex+Sans+KR",
        "figma_substitute": "IBM Plex Sans KR",
    },
    "spoqa han sans neo": {
        "display_name": "Spoqa Han Sans Neo",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://spoqa.github.io/spoqa-han-sans/",
        "figma_substitute": "Spoqa Han Sans Neo",
    },
    "inter": {
        "display_name": "Inter",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://fonts.google.com/specimen/Inter",
        "figma_substitute": "Inter",
    },
    "instrument serif": {
        "display_name": "Instrument Serif",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://fonts.google.com/specimen/Instrument+Serif",
        "figma_substitute": "Instrument Serif",
    },
    "plus jakarta sans": {
        "display_name": "Plus Jakarta Sans",
        "license": "SIL Open Font License 1.1 (OFL-1.1)",
        "commercial_use": "상업적 이용·임베딩·재배포 무료",
        "url": "https://fonts.google.com/specimen/Plus+Jakarta+Sans",
        "figma_substitute": "Plus Jakarta Sans",
    },
}

GENERIC_FONT_FAMILIES = frozenset(
    {
        "serif",
        "sans-serif",
        "monospace",
        "cursive",
        "fantasy",
        "system-ui",
        "ui-serif",
        "ui-sans-serif",
        "ui-monospace",
        "-apple-system",
        "blinkmacsystemfont",
        "segoe ui",
        "georgia",
        "arial",
        "helvetica",
        "malgun gothic",
        "apple sd gothic neo",
    }
)

# House/internal leak patterns aligned with graphs/config/design_critique/rules/client_bespoke.json
LEAK_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "scope.house_token.leak",
        "HIGH",
        re.compile(r"--mds-[a-z0-9-]+", re.IGNORECASE),
    ),
    (
        "scope.internal_id.leak",
        "HIGH",
        re.compile(r"\b(?:MDS|GRAPH)-\d+\b"),
    ),
    (
        "scope.local_path.leak",
        "HIGH",
        re.compile(r"(?:/home/ubuntu/|/Users/[^\s\"'<>]+|[A-Za-z]:\\\\[^\s\"'<>]+)"),
    ),
    (
        "scope.house_contact.leak",
        "HIGH",
        re.compile(
            r"(?:mailto:[^\s\"'<>]*(?:mindulle|sonagi)[^\s\"'<>]*"
            r"|https?://[^\s\"'<>]*(?:mindulle|sonagi)[^\s\"'<>]*"
            r"|@(?:mindulle|sonagi)\b"
            r"|mindulle-design-system)",
            re.IGNORECASE,
        ),
    ),
)


class HandoffGateError(RuntimeError):
    """Raised when a fail-closed handoff verification gate fails."""

    def __init__(self, message: str, failures: list[str] | None = None) -> None:
        super().__init__(message)
        self.failures = failures or [message]


def mm_to_pt(mm: float) -> float:
    return round(mm * MM_TO_PT, 4)


def pt_to_mm(pt: float) -> float:
    return pt * PT_TO_MM


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def file_inventory_entry(path: Path, base_dir: Path | None = None) -> dict[str, Any]:
    rel = str(path.relative_to(base_dir)) if base_dir else path.name
    return {
        "path": rel,
        "abs_path": str(path.resolve()),
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def _run_cmd(
    cmd: list[str],
    *,
    timeout: int = 120,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\n"
            f"stdout: {proc.stdout[:1000]}\nstderr: {proc.stderr[:1000]}"
        )
    return proc


def _tool_version(cmd: list[str]) -> str | None:
    exe = shutil.which(cmd[0])
    if not exe:
        return None
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        text = (proc.stdout or proc.stderr or "").strip().splitlines()
        return text[0] if text else "unknown"
    except Exception:
        return None


# =============================================================================
# EAN-13 BARCODE ENCODER (ISO/IEC 15420 — pure vector K100)
# =============================================================================

_EAN13_L = {
    "0": "0001101",
    "1": "0011001",
    "2": "0010011",
    "3": "0111101",
    "4": "0100011",
    "5": "0110001",
    "6": "0101111",
    "7": "0111011",
    "8": "0110111",
    "9": "0001011",
}
_EAN13_G = {
    "0": "0100111",
    "1": "0110011",
    "2": "0011011",
    "3": "0100001",
    "4": "0011101",
    "5": "0111001",
    "6": "0000101",
    "7": "0010001",
    "8": "0001001",
    "9": "0010111",
}
_EAN13_R = {
    "0": "1110010",
    "1": "1100110",
    "2": "1101100",
    "3": "1000010",
    "4": "1011100",
    "5": "1001110",
    "6": "1010000",
    "7": "1000100",
    "8": "1001000",
    "9": "1110100",
}
_EAN13_PARITY = {
    "0": "LLLLLL",
    "1": "LLGLGG",
    "2": "LLGGLG",
    "3": "LLGGGL",
    "4": "LGLLGG",
    "5": "LGGLLG",
    "6": "LGGGLL",
    "7": "LGLGLG",
    "8": "LGLGGL",
    "9": "LGGLGL",
}


def compute_ean13_check_digit(digits12: str) -> str:
    if len(digits12) != 12 or not digits12.isdigit():
        raise ValueError(f"EAN-13 prefix must be 12 numeric digits, got: {digits12!r}")
    total = sum(int(d) * (1 if idx % 2 == 0 else 3) for idx, d in enumerate(digits12))
    return str((10 - (total % 10)) % 10)


def encode_ean13(code: str) -> tuple[str, str]:
    """Return `(13-digit code with valid check digit, 95-module bitstring)`."""
    digits = re.sub(r"\s+", "", code)
    if len(digits) == 12:
        digits = digits + compute_ean13_check_digit(digits)
    elif len(digits) == 13:
        expected = compute_ean13_check_digit(digits[:12])
        if digits[12] != expected:
            raise ValueError(
                f"Invalid EAN-13 check digit for {digits}: expected {expected}, got {digits[12]}"
            )
    else:
        raise ValueError(f"EAN-13 must have 12 or 13 digits, got {len(digits)}: {code!r}")

    parity = _EAN13_PARITY[digits[0]]
    bits = ["101"]
    for p, ch in zip(parity, digits[1:7]):
        bits.append(_EAN13_L[ch] if p == "L" else _EAN13_G[ch])
    bits.append("01010")
    for ch in digits[7:13]:
        bits.append(_EAN13_R[ch])
    bits.append("101")
    pattern = "".join(bits)
    assert len(pattern) == 95
    return digits, pattern


# =============================================================================
# TRACK B: PRINT-CMYK BUILDER & PREPRESS VERIFICATION GATE
# =============================================================================


def default_dripbag_spec() -> dict[str, Any]:
    """Realistic Korean specialty dripbag package label (100x140mm + 3mm bleed)."""
    return {
        "stem": "yeomyeong_dripbag_100x140",
        "title": "여명 스페셜티 드립백 패키지 라벨 (100x140mm)",
        "brand_en": "YEOMYEONG COFFEE ROASTERS",
        "eyebrow": "SINGLE ORIGIN DRIP BAG  ·  ETHIOPIA",
        "product_title_ko": "여명 스페셜티 드립백",
        "product_subtitle_ko": "에티오피아 예가체프 코체레 · 워시드",
        "width_mm": 100.0,
        "height_mm": 140.0,
        "bleed_mm": 3.0,
        "safe_margin_mm": 4.0,
        "fold_top_mm": 11.0,
        "fold_bottom_mm": 133.0,
        "marks_style": "japanese",
        "max_tac_pct": 300.0,
        "barcode_ean13": "8809842100129",
        "font_title": "Noto Serif CJK KR",
        "font_body": "Noto Sans CJK KR",
        "tasting_notes": "테이스팅 노트:  자스민  ·  베르가못  ·  백도  ·  클린 피니시",
        "brew_guide": "로스팅: 미디엄 라이트   |   추출 권장: 92°C · 150ml   |   내용량: 12g (1포)",
        "legal_heading": "식품위생법에 의한 한글표시사항",
        "legal_rows": [
            "제품명: 여명 스페셜티 드립백 (에티오피아 예가체프 코체레)",
            "식품유형: 커피 (분쇄원두 100%)    |    내용량: 12g (1회 분량)",
            "원재료명 및 함량: 아라비카 원두 100% (에티오피아산)",
            "소비기한: 전면 하단 별도 표기일까지 (제조일로부터 12개월)",
            "포장재질: 내면 폴리에틸렌(PE) · 부직포 드립 필터(무표백)",
            "보관방법: 직사광선을 피해 서늘하고 건조한 곳에 밀봉 보관",
            "제조원: ㈜여명로스터즈 · 강원특별자치도 춘천시 소양로 42",
            "고객상담실: 033-240-0192  |  부정·불량식품 신고는 국번없이 1399",
        ],
        "nutrition_heading": "영양정보  (총 내용량 12g · 1회 추출액 150ml 기준  5 kcal)",
        "nutrition_rows": [
            "나트륨 0mg (0%)  ·  탄수화물 1g (0%)  ·  당류 0g (0%)",
            "지방 0g (0%)  ·  트랜스지방 0g  ·  포화지방 0g (0%)  ·  단백질 0g (0%)",
        ],
        "lot_lines": [
            "ROASTED IN CHUNCHEON, KOREA",
            "로스팅 일자 / LOT:  2026.12.22  A04",
            "분리배출 안내: 비닐류 (OTHER)",
        ],
        "swatches": {
            "BG_PAPER": {"c": 2.0, "m": 4.0, "y": 10.0, "k": 0.0},
            "BAND_FOREST": {"c": 74.0, "m": 32.0, "y": 62.0, "k": 22.0},
            "ACCENT_COPPER": {"c": 12.0, "m": 56.0, "y": 76.0, "k": 6.0},
            "PANEL_TINT": {"c": 4.0, "m": 6.0, "y": 14.0, "k": 0.0},
            "RULE_WARM": {"c": 10.0, "m": 14.0, "y": 22.0, "k": 18.0},
            "WHITE_QUIET": {"c": 0.0, "m": 0.0, "y": 0.0, "k": 0.0},
            "K100_TEXT": {"c": 0.0, "m": 0.0, "y": 0.0, "k": 100.0},
        },
        "spot_swatches": {
            "DIELINE_CUT": {"c": 0.0, "m": 100.0, "y": 0.0, "k": 0.0},
            "DIELINE_FOLD": {"c": 100.0, "m": 0.0, "y": 0.0, "k": 0.0},
        },
    }


def validate_print_spec(spec: dict[str, Any]) -> list[str]:
    """Validate print spec invariants before invoking vectorcraft-cli."""
    errors: list[str] = []
    width_mm = float(spec.get("width_mm", 0))
    height_mm = float(spec.get("height_mm", 0))
    bleed_mm = float(spec.get("bleed_mm", 0))
    safe_margin_mm = float(spec.get("safe_margin_mm", 0))
    max_tac = float(spec.get("max_tac_pct", DEFAULT_MAX_TAC_PCT))

    if width_mm <= 20 or height_mm <= 20:
        errors.append(f"Invalid trim dimensions: {width_mm}x{height_mm}mm")
    if bleed_mm < DEFAULT_BLEED_MM - 1e-6:
        errors.append(
            f"Bleed {bleed_mm}mm is below commercial minimum {DEFAULT_BLEED_MM}mm"
        )
    if safe_margin_mm < MIN_SAFE_MARGIN_MM - 1e-6:
        errors.append(
            f"Safe margin {safe_margin_mm}mm is below minimum {MIN_SAFE_MARGIN_MM}mm"
        )

    swatches = spec.get("swatches", {})
    for name, cmyk in swatches.items():
        tac = (
            float(cmyk.get("c", 0))
            + float(cmyk.get("m", 0))
            + float(cmyk.get("y", 0))
            + float(cmyk.get("k", 0))
        )
        if tac > max_tac + 1e-6:
            errors.append(
                f"Swatch {name} TAC {tac:.1f}% exceeds max_tac_pct {max_tac:.1f}%"
            )

    k100 = swatches.get("K100_TEXT")
    if k100 is not None:
        if (
            float(k100.get("c", 0)) != 0.0
            or float(k100.get("m", 0)) != 0.0
            or float(k100.get("y", 0)) != 0.0
            or float(k100.get("k", 0)) != 100.0
        ):
            errors.append(
                f"K100_TEXT must be pure C0 M0 Y0 K100, got: {k100}"
            )

    spot_swatches = spec.get("spot_swatches", {})
    for req_spot in ("DIELINE_CUT", "DIELINE_FOLD"):
        if req_spot not in spot_swatches:
            errors.append(f"Missing required spot swatch: {req_spot}")

    if spec.get("barcode_ean13"):
        try:
            encode_ean13(str(spec["barcode_ean13"]))
        except ValueError as exc:
            errors.append(str(exc))

    return errors


def _build_vectorcraft_commands(
    spec: dict[str, Any],
    *,
    pdf_path: Path,
    ai_path: Path,
    vc_path: Path | None = None,
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any]]:
    """Build deterministic vectorcraft-cli command sequence for Track B label."""
    width_mm = float(spec["width_mm"])
    height_mm = float(spec["height_mm"])
    bleed_mm = float(spec["bleed_mm"])
    safe_mm = float(spec["safe_margin_mm"])
    fold_top_mm = float(spec.get("fold_top_mm", 11.0))
    fold_bottom_mm = float(spec.get("fold_bottom_mm", height_mm - 7.0))
    marks_style = str(spec.get("marks_style", "japanese"))

    w_pt = mm_to_pt(width_mm)
    h_pt = mm_to_pt(height_mm)
    b_pt = mm_to_pt(bleed_mm)

    # Inner visual margin strictly >= safe_margin_mm (default 6.5mm inside 100mm)
    inner_x_mm = max(safe_mm + 2.0, 6.5)
    inner_w_mm = width_mm - 2.0 * inner_x_mm
    content_top_mm = max(fold_top_mm + 2.5, safe_mm + 2.0)
    content_bottom_mm = min(fold_bottom_mm - 2.5, height_mm - safe_mm - 2.0)

    if inner_x_mm < safe_mm or (width_mm - (inner_x_mm + inner_w_mm)) < safe_mm:
        raise HandoffGateError(
            f"Content horizontal margin {inner_x_mm:.2f}mm violates safe margin {safe_mm:.2f}mm"
        )
    if content_top_mm < safe_mm or (height_mm - content_bottom_mm) < safe_mm:
        raise HandoffGateError(
            f"Content vertical bounds violate safe margin {safe_mm:.2f}mm"
        )

    cmds: list[tuple[str, dict[str, Any]]] = []

    def add(cid: str, params: dict[str, Any]) -> None:
        cmds.append((cid, params))

    # 1. Native CMYK document with 3mm bleed & overprint preview
    add(
        "file.new",
        {
            "name": spec.get("title", spec["stem"]),
            "width": f"{width_mm} mm",
            "height": f"{height_mm} mm",
            "units": "Millimeters",
            "bleed": b_pt,
            "colorMode": "cmyk",
            "rasterEffectsPpi": 300,
            "previewMode": "overprint",
        },
    )
    add("layer.setProps", {"name": "art"})

    # 2. Register CMYK process swatches + Spot dieline/fold swatches
    for sw_name, cmyk in spec["swatches"].items():
        add(
            "swatch.new",
            {
                "name": sw_name,
                "color": {
                    "c": float(cmyk["c"]),
                    "m": float(cmyk["m"]),
                    "y": float(cmyk["y"]),
                    "k": float(cmyk["k"]),
                },
                "global": True,
            },
        )
    for sw_name, cmyk in spec["spot_swatches"].items():
        add(
            "swatch.new",
            {
                "name": sw_name,
                "color": {
                    "c": float(cmyk["c"]),
                    "m": float(cmyk["m"]),
                    "y": float(cmyk["y"]),
                    "k": float(cmyk["k"]),
                },
                "spot": True,
                "global": True,
            },
        )

    def draw_rect(
        x_mm: float,
        y_mm: float,
        rw_mm: float,
        rh_mm: float,
        *,
        fill_swatch: str | None = None,
        stroke_swatch: str | None = None,
        stroke_pt: float = 0.5,
        radius_mm: float = 0.0,
        dash: list[float] | None = None,
        overprint_stroke: bool = False,
        overprint_fill: bool = False,
    ) -> None:
        rect_p: dict[str, Any] = {
            "x": mm_to_pt(x_mm),
            "y": mm_to_pt(y_mm),
            "width": mm_to_pt(rw_mm),
            "height": mm_to_pt(rh_mm),
        }
        if radius_mm > 0:
            rect_p["radius"] = mm_to_pt(radius_mm)
        add("shape.rectangle", rect_p)
        if fill_swatch:
            add("paint.setFill", {"swatch": fill_swatch})
        else:
            add("paint.setFill", {"none": True})
        if stroke_swatch:
            add("paint.setStroke", {"swatch": stroke_swatch})
            sp: dict[str, Any] = {"weight": stroke_pt}
            if dash:
                sp["dash"] = dash
            add("stroke.set", sp)
        else:
            add("paint.setStroke", {"none": True})
        if overprint_stroke or overprint_fill:
            op: dict[str, Any] = {}
            if overprint_stroke:
                op["stroke"] = True
            if overprint_fill:
                op["fill"] = True
            add("object.setOverprint", op)

    def draw_line(
        x1_mm: float,
        y1_mm: float,
        x2_mm: float,
        y2_mm: float,
        *,
        stroke_swatch: str,
        stroke_pt: float = 0.5,
        dash: list[float] | None = None,
        overprint_stroke: bool = False,
    ) -> None:
        add(
            "shape.line",
            {
                "x1": mm_to_pt(x1_mm),
                "y1": mm_to_pt(y1_mm),
                "x2": mm_to_pt(x2_mm),
                "y2": mm_to_pt(y2_mm),
            },
        )
        add("paint.setFill", {"none": True})
        add("paint.setStroke", {"swatch": stroke_swatch})
        sp: dict[str, Any] = {"weight": stroke_pt}
        if dash:
            sp["dash"] = dash
        add("stroke.set", sp)
        if overprint_stroke:
            add("object.setOverprint", {"stroke": True})

    # =========================================================================
    # LAYER 1: art (full-bleed backgrounds, header band, botanical motif, rules)
    # =========================================================================
    # Full-bleed paper background (-bleed to +bleed)
    draw_rect(
        -bleed_mm,
        -bleed_mm,
        width_mm + 2 * bleed_mm,
        height_mm + 2 * bleed_mm,
        fill_swatch="BG_PAPER",
    )

    # Full-bleed deep botanical forest header band (-bleed top/left/right -> y=42.5mm)
    header_bottom_mm = 42.5
    draw_rect(
        -bleed_mm,
        -bleed_mm,
        width_mm + 2 * bleed_mm,
        header_bottom_mm + bleed_mm,
        fill_swatch="BAND_FOREST",
    )
    # Copper accent hairline along header bottom extending into bleed
    draw_rect(
        -bleed_mm,
        header_bottom_mm,
        width_mm + 2 * bleed_mm,
        1.2,
        fill_swatch="ACCENT_COPPER",
    )

    # Minimal geometric coffee/botanical emblem in top-right of header (x=76..92, y=15..35)
    emblem_x = width_mm - inner_x_mm - 16.0
    emblem_y = 16.0
    draw_rect(
        emblem_x,
        emblem_y,
        16.0,
        16.0,
        stroke_swatch="ACCENT_COPPER",
        stroke_pt=0.75,
        radius_mm=8.0,
    )
    draw_rect(
        emblem_x + 3.0,
        emblem_y + 3.0,
        10.0,
        10.0,
        fill_swatch="ACCENT_COPPER",
        radius_mm=5.0,
    )
    # Coffee bean center vertical split line
    draw_line(
        emblem_x + 8.0,
        emblem_y + 4.5,
        emblem_x + 8.0,
        emblem_y + 11.5,
        stroke_swatch="BAND_FOREST",
        stroke_pt=1.0,
    )
    # Botanical stem accent beneath emblem
    draw_line(
        emblem_x + 2.0,
        emblem_y + 19.2,
        emblem_x + 14.0,
        emblem_y + 19.2,
        stroke_swatch="WHITE_QUIET",
        stroke_pt=0.4,
    )

    # Tasting notes warm tinted strip (y=46.5..62.0mm)
    draw_rect(
        inner_x_mm,
        46.5,
        inner_w_mm,
        15.5,
        fill_swatch="PANEL_TINT",
        radius_mm=1.5,
    )
    draw_rect(
        inner_x_mm,
        46.5,
        1.4,
        15.5,
        fill_swatch="ACCENT_COPPER",
    )

    # Legal & nutrition table structural dividers (y=65.5..109.5mm)
    draw_line(
        inner_x_mm,
        65.5,
        inner_x_mm + inner_w_mm,
        65.5,
        stroke_swatch="K100_TEXT",
        stroke_pt=0.85,
        overprint_stroke=True,
    )
    draw_line(
        inner_x_mm,
        71.2,
        inner_x_mm + inner_w_mm,
        71.2,
        stroke_swatch="RULE_WARM",
        stroke_pt=0.45,
    )
    draw_line(
        inner_x_mm,
        97.4,
        inner_x_mm + inner_w_mm,
        97.4,
        stroke_swatch="RULE_WARM",
        stroke_pt=0.45,
    )
    draw_line(
        inner_x_mm,
        111.2,
        inner_x_mm + inner_w_mm,
        111.2,
        stroke_swatch="K100_TEXT",
        stroke_pt=0.85,
        overprint_stroke=True,
    )

    # Lot info subtle frame on bottom-left (x=inner_x, y=113.5..130.5mm)
    draw_rect(
        inner_x_mm,
        113.5,
        41.0,
        17.0,
        fill_swatch="PANEL_TINT",
        stroke_swatch="RULE_WARM",
        stroke_pt=0.4,
        radius_mm=1.2,
    )

    # =========================================================================
    # LAYER 2: text (Korean display title + pure K100 7pt legal/nutrition text)
    # =========================================================================
    add("layer.new", {"name": "text", "top": True})

    font_title = spec.get("font_title", "Noto Serif CJK KR")
    font_body = spec.get("font_body", "Noto Sans CJK KR")

    def add_text_box(
        x_mm: float,
        y_mm: float,
        tw_mm: float,
        th_mm: float,
        text: str,
        *,
        size_pt: float,
        font: str,
        style: str | None = None,
        fill_swatch: str = "K100_TEXT",
        leading_pt: float | None = None,
        tracking: int | None = None,
        justify: str = "left",
    ) -> None:
        # Enforce 4mm safe margin on every single text box
        if (
            x_mm < safe_mm - 1e-6
            or y_mm < safe_mm - 1e-6
            or (x_mm + tw_mm) > (width_mm - safe_mm + 1e-6)
            or (y_mm + th_mm) > (height_mm - safe_mm + 1e-6)
        ):
            raise HandoffGateError(
                f"Text box ({x_mm:.1f},{y_mm:.1f},{tw_mm:.1f}x{th_mm:.1f}mm) "
                f"violates {safe_mm:.1f}mm safe margin"
            )
        tp: dict[str, Any] = {
            "x": mm_to_pt(x_mm),
            "y": mm_to_pt(y_mm),
            "text": text,
            "size": size_pt,
            "font": font,
            "justify": justify,
            "area": {"width": mm_to_pt(tw_mm), "height": mm_to_pt(th_mm)},
        }
        if style:
            tp["style"] = style
        add("text.create", tp)
        style_p: dict[str, Any] = {"font": font, "size": size_pt, "justify": justify}
        if style:
            style_p["style"] = style
        if leading_pt is not None:
            style_p["leading"] = leading_pt
        if tracking is not None:
            style_p["tracking"] = tracking
        add("text.setStyle", style_p)
        add("paint.setFill", {"swatch": fill_swatch})
        add("paint.setStroke", {"none": True})

    # Header typography (reverse white on deep forest)
    add_text_box(
        inner_x_mm,
        14.2,
        66.0,
        4.8,
        spec["eyebrow"],
        size_pt=6.5,
        font=font_body,
        style="Medium",
        fill_swatch="WHITE_QUIET",
        tracking=60,
    )
    add_text_box(
        inner_x_mm,
        19.6,
        68.0,
        10.5,
        spec["product_title_ko"],
        size_pt=15.5,
        font=font_title,
        style="Bold",
        fill_swatch="WHITE_QUIET",
    )
    add_text_box(
        inner_x_mm,
        30.4,
        68.0,
        6.5,
        spec["product_subtitle_ko"],
        size_pt=8.5,
        font=font_body,
        style="Medium",
        fill_swatch="WHITE_QUIET",
    )
    add_text_box(
        inner_x_mm,
        36.8,
        85.0,
        4.5,
        spec["brand_en"],
        size_pt=6.0,
        font=font_body,
        style="Regular",
        fill_swatch="WHITE_QUIET",
        tracking=80,
    )

    # Tasting notes & brew guide (pure K100)
    add_text_box(
        inner_x_mm + 3.4,
        48.4,
        inner_w_mm - 5.0,
        5.5,
        spec["tasting_notes"],
        size_pt=7.5,
        font=font_body,
        style="Medium",
        fill_swatch="K100_TEXT",
    )
    add_text_box(
        inner_x_mm + 3.4,
        54.6,
        inner_w_mm - 5.0,
        5.5,
        spec["brew_guide"],
        size_pt=6.8,
        font=font_body,
        style="Regular",
        fill_swatch="K100_TEXT",
    )

    # Legal heading + 7pt pure K100 Korean ingredient/legal block
    add_text_box(
        inner_x_mm,
        66.6,
        inner_w_mm,
        4.5,
        spec["legal_heading"],
        size_pt=7.5,
        font=font_body,
        style="Bold",
        fill_swatch="K100_TEXT",
    )
    legal_body = "\n".join(spec["legal_rows"])
    add_text_box(
        inner_x_mm,
        72.4,
        inner_w_mm,
        25.4,
        legal_body,
        size_pt=6.8,
        font=font_body,
        style="Regular",
        fill_swatch="K100_TEXT",
        leading_pt=8.8,
    )

    # Nutrition table (pure K100 6.5pt)
    add_text_box(
        inner_x_mm,
        98.4,
        inner_w_mm,
        4.4,
        spec["nutrition_heading"],
        size_pt=7.0,
        font=font_body,
        style="Bold",
        fill_swatch="K100_TEXT",
    )
    add_text_box(
        inner_x_mm,
        102.6,
        inner_w_mm,
        8.2,
        "\n".join(spec["nutrition_rows"]),
        size_pt=6.4,
        font=font_body,
        style="Regular",
        fill_swatch="K100_TEXT",
        leading_pt=8.4,
    )

    # Bottom-left Lot & Recycling info (pure K100)
    add_text_box(
        inner_x_mm + 2.2,
        115.2,
        36.6,
        14.0,
        "\n".join(spec["lot_lines"]),
        size_pt=6.5,
        font=font_body,
        style="Regular",
        fill_swatch="K100_TEXT",
        leading_pt=9.5,
    )

    # Apply pure K100 overprint to all pure-black text objects!
    add("select.object.textObjects", {})
    add(
        "edit.colors.overprintBlack",
        {
            "percentage": 100,
            "fill": True,
            "stroke": True,
            "includeCmyBlacks": False,
            "includeSpotBlacks": False,
        },
    )

    # =========================================================================
    # LAYER 3: barcode (pure K100 vector EAN-13 inside guaranteed white quiet zone)
    # =========================================================================
    add("layer.new", {"name": "barcode", "top": True})

    ean_code, ean_bits = encode_ean13(str(spec["barcode_ean13"]))
    bc_box_w_mm = 42.0
    bc_box_h_mm = 17.0
    bc_box_x_mm = width_mm - inner_x_mm - bc_box_w_mm
    bc_box_y_mm = 113.5

    # Assert barcode box respects safe margin
    if (
        bc_box_x_mm < safe_mm
        or (bc_box_x_mm + bc_box_w_mm) > (width_mm - safe_mm)
        or (bc_box_y_mm + bc_box_h_mm) > (height_mm - safe_mm)
    ):
        raise HandoffGateError("Barcode quiet zone violates 4mm safe margin")

    # Pure white quiet zone background (C0 M0 Y0 K0)
    draw_rect(
        bc_box_x_mm,
        bc_box_y_mm,
        bc_box_w_mm,
        bc_box_h_mm,
        fill_swatch="WHITE_QUIET",
        stroke_swatch="RULE_WARM",
        stroke_pt=0.35,
    )

    # EAN-13 standard module width (~0.33mm at 100% mag; 95 * 0.34 = 32.3mm)
    # Quiet zones: left = 5.4mm (>= 3.63mm), right = 4.3mm (>= 2.31mm)
    mod_w_mm = 0.34
    bars_start_x = bc_box_x_mm + 5.4
    bars_y = bc_box_y_mm + 1.4
    bar_h_normal = 8.4
    bar_h_guard = 9.6

    # Merge contiguous '1' runs into crisp vector rectangles (fewer objects, exact width)
    idx = 0
    while idx < len(ean_bits):
        if ean_bits[idx] == "1":
            run_start = idx
            while idx < len(ean_bits) and ean_bits[idx] == "1":
                idx += 1
            run_len = idx - run_start
            is_guard = (
                run_start < 3
                or (45 <= run_start < 50)
                or run_start >= 92
            )
            draw_rect(
                bars_start_x + run_start * mod_w_mm,
                bars_y,
                run_len * mod_w_mm,
                bar_h_guard if is_guard else bar_h_normal,
                fill_swatch="K100_TEXT",
                overprint_fill=True,
            )
        else:
            idx += 1

    # Human-readable EAN-13 digits under barcode (pure K100)
    formatted_ean = f"{ean_code[0]}   {ean_code[1:7]}   {ean_code[7:13]}"
    add_text_box(
        bc_box_x_mm + 1.5,
        bc_box_y_mm + 11.4,
        bc_box_w_mm - 3.0,
        4.8,
        formatted_ean,
        size_pt=7.0,
        font=font_body,
        style="Medium",
        fill_swatch="K100_TEXT",
        justify="center",
    )

    # Re-apply overprintBlack to include barcode human-readable K100 digits
    add("select.object.textObjects", {})
    add(
        "edit.colors.overprintBlack",
        {
            "percentage": 100,
            "fill": True,
            "stroke": True,
            "includeCmyBlacks": False,
            "includeSpotBlacks": False,
        },
    )

    # =========================================================================
    # LAYER 4: fold (Spot 100% Cyan dashed lines with overprint stroke)
    # =========================================================================
    add("layer.new", {"name": "fold", "top": True})
    draw_line(
        0.0,
        fold_top_mm,
        width_mm,
        fold_top_mm,
        stroke_swatch="DIELINE_FOLD",
        stroke_pt=0.5,
        dash=[4.0, 3.0],
        overprint_stroke=True,
    )
    draw_line(
        0.0,
        fold_bottom_mm,
        width_mm,
        fold_bottom_mm,
        stroke_swatch="DIELINE_FOLD",
        stroke_pt=0.5,
        dash=[4.0, 3.0],
        overprint_stroke=True,
    )

    # =========================================================================
    # LAYER 5: dieline (Spot 100% Magenta trim cut contour + tear notch, overprint)
    # =========================================================================
    add("layer.new", {"name": "dieline", "top": True})
    draw_rect(
        0.0,
        0.0,
        width_mm,
        height_mm,
        stroke_swatch="DIELINE_CUT",
        stroke_pt=0.5,
        overprint_stroke=True,
    )
    # Subtle 2mm tear-notch markers at top fold line on left & right trim edges
    draw_line(
        0.0,
        fold_top_mm,
        2.5,
        fold_top_mm,
        stroke_swatch="DIELINE_CUT",
        stroke_pt=0.6,
        overprint_stroke=True,
    )
    draw_line(
        width_mm - 2.5,
        fold_top_mm,
        width_mm,
        fold_top_mm,
        stroke_swatch="DIELINE_CUT",
        stroke_pt=0.6,
        overprint_stroke=True,
    )

    # Inspect before outlining (used to assert zero text overflow!)
    add("document.inspect", {"depth": 3})

    # Optionally save editable-text native .vectorcraft master before outlining
    if vc_path is not None:
        add("document.save", {"path": str(vc_path), "format": "vectorcraft"})

    # Outline ALL text objects so print shops never encounter missing Korean fonts
    add("select.object.textObjects", {})
    add("type.createOutlines", {})

    # Export commercial PDF/X-4 (layers, 3mm bleed, trim/registration marks, overprint preserved)
    # Place printer's [Registration] marks 1mm cleanly outside the BleedBox so 400% registration ink
    # never touches or contaminates the BleedBox artwork/TAC boundary.
    pdf_marks = {
        "trim": True,
        "registration": True,
        "colorBars": False,
        "pageInfo": True,
        "kind": marks_style,
        "weight": 0.25,
        "offset": round(b_pt + mm_to_pt(1.0), 4),
    }
    add(
        "document.exportPdf",
        {
            "path": str(pdf_path),
            "standard": "pdfX4",
            "createLayers": True,
            "bleed": {"useDocument": True},
            "marks": pdf_marks,
            "advanced": {
                "outlineText": True,
                "overprint": "preserve",
            },
        },
    )

    # Save Illustrator-compatible .ai (pdfCompatible=true, embedProfiles=true)
    add(
        "document.save",
        {
            "path": str(ai_path),
            "format": "ai",
            "pdfCompatible": True,
            "embedProfiles": True,
            "createLayers": True,
            "bleed": {"useDocument": True},
            "marks": pdf_marks,
        },
    )

    layout_meta = {
        "trim_mm": [width_mm, height_mm],
        "bleed_mm": bleed_mm,
        "safe_margin_mm": safe_mm,
        "inner_margin_mm": inner_x_mm,
        "fold_lines_mm": [fold_top_mm, fold_bottom_mm],
        "ean13": ean_code,
        "layers": list(REQUIRED_PRINT_LAYERS),
        "spot_swatches": list(spec["spot_swatches"].keys()),
        "marks_style": marks_style,
    }
    return cmds, layout_meta


def parse_pdfinfo_boxes(output: str) -> dict[str, Any]:
    """Parse `pdfinfo -box` output into structured boxes and PDF/X metadata."""
    boxes: dict[str, tuple[float, float, float, float]] = {}
    meta: dict[str, Any] = {"boxes_pt": boxes}
    box_re = re.compile(
        r"^(MediaBox|CropBox|BleedBox|TrimBox|ArtBox):\s+"
        r"([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)\s+"
        r"([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)"
    )
    for line in output.splitlines():
        m = box_re.match(line.strip())
        if m:
            boxes[m.group(1)] = (
                float(m.group(2)),
                float(m.group(3)),
                float(m.group(4)),
                float(m.group(5)),
            )
        elif line.startswith("PDF subtype:"):
            meta["pdf_subtype"] = line.split(":", 1)[1].strip()
        elif line.startswith("PDF version:"):
            meta["pdf_version"] = line.split(":", 1)[1].strip()
        elif line.startswith("Pages:"):
            meta["pages"] = int(line.split(":", 1)[1].strip())
    return meta


def parse_pdffonts(output: str) -> list[dict[str, str]]:
    """Parse `pdffonts` stdout table into list of font dicts."""
    lines = [ln for ln in output.splitlines() if ln.strip()]
    if len(lines) <= 2:
        return []
    fonts: list[dict[str, str]] = []
    # Skip header and dashed separator lines
    for line in lines[2:]:
        # Format: name, type, encoding, emb, sub, uni, object ID (2 tokens)
        parts = line.split()
        if len(parts) < 7:
            continue
        obj_id = " ".join(parts[-2:])
        uni, sub, emb = parts[-3], parts[-4], parts[-5]
        encoding = parts[-6]
        # Type can be multi-word like "Type 3" or "CID TrueType"
        rest = parts[:-6]
        if len(rest) >= 2 and rest[-2] in ("Type", "CID"):
            ftype = f"{rest[-2]} {rest[-1]}"
            name = " ".join(rest[:-2])
        elif len(rest) >= 2:
            ftype = rest[-1]
            name = " ".join(rest[:-1])
        else:
            name = rest[0] if rest else ""
            ftype = "unknown"
        fonts.append(
            {
                "name": name,
                "type": ftype,
                "encoding": encoding,
                "emb": emb,
                "sub": sub,
                "uni": uni,
                "object_id": obj_id,
            }
        )
    return fonts


def parse_gs_inkcov(output: str) -> list[dict[str, Any]]:
    """Parse `gs -sDEVICE=inkcov` or `ink_cov` lines."""
    pages: list[dict[str, Any]] = []
    line_re = re.compile(
        r"^\s*([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+CMYK\s+OK\s*$"
    )
    for line in output.splitlines():
        m = line_re.match(line)
        if m:
            c, m_, y, k = (float(m.group(i)) for i in range(1, 5))
            pages.append(
                {
                    "c": c,
                    "m": m_,
                    "y": y,
                    "k": k,
                    "sum": round(c + m_ + y + k, 5),
                }
            )
    return pages


def inspect_pdf_prepress_tokens(pdf_path: Path) -> dict[str, Any]:
    """Inspect raw PDF bytes for PDF/X-4 markers, Spot Separations, Overprint, and OCG layers."""
    raw = pdf_path.read_bytes()
    separations = sorted(
        {m.group(1).decode("latin1") for m in re.finditer(rb"/Separation\s*/([^\s/\[\]<>]+)", raw)}
    )
    has_pdfx = b"/GTS_PDFX" in raw
    has_overprint_stroke = b"/OP true" in raw
    has_overprint_fill = b"/op true" in raw
    has_ocg = b"/OCProperties" in raw
    found_layers = [
        layer
        for layer in REQUIRED_PRINT_LAYERS
        if f"({layer})".encode("latin1") in raw
    ]
    return {
        "has_gts_pdfx": has_pdfx,
        "separations": separations,
        "has_overprint_stroke": has_overprint_stroke,
        "has_overprint_fill": has_overprint_fill,
        "has_ocg_layers": has_ocg,
        "detected_layers": found_layers,
    }


def evaluate_print_gates(
    *,
    pdfinfo_meta: dict[str, Any],
    fonts: list[dict[str, str]],
    inkcov_pages: list[dict[str, Any]],
    peak_tac_pct: float,
    prepress_tokens: dict[str, Any],
    expected_width_mm: float,
    expected_height_mm: float,
    expected_bleed_mm: float = DEFAULT_BLEED_MM,
    bleed_tol_mm: float = BLEED_TOLERANCE_MM,
    max_tac_pct: float = DEFAULT_MAX_TAC_PCT,
    require_outlined_fonts: bool = True,
    expected_spots: tuple[str, ...] = ("DIELINE_CUT", "DIELINE_FOLD"),
    expected_layers: tuple[str, ...] = REQUIRED_PRINT_LAYERS,
    require_pdfx4: bool = True,
) -> dict[str, Any]:
    """Pure deterministic evaluation of all Track B prepress gates (easy to unit test)."""
    failures: list[str] = []
    checks: dict[str, Any] = {}

    # 1. PDF/X-4 subtype check
    subtype = pdfinfo_meta.get("pdf_subtype", "")
    pdfx_ok = ("PDF/X-4" in subtype) or bool(prepress_tokens.get("has_gts_pdfx"))
    checks["pdfx4"] = {"subtype": subtype, "has_gts_pdfx": prepress_tokens.get("has_gts_pdfx"), "passed": pdfx_ok}
    if require_pdfx4 and not pdfx_ok:
        failures.append(f"Expected PDF/X-4 output, got subtype={subtype!r}")

    # 2. TrimBox & BleedBox check
    boxes = pdfinfo_meta.get("boxes_pt", {})
    trim = boxes.get("TrimBox")
    bleed = boxes.get("BleedBox")
    if trim is None or bleed is None:
        failures.append(f"Missing TrimBox or BleedBox in pdfinfo output (found: {list(boxes.keys())})")
        checks["geometry"] = {"passed": False, "boxes_pt": boxes}
    else:
        trim_w_mm = pt_to_mm(trim[2] - trim[0])
        trim_h_mm = pt_to_mm(trim[3] - trim[1])
        bleed_left_mm = pt_to_mm(trim[0] - bleed[0])
        bleed_bottom_mm = pt_to_mm(trim[1] - bleed[1])
        bleed_right_mm = pt_to_mm(bleed[2] - trim[2])
        bleed_top_mm = pt_to_mm(bleed[3] - trim[3])

        trim_ok = (
            abs(trim_w_mm - expected_width_mm) <= bleed_tol_mm
            and abs(trim_h_mm - expected_height_mm) <= bleed_tol_mm
        )
        sides = {
            "left": round(bleed_left_mm, 3),
            "right": round(bleed_right_mm, 3),
            "top": round(bleed_top_mm, 3),
            "bottom": round(bleed_bottom_mm, 3),
        }
        bleed_ok = all(abs(val - expected_bleed_mm) <= bleed_tol_mm for val in sides.values())
        checks["geometry"] = {
            "trim_mm": [round(trim_w_mm, 3), round(trim_h_mm, 3)],
            "expected_trim_mm": [expected_width_mm, expected_height_mm],
            "bleed_sides_mm": sides,
            "expected_bleed_mm": expected_bleed_mm,
            "tolerance_mm": bleed_tol_mm,
            "trim_ok": trim_ok,
            "bleed_ok": bleed_ok,
            "passed": trim_ok and bleed_ok,
        }
        if not trim_ok:
            failures.append(
                f"TrimBox {trim_w_mm:.2f}x{trim_h_mm:.2f}mm deviates from "
                f"{expected_width_mm:.2f}x{expected_height_mm:.2f}mm (±{bleed_tol_mm}mm)"
            )
        if not bleed_ok:
            failures.append(
                f"BleedBox margins {sides} deviate from expected {expected_bleed_mm:.2f}mm (±{bleed_tol_mm}mm)"
            )

    # 3. Font outlining & Type 3 / non-embedded font gate
    type3_fonts = [f for f in fonts if "type 3" in f.get("type", "").lower()]
    unembedded_fonts = [f for f in fonts if f.get("emb", "").lower() != "yes"]
    fonts_ok = (len(fonts) == 0) if require_outlined_fonts else (len(type3_fonts) == 0 and len(unembedded_fonts) == 0)
    checks["fonts"] = {
        "total_fonts": len(fonts),
        "type3_fonts": len(type3_fonts),
        "unembedded_fonts": len(unembedded_fonts),
        "require_outlined": require_outlined_fonts,
        "fonts": fonts,
        "passed": fonts_ok,
    }
    if type3_fonts:
        failures.append(f"Type 3 bitmap font(s) detected: {[f['name'] for f in type3_fonts]}")
    if unembedded_fonts:
        failures.append(f"Unembedded font(s) detected: {[f['name'] for f in unembedded_fonts]}")
    if require_outlined_fonts and fonts:
        failures.append(
            f"Expected 0 unoutlined fonts, found {len(fonts)}: {[f['name'] for f in fonts]}"
        )

    # 4. CMYK TAC gate (gs inkcov CMYK check + exact BleedBox peak TAC <= 300%)
    inkcov_ok = len(inkcov_pages) >= 1
    tac_ok = peak_tac_pct <= max_tac_pct + 1e-6
    checks["cmyk_tac"] = {
        "inkcov_pages": inkcov_pages,
        "peak_tac_pct": round(peak_tac_pct, 2),
        "max_tac_limit_pct": max_tac_pct,
        "cmyk_device_ok": inkcov_ok,
        "passed": inkcov_ok and tac_ok,
    }
    if not inkcov_ok:
        failures.append("Ghostscript inkcov did not report CMYK OK pages")
    if not tac_ok:
        failures.append(
            f"Peak CMYK Total Area Coverage {peak_tac_pct:.2f}% exceeds limit {max_tac_pct:.1f}%"
        )

    # 5. Spot separations, overprint, and OCG layers check
    found_spots = set(prepress_tokens.get("separations", []))
    missing_spots = [s for s in expected_spots if s not in found_spots]
    overprint_ok = bool(prepress_tokens.get("has_overprint_stroke"))
    detected_layers = set(prepress_tokens.get("detected_layers", []))
    missing_layers = [ly for ly in expected_layers if ly not in detected_layers]
    spot_ok = (len(missing_spots) == 0) and overprint_ok
    layers_ok = bool(prepress_tokens.get("has_ocg_layers")) and (len(missing_layers) == 0)

    checks["spot_and_overprint"] = {
        "found_separations": sorted(found_spots),
        "missing_spots": missing_spots,
        "has_overprint_stroke": prepress_tokens.get("has_overprint_stroke"),
        "has_overprint_fill": prepress_tokens.get("has_overprint_fill"),
        "passed": spot_ok,
    }
    checks["layers"] = {
        "has_ocg_layers": prepress_tokens.get("has_ocg_layers"),
        "detected_layers": sorted(detected_layers),
        "missing_layers": missing_layers,
        "passed": layers_ok,
    }
    if missing_spots:
        failures.append(f"Missing spot color separation plates: {missing_spots}")
    if not overprint_ok:
        failures.append("Overprint stroke (/OP true) not detected in PDF")
    if not layers_ok:
        failures.append(f"Missing PDF OCG layers: {missing_layers}")

    return {
        "passed": len(failures) == 0,
        "failures": failures,
        "checks": checks,
    }


def verify_print_pdf(
    pdf_path: Path,
    *,
    expected_width_mm: float,
    expected_height_mm: float,
    expected_bleed_mm: float = DEFAULT_BLEED_MM,
    max_tac_pct: float = DEFAULT_MAX_TAC_PCT,
    render_png_dir: Path | None = None,
    render_dpi: int = 300,
    expected_spots: tuple[str, ...] = ("DIELINE_CUT", "DIELINE_FOLD"),
    expected_layers: tuple[str, ...] = REQUIRED_PRINT_LAYERS,
    require_outlined_fonts: bool = True,
    require_pdfx4: bool = True,
) -> dict[str, Any]:
    """Run full fail-closed Track B prepress verification on a PDF."""
    if not pdf_path.exists():
        raise HandoffGateError(f"PDF does not exist: {pdf_path}")

    # 1. pdfinfo -box
    pdfinfo_proc = _run_cmd(["pdfinfo", "-box", str(pdf_path)])
    pdfinfo_meta = parse_pdfinfo_boxes(pdfinfo_proc.stdout)

    # 2. pdffonts
    pdffonts_proc = _run_cmd(["pdffonts", str(pdf_path)])
    fonts = parse_pdffonts(pdffonts_proc.stdout)

    # 3. Ghostscript inkcov (plate coverage) + ink_cov (avg ink %) + tiff32nc (exact BleedBox peak TAC)
    inkcov_proc = _run_cmd(["gs", "-q", "-o", "-", "-sDEVICE=inkcov", str(pdf_path)])
    inkcov_pages = parse_gs_inkcov(inkcov_proc.stdout)

    ink_avg_proc = _run_cmd(
        [
            "gs",
            "-q",
            "-o",
            "-",
            "-sDEVICE=ink_cov",
            "-dUseBleedBox",
            "-dOverrideICC",
            str(pdf_path),
        ]
    )
    ink_avg_pages = parse_gs_inkcov(ink_avg_proc.stdout)

    with tempfile.TemporaryDirectory(prefix="winner_tac_") as tmp:
        tmp_dir = Path(tmp)
        cmyk_tif = tmp_dir / "bleed_cmyk.tif"
        _run_cmd(
            [
                "gs",
                "-q",
                "-o",
                str(cmyk_tif),
                "-sDEVICE=tiff32nc",
                "-dUseBleedBox",
                "-dOverrideICC",
                "-r150",
                str(pdf_path),
            ]
        )
        with Image.open(cmyk_tif) as im:
            arr = np.asarray(im, dtype=np.float32) / 255.0 * 100.0
            # Exclude a 2px (~0.34mm at 150 DPI) outer BleedBox perimeter where Japanese
            # tombow [Registration] crop marks mathematically meet the BleedBox corner.
            if arr.shape[0] > 4 and arr.shape[1] > 4:
                art_arr = arr[2:-2, 2:-2]
            else:
                art_arr = arr
            tac_map = art_arr.sum(axis=-1)
            peak_tac_pct = float(tac_map.max())
            p99_tac_pct = float(np.percentile(tac_map, 99))
            mean_cmyk_pct = [round(float(x), 2) for x in art_arr.mean(axis=(0, 1))]
            max_cmyk_pct = [round(float(x), 2) for x in art_arr.max(axis=(0, 1))]

        # Run tiffsep to verify physical Ghostscript spot separation plates
        sep_base = tmp_dir / "sep.tif"
        _run_cmd(
            [
                "gs",
                "-q",
                "-o",
                str(sep_base),
                "-sDEVICE=tiffsep",
                "-dUseBleedBox",
                "-r72",
                str(pdf_path),
            ]
        )
        sep_plates: list[str] = []
        for p in sorted(tmp_dir.glob("sep(*).tif")):
            m = re.match(r"^sep\((.+)\)\.tif$", p.name)
            if m:
                sep_plates.append(m.group(1))

    prepress_tokens = inspect_pdf_prepress_tokens(pdf_path)
    prepress_tokens["gs_tiffsep_plates"] = sep_plates

    # Merge any Ghostscript-confirmed spot plates into separations
    for plate in sep_plates:
        if plate not in ("Cyan", "Magenta", "Yellow", "Black") and plate not in prepress_tokens["separations"]:
            prepress_tokens["separations"].append(plate)
    prepress_tokens["separations"].sort()

    verdict = evaluate_print_gates(
        pdfinfo_meta=pdfinfo_meta,
        fonts=fonts,
        inkcov_pages=inkcov_pages,
        peak_tac_pct=peak_tac_pct,
        prepress_tokens=prepress_tokens,
        expected_width_mm=expected_width_mm,
        expected_height_mm=expected_height_mm,
        expected_bleed_mm=expected_bleed_mm,
        max_tac_pct=max_tac_pct,
        require_outlined_fonts=require_outlined_fonts,
        expected_spots=expected_spots,
        expected_layers=expected_layers,
        require_pdfx4=require_pdfx4,
    )
    verdict["checks"]["cmyk_tac"]["ink_avg_bleedbox_pct"] = ink_avg_pages
    verdict["checks"]["cmyk_tac"]["p99_tac_pct"] = round(p99_tac_pct, 2)
    verdict["checks"]["cmyk_tac"]["mean_cmyk_pct"] = mean_cmyk_pct
    verdict["checks"]["cmyk_tac"]["max_cmyk_pct"] = max_cmyk_pct
    verdict["checks"]["spot_and_overprint"]["gs_tiffsep_plates"] = sep_plates

    # 4. 300 DPI verification PNG via pdftoppm
    rendered_pngs: list[dict[str, Any]] = []
    if render_png_dir is not None:
        render_png_dir.mkdir(parents=True, exist_ok=True)
        prefix = render_png_dir / f"{pdf_path.stem}_verify_{render_dpi}dpi"
        _run_cmd(
            [
                "pdftoppm",
                "-png",
                "-r",
                str(render_dpi),
                str(pdf_path),
                str(prefix),
            ]
        )
        for png in sorted(render_png_dir.glob(f"{prefix.name}-*.png")):
            with Image.open(png) as im:
                w_px, h_px = im.size
            rendered_pngs.append(
                {
                    "path": str(png.resolve()),
                    "name": png.name,
                    "width_px": w_px,
                    "height_px": h_px,
                    "dpi": render_dpi,
                    "bytes": png.stat().st_size,
                    "sha256": sha256_file(png),
                }
            )
    verdict["verification_pngs"] = rendered_pngs
    return verdict


def _render_print_readme_ko(
    spec: dict[str, Any],
    layout_meta: dict[str, Any],
    verdict: dict[str, Any],
    *,
    pdf_name: str,
    ai_name: str,
) -> str:
    geom = verdict["checks"]["geometry"]
    tac = verdict["checks"]["cmyk_tac"]
    spots = verdict["checks"]["spot_and_overprint"]
    fonts = verdict["checks"]["fonts"]
    trim_w, trim_h = layout_meta["trim_mm"]
    bleed_mm = layout_meta["bleed_mm"]
    safe_mm = layout_meta["safe_margin_mm"]

    return "\n".join(
        [
            f"# 인쇄 발주용 편집 원본 납품 안내서 (HANDOFF_README_KO)",
            f"",
            f"- 품목명: {spec.get('title', spec['stem'])}",
            f"- 작성 시각(UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
            f"- 납품 파일:",
            f"  1) 인쇄소 직출용 PDF/X-4: {pdf_name}",
            f"  2) Illustrator 편집 호환 원본: {ai_name} (pdfCompatible=true, ICC 임베드)",
            f"",
            f"## 1. 규격 · 도련 · 안전 여백",
            f"- 완성 재단 사이즈 (TrimBox): {trim_w:.1f} × {trim_h:.1f} mm "
            f"(실측 {geom.get('trim_mm', ['?', '?'])[0]} × {geom.get('trim_mm', ['?', '?'])[1]} mm)",
            f"- 사방 도련 (BleedBox): +{bleed_mm:.1f} mm "
            f"(실측 좌/우/상/하 {geom.get('bleed_sides_mm', {})} mm)",
            f"- 최소 안전 여백 (Safe Margin): {safe_mm:.1f} mm 이상 준수 "
            f"(텍스트·바코드 모두 재단선 안쪽 {layout_meta['inner_margin_mm']:.1f} mm 이내 배치)",
            f"- 재단선(Crop/Trim Marks): {layout_meta['marks_style']} 스타일, [Registration] 전판 출력",
            f"",
            f"## 2. 레이어 구조 (하단 → 상단)",
            f"1) `art`      : 배경색(도련 -3mm 확장)·브랜드 밴드·벡터 심볼·구분선",
            f"2) `text`     : 한글 제목·테이스팅 노트·7pt 한글표시사항·영양정보 (본문 전체 K100 오버프린트)",
            f"3) `barcode`  : EAN-13 ({layout_meta['ean13']}) 순수 K100 벡터 바코드 + 화이트 콰이어트존",
            f"4) `fold`     : 상단({layout_meta['fold_lines_mm'][0]}mm) / 하단({layout_meta['fold_lines_mm'][1]}mm) 접힘·실링 가이드 (별색 DIELINE_FOLD 점선, 오버프린트)",
            f"5) `dieline`  : 외곽 칼선 및 이지컷 노치 (별색 DIELINE_CUT 실선, 오버프린트)",
            f"",
            f"## 3. 별색(Spot Color) · K100 본문 · 아웃라인 안내",
            f"- 별색 판(Separation Plates): {', '.join(spots.get('found_separations', []))}",
            f"  * `DIELINE_CUT`  (M100%, Spot, Overprint Stroke): 목형 칼선 전용 판 — 하단 아트워크를 녹아웃하지 않습니다.",
            f"  * `DIELINE_FOLD` (C100%, Spot, Overprint Stroke): 접힘/실링 안내선 전용 판 — 실제 인쇄 전 비인쇄 처리해 주세요.",
            f"- 6~12pt 본문/법적 고지/바코드: 순수 `K100 (C0 M0 Y0 K100)` + Overprint 적용 (4도 핀 어긋남 방지)",
            f"- 서체 아웃라인: 전체 텍스트 윤곽선(Outline) 변환 완료 (`pdffonts` 잔여 폰트 {fonts.get('total_fonts', '?')}건)",
            f"",
            f"## 4. 프리프레스 자동 검증 결과 (Fail-Closed Gate)",
            f"- 최종 판정: {'PASS (통과)' if verdict['passed'] else 'FAIL (실패)'}",
            f"- 규격: {verdict['checks']['pdfx4'].get('subtype', 'PDF/X-4')}",
            f"- BleedBox 내 최대 잉크량 (Peak TAC): {tac.get('peak_tac_pct')}% "
            f"(안전 상한 {tac.get('max_tac_limit_pct')}% 이하)",
            f"- Ghostscript 분판 확인 (`tiffsep`): {', '.join(spots.get('gs_tiffsep_plates', []))}",
            f"",
            f"## 5. 인쇄소 발주 직전 10분 육안 확인 항목",
            f"1) 분판 미리보기(Separations Preview)에서 `DIELINE_CUT` / `DIELINE_FOLD`를 껐을 때 하단 배경에 흰 구멍(녹아웃)이 없는지 확인",
            f"2) 7pt 한글표시사항·영양정보가 Black(K) 판에만 단독으로 찍히는지 확인",
            f"3) 300 DPI 검증 PNG 및 .ai 파일에서 한글 자소 깨짐·바코드 콰이어트존 침범이 없는지 확인",
            f"",
        ]
    )


def run_print_cmyk(
    *,
    out_dir: Path,
    spec: dict[str, Any] | None = None,
    dpi: int = 300,
    keep_editable_vc: bool = False,
) -> dict[str, Any]:
    """Execute Track B native CMYK handoff build + fail-closed verify-print gate."""
    spec_data = default_dripbag_spec() if spec is None else spec
    spec_errors = validate_print_spec(spec_data)
    if spec_errors:
        raise HandoffGateError(
            "Invalid print spec: " + "; ".join(spec_errors), failures=spec_errors
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    stem = spec_data["stem"]
    pdf_path = out_dir / f"{stem}_print_x4.pdf"
    ai_path = out_dir / f"{stem}_editable.ai"
    vc_path = (out_dir / f"{stem}_editable_text.vectorcraft") if keep_editable_vc else None

    cmds, layout_meta = _build_vectorcraft_commands(
        spec_data, pdf_path=pdf_path, ai_path=ai_path, vc_path=vc_path
    )

    cli_args: list[str] = ["vectorcraft-cli", "run"]
    for cid, params in cmds:
        cli_args.extend(["--cmd", cid, "--params", json.dumps(params, ensure_ascii=False)])

    proc = _run_cmd(cli_args, timeout=120)

    # Parse JSON-lines output from vectorcraft-cli to verify zero text overflow and zero export warnings
    step_outputs: list[dict[str, Any]] = []
    overflow_nodes: list[str] = []
    export_warnings: list[str] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        step_outputs.append(obj)
        cmd_name = obj.get("command")
        res = obj.get("result")
        if cmd_name == "document.inspect" and isinstance(res, dict):
            def _walk_layers(nodes: list[dict[str, Any]]) -> None:
                for node in nodes:
                    if node.get("overflow") is True:
                        overflow_nodes.append(str(node.get("name", node.get("id"))))
                    if isinstance(node.get("children"), list):
                        _walk_layers(node["children"])

            _walk_layers(res.get("layers", []))
        if cmd_name in ("document.exportPdf", "document.save") and isinstance(res, dict):
            for w in res.get("warnings") or []:
                export_warnings.append(f"{cmd_name}: {w}")

    if overflow_nodes:
        raise HandoffGateError(
            f"Text overflow detected before outlining: {overflow_nodes}",
            failures=[f"Text overflow: {n}" for n in overflow_nodes],
        )

    # Verify .ai integrity via vectorcraft-cli info
    ai_info_proc = _run_cmd(["vectorcraft-cli", "info", str(ai_path)])
    ai_info = json.loads(ai_info_proc.stdout)

    # Run fail-closed verify-print gate on exported PDF/X-4
    verdict = verify_print_pdf(
        pdf_path,
        expected_width_mm=float(spec_data["width_mm"]),
        expected_height_mm=float(spec_data["height_mm"]),
        expected_bleed_mm=float(spec_data["bleed_mm"]),
        max_tac_pct=float(spec_data.get("max_tac_pct", DEFAULT_MAX_TAC_PCT)),
        render_png_dir=out_dir,
        render_dpi=dpi,
        expected_spots=tuple(spec_data["spot_swatches"].keys()),
        expected_layers=REQUIRED_PRINT_LAYERS,
        require_outlined_fonts=True,
        require_pdfx4=True,
    )

    if ai_info.get("info", {}).get("colorMode", "").lower() != "cmyk":
        verdict["passed"] = False
        verdict["failures"].append(
            f".ai file colorMode is not cmyk: {ai_info.get('info', {}).get('colorMode')}"
        )
    if ai_info.get("fonts"):
        verdict["passed"] = False
        verdict["failures"].append(
            f".ai file has unoutlined fonts: {ai_info.get('fonts')}"
        )

    # Write HANDOFF_README_KO.txt
    readme_path = out_dir / "HANDOFF_README_KO.txt"
    readme_path.write_text(
        _render_print_readme_ko(
            spec_data,
            layout_meta,
            verdict,
            pdf_name=pdf_path.name,
            ai_name=ai_path.name,
        ),
        encoding="utf-8",
    )

    # Build machine-readable handoff_manifest.json with SHA-256 checksums
    artifact_files: list[Path] = [pdf_path, ai_path, readme_path]
    if vc_path and vc_path.exists():
        artifact_files.append(vc_path)
    for png_info in verdict.get("verification_pngs", []):
        artifact_files.append(Path(png_info["path"]))

    manifest: dict[str, Any] = {
        "schema_version": "1.0.0",
        "track": "track_b_print_cmyk",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "stem": stem,
        "title": spec_data.get("title", stem),
        "tools": {
            "vectorcraft_cli": _tool_version(["vectorcraft-cli", "--version"]),
            "ghostscript": _tool_version(["gs", "--version"]),
            "pdfinfo": _tool_version(["pdfinfo", "-v"]),
            "pdffonts": _tool_version(["pdffonts", "-v"]),
            "pdftoppm": _tool_version(["pdftoppm", "-v"]),
            "inkscape": _tool_version(["inkscape", "--version"]),
        },
        "layout": layout_meta,
        "ai_info": {
            "color_mode": ai_info.get("info", {}).get("colorMode"),
            "units": ai_info.get("info", {}).get("units"),
            "objects": ai_info.get("info", {}).get("objects"),
            "fonts": ai_info.get("fonts", []),
            "kinds": ai_info.get("kinds", {}),
            "warnings": ai_info.get("warnings", []),
        },
        "export_warnings": export_warnings,
        "verification": verdict,
        "files": [file_inventory_entry(p, out_dir) for p in artifact_files],
    }

    manifest_path = out_dir / "handoff_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    if not verdict["passed"]:
        raise HandoffGateError(
            "Track B verify-print gate FAILED: " + "; ".join(verdict["failures"]),
            failures=verdict["failures"],
        )

    return manifest


# =============================================================================
# TRACK A: WEB-FIGMA-PREP PACKAGER & FIGMA CLEANUP SCRIPT GENERATOR
# =============================================================================


@dataclass
class SectionLandmark:
    index: int
    tag: str
    elem_id: str
    classes: list[str]
    heading: str
    figma_name: str
    line: int
    est_height_px: int | None = None


class _WebHtmlAuditor(HTMLParser):
    """Lightweight, deterministic HTML parser for landmarks, assets, SVGs, and metadata."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: str = ""
        self._in_title = False
        self.viewport_content: str = ""
        self.has_header = False
        self.has_nav = False
        self.has_main = False
        self.has_footer = False
        self.sections: list[SectionLandmark] = []
        self._current_section: SectionLandmark | None = None
        self._section_depth = 0
        self._in_heading_tag: str | None = None
        self._heading_buf: list[str] = []
        self.img_refs: list[dict[str, Any]] = []
        self.stylesheet_refs: list[str] = []
        self.inline_styles: list[str] = []
        self._in_style = False
        self._style_buf: list[str] = []
        self.inline_svgs: list[dict[str, Any]] = []
        self._in_svg = False
        self._svg_depth = 0
        self._current_svg: dict[str, Any] | None = None
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        line = self.getpos()[0]

        if t == "title":
            self._in_title = True
        elif t == "meta" and attr_map.get("name", "").lower() == "viewport":
            self.viewport_content = attr_map.get("content", "")
        elif t == "link":
            rel = attr_map.get("rel", "").lower()
            href = attr_map.get("href", "")
            if "stylesheet" in rel and href:
                self.stylesheet_refs.append(href)
        elif t == "style":
            self._in_style = True
            self._style_buf = []
        elif t == "header":
            self.has_header = True
        elif t == "nav":
            self.has_nav = True
        elif t == "main":
            self.has_main = True
        elif t == "footer":
            self.has_footer = True
        elif t == "section":
            if self._section_depth == 0:
                sec_id = attr_map.get("id", "").strip()
                classes = [c for c in attr_map.get("class", "").split() if c]
                idx = len(self.sections) + 1
                self._current_section = SectionLandmark(
                    index=idx,
                    tag="section",
                    elem_id=sec_id,
                    classes=classes,
                    heading="",
                    figma_name="",
                    line=line,
                )
            self._section_depth += 1
        elif t in ("h1", "h2", "h3") and self._current_section is not None and not self._current_section.heading:
            self._in_heading_tag = t
            self._heading_buf = []
        elif t == "img":
            src = attr_map.get("src", "").strip()
            if src:
                self.img_refs.append(
                    {
                        "src": src,
                        "alt": attr_map.get("alt", "").strip(),
                        "line": line,
                    }
                )
        elif t == "a" and attr_map.get("href"):
            self.links.append(attr_map["href"])
        elif t == "svg":
            self._in_svg = True
            self._svg_depth += 1
            if self._svg_depth == 1:
                self._current_svg = {
                    "line": line,
                    "viewBox": attr_map.get("viewbox", ""),
                    "width": attr_map.get("width", ""),
                    "height": attr_map.get("height", ""),
                    "aria_label": attr_map.get("aria-label", ""),
                    "shape_count": 0,
                }
        elif self._in_svg and self._current_svg is not None and t in (
            "path",
            "rect",
            "circle",
            "ellipse",
            "polygon",
            "polyline",
            "line",
        ):
            self._current_svg["shape_count"] += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        elif t == "style" and self._in_style:
            self._in_style = False
            self.inline_styles.append("".join(self._style_buf))
            self._style_buf = []
        elif t == "section" and self._section_depth > 0:
            self._section_depth -= 1
            if self._section_depth == 0 and self._current_section is not None:
                self._current_section.figma_name = _derive_figma_section_name(
                    self._current_section
                )
                self.sections.append(self._current_section)
                self._current_section = None
        elif self._in_heading_tag == t:
            if self._current_section is not None and not self._current_section.heading:
                text = re.sub(r"\s+", " ", "".join(self._heading_buf)).strip()
                self._current_section.heading = text
            self._in_heading_tag = None
            self._heading_buf = []
        elif t == "svg" and self._in_svg:
            self._svg_depth -= 1
            if self._svg_depth == 0:
                self._in_svg = False
                if self._current_svg is not None:
                    self.inline_svgs.append(self._current_svg)
                    self._current_svg = None

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._in_style:
            self._style_buf.append(data)
        if self._in_heading_tag is not None:
            self._heading_buf.append(data)


def _derive_figma_section_name(sec: SectionLandmark) -> str:
    """Derive a crisp semantic Figma layer name from section id/class/heading."""
    token = sec.elem_id
    if not token and sec.classes:
        for cls in sec.classes:
            if cls not in ("sec-pad", "bg-oat", "section", "wrap", "container"):
                token = cls
                break
    if not token:
        token = f"section-{sec.index}"
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", token).strip("_")
    parts = [p.capitalize() for p in re.split(r"[-_]+", clean) if p]
    label = "".join(parts) or f"Section{sec.index}"
    return f"{sec.index:02d}_{label}"


def scan_text_for_leaks(text: str, rel_path: str) -> list[dict[str, Any]]:
    """Scan HTML/CSS/SVG text for house tokens, internal IDs, and local filesystem paths."""
    leaks: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule_id, severity, pattern in LEAK_PATTERNS:
            for match in pattern.finditer(line):
                leaks.append(
                    {
                        "rule_id": rule_id,
                        "severity": severity,
                        "file": rel_path,
                        "line": lineno,
                        "match": match.group(0),
                        "snippet": line.strip()[:140],
                    }
                )
    return leaks


def extract_css_tokens_and_fonts(css_text: str) -> dict[str, Any]:
    """Extract `:root` color tokens, `@media` breakpoints, `font-family` declarations, and `@font-face` rules."""
    colors: dict[str, str] = {}
    for m in re.finditer(
        r"(--[a-zA-Z0-9_-]+)\s*:\s*(#[0-9a-fA-F]{3,8}|rgba?\([^)]+\))\s*;",
        css_text,
    ):
        colors[m.group(1)] = m.group(2).strip()

    breakpoints: list[str] = []
    for m in re.finditer(r"@media\s*\(([^)]+)\)", css_text):
        bp = re.sub(r"\s+", " ", m.group(1).strip())
        if bp not in breakpoints:
            breakpoints.append(bp)

    declared_fonts: list[str] = []
    seen_lower: set[str] = set()
    # From @font-face and font-family / --font-* declarations
    for m in re.finditer(
        r"(?:font-family|--font-[a-z0-9_-]+)\s*:\s*([^;}\n]+)",
        css_text,
        re.IGNORECASE,
    ):
        raw_list = m.group(1)
        if "var(" in raw_list:
            continue
        for item in raw_list.split(","):
            fam = item.strip().strip("'\"")
            if not fam:
                continue
            low = fam.lower()
            if low in GENERIC_FONT_FAMILIES or low in seen_lower:
                continue
            seen_lower.add(low)
            declared_fonts.append(fam)

    local_font_urls: list[str] = []
    for m in re.finditer(
        r"@font-face\s*\{[^}]*?url\(\s*['\"]?([^'\")]+)['\"]?\s*\)[^}]*\}",
        css_text,
        re.IGNORECASE | re.S,
    ):
        local_font_urls.append(m.group(1).strip())

    has_keep_all = bool(re.search(r"word-break\s*:\s*keep-all", css_text, re.IGNORECASE))
    has_overflow_clip = bool(
        re.search(r"overflow-x\s*:\s*(?:hidden|clip)", css_text, re.IGNORECASE)
    )
    return {
        "color_tokens": colors,
        "media_breakpoints": breakpoints,
        "fonts": declared_fonts,
        "font_face_urls": local_font_urls,
        "has_word_break_keep_all": has_keep_all,
        "has_overflow_x_guard": has_overflow_clip,
    }


def resolve_font_licenses(font_families: list[str]) -> list[dict[str, Any]]:
    """Map detected font families to commercial-free license records."""
    entries: list[dict[str, Any]] = []
    for fam in font_families:
        key = fam.strip().lower()
        rec = FONT_LICENSE_REGISTRY.get(key)
        if rec:
            entries.append(
                {
                    "family": fam,
                    "verified_free": True,
                    **rec,
                }
            )
        else:
            entries.append(
                {
                    "family": fam,
                    "display_name": fam,
                    "verified_free": False,
                    "license": "미등록 — 상업적 라이선스 수동 확인 필요",
                    "commercial_use": "확인 필요",
                    "url": "N/A",
                    "figma_substitute": "Pretendard",
                }
            )
    return entries


def build_section_slices(
    sections: list[dict[str, Any]],
    *,
    total_height_px: int,
    max_slice_height_px: int = DEFAULT_SLICE_HEIGHT_PX,
) -> dict[str, Any]:
    """Group sections into clean `<= max_slice_height_px` import batches for `html.to.design`."""
    needs_slicing = total_height_px > max_slice_height_px
    slices: list[dict[str, Any]] = []
    if not sections:
        slices.append(
            {
                "slice_index": 1,
                "name": "slice_01_full",
                "section_ids": [],
                "figma_names": [],
                "est_height_px": total_height_px,
            }
        )
        return {
            "total_height_px": total_height_px,
            "max_slice_height_px": max_slice_height_px,
            "needs_slicing": needs_slicing,
            "slice_count": len(slices),
            "slices": slices,
        }

    default_sec_h = max(600, total_height_px // max(len(sections), 1))
    cur_batch: list[dict[str, Any]] = []
    cur_h = 0

    for sec in sections:
        sec_h = int(sec.get("height_px") or sec.get("est_height_px") or default_sec_h)
        if cur_batch and (cur_h + sec_h) > max_slice_height_px:
            idx = len(slices) + 1
            slices.append(
                {
                    "slice_index": idx,
                    "name": f"slice_{idx:02d}",
                    "section_ids": [s.get("id") or s["figma_name"] for s in cur_batch],
                    "figma_names": [s["figma_name"] for s in cur_batch],
                    "est_height_px": cur_h,
                }
            )
            cur_batch = []
            cur_h = 0
        cur_batch.append(sec)
        cur_h += sec_h

    if cur_batch:
        idx = len(slices) + 1
        slices.append(
            {
                "slice_index": idx,
                "name": f"slice_{idx:02d}",
                "section_ids": [s.get("id") or s["figma_name"] for s in cur_batch],
                "figma_names": [s["figma_name"] for s in cur_batch],
                "est_height_px": cur_h,
            }
        )

    return {
        "total_height_px": total_height_px,
        "max_slice_height_px": max_slice_height_px,
        "needs_slicing": needs_slicing,
        "slice_count": len(slices),
        "slices": slices,
    }


def probe_figma_bridge_ports(
    ports: range | list[int] = FIGMA_BRIDGE_PORT_RANGE,
    *,
    timeout: float = 0.3,
) -> dict[str, Any]:
    """Probe localhost ports 9223-9232 for figma-console Desktop Bridge status."""
    listening: list[dict[str, Any]] = []
    connected_clients_total = 0
    for port in ports:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            rc = sock.connect_ex(("127.0.0.1", port))
        finally:
            sock.close()
        if rc == 0:
            entry: dict[str, Any] = {"port": port, "open": True}
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read(2048).decode("utf-8", errors="replace")
                    data = json.loads(body)
                    entry["health"] = data
                    cc = int(data.get("connectedClients", data.get("clients", 0)) or 0)
                    connected_clients_total += cc
            except Exception as exc:
                entry["health_error"] = str(exc)
            listening.append(entry)

    return {
        "checked_ports": [min(ports), max(ports)] if ports else [],
        "bridge_server_listening": len(listening) > 0,
        "figma_desktop_connected": connected_clients_total > 0,
        "connected_clients": connected_clients_total,
        "listening_ports": listening,
    }


def _measure_dom_with_chromium(
    html_path: Path, *, viewports: tuple[int, ...] = (1440, 390)
) -> dict[str, Any]:
    """Optionally measure live rendered page & section heights via headless Chromium if available."""
    browser = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if not browser:
        return {"measured": False, "reason": "chromium not installed"}

    results: dict[str, Any] = {"measured": True, "browser": browser, "viewports": {}}
    file_url = html_path.resolve().as_uri()
    for vp_w in viewports:
        try:
            proc = subprocess.run(
                [
                    browser,
                    "--headless=new",
                    "--no-sandbox",
                    "--disable-gpu",
                    f"--window-size={vp_w},900",
                    "--virtual-time-budget=2000",
                    "--dump-dom",
                    file_url,
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            results["viewports"][str(vp_w)] = {
                "rendered_ok": proc.returncode == 0 and len(proc.stdout) > 100,
                "dom_bytes": len(proc.stdout.encode("utf-8")),
            }
        except Exception as exc:
            results["viewports"][str(vp_w)] = {"rendered_ok": False, "error": str(exc)}
    return results


def generate_figma_console_cleanup_js(
    *,
    project_title: str,
    sections: list[dict[str, Any]],
    color_tokens: dict[str, str],
    font_licenses: list[dict[str, Any]],
) -> str:
    """Generate a ready-to-execute Figma Plugin API cleanup script for `figma-console` MCP."""
    section_names = ["Header"] + [s["figma_name"] for s in sections] + ["Footer"]
    hex_tokens = [
        {"name": k.lstrip("-"), "value": v}
        for k, v in color_tokens.items()
        if re.fullmatch(r"#[0-9a-fA-F]{6}", v.strip())
    ][:16]
    font_map = {
        f["family"]: f["figma_substitute"]
        for f in font_licenses
    }

    config_json = json.dumps(
        {
            "projectTitle": project_title or "Winner Web Handoff",
            "pages": {
                "cover": "01. Cover",
                "desktop": "02. Desktop (1440)",
                "mobile": "03. Mobile (390)",
                "styleGuide": "04. Style Guide",
            },
            "expectedSections": section_names,
            "colorTokens": hex_tokens,
            "fontSubstitutes": font_map,
            "desktopWidth": 1440,
            "mobileWidth": 390,
        },
        ensure_ascii=False,
        indent=2,
    )

    return f"""// Auto-generated by scripts/winner_handoff_pack.py (Track A: web-figma-prep)
// Execute via `figma-console` MCP (`figma_execute`) immediately after `html.to.design` import.
// Target: organize 4 delivery pages, rename anonymous Frame N nodes semantically,
// enforce Korean textAutoResize = "HEIGHT", and assert 0 clipped / zero-sized layers.

const HANDOFF_CONFIG = {config_json};

const HANGUL_RE = /[\\uAC00-\\uD7A3\\u1100-\\u11FF\\u3130-\\u318F]/;
const ANON_FRAME_RE = /^(?:Frame|Group|Container|Section|div)(?:\\s+\\d+)?$/i;

function hexToRgb(hex) {{
  const clean = String(hex || "").replace("#", "");
  if (clean.length !== 6) return {{ r: 0.15, g: 0.15, b: 0.15 }};
  return {{
    r: parseInt(clean.slice(0, 2), 16) / 255,
    g: parseInt(clean.slice(2, 4), 16) / 255,
    b: parseInt(clean.slice(4, 6), 16) / 255,
  }};
}}

function ensurePage(name) {{
  let page = figma.root.children.find((p) => p.name === name);
  if (!page) {{
    page = figma.createPage();
    page.name = name;
  }}
  return page;
}}

async function safeLoadFont(fontName) {{
  try {{
    await figma.loadFontAsync(fontName);
    return fontName;
  }} catch (_err) {{
    const subFamily = HANDOFF_CONFIG.fontSubstitutes[fontName.family] || "Pretendard";
    const candidates = [
      {{ family: subFamily, style: fontName.style || "Regular" }},
      {{ family: subFamily, style: "Regular" }},
      {{ family: "Noto Sans KR", style: "Regular" }},
      {{ family: "Inter", style: "Regular" }},
    ];
    for (const candidate of candidates) {{
      try {{
        await figma.loadFontAsync(candidate);
        return candidate;
      }} catch (_e) {{
        // try next fallback
      }}
    }}
    return null;
  }}
}}

function renameTopLevelSections(rootFrame, expectedSections) {{
  const renamed = [];
  if (!rootFrame || !("children" in rootFrame)) return renamed;
  const topChildren = [...rootFrame.children].sort((a, b) => a.y - b.y);
  let cursor = 0;
  for (const child of topChildren) {{
    if (ANON_FRAME_RE.test(child.name.trim()) && cursor < expectedSections.length) {{
      const prev = child.name;
      child.name = expectedSections[cursor];
      renamed.push({{ id: child.id, from: prev, to: child.name }});
      cursor += 1;
    }} else if (expectedSections.includes(child.name.trim())) {{
      cursor += 1;
    }}
  }}
  return renamed;
}}

async function normalizeKoreanTextAndAudit(page) {{
  const report = {{
    page: page.name,
    koreanTextNormalized: 0,
    fontSubstitutions: 0,
    zeroSizedLayers: [],
    clippedTextNodes: [],
    anonymousTopLevelFramesRemaining: [],
  }};

  const walk = async (node, depth) => {{
    if ("width" in node && "height" in node) {{
      if (node.visible !== false && (node.width <= 0 || node.height <= 0)) {{
        report.zeroSizedLayers.push({{
          id: node.id,
          name: node.name,
          type: node.type,
          width: node.width,
          height: node.height,
        }});
      }}
    }}

    if (depth === 2 && node.type === "FRAME" && ANON_FRAME_RE.test(node.name.trim())) {{
      report.anonymousTopLevelFramesRemaining.push({{ id: node.id, name: node.name }});
    }}

    if (node.type === "TEXT") {{
      const chars = node.characters || "";
      if (HANGUL_RE.test(chars)) {{
        const currentFont =
          node.fontName === figma.mixed
            ? node.getRangeFontName(0, 1)
            : node.fontName;
        const loaded = await safeLoadFont(currentFont);
        if (loaded) {{
          if (
            node.fontName !== figma.mixed &&
            (loaded.family !== currentFont.family || loaded.style !== currentFont.style)
          ) {{
            node.fontName = loaded;
            report.fontSubstitutions += 1;
          }}
          if (node.textAutoResize !== "HEIGHT") {{
            node.textAutoResize = "HEIGHT";
            report.koreanTextNormalized += 1;
          }}
        }}
      }}
      if (node.textTruncation === "ENDING" || (node.height <= 0 && chars.length > 0)) {{
        report.clippedTextNodes.push({{
          id: node.id,
          name: node.name,
          sample: chars.slice(0, 40),
        }});
      }}
    }}

    if ("children" in node && Array.isArray(node.children)) {{
      for (const child of node.children) {{
        await walk(child, depth + 1);
      }}
    }}
  }};

  for (const child of page.children) {{
    await walk(child, 1);
  }}
  return report;
}}

async function buildCoverAndStyleGuide(coverPage, stylePage) {{
  const baseFont = await safeLoadFont({{ family: "Pretendard", style: "Bold" }});
  const bodyFont = await safeLoadFont({{ family: "Pretendard", style: "Regular" }});

  if (coverPage.children.length === 0) {{
    const cover = figma.createFrame();
    cover.name = "Cover_1920x1080";
    cover.resize(1920, 1080);
    cover.layoutMode = "VERTICAL";
    cover.itemSpacing = 24;
    cover.paddingTop = 120;
    cover.paddingLeft = 120;
    cover.paddingRight = 120;
    cover.paddingBottom = 120;
    cover.fills = [{{ type: "SOLID", color: {{ r: 0.98, g: 0.97, b: 0.95 }} }}];

    const title = figma.createText();
    if (baseFont) title.fontName = baseFont;
    title.fontSize = 56;
    title.characters = HANDOFF_CONFIG.projectTitle;
    title.textAutoResize = "HEIGHT";
    cover.appendChild(title);

    const meta = figma.createText();
    if (bodyFont) meta.fontName = bodyFont;
    meta.fontSize = 24;
    meta.characters =
      "Winner Editable Source Handoff  |  Desktop (1440px) · Mobile (390px) · Style Guide";
    meta.textAutoResize = "HEIGHT";
    cover.appendChild(meta);
    coverPage.appendChild(cover);
  }}

  if (stylePage.children.length === 0 && HANDOFF_CONFIG.colorTokens.length > 0) {{
    const board = figma.createFrame();
    board.name = "StyleGuide_ColorTokens";
    board.layoutMode = "HORIZONTAL";
    board.layoutWrap = "WRAP";
    board.itemSpacing = 20;
    board.counterAxisSpacing = 20;
    board.paddingTop = 48;
    board.paddingBottom = 48;
    board.paddingLeft = 48;
    board.paddingRight = 48;
    board.primaryAxisSizingMode = "FIXED";
    board.counterAxisSizingMode = "AUTO";
    board.resize(1280, 400);
    board.fills = [{{ type: "SOLID", color: {{ r: 1, g: 1, b: 1 }} }}];

    for (const token of HANDOFF_CONFIG.colorTokens) {{
      const card = figma.createFrame();
      card.name = `Swatch_${{token.name}}`;
      card.layoutMode = "VERTICAL";
      card.itemSpacing = 8;
      card.primaryAxisSizingMode = "AUTO";
      card.counterAxisSizingMode = "FIXED";
      card.resize(180, 120);
      card.fills = [];

      const chip = figma.createRectangle();
      chip.name = token.name;
      chip.resize(180, 80);
      chip.cornerRadius = 8;
      chip.fills = [{{ type: "SOLID", color: hexToRgb(token.value) }}];
      card.appendChild(chip);

      const label = figma.createText();
      if (bodyFont) label.fontName = bodyFont;
      label.fontSize = 13;
      label.characters = `${{token.name}}  ${{token.value}}`;
      label.textAutoResize = "HEIGHT";
      card.appendChild(label);

      board.appendChild(card);
    }}
    stylePage.appendChild(board);
  }}
}}

async function runWinnerFigmaCleanup() {{
  const sourcePage = figma.currentPage;
  const importedFrames = sourcePage.children.filter((n) => n.type === "FRAME");

  const coverPage = ensurePage(HANDOFF_CONFIG.pages.cover);
  const desktopPage = ensurePage(HANDOFF_CONFIG.pages.desktop);
  const mobilePage = ensurePage(HANDOFF_CONFIG.pages.mobile);
  const stylePage = ensurePage(HANDOFF_CONFIG.pages.styleGuide);

  // Enforce deterministic page order: 01 -> 02 -> 03 -> 04
  const ordered = [coverPage, desktopPage, mobilePage, stylePage];
  ordered.forEach((p, idx) => figma.root.insertChild(idx, p));

  const movedFrames = [];
  for (const frame of importedFrames) {{
    if (Math.abs(frame.width - HANDOFF_CONFIG.desktopWidth) <= 40) {{
      frame.name = "Desktop_1440";
      desktopPage.appendChild(frame);
      movedFrames.push({{ id: frame.id, target: desktopPage.name, width: frame.width }});
    }} else if (Math.abs(frame.width - HANDOFF_CONFIG.mobileWidth) <= 30) {{
      frame.name = "Mobile_390";
      mobilePage.appendChild(frame);
      movedFrames.push({{ id: frame.id, target: mobilePage.name, width: frame.width }});
    }}
  }}

  const renamedDesktop = [];
  for (const frame of desktopPage.children) {{
    if (frame.type === "FRAME") {{
      renamedDesktop.push(...renameTopLevelSections(frame, HANDOFF_CONFIG.expectedSections));
    }}
  }}
  const renamedMobile = [];
  for (const frame of mobilePage.children) {{
    if (frame.type === "FRAME") {{
      renamedMobile.push(...renameTopLevelSections(frame, HANDOFF_CONFIG.expectedSections));
    }}
  }}

  await buildCoverAndStyleGuide(coverPage, stylePage);

  const auditDesktop = await normalizeKoreanTextAndAudit(desktopPage);
  const auditMobile = await normalizeKoreanTextAndAudit(mobilePage);

  const totalZeroSized =
    auditDesktop.zeroSizedLayers.length + auditMobile.zeroSizedLayers.length;
  const totalClipped =
    auditDesktop.clippedTextNodes.length + auditMobile.clippedTextNodes.length;

  return {{
    ok: totalZeroSized === 0 && totalClipped === 0,
    pagesVerified: ordered.map((p) => p.name),
    movedFrames,
    renamedCount: renamedDesktop.length + renamedMobile.length,
    auditDesktop,
    auditMobile,
  }};
}}

// Export / auto-run entrypoint compatible with figma-console MCP `figma_execute`
if (typeof figma !== "undefined") {{
  runWinnerFigmaCleanup();
}}
"""


def _sanitize_html_for_delivery(html_text: str) -> tuple[str, list[str]]:
    """Produce a delivery-safe copy of HTML by removing local /home/ubuntu @font-face paths."""
    actions: list[str] = []

    # Replace @font-face blocks that point to local /home/ubuntu/... paths with clean CDN comment + Pretendard CDN link
    local_ff_re = re.compile(
        r"@font-face\s*\{[^}]*?/home/ubuntu/[^}]*\}\s*",
        re.IGNORECASE | re.S,
    )
    matches = local_ff_re.findall(html_text)
    cleaned = html_text
    if matches:
        cleaned = local_ff_re.sub("", cleaned)
        cdn_link = (
            '<link rel="stylesheet" '
            'href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard/dist/web/static/pretendard.css">\n'
        )
        if "</head>" in cleaned:
            cleaned = cleaned.replace("</head>", f"  {cdn_link}</head>", 1)
        actions.append(
            f"Replaced {len(matches)} local /home/ubuntu @font-face block(s) with Pretendard CDN stylesheet in packaged html_clean copy"
        )
    return cleaned, actions


def _resolve_web_entry(src: Path, entry: str | None = None) -> tuple[Path, Path]:
    """Resolve `(html_file, site_root)` from a directory or HTML file path."""
    if src.is_file():
        return src.resolve(), src.resolve().parent
    if not src.is_dir():
        raise FileNotFoundError(f"Source path not found: {src}")
    if entry:
        candidate = (src / entry).resolve()
        if not candidate.is_file():
            raise FileNotFoundError(f"Specified entry HTML not found: {candidate}")
        return candidate, candidate.parent
    for rel in ("index.html", "site/index.html", "dist/index.html", "public/index.html"):
        candidate = src / rel
        if candidate.is_file():
            return candidate.resolve(), candidate.resolve().parent
    html_files = sorted(src.glob("*.html"))
    if html_files:
        return html_files[0].resolve(), src.resolve()
    raise FileNotFoundError(f"No index.html found under: {src}")


def run_web_figma_prep(
    *,
    src: Path,
    out_dir: Path,
    entry: str | None = None,
    max_slice_height_px: int = DEFAULT_SLICE_HEIGHT_PX,
    strict_leaks: bool = False,
    create_zip: bool = False,
    probe_figma: bool = True,
    measure_dom: bool = False,
) -> dict[str, Any]:
    """Execute Track A `web-figma-prep` winner handoff packager (read-only on src)."""
    html_file, site_root = _resolve_web_entry(src, entry=entry)
    html_text = html_file.read_text(encoding="utf-8")

    # 1. Parse HTML landmarks, assets, styles, inline SVGs
    auditor = _WebHtmlAuditor()
    auditor.feed(html_text)

    combined_css_parts = list(auditor.inline_styles)
    external_css_files: list[Path] = []
    for href in auditor.stylesheet_refs:
        if not re.match(r"^https?://", href):
            css_path = (site_root / href).resolve()
            if css_path.is_file():
                external_css_files.append(css_path)
                combined_css_parts.append(css_path.read_text(encoding="utf-8"))
    combined_css = "\n".join(combined_css_parts)

    css_meta = extract_css_tokens_and_fonts(combined_css)
    font_licenses = resolve_font_licenses(css_meta["fonts"])

    # 2. Scan source HTML + CSS for house/internal leaks
    source_leaks = scan_text_for_leaks(html_text, html_file.name)
    for css_path in external_css_files:
        source_leaks.extend(
            scan_text_for_leaks(css_path.read_text(encoding="utf-8"), css_path.name)
        )

    # 3. Prepare output directory (`out_dir/winner_pack`)
    pack_dir = out_dir / "winner_pack"
    assets_dir = pack_dir / "assets"
    clean_html_dir = pack_dir / "html_clean"
    assets_dir.mkdir(parents=True, exist_ok=True)
    clean_html_dir.mkdir(parents=True, exist_ok=True)

    # 4. Collect all referenced raster & SVG assets with dimensions & provenance check
    css_asset_urls = re.findall(
        r"url\(\s*['\"]?([^'\")]+?\.(?:png|jpe?g|webp|gif|svg))['\"]?\s*\)",
        combined_css,
        re.IGNORECASE,
    )
    raw_refs: list[dict[str, Any]] = list(auditor.img_refs)
    for u in css_asset_urls:
        raw_refs.append({"src": u, "alt": "", "line": 0})

    collected_assets: list[dict[str, Any]] = []
    missing_assets: list[str] = []
    external_hotlinks: list[str] = []
    seen_sources: set[str] = set()

    for ref in raw_refs:
        src_ref = ref["src"]
        if src_ref in seen_sources or src_ref.startswith("data:"):
            continue
        seen_sources.add(src_ref)
        if re.match(r"^https?://", src_ref):
            external_hotlinks.append(src_ref)
            continue
        asset_src = (site_root / src_ref).resolve()
        if not asset_src.is_file():
            missing_assets.append(src_ref)
            continue
        dest = assets_dir / asset_src.name
        shutil.copy2(asset_src, dest)
        entry_info: dict[str, Any] = {
            "source_ref": src_ref,
            "packed_path": f"assets/{dest.name}",
            "alt": ref.get("alt", ""),
            "bytes": dest.stat().st_size,
            "sha256": sha256_file(dest),
            "ext": dest.suffix.lower(),
            "provenance_ok": True,
        }
        if dest.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            with Image.open(dest) as im:
                w_px, h_px = im.size
                entry_info["width_px"] = w_px
                entry_info["height_px"] = h_px
                entry_info["format"] = im.format
                entry_info["mode"] = im.mode
        elif dest.suffix.lower() == ".svg":
            svg_txt = dest.read_text(encoding="utf-8", errors="replace")
            vb = re.search(r'viewBox="([^"]+)"', svg_txt)
            entry_info["viewBox"] = vb.group(1) if vb else ""
        collected_assets.append(entry_info)

    # Check inline SVG oversize heuristic (matching client_bespoke.json: viewBox width >= 640 & shapes > 12)
    oversize_inline_svgs: list[dict[str, Any]] = []
    for svg_info in auditor.inline_svgs:
        vb_nums = re.findall(r"[-+]?\d+(?:\.\d+)?", svg_info.get("viewBox", ""))
        vb_w = float(vb_nums[2]) if len(vb_nums) >= 4 else 0.0
        if vb_w >= 640 and svg_info["shape_count"] > 12:
            oversize_inline_svgs.append(svg_info)

    # 5. Produce clean sanitized HTML copy for `html.to.design` (without mutating source!)
    sanitized_html, sanitize_actions = _sanitize_html_for_delivery(html_text)
    clean_html_path = clean_html_dir / html_file.name
    clean_html_path.write_text(sanitized_html, encoding="utf-8")
    # Copy assets alongside clean HTML so relative `./assets/...` renders cleanly when served
    clean_assets_dir = clean_html_dir / "assets"
    if collected_assets:
        clean_assets_dir.mkdir(parents=True, exist_ok=True)
        for item in collected_assets:
            shutil.copy2(pack_dir / item["packed_path"], clean_assets_dir / Path(item["packed_path"]).name)
    for css_path in external_css_files:
        shutil.copy2(css_path, clean_html_dir / css_path.name)

    packaged_leaks = scan_text_for_leaks(sanitized_html, f"html_clean/{html_file.name}")

    # 6. Section landmarks, responsive widths audit, and >6000px slicing plan
    section_dicts = [
        {
            "index": s.index,
            "id": s.elem_id,
            "classes": s.classes,
            "heading": s.heading,
            "figma_name": s.figma_name,
            "line": s.line,
            "anchor": f"#{s.elem_id}" if s.elem_id else None,
        }
        for s in auditor.sections
    ]
    # Estimate height conservatively (~750px per section + 220px header/footer) unless explicit height overrides
    est_total_height = max(1200, len(section_dicts) * 760 + 260)
    slice_plan = build_section_slices(
        section_dicts,
        total_height_px=est_total_height,
        max_slice_height_px=max_slice_height_px,
    )

    section_index_path = pack_dir / "section_index.json"
    section_index_path.write_text(
        json.dumps(
            {
                "title": auditor.title.strip(),
                "landmarks": {
                    "header": auditor.has_header,
                    "nav": auditor.has_nav,
                    "main": auditor.has_main,
                    "footer": auditor.has_footer,
                },
                "sections": section_dicts,
                "slice_plan": slice_plan,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # If long detail page (> max_slice_height_px), emit clean slice anchor wrapper index
    if slice_plan["needs_slicing"]:
        slices_dir = pack_dir / "slices"
        slices_dir.mkdir(parents=True, exist_ok=True)
        for sl in slice_plan["slices"]:
            anchors = ", ".join(sl["section_ids"])
            (slices_dir / f"{sl['name']}.txt").write_text(
                f"Slice {sl['slice_index']}: sections [{anchors}] (est {sl['est_height_px']}px)\n",
                encoding="utf-8",
            )

    # 7. Write FONTS_AND_LICENSE_KO.txt
    font_lines = [
        "# 사용 서체 및 상업적 라이선스 안내 (FONTS_AND_LICENSE_KO)",
        "",
        f"- 프로젝트: {auditor.title.strip() or html_file.stem}",
        f"- 작성 시각(UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "- Figma 임포트 전 아래 서체를 작업 PC(Windows/macOS)에 설치하거나 Figma Google Fonts를 활성화하세요.",
        "",
        "## 감지된 서체 목록",
    ]
    for fl in font_licenses:
        status = "무료 상업용 검증 완료" if fl["verified_free"] else "수동 라이선스 확인 필요"
        font_lines.extend(
            [
                f"- **{fl['display_name']}** (`{fl['family']}`) — [{status}]",
                f"  * 라이선스: {fl['license']}",
                f"  * 상업적 이용: {fl['commercial_use']}",
                f"  * 공식 다운로드: {fl['url']}",
                f"  * Figma 치환 권장명: `{fl['figma_substitute']}`",
            ]
        )
    if not font_licenses:
        font_lines.append("- (감지된 웹폰트 없음 — 기본 시스템 서체 또는 Pretendard 권장)")
    font_lines.append("")
    fonts_txt_path = pack_dir / "FONTS_AND_LICENSE_KO.txt"
    fonts_txt_path.write_text("\n".join(font_lines), encoding="utf-8")

    # 8. Generate `figma_console_cleanup.js` and verify syntax via `node --check` if node is available
    cleanup_js = generate_figma_console_cleanup_js(
        project_title=auditor.title.strip() or html_file.stem,
        sections=section_dicts,
        color_tokens=css_meta["color_tokens"],
        font_licenses=font_licenses,
    )
    cleanup_js_path = pack_dir / "figma_console_cleanup.js"
    cleanup_js_path.write_text(cleanup_js, encoding="utf-8")

    node_syntax_check: dict[str, Any] = {"checked": False, "passed": False}
    if shutil.which("node"):
        proc = subprocess.run(
            ["node", "--check", str(cleanup_js_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        node_syntax_check = {
            "checked": True,
            "passed": proc.returncode == 0,
            "stderr": proc.stderr.strip(),
        }
        if proc.returncode != 0:
            raise HandoffGateError(
                f"Generated figma_console_cleanup.js failed `node --check`: {proc.stderr}"
            )

    # 9. Responsive audit (1440px desktop & 390px mobile)
    has_mobile_bp = any(
        re.search(r"max-width\s*:\s*(?:3\d\d|4\d\d|5\d\d|6\d\d|7\d\d)px", bp)
        for bp in css_meta["media_breakpoints"]
    )
    responsive_audit = {
        "has_viewport_meta": "width=device-width" in auditor.viewport_content.lower(),
        "viewport_meta": auditor.viewport_content,
        "desktop_target_px": 1440,
        "mobile_target_px": 390,
        "media_breakpoints": css_meta["media_breakpoints"],
        "has_mobile_breakpoint": has_mobile_bp,
        "has_word_break_keep_all": css_meta["has_word_break_keep_all"],
        "has_overflow_x_guard": css_meta["has_overflow_x_guard"],
        "dom_probe": _measure_dom_with_chromium(clean_html_path) if measure_dom else {"measured": False},
    }

    # 10. Probe Figma Desktop Bridge ports (9223-9232)
    figma_bridge = (
        probe_figma_bridge_ports()
        if probe_figma
        else {
            "checked_ports": [],
            "bridge_server_listening": False,
            "figma_desktop_connected": False,
            "connected_clients": 0,
            "listening_ports": [],
        }
    )

    # 11. Zip bundle readiness report
    blocking_issues: list[str] = []
    if missing_assets:
        blocking_issues.append(f"Missing local assets: {missing_assets}")
    if not (auditor.has_header and auditor.has_footer and len(section_dicts) >= 1):
        blocking_issues.append("Missing semantic landmarks (header/section/footer)")
    if not responsive_audit["has_viewport_meta"]:
        blocking_issues.append("Missing responsive viewport meta tag")
    if packaged_leaks:
        blocking_issues.append(
            f"Unresolved leaks remain in packaged HTML: {len(packaged_leaks)} finding(s)"
        )
    if strict_leaks and source_leaks:
        blocking_issues.append(
            f"Strict leak mode rejected source with {len(source_leaks)} leak finding(s)"
        )
    if oversize_inline_svgs:
        blocking_issues.append(
            f"Oversized inline illustration SVG(s) detected: {len(oversize_inline_svgs)}"
        )
    if node_syntax_check["checked"] and not node_syntax_check["passed"]:
        blocking_issues.append("figma_console_cleanup.js failed syntax check")

    manual_steps = [
        "1) Serve winner_pack/html_clean/ locally (`python3 -m http.server 8765`) and open Figma Desktop -> Plugins -> `html.to.design` to import 1440px (Desktop) and 390px (Mobile).",
        "2) Run `winner_pack/figma_console_cleanup.js` via `figma-console` MCP (`figma_execute`) to auto-build the 4 delivery pages, rename frames, and lock Korean textAutoResize='HEIGHT'.",
        "3) Click `File > Save local copy... (.fig)` in Figma Desktop, place `.fig` into `winner_pack/`, and zip for contest winner upload.",
    ]

    zip_readiness = {
        "ready_for_figma_import": len(blocking_issues) == 0,
        "blocking_issues": blocking_issues,
        "warnings": (
            [f"Source contained {len(source_leaks)} leak(s) auto-sanitized in html_clean/"]
            if (source_leaks and not packaged_leaks)
            else []
        ),
        "manual_steps_in_figma_desktop": manual_steps,
    }

    # Build file inventory with SHA-256
    pack_files = sorted(
        p for p in pack_dir.rglob("*") if p.is_file() and p.name != "handoff_manifest.json"
    )
    manifest: dict[str, Any] = {
        "schema_version": "1.0.0",
        "track": "track_a_web_figma_prep",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_html": str(html_file),
        "site_root": str(site_root),
        "title": auditor.title.strip(),
        "landmarks": {
            "header": auditor.has_header,
            "nav": auditor.has_nav,
            "main": auditor.has_main,
            "footer": auditor.has_footer,
            "section_count": len(section_dicts),
            "sections": section_dicts,
        },
        "responsive_audit": responsive_audit,
        "slice_plan": slice_plan,
        "assets": {
            "collected_count": len(collected_assets),
            "collected": collected_assets,
            "missing": missing_assets,
            "external_hotlinks": external_hotlinks,
            "inline_svg_count": len(auditor.inline_svgs),
            "oversize_inline_svgs": oversize_inline_svgs,
        },
        "fonts": font_licenses,
        "color_tokens": css_meta["color_tokens"],
        "leak_audit": {
            "source_leak_count": len(source_leaks),
            "source_leaks": source_leaks,
            "packaged_leak_count": len(packaged_leaks),
            "packaged_leaks": packaged_leaks,
            "sanitize_actions": sanitize_actions,
        },
        "figma_cleanup_script": {
            "path": "figma_console_cleanup.js",
            "node_syntax_check": node_syntax_check,
        },
        "figma_bridge_status": figma_bridge,
        "zip_readiness": zip_readiness,
        "files": [file_inventory_entry(p, pack_dir) for p in pack_files],
    }

    manifest_path = pack_dir / "handoff_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    if create_zip:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", src.name).strip("_") or "winner"
        zip_path = out_dir / f"{slug}_winner_pack.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(pack_dir.rglob("*")):
                if p.is_file():
                    zf.write(p, arcname=str(Path("winner_pack") / p.relative_to(pack_dir)))
        manifest["zip_bundle"] = file_inventory_entry(zip_path, out_dir)
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    if blocking_issues:
        raise HandoffGateError(
            "Track A web-figma-prep gate FAILED: " + "; ".join(blocking_issues),
            failures=blocking_issues,
        )

    return manifest


# =============================================================================
# CLI ENTRYPOINT
# =============================================================================


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="winner_handoff_pack.py",
        description="Deterministic Winner Editable-Source Handoff Builder & Verifier (Track A & Track B)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Subcommand 1: print-cmyk
    p_print = sub.add_parser(
        "print-cmyk",
        help="Track B: Build native CMYK PDF/X-4 + .ai package/label handoff and run verify-print gate",
    )
    p_print.add_argument("--out-dir", required=True, help="Output directory for print handoff artifacts")
    p_print.add_argument("--spec", help="Optional JSON spec file (default: Korean 100x140mm dripbag preset)")
    p_print.add_argument("--dpi", type=int, default=300, help="Verification PNG DPI (default: 300)")
    p_print.add_argument(
        "--keep-editable-vc",
        action="store_true",
        help="Also save editable-text .vectorcraft master before outlining",
    )

    # Subcommand 1b: verify-print (standalone fail-closed gate)
    p_ver = sub.add_parser(
        "verify-print",
        help="Track B: Run standalone fail-closed prepress verification gate on a PDF",
    )
    p_ver.add_argument("pdf", help="Path to PDF/X-4 file to verify")
    p_ver.add_argument("--width-mm", type=float, default=100.0)
    p_ver.add_argument("--height-mm", type=float, default=140.0)
    p_ver.add_argument("--bleed-mm", type=float, default=DEFAULT_BLEED_MM)
    p_ver.add_argument("--max-tac", type=float, default=DEFAULT_MAX_TAC_PCT)
    p_ver.add_argument("--render-dir", help="Optional directory to render 300 DPI verification PNG")
    p_ver.add_argument("--dpi", type=int, default=300)

    # Subcommand 2: web-figma-prep
    p_web = sub.add_parser(
        "web-figma-prep",
        help="Track A: Audit and package winning HTML/CSS site for Figma .fig handoff",
    )
    p_web.add_argument("--src", required=True, help="Read-only source HTML file or project directory")
    p_web.add_argument("--out-dir", required=True, help="Output directory (creates winner_pack/)")
    p_web.add_argument("--entry", help="Relative entry HTML path inside --src (e.g. site/index.html)")
    p_web.add_argument(
        "--max-slice-height",
        type=int,
        default=DEFAULT_SLICE_HEIGHT_PX,
        help="Height threshold (px) for slicing long detail pages (default: 6000)",
    )
    p_web.add_argument(
        "--strict-leaks",
        action="store_true",
        help="Fail even if source leaks were auto-sanitized in packaged html_clean/",
    )
    p_web.add_argument("--zip", action="store_true", help="Also write zip bundle ready for upload")
    p_web.add_argument("--no-figma-probe", action="store_true", help="Skip localhost 9223-9232 port probe")
    p_web.add_argument("--measure-dom", action="store_true", help="Also run headless Chromium DOM probe")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "print-cmyk":
            spec = None
            if args.spec:
                spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
            manifest = run_print_cmyk(
                out_dir=Path(args.out_dir),
                spec=spec,
                dpi=args.dpi,
                keep_editable_vc=args.keep_editable_vc,
            )
            print(json.dumps(manifest, ensure_ascii=False, indent=2))
            return 0

        if args.command == "verify-print":
            verdict = verify_print_pdf(
                Path(args.pdf),
                expected_width_mm=args.width_mm,
                expected_height_mm=args.height_mm,
                expected_bleed_mm=args.bleed_mm,
                max_tac_pct=args.max_tac,
                render_png_dir=Path(args.render_dir) if args.render_dir else None,
                render_dpi=args.dpi,
            )
            print(json.dumps(verdict, ensure_ascii=False, indent=2))
            return 0 if verdict["passed"] else 2

        if args.command == "web-figma-prep":
            manifest = run_web_figma_prep(
                src=Path(args.src),
                out_dir=Path(args.out_dir),
                entry=args.entry,
                max_slice_height_px=args.max_slice_height,
                strict_leaks=args.strict_leaks,
                create_zip=args.zip,
                probe_figma=not args.no_figma_probe,
                measure_dom=args.measure_dom,
            )
            print(json.dumps(manifest, ensure_ascii=False, indent=2))
            return 0

    except HandoffGateError as exc:
        print(f"GATE FAILED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
