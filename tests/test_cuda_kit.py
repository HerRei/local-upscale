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
            assert len(manifest.cases) <= 8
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
    row = json.loads((output / "trials.jsonl").read_text())
    assert row["status"] == "skipped"
    assert "budget" in row["reason"]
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
    from localsr.core.triton_runtime import run_triton_smoke_test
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


def test_variant_applied_check_rejects_noop_variants(kit):
    """A variant whose requested option had no effect must raise VariantNotAppliedError."""
    from scripts.cuda_kit.engines import VariantNotAppliedError, verify_variant_applied
    from scripts.cuda_kit.plan import Case, Trial

    case = Case(
        "seedvr2-fp8-storage",
        "seedvr2",
        "seedvr2_3b_fp8",
        (160, 96, 9),
        130,
        2,
        6,
        38,
        0.1,
        (
            Trial("baseline", {}),
            Trial("compile-regional", {"compile": "regional"}),
            Trial("seed_tuning-torchao_fp8", {"seed_tuning": "torchao_fp8"}),
        ),
        16,
    )
    with pytest.raises(VariantNotAppliedError, match="compile"):
        verify_variant_applied(
            case,
            case.trials[1],
            {},
            {"compiled_blocks": 0, "compiled_modules": 0},
            {},
        )
    with pytest.raises(VariantNotAppliedError, match="torchao_fp8"):
        verify_variant_applied(
            case,
            case.trials[2],
            {},
            {"torchao_fp8_linears": 0},
            {},
        )
    ok = verify_variant_applied(
        case,
        case.trials[2],
        {},
        {"torchao_fp8_linears": 192},
        {},
    )
    assert ok["effective"] is True


def test_unavailable_kernel_and_sage_headdim_errors_classify_as_unavailable(kit):
    from scripts.cuda_kit.worker import classify_unavailable_error

    assert classify_unavailable_error(RuntimeError("No available kernel. Aborting execution."))
    assert classify_unavailable_error(AssertionError("headdim should be in [64, 96, 128]."))
    assert classify_unavailable_error(RuntimeError("CUDA out of memory")) is None


def test_ground_truth_metrics_and_dual_gate_selection(kit):
    from scripts.cuda_kit.metrics import ground_truth_quality
    from scripts.cuda_kit.plan import Case, Trial
    from scripts.cuda_kit.run import _passes_ground_truth, _quality_gate_mode

    gt = np.linspace(0, 255, 64 * 64 * 3, dtype=np.uint8).reshape(64, 64, 3)
    good = np.clip(gt.astype(np.int16) + 1, 0, 255).astype(np.uint8)
    broken = np.zeros_like(gt)

    m_good = ground_truth_quality([good], [gt])
    m_broken = ground_truth_quality([broken], [gt])
    assert m_good["gt_psnr_db"] > 40.0
    assert m_good["gt_ssim"] > 0.98
    assert m_broken["gt_psnr_db"] < 15.0
    assert m_broken["gt_ssim"] < 0.2

    case = Case(
        "seedvr2-q4",
        "seedvr2",
        "seedvr2_3b_q4",
        (160, 96, 9),
        150,
        2,
        6,
        38,
        0.1,
        (
            Trial("baseline", {}),
            Trial("batch-9", {"batch": 9}),
            Trial("allocator-expandable_segments", {"allocator": "expandable_segments"}),
        ),
        18,
    )
    assert _quality_gate_mode(case, case.trials[1]) == "ground_truth"
    assert _quality_gate_mode(case, case.trials[2]) == "reference"

    base_rec = {"samples": [{"finite": True, "shape_matches_baseline": True, **m_good}]}
    good_rec = {"samples": [{"finite": True, "shape_matches_baseline": True, **m_good}]}
    bad_rec = {"samples": [{"finite": True, "shape_matches_baseline": True, **m_broken}]}
    assert _passes_ground_truth(good_rec, base_rec) is True
    assert _passes_ground_truth(bad_rec, base_rec) is False


