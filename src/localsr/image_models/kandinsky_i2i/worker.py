"""Disposable child-process entry point for Kandinsky 5.0 I2I Lite under ``edit_guard``."""

from __future__ import annotations

import json
import signal
import sys
import threading
from pathlib import Path

from localsr.core.disk_space import DiskFullError
from localsr.core.edition import (
    LEGACY_APPLE_SILICON_MACOS_REASON,
    is_legacy_apple_silicon_macos,
)


def main(args: list[str] | None = None) -> int:
    argv = sys.argv[1:] if args is None else list(args)
    if len(argv) != 1:
        print("Usage: --kandinsky-i2i <spec.json>", file=sys.stderr, flush=True)
        return 2
    spec_path = Path(argv[0])
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    if str(spec.get("device") or "").split(":", 1)[0] == "mps" and is_legacy_apple_silicon_macos():
        print(LEGACY_APPLE_SILICON_MACOS_REASON, file=sys.stderr, flush=True)
        return 1
    from .engine import run_two_phase_edit

    cancel = threading.Event()
    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGINT", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None:
                previous_handlers[number] = signal.signal(number, lambda _num, _frame: cancel.set())
    try:
        raw_flash = spec.get("use_flash_attention")
        use_flash = None if raw_flash is None else bool(raw_flash)
        result = run_two_phase_edit(
            image_path=spec["image_path"],
            output_path=spec["output_path"],
            prompt=spec["prompt"],
            negative_prompt=spec.get("negative_prompt", ""),
            files=spec["files"],
            device=spec["device"],
            steps=int(spec["steps"]),
            cfg_scale=float(spec["cfg_scale"]),
            seed=int(spec["seed"]),
            width=int(spec["width"]),
            height=int(spec["height"]),
            quantize_dit_int8=bool(spec.get("quantize_dit_int8", True)),
            stream_text_encoder=bool(spec.get("stream_text_encoder", False)),
            stream_dit_blocks=bool(spec.get("stream_dit_blocks", False)),
            vae_tiling=bool(spec.get("vae_tiling", False)),
            memory_plan=spec.get("memory_plan"),
            allocator_budget_bytes=int(spec.get("allocator_budget_bytes", 0)),
            scratch_dir=spec.get("scratch_dir"),
            use_flash_attention=use_flash,
            cancel_event=cancel,
            on_log=lambda line: print(line, flush=True),
        )
        print(f"kandinsky_i2i_result: {json.dumps(result, sort_keys=True)}", flush=True)
        return 0
    except InterruptedError:
        return 130
    except (MemoryError, DiskFullError) as error:
        print(f"Editing stopped. {error}", file=sys.stderr, flush=True)
        return 75
    except BaseException as error:
        print(f"Kandinsky 5.0 I2I Lite error: {error}", file=sys.stderr, flush=True)
        return 1
    finally:
        for number, handler in previous_handlers.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    raise SystemExit(main())
