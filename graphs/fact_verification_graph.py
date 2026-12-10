"""fact_verification — 초안을 가린 독립 검증(CoVe) + CRAG 웹 라우팅 (GRAPH-165 / F3).

설계 정본: 이슈의 fact-check 설계안 §3·§5·§6·§7·§11 PR C.

F1의 결정론 주장 인벤토리 위에 **드래프트 블라인드 검증**을 얹고, F3에서
**CRAG 3분기 라우팅**과 **SAFE 후속 검색(깊이 2)** 을 더한다. 핵심은
"프롬프트에서 초안을 빼기"가 아니라 **노드가 초안을 볼 수 있는 경로 자체를
없애는 것**이다. `blind_payload()`는 `{"claim", "evidence", "rules"}`만 담고,
`Send("blind_verify", ...)`가 그 dict 하나만 노드 입력으로 넘긴다. 초안(draft)은
payload에 없다 — 노드는 전역 상태도 보지 못한다. 후속 검색 질의도 주장과
빈틈만으로 만들며 초안을 넣지 않는다.

흐름::

    START → prepare → decompose → plan_questions
          → (Send per claim) retrieve_vault → grade_retrieval
          → CRAG: correct → blind_verify
                  ambiguous/incorrect + allow_web → retrieve_web → blind_verify
          → followup(SAFE: NOT_ENOUGH + 예산) → reverify → compare
          → compose_report → hitl ─(interrupt_before write_report)→ write_report → END

가드레일
--------
- `graphs/**` 직접 `subprocess` 금지. 볼트 검색은 `graphs.adapters.retrieval`이
  `graphs/core/exec.py`를 경유하고, 웹 검색은 같은 어댑터의 HTTP(`urllib`)만 쓴다.
- 예산은 `prepare`에서 정적으로 확정한다. 병렬 `Send` 사이에서 공유 카운터를
  감산하면 슈퍼스텝 병합 전에는 같은 값을 보므로 폭주를 막지 못한다. 각 노드는
  자기 몫(주장)만 쓰고, 라우터는 미리 계산한 상한을 넘지 않는다.
- 판정 후처리는 결정론이다: 인용이 근거 스니펫에 그대로 없으면 신뢰도를
  `low`로 강등하고, 지어낸 URL은 실제 수집 URL과의 교집합만 남긴다.
  `SUPPORTED`/`REFUTED`인데 URL이 없으면 `NOT_ENOUGH_EVIDENCE`로 강등한다.
- 웹 검색 실패는 0건으로 위장하지 않는다(`web_status`: ok/unavailable/disabled).
- 볼트 쓰기는 `spec.write_vault=true` + HITL 승인일 때만. 기본은 `false`.
- 리포트에 시각·실행 ID를 넣지 않는다. 같은 입력 2회에 바이트 동일한
  `report_md`와 `manifest_digest()`가 나와야 한다(L3).
"""

from __future__ import annotations

import hashlib
import operator
import os
import re
from collections import Counter
from pathlib import Path
from typing import (
    Annotated,
    Any,
    Dict,
    List,
    Literal,
    Optional,
    Tuple,
    TypedDict,
)

from pydantic import BaseModel, Field

from graphs.adapters import retrieval
from graphs.core import artifacts, hitl
from graphs.core import env as core_env
from graphs.core.contract import Issue, VerifyResult, error, warning

# ---------------------------------------------------------------------------
# 1. 상태 스키마 (설계안 §3.2)
# ---------------------------------------------------------------------------

ClaimKind = Literal[
    "numeric", "temporal", "attribution", "definition", "causal", "other"
]
CLAIM_KINDS = ("numeric", "temporal", "attribution", "definition", "causal", "other")

VERDICT_LABELS = ("SUPPORTED", "REFUTED", "AMBIGUOUS", "NOT_ENOUGH_EVIDENCE")
GRADE_LABELS = ("correct", "ambiguous", "incorrect")
CONFIDENCE_LEVELS = ("low", "medium", "high")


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


class Grade(TypedDict):
    """CRAG식 볼트 근거 등급 한 건."""

    claim_id: str
    grade: str  # "correct" | "ambiguous" | "incorrect"
    reason: str
    score: float  # 0.0~1.0 — 결정론 coverage
    mode: str  # "llm" | "deterministic"


class Verdict(TypedDict):
    """초안을 보지 않은 독립 판정 한 건."""

    claim_id: str
    label: str  # SUPPORTED | REFUTED | AMBIGUOUS | NOT_ENOUGH_EVIDENCE
    confidence: str  # low | medium | high
    quote: str
    source_urls: List[str]
    rationale: str
    mode: str  # "llm" | "deterministic"
    depth: int  # 1 = 최초 판정, 2 = SAFE 후속 재판정


class FactCheckState(TypedDict, total=False):
    draft: str
    draft_path: Optional[str]
    title: str
    spec: Dict[str, Any]
    claims: List[Claim]
    rejected_claims: List[Claim]
    budget: Dict[str, int]
    questions: Dict[str, List[str]]
    evidence: Annotated[List[Evidence], operator.add]
    grades: List[Grade]
    verdicts: Annotated[List[Verdict], operator.add]
    rows: List[Dict[str, Any]]
    report_md: str
    summary: Dict[str, Any]
    digest: Optional[str]
    approval_status: str
    gate: str
    options: List[Dict[str, Any]]
    selection: List[str]
    message: str
    saved_path: Optional[str]
    run_dir: Optional[str]
    manifest_digest: Optional[str]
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
# 2. LLM 구조화 출력 스키마 (설계안 §4.2 · §5.3 · §6.2)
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


class QueryPlan(BaseModel):
    queries: List[str] = Field(
        default_factory=list, description="주장 하나를 확인할 검색 질의 1~2개"
    )


class VaultGrade(BaseModel):
    grade: Literal["correct", "ambiguous", "incorrect"] = Field(
        description="볼트 근거가 주장의 핵심 요소를 직접 다루는가"
    )
    reason: str = Field(description="등급 판단 1문장")
    coverage: float = Field(
        ge=0.0, le=1.0, description="주장 핵심 요소 대비 근거 충족도"
    )


class BlindVerdict(BaseModel):
    label: Literal["SUPPORTED", "REFUTED", "AMBIGUOUS", "NOT_ENOUGH_EVIDENCE"] = Field(
        description="근거만 보고 내린 판정"
    )
    confidence: Literal["low", "medium", "high"] = Field(description="신뢰도")
    quote: str = Field(
        default="", description="근거 스니펫에서 그대로 복사한 문장. 없으면 빈 문자열"
    )
    source_urls: List[str] = Field(
        default_factory=list, description="판정에 쓴 근거 URL(제공된 것만)"
    )
    rationale: str = Field(default="", description="판정 이유 1~2문장")


# ---------------------------------------------------------------------------
# 3. 상수·작은 결정론 헬퍼
# ---------------------------------------------------------------------------

MAX_DRAFT_CHARS = 40_000
MAX_DRAFT_PATH_BYTES = 200 * 1024
DEFAULT_MAX_CLAIMS = 20
MAX_MAX_CLAIMS = 40
DEFAULT_MIN_CLAIM_CHARS = 12
DEFAULT_VAULT_LIMIT = 5
DEFAULT_MAX_EVIDENCE = 6
DEFAULT_MAX_QUERIES = 2
DEFAULT_WEB_LIMIT = 3
DEFAULT_MAX_WEB_PER_CLAIM = 2
DEFAULT_MAX_DEPTH = 2
DEFAULT_WEB_TIMEOUT = 6
#: 한 주장에서 같은 도메인이 차지할 수 있는 웹 결과 상한.
MAX_WEB_PER_DOMAIN = 2
#: 후속(SAFE) 검색 질의 상한(문자).
WEB_QUERY_CHARS = 160
#: SAFE 후속 검색을 켜는 판정. 근거 부족일 때만 다시 판다.
FOLLOWUP_LABEL = "NOT_ENOUGH_EVIDENCE"
DEFAULT_SUPPORT_THRESHOLD = 0.6
DEFAULT_REFUTE_THRESHOLD = 0.6
DEFAULT_CORRECT_THRESHOLD = 0.6
DEFAULT_AMBIGUOUS_THRESHOLD = 0.25
NUMERIC_BOOST = 0.4
ALLOWED_DRAFT_SUFFIXES = frozenset({".md", ".txt", ".markdown"})
JACCARD_THRESHOLD = 0.85

#: blind_verify 프롬프트에 들어가는 규칙. 초안과 무관한 상수다.
VERDICT_RULES: Tuple[str, ...] = (
    "근거에 없는 배경지식으로 판정하지 말 것. 상식은 근거가 아니다.",
    "quote는 근거 스니펫에서 문자 그대로 복사한다. 요약·의역 금지.",
    "수치 주장은 값·단위·기간이 모두 일치해야 SUPPORTED.",
    "근거가 주제만 같고 내용이 다르면 AMBIGUOUS, 근거가 없으면 NOT_ENOUGH_EVIDENCE.",
    "REFUTED는 근거가 주장과 명시적으로 충돌할 때만.",
    "source_urls에는 제공된 근거 URL만 넣는다. 새 URL을 만들지 말 것.",
)

#: 결정론 판정에서 '반박'으로 보는 부정 표지.
NEGATION_MARKERS = (
    "아니다",
    "아니라",
    "없다",
    "없음",
    "폐지",
    "단축",
    "철회",
    "not ",
    "no longer",
    "false",
    "never",
    "deprecated",
)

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
_WORD = re.compile(r"[0-9A-Za-z가-힣]+")
_NUMERIC = re.compile(r"\d[\d,.]*")
_LATIN = re.compile(r"[a-z]")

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

#: coverage 계산에서 버리는 문법 토큰. 내용어(명사·숫자·고유명사)는 남긴다.
_STOPWORDS = frozenset(
    {
        "은",
        "는",
        "이",
        "가",
        "을",
        "를",
        "의",
        "에",
        "에서",
        "로",
        "으로",
        "와",
        "과",
        "도",
        "만",
        "이다",
        "였다",
        "한다",
        "된다",
        "있다",
        "없다",
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "are",
        "was",
        "were",
        "is",
    }
)


