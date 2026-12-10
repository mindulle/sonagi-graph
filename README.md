# Sonagi Graph

Sonagi 생태계의 다양한 에이전틱 그래프(Agentic Graphs)를 정의하고 관리하는 독립 저장소입니다.

## 아키텍처 개요

- **LangGraph** 기반의 Python 코드로 워크플로우를 설계합니다.
- `llmops-instance` 서버에 배포되어 백그라운드 워커로 작동합니다.
- **Kimaki**를 통해 모니터링·제어(HITL)·오케스트레이션이 이루어지도록 설계되어 있으나, 그래프 재개(resume) 연동은 아직 구현되지 않았습니다.

## 등록된 그래프

`langgraph.json`이 실행 단위다. 각 파일은 `graph`라는 이름으로 컴파일된 그래프를 노출한다.

| 그래프 | 파일 | 하는 일 | 외부 의존 | HITL |
| --- | --- | --- | --- | --- |
| `error_triage` | `graphs/error_triage_graph.py` | 센트리 오류 트리아지 | LLM (OpenAI 호환) | – |
| `market_intelligence` | `graphs/market_intelligence_graph.py` | 시장 신호 수집·분석 → DB 적재 | LLM (OpenAI 호환), `requests` | `loader` 직전 |
| `design_ops` | `graphs/design_ops_graph.py` | ArtCraft 시안 3안 → 선택 | `vectorcraft-cli` | `publish` 직전 |
| `design_token_sync` | `graphs/design_token_sync_graph.py` | 토큰 정본 → 소비처 컴파일 | `sonagi-assets`, MDS | 승인 게이트 |
| `video_ops` | `graphs/video_ops_graph.py` | EffectCraft 모션 + FilmCraft 컷편집 → CDN | `effectcraft-cli`, `filmcraft-cli` | `export_and_publish` 직전 |
| `editorial_verification` | `graphs/editorial_verification_graph.py` | 학술·논리·미학·다이어그램 4대 크리틱 → 판정 | LLM (OpenAI 호환) | `vault_loader` 직전 |
| `visual_consistency` | `graphs/visual_consistency_graph.py` | 벡터·모션·이미지 3대 크리틱 → 판정 | LLM (OpenAI 호환) | `vault_loader` 직전 |
| `entry_pack` | `graphs/entry_pack_graph.py` | 브리프 → 지식(SearXNG·위키) → 방향 → 변주(N) → 렌더·린트 → 선택(HITL) → PNG/JPG·목업. `spec.profile`로 web/print/brand 선택 | `sonagi-assets` 렌더러, `SearXNG`, LLM | `hitl` 직전 |
| `copywriting_craft` | `graphs/copywriting_craft_graph.py` | 클리셰 필터 → 오감 주입 → 카피 3안 | LLM (OpenAI 호환) | `hitl_checkpoint` 직전 |
| `knowledge_harvester` | `graphs/knowledge_harvester_graph.py` | 공공 오픈 데이터 6곳 → 위키 카탈로그 | 공개 API (키 불필요) | – |
| `source_verification` | `graphs/source_verification_graph.py` | SearXNG 검색 → LLM 신뢰도 심사 → 볼트 | 로컬 `SearXNG`, LLM (OpenAI 호환) | `loader` 직전 |
| `fact_verification` | `graphs/fact_verification_graph.py` | 글 → 원자 주장 인벤토리(F1) → 초안을 가린 독립 검증(CoVe·F2) + CRAG 웹 라우팅·SAFE 후속 검색(F3) + 볼트 우선 검색. `skip_llm=true`면 결정론으로 끝까지 돈다 | LLM (OpenAI 호환, 선택), 볼트(`rg`), `SearXNG`(HTTP) | `write_report` 직전 |
| `scene3d_craft` | `graphs/scene3d_craft_graph.py` | Thinking in Blender 4단계(clay 형태 잠금 → 카메라 → 재질 → 조명+Draco GLB) + 4뷰 VLM 비평. `hitl` normal/strict/auto, `skip_llm=true`면 결정론 `rules_only` | `blender_runner`(gp66 SSH), `scene3d_audit`, LLM (비전, 선택) | `clay_hitl` · `final_hitl` 직전 |

브랜드 마크·패키지 시리즈는 독립 그래프가 아니라 `entry_pack`의 `brand` profile
(`spec.profile="brand"`)이다. 렌더·린트 파이프라인은 `graphs/adapters/assets.py`가,
마크 검토(context_test·critic·print_prep)와 시리즈 배치는
`graphs/profiles/brand.py`의 `review()`·`series_*`가 맡는다
(`docs/GRAPH_REGISTRY.md` §1·§5).

