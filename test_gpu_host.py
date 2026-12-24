"""gpu_host 단위 테스트 — SSH·GPU·ComfyUI 없이 결정론 목으로만 (GRAPH-171).

검증 축:
1. Windows+WSL 이중 프로브: 어느 한쪽만 바쁘면 `GpuBusyError`.
2. ComfyUI가 떠 있으면 compute-apps가 비어도 거부한다.
3. baseline VRAM(142)+tolerance(256) 경계, 실행 후 복귀 검증.
4. `pull_tree`는 tar|base64 **한 왕복**이고 상한 초과는 `TransferTooLarge`.
5. ssh 실패 분류(255=RemoteUnavailable, 그 외=RemoteCommandError).
6. `--force`류 강제 실행 인자가 없다(공유 GPU 불변 규칙).
"""

from __future__ import annotations

import base64
import inspect
import io
import json
import tarfile
from pathlib import Path

import pytest

from graphs.adapters import gpu_host


class Result:
    def __init__(
        self,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
        *,
        timed_out: bool = False,
    ):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


class ScriptRunner:
    """stdin/argv를 보고 결정론 응답을 돌려주는 목 러너."""

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict] = []

    def __call__(self, argv, *, stdin_text=None, timeout=300, check=False, log=None):
        self.calls.append(
            {
                "argv": [str(arg) for arg in argv],
                "stdin": stdin_text,
                "timeout": timeout,
            }
        )
        return self.handler(argv, stdin_text)


def probe_runner(**payload) -> ScriptRunner:
    document = {
        "windows_apps": [],
        "wsl_apps": [],
        "vram": {"name": "RTX 3070 Laptop", "used_mib": 142, "total_mib": 8192},
        "comfyui": False,
        "blender_version": "Blender 4.2.23 LTS",
    }
    document.update(payload)

    def handler(argv, stdin):
        return Result(0, json.dumps(document))

    return ScriptRunner(handler)


def result_runner(document: dict):
    return ScriptRunner(lambda argv, stdin: Result(0, json.dumps(document)))


def make_tar(files: dict[str, bytes]) -> str:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# 1. 이중 프로브
# ---------------------------------------------------------------------------


def test_probe_host_reads_single_round_trip():
    runner = probe_runner()
    info = gpu_host.probe_host(runner=runner)
    assert info["blender_version"] == "Blender 4.2.23 LTS"
    assert info["vram"]["used_mib"] == 142
    assert len(runner.calls) == 1
    assert runner.calls[0]["argv"][:4] == ["ssh", "-o", "BatchMode=yes", "-o"]
    assert "wsl -d Ubuntu -- python3" in runner.calls[0]["argv"][-1]


def test_windows_app_makes_gpu_busy():
    runner = probe_runner(windows_apps=["4123, chrome.exe, 900MiB"])
    with pytest.raises(gpu_host.GpuBusyError):
        gpu_host.check_gpu_idle(runner=runner)


def test_wsl_app_makes_gpu_busy():
    runner = probe_runner(wsl_apps=["77, python, 5GiB"])
    with pytest.raises(gpu_host.GpuBusyError):
        gpu_host.check_gpu_idle(runner=runner)


def test_comfyui_running_is_refused_even_when_empty():
    runner = probe_runner(comfyui=True)
    with pytest.raises(gpu_host.GpuBusyError):
        gpu_host.check_gpu_idle(runner=runner)


def test_idle_host_passes():
    runner = probe_runner()
    outcome = gpu_host.check_gpu_idle(runner=runner)
    assert outcome["idle"] is True
    assert outcome["comfyui"] is False


def test_legacy_list_probe_shape_is_supported():
    # visual_hybrid 테스트 목은 compute-apps 문자열 목록을 그대로 돌려준다.
    idle = result_runner([])
    assert gpu_host.check_gpu_idle(runner=idle)["idle"] is True
    busy = result_runner(["1234, python, 5GiB"])
    with pytest.raises(gpu_host.GpuBusyError):
        gpu_host.check_gpu_idle(runner=busy)


# ---------------------------------------------------------------------------
# 2. VRAM 경계
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("used,expected", [(142, True), (398, True), (399, False)])
def test_vram_baseline_tolerance(used, expected):
    runner = probe_runner(vram={"name": "RTX", "used_mib": used, "total_mib": 8192})
    if expected:
        assert gpu_host.check_gpu_idle(runner=runner)["idle"] is True
    else:
        with pytest.raises(gpu_host.GpuBusyError):
            gpu_host.check_gpu_idle(runner=runner)


