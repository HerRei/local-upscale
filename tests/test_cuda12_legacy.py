"""The Linux CUDA 12 (Legacy) edition: NVIDIA Pascal and Volta (sm_60, sm_61, sm_70) on Linux.

The main CUDA edition's CUDA 13.2 build starts at Turing (sm_75). This edition pins PyTorch
2.14.1, the newest release with CUDA 12.6 wheels, whose arch list still has sm_60 and sm_70.
"""

from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_nvshmem  # noqa: E402
import prepare_engine_payload  # noqa: E402
import release_targets  # noqa: E402

LEGACY = "linux-x86_64-cuda12-legacy"
LOCK = ROOT / "requirements/locks" / f"{LEGACY}.txt"


def _legacy() -> dict:
    return release_targets.target(LEGACY)


def test_the_registry_has_the_legacy_edition_as_a_linux_labs_target() -> None:
    entry = _legacy()
    assert entry["platform"] == "linux" and entry["architecture"] == "x86_64"
    assert entry["backend"] == "CUDA" and entry["index"] == "cu126"
    assert release_targets.target_tier(entry) == "B" and entry["labs"] is True
    assert entry["update"] == {"backend": "cuda12", "kind": "native"}
    assert release_targets.platform_key(entry) == "linux-x86_64-cuda12-native"
    assert entry["suffix"] == "Linux-CUDA12-Legacy-x86_64.AppImage"
    # Its first release reviews only the files the main CUDA edition never shipped.
    assert entry["review_baseline"] == "linux-x86_64-cuda"
    labs = release_targets.matrix("linux", "1.2.3-beta", tier="B")["include"]
    assert LEGACY in [item["id"] for item in labs]
    assert LEGACY not in [
        item["id"] for item in release_targets.matrix("linux", "1.2.3-beta", tier="A")["include"]
    ]
    # Its own feed entry, never the main CUDA edition's.
    assert LEGACY in [item["id"] for item in release_targets.optional_feed_targets()]
    files = release_targets.update_files(entry, "1.2.3-beta")
    assert files["package"] == "LocalSR-v1.2.3-beta-Linux-CUDA12-Legacy-x86_64.AppImage"
    env = release_targets.update_environment(LEGACY, "0" * 40)
    assert env["LOCALSR_UPDATE_BACKEND"] == "cuda12"
    assert env["LOCALSR_BUILD_LABS"] == "1"


def test_the_legacy_lock_pins_torch_2_14_1_with_cuda_12_6_wheels() -> None:
    text = LOCK.read_text(encoding="utf-8")
    assert "\n--extra-index-url https://download.pytorch.org/whl/cu126\n" in text
    for pin in (
        "\ntorch==2.14.1+cu126 ",
        "\ntorchvision==0.29.1+cu126 ",
        "\nnvidia-cuda-runtime-cu12==12.6.77 ",
        "\nnvidia-cudnn-cu12==9.10.2.21 ",
        "\nnvidia-nvjitlink-cu12==12.6.85 ",
        "\nnvidia-nvshmem-cu12==3.4.5 ",
        "\ncuda-toolkit==12.6.3 ",
        "\nonnxruntime==1.31.1 ",
        "\nonnxruntime-ep-openvino==1.8.1 ",
    ):
        assert pin in text, pin
    assert "+cu132" not in text and "-cu13==" not in text
    assert text.count("--hash=sha256:") > 100


