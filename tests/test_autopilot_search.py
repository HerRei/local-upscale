"""The planner's search (scripts/autopilot_search.py): pictures, judges, scoring, the table and the
pipeline from a picture to the exporter, with small random networks in place of the models."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


search = _load("autopilot_search")
export = sys.modules["export_autopilot"]


def _source(path: Path, size: tuple[int, int] = (1200, 1100), seed: int = 3) -> Path:
    """A clean textured picture: a smooth gradient with soft blobs."""
    rng = np.random.default_rng(seed)
    width, height = size
    x = np.linspace(30, 220, width, dtype=np.float32)[None, :, None]
    y = np.linspace(0, 40, height, dtype=np.float32)[:, None, None]
    blobs = rng.normal(0, 1, (height // 16, width // 16, 3)).astype(np.float32)
    blobs = np.asarray(
        Image.fromarray(((blobs * 40) + 128).clip(0, 255).astype(np.uint8)).resize(
            (width, height), Image.Resampling.BICUBIC
        )
    ).astype(np.float32)
    pixels = 0.6 * (x + y) + 0.4 * blobs
    Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8)).save(path)
    return path


# Pictures ---------------------------------------------------------------------------------


def test_a_picture_is_rendered_the_same_way_twice(tmp_path):
    source = _source(tmp_path / "s.png")
    recipe = dict(search.recipes())["q50"]
    first = search.render_picture(source, "s", "q50", recipe, 1, tmp_path / "a", 256)
    second = search.render_picture(source, "s", "q50", recipe, 1, tmp_path / "b", 256)
    assert first.path.read_bytes() == second.path.read_bytes()
    assert first.path.suffix == ".jpg" and first.area == second.area
    other = search.render_picture(source, "s", "q50", recipe, 2, tmp_path / "c", 256)
    assert other.path.read_bytes() != first.path.read_bytes()


def test_a_recipe_with_a_jpeg_save_leaves_a_real_jpeg_and_one_without_leaves_a_png(tmp_path):
    source = _source(tmp_path / "s.png")
    recipes = dict(search.recipes())
    jpeg = search.render_picture(source, "s", "q25", recipes["q25"], 0, tmp_path, 256)
    clean = search.render_picture(source, "s", "clean", recipes["clean"], 0, tmp_path, 256)
    with Image.open(jpeg.path) as image:
        assert image.format == "JPEG" and image.quantization
    with Image.open(clean.path) as image:
        assert image.format == "PNG"


def test_the_clean_cut_is_four_times_the_scene_so_a_reference_meets_each_size(tmp_path):
    source = _source(tmp_path / "s.png")
    picture = search.render_picture(source, "s", "clean", {}, 0, tmp_path, 256)
    with Image.open(picture.path) as degraded, Image.open(picture.clean) as clean:
        assert clean.size == (degraded.width * 4, degraded.height * 4)
        scene = np.asarray(degraded.convert("RGB"))
        cut = np.asarray(clean.convert("RGB"))
    # The scene is the cut reduced four times; reduced twice it is twice the scene's size.
    assert np.abs(search.reduce(cut, 4).astype(int) - scene.astype(int)).max() == 0
    assert search.reduce(cut, 2).shape[:2] == (scene.shape[0] * 2, scene.shape[1] * 2)
    assert search.reduce(cut, 1) is cut


def test_squares_lie_inside_the_picture_on_the_grid_and_are_the_same_every_time():
    places = search.crop_places(700, 520, 4, 256, seed=9)
    assert places == search.crop_places(700, 520, 4, 256, seed=9)
    assert len(places) == 4 and len(set(places)) == 4
    for x, y in places:
        assert 0 <= x <= 700 - 256 and 0 <= y <= 520 - 256
        assert x % 16 == 0 and y % 16 == 0
    assert search.crop_places(200, 300, 2, 256, seed=1) == []


# Judges and the score ---------------------------------------------------------------------


def test_the_judges_know_a_perfect_picture_and_a_known_error():
    rng = np.random.default_rng(1)
    picture = rng.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    assert search.psnr_y(picture, picture) == 100.0
    assert search.ssim_y(picture, picture) == pytest.approx(1.0, abs=1e-6)
    grey = np.full((32, 32, 3), 100, np.uint8)
    off = np.full((32, 32, 3), 110, np.uint8)
    assert search.psnr_y(grey, off) == pytest.approx(10 * np.log10(255**2 / 100), abs=1e-6)
    smooth = np.broadcast_to(np.linspace(40, 200, 64, dtype=np.uint8)[None, :, None], (64, 64, 3))

    def noisy(sigma: float) -> np.ndarray:
        values = smooth.astype(float) + rng.normal(0, sigma, smooth.shape)
        return np.clip(values, 0, 255).astype(np.uint8)

    assert search.ssim_y(smooth, noisy(5)) > search.ssim_y(smooth, noisy(25))
    assert search.ssim_y(smooth, noisy(25)) < 0.5


def test_the_score_is_the_mean_of_a_fidelity_vote_and_a_perceptual_vote():
    base = {"psnr_y": 30.0, "ssim_y": 0.8}
    # +1 dB is half a vote of 2 dB; +0.025 SSIM is half a vote of 0.05: both half, mean 0.5.
    assert search.score_of({"psnr_y": 31.0, "ssim_y": 0.825}, base) == pytest.approx(0.5)
    # Votes clip at one: a huge fidelity gain cannot outvote a perceptual loss.
    assert search.score_of({"psnr_y": 60.0, "ssim_y": 0.7}, base) == pytest.approx(0.0)
    assert search.score_of(base, base) == 0.0


def test_a_lower_better_judge_is_flipped_and_two_of_one_vote_are_averaged():
    base = {"psnr_y": 30.0, "lpips_alex": 0.30, "dists": 0.20}
    better = {"psnr_y": 30.0, "lpips_alex": 0.25, "dists": 0.20}
    # LPIPS -0.05 is a full vote, DISTS none: the perceptual vote is 0.5, the score 0.25.
    assert search.score_of(better, base) == pytest.approx(0.25)
    worse = {"psnr_y": 30.0, "lpips_alex": 0.35, "dists": 0.25}
    assert search.score_of(worse, base) == pytest.approx(-0.5)


def test_a_score_without_both_votes_is_refused():
    with pytest.raises(ValueError, match="fidelity judge and a perceptual judge"):
        search.score_of({"psnr_y": 31.0}, {"psnr_y": 30.0})


def test_the_deep_judges_say_what_to_install_when_they_are_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "lpips", None)
    with pytest.raises(SystemExit, match="lpips and DISTS_pytorch"):
        search.DeepJudges("cpu")(np.zeros((8, 8, 3), np.uint8), np.zeros((8, 8, 3), np.uint8))


def test_the_score_definition_names_the_judges_and_marks_a_smoke_run():
    text = search.score_definition("smoke", 0.02)
    assert "psnr_y/2" in text and "ssim_y/0.05" in text and "smoke judges" in text
    assert "smoke" not in search.score_definition("deep", 0.02)
    assert "lpips_alex/0.05" in search.score_definition("deep", 0.02)


# The table --------------------------------------------------------------------------------


def _pictures(levels: dict[str, tuple[str, str]]) -> dict:
    return {
        name: {
            "picture": name,
            "defects": {
                "noise": {"level": noise, "sure": True},
                "jpeg": {"level": jpeg, "sure": True},
            },
        }
        for name, (noise, jpeg) in levels.items()
    }


def _run(picture, plan, psnr, ssim, *, size=4, quality="best", x=0, y=0):
    row = {
        "picture": picture,
        "crop": {"x": x, "y": y, "size": 256},
        "quality": quality,
        "size": size,
        "plan": plan,
        "judges": {"psnr_y": psnr, "ssim_y": ssim},
    }
    if plan != search.BASELINE:
        fix, model_id, strength = plan.split("/")
        row.update({"fix": fix, "model_id": model_id, "strength": float(strength)})
    return row


def test_a_cell_is_the_mean_spread_and_share_of_the_pictures_in_it():
    plan = "noise/nafnet_sidd_width64/1"
    runs = []
    # Three pictures in one bin; the plan is +2 dB and +0.05 SSIM on two (score 1), equal on one.
    for name, better in (("a", True), ("b", True), ("c", False)):
        runs.append(_run(name, search.BASELINE, 30.0, 0.8))
        runs.append(_run(name, plan, 32.0 if better else 30.0, 0.85 if better else 0.8))
    pictures = _pictures({n: ("strong", "none") for n in "abc"})
    (cell,) = search.aggregate(runs, pictures, tie_margin=0.02)
    assert (cell["quality"], cell["size"], cell["noise"], cell["jpeg"]) == (
        "best",
        4,
        "strong",
        "none",
    )
    assert cell["fix"] == "noise" and cell["model_id"] == "nafnet_sidd_width64"
    assert cell["strength"] == 1.0 and cell["count"] == 3
    assert cell["gain"] == pytest.approx(2 / 3, abs=1e-4)
    assert cell["chance_helps"] == pytest.approx(2 / 3, abs=1e-4)
    assert cell["spread"] == pytest.approx(np.std([1, 1, 0]), abs=1e-4)


def test_squares_of_one_picture_count_once_and_bins_split_by_the_checks_levels():
    plan = "jpeg/fbcnn_color/0.7"
    runs = []
    for x in (0, 256):  # two squares of picture a: 1.0 and 0.0 average to one picture of 0.5
        runs.append(_run("a", search.BASELINE, 30.0, 0.8, x=x))
        runs.append(_run("a", plan, 32.0 if x == 0 else 30.0, 0.85 if x == 0 else 0.8, x=x))
    runs.append(_run("b", search.BASELINE, 30.0, 0.8))
    runs.append(_run("b", plan, 28.0, 0.7))
    pictures = _pictures({"a": ("none", "clear"), "b": ("slight", "clear")})
    cells = {(c["noise"], c["jpeg"]): c for c in search.aggregate(runs, pictures, 0.02)}
    assert cells[("none", "clear")]["count"] == 1
    assert cells[("none", "clear")]["gain"] == pytest.approx(0.5)
    assert cells[("slight", "clear")]["gain"] < 0
    assert cells[("slight", "clear")]["chance_helps"] == 0.0


def test_a_plan_run_without_its_baseline_is_not_scored():
    runs = [_run("a", "noise/m/1", 31.0, 0.9)]
    assert search.aggregate(runs, _pictures({"a": ("clear", "none")}), 0.02) == []


def _cell(plan, gain, chance, count=40, **fields):
    fix, model_id, strength = plan.split("/")
    return {
        "quality": "quick",
        "size": 4,
        "plan": plan,
        "fix": fix,
        "noise": "strong",
        "jpeg": "none",
        "gain": gain,
        "chance_helps": chance,
        "count": count,
        **fields,
    }


def test_the_price_of_time_is_the_smallest_that_keeps_the_added_cost_within_half_the_upscale():
    plans = {"noise/big/1": {"cost": 10.0}, "noise/small/1": {"cost": 2.0}}
    cells = [_cell("noise/big/1", 1.0, 0.9), _cell("noise/small/1", 0.6, 0.9)]
    # The 12 MP photo: the big fix costs 120, the small one 24. The limit is 0.5 x 400 = 200:
    # with no price of time the big one (gain 1.0) is taken at 120, which is within it.
    assert search.choose_lambda_quick(cells, plans, 400.0, 0.6) == 0.0
    # A limit of 100 forces the small fix: the price must make big's net fall below small's.
    lam = search.choose_lambda_quick(cells, plans, 200.0, 0.6)
    assert lam > 0
    big_net = 1.0 - lam * 120
    small_net = 0.6 - lam * 24
    assert small_net > big_net or big_net <= 0
    # And it is the smallest on the grid: a price a notch lower would still take the big one.
    smaller = lam / 1.05
    assert 1.0 - smaller * 120 > 0.6 - smaller * 24


def test_cells_of_fewer_pictures_than_the_exporters_minimum_take_no_part_in_the_price():
    plans = {"noise/big/1": {"cost": 10.0}}
    cells = [_cell("noise/big/1", 1.0, 0.9, count=export.MIN_COUNT - 1)]
    assert search.choose_lambda_quick(cells, plans, 10.0, 0.6) == 0.0


# The pipeline -----------------------------------------------------------------------------


def _small_run(tmp_path, monkeypatch, **overrides):
    sources = tmp_path / "sources"
    sources.mkdir()
    _source(sources / "one.png", seed=1)
    _source(sources / "two.png", size=(1100, 1000), seed=2)
    out = tmp_path / "out"
    arguments = [
        "run",
        "--sources",
        str(sources),
        "--out",
        str(out),
        "--stand-in",
        "--judges",
        "smoke",
        "--max-models",
        "1",
        "--scene-max",
        "320",
        "--crop",
        "96",
        "--sizes",
        "1,2",
        "--qualities",
        "quick",
        "--max-sources",
        "1",
        "--recipes",
        "clean,camera-22,q25",
    ]
    for name, value in overrides.items():
        arguments += [f"--{name.replace('_', '-')}", str(value)]
    monkeypatch.setenv("LOCALSR_WORK_DIR", str(tmp_path / "work"))
    assert search.main(arguments) == 0
    return out


def test_a_small_run_logs_every_plan_and_the_preset_and_the_table_passes_the_exporter(
    tmp_path, monkeypatch
):
    out = _small_run(tmp_path, monkeypatch)
    runs = search.read_log(out / search.LOG_NAME)
    plans = {r["plan"] for r in runs}
    assert search.BASELINE in plans
    # One model of each fix at three strengths, all complete at both sizes.
    assert len(plans) == 1 + 2 * 3
    for row in runs:
        assert set(row["judges"]) == {"psnr_y", "ssim_y"}
        assert row["baseline"] == ("localsr_quick_x4_v1" if row["size"] == 2 else "")
        assert row["recipe"] and "diag" in row and row["seconds"] >= 0
    pictures = search.read_log(out / search.PICTURES_NAME)
    assert {p["defects"]["noise"]["level"] for p in pictures} <= set(search.LEVELS)

    assert search.main(["table", "--out", str(out)]) == 0
    table = json.loads((out / search.TABLE_NAME).read_text(encoding="utf-8"))
    assert table["measured"] is False and table["stand_in"] is True
    assert "smoke judges" in table["score"]["definition"]
    assert table["cells"] and table["baselines"]

    # The exporter takes it into a host table once its minimum count is lowered to this run's size;
    # the committed table and the release check are not touched.
    monkeypatch.setattr(export, "MIN_COUNT", 1)
    built = export.build_table(table)
    assert built["measured"] is False
    assert export.table_problems(built) != [] or built["cells"]
    exported = tmp_path / "autopilot.json"
    exported.write_text(export.render(built), encoding="utf-8")
    assert export.release_problems(exported) != []


def test_a_run_that_stopped_resumes_without_repeating_a_run(tmp_path, monkeypatch):
    out = _small_run(tmp_path, monkeypatch)
    log = out / search.LOG_NAME
    lines = log.read_text(encoding="utf-8").splitlines()
    # A reset cut the log in the middle of a line and lost the tail.
    kept = lines[: len(lines) // 2]
    log.write_text("\n".join(kept) + "\n" + lines[len(kept)][:20], encoding="utf-8")
    sources = tmp_path / "sources"
    monkeypatch.setenv("LOCALSR_WORK_DIR", str(tmp_path / "work"))
    arguments = [
        "run", "--sources", str(sources), "--out", str(out), "--stand-in", "--judges", "smoke",
        "--max-models", "1", "--scene-max", "320", "--crop", "96", "--sizes", "1,2",
        "--qualities", "quick", "--max-sources", "1", "--recipes", "clean,camera-22,q25",
    ]  # fmt: skip
    assert search.main(arguments) == 0
    resumed = search.read_log(log)
    keys = [search.run_key(r) for r in resumed]
    assert len(keys) == len(set(keys)) == len(lines)


def test_the_table_of_a_stand_in_run_cannot_be_written_as_measured(tmp_path, monkeypatch):
    out = _small_run(tmp_path, monkeypatch)
    with pytest.raises(SystemExit, match="cannot be written as measured"):
        search.main(["table", "--out", str(out), "--measured"])


def test_the_exporter_refuses_a_stand_in_table_that_claims_to_be_measured():
    table = {"format": export.SEARCH_FORMAT, "measured": True, "stand_in": True}
    with pytest.raises(export.TableError, match="never measured"):
        export.build_table(table)


def test_the_release_check_still_blocks_the_committed_pilot_table():
    committed = ROOT / "desktop" / "src-tauri" / "resources" / "autopilot.json"
    if json.loads(committed.read_text(encoding="utf-8"))["measured"] is True:
        pytest.skip("the committed table is measured")
    assert export.release_problems(committed)


def test_a_diagnoser_of_a_network_needs_its_file_and_hash():
    with pytest.raises(SystemExit, match="--diag-model and --diag-sha256"):
        search.Diagnoser("hybrid")
    with pytest.raises(SystemExit, match="rules, network or hybrid"):
        search.Diagnoser("other")
    rules = search.Diagnoser("rules")
    assert rules.describe()["kind"] == "rules" and rules.fingerprint().startswith("rules-none-")


def test_the_hybrid_takes_the_networks_noise_and_the_rules_jpeg(monkeypatch, tmp_path):
    calls = []

    def measured(path, *, model_path=None, **_kwargs):
        calls.append(model_path)
        return model_path

    def assessed(measurement, _calibration):
        who = "network" if measurement else "rules"
        return {"defects": {"noise": {"from": who}, "jpeg": {"from": who}}}

    monkeypatch.setattr(search.diagnosis, "measure_photo", measured)
    monkeypatch.setattr(search.diagnosis, "assess", assessed)
    monkeypatch.setattr(search.diagnosis, "calibration_from", lambda document: document)
    calibration = tmp_path / "c.json"
    calibration.write_text("{}", encoding="utf-8")
    diagnoser = search.Diagnoser("hybrid", "/m.onnx", "AB" * 32, str(calibration))
    diagnoser.calibration = object()
    result = diagnoser.check(tmp_path / "x.jpg")
    assert result == {"noise": {"from": "network"}, "jpeg": {"from": "rules"}}
    assert calls == ["/m.onnx", None]
    assert diagnoser.model_sha256 == "ab" * 32


# Two-fix plans (6.1) ----------------------------------------------------------------------


def test_two_fix_fraction_selects_one_quarter_of_crops():
    assert [search.should_run_two_fix(i, 0.25) for i in range(8)] == [
        False,
        False,
        False,
        True,
        False,
        False,
        False,
        True,
    ]
    assert sum(search.should_run_two_fix(i, 0.25) for i in range(100)) == 25
    assert sum(search.should_run_two_fix(i, 0.25) for i in range(3)) == 0
    assert all(search.should_run_two_fix(i, 1.0) for i in range(4))
    assert not any(search.should_run_two_fix(i, 0.0) for i in range(4))


def test_two_fix_plans_run_on_a_quarter_of_crops_and_report_outside_the_user_menu(
    tmp_path, monkeypatch
):
    out = _small_run(
        tmp_path,
        monkeypatch,
        recipes="camera-22,q25",
        seeds="2",
        sizes="1,2",
    )
    runs = search.read_log(out / search.LOG_NAME)
    two_fix_rows = [r for r in runs if "+" in r["plan"]]
    single_fix_rows = [r for r in runs if "+" not in r["plan"] and r["plan"] != search.BASELINE]
    # 2 recipes * 2 seeds * 1 crop = 4 crops; 1/4 = 1 crop gets all 3*3 = 9 two-fix plans at 2 sizes.
    two_fix_crops = {(r["picture"], r["crop"]["x"], r["crop"]["y"]) for r in two_fix_rows}
    all_crops = {(r["picture"], r["crop"]["x"], r["crop"]["y"]) for r in runs}
    assert len(all_crops) == 4 and len(two_fix_crops) == 1
    assert len(two_fix_rows) == 9 * 2
    assert len({r["plan"] for r in single_fix_rows}) == 6
    for row in two_fix_rows:
        assert row["fix"] == "jpeg+noise"
        assert [s["fix"] for s in row["steps"]] == ["jpeg", "noise"]

    assert search.main(["table", "--out", str(out)]) == 0
    table = json.loads((out / search.TABLE_NAME).read_text(encoding="utf-8"))
    assert len(table["two_fix_cells"]) == 9 * 2
    assert all("+" not in c["fix"] for c in table["cells"])
    monkeypatch.setattr(export, "MIN_COUNT", 1)
    built = export.build_table(table)
    assert all("+" not in p["id"] for p in built["plans"])


# Whole-photo subset check (6.4) -----------------------------------------------------------


def test_whole_photo_subset_check_runs_real_jobs_and_gates_disagreeing_plans(tmp_path, monkeypatch):
    out = _small_run(tmp_path, monkeypatch, recipes="camera-22,q25", sizes="1,2")
    report = tmp_path / "whole-report.json"
    monkeypatch.setenv("LOCALSR_WORK_DIR", str(tmp_path / "work"))
    code = search.main(
        [
            "whole",
            "--out",
            str(out),
            "--stand-in",
            "--judges",
            "smoke",
            "--max-models",
            "1",
            "--max-pictures",
            "1",
            "--max-plans",
            "2",
            "--qualities",
            "quick",
            "--sizes",
            "1,2",
            "--min-spearman",
            "-1.0",
            "--tolerance",
            "2.0",
            "--report",
            str(report),
        ]
    )
    assert code == 0
    whole_runs = search.read_log(out / search.WHOLE_LOG_NAME)
    assert whole_runs
    summary = json.loads(report.read_text(encoding="utf-8"))
    assert summary["pass"] is True
    assert summary["compared_pictures"] == 1

    # A ranking flip beyond tie_margin flags the disagreeing plans and excludes them from table.
    crop_runs = [
        _run("p1", search.BASELINE, 30.0, 0.8),
        _run("p1", "noise/nafnet_sidd_width64/0.4", 31.0, 0.85),  # +0.75 on crops
        _run("p1", "noise/nafnet_sidd_width64/0.7", 30.2, 0.81),  # +0.15 on crops
        _run("p1", "noise/nafnet_sidd_width64/1", 30.0, 0.80),  # 0.00 on crops
    ]
    bad_whole = [
        _run("p1", search.BASELINE, 30.0, 0.8),
        _run("p1", "noise/nafnet_sidd_width64/0.4", 30.0, 0.80),  # 0.00 on whole
        _run("p1", "noise/nafnet_sidd_width64/0.7", 30.2, 0.81),  # +0.15 on whole
        _run("p1", "noise/nafnet_sidd_width64/1", 31.0, 0.85),  # +0.75 on whole (flipped!)
    ]
    check = search.check_whole_photo_agreement(
        crop_runs, bad_whole, tie_margin=0.02, min_spearman=0.8
    )
    assert check["pass"] is False
    assert check["flips"]
    assert "noise/nafnet_sidd_width64/0.4" in check["excluded_plans"]
    assert "noise/nafnet_sidd_width64/1" in check["excluded_plans"]

    # table --whole-report omits excluded plans' crop labels.
    bad_report = tmp_path / "bad-whole.json"
    bad_report.write_text(json.dumps(check), encoding="utf-8")
    (out / search.LOG_NAME).write_text(
        "\n".join(json.dumps(r) for r in crop_runs) + "\n", encoding="utf-8"
    )
    (out / search.PICTURES_NAME).write_text(
        json.dumps(_pictures({"p1": ("strong", "none")})["p1"]) + "\n", encoding="utf-8"
    )
    assert search.main(["table", "--out", str(out), "--whole-report", str(bad_report)]) == 0
    filtered = json.loads((out / search.TABLE_NAME).read_text(encoding="utf-8"))
    kept_plans = {export.plan_id(c["fix"], c["model_id"], c["strength"]) for c in filtered["cells"]}
    assert kept_plans == {"noise/nafnet_sidd_width64/0.7"}


# Blind-pair 2AFC score check (6.4, 7.3-7.4) -----------------------------------------------


def test_blind_score_check_reads_2afc_picks_fixture_and_beats_psnr_baseline(tmp_path):
    blind = _load("autopilot_blind_score")
    fixture = ROOT / "tests" / "fixtures" / "autopilot_2afc_picks.json"
    report = tmp_path / "blind-report.json"
    code = blind.main(["--picks", str(fixture), "--report", str(report)])
    assert code == 0
    summary = json.loads(report.read_text(encoding="utf-8"))
    assert summary["pass"] is True
    assert summary["decisive_pairs"] == 16
    assert summary["score_agreement"] == pytest.approx(1.0)
    assert summary["psnr_agreement"] < 0.3
    assert summary["diff_ci95"][0] > 0.0
    assert set(summary["by_category"]) == {"colour_shift", "smoothed_texture", "text", "faces"}

    # Also works via autopilot_search.py blind-check against a search table's gains.
    table = export.pilot_search()
    # Set clear table gains matching the fixture's picks.
    for cell in table["cells"]:
        cell["gain"] = 0.4 if cell["strength"] == 0.7 else 0.2
    table_path = tmp_path / "search-table.json"
    table_path.write_text(json.dumps(table), encoding="utf-8")
    table_report = tmp_path / "blind-table.json"
    assert (
        search.main(
            [
                "blind-check",
                "--picks",
                str(fixture),
                "--table",
                str(table_path),
                "--use-table-gains",
                "--report",
                str(table_report),
            ]
        )
        == 0
    )
    table_summary = json.loads(table_report.read_text(encoding="utf-8"))
    assert table_summary["decisive_pairs"] == 16
    assert table_summary["score_agreement"] >= 0.7

    # Inverted picks fail the gate.
    raw = json.loads(fixture.read_text(encoding="utf-8"))
    for pair in raw["pairs"]:
        pair["pick"] = "a" if pair["pick"] == "b" else "b"
    bad_picks = tmp_path / "bad-picks.json"
    bad_picks.write_text(json.dumps(raw), encoding="utf-8")
    assert blind.main(["--picks", str(bad_picks)]) == 1


# ROCm / CUDA ranking-agreement gate (6.4) -------------------------------------------------


def test_backend_gate_passes_agreeing_tables_and_fails_below_rank_correlation_or_on_flip(
    tmp_path,
):
    base = export.pilot_search()
    # Keep a compact subset of 6 cells across 2 bins so ranks and flips are unambiguous.
    cells = [
        c
        for c in base["cells"]
        if c["quality"] == "best"
        and c["size"] == 4
        and c["fix"] == "noise"
        and c["noise"] == "strong"
        and c["jpeg"] == "none"
    ][:6]
    for idx, c in enumerate(cells):
        c["gain"] = round(0.1 + 0.1 * idx, 4)
    base["cells"] = cells

    rocm = tmp_path / "rocm.json"
    cuda = tmp_path / "cuda.json"
    rocm.write_text(json.dumps(base), encoding="utf-8")

    # Small numerical jitter preserves ranking -> passes.
    cuda_ok = json.loads(json.dumps(base))
    for idx, c in enumerate(cuda_ok["cells"]):
        c["gain"] = round(c["gain"] + (0.002 if idx % 2 else -0.002), 4)
    cuda.write_text(json.dumps(cuda_ok), encoding="utf-8")
    report = tmp_path / "gate.json"
    assert (
        search.main(
            [
                "backend-gate",
                str(rocm),
                str(cuda),
                "--min-spearman",
                "0.95",
                "--report",
                str(report),
            ]
        )
        == 0
    )
    assert json.loads(report.read_text(encoding="utf-8"))["pass"] is True

    # Reversed / degraded ranks fail rank correlation and flip beyond tie_margin.
    cuda_bad = json.loads(json.dumps(base))
    for idx, c in enumerate(cuda_bad["cells"]):
        c["gain"] = round(0.6 - 0.1 * idx, 4)
    cuda.write_text(json.dumps(cuda_bad), encoding="utf-8")
    assert (
        search.main(
            [
                "backend-gate",
                str(rocm),
                str(cuda),
                "--min-spearman",
                "0.95",
                "--report",
                str(report),
            ]
        )
        == 1
    )
    bad_summary = json.loads(report.read_text(encoding="utf-8"))
    assert bad_summary["pass"] is False
    assert bad_summary["spearman"] < 0
    assert bad_summary["flips"]

    # Fewer than 3 overlapping cells fails.
    cuda_tiny = json.loads(json.dumps(base))
    cuda_tiny["cells"] = cuda_tiny["cells"][:2]
    cuda.write_text(json.dumps(cuda_tiny), encoding="utf-8")
    assert search.main(["backend-gate", str(rocm), str(cuda)]) == 1


def test_plan_runner_and_run_square_record_skipped_stage_without_crashing(tmp_path, monkeypatch):
    from localsr.protocol.messages import PatchCompleted, PatchStage
    from localsr.worker import patch_preview

    img = np.arange(64 * 64 * 3, dtype=np.uint8).reshape(64, 64, 3)
    img_path = tmp_path / "crop.png"
    Image.fromarray(img).save(img_path)

    class _AllSkippedPatchRunner:
        def __init__(self, *, emit, **_kwargs):
            self._emit = emit

        def run(self, patch_id: str, _data):
            self._emit(
                PatchStage(
                    patch_id=patch_id,
                    stage_index=0,
                    stage_count=1,
                    state="skipped",
                    note="Unstable restoration output; skipped.",
                )
            )
            self._emit(PatchCompleted(patch_id=patch_id, elapsed_seconds=0.01))

    monkeypatch.setattr(patch_preview, "PatchRunner", _AllSkippedPatchRunner)

    runner = search.PlanRunner(device="cpu", precision="fp32", verify_models=False)
    stage = [{"kind": "restore", "step_id": "noise", "model_path": "fake.pth"}]
    out = runner.run(img_path, 8, 12, 16, stage, output_scale=1)
    assert np.array_equal(out, img[12:28, 8:24])
    assert runner.last_skipped == ["Unstable restoration output; skipped."]

    with pytest.raises(RuntimeError, match="scale 2"):
        runner.run(img_path, 8, 12, 16, stage, output_scale=2)

    clean = np.repeat(np.repeat(img, 4, axis=0), 4, axis=1)
    picture = search.Picture(
        picture_id="p1",
        source="s",
        recipe_name="clean",
        recipe={},
        seed=0,
        path=img_path,
        area=(0, 0, 64, 64),
        clean=img_path,
    )
    plans, _ = search.menu()
    plan = next(p for p in plans if p.fix == "noise")
    log = tmp_path / "runs.jsonl"
    made = search.run_square(
        runner=runner,
        judge=search.make_judge("smoke", "cpu"),
        log=log,
        done=set(),
        picture=picture,
        defects={
            "noise": {"level": "strong", "sure": True},
            "jpeg": {"level": "none", "sure": True},
        },
        clean=clean,
        place=(8, 12),
        crop=16,
        quality="best",
        size=1,
        baseline=None,
        plans=[plan],
        path_of=lambda _m: "fake.pth",
    )
    assert made == 2
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    plan_row = next(r for r in rows if r["plan"] == plan.plan_id)
    base_row = next(r for r in rows if r["plan"] == search.BASELINE)
    assert plan_row["skipped"] is True
    assert plan_row["skip_notes"] == ["Unstable restoration output; skipped."]
    assert plan_row["judges"] == base_row["judges"]
    assert "skipped" not in base_row

    # Partial skip: first stage skipped, second stage produces PNG output.
    import base64
    import io

    done_img = np.full((32, 32, 3), 77, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(done_img).save(buf, format="PNG")
    done_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    class _PartialSkipPatchRunner:
        def __init__(self, *, emit, **_kwargs):
            self._emit = emit

        def run(self, patch_id: str, _data):
            self._emit(
                PatchStage(
                    patch_id=patch_id,
                    stage_index=0,
                    stage_count=2,
                    state="skipped",
                    note="Skipped first step.",
                )
            )
            self._emit(
                PatchStage(
                    patch_id=patch_id,
                    stage_index=1,
                    stage_count=2,
                    state="done",
                    png_base64=done_b64,
                    width=32,
                    height=32,
                )
            )
            self._emit(PatchCompleted(patch_id=patch_id, elapsed_seconds=0.01))

    monkeypatch.setattr(patch_preview, "PatchRunner", _PartialSkipPatchRunner)
    two_stages = [
        {"kind": "restore", "step_id": "noise", "model_path": "fake.pth"},
        {"kind": "upscale", "model_path": "fake-up.pth"},
    ]
    partial_out = runner.run(img_path, 8, 12, 16, two_stages, output_scale=2)
    assert np.array_equal(partial_out, done_img)
    assert runner.last_skipped == ["Skipped first step."]