# ---------------------------------------------------------------------------
# 3. 실행 후 VRAM 복귀
# ---------------------------------------------------------------------------


def test_assert_vram_released_passes():
    runner = result_runner({"apps": [], "used_mib": 142})
    outcome = gpu_host.assert_vram_released(runner=runner)
    assert outcome["released"] is True
    assert outcome["baseline_mib"] == 142
    assert outcome["tolerance_mib"] == 256


def test_leftover_process_is_vram_not_released():
    runner = result_runner({"apps": ["88, python, 4GiB"], "used_mib": 150})
    with pytest.raises(gpu_host.VramNotReleased):
        gpu_host.assert_vram_released(runner=runner)


def test_high_vram_after_run_is_not_released():
    runner = result_runner({"apps": [], "used_mib": 500})
    with pytest.raises(gpu_host.VramNotReleased):
        gpu_host.assert_vram_released(runner=runner)


# ---------------------------------------------------------------------------
# 4. tar|base64 한 왕복
# ---------------------------------------------------------------------------


def test_pull_tree_single_round_trip(tmp_path):
    payload = make_tar({"audit.json": b'{"a":1}', "front.png": b"\x89PNG"})
    runner = ScriptRunner(
        lambda argv, stdin: Result(0, "noise\nSCENE3D_TAR:" + payload)
    )
    files = gpu_host.pull_tree("/remote/run", tmp_path / "local", runner=runner)
    assert len(runner.calls) == 1
    assert {path.name for path in files} == {"audit.json", "front.png"}
    assert (tmp_path / "local" / "audit.json").read_bytes() == b'{"a":1}'


def test_pull_tree_raises_when_too_large(tmp_path, monkeypatch):
    monkeypatch.setenv(gpu_host.MAX_PULL_ENV, "16")
    payload = make_tar({"big.bin": b"\x00" * 4096})
    runner = ScriptRunner(lambda argv, stdin: Result(0, "SCENE3D_TAR:" + payload))
    with pytest.raises(gpu_host.TransferTooLarge):
        gpu_host.pull_tree("/remote/run", tmp_path / "local", runner=runner)


def test_pull_tree_missing_marker_raises(tmp_path):
    runner = ScriptRunner(lambda argv, stdin: Result(0, "nothing here"))
    with pytest.raises(gpu_host.ArtifactMissing):
        gpu_host.pull_tree("/remote/run", tmp_path / "local", runner=runner)


def test_pull_tree_rejects_path_traversal(tmp_path):
    payload = make_tar({"../../escape.txt": b"boom"})
    runner = ScriptRunner(lambda argv, stdin: Result(0, "SCENE3D_TAR:" + payload))
    with pytest.raises(gpu_host.ArtifactMissing):
        gpu_host.pull_tree("/remote/run", tmp_path / "local", runner=runner)
    assert not (tmp_path / "escape.txt").exists()


def test_pull_tree_explicit_cap_parameter(tmp_path):
    payload = make_tar({"small.txt": b"ok"})
    runner = ScriptRunner(lambda argv, stdin: Result(0, "SCENE3D_TAR:" + payload))
    with pytest.raises(gpu_host.TransferTooLarge):
        gpu_host.pull_tree(
            "/remote/run", tmp_path / "local", runner=runner, max_bytes=4
        )


# ---------------------------------------------------------------------------
# 5. ssh 실패 분류
# ---------------------------------------------------------------------------


def test_ssh_255_is_remote_unavailable():
    runner = ScriptRunner(lambda argv, stdin: Result(255, "", "ssh: connect refused"))
    with pytest.raises(gpu_host.RemoteUnavailable):
        gpu_host.ssh_python("print('x')", runner=runner)


def test_ssh_nonzero_is_remote_command_error():
    runner = ScriptRunner(lambda argv, stdin: Result(1, "", "Traceback ..."))
    with pytest.raises(gpu_host.RemoteCommandError):
        gpu_host.ssh_python("print('x')", runner=runner)


def test_ssh_timeout_is_render_timeout():
    runner = ScriptRunner(lambda argv, stdin: Result(-9, "", "", timed_out=True))
    with pytest.raises(gpu_host.RenderTimeout):
        gpu_host.ssh_python("print('x')", runner=runner)


# ---------------------------------------------------------------------------
# 6. 파일 브리지
# ---------------------------------------------------------------------------


