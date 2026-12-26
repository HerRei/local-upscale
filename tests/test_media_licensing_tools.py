"""Packaging gates that keep patent-licensed codecs and non-redistributable libraries out."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_source_bundle  # noqa: E402
import build_tauri_preview  # noqa: E402
import fetch_extra_sources  # noqa: E402
import verify_nvidia_redistributables as nvidia  # noqa: E402

# The swap runs only when building Linux packages; Windows needs extra privileges for symlinks.
linux_symlinks = pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")


def _touch(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_appimage_prune_keeps_royalty_free_plugins_and_removes_codec_plugins(tmp_path: Path):
    appdir = tmp_path / "LocalSR.AppDir"
    plugins = appdir / "usr/lib/gstreamer-1.0"
    keep = [
        _touch(plugins / f"libgst{name}.so") for name in ("vpx", "matroska", "opus", "playback")
    ]
    drop = [
        _touch(plugins / f"libgst{name}.so")
        for name in ("libav", "x264", "openh264", "fdkaac", "videoparsersbad")
    ]
    host_keep = _touch(appdir / "usr/lib/libwebkit2gtk-4.1.so.0")
    host_drop = [
        _touch(appdir / "usr/lib/libavcodec.so.60"),
        _touch(appdir / "usr/lib/libx264.so.164"),
    ]
    engine_media = _touch(appdir / "usr/lib/LocalSR/engine/_internal/av.libs/libavcodec-1234.so.62")

    removed = build_tauri_preview.prune_patent_encumbered_media(appdir)

    assert sorted(removed) == sorted(drop + host_drop)
    assert all(path.exists() for path in keep + [host_keep, engine_media])
    assert not any(path.exists() for path in drop + host_drop)


def test_nvidia_policy_allows_attachment_a_and_rejects_unlisted_libraries():
    policy = json.loads((ROOT / "packaging/nvidia/redistributables.json").read_text())
    report = nvidia.classify(
        [
            "_internal/nvidia/cu13/lib/libcublas.so.13",
            "_internal/nvidia/cu13/lib/libcudnn_cnn.so.9",
            "_internal/nvidia/cu13/lib/libnvtx3interop.so.1",
            "_internal/nvidia/cu13/lib/libcupti.so.13",
            "engine/_internal/torch/lib/cudnn64_9.dll",
            "engine/_internal/torch/lib/cudnn_engines_precompiled64_9.dll",
            "_internal/nvidia/nccl/lib/libnccl.so.2",
            "_internal/libcufile.so.0",
            "_internal/libnvshmem_host.so.3",
            "_internal/torchvision.libs/libcudart.45e7f3ed.so.12",
            "_internal/torchvision.libs/libnvjpeg.e5f20359.so.12",
            "_internal/torchvision/nvjpeg64_12.dll",
            "_internal/libcurl.so.4",
            "_internal/torch/cuda/nccl.py",
            "_internal/torch/_inductor/cutlass_mock_imports/cuda/cudart.py",
        ],
        policy,
    )
    assert report["ok"]
    assert set(report["allowed"]) == {
        "cuBLAS",
        "cuDNN",
        "NCCL",
        "cuFile",
        "NVSHMEM",
        "CUDA Runtime",
        "CUPTI",
        "NVTX",
        "nvJPEG",
    }

    blocked = nvidia.classify(
        [
            "_internal/torch/lib/cusolverMg64_11.dll",
            "_internal/torch/lib/nvrtc64_120_0.alt.dll",
            "_internal/libcuda.so.1",
            "_internal/torch/lib/nvperf_host.dll",
            "_internal/nvidia/cu13/lib/libcheckpoint.so",
            # NVBLAS is listed in Attachment A ("NVIDIA 'Drop-in' BLAS Library"), but LocalSR
            # does not load it and excludes it from packaged workers (tauri_worker.spec), so it
            # stays out of redistributables.json's allowlist.
            "_internal/nvidia/cu13/lib/libnvblas.so.13",
            "_internal/nvidia/unknown/lib/libnvfuture.so.1",
        ],
        policy,
    )
    assert not blocked["ok"]
    assert {entry["component"] for entry in blocked["forbidden"]} == {
        "NVIDIA driver libraries",
        "Optional NVIDIA profiling libraries",
    }
    assert set(blocked["unknown"]) == {
        "_internal/nvidia/cu13/lib/libnvblas.so.13",
        "_internal/nvidia/unknown/lib/libnvfuture.so.1",
        "_internal/torch/lib/cusolverMg64_11.dll",
        "_internal/torch/lib/nvrtc64_120_0.alt.dll",
    }


def test_nvidia_policy_rejects_unlisted_nvidia_libraries_and_paths():
    policy = json.loads((ROOT / "packaging/nvidia/redistributables.json").read_text())
    unlisted = [
        "_internal/nvidia/unknown/lib/libnvfuture.so.1",
        "_internal/nvidia/cu13/lib/libnvfatbin.so.13",
        "_internal/torch/lib/nvfatbin_120_0.dll",
        "_internal/torch/lib/cudla64_1.dll",
        "_internal/nvidia/cu13/lib/libnvptxcompiler_static.a",
        "_internal/nvidia/cu13/lib/libdevice.10.bc",
        "_internal/nvidia/cu13/lib/libcuobjclient.so.13",
    ]
    report = nvidia.classify(unlisted, policy)
    assert not report["ok"]
    assert set(report["unknown"]) == set(unlisted)

    # PyTorch's own CUDA bridge libraries under torch/lib are not NVIDIA SDK libraries.
    pytorch_cuda = [
        "_internal/torch/lib/torch_cuda.dll",
        "_internal/torch/lib/c10_cuda.dll",
        "_internal/torch/lib/caffe2_nvrtc.dll",
        "_internal/torch/lib/libtorch_cuda.so",
        "_internal/torch/lib/libc10_cuda.so",
        "_internal/torch/lib/libcaffe2_nvrtc.so",
    ]
    clean = nvidia.classify(pytorch_cuda, policy)
    assert clean["ok"]
    assert clean["forbidden"] == []
    assert clean["unknown"] == []


def test_nvidia_verifier_cli_exit_status(tmp_path: Path, capsys):
    _touch(tmp_path / "engine/nvidia/cufft/lib/libcufft.so.11")
    report_path = tmp_path / "nvidia.json"
    assert nvidia.main([str(tmp_path), "--output", str(report_path)]) == 0
    assert json.loads(report_path.read_text(encoding="utf-8"))["ok"] is True
    _touch(tmp_path / "engine/torch/lib/cusolverMg64_11.dll")
    assert nvidia.main([str(tmp_path), "--output", str(report_path)]) == 1
    assert json.loads(report_path.read_text(encoding="utf-8"))["ok"] is False
    assert "redistribution check failed" in capsys.readouterr().err


def test_nvidia_policy_forbids_cuda_executables_and_triton_nvidia_backend():
    policy = json.loads((ROOT / "packaging/nvidia/redistributables.json").read_text())
    executables = [
        "_internal/bin/ptxas",
        "_internal/bin/ptxas.exe",
        "_internal/bin/ptxas-blackwell",
        "_internal/bin/ptxas-blackwell.exe",
        "_internal/bin/cuobjdump",
        "_internal/bin/cuobjdump.exe",
        "_internal/bin/nvdisasm",
        "_internal/bin/nvdisasm.exe",
        "_internal/bin/nvlink",
        "_internal/bin/nvlink.exe",
        "_internal/bin/fatbinary",
        "_internal/bin/fatbinary.exe",
        "_internal/bin/nvcc",
        "_internal/bin/nvcc.exe",
    ]
    triton_nvidia = [
        "triton/backends/nvidia/lib/libdevice.10.bc",
        "_internal/triton/backends/nvidia/driver.py",
        r"engine\_internal\triton\backends\nvidia\lib\libcupti.so.13",
    ]

    report = nvidia.classify(executables + triton_nvidia, policy)
    assert not report["ok"]
    assert report["allowed"] == {}
    assert report["unknown"] == []
    assert {entry["file"] for entry in report["forbidden"]} == set(executables + triton_nvidia)
    assert {entry["component"] for entry in report["forbidden"]} == {
        "NVIDIA CUDA compiler and binary tools",
        "Triton NVIDIA backend",
    }

    # Unrelated paths and non-NVIDIA Triton files are not flagged.
    benign = nvidia.classify(
        [
            "_internal/bin/ptxas_notes.txt",
            "_internal/triton/backends/amd/driver.py",
            "_internal/my_triton/backends/nvidia/readme.txt",
        ],
        policy,
    )
    assert benign["ok"]
    assert benign["forbidden"] == []
    assert benign["unknown"] == []


def _bundle_arguments(inventory: Path, output: Path, **overrides) -> argparse.Namespace:
    values = dict(
        inventory=str(inventory),
        output=str(output),
        commit=None,
        media_source=None,
        opencv_source=None,
        apt_sources=False,
        allow_missing_host_sources=False,
        extra_source=None,
        environment=None,
    )
    values.update(overrides)
    return argparse.Namespace(**values)


def test_source_bundle_requires_media_source_when_ffmpeg_is_shipped(tmp_path: Path):
    inventory = tmp_path / "engine"
    _touch(inventory / "_internal/av/.dylibs/libavcodec.62.dylib")
    with pytest.raises(SystemExit, match="--media-source"):
        build_source_bundle.build(_bundle_arguments(inventory, tmp_path / "out"))


def test_source_bundle_collects_sources_licenses_and_manifest(tmp_path: Path):
    inventory = tmp_path / "engine"
    _touch(inventory / "_internal/av/.dylibs/libavcodec.62.dylib")
    _touch(inventory / "_internal/cv2/cv2.abi3.so")
    _touch(inventory / "_internal/av-18.1.0.dist-info/licenses/LICENSE.txt", "BSD")
    media = tmp_path / "media-source"
    _touch(media / "ffmpeg-configure.txt", "--disable-everything")
    opencv = tmp_path / "opencv-source"
    _touch(opencv / "build_macos_face_runtime.py", "recipe")
    output = tmp_path / "out"

    report = build_source_bundle.build(
        _bundle_arguments(inventory, output, media_source=str(media), opencv_source=str(opencv))
    )

    assert (output / "media-runtime/ffmpeg-configure.txt").read_text() == "--disable-everything"
    assert (output / "opencv/build_macos_face_runtime.py").exists()
    assert (output / "licenses/av-18.1.0.dist-info/licenses/LICENSE.txt").read_text() == "BSD"
    for name in ("LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md"):
        assert (output / name).read_bytes() == (ROOT / name).read_bytes()
    readme = (output / "README.md").read_text()
    assert "FFmpeg project under the LGPLv2.1" in readme
    assert "GNU Affero General Public License" in readme and "LICENSE-EXCEPTIONS" in readme
    manifest = json.loads((output / "manifest.json").read_text())
    assert "codec-policy.json" in manifest["sha256"]
    assert report["components"]["python-distribution-licenses"] == 1


def test_a_published_source_bundle_must_contain_localsr_source(tmp_path: Path, capsys):
    """Without --commit the bundle would hold no LocalSR source, so it would not be the
    Corresponding Source the AGPL asks for next to each binary."""
    inventory = tmp_path / "engine"
    _touch(inventory / "localsr-worker")
    with pytest.raises(SystemExit):
        build_source_bundle.main(["--inventory", str(inventory), "--output", str(tmp_path / "o")])
    assert "--commit" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_source_bundle_keeps_the_build_environment(tmp_path: Path):
    inventory = tmp_path / "engine"
    _touch(inventory / "localsr-worker")
    environment = _touch(tmp_path / "mac-environment.txt", "torch==2.13.0\n")
    output = tmp_path / "out"
    build_source_bundle.build(_bundle_arguments(inventory, output, environment=str(environment)))
    assert (output / "build-environment.txt").read_text() == "torch==2.13.0\n"
    manifest = json.loads((output / "manifest.json").read_text())
    assert "build-environment.txt" in manifest["sha256"]


def test_source_bundle_requires_the_openvino_plugin_notice(tmp_path: Path):
    inventory = tmp_path / "engine"
    plugin = inventory / "_internal/onnxruntime_ep_openvino"
    _touch(plugin / "libonnxruntime_providers_openvino_plugin.so")
    with pytest.raises(SystemExit, match="third-party-programs.txt"):
        build_source_bundle.build(_bundle_arguments(inventory, tmp_path / "out"))
    _touch(plugin / "third-party-programs.txt", "oneTBB, hwloc")
    output = tmp_path / "out-2"
    report = build_source_bundle.build(_bundle_arguments(inventory, output))
    notice = output / "licenses/onnxruntime-ep-openvino/third-party-programs.txt"
    assert notice.read_text() == "oneTBB, hwloc"
    assert report["components"]["openvino-plugin-notices"] == notice.relative_to(output).as_posix()


def test_source_bundle_requires_ubuntu_sources_for_every_host_library(tmp_path: Path):
    inventory = tmp_path / "LocalSR.AppDir"
    _touch(inventory / "usr/lib/libsoup-3.0.so.0")
    with pytest.raises(SystemExit, match="--apt-sources"):
        build_source_bundle.build(_bundle_arguments(inventory, tmp_path / "out"))
    files = [
        "usr/lib/libcairo.so.2",
        "usr/lib/libgnutls.so.30.37.1",
        "usr/lib/gstreamer-1.0/libgstvpx.so",
        "usr/lib/LocalSR/engine/_internal/torch/lib/libtorch_cpu.so",
        "usr/lib/LocalSR/engine/_internal/numpy/core/_multiarray_umath.cpython-311-x86_64-linux-gnu.so",
        "usr/share/icons/hicolor/index.theme",
    ]
    assert build_source_bundle.host_libraries(files) == sorted(files[:4])


def test_flattened_gtk_input_modules_are_in_ubuntu_source_inventory():
    files = [
        "usr/lib/im-am-et.so",
        "usr/lib/libpixbufloader-ani.so",
        "usr/lib/libprintbackend-cups.so",
        "usr/lib/im-settings.txt",
    ]
    assert build_source_bundle.host_libraries(files) == sorted(files[:3])


def test_bundled_libnuma_must_be_the_hosts_ubuntu_copy(tmp_path: Path, monkeypatch):
    host = tmp_path / "host/libnuma.so.1"
    _touch(host, "ubuntu build")
    monkeypatch.setattr(build_source_bundle, "host_library_path", lambda name: host)
    tree = tmp_path / "LocalSR.AppDir"
    name = "usr/lib/LocalSR/engine/_internal/torch/lib/libnuma.so.1"
    _touch(tree / name, "almalinux build")
    with pytest.raises(SystemExit, match="not the build host's Ubuntu copy"):
        build_source_bundle.verify_distribution_copies([name], tree)
    _touch(tree / name, "ubuntu build")
    assert build_source_bundle.verify_distribution_copies([name, "usr/lib/libz.so.1"], tree) == [
        name
    ]


def test_linuxdeploys_rpath_patched_copy_counts_as_the_hosts_build(tmp_path: Path, monkeypatch):
    # linuxdeploy rewrites RPATH in the host libraries it bundles; the build ID stays.
    host = _touch(tmp_path / "host/libdw.so.1", "ubuntu build")
    monkeypatch.setattr(build_source_bundle, "host_library_path", lambda name: host)
    tree = tmp_path / "LocalSR.AppDir"
    _touch(tree / "usr/lib/libdw.so.1", "ubuntu build, RPATH=$ORIGIN")
    ids = {"ubuntu build": "4f1e", "ubuntu build, RPATH=$ORIGIN": "4f1e", "almalinux": "9c2a"}
    monkeypatch.setattr(build_source_bundle, "build_id", lambda path: ids[path.read_text()])
    assert build_source_bundle.verify_distribution_copies(["usr/lib/libdw.so.1"], tree) == [
        "usr/lib/libdw.so.1"
    ]
    _touch(tree / "usr/lib/libdw.so.1", "almalinux")
    with pytest.raises(SystemExit, match="not the build host's Ubuntu copy"):
        build_source_bundle.verify_distribution_copies(["usr/lib/libdw.so.1"], tree)


@linux_symlinks
def test_build_swaps_in_the_hosts_libnuma_and_libelf(tmp_path: Path, monkeypatch):
    engine = tmp_path / "engine"
    for name in ("libnuma.so.1", "libelf.so.1"):
        _touch(tmp_path / "host" / name, f"ubuntu {name}")
        _touch(engine / "_internal/torch/lib" / name, f"almalinux {name}")
    (engine / "_internal/libnuma.so.1").symlink_to("torch/lib/libnuma.so.1")
    _touch(engine / "_internal/torch/lib/libtorch_cpu.so", "unrelated")
    monkeypatch.setattr(build_tauri_preview, "ENGINE_DIR", engine)
    monkeypatch.setattr(
        build_source_bundle, "host_library_path", lambda name: tmp_path / "host" / name
    )
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command[0])
        # Nothing in this engine links against the swapped libraries.
        return argparse.Namespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(build_tauri_preview.subprocess, "run", fake_run)
    replaced = build_tauri_preview.use_distribution_libraries()

    assert sorted(path.name for path in replaced) == ["libelf.so.1", "libnuma.so.1"]
    lib = engine / "_internal/torch/lib"
    assert (lib / "libnuma.so.1").read_text() == "ubuntu libnuma.so.1"
    assert (lib / "libelf.so.1").read_text() == "ubuntu libelf.so.1"
    assert (engine / "_internal/libnuma.so.1").is_symlink()
    assert "ldd" not in calls


@linux_symlinks
def test_swap_works_when_the_build_directory_is_a_symlink(tmp_path: Path, monkeypatch):
    # CI links build/ to a larger disk (linux-appimages.yml).
    _touch(tmp_path / "large-disk/engine/_internal/torch/lib/libdw.so.1", "almalinux")
    (tmp_path / "build").symlink_to(tmp_path / "large-disk")
    _touch(tmp_path / "host/libdw.so.1", "ubuntu")
    monkeypatch.setattr(build_tauri_preview, "ENGINE_DIR", tmp_path / "build/engine")
    monkeypatch.setattr(
        build_source_bundle, "host_library_path", lambda name: tmp_path / "host" / name
    )
    monkeypatch.setattr(
        build_tauri_preview.subprocess,
        "run",
        lambda command, **kwargs: argparse.Namespace(stdout="", stderr="", returncode=0),
    )
    assert len(build_tauri_preview.use_distribution_libraries()) == 1
    assert (tmp_path / "large-disk/engine/_internal/torch/lib/libdw.so.1").read_text() == "ubuntu"


def test_build_refuses_a_bundled_libnuma_the_host_lacks(tmp_path: Path, monkeypatch):
    engine = tmp_path / "engine"
    _touch(engine / "_internal/torch/lib/libnuma.so.1", "almalinux")
    monkeypatch.setattr(build_tauri_preview, "ENGINE_DIR", engine)
    monkeypatch.setattr(build_source_bundle, "host_library_path", lambda name: None)
    with pytest.raises(SystemExit, match="install the Ubuntu package"):
        build_tauri_preview.use_distribution_libraries()


def test_dpkg_search_output_skips_diversions_and_splits_owners():
    output = (
        "diversion by libreadline8t64 from: /lib/x86_64-linux-gnu/libhistory.so.8\n"
        "diversion by libreadline8t64 to: /lib/x86_64-linux-gnu/libhistory.so.8.2.usr-is-merged\n"
        "libreadline8t64:amd64: /usr/lib/x86_64-linux-gnu/libhistory.so.8\n"
        "libgtk-3-0t64:amd64, libgtk-3-common: /usr/lib/x86_64-linux-gnu/libgtk-3.so.0\n"
        "google-chrome-stable: /opt/google/chrome/libvulkan.so.1\n"
    )
    assert build_source_bundle.owning_packages(output) == {
        "libreadline8t64",
        "libgtk-3-0t64",
        "libgtk-3-common",
    }


def test_dsc_checksums_list_every_source_file():
    dsc = (
        "Format: 3.0 (quilt)\nSource: krb5\nVersion: 1.20.1-6ubuntu2.8\n"
        "Checksums-Sha1:\n 11 10 krb5_1.20.1.orig.tar.gz\n"
        "Checksums-Sha256:\n aa 8973449 krb5_1.20.1.orig.tar.gz\n"
        " bb 153328 krb5_1.20.1-6ubuntu2.8.debian.tar.xz\n"
        "Files:\n cc 8973449 krb5_1.20.1.orig.tar.gz\n"
    )
    assert build_source_bundle.dsc_files(dsc) == [
        ("aa", "krb5_1.20.1.orig.tar.gz"),
        ("bb", "krb5_1.20.1-6ubuntu2.8.debian.tar.xz"),
    ]


def test_source_package_spec_prefers_the_source_version():
    status = (
        "Package: libglib2.0-0t64\nSource: glib2.0 (2.80.0-6ubuntu3)\nVersion: 2.80.0-6ubuntu3.1\n"
    )
    assert build_source_bundle.source_package_spec("libglib2.0-0t64", status) == (
        "glib2.0=2.80.0-6ubuntu3"
    )
    plain = "Package: libsoup-3.0-0\nVersion: 3.4.4-5\n"
    assert (
        build_source_bundle.source_package_spec("libsoup-3.0-0", plain) == "libsoup-3.0-0=3.4.4-5"
    )


def test_source_bundle_requires_libraw_and_gcc_runtime_sources(tmp_path: Path):
    inventory = tmp_path / "engine"
    _touch(inventory / "_internal/libraw_r.25.dylib")
    _touch(inventory / "_internal/libquadmath.0.dylib")
    with pytest.raises(SystemExit, match="--extra-source libraw"):
        build_source_bundle.build(_bundle_arguments(inventory, tmp_path / "out"))
    rawpy = _touch(tmp_path / "rawpy-0.27.0.tar.gz", "rawpy source")
    gcc = tmp_path / "gcc"
    _touch(gcc / "README", "gcc source")
    output = tmp_path / "bundle"
    report = build_source_bundle.build(
        _bundle_arguments(
            inventory,
            output,
            extra_source=[f"libraw={rawpy}", f"gcc-runtime={gcc}"],
        )
    )
    assert (output / "extra-sources/libraw/rawpy-0.27.0.tar.gz").exists()
    assert (output / "extra-sources/gcc-runtime/README").exists()
    assert set(report["components"]) >= {"libraw", "gcc-runtime"}


def test_windows_rawpy_extension_needs_the_libraw_source(tmp_path: Path):
    inventory = tmp_path / "worker-dist"
    _touch(inventory / "engine/_internal/rawpy/_rawpy.cp311-win_amd64.pyd")
    with pytest.raises(SystemExit, match="--extra-source libraw"):
        build_source_bundle.build(_bundle_arguments(inventory, tmp_path / "out"))


def test_windows_openblas_dll_needs_the_gcc_runtime_source(tmp_path: Path):
    inventory = tmp_path / "worker-dist"
    _touch(
        inventory
        / "engine/_internal/numpy.libs/libopenblas64__v0.3.23-293-gc2f4bdbb-gcc_10_3_0-2bde.dll"
    )
    with pytest.raises(SystemExit, match="--extra-source gcc-runtime"):
        build_source_bundle.build(_bundle_arguments(inventory, tmp_path / "out"))


def test_source_bundle_rejects_mismatched_rawpy_extra_source(tmp_path: Path):
    inventory = tmp_path / "engine"
    _touch(inventory / "_internal/libraw_r.25.dylib")
    _touch(
        inventory / "_internal/rawpy-0.28.0.dist-info/METADATA", "Name: rawpy\nVersion: 0.28.0\n"
    )
    wrong = _touch(tmp_path / "rawpy-0.27.0.tar.gz", "wrong version")
    with pytest.raises(SystemExit, match="rawpy 0.28.0"):
        build_source_bundle.build(
            _bundle_arguments(inventory, tmp_path / "out-wrong", extra_source=[f"libraw={wrong}"])
        )
    matching = _touch(tmp_path / "rawpy-0.28.0.tar.gz", "matching version")
    output = tmp_path / "out-ok"
    report = build_source_bundle.build(
        _bundle_arguments(inventory, output, extra_source=[f"libraw={matching}"])
    )
    assert (output / "extra-sources/libraw/rawpy-0.28.0.tar.gz").exists()
    assert "libraw" in report["components"]


def test_source_bundle_accepts_registered_libraw_tarball_for_rawpy_without_sdist(tmp_path: Path):
    inventory = tmp_path / "engine"
    _touch(inventory / "_internal/libraw_r.23.0.0.dylib")
    _touch(
        inventory / "_internal/rawpy-0.25.1.dist-info/METADATA", "Name: rawpy\nVersion: 0.25.1\n"
    )
    wrong = _touch(tmp_path / "rawpy-0.28.0.tar.gz", "wrong version")
    with pytest.raises(SystemExit, match="rawpy 0.25.1"):
        build_source_bundle.build(
            _bundle_arguments(inventory, tmp_path / "out-wrong", extra_source=[f"libraw={wrong}"])
        )
    matching = _touch(tmp_path / "LibRaw-0.21.4.tar.gz", "matching LibRaw 0.21.4")
    output = tmp_path / "out-ok"
    report = build_source_bundle.build(
        _bundle_arguments(inventory, output, extra_source=[f"libraw={matching}"])
    )
    assert (output / "extra-sources/libraw/LibRaw-0.21.4.tar.gz").exists()
    assert "libraw" in report["components"]

    # LibRaw-0.21.4.tar.gz must NOT be accepted for rawpy 0.28.0.
    inventory_28 = tmp_path / "engine-28"
    _touch(inventory_28 / "_internal/libraw_r.25.dylib")
    _touch(
        inventory_28 / "_internal/rawpy-0.28.0.dist-info/METADATA", "Name: rawpy\nVersion: 0.28.0\n"
    )
    with pytest.raises(SystemExit, match="rawpy 0.28.0"):
        build_source_bundle.build(
            _bundle_arguments(
                inventory_28, tmp_path / "out-mismatch", extra_source=[f"libraw={matching}"]
            )
        )


def test_every_platform_registers_its_extra_sources():
    registry = json.loads((ROOT / "packaging/extra-sources.json").read_text())
    expected = {
        "macos-arm64": ["gcc-runtime", "libraw"],
        "macos-x86_64": ["gcc-runtime", "libraw"],
        "linux-x86_64": ["appimage-runtime", "gcc-runtime", "libfuse", "libraw", "squashfuse"],
        "windows-x86_64": ["gcc-runtime", "libraw"],
        "windows-arm64": ["libraw"],
    }
    for platform, wanted in expected.items():
        entries = fetch_extra_sources.entries_for(platform, registry)
        assert sorted(name for name, _ in entries) == wanted, platform
        for _, entry in entries:
            assert entry["url"].startswith("https://")
            assert len(entry["sha256"]) == 64


def test_fetch_extra_sources_rejects_duplicate_source_for_platform():
    registry = {
        "sources": {
            "libraw": {
                "url": "https://example.invalid/rawpy-0.28.0.tar.gz",
                "sha256": "a" * 64,
                "platforms": ["macos-arm64"],
            },
            "libraw-alt": {
                "extra_source": "libraw",
                "url": "https://example.invalid/rawpy-0.27.1.tar.gz",
                "sha256": "b" * 64,
                "platforms": ["macos-arm64"],
            },
        }
    }
    with pytest.raises(ValueError, match="duplicate extra-source 'libraw'"):
        fetch_extra_sources.entries_for("macos-arm64", registry)


def _rawpy_version_in_requirements_lock(path: Path) -> str:
    match = re.search(r"^rawpy==([^\s\\]+)", path.read_text(encoding="utf-8"), re.MULTILINE)
    assert match is not None, f"rawpy pin missing from {path}"
    return match.group(1)


def test_extra_sources_libraw_matches_every_platform_lock():
    registry = json.loads((ROOT / "packaging/extra-sources.json").read_text(encoding="utf-8"))
    uv_lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    mac_versions = [pkg["version"] for pkg in uv_lock["package"] if pkg["name"] == "rawpy"]
    assert len(mac_versions) == 1, f"expected one rawpy package in uv.lock, got {mac_versions}"

    locks_by_platform: dict[str, list[tuple[str, str]]] = {
        "macos-arm64": [("uv.lock", mac_versions[0])],
        "macos-x86_64": [],
        "linux-x86_64": [],
        "windows-x86_64": [],
        "windows-arm64": [],
    }
    for lock_path in sorted((ROOT / "requirements" / "locks").glob("*.txt")):
        stem = lock_path.stem
        matched_platform = next(
            (
                plat
                for plat in ("macos-x86_64", "linux-x86_64", "windows-x86_64", "windows-arm64")
                if stem.startswith(f"{plat}-")
            ),
            None,
        )
        assert matched_platform is not None, f"unmapped lock file: {lock_path.name}"
        locks_by_platform[matched_platform].append(
            (lock_path.name, _rawpy_version_in_requirements_lock(lock_path))
        )

    for platform, lock_versions in locks_by_platform.items():
        assert lock_versions, f"no locks found for {platform}"
        versions = {ver for _, ver in lock_versions}
        assert len(versions) == 1, f"{platform} locks disagree on rawpy version: {lock_versions}"
        locked_version = next(iter(versions))
        entries = dict(fetch_extra_sources.entries_for(platform, registry))
        assert "libraw" in entries, (
            f"{platform} missing libraw entry in packaging/extra-sources.json"
        )
        libraw = entries["libraw"]
        archive_name = libraw["url"].rsplit("/", 1)[-1]
        if libraw.get("rawpy_version"):
            assert libraw["rawpy_version"] == locked_version, (
                f"{platform} locks rawpy {locked_version}, but extra-sources.json declares "
                f"rawpy_version {libraw['rawpy_version']}"
            )
            assert archive_name.startswith("LibRaw-") and archive_name.endswith(".tar.gz"), (
                f"{platform} extra-sources.json URL should be an upstream LibRaw archive: "
                f"{libraw['url']}"
            )
        else:
            expected_archive = f"rawpy-{locked_version}.tar.gz"
            assert archive_name == expected_archive, (
                f"{platform} locks rawpy {locked_version}, but extra-sources.json points to "
                f"{libraw['url']}"
            )
        assert f"rawpy {locked_version}" in libraw["component"], (
            f"{platform} extra-sources component should name rawpy {locked_version}: "
            f"{libraw['component']}"
        )

    mac_archive = f"rawpy-{mac_versions[0]}.tar.gz"
    mac_script = (ROOT / "scripts" / "release_macos_beta.sh").read_text(encoding="utf-8")
    referenced = set(re.findall(r"rawpy-[0-9.]+\.tar\.gz", mac_script))
    assert referenced == {mac_archive}, (
        f"scripts/release_macos_beta.sh references {referenced}, expected {{{mac_archive!r}}}"
    )
    assert f"build/extra-sources/{mac_archive}" in mac_script
    assert f"--extra-source libraw=build/extra-sources/{mac_archive}" in mac_script


def test_third_party_notices_cover_media_codecs_winpthreads_libraw_and_nccl():
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    # C-2: LibRaw versions per platform
    assert "0.22.2" in notices and "0.28.0" in notices
    assert "0.22.1" in notices and "0.27.1" in notices
    # C-4: LGPL media runtime codec libraries and Windows winpthreads notices reproduced verbatim
    for snippet in (
        "Copyright © 2018-2025, VideoLAN and dav1d authors",
        "BSD 3-Clause Clear License",
        "Copyright (c) 2021, Alliance for Open Media",
        "Alliance for Open Media Patent License 1.0",
        "Copyright (c) 2010, The WebM Project authors",
        "Additional IP Rights Grant (Patents)",
        "Copyright 2001-2023 Xiph.Org, Skype Limited, Octasic",
        "https://datatracker.ietf.org/ipr/1524/",
        "Copyright (c) 2011 mingw-w64 project",
        "(C) 2010 Lockless Inc.",
    ):
        assert snippet in notices, f"THIRD_PARTY_NOTICES.md missing notice text: {snippet!r}"
    # C-7: NCCL is Apache-2.0 (with parts retaining BSD-3-Clause), not BSD-3-Clause alone
    collapsed = " ".join(notices.split())
    assert "NCCL is BSD-3-Clause" not in collapsed
    assert "NCCL is Apache-2.0" in collapsed
    policy = json.loads(
        (ROOT / "packaging/nvidia/redistributables.json").read_text(encoding="utf-8")
    )
    nccl = next(entry for entry in policy["allowed"] if entry["component"] == "NCCL")
    assert nccl["basis"].startswith("Apache-2.0")
    assert "Most of this project is licensed under the Apache-2 license" in nccl["basis"]
    # C-9: CUDA Toolkit EULA update date and 2026-12-18 re-check recorded in summary
    assert "2026-12-03" in policy["summary"]
    assert "2026-12-18" in policy["summary"]
    # C-8: tauri_worker.spec excludes unused libnvblas.so while noting it is in Attachment A
    worker_spec = (ROOT / "packaging/tauri_worker.spec").read_text(encoding="utf-8")
    assert '"libnvblas.so"' in worker_spec
    assert "listed in Attachment A, excluded because LocalSR does not load it" in worker_spec


def test_appimage_never_keeps_driver_stubs_or_host_wayland(tmp_path: Path):
    appdir = tmp_path / "LocalSR.AppDir"
    drop = [
        _touch(appdir / "usr/lib/libcuda.so.1", "stub"),
        _touch(appdir / "usr/lib/librdmacm.so.1", "stub"),
        _touch(appdir / "usr/lib/libwayland-client.so.0"),
        _touch(appdir / "usr/lib/libwayland-egl.so.1"),
    ]
    keep = [
        _touch(appdir / "usr/lib/libwebkit2gtk-4.1.so.0"),
        _touch(appdir / "usr/lib/LocalSR/engine/_internal/torch/lib/libcaffe2_nvrtc.so"),
    ]
    removed = build_tauri_preview.remove_host_provided_libraries(appdir)
    assert sorted(removed) == sorted(drop)
    assert all(path.exists() for path in keep)


def test_unversioned_copies_of_distribution_libraries_are_swapped_and_checked(
    tmp_path: Path, monkeypatch
):
    # PyTorch's ROCm engine also carries libnuma.so and libelf.so as regular files.
    engine = tmp_path / "engine"
    lib = engine / "_internal/torch/lib"
    for name in ("libnuma.so.1", "libnuma.so", "libelf.so", "libdrm.so.2"):
        _touch(lib / name, f"almalinux {name}")
    _touch(tmp_path / "host/libnuma.so.1", "ubuntu libnuma")
    _touch(tmp_path / "host/libelf.so.1", "ubuntu libelf")
    sonames = {
        "libnuma.so": "libnuma.so.1",
        "libelf.so": "libelf.so.1",
        "libdrm.so.2": "libdrm.so.2",
    }
    monkeypatch.setattr(build_source_bundle, "elf_soname", lambda path: sonames.get(path.name))
    monkeypatch.setattr(
        build_source_bundle, "host_library_path", lambda name: tmp_path / "host" / name
    )
    monkeypatch.setattr(build_tauri_preview, "ENGINE_DIR", engine)
    monkeypatch.setattr(
        build_tauri_preview.subprocess,
        "run",
        lambda command, **kwargs: argparse.Namespace(stdout="", stderr="", returncode=0),
    )
    monkeypatch.setattr(build_source_bundle, "build_id", lambda path: None)

    files = [f"_internal/torch/lib/{n}" for n in ("libnuma.so.1", "libnuma.so", "libelf.so")]
    with pytest.raises(SystemExit, match="libnuma.so is not"):
        build_source_bundle.verify_distribution_copies(files[1:2], engine)

    replaced = build_tauri_preview.use_distribution_libraries()

    assert sorted(path.name for path in replaced) == ["libelf.so", "libnuma.so", "libnuma.so.1"]
    assert (lib / "libnuma.so").read_text() == "ubuntu libnuma"
    assert (lib / "libelf.so").read_text() == "ubuntu libelf"
    assert (lib / "libdrm.so.2").read_text() == "almalinux libdrm.so.2"
    assert build_source_bundle.verify_distribution_copies(files, engine) == files


class _Response:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self) -> bytes:
        return self.body


def _http_error(code: int):
    import urllib.error

    return urllib.error.HTTPError("https://snapshot.example/x", code, "status", {}, None)


def test_snapshot_reads_retry_server_errors_and_treat_404_as_absent(monkeypatch):
    # snapshot.ubuntu.com answered 503 during the 0.6.1 Linux builds and ended them.
    answers = [_http_error(503), _http_error(503), _Response(b"source")]
    sleeps = []

    def urlopen(_url, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(build_source_bundle.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(build_source_bundle.time, "sleep", sleeps.append)
    assert build_source_bundle._archive_read("https://snapshot.example/x", 60) == b"source"
    assert sleeps == list(build_source_bundle.ARCHIVE_RETRY_SECONDS[:2])

    answers[:] = [_http_error(404)]
    assert build_source_bundle._archive_read("https://snapshot.example/x", 60) is None


def test_snapshot_reads_give_up_after_the_retries(monkeypatch):
    calls = []

    def urlopen(_url, timeout):
        calls.append(_url)
        raise _http_error(503)

    monkeypatch.setattr(build_source_bundle.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(build_source_bundle.time, "sleep", lambda _s: None)
    with pytest.raises(SystemExit, match="kept failing"):
        build_source_bundle._archive_read("https://snapshot.example/x", 60)
    assert len(calls) == len(build_source_bundle.ARCHIVE_RETRY_SECONDS) + 1


def test_apt_sources_uses_verified_cache_and_redownloads_corrupt_entries(
    tmp_path: Path, monkeypatch
):
    import hashlib

    archive_body = b"ubuntu source tarball bytes\n"
    archive_sha = hashlib.sha256(archive_body).hexdigest()
    dsc_name = "demo_1.0-1ubuntu1.dsc"
    tar_name = "demo_1.0.orig.tar.gz"
    dsc_body = (
        "Format: 3.0 (quilt)\n"
        "Source: demo\n"
        "Version: 1.0-1ubuntu1\n"
        "Checksums-Sha256:\n"
        f" {archive_sha} {len(archive_body)} {tar_name}\n"
    ).encode("utf-8")

    apt_calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        if command[0] == "dpkg" and command[1] == "-S":
            return argparse.Namespace(
                stdout="libdemo1:amd64: /usr/lib/x86_64-linux-gnu/libdemo.so.1\n",
                returncode=0,
            )
        if command[0] == "dpkg" and command[1] == "-s":
            return argparse.Namespace(
                stdout="Package: libdemo1\nSource: demo\nVersion: 1.0-1ubuntu1\n",
                returncode=0,
            )
        if command[:3] == ["apt-get", "source", "--download-only"]:
            apt_calls.append(list(command))
            cwd = Path(kwargs["cwd"])
            (cwd / dsc_name).write_bytes(dsc_body)
            (cwd / tar_name).write_bytes(archive_body)
            return argparse.Namespace(stdout="", returncode=0)
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(build_source_bundle.subprocess, "run", fake_run)
    cache = tmp_path / "apt-cache"
    tree = tmp_path / "appdir"

    dest1 = tmp_path / "out1"
    fetched1 = build_source_bundle.apt_sources(
        ["usr/lib/libdemo.so.1"], tree, dest1, cache_dir=cache
    )
    assert fetched1 == ["demo=1.0-1ubuntu1"]
    assert len(apt_calls) == 1
    assert (dest1 / dsc_name).read_bytes() == dsc_body
    assert (dest1 / tar_name).read_bytes() == archive_body

    # Warm cache: no network or apt-get source call.
    dest2 = tmp_path / "out2"
    fetched2 = build_source_bundle.apt_sources(
        ["usr/lib/libdemo.so.1"], tree, dest2, cache_dir=cache
    )
    assert fetched2 == ["demo=1.0-1ubuntu1"]
    assert len(apt_calls) == 1
    assert (dest2 / dsc_name).read_bytes() == dsc_body
    assert (dest2 / tar_name).read_bytes() == archive_body

    # Tampered cached tarball fails .dsc checksum verification and triggers a clean redownload.
    cached_tars = list(cache.rglob(tar_name))
    assert len(cached_tars) == 1
    cached_tars[0].write_bytes(b"corrupted")
    dest3 = tmp_path / "out3"
    fetched3 = build_source_bundle.apt_sources(
        ["usr/lib/libdemo.so.1"], tree, dest3, cache_dir=cache
    )
    assert fetched3 == ["demo=1.0-1ubuntu1"]
    assert len(apt_calls) == 2
    assert (dest3 / tar_name).read_bytes() == archive_body
    assert cached_tars[0].read_bytes() == archive_body


# RC2 (run 51430927692): the runner image had gcc-12 12.3.0-1ubuntu1~22.04.4, published to
# jammy-security on 2026-12-11 and superseded by ~22.04.5 on 2026-12-14. The archive's
# Sources index lists only the newest version, so apt-get source could not find it, and the
# snapshot ages (7, 14, ... days) jumped over the three days it was live.
GCC_VERSION = "12.3.0-1ubuntu1~22.04.4"


def test_source_package_spec_maps_binaries_to_their_source_and_version():
    # Source field without a version: the source has the binary's version.
    libgcc = f"Package: libgcc-s1\nSource: gcc-12\nVersion: {GCC_VERSION}\nArchitecture: amd64\n"
    assert build_source_bundle.source_package_spec("libgcc-s1", libgcc) == f"gcc-12={GCC_VERSION}"
    # Source field with a version that differs from the binary's.
    rebuilt = (
        f"Package: libatomic1\nSource: gcc-12 (12.3.0-1ubuntu1~22.04.3)\nVersion: {GCC_VERSION}\n"
    )
    assert build_source_bundle.source_package_spec("libatomic1", rebuilt) == (
        "gcc-12=12.3.0-1ubuntu1~22.04.3"
    )
    # The epoch stays: apt and Launchpad both name versions with it.
    orc = "Package: liborc-0.4-0\nSource: orc\nVersion: 1:0.4.32-2ubuntu0.1\n"
    assert build_source_bundle.source_package_spec("liborc-0.4-0", orc) == (
        "orc=1:0.4.32-2ubuntu0.1"
    )
    # No version would fetch the newest source instead of the shipped one.
    with pytest.raises(SystemExit, match="no version"):
        build_source_bundle.source_package_spec("libdemo1", "Package: libdemo1\n")
    with pytest.raises(SystemExit, match="no status"):
        build_source_bundle.source_package_specs("libdemo1", "")


def test_source_package_specs_cover_every_installed_architecture():
    status = (
        f"Package: libgcc-s1\nArchitecture: amd64\nSource: gcc-12\nVersion: {GCC_VERSION}\n\n"
        "Package: libgcc-s1\nArchitecture: i386\nSource: gcc-12\n"
        "Version: 12.3.0-1ubuntu1~22.04.5\n\n"
        f"Package: libgcc-s1\nArchitecture: armhf\nSource: gcc-12\nVersion: {GCC_VERSION}\n"
    )
    assert build_source_bundle.source_package_specs("libgcc-s1", status) == [
        f"gcc-12={GCC_VERSION}",
        "gcc-12=12.3.0-1ubuntu1~22.04.5",
    ]


def _fetch_chain(monkeypatch, *, apt_ok: bool, launchpad_ok: bool, snapshot_ok: bool):
    calls: list[tuple[str, list[str]]] = []

    def fake_run(command, **kwargs):
        assert command == ["apt-get", "source", "--download-only", f"gcc-12={GCC_VERSION}"]
        cwd = Path(kwargs["cwd"])
        calls.append(("apt", sorted(path.name for path in cwd.iterdir())))
        # A failed apt-get source can leave a partial download behind.
        (cwd / "gcc-12_12.3.0.orig.tar.gz").write_bytes(b"partial")
        return argparse.Namespace(returncode=0 if apt_ok else 100)

    def archive(name, ok):
        def fetch(source, version, destination):
            assert (source, version) == ("gcc-12", GCC_VERSION)
            calls.append((name, sorted(path.name for path in destination.iterdir())))
            return ok

        return fetch

    monkeypatch.setattr(build_source_bundle.subprocess, "run", fake_run)
    monkeypatch.setattr(build_source_bundle, "launchpad_source", archive("launchpad", launchpad_ok))
    monkeypatch.setattr(build_source_bundle, "snapshot_source", archive("snapshot", snapshot_ok))
    return calls


def test_source_fetch_tries_apt_then_launchpad_then_snapshot(tmp_path: Path, monkeypatch):
    calls = _fetch_chain(monkeypatch, apt_ok=True, launchpad_ok=True, snapshot_ok=True)
    assert build_source_bundle.fetch_source_package("gcc-12", GCC_VERSION, tmp_path) == "apt"
    assert [name for name, _ in calls] == ["apt"]

    staging = tmp_path / "launchpad"
    staging.mkdir()
    calls = _fetch_chain(monkeypatch, apt_ok=False, launchpad_ok=True, snapshot_ok=True)
    assert build_source_bundle.fetch_source_package("gcc-12", GCC_VERSION, staging) == "launchpad"
    # Launchpad starts from an empty directory, not apt's partial download.
    assert calls == [("apt", []), ("launchpad", [])]

    staging = tmp_path / "snapshot"
    staging.mkdir()
    calls = _fetch_chain(monkeypatch, apt_ok=False, launchpad_ok=False, snapshot_ok=True)
    assert build_source_bundle.fetch_source_package("gcc-12", GCC_VERSION, staging) == "snapshot"
    assert calls == [("apt", []), ("launchpad", []), ("snapshot", [])]


def test_source_fetch_fails_the_build_when_no_archive_has_the_version(tmp_path: Path, monkeypatch):
    calls = _fetch_chain(monkeypatch, apt_ok=False, launchpad_ok=False, snapshot_ok=False)
    with pytest.raises(SystemExit, match=r"no source package found for gcc-12=12\.3\.0"):
        build_source_bundle.fetch_source_package("gcc-12", GCC_VERSION, tmp_path)
    assert [name for name, _ in calls] == ["apt", "launchpad", "snapshot"]


def _launchpad(
    monkeypatch,
    *,
    files: dict[str, bytes],
    dsc_lists: dict[str, bytes] | None = None,
    listed_digests: dict[str, str] | None = None,
    published: bool = True,
    dsc_version: str = GCC_VERSION,
):
    """A fake Launchpad serving gcc-12 at GCC_VERSION; returns the URLs it was asked for."""
    import hashlib
    import urllib.parse

    dsc_name = f"gcc-12_{GCC_VERSION}.dsc"
    in_dsc = files if dsc_lists is None else dsc_lists
    checksums = "".join(
        f" {hashlib.sha256(body).hexdigest()} {len(body)} {name}\n" for name, body in in_dsc.items()
    )
    dsc = (
        "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA512\n\nFormat: 3.0 (quilt)\n"
        f"Source: gcc-12\nBinary: libgcc-s1, libatomic1\nVersion: {dsc_version}\n"
        f"Checksums-Sha256:\n{checksums}Files:\n x 1 y\n"
    ).encode()
    served = {dsc_name: dsc, **files}
    prefix = f"{build_source_bundle.LAUNCHPAD_SOURCE_FILES}gcc-12/{GCC_VERSION}/"
    publication = f"{build_source_bundle.LAUNCHPAD_ARCHIVE_API}/+sourcepub/19033416"
    listing = [
        {
            "url": prefix + name,
            "size": len(body),
            "sha256": (listed_digests or {}).get(name, hashlib.sha256(body).hexdigest()),
        }
        for name, body in served.items()
    ]
    asked: list[str] = []

    def urlopen(url, timeout):
        asked.append(url)
        if url.startswith(f"{build_source_bundle.LAUNCHPAD_ARCHIVE_API}?"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            assert query["ws.op"] == ["getPublishedSources"]
            assert query["exact_match"] == ["true"]
            hit = published and query["source_name"] == ["gcc-12"]
            hit = hit and query["version"] == [GCC_VERSION]
            entries = [
                {
                    "self_link": publication,
                    "source_package_name": "gcc-12",
                    "source_package_version": GCC_VERSION,
                    "pocket": "Security",
                    "status": "Superseded",
                }
            ]
            return _Response(json.dumps({"entries": entries if hit else []}).encode())
        if url == f"{publication}?ws.op=sourceFileUrls&include_meta=true":
            return _Response(json.dumps(listing).encode())
        if url.startswith(prefix) and url[len(prefix) :] in served:
            return _Response(served[url[len(prefix) :]])
        raise _http_error(404)

    monkeypatch.setattr(build_source_bundle.urllib.request, "urlopen", urlopen)
    return asked


GCC_FILES = {
    "gcc-12_12.3.0.orig.tar.gz": b"gcc 12.3.0 upstream source",
    f"gcc-12_{GCC_VERSION}.debian.tar.xz": b"ubuntu packaging",
}


def test_launchpad_supplies_a_superseded_version_and_checks_every_file(tmp_path: Path, monkeypatch):
    asked = _launchpad(monkeypatch, files=GCC_FILES)
    assert build_source_bundle.launchpad_source("gcc-12", GCC_VERSION, tmp_path) is True
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(
        [f"gcc-12_{GCC_VERSION}.dsc", *GCC_FILES]
    )
    for name, body in GCC_FILES.items():
        assert (tmp_path / name).read_bytes() == body
    assert build_source_bundle._cached_apt_package_files(tmp_path, f"gcc-12={GCC_VERSION}")
    assert "version=12.3.0-1ubuntu1~22.04.4" in asked[0]


def test_launchpad_without_the_publication_lets_the_next_archive_try(tmp_path: Path, monkeypatch):
    _launchpad(monkeypatch, files=GCC_FILES, published=False)
    assert build_source_bundle.launchpad_source("gcc-12", GCC_VERSION, tmp_path) is False
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"listed_digests": {"gcc-12_12.3.0.orig.tar.gz": "0" * 64}}, "SHA-256 Launchpad lists"),
        ({"dsc_lists": {"gcc-12_12.3.0.orig.tar.gz": b"other"}}, "lists other files"),
        ({"dsc_version": "12.3.0-1ubuntu1~22.04.5"}, "does not describe"),
        (
            {
                "dsc_lists": {
                    "gcc-12_12.3.0.orig.tar.gz": b"tampered",
                    f"gcc-12_{GCC_VERSION}.debian.tar.xz": b"ubuntu packaging",
                }
            },
            "does not match its .dsc digest",
        ),
    ],
)
def test_launchpad_files_that_do_not_match_fail_the_build(
    tmp_path: Path, monkeypatch, change, message
):
    _launchpad(monkeypatch, files=GCC_FILES, **change)
    with pytest.raises(SystemExit, match=message):
        build_source_bundle.launchpad_source("gcc-12", GCC_VERSION, tmp_path)


def test_apt_sources_bundles_launchpad_source_when_apt_lacks_the_version(
    tmp_path: Path, monkeypatch
):
    apt_calls = []

    def fake_run(command, **kwargs):
        if command[:2] == ["dpkg", "-S"]:
            return argparse.Namespace(
                stdout="libatomic1:amd64: /usr/lib/x86_64-linux-gnu/libatomic.so.1\n",
                returncode=0,
            )
        if command[:2] == ["dpkg", "-s"]:
            return argparse.Namespace(
                stdout=f"Package: libatomic1\nSource: gcc-12\nVersion: {GCC_VERSION}\n",
                returncode=0,
            )
        if command[:3] == ["apt-get", "source", "--download-only"]:
            apt_calls.append(command[3])
            return argparse.Namespace(returncode=100)
        raise AssertionError(command)

    def no_snapshot(*_args):
        raise AssertionError("snapshot.ubuntu.com is only asked when Launchpad fails")

    monkeypatch.setattr(build_source_bundle.subprocess, "run", fake_run)
    monkeypatch.setattr(build_source_bundle, "snapshot_source", no_snapshot)
    _launchpad(monkeypatch, files=GCC_FILES)
    cache = tmp_path / "cache"
    out = tmp_path / "out"
    specs = build_source_bundle.apt_sources(
        ["usr/lib/libatomic.so.1"], tmp_path / "appdir", out, cache_dir=cache
    )
    assert specs == [f"gcc-12={GCC_VERSION}"]
    assert apt_calls == [f"gcc-12={GCC_VERSION}"]
    assert sorted(path.name for path in out.iterdir()) == sorted(
        [f"gcc-12_{GCC_VERSION}.dsc", *GCC_FILES]
    )
    assert (cache / "gcc-12" / GCC_VERSION / f"gcc-12_{GCC_VERSION}.dsc").is_file()

    # Without a cache the same files land in the bundle and no staging directory stays.
    plain = tmp_path / "plain"
    build_source_bundle.apt_sources(["usr/lib/libatomic.so.1"], tmp_path / "appdir", plain)
    assert sorted(path.name for path in plain.iterdir()) == sorted(
        [f"gcc-12_{GCC_VERSION}.dsc", *GCC_FILES]
    )


def test_apt_sources_refuses_apt_files_that_do_not_match_their_dsc(tmp_path: Path, monkeypatch):
    def fake_run(command, **kwargs):
        if command[:2] == ["dpkg", "-S"]:
            return argparse.Namespace(
                stdout="libdemo1:amd64: /usr/lib/x86_64-linux-gnu/libdemo.so.1\n", returncode=0
            )
        if command[:2] == ["dpkg", "-s"]:
            return argparse.Namespace(stdout="Package: libdemo1\nVersion: 1.0\n", returncode=0)
        cwd = Path(kwargs["cwd"])
        (cwd / "libdemo1_1.0.tar.xz").write_bytes(b"demo")
        (cwd / "libdemo1_1.0.dsc").write_text(
            f"Checksums-Sha256:\n {'0' * 64} 4 libdemo1_1.0.tar.xz\n"
        )
        return argparse.Namespace(returncode=0)

    monkeypatch.setattr(build_source_bundle.subprocess, "run", fake_run)
    with pytest.raises(SystemExit, match="do not match"):
        build_source_bundle.apt_sources(["usr/lib/libdemo.so.1"], tmp_path, tmp_path / "out")


def test_fetch_extra_sources_verify_only_rejects_mismatched_bytes_without_downloading(
    tmp_path: Path, monkeypatch
):
    import hashlib

    rawpy_bytes = b"exact rawpy 0.28.0 archive bytes\n"
    gcc_bytes = b"exact gcc 11.3.0-2 archive bytes\n"
    rawpy_path = tmp_path / "rawpy-0.28.0.tar.gz"
    gcc_path = tmp_path / "gcc-11.3.0-2.tar.gz"
    rawpy_path.write_bytes(rawpy_bytes)
    gcc_path.write_bytes(gcc_bytes)

    registry = {
        "schema_version": 1,
        "sources": {
            "libraw": {
                "extra_source": "libraw",
                "url": "https://example.invalid/rawpy-0.28.0.tar.gz",
                "sha256": hashlib.sha256(rawpy_bytes).hexdigest(),
                "platforms": ["macos-arm64"],
            },
            "gcc-runtime": {
                "url": "https://example.invalid/gcc-11.3.0-2.tar.gz",
                "sha256": hashlib.sha256(gcc_bytes).hexdigest(),
                "platforms": ["macos-arm64"],
            },
        },
    }
    registry_file = tmp_path / "extra-sources.json"
    registry_file.write_text(json.dumps(registry), encoding="utf-8")

    def forbid_download(*_args, **_kwargs):
        raise AssertionError("verification must never download")

    monkeypatch.setattr(fetch_extra_sources.urllib.request, "urlopen", forbid_download)
    monkeypatch.setattr(fetch_extra_sources, "REGISTRY", registry_file)

    verified = fetch_extra_sources.verify_local(
        "macos-arm64",
        {"libraw": rawpy_path, "gcc-runtime": gcc_path},
        registry,
    )
    assert verified == {"libraw": rawpy_path, "gcc-runtime": gcc_path}
    assert (
        fetch_extra_sources.main(
            [
                "--platform",
                "macos-arm64",
                "--verify-only",
                "--extra-source",
                f"libraw={rawpy_path}",
                "--extra-source",
                f"gcc-runtime={gcc_path}",
            ]
        )
        == 0
    )

    # Correctly named archive with different bytes must be rejected without downloading.
    rawpy_path.write_bytes(b"corrupted rawpy archive bytes\n")
    with pytest.raises(SystemExit, match="SHA-256"):
        fetch_extra_sources.verify_local(
            "macos-arm64",
            {"libraw": rawpy_path, "gcc-runtime": gcc_path},
            registry,
        )
    with pytest.raises(SystemExit, match="SHA-256"):
        fetch_extra_sources.main(
            [
                "--platform",
                "macos-arm64",
                "--verify-only",
                "--extra-source",
                f"libraw={rawpy_path}",
                "--extra-source",
                f"gcc-runtime={gcc_path}",
            ]
        )

    # Restore rawpy and tamper with gcc-runtime instead.
    rawpy_path.write_bytes(rawpy_bytes)
    gcc_path.write_bytes(b"corrupted gcc archive bytes\n")
    with pytest.raises(SystemExit, match="SHA-256"):
        fetch_extra_sources.verify_local(
            "macos-arm64",
            {"libraw": rawpy_path, "gcc-runtime": gcc_path},
            registry,
        )

    # Wrong filename or missing file must also fail without downloading.
    gcc_path.write_bytes(gcc_bytes)
    wrong_name = tmp_path / "rawpy-0.27.1.tar.gz"
    wrong_name.write_bytes(rawpy_bytes)
    with pytest.raises(SystemExit, match="rawpy-0.28.0.tar.gz"):
        fetch_extra_sources.verify_local(
            "macos-arm64",
            {"libraw": wrong_name, "gcc-runtime": gcc_path},
            registry,
        )
    with pytest.raises(SystemExit, match="missing"):
        fetch_extra_sources.verify_local(
            "macos-arm64",
            {"libraw": tmp_path / "missing-rawpy-0.28.0.tar.gz", "gcc-runtime": gcc_path},
            registry,
        )


def test_l1_intel_notices_and_xpu_labs_wording():
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    collapsed = " ".join(notices.split())
    # L-1: Intel OpenMP and oneMKL notices must be present with verbatim ISSL text.
    for snippet in (
        "libiomp5md.dll",
        "libiompstubs5md.dll",
        "Intel End User License Agreement for Developer Tools",
        "reverse engineered",
        "torch_cpu",
        "Intel Simplified Software License (Version October 2022)",
        "Redistributions must reproduce the above copyright notice and these terms of use",
        "No reverse engineering, decompilation, or disassembly of the Software is permitted",
    ):
        assert snippet in collapsed, f"THIRD_PARTY_NOTICES.md missing L-1 notice text: {snippet!r}"

    licensing_doc = (ROOT / "docs/licensing-media.md").read_text(encoding="utf-8")
    xpu_doc = licensing_doc.split("**Intel XPU (Linux", 1)[1].split("\n- **", 1)[0]
    assert "conflicts with LGPL relinking" not in xpu_doc
    assert "oneAPI" in xpu_doc
    assert "Labs" in xpu_doc

    platforms_doc = (ROOT / "docs/platforms.md").read_text(encoding="utf-8")
    xpu_plat = platforms_doc.split("**Intel XPU on Linux**", 1)[1].split("- **Windows ARM64", 1)[0]
    assert "conflicts with LGPL relinking" not in xpu_plat
    assert "oneAPI" in xpu_plat
    assert "Level Zero" in xpu_plat
    assert "Labs" in xpu_plat


def test_intel_xpu_owner_acceptance_notices_and_eula_section_7_3_passthrough():
    eula_url = (
        "https://www.intel.com/content/www/us/en/developer/articles/license/"
        "end-user-license-agreement.html"
    )
    passthrough_quote = (
        "Any Redistributables provided to You by Intel in Executable Code can only be "
        "distributed (i) in Executable Code, and (ii) subject to a license agreement that "
        "prohibits reverse engineering, decompiling or disassembly of those Redistributables"
    )

    licensing_doc = (ROOT / "docs/licensing-media.md").read_text(encoding="utf-8")
    collapsed_doc = " ".join(licensing_doc.split())
    withheld_section = collapsed_doc.split("## Withheld packages", 1)[1].split(
        "Published packages:", 1
    )[0]
    assert "Intel XPU" not in withheld_section
    assessment = collapsed_doc.split("## Legal assessment", 1)[1]
    for snippet in (
        "21 December 2026",
        "Hermes Reisner",
        "linux-x86_64-xpu",
        "Intel End User License Agreement for Developer Tools",
        "Intel Simplified Software License",
        "febfb69a5b058f55",
        "7.3",
        eula_url,
        "collect_xpu_runtime.py",
        "RECORD",
    ):
        assert snippet in assessment, (
            f"docs/licensing-media.md missing 21 Dec XPU acceptance term: {snippet!r}"
        )

    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    collapsed_notices = " ".join(notices.split())
    xpu_section = collapsed_notices.split(
        "**Intel XPU oneAPI runtime (Linux Intel XPU Labs edition)**", 1
    )[1].split("- **macOS system codecs**", 1)[0]
    for snippet in (
        "Intel Arc and Core Ultra GPUs (Labs)",
        "Intel End User License Agreement for Developer Tools",
        "Version August 2024",
        eula_url,
        passthrough_quote,
        "libsycl.so.9",
        "libur_loader.so.0",
        "libur_adapter_level_zero.so.0",
        "libur_adapter_level_zero_v2.so.0",
        "libur_adapter_opencl.so.0",
        "libmkl_sycl_blas.so.6",
        "libccl.so.2",
        "libpti_view.so.1",
        "libumf.so.1",
        "libhwloc.so.15",
        "Intel Simplified Software License (Version October 2022)",
        "Section 6.1",
        "disclaims all warranties of any kind",
        "Section 7",
        "7.3",
        "binding",
        "loss of revenue",
        "loss of, damage to, or corruption of data",
        "indirect, incidental, special or consequential",
        "$100",
        "U.S. Government",
        "libze_loader.so.1",
        "ocl-icd",
    ):
        assert snippet in xpu_section, (
            f"THIRD_PARTY_NOTICES.md XPU notice missing required clause: {snippet!r}"
        )
    # Descriptive wording only (EULA §2.1.D(4)(ii)-(iii)): no marketing/certification claims.
    lower_xpu = xpu_section.lower()
    assert "optimised by intel" not in lower_xpu
    assert "optimized by intel" not in lower_xpu
    assert "not certified, guaranteed or endorsed by intel" in lower_xpu

    exceptions = " ".join((ROOT / "LICENSE-EXCEPTIONS").read_text(encoding="utf-8").split())
    for term in ("SYCL/DPC++", "Unified Runtime", "oneCCL", "UMF", "PTI"):
        assert term in exceptions, f"LICENSE-EXCEPTIONS missing explicit XPU runtime term: {term!r}"


def test_l1_intel_openmp_owner_acceptance_and_passthrough_terms():
    eula_url = (
        "https://www.intel.com/content/www/us/en/developer/articles/license/"
        "end-user-license-agreement.html"
    )
    passthrough_quote = (
        "Any Redistributables provided to You by Intel in Executable Code can only be "
        "distributed (i) in Executable Code, and (ii) subject to a license agreement that "
        "prohibits reverse engineering, decompiling or disassembly of those Redistributables"
    )
    indemnity_quote = (
        "indemnify, hold harmless, and defend Intel and its suppliers from and against any "
        "claims or lawsuits, costs, damages, and expenses, including attorney fees"
    )

    licensing_doc = (ROOT / "docs/licensing-media.md").read_text(encoding="utf-8")
    collapsed_doc = " ".join(licensing_doc.split())
    assert "(such as Intel OpenMP)" not in collapsed_doc
    assessment = collapsed_doc.split("## Legal assessment", 1)[1]
    for snippet in (
        "20 December 2026",
        "Hermes Reisner",
        "libiomp5md.dll",
        "libiompstubs5md.dll",
        "Intel End User License Agreement for Developer Tools",
        "2.1.D",
        eula_url,
        passthrough_quote,
        indemnity_quote,
        "0.8.1",
    ):
        assert snippet in assessment, f"docs/licensing-media.md missing L-1 acceptance: {snippet!r}"

    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    collapsed_notices = " ".join(notices.split())
    intel_section = collapsed_notices.split(
        "**Intel OpenMP and oneMKL (PyTorch x86-64 builds)**", 1
    )[1].split("- **macOS system codecs**", 1)[0]
    for snippet in (
        "libiomp5md.dll",
        "libiompstubs5md.dll",
        "Intel End User License Agreement for Developer Tools",
        "2.1.D",
        eula_url,
        passthrough_quote,
        "reverse engineered, decompiled or disassembled",
    ):
        assert snippet in intel_section, (
            f"THIRD_PARTY_NOTICES.md missing Intel EULA pass-through clause: {snippet!r}"
        )


def test_intel_openmp_eula_section_7_3_passthrough_terms():
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    collapsed_notices = " ".join(notices.split())
    intel_section = collapsed_notices.split(
        "**Intel OpenMP and oneMKL (PyTorch x86-64 builds)**", 1
    )[1].split("- **macOS system codecs**", 1)[0]

    for snippet in (
        "Section 7",
        "7.3",
        "binding",
        "loss of revenue",
        "actual or anticipated profits",
        "loss of, damage to, or corruption of data",
        "indirect, incidental, special or consequential",
        "$100",
        "Section 6.1",
        "merchantability",
        "fitness for any particular purpose",
        "non-infringement",
        "U.S. Government",
    ):
        assert snippet in intel_section, (
            f"THIRD_PARTY_NOTICES.md Intel OpenMP notice missing §7.3/end-user term: {snippet!r}"
        )

    manifest = json.loads(
        (ROOT / "packaging/third-party/binaries.json").read_text(encoding="utf-8")
    )
    intel_omp = next(e for e in manifest["entries"] if e["id"] == "intel-openmp-runtime")
    assert "7.3" in intel_omp["basis"]


def test_l2_worker_spec_keeps_torch_third_party_licences_and_source_bundle_collects_them(
    tmp_path: Path,
):
    import importlib.metadata  # noqa: PLC0415

    import dist_info_licenses  # noqa: PLC0415

    spec_text = (ROOT / "packaging/tauri_worker.spec").read_text(encoding="utf-8")
    assert 'if "/licenses/third_party" in normalized_dst' not in spec_text
    assert 'if "/licenses/third_party" in dest_name' not in spec_text
    assert "dist_info_licenses.flatten_dist_info_license_entries" in spec_text

    # Test against both the real installed torch wheel's license files (if present) and
    # synthetic deeply nested torch 2.15 third-party license paths.
    torch_dist = importlib.metadata.distribution("torch")
    torch_root = Path(torch_dist._path)
    real_entries = [
        (
            f"{torch_root.name}/{path.relative_to(torch_root).as_posix()}",
            str(path),
            "DATA",
        )
        for path in sorted(torch_root.rglob("*"))
        if path.is_file() and "licenses" in path.relative_to(torch_root).parts
    ]
    assert len(real_entries) >= 50, f"expected ~60 torch license files, got {len(real_entries)}"

    synthetic_deep = [
        (
            "torch-2.15.0.dist-info/licenses/third_party/kineto/libkineto/third_party/"
            "dynolog/third_party/civetweb/LICENSE.md",
            "/src/civetweb",
            "DATA",
        ),
        (
            "torch-2.15.0.dist-info/licenses/third_party/cudnn_frontend/python/cudnn/"
            "moe_ep/_megamoe_backend/cutedsl_src/LICENSE.Apache-2.0",
            "/src/cutedsl",
            "DATA",
        ),
    ]
    all_entries = real_entries + synthetic_deep
    remapped = dist_info_licenses.flatten_dist_info_license_entries(all_entries)
    assert len(remapped) == len(all_entries)
    dests = [dest for dest, _src, _kind in remapped]
    assert len({d.lower() for d in dests}) == len(all_entries), (
        "flattened license paths must be case-insensitively unique"
    )
    for dest in dests:
        assert len(dest) <= 105, f"path too long for Win32 MAX_PATH safety: {dest!r}"
        assert dest.startswith(f"{torch_root.name}/licenses/") or dest.startswith(
            "torch-2.15.0.dist-info/licenses/"
        )

    # Materialize into a synthetic frozen worker tree and confirm build_source_bundle collects all.
    inventory = tmp_path / "engine"
    for dest, src, _kind in remapped:
        _touch(inventory / "_internal" / dest, f"license text for {src}")
    output = tmp_path / "bundle"
    report = build_source_bundle.build(_bundle_arguments(inventory, output))
    assert report["components"]["python-distribution-licenses"] == len(all_entries)
    collected = sorted(
        p.relative_to(output / "licenses").as_posix()
        for p in (output / "licenses").rglob("*")
        if p.is_file()
    )
    assert len(collected) == len(all_entries)


def test_l3_appimage_runtime_pinned_with_libfuse_notice_and_sources(tmp_path: Path):
    pin_file = ROOT / "packaging/linux/appimage-runtime.json"
    assert pin_file.is_file(), "packaging/linux/appimage-runtime.json must pin the AppImage runtime"
    pin = json.loads(pin_file.read_text(encoding="utf-8"))
    assert pin["release_tag"] != "continuous"
    assert len(pin["commit"]) == 40
    x64 = pin["binaries"]["x86_64"]
    assert x64["url"].startswith("https://github.com/AppImage/type2-runtime/releases/download/")
    assert "/continuous/" not in x64["url"]
    assert len(x64["sha256"]) == 64

    registry = json.loads((ROOT / "packaging/extra-sources.json").read_text(encoding="utf-8"))
    linux_entries = dict(fetch_extra_sources.entries_for("linux-x86_64", registry))
    for key in ("appimage-runtime", "libfuse", "squashfuse"):
        assert key in linux_entries, f"linux-x86_64 missing {key} in packaging/extra-sources.json"
        assert len(linux_entries[key]["sha256"]) == 64

    # An AppImage AppDir (contains AppRun) must require appimage-runtime, libfuse and squashfuse.
    appdir = tmp_path / "LocalSR.AppDir"
    _touch(appdir / "AppRun", "#!/bin/sh\n")
    with pytest.raises(SystemExit, match="appimage-runtime"):
        build_source_bundle.build(_bundle_arguments(appdir, tmp_path / "out-missing"))

    rt_src = _touch(tmp_path / "20251108.tar.gz", "runtime src")
    fuse_src = _touch(tmp_path / "fuse-3.15.0.tar.xz", "libfuse src")
    sq_src = _touch(tmp_path / "0.5.2.tar.gz", "squashfuse src")
    output = tmp_path / "out-ok"
    report = build_source_bundle.build(
        _bundle_arguments(
            appdir,
            output,
            extra_source=[
                f"appimage-runtime={rt_src}",
                f"libfuse={fuse_src}",
                f"squashfuse={sq_src}",
            ],
        )
    )
    assert {"appimage-runtime", "libfuse", "squashfuse"} <= set(report["components"])
    assert (output / "extra-sources/libfuse/fuse-3.15.0.tar.xz").is_file()
    assert "extra-sources/libfuse/" in (output / "README.md").read_text(encoding="utf-8")

    # A non-AppImage Linux tree (such as a .deb extract without AppRun) must not require them.
    deb_tree = tmp_path / "deb-extract"
    _touch(deb_tree / "usr/bin/localsr-next", "elf")
    deb_out = tmp_path / "out-deb"
    deb_report = build_source_bundle.build(_bundle_arguments(deb_tree, deb_out))
    assert "libfuse" not in deb_report["components"]

    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for snippet in (
        "type2-runtime",
        pin["release_tag"],
        "libfuse",
        "LGPL-2.1",
        "squashfuse",
        "extra-sources/libfuse",
    ):
        assert snippet in notices, f"THIRD_PARTY_NOTICES.md missing L-3 snippet: {snippet!r}"


def test_l4_bundled_native_and_rust_crate_notices(tmp_path: Path):
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    collapsed = " ".join(notices.split())
    for snippet in (
        "CPython",
        "PSF-2.0",
        "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2",
        "OpenSSL",
        "libcrypto-3",
        "libffi",
        "libffi-8",
        "WebView2Loader",
        "1.0.3800.47",
        "libwebp",
        "libwebm",
        "RUST_CRATES_NOTICES.md",
    ):
        assert snippet in collapsed, f"THIRD_PARTY_NOTICES.md missing L-4 snippet: {snippet!r}"

    crates_doc = ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md"
    assert crates_doc.is_file(), "Generated Rust crates licence appendix is missing"
    crates_text = crates_doc.read_text(encoding="utf-8")
    lock = tomllib.loads((ROOT / "desktop/src-tauri/Cargo.lock").read_text(encoding="utf-8"))
    external_crates = [
        (pkg["name"], pkg["version"]) for pkg in lock["package"] if pkg.get("source") is not None
    ]
    assert len(external_crates) >= 500
    for name, version in external_crates:
        assert f"| `{name}` | `{version}` |" in crates_text, (
            f"RUST_CRATES_NOTICES.md missing crate {name} {version}"
        )
    # Every MPL-2.0 crate in Cargo.lock must be named in both the appendix and THIRD_PARTY_NOTICES.md
    # with an upstream source pointer.
    for mpl_crate in ("cssparser", "cssparser-macros", "dtoa-short", "option-ext", "selectors"):
        assert mpl_crate in crates_text
        assert f"https://crates.io/crates/{mpl_crate}" in crates_text
        assert mpl_crate in notices
        assert f"https://crates.io/crates/{mpl_crate}" in notices

    # Source bundle includes RUST_CRATES_NOTICES.md alongside THIRD_PARTY_NOTICES.md,
    # and fails closed if packaging/third-party/RUST_CRATES_NOTICES.md is absent.
    inventory = tmp_path / "engine"
    _touch(inventory / "localsr-worker")
    output = tmp_path / "bundle"
    build_source_bundle.build(_bundle_arguments(inventory, output))
    assert (output / "RUST_CRATES_NOTICES.md").read_bytes() == crates_doc.read_bytes()

    no_rust_root = tmp_path / "no-rust-root"
    for rel in (
        "LICENSE",
        "LICENSE-EXCEPTIONS",
        "THIRD_PARTY_NOTICES.md",
        "packaging/ffmpeg/codec-policy.json",
        "packaging/extra-sources.json",
    ):
        dst = no_rust_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((ROOT / rel).read_bytes())
    orig_root = build_source_bundle.ROOT
    try:
        build_source_bundle.ROOT = no_rust_root
        with pytest.raises(SystemExit, match="RUST_CRATES_NOTICES.md"):
            build_source_bundle.build(_bundle_arguments(inventory, tmp_path / "bundle-no-rust"))
    finally:
        build_source_bundle.ROOT = orig_root


def test_small_licence_report_fixes():
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    collapsed = " ".join(notices.split())

    # Stale Linux CPU ONNX / ONNX Runtime versions corrected to match locks.
    linux_cpu_lock = (ROOT / "requirements/locks/linux-x86_64-cpu.txt").read_text(encoding="utf-8")
    assert "onnx==1.23.2" in linux_cpu_lock
    assert "onnxruntime==1.31.1" in linux_cpu_lock
    assert "Linux CPU edition also ships ONNX 1.22.0" not in collapsed
    assert "ONNX 1.23.2 (Apache-2.0) and ONNX Runtime 1.31.1 (MIT)" in collapsed

    # ROCm torch/torchvision versions noted.
    rocm_lock = (ROOT / "requirements/locks/linux-x86_64-rocm.txt").read_text(encoding="utf-8")
    assert "torch==2.13.0+rocm7.2" in rocm_lock
    assert "torchvision==0.28.0+rocm7.2" in rocm_lock
    assert "2.13.0+rocm7.2" in collapsed and "0.28.0" in collapsed

    # LibRaw licence is "LGPL-2.1 or CDDL-1.0", never "LGPL-2.1-or-later".
    raw_section = collapsed.split("**RAW images**", 1)[1].split("**DNG output**", 1)[0]
    assert "LGPL-2.1-or-later" not in raw_section
    assert "LGPL-2.1 or CDDL-1.0" in raw_section

    # Docs must not overclaim that the current NVIDIA gate fails closed for every NVIDIA file.
    policy = json.loads(
        (ROOT / "packaging/nvidia/redistributables.json").read_text(encoding="utf-8")
    )
    assert "Anything NVIDIA-named that is not matched here fails the build" not in policy["summary"]
    assert "nvidia_name_pattern" in policy["summary"]

    licensing_doc = (ROOT / "docs/licensing-media.md").read_text(encoding="utf-8")
    nvidia_gate_section = licensing_doc.split("## Release gates", 1)[1].split(
        "## Withheld packages", 1
    )[0]
    assert "nvidia_name_pattern" in nvidia_gate_section
    assert "Release builds fail closed when:" not in licensing_doc


def test_nvidia_optional_tensorrt_pack_cannot_be_bundled():
    policy = json.loads((ROOT / "packaging/nvidia/redistributables.json").read_text())
    names = [
        "_internal/libnvinfer.so.10",
        "_internal/nvinfer_10.dll",
        "_internal/libnvonnxparser.so.10",
        "_internal/nvonnxparser_10.dll",
        "_internal/tensorrt_bindings/tensorrt.so",
        "_internal/tensorrt_libs/libnvinfer_builder_resource.so.10",
        "_internal/tensorrt_cu13_libs-10.16.1.11-py3-none-win_amd64.whl",
    ]
    report = nvidia.classify(names, policy)
    assert not report["ok"]
    assert {item["file"] for item in report["forbidden"]} == set(names)


def test_l7_intel_mac_notices_and_owner_acceptance_in_docs():
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    collapsed = " ".join(notices.split())

    # PyTorch 2.2.2 / TorchVision 0.17.2 noted for Intel Mac Labs.
    torch_section = collapsed.split("**PyTorch / TorchVision**", 1)[1].split(
        "- **Core ML conversion", 1
    )[0]
    assert "PyTorch 2.2.2" in torch_section and "TorchVision 0.17.2" in torch_section

    # Intel OpenMP libiomp5.dylib 2022 build and statically linked MKL in libtorch_cpu.dylib.
    intel_omp = collapsed.split("**Intel OpenMP and oneMKL (PyTorch x86-64 builds)**", 1)[1].split(
        "- **Intel XPU oneAPI runtime", 1
    )[0]
    for snippet in (
        "torch/lib/libiomp5.dylib",
        "functorch/.dylibs/libiomp5.dylib",
        "5.0.20220623",
        "1997-2022",
        "intel-openmp",
        "2022.1.0",
        "libtorch_cpu.dylib",
        "Intel Simplified Software License",
        "7.3",
        "$100",
        "reverse engineered, decompiled or disassembled",
    ):
        assert snippet in intel_omp, f"Intel OpenMP/MKL section missing {snippet!r}"

    # ONNX Runtime 1.23.2 for Intel Mac Labs.
    assert "ONNX Runtime 1.23.2" in collapsed
    assert "v1.23.2/LICENSE" in collapsed or "1.23.2" in collapsed

    # rawpy 0.25.1 / LibRaw 0.21.4 for Intel Mac Labs.
    raw_section = collapsed.split("**RAW images**", 1)[1].split("**DNG output**", 1)[0]
    assert "rawpy 0.25.1" in raw_section
    assert "0.21.4" in raw_section
    assert "LibRaw-0.21.4.tar.gz" in raw_section

    # Owner's 21 Dec 2026 acceptance recorded in docs/licensing-media.md.
    licensing_doc = (ROOT / "docs/licensing-media.md").read_text(encoding="utf-8")
    assessment = " ".join(licensing_doc.split("## Legal assessment", 1)[1].split())
    for snippet in (
        "21 December 2026",
        "Hermes Reisner",
        "macos-x86_64-cpu",
        "libiomp5.dylib",
        "1997-2022",
        "libtorch_cpu.dylib",
        "Intel Simplified Software License",
    ):
        assert snippet in assessment, f"docs/licensing-media.md missing Intel Mac term {snippet!r}"


def test_l7_build_source_bundle_enforces_intel_mac_notices_and_ort_notices(
    tmp_path: Path, monkeypatch
):
    inventory = tmp_path / "engine"
    _touch(inventory / "_internal/torch/lib/libiomp5.dylib", "macho")
    _touch(inventory / "_internal/onnxruntime/capi/libonnxruntime.1.23.2.dylib", "macho")
    _touch(inventory / "_internal/rawpy/.dylibs/libraw_r.23.0.0.dylib", "macho")
    _touch(
        inventory / "_internal/rawpy-0.25.1.dist-info/METADATA",
        "Name: rawpy\nVersion: 0.25.1\n",
    )
    libraw_tar = _touch(tmp_path / "LibRaw-0.21.4.tar.gz", "libraw 0.21.4")

    # Missing onnxruntime/ThirdPartyNotices.txt must fail closed.
    with pytest.raises(SystemExit, match="ThirdPartyNotices.txt"):
        build_source_bundle.build(
            _bundle_arguments(
                inventory, tmp_path / "out-no-ort-notice", extra_source=[f"libraw={libraw_tar}"]
            )
        )

    _touch(inventory / "_internal/onnxruntime/ThirdPartyNotices.txt", "ONNX Runtime notices")

    # Missing Intel Mac entries in THIRD_PARTY_NOTICES.md must fail closed.
    fake_root = tmp_path / "fake-root"
    for rel in (
        "LICENSE",
        "LICENSE-EXCEPTIONS",
        "packaging/third-party/RUST_CRATES_NOTICES.md",
        "packaging/ffmpeg/codec-policy.json",
        "packaging/extra-sources.json",
    ):
        dst = fake_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((ROOT / rel).read_bytes())
    (fake_root / "THIRD_PARTY_NOTICES.md").write_text("# Incomplete notices\n", encoding="utf-8")
    monkeypatch.setattr(build_source_bundle, "ROOT", fake_root)
    with pytest.raises(SystemExit, match="libiomp5.dylib"):
        build_source_bundle.build(
            _bundle_arguments(
                inventory, tmp_path / "out-bad-notices", extra_source=[f"libraw={libraw_tar}"]
            )
        )

    # Real THIRD_PARTY_NOTICES.md passes and copies onnxruntime/ThirdPartyNotices.txt.
    monkeypatch.setattr(build_source_bundle, "ROOT", ROOT)
    out_ok = tmp_path / "out-ok"
    report = build_source_bundle.build(
        _bundle_arguments(inventory, out_ok, extra_source=[f"libraw={libraw_tar}"])
    )
    assert (out_ok / "licenses/onnxruntime/ThirdPartyNotices.txt").is_file()
    assert (
        report["components"]["onnxruntime-notices"] == "licenses/onnxruntime/ThirdPartyNotices.txt"
    )


def test_nvidia_tensorrt_docs_naming_and_terms_wording():
    accel_doc = (ROOT / "docs/nvidia-acceleration.md").read_text(encoding="utf-8")
    accel_collapsed = " ".join(accel_doc.split())
    assert accel_doc.startswith("# TensorRT acceleration (NVIDIA GPUs)\n")
    assert "NVIDIA acceleration pack" not in accel_doc
    assert (
        "NVIDIA and TensorRT are trademarks of NVIDIA Corporation. "
        "LocalSR is not affiliated with or endorsed by NVIDIA."
    ) in accel_collapsed
    assert "personal and non-transferable" in accel_collapsed
    assert "LocalSR-Data/next/nvidia-pack" in accel_doc
    assert "Remove" in accel_doc
    assert "never be offered from a server" in accel_collapsed

    licensing_doc = (ROOT / "docs/licensing-nvidia.md").read_text(encoding="utf-8")
    licensing_collapsed = " ".join(licensing_doc.split())
    assert "TensorRT libraries built for CUDA 13" in licensing_collapsed
    assert "unmodified CUDA 13 runtime and bindings wheels" not in licensing_collapsed
    assert "[TensorRT acceleration (NVIDIA GPUs)](nvidia-acceleration.md)" in licensing_doc


def _fake_elf_tree(root: Path, needs: dict[str, set[str]]) -> dict[str, Path]:
    """Write ELF stubs; ``needs`` maps a path under the root to its NEEDED entries."""
    paths = {}
    for relative in needs:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x7fELF" + bytes(12))
        paths[relative] = path
    return paths


@pytest.mark.parametrize("layout", ["usr/lib", "usr/lib/LocalSR"])
def test_prune_removes_libraries_only_pruned_plugins_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    lib = layout
    needs = {
        f"{lib}/gstreamer-1.0/libgstaasink.so": {"libaa.so.1", "libshared.so.1"},
        f"{lib}/gstreamer-1.0/libgstvpx.so": {"libshared.so.1"},
        f"{lib}/libaa.so.1": {"libgpm.so.2", "libc.so.6"},
        f"{lib}/libgpm.so.2": {"libc.so.6"},
        f"{lib}/libshared.so.1": {"libc.so.6"},
        "usr/bin/localsr": {"libgstreamer-1.0.so.0"},
        f"{lib}/libgstreamer-1.0.so.0": {"libc.so.6"},
    }
    paths = _fake_elf_tree(tmp_path, needs)
    by_name = {path.name: needs[key] for key, path in paths.items()}
    monkeypatch.setattr(
        build_tauri_preview, "_elf_dynamic", lambda path: (None, by_name.get(path.name, set()))
    )

    removed = build_tauri_preview.prune_patent_encumbered_media(tmp_path)

    assert {path.name for path in removed} == {"libgstaasink.so", "libaa.so.1", "libgpm.so.2"}
    assert not paths[f"{lib}/libaa.so.1"].exists()
    assert not paths[f"{lib}/libgpm.so.2"].exists()
    assert paths[f"{lib}/libshared.so.1"].exists()
    assert paths[f"{lib}/gstreamer-1.0/libgstvpx.so"].exists()
    assert paths[f"{lib}/libgstreamer-1.0.so.0"].exists()


def test_prune_keeps_library_needed_by_pruned_and_kept_through_another_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs = {
        "usr/lib/gstreamer-1.0/libgstcacasink.so": {"libcaca.so.0"},
        "usr/lib/gstreamer-1.0/libgstvpx.so": {"libvpxhelper.so.1"},
        "usr/lib/libcaca.so.0": {"libncurses.so.6", "libz.so.1"},
        "usr/lib/libvpxhelper.so.1": {"libz.so.1"},
        "usr/lib/libncurses.so.6": set(),
        "usr/lib/libz.so.1": set(),
    }
    paths = _fake_elf_tree(tmp_path, needs)
    by_name = {path.name: needs[key] for key, path in paths.items()}
    monkeypatch.setattr(
        build_tauri_preview, "_elf_dynamic", lambda path: (None, by_name.get(path.name, set()))
    )

    build_tauri_preview.prune_patent_encumbered_media(tmp_path)

    assert not paths["usr/lib/libcaca.so.0"].exists()
    assert not paths["usr/lib/libncurses.so.6"].exists()
    assert paths["usr/lib/libz.so.1"].exists()
    assert paths["usr/lib/libvpxhelper.so.1"].exists()


def test_fetch_extra_sources_retries_a_dropped_connection(tmp_path, monkeypatch):
    import urllib.error

    calls = {"n": 0}

    class Body(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def flaky_urlopen(request, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise urllib.error.URLError(ConnectionResetError(10054, "reset by peer"))
        return Body(b"payload")

    monkeypatch.setattr(fetch_extra_sources.urllib.request, "urlopen", flaky_urlopen)
    partial = tmp_path / "x.tar.partial"
    request = fetch_extra_sources.urllib.request.Request("https://example.invalid/x.tar")
    fetch_extra_sources._download(request, partial, sleep=lambda _s: None)
    assert partial.read_bytes() == b"payload"
    assert calls["n"] == 3


def test_fetch_extra_sources_gives_up_after_the_last_attempt(tmp_path, monkeypatch):
    import urllib.error

    def always_reset(request, timeout):
        raise urllib.error.URLError(ConnectionResetError(10054, "reset by peer"))

    monkeypatch.setattr(fetch_extra_sources.urllib.request, "urlopen", always_reset)
    partial = tmp_path / "x.tar.partial"
    request = fetch_extra_sources.urllib.request.Request("https://example.invalid/x.tar")
    with pytest.raises(urllib.error.URLError):
        fetch_extra_sources._download(request, partial, attempts=2, sleep=lambda _s: None)
    assert not partial.exists()


def test_build_source_bundle_main_stdout_is_valid_json_when_apt_get_prints_to_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """CI run 51668413575: linux-appimages.yml redirects build_source_bundle.py stdout to
    *-source-and-notices.tar.gz.json. When apt-get source misses the cache and prints
    progress/NOTICE lines to its stdout, stdout of build_source_bundle.py must still be
    strictly valid JSON (with apt-get's progress redirected to stderr)."""
    appdir = tmp_path / "squashfs-root"
    (appdir / "usr/lib").mkdir(parents=True)
    (appdir / "usr/lib/librdmacm.so.1").write_bytes(b"\x7fELF" + bytes(60))

    archive_bytes = b"rdma-core upstream source archive bytes\n"
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()
    dsc_text = (
        "Source: rdma-core\n"
        "Version: 39.0-1\n"
        "Checksums-Sha256:\n"
        f" {archive_sha} {len(archive_bytes)} rdma-core_39.0.orig.tar.gz\n"
    )

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    dpkg_py = (
        "import sys\n"
        "if sys.argv[1] == '-S':\n"
        "    print('librdmacm1:amd64: /usr/lib/x86_64-linux-gnu/librdmacm.so.1')\n"
        "    raise SystemExit(0)\n"
        "if sys.argv[1] == '-s':\n"
        "    print('Package: librdmacm1\\nSource: rdma-core\\nVersion: 39.0-1\\n')\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(2)\n"
    )
    apt_py = (
        "from pathlib import Path\n"
        "import sys\n"
        "sys.stdout.write(\n"
        "    'Reading package lists...\\n'\n"
        "    \"NOTICE: 'rdma-core' packaging is maintained in the 'Git' version control system\\n\"\n"
        "    'Need to get 1881 kB of source archives.\\n'\n"
        ")\n"
        "sys.stdout.flush()\n"
        f"Path('rdma-core_39.0.orig.tar.gz').write_bytes({archive_bytes!r})\n"
        f"Path('rdma-core_39.0-1.dsc').write_text({dsc_text!r}, encoding='utf-8')\n"
        "raise SystemExit(0)\n"
    )
    for tool_name, body in (("dpkg", dpkg_py), ("apt-get", apt_py)):
        if sys.platform == "win32":
            py_file = fake_bin / f"{tool_name}.py"
            py_file.write_text(body, encoding="utf-8")
        else:
            script = fake_bin / tool_name
            script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            script.chmod(0o755)

    if sys.platform == "win32":
        real_popen = build_source_bundle.subprocess.Popen

        def rewrite_popen(args, *pargs, **kwargs):
            if isinstance(args, (list, tuple)) and args and args[0] in ("dpkg", "apt-get"):
                args = [sys.executable, str(fake_bin / f"{args[0]}.py"), *args[1:]]
            return real_popen(args, *pargs, **kwargs)

        monkeypatch.setattr(build_source_bundle.subprocess, "Popen", rewrite_popen)
    else:
        monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(
        build_source_bundle,
        "git_archive",
        lambda _commit, destination: destination.write_bytes(b"git-archive-stub"),
    )
    # Flush any prior fd output before invoking main().
    capfd.readouterr()

    out_dir = tmp_path / "source-out"
    cache_dir = tmp_path / "apt-cache"
    rc = build_source_bundle.main(
        [
            "--inventory",
            str(appdir),
            "--output",
            str(out_dir),
            "--commit",
            "HEAD",
            "--apt-sources",
            "--apt-source-cache",
            str(cache_dir),
        ]
    )
    captured = capfd.readouterr()
    assert rc == 0
    parsed = json.loads(captured.out)
    assert parsed["components"]["ubuntu-source-packages"] == ["rdma-core=39.0-1"]
    assert "Reading package lists..." not in captured.out
    assert "Reading package lists..." in captured.err
