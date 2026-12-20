"""Benchmark v4 is frozen (docs/benchmark.md). Every value that decides a v4 score is pinned
here. A failure means a change would make scores incomparable: it needs a new benchmark
version and the owner's decision, not an updated constant."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from localsr.core import benchmark_v4
from localsr.core import benchmark_v4_spec as spec
from localsr.core import synthetic_weights as sw

ROOT = Path(__file__).resolve().parents[1]

SPEC_DIGEST = "2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13"
WORKLOAD_DIGESTS = {
    "bench_v4_pulse_64x8": "f6e290357a5cfd61764e3feea3be1a3e7eb225545252ee67bc291201fcdf5f55",
    "bench_v4_realplksr_64x28": "63acbf9899f8c5cfcbba660762984d2dae81441282510b1a9ac5f9e5a9c1fb07",
}
# Names and shapes of the real catalog checkpoints the workloads copy (localsr_quick_x4_v1
# and realplksr_nomoswebphoto_x4, sha256-checked when the file was made).
SHAPE_DIGESTS = {
    "bench_v4_pulse_64x8": "61cd54c48da4d10376caf7a19a2120fdf66a0a743d9283c29779439c2aa643c0",
    "bench_v4_realplksr_64x28": "c09f81a53d5d0680bc976098d76567c3b32969623a153521a06b6b6afcc60e43",
}


def test_generator_is_frozen():
    # SplitMix64's published first output for state 0.
    assert sw.splitmix64(0) == 0xE220A8397B1DCDAF
    assert sw.fnv1a64(b"w") == 12638202593718436950
    assert sw.tensor_seed("w") == 17402493569907601871
    assert sw.uniform(sw.tensor_seed("w"), 8).tolist() == [
        -0.7136737108230591,
        -0.7988147735595703,
        0.42867565155029297,
        0.6390153169631958,
        -0.7388598918914795,
        0.8968017101287842,
        0.392528772354126,
        0.5349674224853516,
    ]
    # The values sit on a 2**-23 grid, so float32 holds them exactly.
    u = sw.uniform(12345, 4096)
    assert np.array_equal(u, u.astype(np.float32).astype(np.float64))


def test_scenes_are_frozen():
    digests = {
        (256, 256): "6ec1ca426e7e70e03b9608c0959290d3a1e1aaeed741ef25bc4a17737e60c80c",
        (512, 384): "a52554c28dadb3844db003e142c01738f244bcd6acf04463ca4e886f5e6e4478",
        (1024, 768): "47cd3395b6218e19579ac069b43cd6b22d0bc98ab7c5feb14bed02b29850dae4",
    }
    for (width, height), digest in digests.items():
        assert hashlib.sha256(spec.scene_pixels(width, height).tobytes()).hexdigest() == digest
    pixels = spec.scene_pixels(512, 384)
    assert pixels.min() >= 32 and pixels.max() <= 223


def test_spec_is_frozen():
    assert spec.VERSION == "localsr-benchmark-v4"
    assert spec.WORKLOAD_IDS == {
        "quick": "bench_v4_pulse_64x8",
        "best": "bench_v4_realplksr_64x28",
        "cleanup": "bench_v4_cleanup",
    }
    assert spec.WEIGHTS == {"quick": 0.42, "best": 0.43, "cleanup": 0.15}
    assert spec.REFERENCES == {"quick": 0.3591, "best": 7.706, "cleanup": 0.047743}
    assert spec.BUCKET_PARTS == {
        "cpu": ("quick", "best", "cleanup"),
        "gpu": ("quick", "best"),
        "npu": ("quick",),
    }
    assert spec.PSNR_FLOOR_DB == {"gpu": 50.0, "npu": 45.0}
    assert spec.TARGET_CV == 0.05
    assert spec.spec_digest() == SPEC_DIGEST


def test_score_files_hold_the_frozen_tensors(tmp_path):
    for workload_id, digest in WORKLOAD_DIGESTS.items():
        entry = spec.workloads()["workloads"][workload_id]
        assert entry["digest"] == digest
        assert sw.content_digest(benchmark_v4.workload_state(workload_id)) == digest
        path, ok = benchmark_v4.prepare_workload(workload_id, tmp_path)
        assert ok and sw.read_digest(path) == digest


def test_workloads_copy_the_catalog_checkpoints_shapes():
    for workload_id, digest in SHAPE_DIGESTS.items():
        entries = spec.workloads()["workloads"][workload_id]["entries"]
        blob = json.dumps([[e["name"], e["shape"]] for e in entries]).encode("utf-8")
        assert hashlib.sha256(blob).hexdigest() == digest


def test_part_scores_and_rounding():
    assert spec.part_score("quick", 0.3591) == 1000
    assert spec.part_score("best", 7.706) == 1000
    assert spec.part_score("cleanup", 0.047743) == 1000
    assert spec.part_score("quick", 3.001) == 120
    # Halves round up, as JavaScript's Math.round does (Python's round() would give 2).
    assert spec.round_half_up(2.5) == 3
    assert spec.round_half_up(1002.5) == 1003
    assert spec.part_score("quick", 1e9) == 1
    assert spec.round_significant(0.0476012) == 0.0476
    assert spec.round_significant(76.5549) == 76.55
    assert spec.round_significant(7.68349) == 7.683
    assert spec.weighted_geomean({"quick": 1003, "best": 1003, "cleanup": 1003}) == 1003
    assert spec.weighted_geomean({"quick": 120, "best": 101, "cleanup": 1003}) == 153
    assert spec.weighted_geomean({"quick": 601, "best": 1003}) == 779


def test_golden_cpu_output_of_the_light_workload(tmp_path):
    assert _cpu_golden_delta("quick", tmp_path) <= spec.GOLDEN_TOLERANCE


def test_golden_cpu_output_of_the_heavy_workload(tmp_path):
    assert _cpu_golden_delta("best", tmp_path) <= spec.GOLDEN_TOLERANCE


def test_golden_output_of_the_cleanup_step():
    scene = spec.CLEANUP_SCENE
    output = benchmark_v4.cleanup_pass(spec.scene_tensor(scene))
    pixels = np.clip(np.rint(output.numpy() * 255.0), 0, 255).astype(np.uint8)
    delta = benchmark_v4.golden_delta(
        pixels, spec.workloads()["cleanup"]["golden"], (3, scene.height, scene.width)
    )
    assert delta <= spec.GOLDEN_TOLERANCE


def test_cross_language_fixture_matches_the_spec():
    fixture = json.loads(
        (ROOT / "desktop" / "src" / "lib" / "benchmark-versions.fixture.json").read_text()
    )
    assert fixture["engine_workload_version"] == spec.VERSION
    assert fixture["references"] == {spec.VERSION: spec.REFERENCES}
    assert fixture["weights"] == spec.WEIGHTS
    assert fixture["workload_ids"] == spec.WORKLOAD_IDS
    assert fixture["bucket_parts"] == {k: list(v) for k, v in spec.BUCKET_PARTS.items()}
    assert fixture["psnr_floor_db"] == spec.PSNR_FLOOR_DB


# The golden checks run in a child process: the heavy one needs about 2.5 GB on a Mac CPU (an
# unfolded 17x17 kernel), and a test worker would hold that memory for the rest of the run.
GOLDEN_CHILD = """
import sys, threading
from pathlib import Path