`brand.mode`는 두 갈래다. `existing`(기본)은 사용자가 만든 SVG(`mark_path`)를
정규화·아웃라인·게이트·팩한다. `explore`는 브리프에서 **새 마크 방향 6개**를
시드 결정론으로 만들고, 후보별 게이트를 건 뒤 HITL에서 고른 하나로 브랜드 킷
(아이콘·락업·PDF)을 만든다(`graphs/brand_marks.py`, §8.4.1).

```bash
python3 scripts/graph_cli.py run entry_pack --input \
  '{"brief":"민들레 — 차분한 스튜디오","spec":{"profile":"brand","brand":{"mode":"explore","brief":"민들레 — 차분한 스튜디오","candidates":6}}}' \
  --wait
```

### 서버에서 실행하고 Kimaki로 승인하기

배포된 LangGraph 서버(`:8123`)는 그래프를 assistant로 노출한다. `scripts/graph_cli.py`는
서버 HTTP API만 쓰므로, 그래프 코드를 import하지 않고 Kimaki/Discord 세션에서 그대로 호출할 수 있다.

```bash
python3 scripts/graph_cli.py list
python3 scripts/graph_cli.py run error_triage \
    --input '{"messages":[{"role":"user","content":"TypeError: ..."}]}' --wait
# HITL 그래프는 여기서 멈추고 thread_id를 출력한다
python3 scripts/graph_cli.py status <thread_id>
python3 scripts/graph_cli.py approve <thread_id> --graph copywriting_craft \
    --values '{"selected_option_index":1}' --wait
python3 scripts/graph_cli.py approve <thread_id> --graph entry_pack \
    --values '{"selection":["forest-paper-desktop-light"]}' \
    --tag 차분함 --tag 여백 --reason "빈 공간이 편안해서" --wait
python3 scripts/graph_cli.py decisions --last 5
python3 scripts/graph_cli.py taste
```

`LANGGRAPH_URL`로 서버 주소를 바꾼다(기본 `http://127.0.0.1:8123`).

### 취향 기록 (GRAPH-35)

`approve`가 성공하면 그 선택을 `SONAGI_TASTE_DIR`(기본 `/home/ubuntu/sonagi-taste`)
아래 `decisions.jsonl`에 한 줄 덧붙인다. 무엇을 보고 무엇을 골랐는지, 왜 골랐는지가
남아 다음 실행의 순위 근거가 된다.

```bash
# 승인할 때마다 이유를 남긴다 (태그는 반복 가능)
python3 scripts/graph_cli.py approve <thread_id> --graph entry_pack \
    --values '{"selection":["variant-a"]}' \
    --tag 차분함 --tag 여백 --reason "빈 공간이 편안해서" --wait

# 최근 기록 / 요약
python3 scripts/graph_cli.py decisions --last 5 --json
python3 scripts/graph_cli.py taste
```

기록에 실패해도 승인은 그대로 진행된다(경고만 stderr). 파일은 append-only라
지난 기록을 고쳐 쓰지 않는다. 30건 미만이면 통계를 만들지 않고 `early`로 표시한다.

Kimaki 흐름:

1. 사용자가 Discord에서 "이 에러 분석해줘"라고 하면 Kimaki가
   `graph_cli.py run error_triage ... --wait`를 실행하고 리포트를 붙인다.
2. HITL 그래프는 `next=[...]`와 `thread_id`를 남긴다. Kimaki가 선택지를 보여주고,
   사용자가 고르면 `graph_cli.py approve`로 재개한다.

### 서버 배포 (호스트 자원 마운트)

`langgraph up`으로 띄운 컨테이너는 기본적으로 호스트 자원이 없다. `docker-compose.deploy.yml`이
아래를 바인드 마운트하고, 그래프별 환경 변수를 주입한다.

