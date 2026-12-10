#!/usr/bin/env python3
"""Verify that a Python environment's OpenCV provides every ``cv2`` API used by LocalSR.

Scans ``src/localsr`` (or ``--source``) using Python's ``ast`` module for all ``cv2``
attribute accesses, ``from cv2 import ...`` bindings, and ``getattr``/``hasattr`` lookups,
then probes ``--python-env PYTHON`` in isolated mode (``-I``) to ensure every referenced
name exists.

Exit status:
    0: every referenced ``cv2`` attribute is present;
    1: ``import cv2`` failed or one or more attributes are missing;
    2: the verifier could not run (bad arguments, missing source tree, probe failure).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "src" / "localsr"

PROBE = r"""
import json, sys

names = json.load(sys.stdin)
out = {"python": sys.version.split()[0], "executable": sys.executable}
try:
    import cv2
except Exception as exc:  # noqa: BLE001 - report every import failure
    out["error"] = f"import cv2 failed: {type(exc).__name__}: {exc}"
    print(json.dumps(out))
    raise SystemExit(0)

out["cv2_version"] = getattr(cv2, "__version__", None)
out["cv2_file"] = getattr(cv2, "__file__", None)
missing = []
for dotted in names:
    target = cv2
    found = True
    for part in dotted.split("."):
        if hasattr(target, part):
            target = getattr(target, part)
        else:
            found = False
            break
    if not found:
        missing.append(dotted)
