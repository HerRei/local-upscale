#!/usr/bin/env python3
"""Run the packaged Intel Mac app from its DMG on an Intel Mac: the `intel-mac-app` CI job.

The Intel Mac edition (`macos-x86_64-cpu`, Labs) is built under Rosetta on Apple silicon, so
its packaged app had only run translated. This script runs on GitHub's Intel Mac runner
(`.github/workflows/intel-mac-smoke.yml`) and fails unless all of these hold:

1. The processor is x86_64 and the process is not translated (no Rosetta).
2. The app's host, frozen worker and `localsr-media` helper are x86_64 only, and every
   Mach-O in the app has an x86_64 slice (`verify_macho_tree.py --require x86_64`).
3. The host's `--headless-smoke-test`, run from the mounted DMG, completes the handshake with
   the bundled worker and reports this version, the x86_64 host and the edition's update
   identity (`smoke_tauri_installer.py`).
4. The frozen worker runs a small photo upscale and a short video on the CPU, writes the same
   video as H.264 MP4 through `localsr-media` (the media runtime has no H.264 encoder), passes
   its import check and leaves no process behind (`packaging/behaviour_worker.py`).
5. It offers no Core ML (Neural Engine), MLX, editing or newer-PyTorch path: no device with a
   Neural Engine, only the frame-by-frame video engine, none of the features the edition leaves
   out.

The report it writes is the evidence `docs/releasing.md` ("Intel Mac label") asks for.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "scripts", ROOT / "packaging", ROOT / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

TARGET_ID = "macos-x86_64-cpu"
VIDEO_ENGINES = ["spandrel_image"]


def _sysctl(name: str) -> str | None:
    result = subprocess.run(
        ["sysctl", "-n", name], capture_output=True, text=True, check=False, timeout=10
    )
    return result.stdout.strip() if result.returncode == 0 else None


def processor_report(sysctl=_sysctl, machine: str | None = None) -> dict[str, object]:
    """What runs this process: the machine, whether it is translated, the CPU's name."""
    return {
        "machine": machine or platform.machine(),
        # 1 under Rosetta; missing on an Intel Mac, which has no translation at all.
        "proc_translated": sysctl("sysctl.proc_translated"),
        "arm64_hardware": sysctl("hw.optional.arm64"),
        "cpu_brand": sysctl("machdep.cpu.brand_string"),
    }


def check_native_x86_64(report: dict[str, object]) -> None:
    if report["machine"] != "x86_64":
        raise RuntimeError(f"not an x86_64 process: {report}")
    if report["proc_translated"] == "1" or report["arm64_hardware"] == "1":
        raise RuntimeError(f"running under Rosetta on Apple silicon, not on an Intel Mac: {report}")


def lipo_archs(path: Path) -> list[str]:
    result = subprocess.run(
        ["lipo", "-archs", str(path)], capture_output=True, text=True, check=True, timeout=30
    )
    return sorted(result.stdout.split())


def app_binaries(app: Path) -> dict[str, Path]:
    engine = app / "Contents" / "Resources" / "engine"
    return {
        "host": app / "Contents" / "MacOS" / "localsr-next",
        "worker": engine / "localsr-worker",
        "media_helper": engine / "localsr-media",
    }


def check_binaries(app: Path, archs=lipo_archs) -> dict[str, list[str]]:
    """The three programs the app starts are x86_64 only: no arm64 slice to fall back to."""
    found: dict[str, list[str]] = {}
    for name, path in app_binaries(app).items():
        if not path.is_file():
            raise RuntimeError(f"the app has no {name} at {path}")
        found[name] = archs(path)
        if found[name] != ["x86_64"]:
            raise RuntimeError(f"{name} is {found[name]}, not x86_64 only: {path}")
    return found


def edition_absent_features() -> set[str]:
    """Features an Intel Mac engine must not list: no editing runtime, no Core ML, MLX or
    PyTorch 2.5+ engines (docs/intel-mac.md)."""
    from localsr.core.dereflect import FEATURE as DEREFLECT
    from localsr.core.edition import INTEL_MAC_MISSING_FEATURES
    from localsr.core.kandinsky_sr import FEATURE as KANDINSKY_SR
    from localsr.core.vosr_sr import FEATURE as VOSR

    return {
        *INTEL_MAC_MISSING_FEATURES,
        DEREFLECT,
        KANDINSKY_SR,
        VOSR,
        "video_seedvr2",
        "image_seedvr2_recover",
        "video_flashvsr",
        "video_kandinsky_vsr",
    }


