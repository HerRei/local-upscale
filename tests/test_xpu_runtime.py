from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
from importlib.metadata import PathDistribution
from pathlib import Path
from types import SimpleNamespace

import pytest

from localsr.core.xpu_runtime import MANIFEST_NAME, verify_bundled_runtime

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_tauri_preview
from collect_xpu_runtime import collect_runtime

TORCH_VERSION = "2.15.0+xpu"
LIBRARIES = [
    "libsycl.so.9",
    "libur_loader.so.0",
    "libur_adapter_level_zero.so.0",
    "libur_adapter_level_zero_v2.so.0",
    "libur_adapter_opencl.so.0",
]


def elf(machine: int = 62, payload: bytes = b"") -> bytes:
    header = bytearray(20)
    header[:6] = b"\x7fELF\x02\x01"
    header[18:20] = machine.to_bytes(2, "little")
    return bytes(header) + payload


def _record_digest(content: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode("ascii")
    return f"sha256={digest}"


def distribution(
    prefix: Path,
    name: str,
    files: dict[str, bytes],
    *,
    include_hash: bool = True,
) -> PathDistribution:
    site = prefix / "lib/python3.11/site-packages"
    info = site / f"{name.replace('-', '_')}-2026.0.0.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 2026.0.0\n")
    records = []
    for rel_name, content in files.items():
        path = prefix / "lib" / rel_name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        hash_field = _record_digest(content) if include_hash else ""
        records.append(
            f"{os.path.relpath(path, site).replace(os.sep, '/')},{hash_field},{len(content)}\n"
        )
    (info / "RECORD").write_text("".join(records))
    return PathDistribution(info)


