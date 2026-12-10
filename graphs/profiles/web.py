"""web profile — 콘테스트 제출용 웹/포스터 엔트리 (기존 entry_pack 동작).

`graphs/entry_pack_graph.py`에서 옮겨 온 계획·렌더·포장·목업을 그대로 담는다.
동작 변경이 목적이 아니므로 변주 id·파일 이름·meta 구조는 이전과 같다.

- `plan`  : 방향 × 스타일 × 브레이크포인트 × 테마 → 후보 (시드 고정)
- `render`: `render_recipe.py` 호출 (결정론 렌더)
- `pack`  : PNG·JPG·meta.json·entry.md
- `mockups`: 카드·포스터 평면 목업 (Pillow, 결정론)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import craft
from langchain_core.prompts import ChatPromptTemplate

from graphs.adapters import remote_assets
from graphs.core import artifacts as core_artifacts
from graphs.llm import chat_model
from graphs.profiles import base
from graphs.profiles import board as board_module
from graphs.profiles import contact_sheet as contact_sheet_module
from graphs.profiles import diversity as diversity_module
from graphs.profiles import presets

#: 변주 상한. 24가 기본이고, 대량 탐색(GRAPH-32)은 120까지 허용한다.
DEFAULT_VARIANT_CAP = 24
MAX_VARIANT_CAP = 120

#: 콘택트 시트 썸네일 변환 크기. 긴 페이지는 높이 상한에 맞춰 더 줄어든다.
CONTACT_THUMB_WIDTH = 320
CONTACT_THUMB_HEIGHT = 420

DEFAULT_SPEC: Dict[str, Any] = {
    "platform": "generic",
    "styles_per_direction": None,
    "variant_cap": DEFAULT_VARIANT_CAP,
    "top_n": 9,
    "mockups": 3,
    "image_width": 2000,
    "max_height": 3000,
    "jpg_quality": 90,
}

#: entry.md 경고 줄에 적는 스킵 경로 개수 상한.
SKIP_WARNING_PATHS = 5


def clamp_variant_cap(value: Any) -> Tuple[int, Optional[str]]:
    """`spec.variant_cap`을 1~120으로 조정하고, 조정 사유를 함께 돌려준다.

    잘못된 값은 실행을 실패시키지 않는다. 120을 넘으면 120으로 자르고,
    정수가 아니면 기본값 24를 쓴다. 반환한 경고는 `validate`가 stderr와
    `spec['warnings']`에 남긴다.
    """
    if value is None:
        return DEFAULT_VARIANT_CAP, None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return (
            DEFAULT_VARIANT_CAP,
            f"variant_cap={value!r}은 정수가 아니다 — 기본값 "
            f"{DEFAULT_VARIANT_CAP}을 쓴다",
        )
    if number < 1:
        return 1, f"variant_cap={number}은 1보다 작다 — 1로 조정한다"
    if number > MAX_VARIANT_CAP:
        return (
            MAX_VARIANT_CAP,
            f"variant_cap={number}은 상한 {MAX_VARIANT_CAP}을 넘는다 — "
            f"{MAX_VARIANT_CAP}으로 조정한다",
        )
    return number, None


def aggregate_preflight(
    renders: Sequence[Mapping[str, Any]],
) -> Tuple[List[Dict[str, str]], Dict[str, Any]]:
    """변주별 `skipped_assets`/`preflight`를 하나로 모은다(GRAPH-30).

    반환값은 `(skipped_assets, preflight)`이며 meta.json·manifest·entry.md가
    같은 값을 쓴다. 스킵은 경로로 중복을 없애고 경로순으로 정렬한다. 같은
    경로가 다른 이유로 여러 번 나오면 사전순으로 앞선 이유를 남긴다(결정론).

    `checked`는 변주별 리포트의 **최대값**이다. web profile은 한 실행에 레시피
    하나를 공유하므로(변주마다 같은 참조 집합) 합산하면 변주 수만큼 부풀려진다.
    """
    reasons: Dict[str, set] = {}
    checked = 0
    modes = set()
    for render in renders:
        for entry in render.get("skipped_assets") or []:
            if isinstance(entry, Mapping):
                path = str(entry.get("path") or "").strip()
                reason = str(entry.get("reason") or "").strip()
            else:
                path, reason = str(entry or "").strip(), ""
            if not path:
                continue
            reasons.setdefault(path, set()).add(reason)
        report = render.get("preflight")
        if isinstance(report, Mapping):
            try:
                checked = max(checked, int(report.get("checked") or 0))
            except (TypeError, ValueError):
                pass
            mode = str(report.get("mode") or "").strip()
            if mode:
                modes.add(mode)

    skipped = [
        {"path": path, "reason": sorted(reasons[path])[0]} for path in sorted(reasons)
    ]
    # 원격 렌더가 하나라도 있으면 그 실행의 확인은 원격이다(혼합은 없어야 한다).
    mode = "remote" if "remote" in modes else "local"
    return skipped, {"checked": checked, "skipped": len(skipped), "mode": mode}


def skip_warning_line(skipped: Sequence[Mapping[str, Any]]) -> str:
    """entry.md에 넣는 한 줄 경고. 앞에서부터 최대 5개 경로만 적는다."""
    paths = [str(row.get("path") or "") for row in skipped]
    shown = ", ".join(paths[:SKIP_WARNING_PATHS])
    line = f"⚠ 스킵된 자산 {len(paths)}개 — {shown}"
    if len(paths) > SKIP_WARNING_PATHS:
        line += f" 외 {len(paths) - SKIP_WARNING_PATHS}개"
    return line


#: 방향이 고를 수 있는 구도 → `sonagi-assets/styles/axes.json`의 layout 축 키.
#: LLM은 자연스러운 이름(split·asymmetric)을 쓰고, 계획 단계에서 렌더러가 아는
#: 정본 키로 정규화한다. 사진 중심 아키타입(full-bleed-scrim 등)은 ASSET-169에서
#: 렌더러에 추가된 값이다.
COMPOSITION_LAYOUTS: Dict[str, str] = {
    "full-bleed-scrim": "full-bleed-scrim",
    "editorial-overlap": "editorial-overlap",
    "split-framed": "split-framed",
    "split": "split-cards",
    "split-cards": "split-cards",
    "split-reverse": "split-reverse",
    "asymmetric": "asymmetric-list",
    "asymmetric-list": "asymmetric-list",
    "asymmetric-2col": "asymmetric-2col",
    "poster-cards": "poster-cards",
    "poster": "poster-cards",
    "center-cards": "center-cards",
    "center": "center-cards",
    # 렌더러 layout 키를 구도로도 받는다(방향이 축 키를 직접 줄 때).
    "bento-index": "bento-index",
    "magazine-grid": "magazine-grid",
    "editorial-3col": "editorial-3col",
    "single-column-focus": "single-column-focus",
    "sidebar-rail": "sidebar-rail",
    "split-list": "split-list",
    "split-columns": "split-columns",
    # 아키타입 이름 → 렌더러가 아는 정본 layout 키.
    # sonagi-assets `render_recipe.py`/`styles/axes.json`이 이제
    # `asymmetric-split-4-6`·`gallery-pedestal`·`modular-bento`를 실제 레시피로
    # 렌더하므로 1:1로 매핑한다(접지 않는다). `poster-cards`/`bento-index`는
    # 기존 스타일 호환용으로 계속 인식한다.
    "asymmetric-split-4-6": "asymmetric-split-4-6",
    "asymmetric-split": "asymmetric-split-4-6",
    "gallery-pedestal": "gallery-pedestal",
    "modular-bento": "modular-bento",
    "bento": "modular-bento",
    "pedestal": "gallery-pedestal",
    "framed": "split-framed",
}

#: 렌더러 layout 키 자신도 구도 이름으로 받는다(정규화 왕복 안전).
#: 예: `bento-index`·`editorial-3col`을 방향이 직접 써도 유효한 구도로 본다.
for _layout_key in diversity_module.LAYOUT_ARCHETYPES:
    COMPOSITION_LAYOUTS.setdefault(_layout_key, _layout_key)

#: 이미지 재료(artwork_type)별 **호환 구도 풀**. `--skip-llm` 폴백과 계획 가드가
#: 이 순서로 순환 배정한다. 값은 sonagi-assets `render_recipe.py`/`styles/axes.json`이
#: 실제로 렌더하는 정본 layout 키다.
#:
#: - line_art: 전면 배경(full-bleed)을 절대 쓰지 않는다. 비대칭 4:6 분할·페데스탈·
#:   벤토·프레임 분할·편집 오버랩만 쓴다(얇은 선이 배경 위 글자와 섞이면 읽을 수 없다).
#: - dense_photo: 전면 배경을 포함해 페데스탈·분할·벤토·편집 오버랩을 섞는다.
ARTWORK_COMPOSITIONS: Dict[str, Tuple[str, ...]] = {
    "line_art": (
        "asymmetric-split-4-6",
        "gallery-pedestal",
        "modular-bento",
        "split-framed",
        "editorial-overlap",
    ),
    "dense_photo": (
        "full-bleed-scrim",
        "gallery-pedestal",
        "asymmetric-split-4-6",
        "modular-bento",
        "editorial-overlap",
    ),
}

#: line_art에서 금지하는 layout 키(전면 배경 오버레이).
FULL_BLEED_LAYOUTS = frozenset(
    name
    for name, archetype in diversity_module.LAYOUT_ARCHETYPES.items()
    if archetype == diversity_module.ARCHETYPE_FULL_BLEED
)

#: 방향 구도가 비어 있을 때 다방향 계획에서 순환 배정하는 기본값.
DEFAULT_COMPOSITIONS: Tuple[str, ...] = (
    "full-bleed-scrim",
    "editorial-overlap",
    "split-framed",
    "split-reverse",
    "asymmetric",
    "poster-cards",
    "center-cards",
    "split",
)

VALID_IMAGE_ROLES = ("hero-atmosphere", "focal-subject", "framed-object")
VALID_SCRIM_MOODS = ("dark-vignette", "soft-gradient", "clean-card", "none")

#: 구도별로 어울리는 이미지 역할·스크림 기본값. 방향이 비워 두면 여기서 채운다.
COMPOSITION_DEFAULTS: Dict[str, Dict[str, str]] = {
    "full-bleed-scrim": {
        "image_role": "hero-atmosphere",
        "scrim_mood": "dark-vignette",
    },
    "editorial-overlap": {"image_role": "focal-subject", "scrim_mood": "clean-card"},
    "split-framed": {"image_role": "framed-object", "scrim_mood": "clean-card"},
}


def composition_key(value: Any) -> Optional[str]:
    """LLM/스펙의 구도 이름을 정규화한다. 모르는 값은 None(기존 동작 유지)."""
    raw = str(value or "").strip().lower().replace("_", "-")
    if not raw:
        return None
    return raw if raw in COMPOSITION_LAYOUTS else None


def composition_layout(value: Any) -> Optional[str]:
    """구도 → `axes.json` layout 키. 모르는 값은 None."""
    key = composition_key(value)
    return COMPOSITION_LAYOUTS.get(key) if key else None


#: 공간 아키타입 → 대표 정본 구도(레이아웃 키). 흑백 뼈대(#161) HITL에서 고른
#: 아키타입을 후속 변주 레이아웃으로 1:1 고정할 때 쓴다.
ARCHETYPE_COMPOSITIONS: Dict[str, str] = {
    diversity_module.ARCHETYPE_FULL_BLEED: "full-bleed-scrim",
    diversity_module.ARCHETYPE_EDITORIAL_OVERLAP: "editorial-overlap",
    diversity_module.ARCHETYPE_ASYMMETRIC_SPLIT: "split-framed",
    diversity_module.ARCHETYPE_BENTO: "magazine-grid",
    diversity_module.ARCHETYPE_PEDESTAL: "poster-cards",
    diversity_module.ARCHETYPE_CENTER: "center-cards",
}


def compositions_for_archetypes(archetypes: Any) -> List[str]:
    """아키타입 목록 → 대표 구도 목록(순서 유지, 중복 제거, 미지원은 버림).

    `wireframe_selection`(사람이 고른 1~3개 구조)을 `spec.layouts`/`explore_compositions`
    로 좁힐 때 쓴다. `assign_distinct_compositions()`가 선택 밖으로 새지 않게 한다.
    """
    if isinstance(archetypes, str):
        archetypes = [archetypes]
    resolved: List[str] = []
    for archetype in archetypes or ():
        composition = ARCHETYPE_COMPOSITIONS.get(str(archetype))
        if composition and composition not in resolved:
            resolved.append(composition)
    return resolved


def layouts_for_archetypes(archetypes: Any) -> List[str]:
    """아키타입 목록 → 렌더러 layout 키 목록(`composition_layout` 정규화)."""
    layouts: List[str] = []
    for composition in compositions_for_archetypes(archetypes):
        layout = composition_layout(composition)
        if layout and layout not in layouts:
            layouts.append(layout)
    return layouts


# ---------------------------------------------------------------------------
# 이미지 재료(artwork_type) → 레이아웃 라우팅 가드 (--skip-llm 후속)
# ---------------------------------------------------------------------------

#: artwork_type을 알 때 `--skip-llm` 폴백이 만들 방향 수(공간 아키타입 다양성).
#: 재료 풀(5개)을 모두 돌면 line_art도 4개 아키타입(asymmetric-split·pedestal·
#: bento·editorial-overlap)을 확보한다.
ARTWORK_DIRECTION_COUNT = 5
#: 계획이 최소한 확보해야 하는 서로 다른 공간 아키타입 수.
MIN_DISTINCT_ARCHETYPES = 3

_ARTWORK_VALUES = ("line_art", "dense_photo")
_ARTWORK_TAG_PREFIXES = ("artwork_type:", "artwork-type:")


def normalize_artwork_type(value: Any) -> Optional[str]:
    """느슨한 재료 표기 → `line_art` | `dense_photo` | None.

    `line-art`·`lineart`·`etching`·`illustration`은 선화, `photo`·`dense-photo`·
    `photograph`는 조밀 사진으로 접는다. 모르는 값은 None(기존 동작 유지).
    """
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not raw:
        return None
    if raw in _ARTWORK_VALUES:
        return raw
    if raw in ("lineart", "line", "etching", "ink", "engraving", "illustration"):
        return "line_art"
    if raw in ("photo", "photograph", "photographic", "dense", "architectural"):
        return "dense_photo"
    return None


def artwork_type_from_tags(tags: Any) -> Optional[str]:
    """`artwork_type:line_art` 형태의 태그 목록 → 재료. 없으면 None."""
    if isinstance(tags, (str, bytes)):
        tags = [tags]
    if not isinstance(tags, (list, tuple, set)):
        return None
    for tag in tags:
        text = str(tag or "").strip().lower()
        for prefix in _ARTWORK_TAG_PREFIXES:
            if text.startswith(prefix):
                found = normalize_artwork_type(text[len(prefix) :])
                if found:
                    return found
    return None


def _hero_metadata(spec: Mapping[str, Any]) -> Mapping[str, Any]:
    for key in ("hero", "hero_metadata", "hero_image", "asset_metadata"):
        value = spec.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def _tag_artwork_type(spec: Mapping[str, Any]) -> Optional[str]:
    """스펙/자산 태그의 재료(우선순위 2)."""
    for key in ("tags", "asset_tags", "hero_tags"):
        found = artwork_type_from_tags(spec.get(key))
        if found:
            return found
    for key in ("assets", "hero_illustrations"):
        rows = spec.get(key)
        if not isinstance(rows, (list, tuple)):
            continue
        for row in rows:
            if isinstance(row, Mapping):
                found = artwork_type_from_tags(row.get("tags"))
                if not found:
                    found = normalize_artwork_type(row.get("artwork_type"))
            else:
                found = artwork_type_from_tags([row])
            if found:
                return found
    for key in ("asset", "hero_illustration"):
        found = artwork_type_from_tags([spec.get(key)])
        if found:
            return found
    return None


def _raster_path(
    spec: Mapping[str, Any], variant: Optional[Mapping[str, Any]]
) -> Optional[str]:
    """taste/features로 재료를 잴 래스터 경로 후보(우선순위 3)."""
    candidates: List[Any] = []
    if isinstance(variant, Mapping):
        candidates += [variant.get("asset"), variant.get("hero_illustration")]
    candidates += [spec.get("raster_path"), spec.get("hero_image_path")]
    for key in ("hero_illustrations", "assets"):
        rows = spec.get(key)
        if isinstance(rows, (list, tuple)):
            candidates += [
                row.get("path") if isinstance(row, Mapping) else row for row in rows
            ]
    suffix = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
    for value in candidates:
        text = str(value or "").strip()
        if not text or "://" in text:
            continue
        if Path(text).suffix.lower() in suffix:
            return text
    return None


def resolve_artwork_type(
    spec: Optional[Mapping[str, Any]] = None,
    ir: Optional[Mapping[str, Any]] = None,
    *,
    variant: Optional[Mapping[str, Any]] = None,
) -> Optional[str]:
    """변주/스펙에서 이미지 재료를 결정론적으로 해석한다.

    우선순위: 명시 메타(`artwork_type`/hero 메타) > 자산 태그(`artwork_type:*`) >
    로컬 래스터의 `taste/features` 측정. 모두 없으면 None(기존 동작).
    """
    spec = spec or {}
    ir = ir or {}
    if isinstance(variant, Mapping):
        found = normalize_artwork_type(variant.get("artwork_type"))
        if found:
            return found
    for source in (spec, _hero_metadata(spec), ir):
        found = normalize_artwork_type(source.get("artwork_type"))
        if found:
            return found
    for source in (spec, ir):
        found = _tag_artwork_type(source)
        if found:
            return found
    raster = _raster_path(spec, variant)
    if raster:
        from graphs.taste import features as taste_features

        measured = taste_features.classify_artwork_type(raster)
        if measured:
            return measured
    return None


def compatible_compositions(artwork_type: Optional[str]) -> Optional[Tuple[str, ...]]:
    """재료별 호환 구도 풀. 재료를 모르면 None(기존 순환 유지)."""
    normalized = normalize_artwork_type(artwork_type)
    if not normalized:
        return None
    return ARTWORK_COMPOSITIONS.get(normalized)


def _layout_allowed(layout: Any, artwork_type: Optional[str]) -> bool:
    """`line_art`는 전면 배경 아키타입을 쓸 수 없다."""
    if normalize_artwork_type(artwork_type) != "line_art":
        return True
    if not layout:
        return True
    archetype = diversity_module.layout_archetype(str(layout))
    return archetype != diversity_module.ARCHETYPE_FULL_BLEED


def guard_layout(
    layout: Any, artwork_type: Optional[str], *, index: int = 0
) -> Optional[str]:
    """호환되지 않는 레이아웃을 재료에 맞는 대체 키로 바꾼다.

    `line_art` + 전면 배경이면 재료 풀에서 `index`번째(전면 배경 제외)를 쓴다.
    다른 경우는 그대로 둔다(하위 호환).
    """
    if _layout_allowed(layout, artwork_type):
        return layout
    pool = compatible_compositions(artwork_type) or DEFAULT_COMPOSITIONS
    for offset in range(len(pool)):
        candidate = composition_layout(pool[(index + offset) % len(pool)])
        if candidate and _layout_allowed(candidate, artwork_type):
            return candidate
    return composition_layout("split-framed")


#: 렌더러 스크립트가 새 CLI 플래그를 아는지 프로세스당 한 번만 확인한다.
_RENDERER_CAPABILITIES: Dict[str, bool] = {}


def renderer_supports(flag: str, assets_dir: Any) -> bool:
    """`render_recipe.py`가 CLI 플래그를 받는지 확인한다(프로세스당 캐시).

    스크립트를 못 읽으면 False — 모르는 플래그를 보내 렌더를 깨뜨리지 않는다.
    """
    flag = str(flag or "").strip()
    if not flag or assets_dir is None:
        return False
    script = Path(assets_dir) / "scripts" / "render_recipe.py"
    key = f"{script}:{flag}"
    if key in _RENDERER_CAPABILITIES:
        return _RENDERER_CAPABILITIES[key]
    try:
        supported = flag in script.read_text(encoding="utf-8")
    except OSError:
        supported = False
    _RENDERER_CAPABILITIES[key] = supported
    return supported


def artwork_cli_args(
    variant: Mapping[str, Any],
    artwork_type: Optional[str],
    assets_dir: Any = None,
) -> List[str]:
    """렌더 CLI에 붙일 `--artwork-type` 인자(렌더러가 지원할 때만).

    `assets_dir`가 없거나 렌더러가 플래그를 모르면 빈 목록 — 하위 호환.
    """
    resolved = normalize_artwork_type(artwork_type) or normalize_artwork_type(
        variant.get("artwork_type")
    )
    if not resolved or not renderer_supports("--artwork-type", assets_dir):
        return []
    return ["--artwork-type", resolved]


def _default_composition(index: int, count: int, explore: Any = None) -> Optional[str]:
    """방향 index에 배정할 기본 구도. 단방향·미지정이면 None(하위 호환).

    `explore`(spec.explore_compositions)가 리스트면 그 풀을, True/문자열이면
    DEFAULT_COMPOSITIONS를 쓴다. 풀이 비어 있으면 다방향일 때만 기본 순환을 쓴다.
    """
    pool: Sequence[Any]
    if isinstance(explore, (list, tuple)) and explore:
        pool = list(explore)
    elif explore:
        pool = DEFAULT_COMPOSITIONS
    elif count > 1:
        pool = DEFAULT_COMPOSITIONS
    else:
        return None
    for offset in range(len(pool)):
        candidate = composition_key(pool[(index + offset) % len(pool)])
        if candidate:
            return candidate
    return None


def direction_composition(
    direction: Mapping[str, Any],
    index: int = 0,
    count: int = 1,
    explore: Any = None,
) -> Optional[str]:
    """방향의 구도를 정한다. 명시값 우선, 없으면 다방향/탐색 기본값."""
    explicit = composition_key(direction.get("composition"))
    if explicit:
        return explicit
    return _default_composition(index, count, explore)


def assign_distinct_compositions(
    directions: Sequence[Mapping[str, Any]],
    explore: Any = None,
    artwork_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """방향 목록에서 서로 겹치지 않는 구도를 보장한다(LLM 중복 응답 보정).

    명시 구도가 유효하면 첫 사용은 존중하고, 중복이면 아직 안 쓴 기본 구도로
    바꾼다. 구도가 하나도 없는 단방향은 건드리지 않는다(하위 호환).

    `artwork_type`이 주어지면 금지된 구도(line_art의 전면 배경 등)를 호환
    구도로 치환하고, 기본 배정도 재료별 호환 풀에서 고른다.
    """
    resolved = normalize_artwork_type(artwork_type)
    pool = _pool_for_artwork(resolved)
    count = len(directions)
    used: set = set()
    rows: List[Dict[str, Any]] = []
    for index, direction in enumerate(directions):
        row = dict(direction)
        comp = composition_key(row.get("composition"))
        # 재료에 금지/비호환인 명시 구도는 버리고 호환 풀에서 고른다.
        if resolved and comp and comp not in pool:
            comp = None
        if comp and comp not in used:
            used.add(comp)
        else:
            if resolved:
                comp = _next_artwork_composition(pool, index, used)
            else:
                comp = _default_composition(index, count, explore)
            # 기본 풀이 이미 다 쓰였으면 중복을 허용하되 최소한 유효값으로 둔다.
            if not comp or comp in used:
                comp = comp or composition_key(row.get("composition"))
            if comp:
                row["composition"] = comp
                used.add(comp)
        # 이미지 역할·스크림은 구도 기본값도 함께 채운다(비어 있는 경우만).
        defaults = COMPOSITION_DEFAULTS.get(comp or "", {})
        if not str(row.get("image_role") or "").strip():
            row["image_role"] = defaults.get("image_role")
        if not str(row.get("scrim_mood") or "").strip():
            row["scrim_mood"] = defaults.get("scrim_mood")
        if resolved:
            row["artwork_type"] = resolved
        rows.append(row)
    return rows


def _next_artwork_composition(
    pool: Sequence[str], index: int, used: set
) -> Optional[str]:
    """재료별 호환 풀에서 index부터 순환하며 아직 안 쓴 구도를 고른다."""
    if not pool:
        return None
    for offset in range(len(pool)):
        candidate = pool[(index + offset) % len(pool)]
        if candidate not in used:
            return candidate
    return pool[index % len(pool)]


def _pool_for_artwork(artwork_type: Optional[str]) -> Tuple[str, ...]:
    """폴백이 순환할 구도 풀. 재료별 호환이 있으면 그것을, 없으면 기본."""
    pool = compatible_compositions(artwork_type)
    return tuple(pool) if pool else DEFAULT_COMPOSITIONS


def fallback_direction(
    ir: Mapping[str, Any],
    index: int = 0,
    count: int = 1,
    artwork_type: Optional[str] = None,
) -> Dict[str, Any]:
    """LLM을 쓸 수 없을 때의 기본 방향.

    `count > 1`이면 구도를 순환 배정해 다방향 계획이 같은 골격을 반복하지 않게
    한다. 기본 호출(`fallback_direction(ir)`)의 반환 키는 예전과 같다.

    `artwork_type`이 주어지면 그 재료에 호환되는 구도 풀만 순환한다 —
    `line_art`는 전면 배경(full-bleed) 구도를 절대 받지 않는다.
    """
    tones = " · ".join(ir.get("tones") or ["편집"])
    row: Dict[str, Any] = {
        "title": "기본 방향",
        "description": f"{tones} 톤의 기본 구성",
        "motifs": [],
        "visual_language": "",
    }
    resolved = normalize_artwork_type(artwork_type) or normalize_artwork_type(
        ir.get("artwork_type")
    )
    if count > 1 or resolved:
        pool = _pool_for_artwork(resolved)
        composition = pool[index % len(pool)]
        row["composition"] = composition
        defaults = COMPOSITION_DEFAULTS.get(composition, {})
        row["image_role"] = defaults.get("image_role")
        row["scrim_mood"] = defaults.get("scrim_mood")
        if resolved:
            row["artwork_type"] = resolved
    return row


def fallback_directions(
    ir: Mapping[str, Any], count: int = 1, artwork_type: Optional[str] = None
) -> List[Dict[str, Any]]:
    """기본 방향을 count개 만든다(서로 다른 구도)."""
    total = max(1, int(count))
    return [
        fallback_direction(ir, index=i, count=total, artwork_type=artwork_type)
        for i in range(total)
    ]


def _bind_direction_meta(
    variant: Dict[str, Any], direction: Mapping[str, Any]
) -> Dict[str, Any]:
    """방향의 구도·이미지 역할·스크림 무드를 변주 메타로 옮긴다.

    유효하지 않은 값은 싣지 않는다. 렌더러가 모르는 값을 받아 깨지는 일을 막고,
    구도가 없는 기존 방향과 결과가 같아지게 한다.
    """
    composition = composition_key(direction.get("composition"))
    if composition:
        variant["composition"] = composition
    image_role = str(direction.get("image_role") or "").strip().lower()
    if image_role in VALID_IMAGE_ROLES:
        variant["image_role"] = image_role
    scrim_mood = str(direction.get("scrim_mood") or "").strip().lower()
    if scrim_mood in VALID_SCRIM_MOODS:
        variant["scrim_mood"] = scrim_mood
    return variant


def resolve_raster_policy(
    variant: Mapping[str, Any], spec: Optional[Mapping[str, Any]] = None
) -> Optional[str]:
    """변주에 적용할 래스터 정책을 정한다. None이면 렌더러 기본(auto).

    우선순위: 변주/spec의 명시값 > hero-atmosphere 구도 > 사진 자산 > 기본.
    `auto`는 CLI를 보내지 않는 것과 같으므로 None으로 접는다(기존 골든 보존).
    """
    spec = spec or {}
    explicit = (
        str(variant.get("raster_policy") or spec.get("raster_policy") or "")
        .strip()
        .lower()
    )
    if explicit in ("preserve", "invert"):
        return explicit
    if explicit == "auto":
        return None
    if str(variant.get("image_role") or "").strip().lower() == "hero-atmosphere":
        return "preserve"
    asset = str(variant.get("hero_illustration") or variant.get("asset") or "").lower()
    if "photo" in asset:
        return "preserve"
    return None


def _apply_render_options(
    variant: Dict[str, Any], spec: Mapping[str, Any], ordinal: int = 0
) -> Dict[str, Any]:
    """래스터 정책·소프트 대비·히어로 도판 후보를 변주에 실어 보낸다."""
    # 도판 후보를 먼저 고른다. 사진 자산이면 래스터 보존이 기본이 된다.
    pool = spec.get("hero_illustrations")
    if isinstance(pool, (list, tuple)) and pool:
        index = int(variant.get("direction_index") or 0)
        pick = pool[(index + max(0, int(ordinal))) % len(pool)]
        if str(pick).strip():
            variant["hero_illustration"] = str(pick).strip()
            variant.setdefault("asset", str(pick).strip())
    policy = resolve_raster_policy(variant, spec)
    if policy:
        variant["raster_policy"] = policy
    soft = spec.get("raster_soft_contrast")
    if soft is not None:
        try:
            variant["raster_soft_contrast"] = float(soft)
        except (TypeError, ValueError):
            pass
    return variant


def direction_text(direction: Mapping[str, Any]) -> str:
    parts = [direction.get("title", ""), direction.get("description", "")]
    parts += [str(m) for m in direction.get("motifs") or []]
    parts.append(direction.get("visual_language", ""))
    return " ".join(p for p in parts if p)


def _recipe_from_slots(slots: Mapping[str, Any], run_dir: Path) -> Path:
    """content_slots(리드·목록·사이드 노트·아카이브 등)를 정본 recipe.json으로 변환한다."""
    blocks: List[Dict[str, Any]] = []
    if isinstance(slots.get("blocks"), list) and slots["blocks"]:
        blocks = [dict(b) for b in slots["blocks"] if isinstance(b, Mapping)]
    else:
        masthead = slots.get("masthead") or slots.get("header")
        if isinstance(masthead, Mapping):
            blocks.append(
                {
                    "type": "header",
                    "brand": masthead.get("brand", "blog"),
                    "nav": list(masthead.get("nav") or []),
                }
            )
        lead = slots.get("lead") or slots.get("hero")
        if isinstance(lead, Mapping):
            blocks.append(
                {
                    "type": "hero",
                    "title": lead.get("title", "제목"),
                    "cta": lead.get("cta", "읽기"),
                    **{
                        k: v
                        for k, v in lead.items()
                        if k not in ("type", "title", "cta")
                    },
                }
            )
        feed = slots.get("feed") or slots.get("features")
        if isinstance(feed, Mapping):
            blocks.append(
                {
                    "type": "features",
                    "title": feed.get("title", "글 목록"),
                    "items": list(feed.get("items") or []),
                }
            )
        elif isinstance(feed, list):
            blocks.append({"type": "features", "title": "글 목록", "items": list(feed)})
        side = slots.get("side_notes")
        if isinstance(side, str) and side.strip():
            blocks.append({"type": "quote", "text": side.strip()})
        elif isinstance(side, Mapping):
            if side.get("items"):
                blocks.append({"type": "stats", "items": list(side["items"])})
            elif side.get("text"):
                blocks.append(
                    {
                        "type": "quote",
                        "text": side["text"],
                        **({"author": side["author"]} if side.get("author") else {}),
                    }
                )
        archive = slots.get("archive")
        if isinstance(archive, Mapping):
            if archive.get("title") and archive.get("cta"):
                blocks.append(
                    {
                        "type": "cta",
                        "title": archive["title"],
                        "cta": archive["cta"],
                        **{
                            k: v
                            for k, v in archive.items()
                            if k not in ("type", "title", "cta")
                        },
                    }
                )
            elif archive.get("left"):
                blocks.append(
                    {
                        "type": "footer",
                        "left": archive["left"],
                        **({"right": archive["right"]} if archive.get("right") else {}),
                    }
                )
        footer = slots.get("footer")
        if isinstance(footer, Mapping) and footer.get("left"):
            blocks.append(
                {
                    "type": "footer",
                    "left": footer["left"],
                    **({"right": footer["right"]} if footer.get("right") else {}),
                }
            )

    recipe_obj = {
        "name": str(slots.get("name") or run_dir.name or "entry"),
        "theme": str(slots.get("theme") or "editorial"),
        "canvas": dict(slots.get("canvas") or {"width": 1200, "height": "auto"}),
        "blocks": blocks,
    }
    recipe = run_dir / "recipe.json"
    recipe.write_text(
        json.dumps(recipe_obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return recipe


def _content_path(content: str, run_dir: Path) -> Path:
    """content가 파일 경로인지 본문인지 안전하게 판별한다.

    본문을 그대로 `Path(...).is_file()`에 넘기면 경로 길이 상한을 넘어
    `OSError: [Errno 36] File name too long`이 난다(GRAPH-57). 줄바꿈이
    없고 1,024자 미만일 때만 경로 후보로 보고, 아니면 `brief.md`에 쓴다.
    """
    candidate = content.strip()
    looks_like_path = (
        bool(candidate)
        and "\n" not in candidate
        and "\r" not in candidate
        and len(candidate) < 1024
    )
    if looks_like_path:
        try:
            path = Path(candidate)
            if path.is_file():
                return path
        except OSError:
            pass
    brief = run_dir / "brief.md"
    brief.write_text(content, encoding="utf-8")
    return brief


def _ensure_recipe(ctx: base.ProfileContext, run_dir: Path) -> Path:
    """브리프 → recipe.json. 한 실행 안에서 한 번만 만든다."""
    cached = ctx.extra.get("recipe")
    if cached:
        return Path(cached)

    slots = ctx.extra.get("content_slots")
    if isinstance(slots, Mapping) and slots:
        recipe = _recipe_from_slots(slots, run_dir)
        ctx.extra["recipe"] = str(recipe)
        return recipe

    content = str(ctx.extra.get("content") or "")
    content_path = _content_path(content, run_dir)

    recipe = run_dir / "recipe.json"
    ctx.run(
        [
            sys.executable,
            ctx.assets_dir / "scripts/import_content.py",
            content_path,
            "--catalog",
            ctx.catalog,
            "--out",
            recipe,
        ]
    )
    ctx.extra["recipe"] = str(recipe)
    return recipe


def _variant_recipe(
    ctx: base.ProfileContext,
    run_dir: Path,
    recipe: Path,
    variant: Mapping[str, Any],
) -> Path:
    """변주별 히어로 도판 후보가 있으면 레시피 사본의 hero 블록만 바꾼다.

    기본 레시피(모든 변주 공유)는 그대로 두고, 후보가 있을 때만
    `recipe-<id>.json`을 만든다. hero 블록에 이미 illustration이 있을 때만
    교체하므로, 도판이 없는 레시피·기존 실행은 이전과 같은 파일을 쓴다.
    """
    asset = str(variant.get("hero_illustration") or "").strip()
    if not asset:
        return recipe
    cache = ctx.extra.get("variant_recipes")
    if not isinstance(cache, dict):
        cache = {}
        ctx.extra["variant_recipes"] = cache
    key = str(variant.get("id") or "")
    if key in cache:
        return Path(cache[key])
    try:
        payload = json.loads(Path(recipe).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return recipe
    blocks = payload.get("blocks")
    if not isinstance(blocks, list):
        return recipe
    changed = False
    for block in blocks:
        if isinstance(block, Mapping) and block.get("type") == "hero":
            if block.get("illustration"):
                block["illustration"] = asset
                changed = True
            break
    if not changed:
        return recipe
    target = run_dir / f"recipe-{key or 'variant'}.json"
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    cache[key] = str(target)
    return target


def _describe(state: Mapping[str, Any], option: Mapping[str, Any]) -> str:
    spec = state.get("spec") or {}
    direction = next(
        (
            d
            for d in state.get("directions") or []
            if d.get("title") == option.get("direction")
        ),
        {},
    )
    if spec.get("skip_llm"):
        motifs = ", ".join(direction.get("motifs") or []) or "형태 중심"
        return (
            f"{option.get('direction') or '기본 방향'} — "
            f"{direction.get('description') or '브리프 기반 구성'}. "
            f"모티프: {motifs}. 스타일 {option.get('style')} ({option.get('theme')})."
        )
    try:
        llm = chat_model("ENTRY_COPY_LLM_MODEL", temperature=0.6)
        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "콘테스트 제출용 설명을 2~3문장으로 쓰세요. 미사여구 없이 무엇을 왜 그렇게 했는지.",
                ),
                (
                    "user",
                    "브리프: {brief}\n방향: {direction}\n모티프: {motifs}\n스타일: {style} ({theme})",
                ),
            ]
        )
        resp = (prompt | llm).invoke(
            {
                "brief": state.get("brief", ""),
                "direction": option.get("direction", ""),
                "motifs": ", ".join(direction.get("motifs") or []),
                "style": option.get("style", ""),
                "theme": option.get("theme", ""),
            }
        )
        text = str(getattr(resp, "content", resp)).strip()
        if text:
            return text
    except Exception:  # noqa: BLE001
        pass
    return f"{option.get('direction') or '기본 방향'} — 스타일 {option.get('style')} ({option.get('theme')})."


def _card_mockup(page: Path, out: Path, label: str) -> None:
    from PIL import Image, ImageDraw, ImageFilter

    canvas_size = (1400, 900)
    canvas = Image.new("RGB", canvas_size, (239, 237, 232))
    draw = ImageDraw.Draw(canvas)
    card = (150, 110, 1250, 750)
    shadow = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (card[0] + 6, card[1] + 18, card[2] + 6, card[3] + 18),
        radius=18,
        fill=(0, 0, 0, 60),
    )
    canvas.paste(
        Image.alpha_composite(
            canvas.convert("RGBA"), shadow.filter(ImageFilter.GaussianBlur(14))
        ).convert("RGB"),
        (0, 0),
    )
    draw.rounded_rectangle(
        card, radius=14, fill=(255, 255, 255), outline=(220, 216, 208), width=2
    )

    with Image.open(page) as image:
        inner = (card[0] + 28, card[1] + 28, card[2] - 28, card[3] - 28)
        fitted = image.convert("RGB")
        ratio = min(inner[2] - inner[0], inner[3] - inner[1]) / max(
            fitted.width, fitted.height
        )
        size = (max(1, int(fitted.width * ratio)), max(1, int(fitted.height * ratio)))
        fitted = fitted.resize(size, Image.LANCZOS)
        x = inner[0] + ((inner[2] - inner[0]) - size[0]) // 2
        y = inner[1] + ((inner[3] - inner[1]) - size[1]) // 2
        canvas.paste(fitted, (x, y))

    if label:
        draw.text((150, 800), label[:80], fill=(60, 58, 54))
    canvas.save(out, "PNG", optimize=True)


def _poster_mockup(page: Path, out: Path) -> None:
    from PIL import Image

    canvas = Image.new("RGB", (1400, 900), (214, 209, 200))
    frame = (300, 70, 1100, 830)
    with Image.open(page) as image:
        fitted = image.convert("RGB")
        ratio = min(frame[2] - frame[0], frame[3] - frame[1]) / max(
            fitted.width, fitted.height
        )
        size = (max(1, int(fitted.width * ratio)), max(1, int(fitted.height * ratio)))
        fitted = fitted.resize(size, Image.LANCZOS)
        x = frame[0] + ((frame[2] - frame[0]) - size[0]) // 2
        y = frame[1] + ((frame[3] - frame[1]) - size[1]) // 2
        canvas.paste(fitted, (x, y))
    canvas.save(out, "PNG", optimize=True)


class WebProfile:
    """콘테스트 엔트리(웹·포스터). 기존 entry_pack 공개 동작을 유지한다."""

    id = "web"

    def defaults(self) -> Dict[str, Any]:
        return dict(DEFAULT_SPEC)

    def validate(self, spec: Dict[str, Any]) -> None:
        """변주 상한을 검증·조정한다(경고는 실행을 막지 않는다)."""
        cap, warning = clamp_variant_cap(spec.get("variant_cap"))
        spec["variant_cap"] = cap
        if not warning:
            return
        warnings = spec.get("warnings")
        if not isinstance(warnings, list):
            warnings = []
            spec["warnings"] = warnings
        warnings.append(warning)
        print(f"[web] 경고: {warning}", file=sys.stderr)

    def plan(
        self,
        ir: Mapping[str, Any],
        spec: Mapping[str, Any],
        styles: Sequence[Mapping[str, Any]],
    ) -> List[Dict[str, Any]]:
        directions = list(ir.get("directions") or [fallback_direction(ir)])
        explore = spec.get("explore_compositions")
        explicit_layouts = spec.get("layouts")
        # 이미지 재료(artwork_type)를 먼저 해석한다. line_art는 전면 배경 금지.
        artwork_type = resolve_artwork_type(spec, ir)
        # --skip-llm 재료 폴백: 방향이 하나뿐이면 공간 아키타입 다양성을 위해
        # 호환 방향 4개로 펼친다(스킨만 다른 같은 골격 반복 방지).
        if artwork_type and spec.get("skip_llm") and len(directions) <= 1:
            directions = fallback_directions(
                ir, ARTWORK_DIRECTION_COUNT, artwork_type=artwork_type
            )
        # GRAPH-56: spec.layouts를 명시하면 예전처럼 그 축을 그대로 쓴다.
        # 이때는 기본 구도를 새로 배정하지 않는다(렌더 옵션도 건드리지 않는다).
        if not explicit_layouts:
            directions = assign_distinct_compositions(
                directions, explore, artwork_type=artwork_type
            )
        styles = list(styles)
        cap, _ = clamp_variant_cap(spec.get("variant_cap"))
        breakpoints = tuple(spec.get("breakpoints") or ("desktop",))
        themes = tuple(spec.get("themes") or ("light",))
        # 명시하지 않으면 방향별 구도를 변주 레이아웃으로 바인딩해, 스킨만 바뀌는
        # 같은 골격 반복을 없앤다(mindulle/sonagi-graph#145). 구도가 없는
        # 단방향은 예전과 똑같이 layout 키를 만들지 않는다(하위 호환).
        direction_layouts: Optional[List[Optional[str]]] = None
        if explicit_layouts:
            # 명시 layout도 재료 가드를 통과한다(line_art → 전면 배경 치환).
            layouts = tuple(
                guard_layout(layout, artwork_type, index=index)
                for index, layout in enumerate(explicit_layouts)
            )
        else:
            direction_layouts = [
                guard_layout(
                    composition_layout(
                        direction_composition(
                            direction, index, len(directions), explore
                        )
                    ),
                    artwork_type,
                    index=index,
                )
                for index, direction in enumerate(directions)
            ]
            layouts = tuple(spec.get("layouts") or (None,))
        # 레이아웃 아키타입은 데스크톱에서만 적용된다(GRAPH-58). 모바일·태블릿은
        # 스타일·테마당 1개로 수렴하므로 조합 수 계산에서도 layouts를 곱하지 않는다.
        desktop_bps = 1 if "desktop" in breakpoints else 0
        combos_per_style = max(
            1,
            len(themes) * (len(layouts) * desktop_bps + len(breakpoints) - desktop_bps),
        )
        per_dir_limit = diversity_module.resolve_styles_per_direction(
            cap,
            len(directions),
            combos_per_style=combos_per_style,
            explicit=spec.get("styles_per_direction"),
        )
        per_direction: List[Dict[str, Any]] = []
        remaining = list(styles)
        for index, direction in enumerate(directions):
            brief = dict(ir)
            brief["purpose"] = direction_text(direction)
            brief["tones"] = list(ir.get("tones") or ["편집"])
            # 이미 쓴 스타일은 다음 방향에서 빼서 방향마다 다른 조합이 나오게 한다.
            pool = remaining or styles
            dir_layouts = layouts
            if direction_layouts is not None:
                bound = direction_layouts[index]
                dir_layouts = (bound,) if bound else (None,)
            plan = craft.plan_variants(
                brief,
                pool,
                limit=per_dir_limit,
                breakpoints=breakpoints,
                themes=themes,
                layouts=dir_layouts,
                seed=f"{spec.get('seed')}-{index}",
            )
            used_names = {v["style"] for v in plan}
            used_ids = {v["style_id"] for v in plan}
            remaining = [
                s
                for s in remaining
                if s.get("name") not in used_names and s.get("id") not in used_ids
            ]
            for variant in plan:
                variant["direction"] = direction.get("title", f"방향 {index + 1}")
                variant["direction_index"] = index
                variant["motifs"] = list(direction.get("motifs") or [])
                _bind_direction_meta(variant, direction)
                per_direction.append(variant)

        # 중복·자산 반복으로 빠진 자리에 넣을 대체 후보(아직 배정되지 않은 나머지 스타일)
        replacements: List[Dict[str, Any]] = []
        if remaining:
            extra_brief = dict(ir)
            extra_brief["purpose"] = direction_text(directions[0])
            extra_brief["tones"] = list(ir.get("tones") or ["편집"])
            first_binding = layouts
            if direction_layouts is not None:
                first = direction_layouts[0]
                first_binding = (first,) if first else (None,)
            replacements = craft.plan_variants(
                extra_brief,
                remaining,
                limit=len(remaining),
                breakpoints=breakpoints,
                themes=themes,
                layouts=first_binding,
                seed=f"{spec.get('seed')}-extra",
            )
            for variant in replacements:
                _bind_direction_meta(variant, directions[0])

        style_lookup: Dict[str, Mapping[str, Any]] = {}
        for style in styles:
            if style.get("id"):
                style_lookup[str(style["id"])] = style
            if style.get("name"):
                style_lookup[str(style["name"])] = style

        picked = diversity_module.select_diverse_variants(
            diversity_module.round_robin_by_direction(per_direction)
            if artwork_type
            else per_direction,
            cap=cap,
            style_lookup=style_lookup,
            min_distance=float(
                spec.get(
                    "min_feature_distance",
                    diversity_module.DEFAULT_MIN_FEATURE_DISTANCE,
                )
            ),
            max_asset_reuse=int(
                spec.get("max_asset_reuse", diversity_module.DEFAULT_MAX_ASSET_REUSE)
            ),
            asset_pool=spec.get("asset_pool"),
            replacements=replacements,
        )
        # 렌더 옵션은 다양성 선택 뒤에 붙인다. 같은 방향 안에서도 ordinal을 올려
        # 히어로 도판 후보가 한 자산에 고정되지 않게 한다.
        ordinals: Dict[int, int] = {}
        for variant in picked:
            index = int(variant.get("direction_index") or 0)
            ordinal = ordinals.get(index, 0)
            ordinals[index] = ordinal + 1
            _apply_render_options(variant, spec, ordinal)
            # 마지막 가드: 어떤 경로로든 line_art가 전면 배경으로 렌더되지 않게.
            layout_value = variant.get("layout")
            if layout_value and not _layout_allowed(layout_value, artwork_type):
                variant["layout"] = guard_layout(
                    layout_value, artwork_type, index=index
                )
            archetype = diversity_module.layout_archetype(variant.get("layout"))
            if archetype:
                variant["layout_archetype"] = archetype
            if artwork_type:
                variant["artwork_type"] = artwork_type
        self.plan_meta = {
            "artwork_type": artwork_type,
            "archetype": self.plan_archetype_summary(picked, styles),
        }
        return picked

    @staticmethod
    def plan_archetype_summary(
        variants: Sequence[Mapping[str, Any]],
        styles: Sequence[Mapping[str, Any]] = (),
    ) -> Dict[str, Any]:
        """계획 결과의 공간 아키타입 다양성(스킨 복제 감지) 요약.

        pack meta와 테스트가 같은 함수를 쓴다. 스킨(색·폰트)만 바뀌고 블록
        기하가 하나뿐이면 `skin_only_clone`이 True다.
        """
        lookup: Dict[str, Mapping[str, Any]] = {}
        for style in styles:
            if style.get("id"):
                lookup[str(style["id"])] = style
            if style.get("name"):
                lookup[str(style["name"])] = style
        return diversity_module.archetype_summary(variants, lookup)

    def render(
        self, variant: Mapping[str, Any], ctx: base.ProfileContext
    ) -> Optional[Dict[str, Any]]:
        run_dir = Path(ctx.run_dir or ctx.out_root)
        run_dir.mkdir(parents=True, exist_ok=True)
        recipe = _variant_recipe(ctx, run_dir, _ensure_recipe(ctx, run_dir), variant)

        out = run_dir / variant["id"]
        layout = variant.get("layout")
        spec = (
            ctx.extra.get("spec") if isinstance(ctx.extra.get("spec"), Mapping) else {}
        )
        # 재료 라우팅 가드: line_art는 전면 배경 레이아웃으로 렌더하지 않는다.
        artwork_type = resolve_artwork_type(
            spec, variant=variant
        ) or normalize_artwork_type(variant.get("artwork_type"))
        layout = guard_layout(
            layout, artwork_type, index=int(variant.get("direction_index") or 0)
        )
        # 렌더러가 `--artwork-type`을 아직 모르면 보내지 않는다(하위 호환).
        artwork_args = artwork_cli_args(variant, artwork_type, ctx.assets_dir)
        raster_policy = resolve_raster_policy(variant, spec)
        soft_raw = variant.get("raster_soft_contrast", spec.get("raster_soft_contrast"))
        try:
            raster_soft_contrast = float(soft_raw or 0.0)
        except (TypeError, ValueError):
            raster_soft_contrast = 0.0
        palette = ctx.extra.get("palette")
        if isinstance(palette, Mapping):
            themed = palette.get(variant.get("theme"))
            if isinstance(themed, Mapping):
                palette = themed
        palette_override = (
            json.dumps(palette, ensure_ascii=False, separators=(",", ":"))
            if isinstance(palette, Mapping) and palette
            else None
        )
        if remote_assets.enabled():
            rendered = remote_assets.render(
                recipe,
                variant["style"],
                variant["breakpoint"],
                dark=variant.get("theme") == "dark",
                layout=layout,
                palette=palette_override,
                raster_policy=raster_policy,
                raster_soft_contrast=raster_soft_contrast,
                out_dir=out,
                paths=remote_assets.RemotePaths.from_env(assets_dir=ctx.assets_dir),
                run=ctx.run,
                extra_args=artwork_args,
            )
            return {
                **variant,
                **rendered,
                "renderer": "devops",
                "layout": layout,
                "artwork_type": artwork_type,
            }

        cmd = [
            sys.executable,
            ctx.assets_dir / "scripts/render_recipe.py",
            "--recipe",
            recipe,
            "--style",
            ctx.assets_dir / "styles" / f"{variant['style']}.json",
            "--catalog",
            ctx.catalog,
            "--tokens",
            ctx.tokens,
            "--out",
            out,
            "--breakpoint",
            variant["breakpoint"],
        ]
        if layout:
            cmd.extend(["--layout", str(layout)])
        if palette_override:
            cmd.extend(["--palette-override", palette_override])
        if variant.get("theme") == "dark":
            cmd.append("--dark")
        if raster_policy:
            cmd.extend(["--raster-policy", raster_policy])
        if raster_soft_contrast > 0:
            cmd.extend(["--raster-soft-contrast", str(raster_soft_contrast)])
        cmd.extend(artwork_args)
        ctx.run(cmd)

        svg = next(out.glob("*.svg"), None)
        manifest = next(out.glob("*.manifest.json"), None)
        if not svg:
            return None
        return {
            **variant,
            "svg": str(svg),
            "manifest": str(manifest) if manifest else None,
            "layout": layout,
            "artwork_type": artwork_type,
        }

    def contact_sheet(
        self,
        renders: Sequence[Mapping[str, Any]],
        spec: Mapping[str, Any],
        state: Mapping[str, Any],
        ctx: base.ProfileContext,
    ) -> Dict[str, Any]:
        """모든 렌더를 한 장으로 모은다(HITL 전에 사람이 눈으로 비교한다).

        썸네일은 렌더 SVG를 셀 크기로 줄여 `thumbs/`에 쓰고, 시트는 실행 루트의
        `contact-sheet.png`다. 변환은 결정론 렌더 파이프라인(`ctx.convert`)을
        그대로 쓰므로 원격·로컬 어느 쪽이든 같은 규약이다.
        """
        run_dir = Path(ctx.run_dir or ctx.out_root)
        thumb_dir = run_dir / "thumbs"
        thumb_dir.mkdir(parents=True, exist_ok=True)

        items: List[Dict[str, Any]] = []
        for render in renders:
            variant_id = str(render.get("id") or "variant")
            png = thumb_dir / f"{variant_id}.png"
            svg = render.get("svg")
            if svg and Path(str(svg)).is_file():
                ctx.convert(
                    Path(str(svg)), png, CONTACT_THUMB_WIDTH, CONTACT_THUMB_HEIGHT
                )
            items.append(
                {
                    "id": variant_id,
                    "png": str(png) if png.is_file() else None,
                    "style": render.get("style"),
                    "layout": render.get("layout"),
                    "theme": render.get("theme"),
                    "breakpoint": render.get("breakpoint"),
                    "direction": render.get("direction"),
                    "axes": render.get("axes"),
                    "asset": render.get("asset"),
                    "motifs": render.get("motifs"),
                }
            )

        return contact_sheet_module.compose(
            items,
            out=run_dir / "contact-sheet.png",
            run_id=str(state.get("run_id") or run_dir.name),
            seed=str(spec.get("seed") or ""),
            brief=str(state.get("brief") or state.get("content") or ""),
        )

    def gates(self) -> List[base.Gate]:
        """web은 그래프의 critic/gate가 판정한다(profile 전용 하드 게이트 없음)."""
        return []

    def pack(
        self,
        items: Sequence[Mapping[str, Any]],
        spec: Mapping[str, Any],
        state: Mapping[str, Any],
    ) -> Dict[str, Any]:
        ctx = base.context_from_state(state)
        run_dir = Path(ctx.run_dir or ctx.out_root)
        pack_dir = run_dir / "pack"
        pack_dir.mkdir(parents=True, exist_ok=True)

        # 프리셋 해석: spec 값 → platform 프리셋 → generic. spec이 항상 이긴다.
        preset, preset_warnings = presets.resolve_for_spec(spec)
        width = int(spec.get("image_width") or preset.image_width)
        max_height = int(spec.get("max_height") or preset.max_height)
        quality = int(spec.get("jpg_quality") or preset.jpg_quality)
        formats = presets.formats_for_spec(spec, preset)
        naming = str(spec.get("naming") or preset.naming)
        board_spec = spec.get("board")
        board_enabled = preset.board if board_spec is None else bool(board_spec)
        options = {o["id"]: o for o in state.get("options") or []}
        skipped_assets, preflight = aggregate_preflight(items)
        contact_sheet_path = state.get("contact_sheet")
        # 공간 아키타입 다양성(스킨 복제 감지). 계획 변주가 있으면 그것을, 없으면
        # 렌더에서 계산한다. meta 스키마는 덧붙이기만 한다(기존 소비처는 무시 가능).
        plan_variants = state.get("variants") or state.get("renders") or list(items)
        archetype_summary = self.plan_archetype_summary(plan_variants)
        artwork_type = resolve_artwork_type(spec) or next(
            (
                normalize_artwork_type(v.get("artwork_type"))
                for v in plan_variants
                if isinstance(v, Mapping)
                and normalize_artwork_type(v.get("artwork_type"))
            ),
            None,
        )

        packed: List[Dict[str, Any]] = []
        for index, render in enumerate(items, start=1):
            variant_id = render["id"]
            svg = Path(render["svg"])
            stem = presets.filename(naming, variant_id, index)
            png = pack_dir / f"{stem}.png"
            jpg = pack_dir / f"{stem}.jpg"
            ctx.convert(svg, png, width, max_height)
            if "jpg" in formats:
                ctx.jpeg(png, jpg, quality)
            option = options.get(variant_id) or render
            packed.append(
                {
                    "id": variant_id,
                    "direction": option.get("direction"),
                    "style": render.get("style"),
                    "theme": render.get("theme"),
                    "svg": str(svg),
                    "png": str(png),
                    "jpg": str(jpg) if jpg.is_file() else None,
                    "png_size": png.stat().st_size,
                    "jpg_size": jpg.stat().st_size if jpg.is_file() else 0,
                    "sha256": core_artifacts.sha256_file(png),
                    "description": _describe(state, option),
                }
            )

        # 엔트리 보드 — 프리셋이 요구할 때만. 선택 1순위 엔트리를 표지로 쓴다.
        board_row: Optional[Dict[str, Any]] = None
        if board_enabled and packed:
            first = packed[0]
            board_path = pack_dir / "board.png"
            board_row = board_module.compose(
                image=Path(first["png"]),
                out=board_path,
                platform=spec.get("platform") or preset.id,
                direction=str(first.get("direction") or ""),
                style=str(first.get("style") or ""),
                theme=str(first.get("theme") or ""),
                description=str(first.get("description") or ""),
                entry_id=str(first["id"]),
            )

        meta = {
            "platform": spec.get("platform"),
            "preset": preset.id,
            "preset_warnings": preset_warnings,
            "brief": state.get("brief", ""),
            "seed": spec.get("seed"),
            "image_width": width,
            "max_height": max_height,
            "jpg_quality": quality,
            "formats": list(formats),
            "naming": naming,
            "variants_total": len(state.get("variants") or []),
            "rendered_total": len(state.get("renders") or []),
            "selected_total": len(packed),
            "board": board_row,
            "contact_sheet": contact_sheet_path,
            "skipped_assets": skipped_assets,
            "preflight": preflight,
            "layout_archetypes": archetype_summary,
            "artwork_type": artwork_type,
            "items": packed,
        }
        (pack_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        lines = [f"# 엔트리 팩 — {spec.get('platform')}", ""]
        if skipped_assets:
            lines += [skip_warning_line(skipped_assets), ""]
        if contact_sheet_path and Path(str(contact_sheet_path)).is_file():
            lines += [f"- 콘택트 시트: `{Path(str(contact_sheet_path)).name}`", ""]
        if board_row:
            lines += [
                f"- 보드: `board.png` ({board_row['width']}×{board_row['height']}, "
                f"{board_row['bytes']:,}B)",
                "",
            ]
        for item in packed:
            lines += [
                f"## {item['id']}",
                f"- 방향: {item['direction']}",
                f"- 스타일: {item['style']} ({item['theme']})",
                f"- PNG: `{Path(item['png']).name}` ({item['png_size']:,}B)",
                f"- JPG: `{Path(item['jpg']).name}` ({item['jpg_size']:,}B)"
                if item.get("jpg")
                else "- JPG: 없음(프리셋 형식에 포함되지 않음)",
                "",
                item["description"],
                "",
            ]
        (pack_dir / "entry.md").write_text("\n".join(lines), encoding="utf-8")

        artifact_paths: List[Any] = []
        for item in packed:
            artifact_paths += [item["svg"], item["png"]]
            if item.get("jpg"):
                artifact_paths.append(item["jpg"])
        if board_row:
            artifact_paths.append(board_row["path"])
        if contact_sheet_path:
            artifact_paths.append(contact_sheet_path)
        artifact_paths += [pack_dir / "meta.json", pack_dir / "entry.md"]
        manifest = base.run_manifest(
            state,
            run_dir,
            base.collect_artifacts(artifact_paths, run_dir),
            kind="entry_pack",
        )
        # 스키마는 그대로 두고 meta에만 덧붙인다(기존 소비처는 무시해도 된다).
        manifest["meta"] = {
            **dict(manifest.get("meta") or {}),
            "skipped_assets": skipped_assets,
            "preflight": preflight,
        }
        manifest_path = core_artifacts.write_manifest(run_dir, manifest)

        return {
            "dir": str(pack_dir),
            "items": packed,
            "meta": str(pack_dir / "meta.json"),
            "manifest": str(manifest_path),
            "manifest_digest": core_artifacts.manifest_digest(manifest),
            "contact_sheet": contact_sheet_path,
            "skipped_assets": skipped_assets,
            "preflight": preflight,
        }

    def mockups(
        self, items: Sequence[Mapping[str, Any]], spec: Mapping[str, Any]
    ) -> List[Dict[str, Any]]:
        if not items:
            return []
        mock_dir = Path(
            spec.get("mockup_dir") or Path(items[0]["png"]).parent / "mockups"
        )
        mock_dir.mkdir(parents=True, exist_ok=True)

        rows: List[Dict[str, Any]] = []
        for item in items:
            card = mock_dir / f"{item['id']}-card.png"
            _card_mockup(Path(item["png"]), card, item.get("direction") or item["id"])
            poster = mock_dir / f"{item['id']}-poster.png"
            _poster_mockup(Path(item["png"]), poster)
            rows.append(
                {
                    "id": item["id"],
                    "card": str(card),
                    "poster": str(poster),
                    "card_sha256": core_artifacts.sha256_file(card),
                }
            )
        return rows
