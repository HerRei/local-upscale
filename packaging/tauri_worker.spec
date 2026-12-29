# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir worker used by the Tauri desktop app.

This excludes PySide6, which the desktop app does not use. The resulting engine is a
private subprocess resource, not a second user-facing application.
"""

import hashlib
import json
import os
import sys
from importlib import metadata
from importlib.metadata import PackageNotFoundError
from importlib.util import find_spec
from pathlib import Path

from PyInstaller.building.datastruct import TOC
from PyInstaller.config import CONF
from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)


ROOT = Path(SPECPATH).parent
SOURCE = ROOT / "src"
target_arch = os.environ.get("LOCALSR_TARGET_ARCH") or CONF.get("target_arch")

spandrel_datas, spandrel_binaries, spandrel_hidden = collect_all("spandrel")
datas = spandrel_datas + [
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "LICENSE-EXCEPTIONS"), "."),
    (str(ROOT / "THIRD_PARTY_NOTICES.md"), "."),
    (str(ROOT / "packaging" / "third-party" / "RUST_CRATES_NOTICES.md"), "."),
    (str(ROOT / "protocol" / "worker-protocol.schema.json"), "protocol"),
    (
        str(SOURCE / "localsr" / "core" / "benchmark_references.json"),
        "localsr/core",
    ),
    (str(SOURCE / "localsr" / "core" / "diagnosis_calibration.json"), "localsr/core"),
    (str(SOURCE / "localsr" / "core" / "edit_catalog.json"), "localsr/core"),
    (str(SOURCE / "localsr" / "core" / "fp16_gate.json"), "localsr/core"),
    (str(SOURCE / "localsr" / "core" / "npu_int8_qparams.json"), "localsr/core"),
    (str(SOURCE / "localsr" / "core" / "benchmark_v4_workloads.json"), "localsr/core"),
    (str(SOURCE / "localsr" / "core" / "benchmark_profiles.json.gz"), "localsr/core"),
    (
        str(SOURCE / "localsr" / "video_models" / "seedvr2"),
        "localsr/video_models/seedvr2",
    ),
    (
        str(SOURCE / "localsr" / "video_models" / "flashvsr"),
        "localsr/video_models/flashvsr",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "birefnet" / "NOTICE.md"),
        "localsr/image_models/birefnet",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "ddcolor" / "NOTICE.md"),
        "localsr/image_models/ddcolor",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "heart" / "NOTICE.md"),
        "localsr/image_models/heart",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "nerve" / "NOTICE.md"),
        "localsr/image_models/nerve",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "pulse" / "NOTICE.md"),
        "localsr/image_models/pulse",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "kandinsky_sr" / "NOTICE.md"),
        "localsr/image_models/kandinsky_sr",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "kandinsky_sr" / "LICENSE"),
        "localsr/image_models/kandinsky_sr",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "vosr" / "LICENSE"),
        "localsr/image_models/vosr",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "steppe" / "LICENSE"),
        "localsr/image_models/steppe",
    ),
    (
        str(SOURCE / "localsr" / "image_models" / "steppe" / "NOTICE"),
        "localsr/image_models/steppe",
    ),
    (
        str(SOURCE / "localsr" / "video_models" / "rife" / "NOTICE.md"),
        "localsr/video_models/rife",
    ),
    (
        str(SOURCE / "localsr" / "video_models" / "kandinsky_vsr" / "NOTICE.md"),
        "localsr/video_models/kandinsky_vsr",
    ),
]
# Optional build-time compiled FlashVSR application kernels. No NVIDIA compiler
# tools, Triton package or external runtime files may enter the worker.
flashvsr_aot_dir = os.environ.get("LOCALSR_FLASHVSR_AOT_DIR")
if flashvsr_aot_dir and "+cu132" in metadata.version("torch"):
    aot_root = Path(flashvsr_aot_dir)
    cubins = sorted(aot_root.glob("sm*-d*-tail*.cubin"))
    if not cubins:
        raise RuntimeError("No FlashVSR AOT kernels in LOCALSR_FLASHVSR_AOT_DIR")
    for cubin in cubins:
        manifest = cubin.with_suffix(".json")
        if not manifest.is_file():
            raise RuntimeError(f"Missing FlashVSR AOT manifest for {cubin}")
        binary = cubin.read_bytes()
        kernel_info = json.loads(manifest.read_text(encoding="utf-8"))
        # ELF EM_CUDA (190) is GPU application code, not a host compiler or
        # runtime executable renamed with a cubin suffix.
        if (
            binary[:6] != b"\x7fELF\x02\x01"
            or int.from_bytes(binary[18:20], "little") != 190
            or kernel_info.get("abi") != 1
            or kernel_info.get("sha256") != hashlib.sha256(binary).hexdigest()
        ):
            raise RuntimeError(f"Invalid FlashVSR AOT application kernel: {cubin}")
        datas += [
            (str(path), "localsr/video_models/flashvsr/torch_flashvsr/aot")
            for path in (cubin, manifest)
        ]
edit_runtime = ROOT / ".cache" / "edit-runtime"
if os.environ.get("LOCALSR_OMIT_EDIT_RUNTIME") != "1":
    if not edit_runtime.is_dir():
        raise RuntimeError("Build the native editing runtime with scripts/build_edit_runtime.py first")
    datas += [(str(edit_runtime), "edit")]
# The ROCm torch wheel's rocBLAS has no Tensile GEMM library for gfx906 (Radeon VII, MI50/60),
# so the first matrix product there aborts the engine. The Linux ROCm job fetches Fedora 44's
# gfx906 files of rocBLAS 7.1.1 (MIT AND BSD-3-Clause; scripts/fetch_rocblas_gfx906.py checks
# them against packaging/linux/rocblas-gfx906.json) and names them in LOCALSR_ROCBLAS_GFX906.
# They go to rocblas-gfx906/library with the licence beside them; core/rocm_env.py points
# ROCBLAS_TENSILE_LIBPATH there when every visible GPU is gfx906.
rocblas_gfx906 = os.environ.get("LOCALSR_ROCBLAS_GFX906") or None
if rocblas_gfx906:
    if "+rocm" not in metadata.version("torch"):
        raise RuntimeError("LOCALSR_ROCBLAS_GFX906 is for the ROCm worker only")
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import fetch_rocblas_gfx906  # noqa: E402

    _rocblas_root = Path(rocblas_gfx906)
    fetch_rocblas_gfx906.check(_rocblas_root, fetch_rocblas_gfx906.load_pin())
    datas += [
        (str(_rocblas_root / "library"), "rocblas-gfx906/library"),
        (str(_rocblas_root / "LICENSE.md"), "rocblas-gfx906"),
    ]
# Diffusers checks installed distribution versions when SeedVR2 is imported.
# Bundling importable modules alone leaves the packaged temporal engine broken.
datas += copy_metadata("diffusers", recursive=True)
datas += copy_metadata("torch", recursive=True) + copy_metadata("torchvision", recursive=True)
# These native media modules are explicit imports below, but not dependencies
# of Diffusers. Keep their wheel licenses and version metadata in the bundle.
for distribution in (
    "av", "opencv-python-headless", "rawpy", "psutil", "tifffile", "deflate",
    "spandrel", "einops", "rotary-embedding-torch", "omegaconf", "gguf",
    "pillow",
    "numpy",
    "zlib-ng",
):
    datas += copy_metadata(distribution, recursive=True)
# zlib-ng's own licence sits in the package, beside its extension (the wheel's dist-info
# holds the binding's PSF-2.0 licence only).
datas += collect_data_files("zlib_ng", includes=["zlib-ng/LICENSE.md"])
datas += collect_data_files(
    "cv2",
    includes=["data/haarcascade_frontalface_default.xml", "data/haarcascade_frontalface_alt2.xml"],
)
# These Ubuntu native libraries and flattened GTK modules are shipped in the
# AppImage. Include the build host's exact package copyright files (which may
# be symlinks into a common -base package) and the common licence texts they
# cite. The AppImage itself also carries the copyright file of every Ubuntu
# package it bundles, in usr/share/doc (build_tauri_preview.py
# stage_host_package_notices); this list is for the engine, which the .deb and
# the engine updates ship on their own.
if sys.platform == "linux":
    for package in (
        "libgtk-3-0",
        "libgdk-pixbuf-2.0-0",
        "librsvg2-common",
        "libpulse0",
        "libdeflate0",
        "libquadmath0",
        "libibverbs1",
        "ibverbs-providers",
        "libgstreamer1.0-0",
        "libnl-3-200",
        "libnl-route-3-200",
        "librdmacm1",
        "libbz2-1.0",
        "libuuid1",
    ):
        copyright_file = Path("/usr/share/doc") / package / "copyright"
        if copyright_file.is_file():
            datas.append((str(copyright_file.resolve()), f"ubuntu-notices/{package}"))
    for licence in ("Apache-2.0", "BSD", "GPL-2", "GPL-3", "LGPL-2", "LGPL-2.1", "LGPL-3"):
        licence_file = Path("/usr/share/common-licenses") / licence
        if licence_file.is_file():
            datas.append((str(licence_file.resolve()), "ubuntu-notices"))
# CUDA 13 Linux wheels use nvidia/cu13/lib, and some dependencies still use
# component directories. Keep each native library where Torch's loader looks.
# PyInstaller's torch hook only infers the older nvidia.<component> imports. The CUDA 12.6
# wheels of the Linux CUDA 12 (Legacy) edition use nvidia/<component>/lib; they are kept
# the same way.
# NVSHMEM is the exception: the nvidia-nvshmem-cu13 (and -cu12) wheel's binary is under the
# CUDA Toolkit EULA, which does not list it as distributable, so the Linux CUDA jobs build
# libnvshmem_host from NVIDIA's Apache-2.0 source (scripts/build_nvshmem.py) and name that
# build in LOCALSR_NVSHMEM_BUILD. Its copies are swapped in after Analysis, NVSHMEM's licence texts
# go beside it, and the wheel's metadata (with its EULA licence file) stays out. Without
# the variable the wheel's binary stays, and verify_nvidia_redistributables.py below refuses it.
nvshmem_build = os.environ.get("LOCALSR_NVSHMEM_BUILD") or None
if nvshmem_build:
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import build_nvshmem  # noqa: E402
if sys.platform == "linux" and metadata.version("torch").partition("+")[2] in ("cu132", "cu126"):
    nvshmem_wheel = (
        build_nvshmem.replaced_distribution(Path(nvshmem_build)) if nvshmem_build else None
    )
    for dist in metadata.distributions():
        if not dist.name.startswith("nvidia-"):
            continue
        for file in dist.files or ():
            if file.parts[0] == "nvidia" and ".so" in file.suffixes:
                spandrel_binaries.append((str(dist.locate_file(file)), file.parent.as_posix()))
        if nvshmem_build and dist.name.lower() == nvshmem_wheel:
            continue
        datas += copy_metadata(dist.name)
    if nvshmem_build:
        datas += build_nvshmem.licence_datas(Path(nvshmem_build))

onnx_hidden = []
if find_spec("onnxruntime") is not None:
    # Runtime graph conversion (DirectML/OpenVINO) needs onnx as well; audio cleanup
    # only uses onnxruntime.
    if find_spec("onnx") is not None:
        onnx_datas, onnx_binaries, onnx_hidden = collect_all("onnx")
        datas += onnx_datas + copy_metadata("onnx", recursive=True)
        spandrel_binaries += onnx_binaries
        onnx_hidden += ["torch.onnx"]
    runtime_notices = collect_data_files(
        "onnxruntime", includes=["LICENSE", "ThirdPartyNotices.txt"]
    )
    if len(runtime_notices) != 2:
        raise RuntimeError("The ONNX Runtime license and third-party notices must be bundled")
    datas += runtime_notices
    for distribution in ("onnxruntime-directml", "onnxruntime", "onnxruntime-gpu"):
        try:
            datas += copy_metadata(distribution)
        except PackageNotFoundError:
            continue
    onnx_hidden += ["onnxruntime"]
    try:
        metadata.version("onnxruntime-gpu")
    except PackageNotFoundError:
        pass
    else:
        if "+cu132" not in metadata.version("torch"):
            raise RuntimeError("ONNX Runtime GPU candidate requires the CUDA release torch wheel")
        providers = collect_dynamic_libs("onnxruntime")
        if not any("providers_cuda" in Path(src).name for src, _ in providers):
            raise RuntimeError("Missing ONNX Runtime CUDA provider binary")
openvino_package_libraries: set[str] = set()
if find_spec("onnxruntime_ep_openvino") is not None:
    # Intel GPUs and NPUs: the OpenVINO plugin and its own OpenVINO runtime, loaded by
    # path from this package directory. The NPU plugin loads Level Zero at device
    # discovery; on Windows the wheel also carries the NPU compiler, on Linux the user's
    # Intel NPU driver provides it.
    openvino_binaries = collect_dynamic_libs("onnxruntime_ep_openvino")
    if not any("providers_openvino_plugin" in Path(entry[0]).name for entry in openvino_binaries):
        raise RuntimeError("The OpenVINO plugin library was not found for bundling")
    spandrel_binaries += openvino_binaries
    # Every library file in the plugin's directory, versioned names included (libopenvino.so.2641,
    # libtbb.so.12): collect_dynamic_libs only lists the plain .so files, while the dependency
    # analysis copies exactly the versioned ones to the top level.
    openvino_package_libraries = {
        path.name
        for path in Path(find_spec("onnxruntime_ep_openvino").submodule_search_locations[0]).iterdir()
        if path.is_file() and (".so" in path.name or path.suffix.lower() == ".dll")
    }
    # On Windows the DLLs load through a side-by-side manifest (openvino_runtime.manifest);
    # without it Windows refuses them (error 14001) and the plugin cannot register.
    openvino_notices = collect_data_files(
        "onnxruntime_ep_openvino",
        includes=["third-party-programs.txt", "cache.json", "*.manifest"],
    )
    if not any(Path(entry[0]).name == "third-party-programs.txt" for entry in openvino_notices):
        raise RuntimeError("The OpenVINO third-party notices must be bundled")
    package_manifests = {
        path.name
        for path in Path(
            find_spec("onnxruntime_ep_openvino").submodule_search_locations[0]
        ).glob("*.manifest")
    }
    if not package_manifests <= {Path(entry[0]).name for entry in openvino_notices}:
        raise RuntimeError(f"The OpenVINO manifests must be bundled: {sorted(package_manifests)}")
    datas += openvino_notices + copy_metadata("onnxruntime-ep-openvino")
    onnx_hidden += ["onnxruntime_ep_openvino"]
if find_spec("onnxruntime_qnn") is not None:
    # Snapdragon NPU on Windows ARM64: standalone QNN plugin, HTP runtime DLLs, and Hexagon
    # DSP skel/cat libraries. collect_all preserves onnxruntime_qnn's libs/ directory layout
    # and platform_loader path setup (including non-PE .so/.cat skel files).
    qnn_datas, qnn_binaries, qnn_hidden = collect_all("onnxruntime_qnn")
    qnn_names = {Path(entry[0]).name.lower() for entry in (*qnn_datas, *qnn_binaries)}
    for required_qnn in ("onnxruntime_providers_qnn.dll", "QnnHtp.dll"):
        if required_qnn.lower() not in qnn_names:
            raise RuntimeError(
                f"The QNN runtime library ({required_qnn}) was not found for bundling"
            )
    datas += qnn_datas + copy_metadata("onnxruntime-qnn")
    spandrel_binaries += qnn_binaries
    onnx_hidden += ["onnxruntime_qnn", *qnn_hidden]
coreml_hidden = []
if sys.platform == "darwin" and find_spec("coremltools") is not None:
    # Core ML conversion and execution on Apple silicon. coremltools swallows a
    # failed import of its native modules, so collect the whole package (minus
    # its unit-test suites, which are never imported at runtime) and let the
    # worker smoke test predict once.
    def _is_coremltools_test(path_or_module: str) -> bool:
        parts = path_or_module.replace("\\", "/").split("/")
        if any(part in ("test", "tests") for part in parts) or parts[-1].startswith("test_"):
            return True
        mod_parts = path_or_module.split(".")
        return any(part in ("test", "tests") for part in mod_parts) or mod_parts[-1].startswith(
            "test_"
        )

    coreml_datas, coreml_binaries, coreml_hidden = collect_all("coremltools")
    datas += [
        entry
        for entry in coreml_datas
        if not (_is_coremltools_test(entry[0]) or _is_coremltools_test(entry[1]))
    ]
    spandrel_binaries += [
        entry
        for entry in coreml_binaries
        if not (_is_coremltools_test(entry[0]) or _is_coremltools_test(entry[1]))
    ]
    coreml_hidden = [mod for mod in coreml_hidden if not _is_coremltools_test(mod)]
    # PyObjC runs the converted programs without holding the GIL.
    for package in ("objc", "Foundation", "CoreFoundation", "CoreML"):
        package_datas, package_binaries, package_hidden = collect_all(package)
        datas += package_datas
        spandrel_binaries += package_binaries
        coreml_hidden += package_hidden
    for distribution in (
        "coremltools", "protobuf", "attrs", "cattrs", "pyaml",
        "pyobjc-core", "pyobjc-framework-Cocoa", "pyobjc-framework-CoreML",
    ):
        datas += copy_metadata(distribution)
mlx_hidden = []
separate_mlx = sys.platform == "darwin" and os.environ.get("LOCALSR_SEPARATE_MLX") == "1"
mlx_excludes = ["mlx"] if separate_mlx else []
if sys.platform == "darwin" and not separate_mlx and find_spec("mlx") is not None:
    # FlashVSR (Labs) runs on Metal through MLX. libmlx loads mlx.metallib from its own
    # directory, so the package keeps its layout; headers and CMake files stay out.
    mlx_datas, mlx_binaries, mlx_hidden = collect_all(
        "mlx", exclude_datas=["include/**", "lib/cmake/**", "share/**"]
    )
    if not any(Path(entry[0]).name == "mlx.metallib" for entry in mlx_datas):
        raise RuntimeError("The MLX Metal library (mlx.metallib) must be bundled")
    datas += mlx_datas + copy_metadata("mlx") + copy_metadata("mlx-metal")
    spandrel_binaries += mlx_binaries
hiddenimports = sorted(
    set(
        spandrel_hidden
        + onnx_hidden
        + coreml_hidden
        + mlx_hidden
        + collect_submodules("spandrel")
        + [
            # Kandinsky ImageSR (Labs) builds its model from Diffusers' Kandinsky 5 blocks and
            # FLUX VAE and reads its Q8_0 transformer with gguf; the engine imports them inside
            # functions, which the analysis also follows, so they are listed to stay explicit.
            "diffusers.models.autoencoders.autoencoder_kl",
            "diffusers.models.autoencoders.autoencoder_tiny",
            "diffusers.models.transformers.transformer_kandinsky",
            "diffusers.schedulers.scheduling_flow_match_euler_discrete",
            "gguf",
            # PNG export imports the zlib-ng binding inside a function (core/png_writer.py).
            "zlib_ng.zlib_ng",
            "localsr.core.diagnosis",
            "localsr.core.diagnosis_measures",
            "localsr.image_models.kandinsky_i2i",
            "localsr.image_models.kandinsky_i2i.worker",
            "localsr.image_models.kandinsky_sr",
            "localsr.image_models.vosr.engine",
            "localsr.image_models.steppe.engine",
            # Kandinsky VSR 2.0 (Labs) builds its models from Diffusers' Kandinsky 6 SR classes
            # (imported inside functions, like the ImageSR ones above).
            "diffusers.models.autoencoders.autoencoder_kandinsky6_sr",
            "diffusers.models.latent_upscaler.latent_upscaler_kandinsky6_sr",
            "diffusers.models.transformers.transformer_kandinsky6_sr",
            "diffusers.pipelines.kandinsky6.pipeline_kandinsky6_sr",
            "diffusers.schedulers.scheduling_piflow",
            "localsr.video_models.kandinsky_vsr.engine",
            "regex",
            "PIL._tkinter_finder",
            "av",
            "cv2",
            "rawpy",
            "deflate",
            "tifffile",
            "torchvision",
        ]
    )
)

# Intel runtime wheels put SYCL/UR/oneMKL libraries outside torch/lib. Several
# GPU adapters and kernels use dlopen rather than ELF DT_NEEDED dependencies.
if sys.platform == "linux" and "+xpu" in metadata.version("torch").lower():
    sys.path[:0] = [str(ROOT / "scripts"), str(SOURCE)]
    from collect_xpu_runtime import collect_runtime

    runtime = collect_runtime(
        ROOT / "staging",
        torch_version=metadata.version("torch"),
        prefix=Path(sys.prefix),
        distributions=metadata.distributions(),
    )
    spandrel_binaries += runtime.binaries
    datas += runtime.datas
    for distribution_name in runtime.metadata_names:
        datas += copy_metadata(distribution_name)

# Windows Intel XPU (windows-x86_64-xpu): the same allowlisted Intel runtime, as DLLs under
# _internal/Library/bin, where torch's DLL loader looks (sys.exec_prefix/Library/bin).
windows_xpu_runtime_names: set[str] = set()
if sys.platform == "win32" and "+xpu" in metadata.version("torch").lower():
    sys.path[:0] = [str(ROOT / "scripts"), str(SOURCE)]
    from collect_xpu_runtime import collect_runtime

    runtime = collect_runtime(
        ROOT / "staging",
        torch_version=metadata.version("torch"),
        prefix=Path(sys.prefix),
        distributions=metadata.distributions(),
        platform="windows",
    )
    spandrel_binaries += runtime.binaries
    datas += runtime.datas
    windows_xpu_runtime_names = {Path(source).name.lower() for source, _ in runtime.binaries}
    for distribution_name in runtime.metadata_names:
        datas += copy_metadata(distribution_name)

# AMD's Windows ROCm Torch keeps the HIP runtime, the math libraries and their device kernels
# in the rocm-sdk wheels, which torch loads by package path (scripts/collect_win_rocm_runtime.py).
if sys.platform == "win32" and "+rocm" in metadata.version("torch").lower():
    sys.path[:0] = [str(ROOT / "scripts"), str(SOURCE)]
    from collect_win_rocm_runtime import collect_runtime as collect_win_rocm_runtime
    from collect_win_rocm_runtime import llvm_openmp, replace_microsoft_openmp

    win_rocm_openmp, win_rocm_openmp_licence = llvm_openmp(ROOT / "staging")
    datas.append((str(win_rocm_openmp_licence), "llvm-openmp"))
    # The ROCm wheels carry no licence files; these are the projects' own at AMD's build pins.
    datas += [
        (str(path), "licenses/windows-rocm")
        for path in sorted((ROOT / "packaging" / "third-party" / "windows-rocm-licenses").iterdir())
    ]
    win_rocm = collect_win_rocm_runtime(
        ROOT / "staging",
        torch_version=metadata.version("torch"),
        prefix=Path(sys.prefix),
        distributions=metadata.distributions(),
    )
    spandrel_binaries += win_rocm.binaries
    datas += win_rocm.datas
    hiddenimports = sorted(set(hiddenimports) | set(win_rocm.hiddenimports))
    datas += copy_metadata("rocm") + copy_metadata("rocm-sdk-core")
    print(f"Windows ROCm runtime: {win_rocm.total_bytes / 1024**3:.2f} GiB")

analysis = Analysis(
    [str(ROOT / "packaging" / "worker_entrypoint.py")],
    pathex=[str(SOURCE)],
    binaries=spandrel_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[str(ROOT / "packaging" / "hooks")],
    hooksconfig={},
    # Dynamo needs real source files for inspect when a CUDA user supplies an
    # external Triton runtime. The compiler wheel itself stays excluded.
    module_collection_mode=(
        {
            "diffusers": "pyz+py",
            "localsr.image_models.kandinsky_sr": "pyz+py",
            "localsr.video_models.rife": "pyz+py",
        }
        if "+cu132" in metadata.version("torch")
        else {}
    ),
    runtime_hooks=[],
    excludes=[
        "IPython",
        "PySide6",
        # coremltools unit tests (~4.6 MB loose files + PYZ) are never imported at runtime.
        "coremltools.test",
        # LocalSR downloads models via Rust/urllib, never huggingface_hub; hf_xet is an
        # optional 7.5 MB native Xet transfer extension that huggingface_hub skips when absent.
        "hf_xet",
        "jupyter",
        "matplotlib",
        "notebook",
        "pytest",
        # GNU readline is GPL-3.0 and only serves interactive shells; the worker has
        # none, and bundling it would put a GPL library in the process with PyTorch.
        "readline",
        "tkinter",
        # Do not distribute Triton's embedded NVIDIA compiler tools. This leaves Triton
        # out of every package, ROCm included. On CUDA, users can explicitly supply a
        # matching external wheel for the JIT paths; the precompiled FlashVSR cubins are
        # bundled only when LOCALSR_FLASHVSR_AOT_DIR is set, which no release workflow does.
        "triton",
        # Flash may use an already importable external NATTEN runtime, never a bundled one.
        "natten",
        # Development-only diagnostics stay out of release worker bundles.
        "localsr.devdiag",
        *mlx_excludes,
    ],
    noarchive=False,
    optimize=1,
)

# Every copy of libnvshmem_host (the nvidia/nvshmem/lib one and the one PyInstaller's
# dependency analysis puts at the top level) becomes the source build named above.
if nvshmem_build:
    _nvshmem_binaries, _nvshmem_swapped = build_nvshmem.rewrite_binaries(
        list(analysis.binaries), Path(nvshmem_build)
    )
    analysis.binaries = TOC(_nvshmem_binaries)
    # Should a hook still collect the wheel's metadata, it stays out as well.
    analysis.datas = TOC(
        entry for entry in analysis.datas if not build_nvshmem.is_replaced_metadata(entry[0])
    )
    print(f"NVSHMEM: {_nvshmem_swapped} libnvshmem_host entries now come from {nvshmem_build}")

if sys.platform == "darwin" and target_arch in ("arm64", "x86_64"):
    sys.path.insert(0, str(ROOT / "scripts"))
    import filter_macho_architecture
    
    report_path = Path(os.environ.get(
        "LOCALSR_ARCHITECTURE_REPORT",
        str(ROOT / "staging" / "architecture-pruning-report.json"),
    ))
    analysis.binaries = TOC(
        filter_macho_architecture.filter_binaries(
            analysis.binaries, target_arch, report_path
        )
    )

# OpenCV's Windows wheel loads FFmpeg as a separate videoio plugin. LocalSR uses
# OpenCV only for face detection and drawing, so that plugin is never shipped.
analysis.binaries = TOC(
    entry
    for entry in analysis.binaries
    if not Path(entry[0]).name.lower().startswith("opencv_videoio_ffmpeg")
)

# On Linux XPU builds, dpcpp-cpp-rt installs intel-opencl-rt (Intel's CPU OpenCL
# runtime and its own libOpenCL.so.1) into sys.prefix even though LocalSR excludes
# intel-opencl-rt. Ensure libur_adapter_opencl.so.0 resolves libOpenCL.so.1 from
# Ubuntu's BSD-2-Clause ocl-icd loader instead of Intel's venv copy.
if sys.platform == "linux" and "+xpu" in metadata.version("torch").lower():
    _venv_root = Path(sys.prefix).resolve()
    _system_opencl = Path("/usr/lib/x86_64-linux-gnu/libOpenCL.so.1")
    _rewritten_binaries = []
    for _dest, _src, _kind in analysis.binaries:
        if Path(_dest).name == "libOpenCL.so.1" and Path(_src).resolve().is_relative_to(_venv_root):
            if not _system_opencl.is_file():
                raise RuntimeError(
                    "Linux XPU build requires system ocl-icd "
                    "/usr/lib/x86_64-linux-gnu/libOpenCL.so.1 instead of intel-opencl-rt"
                )
            _rewritten_binaries.append((_dest, str(_system_opencl.resolve()), _kind))
        else:
            _rewritten_binaries.append((_dest, _src, _kind))
    analysis.binaries = TOC(_rewritten_binaries)
# The CUDA wheels contain optional profiling libraries and alternate builds outside
# the redistribution list in the CUDA Toolkit EULA's Attachment A, plus the unused
# NVBLAS drop-in (listed in Attachment A, excluded because LocalSR does not load it).
# PyTorch wheels also bundle C++ test executables (torch/test and torch/bin)
# and build tools (torch/bin/protoc*) that are never invoked at runtime.
# Only torch_shm_manager is needed from torch/bin.
# hf_xet/dSYM artifacts are excluded from release bundles.
def _is_unused_bundle_entry(dest_name: str) -> bool:
    normalized = dest_name.replace("\\", "/")
    lower = normalized.lower()
    if lower.startswith("torch/test/"):
        return True
    if lower.startswith("torch/bin/") and lower not in (
        "torch/bin/torch_shm_manager",
        "torch/bin/torch_shm_manager.exe",
    ):
        return True
    # NVSHMEM's multi-node network transports (InfiniBand, libfabric, UCX) and its bootstrap
    # plugins (MPI, PMIx, OpenSHMEM, PMI, UID) come with torch 2.15's CUDA wheels. They only
    # serve multi-process jobs a desktop never starts, and several link cluster libraries no
    # desktop has (libfabric, libpmix, libmpi), which made linuxdeploy refuse the Linux CUDA
    # AppImage. libnvshmem_host stays.
    if Path(normalized).name.lower().startswith(("nvshmem_transport_", "nvshmem_bootstrap_")):
        return True
    if normalized == "hf_xet" or normalized.startswith(("hf_xet/", "hf_xet-")):
        return True
    if ".dsym/" in lower or lower.endswith(".dsym"):
        return True
    if separate_mlx:
        base_name = Path(normalized).name
        if (
            normalized == "mlx"
            or normalized.startswith(("mlx/", "mlx-", "mlx_metal-"))
            or base_name in ("libmlx.dylib", "libjaccl.dylib", "mlx.metallib")
        ):
            return True
    return False


# Licence review finding L-6 (release-review-1220/opus-L-licences.md):
# "These are Windows system components. They are not in the UCRT redistributable
# list or the Windows SDK redist.txt... PyInstaller collected them as binary
# dependencies. Windows loads its own copies regardless."
# PyInstaller's dylib._win_includes overrides WinExcludeList for api-ms-win-core*,
# api-ms-win-crt*, and ucrtbase.dll (for legacy Windows 7/8.1), and WinExcludeList
# only filters paths under %WINDIR%, so DLLs resolved from Windows Kits or MSVC on
# PATH (notably WINTRUST.dll and api-ms-win-eventing-provider-l1-1-0.dll) also
# enter analysis.binaries. Every supported Windows (10/11) ships these OS DLLs and
# UCRT in System32. Redistributable VC++ runtime DLLs (vcruntime140*, msvcp140*,
# vcomp140.dll, concrt140.dll) and DirectML.dll are NOT excluded. dbghelp.dll is excluded (lane
# 434): the SDK copy's licence 2.a.ii asks for end-user terms and indemnity, and System32 has it.
_WINDOWS_SYSTEM_DLL_PREFIXES = (
    "api-ms-win-",
    "ext-ms-win-",
)
_WINDOWS_SYSTEM_DLLS = frozenset(
    {
        "ucrtbase.dll",
        "wintrust.dll",
        "crypt32.dll",
        "cryptbase.dll",
        "cryptsp.dll",
        "bcrypt.dll",
        "bcryptprimitives.dll",
        "ncrypt.dll",
        "secur32.dll",
        "sspicli.dll",
        "advapi32.dll",
        "cabinet.dll",
        "cfgmgr32.dll",
        "combase.dll",
        "comctl32.dll",
        "comdlg32.dll",
        "coredll.dll",
        "d3d9.dll",
        "d3d11.dll",
        "d3d12.dll",
        "d3d12core.dll",
        "dbghelp.dll",
        "dnsapi.dll",
        "dwmapi.dll",
        "dxgi.dll",
        "dxva2.dll",
        "gdi32.dll",
        "gdi32full.dll",
        "imagehlp.dll",
        "imm32.dll",
        "iphlpapi.dll",
        "kernel32.dll",
        "kernelbase.dll",
        "mf.dll",
        "mfplat.dll",
        "mfreadwrite.dll",
        "mfuuid.dll",
        "mpr.dll",
        "msimg32.dll",
        "msvcrt.dll",
        "mswsock.dll",
        "netapi32.dll",
        "ntdll.dll",
        "ole32.dll",
        "oleacc.dll",
        "oleaut32.dll",
        "powrprof.dll",
        "profapi.dll",
        "propsys.dll",
        "psapi.dll",
        "rpcrt4.dll",
        "sechost.dll",
        "setupapi.dll",
        "shcore.dll",
        "shell32.dll",
        "shlwapi.dll",
        "user32.dll",
        "userenv.dll",
        "usp10.dll",
        "uxtheme.dll",
        "version.dll",
        "wevtapi.dll",
        "win32u.dll",
        "winhttp.dll",
        "wininet.dll",
        "winmm.dll",
        "wldap32.dll",
        "ws2_32.dll",
        "wtsapi32.dll",
    }
)


def _is_windows_system_dll(dest_name: str) -> bool:
    name = Path(dest_name.replace("\\", "/")).name.lower()
    if not name.endswith(".dll"):
        return False
    return name.startswith(_WINDOWS_SYSTEM_DLL_PREFIXES) or name in _WINDOWS_SYSTEM_DLLS


analysis.binaries = TOC(
    entry
    for entry in analysis.binaries
    if not (
        Path(entry[0]).name.lower().startswith(
            (
                "cusolvermg", "libcusolvermg", "nvperf_", "libnvperf_",
                "libcheckpoint.so", "libpcsamplingutil.so", "libnvblas.so",
            )
        )
        or Path(entry[0]).name.lower().endswith(".alt.dll")
        or _is_unused_bundle_entry(entry[0])
        or _is_windows_system_dll(entry[0])
    )
)

if sys.platform == "win32" and "+rocm" in metadata.version("torch").lower():
    # Microsoft's libomp140.x86_64.dll may not be redistributed; LLVM's runtime takes its name.
    analysis.binaries = TOC(replace_microsoft_openmp(analysis.binaries, win_rocm_openmp))

pyz = PYZ(analysis.pure)
# Only the allowlisted Library/bin copies (the ones xpu-runtime.json hashes) ship from the
# Intel wheels: the PE scan's second copies, the torch hook's sweep of all mkl, intel-openmp
# and tbb DLLs, and intel-opencl-rt's OpenCL.dll are left out (collect_xpu_runtime.py).
if windows_xpu_runtime_names:
    from collect_xpu_runtime import keep_windows_binaries

    _kept, _dropped = keep_windows_binaries(
        analysis.binaries, Path(sys.prefix) / "Library" / "bin", windows_xpu_runtime_names
    )
    print(f"Windows XPU: left out {len(_dropped)} Intel DLLs outside the allowlist: {_dropped}")
    analysis.binaries = TOC(_kept)
executable = EXE(
    pyz,
    analysis.scripts,
    [("X utf8", None, "OPTION")],
    exclude_binaries=True,
    name="localsr-worker",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    target_arch=target_arch,
    manifest=str(ROOT / "packaging" / "windows" / "worker-manifest.xml") if sys.platform == "win32" else None,
)
# Keep wheel dist-info third-party license texts (notably PyTorch's ~60 bundled
# third-party licenses under torch-*.dist-info/licenses/third_party/) while
# flattening deeply nested paths into short filenames under
# <dist-info>/licenses/third-party/ so COLLECT stays well under Win32 MAX_PATH
# (260 characters) and build_source_bundle.py collects every license file.
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
import dist_info_licenses  # noqa: E402

kept_analysis_datas = [
    entry
    for entry in analysis.datas
    if not _is_unused_bundle_entry(entry[0].replace("\\", "/"))
]
analysis.datas = TOC(
    dist_info_licenses.flatten_dist_info_license_entries(kept_analysis_datas)
)

collection = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="engine",
)

# Precompile raw .py trees bundled in datas (e.g. seedvr2, flashvsr) so release
# workers do not parse and compile source files on first cold start.
import compileall  # noqa: E402

_internal_dir = Path(DISTPATH) / "engine" / "_internal"
for _raw_py_tree in (
    _internal_dir / "localsr" / "video_models" / "seedvr2",
    _internal_dir / "localsr" / "video_models" / "flashvsr",
):
    if _raw_py_tree.is_dir():
        compileall.compile_dir(str(_raw_py_tree), optimize=1, quiet=1)

# PyInstaller also copies OpenVINO's own libraries (libopenvino, its ONNX frontend, oneTBB)
# to the top level when it assembles the folder. The frozen worker puts the top level first
# on the library path, so the plugin would load that copy, and OpenVINO, which finds its
# device plugins next to itself, would list no device at all. Nothing else needs them, and
# the plugin finds them in its own directory, so the copies go.
if openvino_package_libraries:
    internal = Path(DISTPATH) / "engine" / "_internal"
    plugin_directory = internal / "onnxruntime_ep_openvino"
    if not plugin_directory.is_dir():
        raise RuntimeError(f"The OpenVINO plugin directory is missing: {plugin_directory}")
    for name in sorted(openvino_package_libraries):
        duplicate = internal / name
        if (duplicate.is_file() or duplicate.is_symlink()) and (plugin_directory / name).exists():
            duplicate.unlink()
            print(f"Removed the top-level copy of {name}")

# The mlx module loads the top-level copy of libmlx.dylib (PyInstaller sets its library path
# to @loader_path/..), and libmlx loads mlx.metallib from its own directory. Left in mlx/lib,
# importing mlx.core aborts the worker (SIGTRAP in mlx::core::metal::Device) before the
# handshake. A link would be copied as a second 214 MB file by the app bundler, so the
# library moves to the top level; the copy of libmlx.dylib in mlx/lib is never loaded.
if sys.platform == "darwin" and not separate_mlx and find_spec("mlx") is not None:
    internal = Path(DISTPATH) / "engine" / "_internal"
    metallib = internal / "mlx" / "lib" / "mlx.metallib"
    if not (internal / "libmlx.dylib").is_file():
        raise RuntimeError("Expected libmlx.dylib at the top level of the engine folder")
    if not metallib.is_file():
        raise RuntimeError(f"The MLX Metal library is missing: {metallib}")
    metallib.replace(internal / "mlx.metallib")
    print("Moved mlx.metallib next to the libmlx.dylib that Python loads")
elif separate_mlx:
    internal = Path(DISTPATH) / "engine" / "_internal"
    leaked = [
        name
        for name in ("mlx", "libmlx.dylib", "libjaccl.dylib", "mlx.metallib")
        if (internal / name).exists()
    ]
    if leaked:
        raise RuntimeError(
            f"LOCALSR_SEPARATE_MLX=1 must not bundle MLX into the default worker: {leaked}"
        )
    print("Omitted MLX from the default macOS worker (LOCALSR_SEPARATE_MLX=1)")

# PyInstaller collects a package's libraries where the package keeps them and links each from
# the top of _internal (libtorch_cpu.dylib -> torch/lib/libtorch_cpu.dylib). The app bundler
# copies a link as a second file, and the engine payload has to archive it as a regular file
# (every updater since 0.4.0 refuses another entry type), so each large library was shipped
# and installed twice: ~520 MB unpacked, ~150 MB compressed. scripts/collapse_engine_links.py
# keeps one real file at the top, fixes its rpath and signature, and fails the build if a
# dependency that resolved before does not any more.
if sys.platform == "darwin":
    sys.path.insert(0, str(ROOT / "scripts"))
    import collapse_engine_links

    collapsed = collapse_engine_links.collapse_and_check(Path(DISTPATH) / "engine" / "_internal")
    print(
        f"Kept one file for {collapsed['moved']} libraries "
        f"({collapsed['bytes'] / 1e6:.0f} MB not duplicated)"
    )

# Fail the build if any bundled media component falls outside the codec policy
# (GPL/patent-licensed codecs such as x264, x265, H.264, HEVC or AAC). Private,
# never-distributed preview builds may opt out explicitly.
import subprocess  # noqa: E402

private_preview = os.environ.get("LOCALSR_PRIVATE_PREVIEW_MEDIA") == "1"

policy_check = subprocess.run(
    [
        sys.executable,
        str(ROOT / "scripts" / "verify_codec_allowlist.py"),
        "--tree",
        str(Path(DISTPATH) / "engine"),
    ],
    capture_output=True,
    text=True,
)
nvidia_check = subprocess.run(
    [
        sys.executable,
        str(ROOT / "scripts" / "verify_nvidia_redistributables.py"),
        str(Path(DISTPATH) / "engine"),
    ],
    capture_output=True,
    text=True,
)
if nvidia_check.returncode != 0 and not private_preview:
    raise SystemExit(
        "The frozen worker contains NVIDIA libraries that may not be redistributed:\n"
        + nvidia_check.stdout
        + nvidia_check.stderr
    )
if policy_check.returncode != 0 and not private_preview:
    raise SystemExit(
        "The frozen worker violates packaging/ffmpeg/codec-policy.json:\n"
        + policy_check.stdout
        + policy_check.stderr
    )
