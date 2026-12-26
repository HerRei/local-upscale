"""Tests for AMD Radeon VII (gfx906) safeguards and benchmark script fixes."""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parents[1]


def _load_script_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_kfd(tmp_path: Path, nodes: list[tuple[int, int, int | None]]) -> Path:
    kfd = tmp_path / "kfd"
    topo = kfd / "kfd" / "topology" / "nodes"
    topo.mkdir(parents=True)
    for node_id, gpu_id, target in nodes:
        node_dir = topo / str(node_id)
        node_dir.mkdir()
        (node_dir / "gpu_id").write_text(f"{gpu_id}\n", encoding="utf-8")
        props = [f"cpu_cores_count {0 if gpu_id else 16}"]
        if target is not None:
            props.append(f"gfx_target_version {target}")
        (node_dir / "properties").write_text("\n".join(props) + "\n", encoding="utf-8")
    return kfd


def _fake_torch(*, hip: str | None, devices: list[tuple[str, int, int]]):
    def get_device_properties(index: int):
        name, major, minor = devices[index]
        return SimpleNamespace(gcnArchName=name, major=major, minor=minor)

    return SimpleNamespace(
        version=SimpleNamespace(hip=hip),
        cuda=SimpleNamespace(
            is_available=lambda: bool(devices),
            device_count=lambda: len(devices),
            current_device=lambda: 0,
            get_device_properties=get_device_properties,
        ),
    )


def _patch_fake_gpu(
    monkeypatch: pytest.MonkeyPatch,
    *,
    hip: str | None = None,
    devices: dict[int, SimpleNamespace] | None = None,
    emulated_bf16_devices: set[int] | None = None,
    default_index: int = 0,
) -> dict[str, int]:
    if devices is None:
        devices = {0: SimpleNamespace(major=8, minor=9, name="NVIDIA L4")}
    emulated = set() if emulated_bf16_devices is None else set(emulated_bf16_devices)
    state = {"current": default_index}

    @contextmanager
    def _on_device(dev):
        previous = state["current"]
        if isinstance(dev, int):
            idx = dev
        else:
            parsed = torch.device(dev)
            idx = previous if parsed.index is None else parsed.index
        state["current"] = idx
        try:
            yield
        finally:
            state["current"] = previous

    monkeypatch.setattr(torch.version, "hip", hip, raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: len(devices))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: state["current"])
    monkeypatch.setattr(torch.cuda, "device", _on_device)
    monkeypatch.setattr(
        torch.cuda,
        "get_device_properties",
        lambda idx=None: devices[
            state["current"]
            if idx is None
            else torch.device(idx).index
            if not isinstance(idx, int)
            else idx
        ],
    )
    monkeypatch.setattr(
        torch.cuda,
        "_check_bf16_tensor_supported",
        lambda idx: idx in emulated,
        raising=False,
    )
    return state


# ----- Item 1: per-model gfx906 MIOPEN_DEBUG_CONV_GEMM allowlist + worker reuse --------------


@pytest.mark.parametrize(
    "model",
    [
        "FlashVSR",
        "flashvsr",
        "flashvsr_v11",
        "SeedVR2",
        "seedvr2",
        "seedvr2_3b",
        "seedvr2_3b_q4",
        "seedvr2_3b_fp8",
        "seedvr2_7b_q4",
    ],
)
def test_gfx906_gemm_allowlisted_models_stay_unset(model):
    from localsr.core.rocm_env import (
        GFX906_GEMM_SAFE_MODELS,
        MIOPEN_GEMM_ENV,
        configure_rocm_miopen_for_device,
        rocm_env_decisions,
    )

    assert {"flashvsr", "seedvr2"} <= set(GFX906_GEMM_SAFE_MODELS)
    # Lane 514: BiRefNet segfaults on the VII with GEMM unset (its ASPP 1x1 conv on the
    # pooled 1x1 map), so it is not on the list.
    assert "birefnet" not in GFX906_GEMM_SAFE_MODELS
    decisions = rocm_env_decisions("gfx906:sramecc+:xnack-", "rocm", {}, model=model)
    assert MIOPEN_GEMM_ENV not in decisions
    assert decisions["MIOPEN_FIND_MODE"] == "FAST"

    fake_vii = _fake_torch(hip="7.2.0", devices=[("gfx906:sramecc+:xnack-", 9, 0)])
    env: dict[str, str] = {}
    assert (
        configure_rocm_miopen_for_device("cuda", 0, env=env, torch_module=fake_vii, model=model)
        is False
    )
    assert MIOPEN_GEMM_ENV not in env


@pytest.mark.parametrize(
    "model",
    [
        "NAFNet",
        "nafnet_sidd_width64",
        "nafnet_gopro_deblur",
        "NAFNet-SIDD-width64.pth",
        "localsr_faces_x1",
        "Faces",
        "ESRGAN",
        "FBCNN",
        "SCUNet",
        "DDColor",
        "BiRefNet",
        "birefnet",
        "birefnet_general",
        "/models/birefnet_general.safetensors",
        "kandinsky_vsr",
        "kandinsky_imagesr_2_q8",
        "unknown_model",
        "",
        None,
    ],
)
def test_gfx906_gemm_non_allowlisted_and_unknown_models_set_zero(model):
    from localsr.core.rocm_env import (
        MIOPEN_GEMM_ENV,
        configure_rocm_miopen_for_device,
        rocm_env_decisions,
    )

    decisions = rocm_env_decisions("gfx906", "rocm", {}, model=model)
    assert decisions[MIOPEN_GEMM_ENV] == "0"

    fake_vii = _fake_torch(hip="7.2.0", devices=[("gfx906", 9, 0)])
    env: dict[str, str] = {}
    assert (
        configure_rocm_miopen_for_device("cuda", 0, env=env, torch_module=fake_vii, model=model)
        is True
    )
    assert env[MIOPEN_GEMM_ENV] == "0"


