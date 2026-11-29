"""Reflections with the real patched runtime and WindowSeat Q2, when a machine has them.

Set LOCALSR_DEREFLECT_BUNDLE to a folder holding windowseat_q2's three files under their catalog
names (windowseat-2509-Q2_K-mix-imat.gguf, qwen_image_vae.safetensors and
windowseat_prompt_embeds.sdcond), and build the runtime with scripts/build_edit_runtime.py. The
test runs one 768 px tile on the GPU (Metal on a Mac, the selected CUDA/ROCm card elsewhere):
several GB of memory and about 12 s on a 16 GB graphics card, 3 minutes on a 16 GB M1 Pro
(the suite stops a test after 300 s). Without the variable it is skipped.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from localsr.core import dereflect

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = os.environ.get("LOCALSR_DEREFLECT_BUNDLE", "")


@pytest.mark.skipif(not BUNDLE, reason="set LOCALSR_DEREFLECT_BUNDLE to run WindowSeat Q2 for real")
def test_windowseat_q2_removes_a_reflection_with_the_patched_runtime(monkeypatch, tmp_path):
    # The edit guard runs from this checkout, whatever localsr the interpreter has installed.
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    device = "mps" if dereflect.sys.platform == "darwin" else "cuda:0"
    if device == "mps" and "windowseat_q2" not in dereflect.UNIFIED_PEAKS:
        pytest.fail("windowseat_q2 has no Mac measurement in dereflect.UNIFIED_PEAKS")
    assert dereflect.feature_available()
    # Through a window: a smooth scene, and over its left half a blurred reflection of bright
    # window bars added in linear light, as the synthetic test set of the prototype was made.
    y, x = np.mgrid[0:768, 0:768].astype(np.float32)
    scene = np.stack([0.15 + 0.35 * x / 768, 0.2 + 0.2 * y / 768, 0.3 - 0.1 * x / 768], axis=-1)
    bars = ((x // 48) % 2 == 0) & ((y // 96) % 3 != 0)
    reflection = np.where(bars, 0.5, 0.05)[..., None] * np.ones(3, np.float32)
    reflection[:, 384:] = 0
    from PIL import ImageFilter

    blurred = Image.fromarray((reflection * 255).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(2)
    )
    linear = scene**2.2 + (np.asarray(blurred, np.float32) / 255) ** 2.2 * 0.45
    picture = np.clip(linear, 0, 1) ** (1 / 2.2)
    seen = []
    result = dereflect.run_stage(
        picture,
        "windowseat_q2",
        Path(BUNDLE),
        device,
        threading.Event(),
        scratch=str(tmp_path),
        on_tile=lambda done, total: seen.append((done, total)),
        log=seen.append,
    )
    Image.fromarray((result * 255).round().astype(np.uint8)).save(tmp_path / "result.png")
    assert result.shape == picture.shape and np.isfinite(result).all()
    assert seen[:2] == [(0, 1), (1, 1)]
    # The model changed the photo, most where the reflection was.
    change = np.abs(result - picture).mean(axis=2)
    assert change.mean() > 0.01
    assert change[:, :384].mean() > 1.5 * change[:, 384:].mean()
    assert not list(tmp_path.glob("localsr-dereflect-*"))
