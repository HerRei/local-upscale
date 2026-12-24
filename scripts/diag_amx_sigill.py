"""Lane 513 diagnostic: CPUID/XCR0 dump and bf16 CPU ops with and without the oneDNN cap."""

import ctypes
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from localsr.core import cpu_amx_guard as g  # noqa: E402

OPS = {
    "linear_bf16_3x256": (
        "x=torch.randn(3,256,dtype=torch.bfloat16);w=torch.randn(32,256,dtype=torch.bfloat16);"
        "y=F.linear(x,w)"
    ),
    "linear_bf16_256x1024": (
        "x=torch.randn(256,1024,dtype=torch.bfloat16);w=torch.randn(1024,1024,dtype=torch.bfloat16);"
        "y=F.linear(x,w)"
    ),
    "autocast_conv_linear": (
        "m=torch.nn.Sequential(torch.nn.Conv2d(8,32,3,padding=1),torch.nn.Flatten(2));"
        "l=torch.nn.Linear(64,64)\n"
        "with torch.no_grad(), torch.autocast('cpu'):\n"
        "    y=l(m(torch.randn(1,8,8,8)))"
    ),
    "sdpa_bf16": (
        "q=torch.randn(1,4,128,64,dtype=torch.bfloat16);y=F.scaled_dot_product_attention(q,q,q)"
    ),
    "linear_fp16": (
        "x=torch.randn(64,256,dtype=torch.float16);w=torch.randn(64,256,dtype=torch.float16);"
        "y=F.linear(x,w)"
    ),
    "linear_fp32": "x=torch.randn(64,256);w=torch.randn(64,256);y=F.linear(x,w)",
    "conv_fp32": "y=torch.nn.functional.conv2d(torch.randn(1,8,32,32),torch.randn(16,8,3,3))",
}

CHECK = (
    "\nref=None\n"
    "import math\n"
    "print('RESULT', y.dtype, float(y.float().abs().mean()))\n"
)


def child(op: str, mode: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in (g.CAP_ENV, g.LEGACY_CAP_ENV)}
    env["ONEDNN_VERBOSE"] = "1"
    prelude = "import torch\nimport torch.nn.functional as F\n"
    if mode.startswith("env:"):
        env[g.CAP_ENV] = mode[4:]
    elif mode == "guard_after_torch_import":
        prelude += (
            f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r})\n"
            "from localsr.core import cpu_amx_guard\n"
            "print('GUARD', cpu_amx_guard.apply())\n"
        )
    code = prelude + OPS[op] + CHECK
    proc = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=300
    )
    lines = (proc.stdout + proc.stderr).splitlines()
    impl = [ln for ln in lines if ",exec,cpu," in ln and ("matmul" in ln or "conv" in ln or "inner_product" in ln)]
    isa = [ln for ln in lines if ",info,cpu,isa:" in ln]
    return {
        "op": op,
        "mode": mode,
        "rc": proc.returncode & 0xFFFFFFFF,
        "rc_hex": hex(proc.returncode & 0xFFFFFFFF),
        "isa": isa[:1],
        "kernels": impl[:4],
        "result": [ln for ln in lines if ln.startswith(("RESULT", "GUARD"))],
    }


def dump_cpuid() -> dict:
    if not g._is_x86_64() or sys.platform not in ("win32", "linux"):
        return {"skipped": platform.machine()}
    windows = sys.platform == "win32"
    code = g._Code(g._WIN64_CPUID if windows else g._SYSV_CPUID)
    raw = code.function(
        ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32))
    )
    out = {}
    for leaf, sub in ((0, 0), (1, 0), (7, 0), (7, 1), (0xD, 0), (0xD, 17), (0xD, 18), (0x1D, 0), (0x1D, 1), (0x1E, 0)):
        regs = (ctypes.c_uint32 * 4)()
        raw(leaf, sub, regs)
        out[f"{leaf:#x}.{sub}"] = [f"{r:#010x}" for r in regs]
    code.close()
    cpu = g.read_cpu()
    out["xcr0"] = hex(cpu[1]) if cpu else None
    out["amx_without_palette"] = g.amx_without_palette(*cpu) if cpu else None
    return out


def main() -> int:
    import torch

    caps = torch.cpu.get_capabilities()
    info = {
        "platform": platform.platform(),
        "processor": platform.processor(),
        "torch": torch.__version__,
        "cpu_capability": torch.backends.cpu.get_cpu_capability(),
        "torch_amx_flags": {k: v for k, v in caps.items() if "amx" in k or k == "avx512_bf16"},
        "cpuid": dump_cpuid(),
    }
    print(json.dumps(info, indent=1), flush=True)
    modes = ["default", "env:AVX512_CORE_BF16", "env:AVX10_1_512", "guard_after_torch_import"]
    rows = []
    for op in OPS:
        for mode in modes:
            row = child(op, mode)
            rows.append(row)
            print(json.dumps(row), flush=True)
    print("SUMMARY")
    for row in rows:
        print(f"{row['op']:24s} {row['mode']:26s} rc={row['rc_hex']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
