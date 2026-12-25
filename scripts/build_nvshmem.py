#!/usr/bin/env python3
"""Build NVSHMEM's host library from NVIDIA's Apache-2.0 source for the Linux CUDA AppImage.

    scripts/build_nvshmem.py [--pin PIN] version     print the pinned version and tag
    scripts/build_nvshmem.py fetch FILE              download the pinned source tarball to FILE, checked by SHA-256
    scripts/build_nvshmem.py build OUT               build it; OUT gets lib/libnvshmem_host.so.3, build.json and
                                                     source/ (the tarball, this script, the pin, BUILD-INFO.txt and
                                                     NVSHMEM's LICENSE, NOTICE and License.txt)
    scripts/build_nvshmem.py check-stage OUT [--torch-lib LIB]
                                                     OUT is a complete build of the pin: soname, symbol versions,
                                                     the build marker, no NVIDIA build path, the pinned tarball
    scripts/build_nvshmem.py check-tree TREE OUT     every libnvshmem_host in TREE (a frozen worker or an extracted
                                                     AppImage) is OUT's build by GNU build-id, the licence texts ship
                                                     beside it, no wheel metadata or other NVSHMEM binary ships, and
                                                     the bundled libtorch_nvshmem.so finds every symbol it imports

Why: PyTorch's CUDA 13.2 build cannot load without libnvshmem_host.so.3 (libtorch_cuda.so NEEDS
libtorch_nvshmem.so, which NEEDS it), and the copy in NVIDIA's nvidia-nvshmem-cu13 wheel is under
the CUDA Toolkit EULA, whose Attachment A does not list NVSHMEM. NVIDIA publishes the source of the
same release under Apache-2.0 (packaging/linux/nvshmem.json pins the tag by SHA-256), so CI builds
the library from it on Ubuntu 22.04 (the AppImage's glibc 2.35 floor) with NVIDIA's CUDA 13.2
compiler; no GPU is needed to compile. Every multi-node transport and bootstrap (MPI, OpenSHMEM,
PMIx, UCX, libfabric, InfiniBand, IBGDA, GPUNetIO) and GDRCopy and NCCL are off: the AppImage drops
those plugins anyway (tauri_worker.spec), and a desktop runs one process. The library statically
links the CUDA Runtime (libcudart_static.a, libcudadevrt.a), which Attachment A lists as
distributable. tauri_worker.spec puts the build in place of the wheel's copy when
LOCALSR_NVSHMEM_BUILD names OUT, and ships the licence texts beside it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "packaging" / "linux" / "nvshmem.json"
REPLACED_METADATA = re.compile(r"^nvidia_nvshmem_cu[0-9]+-[^/]*\.dist-info(/|$)")
# The Linux CUDA 12 (Legacy) AppImage builds the same Apache-2.0 release with CUDA 12.6
# (packaging/linux/nvshmem-cu12.json, chosen with --pin): PyTorch 2.14.1's CUDA 12.6 build
# NEEDS the same libnvshmem_host.so.3, and the nvidia-nvshmem-cu12 wheel's copy is under the
# same EULA. A build records the pin it was made from in source/nvshmem.json; the checks and
# tauri_worker.spec read the pin from there.
PINS = (PIN, ROOT / "packaging" / "linux" / "nvshmem-cu12.json")
LIBRARY_NAME = re.compile(r"^libnvshmem_host\.so(\.[0-9.]+)?$")
# Other NVSHMEM binaries: the wheel's transport and bootstrap plugins and device libraries.
OTHER_NVSHMEM = re.compile(r"^(?:lib)?nvshmem_|^libnvshmem(?!_host\.so(\.[0-9.]+)?$)")
LIBRARY_DESTINATION = "nvidia/nvshmem"
REQUIRED_OFF = (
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
)


class BuildError(RuntimeError):
    """The pin, the build or a checked tree is not what the AppImage may ship."""


# --- Pin --------------------------------------------------------------------------------


def load_pin(path: Path | None = None) -> dict:
    return json.loads((path or PIN).read_text(encoding="utf-8"))


def stage_pin(out: Path) -> dict:
    """The repository pin the build in ``out`` was made from, by its source/nvshmem.json.

    A stage without that copy, or with one that is none of PINS, is checked against the
    default pin, which then reports what differs."""
    try:
        built = json.loads((out / "source" / "nvshmem.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return load_pin()
    for path in PINS:
        if path.is_file() and load_pin(path) == built:
            return built
    return load_pin()


def replaced_distribution(out: Path) -> str:
    """The wheel whose libnvshmem_host the build in ``out`` replaces (its pin's replaces_wheel)."""
    return stage_pin(out)["replaces_wheel"].split("==", 1)[0].lower()


def tarball_name(pin: dict) -> str:
    return f"nvshmem-{pin['tag']}.tar.gz"


def validate_pin(pin: dict) -> list[str]:
    """What is wrong with the pin, or an empty list."""
    errors = []
    version, tag = pin.get("version", ""), pin.get("tag", "")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        errors.append(f"bad version {version!r}")
    if not re.fullmatch(rf"v{re.escape(version)}-[0-9]+", tag):
        errors.append(f"tag {tag!r} is not v{version}-N")
    if pin.get("url") != f"https://github.com/NVIDIA/nvshmem/archive/refs/tags/{tag}.tar.gz":
        errors.append("url is not GitHub's archive of NVIDIA/nvshmem at the tag")
    if not re.fullmatch(r"[0-9a-f]{64}", pin.get("sha256", "")):
        errors.append("bad sha256")
    if not re.fullmatch(r"[0-9a-f]{40}", pin.get("commit", "")):
        errors.append("bad commit")
    if not re.fullmatch(r"[0-9a-f]{64}", pin.get("wheel_library_sha256", "")):
        errors.append("bad wheel_library_sha256")
    if not re.fullmatch(r"nvidia-nvshmem-cu[0-9]+==[0-9.]+", pin.get("replaces_wheel", "")):
        errors.append("replaces_wheel must name the nvidia-nvshmem-cuNN wheel and its version")
    if pin.get("licence") != "Apache-2.0":
        errors.append("the source build is only for NVSHMEM's Apache-2.0 release")
    if pin.get("soname") != "libnvshmem_host.so.3":
        errors.append("soname must be libnvshmem_host.so.3, the name libtorch_nvshmem.so NEEDS")
    args = pin.get("cmake_args", [])
    prefix = pin.get("prefix", "")
    if pin.get("marker") != f"NVSHMEM_PREFIX={prefix}" or f"-DNVSHMEM_PREFIX={prefix}" not in args:
        errors.append(
            "marker must be NVSHMEM_PREFIX=<prefix>, which the build embeds in the library"
        )
    for option in REQUIRED_OFF:
        if f"-DNVSHMEM_{option}=OFF" not in args:
            errors.append(f"cmake_args lack -DNVSHMEM_{option}=OFF")
    cuda = pin.get("cuda", {})
    if f"-DCUDA_HOME={cuda.get('home')}" not in args:
        errors.append("cmake_args lack -DCUDA_HOME=<cuda.home>")
    if not cuda.get("packages") or not all("=" in p for p in cuda["packages"]):
        errors.append("every CUDA package needs an exact version (name=version)")
    if not re.fullmatch(r"[0-9a-f]{64}", cuda.get("keyring_sha256", "")):
        errors.append("bad cuda.keyring_sha256")
    if not {"LICENSE", "NOTICE"} <= set(pin.get("notice_files", [])):
        errors.append("notice_files must include LICENSE and NOTICE (Apache-2.0 section 4)")
    return errors


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# --- ELF --------------------------------------------------------------------------------

SHT_NOTE, SHT_DYNAMIC, SHT_DYNSYM = 7, 6, 11
SHT_VERDEF, SHT_VERNEED, SHT_VERSYM = 0x6FFFFFFD, 0x6FFFFFFE, 0x6FFFFFFF


@dataclass
class ElfInfo:
    soname: str | None = None
    needed: list[str] = field(default_factory=list)
    build_id: str | None = None
    # Exported symbol -> version name (None: unversioned).
    defined: dict[str, str | None] = field(default_factory=dict)
    # Imported symbol -> (file the version is needed from, version name), or (None, None).
    undefined: dict[str, tuple[str | None, str | None]] = field(default_factory=dict)


def elf_info(path: Path) -> ElfInfo:
    """Soname, NEEDED, GNU build-id and versioned dynamic symbols of an x86-64 ELF file."""
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4:6] != b"\x02\x01":
        raise BuildError(f"{path} is not a 64-bit little-endian ELF file")
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize, shnum, _ = struct.unpack_from("<HHH", data, 0x3A)
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize) for i in range(shnum)
    ]

    def body(index: int) -> bytes:
        _, _, _, _, offset, size, *_ = sections[index]
        return data[offset : offset + size]

    def string(table: bytes, offset: int) -> str:
        return table[offset : table.index(b"\0", offset)].decode("utf-8", "replace")

    info = ElfInfo()
    by_type: dict[int, int] = {}
    for index, section in enumerate(sections):
        kind = section[1]
        by_type.setdefault(kind, index)
        if kind == SHT_NOTE:
            notes, offset = body(index), 0
            while offset + 12 <= len(notes):
                namesz, descsz, note_type = struct.unpack_from("<III", notes, offset)
                name_at = offset + 12
                desc_at = name_at + namesz + (-namesz % 4)
                if notes[name_at : name_at + namesz] == b"GNU\0" and note_type == 3:
                    info.build_id = notes[desc_at : desc_at + descsz].hex()
                offset = desc_at + descsz + (-descsz % 4)

    if SHT_DYNAMIC in by_type:
        index = by_type[SHT_DYNAMIC]
        strings = body(sections[index][6])
        dynamic = body(index)
        for offset in range(0, len(dynamic) - 15, 16):
            tag, value = struct.unpack_from("<qQ", dynamic, offset)
            if tag == 0:
                break
            if tag == 1:
                info.needed.append(string(strings, value))
            elif tag == 14:
                info.soname = string(strings, value)

    if SHT_DYNSYM not in by_type:
        return info
    symtab_index = by_type[SHT_DYNSYM]
    strings = body(sections[symtab_index][6])
    versions: dict[int, tuple[str | None, str]] = {}
    if SHT_VERDEF in by_type:
        verdef, offset = body(by_type[SHT_VERDEF]), 0
        while len(verdef) >= offset + 20:
            _, flags, ndx, count, _, aux, nxt = struct.unpack_from("<HHHHIII", verdef, offset)
            if count and not flags & 1:  # VER_FLG_BASE names the file itself
                versions[ndx] = (
                    None,
                    string(strings, struct.unpack_from("<I", verdef, offset + aux)[0]),
                )
            if not nxt:
                break
            offset += nxt
    if SHT_VERNEED in by_type:
        verneed, offset = body(by_type[SHT_VERNEED]), 0
        while len(verneed) >= offset + 16:
            _, count, file_at, aux, nxt = struct.unpack_from("<HHIII", verneed, offset)
            file_name, entry = string(strings, file_at), offset + aux
            for _ in range(count):
                _, _, other, name_at, aux_next = struct.unpack_from("<IHHII", verneed, entry)
                versions[other] = (file_name, string(strings, name_at))
                if not aux_next:
                    break
                entry += aux_next
            if not nxt:
                break
            offset += nxt
    versym = body(by_type[SHT_VERSYM]) if SHT_VERSYM in by_type else b""
    symbols = body(symtab_index)
    for i in range(1, len(symbols) // 24):
        name_at, st_info, _, shndx, _, _ = struct.unpack_from("<IBBHQQ", symbols, i * 24)
        if st_info >> 4 == 0 or not name_at:  # STB_LOCAL
            continue
        name = string(strings, name_at)
        ndx = struct.unpack_from("<H", versym, i * 2)[0] & 0x7FFF if versym else 1
        file_name, version = versions.get(ndx, (None, None))
        if shndx:
            info.defined[name] = version
        else:
            info.undefined[name] = (file_name, version)
    return info


def required_symbols(user: ElfInfo, soname: str) -> dict[str, str]:
    """The versioned symbols ``user`` imports from ``soname`` (the ones the loader binds to it)."""
    return {
        name: version
        for name, (file_name, version) in user.undefined.items()
        if file_name == soname and version
    }


# --- Checks -----------------------------------------------------------------------------


def check_library(lib: Path, pin: dict, *, torch_lib: Path | None = None) -> list[str]:
    """Why ``lib`` is not a source build of the pin that ``torch_lib`` can load, or []."""
    errors = []
    try:
        info = elf_info(lib)
    except (BuildError, OSError, struct.error, ValueError) as error:
        return [f"{lib}: {error}"]
    if info.soname != pin["soname"]:
        errors.append(f"{lib}: soname {info.soname!r}, not {pin['soname']}")
    if not info.build_id:
        errors.append(f"{lib}: no GNU build-id")
    data = lib.read_bytes()
    if pin["marker"].encode() not in data:
        errors.append(f"{lib}: lacks the build marker {pin['marker']!r}")
    if pin["nvidia_build_marker"].encode() in data:
        errors.append(f"{lib}: carries {pin['nvidia_build_marker']!r}, NVIDIA's own build path")
    if hashlib.sha256(data).hexdigest() == pin["wheel_library_sha256"]:
        errors.append(f"{lib}: is the {pin['replaces_wheel']} wheel's binary")
    if torch_lib is not None:
        needs = required_symbols(elf_info(torch_lib), pin["soname"])
        if not needs:
            errors.append(f"{torch_lib}: imports nothing from {pin['soname']}")
        for name, version in sorted(needs.items()):
            if info.defined.get(name) != version:
                errors.append(
                    f"{lib}: does not export {name}@{version}, which {torch_lib.name} imports"
                )
    return errors


def _notice_errors(directory: Path, names: list[str]) -> list[str]:
    errors = []
    for name in names:
        path = directory / name
        if not path.is_file() or not path.stat().st_size:
            errors.append(f"{path}: missing (NVSHMEM's {name} must ship with the library)")
    licence = directory / "LICENSE"
    if licence.is_file():
        text = licence.read_text(encoding="utf-8", errors="replace")
        if "Apache License" not in text or "Version 2.0" not in text:
            errors.append(f"{licence}: is not the Apache License 2.0")
    return errors


def check_stage(out: Path, *, torch_lib: Path | None = None) -> list[str]:
    """Why ``out`` is not a complete build of the pin it names, or []."""
    pin = stage_pin(out)
    errors = [f"pin: {e}" for e in validate_pin(pin)]
    lib = out / "lib" / pin["soname"]
    record_path = out / "build.json"
    if not lib.is_file():
        return errors + [f"no {lib}"]
    if not record_path.is_file():
        return errors + [f"no {record_path}"]
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if record.get("tag") != pin["tag"] or record.get("version") != pin["version"]:
        errors.append(f"{record_path}: built {record.get('tag')}, pinned {pin['tag']}")
    if record.get("sha256") != sha256(lib):
        errors.append(f"{lib}: SHA-256 differs from build.json")
    errors += check_library(lib, pin, torch_lib=torch_lib)
    if record.get("build_id") and record.get("build_id") != elf_info(lib).build_id:
        errors.append(f"{lib}: build-id differs from build.json")
    source = out / "source"
    tarball = source / tarball_name(pin)
    if not tarball.is_file() or sha256(tarball) != pin["sha256"]:
        errors.append(f"{tarball}: missing or not the pinned SHA-256 {pin['sha256']}")
    errors += _notice_errors(source, pin["notice_files"])
    for name in ("BUILD-INFO.txt", "build_nvshmem.py", "nvshmem.json"):
        if not (source / name).is_file():
            errors.append(f"{source / name}: missing")
    return errors


def _require_stage(out: Path) -> dict:
    errors = check_stage(out)
    if errors:
        raise BuildError(
            "the NVSHMEM build in " + str(out) + " is not usable:\n  " + "\n  ".join(errors)
        )
    return stage_pin(out)


def rewrite_binaries(entries, out: Path) -> tuple[list[tuple[str, str, str]], int]:
    """Point every libnvshmem_host entry of a PyInstaller binaries TOC at the build in ``out``."""
    pin = _require_stage(out)
    built = str((out / "lib" / pin["soname"]).resolve())
    rewritten, swapped = [], 0
    for dest, src, kind in entries:
        if LIBRARY_NAME.match(Path(str(dest).replace("\\", "/")).name):
            rewritten.append((dest, built, kind))
            swapped += 1
        else:
            rewritten.append((dest, src, kind))
    if not swapped:
        raise BuildError(
            "LOCALSR_NVSHMEM_BUILD is set, but the worker collected no libnvshmem_host library to replace"
        )
    return rewritten, swapped


def is_replaced_metadata(dest: str) -> bool:
    """Whether a bundled data path is the replaced wheel's dist-info (its EULA licence file)."""
    return bool(REPLACED_METADATA.match(str(dest).replace("\\", "/")))


def licence_datas(out: Path) -> list[tuple[str, str]]:
    """PyInstaller datas that ship NVSHMEM's licence texts and BUILD-INFO beside the library."""
    pin = _require_stage(out)
    source = out / "source"
    return [
        (str((source / name).resolve()), LIBRARY_DESTINATION)
        for name in (*pin["notice_files"], "BUILD-INFO.txt")
    ]


def _is_elf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) == b"\x7fELF"
    except OSError:
        return False


