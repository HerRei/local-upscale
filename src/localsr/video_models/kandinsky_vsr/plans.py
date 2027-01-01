"""Memory plans for Kandinsky VSR 2.0.

A plan says how long a window is, how many windows one call takes, how many frames the
KVAE takes per causal segment, how many queries one attention call takes, how large a
piece the decoder takes, and where the weights wait between stages. The segments and the
attention chunks keep the arithmetic (the KVAE carries its causal padding across segments;
each query row's softmax is the same), so they do not change the result; a shorter window
moves the temporal seams, and decoder pieces add spatial seams inside a tile.

The load picks the first plan of its device's ladder whose need fits the free memory it
measures, like Kandinsky ImageSR (``image_models/kandinsky_sr/lowmem.py``), and refuses
with the numbers when none does. A forced plan is held to the same check: no plan runs
above the memory measured free.

Apple plans reserve room for Metal's kernel workspace and use disk staging throughout.
Discrete plans estimate the live tensors and reserve allocator headroom. Installed memory
in the catalog is a device requirement; admission uses measured available bytes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace

logger = logging.getLogger(__name__)

_GIB = 2**30


@dataclass(frozen=True)
class KVSRPlan:
    name: str
    window: int
    overlap: int
    vae_segment: int
    attention_chunk: int
    # The models visit the device for their stage only and wait in host memory otherwise.
    # Only for separate graphics memory: on Apple GPUs the host is the same memory.
    offload: bool = False
    # Each stage reads its own weights from the files and lets them go after it.
    staged: bool = False
    # The longest side, in latent pixels, the KVAE decoder takes at once (0: a whole tile).
    decode_tile: int = 0
    # Windows one call takes, so a staged plan reads each stage's weights once for them all.
    chunk_windows: int = 1
    # Optional shorter side for rectangular pieces aligned to a trained tile.
    decode_short_side: int = 0
    # Separate the upscaler and DiT, stream DiT blocks and decoder layers, and band Conv3d.
    stream_blocks: bool = False
    stream_upscaler: bool = False
    host_decode_cache: bool = False

    def __post_init__(self) -> None:
        if self.window < 1 or (self.window - 1) % 4 or not 0 <= 2 * self.overlap < self.window:
            raise ValueError(
                "Kandinsky VSR needs a 1 + 4k window and overlap of at most half of it."
            )
        if self.vae_segment < 4 or self.vae_segment % 4:
            raise ValueError("The KVAE segment must hold a positive multiple of four frames.")
        if self.attention_chunk < 64 or self.attention_chunk % 64:
            raise ValueError("Kandinsky VSR attention chunks must contain whole 64-token blocks.")
        if self.chunk_windows < 1:
            raise ValueError("Kandinsky VSR needs at least one window per chunk.")
        if self.staged and self.offload:
            raise ValueError("Choose either staged weights or CPU offload for Kandinsky VSR.")

        if not 0 <= self.decode_short_side <= self.decode_tile:
            raise ValueError("The short side of a decoder piece must fit within its long side.")
        if self.stream_blocks and not self.staged:
            raise ValueError("Streamed Kandinsky VSR weights require a staged plan.")
        if (self.stream_upscaler or self.host_decode_cache) and not self.stream_blocks:
            raise ValueError("Choose a streamed plan for Kandinsky VSR layer or cache offload.")

    @property
    def decode_piece(self) -> int | tuple[int, int]:
        return (
            (self.decode_short_side, self.decode_tile)
            if self.decode_short_side
            else self.decode_tile
        )

    @property
    def tiled_encode(self) -> bool:
        return self.staged and (not self.stream_blocks or self.decode_tile > 0)

    @property
    def chunk_frames(self) -> int:
        """The frames one call takes: ``chunk_windows`` windows sharing their overlaps."""
        return self.window + (self.chunk_windows - 1) * (self.window - self.overlap)

    def describe(self) -> str:
        if self.stream_blocks:
            where = "the DiT and decoder stream weights from host memory"
        elif self.staged:
            where = "each stage reads its weights when it starts"
        elif self.offload:
            where = "models move to the GPU per stage"
        else:
            where = "models stay on the GPU"
        pieces = _piece_description(self)
        return (
            f"{self.name}: windows of {self.window} frames overlapping by {self.overlap}, "
            f"{self.chunk_windows} per call, KVAE segments of {self.vae_segment} frames, "
            f"attention in {self.attention_chunk}-query chunks{pieces}, {where}"
        )


RESIDENT = KVSRPlan("resident", window=33, overlap=8, vae_segment=16, attention_chunk=4096)
LEAN = KVSRPlan("lean", window=33, overlap=8, vae_segment=8, attention_chunk=1024)
SHORT = KVSRPlan("short", window=17, overlap=4, vae_segment=4, attention_chunk=1024)
SHORT_TILED = KVSRPlan(
    "short-tiled", window=17, overlap=4, vae_segment=4, attention_chunk=1024, decode_tile=16
)
# Kept as an explicit plan for benchmarking; on 16 GB discrete GPUs its full-tile decode
# peaks near 15 GiB reserved, runs ~2.7x slower than staged and exceeds a 9 GiB host cap at x4.
OFFLOAD = KVSRPlan(
    "offload", window=17, overlap=4, vae_segment=4, attention_chunk=1024, offload=True
)
STAGED = KVSRPlan(
    "staged", window=17, overlap=4, vae_segment=4, attention_chunk=1024,
    staged=True, decode_tile=20, chunk_windows=3,
)  # fmt: skip
STAGED_SMALL = KVSRPlan(
    "staged-small", window=9, overlap=4, vae_segment=4, attention_chunk=512,
    staged=True, decode_tile=16, chunk_windows=3,
)  # fmt: skip
STREAM_8 = KVSRPlan(
    "stream-8", window=33, overlap=8, vae_segment=4, attention_chunk=512,
    staged=True, stream_blocks=True, host_decode_cache=True,
)  # fmt: skip
STREAM_4 = KVSRPlan(
    "stream-4", window=33, overlap=8, vae_segment=4, attention_chunk=128,
    staged=True, stream_blocks=True, stream_upscaler=True, decode_tile=28, decode_short_side=20,
)  # fmt: skip
STREAM_3 = KVSRPlan(
    "stream-3", window=33, overlap=8, vae_segment=4, attention_chunk=128,
    staged=True, stream_blocks=True, stream_upscaler=True, decode_tile=20,
)  # fmt: skip

MAC_MAX_WINDOW = 17
MAC_STAGED = KVSRPlan(
    "staged", window=MAC_MAX_WINDOW, overlap=4, vae_segment=4, attention_chunk=512,
    staged=True, decode_tile=14, chunk_windows=3,
)  # fmt: skip
MAC_SHORT = KVSRPlan(
    "staged-small", window=9, overlap=4, vae_segment=4, attention_chunk=256,
    staged=True, decode_tile=12, chunk_windows=3,
)  # fmt: skip

LADDERS: dict[str, tuple[KVSRPlan, ...]] = {
    # Prefer 33-frame full/streamed plans over 17-frame plans on CUDA and ROCm: on a 16 GB T4,
    # stream-8 ran 23% faster than short-tiled while keeping the 33-frame window and full tile.
    # The 17-frame plans remain as fallbacks when available host RAM cannot fit a streamed plan.
    "cuda": (RESIDENT, LEAN, STREAM_8, STREAM_4, STREAM_3, SHORT, SHORT_TILED, STAGED),
    "mps": (MAC_STAGED, MAC_SHORT),
}
NAMED_PLANS: dict[str, tuple[KVSRPlan, ...]] = {
    "cuda": (*LADDERS["cuda"], STAGED_SMALL, OFFLOAD),
    "mps": LADDERS["mps"],
}

# Weights as they sit in device memory: the Q8_0 transformer (int8 values, FP16 scales, the
# float32 timestep/modulation path and BF16 rest), the BF16 KVAE and one latent upscaler.
TRANSFORMER_BYTES = 1_600_000_000
VAE_ENCODER_BYTES = 551_658_520
VAE_DECODER_BYTES = 2_926_141_766
VAE_BYTES = VAE_ENCODER_BYTES + VAE_DECODER_BYTES
UPSCALER_BYTES: dict[int, int] = {2: 1_525_521_536, 4: 2_887_720_064}

# Per-stage working memory allowances above model weights. The decoder allowance scales
# with spatial tile area and causal segment size. Attention is bounded by its query chunk.
# On the M1 Pro the 17-frame encode peaked at 2.786 GB, including 0.384 GB before
# the stage and 0.552 GB of encoder weights.
ENCODE_WORKSPACE = 1_900_000_000
REFINE_WORKSPACE = 1_600_000_000
DECODE_WORKSPACE = 4_800_000_000
# Measured on a 16 GB RX 9060 XT (99a1k-kb_0l/0m/0n): decoding a full trained tile
# (32x48 latent = 512x768 output) asks for an extra 5.06 GiB working-set buffer on top of
# the live decode tensors (resident/lean/short all OOM'd requesting +5.06 GiB; offload peaked
# at 13.14 GiB alloc / 14.99 GiB reserved; staged decode_tile=24 peaked at 10.75 GiB alloc;
# staged-small decode_tile=16 peaked at 6.35 GiB alloc).
DECODE_TILE_ALLOC = int(5.06 * _GIB)
DECODE_TILE_REF = 27
# The isolated 16-latent-pixel decode peaked at 6.386 GB. A combined process keeps
# more Metal allocations alive between stages, so its plans use smaller tiles.
MAC_DECODER_WORKSPACE = 3_000_000_000
MAC_HOST_BYTES = 500_000_000
MAC_BUDGET_BYTES = 7_000_000_000
MAC_METAL_CAP_BYTES = 6_000_000_000
MAC_BASE_TOTAL_BYTES = 16 * _GIB
MAC_WORKER_BASE_BYTES = 1_600_000_000


def mac_total_memory() -> int:
    """Total unified memory on this Mac in bytes."""
    import psutil

    return int(psutil.virtual_memory().total)


def mac_budget_bytes(total_ram_bytes: int | None = None) -> int:
    """Apple GPU memory budget for Kandinsky VSR: 7 GB on 16 GB Macs, scaling
    proportionally with unified memory above 16 GiB (10.5 GB on 24 GB Macs)."""
    total = mac_total_memory() if total_ram_bytes is None else int(total_ram_bytes)
    return max(MAC_BUDGET_BYTES, (total * MAC_BUDGET_BYTES) // MAC_BASE_TOTAL_BYTES)


def mac_metal_cap_bytes(budget_bytes: int | None = None) -> int:
    """Maximum Metal allocation cap for ``budget_bytes`` (6 GB on 16 GB Macs)."""
    budget = mac_budget_bytes() if budget_bytes is None else int(budget_bytes)
    return max(MAC_METAL_CAP_BYTES, budget - (MAC_BUDGET_BYTES - MAC_METAL_CAP_BYTES))


# Allocator and kernel workspace above the live tensors on separate graphics memory, as
# Kandinsky ImageSR's lowmem.py counts it.
DISCRETE_OVERHEAD = 1.17


# Full 512x768 tile, 33 frames, 4-frame causal segments. See task 131's MEMORY.md.
_MIB = 2**20
_STREAM_DIT_WEIGHTS = 144 * _MIB  # shell and two Q8 slots, rounded up
_STREAM_DECODER_WEIGHTS = 217 * _MIB  # one 2048x2048 Conv3d kernel (3x3x3) and bias
_STREAM_UPSCALER_WEIGHTS = 217 * _MIB  # same largest convolution
_STREAM_CONV_SCRATCH = 384 * _MIB  # workspace allowance above bounded convolution bands
_STREAM_TILE_AREA = 32 * 48

# Native PyTorch Conv3d (cuDNN/MIOpen disabled, used on ROCm gfx906 KVAE decode)
# materialises a vol2col column buffer of C_in * k_t * k_h * k_w * D_out * H_out * W_out
# elements. The peak layer in Kandinsky6SRVAE.decoder is up.0.block.0.conv1 (256 -> 16,
# k=3x3x3) at full 16x output resolution with D_out = max(2, segment_frames - 2).
# At decode_tile=20 and vae_segment=4 (bf16/fp16), this is 4,246,732,800 B (3.955 GiB).
#
# Calibrated to both Radeon VII measured peak reserved points (RESULTS-vii18-20.md):
# - decode_tile=14: 10.18 GiB reserved (vol2col 1.938 GiB)
# - decode_tile=20: 13.94 GiB reserved (vol2col 3.955 GiB)
# Fitted linearly before DISCRETE_OVERHEAD=1.17 so plan_need_bytes matches both points.
# Keep the measured-good tile 20 whenever peak + 1.0 GiB margin fits free VRAM (a 16 GB
# Radeon VII reports ~15.965 GiB free); only step down when it does not.
GFX906_NATIVE_DECODE_MARGIN_BYTES = _GIB
GFX906_NATIVE_PREFERRED_DECODE_TILE = 20
_NATIVE_CONV3D_DECODE_BASE_BYTES = 2_975_992_246
_NATIVE_CONV3D_VOL2COL_SCALE = 1.5932
_NATIVE_CONV3D_PEAK_IN_CHANNELS = 256
_NATIVE_CONV3D_KERNEL_TAPS = 27
_NATIVE_CONV3D_SPATIAL_FACTOR = 16
_NATIVE_CONV3D_FULL_TILE = (32, 48)
_NATIVE_CONV3D_DEFAULT_ELEM_BYTES = 2
_NATIVE_CONV3D_DECODE_TILES: tuple[int, ...] = (20, 18, 16, 14, 12, 10, 8, 6)
_STREAM_CONV_BAND_COLUMNS_BYTES = 320 * _MIB

# Additional available system RAM required on discrete GPUs (beyond the running process).
# Streamed plans keep weights memory-mapped (file-backed, reclaimable by the OS) rather than
# copying or pinning them into anonymous RAM; host_decode_cache holds 1939.1 MiB of causal
# convolution padding on the host for a full 512x768 tile (MEMORY.md).
_HOST_FRAMES_BASE_BYTES = 512 * _MIB
_HOST_FRAMES_33_EXTRA_BYTES = 256 * _MIB
_HOST_CHUNK_WINDOW_EXTRA_BYTES = 128 * _MIB
_HOST_STREAM_WORKING_BYTES = 1024 * _MIB
_HOST_DECODE_CACHE_BYTES = 1940 * _MIB
_HOST_HEADROOM_BYTES = 512 * _MIB


def _stream_stage_needs(plan: KVSRPlan, scale: float) -> dict[str, int]:
    """Live shape accounting, plus scratch for convolution and the SDPA math backend."""
    scale = upscaler_scale(scale)
    frames = (plan.window + 3) // 4
    tokens = frames * _STREAM_TILE_AREA
    score_bytes = 28 * min(plan.attention_chunk, tokens) * tokens * 13
    piece_area = plan.decode_tile * (plan.decode_short_side or plan.decode_tile)
    area = min(_STREAM_TILE_AREA, piece_area or _STREAM_TILE_AREA)
    segment_ratio = min(plan.window, plan.vae_segment + 1) / 5
    decode_mib = (4290 if plan.host_decode_cache else 6320) * area / _STREAM_TILE_AREA
    # Preserve the full allowance on a short final window. Scale custom longer segments.
    segment_ratio = max(1, segment_ratio)
    return {
        "encode": VAE_ENCODER_BYTES
        + int((320 if scale == 2 else 90) * _MIB * segment_ratio)
        + _STREAM_CONV_SCRATCH,
        "upscale": (
            (
                _STREAM_UPSCALER_WEIGHTS
                if plan.stream_upscaler and scale == 4
                else UPSCALER_BYTES[scale]
            )
            + 160 * _MIB * frames // 9
            + _STREAM_CONV_SCRATCH
        ),
        "refine": _STREAM_DIT_WEIGHTS + (980 * _MIB * frames // 9) + score_bytes,
        "decode": _STREAM_DECODER_WEIGHTS
        + int(decode_mib * _MIB * segment_ratio)
        + _STREAM_CONV_SCRATCH,
    }


def upscaler_scale(scale: float) -> int:
    return 2 if scale in (2, 2.25) else 4


def native_conv3d_vol2col_bytes(
    piece: int | tuple[int, int],
    segment_frames: int,
    *,
    element_bytes: int = _NATIVE_CONV3D_DEFAULT_ELEM_BYTES,
) -> int:
    """Peak vol2col column buffer (bytes) for KVAE decoder k3 Conv3d with MIOpen disabled."""
    if isinstance(piece, tuple):
        height, width = piece
    elif piece > 0:
        height, width = piece, piece
    else:
        height, width = _NATIVE_CONV3D_FULL_TILE
    d_out = max(2, segment_frames - 2)
    out_h = height * _NATIVE_CONV3D_SPATIAL_FACTOR
    out_w = width * _NATIVE_CONV3D_SPATIAL_FACTOR
    return (
        _NATIVE_CONV3D_PEAK_IN_CHANNELS
        * _NATIVE_CONV3D_KERNEL_TAPS
        * d_out
        * out_h
        * out_w
        * element_bytes
    )


def next_smaller_native_decode_tile(
    piece: int | tuple[int, int],
    *,
    tile_hw: tuple[int, int] | None = None,
) -> int | None:
    """Next strictly smaller decode tile for a gfx906 native-Conv3d OOM retry, or None."""
    if isinstance(piece, tuple):
        current = piece[0]
    elif piece > 0:
        current = piece
    else:
        limit = min(tile_hw) if tile_hw is not None else min(_NATIVE_CONV3D_FULL_TILE)
        for candidate in _NATIVE_CONV3D_DECODE_TILES:
            if candidate < limit and candidate <= GFX906_NATIVE_PREFERRED_DECODE_TILE:
                return candidate
        return None
    smaller = [candidate for candidate in _NATIVE_CONV3D_DECODE_TILES if candidate < current]
    if not smaller:
        return None
    target_area = 0.65 * current * current
    for candidate in smaller:
        if candidate * candidate <= target_area:
            return candidate
    return smaller[0]


def stage_needs(
    plan: KVSRPlan,
    scale: float,
    device_kind: str,
    *,
    native_conv3d_decode: bool = False,
    element_bytes: int = _NATIVE_CONV3D_DEFAULT_ELEM_BYTES,
) -> dict[str, int]:
    """Bytes each stage holds at its peak: its weights and its tensors."""
    if plan.stream_blocks:
        stages = _stream_stage_needs(plan, scale)
        if native_conv3d_decode and device_kind == "cuda":
            # band_convolutions caps each Conv3d column buffer to CONV_BAND_COLUMNS_BYTES.
            stages["decode"] += _STREAM_CONV_BAND_COLUMNS_BYTES
        return stages
    latent_frames = (plan.window + 3) // 4
    segment_frames = min(plan.window, plan.vae_segment + 1)
    piece = plan.decode_tile
    if device_kind == "mps":
        # Metal also caches convolution workspace as tile sizes change. Its minimum
        # remains substantial even with small pieces.
        decode = MAC_DECODER_WORKSPACE * (0.85 + 0.15 * ((piece or 48) / 16) ** 2)
    elif native_conv3d_decode:
        vol2col = native_conv3d_vol2col_bytes(
            plan.decode_piece, segment_frames, element_bytes=element_bytes
        )
        decode = _NATIVE_CONV3D_DECODE_BASE_BYTES + _NATIVE_CONV3D_VOL2COL_SCALE * vol2col
    else:
        area = max(0.25, min(1.0, ((piece or 48) / DECODE_TILE_REF) ** 2))
        decode = DECODE_WORKSPACE * area * (0.75 + 0.25 * segment_frames / 5)
        decode += DECODE_TILE_ALLOC * area
    tensors = {
        "encode": int(ENCODE_WORKSPACE * (0.7 + 0.3 * segment_frames / 5)),
        "refine": int(REFINE_WORKSPACE * (0.6 + 0.4 * latent_frames / 5))
        + latent_frames * min(plan.attention_chunk, latent_frames * 1536) * 150_000,
        "decode": int(decode) + latent_frames * 25_000_000,
    }
    upscaler = UPSCALER_BYTES[upscaler_scale(scale)]
    weights = {
        "encode": VAE_ENCODER_BYTES,
        "refine": TRANSFORMER_BYTES + upscaler,
        "decode": VAE_DECODER_BYTES,
    }
    return {stage: weights[stage] + tensors[stage] for stage in weights}


def plan_need_bytes(
    plan: KVSRPlan,
    device_kind: str,
    scale: float,
    *,
    encode_extra: int = 0,
    native_conv3d_decode: bool = False,
    element_bytes: int = _NATIVE_CONV3D_DEFAULT_ELEM_BYTES,
) -> int:
    """The memory a plan needs at its peak on ``device_kind`` for a ``scale`` job."""
    stages = stage_needs(
        plan,
        scale,
        device_kind,
        native_conv3d_decode=native_conv3d_decode,
        element_bytes=element_bytes,
    )
    if plan.stream_blocks:
        if not plan.tiled_encode:
            stages["encode"] += encode_extra
        return int(max(stages.values()) * DISCRETE_OVERHEAD)
    tensors = max(
        stages["encode"] - VAE_ENCODER_BYTES,
        stages["refine"] - TRANSFORMER_BYTES - UPSCALER_BYTES[upscaler_scale(scale)],
        stages["decode"] - VAE_DECODER_BYTES,
    )
    if plan.staged:
        need = max(stages.values())
    elif plan.offload:
        # Everything waits in host memory; one stage's weights at a time on the device.
        need = max(stages.values())
    else:
        need = TRANSFORMER_BYTES + VAE_BYTES + UPSCALER_BYTES[upscaler_scale(scale)] + tensors
    if device_kind == "cuda":
        return int(need * DISCRETE_OVERHEAD) + (0 if plan.tiled_encode else encode_extra)
    return need + MAC_HOST_BYTES + (0 if plan.tiled_encode else encode_extra)


def _log_native_decode_tile_step_down(
    chosen_tile: int,
    preferred_tile: int,
    free_bytes: int,
    need_bytes: int,
    margin_bytes: int,
) -> None:
    logger.warning(
        "Kandinsky VSR 2.0 on gfx906 chose smaller decode_tile=%d (preferred %d) to fit "
        "%.2f GiB free VRAM (calibrated peak %.2f GiB + %.1f GiB margin; decode seams "
        "cost ~5 dB at tile 14).",
        chosen_tile,
        preferred_tile,
        free_bytes / _GIB,
        need_bytes / _GIB,
        margin_bytes / _GIB,
    )


def choose_native_decode_tile(
    plan: KVSRPlan,
    scale: float,
    free_bytes: int,
    *,
    margin_bytes: int = GFX906_NATIVE_DECODE_MARGIN_BYTES,
    encode_extra: int = 0,
    element_bytes: int = _NATIVE_CONV3D_DEFAULT_ELEM_BYTES,
    log_step_down: bool = True,
) -> KVSRPlan | None:
    """Return ``plan`` with the largest decode tile whose calibrated native-Conv3d peak
    plus ``margin_bytes`` fits ``free_bytes``, or ``None`` when no candidate tile fits."""
    budget = free_bytes - margin_bytes
    if budget <= 0:
        return None
    if plan.stream_blocks:
        need = plan_need_bytes(
            plan,
            "cuda",
            scale,
            encode_extra=encode_extra,
            native_conv3d_decode=True,
            element_bytes=element_bytes,
        )
        return plan if need <= free_bytes else None
    preferred_tile = (
        plan.decode_tile if plan.decode_tile > 0 else GFX906_NATIVE_PREFERRED_DECODE_TILE
    )
    candidates = [tile for tile in _NATIVE_CONV3D_DECODE_TILES if tile <= preferred_tile]
    if plan.decode_tile > 0 and plan.decode_tile not in candidates:
        candidates = [plan.decode_tile, *candidates]
    for tile in candidates:
        candidate = (
            plan
            if (tile == plan.decode_tile and not plan.decode_short_side)
            else replace(plan, decode_tile=tile, decode_short_side=0)
        )
        need = plan_need_bytes(
            candidate,
            "cuda",
            scale,
            encode_extra=encode_extra,
            native_conv3d_decode=True,
            element_bytes=element_bytes,
        )
        if need <= budget:
            if log_step_down and tile < preferred_tile:
                _log_native_decode_tile_step_down(
                    tile, preferred_tile, free_bytes, need, margin_bytes
                )
            return candidate
    return None


def plan_host_need_bytes(plan: KVSRPlan, device_kind: str, scale: float) -> int:
    """Available system RAM a plan needs on ``device_kind`` for a ``scale`` job."""
    if device_kind == "mps":
        return plan_need_bytes(plan, device_kind, scale)
    base = (
        _HOST_FRAMES_BASE_BYTES
        + (_HOST_FRAMES_33_EXTRA_BYTES if plan.window > 17 else 0)
        + (plan.chunk_windows - 1) * _HOST_CHUNK_WINDOW_EXTRA_BYTES
        + _HOST_HEADROOM_BYTES
    )
    if plan.offload:
        return base + TRANSFORMER_BYTES + VAE_BYTES + UPSCALER_BYTES[upscaler_scale(scale)]
    if plan.stream_blocks:
        need = base + _HOST_STREAM_WORKING_BYTES
        if plan.host_decode_cache:
            need += _HOST_DECODE_CACHE_BYTES
        return need
    return base


def smallest_host_plan(
    free_bytes: int,
    device_kind: str,
    scale: float,
    ladder: tuple[KVSRPlan, ...] | None = None,
    *,
    encode_extra: int = 0,
    native_conv3d_decode: bool = False,
    element_bytes: int = _NATIVE_CONV3D_DEFAULT_ELEM_BYTES,
) -> tuple[KVSRPlan, int] | None:
    """Among plans that fit ``free_bytes``, the one needing the least system RAM, or None."""
    steps = ladder or LADDERS[device_kind]
    fitting: list[KVSRPlan] = []
    for plan in steps:
        if native_conv3d_decode and device_kind == "cuda":
            if plan.stream_blocks:
                need = plan_need_bytes(
                    plan,
                    "cuda",
                    scale,
                    encode_extra=encode_extra,
                    native_conv3d_decode=True,
                    element_bytes=element_bytes,
                )
                if need <= free_bytes:
                    fitting.append(plan)
            elif plan.decode_tile > 0:
                adapted = choose_native_decode_tile(
                    plan,
                    scale,
                    free_bytes,
                    margin_bytes=GFX906_NATIVE_DECODE_MARGIN_BYTES,
                    encode_extra=encode_extra,
                    element_bytes=element_bytes,
                    log_step_down=False,
                )
                if adapted is not None:
                    fitting.append(adapted)
            else:
                need = plan_need_bytes(
                    plan,
                    "cuda",
                    scale,
                    encode_extra=encode_extra,
                    native_conv3d_decode=True,
                    element_bytes=element_bytes,
                )
                if need + GFX906_NATIVE_DECODE_MARGIN_BYTES <= free_bytes:
                    fitting.append(plan)
        else:
            need = plan_need_bytes(plan, device_kind, scale, encode_extra=encode_extra)
            if need <= free_bytes:
                fitting.append(plan)
    if not fitting:
        return None
    best = min(fitting, key=lambda p: plan_host_need_bytes(p, device_kind, scale))
    return best, plan_host_need_bytes(best, device_kind, scale)


def choose_plan(
    free_bytes: int,
    device_kind: str,
    scale: float,
    ladder: tuple[KVSRPlan, ...] | None = None,
    *,
    encode_extra: int = 0,
    host_extra: Callable[[KVSRPlan], int] | None = None,
    host_free_bytes: int | None = None,
    mac_budget: int | None = None,
    native_conv3d_decode: bool = False,
    element_bytes: int = _NATIVE_CONV3D_DEFAULT_ELEM_BYTES,
) -> tuple[KVSRPlan | None, int]:
    """The first plan of the ladder that fits ``free_bytes`` (including extra host buffers
    on Apple GPUs, and checking ``host_free_bytes`` on discrete GPUs) and its memory need,
    or ``(None, need of the smallest plan)``."""
    steps = ladder or LADDERS[device_kind]
    if not (native_conv3d_decode and device_kind == "cuda"):
        mps_budget = (
            (mac_budget_bytes() if mac_budget is None else int(mac_budget))
            if device_kind == "mps"
            else 0
        )
        smallest_need = 0
        for plan in steps:
            need = plan_need_bytes(plan, device_kind, scale, encode_extra=encode_extra)
            if device_kind == "mps" and host_extra is not None:
                need += host_extra(plan)
            if smallest_need == 0 or need < smallest_need:
                smallest_need = need
            if free_bytes < need or (device_kind == "mps" and need > mps_budget):
                continue
            if (
                host_free_bytes is not None
                and device_kind != "mps"
                and plan_host_need_bytes(plan, device_kind, scale) > host_free_bytes
            ):
                continue
            return plan, need
        return None, smallest_need

    margin = GFX906_NATIVE_DECODE_MARGIN_BYTES
    smallest_need = 0

    # Pass 1: keep plans that fit without stepping down below the measured-good decode tile (20).
    for plan in steps:
        need = plan_need_bytes(
            plan,
            "cuda",
            scale,
            encode_extra=encode_extra,
            native_conv3d_decode=True,
            element_bytes=element_bytes,
        )
        if smallest_need == 0 or need < smallest_need:
            smallest_need = need
        if not plan.stream_blocks and 0 < plan.decode_tile < GFX906_NATIVE_PREFERRED_DECODE_TILE:
            continue
        required = need if plan.stream_blocks else need + margin
        if free_bytes < required:
            continue
        if (
            host_free_bytes is not None
            and plan_host_need_bytes(plan, device_kind, scale) > host_free_bytes
        ):
            continue
        return plan, need

    # Pass 2: tile 20 / full tile did not fit free VRAM; pick the largest decode tile that
    # fits per the calibrated model + margin and log once about the smaller tile.
    best: tuple[int, int, KVSRPlan, int] | None = None
    for idx, plan in enumerate(steps):
        if plan.stream_blocks or plan.decode_tile <= 0:
            continue
        adapted = choose_native_decode_tile(
            plan,
            scale,
            free_bytes,
            margin_bytes=margin,
            encode_extra=encode_extra,
            element_bytes=element_bytes,
            log_step_down=False,
        )
        if adapted is None:
            smallest = replace(
                plan, decode_tile=_NATIVE_CONV3D_DECODE_TILES[-1], decode_short_side=0
            )
            floor_need = plan_need_bytes(
                smallest,
                "cuda",
                scale,
                encode_extra=encode_extra,
                native_conv3d_decode=True,
                element_bytes=element_bytes,
            )
            if smallest_need == 0 or floor_need < smallest_need:
                smallest_need = floor_need
            continue
        need = plan_need_bytes(
            adapted,
            "cuda",
            scale,
            encode_extra=encode_extra,
            native_conv3d_decode=True,
            element_bytes=element_bytes,
        )
        if smallest_need == 0 or need < smallest_need:
            smallest_need = need
        if (
            host_free_bytes is not None
            and plan_host_need_bytes(adapted, device_kind, scale) > host_free_bytes
        ):
            continue
        key = (adapted.decode_tile, -idx)
        if best is None or key > (best[0], best[1]):
            best = (adapted.decode_tile, -idx, adapted, need)

    if best is not None:
        _, _, chosen, chosen_need = best
        if 0 < chosen.decode_tile < GFX906_NATIVE_PREFERRED_DECODE_TILE:
            _log_native_decode_tile_step_down(
                chosen.decode_tile,
                GFX906_NATIVE_PREFERRED_DECODE_TILE,
                free_bytes,
                chosen_need,
                margin,
            )
        return chosen, chosen_need
    return None, smallest_need


def next_smaller_plan(
    plan: KVSRPlan,
    device_kind: str,
    scale: float,
    *,
    allow_storage_change: bool = True,
    ladder: tuple[KVSRPlan, ...] | None = None,
    host_free_bytes: int | None = None,
    native_conv3d_decode: bool = False,
    element_bytes: int = _NATIVE_CONV3D_DEFAULT_ELEM_BYTES,
) -> KVSRPlan | None:
    """The next plan on ``device_kind`` with strictly smaller graphics-memory need than
    ``plan``, or None when ``plan`` is already the smallest executable plan."""
    steps = ladder or LADDERS[device_kind]
    current = plan_need_bytes(
        plan,
        device_kind,
        scale,
        native_conv3d_decode=native_conv3d_decode,
        element_bytes=element_bytes,
    )
    candidates = tuple(
        step
        for step in steps
        if plan_need_bytes(
            step,
            device_kind,
            scale,
            native_conv3d_decode=native_conv3d_decode,
            element_bytes=element_bytes,
        )
        < current
    )
    for candidate in candidates:
        if not allow_storage_change and (candidate.staged, candidate.offload) != (
            plan.staged,
            plan.offload,
        ):
            continue
        if (
            host_free_bytes is not None
            and device_kind != "mps"
            and plan_host_need_bytes(candidate, device_kind, scale) > host_free_bytes
        ):
            continue
        return candidate
    if native_conv3d_decode and device_kind == "cuda" and not plan.stream_blocks:
        smaller_tile = next_smaller_native_decode_tile(plan.decode_piece)
        if smaller_tile is not None:
            return replace(plan, decode_tile=smaller_tile, decode_short_side=0)
    return None


def _piece_description(plan: KVSRPlan) -> str:
    if not plan.decode_tile:
        return ""
    sides = (
        f"{plan.decode_short_side}×{plan.decode_tile}"
        if plan.decode_short_side
        else plan.decode_tile
    )
    return f", decoder pieces of {sides} latent px"


def oom_exhausted(plan: KVSRPlan, device_kind: str) -> str:
    memory = "graphics memory" if device_kind == "cuda" else "memory"
    pieces = _piece_description(plan)
    return (
        f"Kandinsky VSR 2.0 ran out of {memory} even on its smallest memory plan "
        f"({plan.name}, windows of {plan.window} frames{pieces}). Close other programs that "
        "use the GPU, choose a smaller output size, or choose another video model."
    )


def refusal(
    free_bytes: int,
    need_bytes: int,
    device_kind: str,
    where: str,
    scale: float,
    *,
    plan: KVSRPlan | None = None,
    mac_budget: int | None = None,
    native_conv3d_decode: bool = False,
    element_bytes: int = _NATIVE_CONV3D_DEFAULT_ELEM_BYTES,
) -> str:
    memory = "graphics memory" if device_kind == "cuda" else "memory"
    smallest = min(
        LADDERS[device_kind],
        key=lambda p: plan_need_bytes(
            p,
            device_kind,
            scale,
            native_conv3d_decode=native_conv3d_decode,
            element_bytes=element_bytes,
        ),
    )
    requested = plan or smallest
    label = f"the {plan.name} plan" if plan else "its smallest plan"
    mps_budget = (
        (mac_budget_bytes() if mac_budget is None else int(mac_budget))
        if device_kind == "mps"
        else 0
    )
    if device_kind == "mps" and need_bytes > mps_budget:
        budget_gb = f"{mps_budget / 1e9:.1f}".rstrip("0").rstrip(".")
        return (
            f"Kandinsky VSR 2.0 needs about {need_bytes / 1e9:.1f} GB of memory for "
            f"{scale:g}x with {label} (windows of {requested.window} frames), exceeding "
            f"the fixed {budget_gb} GB Apple GPU memory budget. "
            "Choose a smaller output size. Use Per frame."
        )
    return (
        f"Kandinsky VSR 2.0 needs about {need_bytes / _GIB:.1f} GB of free {memory} for "
        f"{scale:g}x with {label} (windows of {requested.window} "
        f"frames); {free_bytes / _GIB:.1f} GB is free ({where}). Close other programs that "
        "use it. Use Per frame."
    )


def host_refusal(
    host_free_bytes: int,
    host_need_bytes: int,
    scale: float,
    *,
    plan: KVSRPlan,
) -> str:
    return (
        f"Kandinsky VSR 2.0 needs about {host_need_bytes / _GIB:.1f} GB of available system "
        f"memory for {scale:g}x with the {plan.name} plan (windows of {plan.window} frames); "
        f"{host_free_bytes / _GIB:.1f} GB is available. Close other programs. Use Per frame."
    )
