"""The speeds this computer has measured, per catalog model, for the model library."""

from __future__ import annotations

from localsr.core.model_catalog import CATALOG_BY_ID
from localsr.core.speed_table import SpeedTable


def model_speeds(request: str, table: SpeedTable | None = None) -> list[dict[str, object]]:
    """One speed per catalog model measured under `request` (device, precision and Neural
    Engine setting, as the speed table keys them), the newest when several backends ran it.

    A subject that is not a single catalog model is left out: a custom checkpoint's
    `step:file` name, and a `model+face` pair, which measures the two together.
    """
    entries = (table if table is not None else SpeedTable()).entries(request)
    speeds: dict[str, dict[str, object]] = {}
    for entry in entries:
        model = CATALOG_BY_ID.get(entry["subject"])
        if model is None or model.model_id in speeds:
            continue
        speeds[model.model_id] = {
            "model_id": model.model_id,
            # A fixed-size step (DDColor) is stored per run, every other one per megapixel.
            "unit": "run" if model.architecture == "DDColor" else "megapixel",
            "seconds": float(entry["seconds"]),
            "backend": entry["backend"],
            "updated": float(entry["updated"]),
        }
    return list(speeds.values())
