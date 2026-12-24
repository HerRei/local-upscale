# The human-facing version string; PEP 440 normalizes it to 0.8.0b0. The release
# checks compare it with pyproject.toml, the npm/Cargo/Tauri versions and the tag.
__version__ = "0.8.0-beta"

# Before any model code can start oneDNN: CPUs that advertise Intel AMX without a tile
# palette (some Azure VMs) crash every bfloat16 CPU matmul on oneDNN's AMX kernels.
from localsr.core import cpu_amx_guard as _cpu_amx_guard  # noqa: E402

_cpu_amx_guard.apply()
