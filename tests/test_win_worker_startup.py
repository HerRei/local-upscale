"""Windows loader error-mode suppression (#305) and long-path hardening (#315)."""

from __future__ import annotations

import ast
import ctypes
import xml.etree.ElementTree as ET
from pathlib import Path

from localsr.worker import host_runtime

ROOT = Path(__file__).resolve().parents[1]
SMI_2016 = "{http://schemas.microsoft.com/SMI/2016/WindowsSettings}longPathAware"
EXPECTED_BITS = 0x0001 | 0x8000


class FakeKernel32:
    def __init__(
        self,
        *,
        initial_mode: int = 0,
        initial_thread_mode: int = 0,
        with_thread_mode: bool = True,
        short_paths: dict[str, str] | None = None,
    ) -> None:
        self.mode = initial_mode
        self.thread_mode = initial_thread_mode
        self.set_error_mode_calls: list[int] = []
        self.thread_error_mode_calls: list[int] = []
        self.short_paths = short_paths or {}
        if with_thread_mode:
            self.SetThreadErrorMode = self._set_thread_error_mode

    def SetErrorMode(self, mode: int) -> int:
        previous = self.mode
        self.mode = mode
        self.set_error_mode_calls.append(mode)
        return previous

    def _set_thread_error_mode(self, mode: int, old_mode: object) -> int:
        previous = self.thread_mode
        self.thread_mode = mode
        self.thread_error_mode_calls.append(mode)
        if old_mode is not None and hasattr(old_mode, "_obj"):
            old_mode._obj.value = previous
        return 1

    def GetShortPathNameW(
        self, long_path: str, buffer: ctypes.Array[ctypes.c_wchar] | None, size: int
    ) -> int:
        if long_path not in self.short_paths:
            return 0
        short = self.short_paths[long_path]
        needed = len(short) + 1
        if buffer is None or size < needed:
            return needed
        buffer.value = short
        return len(short)


def test_non_windows_platforms_leave_loader_and_path_untouched() -> None:
    fake = FakeKernel32(initial_mode=0x0002)
    long_unshortenable = "C:\\" + ("a" * 280)
    env = {"PATH": f"/usr/bin;{long_unshortenable}"}
    for platform in ("darwin", "linux"):
        host_runtime.configure_windows_loader(
            platform=platform,
            kernel32=fake,
            env=env,
            long_paths_enabled=False,
        )
    assert fake.set_error_mode_calls == []
    assert fake.thread_error_mode_calls == []
    assert env["PATH"] == f"/usr/bin;{long_unshortenable}"


def test_windows_loader_preserves_existing_error_mode_flags() -> None:
    # SEM_NOGPFAULTERRORBOX (0x0002) set by the parent or runtime must survive on both process and thread.
    fake = FakeKernel32(initial_mode=0x0002, initial_thread_mode=0x0002, with_thread_mode=True)
    env = {"PATH": r"C:\Windows\System32;C:\Windows"}
    host_runtime.configure_windows_loader(
        platform="win32",
        kernel32=fake,
        env=env,
        long_paths_enabled=False,
    )
    assert fake.set_error_mode_calls == [EXPECTED_BITS, 0x0002 | EXPECTED_BITS]
    assert fake.mode == (0x0002 | EXPECTED_BITS)
    assert fake.thread_error_mode_calls == [EXPECTED_BITS, 0x0002 | EXPECTED_BITS]
    assert fake.thread_mode == (0x0002 | EXPECTED_BITS)

    clean_thread = FakeKernel32(initial_mode=0, initial_thread_mode=0, with_thread_mode=True)
    host_runtime.configure_windows_loader(
        platform="win32",
        kernel32=clean_thread,
        env=env,
        long_paths_enabled=False,
    )
    assert clean_thread.thread_error_mode_calls == [EXPECTED_BITS]
    assert clean_thread.thread_mode == EXPECTED_BITS

    without_thread_api = FakeKernel32(initial_mode=0, with_thread_mode=False)
    host_runtime.configure_windows_loader(
        platform="win32",
        kernel32=without_thread_api,
        env=env,
        long_paths_enabled=False,
    )
    assert without_thread_api.mode == EXPECTED_BITS


