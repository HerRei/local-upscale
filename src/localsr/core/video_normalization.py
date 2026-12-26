"""Normalize the display geometry and interlaced fields of older recordings."""

from collections import Counter
from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from fractions import Fraction

import av
import numpy as np

# Whether the media runtime has FFmpeg's inverse telecine and interlace detector: read by the
# handshake without loading PyAV, so it lives in media_features.
from localsr.core.media_features import INVERSE_TELECINE_FILTERS as INVERSE_TELECINE_FILTERS
from localsr.core.media_features import (
    inverse_telecine_available as inverse_telecine_available,
)

# codec_context.field_order (AV_FIELD_PROGRESSIVE, TT, BB, TB, BT), named by the field
# FFmpeg documents as shown first.
_STREAM_FIELD_ORDERS = {1: "progressive", 2: "tff", 3: "bff", 4: "bff", 5: "tff"}


def square_pixel_width(stream, width):
    aspect = getattr(stream, "sample_aspect_ratio", None)
    if not aspect or aspect == 1:
        return width
    display_width = round(width * aspect)
    if display_width < 1 or display_width > width * 8:
        raise ValueError("Video has an invalid or unsupported pixel aspect ratio.")
    return display_width


def stream_field_order(stream) -> str:
    """What the stream header says: ``progressive``, ``tff``, ``bff`` or ``unknown``."""
    return _STREAM_FIELD_ORDERS.get(int(getattr(stream.codec_context, "field_order", 0)), "unknown")


def _pull_all(graph):
    while True:
        try:
            yield graph.pull()
        except (av.error.BlockingIOError, av.error.EOFError):
            return


def _single_filter_graph(template: av.VideoFrame, name: str, options: str):
    graph = av.filter.Graph()
    # For two pictures, starting a thread pool costs more than it saves.
    graph.threads = 1
    source = graph.add_buffer(template=template)
    step = graph.add(name, options)
    sink = graph.add("buffersink")
    source.link_to(step)
    step.link_to(sink)
    graph.configure()
    return graph


def flagged_field_order(frame: av.VideoFrame) -> str:
    """``tff`` or ``bff`` for a frame flagged interlaced, ``""`` for one that is not.

    PyAV shows the interlaced flag but not which field comes first, and the bundled FFmpeg
    has no filter that reports it. bwdif reads it, so two grey copies that keep the flags
    are split: black, then white on the even rows only. The first half-picture of the
    second copy keeps either its white even rows (top first) or its black odd rows (bottom
    first). One copy would not tell: with nothing moving, bwdif weaves both fields back.
    """
    if not frame.interlaced_frame:
        return ""
    copies = _single_filter_graph(frame, "format", "pix_fmts=gray")
    pictures = []
    for pts, even_rows in enumerate((0, 255)):
        copies.push(frame)
        picture = copies.pull()
        picture.make_writable()
        plane = picture.planes[0]
        rows = np.zeros((picture.height, plane.line_size), np.uint8)
        rows[0::2] = even_rows
        plane.update(rows.tobytes())
        picture.pts = pts
        pictures.append(picture)
    split = _single_filter_graph(pictures[0], "bwdif", "mode=send_field:parity=auto:deint=all")
    fields = []
    for picture in (*pictures, None):
        split.push(picture)
        fields.extend(_pull_all(split))
    return "tff" if fields[2].to_ndarray(format="gray")[0::2].min() == 255 else "bff"


# A 3:2 pulldown turns 23.976 or 24 fps film into 29.97 or 30 fps video; Film's decimate
# drops one frame in five, which is right only for frames at those rates.
FILM_SOURCE_RATES = (Fraction(30000, 1001), Fraction(30))


def is_film_rate(fps: float) -> bool:
    """Whether frames come at 29.97 or 30 per second, within 0.1 %."""
    return fps > 0 and any(abs(fps / float(rate) - 1) <= 0.001 for rate in FILM_SOURCE_RATES)


