"""One real file per library in the frozen macOS engine (scripts/collapse_engine_links.py)."""

import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import collapse_engine_links as collapse_module  # noqa: E402
import prepare_engine_payload  # noqa: E402

symlinks = pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
BIG = b"L" * 4096


def engine_with_links(tmp_path: Path) -> Path:
    """What PyInstaller writes on macOS: the library in its package, a link at the top."""
    engine = tmp_path / "engine"
    internal = engine / "_internal"
    (engine / "localsr-worker").parent.mkdir(parents=True)
    (engine / "localsr-worker").write_bytes(b"worker")
    for package in ("torch/lib", "numpy/.dylibs", "av/.dylibs"):
        (internal / package).mkdir(parents=True)
    (internal / "torch/lib/libtorch_cpu.dylib").write_bytes(BIG)
    (internal / "numpy/.dylibs/libopenblas.dylib").write_bytes(BIG + b"2")
    (internal / "av/.dylibs/libavcodec.dylib").write_bytes(BIG + b"3")
    (internal / "libtorch_cpu.dylib").symlink_to("torch/lib/libtorch_cpu.dylib")
    (internal / "libopenblas.dylib").symlink_to("numpy/.dylibs/libopenblas.dylib")
    (internal / "libavcodec.dylib").symlink_to("av/.dylibs/libavcodec.dylib")
    (internal / "base_library.zip").write_bytes(b"zip")
    return engine


def regular_files(engine: Path) -> list[Path]:
    return [p for p in engine.rglob("*") if p.is_file() and not p.is_symlink()]


@symlinks
def test_a_library_is_collapsed_to_one_real_file_at_the_top(tmp_path: Path) -> None:
    internal = engine_with_links(tmp_path) / "_internal"
    relinked: list[tuple[str, int]] = []
    report = collapse_module.collapse(
        internal, relink=lambda path, depth: relinked.append((path.name, depth))
    )
    assert report["moved"] == 2
    assert report["bytes"] == len(BIG) + len(BIG) + 1
    for name, content in (("libtorch_cpu.dylib", BIG), ("libopenblas.dylib", BIG + b"2")):
        top = internal / name
        assert top.is_file() and not top.is_symlink()
        assert top.read_bytes() == content
    assert not (internal / "torch/lib/libtorch_cpu.dylib").exists()
    assert not (internal / "numpy/.dylibs/libopenblas.dylib").exists()
    # Each moved library says how deep it sat, to turn its rpath around.
    assert sorted(relinked) == [("libopenblas.dylib", 2), ("libtorch_cpu.dylib", 2)]


@symlinks
def test_libraries_the_codec_policy_judges_by_package_path_stay_linked(tmp_path: Path) -> None:
    internal = engine_with_links(tmp_path) / "_internal"
    collapse_module.collapse(internal)
    link = internal / "libavcodec.dylib"
    assert link.is_symlink()
    assert (internal / "av/.dylibs/libavcodec.dylib").read_bytes() == BIG + b"3"


@symlinks
def test_a_second_name_follows_the_library_and_a_link_beside_it_is_left(tmp_path: Path) -> None:
    internal = engine_with_links(tmp_path) / "_internal"
    (internal / "libtorch_cpu.2.dylib").symlink_to("libtorch_cpu.dylib")
    (internal / "torch/lib/alias.dylib").symlink_to("libtorch_cpu.dylib")
    # PyInstaller's libfoo.so -> libfoo.so.1 inside the top folder stays as it is.
    (internal / "libz.1.dylib").write_bytes(b"z")
    (internal / "libz.dylib").symlink_to("libz.1.dylib")
    collapse_module.collapse(internal)
    assert (internal / "libtorch_cpu.dylib").read_bytes() == BIG
    assert (internal / "libtorch_cpu.2.dylib").resolve() == (internal / "libtorch_cpu.dylib")
    assert (internal / "libz.dylib").is_symlink()
    # Nothing is left dangling.
    assert not [p for p in internal.rglob("*") if p.is_symlink() and not p.exists()]


@symlinks
def test_collapsing_twice_changes_nothing(tmp_path: Path) -> None:
    internal = engine_with_links(tmp_path) / "_internal"
    collapse_module.collapse(internal)
    assert collapse_module.collapse(internal)["moved"] == 0


@symlinks
@pytest.mark.parametrize("kind", ["absolute", "outside", "dangling", "directory"])
def test_a_link_the_build_did_not_make_is_refused_and_nothing_moves(
    tmp_path: Path, kind: str
) -> None:
    engine = engine_with_links(tmp_path)
    internal = engine / "_internal"
    outside = tmp_path / "outside.dylib"
    outside.write_bytes(b"secret")
    bad = internal / "libbad.dylib"
    if kind == "absolute":
        bad.symlink_to(outside)
    elif kind == "outside":
        bad.symlink_to("../../outside.dylib")
    elif kind == "dangling":
        bad.symlink_to("torch/lib/missing.dylib")
    else:
        bad.symlink_to("torch/lib")
    with pytest.raises(ValueError, match="engine|link|file"):
        collapse_module.collapse(internal)
    assert (internal / "libtorch_cpu.dylib").is_symlink()
    assert (internal / "torch/lib/libtorch_cpu.dylib").is_file()
    assert outside.read_bytes() == b"secret"


