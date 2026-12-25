"""The catalog's ``relative_time``: the combining script and the catalog's hold on its values."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from localsr.core.model_catalog import MODEL_CATALOG

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "scripts" / "model_examples"
SPEC = importlib.util.spec_from_file_location(
    "combine_relative_time", FOLDER / "combine_relative_time.py"
)
assert SPEC and SPEC.loader
combine_script = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = combine_script
SPEC.loader.exec_module(combine_script)


def mac_file(**models: dict) -> dict:
    return {
        "device": "test Mac",
        "reference_median_s_per_mp": {"mps": 1.0, "mps+coreml": 0.5},
        "models": {
            "realesrgan_x4plus": {"mps": {"median_s_per_mp": 1.0, "runs": [1.0, 1.0, 1.0]}},
            **{
                name: {
                    backend: {"median_s_per_mp": value, "runs": [value] * 3}
                    for backend, value in backends.items()
                }
                for name, backends in models.items()
            },
        },
    }


def amd_lines(**seconds: list[float]) -> list[str]:
    rows = {"realesrgan_x4plus": [2.0, 2.0, 2.0], **seconds}
    return [
        json.dumps({"model_id": name, "backend": "cuda", "run": n, "seconds_per_mp": value})
        for name, values in rows.items()
        for n, value in enumerate(values, 1)
    ]


def test_the_result_is_the_geometric_mean_of_the_two_ratios_to_two_figures() -> None:
    # The reference takes 2 s/MP on the AMD card. Mac ratio 3.0 and AMD ratio 1.5 give
    # sqrt(4.5) = 2.1; Mac 2.0 and AMD 2.0 give 2.0.
    result = combine_script.combine(
        mac_file(a={"mps": 2.0}, b={"mps": 3.0}),
        amd_lines(a=[4.0, 4.0, 4.0], b=[3.0, 3.0, 3.0]),
    )["models"]
    assert result["a"]["mps"] == 2.0 and result["a"]["rocm"] == 2.0
    assert result["a"]["relative_time"] == 2.0 and result["a"]["reason"] == ""
    assert result["b"]["relative_time"] == 2.1


def test_the_reference_is_one_and_the_reference_ratios_are_the_medians_of_its_runs() -> None:
    lines = amd_lines(a=[1.0, 1.0, 1.0])
    lines += [
        json.dumps({"model_id": "realesrgan_x4plus", "backend": "cuda", "seconds_per_mp": 100})
    ]
    # Four reference runs 2, 2, 2, 100: the median is 2.
    result = combine_script.combine(mac_file(a={"mps": 1.0}), lines)["models"]
    assert result["realesrgan_x4plus"]["relative_time"] == 1.0
    assert result["a"]["rocm"] == 0.5


def test_ratios_more_than_twice_apart_keep_zero_with_the_reason() -> None:
    result = combine_script.combine(
        mac_file(far={"mps": 10.0}, edge={"mps": 2.0}),
        amd_lines(far=[2.0, 2.0, 2.0], edge=[2.0, 2.0, 2.0]),
    )["models"]
    assert result["far"]["relative_time"] == 0.0
    assert "differ by 10.0x" in result["far"]["reason"]
    # Exactly twice apart still counts (the rule says "more than 2x"): sqrt(2 * 1) = 1.4.
    assert result["edge"]["relative_time"] == 1.4


def test_a_model_measured_on_one_device_keeps_zero() -> None:
    result = combine_script.combine(
        mac_file(mac_only={"mps": 1.0}),
        amd_lines(amd_only=[2.0, 2.0, 2.0]),
        expected=["nowhere"],
    )["models"]
    assert result["mac_only"]["relative_time"] == 0.0 and "Mac only" in result["mac_only"]["reason"]
    assert (
        result["amd_only"]["relative_time"] == 0.0
        and "AMD GPU only" in result["amd_only"]["reason"]
    )
    assert result["nowhere"]["relative_time"] == 0.0
    assert "neither" in result["nowhere"]["reason"] or "either" in result["nowhere"]["reason"]


def test_the_neural_engine_values_are_never_used() -> None:
    # Only a Core ML value: the Mac has no PyTorch value, so the model has no Mac ratio.
    result = combine_script.combine(
        mac_file(coreml_only={"mps+coreml": 1.0}, both={"mps": 3.0, "mps+coreml": 100.0}),
        amd_lines(coreml_only=[2.0, 2.0, 2.0], both=[6.0, 6.0, 6.0]),
    )["models"]
    assert result["coreml_only"]["mps"] is None and result["coreml_only"]["relative_time"] == 0.0
    assert result["both"]["mps"] == 3.0 and result["both"]["relative_time"] == 3.0


def test_runs_on_the_cpu_do_not_count_as_a_rocm_ratio() -> None:
    lines = amd_lines()
    lines.append(json.dumps({"model_id": "slow", "backend": "cpu", "seconds_per_mp": 50.0}))
    result = combine_script.combine(mac_file(slow={"mps": 1.0}), lines)["models"]
    assert result["slow"]["rocm"] is None and result["slow"]["relative_time"] == 0.0
    assert "cpu" in result["slow"]["reason"]


def test_an_amd_file_without_the_reference_is_refused() -> None:
    with pytest.raises(SystemExit):
        combine_script.combine(
            mac_file(a={"mps": 1.0}),
            [json.dumps({"model_id": "a", "backend": "cuda", "seconds_per_mp": 1.0})],
        )


def test_the_command_writes_the_file(tmp_path: Path) -> None:
    mac = tmp_path / "mac.json"
    mac.write_text(json.dumps(mac_file(a={"mps": 2.0})), encoding="utf-8")
    amd = tmp_path / "amd.jsonl"
    amd.write_text("\n".join(amd_lines(a=[4.0, 4.0, 4.0])) + "\n", encoding="utf-8")
    out = tmp_path / "out.json"
    assert combine_script.main([str(amd), "--mac", str(mac), "--out", str(out)]) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["models"]["a"]["relative_time"] == 2.0
    # The shipped catalog's measurable models are all listed, measured or not.
    assert "hat_s_x4" in written["models"]


def test_a_step_model_and_colouriser_have_no_megapixel_speed() -> None:
    tiled = {m.model_id for m in MODEL_CATALOG if combine_script.has_megapixel_speed(m)}
    assert {"hat_s_x4", "realesrgan_x4plus", "fbcnn_color", "denoise_realplksr_1x"} <= tiled
    assert not tiled & {"ddcolor_modelscope", "birefnet_general", "migan", "cidnet_lowlight"}
    assert not combine_script.has_megapixel_speed(
        SimpleNamespace(stage="upscale", architecture="DDColor")
    )


# The catalog and relative_time.json stay one table. A model with a megapixel speed has a value
# above 0 unless relative_time.json lists it with a reason (the 2x rule, one device only); a
# model that is new has no entry, so it fails until it is measured or listed.
def shipped() -> dict:
    return json.loads((FOLDER / "relative_time.json").read_text(encoding="utf-8"))["models"]


def test_every_model_with_a_megapixel_speed_has_a_relative_time_or_a_listed_reason() -> None:
    table = shipped()
    for model in MODEL_CATALOG:
        if not combine_script.has_megapixel_speed(model):
            continue
        entry = table.get(model.model_id)
        assert entry is not None, f"{model.model_id}: not in relative_time.json; measure it"
        if model.relative_time > 0:
            continue
        assert entry["relative_time"] == 0.0 and entry["reason"].strip(), (
            f"{model.model_id} has relative_time 0 without a reason in relative_time.json"
        )


def test_the_catalog_carries_the_values_of_relative_time_json() -> None:
    table = shipped()
    by_id = {model.model_id: model for model in MODEL_CATALOG}
    for model_id, entry in table.items():
        if model_id in by_id:
            assert by_id[model_id].relative_time == entry["relative_time"], model_id
    assert by_id["realesrgan_x4plus"].relative_time == 1.0


def test_only_models_with_a_megapixel_speed_carry_a_relative_time() -> None:
    for model in MODEL_CATALOG:
        if not combine_script.has_megapixel_speed(model):
            assert model.relative_time == 0.0, model.model_id


def test_nafnet_sidd_has_both_devices_measured_and_the_catalog_carries_their_mean() -> None:
    """Measured on 30 November 2026: the Mac (MPS, Neural Engine off) ratio 6.76 and the AMD
    ratio 6.39 are within 2x, so the catalog has their geometric mean, 6.6."""
    entry = shipped()["nafnet_sidd_width64"]
    assert entry["mps_runs"] == 3 and entry["rocm_runs"] == 3 and entry["reason"] == ""
    assert entry["mps"] == pytest.approx(6.76, abs=0.01)
    assert entry["rocm"] == pytest.approx(6.39, abs=0.01)
    by_id = {model.model_id: model for model in MODEL_CATALOG}
    assert by_id["nafnet_sidd_width64"].relative_time == 6.6 == entry["relative_time"]


def test_denoise_realplksr_relative_time_reflects_shared_tile_statistics() -> None:
    """Measured after enabling shared_tile_statistics on a 16 GB M1 Pro (5 MP, halo=32)."""
    entry = shipped()["denoise_realplksr_1x"]
    assert entry["mps"] == pytest.approx(14.6, abs=0.1)
    assert entry["mps_runs"] == 3 and entry["reason"] == ""
    by_id = {model.model_id: model for model in MODEL_CATALOG}
    assert by_id["denoise_realplksr_1x"].relative_time == 14.0 == entry["relative_time"]


def test_anime_and_illustration_small_share_the_photo_small_ratio() -> None:
    """Same PULSE-64x8 network and bench profile as LocalSR Photo S, so the same 0.075."""
    by_id = {model.model_id: model for model in MODEL_CATALOG}
    quick = by_id["localsr_quick_x4_v1"].relative_time
    assert quick == 0.075
    for model_id in ("localsr_anime_x4_v1", "localsr_illustration_x4_v1"):
        assert by_id[model_id].relative_time == quick == shipped()[model_id]["relative_time"]
