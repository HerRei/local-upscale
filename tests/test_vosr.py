"""Tests for the native VOSR photo bundle. No checkpoints are downloaded."""

from pathlib import Path

import pytest

from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID, ModelDetail
from localsr.core.vosr_sr import runtime_issue as vosr_runtime_issue
from localsr.worker.server import _engine_features

_VOSR_ISSUE = vosr_runtime_issue()
_NEEDS_VOSR_RUNTIME = pytest.mark.skipif(_VOSR_ISSUE is not None, reason=_VOSR_ISSUE or "")

MODEL_ID = "vosr_2"
GIB = 1024**3
ROOT = Path(__file__).resolve().parents[1]
REVISION = "f24b3061b7f350b81e1907bdcfc27f71fb4ff3f3"
FILES = {
    "transformer": (5576385424, "bdcaa81e4c675b6074de643e27daafe73eb8125d4d0264d1bf30a004e9644b71"),
    "vae": (178418892, "1dd2c67f3f29734d48709513ed181d4f351966d76ba95f77a5cff8e1daf547fa"),
    "encoder": (1217586395, "d5383ea8f4877b2472eb973e0fd72d557c7da5d3611bd527ceeb1d7162cbf428"),
}


def test_catalog_pins_all_three_licensed_components():
    model = PHOTO_CATALOG_BY_ID.get(MODEL_ID)
    assert model is not None
    assert model.engine_kind == "vosr"
    assert model.name.endswith(" — Labs")
    assert model.detail is ModelDetail.GENERATIVE and model.scales == (2, 4)
    assert model.gpu_only and model.min_vram_gb == 4 and model.min_unified_memory_gb == 16
    assert model.peak_vram_bytes == int(4.9 * GIB)
    assert model.peak_memory_bytes == 8 * GIB
    assert {f.role: (f.size_bytes, f.sha256) for f in model.files} == FILES
    assert all(f"/resolve/{REVISION}/" in f.download_url for f in model.files)
    assert {part.part: part.license_name for part in model.licenses} == dict.fromkeys(
        FILES, "Apache-2.0"
    )
    for notice in ("THIRD_PARTY_NOTICES.md", "docs/model-licenses.md"):
        content = (ROOT / notice).read_text(encoding="utf-8")
        assert REVISION in content
        assert all(digest in content for _, digest in FILES.values())


def test_worker_advertises_vosr():
    assert ("image_vosr" in _engine_features()) is (vosr_runtime_issue() is None)


@pytest.mark.parametrize(
    ("free", "name", "tile", "need"),
    [
        (16, "resident", 512, 5.15),
        (8, "resident", 512, 5.15),
        (7.2, "resident", 512, 5.15),
        (6, "resident", 512, 5.15),
        (5.4, "resident", 512, 5.15),
        (4, "staged", 512, 3.90),
        (3.5, "streamed", 512, 1.60),
        (3, "streamed", 512, 1.60),
        (2, "streamed", 512, 1.60),
        (1.5, "compact", 256, 1.30),
    ],
)
def test_admission_chooses_fastest_fitting_plan(free, name, tile, need):
    from localsr.core.vosr_sr import choose_plan

    plan = choose_plan("cuda:0", int(free * GIB), 10 * GIB, backend="cuda")
    assert (plan.name, plan.vae_tile, plan.need_bytes) == (name, tile, int(need * GIB))
    assert plan.lossless is (name != "compact")


