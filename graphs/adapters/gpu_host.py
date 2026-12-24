"""gpu_host — 공유 GPU 호스트(mindulle-gp66) 온디맨드 접근 규약 (GRAPH-171).

`visual_hybrid`(ComfyUI, #151)가 갖고 있던 SSH 브리지·GPU 가드를 3D(Blender)도
같은 규약으로 쓰도록 승격한 모듈이다. **거부가 기본**이고, 강제 실행·프로세스
종료 플래그는 존재하지 않는다.

| 계층 | 책임 |
| --- | --- |
| `probe_host` | Windows `nvidia-smi` + WSL `nvidia-smi` + ComfyUI 상태 + Blender 버전을 **한 왕복**으로 읽는다 |
| `check_gpu_idle` | compute-apps 0건(Windows WDDM 유휴 데스크톱 셸은 제외) + baseline VRAM(≈142 MiB) 대비 256 MiB 이내 + ComfyUI 미기동. 하나라도 어긋나면 `GpuBusyError` |
| `assert_vram_released` | 종료 후 compute-apps 0건 + VRAM 복귀. 실패는 경고가 아니라 `VramNotReleased` |
| `ssh_python`/`push_file`/`pull_file` | base64 브리지. 실행은 전부 `graphs/core/exec.py` 경유 |
| `pull_tree` | 렌더 4장 + audit.json + GLB를 `tar \\| base64` **한 번**으로 받는다(24 MB 상한) |

GPU·SSH는 테스트에서 절대 건드리지 않는다. 모든 호출은 `runner` 인자로 주입되고
기본값만 `core_exec.run`이다. `graphs/**` 안에서 `subprocess`를 직접 부르지 않는다
(`scripts/check_graph_rules.py`).

사용::

    from graphs.adapters import gpu_host

    paths = gpu_host.GpuHostPaths()
    gpu_host.check_gpu_idle(paths=paths)          # 바쁘면 GpuBusyError
    gpu_host.pull_tree("/home/mindulle/run/x", Path("out"), paths=paths)
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import os
import re
import shlex
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Mapping, Optional, Sequence

from graphs.core import exec as core_exec

#: argv → 실행 결과. 넘기지 않으면 `core_exec.run`이 실제 프로세스를 띄운다.
Runner = Callable[..., Any]

DEFAULT_SSH_HOST = "mindulle-gp66-windows"
DEFAULT_WSL_DISTRO = "Ubuntu"
DEFAULT_REMOTE_ROOT = "/home/mindulle/blender-ondemand"
DEFAULT_COMFY_URL = "http://127.0.0.1:8188"

#: Phase 1 실측(gp66, RTX 3070 Laptop 8,192 MiB): 피크 423 MiB → 종료 후 142 MiB.
DEFAULT_BASELINE_MIB = 142
DEFAULT_TOLERANCE_MIB = 256

#: `pull_tree` 단일 왕복 상한. 4뷰(768×576)+히어로(1200×900)+GLB+audit ≈ 2~5 MB.
DEFAULT_MAX_PULL_BYTES = 24 * 1024 * 1024
MAX_PULL_ENV = "SONAGI_SCENE3D_MAX_PULL_BYTES"

#: ssh 전송 계층 옵션. `BatchMode=yes`는 비밀번호 프롬프트에서 멈추지 않게 한다.
SSH_OPTIONS: tuple[str, ...] = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=10")

#: tar 페이로드 stdout 마커. base64 문자열 앞에 붙여 로그 잡음을 잘라낸다.
TAR_MARKER = "SCENE3D_TAR:"

#: Windows nvidia-smi(WSL interop 경유). Windows 네이티브 앱은 WSL 쪽
#: compute-apps에 항상 나오지 않으므로 이중 프로브가 필요하다.
WINDOWS_NVIDIA_SMI = "/mnt/c/Windows/System32/nvidia-smi.exe"

#: Windows WDDM은 데스크톱 합성기·셸과 GPU를 쓰지 않는 GUI 앱(Figma·Notepad 등)을
#: 항상 compute-apps로 나열하면서 VRAM을 `[N/A]`로 보고한다. 이 행들은 실제 GPU
#: 연산이 아니므로 **Windows 프로브에서 온 행에 한해**, 이름이 아래 목록이고
#: 메모리가 0/미상일 때만 무시한다. WSL 행 · 비셸 프로세스 · 0이 아닌 메모리는
#: 절대 무시하지 않는다.
WINDOWS_IDLE_SHELL_PROCESSES: frozenset[str] = frozenset(
    {
        "dwm.exe",
        "explorer.exe",
        "csrss.exe",
        "shellexperiencehost.exe",
        "startmenuexperiencehost.exe",
        "searchhost.exe",
        "textinputhost.exe",
        "lockapp.exe",
        "figma.exe",
        "notepad.exe",
    }
)

#: nvidia-smi/WDDM이 메모리 대신 내놓는 "모른다/0" 표기(소문자 정규화 후 비교).
_UNKNOWN_MEMORY_TOKENS: frozenset[str] = frozenset(
    {"", "-", "na", "n/a", "[n/a]", "not supported", "unknown", "none", "null"}
)


class Scene3DError(RuntimeError):
    """3D 러너·가드가 끝까지 가지 못했을 때의 루트. `VisualHybridError`와 무관."""


class RemoteUnavailable(Scene3DError):
    """ssh 255·접속 타임아웃 — gp66 절전/터널/네트워크 문제."""


class RemoteCommandError(Scene3DError):
    """원격 파이썬이 0이 아닌 코드로 끝났다(ssh는 붙었다)."""


class GpuBusyError(Scene3DError):
    """공유 GPU에 외부 연산 프로세스·ComfyUI가 있어 시작하지 않는다(가드)."""


class VramNotReleased(Scene3DError):
    """실행 뒤 VRAM/프로세스가 baseline으로 돌아오지 않았다(다음 실행과 겹친다)."""


class BlenderRunError(Scene3DError):
    """Blender가 0이 아닌 코드로 종료했다(결정론적 실패 — 재시도하지 않는다)."""


class RenderTimeout(Scene3DError):
    """스테이지 타임아웃(가드 30s·clay 240s·camera/materials 180s·glb 420s)."""


class ArtifactMissing(Scene3DError):
    """기대 산출물(audit.json·렌더·GLB)이 원격/로컬에 없다."""


class TransferTooLarge(Scene3DError):
    """`pull_tree` 페이로드가 `SONAGI_SCENE3D_MAX_PULL_BYTES`를 넘었다."""


@dataclass(frozen=True)
class GpuHostPaths:
    """한 호스트 접근에 필요한 값. 테스트는 dataclass를 직접 만들어 끼운다."""

    ssh_host: str = DEFAULT_SSH_HOST
    distro: str = DEFAULT_WSL_DISTRO
    remote_root: str = DEFAULT_REMOTE_ROOT
    comfy_url: str = DEFAULT_COMFY_URL
    blender: str = "current/blender"

    @property
    def blender_path(self) -> str:
        if self.blender.startswith("/"):
            return self.blender
        return f"{self.remote_root}/{self.blender}"

    def remote_run(self, run_id: str) -> str:
        """실행 전용 디렉터리. 공유 호스트이므로 `runs/<run_id>`만 쓴다."""
        return f"{self.remote_root}/runs/{run_id}"


def _runner(runner: Optional[Runner]) -> Runner:
    return runner if runner is not None else core_exec.run


def _ok(result: Any) -> bool:
    if hasattr(result, "ok"):
        return bool(result.ok)
    return getattr(result, "returncode", 0) == 0


def _stdout(result: Any) -> str:
    text = getattr(result, "stdout", "") or ""
    return text if isinstance(text, str) else text.decode("utf-8", "replace")


def _stderr(result: Any) -> str:
    text = getattr(result, "stderr", "") or ""
    return text if isinstance(text, str) else text.decode("utf-8", "replace")


def _returncode(result: Any) -> int:
    return int(getattr(result, "returncode", 0) or 0)


def _timed_out(result: Any) -> bool:
    return bool(getattr(result, "timed_out", False))


def _last_json(text: str) -> Any:
    """stdout에서 마지막 JSON 한 줄을 꺼낸다. 앞쪽 Blender 로그를 버린다."""
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if not line or line[0] not in "[{":
            continue
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    raise Scene3DError(f"원격 JSON 출력을 해석할 수 없다: {text.strip()[-300:]}")


# ------------------------------------------------------------------ SSH 브리지


def wsl_python_remote(paths: Any, *, inline_code: Optional[str] = None) -> str:
    """`ssh <host> "wsl -d <distro> -- python3 ..."`의 원격 명령 문자열.

    ssh는 argv를 공백으로 이어 원격 셸에 넘기므로 원격 명령 전체를 하나의 셸
    인용 문자열로 만든다. `inline_code`가 있으면 base64 `-c`로 감싸고(stdin은
    바이트 페이로드가 쓴다), 없으면 코드가 stdin으로 간다.
    """
    if inline_code is None:
        return f"wsl -d {paths.distro} -- python3 -u -"
    bootstrap = (
        "exec(__import__('base64').b64decode("
        f"{base64.b64encode(inline_code.encode('utf-8')).decode('ascii')!r}"
        ").decode('utf-8'))"
    )
    return f"wsl -d {paths.distro} -- python3 -u -c {shlex.quote(bootstrap)}"


def ssh_argv(paths: Any, remote_command: str) -> list[str]:
    """ssh argv. 원격 명령은 단일 인자여야 원격 셸이 그대로 받는다."""
    return ["ssh", *SSH_OPTIONS, paths.ssh_host, remote_command]


def ssh_python(
    code: str,
    *,
    paths: Any = None,
    runner: Optional[Runner] = None,
    payload: Optional[str] = None,
    timeout: float = 120,
    what: str = "원격 파이썬",
    log: Any = None,
) -> str:
    """원격(WSL) 파이썬을 한 번 실행하고 stdout을 돌려준다. 실패는 예외.

    `payload`가 있으면 코드를 base64 `-c`로 넘기고 stdin은 페이로드가 쓴다.
    """
    paths = paths or GpuHostPaths()
    if payload is None:
        argv = ssh_argv(paths, wsl_python_remote(paths))
        stdin_text: Optional[str] = code
    else:
        argv = ssh_argv(paths, wsl_python_remote(paths, inline_code=code))
        stdin_text = payload
    try:
        result = _runner(runner)(
            argv,
            stdin_text=stdin_text,
            timeout=timeout,
            check=False,
            log=log,
        )
    except FileNotFoundError as exc:  # 로컬에 ssh 바이너리가 없다
        raise RemoteUnavailable(f"ssh를 실행할 수 없다: {exc}") from exc
    if _timed_out(result):
        raise RenderTimeout(
            f"{what} 시간 초과({timeout}초): {_stderr(result).strip()[:300]}"
        )
    if not _ok(result):
        code_ = _returncode(result)
        detail = f"{what} 실패 (종료 코드 {code_}): {_stderr(result).strip()[:400]}"
        if code_ == 255:
            raise RemoteUnavailable(
                f"gp66에 접속할 수 없다(ssh 255). 절전·터널·네트워크를 확인하라. {detail}"
            )
        raise RemoteCommandError(detail)
    return _stdout(result)


def push_file(
    local_path: Path,
    remote_path: str,
    *,
    paths: Any = None,
    runner: Optional[Runner] = None,
    timeout: float = 120,
    what: str = "파일 업로드",
) -> None:
    """로컬 파일을 base64로 감싸 WSL에 쓴다(`core/exec`는 텍스트만 다룬다)."""
    data = Path(local_path).read_bytes()
    payload = base64.b64encode(data).decode("ascii")
    code = (
        "import sys, base64, os\n"
        f"p = {remote_path!r}\n"
        "os.makedirs(os.path.dirname(p), exist_ok=True)\n"
        "open(p, 'wb').write(base64.b64decode(sys.stdin.read()))\n"
    )
    ssh_python(
        code,
        paths=paths,
        runner=runner,
        payload=payload,
        timeout=timeout,
        what=what,
    )


def pull_file(
    remote_path: str,
    local_path: Path,
    *,
    paths: Any = None,
    runner: Optional[Runner] = None,
    timeout: float = 120,
    what: str = "파일 다운로드",
) -> Path:
    """WSL 파일을 base64로 받아 로컬에 쓴다."""
    code = (
        "import sys, base64\n"
        f"sys.stdout.write(base64.b64encode(open({remote_path!r}, 'rb').read()).decode('ascii'))\n"
    )
    out = ssh_python(
        code, paths=paths, runner=runner, timeout=timeout, what=what
    ).strip()
    if not out:
        raise ArtifactMissing(f"원격 산출물이 비었다: {remote_path}")
    target = Path(local_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.write_bytes(base64.b64decode(out))
    except (ValueError, binascii.Error) as exc:
        raise Scene3DError(f"원격 산출물 디코딩 실패: {exc}") from exc
    return target


# ------------------------------------------------------------------ GPU 프로브


def _row_fields(row: Any) -> tuple[str, str, str]:
    """`pid, process_name, used_memory` 행을 (pid, name, memory)로 나눈다.

    nvidia-smi CSV는 프로세스 이름에 쉼표가 들어가면 따옴표로 감싼다. 마지막
    토큰을 메모리로 보고 그 앞을 이름으로 합쳐 경로가 깨지지 않게 한다.
    """
    parts = [part.strip() for part in str(row or "").split(",")]
    if len(parts) >= 3:
        return parts[0], ",".join(parts[1:-1]).strip(), parts[-1]
    if len(parts) == 2:
        return "", parts[0], parts[1]
    return "", (parts[0] if parts else ""), ""


def _process_basename(name: str) -> str:
    """`C:\\Windows\\System32\\DWM.EXE` → `dwm.exe` (구분자·대소문자 무시)."""
    token = (name or "").strip().strip("\"'").strip()
    return re.split(r"[\\/]", token)[-1].strip().strip("\"'").strip().lower()


def _memory_unknown_or_zero(memory: str) -> bool:
    """메모리 토큰이 미상(`[N/A]`·`Not Supported` 등)이거나 0인가."""
    token = (memory or "").strip().strip("\"'").strip().lower()
    if token in _UNKNOWN_MEMORY_TOKENS:
        return True
    compact = token.replace(" ", "")
    return (
        re.fullmatch(r"0+(?:\.0+)?(?:kib|kb|k|mib|mb|m|gib|gb|g|b)?", compact)
        is not None
    )


def is_idle_windows_shell_row(row: Any) -> bool:
    """**Windows 프로브** 행이 무시 가능한 유휴 데스크톱 셸인가.

    이름이 `WINDOWS_IDLE_SHELL_PROCESSES`에 있고 메모리가 0/미상일 때만 True다.
    호출자는 이 판정을 Windows 프로브 행에만 적용해야 한다 — WSL 행에 쓰면
    WSL의 `dwm.exe` 같은 연산 프로세스를 놓친다(금지).
    """
    _, name, memory = _row_fields(row)
    return _process_basename(
        name
    ) in WINDOWS_IDLE_SHELL_PROCESSES and _memory_unknown_or_zero(memory)


def _filter_windows_apps(windows_apps: Sequence[Any]) -> tuple[list[str], list[str]]:
    """Windows compute-apps를 (연산 행, 무시한 유휴 셸 행)으로 나눈다."""
    compute: list[str] = []
    ignored: list[str] = []
    for row in windows_apps:
        text = str(row)
        if is_idle_windows_shell_row(text):
            ignored.append(text)
        else:
            compute.append(text)
    return compute, ignored


_PROBE_CODE = """
import json, os, subprocess, urllib.request

