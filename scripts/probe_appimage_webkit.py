#!/usr/bin/env python3
"""Start an extracted AppImage under Xvfb and record how its WebKitGTK runs.

Answers three questions with the running app, not with its files:

1. Which WebKitGTK runs: the executable of each WebKitWebProcess and WebKitNetworkProcess the
   app starts, and the libwebkit2gtk/libjavascriptcoregtk file mapped into the app and its web
   process (with the GNU build-id when readelf is there). With ``--require-appdir`` every one of
   them must come from inside the AppImage.
2. Whether WebKit's bubblewrap sandbox is active: a sandboxed web process runs in user, mount and
   PID namespaces of its own under ``bwrap`` with a seccomp filter. The report gives the
   namespaces it shares with the app, its seccomp mode and its parent chain.
3. Whether a dropped ``javascript:`` URI runs in the app's page (CVE-2026-146739, fixed in
   WebKitGTK 2.54.4). A small GTK 3 window offers the URI as a drag source; xdotool drags it onto
   the LocalSR window. The script, if it runs, requests http://127.0.0.1:PORT/javascript-ran
   (``media-src`` is the one CSP directive that allows the loopback address) and sets
   ``document.title``. Two controls: the same drag onto a GTK drop target in the helper window
   (proves the drag itself works under Xvfb), and a dropped http://127.0.0.1:PORT/ link (shows
   whether a drop navigates the web view at all). With ``--fail-on-javascript`` a run script
   fails the probe.

Needs Xvfb, xdotool, ImageMagick's import, and /usr/bin/python3 with PyGObject and GTK 3
(python3-gi, gir1.2-gtk-3.0). The network stays on: the listener is on the loopback address.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

DISPLAY = ":96"
WINDOW_TITLE = "^LocalSR$"
HELPER_TITLE = "localsr-drag-probe"
NAMESPACES = ("user", "mnt", "pid", "net", "ipc")

# The drag source and the control drop target, in one GTK 3 window at the screen's top left.
HELPER = r"""
import sys
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk

payload = sys.argv[1]
title = sys.argv[2]
offered = sys.argv[3]
targets = [
    Gtk.TargetEntry.new("text/uri-list", 0, 0),
    Gtk.TargetEntry.new("_NETSCAPE_URL", 0, 1),
    Gtk.TargetEntry.new("text/x-moz-url", 0, 2),
    Gtk.TargetEntry.new("text/plain", 0, 3),
]
if offered == "url-only":
    # As a browser's link drag can look to a page that ignores text/uri-list.
    targets = targets[1:3]

def get(widget, context, data, info, time):
    if info == 0:
        data.set_uris([payload])
    elif info == 2:
        data.set(data.get_target(), 16, (payload + "\n" + payload).encode("utf-16-le"))
    else:
        data.set_text(payload, -1)

def received(widget, context, x, y, data, info, time):
    print("control-received " + (data.get_text() or " ".join(data.get_uris() or [])), flush=True)

window = Gtk.Window(title=title)
window.move(0, 0)
window.set_default_size(300, 120)
box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
source = Gtk.Button(label="drag me")
source.set_size_request(150, 120)
source.drag_source_set(Gdk.ModifierType.BUTTON1_MASK, targets, Gdk.DragAction.COPY | Gdk.DragAction.LINK)
source.connect("drag-data-get", get)
target = Gtk.Label(label="drop here")
target.set_size_request(150, 120)
target.drag_dest_set(Gtk.DestDefaults.ALL, targets, Gdk.DragAction.COPY | Gdk.DragAction.LINK)
target.connect("drag-data-received", received)
box.pack_start(source, True, True, 0)
box.pack_start(target, True, True, 0)
window.add(box)
window.connect("destroy", Gtk.main_quit)
window.show_all()
print("helper-ready", flush=True)
Gtk.main()
"""


class Hits(http.server.BaseHTTPRequestHandler):
    seen: list[str] = []

    def do_GET(self) -> None:  # noqa: N802 (http.server's name)
        Hits.seen.append(self.path)
        body = b"<!doctype html><title>probe</title><p>probe"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return


def xdotool(env: dict[str, str], *args: str) -> str:
    return subprocess.run(
        ["xdotool", *args], capture_output=True, text=True, env=env, timeout=20, check=False
    ).stdout.strip()


def window_ids(env: dict[str, str], title: str) -> list[str]:
    return xdotool(env, "search", "--onlyvisible", "--name", title).split()


def geometry(env: dict[str, str], window: str) -> tuple[int, int, int, int]:
    values = dict(
        line.split("=", 1)
        for line in xdotool(env, "getwindowgeometry", "--shell", window).splitlines()
        if "=" in line
    )
    return int(values["X"]), int(values["Y"]), int(values["WIDTH"]), int(values["HEIGHT"])


def drag(env: dict[str, str], start: tuple[int, int], end: tuple[int, int]) -> None:
    """Press on ``start``, move past GTK's drag threshold, glide to ``end`` and release."""
    xdotool(env, "mousemove", "--sync", str(start[0]), str(start[1]))
    time.sleep(0.3)
    xdotool(env, "mousedown", "1")
    for step in range(1, 6):
        xdotool(env, "mousemove", str(start[0] + 4 * step), str(start[1] + 2 * step))
        time.sleep(0.05)
    steps = 20
    for step in range(1, steps + 1):
        x = start[0] + (end[0] - start[0]) * step // steps
        y = start[1] + (end[1] - start[1]) * step // steps
        xdotool(env, "mousemove", str(x), str(y))
        time.sleep(0.05)
    time.sleep(0.8)
    xdotool(env, "mouseup", "1")
    time.sleep(3)