@pytest.mark.parametrize("user_value", ["1", "0", ""])
@pytest.mark.parametrize("model", ["NAFNet", "FlashVSR", "BiRefNet", None])
def test_gfx906_gemm_user_override_always_wins(user_value, model):
    from localsr.core.rocm_env import (
        MIOPEN_GEMM_ENV,
        configure_rocm_miopen_for_device,
        rocm_env_decisions,
    )

    decisions = rocm_env_decisions("gfx906", "rocm", {MIOPEN_GEMM_ENV: user_value}, model=model)
    assert MIOPEN_GEMM_ENV not in decisions

    fake_vii = _fake_torch(hip="7.2.0", devices=[("gfx906", 9, 0)])
    env = {MIOPEN_GEMM_ENV: user_value}
    assert (
        configure_rocm_miopen_for_device("cuda", 0, env=env, torch_module=fake_vii, model=model)
        is False
    )
    assert env[MIOPEN_GEMM_ENV] == user_value


@pytest.mark.parametrize(
    "arch,backend",
    [
        ("gfx1200", "rocm"),
        ("gfx1100", "rocm"),
        ("gfx906", "cuda"),
        ("gfx906", "mps"),
        ("gfx906", "cpu"),
    ],
)
@pytest.mark.parametrize("model", ["NAFNet", "FlashVSR", None])
def test_non_gfx906_and_non_rocm_never_set_miopen_gemm(arch, backend, model):
    from localsr.core.rocm_env import MIOPEN_GEMM_ENV, rocm_env_decisions

    decisions = rocm_env_decisions(arch, backend, {}, model=model)
    assert MIOPEN_GEMM_ENV not in decisions


def test_inference_engine_load_model_runs_birefnet_with_gemm_off_on_gfx906(monkeypatch):
    import localsr.core.inference as inference
    from localsr.core.inference import InferenceEngine

    class _FakeModel(nn.Module):
        def to(self, *args, **kwargs):
            return self

        def eval(self):
            return self

    class _FakeAdapter:
        def __init__(self, arch: str):
            self.status_callback = None
            self.seen_env: list[str | None] = []
            self.model_info = SimpleNamespace(
                architecture=arch,
                scale=1,
                half_supported=False,
                in_channels=3,
                out_channels=3,
            )

        def load(self, path, device, precision, **_kwargs):
            self.seen_env.append(os.environ.get("MIOPEN_DEBUG_CONV_GEMM"))
            return _FakeModel(), None

    def _run(arch: str):
        monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
        monkeypatch.setattr(inference.torch.version, "hip", "7.2.0", raising=False)
        monkeypatch.setattr(
            inference.torch.cuda,
            "get_device_properties",
            lambda _idx: SimpleNamespace(gcnArchName="gfx906:sramecc+:xnack-", major=9, minor=0),
        )
        monkeypatch.setattr(inference.torch.cuda, "current_device", lambda: 0)
        monkeypatch.setattr(inference, "_apply_gpu_memory_limit", lambda _d, _s: None)
        monkeypatch.setattr(
            inference, "_resolve_torch_device", lambda _d: SimpleNamespace(type="cuda", index=0)
        )
        adapter = _FakeAdapter(arch)
        engine = InferenceEngine(adapter)
        engine.load_model(f"{arch.lower()}.safetensors", "cuda:0", "fp32", adapter.model_info)
        return adapter.seen_env[-1], os.environ.get("MIOPEN_DEBUG_CONV_GEMM")

    assert _run("FlashVSR") == (None, None)
    assert _run("BiRefNet") == ("0", "0")
    assert _run("NAFNet") == ("0", "0")


def test_worker_startup_defers_gfx906_gemm_until_model_known(tmp_path):
    """Worker import on gfx906 must NOT pre-set MIOPEN_DEBUG_CONV_GEMM=0 before a model arrives."""
    kfd = _make_kfd(tmp_path, [(0, 0, None), (1, 12345, 90006)])
    code = (
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "from localsr.core import rocm_env\n"
        f"rocm_env._DEFAULT_KFD_ROOT = Path({str(kfd)!r})\n"
        "rocm_env._is_rocm_torch_installed = lambda: True\n"
        "rocm_env._DEFAULT_PLATFORM = 'linux'\n"
        "import localsr.worker.server\n"
        "print(json.dumps({\n"
        "  'find_mode': os.environ.get('MIOPEN_FIND_MODE'),\n"
        "  'gemm': os.environ.get('MIOPEN_DEBUG_CONV_GEMM'),\n"
        "  'torch_loaded': 'torch' in sys.modules,\n"
        "}))\n"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
    for key in (
        "MIOPEN_FIND_MODE",
        "MIOPEN_DEBUG_CONV_GEMM",
        "HIP_VISIBLE_DEVICES",
        "ROCR_VISIBLE_DEVICES",
        "CUDA_VISIBLE_DEVICES",
        "HSA_OVERRIDE_GFX_VERSION",
    ):
        env.pop(key, None)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=True,
    )
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result == {"find_mode": "FAST", "gemm": None, "torch_loaded": False}


