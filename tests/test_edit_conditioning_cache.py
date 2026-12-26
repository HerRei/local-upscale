"""Tests for persistent exact DGL conditioning cache wired into edit sessions."""

from __future__ import annotations

import json
import stat
import struct
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

from localsr.core import edit_conditioning_cache as cond_cache
from localsr.core import image_edit, remove_generative
from localsr.core.edit_memory import GIB, EditMemory, EditPlan


def test_sdcond1_encode_and_validate_exact_format(tmp_path):
    rng = np.random.default_rng(12)
    arr = rng.standard_normal((16, 32)).astype(np.float32)
    payload = cond_cache.encode_sdcond1(arr)

    assert payload[:8] == b"SDCOND1\x00"
    dim, tokens = struct.unpack("<qq", payload[8:24])
    assert (dim, tokens) == (32, 16)
    decoded = np.frombuffer(payload[24:], dtype="<f4").reshape(tokens, dim)
    assert np.array_equal(decoded, arr)

    valid_path = tmp_path / "ok.sdcond"
    valid_path.write_bytes(payload)
    assert cond_cache.validate_sdcond1_file(valid_path) is True

    truncated = tmp_path / "trunc.sdcond"
    truncated.write_bytes(payload[:-4])
    assert cond_cache.validate_sdcond1_file(truncated) is False

    bad_magic = tmp_path / "bad.sdcond"
    bad_magic.write_bytes(b"NOPE0000" + payload[8:])
    assert cond_cache.validate_sdcond1_file(bad_magic) is False


def test_conditioning_cache_lru_bounds_corruption_and_invalidation(tmp_path, monkeypatch):
    cache = cond_cache.EditConditioningCache(
        directory=tmp_path / "cache",
        max_entries=2,
        max_bytes=2000,
    )
    a1 = np.ones((8, 16), dtype=np.float32)  # 24 + 512 = 536 B
    a2 = np.full((8, 16), 2.0, dtype=np.float32)
    a3 = np.full((8, 16), 3.0, dtype=np.float32)

    p1 = cache.put_bytes("k1", cond_cache.encode_sdcond1(a1))
    time.sleep(0.02)
    p2 = cache.put_bytes("k2", cond_cache.encode_sdcond1(a2))
    assert cache.stats()["entries"] == 2

    # Touch k1 via get() so k2 becomes the LRU entry.
    time.sleep(0.02)
    assert cache.get("k1") == p1
    time.sleep(0.02)
    p3 = cache.put_bytes("k3", cond_cache.encode_sdcond1(a3))

    assert cache.stats()["entries"] == 2
    assert p1.is_file()
    assert not p2.exists(), "LRU entry k2 should have been evicted"
    assert p3.is_file()

    # Corrupt k1 on disk: get() must detect, delete, and return None.
    p1.write_bytes(b"corrupt")
    assert cache.get("k1") is None
    assert not p1.exists()

    # Size bound: max_bytes=1200 can hold two 536-byte entries (1072 <= 1200) but not a 1100-byte entry + 536.
    big_cache = cond_cache.EditConditioningCache(
        directory=tmp_path / "bounded",
        max_entries=10,
        max_bytes=1000,
    )
    b1 = big_cache.put_bytes("b1", cond_cache.encode_sdcond1(a1))  # 536 B
    time.sleep(0.02)
    b2 = big_cache.put_bytes("b2", cond_cache.encode_sdcond1(a2))  # 536 B -> evicts b1
    assert not b1.exists()
    assert b2.is_file()
    assert big_cache.stats()["bytes"] <= 1000

    # Key invalidation when text encoder, runtime, backend, or prompt changes.
    te = tmp_path / "te.gguf"
    rt = tmp_path / "sd-cli"
    te.write_bytes(b"weights-v1")
    rt.write_bytes(b"bin-v1")
    k_base = cond_cache.make_cache_key(
        family="flux2-klein-4b",
        text_encoder=te,
        runtime=rt,
        te_backend="MTL0",
        offload=True,
        prompt="snowy evening",
    )
    assert k_base != cond_cache.make_cache_key(
        family="flux2-klein-4b",
        text_encoder=te,
        runtime=rt,
        te_backend="MTL0",
        offload=True,
        prompt="sunny morning",
    )
    assert k_base != cond_cache.make_cache_key(
        family="flux2-klein-4b",
        text_encoder=te,
        runtime=rt,
        te_backend="cpu",
        offload=True,
        prompt="snowy evening",
    )
    te.write_bytes(b"weights-v2-longer")
    assert k_base != cond_cache.make_cache_key(
        family="flux2-klein-4b",
        text_encoder=te,
        runtime=rt,
        te_backend="MTL0",
        offload=True,
        prompt="snowy evening",
    )

    # Env switch disables cache.
    monkeypatch.setenv("LOCALSR_EDIT_CONDITIONING_CACHE", "0")
    assert cond_cache.conditioning_cache_enabled() is False


