from __future__ import annotations

import json
import math
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "packaging" / "icons"
MSIX_ASSETS = ROOT / "packaging" / "windows" / "msix" / "Assets"

# Monochrome palette matching localsr.com: obsidian card with light ink for the
# static single-file icon, paired with white + jet ink in macOS's .icon bundle.
DARK_TOP = (23, 23, 27, 255)
DARK_BOTTOM = (10, 10, 12, 255)
LIGHT_MARK = (244, 244, 245, 255)
DARK_RIM = (255, 255, 255, 34)
SUPERSAMPLE = 4
SQUIRCLE_EXPONENT = 4.6
SQUIRCLE_STEPS = 256

MSIX_LOGOS = (
    ("StoreLogo.png", 50),
    ("Square44x44Logo.png", 44),
    ("Square150x150Logo.png", 150),
)


def _squircle_polygon(
    box: tuple[float, float, float, float],
    exponent: float = SQUIRCLE_EXPONENT,
    steps: int = SQUIRCLE_STEPS,
) -> list[tuple[float, float]]:
    x0, y0, x1, y1 = box
    cx = (x0 + x1) / 2
    cy = (y0 + y1) / 2
    rx = (x1 - x0) / 2
    ry = (y1 - y0) / 2
    power = 2.0 / exponent
    points: list[tuple[float, float]] = []
    for i in range(steps):
        theta = (2.0 * math.pi * i) / steps
        cos_t = math.cos(theta)
        sin_t = math.sin(theta)
        px = cx + math.copysign(abs(cos_t) ** power, cos_t) * rx
        py = cy + math.copysign(abs(sin_t) ** power, sin_t) * ry
        points.append((px, py))
    return points


def _squircle_mask(canvas: int, box: tuple[float, float, float, float]) -> Image.Image:
    mask = Image.new("L", (canvas, canvas), 0)
    ImageDraw.Draw(mask).polygon(_squircle_polygon(box), fill=255)
    return mask