| 마운트 | 쓰는 그래프 |
| --- | --- |
| `/home/ubuntu/llm-wiki` | `editorial_verification`, `visual_consistency`, `knowledge_harvester`, `source_verification` |
| `/home/ubuntu/sonagi-assets` | `design_ops`, `entry_pack`, `brand.py` (카탈로그·토큰만, 라이브러리 없음) |
| `/home/ubuntu/entry_pack` | `entry_pack` 산출물. 컨테이너의 `/tmp/entry_pack`(기본 `SONAGI_ENTRY_OUT`)에 같은 디렉터리로 붙는다 |
| `~/.ssh/sonagi_render_*` → `/root/.ssh/*` (ro) | `entry_pack` 웹 렌더를 devops로 보내는 전용 키·config·known_hosts |
| `~/.local/share/fonts` → `/usr/share/fonts/local` (ro) | 브랜드 아웃라인 폰트(`brand` 프로필의 `text-to-path`) |
| `mindulle-design-system/packages/tokens` | `design_token_sync` |
| `/usr/local/bin/{filmcraft,effectcraft,vectorcraft}-cli` | `video_ops`, `design_ops`, `entry_pack` |
| `/var/www/craft-suite` | `video_ops` CDN 배포 |

`/home/ubuntu/sonagi-assets`에는 카탈로그·토큰·스타일만 둔다. **자산 라이브러리
(7.2GB)는 이 호스트에 두지 않는다** — 웹 렌더는 devops에서 돌고, 카탈로그·라이브러리는
devops의 `/srv/sonagi-assets`를 그대로 쓴다. `graphs/adapters/remote_assets.py`가
`scripts·styles·tokens·rules`만 `devops:/home/ubuntu/sonagi-entry-render`로 동기화한 뒤
레시피를 복사해 렌더하고 SVG·manifest를 되가져온다. 컨테이너에는 전용 키
(`sonagi_render_ed25519`)와 그 config·known_hosts만 `/root/.ssh`에 read-only로 붙는다.
자세한 내용과 최초 설정은 `docs/REMOTE_RENDER.md`.

카탈로그만 갱신하려면 `scripts/sync_catalog.sh`를 쓴다(라이브러리 동기화는 폐기).

`entry_pack` 산출물은 호스트와 컨테이너에서 **같은 경로**(`/home/ubuntu/entry_pack`)에
쓴다(`SONAGI_ENTRY_OUT`). 그래야 상태에 기록되는 manifest 경로를 호스트의
`scripts/graph_cli.py show <thread_id>`가 그대로 읽는다. `/tmp/entry_pack`에도 같은
디렉터리가 붙어 있어 `/tmp`를 하드코딩한 호출부도 그대로 동작한다.

폰트 마운트는 `/usr/share/fonts`(ro) **아래**로 들어가므로, 호스트에 그 디렉터리가
먼저 있어야 한다. 없으면 컨테이너가 뜨지 않는다(`read-only file system`).
호스트당 한 번만 만들면 된다.

```bash
sudo mkdir -p /usr/share/fonts/local
```

이미지에도 나눔 글꼴(`fonts-nanum`)을 넣는다(`langgraph.json`의
`dockerfile_lines`). 그래서 호스트 폰트 마운트가 없는 런타임(리허설 컨테이너,
CI, 사이드바이사이드)에서도 한글 라벨이 ▯ 두부로 떨어지지 않는다. 운영에서
호스트 마운트를 유지하면 NanumSquare가 우선 쓰이고, 없으면 이미지의 나눔으로
폴백한다.

```bash
langgraph up -p 8123 --recreate -d docker-compose.deploy.yml
```

`langgraph up`은 **attached로 뜬다**(위 `-d`는 detach가 아니라 compose 오버레이 경로다).
그 프로세스가 끝나면(셸·세션 종료, SIGINT) 스택도 같이 내려간다. 오래 띄워 둘 때는
분리해서 실행한다.

```bash
setsid nohup langgraph up -p 8123 --recreate -d docker-compose.deploy.yml \
  > /tmp/langgraph_up.log 2>&1 &

# 이미 만들어진 스택을 다시 올릴 때(재빌드 없음)
docker start sonagi-graph-langgraph-postgres-1 sonagi-graph-langgraph-redis-1
docker start sonagi-graph-langgraph-api-1
```

### 사이드바이사이드 리허설 스택 (Redis 큐 격리)

같은 호스트에 두 번째 LangGraph API를 띄울 때 `REDIS_URI`를 그대로 두면
운영 워커가 그 스레드를 claim한다. 반드시 `docker-compose.isolated.yml`로
프로젝트·Redis·키 접두사를 분리한다. 절차와 실측 근거는
`docs/ISOLATED_STACKS.md`에 있다.

```bash
LANGGRAPH_ISOLATED_PROJECT=sonagi-rehearsal \
LANGGRAPH_REDIS_KEY_PREFIX=rehearsal-1 \
langgraph up -p 8124 --postgres-uri "$REHEARSAL_DB_URI" \
  -d docker-compose.isolated.yml --no-pull --wait
```

