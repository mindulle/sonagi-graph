"""graphs.llm 단위 테스트 — 표준 OpenAI 호환 직접 설정(프록시 없음).

검증 축:
- 키가 없으면 import·compile은 되고, 실제 호출 시점에만 `LLMNotConfigured`가 난다.
- 키가 있으면 직접 클라이언트(모델·엔드포인트)가 의도대로 만들어진다(네트워크 없음).
- `skip_llm=True` 결정론 경로는 키가 없어도 LLM을 부르지 않는다.
"""

from __future__ import annotations

import pytest

from graphs import llm as llm_mod


@pytest.fixture(autouse=True)
def _no_provider_env(monkeypatch):
    """테스트가 호스트의 실제 키·엔드포인트를 보지 않게 한다."""
    for name in (
        "OPENAI_API_KEY",
        "LLM_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
        "SONAGI_LLM_MODEL",
        "EDITORIAL_LLM_MODEL",
        "ERROR_TRIAGE_LLM_MODEL",
        "SOURCE_VERIFICATION_LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


def test_chat_model_raises_clean_error_without_key(monkeypatch):
    """키가 없으면 네트워크 호출 전에 원인·해결책이 담긴 예외를 던진다."""
    with pytest.raises(llm_mod.LLMNotConfigured) as excinfo:
        llm_mod.chat_model("ERROR_TRIAGE_LLM_MODEL")
    message = str(excinfo.value)
    assert "OPENAI_API_KEY" in message
    assert "skip_llm" in message


def test_is_llm_configured_reads_key_aliases(monkeypatch):
    assert llm_mod.is_llm_configured() is False
    monkeypatch.setenv("LLM_API_KEY", "alias-key")
    assert llm_mod.is_llm_configured() is True


def test_llm_config_model_precedence(monkeypatch):
    """모델 우선순위: 그래프별 env > default_model > SONAGI_LLM_MODEL > 기본값."""
    assert llm_mod.llm_config()["model"] == llm_mod.DEFAULT_MODEL

    monkeypatch.setenv("SONAGI_LLM_MODEL", "shared-model")
    assert llm_mod.llm_config()["model"] == "shared-model"
    assert llm_mod.llm_config(default_model="code-default")["model"] == "code-default"

    monkeypatch.setenv("EDITORIAL_LLM_MODEL", "graph-model")
    cfg = llm_mod.llm_config("EDITORIAL_LLM_MODEL", default_model="code-default")
    assert cfg["model"] == "graph-model"


def test_llm_config_reports_unconfigured_without_key():
    cfg = llm_mod.llm_config()
    assert cfg["configured"] is False
    assert cfg["api_key_env"] == "OPENAI_API_KEY"


def test_chat_model_builds_direct_client(monkeypatch):
    """키가 있으면 프록시가 아닌 직접 엔드포인트로 ChatOpenAI를 만든다."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("EDITORIAL_LLM_MODEL", "direct-model")

    client = llm_mod.chat_model("EDITORIAL_LLM_MODEL", temperature=0.2, timeout=12)

    assert client.model_name == "direct-model"
    assert str(client.openai_api_base) == "https://example.test/v1"
    assert client.temperature == 0.2
    assert client.request_timeout == 12


def test_chat_model_omits_base_url_when_unset(monkeypatch):
    """엔드포인트 미설정이면 SDK 기본값(api.openai.com)을 그대로 쓴다."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    client = llm_mod.chat_model("ERROR_TRIAGE_LLM_MODEL")

    assert client.openai_api_base is None or "openai.com" in str(client.openai_api_base)


def test_no_proxy_defaults_leak(monkeypatch):
    """게이트웨이 주소·더미 키가 기본값으로 남아 있지 않다."""
    source = llm_mod.__file__
    text = open(source, encoding="utf-8").read()
    assert "38107" not in text
    assert "dummy" not in text
    assert "CLIProxyAPI" not in text


def test_skip_llm_path_never_touches_llm():
    """`skip_llm=True` 결정론 경로는 LLM 설정 없이 끝난다."""
    from graphs import entry_pack_graph as ep

    state = {
        "brief": "차분한 브랜드 — 미니멀",
        "spec": {"skip_llm": True},
        "ir": {"tones": ["차분"], "media": "web", "purpose": "랜딩"},
    }
    result = ep.direction_node(state)

    assert result["status"] == "directions_fallback"
    assert result["directions"]
