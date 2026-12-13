"""Keep PyTorch's operator registrations from resolving every loaded module's path.

While ``import torch`` runs, and again when torchvision loads with the first model,
PyTorch registers the fake implementations of its custom operators through
``torch.library.Library._register_fake``. Each registration names its caller with
``inspect.getframeinfo`` (in ``torch._library.utils.get_source``) and
``inspect.getmodule``. On a cache miss ``inspect.getmodule`` resolves the real path of
every module loaded since its last scan, one ``lstat`` per path component, and
``getframeinfo`` reads the caller's whole source file. On Linux that came to about
24 000 ``lstat`` and 2 500 ``stat`` calls between the worker's start and its first
loaded model.

Both answers are in the caller's frame already: its file name and line, and its module,
whose namespace the frame runs in. :func:`install` adds an import hook that, right after
``torch._library.utils`` and ``torch.library`` load, gives them versions of those two
lookups that read the frame. The registered sources and modules are the same; nothing
else in ``inspect`` changes. When PyTorch's code does not look as expected, the hook
leaves it alone.
"""

from __future__ import annotations

import importlib.abc
import inspect
import sys
import types

_SOURCE_MODULE = "torch._library.utils"
_LIBRARY_MODULE = "torch.library"


def frame_source(stacklevel: int) -> str:
    """``torch._library.utils.get_source``: "file:line" of the frame ``stacklevel`` up."""
    frame = sys._getframe(stacklevel)
    return f"{frame.f_code.co_filename}:{frame.f_lineno}"


class FrameInspect(types.ModuleType):
    """``inspect`` as ``torch.library`` uses it, with ``getmodule`` answering a frame
    that runs in a module's namespace from that namespace instead of from a scan."""

    def __init__(self) -> None:
        super().__init__("inspect", inspect.__doc__)

    def __getattr__(self, name: str):
        return getattr(inspect, name)

    @staticmethod
    def getmodule(obj, _filename=None):
        if isinstance(obj, types.FrameType):
            module = sys.modules.get(obj.f_globals.get("__name__", ""))
            if module is not None and getattr(module, "__dict__", None) is obj.f_globals:
                return module
        return inspect.getmodule(obj, _filename)


def _uses_getframeinfo(function) -> bool:
    code = getattr(function, "__code__", None)
    return (
        code is not None
        and code.co_argcount == 1
        and code.co_varnames[:1] == ("stacklevel",)
        and "getframeinfo" in code.co_names
    )


def patch_module(name: str, module) -> bool:
    """Swap the slow lookups in one freshly loaded module; True when it did."""
    if name == _SOURCE_MODULE and _uses_getframeinfo(getattr(module, "get_source", None)):
        module.get_source = frame_source
        return True
    if name == _LIBRARY_MODULE and getattr(module, "inspect", None) is inspect:
        module.inspect = FrameInspect()
        return True
    return False


class _PatchingLoader:
    """The real loader of one module, which patches the module after running it."""

    def __init__(self, loader, name: str) -> None:
        self._loader = loader
        self._name = name

    def __getattr__(self, attribute: str):
        return getattr(self._loader, attribute)

    def create_module(self, spec):
        return self._loader.create_module(spec)

    def exec_module(self, module) -> None:
        # The module keeps its own loader; this one only runs it.
        module.__loader__ = self._loader
        if getattr(module, "__spec__", None) is not None:
            module.__spec__.loader = self._loader
        self._loader.exec_module(module)
        try:
            patch_module(self._name, module)
        except Exception:  # noqa: BLE001 - a missed speed-up must never stop the import
            pass


class _PatchAfterLoad(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname not in (_SOURCE_MODULE, _LIBRARY_MODULE):
            return None
        try:
            for finder in sys.meta_path:
                find = getattr(finder, "find_spec", None)
                if finder is self or find is None:
                    continue
                spec = find(fullname, path, target)
                if spec is not None:
                    break
            else:
                return None
        except Exception:  # noqa: BLE001 - the regular import then finds the module itself
            return None
        if spec.loader is not None and hasattr(spec.loader, "exec_module"):
            spec.loader = _PatchingLoader(spec.loader, fullname)
        return spec


def install() -> bool:
    """Add the hook, before torch is imported; False when torch is already loaded."""
    if _SOURCE_MODULE in sys.modules or _LIBRARY_MODULE in sys.modules:
        return False
    if not any(isinstance(finder, _PatchAfterLoad) for finder in sys.meta_path):
        sys.meta_path.insert(0, _PatchAfterLoad())
    return True
