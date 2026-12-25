#!/usr/bin/env python3
"""Fail when a package contains forbidden or unrecognized matched NVIDIA libraries.

The policy is ``packaging/nvidia/redistributables.json``. Every forbidden file,
every unrecognized native/binary file under ``nvidia/``, every file matching
``nvidia_name_pattern``, and (when scanning a directory tree) every PE binary
whose VERSIONINFO ``CompanyName`` identifies NVIDIA must match an allowed entry.
An allowed entry with ``source_build`` (NVSHMEM) also needs each matched binary in a
scanned tree to be LocalSR's own build of the Apache-2.0 source, not NVIDIA's binary.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "packaging" / "nvidia" / "redistributables.json"

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from verify_shipped_binaries import (  # noqa: E402
    PE_EXTENSIONS,
    detect_binary_format,
    detect_tracked_vendor_from_company,
    is_native_extension,
    read_pe_company_name,
)


def classify(names: list[str], policy: dict, *, tree: Path | None = None) -> dict:
    nvidia = re.compile(policy["nvidia_name_pattern"], re.IGNORECASE)
    nvidia_path = re.compile(policy.get("nvidia_path_pattern", r"(?:^|/)nvidia/"))
    allowed = [(entry, [re.compile(p) for p in entry["patterns"]]) for entry in policy["allowed"]]
    forbidden = [
        (
            entry,
            [re.compile(p) for p in entry.get("patterns", ())],
            [re.compile(p) for p in entry.get("path_patterns", ())],
        )
        for entry in policy["forbidden"]
    ]
    report: dict = {"allowed": {}, "forbidden": [], "unknown": [], "not_source_built": []}
    for path in names:
        normalized = path.replace("\\", "/")
        name = Path(normalized).name
        hit = next(
            (
                e
                for e, name_ps, path_ps in forbidden
                if any(p.search(name) for p in name_ps)
                or any(p.search(normalized) for p in path_ps)
            ),
            None,
        )
        if hit is not None:
            report["forbidden"].append(
                {"file": path, **{k: hit[k] for k in ("component", "reason")}}
            )
            continue
        entry = next((e for e, ps in allowed if any(p.search(name) for p in ps)), None)
        if entry is not None:
            problem = source_build_problem(entry, tree / path) if tree is not None else None
            if problem:
                report["not_source_built"].append(
                    {"file": path, "component": entry["component"], "reason": problem}
                )
                continue
            report["allowed"].setdefault(entry["component"], []).append(path)
            continue

        is_unknown_nvidia = bool(nvidia.search(name))
        if not is_unknown_nvidia and nvidia_path.search(normalized):
            if is_native_extension(name):
                is_unknown_nvidia = True
            elif tree is not None and detect_binary_format(tree / path) is not None:
                is_unknown_nvidia = True

        if not is_unknown_nvidia and tree is not None:
            full = tree / path
            if full.suffix.lower() in PE_EXTENSIONS or detect_binary_format(full) == "PE":
                company = read_pe_company_name(full)
                if company and detect_tracked_vendor_from_company(company) == "NVIDIA":
                    is_unknown_nvidia = True

        if is_unknown_nvidia:
            report["unknown"].append(path)

    report["ok"] = (
        not report["forbidden"] and not report["unknown"] and not report["not_source_built"]
    )
    return report


def source_build_problem(entry: dict, path: Path) -> str | None:
    """Why ``path`` is not the source build an allowed entry with ``source_build`` requires.

    NVSHMEM is allowed only as LocalSR's build of NVIDIA's Apache-2.0 source
    (scripts/build_nvshmem.py): its binary carries the pinned prefix as a marker, while
    NVIDIA's wheel binary, under the CUDA Toolkit EULA, carries NVIDIA's build path.
    """
    rule = entry.get("source_build")
    if not rule:
        return None
    real = path.resolve()
    if not real.is_file() or detect_binary_format(real) is None:
        return None  # names-only checks and non-binaries carry nothing to read
    data = real.read_bytes()
    if rule["forbidden_marker"].encode() in data:
        return f"NVIDIA's own build ({rule['forbidden_marker']!r}), not the Apache-2.0 source build"
    if rule["marker"].encode() not in data:
        return f"lacks the source build's marker {rule['marker']!r}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tree", type=Path, help="frozen worker, engine payload or AppDir")
    parser.add_argument("--policy", type=Path, default=POLICY)
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the JSON report directly to this file (never pipe through tee/Out-File)",
    )
    arguments = parser.parse_args(argv)
    policy = json.loads(arguments.policy.read_text(encoding="utf-8"))
    names = sorted(
        p.relative_to(arguments.tree).as_posix()
        for p in arguments.tree.rglob("*")
        if p.is_file() or p.is_symlink()
    )
    report = classify(names, policy, tree=arguments.tree)
    text = json.dumps(report, indent=2) + "\n"
    if arguments.output:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    if not report["ok"]:
        print(
            "NVIDIA redistribution check failed: remove the listed libraries or record a verified "
            "license basis in packaging/nvidia/redistributables.json. A not_source_built file "
            "must come from its source build (NVSHMEM: scripts/build_nvshmem.py, given to "
            "tauri_worker.spec as LOCALSR_NVSHMEM_BUILD).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
