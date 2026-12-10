"""wireframes — 저해상도 흑백 뼈대 3안 + 결정론 게이트 (mindulle/sonagi-graph#161, P1).

`entry_pack`의 **렌더 전 브레이크**다. 스킨·카피·이미지를 입히기 전에 서로 다른
구조 아키타입 3개를 1200×900 흑백 SVG로 보여주고, 사람이 1~3개를 고른다. 고른
아키타입 밖으로 후속 변주가 새지 않도록 `variants` 단계가 `spec.layouts`를 좁힌다.

원칙(설계 정본 `docs/genres/reference-first-routine.md`·PR C):
- 순수 문자열 SVG만 만든다. PIL도 subprocess도 쓰지 않는다(`graphs/**` 가드레일).
- 팔레트는 `#111111`·`#9a9a9a`·`#d8d8d8`·`#ffffff` 4값뿐이다.
- `<image>`·그라디언트·필터·외부 폰트·실제 브리프 문장을 넣지 않는다.
- 같은 입력이면 같은 바이트가 나온다(타임스탬프·난수 없음).

사용::

    from graphs.adapters import wireframes

    options = wireframes.plan_skeletons(brief, {"fidelity": "wireframe"})
    paths = [write(render_skeleton(option)) for option in options]
    gate = wireframes.verify_skeletons(paths)      # {"ok": ..., "checks": [...]}
    digest = wireframes.skeleton_digest(paths)     # HITL 승인 지문
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from graphs.profiles import diversity as diversity_module

#: 흑백 뼈대 전용 4색. 이 목록 밖의 hex는 게이트가 거부한다.
PALETTE: Tuple[str, ...] = ("#111111", "#9a9a9a", "#d8d8d8", "#ffffff")

#: 허용 구조 라벨. 실제 브리프 문장이 `<text>`로 새는 것을 막는다.
LABEL_ALLOWLIST: frozenset[str] = frozenset(
    {
        "HERO",
        "HEADLINE",
        "KICKER",
        "NAV",
        "BODY",
        "VISUAL",
        "IMAGE",
        "GRID",
        "PROOF",
        "CTA",
        "FOOTER",
        "SIDEBAR",
        "LOGO",
        "CAPTION",
        "BUTTON",
        "FORM",
        "LIST",
        "TEXT",
    }
)

#: 구조 시그니처 IoU 임계값. 이 값 이상 겹치면 같은 골격으로 본다.
IOU_THRESHOLD = 0.55
#: 시그니처 격자(열 × 행). 정규화 좌표를 거친 셀 점유 벡터로 바꾼다.
GRID_COLS = 16
GRID_ROWS = 12

#: 구조 시그니처의 기본 캔버스 크기.
DEFAULT_WIDTH = 1200
DEFAULT_HEIGHT = 900


class WireframeGateError(RuntimeError):
    """3개의 서로 다른 유효 뼈대를 확보하지 못했을 때(조용히 2개로 진행 금지)."""


# ---------------------------------------------------------------------------
# 골격 카탈로그 — 정규화(0..1) 블록. tone은 PALETTE 인덱스 이름이다.
# ---------------------------------------------------------------------------
#: (x, y, w, h, label, tone) — x/y는 좌상단, w/h는 폭·높이(정규화).
Block = Tuple[float, float, float, float, str, str]

_LAYOUTS: Dict[str, Tuple[Block, ...]] = {
    # 포스터형: 큰 단일 히어로 아래 카드 스택 + CTA + 푸터
    "poster-hero": (
        (0.06, 0.05, 0.88, 0.06, "NAV", "mid"),
        (0.06, 0.15, 0.88, 0.32, "HERO", "light"),
        (0.06, 0.51, 0.27, 0.16, "GRID", "light"),
        (0.365, 0.51, 0.27, 0.16, "GRID", "light"),
        (0.67, 0.51, 0.27, 0.16, "GRID", "light"),
        (0.06, 0.71, 0.55, 0.10, "PROOF", "paper"),
        (0.65, 0.71, 0.29, 0.10, "CTA", "mid"),
        (0.06, 0.87, 0.88, 0.06, "FOOTER", "mid"),
    ),
    # 편집 분할: 50:50 텍스트/비주얼, 좌측 텍스트 스택
    "editorial-split": (
        (0.06, 0.05, 0.88, 0.05, "NAV", "mid"),
        (0.06, 0.16, 0.40, 0.20, "HEADLINE", "light"),
        (0.06, 0.38, 0.40, 0.20, "BODY", "paper"),
        (0.06, 0.60, 0.40, 0.08, "CTA", "mid"),
        (0.50, 0.16, 0.44, 0.68, "VISUAL", "light"),
        (0.06, 0.88, 0.88, 0.05, "FOOTER", "mid"),
    ),
    # 매거진 그리드: 비대칭 벤토(큰 히어로 + 2단 사이드 + 3분할 행)
    "magazine-grid": (
        (0.06, 0.05, 0.88, 0.05, "NAV", "mid"),
        (0.06, 0.13, 0.54, 0.34, "HERO", "light"),
        (0.62, 0.13, 0.32, 0.16, "VISUAL", "mid"),
        (0.62, 0.31, 0.32, 0.16, "PROOF", "paper"),
        (0.06, 0.49, 0.26, 0.30, "GRID", "light"),
        (0.34, 0.49, 0.26, 0.30, "GRID", "light"),
        (0.62, 0.49, 0.32, 0.30, "BODY", "paper"),
        (0.06, 0.81, 0.60, 0.08, "CTA", "mid"),
        (0.68, 0.81, 0.26, 0.08, "LIST", "light"),
        (0.06, 0.91, 0.88, 0.04, "FOOTER", "mid"),
    ),
    # 편집 오버랩: 큰 비주얼 위에 좌측 표면 카드가 겹치는 4번째 폴백
    "editorial-overlap": (
        (0.06, 0.05, 0.88, 0.05, "NAV", "mid"),
        (0.30, 0.12, 0.64, 0.56, "VISUAL", "light"),
        (0.06, 0.22, 0.34, 0.34, "BODY", "paper"),
        (0.30, 0.70, 0.30, 0.16, "GRID", "light"),
        (0.64, 0.70, 0.30, 0.16, "PROOF", "paper"),
        (0.06, 0.88, 0.88, 0.05, "FOOTER", "mid"),
    ),
}

#: 계획 우선순위(정본 순서). 앞 3개가 기본 3안이고 마지막이 IoU 충돌 폴백이다.
#: composition은 `graphs/profiles/web.py`의 정본 layout 키와 1:1이다.
SKELETONS: Tuple[Dict[str, str], ...] = (
    {
        "skeleton": "poster-hero",
        "archetype": diversity_module.ARCHETYPE_PEDESTAL,
        "composition": "poster-cards",
        "label": "포스터 히어로",
    },
    {
        "skeleton": "editorial-split",
        "archetype": diversity_module.ARCHETYPE_ASYMMETRIC_SPLIT,
        "composition": "split-framed",
        "label": "에디토리얼 스플릿",
    },
    {
        "skeleton": "magazine-grid",
        "archetype": diversity_module.ARCHETYPE_BENTO,
        "composition": "magazine-grid",
        "label": "매거진 그리드",
    },
    {
        "skeleton": "editorial-overlap",
        "archetype": diversity_module.ARCHETYPE_EDITORIAL_OVERLAP,
        "composition": "editorial-overlap",
        "label": "에디토리얼 오버랩",
    },
)

_BY_SKELETON: Dict[str, Dict[str, str]] = {row["skeleton"]: row for row in SKELETONS}
_BY_ARCHETYPE: Dict[str, Dict[str, str]] = {row["archetype"]: row for row in SKELETONS}
#: 이름으로 바로 찾는 공개 매핑(카탈로그 `SKELETONS`는 순서를 유지한다).
SKELETONS_BY_NAME: Dict[str, Dict[str, str]] = _BY_SKELETON


# ---------------------------------------------------------------------------
# 계획
# ---------------------------------------------------------------------------


def _composition_pool(spec: Mapping[str, Any]) -> List[str]:
    """탐색 풀. `explore_compositions`가 3개 미만이면 기본 풀에서 보충한다."""
    from graphs.profiles.web import DEFAULT_COMPOSITIONS

    explore = spec.get("explore_compositions")
    if isinstance(explore, (list, tuple)) and explore:
        pool = [str(item) for item in explore if str(item).strip()]
    else:
        pool = list(DEFAULT_COMPOSITIONS)
    if len(pool) < 3:
        for composition in DEFAULT_COMPOSITIONS:
            if composition not in pool:
                pool.append(composition)
            if len(pool) >= 3:
                break
    return pool


def _signature(blocks: Iterable[Sequence[Any]]) -> frozenset:
    """블록 목록 → 정규화 **블록 bbox 지문** 집합(구조 시그니처).

    각 블록의 (좌, 상, 우, 하)를 격자 단위로 양자화한 튜플의 집합이다. 모든
    뼈대가 캔버스를 넓게 덮으므로 점유 *면적* IoU는 항상 높다. 반면 같은 위치·
    같은 크기의 블록이 몇 개나 겹치는지는 "같은 골격인가"를 직접 가른다. 구조가
    다른 아키타입은 NAV·FOOTER 같은 공통 띠만 공유해 IoU가 낮고, 복제한 골격은
    1.0에 가깝다.
    """
    cells = set()
    for x, y, w, h, *_rest in blocks:
        if w >= 0.98 and h >= 0.98:
            continue  # 배경은 시그니처에서 뺀다
        cells.add(
            (
                round(x * GRID_COLS),
                round(y * GRID_ROWS),
                round((x + w) * GRID_COLS),
                round((y + h) * GRID_ROWS),
            )
        )
    return frozenset(cells)


def _iou(a: frozenset, b: frozenset) -> float:
    if not a and not b:
        return 1.0
    union = a | b
    if not union:
        return 1.0
    return len(a & b) / len(union)


def _skeleton_signature(skeleton: str) -> frozenset:
    return _signature(_LAYOUTS.get(skeleton, ()))


def _option(entry: Mapping[str, str], index: int) -> Dict[str, Any]:
    skeleton = entry["skeleton"]
    return {
        "id": f"wf-{skeleton}",
        "index": index,
        "skeleton": skeleton,
        "archetype": entry["archetype"],
        "composition": entry["composition"],
        "label": entry["label"],
        "blocks": [
            {"x": x, "y": y, "w": w, "h": h, "label": label, "tone": tone}
            for x, y, w, h, label, tone in _LAYOUTS[skeleton]
        ],
    }


def _resolve_collisions(
    chosen: List[Dict[str, str]], limit: int
) -> List[Dict[str, str]]:
    """IoU가 임계값 이상인 쌍을 미사용 골격(폴백 우선)으로 바꾼다."""
    chosen = list(chosen)
    used = {row["skeleton"] for row in chosen}
    for _ in range(8):
        worst: Tuple[int, int, float] | None = None
        for i in range(len(chosen)):
            for j in range(i + 1, len(chosen)):
                sig_i = _skeleton_signature(chosen[i]["skeleton"])
                sig_j = _skeleton_signature(chosen[j]["skeleton"])
                overlap = _iou(sig_i, sig_j)
                if overlap >= IOU_THRESHOLD and (worst is None or overlap > worst[2]):
                    worst = (i, j, overlap)
        if worst is None:
            return chosen[:limit]
        replace_at = worst[1]
        replacement = next(
            (row for row in reversed(SKELETONS) if row["skeleton"] not in used),
            None,
        )
        if replacement is None:
            break
        used.discard(chosen[replace_at]["skeleton"])
        chosen[replace_at] = replacement
        used.add(replacement["skeleton"])
    if len(chosen) < limit:
        raise WireframeGateError(
            f"서로 다른 뼈대 {limit}개를 확보하지 못했다(현재 {len(chosen)}개)"
        )
    for i in range(len(chosen)):
        for j in range(i + 1, len(chosen)):
            if (
                _iou(
                    _skeleton_signature(chosen[i]["skeleton"]),
                    _skeleton_signature(chosen[j]["skeleton"]),
                )
                >= IOU_THRESHOLD
            ):
                raise WireframeGateError(
                    "뼈대 구조 시그니처가 겹친다: "
                    f"{chosen[i]['skeleton']} ≈ {chosen[j]['skeleton']}"
                )
    return chosen[:limit]


def plan_skeletons(
    brief: str,
    spec: Mapping[str, Any] | None = None,
    limit: int = 3,
) -> List[Dict[str, Any]]:
    """서로 다른 구조 아키타입 `limit`개를 고른다(결정론, 네트워크 없음).

    `spec.explore_compositions`가 있으면 그 풀을 존중하고, 3개 미만이면
    `DEFAULT_COMPOSITIONS`에서 보충한다. 구조 선택의 최종 결정은 이 카탈로그이며
    LLM 방향 텍스트는 라벨로만 쓴다(전부 중앙 카드로 수렴하는 것을 막는다).
    """
    from graphs.profiles.web import assign_distinct_compositions

    spec = dict(spec or {})
    try:
        limit = max(1, min(int(limit), len(SKELETONS)))
    except (TypeError, ValueError):
        limit = 3

    pool = _composition_pool(spec)
    rows = assign_distinct_compositions(
        [
            {"title": f"wf-{index}", "composition": comp}
            for index, comp in enumerate(pool)
        ],
        spec.get("explore_compositions"),
    )
    pool_archetypes: List[str] = []
    for row in rows:
        archetype = diversity_module.layout_archetype(row.get("composition"))
        if archetype and archetype not in pool_archetypes:
            pool_archetypes.append(archetype)

    allowed = set(pool_archetypes)
    explore = spec.get("explore_compositions")
    if isinstance(explore, (list, tuple)) and explore:
        chosen = [row for row in SKELETONS if row["archetype"] in allowed]
        # 풀에 없는 구조도 3안을 채우기 위해 카탈로그 순서로 보충한다.
        if len(chosen) < limit:
            for row in SKELETONS:
                if row not in chosen:
                    chosen.append(row)
                if len(chosen) >= limit:
                    break
    else:
        # 탐색 풀이 없으면 기본 카탈로그 3안(포스터·스플릿·매거진)을 쓴다.
        chosen = list(SKELETONS)
    if len(chosen) < limit:
        raise WireframeGateError(
            f"계획 가능한 뼈대가 {len(chosen)}개뿐이다(필요 {limit}개)"
        )

    chosen = _resolve_collisions(chosen[:limit], limit)
    return [_option(row, index + 1) for index, row in enumerate(chosen)]


# ---------------------------------------------------------------------------
# 렌더 — 순수 문자열 SVG
# ---------------------------------------------------------------------------


def _hex(tone: str) -> str:
    return {
        "ink": PALETTE[0],
        "mid": PALETTE[1],
        "light": PALETTE[2],
        "paper": PALETTE[3],
    }.get(str(tone), PALETTE[3])


def render_skeleton(
    option: Mapping[str, Any],
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
) -> str:
    """옵션 하나를 1200×900 흑백 SVG 문자열로 렌더한다(결정론).

    블록 사각형과 1px 괘선, 허용 구조 라벨만 쓴다. `<image>`·그라디언트·필터·
    외부 폰트·실제 브리프 문장은 넣지 않는다.
    """
    width = int(width)
    height = int(height)
    blocks = list(option.get("blocks") or [])
    if not blocks:
        blocks = [
            {"x": x, "y": y, "w": w, "h": h, "label": label, "tone": tone}
            for x, y, w, h, label, tone in _LAYOUTS.get(option.get("skeleton"), ())
        ]

    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="{PALETTE[3]}"/>',
    ]
    for block in blocks:
        x = int(round(float(block["x"]) * width))
        y = int(round(float(block["y"]) * height))
        w = int(round(float(block["w"]) * width))
        h = int(round(float(block["h"]) * height))
        fill = _hex(block.get("tone", "light"))
        parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" '
            f'fill="{fill}" stroke="{PALETTE[0]}" stroke-width="1"/>'
        )
        label = str(block.get("label") or "").strip().upper()
        if label:
            parts.append(
                f'<text x="{x + 12}" y="{y + 24}" font-size="18" '
                f'fill="{PALETTE[0]}">{label}</text>'
            )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------------------
# 게이트 — 검증·지문
# ---------------------------------------------------------------------------

_HEX_RE = re.compile(r"#[0-9a-fA-F]{3,6}\b")
_FORBIDDEN_RE = re.compile(
    r"<(?:image|linearGradient|radialGradient|filter|font)\b|@font-face|url\(",
    re.IGNORECASE,
)


def _parse_svg(path: Path) -> Dict[str, Any]:
    root = ET.parse(path).getroot()
    width = int(float(root.get("width") or 0))
    height = int(float(root.get("height") or 0))
    rects: List[Tuple[float, float, float, float]] = []
    texts: List[str] = []
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "rect":
            rects.append(
                (
                    float(element.get("x") or 0),
                    float(element.get("y") or 0),
                    float(element.get("width") or 0),
                    float(element.get("height") or 0),
                )
            )
        elif tag == "text":
            label = "".join(element.itertext()).strip()
            if label:
                texts.append(label)
    return {
        "width": width,
        "height": height,
        "rects": rects,
        "texts": texts,
        "source": path.read_text(encoding="utf-8"),
    }


def _rect_signature(
    rects: Sequence[Tuple[float, float, float, float]],
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
) -> frozenset:
    """절대 좌표 rect → 정규화 경계 시그니처."""
    normalized = [
        (x / width, y / height, w / width, h / height) for x, y, w, h in rects
    ]
    return _signature(normalized)


def verify_skeletons(paths: Sequence[Any]) -> Dict[str, Any]:
    """3개 뼈대의 크기·색·금지 요소·라벨·구조 상이성을 검사한다.

    예외 대신 `{"ok": bool, "checks": [...]}`를 돌려준다. 3개를 채우지 못하면
    `WireframeGateError`로 멈추는 것은 호출자(`gate_or_raise`)의 몫이다.
    """
    resolved = [Path(path) for path in paths]
    checks: List[Dict[str, Any]] = []

    def add(check_id: str, ok: bool, detail: str) -> None:
        checks.append({"id": check_id, "ok": bool(ok), "detail": detail})

    if len(resolved) != 3 or not all(path.is_file() for path in resolved):
        add(
            "count",
            False,
            f"정확히 3개의 뼈대 파일이 필요하다(현재 {len(resolved)}개, "
            f"누락 {sum(1 for p in resolved if not p.is_file())}개)",
        )
        return {"ok": False, "checks": checks, "count": len(resolved), "iou": {}}
    add("count", True, "3개")

    try:
        parsed = [_parse_svg(path) for path in resolved]
    except (OSError, ET.ParseError, ValueError) as exc:
        add("parse", False, f"SVG 파싱 실패: {str(exc)[:120]}")
        return {"ok": False, "checks": checks, "count": len(resolved), "iou": {}}
    add("parse", True, "SVG 파싱")

    sizes = [(row["width"], row["height"]) for row in parsed]
    size_ok = all(size == (DEFAULT_WIDTH, DEFAULT_HEIGHT) for size in sizes)
    add(
        "dimensions",
        size_ok,
        f"각 {DEFAULT_WIDTH}×{DEFAULT_HEIGHT} 필요: {sizes}",
    )

    palette = {value.lower() for value in PALETTE}
    found_colors = set()
    for row in parsed:
        found_colors.update(match.lower() for match in _HEX_RE.findall(row["source"]))
    unknown = sorted(found_colors - palette)
    add(
        "palette",
        not unknown,
        "허용 4색만 사용" if not unknown else f"허용 밖 색: {', '.join(unknown)}",
    )

    forbidden = [
        f"{path.name}:{match.group(0)}"
        for path, row in zip(resolved, parsed)
        for match in _FORBIDDEN_RE.finditer(row["source"])
    ]
    add(
        "forbidden_elements",
        not forbidden,
        "금지 요소 없음" if not forbidden else f"금지 요소: {', '.join(forbidden)}",
    )

    leaked = [
        f"{path.name}: {text!r}"
        for path, row in zip(resolved, parsed)
        for text in row["texts"]
        if text.upper() not in LABEL_ALLOWLIST
    ]
    add(
        "labels",
        not leaked,
        "구조 라벨만 사용" if not leaked else f"허용 밖 텍스트: {', '.join(leaked)}",
    )

    signatures = [
        _rect_signature(row["rects"], row["width"], row["height"]) for row in parsed
    ]
    iou: Dict[str, float] = {}
    collisions: List[str] = []
    for i in range(len(signatures)):
        for j in range(i + 1, len(signatures)):
            value = round(_iou(signatures[i], signatures[j]), 4)
            key = f"{i}-{j}"
            iou[key] = value
            if value >= IOU_THRESHOLD:
                collisions.append(f"{resolved[i].name} ≈ {resolved[j].name} ({value})")
    add(
        "distinct",
        not collisions,
        (
            f"구조 시그니처 상이(IoU < {IOU_THRESHOLD})"
            if not collisions
            else f"구조 시그니처 충돌: {', '.join(collisions)}"
        ),
    )

    return {
        "ok": all(check["ok"] for check in checks),
        "checks": checks,
        "count": len(resolved),
        "iou": iou,
    }


def gate_or_raise(paths: Sequence[Any]) -> Dict[str, Any]:
    """`verify_skeletons`를 돌리고 실패하면 `WireframeGateError`로 멈춘다."""
    result = verify_skeletons(paths)
    if not result["ok"]:
        reasons = "; ".join(
            check["detail"] for check in result["checks"] if not check["ok"]
        )
        raise WireframeGateError(f"뼈대 게이트 실패: {reasons}")
    return result


def skeleton_digest(paths: Sequence[Any]) -> str:
    """HITL 승인에 묶을 결정론 SHA-256(파일명이 아니라 바이트 기준)."""
    digest = hashlib.sha256()
    for path in paths:
        data = Path(path).read_bytes()
        digest.update(f"{len(data)}\n".encode("utf-8"))
        digest.update(data)
    return digest.hexdigest()


__all__ = [
    "DEFAULT_HEIGHT",
    "DEFAULT_WIDTH",
    "GRID_COLS",
    "GRID_ROWS",
    "IOU_THRESHOLD",
    "LABEL_ALLOWLIST",
    "PALETTE",
    "SKELETONS",
    "SKELETONS_BY_NAME",
    "WireframeGateError",
    "gate_or_raise",
    "plan_skeletons",
    "render_skeleton",
    "skeleton_digest",
    "verify_skeletons",
]