def test_worker_reused_across_models_on_gfx906_switches_via_isolated_worker(monkeypatch):
    """Switching between allowlisted (FlashVSR/SeedVR2) and non-allowlisted (NAFNet)
    models in one WorkerServer on gfx906 must isolate the conflicting job in a child worker
    with the matching MIOPEN_DEBUG_CONV_GEMM value."""
    from localsr.worker import server as server_mod
    from localsr.worker.server import WorkerServer

    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    monkeypatch.setattr(server_mod, "_USER_SET_MIOPEN_GEMM", False, raising=False)

    delegated: list[tuple[str, str]] = []
    server = WorkerServer()
    monkeypatch.setattr(
        server,
        "_run_isolated_gfx906_request",
        lambda msg, desired: delegated.append((msg["type"], desired)),
        raising=False,
    )

    flash_msg = {
        "type": "video_job_request",
        "data": {"job_id": "v1", "device": "cuda:0", "model_kind": "flashvsr"},
    }
    seed_msg = {
        "type": "video_job_request",
        "data": {"job_id": "v2", "device": "cuda:0", "model_kind": "seedvr2"},
    }
    nafnet_msg = {
        "type": "job_request",
        "data": {
            "job_id": "j1",
            "device": "cuda:0",
            "model_path": "/models/NAFNet-SIDD-width64.pth",
        },
    }

    # First job (FlashVSR) locks this worker to GEMM enabled (unset) in-process.
    assert server._prepare_gfx906_gemm_for_request(flash_msg) is False
    assert os.environ.get("MIOPEN_DEBUG_CONV_GEMM") is None
    assert delegated == []

    # Second allowlisted job (SeedVR2) reuses this worker in-process.
    assert server._prepare_gfx906_gemm_for_request(seed_msg) is False
    assert os.environ.get("MIOPEN_DEBUG_CONV_GEMM") is None
    assert delegated == []

    # Third job (NAFNet) conflicts with locked MIOpen state -> must delegate with GEMM="0".
    assert server._prepare_gfx906_gemm_for_request(nafnet_msg) is True
    assert delegated == [("job_request", "disable")]

    # Reverse order: NAFNet first locks GEMM="0", then FlashVSR must delegate with GEMM unset.
    delegated_rev: list[tuple[str, str]] = []
    server_rev = WorkerServer()
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    monkeypatch.setattr(
        server_rev,
        "_run_isolated_gfx906_request",
        lambda msg, desired: delegated_rev.append((msg["type"], desired)),
    )
    assert server_rev._prepare_gfx906_gemm_for_request(nafnet_msg) is False
    assert os.environ.get("MIOPEN_DEBUG_CONV_GEMM") == "0"
    assert server_rev._prepare_gfx906_gemm_for_request(flash_msg) is True
    assert delegated_rev == [("video_job_request", "allow")]

    # Single photo job mixing BiRefNet + NAFNet must require GEMM="0" (safety wins).
    mixed_msg = {
        "type": "job_request",
        "data": {
            "job_id": "j2",
            "device": "cuda:0",
            "model_path": "",
            "stages": [
                {"step": "noise", "model_id": "nafnet_sidd_width64"},
                {"step": "remove_background", "model_id": "birefnet_general"},
            ],
        },
    }
    assert server_rev._desired_gfx906_gemm_mode(mixed_msg) == "disable"

    # Explicit user override disables worker switching completely.
    monkeypatch.setattr(server_mod, "_USER_SET_MIOPEN_GEMM", True)
    assert server._prepare_gfx906_gemm_for_request(nafnet_msg) is False
    monkeypatch.setattr(server_mod, "_USER_SET_MIOPEN_GEMM", False)

    # Non-gfx906 ROCm GPU (gfx1200) never locks or delegates.
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200")},
    )
    server_9060 = WorkerServer()
    assert server_9060._desired_gfx906_gemm_mode(nafnet_msg) is None
    assert server_9060._desired_gfx906_gemm_mode(flash_msg) is None


def test_isolated_gfx906_worker_passes_exact_env_and_streams_messages(monkeypatch, capsys):
    """End-to-end check that _run_isolated_gfx906_request spawns a child with the required
    MIOPEN_DEBUG_CONV_GEMM value, suppresses worker_ready, and forwards terminal messages."""
    from localsr.worker import server as server_mod
    from localsr.worker.server import WorkerServer

    child_code = (
        "import json, os, sys\n"
        "print(json.dumps({'type': 'worker_ready', 'data': {}}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg['type'] == 'shutdown_request':\n"
        "        break\n"
        "    print(json.dumps({'type': 'job_completed', 'data': {\n"
        "        'job_id': msg['data']['job_id'],\n"
        "        'gemm': os.environ.get('MIOPEN_DEBUG_CONV_GEMM'),\n"
        "        'isolated': os.environ.get('LOCALSR_ROCM_GEMM_ISOLATED'),\n"
        "    }}), flush=True)\n"
    )
    real_popen = server_mod.subprocess.Popen

    def _fake_popen(_cmd, **kwargs):
        return real_popen([sys.executable, "-c", child_code], **kwargs)

    monkeypatch.setattr(server_mod.subprocess, "Popen", _fake_popen)
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "0")
    server = WorkerServer()
    sent_logs: list[object] = []
    monkeypatch.setattr(server_mod, "send_message", sent_logs.append)

    server._run_isolated_gfx906_request(
        {"type": "video_job_request", "data": {"job_id": "v-allow"}},
        "allow",
    )
    out_allow = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(out_allow) == 1
    assert out_allow[0]["type"] == "job_completed"
    assert out_allow[0]["data"] == {"job_id": "v-allow", "gemm": None, "isolated": "1"}

    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    server._run_isolated_gfx906_request(
        {"type": "job_request", "data": {"job_id": "j-disable"}},
        "disable",
    )
    out_disable = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()
    ]
    assert len(out_disable) == 1
    assert out_disable[0]["type"] == "job_completed"
    assert out_disable[0]["data"] == {"job_id": "j-disable", "gemm": "0", "isolated": "1"}