def _write_fake_sd_cli(path: Path, log_path: Path, *, fail_dgl: bool = False) -> Path:
    script = f"""#!{sys.executable}
import json, sys
from pathlib import Path
import numpy as np
from PIL import Image

argv = sys.argv[1:]
if "--help" in argv:
    print("--max-vram --mmap --model-args --backend --vae-tiling --cond-file --one-step --script -M, --mode [img_gen, dgl]")
    raise SystemExit(0)

log_path = Path({str(log_path)!r})
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\\n")

if "--mode" in argv and argv[argv.index("--mode") + 1] == "dgl":
    if {fail_dgl!r}:
        print("dgl failed", file=sys.stderr)
        raise SystemExit(1)
    tensor_idx = argv.index("--tensor")
    out_npy = Path(argv[tensor_idx + 2])
    prompt_arg = next(a.split("=", 1)[1] for a in argv if a.startswith("prompt="))
    val = float(sum(ord(c) for c in prompt_arg) % 100) / 100.0
    arr = np.full((8, 16), val, dtype=np.float32)
    np.save(out_npy, arr)
    raise SystemExit(0)

out_path = Path(argv[argv.index("-o") + 1])
Image.new("RGB", (64, 64), (12, 34, 56)).save(out_path)
"""
    if sys.platform == "win32":
        # Windows runs no "#!" script: a batch file hands the arguments to the interpreter.
        source = path.with_name(path.name + ".py")
        source.write_text(script, encoding="utf-8")
        launcher = path.with_name(path.name + ".cmd")
        launcher.write_text(f'@"{sys.executable}" "%~dp0{source.name}" %*\r\n', encoding="utf-8")
        return launcher
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_run_edit_job_caches_and_reuses_conditioning_across_edits(tmp_path, monkeypatch):
    cache_dir = tmp_path / "cond-cache"
    monkeypatch.setenv("LOCALSR_EDIT_CONDITIONING_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("LOCALSR_EDIT_CONDITIONING_CACHE", "1")

    log_path = tmp_path / "invocations.jsonl"
    runtime = _write_fake_sd_cli(tmp_path / "sd-cli", log_path)
    (tmp_path / "runtime.json").write_text(json.dumps({"backend": "METAL"}), encoding="utf-8")

    # Fake bundle files for flux2_klein_4b_q4_0
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    dit = bundle_dir / "flux-2-klein-4b-Q4_0.gguf"
    te = bundle_dir / "Qwen3-4B-Q4_K_M.gguf"
    vae = bundle_dir / "flux2-vae.safetensors"
    for f in (dit, te, vae):
        f.write_bytes(b"placeholder")

    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda model, directory, cancel, progress=None: {
            "diffusion": dit,
            "text_encoder": te,
            "vae": vae,
        },
    )

    def _run_direct(command, plan, memory, work, cancel, *, on_line, on_wait, **kw):
        import subprocess

        proc = subprocess.run(command, capture_output=True, text=True, check=False)
        for line in (proc.stdout + "\n" + proc.stderr).splitlines():
            if line:
                on_line(line)
        if proc.returncode != 0:
            raise RuntimeError(f"failed rc={proc.returncode}")

    monkeypatch.setattr(image_edit, "run_guarded", _run_direct)

    src_img = tmp_path / "photo.png"
    Image.new("RGB", (128, 128), (100, 110, 120)).save(src_img)
    memory = EditMemory(
        total_ram=16 * GIB,
        available_ram=12 * GIB,
        unified=True,
        gpu_total=16 * GIB,
        gpu_free=12 * GIB,
        swap_used=0,
        pressure="normal",
    )

    def _run_one(out_name: str, prompt: str, seed: int) -> list:
        msgs: list = []
        req = {
            "job_id": out_name,
            "image_path": str(src_img),
            "output_path": str(tmp_path / f"{out_name}.png"),
            "prompt": prompt,
            "model_id": "flux2_klein_4b_q4_0",
            "bundle_dir": str(bundle_dir),
            "runtime_path": str(runtime),
            "device": "mps",
            "steps": 4,
            "seed": seed,
            "max_dimension": 512,
        }
        image_edit.run_edit_job(req, threading.Event(), msgs.append, sampler=lambda _: memory)
        return msgs

    # Edit 1: cache miss -> 1 DGL call + 1 img_gen call with --cond-file (no --llm, no --cache-mode)
    _run_one("edit1", "Make it a snowy winter evening.", seed=1)
    invocations = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert len(invocations) == 2
    assert "--mode" in invocations[0] and "dgl" in invocations[0]
    assert "--cond-file" in invocations[1] and "--llm" not in invocations[1]
    assert "--cache-mode" not in invocations[1]

    # Edit 2: same prompt, new seed -> cache HIT -> 0 DGL calls, only 1 img_gen with --cond-file!
    msgs2 = _run_one("edit2", "Make it a snowy winter evening.", seed=2)
    invocations = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert len(invocations) == 3
    assert "--mode" not in invocations[2]
    assert "--cond-file" in invocations[2] and "--llm" not in invocations[2]
    assert any("Reused cached prompt conditioning" in getattr(m, "message", "") for m in msgs2)

    # Edit 3: modified text encoder file -> invalidated -> DGL runs again!
    te.write_bytes(b"placeholder-updated-weights")
    _run_one("edit3", "Make it a snowy winter evening.", seed=3)
    invocations = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert len(invocations) == 5
    assert "--mode" in invocations[3] and "dgl" in invocations[3]
    assert "--cond-file" in invocations[4]