import torch

from localsr.core import benchmark_v4
from localsr.core import benchmark_v4_spec as spec
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import ModelAdapter

part, folder = sys.argv[1], Path(sys.argv[2])
path, ok = benchmark_v4.prepare_workload(spec.WORKLOAD_IDS[part], folder)
assert ok
adapter = ModelAdapter()
engine = InferenceEngine(adapter)
engine.neural_engine_enabled = False
info = adapter.inspect(str(path))
device, precision = engine.load_model(str(path), "cpu", spec.SCORE_PRECISION, info)
assert precision == torch.float32, precision
scene = spec.SCENES[1]
output = engine.process_frame(
    img_tensor=spec.scene_tensor(scene).contiguous(),
    model_info=info,
    tile_size=scene.tile_size,
    halo=spec.HALO,
    cancel_event=threading.Event(),
    progress_callback=lambda *_args: None,
    safe_memory=False,
    device=device,
)
engine.release_model(str(path))
golden = spec.workloads()["workloads"][spec.WORKLOAD_IDS[part]]["golden_s2"]
print(benchmark_v4.golden_delta(output, golden, (3, scene.height * 4, scene.width * 4)))
"""


def _cpu_golden_delta(part: str, folder: Path) -> float:
    child = subprocess.run(
        [sys.executable, "-c", GOLDEN_CHILD, part, str(folder)],
        env=dict(os.environ, PYTHONPATH=str(ROOT / "src")),
        capture_output=True,
        text=True,
        timeout=280,
    )
    assert child.returncode == 0, child.stderr[-4000:]
    return float(child.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("part", ["quick", "best"])
def test_workload_architecture(part):
    entry = spec.workloads()["workloads"][spec.WORKLOAD_IDS[part]]
    assert entry["scale"] == 4
    assert entry["part"] == part
