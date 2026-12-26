"""Fail-closed shipped-binaries licence gate tests."""

from __future__ import annotations

import json
import re
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

MANIFEST_PATH = ROOT / "packaging" / "third-party" / "binaries.json"
ELF_MAGIC = b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56
MACHO_MAGIC = b"\xcf\xfa\xed\xfe" + b"\x00" * 60


def _pad4(data: bytes) -> bytes:
    rem = len(data) % 4
    return data if rem == 0 else data + b"\x00" * (4 - rem)


def _version_block(key: str, value: bytes, *, value_type: int, children: bytes = b"") -> bytes:
    key_bytes = key.encode("utf-16-le") + b"\x00\x00"
    header_plus_key = _pad4(struct.pack("<HHH", 0, 0, value_type) + key_bytes)
    body = _pad4(value) if children else value
    total = len(header_plus_key) + len(body) + len(children)
    value_len = (len(value) // 2) if value_type == 1 else len(value)
    return (
        struct.pack("<HHH", total, value_len, value_type)
        + key_bytes
        + b"\x00" * (len(header_plus_key) - 6 - len(key_bytes))
        + body
        + children
    )


def build_minimal_pe(*, company_name: str | None = None) -> bytes:
    """Build a minimal valid PE32+ image with an optional VS_VERSION_INFO CompanyName."""
    dos = bytearray(0x80)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x80)

    rsrc_rva = 0x2000
    rsrc_raw_ptr = 0x200
    rsrc_bytes = b""
    if company_name is not None:
        str_val = company_name.encode("utf-16-le") + b"\x00\x00"
        company_entry = _version_block("CompanyName", str_val, value_type=1)
        str_table = _version_block("040904b0", b"", value_type=1, children=company_entry)
        str_file_info = _version_block("StringFileInfo", b"", value_type=1, children=str_table)
        fixed_info = struct.pack("<13I", 0xFEEF04BD, *([0] * 12))
        version_data = _version_block(
            "VS_VERSION_INFO", fixed_info, value_type=0, children=str_file_info
        )

        # Three-level PE resource directory: Type=16 (RT_VERSION) -> ID=1 -> Lang=0x0409.
        # Directory table (16 bytes) + 1 entry (8 bytes) = 24 bytes per level.
        dir2_off = 24
        dir3_off = 48
        data_entry_off = 72
        payload_off = 88

        def _dir(entry_id: int, target_off: int, *, is_dir: bool) -> bytes:
            flag = 0x80000000 if is_dir else 0
            return struct.pack("<IIHHHHII", 0, 0, 0, 0, 0, 1, entry_id, target_off | flag)

        rsrc = bytearray()
        rsrc += _dir(16, dir2_off, is_dir=True)
        rsrc += _dir(1, dir3_off, is_dir=True)
        rsrc += _dir(0x0409, data_entry_off, is_dir=False)
        rsrc += struct.pack("<IIII", rsrc_rva + payload_off, len(version_data), 0, 0)
        rsrc += version_data
        rsrc_bytes = bytes(rsrc)

    pe_sig = b"PE\x00\x00"
    num_sections = 1 if rsrc_bytes else 0
    opt_header_size = 240  # Standard PE32+ optional header with 16 data directories.
    coff = struct.pack("<HHIIIHH", 0x8664, num_sections, 0, 0, 0, opt_header_size, 0x2022)

    opt = bytearray(opt_header_size)
    struct.pack_into("<H", opt, 0, 0x020B)  # PE32+
    struct.pack_into("<I", opt, 108, 16)  # NumberOfRvaAndSizes
    if rsrc_bytes:
        # DataDirectory[2] = IMAGE_DIRECTORY_ENTRY_RESOURCE (offset 112 + 2*8 = 128)
        struct.pack_into("<II", opt, 128, rsrc_rva, len(rsrc_bytes))

    section = b""
    if rsrc_bytes:
        raw_size = ((len(rsrc_bytes) + 0x1FF) // 0x200) * 0x200
        section = struct.pack(
            "<8sIIIIIIHHI",
            b".rsrc\x00\x00\x00",
            len(rsrc_bytes),
            rsrc_rva,
            raw_size,
            rsrc_raw_ptr,
            0,
            0,
            0,
            0,
            0x40000040,
        )

    headers = bytes(dos) + pe_sig + coff + bytes(opt) + section
    if not rsrc_bytes:
        return headers
    assert len(headers) <= rsrc_raw_ptr
    padded_headers = headers + b"\x00" * (rsrc_raw_ptr - len(headers))
    raw_size = ((len(rsrc_bytes) + 0x1FF) // 0x200) * 0x200
    return padded_headers + rsrc_bytes + b"\x00" * (raw_size - len(rsrc_bytes))


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _clean_windows_tree(root: Path) -> Path:
    _write(root / "engine/localsr-worker.exe", build_minimal_pe())
    _write(
        root / "engine/_internal/python311.dll",
        build_minimal_pe(company_name="Python Software Foundation"),
    )
    _write(
        root / "engine/_internal/torch/lib/torch_cpu.dll", build_minimal_pe(company_name="PyTorch")
    )
    _write(
        root / "engine/_internal/torch/lib/cudart64_13.dll",
        build_minimal_pe(company_name="NVIDIA Corporation"),
    )
    _write(root / "engine/_internal/av.libs/avcodec-62.dll", build_minimal_pe())
    return root


def _clean_linux_tree(root: Path) -> Path:
    _write(root / "usr/bin/localsr-next", ELF_MAGIC)
    _write(root / "usr/lib/LocalSR/engine/localsr-worker", ELF_MAGIC)
    _write(root / "usr/lib/LocalSR/engine/_internal/libpython3.11.so.1.0", ELF_MAGIC)
    _write(root / "usr/lib/LocalSR/engine/_internal/torch/lib/libtorch_cpu.so", ELF_MAGIC)
    _write(root / "usr/lib/LocalSR/engine/_internal/nvidia/cu13/lib/libcudart.so.13", ELF_MAGIC)
    _write(root / "usr/lib/gstreamer-1.0/libgstvpx.so", ELF_MAGIC)
    return root


def _clean_macos_tree(root: Path) -> Path:
    _write(root / "Contents/MacOS/localsr-next", MACHO_MAGIC)
    _write(root / "Contents/Resources/engine/localsr-worker", MACHO_MAGIC)
    _write(root / "Contents/Resources/engine/localsr-media", MACHO_MAGIC)
    _write(root / "Contents/Resources/engine/_internal/libpython3.11.dylib", MACHO_MAGIC)
    _write(root / "Contents/Resources/engine/_internal/libtorch_cpu.dylib", MACHO_MAGIC)
    _write(root / "Contents/Resources/engine/_internal/edit/sd-cli", MACHO_MAGIC)
    return root


def test_clean_synthetic_trees_pass_on_all_platforms(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    for platform_name, builder in (
        ("windows", _clean_windows_tree),
        ("linux", _clean_linux_tree),
        ("macos", _clean_macos_tree),
    ):
        tree = builder(tmp_path / platform_name)
        report_file = tmp_path / f"{platform_name}.report.json"
        rc = gate.main([str(tree), "--platform", platform_name, "--output", str(report_file)])
        assert rc == 0, f"{platform_name} failed: {report_file.read_text()}"
        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert report["passed"] is True
        assert report["unmatched"] == []
        assert report["ambiguous"] == []
        assert report["vendor_mismatches"] == []


def test_nvperf_host_dll_fails(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path)
    _write(
        tree / "engine/_internal/torch/lib/nvperf_host.dll",
        build_minimal_pe(company_name="NVIDIA Corporation"),
    )
    report_file = tmp_path / "report.json"
    rc = gate.main([str(tree), "--platform", "windows", "--output", str(report_file)])
    assert rc == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert not report["passed"]
    assert any("nvperf_host.dll" in item for item in report["unmatched"])


def test_unknown_file_under_nvidia_fails(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_linux_tree(tmp_path)
    _write(tree / "usr/lib/LocalSR/engine/_internal/nvidia/unknown/lib/libnvfuture.so.1", ELF_MAGIC)
    report_file = tmp_path / "report.json"
    rc = gate.main([str(tree), "--platform", "linux", "--output", str(report_file)])
    assert rc == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert not report["passed"]
    assert any("libnvfuture.so.1" in item for item in report["unmatched"])


def test_intel_libiomp_passes_in_release_mode_with_notices(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path)
    _write(tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(
        tree / "THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    _write(
        tree / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    for dll_name in ("libiomp5md.dll", "libiompstubs5md.dll"):
        _write(
            tree / "engine/_internal/torch/lib" / dll_name,
            build_minimal_pe(company_name="Intel Corporation"),
        )
    release_report = tmp_path / "release.json"
    rc = gate.main(
        [
            str(tree),
            "--platform",
            "windows",
            "--check-notices",
            "--output",
            str(release_report),
        ]
    )
    assert rc == 0
    rel = json.loads(release_report.read_text(encoding="utf-8"))
    assert rel["passed"] is True
    assert rel["pending_owner"] == []
    assert rel["warnings"] == []
    assert rel["missing_notices"] == []


@pytest.mark.parametrize(
    "notice_relpath",
    [
        "THIRD_PARTY_NOTICES.md",
        "engine/_internal/THIRD_PARTY_NOTICES.md",
    ],
)
def test_intel_openmp_notice_includes_eula_section_7_3_binding_liability_where_gate_checks(
    tmp_path: Path, notice_relpath: str
) -> None:
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    intel_omp = next(e for e in manifest["entries"] if e["id"] == "intel-openmp-runtime")
    notice_ref = intel_omp["notice"]
    assert notice_ref.startswith("THIRD_PARTY_NOTICES.md#")
    heading = notice_ref.split("#", 1)[1]

    tree = _clean_windows_tree(tmp_path / "tree")
    _write(tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(tree / notice_relpath, (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    _write(
        tree / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    for dll_name in ("libiomp5md.dll", "libiompstubs5md.dll"):
        _write(
            tree / "engine/_internal/torch/lib" / dll_name,
            build_minimal_pe(company_name="Intel Corporation"),
        )

    report_file = tmp_path / "report.json"
    rc = gate.main(
        [
            str(tree),
            "--platform",
            "windows",
            "--check-notices",
            "--output",
            str(report_file),
        ]
    )
    assert rc == 0, report_file.read_text(encoding="utf-8")
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["missing_notices"] == []

    loaded = gate._load_notices_text([tree], repo_root=tmp_path / "no-repo-fallback")
    assert heading in loaded
    section = " ".join(loaded.split(heading, 1)[1].split("\n- **", 1)[0].split())
    for required in (
        "7.3",
        "binding",
        "loss of revenue",
        "loss of, damage to, or corruption of data",
        "indirect, incidental, special or consequential",
        "$100",
        "disclaims all warranties of any kind",
        "reverse engineered, decompiled or disassembled",
    ):
        assert required in section, (
            f"{notice_relpath} Intel OpenMP section missing EULA pass-through term: {required!r}"
        )


def test_unknown_intel_dll_fails_in_release_and_preview(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path)
    _write(
        tree / "engine/_internal/torch/lib/mkl_rt.2.dll",
        build_minimal_pe(company_name="Intel Corporation"),
    )
    for mode_args, label in (([], "release"), (["--preview"], "preview")):
        report_file = tmp_path / f"unknown-intel-{label}.json"
        rc = gate.main(
            [str(tree), "--platform", "windows", *mode_args, "--output", str(report_file)]
        )
        assert rc == 1
        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert not report["passed"]
        assert any("mkl_rt.2.dll" in item for item in report["unmatched"])

    # An Intel-signed DLL cannot hide behind a non-Intel manifest entry either.
    spoof_tree = _clean_windows_tree(tmp_path / "spoof")
    _write(
        spoof_tree / "engine/_internal/torch/lib/torch_cpu.dll",
        build_minimal_pe(company_name="Intel Corporation"),
    )
    spoof_report = tmp_path / "spoof.json"
    assert gate.main([str(spoof_tree), "--platform", "windows", "--output", str(spoof_report)]) == 1
    spoof = json.loads(spoof_report.read_text(encoding="utf-8"))
    assert not spoof["passed"]
    assert any("torch_cpu.dll" in item["file"] for item in spoof["vendor_mismatches"])


def test_pending_owner_entry_fails_in_release_and_warns_in_preview(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    manifest = {
        "schema_version": 1,
        "entries": [
            {
                "id": "pending-vendor-lib",
                "glob": "engine/_internal/torch/lib/pending_vendor.dll",
                "platforms": ["windows"],
                "component": "Pending Vendor Runtime",
                "licence": "PENDING-OWNER",
                "vendor": "Intel",
                "basis": "PENDING-OWNER: awaiting owner decision.",
                "notice": "none",
                "source": "none",
                "reviewed": "2026-12-20",
            }
        ],
    }
    manifest_path = tmp_path / "pending-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    tree = tmp_path / "pending-tree"
    _write(
        tree / "engine/_internal/torch/lib/pending_vendor.dll",
        build_minimal_pe(company_name="Intel Corporation"),
    )
    release_report = tmp_path / "release.json"
    assert (
        gate.main(
            [
                str(tree),
                "--platform",
                "windows",
                "--manifest",
                str(manifest_path),
                "--output",
                str(release_report),
            ]
        )
        == 1
    )
    rel = json.loads(release_report.read_text(encoding="utf-8"))
    assert not rel["passed"]
    assert any("pending_vendor.dll" in item["file"] for item in rel["pending_owner"])

    preview_report = tmp_path / "preview.json"
    assert (
        gate.main(
            [
                str(tree),
                "--platform",
                "windows",
                "--manifest",
                str(manifest_path),
                "--preview",
                "--output",
                str(preview_report),
            ]
        )
        == 0
    )
    prev = json.loads(preview_report.read_text(encoding="utf-8"))
    assert prev["passed"] is True
    assert any("pending_vendor.dll" in item["file"] for item in prev["warnings"])


@pytest.mark.parametrize(
    "dll_name",
    [
        "WINTRUST.dll",
        "CRYPT32.dll",
        "ucrtbase.dll",
        "api-ms-win-core-fibers-l1-1-1.dll",
        "api-ms-win-core-kernel32-legacy-l1-1-1.dll",
        "api-ms-win-core-sysinfo-l1-2-0.dll",
        "api-ms-win-eventing-provider-l1-1-0.dll",
        "api-ms-win-crt-runtime-l1-1-0.dll",
        "ext-ms-win-ntuser-window-l1-1-0.dll",
    ],
)
def test_microsoft_system_dlls_fail_in_release_and_preview(tmp_path: Path, dll_name: str) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path)
    _write(
        tree / "engine/_internal" / dll_name,
        build_minimal_pe(company_name="Microsoft Corporation"),
    )
    for mode_args, label in (([], "release"), (["--preview"], "preview")):
        report_file = tmp_path / f"{label}.json"
        rc = gate.main(
            [str(tree), "--platform", "windows", *mode_args, "--output", str(report_file)]
        )
        assert rc == 1, f"{dll_name} must fail in {label} mode"
        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert not report["passed"]
        flagged = {item["file"] for item in report["forbidden_system_dlls"]}
        assert any(dll_name.lower() in f.lower() for f in flagged), report


def test_microsoft_system_dll_fails_even_if_custom_manifest_matches_it(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    manifest = {
        "schema_version": 1,
        "entries": [
            {
                "id": "overbroad-ms",
                "glob": "engine/_internal/*.dll",
                "platforms": ["windows"],
                "component": "Attempted override",
                "licence": "LicenseRef-Test",
                "vendor": "Microsoft",
                "basis": "Test (https://example.invalid)",
                "notice": "none",
                "source": "none",
                "reviewed": "2026-12-20",
            }
        ],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    tree = tmp_path / "tree"
    _write(
        tree / "engine/_internal/WINTRUST.dll",
        build_minimal_pe(company_name="Microsoft Corporation"),
    )
    report_file = tmp_path / "report.json"
    rc = gate.main(
        [
            str(tree),
            "--platform",
            "windows",
            "--manifest",
            str(manifest_path),
            "--preview",
            "--output",
            str(report_file),
        ]
    )
    assert rc == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert not report["passed"]
    assert any("WINTRUST.dll" in item["file"] for item in report["forbidden_system_dlls"])


def test_unlisted_microsoft_vendor_system_dll_fails_gate(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path)
    # NETUTILS.dll is a Windows System32 DLL not enumerated in WINDOWS_SYSTEM_DLLS;
    # the fail-closed allowlist still rejects any unlisted Microsoft-vendor DLL.
    _write(
        tree / "engine/_internal/NETUTILS.dll",
        build_minimal_pe(company_name="Microsoft Corporation"),
    )
    for mode_args, label in (([], "release"), (["--preview"], "preview")):
        report_file = tmp_path / f"{label}.json"
        rc = gate.main(
            [str(tree), "--platform", "windows", *mode_args, "--output", str(report_file)]
        )
        assert rc == 1, f"unlisted Microsoft DLL must fail in {label} mode"
        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert not report["passed"]
        assert any("NETUTILS.dll" in f for f in report["unmatched"])


def test_spec_and_gate_windows_system_dll_lists_match() -> None:
    import verify_shipped_binaries as gate

    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    start = spec_text.index("_WINDOWS_SYSTEM_DLL_PREFIXES =")
    end = spec_text.index("def _is_windows_system_dll(", start)
    namespace: dict = {}
    exec(spec_text[start:end], namespace)
    assert namespace["_WINDOWS_SYSTEM_DLL_PREFIXES"] == gate.WINDOWS_SYSTEM_DLL_PREFIXES
    assert namespace["_WINDOWS_SYSTEM_DLLS"] == gate.WINDOWS_SYSTEM_DLLS


def test_redistributable_microsoft_dlls_still_pass(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path)
    for rel in (
        "WebView2Loader.dll",
        "engine/_internal/vcruntime140.dll",
        "engine/_internal/vcruntime140_1.dll",
        "engine/_internal/msvcp140.dll",
        "engine/_internal/MSVCP140_1.dll",
        "engine/_internal/VCOMP140.DLL",
        "engine/_internal/concrt140.dll",
        "engine/_internal/onnxruntime/capi/DirectML.dll",
    ):
        _write(tree / rel, build_minimal_pe(company_name="Microsoft Corporation"))
    report_file = tmp_path / "report.json"
    rc = gate.main([str(tree), "--platform", "windows", "--output", str(report_file)])
    assert rc == 0, report_file.read_text(encoding="utf-8")
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["forbidden_system_dlls"] == []


@pytest.mark.parametrize(
    ("platform_name", "relpath", "payload"),
    [
        ("linux", "usr/lib/LocalSR/engine/_internal/libOrbbecSDK.so", ELF_MAGIC),
        ("linux", "usr/lib/libOrbbecSDK.so", ELF_MAGIC),
        ("macos", "Contents/Resources/engine/_internal/libOrbbecSDK.1.9.dylib", MACHO_MAGIC),
    ],
)
def test_liborbbec_sdk_fails(
    tmp_path: Path, platform_name: str, relpath: str, payload: bytes
) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_linux_tree(tmp_path) if platform_name == "linux" else _clean_macos_tree(tmp_path)
    _write(tree / relpath, payload)
    report_file = tmp_path / "report.json"
    assert gate.main([str(tree), "--platform", platform_name, "--output", str(report_file)]) == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert not report["passed"]
    assert any("libOrbbecSDK" in item for item in report["unmatched"])


def test_renamed_dll_with_nvidia_pe_company_name_fails_vendor_check(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path)
    # Spoof an allowlisted PyTorch DLL filename with NVIDIA PE CompanyName.
    _write(
        tree / "engine/_internal/torch/lib/torch_cpu.dll",
        build_minimal_pe(company_name="NVIDIA Corporation"),
    )
    report_file = tmp_path / "report.json"
    assert gate.main([str(tree), "--platform", "windows", "--output", str(report_file)]) == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert not report["passed"]
    assert len(report["vendor_mismatches"]) == 1
    mismatch = report["vendor_mismatches"][0]
    assert "torch_cpu.dll" in mismatch["file"]
    assert mismatch["detected_vendor"] == "NVIDIA"
    assert mismatch["manifest_vendor"] != "NVIDIA"


def test_magic_detection_catches_extensionless_native_binary(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_linux_tree(tmp_path)
    _write(tree / "usr/lib/LocalSR/engine/_internal/hidden_tool", ELF_MAGIC)
    report_file = tmp_path / "report.json"
    assert gate.main([str(tree), "--platform", "linux", "--output", str(report_file)]) == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert any("hidden_tool" in item for item in report["unmatched"])


def test_unknown_licence_entry_fails_even_in_preview_mode(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    manifest = {
        "schema_version": 1,
        "entries": [
            {
                "id": "mystery-lib",
                "glob": "engine/_internal/mystery.dll",
                "platforms": ["windows"],
                "component": "Mystery",
                "licence": "UNKNOWN",
                "vendor": "Unknown",
                "basis": "Unverified",
                "notice": "none",
                "source": "none",
                "reviewed": "2026-12-20",
            }
        ],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    tree = tmp_path / "tree"
    _write(tree / "engine/_internal/mystery.dll", build_minimal_pe())

    report_file = tmp_path / "report.json"
    assert (
        gate.main(
            [
                str(tree),
                "--platform",
                "windows",
                "--manifest",
                str(manifest_path),
                "--preview",
                "--output",
                str(report_file),
            ]
        )
        == 1
    )
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert not report["passed"]
    assert any("mystery.dll" in item["file"] for item in report["unknown_licence"])


def test_overlapping_manifest_entries_fail_as_ambiguous(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    entry = {
        "platforms": ["linux"],
        "component": "Demo",
        "licence": "MIT",
        "vendor": "Demo",
        "basis": "MIT (https://example.invalid)",
        "notice": "none",
        "source": "none",
        "reviewed": "2026-12-20",
    }
    manifest = {
        "schema_version": 1,
        "entries": [
            {"id": "a", "glob": "engine/_internal/*.so", **entry},
            {"id": "b", "glob": "engine/_internal/lib*.so", **entry},
        ],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    tree = tmp_path / "tree"
    _write(tree / "engine/_internal/libdemo.so", ELF_MAGIC)

    assert gate.main([str(tree), "--platform", "linux", "--manifest", str(manifest_path)]) == 1


def test_previous_files_diff_reports_new_native_files(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path / "tree")
    prev = tmp_path / "previous.txt"
    prev.write_text(
        "# comment\nlocalsr-worker.exe\n_internal/python311.dll\n_internal/torch/lib/torch_cpu.dll\n",
        encoding="utf-8",
    )
    report_file = tmp_path / "report.json"
    # cudart64_13.dll is new and matches a vendor entry with review_on_new=true -> fails release, warns preview.
    rc_release = gate.main(
        [
            str(tree),
            "--platform",
            "windows",
            "--previous-files",
            str(prev),
            "--output",
            str(report_file),
        ]
    )
    rel = json.loads(report_file.read_text(encoding="utf-8"))
    assert any("avcodec-62.dll" in p for p in rel["new_native_files"])
    assert any("cudart64_13.dll" in p for p in rel["new_native_files"])
    assert rc_release == 1

    rc_preview = gate.main(
        [
            str(tree),
            "--platform",
            "windows",
            "--previous-files",
            str(prev),
            "--preview",
            "--output",
            str(report_file),
        ]
    )
    assert rc_preview == 0


def test_nvidia_verifier_catches_renamed_nvidia_pe_dll(tmp_path: Path) -> None:
    import verify_nvidia_redistributables as nvidia

    _write(
        tmp_path / "engine/_internal/torch/lib/renamed_secret.dll",
        build_minimal_pe(company_name="NVIDIA Corporation"),
    )
    report_file = tmp_path / "nv.json"
    rc = nvidia.main([str(tmp_path), "--output", str(report_file)])
    assert rc == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert any("renamed_secret.dll" in p for p in report["unknown"])


def test_workflows_and_release_scripts_wire_shipped_binaries_gate_without_pipes() -> None:
    win = (ROOT / ".github/workflows/windows-installers.yml").read_text(encoding="utf-8")
    linux = (ROOT / ".github/workflows/linux-appimages.yml").read_text(encoding="utf-8")
    mac_sh = (ROOT / "scripts/release_macos_beta.sh").read_text(encoding="utf-8")
    preview_py = (ROOT / "scripts/build_tauri_preview.py").read_text(encoding="utf-8")

    # No pipe after verify_nvidia_redistributables.py or verify_shipped_binaries.py.
    for name, content in (("windows", win), ("linux", linux)):
        assert "verify_shipped_binaries.py" in content, name
        for line in content.splitlines():
            if "verify_nvidia_redistributables.py" in line or "verify_shipped_binaries.py" in line:
                assert "|" not in line, f"piped gate in {name}: {line}"
                assert "--output" in line, f"missing --output in {name}: {line}"

    assert "verify_shipped_binaries.py" in mac_sh
    assert "--output" in mac_sh
    assert "verify_shipped_binaries.py" in preview_py

    # Valid YAML after edits, and B-tier Labs jobs wire the shipped-binaries gate too.
    win_doc = yaml.safe_load(win)
    linux_doc = yaml.safe_load(linux)
    assert isinstance(win_doc, dict)
    assert isinstance(linux_doc, dict)
    for job_name, doc in (("installer-labs", win_doc), ("appimage-labs", linux_doc)):
        job = doc["jobs"][job_name]
        steps_text = "\n".join(str(step.get("run", "")) for step in job.get("steps", []))
        assert "verify_shipped_binaries.py" in steps_text, job_name


def test_linux_dpkg_host_library_verification_fails_closed(tmp_path: Path, monkeypatch) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_linux_tree(tmp_path)
    # (Not WebKitGTK: the AppImages bundle a pinned upstream build of it, which no Ubuntu
    # package may own; tests/test_build_webkitgtk.py covers that rule.)
    _write(tree / "usr/lib/libsoup-3.0.so.0", ELF_MAGIC)

    # Without --verify-dpkg, usr/lib/ host libraries do not match the Ubuntu rule.
    assert gate.main([str(tree), "--platform", "linux"]) == 1

    # With --verify-dpkg and an allowed Ubuntu package owner, it passes.
    monkeypatch.setattr(
        gate,
        "dpkg_owner",
        lambda path: "libsoup-3.0-0" if path == "usr/lib/libsoup-3.0.so.0" else None,
    )
    assert gate.main([str(tree), "--platform", "linux", "--verify-dpkg"]) == 0

    # Adding an unowned library under usr/lib/ still fails even with --verify-dpkg.
    _write(tree / "usr/lib/libOrbbecSDK.so", ELF_MAGIC)
    assert gate.main([str(tree), "--platform", "linux", "--verify-dpkg"]) == 1


def test_real_manifest_passes_schema_validation_and_has_no_unapproved_unknowns() -> None:
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    entry_ids = {entry["id"] for entry in manifest["entries"]}
    assert "microsoft-nonredist-os-stubs" not in entry_ids
    assert "microsoft-ucrt-redist" not in entry_ids
    pending_ids = {
        entry["id"] for entry in manifest["entries"] if entry["licence"] == "PENDING-OWNER"
    }
    assert pending_ids == set()
    intel_omp = next(e for e in manifest["entries"] if e["id"] == "intel-openmp-runtime")
    assert intel_omp["vendor"] == "Intel"
    assert intel_omp["licence"] == "LicenseRef-Intel-Developer-Tools-EULA"
    assert "2.1.D" in intel_omp["basis"]
    assert (
        "prohibits reverse engineering, decompiling or disassembly of those Redistributables"
        in intel_omp["basis"]
    )
    assert (
        "https://www.intel.com/content/www/us/en/developer/articles/license/"
        "end-user-license-agreement.html"
    ) in intel_omp["basis"]
    assert (
        intel_omp["notice"]
        == "THIRD_PARTY_NOTICES.md#Intel OpenMP and oneMKL (PyTorch x86-64 builds)"
    )
    for xpu_id in (
        "intel-xpu-eula-runtime-linux",
        "intel-xpu-onemkl-linux",
        "intel-xpu-oneccl-linux",
        "intel-xpu-pti-linux",
        "intel-xpu-umf-linux",
        "intel-xpu-hwloc-linux",
    ):
        assert xpu_id in entry_ids, f"missing Intel XPU binaries.json entry: {xpu_id}"
        entry = next(e for e in manifest["entries"] if e["id"] == xpu_id)
        assert entry.get("review_on_new") is True
        assert entry["platforms"] == ["linux"]
        assert (
            entry["notice"]
            == "THIRD_PARTY_NOTICES.md#Intel XPU oneAPI runtime (Linux Intel XPU Labs edition)"
        )
    xpu_eula = next(e for e in manifest["entries"] if e["id"] == "intel-xpu-eula-runtime-linux")
    assert xpu_eula["vendor"] == "Intel"
    assert xpu_eula["licence"] == "LicenseRef-Intel-Developer-Tools-EULA"
    assert "2.1.D" in xpu_eula["basis"] and "7.3" in xpu_eula["basis"]
    xpu_mkl = next(e for e in manifest["entries"] if e["id"] == "intel-xpu-onemkl-linux")
    assert xpu_mkl["vendor"] == "Intel"
    assert xpu_mkl["licence"] == "LicenseRef-Intel-Simplified-Software-License"
    unknown_ids = [entry["id"] for entry in manifest["entries"] if entry["licence"] == "UNKNOWN"]
    assert unknown_ids == []


def _b64_sha256(data: bytes) -> str:
    import base64
    import hashlib

    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode(
        "ascii"
    )


def _linux_xpu_tree(tmp_path: Path) -> tuple[Path, dict[str, bytes]]:
    import hashlib

    tree = _clean_linux_tree(tmp_path)
    _write(tree / "usr/lib/LocalSR/engine/_internal/LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(
        tree / "usr/lib/LocalSR/engine/_internal/THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    _write(
        tree / "usr/lib/LocalSR/RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    # PyTorch XPU libs and GCC gfortran runtime inside torch/lib.
    for torch_lib in (
        "libtorch_xpu.so",
        "libc10_xpu.so",
        "libtorch-xpu-ops-sycltla.so",
        "libgfortran.so.5",
    ):
        _write(tree / "usr/lib/LocalSR/engine/_internal/torch/lib" / torch_lib, ELF_MAGIC)
    # Ubuntu ocl-icd OpenCL loader (BSD-2-Clause), NOT Intel's CPU OpenCL runtime.
    _write(tree / "usr/lib/LocalSR/engine/_internal/libOpenCL.so.1", ELF_MAGIC)

    xpu_files_by_dist: dict[str, list[str]] = {
        "intel-sycl-rt": ["libsycl.so.9"],
        "intel-cmplr-lib-ur": [
            "libur_loader.so.0",
            "libur_adapter_level_zero.so.0",
            "libur_adapter_level_zero_v2.so.0",
            "libur_adapter_opencl.so.0",
        ],
        "intel-cmplr-lib-rt": ["libimf.so", "libintlc.so.5", "libirng.so", "libsvml.so"],
        "mkl": [
            "libmkl_core.so.3",
            "libmkl_intel_lp64.so.3",
            "libmkl_gnu_thread.so.3",
            "libmkl_def.so.3",
            "libmkl_mc3.so.3",
            "libmkl_avx2.so.3",
            "libmkl_avx512.so.3",
            "libmkl_avx10.so.3",
            "libmkl_vml_def.so.3",
            "libmkl_vml_mc3.so.3",
            "libmkl_vml_avx2.so.3",
            "libmkl_vml_avx512.so.3",
            "libmkl_vml_avx10.so.3",
            "libmkl_vml_cmpt.so.3",
        ],
        "onemkl-sycl-blas": ["libmkl_sycl_blas.so.6"],
        "onemkl-sycl-dft": ["libmkl_sycl_dft.so.6"],
        "onemkl-sycl-lapack": ["libmkl_sycl_lapack.so.6"],
        "oneccl": ["libccl.so.2"],
        "intel-pti": ["libpti_view.so.1"],
        "umf": ["libumf.so.1"],
        "tcmlib": ["libhwloc.so.15"],
    }
    internal = tree / "usr/lib/LocalSR/engine/_internal"
    payloads: dict[str, bytes] = {}
    file_hashes: dict[str, dict[str, str]] = {}
    for dist_name, filenames in xpu_files_by_dist.items():
        record_lines: list[str] = []
        for filename in filenames:
            content = ELF_MAGIC + f":{dist_name}:{filename}".encode()
            _write(internal / filename, content)
            payloads[filename] = content
            rec_path = f"../../../lib/{filename}"
            file_hashes[filename] = {
                "sha256": hashlib.sha256(content).hexdigest(),
                "distribution": dist_name,
                "record_path": rec_path,
            }
            record_lines.append(f"{rec_path},{_b64_sha256(content)},{len(content)}\n")
        dist_dir = internal / f"{dist_name.replace('-', '_')}-2026.1.0.dist-info"
        _write(dist_dir / "RECORD", "".join(record_lines).encode("utf-8"))

    manifest = {
        "schema_version": 1,
        "torch_version": "2.15.0+xpu",
        "distributions": {dist: "2026.1.0" for dist in xpu_files_by_dist},
        "libraries": sorted(payloads),
        "data_files": [],
        "file_hashes": dict(sorted(file_hashes.items())),
    }
    _write(
        internal / "localsr/xpu-runtime.json",
        (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
    )
    return tree, payloads


def test_linux_intel_xpu_runtime_passes_with_byte_identical_record_hashes_and_notices(
    tmp_path: Path,
) -> None:
    import verify_shipped_binaries as gate

    tree, _ = _linux_xpu_tree(tmp_path)
    report_file = tmp_path / "xpu-release.json"
    rc = gate.main(
        [
            str(tree),
            "--platform",
            "linux",
            "--check-notices",
            "--output",
            str(report_file),
        ]
    )
    assert rc == 0, report_file.read_text(encoding="utf-8")
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["unmatched"] == []
    assert report["vendor_mismatches"] == []
    assert report["missing_notices"] == []
    assert report["byte_identity_mismatches"] == []


def test_linux_intel_xpu_byte_identity_gate_fails_on_modified_file_or_record_mismatch(
    tmp_path: Path,
) -> None:
    import hashlib

    import verify_shipped_binaries as gate

    tree, payloads = _linux_xpu_tree(tmp_path / "case-patchelf")
    internal = tree / "usr/lib/LocalSR/engine/_internal"
    # Simulate patchelf modifying libsycl.so.9 in the AppImage.
    _write(internal / "libsycl.so.9", payloads["libsycl.so.9"] + b"\x00RPATH")
    report_file = tmp_path / "patchelf.json"
    rc = gate.main([str(tree), "--platform", "linux", "--output", str(report_file)])
    assert rc == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert any("libsycl.so.9" in item["file"] for item in report["byte_identity_mismatches"])

    # Even if xpu-runtime.json is rewritten to match the modified file, dist-info/RECORD catches it.
    manifest_path = internal / "localsr/xpu-runtime.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["file_hashes"]["libsycl.so.9"]["sha256"] = hashlib.sha256(
        (internal / "libsycl.so.9").read_bytes()
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    report_record = tmp_path / "record-mismatch.json"
    rc2 = gate.main([str(tree), "--platform", "linux", "--output", str(report_record)])
    assert rc2 == 1
    rep2 = json.loads(report_record.read_text(encoding="utf-8"))
    assert rep2["passed"] is False
    assert any("libsycl.so.9" in item["file"] for item in rep2["byte_identity_mismatches"])

    # Removing xpu-runtime.json while Intel XPU libs remain must also fail.
    tree2, _ = _linux_xpu_tree(tmp_path / "case-no-manifest")
    (tree2 / "usr/lib/LocalSR/engine/_internal/localsr/xpu-runtime.json").unlink()
    report_missing = tmp_path / "no-manifest.json"
    assert gate.main([str(tree2), "--platform", "linux", "--output", str(report_missing)]) == 1
    rep3 = json.loads(report_missing.read_text(encoding="utf-8"))
    assert rep3["byte_identity_mismatches"]


def test_linux_unlisted_intel_xpu_files_fail_in_release_and_preview(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    tree, _ = _linux_xpu_tree(tmp_path)
    internal = tree / "usr/lib/LocalSR/engine/_internal"
    forbidden = (
        "icx-lto.so",
        "libarcher.so",
        "libintelocl.so.2026.21.7.0",
        "libcommon_clang.so.2026.21.7.0",
        "libsycl-jit.so.22.1",
        "libccl.so.1",
        "libtcm.so.1",
    )
    for name in forbidden:
        _write(internal / name, ELF_MAGIC)
    for mode_args, label in (([], "release"), (["--preview"], "preview")):
        report_file = tmp_path / f"unlisted-{label}.json"
        rc = gate.main([str(tree), "--platform", "linux", *mode_args, "--output", str(report_file)])
        assert rc == 1
        report = json.loads(report_file.read_text(encoding="utf-8"))
        for name in forbidden:
            assert any(name in item for item in report["unmatched"]), (label, name)


def test_linux_appimage_labs_job_wires_shipped_binaries_and_runtime_pin_gates() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/linux-appimages.yml").read_text(encoding="utf-8")
    )
    labs_job = workflow["jobs"]["appimage-labs"]
    assert labs_job.get("continue-on-error") is True
    labs_run = "\n".join(str(step.get("run", "")) for step in labs_job["steps"])
    assert "packaging/linux/appimage-runtime.json" in labs_run
    assert "verify_shipped_binaries.py" in labs_run
    assert "--check-notices" in labs_run
    assert "--verify-dpkg" in labs_run
    assert "verify_nvidia_redistributables.py /mnt/lsr/extract/squashfs-root --output" in labs_run


@pytest.mark.parametrize("platform", ["linux", "windows"])
def test_cuda_candidate_only_allows_application_cubin_and_cuda_ep(tmp_path, platform):
    import verify_shipped_binaries as gate

    internal = tmp_path / "engine/_internal"
    aot = internal / "localsr/video_models/flashvsr/torch_flashvsr/aot"
    _write(aot / "sm89-bf16-d128-tail0.cubin", ELF_MAGIC)
    providers = internal / "onnxruntime/capi"
    if platform == "windows":
        _write(
            providers / "onnxruntime_providers_cuda.dll",
            build_minimal_pe(company_name="Microsoft Corporation"),
        )
    else:
        _write(providers / "libonnxruntime_providers_cuda.so", ELF_MAGIC)
    manifest = gate.load_manifest(MANIFEST_PATH)
    report = gate.verify_trees([tmp_path], platform_name=platform, manifest=manifest)
    assert report["passed"], report

    # Neither the NVIDIA toolkit compiler nor the unused TensorRT EP is in scope.
    _write(aot / ("ptxas.exe" if platform == "windows" else "ptxas"), ELF_MAGIC)
    _write(
        providers
        / (
            "onnxruntime_providers_tensorrt.dll"
            if platform == "windows"
            else "libonnxruntime_providers_tensorrt.so"
        ),
        ELF_MAGIC,
    )
    report = gate.verify_trees([tmp_path], platform_name=platform, manifest=manifest)
    assert not report["passed"]
    assert len(report["unmatched"]) == 2


def test_gate_reports_every_unmatched_native_file(tmp_path: Path, capsys) -> None:
    import verify_shipped_binaries as gate

    names = [f"unreviewed-{index:03}.so" for index in range(186)]
    for name in names:
        _write(tmp_path / name, ELF_MAGIC)
    assert (
        gate.main([str(tmp_path), "--platform", "linux", "--output", str(tmp_path / "report.json")])
        == 1
    )
    diagnostic = capsys.readouterr().err
    assert "unmatched native files (186):" in diagnostic
    assert all(f"    - {name}\n" in diagnostic for name in names)


def test_linux_appimage_rc2_native_groups(tmp_path: Path, monkeypatch) -> None:
    import verify_shipped_binaries as gate

    host_groups = {
        "libgtk-3-0": [
            f"usr/lib/im-{module}.so"
            for module in (
                "am-et",
                "broadway",
                "cedilla",
                "cyrillic-translit",
                "inuktitut",
                "ipa",
                "multipress",
                "thai",
                "ti-er",
                "ti-et",
                "viqr",
                "wayland",
                "waylandgtk",
                "xim",
            )
        ]
        + [f"usr/lib/libprintbackend-{backend}.so" for backend in ("cups", "file", "lpr", "test")],
        "libgdk-pixbuf-2.0-0": [
            f"usr/lib/libpixbufloader-{loader}.so"
            for loader in (
                "ani",
                "bmp",
                "gif",
                "icns",
                "ico",
                "pnm",
                "qtif",
                "tga",
                "xbm",
                "xpm",
            )
        ],
        "librsvg2-common": ["usr/lib/libpixbufloader-svg.so"],
        "libpulse0": ["usr/lib/libpulsecommon-15.99.so"],
        "libdeflate0": ["engine/_internal/libdeflate.so.0"],
        "libquadmath0": ["engine/_internal/libquadmath.so.0"],
        "libibverbs1": ["engine/_internal/libibverbs.so.1"],
        "ibverbs-providers": ["engine/_internal/libmlx5.so.1"],
    }
    # The GTK plugin also retains the original module paths and links the
    # flat names to them. Both paths must resolve to the same reviewed entry.
    host_groups["libgtk-3-0"] += [
        "usr/lib/gtk-3.0/3.0.0/immodules/im-am-et.so",
        "usr/lib/gtk-3.0/3.0.0/printbackends/libprintbackend-cups.so",
    ]
    host_groups["libgdk-pixbuf-2.0-0"].append(
        "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-ani.so"
    )
    host_groups["librsvg2-common"].append(
        "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-svg.so"
    )
    wheel_libraries = [
        "usr/lib/libjpeg.d33e0c76.so.8",
        "usr/lib/libpng16.86585de4.so.16",
        "usr/lib/libsharpyuv.cfcb7faf.so.0",
        "usr/lib/libwebp.d0e018c7.so.7",
        "usr/lib/libz.def23b81.so.1",
        # The ROCm wheel uses different auditwheel hashes.
        "usr/lib/libjpeg.5980e1e3.so.8",
        "usr/lib/libpng16.1c0b398e.so.16",
        "usr/lib/libsharpyuv.5a6b5d87.so.0",
        "usr/lib/libwebp.4fcc8f97.so.7",
        "usr/lib/libz.b9a71669.so.1",
    ]
    other_libraries = [
        "AppRun.wrapped",
        "engine/_internal/PIL/_imagingmorph.cpython-311-x86_64-linux-gnu.so",
        "engine/_internal/rawpy/libraw_r.so",
        "engine/_internal/onnxruntime/capi/libonnxruntime.so.1.31.1",
        "engine/_internal/onnxruntime_ep_openvino/libhwloc.so.15",
        "engine/_internal/onnxruntime_ep_openvino/libonnxruntime_providers_openvino_plugin.so.1",
        "engine/_internal/onnxruntime_ep_openvino/libonnxruntime_providers_openvino_plugin.so.1.8.1",
        "engine/_internal/onnxruntime_ep_openvino/libopenvino_ir_frontend.so.2641",
        "engine/_internal/onnxruntime_ep_openvino/libtbbbind_2_5.so.3",
        "engine/_internal/onnxruntime_ep_openvino/libtbbmalloc.so.2",
        "engine/_internal/onnxruntime_ep_openvino/libtbbmalloc_proxy.so.2",
    ]
    owners = {}
    for package, paths in host_groups.items():
        for path in paths:
            owners[path] = package
            _write(tmp_path / path, ELF_MAGIC)
        _write(tmp_path / f"engine/_internal/ubuntu-notices/{package}/copyright", b"package notice")
    for name in wheel_libraries + other_libraries:
        _write(tmp_path / name, ELF_MAGIC)
    _write(
        tmp_path / "engine/_internal/THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    _write(tmp_path / "engine/_internal/onnxruntime/ThirdPartyNotices.txt", b"ONNX Runtime notice")
    _write(
        tmp_path / "engine/_internal/onnxruntime_ep_openvino/third-party-programs.txt",
        b"OpenVINO notice",
    )
    _write(
        tmp_path / "engine/_internal/pillow-13.0.0.dist-info/licenses/LICENSE",
        b"Pillow wheel licence",
    )
    # Even if dpkg happened to know a matching basename, the explicit codec
    # entries must not also match the generic Ubuntu host-library rule.
    owners.update(dict.fromkeys(wheel_libraries, "libjpeg8"))
    monkeypatch.setattr(gate, "dpkg_owner", owners.get)
    manifest = gate.load_manifest(MANIFEST_PATH)
    report = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=manifest,
        verify_dpkg=True,
        check_notices=True,
        repo_root=tmp_path,
    )
    assert report["passed"], report
    assert report["native_files_checked"] == len(owners) + len(other_libraries)

    # A reviewed flat module cannot fall back to the generic host rule if
    # its actual package is wrong, and unknown wheel codecs remain unmatched.
    owners["usr/lib/libpixbufloader-ani.so"] = "unreviewed-package"
    unknown = "usr/lib/libnewcodec.01234567.so.1"
    unknown_loader = "usr/lib/libpixbufloader-unreviewed.so"
    _write(tmp_path / unknown, ELF_MAGIC)
    _write(tmp_path / unknown_loader, ELF_MAGIC)
    owners[unknown_loader] = "libgdk-pixbuf-2.0-0"
    report = gate.verify_trees(
        [tmp_path], platform_name="linux", manifest=manifest, verify_dpkg=True
    )
    assert sorted(report["unmatched"]) == sorted(
        [unknown, unknown_loader, "usr/lib/libpixbufloader-ani.so"]
    )
    assert not report["passed"]

    owners["usr/lib/libpixbufloader-ani.so"] = "libgdk-pixbuf-2.0-0"
    (tmp_path / unknown).unlink()
    (tmp_path / unknown_loader).unlink()
    (tmp_path / "engine/_internal/ubuntu-notices/libpulse0/copyright").unlink()
    report = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=manifest,
        verify_dpkg=True,
        check_notices=True,
        repo_root=tmp_path,
    )
    assert not report["passed"]
    assert report["missing_notices"] == [
        {
            "entry": "linux-pulse-common",
            "notice": "engine/_internal/ubuntu-notices/libpulse0/copyright",
        }
    ]


@pytest.mark.parametrize(
    ("name", "actual_path", "package"),
    [
        ("im-am-et.so", "gtk-3.0/3.0.0/immodules/im-am-et.so", "libgtk-3-0"),
        (
            "libprintbackend-file.so",
            "gtk-3.0/3.0.0/printbackends/libprintbackend-file.so",
            "libgtk-3-0",
        ),
        (
            "libpixbufloader-svg.so",
            "gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-svg.so",
            "librsvg2-common",
        ),
        ("libpulsecommon-15.99.so", "pulseaudio/libpulsecommon-15.99.so", "libpulse0"),
    ],
)
def test_linuxdeploy_flattened_module_dpkg_owner(name, actual_path, package, monkeypatch):
    import verify_shipped_binaries as gate

    actual = f"/usr/lib/x86_64-linux-gnu/{actual_path}"

    def fake_run(command, **kwargs):
        if command == ["dpkg", "-S", actual]:
            return gate.subprocess.CompletedProcess(command, 0, f"{package}:amd64: {actual}\n", "")
        return gate.subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.dpkg_owner(f"usr/lib/{name}") == package


def test_linux_worker_spec_stages_matching_package_notices(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    # Simulate the installed Ubuntu docs, including libquadmath0's symlink to
    # gcc-<version>-base (the actual source file must be copied).
    manifest = gate.load_manifest(MANIFEST_PATH)
    packages = {
        entry["require_dpkg_owner"]
        for entry in manifest["entries"]
        if isinstance(entry.get("require_dpkg_owner"), str)
    }
    for package in packages - {"libquadmath0"}:
        _write(tmp_path / "usr/share/doc" / package / "copyright", b"package notice")
    _write(tmp_path / "usr/share/doc/gcc-12-base/copyright", b"GCC package notice")
    (tmp_path / "usr/share/doc/libquadmath0").symlink_to("gcc-12-base", target_is_directory=True)
    for licence in ("LGPL-2", "LGPL-2.1"):
        _write(tmp_path / "usr/share/common-licenses" / licence, b"LGPL text")

    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    start = spec_text.index(
        'if sys.platform == "linux":', spec_text.index("# These Ubuntu native libraries")
    )
    end = spec_text.index("# CUDA 13 Linux wheels", start)
    namespace = {
        "Path": lambda path: tmp_path / path.lstrip("/"),
        "sys": SimpleNamespace(platform="linux"),
        "datas": [],
    }
    exec(spec_text[start:end], namespace)
    staged = {f"{dest}/{Path(source).name}": Path(source) for source, dest in namespace["datas"]}
    for package in packages:
        assert staged[f"ubuntu-notices/{package}/copyright"].is_file()
    assert staged["ubuntu-notices/libquadmath0/copyright"].read_bytes() == b"GCC package notice"
    assert staged["ubuntu-notices/LGPL-2"].is_file()
    assert staged["ubuntu-notices/LGPL-2.1"].is_file()


def test_linux_accelerator_wheel_native_payloads(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    for name in (
        "engine/_internal/torch/lib/hipblaslt/library/Kernels.so-000-gfx1100.hsaco",
        "engine/_internal/torch/lib/hipblaslt/library/hipblasltTransform.hsaco",
        "engine/_internal/torch/lib/rocblas/library/Kernels.so-000-gfx1030.hsaco",
        "engine/_internal/torch/lib/rocblas/library/TensileLibrary_Type_ZZ_Contraction_l_Alik_Bljk_Cijk_Dijk_fallback_gfx1100.hsaco",
        "engine/_internal/torch/lib/hipsparselt/library/Kernels.so-000-gfx942.hsaco",
        "engine/_internal/torch/lib/hipsparselt/library/hipblasltTransform.hsaco",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_engines_tensor_ir.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_ext.so.9",
    ):
        _write(tmp_path / name, ELF_MAGIC)
    _write(
        tmp_path
        / "engine/_internal/torch/lib/rocblas/library/TensileLibrary_Type_ZZ_Contraction_l_Alik_Bljk_Cijk_Dijk_gfx950.co",
        b"CCOB\x03\x00\x01\x00",
    )
    _write(
        tmp_path
        / "engine/_internal/torch/lib/aotriton.images/amd-gfx110x/flash/attn_fwd/FONLY__＊bf16@16_128_F_F_0_0___gfx110x.aks2",
        b"AKS2\x00\x00\x00\x00",
    )
    _write(
        tmp_path / "engine/_internal/THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    _write(
        tmp_path / "engine/_internal/nvidia_cudnn_cu13-9.26.0.51.dist-info/licenses/License.txt",
        b"cuDNN runtime license",
    )
    manifest = gate.load_manifest(MANIFEST_PATH)
    report = gate.verify_trees(
        [tmp_path], platform_name="linux", manifest=manifest, check_notices=True, repo_root=tmp_path
    )
    assert report["passed"], report
    assert report["native_files_checked"] == 10


def test_unreviewed_amdgpu_device_code_fails_closed(tmp_path: Path) -> None:
    import verify_shipped_binaries as gate

    _write(tmp_path / "unreviewed.co", b"CCOB\x03\x00\x01\x00")
    _write(tmp_path / "unreviewed.aks2", b"AKS2\x00\x00\x00\x00")
    _write(tmp_path / "unreviewed.hsaco", ELF_MAGIC)
    report = gate.verify_trees(
        [tmp_path], platform_name="linux", manifest=gate.load_manifest(MANIFEST_PATH)
    )
    assert not report["passed"]
    assert sorted(report["unmatched"]) == ["unreviewed.aks2", "unreviewed.co", "unreviewed.hsaco"]


def test_linux_gstreamer_scanner_and_cuda_rdma_libnl_entries(tmp_path: Path, monkeypatch) -> None:
    import verify_shipped_binaries as gate

    host_groups = {
        "libgstreamer1.0-0": ["usr/lib/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner"],
        "libnl-3-200": ["engine/_internal/libnl-3.so.200"],
        "libnl-route-3-200": ["engine/_internal/libnl-route-3.so.200"],
        "librdmacm1": ["engine/_internal/librdmacm.so.1"],
    }
    owners: dict[str, str] = {}
    for package, paths in host_groups.items():
        for rel in paths:
            owners[rel] = package
            _write(tmp_path / rel, ELF_MAGIC)
        _write(tmp_path / f"engine/_internal/ubuntu-notices/{package}/copyright", b"package notice")

    monkeypatch.setattr(gate, "dpkg_owner", owners.get)
    manifest = gate.load_manifest(MANIFEST_PATH)
    report = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=manifest,
        verify_dpkg=True,
        check_notices=True,
        repo_root=tmp_path,
    )
    assert report["passed"], report
    assert report["native_files_checked"] == 4

    # gst-ptp-helper must remain excluded and fail closed if ever bundled.
    ptp_rel = "usr/lib/gstreamer1.0/gstreamer-1.0/gst-ptp-helper"
    _write(tmp_path / ptp_rel, ELF_MAGIC)
    owners[ptp_rel] = "libgstreamer1.0-0"
    ptp_report = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=manifest,
        verify_dpkg=True,
        check_notices=True,
        repo_root=tmp_path,
    )
    assert not ptp_report["passed"]
    assert ptp_report["unmatched"] == [ptp_rel]
    (tmp_path / ptp_rel).unlink()
    del owners[ptp_rel]

    # Wrong package owner must fail closed.
    owners["engine/_internal/librdmacm.so.1"] = "unreviewed-package"
    wrong_owner = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=manifest,
        verify_dpkg=True,
        check_notices=True,
        repo_root=tmp_path,
    )
    assert not wrong_owner["passed"]
    assert wrong_owner["unmatched"] == ["engine/_internal/librdmacm.so.1"]
    owners["engine/_internal/librdmacm.so.1"] = "librdmacm1"

    # Missing Ubuntu copyright notice must fail closed.
    (tmp_path / "engine/_internal/ubuntu-notices/libnl-3-200/copyright").unlink()
    missing_notice = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=manifest,
        verify_dpkg=True,
        check_notices=True,
        repo_root=tmp_path,
    )
    assert not missing_notice["passed"]
    assert missing_notice["missing_notices"] == [
        {
            "entry": "linux-libnl-3",
            "notice": "engine/_internal/ubuntu-notices/libnl-3-200/copyright",
        }
    ]


@pytest.mark.parametrize(
    ("canonical_path", "host_path", "package"),
    [
        (
            "usr/lib/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner",
            "/usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner",
            "libgstreamer1.0-0",
        ),
        (
            "engine/_internal/libnl-3.so.200",
            "/lib/x86_64-linux-gnu/libnl-3.so.200",
            "libnl-3-200",
        ),
        (
            "engine/_internal/libnl-route-3.so.200",
            "/usr/lib/x86_64-linux-gnu/libnl-route-3.so.200",
            "libnl-route-3-200",
        ),
        (
            "engine/_internal/librdmacm.so.1",
            "/usr/lib/x86_64-linux-gnu/librdmacm.so.1",
            "librdmacm1",
        ),
    ],
)
def test_linux_dpkg_owner_resolves_gstreamer_scanner_and_cuda_rdma_libs(
    canonical_path: str, host_path: str, package: str, monkeypatch
) -> None:
    import verify_shipped_binaries as gate

    def fake_run(command, **kwargs):
        if command == ["dpkg", "-S", host_path]:
            return gate.subprocess.CompletedProcess(
                command, 0, f"{package}:amd64: {host_path}\n", ""
            )
        return gate.subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.dpkg_owner(canonical_path) == package


def test_linux_xpu_libopencl_dist_info_parent_record_distinguishes_ocl_icd_from_intel(
    tmp_path: Path,
) -> None:
    import verify_shipped_binaries as gate

    tree, _ = _linux_xpu_tree(tmp_path)
    internal = tree / "usr/lib/LocalSR/engine/_internal"
    intel_opencl_bytes = ELF_MAGIC + b":intel-opencl-rt:libOpenCL.so.1"
    ubuntu_ocl_icd_bytes = ELF_MAGIC + b":ubuntu-ocl-icd:libOpenCL.so.1"

    # copy_metadata("torch", recursive=True) on Linux XPU copies intel_opencl_rt's
    # dist-info/RECORD, whose data/lib/libOpenCL.so.1 entry is recorded relative to
    # site-packages as "../../libOpenCL.so.1".
    _write(
        internal / "intel_opencl_rt-2026.1.2.dist-info/RECORD",
        (
            f"../../libOpenCL.so.1,{_b64_sha256(intel_opencl_bytes)},{len(intel_opencl_bytes)}\n"
        ).encode("utf-8"),
    )

    # Case 1: tauri_worker.spec swapped in Ubuntu's BSD-2-Clause ocl-icd libOpenCL.so.1.
    # Its bytes do not match intel_opencl_rt's RECORD, so it must pass under ocl-icd-opencl.
    _write(internal / "libOpenCL.so.1", ubuntu_ocl_icd_bytes)
    report_ubuntu = gate.verify_trees(
        [tree],
        platform_name="linux",
        manifest=gate.load_manifest(MANIFEST_PATH),
        check_notices=True,
    )
    assert report_ubuntu["passed"], report_ubuntu
    assert report_ubuntu["vendor_mismatches"] == []

    # Case 2: If Intel's intel_opencl_rt libOpenCL.so.1 bytes ever slip into the bundle,
    # the gate must still detect Intel provenance and fail closed against ocl-icd-opencl.
    _write(internal / "libOpenCL.so.1", intel_opencl_bytes)
    report_intel = gate.verify_trees(
        [tree],
        platform_name="linux",
        manifest=gate.load_manifest(MANIFEST_PATH),
        check_notices=True,
    )
    assert not report_intel["passed"]
    assert report_intel["vendor_mismatches"] == [
        {
            "file": "engine/_internal/libOpenCL.so.1",
            "entry": "ocl-icd-opencl",
            "detected_vendor": "Intel",
            "manifest_vendor": "ocl-icd",
            "evidence": "dist-info=intel_opencl_rt",
        }
    ]


def test_linux_gstreamer_allowlist_matches_manifest_and_rejects_tauriasset(
    tmp_path: Path,
) -> None:
    import build_tauri_preview as build
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    gst_entry = next(
        entry
        for entry in manifest["entries"]
        if entry["id"] == "linux-gstreamer-allowlisted-plugins"
    )
    prefix = "usr/lib/gstreamer-1.0/libgst{"
    suffix = "}.so"
    assert gst_entry["glob"].startswith(prefix) and gst_entry["glob"].endswith(suffix)
    manifest_plugins = frozenset(gst_entry["glob"][len(prefix) : -len(suffix)].split(","))
    assert manifest_plugins == build.LINUX_GSTREAMER_PLUGIN_ALLOWLIST
    assert "tauriasset" not in manifest_plugins

    # Unpruned .deb tree containing Tauri's libgsttauriasset.so must fail closed.
    deb_tree = _clean_linux_tree(tmp_path / "deb")
    deb_plugin = _write(deb_tree / "usr/lib/LocalSR/gstreamer-1.0/libgsttauriasset.so", ELF_MAGIC)
    deb_before = gate.verify_trees([deb_tree], platform_name="linux", manifest=manifest)
    assert not deb_before["passed"]
    assert deb_before["unmatched"] == ["usr/lib/LocalSR/gstreamer-1.0/libgsttauriasset.so"]

    # Unpruned AppImage tree containing libgsttauriasset.so must also fail closed.
    app_tree = _clean_linux_tree(tmp_path / "appimage")
    app_plugin = _write(app_tree / "usr/lib/gstreamer-1.0/libgsttauriasset.so", ELF_MAGIC)
    app_before = gate.verify_trees([app_tree], platform_name="linux", manifest=manifest)
    assert not app_before["passed"]
    assert app_before["unmatched"] == ["usr/lib/gstreamer-1.0/libgsttauriasset.so"]

    # Pruning both trees with the shared allowlist removes libgsttauriasset.so and passes the gate.
    assert build.prune_patent_encumbered_media(deb_tree) == [deb_plugin]
    assert build.prune_patent_encumbered_media(app_tree) == [app_plugin]
    assert gate.verify_trees([deb_tree], platform_name="linux", manifest=manifest)["passed"]
    assert gate.verify_trees([app_tree], platform_name="linux", manifest=manifest)["passed"]


def test_l7_macos_x86_64_libiomp5_rawpy_and_ort_pass_with_notices_and_fail_when_missing(
    tmp_path: Path,
) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_macos_tree(tmp_path / "intel-mac")
    _write(tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(tree / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    _write(
        tree / "Contents/Resources/RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    _write(
        tree / "Contents/Resources/engine/_internal/torch/lib/libiomp5.dylib",
        MACHO_MAGIC,
    )
    _write(
        tree / "Contents/Resources/engine/_internal/functorch/.dylibs/libiomp5.dylib",
        MACHO_MAGIC,
    )
    _write(
        tree / "Contents/Resources/engine/_internal/onnxruntime/capi/libonnxruntime.1.23.2.dylib",
        MACHO_MAGIC,
    )
    _write(
        tree / "Contents/Resources/engine/_internal/onnxruntime/ThirdPartyNotices.txt",
        b"ONNX Runtime ThirdPartyNotices\n",
    )
    _write(
        tree / "Contents/Resources/engine/_internal/rawpy/.dylibs/libraw_r.23.0.0.dylib",
        MACHO_MAGIC,
    )

    ok_report = tmp_path / "ok.json"
    rc = gate.main(
        [str(tree), "--platform", "macos", "--check-notices", "--output", str(ok_report)]
    )
    assert rc == 0, ok_report.read_text(encoding="utf-8")
    parsed = json.loads(ok_report.read_text(encoding="utf-8"))
    assert parsed["passed"] is True
    assert parsed["matched_entries"]["intel-openmp-runtime-macos"] == 2
    assert parsed["missing_notices"] == []

    # Removing Intel Mac notice content from THIRD_PARTY_NOTICES.md must fail closed even
    # when the section heading is still present.
    stripped = (
        (ROOT / "THIRD_PARTY_NOTICES.md")
        .read_text(encoding="utf-8")
        .replace("libiomp5.dylib", "removed-openmp")
    )
    (tree / "THIRD_PARTY_NOTICES.md").write_text(stripped, encoding="utf-8")
    bad_report = tmp_path / "bad.json"
    rc_bad = gate.main(
        [str(tree), "--platform", "macos", "--check-notices", "--output", str(bad_report)]
    )
    assert rc_bad == 1
    bad_parsed = json.loads(bad_report.read_text(encoding="utf-8"))
    assert not bad_parsed["passed"]
    assert bad_parsed["missing_notices"]


def test_intel_mac_torchvision_dylibs_pass_the_gate(tmp_path: Path) -> None:
    """torchvision 0.17.2's x86_64 wheel (the Intel Mac lock) ships these in `.dylibs`;
    PyInstaller puts them next to the worker. GitHub's Intel Mac runner found libz 1.2.13."""
    import verify_shipped_binaries as gate

    tree = _clean_macos_tree(tmp_path / "intel-mac")
    internal = tree / "Contents/Resources/engine/_internal"
    for name in ("libz.1.2.13.dylib", "libpng16.16.dylib", "libjpeg.8.2.2.dylib"):
        _write(internal / name, MACHO_MAGIC)
    report = tmp_path / "report.json"
    rc = gate.main([str(tree), "--platform", "macos", "--output", str(report)])
    parsed = json.loads(report.read_text(encoding="utf-8"))
    assert rc == 0, parsed["unmatched"]
    assert parsed["matched_entries"]["zlib"] == 1


def test_windows_vcruntime140_threads_passes_release_and_preview_without_loosening(
    tmp_path: Path,
) -> None:
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path / "tree")
    _write(tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(tree / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    _write(
        tree / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    _write(
        tree / "engine/_internal/VCRUNTIME140_THREADS.dll",
        build_minimal_pe(company_name="Microsoft Corporation"),
    )
    committed_prev = gate.load_previous_files(ROOT / "packaging/windows/previous-engine-files.txt")
    prev_files = committed_prev - {"engine/_internal/VCRUNTIME140_THREADS.dll"}
    manifest = gate.load_manifest(MANIFEST_PATH)

    # Must pass both --preview and release mode (both before and after recording in previous-engine-files.txt).
    for preview_mode in (True, False):
        report = gate.verify_trees(
            [tree],
            platform_name="windows",
            manifest=manifest,
            preview=preview_mode,
            previous_files=prev_files,
            check_notices=True,
        )
        assert report["passed"], (preview_mode, report)
        assert report["unmatched"] == []
        assert report["vendor_mismatches"] == []
        assert report["new_review_required"] == []
        assert report["warnings"] == []
        assert "engine/_internal/VCRUNTIME140_THREADS.dll" in report["new_native_files"]

    assert gate.verify_trees(
        [tree],
        platform_name="windows",
        manifest=manifest,
        preview=False,
        previous_files=committed_prev,
        check_notices=True,
    )["passed"]

    # Other unreviewed new DLLs matching microsoft-vcpp-redist must still require review in release mode.
    _write(
        tree / "engine/_internal/onnx.libs/msvcp140-new9999.dll",
        build_minimal_pe(company_name="Microsoft Corporation"),
    )
    rel_new = gate.verify_trees(
        [tree],
        platform_name="windows",
        manifest=manifest,
        preview=False,
        previous_files=prev_files,
        check_notices=True,
    )
    assert not rel_new["passed"]
    assert any("msvcp140-new9999.dll" in item["file"] for item in rel_new["new_review_required"])
    (tree / "engine/_internal/onnx.libs/msvcp140-new9999.dll").unlink()

    # Unknown Microsoft VC++ DLLs must still fail closed as unmatched.
    _write(
        tree / "engine/_internal/VCRUNTIME140_UNKNOWN.dll",
        build_minimal_pe(company_name="Microsoft Corporation"),
    )
    unknown_rep = gate.verify_trees([tree], platform_name="windows", manifest=manifest)
    assert not unknown_rep["passed"]
    assert unknown_rep["unmatched"] == ["engine/_internal/VCRUNTIME140_UNKNOWN.dll"]

    # reviewed_new_files must reject wildcard patterns so it cannot loosen review_on_new.
    bad_manifest = json.loads(json.dumps(manifest))
    vcpp = next(e for e in bad_manifest["entries"] if e["id"] == "microsoft-vcpp-redist")
    vcpp["reviewed_new_files"] = ["engine/_internal/VCRUNTIME*.dll"]
    assert any("reviewed_new_files" in err for err in gate.validate_manifest(bad_manifest))


@pytest.mark.parametrize(
    ("platform_name", "builder", "prefix", "ext", "payload"),
    [
        (
            "windows",
            _clean_windows_tree,
            "engine/_internal/torchvision",
            ".pyd",
            build_minimal_pe(),
        ),
        (
            "linux",
            _clean_linux_tree,
            "usr/lib/LocalSR/engine/_internal/torchvision",
            ".so",
            ELF_MAGIC,
        ),
        (
            "macos",
            _clean_macos_tree,
            "Contents/Resources/engine/_internal/torchvision",
            ".so",
            MACHO_MAGIC,
        ),
    ],
)
def test_torchvision_stable_extensions_pass_on_all_platforms_and_reject_unknown(
    tmp_path: Path, platform_name: str, builder, prefix: str, ext: str, payload: bytes
) -> None:
    import verify_shipped_binaries as gate

    tree = builder(tmp_path / platform_name)
    _write(tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(tree / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    _write(
        tree / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    for stem in ("_C_stable", "image_stable"):
        _write(tree / prefix / f"{stem}{ext}", payload)

    manifest = gate.load_manifest(MANIFEST_PATH)
    report = gate.verify_trees(
        [tree], platform_name=platform_name, manifest=manifest, check_notices=True
    )
    assert report["passed"], (platform_name, report)
    assert report["matched_entries"].get("torchvision-extensions") == 2

    # Unlisted *_stable extension modules must still fail closed.
    _write(tree / prefix / f"extra_stable{ext}", payload)
    bad = gate.verify_trees([tree], platform_name=platform_name, manifest=manifest)
    assert not bad["passed"]
    assert bad["unmatched"] == [f"engine/_internal/torchvision/extra_stable{ext}"]


def test_windows_libvpl_matches_intel_entry_and_linux_dispatchers_stay_clean(
    tmp_path: Path,
) -> None:
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    source_report = {"components": {"media-runtime": {"source": "media-source"}}}

    win_tree = _clean_windows_tree(tmp_path / "windows")
    _write(win_tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(win_tree / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    _write(
        win_tree / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    # Exact PE CompanyName reported by Windows CI run 50909162488.
    _write(
        win_tree / "engine/_internal/av.libs/libvpl.dll",
        build_minimal_pe(company_name="Intel"),
    )
    _write(
        win_tree / "engine/_internal/libvpl.dll",
        build_minimal_pe(company_name="Intel Corporation"),
    )
    win_report = gate.verify_trees(
        [win_tree],
        platform_name="windows",
        manifest=manifest,
        check_notices=True,
        source_report=source_report,
    )
    assert win_report["passed"], win_report
    assert win_report["vendor_mismatches"] == []
    assert win_report["ambiguous"] == []
    assert win_report["missing_notices"] == []
    assert win_report["missing_sources"] == []
    assert win_report["matched_entries"].get("media-hardware-dispatcher-libvpl-windows") == 2

    # Spoofed non-Intel CompanyName on libvpl.dll must still fail vendor verification.
    _write(
        win_tree / "engine/_internal/av.libs/libvpl.dll",
        build_minimal_pe(company_name="NVIDIA Corporation"),
    )
    spoof = gate.verify_trees([win_tree], platform_name="windows", manifest=manifest)
    assert not spoof["passed"]
    assert len(spoof["vendor_mismatches"]) == 1
    assert spoof["vendor_mismatches"][0]["detected_vendor"] == "NVIDIA"

    # Unknown DLL beside libvpl.dll must still fail closed as unmatched.
    _write(
        win_tree / "engine/_internal/av.libs/libvpl.dll",
        build_minimal_pe(company_name="Intel"),
    )
    _write(
        win_tree / "engine/_internal/av.libs/libvpl_extra.dll",
        build_minimal_pe(company_name="Intel"),
    )
    extra = gate.verify_trees([win_tree], platform_name="windows", manifest=manifest)
    assert not extra["passed"]
    assert extra["unmatched"] == ["engine/_internal/av.libs/libvpl_extra.dll"]

    # Linux hardware dispatchers continue matching without ambiguity.
    linux_tree = _clean_linux_tree(tmp_path / "linux")
    _write(
        linux_tree / "usr/lib/LocalSR/engine/_internal/LICENSE",
        (ROOT / "LICENSE").read_bytes(),
    )
    _write(
        linux_tree / "usr/lib/LocalSR/engine/_internal/THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    _write(
        linux_tree / "usr/lib/LocalSR/RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    for name in (
        "av.libs/libvpl-2.so.2",
        "av.libs/libva-2.so.2",
        "av.libs/libva-drm-2.so.2",
        "av.libs/libdrm-2.so.2",
    ):
        _write(linux_tree / "usr/lib/LocalSR/engine/_internal" / name, ELF_MAGIC)
    linux_report = gate.verify_trees(
        [linux_tree],
        platform_name="linux",
        manifest=manifest,
        check_notices=True,
        source_report={
            "components": {
                "media-runtime": {"source": "media-source"},
                "ubuntu-source-packages": {"source": "apt"},
            }
        },
    )
    assert linux_report["passed"], linux_report
    assert linux_report["matched_entries"].get("media-hardware-dispatchers") == 4


def test_windows_cudnn_entry_covers_every_linux_cudnn_component():
    """Windows CUDA run 50922993637: cudnn_engines_tensor_ir64_9.dll and cudnn_ext64_9.dll were unmatched
    although the Linux entry lists the same cuDNN components (same licence basis)."""
    import json
    import re
    from pathlib import Path

    entries = {
        e["id"]: e
        for e in json.loads(
            (
                Path(__file__).resolve().parents[1] / "packaging/third-party/binaries.json"
            ).read_text()
        )["entries"]
    }
    linux = set(re.findall(r"libcudnn(_[a-z_]+)?\.so", entries["nvidia-cudnn-linux"]["glob"]))
    windows = set(re.findall(r"cudnn(_[a-z_]+)?64_9", entries["nvidia-cudnn-windows"]["glob"]))
    assert linux - windows == set()


CUDNN_9_WINDOWS_DLLS = (
    "cudnn64_9",
    "cudnn_adv64_9",
    "cudnn_cnn64_9",
    "cudnn_engines_precompiled64_9",
    "cudnn_engines_runtime_compiled64_9",
    "cudnn_engines_tensor_ir64_9",
    "cudnn_ext64_9",
    "cudnn_graph64_9",
    "cudnn_heuristic64_9",
    "cudnn_ops64_9",
)


def test_windows_cudnn_9_26_runtime_passes_release_mode_gate(tmp_path: Path) -> None:
    """Regression review 22 Dec H2: torch 2.15.0+cu132 for Windows ships cuDNN 9.26.0.51 with two
    sub-libraries 0.7.x did not have (cudnn_engines_tensor_ir64_9.dll, new in cuDNN 9.21, and
    cudnn_ext64_9.dll). Release mode drops --preview, so without a review record both landed in
    new_review_required and the CUDA leg attached nothing."""
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path / "tree")
    _write(tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(tree / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    _write(
        tree / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    for name in CUDNN_9_WINDOWS_DLLS:
        # The real 9.26.0.51 DLLs carry CompanyName "Windows (R) Win 7 DDK provider", not NVIDIA.
        _write(
            tree / f"engine/_internal/torch/lib/{name}.dll",
            build_minimal_pe(company_name="Windows (R) Win 7 DDK provider"),
        )
    committed_prev = gate.load_previous_files(ROOT / "packaging/windows/previous-engine-files.txt")
    prev_files = committed_prev - {
        "engine/_internal/torch/lib/cudnn_engines_tensor_ir64_9.dll",
        "engine/_internal/torch/lib/cudnn_ext64_9.dll",
    }
    manifest = gate.load_manifest(MANIFEST_PATH)

    for preview_mode in (True, False):
        report = gate.verify_trees(
            [tree],
            platform_name="windows",
            manifest=manifest,
            preview=preview_mode,
            previous_files=prev_files,
            check_notices=True,
        )
        assert report["passed"], (preview_mode, report)
        assert report["new_review_required"] == []
        assert report["warnings"] == []
        assert report["vendor_mismatches"] == []
        assert report["matched_entries"].get("nvidia-cudnn-windows") == len(CUDNN_9_WINDOWS_DLLS)
        assert sorted(f for f in report["new_native_files"] if "cudnn" in f) == [
            "engine/_internal/torch/lib/cudnn_engines_tensor_ir64_9.dll",
            "engine/_internal/torch/lib/cudnn_ext64_9.dll",
        ]

    assert gate.verify_trees(
        [tree],
        platform_name="windows",
        manifest=manifest,
        preview=False,
        previous_files=committed_prev,
        check_notices=True,
    )["passed"]

    # The review covers exactly these two files; the entry stays review_on_new.
    entry = next(e for e in manifest["entries"] if e["id"] == "nvidia-cudnn-windows")
    assert entry["review_on_new"] is True
    assert sorted(entry["reviewed_new_files"]) == [
        "engine/_internal/torch/lib/cudnn_engines_tensor_ir64_9.dll",
        "engine/_internal/torch/lib/cudnn_ext64_9.dll",
    ]


def test_windows_cudnn_review_names_the_shipped_cudnn_version() -> None:
    """The Windows review record names the cuDNN build it covers. The Windows torch wheel bundles
    the same cuDNN build the Linux lock pins (9.26.0.51, read from the DLLs' version resources), so
    a cuDNN bump in the lock fails here until the record is reviewed again."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    entry = next(e for e in manifest["entries"] if e["id"] == "nvidia-cudnn-windows")
    lock = (ROOT / "requirements/locks/linux-x86_64-cuda.txt").read_text(encoding="utf-8")
    pinned = re.search(r"^nvidia-cudnn-cu13==([0-9.]+)", lock, re.MULTILINE)
    assert pinned is not None
    assert f"cuDNN {pinned.group(1)}" in entry["basis"]


def test_windows_cuda_13_2_renamed_runtime_files_pass_release_mode_gate(tmp_path: Path) -> None:
    """RC2 Windows run 50975842872: besides the two cuDNN DLLs, release mode also flagged the
    CUDA 13.2 renames of two files 0.7.x already shipped (cupti64_2025.3.0.dll ->
    cupti64_2026.1.2.dll, nvrtc-builtins64_130.dll -> nvrtc-builtins64_132.dll)."""
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path / "tree")
    _write(tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(tree / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    _write(
        tree / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    for name in CUDNN_9_WINDOWS_DLLS:
        _write(
            tree / f"engine/_internal/torch/lib/{name}.dll",
            build_minimal_pe(company_name="Windows (R) Win 7 DDK provider"),
        )
    # Real version resources: CUPTI says NVIDIA Corporation, nvrtc-builtins has none.
    _write(
        tree / "engine/_internal/torch/lib/cupti64_2026.1.2.dll",
        build_minimal_pe(company_name="NVIDIA Corporation"),
    )
    _write(tree / "engine/_internal/torch/lib/nvrtc-builtins64_132.dll", build_minimal_pe())
    prev_files = gate.load_previous_files(ROOT / "packaging/windows/previous-engine-files.txt")
    manifest = gate.load_manifest(MANIFEST_PATH)

    for preview_mode in (True, False):
        report = gate.verify_trees(
            [tree],
            platform_name="windows",
            manifest=manifest,
            preview=preview_mode,
            previous_files=prev_files,
            check_notices=True,
        )
        assert report["passed"], (preview_mode, report)
        assert report["new_review_required"] == []
        assert report["warnings"] == []
        assert report["vendor_mismatches"] == []

    entry = next(e for e in manifest["entries"] if e["id"] == "nvidia-cuda-attachment-a-windows")
    assert entry["review_on_new"] is True
    assert sorted(entry["reviewed_new_files"]) == [
        "engine/_internal/torch/lib/cupti64_2026.1.2.dll",
        "engine/_internal/torch/lib/nvrtc-builtins64_132.dll",
    ]

    # A later CUPTI or NVRTC rename still needs a review in release mode.
    (tree / "engine/_internal/torch/lib/cupti64_2026.1.2.dll").unlink()
    _write(
        tree / "engine/_internal/torch/lib/cupti64_2027.1.0.dll",
        build_minimal_pe(company_name="NVIDIA Corporation"),
    )
    later = gate.verify_trees(
        [tree],
        platform_name="windows",
        manifest=manifest,
        preview=False,
        previous_files=prev_files,
        check_notices=True,
    )
    assert not later["passed"]
    assert [item["file"] for item in later["new_review_required"]] == [
        "engine/_internal/torch/lib/cupti64_2027.1.0.dll"
    ]


def test_windows_cuda_review_names_the_locked_cuda_version() -> None:
    """The Attachment A review names the CUDA build of the pinned Windows torch wheel (+cu132 =
    CUDA 13.2), so a CUDA bump in the lock fails here until the record is reviewed again."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    entry = next(e for e in manifest["entries"] if e["id"] == "nvidia-cuda-attachment-a-windows")
    lock = (ROOT / "requirements/locks/windows-x86_64-cuda.txt").read_text(encoding="utf-8")
    pinned = re.search(r"^torch==[0-9.]+\+cu([0-9]+)([0-9]) ", lock, re.MULTILINE)
    assert pinned is not None
    assert f"CUDA {pinned.group(1)}.{pinned.group(2)}" in entry["basis"]


# Release-mode review_on_new hits from the green Linux run 51203472011 (preview warnings), all
# byte-identical to the locked NVIDIA / Intel / Microsoft wheels (lane 445).
LINUX_RELEASE_REVIEWED = {
    "nvidia-cudnn-linux": [
        "engine/_internal/nvidia/cudnn/lib/libcudnn_engines_tensor_ir.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_ext.so.9",
    ],
    "nvidia-cuda-attachment-a-linux": [
        "engine/_internal/libcudart.3eda8113.so.13",
        "engine/_internal/libnvjpeg.4a0b5c81.so.13",
        "engine/_internal/nvidia/cu13/lib/libcufftw.so.12",
        "engine/_internal/nvidia/cu13/lib/libcufile_rdma.so.1",
        "engine/_internal/nvidia/cu13/lib/libnvrtc-builtins.so.13.2",
        "engine/_internal/nvidia/cu13/lib/libnvtx3interop.so.1",
        "engine/_internal/torchvision.libs/libcudart.3eda8113.so.13",
        "engine/_internal/torchvision.libs/libnvjpeg.4a0b5c81.so.13",
    ],
    "intel-xpu-eula-runtime-linux": [
        "engine/_internal/libimf.so",
        "engine/_internal/libintlc.so.5",
        "engine/_internal/libirng.so",
        "engine/_internal/libsvml.so",
        "engine/_internal/libsycl.so.9",
        "engine/_internal/libur_adapter_level_zero.so.0",
        "engine/_internal/libur_adapter_level_zero_v2.so.0",
        "engine/_internal/libur_adapter_opencl.so.0",
        "engine/_internal/libur_loader.so.0",
    ],
    "intel-xpu-onemkl-linux": [
        f"engine/_internal/libmkl_{name}"
        for name in (
            "avx10.so.3",
            "avx2.so.3",
            "avx512.so.3",
            "core.so.3",
            "def.so.3",
            "gnu_thread.so.3",
            "intel_lp64.so.3",
            "mc3.so.3",
            "sycl_blas.so.6",
            "sycl_dft.so.6",
            "sycl_lapack.so.6",
            "vml_avx10.so.3",
            "vml_avx2.so.3",
            "vml_avx512.so.3",
            "vml_cmpt.so.3",
            "vml_def.so.3",
            "vml_mc3.so.3",
        )
    ],
    "intel-xpu-oneccl-linux": ["engine/_internal/libccl.so.2"],
    "intel-xpu-hwloc-linux": ["engine/_internal/libhwloc.so.15"],
    "intel-xpu-pti-linux": ["engine/_internal/libpti_view.so.1"],
    "intel-xpu-umf-linux": ["engine/_internal/libumf.so.1"],
    "onnxruntime-core": [
        "engine/_internal/onnxruntime/capi/libonnxruntime_providers_shared.so",
        "engine/_internal/onnxruntime/capi/onnxruntime_pybind11_state.cpython-311-x86_64-linux-gnu.so",
    ],
}


def test_linux_cuda_and_xpu_new_runtime_files_pass_release_mode_gate(tmp_path: Path) -> None:
    """Linux run 51203472011: release mode (no --preview) put 10 CUDA AppImage files and 32
    Intel XPU AppImage files in new_review_required. Every one is reviewed exactly by path."""
    import verify_shipped_binaries as gate

    cuda_ids = ("nvidia-cudnn-linux", "nvidia-cuda-attachment-a-linux")
    cuda_files = [rel for key in cuda_ids for rel in LINUX_RELEASE_REVIEWED[key]]
    xpu_files = [
        rel for key, paths in LINUX_RELEASE_REVIEWED.items() if key not in cuda_ids for rel in paths
    ]

    cuda_tree = tmp_path / "cuda"
    for rel in cuda_files:
        _write(cuda_tree / rel, ELF_MAGIC)
    _write(
        cuda_tree / "engine/_internal/THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    _write(
        cuda_tree / "engine/_internal/nvidia_cudnn_cu13-9.26.0.51.dist-info/licenses/License.txt",
        b"cuDNN runtime license",
    )

    # The XPU AppImage tree with byte-identity records for the Intel files, plus ONNX Runtime.
    xpu_tree, _ = _linux_xpu_tree(tmp_path / "xpu")
    internal = xpu_tree / "usr/lib/LocalSR/engine/_internal"
    for rel in LINUX_RELEASE_REVIEWED["onnxruntime-core"]:
        _write(internal / rel.removeprefix("engine/_internal/"), ELF_MAGIC)
    _write(internal / "onnxruntime/ThirdPartyNotices.txt", b"ONNX Runtime notices")

    manifest = gate.load_manifest(MANIFEST_PATH)
    # The shared Linux fixture also carries libcudart.so.13, which 0.7.x already shipped.
    previous = {"engine/localsr-worker", "engine/_internal/nvidia/cu13/lib/libcudart.so.13"}

    def run(tree: Path, preview: bool) -> dict:
        return gate.verify_trees(
            [tree],
            platform_name="linux",
            manifest=manifest,
            preview=preview,
            previous_files=previous,
            check_notices=True,
            repo_root=tree,
        )

    for tree, files in ((cuda_tree, cuda_files), (xpu_tree, xpu_files)):
        for preview_mode in (True, False):
            report = run(tree, preview_mode)
            assert report["passed"], (tree.name, preview_mode, report)
            assert report["unmatched"] == []
            assert report["new_review_required"] == []
            assert report["warnings"] == []
            assert set(files) <= set(report["new_native_files"])

    entries = {e["id"]: e for e in manifest["entries"]}
    for entry_id, paths in LINUX_RELEASE_REVIEWED.items():
        assert entries[entry_id]["review_on_new"] is True, entry_id
        linux_reviewed = [
            p for p in entries[entry_id]["reviewed_new_files"] if p in set(cuda_files + xpu_files)
        ]
        assert sorted(linux_reviewed) == sorted(paths), entry_id

    # A later file under the same entries still needs a review in release mode.
    _write(cuda_tree / "engine/_internal/nvidia/cu13/lib/libnvrtc-builtins.so.13.3", ELF_MAGIC)
    later = run(cuda_tree, False)
    assert not later["passed"]
    assert [item["file"] for item in later["new_review_required"]] == [
        "engine/_internal/nvidia/cu13/lib/libnvrtc-builtins.so.13.3"
    ]


def _locked(lock: str, package: str) -> str:
    text = (ROOT / "requirements/locks" / lock).read_text(encoding="utf-8")
    found = re.search(rf"^{re.escape(package)}==([^ ]+) ", text, re.MULTILINE)
    assert found is not None, (lock, package)
    return found.group(1)


@pytest.mark.parametrize(
    ("entry_id", "lock", "packages"),
    [
        ("nvidia-cudnn-linux", "linux-x86_64-cuda.txt", ["nvidia-cudnn-cu13"]),
        (
            "nvidia-cuda-attachment-a-linux",
            "linux-x86_64-cuda.txt",
            [
                "nvidia-cuda-runtime",
                "nvidia-cufft",
                "nvidia-cufile",
                "nvidia-cuda-nvrtc",
                "nvidia-nvtx",
            ],
        ),
        (
            "intel-xpu-eula-runtime-linux",
            "linux-x86_64-xpu.txt",
            ["intel-sycl-rt", "intel-cmplr-lib-ur", "intel-cmplr-lib-rt"],
        ),
        (
            "intel-xpu-onemkl-linux",
            "linux-x86_64-xpu.txt",
            ["mkl", "onemkl-sycl-blas", "onemkl-sycl-dft", "onemkl-sycl-lapack"],
        ),
        ("intel-xpu-oneccl-linux", "linux-x86_64-xpu.txt", ["oneccl"]),
        ("intel-xpu-hwloc-linux", "linux-x86_64-xpu.txt", ["tcmlib"]),
        ("intel-xpu-pti-linux", "linux-x86_64-xpu.txt", ["intel-pti"]),
        ("intel-xpu-umf-linux", "linux-x86_64-xpu.txt", ["umf"]),
        ("onnxruntime-core", "linux-x86_64-xpu.txt", ["onnxruntime"]),
    ],
)
def test_linux_release_reviews_name_the_locked_wheel_versions(
    entry_id: str, lock: str, packages: list[str]
) -> None:
    """Each Linux review names the wheel versions it checked, so a bump in the lock fails here
    until the files are looked at again."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    entry = next(e for e in manifest["entries"] if e["id"] == entry_id)
    for package in packages:
        assert f"{package} {_locked(lock, package)}" in entry["basis"], (entry_id, package)


def test_gate_fails_on_a_tree_without_native_files(tmp_path: Path) -> None:
    """A wrong or empty path must not pass as a clean package (regression review L15)."""
    import verify_shipped_binaries as gate

    empty = tmp_path / "empty"
    empty.mkdir()
    text_only = tmp_path / "text-only"
    _write(text_only / "engine/_internal/README.txt", b"not native\n")
    for tree in (empty, text_only):
        report_file = tmp_path / f"{tree.name}.json"
        rc = gate.main([str(tree), "--platform", "windows", "--output", str(report_file)])
        assert rc != 0
        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert report["passed"] is False
        assert "no native files" in report["error"]


def test_check_notices_reads_the_shipped_tree_not_the_repository_copy(tmp_path: Path) -> None:
    """A package without THIRD_PARTY_NOTICES.md fails --check-notices; the repository's copy
    proves nothing about the package (regression review L3)."""
    import verify_shipped_binaries as gate

    tree = _clean_macos_tree(tmp_path / "app")
    _write(tree / "Contents/Resources/LICENSE", b"AGPL\n")
    report_file = tmp_path / "report.json"
    rc = gate.main(
        [str(tree), "--platform", "macos", "--check-notices", "--output", str(report_file)]
    )
    assert rc == 1
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["missing_notices"], report


@pytest.mark.parametrize(
    ("entry_id", "native", "licence"),
    [
        ("psutil-extension", "psutil/_psutil_windows.pyd", "psutil-7.2.2.dist-info/LICENSE"),
        (
            "regex-extension",
            "regex/_regex.cp311-win_amd64.pyd",
            "regex-2026.11.19.dist-info/licenses/LICENSE.txt",
        ),
        (
            "pyyaml-extension",
            "yaml/_yaml.cp311-win_amd64.pyd",
            "pyyaml-6.0.4.dist-info/licenses/LICENSE",
        ),
        (
            "markupsafe-extension",
            "markupsafe/_speedups.cp311-win_amd64.pyd",
            "markupsafe-3.0.4.dist-info/licenses/LICENSE.txt",
        ),
        (
            "charset-normalizer-extensions",
            "charset_normalizer/md.cp311-win_amd64.pyd",
            "charset_normalizer-3.5.2.dist-info/licenses/LICENSE",
        ),
    ],
)
def test_python_extension_notices_need_the_shipped_wheel_licence(
    tmp_path: Path, entry_id: str, native: str, licence: str
) -> None:
    """These packages are not named in THIRD_PARTY_NOTICES.md; their licence ships in the
    wheel metadata the worker bundles, and the gate checks that file (L3)."""
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    tree = _clean_windows_tree(tmp_path / "tree")
    _write(tree / "engine/_internal" / native, build_minimal_pe())
    _write(
        tree / "engine/_internal/THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    _write(tree / "engine/_internal/LICENSE", b"AGPL\n")

    def missing() -> list[str]:
        report = gate.verify_trees(
            [tree], platform_name="windows", manifest=manifest, check_notices=True
        )
        assert report["matched_entries"].get(entry_id) == 1, report
        return [item["entry"] for item in report["missing_notices"]]

    assert entry_id in missing()
    _write(tree / "engine/_internal" / licence, b"licence text\n")
    assert entry_id not in missing()


def test_linux_bzip2_and_libuuid_notices_are_the_shipped_ubuntu_copyright_files(
    tmp_path: Path,
) -> None:
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    tree = _clean_linux_tree(tmp_path / "appdir")
    internal = tree / "usr/lib/LocalSR/engine/_internal"
    _write(internal / "libbz2.so.1.0", ELF_MAGIC)
    _write(internal / "libuuid.so.1", ELF_MAGIC)
    _write(internal / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())

    def missing() -> set[str]:
        report = gate.verify_trees(
            [tree], platform_name="linux", manifest=manifest, check_notices=True
        )
        return {item["entry"] for item in report["missing_notices"]}

    assert {"bzip2", "util-linux-libuuid"} <= missing()
    for package in ("libbz2-1.0", "libuuid1"):
        _write(internal / "ubuntu-notices" / package / "copyright", b"Ubuntu copyright\n")
    assert not {"bzip2", "util-linux-libuuid"} & missing()

    # The Linux worker spec stages exactly those copyright files.
    for package in ("libbz2-1.0", "libuuid1"):
        _write(tmp_path / "host/usr/share/doc" / package / "copyright", b"Ubuntu copyright\n")
    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    start = spec_text.index(
        'if sys.platform == "linux":', spec_text.index("# These Ubuntu native libraries")
    )
    end = spec_text.index("# CUDA 13 Linux wheels", start)
    namespace = {
        "Path": lambda path: tmp_path / "host" / path.lstrip("/"),
        "sys": SimpleNamespace(platform="linux"),
        "datas": [],
    }
    exec(spec_text[start:end], namespace)
    staged = {f"{dest}/{Path(source).name}" for source, dest in namespace["datas"]}
    assert {"ubuntu-notices/libbz2-1.0/copyright", "ubuntu-notices/libuuid1/copyright"} <= staged


def test_source_report_uses_the_component_keys_build_source_bundle_writes(
    tmp_path: Path, monkeypatch
) -> None:
    """build_source_bundle.py records Ubuntu sources as `ubuntu-source-packages`; the gate's
    --source-report check must read that key (regression review L16)."""
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    tree = _clean_linux_tree(tmp_path / "appdir")
    _write(tree / "usr/lib/LocalSR/engine/_internal/libuuid.so.1", ELF_MAGIC)

    def missing(components: dict) -> list[str]:
        report = gate.verify_trees(
            [tree],
            platform_name="linux",
            manifest=manifest,
            source_report={"components": components},
        )
        return [item["entry"] for item in report["missing_sources"]]

    assert "util-linux-libuuid" in missing({"localsr": {}})
    assert "util-linux-libuuid" not in missing({"ubuntu-source-packages": {"libuuid1": {}}})


def test_every_source_bundle_is_checked_by_the_gate_with_its_source_report() -> None:
    """Each package whose corresponding source is built runs the gate with --source-report
    on that bundle's manifest.json, so a copyleft entry without its source fails (L16)."""
    for workflow in ("windows-installers.yml", "linux-appimages.yml"):
        doc = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
        for job_name, job in doc["jobs"].items():
            for step in job.get("steps", []):
                run = str(step.get("run", ""))
                if "build_source_bundle.py" not in run:
                    continue
                after = run.split("build_source_bundle.py", 1)[1]
                assert "verify_shipped_binaries.py" in after, (workflow, job_name)
                assert "--source-report" in after and "manifest.json" in after, (
                    workflow,
                    job_name,
                )
    for script in ("release_macos_beta.sh", "release_macos_intel.sh"):
        text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
        after = text.split("build_source_bundle.py", 1)[1]
        assert '--source-report "$OUT/source/manifest.json"' in after, script


@pytest.mark.parametrize(
    ("library", "package", "allowed"),
    [
        ("libreadline.so.8", "libreadline8", False),
        ("libbfd-2.38-system.so", "libbinutils", False),
        ("libpci.so.3", "libpci3", False),
        ("libgdbm.so.6", "libgdbm6", False),
        ("libpciaccess.so.0", "libpciaccess0", True),
        ("libgtk-3.so.0", "libgtk-3-0", True),
    ],
)
def test_ubuntu_host_rule_rejects_gpl_only_packages(
    tmp_path: Path, monkeypatch, library: str, package: str, allowed: bool
) -> None:
    """The host-library rule ships Ubuntu libraries as LGPL-2.1-or-later: a GPL-only package
    owning the bundled name must not pass (regression review L13)."""
    import verify_shipped_binaries as gate

    tree = tmp_path / "appdir"
    _write(tree / "usr/bin/localsr-next", ELF_MAGIC)
    _write(tree / "usr/lib/LocalSR/engine/localsr-worker", ELF_MAGIC)
    _write(tree / "usr/lib" / library, ELF_MAGIC)
    system_path = f"/usr/lib/x86_64-linux-gnu/{library}"

    def fake_run(command, **kwargs):
        if command == ["dpkg", "-S", system_path]:
            return gate.subprocess.CompletedProcess(
                command, 0, f"{package}:amd64: {system_path}\n", ""
            )
        return gate.subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    report = gate.verify_trees(
        [tree], platform_name="linux", manifest=gate.load_manifest(MANIFEST_PATH), verify_dpkg=True
    )
    if allowed:
        assert report["passed"], report
        assert report["host_packages"] == {f"usr/lib/{library}": package}
    else:
        assert f"usr/lib/{library}" in report["unmatched"]
        assert report["passed"] is False


# Entries that pointed at the whole notices file without a section naming them (lane 420).
_NOTICE_SECTIONS = {
    "cpython-stdlib-extensions-macos": (
        "CPython standard-library third-party notices (bzip2, Expat, mpdecimal, libuuid)"
    ),
    "openssl-3": "OpenSSL 3 Apache-2.0 notice",
    "vulkan-loader": "Khronos Vulkan Loader Apache-2.0 notice",
    "gcc-runtime-exception-libs": "GCC Runtime Library Exception 3.1 notice",
    "microsoft-vcpp-redist": "Microsoft Visual C++ runtime redistribution notice",
    "image-codec-libwebp": "libwebp and libwebm BSD-3-Clause and Additional IP Rights Grant notices",
    "image-codec-libpng": "libpng 1.6.56",
}


@pytest.mark.parametrize("entry_id", sorted(_NOTICE_SECTIONS))
def test_entry_notice_names_a_section_of_the_notices_file(entry_id: str) -> None:
    manifest = json.loads((ROOT / "packaging/third-party/binaries.json").read_text("utf-8"))
    entry = next(e for e in manifest["entries"] if e["id"] == entry_id)
    heading = _NOTICE_SECTIONS[entry_id]
    assert entry["notice"] == f"THIRD_PARTY_NOTICES.md#{heading}"
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text("utf-8")
    assert re.search(rf"^#+ {re.escape(heading)}$", notices, re.M), heading


def test_bundled_dbghelp_is_a_forbidden_system_dll(tmp_path: Path) -> None:
    """Lane 434: the engine must not bundle dbghelp.dll; Windows loads its System32 copy."""
    import verify_shipped_binaries as gate

    assert "dbghelp.dll" in gate.WINDOWS_SYSTEM_DLLS
    tree = _clean_windows_tree(tmp_path)
    _write(
        tree / "engine/_internal/dbghelp.dll",
        build_minimal_pe(company_name="Microsoft Corporation"),
    )
    report_file = tmp_path / "report.json"
    rc = gate.main([str(tree), "--platform", "windows", "--output", str(report_file)])
    assert rc != 0
    assert "engine/_internal/dbghelp.dll" in json.dumps(json.loads(report_file.read_text("utf-8")))


def test_no_dbghelp_manifest_entry_or_notice_section() -> None:
    manifest = json.loads((ROOT / "packaging/third-party/binaries.json").read_text("utf-8"))
    assert not [e for e in manifest["entries"] if e["id"] == "microsoft-dbghelp"]
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text("utf-8")
    assert "dbghelp" not in notices.lower()


def test_a_licence_text_named_copying_lib_is_not_a_native_file(tmp_path: Path) -> None:
    """WebKitGTK ships Source/JavaScriptCore/COPYING.LIB, a plain LGPL text: the .lib suffix alone
    must not make the licence gate treat it as an unlisted static library."""
    import verify_shipped_binaries as vsb

    text = tmp_path / "Source_JavaScriptCore_COPYING.LIB"
    text.write_text("GNU LIBRARY GENERAL PUBLIC LICENSE\n", encoding="utf-8")
    assert vsb.is_native_file(text, "usr/share/doc/webkitgtk-localsr/" + text.name) == (False, None)


@pytest.mark.parametrize("name", ["libfoo.a", "foo.lib"])
def test_a_real_static_library_stays_native(tmp_path: Path, name: str) -> None:
    import verify_shipped_binaries as vsb

    lib = tmp_path / name
    lib.write_bytes(b"!<arch>\n" + b"\x00" * 60)
    assert vsb.is_native_file(lib, "usr/lib/" + name) == (True, None)


@pytest.mark.parametrize("cuda", [False, True])
def test_windows_edit_runtime_needs_the_archive_licences_it_links(
    tmp_path: Path, cuda: bool
) -> None:
    """sd-cli.exe links BoringSSL statically; the package must carry its boringssl.txt."""
    import verify_shipped_binaries as gate

    tree = _clean_windows_tree(tmp_path / "windows")
    _write(tree / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(tree / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    _write(
        tree / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    edit = tree / "engine/_internal/edit"
    for name in ("sd-cli.exe", "stable-diffusion.dll", "ggml.dll", "ggml-cpu-x64.dll"):
        _write(edit / name, build_minimal_pe())
    if cuda:
        _write(edit / "ggml-cuda.dll", build_minimal_pe())
        _write(edit / "cutlass.txt", b"CUTLASS licence")
    manifest = gate.load_manifest(MANIFEST_PATH)

    missing = gate.verify_trees(
        [tree], platform_name="windows", manifest=manifest, check_notices=True
    )
    assert not missing["passed"]
    assert {
        "entry": "edit-runtime-sd-cli-windows",
        "notice": "engine/_internal/edit/boringssl.txt",
    } in missing["missing_notices"]

    _write(edit / "boringssl.txt", b"BoringSSL licence")
    report = gate.verify_trees(
        [tree], platform_name="windows", manifest=manifest, check_notices=True
    )
    assert report["passed"], report
    assert report["matched_entries"]["edit-runtime-sd-cli-windows"] == 1
    assert report["matched_entries"]["edit-runtime-sd-library-windows"] == 1


def test_linux_rocm_engine_gfx906_rocblas_library_is_reviewed(tmp_path: Path) -> None:
    """The ROCm engine's own gfx906 rocBLAS files (Fedora 44 rocBLAS 7.1.1) need their entry."""
    import verify_shipped_binaries as gate

    library = "engine/_internal/rocblas-gfx906/library"
    natives = [
        f"{library}/Kernels.so-000-gfx906-xnack-.hsaco",
        f"{library}/TensileLibrary_Type_SS_Contraction_l_Ailk_Bjlk_Cijk_Dijk_gfx906.co",
        f"{library}/TensileLibrary_Type_SS_Contraction_l_Ailk_Bjlk_Cijk_Dijk_gfx906-xnack-.hsaco",
        f"{library}/TensileLibrary_Type_ZZ_Contraction_l_Alik_Bljk_Cijk_Dijk_fallback_gfx906-xnack-.hsaco",
    ]
    for name in natives:
        _write(tmp_path / name, b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56)
    _write(tmp_path / f"{library}/TensileLibrary_lazy_gfx906.dat", b"index")
    _write(tmp_path / "engine/_internal/rocblas-gfx906/LICENSE.md", b"MIT licence")
    _write(
        tmp_path / "engine/_internal/THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    report = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=gate.load_manifest(MANIFEST_PATH),
        check_notices=True,
        repo_root=tmp_path,
    )
    assert report["passed"], report
    assert report["native_files_checked"] == len(natives)

    # Only gfx906 code objects belong to that entry.
    _write(tmp_path / f"{library}/TensileLibrary_Type_SS_gfx1201.co", ELF_MAGIC)
    report = gate.verify_trees(
        [tmp_path], platform_name="linux", manifest=gate.load_manifest(MANIFEST_PATH)
    )
    assert report["unmatched"] == [f"{library}/TensileLibrary_Type_SS_gfx1201.co"], report


# All 123 non-`-dev` Ubuntu 22.04 runtime dpkg packages observed across the 5 CI AppImages
# (`cpu`, `cuda`, `rocm`, `xpu`, `cuda12-legacy` in runs 51668413575 and 51749092149).
_CI_UBUNTU_RUNTIME_PACKAGES = (
    "dconf-gsettings-backend",
    "glib-networking",
    "ibverbs-providers",
    "libapparmor1",
    "libappindicator3-1",
    "libasyncns0",
    "libatk-bridge2.0-0",
    "libatk1.0-0",
    "libatomic1",
    "libatspi2.0-0",
    "libavahi-client3",
    "libavahi-common3",
    "libblkid1",
    "libbrotli1",
    "libbsd0",
    "libbz2-1.0",
    "libcairo-gobject2",
    "libcairo2",
    "libcap2",
    "libcolord2",
    "libcups2",
    "libdatrie1",
    "libdb5.3",
    "libdbus-1-3",
    "libdbusmenu-glib4",
    "libdbusmenu-gtk3-4",
    "libdeflate0",
    "libdw1",
    "libelf1",
    "libenchant-2-2",
    "libepoxy0",
    "libevdev2",
    "libffi8",
    "libflac8",
    "libgcrypt20",
    "libgdk-pixbuf-2.0-0",
    "libglib2.0-0",
    "libgnutls30",
    "libgraphene-1.0-0",
    "libgraphite2-3",
    "libgssapi-krb5-2",
    "libgstreamer-gl1.0-0",
    "libgstreamer-plugins-base1.0-0",
    "libgstreamer1.0-0",
    "libgtk-3-0",
    "libgudev-1.0-0",
    "libharfbuzz-icu0",
    "libhogweed6",
    "libhyphen0",
    "libibverbs1",
    "libicu70",
    "libidn2-0",
    "libjpeg-turbo8",
    "libk5crypto3",
    "libkeyutils1",
    "libkrb5-3",
    "libkrb5support0",
    "liblcms2-2",
    "liblz4-1",
    "liblzma5",
    "libmanette-0.2-0",
    "libmd0",
    "libmount1",
    "libmpg123-0",
    "libnettle8",
    "libnghttp2-14",
    "libnl-3-200",
    "libnl-route-3-200",
    "libogg0",
    "libopus0",
    "liborc-0.4-0",
    "libp11-kit0",
    "libpango-1.0-0",
    "libpangocairo-1.0-0",
    "libpangoft2-1.0-0",
    "libpcre2-8-0",
    "libpcre3",
    "libpixman-1-0",
    "libpng16-16",
    "libproxy1v5",
    "libpsl5",
    "libpulse0",
    "libquadmath0",
    "librdmacm1",
    "librsvg2-2",
    "librsvg2-common",
    "libseccomp2",
    "libsecret-1-0",
    "libselinux1",
    "libsndfile1",
    "libsoup-3.0-0",
    "libsqlite3-0",
    "libsystemd0",
    "libtasn1-6",
    "libthai0",
    "libtheora0",
    "libudev1",
    "libunistring2",
    "libunwind8",
    "libvorbis0a",
    "libvorbisenc2",
    "libvpx7",
    "libwebp7",
    "libwebpdemux2",
    "libwebpmux3",
    "libxau6",
    "libxcb-randr0",
    "libxcb-render0",
    "libxcb-shm0",
    "libxcomposite1",
    "libxcursor1",
    "libxdamage1",
    "libxdmcp6",
    "libxext6",
    "libxfixes3",
    "libxi6",
    "libxinerama1",
    "libxkbcommon0",
    "libxml2",
    "libxrandr2",
    "libxrender1",
    "libxslt1.1",
    "libzstd1",
)


def test_ubuntu_host_rule_rejects_dev_packages_and_accepts_all_123_runtime_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any *-dev dpkg package (such as libwmf-dev's io-wmf.a or unversioned -dev .so links)
    must be rejected by the dpkg gate, while all 123 reviewed runtime Ubuntu packages pass."""
    import verify_shipped_binaries as gate

    assert len(_CI_UBUNTU_RUNTIME_PACKAGES) == 123
    for runtime_pkg in _CI_UBUNTU_RUNTIME_PACKAGES:
        assert not gate.FORBIDDEN_DPKG_PACKAGES.search(runtime_pkg), runtime_pkg
    for dev_pkg in (
        "libwmf-dev",
        "libgdk-pixbuf-2.0-dev",
        "libglib2.0-dev",
        "libpango1.0-dev",
        "librsvg2-dev",
        "libwebkit2gtk-4.1-dev",
    ):
        assert gate.FORBIDDEN_DPKG_PACKAGES.search(dev_pkg), dev_pkg

    appdir = _clean_linux_tree(tmp_path / "appdir")
    dev_owned = {
        "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/io-wmf.a": (
            "libwmf-dev",
            b"!<arch>\n" + b"\x00" * 60,
        ),
        "usr/lib/libgdk_pixbuf-2.0.so": ("libgdk-pixbuf-2.0-dev", ELF_MAGIC),
        "usr/lib/libgio-2.0.so": ("libglib2.0-dev", ELF_MAGIC),
        "usr/lib/libgobject-2.0.so": ("libglib2.0-dev", ELF_MAGIC),
        "usr/lib/libpango-1.0.so": ("libpango1.0-dev", ELF_MAGIC),
        "usr/lib/libpangocairo-1.0.so": ("libpango1.0-dev", ELF_MAGIC),
        "usr/lib/libpangoft2-1.0.so": ("libpango1.0-dev", ELF_MAGIC),
        "usr/lib/librsvg-2.so": ("librsvg2-dev", ELF_MAGIC),
    }
    runtime_owned = {
        "usr/lib/libgdk_pixbuf-2.0.so.0": "libgdk-pixbuf-2.0-0",
        "usr/lib/libgio-2.0.so.0": "libglib2.0-0",
        "usr/lib/libgobject-2.0.so.0": "libglib2.0-0",
        "usr/lib/libpango-1.0.so.0": "libpango-1.0-0",
        "usr/lib/libpangocairo-1.0.so.0": "libpangocairo-1.0-0",
        "usr/lib/libpangoft2-1.0.so.0": "libpangoft2-1.0-0",
        "usr/lib/librsvg-2.so.2": "librsvg2-2",
        "usr/lib/libdb-5.3.so": "libdb5.3",
        "usr/lib/libevdev.so.2": "libevdev2",
        "usr/lib/libgudev-1.0.so.0": "libgudev-1.0-0",
        "usr/lib/libudev.so.1": "libudev1",
    }
    system_map: dict[str, str] = {}
    for rel, (pkg, payload) in dev_owned.items():
        _write(appdir / rel, payload)
        system_map[f"/usr/lib/x86_64-linux-gnu/{rel[len('usr/lib/') :]}"] = pkg
    for rel, pkg in runtime_owned.items():
        _write(appdir / rel, ELF_MAGIC)
        system_map[f"/usr/lib/x86_64-linux-gnu/{rel[len('usr/lib/') :]}"] = pkg

    def fake_dpkg(command, **kwargs):
        if command[:2] == ["dpkg", "-S"] and command[2] in system_map:
            cand = command[2]
            return gate.subprocess.CompletedProcess(
                command, 0, f"{system_map[cand]}:amd64: {cand}\n", ""
            )
        return gate.subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_dpkg)
    manifest = gate.load_manifest(MANIFEST_PATH)

    bad = gate.verify_trees([appdir], platform_name="linux", manifest=manifest, verify_dpkg=True)
    assert not bad["passed"]
    assert sorted(bad["unmatched"]) == sorted(dev_owned)

    for rel in dev_owned:
        (appdir / rel).unlink()
    good = gate.verify_trees([appdir], platform_name="linux", manifest=manifest, verify_dpkg=True)
    assert good["passed"], good
    assert good["host_packages"] == runtime_owned


def test_macos_intel_and_arm64_release_mode_passes_with_empty_previous_files(
    tmp_path: Path,
) -> None:
    """L6/R6: release_macos_intel.sh runs verify_shipped_binaries.py without --preview and
    with previous_release_files.py's empty baseline ({'files': []}). Both Intel Mac (x86_64,
    libiomp5.dylib + onnxruntime 1.23.2) and Apple silicon (arm64, onnxruntime 1.32.0) must
    pass release mode cleanly while still flagging unreviewed future versions."""
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)

    def populate_common(root: Path) -> Path:
        tree = _clean_macos_tree(root)
        _write(tree / "Contents/Resources/LICENSE", (ROOT / "LICENSE").read_bytes())
        _write(
            tree / "Contents/Resources/THIRD_PARTY_NOTICES.md",
            (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
        )
        _write(
            tree / "Contents/Resources/RUST_CRATES_NOTICES.md",
            (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
        )
        _write(
            tree / "Contents/Resources/engine/_internal/onnxruntime/ThirdPartyNotices.txt",
            b"ONNX Runtime ThirdPartyNotices\n",
        )
        return tree

    # 1. Post-collapse Intel Mac bundle (top-level libiomp5.dylib + functorch copy + ORT 1.23.2).
    intel_collapsed = populate_common(tmp_path / "intel-collapsed")
    for rel in (
        "Contents/Resources/engine/_internal/libiomp5.dylib",
        "Contents/Resources/engine/_internal/functorch/.dylibs/libiomp5.dylib",
        "Contents/Resources/engine/_internal/onnxruntime/capi/libonnxruntime.1.23.2.dylib",
        "Contents/Resources/engine/_internal/onnxruntime/capi/onnxruntime_pybind11_state.so",
        "Contents/Resources/engine/_internal/rawpy/.dylibs/libraw_r.23.0.0.dylib",
    ):
        _write(intel_collapsed / rel, MACHO_MAGIC)

    # 2. Pre-collapse Intel Mac bundle (torch/lib/libiomp5.dylib + functorch copy + ORT 1.23.2).
    intel_uncollapsed = populate_common(tmp_path / "intel-uncollapsed")
    for rel in (
        "Contents/Resources/engine/_internal/torch/lib/libiomp5.dylib",
        "Contents/Resources/engine/_internal/functorch/.dylibs/libiomp5.dylib",
        "Contents/Resources/engine/_internal/onnxruntime/capi/libonnxruntime.1.23.2.dylib",
        "Contents/Resources/engine/_internal/onnxruntime/capi/onnxruntime_pybind11_state.so",
    ):
        _write(intel_uncollapsed / rel, MACHO_MAGIC)

    # 3. Apple silicon arm64 bundle (ORT 1.32.0).
    arm64_tree = populate_common(tmp_path / "macos-arm64")
    for rel in (
        "Contents/Resources/engine/_internal/onnxruntime/capi/libonnxruntime.1.32.0.dylib",
        "Contents/Resources/engine/_internal/onnxruntime/capi/onnxruntime_pybind11_state.so",
    ):
        _write(arm64_tree / rel, MACHO_MAGIC)

    for tree in (intel_collapsed, intel_uncollapsed, arm64_tree):
        report = gate.verify_trees(
            [tree],
            platform_name="macos",
            manifest=manifest,
            preview=False,
            previous_files=set(),
            check_notices=True,
            repo_root=tree,
        )
        assert report["new_review_required"] == [], (tree.name, report["new_review_required"])
        assert report["warnings"] == [], (tree.name, report["warnings"])
        assert report["passed"] is True, (tree.name, report)

    # Cross-check against locked macOS versions so a future bump requires review.
    assert _locked("macos-x86_64-cpu.txt", "onnxruntime") == "1.23.2"
    assert _locked("macos-x86_64-cpu.txt", "torch") == "2.2.2"
    uv_lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    assert 'name = "onnxruntime"\nversion = "1.32.0"' in uv_lock

    # An unreviewed future ONNX Runtime version on macOS still fails closed in release mode.
    _write(
        intel_collapsed
        / "Contents/Resources/engine/_internal/onnxruntime/capi/libonnxruntime.1.99.0.dylib",
        MACHO_MAGIC,
    )
    future = gate.verify_trees(
        [intel_collapsed],
        platform_name="macos",
        manifest=manifest,
        preview=False,
        previous_files=set(),
        check_notices=True,
        repo_root=intel_collapsed,
    )
    assert not future["passed"]
    assert [item["file"] for item in future["new_review_required"]] == [
        "engine/_internal/onnxruntime/capi/libonnxruntime.1.99.0.dylib"
    ]


# The 54 lib-dynload modules PyInstaller collected from python-build-standalone 20261215
# (uv 0.14.0) in Intel Mac CI run 51655498670, plus the 6 other non-test, non-excluded
# CPython 3.11 macOS shared stdlib modules in python-build-standalone 20261215 (T44).
MACOS_PBS_20261215_WORKER_STDLIB_MODULES = (
    "_asyncio",
    "_bisect",
    "_blake2",
    "_bz2",
    "_codecs_cn",
    "_codecs_hk",
    "_codecs_iso2022",
    "_codecs_jp",
    "_codecs_kr",
    "_codecs_tw",
    "_contextvars",
    "_csv",
    "_ctypes",
    "_datetime",
    "_decimal",
    "_elementtree",
    "_heapq",
    "_json",
    "_lsprof",
    "_lzma",
    "_md5",
    "_multibytecodec",
    "_multiprocessing",
    "_opcode",
    "_pickle",
    "_posixshmem",
    "_posixsubprocess",
    "_queue",
    "_random",
    "_scproxy",
    "_sha1",
    "_sha256",
    "_sha3",
    "_sha512",
    "_socket",
    "_sqlite3",
    "_statistics",
    "_struct",
    "_typing",
    "_uuid",
    "array",
    "binascii",
    "cmath",
    "fcntl",
    "grp",
    "math",
    "mmap",
    "pyexpat",
    "resource",
    "select",
    "syslog",
    "termios",
    "unicodedata",
    "zlib",
)
MACOS_PBS_20261215_EXTRA_STDLIB_MODULES = (
    "_crypt",
    "_curses",
    "_curses_panel",
    "_dbm",
    "_zoneinfo",
    "audioop",
)


def test_macos_python_build_standalone_lib_dynload_passes_arm64_and_x86_64(
    tmp_path: Path,
) -> None:
    """DEFERRED T44: python-build-standalone 20261215+ (installed by uv >= 0.13.16) ships
    CPython 3.11 stdlib extensions on macOS as lib-dynload/*.cpython-311-darwin.so instead of
    linking them all into libpython3.11.dylib. Both arm64 (MPS) and x86_64 (Intel Labs CPU)
    release bundles must pass the gate in release and preview modes."""
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    # Previous builds (python-build-standalone <= 20261201) had no lib-dynload .so files;
    # include the Intel OpenMP files so this test isolates the new lib-dynload modules.
    previous = {
        "engine/localsr-worker",
        "engine/_internal/libpython3.11.dylib",
        "engine/_internal/torch/lib/libiomp5.dylib",
        "engine/_internal/functorch/.dylibs/libiomp5.dylib",
    }
    source_report = {
        "components": {
            "media-runtime": {},
            "opencv": {},
            "libraw": {},
            "gcc-runtime": {},
        }
    }

    arm64 = _clean_macos_tree(tmp_path / "macos-arm64")
    arm64_internal = arm64 / "Contents/Resources/engine/_internal"
    for rel in (
        "libmlx.dylib",
        "mlx.metallib",
        "coremltools/libcoremlpython.so",
        "zlib_ng/zlib_ng.cpython-311-darwin.so",
    ):
        _write(arm64_internal / rel, MACHO_MAGIC)
    arm64_modules = (
        *MACOS_PBS_20261215_WORKER_STDLIB_MODULES,
        *MACOS_PBS_20261215_EXTRA_STDLIB_MODULES,
    )
    for mod in arm64_modules:
        _write(arm64_internal / f"python3.11/lib-dynload/{mod}.cpython-311-darwin.so", MACHO_MAGIC)

    x86 = _clean_macos_tree(tmp_path / "macos-x86_64")
    x86_internal = x86 / "Contents/Resources/engine/_internal"
    # Intel Mac omits edit/sd-cli, MLX and Core ML, and ships Intel OpenMP + torchvision zlib.
    (x86_internal / "edit/sd-cli").unlink()
    for rel in (
        "torch/lib/libiomp5.dylib",
        "functorch/.dylibs/libiomp5.dylib",
        "libz.1.2.13.dylib",
        "zlib_ng/zlib_ng.cpython-311-darwin.so",
    ):
        _write(x86_internal / rel, MACHO_MAGIC)
    for mod in MACOS_PBS_20261215_WORKER_STDLIB_MODULES:
        _write(x86_internal / f"python3.11/lib-dynload/{mod}.cpython-311-darwin.so", MACHO_MAGIC)

    for tree, expected_count in (
        (arm64, len(arm64_modules)),
        (x86, len(MACOS_PBS_20261215_WORKER_STDLIB_MODULES)),
    ):
        _write(tree / "Contents/Resources/LICENSE", (ROOT / "LICENSE").read_bytes())
        _write(
            tree / "Contents/Resources/THIRD_PARTY_NOTICES.md",
            (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
        )
        _write(
            tree / "Contents/Resources/RUST_CRATES_NOTICES.md",
            (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
        )
        for preview_mode in (False, True):
            report = gate.verify_trees(
                [tree],
                platform_name="macos",
                manifest=manifest,
                preview=preview_mode,
                previous_files=previous,
                check_notices=True,
                source_report=source_report,
                repo_root=tmp_path / "no-repo-fallback",
            )
            assert report["passed"] is True, (tree.name, preview_mode, report)
            assert report["unmatched"] == []
            assert report["ambiguous"] == []
            assert report["vendor_mismatches"] == []
            assert report["new_review_required"] == []
            assert report["missing_notices"] == []
            assert report["missing_sources"] == []
            assert report["matched_entries"]["cpython-stdlib-extensions-macos"] == expected_count

    # Stripping the CPython stdlib third-party notice section from the bundle must fail closed.
    heading = _NOTICE_SECTIONS["cpython-stdlib-extensions-macos"]
    stripped = (
        (ROOT / "THIRD_PARTY_NOTICES.md")
        .read_text(encoding="utf-8")
        .replace(heading, "removed-cpython-stdlib-notices")
    )
    (arm64 / "Contents/Resources/THIRD_PARTY_NOTICES.md").write_text(stripped, encoding="utf-8")
    bad_notices = gate.verify_trees(
        [arm64],
        platform_name="macos",
        manifest=manifest,
        check_notices=True,
        repo_root=tmp_path / "no-repo-fallback",
    )
    assert not bad_notices["passed"]
    assert {
        "entry": "cpython-stdlib-extensions-macos",
        "notice": f"THIRD_PARTY_NOTICES.md#{heading}",
    } in bad_notices["missing_notices"]


@pytest.mark.parametrize(
    "bad_filename",
    [
        "third_party_dropin.cpython-311-darwin.so",
        "libmystery.so",
        "readline.cpython-311-darwin.so",
        "_tkinter.cpython-311-darwin.so",
        "_gdbm.cpython-311-darwin.so",
        "_testcapi.cpython-311-darwin.so",
        "_ctypes_test.cpython-311-darwin.so",
        "_ssl.cpython-311-darwin.so",
        "_hashlib.cpython-311-darwin.so",
        "_asyncio.cpython-312-darwin.so",
    ],
)
def test_macos_lib_dynload_rejects_non_stdlib_excluded_and_test_modules(
    tmp_path: Path, bad_filename: str
) -> None:
    """Only the reviewed CPython 3.11 stdlib modules may pass under python3.11/lib-dynload/:
    arbitrary .so files, excluded modules (readline, _tkinter, GPL _gdbm), test modules, and
    20261211's dual-OpenSSL _ssl/_hashlib shared modules stay refused in release and preview."""
    import verify_shipped_binaries as gate

    tree = _clean_macos_tree(tmp_path / "app")
    dynload = tree / "Contents/Resources/engine/_internal/python3.11/lib-dynload"
    _write(dynload / "_asyncio.cpython-311-darwin.so", MACHO_MAGIC)
    _write(dynload / bad_filename, MACHO_MAGIC)

    for mode_args, label in (([], "release"), (["--preview"], "preview")):
        report_file = tmp_path / f"{label}.json"
        rc = gate.main([str(tree), "--platform", "macos", *mode_args, "--output", str(report_file)])
        assert rc == 1, f"{bad_filename} must fail in {label} mode"
        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert not report["passed"]
        assert report["unmatched"] == [f"engine/_internal/python3.11/lib-dynload/{bad_filename}"]


def test_cpython_stdlib_third_party_notices_cover_statically_linked_macos_deps() -> None:
    """python-build-standalone statically links bzip2, Expat, libffi, mpdecimal, SQLite,
    libuuid and XZ liblzma into CPython's macOS build; the four that require binary notices
    must be reproduced in THIRD_PARTY_NOTICES.md."""
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    heading = f"## {_NOTICE_SECTIONS['cpython-stdlib-extensions-macos']}"
    assert heading in notices
    section = notices.split(heading, 1)[1].split("\n## ", 1)[0]
    for required in (
        "copyright (C) 1996-2010 Julian R Seward",
        "Copyright (c) 1998-2000 Thai Open Source Software Center Ltd and Clark Cooper",
        "Copyright (c) 2001-2022 Expat maintainers",
        "Copyright (c) 2008-2020 Stefan Krah",
        "Copyright (C) 1996, 1997 Theodore Ts'o",
    ):
        assert required in section, f"missing CPython stdlib third-party notice: {required!r}"


def test_linux_cuda12_legacy_shipped_nvidia_files_pass_release_mode_gate(
    tmp_path: Path,
) -> None:
    """Every NVIDIA library collected into the CUDA 12 Legacy AppImage must pass release review."""
    import verify_shipped_binaries as gate

    shared_with_main_cuda = {
        "engine/_internal/cuda/bindings/driver.cpython-311-x86_64-linux-gnu.so",
        "engine/_internal/cuda/bindings/runtime.cpython-311-x86_64-linux-gnu.so",
        "engine/_internal/libcufile.so.0",
        "engine/_internal/libcusparse.so.12",
        "engine/_internal/libcusparseLt.so.0",
        "engine/_internal/libnvshmem_host.so.3",
        "engine/_internal/nvidia/cudnn/lib/libcudnn.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_adv.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_cnn.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_engines_precompiled.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_engines_runtime_compiled.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_graph.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_heuristic.so.9",
        "engine/_internal/nvidia/cudnn/lib/libcudnn_ops.so.9",
        "engine/_internal/nvidia/cusparselt/lib/libcusparseLt.so.0",
        "engine/_internal/nvidia/nccl/lib/libnccl.so.2",
        "engine/_internal/nvidia/nvshmem/lib/libnvshmem_host.so.3",
    }
    cuda12_only = {
        "engine/_internal/libcublas.so.12",
        "engine/_internal/libcublasLt.so.12",
        "engine/_internal/libcudart.45e7f3ed.so.12",
        "engine/_internal/libcudart.so.12",
        "engine/_internal/libcufft.so.11",
        "engine/_internal/libcupti.so.12",
        "engine/_internal/libcurand.so.10",
        "engine/_internal/libcusolver.so.11",
        "engine/_internal/libnvjpeg.e5f20359.so.12",
        "engine/_internal/libnvrtc.so.12",
        "engine/_internal/nvidia/cublas/lib/libcublas.so.12",
        "engine/_internal/nvidia/cublas/lib/libcublasLt.so.12",
        "engine/_internal/nvidia/cuda_cupti/lib/libcupti.so.12",
        "engine/_internal/nvidia/cuda_nvrtc/lib/libnvrtc-builtins.so.12.6",
        "engine/_internal/nvidia/cuda_nvrtc/lib/libnvrtc.so.12",
        "engine/_internal/nvidia/cuda_runtime/lib/libcudart.so.12",
        "engine/_internal/nvidia/cufft/lib/libcufft.so.11",
        "engine/_internal/nvidia/cufft/lib/libcufftw.so.11",
        "engine/_internal/nvidia/cufile/lib/libcufile.so.0",
        "engine/_internal/nvidia/cufile/lib/libcufile_rdma.so.1",
        "engine/_internal/nvidia/curand/lib/libcurand.so.10",
        "engine/_internal/nvidia/cusolver/lib/libcusolver.so.11",
        "engine/_internal/nvidia/cusparse/lib/libcusparse.so.12",
        "engine/_internal/nvidia/nvjitlink/lib/libnvJitLink.so.12",
        "engine/_internal/nvidia/nvtx/lib/libnvToolsExt.so.1",
        "engine/_internal/torchvision.libs/libcudart.45e7f3ed.so.12",
        "engine/_internal/torchvision.libs/libnvjpeg.e5f20359.so.12",
    }
    for rel in sorted(shared_with_main_cuda | cuda12_only):
        _write(tmp_path / rel, ELF_MAGIC)

    report = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=gate.load_manifest(MANIFEST_PATH),
        preview=False,
        previous_files=shared_with_main_cuda,
    )
    assert report["new_review_required"] == [], report["new_review_required"]
    assert report["passed"], report


def test_per_platform_image_codec_notices_cover_all_shipped_torchvision_and_pillow_wheels() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text("utf-8"))
    by_id = {entry["id"]: entry for entry in manifest["entries"]}
    for entry_id in (
        "linux-appimage-vision-jpeg",
        "linux-appimage-vision-png",
        "linux-appimage-vision-webp",
        "linux-appimage-vision-zlib",
    ):
        assert "0.29.1" in by_id[entry_id]["basis"], entry_id

    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text("utf-8")
    match = re.search(
        r"^## Linux wheel image codec notices\n(.*?)(?=^### libjpeg-turbo )",
        notices,
        re.M | re.S,
    )
    assert match is not None
    section = match.group(1)
    for expected in (
        "0.29.1",
        "0.17.2",
        "1.6.39",
        "libwebp 1.6.0",
        "0.29.2+rocm10.2.0",
    ):
        assert expected in section, expected


@pytest.mark.parametrize(
    ("platform_name", "host_rel", "magic", "host_notice_dir"),
    [
        ("windows", "localsr-next.exe", None, ""),
        ("linux", "usr/bin/localsr-next", ELF_MAGIC, "usr/lib/LocalSR"),
        ("macos", "Contents/MacOS/localsr-next", MACHO_MAGIC, "Contents/Resources"),
    ],
)
def test_host_requires_rust_crates_notices_on_all_platforms(
    tmp_path: Path,
    platform_name: str,
    host_rel: str,
    magic: bytes | None,
    host_notice_dir: str,
) -> None:
    import verify_shipped_binaries as gate

    manifest = gate.load_manifest(MANIFEST_PATH)
    gfx906 = next(e for e in manifest["entries"] if e["id"] == "amd-rocm-rocblas-gfx906-fedora")
    assert gfx906["licence"] == "MIT AND BSD-3-Clause"

    tree = tmp_path / platform_name
    payload = build_minimal_pe() if magic is None else magic
    _write(tree / host_rel, payload)
    notice_base = tree / host_notice_dir if host_notice_dir else tree
    _write(notice_base / "LICENSE", (ROOT / "LICENSE").read_bytes())
    _write(
        notice_base / "THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )

    missing = gate.verify_trees(
        [tree],
        platform_name=platform_name,
        manifest=manifest,
        check_notices=True,
        repo_root=tmp_path / "no-repo-fallback",
    )
    assert not missing["passed"]
    assert missing["missing_notices"] == [
        {"entry": "localsr-host", "notice": "RUST_CRATES_NOTICES.md"}
    ]

    _write(
        notice_base / "RUST_CRATES_NOTICES.md",
        (ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md").read_bytes(),
    )
    passed = gate.verify_trees(
        [tree],
        platform_name=platform_name,
        manifest=manifest,
        check_notices=True,
        repo_root=tmp_path / "no-repo-fallback",
    )
    assert passed["passed"], passed
    assert passed["missing_notices"] == []
