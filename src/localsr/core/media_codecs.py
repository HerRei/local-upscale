"""Licensing-aware codec selection for video export and import.

LocalSR distributes only royalty-free or patent-expired media formats, built
from LGPL-2.1-or-later and permissively licensed code (see
``packaging/ffmpeg/codec-policy.json``). Patent-licensed formats such as
H.264, HEVC and AAC are never implemented by LocalSR's own binaries. A user can
opt into an FFmpeg executable they installed themselves; that separate program
then performs those conversions (see ``external_ffmpeg``).
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass, field
from fractions import Fraction

# Engine features (worker `engine_info`): `video_bit_depth` 10 on an SDR video job, and
# SVT-AV1 film-grain synthesis/denoise options on AV1 video export. Whether the chosen codec
# can be written on this computer is checked per job (`validate_export`).
from .media_features import AV1_FILM_GRAIN_FEATURE as AV1_FILM_GRAIN_FEATURE
from .media_features import HIGH_DEPTH_SDR_FEATURE as HIGH_DEPTH_SDR_FEATURE

BUNDLED_OUTPUT_CODECS = ("av1", "vp9", "ffv1")
EXTERNAL_OUTPUT_CODECS = ("h264", "hevc")
# Apple ProRes uses macOS AVFoundation or, for 422 HQ, the user's FFmpeg.
SYSTEM_OUTPUT_CODECS = ("prores", "prores_hq")
SEQUENCE_OUTPUT_CODECS = ("png16", "tiff16")
OUTPUT_CODECS = (
    BUNDLED_OUTPUT_CODECS + EXTERNAL_OUTPUT_CODECS + SYSTEM_OUTPUT_CODECS + SEQUENCE_OUTPUT_CODECS
)
OUTPUT_CONTAINERS = ("mp4", "mkv", "mov", "sequence")
# MOV holds HEVC or ProRes.
MOV_CODECS = ("hevc", "prores", "prores_hq")

# Container names as PyAV/FFmpeg muxers know them.
MUXER_FORMATS = {"mp4": "mp4", "mkv": "matroska", "webm": "webm", "mov": "mov"}

# Audio that is carried unchanged (demux/mux only, never decoded or encoded).
MP4_COPY_AUDIO = frozenset({"aac", "mp3", "mp3float", "opus", "flac", "alac", "ac3", "eac3"})
WEBM_COPY_AUDIO = frozenset({"opus", "vorbis"})
# QuickTime's muxer takes neither FLAC nor Opus; they become PCM there.
MOV_COPY_AUDIO = MP4_COPY_AUDIO - {"flac", "opus"}

EXTERNAL_FFMPEG_HINT = (
    "Install FFmpeg on this computer and select it under Settings › Storage › External "
    "FFmpeg, or convert the video to AV1, VP9 or FFV1 first."
)
UNDECODABLE_VIDEO_MESSAGE = (
    "This video uses a patent-licensed format (for example H.264, HEVC, WMV or MPEG-4 "
    "Part 2) that LocalSR does not include. " + EXTERNAL_FFMPEG_HINT
)
# Sent with a failed media probe so the desktop app can show its FFmpeg notice
# instead of a bare error. Stable protocol value; do not rename.
EXTERNAL_FFMPEG_REQUIRED = "external_ffmpeg_required"


class UndecodableVideoError(ValueError):
    """The source uses a format LocalSR omits; a user-installed FFmpeg can open it."""

    reason = EXTERNAL_FFMPEG_REQUIRED

    def __init__(self, message: str = UNDECODABLE_VIDEO_MESSAGE) -> None:
        super().__init__(message)


@dataclass(frozen=True)
class VideoEncodeSpec:
    """How the bundled encoder writes one video stream."""

    output_codec: str
    encoder: str
    pixel_format: str
    options: dict[str, str] = field(default_factory=dict)
    device: str | None = None


_MAX_SVT_FILM_GRAIN_LEVEL = 50


def normalize_container(container: str) -> str:
    """Accept FFmpeg's ``matroska`` muxer name for LocalSR's ``mkv`` container."""
    return "mkv" if container == "matroska" else container


def muxer_format(container: str) -> str:
    try:
        return MUXER_FORMATS[normalize_container(container)]
    except KeyError as error:
        raise ValueError(f"Unsupported video container: {container}") from error


def validate_output(
    video_codec: str, container: str, *, hdr: bool = False, video_bit_depth: int = 8
) -> None:
    """Reject codec/container combinations before any inference starts."""
    container = normalize_container(container)
    if video_codec not in OUTPUT_CODECS:
        raise ValueError(f"Unsupported video codec {video_codec!r}.")
    if container not in (*OUTPUT_CONTAINERS, "webm"):
        raise ValueError(f"Unsupported video container: {container}")
    if video_bit_depth not in {8, 10}:
        raise ValueError("Video bit depth must be 8 or 10.")
    if (container == "sequence") != (video_codec in SEQUENCE_OUTPUT_CODECS):
        raise ValueError("PNG16 and TIFF16 require the image sequence container.")
    if hdr and container == "sequence":
        raise ValueError("Image sequence export supports SDR only.")
    if video_codec == "h264" and video_bit_depth == 10:
        raise ValueError("Choose HEVC, AV1, VP9, FFV1 or ProRes 422 HQ for 10-bit SDR.")
    if video_codec == "prores" and video_bit_depth == 10:
        raise ValueError("Choose ProRes 422 HQ for high-bit-depth ProRes export.")
    if video_codec == "ffv1" and container != "mkv":
        raise ValueError("Lossless FFV1 video requires the MKV container.")
    if container == "webm" and video_codec not in {"av1", "vp9"}:
        raise ValueError("WebM holds only AV1 or VP9 video.")
    if container == "mov" and video_codec not in MOV_CODECS:
        raise ValueError("MOV holds only HEVC or Apple ProRes video.")
    if video_codec in SYSTEM_OUTPUT_CODECS and container != "mov":
        raise ValueError("Apple ProRes video requires the MOV container.")
    if hdr and video_codec in SYSTEM_OUTPUT_CODECS:
        raise ValueError("ProRes export is SDR. Choose HEVC to preserve HDR.")
    if hdr and video_codec == "h264":
        raise ValueError(
            "H.264 cannot preserve HDR. Choose AV1, VP9, FFV1 or HEVC for HDR preservation."
        )


def require_even_dimensions(video_codec: str, width: int, height: int) -> None:
    """H.264 and HEVC 4:2:0 require even dimensions; fail before inference or encoding."""
    if video_codec in EXTERNAL_OUTPUT_CODECS and (int(width) % 2 != 0 or int(height) % 2 != 0):
        label = "H.264" if video_codec == "h264" else video_codec.upper()
        raise ValueError(
            f"{label} export needs an even width and height "
            f"(output would be {int(width)}×{int(height)}). "
            "Choose AV1, VP9 or FFV1, or use an even scale."
        )


def encoder_available(name: str) -> bool:
    import av

    try:
        av.Codec(name, "w")
    except (av.FFmpegError, ValueError):
        return False
    return True


def _svt_crf(crf: int) -> int:
    """Map LocalSR's historical 0-51 quality scale onto SVT-AV1's 0-63 scale."""
    return max(1, min(63, round(int(crf) * 1.2 + 8)))


def _vpx_crf(crf: int) -> int:
    return max(0, min(63, round(int(crf) * 1.25 + 8)))


def av1_film_grain_level(strength: int) -> int:
    """Map LocalSR's 0-100 Film grain strength onto SVT-AV1's 0-50 film-grain level."""
    value = int(strength)
    return 0 if value <= 0 else max(1, min(_MAX_SVT_FILM_GRAIN_LEVEL, value))


def encode_spec(
    video_codec: str,
    *,
    crf: int = 18,
    hdr: bool = False,
    threads: int = 0,
    fast: bool = False,
    video_bit_depth: int = 8,
    ffv1_pixel_format: str | None = None,
    av1_film_grain: int = 0,
) -> VideoEncodeSpec:
    """Return the bundled encoder settings for an AV1, VP9 or FFV1 stream.

    ``fast`` selects realtime-oriented settings for disposable playback copies.
    """
    high_depth = hdr or video_bit_depth == 10
    pixel_format = "yuv420p10le" if high_depth else "yuv420p"
    if video_codec == "av1":
        # SVT-AV1 otherwise prints its configuration banner for every encode.
        os.environ.setdefault("SVT_LOG", "1")
        preset = "10" if fast else "8"
        options = {"crf": str(_svt_crf(crf)), "preset": preset}
        svt_params: list[str] = []
        if threads > 0:
            svt_params.append(f"lp={max(1, min(8, int(threads)))}")
        if av1_film_grain > 0 and not fast:
            level = av1_film_grain_level(av1_film_grain)
            if level > 0:
                svt_params.append(f"film-grain={level}")
                svt_params.append("film-grain-denoise=1")
        if svt_params:
            options["svtav1-params"] = ":".join(svt_params)
        return VideoEncodeSpec("av1", "libsvtav1", pixel_format, options)
    if video_codec == "vp9":
        options = {
            "crf": str(_vpx_crf(crf)),
            "b": "0",
            "row-mt": "1",
            "deadline": "realtime" if fast else "good",
            "cpu-used": "8" if fast else "4",
        }
        if fast:
            options["g"] = "30"
            options["frame-parallel"] = "1"
        if high_depth:
            options["profile"] = "2"
        return VideoEncodeSpec("vp9", "libvpx-vp9", pixel_format, options)
    if video_codec == "ffv1":
        return VideoEncodeSpec(
            "ffv1",
            "ffv1",
            ffv1_pixel_format or ("yuv444p10le" if high_depth and not hdr else pixel_format),
            {"level": "3", "slicecrc": "1", "g": "1"},
        )
    raise ValueError(f"{video_codec} is not encoded by LocalSR's bundled media runtime.")


def require_bundled_encoder(spec: VideoEncodeSpec) -> None:
    if not encoder_available(spec.encoder):
        raise ValueError(
            f"This LocalSR build cannot encode {spec.output_codec.upper()} "
            f"({spec.encoder} is unavailable)."
        )
    if spec.pixel_format.endswith("10le"):
        import av

        formats = {fmt.name for fmt in av.Codec(spec.encoder, "w").video_formats or ()}
        if spec.pixel_format not in formats:
            raise ValueError(
                f"This LocalSR build cannot encode 10-bit {spec.output_codec.upper()}."
            )


def stream_decodable(stream) -> bool:
    """Whether this runtime has a decoder for ``stream``; PyAV gives a stream without one
    no codec context. LocalSR's runtime has none for H.264, HEVC, ProRes or AAC."""
    return stream.codec_context is not None


