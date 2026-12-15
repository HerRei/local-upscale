"""CUDA policy and CUDA-free regression tests for the source benchmark kit."""

import importlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from localsr.core.cuda_policy import cuda_policy

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def kit(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    return importlib.import_module("scripts.cuda_kit.run")


@pytest.mark.parametrize(
    ("cc", "modern", "fp8", "fp4", "half"),
    [
        ((6, 0), False, False, False, "packed"),
        ((6, 1), False, False, False, "limited"),
        ((7, 0), False, False, False, "tensor"),
        ((7, 5), False, False, False, "sku-dependent"),
        ((8, 0), True, False, False, "tensor"),
        ((8, 6), True, False, False, "tensor"),
        ((8, 9), True, True, False, "tensor"),
        ((9, 0), True, True, False, "tensor"),
        ((10, 0), True, True, True, "tensor"),
        ((12, 0), True, True, True, "tensor"),
    ],
)
def test_cuda_policy_keeps_eager_and_math_on_every_generation(cc, modern, fp8, fp4, half):
    policy = cuda_policy(cc)
    assert "fp32" in policy.precision
    assert "math" in policy.attention
    assert policy.compilation(triton=False) == ("eager",)
    assert ("flash" in policy.attention) is modern
    assert ("cudnn" in policy.attention) is modern
    assert ("bf16" in policy.precision) is modern
    assert ("tf32" in policy.precision) is modern
    assert ("fp8" in policy.precision) is fp8
    assert ("nvfp4" in policy.precision) is fp4
    assert policy.fp16_arithmetic == half


def test_unclassified_cuda_capability_falls_back_conservatively():
    policy = cuda_policy((13, 1))
    assert policy.precision == ("fp32",)
    assert policy.attention == ("auto", "math")
    assert policy.compilation(triton=True) == ("eager",)


def test_manifests_run_from_source_without_torch_or_downloads(kit, tmp_path):
    manifests = ROOT / "scripts/cuda_kit/manifests"
    for name in ("p100", "t4", "l4", "rtxpro6000"):
        path = manifests / f"{name}.yaml"
        manifest = kit.load_manifest(path)
        command = [
            sys.executable,
            "-m",
            "scripts.cuda_kit.run",
            "--manifest",
            str(path),
            "--budget-min",
            "90",
            "--out",
            str(tmp_path / name),
            "--dry-run",
        ]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True)
        assert str(ROOT / "src/localsr/__init__.py") in result.stdout
        assert "Estimated total" in result.stdout
        assert not (tmp_path / name).exists()
        for case in manifest.cases:
            assert case.trials[0].name == "baseline"
            assert len({json.dumps(t.options, sort_keys=True) for t in case.trials}) == len(
                case.trials
            )
            assert all(len(file.sha256) == 64 for file in kit.files_for(case.engine, case.model))
        if name == "rtxpro6000":
            assert manifest.minutes <= 90
            assert len(manifest.cases) <= 5
        else:
            from scripts.cuda_kit.plan import ENGINES

            assert {case.engine for case in manifest.cases} == ENGINES


def test_weight_cache_uses_only_requested_pinned_files_and_repairs_bad_bytes(
    kit, monkeypatch, tmp_path
):
    import hashlib

    from localsr.core.model_catalog import ModelFile
    from scripts.cuda_kit import weights

    payload = b"pinned weights"
    item = ModelFile(
        "weights",
        "nested/weights.gguf",
        len(payload),
        hashlib.sha256(payload).hexdigest(),
        "https://huggingface.co/owner/repo/resolve/sha/weights.gguf",
    )
    monkeypatch.setattr(weights, "files_for", lambda *_: (item,))
    downloads = []

    def fetch(model, destination, **_):
        assert model == item
        downloads.append(destination)
        destination.write_bytes(payload)
        return destination

    monkeypatch.setattr(weights.catalog, "download_model", fetch)
    # The mocked bytes are tiny, and no actual download or application directory is used.
    monkeypatch.setattr(weights, "MAC_RESERVE", 0)
    first = kit.install(tmp_path, "seedvr2", "a", 10)
    second = kit.install(tmp_path, "seedvr2", "b", 10)
    assert (first / item.filename).read_bytes() == (second / item.filename).read_bytes() == payload
    assert len(downloads) == 1
    (first / item.filename).unlink()
    (first / item.filename).write_bytes(b"x" * len(payload))
    assert (kit.install(tmp_path, "seedvr2", "a", 10) / item.filename).read_bytes() == payload
    assert len(downloads) == 1


