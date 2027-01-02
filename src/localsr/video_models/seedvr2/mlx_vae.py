"""Per-tile SeedVR2 video VAE inference in MLX for five-frame Apple Silicon clips."""

from __future__ import annotations

import mlx.core as mx
import torch

from .vendor.models.video_vae_v3.modules.types import MemoryState

GROUP_SIZE = 256
_SPLIT_CONV_PIXELS = 64 * 64
_GROUP_KERNEL = mx.fast.metal_kernel(
    "seedvr_group_silu",
    input_names=["x", "weight", "bias", "epsilon"],
    output_names=["out"],
    source="""
        uint tid = thread_index_in_threadgroup;
        uint lane = thread_index_in_simdgroup;
        uint sid = simdgroup_index_in_threadgroup;
        uint frame = threadgroup_position_in_grid.y;
        uint group = threadgroup_position_in_grid.x;
        uint pixels = uint(x_shape[1]);
        uint channels = uint(x_shape[2]);
        uint channel = group * GroupChannels;
        uint frame_offset = frame * pixels * channels;
        uint elements = pixels * GroupChannels;
        threadgroup float partial_sum[8];
        threadgroup float partial_squares[8];
        float sum = 0.0f;
        float squares = 0.0f;
        for (uint i = tid; i < elements; i += 256) {
            uint index = frame_offset + i / GroupChannels * channels + channel + i % GroupChannels;
            float value = float(x[index]);
            sum += value;
            squares = fma(value, value, squares);
        }
        float lane_sum = simd_sum(sum);
        float lane_squares = simd_sum(squares);
        if (lane == 0) {
            partial_sum[sid] = lane_sum;
            partial_squares[sid] = lane_squares;
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);
        float mean = 0.0f;
        float mean_squares = 0.0f;
        for (uint i = 0; i < 8; ++i) {
            mean += partial_sum[i];
            mean_squares += partial_squares[i];
        }
        mean /= float(elements);
        mean_squares /= float(elements);
        float inv = rsqrt(max(mean_squares - mean * mean, 0.0f) + epsilon[0]);
        for (uint i = tid; i < elements; i += 256) {
            uint c = channel + (i % GroupChannels);
            uint index = frame_offset + i / GroupChannels * channels + c;
            float y = float(T(fma((float(x[index]) - mean) * inv, float(weight[c]), float(bias[c]))));
            if (Activate) {
                y /= 1.0f + exp(-y);
            }
            out[index] = T(y);
        }
    """,
)


