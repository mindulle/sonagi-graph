"""fact_verification — 검증 가능한 원자 주장 인벤토리 (GRAPH-163 / F1).

설계 정본: `docs`/이슈의 fact-check 설계안 §2·§3·§4·§11 PR A.
F1은 **LLM 없이도 도는, 비용 0의 결정론 주장 인벤토리**다. 판정(참/거짓)은
F2·F3의 일이며, 이 그래프는 다음 세 노드로 끝난다::

    START → prepare → decompose → compose_report → END

- `prepare`       : `draft` 또는 `draft_path`를 정규화하고 정적 예산을 확정한다.
- `decompose`     : FActScore·VeriScore식 원자 주장 분해. LLM 경로 + 결정론
                    필터 + 결정론 폴백(1급 경로)을 모두 갖는다.
- `compose_report`: 한국어 인벤토리 리포트를 결정론으로 만든다(타임스탬프 없음).

가드레일
--------
- `graphs/**` 직접 `subprocess` 금지. 볼트 검색은 `graphs.adapters.retrieval`이
  `graphs/core/exec.py`를 경유해 부르고, 웹 검색은 `urllib` HTTP만 쓴다.
- 리포트에 시각·실행 ID를 넣지 않는다. 같은 입력 2회에 바이트 동일한
  `report_md`(L3)가 나와야 한다.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple, TypedDict

from pydantic import BaseModel, Field

from graphs.core import env as core_env
from graphs.core.contract import VerifyResult, error, warning

# ---------------------------------------------------------------------------
# 1. 상태 스키마 (설계안 §3.2)
# ---------------------------------------------------------------------------

ClaimKind = Literal[
    "numeric", "temporal", "attribution", "definition", "causal", "other"
]
CLAIM_KINDS = ("numeric", "temporal", "attribution", "definition", "causal", "other")


class Claim(TypedDict):
    """검증 대상이거나(claims) 제외된(rejected_claims) 원자 주장 하나."""

    id: str  # "c001" — 안정 정렬 후 부여(결정론). 제외 항목은 "".
    text: str
    kind: str
    span: Optional[str]  # 원문 위치 힌트(문장 인덱스)
    source_span: str  # 원문 문장 그대로 — `source_span in draft`로 검증한다
    verifiable: bool
    reason: str


class Evidence(TypedDict):
    """`graphs.adapters.retrieval`이 돌려주는 근거 한 건."""

    claim_id: str
    kind: str  # "vault" | "web"
    title: str
    url: str
    snippet: str
    fetched_at: str


class FactCheckState(TypedDict, total=False):
    draft: str
    draft_path: Optional[str]
    title: str
    spec: Dict[str, Any]
    claims: List[Claim]
    rejected_claims: List[Claim]
    budget: Dict[str, int]
    evidence: Annotated[
        List[Evidence], lambda left, right: (left or []) + (right or [])
    ]
    report_md: str
    summary: Dict[str, Any]
    status: str


class FactCheckInput(TypedDict, total=False):
    draft: str
    draft_path: Optional[str]
    spec: Dict[str, Any]


class FactCheckOutput(TypedDict):
    draft: str
    claims: List[Claim]
    rejected_claims: List[Claim]
    report_md: str
    summary: Dict[str, Any]
    status: str


# ---------------------------------------------------------------------------
# 2. LLM 구조화 출력 스키마 (설계안 §4.2)
# ---------------------------------------------------------------------------


class AtomicClaim(BaseModel):
    text: str = Field(
        description="하나의 검증 가능한 사실 진술. 문장 부호 없이 간결하게"
    )
    kind: ClaimKind = Field(description="주장 유형")
    verifiable: bool = Field(description="외부 근거로 참/거짓을 판정할 수 있는가")
    reason: str = Field(description="검증 가능/불가 판단 1문장")
    source_span: str = Field(description="원문에서 이 주장이 나온 문장 그대로")


class ClaimList(BaseModel):
    claims: List[AtomicClaim] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 3. 상수·작은 결정론 헬퍼
# ---------------------------------------------------------------------------

MAX_DRAFT_CHARS = 40_000
MAX_DRAFT_PATH_BYTES = 200 * 1024
DEFAULT_MAX_CLAIMS = 20
MAX_MAX_CLAIMS = 40
DEFAULT_MIN_CLAIM_CHARS = 12
ALLOWED_DRAFT_SUFFIXES = frozenset({".md", ".txt", ".markdown"})
JACCARD_THRESHOLD = 0.85

_FRONTMATTER = re.compile(r"\A---\r?\n.*?\r?\n---[ \t]*\r?\n", re.DOTALL)
_FENCED_CODE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)|!\[[^\]]*\]\[[^\]]*\]")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?。？！])\s+")
_STRUCTURAL_LINE = re.compile(r"^\s*(#{1,6}\s|[-*+]\s|\d+[.)]\s|\||>|={3,}|-{3,})")
_NOISE_LINE = re.compile(r"^\s*(#{1,6}\s|\||={3,}|-{3,}|>|\*\*\*|___)\s*$")
_HEADING_LINE = re.compile(r"^\s*#{1,6}\s")
_INLINE_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_EMPHASIS = re.compile(r"[*_`~]{1,3}")
_LIST_MARKER = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_WHITESPACE = re.compile(r"\s+")
_TOKEN = re.compile(r"[0-9A-Za-z가-힣]+")

_NUMBER = re.compile(r"\d")
_UNIT = re.compile(
    r"\d[\d,.]*\s*(?:%|퍼센트|원|명|개|배|억|만|천|시간|분|초|ms|px|km|kg|년|월|일|위|곳|건|권|장|회)"
)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_MONTH_DAY = re.compile(r"\d{1,2}\s*(?:월|일)")
_QUOTE = re.compile(r"[“”\"'『』《》]")
_ATTRIBUTION = re.compile(
    r"(따르면|according to|reported|said|밝혔다|발표했다|조사됐다|인용)", re.IGNORECASE
)
_DECLARATIVE = re.compile(
    r"(이다|였다|이었다|한다|된다|있다|없다|최초|유일|1위|금지|의무|"
    r"\bis\b|\bare\b|\bwas\b|\bwere\b)",
    re.IGNORECASE,
)
_DECLARATIVE_ENDING = re.compile(r"(다|요|음|함|네|까)\.$")
_OPINION = re.compile(
    r"(것\s*같다|것같다|[가-힣]야\s*한다|할\s*수\s*있다|수\s*있다|매우|아름답다|"
    r"좋다|싫다|생각한다|느낀다|것이다|바란다|기대한다)",
    re.IGNORECASE,
)
_CAUSAL = re.compile(
    r"(때문|인해|결과로|\bbecause\b|\bdue to\b|\bcauses\b|\bleads to\b)", re.IGNORECASE
)
_DEFINITION = re.compile(
    r"(은\s.+\s*이다|는\s.+\s*이다|\bis a\b|\bare\b|\brefers to\b)", re.IGNORECASE
)


def _as_int(value: Any, default: int, *, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _append_reason(base: str, extra: str) -> str:
    base = (base or "").strip()
    if not base:
        return extra
    if extra in base:
        return base
    return f"{base} / {extra}"


def _clean_inline(text: str) -> str:
    """문장 하나에서 마크다운 인라인 표기를 걷어낸다(원문 span은 건드리지 않는다)."""
    cleaned = _IMAGE.sub("", text or "")
    cleaned = _INLINE_LINK.sub(r"\1", cleaned)
    cleaned = _EMPHASIS.sub("", cleaned)
    cleaned = _LIST_MARKER.sub("", cleaned)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip()
    return cleaned.strip(" .!?。？！")


def _normalize_text(text: str) -> str:
    return _WHITESPACE.sub(" ", (text or "").lower()).strip(" .!?。？！")


def _token_set(text: str) -> set[str]:
    """Jaccard 비교용 토큰. 숫자가 든 토큰은 제외한다(수치 변형 오탐 방지)."""
    tokens = {token for token in _TOKEN.findall((text or "").lower())}
    return {token for token in tokens if not any(char.isdigit() for char in token)}


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _has_proper_noun(sentence: str) -> bool:
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9\-]{1,}", sentence or "")
    for index, token in enumerate(tokens):
        if len(token) >= 2 and token.isupper():
            return True
        if index > 0 and token[:1].isupper():
            return True
    return False


def _classify_sentence(sentence: str) -> Tuple[bool, str, str]:
    """(verifiable, kind, reason) — 결정론 휴리스틱(설계안 §4.4)."""
    has_number = bool(_NUMBER.search(sentence))
    has_unit = bool(_UNIT.search(sentence))
    has_year = bool(_YEAR.search(sentence))
    has_date = bool(_MONTH_DAY.search(sentence))
    has_quote = bool(_QUOTE.search(sentence))
    has_attribution = bool(_ATTRIBUTION.search(sentence))
    has_proper = _has_proper_noun(sentence)
    has_declarative = bool(_DECLARATIVE.search(sentence)) or bool(
        _DECLARATIVE_ENDING.search(sentence.strip())
    )
    has_opinion = bool(_OPINION.search(sentence))

    if has_attribution or has_quote:
        kind = "attribution"
    elif has_unit:
        kind = "numeric"
    elif has_year or has_date:
        kind = "temporal"
    elif has_number:
        kind = "numeric"
    elif _CAUSAL.search(sentence):
        kind = "causal"
    elif _DEFINITION.search(sentence):
        kind = "definition"
    else:
        kind = "other"

    if has_number or has_unit or has_year or has_date:
        return True, kind, "수치·단위·연도가 있어 외부 근거로 확인할 수 있다"
    if has_attribution or has_quote or has_proper:
        return True, kind, "고유명사·인용·출처 표지가 있어 확인 가능한 주장이다"
    if has_opinion:
        return False, kind, "양태·평가 표현이라 참/거짓 검증 대상이 아니다"
    if has_declarative:
        return True, kind, "단정적 서술이라 사실 확인 대상이다"
    return False, kind, "검증 가능한 신호가 없다"


def split_sentences(text: str) -> List[str]:
    """한국어·영어 문장 분리. 문단 경계와 문장 부호를 모두 존중한다."""
    sentences: List[str] = []
    for block in re.split(r"\n{2,}", text or ""):
        for line in block.splitlines():
            stripped = line.strip()
            if not stripped or _NOISE_LINE.match(stripped):
                continue
            if _HEADING_LINE.match(stripped):
                continue
            for chunk in _SENTENCE_BOUNDARY.split(stripped):
                candidate = chunk.strip()
                if candidate:
                    sentences.append(candidate)
    return sentences


def deterministic_claims(draft: str) -> List[Dict[str, Any]]:
    """LLM 없이 원자 주장 후보를 만든다. LLM 경로와 같은 dict 모양이다."""
    raw: List[Dict[str, Any]] = []
    for sentence in split_sentences(draft):
        if _NOISE_LINE.match(sentence.strip()):
            continue
        text = _clean_inline(sentence)
        if not text:
            continue
        verifiable, kind, reason = _classify_sentence(sentence)
        raw.append(
            {
                "text": text,
                "kind": kind,
                "verifiable": verifiable,
                "reason": reason,
                "source_span": sentence.strip(),
            }
        )
    return raw


# ---------------------------------------------------------------------------
# 4. 결정론 필터 (LLM 뒤에도 반드시 돈다 — 설계안 §4.3)
# ---------------------------------------------------------------------------


def filter_claims(
    raw_claims: List[Dict[str, Any]],
    *,
    draft: str,
    max_claims: int = DEFAULT_MAX_CLAIMS,
    min_claim_chars: int = DEFAULT_MIN_CLAIM_CHARS,
) -> Tuple[List[Claim], List[Claim], Dict[str, int]]:
    """LLM/결정론 후보를 검증 가능한 주장과 제외 문장으로 가른다.

    순서: `source_span` 실재 검증 → 비검증 분리 → 길이 → 중복(정확·Jaccard)
    → 상한(수치 우선, 원문 순서) → ID 부여.
    """
    max_claims = _as_int(max_claims, DEFAULT_MAX_CLAIMS, low=1, high=MAX_MAX_CLAIMS)
    min_claim_chars = max(1, int(min_claim_chars or DEFAULT_MIN_CLAIM_CHARS))

    prepared: List[Dict[str, Any]] = []
    for order, raw in enumerate(raw_claims or []):
        if not isinstance(raw, dict):
            continue
        text = _clean_inline(str(raw.get("text") or ""))
        span = str(raw.get("source_span") or "").strip()
        kind = str(raw.get("kind") or "other")
        if kind not in CLAIM_KINDS:
            kind = "other"
        verifiable = bool(raw.get("verifiable", True))
        reason = str(raw.get("reason") or "").strip()
        position = draft.find(span) if span and draft else -1

        if not span:
            verifiable = False
            reason = _append_reason(reason, "근거 문장(source_span)이 없다")
        elif position < 0:
            verifiable = False
            reason = _append_reason(
                reason, "원문에 없는 근거 문장 — 환각 분해 의심으로 제외"
            )

        prepared.append(
            {
                "text": text,
                "kind": kind,
                "verifiable": verifiable,
                "reason": reason,
                "source_span": span,
                "_order": order,
                "_pos": position,
            }
        )

    rejected = [item for item in prepared if not item["verifiable"]]
    verifiable_items = [item for item in prepared if item["verifiable"]]

    long_enough = [
        item for item in verifiable_items if len(item["text"]) >= min_claim_chars
    ]
    dropped_short = len(verifiable_items) - len(long_enough)

    # (1) 정규화 텍스트 해시 중복 — 첫 항목만 유지
    seen: set[str] = set()
    exact_unique: List[Dict[str, Any]] = []
    for item in long_enough:
        key = hashlib.sha256(_normalize_text(item["text"]).encode("utf-8")).hexdigest()
        if key in seen or not _normalize_text(item["text"]):
            continue
        seen.add(key)
        exact_unique.append(item)
    duplicates_exact = len(long_enough) - len(exact_unique)

    # (2) 토큰 Jaccard 근접 중복 — 원문 순서 기준 첫 항목 유지
    near_unique: List[Dict[str, Any]] = []
    for item in exact_unique:
        tokens = _token_set(item["text"])
        if any(
            _jaccard(tokens, _token_set(other["text"])) >= JACCARD_THRESHOLD
            for other in near_unique
        ):
            continue
        near_unique.append(item)
    duplicates_near = len(exact_unique) - len(near_unique)

    near_unique.sort(key=lambda item: (item["_pos"], item["_order"]))

    # (3) 상한 — 수치 주장을 먼저 채우되 최종 출력은 원문 순서
    numeric = [item for item in near_unique if item["kind"] == "numeric"]
    others = [item for item in near_unique if item["kind"] != "numeric"]
    chosen = numeric[:max_claims]
    remaining = max_claims - len(chosen)
    if remaining > 0:
        chosen.extend(others[:remaining])
    truncated = len(near_unique) - len(chosen)
    chosen.sort(key=lambda item: (item["_pos"], item["_order"]))

    claims: List[Claim] = []
    for index, item in enumerate(chosen, start=1):
        claims.append(
            {
                "id": f"c{index:03d}",
                "text": item["text"],
                "kind": item["kind"],
                "span": item["source_span"][:240],
                "source_span": item["source_span"],
                "verifiable": True,
                "reason": item["reason"],
            }
        )

    rejected.sort(
        key=lambda item: (
            item["_pos"] if item["_pos"] >= 0 else 10**9,
            item["_order"],
        )
    )
    rejected_claims: List[Claim] = [
        {
            "id": "",
            "text": item["text"],
            "kind": item["kind"],
            "span": item["source_span"][:240],
            "source_span": item["source_span"],
            "verifiable": False,
            "reason": item["reason"],
        }
        for item in rejected
        if item["text"]
    ]

    stats = {
        "duplicates_exact": duplicates_exact,
        "duplicates_near": duplicates_near,
        "dropped_short": dropped_short,
        "truncated": truncated,
    }
    return claims, rejected_claims, stats


# ---------------------------------------------------------------------------
# 5. prepare — 입력 해석·정규화·예산 (설계안 §3.4, §3.6, §4.1)
# ---------------------------------------------------------------------------


class DraftPathError(ValueError):
    """`draft_path` 보안 가드 위반(확장자·크기·심볼릭 링크·허용 루트)."""


def allowed_roots(spec: Optional[Dict[str, Any]] = None) -> List[Path]:
    """`draft_path`가 들어올 수 있는 루트. 환경변수 + spec.allowed_roots."""
    spec = spec or {}
    raw_roots: List[Any] = [
        os.environ.get("SONAGI_WIKI_DIR"),
        os.environ.get("SONAGI_OUT_ROOT"),
        str(core_env.PATHS.wiki_dir),
        str(core_env.PATHS.out_root),
    ]
    raw_roots.extend(spec.get("allowed_roots") or [])
    roots: List[Path] = []
    for raw in raw_roots:
        if not raw:
            continue
        try:
            root = Path(str(raw)).expanduser().resolve()
        except OSError:
            continue
        if root not in roots:
            roots.append(root)
    return roots


def _safe_draft_path(raw_path: str, spec: Dict[str, Any]) -> Path:
    candidate = Path(raw_path).expanduser()
    if not candidate.exists():
        raise DraftPathError(f"draft_path가 존재하지 않는다: {raw_path}")
    if candidate.is_symlink():
        raise DraftPathError(f"draft_path에 심볼릭 링크를 쓸 수 없다: {raw_path}")
    if not candidate.is_file():
        raise DraftPathError(f"draft_path가 파일이 아니다: {raw_path}")
    if candidate.suffix.lower() not in ALLOWED_DRAFT_SUFFIXES:
        raise DraftPathError(
            "draft_path 확장자는 .md/.txt/.markdown만 허용한다: "
            f"{candidate.suffix or '(없음)'}"
        )
    size = candidate.stat().st_size
    if size > MAX_DRAFT_PATH_BYTES:
        raise DraftPathError(f"draft_path가 200KB를 넘는다({size} bytes): {raw_path}")

    resolved = candidate.resolve()
    roots = allowed_roots(spec)
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise DraftPathError(
            "draft_path가 허용 루트 밖이다. SONAGI_WIKI_DIR·SONAGI_OUT_ROOT "
            "또는 spec.allowed_roots 하위만 읽는다: "
            f"{resolved}"
        )
    return resolved


def _join_wrapped_lines(text: str) -> str:
    """마크다운 줄바꿈을 문단 안에서 공백으로 합친다(구조 줄은 보존)."""
    paragraphs: List[str] = []
    for block in re.split(r"\n{2,}", text):
        merged: List[str] = []
        for line in block.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if not merged or _STRUCTURAL_LINE.match(stripped):
                merged.append(stripped)
            else:
                merged[-1] = f"{merged[-1]} {stripped}"
        if merged:
            paragraphs.append("\n".join(merged))
    return "\n\n".join(paragraphs)


def normalize_markdown(
    text: str, *, max_chars: int = MAX_DRAFT_CHARS
) -> Tuple[str, int]:
    """프론트매터·코드펜스·이미지 태그를 제거하고 문단을 보존한다.

    반환은 `(정규화 텍스트, 잘린 문자 수)`. `max_chars`를 넘으면 앞부분만
    남기고 잘린 문자 수를 알려 준다.
    """
    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _FRONTMATTER.sub("", cleaned)
    cleaned = _FENCED_CODE.sub("", cleaned)
    cleaned = _HTML_COMMENT.sub("", cleaned)
    cleaned = _IMAGE.sub("", cleaned)
    cleaned = _join_wrapped_lines(cleaned)
    cleaned = cleaned.strip()

    truncated = 0
    if len(cleaned) > max_chars:
        truncated = len(cleaned) - max_chars
        cleaned = cleaned[:max_chars].rstrip()
    return cleaned, truncated


def prepare_node(state: FactCheckState) -> Dict[str, Any]:
    """입력을 정규화하고 정적 예산을 확정한다. 네트워크·LLM 호출 0."""
    spec = state.get("spec") or {}
    if not isinstance(spec, dict):
        raise ValueError("spec은 dict여야 한다")

    draft = (state.get("draft") or "").strip()
    draft_path = (state.get("draft_path") or "").strip()
    if draft and draft_path:
        raise ValueError("draft와 draft_path는 동시에 쓸 수 없다(하나만)")
    if not draft and not draft_path:
        raise ValueError("draft 또는 draft_path 중 하나가 필요하다")

    title = str(spec.get("title") or "").strip()
    if draft_path:
        resolved = _safe_draft_path(draft_path, spec)
        draft = resolved.read_text(encoding="utf-8", errors="replace")
        title = title or resolved.stem
    title = title or "draft"

    normalized, truncated_chars = normalize_markdown(draft)
    max_claims = _as_int(
        spec.get("max_claims", DEFAULT_MAX_CLAIMS),
        DEFAULT_MAX_CLAIMS,
        low=1,
        high=MAX_MAX_CLAIMS,
    )
    min_claim_chars = _as_int(
        spec.get("min_claim_chars", DEFAULT_MIN_CLAIM_CHARS),
        DEFAULT_MIN_CLAIM_CHARS,
        low=1,
        high=500,
    )
    budget = {"max_claims": max_claims, "min_claim_chars": min_claim_chars}

    summary = dict(state.get("summary") or {})
    summary.update(
        {
            "source_chars": len(normalized),
            "truncated_chars": truncated_chars,
            "max_claims": max_claims,
            "web_calls": 0,
            "llm_calls": 0,
        }
    )
    return {
        "draft": normalized,
        "title": title,
        "budget": budget,
        "summary": summary,
        "status": "prepared",
    }


# ---------------------------------------------------------------------------
# 6. decompose — F1 (FActScore · VeriScore)
# ---------------------------------------------------------------------------

DECOMPOSE_PROMPT = (
    "당신은 팩트체크용 원자 주장 분해기다. 본문을 검증 가능한 단위로 쪼갠다.\n"
    "RULES:\n"
    "1. 의견·감상·수사·명령·전망은 verifiable=false.\n"
    "2. 주어가 생략된 문장은 원문 맥락에서 주어를 복원하되, 원문에 없는 사실을 추가하지 말 것.\n"
    "3. 수치는 단위·기간·모집단을 함께 남긴다.\n"
    "4. 같은 사실의 반복은 하나로 합친다.\n"
    "5. source_span에는 이 주장이 나온 원문 문장을 **그대로** 복사한다(요약·의역 금지).\n"
    "6. kind는 numeric/temporal/attribution/definition/causal/other 중 하나다."
)


def _llm_raw_claims(draft: str) -> Tuple[List[Dict[str, Any]], bool]:
    """LLM 분해 1회. 실패하면 `(빈 목록, False)` — 호출자가 결정론으로 폴백한다."""
    from langchain_core.prompts import ChatPromptTemplate

    from graphs.llm import chat_model

    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", DECOMPOSE_PROMPT),
            ("user", "본문:\n{draft}"),
        ]
    )
    llm = chat_model(
        "FACTCHECK_EXTRACT_LLM_MODEL",
        temperature=0,
        timeout=45,
        max_retries=1,
    )
    structured = prompt | llm.with_structured_output(ClaimList)
    result = structured.invoke({"draft": draft})
    if hasattr(result, "model_dump"):
        payload = result.model_dump()
    elif isinstance(result, dict):
        payload = result
    else:  # pragma: no cover - 방어적 경로
        raise TypeError(f"ClaimList가 아닌 응답: {type(result)!r}")
    rows = payload.get("claims") or []
    return [row for row in rows if isinstance(row, dict)], True


def decompose_node(state: FactCheckState) -> Dict[str, Any]:
    """원자 주장 분해. LLM 경로에서도 결정론 필터는 반드시 뒤따른다."""
    spec = state.get("spec") or {}
    draft = state.get("draft") or ""
    budget = state.get("budget") or {}
    max_claims = _as_int(
        budget.get("max_claims", spec.get("max_claims", DEFAULT_MAX_CLAIMS)),
        DEFAULT_MAX_CLAIMS,
        low=1,
        high=MAX_MAX_CLAIMS,
    )
    min_claim_chars = _as_int(
        budget.get(
            "min_claim_chars", spec.get("min_claim_chars", DEFAULT_MIN_CLAIM_CHARS)
        ),
        DEFAULT_MIN_CLAIM_CHARS,
        low=1,
        high=500,
    )

    skip_llm = bool(spec.get("skip_llm", False))
    raw_claims: List[Dict[str, Any]] = []
    fallback = skip_llm
    llm_calls = 0
    note = ""

    if not skip_llm:
        llm_calls = 1
        try:
            raw_claims, _ok = _llm_raw_claims(draft)
        except Exception as exc:  # noqa: BLE001 — 분해 실패는 결정론 폴백으로 흡수
            fallback = True
            raw_claims = []
            note = f"{type(exc).__name__}: {str(exc)[:160]}"
        if not raw_claims and not fallback:
            # 모델이 빈 목록을 줬다: 본문에 주장이 없을 수 있으므로 폴백하지 않는다.
            note = "LLM이 빈 목록을 돌려줬다"
    if fallback:
        raw_claims = deterministic_claims(draft)

    claims, rejected_claims, stats = filter_claims(
        raw_claims,
        draft=draft,
        max_claims=max_claims,
        min_claim_chars=min_claim_chars,
    )

    summary = dict(state.get("summary") or {})
    summary.update(stats)
    summary.update(
        {
            "decompose_mode": "deterministic" if fallback else "llm",
            "decompose_fallback": bool(fallback),
            "llm_calls": llm_calls,
            "web_calls": 0,
            "claims_total": len(claims),
            "claims_verifiable": len(claims),
            "rejected_count": len(rejected_claims),
        }
    )
    if note:
        summary["decompose_note"] = note
    return {
        "claims": claims,
        "rejected_claims": rejected_claims,
        "summary": summary,
        "status": "decomposed",
    }


# ---------------------------------------------------------------------------
# 7. compose_report — 결정론 한국어 리포트 (타임스탬프 없음)
# ---------------------------------------------------------------------------


def _escape_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def compose_report_node(state: FactCheckState) -> Dict[str, Any]:
    """검증 전 인벤토리 리포트를 결정론으로 만든다."""
    claims = state.get("claims") or []
    rejected = state.get("rejected_claims") or []
    summary = dict(state.get("summary") or {})
    budget = state.get("budget") or {}
    title = state.get("title") or "draft"

    truncated_chars = int(summary.get("truncated_chars") or 0)
    truncated = int(summary.get("truncated") or 0)
    dropped_short = int(summary.get("dropped_short") or 0)
    duplicates = int(summary.get("duplicates_exact") or 0) + int(
        summary.get("duplicates_near") or 0
    )
    llm_calls = int(summary.get("llm_calls") or 0)
    web_calls = int(summary.get("web_calls") or 0)
    decompose_fallback = bool(summary.get("decompose_fallback"))
    max_claims = int(budget.get("max_claims") or summary.get("max_claims") or 0)
    status = "inventory" if claims else "no_claims"

    lines: List[str] = [
        f"# 팩트체크 인벤토리 — {title}",
        "",
        "> 이 리포트는 **검증 전 인벤토리**다. 아래 주장은 아직 참/거짓 판정을 받지 않았다.",
        "",
    ]
    if truncated_chars:
        lines.extend(
            [
                f"> ⚠️ 원문이 {MAX_DRAFT_CHARS:,}자를 넘어 앞부분만 사용했다"
                f"(잘린 문자 {truncated_chars:,}자).",
                "",
            ]
        )
    if truncated:
        lines.extend(
            [
                f"> ⚠️ 상한(max_claims={max_claims}) 초과로 {truncated}건을 검증 목록에서 제외했다.",
                "",
            ]
        )

    lines.extend(["## 검증 가능한 주장", ""])
    if claims:
        lines.extend(
            [
                "| # | ID | 유형 | 주장 | 원문 근거 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for index, claim in enumerate(claims, start=1):
            lines.append(
                "| {index} | {cid} | {kind} | {text} | {span} |".format(
                    index=index,
                    cid=_escape_cell(claim.get("id", "")),
                    kind=_escape_cell(claim.get("kind", "")),
                    text=_escape_cell(claim.get("text", "")),
                    span=_escape_cell(claim.get("source_span", "")),
                )
            )
    else:
        lines.append("검증 가능한 주장이 없다.")

    lines.extend(["", f"## 제외된 비검증 문장 ({len(rejected)}건)", ""])
    if rejected:
        for claim in rejected:
            text = _escape_cell(claim.get("text", ""))
            reason = _escape_cell(claim.get("reason", ""))
            lines.append(f"- {text} — {reason}")
    else:
        lines.append("없다.")

    lines.extend(
        [
            "",
            "## 요약",
            "",
            f"- 검증 가능 주장: {len(claims)}건",
            f"- 제외(비검증): {len(rejected)}건",
            f"- 짧아서 버린 조각: {dropped_short}건",
            f"- 중복 제거: {duplicates}건",
            f"- 상한 초과로 제외: {truncated}건",
            f"- LLM 호출: {llm_calls}회",
            f"- 웹 호출: {web_calls}회",
            f"- 분해 방식: {'결정론 폴백' if decompose_fallback else 'LLM'}",
            f"- 상태: {status}",
        ]
    )

    summary.update(
        {
            "claims_total": len(claims),
            "claims_verifiable": len(claims),
            "rejected_count": len(rejected),
            "truncated_count": truncated,
            "dropped_short": dropped_short,
            "duplicates": duplicates,
            "llm_calls": llm_calls,
            "web_calls": web_calls,
            "decompose_fallback": decompose_fallback,
            "status": status,
        }
    )
    return {
        "report_md": "\n".join(lines).rstrip() + "\n",
        "summary": summary,
        "status": status,
    }


# ---------------------------------------------------------------------------
# 8. 산출물 계약 (core/contract)
# ---------------------------------------------------------------------------


class FactCheckContract:
    """`graphs.core.contract`가 읽는 fact_verification 계약."""

    name = "fact_verification"
    inputs = FactCheckInput
    outputs = FactCheckOutput

    def verify(self, state: Dict[str, Any]) -> VerifyResult:
        claims = state.get("claims") or []
        rejected = state.get("rejected_claims") or []
        budget = state.get("budget") or {}
        max_claims = _as_int(
            budget.get("max_claims", DEFAULT_MAX_CLAIMS),
            DEFAULT_MAX_CLAIMS,
            low=1,
            high=MAX_MAX_CLAIMS,
        )
        issues: List[Any] = []
        checks = ["claim_ids", "max_claims", "separation"]

        seen_ids: set[str] = set()
        for claim in claims:
            claim_id = str(claim.get("id") or "").strip()
            if not claim_id:
                issues.append(
                    error("missing_claim_id", "claims 항목에 id가 없다", "claims")
                )
            elif claim_id in seen_ids:
                issues.append(
                    error(
                        "duplicate_claim_id",
                        f"claim id가 중복됐다 — {claim_id}",
                        "claims",
                    )
                )
            seen_ids.add(claim_id)
            if not claim.get("verifiable"):
                issues.append(
                    error(
                        "claim_not_verifiable",
                        f"{claim_id}: claims에는 검증 가능 주장만 들어간다",
                        "claims",
                    )
                )

        if len(claims) > max_claims:
            issues.append(
                error(
                    "max_claims_exceeded",
                    f"claims {len(claims)}건 > max_claims {max_claims}건",
                    "claims",
                )
            )

        claim_texts = {
            _normalize_text(str(claim.get("text") or "")) for claim in claims
        }
        for claim in rejected:
            if claim.get("verifiable"):
                issues.append(
                    error(
                        "rejected_verifiable",
                        "rejected_claims에 검증 가능 주장이 섞였다",
                        "rejected_claims",
                    )
                )
            if _normalize_text(str(claim.get("text") or "")) in claim_texts:
                issues.append(
                    error(
                        "claim_rejected_overlap",
                        "같은 문장이 claims와 rejected_claims에 모두 있다",
                        "rejected_claims",
                    )
                )

        if not claims and state.get("status") not in (
            "no_claims",
            "decomposed",
            "prepared",
        ):
            issues.append(
                warning(
                    "empty_claims_status",
                    "검증 가능 주장이 0건인데 status가 no_claims가 아니다",
                    "status",
                )
            )

        return VerifyResult(issues=tuple(issues), checks=tuple(checks), name=self.name)


CONTRACT = FactCheckContract()


def verify(state: Dict[str, Any], *, stage: str = "output") -> VerifyResult:
    from graphs.core.contract import verify_contract

    return verify_contract(CONTRACT, state, stage=stage)


# ---------------------------------------------------------------------------
# 9. 그래프 컴파일
# ---------------------------------------------------------------------------


def build_fact_verification_graph(checkpointer: Any = None):
    """F1 뼈대: prepare → decompose → compose_report → END. HITL 없음."""
    from langgraph.graph import END, START, StateGraph

    builder = StateGraph(FactCheckState)
    builder.add_node("prepare", prepare_node)
    builder.add_node("decompose", decompose_node)
    builder.add_node("compose_report", compose_report_node)

    builder.add_edge(START, "prepare")
    builder.add_edge("prepare", "decompose")
    builder.add_edge("decompose", "compose_report")
    builder.add_edge("compose_report", END)
    return builder.compile(checkpointer=checkpointer)


graph = build_fact_verification_graph()


__all__ = [
    "CLAIM_KINDS",
    "CONTRACT",
    "Claim",
    "ClaimList",
    "DraftPathError",
    "Evidence",
    "FactCheckContract",
    "FactCheckInput",
    "FactCheckOutput",
    "FactCheckState",
    "allowed_roots",
    "build_fact_verification_graph",
    "compose_report_node",
    "decompose_node",
    "deterministic_claims",
    "filter_claims",
    "graph",
    "normalize_markdown",
    "prepare_node",
    "split_sentences",
    "verify",
]
