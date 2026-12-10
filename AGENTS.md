# Sonagi Graph — Agent Instructions

## 그래프 실행

이 저장소의 그래프는 LangGraph 서버(:8123)에서 실행된다. 등록 정본은
`langgraph.json`이고, 등록된 그래프는 16개다. 호스트·Orca 어디서든
`scripts/graph_cli.py`(HTTP 전용)로 실행·승인한다.

### 사용 가능한 그래프 (16개)

| 그래프 | 용도 | 입력 예시 |
|---|---|---|
| `error_triage` | Sentry 에러 분석 | `{"messages":[{"role":"user","content":"에러 로그"}]}` |
| `market_intelligence` | 시장 수집·분석 (소스별 병렬 수집) | `{"targets":["naver","reddit"]}` |
| `design_ops` | 벡터 시안 3종 생성 → HITL → 포털 발행 | `{"brief":"...","publish_spec":{"slug":"my-seal"}}` |
| `design_token_sync` | 토큰 정본 → 소비처 컴파일 → Figma 적용 | `{"tokens_dir":"/path","out_dir":"/tmp/out"}` |
| `video_ops` | 모션 + 컷편집 → CDN | `{"brief":"브리프","aspect_ratio":"16:9"}` |
| `editorial_verification` | 글 4대 검증 | `{"title":"제목","content":"본문"}` |
| `visual_consistency` | 시각 일관성 검증 | `{"project_name":"프로젝트","vectors":[...],"motions":[...],"imagery":[...]}` |
| `motion_audit` | 모션 감사 결과 → 위키 리포트 | `{"urls":[...],"audit":{...},"pair":{"a":"link","b":"lift-link"}}` |
| `copywriting_craft` | 카피 3안 생성 → HITL | `{"scene_id":"Act 1","raw_draft":"초안","context":"맥락"}` |
| `knowledge_harvester` | 공공 데이터 수집 | `{"query":"Bauhaus","category":"design"}` |
| `source_verification` | SearXNG + LLM 신뢰도 심사 | `{"status":"init"}` |
| `entry_pack` | 엔트리 변주·포장 (profile `web`/`print`/`brand`) | `{"brief":"...","spec":{"platform":"99designs"}}` |
| `entry_pack` (brand) | 마크 납품 — 정규화·아웃라인·게이트·팩 | `{"brief":"브랜드","spec":{"profile":"brand","brand":{"mark_path":"/path/mark.svg"}}}` |
| `entry_pack` (brand explore) | 브리프 → 시드 결정론 후보 6개 → 게이트 → HITL → 킷(락업 포함) | `{"brief":"브랜드","spec":{"profile":"brand","brand":{"mode":"explore","brief":"민들레 — 차분한 스튜디오","candidates":6}}}` |
| `taste_distill` | 취향 원장 → 선호 특징 결정론 요약 | `{"decisions_path":"/home/ubuntu/sonagi-taste/decisions.jsonl"}` |
| `design_critique` | 디자인 A/B 4축 판정 (점수 없음, 교환 재검) | `{"brief":"...","asset_type":"logo","candidate_a":{"id":"A","image":"/path/a.png"},"candidate_b":{"id":"B","image":"/path/b.png"}}` |
| `fact_verification` | 원자 주장 인벤토리(F1) → 초안 가린 독립 검증(F2) → CRAG 웹 라우팅·SAFE 후속 검색(F3). HITL은 `write_report` 직전 | `{"draft":"2024년 국내 1위이며 배송은 12시간이다.","spec":{"skip_llm":true,"max_claims":20,"allow_web":false,"write_vault":false}}` |
| `scene3d_craft` | Thinking in Blender 4단계 HITL (clay 형태 잠금 → 카메라 → 재질 → 조명+GLB) + 4뷰 VLM 비평. `hitl` normal/strict/auto | `{"brief":"기하 전시 오브제","spec":{"domain":"geometric_exhibition","profile":"prop","skip_llm":true,"hitl":"auto"}}` |

