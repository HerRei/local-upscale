"""The one-click check of an FFmpeg the user found: run only on the user's word, say what it can do."""

from __future__ import annotations

import json
import os

import pytest

from localsr.core.external_ffmpeg import check_main

pytestmark = pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for FFmpeg")


def _fake(tmp_path, name: str, version: str, encoders: str):
    program = tmp_path / name
    program.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  *-version*) echo "{version}" ;;\n'
        f"  *-encoders*) printf '%s\\n' {encoders} ;;\n"
        "esac\n"
    )
    program.chmod(0o755)
    return program


def _answer(capsys) -> dict:
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_a_full_ffmpeg_reports_its_version_and_the_formats_it_unlocks(tmp_path, capsys):
    program = _fake(
        tmp_path,
        "ffmpeg",
        "ffmpeg version 7.1-test Copyright",
        "' V....D libx264 H.264' ' V....D libx265 HEVC' ' V....D prores_ks ProRes'",
    )
    assert check_main([str(program)]) == 0
    answer = _answer(capsys)
    assert answer == {
        "ok": True,
        "path": str(program),
        "version": "7.1-test",
        "h264": True,
        "hevc": True,
        "prores": True,
        "error": "",
    }


def test_an_ffmpeg_without_h264_and_hevc_encoders_is_refused_with_a_reason(tmp_path, capsys):
    program = _fake(tmp_path, "ffmpeg", "ffmpeg version 2.8-old", "' V....D mpeg4 MPEG-4'")
    assert check_main([str(program)]) == 1
    answer = _answer(capsys)
    assert answer["ok"] is False
    assert answer["version"] == "2.8-old"
    assert "H.264" in answer["error"] and "HEVC" in answer["error"]
    assert "2.8-old" in answer["error"]


def test_a_program_that_is_not_ffmpeg_is_refused(tmp_path, capsys):
    program = _fake(tmp_path, "ffmpeg", "something else 1.0", "")
    assert check_main([str(program)]) == 1
    answer = _answer(capsys)
    assert answer["ok"] is False
    assert "does not identify as FFmpeg" in answer["error"]


def test_a_missing_program_is_refused(tmp_path, capsys):
    assert check_main([str(tmp_path / "missing")]) == 1
    assert "not an executable file" in _answer(capsys)["error"]
