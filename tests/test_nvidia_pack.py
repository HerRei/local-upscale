"""The optional NVIDIA runtime must require consent and fail closed offline."""

import hashlib
import io
import zipfile

import pytest
import torch

from localsr.core import nvidia_pack


@pytest.fixture
def fake_index(monkeypatch):
    contents = io.BytesIO()
    with zipfile.ZipFile(contents, "w") as wheel:
        wheel.writestr("tensorrt_bindings/__init__.py", "# test binding")
        wheel.writestr("tensorrt_libs/libnvinfer.so.10", b"test library")
    payload = contents.getvalue()
    pin = nvidia_pack.Wheel(
        "tensorrt-cu13-libs", "test.whl", hashlib.sha256(payload).hexdigest(), len(payload)
    )
    monkeypatch.setattr(nvidia_pack, "platform_wheels", lambda: (pin,))
    requests = []

    def download(url, **kwargs):
        requests.append(url)
        return io.BytesIO(payload)

    monkeypatch.setattr(nvidia_pack, "urlopen", download)
    return requests


def test_consent_required_before_any_download(tmp_path, fake_index):
    with pytest.raises(ValueError, match="licence"):
        nvidia_pack.install(tmp_path, "")
    assert not fake_index
    assert not nvidia_pack.installed(tmp_path)


def test_install_detect_remove_offline(tmp_path, fake_index):
    assert not nvidia_pack.installed(tmp_path)
    nvidia_pack.install(tmp_path, nvidia_pack.CONSENT)
    assert len(fake_index) == 1
    assert fake_index[0].startswith("https://pypi.nvidia.com/")
    assert nvidia_pack.installed(tmp_path)
    assert nvidia_pack.installed(tmp_path)  # no network
    assert len(fake_index) == 1
    library = tmp_path / "runtime" / "tensorrt_libs" / "libnvinfer.so.10"
    # A same-size write after installation must also invalidate the receipt.
    import os

    original = library.stat()
    library.write_bytes(b"bad! library")
    os.utime(library, ns=(original.st_atime_ns, original.st_mtime_ns + 1_000_000_000))
    assert not nvidia_pack.installed(tmp_path)
    library.unlink()
    assert not nvidia_pack.installed(tmp_path)
    nvidia_pack.remove(tmp_path)
    assert not (tmp_path / "runtime").exists()


def test_bad_hash_never_activates(tmp_path, fake_index, monkeypatch):
    size = nvidia_pack.platform_wheels()[0].size
    monkeypatch.setattr(nvidia_pack, "urlopen", lambda *a, **kw: io.BytesIO(b"x" * size))
    with pytest.raises(ValueError, match="hash|size"):
        nvidia_pack.install(tmp_path, nvidia_pack.CONSENT)
    assert not nvidia_pack.installed(tmp_path)
    assert not (tmp_path / "runtime").exists()


def test_cpu_never_activates_pack(tmp_path, monkeypatch):
    from localsr.core import pulse_tensorrt

    monkeypatch.setenv("LOCALSR_NVIDIA_PACK_DIR", str(tmp_path))
    monkeypatch.setattr(nvidia_pack, "installed", lambda _: pytest.fail("CPU probed pack"))
    assert not pulse_tensorrt.eligible("PULSE", torch.device("cpu"), "auto")


def test_broken_runtime_falls_back_to_descriptor(tmp_path, monkeypatch):
    from localsr.core import pulse_tensorrt

    class Descriptor:
        def __call__(self, image):
            return image + 1

    def broken(*args):
        raise RuntimeError("missing native runtime")

    wrapper = pulse_tensorrt.PulseTensorRT(Descriptor(), tmp_path)
    monkeypatch.setattr(wrapper, "_open", broken)
    image = torch.zeros(1, 3, 4, 4)
    torch.testing.assert_close(wrapper(image), image + 1)
    torch.testing.assert_close(wrapper(image), image + 1)
    assert not wrapper.last_tile_used_tensorrt


def test_cache_keys_include_gpu_driver_version_graph_and_shape():
    from localsr.core.pulse_tensorrt import cache_key

    key = cache_key("gpu1", "driver1", "version1", "graph1", (1, 3, 16, 16))
    assert key != cache_key("gpu2", "driver1", "version1", "graph1", (1, 3, 16, 16))
    assert key != cache_key("gpu1", "driver2", "version1", "graph1", (1, 3, 16, 16))
    assert key != cache_key("gpu1", "driver1", "version2", "graph1", (1, 3, 16, 16))
    assert key != cache_key("gpu1", "driver1", "version1", "graph2", (1, 3, 16, 16))
    assert key != cache_key("gpu1", "driver1", "version1", "graph1", (1, 3, 32, 32))


