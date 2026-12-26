from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import backend_wheelhouse
from prepare_engine_payload import prepare
from release_targets import ROOT, targets, validate_manifest

from localsr.core import video_engines


def test_engine_payload_streams_bounded_parts_with_exact_contents(tmp_path: Path):
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "localsr-worker.exe").write_bytes(bytes(range(256)) * 8)
    (engine / "_internal").mkdir()
    (engine / "_internal/runtime.dll").write_bytes(b"native-runtime")
    manifest = json.loads(
        prepare(engine, tmp_path / "parts", "cuda.engine", part_bytes=41).read_text()
    )
    assert len(manifest["parts"]) > 1
    archive = bytearray()
    for part in manifest["parts"]:
        data = (tmp_path / "parts" / part["filename"]).read_bytes()
        assert len(data) == part["size"] <= 41
        assert hashlib.sha256(data).hexdigest() == part["sha256"]
        archive.extend(data)
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(archive))) as tar:
        contents = {member.name: tar.extractfile(member).read() for member in tar}
    assert contents == {
        p.relative_to(engine).as_posix(): p.read_bytes() for p in engine.rglob("*") if p.is_file()
    }
    assert manifest["file_count"] == 2
    assert manifest["unpacked_bytes"] == sum(map(len, contents.values()))


def test_wheelhouse_reuse_verifies_files_and_invalidates_changed_locks(tmp_path: Path, monkeypatch):
    lock = tmp_path / "lock.txt"
    lock.write_text("demo==1\n")
    calls = []

    def build(command, **kwargs):
        calls.append(command)
        stage = Path(command[command.index("--wheel-dir") + 1])
        with zipfile.ZipFile(stage / "demo-1-py3-none-any.whl", "w") as wheel:
            wheel.writestr("demo-1.dist-info/METADATA", "Name: demo\nVersion: 1\n")

    monkeypatch.setattr(backend_wheelhouse.subprocess, "run", build)
    cache = tmp_path / "cache"
    path, _ = backend_wheelhouse.prepare(lock, cache, "test")
    assert backend_wheelhouse.prepare(lock, cache, "test")[0] == path
    assert len(calls) == 1
    with (path / "demo-1-py3-none-any.whl").open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(ValueError, match="digest"):
        backend_wheelhouse.prepare(lock, cache, "test")
    lock.write_text("demo==1\n# new reviewed inputs\n")
    assert backend_wheelhouse.prepare(lock, cache, "test")[0] != path
    assert len(calls) == 2


def test_registry_covers_all_backends():
    entries = targets()
    assert {(t["platform"], t["backend"]) for t in entries} == {
        ("windows", "CPU"),
        ("windows", "CUDA"),
        ("windows", "DirectML"),
        ("windows", "AMD-ROCm"),
        ("linux", "CPU"),
        ("linux", "CUDA"),
        ("linux", "AMD-ROCm"),
        ("linux", "Intel-XPU"),
        ("windows", "Intel-XPU"),
        ("macos", "MPS"),
        ("macos", "CPU"),
    }
    xpu = next(t for t in entries if t["id"] == "linux-x86_64-xpu")
    assert xpu["tier"] == "B"
    assert xpu["labs"] is True
    assert xpu["update"] == {"backend": "xpu", "kind": "native"}
    windows_rocm = next(t for t in entries if t["id"] == "windows-x86_64-rocm")
    assert windows_rocm["tier"] == "B"
    assert windows_rocm["labs"] is True
    assert windows_rocm["external_engine"] is True
    assert windows_rocm["update"] == {"backend": "rocm", "kind": "native"}
    windows_xpu = next(t for t in entries if t["id"] == "windows-x86_64-xpu")
    assert (windows_xpu["tier"], windows_xpu["labs"], windows_xpu["index"]) == ("B", True, "xpu")
    assert windows_xpu["update"] == {"backend": "xpu", "kind": "native"}
    intel_mac = next(t for t in entries if t["id"] == "macos-x86_64-cpu")
    assert intel_mac["tier"] == "B"
    assert intel_mac["labs"] is True
    assert intel_mac["update"] == {"backend": "cpu", "kind": "native"}
    # Windows ARM64 QNN stays in the source while its runtime terms remain withheld.
    registry = json.loads((ROOT / "ci" / "tauri-targets.json").read_text())
    assert [t["backend"] for t in registry["withheld_targets"]] == ["QNN"]
    manifest = json.loads((ROOT / "ci" / "tauri-release-artifacts.json").read_text())
    validate_manifest(manifest)
    manifest["artifacts"].pop()
    with pytest.raises(ValueError, match="every target"):
        validate_manifest(manifest)