class _QueueReader:
    """Line iterator backed by a queue; ``None`` signals EOF."""

    def __init__(self) -> None:
        self._q: queue.Queue[str | None] = queue.Queue()
        self.closed = False

    def push(self, line: str) -> None:
        self._q.put(line)

    def eof(self) -> None:
        self._q.put(None)

    def __iter__(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            yield item

    def close(self) -> None:
        self.closed = True


class _DuplexFakeChild:
    """In-process duplex Popen stand-in that stays alive until shutdown or termination."""

    def __init__(
        self,
        on_message,
        *,
        fail_stdin_error: BaseException | None = None,
        emit_ready: bool = True,
    ) -> None:
        self.pid = 424242
        self.returncode: int | None = None
        self.stdout = _QueueReader()
        self.stderr = _QueueReader()
        self._on_message = on_message
        self._fail_stdin_error = fail_stdin_error
        self._exited = threading.Event()
        self.received: list[dict[str, object]] = []
        self.wait_calls = 0
        self.terminated = False
        self.killed = False
        self.stdin_closed = False

        child = self

        class _Stdin:
            def write(self, data: str) -> int:
                if child.stdin_closed:
                    raise ValueError("I/O operation on closed file.")
                if child._fail_stdin_error is not None:
                    raise child._fail_stdin_error
                for raw in data.splitlines():
                    if not raw.strip():
                        continue
                    msg = json.loads(raw)
                    child.received.append(msg)
                    if msg.get("type") == "shutdown_request":
                        child.finish(0)
                    else:
                        child._on_message(child, msg)
                return len(data)

            def flush(self) -> None:
                if child.stdin_closed:
                    raise ValueError("I/O operation on closed file.")

            def close(self) -> None:
                child.stdin_closed = True

        self.stdin = _Stdin()
        if emit_ready:
            self.emit({"type": "worker_ready", "data": {}})

    def emit(self, payload: dict[str, object]) -> None:
        self.stdout.push(json.dumps(payload) + "\n")

    def emit_json(self, raw_json: str) -> None:
        self.stdout.push(raw_json + "\n")

    def emit_stderr(self, line: str) -> None:
        self.stderr.push(line + "\n")

    def finish(self, code: int = 0) -> None:
        if self.returncode is None:
            self.returncode = code
        self.stdout.eof()
        self.stderr.eof()
        self._exited.set()

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        if not self._exited.wait(timeout):
            raise subprocess.TimeoutExpired(cmd=["fake-child"], timeout=timeout or 0.0)
        assert self.returncode is not None
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.finish(-15)

    def kill(self) -> None:
        self.killed = True
        self.finish(-9)


def _run_isolated_with_timeout(server, msg: dict[str, object], desired: str, child, timeout=2.0):
    errors: list[BaseException] = []

    def _target() -> None:
        try:
            server._run_isolated_gfx906_request(msg, desired)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()
    worker.join(timeout=timeout)
    if worker.is_alive():
        child.terminate()
        worker.join(timeout=2.0)
        pytest.fail(
            "Isolated gfx906 worker deadlocked waiting for terminal message "
            f"(received on child stdin: {[m.get('type') for m in child.received]})"
        )
    if errors:
        raise errors[0]


def test_isolated_gfx906_patch_completes_without_deadlock_and_is_tracked(monkeypatch, capsys):
    """Patch completion emits patch_completed; the parent must recognize it, shut down and
    reap the duplex child, track it via child_processes, and clear active_job_id."""
    from localsr.core import child_processes
    from localsr.protocol.messages import PatchCompleted, PatchFailed, PatchStage, PatchStarted
    from localsr.worker import server as server_mod
    from localsr.worker.server import WorkerServer

    tracked_on_request: list[bool] = []

    def _on_msg(child: _DuplexFakeChild, msg: dict[str, object]) -> None:
        tracked_on_request.append(child in child_processes._running)
        if msg["type"] == "patch_request":
            pid = str(msg["data"]["patch_id"])  # type: ignore[index]
            child.emit_json(PatchStarted(patch_id=pid).to_json())
            child.emit_json(
                PatchStage(patch_id=pid, stage_index=0, stage_count=1, state="done").to_json()
            )
            child.emit_json(PatchCompleted(patch_id=pid, elapsed_seconds=0.12).to_json())
            # Stay alive until the parent sends shutdown_request.

    child = _DuplexFakeChild(_on_msg)
    monkeypatch.setattr(server_mod.subprocess, "Popen", lambda _cmd, **_kw: child)

    sent: list[object] = []
    monkeypatch.setattr(server_mod, "send_message", sent.append)
    server = WorkerServer()

    _run_isolated_with_timeout(
        server,
        {"type": "patch_request", "data": {"patch_id": "p-1"}},
        "disable",
        child,
    )

    out = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert [m["type"] for m in out] == ["patch_started", "patch_stage", "patch_completed"]
    assert out[-1]["data"]["patch_id"] == "p-1"
    assert [m.get("type") for m in child.received] == ["patch_request", "shutdown_request"]
    assert tracked_on_request == [True]
    assert child.wait_calls >= 1
    assert child.poll() == 0
    assert server.active_job_id is None
    assert not any(isinstance(m, PatchFailed) for m in sent)


@pytest.mark.parametrize(
    "req_type,data,expected_cls,id_attr",
    [
        ("patch_request", {"patch_id": "p-pipe"}, "PatchFailed", "patch_id"),
        ("job_request", {"job_id": "j-pipe"}, "JobFailed", "job_id"),
    ],
)
def test_isolated_gfx906_broken_pipe_emits_single_failure_and_reaps_child(
    monkeypatch, capsys, req_type, data, expected_cls, id_attr
):
    """A BrokenPipeError writing to child stdin must terminate/reap the child, clear activity,
    and emit exactly one terminal failure instead of escaping or hanging."""
    from localsr.protocol import messages as protocol_messages
    from localsr.worker import server as server_mod
    from localsr.worker.server import WorkerServer

    child = _DuplexFakeChild(
        lambda _c, _m: None,
        fail_stdin_error=BrokenPipeError("broken pipe"),
    )
    monkeypatch.setattr(server_mod.subprocess, "Popen", lambda _cmd, **_kw: child)

    sent: list[object] = []
    monkeypatch.setattr(server_mod, "send_message", sent.append)
    server = WorkerServer()

    _run_isolated_with_timeout(server, {"type": req_type, "data": data}, "disable", child)
    capsys.readouterr()

    failure_cls = getattr(protocol_messages, expected_cls)
    failures = [m for m in sent if isinstance(m, failure_cls)]
    assert len(failures) == 1
    assert getattr(failures[0], id_attr) == data[id_attr]
    assert child.terminated or child.killed
    assert child.wait_calls >= 1
    assert child.poll() is not None
    assert server.active_job_id is None


def test_isolated_gfx906_failed_launch_clears_activity_and_emits_failure(monkeypatch):
    """If spawning the isolated worker fails, active job/batch state must be cleared and one
    failure emitted for every outstanding ID."""
    from localsr.protocol.messages import JobFailed, PatchFailed
    from localsr.worker import server as server_mod
    from localsr.worker.server import WorkerServer

    def _boom(_cmd, **_kw):
        raise OSError("spawn failed")

    monkeypatch.setattr(server_mod.subprocess, "Popen", _boom)
    sent: list[object] = []
    monkeypatch.setattr(server_mod, "send_message", sent.append)
    server = WorkerServer()

    server._run_isolated_gfx906_request(
        {"type": "patch_request", "data": {"patch_id": "p-launch"}}, "disable"
    )
    assert server.active_job_id is None
    patch_failures = [m for m in sent if isinstance(m, PatchFailed)]
    assert [m.patch_id for m in patch_failures] == ["p-launch"]

    sent.clear()
    server._run_isolated_gfx906_request(
        {"type": "job_request", "data": {"job_id": "j-launch"}}, "disable"
    )
    assert server.active_job_id is None
    job_failures = [m for m in sent if isinstance(m, JobFailed)]
    assert [m.job_id for m in job_failures] == ["j-launch"]

    sent.clear()
    server._early_batch_announced.add("b1")
    server._run_isolated_gfx906_request(
        {"type": "image_batch_request", "data": {"jobs": [{"job_id": "b1"}, {"job_id": "b2"}]}},
        "disable",
    )
    assert server.active_job_id is None
    assert server.active_batch_job_ids == set()
    assert server._early_batch_announced == set()
    batch_failures = [m for m in sent if isinstance(m, JobFailed)]
    assert [m.job_id for m in batch_failures] == ["b1", "b2"]


def test_isolated_gfx906_batch_tracks_outstanding_ids_without_duplicates_or_misses(
    monkeypatch, capsys
):
    """An isolated batch that completes one item (even with a duplicate terminal) and then
    crashes must fail only the remaining IDs and never duplicate terminals."""
    from localsr.protocol.messages import JobCompleted, JobFailed
    from localsr.worker import server as server_mod
    from localsr.worker.server import WorkerServer

    def _on_msg(child: _DuplexFakeChild, msg: dict[str, object]) -> None:
        if msg["type"] == "image_batch_request":
            done = JobCompleted(job_id="b1", elapsed_seconds=0.1, output_path="/tmp/b1.png")
            child.emit_json(done.to_json())
            # Duplicate terminal for b1 must neither be forwarded twice nor satisfy b2/b3.
            child.emit_json(done.to_json())
            child.emit_stderr("rocm fault")
            child.finish(1)

    child = _DuplexFakeChild(_on_msg)
    monkeypatch.setattr(server_mod.subprocess, "Popen", lambda _cmd, **_kw: child)
    sent: list[object] = []
    monkeypatch.setattr(server_mod, "send_message", sent.append)
    server = WorkerServer()
    server._early_batch_announced.add("b1")

    _run_isolated_with_timeout(
        server,
        {
            "type": "image_batch_request",
            "data": {"jobs": [{"job_id": "b1"}, {"job_id": "b2"}, {"job_id": "b3"}]},
        },
        "disable",
        child,
    )

    out = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert [(m["type"], m["data"]["job_id"]) for m in out] == [("job_completed", "b1")]
    failures = [m for m in sent if isinstance(m, JobFailed)]
    assert [m.job_id for m in failures] == ["b2", "b3"]
    assert all("rocm fault" in m.error_message for m in failures)
    assert child.wait_calls >= 1
    assert child.poll() == 1
    assert server.active_job_id is None
    assert server.active_batch_job_ids == set()
    assert server._early_batch_announced == set()


def test_isolated_gfx906_cancellation_and_normal_job_completion(monkeypatch, capsys):
    """Exercise normal job completion and live cancellation for both jobs and patches."""
    from localsr.protocol.messages import (
        JobCancelled,
        JobCompleted,
        JobFailed,
        PatchCancelled,
        PatchFailed,
    )
    from localsr.worker import server as server_mod
    from localsr.worker.server import WorkerServer

    sent: list[object] = []
    monkeypatch.setattr(server_mod, "send_message", sent.append)
    server = WorkerServer()

    # 1. Normal job completion with a duplex child staying alive until shutdown_request.
    def _on_job_ok(child: _DuplexFakeChild, msg: dict[str, object]) -> None:
        if msg["type"] == "job_request":
            child.emit_json(
                JobCompleted(
                    job_id="j-ok", elapsed_seconds=0.2, output_path="/tmp/ok.png"
                ).to_json()
            )

    ok_child = _DuplexFakeChild(_on_job_ok)
    monkeypatch.setattr(server_mod.subprocess, "Popen", lambda _cmd, **_kw: ok_child)
    _run_isolated_with_timeout(
        server, {"type": "job_request", "data": {"job_id": "j-ok"}}, "disable", ok_child
    )
    out_ok = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert [(m["type"], m["data"]["job_id"]) for m in out_ok] == [("job_completed", "j-ok")]
    assert [m.get("type") for m in ok_child.received] == ["job_request", "shutdown_request"]
    assert ok_child.wait_calls >= 1 and ok_child.poll() == 0
    assert server.active_job_id is None
    assert not any(isinstance(m, JobFailed) for m in sent)

    # 2. Job cancellation forwards cancel_request (including keep_partial) and shuts down cleanly.
    sent.clear()

    def _on_job_cancel(child: _DuplexFakeChild, msg: dict[str, object]) -> None:
        if msg["type"] == "job_request":
            server._request_cancel("j-cancel", keep_partial=True)
        elif msg["type"] == "cancel_request":
            child.emit_json(JobCancelled(job_id="j-cancel").to_json())

    cancel_job_child = _DuplexFakeChild(_on_job_cancel)
    monkeypatch.setattr(server_mod.subprocess, "Popen", lambda _cmd, **_kw: cancel_job_child)
    _run_isolated_with_timeout(
        server,
        {"type": "job_request", "data": {"job_id": "j-cancel"}},
        "disable",
        cancel_job_child,
    )
    out_cancel = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert [(m["type"], m["data"]["job_id"]) for m in out_cancel] == [("job_cancelled", "j-cancel")]
    assert [m.get("type") for m in cancel_job_child.received] == [
        "job_request",
        "cancel_request",
        "shutdown_request",
    ]
    assert cancel_job_child.received[1]["data"] == {"job_id": "j-cancel", "keep_partial": True}
    assert cancel_job_child.wait_calls >= 1 and cancel_job_child.poll() == 0
    assert server.active_job_id is None
    assert not server.cancel_event.is_set()
    assert not any(isinstance(m, JobFailed) for m in sent)

    # 3. Patch cancellation forwards cancel_request and shuts down cleanly.
    sent.clear()

    def _on_patch_cancel(child: _DuplexFakeChild, msg: dict[str, object]) -> None:
        if msg["type"] == "patch_request":
            server._request_cancel("p-cancel")
        elif msg["type"] == "cancel_request":
            child.emit_json(PatchCancelled(patch_id="p-cancel").to_json())

    cancel_patch_child = _DuplexFakeChild(_on_patch_cancel)
    monkeypatch.setattr(server_mod.subprocess, "Popen", lambda _cmd, **_kw: cancel_patch_child)
    _run_isolated_with_timeout(
        server,
        {"type": "patch_request", "data": {"patch_id": "p-cancel"}},
        "disable",
        cancel_patch_child,
    )
    out_pcancel = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()
    ]
    assert [(m["type"], m["data"]["patch_id"]) for m in out_pcancel] == [
        ("patch_cancelled", "p-cancel")
    ]
    assert [m.get("type") for m in cancel_patch_child.received] == [
        "patch_request",
        "cancel_request",
        "shutdown_request",
    ]
    assert cancel_patch_child.wait_calls >= 1 and cancel_patch_child.poll() == 0
    assert server.active_job_id is None
    assert not server.cancel_event.is_set()
    assert not any(isinstance(m, PatchFailed) for m in sent)


