"""Pure unit tests for scripts/trace parsers, schema, isolation guards, and backends."""

from __future__ import annotations

import csv
import gzip
import json
import os
import sqlite3
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.trace import summarize, workload  # noqa: E402
from scripts.trace.backends import apple, onnx_ep, rocm  # noqa: E402
from scripts.trace.schema import (  # noqa: E402
    TraceSummary,
    format_markdown_report,
    format_markdown_table,
    sanitize_model_name,
    write_perfetto_trace,
    write_summary,
)

D1B_TRACE = (
    REPO_ROOT.parent
    / "Notes"
    / "080-work"
    / "d1b"
    / "raw"
    / "traces"
    / "pulse_A_trace_fp32_256_prof.json.gz"
)
D1C_MPS_XML = REPO_ROOT.parent / "Notes" / "080-work" / "d1c" / "raw" / "x" / "mst2_span_mps16"
D1C_ANE_XML = REPO_ROOT.parent / "Notes" / "080-work" / "d1c" / "raw" / "x" / "coreml_span_ne"


# ---------------------------------------------------------------------------
# Schema & formatting
# ---------------------------------------------------------------------------
def test_schema_formatting_and_perfetto_writer(tmp_path):
    assert sanitize_model_name("/Users/someone/models/4xNomosUni_span.pth") == "4xNomosUni_span"
    assert sanitize_model_name(r"C:\models\RealESRGAN_x4plus.safetensors") == "RealESRGAN_x4plus"

    s = TraceSummary(
        platform="macos-arm64",
        backend="coreml-ane",
        model="synthetic_span_x4",
        tiles=8,
        window_ms=420.5,
        accel_busy_pct=78.4,
        tile_gap_median_ms=11.2,
        tile_gap_total_ms=89.6,
        kernels_or_encoders_per_tile=1.0,
        copies_per_tile="2 host",
        placement="ANE 62/62",
        memory_peak_mb=512.0,
        gap_attribution=[{"source": "signpost:write", "gaps": 7, "ms": 70.0}],
        memory_peak={"host_phys_mb": 512.0},
        tile_wall_ms={"median": 52.1, "p90": 55.0},
        artifact_sizes_mb={"trace_json_gz_mb": 0.02},
    )
    row = s.to_core_row()
    assert set(row.keys()) == {
        "platform",
        "backend",
        "model",
        "tiles",
        "window_ms",
        "accel_busy_pct",
        "tile_gap_median_ms",
        "tile_gap_total_ms",
        "kernels_or_encoders_per_tile",
        "copies_per_tile",
        "placement",
        "memory_peak_mb",
    }
    md = format_markdown_table([s])
    assert "| `macos-arm64` | `coreml-ane` | `synthetic_span_x4` | 8 | 420.5 | 78.4 |" in md
    report = format_markdown_report([s])
    assert "signpost:write" in report

    json_p, md_p = write_summary(tmp_path, s)
    assert json.loads(json_p.read_text())["model"] == "synthetic_span_x4"
    assert "coreml-ane" in md_p.read_text()

    gz_p = tmp_path / "trace.json.gz"
    sz = write_perfetto_trace(gz_p, [{"ph": "X", "name": "t", "ts": 0, "dur": 100}])
    assert gz_p.is_file() and sz >= 0.0
    with pytest.raises(RuntimeError, match="exceeds"):
        write_perfetto_trace(
            gz_p, [{"ph": "X", "name": "x" * 2048, "ts": 0, "dur": 1}], max_mb=0.00001
        )


# ---------------------------------------------------------------------------
# Isolation, disk budget, audit hook, synthetic generators
# ---------------------------------------------------------------------------
def test_out_dir_and_forbidden_path_guards(tmp_path):
    with pytest.raises(ValueError, match="forbidden"):
        workload.validate_out_dir(REPO_ROOT / "tmp-trace")
    with pytest.raises(ValueError, match="forbidden"):
        workload.validate_out_dir(Path.home() / "Library" / "Caches" / "trace-test")
    with pytest.raises(ValueError, match="forbidden"):
        workload.validate_out_dir(Path.home() / "Pictures" / "trace-test")

    valid = workload.validate_out_dir(tmp_path / "trace-out")
    assert (valid / "cache").is_dir() and (valid / "raw").is_dir()

    assert workload.is_forbidden_path(Path.home() / "Library" / "Caches" / "LocalSR" / "x.json")
    assert workload.is_forbidden_path(Path.home() / "Library" / "Application Support" / "LocalSR")
    assert workload.is_forbidden_path(Path.home() / "Pictures" / "photo.png")
    assert not workload.is_forbidden_path(valid / "summary.json")