def test_push_file_sends_base64_payload(tmp_path):
    local = tmp_path / "spec.json"
    local.write_bytes(b'{"seed":1}')
    runner = ScriptRunner(lambda argv, stdin: Result(0, ""))
    gpu_host.push_file(local, "/remote/spec.json", runner=runner)
    assert len(runner.calls) == 1
    call = runner.calls[0]
    # 코드는 base64 `-c`로 가고 stdin이 파일 payload다(base64).
    assert call["stdin"] == base64.b64encode(b'{"seed":1}').decode("ascii")
    assert "wsl -d Ubuntu -- python3 -u -c" in call["argv"][-1]


def test_pull_file_decodes_base64(tmp_path):
    payload = base64.b64encode(b"hello").decode("ascii")
    runner = ScriptRunner(lambda argv, stdin: Result(0, payload))
    target = gpu_host.pull_file("/remote/x.bin", tmp_path / "x.bin", runner=runner)
    assert target.read_bytes() == b"hello"


def test_empty_pull_is_artifact_missing(tmp_path):
    runner = ScriptRunner(lambda argv, stdin: Result(0, ""))
    with pytest.raises(gpu_host.ArtifactMissing):
        gpu_host.pull_file("/remote/x.bin", tmp_path / "x.bin", runner=runner)


# ---------------------------------------------------------------------------
# 7. 실행 규약 — 강제 실행 없음
# ---------------------------------------------------------------------------


def test_blender_argv_uses_factory_startup_and_spec():
    paths = gpu_host.GpuHostPaths()
    argv = gpu_host.blender_argv(paths, "/runs/1/stage_mesh.py", "/runs/1/clay.json")
    remote = argv[-1]
    assert "--factory-startup" in remote
    assert "--background" in remote
    assert "--python /runs/1/stage_mesh.py" in remote
    assert "--spec /runs/1/clay.json" in remote
    assert "--enable-autoexec" not in remote
    assert argv[0] == "ssh"


def test_no_force_flag_anywhere():
    for func in (
        gpu_host.check_gpu_idle,
        gpu_host.assert_vram_released,
        gpu_host.pull_tree,
    ):
        names = set(inspect.signature(func).parameters)
        assert not {name for name in names if "force" in name or "kill" in name}


def test_call_classifies_blender_failure():
    runner = ScriptRunner(lambda argv, stdin: Result(3, "", "Blender crashed"))
    with pytest.raises(gpu_host.BlenderRunError):
        gpu_host.call(["ssh", "host", "blender"], runner=runner)


# ---------------------------------------------------------------------------
# 8. Windows WDDM 유휴 데스크톱 셸 — 오탐만 좁게 무시
# ---------------------------------------------------------------------------

#: `mindulle-gp66`의 실제 `nvidia-smi.exe` 출력(gp66_scene3d_probe.py 실측).
REAL_GP66_WINDOWS_IDLE_ROWS = [
    "2120, C:\\Windows\\System32\\dwm.exe, [N/A]",
    "10276, C:\\Windows\\explorer.exe, [N/A]",
]


