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


MIN_APPLE_GPU_MACOS_MAJOR = 15
# Darwin 24.x = macOS 15 Sequoia; Darwin 23.x = macOS 14 Sonoma.
MIN_APPLE_GPU_DARWIN_MAJOR = 24

LEGACY_APPLE_SILICON_MACOS_REASON = (
    "Apple GPU and Neural Engine acceleration require macOS 15 or newer. "
    "LocalSR is using the CPU on this Mac. Update macOS to enable GPU acceleration."
)


def _version_digits(raw: str) -> tuple[int, ...]:
    parts: list[int] = []
    for part in raw.split("."):
        if part.isdigit():
            parts.append(int(part))
        else:
            break
    return tuple(parts)


def macos_version_tuple(*, mac_ver: str | None = None) -> tuple[int, ...]:
    """Parse macOS release version digits without importing torch."""
    if mac_ver is None:
        try:
            raw = platform.mac_ver()[0]
        except (OSError, ValueError):
            return ()
    else:
        raw = mac_ver
    if not raw:
        return ()
    return _version_digits(raw)


def is_legacy_apple_silicon_macos(
    *,
    sys_platform: str | None = None,
    machine: str | None = None,
    mac_ver: str | None = None,
) -> bool:
    """Whether this is Apple Silicon on macOS < 15 (Sonoma or older).

    PyTorch 2.15's MPS backend aborts with SIGABRT on macOS 14 because
    -[MPSNDArray arrayViewWithShape:strides:] requires macOS 15 (#350).
    Falls back to the Darwin kernel major version on real macOS if SystemVersion.plist
    is unreadable, failing closed on real macOS while leaving non-macOS test hosts
    that mock only sys.platform unaffected.
    """
    plat = sys.platform if sys_platform is None else sys_platform
    arch = (platform.machine() if machine is None else machine).lower()
    if plat != "darwin" or arch not in {"arm64", "aarch64"}:
        return False
    if is_intel_mac_edition(sys_platform=plat, machine=arch):
        return False
    ver = macos_version_tuple(mac_ver=mac_ver)
    if ver:
        return ver[0] < MIN_APPLE_GPU_MACOS_MAJOR
    if mac_ver is not None:
        return True
    if hasattr(os, "uname"):
        info = os.uname()
        if info.sysname == "Darwin":
            rel = _version_digits(info.release)
            return not rel or rel[0] < MIN_APPLE_GPU_DARWIN_MAJOR
    return False


def missing_features() -> tuple[str, ...]:
    """The engine features this edition never lists: none outside the limited editions."""
    if is_intel_mac_edition() or is_windows_arm_edition():
        return INTEL_MAC_MISSING_FEATURES
    return ()
