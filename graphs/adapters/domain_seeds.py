"""domain_seeds — 한국 상업 콘테스트 15개 업종 디자인 토큰·서체·설득 섹션 시드 카탈로그 (#176).

라우드소싱·99designs 최빈 15개 업종에 대해 다음을 결정론적으로 조회·매칭·포맷한다:
- 16개 시맨틱 HEX 컬러 토큰 (모든 전경/배경 쌍 WCAG 2.1 AA >= 4.5:1 검증)
- 100% 상업 무료·재배포 가능 한글/영문 서체 페어링 (SIL OFL 1.1 / Apache 2.0 화이트리스트)
- 3축 디자인 다이얼(variance·motion·density) + 고밀도 업무 표면 glass/blur 자동 충돌 가드
- 업종별 설득 섹션 시퀀스(web_landing + detail_page_kr) 및 2-패스 자가 반박 CONTRACT.md 출력

외부 라이브러리·네트워크·subprocess 의존성 0 (파이썬 표준 라이브러리만 사용).

사용::

    from graphs.adapters import domain_seeds

    seeds = domain_seeds.load_domain_seeds()
    matches = domain_seeds.match_domain_seed("프리미엄 스페셜티 커피 로스터리 원두 상세페이지")
    print(domain_seeds.format_contract_seed_markdown(matches[0]["id"]))

CLI::

    python3 -m graphs.adapters.domain_seeds --query "더마 스킨케어 클린뷰티 상세페이지"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

CONFIG_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "genres" / "domain_seeds_kr.json"
)

#: 기존 상업 장르 정본 4종 (`graphs/config/genres/`).
VALID_PARENT_GENRES: Tuple[str, ...] = (
    "b2b-saas",
    "d2c-commerce",
    "package-print",
    "studio-creative",
)

#: 16개 필수 시맨틱 컬러 토큰 키.
REQUIRED_TOKEN_KEYS: Tuple[str, ...] = (
    "background",
    "surface",
    "surface_subtle",
    "foreground",
    "muted_foreground",
    "primary",
    "on_primary",
    "secondary",
    "on_secondary",
    "accent",
    "on_accent",
    "border",
    "ring",
    "success",
    "warning",
    "destructive",
)

#: WCAG 2.1 AA (>= 4.5:1) 필수 검증 전경/배경 쌍.
CONTRAST_AA_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("foreground", "background"),
    ("foreground", "surface"),
    ("foreground", "surface_subtle"),
    ("muted_foreground", "background"),
    ("muted_foreground", "surface"),
    ("on_primary", "primary"),
    ("on_secondary", "secondary"),
    ("on_accent", "accent"),
)

#: 100% 상업 무료·재배포 가능 폰트 화이트리스트 (SIL OFL 1.1 / Apache 2.0).
COMMERCIAL_FREE_FONTS: Dict[str, str] = {
    "Pretendard Variable": "SIL OFL 1.1",
    "SUIT Variable": "SIL OFL 1.1",
    "Wanted Sans Variable": "SIL OFL 1.1",
    "IBM Plex Sans KR": "SIL OFL 1.1",
    "Noto Sans KR": "SIL OFL 1.1",
    "MaruBuri": "SIL OFL 1.1",
    "Gowun Batang": "SIL OFL 1.1",
    "Noto Serif KR": "SIL OFL 1.1",
    "Instrument Serif": "SIL OFL 1.1",
    "Fraunces": "SIL OFL 1.1",
    "Plus Jakarta Sans": "SIL OFL 1.1",
    "Space Grotesk": "SIL OFL 1.1",
    "Inter": "SIL OFL 1.1",
    "Newsreader": "SIL OFL 1.1",
    "Syne": "SIL OFL 1.1",
    "IBM Plex Sans": "SIL OFL 1.1",
    "Bricolage Grotesque": "SIL OFL 1.1",
    "DM Sans": "SIL OFL 1.1",
    "JetBrains Mono": "SIL OFL 1.1",
    "IBM Plex Mono": "SIL OFL 1.1",
}

#: 금지된 AI 기본 클리셰 팔레트 조합.
BANNED_CLICHE_HEX_PAIRS: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...], str], ...] = (
    (
        ("#F4F1EA", "#FAF7F2"),
        ("#D97757", "#C96442"),
        "Anthropic Claude terracotta default",
    ),
    (
        ("#0B0B0B", "#0A0A0A", "#000000"),
        ("#6366F1", "#8B5CF6", "#A855F7"),
        "Generic AI purple-indigo dark neon",
    ),
)

#: 고밀도 내부/업무 표면 키워드 (감지 시 glass/blur 강제 비활성화).
UTILITY_SURFACE_KEYWORDS: Tuple[str, ...] = (
    "admin",
    "erp",
    "crm",
    "workbench",
    "dashboard",
    "대시보드",
    "관리자",
    "백오피스",
    "어드민",
    "콘솔",
)

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_TOKEN_SPLIT_RE = re.compile(r"[0-9A-Za-z가-힣]+")


class DomainSeedError(RuntimeError):
    """도메인 시드 파일이 없거나 스키마·대비·라이선스 계약을 위반했을 때."""


def hex_to_rgb01(hex_color: str) -> Tuple[float, float, float]:
    """`#RRGGBB` 문자열을 (0..1, 0..1, 0..1) RGB 튜플로 변환한다."""
    raw = str(hex_color).strip()
    if not _HEX_COLOR_RE.match(raw):
        raise DomainSeedError(f"유효한 6자리 HEX 색상이 아니다: {hex_color!r}")
    return (
        int(raw[1:3], 16) / 255.0,
        int(raw[3:5], 16) / 255.0,
        int(raw[5:7], 16) / 255.0,
    )


def relative_luminance(rgb: Tuple[float, float, float]) -> float:
    """WCAG 2.1 상대 휘도."""

    def _linearize(channel: float) -> float:
        return (
            channel / 12.92
            if channel <= 0.03928
            else ((channel + 0.055) / 1.055) ** 2.4
        )

    r, g, b = rgb
    return 0.2126 * _linearize(r) + 0.7152 * _linearize(g) + 0.0722 * _linearize(b)


def contrast_ratio(hex_a: str, hex_b: str) -> float:
    """두 HEX 색상의 WCAG 2.1 명암비(1.0 ~ 21.0)를 계산한다."""
    l1 = relative_luminance(hex_to_rgb01(hex_a))
    l2 = relative_luminance(hex_to_rgb01(hex_b))
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def resolve_dial_conflicts(
    dials: Mapping[str, Any], query: str = ""
) -> Dict[str, Any]:
    """3축 다이얼(variance/motion/density) 충돌을 결정론적으로 해소한다.

    `density >= 7`이거나 업무/관리자 표면 키워드가 감지되면 `glass_blur_allowed`를
    강제로 `False`로 내려 가독성과 시각 안정성을 보호한다.
    """
    resolved = {
        "variance": int(dials.get("variance", 5)),
        "motion": int(dials.get("motion", 3)),
        "density": int(dials.get("density", 5)),
        "glass_blur_allowed": bool(dials.get("glass_blur_allowed", False)),
        "conflict_guard_triggered": False,
        "conflict_guard_note": str(dials.get("conflict_guard_note") or ""),
    }
    lowered_query = (query or "").lower()
    is_utility_surface = any(kw in lowered_query for kw in UTILITY_SURFACE_KEYWORDS)
    if resolved["density"] >= 7 or is_utility_surface:
        if resolved["glass_blur_allowed"] or is_utility_surface:
            resolved["conflict_guard_triggered"] = True
        resolved["glass_blur_allowed"] = False
        if not resolved["conflict_guard_note"]:
            resolved["conflict_guard_note"] = (
                "고밀도/업무 표면 충돌 가드: glassmorphism·backdrop-blur를 비활성화합니다."
            )
    return resolved


def validate_seed(seed: Mapping[str, Any]) -> None:
    """단일 업종 시드의 스키마·대비·폰트 라이선스·안티클리셰 계약을 검증한다."""
    seed_id = str(seed.get("id") or "<unknown>")
    for key in (
        "id",
        "name_ko",
        "parent_genre",
        "keywords",
        "recommended_style_id",
        "dials",
        "tokens",
        "typography",
        "section_sequence",
        "visual_asset_recipe",
        "anti_patterns",
    ):
        if key not in seed:
            raise DomainSeedError(f"{seed_id}: 필수 키 '{key}'가 없다")

    if seed["parent_genre"] not in VALID_PARENT_GENRES:
        raise DomainSeedError(
            f"{seed_id}: parent_genre={seed['parent_genre']!r}가 유효하지 않다"
        )

    style_id = seed["recommended_style_id"]
    if not isinstance(style_id, int) or not (1 <= style_id <= 7):
        raise DomainSeedError(
            f"{seed_id}: recommended_style_id는 1~7 정수여야 한다 ({style_id!r})"
        )

    keywords = seed["keywords"]
    if not isinstance(keywords, list) or len(keywords) < 5:
        raise DomainSeedError(f"{seed_id}: keywords는 5개 이상이어야 한다")

    dials = seed["dials"]
    for dial_key in ("variance", "motion", "density"):
        val = dials.get(dial_key)
        if not isinstance(val, int) or not (1 <= val <= 10):
            raise DomainSeedError(
                f"{seed_id}: dials.{dial_key}는 1~10 정수여야 한다 ({val!r})"
            )
    if dials["density"] >= 7 and dials.get("glass_blur_allowed") is True:
        raise DomainSeedError(
            f"{seed_id}: density >= 7인데 glass_blur_allowed=True 충돌"
        )

    tokens = seed["tokens"]
    if not isinstance(tokens, Mapping):
        raise DomainSeedError(f"{seed_id}: tokens는 객체여야 한다")
    missing_tokens = [k for k in REQUIRED_TOKEN_KEYS if k not in tokens]
    if missing_tokens:
        raise DomainSeedError(
            f"{seed_id}: 필수 토큰 누락: {', '.join(missing_tokens)}"
        )

    upper_values = set()
    for tkey in REQUIRED_TOKEN_KEYS:
        val = str(tokens[tkey]).strip()
        if not _HEX_COLOR_RE.match(val):
            raise DomainSeedError(f"{seed_id}: tokens.{tkey}={val!r} HEX 형식 오류")
        upper_values.add(val.upper())

    for bg_group, accent_group, label in BANNED_CLICHE_HEX_PAIRS:
        if any(c in upper_values for c in bg_group) and any(
            c in upper_values for c in accent_group
        ):
            raise DomainSeedError(f"{seed_id}: 금지 클리셰 팔레트 감지 ({label})")

    for fg_key, bg_key in CONTRAST_AA_PAIRS:
        ratio = contrast_ratio(tokens[fg_key], tokens[bg_key])
        if ratio < 4.5:
            raise DomainSeedError(
                f"{seed_id}: {fg_key}({tokens[fg_key]}) on {bg_key}({tokens[bg_key]}) "
                f"명암비 {ratio:.2f}:1 < 4.5:1 (WCAG AA 미달)"
            )

    typo = seed["typography"]
    for font_key in ("heading_ko", "body_ko", "display_en", "mono"):
        font_name = str(typo.get(font_key) or "").strip()
        if font_name not in COMMERCIAL_FREE_FONTS:
            raise DomainSeedError(
                f"{seed_id}: typography.{font_key}={font_name!r}가 "
                "상업 무료 폰트 화이트리스트에 없다"
            )
    if typo.get("word_break") != "keep-all":
        raise DomainSeedError(f"{seed_id}: typography.word_break는 'keep-all'이어야 한다")

    seq = seed["section_sequence"]
    web_landing = seq.get("web_landing") if isinstance(seq, Mapping) else None
    if not isinstance(web_landing, list) or not (5 <= len(web_landing) <= 7):
        raise DomainSeedError(
            f"{seed_id}: section_sequence.web_landing은 5~7개여야 한다"
        )
    detail_kr = seq.get("detail_page_kr")
    if detail_kr is not None and not isinstance(detail_kr, list):
        raise DomainSeedError(f"{seed_id}: detail_page_kr은 배열이어야 한다")
    if isinstance(detail_kr, list) and detail_kr and not (7 <= len(detail_kr) <= 9):
        raise DomainSeedError(
            f"{seed_id}: detail_page_kr은 비어 있거나 7~9개 블록이어야 한다"
        )

    anti_patterns = seed["anti_patterns"]
    if not isinstance(anti_patterns, list) or len(anti_patterns) < 3:
        raise DomainSeedError(f"{seed_id}: anti_patterns는 3개 이상이어야 한다")


def _load_catalog(path: Optional[Path] = None) -> Dict[str, Any]:
    target = Path(path) if path is not None else CONFIG_PATH
    if not target.is_file():
        raise DomainSeedError(f"도메인 시드 파일이 없다: {target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DomainSeedError(f"도메인 시드 JSON이 깨졌다: {target}: {exc}") from exc
    domains = data.get("domains")
    if not isinstance(domains, list) or not domains:
        raise DomainSeedError(f"도메인 시드 domains 배열이 비었다: {target}")
    seen_ids = set()
    for seed in domains:
        validate_seed(seed)
        sid = seed["id"]
        if sid in seen_ids:
            raise DomainSeedError(f"중복 도메인 id: {sid}")
        seen_ids.add(sid)
    return data


def load_domain_seeds(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """검증된 한국 15개 업종 도메인 시드 목록을 반환한다."""
    return list(_load_catalog(path)["domains"])


def list_domain_seed_ids(path: Optional[Path] = None) -> List[str]:
    """등록된 업종 시드 ID 목록을 순서대로 반환한다."""
    return [seed["id"] for seed in load_domain_seeds(path)]


def get_domain_seed(seed_id: str, path: Optional[Path] = None) -> Dict[str, Any]:
    """ID로 단일 업종 시드를 조회한다."""
    wanted = str(seed_id).strip()
    for seed in load_domain_seeds(path):
        if seed["id"] == wanted:
            return seed
    raise DomainSeedError(
        f"알 수 없는 도메인 시드 '{seed_id}'. 가능: {', '.join(list_domain_seed_ids(path))}"
    )


def _tokenize(text: str) -> List[str]:
    return [tok.lower() for tok in _TOKEN_SPLIT_RE.findall(text or "") if tok]


def _score_seed(
    seed: Mapping[str, Any],
    query_norm: str,
    query_tokens: Sequence[str],
) -> Tuple[float, List[str]]:
    """키워드·토큰 기반 결정론 매칭 점수."""
    score = 0.0
    matched: List[str] = []
    q_token_set = set(query_tokens)

    # 1) 업종 ID 직접 일치
    seed_id = str(seed["id"]).lower()
    if seed_id in query_norm or seed_id.replace("_", " ") in query_norm:
        score += 12.0
        matched.append(seed["id"])

    # 2) 키워드 매칭 (구문 포함 + 토큰 일치)
    for kw in seed.get("keywords") or []:
        kw_str = str(kw).strip()
        kw_low = kw_str.lower()
        if not kw_low:
            continue
        is_ascii = kw_low.isascii()
        if is_ascii and len(kw_low) <= 3:
            # 짧은 영문 약어(ai, b2b, erp, esg, pet 등)는 단어 경계 매칭으로 오탐 방지
            if re.search(rf"(?<![a-z0-9]){re.escape(kw_low)}(?![a-z0-9])", query_norm):
                score += 4.5
                matched.append(kw_str)
            continue
        if len(kw_low) == 1:
            # 1글자 한글 키워드(티, 차, 향, 빵, 펫 등)는 단독 어절 일치만 인정해 부분 문자열 오탐 방지
            if kw_low in q_token_set:
                score += 4.0
                matched.append(kw_str)
            continue
        if kw_low in query_norm:
            # 한글·영문 키워드 길이 가중 (구체 구문 우대)
            score += 4.0 + min(len(kw_low), 12) * 0.25
            matched.append(kw_str)
            continue
        kw_tokens = _tokenize(kw_low)
        if kw_tokens and all(tok in q_token_set for tok in kw_tokens):
            score += 3.5
            matched.append(kw_str)

    # 3) 업종 한글명·상위 장르 보조 매칭
    name_tokens = _tokenize(str(seed.get("name_ko") or ""))
    for tok in name_tokens:
        if len(tok) >= 2 and tok in query_norm:
            score += 1.5
            if tok not in matched:
                matched.append(tok)

    parent_genre = str(seed.get("parent_genre") or "").lower()
    if parent_genre and parent_genre in query_norm:
        score += 2.0
        if parent_genre not in matched:
            matched.append(parent_genre)

    # 4) 한국형 장문 상세페이지 신호 가중
    if seed["id"] == "ecommerce_longform_detail" and any(
        term in query_norm for term in ("860px", "1920px", "와디즈", "초장문", "크라우드펀딩")
    ):
        score += 4.0

    # 5) 평면 패키지·칼선 신호 가중
    if seed["id"] == "package_label_flat_print" and any(
        term in query_norm for term in ("칼선", "전개도", "도련", "cmyk", "dieline", "단상자")
    ):
        score += 4.5

    return round(score, 3), matched


def match_domain_seed(
    query_or_brief: str,
    top_k: int = 3,
    path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """브리프·키워드에서 가장 적합한 업종 시드 top_k개를 결정론적으로 반환한다."""
    if top_k < 1:
        return []
    seeds = load_domain_seeds(path)
    query_norm = (query_or_brief or "").strip().lower()
    query_tokens = _tokenize(query_norm)

    scored: List[Tuple[float, int, Dict[str, Any], List[str]]] = []
    for idx, seed in enumerate(seeds):
        score, matched = _score_seed(seed, query_norm, query_tokens)
        scored.append((score, idx, seed, matched))

    scored.sort(key=lambda item: (-item[0], item[1]))
    results: List[Dict[str, Any]] = []
    for score, _idx, seed, matched in scored[:top_k]:
        dials = resolve_dial_conflicts(seed["dials"], query_or_brief)
        results.append(
            {
                "id": seed["id"],
                "name_ko": seed["name_ko"],
                "parent_genre": seed["parent_genre"],
                "recommended_style_id": seed["recommended_style_id"],
                "score": score,
                "matched_keywords": matched,
                "resolved_dials": dials,
                "seed": seed,
            }
        )
    return results


def format_contract_seed_markdown(
    seed_id: str,
    *,
    query: str = "",
    path: Optional[Path] = None,
) -> str:
    """`CONTRACT.md`에 그대로 붙여 넣을 수 있는 토큰·서체·섹션·2-패스 자가 반박 블록을 생성한다."""
    catalog = _load_catalog(path)
    style_catalog = catalog.get("style_catalog") or {}
    seed = get_domain_seed(seed_id, path)
    dials = resolve_dial_conflicts(seed["dials"], query)
    style_name = style_catalog.get(
        str(seed["recommended_style_id"]), f"Style #{seed['recommended_style_id']}"
    )
    tokens = seed["tokens"]
    typo = seed["typography"]
    seq = seed["section_sequence"]
    visual = seed["visual_asset_recipe"]

    css_vars = "\n".join(
        f"  --color-{k.replace('_', '-')}: {tokens[k]};" for k in REQUIRED_TOKEN_KEYS
    )
    contrast_lines = "\n".join(
        f"- `{fg}` ({tokens[fg]}) on `{bg}` ({tokens[bg]}): **{contrast_ratio(tokens[fg], tokens[bg]):.2f}:1** (WCAG AA PASS)"
        for fg, bg in CONTRAST_AA_PAIRS
    )
    web_sections = "\n".join(
        f"{i}. **{s['slot']}** ({s['role']}): {s['content_recipe']}"
        for i, s in enumerate(seq["web_landing"], start=1)
    )
    detail_blocks = seq.get("detail_page_kr") or []
    detail_md = ""
    if detail_blocks:
        detail_lines = "\n".join(
            f"{i}. **{s['slot']}** ({s['role']}): {s['content_recipe']}"
            for i, s in enumerate(detail_blocks, start=1)
        )
        detail_md = f"\n### 한국형 장문 상세페이지 시퀀스 (`detail_page_kr`)\n{detail_lines}\n"

    anti_lines = "\n".join(f"- {item}" for item in seed["anti_patterns"])

    return f"""## Domain Seed Contract — `{seed['id']}` ({seed['name_ko']})

