"""Verify that worker startup defers heavy imports without changing protocol behaviour."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFERRED_MODULES = (
    "PIL",
    "urllib.request",
    "http.client",
    "ssl",
    "spandrel",
    "cv2",
    "av",
    "coremltools",
    "rawpy",
    "onnxruntime",
    "torch",
    "numpy",
    "localsr.image_models.ddcolor",
    "localsr.video_models.seedvr2",
    "localsr.video_models.flashvsr",
    "localsr.core.media_bridge",
)


def _worker_env() -> dict[str, str]:
    return dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")


def test_importing_worker_server_defers_heavy_modules():
    code = (
        "import json, sys\n"
        "from localsr.worker.server import WorkerServer\n"
        "WorkerServer()\n"
        f"targets = {DEFERRED_MODULES!r}\n"
        "loaded = [m for m in targets if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules)]\n"
        "print(json.dumps(loaded))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_worker_env(),
        timeout=30,
        check=True,
    )
    loaded = json.loads(completed.stdout.strip())
    assert loaded == [], f"Unexpected heavy modules loaded on import: {loaded}"


# What answering the handshake may not import: engine_info comes from installed files and
# versions, and these load on the warm-up thread after it (over a second on a Mac, while the
# window waits for the engine).
HANDSHAKE_DEFERRED_MODULES = (
    "torch",
    "numpy",
    "PIL",
    "av",
    "cv2",
    "spandrel",
    "coremltools",
    "onnxruntime",
    "mlx",
    "tifffile",
    "rawpy",
)


def test_answering_the_handshake_defers_heavy_modules():
    """The first start of a media runtime asks PyAV for its filters and keeps the answer
    (media_features); every later start answers the handshake without PyAV."""
    code = (
        "import json, sys\n"
        "from localsr.worker import server\n"
        "features = server._engine_features()\n"
        f"targets = {HANDSHAKE_DEFERRED_MODULES!r}\n"
        "loaded = [m for m in targets if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules)]\n"
        "print(json.dumps({'loaded': loaded, 'features': len(features)}))\n"
    )
    reports = []
    for _ in range(2):
        completed = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_worker_env(),
            timeout=60,
            check=True,
        )
        reports.append(json.loads(completed.stdout.strip().splitlines()[-1]))
    assert reports[0]["features"] == reports[1]["features"] > 0
    assert set(reports[0]["loaded"]) <= {"av"}
    assert reports[1]["loaded"] == [], f"The handshake imported: {reports[1]['loaded']}"


CAPABILITIES_DEFERRED_MODULES = (
    "av",
    "cv2",
    "tifffile",
    "PIL",
    "spandrel",
    "coremltools",
    "rawpy",
    "mlx",
    "localsr.core.image_sequence",
    "localsr.core.image_io_16bit",
)


def test_capabilities_report_defers_media_and_vision_modules():
    """Answering capabilities_request inspects devices and codec helpers without loading
    PyAV, OpenCV, Pillow, tifffile, or image-sequence readers."""
    code = (
        "import json, sys\n"
        "from localsr.core.hardware import get_capability_report\n"
        "report = get_capability_report()\n"
        f"targets = {CAPABILITIES_DEFERRED_MODULES!r}\n"
        "loaded = [m for m in targets if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules)]\n"
        "print(json.dumps({'loaded': loaded, 'devices': len(report['devices'])}))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_worker_env(),
        timeout=60,
        check=True,
    )
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["devices"] >= 1
    assert result["loaded"] == [], f"capabilities_request imported: {result['loaded']}"


def test_the_handshake_lists_match_the_feature_and_engine_checks():
    from localsr.worker import server

    features, engines = server._handshake_lists()
    assert engines == server._video_engines()
    assert features == server._engine_features(engines)


def test_non_macos_handshake_builds_video_engines_without_importing_torch(tmp_path):
    fake_torch_dir = tmp_path / "torch"
    fake_torch_dir.mkdir()
    (fake_torch_dir / "version.py").write_text(
        'from typing import Optional\ncuda: Optional[str] = "12.8"\nhip: Optional[str] = None\n',
        encoding="utf-8",
    )
    code = f"""
import importlib.metadata, json, sys
from types import SimpleNamespace
from localsr.core import video_engines
from localsr.worker import server

