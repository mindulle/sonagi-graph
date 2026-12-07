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

`graphs/config/genres/registry.json`가 색인이고, 각 파일은 같은 스키마를 따른다.

사용::

    from graphs.adapters import genres

    genres.list_recipes()                 # ['b2b-saas', 'd2c-commerce', ...]
    recipe = genres.load_recipe("b2b-saas")
    recipe.sections[0]["id"]              # 'hero'
    genres.check_brief("b2b-saas", "..." ) # 빠진 필수 증거·금지 패턴 힌트
    genres.mockup_args("b2b-saas")         # {'template': 'web_thumb_1200x900', ...}
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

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

    @property
    def mockup_template(self) -> str:
        return str(self.package.get("template", "web_thumb_1200x900"))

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
    )


def load_all(root: Optional[Path] = None) -> Dict[str, Recipe]:
    return {name: load_recipe(name, root) for name in list_recipes(root)}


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
