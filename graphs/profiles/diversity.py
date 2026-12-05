"""변주 다양성 쿼터 · 특징 거리 중복 교체 · 자산 반복 억제 (T6 / GRAPH-40).

변주 상한(`variant_cap`)만 올렸을 때 `styles_per_direction` 기본값(2) 때문에
개수가 모자라거나, 레이아웃·여백·색·자산이 거의 같은 후보가 반복되는 문제를 막는다.
"""

from __future__ import annotations

import math
from collections import Counter, OrderedDict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

DEFAULT_MIN_FEATURE_DISTANCE = 0.25
DEFAULT_MAX_ASSET_REUSE = 2

# ---------------------------------------------------------------------------
# 공간 레이아웃 아키타입 — 스킨(색·폰트)과 구분되는 '블록 기하'
# ---------------------------------------------------------------------------
#: 같은 아키타입이면 스킨이 달라도 같은 골격이다. 다양성 측정과 라우팅 가드의
#: 단일 정본을 여기 둔다(`web`이 순환 import 없이 재사용한다).
ARCHETYPE_FULL_BLEED = "full-bleed"
ARCHETYPE_EDITORIAL_OVERLAP = "editorial-overlap"
ARCHETYPE_ASYMMETRIC_SPLIT = "asymmetric-split"
ARCHETYPE_BENTO = "bento"
ARCHETYPE_PEDESTAL = "pedestal"
ARCHETYPE_CENTER = "center"

#: 렌더러 layout 키·구도 이름 → 공간 아키타입. 모르는 값은 None.
LAYOUT_ARCHETYPES: Dict[str, str] = {
    # 전면 배경 오버레이(사진이 화면을 덮는다)
    "full-bleed-scrim": ARCHETYPE_FULL_BLEED,
    # 큰 사진 위에 표면 카드가 겹치는 편집 구성
    "editorial-overlap": ARCHETYPE_EDITORIAL_OVERLAP,
    # 비대칭 분할(텍스트/이미지 좌우, 프레임·거울상 포함)
    # `asymmetric-split-4-6`은 sonagi-assets `render_recipe.py`가 실제로 렌더하는
    # 비대칭 4:6 분할 레시피 키다(axes.json `layout`/`archetype` 축).
    "asymmetric-split-4-6": ARCHETYPE_ASYMMETRIC_SPLIT,
    "split": ARCHETYPE_ASYMMETRIC_SPLIT,
    "split-framed": ARCHETYPE_ASYMMETRIC_SPLIT,
    "split-cards": ARCHETYPE_ASYMMETRIC_SPLIT,
    "split-reverse": ARCHETYPE_ASYMMETRIC_SPLIT,
    "split-columns": ARCHETYPE_ASYMMETRIC_SPLIT,
    "split-list": ARCHETYPE_ASYMMETRIC_SPLIT,
    "sidebar-rail": ARCHETYPE_ASYMMETRIC_SPLIT,
    "editorial-3col": ARCHETYPE_ASYMMETRIC_SPLIT,
    "asymmetric": ARCHETYPE_ASYMMETRIC_SPLIT,
    "asymmetric-list": ARCHETYPE_ASYMMETRIC_SPLIT,
    "asymmetric-2col": ARCHETYPE_ASYMMETRIC_SPLIT,
    # 벤토/매거진 그리드
    "bento-index": ARCHETYPE_BENTO,
    "magazine-grid": ARCHETYPE_BENTO,
    "modular-bento": ARCHETYPE_BENTO,
    # 넓은 밝은 캔버스 위의 고대비 블록(포스터/페데스탈)
    "poster": ARCHETYPE_PEDESTAL,
    "poster-cards": ARCHETYPE_PEDESTAL,
    "gallery-pedestal": ARCHETYPE_PEDESTAL,
    # 중앙 정렬 히어로
    "center-cards": ARCHETYPE_CENTER,
    "center-cards-plain": ARCHETYPE_CENTER,
    "single-column-focus": ARCHETYPE_CENTER,
    "center": ARCHETYPE_CENTER,
}

ALL_ARCHETYPES: Tuple[str, ...] = (
    ARCHETYPE_FULL_BLEED,
    ARCHETYPE_EDITORIAL_OVERLAP,
    ARCHETYPE_ASYMMETRIC_SPLIT,
    ARCHETYPE_BENTO,
    ARCHETYPE_PEDESTAL,
    ARCHETYPE_CENTER,
)


