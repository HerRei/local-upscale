"""Controlled CUDA probes for quantized matmul, attention and transfer overlap."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext

import torch
import torch.nn.functional as F

from .engines import Unavailable, compile_model, dtype, graph_model


def _operands(m, n, k, device):
    generator = torch.Generator(device="cpu").manual_seed(153)
    # E2M1 values are exactly representable in FP8 and BF16. This isolates GEMM
    # and packing from a particular model's quantizer and calibration.
    lut = torch.tensor([0, 0.5, 1, 1.5, 2, 3, 4, 6, 0, -0.5, -1, -1.5, -2, -3, -4, -6])
    values = []
    for rows in (m, n):
        codes = torch.randint(0, 16, (rows, k), generator=generator, dtype=torch.uint8)
        packed = (codes[:, ::2] | (codes[:, 1::2] << 4)).to(device)
        values.append((lut[codes.long()].to(device), packed))
    return values


def _gemm(case, options, device):
    m, n, k = case.shape
    (left, left_packed), (right, right_packed) = _operands(m, n, k, device)
    precision = options.get("precision", "auto")
    if precision == "fp8":
        left = left.to(torch.float8_e4m3fn)
        right = right.to(torch.float8_e4m3fn)
        scale = torch.ones((), device=device, dtype=torch.float32)

        def op():
            return torch._scaled_mm(left, right.T, scale, scale, out_dtype=torch.bfloat16)
    elif precision == "nvfp4":
        if not hasattr(F, "scaled_mm") or not hasattr(torch, "float4_e2m1fn_x2"):
            raise Unavailable("This PyTorch build has no block-scaled FP4 GEMM API")
        if m % 128 or n % 128 or k % 64:
            raise ValueError("The NVFP4 probe requires M/N aligned to 128 and K aligned to 64")
        left = left_packed.view(torch.float4_e2m1fn_x2)
        right = right_packed.view(torch.float4_e2m1fn_x2)
        # In cuBLASLt's 128-by-4 scale tiles every byte is the FP8 encoding
        # of 1. Filling tiles directly is equivalent to swizzling unit scales.
        scales = [
            torch.ones(rows * (k // 16), device=device, dtype=torch.float32).to(torch.float8_e4m3fn)
            for rows in (m, n)
        ]
        global_scale = torch.ones((), device=device, dtype=torch.float32)
        recipe = [F.ScalingType.BlockWise1x16, F.ScalingType.TensorWise]
        swizzle = [F.SwizzleType.SWIZZLE_32_4_4, F.SwizzleType.NO_SWIZZLE]

        def op():
            return F.scaled_mm(
                left,
                right.T,
                [scales[0], global_scale],
                recipe,
                [scales[1], global_scale],
                recipe,
                swizzle,
                swizzle,
                output_dtype=torch.bfloat16,
            )
    else:
        compute = dtype(options)
        left, right = left.to(compute), right.to(compute)

        def op():
            return left @ right.T

    if options.get("graph"):
        replay = graph_model(lambda _image: op())
        compute_op = lambda: replay(left)  # noqa: E731
    else:
        compute_op = op

    def run(clock):
        clock.mark("gemm")
        result = compute_op()
        return lambda: result.float().cpu().numpy()

    applied = {
        "precision_applied": precision,
        "cuda_graph_captured": bool(options.get("graph")),
    }
    run.work = {"flops": 2 * m * n * k}
    run.applied = lambda: dict(applied)
    return run


def _sdpa(case, options, device):
    tokens, head_dim, heads = case.shape
    generator = torch.Generator().manual_seed(153)
    inputs = tuple(
        torch.randn(1, heads, tokens, head_dim, generator=generator).to(
            device, dtype=dtype(options)
        )
        for _ in range(3)
    )
    op = compile_model(F.scaled_dot_product_attention, options)

    def run(clock):
        clock.mark("sdpa")
        result = op(*inputs)
        return lambda: result.float().cpu().numpy()

    applied = {
        "precision_applied": options.get("precision", "auto"),
        "compiled_modules": 1 if options.get("compile", "eager") != "eager" else 0,
    }
    run.work = {"flops": 4 * heads * tokens * tokens * head_dim}
    run.applied = lambda: dict(applied)
    return run


def _copy(case, options, device):
    w, h, count = case.shape
    pinned = options.get("pin", False)
    stream_count = options.get("streams", 1)
    host_in = torch.empty((count, h, w, 3), dtype=torch.uint8, pin_memory=pinned)
    host_in.random_(0, 256, generator=torch.Generator().manual_seed(153))
    host_out = torch.empty_like(host_in, pin_memory=pinned)
    gpu_in = [torch.empty_like(host_in[0], device=device) for _ in range(stream_count)]
    gpu_out = [torch.empty_like(buffer) for buffer in gpu_in]
    streams = [torch.cuda.Stream(device=device) for _ in range(stream_count)]
    torch.cuda.synchronize(device)

    def run(clock):
        clock.mark("upload_compute_download")
        # Independent in-flight slots. Same-stream ordering protects a slot
        # when its input/output buffers are reused for a subsequent frame.
        for frame in range(count):
            slot = frame % stream_count
            with torch.cuda.stream(streams[slot]):
                gpu_in[slot].copy_(host_in[frame], non_blocking=pinned)
                torch.bitwise_not(gpu_in[slot], out=gpu_out[slot])
                host_out[frame].copy_(gpu_out[slot], non_blocking=pinned)
        for stream in streams:
            torch.cuda.current_stream(device).wait_stream(stream)
        return host_out.numpy

    applied = {"pin_applied": pinned, "streams_applied": stream_count}
    run.work = {"transfer_bytes": host_in.numel() * 2, "minimum_device_bytes": host_in.numel() * 4}
    run.applied = lambda: dict(applied)
    return run


def _gguf(case, options, device):
    import gguf

    from localsr.video_models.seedvr2.vendor.optimization import gguf_dequant as gd

    m, n, k = case.shape
    generator = torch.Generator().manual_seed(153)
    x = torch.randn(m, k, generator=generator).to(device, dtype=dtype(options))
    qtype = gguf.GGMLQuantizationType[case.name.split("-")[0].upper()]
    elements, bytes_per_block = gguf.GGML_QUANT_SIZES[qtype]
    if k % elements:
        raise ValueError(f"K must be divisible by {elements} for {qtype.name}")
    blocks = torch.randint(
        0,
        256,
        (n, k // elements, bytes_per_block),
        dtype=torch.uint8,
        generator=generator,
    )
    # Real block layout and bounded FP16 scales. Arbitrary scale bytes can encode NaN.
    scales = 2 if qtype == gguf.GGMLQuantizationType.Q4_K else 1
    scale_bytes = torch.full((scales,), 0.03125, dtype=torch.float16).view(torch.uint8)
    blocks[:, :, : scales * 2] = scale_bytes
    blocks = blocks.to(device)

    def linear(quant):
        weight = gd.dequantize(
            quant.reshape(-1),
            qtype,
            (quant.shape[0], k),
            dtype=x.dtype,
        )
        return F.linear(x, weight)

    op = compile_model(linear, options)
    chunk = options.get("block", n)

    def run(clock):
        clock.mark("dequant_matmul")
        result = torch.cat([op(weights) for weights in blocks.split(chunk, dim=0)], dim=1)
        return lambda: result.float().cpu().numpy()

    applied = {
        "precision_applied": options.get("precision", "auto"),
        "block_applied": chunk,
        "compiled_modules": 1 if options.get("compile", "eager") != "eager" else 0,
    }
    run.work = {"flops": 2 * m * n * k, "quantized_weight_bytes": blocks.numel()}
    run.applied = lambda: dict(applied)
    return run


def build_probe(case, options, device):
    return {"gemm": _gemm, "sdpa": _sdpa, "gguf": _gguf, "copy": _copy}[case.engine](
        case,
        options,
        device,
    )


def _sage_context(name: str, capability: tuple[int, int], *, state: dict | None = None):
    if name == "sage3":
        if capability != (12, 0):
            raise Unavailable("SageAttention3 is restricted to Blackwell sm_120")
        try:
            import sageattn3 as sage_mod  # type: ignore[import-not-found]
        except ImportError as error:
            raise Unavailable(
                "SageAttention3 is not installed (check its LICENSE before any product use)"
            ) from error
        sage_fn = getattr(sage_mod, "sageattn3_blackwell", None) or getattr(
            sage_mod, "sageattn", None
        )
        if sage_fn is None:
            raise Unavailable("Installed sageattn3 module exposes no callable entry point")
    else:
        if capability < (8, 0):
            raise Unavailable("SageAttention2 requires Ampere sm_80 or newer")
        try:
            import sageattention  # type: ignore[import-not-found]
        except ImportError as error:
            raise Unavailable("sageattention is not installed") from error
        sage_fn = getattr(sageattention, "sageattn", None)
        if sage_fn is None:
            raise Unavailable("Installed sageattention module exposes no sageattn callable")

    @contextmanager
    def _patch():
        original = F.scaled_dot_product_attention
        if state is not None:
            state["attention_context_applied"] = True
            state["attention_requested"] = name
            state["sage_calls"] = 0

        def wrapped(
            query,
            key,
            value,
            attn_mask=None,
            dropout_p=0.0,
            is_causal=False,
            scale=None,
            enable_gqa=False,
        ):
            if (
                attn_mask is not None
                or dropout_p != 0.0
                or enable_gqa
                or query.ndim != 4
                or query.dtype not in (torch.float16, torch.bfloat16)
            ):
                return original(
                    query,
                    key,
                    value,
                    attn_mask=attn_mask,
                    dropout_p=dropout_p,
                    is_causal=is_causal,
                    scale=scale,
                    enable_gqa=enable_gqa,
                )
            if name == "sage" and query.shape[-1] not in (64, 96, 128):
                raise Unavailable(
                    f"SageAttention2 supports head_dim in [64, 96, 128], got {query.shape[-1]}"
                )
            kwargs = {"is_causal": is_causal}
            if name == "sage":
                kwargs["tensor_layout"] = "HND"
            if scale is not None:
                kwargs["sm_scale"] = scale
            try:
                out = sage_fn(query, key, value, **kwargs)
            except AssertionError as error:
                if "headdim" in str(error).lower():
                    raise Unavailable(f"SageAttention unsupported head_dim: {error}") from error
                raise
            if state is not None:
                state["sage_calls"] = state.get("sage_calls", 0) + 1
            return out

        F.scaled_dot_product_attention = wrapped
        try:
            yield
        finally:
            F.scaled_dot_product_attention = original

    return _patch()


def attention_context(
    name, policy, capability: tuple[int, int] = (0, 0), *, state: dict | None = None
):
    if name == "auto":
        return nullcontext()
    if name in {"sage", "sage3"}:
        return _sage_context(name, capability, state=state)
    if name not in policy.attention:
        raise Unavailable(f"{name} SDPA is outside the architecture's candidate set")
    from torch.nn.attention import SDPBackend, sdpa_kernel

    backend = {
        "flash": SDPBackend.FLASH_ATTENTION,
        "efficient": SDPBackend.EFFICIENT_ATTENTION,
        "cudnn": SDPBackend.CUDNN_ATTENTION,
        "math": SDPBackend.MATH,
    }[name]

    @contextmanager
    def _ctx():
        with sdpa_kernel(backend):
            if state is not None:
                state["attention_context_applied"] = True
                state["attention_requested"] = name
            yield

    return _ctx()