@dataclass(frozen=True)
class Deinterlace:
    """A job's deinterlace step, run on the decoder's own frames, where the field flags are.

    ``field`` mode gives every field its own frame at twice the rate. Parity ``auto`` splits
    a flagged frame in its own order and an unflagged stream in the order its header gives.
    ``film`` undoes a 3:2 pulldown: fieldmatch puts each film frame's two fields back
    together, bwdif deinterlaces what it could not match, and decimate drops the one
    repeated frame in every five, so 29.97 fps becomes 23.976 fps. (``detect`` is decided
    before decoding, by :func:`check_scan`.) Two modes only the scan check picks: ``match``
    pairs the fields like ``film`` but keeps every frame (fields that pair at a rate no
    pulldown makes), and ``keep`` leaves every frame as decoded, flagged or not.
    """

    mode: str = "frame"
    parity: str = "auto"

    @property
    def frames_per_source_frame(self) -> Fraction:
        return Fraction({"field": 2, "film": Fraction(4, 5)}.get(self.mode, 1))

    def filter_chain(self, stream, first: av.VideoFrame) -> list[tuple[str, str]]:
        """The filters this step runs, as (name, options); none for ``keep``."""
        if self.mode == "keep":
            return []
        if self.mode not in {"film", "match"}:
            return [("bwdif", self.bwdif_options(stream, first))]
        parity = self.parity
        if parity == "auto" and not first.interlaced_frame:
            header = stream_field_order(stream)
            parity = header if header in {"tff", "bff"} else "auto"
        # fieldmatch's own auto reads the frame's flag, and takes top first without one.
        order = {"tff": "tff", "bff": "bff"}.get(parity, "auto")
        chain = [
            ("fieldmatch", f"order={order}:combmatch=full"),
            ("bwdif", "mode=send_frame:parity=auto:deint=interlaced"),
        ]
        return [*chain, ("decimate", "cycle=5")] if self.mode == "film" else chain

    def bwdif_options(self, stream, first: av.VideoFrame) -> str:
        send = "send_field" if self.mode == "field" else "send_frame"
        parity, deint = self.parity, "all"
        if parity == "auto" and first.interlaced_frame:
            # bwdif follows each frame's own flag. In field mode an unflagged frame must
            # still give two frames, or the doubled rate loses time.
            if self.mode == "frame":
                deint = "interlaced"
        elif parity == "auto":
            header = stream_field_order(stream)
            parity = header if header in {"tff", "bff"} else "auto"
        return f"mode={send}:parity={parity}:deint={deint}"


def display_frames(
    container,
    stream,
    cancel_event=None,
    deinterlace: Deinterlace | None = None,
    decoded: Iterable[av.VideoFrame] | None = None,
):
    """Deinterlace flagged frames at the original frame rate with bounded delay.

    Progressive sources bypass the filter. BWDIF emits one progressive frame
    per source frame so trim indices and source timestamps remain meaningful.
    A job's ``deinterlace`` step replaces that filter and runs from the first
    frame; in field mode it emits two frames per source frame. ``decoded``
    stands in for the container's frames when the caller has read some already.
    """
    graph = None
    # A step that keeps the frames as they are also keeps them from the default bwdif.
    untouched = deinterlace is not None and deinterlace.mode == "keep"

    for frame in container.decode(stream) if decoded is None else decoded:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        if graph is None and not untouched and (deinterlace is not None or frame.interlaced_frame):
            chain = (
                deinterlace.filter_chain(stream, frame)
                if deinterlace is not None
                else [("bwdif", "mode=send_frame:parity=auto:deint=interlaced")]
            )
            graph = _filter_graph(frame, stream, chain)
        if graph is None:
            yield frame
        else:
            graph.push(frame)
            yield from _pull_all(graph)
    if graph is not None:
        graph.push(None)
        yield from _pull_all(graph)


