"""Tests for ROCm AOTriton/MIOpen worker env, Kandinsky flash fallback, and pread bf16 loader."""

from __future__ import annotations

import json
import logging
import os
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch

from localsr.image_models.kandinsky_sr import engine as E
from localsr.image_models.kandinsky_sr.transformer import (
    KandinskyImageSRBakedTransformer,
    TransformerConfig,
)

ROOT = Path(__file__).resolve().parents[1]

TINY = TransformerConfig(
    in_visual_dim=16,
    out_visual_dim=16,
    time_dim=16,
    patch_size=(1, 2, 2),
    model_dim=32,
    ff_dim=64,
    num_visual_blocks=2,
    axes_dims=(4, 6, 6),
    baked_timesteps=(0.07, 0.15, 0.18, 0.244),
    baked_latent_size=8,
)


def _tiny_vae(latent_channels: int = 16) -> torch.nn.Module:
    from diffusers.models.autoencoders.autoencoder_kl import AutoencoderKL

    torch.manual_seed(1)
    vae = AutoencoderKL(
        in_channels=3,
        out_channels=3,
        down_block_types=("DownEncoderBlock2D", "DownEncoderBlock2D"),
        up_block_types=("UpDecoderBlock2D", "UpDecoderBlock2D"),
        block_out_channels=(8, 8),
        layers_per_block=1,
        norm_num_groups=4,
        latent_channels=latent_channels,
        sample_size=16,
        use_quant_conv=False,
        use_post_quant_conv=False,
        mid_block_add_attention=True,
    )
    E.chunk_vae_attention(vae, chunk=32)
    return vae.eval()


def _tiny_transformer(seed: int = 0) -> KandinskyImageSRBakedTransformer:
    torch.manual_seed(seed)
    model = KandinskyImageSRBakedTransformer(TINY)
    with torch.no_grad():
        for name, param in model.named_parameters():
            if "norm" not in name:
                param.normal_(0.0, 0.05)
        for name, buf in model.named_buffers():
            if "rope" not in name and buf.is_floating_point():
                buf.normal_(0.0, 0.05)
    return model.eval()


def _tiny_pipeline() -> E.KandinskyImageSR:
    return E.KandinskyImageSR(
        _tiny_transformer(),
        _tiny_vae(),
        torch.device("cpu"),
        torch.float32,
        torch.float32,
        tile_size=16,
    )


def _run_collect(
    pipeline: E.KandinskyImageSR, image: torch.Tensor, factor: int = 2, creativity: int = 4
):
    rows: list[tuple[int, torch.Tensor]] = []
    plan = pipeline.run(
        image,
        factor,
        creativity,
        rows=lambda done: rows.append((done.top, done.pixels.clone())),
    )
    return plan, rows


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


def _fake_torch(
    *, hip: str | None, devices: list[tuple[str, int, int]], file_path: Path | None = None
):
    def get_device_properties(index: int):
        name, major, minor = devices[index]
        return SimpleNamespace(gcnArchName=name, major=major, minor=minor)

    ns = SimpleNamespace(
        version=SimpleNamespace(hip=hip),
        cuda=SimpleNamespace(
            is_available=lambda: bool(devices),
            device_count=lambda: len(devices),
            current_device=lambda: 0,
            get_device_properties=get_device_properties,
        ),
    )
    if file_path is not None:
        ns.__file__ = str(file_path)
    return ns


# ----- 1. ROCm env pure decision functions, AOTriton arch discovery & worker startup ----------


