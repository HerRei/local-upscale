import copy
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from leaderboard_support.helpers import FIXTURE_PATH, V31_SAMPLE

ROOT = Path(__file__).resolve().parents[1]
SERVER_SCRIPT = ROOT / "packaging/hosting/leaderboard/localsr_leaderboard.py"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http(url: str, body: dict | None = None) -> tuple[int, bytes, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"User-Agent": "LocalSR/0.8.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as err:
        return err.code, err.read(), dict(err.headers)


def _wait_ready(proc: subprocess.Popen, base: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stderr = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"leaderboard server exited early ({proc.returncode}): {stderr}")
        try:
            status, _, _ = _http(f"{base}/healthz")
            if status == 200:
                return
        except (OSError, urllib.error.URLError) as err:
            last_err = err
        time.sleep(0.05)
    raise TimeoutError(f"leaderboard server did not become ready at {base}: {last_err}")


def test_leaderboard_v4_local_e2e(tmp_path):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    db_path = tmp_path / "lb.db"

    proc = subprocess.Popen(
        [
            sys.executable,
            str(SERVER_SCRIPT),
            "serve",
            "--db",
            str(db_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_ready(proc, base)

        # POST the v4 fixture -> 2xx with all fields the desktop host reads.
        status, raw, _ = _http(f"{base}/v1/submissions", fixture)
        assert 200 <= status < 300, (status, raw)
        reply = json.loads(raw)
        assert reply["rank"] == 1
        assert reply["total_entries"] == 1
        assert reply["percentile"] is None
        assert reply["leaderboard_url"].startswith("https://")
        assert isinstance(reply["entries"], list) and len(reply["entries"]) == 1
        assert isinstance(reply["message"], str) and reply["message"]

        # GET /v1/leaderboard contains the submitted group with matching v4 scores.
        status, raw, _ = _http(f"{base}/v1/leaderboard")
        assert status == 200
        board = json.loads(raw)
        assert board["total_entries"] == 1
        assert board["total_runs"] == 1
        entry = board["entries"][0]
        assert entry["benchmark_version"] == "localsr-benchmark-v4"
        assert entry["scores"] == fixture["scores"]
        assert entry["hardware"]["cpu"]["name"] == "Apple M1 Pro"

        # GET / renders the Benchmark v4 page.
        status, raw, _ = _http(f"{base}/")
        assert status == 200
        page = raw.decode("utf-8")
        assert "Benchmark v4" in page
        assert "0.3582" in page
        assert "Model speeds include" not in page

        # POST a v3.1 body -> 422.
        status, _, _ = _http(f"{base}/v1/submissions", copy.deepcopy(V31_SAMPLE))
        assert status == 422

        # POST two tampered v4 bodies -> 422.
        tampered_score = copy.deepcopy(fixture)
        tampered_score["scores"]["overall"] += 2
        status, _, _ = _http(f"{base}/v1/submissions", tampered_score)
        assert status == 422

        tampered_thermal = copy.deepcopy(fixture)
        tampered_thermal["integrity"]["thermal_state"] = "mixed"
        status, _, _ = _http(f"{base}/v1/submissions", tampered_thermal)
        assert status == 422

        # None of the rejected submissions were stored.
        status, raw, _ = _http(f"{base}/v1/leaderboard")
        assert status == 200
        assert json.loads(raw)["total_runs"] == 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