def _filter_graph(template: av.VideoFrame, stream, chain: list[tuple[str, str]]):
    """A graph running ``chain`` on frames like ``template`` from ``stream``.

    The source states the stream's frame rate, which decimate needs to time its output.
    """
    graph = av.filter.Graph()
    graph.threads = 2
    rate = stream.average_rate or stream.guessed_rate or Fraction(25)
    time_base = template.time_base or stream.time_base or 1 / Fraction(rate)
    aspect = getattr(stream, "sample_aspect_ratio", None) or Fraction(1)
    source = graph.add(
        "buffer",
        f"video_size={template.width}x{template.height}:pix_fmt={template.format.name}"
        f":time_base={time_base.numerator}/{time_base.denominator}"
        f":frame_rate={rate.numerator}/{rate.denominator}"
        f":pixel_aspect={aspect.numerator}/{aspect.denominator}",
    )
    upstream = source
    for name, options in chain:
        step = graph.add(name, options)
        upstream.link_to(step)
        upstream = step
    sink = graph.add("buffersink")
    upstream.link_to(sink)
    graph.configure()
    return graph


# How many frames the scan check reads from the start of a video: 24 cycles of a 3:2
# pulldown, about four seconds.
SCAN_CHECK_FRAMES = 120


@dataclass(frozen=True)
class ScanCheck:
    """What FFmpeg's idet saw in a video's frames, flags or no flags.

    ``kind`` is ``film`` (a 3:2 pulldown, which Film undoes), ``interlaced``, ``progressive``,
    or ``unknown`` when too few frames move to tell. ``field_order`` is ``tff`` or ``bff``
    for the first two. ``combed`` and ``progressive`` count idet's multi-frame verdicts;
    ``residual`` is the share of combed frames (single-frame verdicts) still combed once
    fieldmatch has paired the fields.
    """

    kind: str
    field_order: str
    frames: int
    combed: int
    progressive: int
    residual: float
    # Film found from a repeated frame in every five rather than from paired fields: a
    # pulldown that was field-matched already but not decimated.
    duplicates: bool = False

    def as_dict(self) -> dict:
        return {
            "scan": self.kind,
            "field_order": self.field_order,
            "frames": self.frames,
            "combed": self.combed,
            "progressive": self.progressive,
            "residual": round(self.residual, 3),
            "duplicates": self.duplicates,
        }


# Thresholds, measured on generated, FFmpeg-telecined and real clips (the 0.7.0 scan check
# measurements; tests/test_video_scan.py keeps the generated cases): progressive video has
# almost no combed frames in idet's multi-frame verdicts. A 3:2 pulldown combs two frames in
# five, and fieldmatch pairs their fields again (residual 0.00 to 0.03); video interlaced
# field by field stays combed (residual 0.5 to 1.0), whatever fields are paired.
_MIN_DECIDED = 12
SCAN_MIN_DECIDED = _MIN_DECIDED
_PROGRESSIVE_BELOW = 0.1
_FILM_RESIDUAL_BELOW = 0.25
# 3:2 pulldown cadence on same-parity field differences: in every 5-frame cycle, the first
# field repeats at phase p and the second at (p + 2) mod 5, even on flat animation where
# fieldmatch's idet residual stays above 0.25.
_PULLDOWN_CADENCE_BELOW = 0.35
# Spatial comb excess on moving pixels: on progressive scrolling screen recordings, idet can
# flag thin text strokes as combed even though inter-line interpolation error never exceeds
# within-field vertical gradient on moving regions.
_COMB_MOTION_THRESHOLD = 10.0
_COMB_MIN_MOVING_PIXELS = 32
_COMB_MIN_FRAMES = 4
_COMB_EXCESS_BELOW = 0.0
# A field-matched pulldown that kept its repeated frames: the change from one frame to the
# next drops to almost nothing (below a fifth of the clip's median change) once in five
# frames, at the same place of the cycle, for at least two thirds of the cycles.
_DUPLICATE_BELOW = 0.2
_DUPLICATE_CADENCE = 0.8
_DUPLICATE_SHARE = 2 / 3