def test_redirect_cache_env_and_disk_check(tmp_path, monkeypatch):
    for key in (
        "LOCALSR_COREML_CACHE",
        "LOCALSR_ONNX_GATE_CACHE",
        "LOCALSR_WORK_DIR",
        "LOCALSR_SPEED_TABLE",
        "LOCALSR_MODEL_DIR",
    ):
        monkeypatch.delenv(key, raising=False)

    out_dir = workload.validate_out_dir(tmp_path / "out")
    mapping = workload.redirect_cache_env(out_dir)
    assert len(mapping) == 5
    for key, expected in mapping.items():
        assert os.environ[key] == str(expected)
        assert expected.is_relative_to(out_dir / "cache")

    monkeypatch.setattr(
        workload.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=1 << 40, used=(1 << 40) - (4 << 20), free=4 << 20),
    )
    with pytest.raises(RuntimeError, match="only .* GiB free"):
        workload.check_free_disk_gb(out_dir, min_gb=6.0)


def test_trace_backends_load_where_the_resource_module_does_not_exist():
    """Windows has no ``resource`` module; the ONNX tracer (DirectML, QNN) runs there."""
    code = (
        "import sys; sys.modules['resource'] = None\n"
        "from scripts.trace import workload\n"
        "from scripts.trace.backends import onnx_ep, torch_kineto\n"
        "print(workload.peak_host_rss_mb())\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    peak = res.stdout.strip()
    if sys.platform == "win32":
        assert float(peak) > 0
    else:
        # Without ``resource`` only Windows' peak working set is left: no number, no guess.
        assert peak == "None"


def test_peak_host_rss_is_a_peak_not_the_current_size():
    pytest.importorskip("psutil")
    # Measure in a fresh child process so prior allocations in a shared xdist worker cannot
    # inflate the baseline or mask whether peak_host_rss_mb() tracks this allocation.
    # An anonymous mmap unmaps immediately on close across Linux, macOS, and Windows so
    # current RSS drops back down while the process peak stays high.
    code = (
        "import json, mmap, psutil\n"
        "from scripts.trace import workload\n"
        "before = workload.peak_host_rss_mb()\n"
        "size = 96 * 1024 * 1024\n"
        "buf = mmap.mmap(-1, size)\n"
        "view = memoryview(buf)\n"
        "view[::4096] = b'x' * len(view[::4096])\n"
        "view.release()\n"
        "buf.close()\n"
        "current = psutil.Process().memory_info().rss / (1024 * 1024)\n"
        "peak = workload.peak_host_rss_mb()\n"
        "print(json.dumps({'before': before, 'current': current, 'peak': peak}))\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    data = json.loads(res.stdout.strip().splitlines()[-1])
    before = data["before"]
    current = data["current"]
    peak = data["peak"]
    assert before is not None
    assert peak is not None
    assert peak >= current - 0.05  # the peak is rounded to 0.1 MiB
    assert peak >= 96
    assert peak - before >= 80, data
    assert peak - current >= 64, data


def test_audit_hook_blocks_pictures_and_network_in_subprocess():
    code = (
        "import socket; from pathlib import Path; "
        "from scripts.trace import workload; "
        "workload.install_audit_hook(block_network=True); "
        "errs = [];\n"
        "try:\n"
        "    open(Path.home() / 'Pictures' / 'never.png', 'rb')\n"
        "except PermissionError:\n"
        "    errs.append('pictures')\n"
        "try:\n"
        "    socket.socket().connect(('127.0.0.1', 9))\n"
        "except PermissionError:\n"
        "    errs.append('network')\n"
        "print(','.join(errs))\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert res.stdout.strip() == "pictures,network"


def test_synthetic_generators(tmp_path):
    out_dir = workload.validate_out_dir(tmp_path / "synth")
    png = workload.generate_synthetic_image(out_dir, width=64, height=64)
    assert png.is_file() and png.stat().st_size > 100
    span_p, span_name = workload.resolve_model("synthetic-span", out_dir)
    esr_p, esr_name = workload.resolve_model("synthetic-esrgan", out_dir)
    assert span_p.is_file() and span_name == "synthetic_span_x4"
    assert esr_p.is_file() and esr_name == "synthetic_esrgan_x4"


# ---------------------------------------------------------------------------
# Offline parsers (Kineto, xctrace XML, ORT, nsys SQLite, rocprofv3)
# ---------------------------------------------------------------------------
def test_summarize_kineto_fixture_gpu_and_cpu(tmp_path):
    gpu_trace = tmp_path / "kineto_gpu.json.gz"
    events = [
        {
            "ph": "X",
            "cat": "user_annotation",
            "name": "ProfilerStep#1",
            "pid": 1,
            "tid": 10,
            "ts": 0,
            "dur": 50000,
        },
        {
            "ph": "X",
            "cat": "user_annotation",
            "name": "ProfilerStep#2",
            "pid": 1,
            "tid": 10,
            "ts": 50000,
            "dur": 50000,
        },
        {
            "ph": "X",
            "cat": "python_function",
            "name": "localsr/core/inference.py(1130): _infer_tile",
            "pid": 1,
            "tid": 10,
            "ts": 0,
            "dur": 98000,
        },
        {
            "ph": "X",
            "cat": "kernel",
            "name": "conv_k1",
            "pid": 1,
            "tid": 20,
            "ts": 1000,
            "dur": 10000,
        },
        {
            "ph": "X",
            "cat": "gpu_memcpy",
            "name": "Memcpy HtoD",
            "pid": 1,
            "tid": 21,
            "ts": 100,
            "dur": 500,
            "args": {"bytes": 1_000_000},
        },
        {
            "ph": "X",
            "cat": "kernel",
            "name": "conv_k2",
            "pid": 1,
            "tid": 20,
            "ts": 55000,
            "dur": 15000,
        },
        {
            "ph": "X",
            "cat": "gpu_memcpy",
            "name": "Memcpy DtoH",
            "pid": 1,
            "tid": 21,
            "ts": 71000,
            "dur": 1000,
            "args": {"bytes": 4_000_000},
        },
    ]
    with gzip.open(gpu_trace, "wt", encoding="utf-8") as handle:
        json.dump({"traceEvents": events}, handle)

    summary, out_evs = summarize.summarize_kineto(
        gpu_trace,
        platform="linux-rocm",
        backend="pytorch-rocm-fp32",
        model="span",
        memory_peak_mb=256.0,
    )
    assert summary.tiles == 2
    assert summary.window_ms == 100.0
    assert summary.accel_busy_pct == pytest.approx(26.5, abs=0.2)
    assert summary.kernels_or_encoders_per_tile == 1.0
    assert "0.50 H2D + 2.00 D2H MB" in summary.copies_per_tile
    assert summary.gap_attribution and "inference.py:1130" in summary.gap_attribution[0]["source"]
    assert len(out_evs) == len(events)

    cpu_trace = tmp_path / "kineto_cpu.json"
    cpu_events = [
        {
            "ph": "X",
            "cat": "user_annotation",
            "name": "ProfilerStep#1",
            "pid": 1,
            "tid": 1,
            "ts": 0,
            "dur": 20000,
        },
        {
            "ph": "X",
            "cat": "cpu_op",
            "name": "aten::conv2d",
            "pid": 1,
            "tid": 1,
            "ts": 2000,
            "dur": 8000,
        },
    ]
    cpu_trace.write_text(json.dumps({"traceEvents": cpu_events}), encoding="utf-8")
    cpu_sum, _ = summarize.summarize_kineto(
        cpu_trace, platform="linux", backend="pytorch-cpu-fp32", model="span"
    )
    assert cpu_sum.placement == "CPU 100% (PyTorch)"
    assert cpu_sum.accel_busy_pct == pytest.approx(40.0, abs=0.1)


@pytest.mark.skipif(not D1B_TRACE.is_file(), reason="local d1b trace fixture absent")
def test_summarize_kineto_real_d1b_parity():
    summary, _ = summarize.summarize_kineto(
        D1B_TRACE,
        platform="linux-rocm-gfx1200",
        backend="pytorch-rocm-fp32",
        model="pulse",
        memory_peak_mb=293,
    )
    assert summary.tiles == 12
    assert summary.accel_busy_pct == pytest.approx(19.6, abs=0.1)
    assert summary.kernels_or_encoders_per_tile == 48.0
    assert summary.tile_gap_median_ms == pytest.approx(55.37, abs=0.05)


def test_summarize_xctrace_xml_fixtures(tmp_path):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "r1_os-signpost_1.xml").write_text(
        """<?xml version="1.0"?>
<trace-query-result><node>
<schema name="os-signpost">
<col><mnemonic>time</mnemonic></col><col><mnemonic>thread</mnemonic></col>
<col><mnemonic>process</mnemonic></col><col><mnemonic>event-type</mnemonic></col>
<col><mnemonic>identifier</mnemonic></col><col><mnemonic>name</mnemonic></col>
<col><mnemonic>subsystem</mnemonic></col><col><mnemonic>category</mnemonic></col>
<col><mnemonic>message</mnemonic></col>
</schema>
<row><event-time>1000000000</event-time><thread fmt="main">main</thread><process id="p1" fmt="python (123)">python (123)</process><event-type fmt="Begin">Begin</event-type><os-signpost-identifier id="s1">1</os-signpost-identifier><signpost-name id="n1">tile</signpost-name><subsystem id="sub1">com.localsr.trace</subsystem><category id="c1">PointsOfInterest</category><os-log-metadata fmt="tile=0">tile=0</os-log-metadata></row>
<row><event-time>1015000000</event-time><thread fmt="main">main</thread><process ref="p1"/><event-type fmt="Begin">Begin</event-type><os-signpost-identifier id="s2">2</os-signpost-identifier><signpost-name>write</signpost-name><subsystem ref="sub1"/><category ref="c1"/><os-log-metadata fmt="tile=0">tile=0</os-log-metadata></row>
<row><event-time>1025000000</event-time><thread fmt="main">main</thread><process ref="p1"/><event-type fmt="End">End</event-type><os-signpost-identifier ref="s2"/><signpost-name>write</signpost-name><subsystem ref="sub1"/><category ref="c1"/><os-log-metadata fmt="tile=0">tile=0</os-log-metadata></row>
<row><event-time>1040000000</event-time><thread fmt="main">main</thread><process ref="p1"/><event-type fmt="End">End</event-type><os-signpost-identifier ref="s1"/><signpost-name ref="n1"/><subsystem ref="sub1"/><category ref="c1"/><os-log-metadata fmt="tile=0">tile=0</os-log-metadata></row>
</node></trace-query-result>""",
        encoding="utf-8",
    )
    (xml_dir / "r1_metal-gpu-intervals_1.xml").write_text(
        """<?xml version="1.0"?>
<trace-query-result><node>
<schema name="metal-gpu-intervals">
<col><mnemonic>start</mnemonic></col><col><mnemonic>duration</mnemonic></col>
<col><mnemonic>channel-name</mnemonic></col><col><mnemonic>event-label</mnemonic></col>
<col><mnemonic>process</mnemonic></col>
</schema>
<row><start-time>1002000000</start-time><duration>10000000</duration><gpu-channel-name fmt="Compute">Compute</gpu-channel-name><formatted-label fmt="conv">conv</formatted-label><process fmt="python (123)">python (123)</process></row>
<row><start-time>1028000000</start-time><duration>10000000</duration><gpu-channel-name fmt="Compute">Compute</gpu-channel-name><formatted-label fmt="conv">conv</formatted-label><process fmt="python (123)">python (123)</process></row>
</node></trace-query-result>""",
        encoding="utf-8",
    )
    (xml_dir / "r1_metal-application-command-buffer-submissions_1.xml").write_text(
        """<?xml version="1.0"?>
<trace-query-result><node>
<schema name="metal-application-command-buffer-submissions">
<col><mnemonic>start</mnemonic></col><col><mnemonic>num-encoders</mnemonic></col>
<col><mnemonic>process</mnemonic></col>
</schema>
<row><start-time>1001000000</start-time><uint32 fmt="4">4</uint32><process fmt="python (123)">python (123)</process></row>
</node></trace-query-result>""",
        encoding="utf-8",
    )
    summary, pf = summarize.summarize_xctrace_xml(
        xml_dir,
        model="span",
        backend="pytorch-mps-fp16",
        tiles=1,
        target_pid=123,
        memory_peak_mb=400.0,
    )
    assert summary.window_ms == pytest.approx(40.0, abs=0.2)
    assert summary.accel_busy_pct == pytest.approx(50.0, abs=0.5)
    assert summary.kernels_or_encoders_per_tile == 4.0
    assert summary.gap_attribution and "signpost:write" in summary.gap_attribution[0]["source"]
    assert any(e["cat"] == "metal_gpu" for e in pf)
    assert any(e["cat"] == "os_signpost" for e in pf)


@pytest.mark.skipif(not D1C_ANE_XML.is_dir(), reason="local d1c XML fixture absent")
def test_summarize_xctrace_real_d1c_ane():
    summary, pf = summarize.summarize_xctrace_xml(
        D1C_ANE_XML, model="span", backend="coreml-ane", tiles=12
    )
    assert summary.tiles == 12
    assert summary.accel_busy_pct == pytest.approx(74.0, abs=0.5)
    assert len(pf) >= 12


def test_summarize_onnx_and_nsys_and_rocprofv3(tmp_path):
    # ONNX + QNN CSV
    ort_json = tmp_path / "ort.json"
    ort_json.write_text(
        json.dumps(
            [
                {
                    "ph": "X",
                    "cat": "Session",
                    "name": "model_run",
                    "pid": 1,
                    "tid": 1,
                    "ts": 1000,
                    "dur": 10000,
                },
                {
                    "ph": "X",
                    "cat": "Node",
                    "name": "Conv_0",
                    "pid": 1,
                    "tid": 1,
                    "ts": 1500,
                    "dur": 6000,
                    "args": {"provider": "OpenVINOExecutionProvider"},
                },
                {
                    "ph": "X",
                    "cat": "Session",
                    "name": "model_run",
                    "pid": 1,
                    "tid": 1,
                    "ts": 15000,
                    "dur": 10000,
                },
                {
                    "ph": "X",
                    "cat": "Node",
                    "name": "Conv_0",
                    "pid": 1,
                    "tid": 1,
                    "ts": 15500,
                    "dur": 6000,
                    "args": {"provider": "OpenVINOExecutionProvider"},
                },
            ]
        ),
        encoding="utf-8",
    )
    qnn_csv = tmp_path / "qnn.csv"
    qnn_csv.write_text("Msg,Unit,Time (us)\nConv_0,HTP,4500\n", encoding="utf-8")
    ov_sum, ov_pf = summarize.summarize_onnx(
        [ort_json],
        platform="linux-x86_64",
        backend="onnx-openvino",
        model="span",
        placement_info={"nodes": 10, "cpu_nodes": 1, "cpu_heavy": []},
        npu_busy_us=12000,
        qnn_csv_path=qnn_csv,
    )
    assert ov_sum.tiles == 2
    assert ov_sum.accel_busy_pct == pytest.approx(50.0, abs=0.5)
    assert "9/10 ops (1 CPU fallback)" in ov_sum.placement
    assert ov_sum.extra["qnn"]["qnn_htp_us"] == 4500.0
    assert len(ov_pf) == 4

    # nsys SQLite
    sq_path = tmp_path / "nsys.sqlite"
    conn = sqlite3.connect(str(sq_path))
    conn.execute("CREATE TABLE StringIds (id INTEGER PRIMARY KEY, value TEXT)")
    conn.execute(
        "CREATE TABLE CUPTI_ACTIVITY_KIND_KERNEL (start INTEGER, end INTEGER, shortName INTEGER, streamId INTEGER)"
    )
    conn.execute(
        "CREATE TABLE CUPTI_ACTIVITY_KIND_MEMCPY (start INTEGER, end INTEGER, copyKind INTEGER, bytes INTEGER, streamId INTEGER)"
    )
    conn.execute("CREATE TABLE NVTX_EVENTS (start INTEGER, end INTEGER, text TEXT)")
    conn.execute("INSERT INTO StringIds VALUES (1, 'span_conv_fp16')")
    conn.execute("INSERT INTO NVTX_EVENTS VALUES (0, 20000000, 'tile=0')")
    conn.execute("INSERT INTO NVTX_EVENTS VALUES (5000000, 15000000, 'write|tile=0')")
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_MEMCPY VALUES (1000000, 2000000, 1, 1000000, 7)")
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL VALUES (2000000, 5000000, 1, 7)")
    conn.execute(
        "INSERT INTO CUPTI_ACTIVITY_KIND_MEMCPY VALUES (15000000, 17000000, 2, 4000000, 7)"
    )
    conn.commit()
    conn.close()

    nsys_sum, nsys_pf = summarize.summarize_nsys_sqlite(sq_path, model="span", tiles=1)
    assert nsys_sum.window_ms == pytest.approx(20.0, abs=0.1)
    assert nsys_sum.accel_busy_pct == pytest.approx(30.0, abs=0.5)
    assert "1.00 H2D + 4.00 D2H MB" in nsys_sum.copies_per_tile
    assert nsys_sum.gap_attribution and "write|tile=0" in nsys_sum.gap_attribution[0]["source"]
    assert any(e["cat"] == "cuda_kernel" for e in nsys_pf)

    # rocprofv3 CSV + telemetry
    rp_dir = tmp_path / "rocprof"
    rp_dir.mkdir()
    (rp_dir / "results_kernel_trace.csv").write_text(
        "Start_Timestamp,End_Timestamp,Kernel_Name\n1000000,6000000,conv0\n20000000,25000000,conv1\n",
        encoding="utf-8",
    )
    (rp_dir / "results_memory_copy_trace.csv").write_text(
        "Start_Timestamp,End_Timestamp,Direction,Size\n500000,1000000,HtoD,1048576\n",
        encoding="utf-8",
    )
    tel_csv = tmp_path / "telemetry.csv"
    with tel_csv.open("w", newline="", encoding="utf-8") as handle:
        w = csv.DictWriter(handle, fieldnames=["t", "busy", "vram_used_mb", "power_avg_w"])
        w.writeheader()
        w.writerow({"t": "1.0", "busy": "40", "vram_used_mb": "512", "power_avg_w": "85.0"})
    rp_sum, _ = summarize.summarize_rocprofv3(rp_dir, model="span", tiles=2, telemetry_csv=tel_csv)
    assert rp_sum.tiles == 2
    assert rp_sum.kernels_or_encoders_per_tile == 1.0
    assert rp_sum.memory_peak_mb == 512.0


# ---------------------------------------------------------------------------
# ROCm sysfs collector + ONNX wrapper + Apple MPS pause guard
# ---------------------------------------------------------------------------
def test_rocm_sysfs_collector_on_mock_tree(tmp_path):
    drm = tmp_path / "drm"
    dev = drm / "card0" / "device"
    hw = dev / "hwmon" / "hwmon0"
    kfd = tmp_path / "kfd"
    kfd_node = kfd / "kfd" / "topology" / "nodes" / "1"
    kfd_proc = kfd / "kfd" / "proc" / "4242"
    proc = tmp_path / "proc" / "4242"
    for d in (hw, kfd_node, kfd_proc, proc):
        d.mkdir(parents=True)

    (dev / "vendor").write_text("0x1002\n")
    (dev / "gpu_busy_percent").write_text("42\n")
    (dev / "mem_busy_percent").write_text("15\n")
    (dev / "mem_info_vram_used").write_text(str(512 * 1024 * 1024) + "\n")
    (hw / "power1_average").write_text("95000000\n")
    (hw / "temp1_input").write_text("52000\n")
    (hw / "temp2_input").write_text("60000\n")
    (hw / "freq1_input").write_text("2100000000\n")
    (kfd_node / "gpu_id").write_text("54321\n")
    (kfd_proc / "vram_54321").write_text(str(256 * 1024 * 1024) + "\n")
    (proc / "comm").write_text("python\n")

    # Minimal gpu_metrics v1.3 struct (120 bytes)
    gm = bytearray(120)
    gm[2] = 1
    gm[3] = 3
    struct.pack_into("<6H3HH", gm, 4, 50, 58, 55, 0, 0, 0, 42, 15, 0, 95)
    (dev / "gpu_metrics").write_bytes(bytes(gm))

    found_dev, found_gid = rocm.discover_amd_gpu(0, sys_class_drm=drm, sys_class_kfd=kfd)
    assert found_dev == dev and found_gid == "54321"

    collector = rocm.SysfsTelemetryCollector(
        found_dev,
        tmp_path / "tel.csv",
        kfd_gpu_id=found_gid,
        sys_class_kfd=kfd,
        proc_root=tmp_path / "proc",
    )
    snap = collector.sample_once()
    assert snap["busy"] == 42
    assert snap["vram_used_mb"] == 512
    assert snap["power_avg_w"] == 95.0
    assert snap["gm_t_hot"] == 58
    assert "4242:python:256" in snap["kfd_vram"]


def test_onnx_ep_wrapper_retains_ort_profile(tmp_path, monkeypatch):
    # The backend runs in this test process: its audit hook can never be removed again and its
    # cache variables would outlive tmp_path, so both stay inside this test. The hook itself is
    # tested in a child process above.
    for key in (
        "LOCALSR_COREML_CACHE",
        "LOCALSR_ONNX_GATE_CACHE",
        "LOCALSR_WORK_DIR",
        "LOCALSR_SPEED_TABLE",
        "LOCALSR_MODEL_DIR",
    ):
        monkeypatch.setenv(key, "")
    hooks: list[str] = []
    monkeypatch.setattr(onnx_ep, "install_audit_hook", lambda: hooks.append("installed"))
    out_dir = workload.validate_out_dir(tmp_path / "onnx")
    workload.redirect_cache_env(out_dir)
    summary = onnx_ep.run_onnx_backend(
        out_dir=out_dir,
        backend="onnx-cpu",
        device_str="onnx-cpu",
        model_arg="synthetic-span",
        tile_size=64,
        halo=8,
        wait_tiles=1,
        active_tiles=2,
        keep_raw=True,
    )
    assert summary.backend == "onnx-cpu"
    assert summary.tiles == 2
    assert (out_dir / "summary.json").is_file()
    assert (out_dir / "trace.json.gz").is_file()
    assert (out_dir / "placement.json").is_file()
    assert list((out_dir / "raw").glob("ort_profile_*.json"))
    assert hooks == ["installed"]


def test_apple_mps_reduction_workaround_and_default_off(monkeypatch):
    import inspect

    import torch

    sig = inspect.signature(apple.run_apple_backend)
    assert sig.parameters["mps_op_signposts"].default is False

    events: list[str] = []
    fake_prof = SimpleNamespace(
        start=lambda mode="interval", wait_until_completed=False: events.append(f"start:{mode}"),
        stop=lambda: events.append("stop"),
    )
    monkeypatch.setattr(torch.mps, "profiler", fake_prof)

    orig_all = torch.Tensor.all
    try:
        apple.install_mps_profiler_reduction_workaround()
        torch.mps.profiler.start(mode="interval")
        t = torch.ones(2048, dtype=torch.bool)
        assert bool(t.all())
        assert events == ["start:interval"]
        torch.mps.profiler.stop()
        assert events == ["start:interval", "stop"]
    finally:
        torch.Tensor.all = orig_all  # type: ignore[method-assign]


def test_src_has_no_scripts_trace_imports():
    offenders: list[str] = []
    for py_file in (REPO_ROOT / "src").rglob("*.py"):
        if "vendor" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8", errors="replace")
        if "scripts.trace" in text or "scripts/trace" in text or "__LOCALSR_TRACE__" in text:
            offenders.append(str(py_file.relative_to(REPO_ROOT)))
    assert offenders == []