def video_stream_decodable(stream) -> bool:
    return stream is not None and stream_decodable(stream)


def audio_copy_allowed(codec_name: str | None, container: str) -> bool:
    """Whether a decodable audio stream may travel unchanged into ``container``."""
    container = normalize_container(container)
    if container == "mkv":
        return True
    if container == "webm":
        return codec_name in WEBM_COPY_AUDIO
    if container == "mov":
        return (
            codec_name in MOV_COPY_AUDIO
            or codec_name in MOV_NATIVE_PLAYER_INT_PCM
            or codec_name in MOV_NATIVE_PLAYER_FLOAT_PCM
        )
    return codec_name in MP4_COPY_AUDIO


def add_parameter_copy(output, template):
    """An output stream for ``template``'s packets, set up from its codec parameters alone.

    PyAV sets up a template stream from its codec context, which a stream without a
    decoder lacks: LocalSR's runtime has none for the H.264, HEVC and ProRes the system
    codecs write, nor for AAC. ``add_mux_stream`` only needs a codec the muxer takes; the
    ``null`` bitstream filter then copies all of the template's parameters over it,
    extradata and tag included, so HEVC keeps the ``hvc1`` that Apple players need.
    """
    rate = template.average_rate if template.type == "video" else None
    stream = output.add_mux_stream(
        getattr(output, f"default_{template.type}_codec"), rate=rate, time_base=template.time_base
    )
    from av.bitstream import BitStreamFilterContext

    BitStreamFilterContext("null", in_stream=template, out_stream=stream)
    if "matroska" in str(getattr(output.format, "name", "")):
        # Matroska names codecs by ID, yet FFmpeg's muxer refuses a copied foreign tag
        # (MP4's ``mp4a`` for AAC) at normal strictness, so an MP4's AAC was dropped from
        # MKV exports (GUI test R2 B2-03). Below normal it is accepted and not written.
        output.container_options.setdefault("strict", "unofficial")
    copy_stream_tags(stream, template)
    return stream


