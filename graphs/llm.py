"""LLM 클라이언트 팩토리 — 표준 OpenAI 호환 직접 설정.

사내 LLM 게이트웨이를 경유하지 않는다. 그래프는 표준 환경 변수로
LLM 제공자에 **직접** 붙는다. 게이트웨이 주소·더미 키 같은 하드코딩 기본값은 없다.

환경 변수
    OPENAI_API_KEY    필수. 제공자 API 키 (`LLM_API_KEY` 별칭도 읽는다)
    OPENAI_BASE_URL   선택. OpenAI 호환 엔드포인트(DeepSeek·vLLM 등).
                      미지정 시 SDK 기본값(api.openai.com/v1)을 쓴다.
    SONAGI_LLM_MODEL  선택. 그래프별 기본 모델(미지정 시 gpt-4o-mini)
    <MODEL_ENV>       그래프별 모델명 오버라이드(예: EDITORIAL_LLM_MODEL)

노드 역할(정적 2티어)
    사실검증(fact_verification)은 노드 역할별로 모델을 고정 배치한다(F3/GRAPH-165).
    동적 RouteLLM 라우터가 **아니라** env·spec 우선순위만 보는 얇은 헬퍼다.
    추출(분해·질의·등급)은 저가, 판정은 상위라는 배치를 코드가 아니라
    설정으로 바꾼다.

    FACTCHECK_EXTRACT_LLM_MODEL   extract/grade 역할
    FACTCHECK_VERIFY_LLM_MODEL    verify 역할
    FACT_VERIFICATION_LLM_MODEL   그래프 전체 폴백
    spec.model_roles[role]        실행별 오버라이드(가장 강함)

    `node_model("verify")`는 위 순서로 모델을 해석하고, 아무것도 없으면
    기존 `chat_model` 우선순위(`SONAGI_LLM_MODEL` → 기본값)로 폴백한다.
    따라서 설정이 없을 때의 동작은 이 헬퍼 도입 전과 100% 같다(하위 호환).

설정이 없으면 `LLMNotConfigured`를 던진다. 결정론 경로(`skip_llm=true`)는
LLM을 아예 부르지 않으므로 이 예외를 만나지 않는다.
"""

import os
from typing import Any, Dict, Iterable, Optional, Tuple

from langchain_openai import ChatOpenAI

DEFAULT_MODEL = "gpt-4o-mini"

#: 노드 역할 → 역할별 모델 env. 사실검증 2티어 배치의 정본이다.
#: `grade`는 추출 티어(저가)에 묶는다 — CRAG 등급은 라우팅용이라
#: 최종 판정(`verify`)보다 싼 모델이면 충분하다.
ROLE_MODEL_ENVS: Dict[str, str] = {
    "extract": "FACTCHECK_EXTRACT_LLM_MODEL",
    "grade": "FACTCHECK_EXTRACT_LLM_MODEL",
    "verify": "FACTCHECK_VERIFY_LLM_MODEL",
}

#: 그래프 전체 폴백 env. 역할 env가 비었을 때만 본다.
GRAPH_MODEL_ENVS: Dict[str, Tuple[str, ...]] = {
    "FACTCHECK": ("FACT_VERIFICATION_LLM_MODEL",),
}

#: `chat_model("")`처럼 "설정된 적 없는 env 이름"을 넘겨 default_model을 쓰게 한다.
_UNSET_MODEL_ENV = "SONAGI_LLM_ROLE_UNSET"

ROLE_NAMES: Tuple[str, ...] = ("extract", "grade", "verify")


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


def _env_value(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    value = (os.environ.get(name) or "").strip()
    return value or None


def role_model_env(role: str, *, graph_env: str = "FACTCHECK") -> str:
    """역할 env 이름. 알 수 없는 역할은 `{graph_env}_{ROLE}_LLM_MODEL`로 일반화한다."""
    known = ROLE_MODEL_ENVS.get(role)
    if known:
        return known
    return f"{graph_env}_{role.upper()}_LLM_MODEL"


def graph_model_envs(graph_env: str = "FACTCHECK") -> Tuple[str, ...]:
    """그래프 전체 폴백 env 후보(존재하는 것만 우선순위대로)."""
    specific = GRAPH_MODEL_ENVS.get(graph_env)
    if specific:
        return specific
    return (f"{graph_env}_LLM_MODEL",)


def _override_model(role: str, overrides: Optional[Dict[str, Any]]) -> Optional[str]:
    if not isinstance(overrides, dict):
        return None
    value = overrides.get(role)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def resolve_model_role(
    role: str,
    *,
    graph_env: str = "FACTCHECK",
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Optional[str]]:
    """역할 모델을 해석한다(우선순위 고정, 네트워크 없음).

    1. `overrides[role]` (spec.model_roles) — 비어 있지 않을 때만
    2. 역할 env (`FACTCHECK_EXTRACT_LLM_MODEL` / `FACTCHECK_VERIFY_LLM_MODEL`)
    3. 그래프 폴백 env (`FACT_VERIFICATION_LLM_MODEL`)
    4. 전역 `SONAGI_LLM_MODEL`
    5. 기본값(`DEFAULT_MODEL`)

    반환은 `{"model", "source", "env"}`. `source`는 위 번호의 출처 이름이다.
    """
    override = _override_model(role, overrides)
    if override:
        return {"model": override, "source": "override", "env": "spec.model_roles"}

    env_name = role_model_env(role, graph_env=graph_env)
    value = _env_value(env_name)
    if value:
        return {"model": value, "source": "role_env", "env": env_name}

    for fallback in graph_model_envs(graph_env):
        value = _env_value(fallback)
        if value:
            return {"model": value, "source": "graph_env", "env": fallback}

    shared = _env_value("SONAGI_LLM_MODEL")
    if shared:
        return {"model": shared, "source": "global", "env": "SONAGI_LLM_MODEL"}

    return {"model": DEFAULT_MODEL, "source": "default", "env": None}


def node_model(
    role: str,
    *,
    graph_env: str = "FACTCHECK",
    overrides: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> ChatOpenAI:
    """노드 역할(`extract`/`grade`/`verify`)에 배정된 모델 클라이언트를 만든다.

    정적 2티어 라우팅이다 — 난이도 분류기(동적 RouteLLM)가 아니라
    설정 해석 순서만 고정한다. 설정이 하나도 없으면 `chat_model`의 기존
    기본 해석과 동일하게 동작한다(하위 호환). `kwargs`는 `chat_model`에
    그대로 전달한다(`temperature`, `timeout`, `max_retries`).
    """
    resolved = resolve_model_role(role, graph_env=graph_env, overrides=overrides)
    return chat_model(_UNSET_MODEL_ENV, default_model=resolved["model"], **kwargs)


def resolve_model_roles(
    roles: Iterable[str] = ROLE_NAMES,
    *,
    graph_env: str = "FACTCHECK",
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """여러 역할의 모델명만 요약한다(summary.model_roles_used용)."""
    return {
        role: str(
            resolve_model_role(role, graph_env=graph_env, overrides=overrides)["model"]
        )
        for role in roles
    }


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
