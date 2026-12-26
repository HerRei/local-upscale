"""The suite's private home (conftest.private_home): no test sees the machine's own caches."""

from __future__ import annotations

import os
from pathlib import Path


def test_home_and_cache_folders_are_private(tmp_path_factory):
    base = tmp_path_factory.getbasetemp().resolve()
    assert Path.home().resolve().is_relative_to(base)
    assert Path(os.path.expanduser("~")).resolve().is_relative_to(base)
    for name in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "LOCALAPPDATA", "APPDATA"):
        assert Path(os.environ[name]).resolve().is_relative_to(base), name


def test_undo_in_a_test_keeps_the_private_home(monkeypatch, tmp_path_factory):
    """24 Dec: monkeypatch.undo() in a test dropped the suite's LOCALSR_PROBE_CACHE, and the
    MLX check read the dev Mac's own probe cache."""
    from localsr.core import video_engines

    base = tmp_path_factory.getbasetemp().resolve()
    monkeypatch.setenv("HOME", "/nonexistent-home")
    monkeypatch.delenv("LOCALSR_PROBE_CACHE", raising=False)
    monkeypatch.undo()
    assert Path.home().resolve().is_relative_to(base)
    assert video_engines.mlx_probe_cache_path().resolve().is_relative_to(base)
    monkeypatch.delenv("LOCALSR_PROBE_CACHE")
    # Even without the override the default location is inside the private home.
    assert video_engines.mlx_probe_cache_path().resolve().is_relative_to(Path.home().resolve())
