"""Failing-first tests for 152-cold-start: imports, weight loading, caching, prepare, and perceived stages."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import torch
from safetensors.torch import save_file

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"


def _subprocess_imports(code: str) -> list[str]:
    env = dict(os.environ, PYTHONPATH=str(SRC_ROOT))
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_vosr_imports_without_diffusers():
    loaded = _subprocess_imports(
        "import json, sys, torch\n"
        "import localsr.image_models.vosr.engine, localsr.image_models.vosr.weights\n"
        "from localsr.image_models.vosr.dino import DinoVisionTransformer\n"
        "from localsr.image_models.vosr.dit import LightningDiT\n"
        "from localsr.image_models.vosr.vae import QwenVAE\n"
        "with torch.device('meta'):\n"
        "    LightningDiT(depth=2)\n"
        "    QwenVAE()\n"
        "    DinoVisionTransformer(depth=2)\n"
        "print(json.dumps([m for m in sys.modules if m in ('diffusers', 'torch._dynamo', 'sympy') or m.startswith(('diffusers.', 'torch._dynamo.'))]))\n"
    )
    assert loaded == [], (
        f"VOSR import + meta construction should not pull in diffusers/dynamo/sympy, got: {loaded[:5]}"
    )


def test_kandinsky_transformer_does_not_import_diffusers_eagerly():
    loaded = _subprocess_imports(
        "import json, sys; "
        "import localsr.image_models.kandinsky_sr.transformer; "
        "print(json.dumps([m for m in sys.modules if m == 'diffusers' or m.startswith('diffusers.')]))"
    )
    assert loaded == [], f"kandinsky_sr.transformer should lazy-import diffusers, got: {loaded[:5]}"


def test_safetensors_pread_coalesces_contiguous_reads(tmp_path, monkeypatch):
    from localsr.image_models.kandinsky_sr import safetensors_pread

    tensors = {f"layer.{i}.bias": torch.arange(64, dtype=torch.float32) + i for i in range(40)}
    ckpt = tmp_path / "many_small.safetensors"
    save_file(tensors, str(ckpt))

    # Reference with coalescing disabled
    monkeypatch.setenv("LOCALSR_SAFETENSORS_COALESCE_MB", "0")
    ref = {k: v.clone() for k, v in safetensors_pread.iter_safetensors_pread(ckpt)}

    # Coalesced read: count low-level reads
    monkeypatch.setenv("LOCALSR_SAFETENSORS_COALESCE_MB", "16")
    calls = 0
    real_read_exact = safetensors_pread._read_exact

    def counting_read_exact(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_read_exact(*args, **kwargs)

    monkeypatch.setattr(safetensors_pread, "_read_exact", counting_read_exact)
    got = {k: v.clone() for k, v in safetensors_pread.iter_safetensors_pread(ckpt)}

    assert got.keys() == ref.keys()
    for name in ref:
        assert torch.equal(got[name], ref[name]), f"Mismatch on {name}"
    assert calls <= 2, f"Expected coalesced reads (<= 2 syscalls), got {calls}"


def test_birefnet_uses_meta_init_and_preserves_fp16_weights(monkeypatch):
    from localsr.image_models.birefnet import load_birefnet_descriptor
    from localsr.image_models.birefnet.model import BiRefNet

    # Tiny Swin-T style BiRefNet so the unit test runs in milliseconds.
    small = BiRefNet(embed_dim=16, depths=(1, 1, 1, 1), heads=(1, 2, 4, 8), window_size=4)
    fp16_state = {
        k: (v.half().contiguous() if v.is_floating_point() else v.clone())
        for k, v in small.state_dict().items()
    }

    monkeypatch.setenv("LOCALSR_META_INIT_LOAD", "1")
    desc = load_birefnet_descriptor(fp16_state)
    param_dtypes = {p.dtype for p in desc.model.parameters()}
    assert param_dtypes == {torch.float16}, (
        f"Expected FP16 weights preserved via meta+assign, got {param_dtypes}"
    )
    assert all(t.device.type != "meta" for t in desc.model.state_dict().values())
    # Integer index buffers must remain integer even if a checkpoint stores them in float16.
    int_bufs = {k: v.dtype for k, v in small.named_buffers() if not v.is_floating_point()}
    fp16_all = {k: v.half().contiguous() for k, v in small.state_dict().items()}
    desc_buf = load_birefnet_descriptor(fp16_all)
    got_bufs = dict(desc_buf.model.named_buffers())
    for k, expected_dt in int_bufs.items():
        assert got_bufs[k].dtype == expected_dt, f"Buffer {k} lost dtype {expected_dt}"

    # Switch off falls back to eager FP32 init
    monkeypatch.setenv("LOCALSR_META_INIT_LOAD", "0")
    desc_off = load_birefnet_descriptor(fp16_state)
    assert {p.dtype for p in desc_off.model.parameters()} == {torch.float32}


def test_rife_loads_with_mmap_and_meta_init(tmp_path, monkeypatch):
    from localsr.video_models.rife import engine as rife_engine
    from localsr.video_models.rife.ifnet import IFNet

    ckpt = tmp_path / "flownet.pkl"
    net = IFNet()
    torch.save({f"module.{k}": v for k, v in net.state_dict().items()}, ckpt)

    seen_kwargs: list[dict] = []
    real_load = torch.load

    def spy_load(*args, **kwargs):
        seen_kwargs.append(dict(kwargs))
        return real_load(*args, **kwargs)

    monkeypatch.setattr(torch, "load", spy_load)
    monkeypatch.setenv("LOCALSR_MMAP_WEIGHTS", "1")
    monkeypatch.setenv("LOCALSR_META_INIT_LOAD", "1")
    synth = rife_engine.RifeSynthesizer(ckpt, "cpu")
    assert seen_kwargs and seen_kwargs[-1].get("mmap") is True
    assert all(p.device.type == "cpu" for p in synth.model.parameters())


def test_spandrel_loader_uses_mmap_and_single_to_call(tmp_path, monkeypatch):
    from localsr.core import model_adapter

    seen_load_kwargs: list[dict] = []
    real_load = torch.load

    def spy_load(*args, **kwargs):
        seen_load_kwargs.append(dict(kwargs))
        return real_load(*args, **kwargs)

    ckpt = tmp_path / "tiny.pth"
    torch.save({"a": torch.zeros(2, 2)}, ckpt)
    monkeypatch.setattr(torch, "load", spy_load)
    monkeypatch.setenv("LOCALSR_MMAP_WEIGHTS", "1")
    loader = model_adapter._SingleReadLoader(registry=model_adapter.MODEL_REGISTRY)
    _ = loader._load_pth(ckpt)
    assert seen_load_kwargs and seen_load_kwargs[-1].get("mmap") is True

    # Single .to(device=..., dtype=...) call in ModelAdapter.load
    to_calls: list[tuple[tuple, dict]] = []

    class FakeParsed:
        def to(self, *args, **kwargs):
            to_calls.append((args, kwargs))
            return self

        def eval(self):
            return self

    adapter = model_adapter.ModelAdapter(allow_unverified_checkpoints=True)
    adapter.parsed = FakeParsed()
    adapter.parsed_path = os.path.abspath(str(ckpt))
    adapter.load(str(ckpt), torch.device("cpu"), torch.float16)
    assert len(to_calls) == 1, f"Expected 1 combined .to(device, dtype) call, got {to_calls}"


def test_coreml_program_cache_key_stable_across_torch_versions(tmp_path, monkeypatch):
    from localsr.core import coreml_runtime

    fake_ct = SimpleNamespace(__version__="8.3.0")
    monkeypatch.setitem(sys.modules, "coremltools", fake_ct)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M1 Pro")
    monkeypatch.setenv("LOCALSR_COREML_STABLE_KEY", "1")

    monkeypatch.setattr(torch, "__version__", "2.13.0")
    p1 = coreml_runtime._Program(tmp_path, "SPAN", "a" * 64, (320, 320))
    monkeypatch.setattr(torch, "__version__", "2.15.0")
    p2 = coreml_runtime._Program(tmp_path, "SPAN", "a" * 64, (320, 320))
    assert p1.directory == p2.directory, (
        f"Core ML cache dir should survive torch 2.13->2.15 bump: {p1.directory.name} vs {p2.directory.name}"
    )

    monkeypatch.setenv("LOCALSR_COREML_STABLE_KEY", "0")
    p3 = coreml_runtime._Program(tmp_path, "SPAN", "a" * 64, (320, 320))
    assert "torch2.15.0" in p3.directory.name


def test_flashvsr_mlx_cache_module_exists_and_versioned():
    from localsr.video_models.flashvsr import mlx_cache

    assert isinstance(mlx_cache.CACHE_VERSION, int) and mlx_cache.CACHE_VERSION >= 1
    assert callable(mlx_cache.cache_enabled)
    assert callable(mlx_cache.cache_path_for)
    assert callable(mlx_cache.is_cache_valid)
    assert callable(mlx_cache.prepare_bundle)


def test_worker_advertises_extended_and_install_prepare_features():
    from localsr.worker.server import _engine_features

    features = _engine_features([])
    assert "model_install_prepare" in features
    assert "model_prepare_extended" in features


def test_prepare_request_accepts_install_prepare_and_model_kind():
    from localsr.worker.request_validation import validate_prepare_request

    req = {
        "model_path": "/models/kandinsky",
        "device": "mps",
        "precision": "auto",
        "tile_size": 256,
        "halo": 32,
        "neural_engine": True,
        "approved_checkpoint_sha256": None,
        "install_prepare": True,
        "model_id": "kandinsky_imagesr_2_q8",
        "model_kind": "kandinsky_sr",
        "bundle_dir": "/models/kandinsky",
    }
    validate_prepare_request(req)


def test_prepare_releases_heavy_models_on_memory_pressure_and_shorter_idle(monkeypatch):
    from localsr.worker import server as srv

    assert hasattr(srv, "HEAVY_IDLE_RELEASE_SECONDS")
    assert srv.HEAVY_IDLE_RELEASE_SECONDS < srv.IDLE_RELEASE_SECONDS

    worker = srv.WorkerServer(requests=[])
    released = []

    class FakeEngine:
        _loaded_backend_ids = {"/models/kandinsky": "kandinsky-mlx"}

        def release_under_memory_pressure(self):
            released.append("pressure")

    worker._engine = FakeEngine()
    monkeypatch.setattr(
        srv,
        "_memory_snapshot",
        lambda _dev: {"system_memory_pressure_level": "high", "system_ram_available": 100},
    )
    worker._release_when_idle(100.0)
    assert released == ["pressure"], (
        "Heavy prepared model must release immediately on memory pressure"
    )


def test_video_job_waiting_for_matching_prepare_announces_start_and_status(tmp_path):
    from localsr.protocol.messages import EngineStatus, JobStarted
    from localsr.worker import server as srv
    from localsr.worker.prepare import ModelPreparer

    sent = []
    entered = threading.Event()
    release = threading.Event()

    def slow_load(data, stop):
        entered.set()
        worker.preparer.report_status("Loading model")
        release.wait(5)

    worker = srv.WorkerServer(requests=[])
    worker.preparer = ModelPreparer(slow_load, sent.append, None)
    model_file = tmp_path / "span.pth"
    model_file.write_bytes(b"0")

    prep_req = {
        "model_path": str(model_file),
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 256,
        "halo": 32,
        "neural_engine": False,
        "approved_checkpoint_sha256": None,
    }
    video_req = {
        "job_id": "vid-wait-1",
        "video_path": str(tmp_path / "in.mp4"),
        "output_video_path": str(tmp_path / "out.mp4"),
        "model_path": str(model_file),
        "model_kind": "spandrel_image",
        "container": "mp4",
        "crf": 20,
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 256,
        "halo": 32,
        "safe_memory": False,
        "neural_engine": False,
    }

    with mock.patch.object(srv, "send_message", side_effect=sent.append):
        worker.preparer.start(prep_req)
        assert entered.wait(5)
        finish_done = threading.Event()

        def waiter():
            worker._finish_prepare_for_video(video_req)
            finish_done.set()

        t = threading.Thread(target=waiter)
        t.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if any(isinstance(m, JobStarted) and m.job_id == "vid-wait-1" for m in sent):
                break
            time.sleep(0.02)
        assert any(isinstance(m, JobStarted) and m.job_id == "vid-wait-1" for m in sent)
        assert any(isinstance(m, EngineStatus) and m.job_id == "vid-wait-1" for m in sent)
        release.set()
        t.join(5)
        assert finish_done.is_set()


def test_prepare_warms_hottest_kernel_on_tiny_input(monkeypatch):
    from localsr.worker import server as srv

    calls: list[tuple[int, ...]] = []

    class FakeModel:
        input_channels = 3

        def __call__(self, x):
            calls.append(tuple(x.shape))
            return x

    worker = srv.WorkerServer(requests=[])
    monkeypatch.setenv("LOCALSR_PREPARE_WARM_KERNELS", "1")
    status_msgs: list[str] = []
    worker._warm_model_kernel(
        FakeModel(),
        torch.device("cpu"),
        torch.float32,
        SimpleNamespace(in_channels=3, size_requirements_min=16, size_requirements_mult=16),
        status=status_msgs.append,
    )
    assert len(calls) == 1
    assert calls[0][0] == 1 and calls[0][1] == 3
    assert any("Warming up" in m for m in status_msgs)

    calls.clear()
    monkeypatch.setenv("LOCALSR_PREPARE_WARM_KERNELS", "0")
    worker._warm_model_kernel(
        FakeModel(),
        torch.device("cpu"),
        torch.float32,
        SimpleNamespace(in_channels=3, size_requirements_min=16, size_requirements_mult=16),
        status=status_msgs.append,
    )
    assert calls == []


def test_non_winning_mac_switches_default_off(tmp_path, monkeypatch):
    from localsr.image_models.kandinsky_i2i.pread_loader import PreadSafetensorsReader

    monkeypatch.delenv("LOCALSR_SAFETENSORS_COALESCE_MB", raising=False)
    monkeypatch.delenv("LOCALSR_SEEDVR2_FAST_LOAD", raising=False)

    ckpt = tmp_path / "order.safetensors"
    save_file({"z_first": torch.zeros(4), "a_second": torch.ones(4)}, str(ckpt))
    with PreadSafetensorsReader(ckpt) as reader:
        # With coalesce default 0, keys preserve header entry order (not re-sorted).
        assert reader.keys() == list(reader._entries.keys())

    # Verify SeedVR2 fast-load switch defaults to off ("0") in source.
    loader_src = (
        SRC_ROOT / "localsr" / "video_models" / "seedvr2" / "vendor" / "core" / "model_loader.py"
    ).read_text(encoding="utf-8")
    assert 'os.environ.get("LOCALSR_SEEDVR2_FAST_LOAD", "0")' in loader_src
