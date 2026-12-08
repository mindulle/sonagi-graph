#!/usr/bin/env python3
"""Craft CLI · Headless HTML 목업 패키징 러너 (GRAPH-152 / Batch 1).

고정 보드 3종(`web_thumb_1200x900`·`mobile_board`·`package_board`)은
`designcraft-cli` + `photocraft-cli`로 렌더하고, 풀블리드/멀티보드 3종
(`loud_cover_1200x1200`·`studio_banner_1920x240`·`storyboard_1920`)은
Headless Playwright + `photocraft-cli`로 렌더·검증한다.

```bash
# 템플릿 목록
python3 scripts/mockup_pack.py --list

# 1:1 풀블리드 커버
python3 scripts/mockup_pack.py loud_cover_1200x1200 \
    --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
    --out /tmp/mockups/cover

# 1920px 세로 스토리보드 패키지 (--spec 또는 --input/--text 조합)
python3 scripts/mockup_pack.py storyboard_1920 \
    --input desktop=shot-desktop.png --input desktop_full=shot-full.png \
    --input mobile=shot-mobile.png --out /tmp/mockups/storyboard

# 샘플 입력으로 스모크(--sample이 임시 PNG를 만들어 쓴다)
python3 scripts/mockup_pack.py storyboard_1920 --sample --out /tmp/mockups/smoke
```

종료 코드: 0 = 게이트 통과, 1 = 실패(게이트·CLI·입력 누락).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from graphs.adapters import mockups  # noqa: E402


#: `--sample`이 만드는 입력 조합. 실제 캡처 없이 템플릿 경로를 검증한다.
SAMPLE_INPUTS: Dict[str, Dict[str, tuple]] = {
    "web_thumb_1200x900": {
        "desktop": ((1200, 900), (246, 248, 250), (38, 66, 104)),
        "mobile": ((390, 844), (250, 247, 242), (176, 84, 36)),
    },
    "mobile_board": {
        "shot1": ((390, 844), (250, 247, 242), (176, 84, 36)),
        "shot2": ((390, 844), (38, 66, 104), (240, 240, 240)),
        "shot3": ((390, 844), (246, 239, 230), (120, 60, 30)),
    },
    "package_board": {
        "flat": ((1200, 800), (240, 235, 228), (40, 40, 40)),
        "detail1": ((800, 600), (176, 84, 36), (250, 250, 250)),
        "detail2": ((800, 600), (38, 66, 104), (250, 250, 250)),
    },
    "loud_cover_1200x1200": {
        "desktop": ((1440, 900), (246, 248, 250), (38, 66, 104)),
        "mobile": ((390, 844), (250, 247, 242), (176, 84, 36)),
    },
    "studio_banner_1920x240": {
        "mood": ((1920, 480), (24, 20, 16), (212, 163, 89)),
    },
    "storyboard_1920": {
        "desktop": ((1440, 900), (246, 248, 250), (38, 66, 104)),
        "mobile": ((390, 844), (250, 247, 242), (176, 84, 36)),
        "desktop_full": ((1440, 2400), (246, 248, 250), (38, 66, 104)),
        "mood": ((1200, 800), (32, 36, 44), (212, 163, 89)),
    },
}


def make_sample_inputs(template_id: str, directory: Path) -> Dict[str, str]:
    """템플릿에 맞는 최소 샘플 PNG를 만든다(테스트·스모크 전용)."""
    from PIL import Image, ImageDraw

    spec = SAMPLE_INPUTS.get(template_id)
    if not spec:
        raise SystemExit(
            f"--sample을 지원하지 않는 템플릿이다: {template_id} "
            f"(가능: {', '.join(sorted(SAMPLE_INPUTS))})"
        )
    directory.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, str] = {}
    for name, ((width, height), background, foreground) in spec.items():
        image = Image.new("RGB", (width, height), background)
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, width, max(2, height // 14)], fill=foreground)
        for row in range(4):
            top = int(height * (0.16 + row * 0.18))
            draw.rectangle(
                [int(width * 0.05), top, int(width * 0.95), top + int(height * 0.11)],
                fill=foreground,
            )
        path = directory / f"sample-{name}.png"
        image.save(path, "PNG")
        paths[name] = str(path)
    return paths


def _pairs(values: Optional[List[str]], flag: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for value in values or []:
        if "=" not in value:
            raise SystemExit(f"{flag}는 name=value 형식이어야 한다: {value!r}")
        key, _, item = value.partition("=")
        result[key.strip()] = item
    return result


def _texts(values: Optional[List[str]]) -> Dict[str, object]:
    """`--text` 값. `[...]`·`{...}`로 시작하면 JSON으로 읽는다(캡션 배열 등)."""
    texts: Dict[str, object] = {}
    for key, item in _pairs(values, "--text").items():
        stripped = item.strip()
        if stripped[:1] in ("[", "{"):
            try:
                texts[key] = json.loads(stripped)
                continue
            except json.JSONDecodeError:
                pass
        texts[key] = item
    return texts


def _render_html_job(job_path: Path) -> int:
    """Headless Playwright로 HTML 보드들을 렌더하고 DOM 높이·안전 구역을 실측한다."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        print(
            f"playwright 패키지가 설치되어 있지 않다: {exc}",
            file=sys.stderr,
        )
        return 1

    job = json.loads(job_path.read_text(encoding="utf-8"))
    boards = job.get("boards") or []
    results: List[Dict[str, Any]] = []

    measure_js = """(safeSelectors) => {
      const sw = document.documentElement.scrollWidth;
      const sh = document.documentElement.scrollHeight;
      const board = document.querySelector('.board');
      let lastBottom = 0;
      if (board) {
        for (const child of board.children) {
          const r = child.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) {
            lastBottom = Math.max(lastBottom, r.bottom);
          }
        }
      }
      const safeEls = [...document.querySelectorAll('[data-safe-content]')];
      const minContentLeft = safeEls.length
        ? Math.min(...safeEls.map((el) => el.getBoundingClientRect().left))
        : null;
      return {
        scroll_width: sw,
        scroll_height: sh,
        last_child_bottom: Math.round(lastBottom * 10) / 10,
        min_content_left: minContentLeft !== null ? Math.round(minContentLeft * 10) / 10 : null,
      };
    }"""

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
        )
        try:
            for item in boards:
                width = int(item["width"])
                height = int(item["height"])
                auto_height = bool(item.get("auto_height", False))
                min_h = int(item.get("min_height", height))
                max_h = int(item.get("max_height", height))
                pad_bottom = int(item.get("padding_bottom", 76))

                ctx = browser.new_context(
                    viewport={"width": width, "height": height},
                    device_scale_factor=1,
                )
                try:
                    page = ctx.new_page()
                    page.goto(Path(item["html"]).resolve().as_uri(), wait_until="load")
                    page.evaluate("() => document.fonts.ready")
                    page.wait_for_timeout(150)

                    metrics = page.evaluate(measure_js)
                    final_height = height
                    if auto_height:
                        needed = max(
                            int(metrics["scroll_height"]),
                            math.ceil(float(metrics["last_child_bottom"]) + pad_bottom),
                            min_h,
                        )
                        final_height = needed + (needed % 2)
                        if final_height > max_h:
                            raise RuntimeError(
                                f"board '{item['id']}' height {final_height}px exceeds max_height {max_h}px"
                            )
                        if final_height != height:
                            page.set_viewport_size({"width": width, "height": final_height})
                        page.evaluate(
                            "(h) => { const b = document.querySelector('.board'); "
                            "if (b) b.style.minHeight = h + 'px'; }",
                            final_height,
                        )
                        page.wait_for_timeout(80)
                        metrics = page.evaluate(measure_js)

                    if item.get("filename"):
                        out_png = Path(item["out_dir"]) / f"{item['filename']}.png"
                    elif item.get("filename_prefix"):
                        out_png = (
                            Path(item["out_dir"])
                            / f"{item['filename_prefix']}{final_height}.png"
                        )
                    else:
                        out_png = Path(item["png"])

                    page.screenshot(path=str(out_png), full_page=False)
                finally:
                    ctx.close()

                clipped = (
                    int(metrics["scroll_width"]) > width
                    or int(metrics["scroll_height"]) > final_height
                    or (
                        auto_height
                        and float(metrics["last_child_bottom"]) > final_height + 1.0
                    )
                )
                dom_metrics: Dict[str, Any] = {
                    "viewport_width": width,
                    "viewport_height": final_height,
                    "scroll_width": int(metrics["scroll_width"]),
                    "scroll_height": int(metrics["scroll_height"]),
                    "last_child_bottom": metrics["last_child_bottom"],
                    "clipped": bool(clipped),
                    "no_dom_overflow": not clipped
                    and int(metrics["scroll_width"]) <= width
                    and int(metrics["scroll_height"]) <= final_height,
                }
                if metrics.get("min_content_left") is not None:
                    dom_metrics["min_content_left"] = metrics["min_content_left"]
                results.append(
                    {
                        "id": item["id"],
                        "png": str(out_png.resolve()),
                        "width": width,
                        "height": final_height,
                        "dom_metrics": dom_metrics,
                    }
                )
        finally:
            browser.close()

    Path(job["result_path"]).write_text(
        json.dumps({"boards": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Craft CLI · Headless HTML 목업 패키징 (GRAPH-152 / Batch 1)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("template", nargs="?", help="템플릿 id")
    parser.add_argument("--list", action="store_true", help="사용 가능한 템플릿 목록")
    parser.add_argument("--describe", metavar="ID", help="템플릿 구조를 JSON으로 출력")
    parser.add_argument("--spec", metavar="JSON", help="inputs/texts를 담은 JSON 파일")
    parser.add_argument(
        "--input", action="append", metavar="NAME=PATH", help="입력 이미지 (반복)"
    )
    parser.add_argument(
        "--text", action="append", metavar="NAME=VALUE", help="본문 값 (반복)"
    )
    parser.add_argument("--out", metavar="DIR", help="출력 디렉터리")
    parser.add_argument(
        "--sample", action="store_true", help="샘플 입력을 만들어 스모크"
    )
    parser.add_argument(
        "--json", action="store_true", help="결과를 JSON 한 덩어리로 출력"
    )
    parser.add_argument(
        "--render-html",
        metavar="JOB_JSON",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)

    if args.render_html:
        return _render_html_job(Path(args.render_html))

    if args.list:
        for name in mockups.list_templates():
            template = mockups.load_template(name)
            height_lbl = "auto" if template.is_dynamic_height else str(template.height)
            print(
                f"{name:24s} {template.width:5d}x{height_lbl:<5s} {template.title}"
            )
        return 0

    if args.describe:
        template = mockups.load_template(args.describe)
        print(
            json.dumps(
                {
                    "id": template.id,
                    "title": template.title,
                    "description": template.description,
                    "engine": template.engine,
                    "canvas": template.canvas,
                    "layout": template.layout,
                    "boards": list(template.boards),
                    "gate": template.gate,
                    "extras": template.extras,
                    "source": str(template.source),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not args.template:
        parser.error("템플릿 id가 필요하다 (--list로 확인)")

    if not args.out:
        parser.error("--out DIR이 필요하다")

    spec_data: Dict[str, Any] = {}
    if args.spec:
        spec_data = json.loads(Path(args.spec).read_text(encoding="utf-8"))

    inputs: Dict[str, str] = dict(spec_data.get("inputs") or {})
    inputs.update(_pairs(args.input, "--input"))

    temp_dir: Optional[tempfile.TemporaryDirectory] = None
    if args.sample:
        temp_dir = tempfile.TemporaryDirectory(prefix="mockup-sample-")
        inputs = make_sample_inputs(args.template, Path(temp_dir.name))

    texts: Dict[str, Any] = dict(spec_data.get("texts") or {})
    texts.update(_texts(args.text))

    try:
        result = mockups.package(
            args.template,
            inputs=inputs,
            texts=texts,
            out_dir=Path(args.out),
        )
    except mockups.MockupGateError as exc:
        print(f"게이트 실패: {exc}", file=sys.stderr)
        if args.json and exc.result:
            print(json.dumps(exc.result, ensure_ascii=False, indent=2))
        return 1
    except mockups.MockupError as exc:
        print(f"실패: {exc}", file=sys.stderr)
        return 1
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result.get("boards"):
            print(f"{args.template}: {len(result['boards'])}개 보드 게이트 통과")
        else:
            print(
                f"{args.template}: {result['canvas'][0]}×{result['canvas'][1]} 게이트 통과"
            )
        for name, path in result["paths"].items():
            print(f"  {name:18s} {path}")
        print(f"  manifest           {result['manifest']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
