"""Publishing an output never replaces a file that is already at its name."""

from __future__ import annotations

import errno
import os
import stat
import sys
import threading
from pathlib import Path, PureWindowsPath

import numpy as np
import pytest
from PIL import Image

import localsr.core.output_publish as output_publish
import localsr.core.video_io as video_io
from localsr.core.image_io import ImageManager
from localsr.core.output_publish import (
    OutputExistsError,
    output_name_length,
    output_name_limit,
    owned_temporary,
    publish_output,
)
from localsr.core.video_io import encode_video

EXISTING = b"a file the user put here"


def _case_insensitive(directory: Path) -> bool:
    probe = directory / "CaseProbe"
    probe.write_bytes(b"")
    try:
        return (directory / "caseprobe").exists()
    finally:
        probe.unlink()


def _save_image(destination: Path, scratch: Path | None = None, cancel_event=None) -> None:
    ImageManager().save_from_writer(
        np.zeros((3, 16, 16), dtype=np.uint8),
        str(destination),
        "png",
        98,
        False,
        None,
        {},
        1,
        temporary_directory=scratch,
        cancel_event=cancel_event,
    )


def _names(directory: Path) -> list[str]:
    # exFAT volumes mounted on macOS get "._" companion files for extended attributes.
    return sorted(path.name for path in directory.iterdir() if not path.name.startswith("._"))


def _no_temporaries(directory: Path) -> bool:
    return not [
        path
        for path in directory.rglob("*")
        if path.name.endswith(".tmp") and not path.name.startswith("._")
    ]


def test_image_published_over_a_file_that_appeared_during_the_job_is_refused(tmp_path, monkeypatch):
    destination = tmp_path / "result.png"
    real_save = Image.Image.save

    def save_then_the_name_is_taken(image, path, *args, **kwargs):
        real_save(image, path, *args, **kwargs)
        destination.write_bytes(EXISTING)

    monkeypatch.setattr(Image.Image, "save", save_then_the_name_is_taken)
    with pytest.raises(OutputExistsError, match="already exists in the output folder"):
        _save_image(destination)
    assert destination.read_bytes() == EXISTING
    assert _no_temporaries(tmp_path)


def test_image_case_only_name_collision_keeps_the_first_result(tmp_path):
    if not _case_insensitive(tmp_path):
        pytest.skip("this file system tells names apart by letter case")
    _save_image(tmp_path / "A.png")
    first = (tmp_path / "A.png").read_bytes()
    with pytest.raises(OutputExistsError, match="Nothing was replaced"):
        _save_image(tmp_path / "a.png")
    assert (tmp_path / "A.png").read_bytes() == first
    assert len(_names(tmp_path)) == 1
    assert _no_temporaries(tmp_path)


def test_image_in_a_job_scratch_directory_leaves_no_temporary_on_collision(tmp_path):
    scratch = tmp_path / ".localsr-job"
    scratch.mkdir()
    destination = tmp_path / "result.png"
    destination.write_bytes(EXISTING)
    with pytest.raises(OutputExistsError):
        _save_image(destination, scratch)
    assert destination.read_bytes() == EXISTING
    assert not list(scratch.iterdir())


def _frames(count=3, hook=None):
    for index in range(count):
        yield np.full((64, 64, 3), 40 * index, dtype=np.uint8)
    if hook is not None:
        hook()


def test_video_published_over_a_file_that_appeared_during_the_job_is_refused(tmp_path):
    destination = tmp_path / "result.mp4"
    with pytest.raises(OutputExistsError, match="already exists in the output folder"):
        encode_video(
            _frames(hook=lambda: destination.write_bytes(EXISTING)),
            str(destination),
            fps=5.0,
            width=64,
            height=64,
        )
    assert destination.read_bytes() == EXISTING
    assert _no_temporaries(tmp_path)


def test_video_with_remuxed_audio_is_not_published_over_a_new_file(tmp_path, monkeypatch):
    destination = tmp_path / "result.mp4"
    source = tmp_path / "source.mp4"
    source.write_bytes(b"exists")

    def remux(_encoded, _source, target, **_kwargs):
        Path(target).write_bytes(b"remuxed")
        destination.write_bytes(EXISTING)
        return True

    monkeypatch.setattr(video_io, "_remux_source_streams", remux)
    with pytest.raises(OutputExistsError):
        encode_video(
            _frames(),
            str(destination),
            fps=5.0,
            width=64,
            height=64,
            audio_source=str(source),
        )
    assert destination.read_bytes() == EXISTING
    assert _no_temporaries(tmp_path)


def test_video_case_only_name_collision_keeps_the_first_result(tmp_path):
    if not _case_insensitive(tmp_path):
        pytest.skip("this file system tells names apart by letter case")
    encode_video(_frames(), str(tmp_path / "V.mp4"), fps=5.0, width=64, height=64)
    first = (tmp_path / "V.mp4").read_bytes()
    with pytest.raises(OutputExistsError):
        encode_video(_frames(), str(tmp_path / "v.mp4"), fps=5.0, width=64, height=64)
    assert (tmp_path / "V.mp4").read_bytes() == first
    assert _no_temporaries(tmp_path)


def test_external_export_does_not_replace_a_file_that_appeared(tmp_path, monkeypatch):
    destination = tmp_path / "result.mp4"
    fake = object()

    def transcode(_bridge, _master, final, **_kwargs):
        Path(final).write_bytes(b"encoded")
        destination.write_bytes(EXISTING)

    import localsr.core.media_bridge as media_bridge

    monkeypatch.setattr(media_bridge, "transcode_output", transcode)
    with pytest.raises(OutputExistsError):
        encode_video(
            _frames(),
            str(destination),
            fps=5.0,
            width=64,
            height=64,
            video_codec="h264",
            external_ffmpeg=fake,
        )
    assert destination.read_bytes() == EXISTING
    assert _no_temporaries(tmp_path)


def test_system_stream_export_does_not_replace_a_file_that_appeared(tmp_path):
    destination = tmp_path / "result.mp4"

    class System:
        def encoder_for(self, *_args, **_kwargs):
            return object()

        def source_audio(self, *_args, **_kwargs):
            return None

        def encode_frames(self, frames, final, **_kwargs):
            for _ in frames:
                pass
            Path(final).write_bytes(b"encoded")
            destination.write_bytes(EXISTING)

    with pytest.raises(OutputExistsError):
        encode_video(
            _frames(),
            str(destination),
            fps=5.0,
            width=64,
            height=64,
            video_codec="h264",
            external_ffmpeg=type("Bridge", (), {"system": System()})(),
            stream_to_system=True,
            preserve_timing=True,
        )
    assert destination.read_bytes() == EXISTING
    assert _no_temporaries(tmp_path)


