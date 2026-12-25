from localsr.core.model_catalog import VIDEO_MODEL_CATALOG, ModelAvailability
from localsr.core.video_memory import (
    GIB,
    choose_video_bundle_from_preview,
    preview_video_bundle,
)

FULL_ENGINES = ("spandrel_image", "seedvr2", "flashvsr", "kandinsky_vsr")
AVAILABLE_VIDEOS = [m for m in VIDEO_MODEL_CATALOG if m.availability == ModelAvailability.AVAILABLE]


def _previews_for(
    device_id: str,
    *,
    device_type: str | None = None,
    gpu_gb: float = 0,
    free_gpu_gb: float = 0,
    ram_gb: float = 16,
    free_ram_gb: float | None = None,
    installed_files: tuple[str, ...] = (),
):
    free_ram = free_ram_gb if free_ram_gb is not None else ram_gb * 0.7
    return [
        preview_video_bundle(
            model,
            device_id=device_id,
            video_engines=FULL_ENGINES,
            device_type=device_type,
            total_gpu_bytes=int(gpu_gb * GIB),
            free_gpu_bytes=int(free_gpu_gb * GIB),
            total_ram_bytes=int(ram_gb * GIB),
            free_ram_bytes=int(free_ram * GIB),
            installed_files=installed_files,
        )
        for model in AVAILABLE_VIDEOS
    ]


def test_video_plan_preview_matches_spec_defaults_table_and_never_defaults_7b():
    # 8 GB GPU + 16 GB RAM (11.2 GiB free): Quick/Best = 3B Q4, 7B refused at 11.2 GiB free & never preset-eligible.
    p8 = _previews_for("cuda:0", gpu_gb=8, free_gpu_gb=7.2, ram_gb=16, free_ram_gb=11.2)
    by_id8 = {p.model_id: p for p in p8}
    assert by_id8["seedvr2_3b_q4"].admitted is True
    assert by_id8["seedvr2_3b_q4"].required_gpu_bytes <= by_id8["seedvr2_3b_q4"].available_gpu_bytes
    assert by_id8["seedvr2_3b_q4"].preset_eligible is True
    assert by_id8["seedvr2_7b_q4"].admitted is False
    assert by_id8["seedvr2_7b_q4"].reason_code == "host_shortage"
    assert by_id8["seedvr2_7b_sharp_q4"].preset_eligible is False
    assert (
        choose_video_bundle_from_preview(
            p8, "quick", device_id="cuda:0", total_gpu_bytes=8 * GIB
        ).model_id
        == "seedvr2_3b_q4"
    )
    assert (
        choose_video_bundle_from_preview(
            p8, "best", device_id="cuda:0", total_gpu_bytes=8 * GIB
        ).model_id
        == "seedvr2_3b_q4"
    )

    # 12 GB GPU: Quick = FlashVSR, Best = 3B Q4.
    p12 = _previews_for("cuda:0", gpu_gb=12, free_gpu_gb=10.8, ram_gb=16, free_ram_gb=11.2)
    assert (
        choose_video_bundle_from_preview(
            p12, "quick", device_id="cuda:0", total_gpu_bytes=12 * GIB
        ).model_id
        == "flashvsr_v11"
    )
    assert (
        choose_video_bundle_from_preview(
            p12, "best", device_id="cuda:0", total_gpu_bytes=12 * GIB
        ).model_id
        == "seedvr2_3b_q4"
    )

    # 16 GB and 20 GB GPU: Quick = FlashVSR, Best = FP8.
    for vram in (16, 20):
        p = _previews_for(
            "cuda:0", gpu_gb=vram, free_gpu_gb=vram * 0.9, ram_gb=16, free_ram_gb=11.2
        )
        assert (
            choose_video_bundle_from_preview(
                p, "quick", device_id="cuda:0", total_gpu_bytes=vram * GIB
            ).model_id
            == "flashvsr_v11"
        )
        assert (
            choose_video_bundle_from_preview(
                p, "best", device_id="cuda:0", total_gpu_bytes=vram * GIB
            ).model_id
            == "seedvr2_3b_fp8"
        )

    # 22 GB and 24 GB GPU: Quick = FlashVSR, Best = Full (3B).
    for vram in (22, 24):
        p = _previews_for(
            "cuda:0", gpu_gb=vram, free_gpu_gb=vram * 0.9, ram_gb=32, free_ram_gb=22.4
        )
        assert (
            choose_video_bundle_from_preview(
                p, "quick", device_id="cuda:0", total_gpu_bytes=vram * GIB
            ).model_id
            == "flashvsr_v11"
        )
        assert (
            choose_video_bundle_from_preview(
                p, "best", device_id="cuda:0", total_gpu_bytes=vram * GIB
            ).model_id
            == "seedvr2_3b"
        )

    # Mac tiers: 8 GB FlashVSR only; 16/24/32/36 GB Flash / 3B Q4 (never FP8); 48/64 GB Flash / Full.
    p_mac8 = _previews_for("mps", ram_gb=8, free_ram_gb=5.33)
    by_id_mac8 = {p.model_id: p for p in p_mac8}
    assert by_id_mac8["flashvsr_v11"].admitted is True
    assert by_id_mac8["seedvr2_3b_q4"].reason_code == "mac_too_small"
    assert (
        choose_video_bundle_from_preview(
            p_mac8, "quick", device_id="mps", total_ram_bytes=8 * GIB
        ).model_id
        == "flashvsr_v11"
    )
    assert (
        choose_video_bundle_from_preview(
            p_mac8, "best", device_id="mps", total_ram_bytes=8 * GIB
        ).model_id
        == "flashvsr_v11"
    )
    for ram in (16, 24, 32, 36):
        p_mac = _previews_for("mps", ram_gb=ram, free_ram_gb=ram * 0.7)
        by_id_mac = {p.model_id: p for p in p_mac}
        assert by_id_mac["seedvr2_3b_fp8"].reason_code == "fp8_unsupported_on_mac"
        for plus_id in ("flashvsr_plus_turbo", "flashvsr_plus_base"):
            assert by_id_mac[plus_id].admitted is False
            assert by_id_mac[plus_id].reason_code == "unsupported_on_mac"
            assert "FP8" not in by_id_mac[plus_id].reason
        assert (
            choose_video_bundle_from_preview(
                p_mac, "quick", device_id="mps", total_ram_bytes=ram * GIB
            ).model_id
            == "flashvsr_v11"
        )
        assert (
            choose_video_bundle_from_preview(
                p_mac, "best", device_id="mps", total_ram_bytes=ram * GIB
            ).model_id
            == "seedvr2_3b_q4"
        )
    for ram in (48, 64):
        p_mac = _previews_for("mps", ram_gb=ram, free_ram_gb=ram * 0.7)
        assert (
            choose_video_bundle_from_preview(
                p_mac, "best", device_id="mps", total_ram_bytes=ram * GIB
            ).model_id
            == "seedvr2_3b"
        )


