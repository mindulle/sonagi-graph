#!/usr/bin/env python3
"""콘택트 시트 한글 두부 회귀의 시각 증명 PNG를 만든다 (GRAPH-143).

운영 이미지에는 폰트 마운트가 없을 수 있고, 그때 Pillow 기본 글꼴(Aileron)은
한글 글리프가 없어 라벨이 ▯▯로 떨어진다. 이 스크립트는 두 장을 만든다:

  contact-sheet-baseline-tofu.png  ASCII 전용 글꼴만 있을 때(두부 재현)
  contact-sheet.png                나눔 글꼴이 있을 때(정상 한글)

같은 입력·같은 레이아웃이라 두 장을 나란히 열면 라벨 밴드만 다르다. 실행:

    python3 scripts/verify_contact_sheet_hangul.py --out /tmp/contact-sheet-proof

이미지 안에서(이미 fonts-nanum 포함) 그대로 돌려도 되고, 폰트 없는 환경에서
baseline만 보고 싶으면 `--baseline-only`를 준다. `--out`을 주지 않으면
`/tmp/sonagi-contact-sheet-hangul/`에 쓴다. 시각·난수를 쓰지 않으므로 같은
환경이면 같은 바이트가 나온다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

from PIL import Image

# 저장소 루트를 sys.path에 넣는다(스크립트를 어느 cwd에서 돌려도 `graphs`를 읽게).
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TITLES = ("숙소의 아침", "린넨 콘솔", "차분한 여백", "비 오는 날의 차")
BRIEF = "숙소의 아침 — 차분한 린넨 콘솔"


def _items(run_dir: Path):
    items = []
    for index, title in enumerate(TITLES):
        png = run_dir / f"thumb-{index}.png"
        Image.new("RGB", (300, 420), (247, 245, 240)).save(png, "PNG")
        items.append(
            {
                "id": f"{title}-desktop-light",
                "png": str(png),
                "style": title,
                "theme": "light",
            }
        )
    return items


def _compose(run_dir: Path, name: str) -> Dict[str, Any]:
    from graphs.profiles import contact_sheet

    return contact_sheet.compose(
        _items(run_dir),
        out=run_dir / name,
        run_id="entry-hangul-proof",
        seed="hostandard",
        brief=BRIEF,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        default="/tmp/sonagi-contact-sheet-hangul",
        help="증명 PNG를 쓸 디렉터리",
    )
    parser.add_argument(
        "--baseline-only",
        action="store_true",
        help="ASCII 전용 글꼴로 두부 재현본만 만든다",
    )
    args = parser.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    from graphs.profiles import board

    if not args.baseline_only:
        fixed = _compose(out, "contact-sheet.png")
        print(
            json.dumps(
                {
                    "sheet": fixed["path"],
                    "font": fixed["font"],
                    "font_fallback": fixed["font_fallback"],
                    "hangul_ok": fixed["hangul_ok"],
                    "tofu_texts": fixed["tofu_texts"],
                },
                ensure_ascii=False,
            )
        )

    # ASCII 전용 글꼴만 남긴 환경을 흉내 내 두부를 재현한다.
    board._font_covers_hangul.cache_clear()
    original = (board.REGULAR_FONTS, board.BOLD_FONTS)
    try:
        board.REGULAR_FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",)
        board.BOLD_FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",)
        tofu = _compose(out, "contact-sheet-baseline-tofu.png")
    finally:
        board.REGULAR_FONTS, board.BOLD_FONTS = original
        board._font_covers_hangul.cache_clear()

    print(
        json.dumps(
            {
                "baseline": tofu["path"],
                "font": tofu["font"],
                "font_fallback": tofu["font_fallback"],
                "hangul_ok": tofu["hangul_ok"],
                "tofu_texts": tofu["tofu_texts"][:2],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