def copy_stream_tags(stream, template) -> None:
    """Carry ``template``'s language and title over, so players still pick the right
    audio and caption track (GUI test R2 B2-05)."""
    for key in ("language", "title"):
        value = template.metadata.get(key)
        if value and value != "und":
            stream.metadata[key] = value


def add_copied_stream(output, template):
    """The output stream ``template``'s packets travel into unchanged. A decodable stream
    is set up from its codec context, so the muxer chooses the tag for its container."""
    if stream_decodable(template):
        stream = output.add_stream_from_template(template)
        copy_stream_tags(stream, template)
        return stream
    return add_parameter_copy(output, template)


def stream_copy_supported(stream, container: str) -> bool:
    """Probe whether ``container``'s muxer accepts ``stream`` without decoding it: a tiny
    in-memory header write with the stream :func:`add_copied_stream` would add."""
    import av

    buffer = io.BytesIO()
    try:
        with av.open(buffer, mode="w", format=muxer_format(container)) as output:
            add_copied_stream(output, stream)
            output.start_encoding()
    except (av.FFmpegError, ValueError, OSError, NotImplementedError):
        return False
    return True


MP4_NATIVE_PLAYER_COPY_AUDIO = frozenset({"aac", "mp3", "mp3float", "alac", "ac3", "eac3"})
MOV_NATIVE_PLAYER_INT_PCM = frozenset(
    {"pcm_s8", "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be", "pcm_s32le", "pcm_s32be"}
)
MOV_NATIVE_PLAYER_FLOAT_PCM = frozenset({"pcm_f32le", "pcm_f32be", "pcm_f64le"})
_MP4_MOV_NATIVE_EBML_AUDIO_CODECS = frozenset({"A_AAC", "A_EAC3", "A_AC3", "A_MPEG/L3", "A_ALAC"})
_BITMAP_EBML_SUBTITLE_CODECS = frozenset({"S_HDMV/PGS", "S_VOBSUB", "S_DVBSUB"})