def render_icon(size: int, compact: bool = False) -> Image.Image:
    """Monochrome viewfinder crop marks around one focal pixel (localsr.com mark).

    ``compact`` fills more of the canvas with heavier marks for favicons, MSIX
    tiles and 16-64 px sizes where the standard macOS icon margin would shrink it.
    """
    canvas = size * SUPERSAMPLE
    unit = canvas / 1024.0

    def u(value: float) -> float:
        return value * unit

    inset = u(40) if compact else u(100)
    body = (inset, inset, canvas - inset, canvas - inset)
    if compact:
        frame_start, frame_end = u(208), u(816)
        arm, stroke = u(194), u(84)
        pixel_size, pixel_radius = u(204), round(u(24))
    else:
        # Matches the full-bleed 224..800 mark scaled cleanly into the 824 px body.
        frame_start, frame_end = u(280), u(744)
        arm, stroke = u(150), u(55)
        pixel_size, pixel_radius = u(142), round(u(18))

    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    if not compact:
        shadow_box = (body[0], body[1] + u(14), body[2], body[3] + u(14))
        shadow = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).polygon(_squircle_polygon(shadow_box), fill=(0, 0, 0, 95))
        image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(u(22))))

    card = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    card_draw = ImageDraw.Draw(card)
    top_y = int(round(inset))
    bottom_y = int(round(canvas - inset))
    span = max(1, bottom_y - top_y)
    for y in range(top_y, bottom_y + 1):
        t = (y - top_y) / span
        card_draw.line(
            (top_y, y, bottom_y, y),
            fill=tuple(round(a + (b - a) * t) for a, b in zip(DARK_TOP, DARK_BOTTOM, strict=True)),
        )
    outer_mask = _squircle_mask(canvas, body)
    card.putalpha(outer_mask)
    image.alpha_composite(card)

    # Subtle 1 px rim so the dark squircle separates cleanly on dark docks/taskbars.
    rim_width = max(1.0, u(4))
    inner_box = (
        body[0] + rim_width,
        body[1] + rim_width,
        body[2] - rim_width,
        body[3] - rim_width,
    )
    inner_mask = _squircle_mask(canvas, inner_box)
    rim_alpha = Image.eval(outer_mask, lambda a: a)
    rim_mask = Image.new("L", (canvas, canvas), 0)
    rim_pixels = bytes(
        max(0, o - i) for o, i in zip(rim_alpha.tobytes(), inner_mask.tobytes(), strict=True)
    )
    rim_mask.frombytes(rim_pixels)
    rim_layer = Image.new("RGBA", (canvas, canvas), DARK_RIM[:3] + (255,))
    rim_layer.putalpha(Image.eval(rim_mask, lambda v: round(v * DARK_RIM[3] / 255)))
    image.alpha_composite(rim_layer)

    draw = ImageDraw.Draw(image)
    x0, x1 = frame_start, frame_end
    s = stroke
    # Four crisp square-cut L-shaped corner brackets matching the website SVG.
    brackets = (
        [
            (x0, x0 + arm),
            (x0, x0),
            (x0 + arm, x0),
            (x0 + arm, x0 + s),
            (x0 + s, x0 + s),
            (x0 + s, x0 + arm),
        ],
        [
            (x1 - arm, x0),
            (x1, x0),
            (x1, x0 + arm),
            (x1 - s, x0 + arm),
            (x1 - s, x0 + s),
            (x1 - arm, x0 + s),
        ],
        [
            (x1, x1 - arm),
            (x1, x1),
            (x1 - arm, x1),
            (x1 - arm, x1 - s),
            (x1 - s, x1 - s),
            (x1 - s, x1 - arm),
        ],
        [
            (x0 + arm, x1),
            (x0, x1),
            (x0, x1 - arm),
            (x0 + s, x1 - arm),
            (x0 + s, x1 - s),
            (x0 + arm, x1 - s),
        ],
    )
    for polygon in brackets:
        draw.polygon(polygon, fill=LIGHT_MARK)

    center = canvas / 2
    half_px = pixel_size / 2
    draw.rounded_rectangle(
        (center - half_px, center - half_px, center + half_px, center + half_px),
        radius=pixel_radius,
        fill=LIGHT_MARK,
    )
    return image.resize((size, size), Image.Resampling.LANCZOS)


def _mark_svg(fill: str) -> str:
    x0, x1, arm, s = 224, 800, 186, 68
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">\n'
        f'  <g fill="{fill}">\n'
        f'    <path d="M {x0} {x0 + arm} V {x0} H {x0 + arm} V {x0 + s} H {x0 + s} V {x0 + arm} Z"/>\n'
        f'    <path d="M {x1 - arm} {x0} H {x1} V {x0 + arm} H {x1 - s} V {x0 + s} H {x1 - arm} Z"/>\n'
        f'    <path d="M {x1} {x1 - arm} V {x1} H {x1 - arm} V {x1 - s} H {x1 - s} V {x1 - arm} Z"/>\n'
        f'    <path d="M {x0 + arm} {x1} H {x0} V {x1 - arm} H {x0 + s} V {x1 - s} H {x0 + arm} Z"/>\n'
        '    <rect x="424" y="424" width="176" height="176" rx="22"/>\n'
        "  </g>\n"
        "</svg>\n"
    )


