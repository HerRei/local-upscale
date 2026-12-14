#!/usr/bin/env python3
"""Generate an odd-input corpus (images and videos) for regression and CLI edge-case checks."""

from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
import zlib
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import tifffile
from PIL import Image, ImageCms


def _gradient_rgb(width: int, height: int) -> np.ndarray:
    x = np.linspace(0, 255, width, dtype=np.uint8)[None, :]
    y = np.linspace(0, 255, height, dtype=np.uint8)[:, None]
    r = np.broadcast_to(x, (height, width))
    g = np.broadcast_to(y, (height, width))
    b = np.full((height, width), 120, dtype=np.uint8)
    return np.stack([r, g, b], axis=-1)


def _write_png_16(path: Path, pixels_rgb16: np.ndarray) -> None:
    """Write a 16-bit RGB PNG using standard-library zlib and struct."""
    height, width, channels = pixels_rgb16.shape
    assert channels == 3 and pixels_rgb16.dtype == np.uint16
    raw_rows = bytearray()
    be = pixels_rgb16.astype(">u2")
    for row in be:
        raw_rows.append(0)
        raw_rows.extend(row.tobytes())

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 16, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    payload = (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    )
    path.write_bytes(payload)


def _icc_bytes(profile_name: str) -> bytes:
    colorsync = Path("/System/Library/ColorSync/Profiles") / profile_name
    if colorsync.is_file():
        return colorsync.read_bytes()
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def generate_images(out_dir: Path) -> dict[str, Path]:
    """Create the odd-image corpus and return a mapping of case name to path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cases: dict[str, Path] = {}
    rgb = Image.fromarray(_gradient_rgb(48, 32), mode="RGB")

    # 1. CMYK JPEG
    cmyk_path = out_dir / "cmyk.jpg"
    rgb.convert("CMYK").save(cmyk_path, format="JPEG", quality=92)
    cases["cmyk_jpeg"] = cmyk_path

    # 2. Progressive JPEG
    prog_path = out_dir / "progressive.jpg"
    rgb.save(prog_path, format="JPEG", progressive=True, quality=92)
    cases["progressive_jpeg"] = prog_path

    # 3-4. JPEG with EXIF orientations 6 and 8 (stored 48x32 -> upright 32x48)
    for orientation in (6, 8):
        exif = Image.Exif()
        exif[274] = orientation
        p = out_dir / f"exif_rot{orientation}.jpg"
        rgb.save(p, format="JPEG", quality=92, exif=exif)
        cases[f"exif_orientation_{orientation}"] = p

    # 5. 16-bit PNG
    png16_path = out_dir / "rgb_16bit.png"
    grad16 = (_gradient_rgb(48, 32).astype(np.uint16)) * 257
    _write_png_16(png16_path, grad16)
    cases["png_16bit"] = png16_path

    # 6. 16-bit TIFF
    tif16_path = out_dir / "rgb_16bit.tif"
    tifffile.imwrite(tif16_path, grad16, photometric="rgb")
    cases["tiff_16bit"] = tif16_path

    # 7. Float TIFF (greyscale accepted, RGB refused cleanly)
    float_grey_path = out_dir / "float_grey.tif"
    ramp = np.tile(np.linspace(0.0, 1.0, 48, dtype=np.float32), (32, 1))
    tifffile.imwrite(float_grey_path, ramp, photometric="minisblack")
    cases["float_tiff_grey"] = float_grey_path

    float_rgb_path = out_dir / "float_rgb.tif"
    rgb_f = _gradient_rgb(32, 32).astype(np.float32) / 255.0
    tifffile.imwrite(float_rgb_path, rgb_f, photometric="rgb")
    cases["float_tiff_rgb"] = float_rgb_path

    # 8. Grey + alpha PNG
    la_path = out_dir / "grey_alpha.png"
    l_band = Image.fromarray(_gradient_rgb(48, 32)[:, :, 0], mode="L")
    alpha_band = Image.new("L", (48, 32), 255)
    for x in range(24):
        for y in range(32):
            alpha_band.putpixel((x, y), 96)
    Image.merge("LA", (l_band, alpha_band)).save(la_path, format="PNG")
    cases["grey_alpha_png"] = la_path

    # 9. Palette PNG with transparency
    pal_path = out_dir / "palette_alpha.png"
    pal_img = Image.new("P", (48, 32), 0)
    palette = [0, 0, 0, 220, 40, 40, 40, 200, 40] + [0] * (256 * 3 - 9)
    pal_img.putpalette(palette)
    for y in range(32):
        for x in range(16, 32):
            pal_img.putpixel((x, y), 1)
        for x in range(32, 48):
            pal_img.putpixel((x, y), 2)
    pal_img.save(pal_path, format="PNG", transparency=0)
    cases["palette_alpha_png"] = pal_path

    # 10-11. Extreme dimensions: 1x1 and 3x2000
    tiny_path = out_dir / "tiny_1x1.png"
    Image.new("RGB", (1, 1), (180, 90, 45)).save(tiny_path, format="PNG")
    cases["size_1x1"] = tiny_path

    thin_path = out_dir / "thin_3x2000.png"
    Image.fromarray(_gradient_rgb(3, 2000), mode="RGB").save(thin_path, format="PNG")
    cases["size_3x2000"] = thin_path

    # 12. 12000x9000 (108 MP, accepted) and 14000x13000 (182 MP > MAX_INPUT_PIXELS, refused)
    large_path = out_dir / "large_12000x9000.png"
    Image.new("RGB", (12000, 9000), (64, 128, 192)).save(large_path, format="PNG", compress_level=1)
    cases["large_12000x9000"] = large_path

    oversized_path = out_dir / "oversized_14000x13000.png"
    Image.new("RGB", (14000, 13000), (64, 128, 192)).save(
        oversized_path, format="PNG", compress_level=1
    )
    cases["oversized_14000x13000"] = oversized_path

    # 13. ICC profiles (Display P3, Adobe RGB)
    for tag, profile_name in (
        ("display_p3", "Display P3.icc"),
        ("adobe_rgb", "AdobeRGB1998.icc"),
    ):
        icc_path = out_dir / f"icc_{tag}.png"
        Image.new("RGB", (48, 32), (200, 70, 50)).save(
            icc_path, format="PNG", icc_profile=_icc_bytes(profile_name)
        )
        cases[f"icc_{tag}"] = icc_path

    # 14. Animated WebP and animated GIF
    frames = [
        Image.new("RGB", (48, 32), (220, 40, 40)),
        Image.new("RGB", (48, 32), (40, 220, 40)),
        Image.new("RGB", (48, 32), (40, 40, 220)),
    ]
    webp_path = out_dir / "anim.webp"
    frames[0].save(webp_path, format="WEBP", save_all=True, append_images=frames[1:], duration=100)
    cases["animated_webp"] = webp_path

    gif_path = out_dir / "anim.gif"
    frames[0].save(gif_path, format="GIF", save_all=True, append_images=frames[1:], duration=100)
    cases["animated_gif"] = gif_path

    # 15. Truncated JPEG
    full_jpg = out_dir / "_full_tmp.jpg"
    rgb.save(full_jpg, format="JPEG", quality=95)
    raw_jpg = full_jpg.read_bytes()
    full_jpg.unlink()
    trunc_jpg = out_dir / "truncated.jpg"
    trunc_jpg.write_bytes(raw_jpg[: max(32, len(raw_jpg) // 3)])
    cases["truncated_jpeg"] = trunc_jpg

    # 16. Zero-byte file
    zero_path = out_dir / "empty.png"
    zero_path.write_bytes(b"")
    cases["zero_byte"] = zero_path

    # 17. Wrong extension (PNG bytes with .jpg extension)
    wrong_ext_path = out_dir / "png_bytes_named.jpg"
    Image.new("RGB", (48, 32), (80, 140, 200)).save(wrong_ext_path, format="PNG")
    cases["wrong_extension"] = wrong_ext_path

    # 18. Unicode / emoji / spaces in folder and file names
    unicode_dir = out_dir / "café 📁 日本語"
    unicode_dir.mkdir(parents=True, exist_ok=True)
    unicode_path = unicode_dir / "héllo 🎉 world.png"
    rgb.save(unicode_path, format="PNG")
    cases["unicode_emoji_spaces"] = unicode_path

    return cases


def _run_ffmpeg(binary: str, *args: object) -> None:
    subprocess.run(
        [binary, "-y", "-v", "error", *[str(a) for a in args]],
        check=True,
        capture_output=True,
        text=True,
    )


def generate_videos(out_dir: Path, ffmpeg_bin: str | None = None) -> dict[str, Path]:
    """Create the odd-video corpus using local ffmpeg and PyAV."""
    binary = ffmpeg_bin or shutil.which("ffmpeg")
    if not binary:
        return {}
    out_dir.mkdir(parents=True, exist_ok=True)
    cases: dict[str, Path] = {}

    # 1. VFR MP4 (non-uniform timestamps via PyAV)
    vfr_path = out_dir / "vfr.mp4"
    with av.open(str(vfr_path), mode="w") as container:
        stream = container.add_stream("libx264", rate=30)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        stream.time_base = Fraction(1, 1000)
        stream.codec_context.time_base = Fraction(1, 1000)
        pts_ms = [0, 33, 100, 133, 250, 283, 400, 450]
        for idx, pts in enumerate(pts_ms):
            arr = np.full((48, 64, 3), (idx * 25, 100, 180), dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(arr, format="rgb24")
            frame.pts = pts
            frame.time_base = Fraction(1, 1000)
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    cases["video_vfr"] = vfr_path

    # 2. Odd size 1918x1078
    odd_hd = out_dir / "odd_1918x1078.mp4"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=1918x1078:rate=25:duration=0.2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        odd_hd,
    )
    cases["video_odd_1918x1078"] = odd_hd

    # 3. Odd width 853x480 (MKV FFV1 yuv444p since yuv420p forbids odd width)
    odd_853 = out_dir / "odd_853x480.mkv"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=853x480:rate=24:duration=0.25",
        "-c:v",
        "ffv1",
        "-pix_fmt",
        "gbrp",
        odd_853,
    )
    cases["video_odd_853x480"] = odd_853

    # 4. Anamorphic SAR (160x120 with SAR 4:3)
    sar_path = out_dir / "anamorphic_sar.mp4"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x120:rate=25:duration=0.4",
        "-vf",
        "setsar=4/3",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        sar_path,
    )
    cases["video_anamorphic_sar"] = sar_path

    # 5. 10-bit HEVC
    hevc10 = out_dir / "hevc_10bit.mp4"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=0.4",
        "-c:v",
        "libx265",
        "-pix_fmt",
        "yuv420p10le",
        "-tag:v",
        "hvc1",
        hevc10,
    )
    cases["video_10bit_hevc"] = hevc10

    # 6. HDR HLG
    hlg = out_dir / "hdr_hlg.mp4"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=0.4",
        "-c:v",
        "libx265",
        "-pix_fmt",
        "yuv420p10le",
        "-tag:v",
        "hvc1",
        "-color_primaries",
        "bt2020",
        "-color_trc",
        "arib-std-b67",
        "-colorspace",
        "bt2020nc",
        "-x265-params",
        "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
        hlg,
    )
    cases["video_hdr_hlg"] = hlg

    # 7. Rotation metadata (90 degrees)
    rot_path = out_dir / "rotated_90.mp4"
    _run_ffmpeg(
        binary,
        "-display_rotation",
        "90",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=0.4",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        rot_path,
    )
    cases["video_rotation_90"] = rot_path

    # 8. No audio
    no_audio = out_dir / "no_audio.mp4"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=0.4",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        no_audio,
    )
    cases["video_no_audio"] = no_audio

    # 9. Two audio tracks
    two_audio = out_dir / "two_audio.mkv"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=0.4",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=0.4",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=880:sample_rate=48000:duration=0.4",
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-map",
        "2:a",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "libopus",
        two_audio,
    )
    cases["video_two_audio"] = two_audio

    # 10. Subtitles
    srt = out_dir / "_captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,350\nOdd corpus subtitle\n", encoding="utf-8")
    subs = out_dir / "subtitles.mkv"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=0.4",
        "-i",
        srt,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:s",
        "srt",
        "-metadata:s:s:0",
        "language=eng",
        subs,
    )
    srt.unlink()
    cases["video_subtitles"] = subs

    # 11. Truncated MP4
    full_mp4 = out_dir / "_full_clip.mp4"
    _run_ffmpeg(
        binary,
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=1.2",
        "-c:v",
        "libvpx-vp9",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "faststart",
        full_mp4,
    )
    raw_mp4 = full_mp4.read_bytes()
    full_mp4.unlink()
    trunc_mp4 = out_dir / "truncated.mp4"
    trunc_mp4.write_bytes(raw_mp4[: int(len(raw_mp4) * 0.55)])
    cases["video_truncated_mp4"] = trunc_mp4

    return cases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True, help="Directory for fixtures.")
    parser.add_argument("--skip-videos", action="store_true", help="Generate images only.")
    args = parser.parse_args(argv)

    images = generate_images(args.output_dir / "images")
    videos = {} if args.skip_videos else generate_videos(args.output_dir / "videos")
    for name, path in {**images, **videos}.items():
        print(f"{name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
