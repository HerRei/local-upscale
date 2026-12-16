"""Discrete GPU admission for Kandinsky I2I, shared by the supervisor and loader."""

import sys
from dataclasses import dataclass

GIB = 1024**3
HOST_STREAM_NEED_BYTES = 5 * GIB
HOST_STREAM_LIMIT_BYTES = 6 * GIB
TILED_VAE_WINDOW_THRESHOLD = 768
VAE_MID_ATTENTION_CHUNK = 1024

# Meta-verified parameter weights (memory-accounting.py) and T4 math-SDPA buffer width
# (2 x FP32 softmax + 1 B mask = 9 B/element, matching T4 cap6/cap8 5.62 + 0.45 = 6.07 GiB).
QWEN_VISION_Q8_BYTES = 852_046_208
QWEN_EMBED_BYTES = 1_089_994_752
QWEN_LAYER_Q8_BYTES = 247_619_200
QWEN_ATTN_Q8_BYTES = 31_215_232
QWEN_MLP_Q8_BYTES = 216_403_968
DIT_STATIC_BYTES = 267_161_728
DIT_VISUAL_BLOCK_BYTES = 158_731_264
VAE_WEIGHTS_BYTES = 167_639_366
MATH_SDPA_BYTES_PER_ELEMENT = 9


@dataclass(frozen=True)
class BackendMargin:
    """Caching-allocator fragmentation multiplier and library/context workspace reserve."""

    allocator_factor: float
    workspace_bytes: int


# Per-backend overheads above the peak live tensor stage:
# - cuda: calibrated from Kaggle Tesla T4 (sm_75, BF16, 1024 px, 20 steps, t4-src1024-caps.jsonl)
#   reserved peaks (stream_banded 3.254 GiB -> 4.29 GiB, stream_tiled 2.217 GiB -> 2.82 GiB),
#   covering >= 1.15x reserved + 0.25 GiB CUDA context/cuBLAS/cuDNN workspace margin.
# - rocm: HIP + MIOpen + AOTriton flash workspace (1.0-2.2 GiB reserved-but-unused on RX 9060 XT).
# - mps: Metal command/shader buffers above torch.mps.current_allocated_memory().
BACKEND_MARGINS: dict[str, BackendMargin] = {
    "cuda": BackendMargin(allocator_factor=1.35, workspace_bytes=int(0.90 * GIB)),
    "rocm": BackendMargin(allocator_factor=1.30, workspace_bytes=int(1.60 * GIB)),
    "mps": BackendMargin(allocator_factor=1.35, workspace_bytes=int(1.55 * GIB)),
}


def default_discrete_backend() -> str:
    """Return ``rocm`` when a ROCm PyTorch build is loaded, else ``cuda``."""
    torch_mod = sys.modules.get("torch")
    if getattr(getattr(torch_mod, "version", None), "hip", None):
        return "rocm"
    return "cuda"


@dataclass(frozen=True)
class I2IMemoryPlan:
    name: str
    block_slots: int = 0
    attention_queries: int = 0
    vae_band_rows: int = 0
    vae_tile_edge: int = 0
    tight_text: bool = False

    def vae_tile_for(self, edge: int) -> int:
        return self.vae_tile_edge if edge > TILED_VAE_WINDOW_THRESHOLD else 0

    def need_bytes(self, edge: int, *, backend: str = "cuda") -> int:
        if not self.block_slots:
            if backend == "cuda":
                # Kaggle T4 1024 px resident reserved peak (11.227 GiB) * 1.15 + 0.25 GiB = 13.16 GiB,
                # rounded to 13.20 GiB with area scaling above the 8.13 GiB resident weights.
                return int(max(10.5, 8.13 + 5.07 * (edge / 1024) ** 2) * GIB)
            # RX 9060 XT phase 1 and 1024 px reserved-memory peaks (14.90 GiB), with area scaling.
            return int(max(12.0, 8.13 + 6.77 * (edge / 1024) ** 2) * GIB)
        margin = BACKEND_MARGINS.get(backend, BACKEND_MARGINS["cuda"])
        peak_live = max(stage_live_bytes(self, edge).values())
        return int(peak_live * margin.allocator_factor) + margin.workspace_bytes