# ----- Item 2: precision guard on gfx906 -----------------------------------------------------


def test_gfx906_never_auto_picks_emulated_bf16_in_helper_or_engines(monkeypatch):
    from localsr.core import kandinsky_sr, vosr_sr
    from localsr.core.cuda_precision import choose_cuda_bf16_dtype
    from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
    from localsr.image_models.kandinsky_i2i import engine as ki2i_engine
    from localsr.video_models.flashvsr import engine as flashvsr_engine
    from localsr.video_models.kandinsky_vsr import engine as kvsr_engine
    from localsr.video_models.seedvr2.vendor.optimization.compatibility import seedvr2_compute_dtype

    gib = 1024**3
    ksr_q8 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]

    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )

    # Helper must NOT return emulated bf16 on gfx906 even when allow_emulated_bf16=True.
    assert (
        choose_cuda_bf16_dtype("cuda:0", fp16_safe=False, allow_emulated_bf16=True) == torch.float32
    )
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=True) == torch.float16

    # Kandinsky SR & I2I must pick fp32 on gfx906 (neither emulated bf16 nor unsafe fp16).
    adm = kandinsky_sr.admit(ksr_q8, "cuda:0", "auto", cuda_free=10 * gib, ram_free=16 * gib)
    assert (adm.compute_dtype, adm.vae_dtype) == (torch.float32, torch.float32)
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0")) == torch.float32

    # FP16-safe video/photo diffusion engines pick fp16 (never bf16) on gfx906.
    assert flashvsr_engine.resolve_torch_dtype("cuda:0", "bf16") == torch.float16
    assert kvsr_engine.compute_dtype(torch.device("cuda:0"), "bf16") == torch.float16
    # Record the original env value even when the worker switch starts unset.
    with monkeypatch.context() as vosr_env:
        vosr_env.setenv("TORCHDYNAMO_DISABLE", "0")
        vosr_env.delenv("TORCHDYNAMO_DISABLE")
        dtype_vosr, _ = vosr_sr.configure_device(torch.device("cuda:0"))
        assert os.environ["TORCHDYNAMO_DISABLE"] == "1"
    assert dtype_vosr == torch.float16

    # SeedVR2 DiT overflows in fp16 on ROCm (14.3/10.7/10.9/11.0/10.7 dB vs bf16 on Radeon VII
    # gfx906, 16 Dec 2026; 9.9-11.3 dB on RX 9060 XT gfx1200). Keep SeedVR2 on bf16 on gfx906
    # (20.7 s/frame with GEMM unset vs 176.7 with GEMM=0, within the 30.3-34.5 dB VII noise floor).
    assert seedvr2_compute_dtype(torch.device("cuda:0")) == torch.bfloat16