@pytest.fixture
def intel_runtime(tmp_path: Path):
    prefix = tmp_path / "venv"
    distributions = [
        distribution(
            prefix,
            "intel-cmplr-lib-ur",
            {
                **{name: elf(payload=name.encode()) for name in LIBRARIES[1:]},
                # Unversioned/patch duplicates must be dropped by the allowlist.
                "libur_loader.so": elf(payload=b"libur_loader.so.0"),
                "libur_loader.so.0.12.0": elf(payload=b"libur_loader.so.0"),
            },
        ),
        distribution(
            prefix,
            "intel-sycl-rt",
            {
                LIBRARIES[0]: elf(payload=b"libsycl"),
                "libsycl.so": elf(payload=b"libsycl"),
                "libsycl.so.9.0.0": elf(payload=b"libsycl"),
                "libsycl-jit.so.22.1": elf(payload=b"jit"),
                "libsycl-preview.so.9": elf(payload=b"preview"),
                "libpstloffload.so.1": elf(payload=b"pstl"),
                "libsycl_ur_trace_collector.so": elf(payload=b"trace"),
                "libsycl-asan.bc": b"sanitizer bitcode",
                "libsycl-asan.o": b"sanitizer object",
                "sycl.hpp": b"header",
                "libsycl.so.9.0.0-gdb.py": b"debugger helper",
            },
        ),
        distribution(
            prefix,
            "intel-cmplr-lib-rt",
            {
                "libimf.so": elf(payload=b"imf"),
                "libintlc.so.5": elf(payload=b"intlc5"),
                "libintlc.so": b"INPUT (libintlc.so.5)\n",
                "libirng.so": elf(payload=b"irng"),
                "libsvml.so": elf(payload=b"svml"),
                "icx-lto.so": elf(payload=b"compiler-lto-plugin"),
                "libirc.so": elf(payload=b"irc"),
                "libqkmalloc.so": elf(payload=b"qk"),
                "libxptifw.so": elf(payload=b"xpti"),
                "libze_trace_collector.so": elf(payload=b"ze-trace"),
            },
        ),
        distribution(
            prefix,
            "intel-opencl-rt",
            {
                "libintelocl.so.2026.21.7.0": elf(payload=b"cpu-opencl"),
                "libcommon_clang.so.2026.21.7.0": elf(payload=b"clang"),
                "libOpenCL.so.1": elf(payload=b"intel-opencl-icd"),
                "cllibrarye9.o": b"opencl-obj",
            },
        ),
        distribution(
            prefix,
            "intel-openmp",
            {
                "libiomp5.so": elf(payload=b"iomp"),
                "libiomp5_db.so": elf(payload=b"iomp-db"),
                "libarcher.so": elf(payload=b"archer"),
                "libomptarget.so": elf(payload=b"omptarget"),
                "libomp-asan.o": b"omp-asan",
            },
        ),
        distribution(
            prefix,
            "impi-rt",
            {
                "libmpi.so.12": elf(payload=b"mpi"),
                "libfabric.so.1": elf(payload=b"fabric"),
                "mpi.spv": b"mpi-spv",
            },
        ),
        distribution(
            prefix,
            "mkl",
            {
                "libmkl_core.so.3": elf(payload=b"mkl-core"),
                "libmkl_intel_lp64.so.3": elf(payload=b"mkl-lp64"),
                "libmkl_gnu_thread.so.3": elf(payload=b"mkl-gnu"),
                "libmkl_avx2.so.3": elf(payload=b"mkl-avx2"),
                "libmkl_vml_avx2.so.3": elf(payload=b"mkl-vml-avx2"),
                "libmkl_scalapack_lp64.so.2": elf(payload=b"scalapack"),
                "libmkl_intel_thread.so.3": elf(payload=b"intel-thread"),
                "libmkl_rt.so.3": elf(payload=b"mkl-rt"),
            },
        ),
        distribution(prefix, "onemkl-sycl-blas", {"libmkl_sycl_blas.so.6": elf(payload=b"blas")}),
        distribution(prefix, "onemkl-sycl-dft", {"libmkl_sycl_dft.so.6": elf(payload=b"dft")}),
        distribution(
            prefix, "onemkl-sycl-lapack", {"libmkl_sycl_lapack.so.6": elf(payload=b"lapack")}
        ),
        distribution(prefix, "onemkl-sycl-rng", {"libmkl_sycl_rng.so.6": elf(payload=b"rng")}),
        distribution(
            prefix, "onemkl-sycl-sparse", {"libmkl_sycl_sparse.so.6": elf(payload=b"sparse")}
        ),
        distribution(
            prefix,
            "oneccl",
            {
                "libccl.so.2": elf(payload=b"ccl2"),
                "libccl.so.2.0": elf(payload=b"ccl2"),
                "libccl.so.1": elf(payload=b"ccl1-big"),
                "libccl_legacy.so": elf(payload=b"ccl-legacy"),
                "kernels.spv": b"ccl-kernels",
            },
        ),
        distribution(
            prefix,
            "intel-pti",
            {
                "libpti_view.so.1": elf(payload=b"pti-view"),
                "libpti_view.so": elf(payload=b"pti-view"),
                "pti/libpti.so": elf(payload=b"pti-tool"),
            },
        ),
        distribution(
            prefix,
            "umf",
            {
                "libumf.so.1": elf(payload=b"umf"),
                "libumf.so": elf(payload=b"umf"),
            },
        ),
        distribution(
            prefix,
            "tcmlib",
            {
                "libhwloc.so.15": elf(payload=b"hwloc"),
                "libhwloc.so": elf(payload=b"hwloc"),
                "libtcm.so.1": elf(payload=b"tcm"),
                "libtcm_debug.so.1": elf(payload=b"tcm-debug"),
            },
        ),
        distribution(prefix, "tbb", {"libtbb.so.12": elf(payload=b"tbb")}),
        distribution(prefix, "unrelated-package", {"unrelated.so": elf(payload=b"other")}),
    ]
    return prefix, distributions


EXPECTED_ALLOWED_LIBRARIES = {
    *LIBRARIES,
    "libimf.so",
    "libintlc.so.5",
    "libirng.so",
    "libsvml.so",
    "libmkl_core.so.3",
    "libmkl_intel_lp64.so.3",
    "libmkl_gnu_thread.so.3",
    "libmkl_avx2.so.3",
    "libmkl_vml_avx2.so.3",
    "libmkl_sycl_blas.so.6",
    "libmkl_sycl_dft.so.6",
    "libmkl_sycl_lapack.so.6",
    "libccl.so.2",
    "libpti_view.so.1",
    "libumf.so.1",
    "libhwloc.so.15",
}


