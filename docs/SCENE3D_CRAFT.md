# SCENE3D_CRAFT — gp66 온디맨드 3D 검수 (Phase 2 · PR 1)

> 대상: `graphs/adapters/{gpu_host,blender_runner,glb_audit,scene3d_audit}.py`,
> `graphs/config/scene3d/`, `scripts/expiring/gp66_scene3d_probe.py`.
> 이 문서의 §1~4는 **PR 1(라이브러리)** 범위다. `scene3d_craft` 그래프·HITL·VLM
> 비평(PR 2, #172)은 §5~8에서 다룬다.

## 1. 범위와 경계

PR 1은 **그래프 없이 쓰는 3D 감사 라이브러리**다. `langgraph.json`은 건드리지
않는다(등록 그래프 15개 유지). 사람은 `scripts/expiring/gp66_scene3d_probe.py`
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