@pytest.mark.parametrize(
    "arch,major,minor",
    [
        ("gfx906:sramecc+:xnack-", 9, 0),
        ("gfx1200", 12, 0),
    ],
)
def test_seedvr2_keeps_bf16_and_never_auto_picks_fp16_on_rocm(
    monkeypatch, tmp_path, arch, major, minor
):
    """No automatic path may pick fp16 compute for SeedVR2 DiT on ROCm (gfx906 or gfx1200)."""
    from localsr.core.rocm_env import GFX906_GEMM_SAFE_MODELS, MIOPEN_GEMM_ENV
    from localsr.video_models.seedvr2 import engine as seedvr2_engine
    from localsr.video_models.seedvr2.vendor.core import generation_utils
    from localsr.video_models.seedvr2.vendor.optimization.compatibility import seedvr2_compute_dtype

    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=major, minor=minor, gcnArchName=arch)},
    )
    monkeypatch.delenv(MIOPEN_GEMM_ENV, raising=False)
    monkeypatch.setenv("LOCALSR_CUDA_NON_NATIVE_BF16", "fp32")

    # The selected-device dtype helper stays on BF16 despite the global fallback.
    assert seedvr2_compute_dtype(torch.device("cuda:0")) == torch.bfloat16

    # Full engine context setup keeps BF16 compute and GEMM unset.
    monkeypatch.setattr(seedvr2_engine, "read_memory", lambda _device: {})
    monkeypatch.setattr(
        seedvr2_engine,
        "setup_generation_context",
        generation_utils.setup_generation_context,
    )
    seen: dict[str, object] = {}

    def _fake_prepare_runner(**kw):
        seen["runner_compute_dtype"] = kw["ctx"]["compute_dtype"]
        return SimpleNamespace(), {}

    def _fake_load_text_embeddings(_pkg_dir, _dev, dtype, _debug):
        seen["text_embed_dtype"] = dtype
        return {}

    monkeypatch.setattr(seedvr2_engine, "prepare_runner", _fake_prepare_runner)
    monkeypatch.setattr(seedvr2_engine, "load_text_embeddings", _fake_load_text_embeddings)

    (tmp_path / seedvr2_engine.VAE_FILENAME).write_bytes(b"")
    (tmp_path / "seedvr2_ema_3b-Q4_K_M.gguf").write_bytes(b"")

    eng = seedvr2_engine.SeedVR2Engine(
        str(tmp_path),
        device="cuda:0",
        precision="fp16",
        low_memory=True,
    )
    assert eng.ctx["compute_dtype"] == torch.bfloat16
    assert seen["runner_compute_dtype"] == torch.bfloat16
    assert seen["text_embed_dtype"] == torch.bfloat16
    assert "seedvr2" in GFX906_GEMM_SAFE_MODELS
    assert os.environ.get(MIOPEN_GEMM_ENV) is None


