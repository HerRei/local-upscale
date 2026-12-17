"""Discrete GPU admission for Kandinsky I2I, shared by the supervisor and loader."""

import sys
from dataclasses import dataclass

GIB = 1024**3
HOST_STREAM_NEED_BYTES = 5 * GIB
HOST_STREAM_LIMIT_BYTES = 6 * GIB
TILED_VAE_WINDOW_THRESHOLD = 768
VAE_MID_ATTENTION_CHUNK = 1024

# Meta-verified parameter weights (memory-accounting.py and diffusers meta-device inspection)
# and T4 math-SDPA buffer width (2 x FP32 softmax + 1 B mask = 9 B/element, matching T4
# cap6/cap8 5.62 + 0.45 = 6.07 GiB).
# Q8_0 layers store int8 weights + fp16 scales regardless of compute dtype; unquantised layers
# (Qwen embed_tokens, Qwen vision down_proj whose in_features=3420 is not divisible by 32,
# DiT embeddings/projections outside Q8 blocks, and FLUX VAE weights) double in FP32.
QWEN_VISION_Q8_BYTES = 852_046_208
QWEN_VISION_Q8_FP32_BYTES = 1_136_265_216
QWEN_EMBED_BYTES = 1_089_994_752
QWEN_LAYER_Q8_BYTES = 247_619_200
QWEN_ATTN_Q8_BYTES = 31_215_232
QWEN_MLP_Q8_BYTES = 216_403_968
DIT_STATIC_BYTES = 267_161_728
DIT_STATIC_FP32_BYTES = 287_367_424
DIT_VISUAL_BLOCK_BYTES = 158_731_264
DIT_VISUAL_BLOCK_FP32_BYTES = 158_773_248
VAE_WEIGHTS_BYTES = 167_639_366
MATH_SDPA_BYTES_PER_ELEMENT = 9


def _normalize_compute_dtype(compute_dtype: object = "bf16") -> str:
    if compute_dtype is None:
        return "bf16"
    token = str(compute_dtype).removeprefix("torch.").strip().lower()
    if token in {"fp32", "float32"}:
        return "fp32"
    if token in {"fp16", "float16"}:
        return "fp16"
    return "bf16"


def _normalize_sdpa_kind(sdpa_kind: str | None) -> str | None:
    if not sdpa_kind:
        return None
    token = sdpa_kind.strip().lower()
    if token == "auto" or token.endswith("-auto"):
        return None
    if "math" in token:
        return "math"
    if "flash" in token:
        return "flash"
    if "efficient" in token:
        return "efficient"
    return None


@dataclass(frozen=True)
class BackendMargin:
    """Caching-allocator fragmentation multiplier and library/context workspace reserve."""

    allocator_factor: float
    workspace_bytes: int


# Per-backend overheads above the peak live tensor stage:
# - cuda: calibrated from Kaggle Tesla T4 (sm_75, 1024 px, 20 steps) reserved peaks:
#   - emulated BF16 (t4-src1024-caps.jsonl): stream_banded 3.254 GiB -> 4.29 GiB,
#     stream_tiled 2.217 GiB -> 2.82 GiB; RC2 0186641452a1 stream_banded 2.367 GiB.
#   - FP32 + efficient SDPA (RC2 0186641452a1): stream_banded 3.932 GiB reserved / 3.684 GiB
#     allocated -> 6.50 GiB estimate (covering >= 1.15x reserved + 0.25 GiB CUDA headroom).
# - rocm: HIP + MIOpen + AOTriton flash workspace (1.0-2.2 GiB reserved-but-unused on RX 9060 XT,
#   BF16).
# - mps: Metal command/shader buffers above torch.mps.current_allocated_memory() (BF16).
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

    def need_bytes(
        self,
        edge: int,
        *,
        backend: str = "cuda",
        compute_dtype: object = "bf16",
        sdpa_kind: str | None = None,
    ) -> int:
        dtype = _normalize_compute_dtype(compute_dtype)
        sdpa = _normalize_sdpa_kind(sdpa_kind)
        if not self.block_slots:
            area = (edge / 1024) ** 2
            # Unchunked batched-CFG DiT math SDPA materialises a 2 x 20 x N x N softmax buffer
            # (5.625 GiB at 1024 px, scaling with area^2); 1.15x allocator margin -> 6.47 GiB.
            math_sdpa_gib = 6.47 * (area**2) if sdpa == "math" else 0.0
            if backend == "cuda":
                if dtype == "fp32":
                    # Kaggle T4 (sm_75, FP32, efficient SDPA, RC2 0186641452a1, 1024 px) resident
                    # reserved peak: 10.238 GiB (9.925 GiB allocated) * 1.15 + 0.25 GiB = 12.02 GiB,
                    # rounded to 12.11 GiB above the 8.31 GiB FP32-weighted resident footprint.
                    return int((max(10.7, 8.31 + 3.80 * area) + math_sdpa_gib) * GIB)
                if sdpa == "math":
                    # Kaggle T4 (sm_75, emulated BF16, math SDPA, RC2 0186641452a1, 1024 px)
                    # resident OOM'd at 14.281 GiB reserved + 640 MiB (>= 14.91 GiB);
                    # 14.91 * 1.15 + 0.25 = 17.39 GiB -> 17.40 GiB so 16 GB cards stream instead.
                    return int((max(10.5, 8.13 + 2.80 * area) + math_sdpa_gib) * GIB)
                # Pre-batched-CFG Kaggle T4 BF16 resident reserved peak (11.227 GiB) * 1.15 +
                # 0.25 GiB = 13.16 GiB, rounded to 13.20 GiB with area scaling above 8.13 GiB
                # BF16 resident weights (conservative upper bound for sm_80+ native BF16 flash).
                return int(max(10.5, 8.13 + 5.07 * area) * GIB)
            # RX 9060 XT (ROCm, BF16, AOTriton flash) 1024 px reserved peak (14.90 GiB),
            # adjusted for FP32 unquantised weights (+0.18 GiB) and math SDPA when applicable.
            base_gib = 8.31 if dtype == "fp32" else 8.13
            floor_gib = 12.2 if dtype == "fp32" else 12.0
            return int((max(floor_gib, base_gib + 6.77 * area) + math_sdpa_gib) * GIB)
        margin = BACKEND_MARGINS.get(backend, BACKEND_MARGINS["cuda"])
        peak_live = max(stage_live_bytes(self, edge, compute_dtype=dtype, sdpa_kind=sdpa).values())
        return int(peak_live * margin.allocator_factor) + margin.workspace_bytes