def check_edition(
    features: list[str], video_engines: list[str], devices: list[dict], absent: set[str]
) -> None:
    offered = sorted(absent.intersection(features))
    if offered:
        raise RuntimeError(f"the Intel Mac engine offers features it cannot run: {offered}")
    if video_engines != VIDEO_ENGINES:
        raise RuntimeError(f"the Intel Mac engine lists video engines {video_engines}")
    with_ane = [device.get("id") for device in devices if device.get("neural_engine")]
    if with_ane:
        raise RuntimeError(f"the Intel Mac engine reports a Neural Engine on {with_ane}")


def _run(command: list[str], *, env: dict[str, str] | None = None, timeout: float) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, env=env, timeout=timeout, check=True)


def headless_smoke(
    app: Path, *, version: str, commit: str, out_dir: Path, timeout: float
) -> dict[str, object]:
    from smoke_tauri_installer import app_executable, validate_macos_app_smoke, validate_report

    report = out_dir / "host-smoke.json"
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="localsr-intel-home-") as home:
        env = {
            **os.environ,
            "HOME": home,
            "LOCALSR_SMOKE_REPORT": str(report),
            "LOCALSR_SMOKE_TIMEOUT_SECONDS": str(int(timeout)),
        }
        _run([str(app_executable(app)), "--headless-smoke-test"], env=env, timeout=timeout + 60)
    payload = validate_report(report)
    validate_macos_app_smoke(
        payload, app=app, expected_version=version, target_id=TARGET_ID, commit=commit
    )
    if (payload.get("platform"), payload.get("architecture")) != ("macos", "x86_64"):
        raise RuntimeError(f"the host is not the macOS x86_64 build: {payload}")
    return payload


def worker_behaviour(app: Path, *, timeout: float) -> dict[str, object]:
    from behaviour_worker import run_behaviour_check

    binaries = app_binaries(app)
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "PYTHONHOME", "LOCALSR_MEDIA_HELPER"}
    }
    return run_behaviour_check(
        [str(binaries["worker"])],
        env=env,
        run_import_check=True,
        timeout=timeout,
        # The VM's virtual GPU may show torch 2.2 a Metal device; the host never offers it
        # on this edition (BuildInfo::allows_mps), and there is no Neural Engine on Intel.
        allow_mps_without_neural_engine=True,
        system_video_helper=binaries["media_helper"],
    )


def smoke(
    dmg: Path, *, version: str, commit: str, out_dir: Path, timeout: float
) -> dict[str, object]:
    from smoke_tauri_installer import detach_dmg, mount_dmg

    out_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, object] = {"dmg": dmg.name, "commit": commit, "version": version}
    result["processor"] = processor_report()
    check_native_x86_64(result["processor"])
    mount, device = mount_dmg(dmg, dict(os.environ), 120.0)
    try:
        apps = sorted(mount.glob("*.app"))
        if len(apps) != 1:
            raise RuntimeError(f"expected one app in the DMG, found {[a.name for a in apps]}")
        app = apps[0]
        result["binaries"] = check_binaries(app)
        _run(
            [
                sys.executable,
                str(ROOT / "scripts" / "verify_macho_tree.py"),
                str(app),
                "--require",
                "x86_64",
                "--main",
                str(app_binaries(app)["host"]),
                "--report",
                str(out_dir / "macho-arch.json"),
            ],
            timeout=600,
        )
        result["host_smoke"] = headless_smoke(
            app, version=version, commit=commit, out_dir=out_dir, timeout=timeout
        )
        behaviour = worker_behaviour(app, timeout=timeout)
        result["worker"] = behaviour
        check_edition(
            list(behaviour["features"]),
            list(behaviour["video_engines"]),
            list(behaviour["devices"]),
            edition_absent_features(),
        )
    finally:
        detach_dmg(device, dict(os.environ), 60.0)
    result["passed"] = True
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dmg", type=Path, help="The Intel Mac DMG to mount and run")
    parser.add_argument("--version", required=True, help="Version the host must report")
    parser.add_argument("--commit", required=True, help="Commit the build came from")
    parser.add_argument("--out-dir", type=Path, required=True, help="Folder for the reports")
    parser.add_argument("--timeout", type=float, default=600.0)
    args = parser.parse_args(argv)
    report_path = args.out_dir / "intel-mac-app.json"
    try:
        result = smoke(
            args.dmg.resolve(),
            version=args.version,
            commit=args.commit,
            out_dir=args.out_dir.resolve(),
            timeout=args.timeout,
        )
    except (RuntimeError, AssertionError, subprocess.SubprocessError, OSError) as error:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps({"passed": False, "error": str(error)}, indent=2) + "\n", encoding="utf-8"
        )
        print(f"Intel Mac app smoke failed: {error}", file=sys.stderr)
        return 1
    report_path.write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2, default=str))
    print("The packaged Intel Mac app ran natively on x86_64.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