def write_apple_icon_bundle(bundle_dir: Path) -> None:
    """Write an Icon Composer .icon bundle pairing light (default) and dark appearances."""
    assets_dir = bundle_dir / "Assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (assets_dir / "mark-dark-ink.svg").write_text(_mark_svg("#111113"), encoding="utf-8")
    (assets_dir / "mark-light-ink.svg").write_text(_mark_svg("#F4F4F5"), encoding="utf-8")

    manifest = {
        "fill-specializations": [
            {
                "value": {
                    "linear-gradient": [
                        "srgb:1.00000,1.00000,1.00000,1.00000",
                        "srgb:0.92549,0.92549,0.93725,1.00000",
                    ]
                }
            },
            {
                "appearance": "dark",
                "value": {
                    "linear-gradient": [
                        "srgb:0.09020,0.09020,0.10588,1.00000",
                        "srgb:0.03922,0.03922,0.04706,1.00000",
                    ]
                },
            },
        ],
        "groups": [
            {
                "layers": [
                    {
                        "name": "MarkLight",
                        "image-name": "mark-dark-ink.svg",
                        "hidden-specializations": [
                            {"value": False},
                            {"appearance": "dark", "value": True},
                            {"appearance": "tinted", "value": True},
                        ],
                    },
                    {
                        "name": "MarkDark",
                        "image-name": "mark-light-ink.svg",
                        "hidden-specializations": [
                            {"value": True},
                            {"appearance": "dark", "value": False},
                            {"appearance": "tinted", "value": False},
                        ],
                    },
                ],
                "shadow": {"kind": "none", "opacity": 0.0},
                "translucency": {"enabled": False, "value": 0.0},
            }
        ],
        "supported-platforms": {"squares": "shared"},
    }
    (bundle_dir / "icon.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _xcode_developer_dir() -> str | None:
    if os.environ.get("DEVELOPER_DIR"):
        return os.environ["DEVELOPER_DIR"]
    xcode_dev = Path("/Applications/Xcode.app/Contents/Developer")
    if xcode_dev.is_dir():
        return str(xcode_dev)
    return None


def compile_macos_asset_catalog(bundle_dir: Path, destination: Path) -> None:
    env = dict(os.environ)
    developer_dir = _xcode_developer_dir()
    if developer_dir:
        env["DEVELOPER_DIR"] = developer_dir
    with tempfile.TemporaryDirectory() as tmp:
        out_dir = Path(tmp)
        subprocess.run(
            [
                "xcrun",
                "actool",
                str(bundle_dir),
                "--compile",
                str(out_dir),
                "--output-format",
                "human-readable-text",
                "--warnings",
                "--errors",
                "--output-partial-info-plist",
                str(out_dir / "partial.plist"),
                "--app-icon",
                "LocalSR",
                "--include-all-app-icons",
                "--enable-on-demand-resources",
                "NO",
                "--development-region",
                "en",
                "--target-device",
                "mac",
                "--minimum-deployment-target",
                "14.0",
                "--platform",
                "macosx",
            ],
            env=env,
            check=True,
        )
        shutil.copy2(out_dir / "Assets.car", destination)


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    MSIX_ASSETS.mkdir(parents=True, exist_ok=True)

    master = render_icon(1024)
    master.save(OUTPUT / "LocalSR.png", optimize=True)
    compact = render_icon(256, compact=True)
    compact.save(
        OUTPUT / "LocalSR.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    for favicon in (32, 64, 180):
        render_icon(favicon, compact=True).save(OUTPUT / f"favicon-{favicon}.png", optimize=True)
    for filename, size in MSIX_LOGOS:
        render_icon(size, compact=True).save(MSIX_ASSETS / filename, optimize=True)

    icon_bundle = OUTPUT / "LocalSR.icon"
    write_apple_icon_bundle(icon_bundle)

    if platform.system() == "Darwin":
        with tempfile.TemporaryDirectory() as tmp:
            iconset = Path(tmp) / "LocalSR.iconset"
            iconset.mkdir()
            for logical in (16, 32, 128, 256, 512):
                for scale, suffix in ((1, ""), (2, "@2x")):
                    pixels = logical * scale
                    variant = render_icon(pixels, compact=pixels <= 64)
                    variant.save(iconset / f"icon_{logical}x{logical}{suffix}.png")
            subprocess.run(
                [
                    "iconutil",
                    "--convert",
                    "icns",
                    str(iconset),
                    "--output",
                    str(OUTPUT / "LocalSR.icns"),
                ],
                check=True,
            )
        compile_macos_asset_catalog(icon_bundle, OUTPUT / "Assets.car")


if __name__ == "__main__":
    main()
