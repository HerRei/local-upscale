"""Regression tests for Arrow Lake-S / Intel XPU & OpenVINO iGPU fixes (lane 527)."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
import torch
import torch.nn.functional as F
from torch import nn
from torch.utils._python_dispatch import TorchDispatchMode

from localsr.core import hardware, inference
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.tile_statistics import TileStatistics


class _OpRecorder(TorchDispatchMode):
    def __init__(self) -> None:
        super().__init__()
        self.ops: list[object] = []

    def __torch_dispatch__(self, func, types, args=(), kwargs=None):
        self.ops.append(func)
        return func(*args, **(kwargs or {}))


class _GroupNormNet(nn.Module):
    def __init__(self, channels: int = 16, groups: int = 4) -> None:
        super().__init__()
        torch.manual_seed(7)
        self.conv_in = nn.Conv2d(3, channels, 3, padding=1)
        self.norm_affine = nn.GroupNorm(groups, channels, eps=1e-5, affine=True)
        self.norm_plain = nn.GroupNorm(groups, channels, eps=1e-5, affine=False)
        self.conv_out = nn.Conv2d(channels, 3, 3, padding=1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        y = self.conv_in(x)
        y = self.norm_affine(y)
        y = torch.relu(y)
        y = self.norm_plain(y)
        return (x + 0.1 * self.conv_out(y)).clamp(0, 1)


@pytest.mark.parametrize(
    ("shape", "num_groups", "affine", "dtype", "non_contiguous"),
    [
        ((1, 16, 17, 23), 4, True, torch.float32, False),
        ((2, 32, 8, 12), 8, True, torch.float32, False),
        ((1, 16, 16, 16), 1, True, torch.float32, False),
        ((1, 16, 16, 16), 16, False, torch.float32, False),
        ((2, 12, 15, 9), 3, False, torch.float32, True),
        ((2, 8, 16), 4, True, torch.float32, False),
        ((1, 12, 4, 5, 6), 3, True, torch.float32, False),
        ((1, 32, 16, 20), 8, True, torch.float16, False),
        ((2, 16, 13, 19), 4, False, torch.float16, False),
        ((1, 24, 10, 14), 6, True, torch.float16, True),
    ],
)
def test_group_norm_primitive_matches_f_group_norm_without_native_op(
    shape: tuple[int, ...],
    num_groups: int,
    affine: bool,
    dtype: torch.dtype,
    non_contiguous: bool,
) -> None:
    from localsr.core.xpu_group_norm import group_norm_primitive

    gen = torch.Generator().manual_seed(1234)
    channels = shape[1]
    x = torch.randn(shape, generator=gen, dtype=torch.float32) * 2.5 + 0.3
    if dtype == torch.float16:
        x = x.half()
    if non_contiguous and x.dim() == 4:
        x = x.permute(0, 1, 3, 2)
        assert not x.is_contiguous()

    weight = (
        (torch.randn(channels, generator=gen, dtype=torch.float32) * 0.5 + 1.0).to(dtype)
        if affine
        else None
    )
    bias = (
        (torch.randn(channels, generator=gen, dtype=torch.float32) * 0.25).to(dtype)
        if affine
        else None
    )

    if dtype == torch.float16:
        expected = F.group_norm(
            x.float(),
            num_groups,
            weight.float() if weight is not None else None,
            bias.float() if bias is not None else None,
            eps=1e-5,
        ).half()
    else:
        expected = F.group_norm(x, num_groups, weight, bias, eps=1e-5)

    with _OpRecorder() as recorder:
        actual = group_norm_primitive(x, num_groups, weight, bias, eps=1e-5)

    assert torch.ops.aten.native_group_norm.default not in recorder.ops
    assert actual.dtype == dtype
    assert actual.shape == x.shape
    max_diff = (actual.float() - expected.float()).abs().max().item()
    tol = 1e-5 if dtype == torch.float32 else 1e-3
    assert max_diff < tol, f"max abs diff {max_diff} >= {tol}"


def test_xpu_routed_model_bypasses_native_group_norm_and_matches_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Loading a GroupNorm model on ``xpu:0`` replaces native GroupNorm with primitive ops."""
    net = _GroupNormNet()
    ref = _GroupNormNet()
    ref.load_state_dict(net.state_dict())
    ref.eval()

    model_info = NormalizedModelInfo(
        architecture="RealPLKSR",
        scale=1,
        in_channels=3,
        out_channels=3,
        tiling_supported=True,
        half_supported=True,
        size_requirements_min=1,
        size_requirements_mult=1,
        filename="realplksr_x4.safetensors",
        warnings=[],
    )

    class _FakeAdapter:
        def load(self, path, device, precision):
            # Keep tensors on CPU so the test runs on hosts without physical XPU hardware,
            # while InferenceEngine routes the model with device.type == "xpu".
            return net.eval(), None

        def release(self):
            pass

    monkeypatch.setattr(inference, "_resolve_torch_device", lambda _d: torch.device("xpu", 0))
    monkeypatch.setattr(inference, "_apply_gpu_memory_limit", lambda _dev, _safe: None)
    monkeypatch.setattr(inference, "_clear_gpu_memory_limit", lambda _dev: None)
    monkeypatch.setattr(
        inference.torch,
        "xpu",
        SimpleNamespace(
            is_available=lambda: True,
            current_device=lambda: 0,
            empty_cache=lambda: None,
        ),
        raising=False,
    )

    engine = InferenceEngine(_FakeAdapter())
    device, precision = engine.load_model(
        "realplksr_x4.safetensors", "xpu:0", "fp32", model_info, safe_memory=False
    )
    assert device.type == "xpu"
    assert precision == torch.float32

    probe = torch.rand(1, 3, 24, 24)
    with _OpRecorder() as ref_rec, torch.no_grad():
        expected = ref(probe)
    assert torch.ops.aten.native_group_norm.default in ref_rec.ops

    with _OpRecorder() as xpu_rec, torch.no_grad():
        actual = engine.active_model(probe)
    assert torch.ops.aten.native_group_norm.default not in xpu_rec.ops
    assert (actual - expected).abs().max().item() < 1e-5

    # Reloading the same module on CPU restores native GroupNorm.
    monkeypatch.setattr(inference, "_resolve_torch_device", lambda _d: torch.device("cpu"))
    engine.load_model("realplksr_x4.safetensors", "cpu", "fp32", model_info, safe_memory=False)
    with _OpRecorder() as cpu_rec, torch.no_grad():
        cpu_out = engine.active_model(probe)
    assert torch.ops.aten.native_group_norm.default in cpu_rec.ops
    assert (cpu_out - expected).abs().max().item() < 1e-6


