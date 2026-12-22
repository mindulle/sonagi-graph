"""한국 15개 업종 도메인 시드 DB + Anthropic 시각 안티슬롭 경고 4종 + SOP 회귀 테스트 (#176)."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

import graphs.design_critique_graph as critique_graph
from graphs.adapters import domain_seeds, genres
from graphs.design_critique_rules import (
    _is_claude_terracotta_hex,
    _is_warm_cream_hex,
    evaluate_ruleset_for_candidate,
    load_severity_map,
    resolve_severity,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
RULES_DIR = Path(critique_graph.DEFAULT_CONFIG_DIR) / "rules"

EXPECTED_15_DOMAIN_IDS = (
    "b2b_saas_ai",
    "fintech_legal_tax",
    "medical_clinic_wellness",
    "beauty_derma_cosmetics",
    "specialty_fnb_coffee",
    "health_food_supplement",
    "local_brand_craft_goods",
    "education_edtech_academy",
    "architecture_interior_space",
    "fashion_apparel_editorial",
    "pet_care_lifestyle",
    "industrial_manufacturing_esg",
    "cultural_exhibition_publishing",
    "ecommerce_longform_detail",
    "package_label_flat_print",
)

ANTHROPIC_SLOP_RULE_IDS = {
    "palette.cliche.ai_default_terracotta",
    "chrome.eyebrow.overuse",
    "chrome.cta_arrow.overuse",
    "chrome.unmotivated_numbering",
}


# ---------------------------------------------------------------------------
# 1. Korean 15-Domain Seed Catalog & Schema Verification
# ---------------------------------------------------------------------------


def test_exactly_15_korean_domains_present_and_valid():
    seeds = domain_seeds.load_domain_seeds()
    assert len(seeds) == 15
    assert tuple(s["id"] for s in seeds) == EXPECTED_15_DOMAIN_IDS

    known_genres = set(genres.list_recipes())
    for seed in seeds:
        assert seed["parent_genre"] in known_genres
        assert 1 <= seed["recommended_style_id"] <= 7
        assert len(seed["keywords"]) >= 10
        # 한국어 + 영문 키워드 모두 포함
        assert any(not kw.isascii() for kw in seed["keywords"]), seed["id"]
        assert any(kw.isascii() for kw in seed["keywords"]), seed["id"]
        assert len(seed["anti_patterns"]) >= 3
        assert 5 <= len(seed["section_sequence"]["web_landing"]) <= 7
        detail = seed["section_sequence"].get("detail_page_kr") or []
        if detail:
            assert 7 <= len(detail) <= 9


def test_all_15_domains_pass_wcag_aa_contrast_across_all_pairs():
    seeds = domain_seeds.load_domain_seeds()
    for seed in seeds:
        tokens = seed["tokens"]
        assert set(tokens.keys()) == set(domain_seeds.REQUIRED_TOKEN_KEYS)
        for fg_key, bg_key in domain_seeds.CONTRAST_AA_PAIRS:
            ratio = domain_seeds.contrast_ratio(tokens[fg_key], tokens[bg_key])
            assert ratio >= 4.5, (
                f"{seed['id']}: {fg_key}({tokens[fg_key]}) on {bg_key}({tokens[bg_key]}) "
                f"= {ratio:.2f}:1 < 4.5:1"
            )


def test_zero_banned_cliche_palettes_and_distinct_identities():
    seeds = domain_seeds.load_domain_seeds()
    primary_accent_pairs = set()

    for seed in seeds:
        tokens = seed["tokens"]
        hex_values = {v.upper() for v in tokens.values()}

        # 순수 흑/백(#000000/#FFFFFF) 배제
        assert "#000000" not in hex_values, seed["id"]
        assert "#FFFFFF" not in hex_values, seed["id"]

        # Anthropic Claude 기본 테라코타(#F4F1EA/#FAF7F2 + #D97757/#C96442 계열) 0건
        has_cream = any(_is_warm_cream_hex(v) for v in hex_values)
        has_terracotta = any(_is_claude_terracotta_hex(v) for v in hex_values)
        assert not (has_cream and has_terracotta), (
            f"{seed['id']} triggered Claude terracotta cliché guard"
        )

        # AI 다크 보라/인디고 네온(#0B0B0B + #6366F1/#8B5CF6/#A855F7) 0건
        assert not (
            bool(hex_values & {"#0B0B0B", "#0A0A0A"})
            and bool(hex_values & {"#6366F1", "#8B5CF6", "#A855F7"})
        ), seed["id"]

        primary_accent_pairs.add((tokens["primary"].upper(), tokens["accent"].upper()))

    # 15개 업종 모두 고유한 primary+accent 정체성
    assert len(primary_accent_pairs) == 15


def test_commercial_free_font_whitelist_and_korean_typography_rules():
    seeds = domain_seeds.load_domain_seeds()
    for seed in seeds:
        typo = seed["typography"]
        for key in ("heading_ko", "body_ko", "display_en", "mono"):
            assert typo[key] in domain_seeds.COMMERCIAL_FREE_FONTS, (
                f"{seed['id']}.{key}={typo[key]!r} not in OFL/Apache whitelist"
            )
        assert typo["word_break"] == "keep-all"
        assert 1.1 <= float(typo["heading_line_height"]) <= 1.4
        assert 1.5 <= float(typo["body_line_height"]) <= 1.85
        assert typo["font_family_heading"].strip()
        assert typo["font_family_body"].strip()
        assert typo["font_family_mono"].strip()


def test_dial_conflict_guard_disables_glass_on_high_density_and_utility():
    for seed in domain_seeds.load_domain_seeds():
        dials = seed["dials"]
        assert 1 <= dials["variance"] <= 10
        assert 1 <= dials["motion"] <= 10
        assert 1 <= dials["density"] <= 10
        if dials["density"] >= 7:
            assert dials["glass_blur_allowed"] is False

    # 고밀도 또는 admin/대시보드 쿼리 시 glass_blur 강제 해제
    beauty = domain_seeds.get_domain_seed("beauty_derma_cosmetics")
    assert beauty["dials"]["glass_blur_allowed"] is True
    guarded = domain_seeds.resolve_dial_conflicts(
        beauty["dials"], query="뷰티 브랜드 관리자 대시보드 ERP"
    )
    assert guarded["glass_blur_allowed"] is False
    assert guarded["conflict_guard_triggered"] is True


def test_validate_seed_rejects_broken_contrast_cliche_and_restricted_font():
    base = copy.deepcopy(domain_seeds.get_domain_seed("b2b_saas_ai"))

    bad_contrast = copy.deepcopy(base)
    bad_contrast["tokens"]["foreground"] = "#B8C0CC"
    with pytest.raises(domain_seeds.DomainSeedError, match="WCAG AA"):
        domain_seeds.validate_seed(bad_contrast)

    bad_cliche = copy.deepcopy(base)
    bad_cliche["tokens"]["background"] = "#F4F1EA"
    bad_cliche["tokens"]["accent"] = "#D97757"
    bad_cliche["tokens"]["on_accent"] = "#1A120E"
    with pytest.raises(domain_seeds.DomainSeedError, match="클리셰"):
        domain_seeds.validate_seed(bad_cliche)

    bad_font = copy.deepcopy(base)
    bad_font["typography"]["heading_ko"] = "Apple SD Gothic Neo"
    with pytest.raises(domain_seeds.DomainSeedError, match="상업 무료 폰트"):
        domain_seeds.validate_seed(bad_font)

    bad_dial = copy.deepcopy(base)
    bad_dial["dials"]["density"] = 8
    bad_dial["dials"]["glass_blur_allowed"] = True
    with pytest.raises(domain_seeds.DomainSeedError, match="glass_blur_allowed"):
        domain_seeds.validate_seed(bad_dial)


# ---------------------------------------------------------------------------
# 2. Deterministic Query Matching, Markdown Formatter & CLI
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected_top_id"),
    [
        ("B2B SaaS AI 워크플로 자동화 운영 플랫폼 대시보드", "b2b_saas_ai"),
        ("법인 세무사 법률 회계 자산관리 핀테크 웹", "fintech_legal_tax"),
        ("심리상담센터 한의원 프라이빗 치과 클리닉 웹", "medical_clinic_wellness"),
        ("비건 더마 코스메틱 수분 세럼 클린뷰티 브랜드", "beauty_derma_cosmetics"),
        ("스페셜티 커피 로스터리 원두 베이커리 디저트", "specialty_fnb_coffee"),
        ("건강기능식품 프로틴 유산균 이너뷰티 영양제", "health_food_supplement"),
        ("로컬 전통주 도자기 수공예 라이프스타일 리빙 굿즈", "local_brand_craft_goods"),
        ("직무 코딩 부트캠프 에듀테크 온라인 커리큘럼 학원", "education_edtech_academy"),
        ("건축사무소 인테리어 스테이 숙박 공간 브랜딩", "architecture_interior_space"),
        ("컨템포러리 패션 아이웨어 주얼리 26AW 룩북", "fashion_apparel_editorial"),
        ("반려견 반려묘 프리미엄 펫푸드 동물병원 케어", "pet_care_lifestyle"),
        ("반도체 제조 로보틱스 모빌리티 ESG 친환경 기업 웹", "industrial_manufacturing_esg"),
        ("미술관 기획 전시회 출판 페스티벌 브랜드 캠페인", "cultural_exhibition_publishing"),
        ("와디즈 크라우드펀딩 860px 초장문 설득 상세페이지", "ecommerce_longform_detail"),
        ("화장품 단상자 파우치 보틀 라벨 칼선 전개도 CMYK 인쇄", "package_label_flat_print"),
    ],
)
def test_match_domain_seed_top1_accuracy_for_all_15_domains(query, expected_top_id):
    matches = domain_seeds.match_domain_seed(query, top_k=3)
    assert len(matches) == 3
    assert matches[0]["id"] == expected_top_id
    assert matches[0]["score"] > 0
    # 결정론 확인: 동일 입력 2회 호출 시 바이트 동일 결과
    assert matches == domain_seeds.match_domain_seed(query, top_k=3)


def test_single_char_korean_keyword_does_not_false_match_substring():
    matches = domain_seeds.match_domain_seed("스페셜티 커피 로스터리", top_k=1)
    assert matches[0]["id"] == "specialty_fnb_coffee"
    # '티'가 '스페셜티' 내부 부분 문자열로 오탐되지 않아야 한다.
    assert "티" not in matches[0]["matched_keywords"]


def test_format_contract_seed_markdown_includes_tokens_fonts_and_rebuttal():
    md = domain_seeds.format_contract_seed_markdown("specialty_fnb_coffee")
    assert "Domain Seed Contract — `specialty_fnb_coffee`" in md
    assert "--color-background: #F4F3EC;" in md
    assert "--color-primary: #382318;" in md
    assert "word-break: keep-all;" in md
    assert "MaruBuri" in md
    assert "Mandatory 2-Pass Self-Rebuttal" in md
    assert "Pass 1 고유성 점검" in md
    assert "Pass 2 의도적 이탈 1건" in md
    assert "Chanel Rule" in md
    assert "detail_page_kr" in md


def test_domain_seeds_cli_invocation(capsys):
    rc = domain_seeds.main(["--list", "--format", "json"])
    assert rc == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 15

    rc = domain_seeds.main(["--query", "더마 스킨케어 세럼", "--format", "json", "--top-k", "2"])
    assert rc == 0
    queried = json.loads(capsys.readouterr().out)
    assert len(queried) == 2
    assert queried[0]["id"] == "beauty_derma_cosmetics"

    # 실제 모듈 CLI 실행 (`python3 -m graphs.adapters.domain_seeds`) 경고 없이 종료 0
    proc = subprocess.run(
        [sys.executable, "-m", "graphs.adapters.domain_seeds", "--query", "스페셜티 커피"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "specialty_fnb_coffee" in proc.stdout
    assert "RuntimeWarning" not in proc.stderr


# ---------------------------------------------------------------------------
# 3. Anthropic Anti-Slop Advisory Rules (slop.json + Evaluator)
# ---------------------------------------------------------------------------


def _eval_with_scope(candidate: dict, surface_scope: str = "client-bespoke"):
    ruleset = critique_graph.load_ruleset(
        "landing", RULES_DIR, surface_scope=surface_scope
    )
    return evaluate_ruleset_for_candidate(
        candidate, "candidate_a", ruleset, rules_dir=RULES_DIR
    )


def _hits_for(findings: list, rule_id: str) -> list:
    return [f for f in findings if f.get("rule_id") == rule_id]


def test_slop_json_contains_4_anthropic_warning_rules_without_blocker():
    slop = json.loads((RULES_DIR / "slop.json").read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in slop["rules"]}
    assert ANTHROPIC_SLOP_RULE_IDS <= set(by_id.keys())

    sev_map = load_severity_map(RULES_DIR)
    for rid in ANTHROPIC_SLOP_RULE_IDS:
        rule = by_id[rid]
        assert rule.get("severity") == "warning"
        assert resolve_severity(rule, sev_map) == "minor"
        assert resolve_severity(rule, sev_map) != "blocker"


def test_terracotta_cliche_warns_only_on_client_bespoke_surface():
    leaky_terracotta = {
        "id": "A",
        "source_files": {
            "app/tokens.css": ":root { --bg: #F4F1EA; --accent: #D97757; --ink: #1C1917; }",
            "app/page.html": "<main><h1>Brand</h1></main>",
        },
    }
    # client-bespoke 표면에서는 경고 발생 (비블로커 minor)
    findings, _ = _eval_with_scope(leaky_terracotta, surface_scope="client-bespoke")
    hits = _hits_for(findings, "palette.cliche.ai_default_terracotta")
    assert len(hits) == 1
    assert hits[0]["severity"] == "minor"
    assert "#F4F1EA" in hits[0]["fix"] and "#D97757" in hits[0]["fix"]

    # internal 표면에서는 when_scope=client-bespoke이므로 꺼진다
    internal_findings, _ = _eval_with_scope(leaky_terracotta, surface_scope="internal")
    assert _hits_for(internal_findings, "palette.cliche.ai_default_terracotta") == []

    # 크림과 테라코타가 서로 다른 파일에 나뉘어 있어도 감지
    split_files = {
        "id": "A",
        "source_files": {
            "styles/base.css": "body { background: #FAF7F2; }",
            "components/Hero.tsx": '<button style={{ backgroundColor: "#C96442" }}>Start</button>',
        },
    }
    split_findings, _ = _eval_with_scope(split_files, surface_scope="client-bespoke")
    assert len(_hits_for(split_findings, "palette.cliche.ai_default_terracotta")) == 1

    # 15개 업종 시드 팔레트는 전부 통과해야 한다
    for seed in domain_seeds.load_domain_seeds():
        css = ":root {\n" + "\n".join(
            f"  --color-{k}: {v};" for k, v in seed["tokens"].items()
        ) + "\n}"
        seed_findings, _ = _eval_with_scope(
            {"id": seed["id"], "source_files": {"styles/tokens.css": css}},
            surface_scope="client-bespoke",
        )
        assert _hits_for(seed_findings, "palette.cliche.ai_default_terracotta") == [], (
            f"{seed['id']} unexpectedly flagged as terracotta cliché"
        )


def test_eyebrow_overuse_flags_three_or_more_and_allows_two():
    three_eyebrows_html = {
        "id": "A",
        "source_files": {
            "styles/main.css": ".eyebrow { text-transform: uppercase; letter-spacing: 0.14em; font-size: 11px; }",
            "index.html": """
            <main>
              <section><span class="eyebrow">FEATURES</span><h2>핵심 기능</h2></section>
              <section><span class="eyebrow">PRICING</span><h2>요금 안내</h2></section>
              <section><p class="uppercase tracking-widest text-xs">FAQ</p><h3>자주 묻는 질문</h3></section>
            </main>
            """,
        },
    }
    findings, _ = _eval_with_scope(three_eyebrows_html)
    hits = _hits_for(findings, "chrome.eyebrow.overuse")
    assert len(hits) == 1
    assert hits[0]["severity"] == "minor"
    assert "감지 3회" in hits[0]["fix"]

    two_eyebrows_html = {
        "id": "A",
        "source_files": {
            "styles/main.css": ".eyebrow { text-transform: uppercase; letter-spacing: 0.14em; }",
            "index.html": """
            <main>
              <section><span class="eyebrow">FEATURES</span><h2>핵심 기능</h2></section>
              <section><span class="eyebrow">PRICING</span><h2>요금 안내</h2></section>
              <section><h2>자주 묻는 질문</h2></section>
            </main>
            """,
        },
    }
    clean_findings, _ = _eval_with_scope(two_eyebrows_html)
    assert _hits_for(clean_findings, "chrome.eyebrow.overuse") == []


def test_cta_arrow_overuse_flags_three_or_more_and_allows_two():
    overused = {
        "id": "A",
        "source_files": {
            "index.html": """
            <main>
              <a href="/start">지금 시작하기 →</a>
              <button type="button">요금제 보기 -></button>
              <a href="/docs">문서 읽기 &rarr;</a>
            </main>
            """,
        },
    }
    findings, _ = _eval_with_scope(overused)
    hits = _hits_for(findings, "chrome.cta_arrow.overuse")
    assert len(hits) == 1
    assert hits[0]["severity"] == "minor"
    assert "감지 3회" in hits[0]["fix"]

    restrained = {
        "id": "A",
        "source_files": {
            "index.html": """
            <main>
              <a href="/start">무료 체험 시작</a>
              <button type="button">도입 문의하기</button>
              <a href="/docs">문서 보기 →</a>
              <a href="/pricing">가격표 보기 →</a>
            </main>
            """,
        },
    }
    clean_findings, _ = _eval_with_scope(restrained)
    assert _hits_for(clean_findings, "chrome.cta_arrow.overuse") == []


def test_unmotivated_numbering_flags_non_step_cards_but_exempts_steps_and_ol():
    unmotivated = {
        "id": "A",
        "source_files": {
            "index.html": """
            <section class="features-grid">
              <h2>왜 우리 브랜드인가</h2>
              <div class="card"><span class="num">01</span><h3>천연 원료</h3></div>
              <div class="card"><span class="num">02</span><h3>투명한 가격</h3></div>
              <div class="card"><span class="num">03</span><h3>당일 출고</h3></div>
            </section>
            """,
        },
    }
    findings, _ = _eval_with_scope(unmotivated)
    hits = _hits_for(findings, "chrome.unmotivated_numbering")
    assert len(hits) == 1
    assert hits[0]["severity"] == "minor"
    assert "01, 02, 03" in hits[0]["fix"]

    legitimate_steps = {
        "id": "A",
        "source_files": {
            "index.html": """
            <section id="how-it-works">
              <h2>도입 진행 절차</h2>
              <div class="step"><span>01</span><h3>상담 접수</h3></div>
              <div class="step"><span>02</span><h3>환경 연동</h3></div>
              <div class="step"><span>03</span><h3>팀 온보딩</h3></div>
            </section>
            <section class="checklist">
              <h2>준비 항목</h2>
              <ol>
                <li><span>01</span><h3>원본 파일</h3></li>
                <li><span>02</span><h3>폰트 라이선스</h3></li>
                <li><span>03</span><h3>도련 확인</h3></li>
              </ol>
            </section>
            """,
        },
    }
    clean_findings, _ = _eval_with_scope(legitimate_steps)
    assert _hits_for(clean_findings, "chrome.unmotivated_numbering") == []


# ---------------------------------------------------------------------------
# 4. Contest SOP & Disclosure Template Documentation Checks
# ---------------------------------------------------------------------------


def test_contest_playbook_and_routine_include_sop_rebuttal_and_templates():
    playbook = (REPO_ROOT / "docs" / "CONTEST_PLAYBOOK.md").read_text(encoding="utf-8")
    routine = (
        REPO_ROOT / "docs" / "genres" / "reference-first-routine.md"
    ).read_text(encoding="utf-8")

    for required in (
        "1페이지 7단계 직선 콘테스트 SOP",
        "DISPLAY=:99",
        "inspiredesign harvest",
        "viewport.png",
        "2-Pass Self-Rebuttal",
        "domain_seeds",
        "AI-Hybrid",
        "100% Non-AI Opt-Out",
        "라우드소싱 (한국어 3줄)",
        "99designs (English 3-Line Template)",
        "현역 핵심 그래프 (2개 + 선택 1개)",
        "콘테스트 중 동결·무시 그래프 (13개)",
        "현역 핵심 스킬 (5개)",
    ):
        assert required in playbook, f"Missing in CONTEST_PLAYBOOK.md: {required}"

    assert "CONTEST_PLAYBOOK.md" in routine
    assert "domain_seeds_kr.json" in routine
    assert "2-Pass Self-Rebuttal" in routine
