"""fact_verification (GRAPH-163 F1 · GRAPH-164 F2) 검증 — L1·L2·L3.

L1은 순수 함수/노드(문장 분리·필터·경로 가드·URL 정규화·coverage·등급·
판정 가드레일·조인·리포트·계약), L2는 tmp 볼트 + mocked LLM + HITL 멈춤/재개,
L3은 `skip_llm=True` 같은 입력 2회 → 바이트 동일 리포트·manifest digest를 본다.
네트워크·API 키·`rg` 없이 돈다.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import MemorySaver

from graphs import fact_verification_graph as fv
from graphs.adapters import retrieval
from graphs.core import artifacts
from graphs.core.contract import verify_contract

DRAFT = """\
---
title: 테스트 글
---
# 검색 평가자

CRAG는 검색 결과를 correct·incorrect·ambiguous로 나눈다. 2024년 기준 도입 기업은 300곳이다. 이 접근은 매우 아름답다. 우리는 더 나아가야 한다.

```python
print("이 코드는 주장이 아니다")
```
![그림](image.png)

OpenAI의 GPT-4o는 2024년 5월에 공개되었다. According to OpenAI, GPT-4o was released in May 2024.
"""

DRAFT_WITH_SENTINEL = (
    "# DRAFT_SENTINEL_9f3a\n\n"
    "CRAG는 검색 결과를 correct·incorrect·ambiguous로 나눈다.\n"
)


@pytest.fixture
def fake_wiki_root(tmp_path: Path) -> Path:
    root = tmp_path / "fake-wiki"
    (root / "03_Resources").mkdir(parents=True)
    (root / "03_Resources" / "crag.md").write_text(
        "# CRAG\n\n"
        "CRAG는 검색 결과를 correct·incorrect·ambiguous로 나눈다. "
        "볼트 노트는 정본이 아니다.\n",
        encoding="utf-8",
    )
    (root / "03_Resources" / "market.md").write_text(
        "# 시장\n\n이 노트는 검색 평가자와 무관하다.\n", encoding="utf-8"
    )
    return root


def _graph():
    return fv.build_fact_verification_graph(checkpointer=MemorySaver())


def _run(payload, thread_id="t", *, approve=True):
    """HITL 그래프를 끝까지 돌린다(승인 시 볼트 쓰기 포함)."""
    graph = _graph()
    config = {"configurable": {"thread_id": thread_id}}
    result = graph.invoke(payload, config)
    state = graph.get_state(config)
    if state.next and approve:
        graph.update_state(config, {"approval_status": "approved"})
        result = graph.invoke(None, config)
    return result


def _spec(**overrides):
    spec = {
        "skip_llm": True,
        "allow_web": False,
        "max_claims": 20,
    }
    spec.update(overrides)
    return spec


# ---------------------------------------------------------------------------
# L1 — 문장 분리·휴리스틱
# ---------------------------------------------------------------------------


def test_split_sentences_handles_korean_and_english():
    text = (
        "CRAG는 검색 평가자를 쓴다. 2024년에 공개되었다.\n\n"
        "GPT-4o was released in May 2024. It supports images!"
    )

    sentences = fv.split_sentences(text)

    assert sentences == [
        "CRAG는 검색 평가자를 쓴다.",
        "2024년에 공개되었다.",
        "GPT-4o was released in May 2024.",
        "It supports images!",
    ]


def test_deterministic_heuristics_split_verifiable_and_opinion():
    draft = (
        "2024년 매출은 300억 원이었다. 이 제품은 아름답다. "
        "우리는 더 나아가야 한다. 'CRAG'는 검색 평가자다. "
        "According to OpenAI, GPT-4o was released in May 2024."
    )

    claims, rejected, stats = fv.filter_claims(
        fv.deterministic_claims(draft), draft=draft
    )

    texts = {claim["text"] for claim in claims}
    assert any("2024년 매출" in text for text in texts)
    assert any("CRAG" in text for text in texts)
    assert any("According to OpenAI" in text for text in texts)
    assert all("아름답다" not in text for text in texts)
    assert all("나아가야" not in text for text in texts)
    assert {claim["verifiable"] for claim in claims} == {True}
    assert {claim["verifiable"] for claim in rejected} == {False}
    assert stats["dropped_short"] == 0


# ---------------------------------------------------------------------------
# L1 — 중복·상한·환각 span
# ---------------------------------------------------------------------------


def test_filter_dedupes_exact_and_near_duplicates():
    first = "검색 결과는 정확하고 빠르며 안정적이고 신뢰할 수 있다."
    near = "검색 결과는 정확하고 빠르며 안정적이고 신뢰할 수 있다 정말."
    draft = f"{first} {near} {first}"
    raw = [
        {
            "text": "검색 결과는 정확하고 빠르며 안정적이고 신뢰할 수 있다",
            "kind": "other",
            "verifiable": True,
            "reason": "단정",
            "source_span": first,
        },
        {
            "text": "검색 결과는 정확하고 빠르며 안정적이고 신뢰할 수 있다 정말",
            "kind": "other",
            "verifiable": True,
            "reason": "단정",
            "source_span": near,
        },
        {
            "text": "검색 결과는 정확하고 빠르며 안정적이고 신뢰할 수 있다",
            "kind": "other",
            "verifiable": True,
            "reason": "단정",
            "source_span": first,
        },
    ]

    claims, rejected, stats = fv.filter_claims(raw, draft=draft)

    assert len(claims) == 1
    assert claims[0]["id"] == "c001"
    assert stats["duplicates_exact"] >= 1
    assert stats["duplicates_near"] >= 1
    assert rejected == []


def test_max_claims_truncation_prioritizes_numeric_and_keeps_source_order():
    draft = (
        "이 첫 번째 문장은 명확한 단정이다. "
        "두 번째로 길게 이어지는 단정 문장이다. "
        "2024년 매출은 300억 원이었다. "
        "2023년 사용자는 120명이었다. "
        "세 번째로 길게 이어지는 단정 문장이다."
    )
    raw = fv.deterministic_claims(draft)

    claims, rejected, stats = fv.filter_claims(raw, draft=draft, max_claims=2)

    assert len(claims) == 2
    assert [claim["kind"] for claim in claims] == ["numeric", "numeric"]
    assert claims[0]["id"] == "c001" and claims[1]["id"] == "c002"
    assert "2024년" in claims[0]["source_span"]
    assert "2023년" in claims[1]["source_span"]
    assert stats["truncated"] == len(raw) - 2
    assert rejected == []


def test_hallucinated_source_span_is_demoted_to_rejected():
    draft = "실제로 존재하는 문장이다."
    raw = [
        {
            "text": "원문에 없는 주장",
            "kind": "numeric",
            "verifiable": True,
            "reason": "LLM 판단",
            "source_span": "원문에 전혀 없는 문장",
        }
    ]

    claims, rejected, _stats = fv.filter_claims(raw, draft=draft)

    assert claims == []
    assert len(rejected) == 1
    assert rejected[0]["verifiable"] is False
    assert "환각" in rejected[0]["reason"]


# ---------------------------------------------------------------------------
# L1 — draft_path 보안 가드·정규화
# ---------------------------------------------------------------------------


def test_draft_path_security_guard(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    monkeypatch.setenv("SONAGI_WIKI_DIR", str(wiki))
    monkeypatch.setenv("SONAGI_OUT_ROOT", str(wiki))
    monkeypatch.setattr(
        fv.core_env,
        "PATHS",
        SimpleNamespace(wiki_dir=str(wiki), out_root=str(wiki)),
    )

    ok = wiki / "ok.md"
    ok.write_text("# 제목\n\n2024년 매출은 300억 원이다.\n", encoding="utf-8")
    prepared = fv.prepare_node(
        {"draft_path": str(ok), "spec": {"allowed_roots": [str(wiki)]}}
    )
    assert prepared["title"] == "ok"
    assert "300억" in prepared["draft"]

    secret = outside / "secret.md"
    secret.write_text("비밀", encoding="utf-8")
    with pytest.raises(fv.DraftPathError):
        fv.prepare_node(
            {"draft_path": str(secret), "spec": {"allowed_roots": [str(wiki)]}}
        )

    link = wiki / "link.md"
    link.symlink_to(secret)
    with pytest.raises(fv.DraftPathError):
        fv.prepare_node(
            {"draft_path": str(link), "spec": {"allowed_roots": [str(wiki)]}}
        )

    big = wiki / "big.md"
    big.write_text("a" * (fv.MAX_DRAFT_PATH_BYTES + 1), encoding="utf-8")
    with pytest.raises(fv.DraftPathError):
        fv.prepare_node(
            {"draft_path": str(big), "spec": {"allowed_roots": [str(wiki)]}}
        )

    wrong_ext = wiki / "note.json"
    wrong_ext.write_text("{}", encoding="utf-8")
    with pytest.raises(fv.DraftPathError):
        fv.prepare_node(
            {"draft_path": str(wrong_ext), "spec": {"allowed_roots": [str(wiki)]}}
        )


def test_normalize_markdown_strips_noise_and_truncates():
    text = (
        "---\ntitle: x\n---\n"
        "# 제목\n\n"
        "```python\nprint('x')\n```\n\n"
        "![이미지](a.png)\n\n"
        "본문 문장이다."
    )

    cleaned, truncated = fv.normalize_markdown(text)

    assert "title:" not in cleaned
    assert "print(" not in cleaned
    assert "![이미지]" not in cleaned
    assert "본문 문장이다." in cleaned
    assert truncated == 0

    cut, cut_chars = fv.normalize_markdown("가" * 50, max_chars=10)
    assert len(cut) == 10
    assert cut_chars == 40


# ---------------------------------------------------------------------------
# L1 — URL 정규화·evidence 중복·웹 상태 (어댑터 회귀)
# ---------------------------------------------------------------------------


def test_canonical_url_normalizes_and_strips_tracking():
    assert (
        retrieval.canonical_url(
            "HTTPS://Example.COM:443/a/?utm_source=x&b=2&a=1&fbclid=z#frag"
        )
        == "https://example.com/a?a=1&b=2"
    )
    assert retrieval.canonical_url("http://example.com:80") == "http://example.com/"
    assert (
        retrieval.canonical_url("https://example.com/x?utm_medium=a&gclid=b")
        == "https://example.com/x"
    )
    assert (
        retrieval.canonical_url("file:///tmp/wiki//a.md#x") == "file:///tmp/wiki/a.md"
    )


def test_dedupe_evidence_uses_canonical_url():
    items = [
        {
            "kind": "web",
            "title": "A",
            "url": "https://a.test/x?utm_source=q",
            "snippet": "1",
        },
        {"kind": "web", "title": "A2", "url": "https://A.TEST/x", "snippet": "2"},
        {"kind": "web", "title": "B", "url": "https://b.test/y", "snippet": "3"},
    ]

    result = retrieval.dedupe_evidence(items)

    assert [item["title"] for item in result] == ["A", "B"]


def test_web_search_reports_disabled_and_unavailable(monkeypatch):
    assert retrieval.web_search("x", searxng_url="") == ([], "disabled")

    def boom(*args, **kwargs):
        raise OSError("searxng down")

    monkeypatch.setattr(retrieval.urllib.request, "urlopen", boom)

    items, status = retrieval.web_search("x", searxng_url="http://127.0.0.1:9")
    assert items == []
    assert status == "unavailable"


# ---------------------------------------------------------------------------
# L1 — F2: 질의 계획·coverage·등급 임계값
# ---------------------------------------------------------------------------


def test_plan_questions_deterministic_fallback():
    claim = {
        "id": "c001",
        "text": "2024년 매출은 300억 원이었다",
        "kind": "numeric",
        "span": None,
        "source_span": "2024년 매출은 300억 원이었다.",
        "verifiable": True,
        "reason": "수치",
    }

    out = fv.plan_questions_node(
        {
            "claims": [claim],
            "spec": {"skip_llm": True},
            "budget": {"max_queries_per_claim": 2},
        }
    )

    queries = out["questions"]["c001"]
    assert 1 <= len(queries) <= 2
    assert any("2024년" in query or "300억" in query for query in queries)
    assert out["summary"]["plan_fallback"] is True
    assert out["summary"]["plan_llm_calls"] == 0


def test_token_coverage_numeric_boost_and_grade_thresholds():
    claim_text = "2024년 매출은 300억 원이었다"
    # 내용어 4개 중 '2024년'만 겹친다 → 0.25, 숫자 2024가 그대로 있어 +0.4.
    coverage = fv.token_coverage(claim_text, ["2024년 연간 보고서가 공개되었다"])
    assert coverage >= 0.6

    claim = {
        "id": "c001",
        "text": "CRAG는 검색 결과를 correct·incorrect·ambiguous로 나눈다",
        "kind": "other",
        "span": None,
        "source_span": "CRAG는 검색 결과를 correct·incorrect·ambiguous로 나눈다.",
        "verifiable": True,
        "reason": "고유명사",
    }

    def _evidence(snippet):
        return [
            {
                "claim_id": "c001",
                "kind": "vault",
                "title": "t",
                "url": "file:///tmp/wiki/a.md",
                "snippet": snippet,
                "fetched_at": "",
            }
        ]

    full = fv.grade_claim(claim, _evidence(claim["source_span"]))
    mid = fv.grade_claim(claim, _evidence("CRAG는 검색 결과를 다룬다"))
    low = fv.grade_claim(claim, _evidence("전혀 무관한 시장 노트다"))

    assert full["grade"] == "correct"
    assert mid["grade"] == "ambiguous"
    assert low["grade"] == "incorrect"
    assert 0.0 <= low["score"] <= 1.0


# ---------------------------------------------------------------------------
# L1 — F2: 판정 가드레일 (인용 환각·지어낸 URL·근거 없는 단정)
# ---------------------------------------------------------------------------


def _evidence(snippet="근거 문장이다.", url="file:///tmp/wiki/a.md", claim_id="c001"):
    return [
        {
            "claim_id": claim_id,
            "kind": "vault",
            "title": "title",
            "url": url,
            "snippet": snippet,
            "fetched_at": "",
        }
    ]


def test_quote_hallucination_downgrades_confidence():
    verdict = {
        "claim_id": "c001",
        "label": "SUPPORTED",
        "confidence": "high",
        "quote": "근거에 전혀 없는 문장",
        "source_urls": ["file:///tmp/wiki/a.md"],
        "rationale": "좋아 보인다",
    }

    out = fv.apply_verdict_guardrails(verdict, _evidence())

    assert out["confidence"] == "low"
    assert "인용 검증 실패" in out["rationale"]


def test_fabricated_urls_are_stripped_to_real_evidence():
    verdict = {
        "claim_id": "c001",
        "label": "SUPPORTED",
        "confidence": "high",
        "quote": "근거 문장이다.",
        "source_urls": [
            "https://hallucinated.example/x",
            "file:///tmp/wiki/a.md",
        ],
        "rationale": "ok",
    }

    out = fv.apply_verdict_guardrails(verdict, _evidence())

    assert out["source_urls"] == ["file:///tmp/wiki/a.md"]


def test_supported_without_real_url_degrades_to_not_enough():
    verdict = {
        "claim_id": "c001",
        "label": "SUPPORTED",
        "confidence": "high",
        "quote": "근거 문장이다.",
        "source_urls": ["https://hallucinated.example/x"],
        "rationale": "ok",
    }

    out = fv.apply_verdict_guardrails(verdict, _evidence())

    assert out["label"] == "NOT_ENOUGH_EVIDENCE"
    assert out["source_urls"] == []


def test_empty_evidence_is_not_enough_evidence():
    claim = {
        "id": "c001",
        "text": "2024년 도입 기업은 300곳이다",
        "kind": "numeric",
        "span": None,
        "source_span": "2024년 도입 기업은 300곳이다.",
        "verifiable": True,
        "reason": "수치",
    }

    out = fv.deterministic_verdict(claim, [])

    assert out["label"] == "NOT_ENOUGH_EVIDENCE"
    assert out["confidence"] == "low"
    assert out["source_urls"] == []


def test_deterministic_verdict_refutes_on_negation_in_matching_sentence():
    claim = {
        "id": "c001",
        "text": "배송은 12시간이다",
        "kind": "numeric",
        "span": None,
        "source_span": "배송은 12시간이다.",
        "verifiable": True,
        "reason": "수치",
    }

    out = fv.deterministic_verdict(claim, _evidence(snippet="배송은 12시간이 아니다."))

    assert out["label"] == "REFUTED"
    assert out["quote"] == "배송은 12시간이 아니다."
    assert out["source_urls"] == ["file:///tmp/wiki/a.md"]


# ---------------------------------------------------------------------------
# L1 — F2: compare 조인·span 부착·집계
# ---------------------------------------------------------------------------


def test_compare_joins_claims_grades_verdicts_and_evidence():
    claims = [
        {
            "id": "c001",
            "text": "첫 주장이다",
            "kind": "other",
            "span": "첫 주장이다.",
            "source_span": "첫 주장이다.",
            "verifiable": True,
            "reason": "",
        },
        {
            "id": "c002",
            "text": "둘째 주장이다",
            "kind": "other",
            "span": "둘째 주장이다.",
            "source_span": "둘째 주장이다.",
            "verifiable": True,
            "reason": "",
        },
    ]
    grades = [
        {
            "claim_id": "c001",
            "grade": "correct",
            "reason": "r",
            "score": 1.0,
            "mode": "deterministic",
        },
        {
            "claim_id": "c002",
            "grade": "incorrect",
            "reason": "r",
            "score": 0.0,
            "mode": "deterministic",
        },
    ]
    verdicts = [
        {
            "claim_id": "c001",
            "label": "SUPPORTED",
            "confidence": "high",
            "quote": "첫 주장이다.",
            "source_urls": ["file:///tmp/wiki/a.md"],
            "rationale": "ok",
            "mode": "deterministic",
        },
        {
            "claim_id": "c002",
            "label": "NOT_ENOUGH_EVIDENCE",
            "confidence": "low",
            "quote": "",
            "source_urls": [],
            "rationale": "없음",
            "mode": "deterministic",
        },
    ]
    evidence = _evidence(snippet="첫 주장이다.", claim_id="c001")

    rows, metrics = fv.compare_claims(claims, grades, verdicts, evidence)

    assert [row["claim_id"] for row in rows] == ["c001", "c002"]
    assert rows[0]["span"] == "첫 주장이다."
    assert rows[1]["span"] == "둘째 주장이다."
    assert rows[0]["evidence_count"] == 1
    assert rows[1]["evidence_count"] == 0
    assert metrics["supported"] == 1
    assert metrics["not_enough"] == 1
    assert metrics["coverage"] == 0.5
    assert len(metrics["rows_digest"]) == 64


# ---------------------------------------------------------------------------
# L1 — F2: 초안 격리 회귀 테스트 (이 PR의 존재 이유)
# ---------------------------------------------------------------------------


def test_blind_payload_has_no_draft_key():
    claim = {
        "id": "c001",
        "text": "CRAG는 검색 결과를 나눈다",
        "kind": "other",
        "span": "CRAG는 검색 결과를 나눈다.",
        "source_span": "CRAG는 검색 결과를 나눈다.",
        "verifiable": True,
        "reason": "",
    }

    payload = fv.blind_payload(
        claim, _evidence(), {"skip_llm": True, "max_evidence": 3}
    )

    assert set(payload) == {"claim", "evidence", "rules"}
    assert "draft" not in payload
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    assert "DRAFT_SENTINEL_9f3a" not in serialized


# ---------------------------------------------------------------------------
# L1 — 리포트 포맷·산출물 계약·no_claims
# ---------------------------------------------------------------------------


def test_report_format_and_contract_verify(fake_wiki_root):
    result = _run(
        {"draft": DRAFT, "spec": _spec(vault_root=str(fake_wiki_root))},
        "report",
    )

    report = result["report_md"]
    assert report.startswith("# 팩트체크 리포트")
    assert "## 검증 결과" in report
    assert "| # | 주장 | 판정 | 신뢰도 | 근거 | 메모 |" in report
    assert "## 제외된 비검증 문장" in report
    assert "## 집계" in report
    assert "## 요약" in report
    assert "```python" not in report
    assert "print(" not in report
    assert "이 접근은 매우 아름답다" in report  # 제외 목록에는 남는다
    assert result["status"] == "verified"
    assert result["saved_path"] is None

    summary = result["summary"]
    for key in (
        "claims_total",
        "claims_verifiable",
        "supported",
        "refuted",
        "ambiguous",
        "not_enough",
        "coverage",
        "llm_calls",
        "fallbacks",
    ):
        assert key in summary
    assert summary["llm_calls"] == 0
    assert summary["decompose_fallback"] is True
    assert (
        summary["claims_total"] == summary["claims_verifiable"] == len(result["claims"])
    )
    assert len(result["rows"]) == len(result["claims"])

    verified = verify_contract(fv.CONTRACT, result)
    assert verified.ok, verified.to_dict()
    assert set(verified.checks) == {
        "claim_ids",
        "max_claims",
        "separation",
        "verdicts",
        "supported_sources",
        "rows",
        "budget",
        "outputs",
    }


def test_opinion_only_draft_is_no_claims():
    result = _run(
        {"draft": "이 제품은 아름답다. 우리는 더 나아가야 한다.", "spec": _spec()},
        "no-claims",
    )

    assert result["claims"] == []
    assert result["status"] == "no_claims"
    assert "검증 가능한 주장이 없다." in result["report_md"]
    assert verify_contract(fv.CONTRACT, result).ok


def test_decompose_falls_back_when_llm_fails(monkeypatch, fake_wiki_root):
    def boom(draft):
        raise RuntimeError("LLM 장애")

    def no_model(*args, **kwargs):
        raise RuntimeError("LLM 장애")

    monkeypatch.setattr(fv, "_llm_raw_claims", boom)
    monkeypatch.setattr("graphs.llm.chat_model", no_model)

    result = _run(
        {
            "draft": DRAFT,
            "spec": _spec(skip_llm=False, vault_root=str(fake_wiki_root)),
        },
        "fallback",
    )

    assert result["summary"]["decompose_fallback"] is True
    assert result["summary"]["llm_calls"] >= 1
    assert result["claims"], "결정론 폴백이 주장을 만들어야 한다"


# ---------------------------------------------------------------------------
# L2 — tmp 볼트 검색 (rg + 순수 파이썬 폴백)
# ---------------------------------------------------------------------------


def test_vault_search_python_fallback(fake_wiki_root, monkeypatch):
    monkeypatch.setattr(retrieval.core_exec, "which", lambda *args, **kwargs: None)

    first = retrieval.vault_search("CRAG", vault_root=fake_wiki_root, limit=5)
    second = retrieval.vault_search("CRAG", vault_root=fake_wiki_root, limit=5)

    assert first == second
    assert first, "파이썬 폴백이 CRAG 노트를 찾아야 한다"
    assert all(item["kind"] == "vault" for item in first)
    assert all(item["url"].startswith("file://") for item in first)
    assert all(item["fetched_at"] == "" for item in first)
    assert "CRAG" in first[0]["title"]
    assert len(first[0]["snippet"]) <= retrieval.SNIPPET_LIMIT


@pytest.mark.skipif(shutil.which("rg") is None, reason="rg 미설치")
def test_vault_search_with_rg(fake_wiki_root):
    results = retrieval.vault_search("CRAG", vault_root=fake_wiki_root, limit=5)

    assert results
    assert any("CRAG" in item["title"] for item in results)
    assert all(item["kind"] == "vault" for item in results)


# ---------------------------------------------------------------------------
# L2 — mocked LLM 전체 파이프라인 + HITL 멈춤/재개 + 볼트 쓰기 1건
# ---------------------------------------------------------------------------


def _install_fake_llm(fake_chat_model):
    fake_chat_model.set(
        "ClaimList",
        lambda schema, text: schema(claims=fv.deterministic_claims(DRAFT)),
    )
    fake_chat_model.set("QueryPlan", lambda schema, text: schema(queries=["CRAG"]))

    def grade(schema, text):
        return schema(grade="correct", reason="근거 충분", coverage=0.9)

    def verdict(schema, text):
        match = re.search(r"URL: (\S+)", text)
        url = match.group(1) if match else ""
        return schema(
            label="SUPPORTED",
            confidence="high",
            quote="볼트 노트는 정본이 아니다.",
            source_urls=[url] if url else [],
            rationale="근거가 지지한다",
        )

    fake_chat_model.set("VaultGrade", grade)
    fake_chat_model.set("BlindVerdict", verdict)


def test_llm_pipeline_pauses_for_hitl_and_writes_only_after_approval(
    fake_wiki_root, fake_chat_model, monkeypatch, tmp_path, no_network
):
    out_root = tmp_path / "out"
    monkeypatch.setenv("SONAGI_OUT_ROOT", str(out_root))
    _install_fake_llm(fake_chat_model)

    graph = _graph()
    config = {"configurable": {"thread_id": "hitl"}}
    graph.invoke(
        {
            "draft": DRAFT,
            "spec": {
                "skip_llm": False,
                "allow_web": False,
                "write_vault": True,
                "vault_root": str(fake_wiki_root),
            },
        },
        config,
    )

    state = graph.get_state(config)
    assert state.next == ("write_report",)
    assert state.values["approval_status"] == "pending"
    assert not list(out_root.glob("run-*")), "승인 전에는 볼트 쓰기 0건"

    graph.update_state(config, {"approval_status": "approved"})
    result = graph.invoke(None, config)

    runs = list(out_root.glob("run-*"))
    assert len(runs) == 1, "승인 후 정확히 1건 기록"
    run = runs[0]
    manifest = artifacts.read_manifest(run)
    assert manifest["kind"] == "fact_verification"
    assert manifest["status"] == "ok"
    assert manifest["gates"][0]["status"] == "approved"
    assert manifest["artifacts"][0]["name"] == "report.md"
    assert (run / "report.md").read_text(encoding="utf-8") == result["report_md"]
    assert (
        manifest["artifacts"][0]["sha256"]
        == hashlib.sha256((run / "report.md").read_bytes()).hexdigest()
    )
    assert result["status"] == "written"
    assert result["summary"]["manifest_digest"] == artifacts.manifest_digest(manifest)
    assert result["summary"]["supported"] >= 1
    assert verify_contract(fv.CONTRACT, result).ok


def test_blind_verify_prompts_never_see_the_draft(
    fake_wiki_root, fake_chat_model, monkeypatch, no_network
):
    _install_fake_llm(fake_chat_model)

    result = _run(
        {
            "draft": DRAFT_WITH_SENTINEL,
            "spec": {
                "skip_llm": False,
                "allow_web": False,
                "vault_root": str(fake_wiki_root),
            },
        },
        "isolation",
    )

    assert "DRAFT_SENTINEL_9f3a" in result["draft"], "센티넬은 실제 초안에 남아 있다"
    for schema_name in ("QueryPlan", "VaultGrade", "BlindVerdict"):
        prompts = fake_chat_model.prompts_for(schema_name)
        assert prompts, f"{schema_name} 호출이 있어야 검증이 의미 있다"
        assert all("DRAFT_SENTINEL_9f3a" not in text for text in prompts)


def test_hallucinated_llm_quote_is_downgraded_and_contract_stays_ok(
    fake_wiki_root, fake_chat_model, no_network
):
    _install_fake_llm(fake_chat_model)

    def fabricated(schema, text):
        match = re.search(r"URL: (\S+)", text)
        url = match.group(1) if match else ""
        return schema(
            label="SUPPORTED",
            confidence="high",
            quote="근거 스니펫에 전혀 없는 지어낸 문장",
            source_urls=[url] if url else [],
            rationale="판정",
        )

    fake_chat_model.set("BlindVerdict", fabricated)

    result = _run(
        {
            "draft": DRAFT,
            "spec": {
                "skip_llm": False,
                "allow_web": False,
                "vault_root": str(fake_wiki_root),
            },
        },
        "fabricated-quote",
    )

    llm_verdicts = [item for item in result["verdicts"] if item["mode"] == "llm"]
    assert llm_verdicts
    assert all(item["confidence"] == "low" for item in llm_verdicts)
    assert all("인용 검증 실패" in item["rationale"] for item in llm_verdicts)
    assert verify_contract(fv.CONTRACT, result).ok


def test_write_vault_false_never_writes(fake_wiki_root, monkeypatch, tmp_path):
    out_root = tmp_path / "out"
    monkeypatch.setenv("SONAGI_OUT_ROOT", str(out_root))

    result = _run(
        {
            "draft": DRAFT,
            "spec": _spec(vault_root=str(fake_wiki_root)),  # write_vault 기본 false
        },
        "no-write",
    )

    assert result["status"] == "verified"
    assert result["saved_path"] is None
    assert not out_root.exists() or not list(out_root.glob("run-*"))


# ---------------------------------------------------------------------------
# L3 — 결정론 (skip_llm): 리포트·manifest digest 동일
# ---------------------------------------------------------------------------


def test_offline_run_is_deterministic_across_runs(
    fake_wiki_root, monkeypatch, tmp_path, no_network
):
    out_root = tmp_path / "out"
    monkeypatch.setenv("SONAGI_OUT_ROOT", str(out_root))
    payload = {
        "draft": DRAFT_WITH_SENTINEL,
        "spec": _spec(
            skip_llm=True,
            allow_web=False,
            write_vault=True,
            vault_root=str(fake_wiki_root),
            max_claims=20,
        ),
    }

    first = _run(payload, "det-1")
    second = _run(payload, "det-2")

    assert first["report_md"].encode("utf-8") == second["report_md"].encode("utf-8")
    assert (
        hashlib.sha256(first["report_md"].encode("utf-8")).hexdigest()
        == hashlib.sha256(second["report_md"].encode("utf-8")).hexdigest()
    )
    assert first["digest"] == second["digest"]
    assert first["claims"] == second["claims"]
    assert first["summary"]["rows_digest"] == second["summary"]["rows_digest"]
    assert first["summary"]["manifest_digest"] == second["summary"]["manifest_digest"]

    assert Path(first["run_dir"]) != Path(second["run_dir"])
    assert verify_contract(fv.CONTRACT, first).ok
    assert verify_contract(fv.CONTRACT, second).ok


# ---------------------------------------------------------------------------
# GRAPH-165 F3 — L1: 정적 예산·CRAG 3분기·SAFE 조건·도메인 캡
# ---------------------------------------------------------------------------


def _claim_row(claim_id, text, *, kind="other"):
    return {
        "id": claim_id,
        "text": text,
        "kind": kind,
        "span": None,
        "source_span": text + ".",
        "verifiable": True,
        "reason": "",
    }


def _budget(**overrides):
    budget = {
        "max_claims": 3,
        "max_evidence": 6,
        "web_limit": 3,
        "max_llm_calls": 8,
        "max_web_calls": 6,
        "max_web_per_claim": 2,
        "max_depth": 2,
        "web_total": 6,
        "llm_total": 14,
        "vault_query_total": 6,
    }
    budget.update(overrides)
    return budget


def _routing_state(grade, *, allow_web=True, searxng_url="http://searx.test"):
    claim = _claim_row("c001", "CRAG는 검색 결과를 나눈다")
    return {
        "claims": [claim],
        "grades": [
            {
                "claim_id": "c001",
                "grade": grade,
                "reason": "",
                "score": 0.5,
                "mode": "deterministic",
            }
        ],
        "spec": fv.resolve_spec(
            {
                "allow_web": allow_web,
                "searxng_url": searxng_url if allow_web else "",
                "skip_llm": True,
            }
        ),
        "budget": _budget(),
        "summary": {
            "web_calls": 0,
            "web_calls_by_claim": {},
            "web_status": "ok" if allow_web else "disabled",
        },
        "questions": {"c001": ["CRAG"]},
    }


@pytest.mark.parametrize("grade", ["ambiguous", "incorrect"])
def test_crag_route_ambiguous_and_incorrect_trigger_web(grade):
    assert fv.route_after_grade(_routing_state(grade)) == "retrieve_web"
    assert fv.claims_needing_web(_routing_state(grade)) == ["c001"]


def test_crag_route_correct_skips_web_but_still_verifies():
    sends = fv.route_after_grade(_routing_state("correct"))

    assert isinstance(sends, list) and sends
    assert [send.node for send in sends] == ["blind_verify"]
    assert "draft" not in sends[0].arg


def test_crag_route_allow_web_false_goes_straight_to_verify():
    state = _routing_state("ambiguous", allow_web=False)

    sends = fv.route_after_grade(state)

    assert isinstance(sends, list) and [send.node for send in sends] == ["blind_verify"]
    assert fv.claims_needing_web(state) == []
    assert state["spec"]["allow_web"] is False


def test_prepare_static_budget_and_web_status(monkeypatch):
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    draft = "2024년 매출은 300억 원이었다."

    off = fv.prepare_node(
        {
            "draft": draft,
            "spec": {"skip_llm": True, "allow_web": False, "max_claims": 3},
        }
    )
    budget = off["budget"]
    assert budget["max_llm_calls"] == 2 * 3 + 2
    assert budget["max_web_calls"] == 2 * 3
    assert budget["max_web_per_claim"] == 2
    assert budget["max_depth"] == 2
    assert off["summary"]["web_status"] == "disabled"

    unset = fv.prepare_node(
        {"draft": draft, "spec": {"skip_llm": True, "allow_web": True, "max_claims": 3}}
    )
    assert unset["summary"]["web_status"] == "unavailable"
    assert unset["budget"]["web_total"] == 6

    configured = fv.prepare_node(
        {
            "draft": draft,
            "spec": {
                "skip_llm": True,
                "allow_web": True,
                "searxng_url": "http://searx.test",
                "max_claims": 3,
            },
        }
    )
    assert configured["summary"]["web_status"] == "ok"
    assert set(configured["summary"]["model_roles_used"]) == {
        "extract",
        "grade",
        "verify",
    }


@pytest.fixture
def fake_web(monkeypatch):
    """`retrieval.web_search` 대역. route 순서대로 첫 매칭을 쓴다."""

    def install(routes):
        calls: list = []

        def fake(query, *, searxng_url=None, limit=3, timeout=6):
            calls.append(
                {
                    "query": query,
                    "searxng_url": searxng_url,
                    "limit": limit,
                    "timeout": timeout,
                }
            )
            for route in routes:
                needle, items = route[0], route[1]
                status = route[2] if len(route) > 2 else "ok"
                if needle in query:
                    payload = [dict(item) for item in items]
                    return payload[:limit], status
            return [], "ok"

        monkeypatch.setattr(retrieval, "web_search", fake)
        return calls

    return install


def _verdict(claim_id, label, *, depth=1):
    return {
        "claim_id": claim_id,
        "label": label,
        "confidence": "low",
        "quote": "",
        "source_urls": [],
        "rationale": "",
        "mode": "deterministic",
        "depth": depth,
    }


def test_safe_followup_only_not_enough_and_stops_at_depth_two(fake_web):
    calls = fake_web(
        [
            (
                "fact check",
                [
                    {
                        "kind": "web",
                        "title": "t",
                        "url": "https://x.test/f",
                        "snippet": "근거",
                        "fetched_at": "",
                    }
                ],
            )
        ]
    )
    claims = [
        _claim_row("c001", "첫 번째 주장"),
        _claim_row("c002", "두 번째 주장"),
        _claim_row("c003", "세 번째 주장"),
    ]
    state = {
        "claims": claims,
        "verdicts": [
            _verdict("c001", "NOT_ENOUGH_EVIDENCE", depth=1),
            _verdict("c002", "SUPPORTED", depth=1),
            _verdict("c003", "NOT_ENOUGH_EVIDENCE", depth=2),
        ],
        "spec": fv.resolve_spec(
            {"allow_web": True, "searxng_url": "http://searx.test", "skip_llm": True}
        ),
        "budget": _budget(),
        "summary": {"web_calls": 0, "web_calls_by_claim": {}, "web_status": "ok"},
    }

    out = fv.followup_node(state)

    assert out["summary"]["followup_claims"] == ["c001"]
    assert out["summary"]["web_calls"] == 1
    assert len(calls) == 1
    assert "c001" in calls[0]["query"] or "첫 번째" in calls[0]["query"]
    assert out["evidence"] and out["evidence"][0]["claim_id"] == "c001"


def test_safe_followup_skipped_when_web_disabled(fake_web):
    calls = fake_web([])
    state = {
        "claims": [_claim_row("c001", "주장")],
        "verdicts": [_verdict("c001", "NOT_ENOUGH_EVIDENCE")],
        "spec": fv.resolve_spec({"allow_web": False, "skip_llm": True}),
        "budget": _budget(web_total=0),
        "summary": {"web_calls": 0, "web_calls_by_claim": {}, "web_status": "disabled"},
    }

    out = fv.followup_node(state)

    assert out["summary"]["followup_claims"] == []
    assert calls == []


def test_domain_cap_and_claim_scoped_dedupe():
    items = [
        {"kind": "web", "url": "https://a.test/1", "title": "a1"},
        {"kind": "web", "url": "https://a.test/2?utm_source=x", "title": "a2"},
        {"kind": "web", "url": "https://a.test/3", "title": "a3"},
        {"kind": "web", "url": "https://b.test/1", "title": "b1"},
    ]

    capped = retrieval.cap_per_domain(items, cap=2)

    assert [item["title"] for item in capped] == ["a1", "a2", "b1"]
    assert retrieval.host_of("HTTPS://Example.COM:443/a") == "example.com"

    same_url = [
        {"claim_id": "c001", "url": "https://a.test/1"},
        {"claim_id": "c001", "url": "https://a.test/1#frag"},
        {"claim_id": "c002", "url": "https://a.test/1"},
    ]
    deduped = fv.dedupe_claim_evidence(same_url)
    assert [(row["claim_id"], row["url"]) for row in deduped] == [
        ("c001", "https://a.test/1"),
        ("c002", "https://a.test/1"),
    ]


# ---------------------------------------------------------------------------
# GRAPH-165 F3 — L2: fake_web 3분기 + SAFE 2차 + 초안 격리 유지
# ---------------------------------------------------------------------------

DRAFT_WEB = (
    "# DRAFT_SENTINEL_9f3a\n\n"
    "CRAG는 검색 결과를 correct·incorrect·ambiguous로 나눈다. "
    "2024년 매출은 300억 원이었다. "
    "GPT-4o는 2024년 5월에 공개되었다.\n"
)

WEB_CRAG_NOTE = (
    "# CRAG\n\nCRAG는 검색 결과를 correct·incorrect·ambiguous로 나눈다. "
    "볼트 노트는 정본이 아니다.\n"
)
WEB_GPT_NOTE = "# GPT\n\nGPT-4o 모델 소개 문서다.\n"


def _web_wiki(tmp_path):
    root = tmp_path / "web-wiki"
    (root / "03_Resources").mkdir(parents=True)
    (root / "03_Resources" / "crag.md").write_text(WEB_CRAG_NOTE, encoding="utf-8")
    (root / "03_Resources" / "gpt.md").write_text(WEB_GPT_NOTE, encoding="utf-8")
    return root


def _install_web_llm(fake_chat_model):
    fake_chat_model.set(
        "ClaimList",
        lambda schema, text: schema(claims=fv.deterministic_claims(DRAFT_WEB)),
    )

    def plan(schema, text):
        claim = text.split("주장:", 1)[-1]
        if "CRAG" in claim:
            return schema(queries=["CRAG"])
        if "300억" in claim:
            return schema(queries=["300억"])
        return schema(queries=["GPT-4o"])

    def grade(schema, text):
        claim = text.split("주장:", 1)[-1]
        if "CRAG" in claim:
            return schema(grade="correct", reason="근거 충분", coverage=0.9)
        return schema(grade="ambiguous", reason="주제만 겹친다", coverage=0.4)

    def verdict(schema, text):
        evidence = text.split("수집된 근거:", 1)[-1]
        match = re.search(r"URL: (\S+)", evidence)
        url = match.group(1) if match else ""
        if "볼트 노트는 정본이 아니다" in evidence:
            return schema(
                label="SUPPORTED",
                confidence="high",
                quote="볼트 노트는 정본이 아니다.",
                source_urls=[url] if url else [],
                rationale="볼트",
            )
        if "2024년 매출은 300억 원이었다" in evidence:
            return schema(
                label="SUPPORTED",
                confidence="high",
                quote="2024년 매출은 300억 원이었다.",
                source_urls=[url] if url else [],
                rationale="웹",
            )
        if "GPT-4o는 2024년 5월에 공개되었다" in evidence:
            return schema(
                label="SUPPORTED",
                confidence="high",
                quote="GPT-4o는 2024년 5월에 공개되었다.",
                source_urls=[url] if url else [],
                rationale="웹2",
            )
        return schema(
            label="NOT_ENOUGH_EVIDENCE",
            confidence="low",
            quote="",
            source_urls=[],
            rationale="근거 부족",
        )

    fake_chat_model.set("QueryPlan", plan)
    fake_chat_model.set("VaultGrade", grade)
    fake_chat_model.set("BlindVerdict", verdict)


def _web_routes():
    return [
        (
            "fact check",
            [
                {
                    "kind": "web",
                    "title": "OpenAI",
                    "url": "https://openai.test/gpt4o",
                    "snippet": "GPT-4o는 2024년 5월에 공개되었다.",
                    "fetched_at": "",
                }
            ],
        ),
        (
            "300억",
            [
                {
                    "kind": "web",
                    "title": "재무",
                    "url": "https://fin.test/m",
                    "snippet": "2024년 매출은 300억 원이었다.",
                    "fetched_at": "",
                }
            ],
        ),
        (
            "GPT-4o",
            [
                {
                    "kind": "web",
                    "title": "무관",
                    "url": "https://x.test/a",
                    "snippet": "이 문서는 검색 평가자와 무관하다.",
                    "fetched_at": "",
                }
            ],
        ),
        (
            "CRAG",
            [
                {
                    "kind": "web",
                    "title": "CRAG",
                    "url": "https://crag.test/c",
                    "snippet": "CRAG는 검색 결과를 나눈다.",
                    "fetched_at": "",
                }
            ],
        ),
    ]


def test_web_e2e_crag_three_way_and_safe_followup(
    tmp_path, fake_chat_model, fake_web, no_network
):
    _install_web_llm(fake_chat_model)
    calls = fake_web(_web_routes())
    wiki = _web_wiki(tmp_path)

    result = _run(
        {
            "draft": DRAFT_WEB,
            "spec": {
                "skip_llm": False,
                "allow_web": True,
                "searxng_url": "http://searx.test",
                "vault_root": str(wiki),
                "max_claims": 3,
            },
        },
        "web-e2e",
    )

    summary = result["summary"]
    assert summary["web_status"] == "ok"
    assert summary["web_calls"] == 3
    assert summary["web_calls_by_claim"] == {"c002": 1, "c003": 2}
    assert summary["followup_claims"] == ["c003"]

    kinds = {}
    for item in result["evidence"]:
        kinds.setdefault(item["claim_id"], []).append(item["kind"])
    assert kinds["c001"] == ["vault"]  # correct → 웹 생략
    assert kinds["c002"] == ["web"]  # incorrect → 웹 1회
    assert kinds["c003"] == ["vault", "web", "web"]  # ambiguous → 웹 + SAFE 2차

    by_id = {row["claim_id"]: row for row in result["rows"]}
    assert by_id["c001"]["label"] == "SUPPORTED"
    assert by_id["c002"]["label"] == "SUPPORTED"
    assert by_id["c003"]["label"] == "SUPPORTED"  # depth 2가 depth 1을 이긴다

    c003 = [v for v in result["verdicts"] if v["claim_id"] == "c003"]
    assert sorted(v["depth"] for v in c003) == [1, 2]
    assert [v["label"] for v in c003 if v["depth"] == 1] == ["NOT_ENOUGH_EVIDENCE"]

    # 예산 위반 0건 + 초안 격리 100% 유지(후속 패스 포함).
    assert verify_contract(fv.CONTRACT, result).ok
    assert summary["web_calls"] <= 2 * 3
    assert all(
        count <= summary["max_depth"]  # 주장당 웹 ≤ 2
        for count in summary["web_calls_by_claim"].values()
    )
    for schema_name in ("QueryPlan", "VaultGrade", "BlindVerdict"):
        prompts = fake_chat_model.prompts_for(schema_name)
        assert prompts
        assert all("DRAFT_SENTINEL_9f3a" not in text for text in prompts)
    assert calls, "웹 호출이 실제로 있어야 한다"


def test_web_unset_searxng_is_unavailable_not_crash(tmp_path, monkeypatch, no_network):
    wiki = _web_wiki(tmp_path)
    monkeypatch.delenv("SEARXNG_URL", raising=False)

    result = _run(
        {
            "draft": DRAFT_WEB,
            "spec": {
                "skip_llm": True,
                "allow_web": True,
                "vault_root": str(wiki),
                "max_claims": 3,
            },
        },
        "web-unavailable",
    )

    assert result["summary"]["web_status"] == "unavailable"
    assert result["summary"]["web_calls"] == 0
    assert result["claims"]
    assert verify_contract(fv.CONTRACT, result).ok
    assert "웹 검색: 0회 · 상태: unavailable" in result["report_md"]


def test_retrieve_web_reports_failure_status(tmp_path, monkeypatch):
    """호출 실패는 0건과 구분된다(web_status=unavailable)."""
    claim = _claim_row("c001", "주장")
    calls = []

    def down(query, *, searxng_url=None, limit=3, timeout=6):
        calls.append(query)
        return [], "unavailable"

    monkeypatch.setattr(retrieval, "web_search", down)
    state = {
        "claims": [claim],
        "grades": [
            {
                "claim_id": "c001",
                "grade": "incorrect",
                "reason": "",
                "score": 0.1,
                "mode": "deterministic",
            }
        ],
        "questions": {"c001": ["CRAG"]},
        "spec": fv.resolve_spec(
            {"allow_web": True, "searxng_url": "http://searx.test", "skip_llm": True}
        ),
        "budget": _budget(),
        "summary": {"web_calls": 0, "web_calls_by_claim": {}, "web_status": "ok"},
    }

    out = fv.retrieve_web_node(state)

    assert calls == ["CRAG"]
    assert out["summary"]["web_status"] == "unavailable"
    assert out["evidence"] == []


# ---------------------------------------------------------------------------
# GRAPH-165 F3 — L3: 웹 비활성 결정론 경로
# ---------------------------------------------------------------------------


def test_web_disabled_path_is_deterministic_and_records_status(
    fake_wiki_root, monkeypatch, tmp_path, no_network
):
    monkeypatch.setenv("SONAGI_OUT_ROOT", str(tmp_path / "out"))
    payload = {
        "draft": DRAFT_WITH_SENTINEL,
        "spec": _spec(
            skip_llm=True,
            allow_web=False,
            vault_root=str(fake_wiki_root),
            max_claims=20,
        ),
    }

    first = _run(payload, "f3-det-1")
    second = _run(payload, "f3-det-2")

    assert first["report_md"] == second["report_md"]
    assert first["digest"] == second["digest"]
    assert first["summary"]["web_status"] == "disabled"
    assert first["summary"]["web_calls"] == 0
    assert first["summary"]["followup_claims"] == []
    assert verify_contract(fv.CONTRACT, first).ok
    assert verify_contract(fv.CONTRACT, second).ok
