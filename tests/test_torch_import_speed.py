"""PyTorch's operator registrations name their caller from the caller's frame.

Without the hook every registration that misses ``inspect``'s module cache resolves the
real path of every module loaded so far (thousands of ``lstat`` calls per engine start).
"""

import importlib.util
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from localsr.worker import torch_import

SOURCE = Path(__file__).resolve().parents[1] / "src"


def via_getframeinfo(stacklevel):
    frame = inspect.getframeinfo(sys._getframe(stacklevel))
    return f"{frame.filename}:{frame.lineno}"


def registrar(source):
    return source(2)


def caller(source):
    return registrar(source)


def test_frame_source_names_the_caller_as_getframeinfo_does():
    assert caller(torch_import.frame_source) == caller(via_getframeinfo)


def test_frame_inspect_finds_the_same_module_as_inspect():
    frames = torch_import.FrameInspect()
    here = sys._getframe()
    assert frames.getmodule(here) is inspect.getmodule(here) is sys.modules[__name__]
    # A frame whose namespace is no module's falls back to inspect itself.
    namespace = {"__name__": "not_a_module", "sys": sys}
    exec("frame = sys._getframe()", namespace)
    assert frames.getmodule(namespace["frame"]) is inspect.getmodule(namespace["frame"])
    assert frames.getmodule(inspect.signature) is inspect
    assert frames.signature is inspect.signature


def test_patch_module_leaves_unexpected_code_alone():
    class Utils:
        @staticmethod
        def get_source(level, extra):
            return "kept"

    class Library:
        inspect = object()

    assert not torch_import.patch_module("torch._library.utils", Utils)
    assert not torch_import.patch_module("torch.library", Library)
    assert Utils.get_source(1, 2) == "kept"


IMPORT_TORCH = """
import json, os, sys
calls = [0]
real = os.path.realpath
def counting(*args, **kwargs):
    calls[0] += 1
    return real(*args, **kwargs)
os.path.realpath = counting
if sys.argv[1] == "hook":
    from localsr.worker import torch_import
    assert torch_import.install()
import torch
from torch._library.simple_registry import singleton
registered = []
for name, entry in sorted(singleton._data.items()):
    kernel = entry.fake_impl.kernel
    if kernel is None:
        continue
    cells = [c.cell_contents for c in (getattr(kernel.func, "__closure__", None) or ())]
    registered.append([name, kernel.source, kernel.func.__qualname__,
                       sorted(c for c in cells if isinstance(c, str))])
print(json.dumps({"realpath": calls[0], "registered": registered}))
"""


def import_torch(mode):
    environment = dict(os.environ, PYTHONPATH=str(SOURCE))
    output = subprocess.run(
        [sys.executable, "-c", IMPORT_TORCH, mode],
        capture_output=True,
        text=True,
        check=True,
        env=environment,
        timeout=300,
    ).stdout
    return json.loads(output.strip().splitlines()[-1])


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="needs PyTorch")
def test_importing_torch_resolves_no_module_paths():
    plain = import_torch("plain")
    if plain["realpath"] < 200:
        pytest.skip("this PyTorch does not scan the loaded modules")
    hooked = import_torch("hook")
    assert hooked["realpath"] < plain["realpath"] / 10
    # The same operators, registered from the same places and modules.
    assert plain["registered"]
    assert hooked["registered"] == plain["registered"]


def test_install_refuses_once_torch_is_loaded(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch.library", object())
    before = list(sys.meta_path)
    assert not torch_import.install()
    assert sys.meta_path == before