@pytest.mark.parametrize(
    "arch,backend,user_value,expected",
    [
        # Supported ROCm AOTriton arches
        ("gfx1200", "rocm", None, True),
        ("gfx1201", "rocm", None, True),
        ("gfx1200:sramecc+:xnack-", "rocm", None, True),
        ("gfx1100", "rocm", None, True),
        ("gfx1101", "rocm", None, True),
        ("gfx1102", "rocm", None, True),
        ("gfx1150", "rocm", None, True),
        ("gfx1151", "rocm", None, True),
        ("gfx90a", "rocm", None, True),
        ("gfx90a:sramecc+:xnack-", "rocm", None, True),
        ("gfx942", "rocm", None, True),
        ("gfx950", "rocm", None, True),
        # Never on gfx906 or unsupported ROCm arches
        ("gfx906", "rocm", None, False),
        ("gfx906:sramecc+:xnack-", "rocm", None, False),
        ("gfx1030", "rocm", None, False),
        ("gfx908", "rocm", None, False),
        (None, "rocm", None, False),
        ("", "rocm", None, False),
        # Never on non-ROCm backends
        ("gfx1200", "cuda", None, False),
        ("gfx1200", "mps", None, False),
        ("gfx1200", "directml", None, False),
        ("gfx1200", "cpu", None, False),
        ("gfx1200", "xpu", None, False),
        # User explicit value always wins
        ("gfx1200", "rocm", "0", False),
        ("gfx1200", "rocm", "1", False),
        ("gfx1200", "rocm", "", False),
    ],
)
def test_should_enable_rocm_aotriton_pure_matrix(arch, backend, user_value, expected):
    from localsr.core.rocm_env import should_enable_rocm_aotriton

    assert should_enable_rocm_aotriton(arch, backend, user_value) is expected


@pytest.mark.parametrize(
    "arch,backend,user_env,expected",
    [
        (
            "gfx1200",
            "rocm",
            {},
            {
                "MIOPEN_FIND_MODE": "FAST",
                "TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "1",
            },
        ),
        (
            "gfx906:sramecc+:xnack-",
            "rocm",
            {},
            {
                "MIOPEN_FIND_MODE": "FAST",
                "MIOPEN_DEBUG_CONV_GEMM": "0",
            },
        ),
        (
            "gfx1030",
            "rocm",
            {},
            {
                "MIOPEN_FIND_MODE": "FAST",
            },
        ),
        # User values win for every env var independently
        (
            "gfx1200",
            "rocm",
            {
                "TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "0",
                "MIOPEN_FIND_MODE": "NORMAL",
            },
            {},
        ),
        (
            "gfx906",
            "rocm",
            {
                "MIOPEN_DEBUG_CONV_GEMM": "1",
                "MIOPEN_FIND_MODE": "",
            },
            {},
        ),
        # Never set anything on non-ROCm backends
        ("gfx1200", "cuda", {}, {}),
        ("gfx906", "cuda", {}, {}),
        ("gfx1200", "mps", {}, {}),
        ("gfx906", "mps", {}, {}),
        ("gfx1200", "directml", {}, {}),
        ("gfx906", "directml", {}, {}),
        ("gfx1200", "cpu", {}, {}),
        ("gfx906", "cpu", {}, {}),
    ],
)
def test_rocm_env_decisions_full_matrix(arch, backend, user_env, expected):
    from localsr.core.rocm_env import rocm_env_decisions

    assert rocm_env_decisions(arch, backend, user_env) == expected


def test_discover_torch_aotriton_arches_from_wheel_images(tmp_path):
    from localsr.core.rocm_env import discover_torch_aotriton_arches, should_enable_rocm_aotriton

    lib_dir = tmp_path / "torch" / "lib"
    images_dir = lib_dir / "aotriton.images"
    images_dir.mkdir(parents=True)
    (images_dir / "amd-gfx120x").mkdir()
    (images_dir / "amd-gfx950.aks2").write_bytes(b"")
    (images_dir / "README.txt").write_text("ignore", encoding="utf-8")

    found = discover_torch_aotriton_arches(torch_lib_dir=lib_dir)
    assert found == ("gfx120x", "gfx950")
    assert should_enable_rocm_aotriton("gfx1200", "rocm", None, supported_arches=found) is True
    assert should_enable_rocm_aotriton("gfx1100", "rocm", None, supported_arches=found) is False
    assert should_enable_rocm_aotriton("gfx906", "rocm", None, supported_arches=found) is False


