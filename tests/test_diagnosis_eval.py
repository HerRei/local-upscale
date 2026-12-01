"""The photo check's evaluation script: its statistics, the manifest it shares with the labelling
page, the synthetic ladder's labels, and gates 7.1 and 7.2 deciding pass or fail."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "diagnosis_eval", ROOT / "scripts" / "diagnosis_eval.py"
)
evaluation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluation)


def test_ranks_share_ties_and_spearman_matches_known_values():
    assert evaluation.ranks([10, 20, 20, 30]).tolist() == [1.0, 2.5, 2.5, 4.0]
    assert evaluation.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert evaluation.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    # 1 - 6 * sum(d^2) / (n (n^2 - 1)) without ties: d = (0, -1, 1, 0, 0) -> 0.9.
    assert evaluation.spearman([1, 2, 3, 4, 5], [1, 3, 2, 4, 5]) == pytest.approx(0.9)


def test_auroc_counts_ties_as_half():
    assert evaluation.auroc([0.1, 0.2, 0.8, 0.9], [False, False, True, True]) == 1.0
    assert evaluation.auroc([0.5, 0.5], [False, True]) == 0.5
    assert evaluation.auroc([0.9, 0.1], [False, True]) == 0.0
    assert math.isnan(evaluation.auroc([0.1], [True]))


def test_anchor_levels():
    assert [evaluation.level_of(v, (2.0, 5.0, 10.0)) for v in (0, 1.9, 2, 5, 9.9, 10, 30)] == [
        "none",
        "none",
        "slight",
        "clear",
        "clear",
        "strong",
        "strong",
    ]
    assert [
        evaluation.level_of(q, (90, 70, 40), descending=True)
        for q in (100, 90, 89, 70, 69, 40, 39, 5)
    ] == [
        "none",
        "none",
        "slight",
        "slight",
        "clear",
        "clear",
        "strong",
        "strong",
    ]


def test_leave_one_out_distances_hold_the_other_draws():
    scene = np.full((64, 64, 3), 128, dtype=np.uint8)
    noise_only = evaluation.render(scene, {"noise": {"kind": "gauss", "sigma": 6}}, seed=1)
    assert noise_only["loo"]["jpeg"] == 0.0
    assert noise_only["loo_rms"]["noise"] == pytest.approx(6.0, rel=0.1)
    assert 0.0 < noise_only["loo"]["noise"] < 1.0
    assert noise_only["labels"] == {"noise": "clear", "jpeg": "none"}
    again = evaluation.render(scene, {"noise": {"kind": "gauss", "sigma": 6}}, seed=1)
    assert np.array_equal(again["pixels"], noise_only["pixels"])
    jpeg_only = evaluation.render(scene, {"steps": [{"op": "jpeg", "quality": 30}]}, seed=1)
    assert jpeg_only["loo"]["noise"] == 0.0 and jpeg_only["labels"]["jpeg"] == "strong"
    assert evaluation.ssim_distance(scene, scene) == 0.0
    resized = evaluation.render(
        scene, {"steps": [{"op": "jpeg", "quality": 30}, {"op": "resize", "factor": 0.5}]}, seed=1
    )
    assert "jpeg" not in resized["labels"] and resized["pixels"].shape[:2] == (32, 32)


def write_manifest(folder: Path, items: list[dict], header: dict | None = None) -> Path:
    lines = [json.dumps(header)] if header else []
    lines += [json.dumps(item) for item in items]
    path = folder / "manifest.jsonl"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_the_manifest_resolves_files_and_refuses_repeated_ids(tmp_path):
    item = {"id": "a", "file": "a.png", "scene": "s", "split": "fit", "set": "synthetic"}
    header, items = evaluation.read_manifest(
        write_manifest(tmp_path, [item], {"manifest": 1, "name": "x"})
    )
    assert header["name"] == "x" and items[0]["path"] == str(tmp_path / "a.png")
    with pytest.raises(ValueError, match="repeat"):
        evaluation.read_manifest(write_manifest(tmp_path, [item, item]))
    with pytest.raises(ValueError, match="scene"):
        evaluation.read_manifest(
            write_manifest(tmp_path, [{"id": "b", "file": "b.png", "split": "fit", "set": "mix"}])
        )


def payload(
    noise: float, jpeg: float, *, sure: bool = True, level_noise: str | None = None
) -> dict:
    def level(value):
        return (
            "strong"
            if value >= 0.7
            else "clear"
            if value >= 0.45
            else "slight"
            if value >= 0.2
            else "none"
        )

    return {
        "defects": {
            "noise": {"severity": noise, "level": level_noise or level(noise), "sure": sure},
            "jpeg": {"severity": jpeg, "level": level(jpeg), "sure": sure},
        }
    }


def test_gate_71_passes_a_faithful_ranking_and_fails_false_clean_findings():
    rows = []
    for _ in range(50):
        rows.append(
            (
                {
                    "set": "synthetic",
                    "loo": {"noise": 0.0, "jpeg": 0.0},
                    "labels": {"noise": "none", "jpeg": "none"},
                },
                payload(0.0, 0.0),
            )
        )
    for k in range(1, 51):
        item = {
            "set": "synthetic",
            "loo": {"noise": float(k), "jpeg": float(k)},
            "labels": {"noise": "clear"},
        }
        rows.append((item, payload(k / 51, k / 60)))
    passed, result = evaluation.gate_71(rows)
    assert result["noise_spearman_loo"]["value"] == pytest.approx(1.0)
    assert result["clean_without_sure_finding"]["count"] == "50/50"
    assert passed
    # One clean picture of 50 with a sure finding is 98 %, which passes; two are not.
    rows[0] = (rows[0][0], payload(0.5, 0.0))
    assert evaluation.gate_71(rows)[0]
    rows[1] = (rows[1][0], payload(0.0, 0.5))
    passed, result = evaluation.gate_71(rows)
    assert result["clean_without_sure_finding"]["value"] == pytest.approx(48 / 50)
    assert not passed
    # A finding that is not sure does not count against a clean picture.
    rows[1] = (rows[1][0], payload(0.0, 0.5, sure=False))
    assert evaluation.gate_71(rows)[0]
    # Severities that do not follow the label fail the ranking.
    flipped = [
        (item, payload(1 - p["defects"]["noise"]["severity"], p["defects"]["jpeg"]["severity"]))
        for item, p in rows[50:]
    ]
    passed, result = evaluation.gate_71(rows[:50] + flipped)
    assert not result["noise_spearman_loo"]["pass"] and not passed


def test_gate_72_ladders_mix_lookalikes_and_unseen_devices():
    rows = []
    for iso, severity in ((100, 0.0), (400, 0.1), (1600, 0.3), (6400, 0.8)):
        rows.append(
            (
                {"set": "ladder", "split": "validation", "ladder": {"id": "L", "iso": iso}},
                payload(severity, 0.0),
            )
        )
    for k in range(20):
        noisy = k % 2 == 0
        item = {
            "set": "mix",
            "split": "sealed" if k >= 10 else "tuning",
            "device": "phone-b" if k >= 10 else "phone-a",
            "route": "camera-jpeg",
            "labels": {"noise": "clear" if noisy else "none", "jpeg": "none"},
        }
        rows.append((item, payload(0.6 if noisy else 0.1, 0.0)))
    for _ in range(19):
        rows.append(
            (
                {"set": "lookalike", "split": "validation", "lookalike": "noise"},
                payload(0.3, 0.0, sure=False),
            )
        )
    rows.append(
        ({"set": "lookalike", "split": "validation", "lookalike": "noise"}, payload(0.5, 0.0))
    )
    seen = {"device": {"phone-a"}, "route": {"camera-jpeg"}}
    passed, result = evaluation.gate_72(rows, seen)
    assert result["ladders_rise"]["count"] == "3/3"
    assert result["mix_auroc_noise"]["value"] == 1.0
    assert result["mix_auroc_noise"]["unseen_sealed"]["device:phone-b"]["pass"]
    assert result["lookalike_noise"]["count"] == "1/20" and result["lookalike_noise"]["pass"]
    assert passed
    # A falling ladder step and a second sure look-alike fail the gate.
    rows[3] = (rows[3][0], payload(0.2, 0.0))
    rows[-2] = (rows[-2][0], payload(0.5, 0.0))
    passed, result = evaluation.gate_72(rows, seen)
    assert (
        not result["ladders_rise"]["pass"] and not result["lookalike_noise"]["pass"] and not passed
    )


def test_gate_72_without_real_pictures_does_not_pass():
    passed, result = evaluation.gate_72([], {"device": set(), "route": set()})
    assert not passed and "No ladder" in result["note"]


def test_measure_resumes_from_its_cache(tmp_path, monkeypatch):
    picture = np.random.default_rng(0).integers(60, 200, (300, 300, 3), dtype=np.uint8)
    for name in ("a", "b"):
        Image.fromarray(picture).save(tmp_path / f"{name}.png")
    items = [
        {"id": n, "file": f"{n}.png", "scene": n, "split": "fit", "set": "synthetic"}
        for n in ("a", "b")
    ]
    manifest = write_manifest(tmp_path, items)
    _, items = evaluation.read_manifest(manifest)
    cache = tmp_path / "cache.jsonl"
    evaluation.measure_all(manifest, items[:1], cache)
    calls = []
    real = evaluation.diagnosis.measure_photo
    monkeypatch.setattr(
        evaluation.diagnosis,
        "measure_photo",
        lambda path, **k: calls.append(path) or real(path, **k),
    )
    records = evaluation.measure_all(manifest, items, cache)
    assert calls == [items[1]["path"]] and set(records) == {"a", "b"}
    rows = evaluation.assessed(items, records, evaluation.diagnosis.load_calibration())
    direct = evaluation.diagnosis.check_photo(items[0]["path"])
    direct.pop("elapsed_seconds")
    assert rows[0][1] == direct


def test_ap_data_real_manifest_is_read_as_it_is(tmp_path):
    rows = [
        {
            "schema": "localsr-autopilot-real/1",
            "id": "a",
            "path": "a.jpg",
            "sha256": "0" * 64,
            "size": 1,
            "set": "everyday",
            "scene": "kitchen",
            "device": "phone",
            "capture": "IMG_1",
            "lineage": ["camera"],
            "route": "camera",
            "iso": 800,
            "labels": {"noise": "clear", "jpeg": "none"},
            "rater": "owner",
            "note": "",
            "split": "tuning",
        },
        {
            "schema": "localsr-autopilot-real/1",
            "id": "b",
            "path": "b.jpg",
            "sha256": "0" * 64,
            "size": 1,
            "set": "ladder",
            "scene": "tripod-a",
            "device": "camera",
            "capture": "B",
            "lineage": ["camera"],
            "route": "camera",
            "iso": 3200,
            "labels": {"noise": "strong", "jpeg": "none"},
            "rater": "owner",
            "note": "",
            "split": "validation",
        },
        {
            "schema": "localsr-autopilot-real/1",
            "id": "c",
            "path": "c.jpg",
            "sha256": "0" * 64,
            "size": 1,
            "set": "lookalike",
            "scene": "gravel",
            "device": "camera",
            "capture": "C",
            "lineage": ["camera"],
            "route": "camera",
            "iso": 100,
            "labels": {"noise": "none", "jpeg": "slight"},
            "rater": "owner",
            "note": "",
            "split": "sealed",
        },
    ]
    _, items = evaluation.read_manifest(write_manifest(tmp_path, rows))
    assert [i["set"] for i in items] == ["mix", "ladder", "lookalike"]
    assert items[0]["path"] == str(tmp_path / "a.jpg")
    assert items[1]["ladder"] == {"id": "tripod-a", "iso": 3200}
    sure_noise = payload(0.5, 0.0)
    passed, result = evaluation.gate_72([(items[2], sure_noise)], {"device": set(), "route": set()})
    assert result["lookalike_noise"]["count"] == "1/1" and not passed
    assert "lookalike_jpeg" not in result


def test_fit_with_a_model_writes_its_calibration_entry_and_keeps_the_rules(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "diagnosis_tests", ROOT / "tests" / "test_diagnosis.py"
    )
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)
    data = helpers.tiny_onnx(helpers.WEIGHTS)
    model = tmp_path / "localsr_diagnosis_fit.onnx"
    model.write_bytes(data)
    sha256 = __import__("hashlib").sha256(data).hexdigest()
    items = []
    # The tiny model reads noise as the mean red: label the redder pictures noisier.
    for k, (red, level) in enumerate(
        [(20, "none")] * 6 + [(90, "slight")] * 6 + [(150, "clear")] * 6 + [(230, "strong")] * 6
    ):
        path = tmp_path / f"p{k}.png"
        Image.fromarray(helpers.coloured(red + k % 6, 20, size=(300, 240))).save(path)
        items.append(
            {
                "id": f"p{k}",
                "file": path.name,
                "scene": f"s{k % 6}",
                "split": "fit",
                "set": "synthetic",
                "labels": {"noise": level, "jpeg": "none"},
                "loo": {"noise": red / 255, "jpeg": 0.0},
            }
        )
    manifest = write_manifest(tmp_path, items, {"manifest": 1, "name": "tiny"})
    out = tmp_path / "calibration.json"
    out.write_text(evaluation.diagnosis.CALIBRATION_PATH.read_text())
    code = evaluation.main(
        [
            "fit",
            "--manifest",
            str(manifest),
            "--model",
            str(model),
            "--sha256",
            sha256,
            "--out",
            str(out),
        ]
    )
    assert code == 0
    written = json.loads(out.read_text())
    shipped = json.loads(evaluation.diagnosis.CALIBRATION_PATH.read_text())
    assert written["rules"] == shipped["rules"] and written["sure"] == shipped["sure"]
    calibration = evaluation.diagnosis.calibration_from(written)
    knots = calibration.network[sha256]["curves"]["noise"]
    # The curve's level boundaries fall between the label groups' raw readings (red / 255).
    assert 25 / 255 < knots[1][0] < 90 / 255 < knots[2][0] < 150 / 255 < knots[3][0] < 230 / 255
    assert written["network_fitted"][sha256]["data"]["pictures"] == 24


def test_fit_for_jpeg_alone_refits_its_part_and_keeps_the_noise_part(tmp_path):
    rng = np.random.default_rng(3)
    base = np.kron(rng.integers(40, 200, (16, 16, 3)), np.ones((16, 16, 1))).astype(np.uint8)
    items = []
    for k, (quality, level) in enumerate(
        [(95, "none")] * 6 + [(80, "slight")] * 6 + [(50, "clear")] * 6 + [(15, "strong")] * 6
    ):
        path = tmp_path / f"p{k}.jpg"
        Image.fromarray(base).save(path, quality=quality)
        items.append(
            {
                "id": f"p{k}",
                "file": path.name,
                "scene": f"s{k % 6}",
                "split": "tuning",
                "set": "synthetic",
                "labels": {"noise": "none", "jpeg": level},
                "loo": {"noise": 0.0, "jpeg": (100 - quality) / 100},
                "recipe": {"saves": [{"codec": "jpeg", "quality": quality}]},
            }
        )
    assert evaluation.jpeg_qualities(items[0]["recipe"]) == [95]
    assert evaluation.jpeg_qualities({"steps": [{"op": "jpeg", "quality": 30}]}) == [30]
    assert evaluation.jpeg_qualities({"saves": [{"codec": "heic", "quality": 80}]}) == []
    manifest = write_manifest(tmp_path, items, {"manifest": 1, "name": "tiny jpeg"})
    out = tmp_path / "calibration.json"
    code = evaluation.main(
        [
            "fit",
            "--manifest",
            str(manifest),
            "--split",
            "tuning",
            "--defect",
            "jpeg",
            "--version",
            "c9",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    written = json.loads(out.read_text())
    shipped = json.loads(evaluation.diagnosis.CALIBRATION_PATH.read_text())
    assert written["calibration"] == "c9"
    assert written["rules"]["noise"] == shipped["rules"]["noise"]
    assert written["rules"]["jpeg"]["knots"] != shipped["rules"]["jpeg"]["knots"]
    for key in ("margin", "noise_spread", "texture_ratio"):
        assert written["sure"][key] == shipped["sure"][key]
    assert written["fitted"]["defects"] == ["jpeg"]
    assert written["fitted"]["noise_kept_from"] == shipped["calibration"]
    assert written["fitted"]["data"]["pictures"] == 24
    assert "noise_spearman_loo" not in written["fitted"]["on_fit_data"]
    assert written["fitted_noise"] == shipped.get("fitted_noise", shipped["fitted"])
    assert "/Users/" not in out.read_text()
    evaluation.diagnosis.calibration_from(written)


def test_the_ladder_report_skips_pictures_without_a_route():
    item = {"id": "a", "scene": "s", "set": "synthetic", "labels": {}, "path": "a.png"}
    report = evaluation.ladder_report([(item, payload(0.1, 0.1))])
    assert report["monotone_steps"] == {"gauss": "0/0", "camera": "0/0", "jpeg": "0/0"}


def test_speed_times_a_model_and_its_own_run(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location(
        "diagnosis_tests_speed", ROOT / "tests" / "test_diagnosis.py"
    )
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)
    data = helpers.tiny_onnx(helpers.WEIGHTS)
    model = tmp_path / "localsr_diagnosis_speed.onnx"
    model.write_bytes(data)
    sha256 = __import__("hashlib").sha256(data).hexdigest()
    photo = tmp_path / "photo.png"
    Image.fromarray(helpers.scene(400, 300)).save(photo)
    with helpers.calibrated(sha256):
        code = evaluation.main(
            [
                "speed",
                str(photo),
                "--repeat",
                "2",
                "--cold",
                "0",
                "--model",
                str(model),
                "--sha256",
                sha256,
            ]
        )
    assert code == 0
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["candidate"] == f"N {sha256[:12]}"
    assert (
        line["network_run_median_s"] > 0 and line["warm_median_s"] >= line["network_run_median_s"]
    )
