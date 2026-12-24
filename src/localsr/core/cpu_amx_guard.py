"""Keep oneDNN off Intel AMX when the CPU reports AMX without any tile palette.

Some virtual machines (Azure Hyper-V hosts with Xeon Platinum 8573C, as used by GitHub's
hosted Windows runners) set the AMX-TILE bit in CPUID leaf 7 and the AMX state bits in
XCR0, but report zero tile palettes in CPUID leaf 0x1D. oneDNN trusts the first two, picks
its AMX BRGEMM kernels for bfloat16 matmul, convolution and attention, and the first
``tilezero`` stops the process with ``0xc000001d`` (STATUS_ILLEGAL_INSTRUCTION). On such a
machine every bfloat16 CPU ``F.linear`` crashes the engine.

oneDNN reads ``ONEDNN_MAX_CPU_ISA`` once, before its first kernel, so capping it at
AVX-512 with bfloat16 here keeps bfloat16 on the CPU's working AVX-512 kernels. Machines
with real AMX (at least one palette) and machines without AMX are left alone.

Upstream: https://github.com/actions/runner-images/issues/14483 (the CPUID bug),
https://github.com/uxlfoundation/oneDNN/issues/5689 (closed as a hypervisor bug; the
palette check in https://github.com/uxlfoundation/oneDNN/pull/5801 was not merged).
"""

from __future__ import annotations

import ctypes
import os
import platform
import sys
from collections.abc import Callable

CAP_ENV = "ONEDNN_MAX_CPU_ISA"
# Older oneDNN releases read this name; a value set by the user under either name wins.
LEGACY_CAP_ENV = "DNNL_MAX_CPU_ISA"
CAP_VALUE = "AVX512_CORE_BF16"

_AMX_TILE_EDX_BIT = 1 << 24  # CPUID.(EAX=7,ECX=0):EDX
_OSXSAVE_ECX_BIT = 1 << 27  # CPUID.(EAX=1):ECX
_XCR0_AMX_BITS = (1 << 17) | (1 << 18)  # XTILECFG and XTILEDATA

Cpuid = Callable[[int, int], tuple[int, int, int, int]]

# Windows x64 calling convention: void cpuid(uint32 leaf, uint32 subleaf, uint32 out[4])
# and uint64 xgetbv(uint32 index).
_CPUID_CODE = bytes.fromhex(
    "53"  # push rbx
    "89c8"  # mov eax, ecx
    "89d1"  # mov ecx, edx
    "0fa2"  # cpuid
    "418900"  # mov [r8], eax
    "41895804"  # mov [r8+4], ebx
    "41894808"  # mov [r8+8], ecx
    "4189500c"  # mov [r8+12], edx
    "5b"  # pop rbx
    "c3"  # ret
)
_XGETBV_CODE = bytes.fromhex(
    "0f01d0"  # xgetbv (index in ecx)
    "48c1e220"  # shl rdx, 32
    "4809d0"  # or rax, rdx
    "c3"  # ret
)


class _Code:
    """A few bytes of machine code in a read-execute page (never writable and executable)."""

    def __init__(self, code: bytes) -> None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.VirtualAlloc.restype = ctypes.c_void_p
        kernel32.VirtualAlloc.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        kernel32.VirtualProtect.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32]
        self._kernel32 = kernel32
        # MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE; then PAGE_EXECUTE_READ.
        self.address = kernel32.VirtualAlloc(None, len(code), 0x3000, 0x04)
        if not self.address:
            raise OSError("VirtualAlloc failed")
        ctypes.memmove(self.address, code, len(code))
        old = ctypes.c_uint32()
        if not kernel32.VirtualProtect(self.address, len(code), 0x20, ctypes.byref(old)):
            self.close()
            raise OSError("VirtualProtect failed")

    def close(self) -> None:
        if self.address:
            self._kernel32.VirtualFree(self.address, 0, 0x8000)  # MEM_RELEASE
            self.address = 0


def read_cpu() -> tuple[Cpuid, int] | None:
    """The CPUID leaves the check needs and XCR0, or None off x86-64 Windows.

    Only Windows is read: the crash was found and its fix proven there. Linux guests on the
    same hosts may well be affected too, but nothing here has been run on one.
    """
    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        return None
    leaves: dict[tuple[int, int], tuple[int, int, int, int]] = {}
    xcr0 = 0
    code = _Code(_CPUID_CODE)
    try:
        raw = ctypes.CFUNCTYPE(
            None, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
        )(code.address)

        def read(leaf: int) -> tuple[int, int, int, int]:
            out = (ctypes.c_uint32 * 4)()
            raw(leaf, 0, out)
            leaves[(leaf, 0)] = (out[0], out[1], out[2], out[3])
            return leaves[(leaf, 0)]

        max_leaf = read(0)[0]
        for leaf in (1, 7, 0x1D):
            if leaf <= max_leaf:
                read(leaf)
    finally:
        code.close()
    if leaves.get((1, 0), (0, 0, 0, 0))[2] & _OSXSAVE_ECX_BIT:
        code = _Code(_XGETBV_CODE)
        try:
            xcr0 = int(ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint32)(code.address)(0))
        finally:
            code.close()

    def cpuid(leaf: int, subleaf: int = 0) -> tuple[int, int, int, int]:
        return leaves.get((leaf, subleaf), (0, 0, 0, 0))

    return cpuid, xcr0


def amx_without_palette(cpuid: Cpuid, xcr0: int) -> bool:
    """Whether AMX is advertised (CPUID leaf 7 and XCR0) but leaf 0x1D has no palette."""
    max_leaf = cpuid(0, 0)[0]
    if max_leaf < 7 or not cpuid(7, 0)[3] & _AMX_TILE_EDX_BIT:
        return False
    if xcr0 & _XCR0_AMX_BITS != _XCR0_AMX_BITS:
        return False  # oneDNN already treats AMX as unavailable
    return max_leaf < 0x1D or cpuid(0x1D, 0)[0] < 1


def apply(reader: Callable[[], tuple[Cpuid, int] | None] | None = None) -> str | None:
    """Cap oneDNN below AMX on a CPU whose AMX can't run; returns the cap it set, if any.

    It must run before the process's first oneDNN kernel; ``localsr/__init__.py`` calls it.
    """
    if os.environ.get(CAP_ENV) or os.environ.get(LEGACY_CAP_ENV):
        return None
    try:
        cpu = (reader or read_cpu)()
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if cpu is None or not amx_without_palette(*cpu):
        return None
    os.environ[CAP_ENV] = CAP_VALUE
    return CAP_VALUE
