"""DesignCritiqueGraph — 4축 페어 A/B 비교 판정 그래프 뼈대 (점수 없음).

설계 원칙 (GRAPH-47):
- 공통 판정 축 4개: brief_fit, concept_logic, form_craft, distinctiveness (레이아웃 축 없음).
- 자산별 보조 축은 JSON 팩 파일로 주입한다(logo, landing 등). print는 규칙 층 전용.
- 스키마와 출력 JSON에 숫자 점수/평점 필드를 두지 않는다.
- 최종 판정은 A | B | TIE | BOTH_REJECT | NEEDS_HUMAN.
  - NEEDS_HUMAN 축은 기권으로 보고 나머지 축으로 집계한다. 축 간 판정이 갈리면 NEEDS_HUMAN.
  - A/B 자리를 바꿔 흔들린 축이 허용치(전체 축의 1/3 이하)를 넘으면 NEEDS_HUMAN,
    허용치 이하면 나머지 축의 다수 판정을 유지한다(majority_with_axis_flips).
- 규칙 층(JSON 룰셋)과 판정 층(LLM 루브릭)을 분리하며, 게이트로 후보를 떨어뜨리지 않는다.
- 모델·프롬프트·재료 인덱스 경로·축 팩 경로·룰셋 경로는 모두 설정/환경변수로 교체 가능하다.
- 후보 dict의 `image`/`image_path`/`image_url`/`images`는 비전 블록으로 첨부한다.
  경로 문자열은 프롬프트 텍스트에서 제거해 축·파일명이 판정에 새지 않게 한다.
"""

from __future__ import annotations

import base64
import json
import operator
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Mapping, Optional, TypedDict

from langchain_core.messages import HumanMessage
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from pydantic import BaseModel, Field

from graphs.design_critique_rules import evaluate_ruleset_for_candidate
from graphs.llm import chat_model

CORE_AXIS_IDS = ("brief_fit", "concept_logic", "form_craft", "distinctiveness")

Verdict = Literal["A", "B", "TIE", "BOTH_REJECT", "NEEDS_HUMAN"]
AxisChoice = Literal["A", "B", "TIE", "BOTH_REJECT"]
Severity = Literal["blocker", "major", "minor"]

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent / "config" / "design_critique"

IMAGE_FIELD_NAMES = ("image", "image_path", "image_url", "images", "image_paths")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES_PER_CANDIDATE = 4


class CritiqueImageError(RuntimeError):
    """후보 이미지를 판정 메시지에 넣을 수 없을 때."""


@dataclass(frozen=True)
class DesignCritiqueSettings:
    """그래프 실행 설정. 환경변수와 state['config']로 오버라이드할 수 있다."""

    axis_packs_dir: Path
    rules_dir: Path
    prompts_path: Path
    material_index_path: Optional[Path]
    model_name: Optional[str] = None
    temperature: float = 0.1
    system_template: Optional[str] = None
    user_template: Optional[str] = None
    swap_check: bool = True
    image_base_dir: Path = Path(".")
    max_images_per_candidate: int = MAX_IMAGES_PER_CANDIDATE
    llm_timeout_sec: int = 45
    # P2a(#159): 감사 좌표 → 확대 크롭 패치. 기본 False라 기존 동작은 그대로다.
    zoom_patches: bool = False
    max_zoom_patches: int = 3
    zoom_patch_axes: tuple[str, ...] = ("form_craft", "distinctiveness")
    swap_patch_check: bool = False


def resolve_settings(config: Optional[Dict[str, Any]] = None) -> DesignCritiqueSettings:
    """환경변수 + state.config에서 경로와 모델/프롬프트 설정을 해석한다."""
    cfg = config or {}

    axis_packs_dir = Path(
        cfg.get("axis_packs_dir")
        or os.environ.get("DESIGN_CRITIQUE_AXIS_PACKS_DIR")
        or (DEFAULT_CONFIG_DIR / "packs")
    )
    rules_dir = Path(
        cfg.get("rules_dir")
        or os.environ.get("DESIGN_CRITIQUE_RULES_DIR")
        or (DEFAULT_CONFIG_DIR / "rules")
    )
    prompts_path = Path(
        cfg.get("prompts_path")
        or os.environ.get("DESIGN_CRITIQUE_PROMPTS_PATH")
        or (DEFAULT_CONFIG_DIR / "prompts.json")
    )
    raw_material = cfg.get("material_index_path") or os.environ.get(
        "DESIGN_CRITIQUE_MATERIAL_INDEX"
    )
    material_index_path = Path(raw_material) if raw_material else None

    raw_image_base = (
        cfg.get("image_base_dir")
        or os.environ.get("DESIGN_CRITIQUE_IMAGE_BASE_DIR")
        or "."
    )
    image_base_dir = Path(raw_image_base).expanduser()
    if not image_base_dir.is_absolute():
        image_base_dir = (Path.cwd() / image_base_dir).resolve()

    timeout_sec = int(
        cfg.get("llm_timeout_sec")
        or os.environ.get("DESIGN_CRITIQUE_LLM_TIMEOUT")
        or 45
    )

    raw_zoom_axes = cfg.get("zoom_patch_axes")
    if raw_zoom_axes is None:
        raw_zoom_axes = os.environ.get("DESIGN_CRITIQUE_ZOOM_PATCH_AXES")
    if isinstance(raw_zoom_axes, str):
        zoom_patch_axes = tuple(
            part.strip() for part in raw_zoom_axes.split(",") if part.strip()
        )
    elif isinstance(raw_zoom_axes, (list, tuple)):
        zoom_patch_axes = tuple(str(part).strip() for part in raw_zoom_axes if part)
    else:
        zoom_patch_axes = ("form_craft", "distinctiveness")

    return DesignCritiqueSettings(
        axis_packs_dir=axis_packs_dir,
        rules_dir=rules_dir,
        prompts_path=prompts_path,
        material_index_path=material_index_path,
        model_name=cfg.get("model_name"),
        temperature=float(cfg.get("temperature", 0.1)),
        system_template=cfg.get("system_template") or cfg.get("prompt_template"),
        user_template=cfg.get("user_template"),
        swap_check=bool(cfg.get("swap_check", True)),
        image_base_dir=image_base_dir,
        max_images_per_candidate=int(
            cfg.get("max_images_per_candidate", MAX_IMAGES_PER_CANDIDATE)
        ),
        llm_timeout_sec=timeout_sec,
        zoom_patches=bool(cfg.get("zoom_patches", False)),
        max_zoom_patches=int(cfg.get("max_zoom_patches", 3)),
        zoom_patch_axes=zoom_patch_axes,
        swap_patch_check=bool(cfg.get("swap_patch_check", False)),
    )


