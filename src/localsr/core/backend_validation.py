"""Validate runtime identity without claiming unperformed GPU hardware tests."""

import platform
import sys
from pathlib import Path

# The backends whose x64 Windows and Linux locks pin onnxruntime-ep-openvino (Intel GPUs and
# NPUs through ONNX Runtime). tests/test_onnx_runtime.py checks this against the locks.
OPENVINO_BACKENDS = frozenset({"cpu", "directml", "cuda", "amd-rocm"})


def openvino_expected(backend: str) -> bool:
    """Whether this edition ships the OpenVINO plugin, so a build without it is broken."""
    return (
        backend.lower() in OPENVINO_BACKENDS
        and sys.platform in {"win32", "linux"}
        and platform.machine().lower() in {"x86_64", "amd64"}
    )


def probe(backend: str) -> dict[str, object]:
    import torch

    from localsr.core.edition import is_legacy_apple_silicon_macos

    legacy_mac = is_legacy_apple_silicon_macos()
    result: dict[str, object] = {
        "backend": backend,
        "hardware_tested": False,
        "torch_version": torch.__version__,
        "cuda_version": torch.version.cuda,
        "hip_version": torch.version.hip,
        "mps_is_built": (
            False if legacy_mac else bool(getattr(torch.backends.mps, "is_built", lambda: False)())
        ),
        "mps_is_available_on_builder": (
            False
            if legacy_mac
            else bool(getattr(torch.backends.mps, "is_available", lambda: False)())
        ),
        "xpu_module_present": hasattr(torch, "xpu"),
        "xpu_runtime_version": getattr(torch.version, "xpu", None),
    }
    normalized = backend.lower()
    if normalized == "cpu":
        if (
            torch.version.cuda is not None
            or torch.version.hip is not None
            or "+xpu" in torch.__version__
            or result["xpu_runtime_version"] is not None
        ):
            raise RuntimeError(f"CPU artifact contains a GPU torch build: {result}")
    elif normalized == "cuda":
        if torch.version.cuda is None:
            raise RuntimeError(f"CUDA artifact lacks a CUDA torch runtime: {result}")
    elif normalized == "amd-rocm":
        if torch.version.hip is None:
            raise RuntimeError(f"ROCm artifact lacks a HIP torch runtime: {result}")
        if sys.platform == "win32":
            # The Windows edition also carries the DirectML fallback (core/gpu_fallback.py).
            import onnxruntime as ort

            from localsr.core.windows_rocm import runtime_check

            problems = runtime_check(torch, ort)
            if problems:
                raise RuntimeError(f"Windows ROCm artifact is incomplete: {problems} {result}")
            _check_windows_gpu_fallback(result, "rocm", "Windows ROCm")
    elif normalized == "intel-xpu":
        xpu_build = "+xpu" in torch.__version__ or result["xpu_runtime_version"] is not None
        result["xpu_build"] = xpu_build
        if not xpu_build:
            raise RuntimeError(f"Intel artifact lacks an XPU torch runtime: {result}")
        if getattr(sys, "frozen", False):
            from localsr.core.xpu_runtime import verify_bundled_runtime

            result.update(verify_bundled_runtime(Path(sys._MEIPASS), str(torch.__version__)))
        # Tests stand in a bare namespace for sys; a real interpreter always has platform.
        if getattr(sys, "platform", None) == "win32":
            _check_windows_gpu_fallback(result, "xpu", "Intel XPU")
    elif normalized == "directml":
        import onnx
        import onnxruntime as ort

        ort.disable_telemetry_events()
        result["onnx_version"] = onnx.__version__
        result["onnxruntime_version"] = ort.__version__
        result["onnxruntime_module"] = str(Path(ort.__file__).resolve())
        result["onnx_providers"] = ort.get_available_providers()
        if "DmlExecutionProvider" not in result["onnx_providers"]:
            raise RuntimeError(f"DirectML artifact lacks its ONNX execution provider: {result}")
        if torch.version.cuda is not None or torch.version.hip is not None:
            raise RuntimeError(f"DirectML artifact must include CPU Torch: {result}")
    elif normalized == "qnn":
        import onnx
        import onnxruntime as ort

        ort.disable_telemetry_events()
        result["onnx_version"] = onnx.__version__
        result["onnxruntime_version"] = ort.__version__
        result["onnxruntime_module"] = str(Path(ort.__file__).resolve())
        _check_qnn_plugin(result)
        result["onnx_providers"] = ort.get_available_providers()
        if "DmlExecutionProvider" in result["onnx_providers"]:
            raise RuntimeError(f"QNN artifact must not include DirectML ONNX Runtime: {result}")
        if "QNNExecutionProvider" not in result["onnx_providers"] and "qnn_devices" not in result:
            raise RuntimeError(f"QNN artifact lacks its ONNX execution provider: {result}")
        if torch.version.cuda is not None or torch.version.hip is not None:
            raise RuntimeError(f"QNN artifact must include CPU Torch: {result}")
    elif normalized == "mps":
        result["mps_backend_module_present"] = hasattr(torch.backends, "mps")
        if not result["mps_backend_module_present"] or not result["mps_is_built"]:
            raise RuntimeError(f"Torch lacks a built MPS backend: {result}")
    else:
        raise ValueError(f"Unknown backend: {backend}")
    if normalized in OPENVINO_BACKENDS:
        _check_openvino_plugin(result, required=openvino_expected(normalized))
    sample = torch.ones((1, 1, 5, 5), device="cpu")
    kernel = torch.ones((1, 1, 3, 3), device="cpu")
    if float(torch.nn.functional.conv2d(sample, kernel).sum()) != 81.0:
        raise RuntimeError("Packaged Torch CPU inference failed")
    result["cpu_inference_verified"] = True
    result["runtime_verified"] = True
    return result