def check_scan(frames: Iterable[av.VideoFrame], cancel_event=None) -> ScanCheck:
    """Run idet over ``frames``, and again after fieldmatch in either field order, and say
    how the video was scanned. Each frame is decoded once and pushed to the three graphs."""
    frames = iter(frames)
    first = next(frames, None)
    if first is None:
        return ScanCheck("unknown", "", 0, 0, 0, 0.0)
    # idet in FFmpeg 8.1 reads the frames before and after the current one with the current
    # frame's row stride (fixed upstream after 8.1.3, commit 27f61c0ff5). The frames reaching
    # it can have different strides: the decoder's padded pictures next to make_writable's
    # copies, and fieldmatch's passed-through frames next to the ones it weaves into buffers
    # of its own. idet then read other rows or past the end of a picture: verdicts that
    # changed from run to run, and an access violation on Windows (G9). copy puts every frame
    # into a buffer of the same pool, so idet only sees one stride.
    graphs = {
        "": _filter_graph_without_rate(first, [("copy", ""), ("idet", "")]),
        **{
            order: _filter_graph_without_rate(
                first,
                [("fieldmatch", f"order={order}:combmatch=none"), ("copy", ""), ("idet", "")],
            )
            for order in ("tff", "bff")
        },
    }
    verdicts: dict[str, list[tuple[str, str]]] = {name: [] for name in graphs}
    changes: list[float] = []
    top_diffs: list[float] = []
    bot_diffs: list[float] = []
    moving_combs: list[float] = []
    previous = None

    def collect(name):
        for picture in _pull_all(graphs[name]):
            metadata = picture.metadata
            verdicts[name].append(
                (
                    metadata.get("lavfi.idet.single.current_frame", "undetermined"),
                    metadata.get("lavfi.idet.multiple.current_frame", "undetermined"),
                )
            )

    def push(name, frame):
        graphs[name].push(frame)
        collect(name)

    # The graphs share nothing and FFmpeg filters with the GIL released: each frame goes to
    # all three at once (fieldmatch alone took ~23 ms a 1080p frame per field order), while
    # the next frame is decoded. Each graph still gets every frame in order.
    pool = ThreadPoolExecutor(max_workers=len(graphs), thread_name_prefix="localsr-scan")
    pushed: list[Future] = []
    try:
        for number, frame in enumerate(_chain_first(first, frames)):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            if frame.width != first.width or frame.height != first.height:
                break
            luma = frame.to_ndarray(format="gray")[:, ::4].astype(np.float32)
            for done in pushed:
                done.result()
            frame.pts = number
            # The graphs get the picture in buffers of its own, not ones the decoder may still
            # write to (lane 419). The crash that change was made for was idet's stride bug
            # above, which the copy filter fixes.
            frame.make_writable()
            pushed = [pool.submit(push, name, frame) for name in graphs]
            previous = _scan_motion(luma, previous, changes, top_diffs, bot_diffs, moving_combs)
        for done in pushed:
            done.result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    for name, graph in graphs.items():
        graph.push(None)
        collect(name)
    found = _scan_verdict(verdicts)
    if (
        found.kind in {"interlaced", "film"}
        and len(moving_combs) >= _COMB_MIN_FRAMES
        and float(np.percentile(moving_combs, 90)) <= _COMB_EXCESS_BELOW
    ):
        found = replace(found, kind="progressive", field_order="")
    if found.kind == "interlaced" and _has_3_2_cadence(top_diffs, bot_diffs, found.field_order):
        found = replace(found, kind="film")
    if found.kind in {"progressive", "unknown"} and _repeats_every_fifth(changes):
        return replace(found, kind="film", field_order="tff", duplicates=True)
    return found