def test_trial_time_limit_accounts_for_startup_and_compile_overhead(kit):
    from scripts.cuda_kit.plan import Case, Trial
    from scripts.cuda_kit.run import trial_time_limit_seconds

    case = Case(
        "rife",
        "rife",
        "rife_4_26",
        (640, 384, 5),
        45,
        2,
        20,
        45,
        0.06,
        (Trial("baseline", {}), Trial("compile-default", {"compile": "default"})),
        5,
    )
    base_limit = trial_time_limit_seconds(case, case.trials[0], remaining_seconds=3600)
    compile_limit = trial_time_limit_seconds(case, case.trials[1], remaining_seconds=3600)
    assert base_limit >= 120
    assert compile_limit >= base_limit + 120


def test_real_media_pair_builds_ground_truth_and_natural_deblur_input(kit):
    from scripts.cuda_kit.engines import media_pair
    from scripts.cuda_kit.plan import Case, Trial

    sr_case = Case(
        "photo-span",
        "photo",
        "span_photo_x4",
        (64, 48, 1),
        10,
        1,
        3,
        45,
        0.06,
        (Trial("baseline", {}),),
        0,
    )
    sr_in, sr_gt = media_pair(sr_case, {})
    assert len(sr_in) == 1 and sr_in[0].shape == (48, 64, 3)
    assert sr_gt is not None and sr_gt[0].shape == (192, 256, 3)

    deblur_case = Case(
        "restoration-deblur",
        "restoration",
        "nafnet_gopro_deblur",
        (160, 120, 1),
        10,
        1,
        3,
        45,
        0.06,
        (Trial("baseline", {}),),
        0,
    )
    deb_in, deb_gt = media_pair(deblur_case, {})
    assert deb_gt is not None and deb_in[0].shape == deb_gt[0].shape == (120, 160, 3)
    assert not np.array_equal(deb_in[0], deb_gt[0])

    rife_case = Case(
        "rife", "rife", "rife_4_26", (128, 96, 5), 10, 1, 3, 45, 0.06, (Trial("baseline", {}),), 0
    )
    rife_in, rife_gt = media_pair(rife_case, {})
    assert len(rife_in) == 5 and rife_gt is not None and len(rife_gt) == 4


def test_manifests_drop_invalid_imagesr_tiles_and_size_frame_transfer(kit):
    for name in ("p100", "t4", "l4"):
        manifest = kit.load_manifest(ROOT / f"scripts/cuda_kit/manifests/{name}.yaml")
        by_name = {c.name: c for c in manifest.cases}
        assert by_name["frame-transfer"].estimate_seconds >= 60
        imagesr_variants = {t.name for t in by_name["kandinsky-imagesr"].trials}
        assert "tile-256" not in imagesr_variants
        assert "tile-384" not in imagesr_variants
    t4_manifest = kit.load_manifest(ROOT / "scripts/cuda_kit/manifests/t4.yaml")
    t4_i2i = next(c for c in t4_manifest.cases if c.name == "kandinsky-i2i")
    assert t4_i2i.estimate_seconds >= 6000


def test_kandinsky_imagesr_compile_switch_stays_eager_on_cpu_and_validates_env():
    from types import SimpleNamespace

    import torch

    from localsr.image_models.kandinsky_sr.engine import maybe_compile_kandinsky_imagesr

    fake_pipe = SimpleNamespace(
        device=torch.device("cpu"),
        low_memory=None,
        transformer=torch.nn.Identity(),
    )
    assert maybe_compile_kandinsky_imagesr(fake_pipe, env={}) is None
    assert maybe_compile_kandinsky_imagesr(fake_pipe, tile_count=64, env={}) is None
    with pytest.raises(ValueError, match="LOCALSR_KANDINSKY_IMAGESR_COMPILE"):
        maybe_compile_kandinsky_imagesr(
            fake_pipe, env={"LOCALSR_KANDINSKY_IMAGESR_COMPILE": "bogus"}
        )


