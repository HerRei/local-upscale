"""The video preview square checks a temporal bundle's SHA-256 before it loads it, as a job does."""

from __future__ import annotations

import dataclasses
import hashlib
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import localsr.core.video_engines as video_engines
import localsr.core.video_io as video_io
from localsr.core.model_catalog import ModelFile, ModelStore
from localsr.worker import server as server_module
from localsr.worker.patch_preview import PatchCache, PatchRunner
from localsr.worker.server import WorkerServer

MODEL_ID = "flashvsr_v11"
GOOD = (b"weights-one" * 64, b"weights-two" * 32)


def _settle(path: Path) -> None:
    # The stamp cache trusts only files untouched for two seconds; age them.
    old = path.stat().st_mtime - 60
    os.utime(path, (old, old))


def _bundle(tmp_path: Path, monkeypatch, contents: tuple[bytes, bytes]) -> Path:
    """A two-file stand-in for the catalog's FlashVSR bundle, on disk with ``contents``."""
    real = server_module.VIDEO_CATALOG_BY_ID[MODEL_ID]
    files = tuple(
        ModelFile(
            role=f"part{index}",
            filename=f"part{index}.bin",
            size_bytes=len(good),
            sha256=hashlib.sha256(good).hexdigest(),
            download_url="https://example.invalid/part",
        )
        for index, good in enumerate(GOOD)
    )
    model = dataclasses.replace(real, files=files)
    monkeypatch.setitem(server_module.VIDEO_CATALOG_BY_ID, MODEL_ID, model)
    root = tmp_path / "models"
    bundle = root / model.family
    bundle.mkdir(parents=True)
    for file, data in zip(files, contents, strict=True):
        assert len(data) == file.size_bytes
        (bundle / file.filename).write_bytes(data)
        _settle(bundle / file.filename)
    return bundle


def _video(tmp_path: Path) -> str:
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"not decoded: the test replaces the decoder")
    return str(path)


def _request(video: str, bundle: Path) -> dict:
    return {
        "image_path": video,
        "frame_index": 2,
        "region": {"x": 8, "y": 8, "width": 16, "height": 16},
        "padding": 4,
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 256,
        "halo": 16,
        "safe_memory": True,
        "output_scale": 2,
        "stages": [
            {
                "kind": "video_ai",
                "role": "primary",
                "model_id": MODEL_ID,
                "model_path": str(bundle),
                "params": {"engine_kind": "flashvsr", "target_resolution": 0, "frame_count": 5},
            }
        ],
    }


class _Engine:
    def release_models_except(self, _keep):
        pass


def _runner(server: WorkerServer, messages: list) -> PatchRunner:
    return PatchRunner(
        engine=_Engine(),
        model_adapter=SimpleNamespace(release=lambda: None),
        cancel_event=threading.Event(),
        emit=messages.append,
        cache=PatchCache(),
        verify_temporal_bundle=server._verify_preview_bundle,
    )


def _fake_engines(monkeypatch) -> list:
    loads: list = []

    class FakeTemporal:
        def __init__(self, bundle_dir, device, precision, *, model_id):
            loads.append(Path(bundle_dir))

        def process_frames(self, frames, **_kwargs):
            return [np.repeat(np.repeat(frame, 2, axis=0), 2, axis=1) for frame in frames]

    monkeypatch.setattr(
        video_engines,
        "resolve_video_engine",
        lambda kind: FakeTemporal if kind == "flashvsr" else None,
    )

    def frames(_path, start, end, _cancel, **_kwargs):
        for _ in range(start, end + 1):
            yield SimpleNamespace(rgb=np.full((48, 48, 3), 90, dtype=np.uint8))

    from localsr.worker import patch_preview

    monkeypatch.setattr(video_io, "decode_timed_frames", frames)
    monkeypatch.setattr(patch_preview, "_video_needs_bridge", lambda _path: False)
    return loads


def test_preview_refuses_a_bundle_of_the_right_size_but_other_bytes(tmp_path, monkeypatch):
    tampered = (b"X" * len(GOOD[0]), GOOD[1])
    bundle = _bundle(tmp_path, monkeypatch, tampered)
    loads = _fake_engines(monkeypatch)
    server = WorkerServer()
    server.model_store = ModelStore(bundle.parent)
    messages: list = []

    with pytest.raises(ValueError, match="failed its catalog SHA-256 check"):
        _runner(server, messages).run("patch-1", _request(_video(tmp_path), bundle))

    assert loads == [], "the engine must not load an unverified bundle"


def test_preview_refuses_a_bundle_outside_the_catalog_folder(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path, monkeypatch, GOOD)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    loads = _fake_engines(monkeypatch)
    server = WorkerServer()
    server.model_store = ModelStore(bundle.parent)

    with pytest.raises(ValueError, match="does not match the trusted catalog"):
        _runner(server, []).run("patch-1", _request(_video(tmp_path), elsewhere))

    assert loads == []


def test_preview_loads_a_verified_bundle_and_reuses_the_check(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path, monkeypatch, GOOD)
    loads = _fake_engines(monkeypatch)
    server = WorkerServer()
    store = ModelStore(bundle.parent)
    server.model_store = store
    hashed: list = []
    real_check = server_module.ModelStore.is_bundle_installed

    def counting(self, model):
        hashed.append(model.model_id)
        return real_check(self, model)

    monkeypatch.setattr(server_module.ModelStore, "is_bundle_installed", counting)
    messages: list = []
    runner = _runner(server, messages)
    video = _video(tmp_path)

    runner.run("patch-1", _request(video, bundle))
    assert loads == [bundle.resolve()]
    assert hashed == [MODEL_ID]
    assert type(messages[-1]).__name__ == "PatchCompleted"

    # Another square of the same video: the loaded engine is reused, nothing is checked again.
    moved = _request(video, bundle)
    moved["region"] = {"x": 20, "y": 20, "width": 16, "height": 16}
    runner.run("patch-2", moved)
    assert loads == [bundle.resolve()]
    assert hashed == [MODEL_ID]
    assert type(messages[-1]).__name__ == "PatchCompleted"