def test_cuda_budgets_cover_measured_t4_peaks_with_margin(monkeypatch):
    import torch

    from localsr.core.vosr_sr import backend_for, choose_plan, plan_ladder

    # Measured Kaggle Tesla T4 (sm_75, torch 2.13.0+cu130, real weights) 4096^2 peaks.
    measured_t4_4096_gib = {
        "resident": (3.782, 4.256),
        "staged": (2.934, 3.137),
        "streamed": (0.870, 1.133),
        "compact": (0.850, 0.873),
    }
    monkeypatch.setattr(torch.version, "hip", None)
    assert backend_for("cuda:0") == "cuda"
    ladder = plan_ladder(backend="cuda")
    assert [plan.name for plan in ladder] == ["resident", "staged", "streamed", "compact"]
    needs = [plan.need_bytes for plan in ladder]
    assert needs == sorted(needs, reverse=True) and len(set(needs)) == len(needs)
    assert [plan.lossless for plan in ladder] == [True, True, True, False]
    for plan in ladder:
        alloc, reserved = measured_t4_4096_gib[plan.name]
        need_gib = plan.need_bytes / GIB
        assert need_gib >= reserved * 1.15 + 0.25 - 1e-6
        assert need_gib > alloc
        assert need_gib < reserved * 1.60 + 0.30
    # At 3.0 GiB cap on CUDA, bit-exact streamed fits easily; never drop to lossy compact.
    chosen_3gib = choose_plan("cuda:0", 3 * GIB, 10 * GIB)
    assert chosen_3gib.name == "streamed" and chosen_3gib.lossless and chosen_3gib.vae_tile == 512


def test_rocm_and_mps_ladders_use_their_own_measured_budgets(monkeypatch):
    import torch

    from localsr.core.vosr_sr import VosrRefused, backend_for, choose_plan, plan_ladder

    mps_ladder = {plan.name: plan.need_bytes for plan in plan_ladder(backend="mps")}
    assert mps_ladder == {
        "resident": 6 * GIB,
        "staged": 4 * GIB,
        "streamed": int(3.25 * GIB),
        "compact": int(2.90 * GIB),
        "mapped": int(3.2 * GIB) + 80 * 4096**2,
        "mapped_compact": 4 * GIB,
    }
    assert backend_for("mps") == "mps"

    rocm_ladder = {plan.name: plan.need_bytes for plan in plan_ladder(backend="rocm")}
    assert rocm_ladder == {
        "resident": 6 * GIB,
        "staged": 4 * GIB,
        "streamed": int(2.50 * GIB),
        "compact": 2 * GIB,
    }
    monkeypatch.setattr(torch.version, "hip", "6.4")
    assert backend_for("cuda:0") == "rocm"
    assert choose_plan("cuda:0", 6 * GIB, 10 * GIB).name == "resident"
    assert choose_plan("cuda:0", 4 * GIB, 10 * GIB).name == "staged"
    assert choose_plan("cuda:0", int(3.5 * GIB), 10 * GIB).name == "streamed"
    assert choose_plan("cuda:0", 3 * GIB, 10 * GIB).name == "streamed"
    assert choose_plan("cuda:0", 2 * GIB, 10 * GIB).name == "compact"
    with pytest.raises(VosrRefused, match=r"at least 2\.00 GiB of free graphics memory.*1\.50 GiB"):
        choose_plan("cuda:0", int(1.5 * GIB), 10 * GIB)


def test_choose_plan_prefers_lossless_over_lossy_when_both_fit(monkeypatch):
    from localsr.core import vosr_sr

    lossy_first = (
        vosr_sr.Plan("compact", 256, int(1.30 * GIB)),
        vosr_sr.Plan("streamed", 512, int(1.60 * GIB)),
    )
    monkeypatch.setattr(vosr_sr, "plan_ladder", lambda **kw: lossy_first)
    picked = vosr_sr.choose_plan("cuda:0", 3 * GIB, 10 * GIB, backend="cuda")
    assert picked.name == "streamed" and picked.lossless
    fallback = vosr_sr.choose_plan("cuda:0", int(1.5 * GIB), 10 * GIB, backend="cuda")
    assert fallback.name == "compact" and not fallback.lossless