def children(pid: int) -> list[int]:
    found: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        # The command name is in parentheses and may contain spaces.
        fields = stat.rsplit(")", 1)[1].split()
        if int(fields[1]) == pid:
            found.append(int(entry.name))
    return found


def descendants(pid: int) -> list[int]:
    result, queue = [], [pid]
    while queue:
        current = queue.pop()
        for child in children(current):
            result.append(child)
            queue.append(child)
    return result


def exe(pid: int) -> str | None:
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return None


def comm(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return "?"


def parent(pid: int) -> int | None:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return None


def namespaces(pid: int) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for name in NAMESPACES:
        try:
            result[name] = os.readlink(f"/proc/{pid}/ns/{name}")
        except OSError:
            result[name] = None
    return result


def seccomp(pid: int) -> str | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("Seccomp:"):
                return {"0": "off", "1": "strict", "2": "filter"}.get(line.split()[1], line)
    except OSError:
        pass
    return None


def webkit_libraries(pid: int) -> list[str]:
    try:
        maps = Path(f"/proc/{pid}/maps").read_text()
    except OSError:
        return []
    paths = {
        parts[5]
        for parts in (line.split() for line in maps.splitlines())
        if len(parts) >= 6
        and Path(parts[5]).name.startswith(("libwebkit2gtk-4.1", "libjavascriptcoregtk-4.1"))
    }
    return sorted(paths)


def build_id(path: str) -> str | None:
    if not shutil.which("readelf") or not Path(path).is_file():
        return None
    notes = subprocess.run(
        ["readelf", "-n", path], capture_output=True, text=True, check=False
    ).stdout
    for line in notes.splitlines():
        if "Build ID:" in line:
            return line.split("Build ID:", 1)[1].strip()
    return None


def describe(pid: int, app_pid: int) -> dict[str, object]:
    chain, current = [], parent(pid)
    while current and current not in (0, 1) and len(chain) < 12:
        chain.append(comm(current))
        if current == app_pid:
            break
        current = parent(current)
    own, apps = namespaces(pid), namespaces(app_pid)
    libraries = webkit_libraries(pid)
    return {
        "pid": pid,
        "name": comm(pid),
        "exe": exe(pid),
        "parents": chain,
        "shares_namespaces_with_app": [
            name for name in NAMESPACES if own[name] and own[name] == apps[name]
        ],
        "seccomp": seccomp(pid),
        "webkit_libraries": [{"path": path, "build_id": build_id(path)} for path in libraries],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--appdir", type=Path, required=True, help="the extracted AppImage (squashfs-root)"
    )
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path, help="directory for window screenshots")
    parser.add_argument("--timeout", type=float, default=60, help="seconds to wait for the window")
    parser.add_argument(
        "--require-appdir", action="store_true", help="fail unless WebKitGTK runs from the AppDir"
    )
    parser.add_argument(
        "--fail-on-javascript", action="store_true", help="fail when a dropped javascript: URI ran"
    )
    args = parser.parse_args()
    for tool in ("Xvfb", "xdotool"):
        if not shutil.which(tool):
            parser.error(f"{tool} is missing")
    root = args.appdir.resolve()
    if not (root / "AppRun").is_file():
        parser.error(f"no AppRun in {root}")
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hits)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    env = {**os.environ, "DISPLAY": DISPLAY}
    xvfb = subprocess.Popen(
        ["Xvfb", DISPLAY, "-screen", "0", "1600x1000x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    report: dict[str, object] = {"listener": f"http://127.0.0.1:{port}/"}
    problems: list[str] = []
    app = helper = None
    with tempfile.TemporaryDirectory(prefix="localsr-webkit-probe-") as temporary:
        home = Path(temporary) / "home"
        home.mkdir()
        try:
            for _ in range(50):
                if Path(f"/tmp/.X11-unix/X{DISPLAY[1:]}").exists():
                    break
                time.sleep(0.2)
            else:
                raise SystemExit("Xvfb did not start")
            app_env = {
                "HOME": str(home),
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "LANG": "C.UTF-8",
                "DISPLAY": DISPLAY,
                "APPDIR": str(root),
                "XDG_RUNTIME_DIR": temporary,
                "WEBKIT_DISABLE_COMPOSITING_MODE": "1",
            }
            app_log = open(Path(temporary) / "app.log", "w", encoding="utf-8")  # noqa: SIM115
            app = subprocess.Popen(
                [str(root / "AppRun")], env=app_env, stdout=app_log, stderr=subprocess.STDOUT
            )
            started = time.monotonic()
            windows: list[str] = []
            while time.monotonic() - started < args.timeout and app.poll() is None:
                windows = window_ids(env, WINDOW_TITLE)
                if windows:
                    break
                time.sleep(1)
            report["seconds_to_window"] = round(time.monotonic() - started, 1) if windows else None
            if not windows:
                problems.append("no LocalSR window")
                raise RuntimeError("no window")
            time.sleep(8)  # let the page and its web process settle

            # 1 and 2: the processes. The host is the app's descendant whose exe is in the AppDir's usr/bin.
            tree = [app.pid, *descendants(app.pid)]
            hosts = [pid for pid in tree if (exe(pid) or "").startswith(str(root / "usr" / "bin"))]
            host = hosts[0] if hosts else app.pid
            report["host"] = describe(host, app.pid)
            report["environment_sandbox_switches"] = {
                key: value
                for key, value in (
                    item.split("=", 1)
                    for item in Path(f"/proc/{host}/environ")
                    .read_bytes()
                    .decode(errors="replace")
                    .split("\0")
                    if "=" in item
                )
                if key.startswith("WEBKIT_") or key in ("APPDIR", "LD_LIBRARY_PATH")
            }
            processes = [
                describe(pid, host)
                for pid in tree
                if comm(pid).startswith(("WebKitWebProces", "WebKitNetworkPr"))
            ]
            report["webkit_processes"] = processes
            web = [p for p in processes if str(p["name"]).startswith("WebKitWebProces")]
            if not web:
                problems.append("no WebKitWebProcess under the app")
            sandboxed = [
                p
                for p in web
                if p["seccomp"] == "filter"
                and not {"user", "mnt", "pid"} & set(p["shares_namespaces_with_app"])
            ]
            report["sandbox_active"] = bool(web) and len(sandboxed) == len(web)
            if args.require_appdir:
                host_libraries = [lib["path"] for lib in report["host"]["webkit_libraries"]]
                if not host_libraries:
                    problems.append("the host maps no libwebkit2gtk")
                checked = [("host", path) for path in host_libraries]
                for process in processes:
                    checked.append((process["name"], process["exe"]))
                    checked += [
                        (process["name"], lib["path"]) for lib in process["webkit_libraries"]
                    ]
                outside = [
                    f"{name}: {path}"
                    for name, path in checked
                    if not str(path).startswith(str(root))
                ]
                if outside:
                    problems.append(f"WebKitGTK files outside the AppDir run: {outside}")

            # 3: the drops.
            def run_drop(
                name: str, payload: str, onto_control: bool, offered: str = "all"
            ) -> dict[str, object]:
                nonlocal helper
                before = list(Hits.seen)
                helper = subprocess.Popen(
                    ["/usr/bin/python3", "-c", HELPER, payload, HELPER_TITLE, offered],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                helper_windows: list[str] = []
                for _ in range(40):
                    helper_windows = window_ids(env, HELPER_TITLE)
                    if helper_windows:
                        break
                    time.sleep(0.25)
                if not helper_windows:
                    helper.kill()
                    output = helper.communicate()[0]
                    helper = None
                    return {
                        "name": name,
                        "error": f"the drag helper showed no window: {output[-2000:]}",
                    }
                time.sleep(1)
                hx, hy, hw, hh = geometry(env, helper_windows[0])
                start = (hx + hw // 4, hy + hh // 2)
                if onto_control:
                    end = (hx + 3 * hw // 4, hy + hh // 2)
                else:
                    target = window_ids(env, WINDOW_TITLE)
                    if not target:
                        helper.kill()
                        helper.communicate()
                        helper = None
                        return {"name": name, "error": "the LocalSR window is gone"}
                    lx, ly, lw, lh = geometry(env, target[0])
                    end = (lx + lw // 2, ly + lh // 2)
                drag(env, start, end)
                helper.terminate()
                try:
                    output = helper.communicate(timeout=10)[0]
                except subprocess.TimeoutExpired:
                    helper.kill()
                    output = helper.communicate()[0]
                helper = None
                result: dict[str, object] = {
                    "name": name,
                    "payload": payload,
                    "from": list(start),
                    "to": list(end),
                    "requests": [path for path in Hits.seen if path not in before],
                    "control_received": [
                        line.split(" ", 1)[1]
                        for line in output.splitlines()
                        if line.startswith("control-received ")
                    ],
                    "app_running": app.poll() is None,
                    "app_window_titles": [
                        xdotool(env, "getwindowname", w) for w in window_ids(env, WINDOW_TITLE)
                    ],
                }
                if args.screenshots and shutil.which("import"):
                    windows_now = window_ids(env, WINDOW_TITLE)
                    if windows_now:
                        subprocess.run(
                            [
                                "import",
                                "-window",
                                windows_now[0],
                                str(args.screenshots / f"{name}.png"),
                            ],
                            env=env,
                            capture_output=True,
                            timeout=30,
                            check=False,
                        )
                return result

            script = (
                "javascript:(function(){var v=document.createElement('video');"
                f"v.src='http://127.0.0.1:{port}/javascript-ran';document.body.appendChild(v);v.load();"
                "document.title='javascript-ran';})()"
            )
            link = f"http://127.0.0.1:{port}/dropped-link"
            # The javascript: drops come first: a link drop that navigates leaves the app's page.
            drops = [
                run_drop("control-gtk-target", f"http://127.0.0.1:{port}/control", True),
                run_drop("javascript-uri", script, False),
                run_drop("javascript-uri-url-targets-only", script, False, "url-only"),
                run_drop("http-link", link, False),
                run_drop("http-link-url-targets-only", link + "-url-only", False, "url-only"),
            ]
            report["drops"] = drops
            control = drops[0]
            report["drag_harness_works"] = bool(control.get("control_received"))
            if not report["drag_harness_works"]:
                problems.append(
                    "the control drop onto the GTK target received nothing: the drag harness proves nothing"
                )
            seen_after_javascript = [
                str(text)
                for drop in drops[1:3]
                for text in [*drop.get("requests", []), *drop.get("app_window_titles", [])]
            ]
            ran = any("javascript-ran" in text for text in seen_after_javascript)
            report["javascript_drop_ran"] = ran
            report["link_drop_navigated"] = any(
                "dropped-link" in str(path)
                for drop in drops[3:]
                for path in drop.get("requests", [])
            )
            if ran and args.fail_on_javascript:
                problems.append("a dropped javascript: URI ran in the app's page")
        except RuntimeError:
            pass
        finally:
            if helper is not None:
                helper.kill()
            if app is not None:
                for pid in reversed(descendants(app.pid)):
                    try:
                        os.kill(pid, 9)
                    except OSError:
                        pass
                app.kill()
                app.wait(timeout=30)
            xvfb.terminate()
            xvfb.wait(timeout=10)
            server.shutdown()
            log = Path(temporary) / "app.log"
            if log.is_file():
                report["app_log_tail"] = log.read_text(encoding="utf-8", errors="replace")[-4000:]
    report["problems"] = problems
    report["passed"] = not problems
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "app_log_tail"}, indent=2))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