def assemble(tmp_path: Path, intel_runtime) -> Path:
    prefix, distributions = intel_runtime
    files = collect_runtime(
        tmp_path / "staging",
        torch_version=TORCH_VERSION,
        prefix=prefix,
        distributions=distributions,
    )
    root = tmp_path / "engine/_internal"
    for source, directory in files.binaries + files.datas:
        destination = root / directory / Path(source).name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    return root


def test_collects_only_explicit_runtime_allowlist_and_records_wheel_sha256_hashes(
    tmp_path: Path, intel_runtime
) -> None:
    prefix, distributions = intel_runtime
    files = collect_runtime(
        tmp_path / "staging",
        torch_version=TORCH_VERSION,
        prefix=prefix,
        distributions=distributions,
    )
    collected_names = {Path(path).name for path, _ in files.binaries}
    assert collected_names == EXPECTED_ALLOWED_LIBRARIES
    # Forbidden/unneeded compiler, sanitizer, CPU OpenCL, OpenMP, MPI, TBB, and duplicate files stay out.
    for excluded in (
        "icx-lto.so",
        "libarcher.so",
        "libiomp5.so",
        "libiomp5_db.so",
        "libomptarget.so",
        "libintelocl.so.2026.21.7.0",
        "libcommon_clang.so.2026.21.7.0",
        "libOpenCL.so.1",
        "libsycl-jit.so.22.1",
        "libsycl-preview.so.9",
        "libpstloffload.so.1",
        "libsycl_ur_trace_collector.so",
        "libsycl.so",
        "libur_loader.so",
        "libmpi.so.12",
        "libfabric.so.1",
        "libccl.so.1",
        "libmkl_sycl_rng.so.6",
        "libmkl_sycl_sparse.so.6",
        "libmkl_scalapack_lp64.so.2",
        "libmkl_intel_thread.so.3",
        "libtbb.so.12",
        "libtcm.so.1",
        "libpti.so",
    ):
        assert excluded not in collected_names
    assert {Path(path).name for path, _ in files.datas} == {MANIFEST_NAME}
    assert all(directory == "." for _, directory in files.binaries)
    assert "intel-opencl-rt" not in files.metadata_names
    assert "intel-openmp" not in files.metadata_names
    assert "impi-rt" not in files.metadata_names
    assert "tbb" not in files.metadata_names

    manifest = json.loads((tmp_path / "staging" / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert set(manifest["file_hashes"]) == EXPECTED_ALLOWED_LIBRARIES
    for lib_name, entry in manifest["file_hashes"].items():
        actual = hashlib.sha256((prefix / "lib" / lib_name).read_bytes()).hexdigest()
        assert entry["sha256"] == actual
        assert entry["distribution"] in manifest["distributions"]


def test_collection_rejects_modified_file_or_missing_record_hash(
    tmp_path: Path, intel_runtime
) -> None:
    prefix, distributions = intel_runtime
    # Tamper with libsycl.so.9 after RECORD was written.
    (prefix / "lib" / "libsycl.so.9").write_bytes(elf(payload=b"patched-by-someone"))
    with pytest.raises(RuntimeError, match="SHA-256.*RECORD|modified"):
        collect_runtime(
            tmp_path / "staging",
            torch_version=TORCH_VERSION,
            prefix=prefix,
            distributions=distributions,
        )

    # Missing sha256 in RECORD must also fail.
    prefix2 = tmp_path / "venv-no-hash"
    no_hash_dists = [
        distribution(
            prefix2,
            "intel-cmplr-lib-ur",
            {name: elf() for name in LIBRARIES[1:]},
            include_hash=False,
        ),
        distribution(prefix2, "intel-sycl-rt", {LIBRARIES[0]: elf()}, include_hash=False),
    ]
    with pytest.raises(RuntimeError, match="RECORD.*sha256|missing.*hash"):
        collect_runtime(
            tmp_path / "staging2",
            torch_version=TORCH_VERSION,
            prefix=prefix2,
            distributions=no_hash_dists,
        )


def test_collection_rejects_an_installed_record_that_points_outside_the_environment(
    tmp_path: Path, intel_runtime
) -> None:
    prefix, distributions = intel_runtime
    info = prefix / "lib/python3.11/site-packages/intel_sycl_rt-2026.0.0.dist-info"
    outside = tmp_path / "libsycl.so.99"
    outside_bytes = elf(payload=b"outside")
    outside.write_bytes(outside_bytes)
    with (info / "RECORD").open("a") as stream:
        stream.write(
            f"{os.path.relpath(outside, info.parent).replace(os.sep, '/')},"
            f"{_record_digest(outside_bytes)},{len(outside_bytes)}\n"
        )
    with pytest.raises(RuntimeError, match="outside the build environment"):
        collect_runtime(
            tmp_path / "staging",
            torch_version=TORCH_VERSION,
            prefix=prefix,
            distributions=distributions,
        )


def test_collection_preserves_notices_outside_distribution_metadata(
    tmp_path: Path, intel_runtime
) -> None:
    prefix, distributions = intel_runtime
    distributions.append(
        distribution(
            prefix,
            "onemkl-license",
            {"../share/doc/mkl/licensing/third-party-programs.txt": b"Upstream notices"},
        )
    )
    files = collect_runtime(
        tmp_path / "staging",
        torch_version=TORCH_VERSION,
        prefix=prefix,
        distributions=distributions,
    )
    assert (
        str(prefix / "share/doc/mkl/licensing/third-party-programs.txt"),
        "licenses/intel/onemkl-license/share/doc/mkl/licensing",
    ) in files.datas


def test_collection_refuses_an_incomplete_adapter_inventory(tmp_path: Path, intel_runtime) -> None:
    prefix, distributions = intel_runtime
    info = prefix / "lib/python3.11/site-packages/intel_cmplr_lib_ur-2026.0.0.dist-info/RECORD"
    info.write_text(
        "".join(line for line in info.read_text().splitlines(True) if "level_zero_v2" not in line)
    )
    with pytest.raises(RuntimeError, match="missing native libraries.*level_zero_v2"):
        collect_runtime(
            tmp_path / "staging",
            torch_version=TORCH_VERSION,
            prefix=prefix,
            distributions=distributions,
        )


def test_validates_bundled_runtime_without_a_gpu(tmp_path: Path, intel_runtime) -> None:
    result = verify_bundled_runtime(assemble(tmp_path, intel_runtime), TORCH_VERSION)
    assert result["xpu_runtime_files_verified"] is True
    assert result["xpu_runtime_library_count"] == len(EXPECTED_ALLOWED_LIBRARIES)
    assert result["xpu_runtime_data_file_count"] == 0


def test_rejects_post_collection_modification_of_bundled_intel_library(
    tmp_path: Path, intel_runtime
) -> None:
    root = assemble(tmp_path, intel_runtime)
    # Simulate patchelf/strip altering a bundled Intel library after collection.
    (root / "libsycl.so.9").write_bytes(elf(payload=b"patchelf-rewrote-rpath"))
    with pytest.raises(RuntimeError, match="SHA-256|modified"):
        verify_bundled_runtime(root, TORCH_VERSION)


def test_accepts_intel_linker_script_libraries_beside_real_elfs(
    tmp_path: Path, intel_runtime
) -> None:
    root = assemble(tmp_path, intel_runtime)
    script = b"GROUP ( libintlc.so.5 )\n"
    (root / "libintlc.so").write_bytes(script)
    manifest_path = root / "localsr" / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text())
    manifest["libraries"] = sorted(manifest["libraries"] + ["libintlc.so"])
    manifest["file_hashes"]["libintlc.so"] = {
        "sha256": hashlib.sha256(script).hexdigest(),
        "distribution": "intel-cmplr-lib-rt",
        "record_path": "../../lib/libintlc.so",
    }
    manifest_path.write_text(json.dumps(manifest))
    result = verify_bundled_runtime(root, TORCH_VERSION)
    assert result["xpu_runtime_library_count"] == len(EXPECTED_ALLOWED_LIBRARIES) + 1


@pytest.mark.parametrize("content", [b"MZ not an elf at all", elf(machine=183)])
def test_rejects_non_elf_libraries_that_are_not_linker_scripts(
    tmp_path: Path, intel_runtime, content: bytes
) -> None:
    root = assemble(tmp_path, intel_runtime)
    (root / "libintlc.so").write_bytes(content)
    manifest_path = root / "localsr" / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text())
    manifest["libraries"] = sorted(manifest["libraries"] + ["libintlc.so"])
    manifest["file_hashes"]["libintlc.so"] = {
        "sha256": hashlib.sha256(content).hexdigest(),
        "distribution": "intel-cmplr-lib-rt",
        "record_path": "../../lib/libintlc.so",
    }
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match="not x86-64 ELF: libintlc.so"):
        verify_bundled_runtime(root, TORCH_VERSION)