def _read_ebml_vint(data: bytes, pos: int, *, mask_marker: bool) -> tuple[int, int] | None:
    if pos >= len(data):
        return None
    first = data[pos]
    if first == 0:
        return None
    length = 1
    mask = 0x80
    while (first & mask) == 0:
        length += 1
        mask >>= 1
        if length > 8 or pos + length > len(data):
            return None
    value = (first & (mask - 1)) if mask_marker else first
    for byte in data[pos + 1 : pos + length]:
        value = (value << 8) | byte
    return value, pos + length


def _parse_matroska_codec_id(data: bytes, start: int = 0, end: int | None = None) -> str | None:
    """Walk EBML Segment -> Tracks -> TrackEntry -> CodecID (0x86)."""
    limit = len(data) if end is None else min(end, len(data))
    pos = start
    while pos < limit:
        eid_res = _read_ebml_vint(data, pos, mask_marker=False)
        if eid_res is None:
            return None
        eid, pos = eid_res
        size_res = _read_ebml_vint(data, pos, mask_marker=True)
        if size_res is None:
            return None
        size, pos = size_res
        # Unknown-size EBML master (all 1s payload bits) spans to limit.
        elem_end = limit if size == (1 << (7 * (pos - eid_res[1]))) - 1 else min(limit, pos + size)
        if eid == 0x86:
            return data[pos:elem_end].rstrip(b"\x00").decode("ascii", "replace")
        if eid in (0x18538067, 0x1654AE6B, 0xAE):
            found = _parse_matroska_codec_id(data, pos, elem_end)
            if found is not None:
                return found
        pos = elem_end
    return None


def _undecodable_matroska_codec_id(stream) -> str | None:
    """Inspect a PyAV stream's Matroska EBML CodecID without needing a decoder."""
    import av

    if not isinstance(stream, av.stream.Stream):
        return None
    buffer = io.BytesIO()
    try:
        with av.open(buffer, mode="w", format="matroska") as output:
            add_parameter_copy(output, stream)
            output.start_encoding()
    except (av.FFmpegError, ValueError, OSError, NotImplementedError):
        return None
    return _parse_matroska_codec_id(buffer.getvalue())


