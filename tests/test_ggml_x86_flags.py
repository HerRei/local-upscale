from __future__ import annotations

import importlib.util
import json
import re
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_edit = _load_script("build_edit_runtime")
verify_package = _load_script("verify_tauri_release_package")
smoke_installer = _load_script("smoke_tauri_installer")


def _write_elf(path: Path, machine: int = 62) -> None:
    elf = bytearray(64)
    elf[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", elf, 18, machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(elf)
    path.chmod(0o755)


def _write_pe(path: Path, machine: int = 0x8664) -> None:
    pe = bytearray(256)
    pe[:2] = b"MZ"
    struct.pack_into("<I", pe, 0x3C, 128)
    pe[128:132] = b"PE\0\0"
    struct.pack_into("<H", pe, 132, machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pe)


def _make_deb_tree(tmp_path: Path, edit_files: dict[str, int]) -> Path:
    tree = tmp_path / "deb-tree"
    _write_elf(tree / "usr/bin/localsr-next")
    desktop = tree / "usr/share/applications/LocalSR.desktop"
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text("[Desktop Entry]\nName=LocalSR\nExec=localsr-next %U\n", encoding="utf-8")
    _write_elf(tree / "usr/lib/LocalSR/engine/localsr-worker")
    edit_dir = tree / "usr/lib/LocalSR/engine/_internal/edit"
    for name, machine in edit_files.items():
        _write_elf(edit_dir / name, machine=machine)
    _write_elf(tree / "usr/lib/LocalSR/engine/_internal/deflate/_deflate.abi3.so")
    return tree


def test_verify_deb_tree_rejects_x86_64_edit_runtime_missing_pre_avx2_backend(
    tmp_path: Path,
) -> None:
    # AVX2/Alderlake variants alone without baseline x64/sse42 must be rejected.
    tree = _make_deb_tree(
        tmp_path,
        {
            "sd-cli": 62,
            "libggml-cpu-haswell.so": 62,
            "libggml-cpu-alderlake.so": 62,
        },
    )
    with pytest.raises(ValueError, match="pre-AVX2"):
        verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")


def test_verify_deb_tree_rejects_monolithic_x86_64_sd_cli_without_baseline_backend(
    tmp_path: Path,
) -> None:
    tree = _make_deb_tree(tmp_path, {"sd-cli": 62})
    with pytest.raises(ValueError, match="pre-AVX2"):
        verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")


def test_verify_deb_tree_accepts_x86_64_edit_runtime_with_pre_avx2_backend(
    tmp_path: Path,
) -> None:
    tree = _make_deb_tree(
        tmp_path,
        {
            "sd-cli": 62,
            "libggml-cpu-x64.so": 62,
            "libggml-cpu-sse42.so": 62,
            "libggml-cpu-haswell.so": 62,
            "libggml-cpu-alderlake.so": 62,
        },
    )
    report = verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")
    assert report["result"] == "PASS"
    assert report["edit_runtime"]["baseline_pre_avx2_backends"] == [
        "libggml-cpu-sse42.so",
        "libggml-cpu-x64.so",
    ]


def test_verify_edit_runtime_rejects_wrong_arch_baseline_backend(tmp_path: Path) -> None:
    edit_dir = tmp_path / "edit"
    _write_elf(edit_dir / "sd-cli", machine=62)
    _write_elf(edit_dir / "libggml-cpu-x64.so", machine=183)
    with pytest.raises(ValueError, match="expected x86_64"):
        verify_package.verify_edit_runtime(edit_dir, "linux", "x86_64")


def test_verify_windows_rejects_x86_64_edit_runtime_missing_pre_avx2_dll(
    tmp_path: Path,
) -> None:
    installer = tmp_path / "LocalSR-setup.exe"
    install_dir = tmp_path / "installed"
    host = install_dir / "localsr-next.exe"
    worker = install_dir / "engine" / "localsr-worker.exe"
    edit_dir = install_dir / "engine" / "_internal" / "edit"
    report = tmp_path / "package-smoke.json"
    _write_pe(installer, 0x014C)
    _write_pe(host, 0x8664)
    _write_pe(worker, 0x8664)
    _write_pe(edit_dir / "sd-cli.exe", 0x8664)
    _write_pe(edit_dir / "ggml-cpu-haswell.dll", 0x8664)
    _write_pe(edit_dir / "ggml-cpu-alderlake.dll", 0x8664)
    report.write_text(
        json.dumps({"passed": True, "worker": "ready", "worker_path": str(worker)}),
        encoding="utf-8",
    )

    smoke_installer.record_windows_payload_architectures(installer, install_dir, host, report)
    with pytest.raises(ValueError, match="pre-AVX2"):
        verify_package.verify(installer, "windows", "x86_64", report)


def test_verify_windows_accepts_x86_64_edit_runtime_with_pre_avx2_dll(
    tmp_path: Path,
) -> None:
    installer = tmp_path / "LocalSR-setup.exe"
    install_dir = tmp_path / "installed"
    host = install_dir / "localsr-next.exe"
    worker = install_dir / "engine" / "localsr-worker.exe"
    edit_dir = install_dir / "engine" / "_internal" / "edit"
    report = tmp_path / "package-smoke.json"
    _write_pe(installer, 0x014C)
    _write_pe(host, 0x8664)
    _write_pe(worker, 0x8664)
    _write_pe(edit_dir / "sd-cli.exe", 0x8664)
    _write_pe(edit_dir / "ggml-cpu-x64.dll", 0x8664)
    _write_pe(edit_dir / "ggml-cpu-sse42.dll", 0x8664)
    _write_pe(edit_dir / "ggml-cpu-haswell.dll", 0x8664)
    _write_pe(install_dir / "engine/_internal/deflate/_deflate.pyd", 0x8664)
    report.write_text(
        json.dumps({"passed": True, "worker": "ready", "worker_path": str(worker)}),
        encoding="utf-8",
    )

    smoke_installer.record_windows_payload_architectures(installer, install_dir, host, report)
    result = verify_package.verify(installer, "windows", "x86_64", report)
    assert result["result"] == "PASS"
    assert result["deflate_extension"] == ["engine/_internal/deflate/_deflate.pyd"]
    assert result["edit_runtime"]["baseline_pre_avx2_backends"] == [
        "ggml-cpu-sse42.dll",
        "ggml-cpu-x64.dll",
    ]


def test_verify_linux_app_tree_checks_x86_64_edit_runtime(tmp_path: Path) -> None:
    appimage = tmp_path / "LocalSR.AppImage"
    _write_elf(appimage, 62)
    appdir = tmp_path / "squashfs-root"
    _write_elf(appdir / "usr/bin/localsr-next", 62)
    _write_elf(appdir / "usr/lib/LocalSR/engine/localsr-worker", 62)
    edit_dir = appdir / "usr/lib/LocalSR/engine/_internal/edit"
    _write_elf(edit_dir / "sd-cli", 62)
    _write_elf(edit_dir / "libggml-cpu-alderlake.so", 62)

    with pytest.raises(ValueError, match="pre-AVX2"):
        verify_package.verify(appimage, "linux", "x86_64", app_tree=appdir)

    _write_elf(edit_dir / "libggml-cpu-x64.so", 62)
    with pytest.raises(ValueError, match="deflate"):
        verify_package.verify(appimage, "linux", "x86_64", app_tree=appdir)

    _write_elf(appdir / "usr/lib/LocalSR/engine/_internal/deflate/_deflate.abi3.so", 62)
    result = verify_package.verify(appimage, "linux", "x86_64", app_tree=appdir)
    assert result["result"] == "PASS"
    assert result["deflate_extension"] == [
        "usr/lib/LocalSR/engine/_internal/deflate/_deflate.abi3.so"
    ]
    assert result["edit_runtime"]["baseline_pre_avx2_backends"] == ["libggml-cpu-x64.so"]


def test_every_gpu_less_x86_64_edition_bundles_the_cpu_editing_runtime() -> None:
    """FLUX.2 klein 4B edits on the CPU where no GPU can: every Windows and Linux x86_64 edition
    without CUDA or ROCm ships the pinned CPU runtime, and a GPU edition's runtime keeps ggml's
    CPU backend beside its GPU one (the verify_* checks above), so --backend cpu runs anywhere."""
    preview = _load_script("build_tauri_preview")
    targets = json.loads((ROOT / "ci/tauri-targets.json").read_text())["targets"]
    gpu_less = {
        target["id"]
        for target in targets
        if target["platform"] in {"windows", "linux"}
        and target["architecture"] == "x86_64"
        and target["backend"] in {"CPU", "DirectML", "Intel-XPU"}
    }
    assert {"windows-x86_64-cpu", "windows-x86_64-directml", "linux-x86_64-cpu"} <= gpu_less
    for platform_name in ("win32", "linux"):
        assert preview.supports_edit_runtime(platform_name, "x86_64")
        assert preview.edit_runtime_backend(platform_name, None, None) == "CPU"
    assert preview.edit_runtime_backend("linux", "7.2", None) == "ROCM"
    assert preview.edit_runtime_backend("win32", None, "12.8") == "CUDA"
    assert preview.edit_runtime_backend("darwin", None, None) == "MPS"
    # Windows: upstream's pinned CPU archive, checked by SHA-256 before it is unpacked.
    name, digest = build_edit.prebuilt_asset("win32", "CPU", arch="x86_64")
    assert name == "sd-master-f036d77-bin-win-cpu-x64.zip"
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    # Linux: built from the pinned, patched source with no GPU backend switched on.
    flags = build_edit.cmake_options("CPU", platform_name="linux", arch="x86_64")
    assert not any(
        flag.startswith(("-DSD_CUDA", "-DSD_HIPBLAS", "-DSD_VULKAN", "-DSD_SYCL")) for flag in flags
    )


@pytest.mark.parametrize("backend", ["CPU", "VULKAN"])
def test_linux_edit_runtime_cmake_flags_enable_dynamic_cpu_variants(backend: str) -> None:
    flags = build_edit.cmake_options(backend, platform_name="linux", arch="x86_64")
    assert "-DGGML_NATIVE=OFF" in flags
    assert "-DGGML_BACKEND_DL=ON" in flags
    assert "-DGGML_CPU_ALL_VARIANTS=ON" in flags
    assert "-DSD_BUILD_SHARED_LIBS=ON" in flags
    assert "-DSD_BUILD_SHARED_GGML_LIB=ON" in flags
    assert "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON" in flags
    assert "-DCMAKE_INSTALL_RPATH=$ORIGIN" in flags
    assert not any("GGML_NATIVE=ON" in f or "march=native" in f for f in flags)


def test_macos_edit_runtime_cmake_flags_keep_ggml_native_off() -> None:
    flags = build_edit.cmake_options(
        "MPS", platform_name="darwin", arch="arm64", osx_sysroot="/SDK"
    )
    assert "-DGGML_NATIVE=OFF" in flags
    assert "-DSD_METAL=ON" in flags
    assert not any("GGML_NATIVE=ON" in f or "march=native" in f for f in flags)


def test_build_and_packaging_sources_never_enable_march_native_or_ggml_native() -> None:
    forbidden = re.compile(r"(?:-march=native\b|-D\s*GGML_NATIVE\s*=\s*ON\b)")
    for folder in (ROOT / "scripts", ROOT / "packaging", ROOT / ".github" / "workflows"):
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".sh", ".ps1", ".yml", ".yaml"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            match = forbidden.search(text)
            assert match is None, (
                f"{path.relative_to(ROOT)} enables native CPU tuning: {match.group(0)}"
            )


def test_windows_previous_engine_files_lists_pre_avx2_ggml_cpu_dlls() -> None:
    text = (ROOT / "packaging/windows/previous-engine-files.txt").read_text(encoding="utf-8")
    assert "_internal/edit/ggml-cpu-x64.dll" in text
    assert "_internal/edit/ggml-cpu-sse42.dll" in text


def test_runtime_library_filter_keeps_versioned_shared_libraries() -> None:
    assert build_edit._is_runtime_library("libggml-cpu-x64.so")
    assert build_edit._is_runtime_library("libggml.so.1")
    assert build_edit._is_runtime_library("libggml-base.so.1.0.0")
    assert build_edit._is_runtime_library("ggml-cpu-x64.dll")
    assert build_edit._is_runtime_library("ggml.metallib")
    assert not build_edit._is_runtime_library("sd-cli")


def test_verify_deb_tree_rejects_frozen_worker_missing_edit_runtime(tmp_path: Path) -> None:
    tree = tmp_path / "deb-tree"
    _write_elf(tree / "usr/bin/localsr-next")
    desktop = tree / "usr/share/applications/LocalSR.desktop"
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text("[Desktop Entry]\nName=LocalSR\nExec=localsr-next %U\n", encoding="utf-8")
    _write_elf(tree / "usr/lib/LocalSR/engine/localsr-worker")
    (tree / "usr/lib/LocalSR/engine/_internal").mkdir(parents=True, exist_ok=True)

    with pytest.raises(ValueError, match="without an edit runtime"):
        verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")


def _fake_appimage(path: Path, runtime_size: int, decoy: bool) -> None:
    """An ELF runtime of runtime_size bytes (section headers at its end), then a squashfs superblock."""
    elf = bytearray(runtime_size)
    elf[:4] = b"\x7fELF"
    elf[4] = 2  # 64-bit
    elf[5] = 1  # little-endian
    shentsize, shnum = 64, 4
    struct.pack_into("<Q", elf, 0x28, runtime_size - shentsize * shnum)  # e_shoff
    struct.pack_into("<H", elf, 0x3A, shentsize)
    struct.pack_into("<H", elf, 0x3C, shnum)
    if decoy:
        # The AppImage runtime checks for the squashfs magic itself, so the bytes appear in its code.
        elf[1000:1004] = b"hsqs"
    path.write_bytes(bytes(elf) + b"hsqs" + bytes(96))


def test_squashfs_offset_is_the_end_of_the_appimage_runtime_not_a_magic_in_its_code(
    tmp_path: Path,
) -> None:
    image = tmp_path / "LocalSR.AppImage"
    _fake_appimage(image, 194_560, decoy=True)
    assert verify_package._find_squashfs_offset(image) == 194_560


def test_squashfs_offset_without_a_squashfs_after_the_runtime_is_none(tmp_path: Path) -> None:
    image = tmp_path / "LocalSR.AppImage"
    _fake_appimage(image, 4096, decoy=False)
    image.write_bytes(image.read_bytes()[:4096] + b"nope" + bytes(96))
    assert verify_package._find_squashfs_offset(image) is None


def test_deflate_extensions_match_only_the_wheel_extension_in_a_frozen_engine() -> None:
    found = verify_package.deflate_extensions(
        [
            "squashfs-root/usr/lib/LocalSR/engine/_internal/deflate/_deflate.abi3.so",
            "engine\\_internal\\deflate\\_deflate.pyd",
            "engine/_internal/deflate/__init__.py",
            "engine/_internal/libdeflate.so.0",
            "engine/_internal/zlib_ng/_zlib_ng.abi3.so",
            "engine/_internal/deflate-0.9.0.dist-info/METADATA",
        ]
    )
    assert found == [
        "engine\\_internal\\deflate\\_deflate.pyd",
        "squashfs-root/usr/lib/LocalSR/engine/_internal/deflate/_deflate.abi3.so",
    ]


def test_verify_deb_tree_requires_the_deflate_extension_beside_a_frozen_worker(
    tmp_path: Path,
) -> None:
    tree = _make_deb_tree(tmp_path, {"sd-cli": 62, "libggml-cpu-x64.so": 62})
    report = verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")
    assert report["deflate_extension"] == [
        "usr/lib/LocalSR/engine/_internal/deflate/_deflate.abi3.so"
    ]
    (tree / "usr/lib/LocalSR/engine/_internal/deflate/_deflate.abi3.so").unlink()
    with pytest.raises(ValueError, match="without the deflate wheel"):
        verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")


def test_verify_windows_requires_the_installed_deflate_extension(tmp_path: Path) -> None:
    installer = tmp_path / "LocalSR-setup.exe"
    install_dir = tmp_path / "installed"
    host = install_dir / "localsr-next.exe"
    worker = install_dir / "engine" / "localsr-worker.exe"
    edit_dir = install_dir / "engine" / "_internal" / "edit"
    report = tmp_path / "package-smoke.json"
    _write_pe(installer, 0x014C)
    _write_pe(host, 0x8664)
    _write_pe(worker, 0x8664)
    _write_pe(edit_dir / "sd-cli.exe", 0x8664)
    _write_pe(edit_dir / "ggml-cpu-x64.dll", 0x8664)

    def smoke() -> None:
        report.write_text(
            json.dumps({"passed": True, "worker": "ready", "worker_path": str(worker)}),
            encoding="utf-8",
        )
        smoke_installer.record_windows_payload_architectures(installer, install_dir, host, report)

    smoke()
    evidence = json.loads(report.read_text(encoding="utf-8"))["package_architecture"]
    assert evidence["deflate_extension"] == []
    with pytest.raises(ValueError, match="without the deflate wheel"):
        verify_package.verify(installer, "windows", "x86_64", report)

    # An extension of the wrong architecture is a mismatch, not a pass.
    _write_pe(install_dir / "engine/_internal/deflate/_deflate.pyd", 0xAA64)
    smoke()
    with pytest.raises(ValueError, match="deflate"):
        verify_package.verify(installer, "windows", "x86_64", report)
