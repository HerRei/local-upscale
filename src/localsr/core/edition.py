"""Which limited edition this engine is, without importing torch (the handshake stays light)."""

from __future__ import annotations

import os
import platform
import sys

# Features the Intel Mac edition never lists. Its build leaves the native editing runtime
# (sd-cli) out (scripts/build_tauri_preview.py, supports_edit_runtime) and PyTorch 2.2 cannot
# run the Kandinsky 5 edit runtime, so the Edit task, its options and Expand are absent the way
# any missing engine feature is (docs/design/080-ui.md W-32) rather than offered and failing.
INTEL_MAC_MISSING_FEATURES: tuple[str, ...] = (
    "image_edit",
    "edit_placement",
    "edit_memory_preview",
    "edit_expert",
    "edit_lightning",
    "edit_mask",
    "edit_references",
    "edit_expand",
    "edit_cpu_fallback",
)


def is_intel_mac_edition(
    *,
    sys_platform: str | None = None,
    machine: str | None = None,
) -> bool:
    """Whether this runtime is the Intel Mac (macOS x86_64) CPU-only Labs edition."""
    if os.environ.get("LOCALSR_EDITION", "").strip().lower() == "macos-intel":
        return True
    plat = sys.platform if sys_platform is None else sys_platform
    arch = (platform.machine() if machine is None else machine).lower()
    return plat == "darwin" and arch in {"x86_64", "amd64"}