def _csv(args):
    try:
        out = subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=15)
    except Exception:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]

WINDOWS_SMI = {windows_smi!r}
BLENDER = {blender!r}
COMFY = {comfy!r}

windows_apps = []
if os.path.isfile(WINDOWS_SMI):
    windows_apps = _csv([WINDOWS_SMI, '--query-compute-apps=pid,process_name,used_memory',
                         '--format=csv,noheader'])

wsl_apps = _csv(['nvidia-smi', '--query-compute-apps=pid,process_name,used_memory',
                 '--format=csv,noheader'])
gpu = _csv(['nvidia-smi', '--query-gpu=name,memory.used,memory.total',
            '--format=csv,noheader,nounits'])

vram = None
if gpu:
    parts = [part.strip() for part in gpu[0].split(',')]
    try:
        vram = {{'name': parts[0], 'used_mib': int(float(parts[1])),
                 'total_mib': int(float(parts[2]))}}
    except (IndexError, ValueError):
        vram = {{'raw': gpu[0]}}

comfy_running = False
try:
    urllib.request.urlopen(COMFY + '/system_stats', timeout=2).read()
    comfy_running = True
except Exception:
    comfy_running = False

blender_version = ''
if BLENDER and os.path.isfile(BLENDER):
    try:
        raw = subprocess.check_output([BLENDER, '--version'], text=True,
                                      stderr=subprocess.DEVNULL, timeout=20)
        blender_version = raw.strip().splitlines()[0] if raw.strip() else ''
    except Exception:
        blender_version = ''

