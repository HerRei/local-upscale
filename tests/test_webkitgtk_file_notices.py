"""scripts/webkitgtk_file_notices.py: every holder's copyright line reaches the AppImage."""

from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import webkitgtk_file_notices as notices  # noqa: E402

BSD = """/*
 * Copyright (C) {year} {holder}
 *
 * Redistribution and use in source and binary forms, with or without
 * modification, are permitted provided that the following conditions
 * are met:
 * 1. Redistributions of source code must retain the above copyright
 *    notice, this list of conditions and the following disclaimer.
 * 2. Redistributions in binary form must reproduce the above copyright
 *    notice, this list of conditions and the following disclaimer in the
 *    documentation and/or other materials provided with the distribution.
 */

#include "config.h"
int f(void) {{ return 0; }}
"""
LGPL = """/*
    Copyright (C) 2009 Igalia S.L.

    This library is free software; you can redistribute it and/or
    modify it under the terms of the GNU Library General Public
    License as published by the Free Software Foundation; either
    version 2 of the License, or (at your option) any later version.
*/
#pragma once
"""
MPL = """# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.

pdfjs-previous-button-label = Previous
"""

TREE = {
    "Source/WTF/wtf/A.cpp": BSD.format(year=2014, holder="Apple Inc. All rights reserved."),
    "Source/WebCore/dom/B.cpp": BSD.format(year=2012, holder="Google Inc."),
    "Source/WebKit/glib/C.h": LGPL,
    "Source/ThirdParty/pdfjs/web/locale/de/viewer.ftl": MPL,
    "Source/ThirdParty/ANGLE/third_party/zlib/google/zip.cc": BSD.format(
        year=2019, holder="The Chromium Authors"
    ),
    # Never compiled into what ships: these must not appear.
    "Source/WebCore/tests/T.cpp": BSD.format(year=2001, holder="Test Holder"),
    "Source/ThirdParty/ANGLE/third_party/jdk/J.java": BSD.format(year=2002, holder="JDK Holder"),
    "Source/bmalloc/mimalloc/M.c": BSD.format(year=2003, holder="Mimalloc Holder"),
    "Tools/MiniBrowser/D.c": BSD.format(year=2004, holder="Tools Holder"),
}


def _tree(root: Path) -> Path:
    for rel, text in TREE.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_one_bsd_text_carries_every_holder_and_keeps_its_conditions(tmp_path: Path) -> None:
    out = tmp_path / "notices.txt"
    assert notices.main(["--dir", str(_tree(tmp_path / "src")), str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    bsd = next(part for part in text.split("=" * 78) if "Redistribution and use" in part)
    assert "Copyright (C) 2014 Apple Inc. All rights reserved." in bsd
    assert "Copyright (C) 2012 Google Inc." in bsd
    assert "Copyright (C) 2019 The Chromium Authors" in bsd
    # The conditions mention "copyright" too, but they are licence text, not holder lines.
    assert "2. Redistributions in binary form must reproduce the above copyright" in bsd
    assert text.count("Redistribution and use in source and binary forms") == 1
    assert "Copyright (C) 2009 Igalia S.L." in text and "GNU Library General Public" in text
    assert "Mozilla Public" in text
    for holder in ("Test Holder", "JDK Holder", "Mimalloc Holder", "Tools Holder"):
        assert holder not in text


def test_reads_the_tarball_like_the_tree(tmp_path: Path) -> None:
    tarball = tmp_path / "webkitgtk-0.0.1.tar.xz"
    with tarfile.open(tarball, "w:xz") as archive:
        for rel, text in TREE.items():
            data = text.encode()
            info = tarfile.TarInfo(f"webkitgtk-0.0.1/{rel}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    from_tar, from_dir = tmp_path / "a.txt", tmp_path / "b.txt"
    assert notices.main([str(tarball), str(from_tar)]) == 0
    assert notices.main(["--dir", str(_tree(tmp_path / "src")), str(from_dir)]) == 0
    body = lambda path: path.read_text(encoding="utf-8").split("\n", 1)[1]  # noqa: E731
    assert body(from_tar) == body(from_dir)


def test_refuses_a_tree_without_notices(tmp_path: Path) -> None:
    (tmp_path / "Source").mkdir()
    (tmp_path / "Source/x.c").write_text("int x;\n", encoding="utf-8")
    assert notices.main(["--dir", str(tmp_path), str(tmp_path / "out.txt")]) == 1