def test_video_plan_preview_missing_bytes_excludes_installed_shared_vae():
    q4 = next(m for m in AVAILABLE_VIDEOS if m.model_id == "seedvr2_3b_q4")
    vae = next(f for f in q4.files if "vae" in f.filename.lower())
    fresh = preview_video_bundle(
        q4,
        device_id="cuda:0",
        video_engines=FULL_ENGINES,
        total_gpu_bytes=8 * GIB,
        free_gpu_bytes=7 * GIB,
        total_ram_bytes=16 * GIB,
        free_ram_bytes=11 * GIB,
    )
    partial = preview_video_bundle(
        q4,
        device_id="cuda:0",
        video_engines=FULL_ENGINES,
        total_gpu_bytes=8 * GIB,
        free_gpu_bytes=7 * GIB,
        total_ram_bytes=16 * GIB,
        free_ram_bytes=11 * GIB,
        installed_files=(vae.filename,),
    )
    assert fresh.missing_bytes == sum(f.size_bytes for f in q4.files)
    assert partial.missing_bytes == fresh.missing_bytes - vae.size_bytes


def test_seedvr2_preview_rejects_busy_gpu_and_host_even_below_1080p():
    q4 = next(m for m in AVAILABLE_VIDEOS if m.model_id == "seedvr2_3b_q4")
    # The 720p floors are the 1080p ones scaled to the size (about 4.4 GiB GPU, 4.9 GiB RAM).
    for free_gpu, free_ram in [(2, 16), (7, 4)]:
        result = preview_video_bundle(
            q4,
            device_id="cuda:0",
            video_engines=FULL_ENGINES,
            total_gpu_bytes=8 * GIB,
            free_gpu_bytes=free_gpu * GIB,
            total_ram_bytes=16 * GIB,
            free_ram_bytes=free_ram * GIB,
            target_resolution=720,
        )
        assert not result.admitted
        assert not result.preset_eligible