def test_worker_startup_sets_rocm_env_before_torch_import_for_gfx1200_and_gfx906(tmp_path):
    """Worker startup sets AOTriton + MIOPEN_FIND_MODE on gfx1200, GEMM=0 + FIND_MODE on gfx906,
    all without importing torch."""
    kfd_9060 = _make_kfd(tmp_path / "9060", [(0, 0, None), (1, 100, 120000)])
    kfd_vii = _make_kfd(tmp_path / "vii", [(0, 0, None), (1, 200, 90006)])

    def run_worker_import(kfd: Path, extra_env: dict[str, str] | None = None) -> dict:
        code = (
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "from localsr.core import rocm_env\n"
            f"rocm_env._DEFAULT_KFD_ROOT = Path({str(kfd)!r})\n"
            "rocm_env._is_rocm_torch_installed = lambda: True\n"
            "rocm_env._DEFAULT_PLATFORM = 'linux'\n"
            "import localsr.worker.server\n"
            "print(json.dumps({\n"
            "  'aotriton': os.environ.get('TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL'),\n"
            "  'find_mode': os.environ.get('MIOPEN_FIND_MODE'),\n"
            "  'gemm': os.environ.get('MIOPEN_DEBUG_CONV_GEMM'),\n"
            "  'torch_loaded': 'torch' in sys.modules,\n"
            "}))\n"
        )
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
        for key in (
            "TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL",
            "MIOPEN_FIND_MODE",
            "MIOPEN_DEBUG_CONV_GEMM",
            "HIP_VISIBLE_DEVICES",
            "ROCR_VISIBLE_DEVICES",
            "CUDA_VISIBLE_DEVICES",
            "HSA_OVERRIDE_GFX_VERSION",
        ):
            env.pop(key, None)
        if extra_env:
            env.update(extra_env)
        completed = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=30,
            check=True,
        )
        return json.loads(completed.stdout.strip().splitlines()[-1])

    res_9060 = run_worker_import(kfd_9060)
    assert res_9060 == {
        "aotriton": "1",
        "find_mode": "FAST",
        "gemm": None,
        "torch_loaded": False,
    }

    res_vii = run_worker_import(kfd_vii)
    assert res_vii == {
        "aotriton": None,
        "find_mode": "FAST",
        "gemm": None,
        "torch_loaded": False,
    }

    res_user = run_worker_import(
        kfd_9060,
        {
            "TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "0",
            "MIOPEN_FIND_MODE": "NORMAL",
        },
    )
    assert res_user == {
        "aotriton": "0",
        "find_mode": "NORMAL",
        "gemm": None,
        "torch_loaded": False,
    }


def test_configure_rocm_env_for_device_handles_mixed_arches_and_non_rocm():
    from localsr.core.rocm_env import configure_rocm_env_for_device

    fake_mixed = _fake_torch(
        hip="7.2.0",
        devices=[("gfx1200", 12, 0), ("gfx906:sramecc+:xnack-", 9, 0)],
    )
    env0: dict[str, str] = {}
    set0 = configure_rocm_env_for_device("cuda", 0, env=env0, torch_module=fake_mixed)
    assert set0 == {
        "MIOPEN_FIND_MODE": "FAST",
        "TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "1",
    }
    assert env0 == set0

    env1: dict[str, str] = {}
    set1 = configure_rocm_env_for_device("cuda", 1, env=env1, torch_module=fake_mixed)
    assert set1 == {
        "MIOPEN_FIND_MODE": "FAST",
        "MIOPEN_DEBUG_CONV_GEMM": "0",
    }
    assert env1 == set1

    fake_cuda = _fake_torch(hip=None, devices=[("", 8, 9)])
    env_cuda: dict[str, str] = {}
    assert configure_rocm_env_for_device("cuda", 0, env=env_cuda, torch_module=fake_cuda) == {}
    assert env_cuda == {}

    env_mps: dict[str, str] = {}
    assert configure_rocm_env_for_device("mps", None, env=env_mps, torch_module=fake_mixed) == {}
    assert env_mps == {}


# ----- 2. Flash-to-math fallback with fake attention that raises + log once -------------------


