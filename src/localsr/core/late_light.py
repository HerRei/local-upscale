"""HDR10 content light levels that are only known after the last frame.

SDR-to-PQ measures MaxCLL and MaxFALL while it converts the frames, but an HEVC encoder
takes its static metadata when it starts. A streamed export therefore starts the encoder
with a placeholder (:data:`PLACEHOLDER`) and writes the measured values afterwards:

- VideoToolbox (the native helper) stores them only in the QuickTime ``clli`` box, which
  has a fixed size and is rewritten in place;
- libx265 writes a content light level SEI in the parameter-set record and the first
  access unit, and prints ``cll=<MaxCLL>,<MaxFALL>`` into its version SEI. Those NAL
  units are rebuilt and the compressed packets copied into a new file.

The result carries the values the FFV1-master route gives its encoder, and the same bytes.
"""

from __future__ import annotations

import struct
import threading
from dataclasses import replace
from pathlib import Path

from .sdr_to_hdr import ContentLight, HdrMetadata

# The largest CTA-861.3 values: no zero byte (so no emulation prevention) and the longest
# text in x265's version SEI.
PLACEHOLDER = (65535, 65535)
_PLACEHOLDER_PAYLOAD = struct.pack(">HH", *PLACEHOLDER)
_PLACEHOLDER_TEXT = b" cll=%d,%d " % PLACEHOLDER
_CLLI_BOX = struct.pack(">I", 12) + b"clli"
_SEI_PREFIX = 39
_CONTENT_LIGHT_LEVEL = 144
_USER_DATA_UNREGISTERED = 5


class LateLightError(ValueError):
    """The encoded file does not hold the placeholder where it was expected."""


def is_late(metadata: HdrMetadata | None, hdr_format: str) -> bool:
    """PQ metadata whose MaxCLL/MaxFALL are still being measured."""
    return hdr_format == "PQ" and metadata is not None and not metadata.light_known_upfront


def placeholder_metadata(metadata: HdrMetadata) -> HdrMetadata:
    """``metadata`` with the placeholder light levels the encoder starts with."""
    return replace(
        metadata,
        content_light=ContentLight(max_cll=PLACEHOLDER[0], max_fall=PLACEHOLDER[1]),
        light_known_upfront=True,
    )


# QuickTime (VideoToolbox through AVFoundation)


def _boxes(data: bytes, start: int = 0, end: int | None = None):
    end = len(data) if end is None else end
    position = start
    while position + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, position)
        header = 8
        if size == 1:
            if position + 16 > end:
                raise LateLightError("truncated box header")
            (size,) = struct.unpack_from(">Q", data, position + 8)
            header = 16
        elif size == 0:
            size = end - position
        if size < header or position + size > end:
            raise LateLightError(f"malformed {kind!r} box")
        yield kind, position, header, size
        position += size


def _top_level_box(path: Path, wanted: bytes) -> tuple[int, int, int]:
    """(offset, header size, size) of the one top-level ``wanted`` box."""
    found = None
    with path.open("rb") as handle:
        handle.seek(0, 2)
        length = handle.tell()
        position = 0
        while position + 8 <= length:
            handle.seek(position)
            head = handle.read(16)
            size, kind = struct.unpack_from(">I4s", head)
            header = 8
            if size == 1:
                (size,) = struct.unpack_from(">Q", head, 8)
                header = 16
            elif size == 0:
                size = length - position
            if size < header or position + size > length:
                raise LateLightError(f"malformed top-level {kind!r} box")
            if kind == wanted:
                if found is not None:
                    raise LateLightError(f"more than one {wanted!r} box")
                found = (position, header, size)
            position += size
    if found is None:
        raise LateLightError(f"no {wanted!r} box")
    return found


def patch_quicktime_content_light(path: Path, levels: tuple[int, int] | None) -> None:
    """Write ``levels`` into the placeholder ``clli`` box in place; without measured
    light (``None``) the box becomes free space, as if it had not been written."""
    offset, _, size = _top_level_box(path, b"moov")
    with path.open("r+b") as handle:
        handle.seek(offset)
        movie = handle.read(size)
        marker = _CLLI_BOX + _PLACEHOLDER_PAYLOAD
        at = movie.find(marker)
        if at < 0 or movie.find(marker, at + 1) >= 0:
            raise LateLightError("the export holds no single placeholder content light level")
        if movie.count(b"clli") != 1:
            raise LateLightError("the export holds another content light level")
        handle.seek(offset + at + 4)
        if levels is None:
            handle.write(b"free" + bytes(4))
        else:
            handle.write(b"clli" + struct.pack(">HH", *levels))


def quicktime_placeholder_only_in_clli(path: Path) -> bool:
    """Whether the placeholder sits in exactly one ``clli`` box and nowhere in the
    pictures (an in-band SEI could not be rewritten in place)."""
    data = path.read_bytes()
    try:
        offset, _, size = _top_level_box(path, b"moov")
    except LateLightError:
        return False
    movie = data[offset : offset + size]
    rest = data[:offset] + data[offset + size :]
    return (
        movie.count(_CLLI_BOX + _PLACEHOLDER_PAYLOAD) == 1
        and movie.count(b"clli") == 1
        and bytes([_CONTENT_LIGHT_LEVEL, 4]) + _PLACEHOLDER_PAYLOAD not in rest
    )