def check_tree(tree: Path, out: Path) -> list[str]:
    """Why ``tree`` does not ship exactly the build in ``out`` with its notices, or []."""
    pin = stage_pin(out)
    errors = check_stage(out)
    record = (
        json.loads((out / "build.json").read_text(encoding="utf-8"))
        if (out / "build.json").is_file()
        else {}
    )
    expected = record.get("build_id")
    found = []
    torch_libs = []
    for path in sorted(tree.rglob("*")):
        rel = path.relative_to(tree).as_posix()
        if path.is_dir() and not path.is_symlink():
            if re.match(r"nvidia_nvshmem_cu[0-9]+-.*\.dist-info$", path.name):
                errors.append(
                    f"{rel}: the wheel's metadata (CUDA Toolkit EULA licence) still ships"
                )
            continue
        if path.name == "libtorch_nvshmem.so" and _is_elf(path.resolve()):
            torch_libs.append(path)
        if LIBRARY_NAME.match(path.name):
            real = path.resolve()
            if not real.is_file() or not _is_elf(real):
                errors.append(f"{rel}: not an ELF file")
                continue
            found.append(rel)
            build_id = elf_info(real).build_id
            if not expected or build_id != expected:
                errors.append(f"{rel}: build-id {build_id}, not the source build's {expected}")
            if pin["nvidia_build_marker"].encode() in real.read_bytes():
                errors.append(f"{rel}: carries NVIDIA's own build path")
        elif OTHER_NVSHMEM.match(path.name) and _is_elf(path.resolve()):
            errors.append(f"{rel}: an NVSHMEM binary the source build does not provide")
    if not found:
        errors.append(
            f"{tree}: no libnvshmem_host library (torch's CUDA build cannot load without it)"
        )
    for torch_lib in torch_libs:
        for rel in found:
            errors += check_library((tree / rel).resolve(), pin, torch_lib=torch_lib)
    notice_dirs = {
        (tree / rel).parent.parent if (tree / rel).parent.name == "lib" else (tree / rel).parent
        for rel in found
        if "nvidia/nvshmem/" in rel
    }
    for directory in sorted(notice_dirs):
        errors += _notice_errors(directory, [*pin["notice_files"], "BUILD-INFO.txt"])
    if found and not notice_dirs:
        errors.append(f"{tree}: no nvidia/nvshmem/ folder with NVSHMEM's licence texts")
    return sorted(set(errors), key=errors.index)


