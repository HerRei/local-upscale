"""Failing-first and regression tests for 8 GB-Mac Kandinsky ImageSR Q8 and VOSR 2.0 plans."""

from __future__ import annotations

from dataclasses import replace

import pytest
import torch
from safetensors.torch import save_file
from test_kandinsky_lowmem import tiny_transformer as tiny_q8_transformer
from test_kandinsky_lowmem import tiny_vae as tiny_lowmem_vae
from test_kandinsky_sr import GIB, Q8
from test_vosr import tiny_vosr

from localsr.core import kandinsky_sr, vosr_sr
from localsr.image_models.kandinsky_sr import engine as KE
from localsr.image_models.kandinsky_sr import lowmem
from localsr.image_models.vosr.dino import DinoVisionTransformer
from localsr.image_models.vosr.dit import LightningDiT
from localsr.image_models.vosr.engine import Vosr
from localsr.image_models.vosr.vae import QwenVAE


def _run_kandinsky(pipeline: KE.KandinskyImageSR, image: torch.Tensor) -> torch.Tensor:
    rows: list[torch.Tensor] = []
    with torch.no_grad():
        pipeline.run(image, 2, 4, rows=lambda done: rows.append(done.pixels))
    return torch.cat(rows, dim=1)


# ----- Kandinsky ImageSR Q8: plan choice on mps/mlx and refusal wording -----------------------


def test_kandinsky_mps_mlx_plan_choice_across_available_memory(monkeypatch):
    """Plan choice on Apple Silicon follows live available memory: MLX >= 8 GiB,
    mapped whole_vae at 6 GiB, lower-memory MPS steps down into the 8 GB-Mac budget
    (<= 5.0 GiB), and refuses with SPEC decision 6 wording when too busy."""
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "1")
    monkeypatch.setattr(kandinsky_sr, "_apple_silicon", lambda: True)
    monkeypatch.setattr(kandinsky_sr, "_mlx_available", lambda: True)
    monkeypatch.setattr(kandinsky_sr, "runtime_issue", lambda: None)

    q8_8gb = replace(Q8, min_unified_memory_gb=8)

    # >= 8 GiB available -> MLX route
    entries_8 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "mps",
            model_ids=[Q8.model_id],
            total_ram=16 * GIB,
            ram_free=9 * GIB,
            device_free=int(11.84 * GIB),
        )
    }
    assert entries_8[Q8.model_id]["admitted"] is True
    assert entries_8[Q8.model_id]["execution_unit"] == "mlx"
    assert entries_8[Q8.model_id]["plan"] == "mlx"

    # 6.0 GiB available -> MPS mapped whole_vae (lossless)
    plan_6, _ = lowmem.choose_plan(6 * GIB, quantized=True, device_kind="mps")
    assert plan_6 == lowmem.LowMemoryPlan(
        stream_blocks=True, attention_chunk=1024, direct_q8=True, mapped=True
    )

    # 4.6 GiB available -> decode-only banded VAE (vaedec128, whole-tile encode exact)
    plan_46, need_46 = lowmem.choose_plan(int(4.6 * GIB), quantized=True, device_kind="mps")
    assert plan_46 == lowmem.LowMemoryPlan(
        stream_blocks=True,
        attention_chunk=512,
        direct_q8=True,
        mapped=True,
        vae_decode_band_rows=128,
    )
    assert need_46 == int(4.5 * GIB)

    # 4.0 GiB available (realistic 8 GB Mac free memory, below old 4.5 GiB floor) -> small (vae:64)
    plan_4, need_4 = lowmem.choose_plan(4 * GIB, quantized=True, device_kind="mps")
    assert plan_4 == lowmem.LowMemoryPlan(
        stream_blocks=True, attention_chunk=512, vae_band_rows=64, direct_q8=True, mapped=True
    )
    assert need_4 <= 4 * GIB

    # 3.6 GiB available -> proactive 512 px tiled VAE + staged VAE
    plan_36, need_36 = lowmem.choose_plan(int(3.6 * GIB), quantized=True, device_kind="mps")
    assert plan_36 == lowmem.LowMemoryPlan(
        stream_blocks=True,
        attention_chunk=512,
        direct_q8=True,
        mapped=True,
        vae_tile=512,
        stage_vae=True,
    )
    assert need_36 == int(3.5 * GIB)

    # 8 GB Mac with 4.0 GiB free admits when catalog minimum is 8 GB; busy Mac with 2.0 GiB refuses
    adm = kandinsky_sr.admit(q8_8gb, "mps", "auto", total_ram=8 * GIB, mps_free=4 * GIB)
    assert adm.device == torch.device("mps")

    with pytest.raises(
        kandinsky_sr.KandinskyRefused,
        match=r"Kandinsky ImageSR 2\.0 Q8 needs \d+\.\d GB of free memory on this Mac\. 2\.0 GB is free now\. Use Faithful\.",
    ):
        kandinsky_sr.admit(q8_8gb, "mps", "auto", total_ram=8 * GIB, mps_free=2 * GIB)