def test_receipt_and_interrupted_install_are_not_active(tmp_path, fake_index):
    import json

    nvidia_pack.install(tmp_path, nvidia_pack.CONSENT)
    marker = tmp_path / "runtime" / "consent.json"
    receipt = json.loads(marker.read_text())
    receipt["consent"] = "old-licence"
    marker.write_text(json.dumps(receipt))
    assert not nvidia_pack.installed(tmp_path)
    stage = tmp_path / "install-interrupted"
    stage.mkdir()
    (stage / "partial.whl").write_bytes(b"partial")
    nvidia_pack.remove(tmp_path)
    assert not stage.exists()
    assert not nvidia_pack.installed(tmp_path)


def test_consent_receipt_records_timestamp_and_agreements_and_keeps_old_receipts_valid(
    tmp_path, fake_index
):
    import json
    from datetime import UTC, datetime

    before = datetime.now(UTC).replace(microsecond=0)
    nvidia_pack.install(tmp_path, nvidia_pack.CONSENT)
    after = datetime.now(UTC)

    marker = tmp_path / "runtime" / "consent.json"
    receipt = json.loads(marker.read_text(encoding="utf-8"))

    assert "accepted_at" in receipt
    accepted_at = datetime.fromisoformat(receipt["accepted_at"])
    assert accepted_at.tzinfo == UTC
    assert before <= accepted_at <= after

    agreements = receipt["agreements"]
    assert len(agreements) == 2
    by_url = {entry["url"]: entry for entry in agreements}
    assert set(by_url) == {nvidia_pack.LICENCE_URL, nvidia_pack.WHEEL_LICENCE_URL}

    sdk = by_url[nvidia_pack.LICENCE_URL]
    assert "NVIDIA TensorRT SDK License Agreement" in sdk["name"]
    assert "24 May 2021" in sdk["version"]
    assert "25 Feb 2021" in sdk["version"]

    wheel = by_url[nvidia_pack.WHEEL_LICENCE_URL]
    assert "NVIDIA Software License Agreement" in wheel["name"]
    assert "d0faf303ba766f20cd9fd8c413a112fc2e5a397b" in wheel["version"]

    # Old receipts without accepted_at or agreements stay valid.
    legacy = {
        key: value for key, value in receipt.items() if key not in ("accepted_at", "agreements")
    }
    marker.write_text(json.dumps(legacy), encoding="utf-8")
    assert nvidia_pack.installed(tmp_path)

    # Corrupted new receipt fields are rejected.
    bad_time = {**receipt, "accepted_at": "not-a-timestamp"}
    marker.write_text(json.dumps(bad_time), encoding="utf-8")
    assert not nvidia_pack.installed(tmp_path)

    bad_agreements = {**receipt, "agreements": []}
    marker.write_text(json.dumps(bad_agreements), encoding="utf-8")
    assert not nvidia_pack.installed(tmp_path)