def test_admission_names_refusals():
    from localsr.core.vosr_sr import VosrRefused, choose_plan

    mps_plan = choose_plan("mps", 10 * GIB, 10 * GIB, total_ram=16 * GIB)
    assert not mps_plan.offload and mps_plan.vae_tile == 512
    with pytest.raises(VosrRefused, match=r"at least 1\.30 GiB of free graphics memory.*1\.00 GiB"):
        choose_plan("cuda:0", 1 * GIB, 10 * GIB, backend="cuda")
    with pytest.raises(VosrRefused, match="available system memory"):
        choose_plan("cuda:0", 4 * GIB, 7 * GIB, backend="cuda")
    with pytest.raises(VosrRefused, match="too slow on the CPU"):
        choose_plan("cpu", None, 32 * GIB)
    with pytest.raises(VosrRefused, match="at least 16 GB of memory"):
        choose_plan("mps", 5 * GIB, 5 * GIB, total_ram=8 * GIB)
    with pytest.raises(
        VosrRefused, match=r"free memory on this Mac.*2\.5 GB is free now\. Use Faithful\."
    ):
        choose_plan("mps", int(2.5 * GIB), 10 * GIB, total_ram=16 * GIB)


def test_admission_accounts_for_output_and_preserves_requested_whole_vae():
    from localsr.core.vosr_sr import VosrRefused, choose_plan

    assert (
        choose_plan(
            "cuda:0", int(3.5 * GIB), 12 * GIB, output_shape=(4096, 4096), backend="cuda"
        ).name
        == "streamed"
    )
    tight_4096 = choose_plan(
        "cuda:0", int(1.30 * GIB), 12 * GIB, output_shape=(4096, 4096), backend="cuda"
    )
    assert tight_4096.name == "compact"
    with pytest.raises(VosrRefused, match=r"needs at least .* GiB.*free graphics memory"):
        choose_plan("cuda:0", int(1.30 * GIB), 12 * GIB, output_shape=(8192, 8192), backend="cuda")
    with pytest.raises(VosrRefused, match=r"needs at least .* GiB.*free graphics memory"):
        choose_plan("cuda:0", int(3.5 * GIB), 12 * GIB, vae_tile=0, backend="cuda")


def test_mps_admission_accounts_for_shared_host_and_device_memory():
    from localsr.core.vosr_sr import choose_plan

    plan = choose_plan(
        "mps", int(3.5 * GIB), int(6.5 * GIB), total_ram=16 * GIB, output_shape=(512, 512)
    )
    assert plan.name == "streamed" and plan.vae_tile == 512


def test_dit_tile_size_is_capped():
    from localsr.image_models.vosr.tiling import latent_tiles

    plan = latent_tiles(128, 128, 1024)
    assert plan.edge == 64
    assert plan.overlap == 8
    assert plan.tops == plan.lefts == (0, 56, 64)


def test_streamed_safetensors_matches_reference(tmp_path):
    import torch
    from safetensors.torch import load_file, save_file

    from localsr.image_models.vosr.weights import load_safetensors

    original = torch.nn.Sequential(torch.nn.Linear(8, 12), torch.nn.Linear(12, 3))
    path = tmp_path / "small.safetensors"
    save_file(original.state_dict(), str(path))
    expected = load_file(str(path))
    with torch.device("meta"):
        loaded = torch.nn.Sequential(torch.nn.Linear(8, 12), torch.nn.Linear(12, 3))
    load_safetensors(loaded, path, torch.device("cpu"), torch.bfloat16)
    for name, value in loaded.state_dict().items():
        assert value.dtype == torch.bfloat16
        assert torch.equal(value, expected[name].bfloat16())


def test_gaussian_tiles_match_upstream_latent_blend():
    import torch

    from localsr.image_models.vosr.tiling import latent_tiles, tiled_map

    whole = torch.arange(16 * 32, dtype=torch.float32).reshape(1, 1, 16, 32)
    plan = latent_tiles(16, 32, 128)
    y = torch.arange(16, dtype=torch.float32)
    weights = torch.exp(-(((y - 7.5) / 16) ** 2) / 0.02)
    gaussian = weights[:, None] * weights[None, :]
    expected = torch.zeros_like(whole)
    count = torch.zeros_like(whole)

    def prediction(top, left):
        return whole[:, :, top : top + 16, left : left + 16] + (1 + left)

    # VOSR's tiled_latent_inference uses its own Gaussian contribution and divides once,
    # after traversing every tile. The predictions deliberately disagree in the overlap.
    for left in (0, 8, 16):
        expected[:, :, :, left : left + 16] += prediction(0, left) * gaussian
        count[:, :, :, left : left + 16] += gaussian
    assert torch.equal(tiled_map(plan, 1, whole.shape, whole.device, prediction), expected / count)


