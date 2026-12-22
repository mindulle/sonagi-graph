"""DesignCritique 규칙 층 평가기 (GRAPH-48).

설계 원칙:
- subprocess 0 원칙: 외부 린터 바이너리(rg, eslint, node 등)를 호출하지 않고 파이썬 표준 라이브러리만 사용한다.
- 규칙 kind: attribute(기존 후보 dict 속성 검사) | source(신규: path glob + grep/ast/token).
  kind가 없는 기존 룰셋은 attribute로 하위 호환한다.
- 모든 규칙은 checkable_by(grep | ast | token | render | copy | human)를 가진다.
- render 규칙은 후보 dict에 `dom_audit`가 제공되면 결정론적으로 평가하고,
  없거나 해당 지표가 측정되지 않았으면 `not_verified` 배열로 분리 보고한다("검사 못 했으면 발견 아님").
- copy 규칙은 `candidate["copy_text"]` 또는 `dom_audit.entries[].bodyText`를 본다.
  어느 쪽도 없으면 역시 `not_verified`다.
- human 규칙은 실행하지 않고 `not_verified` 배열로 분리 보고한다.
- exceptions(path glob + 면제 이유 + 근거)에 걸리면 발견을 만들지 않는다.
- 심각도 매핑(HIGH/MEDIUM/LOW → blocker/major/minor)은 severity_map.json 데이터에서 읽는다.
- JSX/TSX는 파이썬 표준 라이브러리로 정확히 파싱할 수 없으므로 grep 규칙으로 내리고 주석/메타에 남긴다.
- 점수 필드는 만들지 않는다 (GRAPH-47 계약 유지).
"""

from __future__ import annotations

import ast as py_ast
import json
import math
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

VALID_RULE_KINDS = ("attribute", "source")
VALID_CHECKABLE_BY = ("grep", "ast", "token", "render", "copy", "human")
NON_EXECUTABLE_CHECKERS = ("render", "human")

_FAST_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".next",
    "dist",
    "out",
    "build",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    "playwright-report",
    "test-results",
}

_MAX_SOURCE_BYTES = 512 * 1024

#: `checkable_by: copy` 규칙의 기본 수치 패턴(#160). 룰 JSON이 `patterns`를 주면 그것을 쓴다.
_COPY_STAT_PATTERNS: Tuple[str, ...] = (
    r"\d+(?:\.\d+)?\s*%",
    r"\d{1,3}(?:,\d{3})+",
    r"\d+\s*(?:배|만|명|개사|위)",
    r"(?<!\d)5\.0(?!\d)",
    r"★★★★★",
)
#: 수치를 '측정된 주장'으로 바꾸는 근거 용어. 같은 문장/±40자 안에 있으면 통과.
_COPY_GROUNDING_TERMS: Tuple[str, ...] = (
    "출처",
    "기준",
    "기간",
    "조사",
    "설문",
    "평균",
    "n=",
    "as of",
    "측정",
    "기록",
)
_COPY_GROUNDING_WINDOW = 40
_COPY_MAX_FINDINGS = 10
_COPY_SENTENCE_BOUNDARIES = ".!?。！？\n"

# 프레임워크 스캐폴딩 기본 자산(GRAPH-139).
# Next.js `create-next-app`이 public/에 깔아 두는 스타터 자산은 우리 디자인이
# 아니므로, 룰셋 scope.exclude에 적혀 있지 않아도 항상 검사에서 뺀다.
# (blog-sonagi-space에서 이 5개가 전체 발견의 25%를 차지하던 오탐)
FRAMEWORK_SCAFFOLD_GLOBS: Tuple[str, ...] = (
    "**/public/file.svg",
    "**/public/globe.svg",
    "**/public/next.svg",
    "**/public/vercel.svg",
    "**/public/window.svg",
)


def load_severity_map(rules_dir: Path) -> Dict[str, Any]:
    """severity_map.json을 로드한다. 파일이 없으면 빈 맵과 기본값만 반환한다."""
    path = rules_dir / "severity_map.json"
    if not path.is_file():
        return {"map": {}, "default": "major"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"map": {}, "default": "major"}


def resolve_severity(rule: Dict[str, Any], severity_map: Dict[str, Any]) -> str:
    """규칙의 심각도를 severity_map.json 데이터 기준으로 blocker | major | minor로 매핑한다."""
    mapping = severity_map.get("map") or {}
    default_sev = str(severity_map.get("default") or "major")
    raw = rule.get("jakub_severity") or rule.get("severity")
    if raw is None:
        return default_sev
    key = str(raw)
    if key in mapping:
        return str(mapping[key])
    if key.upper() in mapping:
        return str(mapping[key.upper()])
    if key.lower() in mapping:
        return str(mapping[key.lower()])
    if not mapping and key in ("blocker", "major", "minor"):
        return key
    return default_sev


def normalize_rule_kind(rule: Dict[str, Any]) -> str:
    """kind가 없는 기존 룰은 attribute로 하위 호환한다."""
    kind = rule.get("kind")
    return str(kind) if kind else "attribute"


#: `surface_scope`가 `client-bespoke`인 장르에서만 도는 규칙 표식.
CLIENT_BESPOKE_SCOPE = "client-bespoke"


def resolve_surface_scope(ruleset: Dict[str, Any]) -> str:
    """룰셋의 표면 범위. `scope.surface_scope` 또는 룰셋 최상위 `surface_scope`.

    없으면 `internal`이다 — 기존 룰셋(하우스 내부)은 어떤 규칙도 새로 켜지지 않는다.
    """
    scope = ruleset.get("scope") or {}
    raw = scope.get("surface_scope") or ruleset.get("surface_scope")
    return str(raw or "internal")


def rule_applies_to_scope(rule: Dict[str, Any], surface_scope: str) -> bool:
    """`when_scope`가 있으면 그 표면에서만 규칙을 적용한다(없으면 항상)."""
    required = rule.get("when_scope")
    if not required:
        return True
    if isinstance(required, (list, tuple)):
        return surface_scope in {str(v) for v in required}
    return surface_scope == str(required)


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    norm = pattern.replace("\\", "/").lstrip("./")
    parts: List[str] = []
    i, n = 0, len(norm)
    while i < n:
        ch = norm[i]
        if ch == "*":
            if i + 1 < n and norm[i + 1] == "*":
                if i + 2 < n and norm[i + 2] == "/":
                    parts.append("(?:.*/)?")
                    i += 3
                    continue
                parts.append(".*")
                i += 2
                continue
            parts.append("[^/]*")
            i += 1
        elif ch == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(ch))
            i += 1
    return re.compile("^" + "".join(parts) + "$")


_GLOB_CACHE: Dict[str, re.Pattern[str]] = {}


def matches_glob(rel_path: str, pattern: str) -> bool:
    norm_path = rel_path.replace("\\", "/").lstrip("./")
    regex = _GLOB_CACHE.get(pattern)
    if regex is None:
        regex = _glob_to_regex(pattern)
        _GLOB_CACHE[pattern] = regex
    return bool(regex.match(norm_path))


def matches_any_glob(rel_path: str, patterns: Iterable[str]) -> bool:
    return any(matches_glob(rel_path, p) for p in patterns)


def find_exception_match(
    rel_path: str,
    rule: Dict[str, Any],
    global_excludes: List[str],
) -> Optional[Dict[str, str]]:
    """전역 exclude 또는 규칙의 exceptions(glob + reason + basis)에 걸리면 해당 항목을 반환한다.

    프레임워크 스캐폴딩 자산(FRAMEWORK_SCAFFOLD_GLOBS)은 규칙별 exceptions보다
    먼저 룰셋 전체 기본값으로 제외한다(GRAPH-139).
    """
    for pat in global_excludes:
        if matches_glob(rel_path, pat):
            return {
                "glob": pat,
                "reason": "global_scope_exclude",
                "basis": "ruleset.scope.exclude",
            }
    for pat in FRAMEWORK_SCAFFOLD_GLOBS:
        if matches_glob(rel_path, pat):
            return {
                "glob": pat,
                "reason": "framework_scaffolding_asset",
                "basis": "GRAPH-139 / Next.js create-next-app starters",
            }
    for exc in rule.get("exceptions") or []:
        if not isinstance(exc, dict):
            continue
        pat = exc.get("glob") or exc.get("path_glob")
        if pat and matches_glob(rel_path, str(pat)):
            return {
                "glob": str(pat),
                "reason": str(exc.get("reason", "")),
                "basis": str(exc.get("basis", "")),
            }
    return None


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


