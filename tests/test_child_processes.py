"""FFmpeg and the system codec helper must not outlive the worker or a cancelled job."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from localsr.core.external_ffmpeg import ExternalFFmpeg, ExternalFFmpegError, _run

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups and signals")

ROOT = Path(__file__).resolve().parents[1]


def stand_in(tmp_path: Path) -> tuple[Path, Path]:
    """A program that records its pid and then runs for minutes, like a long conversion."""
    pid_file = tmp_path / "child.pid"
    script = tmp_path / "ffmpeg"
    script.write_text(
        f"#!/bin/sh\necho $$ > '{pid_file}.tmp' && mv '{pid_file}.tmp' '{pid_file}'\nexec sleep 300\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script, pid_file


def read_pid(
    pid_file: Path, timeout: float = 10.0, *, stopped: threading.Event | None = None
) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            text = pid_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            text = ""
        if text:
            return int(text)
        if stopped is not None and stopped.is_set():
            break
        time.sleep(0.02)
    raise AssertionError("the stand-in program never started")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie that nobody has collected yet has already stopped running.
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def assert_gone(pid: int, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive(pid):
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    raise AssertionError(f"process {pid} kept running")


def fake_ffmpeg(script: Path) -> ExternalFFmpeg:
    return ExternalFFmpeg(str(script), "7.0", frozenset())


def test_cancelling_a_conversion_ends_the_program(tmp_path):
    script, pid_file = stand_in(tmp_path)
    cancel = threading.Event()
    finished = threading.Event()
    outcome: list[BaseException | None] = []

    def run_conversion() -> None:
        try:
            _run(fake_ffmpeg(script), ["-i", "x"], cancel_event=cancel, stage="test")
            outcome.append(None)
        except BaseException as error:
            outcome.append(error)
        finally:
            finished.set()

    runner = threading.Thread(target=run_conversion, daemon=True)
    runner.start()

    pid: int | None = None
    try:
        try:
            pid = read_pid(pid_file, timeout=15.0, stopped=finished)
        except AssertionError:
            if outcome and outcome[0] is not None:
                raise outcome[0] from None
            raise
        cancel.set()
        assert finished.wait(timeout=15.0), f"_run did not stop after cancel (pid={pid})"
        assert outcome and isinstance(outcome[0], InterruptedError), (
            f"expected InterruptedError, got {outcome!r}"
        )
        assert_gone(pid)
    finally:
        if pid is not None and alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        runner.join(timeout=2.0)


def test_an_error_while_a_conversion_runs_ends_the_program(tmp_path):
    script, pid_file = stand_in(tmp_path)
    script.write_text(
        f"#!/bin/sh\necho $$ > '{pid_file}'\necho frame=1\nexec sleep 300\n", encoding="utf-8"
    )

    def progress(_frame):
        raise RuntimeError("the progress receiver failed")

    with pytest.raises(RuntimeError, match="progress receiver"):
        _run(
            fake_ffmpeg(script),
            ["-i", "x"],
            cancel_event=None,
            progress=progress,
            stage="test",
        )
    assert_gone(read_pid(pid_file))


WORKER = textwrap.dedent(
    """
    import sys, threading, time
    from pathlib import Path
    from localsr.core.child_processes import stop_children_on_termination
    from localsr.core.external_ffmpeg import ExternalFFmpeg, _run
    from localsr.core.system_codecs import SystemCodecs

    mode, script, program = sys.argv[1], sys.argv[2], sys.argv[3]

    def run_system_helper():
        with SystemCodecs(script, 1)._process(["encode"]) as process:
            process.wait()

    stop_children_on_termination()
    conversion = threading.Thread(
        target=run_system_helper
        if program == "system"
        else lambda: _run(
            ExternalFFmpeg(script, "7.0", frozenset()),
            ["-i", "x"],
            cancel_event=None,
            stage="test",
        ),
        daemon=True,
    )
    conversion.start()
    if mode == "exit":
        time.sleep(1.0)  # the worker ends while the conversion still runs
        sys.exit(0)
    time.sleep(300)
    """
)


def start_worker(mode: str, script: Path, program: str) -> subprocess.Popen:
    """A worker as the host starts it: the leader of its own process group."""
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.Popen(
        [sys.executable, "-c", WORKER, mode, str(script), program],
        env=environment,
        start_new_session=True,
    )


@pytest.fixture
def worker(tmp_path):
    started = []

    def start(mode: str, program: str = "ffmpeg"):
        script, pid_file = stand_in(tmp_path)
        process = start_worker(mode, script, program)
        started.append(process)
        return process, read_pid(pid_file)

    yield start
    for process in started:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def test_the_program_shares_the_workers_process_group(worker):
    process, child = worker("wait")
    assert os.getpgid(child) == process.pid
    assert os.getsid(child) == os.getsid(process.pid)


def test_killing_the_workers_process_group_reaches_the_program(worker):
    process, child = worker("wait")
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    assert_gone(child)


def test_a_terminated_worker_takes_the_program_along(worker):
    process, child = worker("wait")
    process.send_signal(signal.SIGTERM)
    process.wait(timeout=10)
    assert process.returncode == -signal.SIGTERM
    assert_gone(child)


def test_a_worker_that_exits_takes_the_program_along(worker):
    process, child = worker("exit")
    process.wait(timeout=10)
    assert_gone(child)


def test_a_failing_program_is_reported_not_left_running(tmp_path):
    script = tmp_path / "ffmpeg"
    script.write_text("#!/bin/sh\necho broken >&2\nexit 3\n", encoding="utf-8")
    script.chmod(0o755)
    with pytest.raises(ExternalFFmpegError, match="broken"):
        _run(fake_ffmpeg(script), ["-i", "x"], cancel_event=None, stage="test")


@pytest.mark.parametrize("mode", ["wait", "exit"])
def test_the_system_codec_helper_does_not_outlive_the_worker_either(worker, mode):
    process, child = worker(mode, "system")
    assert os.getpgid(child) == process.pid
    if mode == "wait":
        process.send_signal(signal.SIGTERM)
    process.wait(timeout=10)
    assert_gone(child)


@pytest.mark.parametrize(
    ("flag", "module"),
    [("--video-playback-preview", "localsr.core.video_playback"), (None, "localsr.worker.server")],
)
def test_the_worker_entry_points_stop_their_programs_on_termination(monkeypatch, flag, module):
    import importlib

    import localsr.core.child_processes as child_processes
    import localsr.core.gpu_guard as gpu_guard
    from localsr.worker import cli

    calls = []
    monkeypatch.setattr(child_processes, "stop_children_on_termination", lambda: calls.append(1))
    monkeypatch.setattr(gpu_guard, "settle", lambda: None)
    monkeypatch.setattr(
        importlib.import_module(module), "main", lambda *_args: calls.append(2) or 0
    )
    monkeypatch.setattr(sys, "argv", ["localsr"] + ([flag, "in", "out"] if flag else []))
    try:
        cli.main()
    except SystemExit:
        pass
    assert calls == [1, 2]


def test_set_low_priority_updates_self_and_running_children(tmp_path):
    script, pid_file = stand_in(tmp_path)
    code = textwrap.dedent(
        f"""
        import subprocess, sys, time
        from pathlib import Path
        from localsr.core.child_processes import set_low_priority, start, stop

        child = start([{str(script)!r}])
        pid_file = Path({str(pid_file)!r})
        for _ in range(200):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            time.sleep(0.02)
        child_pid = int(pid_file.read_text().strip())
        # CI runners may start jobs at a non-zero nice value; "back to normal" means
        # back to whatever the child started with.
        start_nice = int(subprocess.check_output(["ps", "-o", "nice=", "-p", str(child_pid)], text=True).strip())
        try:
            set_low_priority(True)
            if sys.platform == "linux":
                for pid in (child_pid,):
                    nice = int(subprocess.check_output(["ps", "-o", "nice=", "-p", str(pid)], text=True).strip())
                    assert nice == 10, f"expected nice 10, got {{nice}}"
                set_low_priority(False)
                import os, resource
                # Raising the priority back needs CAP_SYS_NICE or an RLIMIT_NICE that allows
                # the old value; without either the kernel refuses and the value stays.
                soft = resource.getrlimit(resource.RLIMIT_NICE)[0]
                may_raise = (
                    os.geteuid() == 0
                    or soft == resource.RLIM_INFINITY
                    or 20 - soft <= start_nice
                )
                nice = int(subprocess.check_output(["ps", "-o", "nice=", "-p", str(child_pid)], text=True).strip())
                expected = start_nice if may_raise else 10
                assert nice == expected, f"expected nice {{expected}} (may raise: {{may_raise}}), got {{nice}}"
            if sys.platform == "darwin":
                import ctypes
                libc = ctypes.CDLL("libc.dylib")
                assert libc.getpriority(4, 0) == 1
                pri_low = int(subprocess.check_output(["ps", "-o", "pri=", "-p", str(child_pid)], text=True).strip())
                assert pri_low <= 10, f"expected low pri, got {{pri_low}}"
                set_low_priority(False)
                assert libc.getpriority(4, 0) == 0
                pri_normal = int(subprocess.check_output(["ps", "-o", "pri=", "-p", str(child_pid)], text=True).strip())
                assert pri_normal > pri_low
                nice = int(subprocess.check_output(["ps", "-o", "nice=", "-p", str(child_pid)], text=True).strip())
                assert nice == start_nice, f"normal priority must be fully back, got nice {{nice}}, started at {{start_nice}}"
        finally:
            stop(child, grace=1.0)
        """
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    subprocess.run([sys.executable, "-c", code], env=env, check=True)


def test_linux_low_priority_switched_off_restores_the_nice_it_lowered(monkeypatch):
    """Switching Low priority off gives a Linux process back the nice value it had, where the
    kernel allows raising it again; where it refuses, a later switch still knows that value."""
    # Imported for this system before the platform is faked below: psutil picks its
    # platform module at import.
    import psutil  # noqa: F401

    import localsr.core.child_processes as child_processes

    pid = 4242
    nice = {pid: 0}
    allowed = {"raise": True}

    def getpriority(which, who):
        assert which == os.PRIO_PROCESS
        return nice[who]

    def setpriority(which, who, value):
        assert which == os.PRIO_PROCESS
        if value < nice[who] and not allowed["raise"]:
            raise PermissionError(13, "Permission denied")
        nice[who] = value

    monkeypatch.setattr(child_processes.sys, "platform", "linux")
    monkeypatch.setattr(child_processes.os, "name", "posix")
    # Windows has no PRIO_PROCESS; it is 0 on Linux and macOS.
    monkeypatch.setattr(child_processes.os, "PRIO_PROCESS", 0, raising=False)
    monkeypatch.setattr(child_processes.os, "getpriority", getpriority, raising=False)
    monkeypatch.setattr(child_processes.os, "setpriority", setpriority, raising=False)
    monkeypatch.setattr(child_processes, "_normal_nice", {}, raising=False)

    child_processes._apply_pid_priority(pid, True)
    assert nice[pid] == 10
    child_processes._apply_pid_priority(pid, False)
    assert nice[pid] == 0

    # Refused: the value stays low, and the next attempt still restores the first value.
    child_processes._apply_pid_priority(pid, True)
    allowed["raise"] = False
    child_processes._apply_pid_priority(pid, False)
    assert nice[pid] == 10
    child_processes._apply_pid_priority(pid, True)
    allowed["raise"] = True
    child_processes._apply_pid_priority(pid, False)
    assert nice[pid] == 0

    # A process started niced by someone else is never raised above where it started.
    nice[pid] = 15
    child_processes._apply_pid_priority(pid, True)
    child_processes._apply_pid_priority(pid, False)
    assert nice[pid] == 15


def test_stop_process_tree_ends_a_program_that_ignores_terminate_and_its_child(tmp_path):
    """The edit guard's sd-cli must not survive a guard that is killed instead of exiting."""
    from localsr.core.child_processes import stop_process_tree

    pid_file = tmp_path / "grandchild.pid"
    parent_code = (
        "import signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"child = subprocess.Popen(['sh', '-c', 'echo $$ > {pid_file}; exec sleep 300'])\n"
        "time.sleep(300)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", parent_code])
    grandchild = None
    try:
        grandchild = read_pid(pid_file)
        stop_process_tree(parent)
        assert parent.poll() is not None
        import psutil

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and psutil.pid_exists(grandchild):
            try:
                if psutil.Process(grandchild).status() == psutil.STATUS_ZOMBIE:
                    break
            except psutil.NoSuchProcess:
                break
            time.sleep(0.05)
        assert not psutil.pid_exists(grandchild) or (
            psutil.Process(grandchild).status() == psutil.STATUS_ZOMBIE
        )
    finally:
        if parent.poll() is None:
            parent.kill()
        if grandchild is not None:
            try:
                os.kill(grandchild, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_low_priority_switched_on_mid_edit_reaches_sd_cli_behind_the_guard(tmp_path):
    """The worker starts the edit guard and the guard starts sd-cli: the switch has to reach
    the grandchild, which does the work. Runs in a subprocess so the test runner keeps its own
    priority."""
    code = textwrap.dedent(
        f"""
        import hashlib, json, subprocess, sys, time
        from pathlib import Path
        from localsr.core.child_processes import set_low_priority, start, stop

        pid_file = Path({str(tmp_path / "sd-cli.pid")!r})
        fake = Path({str(tmp_path / "fake_sd_cli.py")!r})
        fake.write_text(
            "import os, pathlib, sys, time\\n"
            "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\\n"
            "time.sleep(300)\\n"
        )
        spec = json.dumps({{
            "command": [sys.executable, str(fake), str(pid_file)],
            "plan": {{"required_ram": 1, "reserve_ram": 1, "gpu_budget": 1 << 30,
                      "max_dimension": 512, "process_limit": 1 << 60}},
            "unified": False,
            "swap_used": 0,
        }}).encode()
        spec_file = Path({str(tmp_path / "guard.json")!r})
        spec_file.write_bytes(spec)
        guard = start(
            [sys.executable, "-m", "localsr.worker", "--edit-guard",
             hashlib.sha256(spec).hexdigest(), str(spec_file)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        def ps(pid, field):
            return int(subprocess.check_output(["ps", "-o", field + "=", "-p", str(pid)], text=True))

        try:
            for _ in range(600):
                if pid_file.exists() and pid_file.read_text().strip():
                    break
                time.sleep(0.05)
            sd_cli = int(pid_file.read_text())
            start_nice = ps(sd_cli, "nice")
            normal = ps(sd_cli, "pri" if sys.platform == "darwin" else "nice")
            set_low_priority(True)
            low = ps(sd_cli, "pri" if sys.platform == "darwin" else "nice")
            if sys.platform == "darwin":
                assert low <= 10 and low < normal, (normal, low)
            else:
                assert low == 10, (normal, low)
            if sys.platform == "darwin":
                set_low_priority(False)
                # Dynamic Mach scheduling priority can shift by a few points between startup and
                # sleep; leaving background QoS raises pri back out of the <= 10 throttle band.
                after = ps(sd_cli, "pri")
                for _ in range(50):
                    if after > 10 and after > low:
                        break
                    time.sleep(0.02)
                    after = ps(sd_cli, "pri")
                assert after > 10 and after > low, (normal, low, after)
                after_nice = ps(sd_cli, "nice")
                assert after_nice == start_nice, (start_nice, after_nice)
        finally:
            guard.stdin.close()
            stop(guard, grace=5.0)
        """
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    subprocess.run([sys.executable, "-c", code], env=env, check=True, timeout=120)


@pytest.fixture
def frozen_engine(tmp_path, monkeypatch):
    """A frozen Linux engine at APPDIR/usr/lib/LocalSR/engine, as the AppImage holds it."""
    appdir = tmp_path / ".mount_LocalSabc"
    engine = appdir / "usr" / "lib" / "LocalSR" / "engine"
    internal = engine / "_internal"
    internal.mkdir(parents=True)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    monkeypatch.setattr(sys, "executable", str(engine / "localsr-worker"))
    monkeypatch.delenv("APPDIR", raising=False)
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    return appdir, internal


def apprun_library_path(appdir: Path, user: str = "") -> str:
    """LD_LIBRARY_PATH as the AppImage's AppRun sets it: its own folders, then the user's."""
    folders = ("usr/lib", "usr/lib/x86_64-linux-gnu", "usr/lib64", "lib", "lib/x86_64-linux-gnu")
    return "".join(f"{appdir}/{folder}/:" for folder in folders) + user


def test_a_system_program_gets_nothing_of_the_appimage(frozen_engine, monkeypatch, tmp_path):
    # #264: the AppImage's AppRun puts its own libraries first on LD_LIBRARY_PATH, and
    # PyInstaller keeps that value as LD_LIBRARY_PATH_ORIG. Restoring it handed the user's
    # FFmpeg the AppImage's older libgnutls, and Fedora 45's FFmpeg exited with code 1.
    from localsr.core.child_processes import native_environment

    appdir, internal = frozen_engine
    original = apprun_library_path(appdir, "/opt/cuda/lib64")
    monkeypatch.setenv("APPDIR", str(appdir))
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{internal}/cv2/../../lib:{internal}:{original}")
    # The rest of what AppRun and its hooks set, as captured from 0.7.4's worker on ddp.
    monkeypatch.setenv("PYTHONHOME", f"{appdir}/usr/")
    monkeypatch.setenv("PYTHONPATH", f"{appdir}/usr/share/pyshared/:")
    monkeypatch.setenv("GIO_MODULE_DIR", f"{appdir}//usr/lib/gio/modules")
    monkeypatch.setenv("GST_PLUGIN_SYSTEM_PATH_1_0", f"{appdir}/usr/lib/gstreamer-1.0:")
    monkeypatch.setenv("XDG_DATA_DIRS", f"{appdir}/usr/share/:{appdir}/usr/share:/usr/share")
    monkeypatch.setenv("PATH", f"{appdir}/usr/bin/:{appdir}/bin/:/usr/local/bin:/usr/bin")
    monkeypatch.setenv("LOCALSR_WORK_DIR", str(tmp_path / "work"))

    environment = native_environment()

    assert environment["LD_LIBRARY_PATH"] == "/opt/cuda/lib64"
    for name in ("PYTHONHOME", "PYTHONPATH", "GIO_MODULE_DIR", "GST_PLUGIN_SYSTEM_PATH_1_0"):
        assert name not in environment, name
    assert environment["XDG_DATA_DIRS"] == "/usr/share"
    assert environment["PATH"] == "/usr/local/bin:/usr/bin"
    assert environment["LOCALSR_WORK_DIR"] == str(tmp_path / "work")
    assert not any(str(appdir) in value for value in environment.values())

    # Without a library path of the user's own, none is left: an empty entry would make the
    # program look for libraries in its working folder.
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", apprun_library_path(appdir))
    assert "LD_LIBRARY_PATH" not in native_environment()


def test_a_system_program_gets_no_engine_folder_from_the_saved_library_path(
    frozen_engine, monkeypatch
):
    # A frozen program the engine starts (the edit guard) inherits the engine's library path,
    # and PyInstaller saves that, engine folder included, as LD_LIBRARY_PATH_ORIG. The .deb
    # has no AppImage around the engine.
    from localsr.core.child_processes import native_environment

    _appdir, internal = frozen_engine
    inherited = f"{internal}/cv2/../../lib:{internal}:/opt/user/lib"
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", inherited)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{internal}:{inherited}")
    assert native_environment()["LD_LIBRARY_PATH"] == "/opt/user/lib"

    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/user/lib")
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{internal}/cv2/../../lib:{internal}:/opt/user/lib")
    assert native_environment()["LD_LIBRARY_PATH"] == "/opt/user/lib"

    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG")
    assert "LD_LIBRARY_PATH" not in native_environment()


def test_macos_keeps_the_saved_library_path(frozen_engine, monkeypatch):
    from localsr.core.child_processes import native_environment

    appdir, internal = frozen_engine
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("DYLD_LIBRARY_PATH_ORIG", "/opt/user/lib")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", f"{internal}:/opt/user/lib")
    monkeypatch.setenv("PATH", f"{internal}:/usr/bin")
    environment = native_environment()
    assert environment["DYLD_LIBRARY_PATH"] == "/opt/user/lib"
    assert environment["PATH"] == f"{internal}:/usr/bin"


def test_the_users_own_folders_are_compared_not_visited(frozen_engine, monkeypatch):
    # On ddp a folder on PATH led to an automount whose drive was not attached: resolving the
    # entries blocked the engine for minutes before a single FFmpeg start.
    from localsr.core.child_processes import native_environment

    appdir, _internal = frozen_engine
    monkeypatch.setenv("APPDIR", str(appdir))
    monkeypatch.setenv("PATH", f"{appdir}/usr/bin/:/mnt/t7/bin:/usr/bin")

    def visited(path, *args, **kwargs):
        raise AssertionError(f"visited {path!r}")

    with monkeypatch.context() as patch:
        for name in ("stat", "lstat", "readlink"):
            patch.setattr(os, name, visited)
        patch.setattr(os.path, "realpath", visited)
        environment = native_environment()
    assert environment["PATH"] == "/mnt/t7/bin:/usr/bin"
