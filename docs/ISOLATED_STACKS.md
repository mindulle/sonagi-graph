# 사이드바이사이드 LangGraph 스택 — Redis 큐 격리 (GRAPH-143 §5b)

운영 `:8123` 스택 옆에서 리허설·검증용 LangGraph API를 띄울 때, 그 스택의
스레드가 **운영 워커에서 실행(claim)되면 안 된다**. 이 문서는 왜 그런 사고가
났는지, LangGraph Server가 실제로 지원하는 격리 수단이 무엇인지, 이 저장소가
어떻게 고정했는지 적는다.

## 1. 사고 (실측)

`langgraph up`이 생성하는 기본 compose는 API 서비스 환경에 다음을 넣는다.

```yaml
langgraph-api:
  environment:
    REDIS_URI: redis://langgraph-redis:6379
    POSTGRES_URI: postgres://...langgraph-postgres:5432/postgres...
```

`langgraph-redis`는 **compose 프로젝트마다 같은 별칭**이다. 운영 스택과 같은
호스트·같은 도커 네트워크에 두 번째 API를 띄우면서 `REDIS_URI`를 그대로 두면,
그 두 번째 인스턴스는 운영 Redis의 `run:queue:threads`에 합류한다. 운영 워커가
먼저 claim하면 리허설 스레드는 운영 API에서 9분 넘게 `pending`으로 매달린다.

HOSTANDARD 리허설(2026-12-06)에서 실제 로그:

```
sonagi-graph-langgraph-api-1  Claimed threads from queue … thread_ids=[01a24972-d432-…]
```

운영 워커가 리허설 스레드를 가져갔다. 리허설은 전용 Redis
(`hostandard-rehearsal-redis`)를 붙여 그때는 회피했다. 이 문서는 그 회피를
재사용 가능한 규약으로 만든다.

## 2. LangGraph Server가 실제로 읽는 변수

운영 이미지(`ghcr.io/mindulle/sonagi-graph`)와 LangGraph CLI 0.4.32,
`langgraph_api/config` 및 `core-api-grpc` 바이너리를 직접 확인한 결과:

| 변수 | 동작 | 근거 |
| --- | --- | --- |
| `REDIS_URI` | Redis 연결 URI. DB 번호로도 분리 가능(`…/2`). Redis Cluster는 DB 0만 | `langgraph_api/config/__init__.py:219` |
| `REDIS_KEY_PREFIX` | **같은 Redis를 여러 배포가 공유할 때 키 접두사**(기본 `''`) | 위 파일 `:233`, `core-api-grpc`의 `keyPrefix env:"REDIS_KEY_PREFIX"` |
| `REDIS_URI_CUSTOM` | 라이선스 배포용 커스텀 Redis | 위 파일 `:219` |

`REDIS_KEY_PREFIX`는 실제로 모든 키에 붙는다(격리 검증에서 확인):

```
probe-a:run:<id>:running
probe-a:thread:<id>:cache
probe-a:run:queue:threads
```

존재하지 않는 변수 — `LANGGRAPH_QUEUE_PREFIX`, `LANGGRAPH_REDIS_PREFIX`,
`LANGGRAPH_REDIS_*` — 는 **쓰지 않는다**. LangGraph Server는 이들을 읽지 않으므로
설정해도 조용히 무시된다.

## 3. 격리 3단 (강한 것부터)

1. **별 Redis 인스턴스 + 별 네트워크** (가장 확실). compose 프로젝트를 따로 두면
   네트워크도 따로라 `langgraph-redis` 별칭이 겹쳐도 서로 보이지 않는다.
   → `docker-compose.isolated.yml`이 이걸 한다.
2. **`REDIS_KEY_PREFIX`** — 같은 Redis를 unavoidably 공유할 때 키 네임스페이스.
   접두사가 다르면 서로 다른 큐로 보여 claim이 일어나지 않는다(실측 확인).
3. **`REDIS_URI`의 DB 번호**(`redis://host:6379/2`) — Redis Cluster에서는 불가.

운영은 (2)를 켜 두는 것이 좋다. **접두사가 있는 운영 + 접두사 없는 침입자**는
서로 다른 네임스페이스라 운영이 침입자 스레드를 claim하지 않는다(실측: 0건).
반대로 **둘 다 접두사가 없으면** 곧바로 섞인다(실측: 운영 인스턴스가 침입자
스레드를 claim).

## 4. 이 저장소의 고정

### 운영 — `docker-compose.deploy.yml`

```yaml
langgraph-api:
  environment:
    REDIS_KEY_PREFIX: ${LANGGRAPH_REDIS_KEY_PREFIX:-}
```

기본은 빈 문자열(기존 동작 유지). 켜려면 systemd 유닛에 한 줄:

```ini
# /etc/systemd/system/sonagi-graph-deploy.service
Environment=SONAGI_GRAPH_REDIS_KEY_PREFIX=sonagi-graph
```

배포 스크립트가 이 값을 `LANGGRAPH_REDIS_KEY_PREFIX`로 넘긴다
(`run_langgraph`). **켤 때는 진행 중 run이 없을 때** 재배포한다 — 네임스페이스가
바뀌면 기존 큐 키는 새 접두사에서 보이지 않는다.

### 리허설 — `docker-compose.isolated.yml`

두 값이 **필수**(`:?`)다. 하나라도 비면 compose가 즉시 실패한다 —
조용히 운영 큐에 합류하는 사고를 막는 게 이 파일의 목적이다.

```bash
export LANGGRAPH_ISOLATED_PROJECT=sonagi-rehearsal
export LANGGRAPH_REDIS_KEY_PREFIX=rehearsal-1
export REHEARSAL_DB_URI='postgres://postgres:postgres@langgraph-postgres:5432/rehearsal?sslmode=disable'

langgraph up -p 8124 \
  --postgres-uri "$REHEARSAL_DB_URI" \
  -d docker-compose.isolated.yml \
  --no-pull --wait
```

- 프로젝트가 다르므로 네트워크가 따로다 → 전용 `langgraph-redis`.
- Postgres는 같은 서버의 **다른 DB**(`--postgres-uri`)를 쓴다. 운영 DB를 쓰지 않는다.
- `N_WORKERS=1`, `N_JOBS_PER_WORKER=4`로 호스트 자원을 지킨다.

### 확인

리허설 Redis에 키가 생기는지, 운영 Redis에 새 키가 생기지 않는지 본다.

```bash
# 리허설 컨테이너의 Redis를 찾아 키 확인 (프로젝트 접두사가 붙는다)
docker exec sonagi-rehearsal-langgraph-redis-1 redis-cli --scan | head

# 운영 Redis에 리허설 흔적이 없어야 한다
docker exec sonagi-graph-langgraph-redis-1 redis-cli --scan | grep rehearsal || echo "운영 격리 OK"
```

## 5. 회귀 방지

- `test_compose_isolation.py` — 필수 변수(`:?`), 발명 변수 금지, `docker compose
  config` 병합 결과(접두사 주입·기본값)를 검증한다.
- `deploy/test_deploy_script.py::test_redis_key_prefix_is_forwarded` — 배포
  스크립트가 접두사를 compose로 넘기는지 확인한다.
- 격리 자체(별 스택이 서로 claim하지 않음)는 호스트에서 수동 실측으로 확인했다:
  접두사 없이 두 인스턴스 → 운영이 침입자 스레드 claim(1건);
  접두사를 나눈 두 인스턴스 → 0건; 접두사 운영 + 무접두사 침입자 → 0건.