def test_windows_loader_shortens_or_drops_oversized_path_entries() -> None:
    normal_a = r"C:\Windows\System32"
    normal_b = r'"C:\Program Files\LocalSR"'
    borderline_shortenable = "C:\\" + ("s" * 245)  # 248 chars
    deep_shortenable = "C:\\" + ("d" * 270)  # 273 chars
    quoted_shortenable = f'"{deep_shortenable}\\bin"'
    borderline_unshortenable = "C:\\" + ("m" * 250)  # 253 chars (< 260, kept)
    broken_over_max = "C:\\" + ("x" * 265)  # 268 chars (>= 260, not shortenable)
    unchanged_8dot3_disabled = "C:\\" + ("z" * 265)  # GetShortPathNameW echoes long path

    fake = FakeKernel32(
        short_paths={
            borderline_shortenable: r"C:\SHORT2~1",
            deep_shortenable: r"C:\DEEPSH~1",
            f"{deep_shortenable}\\bin": r"C:\DEEPSH~1\bin",
            unchanged_8dot3_disabled: unchanged_8dot3_disabled,
        }
    )
    original = ";".join(
        [
            normal_a,
            borderline_shortenable,
            quoted_shortenable,
            borderline_unshortenable,
            broken_over_max,
            unchanged_8dot3_disabled,
            normal_b,
        ]
    )
    env = {"Path": original}
    host_runtime.configure_windows_loader(
        platform="win32",
        kernel32=fake,
        env=env,
        long_paths_enabled=False,
    )
    assert env["Path"].split(";") == [
        normal_a,
        r"C:\SHORT2~1",
        r"C:\DEEPSH~1\bin",
        borderline_unshortenable,
        normal_b,
    ]

    # When Windows Long Paths are active for this process, unshortenable >= 260 entries stay.
    env_long = {"PATH": ";".join([normal_a, broken_over_max, normal_b])}
    host_runtime.configure_windows_loader(
        platform="win32",
        kernel32=fake,
        env=env_long,
        long_paths_enabled=True,
    )
    assert env_long["PATH"].split(";") == [normal_a, broken_over_max, normal_b]


def test_worker_entrypoint_configures_windows_loader_before_cli_import() -> None:
    source = (ROOT / "packaging" / "worker_entrypoint.py").read_text(encoding="utf-8")
    assert source.index("configure_windows_loader()") < source.index("localsr.worker.cli")


def test_windows_manifests_and_host_declare_long_paths_and_error_mode() -> None:
    for rel in (
        "desktop/src-tauri/windows-app-manifest.xml",
        "packaging/windows/worker-manifest.xml",
    ):
        manifest_path = ROOT / rel
        assert manifest_path.is_file(), f"missing {rel}"
        root = ET.fromstring(manifest_path.read_text(encoding="utf-8"))
        long_path_nodes = root.findall(f".//{SMI_2016}")
        assert len(long_path_nodes) == 1, rel
        assert (long_path_nodes[0].text or "").strip().lower() == "true", rel

    spec_tree = ast.parse((ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8"))
    exe_call = next(
        node
        for node in ast.walk(spec_tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "EXE"
    )
    manifest_kw = next((kw for kw in exe_call.keywords if kw.arg == "manifest"), None)
    assert manifest_kw is not None, "EXE(...) in tauri_worker.spec must pass manifest="
    unparsed = ast.unparse(manifest_kw.value)
    assert "worker-manifest.xml" in unparsed and "win32" in unparsed

    main_rs = (ROOT / "desktop" / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
    assert "#[cfg(windows)]" in main_rs
    assert "SetErrorMode" in main_rs
    assert "0x0001" in main_rs and "0x8000" in main_rs
