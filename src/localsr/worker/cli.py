"""Dispatch codec-only helpers before importing the inference runtime."""

import sys


def main():
    if sys.argv[1:2] == ["--check-ffmpeg"]:
        from localsr.core.external_ffmpeg import check_main

        raise SystemExit(check_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--nvidia-pack"]:
        from localsr.core.nvidia_pack import main as nvidia_pack_main

        raise SystemExit(nvidia_pack_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--nvidia-build"]:
        from localsr.core.pulse_tensorrt import build_main

        raise SystemExit(build_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--coreml-convert"]:
        from localsr.core.coreml_runtime import convert_main

        raise SystemExit(convert_main(sys.argv[2:]))
    from localsr.core.mlx_runtime import configure_mlx_runtime
    from localsr.core.rocm_env import configure_rocm_env
    from localsr.core.triton_runtime import (
        configure_external_triton_runtime,
        configure_triton_cache,
    )

    configure_external_triton_runtime()
    configure_rocm_env(set_miopen_gemm=False)
    configure_triton_cache()
    configure_mlx_runtime()
    if sys.argv[1:2] == ["--cpu-smoke"]:
        # Every bundled native library on a tiny CPU input (CI runs it without AVX2).
        from localsr.core.cpu_smoke import main as cpu_smoke_main

        raise SystemExit(cpu_smoke_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--check-cuda-arch"]:
        import torch

        # The main CUDA edition needs Blackwell's sm_120; the CUDA 12 (Legacy) edition names
        # what it is built for (sm_60 sm_70: Pascal and Volta).
        required = sys.argv[2:] or ["sm_120"]
        architectures = torch.cuda.get_arch_list()
        print("CUDA architectures:", ", ".join(architectures))
        missing = [arch for arch in required if arch not in architectures]
        if missing:
            print("Missing:", ", ".join(missing))
        raise SystemExit(1 if missing else 0)
    if sys.argv[1:2] == ["--check-windows-rocm"]:
        from localsr.core.windows_rocm import check_main

        raise SystemExit(check_main())
    if sys.argv[1:2] == ["--large-result-preview"]:
        from localsr.worker.result_preview import large_result_main

        large_result_main()
        return
    if sys.argv[1:2] == ["--edit-probe"]:
        from localsr.worker.edit_guard import probe

        raise SystemExit(probe(sys.argv[2:]))
    if sys.argv[1:2] == ["--edit-guard"]:
        from localsr.worker.edit_guard import main as edit_guard_main

        raise SystemExit(edit_guard_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--kandinsky-i2i"]:
        from localsr.image_models.kandinsky_i2i.worker import main as kandinsky_i2i_main

        raise SystemExit(kandinsky_i2i_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--gpu-preflight"]:
        from localsr.core.gpu_guard import child_main

        raise SystemExit(child_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--npu-compile"]:
        from localsr.core.gpu_guard import compile_main

        raise SystemExit(compile_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--mlx-probe"]:
        from localsr.core.video_engines import mlx_probe_main

        raise SystemExit(mlx_probe_main())
    if sys.argv[1:2] == ["--video-playback-preview"]:
        from localsr.core.child_processes import stop_children_on_termination
        from localsr.core.video_playback import main as playback_main

        stop_children_on_termination()

        raise SystemExit(playback_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--video-preview-probe"]:
        from localsr.core.video_playback import probe_main

        raise SystemExit(probe_main(sys.argv[2:]))
    if sys.argv[1:2] == ["--video-compare-preview"]:
        from localsr.core.child_processes import stop_children_on_termination
        from localsr.core.video_playback import compare_main

        stop_children_on_termination()

        raise SystemExit(compare_main(sys.argv[2:]))
    if sys.platform.startswith("linux"):
        # Before anything imports torch: see torch_import.
        from localsr.worker import torch_import

        torch_import.install()
    # Before the server's imports, which may fail: the crashed engine's notes are then
    # already settled.
    from localsr.core import gpu_guard
    from localsr.core.child_processes import stop_children_on_termination

    stop_children_on_termination()
    gpu_guard.settle()
    from localsr.worker.server import main as server_main

    server_main()