def test_triton_warmup_never_picks_bf16_on_gfx906(monkeypatch):
    from localsr.core import triton_kernels, triton_runtime
    from localsr.core.triton_runtime import TritonCapability, warmup_triton_kernels

    seen_dtypes: list[tuple[str | None, torch.dtype]] = []

    def _run_for(cap: TritonCapability):
        captured: list[torch.dtype] = []
        monkeypatch.setattr(triton_runtime, "probe_triton_for_device", lambda _d: cap)
        monkeypatch.setattr(triton_kernels, "triton_rms_silu", lambda x, *_a, **_kw: x)
        monkeypatch.setattr(
            triton_kernels,
            "triton_group_silu",
            lambda x, *_a, **_kw: (captured.append(x.dtype), x)[1],
        )
        monkeypatch.setattr(
            triton_kernels,
            "triton_rmsnorm_lastdim",
            lambda x, *_a, **_kw: (captured.append(x.dtype), x)[1],
        )
        assert warmup_triton_kernels(torch.device("cpu")) is True
        seen_dtypes.extend((cap.arch, dt) for dt in captured)
        return captured

    assert _run_for(TritonCapability(True, "ok", "rocm", arch="gfx906")) == [
        torch.float16,
        torch.float16,
    ]
    assert _run_for(TritonCapability(True, "ok", "rocm", arch="gfx1200")) == [
        torch.bfloat16,
        torch.bfloat16,
    ]
    assert _run_for(TritonCapability(True, "ok", "cuda", arch="sm_70")) == [
        torch.float16,
        torch.float16,
    ]
    assert _run_for(TritonCapability(True, "ok", "cuda", arch="sm_89")) == [
        torch.bfloat16,
        torch.bfloat16,
    ]


@pytest.mark.parametrize("arch", ["NAFNet", "NAFNet-SIDD", "NAFNet-GoPro", "LocalSR Faces"])
def test_gfx906_never_auto_picks_fp16_for_nafnet_or_faces(arch):
    from localsr.core.inference import resolve_precision

    permissive_gate = {
        "rocm-gfx906": {
            arch: {
                "passed": True,
                "nan_inf": False,
                "min_psnr": 60.0,
                "max_abs_error": 1,
                "speedup": 1.5,
            }
        }
    }
    dtype, auto_fp16 = resolve_precision(
        "auto",
        "cuda",
        arch,
        half_supported=True,
        gate=permissive_gate,
        backend="rocm-gfx906",
    )
    assert dtype == torch.float32
    assert auto_fp16 is False


# ----- Item 3: skip torch.compile / Inductor up front on gfx906 ------------------------------