def test_xpu_tile_statistics_shared_group_norm_never_calls_native_group_norm() -> None:
    """Shared tile statistics (denoise_realplksr_1x) on XPU stays free of native_group_norm."""
    from localsr.core.xpu_group_norm import configure_xpu_group_norm

    xpu_net = _GroupNormNet().eval()
    ref_net = _GroupNormNet().eval()
    ref_net.load_state_dict(xpu_net.state_dict())

    assert configure_xpu_group_norm(xpu_net, enabled=True) == 2

    xpu_stats = TileStatistics(xpu_net)
    ref_stats = TileStatistics(ref_net)

    tile_a = torch.rand(1, 3, 16, 16)
    tile_b = torch.rand(1, 3, 16, 16) * 0.5 + 0.25

    with _OpRecorder() as rec, torch.no_grad():
        # LOCAL mode
        out_local = xpu_net(tile_a)
        # COLLECTING mode
        xpu_stats.collect()
        out_collect_a = xpu_net(tile_a)
        out_collect_b = xpu_net(tile_b)
        assert xpu_stats.freeze()
        # FROZEN mode
        out_frozen = xpu_net(tile_a)
        xpu_stats.local()

    assert torch.ops.aten.native_group_norm.default not in rec.ops

    with torch.no_grad():
        ref_local = ref_net(tile_a)
        ref_stats.collect()
        ref_collect_a = ref_net(tile_a)
        ref_collect_b = ref_net(tile_b)
        assert ref_stats.freeze()
        ref_frozen = ref_net(tile_a)
        ref_stats.local()

    assert (out_local - ref_local).abs().max().item() < 1e-5
    assert (out_collect_a - ref_collect_a).abs().max().item() < 1e-5
    assert (out_collect_b - ref_collect_b).abs().max().item() < 1e-5
    assert (out_frozen - ref_frozen).abs().max().item() < 1e-5


@pytest.mark.parametrize(
    "message",
    [
        "error: in kernel 'typeinfo name for at::native::xpu::GNFusedForwardSmallFunctor"
        "<c10::BFloat16, float, 32, 4, 2, int>': bf conversion instruction not supported!\n"
        "error: backend compiler failed build.",
        "ZE_RESULT_ERROR_MODULE_BUILD_FAILURE",
        "PI_ERROR_BUILD_PROGRAM_FAILURE",
        "UR_RESULT_ERROR_PROGRAM_BUILD_FAILURE",
        "CL_BUILD_PROGRAM_FAILURE",
        "Native API failed. Native API returns: 2013265921 (ZE_RESULT_ERROR_MODULE_BUILD_FAILURE)",
        "Native API failed. Native API returns: -42 (PI_ERROR_INVALID_BINARY)",
    ],
)
def test_worker_restarts_after_sticky_level_zero_or_sycl_build_error(message: str) -> None:
    """Poisoned libze_intel_gpu.so / SYCL build failures must set restart_required."""
    from localsr.worker.server import _device_lost, _note_device_lost

    try:
        try:
            raise RuntimeError(message)
        except RuntimeError as sticky:
            raise RuntimeError("tile failed") from sticky
    except RuntimeError as wrapped:
        assert _device_lost(wrapped) is True
        assert _note_device_lost(wrapped, "xpu:0") is True