def test_flash_attention_error_falls_back_to_math_and_remembers_for_rest_of_job(
    monkeypatch, caplog
):
    """A flash SDPA error (first tile or mid-job) retries the tile with math SDPA, remembers
    math for the remaining tiles without failing the job, and logs the kernel once."""
    from torch.nn.attention import SDPBackend, sdpa_kernel

    real_sdpa = torch.nn.functional.scaled_dot_product_attention
    image = torch.rand(3, 14, 14)  # 4 tiles (2x2) at factor=2, tile_size=16

    # Reference output with math SDPA pinned from the start.
    ref_pipeline = _tiny_pipeline()
    with sdpa_kernel(SDPBackend.MATH):
        _, ref_rows = _run_collect(ref_pipeline, image, factor=2, creativity=4)
    ref_out = torch.cat([pixels for _, pixels in ref_rows], dim=1)

    # Case A: fake attention fails on tile 2 (mid-job) whenever flash SDPA is enabled.
    pipeline = _tiny_pipeline()
    tile_starts = 0
    orig_infer = pipeline.infer_tile

    def count_tiles(pixels, timestep, index):
        nonlocal tile_starts
        tile_starts += 1
        return orig_infer(pixels, timestep, index)

    pipeline.infer_tile = count_tiles  # type: ignore[method-assign]

    flash_errors = 0
    math_calls = 0

    def flaky_sdpa(*args, **kwargs):
        nonlocal flash_errors, math_calls
        flash_on = (
            torch.backends.cuda.flash_sdp_enabled()
            or torch.backends.cuda.mem_efficient_sdp_enabled()
        )
        if tile_starts >= 2 and flash_on:
            flash_errors += 1
            raise RuntimeError("HIP error: simulated AOTriton flash kernel failure")
        if not flash_on:
            math_calls += 1
        return real_sdpa(*args, **kwargs)

    monkeypatch.setattr(torch.nn.functional, "scaled_dot_product_attention", flaky_sdpa)

    with caplog.at_level(logging.INFO, logger=E.__name__):
        plan, rows = _run_collect(pipeline, image, factor=2, creativity=4)

    out = torch.cat([pixels for _, pixels in rows], dim=1)
    assert plan.count == 4
    # Failed exactly once (on tile 2); tiles 3 and 4 went straight to math without retrying.
    assert flash_errors == 1
    assert math_calls > 0
    assert pipeline.force_math_sdpa is True
    assert torch.allclose(out, ref_out, atol=1e-5)

    # Kernel log emitted once, and fallback switch logged once (not per tile).
    kernel_logs = [r.message for r in caplog.records if "attention kernel:" in r.message.lower()]
    fallback_logs = [r.message for r in caplog.records if "math sdpa" in r.message.lower()]
    assert len(kernel_logs) == 1
    assert len(fallback_logs) == 1