def test_the_lock_script_resolves_the_legacy_edition_from_its_own_torch_pins(
    monkeypatch, tmp_path: Path
) -> None:
    import lock_backend_requirements

    commands: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        commands.append(list(cmd))
        out = Path(cmd[cmd.index("--output-file") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("--index-url https://pypi.org/simple\n")

    monkeypatch.setattr(lock_backend_requirements, "ROOT", tmp_path)
    monkeypatch.setattr(
        lock_backend_requirements.subprocess, "check_output", lambda *a, **k: "uv 0.14.0"
    )
    monkeypatch.setattr(lock_backend_requirements.subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["lock_backend_requirements.py", "--target", LEGACY])
    lock_backend_requirements.main()
    (cmd,) = commands
    assert "requirements/backend-cuda12-legacy.in" in cmd
    assert "requirements/backend-modern.in" not in cmd
    assert cmd[cmd.index("--torch-backend") + 1] == "cu126"
    pins = (ROOT / "requirements/backend-cuda12-legacy.in").read_text(encoding="utf-8")
    assert "torch==2.14.1\n" in pins and "torchvision==0.29.1\n" in pins


def test_the_cuda12_nvshmem_pin_builds_the_same_apache_release_with_cuda_12_6() -> None:
    main_pin = build_nvshmem.load_pin()
    pin = build_nvshmem.load_pin(ROOT / "packaging/linux/nvshmem-cu12.json")
    assert build_nvshmem.validate_pin(pin) == []
    for key in ("version", "tag", "commit", "url", "sha256", "licence", "marker", "prefix"):
        assert pin[key] == main_pin[key], key
    assert pin["replaces_wheel"] == "nvidia-nvshmem-cu12==3.4.5"
    assert "\nnvidia-nvshmem-cu12==3.4.5 " in LOCK.read_text(encoding="utf-8")
    assert pin["cuda"]["home"] == "/usr/local/cuda-12.6"
    assert all(package.split("=")[0].endswith("-12-6") for package in pin["cuda"]["packages"])
    assert "-DCMAKE_CUDA_ARCHITECTURES=70-real;80-real;89-real;90" in pin["cmake_args"]


def test_a_build_names_its_pin_and_the_checks_follow_it(tmp_path: Path) -> None:
    cu12 = ROOT / "packaging/linux/nvshmem-cu12.json"
    out = tmp_path / "stage"
    (out / "source").mkdir(parents=True)
    # No copy of a pin: the default pin (the main CUDA edition's).
    assert build_nvshmem.replaced_distribution(out) == "nvidia-nvshmem-cu13"
    (out / "source" / "nvshmem.json").write_bytes(cu12.read_bytes())
    assert build_nvshmem.stage_pin(out) == build_nvshmem.load_pin(cu12)
    assert build_nvshmem.replaced_distribution(out) == "nvidia-nvshmem-cu12"
    # A copy that is no repository pin is checked against the default one.
    edited = dict(build_nvshmem.load_pin(cu12), tag="v9.9.9-0")
    (out / "source" / "nvshmem.json").write_text(json.dumps(edited), encoding="utf-8")
    assert build_nvshmem.stage_pin(out) == build_nvshmem.load_pin()


def test_the_build_refuses_a_pin_outside_the_repository(tmp_path: Path) -> None:
    other = tmp_path / "nvshmem.json"
    other.write_text((ROOT / "packaging/linux/nvshmem-cu12.json").read_text(), encoding="utf-8")
    with pytest.raises(SystemExit):
        build_nvshmem.main(["--pin", str(other), "version"])


def test_the_engine_payload_of_the_legacy_edition_names_its_own_backend() -> None:
    assert "CUDA12" in prepare_engine_payload.BACKENDS
    assert prepare_engine_payload._resolve_target_for("CUDA12", "linux", "x86_64")["id"] == LEGACY
    assert (
        prepare_engine_payload._resolve_target_for("CUDA", "linux", "x86_64")["id"]
        == "linux-x86_64-cuda"
    )


@pytest.mark.parametrize(
    ("argv", "architectures", "expected"),
    [
        ([], ["sm_120", "sm_90"], 0),
        (["sm_60", "sm_70"], ["sm_50", "sm_60", "sm_70", "sm_75", "sm_80", "sm_86", "sm_90"], 0),
        (["sm_60", "sm_70"], ["sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"], 1),
        (["sm_60", "sm_70"], ["sm_60", "sm_75"], 1),
    ],
)
def test_the_worker_checks_the_architectures_its_edition_needs(
    monkeypatch, argv, architectures, expected
) -> None:
    from localsr.worker.cli import main

    monkeypatch.setattr(sys, "argv", ["worker", "--check-cuda-arch", *argv])
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(cuda=SimpleNamespace(get_arch_list=lambda: architectures)),
    )
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == expected


# ----- Pascal and Volta precision --------------------------------------------------------------


def _fake_cards(monkeypatch: pytest.MonkeyPatch, cards: dict[int, tuple[str, int, int]]) -> None:
    """Pretend torch sees these NVIDIA cards (name, major, minor), with a CUDA 12.6 arch list."""
    state = {"current": 0}

    @contextmanager
    def _on_device(dev):
        previous = state["current"]
        state["current"] = dev if isinstance(dev, int) else (torch.device(dev).index or 0)
        try:
            yield
        finally:
            state["current"] = previous

    def properties(index=None):
        idx = state["current"] if index is None else index
        idx = idx if isinstance(idx, int) else (torch.device(idx).index or 0)
        name, major, minor = cards[idx]
        return SimpleNamespace(name=name, major=major, minor=minor, is_integrated=0)

    monkeypatch.setattr(torch.version, "hip", None, raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: len(cards))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: state["current"])
    monkeypatch.setattr(torch.cuda, "device", _on_device)
    monkeypatch.setattr(torch.cuda, "get_device_properties", properties)
    monkeypatch.setattr(
        torch.cuda,
        "get_device_capability",
        lambda idx=None: (properties(idx).major, properties(idx).minor),
    )
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _index=None: (6 * 1024**3, 8 * 1024**3))
    monkeypatch.setattr(
        torch.cuda,
        "get_arch_list",
        lambda: ["sm_50", "sm_60", "sm_70", "sm_75", "sm_80", "sm_86", "sm_90"],
    )
    monkeypatch.setattr(
        torch.cuda, "_check_bf16_tensor_supported", lambda idx: False, raising=False
    )