SearXNG(`:8080`)는 Docker 브릿지 IP(`172.19.0.1`)로 접근한다. LLM은
표준 OpenAI 호환 직접 설정(`OPENAI_API_KEY`, 선택 `OPENAI_BASE_URL`)을 쓰며, 키가
없으면 LLM 노드만 `graphs.llm.LLMNotConfigured`로 실패한다.
컨테이너는 root로 돌기 때문에 마운트된 볼트·CDN에 root 소유 파일이 생긴다(필요하면 `chown`).

### Kimaki에서 그래프 쓰기

Discord 세션에서 그래프를 실행하려면 `scripts/graph_cli.py`를 쓴다. 그래프 코드를
import하지 않으므로 Kimaki가 어느 디렉터리에서 실행되든 동작한다.

```bash
# 단순 실행
python3 scripts/graph_cli.py run error_triage --input '{"messages":[{"role":"user","content":"에러"}]}' --wait

# HITL (그래프가 멈추면 thread_id가 출력된다)
python3 scripts/graph_cli.py run entry_pack --input '{"brief":"브랜드","spec":{"profile":"brand","brand":{"mark_path":"/path/mark.svg"}}}' --wait
python3 scripts/graph_cli.py approve <thread_id> --graph entry_pack --values '{"approval_status":"approved"}' --wait
```

상세 패턴은 `routines/graph-run.md`에 있다. Kimaki가 이 파일을 읽고 사용자 요청에
맞는 그래프를 선택·실행·승인한다.

### 그래프를 추가할 때

1. `graphs/<name>_graph.py`에 `graph = builder.compile(...)`를 둔다. 이름은 반드시 `graph`.
2. `langgraph.json`의 `graphs`에 `"<name>": "./graphs/<name>_graph.py:graph"`를 추가한다.
3. 사람이 개입해야 하면 `interrupt_before=[...]`를 쓰고, 재개 전에 무엇을 바꿔야 하는지 주석으로 남긴다.
4. 테스트는 `test_<name>.py`에 두고 LLM·CLI·HTTP를 monkeypatch한다. 루트 `pytest`는 오프라인으로 돈다.
   실장비가 필요한 검증은 `scripts/verify_<name>.py`로 분리한다.

## 크래프트 앱 호출 (VectorCraft)

VectorCraft는 바이너리가 **둘**이고 역할이 다르다. 헷갈리면 "왜 안 되지"에서 한 시간을 쓴다.

| 바이너리 | 용도 | 실행 조건 |
| --- | --- | --- |
| `vectorcraft` | 데스크톱 앱 · `--control PORT`로 제어 포트 개방 | **DISPLAY 필요**(없으면 winit 오류로 즉시 종료) |
| `vectorcraft-cli` | 헤드리스 자동화 | DISPLAY 불필요 |

```bash
# 문서 → PDF/PNG/vectorcraft(AST)
vectorcraft-cli convert in.svg out.pdf
vectorcraft-cli convert in.svg out.png --scale 2

# 명령 배치(구조 검사·내보내기)
vectorcraft-cli run --in in.svg --cmd document.inspect --export out.png

# 설치된 명령 749개 목록(저작·recolor 포함)
vectorcraft-cli commands | jq 'length'
```

`graphs/design_ops_graph.py`는 `shutil.which("vectorcraft-cli")`로 CLI를 찾는다.
문서 구조는 `info`가 아니라 **`run --cmd document.inspect`**로 받는다(`info`·`bench`
서브커맨드는 0.11에 없다). 응답은 JSON 한 줄씩 흘러나오므로 `step == "cmd"` 라인만 쓴다.

실측(2026-11-24, sonagi wordmark 450×116): `objects 12 · Path 9 · Compound Path 2`, 4ms.

## 시작하기

```bash
pip install langgraph-cli
langgraph up --wait --debugger-port 3000
```

## 브랜드 토큰

그래프는 팔레트를 직접 들고 있지 않는다. 색은 `sonagi-assets`의 SSOT에서 읽는다.

| SSOT                   | 내용                                         |
| ---------------------- | -------------------------------------------- |
| `tokens/semantic.json` | 팔레트(editorial·architecture)               |
| `registry/index.json`  | `tokens_version`·`ruleset_version`·스타일 수 |
| `registry/styles.json` | 스타일 `id`·축 조합                          |

```bash
export SONAGI_ASSETS_DIR=/home/ubuntu/sonagi-assets   # 기본값
```

```python
import brand

palette = brand.design_palette("architecture")  # 12개 역할, 모두 토큰 또는 파생
stamp = brand.contract()                        # 산출물에 남길 재현 좌표
style = brand.style("editorial")                # 이름 또는 style_id로 조회
```

