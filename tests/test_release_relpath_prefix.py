"""Release checks strip only a leading "./" from paths, never the dot of a dot folder."""

from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import verify_prepared_release  # noqa: E402
import verify_shipped_binaries  # noqa: E402


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("./Contents/Resources/engine/_internal/x.dylib", "engine/_internal/x.dylib"),
        ("././engine/localsr-worker", "engine/localsr-worker"),
        (".dylibs/libomp.dylib", ".dylibs/libomp.dylib"),
        ("./.DirIcon", ".DirIcon"),
        ("..hidden/file", "..hidden/file"),
    ],
)
def test_normalize_relpath_strips_only_a_leading_dot_slash(raw: str, expected: str) -> None:
    assert verify_shipped_binaries.normalize_relpath(raw) == expected


def _tar(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def test_source_bundle_takes_only_the_real_notices_file(tmp_path: Path, monkeypatch) -> None:
    """`./.THIRD_PARTY_NOTICES.md` is a hidden file, not the notices: lstrip("./") made it one."""
    checked: list[str] = []
    monkeypatch.setattr(verify_prepared_release, "verify_macos_x86_64_notices_text", checked.append)
    bundle = tmp_path / "source.tar.gz"
    rest = {
        "./extra-sources/libraw/LibRaw-0.21.4.tar.gz": b"src",
        "./onnxruntime/ThirdPartyNotices.txt": b"ort",
    }
    _tar(bundle, {"./.THIRD_PARTY_NOTICES.md": b"hidden", **rest})
    with pytest.raises(ValueError, match="missing THIRD_PARTY_NOTICES.md"):
        verify_prepared_release.verify_macos_x86_64_source_bundle(bundle)
    _tar(bundle, {"./THIRD_PARTY_NOTICES.md": b"notices", **rest})
    verify_prepared_release.verify_macos_x86_64_source_bundle(bundle)
    assert checked == ["notices"]
