import copy
import json
import re
import socket
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from leaderboard_support import helpers as _helpers
from leaderboard_support.helpers import SAMPLE, call, lb, make

# The shared fixtures, registered for this module.
sample = _helpers.sample
served = _helpers.served

# ------------------------------------------------------------ schema accept/reject


def test_round_trip_of_the_apps_submission_is_accepted(sample):
    assert lb.validate(sample)["scores"]["overall"] == 1058


def test_sample_is_consistent_with_the_clients_formulas(sample):
    for w in sample["workloads"]:
        assert w["score"] == lb.task_score(w["preset"], w["seconds_per_input_mp"])
    assert lb._bucket_score(sample["workloads"])[0] == 1058
    assert (
        lb.group_key(sample) == "apple m1 pro|apple m1 pro|apple neural engine|16|u|macos|standard"
    )


def test_calibrated_version_accepts_its_own_scores_and_schema_two(sample):
    sample["schema_version"] = 2
    sample["benchmark_version"] = "localsr-benchmark-v3.1"
    sample["model_speeds"] = []
    refs = {"quick": 0.3591, "best": 6.3049, "cleanup": 0.047743}
    for row in sample["workloads"]:
        row["score"] = round(1000 * refs[row["preset"]] / row["seconds_per_input_mp"])
    for bucket in ("cpu", "gpu", "npu"):
        sample["scores"][bucket] = lb._bucket_score(sample["workloads"], bucket)[0]
    sample["scores"]["overall"] = lb._bucket_score(sample["workloads"])[0]
    assert lb.validate(sample)["model_speeds"] == []
    assert lb.group_key(sample) != lb.group_key(SAMPLE)


def test_server_page_uses_the_same_fixed_reference_sentence_as_the_app():
    app = Path("desktop/src/BenchmarkPanel.svelte").read_text()
    en = json.loads(Path("desktop/src/locales/en.json").read_text())
    score_help = (
        en["benchmark.scoreHelp"].replace("{{ref}}", "1,000").replace("{{double}}", "2,000")
    )
    text = "1,000 is a fixed reference score. A score of 2,000 means twice the speed on this test."
    assert "benchmark.scoreHelp" in app
    assert text in score_help
    assert text in lb.render_page([])
    assert "Apple M1 Pro" not in lb.render_page([])


def mutate(path, value):
    s = copy.deepcopy(SAMPLE)
    cur = s
    for p in path[:-1]:
        cur = cur[p]
    cur[path[-1]] = value
    return s


def npu_score_without_npu_work():
    """Consistent in every other way: the NPU workload is gone, its bucket score is kept."""
    s = copy.deepcopy(SAMPLE)
    s["workloads"] = [w for w in s["workloads"] if w["device_type"] != "coreml"]
    s["scores"]["overall"] = lb._bucket_score(s["workloads"])[0]
    lb.validate({**s, "scores": {**s["scores"], "npu": None}})  # valid without the NPU score
    return s


def cpu_named(name):
    """The sample with this CPU name, the hardware label kept consistent with it."""
    s = mutate(["hardware", "cpu", "name"], name)
    s["hardware_combo"] = name
    return s