def tiny_vosr(vae_tile: int = 32, **settings):
    import torch

    from localsr.image_models.vosr.dino import DinoVisionTransformer
    from localsr.image_models.vosr.dit import LightningDiT
    from localsr.image_models.vosr.engine import Vosr
    from localsr.image_models.vosr.vae import QwenVAE

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(18)
        dit = LightningDiT(dim=16, heads=2, depth=3, vision_dim=16, channels=2, train_side=2)
        dino = DinoVisionTransformer(img_size=28, embed_dim=16, depth=1, num_heads=2)
        vae = QwenVAE(base=4, channels=2, blocks=1)
    return Vosr(
        dit,
        dino,
        vae,
        torch.device("cpu"),
        torch.float32,
        vae_tile=vae_tile,
        vision_size=28,
        mean=(0, 0),
        std=(1, 1),
        **settings,
    ).eval()


@pytest.fixture
def photo():
    import torch

    previous = torch.get_num_threads()
    torch.set_num_threads(1)
    try:
        yield torch.rand(3, 19, 28, generator=torch.Generator().manual_seed(12))
    finally:
        torch.set_num_threads(previous)


@_NEEDS_VOSR_RUNTIME
def test_tiny_pipeline_is_deterministic_with_vae_mode_pinned(photo):
    from hashlib import sha256

    pipeline = tiny_vosr(vae_tile=32)
    digests = []
    for _ in range(2):
        state = []
        pixels, grid = pipeline.run(
            photo, 2, seed=42, on_step=lambda *part, state=state: state.append(part)
        )
        assert pixels.shape == (3, 38, 56) and grid.count > 1
        digests.append(sha256(pixels.numpy().tobytes()).hexdigest())
        assert ("Decoding the photo", 0, 15) in state
    assert digests[0] == digests[1]


@_NEEDS_VOSR_RUNTIME
@pytest.mark.parametrize("settings", [{"offload": True}, {"stream_blocks": True}])
def test_stage_and_block_offload_preserve_tiny_output(photo, settings):
    import torch

    baseline, baseline_grid = tiny_vosr().run(photo, 2)
    pipeline = tiny_vosr(**settings)
    for _ in range(2):
        streamed, grid = pipeline.run(photo, 2)
        assert grid == baseline_grid
        assert torch.equal(streamed, baseline)


@_NEEDS_VOSR_RUNTIME
def test_chunked_attention_keeps_all_keys_and_query_rows():
    import torch
    from torch.nn.attention import SDPBackend, sdpa_kernel
    from torch.nn.functional import scaled_dot_product_attention

    from localsr.image_models.vosr.attention import query_chunked_attention

    rng = torch.Generator().manual_seed(13)
    q, k, v = (torch.randn(1, 2, size, 8, generator=rng) for size in (16, 24, 24))
    with sdpa_kernel(SDPBackend.MATH):
        expected = scaled_dot_product_attention(q, k, v)
        chunked = query_chunked_attention(q, k, v, rows=4)
        one_key_short = query_chunked_attention(q, k[..., :-1, :], v[..., :-1, :], rows=4)
    # A 4-row product may round differently from the 16-row one (Accelerate on macOS, 1.8e-7
    # here); the Linux CPU build matches bit for bit. One missing key moves the result far more.
    torch.testing.assert_close(chunked, expected, rtol=0, atol=1e-6)
    assert (one_key_short - expected).abs().max() > 1e-2