def test_oom_error_is_not_retried_as_flash_fallback(monkeypatch):
    """Out-of-memory errors must NOT trigger a math-SDPA retry (math uses more VRAM)."""
    pipeline = _tiny_pipeline()
    calls = 0

    class _OomTransformer(torch.nn.Module):
        def forward(self, *_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise RuntimeError("HIP out of memory. Tried to allocate 2.00 GiB")

    pipeline.transformer = _OomTransformer()
    with pytest.raises(RuntimeError, match="out of memory"):
        pipeline.infer_tile(torch.rand(1, 3, 16, 16), 0.15, torch.tensor([1]))
    assert calls == 1
    assert getattr(pipeline, "force_math_sdpa", False) is False


# ----- 3. Addendum 2: bf16 + flash + 16 GB budget decodes untiled after empty_cache -----------


def test_bf16_flash_16gb_budget_decodes_untiled_after_empty_cache(monkeypatch):
    """Pins Addendum 2: with bf16 (7.55 GiB resident) and flash leaving 1.80 GiB reserved-but-
    unused VRAM, a 16 GiB GPU must call torch.cuda.empty_cache() before the 6.95 GiB untiled
    VAE decode so it fits (14.50 <= 16.0 GiB) and stays untiled (vae_tiled is False)."""
    gib = 1024**3
    budget = 16.0 * gib
    resident = 7.55 * gib
    flash_reserved = 1.80 * gib
    untiled_decode_need = 6.95 * gib

    vram_state = {
        "reserved_unused": 0.0,
        "empty_cache_calls": 0,
        "decode_peak": 0.0,
    }

    def fake_empty_cache():
        vram_state["empty_cache_calls"] += 1
        vram_state["reserved_unused"] = 0.0

    class _NullCtx:
        def __enter__(self):
            return None

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "empty_cache", fake_empty_cache)
    monkeypatch.setattr(torch.cuda, "device", lambda _idx: _NullCtx())

    class _FakeEncoderVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.use_tiling = False
            self.tile_sample_min_size = 512
            self.tile_latent_min_size = 64

        def enable_tiling(self):
            self.use_tiling = True

        def encode(self, pixels):
            latent = torch.zeros(1, 16, 8, 8, dtype=torch.float32)
            return SimpleNamespace(latent_dist=SimpleNamespace(mode=lambda: latent))

        def decode(self, scaled):
            need = untiled_decode_need if not self.use_tiling else 1.80 * gib
            peak = resident + vram_state["reserved_unused"] + need
            vram_state["decode_peak"] = peak
            if peak > budget:
                raise RuntimeError("HIP out of memory. Tried to allocate 2.00 GiB")
            return SimpleNamespace(sample=torch.zeros(1, 3, 16, 16, dtype=torch.float32))

    class _FakeFlashDiT(torch.nn.Module):
        def forward(self, latent, _index):
            # Flash attention leaves 1.80 GiB of reserved-but-unused allocator blocks.
            vram_state["reserved_unused"] = flash_reserved
            return torch.zeros_like(latent)

    pipeline = E.KandinskyImageSR(
        _FakeFlashDiT(),
        _FakeEncoderVAE(),
        torch.device("cuda", 0),
        torch.bfloat16,
        torch.bfloat16,
        tile_size=16,
    )
    # Bypass CPU-only .to(device="cuda:0") in _encode / _autocast on a Mac test host.
    monkeypatch.setattr(pipeline, "_encode", lambda _p: torch.zeros(1, 16, 8, 8))
    monkeypatch.setattr(E, "_autocast", lambda _dev, _dt: _NullCtx())

    out = pipeline.infer_tile(torch.rand(1, 3, 16, 16), 0.15, torch.tensor([1]))
    assert out.shape == (1, 3, 16, 16)
    assert pipeline.vae_tiled is False
    assert vram_state["empty_cache_calls"] >= 1
    assert vram_state["decode_peak"] <= budget


# ----- 4. Host-RAM-safe bf16 pread safetensors loader -----------------------------------------


def test_pread_reader_matches_safe_open_tensor_by_tensor(tmp_path):
    """Every tensor read through the pread reader matches safetensors.safe_open bit for bit."""
    from safetensors import safe_open
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_sr.safetensors_pread import iter_safetensors_pread

    torch.manual_seed(42)
    tensors = {
        "w_bf16": torch.randn(17, 31, dtype=torch.bfloat16),
        "w_fp32": torch.randn(5, 7, 3, dtype=torch.float32),
        "w_fp16": torch.randn(11, 13, dtype=torch.float16),
        "w_i8": torch.randint(-128, 127, (19, 23), dtype=torch.int8),
        "w_u8": torch.randint(0, 255, (9,), dtype=torch.uint8),
        "w_i64": torch.tensor([1, -2, 3, 2**40], dtype=torch.int64),
        "w_bool": torch.tensor([[True, False], [False, True]], dtype=torch.bool),
        "w_scalar": torch.tensor(3.25, dtype=torch.float32),
        "w_empty": torch.empty((0, 4), dtype=torch.bfloat16),
    }
    path = tmp_path / "synthetic.safetensors"
    save_file(tensors, path, metadata={"format": "pt"})

    pread_out: dict[str, torch.Tensor] = {}
    for name, view in iter_safetensors_pread(path):
        pread_out[name] = view.clone()

    with safe_open(str(path), framework="pt", device="cpu") as handle:
        safe_names = set(handle.keys())
        assert set(pread_out.keys()) == safe_names
        for name in safe_names:
            ref = handle.get_tensor(name)
            got = pread_out[name]
            assert got.dtype == ref.dtype, name
            assert got.shape == ref.shape, name
            assert torch.equal(got, ref), name