# --- Build ------------------------------------------------------------------------------


def run(command: list[str], **kwargs) -> None:
    print("+ " + " ".join(command), flush=True)
    subprocess.run(command, check=True, **kwargs)


def download(url: str, destination: Path, expected: str) -> None:
    if destination.is_file() and sha256(destination) == expected:
        print(f"build_nvshmem: {destination} already has the pinned SHA-256")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    for attempt in range(1, 6):
        try:
            with urllib.request.urlopen(url, timeout=300) as response, partial.open("wb") as handle:
                shutil.copyfileobj(response, handle)
            break
        except OSError as error:
            if attempt == 5:
                raise BuildError(f"cannot download {url}: {error}") from error
            time.sleep(10 * attempt)
    actual = sha256(partial)
    if actual != expected:
        partial.unlink()
        raise BuildError(f"{url} has SHA-256 {actual}, pinned {expected}")
    partial.replace(destination)
    print(f"build_nvshmem: {destination.name}, SHA-256 {actual} as pinned")


def install_cuda(pin: dict, work: Path) -> None:
    """NVIDIA's CUDA compiler and headers from its Ubuntu 22.04 repository, at pinned versions."""
    cuda = pin["cuda"]
    keyring = work / cuda["keyring"]
    download(f"{cuda['repository']}/{cuda['keyring']}", keyring, cuda["keyring_sha256"])
    run(["sudo", "dpkg", "-i", str(keyring)])
    packages = [*cuda["packages"], "ninja-build", "build-essential"]
    for attempt in range(1, 4):
        try:
            run(["sudo", "apt-get", "-o", "Acquire::Retries=3", "update", "-qq"])
            run(
                [
                    "sudo",
                    "apt-get",
                    "-o",
                    "Acquire::Retries=3",
                    "install",
                    "-y",
                    "-qq",
                    "--no-install-recommends",
                    *packages,
                ],
                env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
            )
            return
        except subprocess.CalledProcessError:
            if attempt == 3:
                raise
            time.sleep(30)