print(json.dumps({{'windows_apps': [a for a in windows_apps if a],
                  'wsl_apps': [a for a in wsl_apps if a],
                  'gpu': gpu, 'vram': vram, 'comfyui': comfy_running,
                  'blender_version': blender_version}}))
""".strip()


def _probe_script(paths: Any) -> str:
    return _PROBE_CODE.format(
        windows_smi=WINDOWS_NVIDIA_SMI,
        blender=getattr(paths, "blender_path", "") or "",
        comfy=getattr(paths, "comfy_url", DEFAULT_COMFY_URL),
    )


def _split_probe(payload: Any) -> Dict[str, Any]:
    """프로브 응답을 정규화한다.

    - dict: 실제 프로브. `windows_apps`/`wsl_apps`/`vram`/`comfyui`를 쓴다.
    - list: 예전 테스트 목(compute-apps 문자열 목록) 호환. 그대로 앱 목록으로 본다.
    """
    if isinstance(payload, dict):
        windows_apps = [str(item) for item in (payload.get("windows_apps") or [])]
        wsl_apps = [str(item) for item in (payload.get("wsl_apps") or [])]
        # WDDM 유휴 데스크톱 셸은 Windows 프로브 행일 때만 무시한다. 원본 행은
        # 디버그용으로 `windows_apps`에 그대로 두고, 무시한 행을 따로 기록한다.
        windows_compute, ignored = _filter_windows_apps(windows_apps)
        return {
            "windows_apps": windows_apps,
            "wsl_apps": wsl_apps,
            "apps": windows_compute + wsl_apps,
            "ignored_windows_apps": ignored,
            "vram": payload.get("vram"),
            "comfyui": bool(payload.get("comfyui", False)),
            "blender_version": str(payload.get("blender_version") or ""),
        }
    if isinstance(payload, list):
        apps = [str(item) for item in payload]
        return {
            "windows_apps": [],
            "wsl_apps": apps,
            "apps": apps,
            "ignored_windows_apps": [],
            "vram": None,
            "comfyui": False,
            "blender_version": "",
        }
    raise Scene3DError(f"GPU 프로브 응답 형식을 모른다: {type(payload).__name__}")


def probe_host(
    *,
    paths: Any = None,
    runner: Optional[Runner] = None,
    timeout: float = 60,
) -> Dict[str, Any]:
    """Windows+WSL 이중 프로브 + VRAM + ComfyUI + Blender 버전(한 왕복)."""
    paths = paths or GpuHostPaths()
    out = ssh_python(
        _probe_script(paths),
        paths=paths,
        runner=runner,
        timeout=timeout,
        what="GPU 프로브",
    )
    info = _split_probe(_last_json(out))
    info["ssh_host"] = getattr(paths, "ssh_host", "")
    return info


def check_gpu_idle(
    *,
    paths: Any = None,
    runner: Optional[Runner] = None,
    allow_names: Sequence[str] = ("blender",),
    baseline_mib: int = DEFAULT_BASELINE_MIB,
    tolerance_mib: int = DEFAULT_TOLERANCE_MIB,
    timeout: float = 60,
) -> Dict[str, Any]:
    """공유 GPU가 정말 비었을 때만 통과한다. 아니면 `GpuBusyError`.

    판정 순서: compute-apps(Windows+WSL) 0건 → ComfyUI 미기동 → VRAM이
    baseline+tolerance 이내. Windows WDDM이 항상 올리는 유휴 데스크톱 셸
    (`dwm.exe`·`explorer.exe` 등, 메모리 `[N/A]`)은 Windows 프로브 행일 때만
    무시하고 `ignored_windows_apps`에 기록한다. `allow_names`는 **실행 전에는
    예외를 만들지 않는다**(남의 Blender를 죽이거나 무시하지 않는다) — 기록용이다.
    """
    paths = paths or GpuHostPaths()
    info = probe_host(paths=paths, runner=runner, timeout=timeout)
    apps = info["apps"]
    if apps:
        raise GpuBusyError(
            f"{getattr(paths, 'ssh_host', 'gp66')} GPU에 외부 연산 프로세스가 있다"
            f"({len(apps)}건: {apps[:3]}). 공유 GPU 가드로 중단한다."
        )
    if info["comfyui"]:
        # compute-apps가 잠깐 비어 있어도 대기 중인 프롬프트가 곧 연산을 시작한다.
        raise GpuBusyError(
            "ComfyUI 서버가 떠 있다(compute-apps가 비어도 거부한다). "
            "`ondemand.sh stop`으로 내린 뒤 다시 시도하라."
        )
    vram = info.get("vram") or {}
    used = vram.get("used_mib") if isinstance(vram, Mapping) else None
    if used is not None and int(used) > baseline_mib + tolerance_mib:
        raise GpuBusyError(
            f"외부 프로세스는 안 보이지만 VRAM이 {used} MiB로 남아 있다"
            f"(baseline {baseline_mib}+{tolerance_mib} MiB). 숨은 연산을 의심하라."
        )
    return {
        "idle": True,
        "procs": [],
        "comfyui": False,
        "vram": info.get("vram"),
        "blender_version": info.get("blender_version", ""),
        "ignored_windows_apps": list(info.get("ignored_windows_apps") or []),
        "allowed_names": list(allow_names),
    }


_RELEASE_CODE = """
import json, os, subprocess