def native_player_audio_copy_supported(stream, container: str) -> bool:
    """PA-19: a muxable track need not play in native players."""
    if getattr(stream, "type", None) != "audio":
        return False
    container = normalize_container(container)
    if container == "mkv":
        return stream_copy_supported(stream, container)
    if container not in {"mp4", "mov"}:
        return False
    if not stream_decodable(stream):
        # Packaged AAC/E-AC-3 have no codec context, while MP4/MOV muxers also accept
        # DTS/WMA tags that native players cannot decode. Check Matroska EBML CodecID.
        codec_id = _undecodable_matroska_codec_id(stream)
        if codec_id is not None:
            if not (codec_id in _MP4_MOV_NATIVE_EBML_AUDIO_CODECS or codec_id.startswith("A_AAC/")):
                return False
            return stream_copy_supported(stream, container)
        return stream_copy_supported(stream, "mp4") and stream_copy_supported(stream, container)
    name = stream.codec_context.name
    allowed = name in MP4_NATIVE_PLAYER_COPY_AUDIO or (
        container == "mov" and (name.startswith("pcm_s") or name in MOV_NATIVE_PLAYER_FLOAT_PCM)
    )
    return allowed and stream_copy_supported(stream, container)


def audio_stream_usable(stream, copy_container: str | None) -> bool:
    """Whether an export keeps this audio track without converting it first: a decodable
    track always, any other only by copying it unchanged into ``copy_container``, the file
    the export's route remuxes it into. ``None``: the route decodes every track (the
    system encoder takes PCM), so a track without a decoder must be converted."""
    if stream_decodable(stream):
        return True
    if copy_container is None:
        return False
    normalized = normalize_container(copy_container)
    if normalized in {"mp4", "mov"}:
        return native_player_audio_copy_supported(stream, normalized)
    return stream_copy_supported(stream, copy_container)


def subtitle_is_text(stream) -> bool:
    """Whether ``stream`` is a text subtitle stream that can be converted to ``mov_text``."""
    if not stream_decodable(stream):
        return False
    from av.codec.codec import Properties

    return bool(stream.codec_context.codec.properties & Properties.TEXT_SUB.value)


def subtitle_is_bitmap(stream) -> bool:
    """Whether ``stream`` is a bitmap subtitle stream (such as PGS, VobSub or DVB)."""
    if getattr(stream, "type", None) != "subtitle":
        return False
    codec = (
        stream.codec_context.codec if stream_decodable(stream) else getattr(stream, "codec", None)
    )
    if codec is not None:
        from av.codec.codec import Properties

        return bool(codec.properties & Properties.BITMAP_SUB.value)
    return _undecodable_matroska_codec_id(stream) in _BITMAP_EBML_SUBTITLE_CODECS


def needs_subtitle_transcode(stream, container: str) -> bool:
    """Whether a text subtitle track must become ``mov_text`` for ``container``. The
    samples are written by :func:`mov_text_sample`, so no subtitle encoder is needed (the
    runtime LocalSR ships has none)."""
    return (
        normalize_container(container) in {"mp4", "mov"}
        and subtitle_is_text(stream)
        and stream.codec_context.name != "mov_text"
    )


def needs_webm_subtitle_transcode(stream, container: str) -> bool:
    """Whether a text subtitle track must become ``webvtt`` for ``webm``."""
    if normalize_container(container) != "webm":
        return False
    if is_mov_text(stream):
        return True
    return subtitle_is_text(stream) and stream.codec_context.name != "webvtt"


# The tx3g sample description FFmpeg's own mov_text encoder writes: display flags,
# justification, background colour, text box, one default style and a font table.
# AVFoundation drops a timed-text track whose description lacks them.
TX3G_SAMPLE_ENTRY = (
    bytes(4)  # display flags
    + bytes([0x01, 0xFF])  # horizontal and vertical justification
    + bytes(4)  # background colour
    + bytes(8)  # default text box
    + bytes([0, 0, 0, 0, 0, 1, 0, 0x12, 0xFF, 0xFF, 0xFF, 0xFF])  # style record
    + bytes([0, 0, 0, 0x12])
    + b"ftab"
    + bytes([0, 1, 0, 1, 5])
    + b"Serif"
)


