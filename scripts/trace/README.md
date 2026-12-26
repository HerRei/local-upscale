# LocalSR Dev-Only Tracing Kit

Unified cross-platform profiler for Apple GPU/Neural Engine, AMD ROCm, NVIDIA CUDA, Intel OpenVINO (NPU/iGPU), Windows DirectML, Qualcomm Snapdragon QNN, and CPU.

Everything in `scripts/trace/` is strictly **dev-only**:
- Never imported by `src/localsr/` or `packaging/` (zero bytes in release builds).
- Never reads, lists, or writes `~/Library/Caches/LocalSR*`, `~/Library/Application Support/LocalSR*`, or `~/Pictures`.
- Every run redirects `LOCALSR_COREML_CACHE`, `LOCALSR_ONNX_GATE_CACHE`, `LOCALSR_WORK_DIR`, `LOCALSR_SPEED_TABLE`, and `LOCALSR_MODEL_DIR` inside `--out`, and refuses an `--out` inside the repo, `~/Library`, or `~/Pictures`.
- Enforces `sys.addaudithook` blocking network calls and forbidden user directories.
- Writes `<out>/summary.json`, `<out>/summary.md`, and `<out>/trace.json.gz` (loadable directly at [ui.perfetto.dev](https://ui.perfetto.dev/)).

## Quick One-Liners (Non-Root / Non-Admin Unless Noted)

All runs use `--wait 2 --active 8` steady tiles by default and delete raw trace intermediates unless `--keep-raw` is passed. On this Mac, run heavy GPU/ANE captures through `with-gpu.sh`.

### Apple Silicon (macOS): Core ML (Neural Engine / Core ML GPU)
```bash
../Notes/070-work/with-gpu.sh .venv/bin/python scripts/trace/run.py \
  --backend apple-coreml --coreml-unit CPU_AND_NE --model synthetic-span \
  --tile 512 --wait 2 --active 8 --out /tmp/trace-ane
```
- Uses bounded `xcrun xctrace record` (`--instrument "Neural Engine" --instrument "Core ML" --instrument "GPU" --instrument "os_signpost" --window 8s --time-limit 25s`), compiled `shims/signpost.c`, `MLComputePlan`, and `proc_pid_rusage` v6.
- Add `--coreml-unit CPU_AND_GPU` to profile Core ML GPU execution.
- Add `--no-xctrace` for zero-temp-disk `IOReport` (`ANE0`/`GPUPH` residency) + `MLComputePlan` + `rusage` mode.
- Add `--energy` / `--amc` to sample `AppleSMC` (`PSTR` with idle drift guard) and `IOReport` `AMC Stats`.

### Apple Silicon (macOS): PyTorch MPS
```bash
../Notes/070-work/with-gpu.sh .venv/bin/python scripts/trace/run.py \
  --backend apple-mps --model synthetic-span --precision fp16 \
  --tile 512 --wait 2 --active 8 --out /tmp/trace-mps
```
- **PyTorch 2.13 safety:** `torch.mps.profiler` is **disabled by default** because two-pass Metal reductions (`torch.isfinite(out).all()`, `amin`, `amax`) crash `libtorch_cpu.dylib` when `MPSProfiler` ends the shared command encoder early. Pass `--mps-op-signposts` only when per-op MPS signposts are needed (installs the reduction pause/resume guard automatically), or `--metal-capture-tile 3` for a single-tile `.gputrace`.

### CPU (Any OS)
```bash
.venv/bin/python scripts/trace/run.py \
  --backend cpu --model synthetic-span --tile 256 --wait 2 --active 8 --out /tmp/trace-cpu
```

### AMD ROCm (Linux: `gfx1200`, `gfx906`)
```bash
ROCR_VISIBLE_DEVICES=0 HIP_VISIBLE_DEVICES=0 .venv/bin/python scripts/trace/run.py \
  --backend rocm --device cuda:0 --model synthetic-span --precision fp32 \
  --tile 256 --wait 2 --active 8 --out /tmp/trace-rocm
```
- Runs `torch.profiler` Kineto + 10 Hz non-root `amdgpu` sysfs/`gpu_metrics`/KFD telemetry sidecar (`telemetry.csv`).
- Add `--rocprofv3` to disable Kineto (preventing `ROCPROFILER_STATUS_ERROR_CONFIGURATION_LOCKED` code 16), verify `rocprofv3 --doctor` and HIP version match, and record `trace.pftrace` + CSVs.

### NVIDIA CUDA (Linux & Windows)
```bash
.venv/bin/python scripts/trace/run.py \
  --backend cuda --device cuda:0 --model synthetic-span --precision fp16 \
  --tile 256 --wait 2 --active 8 --out /tmp/trace-cuda
```
- Add `--nsys` to run bounded `nsys profile --trace=cuda,nvtx --capture-range=nvtx --nvtx-capture=localsr_window --duration=20`, export SQLite, and summarize into `trace.json.gz`. Probes `RmProfilingAdminOnly` before adding `--gpu-metrics-devices=0` (avoids `ERR_NVGPUCTRPERM` for standard users).

### Intel NPU / iGPU (OpenVINO, Linux & Windows)
```bash
.venv/bin/python scripts/trace/run.py \
  --backend openvino --device openvino:0 --model synthetic-span \
  --tile 256 --wait 2 --active 8 --out /tmp/trace-ov
```
- Preserves ORT Chrome trace JSONs across active tiles without modifying `src/localsr/core/onnx_runtime.py`, records `_placement()` CPU fallback counts (`placement.json`), isolates `LOCALSR_ONNX_GATE_CACHE` under `--out`, and reads Linux `npu_busy_time_us` / `fdinfo` `drm-engine-compute` deltas. Add `--npu-task-trace` to set `NPU_PRINT_PROFILING=JSON`.

### Windows DirectML (`DmlExecutionProvider`)
```powershell
.venv\Scripts\python.exe scripts\trace\run.py `
  --backend directml --device directml:0 --model synthetic-span `
  --tile 256 --wait 2 --active 8 --out C:\temp\trace-dml
```

### Qualcomm Snapdragon NPU (`QNNExecutionProvider`, Windows ARM64)
```powershell
.venv\Scripts\python.exe scripts\trace\run.py `
  --backend qnn --device qnn:0 --model synthetic-span --qnn-level detailed `
  --tile 256 --wait 2 --active 8 --out C:\temp\trace-qnn
```
- Automatically invokes `qnn-profile-viewer.exe` when `QNN_SDK_ROOT` is set and `_qnn.log` is emitted.

### Offline Summarizer CLI
```bash
.venv/bin/python scripts/trace/summarize.py kineto /path/to/trace.json.gz --out /tmp/parsed --model span
```
Supports `kineto`, `xctrace`, `onnx`, `nsys`, and `rocprofv3`.

## Permissions & Disk Budget
- **macOS `xctrace`**: requires Developer Mode (`DevToolsSecurity -enable`) and >= 6 GiB free disk (checked preflight). Recording is bounded by `--window 8s --time-limit 25s` and <= 300 MB raw trace cap; `.trace`, XML exports, and newly created `instruments*.ktrace` / `xrtmp__*` temp files are deleted after conversion unless `--keep-raw` is passed.
- **Linux ROCm / Intel NPU**: non-root when the user belongs to `render` and `video` groups.
- **Windows NVIDIA / DirectML**: Kineto and ORT EP profiling work without Admin; `nsys --gpu-metrics-devices` requires `RmProfilingAdminOnly=0` or Admin; PIX timing captures require Admin or `Performance Log Users`.