@pytest.mark.parametrize(
    "failure", ["missing-adapter", "wrong-architecture", "unsafe-path", "wrong-version"]
)
def test_rejects_incomplete_or_mismatched_installed_runtime(
    tmp_path: Path, intel_runtime, failure: str
) -> None:
    root = assemble(tmp_path, intel_runtime)
    manifest_path = root / "localsr" / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text())
    if failure == "missing-adapter":
        (root / LIBRARIES[3]).unlink()
    elif failure == "wrong-architecture":
        (root / LIBRARIES[3]).write_bytes(elf(machine=183))
    elif failure == "unsafe-path":
        manifest["data_files"].append("../outside.spv")
    else:
        manifest["torch_version"] = "2.14.0+xpu"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError):
        verify_bundled_runtime(root, TORCH_VERSION)


def test_frozen_xpu_probe_requires_the_real_bundled_adapters(
    tmp_path: Path, intel_runtime, monkeypatch
) -> None:
    import torch

    from localsr.core import backend_validation

    root = assemble(tmp_path, intel_runtime)
    monkeypatch.setattr(backend_validation, "sys", SimpleNamespace(frozen=True, _MEIPASS=str(root)))
    monkeypatch.setattr(torch, "__version__", TORCH_VERSION)
    result = backend_validation.probe("Intel-XPU")
    assert result["xpu_runtime_files_verified"] is True
    assert result["cpu_inference_verified"] is True
    assert result["hardware_tested"] is False
    (root / LIBRARIES[3]).unlink()
    with pytest.raises(RuntimeError, match="file is missing"):
        backend_validation.probe("Intel-XPU")


