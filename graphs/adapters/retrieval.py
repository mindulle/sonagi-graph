"""retrieval — 검색·볼트·URL 정규화 어댑터 (GRAPH-163 / fact_verification F1).

`entry_pack._searxng`/`_wiki_notes`가 하던 일을 그래프 밖으로 꺼내 한 겹으로
모은다. 새 그래프(`fact_verification`)만 이 어댑터를 쓴다 — `entry_pack`은
건드리지 않는다(회귀 위험 0, 마이그레이션은 별도 PR).

경계 원칙
---------
- 웹 검색은 **HTTP만**(`urllib.request`). 헤드리스 브라우저·CLI 크롤러 없음.
- 볼트 검색은 `graphs/core/exec.py`를 경유해 `rg`를 부르고, `rg`가 없으면
  순수 파이썬 스캔으로 폴백한다. `graphs/**`에서 `subprocess` 직접 호출은
  금지다(`scripts/check_graph_rules.py`).
- 반환은 `Evidence` 모양의 dict다. `fetched_at`은 결정론 실행에서 고정값
  `""`로 둔다 — 같은 입력 2회에 같은 리포트 해시가 나와야 하기 때문이다.

사용::

    from graphs.adapters import retrieval

    items = retrieval.vault_search("CRAG", vault_root=Path("/tmp/wiki"))
    items, status = retrieval.web_search("CRAG 검색 평가자", limit=3)
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from graphs.core import env as core_env
from graphs.core import exec as core_exec

#: 스니펫 상한. Evidence 계약(1,200자)과 같다.
SNIPPET_LIMIT = 1200

#: 추적 파라미터 — 정규 URL 비교에서 제거한다.
TRACKING_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "gclsrc",
        "dclid",
        "msclkid",
        "yclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "_ga",
        "_gl",
        "ref_src",
        "ref_url",
        "spm",
    }
)

_TRACKING_PREFIXES = ("utm_",)
_DEFAULT_PORTS = {"http": 80, "https": 443}


# ---------------------------------------------------------------------------
# URL 정규화
# ---------------------------------------------------------------------------


def _is_tracking_param(key: str) -> bool:
    lowered = key.lower()
    return lowered in TRACKING_PARAMS or any(
        lowered.startswith(prefix) for prefix in _TRACKING_PREFIXES
    )


def _normalize_path(path: str) -> str:
    """연속 슬래시를 하나로, 후행 슬래시를 제거한다(루트는 유지)."""
    cleaned = re.sub(r"/{2,}", "/", path or "/")
    if len(cleaned) > 1 and cleaned.endswith("/"):
        cleaned = cleaned.rstrip("/") or "/"
    return cleaned or "/"


def canonical_url(url: str) -> str:
    """비교 가능한 URL로 정규화한다.

    - scheme·host 소문자화, 기본 포트 제거
    - 추적 파라미터(`utm_*`, `fbclid`, `gclid` …) 제거
    - 쿼리 파라미터 정렬(결정론)
    - fragment 제거
    - 볼트 경로(`file://`·순수 경로)는 경로만 정규화
    """
    raw = (url or "").strip()
    if not raw:
        return ""

    parts = urllib.parse.urlsplit(raw)
    scheme = (parts.scheme or "").lower()

    if scheme in _DEFAULT_PORTS:
        host = (parts.hostname or "").lower()
        if not host:
            return raw
        try:
            port = parts.port
        except ValueError:
            return raw
        if port is not None and _DEFAULT_PORTS.get(scheme) == port:
            port = None
        netloc = host if port is None else f"{host}:{port}"
        if parts.username:
            credentials = parts.username
            if parts.password:
                credentials = f"{credentials}:{parts.password}"
            netloc = f"{credentials}@{netloc}"
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        kept = [(key, value) for key, value in pairs if not _is_tracking_param(key)]
        kept.sort(key=lambda pair: (pair[0], pair[1]))
        query = urllib.parse.urlencode(kept, doseq=True)
        return urllib.parse.urlunsplit(
            (scheme, netloc, _normalize_path(parts.path), query, "")
        )

    if scheme == "file":
        path = urllib.parse.unquote(parts.path)
        return "file://" + _normalize_path(path)

    if not scheme:
        # 볼트의 순수 경로 또는 상대 URL. 조각만 떼고 경로를 정규화한다.
        return _normalize_path(urllib.parse.unquote(parts.path))

    # 알 수 없는 scheme은 fragment만 제거한다.
    return urllib.parse.urlunsplit((scheme, parts.netloc, parts.path, parts.query, ""))


def _evidence_key(item: Dict[str, Any]) -> str:
    normalized = canonical_url(str(item.get("url") or ""))
    if normalized:
        return f"url::{normalized}"
    path = str(item.get("path") or "").strip()
    if path:
        return f"path::{Path(path).resolve().as_posix()}"
    title = str(item.get("title") or "").strip().lower()
    snippet = str(item.get("snippet") or "").strip()
    return f"text::{title}::{snippet[:200]}"


def dedupe_evidence(items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """정규 URL(또는 경로) 기준으로 결정론 중복 제거. 첫 항목만 남긴다."""
    seen: set[str] = set()
    result: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = _evidence_key(item)
        if key in seen:
            continue
        seen.add(key)
        result.append(dict(item))
    return result


def host_of(url: str) -> str:
    """URL의 호스트(소문자). 볼트 경로·빈 URL은 빈 문자열."""
    parts = urllib.parse.urlsplit(canonical_url(url))
    return (parts.hostname or "").lower()


def cap_per_domain(
    items: Sequence[Dict[str, Any]], *, cap: int = 2
) -> List[Dict[str, Any]]:
    """도메인당 최대 `cap`건만 남긴다(순서 보존, 결정론).

    웹 결과가 한 사이트의 목록 페이지로 도배되는 것을 막는다. 호스트가
    비어 있는 항목(볼트 경로 등)은 하나의 버킷으로 묶인다.
    """
    limit = max(0, int(cap))
    seen: Dict[str, int] = {}
    result: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        host = host_of(str(item.get("url") or ""))
        if limit and seen.get(host, 0) >= limit:
            continue
        seen[host] = seen.get(host, 0) + 1
        result.append(dict(item))
    return result


# ---------------------------------------------------------------------------
# Evidence 정규화
# ---------------------------------------------------------------------------


def _clean_snippet(text: str, *, limit: int = SNIPPET_LIMIT) -> str:
    collapsed = re.sub(r"\s+", " ", (text or "")).strip()
    return collapsed[:limit]


def _evidence(
    *,
    kind: str,
    title: str,
    url: str,
    snippet: str,
    claim_id: str = "",
    fetched_at: str = "",
) -> Dict[str, Any]:
    return {
        "claim_id": claim_id,
        "kind": kind,
        "title": (title or "").strip(),
        "url": url,
        "snippet": _clean_snippet(snippet),
        "fetched_at": fetched_at,
    }


def _title_from_text(text: str, fallback: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                return heading
        if stripped:
            break
    return fallback


def _snippet_around(text: str, needle: str, *, limit: int = SNIPPET_LIMIT) -> str:
    lowered = text.lower()
    index = lowered.find(needle.lower()) if needle else -1
    if index < 0:
        return _clean_snippet(text, limit=limit)
    start = max(0, index - limit // 3)
    return _clean_snippet(text[start : start + limit], limit=limit)


# ---------------------------------------------------------------------------
# 볼트 검색 (rg → 순수 파이썬 폴백)
# ---------------------------------------------------------------------------


def _markdown_files(root: Path) -> List[Path]:
    if not root.is_dir():
        return []
    return sorted(
        (path for path in root.rglob("*.md") if path.is_file()),
        key=lambda path: path.as_posix(),
    )


def _python_scan(query: str, root: Path, limit: int) -> List[Path]:
    needle = query.strip().lower()
    if not needle:
        return []
    matches: List[Path] = []
    for path in _markdown_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if needle in text.lower():
            matches.append(path)
            if len(matches) >= limit:
                break
    return matches


def _rg_scan(
    query: str, root: Path, limit: int, *, timeout: int
) -> Optional[List[Path]]:
    """`rg`가 있으면 파일 목록을, 없으면 None을 돌려준다.

    None은 "rg를 쓸 수 없다"는 신호일 뿐 실패가 아니다. 호출자는 파이썬
    폴백으로 넘어간다. `rg`가 있는데 검색 결과가 0건이면 빈 목록이다.
    """
    if core_exec.which("rg", None) is None:
        return None
    try:
        result = core_exec.run(
            ["rg", "-il", "--glob", "*.md", "--", query, str(root)],
            timeout=timeout,
            check=False,
        )
    except (OSError, ValueError):
        return None
    if not result.ok:
        return None
    paths: List[Path] = []
    for line in result.stdout.splitlines():
        candidate = Path(line.strip())
        if candidate.is_file():
            paths.append(candidate)
    return paths[:limit]


def vault_search(
    query: str,
    *,
    vault_root: Optional[Path] = None,
    limit: int = 5,
    timeout: int = 20,
) -> List[Dict[str, Any]]:
    """볼트(마크다운)에서 `query`를 찾아 Evidence 모양으로 돌려준다.

    `vault_root`가 없으면 `core_env.PATHS.wiki_dir`를 쓴다. `rg`가 없거나
    실행할 수 없으면 순수 파이썬 스캔으로 폴백한다. 결과는 경로 기준
    결정론 정렬이며, 같은 입력이면 같은 목록이 나온다.
    """
    root = Path(vault_root) if vault_root is not None else Path(core_env.PATHS.wiki_dir)
    root = root.expanduser()
    effective_limit = max(0, int(limit))
    if effective_limit == 0 or not root.is_dir():
        return []

    paths = _rg_scan(query, root, effective_limit, timeout=timeout)
    if paths is None:
        paths = _python_scan(query, root, effective_limit)

    evidence: List[Dict[str, Any]] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        resolved = path.resolve()
        evidence.append(
            _evidence(
                kind="vault",
                title=_title_from_text(text, resolved.stem),
                url=resolved.as_uri(),
                snippet=_snippet_around(text, query),
            )
        )
    return dedupe_evidence(evidence)


# ---------------------------------------------------------------------------
# 웹 검색 (SearXNG HTTP)
# ---------------------------------------------------------------------------

WEB_STATUS_OK = "ok"
WEB_STATUS_UNAVAILABLE = "unavailable"
WEB_STATUS_DISABLED = "disabled"


def _searxng_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for row in payload.get("results") or []:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "").strip()
        if not url:
            continue
        items.append(
            _evidence(
                kind="web",
                title=str(row.get("title") or url),
                url=url,
                snippet=str(row.get("content") or row.get("snippet") or ""),
            )
        )
    return items


def web_search(
    query: str,
    *,
    searxng_url: Optional[str] = None,
    limit: int = 3,
    timeout: int = 6,
) -> Tuple[List[Dict[str, Any]], str]:
    """SearXNG로 웹을 검색한다. 반환은 `(items, status)`.

    `status`는 실패를 0건으로 위장하지 않는다.

    - `"ok"`          : 호출 성공(결과 0건이어도 ok)
    - `"unavailable"` : 주소는 있으나 연결·파싱 실패
    - `"disabled"`    : 주소가 비어 있음(호출하지 않음)
    """
    base = core_env.PATHS.searxng_url if searxng_url is None else searxng_url
    base = (base or "").strip()
    if not base:
        return [], WEB_STATUS_DISABLED

    endpoint = f"{base.rstrip('/')}/search?" + urllib.parse.urlencode(
        {"q": query, "format": "json"}
    )
    try:
        with urllib.request.urlopen(endpoint, timeout=timeout) as response:  # noqa: S310
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except (OSError, ValueError, json.JSONDecodeError):
        return [], WEB_STATUS_UNAVAILABLE
    if not isinstance(payload, dict):
        return [], WEB_STATUS_UNAVAILABLE

    items = dedupe_evidence(_searxng_items(payload))
    return items[: max(0, int(limit))], WEB_STATUS_OK


__all__ = [
    "WEB_STATUS_DISABLED",
    "WEB_STATUS_OK",
    "WEB_STATUS_UNAVAILABLE",
    "canonical_url",
    "cap_per_domain",
    "dedupe_evidence",
    "host_of",
    "vault_search",
    "web_search",
]
