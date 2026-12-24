"""Suite-wide test isolation checks."""

import gc
import json
import threading
import time
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def no_leaked_threads():
    before = set(threading.enumerate())
    yield
    # A generator abandoned by a failed call (kept alive by its traceback) stops its
    # helper thread only once it is finalized.
    gc.collect()
    deadline = time.monotonic() + 1
    while True:
        leaked = [
            thread
            for thread in threading.enumerate()
            if thread not in before
            and thread.is_alive()
            and (
                not thread.daemon
                or thread.name.startswith("localsr-")
                or thread.name in {"result-preview", "compare-regions"}
            )
        ]
        if not leaked or time.monotonic() >= deadline:
            break
        for thread in leaked:
            thread.join(timeout=max(0, deadline - time.monotonic()))
    assert not leaked, f"Test leaked threads: {leaked}"


@pytest.fixture(autouse=True)
def roomy_disk(monkeypatch):
    """Jobs in the suite write tiny files, also in worker subprocesses; the free space of
    the machine that runs them must not decide them."""
    monkeypatch.setenv("LOCALSR_DISK_RESERVE_BYTES", "0")


@pytest.fixture(autouse=True)
def no_cgroup_memory_cap(monkeypatch, tmp_path):
    """Tests set the computer's memory through psutil; a memory cap on the container or unit
    that runs the suite must not shrink it. Tests of the cap point these paths at their own."""
    try:
        from localsr.core import system_memory
    except ImportError:
        return

    monkeypatch.setattr(system_memory, "CGROUP_ROOT", tmp_path / "no-cgroup")
    monkeypatch.setattr(system_memory, "PROC_SELF_CGROUP", tmp_path / "no-proc-self-cgroup")


@pytest.fixture(autouse=True)
def private_speed_table(monkeypatch, tmp_path):
    """Jobs learn model speeds into a file; a test must never touch the real cache."""
    monkeypatch.setenv("LOCALSR_SPEED_TABLE", str(tmp_path / "speeds.json"))
    # The media runtime's checks are kept between engine starts in the same way.
    monkeypatch.setenv("LOCALSR_PROBE_CACHE", str(tmp_path / "media-runtime.json"))
    # So are the Core ML programs, the GPU check records and the scratch folder of a job.
    monkeypatch.setenv("LOCALSR_COREML_CACHE", str(tmp_path / "coreml-cache"))
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path / "gpu-checks"))
    monkeypatch.setenv("LOCALSR_WORK_DIR", str(tmp_path / "work"))
    # And the benchmark's generated workload files.
    monkeypatch.setenv("LOCALSR_BENCHMARK_CACHE", str(tmp_path / "benchmark-cache"))


@pytest.fixture(autouse=True)
def mac_save_speed(monkeypatch):
    """Save estimates as on the Mac that measured the table, with nothing measured yet."""
    try:
        from localsr.worker import job_progress
    except ImportError:
        # The light CI jobs install only pytest; their tests never run a job.
        return

    monkeypatch.setattr(job_progress, "_machine_factor", 1.0)
    monkeypatch.setattr(job_progress, "_measured_rates", {})


@pytest.fixture(params=["development", "release"])
def proxy_codec_inventory(request, monkeypatch):
    """Exercise real encodes with the distributed runtime's codec inventory too.

    "development" takes the H.264/MP4 route a Mac or Windows build takes with these codecs; Linux
    builds always write VP9 WebM (PA-13), which "release" and its own test cover."""
    from localsr.core import sequence_proxy

    if request.param == "development":
        monkeypatch.setattr(sequence_proxy, "_webkitgtk_playback", lambda: False)
    if request.param == "release":
        import av

        policy_path = Path(__file__).resolve().parents[1] / "packaging/ffmpeg/codec-policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        names = set(policy["decoders"] + policy["encoders"])
        names.update(policy["runtime_codec_names"].values())
        monkeypatch.setattr(av, "codecs_available", names)
    return request.param
