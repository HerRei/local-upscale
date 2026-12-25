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