def _check_windows_gpu_fallback(result: dict[str, object], route: str, label: str) -> None:
    """A Windows edition with its own GPU route (Intel XPU, AMD ROCm) carries DirectML for
    GPUs that route cannot run on (core/gpu_fallback.py).

    Both must load in the one engine, and without a working GPU of the route (a CI runner
    has none) the device list must still come up, ending in DirectML or the CPU rather than
    an error. Which GPUs it lists depends on the machine, so they are recorded.
    """
    import onnxruntime as ort

    from localsr.core.hardware import get_capability_report

    ort.disable_telemetry_events()
    result["onnxruntime_version"] = ort.__version__
    result["onnx_providers"] = ort.get_available_providers()
    if "DmlExecutionProvider" not in result["onnx_providers"]:
        raise RuntimeError(f"{label} artifact lacks its DirectML fallback: {result}")
    report = get_capability_report()
    devices = [str(device["id"]) for device in report["devices"]]
    result["devices"] = devices
    result["gpu_fallback"] = report.get("gpu_fallback")
    if not devices or devices[-1] != "cpu":
        raise RuntimeError(f"{label} artifact lists no CPU fallback: {result}")
    if not any(device.get("type") == route for device in report["devices"]):
        fallback = report.get("gpu_fallback")
        target = fallback["fallback_device_id"] if fallback else "cpu"
        if target not in devices:
            raise RuntimeError(f"{label} artifact falls back to a missing device: {result}")
        result["fallback_device"] = target


def _check_openvino_plugin(result: dict[str, object], *, required: bool) -> None:
    """Where the build ships the OpenVINO plugin, its library must load, and an edition whose
    lock pins it (``required``) fails without it. Which devices it then lists depends on the
    machine (a GitHub runner lists none), so they are recorded, not required; the packaged
    engine's devices are checked on real hardware."""
    import importlib.util

    if importlib.util.find_spec("onnxruntime_ep_openvino") is None:
        if required:
            raise RuntimeError(f"The OpenVINO plugin is missing from this edition: {result}")
        return
    import onnxruntime as ort

    from localsr.core.openvino_devices import EP_NAME, plugin_registered

    if not plugin_registered():
        from localsr.core import openvino_devices

        result["openvino_error"] = openvino_devices.registration_error
        raise RuntimeError(f"The bundled OpenVINO plugin could not be registered: {result}")
    devices = sorted(
        str(device.device.type).rsplit(".", 1)[-1]
        for device in ort.get_ep_devices()
        if device.ep_name == EP_NAME
    )
    result["openvino_devices"] = devices


def _check_qnn_plugin(result: dict[str, object]) -> None:
    """Where the build ships the standalone QNN plugin, it must register cleanly."""
    import importlib.util

    if importlib.util.find_spec("onnxruntime_qnn") is None:
        return
    import onnxruntime as ort

    from localsr.core import qnn_devices

    if not qnn_devices.plugin_registered():
        result["qnn_error"] = qnn_devices.registration_error
        raise RuntimeError(f"The bundled QNN plugin could not be registered: {result}")
    devices = sorted(
        str(device.device.type).rsplit(".", 1)[-1]
        for device in ort.get_ep_devices()
        if device.ep_name == qnn_devices.EP_NAME
    )
    result["qnn_devices"] = devices
