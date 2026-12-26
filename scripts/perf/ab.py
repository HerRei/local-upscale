#!/usr/bin/env python3
"""Interleaved A/B benchmark runner across LocalSR worktrees or git refs."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

PERF_DIR = Path(__file__).resolve().parent
if str(PERF_DIR) not in sys.path:
    sys.path.insert(0, str(PERF_DIR))

import common  # noqa: E402

BENCH_SCRIPT = PERF_DIR / "bench.py"


@contextmanager
def _resolve_checkout(spec: str, label: str):
    as_path = Path(spec).expanduser()
    if as_path.is_dir() and (as_path / "src" / "localsr").is_dir():
        yield as_path.resolve(), spec
        return

    rev_proc = subprocess.run(
        ["git", "-C", str(common.ROOT), "rev-parse", "--verify", f"{spec}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if rev_proc.returncode != 0:
        raise ValueError(
            f"Target {label}={spec!r} is neither a LocalSR checkout nor a valid git ref: "
            f"{rev_proc.stderr.strip()}"
        )
    commit = rev_proc.stdout.strip()
    with tempfile.TemporaryDirectory(prefix=f"lsr-ab-{label}-") as tmp:
        wt_dir = Path(tmp) / "worktree"
        subprocess.run(
            ["git", "-C", str(common.ROOT), "worktree", "add", "--detach", str(wt_dir), commit],
            check=True,
            capture_output=True,
            text=True,
        )
        try:
            yield wt_dir, f"{spec} ({commit[:8]})"
        finally:
            subprocess.run(
                ["git", "-C", str(common.ROOT), "worktree", "remove", "--force", str(wt_dir)],
                capture_output=True,
                text=True,
                check=False,
            )


def _run_once_attempt(
    *,
    python_exe: Path,
    gpu_wrapper: Path | None,
    target_root: Path,
    scenario: str,
    cache_dir: Path,
    device: str,
    engine: Path | None,
    max_frames: int | None,
    no_coreml: bool,
    artifact_path: Path | None,
    timeout_sec: int,
) -> dict[str, Any]:
    cmd: list[str] = [
        str(python_exe),
        str(BENCH_SCRIPT),
        "run",
        "--scenario",
        scenario,
        "--cache",
        str(cache_dir),
        "--target-root",
        str(target_root),
        "--device",
        device,
    ]
    if engine is not None:
        cmd.extend(["--engine", str(engine)])
    if max_frames is not None:
        cmd.extend(["--max-frames", str(max_frames)])
    if no_coreml:
        cmd.append("--no-coreml")
    if artifact_path is not None:
        cmd.extend(["--output-artifact", str(artifact_path)])
    if gpu_wrapper is not None:
        cmd = [str(gpu_wrapper), *cmd]

    proc = subprocess.Popen(
        cmd,
        cwd=str(common.ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec if timeout_sec > 0 else None)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        raise
    if proc.returncode != 0:
        raise RuntimeError(
            f"Benchmark run failed for {target_root} ({scenario}, rc={proc.returncode}):\n"
            f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
        )
    for line in reversed(stdout.splitlines()):
        if line.startswith("RESULT_JSON:"):
            return json.loads(line.removeprefix("RESULT_JSON:"))
    raise RuntimeError(f"Missing RESULT_JSON in output:\n{stdout}\n{stderr}")


DISK_RETRIES = 30
DISK_RETRY_WAIT_SEC = 60


def _run_once(**kwargs: Any) -> dict[str, Any]:
    """Retry a run the engine refused only because the shared disk was briefly short of room."""
    for attempt in range(DISK_RETRIES + 1):
        try:
            return _run_once_attempt(**kwargs)
        except RuntimeError as exc:
            if "Not enough free disk space" not in str(exc) or attempt == DISK_RETRIES:
                raise
            print(
                f"[ab] disk was full, retry {attempt + 1}/{DISK_RETRIES} in {DISK_RETRY_WAIT_SEC}s"
            )
            time.sleep(DISK_RETRY_WAIT_SEC)
    raise AssertionError("unreachable")


def _aggregate_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    total_ms = [float(r["total_ms"]) for r in runs]
    rss_mb = [float(r["peak_rss_mb"]) for r in runs]
    stage_names = sorted({k for r in runs for k in r.get("stages_ms", {})})
    stages: dict[str, Any] = {}
    for sname in stage_names:
        vals = [float(r["stages_ms"][sname]) for r in runs if sname in r.get("stages_ms", {})]
        stages[sname] = common.summarize_series(vals)
    agg: dict[str, Any] = {
        "runs": len(runs),
        "device": runs[0]["device"],
        "total_ms": common.summarize_series(total_ms),
        "peak_rss_mb": common.summarize_series(rss_mb),
        "stages_ms": stages,
    }
    if all("fps" in r for r in runs):
        agg["fps"] = common.summarize_series([float(r["fps"]) for r in runs])
    if all("infer_fps" in r for r in runs):
        agg["infer_fps"] = common.summarize_series([float(r["infer_fps"]) for r in runs])
    return agg


def _validate_comparable(runs_a: list[dict[str, Any]], runs_b: list[dict[str, Any]]) -> None:
    all_runs = runs_a + runs_b
    devices = {str(r["device"]) for r in all_runs}
    if len(devices) != 1:
        raise RuntimeError(f"Refusing to compare runs on different devices: {sorted(devices)}")
    first_fp = json.dumps(all_runs[0].get("input_fingerprint"), sort_keys=True)
    for run in all_runs[1:]:
        fp = json.dumps(run.get("input_fingerprint"), sort_keys=True)
        if fp != first_fp:
            raise RuntimeError(
                f"Refusing to compare runs with different inputs:\n  expected: {first_fp}\n  got:      {fp}"
            )


def _format_markdown(report: dict[str, Any]) -> str:
    a_sum = report["summary"]["a"]
    b_sum = report["summary"]["b"]
    a_tot = a_sum["total_ms"]
    b_tot = b_sum["total_ms"]
    delta_ms = b_tot["median"] - a_tot["median"]
    delta_pct = (delta_ms / a_tot["median"] * 100.0) if a_tot["median"] else 0.0

    lines = [
        f"### A/B Benchmark: `{report['scenario']}` ({report['runs']} interleaved AB runs, device=`{report['device']}`)",
        "",
        f"- **A**: `{report['a_label']}`",
        f"- **B**: `{report['b_label']}`",
        "",
        "| Side | Median (ms) | p10 / p90 (ms) | Spread (p90-p10) | Peak RSS median (MB) |",
        "| --- | ---: | ---: | ---: | ---: |",
        (
            f"| A | {a_tot['median']:.2f} | {a_tot['p10']:.2f} / {a_tot['p90']:.2f} | "
            f"{a_tot['spread_p10_p90_pct']:.2f}% | {a_sum['peak_rss_mb']['median']:.1f} |"
        ),
        (
            f"| B | {b_tot['median']:.2f} | {b_tot['p10']:.2f} / {b_tot['p90']:.2f} | "
            f"{b_tot['spread_p10_p90_pct']:.2f}% | {b_sum['peak_rss_mb']['median']:.1f} |"
        ),
        f"| **Delta (B - A)** | **{delta_ms:+.2f}** | — | **{delta_pct:+.2f}%** | **{b_sum['peak_rss_mb']['median'] - a_sum['peak_rss_mb']['median']:+.1f}** |",
    ]
    if "fps" in a_sum and "fps" in b_sum:
        a_fps = a_sum["fps"]
        b_fps = b_sum["fps"]
        lines.append("")
        lines.append(
            f"- **Throughput (fps)**: A median `{a_fps['median']:.3f}` (p10/p90 `{a_fps['p10']:.3f}` / `{a_fps['p90']:.3f}`), "
            f"B median `{b_fps['median']:.3f}` (p10/p90 `{b_fps['p10']:.3f}` / `{b_fps['p90']:.3f}`)"
        )

    stage_names = sorted(a_sum["stages_ms"].keys())
    if stage_names:
        lines.extend(
            [
                "",
                "| Stage | A median (ms) | B median (ms) | Delta (B - A) |",
                "| --- | ---: | ---: | ---: |",
            ]
        )
        for sname in stage_names:
            am = a_sum["stages_ms"][sname]["median"]
            bm = b_sum["stages_ms"].get(sname, {}).get("median", 0.0)
            lines.append(f"| `{sname}` | {am:.2f} | {bm:.2f} | {bm - am:+.2f} |")

    pix = report.get("pixel_comparison") or {}
    lines.append("")
    if pix.get("applicable"):
        psnr = "inf" if pix.get("psnr_db") is None else f"{pix['psnr_db']:.2f} dB"
        lines.append(
            f"- **Pixel comparison**: identical=`{pix['identical']}`, "
            f"max |diff|=`{pix['max_abs_diff']}`, "
            f"differing pixels=`{pix['differing_pixel_share'] * 100.0:.4f}%`, PSNR=`{psnr}`"
        )
    else:
        lines.append(f"- **Pixel comparison**: n/a ({pix.get('reason', 'non-pixel scenario')})")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--a", required=True, help="Baseline worktree path or git ref")
    parser.add_argument("--b", required=True, help="Candidate worktree path or git ref")
    parser.add_argument("--scenario", required=True, help="Scenario name from bench.py list")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--cache", type=Path, default=common.default_cache_dir())
    parser.add_argument("--device", default="auto", choices=["auto", "mps", "cuda", "cpu"])
    parser.add_argument("--engine", type=Path, default=None)
    parser.add_argument("--max-frames", type=int, default=None)
    parser.add_argument("--no-coreml", action="store_true")
    parser.add_argument("--gpu-wrapper", type=Path, default=common.default_gpu_wrapper())
    parser.add_argument("--no-gpu-wrapper", action="store_true")
    parser.add_argument(
        "--timeout", type=int, default=7200, help="Per-run timeout in seconds (0=none)"
    )
    parser.add_argument("--out-json", type=Path, default=None)
    parser.add_argument("--out-md", type=Path, default=None)
    args = parser.parse_args()

    if args.runs < 1:
        raise ValueError("--runs must be >= 1")
    cache_dir = common.validate_cache_dir(args.cache)
    gpu_wrapper = None if args.no_gpu_wrapper else args.gpu_wrapper
    if not args.no_gpu_wrapper and args.gpu_wrapper is not None and not args.gpu_wrapper.is_file():
        raise FileNotFoundError(f"GPU wrapper not found: {args.gpu_wrapper}")

    python_exe = Path(sys.executable)
    with (
        _resolve_checkout(args.a, "a") as (root_a, label_a),
        _resolve_checkout(args.b, "b") as (root_b, label_b),
        tempfile.TemporaryDirectory(prefix="lsr-ab-artifacts-") as art_tmp,
    ):
        art_dir = Path(art_tmp)
        runs_a: list[dict[str, Any]] = []
        runs_b: list[dict[str, Any]] = []
        art_a: Path | None = None
        art_b: Path | None = None

        for idx in range(args.runs):
            out_a = (art_dir / "a_out.bin") if idx == 0 else None
            print(
                f"[ab] {args.scenario} run {idx + 1}/{args.runs} A ({label_a})...",
                file=sys.stderr,
                flush=True,
            )
            res_a = _run_once(
                python_exe=python_exe,
                gpu_wrapper=gpu_wrapper,
                target_root=root_a,
                scenario=args.scenario,
                cache_dir=cache_dir,
                device=args.device,
                engine=args.engine.resolve() if args.engine else None,
                max_frames=args.max_frames,
                no_coreml=args.no_coreml,
                artifact_path=out_a,
                timeout_sec=args.timeout,
            )
            runs_a.append(res_a)
            print(f"[ab]   A done: total_ms={res_a['total_ms']}", file=sys.stderr, flush=True)
            if out_a is not None and out_a.is_file():
                art_a = out_a

            out_b = (art_dir / "b_out.bin") if idx == 0 else None
            print(
                f"[ab] {args.scenario} run {idx + 1}/{args.runs} B ({label_b})...",
                file=sys.stderr,
                flush=True,
            )
            res_b = _run_once(
                python_exe=python_exe,
                gpu_wrapper=gpu_wrapper,
                target_root=root_b,
                scenario=args.scenario,
                cache_dir=cache_dir,
                device=args.device,
                engine=args.engine.resolve() if args.engine else None,
                max_frames=args.max_frames,
                no_coreml=args.no_coreml,
                artifact_path=out_b,
                timeout_sec=args.timeout,
            )
            runs_b.append(res_b)
            print(f"[ab]   B done: total_ms={res_b['total_ms']}", file=sys.stderr, flush=True)
            if out_b is not None and out_b.is_file():
                art_b = out_b

        _validate_comparable(runs_a, runs_b)
        kind = str(runs_a[0].get("artifact_kind", "none"))
        if art_a is not None and art_b is not None and kind in {"image", "video"}:
            # Preserve proper file extension for tifffile/PIL/av if image/video.
            ext = ".mkv" if kind == "video" else (".tiff" if "tiff" in args.scenario else ".png")
            pa = art_dir / f"a_final{ext}"
            pb = art_dir / f"b_final{ext}"
            art_a.replace(pa)
            art_b.replace(pb)
            pixel_cmp = common.compare_outputs(pa, pb, kind)
        else:
            pixel_cmp = {"applicable": False, "reason": f"non-pixel scenario ({kind})"}

    report: dict[str, Any] = {
        "scenario": args.scenario,
        "runs": args.runs,
        "a_label": label_a,
        "b_label": label_b,
        "device": runs_a[0]["device"],
        "input_fingerprint": runs_a[0].get("input_fingerprint"),
        "summary": {
            "a": _aggregate_runs(runs_a),
            "b": _aggregate_runs(runs_b),
        },
        "pixel_comparison": pixel_cmp,
        "raw_runs": {"a": runs_a, "b": runs_b},
    }

    md = _format_markdown(report)
    out_dir = cache_dir / "ab-results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_json = args.out_json or (out_dir / f"{args.scenario}.json")
    out_md = args.out_md or (out_dir / f"{args.scenario}.md")
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    out_md.write_text(md + "\n", encoding="utf-8")
    print(md)
    print(f"\nWrote JSON: {out_json}\nWrote Markdown: {out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