def test_fast_fp16_is_every_card_but_pascal_gp10x_and_maxwell() -> None:
    from localsr.core.cuda_policy import fp16_is_fast

    assert fp16_is_fast((6, 0))  # Tesla P100: twice its FP32 rate
    assert not fp16_is_fast((6, 1))  # GeForce GTX 10xx, Titan Xp, Tesla P4/P40: 1/64
    assert fp16_is_fast((7, 0))  # Volta tensor cores
    assert fp16_is_fast((7, 5)) and fp16_is_fast((8, 9)) and fp16_is_fast((12, 0))
    assert not fp16_is_fast((5, 2))  # Maxwell has no FP16 arithmetic


def test_the_capability_report_says_gtx_10xx_has_no_usable_fp16(monkeypatch) -> None:
    from localsr.core import hardware

    _fake_cards(
        monkeypatch,
        {0: ("NVIDIA GeForce GTX 1080", 6, 1), 1: ("Tesla P100-PCIE-16GB", 6, 0)},
    )
    monkeypatch.setattr(hardware, "mps_usable", lambda: False)
    report = hardware.get_capability_report()
    cuda = {device["id"]: device for device in report["devices"] if device["type"] == "cuda"}
    assert cuda["cuda:0"]["supports_fp16"] is False
    assert cuda["cuda:1"]["supports_fp16"] is True


def test_an_explicit_fp16_request_runs_fp32_on_a_gtx_10xx(monkeypatch) -> None:
    from localsr.core.inference import resolve_precision

    _fake_cards(
        monkeypatch,
        {0: ("NVIDIA GeForce GTX 1080", 6, 1), 1: ("Tesla V100-SXM2-16GB", 7, 0)},
    )
    assert resolve_precision("fp16", "cuda", "ESRGAN", True, device_index=0) == (
        torch.float32,
        False,
    )
    assert resolve_precision("fp16", "cuda", "ESRGAN", True, device_index=1) == (
        torch.float16,
        False,
    )


