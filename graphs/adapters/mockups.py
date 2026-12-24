"""mockups — Craft CLI 헤드리스 목업 패키징 (GRAPH-152).

`designcraft-cli`(레이아웃) + `photocraft-cli`(래스터 후처리) + 선택적
`vectorcraft-cli`(벡터 변환)·`image_postprocess.py`만으로 **GUI·GPU·ComfyUI 없이**
재현 가능한 목업 보드를 만든다. 템플릿 3종은 `graphs/config/mockups/*.json`에 있고,
코드는 그 JSON을 DesignCraft 스크립트로 옮긴 뒤 렌더·검증·포장한다.

| 템플릿 | 크기 | 용도 |
| --- | --- | --- |
| `web_thumb_1200x900` | 1200×900 | 데스크톱 대표 썸네일(+모바일 뷰포트) |
| `mobile_board` | 1600×1000 | 모바일 2~3컷 보드 |
| `package_board` | 1600×1200 | 라벨 전개도 + 디테일 + 치수·도련 배지 |

## 실측으로 확인한 CLI 문법 (2026-12-07, 호스트 설치본)

- `vectorcraft-cli`: `run --in X --cmd ID --params '{...}'` — `--cmd ID={...}`는 없다.
- `designcraft-cli`: `run --cmd 'ID={...}'` — `--params`가 없다. `script` 파일은
  `ID {json}` 또는 `ID={json}` 한 줄씩이고, `$N.path`(0-based 단계 인덱스)로
  앞 단계 결과를 참조한다.
- `designcraft-cli` 색은 반드시 `swatch.create`로 만든 **이름**을 쓴다. fill/stroke에
  원시 hex를 넣는 파라미터는 없다.
- 텍스트 스타일은 `style.paragraph.create` → 프레임 생성 → `selection.set
  {content:true}` → `style.paragraph.apply` 순서여야 먹는다.
- `designcraft-cli`의 PNG export는 기본 2배 스케일이다. 정확한 목표 크기는
  `run --in doc --scale 1 --export out.png`로 뽑는다.
- `photocraft-cli`는 리샘플 기본값이 bicubic이라 **lanczos를 명시**한다. 색 관련
  명령(`image.mode.*` 등)은 stdout에 `null`을 흘리므로 파일 검증은 픽셀로 한다.

## 검증 게이트

`verify_png`가 정확한 크기·비-blank(분산·색 수·내용 비율)·테두리 여백·0바이트를
확인한다. 게이트를 통과하지 못하면 `MockupGateError`로 멈춘다(조용히 넘기지 않음).

사용::

    from graphs.adapters import mockups

    result = mockups.package(
        "web_thumb_1200x900",
        inputs={"desktop": "shot-desktop.png", "mobile": "shot-mobile.png"},
        texts={"title": "Operations dashboard", "subtitle": "B2B SaaS"},
        out_dir="/tmp/mockups",
    )
    result["files"]["png"]
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import math
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from graphs.core import exec as core_exec

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "config" / "mockups"
RENDER_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "mockup_pack.py"

DEFAULT_DESIGNCRAFT = "designcraft-cli"
DEFAULT_PHOTOCRAFT = "photocraft-cli"

#: 텍스트가 프레임을 넘칠 때 줄일 비율과 반복 상한. 4회면 0.85^4 ≈ 0.52까지 줄어든다.
FIT_STEP = 0.85
FIT_ATTEMPTS = 4

ENGINES = ("designcraft", "html", "html_bundle")
BLEED_MODES = ("framed", "full_bleed")

#: 게이트 기본값. 템플릿 JSON의 `gate`가 이 값을 덮어쓴다.
DEFAULT_GATE: Dict[str, Any] = {
    "bleed_mode": "framed",
    "min_bytes": 4000,
    "min_stddev": 8.0,
    "min_colors": 16,
    "min_content": 0.05,
    "max_content": 0.95,
    "border_bg_ratio": 0.9,
    "corner_tolerance": 6,
    "min_edge_stddev": 0.5,
}

OP_KINDS = ("frame", "image", "text", "row")


class MockupError(RuntimeError):
    """목업 생성 자체가 실패했을 때(CLI 없음·산출물 없음·스크립트 오류)."""


class MockupGateError(MockupError):
    """게이트를 통과하지 못했을 때. `result`에 검사 상세가 남는다."""

    def __init__(self, message: str, result: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.result = result or {}


# ------------------------------------------------------------------ 템플릿


@dataclass(frozen=True)
class Template:
    """`graphs/config/mockups/*.json` 하나. 렌더에 필요한 값만 담는다."""

    id: str
    title: str
    description: str
    canvas: Dict[str, Any]
    swatches: Dict[str, str]
    text_styles: Dict[str, Dict[str, Any]]
    defaults: Dict[str, Any]
    layout: List[Dict[str, Any]]
    extras: List[Dict[str, Any]]
    gate: Dict[str, Any]
    source: Path
    engine: str = "designcraft"
    html_template: str = ""
    required_inputs: Tuple[str, ...] = ()
    optional_inputs: Tuple[str, ...] = ()
    safe_left_px: Optional[int] = None
    boards: Tuple[Dict[str, Any], ...] = ()
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def width(self) -> int:
        return int(self.canvas["width"])

    @property
    def is_dynamic_height(self) -> bool:
        return str(self.canvas.get("height", "")).strip().lower() == "auto"

    @property
    def min_height(self) -> int:
        if not self.is_dynamic_height:
            return int(self.canvas["height"])
        return int(self.canvas.get("min_height", 600))

    @property
    def max_height(self) -> int:
        if not self.is_dynamic_height:
            return int(self.canvas["height"])
        return int(self.canvas.get("max_height", 24000))

    @property
    def padding_bottom(self) -> int:
        return int(self.canvas.get("padding_bottom", 76))

    @property
    def height(self) -> int:
        if self.is_dynamic_height:
            return self.min_height
        return int(self.canvas["height"])


def template_root(root: Optional[Path] = None) -> Path:
    return Path(root) if root is not None else TEMPLATES_DIR


def list_templates(root: Optional[Path] = None) -> List[str]:
    """사용 가능한 템플릿 id 목록(정렬)."""
    return sorted(path.stem for path in template_root(root).glob("*.json"))


def load_template(name: str, root: Optional[Path] = None) -> Template:
    """템플릿을 읽고 구조를 검증한다. 계약이 깨지면 `MockupError`."""
    path = template_root(root) / f"{name}.json"
    if not path.is_file():
        raise MockupError(
            f"목업 템플릿이 없다: {path} (있는 것: {', '.join(list_templates(root))})"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MockupError(f"템플릿 JSON이 깨졌다: {path}: {exc}") from exc

    required = ("id", "canvas", "swatches", "text_styles", "layout", "gate")
    missing = [key for key in required if key not in data]
    if missing:
        raise MockupError(f"템플릿 {path.name}에 필수 키가 없다: {', '.join(missing)}")
    if data["id"] != path.stem:
        raise MockupError(
            f"템플릿 id({data['id']})와 파일 이름({path.stem})이 다르다 — 참조가 어긋난다"
        )

    engine = str(data.get("engine", "designcraft"))
    if engine not in ENGINES:
        raise MockupError(
            f"템플릿 {data['id']}: engine={engine!r}를 모른다 (가능: {', '.join(ENGINES)})"
        )

    canvas = data["canvas"]
    if not isinstance(canvas.get("width"), int) or canvas["width"] <= 0:
        raise MockupError(f"템플릿 {data['id']}: canvas.width는 양의 정수여야 한다")
    if canvas["width"] % 2:
        raise MockupError(
            f"템플릿 {data['id']}: canvas.width가 홀수다 — scale 1 export가 1px 어긋난다"
        )

    raw_height = canvas.get("height")
    is_auto_height = isinstance(raw_height, str) and raw_height.strip().lower() == "auto"
    if is_auto_height:
        if engine == "designcraft":
            raise MockupError(
                f"템플릿 {data['id']}: designcraft 엔진은 canvas.height='auto'를 지원하지 않는다"
            )
        min_h = canvas.get("min_height", 600)
        max_h = canvas.get("max_height", 24000)
        if not isinstance(min_h, int) or min_h <= 0 or min_h % 2:
            raise MockupError(
                f"템플릿 {data['id']}: canvas.min_height는 양의 짝수여야 한다"
            )
        if not isinstance(max_h, int) or max_h < min_h or max_h % 2:
            raise MockupError(
                f"템플릿 {data['id']}: canvas.max_height는 min_height 이상의 짝수여야 한다"
            )
    else:
        if not isinstance(raw_height, int) or raw_height <= 0:
            raise MockupError(
                f"템플릿 {data['id']}: canvas.height는 양의 정수여야 한다"
            )
        if raw_height % 2:
            raise MockupError(
                f"템플릿 {data['id']}: canvas.height가 홀수다 — scale 1 export가 1px 어긋난다"
            )

    for style_name, style in data["text_styles"].items():
        for field_name in ("family", "size", "fill"):
            if field_name not in style:
                raise MockupError(
                    f"템플릿 {data['id']}: text_styles.{style_name}에 {field_name}가 없다"
                )
        if style["fill"] not in data["swatches"]:
            raise MockupError(
                f"템플릿 {data['id']}: text_styles.{style_name}.fill="
                f"{style['fill']} 스와치가 정의되지 않았다"
            )

    if engine == "designcraft":
        for index, op in enumerate(data["layout"]):
            kind = op.get("op")
            if kind not in OP_KINDS:
                raise MockupError(
                    f"템플릿 {data['id']}: layout[{index}]의 op={kind!r}를 모른다 "
                    f"(가능: {', '.join(OP_KINDS)})"
                )
            if kind in ("frame", "image", "text") and not _valid_rect(op.get("rect")):
                raise MockupError(
                    f"템플릿 {data['id']}: layout[{index}] rect는 [x0,y0,x1,y1]이어야 한다"
                )
            if kind == "text":
                style_name = op.get("style")
                if style_name not in data["text_styles"]:
                    raise MockupError(
                        f"템플릿 {data['id']}: layout[{index}].style={style_name!r}가 없다"
                    )
            if kind in ("frame", "text") and op.get("fill"):
                if op["fill"] not in data["swatches"]:
                    raise MockupError(
                        f"템플릿 {data['id']}: layout[{index}].fill={op['fill']!r}가 없다"
                    )
            if kind == "image" and not op.get("input"):
                raise MockupError(
                    f"템플릿 {data['id']}: layout[{index}] image에 input 이름이 없다"
                )
            # stroke·shadow·row caption의 참조도 로드 시점에 검증한다(렌더 때 KeyError 방지).
            stroke = op.get("stroke")
            if stroke is not None:
                swatch = stroke.get("swatch") if isinstance(stroke, dict) else None
                if not swatch or swatch not in data["swatches"]:
                    raise MockupError(
                        f"템플릿 {data['id']}: layout[{index}] stroke.swatch={swatch!r}가 없다"
                    )
            if kind == "row":
                if len(op.get("inputs") or []) < 2:
                    raise MockupError(
                        f"템플릿 {data['id']}: layout[{index}] row.inputs는 2개 이상이어야 한다"
                    )
                caption = op.get("caption")
                if caption is not None:
                    caption_style = (
                        caption.get("style") if isinstance(caption, dict) else None
                    )
                    if caption_style not in data["text_styles"]:
                        raise MockupError(
                            f"템플릿 {data['id']}: layout[{index}] caption.style="
                            f"{caption_style!r}가 없다"
                        )
    else:
        if not data.get("html_template"):
            raise MockupError(
                f"템플릿 {data['id']}: engine={engine}에는 html_template이 필요하다"
            )
        if engine == "html_bundle":
            boards = data.get("boards")
            if not isinstance(boards, list) or not boards:
                raise MockupError(
                    f"템플릿 {data['id']}: html_bundle에는 boards 목록이 필요하다"
                )
            for idx, board in enumerate(boards):
                if not isinstance(board, dict) or not board.get("id"):
                    raise MockupError(
                        f"템플릿 {data['id']}: boards[{idx}]에 id가 없다"
                    )
                bw = board.get("width")
                if not isinstance(bw, int) or bw <= 0 or bw % 2:
                    raise MockupError(
                        f"템플릿 {data['id']}: boards[{idx}].width는 양의 짝수여야 한다"
                    )
                bh = board.get("height")
                if not (
                    (isinstance(bh, str) and bh.strip().lower() == "auto")
                    or (isinstance(bh, int) and bh > 0 and bh % 2 == 0)
                ):
                    raise MockupError(
                        f"템플릿 {data['id']}: boards[{idx}].height는 양의 짝수 또는 'auto'여야 한다"
                    )

    raw_gate = dict(data.get("gate") or {})
    bleed_mode = str(raw_gate.get("bleed_mode", "framed"))
    if bleed_mode not in BLEED_MODES:
        raise MockupError(
            f"템플릿 {data['id']}: gate.bleed_mode={bleed_mode!r}를 모른다 "
            f"(가능: {', '.join(BLEED_MODES)})"
        )
    gate = {**DEFAULT_GATE, **raw_gate}
    if bleed_mode == "full_bleed" and "max_content" not in raw_gate:
        gate["max_content"] = 0.995
    gate["width"] = int(data["canvas"]["width"])
    gate["height"] = "auto" if is_auto_height else int(data["canvas"]["height"])
    if data.get("safe_left_px") is not None and "safe_left_px" not in gate:
        gate["safe_left_px"] = int(data["safe_left_px"])

    return Template(
        id=data["id"],
        title=str(data.get("title", data["id"])),
        description=str(data.get("description", "")),
        canvas=dict(canvas),
        swatches=dict(data["swatches"]),
        text_styles=dict(data["text_styles"]),
        defaults=dict(data.get("defaults") or {}),
        layout=list(data["layout"]),
        extras=list(data.get("extras") or []),
        gate=gate,
        source=path,
        engine=engine,
        html_template=str(data.get("html_template", "")),
        required_inputs=tuple(str(x) for x in (data.get("required_inputs") or ())),
        optional_inputs=tuple(str(x) for x in (data.get("optional_inputs") or ())),
        safe_left_px=(
            int(data["safe_left_px"]) if data.get("safe_left_px") is not None else None
        ),
        boards=tuple(dict(b) for b in (data.get("boards") or ())),
        raw=dict(data),
    )


def _valid_rect(rect: Any) -> bool:
    return (
        isinstance(rect, (list, tuple))
        and len(rect) == 4
        and all(isinstance(value, (int, float)) for value in rect)
        and rect[2] > rect[0]
        and rect[3] > rect[1]
    )


# ------------------------------------------------------------ 스크립트 조립


class _Script:
    """DesignCraft 스크립트 한 벌. `$N` 참조 때문에 단계 인덱스를 직접 센다."""

    def __init__(self) -> None:
        self.lines: List[str] = []
        #: 단계 인덱스 → 요소 이름(텍스트 오버셋을 이름으로 되돌리기 위해)
        self.labels: Dict[int, str] = {}

    def add(
        self, command: str, params: Mapping[str, Any], label: Optional[str] = None
    ) -> int:
        index = len(self.lines)
        self.lines.append(
            f"{command} {json.dumps(params, ensure_ascii=False, sort_keys=False)}"
        )
        if label:
            self.labels[index] = label
        return index

    def ref(self, index: int) -> str:
        return f"${index}.id"

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def _resolve_text(
    value: Any, texts: Mapping[str, Any], defaults: Mapping[str, Any]
) -> str:
    """`$key` → texts[key] → defaults[key] → 문자열. 리스트는 줄바꿈으로 잇는다."""
    if isinstance(value, str) and value.startswith("$"):
        key = value[1:]
        if key in texts and texts[key] is not None:
            return _as_text(texts[key])
        if key in defaults:
            return _as_text(defaults[key])
        raise MockupError(f"본문 값 '{key}'가 없다 — texts에 넘겨라")
    return _as_text(value)


def _as_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "\n".join(str(item) for item in value)
    return str(value)


def build_script(
    template: Template,
    *,
    texts: Optional[Mapping[str, Any]] = None,
    inputs: Optional[Mapping[str, str]] = None,
    sizes: Optional[Mapping[str, int]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """템플릿 → DesignCraft 스크립트. 마지막 단계는 항상 `document.inspect`."""
    texts = dict(texts or {})
    inputs = dict(inputs or {})
    sizes = dict(sizes or {})
    script = _Script()

    script.add(
        "file.new",
        {
            "width": template.width,
            "height": template.height,
            "pages": 1,
            "facingPages": False,
            "margins": 0,
            "bleed": 0,
            "title": template.id,
        },
    )
    for name, color in template.swatches.items():
        script.add("swatch.create", {"name": name, "color": color})

    placed_inputs: List[str] = []
    text_elements: List[Dict[str, Any]] = []

    def frame(
        rect: Sequence[float],
        *,
        fill: Optional[str] = None,
        content: Optional[str] = None,
        text: Optional[str] = None,
        stroke: Optional[Mapping[str, Any]] = None,
        shadow: Optional[Mapping[str, Any]] = None,
        radius: Optional[float] = None,
        label: Optional[str] = None,
    ) -> int:
        params: Dict[str, Any] = {"rect": list(rect)}
        if content:
            params["content"] = content
        if text is not None:
            params["text"] = text
        index = script.add("frame.create", params, label=label)
        ref = script.ref(index)
        if fill:
            script.add("object.fill", {"swatch": fill, "ids": [ref]})
        if radius:
            script.add(
                "object.cornerOptions",
                {"shape": "rounded", "size": radius, "ids": [ref]},
            )
        if shadow:
            script.add(
                "object.dropShadow",
                {
                    "on": True,
                    "distance": shadow.get("distance", 10),
                    "angle": shadow.get("angle", 90),
                    "opacity": shadow.get("opacity", 0.2),
                    "size": shadow.get("size", 18),
                    "spread": shadow.get("spread", 0),
                    "ids": [ref],
                },
            )
        if stroke:
            script.add(
                "object.stroke",
                {
                    "swatch": stroke["swatch"],
                    "weight": stroke.get("weight", 2),
                    "ids": [ref],
                },
            )
        return index

    def place(
        image_input: str, rect: Sequence[float], op: Mapping[str, Any], label: str
    ) -> None:
        path = inputs.get(image_input)
        if not path:
            raise MockupError(
                f"'{image_input}' 입력 이미지가 없다 — inputs에 경로를 넘겨라"
            )
        if not Path(path).is_file():
            raise MockupError(f"'{image_input}' 입력 이미지가 없다: {path}")
        index = frame(
            rect,
            content="graphic",
            stroke=op.get("stroke"),
            shadow=op.get("shadow"),
            label=label,
        )
        script.add(
            "file.place",
            {"path": str(Path(path).resolve()), "frame": script.ref(index)},
        )
        script.add(
            "object.fit",
            {"mode": op.get("fit", "fitProportionally"), "ids": [script.ref(index)]},
        )
        placed_inputs.append(image_input)

    def text(op: Mapping[str, Any]) -> None:
        name = str(op.get("name") or f"text{len(text_elements)}")
        style = dict(template.text_styles[op["style"]])
        size = int(sizes.get(name, style["size"]))
        # 오퍼레이션이 fill/background를 지정하면 스타일 기본색을 덮어쓴다.
        # (package_board의 배지처럼 어두운 바탕 위 밝은 글자에 필요하다)
        fill = op.get("fill") or style["fill"]
        chars: Dict[str, Any] = {
            "fontFamily": style["family"],
            "size": size,
            "fill": fill,
        }
        if style.get("style"):
            chars["fontStyle"] = style["style"]
        align = op.get("align") or style.get("align")
        para: Dict[str, Any] = {}
        if align:
            para["align"] = align
        style_index = script.add(
            "style.paragraph.create",
            {"name": name, "para": para, "chars": chars},
            label=f"style:{name}",
        )

        background = op.get("background")
        if background:
            frame(op["rect"], fill=background, label=f"{name}:background")

        content = _resolve_text(op.get("text", ""), texts, template.defaults)
        frame_index = frame(
            op["rect"], content="text", text=content, label=f"text:{name}"
        )
        script.add("selection.set", {"ids": [script.ref(frame_index)], "content": True})
        script.add(
            "style.paragraph.apply",
            {"name": name, "clearOverrides": True},
        )
        options: Dict[str, Any] = {}
        if op.get("vertical_justify"):
            options["verticalJustification"] = op["vertical_justify"]
        if op.get("inset") is not None:
            options["inset"] = op["inset"]
        if options:
            options["ids"] = [script.ref(frame_index)]
            script.add("object.textFrameOptions", options)
        text_elements.append(
            {
                "name": name,
                "style": op["style"],
                "frame_step": frame_index,
                "style_step": style_index,
                "base_size": int(style["size"]),
                "fit": op.get("fit") or {},
            }
        )

    def row(op: Mapping[str, Any]) -> None:
        names = [name for name in op.get("inputs", []) if name in inputs]
        if len(names) < 2:
            raise MockupError(
                f"row '{op.get('name')}'에는 입력 이미지가 2장 이상 필요하다 "
                f"(받은 것: {', '.join(names) or '없음'})"
            )
        width_ratio, height_ratio = op.get("aspect", [390, 844])
        height = float(op.get("height", 600))
        width = height * float(width_ratio) / float(height_ratio)
        gap = float(op.get("gap", 60))
        caption_height = (
            float(op.get("caption", {}).get("height", 0)) if op.get("caption") else 0
        )
        total = width * len(names) + gap * (len(names) - 1)
        x = (template.width - total) / 2
        top = float(op.get("top", 200))
        caption_style = (op.get("caption") or {}).get("style")
        captions = texts.get("captions") or template.defaults.get("captions") or []
        for position, name in enumerate(names):
            rect = [x, top, x + width, top + height]
            path = inputs[name]
            if not Path(path).is_file():
                raise MockupError(f"row '{op.get('name')}': 입력 이미지가 없다: {path}")
            index = frame(
                rect,
                content="graphic",
                stroke=op.get("stroke"),
                shadow=op.get("shadow"),
                label=f"row:{name}",
            )
            script.add(
                "file.place",
                {"path": str(Path(path).resolve()), "frame": script.ref(index)},
            )
            script.add(
                "object.fit", {"mode": "fillProportionally", "ids": [script.ref(index)]}
            )
            placed_inputs.append(name)
            if caption_style and caption_height:
                caption_text = (
                    _as_text(captions[position])
                    if isinstance(captions, (list, tuple)) and position < len(captions)
                    else ""
                )
                if caption_text:
                    text(
                        {
                            "name": f"{op.get('name')}:caption{position}",
                            "rect": [
                                rect[0],
                                rect[3]
                                + float((op.get("caption") or {}).get("gap", 14)),
                                rect[2],
                                rect[3]
                                + float((op.get("caption") or {}).get("gap", 14))
                                + caption_height,
                            ],
                            "style": caption_style,
                            "text": caption_text,
                            "align": "center",
                        }
                    )
            x += width + gap

    for op in template.layout:
        kind = op["op"]
        if kind == "frame":
            frame(
                op["rect"],
                fill=op.get("fill"),
                radius=op.get("radius"),
                label=op.get("name"),
            )
        elif kind == "image":
            if op.get("optional") and op["input"] not in inputs:
                continue
            place(
                str(op["input"]), op["rect"], op, f"image:{op.get('name', op['input'])}"
            )
        elif kind == "text":
            text(op)
        elif kind == "row":
            row(op)

    script.add("document.inspect", {})
    return script.text(), {
        "steps": len(script.lines),
        "labels": script.labels,
        "text_elements": text_elements,
        "inputs": placed_inputs,
    }


# ---------------------------------------------------------------- 렌더 실행


def _runner_default(argv: Sequence[Any], *, timeout: float = 180, **kwargs: Any) -> Any:
    return core_exec.run(argv, timeout=timeout, **kwargs)


def _parse_script_output(stdout: str, expected_steps: Optional[int] = None) -> Dict[str, Any]:
    """`script`는 JSON 한 덩어리를 출력한다. 경고가 섞이면 마지막 JSON을 쓴다."""
    text = stdout.strip()
    if not text:
        raise MockupError("designcraft-cli script가 아무 것도 출력하지 않았다")
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise MockupError(f"designcraft-cli script 출력을 해석할 수 없다: {text[:300]}")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise MockupError(
            f"designcraft-cli script 출력이 JSON이 아니다: {text[:300]}"
        ) from exc
    if payload.get("error"):
        raise MockupError(
            f"designcraft-cli script 실패(단계 {payload.get('failedIndex')} "
            f"{payload.get('failedCommand')}): {payload['error']}"
        )
    completed = payload.get("completed")
    if isinstance(completed, int):
        want = expected_steps if expected_steps is not None else len(
            payload.get("results") or []
        )
        if completed < want:
            raise MockupError(
                f"designcraft-cli script가 {completed}/{want} 단계만 끝냈다 — "
                "부분 산출물을 쓰지 않는다"
            )
    return payload


def _call_cli(runner: Callable[..., Any], argv: Sequence[Any], what: str, **kwargs: Any) -> Any:
    """CLI 호출을 감싸 `CommandError`·`FileNotFoundError`를 `MockupError`로 바꾼다."""
    try:
        return runner(argv, **kwargs)
    except MockupError:
        raise
    except FileNotFoundError as exc:
        raise MockupError(
            f"{what} 실행 실패 — CLI가 설치돼 있지 않다({argv[0]}): {exc}"
        ) from exc
    except Exception as exc:  # noqa: BLE001 - CLI 실패를 도메인 에러로 정규화한다
        raise MockupError(f"{what} 실행 실패: {str(exc).strip()[:400]}") from exc


def _inspect_index(meta: Mapping[str, Any]) -> int:
    return int(meta["steps"]) - 1


def _overset_elements(payload: Mapping[str, Any], meta: Mapping[str, Any]) -> List[str]:
    """오버셋(넘친) 텍스트 요소 이름. 프레임 id → 이름 매핑은 inspect 결과로 만든다.

    `document.inspect` 결과가 없거나 모양이 다르면 **빈 목록으로 넘기지 않고**
    멈춘다 — 넘친 텍스트를 조용히 납품하지 않기 위해서다.
    """
    results = payload.get("results") or []
    index = _inspect_index(meta)
    inspect = results[index] if len(results) > index else None
    if not isinstance(inspect, dict) or "stories" not in inspect:
        raise MockupError(
            "document.inspect 결과가 없거나 모양이 다르다 — 오버셋을 확인할 수 없어 "
            "멈춘다(designcraft-cli 버전·출력 스키마를 확인하라)"
        )

    frame_names: Dict[int, str] = {}
    for spread in inspect.get("spreads") or []:
        for item in spread.get("items") or []:
            name = _label_for_id(meta, item.get("id"))
            if name and name.startswith("text:"):
                frame_names[int(item["id"])] = name.split(":", 1)[1]

    overset: List[str] = []
    for story in inspect.get("stories") or []:
        if not story.get("overset"):
            continue
        for frame_id in story.get("frames") or []:
            name = frame_names.get(int(frame_id))
            if name:
                overset.append(name)
    return sorted(set(overset))


def _label_for_id(meta: Mapping[str, Any], frame_id: Any) -> Optional[str]:
    """`_bind_ids`가 만든 id → 라벨 표를 조회한다(오버셋 이름 복원용)."""
    names = meta.get("ids") or {}
    return names.get(int(frame_id)) if frame_id is not None else None


def _bind_ids(payload: Mapping[str, Any], meta: Dict[str, Any]) -> None:
    """스크립트 결과의 프레임 id를 라벨과 연결한다(오버셋 이름 복원용)."""
    results = payload.get("results") or []
    labels: Mapping[int, str] = meta.get("labels") or {}
    ids: Dict[str, str] = {}
    for step, result in enumerate(results):
        label = labels.get(step)
        if label and isinstance(result, dict) and "id" in result:
            ids[int(result["id"])] = label
    meta["ids"] = ids


def render_board(
    template: Template,
    *,
    texts: Optional[Mapping[str, Any]] = None,
    inputs: Optional[Mapping[str, str]] = None,
    out_dir: Path,
    designcraft: str = DEFAULT_DESIGNCRAFT,
    runner: Callable[..., Any] = _runner_default,
    log: Any = None,
) -> Dict[str, Any]:
    """스크립트를 실행해 보드 PNG 한 장을 만든다. 오버셋은 크기를 줄여 재시도한다."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    doc = out / f"{template.id}.designcraft"
    script_path = out / f"{template.id}.script.txt"

    sizes: Dict[str, int] = {}
    attempts: List[Dict[str, Any]] = []
    last_overset: List[str] = []
    payload: Dict[str, Any] = {}

    for attempt in range(1, FIT_ATTEMPTS + 1):
        script_text, meta = build_script(
            template, texts=texts, inputs=inputs, sizes=sizes
        )
        script_path.write_text(script_text, encoding="utf-8")

        result = _call_cli(
            runner,
            [designcraft, "script", "-", "--save", str(doc)],
            "designcraft-cli script",
            stdin_text=script_text,
            log=log,
        )
        stdout = result.stdout if hasattr(result, "stdout") else str(result or "")
        payload = _parse_script_output(stdout, expected_steps=meta["steps"])
        _bind_ids(payload, meta)

        overset = _overset_elements(payload, meta)
        attempts.append(
            {
                "attempt": attempt,
                "sizes": dict(sizes),
                "overset": overset,
            }
        )
        if not overset:
            last_overset = []
            break
        last_overset = overset
        changed = False
        for element in meta["text_elements"]:
            name = element["name"]
            fit = element.get("fit") or {}
            if name not in overset:
                continue
            floor = int(fit.get("min_size", max(8, int(element["base_size"] * 0.5))))
            current = sizes.get(name, int(element["base_size"]))
            reduced = max(floor, int(current * FIT_STEP))
            if reduced < current:
                sizes[name] = reduced
                changed = True
        if not changed:
            break

    if last_overset:
        raise MockupError(
            "텍스트가 프레임을 넘쳤다(오버셋) — 최소 크기까지 줄여도 들어가지 않는다: "
            + ", ".join(last_overset)
        )

    png = out / f"{template.id}.png"
    if png.is_file():
        png.unlink()
    export = _call_cli(
        runner,
        [designcraft, "run", "--in", str(doc), "--scale", "1", "--export", str(png)],
        "designcraft-cli export",
        log=log,
    )
    if not png.is_file():
        detail = getattr(export, "stdout", "") or ""
        raise MockupError(
            f"designcraft-cli가 PNG를 남기지 않았다: {png}. {detail[:400]}"
        )
    return {
        "png": png,
        "doc": doc,
        "script": script_path,
        "sizes": sizes,
        "attempts": attempts,
        "steps": meta["steps"],
    }