def test_windows_idle_shell_allowlist_is_closed():
    assert gpu_host.WINDOWS_IDLE_SHELL_PROCESSES == frozenset(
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


def test_windows_wddm_idle_desktop_shells_pass_guard_and_release():
    runner = probe_runner(windows_apps=list(REAL_GP66_WINDOWS_IDLE_ROWS))
    outcome = gpu_host.check_gpu_idle(runner=runner)
    assert outcome["idle"] is True
    assert outcome["ignored_windows_apps"] == REAL_GP66_WINDOWS_IDLE_ROWS

    # 원본 행은 디버그용으로 남고, 연산 목록에서만 빠진다.
    info = gpu_host.probe_host(runner=runner)
    assert info["windows_apps"] == REAL_GP66_WINDOWS_IDLE_ROWS
    assert info["apps"] == []

    release = result_runner(
        {
            "windows_apps": list(REAL_GP66_WINDOWS_IDLE_ROWS),
            "wsl_apps": [],
            "used_mib": 142,
        }
    )
    released = gpu_host.assert_vram_released(runner=release)
    assert released["released"] is True
    assert released["ignored_windows_apps"] == REAL_GP66_WINDOWS_IDLE_ROWS


@pytest.mark.parametrize(
    "name",
    [
        "C:\\Windows\\System32\\DWM.EXE",
        "C:/Windows/Explorer.exe",
        "c:/windows/system32/dwm.exe",
        "DWM.EXE",
        "C:/Windows/System32/SearchHost.exe",
        '"C:\\Windows\\System32\\dwm.exe"',
    ],
)
def test_windows_shell_name_case_and_path_variants_are_ignored(name):
    runner = probe_runner(windows_apps=[f"77, {name}, [N/A]"])
    assert gpu_host.check_gpu_idle(runner=runner)["idle"] is True


def test_gp66_windows_gui_apps_with_na_memory_are_ignored():
    """GP66 WDDM이 Figma·Notepad를 [N/A]로 나열해도 실제 VRAM은 유휴다."""
    rows = [
        "6548, C:\\Users\\hoofo\\AppData\\Local\\Figma\\app-126.11.11\\Figma.exe, [N/A]",
        "22012, C:\\Users\\hoofo\\AppData\\Local\\Figma\\app-126.11.11\\Figma.exe, [N/A]",
        "9724, C:\\Program Files\\WindowsApps\\Microsoft.WindowsNotepad_11.2609.11.0_x64__8wekyb3d8bbwe\\Notepad\\Notepad.exe, [N/A]",
    ]
    runner = probe_runner(windows_apps=rows)
    outcome = gpu_host.check_gpu_idle(runner=runner)
    assert outcome["idle"] is True
    assert outcome["ignored_windows_apps"] == rows


@pytest.mark.parametrize(
    "memory", ["[N/A]", "N/A", "Not Supported", "unknown", "", "0", "0 MiB", "0.0 MiB"]
)
def test_windows_shell_unknown_or_zero_memory_is_ignored(memory):
    runner = probe_runner(
        windows_apps=[f"2120, C:\\Windows\\System32\\dwm.exe, {memory}"]
    )
    assert gpu_host.check_gpu_idle(runner=runner)["idle"] is True


@pytest.mark.parametrize("memory", ["256 MiB", "1 MiB", "0.5 MiB", "4GiB"])
def test_windows_shell_with_nonzero_memory_is_busy(memory):
    runner = probe_runner(
        windows_apps=[f"2120, C:\\Windows\\System32\\dwm.exe, {memory}"]
    )
    with pytest.raises(gpu_host.GpuBusyError):
        gpu_host.check_gpu_idle(runner=runner)
    release = result_runner(
        {
            "windows_apps": [f"2120, C:\\Windows\\System32\\dwm.exe, {memory}"],
            "wsl_apps": [],
            "used_mib": 142,
        }
    )
    with pytest.raises(gpu_host.VramNotReleased):
        gpu_host.assert_vram_released(runner=release)


@pytest.mark.parametrize(
    "name",
    ["python.exe", "blender.exe", "obs64.exe", "chrome.exe", "whisper.exe"],
)
def test_windows_non_shell_with_na_memory_is_still_busy(name):
    for memory in ("[N/A]", "0 MiB"):
        runner = probe_runner(windows_apps=[f"999, C:\\Tools\\{name}, {memory}"])
        with pytest.raises(gpu_host.GpuBusyError):
            gpu_host.check_gpu_idle(runner=runner)


def test_wsl_shell_row_is_never_ignored():
    # WSL 행은 소스가 다르므로 Windows 셸 allowlist를 적용하면 안 된다.
    runner = probe_runner(wsl_apps=["2120, dwm.exe, [N/A]"])
    with pytest.raises(gpu_host.GpuBusyError):
        gpu_host.check_gpu_idle(runner=runner)

    combined = probe_runner(
        windows_apps=list(REAL_GP66_WINDOWS_IDLE_ROWS),
        wsl_apps=["4242, /usr/bin/python3, 512MiB"],
    )
    with pytest.raises(gpu_host.GpuBusyError):
        gpu_host.check_gpu_idle(runner=combined)

    release = result_runner(
        {
            "windows_apps": list(REAL_GP66_WINDOWS_IDLE_ROWS),
            "wsl_apps": ["2120, dwm.exe, [N/A]"],
            "used_mib": 142,
        }
    )
    with pytest.raises(gpu_host.VramNotReleased):
        gpu_host.assert_vram_released(runner=release)


def test_windows_idle_shells_do_not_mask_high_vram():
    runner = probe_runner(
        windows_apps=list(REAL_GP66_WINDOWS_IDLE_ROWS),
        vram={"name": "RTX", "used_mib": 500, "total_mib": 8192},
    )
    with pytest.raises(gpu_host.GpuBusyError):
        gpu_host.check_gpu_idle(runner=runner)


def test_windows_non_shell_leftover_fails_release():
    release = result_runner(
        {
            "windows_apps": ["999, C:\\Windows\\python.exe, [N/A]"],
            "wsl_apps": [],
            "used_mib": 142,
        }
    )
    with pytest.raises(gpu_host.VramNotReleased):
        gpu_host.assert_vram_released(runner=release)