def build(out: Path, pin_path: Path = PIN) -> None:
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise BuildError("builds only on Linux x86_64 (the ubuntu-22.04 runner)")
    libc = os.confstr("CS_GNU_LIBC_VERSION") if hasattr(os, "confstr") else ""
    if libc != "glibc 2.35":
        raise BuildError(
            f"build on glibc 2.35 (Ubuntu 22.04) so the AppImage's floor holds, not {libc}"
        )
    pin = load_pin(pin_path)
    errors = validate_pin(pin)
    if errors:
        raise BuildError("bad pin: " + "; ".join(errors))
    work = Path(os.environ.get("LOCALSR_NVSHMEM_WORK") or tempfile.mkdtemp(prefix="nvshmem-"))
    source_out = out / "source"
    source_out.mkdir(parents=True, exist_ok=True)
    (out / "lib").mkdir(parents=True, exist_ok=True)
    install_cuda(pin, work)
    tarball = source_out / tarball_name(pin)
    download(pin["url"], tarball, pin["sha256"])
    src, build_dir = work / "src", work / "build"
    shutil.rmtree(src, ignore_errors=True)
    shutil.rmtree(build_dir, ignore_errors=True)
    src.mkdir(parents=True)
    run(["tar", "-xzf", str(tarball), "-C", str(src), "--strip-components=1"])

    cuda_home = pin["cuda"]["home"]
    environment = {
        **os.environ,
        "CUDA_HOME": cuda_home,
        "PATH": f"{cuda_home}/bin:{os.environ['PATH']}",
    }
    # NVSHMEM's device sub-project reads its options from the environment, not from these -D flags.
    for argument in pin["cmake_args"]:
        match = re.fullmatch(r"-D(NVSHMEM_[A-Z0-9_]+)=(.*)", argument)
        if match:
            environment[match.group(1)] = match.group(2)
    run(["cmake", "-S", str(src), "-B", str(build_dir), *pin["cmake_args"]], env=environment)
    jobs = os.environ.get("LOCALSR_NVSHMEM_JOBS") or str(os.cpu_count() or 2)
    start = time.time()
    run(
        ["cmake", "--build", str(build_dir), "--target", "nvshmem_host", "-j", jobs],
        env=environment,
    )
    minutes = (time.time() - start) / 60
    candidates = sorted(build_dir.rglob(pin["soname"]))
    if not candidates:
        raise BuildError(f"the build produced no {pin['soname']}")
    lib = out / "lib" / pin["soname"]
    shutil.copy2(candidates[0].resolve(), lib)

    for name in pin["notice_files"]:
        shutil.copy2(src / name, source_out / name)
    shutil.copy2(Path(__file__).resolve(), source_out / "build_nvshmem.py")
    shutil.copy2(pin_path, source_out / "nvshmem.json")
    nvcc = (
        subprocess.run(
            [f"{cuda_home}/bin/nvcc", "--version"], capture_output=True, text=True, check=False
        )
        .stdout.strip()
        .splitlines()
    )
    gcc = subprocess.run(["gcc", "--version"], capture_output=True, text=True, check=False).stdout
    os_name = "Linux"
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        found = re.search(r'^PRETTY_NAME="?([^"\n]*)', os_release.read_text(), re.M)
        os_name = found.group(1) if found else os_name
    (source_out / "BUILD-INFO.txt").write_text(
        "\n".join(
            [
                f"NVSHMEM {pin['version']} host library for the LocalSR Linux CUDA AppImage",
                f"Source: {pin['url']} (tag {pin['tag']}, commit {pin['commit']}, SHA-256 {pin['sha256']}),",
                "  NVIDIA's Apache-2.0 release; unmodified.",
                f"Built on: {os_name}, {libc}, {gcc.splitlines()[0] if gcc else 'gcc'}",
                f"CUDA compiler: {nvcc[-1] if nvcc else 'nvcc'} from {pin['cuda']['repository']}",
                f"  ({', '.join(pin['cuda']['packages'])})",
                f"Configure: cmake -S nvshmem-{pin['tag']} -B build {' '.join(pin['cmake_args'])}",
                "  (every -DNVSHMEM_* option is also set in the environment for the device sub-project)",
                f"Build: cmake --build build --target nvshmem_host; shipped as {pin['soname']}, unchanged",
                f"Build time: {minutes:.0f} min with -j{jobs}",
                f"It replaces the {pin['replaces_wheel']} wheel's copy in the frozen worker (tauri_worker.spec).",
                "To rebuild or modify it: run scripts/build_nvshmem.py build OUT on Ubuntu 22.04 with this pin",
                "and put OUT/lib/libnvshmem_host.so.3 in place of both copies in the extracted AppImage.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    info = elf_info(lib)
    (out / "build.json").write_text(
        json.dumps(
            {
                "version": pin["version"],
                "tag": pin["tag"],
                "commit": pin["commit"],
                "soname": info.soname,
                "sha256": sha256(lib),
                "build_id": info.build_id,
                "size": lib.stat().st_size,
                "exports": len(info.defined),
                "cuda": pin["cuda"]["version"],
                "minutes": round(minutes, 1),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    if not os.environ.get("LOCALSR_NVSHMEM_WORK"):
        shutil.rmtree(work, ignore_errors=True)
    print(f"build_nvshmem: {lib} ({lib.stat().st_size} bytes, {minutes:.0f} min)")


# --- CLI --------------------------------------------------------------------------------


def _report(errors: list[str], ok: str) -> int:
    for error in errors:
        print(f"::error::build_nvshmem: {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"build_nvshmem: {ok}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--pin",
        type=Path,
        default=PIN,
        help="the pin to fetch or build (default packaging/linux/nvshmem.json); the checks "
        "read the pin a build names in its source/nvshmem.json",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version")
    fetch = commands.add_parser("fetch")
    fetch.add_argument("file", type=Path)
    build_parser = commands.add_parser("build")
    build_parser.add_argument("out", type=Path)
    stage = commands.add_parser("check-stage")
    stage.add_argument("out", type=Path)
    stage.add_argument("--torch-lib", type=Path)
    tree = commands.add_parser("check-tree")
    tree.add_argument("tree", type=Path)
    tree.add_argument("out", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.pin.resolve() not in {path.resolve() for path in PINS}:
        parser.error(f"--pin must be one of {', '.join(str(p.relative_to(ROOT)) for p in PINS)}")
    pin = load_pin(arguments.pin)

    if arguments.command == "version":
        print(f"{pin['version']} ({pin['tag']})")
        return 0
    if arguments.command == "fetch":
        download(pin["url"], arguments.file, pin["sha256"])
        return 0
    if arguments.command == "build":
        build(arguments.out, arguments.pin)
        return main(["check-stage", str(arguments.out)])
    if arguments.command == "check-stage":
        pin = stage_pin(arguments.out)
        errors = check_stage(arguments.out, torch_lib=arguments.torch_lib)
        record = arguments.out / "build.json"
        detail = record.read_text(encoding="utf-8").strip() if record.is_file() else ""
        return _report(
            errors, f"{arguments.out} is NVSHMEM {pin['tag']} built from source: {detail}"
        )
    pin = stage_pin(arguments.out)
    errors = check_tree(arguments.tree, arguments.out)
    return _report(
        errors, f"{arguments.tree} ships the source-built NVSHMEM {pin['tag']} and its notices"
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BuildError as error:
        print(f"::error::build_nvshmem: {error}", file=sys.stderr)
        sys.exit(1)
