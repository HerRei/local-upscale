"""The name of a kept part (a stopped photo's finished tiles, a stopped video's first minutes)
on Windows, where a path is limited to 260 characters unless long paths are on.

The engine names the part (``partial_image.partial_output_path``,
``video_io.partial_destination``, both through ``output_publish.fit_output_stem``); the host
accepts only the name it expects (``results.rs`` ``is_partial_photo_output``,
``partial_output_seconds``). Both read ``fixtures/partial_name_cases.json``, so they keep one
rule: the requested stem cut to the file-name limit, then to the room the folder leaves in
the path; with long paths on (``engine_path_limit``) the engine makes no path cut. A host
that cut only to 255 bytes refused a part whose name filled the path ("The engine reported a
result the app did not ask for").
"""

from __future__ import annotations

import json
import ntpath
import sys
from pathlib import Path, PureWindowsPath

import pytest

import localsr.core.output_publish as output_publish
from localsr.core import partial_image, video_io

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "partial_name_cases.json").read_text(encoding="utf-8")
)


def engine_partial_name(monkeypatch, case: dict) -> str:
    """The name the engine gives the kept part of ``case`` on Windows without long paths."""
    folder = case["folder"]
    requested = f"{folder}\\{case['requested']}"
    taken = {f"{folder}\\{name}" for name in case.get("taken", [])}
    monkeypatch.setattr(sys, "platform", "win32")
    limit = case.get("engine_path_limit", CASES["path_limit"])
    monkeypatch.setattr(output_publish, "windows_path_limit", lambda: limit)
    monkeypatch.setattr(output_publish, "output_name_limit", lambda _directory: 255)
    monkeypatch.setattr(output_publish.os.path, "abspath", str)
    monkeypatch.setattr(output_publish.os.path, "lexists", lambda path: str(path) in taken)
    monkeypatch.setattr(partial_image, "Path", PureWindowsPath)
    if case["kind"] == "photo":
        reported = partial_image.partial_output_path(requested)
    else:
        reported = str(video_io.partial_destination(PureWindowsPath(requested), case["seconds"]))
    assert ntpath.dirname(reported) == folder
    return ntpath.basename(reported)


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["name"])
def test_the_engine_names_kept_parts_as_the_host_expects(monkeypatch, case):
    folder, requested = case["folder"], case["requested"]
    # The host's own name for the result fits the path (commands.rs path_room).
    assert len(f"{folder}\\{requested}".encode("utf-16-le")) // 2 < CASES["path_limit"]
    name = engine_partial_name(monkeypatch, case)
    assert name == case["partial"]
    if "engine_path_limit" not in case:
        assert len(f"{folder}\\{name}".encode("utf-16-le")) // 2 < CASES["path_limit"]
    assert len(name.encode("utf-8")) <= 255
