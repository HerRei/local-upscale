"""Tests for the Steppe 2.1 Recursive (AyVAE-2D) Labs photo bundles. No weights are downloaded."""

from __future__ import annotations

import json
from pathlib import Path
from threading import Event
from typing import Any

import numpy as np
import pytest
from PIL import Image

from localsr.core import kandinsky_sr, steppe_sr
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID, ModelDetail
from localsr.worker.server import _engine_features

_STEPPE_ISSUE = steppe_sr.runtime_issue()
_NEEDS_STEPPE_RUNTIME = pytest.mark.skipif(_STEPPE_ISSUE is not None, reason=_STEPPE_ISSUE or "")

GIB = 1024**3
ROOT = Path(__file__).resolve().parents[1]
AYVAE_REV = "7e98b5c01cb1a531032fcfabab90b5a4e44740fd"
STEPPE_REV = "e6ff1f3b1e3082cc58ebe798a9974a465b137fc0"
AYVAE_FILE = (
    "ayvae_2d.safetensors",
    363_890_612,
    "a11885cc512098dccb8320ca52ae1e77c26775cf0dfed03bc5d0c9a6de08c927",
)
TRANSFORMER_FILES = {
    "steppe_2_1_recursive_20m": (
        "steppe_ayvae_recursive_20M_1step.safetensors",
        40_582_800,
        "8794280ca6dfe788d76ada9c1fdaf0386199199b22b7be95d83eeeeb35aad47e",
        8,
        "Small",
    ),
    "steppe_2_1_recursive_100m": (
        "steppe_ayvae_recursive_100M_1step.safetensors",
        205_144_008,
        "4e29c6b974b3ad121a3ff4a9dfaeeeff27cfae0cbd25218654f080b620374e03",
        8,
        "Medium",
    ),
    "steppe_2_1_recursive_500m": (
        "steppe_ayvae_recursive_500M_1step.safetensors",
        1_005_438_248,
        "ff903012c9ff37b2bd5df817e070aa377e56099628e26e0887a22ff8806bf84c",
        16,
        "Large",
    ),
}


