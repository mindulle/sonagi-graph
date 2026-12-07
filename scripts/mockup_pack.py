#!/usr/bin/env python3
"""Craft CLI 헤드리스 목업 패키징 러너 (GRAPH-152).

템플릿 3종(`web_thumb_1200x900`·`mobile_board`·`package_board`)을
`designcraft-cli` + `photocraft-cli`로 렌더하고 픽셀 게이트로 검증한다.
GUI·GPU·ComfyUI를 쓰지 않는다.

```bash
# 템플릿 목록
python3 scripts/mockup_pack.py --list

# 실제 캡처로 패키징
python3 scripts/mockup_pack.py web_thumb_1200x900 \
    --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
    --text title="Operations dashboard" --out /tmp/mockups/web

# 샘플 입력으로 스모크(--sample이 임시 PNG를 만들어 쓴다)
python3 scripts/mockup_pack.py mobile_board --sample --out /tmp/mockups/smoke
```

종료 코드: 0 = 게이트 통과, 1 = 실패(게이트·CLI·입력 누락).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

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


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Craft CLI 헤드리스 목업 패키징 (GRAPH-152)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("template", nargs="?", help="템플릿 id")
    parser.add_argument("--list", action="store_true", help="사용 가능한 템플릿 목록")
    parser.add_argument("--describe", metavar="ID", help="템플릿 구조를 JSON으로 출력")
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
    args = parser.parse_args(argv)

    if args.list:
        for name in mockups.list_templates():
            template = mockups.load_template(name)
            print(
                f"{name:22s} {template.width:5d}x{template.height:<5d} {template.title}"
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
                    "canvas": template.canvas,
                    "layout": template.layout,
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

    inputs = _pairs(args.input, "--input")
    temp_dir: Optional[tempfile.TemporaryDirectory] = None
    if args.sample:
        temp_dir = tempfile.TemporaryDirectory(prefix="mockup-sample-")
        inputs = make_sample_inputs(args.template, Path(temp_dir.name))

    texts = _texts(args.text)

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
        print(
            f"{args.template}: {result['canvas'][0]}×{result['canvas'][1]} 게이트 통과"
        )
        for name, path in result["paths"].items():
            print(f"  {name:12s} {path}")
        print(f"  manifest     {result['manifest']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
