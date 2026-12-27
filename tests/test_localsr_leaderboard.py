import copy
import json
import re
import socket
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from leaderboard_support import helpers as _helpers
from leaderboard_support.helpers import (
    SAMPLE,
    V31_SAMPLE,
    call,
    lb,
    make,
    recompute_v4,
    v4_part_score,
    windows_pc,
)

# The shared fixtures, registered for this module.
sample = _helpers.sample
served = _helpers.served

# ------------------------------------------------------------ schema accept/reject


def test_round_trip_of_the_apps_submission_is_accepted(sample):
    validated = lb.validate(sample)
    assert (
        validated["scores"]
        == sample["scores"]
        == {
            "overall": 1003,
            "cpu": 153,
            "gpu": 779,
            "npu": 1003,
        }
    )


def test_sample_is_consistent_with_the_clients_formulas(sample):
    for w in sample["workloads"]:
        assert w["score"] == lb.part_score(w["preset"], w["seconds_per_input_mp"])
    assert lb.overall_score(sample["workloads"]) == 1003
    assert lb.bucket_score(sample["workloads"], "cpu") == 153
    assert lb.bucket_score(sample["workloads"], "gpu") == 779
    assert lb.bucket_score(sample["workloads"], "npu") == 1003
    assert (
        lb.group_key(sample)
        == "apple m1 pro|apple m1 pro||metal|apple neural engine|16|u|macos|standard|localsr-benchmark-v4"
    )


def test_server_page_uses_the_same_fixed_reference_sentence_as_the_app():
    app = Path("desktop/src/BenchmarkPanel.svelte").read_text(encoding="utf-8")
    en = json.loads(Path("desktop/src/locales/en.json").read_text(encoding="utf-8"))
    score_help = (
        en["benchmark.scoreHelp"].replace("{{ref}}", "1,000").replace("{{double}}", "2,000")
    )
    text = "1,000 is a fixed reference score. A score of 2,000 means twice the speed on this test."
    assert "benchmark.scoreHelp" in app
    assert text in score_help
    assert text in lb.render_page([])
    assert "Apple M1 Pro" not in lb.render_page([])


def mutate(path, value):
    s = copy.deepcopy(SAMPLE)
    cur = s
    for p in path[:-1]:
        cur = cur[p]
    cur[path[-1]] = value
    return s


def npu_score_without_npu_work():
    """Consistent in every other way: the NPU workload is gone, its bucket score is kept."""
    s = copy.deepcopy(SAMPLE)
    s["workloads"] = [w for w in s["workloads"] if w["device_type"] != "coreml"]
    recompute_v4(s)
    lb.validate(s)  # valid with npu score None
    s["scores"]["npu"] = 1003
    return s


def cpu_named(name):
    """The sample with this CPU name, the hardware label kept consistent with it."""
    s = mutate(["hardware", "cpu", "name"], name)
    s["hardware_combo"] = name
    return s