토큰에 없는 역할은 **파생**한다(`brand.tint`/`brand.shade`). 같은 입력이면 같은
hex가 나오고, 토큰을 고치면 팔레트도 따라온다. 매핑 표는 `brand.py` docstring에 있다.

SSOT가 없으면 `BrandSourceMissing`으로 멈춘다. 조용히 기본색으로 그리지 않는다.

```bash
python3 -m pytest test_brand_tokens.py -q
```

서체와 선 두께도 같은 SSOT에서 온다.

```python
brand.typography()                 # {'display': {'stack': ..., 'family': ...}, ...}
brand.google_fonts_url({"display": "700", "mono": "600"})
brand.stroke("border-width")       # "2px"  (True 2px Stem)
brand.stroke_px("border-hairline") # 1.0
```

그래프 소스에 `Cormorant Garamond` 같은 서체 이름이나 `stroke-width="2"`를 직접
쓰지 않는다. 단, 아트워크 내부의 장식선 두께는 작품 값이므로 리터럴로 남긴다.

## Design Token Sync (토큰 정본 → 소비처 컴파일 → 사람 승인)

정본은 `@mindulle/tokens`(`mindulle-design-system/packages/tokens`, 2026-11-23
확정)이다. `sonagi-assets/tokens`는 그 투영이다. `token_sync.py`가 정본을 읽어
검사하고 소비처 산출물을 만들며, `graphs/design_token_sync_graph.py`가 그 위에
승인 게이트를 얹는다.

```
tokens/*.json ─ token_parse ─ transpile ─ ⏸ hitl_checkpoint ─ figma_bridge ─ ⏸ figma_apply
                    │            │              │                  │              │
            참조 해석·검사 4종   CSS·Tailwind   승인 → 리포트     브리지 확인     쓰기 게이트
                                 Craft 스와치                     요청+스크립트    (MCP)
```

```bash
export MDS_TOKENS_DIR=/home/ubuntu/mindulle-design-system/packages/tokens
export SONAGI_ASSETS_DIR=/home/ubuntu/sonagi-assets

python3 token_sync.py                       # 검사 + 산출물 → reports/design_tokens/
python3 -m pytest test_token_sync.py -q     # 해석·검사·결정론·그래프
python3 -m pytest test_figma_apply.py -q    # Figma 쓰기 요청·재읽기 대조
```

| 산출물                | 소비처                                                               |
| --------------------- | -------------------------------------------------------------------- |
| `mds-tokens.css`      | 웹 — `--mds-*` 변수, Light/Dark 블록                                 |
| `tailwind.tokens.cjs` | Tailwind — 색·간격·타이포                                            |
| `craft-swatches.json` | VectorCraft·DesignCraft·PhotoCraft·EffectCraft·FilmCraft 공용 팔레트 |
| `craft-swatches.svg`  | 사람 검수용 스와치 시트                                              |
| `figma-variables.js`  | Figma 콘솔용 배치 스크립트(`DRY_RUN = true` 기본)                     |
| `figma-apply-request.json` | MCP 쓰기 요청 — 컬렉션·모드 라벨·변수 hex                         |
| `token-report.json`   | 해시·검사·경고·승인 기록                                             |

**정본은 고치지 않는다.** 검사에서 나온 결함은 리포트 경고로만 남기고 MDS에서
고친다. 2026-11-24 MDS-71 수정 + 검사 계약 정리 후 실행 기준 **경고 0건, 치명 0건**:

```
before  {"leaves": 301, "resolved": 290, "unresolved": 11, "errors": 0, "warnings": 18}
after   {"leaves": 301, "resolved": 301, "unresolved": 0,  "errors": 0, "warnings": 0}
```

해소된 경고(MDS-71, `@mindulle/tokens`):

- `dangling_alias` 11 → 0 — 합성 타이포가 `{font.sans}` 대신
  `{typography.fontFamily.*}`를 쓴다. 해석 실패한 잎은 산출물에서 뺀다
  (없는 변수를 가리키는 CSS를 만들지 않는다).
- `non_dtcg_value` 4 → 0 — `state.error[-bg]`가 `var(--mds-…)` 대신
  `{semantic.<mode>.color.state.danger[-bg]}`를 쓴다.
