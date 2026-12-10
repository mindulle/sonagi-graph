"""fact_verification (GRAPH-163 / F1) 검증 — L1·L2·L3.

L1은 순수 함수(문장 분리·휴리스틱·필터·경로 가드·URL 정규화·리포트·계약)를,
L2는 tmp 볼트 + `rg`/파이썬 폴백 + `skip_llm=True` 그래프 전체를, L3은 같은
입력 2회 → 바이트 동일 리포트 해시를 확인한다. 네트워크·API 키 없이 돈다.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from graphs import fact_verification_graph as fv
from graphs.adapters import retrieval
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
# L1 — URL 정규화·evidence 중복·웹 상태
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
# L1 — 리포트 포맷·산출물 계약·no_claims
# ---------------------------------------------------------------------------


def test_report_format_and_contract_verify():
    result = fv.graph.invoke(
        {"draft": DRAFT, "spec": {"skip_llm": True, "allow_web": False}}
    )

    report = result["report_md"]
    assert report.startswith("# 팩트체크 인벤토리")
    assert "## 검증 가능한 주장" in report
    assert "| # | ID | 유형 | 주장 | 원문 근거 |" in report
    assert "## 제외된 비검증 문장" in report
    assert "## 요약" in report
    assert "```python" not in report
    assert "print(" not in report
    assert "이 접근은 매우 아름답다" in report  # 제외 목록에는 남는다
    assert result["status"] == "inventory"

    summary = result["summary"]
    for key in (
        "claims_total",
        "claims_verifiable",
        "rejected_count",
        "llm_calls",
        "web_calls",
        "decompose_fallback",
    ):
        assert key in summary
    assert summary["llm_calls"] == 0
    assert summary["web_calls"] == 0
    assert summary["decompose_fallback"] is True
    assert (
        summary["claims_total"] == summary["claims_verifiable"] == len(result["claims"])
    )

    verified = verify_contract(fv.CONTRACT, result)
    assert verified.ok, verified.to_dict()
    assert set(verified.checks) == {"claim_ids", "max_claims", "separation", "outputs"}


def test_opinion_only_draft_is_no_claims():
    result = fv.graph.invoke(
        {
            "draft": "이 제품은 아름답다. 우리는 더 나아가야 한다.",
            "spec": {"skip_llm": True},
        }
    )

    assert result["claims"] == []
    assert result["status"] == "no_claims"
    assert "검증 가능한 주장이 없다." in result["report_md"]
    assert verify_contract(fv.CONTRACT, result).ok


def test_decompose_falls_back_when_llm_fails(monkeypatch):
    def boom(draft):
        raise RuntimeError("LLM 장애")

    monkeypatch.setattr(fv, "_llm_raw_claims", boom)

    result = fv.graph.invoke({"draft": DRAFT, "spec": {"skip_llm": False}})

    assert result["summary"]["decompose_fallback"] is True
    assert result["summary"]["llm_calls"] == 1
    assert result["claims"], "결정론 폴백이 주장을 만들어야 한다"


# ---------------------------------------------------------------------------
# L2 — tmp 볼트 검색 (rg + 순수 파이썬 폴백) + 그래프 E2E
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


def test_full_graph_with_draft_path_offline(fake_wiki_root, no_network):
    draft_path = fake_wiki_root / "03_Resources" / "crag.md"

    result = fv.graph.invoke(
        {
            "draft_path": str(draft_path),
            "spec": {
                "skip_llm": True,
                "allow_web": False,
                "max_claims": 10,
                "allowed_roots": [str(fake_wiki_root)],
            },
        }
    )

    assert result["title"] == "crag"
    assert result["claims"]
    assert result["status"] == "inventory"
    assert all(claim["source_span"] in result["draft"] for claim in result["claims"])
    assert verify_contract(fv.CONTRACT, result).ok


# ---------------------------------------------------------------------------
# L3 — 결정론
# ---------------------------------------------------------------------------


def test_offline_report_is_byte_identical():
    payload = {
        "draft": DRAFT,
        "spec": {"skip_llm": True, "allow_web": False, "max_claims": 20},
    }

    first = fv.graph.invoke(payload)
    second = fv.graph.invoke(payload)

    first_hash = hashlib.sha256(first["report_md"].encode("utf-8")).hexdigest()
    second_hash = hashlib.sha256(second["report_md"].encode("utf-8")).hexdigest()

    assert first_hash == second_hash
    assert first["claims"] == second["claims"]
    assert first["summary"] == second["summary"]