def test_ordinary_xpu_oom_does_not_restart_worker() -> None:
    from localsr.worker.server import _device_lost

    assert _device_lost(RuntimeError("XPU out of memory. Tried to allocate 2.00 GiB")) is False


def test_integrated_xpu_derives_free_memory_from_shared_system_ram(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Arrow Lake-S Level Zero reports ~1.41 GiB pool free out of 27.95 GiB shared RAM."""
    gib = 1024**3
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (30 * gib, 19 * gib))
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(hardware, "_detect_openvino", lambda devices, avail: None)
    monkeypatch.setattr(
        hardware.torch,
        "xpu",
        SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 2,
            mem_get_info=lambda idx: (
                (1_511_497_728, 30_014_844_928) if idx == 0 else (1_511_497_728, 8 * gib)
            ),
            get_device_properties=lambda idx: SimpleNamespace(
                name="Intel(R) Graphics" if idx == 0 else "Intel(R) Arc A380",
                has_fp16=True,
                is_integrated_gpu=(idx == 0),
            ),
        ),
        raising=False,
    )

    report = hardware.get_capability_report()
    by_id = {d["id"]: d for d in report["devices"]}

    igpu = by_id["xpu:0"]
    assert igpu["is_integrated"] is True
    assert igpu["total_memory"] == 30_014_844_928
    assert igpu["free_memory"] == (19 * gib) // 2
    assert igpu["recommended_tile_sizes"] == [64, 128, 192, 256]

    # Discrete XPU keeps its raw VRAM free reading.
    dgpu = by_id["xpu:1"]
    assert dgpu["is_integrated"] is False
    assert dgpu["free_memory"] == 1_511_497_728
    assert dgpu["recommended_tile_sizes"] == [64]

    # get_memory_snapshot matches the integrated shared-memory budget.
    snap = hardware.get_memory_snapshot("xpu:0")
    assert snap["device_free_memory"] == (19 * gib) // 2
    assert snap["device_total_memory"] == 30_014_844_928

    # Integrated XPU free memory never exceeds reported total_memory.
    monkeypatch.setattr(hardware, "_system_memory", lambda: (64 * gib, 60 * gib))
    capped = next(d for d in hardware.get_capability_report()["devices"] if d["id"] == "xpu:0")
    assert capped["free_memory"] == 30_014_844_928


def test_openvino_integrated_gpu_caps_recommended_tile_sizes_to_128(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenVINO iGPU caps recommended_tile_sizes to <= 128 to prevent i915 fence timeouts."""
    from localsr.core import openvino_devices

    gib = 1024**3
    monkeypatch.setattr(openvino_devices, "npu_devices", lambda: [])
    monkeypatch.setattr(
        openvino_devices,
        "gpu_devices",
        lambda: [
            {
                "key": "8680677d060000000002000000000000",
                "name": "Intel(R) Graphics (iGPU)",
                "integrated": True,
                "total_memory": 30 * gib,
                "max_allocation": 4 * gib,
                "luid": "20cc4f2663550000",
                "device_id": "0x7d67",
                "architecture": "GPU: vendor=0x8086 arch=v12.70.4",
                "plugin_version": "1.8.1",
                "ep_device": object(),
            },
            {
                "key": "8680a056080000000003000000000000",
                "name": "Intel(R) Arc(TM) A770 Graphics (dGPU)",
                "integrated": False,
                "total_memory": 16 * gib,
                "max_allocation": 4 * gib,
                "luid": "30cc4f2663550000",
                "device_id": "0x56a0",
                "architecture": "GPU: vendor=0x8086 arch=v12.55.8",
                "plugin_version": "1.8.1",
                "ep_device": object(),
            },
        ],
    )
    devices: list[dict] = []
    hardware._detect_openvino(devices, 18 * gib)
    by_id = {d["id"]: d for d in devices}

    igpu = by_id["openvino:8680677d060000000002000000000000"]
    assert igpu["is_integrated"] is True
    assert igpu["recommended_tile_sizes"] == [64, 128]

    dgpu = by_id["openvino:8680a056080000000003000000000000"]
    assert dgpu["is_integrated"] is False
    assert dgpu["recommended_tile_sizes"] == [64, 128, 192, 256]


def test_openvino_integrated_gpu_caps_runtime_tile_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """process_image and process_frame cap OpenVINO integrated GPU tiles to 128 px."""
    from localsr.core import openvino_devices
    from localsr.core.onnx_runtime import OnnxRoute

    ep = object()
    monkeypatch.setattr(
        openvino_devices,
        "device_for",
        lambda key: {
            "key": key,
            "kind": "GPU",
            "name": "Intel(R) Graphics (iGPU)" if key == "igpu" else "Intel(R) Arc A770 (dGPU)",
            "integrated": (key == "igpu"),
            "device_id": "0x7d67",
            "architecture": "GPU",
            "plugin_version": "1.8.1",
            "driver": "drv-1",
            "ep_device": ep,
        },
    )
    igpu_route = inference._onnx_route("openvino:igpu")
    dgpu_route = inference._onnx_route("openvino:dgpu")
    assert igpu_route is not None and igpu_route.integrated is True
    assert dgpu_route is not None and dgpu_route.integrated is False

    class _DummyOnnxModel(nn.Module):
        def __init__(self, route: OnnxRoute) -> None:
            super().__init__()
            self.route = route

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return x

    class _DummyDescriptor:
        def __init__(self, route: OnnxRoute) -> None:
            self.model = _DummyOnnxModel(route)

        def __call__(self, x: torch.Tensor) -> torch.Tensor:
            return self.model(x)

        def prepare_tiles(self, tile_size: int, halo: int, frame=None) -> None:
            pass

    model_info = NormalizedModelInfo(
        architecture="SPAN",
        scale=1,
        in_channels=3,
        out_channels=3,
        tiling_supported=True,
        half_supported=False,
        size_requirements_min=1,
        size_requirements_mult=1,
        filename="span_x4.pth",
        warnings=[],
    )

    class _FakeOnnxAdapter:
        def load(self, path, device, precision, onnx_route=None):
            return _DummyDescriptor(onnx_route), None

        def release(self):
            pass

    engine = InferenceEngine(_FakeOnnxAdapter())
    img = torch.rand(3, 256, 256)

    igpu_sizes: list[int] = []
    writer = engine.process_image(
        img_data={"tensor": img},
        model_info=model_info,
        model_path="span_x4.pth",
        device_str="openvino:igpu",
        precision_str="fp32",
        tile_size=256,
        halo=16,
        cancel_event=threading.Event(),
        progress_callback=lambda _done, _total, size: igpu_sizes.append(size),
        safe_memory=False,
    )
    writer.cleanup()
    assert igpu_sizes and set(igpu_sizes) == {128}

    # Video path caps integrated OpenVINO GPU tiles to 128 px as well.
    frame_sizes: list[int] = []
    out_frame = engine.process_frame(
        img_tensor=img,
        model_info=model_info,
        tile_size=256,
        halo=16,
        cancel_event=threading.Event(),
        progress_callback=lambda _done, _total, size: frame_sizes.append(size),
        safe_memory=False,
    )
    assert out_frame.shape == (3, 256, 256)
    assert frame_sizes and set(frame_sizes) == {128}

    from types import SimpleNamespace

    from localsr.core import benchmark_v4

    prepared = []
    monkeypatch.setattr(
        _DummyDescriptor,
        "prepare_tiles",
        lambda self, tile_size, *args, **kwargs: prepared.append(tile_size),
    )
    benchmark_v4.score_frame(
        engine,
        img,
        model_info,
        SimpleNamespace(tile_size=256),
        torch.device("cpu"),
        threading.Event(),
    )
    assert prepared and set(prepared) == {256}
    frame_sizes.clear()
    engine.process_frame(
        img_tensor=img,
        model_info=model_info,
        tile_size=256,
        halo=16,
        cancel_event=threading.Event(),
        progress_callback=lambda _done, _total, size: frame_sizes.append(size),
        safe_memory=False,
        pinned_tile=True,
    )
    assert frame_sizes and set(frame_sizes) == {256}
    igpu_sizes.clear()
    writer = engine.process_image(
        img_data={"tensor": img},
        model_info=model_info,
        model_path="span_x4.pth",
        device_str="openvino:igpu",
        precision_str="fp32",
        tile_size=256,
        halo=16,
        cancel_event=threading.Event(),
        progress_callback=lambda _done, _total, size: igpu_sizes.append(size),
        safe_memory=False,
        pinned_tile=True,
    )
    writer.cleanup()
    assert igpu_sizes and set(igpu_sizes) == {256}

    # Discrete OpenVINO GPU keeps the requested 256 px tile size.
    dgpu_sizes: list[int] = []
    writer = engine.process_image(
        img_data={"tensor": img},
        model_info=model_info,
        model_path="span_x4.pth",
        device_str="openvino:dgpu",
        precision_str="fp32",
        tile_size=256,
        halo=16,
        cancel_event=threading.Event(),
        progress_callback=lambda _done, _total, size: dgpu_sizes.append(size),
        safe_memory=False,
    )
    writer.cleanup()
    assert dgpu_sizes and set(dgpu_sizes) == {256}
