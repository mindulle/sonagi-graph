# SCENE3D_CRAFT — gp66 온디맨드 3D 검수 (Phase 2 · PR 1 + PR 2)

> 대상: `graphs/adapters/{gpu_host,blender_runner,glb_audit,scene3d_audit}.py`,
> `graphs/scene3d_craft_graph.py`, `graphs/config/scene3d/`,
> `scripts/expiring/gp66_scene3d_probe.py`.
> §1~4는 **PR 1(라이브러리)** 범위다. `scene3d_craft` 그래프·HITL·VLM
> 비평(PR 2, #172)은 §5~8에서 다룬다.

## 1. 범위와 경계

PR 1은 **그래프 없이 쓰는 3D 감사 라이브러리**다. PR 1 시점에는 `langgraph.json`을
건드리지 않았고(등록 그래프 15개), PR 2(#172)가 `scene3d_craft`를 등록해 16개가
된다. 사람은 `scripts/expiring/gp66_scene3d_probe.py`
또는 `blender_runner.run_pipeline()`으로 4스테이지를 돌리고 `scene3d_audit.evaluate()`
로 판정을 받는다.

```
[brief spec.json] ──validate_scene_spec──▶ prepare_spec(프리셋 전개)
        │
        ├─ clay       stage_mesh.py       4뷰 + bmesh 토폴로지 감사
        ├─ camera     stage_camera.py     4뷰 재렌더
        ├─ materials  stage_materials.py  PBR 프리셋 + 4뷰
        ├─ lighting   stage_lighting.py   3점 조명 + 히어로(1200×900)
        └─ glb        export_glb.py       Draco/WEBP GLB + audit.json 봉인 + consumer.json
        ▼
   glb_audit.inspect()  ─┐
   audit.json(sha 봉인)  ─┼─▶ scene3d_audit.evaluate() → VerifyResult(이슈 목록)
   렌더 4장 + 히어로      ─┘
```

| 모듈 | 책임 |
| --- | --- |
| `gpu_host` | 공유 GPU 프로브·가드·VRAM 복귀·SSH base64 브리지·`tar \| base64` 트리 전송 |
| `blender_runner` | 4스테이지 + GLB 익스포트, 타임아웃·오류 분류, 폐쇄 어휘 spec 검증 |
| `glb_audit` | GLB v2를 stdlib(`struct`+`json`)로 파싱 — 크기·텍스처·Draco·카메라/조명 |
| `scene3d_audit` | 게이트 프로파일 판정 → `core/contract.VerifyResult` |

**금지선**: `graphs/**`에서 `subprocess`를 직접 부르지 않는다. 모든 실행은
`graphs/core/exec.py` 경유다(`scripts/check_graph_rules.py`, CI `guardrails` job).

## 2. gp66 러너 — 실행 규약

- 기본 경로 `Scene3DPaths`: `ssh_host="mindulle-gp66-windows"`, `distro="Ubuntu"`,
  `remote_root="/home/mindulle/blender-ondemand"`, `blender="current/blender"`.
- 실행 argv(고정):

  ```
  ssh -o BatchMode=yes -o ConnectTimeout=10 mindulle-gp66-windows \
    'wsl -d Ubuntu -- /home/mindulle/blender-ondemand/current/blender \
       --factory-startup --background \
       --python <remote>/runs/<run_id>/stage_mesh.py -- --spec <remote>/runs/<run_id>/clay_spec.json'
  ```

- `--factory-startup`: 사용자 애드온·환경설정 비의존(결정론·보안). 오토익스큐트 없음.
- 작업 디렉터리는 `remote_root/runs/<run_id>/` 전용이다. 공유 호스트이므로
  `--delete`류 동기화·임의 삭제는 하지 않는다.
- 스테이지 타임아웃: 가드 30s · clay 240s · camera 180s · materials 180s · glb 420s.
  **타임아웃은 재시도하지 않는다**(같은 실패를 두 번 기다리지 않는다).
- 재시도는 전송 계층만(`ssh` exit 255). Blender 비정상 종료는 결정론적 실패다.
- 산출물은 `pull_tree`가 `tar | base64` **한 왕복**으로 당긴다. 상한은
  `SONAGI_SCENE3D_MAX_PULL_BYTES`(기본 24 MB)이고 초과는 `TransferTooLarge`다.
  파일별 왕복(렌더 5~7개 → SSH 핸드셰이크 5~7회)을 없애는 것이 목적이다.
- 오류 분류: `RemoteUnavailable`(ssh 255) · `RemoteCommandError` ·
  `BlenderRunError` · `RenderTimeout` · `ArtifactMissing` · `TransferTooLarge` ·
  `GpuBusyError` · `VramNotReleased` — 모두 `Scene3DError` 하위다.
- `spec`에 임의 파이썬은 없다. `scene_spec`은 `spec_schema.json`(폐쇄 어휘)으로
  검증하고, 원격에는 저장소 정본 템플릿 5개만 올린다. 템플릿 sha256은
  `template_digests()`로 manifest에 남길 수 있다.

## 3. GPU 가드 — 거부가 기본, 강제 실행 없음

gp66은 mentor·ComfyUI·오너 앱과 **공유**된다. 가드가 오탐으로 남의 작업을 한 번이라도
죽이면 파이프라인은 신뢰를 잃는다. 그래서 **거부**만 있고 `--force`·프로세스 종료는
없다.

| 검사 | 규칙 |
| --- | --- |
| 이중 프로브 | Windows `nvidia-smi`(WSL interop `/mnt/c/Windows/System32/nvidia-smi.exe`) + WSL `nvidia-smi --query-compute-apps` — 둘 중 하나라도 비어 있지 않으면 거부 |
| ComfyUI | `127.0.0.1:8188/system_stats`가 응답하면 compute-apps가 비어도 거부(대기 프롬프트가 곧 연산을 시작한다) |
| baseline VRAM | `memory.used ≤ 142 + 256 MiB`. 넘으면 숨은 연산으로 보고 거부 |
| 실행 후 | `assert_vram_released`: compute-apps **0건** + baseline 복귀. 실패는 경고가 아니라 `VramNotReleased` |

Windows WDDM은 데스크톱 셸(`dwm.exe`·`explorer.exe`·`csrss.exe` 등)을 항상
compute-apps로 올리면서 VRAM을 `[N/A]`로 보고한다. `gpu_host`는 **Windows 프로브
행**이 `WINDOWS_IDLE_SHELL_PROCESSES`에 있고 메모리가 0/미상일 때만 그 행을
무시하고 `ignored_windows_apps`에 기록한다. WSL 행, 비셸 프로세스(`python.exe` 등),
0이 아닌 메모리는 그대로 `GpuBusyError`다 — `assert_vram_released`도 같은 규칙을 쓴다.

Phase 1 실측(gp66, Blender 4.2.23 LTS, RTX 3070 Laptop 8,192 MiB):

| 항목 | 값 |
| --- | --- |
| clay 4뷰(768×576, 36 samples) | 13.4 s |
| clay 4뷰(64 samples) | 13.7 s |
| 히어로(1200×900, 128 samples) | 8.78 s |
| 피크 VRAM | 423 MiB |
| 종료 후 VRAM / compute-apps | 142 MiB / 0건 |
| 기준선 GLB | 38.1 KB (Draco) |

## 4. 결정론 게이트 — 무엇이 확정이고 무엇이 위임인가

GLB만으로 확정되는 항목과, Blender 사이드카(`audit.json`)가 정본인 항목을
**분리**한다. 이 경계를 흐리면 "CI가 토폴로지를 독립 검증했다"는 거짓 보고가 된다.

| 게이트 | 근거 | 신뢰도 |
| --- | --- | --- |
| `glb.size` (≤5 MB) · `glb.size_recommended`(≤3 MB warning) | 파일 크기 | 확정 |
| `glb.compression` | `extensionsUsed`의 Draco/Meshopt | 확정 |
| `glb.texture_dimension`(≤2048) · `glb.external_uri` | 내장 이미지 헤더(PNG/JPEG/WebP/KTX2) | 확정 |
| `glb.no_camera_no_light` | `cameras` 키 · `KHR_lights_punctual` | 확정 |
| `glb.triangles` | 비압축 GLB는 인덱스 버퍼, **Draco/Meshopt는 `audit.mesh.triangles`** | 조건부 |
| `mesh.non_manifold` · `mesh.loose_or_degenerate` · `ground.z_min` | Blender `bmesh` 감사(sha 봉인) | 위임 |
| `render.views` · `render.view_size` · `render.hero` · `render.not_blank` | 렌더 PNG + `mockups.verify_png` | 확정 |
| `mesh.audit_binding` | `audit.sha256.glb == glb.glb_sha256` | 확정 |

### 4.1 Draco는 삼각면 수를 숨긴다

Draco/Meshopt는 인덱스 버퍼를 압축한다. `POSITION` accessor의 `count`는 **정점 수**라
`count // 3`으로 삼각면을 계산하면 값을 과소평가한다. 그래서 `glb_audit`는 압축 GLB에서
`triangles=None`, `triangles_source="unknown"`을 돌려주고, 게이트는 봉인된
`audit.mesh.triangles`를 쓴다(`checks`에 `triangles_source=audit.mesh` 기록).

**사이드카 없음·해시 불일치는 실패다.** "확인 불가"를 통과로 바꾸지 않는다.
`audit.json`은 Blender 없이는 재생성할 수 없으므로, GLB가 바뀌면 감사도 다시 돌린다.

### 4.2 5 MB vs 2K 텍스처 — 게이트가 아니라 익스포트 프리셋

2K PNG 알베도 한 장이 4~8 MB다. "2K 허용"과 "5 MB 이하"는 PNG로는 동시에 성립하지
않는다. 그래서 `materials.json`/`export_glb.py`가 **WEBP(quality 85) + ORM 채널 패킹**을
기본값으로 강제한다. 그래도 넘으면 `glb.size` error로 멈추고 **텍스처를 조용히 지우지
않는다**. 3 MB 초과는 `glb.size_recommended` warning이다.

### 4.3 GLB ≠ Three.js 렌더

유리(`KHR_materials_transmission`)는 환경맵(IBL)이 없으면 거의 검게 나오고, Draco는
로더에 `DRACOLoader`(wasm)가 없으면 **조용히 실패**한다. 게이트는 "Blender 렌더가
예쁘다"를 보증하지 않는다. `export_glb`가 `consumer.json`을 함께 낸다.

```json
{"required_extensions": ["KHR_draco_mesh_compression", "KHR_materials_transmission"],
 "needs_environment_map": true, "loader_hint": "DRACOLoader + GLTFLoader + RoomEnvironment(IBL)"}
```

### 4.4 결정론의 범위

L3(결정론)은 **manifest/audit JSON**이지 픽셀 해시가 아니다. Cycles 샘플링은 seed
고정 시 결정론에 가깝지만 OIDN·Blender 버전이 바뀌면 픽셀이 변한다. 게이트 배열
순서는 고정이며, 같은 입력 두 번이면 같은 `to_manifest_gates()`가 나온다.

### 4.5 검증 명령(사람·CI 공통, GPU/네트워크 없음)

```bash
python3 scripts/check_graph_rules.py
python3 -m pytest test_glb_audit.py test_scene3d_audit.py test_gpu_host.py test_blender_runner.py -q
python3 -m pytest test_visual_hybrid.py test_mockups.py test_container_tooling.py -q
```

실제 gp66 스모크(사람만, CI 금지):

```bash
python3 scripts/expiring/gp66_scene3d_probe.py --guard-only
python3 scripts/expiring/gp66_scene3d_probe.py --domain geometric_exhibition --out /tmp/scene3d-probe
```

---

## 5. `scene3d_craft` 그래프 — 4단계 강제 분리 + 2-stop HITL (PR 2, #172)

PR 1의 라이브러리(`blender_runner`·`scene3d_audit`)를 상태·HITL·비평으로 감싼
그래프다. 등록은 `langgraph.json`의 `scene3d_craft`(등록 그래프 16개)다.

```
START
 └ prepare_brief      도메인 가드레일 + 폐쇄 어휘 scene_spec 정규화 + 파이썬 거부
   └ stage1_clay      형태만 — 4뷰 클레이 렌더 + bmesh 감사
     └ critique_clay  4뷰 VLM 비평 또는 rules_only
       └ clay_gate    options·digest 기록
         └ clay_hitl ◀══ INTERRUPT 1 (형태 잠금)
           └ stage2_camera
             └ stage3_materials
               └ stage4_lighting_and_glb   3점 조명 + 1200×900 히어로 + Draco GLB
                 └ critique_final          4뷰+히어로 VLM 또는 rules_only
                   └ delivery_gate         options·digest(glb+렌더 sha)
                     └ final_hitl  ◀══ INTERRUPT 2 (납품 승인)
                       └ write_artifacts   core/artifacts 매니페스트
                         └ END
```

- `prepare_brief`는 입구 가드레일이다. `domains.json`의 `reject_terms`(인물·사람·
  캐릭터·human·character…)를 13초를 쓰기 전에 거른다. `spec.allow_organic_character=true`
  면 경고만 남기고 통과한다. state에 파이썬 코드 문자열(`import bpy`, `exec(` …)이
  들어오면 `scope.python_not_allowed`로 멈춘다.
- `clay_gate`/`delivery_gate`는 `interrupt_before` **전에** `options`·`digest`를
  state에 쓴다. 사람이 멈춘 지점에서 바로 선택지를 볼 수 있게 하는 1줄 노드다.
- `write_artifacts`는 승인 뒤에만 도달한다. `manifest.json`에 `blender_version`,
  `templates` sha256, `model_roles_used`, `hitl` 모드, `gates`, `commands`,
  `consumer.json` 요약을 남긴다.

### 5.1 HITL 모드

| 모드 | `interrupt_before` | 용도 |
| --- | --- | --- |
| `normal`(기본) | `["clay_hitl", "final_hitl"]` | 서버 정본 |
| `strict` | `["clay_hitl", "stage3_materials", "final_hitl"]` | 카메라 확인 1회 추가 |
| `auto` | `[]` | 데모·내부 프리뷰. `build_scene3d_craft_graph(interrupt_before=[])` |

`hitl="auto"`는 컴파일 시점에 인터럽트를 없애야 한다(모듈 정본 `graph`는 normal).
auto 실행도 매니페스트에 `hitl="auto"`를 남겨 "누가 승인했는지"를 사라지게 하지 않는다.

## 6. HITL 재개 명령

재개 규약은 `interrupt_before` + `update_state` + `input:None`이다. 승인값에
`digest`를 넣지 않는다(넣으면 stale 검사가 무력화된다).

```bash
# 1) 실행 → clay_hitl에서 멈춤
python3 scripts/graph_cli.py run scene3d_craft --input \
  '{"brief":"건축 조각 — 차분한 콘크리트 파빌리온","spec":{"domain":"architectural_sculpture","profile":"hero"}}' \
  --wait --timeout 900

# 2) 형태 잠금 승인 → final_hitl에서 멈춤
python3 scripts/graph_cli.py approve <thread_id> --graph scene3d_craft \
  --values '{"approval_status":"approved","selection":["clay"]}' --wait --timeout 900

# 3) 납품 승인 → write_artifacts → END
python3 scripts/graph_cli.py approve <thread_id> --graph scene3d_craft \
  --values '{"approval_status":"approved","selection":["deliver"]}' --wait

python3 scripts/graph_cli.py show <thread_id>
```

- 거절: `--values '{"approval_status":"rejected","reason":"형태 불량"}'` → `END`,
  `status="rejected"`, 매니페스트 0건.
- stale: 멈춘 사이 렌더/GLB가 사라지거나 바뀌면 `hitl.check`가 현재 지문을 다시
  계산해 `stale`로 끝낸다. 조용히 승인하지 않는다.

## 7. VLM 4뷰 비평과 폴백

- `critique_clay`(4뷰) · `critique_final`(4뷰+히어로+선택적 확대 패치)는
  `design_critique_graph`의 이미지 블록(`image_content_blocks`·`attach_image_blocks`)과
  `CritiqueFinding`(severity/location/fix, **점수 없음**), `zoom_patches.crop_patches`를
  재사용한다. `location` 접두는 `front:`·`side:`·`top:`·`three_quarter:`·`hero:`다.
- `skip_llm=true`면 LLM을 부르지 않고 `critique_rules.json`이 감사 실패(error) 행을
  findings로 승격한다(`rules_only`, `reason="skip_llm"`).
- `spec.vision=false`거나 호출이 이미지 미지원 400/415 오류로 실패하면 **예외를
  올리지 않고** `rules_only`로 폴백하고 `reason="vision_unavailable"`을 남긴다.
  게이트는 항상 숫자로 돌고 LLM은 additive 의견만 낸다 — 비평이 게이트를 뒤집지 않는다.

| 역할 | 노드 | env | 티어 |
| --- | --- | --- | --- |
| `brief` | `prepare_brief`(도메인 누락 시) | `SCENE3D_BRIEF_LLM_MODEL` | 저가 텍스트 |
| `critique` | `critique_clay`, `critique_final` | `SCENE3D_CRITIQUE_LLM_MODEL` | 상위 비전 |

우선순위: `spec.model_roles[role]` → 역할 env → `SCENE3D_LLM_MODEL` →
`SONAGI_LLM_MODEL` → 기본값. 실제 사용 모델은 `manifest.meta.model_roles_used`에 남는다.

## 8. `artisan`(사람 작업자) 인계 지침

1. `run scene3d_craft`가 `clay_hitl`에서 멈추면 `options[0].renders`의 4뷰와
   `audit_summary`(삼각면·비다양체)를 먼저 본다. 형태가 틀리면 승인하지 말고
   `rejected` + `reason`을 남기고 spec을 고쳐 새 실행을 낸다(부분 재개 금지).
2. `final_hitl`에서 `delivery_gate.gates`가 전부 `ok`인지 확인하고 `consumer.json`의
   `loader_hint`(DRACOLoader/IBL 필요 여부)를 웹 담당자에게 그대로 전달한다.
   Blender 렌더가 예쁘다는 것이 Three.js 렌더를 보증하지 않는다.
3. `manifest.json`의 `hitl` 모드가 `auto`면 외부 납품 전에 사람 검수를 한 번 더 둔다.
4. L3 결정론은 **manifest/audit JSON**이지 픽셀 해시가 아니다. 렌더 픽셀은
   Cycles/OIDN/Blender 버전에 따라 달라질 수 있음을 리뷰어에게 먼저 밝힌다.

### 8.1 검증 명령

```bash
python3 scripts/check_graph_rules.py
python3 -m pytest test_scene3d_craft.py test_container_tooling.py -q
python3 -m pytest test_scene3d_craft.py test_container_tooling.py test_glb_audit.py \
  test_scene3d_audit.py test_gpu_host.py test_blender_runner.py test_visual_hybrid.py -q
```

모든 3D 테스트는 100% 오프라인이다 — 목 러너(`FakeGpu`)·PIL 합성 PNG·합성 Draco
GLB·`fake_chat_model`만 쓰고 GPU·Blender·SSH·LLM 호출은 0이다.
