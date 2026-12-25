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
import mmap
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

# void cpuid(uint32 leaf, uint32 subleaf, uint32 out[4]) and uint64 xgetbv(uint32 index).
_WIN64_CPUID = bytes.fromhex(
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
_SYSV_CPUID = bytes.fromhex(
    "53"  # push rbx
    "4989d0"  # mov r8, rdx
    "89f8"  # mov eax, edi
    "89f1"  # mov ecx, esi
    "0fa2"  # cpuid
    "418900"  # mov [r8], eax
    "41895804"  # mov [r8+4], ebx
    "41894808"  # mov [r8+8], ecx
    "4189500c"  # mov [r8+12], edx
    "5b"  # pop rbx
    "c3"  # ret
)
_XGETBV_TAIL = bytes.fromhex(
    "0f01d0"  # xgetbv
    "48c1e220"  # shl rdx, 32
    "4809d0"  # or rax, rdx
    "c3"  # ret
)
_WIN64_XGETBV = _XGETBV_TAIL  # the index is already in ecx
_SYSV_XGETBV = bytes.fromhex("89f9") + _XGETBV_TAIL  # mov ecx, edi


class _Code:
    """A few bytes of machine code in executable memory, freed on close."""

    def __init__(self, code: bytes) -> None:
        self.size = len(code)
        self._address = 0
        self._map: mmap.mmap | None = None
        if sys.platform == "win32":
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
            address = kernel32.VirtualAlloc(None, self.size, 0x3000, 0x04)
            if not address:
                raise OSError("VirtualAlloc failed")
            self._address = address
            ctypes.memmove(address, code, self.size)
            old = ctypes.c_uint32()
            if not kernel32.VirtualProtect(address, self.size, 0x20, ctypes.byref(old)):
                self.close()
                raise OSError("VirtualProtect failed")
        else:
            prot = mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC
            self._map = mmap.mmap(-1, mmap.PAGESIZE, prot=prot)
            self._map.write(code)
            self._view = ctypes.c_char.from_buffer(self._map)
            self._address = ctypes.addressof(self._view)

    def function(self, prototype):
        return prototype(self._address)

    def close(self) -> None:
        if sys.platform == "win32":
            if self._address:
                self._kernel32.VirtualFree(self._address, 0, 0x8000)  # MEM_RELEASE
        elif self._map is not None:
            del self._view
            self._map.close()
            self._map = None
        self._address = 0


def _is_x86_64() -> bool:
    return platform.machine().lower() in {"amd64", "x86_64"}


def read_cpu() -> tuple[Cpuid, int] | None:
    """CPUID as a function and XCR0, or None where they can't be read here."""
    if not _is_x86_64() or sys.platform not in {"win32", "linux"}:
        return None
    windows = sys.platform == "win32"
    cpuid_code = _Code(_WIN64_CPUID if windows else _SYSV_CPUID)
    xgetbv_code: _Code | None = None
    try:
        raw = cpuid_code.function(
            ctypes.CFUNCTYPE(
                None, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
            )
        )
        cache: dict[tuple[int, int], tuple[int, int, int, int]] = {}

        def cpuid(leaf: int, subleaf: int = 0) -> tuple[int, int, int, int]:
            key = (leaf, subleaf)
            if key not in cache:
                out = (ctypes.c_uint32 * 4)()
                raw(leaf, subleaf, out)
                cache[key] = (out[0], out[1], out[2], out[3])
            return cache[key]

        # Read every leaf the decision needs now, so the code pages can be freed.
        max_leaf = cpuid(0)[0]
        for leaf in (1, 7, 0x1D):
            if leaf <= max_leaf:
                cpuid(leaf)
        xcr0 = 0
        if cpuid(1)[2] & _OSXSAVE_ECX_BIT:
            xgetbv_code = _Code(_WIN64_XGETBV if windows else _SYSV_XGETBV)
            xcr0 = int(xgetbv_code.function(ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint32))(0))
    finally:
        cpuid_code.close()
        if xgetbv_code is not None:
            xgetbv_code.close()

    def cached(leaf: int, subleaf: int = 0) -> tuple[int, int, int, int]:
        return cache.get((leaf, subleaf), (0, 0, 0, 0))

    return cached, xcr0


def amx_without_palette(cpuid: Cpuid, xcr0: int) -> bool:
    """Whether AMX is advertised (CPUID leaf 7 and XCR0) but leaf 0x1D has no palette."""
    max_leaf = cpuid(0, 0)[0]
    if max_leaf < 7 or not cpuid(7, 0)[3] & _AMX_TILE_EDX_BIT:
        return False
    if xcr0 & _XCR0_AMX_BITS != _XCR0_AMX_BITS:
        return False  # oneDNN already treats AMX as unavailable
    return max_leaf < 0x1D or cpuid(0x1D, 0)[0] < 1


def apply(reader: Callable[[], tuple[Cpuid, int] | None] = read_cpu) -> str | None:
    """Cap oneDNN below AMX on a CPU whose AMX can't run; returns the cap it set, if any."""
    if os.environ.get(CAP_ENV) or os.environ.get(LEGACY_CAP_ENV):
        return None
    try:
        cpu = reader()
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if cpu is None or not amx_without_palette(*cpu):
        return None
    os.environ[CAP_ENV] = CAP_VALUE
    return CAP_VALUE