@pytest.mark.parametrize("flavor", ["cu126", "rocm7.2", "xpu"])
def test_installed_cpu_probe_rejects_gpu_runtime_identity(flavor: str, monkeypatch):
    import torch

    from localsr.core.backend_validation import probe

    monkeypatch.setattr(torch, "__version__", f"2.13.0+{flavor}")
    monkeypatch.setattr(torch.version, "cuda", "12.6" if flavor == "cu126" else None)
    monkeypatch.setattr(torch.version, "hip", "7.2" if flavor == "rocm7.2" else None)
    with pytest.raises(RuntimeError, match="CPU artifact contains a GPU"):
        probe("CPU")


@pytest.mark.parametrize(
    "lock_path", sorted((ROOT / "requirements/locks").glob("*.txt")), ids=lambda path: path.stem
)
def test_backend_locks_satisfy_kandinsky_vsr_runtime(lock_path, monkeypatch):
    # Exercise the actual runtime version gate against each lock's metadata.
    # CUDA/ROCm can run KVSR; the other modern locks share the Diffusers runtime.
    # Intel macOS is permanently frozen at PyTorch 2.2.2, where KVSR is deliberately unavailable.
    versions = dict(re.findall(r"^(torch|diffusers|gguf)==([^\s;]+)", lock_path.read_text(), re.M))

    def locked_version(package):
        if package not in versions:
            raise video_engines.PackageNotFoundError(package)
        return versions[package]

    monkeypatch.setattr(video_engines, "version", locked_version)
    issue = video_engines.kandinsky_vsr_runtime_issue()
    if lock_path.stem == "macos-x86_64-cpu":
        assert issue is not None and "PyTorch" in issue, versions
    else:
        assert issue is None, versions


def test_macos_intel_backend_lock_exists_and_pins_torch22_stack(monkeypatch, tmp_path: Path):
    import lock_backend_requirements

    source_in = ROOT / "requirements/backend-macos-intel.in"
    assert source_in.is_file(), f"missing {source_in}"
    in_text = source_in.read_text(encoding="utf-8")
    for pin in (
        "torch==2.2.2",
        "torchvision==0.17.2",
        "numpy==1.26.4",
        "onnxruntime==1.23.2",
        "rawpy==0.25.1",
        "rotary-embedding-torch==0.8.9",
        "av==18.1.1",
    ):
        assert pin in in_text, f"{source_in.name} missing {pin}"

    lock_path = ROOT / "requirements/locks/macos-x86_64-cpu.txt"
    assert lock_path.is_file(), f"missing {lock_path}"
    lock_text = lock_path.read_text(encoding="utf-8")
    assert "--hash=sha256:" in lock_text
    assert "--extra-index-url https://download.pytorch.org/whl/" not in lock_text
    for pin in (
        "\ntorch==2.2.2 ",
        "\ntorchvision==0.17.2 ",
        "\nnumpy==1.26.4 ",
        "\nonnxruntime==1.23.2 ",
        "\nrawpy==0.25.1 ",
        "\nrotary-embedding-torch==0.8.9 ",
        "\nav==18.1.1 ",
        "\nopencv-python-headless==4.10.0.84 ",
    ):
        assert pin in lock_text, f"{lock_path.name} missing {pin.strip()}"
    for forbidden in (
        "coremltools==",
        "mlx==",
        "onnxruntime-directml==",
        "onnxruntime-ep-openvino==",
        "onnxruntime-qnn==",
    ):
        assert forbidden not in lock_text, f"{lock_path.name} must not include {forbidden}"

    # Verify lock_backend_requirements.py resolves macos-x86_64-cpu for x86_64-apple-darwin.
    commands: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        commands.append(list(cmd))
        out_path = Path(cmd[cmd.index("--output-file") + 1])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("--index-url https://pypi.org/simple\n\ntorch==2.2.2 \\\n")

    monkeypatch.setattr(lock_backend_requirements, "ROOT", tmp_path)
    monkeypatch.setattr(
        lock_backend_requirements.subprocess, "check_output", lambda *a, **k: "uv 0.14.0"
    )
    monkeypatch.setattr(lock_backend_requirements.subprocess, "run", fake_run)
    monkeypatch.setattr(
        sys, "argv", ["lock_backend_requirements.py", "--target", "macos-x86_64-cpu"]
    )
    lock_backend_requirements.main()
    assert len(commands) == 1
    cmd = commands[0]
    assert (
        "--python-platform" in cmd
        and cmd[cmd.index("--python-platform") + 1] == "x86_64-apple-darwin"
    )
    assert "requirements/backend-macos-intel.in" in cmd
    assert (
        "--override" in cmd
        and cmd[cmd.index("--override") + 1] == "requirements/backend-macos-intel.in"
    )
    assert "--torch-backend" not in cmd
    written = (tmp_path / "requirements/locks/macos-x86_64-cpu.txt").read_text(encoding="utf-8")
    assert written.startswith("# Generated by scripts/lock_backend_requirements.py; uv 0.14.0.\n")
    assert "download.pytorch.org" not in written


