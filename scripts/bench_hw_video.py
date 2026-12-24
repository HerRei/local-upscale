"""Exercise LocalSR's actual codec routes on a short natural photographic clip.

Run from the checkout with PYTHONPATH=src. No model weights or persistent video output.
An FFmpeg with libvmaf is required only for scoring, not for LocalSR's encode/decode.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

from localsr.core import hw_video
from localsr.core.system_codecs import detect_system_codecs
from localsr.core.video_io import TimedVideoFrame, decode_timed_frames, encode_video


def cpu_time():
    try:
        import resource
    except ImportError:
        return time.process_time()  # Windows: worker process only
    return sum(
        usage.ru_utime + usage.ru_stime
        for usage in (
            resource.getrusage(resource.RUSAGE_SELF),
            resource.getrusage(resource.RUSAGE_CHILDREN),
        )
    )


def clock():
    return time.perf_counter(), cpu_time()


def elapsed(start):
    return {
        "wall": round(time.perf_counter() - start[0], 4),
        "cpu": round(cpu_time() - start[1], 4),
    }


def run():
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("localsr.core.hw_video").setLevel(logging.DEBUG)
    logging.getLogger("localsr.core.video_io").setLevel(logging.DEBUG)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--frames", type=int, default=30)
    parser.add_argument("--encode", default="off,auto")
    parser.add_argument("--decode", default="off,auto")
    parser.add_argument("--system", action="store_true")
    parser.add_argument("--compute-device", default="")
    parser.add_argument("--compute-vendor", default="")
    parser.add_argument("--crf", type=int, default=18)
    args = parser.parse_args()
    width, height, count = args.width, args.height, args.frames
    print(
        json.dumps(
            {"cpu_scope": "worker only" if os.name == "nt" else "worker and child processes"}
        ),
        flush=True,
    )
    fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/faces/group_small_faces.jpg"
    canvas = np.asarray(Image.open(fixture).convert("RGB").resize((width + 128, height + 64)))
    tb = Fraction(1, 30)

    def frames():
        for i in range(count):
            dy, dx = (i * 2) % 64, (i * 3) % 128
            yield TimedVideoFrame(
                i, canvas[dy : dy + height, dx : dx + width].copy(), i * tb, tb, tb
            )

    def score(reference, output):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("Install a user FFmpeg with libvmaf for this benchmark.")
        metrics = {}
        for name in ("libvmaf", "ssim"):
            process = subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-i",
                    str(output),
                    "-i",
                    str(reference),
                    "-lavfi",
                    f"[0:v]format=yuv420p,settb=1/30,setpts=N[d];[1:v]format=yuv420p,settb=1/30,setpts=N[r];[d][r]{name}",
                    "-f",
                    "null",
                    "-",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            for line in process.stderr.splitlines():
                if "VMAF score:" in line:
                    metrics["vmaf"] = float(line.split("VMAF score:")[1].strip())
                elif "SSIM" in line and "All:" in line:
                    metrics["ssim"] = float(line.split("All:")[1].split()[0])
        if len(metrics) != 2:
            raise RuntimeError(f"Missing VMAF or SSIM: {metrics}")
        return metrics

    def report(row):
        print(json.dumps(row), flush=True)

    with tempfile.TemporaryDirectory(prefix="localsr-hw-bench-") as tmp:
        work = Path(tmp)
        ref = work / "ref.mkv"
        base = dict(width=width, height=height, fps=30, crf=args.crf)
        os.environ[hw_video.HW_AV1_ENCODE_ENV] = "off"
        encode_video(frames(), str(ref), video_codec="ffv1", container_format="mkv", **base)
        outputs = {}
        for mode in args.encode.split(","):
            os.environ[hw_video.HW_AV1_ENCODE_ENV] = mode
            t = clock()
            spec = hw_video.resolve_av1_encode_spec(
                width=width,
                height=height,
                fps=30,
                crf=args.crf,
                compute_device=args.compute_device,
                compute_vendor=args.compute_vendor,
            )
            probe_time = elapsed(t)
            out = work / f"av1-{mode}.mp4"
            t = clock()
            encode_video(
                frames(),
                str(out),
                video_codec="av1",
                compute_device=args.compute_device,
                compute_vendor=args.compute_vendor,
                **base,
            )
            timing = elapsed(t)
            report(
                {
                    "stage": "encode",
                    "mode": mode,
                    "selected": spec.encoder,
                    "device": spec.device,
                    "probe": probe_time,
                    **timing,
                    "bytes": out.stat().st_size,
                    **score(ref, out),
                }
            )
            outputs[mode] = out

        # Hardware decode uses the same bitstream as software, so parity is frame-by-frame exact.
        vp9 = work / "vp9.webm"
        encode_video(frames(), str(vp9), video_codec="vp9", container_format="webm", **base)
        for clip in [outputs.get("off", next(iter(outputs.values()))), vp9]:
            baseline = None
            for mode in args.decode.split(","):
                os.environ[hw_video.HW_DECODE_ENV] = mode
                digests = []
                t = clock()
                for frame in decode_timed_frames(str(clip)):
                    digests.append(
                        (str(frame.timestamp), hashlib.sha256(frame.rgb.tobytes()).hexdigest())
                    )
                timing = elapsed(t)
                if baseline is None:
                    baseline = digests
                report(
                    {
                        "stage": "decode",
                        "codec": clip.name,
                        "mode": mode,
                        **timing,
                        "frames": len(digests),
                        "equal_rgb_and_timing": digests == baseline,
                    }
                )
                assert len(digests) == count

        if args.system:
            system = detect_system_codecs(refresh=True)
            if system is None:
                raise RuntimeError("System codec helper is missing or failed self-test.")
            for codec in ("h264", "hevc", "prores"):
                if not system.can_encode(codec, width, height, fps=30):
                    report({"stage": "system", "codec": codec, "supported": False})
                    continue
                container = "mov" if codec == "prores" else "mp4"
                out = work / f"{codec}.{container}"
                t = clock()
                encoded = system.encode_frames(
                    frames(), out, video_codec=codec, container=container, crf=args.crf, fps=30
                )
                timing = elapsed(t)
                report(
                    {
                        "stage": "system_encode",
                        "codec": codec,
                        **timing,
                        "frames": encoded,
                        "bytes": out.stat().st_size,
                        **score(ref, out),
                    }
                )
                t = clock()
                result = subprocess.run(
                    [system.path, "decode", str(out), "--no-audio"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                if result.returncode:
                    # Encoding does not imply decoding: Windows encodes HEVC with a GPU
                    # driver's encoder but decodes it only with the HEVC Video Extensions.
                    error = result.stderr.decode("utf-8", "replace").strip()
                    report(
                        {
                            "stage": "system_decode",
                            "codec": codec,
                            "supported": False,
                            "error": error.splitlines()[-1] if error else "",
                        }
                    )
                    continue
                report({"stage": "system_decode", "codec": codec, **elapsed(t)})


if __name__ == "__main__":
    run()