def test_level_zero_loader_is_host_provided_and_spec_guards_intel_opencl_icd() -> None:
    assert "libze_loader.so.1" in build_tauri_preview.LINUXDEPLOY_DRIVER_LIBRARIES
    assert "libze_loader.so.1" in build_tauri_preview.HOST_PROVIDED_LIBRARIES
    spec_text = (Path(__file__).resolve().parents[1] / "packaging/tauri_worker.spec").read_text(
        encoding="utf-8"
    )
    assert "libOpenCL.so.1" in spec_text and "/usr/lib/x86_64-linux-gnu/libOpenCL.so.1" in spec_text


def _playable_gstreamer(appdir: Path) -> None:
    plugin_dir = appdir / "usr" / "lib" / "gstreamer-1.0"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    for name in (*build_tauri_preview.LINUX_GSTREAMER_REQUIRED_PLUGINS, "videoconvert"):
        (plugin_dir / f"libgst{name}.so").write_text("plugin", encoding="utf-8")
    scanner = appdir / "usr" / "lib" / "gstreamer1.0" / "gstreamer-1.0" / "gst-plugin-scanner"
    scanner.parent.mkdir(parents=True, exist_ok=True)
    scanner.write_text("scanner", encoding="utf-8")
    hooks = appdir / "apprun-hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "linuxdeploy-plugin-gstreamer.sh").write_text("export X=1\n", encoding="utf-8")
    (appdir / "AppRun").write_text(
        '#!/bin/sh\nsource "$this_dir"/apprun-hooks/"linuxdeploy-plugin-gstreamer.sh"\n',
        encoding="utf-8",
    )