def test_backend_locks_have_the_named_torch_flavor_and_native_dependencies():
    release_targets = targets()
    release_targets.append(
        {"id": "windows-arm64-qnn", "platform": "windows", "backend": "QNN", "index": "cpu"}
    )
    for target in release_targets:
        if target["platform"] == "macos" or target.get("engine_target"):
            continue  # The .deb ships its engine target's worker, checked under that id.
        lock = (ROOT / "requirements/locks" / f"{target['id']}.txt").read_text()
        flavor = "cpu" if target["backend"] in {"DirectML", "QNN"} else target["index"]
        if target["id"] == "windows-x86_64-rocm":
            # AMD's ROCm 10.2.0 build for Windows, with the DirectML edition's ONNX Runtime.
            assert "\ntorch==2.15.0+rocm10.2.0 " in lock
            assert "\ntorchvision==0.29.2+rocm10.2.0 " in lock
            assert "\nonnxruntime-directml==1.24.4 " in lock
            assert "--extra-index-url https://stable.repo.amd.com/rocm/whl-next/" in lock
        elif target["backend"] == "AMD-ROCm":
            assert f"\ntorch==2.13.0+{flavor} " in lock
            assert f"\ntorchvision==0.28.0+{flavor} " in lock
        elif target["backend"] == "QNN":
            assert "\ntorch==2.13.0+cpu " in lock
            assert "\ntorchvision==0.28.0+8fb8771 " in lock
        elif target["id"] == "linux-x86_64-cuda12-legacy":
            # The newest PyTorch with CUDA 12 kernels for Pascal and Volta (sm_60, sm_70).
            assert "\ntorch==2.14.1+cu126 " in lock
            assert "\ntorchvision==0.29.1+cu126 " in lock
        else:
            assert f"\ntorch==2.15.0+{flavor} " in lock
            assert f"\ntorchvision==0.29.2+{flavor} " in lock
        assert "--hash=sha256:" in lock
        if target["backend"] == "DirectML" or target["id"] == "windows-x86_64-rocm":
            assert "onnxruntime-directml==1.24.4" in lock
            assert "onnx==1.22.0" in lock
            assert "ml-dtypes==0.5.4" in lock
            assert "numpy==1.26.4" in lock
            assert "torch-directml==" not in lock
            # Both ONNX Runtime wheels install the same package; plain ORT would replace
            # DirectML's. The OpenVINO plugin registers into the DirectML build.
            assert "\nonnxruntime==" not in lock
            assert "onnxruntime-ep-openvino==1.8.1" in lock
        elif target["backend"] == "QNN":
            # Snapdragon NPU standalone plugin requires base onnxruntime and cannot coexist
            # with onnxruntime-directml or x86-only OpenVINO.
            assert "onnxruntime==1.31.1" in lock
            assert "onnxruntime-qnn==2.9.0" in lock
            assert "onnx==1.23.2" in lock
            assert "onnxruntime-directml" not in lock
            assert "onnxruntime-ep-openvino" not in lock
        elif target["backend"] != "Intel-XPU":
            # The other distributed editions also support Intel NPUs. ONNX Runtime
            # lists them on Linux only from 1.28 on (/sys/class/accel).
            assert "onnxruntime==1.31.1" in lock
            assert "onnxruntime-ep-openvino==1.8.1" in lock
            assert "onnxruntime-directml" not in lock
        if target["id"] == "linux-x86_64-cuda":
            assert "nvidia-cublas==" in lock
            assert "nvidia-cuda-runtime==13.2." in lock
            assert "nvidia-cudnn-cu13==9.26.0.51" in lock
        if target["id"] == "linux-x86_64-xpu":
            assert "intel-sycl-rt==" in lock


