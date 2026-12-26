"""A small CPU run of every bundled native library, for the check on processors without AVX2.

``localsr-worker --cpu-smoke REPORT.json`` (or ``python -m localsr.core.cpu_smoke
REPORT.json`` from source) runs NumPy, Pillow, OpenCV, ONNX Runtime and PyTorch on tiny
inputs, then a 2x SPAN model with random weights through the engine on a 64x64 photo on
the CPU. Each step prints its name before it starts, so when the processor meets an
instruction it does not have and the process dies (SIGILL), the last line names the
library. CI runs it under ``qemu-x86_64 -cpu Nehalem``, a processor without AVX
(``scripts/smoke_pre_avx2.py``). The report also records what PyTorch and NumPy saw of the
processor, which shows that the run was really on one without AVX2.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

STEPS = ("numpy", "pillow", "opencv", "onnxruntime", "torch", "engine")


def _numpy() -> None:
    import numpy as np

    values = np.random.default_rng(0).random((96, 96))
    product = values @ values.T
    spectrum = np.fft.rfft2(values)
    singular = np.linalg.svd(values[:24, :24], compute_uv=False)
    assert np.isfinite(product).all() and np.isfinite(spectrum).all() and singular[0] > 0


def _pillow() -> None:
    import numpy as np
    from PIL import Image

    pixels = (np.random.default_rng(1).random((32, 48, 3)) * 255).astype(np.uint8)
    for fmt in ("PNG", "JPEG", "WEBP"):
        buffer = io.BytesIO()
        Image.fromarray(pixels).resize((64, 96), Image.Resampling.LANCZOS).save(buffer, fmt)
        buffer.seek(0)
        assert Image.open(buffer).convert("RGB").size == (64, 96)


def _opencv() -> None:
    import cv2
    import numpy as np

    pixels = (np.random.default_rng(2).random((32, 48, 3)) * 255).astype(np.uint8)
    larger = cv2.resize(pixels, (96, 64), interpolation=cv2.INTER_CUBIC)
    blurred = cv2.GaussianBlur(cv2.cvtColor(larger, cv2.COLOR_RGB2YCrCb), (5, 5), 1.2)
    ok, encoded = cv2.imencode(".png", blurred)
    assert ok and cv2.imdecode(encoded, cv2.IMREAD_COLOR).shape == (64, 96, 3)


def _onnxruntime() -> None:
    import numpy as np
    import onnx
    import onnxruntime as ort
    from onnx import TensorProto, helper, numpy_helper

    weights = np.random.default_rng(3).standard_normal((4, 3, 3, 3)).astype(np.float32)
    graph = helper.make_graph(
        [
            helper.make_node("Conv", ["x", "w"], ["c"], pads=[1, 1, 1, 1]),
            helper.make_node("Relu", ["c"], ["y"]),
        ],
        "cpu-smoke",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 3, 32, 32])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 4, 32, 32])],
        [numpy_helper.from_array(weights, "w")],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=9)
    onnx.checker.check_model(model)
    ort.disable_telemetry_events()
    session = ort.InferenceSession(model.SerializeToString(), providers=["CPUExecutionProvider"])
    sample = np.random.default_rng(4).random((1, 3, 32, 32)).astype(np.float32)
    (output,) = session.run(None, {"x": sample})
    assert output.shape == (1, 4, 32, 32) and np.isfinite(output).all()


def _torch() -> None:
    import torch

    generator = torch.Generator().manual_seed(5)
    image = torch.rand((1, 3, 48, 48), generator=generator)
    weight = torch.rand((8, 3, 3, 3), generator=generator)
    features = torch.nn.functional.conv2d(image, weight, padding=1)
    product = features.flatten(1) @ features.flatten(1).T
    resized = torch.nn.functional.interpolate(image, scale_factor=2, mode="bicubic")
    assert torch.isfinite(product).all() and resized.shape == (1, 3, 96, 96)


def _engine() -> None:
    import torch
    from safetensors.torch import save_file
    from spandrel.architectures.SPAN.__arch.span import SPAN

    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    torch.manual_seed(6)
    network = SPAN(num_in_ch=3, num_out_ch=3, upscale=2, feature_channels=16).eval()
    with torch.no_grad():
        # Small weights keep the random model's output in range, past the engine's checks.
        for parameter in network.parameters():
            parameter.mul_(0.05)
    with tempfile.TemporaryDirectory(prefix="localsr-cpu-smoke-") as folder:
        path = str(Path(folder) / "span-2x-random.safetensors")
        save_file({key: value.contiguous() for key, value in network.state_dict().items()}, path)
        adapter = ModelAdapter(allow_unverified_checkpoints=True)
        info = adapter.inspect(path)
        engine = InferenceEngine(adapter)
        image = torch.rand((3, 64, 64), generator=torch.Generator().manual_seed(7))
        writer = engine.process_image(
            {"tensor": image},
            info,
            path,
            "cpu",
            "fp32",
            64,
            8,
            threading.Event(),
            lambda *_: None,
            temporary_directory=folder,
        )
        try:
            output = writer.get_array()
        finally:
            writer.close()
        assert tuple(output.shape)[-2:] == (128, 128), output.shape
        engine.release_model()


_RUNS: dict[str, Callable[[], None]] = {
    "numpy": _numpy,
    "pillow": _pillow,
    "opencv": _opencv,
    "onnxruntime": _onnxruntime,
    "torch": _torch,
    "engine": _engine,
}


def processor() -> dict[str, object]:
    """What PyTorch and NumPy saw of the processor."""
    seen: dict[str, object] = {}
    try:
        import torch

        seen["torch_cpu_capability"] = torch.backends.cpu.get_cpu_capability()
    except (ImportError, AttributeError, RuntimeError):
        pass
    try:
        from numpy.core._multiarray_umath import __cpu_features__

        seen["numpy_avx2"] = bool(__cpu_features__.get("AVX2"))
        seen["numpy_avx"] = bool(__cpu_features__.get("AVX"))
        seen["numpy_sse42"] = bool(__cpu_features__.get("SSE42"))
    except ImportError:
        pass
    return seen


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: --cpu-smoke REPORT.json", file=sys.stderr)
        return 2
    report: dict[str, object] = {"steps": {}}
    for name in STEPS:
        print(f"cpu-smoke step: {name}", flush=True)
        started = time.perf_counter()
        _RUNS[name]()
        report["steps"][name] = round(time.perf_counter() - started, 2)
    report["processor"] = processor()
    Path(args[0]).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("cpu-smoke: all steps passed", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