- **Parent Genre**: `{seed['parent_genre']}`
- **Surface Scope**: `client-bespoke` · `svg_scope: diagrams_and_icons_only`
- **Recommended Style**: `#{seed['recommended_style_id']} {style_name}`
- **Design Dials**: `variance={dials['variance']}/10` · `motion={dials['motion']}/10` · `density={dials['density']}/10` · `glass_blur_allowed={str(dials['glass_blur_allowed']).lower()}`
  - *Conflict Guard*: {dials['conflict_guard_note']}

### 1. Semantic Color Tokens (16 HEX, WCAG 2.1 AA Verified)
```css
:root {{
{css_vars}
}}
```

{contrast_lines}

### 2. Commercial-Free Typography Stack ({typo['license']})
- **Heading (KO)**: `{typo['heading_ko']}` · **Body (KO)**: `{typo['body_ko']}`
- **Display (EN)**: `{typo['display_en']}` · **Mono**: `{typo['mono']}`
```css
:root {{
  --font-heading: {typo['font_family_heading']};
  --font-body: {typo['font_family_body']};
  --font-mono: {typo['font_family_mono']};
  --heading-line-height: {typo['heading_line_height']};
  --heading-tracking: {typo['heading_tracking']};
  --body-line-height: {typo['body_line_height']};
}}
body, h1, h2, h3, p {{ word-break: {typo['word_break']}; }}
```