def _csv(args):
    try:
        out = subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=15)
    except Exception:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]

WINDOWS_SMI = {windows_smi!r}

windows_apps = []
if os.path.isfile(WINDOWS_SMI):
    windows_apps = _csv([WINDOWS_SMI, '--query-compute-apps=pid,process_name,used_memory',
                         '--format=csv,noheader'])

wsl_apps = _csv(['nvidia-smi', '--query-compute-apps=pid,process_name,used_memory',
                 '--format=csv,noheader'])
gpu = _csv(['nvidia-smi', '--query-gpu=memory.used', '--format=csv,noheader,nounits'])
used = None
if gpu:
    try:
        used = int(float(gpu[0].split(',')[0]))
    except ValueError:
        used = None
print(json.dumps({{'windows_apps': [a for a in windows_apps if a],
                  'wsl_apps': [a for a in wsl_apps if a],
                  'apps': [a for a in wsl_apps if a],
                  'used_mib': used}}))
""".strip()


def assert_vram_released(
    *,
    paths: Any = None,
    runner: Optional[Runner] = None,
    baseline_mib: int = DEFAULT_BASELINE_MIB,
    tolerance_mib: int = DEFAULT_TOLERANCE_MIB,
    allow_names: Sequence[str] = ("blender",),
    timeout: float = 60,
) -> Dict[str, Any]:
    """종료 후 VRAM 복귀 검증. compute-apps는 0건이어야 한다(강제 종료 없음).

    Windows WDDM이 항상 올리는 유휴 데스크톱 셸(`dwm.exe`·`explorer.exe` 등,
    메모리 `[N/A]`)은 Windows 프로브 행일 때만 무시한다. WSL 행·비셸 프로세스·
    0이 아닌 메모리는 그대로 실패다. 복귀하지 않았으면 `VramNotReleased` —
    다음 실행이 남의 작업과 겹치기 때문에 경고가 아니라 오류로 올린다.
    `allow_names`는 결과 기록용이다.
    """
    paths = paths or GpuHostPaths()
    out = ssh_python(
        _RELEASE_CODE.format(windows_smi=WINDOWS_NVIDIA_SMI),
        paths=paths,
        runner=runner,
        timeout=timeout,
        what="VRAM 복귀 확인",
    )
    info = _last_json(out)
    if not isinstance(info, dict):
        raise Scene3DError("VRAM 복귀 응답이 dict가 아니다")
    if "windows_apps" in info or "wsl_apps" in info:
        windows_compute, ignored = _filter_windows_apps(info.get("windows_apps") or [])
        apps = windows_compute + [str(app) for app in (info.get("wsl_apps") or [])]
    else:  # 예전 목 응답(`{"apps": [...]}`) 호환 — WSL로 본다(무시 없음).
        apps = [str(app) for app in (info.get("apps") or [])]
        ignored = []
    used = info.get("used_mib")
    if apps:
        raise VramNotReleased(
            f"실행 뒤에도 GPU 연산 프로세스가 남아 있다({len(apps)}건: {apps[:3]}). "
            "다음 실행이 겹치므로 중단한다."
        )
    if used is not None and int(used) > baseline_mib + tolerance_mib:
        raise VramNotReleased(
            f"실행 뒤 VRAM이 {used} MiB로 복귀하지 않았다"
            f"(baseline {baseline_mib}+tolerance {tolerance_mib} MiB)."
        )
    return {
        "released": True,
        "used_mib": used,
        "baseline_mib": int(baseline_mib),
        "tolerance_mib": int(tolerance_mib),
        "ignored_windows_apps": ignored,
        "allowed_names": list(allow_names),
    }


# ------------------------------------------------------------------ 트리 전송

_PULL_TREE_CODE = """
import base64, io, os, sys, tarfile

