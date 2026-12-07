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
import json
import os
import re
import shutil
from dataclasses import dataclass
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

DEFAULT_DESIGNCRAFT = "designcraft-cli"
DEFAULT_PHOTOCRAFT = "photocraft-cli"

#: 텍스트가 프레임을 넘칠 때 줄일 비율과 반복 상한. 4회면 0.85^4 ≈ 0.52까지 줄어든다.
FIT_STEP = 0.85
FIT_ATTEMPTS = 4

#: 게이트 기본값. 템플릿 JSON의 `gate`가 이 값을 덮어쓴다.
DEFAULT_GATE: Dict[str, Any] = {
    "min_bytes": 4000,
    "min_stddev": 8.0,
    "min_colors": 16,
    "min_content": 0.05,
    "max_content": 0.95,
    "border_bg_ratio": 0.9,
    "corner_tolerance": 6,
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
    canvas: Dict[str, int]
    swatches: Dict[str, str]
    text_styles: Dict[str, Dict[str, Any]]
    defaults: Dict[str, Any]
    layout: List[Dict[str, Any]]
    extras: List[Dict[str, Any]]
    gate: Dict[str, Any]
    source: Path

    @property
    def width(self) -> int:
        return int(self.canvas["width"])

    @property
    def height(self) -> int:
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

    canvas = data["canvas"]
    for side in ("width", "height"):
        if not isinstance(canvas.get(side), int) or canvas[side] <= 0:
            raise MockupError(
                f"템플릿 {data['id']}: canvas.{side}는 양의 정수여야 한다"
            )
        if canvas[side] % 2:
            raise MockupError(
                f"템플릿 {data['id']}: canvas.{side}가 홀수다 — scale 1 export가 1px 어긋난다"
            )

    for style_name, style in data["text_styles"].items():
        for field in ("family", "size", "fill"):
            if field not in style:
                raise MockupError(
                    f"템플릿 {data['id']}: text_styles.{style_name}에 {field}가 없다"
                )
        if style["fill"] not in data["swatches"]:
            raise MockupError(
                f"템플릿 {data['id']}: text_styles.{style_name}.fill="
                f"{style['fill']} 스와치가 정의되지 않았다"
            )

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
                caption_style = caption.get("style") if isinstance(caption, dict) else None
                if caption_style not in data["text_styles"]:
                    raise MockupError(
                        f"템플릿 {data['id']}: layout[{index}] caption.style="
                        f"{caption_style!r}가 없다"
                    )

    gate = {**DEFAULT_GATE, **(data.get("gate") or {})}
    gate["width"] = int(data["canvas"]["width"])
    gate["height"] = int(data["canvas"]["height"])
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

    return {
        "width": width,
        "height": height,
        "mode": image.mode,
        "colors": colors,
        "stddev": round(float(stddev), 3),
        "background": list(background),
        "content_ratio": round(float(content), 4),
        "border_ratio": round(float(border_content / border_total), 4),
    }


def verify_png(path: Path, gate: Mapping[str, Any]) -> Dict[str, Any]:
    """정확한 크기·비-blank·테두리 여백·용량을 확인한다. 실패는 예외가 아니라 값으로."""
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

    size = path.stat().st_size
    check("bytes", size >= int(gate.get("min_bytes", 1)), size)

    try:
        stats = pixel_stats(path, corner_tolerance=int(gate.get("corner_tolerance", 6)))
    except Exception as exc:  # noqa: BLE001 - 손상 파일은 게이트 실패로 보고한다
        check("decodable", False, str(exc))
        return {"ok": False, "checks": checks, "stats": {}}

    check(
        "dimensions",
        (stats["width"], stats["height"]) == (int(gate["width"]), int(gate["height"])),
        [stats["width"], stats["height"]],
    )
    check(
        "stddev", stats["stddev"] >= float(gate.get("min_stddev", 0.0)), stats["stddev"]
    )
    check("colors", stats["colors"] >= int(gate.get("min_colors", 1)), stats["colors"])
    check(
        "content_ratio",
        float(gate.get("min_content", 0.0))
        <= stats["content_ratio"]
        <= float(gate.get("max_content", 1.0)),
        stats["content_ratio"],
    )
    check(
        "clean_border",
        stats["border_ratio"] <= 1.0 - float(gate.get("border_bg_ratio", 0.0)),
        stats["border_ratio"],
    )
    return {"ok": all(item["ok"] for item in checks), "checks": checks, "stats": stats}


def gate_or_raise(path: Path, gate: Mapping[str, Any]) -> Dict[str, Any]:
    result = verify_png(path, gate)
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