### 3. Persuasive Section Blueprint (`web_landing`)
{web_sections}
{detail_md}
### 4. Visual Asset Recipe & Industry Anti-Patterns
- **Primary Visual**: {visual['primary_source']}
- **Hybrid Preset**: `{visual['hybrid_preset']}`
- **Craft CLI**: {visual['craft_cli']}
- **Photography Tone**: {visual['photography_tone']}

**피해야 할 업종 안티패턴:**
{anti_lines}

### 5. Mandatory 2-Pass Self-Rebuttal (`CONTRACT.md` 구현 전 필수 5줄)
1. **Pass 1 고유성 점검**: 이 팔레트·레이아웃·서체 조합은 비슷한 다른 의뢰에도 그대로 나올 AI 기본값이 아닌가? → *(근거 기입)*
2. **Pass 2 의도적 이탈 1건**: 업종 시드 기본값에서 이 의뢰의 실제 물성·차별점에 맞춰 무엇을 왜 바꿨는가? → *(변경점과 이유 기입)*
3. **대담함 단일 포인트 (Chanel Rule)**: 시선을 잡는 대담한 요소 1곳만 남기고 나머지 장식(아이브로우·화살표·불필요한 01/02/03 번호·중복 카드)은 덜어냈는가? → *(확인)*
4. **시각 클리셰 차단 확인**: `#F4F1EA`+`#D97757` 테라코타 기본 톤, `#0B0B0B`+보라/인디고 네온, 3열 아이콘 카드 반복, 근거 없는 `%` 수치가 0건인가? → *(확인)*
5. **권리·표면 분리 확인**: `client-bespoke` 표면에서 하우스 토큰(`--mds-*`)·연락처·외부 링크가 없고, AI 사용 여부(`client_assets_only` vs `ai_demo_disclosed`)가 브리프와 일치하는가? → *(확인)*
"""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="한국 상업 콘테스트 15개 업종 디자인 시드 조회 CLI (#176)"
    )
    parser.add_argument(
        "--query",
        default="",
        help="의뢰 브리프 또는 업종 키워드 (예: '스페셜티 커피 로스터리 상세페이지')",
    )
    parser.add_argument(
        "--seed",
        default="",
        help="특정 도메인 시드 ID를 직접 지정해 CONTRACT.md 블록 출력",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=3,
        help="--query 매칭 상위 결과 개수 (기본 3)",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="출력 형식 (markdown | json)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="등록된 15개 업종 ID와 한글명 목록 출력",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.list:
        seeds = load_domain_seeds()
        if args.format == "json":
            print(
                json.dumps(
                    [
                        {
                            "id": s["id"],
                            "name_ko": s["name_ko"],
                            "parent_genre": s["parent_genre"],
                            "recommended_style_id": s["recommended_style_id"],
                        }
                        for s in seeds
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            for s in seeds:
                print(
                    f"- {s['id']} ({s['parent_genre']}, style #{s['recommended_style_id']}): {s['name_ko']}"
                )
        return 0

    if args.seed:
        if args.format == "json":
            print(json.dumps(get_domain_seed(args.seed), ensure_ascii=False, indent=2))
        else:
            print(format_contract_seed_markdown(args.seed, query=args.query))
        return 0

    if args.query:
        matches = match_domain_seed(args.query, top_k=args.top_k)
        if args.format == "json":
            print(json.dumps(matches, ensure_ascii=False, indent=2))
        else:
            print(f"# Domain Seed Matches for: {args.query}\n")
            for rank, item in enumerate(matches, start=1):
                kws = ", ".join(item["matched_keywords"][:6]) or "(fallback)"
                print(
                    f"{rank}. `{item['id']}` — {item['name_ko']} "
                    f"(genre=`{item['parent_genre']}`, style=#{item['recommended_style_id']}, "
                    f"score={item['score']}, matched=[{kws}])"
                )
            if matches:
                print("\n---\n")
                print(
                    format_contract_seed_markdown(matches[0]["id"], query=args.query)
                )
        return 0

    parser.print_help(sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
