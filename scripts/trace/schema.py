"""Unified trace summary schema, Markdown table formatting, and Perfetto writer."""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def sanitize_model_name(model_name_or_path: str) -> str:
    """Return a safe basename/identifier without directory or home paths."""
    raw = str(model_name_or_path or "unknown").strip()
    if not raw:
        return "unknown"
    name = Path(raw.replace("\\", "/")).name
    for suffix in (".safetensors", ".pth", ".pt", ".ckpt", ".onnx", ".mlmodelc"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name or "unknown"


@dataclass
class TraceSummary:
    """Normalized summary metrics shared across all LocalSR trace backends."""

    platform: str
    backend: str
    model: str
    tiles: int
    window_ms: float
    accel_busy_pct: float | None
    tile_gap_median_ms: float
    tile_gap_total_ms: float
    kernels_or_encoders_per_tile: float | str
    copies_per_tile: str
    placement: str
    memory_peak_mb: float | None
    gap_attribution: list[dict[str, Any]] = field(default_factory=list)
    memory_peak: dict[str, Any] = field(default_factory=dict)
    tile_wall_ms: dict[str, float] = field(default_factory=dict)
    artifact_sizes_mb: dict[str, float] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_core_row(self) -> dict[str, Any]:
        """Return the core 12-field schema row."""
        return {
            "platform": self.platform,
            "backend": self.backend,
            "model": self.model,
            "tiles": self.tiles,
            "window_ms": self.window_ms,
            "accel_busy_pct": self.accel_busy_pct,
            "tile_gap_median_ms": self.tile_gap_median_ms,
            "tile_gap_total_ms": self.tile_gap_total_ms,
            "kernels_or_encoders_per_tile": self.kernels_or_encoders_per_tile,
            "copies_per_tile": self.copies_per_tile,
            "placement": self.placement,
            "memory_peak_mb": self.memory_peak_mb,
        }

    def to_dict(self) -> dict[str, Any]:
        """Return the full JSON-serializable summary dictionary."""
        return {
            **self.to_core_row(),
            "gap_attribution": self.gap_attribution,
            "memory_peak": self.memory_peak,
            "tile_wall_ms": self.tile_wall_ms,
            "artifact_sizes_mb": self.artifact_sizes_mb,
            "extra": self.extra,
        }


def _fmt_num(val: float | str | None, digits: int = 1) -> str:
    if val is None:
        return "n/a"
    if isinstance(val, str):
        return val
    return f"{val:.{digits}f}"


def format_markdown_table(summaries: list[TraceSummary]) -> str:
    """Format one or more TraceSummary entries as the standard 11-column Markdown table."""
    lines = [
        "| platform | backend | model | tiles | window ms | accel busy % | "
        "tile gap median ms (total) | kernels / tile | copies / tile | placement | peak mem MB |",
        "|---|---|---|---:|---:|---:|---|---:|---|---|---:|",
    ]
    for s in summaries:
        gap_str = f"{s.tile_gap_median_ms:.2f} ({s.tile_gap_total_ms:.1f})"
        lines.append(
            f"| `{s.platform}` | `{s.backend}` | `{s.model}` | {s.tiles} | "
            f"{s.window_ms:.1f} | {_fmt_num(s.accel_busy_pct)} | {gap_str} | "
            f"{_fmt_num(s.kernels_or_encoders_per_tile)} | {s.copies_per_tile} | "
            f"{s.placement} | {_fmt_num(s.memory_peak_mb)} |"
        )
    return "\n".join(lines)


def format_markdown_report(summaries: list[TraceSummary]) -> str:
    """Format the summary table plus gap attribution and memory/wall breakdowns."""
    parts = [format_markdown_table(summaries)]
    for s in summaries:
        details: list[str] = []
        if s.tile_wall_ms:
            wall = ", ".join(f"{k}={v:.2f}" for k, v in s.tile_wall_ms.items())
            details.append(f"- **tile_wall_ms**: {wall}")
        if s.memory_peak:
            mem = ", ".join(f"{k}={v}" for k, v in s.memory_peak.items())
            details.append(f"- **memory_peak**: {mem}")
        if s.gap_attribution:
            top = "; ".join(
                f"{g.get('source', '?')} ({g.get('gaps', 0)} gaps, {g.get('ms', 0.0):.1f} ms)"
                for g in s.gap_attribution[:5]
            )
            details.append(f"- **gap_attribution**: {top}")
        if s.artifact_sizes_mb:
            arts = ", ".join(f"{k}={v:.3f} MB" for k, v in s.artifact_sizes_mb.items())
            details.append(f"- **artifacts**: {arts}")
        if details:
            parts.append(f"\n### {s.backend} ({s.model})\n" + "\n".join(details))
    return "\n".join(parts) + "\n"


def write_summary(out_dir: Path, summaries: TraceSummary | list[TraceSummary]) -> tuple[Path, Path]:
    """Write ``summary.json`` and ``summary.md`` inside ``out_dir``."""
    items = [summaries] if isinstance(summaries, TraceSummary) else list(summaries)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "summary.json"
    md_path = out_dir / "summary.md"
    payload: Any = items[0].to_dict() if len(items) == 1 else [item.to_dict() for item in items]
    json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(format_markdown_report(items), encoding="utf-8")
    return json_path, md_path


def write_perfetto_trace(
    out_path: Path,
    events: list[dict[str, Any]],
    *,
    display_time_unit: str = "ms",
    metadata: dict[str, Any] | None = None,
    max_mb: float = 50.0,
) -> float:
    """Write a gzipped Chrome/Perfetto JSON trace and enforce the size cap."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc: dict[str, Any] = {"traceEvents": events, "displayTimeUnit": display_time_unit}
    if metadata:
        doc.update(metadata)
    with gzip.open(out_path, "wt", encoding="utf-8") as handle:
        json.dump(doc, handle)
    size_mb = out_path.stat().st_size / (1024 * 1024)
    if size_mb > max_mb:
        raise RuntimeError(
            f"Compressed trace {out_path.name} is {size_mb:.1f} MB (exceeds {max_mb:.1f} MB limit)"
        )
    return round(size_mb, 3)