@_NEEDS_VOSR_RUNTIME
def test_cancel_during_dit(photo):
    import threading

    cancel = threading.Event()
    pipeline = tiny_vosr(vae_tile=32)

    def on_step(phase, done, total):
        if phase == "Upscaling with VOSR":
            cancel.set()

    with pytest.raises(InterruptedError, match="Cancelled during VOSR inference"):
        pipeline.run(photo, 2, cancel_event=cancel, on_step=on_step)


@_NEEDS_VOSR_RUNTIME
def test_run_configures_rocm_through_shared_helper(monkeypatch, tmp_path):
    import os
    from types import SimpleNamespace

    import torch

    from localsr.core import kandinsky_sr, rocm_env, vosr_sr
    from localsr.image_models.vosr import engine

    devices = []
    monkeypatch.setattr(
        rocm_env,
        "configure_rocm_env_for_device",
        lambda kind, index, *, torch_module: devices.append((kind, index, torch_module)),
    )
    monkeypatch.setattr(torch.version, "hip", "6.4")
    monkeypatch.setattr(rocm_env, "rocm_gfx_arch", lambda *a, **kw: "gfx906")
    monkeypatch.setattr(rocm_env, "rocm_sdpa_kernel_name", lambda *a, **kw: "rocm-math (gfx906)")
    monkeypatch.setenv("TORCHDYNAMO_DISABLE", "0")
    monkeypatch.delenv("TORCHDYNAMO_DISABLE")
    monkeypatch.setattr(kandinsky_sr, "memory_reading", lambda *a, **kw: (6 * GIB, "test GPU"))
    loaded = []

    def load_bundle(paths, device, dtype, **settings):
        loaded.append((device, dtype, settings["math_sdpa"]))
        return object()

    monkeypatch.setattr(engine, "load_bundle", load_bundle)
    cache = SimpleNamespace(
        release_gpu_memory_limit=lambda device: None,
        loaded_entry=lambda key: None,
        keep_loaded=lambda *entry: None,
    )
    vosr_sr.load(cache, PHOTO_CATALOG_BY_ID[MODEL_ID], tmp_path, "cuda:1", 2048, 2048)
    assert loaded == [(torch.device("cuda:1"), torch.float16, True)]
    assert devices == [("cuda", 1, torch)]
    assert os.environ["TORCHDYNAMO_DISABLE"] == "1"


@_NEEDS_VOSR_RUNTIME
def test_load_admits_16gb_mps_with_tiled_vae(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import psutil
    import torch

    from localsr.core import kandinsky_sr, vosr_sr
    from localsr.image_models.vosr import engine

    monkeypatch.setattr(kandinsky_sr, "memory_reading", lambda *a, **kw: (10 * GIB, "test MPS"))
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=16 * GIB, available=10 * GIB),
    )
    monkeypatch.setattr(vosr_sr, "_mps_supports_bf16", lambda device: True)
    loaded = []

    def load_bundle(paths, device, dtype, **settings):
        loaded.append((device, dtype, settings["vae_tile"], settings["offload"]))
        return object()

    monkeypatch.setattr(engine, "load_bundle", load_bundle)
    cache = SimpleNamespace(
        release_gpu_memory_limit=lambda device: None,
        loaded_entry=lambda key: None,
        keep_loaded=lambda *entry: None,
    )
    vosr_sr.load(cache, PHOTO_CATALOG_BY_ID[MODEL_ID], tmp_path, "mps", 2048, 2048)
    assert loaded == [(torch.device("mps"), torch.bfloat16, 512, False)]