# ---------------------------------------------------------------- 검증 게이트


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pixel_stats(path: Path, *, corner_tolerance: int = 6) -> Dict[str, Any]:
    """픽셀 통계. Pillow만 쓴다(외부 바이너리 없음)."""
    from PIL import Image, ImageStat

    image = Image.open(path)
    rgb = image.convert("RGB")
    width, height = rgb.size

    sample = rgb.copy()
    sample.thumbnail((480, 480), Image.NEAREST)
    colors = len(sample.getcolors(maxcolors=1 << 24) or [])

    stat = ImageStat.Stat(rgb)
    stddev = sum(stat.stddev) / 3.0

    corners = [
        rgb.getpixel((0, 0)),
        rgb.getpixel((width - 1, 0)),
        rgb.getpixel((0, height - 1)),
        rgb.getpixel((width - 1, height - 1)),
    ]
    background = max(set(corners), key=corners.count)

    def differs(pixel: Tuple[int, int, int]) -> bool:
        return any(
            abs(int(a) - int(b)) > corner_tolerance for a, b in zip(pixel, background)
        )

    small = rgb.copy()
    small.thumbnail((320, 320), Image.NEAREST)
    sw, sh = small.size
    getter = getattr(small, "get_flattened_data", None)
    pixels = list(getter()) if getter is not None else list(small.getdata())
    content = sum(1 for pixel in pixels if differs(pixel)) / float(sw * sh)

    border_total = 0
    border_content = 0
    step = max(1, width // 320)
    for x in range(0, width, step):
        for y in (0, height - 1):
            border_total += 1
            if differs(rgb.getpixel((x, y))):
                border_content += 1
    for y in range(0, height, step):
        for x in (0, width - 1):
            border_total += 1
            if differs(rgb.getpixel((x, y))):
                border_content += 1

    band = max(1, min(16, width // 4, height // 4))
    edge_bands = {
        "top": round(
            sum(ImageStat.Stat(rgb.crop((0, 0, width, band))).stddev) / 3.0, 3
        ),
        "bottom": round(
            sum(ImageStat.Stat(rgb.crop((0, height - band, width, height))).stddev)
            / 3.0,
            3,
        ),
        "left": round(
            sum(ImageStat.Stat(rgb.crop((0, 0, band, height))).stddev) / 3.0, 3
        ),
        "right": round(
            sum(ImageStat.Stat(rgb.crop((width - band, 0, width, height))).stddev)
            / 3.0,
            3,
        ),
    }

    return {
        "width": width,
        "height": height,
        "mode": image.mode,
        "colors": colors,
        "stddev": round(float(stddev), 3),
        "background": list(background),
        "content_ratio": round(float(content), 4),
        "border_ratio": round(float(border_content / border_total), 4),
        "edge_bands": edge_bands,
        "edge_band_max": round(float(max(edge_bands.values())), 3),
    }


def verify_png(
    path: Path,
    gate: Mapping[str, Any],
    *,
    dom_metrics: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """정확한 크기·비-blank·테두리/풀블리드·DOM 오버플로를 확인한다. 실패는 값으로."""
    path = Path(path)
    checks: List[Dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    if not path.is_file():
        return {
            "ok": False,
            "checks": [{"name": "exists", "ok": False, "detail": str(path)}],
            "stats": {},
        }

    bleed_mode = str(gate.get("bleed_mode", "framed"))
    if bleed_mode not in BLEED_MODES:
        check("bleed_mode", False, bleed_mode)
        return {"ok": False, "checks": checks, "stats": {}}

    size = path.stat().st_size
    check("bytes", size >= int(gate.get("min_bytes", 1)), size)

    try:
        stats = pixel_stats(path, corner_tolerance=int(gate.get("corner_tolerance", 6)))
    except Exception as exc:  # noqa: BLE001 - 손상 파일은 게이트 실패로 보고한다
        check("decodable", False, str(exc))
        return {"ok": False, "checks": checks, "stats": {}}

    raw_height = gate.get("height")
    if isinstance(raw_height, str) and raw_height.strip().lower() == "auto":
        check("dimensions", False, "unresolved_auto_height")
    else:
        check(
            "dimensions",
            (stats["width"], stats["height"])
            == (int(gate["width"]), int(raw_height)),
            [stats["width"], stats["height"]],
        )
    check(
        "stddev", stats["stddev"] >= float(gate.get("min_stddev", 0.0)), stats["stddev"]
    )
    check("colors", stats["colors"] >= int(gate.get("min_colors", 1)), stats["colors"])

    max_content = float(
        gate["max_content"]
        if "max_content" in gate
        else (0.995 if bleed_mode == "full_bleed" else DEFAULT_GATE["max_content"])
    )
    check(
        "content_ratio",
        float(gate.get("min_content", 0.0)) <= stats["content_ratio"] <= max_content,
        stats["content_ratio"],
    )

    if bleed_mode == "framed":
        check(
            "clean_border",
            stats["border_ratio"] <= 1.0 - float(gate.get("border_bg_ratio", 0.0)),
            stats["border_ratio"],
        )
    else:
        min_edge_stddev = float(gate.get("min_edge_stddev", 0.5))
        check(
            "edge_band_variance",
            stats["edge_band_max"] >= min_edge_stddev,
            stats["edge_bands"],
        )

    if dom_metrics is not None:
        vw = int(dom_metrics.get("viewport_width", 0))
        vh = int(dom_metrics.get("viewport_height", 0))
        sw = int(dom_metrics.get("scroll_width", 0))
        sh = int(dom_metrics.get("scroll_height", 0))
        clipped = bool(dom_metrics.get("clipped", False))
        no_overflow = (not clipped) and vw > 0 and vh > 0 and sw <= vw and sh <= vh
        check(
            "no_dom_overflow",
            no_overflow,
            {
                "viewport": [vw, vh],
                "scroll": [sw, sh],
                "clipped": clipped,
            },
        )
        if gate.get("safe_left_px") is not None:
            safe_px = float(gate["safe_left_px"])
            min_left = dom_metrics.get("min_content_left")
            check(
                "safe_left_zone",
                min_left is not None and float(min_left) >= safe_px,
                {"min_content_left": min_left, "safe_left_px": safe_px},
            )
    elif gate.get("require_dom_metrics"):
        check("no_dom_overflow", False, "dom_metrics_missing")

    return {"ok": all(item["ok"] for item in checks), "checks": checks, "stats": stats}


def gate_or_raise(
    path: Path,
    gate: Mapping[str, Any],
    *,
    dom_metrics: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    result = verify_png(path, gate, dom_metrics=dom_metrics)
    if not result["ok"]:
        failed = ", ".join(
            f"{item['name']}={item['detail']}"
            for item in result["checks"]
            if not item["ok"]
        )
        raise MockupGateError(f"목업 게이트 실패: {path} — {failed}", result)
    return result


# --------------------------------------------------------------- 후처리·포장


def _maybe_postprocess(
    png: Path,
    extras: Iterable[Mapping[str, Any]],
    *,
    photocraft: str,
    runner: Callable[..., Any],
    log: Any,
) -> Dict[str, Any]:
    """photocraft·image_postprocess 후처리. 실패는 그대로 올린다(fail closed)."""
    produced: Dict[str, Any] = {}
    for extra in extras:
        kind = extra.get("kind")
        if kind == "webp":
            target = png.with_suffix(".webp")
            runner(
                [
                    photocraft,
                    "convert",
                    str(png),
                    str(target),
                    "--quality",
                    str(extra.get("quality", 90)),
                ],
                log=log,
            )
            if not target.is_file() or target.stat().st_size == 0:
                raise MockupError(f"photocraft-cli가 WebP를 남기지 않았다: {target}")
            produced["webp"] = target
        elif kind == "photocraft_crop":
            from PIL import Image

            with Image.open(png) as image:
                source_w, source_h = image.size
            target_w, target_h = extra["size"]
            ratio = max(float(target_w) / source_w, float(target_h) / source_h)
            crop_w = min(source_w, int(round(target_w / ratio)))
            crop_h = min(source_h, int(round(target_h / ratio)))
            x = max(0, (source_w - crop_w) // 2)
            y = max(0, (source_h - crop_h) // 2)
            target = png.with_name(f"{png.stem}_{extra.get('name', 'crop')}.png")
            runner(
                [
                    photocraft,
                    "run",
                    str(png),
                    "--cmd",
                    "image.crop",
                    "--params",
                    json.dumps(
                        {
                            "x": x,
                            "y": y,
                            "width": crop_w,
                            "height": crop_h,
                            "targetWidth": target_w,
                            "targetHeight": target_h,
                            "resample": extra.get("resample", "lanczos"),
                        }
                    ),
                    "--out",
                    str(target),
                    "--format",
                    "png",
                ],
                log=log,
            )
            if not target.is_file():
                raise MockupError(f"photocraft-cli 크롭 산출물이 없다: {target}")
            produced[extra.get("name", "crop")] = target
        elif kind == "postprocess":
            script = extra.get("script") or _postprocess_script()
            if not script or not Path(script).is_file():
                raise MockupError(
                    "image_postprocess.py를 찾지 못했다 — SONAGI_IMAGE_POSTPROCESS로 경로를 주거나 "
                    "SONAGI_ASSETS_DIR/scripts/image_postprocess.py를 두어라"
                )
            target = png.with_name(
                f"{png.stem}_{extra.get('name', extra.get('op', 'post'))}.png"
            )
            args = [
                str(png),
                "--out",
                str(target),
                "--op",
                str(extra.get("op", "grain")),
            ]
            for key in ("strength", "colors", "alpha", "direction", "aspect", "seed"):
                if key in extra:
                    args += [f"--{key}", str(extra[key])]
            # run_python(script, args) — script는 첫 인자, 나머지는 args로 넘긴다.
            core_exec.run_python(str(script), args, log=log)
            if not target.is_file():
                raise MockupError(
                    f"image_postprocess가 산출물을 남기지 않았다: {target}"
                )
            produced[extra.get("name", extra.get("op", "post"))] = target
    return produced


def _postprocess_script() -> Optional[str]:
    explicit = os.environ.get("SONAGI_IMAGE_POSTPROCESS")
    if explicit:
        return explicit
    assets = os.environ.get("SONAGI_ASSETS_DIR", "/home/ubuntu/sonagi-assets")
    candidate = Path(assets) / "scripts" / "image_postprocess.py"
    return str(candidate) if candidate.is_file() else None


def _print_spec(
    template: Template,
    extras: Iterable[Mapping[str, Any]],
    *,
    designcraft: str,
    doc: Path,
    runner: Callable[..., Any],
    log: Any,
) -> Optional[Dict[str, Any]]:
    """`print_spec` extras: 치수·도련과 #138 인쇄 게이트(가능한 경우)를 기록한다."""
    spec_extra = next(
        (extra for extra in extras if extra.get("kind") == "print_spec"), None
    )
    if spec_extra is None:
        return None
    spec: Dict[str, Any] = {
        "template": template.id,
        "canvas_px": [template.width, template.height],
        "colors": dict(template.swatches),
        "bleed_mm": spec_extra.get("bleed_mm", 3.0),
        "safe_mm": spec_extra.get("safe_mm", 4.0),
        "checks": [],
    }
    pdf = doc.with_suffix(".pdf")
    # PDF 내보내기 자체의 실패는 도구 부재가 아니라 **산출물 실패**다 — fail로 남긴다.
    try:
        runner([designcraft, "run", "--in", str(doc), "--export", str(pdf)], check=True, log=log)
    except Exception as exc:  # noqa: BLE001 - 실패를 게이트 결과로 옮긴다
        spec["checks"].append(
            {"name": "pdf", "status": "fail", "detail": str(exc)[:300]}
        )
        return spec

    if not pdf.is_file():
        spec["checks"].append(
            {"name": "pdf", "status": "fail", "detail": "PDF가 만들어지지 않았다"}
        )
        return spec
    spec["pdf"] = {"path": pdf.name, "bytes": pdf.stat().st_size}

    gs = shutil.which("gs")
    if gs:
        output = None
        try:
            result = runner(
                [gs, "-q", "-o", "-", "-sDEVICE=inkcov", str(pdf)], check=False, log=log
            )
            output = getattr(result, "stdout", "") or ""
        except Exception as exc:  # noqa: BLE001 - 게이트 결과로 바꾼다
            spec["checks"].append(
                {"name": "inkcov", "status": "fail", "detail": str(exc)[:300]}
            )
        if output is not None:
            match = re.search(
                r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+CMYK", output
            )
            if match:
                spec["checks"].append(
                    {
                        "name": "inkcov",
                        "status": "pass",
                        "detail": "CMYK " + " ".join(match.groups()),
                        "cmyk": [float(value) for value in match.groups()],
                    }
                )
            else:
                spec["checks"].append(
                    {
                        "name": "inkcov",
                        "status": "fail",
                        "detail": (output or "CMYK 라인 없음")[:300],
                    }
                )
    else:
        spec["checks"].append(
            {"name": "inkcov", "status": "skipped", "detail": "gs 없음"}
        )

    pdffonts = shutil.which("pdffonts")
    if pdffonts:
        try:
            result = runner([pdffonts, str(pdf)], check=False, log=log)
            output = getattr(result, "stdout", "") or ""
        except Exception as exc:  # noqa: BLE001 - 게이트 결과로 바꾼다
            spec["checks"].append(
                {"name": "fonts", "status": "fail", "detail": str(exc)[:300]}
            )
            output = None
        if output is None:
            return spec
        not_embedded = []
        for line in output.splitlines()[2:]:
            parts = line.split()
            if len(parts) >= 5 and parts[-5] == "no":
                not_embedded.append(parts[0])
        spec["checks"].append(
            {
                "name": "fonts",
                "status": "fail" if not_embedded else "pass",
                "detail": ", ".join(not_embedded) if not_embedded else "모두 임베드",
            }
        )
    else:
        spec["checks"].append(
            {"name": "fonts", "status": "skipped", "detail": "pdffonts 없음"}
        )
    return spec


# --------------------------------------------------------- HTML/Playwright 렌더


def _ceil_even(value: float) -> int:
    n = max(2, int(math.ceil(value)))
    return n + (n % 2)


def _font_css() -> str:
    """로컬 Pretendard 폰트가 있으면 @font-face로 로드하고, 시스템 CJK 폴백을 둔다."""
    font_dirs = [
        Path(os.environ["SONAGI_FONT_DIR"])
        if os.environ.get("SONAGI_FONT_DIR")
        else None,
        Path("/home/ubuntu/mindulle-design-system/figma-automation/assets/fonts"),
    ]
    faces: List[str] = []
    weights = (
        ("Pretendard-Regular.ttf", 400),
        ("Pretendard-Medium.ttf", 500),
        ("Pretendard-SemiBold.ttf", 600),
        ("Pretendard-Bold.ttf", 700),
    )
    for folder in font_dirs:
        if folder is None:
            continue
        try:
            if not folder.is_dir():
                continue
        except OSError:
            # 접근 권한이 없는 호스트 경로는 폰트가 없는 것으로 보고 건너뛴다.
            continue
        if (folder / "Pretendard-Regular.ttf").is_file():
            for fname, weight in weights:
                fpath = folder / fname
                if fpath.is_file():
                    faces.append(
                        f"@font-face {{ font-family: 'Pretendard'; "
                        f"src: url('{fpath.resolve().as_uri()}') format('truetype'); "
                        f"font-weight: {weight}; }}"
                    )
            break
    face_css = "\n".join(faces)
    return (
        f"{face_css}\n"
        "* { box-sizing: border-box; margin: 0; padding: 0; }\n"
        "body {\n"
        "  font-family: 'Pretendard', 'Noto Sans CJK KR', 'NanumGothic', sans-serif;\n"
        "  -webkit-font-smoothing: antialiased;\n"
        "  word-break: keep-all;\n"
        "}\n"
        ".mono { font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace; }\n"
        ".serif { font-family: 'Noto Serif CJK KR', 'Noto Serif KR', 'NanumMyeongjo', Georgia, serif; }\n"
    )


def _esc(value: Any) -> str:
    return html_lib.escape(str(value or ""), quote=True)


def _render_headline_html(text: Any) -> str:
    """안전한 이스케이프 후 줄바꿈(`\\n`)과 강조(`*문구*`)를 HTML로 변환한다."""
    escaped = _esc(text)
    escaped = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", escaped)
    return escaped.replace("\n", "<br>")


def _file_uri(path_str: str) -> str:
    return Path(path_str).expanduser().resolve().as_uri()


def _validate_inputs(template: Template, inputs: Mapping[str, str]) -> Dict[str, str]:
    resolved: Dict[str, str] = {}
    for req in template.required_inputs:
        raw = inputs.get(req)
        if not raw:
            raise MockupError(f"'{req}' 입력 이미지가 없다 — inputs에 경로를 넘겨라")
        p = Path(raw)
        if not p.is_file():
            raise MockupError(f"'{req}' 입력 이미지가 없다: {raw}")
        resolved[req] = str(p.resolve())
    for key, raw in inputs.items():
        if key in resolved or not raw:
            continue
        p = Path(raw)
        if not p.is_file():
            raise MockupError(f"'{key}' 입력 이미지가 없다: {raw}")
        resolved[key] = str(p.resolve())
    return resolved


def _merged_texts(template: Template, texts: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    merged: Dict[str, Any] = dict(template.defaults)
    for key, val in (texts or {}).items():
        if val is not None:
            merged[key] = val
    return merged


def _render_svg_flow(nodes: Sequence[Sequence[str]], *, accent: str, dark: bool = False) -> str:
    box_fill = "#1E222A" if dark else "#FFFFFF"
    box_border = accent if dark else "#161616"
    title_col = "#FAF8F4" if dark else "#161616"
    sub_col = "#B5AEA2" if dark else "#5E574E"
    items = list(nodes)[:4]
    xs = [30, 325, 620, 915]
    parts: List[str] = []
    for idx, node in enumerate(items):
        k, t, s = (list(node) + ["", "", ""])[:3]
        x = xs[idx]
        parts.append(
            f'<g transform="translate({x},20)">'
            f'<rect width="235" height="96" rx="4" fill="{box_fill}" stroke="{box_border}" stroke-width="2"/>'
            f'<text x="18" y="30" font-family="JetBrains Mono, monospace" font-size="12" font-weight="600" fill="{_esc(accent)}">{_esc(k)}</text>'
            f'<text x="18" y="56" font-family="Pretendard, Noto Sans CJK KR, sans-serif" font-size="17" font-weight="700" fill="{title_col}">{_esc(t)}</text>'
            f'<text x="18" y="80" font-family="Pretendard, Noto Sans CJK KR, sans-serif" font-size="12.5" fill="{sub_col}">{_esc(s)}</text>'
            "</g>"
        )
        if idx < len(items) - 1:
            ax = x + 235
            parts.append(
                f'<path d="M {ax} 68 L {ax + 52} 68 M {ax + 45} 62 L {ax + 53} 68 L {ax + 45} 74" '
                f'stroke="{_esc(accent)}" stroke-width="2" fill="none" stroke-linecap="round"/>'
            )
    return f'<svg viewBox="0 0 1180 136" xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'


def build_loud_cover_html(
    template: Template,
    *,
    inputs: Mapping[str, str],
    texts: Mapping[str, Any],
) -> str:
    """1:1 풀블리드(1200×1200) 대표 커버 HTML을 조립한다(외곽 매트·하단 URL 바 없음)."""
    theme = texts.get("theme") if isinstance(texts.get("theme"), Mapping) else {}
    bg = str(theme.get("bg") or template.swatches.get("bg", "#111419"))
    bg_end = str(theme.get("bg_end") or template.swatches.get("bg_end", "#1C222B"))
    ink = str(theme.get("ink") or template.swatches.get("ink", "#FAF8F4"))
    muted = str(theme.get("muted") or template.swatches.get("muted", "#C2BBB0"))
    accent = str(theme.get("accent") or template.swatches.get("accent", "#E2B56C"))
    chrome = str(theme.get("chrome") or template.swatches.get("chrome", "#1B1E24"))

    mood_uri = _file_uri(inputs["mood"]) if inputs.get("mood") else ""
    if mood_uri:
        bg_css = (
            f"background: linear-gradient(160deg, rgba(11,14,19,0.88) 0%, "
            f"rgba(16,21,28,0.80) 55%, rgba(28,22,15,0.86) 100%), "
            f"url('{mood_uri}') center/cover no-repeat;"
        )
    else:
        bg_css = f"background: linear-gradient(155deg, {bg} 0%, {bg_end} 100%);"

    desktop_uri = _file_uri(inputs["desktop"])
    mobile_html = ""
    if inputs.get("mobile"):
        mobile_uri = _file_uri(inputs["mobile"])
        mobile_html = (
            '<div class="phone-wrap">'
            '<div class="notch"></div>'
            f'<div class="phone-screen"><img src="{mobile_uri}" alt="Mobile"/></div>'
            "</div>"
        )

    eyebrow = _esc(texts.get("eyebrow", ""))
    title_html = _render_headline_html(texts.get("title", ""))
    subtitle = _esc(texts.get("subtitle", ""))

    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><style>
{_font_css()}
html, body {{ width: 1200px; height: 1200px; overflow: hidden; }}
.stage {{
  position: relative; width: 1200px; height: 1200px;
  {bg_css}
  padding: 76px 76px 0; overflow: hidden;
}}
.eyebrow {{
  font-size: 20px; font-weight: 600; letter-spacing: 0.06em;
  color: {accent}; display: inline-flex; align-items: center; gap: 10px;
}}
.eyebrow::before {{
  content: ""; width: 8px; height: 8px; border-radius: 50%; background: {accent};
}}
h1 {{
  margin-top: 22px;
  font-family: 'Noto Serif CJK KR', 'Noto Serif KR', Georgia, serif;
  font-size: 66px; font-weight: 600; line-height: 1.24; letter-spacing: -0.025em;
  color: {ink};
}}
h1 em {{ font-style: normal; color: {accent}; }}
.sub {{ margin-top: 18px; font-size: 23px; font-weight: 500; color: {muted}; }}
.desktop-wrap {{
  position: absolute; left: 64px; top: 430px; width: 964px;
  border-radius: 14px 14px 0 0; overflow: hidden;
  border: 2px solid #161616;
  box-shadow: 0 34px 74px rgba(0,0,0,0.42);
  background: #FFFFFF;
}}
.chrome {{
  height: 34px; background: {chrome};
  display: flex; align-items: center; padding: 0 18px; gap: 8px;
}}
.dot {{ width: 9px; height: 9px; border-radius: 50%; background: rgba(255,255,255,0.24); }}
.dot.a {{ background: {accent}; }}
.desktop-wrap img {{ display: block; width: 100%; height: auto; }}
.phone-wrap {{
  position: absolute; right: 52px; top: 530px; width: 314px;
  background: #161616; border-radius: 36px 36px 0 0; padding: 15px 14px 0;
  box-shadow: -16px 24px 58px rgba(0,0,0,0.52);
  border: 2px solid rgba(255,255,255,0.16);
}}
.notch {{ width: 66px; height: 5px; border-radius: 3px; background: #3E3B37; margin: 2px auto 12px; }}
.phone-screen {{ border-radius: 22px 22px 0 0; overflow: hidden; background: #111; }}
.phone-screen img {{ display: block; width: 100%; height: auto; }}
</style></head>
<body>
  <div class="stage">
    <div class="eyebrow">{eyebrow}</div>
    <h1>{title_html}</h1>
    <div class="sub">{subtitle}</div>
    <div class="desktop-wrap">
      <div class="chrome"><span class="dot a"></span><span class="dot"></span><span class="dot"></span></div>
      <img src="{desktop_uri}" alt="Desktop"/>
    </div>
    {mobile_html}
  </div>
</body></html>"""


def build_studio_banner_html(
    template: Template,
    *,
    inputs: Mapping[str, str],
    texts: Mapping[str, Any],
) -> str:
    """스튜디오 상단 프로필 배너(1920×240, safe_left_px 구역 보호) HTML을 조립한다."""
    safe_left = int(template.safe_left_px if template.safe_left_px is not None else 470)
    bg = template.swatches.get("bg", "#141210")
    bg_end = template.swatches.get("bg_end", "#221C16")
    ink = template.swatches.get("ink", "#FAF8F4")
    muted = template.swatches.get("muted", "#CFC8BC")
    accent = template.swatches.get("accent", "#E5B974")
    note_col = template.swatches.get("note", "#ABA296")

    mood_uri = _file_uri(inputs["mood"]) if inputs.get("mood") else ""
    if mood_uri:
        banner_bg = f"background: url('{mood_uri}') center/cover no-repeat;"
    else:
        banner_bg = f"background: linear-gradient(100deg, {bg} 0%, {bg_end} 68%, #2E2419 100%);"

    pills = texts.get("pills") or []
    pills_html = "".join(
        f'<span class="pill{" gold" if idx == 0 else ""}">{_esc(p)}</span>'
        for idx, p in enumerate(pills)
    )

    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><style>
{_font_css()}
html, body {{ width: 1920px; height: 240px; overflow: hidden; background: {bg}; }}
.banner {{
  position: relative; width: 1920px; height: 240px;
  {banner_bg}
  overflow: hidden;
}}
.scrim {{
  position: absolute; inset: 0;
  background: linear-gradient(90deg, rgba(16,14,12,0.88) 0%, rgba(16,14,12,0.72) 52%, rgba(22,18,14,0.44) 100%);
}}
.frame {{
  position: relative; z-index: 2; height: 100%;
  padding: 0 100px 0 {safe_left}px;
  display: flex; align-items: center; justify-content: space-between; gap: 36px;
}}
.spec-box {{
  position: relative;
  border: 2px solid rgba(212,163,89,0.55); border-radius: 4px;
  padding: 18px 28px 20px; background: rgba(16,14,12,0.55);
  max-width: 780px;
}}
.dim-tag {{
  position: absolute; top: -11px; left: 16px;
  background: {bg}; padding: 0 8px;
  font-family: 'JetBrains Mono', monospace;
  font-size: 11px; font-weight: 600; letter-spacing: 0.12em; color: {accent};
}}
.headline {{
  font-family: 'Noto Serif CJK KR', 'Noto Serif KR', Georgia, serif;
  font-size: 34px; font-weight: 600; letter-spacing: -0.02em; line-height: 1.25; color: {ink};
}}
.headline em {{ font-style: normal; color: {accent}; }}
.subline {{ margin-top: 8px; font-size: 15px; color: {muted}; letter-spacing: -0.01em; }}
.meta-col {{ display: flex; flex-direction: column; align-items: flex-end; gap: 10px; }}
.pills {{ display: flex; gap: 8px; flex-wrap: nowrap; }}
.pill {{
  font-family: 'JetBrains Mono', monospace;
  font-size: 11.5px; font-weight: 500; color: {ink};
  border: 1px solid rgba(250,248,244,0.24); background: rgba(250,248,244,0.06);
  border-radius: 4px; padding: 6px 11px; white-space: nowrap;
}}
.pill.gold {{ border-color: rgba(212,163,89,0.65); color: {accent}; }}
.studio-note {{ font-size: 13px; color: {note_col}; text-align: right; }}
</style></head>
<body>
  <div class="banner">
    <div class="scrim"></div>
    <div class="frame">
      <div class="spec-box" data-safe-content="true">
        <span class="dim-tag">{_esc(texts.get("tag", ""))}</span>
        <div class="headline">{_render_headline_html(texts.get("headline", ""))}</div>
        <div class="subline">{_esc(texts.get("subline", ""))}</div>
      </div>
      <div class="meta-col" data-safe-content="true">
        <div class="pills">{pills_html}</div>
        <div class="studio-note">{_esc(texts.get("note", ""))}</div>
      </div>
    </div>
  </div>
</body></html>"""


def _board_spec_by_id(template: Template, board_id: str) -> Dict[str, Any]:
    for spec in template.boards:
        if spec.get("id") == board_id:
            return dict(spec)
    return {"id": board_id, "width": 1920, "height": "auto", "bleed_mode": "full_bleed"}


def build_storyboard_boards(
    template: Template,
    *,
    inputs: Mapping[str, str],
    texts: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """`storyboard_1920` 6종 보드 HTML + 동적 높이 초기 추정값을 만든다."""
    from PIL import Image

    font_css = _font_css()
    theme = texts.get("theme") if isinstance(texts.get("theme"), Mapping) else {}
    cover_bg = str(theme.get("cover_bg") or template.swatches.get("bg", "#111419"))
    cover_bg_end = str(theme.get("cover_bg_end") or template.swatches.get("bg_end", "#1B212A"))
    paper = str(theme.get("paper") or template.swatches.get("paper", "#F4F1EB"))
    paper_end = str(theme.get("paper_end") or template.swatches.get("paper_end", "#E8E2D6"))
    ink = str(theme.get("ink") or template.swatches.get("ink", "#161616"))
    light_ink = str(theme.get("light_ink") or template.swatches.get("light_ink", "#FAF8F4"))
    muted = str(theme.get("muted") or template.swatches.get("muted", "#666058"))
    light_muted = str(theme.get("light_muted") or template.swatches.get("light_muted", "#B5AEA2"))
    accent = str(theme.get("accent") or template.swatches.get("accent", "#D4A359"))
    accent_dark = str(theme.get("accent_dark") or template.swatches.get("accent_dark", "#9E5A03"))

    desktop_uri = _file_uri(inputs["desktop"])
    mobile_uri = _file_uri(inputs["mobile"]) if inputs.get("mobile") else ""
    mood_uri = _file_uri(inputs["mood"]) if inputs.get("mood") else ""

    # 00. 1:1 Cover Thumbnail (1200x1200) — 다크/브랜드 풀블리드 배경이므로 light_ink·light_muted를 우선 사용한다
    thumb_theme = dict(theme)
    thumb_theme.setdefault("bg", cover_bg)
    thumb_theme.setdefault("bg_end", cover_bg_end)
    thumb_theme.setdefault("ink", theme.get("thumb_ink") or light_ink)
    thumb_theme.setdefault("muted", theme.get("thumb_muted") or light_muted)
    thumb_theme.setdefault("accent", theme.get("thumb_accent") or accent)
    thumb_texts = {**texts, "theme": thumb_theme}
    thumb_html = build_loud_cover_html(template, inputs=inputs, texts=thumb_texts)

    # 01. Cover Board (1920x1360)
    cover_meta = texts.get("cover_meta") or []
    meta_html = "".join(
        f'<div class="m-cell"><div class="m-k">{_esc(k)}</div><div class="m-v">{_esc(v)}</div></div>'
        for k, v in cover_meta
    )
    cover_mob_html = (
        f'<div class="mob"><div class="mob-scr"><img src="{mobile_uri}" alt="Mobile"/></div></div>'
        if mobile_uri
        else ""
    )
    b1_html = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><style>
{font_css}
html, body {{ width: 1920px; height: 1360px; overflow: hidden; background: {paper}; color: {ink}; }}
.board {{
  width: 1920px; height: 1360px; padding: 72px 120px 68px;
  display: flex; flex-direction: column; justify-content: space-between;
  background: linear-gradient(160deg, {paper} 0%, {paper_end} 100%);
}}
.topbar {{
  display: flex; justify-content: space-between; align-items: center;
  padding-bottom: 20px; border-bottom: 2px solid rgba(22,22,22,0.14);
  font-size: 14px; font-weight: 600; letter-spacing: 0.08em; color: {muted};
}}
.topbar strong {{ color: {accent_dark}; }}
.head-row {{ display: flex; justify-content: space-between; align-items: flex-end; gap: 60px; margin-top: 26px; }}
.brand-en {{ font-family: 'Noto Serif CJK KR', Georgia, serif; font-size: 62px; font-weight: 600; letter-spacing: -0.02em; line-height: 1.08; }}
.brand-ko {{ margin-top: 12px; font-size: 26px; font-weight: 600; color: {accent_dark}; }}
.lead-desc {{ max-width: 680px; font-size: 18px; line-height: 1.72; color: {muted}; }}
.stage {{ position: relative; height: 840px; margin-top: 24px; }}
.pc {{
  position: absolute; left: 0; top: 10px; width: 1340px;
  border-radius: 14px; overflow: hidden; border: 2px solid #161616;
  box-shadow: 0 36px 86px rgba(0,0,0,0.24); background: #FFFFFF;
}}
.pc-bar {{
  height: 36px; background: #1D1D1D; display: flex; align-items: center; justify-content: space-between; padding: 0 20px;
  font-family: 'JetBrains Mono', monospace; font-size: 12px; color: #C5BEB4;
}}
.pc-dots {{ display: flex; gap: 7px; }}
.pc-dots span {{ width: 9px; height: 9px; border-radius: 50%; background: rgba(255,255,255,0.25); }}
.pc-dots span:first-child {{ background: {accent}; }}
.pc img {{ display: block; width: 100%; height: auto; max-height: 760px; object-fit: cover; object-position: top; }}
.mob {{
  position: absolute; right: 0; top: 96px; width: 348px;
  background: #161616; border-radius: 40px; padding: 14px;
  box-shadow: -16px 32px 68px rgba(0,0,0,0.34); border: 1px solid rgba(255,255,255,0.16);
}}
.mob-scr {{ border-radius: 26px; overflow: hidden; max-height: 710px; background: #111; }}
.mob-scr img {{ display: block; width: 100%; height: auto; }}
.meta-row {{
  display: grid; grid-template-columns: repeat(4, 1fr); gap: 28px;
  padding-top: 24px; border-top: 2px solid rgba(22,22,22,0.14);
}}
.m-k {{ font-size: 13px; font-weight: 600; color: {accent_dark}; margin-bottom: 6px; }}
.m-v {{ font-size: 17px; font-weight: 600; }}
</style></head>
<body>
  <div class="board">
    <div>
      <div class="topbar"><span>{_esc(texts.get("case_label", ""))}</span><strong>LIVE CASE STUDY</strong></div>
      <div class="head-row">
        <div>
          <div class="brand-en">{_esc(texts.get("brand_en", ""))}</div>
          <div class="brand-ko">{_esc(texts.get("brand_ko", ""))}</div>
        </div>
        <div class="lead-desc">{_esc(texts.get("lead_desc", ""))}</div>
      </div>
    </div>
    <div class="stage">
      <div class="pc">
        <div class="pc-bar"><div class="pc-dots"><span></span><span></span><span></span></div><span>{_esc(texts.get("brand_en", "")).upper()} · DESKTOP 1440PX</span><span>LIVE</span></div>
        <img src="{desktop_uri}" alt="PC"/>
      </div>
      {cover_mob_html}
    </div>
    <div class="meta-row">{meta_html}</div>
  </div>
</body></html>"""

    # 02. Architecture & System Board (1920x1480)
    pillars = texts.get("pillars") or []
    pillar_html = "".join(
        f'<div class="p-card"><div class="p-tag">{_esc(k)}</div><h3>{_esc(t)}</h3><p>{_esc(d)}</p></div>'
        for k, t, d in pillars
    )
    swatches = texts.get("swatches") or []
    swatch_html = "".join(
        f'<div class="sw"><div class="sw-col" style="background:{_esc(hx)};"></div>'
        f'<div class="sw-hex mono">{_esc(hx)}</div><div class="sw-nm">{_esc(nm)}</div>'
        f'<div class="sw-rl">{_esc(rl)}</div></div>'
        for hx, nm, rl in swatches
    )
    mood_cap = texts.get("mood_caption") or ["무드 레퍼런스", "질감·색온도 통일"]
    if mood_uri:
        mood_block = (
            f'<div class="mood-card"><img src="{mood_uri}" alt="Mood"/>'
            f'<div class="mood-cap"><strong>{_esc(mood_cap[0])}</strong><span>{_esc(mood_cap[1])}</span></div></div>'
        )
    else:
        mood_block = (
            f'<div class="mood-card mood-fallback"><div class="mood-grad"></div>'
            f'<div class="mood-cap"><strong>{_esc(mood_cap[0])}</strong><span>{_esc(mood_cap[1])}</span></div></div>'
        )
    typo = texts.get("typo_sample") or ["문장이 먼저 읽힌다.", "Noto Serif CJK KR + Pretendard"]
    b2_html = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><style>
{font_css}
html, body {{ width: 1920px; height: 1480px; overflow: hidden; background: {paper}; color: {ink}; }}
.board {{
  width: 1920px; height: 1480px; padding: 72px 120px;
  display: flex; flex-direction: column; justify-content: space-between;
  background: linear-gradient(155deg, #FAF8F4 0%, {paper} 55%, {paper_end} 100%);
}}
.sec-k {{ font-family: 'JetBrains Mono', monospace; font-size: 13px; font-weight: 600; letter-spacing: 0.08em; color: {accent_dark}; }}
h2 {{ font-family: 'Noto Serif CJK KR', Georgia, serif; font-size: 38px; font-weight: 600; margin-top: 10px; letter-spacing: -0.02em; }}
.p-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 24px; margin-top: 24px; }}
.p-card {{ background: #FFFFFF; border: 2px solid #161616; border-radius: 4px; padding: 26px 28px; box-shadow: 4px 4px 0 rgba(22,22,22,0.08); }}
.p-tag {{ font-family: 'JetBrains Mono', monospace; font-size: 12.5px; font-weight: 600; color: {accent_dark}; margin-bottom: 10px; }}
.p-card h3 {{ font-size: 21px; font-weight: 700; margin-bottom: 10px; }}
.p-card p {{ font-size: 15px; line-height: 1.68; color: {muted}; }}
.flow-box {{ margin-top: 24px; background: #FFFFFF; border: 2px solid #161616; border-radius: 4px; padding: 22px 28px 14px; }}
.flow-title {{ font-size: 15px; font-weight: 700; margin-bottom: 8px; color: {ink}; }}
.sys-grid {{ display: grid; grid-template-columns: 360px 1fr 480px; gap: 26px; margin-top: 24px; align-items: stretch; }}
.mood-card {{ background: #FFFFFF; border: 2px solid #161616; border-radius: 4px; overflow: hidden; display: flex; flex-direction: column; }}
.mood-card img, .mood-grad {{ width: 100%; height: 240px; object-fit: cover; display: block; }}
.mood-grad {{ background: linear-gradient(135deg, {cover_bg} 0%, {accent_dark} 100%); }}
.mood-cap {{ padding: 16px 18px; }}
.mood-cap strong {{ display: block; font-size: 14px; color: {accent_dark}; }}
.mood-cap span {{ display: block; font-size: 14.5px; font-weight: 600; margin-top: 4px; }}
.sw-grid {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 14px; }}
.sw {{ background: #FFFFFF; border: 2px solid #161616; border-radius: 4px; padding: 14px; }}
.sw-col {{ height: 64px; border-radius: 3px; border: 1px solid rgba(0,0,0,0.12); margin-bottom: 10px; }}
.sw-hex {{ font-size: 14px; font-weight: 600; }}
.sw-nm {{ font-size: 14px; font-weight: 700; margin-top: 2px; }}
.sw-rl {{ font-size: 12.5px; color: {muted}; margin-top: 2px; }}
.typo-card {{ background: #FFFFFF; border: 2px solid #161616; border-radius: 4px; padding: 28px; display: flex; flex-direction: column; justify-content: space-between; }}
.typo-head {{ font-family: 'Noto Serif CJK KR', Georgia, serif; font-size: 30px; font-weight: 600; line-height: 1.38; margin: 14px 0; }}
.typo-meta {{ font-size: 14px; color: {muted}; border-top: 1px solid rgba(22,22,22,0.12); padding-top: 14px; }}
</style></head>
<body>
  <div class="board">
    <div>
      <div class="sec-k">01 · ARCHITECTURE &amp; DESIGN PRINCIPLES</div>
      <h2>{_esc(texts.get("b2_h1", ""))}</h2>
      <div class="p-grid">{pillar_html}</div>
      <div class="flow-box">
        <div class="flow-title">{_esc(texts.get("svg_title", ""))}</div>
        {_render_svg_flow(texts.get("svg_nodes") or [], accent=accent_dark, dark=False)}
      </div>
    </div>
    <div>
      <div class="sec-k">02 · MATERIALITY, PALETTE &amp; TYPOGRAPHY SYSTEM</div>
      <div class="sys-grid">
        {mood_block}
        <div class="sw-grid">{swatch_html}</div>
        <div class="typo-card">
          <div>
            <div class="sec-k">TYPOGRAPHY SPECIMEN</div>
            <div class="typo-head">{_esc(typo[0])}</div>
          </div>
          <div class="typo-meta"><strong>{_esc(typo[1])}</strong><br>Pretendard · Noto Serif CJK KR · JetBrains Mono</div>
        </div>
      </div>
    </div>
  </div>
</body></html>"""

    # 03. Desktop Full or 4-Scene Sequence (1920 x dynamic_h, measured by Playwright)
    b3_spec = _board_spec_by_id(template, "desktop_full")
    b3_min_h = int(b3_spec.get("min_height", 1200))
    b3_max_h = int(b3_spec.get("max_height", 24000))
    b3_pad_bottom = int(b3_spec.get("padding_bottom", 76))
    raw_b3_mode = str(texts.get("b3_mode", "auto")).strip().lower()
    scene_keys = [k for k in ("scene1", "scene2", "scene3", "scene4") if k in inputs]
    if raw_b3_mode == "auto":
        b3_mode = "scenes4" if (scene_keys and "desktop_full" not in inputs) else "fullpage"
    else:
        b3_mode = raw_b3_mode

    if b3_mode == "scenes4":
        if not scene_keys:
            raise MockupError("b3_mode='scenes4'에는 scene1..scene4 입력이 최소 1장 필요하다")
        scene_meta = list(texts.get("b3_scenes") or [])
        cards: List[str] = []
        est_scene_h = 0
        for idx, skey in enumerate(scene_keys):
            with Image.open(inputs[skey]) as sim:
                est_scene_h += round(sim.height * (1284.0 / max(1, sim.width))) + 44
            meta_row = scene_meta[idx] if idx < len(scene_meta) else [f"SCENE 0{idx+1}", f"장면 {idx+1}", ""]
            tag, ttl, desc = (list(meta_row) + ["", "", ""])[:3]
            cards.append(
                f'<div class="sc-row"><div class="sc-note">'
                f'<div class="sc-tag">{_esc(tag)}</div><h3>{_esc(ttl)}</h3><p>{_esc(desc)}</p>'
                f'</div><div class="sc-shot"><img src="{_file_uri(inputs[skey])}" alt="{_esc(ttl)}"/></div></div>'
            )
        b3_initial_h = min(b3_max_h, max(b3_min_h, _ceil_even(est_scene_h + 280)))
        b3_html = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><style>
{font_css}
html, body {{ width: 1920px; background: {cover_bg}; color: {light_ink}; }}
.board {{
  width: 1920px; min-height: {b3_min_h}px; padding: 76px 120px {b3_pad_bottom}px;
  background: linear-gradient(165deg, {cover_bg} 0%, {cover_bg_end} 100%);
}}
.sec-k {{ font-family: 'JetBrains Mono', monospace; font-size: 13px; font-weight: 600; color: {accent}; letter-spacing: 0.08em; }}
.head {{ display: flex; justify-content: space-between; align-items: flex-end; padding-bottom: 28px; border-bottom: 1px solid rgba(255,255,255,0.14); }}
.head h2 {{ font-family: 'Noto Serif CJK KR', Georgia, serif; font-size: 38px; margin-top: 10px; }}
.head p {{ max-width: 560px; font-size: 15.5px; line-height: 1.65; color: {light_muted}; text-align: right; }}
.sc-list {{ display: flex; flex-direction: column; gap: 40px; margin-top: 40px; }}
.sc-row {{ display: grid; grid-template-columns: 360px 1fr; gap: 36px; align-items: start; }}
.sc-note {{ background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.14); border-radius: 4px; padding: 24px 26px; }}
.sc-tag {{ font-family: 'JetBrains Mono', monospace; font-size: 12px; font-weight: 600; color: {accent}; margin-bottom: 8px; }}
.sc-note h3 {{ font-size: 22px; font-weight: 700; margin-bottom: 10px; }}
.sc-note p {{ font-size: 15px; line-height: 1.7; color: {light_muted}; }}
.sc-shot {{ border-radius: 8px; overflow: hidden; border: 2px solid rgba(255,255,255,0.18); box-shadow: 0 24px 60px rgba(0,0,0,0.45); }}
.sc-shot img {{ display: block; width: 100%; height: auto; }}
</style></head>
<body>
  <div class="board">
    <div class="head">
      <div><div class="sec-k">03 · MULTI-SCENE SEQUENCE</div><h2>{_esc(texts.get("b3_title", ""))}</h2></div>
      <p>{_esc(texts.get("b3_sub", ""))}</p>
    </div>
    <div class="sc-list">{"".join(cards)}</div>
  </div>
</body></html>"""
    else:
        full_src = inputs.get("desktop_full") or inputs["desktop"]
        with Image.open(full_src) as fim:
            dh = round(fim.height * (1260.0 / max(1, fim.width)))
        b3_initial_h = min(b3_max_h, max(b3_min_h, _ceil_even(dh + 320)))
        notes_html = "".join(
            f'<div class="n-card"><div class="n-tag">{_esc(k)}</div><h4>{_esc(t)}</h4><p>{_esc(d)}</p></div>'
            for k, t, d in (texts.get("b3_notes") or [])
        )
        b3_html = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><style>
{font_css}
html, body {{ width: 1920px; background: {cover_bg}; color: {light_ink}; }}
.board {{
  width: 1920px; min-height: {b3_min_h}px; padding: 76px 120px {b3_pad_bottom}px;
  background: linear-gradient(165deg, {cover_bg} 0%, {cover_bg_end} 100%);
}}
.sec-k {{ font-family: 'JetBrains Mono', monospace; font-size: 13px; font-weight: 600; color: {accent}; letter-spacing: 0.08em; }}
.head {{ display: flex; justify-content: space-between; align-items: flex-end; padding-bottom: 26px; border-bottom: 1px solid rgba(255,255,255,0.14); }}
.head h2 {{ font-family: 'Noto Serif CJK KR', Georgia, serif; font-size: 38px; margin-top: 10px; }}
.head p {{ max-width: 540px; font-size: 15.5px; line-height: 1.65; color: {light_muted}; text-align: right; }}
.body-grid {{ display: grid; grid-template-columns: 384px 1260px; gap: 36px; margin-top: 38px; align-items: start; }}
.rail {{ display: flex; flex-direction: column; gap: 22px; }}
.n-card {{ background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.14); border-radius: 4px; padding: 22px 24px; }}
.n-tag {{ font-family: 'JetBrains Mono', monospace; font-size: 12px; font-weight: 600; color: {accent}; margin-bottom: 8px; }}
.n-card h4 {{ font-size: 18px; font-weight: 700; margin-bottom: 8px; }}
.n-card p {{ font-size: 14.5px; line-height: 1.68; color: {light_muted}; }}
.full-shot {{ width: 1260px; border-radius: 8px; overflow: hidden; border: 2px solid #161616; box-shadow: 0 32px 78px rgba(0,0,0,0.46); background: #FFFFFF; }}
.full-shot img {{ display: block; width: 100%; height: auto; }}
</style></head>
<body>
  <div class="board">
    <div class="head">
      <div><div class="sec-k">03 · FULL PAGE DESKTOP CAPTURE (1440PX)</div><h2>{_esc(texts.get("b3_title", ""))}</h2></div>
      <p>{_esc(texts.get("b3_sub", ""))}</p>
    </div>
    <div class="body-grid">
      <div class="rail">{notes_html}</div>
      <div class="full-shot"><img src="{_file_uri(full_src)}" alt="Full page"/></div>
    </div>
  </div>
</body></html>"""

    # 04. Multi-view & Mobile Showcase (1920 x dynamic_h, min 1380)
    b4_spec = _board_spec_by_id(template, "multiview")
    b4_min_h = int(b4_spec.get("min_height", 1380))
    b4_max_h = int(b4_spec.get("max_height", 6000))
    b4_pad_bottom = int(b4_spec.get("padding_bottom", 72))

    mv_items: List[Tuple[str, str, str, str]] = []
    custom_cards = texts.get("b4_cards")
    for key in ("multiview1", "multiview2", "multiview3"):
        if key not in inputs:
            continue
        idx = len(mv_items)
        meta_c = custom_cards[idx] if isinstance(custom_cards, list) and idx < len(custom_cards) else None
        with Image.open(inputs[key]) as mim:
            inferred_kind = "mobile" if mim.height > mim.width * 1.15 else "desktop"
        if isinstance(meta_c, (list, tuple)) and len(meta_c) >= 3:
            mv_items.append((str(meta_c[0]), str(meta_c[1]), inputs[key], str(meta_c[2])))
        else:
            mv_items.append((f"VIEW 0{idx+1}", "반응형 실측 화면", inputs[key], inferred_kind))
    if not mv_items:
        mv_items.append(("DESKTOP · 1440PX", "데스크톱 표준 뷰", inputs["desktop"], "desktop"))
        if inputs.get("mobile"):
            mv_items.append(("MOBILE · 390PX", "모바일 반응형 뷰", inputs["mobile"], "mobile"))
            mv_items.append(("MOBILE · DETAIL", "모바일 상세/전환 뷰", inputs["mobile"], "mobile"))

    cards_html: List[str] = []
    for cap_tag, cap_ttl, img_p, kind in mv_items:
        if kind == "desktop":
            cards_html.append(
                '<div class="mv-card mv-desk">'
                '<div class="mv-frame-desk"><div class="mv-bar"><span></span><span></span><span></span></div>'
                f'<img src="{_file_uri(img_p)}" alt="{_esc(cap_ttl)}"/></div>'
                f'<div class="mv-meta"><span>{_esc(cap_tag)}</span><strong>{_esc(cap_ttl)}</strong></div></div>'
            )
        else:
            cards_html.append(
                '<div class="mv-card mv-mob">'
                '<div class="mv-phone"><div class="mv-notch"></div>'
                f'<div class="mv-scr"><img src="{_file_uri(img_p)}" alt="{_esc(cap_ttl)}"/></div></div>'
                f'<div class="mv-meta"><span>{_esc(cap_tag)}</span><strong>{_esc(cap_ttl)}</strong></div></div>'
            )
    desk_count = sum(1 for _, _, _, k in mv_items if k == "desktop")
    if len(mv_items) == 1:
        grid_tpl = "minmax(0, 1fr)"
    elif len(mv_items) == 2:
        grid_tpl = "minmax(0, 1.4fr) 360px" if desk_count == 1 else "repeat(2, minmax(0, 1fr))"
    else:
        grid_tpl = (
            "minmax(0, 1.35fr) minmax(0, 1.35fr) 360px"
            if desk_count >= 2
            else "minmax(0, 1.6fr) 340px 340px"
        )
    tags_html = "".join(
        f'<span class="b4-tag">{_esc(t)}</span>' for t in (texts.get("b4_tags") or [])
    )
    b4_html = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><style>
{font_css}
html, body {{ width: 1920px; background: {paper}; color: {ink}; }}
.board {{
  width: 1920px; min-height: {b4_min_h}px; padding: 72px 120px {b4_pad_bottom}px;
  display: flex; flex-direction: column; justify-content: space-between;
  background: linear-gradient(160deg, {paper} 0%, {paper_end} 100%);
}}
.sec-k {{ font-family: 'JetBrains Mono', monospace; font-size: 13px; font-weight: 600; color: {accent_dark}; letter-spacing: 0.08em; }}
.head {{ display: flex; justify-content: space-between; align-items: flex-end; }}
.head h2 {{ font-family: 'Noto Serif CJK KR', Georgia, serif; font-size: 38px; margin-top: 10px; }}
.tags {{ display: flex; gap: 10px; }}
.b4-tag {{ border: 2px solid #161616; background: #FAF8F4; border-radius: 4px; padding: 8px 16px; font-size: 14px; font-weight: 600; }}
.mv-grid {{ display: grid; grid-template-columns: {grid_tpl}; gap: 32px; align-items: center; margin-top: 28px; }}
.mv-card {{ display: flex; flex-direction: column; align-items: center; }}
.mv-frame-desk {{ width: 100%; border: 2px solid #161616; border-radius: 8px; overflow: hidden; box-shadow: 0 22px 54px rgba(0,0,0,0.16); background: #FFFFFF; }}
.mv-bar {{ height: 28px; background: #1B1B1B; display: flex; align-items: center; gap: 6px; padding: 0 14px; }}
.mv-bar span {{ width: 8px; height: 8px; border-radius: 50%; background: rgba(255,255,255,0.28); }}
.mv-frame-desk img {{ display: block; width: 100%; height: auto; }}
.mv-phone {{ width: 328px; background: #161616; border-radius: 38px; padding: 13px; box-shadow: 0 24px 56px rgba(0,0,0,0.24); }}
.mv-notch {{ width: 64px; height: 5px; border-radius: 3px; background: #3D3A36; margin: 2px auto 10px; }}
.mv-scr {{ border-radius: 25px; overflow: hidden; max-height: 676px; background: #111; }}
.mv-scr img {{ display: block; width: 100%; height: auto; }}
.mv-meta {{ margin-top: 18px; text-align: center; }}
.mv-meta span {{ display: block; font-family: 'JetBrains Mono', monospace; font-size: 12px; font-weight: 600; color: {accent_dark}; }}
.mv-meta strong {{ display: block; font-size: 18px; margin-top: 4px; }}
.foot-bar {{ margin-top: 28px; padding-top: 20px; border-top: 1px solid rgba(22,22,22,0.16); display: flex; justify-content: space-between; font-size: 14px; color: {muted}; }}
</style></head>
<body>
  <div class="board">
    <div class="head">
      <div><div class="sec-k">04 · MULTI-MODE &amp; RESPONSIVE VERIFICATION</div><h2>{_esc(texts.get("b4_title", ""))}</h2></div>
      <div class="tags">{tags_html}</div>
    </div>
    <div class="mv-grid">{"".join(cards_html)}</div>
    <div class="foot-bar"><span>{_esc(texts.get("brand_ko", ""))}</span><span>Desktop 1440px · Mobile 390px 실측 검증</span></div>
  </div>
</body></html>"""

    # 05. Closing Board (1920x660)
    deliv_html = "".join(
        f'<div class="d-item"><div class="d-k">{_esc(k)}</div><div class="d-v">{_esc(v)}</div></div>'
        for k, v in (texts.get("b5_deliverables") or [])
    )
    b5_html = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><style>
{font_css}
html, body {{ width: 1920px; height: 660px; overflow: hidden; background: {cover_bg}; color: {light_ink}; }}
.board {{
  width: 1920px; height: 660px; padding: 76px 120px 64px;
  display: flex; flex-direction: column; justify-content: space-between;
  background: linear-gradient(155deg, {cover_bg} 0%, {cover_bg_end} 100%);
}}
.top {{ display: flex; justify-content: space-between; align-items: flex-end; gap: 60px; }}
.k {{ font-family: 'JetBrains Mono', monospace; font-size: 13px; font-weight: 600; letter-spacing: 0.10em; color: {accent}; }}
h2 {{ font-family: 'Noto Serif CJK KR', Georgia, serif; font-size: 42px; font-weight: 600; line-height: 1.32; margin-top: 14px; }}
h2 em {{ font-style: normal; color: {accent}; }}
.desc {{ max-width: 520px; font-size: 16px; line-height: 1.72; color: #C5BEB4; }}
.deliv {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 32px; padding-top: 28px; border-top: 1px solid rgba(250,248,244,0.16); }}
.d-k {{ font-family: 'JetBrains Mono', monospace; font-size: 12px; font-weight: 600; color: {accent}; margin-bottom: 6px; }}
.d-v {{ font-size: 20px; font-weight: 600; }}
.bot {{ display: flex; justify-content: space-between; font-size: 13px; color: #90887E; }}
</style></head>
<body>
  <div class="board">
    <div class="top">
      <div><div class="k">STUDIO CASE SUMMARY</div><h2>{_render_headline_html(texts.get("b5_headline", ""))}</h2></div>
      <div class="desc">{_esc(texts.get("b5_desc", ""))}</div>
    </div>
    <div class="deliv">{deliv_html}</div>
    <div class="bot"><span>{_esc(texts.get("case_label", ""))}</span><span>THANK YOU FOR VIEWING</span></div>
  </div>
</body></html>"""

    return [
        {
            "id": "thumb",
            "filename": "00-thumb-1200x1200",
            "width": 1200,
            "height": 1200,
            "auto_height": False,
            "bleed_mode": "full_bleed",
            "html": thumb_html,
        },
        {
            "id": "cover",
            "filename": "01-cover-1920x1360",
            "width": 1920,
            "height": 1360,
            "auto_height": False,
            "bleed_mode": "full_bleed",
            "html": b1_html,
        },
        {
            "id": "strategy",
            "filename": "02-strategy-system-1920x1480",
            "width": 1920,
            "height": 1480,
            "auto_height": False,
            "bleed_mode": "full_bleed",
            "html": b2_html,
        },
        {
            "id": "desktop_full",
            "filename_prefix": "03-desktop-full-1920x",
            "width": 1920,
            "height": b3_initial_h,
            "auto_height": True,
            "min_height": b3_min_h,
            "max_height": b3_max_h,
            "padding_bottom": b3_pad_bottom,
            "bleed_mode": "full_bleed",
            "b3_mode": b3_mode,
            "html": b3_html,
        },
        {
            "id": "multiview",
            "filename_prefix": "04-multiview-mobile-1920x",
            "width": 1920,
            "height": b4_min_h,
            "auto_height": True,
            "min_height": b4_min_h,
            "max_height": b4_max_h,
            "padding_bottom": b4_pad_bottom,
            "bleed_mode": "full_bleed",
            "html": b4_html,
        },
        {
            "id": "closing",
            "filename": "05-closing-1920x660",
            "width": 1920,
            "height": 660,
            "auto_height": False,
            "bleed_mode": "full_bleed",
            "html": b5_html,
        },
    ]


def build_html_jobs(
    template: Template,
    *,
    inputs: Optional[Mapping[str, str]] = None,
    texts: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """HTML/HTML-bundle 템플릿의 보드 명세 리스트를 만든다."""
    clean_inputs = _validate_inputs(template, inputs or {})
    clean_texts = _merged_texts(template, texts)

    if template.html_template == "loud_cover":
        return [
            {
                "id": template.id,
                "filename": template.id,
                "width": template.width,
                "height": template.height,
                "auto_height": template.is_dynamic_height,
                "min_height": template.min_height,
                "max_height": template.max_height,
                "padding_bottom": template.padding_bottom,
                "bleed_mode": template.gate.get("bleed_mode", "full_bleed"),
                "html": build_loud_cover_html(
                    template, inputs=clean_inputs, texts=clean_texts
                ),
            }
        ]
    if template.html_template == "studio_banner":
        return [
            {
                "id": template.id,
                "filename": template.id,
                "width": template.width,
                "height": template.height,
                "auto_height": template.is_dynamic_height,
                "min_height": template.min_height,
                "max_height": template.max_height,
                "padding_bottom": template.padding_bottom,
                "bleed_mode": template.gate.get("bleed_mode", "full_bleed"),
                "safe_left_px": template.safe_left_px,
                "html": build_studio_banner_html(
                    template, inputs=clean_inputs, texts=clean_texts
                ),
            }
        ]
    if template.html_template == "storyboard_1920":
        return build_storyboard_boards(
            template, inputs=clean_inputs, texts=clean_texts
        )
    raise MockupError(f"알 수 없는 html_template: {template.html_template!r}")


def render_html_boards(
    template: Template,
    *,
    inputs: Optional[Mapping[str, str]] = None,
    texts: Optional[Mapping[str, Any]] = None,
    out_dir: Path,
    runner: Callable[..., Any] = _runner_default,
    log: Any = None,
) -> List[Dict[str, Any]]:
    """HTML 보드들을 Playwright(--render-html)로 렌더하고 dom_metrics를 받아온다."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    html_dir = out / "_html"
    html_dir.mkdir(parents=True, exist_ok=True)

    jobs = build_html_jobs(template, inputs=inputs, texts=texts)
    job_items: List[Dict[str, Any]] = []
    for item in jobs:
        stem = item.get("filename") or f"{item['filename_prefix']}pending"
        html_path = html_dir / f"{item['id']}.html"
        html_path.write_text(item["html"], encoding="utf-8")
        raw_png = out / f"{stem}.png"
        if raw_png.is_file():
            raw_png.unlink()
        job_items.append(
            {
                "id": item["id"],
                "html": str(html_path.resolve()),
                "out_dir": str(out.resolve()),
                "png": str(raw_png.resolve()),
                "filename": item.get("filename"),
                "filename_prefix": item.get("filename_prefix"),
                "width": int(item["width"]),
                "height": int(item["height"]),
                "auto_height": bool(item.get("auto_height", False)),
                "min_height": int(item.get("min_height", item["height"])),
                "max_height": int(item.get("max_height", item["height"])),
                "padding_bottom": int(item.get("padding_bottom", 76)),
                "safe_left_px": item.get("safe_left_px"),
                "bleed_mode": item.get("bleed_mode", "full_bleed"),
            }
        )

    job_path = html_dir / "render_job.json"
    result_path = html_dir / "render_result.json"
    if result_path.is_file():
        result_path.unlink()
    job_payload = {"boards": job_items, "result_path": str(result_path.resolve())}
    job_path.write_text(
        json.dumps(job_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    _call_cli(
        runner,
        [sys.executable, str(RENDER_SCRIPT), "--render-html", str(job_path)],
        "playwright html render",
        log=log,
    )
    if not result_path.is_file():
        raise MockupError(
            f"HTML 렌더 결과 파일이 없다: {result_path}"
        )
    try:
        rendered_data = json.loads(result_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MockupError(f"HTML 렌더 결과 JSON이 깨졌다: {exc}") from exc

    meta_by_id = {item["id"]: item for item in jobs}
    results: List[Dict[str, Any]] = []
    for entry in rendered_data.get("boards") or []:
        bid = entry["id"]
        png = Path(entry["png"])
        if not png.is_file():
            raise MockupError(f"HTML 렌더 PNG가 남지 않았다: {png}")
        results.append(
            {
                "id": bid,
                "png": png,
                "width": int(entry["width"]),
                "height": int(entry["height"]),
                "bleed_mode": meta_by_id.get(bid, {}).get("bleed_mode", "full_bleed"),
                "b3_mode": meta_by_id.get(bid, {}).get("b3_mode"),
                "dom_metrics": dict(entry.get("dom_metrics") or {}),
            }
        )
    if len(results) != len(jobs):
        raise MockupError(
            f"HTML 렌더 결과 수({len(results)})가 요청({len(jobs)})과 다르다"
        )
    return results


def _load_overview_font(size: int, *, bold: bool = False):
    from PIL import ImageFont

    candidates: Tuple[str, ...]
    if bold:
        candidates = (
            "/home/ubuntu/mindulle-design-system/figma-automation/assets/fonts/Pretendard-Bold.ttf",
            "/usr/share/fonts/truetype/nanum/NanumSquareB.ttf",
            "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        )
    else:
        candidates = (
            "/home/ubuntu/mindulle-design-system/figma-automation/assets/fonts/Pretendard-Medium.ttf",
            "/usr/share/fonts/truetype/nanum/NanumSquareR.ttf",
            "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        )
    for cand in candidates:
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def compose_work_overview(
    out_dir: Path,
    *,
    title: str,
    rendered_paths: Sequence[Path],
    filename: str = "00-work-overview.png",
) -> Path:
    """1:1 커버 + 297×297 그리드 시뮬레이션 + 1920px 5단 보드 오버뷰 시트를 만든다."""
    from PIL import Image, ImageDraw

    if len(rendered_paths) < 2:
        raise MockupError("오버뷰를 만들려면 최소 2장 이상의 보드가 필요하다")
    f_bold = _load_overview_font(22, bold=True)
    f_med = _load_overview_font(14, bold=False)

    with Image.open(rendered_paths[0]) as thumb_raw:
        thumb = thumb_raw.convert("RGB")
    boards: List[Image.Image] = []
    for path in rendered_paths[1:]:
        with Image.open(path) as bim:
            boards.append(bim.convert("RGB"))

    lw, mw, rw, pad = 460, 520, 480, 26
    mid_indices = [idx for idx in range(len(boards)) if idx != 2]
    mid_ims = [
        boards[idx].resize(
            (mw, max(1, round(boards[idx].height * mw / boards[idx].width))),
            Image.Resampling.LANCZOS,
        )
        for idx in mid_indices
    ]
    if len(boards) > 2:
        right_im = boards[2].resize(
            (rw, max(1, round(boards[2].height * rw / boards[2].width))),
            Image.Resampling.LANCZOS,
        )
    else:
        right_im = Image.new("RGB", (rw, 100), (242, 237, 229))

    mid_h = sum(im.height for im in mid_ims) + 14 * max(0, len(mid_ims) - 1)
    cw = pad * 4 + lw + mw + rw
    ch = max(mid_h, right_im.height, lw + 380) + 110 + pad
    ch += ch % 2
    ov = Image.new("RGB", (cw, ch), (242, 237, 229))
    dr = ImageDraw.Draw(ov)
    dr.text((pad, 24), f"{title} — 1:1 커버 + 1920px 멀티보드 패키지", fill=(28, 26, 24), font=f_bold)
    dr.text(
        (pad, 56),
        "좌측: 1:1 풀블리드 썸네일(1200×1200) & 297×297 그리드 프리뷰 / 중앙·우측: 1920px 세로 스토리보드",
        fill=(100, 92, 84),
        font=f_med,
    )
    y0 = 100
    ov.paste(thumb.resize((lw, lw), Image.Resampling.LANCZOS), (pad, y0))
    sim_y = y0 + lw + 28
    dr.rectangle([pad, sim_y, pad + 336, sim_y + 370], fill=(255, 255, 255), outline=(215, 208, 200), width=1)
    ov.paste(thumb.resize((297, 297), Image.Resampling.LANCZOS), (pad + 19, sim_y + 16))
    short_title = title.split("—")[0].strip()[:26]
    dr.text((pad + 19, sim_y + 324), f"{short_title} (297×297)", fill=(32, 30, 28), font=f_med)

    cy = y0
    mx = pad * 2 + lw
    for im in mid_ims:
        ov.paste(im, (mx, cy))
        cy += im.height + 14
    ov.paste(right_im, (pad * 3 + lw + mw, y0))

    ov_path = Path(out_dir) / filename
    ov.save(ov_path, "PNG")
    return ov_path


def _package_html(
    template: Template,
    *,
    inputs: Optional[Mapping[str, str]],
    texts: Optional[Mapping[str, Any]],
    out_dir: Path,
    photocraft: str,
    runner: Callable[..., Any],
    log: Any,
) -> Dict[str, Any]:
    out = Path(out_dir)
    rendered_boards = render_html_boards(
        template, inputs=inputs, texts=texts, out_dir=out, runner=runner, log=log
    )

    if template.engine == "html":
        board = rendered_boards[0]
        png = board["png"]
        board_gate = {
            **template.gate,
            "width": board["width"],
            "height": board["height"],
            "bleed_mode": board.get("bleed_mode", template.gate.get("bleed_mode", "full_bleed")),
        }
        gate = gate_or_raise(png, board_gate, dom_metrics=board["dom_metrics"])
        produced = _maybe_postprocess(
            png, template.extras, photocraft=photocraft, runner=runner, log=log
        )
        files = {"png": png, **produced}
        manifest = {
            "template": template.id,
            "title": template.title,
            "engine": template.engine,
            "canvas": [board["width"], board["height"]],
            "paths": {name: str(path.resolve()) for name, path in files.items()},
            "sizes": {},
            "attempts": [],
            "gate": gate,
            "dom_metrics": board["dom_metrics"],
            "files": {
                name: {
                    "path": str(path),
                    "bytes": path.stat().st_size,
                    "sha256": _sha256(path),
                }
                for name, path in files.items()
            },
            "inputs": {
                name: str(Path(path).resolve()) for name, path in (inputs or {}).items()
            },
            "texts": dict(texts or {}),
        }
        manifest_path = out / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        manifest["manifest"] = str(manifest_path)
        return manifest

    # html_bundle (storyboard_1920)
    webp_extras = [e for e in template.extras if e.get("kind") == "webp"]
    overview_extra = next(
        (e for e in template.extras if e.get("kind") == "work_overview"), None
    )
    board_records: Dict[str, Dict[str, Any]] = {}
    files: Dict[str, Path] = {}
    board_pngs: List[Path] = []
    for board in rendered_boards:
        bid = board["id"]
        png = board["png"]
        board_pngs.append(png)
        board_gate = {
            **template.gate,
            "width": board["width"],
            "height": board["height"],
            "bleed_mode": board.get("bleed_mode", "full_bleed"),
            "min_content": 0.02 if board["height"] <= 300 else template.gate.get("min_content", 0.05),
        }
        gate = gate_or_raise(png, board_gate, dom_metrics=board["dom_metrics"])
        produced = _maybe_postprocess(
            png, webp_extras, photocraft=photocraft, runner=runner, log=log
        )
        files[f"{bid}_png"] = png
        if "webp" in produced:
            files[f"{bid}_webp"] = produced["webp"]
        record: Dict[str, Any] = {
            "id": bid,
            "canvas": [board["width"], board["height"]],
            "png": str(png.resolve()),
            "webp": str(produced["webp"].resolve()) if "webp" in produced else None,
            "gate": gate,
            "dom_metrics": board["dom_metrics"],
        }
        if board.get("b3_mode"):
            record["mode"] = board["b3_mode"]
        board_records[bid] = record

    if overview_extra is not None:
        from PIL import Image

        merged = _merged_texts(template, texts)
        ov_title = str(merged.get("brand_ko") or merged.get("brand_en") or template.title)
        ov_path = compose_work_overview(
            out,
            title=ov_title,
            rendered_paths=board_pngs,
            filename=str(overview_extra.get("filename", "00-work-overview.png")),
        )
        with Image.open(ov_path) as oim:
            ov_w, ov_h = oim.size
        ov_gate = {
            "width": ov_w,
            "height": ov_h,
            "bleed_mode": "full_bleed",
            "min_bytes": 5000,
            "min_stddev": 8.0,
            "min_colors": 16,
            "min_content": 0.02,
            "max_content": 0.995,
            "min_edge_stddev": 0.0,
        }
        gate_or_raise(ov_path, ov_gate)
        files["overview"] = ov_path

    # 대표 png/thumb 키도 함께 채워 단일-보드 소비자 호환성을 유지한다
    files["png"] = board_pngs[0]
    manifest = {
        "template": template.id,
        "title": template.title,
        "engine": template.engine,
        "canvas": [template.width, template.min_height],
        "boards": board_records,
        "paths": {name: str(path.resolve()) for name, path in files.items()},
        "sizes": {},
        "attempts": [],
        "gate": {
            "ok": all(rec["gate"]["ok"] for rec in board_records.values()),
            "boards": {bid: rec["gate"] for bid, rec in board_records.items()},
        },
        "files": {
            name: {
                "path": str(path),
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
            for name, path in files.items()
        },
        "inputs": {
            name: str(Path(path).resolve()) for name, path in (inputs or {}).items()
        },
        "texts": dict(texts or {}),
    }
    manifest_path = out / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    manifest["manifest"] = str(manifest_path)
    return manifest


def package(
    template_id: str,
    *,
    inputs: Optional[Mapping[str, str]] = None,
    texts: Optional[Mapping[str, Any]] = None,
    out_dir: Path,
    designcraft: Optional[str] = None,
    photocraft: Optional[str] = None,
    runner: Callable[..., Any] = _runner_default,
    log: Any = None,
    template_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """템플릿 하나를 렌더·검증·포장한다. 게이트 실패면 `MockupGateError`."""
    template = load_template(template_id, template_dir)
    designcraft = designcraft or os.environ.get("DESIGNCRAFT_BIN", DEFAULT_DESIGNCRAFT)
    photocraft = photocraft or os.environ.get("PHOTOCRAFT_BIN", DEFAULT_PHOTOCRAFT)

    if template.engine in ("html", "html_bundle"):
        return _package_html(
            template,
            inputs=inputs,
            texts=texts,
            out_dir=Path(out_dir),
            photocraft=photocraft,
            runner=runner,
            log=log,
        )

    rendered = render_board(
        template,
        texts=texts,
        inputs=inputs,
        out_dir=Path(out_dir),
        designcraft=designcraft,
        runner=runner,
        log=log,
    )
    png = rendered["png"]
    gate = gate_or_raise(png, template.gate)

    produced = _maybe_postprocess(
        png, template.extras, photocraft=photocraft, runner=runner, log=log
    )
    print_spec = _print_spec(
        template,
        template.extras,
        designcraft=designcraft,
        doc=rendered["doc"],
        runner=runner,
        log=log,
    )
    if print_spec is not None:
        spec_path = Path(out_dir) / "print_spec.json"
        spec_path.write_text(
            json.dumps(print_spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        produced["print_spec"] = spec_path
        failed = [check for check in print_spec["checks"] if check["status"] == "fail"]
        if failed:
            raise MockupGateError(
                "인쇄 게이트 실패: "
                + ", ".join(f"{check['name']}={check['detail']}" for check in failed),
                {"print_spec": print_spec, "gate": gate},
            )

    files = {"png": png, **produced}
    manifest = {
        "template": template.id,
        "title": template.title,
        "canvas": [template.width, template.height],
        "paths": {name: str(path.resolve()) for name, path in files.items()},
        "sizes": rendered["sizes"],
        "attempts": rendered["attempts"],
        "gate": gate,
        "files": {
            name: {
                "path": str(path),
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
            for name, path in files.items()
        },
        "inputs": {
            name: str(Path(path).resolve()) for name, path in (inputs or {}).items()
        },
        "texts": dict(texts or {}),
    }
    if print_spec is not None:
        manifest["print_spec"] = print_spec
    manifest_path = Path(out_dir) / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    manifest["manifest"] = str(manifest_path)
    return manifest