- `projection_drift` 1 → 0 — `editorial.accent-ink`를 정본 `text.inverse`(#ffffff)에
  맞췄다(sonagi-assets).

해소된 경고(검사 계약 정리, sonagi-graph):

- `radius_layer_missing` → 검사 지점 이동. radius는 Light/Dark 분기가 없어 semantic
  레이어가 할 일이 없다(ADR 0010 2-Tier). 레이어 유무 대신 **primitive `sm/base/md`의
  값 계약(4/6/8px)** 을 본다 — 계층이 아니라 값이 계약이므로, 8px을 80px로 친 오타를
  잡는 것이 목적이다. `radius_contract_violation`(error) · `radius_contract_missing`
  (warning). `semantic.radius.*`를 만들면 `--mds-radius-*`가 primitive와 이름이
  겹치므로, 테마별 radius 요구가 생길 때 ADR 0010과 함께 연다.
- `space_half_step` → 허용. `spacing.1/3/5`(4·12·20px)는 CHARTER Pillar 2의 4px
  하프스텝이고, 4px 배수면 통과시킨다. `space_grid_violation`(6·10px 등)은 계속
  error다. 하프스텝 목록은 `detail.scales.space_grid.half_step_tokens`에 정보로 남는다.

검사 규칙과 심각도는 `token_sync.py` docstring의 표에 있다. 같은 입력이면 같은
바이트가 나오고(생성 시각·UUID 없음), `artifactSetHash`가 그 지문이다.

Figma 쓰기는 **MCP Desktop Bridge**로 한다(CDP 아님). figma-console은 local 모드에서
WebSocket 서버(`9223~9226`)를 띄우고 `/health`로 `connectedClients`를 알린다.
포트가 열려 있어도 플러그인이 안 붙으면 0이고, 그 상태의 `figma_execute`는
"No files connected"로 끝난다. 그래서 판정은 **`/health` 200 + `connectedClients>0`**
하나뿐이고, 우회 env는 두지 않는다.

```
figma_bridge ─ figma-apply-request.json  (계획 → hex·모드 라벨 요청)
             └ executeScript / readbackScript
figma_apply  ─ 브리지+승인+apply_figma 모두 참일 때만 쓰기 묶음 내보냄
MCP 쪽      ─ readback(전) → execute → readback(후) → verify_figma_readback()
```

실측(2026-11-24, `Pipeline Test` 파일): `created=29 · updated=29(재적용) · conflicts 0`,
재읽기 대조 `matched 29/29 · drift 0 · extra 0`. `python3 -m pytest test_figma_apply.py`
는 Figma 없이 모드 누락·동명 충돌·값 드리프트·잔여 변수 판정을 고정한다.

### 별칭 감사 (`figma_drift.py`, 읽기 전용)

실서비스 파일의 시맨틱 변수는 **별칭**(`state/error → state/danger → crimson/50`)이다.
값을 hex로만 비교하면 전부 `"alias"`로 읽혀 거짓 드리프트가 난다(2026-11-24 감사에서
29건). `figma_drift.py`는 별칭을 모드 이름 따라 끝까지 해석해 계획과 대조한다.

```bash
FIGMA_TOKEN=... python3 figma_drift.py --file-key AEoW19jmlUh3rFgzhhV1vH
python3 figma_drift.py --snapshot test_data/figma/snapshot_mindulle_2026-11-24.json
python3 figma_drift.py --file-key ... --json | jq .drift
```

| 종료 코드 | 의미 |
| --- | --- |
| 0 | 29/29 일치 |
| 1 | 드리프트·별칭 이상(순환·대상 없음)·모드 누락 |
| 2 | **확인 불가** — 토큰 없음/만료(401·403)/네트워크 |

**fail-closed**: 2를 0으로 바꾸지 않는다. 확인 못 한 것을 "이상 없음"으로 보고하면
감사가 없는 것보다 나쁘다.

- 스냅샷 `sonagi.figma.snapshot/1`은 컬렉션·모드를 id로 싣고 별칭을 id로 보존한다
  (`figma_snapshot_script()`). 그래서 `verify_figma_readback()`도 별칭 파일에서 거짓
  드리프트를 내지 않는다.
- 컬렉션명이 계획(`Semantic Colors`)과 파일(`Colors`)에서 다르면 **기대 변수 이름이
  80% 이상 겹치는 컬렉션**으로 붙이고 `collectionFallback: "name-overlap"`으로 밝힌다.
- 픽스처 `test_data/figma/snapshot_mindulle_2026-11-24.json`은 실서비스 파일에서 읽은
  Colors 29 + Color Primitives 43이다(값·별칭 사슬 실측, id는 합성).

## Asset 렌더 어댑터 (자연어 → 렌더 후보 → 사람 선택)

`graphs/adapters/assets.py`는 브리프 한 줄로 렌더 후보를 만들고, 결정론 린터로
재고, 사람이 고를 후보와 결정 원장을 남긴다. LangGraph 배선은 호출부가 맡는다
(독립 `asset_craft` 그래프는 GRAPH-21에서 흡수·폐기). LLM은 픽셀을 만지지 않는다.

```
content ─ import_content ─▶ recipe ─ render_variants ─▶ SVG+manifest
                                            │
                          lint_renders ◀────┘
                                │
                     top_options ─▶ 상위 3안 (FAIL 제외)
                                │
                     write_ledger ─▶ decisions.json
```

```python
from graphs.adapters import assets

paths = assets.AssetPaths.from_env()
result = assets.run_pipeline(
    "/path/to/content.md",
    variants,                    # craft.plan_variants(...) 결과
    run_id="craft-1",
    paths=paths,
)
result["options"]                # 사람에게 보여줄 후보
assets.write_ledger(result["renders"][0], ["style=...: 판정 pass · 점수 100"])
```

| 환경변수            | 기본                                     | 뜻                           |
| ------------------- | ---------------------------------------- | ---------------------------- |
| `SONAGI_ASSETS_DIR` | `/home/ubuntu/sonagi-assets`             | 렌더러·린터·명부가 있는 곳   |
| `SONAGI_CATALOG`    | `<assets>/catalog/catalog.json` (없으면 골든) | 자산 카탈로그 — `docs/CATALOG_SYNC.md` |
| `SONAGI_TOKENS`     | `<assets>/tokens/semantic.json`          | 린터가 쓰는 토큰             |
| `SONAGI_CRAFT_OUT`  | `/tmp/asset_craft`                       | 변주 출력 루트(레거시 별칭)  |
| `SONAGI_ENTRY_OUT`  | `/tmp/entry_pack`                        | `entry_pack` 출력 루트(컨테이너는 `/home/ubuntu/entry_pack`) |
| `SONAGI_CRAFT_REFS` | `8`                                      | 스카우트가 고를 참고 자산 수 |

판단 로직은 `craft.py`에 있고 LangGraph에 의존하지 않는다(`test_craft.py`).

- 톤 사전은 의도적으로 작다: 미니멀·스위스·고급·대담·편집·따뜻·차분
- 스타일 점수 = 톤 가중치 × 축 가중치(palette 3 · type 2 · layout 2 · ornament 1)
- 린트 점수 = 100 − 25×fail − 5×warn, 동점이면 브리프 적합도로 정렬
- FAIL은 선택지에서 빠진다. 남는 후보가 없으면 `options`가 비고, 호출부가 사람 게이트에서 멈춘다
- 레퍼런스는 `license_scope`가 `bundle`/`output`인 것만. `blocked`·junk는 제외
- 스카우트 결과는 `scout` 결정으로 원장에 남는다(`8건 [illustration:3,icon:3,typography:2]: 이름, ...`)

### 레퍼런스 스카우트 (주제어 + 역할 쿼터)

톤 사전은 스타일 후보에만 쓴다. 레퍼런스는 실카탈로그에 톤 태그가 없어서
톤으로 고르면 `Archivo`(arch) · `border-none`(none) 같은 오매칭만 남는다.

1. 브리프에서 주제 명사를 뽑아 `TOPIC_LEXICON`으로 영문 주제어로 옮긴다
   (`민들레 홀씨 유리 문진` → dandelion · seed · glass · paperweight).
   톤·매체 단어(미니멀·랜딩·인쇄물·포스터)는 주제어가 아니다.
2. 카탈로그 `name`·`topics`·주제 태그를 **토큰 집합**으로 비교한다. 부분 문자열은
   쓰지 않는다(`arch` ≠ `Archivo`). 4자 이하 일반어(`none`·`rule`·`deco`)는 버린다.
3. 역할 쿼터를 채운다: illustration 3 · icon 3 · typography 2 (최대 8건).
   슬롯을 못 채우면 다른 역할로 메우지 않고 `shortfall`에 이유를 남긴다.

```python
import craft
report = craft.scout_references(craft.parse_brief("민들레 홀씨 유리 문진"), items)
report["references"]   # name·role·score·matched·reason
report["shortfall"]    # [{role, wanted, got, reason}]
```

## 상업 장르 레시피 + 헤드리스 목업 (GRAPH-152)

상업 외주 장르 4종의 **구조 계약**과, 검수 통과한 구현물을 플랫폼 제출용 보드로
포장하는 **Craft CLI 헤드리스 템플릿 3종**이 있다. GUI·GPU·ComfyUI를 쓰지 않는다.

| 장르 | 문서 | 레시피(JSON) | 목업 템플릿 |
| --- | --- | --- | --- |
| B2B SaaS / 테크 | `docs/genres/b2b-saas.md` | `graphs/config/genres/b2b-saas.json` | `web_thumb_1200x900` |
| D2C 커머스 / 뷰티·F&B | `docs/genres/d2c-commerce.md` | `graphs/config/genres/d2c-commerce.json` | `mobile_board` |
| 패키지 / 인쇄 라벨 | `docs/genres/package-print.md` | `graphs/config/genres/package-print.json` | `package_board` |
| 스튜디오 / 크리에이티브 | `docs/genres/studio-creative.md` | `graphs/config/genres/studio-creative.json` | `web_thumb_1200x900` |

공통 진입은 **레퍼런스-퍼스트 루틴**이다:
`opendevbrowser`/자산 허브 레퍼런스 → 디자인 컨트랙트 고정 → HTML/CSS/SVG 직접
구현 → `design_critique` 비평/검수(#139·#140) → Craft CLI 목업 포장.
`docs/genres/reference-first-routine.md`가 순서와 체크리스트를 소유한다.

```python
from graphs.adapters import genres

genres.list_recipes()                 # ['b2b-saas', 'd2c-commerce', 'package-print', 'studio-creative']
recipe = genres.load_recipe("b2b-saas")
recipe.sections                       # 섹션 순서·must_include·avoid
recipe.design_contract                # 그리드·타이포·색 역할
genres.mockup_args("b2b-saas")        # {'template': 'web_thumb_1200x900', ...}
```

목업은 `designcraft-cli`(레이아웃) + `photocraft-cli`(래스터)로 렌더하고, 정확한
크기·비-blank·테두리 여백을 **픽셀 게이트**로 확인한다(실패 시 멈춤).

```bash
python3 scripts/mockup_pack.py --list
python3 scripts/mockup_pack.py web_thumb_1200x900 \
  --input desktop=shot-desktop.png --input mobile=shot-mobile.png \
  --text title="Operations dashboard" --out out/web
```

문법·게이트·후처리 상세는 `docs/MOCKUP_PACKAGING.md`, 장르 색인은
`docs/GENRE_RECIPES.md`에 있다. `mockups.package`는 `manifest.json`에 크기·해시·
게이트 상세를 남기고, 큰 바이너리는 저장소에 커밋하지 않는다.

## 비평 축 팩 + 라이브 디자인 감사 (GRAPH-51 / GRAPH-19)

`design_critique`는 점수 없이 A/B를 판정한다. 공통 4축 + 자산별 축 팩(logo·landing·
portfolio·motion, print는 규칙 층 전용) 구조이고, 위키 7축 루브릭과의 id 매핑은
`docs/DESIGN_CRITIQUE_RUBRIC_MAP.md`가 정본이다.

`checkable_by: "render"` 규칙은 **실제 브라우저 렌더 결과**로 결정론 평가한다.
`scripts/live_design_audit.py`가 헤드리스 Chromium(Playwright)으로 라우트·뷰포트
(1440×900·768×1024·390×844)·언어(`?lang=ko`/`en`)·테마를 훑어 `dom_audit.json`을
만들고, `graphs/adapters/live_audit.py`가 `graphs/core/exec.py`로만 호출한다
(`graphs/`의 `subprocess 0` 원칙 유지).

```bash
python3 scripts/live_design_audit.py --url https://design.sonagi.space \
  --profile dom_static --lang ko --theme light --radius-px 4 \
  --out dom_audit.json --fail-on-gate
```

검사: 가로 오버플로·콘솔/페이지 에러·깨진 이미지·폰트 로딩·radius 토큰 정합·한글
`word-break: keep-all`·탭 타깃(40/44px)·12px 미만 텍스트·텍스트 겹침·중복 H1·내부 ID
누출(`MDS-*`·`GRAPH-*`·`/home/ubuntu/`)·뷰포트 클리핑·스크롤 종단 opacity·HUD/Pill 동기·
스크림 대비·크로스 라우트 정합, webgl 프로필은 캔버스 + `stddev >= 8.0`. 지표가 측정되지
않으면(`null`) 통과로도 실패로도 세지 않고 `not_verified`로 남긴다. 상세는
`docs/LIVE_DESIGN_AUDIT.md`.
