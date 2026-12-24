#!/usr/bin/env python3
"""Pick the pytest ids a merge train runs on a Windows runner before it lands.

The full Windows suite takes about 30 minutes in CI, so the train runs only the tests
most likely to break on Windows alone:

- platform tests: a skip/xfail marker (or a ``pytest.skip`` call) that names win32,
  ``os.name``, ``sys.platform`` or ``platform.system()``, and tests that use winreg or
  msvcrt;
- tests touching the files the train changed: changed test files, the test files named
  after a changed module or script (``test_<stem>*.py``), and the files that import or name
  it when there are at most MAX_IMPORTERS of them (a module half the suite imports would
  turn the subset into the full suite);
- known platform-sensitive files (``KNOWN``) and timing-ratio tests (an assert that
  compares two measured durations).

It prints one id per line (a whole file or ``file::test``), or writes them with --out.
Standard library only: it runs before the test environment exists.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Files that broke only on Windows before (WSL bash stub, Win32 host checks, helper timing).
KNOWN = (
    "tests/test_windows_*.py",
    "tests/test_*_windows.py",
    "tests/test_intel_mac_release.py",
    "tests/test_tauri_build_script.py",
)
PLATFORM_RE = re.compile(
    r"\bsys\.platform\b|\bos\.name\b|\bplatform\.system\s*\(|\bwin32\b|\bIS_WINDOWS\b"
    r"|\b_?ON_WINDOWS\b|[\"']nt[\"']"
)
WIN_API_RE = re.compile(r"\bwinreg\b|\bmsvcrt\b")
# Test files importing one changed module that are still run beside its own test_<stem> files.
MAX_IMPORTERS = 8
TIMER_CALLS = {"perf_counter", "monotonic", "perf_counter_ns", "monotonic_ns"}
# A name a helper returned a duration in (``_h, _s, _f, seconds = decode_timed(...)``).
DURATION_NAME_RE = re.compile(r"(seconds|elapsed|duration|_time|_secs?)$")


class Source:
    """Source text with line offsets, so cutting a node's text is cheap (ast's own
    get_source_segment splits the whole file on every call)."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.starts = [0]
        for line in text.splitlines(keepends=True):
            self.starts.append(self.starts[-1] + len(line))

    def segment(self, node: ast.AST) -> str:
        try:
            start = self.starts[node.lineno - 1] + node.col_offset
            end = self.starts[node.end_lineno - 1] + node.end_col_offset
        except (AttributeError, IndexError, TypeError):
            return ""
        # col offsets count UTF-8 bytes; exact for ASCII, a near cut otherwise (only regexes read it).
        return self.text[start:end]


def _is_test_def(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
        "test"
    )


def _test_nodes(tree: ast.Module):
    """(id suffix, node) for module-level tests and tests in Test* classes."""
    for node in tree.body:
        if _is_test_def(node):
            yield node.name, node
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for item in node.body:
                if _is_test_def(item):
                    yield f"{node.name}::{item.name}", item


def _marker_names_platform(source: Source, decorators: list[ast.expr]) -> bool:
    for decorator in decorators:
        text = source.segment(decorator)
        if re.search(r"\b(skipif|skip|xfail)\b", text) and PLATFORM_RE.search(text):
            return True
    return False


def _skips_on_platform(source: Source, node: ast.AST) -> bool:
    """A ``pytest.skip``/``pytest.xfail`` call inside an ``if`` that tests the platform."""
    for inner in ast.walk(node):
        if isinstance(inner, ast.If) and PLATFORM_RE.search(source.segment(inner.test)):
            for call in ast.walk(inner):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr in {"skip", "xfail"}
                ):
                    return True
    return False


def _calls_timer(expr: ast.AST) -> bool:
    for inner in ast.walk(expr):
        if isinstance(inner, ast.Call):
            func = inner.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in TIMER_CALLS:
                return True
    return False


def _names(expr: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}


def _is_timing_ratio(node: ast.AST) -> bool:
    """An assert that orders two durations measured with a real clock in this test."""
    timed: set[str] = set()
    changed = True
    assigns = [n for n in ast.walk(node) if isinstance(n, (ast.Assign, ast.AnnAssign))]
    while changed:  # names computed from timer calls or from other timed names
        changed = False
        for assign in assigns:
            value = assign.value
            if value is None:
                continue
            targets = assign.targets if isinstance(assign, ast.Assign) else [assign.target]
            names = set().union(*(_names(t) for t in targets)) - timed
            if _calls_timer(value) or _names(value) & timed:
                new = names
            elif isinstance(value, ast.Call):
                new = {n for n in names if DURATION_NAME_RE.search(n)}
            else:
                new = set()
            if new:
                timed |= new
                changed = True
    if len(timed) < 2:
        return False
    for inner in ast.walk(node):
        if isinstance(inner, ast.Assert) and isinstance(inner.test, ast.Compare):
            compare = inner.test
            if not any(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in compare.ops):
                continue
            sides = [compare.left, *compare.comparators]
            if sum(1 for side in sides if _names(side) & timed) >= 2:
                return True
    return False


