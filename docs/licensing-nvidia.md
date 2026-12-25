# Optional NVIDIA TensorRT

LocalSR's Windows and Linux x86-64 CUDA engines can use a separately installed
TensorRT acceleration pack for PULSE. For this pack, LocalSR's release and source archives
contain the integration code, the download URLs, sizes and SHA-256 pins.
The user obtains TensorRT directly from NVIDIA's package index, after accepting
the two NVIDIA agreements linked in Settings. The wheels are extracted intact
into the user's application data directory, including the original licence
notices. The receipt records the agreed version and hashes locally.

The [TensorRT 10.x SDK agreement](https://docs.nvidia.com/deeplearning/tensorrt/10.x.x/reference/sla.html)
§1.1 allows installation and use. §1.2 and its TensorRT supplement impose
conditions on distributing SDK components. NVIDIA's own
[wheel Software License Agreement](https://github.com/NVIDIA/TensorRT/blob/d0faf303ba766f20cd9fd8c413a112fc2e5a397b/python/packaging/libs_wheel/LICENSE.txt)
also governs the package, with a more narrowly described distribution grant
in §12.1 for the inference and plugin libraries. The pack uses NVIDIA's
unmodified wheels for TensorRT libraries built for CUDA 13 and Python bindings
from [the libraries index](https://pypi.nvidia.com/tensorrt-cu13-libs/) and
[the bindings index](https://pypi.nvidia.com/tensorrt-cu13-bindings/).
The user accepts the applicable NVIDIA terms personally, including eligibility
and authority to accept. LocalSR does not act as a sublicensee or distributor
of these files.

The GNU AGPL §2 permits privately making and running combinations. Since
22 December 2026, LocalSR's section 7 additional permission (`LICENSE-EXCEPTIONS`)
also names TensorRT (its runtime, plugin and ONNX parser libraries and Python
bindings), next to CUDA and cuDNN. So TensorRT, like those runtimes, is not part
of the Corresponding Source of a combination, and it stays under NVIDIA's own
terms, which apply to anyone who conveys it. LocalSR itself still never conveys
TensorRT: users install it from NVIDIA.

The CUDA Toolkit EULA [Attachment A](https://docs.nvidia.com/cuda/eula/index.html)
permits the enumerated NVRTC and nvJitLink libraries and their listed variants
under its distribution conditions. It does not enumerate standalone ptxas,
cuobjdump or the auxiliary libnvperf profiling libraries. The existing CUDA
redist policy remains in force. The pack includes neither Triton nor CUDA
compiler tools. The externally provisioned Triton route remains available.
FlashVSR's compiler-free application cubins (`scripts/build_flashvsr_aot.py`) are
bundled only when a build sets `LOCALSR_FLASHVSR_AOT_DIR`; no release workflow
does, so the cubins are for source builds only, and the engine uses them only
when that attention backend is chosen explicitly.

For the user-facing installation instructions and hardware coverage, see
[TensorRT acceleration (NVIDIA GPUs)](nvidia-acceleration.md).

## CUDA 12 (Legacy) edition

The Linux CUDA 12 (Legacy) Labs AppImage (`linux-x86_64-cuda12-legacy`) ships PyTorch
2.14.1 and TorchVision 0.29.1 for CUDA 12.6 (`requirements/locks/linux-x86_64-cuda12-legacy.txt`)
and these NVIDIA files from the locked wheels, unmodified, in `engine/_internal/nvidia/<component>/lib/`:

| Wheel (Linux x86-64) | SHA-256 | Files shipped | Basis |
|---|---|---|---|
| `nvidia-cuda-runtime-cu12` 12.6.77 | `ba3b56a4f896141e25e19ab287cd71e52a6a0f4b29d0d31609f60e3b4d5219b7` | `libcudart.so.12` | Attachment A: CUDA Runtime, `libcudart.so` |
| `nvidia-cublas-cu12` 12.6.4.1 | `08ed2686e9875d01b58e3cb379c6896df8e76c75e0d4a7f7dace3d7b6d9ef8eb` | `libcublas.so.12`, `libcublasLt.so.12` | Attachment A: CUDA BLAS Library, `libcublas.so`, `libcublasLt.so` |
| `nvidia-cufft-cu12` 11.3.0.4 | `ccba62eb9cef5559abd5e0d54ceed2d9934030f51163df018532142a8ec533e5` | `libcufft.so.11`, `libcufftw.so.11` | Attachment A: CUDA FFT Library, `libcufft.so`, `libcufftw.so` |
| `nvidia-curand-cu12` 10.3.7.77 | `a42cd1344297f70b9e39a1e4f467a4e1c10f1da54ff7a85c12197f6c652c8bdf` | `libcurand.so.10` | Attachment A: CUDA Random Number Generation Library, `libcurand.so` |
| `nvidia-cusolver-cu12` 11.7.1.2 | `e9e49843a7707e42022babb9bcfa33c29857a93b88020c4e4434656a655b698c` | `libcusolver.so.11` | Attachment A: CUDA Linear Solver Library, `libcusolver.so` |
| `nvidia-cusparse-cu12` 12.5.4.2 | `7556d9eca156e18184b94947ade0fba5bb47d69cec46bf8660fd2c71a4b48b73` | `libcusparse.so.12` | Attachment A: CUDA Sparse Matrix Library, `libcusparse.so` |
| `nvidia-cuda-nvrtc-cu12` 12.6.85 | `800927308ccc5dd6246d3f61f7fcef2ed7ec4e59e199090d360d3293f78bd5a2` | `libnvrtc.so.12`, `libnvrtc-builtins.so.12.6` | Attachment A: NVIDIA Runtime Compilation Library, `libnvrtc.so`, `libnvrtc-builtins.so` |
| `nvidia-nvjitlink-cu12` 12.6.85 | `eedc36df9e88b682efe4309aa16b5b4e78c2407eac59e8c10a6a47535164369a` | `libnvJitLink.so.12` | Attachment A: NVIDIA JIT Linking Library, `libnvJitLink.so` |
| `nvidia-cuda-cupti-cu12` 12.6.80 | `6768bad6cab4f19e8292125e5f1ac8aa7d1718704012a0e3272a6f61c4bce132` | `libcupti.so.12` | Attachment A: CUPTI Library, `libcupti.so` |
| `nvidia-nvtx-cu12` 12.6.77 | `b90bed3df379fa79afbd21be8e04a0314336b8ae16768b58f2d34cb1d04cd7d2` | `libnvToolsExt.so.1` | The wheel's `License.txt` is Apache-2.0; Attachment A also lists NVIDIA Tools Extension Library, `libnvToolsExt.so` |
| `nvidia-cufile-cu12` 1.11.1.6 | `cc23469d1c7e52ce6c1d55253273d32c565dd22068647f3aa59b3c6b005bf159` | `libcufile.so.0`, `libcufile_rdma.so.1` | Attachment A: NVIDIA CUDA File IO Libraries, `libcufile.so`, `libcufile_rdma.so` |
| `nvidia-cudnn-cu12` 9.10.2.21 | `949452be657fa16687d0930933f032835951ef0892b37d2d53824d1a84dc97a8` | `libcudnn.so.9`, `libcudnn_adv.so.9`, `libcudnn_cnn.so.9`, `libcudnn_engines_precompiled.so.9`, `libcudnn_engines_runtime_compiled.so.9`, `libcudnn_graph.so.9`, `libcudnn_heuristic.so.9`, `libcudnn_ops.so.9` | The wheel's cuDNN agreement, supplement section 2: "the runtime files .so and .h" |
| `nvidia-cusparselt-cu12` 0.7.1 | `f1bb701d6b930d5a7cea44c19ceb973311500847f81b634d802b7b539dc55623` | `libcusparseLt.so.0` | The wheel's cuSPARSELt agreement, supplement section 2: "the runtimes files ending with .so and .h as part of your application" |
| `nvidia-nccl-cu12` 2.29.3 | `35ad42e7d5d722a83c36a3a478e281c20a5646383deaf1b9ed1a9ab7d61bed53` | `libnccl.so.2` | The wheel's `License.txt`: BSD-3-Clause, Copyright (c) 2015-2020, NVIDIA CORPORATION |
| `torchvision` 0.29.1+cu126 | (in the lock) | `torchvision.libs/libnvjpeg.e5f20359.so.12` (SHA-256 `5776e6139d8ede8bf2757e6b6a015ccc3f75a6d2e3a383b7d3d2fd018e4b3910`, the same bytes as `nvidia-nvjpeg-cu12` 12.3.3.54's `libnvjpeg.so.12`) and `torchvision.libs/libcudart.45e7f3ed.so.12` (the same bytes as `nvidia-cuda-runtime-cu12` 12.6.77's `libcudart.so.12`, SHA-256 `095296727cfb5f51e5b3ae69a3cb88cbd7b6592f314ace0fdfc4e1d758c2aa85`) | Attachment A: NVIDIA JPEG Library, `libnvjpeg.so`; CUDA Runtime, `libcudart.so` |
| `cuda-bindings` 12.9.11 | `b1c90cb8d8612079524e32b6853bff12c40f178ef416359fae94091cead21988` | `cuda/bindings/driver.cpython-311-x86_64-linux-gnu.so`, `cuda/bindings/runtime.cpython-311-x86_64-linux-gnu.so` | Apache-2.0 (NVIDIA's own LICENSE in the wheel) |

PyInstaller also collects copies of the CUDA libraries torch links against at
`engine/_internal/` (`libcublas.so.12`, `libcublasLt.so.12`, `libcudart.so.12`, `libcufft.so.11`,
`libcufile.so.0`, `libcupti.so.12`, `libcurand.so.10`, `libcusolver.so.11`, `libcusparse.so.12`,
`libcusparseLt.so.0`, `libnvrtc.so.12`, and TorchVision's `libnvjpeg.e5f20359.so.12` and
`libcudart.45e7f3ed.so.12`); `packaging/third-party/binaries.json` covers both places. The list
of shipped NVIDIA files is the one the AppImage job's shipped-binaries check printed for
[run 51638194872](https://github.com/HerRei/local-upscale/actions/runs/51638194872).

`cuda-toolkit` 12.6.3 (SHA-256 `79d8605baeb6c2f695761e0efb54bc62dbc3c9e32eb0742df7669c07befaa8f7`)
is a metapackage without files. The Attachment A rows above are those of the CUDA Toolkit
12.6 EULA (`EULA.txt` in NVIDIA's `cuda-documentation-12-6` 12.6.77-1 package for Ubuntu
22.04, "Last updated: January 12, 2024", SHA-256
`e2c71babfd18a8e69542dd7e9ca018f9caa438094001a58e6bc4d8c999bf0d07`), whose section 2.6 allows
them "including certain variations of these files that have version number or architecture
specific information embedded in the file name", and of the current
[CUDA Toolkit EULA](https://docs.nvidia.com/cuda/eula/index.html). The `License.txt` in the
CUDA 12.6 wheels is an older copy of the EULA whose Attachment A does not yet list nvJitLink
or cuFile; the 12.6 toolkit EULA and the current one list both.

Left out, as in the main CUDA edition (`packaging/tauri_worker.spec`,
`packaging/nvidia/redistributables.json`): `libnvblas.so.12` (listed in Attachment A, not
loaded by LocalSR), `libcusolverMg.so.11`, CUPTI's `libnvperf_host.so`, `libnvperf_target.so`,
`libcheckpoint.so` and `libpcsamplingutil.so`, NVSHMEM's transports and bootstraps, static
libraries and bitcode, the Triton NVIDIA backend and the NVIDIA driver. NVSHMEM's host
library is not the `nvidia-nvshmem-cu12` 3.4.5 wheel's binary (licence metadata
`LicenseRef-NVIDIA-Proprietary`, its `License.txt` the CUDA Toolkit EULA, which does not list
NVSHMEM): CI builds it from the Apache-2.0 NVSHMEM 3.7.2 source (tag `v3.7.2-0`) with CUDA
12.6.3's compiler (`packaging/linux/nvshmem-cu12.json`, the `nvshmem-cu12` job), and it exports
every NVSHMEM symbol `libtorch_nvshmem.so` of torch 2.14.1+cu126 imports. The optional
TensorRT pack above is built for CUDA 13 and is not offered in this edition.

For the release gate's review of new native files (`scripts/verify_shipped_binaries.py`
`--previous-files`), the first release of this edition diffs against the main CUDA edition's
published file list (`review_baseline` in `ci/tauri-targets.json`,
`scripts/previous_release_files.py`): the 17 NVIDIA files both 0.8.0 editions ship (cuDNN,
cuSPARSELt, NCCL, the NVSHMEM host library, cuda-bindings and two top-level CUDA libraries; 18
against the 0.7.x CUDA 12 baseline, which also shipped `engine/_internal/libcurand.so.10`) were
reviewed when the main edition shipped them, and the 27 files only this edition ships against
0.8.0's main CUDA edition (26 against 0.7.x, including both the top-level and `torchvision.libs/`
copies of `libcudart.45e7f3ed.so.12` and `libnvjpeg.e5f20359.so.12`, plus
`nvidia/nvtx/lib/libnvToolsExt.so.1`) were checked against the wheels above on 24–25 December
2026 and recorded in `reviewed_new_files` in `packaging/third-party/binaries.json`.