def stage_live_bytes(
    plan: I2IMemoryPlan,
    edge: int,
    *,
    compute_dtype: object = "bf16",
    sdpa_kind: str | None = None,
) -> dict[str, int]:
    """Predicted peak live tensors (weights + activations) per stage for a resized ``edge`` edit."""
    dtype = _normalize_compute_dtype(compute_dtype)
    sdpa = _normalize_sdpa_kind(sdpa_kind)
    is_fp32 = dtype == "fp32"
    elem_bytes = 4 if is_fp32 else 2
    dtype_scale = 2 if is_fp32 else 1
    # Unknown SDPA conservatively keeps math-SDPA buffer accounting; flash/efficient are O(N).
    uses_math_sdpa = sdpa is None or sdpa == "math"

    qwen_vision_bytes = QWEN_VISION_Q8_FP32_BYTES if is_fp32 else QWEN_VISION_Q8_BYTES
    qwen_embed_bytes = QWEN_EMBED_BYTES * dtype_scale
    dit_static_bytes = DIT_STATIC_FP32_BYTES if is_fp32 else DIT_STATIC_BYTES
    dit_block_bytes = DIT_VISUAL_BLOCK_FP32_BYTES if is_fp32 else DIT_VISUAL_BLOCK_BYTES
    vae_weights_bytes = VAE_WEIGHTS_BYTES * dtype_scale

    # Phase 1: Qwen2.5-VL (halved + aligned to 28 px patches, up to 1078 decoder tokens).
    s_edge = max(28, round((edge / 2) / 28) * 28)
    v_patches = (s_edge // 14) ** 2
    vis_sdpa = (
        MATH_SDPA_BYTES_PER_ELEMENT * 16 * v_patches**2
        if uses_math_sdpa
        else 4 * elem_bytes * 16 * v_patches * 80
    )
    dec_seq = 54 + 1024
    dec_sdpa = (
        MATH_SDPA_BYTES_PER_ELEMENT * 28 * dec_seq**2
        if uses_math_sdpa
        else 4 * elem_bytes * 28 * dec_seq * 128
    )
    dec_mlp = 3 * elem_bytes * dec_seq * 18944 + elem_bytes * 18944 * 3584
    qwen_quant_chunk = 3 * 4 * 512 * 18944
    # T4 cap4 (BF16) measured ~0.24 GiB of Qwen vision activations/rotary beside visual weights.
    vis_act = int(0.24 * dtype_scale * GIB)
    dec_act = int(0.12 * dtype_scale * GIB)
    if plan.tight_text:
        phase1 = max(
            qwen_vision_bytes + vis_sdpa + vis_act,
            qwen_vision_bytes + QWEN_ATTN_Q8_BYTES + dec_sdpa + dec_act,
            qwen_vision_bytes
            + QWEN_MLP_Q8_BYTES
            + dec_mlp
            + qwen_quant_chunk
            + int(0.08 * dtype_scale * GIB),
        )
    else:
        base = qwen_vision_bytes + qwen_embed_bytes
        phase1 = max(
            base + vis_sdpa + vis_act,
            base + QWEN_LAYER_Q8_BYTES + max(dec_sdpa, dec_mlp + qwen_quant_chunk) + dec_act,
        )

    # Phase 2 DiT: VAE stays resident beside static DiT, block slots, and spill/sampling buffers.
    v_toks = max(1, (edge // 16) ** 2)
    q_chunk = min(plan.attention_queries, v_toks) if plan.attention_queries else v_toks
    dit_sdpa = (
        MATH_SDPA_BYTES_PER_ELEMENT * 20 * q_chunk * v_toks
        if uses_math_sdpa
        else 4 * elem_bytes * 20 * q_chunk * 128
    )
    dit_rot = 2 * 4 * v_toks * 2560
    dit_ff = 2 * elem_bytes * v_toks * 10240 + elem_bytes * 10240 * 2560
    spill_quant = 4 * 4 * 2048 * 10240
    dit = (
        vae_weights_bytes
        + dit_static_bytes
        + plan.block_slots * dit_block_bytes
        + max(dit_sdpa + dit_rot, dit_ff, spill_quant)
        + int(0.12 * dtype_scale * GIB)
    )

    # Phase 2 VAE encode / decode (DiT is absent during encode and released before decode).
    tile = plan.vae_tile_for(edge)
    if tile:
        lat_toks = (tile // 8) ** 2
        mid_sdpa = (
            MATH_SDPA_BYTES_PER_ELEMENT * lat_toks**2
            if uses_math_sdpa
            else 4 * elem_bytes * lat_toks * 512
        )
        up3_unbanded = ((256 + 256 + 128 + 128) * elem_bytes + 256 * 4) * tile * tile
        vae = vae_weights_bytes + max(mid_sdpa, up3_unbanded) + int(0.10 * dtype_scale * GIB)
    elif plan.vae_band_rows and edge >= 512:
        lat_toks = (edge // 8) ** 2
        mid_sdpa = (
            MATH_SDPA_BYTES_PER_ELEMENT * min(VAE_MID_ATTENTION_CHUNK, lat_toks) * lat_toks
            if uses_math_sdpa
            else 4 * elem_bytes * min(VAE_MID_ATTENTION_CHUNK, lat_toks) * 512
        )
        up3_banded = (256 + 128 + 128) * elem_bytes * edge * edge + 3 * 4 * 256 * (
            plan.vae_band_rows + 2
        ) * edge
        vae = vae_weights_bytes + max(mid_sdpa, up3_banded) + int(0.10 * dtype_scale * GIB)
    else:
        lat_toks = (edge // 8) ** 2
        mid_sdpa = (
            MATH_SDPA_BYTES_PER_ELEMENT * lat_toks**2
            if uses_math_sdpa
            else 4 * elem_bytes * lat_toks * 512
        )
        up3_unbanded = ((256 + 256 + 128 + 128) * elem_bytes + 256 * 4) * edge * edge
        vae = vae_weights_bytes + max(mid_sdpa, up3_unbanded) + int(0.10 * dtype_scale * GIB)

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


def next_smaller_plan(plan: I2IMemoryPlan) -> I2IMemoryPlan | None:
    """The next lighter plan in ``plan_ladder()`` after ``plan``, or None when already smallest."""
    ladder = plan_ladder()
    for index, entry in enumerate(ladder):
        if entry.name == plan.name:
            return ladder[index + 1] if index + 1 < len(ladder) else None
    return None


def resident_stream_text(free_bytes: int, total_bytes: int, cap_bytes: int = 0) -> bool:
    """Keep the resident path's existing placement threshold for phase 1."""
    budget = cap_bytes or min(
        int(total_bytes * 0.90), free_bytes - max(GIB, int(total_bytes * 0.08))
    )
    return budget < 13 * GIB


def choose_plan(
    free_bytes: int,
    edge: int,
    *,
    backend: str = "cuda",
    compute_dtype: object = "bf16",
    sdpa_kind: str | None = None,
) -> I2IMemoryPlan:
    plans = plan_ladder()
    for plan in plans:
        if (
            plan.need_bytes(edge, backend=backend, compute_dtype=compute_dtype, sdpa_kind=sdpa_kind)
            <= free_bytes
        ):
            return plan
    need = plans[-1].need_bytes(
        edge, backend=backend, compute_dtype=compute_dtype, sdpa_kind=sdpa_kind
    )
    raise MemoryError(
        f"Only {free_bytes / GIB:.2f} GiB VRAM is available. "
        f"Kandinsky I2I needs {need / GIB:.2f} GiB for a {edge} px edit. "
        "Close GPU apps and retry."
    )