def _elf(machine: int = 62, elf_class: int = 2) -> bytes:
    header = bytearray(20)
    header[:4] = b"\x7fELF"
    header[4] = elf_class
    header[18:20] = machine.to_bytes(2, "little")
    return bytes(header)


def test_the_engine_prefers_a_newer_host_cpp_runtime(tmp_path, monkeypatch):
    from localsr.worker import host_runtime
    from localsr.worker.host_runtime import prefer_newer_host_runtime

    # The test process may already hold its own copies; the frozen engine does not.
    monkeypatch.setattr(host_runtime, "_already_loaded", lambda name: False)
    bundle, host, legacy = tmp_path / "bundle", tmp_path / "host", tmp_path / "lib32"
    for directory in (bundle, host, legacy):
        directory.mkdir()
    (bundle / "libstdc++.so.6").write_bytes(_elf() + b"\x00GLIBCXX_3.4.29\x00GLIBCXX_3.4.30\x00")
    (bundle / "libgcc_s.so.1").write_bytes(_elf() + b"\x00GCC_3.0\x00GCC_12.0.0\x00")
    (host / "libgcc_s.so.1").write_bytes(_elf() + b"\x00GCC_3.0\x00GCC_14.0.0\x00")
    (host / "libstdc++.so.6").write_bytes(_elf() + b"\x00GLIBCXX_3.4.34\x00")
    # A 32-bit copy earlier in the search order is passed over, not a reason to give up.
    (legacy / "libstdc++.so.6").write_bytes(
        _elf(machine=3, elf_class=1) + b"\x00GLIBCXX_3.4.36\x00"
    )
    directories = (str(legacy), str(host))
    loaded = []
    assert prefer_newer_host_runtime(bundle, directories, loaded.append) == [
        str(host / "libgcc_s.so.1"),
        str(host / "libstdc++.so.6"),
    ]
    assert loaded == [str(host / "libgcc_s.so.1"), str(host / "libstdc++.so.6")]

    # A newer host libstdc++ brings the host's libgcc_s along even at the same version.
    (host / "libstdc++.so.6").write_bytes(_elf() + b"\x00GLIBCXX_3.4.34\x00")
    (host / "libgcc_s.so.1").write_bytes(_elf() + b"\x00GCC_3.0\x00GCC_12.0.0\x00")
    loaded.clear()
    assert prefer_newer_host_runtime(bundle, directories, loaded.append) == [
        str(host / "libgcc_s.so.1"),
        str(host / "libstdc++.so.6"),
    ]

    # An older or equal host runtime leaves the bundled one in place.
    (host / "libstdc++.so.6").write_bytes(_elf() + b"\x00GLIBCXX_3.4.28\x00")
    (host / "libgcc_s.so.1").write_bytes(_elf() + b"\x00GCC_12.0.0\x00")
    loaded.clear()
    assert prefer_newer_host_runtime(bundle, directories, loaded.append) == []
    assert loaded == []


def test_the_entrypoint_settles_the_cpp_runtime_before_importing_the_engine():
    source = (ROOT / "packaging" / "worker_entrypoint.py").read_text()
    assert source.index("prefer_newer_host_runtime()") < source.index("localsr.worker.cli")