def layout_archetype(value: Any) -> Optional[str]:
    """layout 키·구도 이름·특징 벡터 토큰 → 공간 아키타입. 모르면 None.

    `variant_feature_vector`의 layout 축은 `layout|breakpoint` 형태이므로
    첫 토큰만 본다.
    """
    token = _norm_token(value)
    if not token:
        return None
    token = token.split("|", 1)[0]
    return LAYOUT_ARCHETYPES.get(token)


def spatial_archetype(
    item: Mapping[str, Any], style_meta: Optional[Mapping[str, Any]] = None
) -> Optional[str]:
    """후보/렌더 하나의 공간 아키타입. 명시 `layout_archetype`이 있으면 우선."""
    explicit = _norm_token(item.get("layout_archetype"))
    if explicit:
        return explicit
    for key in ("layout", "composition"):
        found = layout_archetype(item.get(key))
        if found:
            return found
    if isinstance(style_meta, Mapping):
        axes = style_meta.get("axes")
        if isinstance(axes, Mapping):
            found = layout_archetype(axes.get("layout"))
            if found:
                return found
    axes = item.get("axes")
    if isinstance(axes, Mapping):
        found = layout_archetype(axes.get("layout"))
        if found:
            return found
    return None


def archetype_counts(
    items: Sequence[Mapping[str, Any]],
    style_lookup: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Counter:
    """공간 아키타입별 후보 수(결정론 순서는 호출부가 정렬)."""
    lookup = style_lookup or {}
    counts: Counter = Counter()
    for item in items:
        style_meta = lookup.get(str(item.get("style_id") or "")) or lookup.get(
            str(item.get("style") or "")
        )
        found = spatial_archetype(item, style_meta)
        if found:
            counts[found] += 1
    return counts


def round_robin_by_direction(
    candidates: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """방향(방향 index)별로 후보를 라운드로빈 재정렬한다.

    기본 후보 순서는 방향 0의 변주를 모두 앞에 둔다. 그러면 상한(`variant_cap`)이
    작을 때 앞쪽 방향이 cap을 다 먹어 뒤쪽 방향(아키타입)이 통째로 사라진다 —
    line_art가 5개 아키타입을 가져도 3개만 남는 문제의 원인이다. 각 방향의
    첫 후보를 먼저, 그다음 두 번째 후보를 번갈아 놓아, cap이 작아도 모든
    방향(아키타입)이 최소 1개는 대표되게 한다(결정론, 입력 순서 보존).

    방향 index가 없는 후보는 맨 뒤에 원래 순서대로 붙인다.
    """
    buckets: "OrderedDict[int, List[Dict[str, Any]]]" = OrderedDict()
    leftovers: List[Dict[str, Any]] = []
    for item in candidates:
        raw = item.get("direction_index")
        if raw is None:
            leftovers.append(dict(item))
            continue
        buckets.setdefault(int(raw), []).append(dict(item))
    ordered: List[Dict[str, Any]] = []
    round_index = 0
    while True:
        progressed = False
        for rows in buckets.values():
            if round_index < len(rows):
                ordered.append(rows[round_index])
                progressed = True
        if not progressed:
            break
        round_index += 1
    ordered.extend(leftovers)
    return ordered


def archetype_summary(
    items: Sequence[Mapping[str, Any]],
    style_lookup: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """계획/팩 메타에 남길 공간 아키타입 다양성 요약.

    - `distinct`: 서로 다른 아키타입 수
    - `counts`: 아키타입 → 개수(키 정렬)
    - `dominant_share`: 가장 많은 아키타입 점유율(0~1, 스킨 복제 감지)
    - `skin_only_clone`: 3개 이상인데 아키타입이 하나뿐이면 True(공간 복제 의심)
    """
    counts = archetype_counts(items, style_lookup)
    total = sum(counts.values())
    distinct = len(counts)
    dominant = max(counts.values()) if counts else 0
    dominant_share = round(dominant / total, 4) if total else 0.0
    return {
        "total": total,
        "distinct": distinct,
        "counts": {key: counts[key] for key in sorted(counts)},
        "dominant_share": dominant_share,
        "skin_only_clone": bool(total >= 3 and distinct == 1),
    }


def resolve_styles_per_direction(
    variant_cap: int,
    direction_count: int,
    *,
    combos_per_style: int = 1,
    explicit: Any = None,
) -> int:
    """`variant_cap`에서 방향당 스타일 수를 자동 산출한다.

    명시적으로 `styles_per_direction`이 주어지면 그 값을 존중한다(최소 1).
    """
    if explicit is not None:
        return max(1, int(explicit))
    cap = max(1, int(variant_cap))
    dirs = max(1, int(direction_count))
    combos = max(1, int(combos_per_style))
    needed_styles = math.ceil(cap / combos)
    return max(1, math.ceil(needed_styles / dirs))


def _norm_token(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ",".join(str(v).strip().lower() for v in value if str(v).strip())
    return str(value).strip().lower()


def extract_asset_key(
    item: Mapping[str, Any], style_meta: Optional[Mapping[str, Any]] = None
) -> str:
    """후보 또는 스타일 메타에서 대표 자산 식별자를 뽑는다."""
    for src in (item, style_meta or {}):
        for key in ("asset", "image", "hero_image", "media_asset", "motif_asset"):
            val = _norm_token(src.get(key))
            if val:
                return val
        assets = src.get("assets")
        if (
            isinstance(assets, Sequence)
            and not isinstance(assets, (str, bytes))
            and assets
        ):
            val = _norm_token(assets[0])
            if val:
                return val
    axes = item.get("axes") or (style_meta or {}).get("axes") or {}
    if isinstance(axes, Mapping):
        val = _norm_token(axes.get("asset") or axes.get("image"))
        if val:
            return val
    return ""


def variant_feature_vector(
    item: Mapping[str, Any], style_meta: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    """레이아웃·여백·색·자산 4축의 정규화된 특징 벡터를 만든다."""
    axes: Dict[str, Any] = {}
    if isinstance(style_meta, Mapping) and isinstance(style_meta.get("axes"), Mapping):
        axes.update(style_meta["axes"])
    if isinstance(item.get("axes"), Mapping):
        axes.update(item["axes"])

    layout = "|".join(
        part
        for part in (
            _norm_token(
                axes.get("layout") or item.get("layout") or item.get("composition")
            ),
            _norm_token(item.get("breakpoint")),
        )
        if part
    )
    spacing = "|".join(
        part
        for part in (
            _norm_token(axes.get("ornament") or item.get("spacing")),
            _norm_token(axes.get("type")),
        )
        if part
    )
    if item.get("whitespace_ratio") is not None:
        try:
            bucket = round(float(item["whitespace_ratio"]) * 10)
            spacing = f"{spacing}|ws:{bucket}" if spacing else f"ws:{bucket}"
        except (TypeError, ValueError):
            pass

    color = "|".join(
        part
        for part in (
            _norm_token(axes.get("palette") or item.get("palette")),
            _norm_token(item.get("theme")),
        )
        if part
    )
    asset = extract_asset_key(item, style_meta)
    if not asset and item.get("motifs"):
        asset = _norm_token(item.get("motifs"))

    return {
        "layout": layout,
        "spacing": spacing,
        "color": color,
        "asset": asset,
    }


def _axis_distance(a: str, b: str) -> float:
    if a == b:
        return 0.0
    if not a or not b:
        return 0.5
    tokens_a = {t for t in a.replace("|", ",").split(",") if t}
    tokens_b = {t for t in b.replace("|", ",").split(",") if t}
    if not tokens_a or not tokens_b:
        return 1.0
    union = tokens_a | tokens_b
    inter = tokens_a & tokens_b
    return 1.0 - (len(inter) / len(union))


def feature_distance(vec_a: Mapping[str, Any], vec_b: Mapping[str, Any]) -> float:
    """두 특징 벡터 간의 정규화된 쌍별 거리 (0.0 ~ 1.0)."""
    axes = ("layout", "spacing", "color", "asset")
    total = sum(
        _axis_distance(str(vec_a.get(k, "")), str(vec_b.get(k, ""))) for k in axes
    )
    return round(total / len(axes), 4)


def _pick_replacement_asset(
    asset_pool: Sequence[str],
    asset_counts: Counter,
    max_reuse: int,
) -> Optional[str]:
    """N회 미만으로 쓰인 대체 자산을 고른다."""
    candidates = [a for a in asset_pool if asset_counts[a] < max_reuse]
    if not candidates:
        return None
    candidates.sort(key=lambda a: (asset_counts[a], a))
    return candidates[0]


def select_diverse_variants(
    candidates: Sequence[Mapping[str, Any]],
    *,
    cap: int,
    style_lookup: Optional[Mapping[str, Mapping[str, Any]]] = None,
    min_distance: float = DEFAULT_MIN_FEATURE_DISTANCE,
    max_asset_reuse: int = DEFAULT_MAX_ASSET_REUSE,
    asset_pool: Optional[Sequence[str]] = None,
    replacements: Optional[Sequence[Mapping[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """쌍별 특징 거리와 자산 반복 상한을 적용해 다양한 후보를 고른다.

    최소 거리 미달이거나 같은 자산이 `max_asset_reuse` 이상 쓰인 후보는
    대체 후보 풀(`replacements` 또는 뒤쪽 후보)에서 기준을 만족하는 후보로 교체한다.
    기준을 만족하는 대체 후보가 없으면 원래 순서를 유지해 방향 균형을 지킨다.
    """
    cap = max(0, int(cap))
    if cap == 0 or not candidates:
        return []

    lookup = style_lookup or {}
    pool_assets = [str(a) for a in (asset_pool or ()) if str(a).strip()]

    def _layout_token(item: Mapping[str, Any]) -> str:
        return _norm_token(item.get("layout") or item.get("composition"))

    def _prepare(
        raw: Mapping[str, Any],
    ) -> Tuple[Dict[str, Any], Optional[Mapping[str, Any]]]:
        cand = dict(raw)
        style_meta = lookup.get(str(cand.get("style_id") or "")) or lookup.get(
            str(cand.get("style") or "")
        )
        if (
            style_meta
            and "axes" not in cand
            and isinstance(style_meta.get("axes"), Mapping)
        ):
            cand["axes"] = dict(style_meta["axes"])
        token = _layout_token(cand)
        if token:
            axes = dict(cand.get("axes") or {})
            axes["layout"] = token
            cand["axes"] = axes
        return cand, style_meta

    def _is_exempt_pair(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
        if a.get("style") != b.get("style") or a.get("breakpoint") != b.get(
            "breakpoint"
        ):
            return False
        la, lb = _layout_token(a), _layout_token(b)
        if la and lb and la != lb:
            return True
        if la == lb and a.get("theme") != b.get("theme"):
            return True
        return False

    def _passes(
        cand: Dict[str, Any],
        style_meta: Optional[Mapping[str, Any]],
        selected_items: Sequence[Mapping[str, Any]],
        selected_vecs: Sequence[Dict[str, Any]],
        asset_counts: Counter,
    ) -> Tuple[bool, Dict[str, Any], str]:
        asset_key = extract_asset_key(cand, style_meta)
        if (
            asset_key
            and max_asset_reuse > 0
            and asset_counts[asset_key] >= max_asset_reuse
        ):
            replacement_asset = _pick_replacement_asset(
                pool_assets, asset_counts, max_asset_reuse
            )
            if replacement_asset:
                cand["asset"] = replacement_asset
                asset_key = replacement_asset
            else:
                return False, variant_feature_vector(cand, style_meta), asset_key
        vec = variant_feature_vector(cand, style_meta)
        if selected_vecs and min_distance > 0:
            dists = [
                feature_distance(vec, sv)
                for sc, sv in zip(selected_items, selected_vecs)
                if not _is_exempt_pair(cand, sc)
            ]
            if dists and min(dists) < min_distance:
                return False, vec, asset_key
        return True, vec, asset_key

    selected: List[Dict[str, Any]] = []
    selected_vecs: List[Dict[str, Any]] = []
    selected_keys = set()
    asset_counts: Counter = Counter()
    deferred: List[Tuple[Dict[str, Any], Dict[str, Any], str]] = []
    extra_pool = list(replacements or ())

    for raw in candidates:
        cand, style_meta = _prepare(raw)
        key = (
            cand.get("style"),
            _layout_token(cand),
            cand.get("breakpoint"),
            cand.get("theme"),
        )
        if key in selected_keys:
            continue

        ok, vec, asset_key = _passes(
            cand, style_meta, selected, selected_vecs, asset_counts
        )
        if not ok:
            # 대체 후보 풀에서 조건을 만족하는 첫 후보를 찾는다.
            replaced = False
            for r_idx, r_raw in enumerate(extra_pool):
                r_cand, r_meta = _prepare(r_raw)
                r_key = (
                    r_cand.get("style"),
                    _layout_token(r_cand),
                    r_cand.get("breakpoint"),
                    r_cand.get("theme"),
                )
                if r_key in selected_keys:
                    continue
                r_ok, r_vec, r_asset = _passes(
                    r_cand, r_meta, selected, selected_vecs, asset_counts
                )
                if r_ok:
                    if "direction" in cand and "direction" not in r_cand:
                        r_cand["direction"] = cand["direction"]
                    if "direction_index" in cand and "direction_index" not in r_cand:
                        r_cand["direction_index"] = cand["direction_index"]
                    # 방향 구도 메타를 잃지 않게 그대로 옮긴다. 대체 후보가 같은
                    # 골격으로 되돌아가면 구도 다양성이 사라지기 때문이다.
                    for meta_key in (
                        "composition",
                        "image_role",
                        "scrim_mood",
                        "raster_policy",
                        "raster_soft_contrast",
                        "hero_illustration",
                    ):
                        if meta_key in cand and meta_key not in r_cand:
                            r_cand[meta_key] = cand[meta_key]
                    if (
                        cand.get("layout")
                        and not r_cand.get("layout")
                        and r_cand.get("breakpoint") == cand.get("breakpoint")
                    ):
                        r_cand["layout"] = cand["layout"]
                    if r_asset:
                        r_cand.setdefault("asset", r_asset)
                        asset_counts[r_asset] += 1
                    selected.append(r_cand)
                    selected_vecs.append(r_vec)
                    selected_keys.add(r_key)
                    extra_pool.pop(r_idx)
                    replaced = True
                    break
            if not replaced:
                deferred.append((cand, vec, asset_key))
            if len(selected) >= cap:
                return selected
            continue

        if asset_key:
            cand.setdefault("asset", asset_key)
            asset_counts[asset_key] += 1
        selected.append(cand)
        selected_vecs.append(vec)
        selected_keys.add(key)
        if len(selected) >= cap:
            return selected

    # 기준을 만족하는 대체 후보가 없었을 때는 원래 순서대로 보류 후보를 채워 방향 균형을 유지한다.
    for cand, vec, asset_key in deferred:
        if len(selected) >= cap:
            break
        key = (
            cand.get("style"),
            _layout_token(cand),
            cand.get("breakpoint"),
            cand.get("theme"),
        )
        if key in selected_keys:
            continue
        if (
            asset_key
            and max_asset_reuse > 0
            and asset_counts[asset_key] >= max_asset_reuse
        ):
            replacement_asset = _pick_replacement_asset(
                pool_assets, asset_counts, max_asset_reuse
            )
            if replacement_asset:
                cand["asset"] = replacement_asset
                asset_key = replacement_asset
        if asset_key:
            cand.setdefault("asset", asset_key)
            asset_counts[asset_key] += 1
        selected.append(cand)
        selected_vecs.append(vec)
        selected_keys.add(key)

    return selected


def diversity_summary(
    items: Sequence[Mapping[str, Any]],
    *,
    min_distance: float = DEFAULT_MIN_FEATURE_DISTANCE,
) -> Dict[str, Any]:
    """후보/렌더 목록의 다양성 점수와 중복 그룹 수를 계산한다."""
    total = len(items)
    if total == 0:
        return {
            "total": 0,
            "unique_groups": 0,
            "duplicate_groups": 0,
            "duplicate_items": 0,
            "diversity_score": 100,
        }

    vecs = [variant_feature_vector(item) for item in items]
    parent = list(range(total))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(total):
        for j in range(i + 1, total):
            if feature_distance(vecs[i], vecs[j]) < min_distance:
                union(i, j)

    groups: Counter = Counter(find(i) for i in range(total))
    unique_groups = len(groups)
    duplicate_groups = sum(1 for size in groups.values() if size >= 2)
    duplicate_items = total - unique_groups
    diversity_score = round((unique_groups / total) * 100)

    return {
        "total": total,
        "unique_groups": unique_groups,
        "duplicate_groups": duplicate_groups,
        "duplicate_items": duplicate_items,
        "diversity_score": diversity_score,
    }