def test_requirements_ort_resolves_against_lock_for_py311_and_py313():
    """Check the notebook requirements against both Python environments in uv.lock."""
    import tomllib

    from packaging.markers import Marker
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version

    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    numpy_pins = [pkg for pkg in lock["package"] if pkg["name"] == "numpy"]
    locked_ort = Version(
        next(pkg["version"] for pkg in lock["package"] if pkg["name"] == "onnxruntime")
    )
    for python_version, numpy_range in (("3.11.0", ">=1.24,<2"), ("3.13.0", ">=2.1,<3")):
        env = {
            "python_full_version": python_version,
            "sys_platform": "linux",
            "platform_machine": "x86_64",
        }
        (locked_numpy,) = [
            Version(pkg["version"])
            for pkg in numpy_pins
            if any(Marker(marker).evaluate(env) for marker in pkg["resolution-markers"])
        ]
        assert locked_numpy in SpecifierSet(numpy_range)

    lines = [
        line.strip()
        for line in (ROOT / "scripts/cuda_kit/requirements-ort.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    index_flags = [line for line in lines if line.startswith("--")]
    reqs = {
        Requirement(line).name.lower(): Requirement(line)
        for line in lines
        if not line.startswith("--")
    }

    # Keep the pinned export stack on the ONNX 1.18 dependency path.
    if "ml-dtypes" in reqs:
        assert Version("0.4.1") in reqs["ml-dtypes"].specifier
        assert Version("0.5.0") not in reqs["ml-dtypes"].specifier
    assert "onnx" in reqs
    assert Version("1.18.0") in reqs["onnx"].specifier
    assert Version("1.19.0") not in reqs["onnx"].specifier
    assert "onnxruntime-gpu" in reqs
    assert locked_ort in reqs["onnxruntime-gpu"].specifier
    assert "tensorrt-cu13" in reqs
    assert Version("10.16.1.11") in reqs["tensorrt-cu13"].specifier
    assert Version("11.0.0") not in reqs["tensorrt-cu13"].specifier
    assert any("pypi.nvidia.com" in flag for flag in index_flags)


def test_tensorrt_provider_options_use_ort_boolean_strings(kit, tmp_path):
    """ORT 1.32 rejects '1'/'0' for TensorRT boolean options and requires 'True'/'False'."""
    from scripts.cuda_kit.routes import _tensorrt_provider_options

    opts_fp16 = _tensorrt_provider_options({"device_id": "0"}, tmp_path, fp16=True)
    opts_fp32 = _tensorrt_provider_options({"device_id": "0"}, tmp_path, fp16=False)
    assert opts_fp16["trt_engine_cache_enable"] == "True"
    assert opts_fp16["trt_timing_cache_enable"] == "True"
    assert opts_fp16["trt_fp16_enable"] == "True"
    assert opts_fp32["trt_engine_cache_enable"] == "True"
    assert opts_fp32["trt_timing_cache_enable"] == "True"
    assert opts_fp32["trt_fp16_enable"] == "False"


def test_apply_torchao_fp8_upcasts_fp8_bias_as_well_as_weight_on_cpu(kit, monkeypatch):
    """SeedVR2 FP8-storage checkpoints store bias in float8_e4m3fn; torchao needs bf16 bias."""
    import types

    import torch
    import torch.nn.functional as F

    from scripts.cuda_kit.engines import _apply_torchao_fp8

    linear = torch.nn.Linear(16, 16, bias=True)
    with torch.no_grad():
        linear.weight.data = linear.weight.data.to(torch.float8_e4m3fn)
        linear.bias.data = linear.bias.data.to(torch.float8_e4m3fn)

    class _FakeFP8Tensor(torch.Tensor):
        pass

    def fake_quantize_(module, _config, filter_fn=None):
        x = torch.randn(2, 16, dtype=torch.bfloat16)
        for name, sub in module.named_modules():
            if filter_fn is not None and not filter_fn(sub, name):
                continue
            if isinstance(sub, torch.nn.Linear):
                assert sub.weight.dtype == torch.bfloat16
                assert sub.bias is not None and sub.bias.dtype == torch.bfloat16
                # Confirm the upcast linear executes cleanly with bf16 activations and bias.
                out = F.linear(x, sub.weight, sub.bias)
                assert out.dtype == torch.bfloat16
                sub.weight = torch.nn.Parameter(sub.weight.data.as_subclass(_FakeFP8Tensor))

    fake_quant = types.ModuleType("torchao.quantization")
    fake_quant.Float8DynamicActivationFloat8WeightConfig = lambda: object()
    fake_quant.quantize_ = fake_quantize_
    fake_torchao = types.ModuleType("torchao")
    fake_torchao.quantization = fake_quant
    monkeypatch.setitem(sys.modules, "torchao", fake_torchao)
    monkeypatch.setitem(sys.modules, "torchao.quantization", fake_quant)
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _dev=None: (8, 9))

    count = _apply_torchao_fp8(linear, torch.device("cpu"))
    assert count == 1
    assert linear.bias.dtype == torch.bfloat16


def test_compile_cache_cells_and_breakeven_calculation(kit):
    """Kit supports cold/warm compile cache cells, validates warm hits, and computes break-even."""
    from scripts.cuda_kit.engines import VariantNotAppliedError, verify_variant_applied
    from scripts.cuda_kit.plan import Case, Trial
    from scripts.cuda_kit.run import compile_breakeven_summary

    for name in ("t4", "l4", "rtxpro6000"):
        manifest = kit.load_manifest(ROOT / f"scripts/cuda_kit/manifests/{name}.yaml")
        by_name = {c.name: c for c in manifest.cases}
        assert "imagesr-compile-cache" in by_name
        assert "rife-compile-cache" in by_name
        img_trials = {t.name: t.options for t in by_name["imagesr-compile-cache"].trials}
        assert img_trials["regional-cold"]["compile_cache"] == "cold"
        assert img_trials["regional-warm"]["compile_cache"] == "warm"
        rife_trials = {t.name: t.options for t in by_name["rife-compile-cache"].trials}
        assert rife_trials["reduce-overhead-cold"]["compile_cache"] == "cold"
        assert rife_trials["reduce-overhead-warm"]["compile_cache"] == "warm"
        if name == "rtxpro6000":
            assert manifest.minutes <= 90

    case = Case(
        "imagesr-compile-cache",
        "imagesr",
        "kandinsky_imagesr_2_q8",
        (1024, 576, 1),
        90,
        2,
        3,
        38,
        0.1,
        (
            Trial("baseline", {}),
            Trial("regional-cold", {"compile": "regional", "compile_cache": "cold"}),
            Trial("regional-warm", {"compile": "regional", "compile_cache": "warm"}),
        ),
        0,
    )
    # Warm variant with 0 pre-existing cache files must fail the applied check.
    with pytest.raises(VariantNotAppliedError, match="compile_cache=warm"):
        verify_variant_applied(
            case,
            case.trials[2],
            {},
            {"compiled_blocks": 50, "compile_cache_files_before": 0},
            {},
        )

    baseline_rec = {
        "setup_seconds": 8.0,
        "first_warmup_seconds": 14.5,
        "samples": [{"seconds": 14.16}, {"seconds": 14.16}, {"seconds": 14.16}],
    }
    cold_rec = {
        "setup_seconds": 8.5,
        "first_warmup_seconds": 20.14,
        "samples": [{"seconds": 10.14}, {"seconds": 10.14}, {"seconds": 10.14}],
        "applied": {"details": {"compile_cache_files_before": 0, "compile_cache_files_after": 42}},
    }
    be = compile_breakeven_summary(case, case.trials[1], baseline_rec, cold_rec)
    assert be is not None
    assert be["unit_name"] == "tiles"
    assert be["units_per_run"] == 6
    assert be["saved_seconds_per_unit"] == pytest.approx((14.16 - 10.14) / 6, rel=1e-4)
    assert be["first_call_overhead_seconds"] == pytest.approx(10.0, rel=1e-4)
    assert be["breakeven_units"] == 15
