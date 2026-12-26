#!/usr/bin/env python3
"""Generate or verify packaging/third-party/RUST_CRATES_NOTICES.md from Cargo.lock.

Reads each locked crate from a local Cargo vendor directory (--vendor-dir),
the local Cargo registry ($CARGO_HOME/registry/src or cache), or crates.io's
static archive CDN, and writes:
1. File-level copyleft crates (MPL-2.0) with upstream source links,
2. The full Cargo.lock crate inventory,
3. Per-crate attributions and copyright statements,
4. Verbatim upstream NOTICE files, and
5. Deduplicated verbatim upstream LICENSE/COPYING texts.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import os
import re
import sys
import tarfile
import tomllib
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CARGO_LOCK = ROOT / "desktop" / "src-tauri" / "Cargo.lock"
OUTPUT = ROOT / "packaging" / "third-party" / "RUST_CRATES_NOTICES.md"
WORKSPACE_LICENSES = ROOT / "packaging" / "third-party" / "rust-workspace-licenses.json"

_SKIP_DIRS = frozenset({"tests", "test", "testdata", "fixtures", "benches", "examples"})
_SKIP_SUFFIXES = (
    ".rs",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".py",
    ".js",
    ".ts",
    ".sh",
    ".html",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".lock",
    ".s",
    ".asm",
    ".cmake",
    ".in",
    ".m4",
    ".ac",
    ".am",
)
_LICENSE_STEMS = frozenset({"LICENSE", "LICENCE", "COPYING", "COPYRIGHT", "UNLICENSE"})
_LICENSE_PREFIXES = (
    "LICENSE-",
    "LICENCE-",
    "COPYING-",
    "COPYRIGHT-",
    "LICENSE_",
    "LICENCE_",
    "COPYING_",
    "LICENSE.",
    "LICENCE.",
    "COPYING.",
)
_NOTICE_STEMS = frozenset({"NOTICE", "NOTICES"})
_NOTICE_PREFIXES = ("NOTICE-", "NOTICES-", "NOTICE_", "NOTICE.", "NOTICES.")

_COPYRIGHT_LINE_RE = re.compile(
    r"(?i)^[\s/*#>-]*"
    r"((?:portion[s]?\s+)?copyright\b[^\n]{0,180}|"
    r"\([cC]\)\s*\d{4}[^\n]{0,180}|"
    r"©\s*\d{4}[^\n]{0,180})"
)


def load_workspace_licenses(
    path: Path | None,
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, object]]]:
    if path is None:
        return {}, {}
    if not path.is_file():
        raise ValueError(f"missing workspace license map: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError(f"unsupported schema_version in {path}: {data.get('schema_version')!r}")
    raw_texts = data.get("license_texts")
    raw_crates = data.get("crates")
    if not isinstance(raw_texts, dict) or not isinstance(raw_crates, dict):
        raise ValueError(f"{path} must define 'license_texts' and 'crates' objects")

    texts: dict[str, dict[str, str]] = {}
    for key, entry in raw_texts.items():
        if not isinstance(entry, dict):
            raise ValueError(f"{path} license_texts[{key!r}] must be an object")
        filename = str(entry.get("filename") or "").strip()
        source_url = str(entry.get("source_url") or "").strip()
        body = _normalize_text(str(entry.get("text") or ""))
        if not filename or not source_url or len(body) < 150:
            raise ValueError(
                f"{path} license_texts[{key!r}] requires filename, source_url, and full text (>= 150 chars)"
            )
        if "apache" in filename.lower() and (
            len(body) < 9000
            or "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION" not in body
        ):
            raise ValueError(
                f"{path} license_texts[{key!r}] ({filename}) is a truncated Apache notice stub, not full Apache-2.0"
            )
        texts[str(key)] = {"filename": filename, "source_url": source_url, "text": body}

    crates: dict[str, dict[str, object]] = {}
    for crate_key, entry in raw_crates.items():
        if not isinstance(entry, dict):
            raise ValueError(f"{path} crates[{crate_key!r}] must be an object")
        lic_keys = entry.get("license_files") or []
        if not isinstance(lic_keys, list):
            raise ValueError(f"{path} crates[{crate_key!r}].license_files must be a list")
        for lk in lic_keys:
            if lk not in texts:
                raise ValueError(
                    f"{path} crates[{crate_key!r}] references unknown license_texts key {lk!r}"
                )
        crates[str(crate_key)] = entry
    return texts, crates


@dataclass(frozen=True)
class CrateMetadata:
    name: str
    version: str
    declared_license: str
    raw_license_field: str
    repository: str
    crates_io: str
    authors: tuple[str, ...]
    license_files: tuple[tuple[str, str], ...]
    notice_files: tuple[tuple[str, str], ...]
    copyrights: tuple[str, ...]


def _normalize_text(text: str) -> str:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return "\n".join(line.rstrip() for line in cleaned.split("\n"))


def _classify_rel_path(rel_posix: str, declared_lf: str | None) -> str | None:
    parts = rel_posix.split("/")
    if any(part.lower() in _SKIP_DIRS for part in parts[:-1]):
        return None
    filename = parts[-1]
    lower_name = filename.lower()
    if lower_name.endswith(_SKIP_SUFFIXES):
        return None
    if declared_lf and rel_posix == declared_lf.lstrip("./"):
        return "license"
    upper_name = filename.upper()
    stem = upper_name.split(".", 1)[0]
    if stem in _LICENSE_STEMS or upper_name.startswith(_LICENSE_PREFIXES):
        return "license"
    if stem in _NOTICE_STEMS or upper_name.startswith(_NOTICE_PREFIXES):
        return "notice"
    return None


def _extract_copyright_lines(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        match = _COPYRIGHT_LINE_RE.match(raw_line)
        if not match:
            continue
        candidate = " ".join(match.group(1).strip().strip("*/#- ").split())
        lower = candidate.lower()
        # Filter generic license template prose that is not an attribution statement.
        if any(
            phrase in lower
            for phrase in (
                "copyright notice",
                "copyright holder",
                "copyright owner",
                "copyright license",
                "copyright law",
                "copyrighted material",
                "copyrighted by",
                "copyright [yyyy]",
                "copyright <year>",
                "copyright (c) <year>",
                "copyright (c) yyyy",
                "above copyright",
            )
        ):
            continue
        if not re.search(
            r"\d{4}|\([cC]\)|©|\bby\b|\bcontributors\b|\bdevelopers\b|\binc\b",
            candidate,
            re.IGNORECASE,
        ):
            continue
        if lower not in seen:
            seen.add(lower)
            found.append(candidate)
    return found


def _cargo_registry_roots() -> tuple[list[Path], list[Path]]:
    cargo_home = Path(os.environ.get("CARGO_HOME") or (Path.home() / ".cargo"))
    reg = cargo_home / "registry"
    src_roots = sorted((reg / "src").glob("*")) if (reg / "src").is_dir() else []
    cache_roots = sorted((reg / "cache").glob("*")) if (reg / "cache").is_dir() else []
    return src_roots, cache_roots


def _find_local_crate(
    name: str,
    version: str,
    vendor_dir: Path | None,
    src_roots: list[Path],
    cache_roots: list[Path],
) -> tuple[str, Path] | None:
    if vendor_dir is not None:
        for candidate in (vendor_dir / f"{name}-{version}", vendor_dir / name):
            ct = candidate / "Cargo.toml"
            if not ct.is_file():
                continue
            parsed = tomllib.loads(ct.read_text(encoding="utf-8"))
            if parsed.get("package", {}).get("version") == version:
                return ("dir", candidate)
    for root in src_roots:
        candidate = root / f"{name}-{version}"
        if (candidate / "Cargo.toml").is_file():
            return ("dir", candidate)
    for root in cache_roots:
        archive = root / f"{name}-{version}.crate"
        if archive.is_file():
            return ("tar", archive)
    return None


def _read_from_directory(
    crate_dir: Path,
) -> tuple[bytes, list[tuple[str, str]], list[tuple[str, str]], list[str]]:
    cargo_toml_bytes = (crate_dir / "Cargo.toml").read_bytes()
    pkg = tomllib.loads(cargo_toml_bytes.decode("utf-8")).get("package", {})
    lf = pkg.get("license-file") if isinstance(pkg.get("license-file"), str) else None

    lic_files: list[tuple[str, str]] = []
    notice_files: list[tuple[str, str]] = []
    for path in sorted(crate_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(crate_dir).as_posix()
        kind = _classify_rel_path(rel, lf)
        if kind is None:
            continue
        body = _normalize_text(path.read_text(encoding="utf-8", errors="replace"))
        if not body:
            continue
        if kind == "license":
            lic_files.append((rel, body))
        else:
            notice_files.append((rel, body))

    fallback_copyrights: list[str] = []
    if not lic_files:
        candidates = sorted(crate_dir.glob("README*")) + sorted(crate_dir.glob("src/*.rs"))[:5]
        for cand in candidates:
            if cand.is_file():
                head = "\n".join(
                    cand.read_text(encoding="utf-8", errors="replace").splitlines()[:60]
                )
                fallback_copyrights.extend(_extract_copyright_lines(head))
    return cargo_toml_bytes, lic_files, notice_files, fallback_copyrights


def _read_from_tar_bytes(
    name: str,
    version: str,
    archive_bytes: bytes,
) -> tuple[bytes, list[tuple[str, str]], list[tuple[str, str]], list[str]]:
    prefix = f"{name}-{version}/"
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
        ct_member = tf.getmember(f"{prefix}Cargo.toml")
        extracted_ct = tf.extractfile(ct_member)
        assert extracted_ct is not None
        cargo_toml_bytes = extracted_ct.read()
        pkg = tomllib.loads(cargo_toml_bytes.decode("utf-8")).get("package", {})
        lf = pkg.get("license-file") if isinstance(pkg.get("license-file"), str) else None

        lic_files: list[tuple[str, str]] = []
        notice_files: list[tuple[str, str]] = []
        readme_or_src: list[tarfile.TarInfo] = []
        for member in sorted(tf.getmembers(), key=lambda m: m.name):
            if not member.isfile() or not member.name.startswith(prefix):
                continue
            rel = member.name[len(prefix) :]
            kind = _classify_rel_path(rel, lf)
            if kind is not None:
                fobj = tf.extractfile(member)
                if fobj is None:
                    continue
                body = _normalize_text(fobj.read().decode("utf-8", errors="replace"))
                if not body:
                    continue
                if kind == "license":
                    lic_files.append((rel, body))
                else:
                    notice_files.append((rel, body))
            elif rel.upper().startswith("README") or (
                rel.startswith("src/") and rel.count("/") == 1 and rel.endswith(".rs")
            ):
                readme_or_src.append(member)

        fallback_copyrights: list[str] = []
        if not lic_files:
            for member in readme_or_src[:6]:
                fobj = tf.extractfile(member)
                if fobj is None:
                    continue
                head = "\n".join(fobj.read().decode("utf-8", errors="replace").splitlines()[:60])
                fallback_copyrights.extend(_extract_copyright_lines(head))

    return cargo_toml_bytes, lic_files, notice_files, fallback_copyrights


def _summarize_declared_license(pkg: dict[str, object], lic_files: list[tuple[str, str]]) -> str:
    lic = pkg.get("license")
    if isinstance(lic, str) and lic.strip():
        return lic.strip()
    lf = pkg.get("license-file")
    if isinstance(lf, str) and lf.strip():
        lf_norm = lf.lstrip("./")
        lf_text = next((body for rel, body in lic_files if rel == lf_norm), "")
        if not lf_text and lic_files:
            lf_text = lic_files[0][1]
        first_lines = " ".join(lf_text.splitlines()[:8])
        if "Mozilla Public License" in first_lines and "2.0" in first_lines:
            return f"MPL-2.0 (see {lf})"
        if "Apache License" in first_lines and "2.0" in first_lines:
            return f"Apache-2.0 (see {lf})"
        if "ISC" in first_lines and "OpenSSL" in lf_text:
            return f"ISC / OpenSSL / MIT (see {lf})"
        if "MIT" in first_lines:
            return f"MIT (see {lf})"
        if "BSD" in first_lines:
            return f"BSD (see {lf})"
        return f"See {lf} in crate archive"
    return "Unspecified in Cargo.toml"


def _extract_crate_metadata(
    name: str,
    version: str,
    *,
    vendor_dir: Path | None = None,
    src_roots: list[Path] | None = None,
    cache_roots: list[Path] | None = None,
) -> CrateMetadata:
    s_roots, c_roots = (
        (src_roots, cache_roots)
        if src_roots is not None and cache_roots is not None
        else _cargo_registry_roots()
    )
    local = _find_local_crate(name, version, vendor_dir, s_roots, c_roots)
    if local is not None:
        kind, path = local
        if kind == "dir":
            cargo_toml_bytes, lic_files, notice_files, fallback_copyrights = _read_from_directory(
                path
            )
        else:
            cargo_toml_bytes, lic_files, notice_files, fallback_copyrights = _read_from_tar_bytes(
                name, version, path.read_bytes()
            )
    else:
        url = f"https://static.crates.io/crates/{name}/{name}-{version}.crate"
        request = urllib.request.Request(url, headers={"User-Agent": "LocalSR-licence-audit/1"})
        with urllib.request.urlopen(request, timeout=60) as response:
            archive_bytes = response.read()
        cargo_toml_bytes, lic_files, notice_files, fallback_copyrights = _read_from_tar_bytes(
            name, version, archive_bytes
        )

    pkg = tomllib.loads(cargo_toml_bytes.decode("utf-8")).get("package", {})
    declared_license = _summarize_declared_license(pkg, lic_files)
    raw_license_field = str(pkg.get("license") or "").strip()
    raw_repo = pkg.get("repository") or pkg.get("homepage") or f"https://crates.io/crates/{name}"
    repository = str(raw_repo).strip()
    raw_authors = pkg.get("authors")
    authors = (
        tuple(str(a).strip() for a in raw_authors if str(a).strip())
        if isinstance(raw_authors, list)
        else ()
    )

    copyrights: list[str] = []
    seen_cp: set[str] = set()
    for _, body in (*lic_files, *notice_files):
        for cp in _extract_copyright_lines(body):
            if cp.lower() not in seen_cp:
                seen_cp.add(cp.lower())
                copyrights.append(cp)
    for cp in fallback_copyrights:
        if cp.lower() not in seen_cp:
            seen_cp.add(cp.lower())
            copyrights.append(cp)

    return CrateMetadata(
        name=name,
        version=version,
        declared_license=declared_license,
        raw_license_field=raw_license_field,
        repository=repository,
        crates_io=f"https://crates.io/crates/{name}/{version}",
        authors=authors,
        license_files=tuple(lic_files),
        notice_files=tuple(notice_files),
        copyrights=tuple(copyrights),
    )


def _fence_for(text: str) -> str:
    runs = [len(m.group(0)) for m in re.finditer(r"`+", text)]
    return "`" * max(4, (max(runs) + 1) if runs else 4)


def _merge_unique(primary: tuple[str, ...], extra: list[object]) -> tuple[str, ...]:
    merged: list[str] = []
    seen: set[str] = set()
    for item in (*primary, *(str(x).strip() for x in extra)):
        if item and item.lower() not in seen:
            seen.add(item.lower())
            merged.append(item)
    return tuple(merged)


def render_markdown(
    rows: list[CrateMetadata],
    workspace_licenses: tuple[dict[str, dict[str, str]], dict[str, dict[str, object]]]
    | None = None,
) -> str:
    ws_texts, ws_crates = workspace_licenses if workspace_licenses is not None else ({}, {})
    enriched_rows: list[CrateMetadata] = []
    ws_entry_by_key: dict[tuple[str, str], dict[str, object]] = {}
    for r in rows:
        ws_entry = ws_crates.get(f"{r.name}@{r.version}") or ws_crates.get(r.name)
        if ws_entry is not None:
            ws_entry_by_key[(r.name, r.version)] = ws_entry
            ws_repo = str(ws_entry.get("repository") or "").strip()
            repo = (
                ws_repo
                if ws_repo and (not r.repository or r.repository.startswith("https://crates.io/"))
                else r.repository
            )
            r = replace(
                r,
                repository=repo,
                copyrights=_merge_unique(r.copyrights, list(ws_entry.get("copyrights") or ())),
                authors=_merge_unique(r.authors, list(ws_entry.get("authors") or ())),
            )
        enriched_rows.append(r)

    rows = sorted(enriched_rows, key=lambda r: (r.name.lower(), r.version))
    mpl_rows = [r for r in rows if "MPL" in r.declared_license.upper()]

    # Index workspace siblings that share (normalized repository, raw_license_field) and pack LICENSE files.
    sibling_licenses: dict[tuple[str, str], CrateMetadata] = {}
    for r in rows:
        repo_key = r.repository.rstrip("/").lower()
        if (
            r.license_files
            and repo_key
            and not repo_key.startswith("https://crates.io/")
            and r.raw_license_field
        ):
            sibling_licenses.setdefault((repo_key, r.raw_license_field), r)

    # Deduplicate license texts across all locked crates in deterministic crate order.
    text_to_id: dict[str, int] = {}
    id_to_text: dict[int, str] = {}
    id_to_applies: dict[int, list[str]] = {}
    crate_to_ids: dict[tuple[str, str], list[int]] = {}
    crate_sibling_note: dict[tuple[str, str], str] = {}
    effective_copyrights: dict[tuple[str, str], tuple[str, ...]] = {}

    def register_text(body: str, label: str) -> int:
        norm_body = _normalize_text(body)
        lic_id = text_to_id.get(norm_body)
        if lic_id is None:
            lic_id = len(text_to_id) + 1
            text_to_id[norm_body] = lic_id
            id_to_text[lic_id] = norm_body
            id_to_applies[lic_id] = []
        id_to_applies[lic_id].append(label)
        return lic_id

    for r in rows:
        key = (r.name, r.version)
        ids: list[int] = []
        crate_cp = r.copyrights
        ws_entry = ws_entry_by_key.get(key)
        ws_lic_keys = list(ws_entry.get("license_files") or ()) if ws_entry is not None else []
        if r.license_files:
            for rel, body in r.license_files:
                lic_id = register_text(body, f"`{r.name} {r.version}` (`{rel}`)")
                if lic_id not in ids:
                    ids.append(lic_id)
        elif ws_lic_keys:
            commit_raw = str((ws_entry or {}).get("commit") or "").strip()
            commit_short = commit_raw[:12] if commit_raw else "upstream"
            crate_sibling_note[key] = f"upstream workspace license @ `{commit_short}`"
            for lk in ws_lic_keys:
                lic_obj = ws_texts[str(lk)]
                lic_id = register_text(
                    lic_obj["text"],
                    f"`{r.name} {r.version}` (upstream workspace `{lic_obj['filename']}` @ `{commit_short}`)",
                )
                if lic_id not in ids:
                    ids.append(lic_id)
        else:
            repo_key = r.repository.rstrip("/").lower()
            sib = sibling_licenses.get((repo_key, r.raw_license_field))
            if sib is not None:
                crate_sibling_note[key] = f"workspace license from `{sib.name} {sib.version}`"
                if not crate_cp and sib.copyrights:
                    crate_cp = sib.copyrights
                for rel, body in sib.license_files:
                    lic_id = register_text(
                        body, f"`{r.name} {r.version}` (via `{sib.name} {sib.version}` `{rel}`)"
                    )
                    if lic_id not in ids:
                        ids.append(lic_id)
            else:
                raise ValueError(
                    f"crate {r.name} {r.version} ({r.declared_license}) lacks packaged LICENSE "
                    "files, a workspace sibling, and an entry in rust-workspace-licenses.json; "
                    "generic SPDX fallbacks are forbidden"
                )
        if not crate_cp and not r.authors:
            raise ValueError(
                f"crate {r.name} {r.version} ({r.declared_license}) lacks copyright and author "
                "attribution; add audited upstream attribution to rust-workspace-licenses.json"
            )
        effective_copyrights[key] = crate_cp
        crate_to_ids[key] = ids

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
        src_links = f"[crates.io]({r.crates_io})"
        if r.repository.startswith(("http://", "https://")) and r.repository != r.crates_io:
            src_links += f" · [repository]({r.repository})"
        lines.append(f"| `{r.name}` | `{r.version}` | {r.declared_license} | {src_links} |")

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
            f"| `{r.name}` | `{r.version}` | {r.declared_license} | [crates.io]({r.crates_io}) |"
        )

    lines.extend(
        [
            "",
            "## Per-crate attributions and copyright notices",
            "",
            "Each locked crate below lists its declared license, upstream source repository,",
            "extracted copyright or author attribution, and the numbered verbatim license text",
            "blocks reproduced in the final section of this document.",
            "",
        ]
    )
    for r in rows:
        key = (r.name, r.version)
        crate_cp = effective_copyrights[key]
        if crate_cp:
            attrib = "; ".join(crate_cp)
        else:
            attrib = "Authors: " + ", ".join(r.authors)
        if key in crate_sibling_note:
            attrib = f"{attrib} ({crate_sibling_note[key]})"
        ref_str = ", ".join(f"#{lic_id}" for lic_id in crate_to_ids[key])
        notice_suffix = "; Upstream NOTICE reproduced below" if r.notice_files else ""
        lines.append(
            f"- `{r.name} {r.version}` ({r.declared_license}; <{r.repository}>): "
            f"{attrib}; License texts: {ref_str}{notice_suffix}"
        )

    lines.extend(
        [
            "",
            "## Upstream NOTICE files",
            "",
            "Verbatim `NOTICE` / `NOTICES` files included in locked crate archives (Apache-2.0 section 4(d) and third-party notices):",
            "",
        ]
    )
    any_notices = False
    for r in rows:
        for rel, body in r.notice_files:
            any_notices = True
            fence = _fence_for(body)
            lines.extend(
                [
                    f"### `{r.name} {r.version}` (`{rel}`)",
                    "",
                    f"{fence}text",
                    body,
                    fence,
                    "",
                ]
            )
    if not any_notices:
        lines.extend(["No locked crate included a separate upstream `NOTICE` file.", ""])

    lines.extend(
        [
            "## Verbatim upstream license texts",
            "",
            f"Deduplicated across all {len(rows)} locked crates into {len(id_to_text)} unique verbatim license blocks.",
            "",
        ]
    )
    for lic_id in range(1, len(id_to_text) + 1):
        body = id_to_text[lic_id]
        applies = ", ".join(id_to_applies[lic_id])
        fence = _fence_for(body)
        lines.extend(
            [
                f"### License text #{lic_id}",
                "",
                f"Applies to: {applies}",
                "",
                f"{fence}text",
                body,
                fence,
                "",
            ]
        )

    return "\n".join(lines)


def _locked_external_packages(lock_path: Path) -> list[tuple[str, str]]:
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    packages = [
        (str(pkg["name"]), str(pkg["version"]))
        for pkg in lock.get("package", ())
        if pkg.get("source") is not None
    ]
    return sorted(packages, key=lambda item: (item[0].lower(), item[1]))


def _verify_rendered_structure(
    lock_path: Path,
    output_path: Path,
    workspace_licenses_path: Path | None = None,
) -> list[str]:
    errors: list[str] = []
    if workspace_licenses_path is not None:
        try:
            load_workspace_licenses(workspace_licenses_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"invalid workspace license map {workspace_licenses_path}: {exc}")
    if not output_path.is_file():
        return [*errors, f"missing generated Rust crate notices file: {output_path}"]

    text = output_path.read_text(encoding="utf-8")
    expected_pkgs = _locked_external_packages(lock_path)
    expected_set = set(expected_pkgs)

    for heading in (
        "## File-level copyleft crates (MPL-2.0)",
        "## Full Cargo.lock crate inventory",
        "## Per-crate attributions and copyright notices",
        "## Upstream NOTICE files",
        "## Verbatim upstream license texts",
    ):
        if heading not in text:
            errors.append(f"missing section heading {heading!r}")
    if errors:
        return errors

    inv_part = text.split("## Full Cargo.lock crate inventory", 1)[1].split(
        "## Per-crate attributions and copyright notices", 1
    )[0]
    inv_rows = re.findall(
        r"^\| `([^`]+)` \| `([^`]+)` \| ([^|]+?) \| \[crates\.io\]\([^)]+\) \|$",
        inv_part,
        flags=re.MULTILINE,
    )
    inv_set = {(name, ver) for name, ver, _ in inv_rows}
    missing_inv = sorted(expected_set - inv_set)
    extra_inv = sorted(inv_set - expected_set)
    if missing_inv:
        errors.append(f"inventory table missing {len(missing_inv)} crates: {missing_inv[:5]}")
    if extra_inv:
        errors.append(f"inventory table has {len(extra_inv)} stale crates: {extra_inv[:5]}")

    mpl_part = text.split("## File-level copyleft crates (MPL-2.0)", 1)[1].split(
        "## Full Cargo.lock crate inventory", 1
    )[0]
    for name, ver, lic in inv_rows:
        if "MPL" in lic.upper() and f"| `{name}` | `{ver}` |" not in mpl_part:
            errors.append(f"MPL-2.0 section missing {name} {ver}")

    lic_part = text.split("## Verbatim upstream license texts", 1)[1]
    block_matches = list(
        re.finditer(
            r"^### License text #(\d+)\n\nApplies to: ([^\n]+)\n\n(`{4,})text\n(.*?)\n\3",
            lic_part,
            flags=re.MULTILINE | re.DOTALL,
        )
    )
    valid_ids: dict[str, int] = {}
    for bm in block_matches:
        lic_id, applies_line, _, body = bm.groups()
        stripped = body.strip()
        stripped_len = len(stripped)
        if stripped_len == 0:
            errors.append(f"License text #{lic_id} body is empty")
        if "SPDX:" in applies_line:
            errors.append(
                f"License text #{lic_id} uses forbidden generic SPDX fallback ({applies_line})"
            )
        if stripped.startswith("Apache License") and (
            stripped_len < 5000
            or "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION" not in stripped
        ):
            errors.append(
                f"License text #{lic_id} is a truncated Apache notice stub ({stripped_len} chars)"
            )
        valid_ids[lic_id] = stripped_len
        listed_crates = re.findall(r"`([A-Za-z0-9_-]+) ([^` ]+)`", applies_line)
        if not listed_crates:
            errors.append(f"License text #{lic_id} lists no crates in Applies to")
        for cname, cver in listed_crates:
            if (cname, cver) not in expected_set:
                errors.append(f"License text #{lic_id} references unlocked crate {cname} {cver}")

    if not valid_ids:
        errors.append("no verbatim license text blocks parsed")

    attrib_part = text.split("## Per-crate attributions and copyright notices", 1)[1].split(
        "## Upstream NOTICE files", 1
    )[0]
    attrib_matches = re.findall(
        r"^- `([A-Za-z0-9_-]+) ([^` ]+)` \(.+?; <[^>]*>\): (.+?); License texts: (#\d+(?:, #\d+)*)(?:; Upstream NOTICE reproduced below)?$",
        attrib_part,
        flags=re.MULTILINE,
    )
    attrib_map: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for cname, cver, attrib_text, refs_raw in attrib_matches:
        refs = re.findall(r"#(\d+)", refs_raw)
        attrib_map[(cname, cver)] = (attrib_text.strip(), refs)

    missing_attrib = sorted(expected_set - set(attrib_map))
    extra_attrib = sorted(set(attrib_map) - expected_set)
    if missing_attrib:
        errors.append(
            f"per-crate attribution section missing {len(missing_attrib)} crates: {missing_attrib[:5]}"
        )
    if extra_attrib:
        errors.append(
            f"per-crate attribution section has {len(extra_attrib)} stale crates: {extra_attrib[:5]}"
        )
    for (cname, cver), (attrib_text, refs) in sorted(attrib_map.items()):
        if not attrib_text:
            errors.append(f"empty attribution for {cname} {cver}")
        elif attrib_text.startswith(("Upstream repository:", "Published crate:")):
            errors.append(f"{cname} {cver} lacks copyright or author attribution ({attrib_text!r})")
        has_full_license = False
        for ref in refs:
            if ref not in valid_ids:
                errors.append(f"{cname} {cver} references nonexistent License text #{ref}")
            elif valid_ids[ref] >= 150:
                has_full_license = True
        if refs and not has_full_license:
            errors.append(f"{cname} {cver} has no full verbatim license text (>= 150 chars)")

    return errors


def _all_crates_cached_locally(
    packages: list[tuple[str, str]],
    vendor_dir: Path | None,
    src_roots: list[Path],
    cache_roots: list[Path],
) -> bool:
    return all(
        _find_local_crate(name, version, vendor_dir, src_roots, cache_roots) is not None
        for name, version in packages
    )


def _collect_all(
    packages: list[tuple[str, str]],
    *,
    vendor_dir: Path | None,
    workers: int,
    src_roots: list[Path],
    cache_roots: list[Path],
) -> list[CrateMetadata]:
    rows: list[CrateMetadata] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(
                _extract_crate_metadata,
                name,
                version,
                vendor_dir=vendor_dir,
                src_roots=src_roots,
                cache_roots=cache_roots,
            )
            for name, version in packages
        ]
        for fut in concurrent.futures.as_completed(futures):
            rows.append(fut.result())
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lock", type=Path, default=CARGO_LOCK)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--workspace-licenses", type=Path, default=WORKSPACE_LICENSES)
    parser.add_argument("--vendor-dir", type=Path, default=None)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)

    packages = _locked_external_packages(args.lock)
    src_roots, cache_roots = _cargo_registry_roots()

    if args.check:
        errors = _verify_rendered_structure(args.lock, args.output, args.workspace_licenses)
        if errors:
            for err in errors:
                print(f"RUST_CRATES_NOTICES check failed: {err}", file=sys.stderr)
            return 1
        if not args.offline and _all_crates_cached_locally(
            packages, args.vendor_dir, src_roots, cache_roots
        ):
            try:
                ws = load_workspace_licenses(args.workspace_licenses)
                rows = _collect_all(
                    packages,
                    vendor_dir=args.vendor_dir,
                    workers=args.workers,
                    src_roots=src_roots,
                    cache_roots=cache_roots,
                )
                expected = render_markdown(rows, workspace_licenses=ws)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                print(f"RUST_CRATES_NOTICES check failed: {exc}", file=sys.stderr)
                return 1
            current = args.output.read_text(encoding="utf-8")
            if current != expected:
                print(
                    f"{args.output} is out of sync with local crate archives; "
                    "re-run python scripts/generate_rust_crate_notices.py",
                    file=sys.stderr,
                )
                return 1
        return 0

    if args.offline and not _all_crates_cached_locally(
        packages, args.vendor_dir, src_roots, cache_roots
    ):
        print(
            "Cannot regenerate RUST_CRATES_NOTICES.md with --offline: missing local crate archives",
            file=sys.stderr,
        )
        return 1

    try:
        ws = load_workspace_licenses(args.workspace_licenses)
        rows = _collect_all(
            packages,
            vendor_dir=args.vendor_dir,
            workers=args.workers,
            src_roots=src_roots,
            cache_roots=cache_roots,
        )
        rendered = render_markdown(rows, workspace_licenses=ws)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Failed to generate RUST_CRATES_NOTICES.md: {exc}", file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    mpl = [r for r in rows if "MPL" in r.declared_license.upper()]
    print(f"Wrote {args.output} ({len(rows)} crates, {len(mpl)} MPL-2.0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
