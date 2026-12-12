"""The suite keeps every cache and scratch folder of the engine out of the user's own."""

from pathlib import Path

import pytest


def test_the_default_cache_and_work_folders_stay_inside_the_test(tmp_path):
    pytest.importorskip("numpy")
    from localsr.core import gpu_guard, output_writer

    assert gpu_guard.gate_cache_directory().is_relative_to(tmp_path)
    assert output_writer.default_work_directory().is_relative_to(tmp_path)


def test_the_core_ml_cache_variable_points_into_the_test(tmp_path, monkeypatch):
    import os

    from localsr.core import coreml_runtime

    assert Path(os.environ[coreml_runtime.CACHE_ENV]).is_relative_to(tmp_path)