real_version = importlib.metadata.version
real_find_spec = video_engines.find_spec
cases = [
    ("linux", "x86_64", {{"torch": "2.13.0+cu130", "diffusers": "0.38.0"}}, None),
    ("linux", "x86_64", {{"torch": "2.13.0+rocm7.2", "diffusers": "0.38.0"}}, None),
    ("win32", "AMD64", {{"torch": "2.13.0+cu130", "diffusers": "0.38.0"}}, None),
    ("win32", "AMD64", {{"torch": "2.4.1+cpu", "diffusers": "0.38.0"}}, None),
    ("linux", "x86_64", {{"torch": "2.13.0+cpu", "diffusers": "0.38.0"}}, None),
    ("linux", "x86_64", {{"torch": "2.13.0+xpu", "diffusers": "0.38.0"}}, None),
    ("linux", "x86_64", {{"torch": "2.13.0", "diffusers": "0.38.0"}}, None),
    ("linux", "x86_64", {{"torch": "2.13.0", "diffusers": "0.38.0"}}, {str(fake_torch_dir)!r}),
]
results = []
for plat, arch, versions, torch_dir in cases:
    # Only video_engines sees the other system: faking sys.platform for the whole
    # process sent every later import down the wrong branch on a real Windows.
    video_engines.sys = SimpleNamespace(
        platform=plat, modules=sys.modules, executable=sys.executable
    )
    video_engines.platform = SimpleNamespace(machine=lambda a=arch: a)
    video_engines.version = lambda name, v=versions: v[name] if name in v else real_version(name)
    if torch_dir is not None:
        video_engines.find_spec = (
            lambda name, d=torch_dir: SimpleNamespace(submodule_search_locations=[d])
            if name == "torch"
            else real_find_spec(name)
        )
    else:
        video_engines.find_spec = real_find_spec
    features, engines = server._handshake_lists()
    torch_loaded = [m for m in sys.modules if m == "torch" or m.startswith("torch.")]
    results.append({{
        "plat": plat,
        "torch": versions["torch"],
        "torch_dir": torch_dir,
        "engines": engines,
        "has_flashvsr_feature": "video_flashvsr" in features,
        "has_seedvr2_feature": "video_seedvr2" in features,
        "torch_loaded": torch_loaded,
    }})
