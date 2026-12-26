"""Collect ONNX Runtime provider binaries, limited to the licensed release routes."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs

binaries = [
    (source, destination)
    for source, destination in collect_dynamic_libs("onnxruntime")
    if "providers_tensorrt" not in Path(source).name.lower()
]
