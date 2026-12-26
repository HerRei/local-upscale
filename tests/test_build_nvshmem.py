"""The source-built NVSHMEM for the Linux CUDA AppImage: pin, ELF checks, swap and gates."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_nvshmem  # noqa: E402
import build_source_bundle  # noqa: E402
import verify_nvidia_redistributables as nvidia  # noqa: E402

PIN = ROOT / "packaging/linux/nvshmem.json"
WORKFLOW = ROOT / ".github/workflows/linux-appimages.yml"
SPEC = ROOT / "packaging/tauri_worker.spec"
TORCH_NEEDS = {
    "nvshmem_malloc": ("libnvshmem_host.so.3", "NVSHMEM"),
    "nvshmemx_cumodule_init": ("libnvshmem_host.so.3", "NVSHMEM"),
}


# --- A minimal ELF64 writer: only what the checks read (sections, no segments). ---------


def _strtab(names: list[str]) -> tuple[bytes, dict[str, int]]:
    data = bytearray(b"\0")
    offsets = {"": 0}
    for name in names:
        if name not in offsets:
            offsets[name] = len(data)
            data += name.encode() + b"\0"
    return bytes(data), offsets


def make_elf(
    path: Path,
    *,
    soname: str | None = None,
    needed: tuple[str, ...] = (),
    defined: dict[str, str | None] | None = None,
    undefined: dict[str, tuple[str, str] | None] | None = None,
    build_id: bytes | None = b"\x11" * 20,
    payload: bytes = b"",
) -> Path:
    defined = defined or {}
    undefined = undefined or {}
    def_versions = sorted({v for v in defined.values() if v})
    need_files: dict[str, list[str]] = {}
    for item in undefined.values():
        if item:
            need_files.setdefault(item[0], [])
            if item[1] not in need_files[item[0]]:
                need_files[item[0]].append(item[1])
    names = [soname or "", *needed, *defined, *undefined, *def_versions]
    for file, versions in need_files.items():
        names += [file, *versions]
    dynstr, at = _strtab([n for n in names if n])

    # Version indices: 1 is the base (the file itself), defined versions from 2, then needs.
    index: dict[tuple[str | None, str], int] = {}
    next_index = 2
    for version in def_versions:
        index[(None, version)] = next_index
        next_index += 1
    for file, versions in need_files.items():
        for version in versions:
            index[(file, version)] = next_index
            next_index += 1

    symbols = [(0, 0, 0)]  # (name offset, shndx, versym)
    for name, version in defined.items():
        symbols.append((at[name], 9, index[(None, version)] if version else 1))
    for name, item in undefined.items():
        symbols.append((at[name], 0, index[item] if item else 1))
    dynsym = b"".join(
        struct.pack("<IBBHQQ", off, (1 << 4) | 2 if off else 0, 0, shndx, 0, 0)
        for off, shndx, _ in symbols
    )
    versym = b"".join(struct.pack("<H", v) for _, _, v in symbols)

    verdef = bytearray()
    entries = [(soname or "", 1, 1)] + [(v, index[(None, v)], 0) for v in def_versions]
    for i, (name, ndx, flags) in enumerate(entries):
        nxt = 28 if i < len(entries) - 1 else 0
        verdef += struct.pack("<HHHHIII", 1, flags, ndx, 1, 0, 20, nxt)
        verdef += struct.pack("<II", at[name] if name else 0, 0)
    verneed = bytearray()
    files = list(need_files.items())
    for i, (file, versions) in enumerate(files):
        size = 16 + 16 * len(versions)
        verneed += struct.pack(
            "<HHIII", 1, len(versions), at[file], 16, size if i < len(files) - 1 else 0
        )
        for j, version in enumerate(versions):
            nxt = 16 if j < len(versions) - 1 else 0
            verneed += struct.pack("<IHHII", 0, 0, index[(file, version)], at[version], nxt)

    dynamic = bytearray()
    if soname:
        dynamic += struct.pack("<qQ", 14, at[soname])
    for name in needed:
        dynamic += struct.pack("<qQ", 1, at[name])
    dynamic += struct.pack("<qQ", 0, 0)
    note = b""
    if build_id is not None:
        note = struct.pack("<III", 4, len(build_id), 3) + b"GNU\0" + build_id
        note += b"\0" * (-len(note) % 4)

    # (name, type, link, entsize, data)
    sections = [
        (".dynstr", 3, 0, 0, dynstr),
        (".dynsym", 11, 1, 24, dynsym),
        (".gnu.version", 0x6FFFFFFF, 2, 2, versym),
        (".gnu.version_d", 0x6FFFFFFD, 1, 0, bytes(verdef)),
        (".gnu.version_r", 0x6FFFFFFE, 1, 0, bytes(verneed)),
        (".dynamic", 6, 1, 16, bytes(dynamic)),
        (".note.gnu.build-id", 7, 0, 0, note),
        (".rodata", 1, 0, 0, payload),
    ]
    shstr, shat = _strtab([s[0] for s in sections] + [".shstrtab"])
    body = bytearray(b"\0" * 64)
    placed = []
    for name, kind, link, entsize, data in sections:
        body += b"\0" * (-len(body) % 8)
        placed.append((shat[name], kind, link, entsize, len(body), len(data)))
        body += data
    body += b"\0" * (-len(body) % 8)
    shstr_off = len(body)
    body += shstr
    body += b"\0" * (-len(body) % 8)
    shoff = len(body)
    headers = [struct.pack("<IIQQQQIIQQ", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)]
    for name_off, kind, link, entsize, offset, size in placed:
        headers.append(
            struct.pack("<IIQQQQIIQQ", name_off, kind, 2, 0, offset, size, link, 0, 8, entsize)
        )
    headers.append(
        struct.pack("<IIQQQQIIQQ", shat[".shstrtab"], 3, 0, 0, shstr_off, len(shstr), 0, 0, 1, 0)
    )
    body += b"".join(headers)
    ident = b"\x7fELF\x02\x01\x01" + b"\0" * 9
    header = ident + struct.pack(
        "<HHIQQQIHHHHHH", 3, 62, 1, 0, 0, shoff, 0, 64, 56, 0, 64, len(headers), len(headers) - 1
    )
    body[:64] = header
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(body))
    return path


def _pin() -> dict:
    return json.loads(PIN.read_text(encoding="utf-8"))


def _source_built_lib(path: Path, pin: dict, *, build_id: bytes = b"\x22" * 20) -> Path:
    return make_elf(
        path,
        soname=pin["soname"],
        defined={name: version for name, (_, version) in TORCH_NEEDS.items()},
        build_id=build_id,
        payload=f"NVSHMEM_ARTIFACT_VERSION=3.7.2 {pin['marker']} UCX_HOME=".encode(),
    )


def _stage(tmp_path: Path, pin: dict) -> Path:
    """A build OUT directory as `build_nvshmem.py build` leaves it."""
    out = tmp_path / "nvshmem"
    lib = _source_built_lib(out / "lib" / pin["soname"], pin)
    source = out / "source"
    tarball = source / build_nvshmem.tarball_name(pin)
    tarball.parent.mkdir(parents=True)
    tarball.write_bytes(b"pinned source")
    for name in pin["notice_files"]:
        (source / name).write_text("Apache License\nVersion 2.0, January 2004\n", encoding="utf-8")
    for name in ("BUILD-INFO.txt", "build_nvshmem.py", "nvshmem.json"):
        (source / name).write_text("x\n", encoding="utf-8")
    info = build_nvshmem.elf_info(lib)
    (out / "build.json").write_text(
        json.dumps(
            {
                "version": pin["version"],
                "tag": pin["tag"],
                "soname": pin["soname"],
                "sha256": hashlib.sha256(lib.read_bytes()).hexdigest(),
                "build_id": info.build_id,
            }
        ),
        encoding="utf-8",
    )
    return out


def _fake_pin_sha(monkeypatch, pin: dict, tmp_path: Path, data: bytes = b"pinned source") -> dict:
    """The pin, with the SHA-256 of the stand-in tarball, for both readers of the pin."""
    patched = dict(pin, sha256=hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(build_nvshmem, "load_pin", lambda path=None: patched)
    pin_file = tmp_path / "pin" / "nvshmem.json"
    pin_file.parent.mkdir()
    pin_file.write_text(json.dumps(patched), encoding="utf-8")
    monkeypatch.setattr(build_source_bundle, "NVSHMEM_PIN", pin_file)
    return patched


# --- The pin ----------------------------------------------------------------------------


def test_pin_names_the_apache_source_tag_that_matches_the_locked_wheel() -> None:
    pin = _pin()
    assert build_nvshmem.validate_pin(pin) == []
    assert pin["url"] == f"https://github.com/NVIDIA/nvshmem/archive/refs/tags/{pin['tag']}.tar.gz"
    assert pin["tag"].startswith(f"v{pin['version']}-")
    assert pin["licence"] == "Apache-2.0"
    assert {"LICENSE", "NOTICE"} <= set(pin["notice_files"])
    # The source build replaces exactly the wheel version the CUDA lock installs.
    lock = (ROOT / "requirements/locks/linux-x86_64-cuda.txt").read_text(encoding="utf-8")
    assert f"{pin['replaces_wheel']} \\" in lock.splitlines() or any(
        line.startswith(pin["replaces_wheel"]) for line in lock.splitlines()
    )
    # The CUDA major matches the torch build the lock installs (+cu132).
    assert "torch==2.15.0+cu132" in lock
    assert pin["cuda"]["version"] == "13.2"
    assert all("=" in package for package in pin["cuda"]["packages"])


def test_pin_turns_off_every_cluster_transport_and_marks_the_build() -> None:
    pin = _pin()
    args = pin["cmake_args"]
    for option in (
        "MPI_SUPPORT",
        "SHMEM_SUPPORT",
        "PMIX_SUPPORT",
        "UCX_SUPPORT",
        "LIBFABRIC_SUPPORT",
        "IBRC_SUPPORT",
        "IBDEVX_SUPPORT",
        "IBGDA_SUPPORT",
        "GPUNETIO_SUPPORT",
        "USE_GDRCOPY",
        "USE_MLX5DV",
        "USE_NCCL",
        "BUILD_TESTS",
        "BUILD_EXAMPLES",
        "BUILD_PYTHON_LIB",
        "BUILD_BITCODE_LIBRARY",
    ):
        assert f"-DNVSHMEM_{option}=OFF" in args, option
    assert f"-DNVSHMEM_PREFIX={pin['prefix']}" in args
    assert pin["marker"] == f"NVSHMEM_PREFIX={pin['prefix']}"
    assert f"-DCUDA_HOME={pin['cuda']['home']}" in args


def test_validate_pin_refuses_a_marker_the_build_would_not_embed() -> None:
    pin = _pin()
    assert build_nvshmem.validate_pin(dict(pin, marker="NVSHMEM_PREFIX=/elsewhere"))
    assert build_nvshmem.validate_pin(dict(pin, url="https://example.com/nvshmem.tar.gz"))
    assert build_nvshmem.validate_pin(dict(pin, sha256="abc"))
    bad_args = [a for a in pin["cmake_args"] if a != "-DNVSHMEM_UCX_SUPPORT=OFF"]
    assert build_nvshmem.validate_pin(dict(pin, cmake_args=bad_args))


def test_redistributables_policy_and_binaries_gate_point_at_the_source_build() -> None:
    pin = _pin()
    policy = json.loads(
        (ROOT / "packaging/nvidia/redistributables.json").read_text(encoding="utf-8")
    )
    entry = next(e for e in policy["allowed"] if e["component"] == "NVSHMEM")
    assert entry["source_build"]["marker"] == pin["marker"]
    assert entry["source_build"]["forbidden_marker"] == pin["nvidia_build_marker"]
    assert "Open owner question" not in entry["basis"]
    binaries = json.loads(
        (ROOT / "packaging/third-party/binaries.json").read_text(encoding="utf-8")
    )
    gate_entry = next(e for e in binaries["entries"] if e["id"] == "nvidia-nvshmem-linux")
    assert gate_entry["source"] == "nvshmem"
    assert gate_entry["licence"] == "Apache-2.0"
    assert "Open owner question" not in gate_entry["basis"]


# --- ELF reading ------------------------------------------------------------------------


def test_elf_info_reads_soname_needed_build_id_and_symbol_versions(tmp_path: Path) -> None:
    lib = make_elf(
        tmp_path / "libx.so.3",
        soname="libx.so.3",
        needed=("libc.so.6",),
        defined={"nvshmem_malloc": "NVSHMEM", "plain": None},
        undefined={"memcpy": ("libc.so.6", "GLIBC_2.14"), "weakling": None},
        build_id=bytes(range(20)),
    )
    info = build_nvshmem.elf_info(lib)
    assert info.soname == "libx.so.3"
    assert info.needed == ["libc.so.6"]
    assert info.build_id == bytes(range(20)).hex()
    assert info.defined == {"nvshmem_malloc": "NVSHMEM", "plain": None}
    assert info.undefined == {"memcpy": ("libc.so.6", "GLIBC_2.14"), "weakling": (None, None)}


def test_elf_info_refuses_a_file_that_is_not_elf64(tmp_path: Path) -> None:
    path = tmp_path / "libnvshmem_host.so.3"
    path.write_bytes(b"not an ELF")
    with pytest.raises(build_nvshmem.BuildError):
        build_nvshmem.elf_info(path)


def test_required_symbols_are_the_ones_torch_imports_from_the_soname(tmp_path: Path) -> None:
    torch = make_elf(
        tmp_path / "libtorch_nvshmem.so",
        soname="libtorch_nvshmem.so",
        needed=("libnvshmem_host.so.3", "libc.so.6"),
        undefined={**TORCH_NEEDS, "memcpy": ("libc.so.6", "GLIBC_2.14")},
    )
    assert build_nvshmem.required_symbols(
        build_nvshmem.elf_info(torch), "libnvshmem_host.so.3"
    ) == {name: version for name, (_, version) in TORCH_NEEDS.items()}


# --- The library checks -----------------------------------------------------------------


def test_check_library_accepts_the_source_build(tmp_path: Path) -> None:
    pin = _pin()
    lib = _source_built_lib(tmp_path / "libnvshmem_host.so.3", pin)
    torch = make_elf(
        tmp_path / "libtorch_nvshmem.so", needed=(pin["soname"],), undefined=TORCH_NEEDS
    )
    assert build_nvshmem.check_library(lib, pin, torch_lib=torch) == []


def test_check_library_refuses_nvidias_wheel_build_and_missing_symbols(tmp_path: Path) -> None:
    pin = _pin()
    wheel_like = make_elf(
        tmp_path / "wheel" / "libnvshmem_host.so.3",
        soname=pin["soname"],
        defined={name: version for name, (_, version) in TORCH_NEEDS.items()},
        payload=b"NVSHMEM_PREFIX=/dvs/p4/build/sw/rel/gpgpu/toolkit/r13.2/main_nvshmem/install",
    )
    errors = build_nvshmem.check_library(wheel_like, pin)
    assert any("NVIDIA's own build" in e for e in errors)
    assert any(pin["marker"] in e for e in errors)

    short = make_elf(
        tmp_path / "short" / "libnvshmem_host.so.3",
        soname=pin["soname"],
        defined={"nvshmem_malloc": "NVSHMEM"},
        payload=pin["marker"].encode(),
    )
    torch = make_elf(
        tmp_path / "libtorch_nvshmem.so", needed=(pin["soname"],), undefined=TORCH_NEEDS
    )
    errors = build_nvshmem.check_library(short, pin, torch_lib=torch)
    assert any("nvshmemx_cumodule_init@NVSHMEM" in e for e in errors)

    wrong_soname = make_elf(
        tmp_path / "so" / "libnvshmem_host.so.3",
        soname="libnvshmem_host.so.4",
        payload=pin["marker"].encode(),
    )
    assert any("soname" in e for e in build_nvshmem.check_library(wrong_soname, pin))

    unversioned = make_elf(
        tmp_path / "unv" / "libnvshmem_host.so.3",
        soname=pin["soname"],
        defined={name: None for name in TORCH_NEEDS},
        payload=pin["marker"].encode(),
    )
    errors = build_nvshmem.check_library(unversioned, pin, torch_lib=torch)
    assert any("nvshmem_malloc@NVSHMEM" in e for e in errors)


def test_check_library_refuses_the_exact_wheel_binary_by_hash(tmp_path: Path, monkeypatch) -> None:
    pin = _pin()
    lib = _source_built_lib(tmp_path / "libnvshmem_host.so.3", pin)
    patched = dict(pin, wheel_library_sha256=hashlib.sha256(lib.read_bytes()).hexdigest())
    assert any("wheel" in e for e in build_nvshmem.check_library(lib, patched))


def test_check_stage_accepts_a_complete_build_and_names_what_is_missing(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    assert build_nvshmem.check_stage(out) == []

    (out / "source" / "NOTICE").unlink()
    (out / "source" / build_nvshmem.tarball_name(pin)).write_bytes(b"other bytes")
    errors = build_nvshmem.check_stage(out)
    assert any("NOTICE" in e for e in errors)
    assert any("SHA-256" in e for e in errors)


def test_check_stage_refuses_a_library_that_changed_since_the_build(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    lib = out / "lib" / pin["soname"]
    lib.write_bytes(lib.read_bytes() + b"\0")
    assert any("build.json" in e for e in build_nvshmem.check_stage(out))


# --- The swap in the frozen worker ------------------------------------------------------


def test_rewrite_binaries_swaps_every_copy_of_the_wheel_library(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    wheel = "/venv/site-packages/nvidia/nvshmem/lib/libnvshmem_host.so.3"
    entries = [
        ("nvidia/nvshmem/lib/libnvshmem_host.so.3", wheel, "BINARY"),
        ("libnvshmem_host.so.3", wheel, "BINARY"),
        ("torch/lib/libtorch_nvshmem.so", "/venv/torch/lib/libtorch_nvshmem.so", "BINARY"),
    ]
    rewritten, swapped = build_nvshmem.rewrite_binaries(entries, out)
    built = str((out / "lib" / pin["soname"]).resolve())
    assert swapped == 2
    assert rewritten[0] == ("nvidia/nvshmem/lib/libnvshmem_host.so.3", built, "BINARY")
    assert rewritten[1] == ("libnvshmem_host.so.3", built, "BINARY")
    assert rewritten[2] == entries[2]


def test_rewrite_binaries_refuses_a_bad_stage_or_nothing_to_swap(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    with pytest.raises(build_nvshmem.BuildError, match="no libnvshmem_host"):
        build_nvshmem.rewrite_binaries([("torch/lib/libtorch.so", "/x", "BINARY")], out)
    (out / "source" / "LICENSE").unlink()
    with pytest.raises(build_nvshmem.BuildError, match="LICENSE"):
        build_nvshmem.rewrite_binaries([("libnvshmem_host.so.3", "/x", "BINARY")], out)


def test_licence_datas_ship_the_apache_texts_beside_the_library(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    datas = build_nvshmem.licence_datas(out)
    assert {Path(src).name for src, _ in datas} == {*pin["notice_files"], "BUILD-INFO.txt"}
    assert {dest for _, dest in datas} == {"nvidia/nvshmem"}


def test_spec_swaps_the_library_and_drops_the_wheels_eula_metadata() -> None:
    text = SPEC.read_text(encoding="utf-8")
    assert "LOCALSR_NVSHMEM_BUILD" in text
    assert "build_nvshmem.rewrite_binaries" in text
    assert "build_nvshmem.licence_datas" in text
    assert "build_nvshmem.replaced_distribution(" in text
    assert "build_nvshmem.is_replaced_metadata" in text
    # The swap comes after Analysis, where dependency analysis has added the top-level copy.
    assert text.index("build_nvshmem.rewrite_binaries") > text.index("analysis = Analysis(")


def test_spec_nvshmem_helpers_are_allowlisted_for_vulture() -> None:
    # packaging/tauri_worker.spec is not parsed by vulture, so every build_nvshmem symbol
    # it references must appear in ci/vulture_whitelist.py.
    spec_tree = ast.parse(SPEC.read_text("utf-8"))
    referenced = {
        node.attr
        for node in ast.walk(spec_tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "build_nvshmem"
    }
    whitelist_tree = ast.parse((ROOT / "ci/vulture_whitelist.py").read_text("utf-8"))
    allowlisted = {
        node.value.id
        for node in whitelist_tree.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Name)
    }
    assert referenced and referenced <= allowlisted


def test_replaced_metadata_is_only_the_nvshmem_wheels_dist_info() -> None:
    assert build_nvshmem.is_replaced_metadata(
        "nvidia_nvshmem_cu13-3.7.2.dist-info/licenses/License.txt"
    )
    assert build_nvshmem.is_replaced_metadata("nvidia_nvshmem_cu13-3.7.2.dist-info")
    assert not build_nvshmem.is_replaced_metadata("nvidia_nccl_cu13-2.30.7.dist-info/License.txt")
    assert not build_nvshmem.is_replaced_metadata("nvidia/nvshmem/LICENSE")


# --- The shipped tree -------------------------------------------------------------------


def _appdir(tmp_path: Path, pin: dict, out: Path, *, build_id: bytes = b"\x22" * 20) -> Path:
    internal = tmp_path / "AppDir" / "usr/lib/LocalSR/engine/_internal"
    # linuxdeploy rewrites RPATHs, which changes the bytes but not the GNU build-id.
    lib = _source_built_lib(internal / "nvidia/nvshmem/lib" / pin["soname"], pin, build_id=build_id)
    lib.write_bytes(lib.read_bytes() + b"rpath rewritten")
    (internal / pin["soname"]).symlink_to(Path("nvidia/nvshmem/lib") / pin["soname"])
    for name in (*pin["notice_files"], "BUILD-INFO.txt"):
        (internal / "nvidia/nvshmem" / name).write_text(
            "Apache License\nVersion 2.0\n", encoding="utf-8"
        )
    make_elf(
        internal / "torch/lib/libtorch_nvshmem.so", needed=(pin["soname"],), undefined=TORCH_NEEDS
    )
    return tmp_path / "AppDir"


def test_check_tree_accepts_the_source_build_by_build_id(tmp_path: Path, monkeypatch) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    assert build_nvshmem.check_tree(_appdir(tmp_path, pin, out), out) == []


def test_check_tree_refuses_another_build_its_eula_metadata_and_missing_notices(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    appdir = _appdir(tmp_path, pin, out, build_id=b"\x33" * 20)
    internal = appdir / "usr/lib/LocalSR/engine/_internal"
    (internal / "nvidia/nvshmem/NOTICE").unlink()
    dist_info = internal / "nvidia_nvshmem_cu13-3.7.2.dist-info/licenses"
    dist_info.mkdir(parents=True)
    (dist_info / "License.txt").write_text("CUDA Toolkit EULA\n", encoding="utf-8")
    errors = build_nvshmem.check_tree(appdir, out)
    assert any("build-id" in e for e in errors)
    assert any("NOTICE" in e for e in errors)
    assert any("dist-info" in e for e in errors)


def test_check_tree_refuses_a_tree_without_the_library_or_with_a_transport(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert any("no libnvshmem_host" in e for e in build_nvshmem.check_tree(empty, out))
    appdir = _appdir(tmp_path, pin, out)
    make_elf(
        appdir / "usr/lib/LocalSR/engine/_internal/nvidia/nvshmem/lib/nvshmem_transport_ibrc.so.6"
    )
    assert any("nvshmem_transport_ibrc" in e for e in build_nvshmem.check_tree(appdir, out))


# --- The NVIDIA redistribution gate -----------------------------------------------------


def test_nvidia_gate_refuses_nvidias_nvshmem_binary_in_a_tree(tmp_path: Path) -> None:
    pin = _pin()
    policy = json.loads(
        (ROOT / "packaging/nvidia/redistributables.json").read_text(encoding="utf-8")
    )
    tree = tmp_path / "engine"
    make_elf(
        tree / "_internal/nvidia/nvshmem/lib/libnvshmem_host.so.3",
        soname=pin["soname"],
        payload=b"NVSHMEM_PREFIX=/dvs/p4/build/sw/rel/gpgpu/toolkit/r13.2/main_nvshmem/install",
    )
    names = ["_internal/nvidia/nvshmem/lib/libnvshmem_host.so.3"]
    report = nvidia.classify(names, policy, tree=tree)
    assert not report["ok"]
    assert report["not_source_built"][0]["file"] == names[0]

    _source_built_lib(tree / names[0], pin)
    report = nvidia.classify(names, policy, tree=tree)
    assert report["ok"], report
    assert report["allowed"] == {"NVSHMEM": names}


# --- The source bundle ------------------------------------------------------------------


def _bundle_args(inventory: Path, output: Path, **overrides) -> argparse.Namespace:
    values = dict(
        inventory=str(inventory),
        output=str(output),
        commit=None,
        media_source=None,
        opencv_source=None,
        apt_sources=False,
        allow_missing_host_sources=True,
        extra_source=None,
        environment=None,
    )
    values.update(overrides)
    return argparse.Namespace(**values)


def test_source_bundle_needs_the_nvshmem_source_when_the_library_ships(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    inventory = tmp_path / "inventory"
    (inventory / "engine/_internal/nvidia/nvshmem/lib").mkdir(parents=True)
    (inventory / "engine/_internal/nvidia/nvshmem/lib" / pin["soname"]).write_bytes(b"\x7fELF")
    with pytest.raises(SystemExit, match="--extra-source nvshmem"):
        build_source_bundle.build(_bundle_args(inventory, tmp_path / "bundle-a"))

    report = build_source_bundle.build(
        _bundle_args(inventory, tmp_path / "bundle-b", extra_source=[f"nvshmem={out / 'source'}"])
    )
    assert report["components"]["nvshmem"] == {"source": str(out / "source")}
    shipped = tmp_path / "bundle-b" / "extra-sources" / "nvshmem"
    assert (shipped / build_nvshmem.tarball_name(pin)).is_file()
    assert (shipped / "LICENSE").is_file() and (shipped / "NOTICE").is_file()
    assert "extra-sources/nvshmem/" in (tmp_path / "bundle-b" / "README.md").read_text(
        encoding="utf-8"
    )


def test_source_bundle_refuses_an_nvshmem_source_that_is_not_the_pin(
    tmp_path: Path, monkeypatch
) -> None:
    pin = _fake_pin_sha(monkeypatch, _pin(), tmp_path)
    out = _stage(tmp_path, pin)
    (out / "source" / build_nvshmem.tarball_name(pin)).write_bytes(b"something else")
    inventory = tmp_path / "inventory"
    (inventory / "_internal").mkdir(parents=True)
    (inventory / "_internal" / pin["soname"]).write_bytes(b"\x7fELF")
    with pytest.raises(SystemExit, match="pinned SHA-256"):
        build_source_bundle.build(
            _bundle_args(inventory, tmp_path / "bundle", extra_source=[f"nvshmem={out / 'source'}"])
        )


def test_source_bundle_without_nvshmem_needs_no_nvshmem_source(tmp_path: Path) -> None:
    inventory = tmp_path / "inventory"
    (inventory / "_internal/torch/lib").mkdir(parents=True)
    (inventory / "_internal/torch/lib/libtorch_cpu.so").write_bytes(b"\x7fELF")
    report = build_source_bundle.build(_bundle_args(inventory, tmp_path / "bundle"))
    assert "nvshmem" not in report["components"]


# --- The workflow -----------------------------------------------------------------------


def test_workflow_builds_caches_and_checks_the_source_built_nvshmem() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/build_nvshmem.py build /mnt/lsr/nvshmem" in text
    assert "key: nvshmem-ubuntu-22.04-${{ hashFiles('packaging/linux/nvshmem.json') }}" in text
    assert "needs: [webkitgtk, nvshmem]" in text
    assert "if: ${{ !cancelled() && needs.webkitgtk.result == 'success' }}" in text
    assert "LOCALSR_NVSHMEM_BUILD:" in text
    assert (
        "scripts/build_nvshmem.py check-tree /mnt/lsr/extract/squashfs-root /mnt/lsr/nvshmem"
        in text
    )
    assert "--extra-source nvshmem=/mnt/lsr/nvshmem/source" in text
    assert "name: nvshmem-jammy" in text


def test_cli_version_prints_the_pinned_tag(capsys) -> None:
    assert build_nvshmem.main(["version"]) == 0
    assert capsys.readouterr().out.strip() == f"{_pin()['version']} ({_pin()['tag']})"


def test_cli_build_refuses_to_run_off_the_ubuntu_runner(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(build_nvshmem.platform, "system", lambda: "Darwin")
    with pytest.raises(build_nvshmem.BuildError, match="Linux x86_64"):
        build_nvshmem.main(["build", str(tmp_path / "out")])