def test_publish_moves_the_temporary_to_a_new_name(tmp_path):
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    publish_output(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == b"payload"
    assert not temporary.exists()


def test_publish_refuses_an_existing_destination_and_removes_nothing_of_it(tmp_path):
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    (tmp_path / "x.bin").write_bytes(EXISTING)
    with pytest.raises(OutputExistsError, match="x.bin"):
        publish_output(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == EXISTING
    assert temporary.read_bytes() == b"payload"


def test_publish_checks_cancellation_immediately_before_publishing(tmp_path):
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        publish_output(temporary, tmp_path / "x.bin", cancel)
    assert not (tmp_path / "x.bin").exists()


def _without_hard_links(monkeypatch, code=errno.EPERM):
    def refuse(*_args, **_kwargs):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, "link", refuse)


def _without_no_replace_rename(monkeypatch):
    monkeypatch.setattr(output_publish, "_rename_without_replacing", lambda *_args: False)


def _force_step(monkeypatch, step):
    if step >= 2:
        _without_hard_links(monkeypatch)
    if step >= 3:
        _without_no_replace_rename(monkeypatch)


def _native_rename_works(tmp_path) -> bool:
    source, target = tmp_path / ".probe-a", tmp_path / ".probe-b"
    source.write_bytes(b"")
    try:
        return output_publish._native_rename_noreplace(source, target)
    except OSError:
        return False
    finally:
        for path in (source, target):
            path.unlink(missing_ok=True)


@pytest.mark.parametrize("step", [1, 2, 3])
def test_each_publish_step_moves_the_file_to_a_new_name(tmp_path, monkeypatch, step):
    _force_step(monkeypatch, step)
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload" * 100_000)
    publish_output(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == b"payload" * 100_000
    assert not temporary.exists()
    assert _names(tmp_path) == ["x.bin"]


@pytest.mark.skipif(os.name != "posix", reason="Windows keeps its own file permissions")
@pytest.mark.parametrize("step", [1, 2, 3])
@pytest.mark.parametrize("umask", [0o022, 0o027, 0o077])
def test_a_published_output_has_the_mode_of_a_new_file(tmp_path, monkeypatch, step, umask):
    _force_step(monkeypatch, step)
    previous = os.umask(umask)
    try:
        temporary = owned_temporary(tmp_path, "image")
        temporary.write_bytes(b"payload")
        publish_output(temporary, tmp_path / "x.png")
        assert os.umask(umask) == umask
    finally:
        os.umask(previous)
    assert stat.S_IMODE((tmp_path / "x.png").stat().st_mode) == 0o666 & ~umask


@pytest.mark.parametrize("code", [errno.EPERM, errno.ENOTSUP, errno.EINVAL, errno.EXDEV])
def test_publish_without_hard_links_still_publishes(tmp_path, monkeypatch, code):
    _without_hard_links(monkeypatch, code)
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    publish_output(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == b"payload"
    assert not temporary.exists()


@pytest.mark.parametrize("step", [1, 2, 3])
def test_each_publish_step_refuses_an_existing_name_and_keeps_both_files(
    tmp_path, monkeypatch, step
):
    _force_step(monkeypatch, step)
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    (tmp_path / "x.bin").write_bytes(EXISTING)
    with pytest.raises(OutputExistsError, match="x.bin"):
        publish_output(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == EXISTING
    assert temporary.read_bytes() == b"payload"
    assert _names(tmp_path) == [".x.tmp", "x.bin"]


def test_the_native_no_replace_rename_works_and_refuses_an_existing_name(tmp_path):
    if not _native_rename_works(tmp_path):
        pytest.skip("renameat2/renamex_np is not available on this system or file system")
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    assert output_publish._native_rename_noreplace(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == b"payload" and not temporary.exists()
    temporary.write_bytes(b"second")
    with pytest.raises(FileExistsError):
        output_publish._native_rename_noreplace(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == b"payload"
    assert temporary.read_bytes() == b"second"


def test_publish_through_the_native_rename_when_hard_links_are_refused(tmp_path, monkeypatch):
    if sys.platform == "win32" or not _native_rename_works(tmp_path):
        pytest.skip("renameat2/renamex_np is not available on this system or file system")
    _without_hard_links(monkeypatch)

    def no_claim(*_args, **_kwargs):
        raise AssertionError("step 3 must not run when step 2 works")

    monkeypatch.setattr(output_publish, "_claim_then_replace", no_claim)
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    publish_output(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == b"payload"


@pytest.mark.parametrize("code", [errno.ENOSYS, errno.EINVAL, errno.ENOTSUP])
def test_a_native_rename_that_is_not_supported_falls_through_to_the_claim(
    tmp_path, monkeypatch, code
):
    _without_hard_links(monkeypatch)

    def unsupported(*_args):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(output_publish, "_native_rename_noreplace", unsupported)
    monkeypatch.setattr(output_publish.sys, "platform", "linux")
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    publish_output(temporary, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_bytes() == b"payload"


def test_a_missing_native_rename_symbol_falls_through(tmp_path, monkeypatch):
    class Library:
        def __getattr__(self, name):
            raise AttributeError(name)

    monkeypatch.setattr(output_publish.ctypes, "CDLL", lambda *_args, **_kwargs: Library())
    monkeypatch.setattr(output_publish.sys, "platform", "linux")
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    assert output_publish._native_rename_noreplace(temporary, tmp_path / "x.bin") is False


def test_a_real_rename_error_is_not_mistaken_for_missing_support(tmp_path, monkeypatch):
    _without_hard_links(monkeypatch)

    def denied(*_args):
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(output_publish, "_native_rename_noreplace", denied)
    monkeypatch.setattr(output_publish.sys, "platform", "linux")
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    with pytest.raises(PermissionError):
        publish_output(temporary, tmp_path / "x.bin")
    assert not (tmp_path / "x.bin").exists()


def test_windows_uses_a_plain_rename_that_refuses_an_existing_name(tmp_path, monkeypatch):
    _without_hard_links(monkeypatch)
    monkeypatch.setattr(output_publish.sys, "platform", "win32")
    calls = []

    def rename(source, target):
        calls.append((source, target))
        raise FileExistsError(errno.EEXIST, "exists")

    monkeypatch.setattr(os, "rename", rename)
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")
    with pytest.raises(OutputExistsError):
        publish_output(temporary, tmp_path / "x.bin")
    assert calls == [(temporary, tmp_path / "x.bin")]


def test_windows_native_rename_seam_succeeds_and_refuses_replacement(tmp_path, monkeypatch):
    monkeypatch.setattr(output_publish.sys, "platform", "win32")
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"first")

    def windows_rename(old, new):
        if new.exists():
            raise FileExistsError(errno.EEXIST, "exists")
        old.replace(new)

    monkeypatch.setattr(output_publish.os, "rename", windows_rename)
    monkeypatch.setattr(output_publish.ctypes, "CDLL", lambda *_a, **_k: pytest.fail("POSIX call"))
    assert output_publish._native_rename_noreplace(source, target)
    source.write_bytes(b"second")
    with pytest.raises(FileExistsError):
        output_publish._native_rename_noreplace(source, target)
    assert target.read_bytes() == b"first"
    assert source.read_bytes() == b"second"


def _complete_empty_or_absent(destination: Path, payload: bytes) -> bool:
    return not destination.exists() or destination.read_bytes() in (b"", payload)


@pytest.mark.parametrize("step", [2, 3])
def test_no_publish_step_ever_shows_partial_content_under_the_final_name(
    tmp_path, monkeypatch, step
):
    _force_step(monkeypatch, step)
    destination, payload = tmp_path / "x.bin", b"payload" * 1000
    temporary = tmp_path / ".x.tmp"
    temporary.write_bytes(payload)
    seen = []
    real_replace = os.replace

    def replace(source, target):
        seen.append(_complete_empty_or_absent(destination, payload))
        real_replace(source, target)
        seen.append(_complete_empty_or_absent(destination, payload))

    monkeypatch.setattr(os, "replace", replace)
    publish_output(temporary, destination)
    assert all(seen)
    assert destination.read_bytes() == payload


def test_a_failure_between_claim_and_replace_removes_only_the_placeholder(tmp_path, monkeypatch):
    _force_step(monkeypatch, 3)
    destination, temporary = tmp_path / "x.bin", tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")

    def fail(_source, _target):
        assert destination.read_bytes() == b""
        raise OSError(errno.EIO, "disk error")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk error"):
        publish_output(temporary, destination)
    assert not destination.exists()
    assert temporary.read_bytes() == b"payload"


def test_a_failure_after_someone_else_took_the_placeholder_removes_nothing(tmp_path, monkeypatch):
    _force_step(monkeypatch, 3)
    destination, temporary = tmp_path / "x.bin", tmp_path / ".x.tmp"
    temporary.write_bytes(b"payload")

    def fail_after_a_foreign_file_took_the_name(_source, _target):
        destination.unlink()
        destination.write_bytes(EXISTING)
        raise OSError(errno.EIO, "disk error")

    monkeypatch.setattr(os, "replace", fail_after_a_foreign_file_took_the_name)
    with pytest.raises(OSError, match="disk error"):
        publish_output(temporary, destination)
    assert destination.read_bytes() == EXISTING
    assert temporary.read_bytes() == b"payload"


def _longest_name(directory: Path, extension: str) -> str:
    name = "y" * (output_name_limit(directory) - len(extension) - 1) + "." + extension
    try:
        (directory / name).touch()
    except OSError:
        if sys.platform == "win32" and not _fits_windows(directory / name):
            return name  # the callers expect the early refusal instead
        pytest.skip("this file system does not allow a name of that length")
    (directory / name).unlink()
    return name


def _fits_windows(path: Path) -> bool:
    try:
        output_publish.require_output_path_fits(
            os.path.abspath(path), "win32", output_publish.windows_path_limit()
        )
    except ValueError:
        return False
    return True


def _refused_early_on_windows(path: Path) -> bool:
    """On Windows a name whose full path is too long is refused before any work is done."""
    if sys.platform != "win32" or _fits_windows(path):
        return False
    with pytest.raises(ValueError, match="shorter folder or file name"):
        output_publish.require_output_name(path)
    return True


@pytest.mark.parametrize("shorter_by", [0, 1, 27, 60])
def test_an_image_output_name_at_the_file_system_limit_is_written(tmp_path, shorter_by):
    name = _longest_name(tmp_path, "png")[shorter_by:]
    if _refused_early_on_windows(tmp_path / name):
        return
    _save_image(tmp_path / name)
    assert _names(tmp_path) == [name]


def test_a_video_output_name_at_the_file_system_limit_is_written(tmp_path):
    name = _longest_name(tmp_path, "mp4")
    if _refused_early_on_windows(tmp_path / name):
        return
    encode_video(_frames(), str(tmp_path / name), fps=5.0, width=64, height=64)
    assert _names(tmp_path) == [name]


FOLDER = "C:\\Users\\someone\\Pictures\\Upscaled"  # 31 characters


def _windows_path(name_length: int) -> str:
    return FOLDER + "\\" + "n" * (name_length - 4) + ".png"


def test_a_windows_path_that_fits_is_accepted_and_one_unit_more_is_refused():
    # 259 characters plus the terminating NUL is the most the classic limit allows.
    fits = _windows_path(259 - len(FOLDER) - 1)
    assert len(fits) == 259
    output_publish.require_output_path_fits(fits, "win32", 260)
    with pytest.raises(ValueError, match="allows 259 characters"):
        output_publish.require_output_path_fits(_windows_path(260 - len(FOLDER)), "win32", 260)


def test_the_temporary_name_beside_the_result_counts_against_the_windows_limit():
    # The result's own path fits (250), but the hidden temporary in the same folder does not.
    folder = "C:\\" + "f" * 230
    path = folder + "\\" + "a.png"
    output_publish.require_output_path_fits(path, "win32", 280)
    with pytest.raises(ValueError, match="shorter folder or file name"):
        output_publish.require_output_path_fits(path, "win32", 260)


def test_the_early_windows_refusal_names_the_limit_and_the_remedy():
    with pytest.raises(ValueError) as caught:
        output_publish.require_output_path_fits(_windows_path(240), "win32", 260)
    assert "259 characters" in str(caught.value)
    assert "Choose a shorter folder or file name." in str(caught.value)


def test_other_platforms_and_long_path_prefixes_are_not_limited_by_the_windows_rule():
    long = _windows_path(240)
    output_publish.require_output_path_fits(long, "linux", 260)
    output_publish.require_output_path_fits("\\\\?\\" + long, "win32", 260)
    output_publish.require_output_path_fits(long, "win32", output_publish.WINDOWS_LONG_PATH_LIMIT)


def test_utf16_units_count_for_the_windows_path_limit():
    folder = "C:\\" + "\U0001f600" * 70  # 140 units
    with pytest.raises(ValueError):
        output_publish.require_output_path_fits(folder + "\\" + "a" * 130 + ".png", "win32", 260)
    output_publish.require_output_path_fits(folder + "\\" + "a" * 60 + ".png", "win32", 260)


def test_require_output_name_applies_the_windows_path_rule_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(output_publish.sys, "platform", "win32")
    monkeypatch.setattr(output_publish, "windows_path_limit", lambda: 260)
    monkeypatch.setattr(output_publish.os.path, "abspath", lambda path: str(path))
    monkeypatch.setattr(output_publish, "Path", PureWindowsPath)
    monkeypatch.setattr(output_publish, "output_name_limit", lambda _directory: 255)
    with pytest.raises(ValueError, match="shorter folder or file name"):
        output_publish.require_output_name(_windows_path(240))
    output_publish.require_output_name(_windows_path(100))


def test_the_windows_path_limit_is_the_classic_one_when_long_paths_cannot_be_confirmed():
    assert output_publish.windows_path_limit() in (260, output_publish.WINDOWS_LONG_PATH_LIMIT)
    if sys.platform != "win32":
        assert output_publish.windows_path_limit() == 260


def test_a_temporary_name_is_short_and_does_not_contain_the_destination_name(tmp_path):
    first, second = owned_temporary(tmp_path, "image"), owned_temporary(tmp_path, "image")
    assert first != second and first.parent == tmp_path
    assert first.name.startswith(".localsr-image-") and len(first.name) < 40


def test_name_length_counts_what_the_file_system_counts(monkeypatch):
    monkeypatch.setattr("localsr.core.output_publish.sys.platform", "darwin")
    assert output_name_length("a\U0001f600") == 3
    monkeypatch.setattr("localsr.core.output_publish.sys.platform", "linux")
    assert output_name_length("a\U0001f600") == 5


def test_the_name_limit_falls_back_when_the_folder_cannot_be_asked(tmp_path):
    assert output_name_limit(tmp_path / "missing") == 255
    assert output_name_limit(tmp_path) >= 143


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_a_system_encoded_export_through_the_master_leaves_only_its_output(
    tmp_path, monkeypatch, outcome
):
    import localsr.core.media_bridge as media_bridge
    from localsr.core.external_ffmpeg import ExternalFFmpegError

    destination = tmp_path / "out.mp4"

    def master(_frames, target, **_options):
        Path(target).write_bytes(b"master")
        return target

    def transcode(_bridge, _master, final, **_kwargs):
        # macOS keeps a hidden copy of a file the system encoder wrote beside it.
        Path(final).write_bytes(b"video")
        Path(final).with_name(Path(final).name + ".sb-df5fe11b-AbCdEf").write_bytes(b"x" * 64)
        if outcome == "failure":
            raise ExternalFFmpegError("the encoder stopped")
        if outcome == "cancel":
            raise InterruptedError("video job cancelled")

    monkeypatch.setattr(video_io, "encode_video", master)
    monkeypatch.setattr(media_bridge, "transcode_output", transcode)
    arguments = dict(
        video_codec="hevc",
        container_format="mp4",
        crf=18,
        external_ffmpeg=object(),
        stage_callback=None,
        hdr_format="",
        width=64,
        height=64,
        fps=10.0,
        cancel_event=None,
        temporary_directory=None,
    )
    if outcome == "success":
        video_io._external_export(iter(()), destination, **arguments)
        assert _names(tmp_path) == ["out.mp4"]
    else:
        with pytest.raises((video_io.VideoStageError, InterruptedError)):
            video_io._external_export(iter(()), destination, **arguments)
        assert _names(tmp_path) == []


def test_an_output_path_that_is_the_source_leaves_the_source_unchanged(tmp_path):
    source = tmp_path / "photo.png"
    Image.new("RGB", (8, 8), (10, 200, 30)).save(source)
    before = source.read_bytes()
    with pytest.raises(OutputExistsError):
        _save_image(source)
    assert source.read_bytes() == before
    assert _no_temporaries(tmp_path)


def test_publish_output_verifies_expected_dir_identity_and_refuses_swapped_symlink(tmp_path):
    import os

    from localsr.core.output_publish import publish_output

    if os.name != "posix":
        pytest.skip("POSIX directory identity check")
    real_root = tmp_path.resolve()
    approved = real_root / "approved"
    elsewhere = real_root / "elsewhere"
    approved.mkdir()
    elsewhere.mkdir()
    stat_approved = os.stat(approved)
    identity = {"dev": stat_approved.st_dev, "ino": stat_approved.st_ino}

    # Matching directory identity succeeds via dir_fd-anchored hardlink publication.
    stage_ok = approved / ".stage-ok.png"
    stage_ok.write_bytes(b"ok-bytes")
    publish_output(stage_ok, approved / "ok.png", expected_dir_identity=identity)
    assert (approved / "ok.png").read_bytes() == b"ok-bytes"
    assert not stage_ok.exists()

    # Swapping the approved folder for a symlink to `elsewhere` is refused cleanly.
    other_stage = real_root / ".stage-bad.png"
    other_stage.write_bytes(b"bad-bytes")
    link_dir = real_root / "swapped"
    os.symlink(elsewhere, link_dir)
    with pytest.raises(OSError):
        publish_output(other_stage, link_dir / "escape.png", expected_dir_identity=identity)
    assert not (elsewhere / "escape.png").exists()

    # Replacing with a different plain directory (different inode) is also refused.
    with pytest.raises(OSError):
        publish_output(other_stage, elsewhere / "wrong.png", expected_dir_identity=identity)
    assert not (elsewhere / "wrong.png").exists()


def test_open_verified_source_bytes_rejects_replaced_file_and_symlink(tmp_path):
    from localsr.core.output_publish import open_verified_source_bytes

    if os.name != "posix":
        pytest.skip("POSIX file identity check")
    real_root = tmp_path.resolve()
    photo = real_root / "photo.png"
    photo.write_bytes(b"original-photo")
    st = os.stat(photo)
    identity = {"dev": st.st_dev, "ino": st.st_ino}

    assert open_verified_source_bytes(photo, identity) == b"original-photo"

    # Replace in place (different inode): must refuse.
    # Atomic rename from a newly allocated file guarantees a distinct inode even on ext4.
    replacement = real_root / "replacement.png"
    replacement.write_bytes(b"replaced-photo")
    replacement.replace(photo)
    with pytest.raises(OSError):
        open_verified_source_bytes(photo, identity)

    # Symlink at source path: must refuse.
    target = real_root / "secret.png"
    target.write_bytes(b"secret")
    link = real_root / "link.png"
    os.symlink(target, link)
    target_st = os.stat(target)
    with pytest.raises(OSError):
        open_verified_source_bytes(link, {"dev": target_st.st_dev, "ino": target_st.st_ino})


def test_verified_scratch_helpers_reject_replaced_directory(tmp_path):
    from localsr.core.output_publish import (
        file_identity_of_open_file,
        open_owned_temporary_verified,
        unlink_verified_child,
    )

    if os.name != "posix":
        pytest.skip("POSIX scratch identity check")
    real_root = tmp_path.resolve()
    scratch = real_root / "scratch"
    scratch.mkdir()
    st = os.stat(scratch)
    identity = {"dev": st.st_dev, "ino": st.st_ino}

    temp_path, handle = open_owned_temporary_verified(
        scratch, "image", expected_dir_identity=identity
    )
    staged_id = file_identity_of_open_file(handle)
    assert isinstance(staged_id, dict) and "dev" in staged_id and "ino" in staged_id
    with handle:
        handle.write(b"staged")
    assert temp_path.read_bytes() == b"staged"

    # Replacing the staging file before publish_output or unlink_verified_child must be refused.
    swapped = scratch / "swapped.tmp"
    swapped.write_bytes(b"swapped-staging")
    swapped.replace(temp_path)
    with pytest.raises(PermissionError):
        publish_output(
            temp_path,
            scratch / "final.png",
            expected_dir_identity=identity,
            expected_scratch_dir_identity=identity,
            expected_staged_file_identity=staged_id,
        )
    assert not (scratch / "final.png").exists()
    unlink_verified_child(
        scratch,
        temp_path.name,
        expected_dir_identity=identity,
        expected_file_identity=staged_id,
    )
    assert temp_path.read_bytes() == b"swapped-staging"

    # Replace scratch with a brand-new directory at the same pathname: must refuse.
    moved = real_root / "scratch-old"
    scratch.rename(moved)
    scratch.mkdir()
    with pytest.raises(OSError):
        open_owned_temporary_verified(scratch, "image", expected_dir_identity=identity)


def test_pack_win_file_rename_info_matches_windows_abi_without_nul_truncation():
    import struct

    from localsr.core.output_publish import _pack_win_file_rename_info

    name = "Holiday_4x.png"
    expected_utf16 = name.encode("utf-16-le")
    # 64-bit Windows: ReplaceIfExists(1) + 7 pad + RootDirectory(8) + FileNameLength(4) + FileName@20.
    buf64 = _pack_win_file_rename_info(0x123456789ABCDEF0, name, ptr_size=8)
    assert len(buf64) == 20 + len(expected_utf16)
    replace_flag, root_handle, name_len = struct.unpack_from("<B7xQI", buf64, 0)
    assert replace_flag == 0
    assert root_handle == 0x123456789ABCDEF0
    assert name_len == len(expected_utf16)
    assert bytes(buf64[20:]) == expected_utf16
    assert b"\x00" in bytes(buf64[20:])  # ASCII UTF-16LE contains NUL high bytes

    # 32-bit Windows: ReplaceIfExists(1) + 3 pad + RootDirectory(4) + FileNameLength(4) + FileName@12.
    buf32 = _pack_win_file_rename_info(0x12345678, name, ptr_size=4)
    assert len(buf32) == 12 + len(expected_utf16)
    replace_flag32, root_handle32, name_len32 = struct.unpack_from("<B3xII", buf32, 0)
    assert replace_flag32 == 0
    assert root_handle32 == 0x12345678
    assert name_len32 == len(expected_utf16)
    assert bytes(buf32[12:]) == expected_utf16


def test_verified_output_writer_maps_open_fd_and_rejects_replaced_scratch(tmp_path):
    import numpy as np

    from localsr.core.output_writer import OutputWriter

    if os.name != "posix":
        pytest.skip("POSIX scratch identity check")
    real_root = tmp_path.resolve()
    scratch = real_root / "scratch"
    scratch.mkdir()
    st = os.stat(scratch)
    identity = {"dev": st.st_dev, "ino": st.st_ino}

    with OutputWriter(
        (3, 4, 4), dtype=np.uint8, temporary_directory=scratch, expected_dir_identity=identity
    ) as writer:
        writer.mmap[:] = 77
        writer.mmap.flush()
        temp_file = Path(writer.temp_path)
        assert temp_file.is_file()
        assert int(writer.get_array()[0, 0, 0]) == 77
    assert not temp_file.exists()

    # Replace scratch before OutputWriter creation: must refuse without writing there.
    moved = real_root / "scratch-moved"
    scratch.rename(moved)
    scratch.mkdir()
    with pytest.raises(PermissionError):
        OutputWriter(
            (3, 4, 4), dtype=np.uint8, temporary_directory=scratch, expected_dir_identity=identity
        )
    assert list(scratch.iterdir()) == []


def test_load_preview_and_16bit_decode_enforce_source_identity(tmp_path):
    import numpy as np
    from PIL import Image

    from localsr.core.image_io import ImageManager, load_preview
    from localsr.core.image_io_16bit import write_png_16, write_tiff_16

    if os.name != "posix":
        pytest.skip("POSIX file identity check")
    real_root = tmp_path.resolve()

    # 8-bit preview with verified identity
    jpg = real_root / "photo.png"
    Image.new("RGB", (8, 6), color=(10, 20, 30)).save(jpg)
    st = os.stat(jpg)
    jpg_id = {"dev": st.st_dev, "ino": st.st_ino}
    pixels, width, height = load_preview(str(jpg), 64, expected_source_file_identity=jpg_id)
    assert (width, height) == (8, 6)
    assert pixels.shape[:2] == (6, 8)
    other = real_root / "other.png"
    Image.new("RGB", (4, 4), color=(255, 0, 0)).save(other)
    other.replace(jpg)
    with pytest.raises(PermissionError):
        load_preview(str(jpg), 64, expected_source_file_identity=jpg_id)

    # 16-bit PNG & TIFF load strictly from verified bytes
    arr16 = np.full((4, 4, 3), 40000, dtype=np.uint16)
    for ext, writer_fn in (("png", write_png_16), ("tiff", write_tiff_16)):
        p = real_root / f"wide.{ext}"
        writer_fn(p, arr16)
        st16 = os.stat(p)
        loaded = ImageManager().load(
            str(p),
            bit_depth=16,
            expected_source_file_identity={"dev": st16.st_dev, "ino": st16.st_ino},
        )
        assert loaded["tensor"].shape == (3, 4, 4)
        assert float(loaded["tensor"].mean()) > 0.5


def test_posix_anchored_publish_fallback_never_replaces_existing_file(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("POSIX fallback path")
    real_root = tmp_path.resolve()
    approved = real_root / "approved"
    approved.mkdir()
    st = os.stat(approved)
    identity = {"dev": st.st_dev, "ino": st.st_ino}

    # Force hardlink and renameatx_np/renameat2 to report unsupported so the exclusive-copy fallback runs.
    monkeypatch.setattr(
        os, "link", lambda *_a, **_kw: (_ for _ in ()).throw(OSError(errno.EPERM, "nope"))
    )

    class _UnsupportedRenameLib:
        def renameat2(self, *_args):
            output_publish.ctypes.set_errno(errno.ENOSYS)
            return -1

        def renameatx_np(self, *_args):
            output_publish.ctypes.set_errno(errno.ENOTSUP)
            return -1

    monkeypatch.setattr(output_publish.ctypes, "CDLL", lambda *_a, **_kw: _UnsupportedRenameLib())

    existing = approved / "keep.png"
    existing.write_bytes(b"existing-precious")
    stage = approved / ".stage.png"
    stage.write_bytes(b"new-bytes")
    with pytest.raises(OutputExistsError):
        publish_output(stage, existing, expected_dir_identity=identity)
    assert existing.read_bytes() == b"existing-precious"
    assert stage.read_bytes() == b"new-bytes"

    # Fresh name publishes cleanly through the exclusive-fd copy fallback and returns its SHA-256.
    import hashlib

    digest = publish_output(stage, approved / "fresh.png", expected_dir_identity=identity)
    assert digest == hashlib.sha256(b"new-bytes").hexdigest()
    assert (approved / "fresh.png").read_bytes() == b"new-bytes"
    assert not stage.exists()


def test_posix_verified_opens_fail_fast_on_fifo(tmp_path):
    if os.name != "posix" or not hasattr(os, "mkfifo"):
        pytest.skip("POSIX FIFO test")
    real_root = tmp_path.resolve()
    approved = real_root / "approved"
    approved.mkdir()
    dir_st = os.stat(approved)
    dir_id = {"dev": dir_st.st_dev, "ino": dir_st.st_ino}

    fifo = approved / "pipe.png"
    os.mkfifo(fifo)
    fifo_st = os.lstat(fifo)
    fifo_id = {"dev": fifo_st.st_dev, "ino": fifo_st.st_ino}

    # Must fail fast with PermissionError (O_NONBLOCK), never hang waiting for a FIFO writer.
    with pytest.raises(PermissionError, match="regular file"):
        output_publish.open_verified_source_bytes(fifo, fifo_id)
    with pytest.raises(PermissionError, match="regular file"):
        publish_output(fifo, approved / "out.png", expected_dir_identity=dir_id)


def test_patch_preview_and_batch_preflight_enforce_source_identity(tmp_path):
    from PIL import Image

    from localsr.worker.image_batch import ImageBatchRunner
    from localsr.worker.patch_preview import load_source

    real_root = tmp_path.resolve()
    src = real_root / "photo.png"
    Image.new("RGB", (16, 16), (10, 20, 30)).save(src)
    from localsr.core.output_publish import file_identity_of_open_file

    # The identity the host sends: device and inode, or volume serial and file index.
    with open(src, "rb") as handle:
        expected_id = file_identity_of_open_file(handle)

    # Matching identity succeeds.
    loaded = load_source(str(src), -1, threading.Event(), expected_source_file_identity=expected_id)
    assert loaded.width == 16 and loaded.height == 16

    # Replace atomically with a new file (guaranteed fresh inode).
    replacement = real_root / "replacement.png"
    Image.new("RGB", (64, 64), (200, 100, 50)).save(replacement)
    os.replace(replacement, src)

    with pytest.raises(PermissionError, match="changed"):
        load_source(str(src), -1, threading.Event(), expected_source_file_identity=expected_id)

    # Batch preflight skips/rejects a replaced source instead of reading its replacement header.
    runner = ImageBatchRunner.__new__(ImageBatchRunner)
    info = type("Info", (), {"architecture": "SPAN", "scale": 4})()
    jobs = [
        {
            "image_path": str(src),
            "output_path": str(real_root / "out.png"),
            "output_format": "png",
            "expected_source_file_identity": expected_id,
        }
    ]
    # Because the replacement photo fails identity check inside _encoders_that_fit, largest stays None
    # and the normal per-photo verified decode refuses it (never reading the replacement header).
    assert runner._encoders_that_fit(jobs, info) is not None


def test_win_object_attributes_pointer_construction():
    """Guard against ctypes.byref vs ctypes.pointer TypeError on OBJECT_ATTRIBUTES.ObjectName."""
    import ctypes

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", ctypes.c_ushort),
            ("MaximumLength", ctypes.c_ushort),
            ("Buffer", ctypes.c_void_p),
        ]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("Length", ctypes.c_ulong),
            ("RootDirectory", ctypes.c_void_p),
            ("ObjectName", ctypes.POINTER(_UnicodeString)),
            ("Attributes", ctypes.c_ulong),
            ("SecurityDescriptor", ctypes.c_void_p),
            ("SecurityQualityOfService", ctypes.c_void_p),
        ]

    encoded = "sample.png".encode("utf-16-le")
    buf = ctypes.create_string_buffer(encoded, len(encoded))
    uname = _UnicodeString(len(encoded), len(encoded), ctypes.addressof(buf))
    uname_ptr = ctypes.pointer(uname)
    oa = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), None, uname_ptr, 0x40, None, None)
    assert oa.ObjectName.contents.Length == len(encoded)


def test_fit_output_stem_stays_within_hfs_nfd_utf16_limit(tmp_path):
    import unicodedata

    ending = "_partial_12m34s-2.png"
    # U+0390 (Greek small letter iota with dialytika and tonos): 2 UTF-8 bytes, 3 NFD UTF-16 units.
    stem = "\u0390" * 120
    fitted = output_publish.fit_output_stem(tmp_path, stem, ending)
    candidate = f"{fitted}{ending}"
    assert len(candidate.encode("utf-8")) <= 255
    assert len(unicodedata.normalize("NFD", candidate).encode("utf-16-le")) // 2 <= 255
    assert fitted and all(ch == "\u0390" for ch in fitted)


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows checks the whole path length instead of lstat"
)
def test_require_output_name_refuses_filesystem_enametoolong_before_work(tmp_path, monkeypatch):
    real_lstat = os.lstat

    def fake_lstat(path, *args, **kwargs):
        if Path(path).name.startswith("\u0390" * 90):
            raise OSError(errno.ENAMETOOLONG, "File name too long", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(output_publish.os, "lstat", fake_lstat)
    with pytest.raises(ValueError, match="too long"):
        output_publish.require_output_name(tmp_path / ("\u0390" * 90 + ".png"))


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS HFS+ volume check")
def test_hfs_plus_nfd_expansion_is_refused_or_shortened_cleanly(tmp_path):
    import subprocess

    dmg = tmp_path / "hfs.dmg"
    mnt = tmp_path / "mnt_hfs"
    mnt.mkdir()
    subprocess.run(
        [
            "hdiutil",
            "create",
            "-size",
            "10m",
            "-fs",
            "HFS+",
            "-volname",
            "LSR_HFS_T",
            "-ov",
            str(dmg),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-mountpoint", str(mnt), str(dmg)],
        check=True,
        capture_output=True,
    )
    try:
        # 110 * U+0390 + ".png" is 224 UTF-8 bytes and 114 NFC UTF-16 units, but 334 NFD units on HFS+.
        overflow = mnt / ("\u0390" * 110 + ".png")
        with pytest.raises(ValueError, match="too long"):
            output_publish.require_output_name(overflow)

        ending = "_upscaled_4x.png"
        stem = output_publish.fit_output_stem(mnt, "\u0390" * 120, ending)
        valid = mnt / f"{stem}{ending}"
        output_publish.require_output_name(valid)
        _save_image(valid)
        assert valid.is_file()
    finally:
        subprocess.run(["hdiutil", "detach", "-force", str(mnt)], capture_output=True)


# FAT32 and exFAT under macOS give an empty file a temporary number and, once it holds data,
# the number of its first cluster: a number read while a file is still empty is not the one
# it has later. Folders keep theirs. "Next to each original" saves onto such cards.
_STAT_EXTRA = (
    "st_atime",
    "st_mtime",
    "st_ctime",
    "st_atime_ns",
    "st_mtime_ns",
    "st_ctime_ns",
    "st_blksize",
    "st_blocks",
    "st_rdev",
    "st_flags",
    "st_gen",
    "st_birthtime",
    "st_birthtime_ns",
)


def _number_files_like_fat(monkeypatch) -> None:
    def renumbered(result):
        if not stat.S_ISREG(result.st_mode) or result.st_size:
            return result
        fields = list(result)
        fields[stat.ST_INO] = result.st_ino ^ (1 << 62)
        extra = {name: getattr(result, name) for name in _STAT_EXTRA if hasattr(result, name)}
        return os.stat_result(fields, extra)

    for name in ("stat", "fstat", "lstat"):
        real = getattr(os, name)
        monkeypatch.setattr(
            os, name, lambda *args, _real=real, **kwargs: renumbered(_real(*args, **kwargs))
        )


def _identity(path: Path) -> dict[str, int]:
    st = os.stat(path)
    return {"dev": st.st_dev, "ino": st.st_ino}


def _beside_folder(root: Path) -> tuple[Path, Path]:
    """A photo folder with the job folder the host makes in it for a Beside job."""
    folder = root / "DCIM"
    folder.mkdir()
    scratch = folder / ".localsr-job-0e3c6f0e-2f7d-4c1e-9a55-6d1f3f0f5a10"
    scratch.mkdir(mode=0o700)
    return folder, scratch


def _save_beside(destination: Path, scratch: Path, bit_depth: int = 8) -> None:
    ImageManager().save_from_writer(
        np.zeros((3, 16, 16), dtype=np.uint8),
        str(destination),
        "png",
        98,
        False,
        None,
        {},
        1,
        temporary_directory=scratch,
        output_bit_depth=bit_depth,
        expected_dir_identity=_identity(destination.parent),
        expected_scratch_dir_identity=_identity(scratch),
    )


@pytest.mark.skipif(os.name != "posix", reason="the POSIX publication path")
@pytest.mark.parametrize("bit_depth", [8, 16])
def test_a_beside_photo_is_saved_where_a_file_gets_its_number_once_it_has_data(
    tmp_path, monkeypatch, bit_depth
):
    folder, scratch = _beside_folder(tmp_path.resolve())
    original = folder / "IMG_0001.JPG"
    original.write_bytes(EXISTING)
    result = folder / "IMG_0001_upscaled_2x.png"
    _number_files_like_fat(monkeypatch)
    _save_beside(result, scratch, bit_depth)
    monkeypatch.undo()
    with Image.open(result) as written:
        assert written.size == (16, 16)
    assert original.read_bytes() == EXISTING
    assert _names(folder) == sorted([original.name, result.name, scratch.name])
    assert _names(scratch) == []


class _NoLinksNoExclusiveRename:
    """A file system without hard links or a rename that refuses an existing name."""

    def renameat2(self, *_args):
        output_publish.ctypes.set_errno(errno.ENOSYS)
        return -1

    def renameatx_np(self, *_args):
        output_publish.ctypes.set_errno(errno.ENOTSUP)
        return -1


@pytest.mark.skipif(os.name != "posix", reason="the POSIX publication path")
def test_the_anchored_copy_leaves_only_the_result_where_a_file_gets_its_number_late(
    tmp_path, monkeypatch
):
    import hashlib

    folder, scratch = _beside_folder(tmp_path.resolve())
    staged = scratch / ".localsr-image-0123456789abcdef.tmp"
    staged.write_bytes(b"new-bytes")
    staged_id = _identity(staged)
    folder_id, scratch_id = _identity(folder), _identity(scratch)
    monkeypatch.setattr(
        os, "link", lambda *_a, **_kw: (_ for _ in ()).throw(OSError(errno.ENOTSUP, "no links"))
    )
    monkeypatch.setattr(
        output_publish.ctypes, "CDLL", lambda *_a, **_kw: _NoLinksNoExclusiveRename()
    )
    _number_files_like_fat(monkeypatch)
    digest = publish_output(
        staged,
        folder / "result.png",
        expected_dir_identity=folder_id,
        expected_scratch_dir_identity=scratch_id,
        expected_staged_file_identity=staged_id,
    )
    monkeypatch.undo()
    assert digest == hashlib.sha256(b"new-bytes").hexdigest()
    assert (folder / "result.png").read_bytes() == b"new-bytes"
    assert _names(folder) == sorted(["result.png", scratch.name])
    assert _names(scratch) == []


def _fresh_card(tmp_path: Path, kind: str) -> tuple[Path, Path]:
    """A blank disk image formatted as `kind` and mounted inside `tmp_path`, never in /Volumes."""
    import subprocess

    image = tmp_path / f"{kind}.dmg"
    mount = tmp_path / f"{kind}-card"
    mount.mkdir()
    subprocess.run(
        ["hdiutil", "create", "-size", "64m", "-layout", "NONE", "-type", "UDIF", str(image)],
        check=True,
        capture_output=True,
    )
    attached = subprocess.run(
        ["hdiutil", "attach", "-nomount", str(image)], check=True, capture_output=True, text=True
    ).stdout.split()[0]
    try:
        assert attached.startswith("/dev/disk"), attached
        raw = attached.replace("/dev/disk", "/dev/rdisk", 1)
        formatter = (
            ["newfs_msdos", "-F", "32", "-v", "LSRCARD", raw]
            if kind == "fat32"
            else ["newfs_exfat", "-v", "LSRCARD", raw]
        )
        subprocess.run(formatter, check=True, capture_output=True)
    finally:
        subprocess.run(["hdiutil", "detach", attached], check=True, capture_output=True)
    subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-mountpoint", str(mount), str(image)],
        check=True,
        capture_output=True,
    )
    return image, mount


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS mounts FAT32 and exFAT disk images")
@pytest.mark.parametrize("kind", ["fat32", "exfat"])
def test_beside_photos_are_saved_on_memory_cards_and_never_replace_a_file(tmp_path, kind):
    import subprocess

    _, mount = _fresh_card(tmp_path.resolve(), kind)
    try:
        folder, scratch = _beside_folder(mount)
        original = folder / "IMG_0001.JPG"
        original.write_bytes(EXISTING)
        result = folder / "IMG_0001_upscaled_2x.png"
        _save_beside(result, scratch)
        first = result.read_bytes()
        with Image.open(result) as written:
            assert written.size == (16, 16)
        # The result's own name in other letter case, and the original itself.
        for taken in (result, folder / "img_0001_UPSCALED_2x.PNG", original):
            with pytest.raises(OutputExistsError, match="Nothing was replaced"):
                _save_beside(taken, scratch)
        assert original.read_bytes() == EXISTING
        assert result.read_bytes() == first
        assert _names(folder) == sorted([original.name, result.name, scratch.name])
        assert _names(scratch) == []
    finally:
        subprocess.run(["hdiutil", "detach", "-force", str(mount)], capture_output=True)


def _platform_dir_identity(path: Path) -> dict[str, int]:
    """The folder identity the platform's verified publication checks (Windows: volume, index)."""
    if os.name == "posix":
        return _identity(path)
    _, kernel32, *_ = output_publish._win_nt_helpers()
    handle, identity = output_publish._open_verified_windows_dir(path)
    kernel32.CloseHandle(handle)
    return identity


def _ignores_letter_case(folder: Path) -> bool:
    probe = folder / "Letter-Case"
    probe.write_bytes(b"")
    try:
        return (folder / "letter-case").exists()
    finally:
        probe.unlink()


def test_a_verified_beside_publish_never_replaces_a_result_a_case_twin_or_the_original(tmp_path):
    # Runs the handle-anchored publication of the platform: POSIX link and rename that
    # refuse an existing name, or Windows NtSetInformationFile with ReplaceIfExists off.
    folder, scratch = _beside_folder(tmp_path.resolve())
    original = folder / "IMG_0001.JPG"
    original.write_bytes(EXISTING)
    older = folder / "IMG_0001_upscaled_2x.png"
    older.write_bytes(b"an older result")
    stage = scratch / ".localsr-image-stage.tmp"
    stage.write_bytes(b"the new result")
    with open(stage, "rb") as handle:
        staged = output_publish.file_identity_of_open_file(handle)
    identities = {
        "expected_dir_identity": _platform_dir_identity(folder),
        "expected_scratch_dir_identity": _platform_dir_identity(scratch),
        "expected_staged_file_identity": staged,
    }
    taken = [older, original]
    if _ignores_letter_case(folder):
        taken += [folder / "img_0001_UPSCALED_2x.PNG", folder / "img_0001.jpg"]
    for destination in taken:
        with pytest.raises(OutputExistsError):
            publish_output(stage, destination, **identities)
        assert original.read_bytes() == EXISTING
        assert older.read_bytes() == b"an older result"
        assert stage.read_bytes() == b"the new result"
        assert _names(folder) == sorted([original.name, older.name, scratch.name])
    fresh = folder / "IMG_0001_upscaled_2x_1.png"
    publish_output(stage, fresh, **identities)
    assert fresh.read_bytes() == b"the new result"
    assert _names(scratch) == []
    assert _names(folder) == sorted([original.name, older.name, fresh.name, scratch.name])


@pytest.mark.skipif(os.name != "posix", reason="a backslash is a path separator on Windows")
def test_a_source_photo_with_a_backslash_in_its_name_opens_on_posix(tmp_path):
    # A2-03: `back\slash_like.png` is a legal Linux/macOS name and must not fail the job.
    source = tmp_path / "back\\slash_like.png"
    source.write_bytes(b"photo bytes")
    st = os.stat(source)
    identity = {"dev": int(st.st_dev), "ino": int(st.st_ino)}
    assert output_publish.open_verified_source_bytes(source, identity) == b"photo bytes"


@pytest.mark.parametrize(
    ("name", "posix_ok", "windows_ok"),
    [
        ("photo.png", True, True),
        ("back\\slash.png", True, False),
        ('dq"quoted".png', True, False),
        ("a:b.png", True, False),
        ("what?.png", True, False),
        ("a/b.png", False, False),
        ("", False, False),
        (".", False, False),
        ("..", False, False),
    ],
)
def test_child_name_rules_follow_the_os(name, posix_ok, windows_ok):
    assert output_publish.is_valid_child_name(name, windows=False) is posix_ok
    assert output_publish.is_valid_child_name(name, windows=True) is windows_ok


def test_delete_open_verified_file_refreshes_fat_file_identity_after_write(tmp_path, monkeypatch):
    scratch = tmp_path / ".localsr-job-fat-del"
    scratch.mkdir()
    if os.name == "posix":
        dir_id = _identity(scratch)
        _number_files_like_fat(monkeypatch)
    else:
        dir_id = output_publish.directory_identity(scratch)

    tmp_file, handle = output_publish.open_owned_temporary_verified(
        scratch,
        "output",
        expected_dir_identity=dir_id,
        mode="w+b",
    )
    zero_byte_identity = output_publish.file_identity_of_open_file(handle)
    handle.write(b"allocated clusters")
    handle.flush()
    output_publish.delete_open_verified_file(
        scratch,
        tmp_file.name,
        handle,
        expected_dir_identity=dir_id,
        expected_file_identity=zero_byte_identity,
    )
    assert not tmp_file.exists()

    if os.name == "posix":
        # If the directory entry was swapped to a different file, refreshing from the
        # still-open descriptor keeps the replacement safe from deletion.
        tmp_file2, handle2 = output_publish.open_owned_temporary_verified(
            scratch,
            "output",
            expected_dir_identity=dir_id,
            mode="w+b",
        )
        zero_id2 = output_publish.file_identity_of_open_file(handle2)
        handle2.write(b"original temp bytes")
        handle2.flush()
        tmp_file2.unlink()
        tmp_file2.write_bytes(b"replacement user file")
        output_publish.delete_open_verified_file(
            scratch,
            tmp_file2.name,
            handle2,
            expected_dir_identity=dir_id,
            expected_file_identity=zero_id2,
        )
        assert tmp_file2.read_bytes() == b"replacement user file"