class CritiqueFinding(BaseModel):
    """모든 발견은 심각도 + 위치 + 고칠 문장으로 구성된다. 점수 없음."""

    severity: Severity = Field(description="심각도: blocker | major | minor")
    location: str = Field(description="결함 위치 (예: candidate_a:symbol, print_bleed)")
    fix: str = Field(description="어떻게 고쳐야 하는지 구체적인 수정 문장")


class AxisJudgementOutput(BaseModel):
    """단일 축 단방향 페어 판정 결과 (점수 필드 금지)."""

    winner: AxisChoice = Field(description="판정 결과: A | B | TIE | BOTH_REJECT")
    rationale: str = Field(description="대조 근거 요약 문장")
    findings: List[CritiqueFinding] = Field(
        default_factory=list,
        description="발견 목록 (각 항목은 severity, location, fix)",
    )


class DesignCritiqueState(TypedDict, total=False):
    brief: str
    asset_type: str
    candidate_a: Dict[str, Any]
    candidate_b: Dict[str, Any]
    tags: List[str]
    config: Dict[str, Any]
    surface_scope: str
    genre: str

    materials: List[Dict[str, Any]]
    active_axes: List[Dict[str, Any]]
    pack_mode: str
    rule_results: Dict[str, Any]

    axis_results: Annotated[List[Dict[str, Any]], operator.add]

    verdict: Verdict
    verdict_reason: str
    forward_verdict: Verdict
    swapped_verdict_mapped: Verdict
    swap_consistent: bool
    findings: List[Dict[str, str]]
    summary: str
    output: Dict[str, Any]
    status: str