def test_catalog_pins_all_three_steppe_variants_and_shared_ayvae() -> None:
    for model_id, (filename, size_bytes, sha256, min_mac_gb, variant) in TRANSFORMER_FILES.items():
        model = PHOTO_CATALOG_BY_ID.get(model_id)
        assert model is not None
        assert steppe_sr.photo_model(model_id) is model
        assert model.family == "steppe_2_1"
        assert model.engine_kind == "steppe"
        assert model.variant == variant
        assert model.name.endswith(" — Labs")
        assert model.detail is ModelDetail.GENERATIVE
        assert model.scales == (2, 4)
        assert model.parameters == ()
        assert model.gpu_only and not model.quantized
        assert model.min_vram_gb == 4
        assert model.min_unified_memory_gb == min_mac_gb
        assert model.license_name == "MIT"
        assert model.author == "TensorForger"
        assert len(model.files) == 2

        tr_file, vae_file = model.files
        assert (tr_file.role, tr_file.filename, tr_file.size_bytes, tr_file.sha256) == (
            "transformer",
            filename,
            size_bytes,
            sha256,
        )
        assert f"/resolve/{STEPPE_REV}/" in tr_file.download_url
        assert (vae_file.role, vae_file.filename, vae_file.size_bytes, vae_file.sha256) == (
            "vae",
            *AYVAE_FILE,
        )
        assert f"/resolve/{AYVAE_REV}/" in vae_file.download_url
        assert {part.part: part.license_name for part in model.licenses} == {
            "transformer": "MIT",
            "vae": "MIT",
        }

    for doc in ("THIRD_PARTY_NOTICES.md", "docs/model-licenses.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert AYVAE_REV in text and STEPPE_REV in text
        assert AYVAE_FILE[2] in text
        assert "Copyright (c) 2025 Kandinsky Lab" in text
        for _, _, digest, _, _ in TRANSFORMER_FILES.values():
            assert digest in text

    vendor_dir = ROOT / "src" / "localsr" / "image_models" / "steppe"
    license_text = (vendor_dir / "LICENSE").read_text(encoding="utf-8")
    notice_text = (vendor_dir / "NOTICE").read_text(encoding="utf-8")
    assert "MIT License" in license_text and "Copyright (c) 2026 TensorForger" in license_text
    assert "Copyright (c) 2025 Kandinsky Lab" in license_text
    assert "Copyright (c) 2025 Kandinsky Lab" in notice_text
    assert "TensorForger" in notice_text and "KVAE-2D-3.0" in notice_text


def test_worker_advertises_steppe_feature() -> None:
    assert ("image_steppe" in _engine_features()) is (steppe_sr.runtime_issue() is None)


def test_factor_for_accepts_2x_3x_4x_and_refuses_1x_or_non_upscale() -> None:
    assert steppe_sr.factor_for("upscale", 2) == 2
    assert steppe_sr.factor_for("upscale", 3) == 4
    assert steppe_sr.factor_for("upscale", 4) == 4
    assert steppe_sr.factor_for("upscale", None) == 4
    with pytest.raises(steppe_sr.SteppeRefused):
        steppe_sr.factor_for("upscale", 1)
    with pytest.raises(steppe_sr.SteppeRefused):
        steppe_sr.factor_for("restore", 2)


@_NEEDS_STEPPE_RUNTIME
def test_ayvae_caps_and_offline_reference_path(tmp_path: Path) -> None:
    from localsr.image_models.steppe import ay_transformer, ayvae

    assert ayvae.MAX_INNER == 64
    assert ayvae.MAX_OUTER == 128
    assert ayvae.DEFAULT_COMPONENTS == ("encoder", "teacher")

    missing_tr = tmp_path / "steppe_ayvae_recursive_20M_1step.safetensors"
    missing_tr.write_bytes(b"stub")
    with pytest.raises(FileNotFoundError):
        ay_transformer.reference_path(missing_tr)

    local_vae = tmp_path / "ayvae_2d.safetensors"
    local_vae.write_bytes(b"stub")
    assert ay_transformer.reference_path(missing_tr) == str(local_vae)


@_NEEDS_STEPPE_RUNTIME
def test_admission_across_mps_cuda_rocm_and_cpu() -> None:
    # 8 GB Mac admits 20M and 100M, refuses 500M.
    p20_mac8 = steppe_sr.choose_plan(
        "mps",
        int(4.7 * GIB),
        int(5.6 * GIB),
        model_id=steppe_sr.MODEL_20M,
        total_ram=8 * GIB,
        backend="mps",
    )
    p100_mac8 = steppe_sr.choose_plan(
        "mps",
        int(4.7 * GIB),
        int(5.6 * GIB),
        model_id=steppe_sr.MODEL_100M,
        total_ram=8 * GIB,
        backend="mps",
    )
    assert p20_mac8.name == "resident" and p20_mac8.vae_tile == 512
    assert p100_mac8.name == "resident" and p100_mac8.vae_tile == 512
    with pytest.raises(steppe_sr.SteppeRefused, match="16 GB"):
        steppe_sr.choose_plan(
            "mps",
            int(4.7 * GIB),
            int(5.6 * GIB),
            model_id=steppe_sr.MODEL_500M,
            total_ram=8 * GIB,
            backend="mps",
        )

    # 16 GB Mac admits all 3.
    p500_mac16 = steppe_sr.choose_plan(
        "mps",
        int(9.5 * GIB),
        int(11.2 * GIB),
        model_id=steppe_sr.MODEL_500M,
        total_ram=16 * GIB,
        backend="mps",
    )
    assert p500_mac16.name == "resident"

    # 4 GB ROCm card: 20M & 100M fit compact (256 px tiles, resident weights), 500M uses offload.
    p20_rocm4 = steppe_sr.choose_plan(
        "cuda:0",
        int(3.5 * GIB),
        int(5.6 * GIB),
        model_id=steppe_sr.MODEL_20M,
        total_vram=int(3.92 * GIB),
        backend="rocm",
    )
    p500_rocm4 = steppe_sr.choose_plan(
        "cuda:0",
        int(3.5 * GIB),
        int(5.6 * GIB),
        model_id=steppe_sr.MODEL_500M,
        total_vram=int(3.92 * GIB),
        backend="rocm",
    )
    assert p20_rocm4.name == "compact" and p20_rocm4.vae_tile == 256 and not p20_rocm4.offload
    assert p500_rocm4.name == "offload" and p500_rocm4.vae_tile == 256 and p500_rocm4.offload

    # 500M offload on 4 GB ROCm refuses when host RAM < 4 GiB.
    with pytest.raises(steppe_sr.SteppeRefused, match="system memory"):
        steppe_sr.choose_plan(
            "cuda:0",
            int(3.5 * GIB),
            int(2.5 * GIB),
            model_id=steppe_sr.MODEL_500M,
            total_vram=4 * GIB,
            backend="rocm",
        )

    # Oversized (> 4096^2) resident discrete-GPU run also refuses when host RAM cannot hold CPU buffers.
    with pytest.raises(steppe_sr.SteppeRefused, match="system memory"):
        steppe_sr.choose_plan(
            "cuda:0",
            16 * GIB,
            int(1.5 * GIB),
            model_id=steppe_sr.MODEL_20M,
            total_vram=24 * GIB,
            output_shape=(16384, 16384),
            backend="cuda",
        )

    # < 4 GB GPU refuses even when free VRAM exceeds compact/offload floor.
    with pytest.raises(steppe_sr.SteppeRefused, match="at least 4 GB"):
        steppe_sr.choose_plan(
            "cuda:0",
            int(2.5 * GIB),
            8 * GIB,
            model_id=steppe_sr.MODEL_20M,
            total_vram=3 * GIB,
            backend="cuda",
        )

    # CPU and unsupported devices are refused.
    with pytest.raises(steppe_sr.SteppeRefused, match="CPU"):
        steppe_sr.choose_plan("cpu", 16 * GIB, 16 * GIB, model_id=steppe_sr.MODEL_20M)
    with pytest.raises(steppe_sr.SteppeRefused, match="Apple, NVIDIA and AMD"):
        steppe_sr.choose_plan("directml:0", 8 * GIB, 16 * GIB, model_id=steppe_sr.MODEL_20M)

    # preview_photo_plans reports matching verdicts on an 8 GB Mac and on CPU.
    previews_mac8 = {
        item["model_id"]: item
        for item in kandinsky_sr.preview_photo_plans(
            "mps",
            model_ids=steppe_sr.MODEL_IDS,
            total_ram=8 * GIB,
            ram_free=int(5.6 * GIB),
            device_total=int(5.33 * GIB),
            device_free=int(4.7 * GIB),
        )
    }
    assert previews_mac8[steppe_sr.MODEL_20M]["admitted"] is True
    assert previews_mac8[steppe_sr.MODEL_100M]["admitted"] is True
    assert previews_mac8[steppe_sr.MODEL_500M]["admitted"] is False
    assert previews_mac8[steppe_sr.MODEL_500M]["reason_code"] == "installed_mac_too_small"

    previews_cpu = {
        item["model_id"]: item
        for item in kandinsky_sr.preview_photo_plans(
            "cpu",
            model_ids=steppe_sr.MODEL_IDS,
            total_ram=16 * GIB,
            ram_free=12 * GIB,
        )
    }
    assert all(
        not entry["admitted"] and entry["reason_code"] == "unsupported_cpu"
        for entry in previews_cpu.values()
    )


class _FakeEngine:
    def __init__(self) -> None:
        self._entries: dict[str, tuple[Any, Any, Any, str]] = {}

    def release_gpu_memory_limit(self, _target: Any) -> None:
        return None

    def loaded_entry(self, key: str) -> tuple[Any, Any, Any] | None:
        found = self._entries.get(key)
        return found[:3] if found is not None else None

    def keep_loaded(self, key: str, model: Any, device: Any, dtype: Any, backend: str) -> None:
        self._entries[key] = (model, device, dtype, backend)

    def release_model(self, key: str | None = None) -> None:
        if key is None:
            self._entries.clear()
        else:
            self._entries.pop(key, None)


def _write_tiny_steppe_bundle(directory: Path) -> dict[str, Path]:
    """Create tiny valid AyVAE-2D and Steppe Recursive 20M/100M/500M Safetensors checkpoints."""
    import torch
    from safetensors.torch import save_file

    from localsr.image_models.steppe.ay_transformer import SteppeAyTransformer
    from localsr.image_models.steppe.ayvae import AyVAEEncoder, TeacherDecoder
    from localsr.image_models.steppe.model import ModelInfo, make_release_metadata

    directory.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(0)

    enc = AyVAEEncoder().to(torch.bfloat16)
    dec = TeacherDecoder().to(torch.bfloat16)
    vae_tensors: dict[str, torch.Tensor] = {}
    for k, v in enc.state_dict().items():
        vae_tensors[f"encoder.{k}"] = v.contiguous()
    for k, v in dec.state_dict().items():
        vae_tensors[f"decoder.teacher.{k}"] = v.contiguous()
    vae_meta = {
        "ayvae": json.dumps(
            {
                "format": "ayvae",
                "version": "1",
                "latent_format": "ayvae_v1",
                "rgb_center": [0.0] * 32,
                "rgb_scale": [1.0] * 32,
                "alpha_scale": [1.0] * 16,
            }
        )
    }
    vae_path = directory / "ayvae_2d.safetensors"
    save_file(vae_tensors, str(vae_path), metadata=vae_meta)

    paths: dict[str, Path] = {"vae": vae_path}
    widths = {
        steppe_sr.MODEL_20M: 32,
        steppe_sr.MODEL_100M: 64,
        steppe_sr.MODEL_500M: 96,
    }
    for model_id, width in widths.items():
        catalog_entry = PHOTO_CATALOG_BY_ID[model_id]
        tr_filename = next(f.filename for f in catalog_entry.files if f.role == "transformer")
        info = ModelInfo(
            name=model_id,
            latent_space="ayvae_v1",
            kind="single_step",
            version="1.0",
            config={
                "width": width,
                "depth": 2,
                "head_dim": 32,
                "mlp_hidden": width * 2,
                "condition_dim": 64,
                "source_encoder_width": 32,
                "source_encoder_blocks": 1,
                "residual_std": [0.05] * 48,
            },
        )
        net = SteppeAyTransformer(info).to(torch.bfloat16)
        net.stats.float()
        with torch.no_grad():
            net.stats.center.zero_()
            net.stats.scale.fill_(1.0)
            net.stats.residual.fill_(0.05)
            net.stats.rgb_center.zero_()
            net.stats.rgb_scale.fill_(1.0)
        tr_tensors = {k: v.contiguous() for k, v in net.state_dict().items()}
        tr_meta = make_release_metadata(info, model_id, "Tiny synthetic Steppe test checkpoint")
        tr_path = directory / tr_filename
        save_file(tr_tensors, str(tr_path), metadata=tr_meta)
        paths[model_id] = tr_path
    return paths


@_NEEDS_STEPPE_RUNTIME
def test_distinct_cache_keys_when_switching_variants_in_shared_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import torch

    bundle_dir = tmp_path / "steppe_2_1"
    _write_tiny_steppe_bundle(bundle_dir)
    engine = _FakeEngine()

    monkeypatch.setattr(
        kandinsky_sr,
        "_store",
        lambda: type("S", (), {"bundle_dir_for": lambda _s, _m: bundle_dir})(),
    )
    device_str = "mps" if torch.backends.mps.is_available() else "cuda:0"
    monkeypatch.setattr(kandinsky_sr, "memory_reading", lambda *_a, **_k: (8 * GIB, "mock"))
    if device_str == "cuda:0" and not torch.cuda.is_available():
        import localsr.image_models.steppe.engine as steppe_engine

        real_load_bundle = steppe_engine.load_bundle
        monkeypatch.setattr(
            steppe_engine,
            "load_bundle",
            lambda paths, _dev, dtype, **kw: real_load_bundle(
                paths, torch.device("cpu"), dtype, **kw
            ),
        )
        monkeypatch.setattr(steppe_sr, "configure_device", lambda _t: (torch.float32, False))
        monkeypatch.setattr(kandinsky_sr, "empty_device_cache", lambda *_a, **_k: None)

    loaded_widths: list[int] = []
    for model_id in steppe_sr.MODEL_IDS:
        model = PHOTO_CATALOG_BY_ID[model_id]
        pipe = steppe_sr.load(engine, model, bundle_dir, device_str, 512, 512)
        expected_key = steppe_sr.cache_key(bundle_dir, model_id)
        assert list(engine._entries.keys()) == [expected_key]
        loaded_widths.append(pipe.transformer.config.width)

        # _cached_photo_held must only credit held bytes to the matching variant, never a sibling!
        if device_str == "mps":
            own_dev, own_host = kandinsky_sr._cached_photo_held(engine, model, device_str)
            assert (own_host if pipe.offload else own_dev) > 0
            for other_id in steppe_sr.MODEL_IDS:
                if other_id != model_id:
                    other_dev, other_host = kandinsky_sr._cached_photo_held(
                        engine, PHOTO_CATALOG_BY_ID[other_id], device_str
                    )
                    assert (other_dev, other_host) == (0, 0)

    assert loaded_widths == [32, 64, 96]


@_NEEDS_STEPPE_RUNTIME
def test_end_to_end_load_bundle_and_run_into_rgb_rgba_8bit_16bit_offload_tiling_and_cancel(
    tmp_path: Path,
) -> None:
    import torch

    from localsr.image_models.steppe.engine import load_bundle

    bundle_dir = tmp_path / "steppe_2_1"
    written = _write_tiny_steppe_bundle(bundle_dir)
    paths = {"vae": written["vae"], "transformer": written[steppe_sr.MODEL_20M]}
    dev = torch.device("cpu")

    resident_pipe = load_bundle(
        paths,
        dev,
        torch.float32,
        vae_tile=256,
        vae_budget_bytes=512 * 1024**2,
        offload=False,
        math_sdpa=True,
    )
    offload_pipe = load_bundle(
        paths,
        dev,
        torch.float32,
        vae_tile=256,
        vae_budget_bytes=512 * 1024**2,
        offload=True,
        math_sdpa=True,
    )

    torch.manual_seed(7)
    rgb = torch.rand(3, 36, 28, dtype=torch.float32)

    # 1. Opaque RGB at 2x (8-bit) and 4x (16-bit), comparing resident vs offload.
    target_2x = np.zeros((3, 72, 56), dtype=np.uint8)
    target_2x_off = np.zeros((3, 72, 56), dtype=np.uint8)
    started_events: list[tuple[int, int]] = []
    done_events: list[tuple[int, int, tuple[int, int, int]]] = []

    count_res, alpha_none = steppe_sr.run_into(
        resident_pipe,
        rgb,
        2,
        target_2x,
        on_tile_started=lambda idx, tot: started_events.append((idx, tot)),
        on_tile_done=lambda _box, shown, idx, tot: done_events.append((idx, tot, shown.shape)),
    )
    count_off, alpha_none_off = steppe_sr.run_into(
        offload_pipe,
        rgb,
        2,
        target_2x_off,
        on_tile_started=lambda _i, _t: None,
        on_tile_done=lambda _b, _s, _i, _t: None,
    )
    assert alpha_none is None and alpha_none_off is None
    assert count_res == count_off and count_res >= 1
    assert len(started_events) == count_res and len(done_events) == count_res
    assert np.array_equal(target_2x, target_2x_off)

    target_4x_16 = np.zeros((3, 144, 112), dtype=np.uint16)
    count_4x, alpha_4x_none = steppe_sr.run_into(
        resident_pipe,
        rgb,
        4,
        target_4x_16,
        bit_depth=16,
        on_tile_started=lambda _i, _t: None,
        on_tile_done=lambda _b, _s, _i, _t: None,
    )
    assert alpha_4x_none is None and count_4x >= 1
    assert target_4x_16.max() > 255

    # 2. Transparent straight RGBA at 2x (8-bit "L") and 4x (16-bit uint16) + oversized latent tiling.
    rng = np.random.default_rng(11)
    alpha8 = Image.fromarray(rng.integers(0, 256, size=(36, 28), dtype=np.uint8), mode="L")
    alpha16 = Image.fromarray(rng.integers(0, 65536, size=(36, 28), dtype=np.uint16))

    rgba_target_2x = np.zeros((3, 72, 56), dtype=np.uint8)
    _, out_alpha_2x = steppe_sr.run_into(
        resident_pipe,
        rgb,
        2,
        rgba_target_2x,
        alpha_image=alpha8,
        bit_depth=8,
        on_tile_started=lambda _i, _t: None,
        on_tile_done=lambda _b, _s, _i, _t: None,
    )
    assert isinstance(out_alpha_2x, Image.Image)
    assert out_alpha_2x.mode == "L" and out_alpha_2x.size == (56, 72)

    rgba_target_4x_16 = np.zeros((3, 144, 112), dtype=np.uint16)
    _, out_alpha_4x_16 = steppe_sr.run_into(
        offload_pipe,
        rgb,
        4,
        rgba_target_4x_16,
        alpha_image=alpha16,
        bit_depth=16,
        max_target_cells=16,  # Force 8-cell-aligned overlapping latent tiling on 18x14 -> 36x28 grid
        on_tile_started=lambda _i, _t: None,
        on_tile_done=lambda _b, _s, _i, _t: None,
    )
    assert isinstance(out_alpha_4x_16, Image.Image)
    assert out_alpha_4x_16.size == (112, 144)
    assert np.asarray(out_alpha_4x_16).dtype == np.uint16

    # 3. Cancellation mid-run raises InterruptedError with partial progress attributes.
    cancel = Event()
    cancel_target = np.zeros((3, 144, 112), dtype=np.uint8)

    def _cancel_on_first_decode_tile(index: int, _total: int) -> None:
        if index >= 1:
            cancel.set()

    # Force multi-tile decode (144x112 px with 64 px inner tile -> 3x2 = 6 decode tiles) so tile 2 cancels.
    small_tile_pipe = load_bundle(
        paths,
        dev,
        torch.float32,
        vae_tile=64,
        vae_budget_bytes=256 * 1024**2,
        offload=False,
        math_sdpa=False,
    )
    with pytest.raises(InterruptedError) as exc_info:
        steppe_sr.run_into(
            small_tile_pipe,
            rgb,
            4,
            cancel_target,
            alpha_image=alpha8,
            on_tile_started=_cancel_on_first_decode_tile,
            on_tile_done=lambda _b, _s, _i, _t: None,
            cancel_event=cancel,
        )
    assert hasattr(exc_info.value, "finished")
    assert hasattr(exc_info.value, "total")
    assert hasattr(exc_info.value, "partial_alpha")
    assert exc_info.value.partial_alpha.shape == (144, 112)
    assert exc_info.value.total > 1

    # 4. stage_backend_of resolves Steppe's shared-folder variant cache key.
    from localsr.core.pipeline import PipelineStage
    from localsr.worker.image_job import stage_backend_of

    class _BackendEngine:
        def backend_of(self, path: str) -> tuple[str, str] | None:
            if path == steppe_sr.cache_key(bundle_dir.resolve(), steppe_sr.MODEL_100M):
                return ("steppe-cuda", "bfloat16")
            return None

    stage = PipelineStage(
        kind="upscale",
        step_id="upscale",
        model_id=steppe_sr.MODEL_100M,
        model_path=str(bundle_dir),
    )
    assert stage_backend_of(_BackendEngine(), stage) == ("steppe-cuda", "bfloat16")

    # 5. held_device_bytes accounts for both transformer AND AyVAE weights.
    total_held = kandinsky_sr.held_device_bytes(small_tile_pipe, dev)
    transformer_only = kandinsky_sr.held_device_bytes(small_tile_pipe.transformer, dev)
    vae_only = sum(
        kandinsky_sr.held_device_bytes(comp, dev)
        for comp in small_tile_pipe.vae.components.values()
    )
    assert vae_only > 0
    assert total_held == transformer_only + vae_only

    # 6. Discrete-GPU resident admission enforces a 1 GiB free host-RAM floor even at <= 4096^2.
    with pytest.raises(steppe_sr.SteppeRefused, match="available system memory"):
        steppe_sr.choose_plan(
            "cuda",
            8 * steppe_sr.GIB,
            16 * 1024**2,
            model_id=steppe_sr.MODEL_20M,
            output_shape=(2048, 2048),
            backend="cuda",
        )
    starved_preview = kandinsky_sr.preview_photo_plans(
        "cuda:0",
        model_ids=(steppe_sr.MODEL_20M,),
        total_ram=16 * steppe_sr.GIB,
        ram_free=16 * 1024**2,
        device_total=8 * steppe_sr.GIB,
        device_free=8 * steppe_sr.GIB,
        output_shape=(2048, 2048),
    )[0]
    assert starved_preview["admitted"] is False
    assert starved_preview["reason_code"] == "host_shortage"

    # 7. Overlapping transformer tiles never exceed max_target_cells including halos across
    # small and production limits and non-multiple-of-4 latent edges.
    from localsr.image_models.steppe.engine import _source_tile_spans, _tile_grid

    for max_cells in (16, 24, 32, 64, 512):
        src_core, src_halo = _tile_grid(max_cells)
        for length in (14, 18, 37, 257, 288, 375):
            spans = _source_tile_spans(length, src_core, src_halo)
            assert spans[0][0] == 0 and spans[-1][1] == length
            for s0, s1 in spans:
                assert (s1 - s0) * 2 <= max_cells

    # 8. _save_finished_part updates manager.alpha_channel so partial RGBA PNG saves keep
    # finished decoded opacity instead of falling back to input-resolution alpha.
    from types import SimpleNamespace

    from localsr.core.image_io import ImageManager
    from localsr.core.model_adapter import NormalizedModelInfo
    from localsr.core.output_writer import OutputWriter
    from localsr.core.partial_image import TilesStopped
    from localsr.worker.image_job import ImageJobRunner

    partial_dir = tmp_path / "partial_alpha"
    partial_dir.mkdir()
    src_rgba = np.zeros((16, 16, 4), dtype=np.uint8)
    src_rgba[:, :8, :3] = 200
    src_rgba[:, :8, 3] = 40
    src_path = partial_dir / "cutout.png"
    Image.fromarray(src_rgba, mode="RGBA").save(src_path)

    mgr = ImageManager()
    loaded = mgr.load(str(src_path))
    assert mgr.alpha_channel is not None and mgr.alpha_channel.size == (16, 16)

    writer = OutputWriter((3, 32, 32), dtype=np.uint8, temporary_directory=partial_dir)
    writer.get_array()[:] = 180
    partial_alpha_arr = np.zeros((32, 32), dtype=np.uint8)
    partial_alpha_arr[:16, :16] = 251  # Distinctive decoded opacity in finished tile (0,0,16,16)
    stopped = TilesStopped(writer, [(0, 0, 16, 16)], 4)
    stopped.info = NormalizedModelInfo(
        "Steppe 2.1", 2, 3, 3, True, False, 1, 1, steppe_sr.MODEL_20M, []
    )
    stopped.partial_alpha = partial_alpha_arr

    runner = ImageJobRunner(
        engine=SimpleNamespace(),
        model_adapter=SimpleNamespace(),
        cancel_event=Event(),
        emit=lambda _ev: None,
        emit_preview=lambda _p: None,
    )
    out_path = partial_dir / "cutout_out.png"
    runner._save_finished_part(
        "job-partial-alpha",
        {
            "output_path": str(out_path),
            "output_format": "png",
            "output_scale": 2,
            "jpeg_quality": 95,
            "preserve_metadata": True,
        },
        mgr,
        loaded,
        loaded,
        stopped,
        0.0,
    )
    saved_partial = np.asarray(Image.open(partial_dir / "cutout_out_partial.png").convert("RGBA"))
    assert saved_partial.shape == (32, 32, 4)
    assert int(saved_partial[4, 4, 3]) == 251