def test_engine_cache_reused_and_corrupt_cache_rebuilt(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from localsr.core import pulse_tensorrt

    engine = SimpleNamespace(
        create_execution_context=lambda: object(), get_tensor_dtype=lambda _: "float32"
    )

    class Logger:
        WARNING = 1

        def __init__(self, level):
            assert level == self.WARNING

    trt = SimpleNamespace(
        Logger=Logger,
        float32="float32",
        Runtime=lambda _: SimpleNamespace(
            deserialize_cuda_engine=lambda data: engine if data == b"engine" else None
        ),
    )
    builds = []

    def build(root, graph, device):
        builds.append((root, graph, device))
        return b"engine"

    monkeypatch.setattr(pulse_tensorrt, "_load_runtime", lambda _: trt)
    monkeypatch.setattr(pulse_tensorrt, "_build_in_child", build)
    path = tmp_path / "engines" / "cache.engine"
    device = torch.device("cuda:0")
    pulse_tensorrt._Session(tmp_path, b"graph", path, device)
    assert path.read_bytes() == b"engine"
    pulse_tensorrt._Session(tmp_path, b"graph", path, device)
    assert len(builds) == 1
    path.write_bytes(b"corrupt")
    pulse_tensorrt._Session(tmp_path, b"graph", path, device)
    assert len(builds) == 2
    assert path.read_bytes() == b"engine"


def test_quality_mismatch_rejects_acceleration(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from localsr.core import pulse_tensorrt

    wrapper = pulse_tensorrt.PulseTensorRT(lambda image: image + 1, tmp_path)
    monkeypatch.setattr(wrapper, "_open", lambda _: SimpleNamespace(run=lambda image: image))
    monkeypatch.setattr(wrapper._notes, "watch", lambda _: nullcontext())
    monkeypatch.setattr(torch.cuda, "device", lambda _: nullcontext())
    image = torch.zeros(1, 3, 4, 4)
    torch.testing.assert_close(wrapper(image), image + 1)
    assert not wrapper.last_tile_used_tensorrt
    assert not wrapper._sessions


def test_cuda_eligibility_requires_installed_pack_and_supported_precision(
    tmp_path, fake_index, monkeypatch
):
    from localsr.core import pulse_tensorrt

    monkeypatch.setenv("LOCALSR_NVIDIA_PACK_DIR", str(tmp_path))
    monkeypatch.delenv("LOCALSR_DISABLE_CUDA_TUNING", raising=False)
    monkeypatch.setattr(torch.version, "cuda", "13.2")
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _: (7, 5))
    device = torch.device("cuda:0")
    assert not pulse_tensorrt.eligible("PULSE", device, "auto")
    nvidia_pack.install(tmp_path, nvidia_pack.CONSENT)
    assert pulse_tensorrt.eligible("PULSE", device, "auto")
    assert pulse_tensorrt.eligible("PULSE", device, "fp16")
    assert not pulse_tensorrt.eligible("PULSE", device, "fp32")
    assert not pulse_tensorrt.eligible("SPAN", device, "auto")
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _: (7, 0))
    assert not pulse_tensorrt.eligible("PULSE", device, "auto")


def test_install_sweeps_stale_install_folders_from_killed_attempts(tmp_path, fake_index):
    stale = tmp_path / "install-killed"
    stale.mkdir(parents=True)
    (stale / "tensorrt_cu13_libs.whl").write_bytes(b"partial download")
    nvidia_pack.install(tmp_path, nvidia_pack.CONSENT)
    assert nvidia_pack.installed(tmp_path)
    assert not stale.exists()
    assert not list(tmp_path.glob("install-*"))


def test_fetch_stages_without_touching_the_active_runtime_then_activate_swaps(tmp_path, fake_index):
    # The desktop downloads while the engine keeps running, then swaps with it stopped.
    active = tmp_path / "runtime"
    active.mkdir(parents=True)
    (active / "old.dll").write_bytes(b"in use by the engine")
    steps = []
    nvidia_pack.fetch(tmp_path, nvidia_pack.CONSENT, lambda done, total: steps.append(done))
    assert (active / "old.dll").read_bytes() == b"in use by the engine"
    assert not nvidia_pack.installed(tmp_path)
    total = nvidia_pack.platform_wheels()[0].size
    assert steps[0] == 0 and steps[-1] == total
    # A second fetch (Install clicked again after the swap was refused) reuses the download.
    nvidia_pack.fetch(tmp_path, nvidia_pack.CONSENT)
    assert len(fake_index) == 1
    nvidia_pack.activate(tmp_path)
    assert nvidia_pack.installed(tmp_path)
    assert not (active / "old.dll").exists()
    assert not (tmp_path / nvidia_pack.STAGED).exists()


def test_activate_refuses_without_a_verified_download(tmp_path, fake_index):
    with pytest.raises(ValueError, match="download"):
        nvidia_pack.activate(tmp_path)
    nvidia_pack.fetch(tmp_path, nvidia_pack.CONSENT)
    (tmp_path / nvidia_pack.STAGED / "tensorrt_libs" / "libnvinfer.so.10").write_bytes(b"x")
    with pytest.raises(ValueError, match="download"):
        nvidia_pack.activate(tmp_path)
    assert not (tmp_path / "runtime").exists()
    nvidia_pack.remove(tmp_path)
    assert not (tmp_path / nvidia_pack.STAGED).exists()


def test_fetch_helper_prints_progress_lines(tmp_path, fake_index, monkeypatch, capsys):
    import json

    monkeypatch.setenv("LOCALSR_NVIDIA_PACK_DIR", str(tmp_path))
    assert nvidia_pack.main(["fetch", nvidia_pack.CONSENT]) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    total = nvidia_pack.platform_wheels()[0].size
    assert lines[0] == {"downloaded": 0, "total": total}
    assert lines[-1] == {"downloaded": total, "total": total}
    assert nvidia_pack.main(["activate"]) == 0
    assert nvidia_pack.installed(tmp_path)


