"""LLM 클라이언트 팩토리 — 표준 OpenAI 호환 직접 설정.

사내 LLM 게이트웨이를 경유하지 않는다. 그래프는 표준 환경 변수로
LLM 제공자에 **직접** 붙는다. 게이트웨이 주소·더미 키 같은 하드코딩 기본값은 없다.

환경 변수
    OPENAI_API_KEY    필수. 제공자 API 키 (`LLM_API_KEY` 별칭도 읽는다)
    OPENAI_BASE_URL   선택. OpenAI 호환 엔드포인트(DeepSeek·vLLM 등).
                      미지정 시 SDK 기본값(api.openai.com/v1)을 쓴다.
    SONAGI_LLM_MODEL  선택. 그래프별 기본 모델(미지정 시 gpt-4o-mini)
    <MODEL_ENV>       그래프별 모델명 오버라이드(예: EDITORIAL_LLM_MODEL)

설정이 없으면 `LLMNotConfigured`를 던진다. 결정론 경로(`skip_llm=true`)는
LLM을 아예 부르지 않으므로 이 예외를 만나지 않는다.
"""

import os
from typing import Any, Dict, Optional

from langchain_openai import ChatOpenAI

DEFAULT_MODEL = "gpt-4o-mini"


class LLMNotConfigured(RuntimeError):
    """LLM 제공자 설정이 없을 때. 메시지에 필요한 환경 변수를 담는다."""


def _api_key() -> Optional[str]:
    """제공자 API 키. 빈 문자열은 미설정으로 본다."""
    for name in ("OPENAI_API_KEY", "LLM_API_KEY"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return None


def _base_url() -> Optional[str]:
    """OpenAI 호환 엔드포인트. 미지정이면 SDK 기본값을 쓴다."""
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return None


def llm_config(
    model_env: Optional[str] = None, default_model: Optional[str] = None
) -> Dict[str, Any]:
    """해석된 LLM 설정을 돌려준다. 키가 없으면 빈 dict에 가까운 `configured=False`."""
    model = None
    if model_env:
        model = (os.environ.get(model_env) or "").strip() or None
    model = (
        model
        or default_model
        or (os.environ.get("SONAGI_LLM_MODEL") or "").strip()
        or DEFAULT_MODEL
    )
    return {
        "configured": _api_key() is not None,
        "model": model,
        "base_url": _base_url(),
        "api_key_env": "OPENAI_API_KEY",
    }


def is_llm_configured() -> bool:
    """LLM 호출이 가능한 설정이 있는지(키 존재 여부)만 본다. 네트워크는 건드리지 않는다."""
    return _api_key() is not None


def chat_model(
    model_env: str,
    default_model: Optional[str] = None,
    temperature: float = 0.1,
    timeout: int = 45,
    max_retries: int = 1,
) -> ChatOpenAI:
    """`model_env`에 지정된 모델명으로 직접 연결 클라이언트를 만든다.

    설정이 없으면 `LLMNotConfigured`를 던진다 — 네트워크 호출 전에 실패해
    원인(누락된 환경 변수)이 로그에 그대로 남는다.
    """
    key = _api_key()
    if not key:
        raise LLMNotConfigured(
            "LLM 제공자가 설정되지 않았습니다. OPENAI_API_KEY(또는 LLM_API_KEY)를 "
            "설정하거나, 결정론 실행이면 spec.skip_llm=true를 쓰세요. "
            f"선택: OPENAI_BASE_URL, SONAGI_LLM_MODEL, {model_env}."
        )
    kwargs: Dict[str, Any] = {
        "model": llm_config(model_env, default_model)["model"],
        "temperature": temperature,
        "api_key": key,
        "timeout": timeout,
        "max_retries": max_retries,
    }
    base_url = _base_url()
    if base_url:
        kwargs["base_url"] = base_url
    return ChatOpenAI(**kwargs)


def wiki_dir() -> str:
    """검증 리포트를 저장할 위키 루트. 기본값은 이 호스트의 llm-wiki."""
    return os.environ.get("SONAGI_WIKI_DIR", "/home/ubuntu/llm-wiki")