def _scan_motion(luma, previous, changes, top_diffs, bot_diffs, moving_combs):
    """Add one frame's change, field and comb measures; return it as the next ``previous``.

    Full vertical resolution preserves even/odd fields for cadence and comb checks; a quarter
    of the columns is enough."""
    if previous is not None:
        changes.append(float(np.abs(luma - previous).mean()))
        if luma.shape[0] >= 4:
            top_diffs.append(float(np.abs(luma[0::2] - previous[0::2]).mean()))
            bot_diffs.append(float(np.abs(luma[1::2] - previous[1::2]).mean()))
            inter = np.abs(luma[1:-1] - 0.5 * (luma[:-2] + luma[2:]))
            intra = 0.5 * np.abs(luma[2:] - luma[:-2])
            motion = np.abs(luma[1:-1] - previous[1:-1]) > _COMB_MOTION_THRESHOLD
            if int(motion.sum()) >= _COMB_MIN_MOVING_PIXELS:
                moving_combs.append(float((inter - intra)[motion].mean()))
    return luma


def _has_3_2_cadence(top_diffs: list[float], bot_diffs: list[float], field_order: str) -> bool:
    """Whether same-parity field diffs show a 3:2 pulldown cycle (period 5, +2 offset)."""
    if len(top_diffs) < 20 or len(bot_diffs) < 20:
        return False
    top_med = [float(np.median(top_diffs[phase::5])) for phase in range(5)]
    bot_med = [float(np.median(bot_diffs[phase::5])) for phase in range(5)]
    top_peak = max(top_med)
    bot_peak = max(bot_med)
    if top_peak <= 0.5 or bot_peak <= 0.5:
        return False
    first, second = (top_med, bot_med) if field_order == "tff" else (bot_med, top_med)
    first_peak, second_peak = (top_peak, bot_peak) if field_order == "tff" else (bot_peak, top_peak)
    score = min(
        max(first[phase] / first_peak, second[(phase + 2) % 5] / second_peak) for phase in range(5)
    )
    return score < _PULLDOWN_CADENCE_BELOW


def _repeats_every_fifth(changes: list[float]) -> bool:
    """Whether one frame in every five repeats the one before it, at a fixed place."""
    cycles = len(changes) // 5
    moving = float(np.median(changes)) if changes else 0.0
    if cycles < 4 or moving <= 0.5:
        return False
    repeats = [
        number for number, change in enumerate(changes) if change < moving * _DUPLICATE_BELOW
    ]
    if not repeats:
        return False
    _place, count = Counter(number % 5 for number in repeats).most_common(1)[0]
    return count / len(repeats) >= _DUPLICATE_CADENCE and count >= cycles * _DUPLICATE_SHARE


def _filter_graph_without_rate(template: av.VideoFrame, chain: list[tuple[str, str]]):
    graph = av.filter.Graph()
    graph.threads = 1
    upstream = graph.add_buffer(template=template)
    for name, options in chain:
        step = graph.add(name, options)
        upstream.link_to(step)
        upstream = step
    sink = graph.add("buffersink")
    upstream.link_to(sink)
    graph.configure()
    return graph


def _chain_first(first, rest: Iterator[av.VideoFrame]) -> Iterator[av.VideoFrame]:
    yield first
    yield from rest


def _combed_share(verdicts: list[tuple[str, str]]) -> float:
    single = Counter(verdict for verdict, _ in verdicts)
    return (single["tff"] + single["bff"]) / max(1, len(verdicts))


def _scan_verdict(verdicts: dict[str, list[tuple[str, str]]]) -> ScanCheck:
    plain = verdicts[""]
    multiple = Counter(verdict for _, verdict in plain)
    combed = multiple["tff"] + multiple["bff"]
    progressive = multiple["progressive"]
    field_order = "tff" if multiple["tff"] >= multiple["bff"] else "bff"
    before = _combed_share(plain)
    residual = min(1.0, _combed_share(verdicts[field_order]) / before) if before > 0 else 1.0
    decided = combed + progressive
    if decided < _MIN_DECIDED:
        kind = "unknown"
    elif combed / decided < _PROGRESSIVE_BELOW:
        kind = "progressive"
    elif residual < _FILM_RESIDUAL_BELOW:
        kind = "film"
    else:
        kind = "interlaced"
    return ScanCheck(
        kind,
        field_order if kind in {"film", "interlaced"} else "",
        len(plain),
        combed,
        progressive,
        residual,
    )
