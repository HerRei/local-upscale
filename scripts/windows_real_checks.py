#!/usr/bin/env python3
"""Checks that need a real Windows machine, run by .github/workflows/windows-real-checks.yml.

  media --helper EXE --out DIR    drive localsr-media.exe end to end: self-tests, encoder
                                  probes, H.264/HEVC export of a short synthetic clip,
                                  probe, decode and the preview time window
  scan-stress --iterations N      run the video scan check (check_scan) N times on a clip
                                  with combed frames, as a Windows video job does
  sdk-terms --out DIR             copy and print the Windows SDK redistribution terms that
                                  cover dbghelp.dll
  dll-info PATH...                print the version resource of DLLs (where a DLL comes from)

Each command writes JSON to its --out directory or stdout, so the run's logs say what
worked and what did not; `media` fails only when the software H.264 path fails.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

FRAME_HEADER = struct.Struct("<qiI")
STREAM_TAG = "localsr-media/1"
SDK_ROOT = (
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10"
)


# ---------------------------------------------------------------- media helper


def _nv12_frame(width: int, height: int, index: int) -> bytes:
    import numpy as np

    luma = np.tile(np.linspace(32, 220, width, dtype=np.float32), (height, 1))
    luma = np.clip(luma + (index % 8) * 2, 16, 235).astype(np.uint8)
    chroma = np.empty(((height + 1) // 2, ((width + 1) // 2) * 2), dtype=np.uint8)
    chroma[:, 0::2] = 90
    chroma[:, 1::2] = 170
    return luma.tobytes() + chroma.tobytes()


def _frame_stream(width: int, height: int, frames: list[bytes], ticks: int, fps: float) -> bytes:
    header = {
        "stream": STREAM_TAG,
        "width": width,
        "height": height,
        "format": "nv12",
        "timescale": 30000,
        "full_range": False,
        "color": {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"},
        "fps": fps,
    }
    parts = [json.dumps(header).encode("utf-8") + b"\n"]
    for index, payload in enumerate(frames):
        parts.append(FRAME_HEADER.pack(index * ticks, ticks, len(payload)))
        parts.append(payload)
    return b"".join(parts)


def _call(helper: Path, *arguments: str, stdin: bytes | None = None) -> dict:
    started = time.perf_counter()
    result = subprocess.run(
        [str(helper), *arguments], input=stdin, capture_output=True, timeout=600, check=False
    )
    record: dict = {
        "args": list(arguments),
        "exit": result.returncode,
        "seconds": round(time.perf_counter() - started, 3),
        "stderr": result.stderr.decode("utf-8", "replace").strip()[-2000:],
    }
    if arguments and arguments[0] == "decode" and result.returncode == 0:
        record.update(_parse_decode(result.stdout))
    else:
        text = result.stdout.decode("utf-8", "replace").strip()
        try:
            record["json"] = json.loads(text.splitlines()[-1]) if text else None
        except (json.JSONDecodeError, IndexError):
            record["stdout"] = text[-2000:]
    return record


def _parse_decode(stdout: bytes) -> dict:
    newline = stdout.index(b"\n")
    header = json.loads(stdout[:newline].decode("utf-8"))
    raw = stdout[newline + 1 :]
    pts: list[int] = []
    payloads: list[bytes] = []
    offset = 0
    while offset < len(raw):
        value, _duration, length = FRAME_HEADER.unpack_from(raw, offset)
        offset += FRAME_HEADER.size
        pts.append(value)
        payloads.append(raw[offset : offset + length])
        offset += length
    timescale = header.get("timescale") or 1
    return {
        "header": header,
        "frames": len(pts),
        "first_seconds": float(Fraction(pts[0], timescale)) if pts else None,
        "last_seconds": float(Fraction(pts[-1], timescale)) if pts else None,
        "_payloads": payloads,
    }


def _luma_error(source: list[bytes], decoded: list[bytes], width: int, height: int) -> float | None:
    import numpy as np

    if not decoded or len(decoded) != len(source):
        return None
    luma = width * height
    errors = [
        float(
            np.abs(
                np.frombuffer(a, np.uint8)[:luma].astype(np.int16)
                - np.frombuffer(b, np.uint8)[:luma].astype(np.int16)
            ).mean()
        )
        for a, b in zip(source, decoded, strict=True)
    ]
    return round(max(errors), 3)


def media(helper: Path, out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"helper": str(helper), "steps": {}}
    steps = report["steps"]
    steps["version"] = _call(helper, "version")
    steps["selftest"] = _call(helper, "selftest")
    steps["selftest_software"] = _call(helper, "selftest", "--software")
    for name, arguments in {
        "canencode": (),
        "canencode_h264_1080p": ("--codec", "h264", "--width", "1920", "--height", "1080"),
        "canencode_hevc_2160p": ("--codec", "hevc", "--width", "3840", "--height", "2160"),
        "canencode_hevc_pq": (
            "--codec",
            "hevc",
            "--hdr",
            "PQ",
            "--width",
            "3840",
            "--height",
            "2160",
        ),
        "canencode_aac": ("--audio-rate", "48000"),
    }.items():
        steps[name] = _call(helper, "canencode", *arguments)

    fps = 30.0
    ticks = 1000  # 30000 timescale / 30 fps
    seconds = 2
    work = Path(tempfile.mkdtemp(prefix="lsr-media-"))
    software_h264_ok = False
    for width, height in ((640, 360), (1920, 1080)):
        frames = [_nv12_frame(width, height, index) for index in range(int(fps * seconds))]
        stream = _frame_stream(width, height, frames, ticks, fps)
        for codec in ("h264", "hevc"):
            for mode in ("default", "software"):
                key = f"{codec}_{width}x{height}_{mode}"
                output = work / f"{key}.mp4"
                extra = ("--software",) if mode == "software" else ()
                encoded = _call(
                    helper,
                    "encode",
                    "--output",
                    str(output),
                    "--codec",
                    codec,
                    "--container",
                    "mp4",
                    "--quality",
                    "0.8",
                    *extra,
                    stdin=stream,
                )
                entry: dict = {"encode": encoded}
                if encoded["exit"] == 0 and output.is_file():
                    entry["bytes"] = output.stat().st_size
                    entry["probe"] = _call(helper, "probe", str(output))
                    for decode_mode, decode_extra in (
                        ("default", ()),
                        ("software", ("--software",)),
                    ):
                        decoded = _call(helper, "decode", str(output), *decode_extra)
                        payloads = decoded.pop("_payloads", [])
                        decoded["max_mean_luma_error"] = _luma_error(
                            frames, payloads, width, height
                        )
                        entry[f"decode_{decode_mode}"] = decoded
                    full = entry["decode_default"]
                    window = _call(
                        helper,
                        "decode",
                        str(output),
                        "--start-seconds",
                        "1.0",
                        "--duration-seconds",
                        "0.5",
                    )
                    window.pop("_payloads", None)
                    # Frames 30..44 lie in [1.0, 1.5); a decoder may start a frame early.
                    window["expected_frames"] = 15
                    window["ok"] = (
                        window["exit"] == 0
                        and 15 <= window.get("frames", 0) <= 16
                        and (window.get("first_seconds") or 0) >= 0.96
                        and (window.get("last_seconds") or 9) < 1.5
                    )
                    window["full_decode_seconds"] = full.get("seconds")
                    entry["decode_window"] = window
                    if (
                        codec == "h264"
                        and mode == "software"
                        and full.get("frames") == len(frames)
                        and (full.get("max_mean_luma_error") or 99) < 4
                        and window["ok"]
                    ):
                        software_h264_ok = True
                steps[key] = entry
    shutil.rmtree(work, ignore_errors=True)
    report["software_h264_end_to_end"] = software_h264_ok
    report["summary"] = _media_summary(steps)
    (out / "media-helper.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    print("\n".join(report["summary"]))
    return 0 if software_h264_ok else 1


def _media_summary(steps: dict) -> list[str]:
    lines = []
    for key, value in steps.items():
        if "encode" in value:
            encode = value["encode"]
            js = encode.get("json") or {}
            line = f"{key}: encode exit={encode['exit']} {encode['seconds']}s"
            if encode["exit"] == 0:
                line += f" encoder={js.get('encoder')!r} hardware={js.get('hardware')} bytes={value.get('bytes')}"
                for mode in ("default", "software"):
                    decoded = value.get(f"decode_{mode}", {})
                    line += (
                        f" | decode[{mode}] exit={decoded.get('exit')} frames={decoded.get('frames')}"
                        f" hw={decoded.get('header', {}).get('hardware')}"
                        f" err={decoded.get('max_mean_luma_error')}"
                    )
                window = value.get("decode_window", {})
                line += (
                    f" | window ok={window.get('ok')} frames={window.get('frames')}"
                    f" first={window.get('first_seconds')} last={window.get('last_seconds')}"
                    f" {window.get('seconds')}s vs full {window.get('full_decode_seconds')}s"
                )
            else:
                line += f" stderr={encode['stderr'][-300:]!r}"
            lines.append(line)
        else:
            lines.append(
                f"{key}: exit={value['exit']} {json.dumps(value.get('json'))[:600]} {value['stderr'][-300:]}"
            )
    return lines


# ---------------------------------------------------------------- scan check stress


def _combed_clip(path: Path, frames: int = 84, width: int = 320, height: int = 180) -> None:
    import av
    import numpy as np

    with av.open(str(path), "w") as container:
        stream = container.add_stream("ffv1", rate=30)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        for index in range(frames):
            image = np.full((height, width, 3), (220, 230, 240), np.uint8)
            x = (40 + index * 7) % (width - 60)
            image[40:120, x : x + 56] = (210, 90, 70)
            if index % 5 in (2, 3):
                image[1::2] = np.roll(image[1::2], 7, axis=1)
            for packet in stream.encode(av.VideoFrame.from_ndarray(image, format="rgb24")):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def scan_stress(iterations: int) -> int:
    import faulthandler

    import av

    from localsr.core.video_io import check_video_scan

    faulthandler.enable()
    print(f"av {av.__version__} libavfilter {av.library_versions.get('libavfilter')}", flush=True)
    with tempfile.TemporaryDirectory(prefix="lsr-scan-") as work:
        clip = Path(work) / "combed.mkv"
        _combed_clip(clip)
        for index in range(iterations):
            result = check_video_scan(str(clip))
            if index % 10 == 0 or index == iterations - 1:
                print(f"{index}: {result}", flush=True)
    print(f"scan-stress: {iterations} scan checks finished without a crash", flush=True)
    return 0


# ---------------------------------------------------------------- SDK redistribution terms


_RTF_DESTINATIONS = (
    "fonttbl colortbl stylesheet info pict listtable listoverridetable rsidtbl themedata "
    "colorschememapping latentstyles datastore xmlnstbl generator header footer"
).split()
_RTF_SYMBOLS = {
    "par": "\n",
    "line": "\n",
    "tab": "\t",
    "lquote": "\u2018",
    "rquote": "\u2019",
    "ldblquote": "\u201c",
    "rdblquote": "\u201d",
    "endash": "\u2013",
    "emdash": "\u2014",
    "bullet": "\u2022",
}


def rtf_to_text(rtf: str) -> str:
    """Plain text of an RTF licence: enough for reading and quoting its words."""
    out: list[str] = []
    skip_depth: int | None = None
    depth = 0
    index = 0
    while index < len(rtf):
        char = rtf[index]
        if char == "{":
            depth += 1
            index += 1
            if skip_depth is None:
                word = re.match(r"\\(\*|[a-zA-Z]+)", rtf[index:])
                if word and (word.group(1) == "*" or word.group(1) in _RTF_DESTINATIONS):
                    skip_depth = depth
            continue
        if char == "}":
            if skip_depth == depth:
                skip_depth = None
            depth -= 1
            index += 1
            continue
        if char == "\\":
            hex_byte = re.match(r"\\'([0-9a-fA-F]{2})", rtf[index:])
            unicode = re.match(r"\\u(-?\d+) ?\??", rtf[index:])
            control = re.match(r"\\([a-zA-Z]+)(-?\d+)? ?", rtf[index:])
            if hex_byte:
                text = bytes([int(hex_byte.group(1), 16)]).decode("cp1252", "replace")
                index += hex_byte.end()
            elif unicode:
                text = chr(int(unicode.group(1)) % 65536)
                index += unicode.end()
            elif control:
                text = _RTF_SYMBOLS.get(control.group(1), "")
                index += control.end()
            else:
                text = rtf[index + 1 : index + 2]
                text = text if text in "\\{}" else ""
                index += 2
            if skip_depth is None:
                out.append(text)
            continue
        if skip_depth is None and char not in "\r\n":
            out.append(char)
        index += 1
    lines = [line.strip() for line in "".join(out).splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"


def sdk_terms(out: Path, root: Path = SDK_ROOT) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if not root.is_dir():
        print(f"no Windows SDK at {root}")
        return 1
    wanted = re.compile(r"(redist|licen[cs]e|eula|third.?party|notice)", re.IGNORECASE)
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in {
            ".txt",
            ".rtf",
            ".htm",
            ".html",
            ".md",
        }:
            continue
        if not wanted.search(path.name) and "licenses" not in {p.lower() for p in path.parts}:
            continue
        if path.stat().st_size > 4_000_000:
            continue
        found.append(path)
    index = []
    for number, path in enumerate(found):
        raw = path.read_bytes()
        for encoding in ("utf-8-sig", "utf-16", "cp1252"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if path.suffix.lower() == ".rtf":
            text = rtf_to_text(text)
        name = f"{number:03d}-" + re.sub(r"[^A-Za-z0-9._-]+", "_", str(path.relative_to(root)))
        (out / (name + ".txt")).write_text(text, encoding="utf-8")
        (out / "raw").mkdir(exist_ok=True)
        shutil.copyfile(path, out / "raw" / (name + path.suffix))
        mentions = len(re.findall(r"dbghelp", text, re.IGNORECASE))
        index.append(
            {
                "path": str(path),
                "copy": name + ".txt",
                "bytes": len(raw),
                "dbghelp_mentions": mentions,
            }
        )
    (out / "index.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(index, indent=2))
    for entry in index:
        text = (out / entry["copy"]).read_text(encoding="utf-8")
        if entry["dbghelp_mentions"] or re.search(r"distributable code", text, re.IGNORECASE):
            print(f"\n===== {entry['path']} =====")
            print(text)
    dlls = sorted(root.rglob("dbghelp.dll"))
    print("\ndbghelp.dll copies in the SDK:")
    for dll in dlls:
        print(f"  {dll}  {json.dumps(dll_info(dll))}")
    return 0


# ---------------------------------------------------------------- DLL version resources


def dll_info(path: Path) -> dict:
    if sys.platform != "win32":
        return {"error": "version resources are read on Windows only"}
    version = ctypes.WinDLL("version")
    size = version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return {"error": "no version resource"}
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, buffer):
        return {"error": "GetFileVersionInfoW failed"}
    pointer = ctypes.c_void_p()
    length = ctypes.c_uint()
    version.VerQueryValueW(
        buffer, "\\VarFileInfo\\Translation", ctypes.byref(pointer), ctypes.byref(length)
    )
    codes = []
    if length.value >= 4:
        language, codepage = struct.unpack("<HH", ctypes.string_at(pointer.value, 4))
        codes.append(f"{language:04x}{codepage:04x}")
    codes += ["040904b0", "040904e4", "000004b0"]
    info: dict = {"bytes": path.stat().st_size}
    for field in (
        "CompanyName",
        "FileDescription",
        "FileVersion",
        "ProductName",
        "ProductVersion",
        "OriginalFilename",
        "LegalCopyright",
    ):
        for code in codes:
            if (
                version.VerQueryValueW(
                    buffer,
                    f"\\StringFileInfo\\{code}\\{field}",
                    ctypes.byref(pointer),
                    ctypes.byref(length),
                )
                and length.value
            ):
                info[field] = ctypes.wstring_at(pointer.value, length.value).rstrip("\0")
                break
    return info


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    media_parser = commands.add_parser("media")
    media_parser.add_argument("--helper", type=Path, required=True)
    media_parser.add_argument("--out", type=Path, required=True)
    stress_parser = commands.add_parser("scan-stress")
    stress_parser.add_argument("--iterations", type=int, default=100)
    terms_parser = commands.add_parser("sdk-terms")
    terms_parser.add_argument("--out", type=Path, required=True)
    terms_parser.add_argument("--root", type=Path, default=SDK_ROOT)
    info_parser = commands.add_parser("dll-info")
    info_parser.add_argument("paths", type=Path, nargs="+")
    args = parser.parse_args(argv)
    if args.command == "media":
        return media(args.helper.resolve(), args.out)
    if args.command == "scan-stress":
        return scan_stress(args.iterations)
    if args.command == "sdk-terms":
        return sdk_terms(args.out, args.root)
    for path in args.paths:
        print(json.dumps({"path": str(path), **dll_info(path)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