def test_bf16_models_fall_back_to_fp32_not_fp16_on_a_gtx_10xx(monkeypatch) -> None:
    from localsr.core.cuda_precision import choose_cuda_bf16_dtype

    _fake_cards(
        monkeypatch,
        {
            0: ("NVIDIA GeForce GTX 1080 Ti", 6, 1),
            1: ("Tesla P100-PCIE-16GB", 6, 0),
            2: ("Tesla V100-SXM2-16GB", 7, 0),
        },
    )
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=True, env={}) == torch.float32
    assert choose_cuda_bf16_dtype("cuda:1", fp16_safe=True, env={}) == torch.float16
    assert choose_cuda_bf16_dtype("cuda:2", fp16_safe=True, env={}) == torch.float16
    # Never BF16 on Pascal or Volta: no BF16 hardware, and no emulation on them either.
    for index in (0, 1, 2):
        assert (
            choose_cuda_bf16_dtype(
                f"cuda:{index}", fp16_safe=False, allow_emulated_bf16=True, env={}
            )
            == torch.float32
        )


def test_flashvsr_and_rife_take_fp16_only_where_it_is_fast(monkeypatch) -> None:
    from localsr.core.cuda_tuning import (
        CudaDeviceInfo,
        classify_cuda_arch,
        select_cuda_flashvsr_dtype,
        select_cuda_rife_half,
    )

    def gpu(capability):
        return CudaDeviceInfo(
            capability=capability,
            arch_class=classify_cuda_arch(capability),
            free_vram_bytes=8 * 1024**3,
            total_vram_bytes=11 * 1024**3,
        )

    assert select_cuda_flashvsr_dtype(info=gpu((6, 1))) == torch.float32
    assert select_cuda_flashvsr_dtype(info=gpu((6, 0))) == torch.float16
    assert select_cuda_flashvsr_dtype(info=gpu((7, 0))) == torch.float16
    assert select_cuda_flashvsr_dtype(info=gpu((8, 9))) == torch.bfloat16
    assert select_cuda_rife_half(info=gpu((6, 1))) is False
    assert select_cuda_rife_half(info=gpu((6, 0))) is True
    assert select_cuda_rife_half(info=gpu((7, 0))) is True


def test_the_cuda_12_worker_offers_no_tensorrt_cu13_pack(monkeypatch):
    # The pack's TensorRT wheels are built for CUDA 13; the legacy worker's torch is CUDA 12.
    from types import SimpleNamespace

    from localsr.core import nvidia_pack

    monkeypatch.setattr(nvidia_pack.sys, "version_info", (3, 11, 9))
    monkeypatch.setattr(nvidia_pack.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(nvidia_pack.sys, "platform", "linux")
    monkeypatch.setitem(
        nvidia_pack.sys.modules, "torch", SimpleNamespace(version=SimpleNamespace(cuda="13.2"))
    )
    assert [wheel.package for wheel in nvidia_pack.platform_wheels()] == [
        "tensorrt-cu13-libs",
        "tensorrt-cu13-bindings",
    ]
    monkeypatch.setitem(
        nvidia_pack.sys.modules, "torch", SimpleNamespace(version=SimpleNamespace(cuda="12.6"))
    )
    assert nvidia_pack.platform_wheels() == ()


@pytest.mark.parametrize(
    "baseline",
    ["linux-x86_64-cuda12-legacy", "windows-x86_64-cuda", "linux-x86_64-cpu-deb", "no-such-target"],
)
def test_a_review_baseline_must_be_another_native_target_of_the_same_platform(
    tmp_path: Path, monkeypatch, baseline: str
) -> None:
    registry = json.loads(release_targets.REGISTRY.read_text(encoding="utf-8"))
    for entry in registry["targets"]:
        if entry["id"] == LEGACY:
            entry["review_baseline"] = baseline
    path = tmp_path / "targets.json"
    path.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setattr(release_targets, "REGISTRY", path)
    with pytest.raises(ValueError, match="review_baseline"):
        release_targets.targets()