BAD = {
    "bucket score without a workload in it": npu_score_without_npu_work,
    "unknown top-level field": lambda: {**SAMPLE, "user_id": "x"},
    "domain as a model id": lambda: mutate(["workloads", 0, "model_id"], "cheap-pills.example.com"),
    "address as a model id": lambda: mutate(["workloads", 0, "model_id"], "10.0.0.1:8080"),
    "unknown nested field": lambda: mutate(["hardware", "cpu", "serial"], "x"),
    "missing field": lambda: {k: v for k, v in SAMPLE.items() if k != "integrity"},
    "schema 1": lambda: mutate(["schema_version"], 1),
    "schema 2": lambda: mutate(["schema_version"], 2),
    "schema true": lambda: mutate(["schema_version"], True),
    "not an object": lambda: [SAMPLE],
    "string score": lambda: mutate(["scores", "overall"], "1003"),
    "nan score": lambda: mutate(["scores", "overall"], float("nan")),
    "inf seconds": lambda: mutate(["workloads", 0, "seconds_per_input_mp"], float("inf")),
    "negative ram": lambda: mutate(["hardware", "ram_gb"], -1),
    "huge ram": lambda: mutate(["hardware", "ram_gb"], 10**6),
    "bool as number": lambda: mutate(["hardware", "ram_gb"], True),
    "bad app version": lambda: mutate(["app_version"], "0.8"),
    "app version with text": lambda: mutate(["app_version"], "0.8.0 alice"),
    "bad benchmark version": lambda: mutate(["benchmark_version"], "localsr-benchmark-v2.1"),
    "v3.1 benchmark version": lambda: mutate(["benchmark_version"], "localsr-benchmark-v3.1"),
    "unknown os": lambda: mutate(["hardware", "os"], "Plan9"),
    "unknown tier": lambda: mutate(["suite_tier"], "cpu_only"),
    "quick tier": lambda: mutate(["suite_tier"], "quick"),
    "unstable": lambda: mutate(["integrity", "stable"], False),
    "throttled": lambda: mutate(["integrity", "thermal_state"], "serious"),
    "cv too high": lambda: mutate(["workloads", 0, "cv_percent"], 12.0),
    "psnr below gate": lambda: mutate(["workloads", 1, "psnr_db"], 20.0),
    "score vs seconds": lambda: mutate(["workloads", 0, "score"], 5000),
    "overall inflated": lambda: mutate(["scores", "overall"], 9000),
    "gpu score without gpu": lambda: mutate(["hardware", "gpu"], None),
    "npu score without npu": lambda: mutate(["hardware", "npu"], None),
    "bucket score dropped": lambda: mutate(["scores", "npu"], None),
    "empty workloads": lambda: mutate(["workloads"], []),
    "too many workloads": lambda: mutate(["workloads"], SAMPLE["workloads"] * 6),
    "unknown preset": lambda: mutate(["workloads", 0, "preset"], "magic"),
    "preset as object": lambda: mutate(["workloads", 0, "preset"], {}),
    "preset as list": lambda: mutate(["workloads", 0, "preset"], ["quick"]),
    "os as list": lambda: mutate(["hardware", "os"], ["macOS"]),
    "tier as object": lambda: mutate(["suite_tier"], {"standard": 1}),
    "device type as list": lambda: mutate(["workloads", 0, "device_type"], ["cpu"]),
    "markup in cpu name": lambda: mutate(["hardware", "cpu", "name"], "<script>alert(1)</script>"),
    "email in gpu name": lambda: mutate(["hardware", "gpu", "name"], "alice@example.com gpu"),
    "path in npu name": lambda: mutate(["hardware", "npu", "name"], "C:\\Users\\alice\\npu"),
    "bare domain in cpu name": lambda: cpu_named("www.cheap-pills.example"),
    "domain in gpu name": lambda: mutate(
        ["hardware", "gpu", "name"], "Buy at shop.example.com now"
    ),
    "short domain in npu name": lambda: mutate(["hardware", "npu", "name"], "visit evil.io"),
    "ipv4 in cpu name": lambda: cpu_named("Apple M1 Pro 192.168.1.20"),
    "ipv4 with port": lambda: mutate(["hardware", "gpu", "name"], "GPU 10.0.0.7:8080"),
    "ipv6 in gpu name": lambda: mutate(["hardware", "gpu", "name"], "GPU 2001:db8::1"),
    "ipv6 in brackets": lambda: mutate(["hardware", "npu", "name"], "NPU [fe80::1%eth0]"),
    "control chars": lambda: mutate(["hardware", "cpu", "name"], "Apple\x00M1 Pro"),
    "long name": lambda: mutate(["hardware", "cpu", "name"], "A" * 81),
    "combo without cpu": lambda: mutate(["hardware_combo"], "Some other machine"),
    "seconds too small": lambda: mutate(["workloads", 0, "seconds_per_input_mp"], 1e-5),
    "fractional cores": lambda: mutate(["hardware", "cpu", "physical_cores"], 4.5),
    "logical below physical": lambda: mutate(["hardware", "cpu", "logical_cores"], 2),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_rejects(name):
    with pytest.raises(lb.Invalid):
        lb.validate(BAD[name]())


def test_every_accelerator_row_carries_its_psnr(sample):
    # Stored for every GPU and NPU row, so the board can later apply a stricter floor as a
    # filter without changing any score. A bit-identical output is reported as 200 dB.
    sample["workloads"][1]["psnr_db"] = None
    with pytest.raises(lb.Invalid, match="psnr_db"):
        lb.validate(sample)
    sample["workloads"][1]["psnr_db"] = lb.PSNR_IDENTICAL_DB
    assert lb.validate(sample)["workloads"][1]["psnr_db"] == 200.0


# ------------------------------------------------------------ benchmark v4 contract


def _arch_row(i: int = 0, **over) -> dict:
    row = {
        "profile_id": f"profile_{i:02d}_x4",
        "device_type": "mps",
        "precision": "fp16",
        "unit": "out_mp",
        "seconds": 0.25,
        "cv_percent": 1.5,
    }
    row.update(over)
    return row


def test_v4_fixture_is_accepted_and_stored_scores_equal_fixture(served, sample):
    app, base = served
    status, body, _ = post(base, sample)
    assert status == 200
    r = json.loads(body)
    assert r["entries"][0]["scores"] == sample["scores"]
    row = app.store.db.execute(
        "SELECT overall, cpu_score, gpu_score, npu_score, payload FROM submissions"
    ).fetchone()
    assert row[:4] == (
        sample["scores"]["overall"],
        sample["scores"]["cpu"],
        sample["scores"]["gpu"],
        sample["scores"]["npu"],
    )
    stored = json.loads(row[4])
    assert stored["arch_speeds"] == sample["arch_speeds"]
    assert stored["sweep_revision"] == sample["sweep_revision"]
    # Stored with the submission, not ranked, not exposed on the board JSON or HTML page.
    board_json = call(base + "/v1/leaderboard")[1].decode()
    page_html = call(base + "/")[1].decode()
    assert "realplksr_64x28_x4" not in board_json
    assert "realplksr_64x28_x4" not in page_html


def test_v4_rejects_v31_body(served):
    _, base = served
    with pytest.raises(lb.Invalid):
        lb.validate(copy.deepcopy(V31_SAMPLE))
    assert post(base, V31_SAMPLE)[0] == 422


def test_v4_rejects_unsupported_benchmark_version_message(sample):
    lb.validate(sample)
    for bad_ver in ("localsr-benchmark-v3", "localsr-benchmark-v3.1", "localsr-benchmark-v5"):
        s = copy.deepcopy(sample)
        s["benchmark_version"] = bad_ver
        with pytest.raises(lb.Invalid, match="unsupported benchmark_version"):
            lb.validate(s)


def test_bucket_of_refuses_unknown_device_type():
    with pytest.raises(lb.Invalid):
        lb.bucket_of("vulkan")


def _v4_bad_cases():
    def base():
        s = copy.deepcopy(SAMPLE)
        lb.validate(s)
        return s

    def schema_2_with_v4():
        s = base()
        s["schema_version"] = 2
        return s

    def wrong_model_id():
        s = base()
        s["workloads"][0]["model_id"] = "bench_v4_realplksr_64x28"
        return s

    def unknown_device_type():
        s = base()
        s["workloads"][1]["device_type"] = "vulkan"
        return s

    def cleanup_on_mps():
        s = base()
        s["workloads"].append(
            {
                "preset": "cleanup",
                "model_id": "bench_v4_cleanup",
                "device_type": "mps",
                "device_slot": 0,
                "score": 1003,
                "seconds_per_input_mp": 0.0476,
                "psnr_db": 95.0,
                "cv_percent": 1.0,
            }
        )
        return s

    def best_on_coreml():
        s = base()
        s["workloads"].append(
            {
                "preset": "best",
                "model_id": "bench_v4_realplksr_64x28",
                "device_type": "coreml",
                "device_slot": 0,
                "score": 1003,
                "seconds_per_input_mp": 7.683,
                "psnr_db": 55.0,
                "cv_percent": 1.0,
            }
        )
        return s

    def duplicate_workload_key():
        s = base()
        s["workloads"].append(copy.deepcopy(s["workloads"][1]))
        return s

    def split_gpu_devices_claiming_gpu_score():
        s = base()
        s["hardware"]["gpu"] = {
            "name": "NVIDIA RTX 4090",
            "backend": "CUDA",
            "vram_gb": 24,
            "unified_memory": False,
        }
        for w in s["workloads"]:
            if w["device_type"] == "mps":
                w["device_type"] = "cuda"
                if w["preset"] == "best":
                    w["device_slot"] = 1
        recompute_v4(s)
        assert s["scores"]["gpu"] is None
        lb.validate(s)  # valid when gpu score is null
        s["scores"]["gpu"] = 779  # claimed by mixing slot 0 quick + slot 1 best
        return s

    def row_score_off_by_2():
        s = base()
        s["workloads"][0]["score"] += 2
        recompute_v4(s)
        return s

    def overall_score_off_by_2():
        s = base()
        s["scores"]["overall"] += 2
        return s

    def bucket_score_off_by_2():
        s = base()
        s["scores"]["gpu"] -= 2
        return s

    def bucket_score_claimed_null():
        s = base()
        s["scores"]["gpu"] = None
        return s

    def psnr_46_on_gpu():
        s = base()
        s["workloads"][1]["psnr_db"] = 46.0
        s["integrity"]["min_psnr_db"] = 46.0
        return s

    def psnr_on_cpu():
        s = base()
        s["workloads"][0]["psnr_db"] = 80.0
        return s

    def thermal_mixed():
        s = base()
        s["integrity"]["thermal_state"] = "mixed"
        return s

    def thermal_wait():
        s = base()
        s["integrity"]["thermal_state"] = "wait"
        return s

    def thermal_sleep():
        s = base()
        s["integrity"]["thermal_state"] = "sleep"
        return s

    def workload_check_failed():
        s = base()
        s["integrity"]["workload_check"] = "failed"
        return s

    def elapsed_zero():
        s = base()
        s["integrity"]["elapsed_seconds"] = 0
        return s

    def elapsed_below_floor():
        s = base()
        s["integrity"]["elapsed_seconds"] = 9.9
        return s

    def arch_profile_domain():
        s = base()
        s["arch_speeds"] = [_arch_row(profile_id="evil.com")]
        return s

    def arch_profile_url():
        s = base()
        s["arch_speeds"] = [_arch_row(profile_id="https://x")]
        return s

    def arch_profile_49_chars():
        s = base()
        s["arch_speeds"] = [_arch_row(profile_id="a" * 49)]
        return s

    def duplicate_arch_row():
        s = base()
        s["arch_speeds"] = [_arch_row(0), _arch_row(0)]
        return s

    def arch_65_rows():
        s = base()
        s["arch_speeds"] = [_arch_row(i) for i in range(65)]
        return s

    def non_empty_arch_with_sweep_rev_0():
        s = base()
        s["sweep_revision"] = 0
        return s

    def extra_top_level_field():
        s = base()
        s["extra_field"] = 1
        return s

    def gpu_workload_without_hardware_gpu():
        s = base()
        s["workloads"] = [
            w for w in s["workloads"] if not (w["device_type"] == "mps" and w["preset"] == "best")
        ]
        recompute_v4(s)
        assert s["scores"]["gpu"] is None
        lb.validate(s)  # valid while hardware.gpu is present
        s["hardware"]["gpu"] = None
        return s

    def npu_workload_without_hardware_npu():
        s = base()
        s["hardware"]["npu"] = None
        return s

    def missing_cleanup_part():
        s = base()
        s["workloads"] = [w for w in s["workloads"] if w["preset"] != "cleanup"]
        s["scores"]["cpu"] = None
        return s

    def max_cv_mismatch():
        s = base()
        s["integrity"]["max_cv_percent"] = 2.08
        return s

    def min_psnr_mismatch():
        s = base()
        s["integrity"]["min_psnr_db"] = 52.45
        return s

    def arch_unknown_device():
        s = base()
        s["arch_speeds"] = [_arch_row(device_type="vulkan")]
        return s

    def arch_unknown_unit():
        s = base()
        s["arch_speeds"] = [_arch_row(unit="megapixel")]
        return s

    return {
        "schema 2 with v4": schema_2_with_v4,
        "wrong model_id": wrong_model_id,
        "unknown device_type": unknown_device_type,
        "cleanup on mps": cleanup_on_mps,
        "best on coreml": best_on_coreml,
        "duplicate workload key": duplicate_workload_key,
        "split gpu claiming gpu score": split_gpu_devices_claiming_gpu_score,
        "row score off by 2": row_score_off_by_2,
        "overall score off by 2": overall_score_off_by_2,
        "bucket score off by 2": bucket_score_off_by_2,
        "bucket score claimed null": bucket_score_claimed_null,
        "psnr 46 on gpu": psnr_46_on_gpu,
        "psnr on cpu": psnr_on_cpu,
        "thermal mixed": thermal_mixed,
        "thermal wait": thermal_wait,
        "thermal sleep": thermal_sleep,
        "workload_check failed": workload_check_failed,
        "elapsed 0": elapsed_zero,
        "elapsed 9.9": elapsed_below_floor,
        "arch profile evil.com": arch_profile_domain,
        "arch profile https://x": arch_profile_url,
        "arch profile 49 chars": arch_profile_49_chars,
        "duplicate arch row": duplicate_arch_row,
        "65 arch rows": arch_65_rows,
        "non-empty arch with sweep_revision 0": non_empty_arch_with_sweep_rev_0,
        "extra top-level field": extra_top_level_field,
        "gpu workload without hardware.gpu": gpu_workload_without_hardware_gpu,
        "npu workload without hardware.npu": npu_workload_without_hardware_npu,
        "missing cleanup part": missing_cleanup_part,
        "max_cv_percent mismatch": max_cv_mismatch,
        "min_psnr_db mismatch": min_psnr_mismatch,
        "arch unknown device_type": arch_unknown_device,
        "arch unknown unit": arch_unknown_unit,
    }


V4_BAD = _v4_bad_cases()


@pytest.mark.parametrize("name", sorted(V4_BAD))
def test_v4_rejects_contract_violations(served, name):
    app, base = served
    app.limits.per_client = 100
    payload = V4_BAD[name]()
    with pytest.raises(lb.Invalid):
        lb.validate(payload)
    assert post(base, payload)[0] == 422


def test_v4_bucket_score_never_mixes_two_complete_gpu_devices(sample):
    sample["hardware"]["gpu"] = {
        "name": "Dual RTX",
        "backend": "CUDA",
        "vram_gb": 24,
        "unified_memory": False,
    }
    sample["workloads"] = [w for w in sample["workloads"] if w["device_type"] != "mps"]
    sample["workloads"].extend(
        [
            {
                "preset": "quick",
                "model_id": "bench_v4_pulse_64x8",
                "device_type": "cuda",
                "device_slot": 0,
                "score": v4_part_score("quick", 0.7182),
                "seconds_per_input_mp": 0.7182,
                "psnr_db": 95.0,
                "cv_percent": 0.5,
            },
            {
                "preset": "best",
                "model_id": "bench_v4_realplksr_64x28",
                "device_type": "cuda",
                "device_slot": 0,
                "score": v4_part_score("best", 7.706),
                "seconds_per_input_mp": 7.706,
                "psnr_db": 95.0,
                "cv_percent": 0.5,
            },
            {
                "preset": "quick",
                "model_id": "bench_v4_pulse_64x8",
                "device_type": "cuda",
                "device_slot": 1,
                "score": v4_part_score("quick", 0.3591),
                "seconds_per_input_mp": 0.3591,
                "psnr_db": 95.0,
                "cv_percent": 0.5,
            },
            {
                "preset": "best",
                "model_id": "bench_v4_realplksr_64x28",
                "device_type": "cuda",
                "device_slot": 1,
                "score": v4_part_score("best", 15.412),
                "seconds_per_input_mp": 15.412,
                "psnr_db": 95.0,
                "cv_percent": 0.5,
            },
        ]
    )
    recompute_v4(sample)
    # Slot 0: quick=500, best=1000 -> 710. Slot 1: quick=1000, best=500 -> 704. Mixed would be 1000.
    assert sample["scores"]["gpu"] == 710
    lb.validate(sample)
    mixed = copy.deepcopy(sample)
    mixed["scores"]["gpu"] = 1000
    with pytest.raises(lb.Invalid):
        lb.validate(mixed)


def test_v4_accepts_vram_gb_1024_and_4096_and_rejects_4097(sample):
    sample["hardware"]["gpu"]["unified_memory"] = False
    sample["hardware"]["unified_memory"] = False
    sample["hardware"]["gpu"]["vram_gb"] = 1024
    assert lb.validate(sample)["hardware"]["gpu"]["vram_gb"] == 1024
    sample["hardware"]["gpu"]["vram_gb"] = 4096
    assert lb.validate(sample)["hardware"]["gpu"]["vram_gb"] == 4096
    sample["hardware"]["gpu"]["vram_gb"] = 4097
    with pytest.raises(lb.Invalid):
        lb.validate(sample)


def test_v4_accepts_seconds_0_0002_and_floor_1e_4(sample):
    # Cleanup at 0.0002s (fast CPU) and quick at 0.0002s (score > 999,999).
    for idx, seconds in ((5, 0.0002), (1, 0.0002), (5, 0.0001)):
        s = copy.deepcopy(sample)
        s["workloads"][idx]["seconds_per_input_mp"] = seconds
        recompute_v4(s, recompute_rows=True)
        validated = lb.validate(s)
        assert validated["workloads"][idx]["seconds_per_input_mp"] == seconds


def test_v4_js_half_up_rounding_at_exact_half(sample):
    # 1000 * 7.706 / 4.0 == 1926.5 exactly in binary float:
    # Python round() -> 1926 (ties to even), JS Math.round / floor(x + 0.5) -> 1927.
    assert 1000 * 7.706 / 4.0 == 1926.5
    assert lb.part_score("best", 4.0) == 1927

    sample["workloads"][4]["seconds_per_input_mp"] = 4.0
    sample["workloads"][4]["score"] = 1927
    recompute_v4(sample)
    lb.validate(sample)

    # +1 from JS-rounded 1927 (1928) is accepted; -2 from 1927 (1925, within +-1 of 1926) is refused.
    plus_one = copy.deepcopy(sample)
    plus_one["workloads"][4]["score"] = 1928
    recompute_v4(plus_one)
    lb.validate(plus_one)

    minus_two = copy.deepcopy(sample)
    minus_two["workloads"][4]["score"] = 1925
    recompute_v4(minus_two)
    with pytest.raises(lb.Invalid):
        lb.validate(minus_two)


def test_v4_psnr_floors_and_null_min_psnr(sample):
    # NPU accepts 45.0 and 46.0, rejects 44.9; GPU accepts 50.0, rejects 49.9.
    sample["workloads"][2]["psnr_db"] = 46.0
    sample["integrity"]["min_psnr_db"] = 46.0
    lb.validate(sample)

    sample["workloads"][2]["psnr_db"] = 45.0
    sample["integrity"]["min_psnr_db"] = 45.0
    lb.validate(sample)

    low_npu = copy.deepcopy(sample)
    low_npu["workloads"][2]["psnr_db"] = 44.9
    low_npu["integrity"]["min_psnr_db"] = 44.9
    with pytest.raises(lb.Invalid):
        lb.validate(low_npu)

    gpu_edge = copy.deepcopy(sample)
    gpu_edge["workloads"][1]["psnr_db"] = 50.0
    lb.validate(gpu_edge)
    gpu_edge["workloads"][1]["psnr_db"] = 49.9
    with pytest.raises(lb.Invalid):
        lb.validate(gpu_edge)

    # Accelerator rows without a psnr are refused, so min_psnr_db is null only without them.
    all_null = copy.deepcopy(sample)
    for w in all_null["workloads"]:
        w["psnr_db"] = None
    all_null["integrity"]["min_psnr_db"] = None
    with pytest.raises(lb.Invalid):
        lb.validate(all_null)


@pytest.mark.parametrize("state", ["nominal", "fair", "unknown", "not exposed by this backend"])
def test_v4_accepts_allowlisted_thermal_states(sample, state):
    sample["integrity"]["thermal_state"] = state
    assert lb.validate(sample)["integrity"]["thermal_state"] == state


def test_v4_arch_speeds_units_cap_and_empty_at_rev_zero(sample):
    rows = [_arch_row(i, unit=u) for i, u in enumerate(("out_mp", "run", "tile1024", "frame"))]
    sample["arch_speeds"] = rows
    assert lb.validate(sample)["arch_speeds"] == rows

    sample["arch_speeds"] = [_arch_row(i) for i in range(64)]
    assert len(lb.validate(sample)["arch_speeds"]) == 64
    assert len(json.dumps(sample).encode("utf-8")) < lb.MAX_BODY

    sample["sweep_revision"] = 0
    sample["arch_speeds"] = []
    assert lb.validate(sample)["sweep_revision"] == 0


def test_v4_group_key_separates_gpu_backends(tmp_path):
    cuda = make("Ryzen 9 7950X")
    cuda["hardware"]["gpu"] = {
        "name": "NVIDIA GeForce RTX 4090",
        "backend": "CUDA",
        "vram_gb": 24,
        "unified_memory": False,
    }
    dml = copy.deepcopy(cuda)
    dml["hardware"]["gpu"]["backend"] = "DirectML"
    assert lb.group_key(cuda) != lb.group_key(dml)
    store = lb.Store(tmp_path / "backends.sqlite3")
    store.add(lb.validate(cuda), 1_790_000_000)
    store.add(lb.validate(dml), 1_790_000_001)
    assert len(store.groups()) == 2


def _without_cpu(part):
    s = copy.deepcopy(SAMPLE)
    s["workloads"] = [
        w for w in s["workloads"] if not (w["device_type"] == "cpu" and w["preset"] == part)
    ]
    return recompute_v4(s)


def _cpu_slot_one():
    s = copy.deepcopy(SAMPLE)
    for w in s["workloads"]:
        if w["device_type"] == "cpu" and w["preset"] == "cleanup":
            w["device_slot"] = 1
    return recompute_v4(s)


def _intel_npu_with_core_ml_rows():
    s = copy.deepcopy(SAMPLE)
    s["hardware"]["npu"] = {"name": "Intel AI Boost", "backend": "NPU"}
    return s


def _on(os_name):
    s = copy.deepcopy(SAMPLE)
    s["hardware"]["os"] = os_name
    return s


@pytest.mark.parametrize(
    ("make_body", "reason"),
    [
        # A real client always runs the CPU first: it is every accelerator row's reference.
        (lambda: _without_cpu("quick"), "CPU"),
        (lambda: _without_cpu("best"), "CPU"),
        (_cpu_slot_one, "device_slot"),
        (_intel_npu_with_core_ml_rows, "Neural Engine"),
        (lambda: _on("Windows"), "macOS"),
        (lambda: _on("Linux"), "macOS"),
    ],
    ids=["no cpu quick", "no cpu best", "cpu slot 1", "core ml on intel npu", "windows", "linux"],
)
def test_v4_refuses_rows_no_real_client_sends(make_body, reason):
    body = make_body()
    # Each body is otherwise consistent: its scores were recomputed from its rows.
    with pytest.raises(lb.Invalid, match=reason):
        lb.validate(body)


def test_v4_elapsed_cap_holds_the_slowest_rows_it_accepts(sample):
    # seconds_per_input_mp may be up to 10000; a CPU that slow on Quick and Best needs at least
    # this long under the frozen rules (accuracy pass, two warm-up passes, then per scene one
    # untimed pass and two timed ones), which elapsed_seconds must then allow.
    from localsr.core import benchmark_v4_spec as spec

    def megapixels(scene):
        return scene.width * scene.height / 1e6

    per_second = (
        sum(megapixels(scene) for scene in spec.SCENES)
        + spec.WARMUP_MIN_PASSES * megapixels(spec.CHECK_SCENE)
        + sum((1 + spec.MEASURE_SLOW_MIN_PASSES) * megapixels(scene) for scene in spec.SCENES)
    )
    slowest = 10_000
    for w in sample["workloads"]:
        if w["device_type"] == "cpu" and w["preset"] in ("quick", "best"):
            w["seconds_per_input_mp"] = slowest
    recompute_v4(sample, recompute_rows=True)
    sample["integrity"]["elapsed_seconds"] = round(2 * slowest * per_second + 60, 1)
    assert lb.validate(sample)["integrity"]["elapsed_seconds"] > 7200


def test_v4_stores_the_scores_it_recomputes(sample):
    # The one-point slack is for rounding between the app and the server, not a free point:
    # what is stored and ranked is the server's own score from the reported seconds.
    honest = lb.validate(copy.deepcopy(sample))
    inflated = copy.deepcopy(sample)
    for w in inflated["workloads"]:
        w["score"] += 1
    recompute_v4(inflated)
    stored = lb.validate(inflated)
    assert stored["scores"] == honest["scores"]
    assert [w["score"] for w in stored["workloads"]] == [w["score"] for w in honest["workloads"]]


def test_v4_part_scores_use_one_expression_everywhere():
    # The app (benchmarkScore.ts scoreForTask) reads the same table.
    from localsr.core import benchmark_v4_spec as spec

    path = Path(__file__).resolve().parents[1] / "desktop/src/lib/v4-part-scores.fixture.json"
    for part, seconds, score in json.loads(path.read_text("utf-8"))["cases"]:
        assert spec.part_score(part, seconds) == score
        assert lb.part_score(part, seconds) == score


def test_v4_stability_matches_engine_and_desktop(sample):
    from localsr.core import benchmark_v4
    from localsr.core import benchmark_v4_spec as spec

    path = Path(__file__).resolve().parents[1] / "desktop/src/lib/v4-stability.fixture.json"
    for case in json.loads(path.read_text("utf-8"))["cases"]:
        scene = benchmark_v4._scene_record(spec.SCENES[0], 4, case["seconds"], None)
        assert scene["cv_percent"] == case["cv_percent"]
        assert (scene["_cv"] <= spec.TARGET_CV) is case["stable"]
        sub = copy.deepcopy(sample)
        sub["workloads"][0]["cv_percent"] = case["cv_percent"]
        sub["integrity"]["max_cv_percent"] = max(w["cv_percent"] for w in sub["workloads"])
        sub["integrity"]["stable"] = case["stable"]
        if case["upload_eligible"]:
            stored = lb.validate(sub)
            assert stored["integrity"]["stable"] is case["stable"]
        else:
            with pytest.raises(lb.Invalid, match="cv_percent"):
                lb.validate(sub)
        if not case["stable"] and case["upload_eligible"]:
            forged = copy.deepcopy(sub)
            forged["integrity"]["stable"] = True
            with pytest.raises(lb.Invalid, match="integrity.stable"):
                lb.validate(forged)


def test_v4_pins_the_spec_digest(served, sample):
    # A build that changed a frozen constant or workload but kept the version string must not
    # mix into the board: the upload carries the spec's digest and the server pins it.
    from localsr.core import benchmark_v4_spec as spec

    assert lb.SPEC_DIGEST == spec.spec_digest() == sample["spec_digest"]
    assert lb.validate(copy.deepcopy(sample))["spec_digest"] == lb.SPEC_DIGEST
    missing = copy.deepcopy(sample)
    del missing["spec_digest"]
    with pytest.raises(lb.Invalid, match="spec_digest"):
        lb.validate(missing)
    _, base = served
    changed = copy.deepcopy(sample)
    changed["spec_digest"] = "0" * 64
    status, body, _ = post(base, changed)
    assert status == 422
    assert "spec_digest" in json.loads(body)["message"]


def test_v4_groups_cpus_by_their_brand(tmp_path):
    # Windows and Linux CPUs used to be named "CPU"; machines with different processors but
    # the same GPU, memory and core count then fell into one group.
    intel = windows_pc("Intel Core i7-8700K")
    amd = windows_pc("AMD Ryzen 7 2700")
    assert lb.group_key(lb.validate(intel)) != lb.group_key(lb.validate(amd))
    again = copy.deepcopy(intel)
    assert lb.group_key(lb.validate(again)) == lb.group_key(lb.validate(intel))
    store = lb.Store(tmp_path / "brands.sqlite3")
    store.add(lb.validate(intel), 1_790_000_000)
    store.add(lb.validate(amd), 1_790_000_001)
    assert len(store.groups()) == 2


def test_v4_groups_a_raw_brand_string_with_its_clean_name(tmp_path):
    # The app sends the cleaned brand; another spelling of the same processor (registry
    # string, trademark marks, clock) joins that group instead of starting its own.
    def key(cpu):
        return lb.group_key(lb.validate(windows_pc(cpu)))

    assert key("Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz") == key("Intel Core i7-8700K")
    assert key("Intel Core i7-8700") != key("Intel Core i7-8700K")


def test_v4_page_label_four_sig_figs_and_no_model_speeds_sentence(tmp_path, sample):
    empty = lb.render_page([], now=1_790_000_000)
    assert "Benchmark v4" in empty
    assert "Model speeds include" not in empty
    store = lb.Store(tmp_path / "v4page.sqlite3")
    store.add(lb.validate(sample), 1_790_000_000)
    page = lb.render_page(store.groups(), now=1_790_000_100)
    assert "Benchmark v4" in page
    assert "0.3582" in page
    assert "7.683" in page
    assert "Model speeds include" not in page


# ------------------------------------------------------------------ HTTP: submit


def post(base, body=None, **kw):
    return call(base + "/v1/submissions", body, **kw)


def test_post_answers_with_the_fields_the_host_reads(served, sample):
    _, base = served
    status, body, _ = post(base, sample)
    assert status == 200
    r = json.loads(body)
    assert r["rank"] == 1 and r["total_entries"] == 1 and r["percentile"] is None
    assert r["leaderboard_url"].startswith("https://")
    assert isinstance(r["entries"], list) and len(r["entries"]) == 1
    assert isinstance(r["message"], str)


def test_post_to_the_get_url_works_because_the_app_uses_one_url_for_both(served, sample):
    _, base = served
    assert call(base + "/v1/leaderboard", sample)[0] == 200


def test_non_json_oversize_and_wrong_path(served, sample):
    _, base = served
    assert post(base, raw=b"x", headers={"Content-Type": "text/plain"})[0] == 415
    assert post(base, raw=b"{not json")[0] == 422
    assert post(base, raw=b"x" * (lb.MAX_BODY + 1))[0] == 413
    assert call(base + "/v1/other", sample)[0] == 404
    assert call(base + "/v1/submissions", method="PUT", raw=b"{}")[0] == 405


def test_invalid_submission_is_422_and_not_stored(served, sample):
    app, base = served
    sample["scores"]["overall"] = 9999
    assert post(base, sample)[0] == 422
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


def test_rate_limit_per_client_is_in_memory_and_keyed_on_forwarded_address(served):
    app, base = served
    codes = [
        post(base, make(f"CPU {i}", 1 + i / 10), headers={"X-Forwarded-For": "203.0.113.5"})[0]
        for i in range(5)
    ]
    assert codes == [200, 200, 200, 429, 429]
    # another client is unaffected
    assert post(base, make("CPU other"), headers={"X-Forwarded-For": "198.51.100.9"})[0] == 200


def test_global_hourly_cap(served):
    app, base = served
    app.global_cap = 2
    app.limits.per_client = 100
    codes = [
        post(base, make(f"CPU {i}", 1 + i / 10), headers={"X-Forwarded-For": f"10.0.0.{i}"})[0]
        for i in range(4)
    ]
    assert codes == [200, 200, 429, 429]
    app.clock_state["t"] += 3700  # next clock hour
    assert post(base, make("CPU next", 2.0))[0] == 200


def test_duplicate_is_suppressed_inside_the_window(served, sample):
    app, base = served
    first = json.loads(post(base, sample, headers={"X-Forwarded-For": "1.1.1.1"})[1])
    assert first["message"].startswith("Thanks")
    r = json.loads(post(base, sample, headers={"X-Forwarded-For": "2.2.2.2"})[1])
    # The same answer for a new and a repeated run: nobody can test whether a result is stored.
    assert r == first and r["total_entries"] == 1
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 1
    app.clock_state["t"] += 8 * 86400  # window over
    post(base, sample, headers={"X-Forwarded-For": "3.3.3.3"})
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 2


def test_read_only_file_and_env_refuse_submissions_but_still_serve(
    served, sample, monkeypatch, tmp_path
):
    app, base = served
    (tmp_path / "READONLY").write_text("")
    assert post(base, sample)[0] == 503
    assert call(base + "/v1/leaderboard")[0] == 200
    (tmp_path / "READONLY").unlink()
    assert post(base, sample)[0] == 200
    monkeypatch.setenv("LOCALSR_LB_READONLY", "1")
    assert post(base, make("Other CPU"), headers={"X-Forwarded-For": "4.4.4.4"})[0] == 503


# ------------------------------------------------------------------ HTTP: read


def test_empty_board_json_and_html(served):
    _, base = served
    s, body, h = call(base + "/v1/leaderboard")
    j = json.loads(body)
    assert s == 200 and j["entries"] == [] and j["total_entries"] == 0 and j["total_runs"] == 0
    assert j["leaderboard_url"].startswith("https://") and "No results yet" in j["message"]
    s, page, _ = call(base + "/")
    assert s == 200 and b"No results yet. Run the benchmark in LocalSR and share yours." in page
    assert b"<table" not in page


def test_nothing_is_seeded(tmp_path):
    store = lb.Store(tmp_path / "x.sqlite3")
    assert store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0
    assert store.groups() == []


def test_get_is_cache_friendly_and_etag_revalidates(served, sample):
    _, base = served
    post(base, sample)
    s, _, h = call(base + "/v1/leaderboard")
    assert "max-age" in h["Cache-Control"] and h["ETag"]
    s2, _, _ = call(base + "/v1/leaderboard", headers={"If-None-Match": h["ETag"]})
    assert s2 == 304


def test_payload_fields_the_app_parses(served, sample):
    _, base = served
    post(base, sample)
    e = json.loads(call(base + "/v1/leaderboard")[1])["entries"][0]
    assert (
        e["hardware"]["cpu"]["name"] == "Apple M1 Pro"
        and e["hardware"]["gpu"]["backend"] == "Metal"
    )
    assert e["scores"] == {"overall": 1003, "cpu": 153, "gpu": 779, "npu": 1003}
    assert e["benchmark_version"] == "localsr-benchmark-v4"
    assert e["id"].startswith("comm-") and len(e["id"]) <= 64
    assert e["hardware"]["os"] == "macOS" and e["suite_tier"] == "standard" and e["runs"] == 1
    # nothing identifying beyond the submission
    assert set(e) == {
        "id",
        "hardware_combo",
        "benchmark_version",
        "suite_tier",
        "hardware",
        "scores",
        "runs",
        "min_overall",
        "max_overall",
        "app_version",
    }


def test_same_hardware_merges_with_median_and_spread(served):
    _, base = served
    for i, f in enumerate((0.9, 1.0, 1.1)):
        post(base, make(overall_factor=f), headers={"X-Forwarded-For": f"9.9.9.{i}"})
    e = json.loads(call(base + "/v1/leaderboard")[1])["entries"]
    assert len(e) == 1 and e[0]["runs"] == 3
    assert e[0]["min_overall"] < e[0]["scores"]["overall"] < e[0]["max_overall"]


def test_hide_and_delete_remove_entries(served, sample):
    app, base = served
    post(base, sample)
    app.cache = None
    assert app.store.set_hidden([1], 1) == 1
    assert json.loads(call(base + "/v1/leaderboard")[1])["entries"] == []
    app.store.set_hidden([1], 0)
    assert app.store.delete([1]) == 1
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


# --------------------------------------------------------------- HTML rendering


def fill(store, rows):
    for sub, t in rows:
        store.add(sub, t)


def test_page_order_units_filters_ties_and_paging(tmp_path):
    store = lb.Store(tmp_path / "p.sqlite3")
    rows = [(make(f"CPU {i:02d}", 0.5 + i / 20), 1_790_000_000 + i) for i in range(30)]
    win = windows_pc("Win Box", 3.0)
    lb.validate(win)
    fill(store, rows + [(win, 1_790_000_100)])
    groups = store.groups()
    page = lb.render_page(groups, "all", top=25, now=1_790_000_200)
    # best result first: the Windows box is the fastest machine
    overall = page.split("<h2>Overall</h2>")[1].split("<h2>GPU</h2>")[0]
    assert overall.index("Win Box") < overall.index("CPU 29") < overall.index("CPU 28")
    assert "Top 25 of 31 shown." in overall and "CPU 04" not in overall
    assert "higher is better" in page and "lower is better" in page and "s/MP" in page
    assert "0.3582" in page  # seconds per MP of the Quick workload (CPU 10 at factor 1.0)
    assert "0.8.0" in page  # the LocalSR version is shown
    # the OS filter limits every table
    win_only = lb.render_page(groups, "Windows", now=1_790_000_200)
    assert "Win Box" in win_only and "CPU 29" not in win_only
    assert "No results in this category yet." in win_only  # the Windows box has no NPU
    mac_only = lb.render_page(groups, "macOS", now=1_790_000_200)
    assert "Win Box" not in mac_only


def test_ties_share_a_rank_and_sort_by_label(tmp_path):
    store = lb.Store(tmp_path / "t.sqlite3")
    store.add(make("Zeta CPU"), 1_790_000_000)
    store.add(make("Alpha CPU"), 1_790_000_001)
    store.add(make("Mid CPU", 2.0), 1_790_000_002)
    ranked = lb.rank_groups(store.groups(), "overall")
    assert [g["sub"]["hardware"]["cpu"]["name"] for g in ranked] == [
        "Mid CPU",
        "Alpha CPU",
        "Zeta CPU",
    ]
    assert [g["rank"] for g in ranked] == [1, 2, 2]


def _parse(page):
    from html.parser import HTMLParser

    tags, attrs = set(), []

    class P(HTMLParser):
        def handle_starttag(self, tag, a):
            tags.add(tag)
            attrs.extend(k for k, _ in a)

    P().feed(page)
    return tags, attrs


HOSTILE = "<img src=x onerror=alert(1)>\"'&</td><script>alert(2)</script>"


def test_hostile_hardware_text_is_escaped_in_page_and_never_markup(tmp_path):
    store = lb.Store(tmp_path / "h.sqlite3")
    sub = make("Safe CPU")
    # Bypass validation on purpose: the page must be safe even for data validation let through.
    sub["hardware"]["cpu"]["name"] = HOSTILE
    sub["hardware"]["gpu"]["name"] = HOSTILE
    sub["app_version"] = HOSTILE
    sub["workloads"][0]["model_id"] = HOSTILE
    store.add(sub, 1_790_000_000)
    page = lb.render_page(store.groups(), "all", now=1_790_000_100)
    tags, attrs = _parse(page)
    assert "script" not in tags and "img" not in tags
    assert not [a for a in attrs if a.startswith("on")]
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_validation_rejects_the_hostile_name_before_it_is_stored(served, sample):
    app, base = served
    sample["hardware"]["cpu"]["name"] = HOSTILE
    sample["hardware_combo"] = HOSTILE
    assert post(base, sample)[0] == 422


def test_html_escaping_of_allowed_special_characters(served, sample):
    _, base = served
    sample["hardware"]["cpu"]["name"] = "Intel(R) Core(TM) i7 @ 3.6GHz & 'friends'"
    sample["hardware_combo"] = sample["hardware"]["cpu"]["name"]
    assert post(base, sample)[0] == 200
    page = call(base + "/")[1].decode()
    assert "&amp; &#x27;friends&#x27;" in page and "& 'friends'" not in page


def test_long_names_are_cut_cleanly(tmp_path):
    store = lb.Store(tmp_path / "l.sqlite3")
    sub = make("X" * 80)
    sub["hardware"]["gpu"]["name"] = "Y" * 80
    store.add(sub, 1_790_000_000)
    page = lb.render_page(store.groups(), now=1_790_000_100)
    assert "…" in page and "Y" * 80 not in page


def test_page_has_no_scripts_no_external_resources_and_dark_mode(tmp_path):
    store = lb.Store(tmp_path / "s.sqlite3")
    store.add(make(), 1_790_000_000)
    page = lb.render_page(store.groups(), now=1_790_000_100)
    assert "<script" not in page and "http://" not in page and "https://" not in page
    assert "prefers-color-scheme:dark" in page and "color-scheme:light dark" in page


def test_unknown_os_query_falls_back(served):
    _, base = served
    assert call(base + "/?os=%3Cscript%3E")[0] == 200


# ------------------------------------------------------------------- privacy


def test_no_ip_or_client_address_reaches_the_database_or_responses(served, sample):
    app, base = served
    post(base, sample, headers={"X-Forwarded-For": "203.0.113.77"})
    dump = "\n".join(app.store.db.iterdump())
    assert "203.0.113.77" not in dump and "127.0.0.1" not in dump
    cols = [r[1] for r in app.store.db.execute("PRAGMA table_info(submissions)")]
    assert not {"ip", "client", "ua", "user_agent", "host"} & set(cols)
    status, body, headers = call(base + "/v1/leaderboard")
    assert "set-cookie" not in {k.lower() for k in headers} and b"203.0.113.77" not in body


def test_stored_timestamp_is_rounded_to_the_hour(served, sample):
    app, base = served
    post(base, sample)
    hour = app.store.db.execute("SELECT created_hour FROM submissions").fetchone()[0]
    assert hour % 3600 == 0


def test_request_log_is_silent(served, sample, capsys):
    _, base = served
    post(base, sample, headers={"X-Forwarded-For": "203.0.113.78"})
    call(base + "/")
    out = capsys.readouterr()
    assert "203.0.113.78" not in out.err + out.out and "127.0.0.1" not in out.err + out.out


# ----------------------------------------------------------------- owner CLI


def test_cli_list_hide_unhide_delete(tmp_path, capsys):
    db = str(tmp_path / "c.sqlite3")
    store = lb.Store(db)
    store.add(make("Findable CPU"), 1_790_000_000)
    assert lb.main(["list", "--db", db, "Findable"]) == 0
    assert "Findable CPU" in capsys.readouterr().out
    assert lb.main(["hide", "--db", db, "1"]) == 0 and store.groups() == []
    assert lb.main(["unhide", "--db", db, "1"]) == 0 and len(store.groups()) == 1
    assert lb.main(["delete", "--db", db, "1"]) == 0 and store.groups() == []
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


# ------------------------------------------------------------- deployment files

HOSTING = Path(__file__).resolve().parents[1] / "packaging" / "hosting"
LB_DIR = HOSTING / "leaderboard"


def _cli_serve_args(monkeypatch, *extra):
    seen = []
    monkeypatch.setattr(lb, "serve", seen.append)
    lb.main(["serve", "--db", "x.sqlite3", *extra])
    return seen[0]


def test_port_is_its_own_and_the_same_in_unit_proxy_cli_and_readme(monkeypatch):
    unit = (LB_DIR / "localsr-leaderboard.service").read_text()
    port = re.search(r"--port (\d+)", unit).group(1)
    assert str(_cli_serve_args(monkeypatch).port) == port
    proxy = "".join(p.read_text() for p in sorted(LB_DIR.glob("Caddyfile*")))
    assert f"127.0.0.1:{port}" in proxy
    assert f"127.0.0.1:{port}" in (LB_DIR / "README.md").read_text()
    # No other hosted service may use it (8792 is the stats dashboard).
    others = [
        p
        for p in HOSTING.rglob("*")
        if p.is_file() and LB_DIR not in p.parents and "__pycache__" not in p.parts
    ]
    clashes = [p.name for p in others if re.search(rf"\b{port}\b", p.read_text(errors="ignore"))]
    assert clashes == []


def test_proxy_config_is_a_site_block_for_the_shared_caddy():
    files = sorted(LB_DIR.glob("Caddyfile*"))
    assert [p.name for p in files] == ["Caddyfile.leaderboard.snippet"]
    code = "\n".join(line.split("#", 1)[0] for line in files[0].read_text().splitlines())
    # No global options: they would change the whole shared Caddy (admin API, logs, client IPs).
    assert not re.match(r"\s*\{", code)
    for word in ("admin", "auto_https", "servers", "client_ip_headers", "{client_ip}"):
        assert word not in code
    # The visitor's address from the connection, never a forwarded header the visitor sent.
    assert "header_up X-Forwarded-For {remote_host}" in code
    # Slow uploads are read by Caddy, not by one of the service's few threads.
    assert re.search(r"request_buffers\s+16KiB", code) and re.search(r"max_size\s+16KiB", code)
    assert not re.search(r"^\s*log\b", code, re.M)  # no access log for this host


# ------------------------------------------------------------- slow clients


def _port(base):
    return int(base.rsplit(":", 1)[1])


def _raw(port, data, timeout=5.0):
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    s.sendall(data)
    out = b""
    try:
        while chunk := s.recv(65536):
            out += chunk
    except (TimeoutError, ConnectionResetError):
        pass
    s.close()
    return out


def test_handlers_are_bounded_and_extra_connections_get_a_quick_503(tmp_path):
    app = lb.App(lb.Store(tmp_path / "b.sqlite3"))
    srv = lb.Server(("127.0.0.1", 0), lb.make_handler(app), max_handlers=2)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        idle = [socket.create_connection(("127.0.0.1", port)) for _ in range(2)]
        for s in idle:
            s.sendall(b"GET /healthz HTTP/1.1\r\n")  # never finishes its headers
        time.sleep(0.3)
        t0 = time.monotonic()
        busy = _raw(port, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        assert busy.startswith(b"HTTP/1.0 503") and time.monotonic() - t0 < 2
        assert b"no-store" in busy
        for s in idle:
            s.close()
        time.sleep(0.3)
        assert _raw(port, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n").startswith(b"HTTP/1.0 200")
    finally:
        srv.shutdown()
        srv.server_close()


def test_overflow_delivers_the_full_503_with_unread_request_bytes(tmp_path, monkeypatch):
    app = lb.App(lb.Store(tmp_path / "b.sqlite3"))
    with lb.Server(("127.0.0.1", 0), lb.make_handler(app), max_handlers=1) as srv, srv.slots:
        unread_at_close = []
        close_request = srv.close_request

        def observe_close(request):
            # Some TCP stacks deliver the full reply even when close discards unread bytes.
            try:
                request.settimeout(2)
                unread_at_close.append(request.recv(1, socket.MSG_PEEK))
            finally:
                close_request(request)

        monkeypatch.setattr(srv, "close_request", observe_close)
        with socket.create_connection(srv.server_address, timeout=2) as client:
            request, address = srv.get_request()
            with request:
                client.sendall(
                    b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Length: 8192\r\n\r\n"
                    + b"x" * 8192
                )
                client.shutdown(socket.SHUT_WR)
                # Queue bytes before dispatch without consuming them or racing the accept loop.
                request.settimeout(2)
                assert request.recv(1, socket.MSG_PEEK) == b"P"
                srv.process_request(request, address)
                with client.makefile("rb") as response:
                    assert response.read() == lb.BUSY_RESPONSE
                assert unread_at_close == [b""]


def test_a_trickling_request_is_cut_at_the_deadline(served, monkeypatch):
    monkeypatch.setattr(lb, "REQUEST_DEADLINE", 1.0, raising=False)
    _, base = served
    s = socket.create_connection(("127.0.0.1", _port(base)), timeout=5)
    s.sendall(b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\n")
    t0, closed_after = time.monotonic(), None
    while time.monotonic() - t0 < 4:
        try:
            s.sendall(b"X-Slow: a\r\n")  # one header line every 0.25 s, never the end
            s.settimeout(0.25)
            if s.recv(1) == b"":
                closed_after = time.monotonic() - t0
                break
        except TimeoutError:
            continue
        except OSError:
            closed_after = time.monotonic() - t0
            break
    s.close()
    assert closed_after is not None and closed_after < 2.5


# ------------------------------------------------------------- errors stay quiet


def test_an_unexpected_error_answers_500_and_prints_nothing(served, sample, monkeypatch, capsys):
    _, base = served

    def boom(data):
        raise RuntimeError("boom near 203.0.113.9")

    monkeypatch.setattr(lb, "validate", boom)
    status, body, headers = post(base, sample, headers={"X-Forwarded-For": "203.0.113.9"})
    assert status == 500 and b"203.0.113.9" not in body and headers["Cache-Control"] == "no-store"
    out = capsys.readouterr()
    assert out.err == "" and out.out == ""


def test_server_errors_and_disconnects_print_nothing(tmp_path, capsys):
    srv = lb.Server(("127.0.0.1", 0), lb.make_handler(lb.App(lb.Store(tmp_path / "e.sqlite3"))))
    try:
        try:
            raise BrokenPipeError("client went away")
        except BrokenPipeError:
            srv.handle_error(None, ("203.0.113.10", 5555))
    finally:
        srv.server_close()
    out = capsys.readouterr()
    assert out.err == "" and out.out == ""


def test_a_url_the_parser_refuses_is_a_400(served):
    _, base = served
    for method in (b"GET", b"POST"):
        out = _raw(_port(base), method + b" http://[bad/v1/leaderboard HTTP/1.0\r\nHost: x\r\n\r\n")
        assert out.startswith(b"HTTP/1.0 400"), out[:40]


# ------------------------------------------------------------- request framing

_HEAD = b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"


@pytest.mark.parametrize(
    "headers, status",
    [
        (b"Content-Length: 2\r\nContent-Length: 2\r\n", b"400"),
        (b"Content-Length: 2\r\nContent-Length: 40\r\n", b"400"),
        (b"Content-Length: +2\r\n", b"400"),
        (b"Content-Length: 1_0\r\n", b"400"),
        (b"Content-Length: 0x2\r\n", b"400"),
        (b"Content-Length: 2, 2\r\n", b"400"),
        (b"Transfer-Encoding: chunked\r\n", b"411"),
        (b"Transfer-Encoding: chunked\r\nContent-Length: 2\r\n", b"411"),
        (b"Transfer-Encoding: identity\r\nContent-Length: 2\r\n", b"411"),
        (b"", b"411"),
    ],
)
def test_framing_headers_are_strict(served, headers, status):
    _, base = served
    out = _raw(_port(base), _HEAD + headers + b"\r\n{}", timeout=3)
    assert out[9:12] == status, out[:60]


def test_a_body_shorter_than_its_length_is_a_400(served):
    _, base = served
    s = socket.create_connection(("127.0.0.1", _port(base)), timeout=5)
    s.sendall(_HEAD + b"Content-Length: 50\r\n\r\n{}")
    s.shutdown(socket.SHUT_WR)  # the client is done after 2 of 50 bytes
    out = b""
    while chunk := s.recv(65536):
        out += chunk
    s.close()
    assert out[9:12] == b"400", out[:60]


def test_duplicate_json_keys_are_rejected(served, sample):
    app, base = served
    raw = json.dumps(sample).replace('"ram_gb": 16', '"ram_gb": 99999, "ram_gb": 16', 1)
    assert raw.count('"ram_gb"') == 2
    status, body, _ = post(base, raw=raw.encode())
    assert status == 422 and b"duplicate" in body
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


# ------------------------------------------------------------- shared database


def test_ranking_works_on_copies_and_leaves_the_shared_groups_alone(tmp_path):
    store = lb.Store(tmp_path / "r.sqlite3")
    for i, name in enumerate(("A CPU", "B CPU", "C CPU")):
        store.add(make(name, 1 + i / 5), 1_790_000_000 + i)
    groups = store.groups()
    gpu = lb.rank_groups(groups, "gpu")
    lb.render_page(groups, "macOS", now=1_790_000_100)  # another request ranks the same groups
    assert [g["rank"] for g in gpu] == [1, 2, 3]
    assert all("rank" not in g for g in groups)


def test_reads_and_writes_from_many_threads_agree(tmp_path):
    store = lb.Store(tmp_path / "m.sqlite3")
    for i in range(40):
        store.add(make(f"CPU {i:02d}", 1 + i / 50), 1_790_000_000)
    dup = make("CPU 00", 1.0)
    seen, errors = [], []

    def reader():
        for _ in range(150):
            try:
                seen.append(len(store.groups()))
            except Exception as error:  # noqa: BLE001 - any failure is the bug
                errors.append(repr(error))

    def writer():
        for _ in range(300):
            try:
                store.add(dup, 1_790_000_000)  # a duplicate: the board never changes
            except Exception as error:  # noqa: BLE001
                errors.append(repr(error))

    threads = [threading.Thread(target=reader) for _ in range(6)] + [
        threading.Thread(target=writer)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and set(seen) == {40}


def test_hourly_cap_counts_accepted_runs_and_a_delete_frees_no_slot(served):
    app, base = served
    app.global_cap = 2
    app.limits.per_client = 100
    for i in range(2):
        assert post(base, make(f"CPU {i}", 1 + i / 10))[0] == 200
    app.store.delete([1])
    assert post(base, make("CPU 2", 1.3))[0] == 429


def test_the_hourly_cap_holds_under_concurrent_posts(served):
    app, base = served
    app.global_cap = 5
    app.limits.per_client = 1000
    subs = [make(f"Race CPU {i:02d}", 1 + i / 40) for i in range(30)]
    codes = []
    threads = [threading.Thread(target=lambda s=s: codes.append(post(base, s)[0])) for s in subs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200] * 5 + [429] * 25
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 5


def test_a_locked_database_answers_503_after_a_bounded_wait(served, sample):
    app, base = served
    assert app.store.db.execute("PRAGMA busy_timeout").fetchone()[0] <= 2000
    app.store.db.execute("PRAGMA busy_timeout=300")
    other = sqlite3.connect(app.store.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # the owner CLI holding the write lock
    try:
        t0 = time.monotonic()
        status, _, headers = post(base, sample)
        assert status == 503 and time.monotonic() - t0 < 3
        assert headers["Cache-Control"] == "no-store" and "Retry-After" in headers
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert post(base, sample)[0] == 200


def test_read_only_is_checked_again_right_before_the_insert(served, sample, monkeypatch):
    app, base = served
    calls = []

    def flips():  # writable at the first check, read-only by the time of the insert
        calls.append(1)
        return len(calls) > 1

    monkeypatch.setattr(app, "read_only", flips)
    assert post(base, sample)[0] == 503 and len(calls) >= 2
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


def test_a_burst_of_connections_gets_answers_not_resets(served):
    _, base = served
    port, results = _port(base), []

    def hit():
        try:
            results.append(_raw(port, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")[9:12])
        except OSError as error:
            results.append(type(error).__name__.encode())

    threads = [threading.Thread(target=hit) for _ in range(60)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(results) <= {b"200", b"503"}, sorted(set(results))


# ------------------------------------------------------------- size and the cache


def test_a_full_board_refuses_new_runs_and_hidden_runs_count(served):
    app, base = served
    app.max_rows = 3
    app.limits.per_client = 100
    for i in range(3):
        assert post(base, make(f"Full CPU {i}", 1 + i / 10))[0] == 200
    app.store.set_hidden([1], 1)
    status, body, headers = post(base, make("Full CPU 3", 1.4))
    assert status == 503 and b"full" in body and headers["Cache-Control"] == "no-store"
    assert post(base, make("Full CPU 2", 1.2))[0] == 200  # a repeat is still acknowledged
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 3


def _count_rebuilds(app, monkeypatch, delay=0.0):
    calls, real = [], app.store.groups

    def counted():
        calls.append(1)
        time.sleep(delay)
        return real()

    monkeypatch.setattr(app.store, "groups", counted)
    return calls


def test_a_repeated_run_reuses_the_cache(served, sample, monkeypatch):
    app, base = served
    calls = _count_rebuilds(app, monkeypatch)
    post(base, sample, headers={"X-Forwarded-For": "1.1.1.1"})
    assert len(calls) == 1
    post(base, sample, headers={"X-Forwarded-For": "2.2.2.2"})
    assert len(calls) == 1


def test_cache_rebuilds_are_serialized(served, monkeypatch):
    app, _ = served
    calls = _count_rebuilds(app, monkeypatch, delay=0.2)
    app.cache = None
    threads = [threading.Thread(target=app.groups) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1


def test_groups_take_app_version_from_its_column_and_cache_only_what_the_page_needs(tmp_path):
    store = lb.Store(tmp_path / "v.sqlite3")
    store.add(make("Column CPU"), 1_790_000_000)
    store.db.execute("UPDATE submissions SET payload=json_set(payload,'$.app_version','9.9.9')")
    (g,) = store.groups()
    assert g["app_version"] == "0.8.0"
    assert set(g["sub"]) == {"hardware", "workloads", "suite_tier", "benchmark_version"}


REAL_NAMES = [
    "Ryzen 9 7950X",
    "Apple M3 Pro",
    "Intel(R) Core(TM) i7-1165G7 @ 2.80GHz",
    "AMD Radeon RX 9060 XT",
    "NVIDIA GeForce RTX 4090",
    "13th Gen Intel(R) Core(TM) i9-13900K",
    "Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz",
    "AMD Ryzen AI 9 HX 370 w/ Radeon 890M",
    "Snapdragon X Elite X1E-80-100",
    "Qualcomm(R) Adreno(TM) X1-85 GPU",
    "AMD Radeon Pro 5500M (OpenGL 4.1 ATI-4.8.101)",
    "Intel® Core™ Ultra 7 155H",
    "Apple M1 Max (10c)",
    "Intel AI Boost",
    "AMD EPYC 9654 96-Core Processor",
]


@pytest.mark.parametrize("name", REAL_NAMES)
def test_real_hardware_names_pass_the_address_filter(name):
    s = copy.deepcopy(SAMPLE)
    s["hardware"]["cpu"]["name"] = name
    s["hardware"]["gpu"]["name"] = name
    s["hardware_combo"] = name
    lb.validate(s)


def test_a_spelling_variant_does_not_replace_the_group_label(tmp_path):
    store = lb.Store(tmp_path / "label.sqlite3")
    store.add(make("Label Target M9", 1.0), 1_790_000_000)
    store.add(make("Label Target M9", 1.1), 1_790_000_001)
    # The variant normalises to the same group and sits closest to the median.
    store.add(make("LABEL-TARGET-M9 (12c)", 1.05), 1_790_000_002)
    (g,) = store.groups()
    assert g["runs"] == 3
    assert g["sub"]["hardware"]["cpu"]["name"] == "Label Target M9"
    assert lb.combo_of(g["sub"]["hardware"]).startswith("Label Target M9 · Label Target M9")


# ------------------------------------------------------------- ETag and caching


def test_etag_is_the_hash_of_the_exact_bytes_and_if_none_match_is_parsed(served, sample):
    import hashlib

    _, base = served
    post(base, sample)
    _, body, h = call(base + "/v1/leaderboard")
    etag = h["ETag"]
    assert etag == '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
    url = base + "/v1/leaderboard"
    for value in (etag, f'"nope", {etag}', f"W/{etag}", "*"):
        assert call(url, headers={"If-None-Match": value})[0] == 304, value
    assert call(url, headers={"If-None-Match": '"nope", W/"other"'})[0] == 200


def test_every_json_error_and_refusal_is_no_store(served, sample, tmp_path):
    app, base = served
    responses = {
        "404": call(base + "/v1/other"),
        "405": call(base + "/v1/submissions", method="PUT", raw=b"{}"),
        "415": post(base, raw=b"x", headers={"Content-Type": "text/plain"}),
        "422": post(base, raw=b"{not json"),
    }
    app.limits.per_client = 0
    responses["429 per client"] = post(base, sample)
    app.limits.per_client = 100
    app.global_cap = 0
    responses["429 per hour"] = post(base, sample)
    (tmp_path / "READONLY").write_text("")
    responses["503 read-only"] = post(base, sample)
    bad = {k: r[2].get("Cache-Control") for k, r in responses.items()}
    assert bad == dict.fromkeys(responses, "no-store")


def test_hide_and_delete_from_the_cli_show_at_once(served, sample):
    app, base = served
    post(base, sample)
    assert len(json.loads(call(base + "/v1/leaderboard")[1])["entries"]) == 1  # cached now
    assert lb.main(["hide", "--db", app.store.path, "1"]) == 0  # another connection, as the CLI
    assert json.loads(call(base + "/v1/leaderboard")[1])["entries"] == []
    assert lb.main(["unhide", "--db", app.store.path, "1"]) == 0
    assert len(json.loads(call(base + "/v1/leaderboard")[1])["entries"]) == 1
    assert lb.main(["delete", "--db", app.store.path, "1"]) == 0
    assert b"No results yet." in call(base + "/")[1]


# ------------------------------------------------------------- delete for good


def test_delete_leaves_no_bytes_of_the_run_in_the_files(tmp_path):
    db = tmp_path / "d.sqlite3"
    service = lb.Store(db)  # stays open, as the running service does
    marker = "Erasable Marker CPU Qzx"
    service.add(make(marker), 1_790_000_000)
    service.add(make("Keeper CPU", 1.3), 1_790_000_000)
    service.groups()
    assert lb.main(["delete", "--db", str(db), "1"]) == 0
    files = [Path(str(db) + suffix) for suffix in ("", "-wal", "-shm")]
    for f in files:
        data = f.read_bytes() if f.exists() else b""
        assert marker.encode() not in data and marker.lower().encode() not in data, f.name
    assert [g["sub"]["hardware"]["cpu"]["name"] for g in service.groups()] == ["Keeper CPU"]


def test_delete_says_not_finished_while_a_reader_holds_the_log_and_a_rerun_finishes(
    tmp_path, capsys
):
    db = tmp_path / "busy.sqlite3"
    service = lb.Store(db)
    service.add(make("Busy Marker CPU"), 1_790_000_000)
    reader = sqlite3.connect(db, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM submissions").fetchone()  # a read transaction stays open
    assert lb.main(["delete", "--db", str(db), "1"]) == 1
    assert "not finished" in capsys.readouterr().err
    reader.execute("COMMIT")
    reader.close()
    assert lb.main(["delete", "--db", str(db), "1"]) == 0
    assert b"Busy Marker CPU" not in b"".join(
        Path(str(db) + x).read_bytes() for x in ("", "-wal", "-shm") if Path(str(db) + x).exists()
    )


# ------------------------------------------------------------- the per-client limiter


def test_ipv6_clients_share_a_budget_per_64_and_ipv4_counts_per_address():
    lim = lb.Limits(per_client=2)
    assert lim.allow("2001:db8:1:2::1", 0) and lim.allow("2001:db8:1:2:ffff::9", 1)
    assert not lim.allow("2001:db8:1:2:abcd::77", 2)  # same /64, third run
    assert lim.allow("2001:db8:1:3::1", 3)  # the next /64 has its own budget
    assert lim.allow("192.0.2.1", 4) and lim.allow("192.0.2.1", 5)
    assert not lim.allow("::ffff:192.0.2.1", 6)  # the same IPv4 address, mapped
    assert lim.allow("192.0.2.2", 7)


def test_the_limiter_table_has_a_hard_size_and_drops_expired_clients():
    lim = lb.Limits(per_client=5, window=100.0, max_clients=50)
    for i in range(1000):
        lim.allow(f"2001:db8:{i:x}::1", float(i) / 100)
    assert len(lim.hits) <= 50
    lim.allow("192.0.2.9", 500.0)  # everyone else is past the window now
    assert list(lim.hits) == ["192.0.2.9"]


def test_the_limiter_keeps_only_the_ipv6_prefix_and_no_more_hits_than_it_needs():
    lim = lb.Limits(per_client=3)
    for t in range(10):
        lim.allow("2001:db8:aa:bb:1:2:3:4", t)
    (key,) = lim.hits
    assert key == "2001:db8:aa:bb::/64"
    assert len(lim.hits[key]) == 3


# ------------------------------------------------------------- what the unit's filters rely on

AUDIT_RUN = """
import atexit, sys
watched = {"socket.connect", "socket.getaddrinfo", "socket.gethostbyaddr",
           "socket.gethostbyname", "socket.getnameinfo", "socket.sendto"}
seen = []
sys.addaudithook(lambda event, args: event in watched and seen.append(event))
atexit.register(lambda: print("EVENTS", ",".join(sorted(set(seen))) or "none", flush=True))
sys.path.insert(0, sys.argv[1])
import threading
import localsr_leaderboard as lb
threading.Thread(target=lb.main, args=(sys.argv[2:],), daemon=True).start()
sys.stdin.read()  # the test closes stdin to end the session (a signal would not work on Windows)
"""


def test_the_service_makes_no_lookups_and_no_outgoing_connections(tmp_path, sample):
    """The unit blocks connect(); this shows a whole serve session never asks for it."""
    import subprocess
    import sys

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-c", AUDIT_RUN, str(Path(lb.__file__).parent), "serve",
         "--db", str(tmp_path / "a.sqlite3"), "--port", str(port)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert "localsr-leaderboard on" in proc.stderr.readline()
        base = f"http://127.0.0.1:{port}"
        assert post(base, sample)[0] == 200
        for path in ("/", "/v1/leaderboard", "/healthz", "/source", "/nope"):
            call(base + path)
    finally:
        out, _ = proc.communicate(input="", timeout=10)
    assert "EVENTS none" in out, out


def test_no_core_dumps_is_a_no_op_off_linux_and_sets_the_flag_on_linux(tmp_path):
    import subprocess
    import sys

    code = (
        "import sys, ctypes; sys.path.insert(0, sys.argv[1]); import localsr_leaderboard as lb\n"
        "done = lb.no_core_dumps()\n"
        "dumpable = ctypes.CDLL(None).prctl(3, 0, 0, 0, 0) if sys.platform.startswith('linux') "
        "else None\n"
        "print(done, dumpable)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(Path(lb.__file__).parent)],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    assert out == (["True", "0"] if sys.platform.startswith("linux") else ["False", "None"])


def test_full_board_includes_groups_beyond_300(sample):
    sub = lb.validate(sample)
    groups = [
        {
            "id": f"comm-{i}",
            "sub": sub,
            "overall": 1000 - i,
            "cpu": 1000 - i,
            "gpu": None,
            "npu": None,
            "runs": 1,
            "min": 1000 - i,
            "max": 1000 - i,
            "app_version": "0.8.0",
        }
        for i in range(301)
    ]
    board = lb.board_payload(groups, 0)
    assert len(board["entries"]) == board["total_entries"] == 301
    assert board["entries"][-1]["id"] == "comm-300"


def test_one_entry_has_no_percentile(sample):
    sub = lb.validate(sample)
    groups = [{"id": "one", "sub": sub, "overall": 1000}]
    assert lb.placement(groups, "one")["percentile"] is None


def test_public_board_explains_storage_and_removal():
    page = lb.render_page([], None, now=0)
    assert "rounded to the hour" in page
    assert "IP address" in page
    assert "removal" in page


def test_public_page_shows_clipped_hardware_label(tmp_path, sample):
    sample["hardware"]["cpu"]["name"] = "Processor " + "A" * 70
    sample["hardware"]["gpu"]["name"] = "Graphics " + "B" * 70
    sample["hardware_combo"] = sample["hardware"]["cpu"]["name"]
    store = lb.Store(tmp_path / "labels.sqlite3")
    store.add(lb.validate(sample), 1790000000)
    groups = store.groups()
    label = lb.combo_of(groups[0]["sub"]["hardware"])
    assert lb._clip(label, 140) in lb.render_page(groups, now=1790000000)


def test_board_payload_keeps_versions_together_without_cross_version_score_order(tmp_path, sample):
    store = lb.Store(tmp_path / "order.sqlite3")
    store.add(sample, 1_790_000_000)
    original = store.groups()[0]
    old_fast, newer, old_slow = (copy.deepcopy(original) for _ in range(3))
    old_fast.update(id="old-fast", overall=3000)
    newer.update(id="newer", overall=2000)
    newer["sub"]["benchmark_version"] = "localsr-benchmark-v5"
    old_slow.update(id="old-slow", overall=1000)
    entries = lb.board_payload([old_fast, newer, old_slow], 0)["entries"]
    assert [entry["id"] for entry in entries] == ["old-fast", "old-slow", "newer"]


# ------------------------------------------------------------ release review 12-18


def test_a_gpu_named_only_by_vendor_words_does_not_group_with_no_gpu():
    # "AMD Radeon Graphics" is the usual name of a Ryzen's integrated GPU; stripping the vendor and
    # generic words left nothing, so it grouped with the same CPU running without a GPU.
    igpu = make("AMD Ryzen 7 7840U")
    igpu["hardware"]["gpu"]["name"] = "AMD Radeon Graphics"
    no_gpu = make("AMD Ryzen 7 7840U")
    no_gpu["hardware"]["gpu"] = None
    assert lb.group_key(igpu) != lb.group_key(no_gpu)
    # The usual merging of spelling variants still holds.
    a, b = make("X"), make("X")
    a["hardware"]["gpu"]["name"] = "NVIDIA GeForce RTX 4090"
    b["hardware"]["gpu"]["name"] = "RTX 4090"
    assert lb.group_key(a) == lb.group_key(b)


def test_owner_list_searches_the_label_the_board_shows(tmp_path, sample):
    # hardware_combo comes from the client and only has to contain the CPU name; the board shows the
    # label built from the structured fields, so that is what the owner must be able to find.
    store = lb.Store(tmp_path / "f.sqlite3")
    sample["hardware"]["gpu"]["name"] = "Unique GPU 9000"
    sample["hardware_combo"] = sample["hardware"]["cpu"]["name"]
    sub = lb.validate(sample)
    assert store.add(sub, 1_790_000_000) == "added"
    shown = lb.combo_of(sub["hardware"])
    assert "Unique GPU 9000" in shown
    found = store.find("Unique GPU")
    assert [r[0] for r in found] == [1]
    assert found[0][-1] == shown


def _caddy_bytes(value: str) -> int:
    number, unit = re.fullmatch(r"(\d+)([KMG]i?B)", value).groups()
    base = {"KB": 1000, "KiB": 1024, "MB": 1000**2, "MiB": 1024**2}[unit]
    return int(number) * base


def test_caddy_lets_through_every_body_the_service_accepts():
    # Caddy reads "KB" as 1000 bytes; MAX_BODY counts 1024.
    text = (Path(lb.__file__).parent / "Caddyfile.leaderboard.snippet").read_text()
    for directive in ("max_size", "request_buffers"):
        value = re.search(rf"\b{directive}\s+(\S+)", text).group(1)
        assert _caddy_bytes(value) >= lb.MAX_BODY, (directive, value)


def test_service_memory_limit_covers_a_full_board_rebuild():
    # Measured 12-18: MAX_ROWS groups of near-MAX_BODY runs peak at ~290 MiB while the board is
    # rebuilt (Python 3.12, macOS); 128M put the service in an OOM restart loop.
    text = (Path(lb.__file__).parent / "localsr-leaderboard.service").read_text()
    limit = re.search(r"^MemoryMax=(\d+)M$", text, re.M)
    assert limit and int(limit.group(1)) >= 512


# ------------------------------------------------------------ security hardening (L1)


def test_get_responses_are_cached_per_endpoint_and_os_and_invalidated_on_submit(
    served, sample, monkeypatch
):
    import hashlib

    _, base = served
    board_calls, page_calls = [], []
    real_board, real_page = lb.board_payload, lb.render_page

    def counted_board(*args, **kwargs):
        board_calls.append(1)
        return real_board(*args, **kwargs)

    def counted_page(*args, **kwargs):
        page_calls.append(args[1] if len(args) > 1 else kwargs.get("os_name", "all"))
        return real_page(*args, **kwargs)

    monkeypatch.setattr(lb, "board_payload", counted_board)
    monkeypatch.setattr(lb, "render_page", counted_page)

    assert post(base, sample, headers={"X-Forwarded-For": "198.51.100.1"})[0] == 200
    page_calls.clear()

    # /v1/leaderboard builds once (populated by POST) and reuses encoded bytes + ETag across GETs.
    s1, b1, h1 = call(base + "/v1/leaderboard")
    s2, b2, h2 = call(base + "/v1/leaderboard")
    s3, b3, h3 = call(base + "/v1/leaderboard?os=macOS&noise=1")
    assert (s1, s2, s3) == (200, 200, 200)
    assert b1 == b2 == b3
    assert h1["ETag"] == h2["ETag"] == h3["ETag"]
    assert len(board_calls) == 1
    assert call(base + "/v1/leaderboard", headers={"If-None-Match": h1["ETag"]})[0] == 304
    assert len(board_calls) == 1

    # / caches per allowlisted os query, folds unknown values into "all", and serves ETag + 304.
    ps1, pb1, ph1 = call(base + "/")
    ps2, pb2, ph2 = call(base + "/?os=not-a-real-os")
    assert (ps1, ps2) == (200, 200)
    assert pb1 == pb2
    assert ph1.get("ETag") == '"' + hashlib.sha256(pb1).hexdigest()[:16] + '"'
    assert ph1["ETag"] == ph2.get("ETag")
    assert page_calls == ["all"]
    assert call(base + "/", headers={"If-None-Match": ph1["ETag"]})[0] == 304
    assert page_calls == ["all"]

    ms1, mb1, mh1 = call(base + "/?os=macOS")
    ms2, mb2, mh2 = call(base + "/?os=macOS")
    assert (ms1, ms2) == (200, 200) and mb1 == mb2 and mh1["ETag"] == mh2["ETag"]
    assert mh1["ETag"] != ph1["ETag"]
    assert page_calls == ["all", "macOS"]
    assert call(base + "/?os=macOS", headers={"If-None-Match": mh1["ETag"]})[0] == 304
    assert call(base + "/?os=macOS", headers={"If-None-Match": ph1["ETag"]})[0] == 200
    assert page_calls == ["all", "macOS"]

    # A duplicate submission leaves cached POST/GET responses intact without rebuilding.
    board_calls.clear()
    assert post(base, sample, headers={"X-Forwarded-For": "198.51.100.2"})[0] == 200
    assert call(base + "/v1/leaderboard")[0] == 200 and board_calls == []
    assert call(base + "/")[0] == 200 and page_calls == ["all", "macOS"]

    # A new accepted submission invalidates both JSON and HTML caches.
    board_calls.clear()
    page_calls.clear()
    assert (
        post(base, make("Cache Invalidate CPU", 1.2), headers={"X-Forwarded-For": "198.51.100.3"})[
            0
        ]
        == 200
    )

    s4, b4, h4 = call(base + "/v1/leaderboard", headers={"If-None-Match": h1["ETag"]})
    assert s4 == 200 and b"Cache Invalidate CPU" in b4 and h4["ETag"] != h1["ETag"]
    assert len(board_calls) == 1

    ps4, pb4, ph4 = call(base + "/", headers={"If-None-Match": ph1["ETag"]})
    assert ps4 == 200 and b"Cache Invalidate CPU" in pb4 and ph4["ETag"] != ph1["ETag"]
    ms4, mb4, mh4 = call(base + "/?os=macOS", headers={"If-None-Match": mh1["ETag"]})
    assert ms4 == 200 and b"Cache Invalidate CPU" in mb4 and mh4["ETag"] != mh1["ETag"]
    assert page_calls == ["all", "macOS"]


def test_proxy_config_enables_zstd_and_gzip_compression():
    text = (LB_DIR / "Caddyfile.leaderboard.snippet").read_text()
    code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    assert re.search(r"^\s*encode\s+zstd\s+gzip\s*$", code, re.M)


# ------------------------------------------------------------ security hardening (L2)


def test_default_global_hourly_budget_is_60_and_flag_overrides_it(monkeypatch, tmp_path):
    assert _cli_serve_args(monkeypatch).per_hour == 60
    assert _cli_serve_args(monkeypatch, "--per-hour", "120").per_hour == 120
    assert _cli_serve_args(monkeypatch).per_client == 5
    assert lb.App(lb.Store(tmp_path / "defaults.sqlite3")).global_cap == 60
    assert lb.Limits().per_hour_global == 60


def test_ipv6_48_prefix_has_its_own_budget_across_64_subnets():
    # Default /48 budget is 4x the /64 budget (20/h at default per_client=5, well below 60/h global).
    lim = lb.Limits(per_client=2)
    for subnet in range(4):
        assert lim.allow(f"2001:db8:aaaa:{subnet:x}::1", float(subnet * 2))
        assert lim.allow(f"2001:db8:aaaa:{subnet:x}::2", float(subnet * 2 + 1))
        # A refused /64 hit must not spend the /48 budget.
        assert not lim.allow(f"2001:db8:aaaa:{subnet:x}::3", float(subnet * 2 + 1))
    # 5th distinct /64 in the same /48 hits the /48 budget.
    assert not lim.allow("2001:db8:aaaa:4::1", 30.0)
    # A different /48 is unaffected.
    assert lim.allow("2001:db8:aaab:0::1", 31.0)
    # After the window elapses, the /48 budget resets.
    assert lim.allow("2001:db8:aaaa:4::1", 3700.0)


def test_ipv6_48_table_is_bounded_and_returns_429_over_http(served):
    lim = lb.Limits(per_client=2, window=100.0, max_clients=20)
    for i in range(60):
        lim.allow(f"2001:db8:{i:x}:1::1", float(i) / 10)
    assert len(lim.hits48) <= 20
    lim.allow("192.0.2.1", 500.0)
    assert list(lim.hits48) == []

    app, base = served
    app.limits = lb.Limits(per_client=1, per_ipv6_48=2)
    assert (
        post(base, make("V6 CPU 1", 1.0), headers={"X-Forwarded-For": "2001:db8:cafe:1::1"})[0]
        == 200
    )
    assert (
        post(base, make("V6 CPU 2", 1.1), headers={"X-Forwarded-For": "2001:db8:cafe:2::1"})[0]
        == 200
    )
    status, _, headers = post(
        base, make("V6 CPU 3", 1.2), headers={"X-Forwarded-For": "2001:db8:cafe:3::1"}
    )
    assert status == 429
    assert headers["Cache-Control"] == "no-store"
    assert headers["Retry-After"] == "3600"


# ------------------------------------------------------------ security hardening (L4)


def test_readme_elapsed_seconds_cap_matches_code():
    readme = (LB_DIR / "README.md").read_text(encoding="utf-8")
    match = re.search(r"`elapsed_seconds` between 10 and (\d+)", readme)
    assert match is not None
    assert int(match.group(1)) == lb.MAX_ELAPSED_SECONDS


# ------------------------------------------------------------ security hardening (URLISH)


@pytest.mark.parametrize(
    "subject",
    [
        "a" * 50_000,
        "a@" * 25_000,
    ],
    ids=["50kb-nonspace", "50kb-alternating-at"],
)
def test_urlish_regex_stays_linear_on_50kb_adversarial_strings(subject):
    t0 = time.perf_counter()
    match = lb.URLISH.search(subject)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert match is None
    assert elapsed_ms < 50.0, f"URLISH.search took {elapsed_ms:.1f} ms on {len(subject)} bytes"


@pytest.mark.parametrize(
    "name",
    [
        "alice@example.com",
        "GPU alice@example.com",
        "bob.smith+tag@sub.example.co.uk",
        "Apple M1 (user@host.io)",
        "contact_me@company.org 4090",
    ],
)
def test_ordinary_emails_in_hardware_names_are_refused(name):
    assert lb.URLISH.search(name) is not None
    with pytest.raises(lb.Invalid):
        lb.validate(cpu_named(name))
    with pytest.raises(lb.Invalid):
        lb.validate(mutate(["hardware", "gpu", "name"], name))
    assert lb.URLISH.search("Intel(R) Core(TM) i7-1165G7 @ 2.80GHz") is None


# ------------------------------------------------------------ carbon review fixes


def test_duplicate_posts_reuse_cached_board_entries_without_rebuilding(served, sample, monkeypatch):
    _, base = served
    board_calls, entry_calls = [], []
    real_board, real_entry = lb.board_payload, lb.entry_json

    def counted_board(*args, **kwargs):
        board_calls.append(1)
        return real_board(*args, **kwargs)

    def counted_entry(*args, **kwargs):
        entry_calls.append(1)
        return real_entry(*args, **kwargs)

    monkeypatch.setattr(lb, "board_payload", counted_board)
    monkeypatch.setattr(lb, "entry_json", counted_entry)

    s0, b0, _ = post(base, sample, headers={"X-Forwarded-For": "198.51.100.10"})
    assert s0 == 200
    first = json.loads(b0)
    assert len(board_calls) == 1
    assert len(entry_calls) == 1

    for i in range(10):
        status, body, _ = post(base, sample, headers={"X-Forwarded-For": f"198.51.100.{20 + i}"})
        assert status == 200
        assert json.loads(body) == first

    assert len(board_calls) == 1
    assert len(entry_calls) == 1

    gs, gb, _ = call(base + "/v1/leaderboard")
    assert gs == 200
    assert json.loads(gb)["entries"] == first["entries"]
    assert len(board_calls) == 1
    assert len(entry_calls) == 1


def _raw_http_response(
    port: int, payload: bytes, timeout: float = 5.0
) -> tuple[bytes, dict, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(payload)
        chunks = []
        while chunk := sock.recv(65536):
            chunks.append(chunk)
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(b":")
        headers[k.decode("latin1").strip().lower()] = v.decode("latin1").strip()
    return lines[0], headers, body


def test_early_post_refusals_drain_bounded_body_and_close_on_oversize_or_unknown_length(
    tmp_path, monkeypatch
):
    readonly = tmp_path / "READONLY"
    app = lb.App(lb.Store(tmp_path / "drain.sqlite3"), readonly, per_client=0)
    srv = lb.Server(("127.0.0.1", 0), lb.make_handler(app))
    unread_at_close: list[bytes] = []
    real_close = srv.close_request

    def observe_close(request):
        try:
            request.setblocking(False)
            try:
                unread_at_close.append(request.recv(1, socket.MSG_PEEK))
            except BlockingIOError:
                unread_at_close.append(b"")
        except OSError:
            unread_at_close.append(b"")
        finally:
            real_close(request)

    monkeypatch.setattr(srv, "close_request", observe_close)

    def closes_seen() -> list[bytes]:
        # The client reads to the end once the server shuts its side; the server thread
        # closes the socket just after, so wait for that close to be observed.
        deadline = time.monotonic() + 5
        while not unread_at_close and time.monotonic() < deadline:
            time.sleep(0.01)
        return unread_at_close

    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        # 14 KiB body (> 8 KiB BufferedReader buffer, <= MAX_BODY): 429 must drain and arrive intact.
        body_14k = b'{"pad":"' + b"x" * (14 * 1024 - 10) + b'"}'
        assert 8 * 1024 < len(body_14k) <= lb.MAX_BODY
        req_429 = (
            b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body_14k)}\r\n\r\n".encode()
            + body_14k
        )
        unread_at_close.clear()
        status_line, headers, body = _raw_http_response(port, req_429)
        assert status_line.startswith(b"HTTP/1.0 429"), status_line
        assert "Too many submissions" in json.loads(body)["message"]
        assert headers.get("retry-after") == "3600"
        assert closes_seen() == [b""]

        # Other bounded early refusals (404, 415, 503 read-only) also drain <= MAX_BODY bodies.
        body_12k = b"a" * (12 * 1024)
        cases = [
            (
                b"POST /v1/other HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body_12k)}\r\n\r\n".encode()
                + body_12k,
                b"HTTP/1.0 404",
            ),
            (
                b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Type: text/plain\r\n"
                + f"Content-Length: {len(body_12k)}\r\n\r\n".encode()
                + body_12k,
                b"HTTP/1.0 415",
            ),
        ]
        for req, expected in cases:
            unread_at_close.clear()
            status_line, _, body = _raw_http_response(port, req)
            assert status_line.startswith(expected), status_line
            assert json.loads(body)["message"]
            assert closes_seen() == [b""]

        readonly.write_text("")
        unread_at_close.clear()
        status_line, _, body = _raw_http_response(port, req_429)
        assert status_line.startswith(b"HTTP/1.0 503"), status_line
        assert "read-only" in json.loads(body)["message"]
        assert closes_seen() == [b""]
        readonly.unlink()

        # > MAX_BODY (413) and unknown length (411/400) send Connection: close without reading.
        oversize = (
            b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {lb.MAX_BODY + 1}\r\n\r\n".encode()
        )
        status_line, headers, body = _raw_http_response(port, oversize)
        assert status_line.startswith(b"HTTP/1.0 413"), status_line
        assert headers.get("connection") == "close"
        assert "too large" in json.loads(body)["message"].lower()

        no_len = (
            b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n\r\n"
        )
        status_line, headers, _ = _raw_http_response(port, no_len)
        assert status_line.startswith(b"HTTP/1.0 411"), status_line
        assert headers.get("connection") == "close"

        bad_len = (
            b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            b"Content-Length: nope\r\n\r\n"
        )
        status_line, headers, _ = _raw_http_response(port, bad_len)
        assert status_line.startswith(b"HTTP/1.0 400"), status_line
        assert headers.get("connection") == "close"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("bad", ["example.com", "evil.io", "192.168.1.1"])
def test_backend_fields_reject_domains_and_addresses(served, sample, bad):
    _, base = served
    gpu_sub = copy.deepcopy(sample)
    gpu_sub["hardware"]["gpu"]["backend"] = bad
    with pytest.raises(lb.Invalid):
        lb.validate(gpu_sub)
    assert post(base, gpu_sub, headers={"X-Forwarded-For": "198.51.100.31"})[0] == 422

    npu_sub = windows_pc()
    npu_sub["hardware"]["npu"] = {"name": "Intel AI Boost", "backend": bad}
    with pytest.raises(lb.Invalid):
        lb.validate(npu_sub)
    assert post(base, npu_sub, headers={"X-Forwarded-For": "198.51.100.32"})[0] == 422


def test_real_backend_and_app_version_labels_pass_address_check(sample):
    for backend in ("Metal", "CUDA", "CUDA 12.4", "OpenVINO 2024.1", "DirectML", "ROCm"):
        sub = copy.deepcopy(sample)
        sub["hardware"]["gpu"]["backend"] = backend
        assert lb.validate(sub)["hardware"]["gpu"]["backend"] == backend

    for npu_backend in ("NPU", "OpenVINO 2024.1", "QNN 2.26"):
        sub = windows_pc()
        sub["hardware"]["npu"] = {"name": "Intel AI Boost", "backend": npu_backend}
        assert lb.validate(sub)["hardware"]["npu"]["backend"] == npu_backend

    for ver in ("0.8.0", "0.8.0-beta.1", "0.8.0-rc.2"):
        sub = copy.deepcopy(sample)
        sub["app_version"] = ver
        assert lb.validate(sub)["app_version"] == ver

    bad_ver = copy.deepcopy(sample)
    bad_ver["app_version"] = "0.8.0-evil.com"
    with pytest.raises(lb.Invalid):
        lb.validate(bad_ver)


@pytest.mark.parametrize(
    "name",
    [
        "example.com.",
        "www.example.com.",
        "Buy at evil.io. today",
        "example.com...",
        "Apple M1 Pro 192.168.1.20.",
        "GPU 2001:db8::1.",
        "GPU ::1.",
        "NPU fe80::1%eth0.",
        "GPU 2001:db8::1...",
    ],
)
def test_trailing_dots_in_domains_and_ip_addresses_are_rejected_cleanly(served, sample, name):
    _, base = served
    sub = copy.deepcopy(sample)
    sub["hardware"]["gpu"]["name"] = name
    with pytest.raises(lb.Invalid):
        lb.validate(sub)
    status, body, _ = post(base, sub, headers={"X-Forwarded-For": "198.51.100.41"})
    assert status == 422, (name, status, body)
    assert b"Rejected:" in body


def test_malformed_ipv6_looking_token_with_trailing_dot_never_raises_value_error(served, sample):
    _, base = served
    sub = copy.deepcopy(sample)
    sub["hardware"]["gpu"]["name"] = "GPU 2001:db8::zzzz."
    assert lb._addressish("GPU 2001:db8::zzzz.") is False
    status, _, _ = post(base, sub, headers={"X-Forwarded-For": "198.51.100.42"})
    assert status != 500


def test_default_ipv6_48_budget_stays_well_below_global_hourly_cap():
    lim = lb.Limits()
    allowed = sum(
        1 for i in range(lim.per_hour_global) if lim.allow(f"2001:db8:feed:{i:x}::1", float(i))
    )
    assert allowed <= 20
    assert allowed * 3 <= lim.per_hour_global
    assert allowed >= lim.per_client


def test_reposting_hidden_run_matches_visible_duplicate_response(served, monkeypatch):
    app, base = served
    fast = make("Fast CPU", 2.0)
    mid = make("Hidden CPU", 1.0)
    slow = make("Slow CPU", 0.5)

    assert post(base, fast, headers={"X-Forwarded-For": "198.51.100.51"})[0] == 200
    assert post(base, slow, headers={"X-Forwarded-For": "198.51.100.52"})[0] == 200
    s_vis, b_vis, _ = post(base, mid, headers={"X-Forwarded-For": "198.51.100.53"})
    assert s_vis == 200
    visible_reply = json.loads(b_vis)
    assert visible_reply["rank"] == 2
    assert visible_reply["percentile"] == 50
    assert visible_reply["total_entries"] == 3
    assert len(visible_reply["entries"]) == 3

    # Hide "Hidden CPU" (row 3) via the owner CLI, then warm the GET cache on the 2 visible runs.
    assert lb.main(["hide", "--db", app.store.path, "3"]) == 0
    board_after_hide = json.loads(call(base + "/v1/leaderboard")[1])
    assert board_after_hide["total_entries"] == 2
    assert all(e["hardware"]["cpu"]["name"] != "Hidden CPU" for e in board_after_hide["entries"])

    board_calls = []
    real_board = lb.board_payload
    monkeypatch.setattr(
        lb, "board_payload", lambda *a, **kw: (board_calls.append(1), real_board(*a, **kw))[1]
    )

    # Re-POSTing the hidden run must match the visible response without rebuilding or leaking it.
    s_dup, b_dup, _ = post(base, mid, headers={"X-Forwarded-For": "198.51.100.54"})
    assert s_dup == 200
    assert json.loads(b_dup) == visible_reply
    assert board_calls == []

    # The public board cache must remain unaffected (still excludes the hidden run).
    board_still_hidden = json.loads(call(base + "/v1/leaderboard")[1])
    assert board_still_hidden["total_entries"] == 2
    assert all(e["hardware"]["cpu"]["name"] != "Hidden CPU" for e in board_still_hidden["entries"])

    # Also check fastest-hidden (index 0), slowest-hidden (end), and sole-entry hidden cases.
    assert lb.main(["unhide", "--db", app.store.path, "3"]) == 0
    assert lb.main(["hide", "--db", app.store.path, "1"]) == 0
    s_fast, b_fast, _ = post(base, fast, headers={"X-Forwarded-For": "198.51.100.55"})
    assert s_fast == 200
    fast_reply = json.loads(b_fast)
    assert fast_reply["rank"] == 1 and fast_reply["total_entries"] == 3
    assert [e["hardware"]["cpu"]["name"] for e in fast_reply["entries"]] == [
        "Fast CPU",
        "Hidden CPU",
        "Slow CPU",
    ]

    assert lb.main(["unhide", "--db", app.store.path, "1"]) == 0
    assert lb.main(["hide", "--db", app.store.path, "2"]) == 0
    s_slow, b_slow, _ = post(base, slow, headers={"X-Forwarded-For": "198.51.100.56"})
    assert s_slow == 200
    slow_reply = json.loads(b_slow)
    assert slow_reply["rank"] == 3 and slow_reply["total_entries"] == 3
    assert [e["hardware"]["cpu"]["name"] for e in slow_reply["entries"]] == [
        "Fast CPU",
        "Hidden CPU",
        "Slow CPU",
    ]

    assert lb.main(["hide", "--db", app.store.path, "1", "2", "3"]) == 0
    assert json.loads(call(base + "/v1/leaderboard")[1])["entries"] == []
    s_only, b_only, _ = post(base, mid, headers={"X-Forwarded-For": "198.51.100.57"})
    assert s_only == 200
    only_reply = json.loads(b_only)
    assert only_reply["rank"] == 1
    assert only_reply["percentile"] is None
    assert only_reply["total_entries"] == 1
    assert len(only_reply["entries"]) == 1
    assert only_reply["entries"][0]["hardware"]["cpu"]["name"] == "Hidden CPU"
    assert json.loads(call(base + "/v1/leaderboard")[1])["entries"] == []


def test_delete_racing_store_groups_does_not_raise_key_error(served, monkeypatch):
    app, base = served
    store = app.store
    store.add(make("Delete Me CPU", 1.0), 1_790_000_000)
    store.add(make("Keeper CPU", 1.2), 1_790_000_001)
    store.add(make("Keeper CPU", 1.4), 1_790_000_002)

    real_payloads = store._payloads
    raced = {"done": False}

    def racing_payloads(ids):
        if not raced["done"]:
            raced["done"] = True
            # Simulate owner CLI deleting row 1 (sole run) and row 3 (rep of Keeper CPU) mid-scan.
            store.delete([1, 3])
        return real_payloads(ids)

    monkeypatch.setattr(store, "_payloads", racing_payloads)
    app.cache = None
    status, body, _ = call(base + "/v1/leaderboard")
    assert status == 200, body
    names = [e["hardware"]["cpu"]["name"] for e in json.loads(body)["entries"]]
    assert names == ["Keeper CPU"]

    # Even if payloads vanish on every retry (continuous deletes), never raise KeyError.
    monkeypatch.setattr(store, "_payloads", lambda _ids: {})
    assert store.groups() == []


def test_page_and_api_offer_the_source_under_the_agpl(monkeypatch):
    """AGPL-3.0 section 13: people who use the board over the network get its source."""
    monkeypatch.delenv("LOCALSR_LEADERBOARD_SOURCE", raising=False)
    page = lb.render_page([])
    assert "GNU AGPL v3" in page
    assert f'<a href="{lb.SOURCE_DEFAULT.removeprefix("https:")}">Its source code</a>' in page
    deployed = "https://github.com/HerRei/local-upscale/tree/0123abcd/packaging/hosting/leaderboard"
    monkeypatch.setenv("LOCALSR_LEADERBOARD_SOURCE", deployed)
    assert lb.source_url() == deployed
    assert deployed.removeprefix("https:") in lb.render_page([])
    # Anything but a plain https URL falls back to the default instead of reaching the page.
    monkeypatch.setenv("LOCALSR_LEADERBOARD_SOURCE", 'javascript:alert(1)"')
    assert lb.source_url() == lb.SOURCE_DEFAULT
    root = Path(lb.__file__).resolve().parent
    snippet = (root / "Caddyfile.leaderboard.snippet").read_text(encoding="utf-8")
    assert "/source" in snippet.split("@paths not path", 1)[1].split("\n", 1)[0]
    unit = (root / "localsr-leaderboard.service").read_text(encoding="utf-8")
    assert (
        "Environment=LOCALSR_LEADERBOARD_SOURCE=https://github.com/HerRei/local-upscale/tree/"
        in unit
    )


def test_client_uses_last_x_forwarded_for_header_and_accepts_ipv4_mapped_loopback(
    served,
):
    import email.message
    import http.client
    from urllib.parse import urlsplit

    app, base = served
    parsed = urlsplit(base)
    statuses = []
    for i in range(4):
        body = json.dumps(make(f"Multi XFF CPU {i}", 1 + i / 10)).encode("utf-8")
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        conn.putrequest("POST", "/v1/submissions")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(len(body)))
        conn.putheader("X-Forwarded-For", f"198.51.100.{10 + i}")
        conn.putheader("X-Forwarded-For", "203.0.113.99")
        conn.endheaders()
        conn.send(body)
        resp = conn.getresponse()
        resp.read()
        statuses.append(resp.status)
        conn.close()
    assert statuses == [200, 200, 200, 429]

    handler_cls = lb.make_handler(app)
    dummy = handler_cls.__new__(handler_cls)
    dummy.client_address = ("::ffff:127.0.0.1", 54321)
    msg = email.message.Message()
    msg.add_header("X-Forwarded-For", "198.51.100.7")
    msg.add_header("X-Forwarded-For", "203.0.113.42")
    dummy.headers = msg
    assert dummy.client() == "203.0.113.42"


def test_negative_zero_normalizes_to_positive_zero_for_dedup(tmp_path):
    pos = make("Zero CV CPU")
    for w in pos["workloads"]:
        w["cv_percent"] = 0.0
    pos["integrity"]["max_cv_percent"] = 0.0
    neg = copy.deepcopy(pos)
    for w in neg["workloads"]:
        w["cv_percent"] = -0.0
    neg["integrity"]["max_cv_percent"] = -0.0

    v_pos = lb.validate(pos)
    v_neg = lb.validate(neg)
    assert lb.fingerprint(v_pos) == lb.fingerprint(v_neg)
    store = lb.Store(tmp_path / "negzero.sqlite3")
    assert store.add(v_pos, 1_790_000_000) == "added"
    assert store.add(v_neg, 1_790_000_001) == "duplicate"


def test_group_key_separates_discrete_gpu_vram_variants_and_recomputes_on_startup(
    tmp_path,
):
    rtx_8 = windows_pc("Intel Core i5-12400F", 1.0, gpu="NVIDIA GeForce RTX 3060")
    rtx_8["hardware"]["gpu"]["vram_gb"] = 8
    rtx_12 = windows_pc("Intel Core i5-12400F", 1.15, gpu="NVIDIA GeForce RTX 3060")
    rtx_12["hardware"]["gpu"]["vram_gb"] = 12
    v8 = lb.validate(rtx_8)
    v12 = lb.validate(rtx_12)
    assert lb.group_key(v8) != lb.group_key(v12)

    db_path = tmp_path / "vram.sqlite3"
    store = lb.Store(db_path)
    assert store.add(v8, 1_790_000_000) == "added"
    assert store.add(v12, 1_790_000_001) == "added"
    assert len(store.groups()) == 2
    labels = {lb.combo_of(g["sub"]["hardware"]) for g in store.groups()}
    assert any("(8 GB)" in label for label in labels)
    assert any("(12 GB)" in label for label in labels)

    # Simulate pre-upgrade rows sharing a legacy vram-less group_key, then reopen Store.
    store.db.execute("UPDATE submissions SET group_key='legacy-shared-key'")
    reopened = lb.Store(db_path)
    assert len(reopened.groups()) == 2
    stored_keys = {
        row[0] for row in reopened.db.execute("SELECT group_key FROM submissions").fetchall()
    }
    assert stored_keys == {lb.group_key(v8), lb.group_key(v12)}