def platform_ids(path: Path, rel: str) -> tuple[bool, list[str], list[str]]:
    """(whole file?, platform test ids, timing-ratio test ids) of one test file."""
    source = Source(path.read_text(encoding="utf-8"))
    try:
        tree = ast.parse(source.text)
    except SyntaxError:
        return True, [], []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets
        ):
            if PLATFORM_RE.search(source.segment(node.value)):
                return True, [], []
    plat: list[str] = []
    timing: list[str] = []
    for suffix, node in _test_nodes(tree):
        body = source.segment(node)
        if (
            _marker_names_platform(source, node.decorator_list)
            or _skips_on_platform(source, node)
            or WIN_API_RE.search(body)
        ):
            plat.append(f"{rel}::{suffix}")
        elif _is_timing_ratio(node):
            timing.append(f"{rel}::{suffix}")
    return False, plat, timing


def changed_files(root: Path, base: str, head: str) -> list[str]:
    merge_base = subprocess.run(
        ["git", "merge-base", base, head], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{merge_base}..{head}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line.strip()]


def _module_patterns(rel: str) -> list[re.Pattern[str]]:
    """Regexes that find a test importing or naming the changed source file."""
    parts = Path(rel).with_suffix("").parts
    if rel.startswith("src/") and rel.endswith(".py"):
        dotted = ".".join(p for p in parts[1:] if p != "__init__")
        package, _, stem = dotted.rpartition(".")
        patterns = [re.compile(rf"\b{re.escape(dotted)}\b")]
        if package and stem:
            patterns.append(
                re.compile(
                    rf"from\s+{re.escape(package)}\s+import\s+(\([^)]*|[^\n]*)\b{re.escape(stem)}\b"
                )
            )
        return patterns
    if rel.startswith("scripts/") and rel.endswith(".py"):
        stem = Path(rel).stem
        return [re.compile(rf"\b{re.escape(stem)}(\.py\b|[\"'])")]
    return []


def select(root: Path, changed: list[str]) -> dict[str, list[str]]:
    tests_dir = root / "tests"
    files = sorted(p for p in tests_dir.rglob("test_*.py") if "node_modules" not in p.parts)
    rels = {p: p.relative_to(root).as_posix() for p in files}
    whole: dict[str, str] = {}
    ids: dict[str, str] = {}

    for pattern in KNOWN:
        for path in sorted(root.glob(pattern)):
            whole.setdefault(path.relative_to(root).as_posix(), "known")
    for path, rel in rels.items():
        is_whole, plat, timing = platform_ids(path, rel)
        if is_whole:
            whole.setdefault(rel, "platform")
        for i in plat:
            ids.setdefault(i, "platform")
        for i in timing:
            ids.setdefault(i, "timing")

    texts: dict[str, str] = {}
    for rel in changed:
        if rel.startswith("tests/") and Path(rel).name.startswith("test_") and rel.endswith(".py"):
            if (root / rel).is_file():
                whole.setdefault(rel, "changed")
            continue
        patterns = _module_patterns(rel)
        if not patterns:
            continue
        stem = Path(rel).stem
        importers = []
        for path, test_rel in rels.items():
            if test_rel not in texts:
                texts[test_rel] = path.read_text(encoding="utf-8", errors="replace")
            named = re.fullmatch(rf"test_{re.escape(stem)}(_\w+)?\.py", path.name)
            if named:
                whole.setdefault(test_rel, "tests of " + rel)
            elif any(p.search(texts[test_rel]) for p in patterns):
                importers.append(test_rel)
        # A widely imported module (image_io, the worker server) would pull in most of the suite;
        # then only its own test files run here, and the full suite stays with ci.yml.
        if len(importers) <= MAX_IMPORTERS:
            for test_rel in importers:
                whole.setdefault(test_rel, "imports " + rel)

    selected = sorted(whole)
    selected += sorted(i for i in ids if i.split("::", 1)[0] not in whole)
    reasons = {**{i: ids[i] for i in ids}, **whole}
    return {"ids": selected, "reasons": [f"{i}\t{reasons[i]}" for i in selected]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base", default="origin/l/080-rc2", help="branch the train merges onto")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument(
        "--changed", nargs="*", help="changed files (repo-relative); default: git diff from --base"
    )
    parser.add_argument("--out", type=Path, help="write the ids here instead of printing them")
    parser.add_argument(
        "--serial",
        action="append",
        default=[],
        help="test file that must run alone (written to --serial-out instead)",
    )
    parser.add_argument("--serial-out", type=Path)
    parser.add_argument("--explain", action="store_true", help="print each id with its reason")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    changed = (
        args.changed if args.changed is not None else changed_files(root, args.base, args.head)
    )
    result = select(root, changed)
    if args.explain:
        print("\n".join(result["reasons"]))
        return 0
    serial = set(args.serial)
    parallel = [i for i in result["ids"] if i.split("::", 1)[0] not in serial]
    alone = [i for i in result["ids"] if i.split("::", 1)[0] in serial]
    if args.out:
        args.out.write_text("".join(f"{i}\n" for i in parallel), encoding="utf-8")
    else:
        sys.stdout.write("".join(f"{i}\n" for i in parallel))
    if args.serial_out:
        args.serial_out.write_text("".join(f"{i}\n" for i in alone), encoding="utf-8")
    print(
        f"selected {len(parallel)} ids (+{len(alone)} serial) from {len(changed)} changed files",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