def test_kandinsky_streamed_blocks_uses_single_slot_on_non_cuda():
    """MPS/CPU streaming runs synchronously and needs only one device slot (saving 81 MiB)."""
    model = tiny_q8_transformer(seed=5, q8=True, dtype=torch.float32)
    blocks = lowmem.stream_transformer_blocks(model, torch.device("cpu"), pin=False)
    assert len(blocks.slots) == 1


def test_kandinsky_stage_vae_and_vae_tile_parse_and_preserve_identity():
    """stage_vae is arithmetic-preserving (bit-for-bit equal to resident); vae_tile parses
    and enables proactive Diffusers VAE tiling."""
    staged_plan = lowmem.LowMemoryPlan.parse("stream,attn:16,direct,stage_vae")
    assert staged_plan.stage_vae is True
    assert lowmem.LowMemoryPlan.parse(str(staged_plan)) == staged_plan

    tiled_plan = lowmem.LowMemoryPlan.parse("stream,attn:16,direct,map,vae_tile:512,stage_vae")
    assert tiled_plan.vae_tile == 512 and tiled_plan.stage_vae is True
    assert lowmem.LowMemoryPlan.parse(str(tiled_plan)) == tiled_plan

    image = torch.rand(3, 40, 56, generator=torch.Generator().manual_seed(11))
    resident = KE.KandinskyImageSR(
        tiny_q8_transformer(seed=2, q8=True, dtype=torch.float32),
        tiny_lowmem_vae(),
        torch.device("cpu"),
        torch.float32,
        torch.float32,
        tile_size=64,
    )
    planned = KE.KandinskyImageSR(
        tiny_q8_transformer(seed=2, q8=True, dtype=torch.float32),
        tiny_lowmem_vae(),
        torch.device("cpu"),
        torch.float32,
        torch.float32,
        tile_size=64,
    )
    lowmem.apply_plan(planned, staged_plan)
    lowmem.stream_transformer_blocks(planned.transformer, torch.device("cpu"), pin=False)
    assert torch.equal(_run_kandinsky(planned, image), _run_kandinsky(resident, image))

    tiled = KE.KandinskyImageSR(
        tiny_q8_transformer(seed=2, q8=True, dtype=torch.float32),
        tiny_lowmem_vae(),
        torch.device("cpu"),
        torch.float32,
        torch.float32,
        tile_size=64,
    )
    lowmem.apply_plan(tiled, lowmem.LowMemoryPlan(vae_tile=32))
    assert tiled.vae_tiled is True and tiled.vae.tile_sample_min_size == 32


# ----- VOSR 2.0: 8 GB-Mac plan choice, refusal wording, and disk-staged identity --------------