def test_load_safetensors_transformer_uses_pread_not_safe_open_and_preserves_dtypes(
    tmp_path, monkeypatch
):
    """load_safetensors_transformer must not rely on safetensors.safe_open (mmap), must keep
    bf16 weights in bf16 (never silently cast to fp32), and must match the original model."""
    import safetensors
    from safetensors.torch import save_file

    original = _tiny_transformer(seed=7)
    path = tmp_path / "tiny_bf16.safetensors"
    state = {}
    for name, tensor in original.state_dict().items():
        dt = torch.float32 if E.keeps_fp32(name) else torch.bfloat16
        state[name] = tensor.to(dtype=dt).contiguous()
    save_file(state, path)

    def forbid_safe_open(*_args, **_kwargs):
        raise AssertionError("load_safetensors_transformer must not use safetensors.safe_open")

    monkeypatch.setattr(safetensors, "safe_open", forbid_safe_open)

    loaded = E.load_safetensors_transformer(path, torch.device("cpu"), torch.bfloat16, config=TINY)
    for name, expected_tensor in state.items():
        actual = loaded.state_dict()[name]
        assert actual.dtype == expected_tensor.dtype, (
            f"{name}: {actual.dtype} != {expected_tensor.dtype}"
        )
        assert torch.equal(actual, expected_tensor), name