def add_mov_text_stream(output, template):
    """An MP4/MOV timed-text stream for ``template``'s captions, fed with
    :func:`mov_text_sample` packets. Its codec parameters come from a tiny in-memory MP4,
    so it needs only the mov_text decoder, and it gets the full tx3g description."""
    import av

    buffer = io.BytesIO()
    with av.open(buffer, mode="w", format="mp4") as model:
        stream = model.add_mux_stream("mov_text", time_base=Fraction(1, 1000))
        packet = av.Packet(mov_text_sample(b""))
        packet.stream = stream
        packet.pts = packet.dts = 0
        packet.duration = 1
        packet.time_base = Fraction(1, 1000)
        model.mux(packet)
    buffer.seek(0)
    with av.open(buffer, format="mp4") as model:
        out = output.add_stream_from_template(model.streams.subtitles[0])
    out.codec_context.extradata = TX3G_SAMPLE_ENTRY
    out.time_base = template.time_base or Fraction(1, 1000)
    copy_stream_tags(out, template)
    return out


def mov_text_sample(text: bytes) -> bytes:
    """One ``mov_text`` sample: the 16-bit big-endian length, then the UTF-8 text."""
    text = text[:0xFFFF]
    return len(text).to_bytes(2, "big") + text


def subtitle_dialogue(stream, packet) -> bytes | None:
    """The plain text of one text subtitle packet (ASS markup removed, lines kept), or
    None when it shows nothing."""
    subtitles = stream.codec_context.decode2(packet)
    if subtitles is None:
        return None
    lines = [
        rect.dialogue.replace(b"\r\n", b"\n")
        for rect in subtitles
        if getattr(rect, "dialogue", b"").strip()
    ]
    return b"\n".join(lines) or None


def is_mov_text(stream) -> bool:
    """Whether ``stream`` holds MP4/MOV timed text (``mov_text``), which Matroska cannot
    store as it is."""
    if stream.type != "subtitle":
        return False
    try:
        name = stream.codec_context.name
    except (AttributeError, ValueError):
        name = getattr(getattr(stream, "codec", None), "name", "")
    return name == "mov_text"


def add_subrip_stream(output, template):
    """A SubRip stream for ``template``'s captions, written as :func:`mov_text_to_subrip`
    packets; it needs no subtitle encoder, which LocalSR's runtime does not ship."""
    stream = output.add_mux_stream("subrip", time_base=template.time_base or Fraction(1, 1000))
    for key in ("language", "title"):
        if key in template.metadata:
            stream.metadata[key] = template.metadata[key]
    return stream


def add_webvtt_stream(output, template):
    """A WebVTT stream for ``template``'s captions in WebM, written from plain UTF-8 cue
    packets without requiring a subtitle encoder."""
    stream = output.add_mux_stream("webvtt", time_base=template.time_base or Fraction(1, 1000))
    copy_stream_tags(stream, template)
    return stream


def mov_text_to_subrip(payload: bytes) -> bytes | None:
    """The text of one ``mov_text`` sample (a 16-bit big-endian length, the UTF-8 text,
    then optional style boxes) as a SubRip packet; None for an empty (clearing) sample."""
    if len(payload) < 2:
        return None
    length = int.from_bytes(payload[:2], "big")
    text = payload[2 : 2 + length].replace(b"\r\n", b"\n")
    return text if text.strip() else None


def subtitle_omitted_note(
    container: str,
    *,
    bitmap: bool = False,
    encoder_unsupported: bool = False,
    system_unreadable: bool = False,
) -> str:
    """User-facing note when subtitles cannot be carried into ``container``."""
    normalized = normalize_container(container)
    label = "WebM" if normalized == "webm" else normalized.upper()
    if bitmap:
        return f"Bitmap subtitles cannot be stored in {label} and were omitted."
    if encoder_unsupported:
        return "Subtitles could not be encoded by the selected video encoder and were omitted."
    if system_unreadable:
        return "Subtitles could not be carried on this system-codec export route and were omitted."
    return f"Subtitles incompatible with {label} were omitted."
