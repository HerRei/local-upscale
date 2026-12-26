"""LocalSR's own licence from 0.7.0 on: the GNU AGPL v3 text, its section 7 terms in
LICENSE-EXCEPTIONS, the package metadata that names it, and the files that ship it.
`mobile/` and `integrations/` stay MIT."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPDX = "AGPL-3.0-only"
# https://www.gnu.org/licenses/agpl-3.0.txt, downloaded 2026-12-06 and kept byte for byte.
AGPL_SHA256 = "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"
COPYRIGHT = "Copyright (c) 2026 Hermes Reisner and LocalSR contributors"


def test_licence_is_the_unmodified_gnu_agpl_text() -> None:
    text = (ROOT / "LICENSE").read_bytes()
    assert hashlib.sha256(text).hexdigest() == AGPL_SHA256
    assert text.startswith(b"                    GNU AFFERO GENERAL PUBLIC LICENSE\n")


def test_package_metadata_names_the_same_licence() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    cargo = tomllib.loads((ROOT / "desktop/src-tauri/Cargo.toml").read_text(encoding="utf-8"))
    npm = json.loads((ROOT / "desktop/package.json").read_text(encoding="utf-8"))
    lock = json.loads((ROOT / "desktop/package-lock.json").read_text(encoding="utf-8"))
    tauri = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))

    assert pyproject["license"] == SPDX
    assert cargo["package"]["license"] == SPDX
    assert npm["license"] == SPDX
    assert lock["packages"][""]["license"] == SPDX
    assert tauri["bundle"]["license"] == SPDX
    assert {"LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md"} <= set(
        pyproject["license-files"]
    )


def test_mobile_app_and_plugins_keep_their_mit_licence() -> None:
    for folder in ("mobile", "integrations"):
        text = (ROOT / folder / "LICENSE").read_text(encoding="utf-8")
        assert text.startswith(f"MIT License\n\n{COPYRIGHT}\n"), folder
        assert "WITHOUT WARRANTY OF ANY KIND" in text


def test_exceptions_state_the_section_7_terms() -> None:
    text = " ".join((ROOT / "LICENSE-EXCEPTIONS").read_text(encoding="utf-8").split())

    assert COPYRIGHT.replace("(c)", "(C)") in text
    assert "GNU Affero General Public License, version 3 only" in text
    # The one additional permission: GPU and accelerator runtimes of exactly these vendors.
    permission = text.split("Additional permission under section 7", 1)[1].split("No other")[0]
    vendors = set(re.findall(r"\b(NVIDIA|Intel|Microsoft|AMD|Apple|Qualcomm|Google)\b", permission))
    assert vendors == {"NVIDIA", "Intel", "Microsoft", "AMD"}
    for runtime in (
        "CUDA",
        "cuDNN",
        "TensorRT",
        "MKL",
        "oneAPI",
        "DirectML",
        "ROCm",
        "HIP",
        "OpenVINO",
    ):
        assert runtime in permission
    assert "not part of the Corresponding Source" in permission
    # The owner's wording of 24 Dec 2026 for the Visual C++ runtime the Windows builds ship.
    assert (
        "- Microsoft: DirectML, and the Microsoft Visual C++ runtime libraries (vcruntime140, "
        "msvcp140, vcomp140, concrt140) as distributed by Microsoft;"
    ) in permission
    # No permission for third-party store copies.
    assert "App Store" in text and "Microsoft Store" in text
    for term in ("Section 7(b):", "Section 7(c):", "Section 7(e):"):
        assert term in text
    # Copies published under MIT stay MIT.
    assert "0.6.4" in text and "MIT licence" in text
    assert "mobile/" in text and "integrations/" in text


def test_the_notices_and_licensing_notes_mirror_the_vcpp_permission() -> None:
    wording = (
        "the Microsoft Visual C++ runtime libraries (vcruntime140, msvcp140, vcomp140, "
        "concrt140) as distributed by Microsoft"
    )
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    vcpp = notices.split("## Microsoft Visual C++ runtime redistribution notice", 1)[1]
    vcpp = " ".join(vcpp.split("\n## ", 1)[0].split())
    assert f'`LICENSE-EXCEPTIONS`) names these libraries: "{wording}"' in vcpp
    notes = " ".join((ROOT / "docs/licensing-media.md").read_text(encoding="utf-8").split())
    assert f'"DirectML, and {wording}"' in notes


def test_frozen_worker_carries_the_licence_and_its_exceptions() -> None:
    spec = (ROOT / "packaging/tauri_worker.spec").read_text(encoding="utf-8")
    for name in ("LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md"):
        assert f'(str(ROOT / "{name}"), "."),' in spec


def test_python_distributions_must_carry_the_exceptions() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "verify_python_package_data", ROOT / "scripts/verify_python_package_data.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "LICENSE-EXCEPTIONS" in module.REQUIRED_SUFFIXES


def test_mac_release_refuses_uncommitted_licence_files() -> None:
    """The source bundle archives the built commit, so what the app ships must be committed."""
    script = (ROOT / "scripts/release_macos_beta.sh").read_text(encoding="utf-8")
    check = re.search(r'git status --porcelain -- ([^)"]+)\)', script)
    assert check is not None
    paths = check.group(1).split()
    for name in ("LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md", "protocol"):
        assert name in paths
    # The Mac worker is frozen from the release Mac's environment, not from a lock file in
    # the repository, so the bundle records that environment.
    assert '--environment "$OUT/mac-environment.txt"' in script
