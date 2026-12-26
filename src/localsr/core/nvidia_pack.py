"""User-installed TensorRT wheels. No NVIDIA payload is distributed with LocalSR."""

import hashlib
import json
import os
import platform
import shutil
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen

VERSION = "10.16.1.11"
LICENCE_URL = "https://docs.nvidia.com/deeplearning/tensorrt/10.x.x/reference/sla.html"
WHEEL_LICENCE_URL = (
    "https://github.com/NVIDIA/TensorRT/blob/d0faf303ba766f20cd9fd8c413a112fc2e5a397b/"
    "python/packaging/libs_wheel/LICENSE.txt"
)
AGREEMENTS = (
    {
        "name": "NVIDIA TensorRT SDK License Agreement",
        "version": "base agreement dated 24 May 2021; TensorRT supplement dated 25 Feb 2021",
        "url": LICENCE_URL,
    },
    {
        "name": "NVIDIA Software License Agreement for TensorRT wheels",
        "version": "NVIDIA/TensorRT LICENSE.txt at commit d0faf303ba766f20cd9fd8c413a112fc2e5a397b",
        "url": WHEEL_LICENCE_URL,
    },
)
CONSENT = f"TensorRT-SLA-{VERSION}"
ROOT_ENV = "LOCALSR_NVIDIA_PACK_DIR"
INDEX = "https://pypi.nvidia.com"
# A verified download waiting for the desktop to stop the engine and swap it in.
STAGED = "staged"


@dataclass(frozen=True)
class Wheel:
    package: str
    filename: str
    sha256: str
    size: int

    @property
    def url(self) -> str:
        return f"{INDEX}/{self.package}/{self.filename}"


# Published SHA-256 links from NVIDIA's simple index, sizes from HEAD requests.
# Only the release worker's CPython 3.11 / CUDA 13 ABI is supported.
_PINS = {
    "linux": (
        (
            "libs",
            "py3-none-manylinux_2_28_x86_64",
            "91142c8ab3c58bed213cf1a563a6eb4e4f0ac529d05b5f909073acece0e3b712",
            3728705565,
        ),
        (
            "bindings",
            "cp311-none-manylinux_2_28_x86_64",
            "f986d47980d042cc126506a9b84586e55ad13737a7a46826fe45457c04d66294",
            1346363,
        ),
    ),
    "win32": (
        (
            "libs",
            "py3-none-win_amd64",
            "96262c3e8c64a45abd29aa3482d99480fac6845bd420b6de125699bb1ae365ff",
            1911173812,
        ),
        (
            "bindings",
            "cp311-none-win_amd64",
            "483a58b8cf3a7e97d66d7245084d08f9ee9cd19d09210305ed43b34fbb721f7c",
            963765,
        ),
    ),
}


def _torch_is_cuda12() -> bool:
    torch = sys.modules.get("torch")
    if torch is not None:
        cuda_ver = str(getattr(getattr(torch, "version", None), "cuda", None) or "")
        torch_ver = str(getattr(torch, "__version__", "") or "").lower()
        return cuda_ver.startswith("12.") or "+cu12" in torch_ver
    try:
        from importlib.metadata import PackageNotFoundError, version

        torch_ver = version("torch").lower()
    except PackageNotFoundError:
        return False
    return "+cu12" in torch_ver


def platform_wheels() -> tuple[Wheel, ...]:
    if sys.version_info[:2] != (3, 11) or platform.machine().lower() not in ("amd64", "x86_64"):
        return ()
    # The Linux CUDA 12 (Legacy) worker's PyTorch is built for CUDA 12: these wheels are not.
    if _torch_is_cuda12():
        return ()
    return tuple(
        Wheel(f"tensorrt-cu13-{part}", f"tensorrt_cu13_{part}-{VERSION}-{tag}.whl", digest, size)
        for part, tag, digest, size in _PINS.get(sys.platform, ())
    )


def pack_root() -> Path | None:
    value = os.environ.get(ROOT_ENV)
    return Path(value) if value and Path(value).is_absolute() else None


def installed(root: Path) -> bool:
    """Check the consent receipt and extracted wheel inventory without network I/O."""
    return _valid_runtime(root / "runtime")


def _valid_runtime(runtime: Path) -> bool:
    wheels = platform_wheels()
    if not wheels:
        return False
    try:
        marker = json.loads((runtime / "consent.json").read_text(encoding="utf-8"))
        if (
            marker["consent"] != CONSENT
            or marker["licences"] != [LICENCE_URL, WHEEL_LICENCE_URL]
            or marker["wheels"] != [w.sha256 for w in wheels]
        ):
            return False
        if "accepted_at" in marker:
            accepted_at = marker["accepted_at"]
            if (
                not isinstance(accepted_at, str)
                or datetime.fromisoformat(accepted_at).tzinfo is None
            ):
                return False
        if "agreements" in marker and marker["agreements"] != list(AGREEMENTS):
            return False
        files = marker["files"]
        for name, expected in files.items():
            path = runtime / name
            stat = path.stat()
            if not path.is_file() or [stat.st_size, stat.st_mtime_ns] != expected:
                return False
        return bool(files)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _download(wheel: Wheel, path: Path, progress: Callable[[int], None] | None = None) -> None:
    digest = hashlib.sha256()
    size = 0
    with urlopen(wheel.url, timeout=60) as response, path.open("wb") as target:
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > wheel.size:
                raise ValueError("NVIDIA wheel size mismatch")
            digest.update(chunk)
            target.write(chunk)
            if progress is not None:
                progress(len(chunk))
    if size != wheel.size or digest.hexdigest() != wheel.sha256:
        raise ValueError("NVIDIA wheel size or hash mismatch")