def test_vosr_mps_plan_choice_by_live_memory_and_spec_decision_6_refusal():
    """VOSR selects resident at >= 6 GiB, disk-staged mapped plan in the 8 GB-Mac budget
    (<= 5.0 GiB) at 1 MP and 4 MP, and refuses busy Macs with SPEC decision 6 wording."""
    # 10 GiB free -> resident
    p_res = vosr_sr.choose_plan(
        "mps", 10 * GIB, 10 * GIB, total_ram=16 * GIB, output_shape=(2048, 2048)
    )
    assert p_res.name == "resident" and not p_res.stage_from_disk

    # 4.8 GiB free on 8 GB Mac (with min_unified_memory_gb=8) or busy 16 GB Mac -> mapped plan
    for shape in ((1024, 1024), (2048, 2048)):
        p_mac8 = vosr_sr.choose_plan(
            "mps",
            int(4.8 * GIB),
            int(4.8 * GIB),
            total_ram=8 * GIB,
            min_unified_memory_gb=8,
            output_shape=shape,
        )
        assert p_mac8.stage_from_disk is True
        assert p_mac8.need_bytes <= int(4.8 * GIB)

    # 3.2 GiB free at 4 MP -> mapped_compact (256 px VAE tiles)
    p_compact = vosr_sr.choose_plan(
        "mps",
        int(3.2 * GIB),
        int(3.2 * GIB),
        total_ram=8 * GIB,
        min_unified_memory_gb=8,
        output_shape=(2048, 2048),
    )
    assert p_compact.name == "mapped_compact" and p_compact.vae_tile == 256

    # Uncapped Metal working set but tight unified RAM (4.5 GiB) must NOT pick resident
    p_tight_ram = vosr_sr.choose_plan(
        "mps",
        10 * GIB,
        int(4.5 * GIB),
        total_ram=16 * GIB,
        output_shape=(2048, 2048),
    )
    assert p_tight_ram.name == "mapped" and p_tight_ram.stage_from_disk is True

    # Busy Mac (1.5 GiB free, even with 16 GB installed) -> refuses with SPEC decision 6 wording
    with pytest.raises(
        vosr_sr.VosrRefused,
        match=r"VOSR 2\.0 needs \d+\.\d GB of free memory on this Mac\. 1\.5 GB is free now\. Use Faithful\.",
    ):
        vosr_sr.choose_plan(
            "mps",
            int(1.5 * GIB),
            int(1.5 * GIB),
            total_ram=16 * GIB,
            output_shape=(1024, 1024),
        )


@pytest.mark.parametrize("use_mmap", [False, True])
def test_vosr_disk_staged_and_streamed_dit_is_bit_identical_to_resident(tmp_path, use_mmap):
    """Disk-staged VAE/DINOv2 loading plus file-streamed block-outer DiT (both pread and mmap)
    produces the exact same output bits as resident VOSR on single-tile and multi-tile grids."""
    previous_threads = torch.get_num_threads()
    torch.set_num_threads(1)
    try:
        baseline = tiny_vosr(vae_tile=32)

        dit_path = tmp_path / "ema_model.safetensors"
        vae_path = tmp_path / "diffusion_pytorch_model.safetensors"
        dino_path = tmp_path / "dinov2_vitl14_pretrain.pth"
        save_file({k: v.contiguous() for k, v in baseline.dit.state_dict().items()}, str(dit_path))
        save_file({k: v.contiguous() for k, v in baseline.vae.state_dict().items()}, str(vae_path))
        torch.save({k: v.clone() for k, v in baseline.encoder.state_dict().items()}, str(dino_path))

        staged = Vosr(
            None,
            None,
            None,
            torch.device("cpu"),
            torch.float32,
            vae_tile=32,
            offload=True,
            stream_blocks=True,
            stage_from_disk=True,
            weight_paths={"transformer": dit_path, "vae": vae_path, "encoder": dino_path},
            use_mmap=use_mmap,
            dit_factory=lambda: LightningDiT(
                dim=16, heads=2, depth=3, vision_dim=16, channels=2, train_side=2
            ),
            encoder_factory=lambda: DinoVisionTransformer(
                img_size=28, embed_dim=16, depth=1, num_heads=2
            ),
            vae_factory=lambda: QwenVAE(base=4, channels=2, blocks=1),
            vision_size=28,
            mean=(0, 0),
            std=(1, 1),
        ).eval()

        # Zero weights held resident when idle
        assert sum(p.numel() for p in staged.parameters()) == 0

        for size in ((16, 16), (19, 28)):
            photo = torch.rand(3, *size, generator=torch.Generator().manual_seed(12))
            expected, expected_grid = baseline.run(photo, 2, seed=42)
            actual, actual_grid = staged.run(photo, 2, seed=42)
            assert actual_grid == expected_grid
            assert torch.equal(actual, expected)
            # Still zero weights resident after run
            assert sum(p.numel() for p in staged.parameters()) == 0
    finally:
        torch.set_num_threads(previous_threads)