root = {root!r}
if not os.path.isdir(root):
    sys.stderr.write('missing remote dir: ' + root + '\\n')
    sys.exit(2)
buffer = io.BytesIO()
with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
    tar.add(root, arcname='.')
sys.stdout.write({marker!r} + base64.b64encode(buffer.getvalue()).decode('ascii'))
""".strip()


def _max_pull_bytes(explicit: Optional[int] = None) -> int:
    if explicit is not None:
        return int(explicit)
    raw = os.environ.get(MAX_PULL_ENV, "").strip()
    if not raw:
        return DEFAULT_MAX_PULL_BYTES
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_MAX_PULL_BYTES


def _safe_extract(raw: bytes, local_dir: Path) -> list[Path]:
    """tar 바이트를 로컬에 푼다. 절대 경로·상위 탈출 멤버는 거부한다."""
    written: list[Path] = []
    local_dir = Path(local_dir).resolve()
    local_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            posix = PurePosixPath(member.name)
            parts = [part for part in posix.parts if part not in ("", ".")]
            if posix.is_absolute() or not parts or ".." in parts:
                raise ArtifactMissing(
                    f"tar 멤버가 로컬 디렉터리를 벗어난다: {member.name}"
                )
            target = local_dir.joinpath(*parts)
            try:
                target.resolve().relative_to(local_dir)
            except ValueError as exc:
                raise ArtifactMissing(
                    f"tar 멤버가 로컬 디렉터리를 벗어난다: {member.name}"
                ) from exc
            payload = tar.extractfile(member)
            if payload is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload.read())
            written.append(target)
    return written


def pull_tree(
    remote_dir: str,
    local_dir: Path,
    *,
    paths: Any = None,
    runner: Optional[Runner] = None,
    timeout: float = 180,
    max_bytes: Optional[int] = None,
) -> list[Path]:
    """원격 실행 디렉터리를 `tar | base64` **한 왕복**으로 받는다.

    파일별 왕복(렌더 5~7개 → SSH 핸드셰이크 5~7회)을 없애는 것이 목적이다.
    상한 초과는 조용히 자르지 않고 `TransferTooLarge`로 실패한다.
    """
    paths = paths or GpuHostPaths()
    code = _PULL_TREE_CODE.format(root=str(remote_dir), marker=TAR_MARKER)
    out = ssh_python(
        code, paths=paths, runner=runner, timeout=timeout, what="트리 다운로드"
    )
    marker_at = out.find(TAR_MARKER)
    if marker_at < 0:
        raise ArtifactMissing(f"원격 tar 페이로드가 없다: {remote_dir}")
    encoded = out[marker_at + len(TAR_MARKER) :].strip()
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise Scene3DError(f"원격 tar base64 디코딩 실패: {exc}") from exc
    cap = _max_pull_bytes(max_bytes)
    if len(raw) > cap:
        raise TransferTooLarge(
            f"원격 산출물 {len(raw)} B가 상한 {cap} B를 넘었다"
            f"({MAX_PULL_ENV}). 렌더 해상도·텍스처를 줄이라."
        )
    files = _safe_extract(raw, Path(local_dir))
    if not files:
        raise ArtifactMissing(f"원격 디렉터리에 파일이 없다: {remote_dir}")
    return files


def call(
    argv: Sequence[Any],
    *,
    runner: Optional[Runner] = None,
    timeout: Optional[float] = None,
    log: Any = None,
    what: str = "원격 명령",
) -> Any:
    """`core_exec.run` 경유 실행. 실패는 3D 오류로 분류한다(강제 실행 없음)."""
    runner = _runner(runner)
    kwargs: Dict[str, Any] = {"timeout": timeout, "check": False, "log": log}
    if runner is core_exec.run:
        # 전송 계층만 재시도한다(ssh 255). Blender 비정상 종료는 결정론적 실패다.
        kwargs["retries"] = 1
        kwargs["retry_codes"] = (255,)
        kwargs["retry_on_timeout"] = False
    else:
        kwargs["stdin_text"] = None
    try:
        result = runner(list(argv), **kwargs)
    except FileNotFoundError as exc:
        raise RemoteUnavailable(f"{what}: 실행 파일을 찾을 수 없다({argv[0]})") from exc
    if _timed_out(result):
        raise RenderTimeout(
            f"{what} 시간 초과({timeout}초): {_stderr(result).strip()[:300]}"
        )
    if not _ok(result):
        detail = f"{what} 실패 (종료 코드 {_returncode(result)}): {_stderr(result).strip()[:400]}"
        if _returncode(result) == 255:
            raise RemoteUnavailable(
                f"gp66에 접속할 수 없다(ssh 255). 절전·터널을 확인하라. {detail}"
            )
        raise BlenderRunError(detail)
    return result


def blender_argv(paths: Any, script: str, spec: str) -> list[str]:
    """Blender 온디맨드 실행 argv(고정).

    `--factory-startup`(사용자 애드온·환경설정 비의존), `--background`,
    `--python <template> -- --spec <json>`. `--enable-autoexec`는 쓰지 않는다.
    """
    blender = getattr(paths, "blender_path", "") or GpuHostPaths().blender_path
    distro = getattr(paths, "distro", DEFAULT_WSL_DISTRO)
    remote = (
        f"wsl -d {distro} -- {blender} --factory-startup --background "
        f"--python {script} -- --spec {spec}"
    )
    return ssh_argv(paths, remote)


__all__ = [
    "ArtifactMissing",
    "BlenderRunError",
    "DEFAULT_BASELINE_MIB",
    "DEFAULT_MAX_PULL_BYTES",
    "DEFAULT_TOLERANCE_MIB",
    "GpuBusyError",
    "GpuHostPaths",
    "MAX_PULL_ENV",
    "RemoteCommandError",
    "RemoteUnavailable",
    "RenderTimeout",
    "Scene3DError",
    "TransferTooLarge",
    "VramNotReleased",
    "WINDOWS_IDLE_SHELL_PROCESSES",
    "assert_vram_released",
    "blender_argv",
    "call",
    "check_gpu_idle",
    "probe_host",
    "pull_file",
    "pull_tree",
    "push_file",
    "ssh_argv",
    "ssh_python",
]
