"""genres — 상업 장르 구조 레시피 4종 (GRAPH-152).

장르 레시피는 **판단 기준의 정본**이 아니라 **구조 계약**이다. 어떤 섹션을 어떤
순서로, 어떤 그리드·타이포·색 역할로 짜는지, 무엇을 증거로 남겨야 하는지를
JSON으로 고정한다. 비평 축·규칙 자체는 `design_critique`(#139·#140)가 소유하며,
이 모듈은 그 팩을 **지목**만 한다.

| 장르 id | 파일 | 기본 비평 팩 | 목업 템플릿 |
| --- | --- | --- | --- |
| `b2b-saas` | `b2b-saas.json` | landing | `web_thumb_1200x900` |
| `d2c-commerce` | `d2c-commerce.json` | landing | `mobile_board` |
| `package-print` | `package-print.json` | print(규칙 층) | `package_board` |
| `studio-creative` | `studio-creative.json` | landing | `web_thumb_1200x900` |

표면 계약(#151): 각 레시피는 `surface_scope`(`internal`|`client-bespoke`),
`svg_scope`(`diagrams_and_icons_only`), `style_separation_rule`, `rights_policy`
(`client_assets_only`|`ai_demo_disclosed`), `hybrid_preset`(2.5단계 화풍 프리셋)을
함께 선언한다. `client-bespoke`면 `design_critique`가 하우스 토큰·내부 흔적·연락처/URL
누출·비도식 대형 일러스트 SVG를 blocker/major로 검사한다
(`graphs/config/design_critique/rules/client_bespoke.json`).

`graphs/config/genres/registry.json`가 색인이고, 각 파일은 같은 스키마를 따른다.

사용::

    from graphs.adapters import genres

    genres.list_recipes()                 # ['b2b-saas', 'd2c-commerce', ...]
    recipe = genres.load_recipe("b2b-saas")
    recipe.sections[0]["id"]              # 'hero'
    genres.check_brief("b2b-saas", "..." ) # 빠진 필수 증거·금지 패턴 힌트
    genres.mockup_args("b2b-saas")         # {'template': 'web_thumb_1200x900', ...}
    genres.scope_summary("studio-creative") # surface/svg/rights/hybrid 프리셋
    genres.hybrid_preset_for("b2b-saas")   # 'b2b-tech-object' (visual_hybrid)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from graphs.adapters import mockups

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config" / "genres"
REGISTRY_NAME = "registry.json"

#: 모든 레시피가 가져야 하는 키. 하나라도 빠지면 로드 시 멈춘다.
REQUIRED_KEYS = (
    "id",
    "title",
    "summary",
    "asset_type",
    "sections",
    "design_contract",
    "required_proofs",
    "anti_patterns",
    "critique",
    "package",
)

#: 섹션이 반드시 가져야 하는 키.
SECTION_KEYS = ("id", "role", "intent", "layout", "must_include", "avoid")

#: 표면 범위 — 이 산출물이 내부 작업물인지, 고객 맞춤(client-bespoke)인지(#151).
VALID_SURFACE_SCOPES = ("internal", "client-bespoke")
#: SVG 사용 범위 — 일러스트·도형 키비주얼은 금지하고 도식·아이콘만.
VALID_SVG_SCOPES = ("diagrams_and_icons_only",)
#: 권리 정책 — 고객 자산만 쓰는지, AI 시연물을 고지하고 쓰는지.
VALID_RIGHTS_POLICIES = ("client_assets_only", "ai_demo_disclosed")

#: `hybrid_preset`가 가리킬 수 있는 2.5단계 화풍 프리셋(`graphs/adapters/visual_hybrid.py`).
VALID_HYBRID_PRESETS = (
    "care-interior",
    "d2c-product-studio",
    "b2b-tech-object",
    "package-material",
    "editorial-brand",
)

#: 장르 → 화풍 프리셋 기본 매핑. `studio-creative`는 브랜드 성격에 따라 둘 중
#: 하나를 JSON에서 고른다(`editorial-brand` 또는 `care-interior`).
HYBRID_PRESET_DEFAULTS: Dict[str, str] = {
    "b2b-saas": "b2b-tech-object",
    "d2c-commerce": "d2c-product-studio",
    "package-print": "package-material",
    "studio-creative": "editorial-brand",
}

#: 장르별로 허용되는 프리셋(studio-creative만 두 가지).
GENRE_HYBRID_PRESETS: Dict[str, Tuple[str, ...]] = {
    "b2b-saas": ("b2b-tech-object",),
    "d2c-commerce": ("d2c-product-studio",),
    "package-print": ("package-material",),
    "studio-creative": ("editorial-brand", "care-interior"),
}

#: 표면·SVG·권리·화풍 계약 키(#151). 레시피는 이 블록을 반드시 가진다.
SCOPE_KEYS = (
    "surface_scope",
    "svg_scope",
    "style_separation_rule",
    "rights_policy",
    "hybrid_preset",
)


class GenreError(RuntimeError):
    """레시피 파일이 없거나 스키마가 깨졌을 때."""


@dataclass(frozen=True)
class Recipe:
    """장르 레시피 한 벌. 원문 JSON은 `raw`에 그대로 남긴다."""

    id: str
    title: str
    summary: str
    asset_type: str
    audience: str
    buying_question: str
    sections: List[Dict[str, Any]]
    design_contract: Dict[str, Any]
    required_proofs: List[str]
    anti_patterns: List[str]
    critique: Dict[str, Any]
    package: Dict[str, Any]
    qa_checklist: List[str]
    raw: Dict[str, Any]
    source: Path
    surface_scope: str = "internal"
    svg_scope: str = "diagrams_and_icons_only"
    style_separation_rule: str = ""
    rights_policy: str = "client_assets_only"
    hybrid_preset: str = ""

    @property
    def mockup_template(self) -> str:
        return str(self.package.get("template", "web_thumb_1200x900"))

    @property
    def is_client_bespoke(self) -> bool:
        """고객 맞춤 표면인가 — 하우스 토큰·내부 흔적 누출이 blocker가 된다."""
        return self.surface_scope == "client-bespoke"

    def section(self, section_id: str) -> Dict[str, Any]:
        for section in self.sections:
            if section["id"] == section_id:
                return section
        raise GenreError(f"{self.id}: 섹션 '{section_id}'가 없다")


def config_dir(root: Optional[Path] = None) -> Path:
    return Path(root) if root is not None else CONFIG_DIR


def load_registry(root: Optional[Path] = None) -> Dict[str, Any]:
    path = config_dir(root) / REGISTRY_NAME
    if not path.is_file():
        raise GenreError(f"장르 레지스트리가 없다: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GenreError(f"장르 레지스트리 JSON이 깨졌다: {path}: {exc}") from exc
    if not isinstance(data.get("recipes"), list) or not data["recipes"]:
        raise GenreError(f"장르 레지스트리에 recipes 배열이 비었다: {path}")
    return data


def list_recipes(root: Optional[Path] = None) -> List[str]:
    entries = load_registry(root)["recipes"]
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("id") or not entry.get("file"):
            raise GenreError(f"장르 레지스트리 항목에 id/file이 없다: {entry!r}")
    return [entry["id"] for entry in entries]


def _require(value: Any, where: str) -> Any:
    if value is None or value == "" or value == []:
        raise GenreError(f"{where}가 비었다 — 레시피 계약을 채워라")
    return value


def _validate(data: Mapping[str, Any], path: Path) -> None:
    missing = [key for key in REQUIRED_KEYS if key not in data]
    if missing:
        raise GenreError(f"{path.name}에 필수 키가 없다: {', '.join(missing)}")
    if data["id"] != path.stem:
        raise GenreError(
            f"{path.name}: id({data['id']})와 파일 이름({path.stem})이 다르다"
        )
    for key in ("title", "summary", "asset_type"):
        _require(data.get(key), f"{path.name}.{key}")
    sections = data.get("sections")
    if not isinstance(sections, list) or len(sections) < 4:
        raise GenreError(f"{path.name}.sections는 4개 이상이어야 한다")
    seen = set()
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            raise GenreError(f"{path.name}.sections[{index}]는 객체여야 한다")
        for key in SECTION_KEYS:
            if key not in section:
                raise GenreError(f"{path.name}.sections[{index}]에 {key}가 없다")
        if section["id"] in seen:
            raise GenreError(f"{path.name}: 섹션 id '{section['id']}'가 중복됐다")
        seen.add(section["id"])
        if not section["must_include"]:
            raise GenreError(
                f"{path.name}.sections[{index}]: must_include가 비면 증거 없는 섹션이 된다"
            )
    if not data.get("required_proofs"):
        raise GenreError(
            f"{path.name}.required_proofs가 비었다 — 장르마다 채워야 하는 증거가 있어야 한다"
        )
    if not data.get("anti_patterns"):
        raise GenreError(f"{path.name}.anti_patterns가 비었다 — 하지 말 것을 명시하라")
    contract = data.get("design_contract")
    if not isinstance(contract, dict) or not contract:
        raise GenreError(f"{path.name}.design_contract는 비어 있으면 안 된다")
    critique = data.get("critique")
    if not isinstance(critique, dict) or "asset_type" not in critique:
        raise GenreError(f"{path.name}.critique.asset_type이 필요하다")
    if critique["asset_type"] != data["asset_type"]:
        raise GenreError(
            f"{path.name}: asset_type({data['asset_type']})과 "
            f"critique.asset_type({critique['asset_type']})이 다르다 — 비평 팩이 어긋난다"
        )
    package = data.get("package")
    if not isinstance(package, dict) or "template" not in package:
        raise GenreError(f"{path.name}.package.template이 필요하다")
    template = package["template"]
    if template not in mockups.list_templates():
        raise GenreError(
            f"{path.name}.package.template={template!r}가 목업 템플릿에 없다 "
            f"(있는 것: {', '.join(mockups.list_templates())})"
        )
    # recipe의 입력 이름이 대상 템플릿의 필수 입력을 모두 덮는지 확인한다.
    template_obj = mockups.load_template(template)
    required = {
        op["input"]
        for op in template_obj.layout
        if op["op"] == "image" and not op.get("optional")
    }
    required |= {
        name
        for op in template_obj.layout
        if op["op"] == "row"
        for name in op.get("inputs", [])
    }
    declared = set(package.get("inputs") or [])
    if not declared:
        raise GenreError(f"{path.name}.package.inputs가 비었다")
    missing_inputs = sorted(required - declared)
    if missing_inputs:
        raise GenreError(
            f"{path.name}.package.inputs에 템플릿 {template}의 필수 입력이 빠졌다: "
            f"{', '.join(missing_inputs)}"
        )
    _validate_scope(data, path)


def _validate_scope(data: Mapping[str, Any], path: Path) -> None:
    """표면·SVG·권리·화풍 계약을 검증한다(#151).

    기존 호출부·테스트가 깨지지 않도록 키가 **없으면** 통과시키되(하위 호환),
    키가 있으면 값이 계약 안에 있어야 하고 장르↔프리셋 매핑도 맞아야 한다.
    """
    genre_id = str(data.get("id") or "")

    surface_scope = data.get("surface_scope")
    if surface_scope is not None and surface_scope not in VALID_SURFACE_SCOPES:
        raise GenreError(
            f"{path.name}.surface_scope={surface_scope!r}가 계약에 없다 "
            f"(가능: {', '.join(VALID_SURFACE_SCOPES)})"
        )

    svg_scope = data.get("svg_scope")
    if svg_scope is not None and svg_scope not in VALID_SVG_SCOPES:
        raise GenreError(
            f"{path.name}.svg_scope={svg_scope!r}는 허용되지 않는다 — "
            f"SVG는 도식·아이콘에만 쓴다({', '.join(VALID_SVG_SCOPES)})"
        )

    rights_policy = data.get("rights_policy")
    if rights_policy is not None and rights_policy not in VALID_RIGHTS_POLICIES:
        raise GenreError(
            f"{path.name}.rights_policy={rights_policy!r}가 계약에 없다 "
            f"(가능: {', '.join(VALID_RIGHTS_POLICIES)})"
        )

    rule = data.get("style_separation_rule")
    if rule is not None and not str(rule).strip():
        raise GenreError(
            f"{path.name}.style_separation_rule가 비었다 — 어떤 하우스 스타일을 "
            "해제하는지 적어라"
        )

    preset = data.get("hybrid_preset")
    if preset is not None:
        if preset not in VALID_HYBRID_PRESETS:
            raise GenreError(
                f"{path.name}.hybrid_preset={preset!r}가 화풍 프리셋에 없다 "
                f"(가능: {', '.join(VALID_HYBRID_PRESETS)})"
            )
        allowed = GENRE_HYBRID_PRESETS.get(genre_id)
        if allowed is not None and preset not in allowed:
            raise GenreError(
                f"{path.name}: 장르 {genre_id}의 hybrid_preset는 "
                f"{', '.join(allowed)} 중 하나여야 한다(현재 {preset!r})"
            )
        if surface_scope == "client-bespoke" and not str(rule or "").strip():
            raise GenreError(
                f"{path.name}: client-bespoke 레시피는 style_separation_rule이 필요하다 "
                "(하우스 스타일 해제 근거 없이 고객 맞춤을 선언할 수 없다)"
            )


def load_recipe(name: str, root: Optional[Path] = None) -> Recipe:
    """레시피를 읽고 스키마를 검증한다. 계약이 깨지면 `GenreError`."""
    registry = load_registry(root)
    entry = next((item for item in registry["recipes"] if item["id"] == name), None)
    if entry is None:
        raise GenreError(
            f"장르 레시피 '{name}'가 없다 (있는 것: {', '.join(list_recipes(root))})"
        )
    path = config_dir(root) / entry["file"]
    if not path.is_file():
        raise GenreError(f"레시피 파일이 없다: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GenreError(f"레시피 JSON이 깨졌다: {path}: {exc}") from exc
    _validate(data, path)
    if (
        entry.get("mockup_template")
        and entry["mockup_template"] != data["package"]["template"]
    ):
        raise GenreError(
            f"{path.name}: registry의 mockup_template({entry['mockup_template']})과 "
            f"package.template({data['package']['template']})이 다르다"
        )
    return Recipe(
        id=data["id"],
        title=data["title"],
        summary=data["summary"],
        asset_type=data["asset_type"],
        audience=str(data.get("audience", "")),
        buying_question=str(data.get("buying_question", "")),
        sections=list(data["sections"]),
        design_contract=dict(data["design_contract"]),
        required_proofs=list(data["required_proofs"]),
        anti_patterns=list(data["anti_patterns"]),
        critique=dict(data["critique"]),
        package=dict(data["package"]),
        qa_checklist=list(data.get("qa_checklist") or []),
        raw=dict(data),
        source=path,
        surface_scope=str(data.get("surface_scope") or "internal"),
        svg_scope=str(data.get("svg_scope") or VALID_SVG_SCOPES[0]),
        style_separation_rule=str(data.get("style_separation_rule") or ""),
        rights_policy=str(data.get("rights_policy") or "client_assets_only"),
        hybrid_preset=str(
            data.get("hybrid_preset") or HYBRID_PRESET_DEFAULTS.get(str(data["id"]), "")
        ),
    )


def load_all(root: Optional[Path] = None) -> Dict[str, Recipe]:
    return {name: load_recipe(name, root) for name in list_recipes(root)}


def hybrid_preset_for(name: str, root: Optional[Path] = None) -> str:
    """장르 id → 2.5단계 화풍 프리셋 id(`graphs/adapters/visual_hybrid.py`).

    레시피의 `hybrid_preset`가 정본이고, 없으면 기본 매핑으로 떨어진다.
    프리셋이 없는 장르는 `GenreError`.
    """
    recipe = load_recipe(name, root)
    preset = recipe.hybrid_preset or HYBRID_PRESET_DEFAULTS.get(recipe.id, "")
    if not preset:
        raise GenreError(f"{recipe.id}: hybrid_preset가 없다 — 화풍 프리셋을 지정하라")
    return preset


def scope_summary(name: str, root: Optional[Path] = None) -> Dict[str, Any]:
    """표면·SVG·권리·화풍 계약을 한 덩어리로 돌려준다(검수·문서·CLI 공용).

    `client_bespoke=True`면 `design_critique`가 하우스 토큰 누출·내부 흔적을
    blocker로 본다(`graphs/config/design_critique/rules/*.json`의
    `client_bespoke_scope` 규칙).
    """
    recipe = load_recipe(name, root)
    return {
        "genre": recipe.id,
        "surface_scope": recipe.surface_scope,
        "svg_scope": recipe.svg_scope,
        "style_separation_rule": recipe.style_separation_rule,
        "rights_policy": recipe.rights_policy,
        "hybrid_preset": recipe.hybrid_preset,
        "client_bespoke": recipe.is_client_bespoke,
    }


def mockup_args(name: str, root: Optional[Path] = None) -> Dict[str, Any]:
    """`mockups.package()` 호출에 필요한 템플릿·입력 이름·설명을 돌려준다.

    `extras`는 **정보용**이다 — 실제 후처리는 템플릿 JSON(`graphs/config/mockups/
    <template>.json`)의 `extras`가 결정한다(`package()`는 `extras` 인자를 받지 않는다).
    """
    recipe = load_recipe(name, root)
    template = mockups.load_template(recipe.mockup_template)
    return {
        "template": recipe.mockup_template,
        "inputs": list(recipe.package.get("inputs") or []),
        "extras": list(recipe.package.get("extras") or []),
        "template_extras": [extra.get("kind") for extra in template.extras],
    }


# ------------------------------------------------------------------ 브리프 점검


def _normalized(text: str) -> str:
    return (text or "").lower().replace(" ", "")


def check_brief(name: str, brief: str, root: Optional[Path] = None) -> Dict[str, Any]:
    """브리프에 장르의 금지 패턴이 섞였는지, 필수 증거가 빠졌는지 힌트를 준다.

    LLM을 쓰지 않는 결정론 점검이다. 텍스트에 금지 패턴의 핵심 단어가 있으면
    경고하고, `필수` 증거가 브리프에 하나도 언급되지 않았으면 목록을 남긴다.
    판정(합격/불합격)이 아니라 **작업자가 놓친 것을 보이게** 하는 것이 목적이다.
    """
    recipe = load_recipe(name, root)
    text = _normalized(brief)

    warnings: List[str] = []
    triggers = {
        "예쁘게만": "장르 레시피는 증거를 요구한다 — '예쁘게'만으로는 계약을 채울 수 없다",
        "다채롭게": "색 역할을 늘리지 마라. 레시피의 palette_roles 안에서 고른다",
        "화려하게": "장르관 통제된 강조가 이긴다 — 강조는 1곳까지",
        "모던하게": "장르 계약의 그리드·타이포 값을 먼저 적고, 형용사는 나중에",
    }
    for trigger, warning in triggers.items():
        if trigger in text:
            warnings.append(warning)

    matched_proofs = [
        proof for proof in recipe.required_proofs if _overlap(proof, text)
    ]
    missing_proofs = [
        proof for proof in recipe.required_proofs if proof not in matched_proofs
    ]

    return {
        "genre": recipe.id,
        "sections": [section["id"] for section in recipe.sections],
        "warnings": warnings,
        "matched_proofs": matched_proofs,
        "missing_proofs": missing_proofs,
        "note": "증거 누락은 실패가 아니다 — 브리프 단계에서는 아직 없을 수 있다. "
        "구현 전에 어디서 확보할지 정하고 레시피의 required_proofs를 채워라.",
    }


def _overlap(proof: str, text: str) -> bool:
    keywords = [word for word in proof.replace("·", " ").split() if len(word) >= 2]
    return any(_normalized(word) in text for word in keywords)
