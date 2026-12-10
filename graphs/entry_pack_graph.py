"""Entry Pack Graph — 콘테스트 엔트리를 위한 변주·검증·포장 파이프라인.

입상 전 단계가 목표다. 납품(소유권 이전)용 원본이 아니라 **심사용 제출물**을 만든다.

```
브리프
  │
  ▼
spec      플랫폼·규격·톤·시드 확정 (결정론)
  │
  ▼
knowledge SearXNG 레퍼런스 + llm-wiki 원칙 + 카탈로그 규모
  │
  ▼
direction LLM 3~5 방향 (모티프·시각 언어)
  │
  ▼
variants  방향 × 스타일 × 테마 → 후보 (시드 고정, 재현 가능)
  │
  ▼
render    render_recipe (결정론 렌더)
  │
  ▼
critic    lint_render (대비·겹침·라이선스·계약)
  │
  ▼
gate      상위 N 선별 (FAIL 제외)
  │
  ▼
hitl      사람이 선택 (interrupt)
  │
  ▼
pack      PNG·JPG·설명문·meta.json
  │
  ▼
mockup    평면 목업 (카드·포스터)
```

사용::

    from graphs.entry_pack_graph import build_entry_pack_graph

    graph = build_entry_pack_graph(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "entry-1"}}
    graph.invoke({
        "brief": "핸드메이드 티 브랜드 랜딩 — 차분하고 고급스러운, 웹",
        "spec": {"platform": "99designs", "image_width": 2000},
    }, config)
    # hitl에서 멈춘다. state["options"]를 보고 selection을 넣어 재개.
    graph.update_state(config, {"selection": ["variant-id", ...]})
    graph.invoke(None, config)
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, TypedDict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from langchain_core.prompts import ChatPromptTemplate  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402

import craft  # noqa: E402
from graphs.adapters import wireframes as _wireframes  # noqa: E402
from graphs.core import artifacts as core_artifacts  # noqa: E402
from graphs.core import env as core_env  # noqa: E402
from graphs.core import exec as core_exec  # noqa: E402
from graphs.core import hitl as _hitl  # noqa: E402
from graphs.llm import chat_model  # noqa: E402
from graphs.profiles import base as profiles_base  # noqa: E402
from graphs.profiles import contact_sheet as _contact_sheet  # noqa: E402
from graphs.profiles import presets as profile_presets
from graphs.taste import ledger as taste_ledger
from graphs.taste import profile as taste_profile
from graphs.taste import rank as taste_rank  # noqa: E402
from graphs.profiles.base import svg_size as _svg_size  # noqa: E402
from graphs.profiles.base import svg_width as _svg_width  # noqa: E402
from graphs.profiles.web import WebProfile  # noqa: E402
from graphs.profiles.web import ARTWORK_DIRECTION_COUNT  # noqa: E402
from graphs.profiles.web import assign_distinct_compositions as _assign_compositions  # noqa: E402
from graphs.profiles.web import (
    compositions_for_archetypes as _compositions_for_archetypes,
)  # noqa: E402
from graphs.profiles.web import direction_text as _direction_text  # noqa: E402
from graphs.profiles.web import fallback_direction as _fallback_direction  # noqa: E402
from graphs.profiles.web import fallback_directions as _fallback_directions  # noqa: E402
from graphs.profiles.web import layouts_for_archetypes as _layouts_for_archetypes  # noqa: E402
from graphs.profiles.web import resolve_artwork_type as _resolve_artwork_type  # noqa: E402

#: 경로·주소는 core/env가 단일 정의한다. 여기 이름은 기존 호출부·테스트를 위한 얇은
#: 별칭일 뿐, 기본값을 다시 선언하지 않는다(`SONAGI_ENTRY_OUT` 별칭은 core가 안다).
_PATHS = core_env.load_paths()

ASSETS_DIR: Path = _PATHS.assets_dir
CATALOG: Path = _PATHS.catalog
TOKENS: Path = _PATHS.tokens
WIKI_DIR: Path = _PATHS.wiki_dir
OUT_ROOT: Path = core_env.out_root("entry_pack")
SEARXNG_URL: str = _PATHS.searxng_url
VECTORCRAFT: str = _PATHS.vectorcraft

DEFAULT_SPEC: Dict[str, Any] = WebProfile().defaults()


class EntryState(TypedDict, total=False):
    brief: str
    content: Optional[str]
    spec: Dict[str, Any]
    ir: Dict[str, Any]
    knowledge: Dict[str, Any]
    directions: List[Dict[str, Any]]
    variants: List[Dict[str, Any]]
    recipe: Optional[str]
    renders: List[Dict[str, Any]]
    contact_sheet: Optional[str]
    timings: Dict[str, float]
    critiques: List[Dict[str, Any]]
    options: List[Dict[str, Any]]
    taste_profile: Dict[str, Any]
    taste_ab: Dict[str, Any]
    taste_explanations: List[str]
    selection: List[str]
    approval_status: str  # "pending" | "approved"
    entry: Dict[str, Any]
    mockups: List[Dict[str, Any]]
    run_id: str
    status: str
    # 흑백 뼈대 브레이크(#161) — 모두 옵션. 비-wireframe 실행은 이 키를 만들지 않는다.
    fidelity: str
    wireframes: List[Dict[str, Any]]
    wireframe_gate: Dict[str, Any]
    wireframe_selection: List[Dict[str, Any]]
    wireframe_selected_ids: List[str]
    wireframe_contact_sheet: Optional[str]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(args, timeout: int = 300) -> str:
    """core/exec로 실행한다. 실패는 `CommandError`(RuntimeError)로 올라온다.

    호출부·테스트가 monkeypatch할 수 있도록 얇은 래퍼만 남긴다.
    """
    result = core_exec.run([str(arg) for arg in args], timeout=timeout, cwd=ASSETS_DIR)
    return result.stdout


def _artifact_entry(path: Any, root: Path) -> Optional[Dict[str, Any]]:
    """manifest 항목 하나(profile 공통 구현으로 위임)."""
    return profiles_base.artifact_entry(path, root)


def _collect_artifacts(paths: List[Any], root: Path) -> List[Dict[str, Any]]:
    """경로 목록 → manifest 산출물 항목(중복 제거, 순서 유지)."""
    return profiles_base.collect_artifacts(paths, root)


def _build_manifest(
    state: EntryState,
    run_dir: Path,
    artifacts: List[Dict[str, Any]],
    *,
    status: str = "ok",
) -> Dict[str, Any]:
    """입력 지문(브리프 해시·시드·spec 해시)과 산출물 해시를 담은 run manifest."""
    return profiles_base.run_manifest(
        state, run_dir, artifacts, kind="entry_pack", status=status
    )


def _profile_context(run_dir: Optional[Path] = None) -> profiles_base.ProfileContext:
    """지금 이 모듈의 실행 훅으로 컨텍스트를 만든다(테스트 monkeypatch 전파)."""
    return profiles_base.ProfileContext(
        run=_run,
        convert_png=_convert_png,
        to_jpg=_to_jpg,
        out_root=OUT_ROOT,
        assets_dir=ASSETS_DIR,
        catalog=CATALOG,
        tokens=TOKENS,
        run_dir=run_dir,
    )


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------


def spec_node(state: EntryState) -> Dict[str, Any]:
    """브리프를 IR로 바꾸고 플랫폼·규격·시드 기본값을 확정한다."""
    raw = state.get("brief") or state.get("content") or ""
    ir = craft.parse_brief(raw)
    raw_spec = dict(state.get("spec") or {})
    # profile 해석은 기본값 병합보다 먼저 — web/print가 서로 다른 기본값을 갖는다.
    profile = profiles_base.profile_for_spec(raw_spec)
    # 우선순위: profile 기본값 < 플랫폼 프리셋 < raw spec.
    # 프리셋을 raw spec에 먼저 적용해야 profile 기본값(image_width·max_height·
    # jpg_quality)이 프리셋 값을 덮어쓰지 않는다. platform이 없으면 apply()가
    # 아무것도 채우지 않으므로 기존 동작과 같다.
    if raw_spec.get("platform"):
        platform_spec, _, _ = profile_presets.apply(raw_spec)
    else:
        platform_spec = dict(raw_spec)
    spec = dict(profile.defaults())
    spec.update(platform_spec)
    spec.update(raw_spec)
    spec["tones"] = list(spec.get("tones") or ir.get("tones") or ["편집"])
    spec["media"] = spec.get("media") or ir.get("media", "web")
    if "themes" not in spec:
        spec["themes"] = ["light", "dark"] if spec["media"] == "web" else ["light"]
    if "breakpoints" not in spec:
        spec["breakpoints"] = ["desktop"] if spec["media"] == "web" else ["mobile"]
    if not spec.get("seed"):
        spec["seed"] = hashlib.sha1(str(raw).encode("utf-8")).hexdigest()[:8]
    # 보강 훅: profile이 브리프를 spec에 주입할 수 있다(brand explore).
    enrich = getattr(profile, "enrich_spec", None)
    if callable(enrich):
        spec = enrich(spec, str(raw))
    # 선택 훅: profile이 입력을 먼저 검증하면 knowledge·LLM 호출 전에 멈춘다.
    validate = getattr(profile, "validate", None)
    if callable(validate):
        validate(spec)
    run_id = state.get("run_id") or f"entry-{uuid.uuid4().hex[:8]}"
    return {"ir": ir, "spec": spec, "run_id": run_id, "status": "specified"}


def _searxng(query: str, limit: int = 5) -> List[Dict[str, str]]:
    url = f"{SEARXNG_URL.rstrip('/')}/search?" + urllib.parse.urlencode(
        {"q": query, "format": "json"}
    )
    with urllib.request.urlopen(url, timeout=6) as resp:  # noqa: S310
        payload = json.loads(resp.read().decode("utf-8", "replace"))
    rows = payload.get("results") or []
    return [
        {"title": r.get("title", ""), "url": r.get("url", "")}
        for r in rows[:limit]
        if r.get("url")
    ]


def _wiki_notes(query: str, limit: int = 3) -> List[Dict[str, str]]:
    if not WIKI_DIR.is_dir():
        return []
    done = core_exec.run(
        ["rg", "-il", "--glob", "*.md", query, str(WIKI_DIR)],
        timeout=20,
        check=False,
    )
    notes = []
    for line in done.stdout.splitlines()[:limit]:
        path = Path(line)
        if not path.is_file():
            continue
        title = path.stem
        notes.append({"title": title, "path": str(path)})
    return notes


def knowledge_node(state: EntryState) -> Dict[str, Any]:
    """레퍼런스와 사내 원칙을 모은다. 실패해도 파이프라인은 계속 간다."""
    spec = state.get("spec") or {}
    if spec.get("skip_knowledge"):
        return {"knowledge": {"skipped": True}, "status": "knowledge_skipped"}

    ir = state.get("ir") or craft.parse_brief(state.get("brief", ""))
    query = " ".join(
        [ir.get("purpose", "")[:80], *[str(t) for t in ir.get("tones") or []]]
    ).strip()
    knowledge: Dict[str, Any] = {"query": query, "web": [], "wiki": [], "catalog": 0}
    errors = []

    try:
        knowledge["web"] = _searxng(f"{query} design reference")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"searxng: {str(exc)[:120]}")

    try:
        knowledge["wiki"] = _wiki_notes(ir.get("tones", ["디자인"])[0])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"wiki: {str(exc)[:120]}")

    try:
        if CATALOG.is_file():
            knowledge["catalog"] = len(
                json.loads(CATALOG.read_text(encoding="utf-8")).get("items", [])
            )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"catalog: {str(exc)[:120]}")

    if errors:
        knowledge["errors"] = errors
    return {"knowledge": knowledge, "status": "knowledge"}


def direction_node(state: EntryState) -> Dict[str, Any]:
    """LLM으로 서로 다른 시각 방향 3~5개를 만든다.

    방향마다 형태 모티프뿐 아니라 **공간 구도·이미지 역할·스크림 무드**까지
    기획한다. 변주 계획(`WebProfile.plan`)이 이 구도를 변주별 레이아웃으로
    바인딩해, 스킨만 다른 같은 골격이 반복되지 않게 한다.

    `--skip-llm`에서도 이미지 재료(`artwork_type`)를 알면 그 재료에 호환되는
    구도로 방향을 4개(공간 아키타입 다양성) 만든다 — `line_art`는 전면 배경을
    받지 않는다.
    """
    from graphs.profiles.base import ConceptOutput

    spec = state.get("spec") or {}
    ir = state.get("ir") or craft.parse_brief(state.get("brief", ""))
    artwork_type = _resolve_artwork_type(spec, ir)
    if artwork_type:
        spec = dict(spec)
        spec.setdefault("artwork_type", artwork_type)
    count = _direction_count(spec)
    if spec.get("skip_llm"):
        if artwork_type:
            # 재료를 알면 공간 아키타입이 겹치지 않게 최소 4방향을 만든다.
            count = max(count, ARTWORK_DIRECTION_COUNT)
        directions = _fallback_directions(ir, count, artwork_type=artwork_type)
        return {
            "directions": directions,
            "spec": spec,
            "status": "directions_fallback",
        }

    knowledge = state.get("knowledge") or {}
    refs = "; ".join(w.get("title", "") for w in knowledge.get("web") or [])
    notes = "\n".join(f"- {n['title']}" for n in knowledge.get("wiki") or [])
    brief = state.get("brief", "")
    if refs:
        brief = f"{brief}\n\n[레퍼런스]\n{refs}"
    if notes:
        brief = f"{brief}\n\n[사내 원칙]\n{notes}"

    llm = chat_model("ENTRY_DIRECTION_LLM_MODEL", temperature=0.4)
    structured = llm.with_structured_output(ConceptOutput)
    prompt = ChatPromptTemplate.from_messages(
        [
            (
                "system",
                "당신은 시각 디자이너입니다. 콘테스트 브리프를 읽고 3~5개의 서로 다른 방향을 제안하세요.\n"
                "이 결과는 렌더러가 스타일과 **구도**를 고르는 데 쓰입니다. 방향마다\n"
                "형태 모티프 2~4개와 선·면·질감·비례에 대한 시각 언어를 구체적으로 적고,\n"
                "공간 구도(composition)를 서로 다르게 배분하세요. 비슷한 방향은 피하세요.\n"
                "\n"
                "composition: full-bleed-scrim | editorial-overlap | split-framed | split |\n"
                "  split-reverse | asymmetric | poster-cards | center-cards 중 하나.\n"
                "  - full-bleed-scrim: 사진이 화면을 꽉 채우고 하단 그라디언트 스크림 위에 글.\n"
                "  - editorial-overlap: 큰 사진 위에 좌측 표면 카드가 겹치는 편집 구성.\n"
                "  - split-framed: 텍스트 58 : 사진 42 분할, 사진에 헤어라인 프레임.\n"
                "  - split / split-reverse: 좌우 분할(그림 위치만 반대).\n"
                "  - asymmetric: 비대칭 여백과 큰 제목.\n"
                "  - poster-cards: 포스터형 큰 제목 + 카드 그리드.\n"
                "  - center-cards: 중앙 정렬 히어로 + 카드.\n"
                "image_role: hero-atmosphere(분위기 배경) | focal-subject(주 피사체) | framed-object(액자 속 오브제).\n"
                "scrim_mood: dark-vignette | soft-gradient | clean-card | none.\n"
                "방향마다 composition을 최소 3가지로 나누고, image_role·scrim_mood는 구도와\n"
                "어울리게 고르세요. 예: full-bleed-scrim은 hero-atmosphere + dark-vignette.",
            ),
            ("user", "브리프: {brief}"),
        ]
    )
    try:
        result = (prompt | structured).invoke({"brief": brief})
        directions = [d.model_dump() for d in result.directions]
    except Exception:  # noqa: BLE001
        directions = _fallback_directions(ir, count, artwork_type=artwork_type)
    for d in directions:
        d["motifs"] = [m for m in (d.get("motifs") or []) if isinstance(m, str)][:4]
    # LLM이 같은 구도를 반복하면 계획 단계에서 서로 다른 구도로 보정한다.
    # 재료를 알면 line_art의 전면 배경 같은 금지 구도도 이때 치환한다.
    explore = spec.get("explore_compositions")
    directions = _assign_compositions(directions, explore, artwork_type=artwork_type)
    return {"directions": directions, "spec": spec, "status": "directed"}


def _direction_count(spec: Mapping[str, Any]) -> int:
    """fallback이 만들 방향 수. `spec.directions`/`directions_count` 또는 1."""
    raw = spec.get("directions_count") or spec.get("direction_count")
    if raw is None:
        pool = spec.get("explore_compositions")
        if isinstance(pool, (list, tuple)) and pool:
            raw = len(pool)
    if raw is None:
        return 1
    try:
        return max(1, min(5, int(raw)))
    except (TypeError, ValueError):
        return 1


def _wireframe_contact_sheet(
    rows: List[Dict[str, Any]],
    spec: Mapping[str, Any],
    state: Mapping[str, Any],
    wf_dir: Path,
) -> Optional[str]:
    """3안 비교 시트(HITL 첨부). 변환 실패는 실행을 막지 않는다."""
    thumb_dir = wf_dir / "thumbs"
    thumb_dir.mkdir(parents=True, exist_ok=True)
    items: List[Dict[str, Any]] = []
    for row in rows:
        png = thumb_dir / f"{row['id']}.png"
        try:
            _convert_png(Path(row["svg"]), png, 320, 420)
        except Exception as exc:  # noqa: BLE001 - 시트는 보조 산출물이다
            print(
                f"[entry_pack] 경고: 뼈대 썸네일 변환 실패 — {str(exc)[:160]}",
                file=sys.stderr,
            )
        items.append(
            {
                "id": row["id"],
                "png": str(png) if png.is_file() else None,
                "style": row.get("archetype"),
                "direction": row.get("label"),
            }
        )
    try:
        sheet = _contact_sheet.compose(
            items,
            out=wf_dir / "wireframe-sheet.png",
            run_id=str(state.get("run_id") or wf_dir.parent.name),
            seed=str(spec.get("seed") or ""),
            brief="흑백 뼈대 3안 — 구조를 먼저 고른다",
            columns=3,
            title="WIREFRAME SKELETONS",
        )
    except Exception as exc:  # noqa: BLE001
        print(
            f"[entry_pack] 경고: 뼈대 비교 시트 생성 실패 — {str(exc)[:160]}",
            file=sys.stderr,
        )
        return None
    return sheet.get("path")


def wireframe_node(state: EntryState) -> Dict[str, Any]:
    """서로 다른 구조 아키타입 3개를 흑백 SVG로 만든다(결정론, LLM 없음).

    `spec.fidelity == "wireframe"`일 때만 동작한다. 구조 선택의 최종 결정은
    `graphs/adapters/wireframes.py` 카탈로그가 한다 — 방향 텍스트는 라벨로만 쓴다.
    """
    spec = dict(state.get("spec") or {})
    if spec.get("fidelity") != "wireframe":
        return {"status": "wireframe_skipped"}

    brief = state.get("brief") or state.get("content") or ""
    options = _wireframes.plan_skeletons(brief, spec, limit=3)
    run_dir = OUT_ROOT / str(state.get("run_id") or "entry") / "wireframes"
    run_dir.mkdir(parents=True, exist_ok=True)
    width = int(spec.get("wireframe_width") or _wireframes.DEFAULT_WIDTH)
    height = int(spec.get("wireframe_height") or _wireframes.DEFAULT_HEIGHT)

    rows: List[Dict[str, Any]] = []
    for option in options:
        svg = _wireframes.render_skeleton(option, width=width, height=height)
        path = run_dir / f"{option['id']}.svg"
        path.write_text(svg, encoding="utf-8")
        row = {key: value for key, value in option.items() if key != "blocks"}
        row["svg"] = str(path)
        rows.append(row)

    contact = None
    if spec.get("wireframe_contact_sheet", True):
        contact = _wireframe_contact_sheet(rows, spec, state, run_dir)

    return {
        "fidelity": "wireframe",
        "wireframes": rows,
        "wireframe_contact_sheet": contact,
        "status": "wireframed",
    }


def wireframe_gate_node(state: EntryState) -> Dict[str, Any]:
    """3안이 정확히 3개·4색·구조 상이·라벨 허용인지 검사한다(실패 시 중단)."""
    if state.get("fidelity") != "wireframe":
        return {"status": "wireframe_gate_skipped"}
    rows = state.get("wireframes") or []
    paths = [row["svg"] for row in rows]
    # 실패는 조용히 넘기지 않는다. 3개를 못 채우면 그래프가 여기서 멈춘다.
    result = _wireframes.gate_or_raise(paths)
    digest = _wireframes.skeleton_digest(paths)
    # `interrupt_before=["wireframe_hitl"]`는 노드 실행 *전*에 멈추므로, 선택지를
    # 여기서 state에 넣어야 사람이 볼 수 있다(entry_pack의 gate→hitl과 같은 패턴).
    options = [
        {
            "id": row["id"],
            "archetype": row.get("archetype"),
            "label": row.get("label"),
            "svg": row.get("svg"),
        }
        for row in rows
    ]
    return {
        "wireframe_gate": {**result, "digest": digest},
        "digest": digest,
        "options": options,
        "status": "wireframe_gated",
    }


def wireframe_hitl_node(state: EntryState) -> Dict[str, Any]:
    """사람이 1~3개 아키타입을 고른다(기본 1개). 승인은 3안 지문에 묶는다."""
    if state.get("fidelity") != "wireframe":
        return {"status": "wireframe_hitl_skipped"}

    options = state.get("wireframes") or []
    digest = (state.get("wireframe_gate") or {}).get("digest")
    ids = [row["id"] for row in options]
    result = _hitl.check(
        state, digest=digest, allowed=ids, limit=3, require_selection=False
    )
    if result.approved():
        chosen_ids = list(result.selection) or ids[:1]
        by_id = {row["id"]: row for row in options}
        selection = [
            {
                "id": row["id"],
                "archetype": row.get("archetype"),
                "composition": row.get("composition"),
                "label": row.get("label"),
                "svg": row.get("svg"),
            }
            for row in (by_id[item] for item in chosen_ids if item in by_id)
        ][:3]
        if selection:
            return {
                "approval_status": "approved",
                "wireframe_selection": selection,
                "wireframe_selected_ids": [row["id"] for row in selection],
                "status": "wireframe_selected",
            }
    return _hitl.pending(
        gate="entry_pack.wireframe",
        options=[
            {
                "id": row["id"],
                "archetype": row.get("archetype"),
                "label": row.get("label"),
                "svg": row.get("svg"),
            }
            for row in options
        ],
        digest=digest,
        message=(
            "흑백 뼈대 승인 대기 — 1~3개 구조를 고른다. "
            "update_state({'approval_status': 'approved', 'selection': [...]})."
        ),
    )


def _route_after_direction(state: EntryState) -> str:
    """`fidelity == "wireframe"`이면 뼈대 브레이크로, 아니면 기존 경로로."""
    spec = state.get("spec") or {}
    return "wireframe" if spec.get("fidelity") == "wireframe" else "variants"


def route_after_wireframe(state: EntryState) -> str:
    """사람이 구조를 승인했을 때만 변주로 간다. 아니면 그래프를 끝낸다."""
    if state.get("approval_status") == "approved" and state.get("wireframe_selection"):
        return "variants"
    return END


def variants_node(state: EntryState) -> Dict[str, Any]:
    """방향 × 스타일 × 브레이크포인트 × 테마로 후보를 만든다(profile에 위임).

    `--skip-llm`에서 방향이 비어 있으면 이미지 재료(`artwork_type`)에 맞춰
    공간 아키타입이 겹치지 않는 방향 4개를 만든다 — 단방향 기본 골격으로
    수렴하지 않게 한다.

    `wireframe_selection`이 있으면(흑백 뼈대 HITL 승인) `spec.layouts`를 선택된
    아키타입으로 명시해, `assign_distinct_compositions()`가 선택 밖 구조로 새지
    않게 한다.
    """
    spec = state.get("spec") or {}
    ir = state.get("ir") or craft.parse_brief(state.get("brief", ""))
    artwork_type = _resolve_artwork_type(spec, ir)
    if artwork_type:
        spec = dict(spec)
        spec.setdefault("artwork_type", artwork_type)

    directions = state.get("directions")
    wireframe_selection = [
        row
        for row in state.get("wireframe_selection") or []
        if isinstance(row, Mapping)
    ]
    if wireframe_selection:
        spec = dict(spec)
        archetypes = [row.get("archetype") for row in wireframe_selection]
        layouts = _layouts_for_archetypes(archetypes)
        compositions = _compositions_for_archetypes(archetypes)
        if layouts:
            # plan()이 명시 layout이면 구도를 재배정하지 않는다 — 선택 밖으로 안 샌다.
            spec["layouts"] = layouts
            spec["explore_compositions"] = compositions
        directions = [
            {
                "title": row.get("label") or row.get("archetype") or "선택 구조",
                "description": f"wireframe:{row.get('archetype')}",
                "motifs": [],
                "composition": row.get("composition"),
            }
            for row in wireframe_selection
        ]

    if not directions:
        if artwork_type and spec.get("skip_llm"):
            directions = _fallback_directions(
                ir, ARTWORK_DIRECTION_COUNT, artwork_type=artwork_type
            )
        else:
            directions = [_fallback_direction(ir, artwork_type=artwork_type)]
    styles = craft.load_registry(ASSETS_DIR)
    profile = profiles_base.profile_for_spec(spec)
    variants = profile.plan({**ir, "directions": directions}, spec, styles)
    return {"variants": variants, "spec": spec, "status": "variants"}


def render_node(state: EntryState) -> Dict[str, Any]:
    """후보마다 렌더한다(profile에 위임, 결정론)."""
    spec = state.get("spec") or {}
    variants = state.get("variants") or []
    if not variants:
        return {"renders": [], "status": "render_empty"}

    run_id = state.get("run_id", "entry")
    run_dir = OUT_ROOT / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    ctx = _profile_context(run_dir)
    ctx.extra["content"] = state.get("content") or state.get("brief") or ""
    # render()는 variant와 ctx만 받는다. spec의 raster_policy·hero_illustrations
    # 같은 렌더 옵션을 읽을 수 있게 복사해 둔다(원본 state를 변형하지 않는다).
    ctx.extra["spec"] = dict(spec)
    palette = spec.get("palette")
    if isinstance(palette, dict) and palette:
        ctx.extra["palette"] = dict(palette)
    content_slots = spec.get("content_slots") or state.get("content_slots")
    if isinstance(content_slots, dict):
        ctx.extra["content_slots"] = dict(content_slots)
    profile = profiles_base.profile_for_spec(spec)

    render_started = time.perf_counter()
    renders = []
    for variant in variants:
        rendered = profile.render(variant, ctx)
        if rendered:
            renders.append(rendered)
    render_seconds = round(time.perf_counter() - render_started, 3)

    # HITL 전에 전 변주를 한 장으로 모은다(GRAPH-32). 실패해도 선택지는 그대로
    # 남겨야 하므로 시트 생성 실패는 실행을 막지 않는다.
    contact_sheet_row: Optional[Dict[str, Any]] = None
    contact_seconds = 0.0
    sheet_hook = getattr(profile, "contact_sheet", None)
    if renders and callable(sheet_hook):
        sheet_started = time.perf_counter()
        try:
            contact_sheet_row = sheet_hook(
                renders, spec, {**state, "renders": renders}, ctx
            )
        except Exception as exc:  # noqa: BLE001 - 시트는 보조 산출물이다
            print(
                f"[entry_pack] 경고: 콘택트 시트 생성 실패 — {str(exc)[:200]}",
                file=sys.stderr,
            )
        contact_seconds = round(time.perf_counter() - sheet_started, 3)

    render_paths: List[Any] = []
    for render in renders:
        render_paths.append(render["svg"])
        if render.get("manifest"):
            render_paths.append(render["manifest"])
    if contact_sheet_row:
        render_paths.append(contact_sheet_row.get("path"))
    manifest = _build_manifest(
        {**state, "renders": renders},
        run_dir,
        _collect_artifacts(render_paths, run_dir),
        status="rendered",
    )
    manifest_path = core_artifacts.write_manifest(run_dir, manifest)

    return {
        "recipe": ctx.extra.get("recipe"),
        "renders": renders,
        "contact_sheet": (contact_sheet_row or {}).get("path"),
        "timings": {
            "render_seconds": render_seconds,
            "contact_sheet_seconds": contact_seconds,
        },
        "manifest": str(manifest_path),
        "manifest_digest": core_artifacts.manifest_digest(manifest),
        "status": "rendered",
    }


def critic_node(state: EntryState) -> Dict[str, Any]:
    """린트로 기계 판정한다. FAIL은 선택지에서 빠진다.

    profile이 자체 게이트를 가지면(print 등) web 린트 규칙(hero·레이어 수·contract)은
    적용 대상이 아니다. 이때는 후보를 통과로 두고, 실제 검사는 profile의 pack 게이트가
    맡는다 — 여기서 막으면 사람이 고를 선택지가 사라진다.
    """
    spec = state.get("spec") or {}
    profile = profiles_base.profile_for_spec(spec)
    if profile.gates():
        critiques = [
            {
                "id": render["id"],
                "verdict": "pass",
                "findings": [],
                "plan_score": render.get("score", 0),
                "svg": render["svg"],
                "direction": render.get("direction"),
                "style": render.get("style"),
                "theme": render.get("theme"),
            }
            for render in state.get("renders") or []
        ]
        return {"critiques": critiques, "status": "critiqued"}

    critiques = []
    for render in state.get("renders") or []:
        cmd = [
            sys.executable,
            ASSETS_DIR / "scripts/lint_render.py",
            "--svg",
            render["svg"],
            "--json",
        ]
        if render.get("manifest"):
            cmd += ["--manifest", render["manifest"]]
        cmd += ["--tokens", TOKENS]
        try:
            payload = json.loads(_run(cmd))
        except Exception as exc:  # noqa: BLE001
            payload = {
                "verdict": "fail",
                "findings": [{"severity": "fail", "rule": "lint.error"}],
                "error": str(exc)[:200],
            }
        payload["id"] = render["id"]
        payload["svg"] = render["svg"]
        payload["plan_score"] = render.get("score", 0)
        payload["direction"] = render.get("direction")
        payload["style"] = render.get("style")
        payload["theme"] = render.get("theme")
        critiques.append(payload)
    return {"critiques": critiques, "status": "critiqued"}


def gate_node(state: EntryState) -> Dict[str, Any]:
    """상위 N개를 고르고 사람이 볼 선택지를 만든다."""
    spec = state.get("spec") or {}
    profile = profiles_base.profile_for_spec(spec)
    # profile이 후보 최소 통과 수 같은 자체 규칙을 강제할 수 있다(brand explore).
    check = getattr(profile, "check_candidates", None)
    if callable(check):
        check(state.get("renders") or [], spec)
    options = craft.pick(state.get("critiques") or [], limit=int(spec.get("top_n", 9)))
    by_id = {r["id"]: r for r in state.get("renders") or []}
    for option in options:
        render = by_id.get(option["id"]) or {}
        option["svg"] = render.get("svg")
        option["direction"] = render.get("direction")
        option["style"] = render.get("style")
        option["theme"] = render.get("theme")
        # explore 후보가 HITL에서 스스로를 설명할 수 있게 메타를 옮긴다.
        for key in ("family", "seed", "gate_summary", "gates", "candidate"):
            if key in render:
                option[key] = render[key]

    t_profile = state.get("taste_profile") or spec.get("taste_profile")
    if t_profile is None:
        t_profile = taste_profile.load_profile(create=False)
    t_decisions = (
        taste_ledger.read_decisions()
        if state.get("taste_profile") is None and spec.get("taste_profile") is None
        else []
    )
    ranked = taste_rank.rank_top_options(
        options, profile=t_profile, decisions=t_decisions
    )
    return {
        "options": ranked["options"],
        "taste_ab": ranked["ab"],
        "taste_explanations": ranked["explanations"],
        "status": "gated",
    }


def hitl_node(state: EntryState) -> Dict[str, Any]:
    """사람이 고른다. selection이 비어 있으면 상위 3개를 쓴다.

    단, profile이 `auto_select_allowed(spec)`로 자동 선택을 막으면(refine) 승인만
    으로는 고르지 않고 `awaiting_selection`에 머문다 — 사람이 후보를 골라야 한다.
    """
    if state.get("approval_status") == "approved" and state.get("selection"):
        out: Dict[str, Any] = {"status": "selected"}
        if state.get("taste_ab"):
            out["taste_ab"] = taste_rank.evaluate_top3_agreement(
                state["taste_ab"], state["selection"]
            )
        return out
    options = state.get("options") or []
    spec = state.get("spec") or {}
    profile = profiles_base.profile_for_spec(spec)
    hook = getattr(profile, "auto_select_allowed", None)
    allow_auto = bool(hook(spec)) if callable(hook) else True
    if state.get("approval_status") == "approved" and options and allow_auto:
        # 게이트 실패 후보는 자동 선택에서 뺀다. explore는 킷을 후보 하나로만
        # 만들므로 첫 통과 후보 하나를 고른다.
        passing = [
            option
            for option in options
            if not (
                option.get("gates")
                and any(not gate.get("ok") for gate in option["gates"])
            )
        ]
        candidates = passing or options
        explore_like = any(option.get("family") for option in candidates)
        limit = 1 if explore_like else 3
        # 자동 선택은 방향이 겹치지 않게 고른다(같은 스타일 3개는 의미가 없다).
        picked: List[str] = []
        seen_directions = set()
        for option in candidates:
            direction = option.get("direction")
            if direction in seen_directions:
                continue
            picked.append(option["id"])
            seen_directions.add(direction)
            if len(picked) >= limit:
                break
        if not picked:
            picked = [o["id"] for o in candidates[:limit]]
        out_auto: Dict[str, Any] = {"selection": picked, "status": "selected"}
        if state.get("taste_ab"):
            out_auto["taste_ab"] = taste_rank.evaluate_top3_agreement(
                state["taste_ab"], picked
            )
        return out_auto
    return {"approval_status": "pending", "status": "awaiting_selection"}


def _convert_png(svg: Path, out: Path, width: int, max_height: int = 3000) -> None:
    """목표 폭·최대 높이 안에 들어가게 스케일을 정한다(공통 변환기 위임)."""
    profiles_base.convert_png(svg, out, width, max_height, run=_run)


def _to_jpg(png: Path, out: Path, quality: int = 90) -> None:
    """JPG는 알파를 흰 배경으로 합성한다(공통 변환기 위임)."""
    profiles_base.to_jpg(png, out, quality)


def pack_node(state: EntryState) -> Dict[str, Any]:
    """선택된 후보를 납품 팩으로 묶는다(profile에 위임)."""
    spec = state.get("spec") or {}
    selection = state.get("selection") or []
    by_id = {r["id"]: r for r in state.get("renders") or []}
    items = [by_id[variant_id] for variant_id in selection if variant_id in by_id]

    run_dir = OUT_ROOT / state.get("run_id", "entry")
    run_dir.mkdir(parents=True, exist_ok=True)
    profile = profiles_base.profile_for_spec(spec)
    ctx = _profile_context(run_dir)
    entry = profile.pack(items, spec, {**state, "profile_ctx": ctx})
    return {"entry": entry, "status": "packed"}


def _mockup_paths(mock: Dict[str, Any]) -> List[str]:
    """목업 항목에서 실제 이미지 경로만 꺼낸다(web의 card/poster, print의 flat/pouch)."""
    suffix = {".png", ".jpg", ".jpeg", ".svg"}
    return [
        value
        for value in mock.values()
        if isinstance(value, str) and Path(value).suffix.lower() in suffix
    ]


def mockup_node(state: EntryState) -> Dict[str, Any]:
    """선택된 엔트리 상위 N개로 평면 목업을 만든다(profile에 위임)."""
    entry = state.get("entry") or {}
    items = entry.get("items") or []
    if not items:
        return {"mockups": [], "status": "mockup_empty"}
    spec = state.get("spec") or {}
    limit = int(spec.get("mockups", 3))
    run_dir = Path(entry.get("dir", OUT_ROOT))
    mock_dir = run_dir / "mockups"
    mock_dir.mkdir(parents=True, exist_ok=True)

    profile = profiles_base.profile_for_spec(spec)
    mockups = profile.mockups(items[:limit], {**spec, "mockup_dir": str(mock_dir)})

    manifest_path = entry.get("manifest")
    if manifest_path and Path(manifest_path).is_file():
        manifest = core_artifacts.read_manifest(manifest_path)
        known = {row.get("path") for row in manifest.get("artifacts") or []}
        rows = list(manifest.get("artifacts") or [])
        for path in [p for mock in mockups for p in _mockup_paths(mock)]:
            row = _artifact_entry(path, Path(manifest_path).parent)
            if row is not None and row["path"] not in known:
                rows.append(row)
                known.add(row["path"])
        manifest["artifacts"] = rows
        manifest["status"] = "ok"
        core_artifacts.write_manifest(manifest_path, manifest)
        entry = {
            **entry,
            "manifest_digest": core_artifacts.manifest_digest(manifest),
        }

    return {"mockups": mockups, "entry": entry, "status": "mocked"}


# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------


def build_entry_pack_graph(checkpointer=None, interrupt_before=None):
    builder = StateGraph(EntryState)

    builder.add_node("spec", spec_node)
    builder.add_node("knowledge", knowledge_node)
    builder.add_node("direction", direction_node)
    builder.add_node("wireframe", wireframe_node)
    builder.add_node("wireframe_gate", wireframe_gate_node)
    builder.add_node("wireframe_hitl", wireframe_hitl_node)
    builder.add_node("variants", variants_node)
    builder.add_node("render", render_node)
    builder.add_node("critic", critic_node)
    builder.add_node("gate", gate_node)
    builder.add_node("hitl", hitl_node)
    builder.add_node("pack", pack_node)
    builder.add_node("mockup", mockup_node)

    builder.add_edge(START, "spec")
    builder.add_edge("spec", "knowledge")
    builder.add_edge("knowledge", "direction")
    # 흑백 뼈대(#161)는 옵트인이다. `fidelity != "wireframe"`이면 기존 경로 그대로.
    builder.add_conditional_edges(
        "direction",
        _route_after_direction,
        {"wireframe": "wireframe", "variants": "variants"},
    )
    builder.add_edge("wireframe", "wireframe_gate")
    builder.add_edge("wireframe_gate", "wireframe_hitl")
    builder.add_conditional_edges(
        "wireframe_hitl",
        route_after_wireframe,
        {"variants": "variants", END: END},
    )
    builder.add_edge("variants", "render")
    builder.add_edge("render", "critic")
    builder.add_edge("critic", "gate")
    builder.add_edge("gate", "hitl")
    builder.add_edge("hitl", "pack")
    builder.add_edge("pack", "mockup")
    builder.add_edge("mockup", END)

    if interrupt_before is None:
        interrupt_before = ["hitl"]
    return builder.compile(checkpointer=checkpointer, interrupt_before=interrupt_before)


#: LangGraph 서버 진입점. wireframe_hitl을 interrupt_before에 넣어도 비-wireframe
#: 실행은 그 노드에 도달하지 않으므로 동작이 바뀌지 않는다. `--skip-llm` 뼈대
#: 브레이크는 호출자가 `["wireframe_hitl", "hitl"]`을 넘겨 2단계로 멈춘다.
graph = build_entry_pack_graph(interrupt_before=["hitl", "wireframe_hitl"])