class AxisTaskState(TypedDict):
    axis: Dict[str, Any]
    brief: str
    asset_type: str
    candidate_a: Dict[str, Any]
    candidate_b: Dict[str, Any]
    materials: List[Dict[str, Any]]
    config: Dict[str, Any]


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def load_materials(
    material_index_path: Optional[Path],
    tags: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """재료(Class101 첨부·태그 인덱스)를 읽는다. 없거나 비어 있어도 빈 리스트를 반환한다."""
    if material_index_path is None or not material_index_path.is_file():
        return []
    try:
        raw = json.loads(material_index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    if isinstance(raw, list):
        items = [x for x in raw if isinstance(x, dict)]
    elif isinstance(raw, dict):
        entries = raw.get("items") or raw.get("materials") or []
        items = [x for x in entries if isinstance(x, dict)]
    else:
        return []

    if not tags:
        return items

    tag_set = {t.lower() for t in tags if isinstance(t, str)}
    matched = [
        item
        for item in items
        if tag_set & {str(t).lower() for t in item.get("tags", [])}
    ]
    return matched if matched else items


def load_axis_pack(
    asset_type: str,
    axis_packs_dir: Path,
) -> tuple[List[Dict[str, Any]], str]:
    """공통 4축 + 자산별 보조 축 팩을 로드한다."""
    common_data = _read_json(axis_packs_dir / "common.json") or {}
    common_axes = [
        ax
        for ax in common_data.get("axes", [])
        if isinstance(ax, dict) and ax.get("id")
    ]

    normalized_type = (asset_type or "").strip().lower()
    pack_data = (
        _read_json(axis_packs_dir / f"{normalized_type}.json")
        if normalized_type
        else None
    )

    if pack_data:
        mode = str(pack_data.get("mode", "axes"))
        if mode == "rules_only":
            return [], "rules_only"
        extra_axes = [
            ax
            for ax in pack_data.get("axes", [])
            if isinstance(ax, dict) and ax.get("id")
        ]
        return common_axes + extra_axes, mode

    return common_axes, "axes"


#: client-bespoke 표면 룰셋 id. 장르 계약(`genres.surface_scope`)이 client-bespoke면
#: `load_ruleset`이 부모 룰셋 뒤에 이 룰셋의 규칙을 합친다(#151).
CLIENT_BESPOKE_RULESET = "client_bespoke"


def load_ruleset(
    asset_type: str,
    rules_dir: Path,
    surface_scope: str = "internal",
) -> Dict[str, Any]:
    """자산 종류에 맞는 JSON 룰셋을 읽는다.

    룰셋에 `extends`가 있으면 그 부모 룰셋을 먼저 읽어 규칙을 합친다(자식 규칙이 id로
    부모를 덮어쓴다). portfolio·motion처럼 landing의 웹 규칙(a11y·layout·render)을 그대로
    쓰면서 자산 고유 규칙만 더하고 싶을 때 쓴다. 없으면 default.json으로 폴백한다.

    `surface_scope`가 `client-bespoke`면 `client_bespoke.json`의 표면 규칙(하우스 토큰
    누출·내부 ID·로컬 경로·연락처 누출·비도식 일러스트 SVG)을 합친다. 기본값
    `internal`은 기존 호출부와 완전히 같게 동작한다.
    """
    normalized_type = (asset_type or "").strip().lower()

    def _load(name: str, seen: Tuple[str, ...] = ()) -> Optional[Dict[str, Any]]:
        if not name or name in seen:
            return None
        data = _read_json(rules_dir / f"{name}.json")
        if data is None:
            return None
        parent_name = str(data.get("extends") or "").strip().lower()
        if not parent_name:
            return data
        parent = _load(parent_name, seen + (name,))
        if parent is None:
            return data
        merged_rules = list(parent.get("rules", []))
        override_ids = {
            str(r.get("id")) for r in data.get("rules", []) if isinstance(r, dict)
        }
        merged_rules = [
            r
            for r in merged_rules
            if not (isinstance(r, dict) and str(r.get("id")) in override_ids)
        ]
        merged_rules.extend(data.get("rules", []))
        merged = dict(parent)
        merged.update({k: v for k, v in data.items() if k not in ("rules", "extends")})
        merged["rules"] = merged_rules
        merged["asset_type"] = data.get("asset_type", normalized_type)
        merged["extends"] = parent_name
        return merged

    specific = _load(normalized_type) if normalized_type else None
    if specific is None:
        specific = _read_json(rules_dir / "default.json") or {
            "asset_type": "default",
            "rules": [],
        }

    merged = dict(specific)
    merged["surface_scope"] = str(surface_scope or "internal")
    if merged["surface_scope"] != "client-bespoke":
        return merged

    scope_extra = _read_json(rules_dir / f"{CLIENT_BESPOKE_RULESET}.json")
    if scope_extra is None:
        return merged
    own_ids = {
        str(r.get("id")) for r in scope_extra.get("rules", []) if isinstance(r, dict)
    }
    merged_rules = [
        r
        for r in merged.get("rules", [])
        if not (isinstance(r, dict) and str(r.get("id")) in own_ids)
    ]
    merged_rules.extend(scope_extra.get("rules", []))
    merged["rules"] = merged_rules
    merged["scope_ruleset"] = CLIENT_BESPOKE_RULESET
    field_scope = scope_extra.get("surface_scope")
    if field_scope:
        merged["surface_scope"] = str(field_scope)
    return merged


def load_prompts(
    prompts_path: Path,
    settings: DesignCritiqueSettings,
) -> tuple[str, str]:
    """노드 프롬프트 템플릿을 외부 JSON 및 설정에서 읽는다."""
    data = _read_json(prompts_path) or {}
    system_tpl = (
        settings.system_template
        or data.get("system_template")
        or (
            "당신은 디자인 A/B 비교 비평가입니다. 숫자 점수를 출력하지 마세요.\n"
            "판정 축: [{axis_id}] {axis_label}\n"
            "루브릭: {rubric}"
        )
    )
    user_tpl = (
        settings.user_template
        or data.get("user_template")
        or (
            "브리프: {brief}\n참고 재료: {materials}\n\n"
            "[{first_label}] 후보:\n{first_candidate}\n\n"
            "[{second_label}] 후보:\n{second_candidate}"
        )
    )
    return system_tpl, user_tpl


def _eval_rule_op(actual: Any, op: str, expected: Any) -> bool:
    if op == "eq":
        return actual == expected
    if op == "in":
        return actual in (expected or [])
    if op == "gte":
        return isinstance(actual, (int, float)) and actual >= expected
    if op == "gt":
        return isinstance(actual, (int, float)) and actual > expected
    if op == "truthy":
        return bool(actual)
    return True


def evaluate_rules_for_candidate(
    candidate: Dict[str, Any],
    candidate_label: str,
    ruleset: Dict[str, Any],
    rules_dir: Optional[Path] = None,
) -> List[Dict[str, str]]:
    """단일 후보에 대해 결정론적 JSON 규칙을 평가하고 발견 목록을 반환한다."""
    findings, _not_verified = evaluate_ruleset_for_candidate(
        candidate, candidate_label, ruleset, rules_dir=rules_dir
    )
    return findings


def map_swapped_choice(choice: str) -> Verdict:
    """A/B 자리를 바꾼 재판정 결과를 원래 후보(A/B) 기준으로 되돌린다."""
    if choice == "A":
        return "B"
    if choice == "B":
        return "A"
    if choice in ("TIE", "BOTH_REJECT", "NEEDS_HUMAN"):
        return choice  # type: ignore[return-value]
    return "NEEDS_HUMAN"


def allowed_axis_flips(axis_count: int) -> int:
    """페어 판정을 유지할 수 있는 축 단위 스왑 불일치 허용치.

    축 하나가 흔들린다고 페어 전체를 기권시키면, 7축 중 1축(14%)만 흔들려도
    판정이 사라진다. 그래서 전체 축의 1/3까지는 다수 판정을 유지하고,
    그를 넘으면 사람에게 넘긴다. 7축이면 2개, 4축이면 1개가 허용된다.
    """
    return max(1, int(axis_count) // 3)


def aggregate_axis_verdicts(verdicts: List[str]) -> Verdict:
    """축별 판정 결과를 종합한다.

    - NEEDS_HUMAN은 기권으로 보고 집계에서 제외한다(한 축 때문에 전체를 버리지 않는다).
    - 기권을 뺀 유효 판정이 둘 이상으로 갈리면(예: A vs B, A vs BOTH_REJECT) NEEDS_HUMAN.
    - 유효 판정이 없으면 NEEDS_HUMAN, 모두 TIE이면 TIE.
    - 단일 방향으로 모이면 그 판정(A | B | BOTH_REJECT)을 반환한다.
    """
    if not verdicts:
        return "TIE"
    decided = [v for v in verdicts if v != "NEEDS_HUMAN"]
    if not decided:
        return "NEEDS_HUMAN"
    non_tie = {v for v in decided if v != "TIE"}
    if not non_tie:
        return "TIE"
    if len(non_tie) > 1:
        return "NEEDS_HUMAN"
    winner = next(iter(non_tie))
    if winner in ("A", "B", "BOTH_REJECT"):
        return winner  # type: ignore[return-value]
    return "NEEDS_HUMAN"


def get_llm(
    model_name: Optional[str] = None,
    temperature: float = 0.1,
    timeout: int = 45,
):
    """크리틱 LLM 클라이언트. 모델은 DESIGN_CRITIQUE_LLM_MODEL 또는 config로 바꾼다."""
    return chat_model(
        "DESIGN_CRITIQUE_LLM_MODEL",
        default_model=model_name,
        temperature=temperature,
        timeout=timeout,
    )


def attach_motion_features(
    candidate: Dict[str, Any],
    *,
    extractor: Any = None,
) -> Dict[str, Any]:
    """모션 후보에 `motion_features`를 결정론적으로 부착한다(GRAPH-52/#140).

    후보에 `motion_path`(영상/프레임 디렉터리)나 이미 `motion_features`가 있으면
    그 값을 쓰고, 없으면 사본을 그대로 돌려준다. 추출 실패·경로 없음은 조용히
    넘기지 않고 `motion_features`를 붙이지 않은 채 원본을 유지한다.
    """
    if "motion_features" in candidate or not candidate.get("motion_path"):
        return candidate
    if extractor is None:
        from graphs.taste import motion_features as _mf

        extractor = _mf.safe_extract_features
    features = extractor(candidate["motion_path"])
    if not features:
        return candidate
    out = dict(candidate)
    out["motion_features"] = features
    return out


def evaluate_motion_axes(
    candidate_a: Dict[str, Any],
    candidate_b: Dict[str, Any],
    active_axes: List[Dict[str, Any]],
) -> Dict[str, str]:
    """motion 팩 축을 `motion_features` 수치로 결정론 판정한다(LLM 없음).

    수치가 있는 후보만 비교한다. 한쪽만 수치가 있거나 둘 다 없으면 해당 축은
    판정을 만들지 않고 빠진다(호출자는 나머지 축으로 집계). `easing` 하드 제약은
    linear_ratio 차이가 0.25 이상일 때 확정 패로 만든다.
    """

    def _num(cand: Dict[str, Any], key: str) -> Optional[float]:
        feats = cand.get("motion_features")
        if not isinstance(feats, dict):
            return None
        val = feats.get(key)
        return float(val) if isinstance(val, (int, float)) else None

    def _min_seam(cand: Dict[str, Any]) -> Optional[float]:
        return _num(cand, "loop_seam_diff")

    def _abs_audio(cand: Dict[str, Any]) -> Optional[float]:
        val = _num(cand, "audio_offset")
        return abs(val) if val is not None else None

    def _mean_stagger(cand: Dict[str, Any]) -> Optional[float]:
        feats = cand.get("motion_features")
        if not isinstance(feats, dict):
            return None
        offsets = feats.get("stagger_offsets")
        if not isinstance(offsets, list) or len(offsets) < 2:
            return None
        vals = [float(v) for v in offsets if isinstance(v, (int, float))]
        if len(vals) < 2:
            return None
        return sum(vals) / len(vals)

    def _overshoot(cand: Dict[str, Any]) -> Optional[float]:
        return _num(cand, "overshoot_ratio")

    metric_getters = {
        # 축: (getter, higher_is_better)
        "easing": (lambda c: _num(c, "linear_ratio"), False),
        "stagger": (_mean_stagger, True),
        "audio_sync": (_abs_audio, False),
        "anticipation": (_overshoot, True),
        "continuity": (_min_seam, False),
    }

    verdicts: Dict[str, str] = {}
    for axis in active_axes:
        axis_id = str(axis.get("id"))
        getter_info = metric_getters.get(axis_id)
        if getter_info is None:
            continue
        getter, higher_better = getter_info
        a_val, b_val = getter(candidate_a), getter(candidate_b)
        if a_val is None or b_val is None:
            continue
        if abs(a_val - b_val) < 1e-6:
            verdicts[axis_id] = "TIE"
        elif (a_val > b_val) == higher_better:
            verdicts[axis_id] = "A"
        else:
            verdicts[axis_id] = "B"

    # easing 하드 제약: 한쪽이 등속 위주(linear_ratio>=0.75)이고 차이가 크면 확정 패.
    a_lin, b_lin = _num(candidate_a, "linear_ratio"), _num(candidate_b, "linear_ratio")
    if verdicts.get("easing") in ("A", "B") and a_lin is not None and b_lin is not None:
        if abs(a_lin - b_lin) >= 0.25:
            constant_side = "A" if a_lin > b_lin else "B"
            winner = verdicts["easing"]
            if winner == constant_side:
                verdicts["easing"] = "B" if constant_side == "A" else "A"
    # audio_sync 0.1초 초과는 partial reject (어긋난 후보 패 확정).
    a_audio, b_audio = _abs_audio(candidate_a), _abs_audio(candidate_b)
    if "audio_sync" in verdicts:
        a_reject = a_audio is not None and a_audio >= 0.1
        b_reject = b_audio is not None and b_audio >= 0.1
        if a_reject and not b_reject:
            verdicts["audio_sync"] = "B"
        elif b_reject and not a_reject:
            verdicts["audio_sync"] = "A"
        elif a_reject and b_reject:
            verdicts["audio_sync"] = "TIE"

    return verdicts


def resolve_surface_scope(state: DesignCritiqueState) -> str:
    """표면 범위를 정한다(#151). 명시 `surface_scope` > `genre`의 계약 > internal.

    장르 id를 주면 `genres.scope_summary`의 `surface_scope`를 따른다. 장르 모듈이
    없거나 알 수 없는 id면 조용히 internal로 두지 않고 명시값만 쓴다.
    """
    explicit = str(state.get("surface_scope") or "").strip()
    if explicit:
        return explicit
    genre = str(state.get("genre") or "").strip()
    if genre:
        try:
            from graphs.adapters import genres

            return str(genres.scope_summary(genre)["surface_scope"])
        except Exception:  # noqa: BLE001 - 장르를 못 읽으면 internal(기본)로 둔다
            return "internal"
    return "internal"


def attach_zoom_patches_for_candidate(
    candidate: Dict[str, Any],
    settings: DesignCritiqueSettings,
    state: DesignCritiqueState,
) -> Dict[str, Any]:
    """후보에 감사 좌표 기반 확대 패치를 붙인다(#159, 옵트인).

    `dom_audit`이 이미 있으면 그 좌표로만 자르고(Playwright 불필요), 없고
    `config.audit.enabled` + `candidate.url`이면 라이브 감사를 한 번 돈다.
    실패·경로 없음은 조용히 원본을 유지한다 — 크롭은 판정을 막지 않는다.
    """
    if not settings.zoom_patches or not candidate:
        return candidate
    try:
        from graphs.adapters import zoom_patches
    except Exception:  # noqa: BLE001 - PIL 등 선택 의존성 부재 시 원본 유지
        return candidate

    config = state.get("config") or {}
    audit_cfg = config.get("audit") if isinstance(config.get("audit"), dict) else {}
    out = dict(candidate)
    dom_audit = out.get("dom_audit")

    if not isinstance(dom_audit, dict):
        if not (audit_cfg.get("enabled") and out.get("url")):
            return out
        try:
            from graphs.adapters import live_audit

            report = live_audit.run_live_audit(
                [str(out["url"])],
                crops=True,
                out_dir=config.get("zoom_patch_dir"),
                patch_dir=config.get("zoom_patch_dir"),
                check=False,
            )
        except Exception:  # noqa: BLE001 - 감사 불가면 크롭 없이 진행
            return out
        out["dom_audit"] = report
        dom_audit = report

    if not isinstance(dom_audit, dict):
        return out

    try:
        candidate_png = out.get("full_page_screenshot") or out.get("fullPageScreenshot")
        dpr = out.get("dpr") if isinstance(out.get("dpr"), (int, float)) else 1
        audit_copy = dict(dom_audit)
        entries = [
            dict(entry) if isinstance(entry, Mapping) else entry
            for entry in (audit_copy.get("entries") or [])
        ]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry.setdefault("dpr", dpr)
            if (
                candidate_png
                and not entry.get("fullPageScreenshot")
                and Path(str(candidate_png)).is_file()
            ):
                entry["fullPageScreenshot"] = str(candidate_png)
        audit_copy["entries"] = entries

        regions = zoom_patches.regions_from_audit(
            audit_copy, max_patches=settings.max_zoom_patches
        )
        if not regions:
            return out

        out_dir = config.get("zoom_patch_dir") or state.get("run_dir")
        if out_dir is None:
            out_dir = tempfile.mkdtemp(prefix="zoom_patches_")

        patches = zoom_patches.patches_from_audit(
            audit_copy, out_dir, max_patches=settings.max_zoom_patches
        )
        if not patches:
            return out

        full_png: Optional[str] = None
        if candidate_png and Path(str(candidate_png)).is_file():
            full_png = str(candidate_png)
        else:
            for entry in entries:
                if isinstance(entry, dict) and entry.get("fullPageScreenshot"):
                    full_png = str(entry["fullPageScreenshot"])
                    break

        return zoom_patches.attach_zoom_patches(out, patches, full_png=full_png)
    except Exception:  # noqa: BLE001 - 크롭 실패는 판정을 막지 않는다
        return out


def axis_candidate_view(
    candidate: Dict[str, Any],
    axis_id: str,
    settings: DesignCritiqueSettings,
    *,
    swapped: bool = False,
) -> Dict[str, Any]:
    """축별로 확대 패치 첨부 여부를 결정한 후보 뷰(#159).

    `zoom_patch_axes`에 든 축에서만 패치를 붙이고, swap 재판정에는
    `swap_patch_check=True`일 때만 붙인다(VLM 이미지 블록 비용 상한).
    """
    if not candidate.get("zoom_patches"):
        return candidate
    scoped = str(axis_id) in tuple(settings.zoom_patch_axes or ())
    if swapped:
        scoped = scoped and bool(settings.swap_patch_check)
    if scoped:
        return candidate
    from graphs.adapters import zoom_patches

    return zoom_patches.without_zoom_patches(candidate)


def prepare_context(state: DesignCritiqueState) -> Dict[str, Any]:
    """설정, 재료 인덱스, 자산별 축 팩을 로드한다. 재료가 비어 있어도 통과한다."""
    settings = resolve_settings(state.get("config"))
    asset_type = state.get("asset_type") or "logo"
    materials = load_materials(settings.material_index_path, state.get("tags"))
    active_axes, pack_mode = load_axis_pack(asset_type, settings.axis_packs_dir)
    cand_a = state.get("candidate_a") or {}
    cand_b = state.get("candidate_b") or {}
    if str(asset_type).strip().lower() == "motion":
        cand_a = attach_motion_features(cand_a)
        cand_b = attach_motion_features(cand_b)
    if settings.zoom_patches:
        cand_a = attach_zoom_patches_for_candidate(cand_a, settings, state)
        cand_b = attach_zoom_patches_for_candidate(cand_b, settings, state)
    return {
        "asset_type": asset_type,
        "materials": materials,
        "active_axes": active_axes,
        "pack_mode": pack_mode,
        "candidate_a": cand_a,
        "candidate_b": cand_b,
        "status": "context_prepared",
    }


def rules_layer(state: DesignCritiqueState) -> Dict[str, Any]:
    """규칙 층: JSON 룰셋으로 후보 A/B를 결정론 검사한다. 후보를 떨어뜨리는 게이트는 두지 않는다."""
    settings = resolve_settings(state.get("config"))
    asset_type = state.get("asset_type") or "logo"
    surface_scope = resolve_surface_scope(state)
    ruleset = load_ruleset(asset_type, settings.rules_dir, surface_scope=surface_scope)

    cand_a = state.get("candidate_a") or {}
    cand_b = state.get("candidate_b") or {}

    findings_a, not_verified_a = evaluate_ruleset_for_candidate(
        cand_a, "candidate_a", ruleset, rules_dir=settings.rules_dir
    )
    findings_b, not_verified_b = evaluate_ruleset_for_candidate(
        cand_b, "candidate_b", ruleset, rules_dir=settings.rules_dir
    )

    rule_results = {
        "asset_type": asset_type,
        "ruleset": ruleset.get("asset_type", "default"),
        "surface_scope": ruleset.get("surface_scope", "internal"),
        "candidate_a_passed": not any(f["severity"] == "blocker" for f in findings_a),
        "candidate_b_passed": not any(f["severity"] == "blocker" for f in findings_b),
        "findings": findings_a + findings_b,
        "not_verified": not_verified_a + not_verified_b,
    }
    return {
        "rule_results": rule_results,
        "status": "rules_evaluated",
    }


def route_to_axes(state: DesignCritiqueState):
    """활성 축 목록만큼 judge_axis로 팬아웃한다. 축이 없으면(print 등) synthesizer로 직행한다."""
    active_axes = state.get("active_axes") or []
    if not active_axes:
        return "synthesizer"

    return [
        Send(
            "judge_axis",
            {
                "axis": axis,
                "brief": state.get("brief") or "",
                "asset_type": state.get("asset_type") or "logo",
                "candidate_a": state.get("candidate_a") or {},
                "candidate_b": state.get("candidate_b") or {},
                "materials": state.get("materials") or [],
                "config": state.get("config") or {},
            },
        )
        for axis in active_axes
    ]


def extract_image_refs(candidate: Dict[str, Any]) -> List[Any]:
    """후보 dict에서 이미지 참조를 문서 순서대로 모은다."""
    refs: List[Any] = []
    for key in ("image", "image_path", "image_url"):
        if candidate.get(key):
            refs.append(candidate[key])
    for key in ("images", "image_paths"):
        value = candidate.get(key)
        if isinstance(value, (list, tuple)):
            refs.extend(v for v in value if v)
    return refs


def strip_image_fields(candidate: Dict[str, Any]) -> Dict[str, Any]:
    """텍스트 프롬프트에 파일 경로가 새지 않도록 이미지·감사 필드만 뺀 사본.

    `dom_audit`·`motion_features`는 수십 KB짜리 결정론 감사 원본이라 LLM 프롬프트에
    넣지 않는다. 규칙 층과 motion 축 판정이 직접 소비한다.
    """
    excluded = set(IMAGE_FIELD_NAMES) | {
        "dom_audit",
        "motion_features",
        "motion_path",
        "zoom_patches",
        "image_labels",
        "_base_images",
    }
    return {k: v for k, v in candidate.items() if k not in excluded}


def _image_ref_value(ref: Any) -> str:
    if isinstance(ref, str) and ref.strip():
        return ref.strip()
    if isinstance(ref, dict):
        for key in ("url", "path", "image", "image_url"):
            value = ref.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    raise CritiqueImageError(f"이미지 참조를 해석할 수 없습니다: {ref!r}")


def _sniff_image_mime(path: Path) -> str:
    head = path.read_bytes()[:12]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:4] == b"GIF8":
        return "image/gif"
    raise CritiqueImageError(
        f"지원하지 않는 이미지 형식입니다(PNG/JPEG/WebP/GIF만): {path}"
    )


def resolve_image_url(ref: Any, base_dir: Path) -> str:
    """이미지 참조를 data URI 또는 http(s) URL로 정규화한다."""
    value = _image_ref_value(ref)
    if value.startswith(("data:image/", "http://", "https://")):
        return value
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    if not path.is_file():
        raise CritiqueImageError(f"이미지 파일이 없습니다: {path}")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise CritiqueImageError(
            f"이미지가 너무 큽니다({MAX_IMAGE_BYTES} bytes 초과): {path}"
        )
    mime = _sniff_image_mime(path)
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def image_content_blocks(
    candidate: Dict[str, Any],
    label: str,
    base_dir: Path,
    max_images: int = MAX_IMAGES_PER_CANDIDATE,
) -> List[Dict[str, Any]]:
    """후보 이미지를 라벨이 붙은 비전 블록으로 만든다."""
    refs = extract_image_refs(candidate)
    if len(refs) > max_images:
        raise CritiqueImageError(
            f"후보 {label} 이미지가 {max_images}장을 넘습니다: {len(refs)}"
        )
    blocks: List[Dict[str, Any]] = []
    labels = candidate.get("image_labels")
    for idx, ref in enumerate(refs, 1):
        custom: Optional[str] = None
        if isinstance(labels, (list, tuple)) and idx - 1 < len(labels):
            value = labels[idx - 1]
            if isinstance(value, str) and value.strip():
                custom = value.strip()
        text = f"[{label}] {custom}" if custom else f"[{label}] 첨부 이미지 {idx}"
        blocks.append({"type": "text", "text": text})
        blocks.append(
            {
                "type": "image_url",
                "image_url": {"url": resolve_image_url(ref, base_dir)},
            }
        )
    return blocks


def attach_image_blocks(messages: List[Any], blocks: List[Dict[str, Any]]) -> List[Any]:
    """마지막 human 메시지 뒤에 비전 블록을 붙인다. 이미지가 없으면 그대로."""
    if not blocks:
        return messages
    out = list(messages)
    for i in range(len(out) - 1, -1, -1):
        if getattr(out[i], "type", "") != "human":
            continue
        content = out[i].content
        if isinstance(content, str):
            new_content = [{"type": "text", "text": content}, *blocks]
        elif isinstance(content, list):
            new_content = [*content, *blocks]
        else:
            new_content = [{"type": "text", "text": str(content)}, *blocks]
        out[i] = out[i].model_copy(update={"content": new_content})
        return out
    out.append(HumanMessage(content=blocks))
    return out


def _invoke_axis_pair(
    evaluator: Any,
    prompt: ChatPromptTemplate,
    settings: DesignCritiqueSettings,
    axis: Dict[str, Any],
    brief: str,
    materials: List[Dict[str, Any]],
    first_label: str,
    first_candidate: Dict[str, Any],
    second_label: str,
    second_candidate: Dict[str, Any],
) -> AxisJudgementOutput:
    variables = {
        "axis_id": axis.get("id", ""),
        "axis_label": axis.get("label", axis.get("id", "")),
        "rubric": axis.get("rubric", ""),
        "brief": brief or "(브리프 미제공)",
        "materials": json.dumps(materials, ensure_ascii=False) if materials else "[]",
        "first_label": first_label,
        "first_candidate": json.dumps(
            strip_image_fields(first_candidate), ensure_ascii=False
        ),
        "second_label": second_label,
        "second_candidate": json.dumps(
            strip_image_fields(second_candidate), ensure_ascii=False
        ),
    }
    messages = prompt.format_messages(**variables)
    blocks = image_content_blocks(
        first_candidate,
        first_label,
        settings.image_base_dir,
        settings.max_images_per_candidate,
    ) + image_content_blocks(
        second_candidate,
        second_label,
        settings.image_base_dir,
        settings.max_images_per_candidate,
    )
    messages = attach_image_blocks(messages, blocks)
    return evaluator.invoke(ChatPromptValue(messages=messages))


def judge_axis(state: AxisTaskState) -> Dict[str, Any]:
    """단일 축 판정 노드: (A, B) 정방향 + (B, A) 자리 바꿈 재판정을 수행한다.

    motion 팩 축은 `motion_features` 수치가 양쪽에 있으면 LLM 없이 결정론으로
    판정한다(수치가 이기고 LLM이 뒤집지 않는다 — 루브릭 4조).
    """
    axis = state["axis"]
    cand_a = state.get("candidate_a") or {}
    cand_b = state.get("candidate_b") or {}
    asset_type = str(state.get("asset_type") or "").strip().lower()

    if asset_type == "motion":
        deterministic = evaluate_motion_axes(cand_a, cand_b, [axis])
        axis_id = str(axis.get("id", "unknown"))
        if axis_id in deterministic:
            verdict = deterministic[axis_id]
            return {
                "axis_results": [
                    {
                        "axis_id": axis_id,
                        "layer": axis.get("layer", "core"),
                        "verdict": verdict,
                        "forward_winner": verdict,
                        "swapped_winner_raw": verdict,
                        "swapped_winner_mapped": verdict,
                        "swap_consistent": True,
                        "rationale": f"motion_features 결정론 판정 ({axis_id}) -> {verdict}",
                        "findings": [],
                        "deterministic": True,
                    }
                ]
            }

    settings = resolve_settings(state.get("config"))
    system_tpl, user_tpl = load_prompts(settings.prompts_path, settings)

    prompt = ChatPromptTemplate.from_messages(
        [("system", system_tpl), ("user", user_tpl)]
    )
    llm = get_llm(
        model_name=settings.model_name,
        temperature=settings.temperature,
        timeout=settings.llm_timeout_sec,
    )
    evaluator = llm.with_structured_output(AxisJudgementOutput)

    brief = state.get("brief") or ""
    materials = state.get("materials") or []

    axis_id = str(axis.get("id") or "")
    forward_a = axis_candidate_view(cand_a, axis_id, settings, swapped=False)
    forward_b = axis_candidate_view(cand_b, axis_id, settings, swapped=False)
    swap_a = axis_candidate_view(cand_b, axis_id, settings, swapped=True)
    swap_b = axis_candidate_view(cand_a, axis_id, settings, swapped=True)

    try:
        forward_res = _invoke_axis_pair(
            evaluator,
            prompt,
            settings,
            axis,
            brief,
            materials,
            "A",
            forward_a,
            "B",
            forward_b,
        )
        forward_winner: Verdict = forward_res.winner
        rationale = forward_res.rationale
        findings = [f.model_dump() for f in forward_res.findings]
    except Exception as exc:
        return {
            "axis_results": [
                {
                    "axis_id": axis.get("id", "unknown"),
                    "layer": axis.get("layer", "core"),
                    "verdict": "NEEDS_HUMAN",
                    "forward_winner": "NEEDS_HUMAN",
                    "swapped_winner_raw": "NEEDS_HUMAN",
                    "swapped_winner_mapped": "NEEDS_HUMAN",
                    "swap_consistent": False,
                    "rationale": f"축 판정 호출 실패: {exc}",
                    "findings": [
                        {
                            "severity": "major",
                            "location": f"axis:{axis.get('id', 'unknown')}",
                            "fix": "LLM 호출 오류를 확인하고 해당 축을 수동 판정하세요.",
                        }
                    ],
                }
            ]
        }

    if settings.swap_check:
        try:
            swapped_res = _invoke_axis_pair(
                evaluator,
                prompt,
                settings,
                axis,
                brief,
                materials,
                "A",
                swap_a,
                "B",
                swap_b,
            )
            swapped_raw: Verdict = swapped_res.winner
            swapped_mapped = map_swapped_choice(swapped_raw)
        except Exception:
            swapped_raw = "NEEDS_HUMAN"
            swapped_mapped = "NEEDS_HUMAN"
    else:
        swapped_raw = forward_winner
        swapped_mapped = forward_winner

    swap_consistent = forward_winner == swapped_mapped
    axis_verdict: Verdict = forward_winner if swap_consistent else "NEEDS_HUMAN"

    return {
        "axis_results": [
            {
                "axis_id": axis.get("id", "unknown"),
                "layer": axis.get("layer", "core"),
                "verdict": axis_verdict,
                "forward_winner": forward_winner,
                "swapped_winner_raw": swapped_raw,
                "swapped_winner_mapped": swapped_mapped,
                "swap_consistent": swap_consistent,
                "rationale": rationale,
                "findings": findings,
            }
        ]
    }


def synthesizer(state: DesignCritiqueState) -> Dict[str, Any]:
    """규칙 층과 축 판정 층 결과를 종합해 최종 판정(점수 없음)을 내린다."""
    rule_results = state.get("rule_results") or {}
    axis_results = state.get("axis_results") or []
    pack_mode = state.get("pack_mode") or "axes"

    rule_findings: List[Dict[str, str]] = list(rule_results.get("findings") or [])
    axis_findings: List[Dict[str, str]] = []
    for ax in axis_results:
        axis_findings.extend(ax.get("findings") or [])

    if pack_mode == "rules_only" or not axis_results:
        a_ok = bool(rule_results.get("candidate_a_passed", True))
        b_ok = bool(rule_results.get("candidate_b_passed", True))
        if not a_ok and not b_ok:
            verdict: Verdict = "BOTH_REJECT"
            verdict_reason = "rules_only_both_blocked"
        elif a_ok and not b_ok:
            verdict = "A"
            verdict_reason = "rules_only_b_blocked"
        elif b_ok and not a_ok:
            verdict = "B"
            verdict_reason = "rules_only_a_blocked"
        else:
            verdict = "TIE"
            verdict_reason = "rules_only_both_passed"
        forward_verdict: Verdict = verdict
        swapped_verdict_mapped: Verdict = verdict
        swap_consistent = True
        flip_axes: List[str] = []
        allowed_flips = 0
    else:
        forward_verdict = aggregate_axis_verdicts(
            [str(r.get("forward_winner", "NEEDS_HUMAN")) for r in axis_results]
        )
        swapped_verdict_mapped = aggregate_axis_verdicts(
            [str(r.get("swapped_winner_mapped", "NEEDS_HUMAN")) for r in axis_results]
        )
        flip_axes = [
            str(r.get("axis_id", "unknown"))
            for r in axis_results
            if not bool(r.get("swap_consistent", False))
        ]
        allowed_flips = allowed_axis_flips(len(axis_results))
        swap_consistent = forward_verdict == swapped_verdict_mapped

        if forward_verdict == "NEEDS_HUMAN":
            verdict = "NEEDS_HUMAN"
            verdict_reason = "axis_divergence"
        elif len(flip_axes) > allowed_flips:
            verdict = "NEEDS_HUMAN"
            verdict_reason = "swap_flip_threshold"
        elif flip_axes:
            verdict = forward_verdict
            verdict_reason = "majority_with_axis_flips"
        else:
            verdict = forward_verdict
            verdict_reason = "consensus"

    all_findings = rule_findings + axis_findings
    summary = (
        f"verdict={verdict} ({verdict_reason}), "
        f"axes={len(axis_results)}, "
        f"swap_flips={len(flip_axes)}/{allowed_flips} allowed, "
        f"findings={len(all_findings)}"
    )

    output = {
        "asset_type": state.get("asset_type") or "logo",
        "surface_scope": rule_results.get("surface_scope", "internal"),
        "pack_mode": pack_mode,
        "verdict": verdict,
        "verdict_reason": verdict_reason,
        "forward_verdict": forward_verdict,
        "swapped_verdict_mapped": swapped_verdict_mapped,
        "swap_consistent": swap_consistent,
        "axis_swap_flips": flip_axes,
        "allowed_axis_flips": allowed_flips,
        "axes": axis_results,
        "rules": rule_results,
        "findings": all_findings,
        "summary": summary,
    }

    return {
        "verdict": verdict,
        "verdict_reason": verdict_reason,
        "forward_verdict": forward_verdict,
        "swapped_verdict_mapped": swapped_verdict_mapped,
        "swap_consistent": swap_consistent,
        "findings": all_findings,
        "summary": summary,
        "output": output,
        "status": "completed",
    }


def build_design_critique_graph(checkpointer=None):
    builder = StateGraph(DesignCritiqueState)

    builder.add_node("prepare_context", prepare_context)
    builder.add_node("rules_layer", rules_layer)
    builder.add_node("judge_axis", judge_axis)
    builder.add_node("synthesizer", synthesizer)

    builder.add_edge(START, "prepare_context")
    builder.add_edge("prepare_context", "rules_layer")
    builder.add_conditional_edges(
        "rules_layer",
        route_to_axes,
        ["judge_axis", "synthesizer"],
    )
    builder.add_edge("judge_axis", "synthesizer")
    builder.add_edge("synthesizer", END)

    return builder.compile(checkpointer=checkpointer)


graph = build_design_critique_graph()