def _group_silu(x, weight, bias, eps, groups, activate):
    b, t, h, w, c = x.shape
    inputs = x.reshape(b * t, h * w, c)
    (result,) = _GROUP_KERNEL(
        inputs=[inputs, weight, bias, eps],
        template=[("T", x.dtype), ("GroupChannels", c // groups), ("Activate", activate)],
        grid=(groups * GROUP_SIZE, b * t, 1),
        threadgroup=(GROUP_SIZE, 1, 1),
        output_shapes=[inputs.shape],
        output_dtypes=[x.dtype],
    )
    return result.reshape(x.shape)


def _conv(module):
    weight = mx.contiguous(
        mx.from_dlpack(module.weight.detach()).astype(mx.float16).transpose(0, 2, 3, 4, 1)
    )
    bias = (
        mx.from_dlpack(module.bias.detach()).astype(mx.float16) if module.bias is not None else None
    )
    co, kt, kh, kw, ci = weight.shape
    st, sh, sw = module.stride
    _, ph, pw = module.padding
    tail = 2 * getattr(module, "temporal_padding", 0)
    dilation = getattr(module, "dilation", (1, 1, 1))
    groups = getattr(module, "groups", 1)
    assert dilation == (1, 1, 1) and groups == 1

    if (
        kt == 1
        and kh == 1
        and kw == 1
        and st == 1
        and sh == 1
        and sw == 1
        and ph == 0
        and pw == 0
        and tail == 0
    ):
        weight_2d = mx.contiguous(weight[:, 0, 0, 0, :].T)
        mx.eval(weight_2d)
        if bias is not None:
            mx.eval(bias)

        def apply_pointwise(x):
            shape = x.shape
            flat = x.reshape(-1, ci)
            out = (
                mx.addmm(bias, flat, weight_2d) if bias is not None else mx.matmul(flat, weight_2d)
            )
            return out.reshape(*shape[:-1], co)

        return apply_pointwise

    weights = [mx.contiguous(weight[:, i]) for i in range(kt)]
    head_kernel = None
    prefix_kernel = None
    if tail == kt - 1 and tail > 0:
        head_kernel = mx.contiguous(mx.sum(weight.astype(mx.float32), axis=1).astype(mx.float16))
        if kt == 3 and st == 1:
            prefix_kernel = mx.contiguous(
                (weight[:, 0].astype(mx.float32) + weight[:, 1].astype(mx.float32)).astype(
                    mx.float16
                )
            )
            mx.eval(head_kernel, prefix_kernel)
        else:
            mx.eval(head_kernel)
    mx.eval(weights)
    if bias is not None:
        mx.eval(bias)

    def conv2d_frames(frames, kernel, *, add_bias=False):
        b, n, h, w, c = frames.shape
        out = mx.conv2d(frames.reshape(b * n, h, w, c), kernel, stride=(sh, sw), padding=(ph, pw))
        if add_bias and bias is not None:
            out = out + bias
        return out.reshape(b, n, *out.shape[1:])

    def apply_convolution(x):
        count = (x.shape[1] - kt) // st + 1
        out = None
        for tap, kernel in enumerate(weights):
            value = conv2d_frames(x[:, tap : tap + count * st : st], kernel, add_bias=(tap == 0))
            out = value if out is None else out + value
        return out

    def apply(x):
        t = x.shape[1]
        # Causal kt=3, st=1 convolutions repeat frame 0 twice; compute each
        # (tap, frame) product once and broadcast/repeat the frame-0 outputs.
        if tail == 2 and kt == 3 and st == 1 and prefix_kernel is not None:
            if t == 1:
                return conv2d_frames(x, head_kernel, add_bias=True)
            if t == 2:
                return conv2d_frames(x, weights[2]) + conv2d_frames(
                    x[:, :1], prefix_kernel, add_bias=True
                )
            p2 = conv2d_frames(x, weights[2], add_bias=True)
            p1 = conv2d_frames(x[:, :-1], weights[1])
            out = p2 + mx.concatenate([p1[:, :1], p1], axis=1)
            p0 = conv2d_frames(x[:, :-2], weights[0])
            if t == 3:
                return out + p0
            return out + mx.concatenate([p0[:, :1], p0[:, :1], p0], axis=1)

        if head_kernel is None:
            if tail:
                x = mx.concatenate([x[:, :1]] * tail + [x], axis=1)
            return apply_convolution(x)
        head = conv2d_frames(x[:, :1], head_kernel, add_bias=True)
        if t <= st:
            return head
        if tail > st:
            x = mx.concatenate([x[:, :1]] * (tail - st) + [x], axis=1)
        return mx.concatenate([head, apply_convolution(x)], axis=1)

    return apply


def _group_norm(module, *, activate):
    weight = mx.from_dlpack(module.weight.detach()).astype(mx.float16)
    bias = mx.from_dlpack(module.bias.detach()).astype(mx.float16)
    mx.eval(weight, bias)
    eps = mx.array([module.eps], mx.float32)
    return lambda x: _group_silu(x, weight, bias, eps, module.num_groups, activate)


def _resnet(module):
    norm1 = _group_norm(module.norm1, activate=True)
    norm2 = _group_norm(module.norm2, activate=True)
    conv1 = _conv(module.conv1)
    conv2 = _conv(module.conv2)
    shortcut = None if module.conv_shortcut is None else _conv(module.conv_shortcut)
    assert module.upsample is None and module.downsample is None and module.time_emb_proj is None

    def apply(x, pipe=mx.eval):
        h = conv1(norm1(x))
        if x.shape[2] * x.shape[3] >= _SPLIT_CONV_PIXELS:
            pipe(h)
        y = conv2(norm2(h))
        out = (shortcut(x) if shortcut is not None else x) + y
        if module.output_scale_factor != 1:
            out = out / module.output_scale_factor
        pipe(out)
        return out

    return apply


def _linear(module):
    weight = mx.from_dlpack(module.weight.detach()).astype(mx.float16)
    bias = mx.from_dlpack(module.bias.detach()).astype(mx.float16)
    mx.eval(weight, bias)
    return lambda x: mx.addmm(bias, x, weight.T)


def _attention(module):
    norm = _group_norm(module.group_norm, activate=False)
    q, k, v, out = (_linear(m) for m in (module.to_q, module.to_k, module.to_v, module.to_out[0]))

    def apply(x, _pipe=None):
        b, t, h, w, c = x.shape
        z = norm(x).reshape(b * t, h * w, c)

        def heads(proj):
            return (
                proj(z).reshape(b * t, h * w, module.heads, c // module.heads).transpose(0, 2, 1, 3)
            )

        y = mx.fast.scaled_dot_product_attention(heads(q), heads(k), heads(v), scale=module.scale)
        y = out(y.transpose(0, 2, 1, 3).reshape(b * t, h * w, c)).reshape(x.shape)
        return (y + x) / module.rescale_output_factor

    return apply


def _downsample(module):
    assert module.use_conv and module.spatial_down and module.padding == 0
    down = _conv(module.conv)

    def apply(x, pipe=mx.eval):
        out = down(mx.pad(x, ((0, 0), (0, 0), (0, 1), (0, 1), (0, 0))))
        pipe(out)
        return out

    return apply


def _upsample(module):
    reconv = _conv(module.conv)
    s, u = module.spatial_ratio, module.temporal_ratio
    uc = module.upscale_conv
    is_pointwise = (
        uc.weight.shape[2:] == (1, 1, 1)
        and uc.stride == (1, 1, 1)
        and uc.padding == (0, 0, 0)
        and getattr(uc, "temporal_padding", 0) == 0
        and getattr(uc, "dilation", (1, 1, 1)) == (1, 1, 1)
        and getattr(uc, "groups", 1) == 1
    )
    if not is_pointwise:
        upscale = _conv(uc)

        def apply_general(x, pipe=mx.eval):
            b, t, h, w, c = x.shape
            y = (
                upscale(x)
                .reshape(b, t, h, w, s, s, u, c)
                .transpose(0, 1, 6, 2, 4, 3, 5, 7)
                .reshape(b, t * u, h * s, w * s, c)
            )
            if module.temporal_up:
                y = mx.concatenate([y[:, :1], y[:, u:]], axis=1)
            pipe(y)
            out = reconv(y)
            pipe(out)
            return out

        return apply_general

    w_full = mx.contiguous(
        mx.from_dlpack(uc.weight.detach()).astype(mx.float16).transpose(0, 2, 3, 4, 1)
    )[:, 0, 0, 0, :]
    b_full = mx.from_dlpack(uc.bias.detach()).astype(mx.float16) if uc.bias is not None else None
    co, ci = w_full.shape
    c_out = co // (s * s * u)
    if not module.temporal_up:
        w2d = mx.contiguous(w_full.T)
        mx.eval(w2d)
        if b_full is not None:
            mx.eval(b_full)

        def apply_spatial(x, pipe=mx.eval):
            b, t, h, w, _ = x.shape
            flat = x.reshape(-1, ci)
            y = mx.addmm(b_full, flat, w2d) if b_full is not None else mx.matmul(flat, w2d)
            y = (
                y.reshape(b, t, h, w, s, s, u, c_out)
                .transpose(0, 1, 6, 2, 4, 3, 5, 7)
                .reshape(b, t * u, h * s, w * s, c_out)
            )
            pipe(y)
            out = reconv(y)
            pipe(out)
            return out

        return apply_spatial

    # Temporal upsampling discards u=1..u-1 of frame 0; only project u=0 for frame 0.
    w_u0_t = mx.contiguous(w_full.reshape(s, s, u, c_out, ci)[:, :, 0].reshape(s * s * c_out, ci).T)
    b_u0 = (
        mx.contiguous(b_full.reshape(s, s, u, c_out)[:, :, 0].reshape(s * s * c_out))
        if b_full is not None
        else None
    )
    w_full_t = mx.contiguous(w_full.T)
    mx.eval(w_full_t, w_u0_t)
    if b_full is not None:
        mx.eval(b_full, b_u0)

    def apply_temporal(x, pipe=mx.eval):
        b, t, h, w, _ = x.shape
        x0 = x[:, 0].reshape(-1, ci)
        y0 = mx.addmm(b_u0, x0, w_u0_t) if b_u0 is not None else mx.matmul(x0, w_u0_t)
        y0 = (
            y0.reshape(b, 1, h, w, s, s, c_out)
            .transpose(0, 1, 2, 4, 3, 5, 6)
            .reshape(b, 1, h * s, w * s, c_out)
        )
        if t > 1:
            xr = x[:, 1:].reshape(-1, ci)
            yr = mx.addmm(b_full, xr, w_full_t) if b_full is not None else mx.matmul(xr, w_full_t)
            yr = (
                yr.reshape(b, t - 1, h, w, s, s, u, c_out)
                .transpose(0, 1, 6, 2, 4, 3, 5, 7)
                .reshape(b, (t - 1) * u, h * s, w * s, c_out)
            )
            y = mx.concatenate([y0, yr], axis=1)
        else:
            y = y0
        pipe(y)
        out = reconv(y)
        pipe(out)
        return out

    return apply_temporal


def _sequence(module, *, encode):
    def plain(layer):
        return lambda x, _pipe=None: layer(x)

    forward = [plain(_conv(module.conv_in))]
    up_down = []
    for block in module.down_blocks if encode else module.up_blocks:
        up_down.extend(_resnet(m) for m in block.resnets)
        if encode:
            up_down.extend(_downsample(m) for m in block.downsamplers or [])
        else:
            up_down.extend(_upsample(m) for m in block.upsamplers or [])

    mid = [_resnet(module.mid_block.resnets[0])]
    for attn, residual in zip(
        module.mid_block.attentions, module.mid_block.resnets[1:], strict=True
    ):
        if attn is not None:
            mid.append(_attention(attn))
        mid.append(_resnet(residual))
    if encode:
        forward.extend(up_down + mid)
    else:
        forward.extend(mid + up_down)
    forward += [
        plain(_group_norm(module.conv_norm_out, activate=True)),
        plain(_conv(module.conv_out)),
    ]

    def apply(x):
        prev = None

        def pipe(cur):
            nonlocal prev
            mx.async_eval(cur)
            if prev is not None:
                mx.eval(prev)
            prev = cur

        for layer in forward:
            x = layer(x, pipe)
        return x

    return apply


class MLXVAEPhase:
    """Own the converted parameters only while one VAE phase is running."""

    def __init__(self, *, encode, device, debug, interrupt):
        self.encode = encode
        self.device = device
        self.debug = debug
        self.interrupt = interrupt
        self.model = None
        self.compute = None
        self.cache_limit = None
        self.metal_exchange = True

    def bind(self, model):
        if (
            model.training
            or model.device.type != "cpu"
            or model.dtype != torch.bfloat16
            or model.quant_conv is not None
            or model.post_quant_conv is not None
            or any(condition is not None for condition in model.encoder.conv_extra_cond)
        ):
            return False
        self.cache_limit = mx.set_cache_limit(64 * 2**20)
        self.model = model
        model._localsr_mlx_vae_aborted = False
        model._localsr_mlx_vae_tile = self.evaluate
        return True

    def close(self):
        if self.model is not None:
            del self.model._localsr_mlx_vae_tile
            self.model = None
        self.compute = None
        if self.cache_limit is not None:
            mx.clear_cache()
            mx.set_cache_limit(self.cache_limit)
            self.cache_limit = None

    def _fallback(self):
        model = self.model
        if model is not None:
            model._localsr_mlx_vae_aborted = True
        self.close()
        if model is not None:
            model.to(self.device)
        return None

    def _read_tile(self, tile):
        frames = tile.detach().permute(0, 2, 3, 4, 1)
        if self.metal_exchange:
            try:
                torch.mps.synchronize()
                return mx.from_dlpack(frames, copy=False).astype(mx.float16)
            except (BufferError, RuntimeError, TypeError, ValueError):
                self.metal_exchange = False
        return mx.from_dlpack(frames.cpu().contiguous()).astype(mx.float16)

    def _write_tile(self, output, template):
        mx.eval(output)
        if not bool(mx.all(mx.isfinite(output)).item()):
            raise ValueError("MLX VAE output contains non-finite values")
        if self.metal_exchange:
            try:
                mx.synchronize()
                capsule = output.__dlpack__(dl_device=(8, 0), copy=False)
                tensor = torch.from_dlpack(capsule)
            except (BufferError, RuntimeError, TypeError, ValueError):
                self.metal_exchange = False
        if not self.metal_exchange:
            tensor = torch.from_dlpack(output)
        return tensor.permute(0, 4, 1, 2, 3).to(device=template.device, dtype=template.dtype)

    def evaluate(self, tile, memory_state):
        if self.interrupt is not None:
            self.interrupt()
        if (
            memory_state != MemoryState.DISABLED
            or tile.ndim != 5
            or tile.device.type != "mps"
            or tile.shape[0] != 1
        ):
            return self._fallback()
        try:
            if self.compute is None:
                module = self.model.encoder if self.encode else self.model.decoder
                self.compute = _sequence(module, encode=self.encode)
            return self._write_tile(self.compute(self._read_tile(tile)), tile)
        except (AssertionError, BufferError, RuntimeError, TypeError, ValueError) as error:
            self.debug.log(
                f"MLX VAE could not process the tile. Using PyTorch: {error}",
                level="WARNING",
                category="vae",
                force=True,
            )
        return self._fallback()
