#!/usr/bin/env python3
"""Generate packaging/third-party/RUST_CRATES_NOTICES.md from desktop/src-tauri/Cargo.lock.

Reads each locked crate's Cargo.toml from a local Cargo vendor directory
(``--vendor-dir``) or from crates.io's static crate archive CDN
(``https://static.crates.io/crates/<name>/<name>-<version>.crate``), and writes
the complete crate licence inventory plus a dedicated section naming every
MPL-2.0 crate with its upstream source pointer.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import sys
import tarfile
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CARGO_LOCK = ROOT / "desktop" / "src-tauri" / "Cargo.lock"
OUTPUT = ROOT / "packaging" / "third-party" / "RUST_CRATES_NOTICES.md"


def _extract_crate_metadata(
    name: str,
    version: str,
    *,
    vendor_dir: Path | None = None,
) -> dict[str, str]:
    cargo_toml_bytes: bytes | None = None
    license_file_text: str | None = None

    if vendor_dir is not None:
        for candidate in (vendor_dir / f"{name}-{version}", vendor_dir / name):
            ct = candidate / "Cargo.toml"
            if not ct.is_file():
                continue
            parsed = tomllib.loads(ct.read_text(encoding="utf-8"))
            if parsed.get("package", {}).get("version") == version:
                cargo_toml_bytes = ct.read_bytes()
                lf = parsed.get("package", {}).get("license-file")
                if isinstance(lf, str) and (candidate / lf).is_file():
                    license_file_text = (candidate / lf).read_text(
                        encoding="utf-8", errors="replace"
                    )
                break

    if cargo_toml_bytes is None:
        url = f"https://static.crates.io/crates/{name}/{name}-{version}.crate"
        request = urllib.request.Request(url, headers={"User-Agent": "LocalSR-licence-audit/1"})
        with urllib.request.urlopen(request, timeout=60) as response:
            archive_bytes = response.read()
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
            ct_name = f"{name}-{version}/Cargo.toml"
            member = tf.getmember(ct_name)
            extracted = tf.extractfile(member)
            assert extracted is not None
            cargo_toml_bytes = extracted.read()
            parsed_tmp = tomllib.loads(cargo_toml_bytes.decode("utf-8"))
            lf = parsed_tmp.get("package", {}).get("license-file")
            if isinstance(lf, str):
                lf_member_name = f"{name}-{version}/{lf.lstrip('./')}"
                try:
                    lf_extracted = tf.extractfile(tf.getmember(lf_member_name))
                    if lf_extracted is not None:
                        license_file_text = lf_extracted.read().decode("utf-8", errors="replace")
                except KeyError:
                    pass

    pkg = tomllib.loads(cargo_toml_bytes.decode("utf-8")).get("package", {})
    lic = pkg.get("license")
    if not lic:
        lf = pkg.get("license-file")
        if lf:
            # Summarize license-file crates faithfully (e.g. ring, webpki-roots, unicode-ident).
            first_lines = " ".join((license_file_text or "").splitlines()[:8])
            if "Mozilla Public License" in first_lines and "2.0" in first_lines:
                lic = f"MPL-2.0 (see {lf})"
            elif "Apache License" in first_lines and "2.0" in first_lines:
                lic = f"Apache-2.0 (see {lf})"
            elif "ISC" in first_lines and "OpenSSL" in (license_file_text or ""):
                lic = f"ISC / OpenSSL / MIT (see {lf})"
            elif "MIT" in first_lines:
                lic = f"MIT (see {lf})"
            elif "BSD" in first_lines:
                lic = f"BSD (see {lf})"
            else:
                lic = f"See {lf} in crate archive"
        else:
            lic = "Unspecified in Cargo.toml"
    repo = pkg.get("repository") or pkg.get("homepage") or f"https://crates.io/crates/{name}"
    return {
        "name": name,
        "version": version,
        "license": str(lic).strip(),
        "repository": str(repo).strip(),
        "crates_io": f"https://crates.io/crates/{name}/{version}",
    }


def render_markdown(rows: list[dict[str, str]]) -> str:
    rows = sorted(rows, key=lambda r: (r["name"].lower(), r["version"]))
    mpl_rows = [r for r in rows if "MPL" in r["license"].upper()]

    lines: list[str] = [
        "# Rust crate notices (Tauri desktop host)",
        "",
        "Generated from `desktop/src-tauri/Cargo.lock` by `scripts/generate_rust_crate_notices.py`.",
        f"Covers all {len(rows)} external crates locked for the LocalSR Tauri desktop host.",
        "Each crate's declared license comes from its `Cargo.toml` in the published crates.io",
        "archive (`https://static.crates.io/crates/<name>/<name>-<version>.crate`).",
        "",
        "## File-level copyleft crates (MPL-2.0)",
        "",
        "The following crates are licensed under MPL-2.0 (or dual/multi-licensed including MPL-2.0).",
        "LocalSR uses them unmodified; their upstream source code is available at the linked",
        "crates.io releases and repositories:",
        "",
        "| Crate | Version | License | Upstream source |",
        "| --- | --- | --- | --- |",
    ]
    for r in mpl_rows:
        src_links = f"[crates.io]({r['crates_io']})"
        if (
            r["repository"].startswith(("http://", "https://"))
            and r["repository"] != r["crates_io"]
        ):
            src_links += f" · [repository]({r['repository']})"
        lines.append(f"| `{r['name']}` | `{r['version']}` | {r['license']} | {src_links} |")

    lines.extend(
        [
            "",
            "## Full Cargo.lock crate inventory",
            "",
            "| Crate | Version | License | Source |",
            "| --- | --- | --- | --- |",
        ]
    )
    for r in rows:
        lines.append(
            f"| `{r['name']}` | `{r['version']}` | {r['license']} | [crates.io]({r['crates_io']}) |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lock", type=Path, default=CARGO_LOCK)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--vendor-dir", type=Path, default=None)
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args(argv)

    lock = tomllib.loads(args.lock.read_text(encoding="utf-8"))
    packages = [
        (pkg["name"], pkg["version"]) for pkg in lock["package"] if pkg.get("source") is not None
    ]

    rows: list[dict[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [
            pool.submit(_extract_crate_metadata, name, version, vendor_dir=args.vendor_dir)
            for name, version in packages
        ]
        for fut in concurrent.futures.as_completed(futures):
            rows.append(fut.result())

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_markdown(rows), encoding="utf-8")
    mpl = [r for r in rows if "MPL" in r["license"].upper()]
    print(f"Wrote {args.output} ({len(rows)} crates, {len(mpl)} MPL-2.0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
