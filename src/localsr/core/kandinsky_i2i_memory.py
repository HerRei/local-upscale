"""Discrete GPU admission for Kandinsky I2I, shared by the supervisor and loader."""

from dataclasses import dataclass

GIB = 1024**3
HOST_STREAM_NEED_BYTES = 5 * GIB
HOST_STREAM_LIMIT_BYTES = 6 * GIB
TILED_VAE_WINDOW_THRESHOLD = 768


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

    def need_bytes(self, edge: int) -> int:
        if self.vae_tile_edge:
            return int(3.4 * GIB)
        if self.vae_band_rows:
            return int(5.5 * GIB)
        # RX 9060 XT phase 1 and 1024 px reserved-memory peaks, with area scaling.
        return int(max(12.0, 8.13 + 6.77 * (edge / 1024) ** 2) * GIB)


def plan_ladder() -> tuple[I2IMemoryPlan, ...]:
    return (
        I2IMemoryPlan("resident"),
        I2IMemoryPlan("stream_banded", block_slots=2, attention_queries=256, vae_band_rows=64),
        I2IMemoryPlan(
            "stream_tiled",
            block_slots=1,
            attention_queries=256,
            vae_band_rows=64,
            vae_tile_edge=512,
            tight_text=True,
        ),
    )


def resident_stream_text(free_bytes: int, total_bytes: int, cap_bytes: int = 0) -> bool:
    """Keep the resident path's existing placement threshold for phase 1."""
    budget = cap_bytes or min(
        int(total_bytes * 0.90), free_bytes - max(GIB, int(total_bytes * 0.08))
    )
    return budget < 13 * GIB


def choose_plan(free_bytes: int, edge: int) -> I2IMemoryPlan:
    plans = plan_ladder()
    for plan in plans:
        if plan.need_bytes(edge) <= free_bytes:
            return plan
    need = plans[-1].need_bytes(edge)
    raise MemoryError(
        f"Only {free_bytes / GIB:.2f} GiB VRAM is available. "
        f"Kandinsky I2I needs {need / GIB:.2f} GiB for a {edge} px edit. "
        "Close GPU apps and retry."
    )