out["missing"] = missing
print(json.dumps(out))
"""


@dataclass(frozen=True)
class Reference:
    name: str
    path: str
    line: int

    @property
    def location(self) -> str:
        return f"{self.path}:{self.line}"


class VerifierError(RuntimeError):
    """The verifier could not run (exit status 2)."""


def _is_import_module_cv2(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "importlib"
        and node.func.attr == "import_module"
        and len(node.args) >= 1
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "cv2"
    )


def _find_cv2_helper_functions(tree: ast.AST) -> set[str]:
    """Find helper functions in a module whose sole purpose is returning ``cv2``."""
    helpers: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        local_aliases: set[str] = set()
        returns_cv2 = False
        for stmt in ast.walk(node):
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.name == "cv2":
                        local_aliases.add(alias.asname or "cv2")
            elif isinstance(stmt, ast.Return) and stmt.value is not None:
                if _is_import_module_cv2(stmt.value):
                    returns_cv2 = True
                elif isinstance(stmt.value, ast.Name) and stmt.value.id in local_aliases:
                    returns_cv2 = True
        if returns_cv2:
            helpers.add(node.name)
    return helpers


def scan_file(path: Path, *, root: Path | None = None) -> list[Reference]:
    """Return every ``cv2`` attribute reference in one Python source file."""
    display_path = (
        path.relative_to(root).as_posix()
        if root is not None and path.is_relative_to(root)
        else str(path)
    )
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    helper_funcs = _find_cv2_helper_functions(tree)

    # Map variable names -> prefix tuple in cv2 (e.g. "cv2" -> (), "dnn" -> ("dnn",))
    prefixes: dict[str, tuple[str, ...]] = {}
    self_cv2_attrs: set[str] = set()
    references: list[Reference] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "cv2":
                    prefixes[alias.asname or "cv2"] = ()
        elif isinstance(node, ast.ImportFrom) and node.module == "cv2":
            for alias in node.names:
                if alias.name != "*":
                    references.append(Reference(alias.name, display_path, node.lineno))
                    prefixes[alias.asname or alias.name] = (alias.name,)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if _is_import_module_cv2(node.value) or (
                isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id in helper_funcs
            ):
                if isinstance(target, ast.Name):
                    prefixes[target.id] = ()
            elif (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
                and isinstance(node.value, ast.Name)
                and node.value.id in prefixes
                and prefixes[node.value.id] == ()
            ):
                self_cv2_attrs.add(target.attr)
            elif (
                isinstance(target, ast.Name)
                and isinstance(node.value, ast.Attribute)
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id == "self"
                and node.value.attr in self_cv2_attrs
            ):
                prefixes[target.id] = ()

    def resolve_chain(expr: ast.AST) -> tuple[str, ...] | None:
        if isinstance(expr, ast.Name) and expr.id in prefixes:
            return prefixes[expr.id]
        if _is_import_module_cv2(expr):
            return ()
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Name)
            and expr.func.id in helper_funcs
        ):
            return ()
        if (
            isinstance(expr, ast.Attribute)
            and isinstance(expr.value, ast.Name)
            and expr.value.id == "self"
            and expr.attr in self_cv2_attrs
        ):
            return ()
        if isinstance(expr, ast.Attribute):
            base = resolve_chain(expr.value)
            if base is not None:
                return (*base, expr.attr)
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Name)
            and expr.func.id == "getattr"
            and len(expr.args) >= 2
            and isinstance(expr.args[1], ast.Constant)
            and isinstance(expr.args[1].value, str)
        ):
            base = resolve_chain(expr.args[0])
            if base is not None:
                return (*base, expr.args[1].value)
        return None

    # Track Attribute nodes that are merely intermediate bases of an outer Attribute
    # (e.g. `cv2.dnn` inside `cv2.dnn.readNetFromTFLite`) so we record the leaf chain once.
    intermediate_attrs: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute):
            intermediate_attrs.add(id(node.value))

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and id(node) not in intermediate_attrs:
            chain = resolve_chain(node)
            if chain:
                references.append(Reference(".".join(chain), display_path, node.lineno))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"getattr", "hasattr"}
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            # Skip getattr() that is itself the base of an outer getattr/hasattr/Attribute
            base = resolve_chain(node.args[0])
            if base is not None:
                references.append(
                    Reference(".".join((*base, node.args[1].value)), display_path, node.lineno)
                )

    return sorted(references, key=lambda ref: (ref.line, ref.name))


def scan_source_tree(source_root: Path, *, repo_root: Path | None = ROOT) -> dict[str, list[str]]:
    """Scan all Python files under ``source_root`` and map ``cv2`` name -> sorted ``file:line`` list."""
    if not source_root.is_dir():
        raise VerifierError(f"Source directory does not exist: {source_root}")
    by_name: dict[str, set[str]] = defaultdict(set)
    for path in sorted(source_root.rglob("*.py")):
        for ref in scan_file(path, root=repo_root):
            by_name[ref.name].add(ref.location)
    # If both "dnn" (from getattr(cv2, "dnn", None)) and "dnn.readNetFromTFLite" appear, keep both
    # or let both be probed cleanly; both are valid cv2 lookups.
    return {name: sorted(locs) for name, locs in sorted(by_name.items())}


def run_probe(python: str, names: list[str], timeout: int = 120) -> dict:
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    try:
        result = subprocess.run(
            [python, "-I", "-c", PROBE],
            input=json.dumps(names),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VerifierError(f"Cannot run probe with {python}: {exc}") from exc
    lines = [line for line in result.stdout.splitlines() if line.startswith("{")]
    if result.returncode != 0 or not lines:
        raise VerifierError(
            f"Probe failed in {python} (exit {result.returncode}): {result.stderr.strip()[-2000:]}"
        )
    return json.loads(lines[-1])


def verify_environment(
    python: str,
    source_root: Path = DEFAULT_SOURCE,
    *,
    repo_root: Path | None = ROOT,
) -> dict:
    usage = scan_source_tree(source_root, repo_root=repo_root)
    names = sorted(usage)
    probe = run_probe(python, names)
    if "error" in probe:
        return {
            "passed": False,
            "source": str(source_root),
            "python": probe.get("executable") or python,
            "cv2_version": None,
            "cv2_file": None,
            "checked_count": len(names),
            "missing": [],
            "failures": [{"check": "import", "message": probe["error"], "items": []}],
        }

    missing_names = sorted(probe.get("missing", []))
    missing_entries = [
        asdict(MissingEntry(name=name, locations=usage[name])) for name in missing_names
    ]
    failures = []
    if missing_entries:
        formatted = [
            f"cv2.{entry['name']} ({', '.join(entry['locations'])})" for entry in missing_entries
        ]
        failures.append(
            {
                "check": "missing_attributes",
                "message": f"{len(missing_entries)} cv2 attribute(s) used by {source_root} are missing",
                "items": formatted,
            }
        )
    return {
        "passed": not failures,
        "source": str(source_root),
        "python": probe.get("executable") or python,
        "cv2_version": probe.get("cv2_version"),
        "cv2_file": probe.get("cv2_file"),
        "checked_count": len(names),
        "missing": missing_entries,
        "failures": failures,
    }


@dataclass(frozen=True)
class MissingEntry:
    name: str
    locations: list[str]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--python-env", required=True, metavar="PYTHON", help="Interpreter whose cv2 to probe"
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help="Source tree to scan (default: src/localsr)",
    )
    parser.add_argument("--output", type=Path, help="Also write the JSON report to this file")
    args = parser.parse_args(argv)
    try:
        report = verify_environment(args.python_env, args.source)
    except VerifierError as exc:
        print(json.dumps({"passed": False, "error": str(exc)}, indent=2))
        print(f"error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(report, indent=2)
    print(text)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")

    for failure in report["failures"]:
        print(f"FAIL {failure['check']}: {failure['message']}", file=sys.stderr)
        for item in failure["items"]:
            print(f"    - {item}", file=sys.stderr)
    if report["passed"]:
        print(f"PASS ({report['checked_count']} cv2 attributes verified)", file=sys.stderr)
    else:
        print("FAIL: OpenCV API check failed", file=sys.stderr)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