def stage_live_bytes(plan: I2IMemoryPlan, edge: int) -> dict[str, int]:
    """Predicted peak live tensors (weights + activations) per stage for a resized ``edge`` edit."""
    # Phase 1: Qwen2.5-VL (halved + aligned to 28 px patches, up to 1078 decoder tokens).
    s_edge = max(28, round((edge / 2) / 28) * 28)
    v_patches = (s_edge // 14) ** 2
    vis_sdpa = MATH_SDPA_BYTES_PER_ELEMENT * 16 * v_patches**2
    dec_seq = 54 + 1024
    dec_sdpa = MATH_SDPA_BYTES_PER_ELEMENT * 28 * dec_seq**2
    dec_mlp = 3 * 2 * dec_seq * 18944 + 2 * 18944 * 3584
    qwen_quant_chunk = 3 * 4 * 512 * 18944
    # T4 cap4 measured ~0.24 GiB of Qwen vision activations/rotary beside visual weights and SDPA.
    vis_act = int(0.24 * GIB)
    dec_act = int(0.12 * GIB)
    if plan.tight_text:
        phase1 = max(
            QWEN_VISION_Q8_BYTES + vis_sdpa + vis_act,
            QWEN_VISION_Q8_BYTES + QWEN_ATTN_Q8_BYTES + dec_sdpa + dec_act,
            QWEN_VISION_Q8_BYTES + QWEN_MLP_Q8_BYTES + dec_mlp + qwen_quant_chunk + int(0.08 * GIB),
        )
    else:
        base = QWEN_VISION_Q8_BYTES + QWEN_EMBED_BYTES
        phase1 = max(
            base + vis_sdpa + vis_act,
            base + QWEN_LAYER_Q8_BYTES + max(dec_sdpa, dec_mlp + qwen_quant_chunk) + dec_act,
        )

    # Phase 2 DiT: VAE stays resident beside static DiT, block slots, and spill/sampling buffers.
    v_toks = max(1, (edge // 16) ** 2)
    q_chunk = min(plan.attention_queries, v_toks) if plan.attention_queries else v_toks
    dit_sdpa = MATH_SDPA_BYTES_PER_ELEMENT * 20 * q_chunk * v_toks
    dit_rot = 2 * 4 * v_toks * 2560
    dit_ff = 2 * 2 * v_toks * 10240 + 2 * 10240 * 2560
    spill_quant = 4 * 4 * 2048 * 10240
    dit = (
        VAE_WEIGHTS_BYTES
        + DIT_STATIC_BYTES
        + plan.block_slots * DIT_VISUAL_BLOCK_BYTES
        + max(dit_sdpa + dit_rot, dit_ff, spill_quant)
        + int(0.12 * GIB)
    )

    # Phase 2 VAE encode / decode (DiT is absent during encode and released before decode).
    tile = plan.vae_tile_for(edge)
    if tile:
        lat_toks = (tile // 8) ** 2
        mid_sdpa = MATH_SDPA_BYTES_PER_ELEMENT * lat_toks**2
        up3_unbanded = (256 * 2 + 256 * 4 + 256 * 2 + 128 * 2 + 128 * 2) * tile * tile
        vae = VAE_WEIGHTS_BYTES + max(mid_sdpa, up3_unbanded) + int(0.10 * GIB)
    elif plan.vae_band_rows and edge >= 512:
        lat_toks = (edge // 8) ** 2
        mid_sdpa = MATH_SDPA_BYTES_PER_ELEMENT * min(VAE_MID_ATTENTION_CHUNK, lat_toks) * lat_toks
        up3_banded = (256 + 128 + 128) * 2 * edge * edge + 3 * 4 * 256 * (
            plan.vae_band_rows + 2
        ) * edge
        vae = VAE_WEIGHTS_BYTES + max(mid_sdpa, up3_banded) + int(0.10 * GIB)
    else:
        lat_toks = (edge // 8) ** 2
        mid_sdpa = MATH_SDPA_BYTES_PER_ELEMENT * lat_toks**2
        up3_unbanded = (256 * 2 + 256 * 4 + 256 * 2 + 128 * 2 + 128 * 2) * edge * edge
        vae = VAE_WEIGHTS_BYTES + max(mid_sdpa, up3_unbanded) + int(0.10 * GIB)

    return {"phase1": phase1, "dit": dit, "vae": vae}


def plan_ladder() -> tuple[I2IMemoryPlan, ...]:
    return (
        I2IMemoryPlan("resident"),
        I2IMemoryPlan("stream_banded", block_slots=2, attention_queries=256, vae_band_rows=64),
        # Keeps plan key "stream_tiled" for CLI/caller compatibility, but uses 32-row horizontal
        # VAE bands with whole-image GroupNorm and chunked mid-block attention instead of 512 px
        # square tiles (which shifted conditioning latents per tile and dropped PSNR to 23.8 dB).
        I2IMemoryPlan(
            "stream_tiled",
            block_slots=1,
            attention_queries=256,
            vae_band_rows=32,
            vae_tile_edge=0,
            tight_text=True,
        ),
    )


def resident_stream_text(free_bytes: int, total_bytes: int, cap_bytes: int = 0) -> bool:
    """Keep the resident path's existing placement threshold for phase 1."""
    budget = cap_bytes or min(
        int(total_bytes * 0.90), free_bytes - max(GIB, int(total_bytes * 0.08))
    )
    return budget < 13 * GIB


def choose_plan(free_bytes: int, edge: int, *, backend: str = "cuda") -> I2IMemoryPlan:
    plans = plan_ladder()
    for plan in plans:
        if plan.need_bytes(edge, backend=backend) <= free_bytes:
            return plan
    need = plans[-1].need_bytes(edge, backend=backend)
    raise MemoryError(
        f"Only {free_bytes / GIB:.2f} GiB VRAM is available. "
        f"Kandinsky I2I needs {need / GIB:.2f} GiB for a {edge} px edit. "
        "Close GPU apps and retry."
    )