def test_pread_reader_peak_rss_stays_far_below_1gb_synthetic_file(tmp_path):
    """Streaming a ~1 GiB synthetic safetensors file through iter_safetensors_pread holds only
    one reused buffer, so child peak RSS stays well under the file size."""
    path = tmp_path / "one_gib.safetensors"
    num_tensors = 64
    tensor_bytes = 16 * 1024 * 1024  # 16 MiB each -> 1024 MiB total
    elems = tensor_bytes // 2  # bf16 = 2 bytes

    header: dict[str, dict] = {}
    for i in range(num_tensors):
        begin = i * tensor_bytes
        header[f"layer.{i}.weight"] = {
            "dtype": "BF16",
            "shape": [elems],
            "data_offsets": [begin, begin + tensor_bytes],
        }
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    # Write a 1 GiB file sequentially using one small chunk so the test writer stays tiny too.
    chunk = b"\x00\x3f" * (1024 * 1024 // 2)  # 1 MiB of bf16 ~0.5
    with open(path, "wb") as fh:
        fh.write(struct.pack("<Q", len(header_bytes)))
        fh.write(header_bytes)
        for _ in range(num_tensors * 16):
            fh.write(chunk)
    file_size = path.stat().st_size
    assert file_size >= 1024 * 1024 * 1024

    # Linux getrusage can carry the pytest parent's high-water mark across exec, so read
    # /proc/self/status VmHWM on Linux; Windows has no resource module and uses peak_wset.
    code = (
        "import json, sys\n"
        "from localsr.image_models.kandinsky_sr.safetensors_pread import iter_safetensors_pread\n"
        f"path = {str(path)!r}\n"
        "def rss_bytes():\n"
        "    if sys.platform == 'linux':\n"
        "        with open('/proc/self/status', encoding='utf-8') as status:\n"
        "            high_water_mark = next(line for line in status if line.startswith('VmHWM:'))\n"
        "        return int(high_water_mark.split()[1]) * 1024\n"
        "    if sys.platform == 'win32':\n"
        "        import psutil\n"
        "        return psutil.Process().memory_info().peak_wset\n"
        "    import resource\n"
        "    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
        "    return rss if sys.platform == 'darwin' else rss * 1024\n"
        "before = rss_bytes()\n"
        "count = 0\n"
        "total_bytes = 0\n"
        "for _name, tensor in iter_safetensors_pread(path):\n"
        "    count += 1\n"
        "    total_bytes += tensor.numel() * tensor.element_size()\n"
        "    del tensor\n"
        "after = rss_bytes()\n"
        "print(json.dumps({'count': count, 'total_bytes': total_bytes, 'before_rss_bytes': before, 'peak_rss_bytes': after, 'delta_rss_bytes': after - before}))\n"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
    env.pop("LOCALSR_SAFETENSORS_COALESCE_MB", None)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=120,
        check=True,
    )
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["count"] == num_tensors
    assert result["total_bytes"] == num_tensors * tensor_bytes
    # Total peak RSS stays well below the 1 GiB file size, and streaming growth is bounded
    # by the single 16 MiB reused buffer (well under 128 MiB).
    assert result["peak_rss_bytes"] < int(0.75 * file_size), result
    assert result["delta_rss_bytes"] < 128 * 1024 * 1024, result


def test_pread_posix_fadvise_and_windows_readinto_fallback(tmp_path, monkeypatch):
    """Calls posix_fadvise(DONTNEED) when the OS provides it, guards it when absent, and
    falls back cleanly to seek+readinto when os.preadv is unavailable (Windows)."""
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_sr.safetensors_pread import iter_safetensors_pread

    torch.manual_seed(3)
    tensors = {
        "a": torch.randn(8, 8, dtype=torch.bfloat16),
        "b": torch.randn(4, 16, dtype=torch.float32),
    }
    path = tmp_path / "small.safetensors"
    save_file(tensors, path)

    fadvise_calls: list[tuple[int, int, int]] = []

    def fake_fadvise(fd: int, offset: int, length: int, advice: int):
        fadvise_calls.append((offset, length, advice))

    monkeypatch.setattr(os, "posix_fadvise", fake_fadvise, raising=False)
    monkeypatch.setattr(os, "POSIX_FADV_DONTNEED", 4, raising=False)

    out_linux = {name: t.clone() for name, t in iter_safetensors_pread(path)}
    assert all(torch.equal(out_linux[k], v) for k, v in tensors.items())
    # Two tensor ranges + final (0, 0) whole-file advise.
    assert len(fadvise_calls) == 3
    assert all(advice == 4 for _, _, advice in fadvise_calls)
    assert fadvise_calls[-1][:2] == (0, 0)

    # Simulate Windows: no preadv and no posix_fadvise.
    monkeypatch.delattr(os, "preadv", raising=False)
    monkeypatch.delattr(os, "posix_fadvise", raising=False)
    out_win = {name: t.clone() for name, t in iter_safetensors_pread(path)}
    assert all(torch.equal(out_win[k], v) for k, v in tensors.items())


def test_rocm_sdpa_kernel_name_and_worker_between_job_cache_flush(monkeypatch):
    """Kernel name reports ROCm flash vs math vs fallback, and worker flushes CUDA cache."""
    from localsr.core.rocm_env import rocm_sdpa_kernel_name
    from localsr.worker import server

    fake_9060 = _fake_torch(hip="7.2.0", devices=[("gfx1200", 12, 0)])
    fake_vii = _fake_torch(hip="7.2.0", devices=[("gfx906", 9, 0)])
    fake_cuda = _fake_torch(hip=None, devices=[("", 8, 9)])

    assert (
        rocm_sdpa_kernel_name(
            "cuda",
            0,
            env={"TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "1"},
            torch_module=fake_9060,
        )
        == "rocm-aotriton-flash (gfx1200)"
    )
    assert (
        rocm_sdpa_kernel_name(
            "cuda",
            0,
            env={"TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "0"},
            torch_module=fake_9060,
        )
        == "rocm-math (gfx1200)"
    )
    assert (
        rocm_sdpa_kernel_name(
            "cuda",
            0,
            env={"TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "1"},
            torch_module=fake_vii,
        )
        == "rocm-math (gfx906)"
    )
    assert (
        rocm_sdpa_kernel_name("cuda", 0, force_math=True, torch_module=fake_9060)
        == "math (fallback)"
    )
    assert rocm_sdpa_kernel_name("cuda", 0, torch_module=fake_cuda) == "cuda-sdpa"
    assert rocm_sdpa_kernel_name("mps", None) == "mps-sdpa"

    # Worker between-job flush calls torch.cuda.empty_cache() when torch is loaded and CUDA available.
    flushed = []
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: flushed.append(True))
    server._flush_cuda_cache_if_loaded()
    assert flushed == [True]
