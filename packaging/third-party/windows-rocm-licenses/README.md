# Licences of the Windows ROCm engine's AMD runtime

The Windows ROCm edition (`windows-x86_64-rocm`) ships AMD's ROCm 10.2.0 runtime from the
`rocm-sdk-core`, `rocm-sdk-libraries` and `rocm-sdk-device-gfx*` wheels and AMD's torch 2.15.0
and torchvision 0.29.2 builds (`requirements/locks/windows-x86_64-rocm.txt`). Those wheels carry
no licence files apart from Comgr's and hipcc's, so these are the licence files of the projects at
the commits AMD built from, which the wheel's `_rocm_sdk_core/share/therock/therock_manifest.json`
records (TheRock `9a27442c51d1857d642a0990bdd5de19a55226aa`). The frozen engine carries them in
`_internal/licenses/windows-rocm/`.

| File | Project and files it covers | Source |
| --- | --- | --- |
| `clr.txt` | CLR: the HIP runtime (`amdhip64_7.dll`) and HIPRTC (`hiprtc0717.dll`, `hiprtc-builtins0717.dll`) | ROCm/rocm-systems `43fa692e568e65a1fb84f2d1c74415b042839f10`, `projects/clr/LICENSE.md` |
| `hip.txt` | HIP headers built into the runtime | same commit, `projects/hip/LICENSE.md` |
| `kpack.txt` | rocm-kpack (`rocm_kpack.dll`, the `.kpack` readers) | same commit, `shared/kpack/LICENSE` |
| `device-libs.txt` | ROCm Device Libraries (`lib/llvm/amdgcn/bitcode/*.bc`) | ROCm/llvm-project `bdc35841c97ff51400273b91d7bc05c96e19c2d9`, `amd/device-libs/LICENSE.TXT` |
| `hipblas.txt`, `hipblaslt.txt`, `hipfft.txt`, `hiprand.txt`, `hipsolver.txt`, `hipsparse.txt`, `miopen.txt`, `rocblas.txt`, `rocfft.txt`, `rocrand.txt`, `rocsolver.txt`, `rocsparse.txt`, `composablekernel.txt` (MIOpen's `MIOpenCKGroupedConv_gfx*.dll`), `hipdnn.txt` (`hipdnn_backend.dll`, the `hipdnn_plugins`), `origami.txt` | the math libraries, their Tensile kernels and kernel packs | ROCm/rocm-libraries `8faffed0f978198ccf6fcfbd57e8db6afc83f35f`, `projects/<name>/LICENSE.md` (`projects/hipdnn/LICENSE`, `shared/origami/LICENSE.md`) |
| `openblas.txt`, `openblas-lapack.txt` | OpenBLAS with its reference LAPACK (`rocm-openblas.dll`) | OpenMathLib/OpenBLAS `18638c70eff1f0d08e2833b2724deaa128d6a334` (TheRock `third-party/host-blas`), `LICENSE` and `lapack-netlib/LICENSE` |
| `aotriton.txt` | AOTriton (`torch/lib/aotriton_v2.dll` and its `aotriton.images`) | ROCm/aotriton `c11b5b886a10a00f925f74133d38b3505e67ccd9` (AOTriton 0.14.2b, PyTorch 2.15.0's pin), `LICENSE` |

Comgr's licence (`amd_comgr.dll`, Apache-2.0 WITH LLVM-exception with the legacy NCSA licence)
ships from the wheel as `_rocm_sdk_core/share/doc/amd_comgr/LICENSE.txt`. LLVM's OpenMP runtime,
which the engine ships as `torch/lib/libomp140.x86_64.dll` in place of Microsoft's
(`scripts/collect_win_rocm_runtime.py`), brings its licence as `llvm-openmp/LICENSE.TXT`.
