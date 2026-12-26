"""Write audio track languages into an MP4/MOV file the system helper encoded.

The helpers write their AAC tracks without a language ("und"), so players could not pick
the right one (PA-30). The language lives in each track's ``mdhd`` box as three packed
ISO 639-2 letters, a fixed-size field that is rewritten in place.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator, Sequence
from pathlib import Path


def _boxes(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int, int]]:
    """(type, box start, payload start, box end) of each box in ``data[start:end]``."""
    offset = start
    while offset + 8 <= end:
        size, kind = struct.unpack(">I4s", data[offset : offset + 8])
        payload = offset + 8
        if size == 1:
            if offset + 16 > end:
                return
            size = struct.unpack(">Q", data[offset + 8 : offset + 16])[0]
            payload = offset + 16
        elif size == 0:
            size = end - offset
        if size < payload - offset or offset + size > end:
            return
        yield kind, offset, payload, offset + size
        offset += size


def _movie(path: Path) -> tuple[int, bytes] | None:
    """The file offset and bytes of the top-level ``moov`` box."""
    with open(path, "rb") as handle:
        offset = 0
        while True:
            header = handle.read(16)
            if len(header) < 8:
                return None
            size, kind = struct.unpack(">I4s", header[:8])
            if size == 1 and len(header) == 16:
                size = struct.unpack(">Q", header[8:16])[0]
            elif size == 0:
                handle.seek(0, 2)
                size = handle.tell() - offset
            if size < 8:
                return None
            if kind == b"moov":
                handle.seek(offset)
                return offset, handle.read(size)
            offset += size
            handle.seek(offset)


def _packed(language: str | None) -> int | None:
    code = (language or "").strip().lower()
    if len(code) != 3 or not code.isascii() or not code.isalpha() or code == "und":
        return None
    return ((ord(code[0]) - 0x60) << 10) | ((ord(code[1]) - 0x60) << 5) | (ord(code[2]) - 0x60)


def _language_fields(path: Path) -> tuple[int, list[tuple[bytes | None, int]]] | None:
    """The ``moov`` offset and, per track in file order, its handler type and the offset of
    its ``mdhd`` language field inside ``moov``."""
    found = _movie(path)
    if found is None:
        return None
    movie_offset, movie = found
    fields: list[tuple[bytes | None, int]] = []
    for kind, _, payload, end in _boxes(movie, 0, len(movie)):
        if kind != b"moov":
            continue
        for trak, _, trak_payload, trak_end in _boxes(movie, payload, end):
            if trak != b"trak":
                continue
            for mdia, _, mdia_payload, mdia_end in _boxes(movie, trak_payload, trak_end):
                if mdia != b"mdia":
                    continue
                handler = language_at = None
                for child, _, child_payload, child_end in _boxes(movie, mdia_payload, mdia_end):
                    if child == b"hdlr":
                        if child_payload + 12 <= child_end:
                            handler = movie[child_payload + 8 : child_payload + 12]
                    elif child == b"mdhd":
                        if child_payload < child_end:
                            version = movie[child_payload]
                            if version in (0, 1):
                                at = child_payload + (32 if version == 1 else 20)
                                if at + 2 <= child_end:
                                    language_at = at
                if language_at is not None:
                    fields.append((handler, language_at))
    return movie_offset, fields


def _write(path: Path, movie_offset: int, targets) -> int:
    changed = 0
    with open(path, "r+b") as handle:
        for at, language in targets:
            packed = _packed(language)
            if packed is None:
                continue
            handle.seek(movie_offset + at)
            handle.write(struct.pack(">H", packed))
            changed += 1
    return changed


def set_audio_languages(path: str | Path, languages: Sequence[str | None]) -> int:
    """Give the file's audio tracks, in order, these ISO 639-2 languages (None or "und"
    leaves a track as it is). Returns how many tracks were changed."""
    found = _language_fields(Path(path))
    if found is None:
        return 0
    movie_offset, fields = found
    audio = [at for handler, at in fields if handler == b"soun"]
    return _write(Path(path), movie_offset, zip(audio, languages, strict=False))


def set_track_languages(path: str | Path, languages: Sequence[str | None]) -> int:
    """The same for every track in file order. FFmpeg's QuickTime muxer stores ISO 639-2
    codes as Macintosh language numbers, which it then cannot read back, and drops most;
    an ISO code in ``mdhd`` is valid QuickTime."""
    found = _language_fields(Path(path))
    if found is None:
        return 0
    movie_offset, fields = found
    return _write(Path(path), movie_offset, zip((at for _, at in fields), languages, strict=False))


__all__ = ["set_audio_languages", "set_track_languages"]