def _collect_source_files(candidate: Dict[str, Any]) -> Optional[Dict[str, str]]:
    if isinstance(candidate.get("source_files"), dict):
        return {
            str(k).replace("\\", "/").lstrip("./"): str(v)
            for k, v in candidate["source_files"].items()
        }

    collected: Dict[str, str] = {}
    root_raw = candidate.get("source_dir") or candidate.get("repo_path")
    if root_raw:
        root = Path(str(root_raw))
        if root.is_dir():
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in _FAST_SKIP_DIRS]
                for fname in filenames:
                    fpath = Path(dirpath) / fname
                    try:
                        if fpath.stat().st_size > _MAX_SOURCE_BYTES:
                            continue
                        rel = fpath.relative_to(root).as_posix()
                        collected[rel] = fpath.read_text(
                            encoding="utf-8", errors="ignore"
                        )
                    except OSError:
                        continue
            return collected

    if isinstance(candidate.get("paths"), list):
        for raw_p in candidate["paths"]:
            fpath = Path(str(raw_p))
            if fpath.is_file():
                try:
                    if fpath.stat().st_size <= _MAX_SOURCE_BYTES:
                        collected[fpath.as_posix()] = fpath.read_text(
                            encoding="utf-8", errors="ignore"
                        )
                except OSError:
                    continue
        return collected

    return None


# :hover 규칙의 "내용/상호작용 노출" 속성(GRAPH-139).
# 이 속성들을 바꾸는 hover만 sticky-hover 위험이 있는 노출형 인터랙션으로 본다
# (툴팁·팝오버·아코디언처럼 hover로 내용이 드러나는 컴포넌트).
# 색·배경·테두리 색·text-decoration·opacity·그림자·필터·미세 transform 같은
# "피드백"만 바꾸는 링크/버튼 hover는 터치에서도 무해하므로 예외한다.
_HOVER_DISCLOSURE_PROPS = frozenset(
    {
        "display",
        "visibility",
        "max-height",
        "max-width",
        "height",
        "width",
        "grid-template",
        "grid-template-rows",
        "grid-template-columns",
        "clip-path",
        "content",
        "pointer-events",
    }
)