BAD = {
    "bucket score without a workload in it": npu_score_without_npu_work,
    "unknown top-level field": lambda: {**SAMPLE, "user_id": "x"},
    "domain as a model id": lambda: mutate(["workloads", 0, "model_id"], "cheap-pills.example.com"),
    "address as a model id": lambda: mutate(["workloads", 0, "model_id"], "10.0.0.1:8080"),
    "unknown nested field": lambda: mutate(["hardware", "cpu", "serial"], "x"),
    "missing field": lambda: {k: v for k, v in SAMPLE.items() if k != "integrity"},
    "schema 2": lambda: mutate(["schema_version"], 2),
    "schema true": lambda: mutate(["schema_version"], True),
    "not an object": lambda: [SAMPLE],
    "string score": lambda: mutate(["scores", "overall"], "1058"),
    "nan score": lambda: mutate(["scores", "overall"], float("nan")),
    "inf seconds": lambda: mutate(["workloads", 0, "seconds_per_input_mp"], float("inf")),
    "negative ram": lambda: mutate(["hardware", "ram_gb"], -1),
    "huge ram": lambda: mutate(["hardware", "ram_gb"], 10**6),
    "bool as number": lambda: mutate(["hardware", "ram_gb"], True),
    "bad app version": lambda: mutate(["app_version"], "0.8"),
    "app version with text": lambda: mutate(["app_version"], "0.8.0 alice"),
    "bad benchmark version": lambda: mutate(["benchmark_version"], "localsr-benchmark-v2.1"),
    "unknown os": lambda: mutate(["hardware", "os"], "Plan9"),
    "unknown tier": lambda: mutate(["suite_tier"], "cpu_only"),
    "tier mismatch": lambda: mutate(["suite_tier"], "quick"),
    "unstable": lambda: mutate(["integrity", "stable"], False),
    "throttled": lambda: mutate(["integrity", "thermal_state"], "serious"),
    "cv too high": lambda: mutate(["workloads", 0, "cv_percent"], 12.0),
    "psnr below gate": lambda: mutate(["workloads", 0, "psnr_db"], 20.0),
    "score vs seconds": lambda: mutate(["workloads", 0, "score"], 5000),
    "overall inflated": lambda: mutate(["scores", "overall"], 9000),
    "gpu score without gpu": lambda: {**mutate(["hardware", "gpu"], None)},
    "bucket score dropped": lambda: mutate(["scores", "npu"], None),
    "empty workloads": lambda: mutate(["workloads"], []),
    "too many workloads": lambda: mutate(["workloads"], SAMPLE["workloads"] * 7),
    "unknown preset": lambda: mutate(["workloads", 0, "preset"], "magic"),
    "preset as object": lambda: mutate(["workloads", 0, "preset"], {}),
    "preset as list": lambda: mutate(["workloads", 0, "preset"], ["quick"]),
    "os as list": lambda: mutate(["hardware", "os"], ["macOS"]),
    "tier as object": lambda: mutate(["suite_tier"], {"standard": 1}),
    "device type as list": lambda: mutate(["workloads", 0, "device_type"], ["cpu"]),
    "markup in cpu name": lambda: mutate(["hardware", "cpu", "name"], "<script>alert(1)</script>"),
    "email in gpu name": lambda: mutate(["hardware", "gpu", "name"], "alice@example.com gpu"),
    "path in npu name": lambda: mutate(["hardware", "npu", "name"], "C:\\Users\\alice\\npu"),
    "bare domain in cpu name": lambda: cpu_named("www.cheap-pills.example"),
    "domain in gpu name": lambda: mutate(
        ["hardware", "gpu", "name"], "Buy at shop.example.com now"
    ),
    "short domain in npu name": lambda: mutate(["hardware", "npu", "name"], "visit evil.io"),
    "ipv4 in cpu name": lambda: cpu_named("Apple M1 Pro 192.168.1.20"),
    "ipv4 with port": lambda: mutate(["hardware", "gpu", "name"], "GPU 10.0.0.7:8080"),
    "ipv6 in gpu name": lambda: mutate(["hardware", "gpu", "name"], "GPU 2001:db8::1"),
    "ipv6 in brackets": lambda: mutate(["hardware", "npu", "name"], "NPU [fe80::1%eth0]"),
    "control chars": lambda: mutate(["hardware", "cpu", "name"], "Apple\x00M1 Pro"),
    "long name": lambda: mutate(["hardware", "cpu", "name"], "A" * 81),
    "combo without cpu": lambda: mutate(["hardware_combo"], "Some other machine"),
    "seconds too small": lambda: mutate(["workloads", 0, "seconds_per_input_mp"], 0.0001),
    "fractional cores": lambda: mutate(["hardware", "cpu", "physical_cores"], 4.5),
    "logical below physical": lambda: mutate(["hardware", "cpu", "logical_cores"], 2),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_rejects(name):
    with pytest.raises(lb.Invalid):
        lb.validate(BAD[name]())


def test_accepts_null_psnr_for_a_gpu_workload_with_identical_output(sample):
    sample["workloads"][1]["psnr_db"] = None
    lb.validate(sample)


# ------------------------------------------------------------------ HTTP: submit


def post(base, body=None, **kw):
    return call(base + "/v1/submissions", body, **kw)


def test_post_answers_with_the_fields_the_host_reads(served, sample):
    _, base = served
    status, body, _ = post(base, sample)
    assert status == 200
    r = json.loads(body)
    assert r["rank"] == 1 and r["total_entries"] == 1 and r["percentile"] is None
    assert r["leaderboard_url"].startswith("https://")
    assert isinstance(r["entries"], list) and len(r["entries"]) == 1
    assert isinstance(r["message"], str)


def test_post_to_the_get_url_works_because_the_app_uses_one_url_for_both(served, sample):
    _, base = served
    assert call(base + "/v1/leaderboard", sample)[0] == 200


def test_non_json_oversize_and_wrong_path(served, sample):
    _, base = served
    assert post(base, raw=b"x", headers={"Content-Type": "text/plain"})[0] == 415
    assert post(base, raw=b"{not json")[0] == 422
    assert post(base, raw=b"x" * (lb.MAX_BODY + 1))[0] == 413
    assert call(base + "/v1/other", sample)[0] == 404
    assert call(base + "/v1/submissions", method="PUT", raw=b"{}")[0] == 405


def test_invalid_submission_is_422_and_not_stored(served, sample):
    app, base = served
    sample["scores"]["overall"] = 9999
    assert post(base, sample)[0] == 422
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


def test_rate_limit_per_client_is_in_memory_and_keyed_on_forwarded_address(served):
    app, base = served
    codes = [
        post(base, make(f"CPU {i}", 1 + i / 10), headers={"X-Forwarded-For": "203.0.113.5"})[0]
        for i in range(5)
    ]
    assert codes == [200, 200, 200, 429, 429]
    # another client is unaffected
    assert post(base, make("CPU other"), headers={"X-Forwarded-For": "198.51.100.9"})[0] == 200


def test_global_hourly_cap(served):
    app, base = served
    app.global_cap = 2
    app.limits.per_client = 100
    codes = [
        post(base, make(f"CPU {i}", 1 + i / 10), headers={"X-Forwarded-For": f"10.0.0.{i}"})[0]
        for i in range(4)
    ]
    assert codes == [200, 200, 429, 429]
    app.clock_state["t"] += 3700  # next clock hour
    assert post(base, make("CPU next", 2.0))[0] == 200


def test_duplicate_is_suppressed_inside_the_window(served, sample):
    app, base = served
    first = json.loads(post(base, sample, headers={"X-Forwarded-For": "1.1.1.1"})[1])
    assert first["message"].startswith("Thanks")
    r = json.loads(post(base, sample, headers={"X-Forwarded-For": "2.2.2.2"})[1])
    # The same answer for a new and a repeated run: nobody can test whether a result is stored.
    assert r == first and r["total_entries"] == 1
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 1
    app.clock_state["t"] += 8 * 86400  # window over
    post(base, sample, headers={"X-Forwarded-For": "3.3.3.3"})
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 2


def test_read_only_file_and_env_refuse_submissions_but_still_serve(
    served, sample, monkeypatch, tmp_path
):
    app, base = served
    (tmp_path / "READONLY").write_text("")
    assert post(base, sample)[0] == 503
    assert call(base + "/v1/leaderboard")[0] == 200
    (tmp_path / "READONLY").unlink()
    assert post(base, sample)[0] == 200
    monkeypatch.setenv("LOCALSR_LB_READONLY", "1")
    assert post(base, make("Other CPU"), headers={"X-Forwarded-For": "4.4.4.4"})[0] == 503


# ------------------------------------------------------------------ HTTP: read


def test_empty_board_json_and_html(served):
    _, base = served
    s, body, h = call(base + "/v1/leaderboard")
    j = json.loads(body)
    assert s == 200 and j["entries"] == [] and j["total_entries"] == 0 and j["total_runs"] == 0
    assert j["leaderboard_url"].startswith("https://") and "No results yet" in j["message"]
    s, page, _ = call(base + "/")
    assert s == 200 and b"No results yet. Run the benchmark in LocalSR and share yours." in page
    assert b"<table" not in page


def test_nothing_is_seeded(tmp_path):
    store = lb.Store(tmp_path / "x.sqlite3")
    assert store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0
    assert store.groups() == []


def test_get_is_cache_friendly_and_etag_revalidates(served, sample):
    _, base = served
    post(base, sample)
    s, _, h = call(base + "/v1/leaderboard")
    assert "max-age" in h["Cache-Control"] and h["ETag"]
    s2, _, _ = call(base + "/v1/leaderboard", headers={"If-None-Match": h["ETag"]})
    assert s2 == 304


def test_payload_fields_the_app_parses(served, sample):
    _, base = served
    post(base, sample)
    e = json.loads(call(base + "/v1/leaderboard")[1])["entries"][0]
    assert (
        e["hardware"]["cpu"]["name"] == "Apple M1 Pro"
        and e["hardware"]["gpu"]["backend"] == "Metal"
    )
    assert e["scores"] == {"overall": 1058, "cpu": 1000, "gpu": 1000, "npu": 1143}
    assert e["id"].startswith("comm-") and len(e["id"]) <= 64
    assert e["hardware"]["os"] == "macOS" and e["suite_tier"] == "standard" and e["runs"] == 1
    # nothing identifying beyond the submission
    assert set(e) == {
        "id",
        "hardware_combo",
        "benchmark_version",
        "suite_tier",
        "hardware",
        "scores",
        "runs",
        "min_overall",
        "max_overall",
        "app_version",
    }


def test_same_hardware_merges_with_median_and_spread(served):
    _, base = served
    for i, f in enumerate((0.9, 1.0, 1.1)):
        post(base, make(overall_factor=f), headers={"X-Forwarded-For": f"9.9.9.{i}"})
    e = json.loads(call(base + "/v1/leaderboard")[1])["entries"]
    assert len(e) == 1 and e[0]["runs"] == 3
    assert e[0]["min_overall"] < e[0]["scores"]["overall"] < e[0]["max_overall"]


def test_hide_and_delete_remove_entries(served, sample):
    app, base = served
    post(base, sample)
    app.cache = None
    assert app.store.set_hidden([1], 1) == 1
    assert json.loads(call(base + "/v1/leaderboard")[1])["entries"] == []
    app.store.set_hidden([1], 0)
    assert app.store.delete([1]) == 1
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


# --------------------------------------------------------------- HTML rendering


def fill(store, rows):
    for sub, t in rows:
        store.add(sub, t)


def test_page_order_units_filters_ties_and_paging(tmp_path):
    store = lb.Store(tmp_path / "p.sqlite3")
    rows = [(make(f"CPU {i:02d}", 0.5 + i / 20), 1_790_000_000 + i) for i in range(30)]
    win = make("Win Box", 3.0)
    win["hardware"]["os"] = "Windows"
    win["hardware"]["npu"] = None
    win["scores"]["npu"] = None
    win["workloads"] = [w for w in win["workloads"] if w["device_type"] != "coreml"]
    win["hardware_combo"] = "Win Box · Win Box (Metal) · 16 GB Unified · Windows"
    win["scores"]["overall"] = lb.weighted_geomean([(lb._bucket_score(win["workloads"])[0], 1)])
    # Rebuild the scores from the remaining workloads so the entry is consistent.
    by = {}
    for w in win["workloads"]:
        by[w["preset"]] = max(by.get(w["preset"], 0), w["score"])
    win["scores"]["overall"] = lb.weighted_geomean(
        [(v, lb.PRESET_WEIGHTS[k]) for k, v in by.items()]
    )
    win["scores"]["cpu"] = lb._bucket_score(win["workloads"], "cpu")[0]
    win["scores"]["gpu"] = lb._bucket_score(win["workloads"], "gpu")[0]
    lb.validate(win)
    fill(store, rows + [(win, 1_790_000_100)])
    groups = store.groups()
    page = lb.render_page(groups, "all", top=25, now=1_790_000_200)
    # best result first: the Windows box is the fastest machine
    overall = page.split("<h2>Overall</h2>")[1].split("<h2>GPU</h2>")[0]
    assert overall.index("Win Box") < overall.index("CPU 29") < overall.index("CPU 28")
    assert "Top 25 of 31 shown." in overall and "CPU 04" not in overall
    assert "higher is better" in page and "lower is better" in page and "s/MP" in page
    assert "0.42" in page  # seconds per MP of the Quick workload is shown
    assert "0.8.0" in page  # the LocalSR version is shown
    # the OS filter limits every table
    win_only = lb.render_page(groups, "Windows", now=1_790_000_200)
    assert "Win Box" in win_only and "CPU 29" not in win_only
    assert "No results in this category yet." in win_only  # the Windows box has no NPU
    mac_only = lb.render_page(groups, "macOS", now=1_790_000_200)
    assert "Win Box" not in mac_only


def test_ties_share_a_rank_and_sort_by_label(tmp_path):
    store = lb.Store(tmp_path / "t.sqlite3")
    store.add(make("Zeta CPU"), 1_790_000_000)
    store.add(make("Alpha CPU"), 1_790_000_001)
    store.add(make("Mid CPU", 2.0), 1_790_000_002)
    ranked = lb.rank_groups(store.groups(), "overall")
    assert [g["sub"]["hardware"]["cpu"]["name"] for g in ranked] == [
        "Mid CPU",
        "Alpha CPU",
        "Zeta CPU",
    ]
    assert [g["rank"] for g in ranked] == [1, 2, 2]


def _parse(page):
    from html.parser import HTMLParser

    tags, attrs = set(), []

    class P(HTMLParser):
        def handle_starttag(self, tag, a):
            tags.add(tag)
            attrs.extend(k for k, _ in a)

    P().feed(page)
    return tags, attrs


HOSTILE = "<img src=x onerror=alert(1)>\"'&</td><script>alert(2)</script>"


def test_hostile_hardware_text_is_escaped_in_page_and_never_markup(tmp_path):
    store = lb.Store(tmp_path / "h.sqlite3")
    sub = make("Safe CPU")
    # Bypass validation on purpose: the page must be safe even for data validation let through.
    sub["hardware"]["cpu"]["name"] = HOSTILE
    sub["hardware"]["gpu"]["name"] = HOSTILE
    sub["app_version"] = HOSTILE
    sub["workloads"][0]["model_id"] = HOSTILE
    store.add(sub, 1_790_000_000)
    page = lb.render_page(store.groups(), "all", now=1_790_000_100)
    tags, attrs = _parse(page)
    assert "script" not in tags and "img" not in tags
    assert not [a for a in attrs if a.startswith("on")]
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_validation_rejects_the_hostile_name_before_it_is_stored(served, sample):
    app, base = served
    sample["hardware"]["cpu"]["name"] = HOSTILE
    sample["hardware_combo"] = HOSTILE
    assert post(base, sample)[0] == 422


def test_html_escaping_of_allowed_special_characters(served, sample):
    _, base = served
    sample["hardware"]["cpu"]["name"] = "Intel(R) Core(TM) i7 @ 3.6GHz & 'friends'"
    sample["hardware_combo"] = sample["hardware"]["cpu"]["name"]
    assert post(base, sample)[0] == 200
    page = call(base + "/")[1].decode()
    assert "&amp; &#x27;friends&#x27;" in page and "& 'friends'" not in page


def test_long_names_are_cut_cleanly(tmp_path):
    store = lb.Store(tmp_path / "l.sqlite3")
    sub = make("X" * 80)
    sub["hardware"]["gpu"]["name"] = "Y" * 80
    store.add(sub, 1_790_000_000)
    page = lb.render_page(store.groups(), now=1_790_000_100)
    assert "…" in page and "Y" * 80 not in page


def test_page_has_no_scripts_no_external_resources_and_dark_mode(tmp_path):
    store = lb.Store(tmp_path / "s.sqlite3")
    store.add(make(), 1_790_000_000)
    page = lb.render_page(store.groups(), now=1_790_000_100)
    assert "<script" not in page and "http://" not in page and "https://" not in page
    assert "prefers-color-scheme:dark" in page and "color-scheme:light dark" in page


def test_unknown_os_query_falls_back(served):
    _, base = served
    assert call(base + "/?os=%3Cscript%3E")[0] == 200


# ------------------------------------------------------------------- privacy


def test_no_ip_or_client_address_reaches_the_database_or_responses(served, sample):
    app, base = served
    post(base, sample, headers={"X-Forwarded-For": "203.0.113.77"})
    dump = "\n".join(app.store.db.iterdump())
    assert "203.0.113.77" not in dump and "127.0.0.1" not in dump
    cols = [r[1] for r in app.store.db.execute("PRAGMA table_info(submissions)")]
    assert not {"ip", "client", "ua", "user_agent", "host"} & set(cols)
    status, body, headers = call(base + "/v1/leaderboard")
    assert "set-cookie" not in {k.lower() for k in headers} and b"203.0.113.77" not in body


def test_stored_timestamp_is_rounded_to_the_hour(served, sample):
    app, base = served
    post(base, sample)
    hour = app.store.db.execute("SELECT created_hour FROM submissions").fetchone()[0]
    assert hour % 3600 == 0


def test_request_log_is_silent(served, sample, capsys):
    _, base = served
    post(base, sample, headers={"X-Forwarded-For": "203.0.113.78"})
    call(base + "/")
    out = capsys.readouterr()
    assert "203.0.113.78" not in out.err + out.out and "127.0.0.1" not in out.err + out.out


# ----------------------------------------------------------------- owner CLI


def test_cli_list_hide_unhide_delete(tmp_path, capsys):
    db = str(tmp_path / "c.sqlite3")
    store = lb.Store(db)
    store.add(make("Findable CPU"), 1_790_000_000)
    assert lb.main(["list", "--db", db, "Findable"]) == 0
    assert "Findable CPU" in capsys.readouterr().out
    assert lb.main(["hide", "--db", db, "1"]) == 0 and store.groups() == []
    assert lb.main(["unhide", "--db", db, "1"]) == 0 and len(store.groups()) == 1
    assert lb.main(["delete", "--db", db, "1"]) == 0 and store.groups() == []
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


# ------------------------------------------------------------- deployment files

HOSTING = Path(__file__).resolve().parents[1] / "packaging" / "hosting"
LB_DIR = HOSTING / "leaderboard"


def _cli_serve_args(monkeypatch, *extra):
    seen = []
    monkeypatch.setattr(lb, "serve", seen.append)
    lb.main(["serve", "--db", "x.sqlite3", *extra])
    return seen[0]


def test_port_is_its_own_and_the_same_in_unit_proxy_cli_and_readme(monkeypatch):
    unit = (LB_DIR / "localsr-leaderboard.service").read_text()
    port = re.search(r"--port (\d+)", unit).group(1)
    assert str(_cli_serve_args(monkeypatch).port) == port
    proxy = "".join(p.read_text() for p in sorted(LB_DIR.glob("Caddyfile*")))
    assert f"127.0.0.1:{port}" in proxy
    assert f"127.0.0.1:{port}" in (LB_DIR / "README.md").read_text()
    # No other hosted service may use it (8792 is the stats dashboard).
    others = [
        p
        for p in HOSTING.rglob("*")
        if p.is_file() and LB_DIR not in p.parents and "__pycache__" not in p.parts
    ]
    clashes = [p.name for p in others if re.search(rf"\b{port}\b", p.read_text(errors="ignore"))]
    assert clashes == []


def test_proxy_config_is_a_site_block_for_the_shared_caddy():
    files = sorted(LB_DIR.glob("Caddyfile*"))
    assert [p.name for p in files] == ["Caddyfile.leaderboard.snippet"]
    code = "\n".join(line.split("#", 1)[0] for line in files[0].read_text().splitlines())
    # No global options: they would change the whole shared Caddy (admin API, logs, client IPs).
    assert not re.match(r"\s*\{", code)
    for word in ("admin", "auto_https", "servers", "client_ip_headers", "{client_ip}"):
        assert word not in code
    # The visitor's address from the connection, never a forwarded header the visitor sent.
    assert "header_up X-Forwarded-For {remote_host}" in code
    # Slow uploads are read by Caddy, not by one of the service's few threads.
    assert re.search(r"request_buffers\s+16KiB", code) and re.search(r"max_size\s+16KiB", code)
    assert not re.search(r"^\s*log\b", code, re.M)  # no access log for this host


# ------------------------------------------------------------- slow clients


def _port(base):
    return int(base.rsplit(":", 1)[1])


def _raw(port, data, timeout=5.0):
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    s.sendall(data)
    out = b""
    try:
        while chunk := s.recv(65536):
            out += chunk
    except (TimeoutError, ConnectionResetError):
        pass
    s.close()
    return out


def test_handlers_are_bounded_and_extra_connections_get_a_quick_503(tmp_path):
    app = lb.App(lb.Store(tmp_path / "b.sqlite3"))
    srv = lb.Server(("127.0.0.1", 0), lb.make_handler(app), max_handlers=2)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        idle = [socket.create_connection(("127.0.0.1", port)) for _ in range(2)]
        for s in idle:
            s.sendall(b"GET /healthz HTTP/1.1\r\n")  # never finishes its headers
        time.sleep(0.3)
        t0 = time.monotonic()
        busy = _raw(port, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        assert busy.startswith(b"HTTP/1.0 503") and time.monotonic() - t0 < 2
        assert b"no-store" in busy
        for s in idle:
            s.close()
        time.sleep(0.3)
        assert _raw(port, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n").startswith(b"HTTP/1.0 200")
    finally:
        srv.shutdown()
        srv.server_close()


def test_overflow_delivers_the_full_503_with_unread_request_bytes(tmp_path, monkeypatch):
    app = lb.App(lb.Store(tmp_path / "b.sqlite3"))
    with lb.Server(("127.0.0.1", 0), lb.make_handler(app), max_handlers=1) as srv, srv.slots:
        unread_at_close = []
        close_request = srv.close_request

        def observe_close(request):
            # Some TCP stacks deliver the full reply even when close discards unread bytes.
            try:
                request.settimeout(2)
                unread_at_close.append(request.recv(1, socket.MSG_PEEK))
            finally:
                close_request(request)

        monkeypatch.setattr(srv, "close_request", observe_close)
        with socket.create_connection(srv.server_address, timeout=2) as client:
            request, address = srv.get_request()
            with request:
                client.sendall(
                    b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Length: 8192\r\n\r\n"
                    + b"x" * 8192
                )
                client.shutdown(socket.SHUT_WR)
                # Queue bytes before dispatch without consuming them or racing the accept loop.
                request.settimeout(2)
                assert request.recv(1, socket.MSG_PEEK) == b"P"
                srv.process_request(request, address)
                with client.makefile("rb") as response:
                    assert response.read() == lb.BUSY_RESPONSE
                assert unread_at_close == [b""]


def test_a_trickling_request_is_cut_at_the_deadline(served, monkeypatch):
    monkeypatch.setattr(lb, "REQUEST_DEADLINE", 1.0, raising=False)
    _, base = served
    s = socket.create_connection(("127.0.0.1", _port(base)), timeout=5)
    s.sendall(b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\n")
    t0, closed_after = time.monotonic(), None
    while time.monotonic() - t0 < 4:
        try:
            s.sendall(b"X-Slow: a\r\n")  # one header line every 0.25 s, never the end
            s.settimeout(0.25)
            if s.recv(1) == b"":
                closed_after = time.monotonic() - t0
                break
        except TimeoutError:
            continue
        except OSError:
            closed_after = time.monotonic() - t0
            break
    s.close()
    assert closed_after is not None and closed_after < 2.5


# ------------------------------------------------------------- errors stay quiet


def test_an_unexpected_error_answers_500_and_prints_nothing(served, sample, monkeypatch, capsys):
    _, base = served

    def boom(data):
        raise RuntimeError("boom near 203.0.113.9")

    monkeypatch.setattr(lb, "validate", boom)
    status, body, headers = post(base, sample, headers={"X-Forwarded-For": "203.0.113.9"})
    assert status == 500 and b"203.0.113.9" not in body and headers["Cache-Control"] == "no-store"
    out = capsys.readouterr()
    assert out.err == "" and out.out == ""


def test_server_errors_and_disconnects_print_nothing(tmp_path, capsys):
    srv = lb.Server(("127.0.0.1", 0), lb.make_handler(lb.App(lb.Store(tmp_path / "e.sqlite3"))))
    try:
        try:
            raise BrokenPipeError("client went away")
        except BrokenPipeError:
            srv.handle_error(None, ("203.0.113.10", 5555))
    finally:
        srv.server_close()
    out = capsys.readouterr()
    assert out.err == "" and out.out == ""


def test_a_url_the_parser_refuses_is_a_400(served):
    _, base = served
    for method in (b"GET", b"POST"):
        out = _raw(_port(base), method + b" http://[bad/v1/leaderboard HTTP/1.0\r\nHost: x\r\n\r\n")
        assert out.startswith(b"HTTP/1.0 400"), out[:40]


# ------------------------------------------------------------- request framing

_HEAD = b"POST /v1/submissions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"


@pytest.mark.parametrize(
    "headers, status",
    [
        (b"Content-Length: 2\r\nContent-Length: 2\r\n", b"400"),
        (b"Content-Length: 2\r\nContent-Length: 40\r\n", b"400"),
        (b"Content-Length: +2\r\n", b"400"),
        (b"Content-Length: 1_0\r\n", b"400"),
        (b"Content-Length: 0x2\r\n", b"400"),
        (b"Content-Length: 2, 2\r\n", b"400"),
        (b"Transfer-Encoding: chunked\r\n", b"411"),
        (b"Transfer-Encoding: chunked\r\nContent-Length: 2\r\n", b"411"),
        (b"Transfer-Encoding: identity\r\nContent-Length: 2\r\n", b"411"),
        (b"", b"411"),
    ],
)
def test_framing_headers_are_strict(served, headers, status):
    _, base = served
    out = _raw(_port(base), _HEAD + headers + b"\r\n{}", timeout=3)
    assert out[9:12] == status, out[:60]


def test_a_body_shorter_than_its_length_is_a_400(served):
    _, base = served
    s = socket.create_connection(("127.0.0.1", _port(base)), timeout=5)
    s.sendall(_HEAD + b"Content-Length: 50\r\n\r\n{}")
    s.shutdown(socket.SHUT_WR)  # the client is done after 2 of 50 bytes
    out = b""
    while chunk := s.recv(65536):
        out += chunk
    s.close()
    assert out[9:12] == b"400", out[:60]


def test_duplicate_json_keys_are_rejected(served, sample):
    app, base = served
    raw = json.dumps(sample).replace('"ram_gb": 16', '"ram_gb": 99999, "ram_gb": 16', 1)
    assert raw.count('"ram_gb"') == 2
    status, body, _ = post(base, raw=raw.encode())
    assert status == 422 and b"duplicate" in body
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


# ------------------------------------------------------------- shared database


def test_ranking_works_on_copies_and_leaves_the_shared_groups_alone(tmp_path):
    store = lb.Store(tmp_path / "r.sqlite3")
    for i, name in enumerate(("A CPU", "B CPU", "C CPU")):
        store.add(make(name, 1 + i / 5), 1_790_000_000 + i)
    groups = store.groups()
    gpu = lb.rank_groups(groups, "gpu")
    lb.render_page(groups, "macOS", now=1_790_000_100)  # another request ranks the same groups
    assert [g["rank"] for g in gpu] == [1, 2, 3]
    assert all("rank" not in g for g in groups)


def test_reads_and_writes_from_many_threads_agree(tmp_path):
    store = lb.Store(tmp_path / "m.sqlite3")
    for i in range(40):
        store.add(make(f"CPU {i:02d}", 1 + i / 50), 1_790_000_000)
    dup = make("CPU 00", 1.0)
    seen, errors = [], []

    def reader():
        for _ in range(150):
            try:
                seen.append(len(store.groups()))
            except Exception as error:  # noqa: BLE001 - any failure is the bug
                errors.append(repr(error))

    def writer():
        for _ in range(300):
            try:
                store.add(dup, 1_790_000_000)  # a duplicate: the board never changes
            except Exception as error:  # noqa: BLE001
                errors.append(repr(error))

    threads = [threading.Thread(target=reader) for _ in range(6)] + [
        threading.Thread(target=writer)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and set(seen) == {40}


def test_hourly_cap_counts_accepted_runs_and_a_delete_frees_no_slot(served):
    app, base = served
    app.global_cap = 2
    app.limits.per_client = 100
    for i in range(2):
        assert post(base, make(f"CPU {i}", 1 + i / 10))[0] == 200
    app.store.delete([1])
    assert post(base, make("CPU 2", 1.3))[0] == 429


def test_the_hourly_cap_holds_under_concurrent_posts(served):
    app, base = served
    app.global_cap = 5
    app.limits.per_client = 1000
    subs = [make(f"Race CPU {i:02d}", 1 + i / 40) for i in range(30)]
    codes = []
    threads = [threading.Thread(target=lambda s=s: codes.append(post(base, s)[0])) for s in subs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200] * 5 + [429] * 25
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 5


def test_a_locked_database_answers_503_after_a_bounded_wait(served, sample):
    app, base = served
    assert app.store.db.execute("PRAGMA busy_timeout").fetchone()[0] <= 2000
    app.store.db.execute("PRAGMA busy_timeout=300")
    other = sqlite3.connect(app.store.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # the owner CLI holding the write lock
    try:
        t0 = time.monotonic()
        status, _, headers = post(base, sample)
        assert status == 503 and time.monotonic() - t0 < 3
        assert headers["Cache-Control"] == "no-store" and "Retry-After" in headers
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert post(base, sample)[0] == 200


def test_read_only_is_checked_again_right_before_the_insert(served, sample, monkeypatch):
    app, base = served
    calls = []

    def flips():  # writable at the first check, read-only by the time of the insert
        calls.append(1)
        return len(calls) > 1

    monkeypatch.setattr(app, "read_only", flips)
    assert post(base, sample)[0] == 503 and len(calls) >= 2
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0


def test_a_burst_of_connections_gets_answers_not_resets(served):
    _, base = served
    port, results = _port(base), []

    def hit():
        try:
            results.append(_raw(port, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")[9:12])
        except OSError as error:
            results.append(type(error).__name__.encode())

    threads = [threading.Thread(target=hit) for _ in range(60)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(results) <= {b"200", b"503"}, sorted(set(results))


# ------------------------------------------------------------- size and the cache


def test_a_full_board_refuses_new_runs_and_hidden_runs_count(served):
    app, base = served
    app.max_rows = 3
    app.limits.per_client = 100
    for i in range(3):
        assert post(base, make(f"Full CPU {i}", 1 + i / 10))[0] == 200
    app.store.set_hidden([1], 1)
    status, body, headers = post(base, make("Full CPU 3", 1.4))
    assert status == 503 and b"full" in body and headers["Cache-Control"] == "no-store"
    assert post(base, make("Full CPU 2", 1.2))[0] == 200  # a repeat is still acknowledged
    assert app.store.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 3


def _count_rebuilds(app, monkeypatch, delay=0.0):
    calls, real = [], app.store.groups

    def counted():
        calls.append(1)
        time.sleep(delay)
        return real()

    monkeypatch.setattr(app.store, "groups", counted)
    return calls


def test_a_repeated_run_reuses_the_cache(served, sample, monkeypatch):
    app, base = served
    calls = _count_rebuilds(app, monkeypatch)
    post(base, sample, headers={"X-Forwarded-For": "1.1.1.1"})
    assert len(calls) == 1
    post(base, sample, headers={"X-Forwarded-For": "2.2.2.2"})
    assert len(calls) == 1


def test_cache_rebuilds_are_serialized(served, monkeypatch):
    app, _ = served
    calls = _count_rebuilds(app, monkeypatch, delay=0.2)
    app.cache = None
    threads = [threading.Thread(target=app.groups) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1


def test_groups_take_app_version_from_its_column_and_cache_only_what_the_page_needs(tmp_path):
    store = lb.Store(tmp_path / "v.sqlite3")
    store.add(make("Column CPU"), 1_790_000_000)
    store.db.execute("UPDATE submissions SET payload=json_set(payload,'$.app_version','9.9.9')")
    (g,) = store.groups()
    assert g["app_version"] == "0.8.0"
    assert set(g["sub"]) == {"hardware", "workloads", "suite_tier", "benchmark_version"}


REAL_NAMES = [
    "Ryzen 9 7950X",
    "Apple M3 Pro",
    "Intel(R) Core(TM) i7-1165G7 @ 2.80GHz",
    "AMD Radeon RX 9060 XT",
    "NVIDIA GeForce RTX 4090",
    "13th Gen Intel(R) Core(TM) i9-13900K",
    "Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz",
    "AMD Ryzen AI 9 HX 370 w/ Radeon 890M",
    "Snapdragon X Elite X1E-80-100",
    "Qualcomm(R) Adreno(TM) X1-85 GPU",
    "AMD Radeon Pro 5500M (OpenGL 4.1 ATI-4.8.101)",
    "Intel® Core™ Ultra 7 155H",
    "Apple M1 Max (10c)",
    "Intel AI Boost",
    "AMD EPYC 9654 96-Core Processor",
]


@pytest.mark.parametrize("name", REAL_NAMES)
def test_real_hardware_names_pass_the_address_filter(name):
    s = copy.deepcopy(SAMPLE)
    s["hardware"]["cpu"]["name"] = name
    s["hardware"]["gpu"]["name"] = name
    s["hardware_combo"] = name
    lb.validate(s)


def test_a_spelling_variant_does_not_replace_the_group_label(tmp_path):
    store = lb.Store(tmp_path / "label.sqlite3")
    store.add(make("Label Target M9", 1.0), 1_790_000_000)
    store.add(make("Label Target M9", 1.1), 1_790_000_001)
    # The variant normalises to the same group and sits closest to the median.
    store.add(make("LABEL-TARGET-M9 (12c)", 1.05), 1_790_000_002)
    (g,) = store.groups()
    assert g["runs"] == 3
    assert g["sub"]["hardware"]["cpu"]["name"] == "Label Target M9"
    assert lb.combo_of(g["sub"]["hardware"]).startswith("Label Target M9 · Label Target M9")


# ------------------------------------------------------------- ETag and caching


def test_etag_is_the_hash_of_the_exact_bytes_and_if_none_match_is_parsed(served, sample):
    import hashlib

    _, base = served
    post(base, sample)
    _, body, h = call(base + "/v1/leaderboard")
    etag = h["ETag"]
    assert etag == '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
    url = base + "/v1/leaderboard"
    for value in (etag, f'"nope", {etag}', f"W/{etag}", "*"):
        assert call(url, headers={"If-None-Match": value})[0] == 304, value
    assert call(url, headers={"If-None-Match": '"nope", W/"other"'})[0] == 200


def test_every_json_error_and_refusal_is_no_store(served, sample, tmp_path):
    app, base = served
    responses = {
        "404": call(base + "/v1/other"),
        "405": call(base + "/v1/submissions", method="PUT", raw=b"{}"),
        "415": post(base, raw=b"x", headers={"Content-Type": "text/plain"}),
        "422": post(base, raw=b"{not json"),
    }
    app.limits.per_client = 0
    responses["429 per client"] = post(base, sample)
    app.limits.per_client = 100
    app.global_cap = 0
    responses["429 per hour"] = post(base, sample)
    (tmp_path / "READONLY").write_text("")
    responses["503 read-only"] = post(base, sample)
    bad = {k: r[2].get("Cache-Control") for k, r in responses.items()}
    assert bad == dict.fromkeys(responses, "no-store")


def test_hide_and_delete_from_the_cli_show_at_once(served, sample):
    app, base = served
    post(base, sample)
    assert len(json.loads(call(base + "/v1/leaderboard")[1])["entries"]) == 1  # cached now
    assert lb.main(["hide", "--db", app.store.path, "1"]) == 0  # another connection, as the CLI
    assert json.loads(call(base + "/v1/leaderboard")[1])["entries"] == []
    assert lb.main(["unhide", "--db", app.store.path, "1"]) == 0
    assert len(json.loads(call(base + "/v1/leaderboard")[1])["entries"]) == 1
    assert lb.main(["delete", "--db", app.store.path, "1"]) == 0
    assert b"No results yet." in call(base + "/")[1]


# ------------------------------------------------------------- delete for good


def test_delete_leaves_no_bytes_of_the_run_in_the_files(tmp_path):
    db = tmp_path / "d.sqlite3"
    service = lb.Store(db)  # stays open, as the running service does
    marker = "Erasable Marker CPU Qzx"
    service.add(make(marker), 1_790_000_000)
    service.add(make("Keeper CPU", 1.3), 1_790_000_000)
    service.groups()
    assert lb.main(["delete", "--db", str(db), "1"]) == 0
    files = [Path(str(db) + suffix) for suffix in ("", "-wal", "-shm")]
    for f in files:
        data = f.read_bytes() if f.exists() else b""
        assert marker.encode() not in data and marker.lower().encode() not in data, f.name
    assert [g["sub"]["hardware"]["cpu"]["name"] for g in service.groups()] == ["Keeper CPU"]


def test_delete_says_not_finished_while_a_reader_holds_the_log_and_a_rerun_finishes(
    tmp_path, capsys
):
    db = tmp_path / "busy.sqlite3"
    service = lb.Store(db)
    service.add(make("Busy Marker CPU"), 1_790_000_000)
    reader = sqlite3.connect(db, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM submissions").fetchone()  # a read transaction stays open
    assert lb.main(["delete", "--db", str(db), "1"]) == 1
    assert "not finished" in capsys.readouterr().err
    reader.execute("COMMIT")
    reader.close()
    assert lb.main(["delete", "--db", str(db), "1"]) == 0
    assert b"Busy Marker CPU" not in b"".join(
        Path(str(db) + x).read_bytes() for x in ("", "-wal", "-shm") if Path(str(db) + x).exists()
    )


# ------------------------------------------------------------- the per-client limiter


def test_ipv6_clients_share_a_budget_per_64_and_ipv4_counts_per_address():
    lim = lb.Limits(per_client=2)
    assert lim.allow("2001:db8:1:2::1", 0) and lim.allow("2001:db8:1:2:ffff::9", 1)
    assert not lim.allow("2001:db8:1:2:abcd::77", 2)  # same /64, third run
    assert lim.allow("2001:db8:1:3::1", 3)  # the next /64 has its own budget
    assert lim.allow("192.0.2.1", 4) and lim.allow("192.0.2.1", 5)
    assert not lim.allow("::ffff:192.0.2.1", 6)  # the same IPv4 address, mapped
    assert lim.allow("192.0.2.2", 7)


def test_the_limiter_table_has_a_hard_size_and_drops_expired_clients():
    lim = lb.Limits(per_client=5, window=100.0, max_clients=50)
    for i in range(1000):
        lim.allow(f"2001:db8:{i:x}::1", float(i) / 100)
    assert len(lim.hits) <= 50
    lim.allow("192.0.2.9", 500.0)  # everyone else is past the window now
    assert list(lim.hits) == ["192.0.2.9"]


def test_the_limiter_keeps_only_the_ipv6_prefix_and_no_more_hits_than_it_needs():
    lim = lb.Limits(per_client=3)
    for t in range(10):
        lim.allow("2001:db8:aa:bb:1:2:3:4", t)
    (key,) = lim.hits
    assert key == "2001:db8:aa:bb::/64"
    assert len(lim.hits[key]) == 3


# ------------------------------------------------------------- what the unit's filters rely on

AUDIT_RUN = """
import atexit, sys
watched = {"socket.connect", "socket.getaddrinfo", "socket.gethostbyaddr",
           "socket.gethostbyname", "socket.getnameinfo", "socket.sendto"}
seen = []
sys.addaudithook(lambda event, args: event in watched and seen.append(event))
atexit.register(lambda: print("EVENTS", ",".join(sorted(set(seen))) or "none", flush=True))
sys.path.insert(0, sys.argv[1])
import threading
import localsr_leaderboard as lb
threading.Thread(target=lb.main, args=(sys.argv[2:],), daemon=True).start()
sys.stdin.read()  # the test closes stdin to end the session (a signal would not work on Windows)
"""


def test_the_service_makes_no_lookups_and_no_outgoing_connections(tmp_path, sample):
    """The unit blocks connect(); this shows a whole serve session never asks for it."""
    import subprocess
    import sys

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-c", AUDIT_RUN, str(Path(lb.__file__).parent), "serve",
         "--db", str(tmp_path / "a.sqlite3"), "--port", str(port)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert "localsr-leaderboard on" in proc.stderr.readline()
        base = f"http://127.0.0.1:{port}"
        assert post(base, sample)[0] == 200
        for path in ("/", "/v1/leaderboard", "/healthz", "/nope"):
            call(base + path)
    finally:
        out, _ = proc.communicate(input="", timeout=10)
    assert "EVENTS none" in out, out


def test_no_core_dumps_is_a_no_op_off_linux_and_sets_the_flag_on_linux(tmp_path):
    import subprocess
    import sys

    code = (
        "import sys, ctypes; sys.path.insert(0, sys.argv[1]); import localsr_leaderboard as lb\n"
        "done = lb.no_core_dumps()\n"
        "dumpable = ctypes.CDLL(None).prctl(3, 0, 0, 0, 0) if sys.platform.startswith('linux') "
        "else None\n"
        "print(done, dumpable)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(Path(lb.__file__).parent)],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    assert out == (["True", "0"] if sys.platform.startswith("linux") else ["False", "None"])


def test_full_board_includes_groups_beyond_300(sample):
    sub = lb.validate(sample)
    groups = [
        {
            "id": f"comm-{i}",
            "sub": sub,
            "overall": 1000 - i,
            "cpu": 1000 - i,
            "gpu": None,
            "npu": None,
            "runs": 1,
            "min": 1000 - i,
            "max": 1000 - i,
            "app_version": "0.8.0",
        }
        for i in range(301)
    ]
    board = lb.board_payload(groups, 0)
    assert len(board["entries"]) == board["total_entries"] == 301
    assert board["entries"][-1]["id"] == "comm-300"


def test_one_entry_has_no_percentile(sample):
    sub = lb.validate(sample)
    groups = [{"id": "one", "sub": sub, "overall": 1000}]
    assert lb.placement(groups, "one")["percentile"] is None


def test_public_board_explains_storage_and_removal():
    page = lb.render_page([], None, now=0)
    assert "rounded to the hour" in page
    assert "IP address" in page
    assert "removal" in page


def test_public_page_shows_clipped_hardware_label(tmp_path, sample):
    sample["hardware"]["cpu"]["name"] = "Processor " + "A" * 70
    sample["hardware"]["gpu"]["name"] = "Graphics " + "B" * 70
    sample["hardware_combo"] = sample["hardware"]["cpu"]["name"]
    store = lb.Store(tmp_path / "labels.sqlite3")
    store.add(lb.validate(sample), 1790000000)
    groups = store.groups()
    label = lb.combo_of(groups[0]["sub"]["hardware"])
    assert lb._clip(label, 140) in lb.render_page(groups, now=1790000000)


def test_benchmark_versions_do_not_share_rankings(tmp_path, sample):
    newer = copy.deepcopy(sample)
    newer["benchmark_version"] = "localsr-benchmark-v3.1"
    newer["schema_version"] = 2
    newer["model_speeds"] = []
    for row in newer["workloads"]:
        row["score"] = lb.task_score(
            row["preset"], row["seconds_per_input_mp"], newer["benchmark_version"]
        )
    for bucket in ("cpu", "gpu", "npu"):
        newer["scores"][bucket] = lb._bucket_score(newer["workloads"], bucket)[0]
    newer["scores"]["overall"] = lb._bucket_score(newer["workloads"])[0]
    lb.validate(newer)
    store = lb.Store(tmp_path / "versions.sqlite3")
    store.add(sample, 1_790_000_000)
    store.add(newer, 1_790_000_001)
    groups = store.groups()
    assert {g["sub"]["benchmark_version"] for g in groups} == {
        "localsr-benchmark-v3",
        "localsr-benchmark-v3.1",
    }
    for group in groups:
        assert lb.placement(groups, group["id"])["total_entries"] == 1
    entries = lb.board_payload(groups, 0)["entries"]
    assert {entry["benchmark_version"] for entry in entries} == {
        "localsr-benchmark-v3",
        "localsr-benchmark-v3.1",
    }
    page = lb.render_page(groups, now=0)
    assert "Benchmark v3" in page and "Benchmark v3.1" in page


def test_cross_language_benchmark_version_fixture():
    fixture = json.loads(Path("desktop/src/lib/benchmark-versions.fixture.json").read_text())
    from localsr.core.benchmark_v3 import WORKLOAD_VERSION

    assert WORKLOAD_VERSION == fixture["engine_workload_version"]
    assert lb.REFERENCES == fixture["references"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("model_id", "../private"),
        ("model_id", ""),
        ("device_type", "CPU with space"),
        ("precision", ""),
        ("unit", "megapixel"),
        ("seconds", 0),
        ("seconds", 7201),
        ("seconds", float("nan")),
        ("seconds", True),
        ("cv_percent", -1),
        ("cv_percent", 101),
        ("cv_percent", False),
        ("extra", "private"),
    ],
)
def test_schema_two_rejects_invalid_speed_rows(sample, field, value):
    sample["schema_version"] = 2
    row = {
        "model_id": "model_x4",
        "device_type": "mps",
        "precision": "float16",
        "unit": "out_mp",
        "seconds": 1.0,
        "cv_percent": 2.0,
    }
    row[field] = value
    sample["model_speeds"] = [row]
    with pytest.raises(lb.Invalid):
        lb.validate(sample)


def test_schema_two_accepts_all_units_and_rejects_over_40_rows(sample):
    sample["schema_version"] = 2
    rows = [
        {
            "model_id": "model_x4",
            "device_type": "mps",
            "precision": "float16",
            "unit": unit,
            "seconds": 1.0,
            "cv_percent": 2.0,
        }
        for unit in ("out_mp", "run", "tile1024")
    ]
    sample["model_speeds"] = rows
    assert lb.validate(sample)["model_speeds"] == rows
    sample["model_speeds"] = (rows * 14)[:40]
    assert len(lb.validate(sample)["model_speeds"]) == 40
    assert len(json.dumps(sample).encode("utf-8")) < lb.MAX_BODY
    sample["model_speeds"] = rows * 14
    with pytest.raises(lb.Invalid):
        lb.validate(sample)


@pytest.mark.parametrize("schema", [1, 2])
@pytest.mark.parametrize("version", ["localsr-benchmark-v3", "localsr-benchmark-v3.1"])
def test_both_schema_and_version_pairs_recompute_scores(sample, schema, version):
    sample["schema_version"] = schema
    sample["benchmark_version"] = version
    if schema == 2:
        sample["model_speeds"] = []
    for row in sample["workloads"]:
        row["score"] = lb.task_score(row["preset"], row["seconds_per_input_mp"], version)
    for bucket in ("cpu", "gpu", "npu"):
        sample["scores"][bucket] = lb._bucket_score(sample["workloads"], bucket)[0]
    sample["scores"]["overall"] = lb._bucket_score(sample["workloads"])[0]
    assert lb.validate(sample)["benchmark_version"] == version
    sample["workloads"][0]["score"] += 100
    with pytest.raises(lb.Invalid):
        lb.validate(sample)


def test_board_payload_keeps_versions_together_without_cross_version_score_order(tmp_path, sample):
    store = lb.Store(tmp_path / "order.sqlite3")
    store.add(sample, 1_790_000_000)
    original = store.groups()[0]
    old_fast, newer, old_slow = (copy.deepcopy(original) for _ in range(3))
    old_fast.update(id="old-fast", overall=3000)
    newer.update(id="newer", overall=2000)
    newer["sub"]["benchmark_version"] = "localsr-benchmark-v3.1"
    old_slow.update(id="old-slow", overall=1000)
    entries = lb.board_payload([old_fast, newer, old_slow], 0)["entries"]
    assert [entry["id"] for entry in entries] == ["old-fast", "old-slow", "newer"]


# ------------------------------------------------------------ release review 12-18


def test_a_gpu_named_only_by_vendor_words_does_not_group_with_no_gpu():
    # "AMD Radeon Graphics" is the usual name of a Ryzen's integrated GPU; stripping the vendor and
    # generic words left nothing, so it grouped with the same CPU running without a GPU.
    igpu = make("AMD Ryzen 7 7840U")
    igpu["hardware"]["gpu"]["name"] = "AMD Radeon Graphics"
    no_gpu = make("AMD Ryzen 7 7840U")
    no_gpu["hardware"]["gpu"] = None
    assert lb.group_key(igpu) != lb.group_key(no_gpu)
    # The usual merging of spelling variants still holds.
    a, b = make("X"), make("X")
    a["hardware"]["gpu"]["name"] = "NVIDIA GeForce RTX 4090"
    b["hardware"]["gpu"]["name"] = "RTX 4090"
    assert lb.group_key(a) == lb.group_key(b)


def test_owner_list_searches_the_label_the_board_shows(tmp_path, sample):
    # hardware_combo comes from the client and only has to contain the CPU name; the board shows the
    # label built from the structured fields, so that is what the owner must be able to find.
    store = lb.Store(tmp_path / "f.sqlite3")
    sample["hardware"]["gpu"]["name"] = "Unique GPU 9000"
    sample["hardware_combo"] = sample["hardware"]["cpu"]["name"]
    sub = lb.validate(sample)
    assert store.add(sub, 1_790_000_000) == "added"
    shown = lb.combo_of(sub["hardware"])
    assert "Unique GPU 9000" in shown
    found = store.find("Unique GPU")
    assert [r[0] for r in found] == [1]
    assert found[0][-1] == shown


def _caddy_bytes(value: str) -> int:
    number, unit = re.fullmatch(r"(\d+)([KMG]i?B)", value).groups()
    base = {"KB": 1000, "KiB": 1024, "MB": 1000**2, "MiB": 1024**2}[unit]
    return int(number) * base


def test_caddy_lets_through_every_body_the_service_accepts():
    # Caddy reads "KB" as 1000 bytes; MAX_BODY counts 1024.
    text = (Path(lb.__file__).parent / "Caddyfile.leaderboard.snippet").read_text()
    for directive in ("max_size", "request_buffers"):
        value = re.search(rf"\b{directive}\s+(\S+)", text).group(1)
        assert _caddy_bytes(value) >= lb.MAX_BODY, (directive, value)


def test_service_memory_limit_covers_a_full_board_rebuild():
    # Measured 12-18: MAX_ROWS groups of near-MAX_BODY runs peak at ~290 MiB while the board is
    # rebuilt (Python 3.12, macOS); 128M put the service in an OOM restart loop.
    text = (Path(lb.__file__).parent / "localsr-leaderboard.service").read_text()
    limit = re.search(r"^MemoryMax=(\d+)M$", text, re.M)
    assert limit and int(limit.group(1)) >= 512