def _counting_tensorrt_wrapper(monkeypatch, tmp_path, free_bytes=None):
    """A PULSE TensorRT wrapper whose sessions are mocked: no NVIDIA GPU is needed."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from localsr.core import pulse_tensorrt

    def descriptor(image):
        return torch.nn.functional.interpolate(image, scale_factor=2, mode="nearest")

    wrapper = pulse_tensorrt.PulseTensorRT(descriptor, tmp_path)
    opened = []

    def open_session(image):
        opened.append(tuple(image.shape))
        return SimpleNamespace(run=descriptor)

    monkeypatch.setattr(wrapper, "_open", open_session)
    monkeypatch.setattr(wrapper._notes, "watch", lambda _: nullcontext())
    monkeypatch.setattr(torch.cuda, "device", lambda _: nullcontext())
    if free_bytes is not None:
        monkeypatch.setattr(torch.cuda, "mem_get_info", lambda *_: (free_bytes, 16 * 1024**3))
    return wrapper, opened, descriptor


def test_edge_tiles_reuse_a_few_tensorrt_sessions_instead_of_rebuilding(monkeypatch, tmp_path):
    # Row-major tiles of a 1080p frame at tile 128 + 2 x 16 halo: full tiles, a narrower
    # last column, a shorter last row and the corner, frame after frame.
    wrapper, opened, descriptor = _counting_tensorrt_wrapper(monkeypatch, tmp_path)
    full, column, row, corner = (160, 160), (160, 152), (88, 160), (88, 152)
    frame = [full] * 14 + [column]
    frame = frame * 8 + [row] * 14 + [corner]
    for _ in range(3):
        for height, width in frame:
            image = torch.rand(1, 3, height, width)
            result = wrapper(image)
            assert wrapper.last_tile_used_tensorrt
            torch.testing.assert_close(result, descriptor(image))
    # Each distinct engine shape is opened (and quality-checked) once, not per switch.
    assert len(opened) == len(set(opened)) <= 3, opened


def test_tensorrt_sessions_are_bounded_and_dropped_when_gpu_memory_is_low(monkeypatch, tmp_path):
    from localsr.core import pulse_tensorrt

    wrapper, opened, _ = _counting_tensorrt_wrapper(monkeypatch, tmp_path)
    for size in (64, 128, 192, 256, 320, 384):
        wrapper(torch.rand(1, 3, size, size))
    assert len(wrapper._sessions) <= pulse_tensorrt._MAX_SESSIONS
    assert len(opened) == 6

    low, opened_low, _ = _counting_tensorrt_wrapper(
        monkeypatch, tmp_path / "low", free_bytes=64 * 1024**2
    )
    low(torch.rand(1, 3, 64, 64))
    low(torch.rand(1, 3, 128, 128))
    # Too little free GPU memory: the idle engine is released before another is opened.
    assert len(low._sessions) == 1
    assert low.last_tile_used_tensorrt


def test_engine_disk_cache_is_trimmed_to_the_newest_engines(tmp_path):
    import os

    from localsr.core import pulse_tensorrt

    engines = tmp_path / "engines"
    engines.mkdir()
    limit = pulse_tensorrt._DISK_CACHE_LIMIT
    for index in range(limit + 5):
        path = engines / f"{index:03}.engine"
        path.write_bytes(b"engine")
        os.utime(path, ns=(index * 1_000_000_000, index * 1_000_000_000))
    (engines / "notes.txt").write_text("not an engine")
    pulse_tensorrt._trim_engine_cache(engines)
    kept = sorted(path.name for path in engines.glob("*.engine"))
    assert kept == [f"{index:03}.engine" for index in range(5, limit + 5)]
    assert (engines / "notes.txt").exists()


def test_platform_wheels_rejects_cuda12_via_importlib_metadata_when_torch_unimported(
    monkeypatch,
):
    import importlib.metadata
    import platform
    import sys

    monkeypatch.setattr(sys, "version_info", (3, 11, 9, "final", 0))
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delitem(sys.modules, "torch", raising=False)

    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda pkg: "2.6.0+cu126" if pkg == "torch" else "0.0",
    )
    assert nvidia_pack.platform_wheels() == ()

    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda pkg: "2.15.0+cu132" if pkg == "torch" else "0.0",
    )
    wheels = nvidia_pack.platform_wheels()
    assert len(wheels) == 2
    assert all("tensorrt_cu13_" in w.filename for w in wheels)
