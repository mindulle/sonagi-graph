"""adapters — 그래프가 아닌 재사용 파이프라인 (GRAPH-21).

`graphs/*_graph.py`는 LangGraph 배선이고, 그 아래에서 반복되는 실행 단위는
여기에 둔다. `assets`(sonagi-assets 렌더·린트·원장), `remote_assets`(devops 렌더 위임),
`preflight`(렌더 전 자산 존재 확인·누락 스킵), `live_audit`(Playwright 라이브 DOM 감사
게이트 — `docs/LIVE_DESIGN_AUDIT.md`), `zoom_patches`(감사 좌표 → 네이티브 해상도 확대
크롭 — #159), `genres`(상업 장르 구조 레시피), `mockups`
(Craft CLI 목업 포장), `visual_hybrid`(2.5단계 ComfyUI 하이브리드 러너 — #151),
`gpu_host`(공유 GPU 호스트 가드·SSH 브리지 — #171), `glb_audit`(GLB v2 오프라인
감사 — #171), `scene3d_audit`(3D 납품 게이트 — #171), `blender_runner`(gp66 온디맨드
Blender 4스테이지 러너 — #171)가 있다.
"""

from __future__ import annotations

from graphs.adapters import (
    assets,
    blender_runner,
    genres,
    glb_audit,
    gpu_host,
    live_audit,
    mockups,
    preflight,
    remote_assets,
    retrieval,
    scene3d_audit,
    visual_hybrid,
    wireframes,
    zoom_patches,
)

__all__ = [
    "assets",
    "blender_runner",
    "genres",
    "glb_audit",
    "gpu_host",
    "live_audit",
    "mockups",
    "preflight",
    "remote_assets",
    "retrieval",
    "scene3d_audit",
    "visual_hybrid",
    "wireframes",
    "zoom_patches",
]