def test_dgl_encode_failure_falls_back_to_llm_command(tmp_path, monkeypatch):
    cache_dir = tmp_path / "cond-cache-fallback"
    monkeypatch.setenv("LOCALSR_EDIT_CONDITIONING_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("LOCALSR_EDIT_CONDITIONING_CACHE", "1")

    log_path = tmp_path / "invocations_fb.jsonl"
    runtime = _write_fake_sd_cli(tmp_path / "sd-cli-fb", log_path, fail_dgl=True)
    (tmp_path / "runtime.json").write_text(json.dumps({"backend": "METAL"}), encoding="utf-8")

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    dit = bundle_dir / "flux-2-klein-4b-Q4_0.gguf"
    te = bundle_dir / "Qwen3-4B-Q4_K_M.gguf"
    vae = bundle_dir / "flux2-vae.safetensors"
    for f in (dit, te, vae):
        f.write_bytes(b"placeholder")

    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda model, directory, cancel, progress=None: {
            "diffusion": dit,
            "text_encoder": te,
            "vae": vae,
        },
    )

    def _run_direct(command, plan, memory, work, cancel, *, on_line, on_wait, **kw):
        import subprocess

        proc = subprocess.run(command, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"failed rc={proc.returncode}")

    monkeypatch.setattr(image_edit, "run_guarded", _run_direct)

    src_img = tmp_path / "photo.png"
    Image.new("RGB", (128, 128), (10, 20, 30)).save(src_img)
    memory = EditMemory(
        total_ram=16 * GIB,
        available_ram=12 * GIB,
        unified=True,
        gpu_total=16 * GIB,
        gpu_free=12 * GIB,
        swap_used=0,
        pressure="normal",
    )
    out_file = tmp_path / "fallback.png"
    image_edit.run_edit_job(
        {
            "job_id": "fb",
            "image_path": str(src_img),
            "output_path": str(out_file),
            "prompt": "fallback test",
            "model_id": "flux2_klein_4b_q4_0",
            "bundle_dir": str(bundle_dir),
            "runtime_path": str(runtime),
            "device": "mps",
            "steps": 4,
            "seed": 1,
            "max_dimension": 512,
        },
        threading.Event(),
        lambda _: None,
        sampler=lambda _: memory,
    )
    assert out_file.is_file()
    invocations = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert len(invocations) == 2
    assert "--mode" in invocations[0]
    assert "--llm" in invocations[1] and "--cond-file" not in invocations[1]


def test_remove_generative_build_command_supports_cond_file(tmp_path):
    plan = EditPlan(2 * GIB, 1 * GIB, 4 * GIB, 768, 6 * GIB, "cpu", "cpu")
    files = {
        "diffusion": tmp_path / "dit.gguf",
        "text_encoder": tmp_path / "te.gguf",
        "vae": tmp_path / "vae.safetensors",
    }
    cond = tmp_path / "cached.sdcond"
    cmd = remove_generative.build_command(
        tmp_path / "sd-cli",
        "flux2-klein-4b",
        files,
        tmp_path / "in.png",
        tmp_path / "mask.png",
        tmp_path / "out.png",
        (768, 768),
        42,
        plan,
        "MTL0",
        cond_file=cond,
    )
    assert "--cond-file" in cmd
    assert str(cond) in cmd
    assert "--llm" not in cmd
