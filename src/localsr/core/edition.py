"""Which limited edition this engine is, without importing torch (the handshake stays light)."""

from __future__ import annotations

import os
import platform
import sys

# Features the Intel Mac edition never lists. Its build leaves the native editing runtime
# (sd-cli) out (scripts/build_tauri_preview.py, supports_edit_runtime) and PyTorch 2.2 cannot
# run the Kandinsky 5 edit runtime, so the Edit task, its options and Expand are absent the way
# any missing engine feature is (docs/design/080-ui.md W-32) rather than offered and failing.
# The Windows on ARM edition has no editing runtime either and leaves out the same features.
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


def is_windows_arm_edition(
    *,
    sys_platform: str | None = None,
    machine: str | None = None,
) -> bool:
    """Whether this runtime is the Windows on ARM (Snapdragon, Labs) edition. Its build leaves
    the editing runtime out like the Intel Mac one (build_tauri_preview.supports_edit_runtime);
    an x64 engine under emulation on an ARM PC reports AMD64 and keeps its runtime."""
    if os.environ.get("LOCALSR_EDITION", "").strip().lower() == "windows-arm":
        return True
    plat = sys.platform if sys_platform is None else sys_platform
    arch = (platform.machine() if machine is None else machine).lower()
    return plat == "win32" and arch in {"arm64", "aarch64"}


def missing_features() -> tuple[str, ...]:
    """The engine features this edition never lists: none outside the limited editions."""
    if is_intel_mac_edition() or is_windows_arm_edition():
        return INTEL_MAC_MISSING_FEATURES
    return ()