def test_measured_streaming_video_tiers_are_available():
    p8_cuda = _previews_for("cuda:0", device_type="cuda", gpu_gb=8, free_gpu_gb=7.2, ram_gb=16)
    assert {p.model_id: p for p in p8_cuda}["kandinsky_vsr_2_q8"].admitted
    p12_rocm = _previews_for("cuda:0", device_type="rocm", gpu_gb=12, free_gpu_gb=10.8, ram_gb=16)
    by_id_rocm12 = {p.model_id: p for p in p12_rocm}
    assert not by_id_rocm12["kandinsky_vsr_2_q8"].admitted
    assert by_id_rocm12["kandinsky_vsr_2_q8"].reason_code == "gpu_too_small"
    assert by_id_rocm12["flashvsr_v11"].admitted
    p10 = _previews_for("cuda:0", device_type="cuda", gpu_gb=10, free_gpu_gb=9, ram_gb=16)
    assert not {p.model_id: p for p in p10}["flashvsr_v11"].admitted
    assert {p.model_id: p for p in p10}["flashvsr_v11"].reason_code == "gpu_too_small"


def _q4_preview(free_gpu_gb, free_ram_gb, size, *, model_id="seedvr2_3b_q4", low_memory=True):
    model = next(m for m in AVAILABLE_VIDEOS if m.model_id == model_id)
    return preview_video_bundle(
        model,
        device_id="cuda:0",
        video_engines=FULL_ENGINES,
        device_type="cuda",
        total_gpu_bytes=8 * GIB,
        free_gpu_bytes=int(free_gpu_gb * GIB),
        total_ram_bytes=16 * GIB,
        free_ram_bytes=int(free_ram_gb * GIB),
        low_memory=low_memory,
        target_resolution=min(size),
        output_size=size,
    )


def test_seedvr2_cuda_floors_follow_the_output_size():
    # An 8 GB card with the desktop holding about 1.5 GiB ran SeedVR2 Q4 at 540p and 720p
    # before the free-memory gates; the 1080p floors (6.5 GiB GPU, 7.1 GiB RAM) must not
    # refuse those smaller outputs.
    for size in [(960, 540), (1280, 720)]:
        assert _q4_preview(6.4, 11.2, size).admitted
        assert _q4_preview(7.2, 6.0, size).admitted
        assert _q4_preview(7.2, 6.0, size, low_memory=False).admitted
    # The measured 1080p floors still hold at 1080p.
    assert _q4_preview(6.4, 11.2, (1920, 1080)).reason_code == "gpu_shortage"
    assert _q4_preview(7.2, 6.0, (1920, 1080)).reason_code == "host_shortage"
    # A smaller output never needs more than the 1080p floor.
    small = _q4_preview(7.2, 11.2, (960, 540))
    full = _q4_preview(7.2, 11.2, (1920, 1080))
    assert small.required_gpu_bytes < full.required_gpu_bytes
    assert small.required_host_bytes < full.required_host_bytes


def test_mac_plan_preview_gives_seedvr2_what_its_engine_gate_reads(monkeypatch):
    """Lane 447: on a 16 GB Mac with a browser open the preview read the reclaimable pages
    (4.6 GiB) and said SeedVR2 is short of memory, while the engine gate reads what macOS can
    free (hardware.macos_obtainable_memory) and runs it. Other engines keep their reading."""
    from localsr.core import hardware
    from localsr.worker import server as server_mod

    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * GIB, int(4.6 * GIB)))
    sent = []
    monkeypatch.setattr(server_mod, "send_message", sent.append)
    monkeypatch.setattr(server_mod, "_video_engines", lambda: list(FULL_ENGINES))

    def candidates(obtainable):
        monkeypatch.setattr(hardware, "macos_obtainable_memory", lambda: obtainable)
        sent.clear()
        server_mod.WorkerServer()._answer_plan_preview(
            {"request_id": 1, "device_id": "mps", "target_resolution": 540}
        )
        (info,) = sent
        return {entry["model_id"]: entry for entry in info.candidates}

    tight = candidates(None)["seedvr2_3b_q4"]
    assert not tight["admitted"] and tight["reason_code"] == "host_shortage"
    entries = candidates(int(7.5 * GIB))
    assert entries["seedvr2_3b_q4"]["admitted"]
    # FlashVSR needs 5 GB and still reads the 4.6 GiB.
    flashvsr = entries["flashvsr_v11"]
    assert not flashvsr["admitted"] and flashvsr["reason_code"] == "host_shortage"