폐기·흡수된 그래프(`asset_craft`, `logo_design`, `package_series`, `spike_test`)는
등록되지 않는다. `asset_craft`는 `graphs/adapters/assets.py` 함수 API로,
`logo_design`·`package_series`는 `entry_pack` brand profile로 흡수됐다
(자세한 이력은 `docs/GRAPH_REGISTRY.md`).

### 실행 패턴

```bash
# 1. 그래프 실행 (HITL 없음)
python3 scripts/graph_cli.py run <graph_id> --input '<json>' --wait --timeout 120

# 2. HITL (그래프가 멈추면 thread_id와 선택지가 출력됨)
python3 scripts/graph_cli.py run <graph_id> --input '<json>' --wait --timeout 120
# → next=["hitl"] 또는 next=["hitl_checkpoint"] 이면 대기
# → 사용자에게 선택지 제시 후:
python3 scripts/graph_cli.py approve <thread_id> --graph <graph_id> --values '<json>' --wait
```

### HITL 승인 패턴

그래프는 `interrupt_before=[...]`로 멈춘다(new `interrupt()`가 아니다).
재개는 `graph_cli approve`가 하는 그대로 **`update_state` + `input:null`**이다.
`command: {"resume": ...}`는 이 그래프들에 아무 효과가 없다.

1. 그래프가 `next=["hitl"]`, `next=["hitl_checkpoint"]`, `next=["publish"]` 등으로 멈춤
2. thread_id와 선택지를 사용자에게 표시
3. 사용자가 선택 → `graph_cli.py approve <thread_id> --graph <graph> --values '<json>'`
4. 결과를 전달

승인 키는 그래프마다 다르다 — `approval_status:"approved"`(entry_pack·design_ops·
copywriting_craft), `approved:true`(design_token_sync), 선택 키(`selection[]`,
`selected_draft_index`, `selected_option_index`)를 함께 맞춰야 한다.

### 주의사항

- `LANGGRAPH_URL` 기본값: `http://127.0.0.1:8123`
- research/knowledge_harvester는 네트워크 호출로 60~120초 걸릴 수 있음
- `skip_knowledge=True`로 레퍼런스 수집을, `skip_llm=True`로 방향 생성을 건너뛸 수 있음 (entry_pack)
- brand profile은 기본값이 `skip_knowledge`·`skip_llm`이라 네트워크·LLM 없이 결정론으로 돈다

## 상업 장르 레시피 + 목업 (GRAPH-152)

상업 외주물을 만들 때는 장르를 먼저 골라 `graphs/config/genres/`의 레시피를
읽는다. 순서는 `docs/genres/reference-first-routine.md`가 정본이다:
레퍼런스 수집(`opendevbrowser`/자산 허브) → 디자인 컨트랙트 고정 → HTML/CSS/SVG
직접 구현 → `design_critique` 비평/검수 → Craft CLI 목업 포장.

```python
from graphs.adapters import genres, mockups

genres.list_recipes()            # b2b-saas · d2c-commerce · package-print · studio-creative
recipe = genres.load_recipe("b2b-saas")
recipe.sections, recipe.design_contract, recipe.required_proofs
mockups.package("web_thumb_1200x900", inputs={...}, out_dir="out/web")
```

- 레시피는 **구조 계약**만 소유한다. 비평 축·규칙은 `#139`/`#140`(design_critique)이
  소유하며 레시피는 팩만 지목한다. 규칙을 여기서 고치지 않는다.
- 목업은 `designcraft-cli` + `photocraft-cli`만 쓴다. GUI·GPU·ComfyUI 금지.
- `mockups.package`는 픽셀 게이트(정확한 크기·비-blank·테두리)를 통과해야만
  산출물을 남긴다. 게이트 실패는 `MockupGateError`로 멈춘다.
- CLI 문법·게이트·후처리 정본: `docs/MOCKUP_PACKAGING.md`. 장르 색인:
  `docs/GENRE_RECIPES.md`.