@_NEEDS_VOSR_RUNTIME
def test_worker_job_resolves_vosr_and_emits_preview_tiles(tmp_path, monkeypatch, photo):
    from PIL import Image
    from test_kandinsky_sr import job_data, make_runner

    from localsr.core import kandinsky_sr, vosr_sr
    from localsr.protocol.messages import JobCompleted, TileUpdate
    from localsr.worker.image_batch import batch_settings
    from localsr.worker.request_validation import validate_image_job

    pipeline = tiny_vosr(vae_tile=32)
    source = tmp_path / "input.png"
    Image.fromarray(photo.mul(255).byte().permute(1, 2, 0).numpy()).save(source)
    data = job_data(tmp_path, source, scale=4, model_id=MODEL_ID)
    runner, messages, _ = make_runner(monkeypatch, tmp_path, pipeline)
    monkeypatch.setattr(kandinsky_sr, "verify_bundle", lambda model, supplied, **kw: Path(supplied))
    monkeypatch.setattr(vosr_sr, "load", lambda *a, **kw: pipeline)
    validate_image_job(data)
    assert batch_settings({**data, "device": "mps"}) is None
    runner.run("vosr", data)

    assert any(isinstance(message, JobCompleted) for message in messages)
    with Image.open(data["output_path"]) as result:
        assert result.size == (112, 76)
    tiles = [
        message
        for message in messages
        if isinstance(message, TileUpdate) and message.phase == "completed"
    ]
    assert [m.completed_tiles for m in tiles] == list(range(1, tiles[0].total_tiles + 1))


def test_streaming_loader_stays_below_raw_checkpoint_rss(tmp_path):
    import json
    import os
    import struct
    import subprocess
    import sys

    count, edge = 8, 2048
    bytes_per_tensor = edge * edge * 4
    header = {
        f"{i}.weight": {
            "dtype": "F32",
            "shape": [edge, edge],
            "data_offsets": [i * bytes_per_tensor, (i + 1) * bytes_per_tensor],
        }
        for i in range(count)
    }
    raw = json.dumps(header).encode()
    raw = raw.ljust(-(-len(raw) // 8) * 8)
    path = tmp_path / "rss.safetensors"
    with path.open("wb") as file:
        file.write(struct.pack("<Q", len(raw)))
        file.write(raw)
        file.truncate(file.tell() + count * bytes_per_tensor)
    program = """
import resource, sys
from pathlib import Path
import localsr, torch
from localsr.image_models.vosr.weights import load_safetensors
assert Path(localsr.__file__).resolve().is_relative_to(Path.cwd() / 'src')
torch.set_num_threads(1)
def rss():
    n = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return n if sys.platform == 'darwin' else n * 1024
with torch.device('meta'):
    network = torch.nn.Sequential(*(torch.nn.Linear(2048, 2048, bias=False) for _ in range(8)))
before = rss()
load_safetensors(network, Path(sys.argv[1]), torch.device('cpu'), torch.bfloat16)
print(rss() - before)
"""
    if sys.platform == "win32":
        # Windows reports the peak working set through psutil rather than resource.
        program = program.replace("import resource, sys", "import psutil, sys").replace(
            "    n = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
            "    return n if sys.platform == 'darwin' else n * 1024",
            "    return psutil.Process().memory_info().peak_wset",
        )
    result = subprocess.run(
        [sys.executable, "-c", program, str(path)],
        cwd=ROOT,
        env=dict(os.environ, PYTHONPATH=str(ROOT / "src")),
        capture_output=True,
        check=True,
        text=True,
        timeout=45,
    )
    assert int(result.stdout) < 112 * 1024**2


def test_release_architectures_match_the_tensor_counts_in_the_pinned_headers():
    import torch

    from localsr.image_models.vosr.dino import DinoVisionTransformer
    from localsr.image_models.vosr.dit import LightningDiT
    from localsr.image_models.vosr.vae import QwenVAE

    with torch.device("meta"):
        dit = LightningDiT()
        vae = QwenVAE()
        encoder = DinoVisionTransformer()
    assert sum(t.numel() for t in dit.state_dict().values()) == (5576385424 - 86672) // 4
    assert sum(t.numel() for t in vae.state_dict().values()) == (178418892 - 20480) // 4
    assert len(encoder.blocks) == 18
    assert encoder.pos_embed.shape == (1, 1370, 1024)