def fetch(root: Path, consent: str, progress: Callable[[int, int], None] | None = None) -> None:
    """Download, verify and extract the wheels into ``staged`` without touching ``runtime``.

    The running engine keeps the active runtime open (Windows locks its DLLs), so only
    ``activate`` swaps the folders, after the desktop has stopped the engine.
    """
    if consent != CONSENT:
        raise ValueError("Accept the NVIDIA TensorRT licence before installing")
    wheels = platform_wheels()
    if not wheels:
        raise ValueError("NVIDIA pack requires a Windows or Linux x64 CPython 3.11 worker")
    root.mkdir(parents=True, exist_ok=True)
    # A killed earlier attempt leaves its temporary folder behind; only one install runs
    # at a time, so every install-* folder found here is stale.
    for stale in root.glob("install-*"):
        if stale.is_dir():
            shutil.rmtree(stale, ignore_errors=True)
    staged = root / STAGED
    if installed(root):
        shutil.rmtree(staged, ignore_errors=True)
        return
    if _valid_runtime(staged):
        return
    if staged.exists():
        shutil.rmtree(staged)
    total = sum(w.size for w in wheels)
    done = 0

    def advance(count: int) -> None:
        nonlocal done
        done += count
        if progress is not None:
            progress(done, total)

    if progress is not None:
        progress(0, total)
    # The verified wheel is extracted unmodified, including its licence and dist-info.
    # A sibling temporary directory ensures incomplete downloads are never activated.
    with tempfile.TemporaryDirectory(prefix="install-", dir=root) as temp:
        stage = Path(temp) / "runtime"
        stage.mkdir()
        files = {}
        for wheel in wheels:
            archive = Path(temp) / wheel.filename
            if shutil.disk_usage(root).free < wheel.size:
                raise OSError("Not enough disk space for the NVIDIA wheel")
            _download(wheel, archive, advance)
            with zipfile.ZipFile(archive) as zipped:
                if shutil.disk_usage(root).free < sum(m.file_size for m in zipped.infolist()):
                    raise OSError("Not enough disk space to extract the NVIDIA wheel")
                zipped.extractall(stage)
                for member in zipped.infolist():
                    if not member.is_dir():
                        stat = (stage / member.filename).stat()
                        files[member.filename] = [stat.st_size, stat.st_mtime_ns]
            archive.unlink()
        (stage / "consent.json").write_text(
            json.dumps(
                {
                    "consent": consent,
                    "accepted_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "licences": [LICENCE_URL, WHEEL_LICENCE_URL],
                    "agreements": [dict(entry) for entry in AGREEMENTS],
                    "wheels": [w.sha256 for w in wheels],
                    "files": files,
                }
            ),
            encoding="utf-8",
        )
        stage.rename(staged)


def activate(root: Path) -> None:
    """Swap a verified staged download in. The desktop stops the engine around this."""
    staged = root / STAGED
    if installed(root) and not staged.exists():
        return
    if not _valid_runtime(staged):
        raise ValueError("No verified NVIDIA pack download to activate")
    _remove_active(root)
    staged.rename(root / "runtime")


def install(root: Path, consent: str) -> None:
    fetch(root, consent)
    activate(root)


def _remove_active(root: Path) -> None:
    for name in ("runtime", "engines"):
        path = root / name
        if path.exists():
            shutil.rmtree(path)


def remove(root: Path) -> None:
    _remove_active(root)
    if (root / STAGED).exists():
        shutil.rmtree(root / STAGED)
    for stage in root.glob("install-*"):
        if stage.is_dir():
            shutil.rmtree(stage)


def _print_progress() -> Callable[[int, int], None]:
    """One JSON line per step on stdout; the desktop shows it and can stop the helper."""
    last = [-1.0]

    def report(done: int, total: int) -> None:
        now = time.monotonic()
        if done < total and now - last[0] < 0.25:
            return
        last[0] = now
        print(json.dumps({"downloaded": done, "total": total}), flush=True)

    return report


def main(args: list[str]) -> int:
    """The desktop invokes this helper only for an explicit Settings action."""
    action, *remaining = args
    root = pack_root()
    if root is None:
        raise ValueError("Missing NVIDIA pack directory")
    if action == "status":
        wheels = platform_wheels()
        print(
            json.dumps(
                {
                    "supported": bool(wheels),
                    "present": (
                        (root / "runtime").exists()
                        or (root / "engines").exists()
                        or (root / STAGED).exists()
                        or any(root.glob("install-*"))
                    ),
                    "installed": installed(root),
                    "size": sum(w.size for w in wheels),
                    "consent": CONSENT,
                }
            )
        )
    elif action == "install" and len(remaining) == 1:
        install(root, remaining[0])
    elif action == "fetch" and len(remaining) == 1:
        fetch(root, remaining[0], _print_progress())
    elif action == "activate" and not remaining:
        activate(root)
    elif action == "remove" and not remaining:
        remove(root)
    else:
        raise ValueError("Invalid NVIDIA pack action")
    return 0
