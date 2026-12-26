"""The Windows licence page: LICENSE-WINDOWS.txt in the installers, the install and the zips.

Microsoft's Visual C++ runtime licence (Visual Studio 2022, section 4, Distribution
Requirements) asks that end users agree to terms protecting the runtime files. The NSIS
installers show LICENSE-WINDOWS.txt as an "I Agree" page; the portable zips carry it with a
README line. The page must not restrict LocalSR's own AGPL code (AGPL-3.0 sections 9 and 10).
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "packaging/windows/LICENSE-WINDOWS.txt"
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
sys.path.insert(0, str(ROOT / "scripts"))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = _load("build_tauri_preview")
smoke = _load("smoke_tauri_installer")
msix = _load("prepare_windows_msix")
import make_portable_zip as portable  # noqa: E402


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _bullets(text: str) -> list[str]:
    return [_flat(item) for item in re.split(r"\n- ", text)[1:]]


def test_terms_name_the_agpl_the_notices_and_scope_microsofts_terms_to_its_files() -> None:
    raw = TERMS.read_bytes()
    # Plain ASCII: Tauri adds a UTF-8 byte-order mark for NSIS, and nothing can be misread.
    raw.decode("ascii")
    text = _flat(raw.decode())
    for clause in (
        "GNU Affero General Public License, version 3 only (AGPL-3.0-only)",
        "LICENSE-EXCEPTIONS",
        "https://github.com/HerRei/local-upscale",
        "You do not have to accept the AGPL to install or run LocalSR.",
        "Nothing on this page restricts the rights the AGPL gives you in LocalSR's own code.",
        "Each one keeps its own licence.",
        "THIRD_PARTY_NOTICES.md",
        "apply only to the Microsoft Visual C++ runtime files",
        "They do not apply to LocalSR's own code or to any other component.",
        "vcruntime140*.dll, msvcp140*.dll, vcomp140.dll and concrt140.dll",
        "LocalSR is not made or endorsed by Microsoft.",
    ):
        assert clause in text, clause


def test_terms_are_the_ones_the_notices_pass_on_word_for_word() -> None:
    notice = NOTICES.read_text(encoding="utf-8")
    section = notice.split("**Terms for the Visual C++ runtime files.**", 1)[1].split("\n## ", 1)[0]
    page = TERMS.read_text(encoding="ascii").split("3. Microsoft Visual C++ runtime files", 1)[1]
    page_terms = _bullets(page.split("\nTHIRD_PARTY_NOTICES.md", 1)[0])
    assert page_terms == _bullets(section)
    assert len(page_terms) == 5
    for term in (
        "licensed, not sold",
        "reverse engineer",
        "stand-alone offering",
        "trademarks",
        "U.S. $5.00",
    ):
        assert any(term in item for item in page_terms), term


def test_windows_builds_show_it_as_the_installer_licence_page_and_install_it(
    monkeypatch, tmp_path: Path
) -> None:
    engine = tmp_path / "engine"
    engine.mkdir()
    config = tmp_path / "bundle.json"
    monkeypatch.setattr(build, "ENGINE_DIR", engine)
    monkeypatch.setattr(build, "CONFIG_PATH", config)
    monkeypatch.setattr(build, "windows_host", lambda: True)
    monkeypatch.setattr(build.sys, "platform", "win32")
    monkeypatch.setattr(build, "write_windows_installer_hooks", lambda **_: tmp_path / "hooks.nsh")
    build.write_bundle_overlay()
    bundle = json.loads(config.read_text(encoding="utf-8"))["bundle"]
    assert Path(bundle["licenseFile"]) == TERMS
    assert bundle["resources"][TERMS.as_posix()] == "LICENSE-WINDOWS.txt"
    # Elsewhere no licence page: on macOS Tauri would turn it into a DMG licence agreement.
    monkeypatch.setattr(build, "windows_host", lambda: False)
    monkeypatch.setattr(build.sys, "platform", "linux")
    build.write_bundle_overlay()
    bundle = json.loads(config.read_text(encoding="utf-8"))["bundle"]
    assert "licenseFile" not in bundle
    assert "LICENSE-WINDOWS.txt" not in bundle["resources"].values()


def test_the_nsis_template_turns_the_licence_file_into_an_i_agree_page() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    assert '!define LICENSE "{{license}}"' in template
    page = template.split('!if "${LICENSE}" != ""', 1)[1].split("!endif", 1)[0]
    assert '!insertmacro MUI_PAGE_LICENSE "${LICENSE}"' in page
    assert "SkipIfPassiveOrElevated" in page
    workflow = (ROOT / ".github/workflows/windows-installers.yml").read_text(encoding="utf-8")
    assert "scripts/build_tauri_preview.py" in workflow


def test_installer_smoke_refuses_an_install_without_the_licence_files(tmp_path: Path) -> None:
    repo_sources = {
        "LICENSE-WINDOWS.txt": TERMS,
        "RUST_CRATES_NOTICES.md": ROOT / "packaging/third-party/RUST_CRATES_NOTICES.md",
    }
    for name in smoke.WINDOWS_LICENCE_FILES:
        source = repo_sources.get(name, ROOT / name)
        (tmp_path / name).write_bytes(source.read_bytes())
    smoke.check_installed_windows_licences(tmp_path)
    (tmp_path / "RUST_CRATES_NOTICES.md").unlink()
    with pytest.raises(RuntimeError, match="RUST_CRATES_NOTICES.md"):
        smoke.check_installed_windows_licences(tmp_path)
    (tmp_path / "RUST_CRATES_NOTICES.md").write_bytes(
        repo_sources["RUST_CRATES_NOTICES.md"].read_bytes()
    )
    (tmp_path / "LICENSE-WINDOWS.txt").unlink()
    with pytest.raises(RuntimeError, match="LICENSE-WINDOWS.txt"):
        smoke.check_installed_windows_licences(tmp_path)


@pytest.mark.parametrize("engine", [True, False])
def test_every_windows_zip_carries_the_terms_and_says_so(tmp_path: Path, engine: bool) -> None:
    host = tmp_path / "localsr-next.exe"
    host.write_bytes(b"MZ host")
    folder = tmp_path / "stage" / "LocalSR-v1-Windows-CPU-x86_64-portable"
    engine_dir = None
    if engine:
        engine_dir = tmp_path / "engine"
        engine_dir.mkdir()
        (engine_dir / "localsr-worker.exe").write_bytes(b"MZ worker")
    portable.stage("windows", folder, host=host, engine=engine_dir)
    assert (folder / "LICENSE-WINDOWS.txt").read_bytes() == TERMS.read_bytes()
    readme = _flat((folder / portable.README_FILE).read_text(encoding="utf-8"))
    assert (
        "Microsoft Visual C++ runtime files in the engine is subject to the terms in LICENSE-WINDOWS.txt"
        in readme
    )
    assert "which apply only to those Microsoft files" in readme
    archive = tmp_path / "out.zip"
    portable.zip_folder(folder, archive, "windows")
    portable.check(archive)
    # A Windows zip without the file is refused.
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(bad, "w") as target:
        for item in source.infolist():
            if not item.filename.endswith("LICENSE-WINDOWS.txt"):
                target.writestr(item, source.read(item))
    with pytest.raises(SystemExit, match="LICENSE-WINDOWS.txt"):
        portable.check(bad)


def test_the_store_layout_carries_the_terms(tmp_path: Path) -> None:
    output = tmp_path / "preview"
    msix.prepare(output, "1.0.0.0")
    assert (output / "layout/LICENSE-WINDOWS.txt").read_bytes() == TERMS.read_bytes()