@symlinks
def test_the_payload_no_longer_carries_each_library_twice(tmp_path: Path) -> None:
    """The updater package archives links as the regular files they point to (every
    shipped updater refuses any other entry), so only one real file keeps it small."""
    engine = engine_with_links(tmp_path)
    before = prepare_engine_payload.prepare(
        engine, tmp_path / "before", "p", backend="MPS", worker="localsr-worker", engine_id="e-1"
    )
    first = json.loads(before.read_text())
    collapse_module.collapse(engine / "_internal")
    after = prepare_engine_payload.prepare(
        engine, tmp_path / "after", "p", backend="MPS", worker="localsr-worker", engine_id="e-1"
    )
    second = json.loads(after.read_text())
    assert first["unpacked_bytes"] - second["unpacked_bytes"] == 2 * len(BIG) + 1
    assert first["file_count"] - second["file_count"] == 2
    # Only the library the policy keeps by its package path is still a link to dereference.
    left = [p for p in engine.rglob("*") if p.is_symlink()]
    assert [p.name for p in left] == ["libavcodec.dylib"]
    assert second["file_count"] == len(regular_files(engine)) + len(left)


OTOOL_RPATH = """x:
Load command 9
          cmd LC_RPATH
      cmdsize 32
         path @loader_path/../.. (offset 12)
Load command 10
          cmd LC_RPATH
      cmdsize 40
         path /opt/gfortran/lib (offset 12)
"""
OTOOL_DEPS = """x:
\t@rpath/libx.dylib (compatibility version 0.0.0, current version 0.0.0)
\t@rpath/libc10.dylib (compatibility version 0.0.0, current version 0.0.0)
\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1351.0.0)
"""


def test_otool_output_gives_rpaths_and_dependencies_without_the_own_name() -> None:
    rpaths, dependencies = collapse_module.parse_otool(
        OTOOL_RPATH, OTOOL_DEPS, "x:\n@rpath/libx.dylib\n"
    )
    assert rpaths == ["@loader_path/../..", "/opt/gfortran/lib"]
    assert dependencies == ["@rpath/libc10.dylib", "/usr/lib/libSystem.B.dylib"]


def test_a_moved_library_gets_the_rpath_of_the_top_and_a_new_signature(tmp_path: Path) -> None:
    library = tmp_path / "libx.dylib"
    library.write_bytes(b"\xcf\xfa\xed\xfe" + b"\0" * 8)
    calls: list[list[str]] = []
    collapse_module.macho_relink(
        library,
        2,
        otool=lambda flag, path: OTOOL_RPATH,
        run=lambda command, **kwargs: calls.append(command),
    )
    assert [c[0:2] for c in calls] == [
        ["install_name_tool", "-delete_rpath"],
        ["install_name_tool", "-add_rpath"],
        ["codesign", "--force"],
    ]
    assert calls[0][2] == "@loader_path/../.."
    assert calls[1][2] == "@loader_path"
    # A file that is no Mach-O, or has no such rpath, is left alone.
    other = tmp_path / "data.dylib"
    other.write_bytes(b"text")
    collapse_module.macho_relink(other, 2, run=lambda *a, **k: pytest.fail("no change expected"))
    calls.clear()
    collapse_module.macho_relink(
        library,
        1,
        otool=lambda flag, path: OTOOL_RPATH,
        run=lambda command, **kwargs: calls.append(command),
    )
    assert calls == []


def test_a_dependency_no_rpath_reaches_is_reported(tmp_path: Path) -> None:
    internal = tmp_path / "_internal"
    (internal / "pkg").mkdir(parents=True)
    consumer = internal / "pkg/mod.so"
    consumer.write_bytes(b"\xcf\xfa\xed\xfe" + b"\0" * 8)
    (internal / "libc10.dylib").write_bytes(b"x")

    def listing(rpath: str):
        def otool(flag: str, path: Path) -> str:
            if flag == "-l":
                return f"x:\n          cmd LC_RPATH\n      cmdsize 32\n         path {rpath} (offset 12)\n"
            if flag == "-L":
                return "x:\n\t@rpath/libc10.dylib (compatibility version 0.0.0)\n"
            return "x:\n"

        return otool

    assert collapse_module.unresolved_dependencies(internal, listing("@loader_path/..")) == set()
    assert collapse_module.unresolved_dependencies(internal, listing("@loader_path/../..")) == {
        ("pkg/mod.so", "@rpath/libc10.dylib")
    }


def test_the_worker_spec_collapses_the_links_on_macos() -> None:
    tree = ast.parse((ROOT / "packaging/tauri_worker.spec").read_text(encoding="utf-8"))
    guarded = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and "darwin" in ast.dump(node.test)
        and "collapse_and_check" in ast.dump(node)
    ]
    assert guarded, "the spec must call collapse_engine_links.collapse_and_check on macOS"
