# TensorRT acceleration (NVIDIA GPUs)

The optional pack accelerates supported PULSE image models with NVIDIA
TensorRT FP16. It requires the LocalSR CUDA edition on an x86-64 Windows or
Linux PC with an NVIDIA Turing or newer GPU and a compatible CUDA 13 driver.

1. Open **Settings → Performance**, underneath **Hardware**.
2. Read the NVIDIA TensorRT SDK agreement and the wheel Software License
   Agreement linked there. Tick the acceptance box only if you agree and have
   the age and authority required by the agreements.
3. Choose **Agree and install**. LocalSR retrieves the pinned TensorRT
   10.16.1.11 CUDA 13 libraries and Python bindings from NVIDIA. The download
   is about 1.9 GB on Windows or 3.7 GB on Linux. Additional free space is
   required to unpack the wheels and cache compiled engines.

Use Automatic or FP16 precision with PULSE. The first supported tile size
needs engine preparation and a pixel comparison with PyTorch. Later jobs can
reuse the compiled engine for the same model, shape, GPU, driver and runtime
version without an internet connection. LocalSR uses its usual PyTorch path
if the pack is absent, the model or precision is unsupported, or the
acceleration check fails. A native driver fault can require the worker to
restart before fallback.

Choose **Remove** in the same Settings entry to free the pack and its compiled
engine cache. LocalSR stops the worker during changes so loaded NVIDIA
libraries can be removed on Windows.

The TensorRT licence is personal and non-transferable. A portable copy keeps
the pack in `LocalSR-Data/next/nvidia-pack`, so remove it
(**Settings → Performance → Remove**) before giving the folder to someone else.
The pack runs locally only and must never be offered from a server.

NVIDIA and TensorRT are trademarks of NVIDIA Corporation. LocalSR is not
affiliated with or endorsed by NVIDIA.

See [licensing details](licensing-nvidia.md) for the terms and distribution
policy.