# HEVC NAL units (libx265)


def _unescape(payload: bytes) -> bytes:
    out = bytearray()
    zeros = 0
    for byte in payload:
        if zeros >= 2 and byte == 3:
            zeros = 0
            continue
        out.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(out)


def _escape(rbsp: bytes) -> bytes:
    out = bytearray()
    zeros = 0
    for byte in rbsp:
        if zeros >= 2 and byte <= 3:
            out.append(3)
            zeros = 0
        out.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(out)


def _sei_number(value: int) -> bytes:
    return b"\xff" * (value // 255) + bytes([value % 255])


def _read_sei_number(rbsp: bytes, position: int) -> tuple[int, int]:
    value = 0
    while True:
        if position >= len(rbsp):
            raise LateLightError("truncated SEI message")
        byte = rbsp[position]
        position += 1
        value += byte
        if byte != 0xFF:
            return value, position


def _sei_messages(rbsp: bytes) -> tuple[list[tuple[int, bytes]], bytes]:
    messages = []
    position = 0
    while position < len(rbsp):
        rest = rbsp[position:]
        if rest[0] == 0x80 and not any(rest[1:]):
            break
        kind, position = _read_sei_number(rbsp, position)
        size, position = _read_sei_number(rbsp, position)
        if position + size > len(rbsp):
            raise LateLightError("truncated SEI payload")
        messages.append((kind, rbsp[position : position + size]))
        position += size
    return messages, rbsp[position:]


def _sei_rbsp(messages, tail: bytes) -> bytes:
    return (
        b"".join(_sei_number(kind) + _sei_number(len(body)) + body for kind, body in messages)
        + tail
    )


class _Rewrite:
    """Replaces the placeholder in x265's SEI NAL units and counts what it replaced."""

    def __init__(self, levels: tuple[int, int] | None):
        light = levels or (0, 0)
        self.payload = struct.pack(">HH", *light)
        self.text = b" cll=%d,%d " % light
        self.light_messages = 0

    def nal(self, unit: bytes) -> bytes:
        if len(unit) < 3 or (unit[0] >> 1) & 0x3F != _SEI_PREFIX:
            return unit
        body = unit[2:]
        rbsp = _unescape(body)
        if _escape(rbsp) != body:
            raise LateLightError("unexpected emulation prevention in an SEI NAL unit")
        messages, tail = _sei_messages(rbsp)
        if _sei_rbsp(messages, tail) != rbsp:
            raise LateLightError("an SEI NAL unit does not re-serialise to itself")
        changed = False
        for index, (kind, message) in enumerate(messages):
            if kind == _CONTENT_LIGHT_LEVEL:
                if message != _PLACEHOLDER_PAYLOAD:
                    raise LateLightError("a content light level SEI holds no placeholder")
                messages[index] = (kind, self.payload)
                self.light_messages += 1
                changed = True
            elif kind == _USER_DATA_UNREGISTERED and _PLACEHOLDER_TEXT in message:
                if message.count(_PLACEHOLDER_TEXT) != 1:
                    raise LateLightError("ambiguous encoder settings text")
                messages[index] = (kind, message.replace(_PLACEHOLDER_TEXT, self.text))
                changed = True
        if not changed:
            return unit
        return unit[:2] + _escape(_sei_rbsp(messages, tail))

    def packet(self, data: bytes, length_size: int) -> bytes:
        units = []
        position = 0
        while position < len(data):
            if position + length_size > len(data):
                raise LateLightError("truncated NAL unit length")
            size = int.from_bytes(data[position : position + length_size], "big")
            position += length_size
            if position + size > len(data):
                raise LateLightError("truncated NAL unit")
            units.append(data[position : position + size])
            position += size
        rebuilt = [self.nal(unit) for unit in units]
        if all(new is old for new, old in zip(rebuilt, units, strict=True)):
            return data
        return b"".join(len(unit).to_bytes(length_size, "big") + unit for unit in rebuilt)

    def configuration(self, record: bytes) -> tuple[bytes, int]:
        """The HEVCDecoderConfigurationRecord (``hvcC``) and its NAL length size."""
        if len(record) < 23 or record[0] != 1:
            raise LateLightError("unexpected HEVC configuration record")
        length_size = (record[21] & 3) + 1
        out = bytearray(record[:23])
        position = 23
        for _ in range(record[22]):
            if position + 3 > len(record):
                raise LateLightError("truncated HEVC configuration record")
            out += record[position : position + 3]
            count = int.from_bytes(record[position + 1 : position + 3], "big")
            position += 3
            for _ in range(count):
                size = int.from_bytes(record[position : position + 2], "big")
                unit = record[position + 2 : position + 2 + size]
                if len(unit) != size:
                    raise LateLightError("truncated HEVC configuration record")
                position += 2 + size
                unit = self.nal(unit)
                out += len(unit).to_bytes(2, "big") + unit
        if position != len(record):
            raise LateLightError("trailing bytes after the HEVC configuration record")
        return bytes(out), length_size


# Sample entry fields before a QuickTime visual sample entry's child boxes.
_VISUAL_SAMPLE_ENTRY = 78
_CONTAINER_PATH = (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd")


def _hvcc_location(movie: bytes) -> list[tuple[int, int, int]]:
    """(offset, header, size) of every box from ``moov`` down to the ``hvcC`` box."""
    chain = []
    start, end = 0, len(movie)
    for name in _CONTAINER_PATH:
        match = [box for box in _boxes(movie, start, end) if box[0] == name]
        if name == b"trak":
            match = [box for box in match if b"hvcC" in movie[box[1] : box[1] + box[3]]]
        if len(match) != 1:
            raise LateLightError(f"expected one {name.decode()} box")
        _, offset, header, size = match[0]
        chain.append((offset, header, size))
        # stsd is a full box with an entry count before its sample entries.
        start, end = offset + header + (8 if name == b"stsd" else 0), offset + size
    entries = list(_boxes(movie, start, end))
    if len(entries) != 1 or entries[0][0] not in {b"hvc1", b"hev1"}:
        raise LateLightError("expected one HEVC sample entry")
    _, offset, header, size = entries[0]
    chain.append((offset, header, size))
    children = [
        box
        for box in _boxes(movie, offset + header + _VISUAL_SAMPLE_ENTRY, offset + size)
        if box[0] == b"hvcC"
    ]
    if len(children) != 1:
        raise LateLightError("expected one hvcC box")
    chain.append(children[0][1:])
    return chain


def read_quicktime_hvcc(path: Path) -> bytes:
    offset, _, size = _top_level_box(path, b"moov")
    with path.open("rb") as handle:
        handle.seek(offset)
        movie = handle.read(size)
    at, header, length = _hvcc_location(movie)[-1]
    return movie[at + header : at + length]


def replace_quicktime_hvcc(path: Path, record: bytes) -> None:
    """Replace the ``hvcC`` payload in a file whose ``moov`` box comes last, so no chunk
    offset moves; every enclosing box grows or shrinks with it."""
    offset, _, size = _top_level_box(path, b"moov")
    with path.open("rb") as handle:
        handle.seek(0, 2)
        if offset + size != handle.tell():
            raise LateLightError("the movie box is not at the end of the file")
        handle.seek(offset)
        movie = bytearray(handle.read(size))
    chain = _hvcc_location(bytes(movie))
    at, header, length = chain[-1]
    delta = len(record) + header - length
    for box_offset, box_header, box_size in chain:
        new_size = box_size + delta
        if box_header == 16:
            struct.pack_into(">Q", movie, box_offset + 8, new_size)
        elif new_size >= 2**32:
            raise LateLightError("the movie box would need a 64-bit size")
        else:
            struct.pack_into(">I", movie, box_offset, new_size)
    movie[at + header : at + length] = record
    with path.open("r+b") as handle:
        handle.seek(offset)
        handle.write(movie)
        handle.truncate()


def rewrite_x265_light(
    source: Path,
    destination: Path,
    levels: tuple[int, int] | None,
    *,
    quicktime_format: str,
    cancel_event: threading.Event | None = None,
) -> None:
    """Copy ``source`` (libx265 HEVC in MP4/MOV, started with the placeholder) to
    ``destination`` (same format, movie box last) with the measured light levels."""
    import av

    from .media_codecs import add_parameter_copy

    rewrite = _Rewrite(levels)
    record, length_size = rewrite.configuration(read_quicktime_hvcc(source))
    with (
        av.open(str(source), options={"protocol_whitelist": "file"}) as input_file,
        av.open(str(destination), "w", format=quicktime_format) as output,
    ):
        video = input_file.streams.video[0]
        target = add_parameter_copy(output, video)
        target.metadata.update(video.metadata)
        for packet in input_file.demux(video):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            if packet.size == 0 and packet.pts is None:
                continue
            data = bytes(packet)
            rebuilt = rewrite.packet(data, length_size)
            if rebuilt is not data:
                replacement = av.Packet(rebuilt)
                replacement.pts = packet.pts
                replacement.dts = packet.dts
                replacement.duration = packet.duration
                replacement.time_base = packet.time_base
                replacement.is_keyframe = packet.is_keyframe
                packet = replacement
            packet.stream = target
            output.mux(packet)
    if rewrite.light_messages == 0:
        raise LateLightError("the encoder wrote no placeholder content light level")
    replace_quicktime_hvcc(destination, record)


__all__ = [
    "PLACEHOLDER",
    "LateLightError",
    "is_late",
    "patch_quicktime_content_light",
    "placeholder_metadata",
    "quicktime_placeholder_only_in_clli",
    "read_quicktime_hvcc",
    "replace_quicktime_hvcc",
    "rewrite_x265_light",
]