print(json.dumps(results))
"""
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_worker_env(),
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    results = json.loads(completed.stdout.strip().splitlines()[-1])
    for row in results:
        assert row["torch_loaded"] == [], f"torch imported on {row}: {row['torch_loaded']}"
    assert results[0]["engines"] == ["spandrel_image", "seedvr2", "flashvsr"]
    assert results[0]["has_flashvsr_feature"] is True
    assert results[1]["engines"] == ["spandrel_image", "seedvr2", "flashvsr"]
    assert results[1]["has_flashvsr_feature"] is True
    assert results[2]["engines"] == ["spandrel_image", "seedvr2", "flashvsr"]
    assert results[2]["has_flashvsr_feature"] is True
    assert results[3]["engines"] == ["spandrel_image"]
    assert results[3]["has_seedvr2_feature"] is False
    assert results[3]["has_flashvsr_feature"] is False
    assert results[4]["engines"] == ["spandrel_image", "seedvr2"]
    assert results[4]["has_flashvsr_feature"] is False
    assert results[5]["engines"] == ["spandrel_image", "seedvr2"]
    assert results[5]["has_flashvsr_feature"] is False
    assert results[6]["engines"] == ["spandrel_image", "seedvr2"]
    assert results[6]["has_flashvsr_feature"] is False
    assert results[7]["engines"] == ["spandrel_image", "seedvr2", "flashvsr"]
    assert results[7]["has_flashvsr_feature"] is True


def test_worker_startup_ready_handshake_and_capabilities():
    process = subprocess.Popen(
        [sys.executable, "-u", "-m", "localsr.worker"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        env=_worker_env(),
        text=True,
        encoding="utf-8",
    )
    assert process.stdin is not None
    assert process.stdout is not None
    messages: list[dict] = []
    try:
        while True:
            line = process.stdout.readline()
            assert line, process.stderr.read() if process.stderr is not None else ""
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            messages.append(msg)
            kind = msg.get("type")
            if kind == "worker_ready":
                process.stdin.write(
                    json.dumps(
                        {
                            "type": "handshake_request",
                            "data": {
                                "client_name": "LocalSR",
                                "client_version": "0.7.0",
                                "protocol_version": 1,
                            },
                        }
                    )
                    + "\n"
                )
                process.stdin.flush()
            elif kind == "engine_info":
                process.stdin.write(json.dumps({"type": "capabilities_request", "data": {}}) + "\n")
                process.stdin.flush()
            elif kind == "capabilities_info":
                process.stdin.write(json.dumps({"type": "shutdown_request", "data": {}}) + "\n")
                process.stdin.flush()
                break
        returncode = process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    assert returncode == 0
    by_type = {msg["type"]: msg["data"] for msg in messages if "type" in msg}
    assert "worker_ready" in by_type
    info = by_type["engine_info"]
    assert info["engine_id"] == "localsr.pytorch-spandrel"
    assert "image" in info["features"]
    assert "compare_regions" in info["features"]
    assert "preview_regions" in info["features"]
    assert "spandrel_image" in info["video_engines"]
    caps = by_type["capabilities_info"]
    assert any(device["id"] == "cpu" for device in caps["devices"])


def test_worker_server_lazy_model_adapter_and_engine_allow_override():
    from localsr.worker.server import WorkerServer

    server = WorkerServer()
    sentinel_adapter = object()
    sentinel_engine = object()
    server.model_adapter = sentinel_adapter
    server.engine = sentinel_engine
    assert server.model_adapter is sentinel_adapter
    assert server.engine is sentinel_engine


def _function_level_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module)
    return {name for name in found if name.split(".")[0] not in sys.stdlib_module_names}


def test_the_import_check_covers_every_module_the_server_defers():
    from localsr.worker.server import DEFERRED_IMPORTS, OPTIONAL_IMPORTS

    server = ROOT / "src" / "localsr" / "worker" / "server.py"
    assert set(DEFERRED_IMPORTS) | set(OPTIONAL_IMPORTS) == _function_level_imports(server)


def test_the_import_check_never_asks_for_a_module_a_release_leaves_out():
    from localsr.worker.server import DEFERRED_IMPORTS, MODEL_IMPORTS, OPTIONAL_IMPORTS

    assert not set(OPTIONAL_IMPORTS) & (set(DEFERRED_IMPORTS) | set(MODEL_IMPORTS))


def test_the_import_check_skips_an_optional_module_a_release_leaves_out(monkeypatch, capsys):
    from localsr.worker import server

    monkeypatch.setattr(server, "OPTIONAL_IMPORTS", ("localsr_module_left_out_of_this_build",))
    assert server.import_check(("localsr_module_left_out_of_this_build",)) == 0
    assert '"checked": 0' in capsys.readouterr().out


def test_the_import_check_imports_them_all_through_the_worker_entry_point():
    completed = subprocess.run(
        [sys.executable, "-m", "localsr.worker", "--import-check"],
        env=_worker_env(),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    from localsr.worker.server import DEFERRED_IMPORTS, MODEL_IMPORTS

    report = json.loads(completed.stdout.strip().splitlines()[-1])
    assert report == {"checked": len(DEFERRED_IMPORTS) + len(MODEL_IMPORTS), "failed": {}}


def test_the_import_check_names_every_module_that_is_missing(capsys):
    from localsr.worker.server import import_check

    assert import_check(("json", "localsr.no_such_module", "no_such_package")) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["checked"] == 3
    assert sorted(report["failed"]) == ["localsr.no_such_module", "no_such_package"]
    assert report["failed"]["no_such_package"].startswith("ModuleNotFoundError")


def test_model_imports_skips_torch25_only_modules_on_older_torch(monkeypatch):
    import importlib.metadata

    from localsr.worker import server

    monkeypatch.setattr(importlib.metadata, "version", lambda name: "2.2.2")
    legacy = server._model_imports()
    assert "diffusers.models.autoencoders.autoencoder_kl" not in legacy
    assert "localsr.image_models.kandinsky_sr" not in legacy
    assert "localsr.image_models.vosr.engine" not in legacy
    assert {
        "gguf",
        "localsr.core.diagnosis",
        "localsr.core.diagnosis_measures",
        "safetensors",
    } <= set(legacy)

    monkeypatch.setattr(importlib.metadata, "version", lambda name: "2.15.0")
    modern = server._model_imports()
    assert "diffusers.models.autoencoders.autoencoder_kl" in modern
    assert "localsr.image_models.kandinsky_sr" in modern
    assert "localsr.image_models.vosr.engine" in modern


def test_the_media_runtime_answer_is_kept_per_build(monkeypatch):
    import av.filter

    from localsr.core import media_features

    asked = []
    real = av.filter.filters_available

    class Filters:
        def __iter__(self):
            asked.append(1)
            return iter(real)

    monkeypatch.setattr(av.filter, "filters_available", Filters())
    expected = set(media_features.INVERSE_TELECINE_FILTERS) <= set(real)
    assert media_features.inverse_telecine_available() is expected
    assert media_features.inverse_telecine_available() is expected
    assert len(asked) == 1
    # Another build of the media runtime is asked again.
    monkeypatch.setattr(media_features, "_media_runtime_key", lambda: "another build")
    assert media_features.inverse_telecine_available() is expected
    assert len(asked) == 2
    # A damaged file is asked again and replaced.
    media_features.probe_cache_path().write_text("{not json", encoding="utf-8")
    assert media_features.inverse_telecine_available() is expected
    assert len(asked) == 3
    kept = json.loads(media_features.probe_cache_path().read_text(encoding="utf-8"))
    assert kept == {"key": "another build", "inverse_telecine": expected}
    folder = media_features.probe_cache_path().parent
    assert [path.name for path in folder.iterdir() if path.name.endswith(".tmp")] == []


def _counted_filters(monkeypatch) -> tuple[list, bool]:
    """PyAV's filter list, counting each time it is asked; and the media runtime's answer."""
    import av.filter

    from localsr.core import media_features

    asked: list = []
    real = av.filter.filters_available

    class Filters:
        def __iter__(self):
            asked.append(1)
            return iter(real)

    monkeypatch.setattr(av.filter, "filters_available", Filters())
    return asked, set(media_features.INVERSE_TELECINE_FILTERS) <= set(real)


def test_the_packaged_engine_keeps_its_film_check(monkeypatch, tmp_path):
    """A PyInstaller engine has PyAV's modules in its own folder without the package's files
    (find_spec's origin, _internal/av/__init__.py, is not on disk): its answer is kept for
    the engine's executable and PyAV's version, and it is never "no" for that reason."""
    import importlib.util
    from copy import copy

    from localsr.core import media_features

    asked, expected = _counted_filters(monkeypatch)
    internal = tmp_path / "_internal"
    (internal / "av").mkdir(parents=True)
    find_spec = importlib.util.find_spec

    def packaged_spec(name, *args, **kwargs):
        spec = find_spec(name, *args, **kwargs)
        if name == "av" and spec is not None:
            spec = copy(spec)
            spec.origin = str(internal / "av" / "__init__.py")
        return spec

    monkeypatch.setattr(importlib.util, "find_spec", packaged_spec)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)

    key = media_features._media_runtime_key()
    assert key is not None
    assert os.path.realpath(sys.executable) in key
    assert media_features.inverse_telecine_available() is expected
    assert media_features.inverse_telecine_available() is expected
    assert len(asked) == 1
    # Without any key PyAV is asked each time, as before the answer was kept.
    monkeypatch.setattr(media_features, "_media_runtime_key", lambda: None)
    assert media_features.inverse_telecine_available() is expected
    assert media_features.inverse_telecine_available() is expected
    assert len(asked) == 3


def test_two_threads_keep_the_media_runtime_answer_in_files_of_their_own(monkeypatch):
    """Diagnosis and the handshake can ask at once: each writes its own temporary file."""
    import threading

    from localsr.core import media_features

    _counted_filters(monkeypatch)
    together = threading.Barrier(2, timeout=10)
    write_text = Path.write_text

    def written_together(self, *args, **kwargs):
        result = write_text(self, *args, **kwargs)
        if self.name.endswith(".tmp"):
            together.wait()
        return result

    replaced: list[str] = []
    replace = os.replace

    def recorded(source, target):
        replaced.append(os.fspath(source))
        return replace(source, target)

    monkeypatch.setattr(Path, "write_text", written_together)
    monkeypatch.setattr(os, "replace", recorded)
    # Each thread meets a build the other has not kept, so both write.
    monkeypatch.setattr(
        media_features, "_media_runtime_key", lambda: f"build {threading.get_ident()}"
    )
    threads = [threading.Thread(target=media_features.inverse_telecine_available) for _ in "ab"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(replaced) == 2
    assert len(set(replaced)) == 2, "both threads wrote the same temporary file"
    folder = media_features.probe_cache_path().parent
    assert [path.name for path in folder.iterdir() if path.name.endswith(".tmp")] == []