def _as_int(value: Any, default: int, *, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _as_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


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
# 5. coverage·등급·판정 결정론 헬퍼 (설계안 §5.4 · §6.2)
# ---------------------------------------------------------------------------


def claim_tokens(text: str) -> List[str]:
    """coverage 비교용 내용어. 문법 토큰은 버리고 첫 등장 순서를 지킨다."""
    tokens: List[str] = []
    for raw in _WORD.findall((text or "").lower()):
        token = raw.strip()
        if len(token) < 2 or token in _STOPWORDS:
            continue
        if token not in tokens:
            tokens.append(token)
    return tokens


def token_coverage(claim_text: str, snippets: List[str]) -> float:
    """주장 내용어가 근거 스니펫에 얼마나 등장하는가(0.0~1.0).

    수치 주장에서 숫자 문자열이 근거에 그대로 있으면 `NUMERIC_BOOST`를 더한다
    (연도·값이 맞는 근거를 문자열 겹침만으로 놓치지 않게).
    """
    tokens = claim_tokens(claim_text)
    haystack = " ".join(snippets or []).lower()
    if not tokens:
        return 0.0
    present = sum(1 for token in tokens if token in haystack)
    coverage = present / len(tokens)
    numbers = {match for match in _NUMERIC.findall(claim_text or "")}
    if numbers and any(number in haystack for number in numbers):
        coverage = min(1.0, coverage + NUMERIC_BOOST)
    return round(coverage, 4)


def _thresholds_from(spec: Optional[Dict[str, Any]]) -> Dict[str, float]:
    spec = spec or {}
    labels = spec.get("label_thresholds") if isinstance(spec, dict) else None
    labels = labels if isinstance(labels, dict) else {}
    grades = spec.get("grade_thresholds") if isinstance(spec, dict) else None
    grades = grades if isinstance(grades, dict) else {}
    return {
        "support": _as_float(
            labels.get("support", DEFAULT_SUPPORT_THRESHOLD), DEFAULT_SUPPORT_THRESHOLD
        ),
        "refute": _as_float(
            labels.get("refute", DEFAULT_REFUTE_THRESHOLD), DEFAULT_REFUTE_THRESHOLD
        ),
        "correct": _as_float(
            grades.get("correct", DEFAULT_CORRECT_THRESHOLD), DEFAULT_CORRECT_THRESHOLD
        ),
        "ambiguous": _as_float(
            grades.get("ambiguous", DEFAULT_AMBIGUOUS_THRESHOLD),
            DEFAULT_AMBIGUOUS_THRESHOLD,
        ),
    }


def _snippets(evidence: List[Evidence]) -> List[str]:
    return [
        str(item.get("snippet") or "")
        for item in evidence or []
        if str(item.get("snippet") or "").strip()
    ]


def _evidence_urls(evidence: List[Evidence]) -> List[str]:
    urls: List[str] = []
    for item in evidence or []:
        url = str(item.get("url") or "").strip()
        if url and url not in urls:
            urls.append(url)
    return urls


def grade_claim(
    claim: Claim,
    evidence: List[Evidence],
    *,
    thresholds: Optional[Dict[str, float]] = None,
) -> Grade:
    """볼트 근거 등급을 결정론으로 매긴다(LLM 폴백·임계값 검사 공용)."""
    limits = thresholds or _thresholds_from({})
    snippets = _snippets(evidence)
    claim_id = str(claim.get("id") or "")
    if not snippets:
        return {
            "claim_id": claim_id,
            "grade": "incorrect",
            "reason": "볼트에서 근거를 찾지 못했다",
            "score": 0.0,
            "mode": "deterministic",
        }
    score = token_coverage(str(claim.get("text") or ""), snippets)
    if score >= limits["correct"]:
        grade = "correct"
        reason = f"볼트 근거가 주장 핵심 요소를 직접 다룬다(coverage={score:.2f})"
    elif score >= limits["ambiguous"]:
        grade = "ambiguous"
        reason = f"주제는 겹치지만 핵심 요소가 일부 빠졌다(coverage={score:.2f})"
    else:
        grade = "incorrect"
        reason = f"볼트 근거가 주장과 무관하다(coverage={score:.2f})"
    return {
        "claim_id": claim_id,
        "grade": grade,
        "reason": reason,
        "score": score,
        "mode": "deterministic",
    }


def best_quote(claim_text: str, evidence: List[Evidence]) -> str:
    """근거 스니펫에서 주장과 가장 많이 겹치는 문장을 **그대로** 고른다."""
    best = ""
    best_score = -1.0
    for snippet in _snippets(evidence):
        for sentence in _SENTENCE_BOUNDARY.split(snippet):
            candidate = sentence.strip()
            if not candidate:
                continue
            score = token_coverage(claim_text, [candidate])
            if score > best_score:
                best_score = score
                best = candidate
    return best if best_score > 0 else ""


def deterministic_verdict(
    claim: Claim,
    evidence: List[Evidence],
    *,
    thresholds: Optional[Dict[str, float]] = None,
) -> Verdict:
    """`skip_llm=true`·LLM 실패·근거 0건의 1급 결정론 판정 경로."""
    limits = thresholds or _thresholds_from({})
    claim_id = str(claim.get("id") or "")
    claim_text = str(claim.get("text") or "")
    if not evidence:
        return {
            "claim_id": claim_id,
            "label": "NOT_ENOUGH_EVIDENCE",
            "confidence": "low",
            "quote": "",
            "source_urls": [],
            "rationale": "수집된 근거가 없다",
            "mode": "deterministic",
        }

    snippets = _snippets(evidence)
    urls = _evidence_urls(evidence)
    coverage = token_coverage(claim_text, snippets)
    quote = best_quote(claim_text, evidence)
    # 부정 표지는 근거 전체가 아니라 **주장과 가장 많이 겹치는 문장**에서만 본다.
    # (무관한 문장의 "아니다"가 반박으로 오인되는 것을 막는다.)
    has_negation = any(marker in quote.lower() for marker in NEGATION_MARKERS)

    if coverage >= limits["refute"] and has_negation:
        label = "REFUTED"
        rationale = (
            f"근거가 주장과 충돌하는 부정 표지를 담고 있다(coverage={coverage:.2f})"
        )
    elif coverage >= limits["support"]:
        label = "SUPPORTED"
        rationale = f"근거가 주장 핵심 요소를 지지한다(coverage={coverage:.2f})"
    else:
        label = "AMBIGUOUS"
        rationale = f"근거가 주제만 겹친다(coverage={coverage:.2f})"

    if coverage >= 0.8:
        confidence = "high"
    elif coverage >= 0.6:
        confidence = "medium"
    else:
        confidence = "low"

    if label not in ("SUPPORTED", "REFUTED"):
        quote = ""
    return {
        "claim_id": claim_id,
        "label": label,
        "confidence": confidence,
        "quote": quote,
        "source_urls": urls,
        "rationale": rationale,
        "mode": "deterministic",
    }


def apply_verdict_guardrails(
    verdict: Dict[str, Any], evidence: List[Evidence]
) -> Verdict:
    """LLM 판정의 환각 인용·지어낸 URL·근거 없는 단정을 결정론으로 걷어낸다."""
    snippets = _snippets(evidence)
    real_urls = _evidence_urls(evidence)
    real_canonical = {retrieval.canonical_url(url) for url in real_urls}

    label = str(verdict.get("label") or "NOT_ENOUGH_EVIDENCE").strip().upper()
    if label not in VERDICT_LABELS:
        label = "NOT_ENOUGH_EVIDENCE"
    confidence = str(verdict.get("confidence") or "low").strip().lower()
    if confidence not in CONFIDENCE_LEVELS:
        confidence = "low"
    quote = str(verdict.get("quote") or "").strip()
    rationale = str(verdict.get("rationale") or "").strip()

    # (1) 지어낸 URL 제거 — 실제 수집 URL과의 교집합만 남긴다.
    kept: List[str] = []
    for raw_url in verdict.get("source_urls") or []:
        url = str(raw_url or "").strip()
        if not url:
            continue
        canonical = retrieval.canonical_url(url)
        if canonical in real_canonical and canonical not in {
            retrieval.canonical_url(item) for item in kept
        }:
            kept.append(url)

    # (2) 인용이 근거 스니펫에 문자 그대로 없으면 신뢰도를 낮춘다.
    if quote and not any(quote in snippet for snippet in snippets):
        confidence = "low"
        rationale = _append_reason(rationale, "인용 검증 실패")

    # (3) SUPPORTED/REFUTED는 근거 URL이 최소 1개 있어야 한다.
    if label in ("SUPPORTED", "REFUTED") and not kept:
        label = "NOT_ENOUGH_EVIDENCE"
        rationale = _append_reason(
            rationale, "근거 URL이 없어 NOT_ENOUGH_EVIDENCE로 강등"
        )

    # (4) 근거가 아예 없으면 단정할 수 없다.
    if not evidence:
        label = "NOT_ENOUGH_EVIDENCE"
        confidence = "low"
        kept = []

    return {
        "claim_id": str(verdict.get("claim_id") or ""),
        "label": label,
        "confidence": confidence,
        "quote": quote,
        "source_urls": kept,
        "rationale": rationale,
        "mode": "llm",
    }


def verdict_rules(spec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """`blind_verify`가 볼 수 있는 규칙 묶음. 초안·다른 주장은 들어가지 않는다.

    `model_roles`는 실행별 모델 오버라이드(설정)일 뿐 초안이 아니다. payload
    키 집합을 늘리지 않으려고 `rules` 안에 싣는다.
    """
    limits = _thresholds_from(spec)
    spec = spec or {}
    roles = spec.get("model_roles")
    roles = dict(roles) if isinstance(roles, dict) else {}
    return {
        "text": list(VERDICT_RULES),
        "support_threshold": limits["support"],
        "refute_threshold": limits["refute"],
        "correct_threshold": limits["correct"],
        "ambiguous_threshold": limits["ambiguous"],
        "skip_llm": bool(spec.get("skip_llm", False)),
        "model_roles": roles,
        "pass": 1,
    }


def blind_payload(
    claim: Claim,
    evidence: List[Evidence],
    spec: Optional[Dict[str, Any]] = None,
    *,
    pass_index: int = 1,
) -> Dict[str, Any]:
    """`blind_verify` 노드가 볼 수 있는 **전부**.

    반환 키는 정확히 `{"claim", "evidence", "rules"}`다. `draft` 키를 넣지
    않으므로 `Send`로 이 dict만 받는 노드는 초안을 물리적으로 볼 수 없다.
    임계값(`label_thresholds`)과 모델 오버라이드·패스 번호는 별도 키 대신
    `rules` 안에 실어, payload 키 집합을 이 셋으로 고정한다.

    웹 근거가 섞이면 웹을 앞에 둔다 — CRAG 라우팅이 데려온 교정 근거가
    `max_evidence` 절단에서 밀려나지 않게 하기 위해서다.
    """
    spec = spec or {}
    max_evidence = _as_int(
        spec.get("max_evidence", DEFAULT_MAX_EVIDENCE),
        DEFAULT_MAX_EVIDENCE,
        low=1,
        high=20,
    )
    rules = verdict_rules(spec)
    rules["pass"] = max(1, int(pass_index))
    items = [dict(item) for item in (evidence or [])]
    web = [item for item in items if str(item.get("kind") or "") == "web"]
    other = [item for item in items if str(item.get("kind") or "") != "web"]
    ordered = (web + other)[:max_evidence]
    return {
        "claim": dict(claim),
        "evidence": ordered,
        "rules": rules,
    }


# ---------------------------------------------------------------------------
# 6. prepare — 입력 해석·정규화·예산 (설계안 §3.4, §3.6, §4.1)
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


def resolve_spec(spec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """`spec` 기본값을 확정한다. 노드는 이 resolved dict만 읽는다."""
    spec = dict(spec or {})
    resolved: Dict[str, Any] = dict(spec)
    resolved["skip_llm"] = bool(spec.get("skip_llm", False))
    resolved["allow_web"] = bool(spec.get("allow_web", True))
    resolved["write_vault"] = bool(spec.get("write_vault", False))
    vault_root = spec.get("vault_root")
    resolved["vault_root"] = str(vault_root) if vault_root else None
    resolved["vault_limit"] = _as_int(
        spec.get("vault_limit", DEFAULT_VAULT_LIMIT),
        DEFAULT_VAULT_LIMIT,
        low=1,
        high=20,
    )
    resolved["max_evidence"] = _as_int(
        spec.get("max_evidence", DEFAULT_MAX_EVIDENCE),
        DEFAULT_MAX_EVIDENCE,
        low=1,
        high=20,
    )
    resolved["max_queries_per_claim"] = _as_int(
        spec.get("max_queries_per_claim", DEFAULT_MAX_QUERIES),
        DEFAULT_MAX_QUERIES,
        low=1,
        high=4,
    )
    resolved["web_limit"] = _as_int(
        spec.get("web_limit", DEFAULT_WEB_LIMIT),
        DEFAULT_WEB_LIMIT,
        low=1,
        high=10,
    )
    resolved["max_web_per_claim"] = _as_int(
        spec.get("max_web_per_claim", DEFAULT_MAX_WEB_PER_CLAIM),
        DEFAULT_MAX_WEB_PER_CLAIM,
        low=0,
        high=4,
    )
    resolved["max_depth"] = _as_int(
        spec.get("max_depth", DEFAULT_MAX_DEPTH),
        DEFAULT_MAX_DEPTH,
        low=1,
        high=2,
    )
    resolved["web_timeout"] = _as_int(
        spec.get("web_timeout", DEFAULT_WEB_TIMEOUT),
        DEFAULT_WEB_TIMEOUT,
        low=1,
        high=30,
    )
    # SEARXNG_URL이 없으면 웹은 `unavailable`이다. core_env의 기본값
    # (http://localhost:8080)을 조용히 쓰지 않는다 — 실패를 0건으로 위장하지 않는다.
    resolved["searxng_url"] = (
        str(spec.get("searxng_url") or "").strip()
        or (os.environ.get("SEARXNG_URL") or "").strip()
    )
    roles = spec.get("model_roles")
    resolved["model_roles"] = dict(roles) if isinstance(roles, dict) else {}
    limits = _thresholds_from(spec)
    resolved["label_thresholds"] = {
        "support": limits["support"],
        "refute": limits["refute"],
    }
    resolved["grade_thresholds"] = {
        "correct": limits["correct"],
        "ambiguous": limits["ambiguous"],
    }
    return resolved


def web_status_for(spec: Dict[str, Any]) -> str:
    """정적 웹 상태. `disabled`(허용 안 함) / `unavailable`(주소 없음) / `ok`(설정됨).

    `unavailable`는 "검색해 봤는데 0건"과 다르다. 주소 자체가 없으면 호출하지
    않고, 호출 실패는 `retrieve_web`이 다시 `unavailable`로 내린다.
    """
    if not bool(spec.get("allow_web")):
        return retrieval.WEB_STATUS_DISABLED
    if not str(spec.get("searxng_url") or "").strip():
        return retrieval.WEB_STATUS_UNAVAILABLE
    return retrieval.WEB_STATUS_OK


def merge_web_status(current: str, new: str) -> str:
    """웹 상태 병합. 한 번이라도 실패하면 `unavailable`, 꺼졌으면 `disabled`."""
    if retrieval.WEB_STATUS_DISABLED in (current, new):
        return retrieval.WEB_STATUS_DISABLED
    if retrieval.WEB_STATUS_UNAVAILABLE in (current, new):
        return retrieval.WEB_STATUS_UNAVAILABLE
    return retrieval.WEB_STATUS_OK


def prepare_node(state: FactCheckState) -> Dict[str, Any]:
    """입력을 정규화하고 정적 예산을 확정한다. 네트워크·LLM 호출 0."""
    spec = state.get("spec") or {}
    if not isinstance(spec, dict):
        raise ValueError("spec은 dict여야 한다")
    resolved = resolve_spec(spec)

    draft = (state.get("draft") or "").strip()
    draft_path = (state.get("draft_path") or "").strip()
    if draft and draft_path:
        raise ValueError("draft와 draft_path는 동시에 쓸 수 없다(하나만)")
    if not draft and not draft_path:
        raise ValueError("draft 또는 draft_path 중 하나가 필요하다")

    title = str(spec.get("title") or "").strip()
    if draft_path:
        resolved_path = _safe_draft_path(draft_path, resolved)
        draft = resolved_path.read_text(encoding="utf-8", errors="replace")
        title = title or resolved_path.stem
    title = title or "draft"

    normalized, truncated_chars = normalize_markdown(draft)
    max_claims = _as_int(
        resolved.get("max_claims", DEFAULT_MAX_CLAIMS),
        DEFAULT_MAX_CLAIMS,
        low=1,
        high=MAX_MAX_CLAIMS,
    )
    min_claim_chars = _as_int(
        resolved.get("min_claim_chars", DEFAULT_MIN_CLAIM_CHARS),
        DEFAULT_MIN_CLAIM_CHARS,
        low=1,
        high=500,
    )

    # 정적 예산 — 병렬 Send에서 공유 카운터를 감산하지 않는다(경합).
    # 상한은 prepare에서 확정하고 각 노드는 자기 몫만 쓴다.
    skip_llm = bool(resolved.get("skip_llm"))
    allow_web = bool(resolved.get("allow_web"))
    max_web_per_claim = int(resolved["max_web_per_claim"])
    max_depth = int(resolved["max_depth"])
    web_limit = int(resolved["web_limit"])
    web_status = web_status_for(resolved)
    # 명세(GRAPH-165): 문서당 LLM 상한 2N+2, 웹 상한 2N, 주장별 웹 2회, 깊이 2.
    max_llm_calls = 2 * max_claims + 2
    max_web_calls = 2 * max_claims
    # 실제 집행 상한은 분해1 + 질의N + 등급N + 판정N + 후속판정N + 여유1.
    # (max_llm_calls는 웹 경로의 명세 상한, llm_total은 그래프 전체 집행 상한.)
    llm_total = 0 if skip_llm else 4 * max_claims + 2
    budget = {
        "max_claims": max_claims,
        "min_claim_chars": min_claim_chars,
        "vault_limit": int(resolved["vault_limit"]),
        "max_evidence": int(resolved["max_evidence"]),
        "max_queries_per_claim": int(resolved["max_queries_per_claim"]),
        "max_llm_calls": max_llm_calls,
        "max_web_calls": max_web_calls,
        "max_web_per_claim": max_web_per_claim,
        "max_depth": max_depth,
        "web_limit": web_limit,
        "max_web_per_domain": MAX_WEB_PER_DOMAIN,
        "llm_total": llm_total,
        "web_total": 0
        if (not allow_web or web_status == retrieval.WEB_STATUS_DISABLED)
        else max_web_calls,
        "recursion_limit": 4 * max_claims + 10,
        "vault_query_total": max_claims * int(resolved["max_queries_per_claim"]),
    }

    summary = dict(state.get("summary") or {})
    try:  # 모델 역할 배치를 리포트 헤더에 남긴다(네트워크 없음, env 해석만).
        from graphs.llm import resolve_model_roles

        model_roles_used = resolve_model_roles(overrides=resolved.get("model_roles"))
    except Exception:  # noqa: BLE001 — LLM 패키지가 없어도 예산·결정론 경로는 돈다.
        model_roles_used = {}
    summary.update(
        {
            "source_chars": len(normalized),
            "truncated_chars": truncated_chars,
            "max_claims": max_claims,
            "web_calls": 0,
            "llm_calls": 0,
            "vault_queries": 0,
            "skip_llm": skip_llm,
            "allow_web": allow_web,
            "write_vault": bool(resolved.get("write_vault")),
            "web_status": web_status,
            "web_calls_by_claim": {},
            "followup_claims": [],
            "max_depth": max_depth,
            "model_roles_used": model_roles_used,
        }
    )
    return {
        "draft": normalized,
        "title": title,
        "spec": resolved,
        "budget": budget,
        "summary": summary,
        "status": "prepared",
    }


# ---------------------------------------------------------------------------
# 7. decompose — F1 (FActScore · VeriScore)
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


def _llm_raw_claims(
    draft: str, roles: Optional[Dict[str, Any]] = None
) -> Tuple[List[Dict[str, Any]], bool]:
    """LLM 분해 1회. 실패하면 `(빈 목록, False)` — 호출자가 결정론으로 폴백한다."""
    from langchain_core.prompts import ChatPromptTemplate

    from graphs.llm import node_model

    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", DECOMPOSE_PROMPT),
            ("user", "본문:\n{draft}"),
        ]
    )
    llm = node_model(
        "extract",
        overrides=roles,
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
            raw_claims, _ok = _llm_raw_claims(
                draft, spec.get("model_roles") if isinstance(spec, dict) else None
            )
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
            "decompose_llm_calls": llm_calls,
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
# 8. plan_questions — CoVe 1단계 (주장 텍스트만 본다)
# ---------------------------------------------------------------------------

PLAN_PROMPT = (
    "당신은 팩트체크 검색 질의 설계자다. 주어진 **주장 하나**를 확인할 "
    "검색 질의를 1~2개 만든다.\n"
    "RULES:\n"
    "1. 질의는 볼트·검색엔진에서 실제로 검색될 짧은 핵심어 조합이어야 한다.\n"
    "2. 주장에 등장한 고유명사·수치·연도를 우선한다. 주장에 없는 말을 추가하지 말 것.\n"
    "3. 질문 문장이 아니라 검색어로 쓴다.\n"
    "4. 최대 2개."
)


def _llm_plan_queries(
    claim_text: str, roles: Optional[Dict[str, Any]] = None
) -> List[str]:
    """주장 하나 → 검색 질의. **주장 텍스트만** 프롬프트로 넘긴다."""
    from langchain_core.prompts import ChatPromptTemplate

    from graphs.llm import node_model

    prompt = ChatPromptTemplate.from_messages(
        [("system", PLAN_PROMPT), ("user", "주장: {claim}")]
    )
    llm = node_model(
        "extract",
        overrides=roles,
        temperature=0,
        timeout=30,
        max_retries=0,
    )
    structured = prompt | llm.with_structured_output(QueryPlan)
    result = structured.invoke({"claim": claim_text})
    if hasattr(result, "model_dump"):
        payload = result.model_dump()
    elif isinstance(result, dict):
        payload = result
    else:  # pragma: no cover - 방어적 경로
        raise TypeError(f"QueryPlan이 아닌 응답: {type(result)!r}")
    return [str(query).strip() for query in payload.get("queries") or []]


def _clean_queries(queries: List[str], limit: int) -> List[str]:
    cleaned: List[str] = []
    for query in queries or []:
        text = _WHITESPACE.sub(" ", str(query or "")).strip().strip("\"'")
        if not text or text in cleaned:
            continue
        cleaned.append(text[:120])
        if len(cleaned) >= limit:
            break
    return cleaned


def deterministic_queries(
    claim_text: str, limit: int = DEFAULT_MAX_QUERIES
) -> List[str]:
    """LLM 없이 주장에서 핵심 토큰을 뽑아 검색 질의를 만든다.

    수치·라틴 문자·긴 토큰을 우선한다(볼트 검색은 전체 문자열 부분일치라
    긴 문장보다 짧은 핵심어가 잘 맞는다).
    """
    scored: List[Tuple[int, int, str]] = []
    for index, token in enumerate(claim_tokens(claim_text)):
        score = 0
        if any(char.isdigit() for char in token):
            score += 3
        if _LATIN.search(token):
            score += 2
        if len(token) >= 4:
            score += 1
        scored.append((-score, index, token))
    scored.sort()
    queries: List[str] = []
    for _score, _index, token in scored:
        if token in queries:
            continue
        queries.append(token)
        if len(queries) >= limit:
            break
    if not queries:
        fallback = _WHITESPACE.sub(" ", str(claim_text or "")).strip()[:80]
        if fallback:
            queries.append(fallback)
    return queries


def plan_questions_node(state: FactCheckState) -> Dict[str, Any]:
    """주장별 검색 질의를 만든다. 초안·다른 주장은 LLM 프롬프트에 넣지 않는다."""
    claims = state.get("claims") or []
    spec = state.get("spec") or {}
    budget = state.get("budget") or {}
    skip_llm = bool(spec.get("skip_llm", False))
    limit = _as_int(
        budget.get("max_queries_per_claim", DEFAULT_MAX_QUERIES),
        DEFAULT_MAX_QUERIES,
        low=1,
        high=4,
    )

    questions: Dict[str, List[str]] = {}
    llm_calls = 0
    fallbacks = 0
    note = ""

    for claim in claims:
        claim_id = str(claim.get("id") or "")
        claim_text = str(claim.get("text") or "")
        queries: List[str] = []
        if not skip_llm:
            llm_calls += 1
            try:
                roles = spec.get("model_roles") if isinstance(spec, dict) else None
                queries = _clean_queries(_llm_plan_queries(claim_text, roles), limit)
            except Exception as exc:  # noqa: BLE001 — 질의 생성 실패는 결정론 폴백
                note = f"{type(exc).__name__}: {str(exc)[:160]}"
                queries = []
        if not queries:
            fallbacks += 1
            queries = _clean_queries(deterministic_queries(claim_text, limit), limit)
        questions[claim_id] = queries

    summary = dict(state.get("summary") or {})
    summary.update(
        {
            "plan_mode": "deterministic"
            if skip_llm
            else ("mixed" if fallbacks else "llm"),
            "plan_fallback": bool(fallbacks),
            "plan_llm_calls": llm_calls,
            "plan_fallbacks": fallbacks,
            "questions_total": sum(len(items) for items in questions.values()),
        }
    )
    if note:
        summary["plan_note"] = note
    return {
        "questions": questions,
        "summary": summary,
        "status": "questioned",
    }


# ---------------------------------------------------------------------------
# 9. retrieve_vault — 볼트 우선 검색 (Send 팬아웃)
# ---------------------------------------------------------------------------


def retrieve_vault_node(payload: Dict[str, Any]) -> Dict[str, Any]:
    """주장 하나의 질의들로 볼트를 검색한다(네트워크 없음).

    `Send`가 넘긴 dict만 받는다 — 초안은 없다.
    """
    claim = payload.get("claim") or {}
    queries = payload.get("queries") or []
    spec = payload.get("spec") or {}
    claim_id = str(claim.get("id") or "")

    vault_root = spec.get("vault_root")
    root: Optional[Path] = Path(vault_root) if vault_root else None
    limit = _as_int(
        spec.get("vault_limit", DEFAULT_VAULT_LIMIT),
        DEFAULT_VAULT_LIMIT,
        low=1,
        high=20,
    )
    max_evidence = _as_int(
        spec.get("max_evidence", DEFAULT_MAX_EVIDENCE),
        DEFAULT_MAX_EVIDENCE,
        low=1,
        high=20,
    )

    collected: List[Dict[str, Any]] = []
    for query in queries:
        try:
            items = retrieval.vault_search(query, vault_root=root, limit=limit)
        except (OSError, ValueError):  # 볼트 접근 실패는 0건으로 흡수
            items = []
        for item in items:
            row = dict(item)
            row["claim_id"] = claim_id
            collected.append(row)

    deduped = retrieval.dedupe_evidence(collected)[:max_evidence]
    return {"evidence": deduped}


# ---------------------------------------------------------------------------
# 10. grade_retrieval — CRAG식 볼트 등급 (LLM + 결정론 폴백)
# ---------------------------------------------------------------------------

GRADE_PROMPT = (
    "당신은 검색 근거 평가자다(CRAG). 주장 하나와 볼트 근거 스니펫을 보고 "
    "근거 품질을 등급화한다.\n"
    "등급:\n"
    "- correct: 근거가 주장의 핵심 요소(주체·수치·기간)를 직접 다룬다.\n"
    "- ambiguous: 주제는 같지만 핵심 요소 일부가 빠졌거나 오래됐다.\n"
    "- incorrect: 무관하거나 상충하는 내용만 있다.\n"
    "coverage는 주장 핵심 요소 대비 근거 충족도(0.0~1.0)다. 볼트는 정본이 아니다."
)


def _llm_grade(
    claim: Claim, evidence: List[Evidence], roles: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    from langchain_core.prompts import ChatPromptTemplate

    from graphs.llm import node_model

    evidence_text = _format_evidence(evidence)
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", GRADE_PROMPT),
            ("user", "주장: {claim}\n\n볼트 근거:\n{evidence}"),
        ]
    )
    llm = node_model(
        "grade",
        overrides=roles,
        temperature=0,
        timeout=30,
        max_retries=0,
    )
    structured = prompt | llm.with_structured_output(VaultGrade)
    result = structured.invoke(
        {"claim": claim.get("text") or "", "evidence": evidence_text}
    )
    if hasattr(result, "model_dump"):
        return result.model_dump()
    if isinstance(result, dict):
        return result
    raise TypeError(f"VaultGrade가 아닌 응답: {type(result)!r}")  # pragma: no cover


def _format_evidence(evidence: List[Evidence]) -> str:
    lines: List[str] = []
    for index, item in enumerate(evidence or [], start=1):
        lines.append(
            "\n".join(
                [
                    f"[근거 {index}]",
                    f"URL: {item.get('url') or ''}",
                    f"TITLE: {item.get('title') or ''}",
                    f"SNIPPET: {item.get('snippet') or ''}",
                ]
            )
        )
    return "\n\n".join(lines)


def _grade_from_payload(
    payload: Dict[str, Any], claim_id: str, limits: Dict[str, float]
) -> Grade:
    grade = str(payload.get("grade") or "incorrect").strip().lower()
    if grade not in GRADE_LABELS:
        grade = "incorrect"
    coverage = _as_float(payload.get("coverage"), 0.0)
    reason = str(payload.get("reason") or "").strip()
    # 과신 방지 — LLM 등급이 coverage 임계값과 어긋나면 한 단계 낮춘다.
    if grade == "correct" and coverage < limits["correct"]:
        grade = "ambiguous"
        reason = _append_reason(reason, "coverage 임계값 미달로 ambiguous로 강등")
    elif grade == "ambiguous" and coverage < limits["ambiguous"]:
        grade = "incorrect"
        reason = _append_reason(reason, "coverage 임계값 미달로 incorrect로 강등")
    return {
        "claim_id": claim_id,
        "grade": grade,
        "reason": reason,
        "score": coverage,
        "mode": "llm",
    }


def grade_retrieval_node(state: FactCheckState) -> Dict[str, Any]:
    """주장별 볼트 근거 등급. `correct`여도 검증은 생략하지 않는다."""
    claims = state.get("claims") or []
    evidence = state.get("evidence") or []
    spec = state.get("spec") or {}
    skip_llm = bool(spec.get("skip_llm", False))
    limits = _thresholds_from(spec)

    by_claim: Dict[str, List[Evidence]] = {}
    for item in evidence:
        by_claim.setdefault(str(item.get("claim_id") or ""), []).append(item)

    grades: List[Grade] = []
    llm_calls = 0
    fallbacks = 0
    note = ""

    for claim in claims:
        claim_id = str(claim.get("id") or "")
        items = by_claim.get(claim_id, [])
        if skip_llm or not items:
            grade = grade_claim(claim, items, thresholds=limits)
            fallbacks += 1
            grades.append(grade)
            continue
        llm_calls += 1
        try:
            roles = spec.get("model_roles") if isinstance(spec, dict) else None
            payload = _llm_grade(claim, items, roles)
            grades.append(_grade_from_payload(payload, claim_id, limits))
        except Exception as exc:  # noqa: BLE001 — 등급 실패는 결정론 폴백
            note = f"{type(exc).__name__}: {str(exc)[:160]}"
            fallbacks += 1
            grades.append(grade_claim(claim, items, thresholds=limits))

    summary = dict(state.get("summary") or {})
    summary.update(
        {
            "grade_mode": "deterministic"
            if skip_llm
            else ("mixed" if fallbacks else "llm"),
            "grade_fallbacks": fallbacks,
            "grade_llm_calls": llm_calls,
        }
    )
    if note:
        summary["grade_note"] = note
    return {
        "grades": grades,
        "summary": summary,
        "status": "graded",
    }


# ---------------------------------------------------------------------------
# 10b. retrieve_web — CRAG 3분기 웹 보강 (HTTP만, 1차 패스)
# ---------------------------------------------------------------------------


def _web_search(query: str, spec: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str]:
    """그래프의 웹 검색 단일 창구. 테스트는 `retrieval.web_search`만 바꾼다."""
    limit = _as_int(
        spec.get("web_limit", DEFAULT_WEB_LIMIT),
        DEFAULT_WEB_LIMIT,
        low=1,
        high=10,
    )
    timeout = _as_int(
        spec.get("web_timeout", DEFAULT_WEB_TIMEOUT),
        DEFAULT_WEB_TIMEOUT,
        low=1,
        high=30,
    )
    return retrieval.web_search(
        query,
        searxng_url=str(spec.get("searxng_url") or ""),
        limit=limit,
        timeout=timeout,
    )


def _web_query_for_claim(claim: Claim, questions: Dict[str, List[str]]) -> str:
    """주장 하나의 1차 웹 질의. 계획된 첫 질의 → 결정론 핵심어 순."""
    claim_id = str(claim.get("id") or "")
    for query in questions.get(claim_id) or []:
        cleaned = _WHITESPACE.sub(" ", str(query or "")).strip()
        if cleaned:
            return cleaned[:WEB_QUERY_CHARS]
    fallback = deterministic_queries(str(claim.get("text") or ""), 1)
    return (fallback[0] if fallback else "")[:WEB_QUERY_CHARS]


def _tag_web_evidence(
    items: List[Dict[str, Any]], claim_id: str
) -> List[Dict[str, Any]]:
    """웹 결과에 claim_id를 붙이고 도메인 캡·중복 제거를 적용한다."""
    rows: List[Dict[str, Any]] = []
    for item in retrieval.cap_per_domain(items, cap=MAX_WEB_PER_DOMAIN):
        row = dict(item)
        row["claim_id"] = claim_id
        rows.append(row)
    return rows


def dedupe_claim_evidence(
    rows: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """주장 단위 중복 제거 — 같은 URL이 여러 주장을 지지할 수 있다."""
    seen: set[Tuple[str, str]] = set()
    result: List[Dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = (
            str(row.get("claim_id") or ""),
            retrieval.canonical_url(str(row.get("url") or "")),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(dict(row))
    return result


def claims_needing_web(state: FactCheckState) -> List[str]:
    """CRAG 라우팅: 볼트 등급이 `correct`가 아니고 웹 예산이 남은 주장.

    `correct`는 웹을 생략한다(볼트가 정본은 아니므로 검증 자체는 생략하지
    않는다 — 웹만 건너뛴다). 웹이 꺼졌거나 주소가 없으면 빈 목록이다.
    """
    claims = state.get("claims") or []
    grades = state.get("grades") or []
    spec = state.get("spec") or {}
    budget = state.get("budget") or {}
    summary = state.get("summary") or {}
    if not bool(spec.get("allow_web")):
        return []
    if web_status_for(spec) in (
        retrieval.WEB_STATUS_DISABLED,
        retrieval.WEB_STATUS_UNAVAILABLE,
    ):
        return []

    grade_by = {str(item.get("claim_id") or ""): item for item in grades}
    used_by = summary.get("web_calls_by_claim") or {}
    per_claim = int(
        budget.get("max_web_per_claim", DEFAULT_MAX_WEB_PER_CLAIM)
        or DEFAULT_MAX_WEB_PER_CLAIM
    )
    max_calls = int(budget.get("web_total") or 0)
    remaining = max(0, max_calls - int(summary.get("web_calls") or 0))

    needed: List[str] = []
    for claim in claims:
        claim_id = str(claim.get("id") or "")
        if str((grade_by.get(claim_id) or {}).get("grade") or "") == "correct":
            continue
        if int(used_by.get(claim_id, 0)) >= per_claim:
            continue
        if len(needed) >= remaining:
            break
        needed.append(claim_id)
    return needed


def retrieve_web_node(state: FactCheckState) -> Dict[str, Any]:
    """`ambiguous`/`incorrect` 주장만 웹으로 보강한다(1차, 주장당 1질의).

    예산은 `prepare`가 확정한 `web_total`·`max_web_per_claim`을 그대로 쓴다.
    실패는 `web_status="unavailable"`로 남기고, 결과 0건과 구분한다.
    """
    claims = state.get("claims") or []
    questions = state.get("questions") or {}
    spec = state.get("spec") or {}
    budget = state.get("budget") or {}
    summary = dict(state.get("summary") or {})

    needed = set(claims_needing_web(state))
    max_calls = int(budget.get("web_total") or 0)
    used = int(summary.get("web_calls") or 0)
    used_by = dict(summary.get("web_calls_by_claim") or {})
    status = str(summary.get("web_status") or web_status_for(spec))

    collected: List[Dict[str, Any]] = []
    for claim in claims:
        claim_id = str(claim.get("id") or "")
        if claim_id not in needed:
            continue
        if used >= max_calls:
            break
        query = _web_query_for_claim(claim, questions)
        if not query:
            continue
        try:
            items, new_status = _web_search(query, spec)
        except Exception:  # noqa: BLE001 — 검색 실패는 0건이 아니라 unavailable
            items, new_status = [], retrieval.WEB_STATUS_UNAVAILABLE
        used += 1
        status = merge_web_status(status, new_status)
        used_by[claim_id] = int(used_by.get(claim_id, 0)) + 1
        collected.extend(_tag_web_evidence(items, claim_id))

    summary.update(
        {
            "web_calls": used,
            "web_status": status,
            "web_calls_by_claim": used_by,
            "web_claims": len(needed),
        }
    )
    return {
        "evidence": dedupe_claim_evidence(collected),
        "summary": summary,
        "status": "web_retrieved" if needed else state.get("status"),
    }


# ---------------------------------------------------------------------------
# 10c. followup — SAFE 후속 검색 (NOT_ENOUGH만, 깊이 2에서 정지)
# ---------------------------------------------------------------------------


def refined_followup_query(
    claim: Claim, verdict: Optional[Dict[str, Any]] = None
) -> str:
    """후속 검색 질의 1개. **초안을 넣지 않는다** — 주장 + 부족 사유만."""
    text = _WHITESPACE.sub(" ", str(claim.get("text") or "")).strip()
    if not text:
        return ""
    gap = _WHITESPACE.sub(" ", str((verdict or {}).get("rationale") or "")).strip()
    query = f"{text} {gap}".strip() if gap else text
    query = f"{query} fact check"
    return query[:WEB_QUERY_CHARS]


def followup_node(state: FactCheckState) -> Dict[str, Any]:
    """SAFE: 1차 판정이 `NOT_ENOUGH_EVIDENCE`인 주장만 2차 웹 검색한다.

    조건: `allow_web` + 웹 사용 가능 + `depth < max_depth` + 주장별 웹 예산
    잔여 + 전체 웹 예산 잔여. 재판정은 별도 `reverify` 노드가 1회만 한다.
    """
    claims = state.get("claims") or []
    verdicts = state.get("verdicts") or []
    spec = state.get("spec") or {}
    budget = state.get("budget") or {}
    summary = dict(state.get("summary") or {})
    summary["followup_claims"] = []

    allow_web = bool(spec.get("allow_web"))
    status = str(summary.get("web_status") or web_status_for(spec))
    max_depth = int(budget.get("max_depth", DEFAULT_MAX_DEPTH) or DEFAULT_MAX_DEPTH)
    per_claim = int(
        budget.get("max_web_per_claim", DEFAULT_MAX_WEB_PER_CLAIM)
        or DEFAULT_MAX_WEB_PER_CLAIM
    )
    max_calls = int(budget.get("web_total") or 0)
    used = int(summary.get("web_calls") or 0)
    used_by = dict(summary.get("web_calls_by_claim") or {})

    if (
        not allow_web
        or status in (retrieval.WEB_STATUS_DISABLED, retrieval.WEB_STATUS_UNAVAILABLE)
        or max_depth < 2
    ):
        summary["web_calls"] = used
        summary["web_calls_by_claim"] = used_by
        return {"summary": summary, "status": state.get("status")}

    chosen = verdicts_by_claim(verdicts)
    followed: List[str] = []
    collected: List[Dict[str, Any]] = []
    for claim in claims:
        if used >= max_calls:
            break
        claim_id = str(claim.get("id") or "")
        verdict = chosen.get(claim_id)
        if not verdict:
            continue
        if str(verdict.get("label") or "") != FOLLOWUP_LABEL:
            continue
        if _verdict_depth(verdict) >= max_depth:
            continue
        if int(used_by.get(claim_id, 0)) >= per_claim:
            continue
        query = refined_followup_query(claim, verdict)
        if not query:
            continue
        try:
            items, new_status = _web_search(query, spec)
        except Exception:  # noqa: BLE001 — 검색 실패는 0건이 아니라 unavailable
            items, new_status = [], retrieval.WEB_STATUS_UNAVAILABLE
        used += 1
        status = merge_web_status(status, new_status)
        used_by[claim_id] = int(used_by.get(claim_id, 0)) + 1
        collected.extend(_tag_web_evidence(items, claim_id))
        followed.append(claim_id)

    summary.update(
        {
            "web_calls": used,
            "web_status": status,
            "web_calls_by_claim": used_by,
            "followup_claims": followed,
        }
    )
    return {
        "evidence": dedupe_claim_evidence(collected),
        "summary": summary,
        "status": "followed_up" if followed else state.get("status"),
    }


def route_after_grade(state: FactCheckState) -> Any:
    """CRAG 3분기: 웹이 필요하면 `retrieve_web`, 아니면 바로 판정 팬아웃."""
    if claims_needing_web(state):
        return "retrieve_web"
    return to_verifiers(state)


def route_after_followup(state: FactCheckState) -> Any:
    summary = state.get("summary") or {}
    if summary.get("followup_claims"):
        return to_reverifiers(state)
    return "compare"


# ---------------------------------------------------------------------------
# 11. blind_verify — CoVe 2단계 (구조적 초안 격리)
# ---------------------------------------------------------------------------

VERIFY_PROMPT = (
    "당신은 초안을 보지 않는 독립 팩트체커다. 주장 하나와 수집된 근거만 보고 "
    "판정한다.\n"
    "RULES:\n"
    + "\n".join(f"{index}. {rule}" for index, rule in enumerate(VERDICT_RULES, start=1))
    + "\n판정 라벨: SUPPORTED | REFUTED | AMBIGUOUS | NOT_ENOUGH_EVIDENCE.\n"
    "confidence: low | medium | high."
)


def _llm_verdict(
    claim: Claim, evidence: List[Evidence], rules: Dict[str, Any]
) -> Dict[str, Any]:
    from langchain_core.prompts import ChatPromptTemplate

    from graphs.llm import node_model

    rules_text = "\n".join(f"- {line}" for line in rules.get("text") or [])
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", VERIFY_PROMPT),
            (
                "user",
                "판정 규칙:\n{rules}\n\n주장: {claim}\n\n수집된 근거:\n{evidence}",
            ),
        ]
    )
    # 판정은 상위 티어(`FACTCHECK_VERIFY_LLM_MODEL`). 없으면 기존 해석으로 폴백한다.
    llm = node_model(
        "verify",
        overrides=rules.get("model_roles"),
        temperature=0,
        timeout=30,
        max_retries=0,
    )
    structured = prompt | llm.with_structured_output(BlindVerdict)
    result = structured.invoke(
        {
            "rules": rules_text,
            "claim": claim.get("text") or "",
            "evidence": _format_evidence(evidence),
        }
    )
    if hasattr(result, "model_dump"):
        return result.model_dump()
    if isinstance(result, dict):
        return result
    raise TypeError(f"BlindVerdict가 아닌 응답: {type(result)!r}")  # pragma: no cover


def _verdict_from_payload(payload: Dict[str, Any], claim_id: str) -> Dict[str, Any]:
    label = str(payload.get("label") or "NOT_ENOUGH_EVIDENCE").strip().upper()
    if label not in VERDICT_LABELS:
        label = "NOT_ENOUGH_EVIDENCE"
    confidence = str(payload.get("confidence") or "low").strip().lower()
    if confidence not in CONFIDENCE_LEVELS:
        confidence = "low"
    return {
        "claim_id": claim_id,
        "label": label,
        "confidence": confidence,
        "quote": str(payload.get("quote") or ""),
        "source_urls": [str(url) for url in payload.get("source_urls") or []],
        "rationale": str(payload.get("rationale") or ""),
        "mode": "llm",
    }


def blind_verify_node(payload: Dict[str, Any]) -> Dict[str, Any]:
    """주장 + 근거 + 규칙만 보고 판정한다. payload에 `draft`는 없다.

    `rules["pass"]`가 2면 SAFE 후속 재판정이다. 같은 claim_id의 verdict가
    두 번 쌓이면 `compare`가 더 깊은(depth) 판정을 채택한다.
    """
    claim = payload.get("claim") or {}
    evidence = payload.get("evidence") or []
    rules = payload.get("rules") or {}
    claim_id = str(claim.get("id") or "")
    pass_index = max(1, int(rules.get("pass") or 1))
    thresholds = {
        "support": _as_float(
            rules.get("support_threshold", DEFAULT_SUPPORT_THRESHOLD),
            DEFAULT_SUPPORT_THRESHOLD,
        ),
        "refute": _as_float(
            rules.get("refute_threshold", DEFAULT_REFUTE_THRESHOLD),
            DEFAULT_REFUTE_THRESHOLD,
        ),
        "correct": DEFAULT_CORRECT_THRESHOLD,
        "ambiguous": DEFAULT_AMBIGUOUS_THRESHOLD,
    }

    if not evidence or bool(rules.get("skip_llm")):
        verdict = deterministic_verdict(claim, evidence, thresholds=thresholds)
        verdict["depth"] = pass_index
        return {"verdicts": [verdict]}

    try:
        raw = _llm_verdict(claim, evidence, rules)
        verdict = apply_verdict_guardrails(
            _verdict_from_payload(raw, claim_id), evidence
        )
    except Exception:  # noqa: BLE001 — 판정 실패는 결정론 폴백
        verdict = deterministic_verdict(claim, evidence, thresholds=thresholds)
    verdict["depth"] = pass_index
    return {"verdicts": [verdict]}


# ---------------------------------------------------------------------------
# 12. compare — 순수 파이썬 조인 (LLM 호출 0)
# ---------------------------------------------------------------------------


def _verdict_depth(verdict: Dict[str, Any]) -> int:
    try:
        return max(1, int(verdict.get("depth") or 1))
    except (TypeError, ValueError):
        return 1


def _prefer_verdict(
    current: Optional[Dict[str, Any]], candidate: Dict[str, Any]
) -> Dict[str, Any]:
    """같은 claim의 판정이 둘 이상이면 더 깊은(후속 재판정) 것을 채택한다."""
    if current is None:
        return candidate
    return candidate if _verdict_depth(candidate) > _verdict_depth(current) else current


def verdicts_by_claim(verdicts: List[Verdict]) -> Dict[str, Verdict]:
    """claim_id → 채택 판정. 후속(depth 2)이 최초(depth 1)를 이긴다."""
    chosen: Dict[str, Verdict] = {}
    for item in verdicts or []:
        claim_id = str(item.get("claim_id") or "")
        chosen[claim_id] = _prefer_verdict(chosen.get(claim_id), item)
    return chosen


def compare_claims(
    claims: List[Claim],
    grades: List[Grade],
    verdicts: List[Verdict],
    evidence: List[Evidence],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """claims × grades × verdicts × evidence를 결정론으로 조인한다."""
    grade_by = {str(item.get("claim_id") or ""): item for item in grades or []}
    verdict_by = verdicts_by_claim(verdicts)
    evidence_by: Dict[str, List[Evidence]] = {}
    for item in evidence or []:
        evidence_by.setdefault(str(item.get("claim_id") or ""), []).append(item)

    rows: List[Dict[str, Any]] = []
    for index, claim in enumerate(claims or [], start=1):
        claim_id = str(claim.get("id") or "")
        grade = grade_by.get(claim_id) or {}
        verdict = verdict_by.get(claim_id) or {}
        items = evidence_by.get(claim_id, [])
        rows.append(
            {
                "index": index,
                "claim_id": claim_id,
                "claim": str(claim.get("text") or ""),
                "kind": str(claim.get("kind") or ""),
                "span": str(claim.get("source_span") or claim.get("span") or ""),
                "grade": str(grade.get("grade") or ""),
                "grade_reason": str(grade.get("reason") or ""),
                "grade_score": float(grade.get("score") or 0.0),
                "label": str(verdict.get("label") or ""),
                "confidence": str(verdict.get("confidence") or ""),
                "quote": str(verdict.get("quote") or ""),
                "rationale": str(verdict.get("rationale") or ""),
                "source_urls": list(verdict.get("source_urls") or []),
                "evidence_count": len(items),
                "evidence_urls": _evidence_urls(items),
            }
        )

    counts = Counter(row["label"] for row in rows)
    claims_total = len(rows)
    with_evidence = len([row for row in rows if row["evidence_count"] > 0])
    metrics = {
        "claims_total": claims_total,
        "claims_verifiable": claims_total,
        "supported": counts.get("SUPPORTED", 0),
        "refuted": counts.get("REFUTED", 0),
        "ambiguous": counts.get("AMBIGUOUS", 0),
        "not_enough": counts.get("NOT_ENOUGH_EVIDENCE", 0),
        "coverage": (round(with_evidence / claims_total, 4) if claims_total else 0.0),
        "rows_digest": artifacts.sha256_json(rows),
    }
    return rows, metrics


def compare_node(state: FactCheckState) -> Dict[str, Any]:
    """조인 + 집계. LLM 호출 0. 호출 수·폴백 수를 summary에 확정한다."""
    claims = state.get("claims") or []
    grades = state.get("grades") or []
    verdicts = state.get("verdicts") or []
    evidence = state.get("evidence") or []
    questions = state.get("questions") or {}
    summary = dict(state.get("summary") or {})

    rows, metrics = compare_claims(claims, grades, verdicts, evidence)

    verify_llm_calls = len([item for item in verdicts if item.get("mode") == "llm"])
    verify_fallbacks = len(verdicts) - verify_llm_calls
    decompose_llm = int(summary.get("decompose_llm_calls") or 0)
    plan_llm = int(summary.get("plan_llm_calls") or 0)
    grade_llm = int(summary.get("grade_llm_calls") or 0)

    summary.update(metrics)
    summary.update(
        {
            "llm_calls": decompose_llm + plan_llm + grade_llm + verify_llm_calls,
            "fallbacks": (
                int(bool(summary.get("decompose_fallback")))
                + int(summary.get("plan_fallbacks") or 0)
                + int(summary.get("grade_fallbacks") or 0)
                + verify_fallbacks
            ),
            "verify_llm_calls": verify_llm_calls,
            "verify_fallbacks": verify_fallbacks,
            "vault_queries": int(summary.get("questions_total") or 0),
        }
    )
    if questions:
        summary["vault_queries"] = sum(len(items) for items in questions.values())
    return {"rows": rows, "summary": summary, "status": "compared"}


# ---------------------------------------------------------------------------
# 13. compose_report — 결정론 한국어 리포트 (타임스탬프 없음)
# ---------------------------------------------------------------------------


def _escape_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def _short_source(url: str) -> str:
    raw = (url or "").strip()
    if raw.startswith("file://"):
        return Path(raw[len("file://") :]).name
    return raw[:80]


def _short_text(text: str, limit: int = 120) -> str:
    collapsed = _WHITESPACE.sub(" ", (text or "")).strip()
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


def _model_roles_line(roles: Any) -> str:
    if not isinstance(roles, dict) or not roles:
        return "extract=– · grade=– · verify=–"
    return " · ".join(
        f"{role}={roles.get(role) or '–'}" for role in ("extract", "grade", "verify")
    )


def compose_report_node(state: FactCheckState) -> Dict[str, Any]:
    """검증 리포트를 결정론으로 만든다. 지문(digest)은 rows에서 계산한다."""
    claims = state.get("claims") or []
    rejected = state.get("rejected_claims") or []
    summary = dict(state.get("summary") or {})
    budget = state.get("budget") or {}
    rows = state.get("rows") or []
    title = state.get("title") or "draft"

    truncated_chars = int(summary.get("truncated_chars") or 0)
    truncated = int(summary.get("truncated") or 0)
    dropped_short = int(summary.get("dropped_short") or 0)
    duplicates = int(summary.get("duplicates_exact") or 0) + int(
        summary.get("duplicates_near") or 0
    )
    llm_calls = int(summary.get("llm_calls") or 0)
    fallbacks = int(summary.get("fallbacks") or 0)
    web_calls = int(summary.get("web_calls") or 0)
    web_status = str(summary.get("web_status") or "unknown")
    max_claims = int(budget.get("max_claims") or summary.get("max_claims") or 0)
    write_vault = bool(summary.get("write_vault"))
    skip_llm = bool(summary.get("skip_llm"))

    counts = Counter(str(row.get("label") or "") for row in rows)
    supported = counts.get("SUPPORTED", 0)
    refuted = counts.get("REFUTED", 0)
    ambiguous = counts.get("AMBIGUOUS", 0)
    not_enough = counts.get("NOT_ENOUGH_EVIDENCE", 0)
    status = "verified" if claims else "no_claims"

    digest = artifacts.sha256_json(
        {
            "title": title,
            "rows": rows,
            "counts": {
                "supported": supported,
                "refuted": refuted,
                "ambiguous": ambiguous,
                "not_enough": not_enough,
            },
        }
    )

    lines: List[str] = [
        f"# 팩트체크 리포트 — {title}",
        "",
        "> 초안을 보지 않은 독립 검증(CoVe) 결과다. 검증자는 주장과 수집된 근거만 보고 판정했다.",
        f"> 리포트 지문: `{digest[:16]}`",
        f"> 웹: {web_status} · 웹 검색 {web_calls}회 · "
        f"모델 역할: {_model_roles_line(summary.get('model_roles_used'))}",
        "",
    ]
    if skip_llm:
        lines.extend(
            [
                "> ⚠️ LLM 없이 결정론으로 판정했다(토큰 겹침 임계값). "
                "근거가 약하면 AMBIGUOUS/NOT_ENOUGH_EVIDENCE로 보수적으로 남긴다.",
                "",
            ]
        )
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

    lines.extend(["## 검증 결과", ""])
    if rows:
        lines.extend(
            [
                "| # | 주장 | 판정 | 신뢰도 | 근거 | 메모 |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for row in rows:
            urls = [_short_source(url) for url in row.get("source_urls") or []]
            source = ", ".join(urls[:2]) if urls else "–"
            memo = row.get("quote") or row.get("rationale") or ""
            lines.append(
                "| {index} | {claim} | {label} | {confidence} | {source} | {memo} |".format(
                    index=row.get("index", ""),
                    claim=_escape_cell(str(row.get("claim") or "")),
                    label=_escape_cell(str(row.get("label") or "–")),
                    confidence=_escape_cell(str(row.get("confidence") or "–")),
                    source=_escape_cell(source),
                    memo=_escape_cell(_short_text(str(memo))),
                )
            )
    else:
        lines.append("검증 가능한 주장이 없다.")

    lines.extend(
        [
            "",
            "## 집계",
            "",
            f"- 검증 가능 주장: {len(claims)}건",
            f"- SUPPORTED: {supported} · REFUTED: {refuted} · "
            f"AMBIGUOUS: {ambiguous} · NOT_ENOUGH_EVIDENCE: {not_enough}",
            f"- 근거 확보율(coverage): {float(summary.get('coverage') or 0.0):.2f}",
            f"- LLM 호출: {llm_calls}회 · 결정론 폴백: {fallbacks}회",
            f"- 볼트 검색 질의: {int(summary.get('vault_queries') or 0)}회",
            f"- 웹 검색: {int(summary.get('web_calls') or 0)}회 · 상태: "
            f"{str(summary.get('web_status') or 'unknown')}",
            "",
            f"## 제외된 비검증 문장 ({len(rejected)}건)",
            "",
        ]
    )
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
            f"- 짧아서 버린 조각: {dropped_short}건",
            f"- 중복 제거: {duplicates}건",
            f"- 상한 초과로 제외: {truncated}건",
            f"- 판정 방식: {'결정론' if skip_llm else 'LLM(폴백 포함)'}",
            f"- CRAG 웹 라우팅: {web_status} · 웹 검색 {web_calls}회 "
            f"(주장당 상한 {int(budget.get('max_web_per_claim') or 0)}회, 깊이 "
            f"{int(budget.get('max_depth') or 0)}까지)",
            f"- SAFE 후속 검색: {len(summary.get('followup_claims') or [])}건",
            f"- 모델 역할: {_model_roles_line(summary.get('model_roles_used'))}",
            f"- 볼트 쓰기: {'승인 시 기록' if write_vault else '하지 않음'}",
            "- 한계: 볼트 근거는 사용자 노트로 정본이 아니다. 웹 스니펫은 "
            "JS 렌더링을 포함하지 않는다(HTTP 본문만).",
            f"- 상태: {status}",
        ]
    )

    summary.update(
        {
            "claims_total": len(claims),
            "claims_verifiable": len(claims),
            "rejected_count": len(rejected),
            "truncated_count": truncated,
            "supported": supported,
            "refuted": refuted,
            "ambiguous": ambiguous,
            "not_enough": not_enough,
            "llm_calls": llm_calls,
            "fallbacks": fallbacks,
            "web_calls": web_calls,
            "web_status": web_status,
            "model_roles_used": summary.get("model_roles_used") or {},
            "status": status,
            "report_digest": digest,
        }
    )
    return {
        "report_md": "\n".join(lines).rstrip() + "\n",
        "summary": summary,
        "digest": digest,
        "status": status,
    }


# ---------------------------------------------------------------------------
# 14. hitl · write_report (승인 게이트 + 산출물 manifest)
# ---------------------------------------------------------------------------


def hitl_node(state: FactCheckState) -> Dict[str, Any]:
    """쓰기 직전 승인 게이트. `interrupt_before=["write_report"]`로 멈춘다."""
    digest = state.get("digest")
    return hitl.pending(
        gate="fact_verification.write_report",
        digest=digest,
        message=(
            "검증 리포트 승인 대기 — approval_status=approved로 재개하면 "
            "write_vault=true일 때만 볼트(OUT_ROOT)에 기록한다."
        ),
    )


def write_report_node(state: FactCheckState) -> Dict[str, Any]:
    """승인된 리포트만 기록한다. `write_vault=false`면 아무것도 쓰지 않는다."""
    spec = state.get("spec") or {}
    write_vault = bool(spec.get("write_vault", False))
    digest = state.get("digest")
    summary = dict(state.get("summary") or {})
    result = hitl.check(state, digest=digest)

    if not result.approved():
        summary["write_status"] = "skipped"
        return {
            "status": "rejected"
            if result.status == hitl.REJECTED
            else state.get("status"),
            "summary": summary,
            "saved_path": None,
        }

    if not write_vault:
        summary["write_status"] = "not_requested"
        return {"status": "verified", "summary": summary, "saved_path": None}

    out_root = core_env.out_root("fact_verification")
    draft = state.get("draft") or ""
    inputs = {
        "draft_sha256": hashlib.sha256(draft.encode("utf-8")).hexdigest(),
        "title": state.get("title") or "",
    }
    run = artifacts.create_run(out_root, kind="fact_verification", inputs=inputs)
    report_path = run.dir / "report.md"
    report_path.write_text(state.get("report_md") or "", encoding="utf-8")

    manifest = artifacts.build_manifest(
        run_id=run.dir.name,
        kind="fact_verification",
        inputs=inputs,
        artifacts=[artifacts.artifact_entry(report_path, root=run.dir)],
        gates=[hitl.gate_manifest_entry(result, gate="fact_verification.write_report")],
        meta={
            "digest": digest,
            "claims_total": len(state.get("claims") or []),
        },
    )
    run.write(manifest)
    manifest_digest = artifacts.manifest_digest(manifest)

    summary.update(
        {
            "write_status": "written",
            "manifest_digest": manifest_digest,
            "saved_path": str(report_path),
        }
    )
    return {
        "status": "written",
        "saved_path": str(report_path),
        "run_dir": str(run.dir),
        "manifest_digest": manifest_digest,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# 15. 라우터 (Send 팬아웃 포함)
# ---------------------------------------------------------------------------


def route_after_decompose(state: FactCheckState) -> str:
    return "plan_questions" if state.get("claims") else "compose_report"


def retrieval_payloads(state: FactCheckState) -> List[Any]:
    """주장별 `retrieve_vault` Send. payload에 초안은 넣지 않는다."""
    from langgraph.types import Send

    claims = state.get("claims") or []
    questions = state.get("questions") or {}
    spec = state.get("spec") or {}
    sends = []
    for claim in claims:
        claim_id = str(claim.get("id") or "")
        sends.append(
            Send(
                "retrieve_vault",
                {
                    "claim": claim,
                    "queries": questions.get(claim_id, []),
                    "spec": spec,
                },
            )
        )
    return sends


def to_verifiers(state: FactCheckState) -> List[Any]:
    """주장별 `blind_verify` Send. payload 키는 claim/evidence/rules 뿐이다."""
    from langgraph.types import Send

    claims = state.get("claims") or []
    evidence = state.get("evidence") or []
    spec = state.get("spec") or {}
    sends = []
    for claim in claims:
        claim_id = str(claim.get("id") or "")
        items = [
            item for item in evidence if str(item.get("claim_id") or "") == claim_id
        ]
        sends.append(
            Send("blind_verify", blind_payload(claim, items, spec, pass_index=1))
        )
    return sends


def to_reverifiers(state: FactCheckState) -> List[Any]:
    """SAFE 후속 재판정 Send(depth 2). 후속 검색이 실제로 돈 주장만 재판정한다."""
    from langgraph.types import Send

    claims = state.get("claims") or []
    evidence = state.get("evidence") or []
    spec = state.get("spec") or {}
    summary = state.get("summary") or {}
    followed = set(summary.get("followup_claims") or [])
    sends = []
    for claim in claims:
        claim_id = str(claim.get("id") or "")
        if claim_id not in followed:
            continue
        items = [
            item for item in evidence if str(item.get("claim_id") or "") == claim_id
        ]
        sends.append(Send("reverify", blind_payload(claim, items, spec, pass_index=2)))
    return sends


def route_after_report(state: FactCheckState) -> str:
    return "hitl" if state.get("claims") else hitl.END


# ---------------------------------------------------------------------------
# 16. 산출물 계약 (core/contract)
# ---------------------------------------------------------------------------

#: 판정이 끝난 상태. 이 상태들에서만 verdict/rows/예산 계약을 강제한다.
VERIFIED_STATUSES = frozenset({"verified", "written", "rejected", "compared"})


class FactCheckContract:
    """`graphs.core.contract`가 읽는 fact_verification 계약."""

    name = "fact_verification"
    inputs = FactCheckInput
    outputs = FactCheckOutput

    def verify(self, state: Dict[str, Any]) -> VerifyResult:
        claims = state.get("claims") or []
        rejected = state.get("rejected_claims") or []
        budget = state.get("budget") or {}
        summary = state.get("summary") or {}
        status = str(state.get("status") or "")
        max_claims = _as_int(
            budget.get("max_claims", DEFAULT_MAX_CLAIMS),
            DEFAULT_MAX_CLAIMS,
            low=1,
            high=MAX_MAX_CLAIMS,
        )
        issues: List[Issue] = []
        checks = [
            "claim_ids",
            "max_claims",
            "separation",
            "verdicts",
            "supported_sources",
            "rows",
            "budget",
        ]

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

        if status in VERIFIED_STATUSES:
            issues.extend(self._verify_verdicts(state, claims))
        elif not claims and status not in (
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

        issues.extend(self._verify_budget(state, claims, budget, summary))
        return VerifyResult(issues=tuple(issues), checks=tuple(checks), name=self.name)

    def _verify_verdicts(
        self, state: Dict[str, Any], claims: List[Claim]
    ) -> List[Issue]:
        issues: List[Issue] = []
        verdicts = state.get("verdicts") or []
        rows = state.get("rows") or []
        evidence = state.get("evidence") or []

        real_urls = {
            retrieval.canonical_url(str(item.get("url") or ""))
            for item in evidence
            if item.get("url")
        }
        verdict_by = verdicts_by_claim(verdicts)
        for claim in claims:
            claim_id = str(claim.get("id") or "")
            verdict = verdict_by.get(claim_id)
            if verdict is None:
                issues.append(
                    error(
                        "missing_verdict",
                        f"{claim_id}: 판정(verdict)이 없다",
                        "verdicts",
                    )
                )
                continue
            label = str(verdict.get("label") or "")
            if label not in VERDICT_LABELS:
                issues.append(
                    error(
                        "invalid_verdict_label",
                        f"{claim_id}: 알 수 없는 판정 라벨 — {label}",
                        "verdicts",
                    )
                )
                continue
            if label in ("SUPPORTED", "REFUTED"):
                urls = [
                    retrieval.canonical_url(str(url))
                    for url in verdict.get("source_urls") or []
                ]
                valid = [url for url in urls if url in real_urls]
                if not valid:
                    issues.append(
                        error(
                            "missing_source_url",
                            f"{claim_id}: {label}인데 유효한 근거 URL이 없다",
                            "verdicts",
                        )
                    )
            if verdict.get("mode") == "llm":
                # 인용 환각 가드가 실제로 적용됐는지 확인한다(강등 흔적이 없으면 오류).
                quote = str(verdict.get("quote") or "")
                if quote:
                    snippets = [
                        str(item.get("snippet") or "")
                        for item in evidence
                        if str(item.get("claim_id") or "") == claim_id
                    ]
                    guarded = verdict.get(
                        "confidence"
                    ) == "low" and "인용 검증 실패" in str(
                        verdict.get("rationale") or ""
                    )
                    if (
                        not any(quote in snippet for snippet in snippets)
                        and not guarded
                    ):
                        issues.append(
                            error(
                                "unguarded_quote",
                                f"{claim_id}: 근거에 없는 인용이 신뢰도 강등 없이 남았다",
                                "verdicts",
                            )
                        )

        if len(rows) != len(claims):
            issues.append(
                error(
                    "rows_mismatch",
                    f"rows {len(rows)}건 ≠ 검증 대상 {len(claims)}건",
                    "rows",
                )
            )
        return issues

    def _verify_budget(
        self,
        state: Dict[str, Any],
        claims: List[Claim],
        budget: Dict[str, Any],
        summary: Dict[str, Any],
    ) -> List[Issue]:
        issues: List[Issue] = []
        llm_total = int(budget.get("llm_total") or 0)
        llm_calls = int(summary.get("llm_calls") or 0)
        if llm_total and llm_calls > llm_total:
            issues.append(
                error(
                    "llm_budget_exceeded",
                    f"LLM 호출 {llm_calls}회 > 예산 {llm_total}회",
                    "budget",
                )
            )
        query_total = int(budget.get("vault_query_total") or 0)
        queries = int(summary.get("vault_queries") or 0)
        if query_total and queries > query_total:
            issues.append(
                error(
                    "vault_query_budget_exceeded",
                    f"볼트 검색 {queries}회 > 예산 {query_total}회",
                    "budget",
                )
            )
        # GRAPH-165: 웹 상한은 2N, 주장당 2회, 깊이 2 — 위반은 예산 사고다.
        web_total = int(budget.get("web_total") or 0)
        web_calls = int(summary.get("web_calls") or 0)
        if web_calls > web_total:
            issues.append(
                error(
                    "web_budget_exceeded",
                    f"웹 검색 {web_calls}회 > 예산 {web_total}회",
                    "budget",
                )
            )
        max_per_claim = int(
            budget.get("max_web_per_claim", DEFAULT_MAX_WEB_PER_CLAIM)
            or DEFAULT_MAX_WEB_PER_CLAIM
        )
        for claim_id, count in (summary.get("web_calls_by_claim") or {}).items():
            if int(count) > max_per_claim:
                issues.append(
                    error(
                        "web_per_claim_budget_exceeded",
                        f"{claim_id}: 웹 검색 {count}회 > 주장당 상한 "
                        f"{max_per_claim}회",
                        "budget",
                    )
                )
        max_depth = int(budget.get("max_depth", DEFAULT_MAX_DEPTH) or DEFAULT_MAX_DEPTH)
        for verdict in state.get("verdicts") or []:
            if _verdict_depth(verdict) > max_depth:
                issues.append(
                    error(
                        "verify_depth_exceeded",
                        f"{verdict.get('claim_id')}: 깊이 "
                        f"{_verdict_depth(verdict)} > 상한 {max_depth}",
                        "budget",
                    )
                )
                break
        max_evidence = _as_int(
            budget.get("max_evidence", DEFAULT_MAX_EVIDENCE),
            DEFAULT_MAX_EVIDENCE,
            low=1,
            high=20,
        )
        web_limit = _as_int(
            budget.get("web_limit", DEFAULT_WEB_LIMIT),
            DEFAULT_WEB_LIMIT,
            low=1,
            high=10,
        )
        per_claim_evidence = max_evidence + max_per_claim * web_limit
        evidence_count = len(state.get("evidence") or [])
        if claims and evidence_count > len(claims) * per_claim_evidence:
            issues.append(
                error(
                    "evidence_budget_exceeded",
                    f"근거 {evidence_count}건 > 상한 "
                    f"{len(claims) * per_claim_evidence}건",
                    "budget",
                )
            )
        return issues


CONTRACT = FactCheckContract()


def verify(state: Dict[str, Any], *, stage: str = "output") -> VerifyResult:
    from graphs.core.contract import verify_contract

    return verify_contract(CONTRACT, state, stage=stage)


# ---------------------------------------------------------------------------
# 17. 그래프 컴파일
# ---------------------------------------------------------------------------


def build_fact_verification_graph(
    checkpointer: Any = None,
    interrupt_before: Optional[List[str]] = None,
):
    """F2 그래프.

    `interrupt_before=["write_report"]`가 기본이다 — 승인 전에는 볼트 쓰기 0건.
    로컬에서 실제로 멈추려면 `checkpointer=MemorySaver()`를 넘겨야 한다
    (플랫폼은 영속성을 직접 주입한다).
    """
    from langgraph.graph import END, START, StateGraph

    gates = ["write_report"] if interrupt_before is None else list(interrupt_before)

    builder = StateGraph(FactCheckState)
    builder.add_node("prepare", prepare_node)
    builder.add_node("decompose", decompose_node)
    builder.add_node("plan_questions", plan_questions_node)
    builder.add_node("retrieve_vault", retrieve_vault_node)
    builder.add_node("grade_retrieval", grade_retrieval_node)
    builder.add_node("retrieve_web", retrieve_web_node)
    builder.add_node("blind_verify", blind_verify_node)
    builder.add_node("followup", followup_node)
    builder.add_node("reverify", blind_verify_node)
    builder.add_node("compare", compare_node)
    builder.add_node("compose_report", compose_report_node)
    builder.add_node("hitl", hitl_node)
    builder.add_node("write_report", write_report_node)

    builder.add_edge(START, "prepare")
    builder.add_edge("prepare", "decompose")
    builder.add_conditional_edges(
        "decompose",
        route_after_decompose,
        {"plan_questions": "plan_questions", "compose_report": "compose_report"},
    )
    builder.add_conditional_edges("plan_questions", retrieval_payloads)
    builder.add_edge("retrieve_vault", "grade_retrieval")
    # CRAG 3분기: correct → 웹 생략 / ambiguous·incorrect → retrieve_web 1차.
    builder.add_conditional_edges(
        "grade_retrieval", route_after_grade, {"retrieve_web": "retrieve_web"}
    )
    builder.add_conditional_edges("retrieve_web", to_verifiers)
    builder.add_edge("blind_verify", "followup")
    # SAFE: NOT_ENOUGH + 예산이면 reverify(depth 2), 아니면 compare.
    builder.add_conditional_edges(
        "followup", route_after_followup, {"compare": "compare"}
    )
    builder.add_edge("reverify", "compare")
    builder.add_edge("compare", "compose_report")
    builder.add_conditional_edges(
        "compose_report",
        route_after_report,
        {"hitl": "hitl", END: END},
    )
    builder.add_edge("hitl", "write_report")
    builder.add_edge("write_report", END)
    return builder.compile(checkpointer=checkpointer, interrupt_before=gates)


# 서버/플랫폼에서는 체크포인터를 주입하지 않는다(플랫폼이 영속성을 담당).
# 로컬 HITL 테스트에서는 build_fact_verification_graph(checkpointer=MemorySaver()).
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
    "GRADE_LABELS",
    "Grade",
    "QueryPlan",
    "VERDICT_LABELS",
    "VERDICT_RULES",
    "Verdict",
    "VaultGrade",
    "allowed_roots",
    "apply_verdict_guardrails",
    "best_quote",
    "blind_payload",
    "build_fact_verification_graph",
    "claim_tokens",
    "claims_needing_web",
    "compare_claims",
    "compare_node",
    "compose_report_node",
    "decompose_node",
    "deterministic_claims",
    "deterministic_queries",
    "deterministic_verdict",
    "filter_claims",
    "followup_node",
    "grade_claim",
    "grade_retrieval_node",
    "graph",
    "hitl_node",
    "merge_web_status",
    "normalize_markdown",
    "plan_questions_node",
    "prepare_node",
    "refined_followup_query",
    "retrieve_vault_node",
    "retrieve_web_node",
    "route_after_followup",
    "route_after_grade",
    "split_sentences",
    "to_reverifiers",
    "to_verifiers",
    "token_coverage",
    "verdicts_by_claim",
    "verify",
    "web_status_for",
    "write_report_node",
]
