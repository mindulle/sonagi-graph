"""사이드바이사이드 LangGraph 스택의 Redis 큐 격리 계약(GRAPH-143 §5b).

리허설에서 두 번째 API 컨테이너가 운영 Redis(`redis://langgraph-redis:6379`)를
그대로 가리켜 운영 워커가 리허설 스레드를 claim하는 사고가 났다. 이 테스트는
그 사고가 조용히 재발하지 않도록 compose 파일과 문서의 계약을 고정한다.

- `docker-compose.isolated.yml`: 프로젝트·접두사가 **필수**(`:?`)라 빠지면 즉시 실패.
- `docker-compose.deploy.yml`: 접두사를 env로 받되 기본값은 빈 문자열(기존 동작).
- 두 파일이 LangGraph Server가 실제로 읽는 변수(`REDIS_KEY_PREFIX`)만 쓴다.

docker가 있으면 `docker compose config`로 병합 결과까지 확인한다(없으면 skip).
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
ISOLATED = ROOT / "docker-compose.isolated.yml"
DEPLOY = ROOT / "docker-compose.deploy.yml"

DOCKER = shutil.which("docker")
HAS_COMPOSE = False
if DOCKER:
    probe = subprocess.run(
        ["docker", "compose", "version"], capture_output=True, text=True
    )
    HAS_COMPOSE = probe.returncode == 0


def _compose_config(files, env=None):
    base = subprocess.run(
        [
            "docker",
            "compose",
            "--project-directory",
            str(ROOT),
            "-f",
            str(files[0]),
            "-f",
            str(files[1]),
            "config",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    return base


@pytest.fixture()
def minimal_base(tmp_path):
    """`langgraph up`이 만드는 최소 compose 모양(redis + api)."""
    path = tmp_path / "base.yml"
    path.write_text(
        (
            "services:\n"
            "  langgraph-redis:\n"
            "    image: redis:6\n"
            "  langgraph-api:\n"
            "    image: img:test\n"
            "    ports: ['8124:8000']\n"
            "    environment:\n"
            "      REDIS_URI: redis://langgraph-redis:6379\n"
            "      POSTGRES_URI: postgres://postgres:postgres@langgraph-postgres:5432/postgres?sslmode=disable\n"
        ),
        encoding="utf-8",
    )
    return path


def test_isolated_requires_project_and_prefix_textually():
    text = ISOLATED.read_text(encoding="utf-8")
    # 둘 다 `:?` 로 강제한다 — 비면 compose가 즉시 실패한다.
    assert "${LANGGRAPH_ISOLATED_PROJECT:?" in text
    assert "${LANGGRAPH_REDIS_KEY_PREFIX:?" in text
    # 운영 Redis 별칭을 그대로 쓰지 않는다(별칭이 아니라 주석/문서에만 등장).
    assert "REDIS_URI: redis://langgraph-redis:6379" in text


def test_isolated_uses_only_supported_env_vars():
    text = ISOLATED.read_text(encoding="utf-8")
    # LangGraph Server가 실제로 읽는 변수만 쓴다(문서·이미지 바이너리 확인).
    # 주석이 아니라 실제 설정 라인에 REDIS_KEY_PREFIX가 있어야 한다.
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    config = "\n".join(lines)
    assert "REDIS_KEY_PREFIX: ${LANGGRAPH_REDIS_KEY_PREFIX:" in config
    # 발명한 변수를 실제 설정에 쓰지 않는다(주석 설명은 허용).
    for invented in ("LANGGRAPH_QUEUE_PREFIX", "LANGGRAPH_REDIS_PREFIX"):
        assert f"{invented}:" not in config


def test_deploy_prefix_defaults_to_empty_but_is_wired():
    text = DEPLOY.read_text(encoding="utf-8")
    assert "REDIS_KEY_PREFIX: ${LANGGRAPH_REDIS_KEY_PREFIX:-}" in text


@pytest.mark.skipif(not HAS_COMPOSE, reason="docker compose 없음")
def test_isolated_merge_keeps_namespace_authored(minimal_base, tmp_path):
    import os

    env = dict(os.environ)
    env["LANGGRAPH_ISOLATED_PROJECT"] = "iso-probe"
    env["LANGGRAPH_REDIS_KEY_PREFIX"] = "rehearsal-1"
    result = _compose_config((minimal_base, ISOLATED), env=env)
    assert result.returncode == 0, result.stderr
    assert "name: iso-probe" in result.stdout
    assert "REDIS_KEY_PREFIX: rehearsal-1" in result.stdout
    assert 'N_JOBS_PER_WORKER: "4"' in result.stdout


@pytest.mark.skipif(not HAS_COMPOSE, reason="docker compose 없음")
def test_isolated_merge_fails_without_prefix(minimal_base):
    import os

    env = dict(os.environ)
    env.pop("LANGGRAPH_REDIS_KEY_PREFIX", None)
    env["LANGGRAPH_ISOLATED_PROJECT"] = "iso-probe"
    result = _compose_config((minimal_base, ISOLATED), env=env)
    assert result.returncode != 0
    assert "LANGGRAPH_REDIS_KEY_PREFIX" in (result.stderr + result.stdout)


@pytest.mark.skipif(not HAS_COMPOSE, reason="docker compose 없음")
def test_deploy_merge_defaults_to_no_prefix(minimal_base):
    import os

    env = dict(os.environ)
    env.pop("LANGGRAPH_REDIS_KEY_PREFIX", None)
    result = _compose_config((minimal_base, DEPLOY), env=env)
    assert result.returncode == 0, result.stderr
    assert 'REDIS_KEY_PREFIX: ""' in result.stdout


@pytest.mark.skipif(not HAS_COMPOSE, reason="docker compose 없음")
def test_deploy_merge_applies_prefix(minimal_base):
    import os

    env = dict(os.environ)
    env["LANGGRAPH_REDIS_KEY_PREFIX"] = "sonagi-graph"
    result = _compose_config((minimal_base, DEPLOY), env=env)
    assert result.returncode == 0, result.stderr
    assert "REDIS_KEY_PREFIX: sonagi-graph" in result.stdout
