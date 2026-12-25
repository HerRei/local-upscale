#!/usr/bin/env python3
"""Collect the copyright and licence notices of WebKitGTK's source files into one text file.

    webkitgtk_file_notices.py TARBALL OUT     read the pinned webkitgtk-<version>.tar.xz
    webkitgtk_file_notices.py --dir DIR OUT   read an unpacked tree (tests)

Why: WebKit's BSD-style files say "Redistributions in binary form must reproduce the above
copyright notice", and the copyright holders differ from file to file (Apple, Google, Igalia,
Mozilla, the Chromium and ANGLE authors, and many more). The component licence files that
build_webkitgtk.sh ships carry only one holder each. This script reads the header comment of
every source file in the directories the Linux build compiles from, groups the files by their
licence text, and writes each licence text once with every copyright line found above it, so the
AppImage carries all of them. It reads only the pinned tarball, so a cached build needs no rebuild.

Directories left out are the ones the build never compiles into what the AppImage ships: tests,
tools, scripts, docs, the WebDriver and WebGPU (both off), mimalloc (off on x86_64), gtest and
unifdef, and ANGLE's own third_party tree except Chromium's zlib wrapper.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass, field

HEAD_BYTES = 32768
SKIP_PREFIXES = (
    "Source/ThirdParty/gtest/",
    "Source/ThirdParty/unifdef/",
    "Source/WebDriver/",
    "Source/WebGPU/",
    "Source/bmalloc/mimalloc/",
    "Source/cmake/",
    "Source/ThirdParty/ANGLE/util/",
)
ANGLE_THIRD_PARTY = "Source/ThirdParty/ANGLE/third_party/"
ANGLE_THIRD_PARTY_KEPT = ("Source/ThirdParty/ANGLE/third_party/zlib/google/",)
SKIP_PARTS = frozenset(
    {
        "test",
        "tests",
        "Tests",
        "testing",
        "unittests",
        "test_utils",
        "test_files",
        "perf_tests",
        "capture_tests",
        "tools",
        "Tools",
        "scripts",
        "Scripts",
        "docs",
        "Documentation",
        "samples",
        "examples",
        "example",
        "bench",
        "benchmarks",
        "fuzz",
        "fuzzers",
        "gm",
        "experimental",
    }
)
SKIP_SUFFIXES = (
    ".png",
    ".gif",
    ".jpg",
    ".ico",
    ".pfb",
    ".ttf",
    ".woff",
    ".woff2",
    ".bcmap",
    ".icc",
    ".pkm",
    ".bin",
    ".a",
    ".so",
)
COMMENT_BLOCKS = re.compile(
    r"/\*.*?\*/"  # C block comment
    r"|(?:^[ \t]*//[^\n]*\n?)+"  # run of // lines
    r"|(?:^[ \t]*#(?![ \t]*(?:include|import|define|undef|if|ifdef|ifndef|elif|else|endif|pragma|error|warning|line)\b)[^\n]*\n?)+"
    r"|<!--.*?-->",
    re.S | re.M,
)
LICENCE_WORDS = re.compile(
    r"copyright|licen[cs]e|SPDX-License-Identifier|permission is|redistribution", re.I
)
# A holder line starts with the copyright; "must retain the above copyright notice" does not.
COPYRIGHT_LINE = re.compile(
    r"^\s*(?:portions\s+(?:are\s+)?)?(?:copyright\b|\(c\)\s*\d|©)|^\s*all rights reserved\.?\s*$",
    re.I,
)
MARKER = re.compile(r"^[ \t]*(?:/\*+|\*+/|\*(?!/)|//+|#+|<!--|-->)?[ \t]?")


def wanted(path: str) -> bool:
    if not path.startswith("Source/") or path.endswith(SKIP_SUFFIXES):
        return False
    if path.startswith(SKIP_PREFIXES):
        return False
    if path.startswith(ANGLE_THIRD_PARTY) and not path.startswith(ANGLE_THIRD_PARTY_KEPT):
        return False
    return not any(part in SKIP_PARTS for part in path.split("/")[:-1])


def notice_block(text: str) -> list[str] | None:
    """The first comment block near the top that names a copyright or licence, unmarked."""
    for match in COMMENT_BLOCKS.finditer(text):
        block = match.group(0)
        if not LICENCE_WORDS.search(block):
            continue
        lines = []
        for raw in block.replace("\r", "").split("\n"):
            line = MARKER.sub("", raw, count=1).rstrip()
            line = re.sub(r"[ \t]*\*+/$|[ \t]*-->$", "", line).rstrip()
            lines.append(line)
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        return lines or None
    return None


@dataclass
class Group:
    text: list[str]
    sample: str
    files: int = 0
    copyrights: set[str] = field(default_factory=set)


def split_notice(lines: list[str]) -> tuple[list[str], list[str]]:
    holders, body = [], []
    for line in lines:
        (holders if COPYRIGHT_LINE.search(line) and len(line) < 240 else body).append(line)
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    return [" ".join(h.split()) for h in holders], body


def collect(files: Iterator[tuple[str, bytes]]) -> tuple[dict[str, Group], int, int]:
    groups: dict[str, Group] = {}
    scanned = without = 0
    for path, head in files:
        if b"\0" in head[:4096]:
            continue
        scanned += 1
        lines = notice_block(head.decode("utf-8", "replace"))
        if lines is None:
            without += 1
            continue
        holders, body = split_notice(lines)
        key = hashlib.sha256(" ".join(" ".join(body).split()).lower().encode()).hexdigest()
        group = groups.setdefault(key, Group(text=body, sample=path))
        if path < group.sample:  # the same output whatever order the files come in
            group.text, group.sample = body, path
        group.files += 1
        group.copyrights.update(holders)
    return groups, scanned, without


def from_tarball(tarball: str) -> Iterator[tuple[str, bytes]]:
    with tarfile.open(tarball, "r:*") as tar:
        for member in tar:
            if not member.isfile():
                continue
            path = member.name.split("/", 1)[1] if "/" in member.name else member.name
            if wanted(path):
                handle = tar.extractfile(member)
                if handle is not None:
                    yield path, handle.read(HEAD_BYTES)


def from_dir(root: str) -> Iterator[tuple[str, bytes]]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            path = os.path.relpath(full, root).replace(os.sep, "/")
            if wanted(path) and os.path.isfile(full) and not os.path.islink(full):
                with open(full, "rb") as handle:
                    yield path, handle.read(HEAD_BYTES)


def render(groups: dict[str, Group], scanned: int, without: int, source: str) -> str:
    ordered = sorted(groups.values(), key=lambda g: (-g.files, g.sample))
    out = [
        f"Copyright and licence notices of the WebKitGTK source files ({source})",
        "",
        "Collected by LocalSR's scripts/webkitgtk_file_notices.py from the header comment of every",
        f"file in the directories the AppImage's WebKitGTK build compiles from: {scanned} files read,",
        f"{scanned - without} with a notice, grouped into {len(ordered)} licence texts. Each group lists",
        "every copyright line found in its files, then the licence text those files carry. Files",
        "without a notice of their own, and files that only point to a LICENSE file, are under their",
        "component's licence file, which is in this folder too (THIRD_PARTY_NOTICES.md names them).",
        "",
    ]
    for number, group in enumerate(ordered, 1):
        out.append("=" * 78)
        out.append(f"Licence text {number}: {group.files} file(s), for example {group.sample}")
        out.append("=" * 78)
        out.extend(sorted(group.copyrights) or ["(no copyright line in these headers)"])
        out.append("")
        out.extend(
            group.text
            or ["(the files name only their copyright; see the component's licence file)"]
        )
        out.append("")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--dir", action="store_true", help="SOURCE is an unpacked tree, not a tarball"
    )
    parser.add_argument("source")
    parser.add_argument("out")
    args = parser.parse_args(argv)
    files = from_dir(args.source) if args.dir else from_tarball(args.source)
    groups, scanned, without = collect(files)
    if scanned == 0 or not groups:
        print(
            f"webkitgtk_file_notices: no source files with notices in {args.source}",
            file=sys.stderr,
        )
        return 1
    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write(render(groups, scanned, without, os.path.basename(args.source.rstrip("/"))))
    print(f"webkitgtk_file_notices: {scanned} files, {len(groups)} licence texts -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