def _css_block_body(text: str, brace_open: int) -> Optional[str]:
    """`{` 위치에서 시작하는 CSS 블록의 본문을 중괄호 균형으로 잘라 반환한다."""
    if brace_open < 0 or brace_open >= len(text) or text[brace_open] != "{":
        return None
    depth = 0
    for i in range(brace_open, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[brace_open + 1 : i]
    return None


def _hover_block_discloses_content(
    lines: List[str], match_idx: int, max_scan_lines: int = 40
) -> bool:
    """CSS :hover 규칙이 내용/상호작용을 노출하는 속성을 바꾸면 True(=발견)."""
    chunk = "\n".join(lines[match_idx : min(len(lines), match_idx + max_scan_lines)])
    brace_open = chunk.find("{")
    if brace_open == -1:
        return False
    body = _css_block_body(chunk, brace_open)
    if body is None:
        return False
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    for decl in body.split(";"):
        decl = decl.strip()
        if not decl or ":" not in decl:
            continue
        prop = decl.split(":", 1)[0].strip().lower()
        if prop in _HOVER_DISCLOSURE_PROPS:
            return True
    return False


# --- type.allcaps.tracking: 인라인 letterSpacing/letter-spacing 인식 (GRAPH-139) ---

_TRACKING_DECL_RE = re.compile(
    r"letter[\s_-]?[sS]pacing['\"]?\s*:\s*(?P<value>\"[^\"]*\"|'[^']*'|[^;,}\)]+)",
)
_SPREAD_RE = re.compile(r"\.\.\.\s*(?P<name>[A-Za-z_$][\w$]*)")
_STYLE_IDENT_RE = re.compile(r"style\s*=\s*\{\s*(?P<name>[A-Za-z_$][\w$]*)\s*\}")


def _tracking_value_is_positive(raw: str) -> bool:
    """`0.05em`은 True, `0`/`0px`/`normal`/음수는 False. 토큰(var) 참조는 의도로 본다."""
    val = raw.strip().strip("'\"").strip()
    if not val:
        return False
    lowered = val.lower()
    if lowered in ("normal", "initial", "inherit", "unset", "revert"):
        return False
    if lowered.startswith("var(") or lowered.startswith("calc("):
        return True  # 명시적 토큰 참조는 자간을 지정한 것으로 본다
    m = re.match(r"[-+]?(?:\d+\.?\d*|\.\d+)", val)
    if not m:
        return False
    try:
        number = float(m.group(0))
    except ValueError:
        return False
    return number > 0


def _text_has_positive_tracking(text: str) -> bool:
    for match in _TRACKING_DECL_RE.finditer(text):
        if _tracking_value_is_positive(match.group("value")):
            return True
    return False


def _const_object_body(content: str, name: str) -> Optional[str]:
    """`const NAME = {...}` 또는 `const NAME: T = {...}`의 객체 본문을 반환한다."""
    pattern = re.compile(
        r"(?:const|let|var)\s+" + re.escape(name) + r"\s*(?::[^=]+)?=\s*\{"
    )
    match = pattern.search(content)
    if match is None:
        return None
    brace_open = match.end() - 1
    return _css_block_body(content, brace_open)


def _constant_has_tracking(
    content: str, name: str, seen: Optional[set] = None, depth: int = 0
) -> bool:
    """로컬 스타일 상수(스프레드 포함)가 양수 자간을 담고 있는지 확인한다."""
    if depth > 4:
        return False
    seen = seen or set()
    if name in seen:
        return False
    seen.add(name)
    body = _const_object_body(content, name)
    if body is None:
        return False
    if _text_has_positive_tracking(body):
        return True
    for spread in _SPREAD_RE.finditer(body):
        if _constant_has_tracking(content, spread.group("name"), seen, depth + 1):
            return True
    return False


def _jsx_tag_at(text: str, pos: int) -> Optional[str]:
    """`pos`를 포함하는 JSX 여는 태그(`<div ...>`)의 텍스트를 찾는다."""
    search_end = pos
    tag_start = -1
    while search_end > 0:
        candidate = text.rfind("<", 0, search_end)
        if candidate == -1:
            return None
        nxt = text[candidate + 1] if candidate + 1 < len(text) else ""
        if not (nxt.isalpha() or nxt == "/"):
            search_end = candidate
            continue
        tag_start = candidate
        break
    if tag_start == -1:
        return None

    quote = ""
    brace = 0
    paren = 0
    i = tag_start + 1
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == "{":
            brace += 1
        elif ch == "}":
            brace -= 1
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
        elif ch == ">" and brace == 0 and paren == 0:
            if i > 0 and text[i - 1] == "=":  # 화살표 `=>`의 `>`는 태그 끝이 아니다
                i += 1
                continue
            return text[tag_start : i + 1]
        i += 1
    return None


def _jsx_has_positive_tracking(content: str, pos: int) -> bool:
    """JSX 요소가 직접 또는 스프레드 상수로 양수 자간을 지정했는지 확인한다."""
    tag = _jsx_tag_at(content, pos)
    if tag is None:
        return False
    if _text_has_positive_tracking(tag):
        return True
    identifiers = {m.group("name") for m in _SPREAD_RE.finditer(tag)}
    identifiers.update(m.group("name") for m in _STYLE_IDENT_RE.finditer(tag))
    return any(_constant_has_tracking(content, name) for name in identifiers)


# --- ui.icon.hardcoded: 문자열/템플릿 안의 데이터 SVG 면제 (GRAPH-139) ---


def _svg_is_in_string_literal(content: str, pos: int) -> bool:
    """`pos`의 hex 색상이 데이터 문자열(스티커 팔레트/템플릿) 안 SVG에 있으면 True."""
    svg_pos = content.rfind("<svg", 0, pos + 1)
    if svg_pos == -1:
        return False
    # 1) `<svg` 바로 앞이 따옴표면 단일행 문자열 SVG
    j = svg_pos - 1
    while j >= 0 and content[j] in " \t\r\n":
        j -= 1
    if j >= 0 and content[j] in ("'", '"', "`"):
        return True
    # 2) 아직 닫히지 않은 백틱 템플릿 리터럴 안이면 데이터 SVG
    backticks = 0
    k = 0
    while k < svg_pos:
        ch = content[k]
        if ch == "\\":
            k += 2
            continue
        if ch == "`":
            backticks += 1
        k += 1
    return backticks % 2 == 1


def _evaluate_grep_rule(
    rule: Dict[str, Any],
    source_files: Dict[str, str],
    candidate_label: str,
    severity: str,
    global_includes: List[str],
    global_excludes: List[str],
) -> List[Dict[str, str]]:
    pattern_str = rule.get("pattern")
    if not pattern_str:
        return []
    try:
        pattern_re = re.compile(pattern_str)
    except re.error:
        return []

    negate_re = None
    if rule.get("negate"):
        try:
            negate_re = re.compile(str(rule["negate"]))
        except re.error:
            negate_re = None

    line_negate_re = None
    if rule.get("line_negate"):
        try:
            line_negate_re = re.compile(str(rule["line_negate"]))
        except re.error:
            line_negate_re = None

    context_lines = int(rule.get("context_lines") or 0)
    path_globs = rule.get("path_globs") or ["**/*"]
    findings: List[Dict[str, str]] = []
    rule_id = str(rule.get("id", "unknown"))
    fix_msg = str(rule.get("fix", f"{rule_id} 규칙을 충족하도록 수정하세요."))
    skip_positive_tracking = bool(rule.get("skip_if_positive_tracking"))
    skip_string_svg = bool(rule.get("skip_if_string_literal_svg"))
    hover_disclosure_only = bool(rule.get("hover_disclosure_only"))
    # `must_match=True`면 "패턴이 없을 때"가 발견이다(예: AI 시연물 고지 문구 필수).
    must_match = bool(rule.get("must_match"))
    matched_any = False

    for rel_path, content in sorted(source_files.items()):
        if global_includes and not matches_any_glob(rel_path, global_includes):
            continue
        if not matches_any_glob(rel_path, path_globs):
            continue
        if find_exception_match(rel_path, rule, global_excludes) is not None:
            continue
        if negate_re is not None and negate_re.search(content):
            continue

        line_offsets: List[int] = []
        content_offset = 0
        for raw_line in content.splitlines(keepends=True):
            line_offsets.append(content_offset)
            content_offset += len(raw_line)

        lines = content.splitlines()
        for idx, line in enumerate(lines):
            if not pattern_re.search(line):
                continue
            if line_negate_re is not None:
                start = max(0, idx - context_lines)
                end = min(len(lines), idx + context_lines + 1)
                window = "\n".join(lines[start:end])
                if line_negate_re.search(window):
                    continue
            line_start = line_offsets[idx] if idx < len(line_offsets) else 0
            match = pattern_re.search(line)
            match_pos = line_start + (match.start() if match else 0)
            if skip_positive_tracking and _jsx_has_positive_tracking(
                content, match_pos
            ):
                continue
            if skip_string_svg and _svg_is_in_string_literal(content, match_pos):
                continue
            if hover_disclosure_only and not _hover_block_discloses_content(lines, idx):
                continue
            matched_any = True
            if must_match:
                continue
            findings.append(
                {
                    "rule_id": rule_id,
                    "severity": severity,
                    "location": f"{candidate_label}:{rel_path}:{idx + 1}",
                    "fix": fix_msg,
                }
            )

    if must_match and not matched_any:
        findings.append(
            {
                "rule_id": rule_id,
                "severity": severity,
                "location": f"{candidate_label}:{rule.get('location', rule_id)}",
                "fix": fix_msg,
            }
        )
    return findings


#: 도식/일러스트 판별에 쓰는 SVG 도형 태그.
_SVG_SHAPE_TAGS = frozenset(
    {
        "path",
        "circle",
        "ellipse",
        "rect",
        "line",
        "polyline",
        "polygon",
        "text",
        "tspan",
        "use",
        "g",
    }
)


def _viewbox_width(viewbox: str) -> Optional[float]:
    parts = re.split(r"[\s,]+", viewbox.strip())
    if len(parts) != 4:
        return None
    try:
        return float(parts[2])
    except ValueError:
        return None


def _svg_node_is_drawn(attrs: Mapping[str, Optional[str]]) -> bool:
    """칠·선·문자 중 하나라도 실제로 그리는 도형인가(빈 <g>·참조만 제외)."""
    if (attrs.get("href") or attrs.get("xlink:href") or "").strip():
        return True
    for key in ("d", "points", "x", "y", "cx", "cy", "r", "width", "height"):
        if attrs.get(key):
            return True
    return False


class _MarkupScanner(HTMLParser):
    """HTML/SVG 구조 검사용 순수 파이썬 stdlib 파서 (subprocess 0)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: List[Tuple[str, Dict[str, Optional[str]], int]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        line, _col = self.getpos()
        self.tags.append((tag.lower(), {k.lower(): v for k, v in attrs}, line))


# --- Anthropic 시각 안티슬롭 결정론 검사기 (#176) ---

_HEX6_SCAN_RE = re.compile(r"#([0-9a-fA-F]{6})\b")
_CSS_RULE_BLOCK_RE = re.compile(r"([^{}@/]+)\{([^{}]+)\}", re.S)
_CSS_CLASS_SEL_RE = re.compile(r"\.([A-Za-z_-][A-Za-z0-9_-]*)")
_STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.I | re.S)
_UPPERCASE_CSS_RE = re.compile(
    r"(?:text-transform\s*:\s*uppercase|textTransform\s*:\s*['\"]uppercase['\"])",
    re.I,
)
_TAILWIND_WIDE_TRACKING_RE = re.compile(
    r"^(?:tracking-wider|tracking-widest|tracking-\[(?:0\.[0-9]+em|[1-9][0-9]*(?:\.[0-9]+)?px)\])$"
)
_CTA_ARROW_END_RE = re.compile(r"(?:→|->|⟶|➜|➔|↗)\s*$")
_STANDALONE_ZERO_NUM_RE = re.compile(r"^\s*(0[1-9])(?:\s*[./):\-—])?\s*$")
_LEADING_ZERO_NUM_RE = re.compile(r"^\s*(0[1-9])(?:\s*[./):\-—]\s*|\s+)\S")
_STEP_CONTEXT_RE = re.compile(
    r"\b(?:step|steps|process|workflow|how[-_\s]?it[-_\s]?works|timeline|roadmap|onboarding|phase|stage|procedure)\b"
    r"|(?:단계|절차|프로세스|진행\s*과정|진행\s*순서|순서|여정|로드맵)",
    re.I,
)

_EXACT_WARM_CREAM_HEX = frozenset(
    {"#f4f1ea", "#faf7f2", "#f5f2eb", "#f8f5ee", "#f2efe9", "#faf8f5"}
)
_EXACT_TERRACOTTA_HEX = frozenset(
    {"#d97757", "#c96442", "#da7756", "#cc6b49", "#c86446", "#d47252", "#e07a5f"}
)


def _rgb01_to_hsl(rgb: Tuple[float, float, float]) -> Tuple[float, float, float]:
    r, g, b = rgb
    mx, mn = max(r, g, b), min(r, g, b)
    l = (mx + mn) / 2.0
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (2.0 - mx - mn) if l > 0.5 else d / (mx + mn)
    if mx == r:
        h = ((g - b) / d + (6.0 if g < b else 0.0)) * 60.0
    elif mx == g:
        h = ((b - r) / d + 2.0) * 60.0
    else:
        h = ((r - g) / d + 4.0) * 60.0
    return h, s, l


def _is_warm_cream_hex(hex_str: str) -> bool:
    norm = hex_str.strip().lower()
    if norm in _EXACT_WARM_CREAM_HEX:
        return True
    rgb01 = _hex_to_rgb01(norm)
    if rgb01 is None:
        return False
    r, g, b = (int(round(c * 255)) for c in rgb01)
    return (
        r >= 238
        and g >= 232
        and b >= 220
        and r >= g >= b
        and 4 <= (r - b) <= 22
        and (r - g) <= 10
    )


def _is_claude_terracotta_hex(hex_str: str) -> bool:
    norm = hex_str.strip().lower()
    if norm in _EXACT_TERRACOTTA_HEX:
        return True
    rgb01 = _hex_to_rgb01(norm)
    if rgb01 is None:
        return False
    r, g, b = (int(round(c * 255)) for c in rgb01)
    if not (
        185 <= r <= 232
        and 84 <= g <= 140
        and 52 <= b <= 108
        and (r - g) >= 65
        and (g - b) >= 18
    ):
        return False
    h, s, l = _rgb01_to_hsl(rgb01)
    return 8.0 <= h <= 26.0 and 0.45 <= s <= 0.80 and 0.44 <= l <= 0.68


def _collect_eyebrow_css_classes(
    source_files: Mapping[str, str], extra_css: str = ""
) -> set[str]:
    css_chunks: List[str] = []
    for rel_path, text in source_files.items():
        if rel_path.endswith((".css", ".scss")):
            css_chunks.append(text)
    if extra_css:
        css_chunks.append(extra_css)
    classes: set[str] = set()
    for chunk in css_chunks:
        cleaned = re.sub(r"/\*.*?\*/", "", chunk, flags=re.S)
        for match in _CSS_RULE_BLOCK_RE.finditer(cleaned):
            selector, body = match.group(1), match.group(2)
            if _UPPERCASE_CSS_RE.search(body) and _text_has_positive_tracking(body):
                for cls in _CSS_CLASS_SEL_RE.findall(selector):
                    classes.add(cls)
    return classes


def _tag_is_eyebrow_styled(
    attrs: Mapping[str, Optional[str]],
    raw_tag: str,
    eyebrow_classes: set[str],
) -> bool:
    cls_raw = (attrs.get("class") or attrs.get("classname") or "").strip()
    if cls_raw:
        tokens = set(cls_raw.split())
        if tokens & eyebrow_classes:
            return True
        if "uppercase" in tokens and any(
            _TAILWIND_WIDE_TRACKING_RE.match(tok) for tok in tokens
        ):
            return True
    style_text = (attrs.get("style") or "") + " " + raw_tag
    if _UPPERCASE_CSS_RE.search(style_text) and _text_has_positive_tracking(style_text):
        return True
    return False


class _EyebrowScanner(HTMLParser):
    """H2/H3 직전 소형 대문자·넓은 자간 아이브로우 라벨을 카운트한다."""

    _LABEL_TAGS = frozenset({"span", "p", "div", "small", "label", "h4", "h5", "h6"})
    _RESET_TAGS = frozenset(
        {"p", "ul", "ol", "table", "img", "button", "a", "h1", "h2", "h3", "section", "article"}
    )

    def __init__(self, eyebrow_classes: set[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.eyebrow_classes = eyebrow_classes
        self.hits: List[Tuple[int, str]] = []
        self._stack: List[Tuple[str, bool, int, List[str]]] = []
        self._pending_eyebrow: Optional[Tuple[int, str]] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        line, _col = self.getpos()
        attr_map = {k.lower(): v for k, v in attrs}
        raw = self.get_starttag_text() or ""

        if t in ("h2", "h3"):
            if self._pending_eyebrow is not None:
                self.hits.append(self._pending_eyebrow)
                self._pending_eyebrow = None
            self._stack.append((t, False, line, []))
            return

        is_eyebrow = t in self._LABEL_TAGS and _tag_is_eyebrow_styled(
            attr_map, raw, self.eyebrow_classes
        )
        self._stack.append((t, is_eyebrow, line, []))

    def handle_data(self, data: str) -> None:
        if self._stack:
            self._stack[-1][3].append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        while self._stack:
            st_tag, is_eyebrow, line, parts = self._stack.pop()
            text = " ".join("".join(parts).split())
            if st_tag == t:
                if is_eyebrow and text and len(text) <= 60:
                    self._pending_eyebrow = (line, text)
                elif st_tag in self._RESET_TAGS:
                    self._pending_eyebrow = None
                break


class _CtaArrowScanner(HTMLParser):
    """<a>/<button>/<Link> 끝의 장식 화살표(→ / ->)를 수집한다."""

    _CTA_TAGS = frozenset({"a", "button", "link"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hits: List[Tuple[int, str]] = []
        self._active: List[Tuple[str, int, List[str]]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in self._CTA_TAGS:
            line, _col = self.getpos()
            self._active.append((t, line, []))

    def handle_data(self, data: str) -> None:
        for _t, _line, parts in self._active:
            parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        for idx in range(len(self._active) - 1, -1, -1):
            if self._active[idx][0] == t:
                _tag, line, parts = self._active.pop(idx)
                text = " ".join("".join(parts).split())
                if text and _CTA_ARROW_END_RE.search(text):
                    self.hits.append((line, text))
                break


class _UnmotivatedNumberingScanner(HTMLParser):
    """비순차 카드 그리드의 장식용 01/02/03 번호를 검출한다(단계·프로세스·<ol> 면제)."""

    _NUM_LEAF_TAGS = frozenset(
        {"span", "div", "p", "strong", "em", "small", "dt", "h3", "h4"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections: List[Dict[str, Any]] = []
        self._root_scope: Dict[str, Any] = {
            "meta": [],
            "numbers": [],
            "line": 1,
        }
        self._section_stack: List[Dict[str, Any]] = []
        self._ol_depth = 0
        self._text_stack: List[Tuple[str, int, List[str]]] = []

    def _current_scope(self) -> Dict[str, Any]:
        return self._section_stack[-1] if self._section_stack else self._root_scope

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        line, _col = self.getpos()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "ol":
            self._ol_depth += 1

        meta_bits = " ".join(
            val
            for k, val in attr_map.items()
            if k in ("id", "class", "classname", "aria-label", "data-role", "data-section")
            and val
        )

        if t == "section":
            self._section_stack.append(
                {"meta": [meta_bits] if meta_bits else [], "numbers": [], "line": line}
            )
        elif meta_bits:
            self._current_scope()["meta"].append(meta_bits)

        if t in self._NUM_LEAF_TAGS or t in ("h1", "h2"):
            self._text_stack.append((t, line, []))

    def handle_data(self, data: str) -> None:
        if self._text_stack:
            self._text_stack[-1][2].append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "ol" and self._ol_depth > 0:
            self._ol_depth -= 1

        if self._text_stack and self._text_stack[-1][0] == t:
            st_tag, line, parts = self._text_stack.pop()
            text = " ".join("".join(parts).split())
            scope = self._current_scope()
            if st_tag in ("h1", "h2", "h3") and text:
                scope["meta"].append(text)
            if self._ol_depth == 0 and text:
                m = _STANDALONE_ZERO_NUM_RE.match(text)
                if m:
                    scope["numbers"].append((m.group(1), line))
                elif st_tag in ("h3", "h4"):
                    m2 = _LEADING_ZERO_NUM_RE.match(text)
                    if m2:
                        scope["numbers"].append((m2.group(1), line))

        if t == "section" and self._section_stack:
            self.sections.append(self._section_stack.pop())

    def all_scopes(self) -> List[Dict[str, Any]]:
        scopes = list(self.sections)
        scopes.extend(self._section_stack)
        if self._root_scope["numbers"]:
            scopes.append(self._root_scope)
        return scopes


def _evaluate_ast_rule(
    rule: Dict[str, Any],
    source_files: Dict[str, str],
    candidate_label: str,
    severity: str,
    global_includes: List[str],
    global_excludes: List[str],
) -> List[Dict[str, str]]:
    """파이썬 stdlib(html.parser / ast)로 구조 규칙을 평가한다.

    주의: JSX/TSX는 파이썬 표준 라이브러리로 정확히 파싱할 수 없으므로
    해당 규칙은 grep으로 내려서 정의한다.
    """
    ast_check = str(rule.get("ast_check") or "")
    path_globs = rule.get("path_globs") or ["**/*.svg", "**/*.html"]
    rule_id = str(rule.get("id", "unknown"))
    fix_msg = str(rule.get("fix", f"{rule_id} 구조 규칙을 충족하도록 수정하세요."))
    findings: List[Dict[str, str]] = []

    if ast_check in ("eyebrow_overuse", "cta_arrow_overuse", "unmotivated_numbering"):
        min_count = int(rule.get("min_count") or 3)
        matched_markup: List[Tuple[str, str]] = []
        for rel_path, content in sorted(source_files.items()):
            if global_includes and not matches_any_glob(rel_path, global_includes):
                continue
            if not matches_any_glob(rel_path, path_globs):
                continue
            if find_exception_match(rel_path, rule, global_excludes) is not None:
                continue
            matched_markup.append((rel_path, content))

        if ast_check == "eyebrow_overuse":
            base_classes = _collect_eyebrow_css_classes(source_files)
            all_hits: List[Tuple[str, int, str]] = []
            for rel_path, content in matched_markup:
                inline_css = "\n".join(_STYLE_BLOCK_RE.findall(content))
                classes = (
                    base_classes | _collect_eyebrow_css_classes({}, inline_css)
                    if inline_css
                    else base_classes
                )
                scanner = _EyebrowScanner(classes)
                try:
                    scanner.feed(content)
                    scanner.close()
                except Exception:
                    continue
                for line, label in scanner.hits:
                    all_hits.append((rel_path, line, label))
            if len(all_hits) >= min_count:
                first_path, first_line, _ = all_hits[0]
                findings.append(
                    {
                        "rule_id": rule_id,
                        "severity": severity,
                        "location": f"{candidate_label}:{first_path}:{first_line}",
                        "fix": f"{fix_msg} (감지 {len(all_hits)}회 >= {min_count})",
                    }
                )
            return findings

        if ast_check == "cta_arrow_overuse":
            all_hits = []
            for rel_path, content in matched_markup:
                scanner = _CtaArrowScanner()
                try:
                    scanner.feed(content)
                    scanner.close()
                except Exception:
                    continue
                for line, text in scanner.hits:
                    all_hits.append((rel_path, line, text))
            if len(all_hits) >= min_count:
                first_path, first_line, _ = all_hits[0]
                findings.append(
                    {
                        "rule_id": rule_id,
                        "severity": severity,
                        "location": f"{candidate_label}:{first_path}:{first_line}",
                        "fix": f"{fix_msg} (감지 {len(all_hits)}회 >= {min_count})",
                    }
                )
            return findings

        if ast_check == "unmotivated_numbering":
            for rel_path, content in matched_markup:
                scanner = _UnmotivatedNumberingScanner()
                try:
                    scanner.feed(content)
                    scanner.close()
                except Exception:
                    continue
                for scope in scanner.all_scopes():
                    nums = scope["numbers"]
                    distinct = {n for n, _ in nums}
                    if len(distinct) < min_count:
                        continue
                    if not ("01" in distinct and "02" in distinct):
                        continue
                    meta_blob = " ".join(scope["meta"])
                    if _STEP_CONTEXT_RE.search(meta_blob):
                        continue
                    first_line = nums[0][1]
                    findings.append(
                        {
                            "rule_id": rule_id,
                            "severity": severity,
                            "location": f"{candidate_label}:{rel_path}:{first_line}",
                            "fix": (
                                f"{fix_msg} "
                                f"(비순차 섹션 번호 {len(distinct)}개: {', '.join(sorted(distinct)[:5])})"
                            ),
                        }
                    )
            return findings

    for rel_path, content in sorted(source_files.items()):
        if global_includes and not matches_any_glob(rel_path, global_includes):
            continue
        if not matches_any_glob(rel_path, path_globs):
            continue
        if find_exception_match(rel_path, rule, global_excludes) is not None:
            continue

        if rel_path.endswith(".py") and ast_check == "no_subprocess":
            try:
                tree = py_ast.parse(content)
            except SyntaxError:
                continue
            for node in py_ast.walk(tree):
                if isinstance(node, py_ast.Import):
                    for alias in node.names:
                        if alias.name == "subprocess":
                            findings.append(
                                {
                                    "rule_id": rule_id,
                                    "severity": severity,
                                    "location": f"{candidate_label}:{rel_path}:{node.lineno}",
                                    "fix": fix_msg,
                                }
                            )
            continue

        scanner = _MarkupScanner()
        try:
            scanner.feed(content)
            scanner.close()
        except Exception:
            continue

        if ast_check == "svg_missing_viewbox":
            for tag, attrs, line in scanner.tags:
                if tag == "svg" and "viewbox" not in attrs:
                    findings.append(
                        {
                            "rule_id": rule_id,
                            "severity": severity,
                            "location": f"{candidate_label}:{rel_path}:{line}",
                            "fix": fix_msg,
                        }
                    )
        elif ast_check == "svg_hardcoded_hex":
            for tag, attrs, line in scanner.tags:
                if tag in (
                    "svg",
                    "path",
                    "circle",
                    "rect",
                    "polygon",
                    "line",
                    "polyline",
                ):
                    for attr_name in ("fill", "stroke"):
                        val = attrs.get(attr_name) or ""
                        if val.startswith("#"):
                            findings.append(
                                {
                                    "rule_id": rule_id,
                                    "severity": severity,
                                    "location": f"{candidate_label}:{rel_path}:{line}",
                                    "fix": fix_msg,
                                }
                            )
                            break
        elif ast_check == "svg_illustration_oversize":
            # 히어로·사진 슬롯을 대신하는 대형 비도식 일러스트 SVG를 잡는다(#151).
            # viewBox 폭이 threshold 이상이고 도식 신호(작은 노드 수)가 없으면 발견.
            min_width = float(rule.get("min_viewbox_width") or 640)
            max_shapes = int(rule.get("max_diagram_shapes") or 12)
            tags = scanner.tags
            svg_starts = [i for i, (t, _a, _l) in enumerate(tags) if t == "svg"]
            for pos, start in enumerate(svg_starts):
                _tag, attrs, line = tags[start]
                width = _viewbox_width(attrs.get("viewbox") or "")
                if width is None or width < min_width:
                    continue
                stop = svg_starts[pos + 1] if pos + 1 < len(svg_starts) else len(tags)
                shape_count = sum(
                    1
                    for t, a, _l in tags[start:stop]
                    if t in _SVG_SHAPE_TAGS and _svg_node_is_drawn(a)
                )
                if shape_count > max_shapes:
                    findings.append(
                        {
                            "rule_id": rule_id,
                            "severity": severity,
                            "location": f"{candidate_label}:{rel_path}:{line}",
                            "fix": fix_msg,
                        }
                    )
        elif ast_check == "svg_raster_embed":
            for tag, attrs, line in scanner.tags:
                if tag == "image":
                    href = attrs.get("href") or attrs.get("xlink:href") or ""
                    if href:
                        findings.append(
                            {
                                "rule_id": rule_id,
                                "severity": severity,
                                "location": f"{candidate_label}:{rel_path}:{line}",
                                "fix": fix_msg,
                            }
                        )
        elif ast_check == "html_img_missing_alt":
            for tag, attrs, line in scanner.tags:
                if tag == "img" and "alt" not in attrs:
                    findings.append(
                        {
                            "rule_id": rule_id,
                            "severity": severity,
                            "location": f"{candidate_label}:{rel_path}:{line}",
                            "fix": fix_msg,
                        }
                    )
        elif ast_check == "html_viewport_no_scale":
            for tag, attrs, line in scanner.tags:
                if tag == "meta" and (attrs.get("name") or "").lower() == "viewport":
                    cval = (attrs.get("content") or "").lower()
                    if "maximum-scale=1" in cval or "user-scalable=no" in cval:
                        findings.append(
                            {
                                "rule_id": rule_id,
                                "severity": severity,
                                "location": f"{candidate_label}:{rel_path}:{line}",
                                "fix": fix_msg,
                            }
                        )
    return findings


_CSS_VAR_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;}{]+);")
_OKLCH_RE = re.compile(
    r"oklch\(\s*([0-9.]+%?)\s+([0-9.]+)\s+([0-9.]+)(?:deg)?(?:\s*/\s*([0-9.]+%?))?\s*\)"
)
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _hex_to_rgb01(hex_str: str) -> Optional[Tuple[float, float, float]]:
    m = _HEX_RE.match(hex_str.strip())
    if not m:
        return None
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0


def _rel_luminance(rgb: Tuple[float, float, float]) -> float:
    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(
    c1: Tuple[float, float, float], c2: Tuple[float, float, float]
) -> float:
    l1, l2 = _rel_luminance(c1), _rel_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _hue_diff_deg(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 360.0
    return 360.0 - d if d > 180.0 else d


def _evaluate_token_rule(
    rule: Dict[str, Any],
    source_files: Dict[str, str],
    candidate_label: str,
    severity: str,
    global_includes: List[str],
    global_excludes: List[str],
) -> List[Dict[str, str]]:
    """CSS 커스텀 프로퍼티 및 JSON 토큰 파일을 파싱해 결정론적 계산 규칙을 평가한다."""
    token_check = str(rule.get("token_check") or "")
    path_globs = rule.get("path_globs") or ["**/*.css", "**/tokens/**/*.json"]
    rule_id = str(rule.get("id", "unknown"))
    fix_msg = str(rule.get("fix", f"{rule_id} 토큰 규칙을 충족하도록 수정하세요."))
    findings: List[Dict[str, str]] = []

    if token_check == "ai_default_terracotta":
        cream_hits: List[Tuple[str, int, str]] = []
        terracotta_hits: List[Tuple[str, int, str]] = []
        for rel_path, content in sorted(source_files.items()):
            if global_includes and not matches_any_glob(rel_path, global_includes):
                continue
            if not matches_any_glob(rel_path, path_globs):
                continue
            if find_exception_match(rel_path, rule, global_excludes) is not None:
                continue
            for idx, line in enumerate(content.splitlines(), start=1):
                for m in _HEX6_SCAN_RE.finditer(line):
                    hx = f"#{m.group(1).upper()}"
                    if _is_warm_cream_hex(hx):
                        cream_hits.append((rel_path, idx, hx))
                    elif _is_claude_terracotta_hex(hx):
                        terracotta_hits.append((rel_path, idx, hx))
        if cream_hits and terracotta_hits:
            t_path, t_line, t_hex = terracotta_hits[0]
            _c_path, _c_line, c_hex = cream_hits[0]
            findings.append(
                {
                    "rule_id": rule_id,
                    "severity": severity,
                    "location": f"{candidate_label}:{t_path}:{t_line}",
                    "fix": f"{fix_msg} (감지: {c_hex} + {t_hex})",
                }
            )
        return findings

    for rel_path, content in sorted(source_files.items()):
        if global_includes and not matches_any_glob(rel_path, global_includes):
            continue
        if not matches_any_glob(rel_path, path_globs):
            continue
        if find_exception_match(rel_path, rule, global_excludes) is not None:
            continue

        tokens: List[Tuple[str, str, int]] = []
        if rel_path.endswith(".css"):
            for idx, line in enumerate(content.splitlines(), start=1):
                for m in _CSS_VAR_RE.finditer(line):
                    tokens.append((m.group(1), m.group(2).strip(), idx))
        elif rel_path.endswith(".json"):
            try:
                data = json.loads(content)
            except json.JSONDecodeError:
                continue

            def _walk_json(obj: Any, prefix: str = "") -> None:
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        nxt = f"{prefix}.{k}" if prefix else str(k)
                        if isinstance(v, str):
                            tokens.append((nxt, v.strip(), 1))
                        else:
                            _walk_json(v, nxt)

            _walk_json(data)

        if not tokens:
            continue

        if token_check == "oklch_hue_collision":
            accents: List[Tuple[str, float, int]] = []
            statuses: List[Tuple[str, float, int]] = []
            for name, val, line in tokens:
                m = _OKLCH_RE.search(val)
                if not m:
                    continue
                hue = float(m.group(3))
                lname = name.lower()
                if any(k in lname for k in ("accent", "primary", "brand")):
                    accents.append((name, hue, line))
                elif any(
                    k in lname
                    for k in ("error", "danger", "warning", "success", "destructive")
                ):
                    statuses.append((name, hue, line))
            for sname, shue, sline in statuses:
                for aname, ahue, _ in accents:
                    if _hue_diff_deg(shue, ahue) < 15.0:
                        findings.append(
                            {
                                "rule_id": rule_id,
                                "severity": severity,
                                "location": f"{candidate_label}:{rel_path}:{sline}",
                                "fix": f"{sname} hue({shue}°)가 {aname} hue({ahue}°)와 15° 이내로 겹칩니다. {fix_msg}",
                            }
                        )
                        break

        elif token_check == "pure_black_white":
            for name, val, line in tokens:
                lval = val.lower()
                if lval in (
                    "#000",
                    "#000000",
                    "#fff",
                    "#ffffff",
                    "rgb(0, 0, 0)",
                    "rgb(255, 255, 255)",
                ):
                    findings.append(
                        {
                            "rule_id": rule_id,
                            "severity": severity,
                            "location": f"{candidate_label}:{rel_path}:{line}",
                            "fix": f"{name} ({val}): {fix_msg}",
                        }
                    )

        elif token_check == "opacity_text_token":
            for name, val, line in tokens:
                lname = name.lower()
                if not any(k in lname for k in ("text", "fg", "foreground")):
                    continue
                lval = val.lower()
                if "rgba(" in lval or ("oklch(" in lval and "/" in lval):
                    findings.append(
                        {
                            "rule_id": rule_id,
                            "severity": severity,
                            "location": f"{candidate_label}:{rel_path}:{line}",
                            "fix": f"{name} ({val}): {fix_msg}",
                        }
                    )

        elif token_check == "token_contrast_aa":
            hex_map: Dict[str, Tuple[Tuple[float, float, float], int]] = {}
            for name, val, line in tokens:
                rgb = _hex_to_rgb01(val)
                if rgb is not None:
                    hex_map[name.lower()] = (rgb, line)
            fg = (
                hex_map.get("--text")
                or hex_map.get("--foreground")
                or hex_map.get("text")
                or hex_map.get("foreground")
            )
            bg = (
                hex_map.get("--bg")
                or hex_map.get("--background")
                or hex_map.get("bg")
                or hex_map.get("background")
            )
            if fg and bg:
                ratio = _contrast_ratio(fg[0], bg[0])
                if math.isfinite(ratio) and ratio < 4.5:
                    findings.append(
                        {
                            "rule_id": rule_id,
                            "severity": severity,
                            "location": f"{candidate_label}:{rel_path}:{fg[1]}",
                            "fix": f"선언된 전경/배경 토큰 대비비 {ratio:.2f}:1 (< 4.5:1). {fix_msg}",
                        }
                    )

    return findings


_RENDER_RULE_CHECK_ALIASES: Dict[str, str] = {
    "render.zoom.320px_clipping": "zoom_clipping",
    "render.focus.ring_visible": "focus_ring_visible",
    "render.keyboard.reachability": "keyboard_reachability",
    "render.contrast.translucent_bg": "scrim_contrast",
    "render.screenreader.name_role": "screenreader_name_role",
    "render.motion.state_only": "motion_state_only",
    "render.layout.horizontal_overflow": "horizontal_overflow",
    "render.runtime.console_errors": "console_errors",
    "render.media.broken_images": "broken_images",
    "render.fonts.not_ready": "fonts_ready",
    "render.webgl.blank_canvas": "webgl_canvas",
    "render.css.radius_parity": "radius_parity",
    "render.type.korean_keep_all": "korean_keep_all",
    "render.a11y.tap_target_size": "tap_target_size",
    "render.type.micro_text": "micro_text",
    "render.layout.text_overlap": "text_overlap",
    "render.a11y.duplicate_h1": "duplicate_h1",
    "render.content.internal_leak": "internal_leak",
    "render.layout.viewport_clipping": "viewport_clipping",
    "render.i18n.ko_chrome_purity": "ko_chrome_purity",
    "render.scroll.end_state_opacity": "end_state_opacity",
    "render.scroll.stepper_sync": "stepper_sync",
    "render.parity.cross_route": "cross_route_parity",
    "layout.cards.repeated_three_column": "repeated_card_grid",
    "type.korean.measure": "korean_measure",
}

#: render 검사 이름 → `dom_audit.entries[].regions[].kind`. 발견에 `region_id`를
#: 남겨 확대 패치와 결정론 발견을 같은 좌표로 묶는다(#159).
_CHECK_REGION_KINDS: Dict[str, str] = {
    "text_overlap": "text_overlap",
    "scrim_contrast": "scrim_contrast",
    "tap_target_size": "small_target",
    "micro_text": "micro_text",
    "broken_images": "broken_image",
    "viewport_clipping": "clipping",
    "zoom_clipping": "clipping",
}


def _match_region_id(entry: Mapping[str, Any], check_name: str) -> Optional[str]:
    """entry의 `regions`에서 이 검사에 해당하는 첫 region id를 찾는다."""
    kind = _CHECK_REGION_KINDS.get(check_name)
    if not kind:
        return None
    for region in entry.get("regions") or []:
        if not isinstance(region, Mapping):
            continue
        if region.get("kind") != kind:
            continue
        region_id = region.get("id")
        if region_id:
            return str(region_id)
    return None


def _extract_dom_audit(
    candidate: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    raw = candidate.get("dom_audit")
    if not isinstance(raw, dict) or not raw:
        return None, []
    if isinstance(raw.get("entries"), list):
        entries = [e for e in raw["entries"] if isinstance(e, dict)]
        return raw, entries
    return raw, [raw]


def _render_check_metrics(
    entry: Dict[str, Any], check_name: str
) -> Optional[Tuple[bool, str]]:
    """entry 하나에서 `check_name` 지표를 읽는다.

    반환: `None` = 이 항목에서는 측정되지 않음, `(violated, detail)` = 측정됨.
    \"검사 못 했으면 발견 아님\" 원칙에 따라 지표가 없으면 통과로도 실패로도 세지 않는다.
    """
    if check_name == "horizontal_overflow":
        sw, cw = entry.get("scrollWidth"), entry.get("clientWidth")
        if "overflow" not in entry and not (
            isinstance(sw, (int, float)) and isinstance(cw, (int, float))
        ):
            return None
        violated = bool(entry.get("overflow")) or (
            isinstance(sw, (int, float)) and isinstance(cw, (int, float)) and sw > cw
        )
        detail = f" (scrollWidth={sw} > clientWidth={cw})" if violated else ""
        return violated, detail

    if check_name == "console_errors":
        if "consoleErrors" not in entry and "pageErrors" not in entry:
            return None
        errs = list(entry.get("consoleErrors") or []) + list(
            entry.get("pageErrors") or []
        )
        detail = f" ({len(errs)}건: {str(errs[0])[:60]})" if errs else ""
        return bool(errs), detail

    if check_name == "broken_images":
        if "brokenImages" not in entry:
            return None
        broken = entry.get("brokenImages") or []
        return bool(broken), (f" (깨진 이미지 {len(broken)}개)" if broken else "")

    if check_name == "fonts_ready":
        if entry.get("fontsReady") is None:
            return None
        return entry.get("fontsReady") is False, ""

    if check_name == "radius_parity":
        if entry.get("radiusChecked") is False:
            return None
        if "radiusMismatches" not in entry and entry.get("radiusChecked") is None:
            return None
        mismatches = entry.get("radiusMismatches") or []
        return bool(mismatches), (
            f" (불일치 {len(mismatches)}건)" if mismatches else ""
        )

    if check_name == "korean_keep_all":
        if entry.get("koreanWordBreakOk") is None:
            return None
        missing = entry.get("koreanKeepAllMissing") or []
        return entry.get("koreanWordBreakOk") is False, (
            f" (미적용 {len(missing)}건)" if missing else ""
        )

    if check_name == "tap_target_size":
        if not isinstance(entry.get("smallTargetsCount"), int):
            return None
        cnt = int(entry.get("smallTargetsCount"))
        return cnt > 0, (f" (기준 미달 타깃 {cnt}개)" if cnt else "")

    if check_name == "micro_text":
        if not isinstance(entry.get("smallTextCount"), int):
            return None
        cnt = int(entry.get("smallTextCount"))
        return cnt > 0, (f" (<12px 텍스트 {cnt}개)" if cnt else "")

    if check_name == "text_overlap":
        if "overlaps" not in entry:
            return None
        overlaps = entry.get("overlaps") or []
        return bool(overlaps), (f" (겹침 {len(overlaps)}건)" if overlaps else "")

    if check_name == "duplicate_h1":
        if "h1Count" not in entry and "duplicateH1" not in entry:
            return None
        violated = bool(entry.get("duplicateH1")) or int(entry.get("h1Count") or 0) > 1
        return violated, (f" (h1Count={entry.get('h1Count')})" if violated else "")

    if check_name == "internal_leak":
        if "internalLeaks" not in entry:
            return None
        leaks = entry.get("internalLeaks") or []
        detail = ""
        if leaks:
            first = leaks[0]
            match = first.get("match") if isinstance(first, dict) else str(first)
            detail = f" (노출 {len(leaks)}건: {match})"
        return bool(leaks), detail

    if check_name == "viewport_clipping":
        if "clippingDetected" not in entry:
            return None
        violated = bool(entry.get("clippingDetected"))
        return violated, ""

    if check_name == "ko_chrome_purity":
        if entry.get("koChromePurityOk") is None:
            return None
        untranslated = entry.get("koChromeUntranslated") or []
        return entry.get("koChromePurityOk") is False, (
            f" (미번역 크롬 {len(untranslated)}건)" if untranslated else ""
        )

    if check_name == "end_state_opacity":
        if entry.get("endStateHeadingOpacityOk") is None:
            return None
        low = entry.get("lowOpacityHeadings") or []
        return entry.get("endStateHeadingOpacityOk") is False, (
            f" (opacity<0.85 헤딩 {len(low)}개)" if low else ""
        )

    if check_name == "stepper_sync":
        if entry.get("stepperSyncOk") is None:
            return None
        return entry.get("stepperSyncOk") is False, ""

    if check_name == "zoom_clipping":
        if entry.get("narrowViewport") is not True:
            return None
        violated = (
            bool(entry.get("overflow"))
            or bool(entry.get("clippingDetected"))
            or bool(entry.get("overlaps"))
        )
        return violated, ""

    if check_name == "scrim_contrast":
        if entry.get("scrimContrastOk") is None:
            return None
        fails = entry.get("scrimContrastFailures") or []
        return entry.get("scrimContrastOk") is False, (
            f" (대비 미달 {len(fails)}건)" if fails else ""
        )

    if check_name == "focus_ring_visible":
        if entry.get("focusRingVisible") is None:
            return None
        return entry.get("focusRingVisible") is False, ""

    if check_name == "keyboard_reachability":
        if entry.get("keyboardReachable") is None:
            return None
        unreachable = entry.get("keyboardUnreachable") or []
        return entry.get("keyboardReachable") is False, (
            f" (포커스 불가 {len(unreachable)}개)" if unreachable else ""
        )

    if check_name == "screenreader_name_role":
        if entry.get("screenreaderNameRoleOk") is None:
            return None
        missing = entry.get("missingAccessibleNames") or []
        return entry.get("screenreaderNameRoleOk") is False, (
            f" (이름 없음 {len(missing)}개)" if missing else ""
        )

    if check_name == "motion_state_only":
        if "motionStateOnlyViolations" not in entry:
            return None
        violations = entry.get("motionStateOnlyViolations") or []
        return bool(violations), (
            f" (모션 단독 상태 {len(violations)}건)" if violations else ""
        )

    # --- P3-lite 슬롭 지표(#160) -------------------------------------------------
    if check_name == "repeated_card_grid":
        grids = entry.get("repeatedCardGrids")
        if not isinstance(grids, list):
            # 지표가 없으면(null 포함) "검사 못 했으면 발견 아님".
            return None
        return bool(grids), (
            f" (3열 카드 반복 섹션 {len(grids)}개: "
            f"{', '.join(str(g.get('signature') or '') for g in grids[:3] if isinstance(g, dict))})"
            if grids
            else ""
        )

    if check_name == "korean_measure":
        max_chars = entry.get("koreanMaxCharsPerLine")
        max_lines = entry.get("koreanHeadingMaxLines")
        if max_chars is None and max_lines is None:
            return None
        violated = False
        parts: List[str] = []
        if isinstance(max_chars, (int, float)) and max_chars > 34:
            violated = True
            parts.append(f"본문 최대 {round(float(max_chars), 1)}자/줄 > 34")
        if isinstance(max_lines, (int, float)) and max_lines > 3:
            violated = True
            parts.append(f"제목 최대 {int(max_lines)}줄 > 3")
        return violated, (f" ({', '.join(parts)})" if parts else "")

    return None


def _evaluate_render_rule(
    rule: Dict[str, Any],
    dom_audit: Optional[Dict[str, Any]],
    entries: List[Dict[str, Any]],
    candidate_label: str,
    severity: str,
    global_excludes: List[str],
) -> Tuple[List[Dict[str, str]], Optional[Dict[str, str]]]:
    """`checkable_by: render` 규칙을 `candidate["dom_audit"]` 기준으로 결정론 평가한다.

    지표가 있는 항목에서 위반이 하나라도 나오면 발견을 만들고,
    dom_audit 자체가 없거나 이 규칙이 보는 지표가 모든 항목에서 측정되지 않았으면
    not_verified로 분리한다. 측정된 항목이 하나라도 위반 없이 통과하면 발견은 없다.
    """
    rule_id = str(rule.get("id") or rule.get("field") or "unknown")
    fix_msg = str(rule.get("fix", f"{rule_id} 렌더 규칙을 충족하도록 수정하세요."))

    def _unverified(reason: str) -> Dict[str, str]:
        return {
            "rule_id": rule_id,
            "checkable_by": "render",
            "severity": severity,
            "location": f"{candidate_label}:{rule.get('location', rule_id)}",
            "reason": reason,
        }

    if dom_audit is None or not entries:
        return [], _unverified("requires_render_or_human_verification")

    check_name = str(
        rule.get("render_check") or _RENDER_RULE_CHECK_ALIASES.get(rule_id) or ""
    )
    if not check_name:
        return [], _unverified("unsupported_render_check")

    if check_name == "cross_route_parity":
        parity = dom_audit.get("cross_route_parity")
        if not isinstance(parity, dict):
            return [], _unverified("not_measured_in_dom_audit")
        findings: List[Dict[str, str]] = []
        if parity.get("consistent") is False or bool(parity.get("deltas")):
            deltas = parity.get("deltas") or []
            detail = f" (차이 {len(deltas)}건)" if deltas else ""
            findings.append(
                {
                    "rule_id": rule_id,
                    "severity": severity,
                    "location": f"{candidate_label}:cross_route:{rule_id}",
                    "fix": f"{fix_msg}{detail}",
                }
            )
        return findings, None

    if check_name == "webgl_canvas":
        is_webgl = dom_audit.get("profile") == "webgl" or any(
            e.get("profile") == "webgl"
            or e.get("webglCanvasOk") is not None
            or e.get("nonBlank") is not None
            for e in entries
        )
        if not is_webgl:
            return [], _unverified("requires_webgl_profile")
        stddev_min = 8.0
        findings = []
        measured_any = False
        for idx, entry in enumerate(entries):
            stddev = entry.get("screenshotStddev")
            canvas_count = int(entry.get("canvasCount") or 0)
            if entry.get("webglCanvasOk") is None and stddev is None:
                continue
            measured_any = True
            violated = (
                entry.get("webglCanvasOk") is False
                or entry.get("nonBlank") is False
                or canvas_count == 0
                or (isinstance(stddev, (int, float)) and stddev < stddev_min)
            )
            if violated:
                tag = str(entry.get("tag") or entry.get("route") or f"entry_{idx}")
                detail = f" (canvasCount={canvas_count}, stddev={stddev})"
                findings.append(
                    {
                        "rule_id": rule_id,
                        "severity": severity,
                        "location": f"{candidate_label}:{tag}:{rule_id}",
                        "fix": f"{fix_msg}{detail}",
                    }
                )
        if not measured_any:
            return [], _unverified("not_measured_in_dom_audit")
        return findings, None

    findings = []
    measured_any = False
    for idx, entry in enumerate(entries):
        result = _render_check_metrics(entry, check_name)
        if result is None:
            continue
        measured_any = True
        violated, detail = result
        if not violated:
            continue
        tag = str(entry.get("tag") or entry.get("route") or f"entry_{idx}")
        route_path = str(entry.get("route") or tag).lstrip("/")
        if find_exception_match(route_path, rule, global_excludes) is not None:
            continue
        finding: Dict[str, str] = {
            "rule_id": rule_id,
            "severity": severity,
            "location": f"{candidate_label}:{tag}:{rule_id}",
            "fix": f"{fix_msg}{detail}",
        }
        region_id = _match_region_id(entry, check_name)
        if region_id:
            finding["region_id"] = region_id
        findings.append(finding)

    if not measured_any:
        return [], _unverified("not_measured_in_dom_audit")
    return findings, None


def _copy_sentence_window(text: str, start: int, end: int) -> str:
    """매치 주변의 '같은 문장 또는 ±40자' 창을 만든다.

    근거 용어(출처·기간·설문 등)가 이 창 안에 있으면 그 수치는 무근거가 아니다.
    """
    left = start
    while left > 0 and text[left - 1] not in _COPY_SENTENCE_BOUNDARIES:
        left -= 1
    right = end
    while right < len(text) and text[right] not in _COPY_SENTENCE_BOUNDARIES:
        right += 1
    lo = min(left, max(0, start - _COPY_GROUNDING_WINDOW))
    hi = max(right, min(len(text), end + _COPY_GROUNDING_WINDOW))
    return text[lo:hi]


def _candidate_copy_texts(
    candidate: Dict[str, Any], entries: List[Dict[str, Any]]
) -> List[str]:
    """copy 규칙 입력을 고른다.

    우선순위: `candidate["copy_text"]` → `dom_audit.entries[].bodyText`.
    앞의 입력이 있으면 뒤는 보지 않는다(중복 발견 방지).
    """
    raw = candidate.get("copy_text")
    if isinstance(raw, str) and raw.strip():
        return [raw]
    texts: List[str] = []
    seen = set()
    for entry in entries:
        body = entry.get("bodyText")
        if not isinstance(body, str) or not body.strip():
            continue
        if body in seen:
            continue
        seen.add(body)
        texts.append(body)
    return texts


def _evaluate_copy_rule(
    rule: Dict[str, Any],
    candidate: Dict[str, Any],
    entries: List[Dict[str, Any]],
    candidate_label: str,
    severity: str,
) -> Tuple[List[Dict[str, str]], Optional[Dict[str, str]]]:
    """`checkable_by: copy` 규칙을 후보 카피 텍스트에서 결정론적으로 평가한다.

    순수 함수·subprocess 0. 입력이 없으면 발견을 만들지 않고 not_verified로 돌린다.
    """
    rule_id = str(rule.get("id") or rule.get("field") or "unknown")
    fix_msg = str(rule.get("fix", f"{rule_id} 카피 규칙을 충족하도록 수정하세요."))
    location_segment = str(
        rule.get("copy_location") or rule_id.split(".")[-1] or "copy"
    )

    def _unverified(reason: str) -> Dict[str, str]:
        return {
            "rule_id": rule_id,
            "checkable_by": "copy",
            "severity": severity,
            "location": f"{candidate_label}:{rule.get('location', rule_id)}",
            "reason": reason,
        }

    texts = _candidate_copy_texts(candidate, entries)
    if not texts:
        return [], _unverified("no_copy_input")

    patterns = rule.get("patterns") or list(_COPY_STAT_PATTERNS)
    grounding = rule.get("grounding_terms") or list(_COPY_GROUNDING_TERMS)
    grounding_terms = [re.escape(str(t)) for t in grounding if str(t)]
    grounding_re = (
        re.compile("|".join(grounding_terms), re.IGNORECASE)
        if grounding_terms
        else None
    )
    try:
        max_findings = int(rule.get("max_findings") or _COPY_MAX_FINDINGS)
    except (TypeError, ValueError):
        max_findings = _COPY_MAX_FINDINGS

    compiled: List[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(str(pattern)))
        except re.error:
            continue

    findings: List[Dict[str, str]] = []
    counter = 0
    stop = False
    for text in texts:
        for regex in compiled:
            for match in regex.finditer(text):
                if len(findings) >= max_findings:
                    stop = True
                    break
                window = _copy_sentence_window(text, match.start(), match.end())
                if grounding_re is not None and grounding_re.search(window):
                    continue
                counter += 1
                findings.append(
                    {
                        "rule_id": rule_id,
                        "severity": severity,
                        "location": f"{candidate_label}:copy:{location_segment}:{counter}",
                        "fix": f"{fix_msg} (근거 없는 수치: {match.group(0).strip()})",
                    }
                )
            if stop:
                break
        if stop:
            break

    return findings, None


def evaluate_ruleset_for_candidate(
    candidate: Dict[str, Any],
    candidate_label: str,
    ruleset: Dict[str, Any],
    rules_dir: Optional[Path] = None,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """단일 후보에 대해 attribute, source, copy 및 render(dom_audit) 규칙을 평가한다.

    반환: (findings, not_verified)
    - human 규칙은 실행하지 않고 not_verified에 분리한다.
    - copy 규칙은 `candidate["copy_text"]` 또는 `dom_audit.entries[].bodyText`가
      있을 때만 결정론적으로 평가하고, 없으면 not_verified에 분리한다.
    - render 규칙은 `candidate["dom_audit"]`가 있으면 결정론적으로 평가하고,
      없거나 해당 지표가 측정되지 않았으면 not_verified에 분리한다.
    - 검사하지 못한 source 규칙(소스 입력 없음)도 findings에 넣지 않고 not_verified에 분리한다.
    """
    severity_map = (
        load_severity_map(rules_dir) if rules_dir else {"map": {}, "default": "major"}
    )
    scope = ruleset.get("scope") or {}
    global_includes: List[str] = list(scope.get("include") or [])
    global_excludes: List[str] = list(scope.get("exclude") or [])
    surface_scope = resolve_surface_scope(ruleset)

    findings: List[Dict[str, str]] = []
    not_verified: List[Dict[str, str]] = []

    source_files: Optional[Dict[str, str]] = None
    source_checked = False
    dom_audit, dom_entries = _extract_dom_audit(candidate)

    for rule in ruleset.get("rules", []):
        if not isinstance(rule, dict):
            continue
        if not rule_applies_to_scope(rule, surface_scope):
            # `client-bespoke` 전용 규칙은 내부 표면 후보에서는 돌지 않는다.
            continue
        gate = rule.get("required_when_field")
        if isinstance(gate, dict) and candidate.get(str(gate.get("field"))) != gate.get(
            "value"
        ):
            # 예: rights_policy=ai_demo_disclosed일 때만 AI 고지 규칙을 켠다.
            continue
        rule_id = str(rule.get("id") or rule.get("field") or "unknown")
        checkable_by = str(rule.get("checkable_by") or "token")
        severity = resolve_severity(rule, severity_map)
        kind = normalize_rule_kind(rule)

        if checkable_by == "human":
            not_verified.append(
                {
                    "rule_id": rule_id,
                    "checkable_by": checkable_by,
                    "severity": severity,
                    "location": f"{candidate_label}:{rule.get('location', rule_id)}",
                    "reason": "requires_render_or_human_verification",
                }
            )
            continue

        if checkable_by == "render":
            render_findings, unverified_item = _evaluate_render_rule(
                rule,
                dom_audit,
                dom_entries,
                candidate_label,
                severity,
                global_excludes,
            )
            findings.extend(render_findings)
            if unverified_item is not None:
                not_verified.append(unverified_item)
            continue

        if kind == "attribute":
            field = rule.get("field")
            if not field:
                continue
            when_present = bool(rule.get("when_present", True))
            has_field = field in candidate and candidate.get(field) is not None
            if when_present and not has_field:
                continue

            actual = candidate.get(field)
            op = str(rule.get("op", "truthy"))
            expected = rule.get("value")
            if not _eval_rule_op(actual, op, expected):
                findings.append(
                    {
                        "severity": severity,
                        "location": f"{candidate_label}:{rule.get('location', field)}",
                        "fix": str(
                            rule.get("fix", f"{field} 규칙을 충족하도록 수정하세요.")
                        ),
                    }
                )
            continue

        if checkable_by == "copy":
            copy_findings, unverified_item = _evaluate_copy_rule(
                rule,
                candidate,
                dom_entries,
                candidate_label,
                severity,
            )
            findings.extend(copy_findings)
            if unverified_item is not None:
                not_verified.append(unverified_item)
            continue

        if kind == "source":
            if not source_checked:
                source_files = _collect_source_files(candidate)
                source_checked = True
            if source_files is None:
                not_verified.append(
                    {
                        "rule_id": rule_id,
                        "checkable_by": checkable_by,
                        "severity": severity,
                        "location": f"{candidate_label}:{rule.get('location', rule_id)}",
                        "reason": "no_source_input",
                    }
                )
                continue

            if checkable_by == "grep":
                findings.extend(
                    _evaluate_grep_rule(
                        rule,
                        source_files,
                        candidate_label,
                        severity,
                        global_includes,
                        global_excludes,
                    )
                )
            elif checkable_by == "ast":
                findings.extend(
                    _evaluate_ast_rule(
                        rule,
                        source_files,
                        candidate_label,
                        severity,
                        global_includes,
                        global_excludes,
                    )
                )
            elif checkable_by == "token":
                findings.extend(
                    _evaluate_token_rule(
                        rule,
                        source_files,
                        candidate_label,
                        severity,
                        global_includes,
                        global_excludes,
                    )
                )

    return findings, not_verified
