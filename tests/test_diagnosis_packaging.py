"""The photo check's calibration file ships with the engine: as package data of the wheel and
in the frozen worker, as the other data files of `localsr.core` do."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "diagnosis_calibration.json"


def test_calibration_is_package_data():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert NAME in project["tool"]["setuptools"]["package-data"]["localsr.core"]


def test_calibration_is_in_the_frozen_worker():
    spec = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    assert f'SOURCE / "localsr" / "core" / "{NAME}"' in spec


def test_calibration_file_exists_where_the_engine_reads_it():
    from localsr.core import diagnosis

    assert diagnosis.CALIBRATION_PATH == ROOT / "src" / "localsr" / "core" / NAME
    assert diagnosis.CALIBRATION_PATH.is_file()


def test_opencv_face_haar_cascades_are_in_the_frozen_worker():
    spec = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    assert "haarcascade_frontalface_default.xml" in spec
    assert "haarcascade_frontalface_alt2.xml" in spec
