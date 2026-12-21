from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_verifier():
    path = ROOT / "scripts" / "verify_opencv_api.py"
    spec = importlib.util.spec_from_file_location("_verify_opencv_api_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verifier = _load_verifier()


def test_scan_file_detects_direct_alias_from_and_dynamic_cv2_usage(tmp_path: Path):
    sample = tmp_path / "sample.py"
    sample.write_text(
        "\n".join(
            [
                "import importlib",
                "import cv2",
                "import cv2 as cv_alias",
                "from cv2 import inpaint, INPAINT_TELEA as TELEA",
                "def _import_cv2():",
                "    return importlib.import_module('cv2')",
                "def run():",
                "    a = cv2.imdecode(b'', cv2.IMREAD_UNCHANGED)",
                "    b = cv_alias.imencode('.png', a)",
                "    c = _import_cv2().cvtColor(a, cv2.COLOR_BGR2RGB)",
                "    d = cv2.dnn.readNetFromTFLite(b'')",
                "    e = getattr(cv2, 'DISOpticalFlow_create', None)",
                "    f = hasattr(getattr(cv2, 'dnn', None), 'readNetFromTFLite')",
                "    return inpaint, TELEA, b, c, d, e, f",
            ]
        ),
        encoding="utf-8",
    )

    refs = verifier.scan_file(sample, root=tmp_path)
    by_name = {}
    for ref in refs:
        by_name.setdefault(ref.name, []).append(ref.location)

    assert "inpaint" in by_name
    assert "INPAINT_TELEA" in by_name
    assert by_name["imdecode"] == ["sample.py:8"]
    assert by_name["IMREAD_UNCHANGED"] == ["sample.py:8"]
    assert by_name["imencode"] == ["sample.py:9"]
    assert by_name["cvtColor"] == ["sample.py:10"]
    assert by_name["COLOR_BGR2RGB"] == ["sample.py:10"]
    assert by_name["dnn.readNetFromTFLite"] == ["sample.py:11", "sample.py:13"]
    assert by_name["DISOpticalFlow_create"] == ["sample.py:12"]


def test_scan_file_detects_self_cv2_and_helper_wrapper(tmp_path: Path):
    sample = tmp_path / "wrapper.py"
    sample.write_text(
        "\n".join(
            [
                "def _cv2():",
                "    import cv2 as _cv2_module",
                "    return _cv2_module",
                "class Helper:",
                "    def __init__(self):",
                "        import cv2",
                "        self._cv2 = cv2",
                "    def go(self, img):",
                "        cv2 = self._cv2",
                "        return cv2.warpAffine(img, None, (1, 1)), _cv2().Canny(img, 1, 2)",
            ]
        ),
        encoding="utf-8",
    )
    refs = verifier.scan_file(sample, root=tmp_path)
    names = {ref.name: ref.location for ref in refs}
    assert names["warpAffine"] == "wrapper.py:10"
    assert names["Canny"] == "wrapper.py:10"


def _files_for(locations: list[str]) -> set[str]:
    files: set[str] = set()
    for location in locations:
        path, sep, lineno = location.rpartition(":")
        assert sep == ":" and lineno.isdigit() and int(lineno) > 0, location
        files.add(path)
    return files


def test_scan_source_tree_finds_real_localsr_cv2_calls():
    usage = verifier.scan_source_tree(ROOT / "src" / "localsr")
    assert "src/localsr/core/repair.py" in _files_for(usage["inpaint"])
    assert "src/localsr/core/remove_objects.py" in _files_for(usage["inpaint"])
    assert "src/localsr/core/exemplar_fill.py" in _files_for(usage["inpaint"])
    assert "src/localsr/core/image_io_16bit.py" in _files_for(usage["imdecode"])
    assert "src/localsr/core/image_io_16bit.py" in _files_for(usage["imencode"])
    assert "src/localsr/core/faces/landmarks.py" in _files_for(usage["dnn.readNetFromTFLite"])
    assert "src/localsr/core/diagnosis.py" in _files_for(usage["data.haarcascades"])


def test_main_reports_missing_attributes_with_locations(tmp_path: Path, monkeypatch, capsys):
    src = tmp_path / "src"
    src.mkdir()
    (src / "mod.py").write_text(
        "import cv2\nimg = cv2.imdecode(b'', cv2.IMREAD_UNCHANGED)\ncv2.inpaint(img, None, 3, 1)\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        verifier,
        "run_probe",
        lambda python, names: {
            "python": "3.11.16",
            "executable": python,
            "cv2_version": "4.10.0",
            "cv2_file": "/fake/cv2/__init__.py",
            "missing": ["IMREAD_UNCHANGED", "imdecode", "inpaint"],
        },
    )
    out_json = tmp_path / "report.json"
    code = verifier.main(
        ["--python-env", "/fake/python", "--source", str(src), "--output", str(out_json)]
    )
    assert code == 1
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["passed"] is False
    assert {entry["name"] for entry in report["missing"]} == {
        "IMREAD_UNCHANGED",
        "imdecode",
        "inpaint",
    }
    assert "mod.py:2" in captured.err
    assert "mod.py:3" in captured.err
    assert out_json.is_file()


def test_main_passes_and_handles_import_or_missing_source_errors(
    tmp_path: Path, monkeypatch, capsys
):
    src = tmp_path / "src"
    src.mkdir()
    (src / "ok.py").write_text("import cv2\ncv2.resize(None, (1, 1))\n", encoding="utf-8")

    monkeypatch.setattr(
        verifier,
        "run_probe",
        lambda python, names: {
            "python": "3.11.16",
            "executable": python,
            "cv2_version": "4.10.0",
            "cv2_file": "/fake/cv2/__init__.py",
            "missing": [],
        },
    )
    assert verifier.main(["--python-env", "/fake/python", "--source", str(src)]) == 0
    assert json.loads(capsys.readouterr().out)["passed"] is True

    monkeypatch.setattr(
        verifier,
        "run_probe",
        lambda python, names: {
            "executable": python,
            "error": "import cv2 failed: No module named cv2",
        },
    )
    assert verifier.main(["--python-env", "/fake/python", "--source", str(src)]) == 1
    assert json.loads(capsys.readouterr().out)["failures"][0]["check"] == "import"

    assert verifier.main(["--python-env", "/fake/python", "--source", str(tmp_path / "nope")]) == 2