def test_appimage_build_keeps_engine_elfs_untouched_when_linuxdeploy_rewrites_rpath(
    tmp_path: Path, intel_runtime, monkeypatch
) -> None:
    """Model CI bug #377: linuxdeploy rewrites RPATH on every ELF inside the AppDir.

    If engine/ is deployed into the AppDir before linuxdeploy runs, linuxdeploy mutates
    Intel XPU libraries (like libccl.so.2) and other wheel libraries (like av/*.so),
    causing verify_bundled_runtime to fail with a SHA-256 RECORD mismatch.
    """
    internal = assemble(tmp_path / "work", intel_runtime)
    engine_dir = internal.parent
    (engine_dir / "localsr-worker").write_bytes(elf(payload=b"worker"))
    av_plane = internal / "av" / "audio" / "plane.abi3.so"
    av_plane.parent.mkdir(parents=True, exist_ok=True)
    original_av_bytes = elf(payload=b"original-wheel-rpath")
    av_plane.write_bytes(original_av_bytes)

    root = tmp_path / "repo"
    desktop = root / "desktop"
    (desktop / "node_modules").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "localsr"\nversion = "0.8.0-beta"\n',
        encoding="utf-8",
    )
    for notice in (
        "LICENSE",
        "LICENSE-EXCEPTIONS",
        "THIRD_PARTY_NOTICES.md",
        "packaging/third-party/RUST_CRATES_NOTICES.md",
    ):
        target = root / notice
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(notice, encoding="utf-8")

    config_path = tmp_path / "build" / "tauri-worker.conf.json"
    cargo_target = tmp_path / "cargo-target"
    bundles = cargo_target / "release" / "bundle"
    appdir = bundles / "appimage" / "LocalSR.AppDir"
    image = bundles / "appimage" / "LocalSR.AppImage"
    runtime_prefix = b"ELF-runtime-prefix"
    linuxdeploy_patched: list[str] = []
    symlink_calls: list[bool] = []

    def fake_run(command, *, cwd=None, env=None):
        if "tauri" in command and "build" in command:
            overlay = json.loads(config_path.read_text(encoding="utf-8"))
            resources = overlay["bundle"]["resources"]
            product_dir = appdir / "usr" / "lib" / "LocalSR"
            product_dir.mkdir(parents=True, exist_ok=True)
            for src_str, dst_rel in resources.items():
                src = Path(src_str)
                dst = product_dir / dst_rel.rstrip("/")
                if src.is_dir():
                    shutil.copytree(src, dst)
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
            # Simulate linuxdeploy rewriting RPATH on every ELF present under usr/lib.
            for candidate in sorted((appdir / "usr" / "lib").rglob("*")):
                if candidate.is_file() and candidate.read_bytes().startswith(b"\x7fELF"):
                    candidate.write_bytes(
                        candidate.read_bytes() + b"RPATH=$ORIGIN/../lib:$ORIGIN\x00"
                    )
                    linuxdeploy_patched.append(candidate.relative_to(appdir).as_posix())
            _playable_gstreamer(appdir)
            image.write_bytes(runtime_prefix + b"hsqs-zstd-payload")
            return
        if command[0] == "/usr/bin/mksquashfs":
            Path(command[2]).write_bytes(b"hsqs-gzip-payload")
            return

    def fake_subprocess_run(command, **kwargs):
        if command[0] == str(image):
            return SimpleNamespace(returncode=0, stdout=f"{len(runtime_prefix)}\n", stderr="")
        if len(command) > 1 and str(command[1]).endswith(
            ("verify_codec_allowlist.py", "verify_appimage_gstreamer.py")
        ):
            return SimpleNamespace(returncode=0, stdout="PASS", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build_tauri_preview.sys, "platform", "linux")
    monkeypatch.setattr(build_tauri_preview, "ROOT", root)
    monkeypatch.setattr(build_tauri_preview, "DESKTOP", desktop)
    monkeypatch.setattr(build_tauri_preview, "ENGINE_DIR", engine_dir)
    monkeypatch.setattr(build_tauri_preview, "CONFIG_PATH", config_path)
    monkeypatch.setattr(
        build_tauri_preview,
        "rust_build_environment",
        lambda: {"PATH": "/usr/bin", "CARGO_TARGET_DIR": str(cargo_target)},
    )
    monkeypatch.setattr(build_tauri_preview, "npm_executable", lambda: "npm")
    monkeypatch.setattr(
        build_tauri_preview,
        "_symlink_engine_libs_for_linuxdeploy",
        lambda: symlink_calls.append(True) or [],
    )
    monkeypatch.setattr(build_tauri_preview, "_wrap_linuxdeploy_for_appimage", lambda: None)
    monkeypatch.setattr(build_tauri_preview, "_restore_linuxdeploy_wrapper", lambda backup: None)
    monkeypatch.setattr(build_tauri_preview, "ensure_pinned_appimage_runtime", lambda arch: None)
    monkeypatch.setattr(build_tauri_preview, "_elf_dynamic", lambda path: (None, set()))
    monkeypatch.setattr(
        build_tauri_preview.shutil,
        "which",
        lambda name, path=None: "/usr/bin/mksquashfs" if name == "mksquashfs" else None,
    )
    monkeypatch.setattr(build_tauri_preview, "run", fake_run)
    monkeypatch.setattr(build_tauri_preview.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(
        sys, "argv", ["build", "--skip-worker", "--skip-checks", "--bundles", "appimage"]
    )
    monkeypatch.setenv("LOCALSR_UPDATE_BACKEND", "xpu")
    monkeypatch.setenv("LOCALSR_UPDATE_KIND", "native")

    assert build_tauri_preview.main() == 0

    staged_internal = appdir / "usr" / "lib" / "LocalSR" / "engine" / "_internal"
    result = verify_bundled_runtime(staged_internal, TORCH_VERSION)
    assert result["xpu_runtime_files_verified"] is True
    assert result["xpu_runtime_hashes_verified"] is True
    assert (staged_internal / "av" / "audio" / "plane.abi3.so").read_bytes() == original_av_bytes
    # linuxdeploy must never have seen or RPATH-patched any file under engine/.
    assert linuxdeploy_patched == []
    assert symlink_calls == []


def test_repack_refuses_to_ship_appdir_with_rpath_patched_xpu_library(
    tmp_path: Path, intel_runtime, monkeypatch
) -> None:
    """Even if an AppDir reaches repack with a patched XPU ELF, repack must refuse to pack it."""
    appimage_dir = tmp_path / "bundle" / "appimage"
    appdir = appimage_dir / "LocalSR.AppDir"
    staged_internal = appdir / "usr" / "lib" / "LocalSR" / "engine" / "_internal"
    assembled = assemble(tmp_path / "work", intel_runtime)
    shutil.copytree(assembled, staged_internal)
    # Simulate patchelf/linuxdeploy mutating libccl.so.2 after RECORD collection.
    ccl = staged_internal / "libccl.so.2"
    ccl.write_bytes(ccl.read_bytes() + b"RPATH=$ORIGIN/../lib:$ORIGIN\x00")
    _playable_gstreamer(appdir)
    image = appimage_dir / "LocalSR.AppImage"
    image.write_bytes(b"ELF-runtime" + b"hsqs-zstd")

    mksquashfs_called: list[bool] = []

    def fake_run(command, **kwargs):
        mksquashfs_called.append(True)
        Path(command[2]).write_bytes(b"hsqs-gzip")

    def fake_subprocess_run(command, **kwargs):
        if command[0] == str(image):
            return SimpleNamespace(returncode=0, stdout=f"{len(b'ELF-runtime')}\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="PASS", stderr="")

    monkeypatch.setattr(build_tauri_preview.sys, "platform", "linux")
    monkeypatch.setattr(build_tauri_preview, "_elf_dynamic", lambda path: (None, set()))
    monkeypatch.setattr(
        build_tauri_preview.shutil,
        "which",
        lambda name, path=None: "/usr/bin/mksquashfs" if name == "mksquashfs" else None,
    )
    monkeypatch.setattr(build_tauri_preview, "run", fake_run)
    monkeypatch.setattr(build_tauri_preview.subprocess, "run", fake_subprocess_run)

    with pytest.raises(RuntimeError, match=r"SHA-256 mismatch.*libccl\.so\.2"):
        build_tauri_preview._repack_linux_appimages_with_system_mksquashfs(tmp_path / "bundle")
    assert mksquashfs_called == []