def test_gfx906_skips_torch_compile_up_front(monkeypatch):
    from localsr.core.cuda_tuning import safe_compile_fixed_tile, select_cuda_compile_mode
    from localsr.core.triton_runtime import (
        gfx906_blocks_torch_compile,
        torch_compile_supported_for_device,
    )
    from localsr.video_models.flashvsr.torch_flashvsr import rocm_attention
    from localsr.video_models.seedvr2.vendor.core import model_configuration

    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    monkeypatch.setenv("LOCALSR_CUDA_FIXED_TILE_COMPILE", "reduce-overhead")
    monkeypatch.setattr(
        torch,
        "compile",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("torch.compile called on gfx906")),
    )

    assert gfx906_blocks_torch_compile("cuda:0", torch_module=torch)
    supported, reason, _ = torch_compile_supported_for_device(
        "cuda:0", torch_module=torch, env={}, triton_version="3.4.0", compiler="/usr/bin/cc"
    )
    assert (supported, reason) == (False, "unsupported_rocm_arch")
    assert select_cuda_compile_mode("NAFNet", "cuda:0", fixed_shape=True, expected_calls=16) is None
    mod = nn.Conv2d(3, 3, 1)
    out_mod, compiled = safe_compile_fixed_tile(
        mod, device="cuda:0", fixed_shape=True, expected_calls=16
    )
    assert out_mod is mod and compiled is False

    rocm_attention.reset_auto_backend_cache()
    assert (
        rocm_attention.resolve_auto_attention_backend(torch.device("cuda:0"), torch.float16)
        == "gather_bucket"
    )

    # SeedVR2 compile helper must also skip torch.compile up front on gfx906.
    messages = []
    debug = SimpleNamespace(log=lambda message, **_kwargs: messages.append(message))
    device = torch.device("cuda:0")
    returned = model_configuration._apply_torch_compile(
        mod, {"backend": "inductor"}, "DiT", debug, device=device
    )
    assert returned is mod
    returned = model_configuration._apply_vae_submodule_compile(
        mod, {"backend": "inductor"}, debug, device=device
    )
    assert returned is mod
    assert messages == [
        "Skipping torch.compile for DiT on ROCm gfx906",
        "Skipping torch.compile for VAE submodules on ROCm gfx906",
    ]


# ----- Item 4: benchmark script bugs ---------------------------------------------------------


def test_bench_restore_perf_returns_arch_name_string_not_spandrel_object(monkeypatch, tmp_path):
    """Item 4a: _build_torch_model must return architecture name str, not Spandrel's object."""
    bench = _load_script_module("bench_restore_perf", "scripts/bench_restore_perf.py")
    from localsr.core import restore_kernels

    ckpt = tmp_path / "NAFNet-SIDD-width64.pth"
    ckpt.write_bytes(b"fake")

    fake_model = nn.Sequential(nn.Conv2d(3, 3, 1))
    fake_descriptor = SimpleNamespace(
        model=fake_model,
        architecture=SimpleNamespace(name="NAFNet"),
    )

    class _FakeAdapter:
        def load(self, _path, _device, _dtype):
            return fake_descriptor, fake_descriptor

    monkeypatch.setattr(bench, "_find_checkpoint", lambda _k, _w: ckpt)
    monkeypatch.setattr(bench, "ModelAdapter", _FakeAdapter)

    model, arch = bench._build_torch_model("nafnet_sidd", str(tmp_path))
    assert isinstance(arch, str)
    assert arch == "NAFNet"
    # Must not raise AttributeError: 'SimpleNamespace' object has no attribute 'strip'
    restore_kernels.accelerate_restoration_model(model, arch)


def test_ddcolor_colorize_matches_fp16_model_dtype():
    """Item 4b: DDColor colorize_rgb_array must feed the model's parameter dtype (not hardcoded fp32)."""
    from localsr.image_models.ddcolor import colorize_rgb_array

    seen_dtypes: list[torch.dtype] = []

    class _HalfCheckModel(nn.Module):
        def __init__(self):
            super().__init__()
            self.weight = nn.Parameter(torch.ones(1, dtype=torch.float16))

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            seen_dtypes.append(x.dtype)
            if x.dtype != self.weight.dtype:
                raise RuntimeError(
                    f"Input type ({x.dtype}) and weight type ({self.weight.dtype}) should be the same"
                )
            return torch.zeros(
                (x.shape[0], 2, x.shape[2], x.shape[3]), dtype=x.dtype, device=x.device
            )

    model = _HalfCheckModel()
    rgb = np.full((64, 64, 3), 0.5, dtype=np.float32)
    result = colorize_rgb_array(model, rgb, input_size=(32, 32), device=torch.device("cpu"))
    assert seen_dtypes == [torch.float16]
    assert result.rgb.shape == (64, 64, 3)
    assert np.isfinite(result.rgb).all()


@pytest.mark.parametrize("variant", ["fast_cnn", "min_halo", "app"])
def test_bench_cnn_perf_allows_fast_cnn_min_halo_app_in_cuda_photo_mode(monkeypatch, variant):
    """Item 4c: bench_cnn_perf must allow fast_cnn, min_halo and app on cuda in photo mode."""
    bench = _load_script_module("bench_cnn_perf", "scripts/bench_cnn_perf.py")

    ran_variants: list[str] = []
    monkeypatch.setattr(bench, "checkpoint", lambda _a, root, _e: root / "fake.safetensors")
    monkeypatch.setattr(bench, "work", lambda _a, var, *_rest: ran_variants.append(var))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bench_cnn_perf.py",
            "--device",
            "cuda:0",
            "--mode",
            "photo",
            "--model",
            "pulse-s",
            "--size",
            "1mp",
            "--variant",
            variant,
        ],
    )
    assert bench.main() == 0
    assert ran_variants == ["baseline", variant]


@pytest.mark.parametrize("variant", ["no_prefetch", "rgb_view"])
def test_bench_cnn_perf_still_rejects_video_only_variants_in_photo_mode(monkeypatch, variant):
    bench = _load_script_module("bench_cnn_perf", "scripts/bench_cnn_perf.py")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bench_cnn_perf.py",
            "--device",
            "cuda:0",
            "--mode",
            "photo",
            "--model",
            "pulse-s",
            "--variant",
            variant,
        ],
    )
    with pytest.raises(SystemExit) as exc:
        bench.main()
    assert exc.value.code == 2