def test_quality_is_byte_identical_or_records_pixel_error(kit):
    from scripts.cuda_kit.metrics import quality

    source = np.full((2, 2), 127, dtype=np.uint8)
    original, baseline = quality(source)
    identical, _ = quality(source.copy(), baseline)
    changed, _ = quality(source + 1, baseline)
    invalid, _ = quality(np.full(source.shape, np.nan), baseline)
    assert identical["output_sha256"] == original["output_sha256"]
    assert identical["psnr_db"] == "inf"
    assert changed["psnr_db"] == pytest.approx(48.1308)
    assert changed["normalized_max_abs_error"] == pytest.approx(1 / 255)
    assert invalid["finite"] is False


def test_interval_resolves_a_low_noise_change_and_retains_zero_for_noise(kit):
    baseline = [1 + i * 1e-5 for i in range(14)]
    variant = [x * 0.999 for x in baseline]
    result = kit.time_reduction(baseline, variant)
    assert result["estimate_pct"] == pytest.approx(0.1)
    assert result["ci95_pct"][0] > 0
    overlap = kit.time_reduction([1.0, 1.1, 0.9] * 4, [1.0, 1.1, 0.9] * 4)
    assert overlap["ci95_pct"][0] < 0 < overlap["ci95_pct"][1]


def test_trace_counts_gpu_kernels_and_host_synchronization_separately(kit, tmp_path):
    from scripts.cuda_kit.metrics import summarize_trace

    trace = tmp_path / "trace.json"
    trace.write_text(
        json.dumps(
            {
                "traceEvents": [
                    {"cat": "user_annotation", "name": "stage/inference", "ts": 0, "dur": 15},
                    {
                        "cat": "cuda_runtime",
                        "name": "cudaLaunchKernel",
                        "ts": 1,
                        "args": {"correlation": 7},
                    },
                    {"cat": "cuda_runtime", "name": "cudaStreamSynchronize", "ts": 5},
                    {"cat": "cuda_runtime", "name": "cudaFree", "ts": 8},
                    {
                        "cat": "kernel",
                        "name": "conv",
                        "ts": 20,
                        "dur": 4,
                        "args": {"correlation": 7},
                    },
                    {
                        "cat": "gpu_memcpy",
                        "name": "HtoD",
                        "ts": 10,
                        "dur": 1,
                        "args": {"bytes": 100},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    summary = summarize_trace(trace)
    assert (
        summary["stages"]["inference"]
        == summary["totals"]
        == {
            "gpu_kernels": 1,
            "gpu_kernel_us_sum": 4,
            "gpu_memcpy_bytes": 100,
            "host_launch_calls": 1,
            "host_sync_calls": 1,
            "driver_free_calls": 1,
        }
    )


def test_budget_refuses_to_start_an_entry_it_cannot_fit(kit, monkeypatch, tmp_path):
    from scripts.cuda_kit.plan import Case, Manifest, Trial

    case = Case(
        "gemm", "gemm", None, (128, 128, 64), 600, 1, 3, None, None, (Trial("baseline", {}),), 5
    )
    manifest = Manifest((7, 5), (case,), 0, {}, None)
    monkeypatch.setattr(kit, "load_manifest", lambda _: manifest)
    monkeypatch.setattr(
        kit, "environment", lambda *_: {"gpu": "T4", "capability": (7, 5), "localsr": "src"}
    )
    monkeypatch.setattr(kit, "_spawn", lambda *_: pytest.fail("Budget started a GPU subprocess"))
    output = tmp_path / "out"
    command = [
        "--manifest",
        str(tmp_path / "manifest"),
        "--out",
        str(output),
        "--budget-min",
        "0.01",
    ]
    assert kit.main(command) == 0
    assert json.loads((output / "trials.jsonl").read_text())["status"] == "deferred"
    assert json.loads((output / "summary.json").read_text())["deferred_or_timed_out"] == 1


def test_blackwell_confirmation_carries_only_in_budget_cheap_card_winners(kit, tmp_path):
    manifest = kit.load_manifest(ROOT / "scripts/cuda_kit/manifests/rtxpro6000.yaml")
    results = tmp_path / "confirmable.jsonl"
    raw = {
        "name": "photo-span",
        "engine": "photo",
        "model": "span_photo_x4",
        "shape": [320, 192, 1],
        "estimate_seconds": 10,
        "profile_seconds": 5,
        "variants": {"faster": {"channels_last": True}},
        "baseline": {"tile": 128},
    }
    results.write_text(
        json.dumps({"gain_pct": 2, "case": raw})
        + "\n"
        + json.dumps({"gain_pct": 1, "case": raw})
        + "\n",
        encoding="utf-8",
    )
    confirmed = kit._confirmation_plan(manifest, results, 90)
    assert len(confirmed.cases) == len(manifest.cases) + 1
    assert confirmed.cases[-1].trials[-1].options == {"tile": 128, "channels_last": True}
    assert confirmed.minutes < 90
    assert kit._confirmation_plan(manifest, results, 10) == manifest


def test_nvfp4_probe_codes_round_trip_the_exact_e2m1_operands(kit):
    import torch

    from scripts.cuda_kit.probes import _operands

    lut = torch.tensor([0, 0.5, 1, 1.5, 2, 3, 4, 6, 0, -0.5, -1, -1.5, -2, -3, -4, -6])
    for values, packed in _operands(4, 6, 64, torch.device("cpu")):
        assert torch.equal(values[:, ::2], lut[(packed & 15).long()])
        assert torch.equal(values[:, 1::2], lut[(packed >> 4).long()])


def test_optional_sage_attention_and_smoke_gate_return_unavailable_cleanly(kit):
    from localsr.core.triton_compile import run_triton_smoke_test
    from scripts.cuda_kit.engines import Unavailable
    from scripts.cuda_kit.probes import attention_context

    with pytest.raises(Unavailable, match="Ampere"):
        attention_context("sage", cuda_policy((7, 5)), (7, 5))
    with pytest.raises(Unavailable, match="Blackwell"):
        attention_context("sage3", cuda_policy((8, 9)), (8, 9))

    ok, elapsed, err = run_triton_smoke_test(
        "cpu",
        compile_fn=lambda fn: (
            lambda _x: (_ for _ in ()).throw(RuntimeError("Triton unsupported on sm_75"))
        ),
    )
    assert ok is False
    assert elapsed >= 0.0
    assert "sm_75" in (err or "")

    ok_pass, _, err_pass = run_triton_smoke_test("cpu", compile_fn=lambda fn: fn)
    assert ok_pass is True
    assert err_pass is None


def test_kit_calls_to_load_model_match_the_engine_signature():
    """Every InferenceEngine.load_model call in the kit binds to the real signature."""
    import ast
    import inspect

    from localsr.core.inference import InferenceEngine

    signature = inspect.signature(InferenceEngine.load_model)
    calls = 0
    for path in sorted((ROOT / "scripts" / "cuda_kit").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "load_model"
            ):
                continue
            calls += 1
            positional = [object()] * (1 + len(node.args))  # self + the call's positionals
            keywords = {keyword.arg: object() for keyword in node.keywords if keyword.arg}
            try:
                signature.bind(*positional, **keywords)
            except TypeError as error:
                pytest.fail(f"{path.name}:{node.lineno} load_model call does not bind: {error}")
    assert calls >= 2


def test_kit_kvsr_overrides_keep_a_valid_window_overlap():
    """A batch override must keep 2 * overlap <= window - 1 (windows.py rule)."""
    import ast

    source = (ROOT / "scripts" / "cuda_kit" / "engines.py").read_text()
    assert "overlap=min(plan.overlap, (window - 1) // 2)" in source
    for window in range(1, 40):
        for overlap in range(0, 20):
            kept = min(overlap, (window - 1) // 2)
            assert 0 <= kept and 2 * kept <= window - 1
    assert ast.parse(source)


def test_kit_kandinsky_imagesr_uses_a_valid_creativity():
    """The ImageSR case must pass a creativity the engine accepts (0-8), not a step count."""
    from localsr.image_models.kandinsky_sr import DEFAULT_CREATIVITY
    from localsr.image_models.kandinsky_sr.engine import timestep_for

    source = (ROOT / "scripts" / "cuda_kit" / "engines.py").read_text()
    assert "run_into(pipeline, tensor, 2, DEFAULT_CREATIVITY, result)" in source
    timestep_for(2, DEFAULT_CREATIVITY)
