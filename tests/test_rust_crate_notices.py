"""Verification of third-party Rust crate notices, bundled frontend runtime notices,
and pre-tag legal/privacy/changelog disclosures (B1, N1, N2, N3, N6, 537/547)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "generate_rust_crate_notices.py"
RUST_NOTICES = ROOT / "packaging" / "third-party" / "RUST_CRATES_NOTICES.md"
CARGO_LOCK = ROOT / "desktop" / "src-tauri" / "Cargo.lock"
THIRD_PARTY_NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
DESKTOP_PACKAGE_JSON = ROOT / "desktop" / "package.json"
DESKTOP_PACKAGE_LOCK = ROOT / "desktop" / "package-lock.json"


def _collapse(text: str) -> str:
    return " ".join(text.split())


def test_rust_crates_notices_complete_and_offline_check_passes() -> None:
    # --check must succeed deterministically even in an environment without ~/.cargo/registry.
    offline_env = dict(os.environ, CARGO_HOME=str(ROOT / ".nonexistent-cargo-home"))
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--check", "--offline"],
        cwd=ROOT,
        env=offline_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"generate_rust_crate_notices.py --check failed:\n{proc.stderr}"

    text = RUST_NOTICES.read_text(encoding="utf-8")
    lock = tomllib.loads(CARGO_LOCK.read_text(encoding="utf-8"))
    external_crates = sorted(
        [(pkg["name"], pkg["version"]) for pkg in lock["package"] if pkg.get("source") is not None],
        key=lambda item: (item[0].lower(), item[1]),
    )
    assert len(external_crates) >= 500

    assert "## File-level copyleft crates (MPL-2.0)" in text
    assert "## Full Cargo.lock crate inventory" in text
    assert "## Per-crate attributions and copyright notices" in text
    assert "## Upstream NOTICE files" in text
    assert "## Verbatim upstream license texts" in text

    license_ids = set(re.findall(r"^### License text #(\d+)\b", text, flags=re.MULTILINE))
    assert len(license_ids) >= 200, "Expected deduplicated verbatim license text blocks"

    for name, version in external_crates:
        assert f"| `{name}` | `{version}` |" in text, f"Inventory table missing {name} {version}"
        pattern = re.compile(
            rf"^- `{re.escape(name)} {re.escape(version)}` .*?License texts?: ([^\n]+)$",
            flags=re.MULTILINE,
        )
        match = pattern.search(text)
        assert match is not None, f"Per-crate attribution section missing {name} {version}"
        refs = re.findall(r"#(\d+)", match.group(1))
        assert refs, f"No verbatim license text linked for {name} {version}"
        for ref in refs:
            assert ref in license_ids, f"{name} {version} references missing License text #{ref}"

    # Zero generic SPDX fallbacks, truncated Apache stubs, or repository-only attributions.
    for forbidden in (
        "SPDX:MIT",
        "SPDX:Apache-2.0",
        "SPDX:Zlib",
        "SPDX:MPL-2.0",
        "Upstream repository:",
        "Published crate:",
    ):
        assert forbidden not in text, (
            f"RUST_CRATES_NOTICES.md contains forbidden fallback {forbidden!r}"
        )

    for bm in re.finditer(
        r"^### License text #(\d+)\n\nApplies to: [^\n]+\n\n(`{4,})text\n(.*?)\n\2",
        text,
        flags=re.MULTILINE | re.DOTALL,
    ):
        lic_id, _, body = bm.groups()
        stripped = body.strip()
        if stripped.startswith("Apache License"):
            assert len(stripped) >= 5000, (
                f"License text #{lic_id} is a truncated Apache stub ({len(stripped)} chars)"
            )
            assert "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION" in stripped

    for webview_crate in (
        "webview2-com 0.39.1",
        "webview2-com-macros 0.8.1",
        "webview2-com-sys 0.39.1",
    ):
        assert f"- `{webview_crate}`" in text
        wv_match = re.search(
            rf"^- `{re.escape(webview_crate)}` .*?: ([^\n]+)$", text, flags=re.MULTILINE
        )
        assert wv_match is not None and "Copyright (c) 2021 Bill Avery" in wv_match.group(1)

    # Required verbatim copyright, permission, disclaimer, and upstream NOTICE checks.
    for required_snippet in (
        "Copyright (c) 2021 Bill Avery",
        "Copyright (c) Steven Sheldon",
        "Copyright 2026 Mads Marquart",
        "Copyright (c) 2024 Spxg",
        "Copyright (c) 2021 Nugine",
        "Copyright (c) 2017-2021 qDot",
        "Copyright (c) 2021 Tauri Apps Contributors",
        "Copyright (c) 2017 Szymon Wieloch",
        "Copyright (c) 2016 Prevoty, Inc. and jni-rs contributors",
        "Copyright (C) 2017-2023 Red Hat, Inc.",
        "Copyright (c) 2019 axum Contributors",
        "Copyright (c) 2019 Nathan Fiedler",
        "Copyright (c) 2014 The rusqlite developers",
        "Copyright (c) Tokio Contributors",
        "Copyright 2015-2025 Brian Smith.",
        "Neither the name of Google Inc. nor the names of its",
        "Permission to use, copy, modify, and/or distribute this software for any",
        "Copyright (c) 2026, Alexandre Bury",
        "Copyright (C) 2013-2016, Yann Collet.",
        "Copyright (c) Meta Platforms, Inc. and affiliates. All rights reserved.",
        "tectonic_cfg_support::target_cfg!",
    ):
        assert required_snippet in text, (
            f"RUST_CRATES_NOTICES.md missing verbatim upstream notice: {required_snippet!r}"
        )


def test_generate_rust_crate_notices_deduplicates_and_checks_vendor_dir(tmp_path: Path) -> None:
    lock_file = tmp_path / "Cargo.lock"
    vendor_dir = tmp_path / "vendor"
    out_file = tmp_path / "RUST_CRATES_NOTICES.md"

    shared_mit = (
        "MIT License\n\n"
        "Copyright (c) 2024 Shared Authors\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy "
        'of this software (the "Software"), to deal in the Software without restriction.\n'
        'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.\n'
    )
    custom_mit = (
        "MIT License\n\n"
        "Copyright (c) 2021 Custom Author\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy "
        'of this software (the "Software"), to deal in the Software without restriction.\n'
        'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.\n'
    )
    real_ws = json.loads(
        (ROOT / "packaging" / "third-party" / "rust-workspace-licenses.json").read_text(
            encoding="utf-8"
        )
    )
    apache_text = next(
        entry["text"]
        for entry in real_ws["license_texts"].values()
        if "Apache License" in entry["text"]
    )

    for folder, toml_body, extra_files in (
        (
            "alpha-1.0.0",
            '[package]\nname = "alpha"\nversion = "1.0.0"\nlicense = "MIT"\n'
            'repository = "https://example.invalid/shared"\n',
            {"LICENSE": shared_mit},
        ),
        (
            "beta-1.0.0",
            '[package]\nname = "beta"\nversion = "1.0.0"\nlicense = "MIT"\n'
            'repository = "https://example.invalid/shared"\n',
            {"LICENSE": shared_mit},
        ),
        (
            "gamma-2.1.0",
            '[package]\nname = "gamma"\nversion = "2.1.0"\nlicense = "MIT"\n',
            {"LICENSE-MIT": custom_mit},
        ),
        (
            "delta-0.4.0",
            '[package]\nname = "delta"\nversion = "0.4.0"\nlicense = "Apache-2.0"\n'
            'authors = ["Delta Maintainers"]\n',
            {
                "LICENSE": apache_text,
                "NOTICE": "Delta includes code Copyright 2023 Upstream Project.\n",
            },
        ),
        (
            "subcrate-0.1.0",
            '[package]\nname = "subcrate"\nversion = "0.1.0"\nlicense = "MIT"\n'
            'authors = ["Subcrate Maintainer"]\n'
            'repository = "https://example.invalid/subcrate"\n',
            {},
        ),
    ):
        cdir = vendor_dir / folder
        cdir.mkdir(parents=True)
        (cdir / "Cargo.toml").write_text(toml_body, encoding="utf-8")
        for rel, content in extra_files.items():
            (cdir / rel).write_text(content, encoding="utf-8")

    lock_file.write_text(
        "version = 4\n\n"
        '[[package]]\nname = "localsr-host"\nversion = "0.8.0"\n\n'
        '[[package]]\nname = "alpha"\nversion = "1.0.0"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n\n'
        '[[package]]\nname = "beta"\nversion = "1.0.0"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n\n'
        '[[package]]\nname = "gamma"\nversion = "2.1.0"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n\n'
        '[[package]]\nname = "delta"\nversion = "0.4.0"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n\n'
        '[[package]]\nname = "subcrate"\nversion = "0.1.0"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
        encoding="utf-8",
    )

    empty_ws = tmp_path / "empty-workspace-licenses.json"
    empty_ws.write_text(
        json.dumps({"schema_version": 1, "license_texts": {}, "crates": {}}), encoding="utf-8"
    )
    # Without a workspace-license map entry for subcrate-0.1.0, generation fails closed
    # instead of emitting a generic SPDX fallback.
    gen_unmapped = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--lock",
            str(lock_file),
            "--vendor-dir",
            str(vendor_dir),
            "--workspace-licenses",
            str(empty_ws),
            "--output",
            str(out_file),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert gen_unmapped.returncode != 0
    assert "generic SPDX fallbacks are forbidden" in gen_unmapped.stderr

    ws_file = tmp_path / "workspace-licenses.json"
    subcrate_mit = (
        "MIT License\n\n"
        "Copyright (c) 2025 Subcrate Maintainer\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy "
        'of this software (the "Software"), to deal in the Software without restriction.\n'
        'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.\n'
    )
    ws_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "license_texts": {
                    "subcrate-mit": {
                        "filename": "LICENSE",
                        "source_url": "https://example.invalid/subcrate/LICENSE",
                        "text": subcrate_mit,
                    }
                },
                "crates": {
                    "subcrate@0.1.0": {
                        "repository": "https://example.invalid/subcrate",
                        "commit": "0123456789abcdef0123456789abcdef01234567",
                        "copyrights": ["Copyright (c) 2025 Subcrate Maintainer"],
                        "authors": ["Subcrate Maintainer"],
                        "license_files": ["subcrate-mit"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    gen = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--lock",
            str(lock_file),
            "--vendor-dir",
            str(vendor_dir),
            "--workspace-licenses",
            str(ws_file),
            "--output",
            str(out_file),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert gen.returncode == 0, gen.stderr
    rendered = out_file.read_text(encoding="utf-8")
    assert rendered.count("Copyright (c) 2024 Shared Authors\n\nPermission is hereby granted") == 1
    assert "`alpha 1.0.0`" in rendered and "`beta 1.0.0`" in rendered
    assert "Copyright (c) 2021 Custom Author" in rendered
    assert "Delta includes code Copyright 2023 Upstream Project." in rendered
    assert "Copyright (c) 2025 Subcrate Maintainer" in rendered
    assert "SPDX:" not in rendered

    # Full regeneration --check with --vendor-dir passes.
    chk_vendor = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--check",
            "--lock",
            str(lock_file),
            "--vendor-dir",
            str(vendor_dir),
            "--workspace-licenses",
            str(ws_file),
            "--output",
            str(out_file),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk_vendor.returncode == 0, chk_vendor.stderr

    # Offline --check without --vendor-dir or CARGO_HOME also passes.
    empty_cargo = tmp_path / "empty-cargo"
    chk_offline = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--check",
            "--offline",
            "--lock",
            str(lock_file),
            "--workspace-licenses",
            str(ws_file),
            "--output",
            str(out_file),
        ],
        cwd=ROOT,
        env=dict(os.environ, CARGO_HOME=str(empty_cargo)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk_offline.returncode == 0, chk_offline.stderr

    # Offline --check rejects a tampered notice containing a generic SPDX fallback.
    tampered = tmp_path / "TAMPERED_NOTICES.md"
    tampered.write_text(
        rendered.replace(
            "(upstream workspace `LICENSE` @ `0123456789ab`)",
            "(`SPDX:MIT`)",
        ),
        encoding="utf-8",
    )
    chk_tampered = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--check",
            "--offline",
            "--lock",
            str(lock_file),
            "--workspace-licenses",
            str(ws_file),
            "--output",
            str(tampered),
        ],
        cwd=ROOT,
        env=dict(os.environ, CARGO_HOME=str(empty_cargo)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk_tampered.returncode != 0
    assert "SPDX fallback" in chk_tampered.stderr

    # Adding an uncovered crate to Cargo.lock makes offline --check fail closed.
    lock_file.write_text(
        lock_file.read_text(encoding="utf-8")
        + '\n[[package]]\nname = "newcrate"\nversion = "0.9.0"\n'
        + 'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
        encoding="utf-8",
    )
    chk_stale = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--check",
            "--offline",
            "--lock",
            str(lock_file),
            "--output",
            str(out_file),
        ],
        cwd=ROOT,
        env=dict(os.environ, CARGO_HOME=str(empty_cargo)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk_stale.returncode != 0


def test_frontend_runtime_dependencies_have_verbatim_notices() -> None:
    notices = THIRD_PARTY_NOTICES.read_text(encoding="utf-8")
    assert "## Desktop frontend runtime notices" in notices
    section = notices.split("## Desktop frontend runtime notices", 1)[1].split("\n## ", 1)[0]
    collapsed_section = _collapse(section)

    pkg_json = json.loads(DESKTOP_PACKAGE_JSON.read_text(encoding="utf-8"))
    direct_deps: dict[str, str] = pkg_json.get("dependencies", {})
    assert direct_deps, "Expected runtime dependencies in desktop/package.json"

    for dep_name, dep_ver in sorted(direct_deps.items()):
        clean_ver = dep_ver.lstrip("^~")
        assert f"`{dep_name}` `{clean_ver}`" in section or f"`{dep_name}` {clean_ver}" in section, (
            f"THIRD_PARTY_NOTICES.md frontend section missing direct dependency {dep_name} {clean_ver}"
        )

    lock_json = json.loads(DESKTOP_PACKAGE_LOCK.read_text(encoding="utf-8"))
    runtime_packages: list[tuple[str, str, str, str]] = []
    for pkg_path, meta in sorted(lock_json.get("packages", {}).items()):
        if not pkg_path or meta.get("dev", False):
            continue
        name = pkg_path.split("node_modules/")[-1]
        version = str(meta.get("version", ""))
        lic = str(meta.get("license", ""))
        runtime_packages.append((pkg_path, name, version, lic))

    assert len(runtime_packages) >= len(direct_deps)
    for pkg_path, name, version, lic in runtime_packages:
        assert f"`{name}`" in section and version in section, (
            f"THIRD_PARTY_NOTICES.md frontend section missing locked runtime package {name} {version}"
        )
        assert lic in section, (
            f"THIRD_PARTY_NOTICES.md frontend section missing license {lic} for {name}"
        )
        pkg_dir = ROOT / "desktop" / pkg_path
        if pkg_dir.is_dir():
            for item in sorted(pkg_dir.iterdir()):
                if not item.is_file():
                    continue
                upper = item.name.upper()
                if any(token in upper for token in ("LICEN", "COPYING", "NOTICE")):
                    lic_body = _collapse(item.read_text(encoding="utf-8", errors="replace"))
                    if "Apache License Version 2.0" in lic_body:
                        assert (
                            "Apache License" in notices and "Version 2.0, January 2004" in notices
                        )
                    else:
                        assert lic_body in collapsed_section, (
                            f"Verbatim license text from {pkg_path}/{item.name} missing in THIRD_PARTY_NOTICES.md"
                        )

    for snippet in (
        "Copyright (c) 2016-2026 [Svelte Contributors](https://github.com/sveltejs/svelte/graphs/contributors)",
        "Copyright (c) 2017 - Present Tauri Apps Contributors",
        "Copyright (c) Luke Edwards <luke.edwards05@gmail.com> (lukeed.com)",
        "925494cf31bcd97d3337aacd34e659e80cae7fe2",
        "Copyright (c) 2016-2024 Rich Harris",
        "8bb053129bfabe2f6a7d7ed050159d67ebe82829",
        "Copyright (c) 2016-2023 Rich Harris",
        "4f08a59ec248121f7002abd02ee7b94e8eda06bc",
        "Copyright 2022 Benjamin McCann",
        "Permission is hereby granted, free of charge, to any person obtaining a copy",
        'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND',
    ):
        assert snippet in section, f"Frontend runtime notice missing snippet: {snippet!r}"


def test_gfx906_rocblas_binary_manifest_matches_fedora_pin_license() -> None:
    manifest = json.loads(
        (ROOT / "packaging" / "third-party" / "binaries.json").read_text(encoding="utf-8")
    )
    pin = json.loads(
        (ROOT / "packaging" / "linux" / "rocblas-gfx906.json").read_text(encoding="utf-8")
    )
    entry = next(e for e in manifest["entries"] if e["id"] == "amd-rocm-rocblas-gfx906-fedora")
    assert entry["licence"] == "MIT AND BSD-3-Clause"
    assert entry["licence"] == pin["licence"]


def test_hat_face_manual_import_contradiction_removed() -> None:
    model_licenses = (ROOT / "docs" / "model-licenses.md").read_text(encoding="utf-8")
    readiness_path = ROOT / "ci" / "public-beta-readiness.json"
    readiness_text = readiness_path.read_text(encoding="utf-8")

    for forbidden in (
        "HAT face checkpoints stay outside this policy and require a verified manual import",
        "HAT face checkpoints require a verified user import",
        "HAT face checkpoints require a verified manual import",
    ):
        assert forbidden not in model_licenses
        assert forbidden not in readiness_text

    assert (
        "HAT face checkpoints were removed in 0.7.0 and are ignored by the application"
        in model_licenses
    )
    assert (
        "HAT face checkpoints were removed in 0.7.0 and are ignored by the application"
        in readiness_text
    )

    spec = importlib.util.spec_from_file_location(
        "check_beta_readiness", ROOT / "scripts" / "check_beta_readiness.py"
    )
    assert spec and spec.loader
    beta_readiness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(beta_readiness)
    data = beta_readiness.validate(readiness_path, ROOT)
    assert data["beta_ready"] is True


def test_privacy_and_retry_disclosures_match_implementation() -> None:
    readme = _collapse((ROOT / "README.md").read_text(encoding="utf-8"))
    lb_readme = _collapse(
        (ROOT / "packaging" / "hosting" / "leaderboard" / "README.md").read_text(encoding="utf-8")
    )

    assert "enabled-by-default switches" in readme
    assert "affirmative opt-in" not in readme or "not affirmative opt-in" in readme
    assert "at most one successful count per UTC day" in readme
    assert "retry" in readme

    for doc_name, doc in (("README.md", readme), ("leaderboard/README.md", lb_readme)):
        assert "no persistent IP address" in doc, doc_name
        assert "request log" in doc, doc_name
        assert "in memory" in doc and "1-hour" in doc, doc_name
        assert "network prefixes" in doc, doc_name


def test_licensing_media_qualifies_patent_assessment() -> None:
    doc = _collapse((ROOT / "docs" / "licensing-media.md").read_text(encoding="utf-8"))
    assert "Patent status varies by jurisdiction and use" in doc
    assert (
        "technical and risk assessment rather than legal advice or universal worldwide patent clearance"
        in doc
    )
    assert "patents have expired worldwide" not in doc


def test_changelog_documents_lossless_embedded_audio_passthrough() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    unreleased = changelog.split("## [0.8.0-beta]", 1)[1].split("\n## [", 1)[0]
    flat = _collapse(unreleased)
    assert "Lossless embedded-audio passthrough." in flat
    assert "audio clean-up" in flat
    assert "FLAC or Opus" in flat


def test_080_catalog_locales_and_docs_hardware_facts_stay_accurate() -> None:
    from localsr.core.kandinsky_sr import _unsupported_backend_refusal
    from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID, VIDEO_MODEL_CATALOG

    flash = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_flash_q8"]
    int8 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_int8"]
    flashvsr = next(m for m in VIDEO_MODEL_CATALOG if m.model_id == "flashvsr_v11")

    assert (
        "8 GB on NVIDIA CUDA or about 10 GB of free graphics memory on AMD ROCm"
        in flash.description
    )
    assert "on Linux" not in int8.description
    assert "on Linux" not in flashvsr.description
    assert "under Linux only" not in _unsupported_backend_refusal(int8)
    assert "supported AMD graphics cards with ROCm only" in _unsupported_backend_refusal(int8)

    for locale_name in ("en.json", "de.json", "zh-CN.json", "ja.json"):
        loc = json.loads(
            (ROOT / "desktop" / "src" / "locales" / locale_name).read_text(encoding="utf-8")
        )
        if locale_name == "ja.json" and not loc:
            continue
        assert "10 GB" in loc["settings.labs.photoFlash.desc"], locale_name
        assert "10 GB" in loc["modelCatalog.kandinsky_imagesr_2_flash_q8.description"], locale_name
        assert "Linux" not in loc["modelLibrary.photoBundle.unavail.amdOnlyReason"], locale_name
        assert "Linux" not in loc["modelCatalog.kandinsky_imagesr_2_int8.description"], locale_name
        assert "Linux" not in loc["modelCatalog.flashvsr_v11.description"], locale_name

    changelog = _collapse((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    release_080 = _collapse(
        (ROOT / "docs" / "releases" / "v0.8.0-beta.md").read_text(encoding="utf-8")
    )
    known_limits = _collapse((ROOT / "KNOWN_LIMITATIONS.md").read_text(encoding="utf-8"))
    releasing = _collapse((ROOT / "docs" / "releasing.md").read_text(encoding="utf-8"))

    assert "8 GB on NVIDIA CUDA or about 10 GB of free graphics memory on AMD ROCm" in changelog
    for label, text in (("CHANGELOG.md", changelog), ("v0.8.0-beta.md", release_080)):
        assert (
            "bring Kandinsky ImageSR Q8, VOSR 2.0, FlashVSR and FLUX.2 klein 4B Q4_0 to 8 GB Macs"
            not in text
        ), label
        assert "16 GB+ Macs" in text, label
    assert "MIT- and BSD-3-Clause-licensed rocBLAS `gfx906` Tensile library" in release_080
    assert known_limits.count("**Kandinsky ImageSR 2.0**") == 1
    assert "6 GB of graphics memory on discrete NVIDIA CUDA or AMD ROCm cards" in known_limits
    assert "--files build/release-<version>-x86_64" in releasing
