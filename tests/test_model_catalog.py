import dataclasses
import hashlib
import io
import json
import re
import shutil
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from localsr.core.model_catalog import (
    AUDIO_MODEL_CATALOG,
    CATALOG_BY_ID,
    FACE_DETECTOR_MODEL,
    INTERPOLATION_MODEL_CATALOG,
    MODEL_CATALOG,
    TEXT_DETECTOR_MODEL,
    VIDEO_CATALOG_BY_ID,
    VIDEO_MODEL_CATALOG,
    CatalogModel,
    ModelDownloadCancelled,
    ModelDownloadError,
    ModelPurpose,
    ModelStore,
    QualityTier,
    SpeedTier,
    default_model_directory,
    download_model,
)


def _synthetic_test_model(
    model_id: str = "synthetic_model",
    content: bytes = b"verified synthetic model content for testing",
    architecture: str = "SPAN",
    scale: int = 4,
    purpose: ModelPurpose = ModelPurpose.ILLUSTRATION,
) -> CatalogModel:
    return CatalogModel(
        model_id=model_id,
        name="Synthetic Model",
        filename=f"{model_id}.pth",
        description="Synthetic model description for testing",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        download_url=f"https://example.test/models/{model_id}.pth",
        architecture=architecture,
        native_scale=scale,
        purposes=(purpose, ModelPurpose.GENERAL),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        speed_factor=0.85,
        memory_factor=0.88,
        time_factor=0.85,
        vram_estimate_mb=800,
    )


def test_desktop_catalog_classifies_model_detail_and_defaults_to_texture():
    catalog = Path(__file__).resolve().parents[1] / "desktop/src-tauri/resources/model-catalog.json"
    manifest = json.loads(catalog.read_text())
    groups = (
        "models",
        "step_downloads",
        "video_models",
        "photo_models",
        "interpolation_models",
        "audio_models",
    )
    models = {model["model_id"]: model["detail"] for group in groups for model in manifest[group]}
    assert set(models.values()) == {"faithful", "texture", "generative"}
    assert _synthetic_test_model().detail == "texture"
    assert models["hat_l_x4_imagenet"] == "faithful"
    assert models["span_photo_x4"] == "texture"
    assert models["kandinsky_imagesr_2_q8"] == "generative"


def test_catalog_has_all_curated_models():
    expected_ids = [
        "hat_s_x4",
        "hat_l_x4_imagenet",
        "denoise_realplksr_1x",
        "nafnet_sidd_width64",
        "esrgan_hfa2k_x4",
        "realplksr_hfa2k_anime_x4",
        "localsr_quick_x4_v1",
        "localsr_best_x4_v1",
        "localsr_anime_x4_v1",
        "localsr_illustration_x4_v1",
        "span_photo_x4",
        "realplksr_nomoswebphoto_x4",
        "realesrgan_x2plus",
        "fbcnn_color",
        "nafnet_gopro_deblur",
        "nafnet_reds_deblur",
        "realesrgan_x4plus",
        "realesrgan_x4plus_anime_6b",
        "swinir_m_real_x4_gan",
        "scunet_color_real_psnr",
        "bhi_dat2_real_x4",
        "realwebphoto_v4_dat2_x4",
        "winky_v2_fast_x4",
        "winky_v2_detailed_x4",
        "ddcolor_modelscope",
        "birefnet_general",
        "migan",
        "cidnet_lowlight",
        "localsr_faces_x1",
        "rawdenoise_treenet",
        "rawdenoise_treenet_xtrans",
        "localsr_diagnosis_v2",
    ]
    catalog_ids = [model.model_id for model in MODEL_CATALOG]
    assert catalog_ids == expected_ids
    assert len(MODEL_CATALOG) == 32

    # Verify uniqueness of IDs and filenames
    assert len({model.model_id for model in MODEL_CATALOG}) == 32
    assert len({model.filename for model in MODEL_CATALOG}) == 32


def test_recent_same_size_rewrite_cannot_reuse_a_checksum_verdict(tmp_path, monkeypatch):
    import time

    model = _synthetic_test_model(content=b"good")
    path = tmp_path / model.filename
    path.write_bytes(b"good")
    original_stat = path.stat()
    real_stat = Path.stat
    # Reproduce Windows returning identical inode/size/timestamps for rapid writes.
    monkeypatch.setattr(
        Path,
        "stat",
        lambda self, *args, **kwargs: (
            original_stat if self == path else real_stat(self, *args, **kwargs)
        ),
    )
    monkeypatch.setattr(time, "time_ns", lambda: original_stat.st_mtime_ns + 100_000_000)
    store = ModelStore(tmp_path)
    assert store.is_installed(model)
    path.write_bytes(b"evil")
    assert not store.is_installed(model)
    path.write_bytes(b"good")
    assert store.is_installed(model)
    path.write_bytes(b"evil")
    monkeypatch.setattr(time, "time_ns", lambda: original_stat.st_mtime_ns + 3_000_000_000)
    assert not store.is_installed(model)


def test_face_detector_is_pinned_but_not_exposed_as_a_restoration_model():
    assert FACE_DETECTOR_MODEL not in MODEL_CATALOG
    assert FACE_DETECTOR_MODEL.filename == "face_landmarker.task"
    assert FACE_DETECTOR_MODEL.size_bytes == 3_758_596
    assert (
        FACE_DETECTOR_MODEL.sha256
        == "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
    )
    # The path carries Google's bundle version, which is not rewritten in place.
    assert re.match(
        r"https://storage\.googleapis\.com/mediapipe-models/face_landmarker/face_landmarker/"
        r"float16/1/face_landmarker\.task$",
        FACE_DETECTOR_MODEL.download_url,
    )
    # Trained by Google on consented smartphone images (the model cards), not on a face
    # dataset with research-only terms: YuNet, trained on WIDER FACE, is not shipped.
    assert FACE_DETECTOR_MODEL.license_name == "Apache-2.0"
    assert "yunet" not in FACE_DETECTOR_MODEL.model_id


def test_text_detector_is_pinned_but_not_exposed_as_a_model_to_pick():
    assert TEXT_DETECTOR_MODEL not in MODEL_CATALOG
    assert TEXT_DETECTOR_MODEL.filename == "ch_PP-OCRv4_det_infer.onnx"
    assert TEXT_DETECTOR_MODEL.size_bytes == 4_745_517
    assert (
        TEXT_DETECTOR_MODEL.sha256
        == "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9"
    )
    # A commit of the Hugging Face repository, not a branch: the file at that URL cannot change.
    assert re.match(
        r"https://huggingface\.co/SWHL/RapidOCR/resolve/[0-9a-f]{40}/PP-OCRv4/",
        TEXT_DETECTOR_MODEL.download_url,
    )
    assert TEXT_DETECTOR_MODEL.license_name == "Apache-2.0"
    assert TEXT_DETECTOR_MODEL.license_url.startswith("https://")


def test_catalog_attributes_and_integrity():
    hex_pattern = re.compile(r"^[0-9a-f]{64}$")
    for model in MODEL_CATALOG:
        assert isinstance(model.model_id, str) and len(model.model_id) > 0
        assert isinstance(model.name, str) and len(model.name) > 0
        # Checkpoints load through Spandrel; Dust & scratches, Photo Check and RAW denoise are
        # ONNX graphs.
        assert isinstance(model.filename, str) and model.filename.endswith(
            (".onnx",)
            if model.stage_kind in {"inpaint", "diagnosis", "rawdenoise"}
            else (".pth", ".safetensors")
        )
        assert isinstance(model.description, str) and len(model.description) > 0
        assert model.size_bytes > 0
        assert model.size_megabytes == model.size_bytes / 1_000_000
        assert hex_pattern.match(model.sha256) is not None, f"Invalid SHA-256 for {model.model_id}"
        assert model.download_url.startswith("https://")
        assert model.native_scale in (1, 2, 4)
        assert len(model.purposes) >= 1
        assert all(isinstance(p, ModelPurpose) for p in model.purposes)
        assert model.license_name in {
            "Apache-2.0",
            "CC-BY-4.0",
            "CC BY 4.0",
            "CC BY-NC-SA 4.0",
            "BSD-3-Clause",
            "MIT",
            "PolyForm-Shield-1.0.0",
        }
        assert len(model.author) > 0
        assert 0.0 < model.memory_factor <= 2.0
        assert 0.0 < model.time_factor <= 2.0
        assert 0.0 < model.speed_factor <= 1.0
        assert model.vram_estimate_mb >= 0
        assert model.commercial_use_status in {"allowed", "not-allowed", "unclear"}

    # No checkpoint with unclear rights is offered.
    assert {model.commercial_use_status for model in MODEL_CATALOG} <= {"allowed", "not-allowed"}
    assert "hat_s_x4_face" not in CATALOG_BY_ID
    assert "hat_l_x4_face" not in CATALOG_BY_ID

    for model_id in ("realplksr_hfa2k_anime_x4", "realplksr_nomoswebphoto_x4"):
        model = CATALOG_BY_ID.get(model_id)
        assert model is not None
        assert model.commercial_use_status == "allowed"
        assert model.license_name == "CC BY 4.0"
        assert model.source_url.startswith("https://huggingface.co/Phips/")

    native_x2 = CATALOG_BY_ID.get("realesrgan_x2plus")
    assert native_x2 is not None
    assert native_x2.native_scale == 2
    assert native_x2.architecture == "RealESRGAN"
    assert native_x2.license_name == "BSD-3-Clause"
    assert native_x2.sha256 == "49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb"

    deblock = CATALOG_BY_ID.get("fbcnn_color")
    assert deblock is not None
    assert deblock.native_scale == 1
    assert deblock.purposes == (ModelPurpose.RESTORATION, ModelPurpose.PHOTO)
    assert deblock.license_name == "Apache-2.0"
    assert deblock.sha256 == "8b0e4ef23d59cf7ac934a342cb31a17619e4fa4a0b3374a9d78c5174312387e8"


def test_spandrel_compatible_models_metadata():
    esrgan_hfa2k = CATALOG_BY_ID.get("esrgan_hfa2k_x4")
    assert esrgan_hfa2k is not None
    assert esrgan_hfa2k.name == "ESRGAN 4x HFA2k — Best"
    assert esrgan_hfa2k.architecture == "ESRGAN"
    assert esrgan_hfa2k.scale == 4
    assert ModelPurpose.ILLUSTRATION in esrgan_hfa2k.purposes
    assert "4xHFA2k/4xHFA2k.pth" in esrgan_hfa2k.download_url
    assert esrgan_hfa2k.quality_tier == QualityTier.MAXIMUM
    assert esrgan_hfa2k.speed_tier == SpeedTier.MEDIUM
    assert esrgan_hfa2k.license_name == "CC BY 4.0"
    assert esrgan_hfa2k.commercial_use_status == "allowed"
    assert esrgan_hfa2k.preset_eligible

    # 1. RealPLKSR Anime
    anime = CATALOG_BY_ID.get("realplksr_hfa2k_anime_x4")
    assert anime is not None
    assert anime.name == "RealPLKSR 4x HFA2k — Anime"
    assert anime.architecture == "RealPLKSR"
    assert anime.scale == 4
    assert ModelPurpose.ILLUSTRATION in anime.purposes
    assert "4xHFA2k_ludvae_realplksr_dysample.pth" in anime.download_url
    assert anime.speed_factor == 0.85
    assert anime.memory_factor == 0.88
    assert anime.quality_tier == QualityTier.HIGH
    assert anime.role == "Anime frames; can soften fine lines"
    assert "soften fine lines and screentones" in anime.description
    assert "darken white paper" in anime.description
    assert "reduce colour saturation" in anime.description
    assert anime.preset_eligible

    # 2. SPAN Photo
    span_photo = CATALOG_BY_ID.get("span_photo_x4")
    assert span_photo is not None
    assert span_photo.name == "SPAN 4x NomosUni — Quick"
    assert span_photo.architecture == "SPAN"
    assert span_photo.scale == 4
    assert ModelPurpose.PHOTO in span_photo.purposes
    assert "4xNomosUni_span_multijpg.pth" in span_photo.download_url
    assert span_photo.speed_factor == 0.96
    assert span_photo.memory_factor == 0.92
    assert span_photo.speed_tier == SpeedTier.FAST
    assert "Quick used it before LocalSR Photo S" in span_photo.description

    # 3. RealPLKSR NomosWebPhoto
    realplksr = CATALOG_BY_ID.get("realplksr_nomoswebphoto_x4")
    assert realplksr is not None
    assert realplksr.name == "RealPLKSR 4x NomosWebPhoto — Best"
    assert realplksr.architecture == "RealPLKSR"
    assert realplksr.scale == 4
    assert ModelPurpose.PHOTO in realplksr.purposes
    assert "4xNomosWebPhoto_RealPLKSR.pth" in realplksr.download_url
    assert realplksr.speed_factor == 0.70
    assert realplksr.memory_factor == 0.80
    assert realplksr.vram_estimate_mb == 1200
    assert "The Best preset uses it on graphics cards and Macs" in realplksr.description

    # 4. NAFNet Deblur
    nafnet_deblur = CATALOG_BY_ID.get("nafnet_gopro_deblur")
    assert nafnet_deblur is not None
    assert nafnet_deblur.name == "NAFNet GoPro Deblur"
    assert nafnet_deblur.architecture == "NAFNet"
    assert nafnet_deblur.scale == 1
    assert ModelPurpose.DEBLUR in nafnet_deblur.purposes
    assert ModelPurpose.RESTORATION in nafnet_deblur.purposes
    assert "NAFNet-GoPro-width64.pth" in nafnet_deblur.download_url
    assert nafnet_deblur.speed_factor == 0.65
    assert nafnet_deblur.memory_factor == 0.75
    assert nafnet_deblur.quality_tier == QualityTier.MAXIMUM
    assert nafnet_deblur.preset_eligible is True
    assert "Single-image camera motion deblurring model" in nafnet_deblur.description

    # 4b. NAFNet REDS Deblur: the same weights Qualcomm hosts for its AI Hub model (the file is
    # byte-identical to the Hugging Face copy), MIT through the NAFNet repository.
    reds = CATALOG_BY_ID["nafnet_reds_deblur"]
    assert reds.name == "NAFNet REDS Deblur"
    assert (reds.architecture, reds.scale, reds.fixes) == ("NAFNet", 1, nafnet_deblur.fixes)
    assert reds.purposes == nafnet_deblur.purposes
    assert reds.filename == "NAFNet-REDS-width64.pth" and reds.license_name == "MIT"
    assert reds.sha256 == "175fe8b3cdf3abedfbc87769779c3d9f491e05bb2e73ea9d627883f90a4b2df3"
    assert reds.size_bytes == 271_756_689
    assert reds.download_url.startswith("https://qaihub-public-assets.s3.us-west-2.amazonaws.com/")
    assert reds.source_url == "https://github.com/megvii-research/NAFNet"
    assert reds.quality_tier < nafnet_deblur.quality_tier
    assert reds.preset_eligible is False
    assert "strong defocus" in reds.description.lower()
    assert "leave a sharp" not in reds.description.lower()

    # 5. LocalSR Quick and Best (PULSE)
    localsr_quick = CATALOG_BY_ID.get("localsr_quick_x4_v1")
    assert localsr_quick is not None
    assert localsr_quick.name == "LocalSR Photo S"
    assert localsr_quick.architecture == "PULSE"
    assert localsr_quick.scale == 4
    assert localsr_quick.purposes == (ModelPurpose.PHOTO,)
    assert localsr_quick.size_bytes == 2_479_984
    assert (
        localsr_quick.sha256 == "73e4b540753cbe8ba2897cef2c6c3e8e51436835fa6c67217a997c3e1b13ea17"
    )
    assert (
        localsr_quick.download_url
        == "https://github.com/HerRei/localsr-models/releases/download/v1/4xLocalSRPhoto_PULSE-64x8.safetensors"
    )
    assert localsr_quick.license_name == "CC BY 4.0"
    assert localsr_quick.author == "Hermes Reisner"
    assert localsr_quick.source_url == "https://github.com/HerRei/localsr-models"

    localsr_best = CATALOG_BY_ID.get("localsr_best_x4_v1")
    assert localsr_best is not None
    assert localsr_best.name == "LocalSR Photo M"
    assert localsr_best.architecture == "PULSE"
    assert localsr_best.scale == 4
    assert localsr_best.purposes == (ModelPurpose.PHOTO,)
    assert localsr_best.size_bytes == 8_142_848
    assert localsr_best.sha256 == "5446207377284658a3c306dd5eac0aa2662f4f9344ee10f59ea3ab4ec67c18c1"
    assert (
        localsr_best.download_url
        == "https://github.com/HerRei/localsr-models/releases/download/v1/4xLocalSRPhoto_PULSE-96x12.safetensors"
    )
    assert localsr_best.license_name == "CC BY 4.0"
    assert localsr_best.author == "Hermes Reisner"
    assert localsr_best.source_url == "https://github.com/HerRei/localsr-models"

    # 6. LocalSR Anime S and Illustration S (PULSE v2)
    localsr_anime = CATALOG_BY_ID.get("localsr_anime_x4_v1")
    assert localsr_anime is not None
    assert localsr_anime.name == "LocalSR Anime S"
    assert localsr_anime.architecture == "PULSE"
    assert localsr_anime.scale == 4
    assert localsr_anime.purposes == (ModelPurpose.ANIME,)
    assert localsr_anime.size_bytes == 2_480_144
    assert (
        localsr_anime.sha256 == "ed1e2362b26ac17daa45fcf38b4dbe6681140692eace712e0a0e32debc62212a"
    )
    assert localsr_anime.license_name == "CC BY 4.0"
    assert localsr_anime.commercial_use_status == "allowed"

    localsr_illus = CATALOG_BY_ID.get("localsr_illustration_x4_v1")
    assert localsr_illus is not None
    assert localsr_illus.name == "LocalSR Illustration S"
    assert localsr_illus.architecture == "PULSE"
    assert localsr_illus.scale == 4
    assert localsr_illus.purposes == (ModelPurpose.ILLUSTRATION,)
    assert localsr_illus.size_bytes == 2_480_120
    assert (
        localsr_illus.sha256 == "841e1355950dee94b32d2bd1eb1d43e424f95f14ab4ce368987a6114b2d3630a"
    )
    assert localsr_illus.license_name == "CC BY 4.0"
    assert localsr_illus.commercial_use_status == "allowed"


def test_video_model_catalog_tiers():
    seed_fp16 = VIDEO_CATALOG_BY_ID["seedvr2_3b"]
    seed_fp8 = VIDEO_CATALOG_BY_ID["seedvr2_3b_fp8"]
    flash = VIDEO_CATALOG_BY_ID["flashvsr_v11"]
    assert (seed_fp16.quality_tier, seed_fp16.speed_tier) == (4, 0)
    assert (seed_fp8.quality_tier, seed_fp8.speed_tier) == (4, 0)
    seed_q4 = VIDEO_CATALOG_BY_ID["seedvr2_3b_q4"]
    assert (seed_q4.quality_tier, seed_q4.speed_tier) == (4, 0)
    for model_id in ("seedvr2_7b_q4", "seedvr2_7b_sharp_q4"):
        assert VIDEO_CATALOG_BY_ID[model_id].speed_tier == 0
    assert (flash.quality_tier, flash.speed_tier) == (3, 1)

    slowest_image_speed = min(model.speed_tier for model in MODEL_CATALOG)
    for model in VIDEO_MODEL_CATALOG:
        assert 1 <= model.quality_tier <= 4
        assert 0 <= model.speed_tier <= 3
        # Live ×2 is the one video model built for speed: whole 720p frames on the Neural Engine.
        if model.model_id != "localsr_live_x2_v1":
            assert model.speed_tier <= slowest_image_speed
    live = VIDEO_CATALOG_BY_ID["localsr_live_x2_v1"]
    assert (live.quality_tier, live.speed_tier) == (2, 3)

    for model in (*INTERPOLATION_MODEL_CATALOG, *AUDIO_MODEL_CATALOG):
        assert model.quality_tier == 0
        assert model.speed_tier == 0


def test_model_purpose_enum():
    assert ModelPurpose.GENERAL == "general"
    assert ModelPurpose.PHOTO == "photo"
    assert ModelPurpose.ANIME == "anime"
    assert ModelPurpose.ILLUSTRATION == "illustration"
    assert ModelPurpose.DENOISE == "denoise"
    assert ModelPurpose.DEBLUR == "deblur"
    assert ModelPurpose.COLORIZE == "colorize"
    assert ModelPurpose.RESTORATION == "restoration"
    assert ModelPurpose.FACE == "face"
    assert ModelPurpose.VIDEO == "video"


def test_catalog_model_properties_and_immutability():
    model = CATALOG_BY_ID.get("realplksr_hfa2k_anime_x4")
    assert model is not None
    assert model.scale == 4
    assert model.file_size_bytes == model.size_bytes
    assert model.purpose == ModelPurpose.ILLUSTRATION

    with pytest.raises(dataclasses.FrozenInstanceError):
        model.name = "Mutated Name"  # type: ignore[misc]


def test_model_download_atomic_and_verified(tmp_path: Path):
    content = b"verified model bytes for testing"
    model = _synthetic_test_model(content=content)
    destination = tmp_path / model.filename
    progress_updates: list[tuple[int, int]] = []

    def mock_opener(_request, timeout: float):
        assert timeout == 15.0
        return io.BytesIO(content)

    result_path = download_model(
        model,
        destination,
        opener=mock_opener,
        chunk_size=8,
        progress_callback=lambda done, total: progress_updates.append((done, total)),
    )

    assert result_path == destination
    assert destination.is_file()
    assert destination.read_bytes() == content
    assert progress_updates[-1] == (len(content), len(content))
    assert not (tmp_path / f"{model.filename}.part").exists()
    assert ModelStore(tmp_path).is_installed(model)


def test_model_download_checksum_failure_unlinks_partial(tmp_path: Path):
    expected_content = b"expected original content"
    corrupt_content = b"tampered original content"
    assert len(expected_content) == len(corrupt_content)
    model = _synthetic_test_model(content=expected_content)
    destination = tmp_path / model.filename

    def corrupt_opener(_request, timeout: float):
        return io.BytesIO(corrupt_content)

    with pytest.raises(ModelDownloadError, match="failed SHA-256 verification"):
        download_model(
            model,
            destination,
            opener=corrupt_opener,
        )

    assert not destination.exists()
    assert not (tmp_path / f"{model.filename}.part").exists()
    assert not ModelStore(tmp_path).is_installed(model)


def test_model_download_size_mismatch_fails_and_cleans_up(tmp_path: Path):
    expected_content = b"expected original content"
    oversized_content = b"this content is much larger than expected by size_bytes"
    model = _synthetic_test_model(content=expected_content)
    destination = tmp_path / model.filename

    def oversized_opener(_request, timeout: float):
        return io.BytesIO(oversized_content)

    with pytest.raises(ModelDownloadError, match="Download produced"):
        download_model(
            model,
            destination,
            opener=oversized_opener,
        )

    assert not destination.exists()
    assert not (tmp_path / f"{model.filename}.part").exists()


def test_model_download_never_writes_past_the_pinned_size(tmp_path: Path):
    model = _synthetic_test_model(content=b"x" * 64)
    destination = tmp_path / model.filename
    partial = tmp_path / f"{model.filename}.part"
    reads = []

    class Endless:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            # What is on disk before this read must still be within the pinned size.
            assert not partial.exists() or partial.stat().st_size <= model.size_bytes
            reads.append(size)
            assert len(reads) < 1000, "the download kept reading an endless response"
            return b"y" * size

    with pytest.raises(ModelDownloadError, match="Download produced more than"):
        download_model(
            model, destination, opener=lambda _request, timeout: Endless(), chunk_size=48
        )

    assert not destination.exists()
    assert not partial.exists()


def test_model_download_rejects_the_chunk_that_would_exceed_the_size_before_writing(
    tmp_path: Path,
):
    model = _synthetic_test_model(content=b"x" * 16)
    partial = tmp_path / f"{model.filename}.part"
    written = []
    real_open = Path.open

    def spying_open(self, *args, **kwargs):
        handle = real_open(self, *args, **kwargs)
        if self == partial:
            real_write = handle.write
            handle.write = lambda data: written.append(len(data)) or real_write(data)
        return handle

    with patch.object(Path, "open", spying_open):
        with pytest.raises(ModelDownloadError, match="Download produced more than"):
            download_model(
                model,
                tmp_path / model.filename,
                opener=lambda _request, timeout: io.BytesIO(b"y" * 1000),
                chunk_size=100,
            )
    assert sum(written) <= model.size_bytes
    assert not partial.exists()


def test_model_download_stops_when_the_server_trickles_past_the_time_limit(tmp_path: Path):
    import time

    model = _synthetic_test_model(content=b"x" * 100_000)
    partial = tmp_path / f"{model.filename}.part"
    reads = []

    class Trickle:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _size):
            reads.append(1)
            assert len(reads) < 2000, "the download never gave up on a trickling response"
            time.sleep(0.01)
            return b"y"

    started = time.monotonic()
    with pytest.raises(ModelDownloadError, match="took too long"):
        download_model(
            model,
            tmp_path / model.filename,
            opener=lambda _request, timeout: Trickle(),
            chunk_size=1,
            max_seconds=0.2,
        )

    assert time.monotonic() - started < 5
    assert not (tmp_path / model.filename).exists()
    # The bytes that did arrive stay for a later resume, as after a cancel.
    assert partial.exists() and partial.stat().st_size < model.size_bytes


def test_a_buffered_read_that_blocks_for_a_large_request_does_not_hold_the_download(
    tmp_path: Path,
):
    import time

    model = _synthetic_test_model(content=b"x" * 100_000)
    reads = []

    class BlocksOnLargeReads:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size=-1):
            # A buffered read waits until the whole request is filled: hours at a trickle.
            raise AssertionError("read() would block until its full size arrived")

        def read1(self, size=-1):
            assert size <= 1024 * 1024
            reads.append(size)
            time.sleep(0.01)
            return b"y"

    started = time.monotonic()
    with pytest.raises(ModelDownloadError, match="took too long"):
        download_model(
            model,
            tmp_path / model.filename,
            opener=lambda _request, timeout: BlocksOnLargeReads(),
            max_seconds=0.2,
        )
    assert time.monotonic() - started < 5
    assert reads


def test_each_wait_for_download_bytes_is_limited_by_the_remaining_time(tmp_path: Path):
    model = _synthetic_test_model(content=b"x" * 100_000)
    timeouts = []

    class Socket:
        def settimeout(self, seconds):
            timeouts.append(seconds)

    class Response:
        fp = type("Fp", (), {"raw": type("Raw", (), {"_sock": Socket()})()})()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read1(self, size=-1):
            return b""

    with pytest.raises(ModelDownloadError):
        download_model(
            model,
            tmp_path / model.filename,
            opener=lambda _request, timeout: Response(),
            max_seconds=3.0,
            max_attempts=1,
        )
    assert timeouts and all(0 < seconds <= 3.0 for seconds in timeouts)


def test_model_download_cancellation_preserves_partial(tmp_path: Path):
    content = b"a" * 1024 * 1024  # 1MB
    model = _synthetic_test_model(content=content)
    destination = tmp_path / model.filename
    cancel_event = threading.Event()

    class ChunkingStream(io.BytesIO):
        def read1(self, size=-1):
            cancel_event.set()
            return super().read1(size)

    def cancel_opener(_request, timeout: float):
        return ChunkingStream(content)

    with pytest.raises(ModelDownloadCancelled, match="cancelled"):
        download_model(
            model,
            destination,
            opener=cancel_opener,
            cancel_event=cancel_event,
            chunk_size=1024,
        )

    assert not destination.exists()
    partial_file = tmp_path / f"{model.filename}.part"
    assert partial_file.exists()
    assert partial_file.stat().st_size > 0


def test_model_download_resumes_range_request(tmp_path: Path):
    full_content = b"0123456789ABCDEF" * 1024  # 16KB
    model = _synthetic_test_model(content=full_content)
    destination = tmp_path / model.filename
    partial_file = tmp_path / f"{model.filename}.part"

    # Pre-write half the file
    half_length = len(full_content) // 2
    partial_file.write_bytes(full_content[:half_length])

    recorded_headers = {}

    class Response206(io.BytesIO):
        status = 206

    def range_opener(request, timeout: float):
        recorded_headers.update(request.headers)
        return Response206(full_content[half_length:])

    download_model(
        model,
        destination,
        opener=range_opener,
        chunk_size=1024,
    )

    assert destination.is_file()
    assert destination.read_bytes() == full_content
    assert recorded_headers.get("Range") == f"bytes={half_length}-"
    assert not partial_file.exists()


def test_model_download_insufficient_disk_space(tmp_path: Path):
    content = b"model content"
    model = _synthetic_test_model(content=content)
    destination = tmp_path / model.filename

    # Mock disk_usage to return 0 free bytes
    with patch.object(
        shutil, "disk_usage", return_value=shutil._ntuple_diskusage(100000, 100000, 0)
    ):
        with pytest.raises(ModelDownloadError, match="Not enough disk space"):
            download_model(model, destination)


def test_large_model_download_preserves_its_disk_margin(tmp_path: Path):
    model = dataclasses.replace(_synthetic_test_model(), size_bytes=7_000_000_000)
    destination = tmp_path / model.filename
    with patch.object(
        shutil,
        "disk_usage",
        return_value=shutil._ntuple_diskusage(256_000_000_000, 248_100_000_000, 7_900_000_000),
    ):
        with pytest.raises(ModelDownloadError, match="Need about 8050 MB, but only 7900 MB"):
            download_model(model, destination, opener=lambda *_: pytest.fail("download started"))


def test_model_download_resume_needs_room_only_for_what_is_still_missing(tmp_path: Path):
    full_content = b"0123456789ABCDEF" * 1024  # 16 KB
    model = _synthetic_test_model(content=full_content)
    destination = tmp_path / model.filename
    kept = len(full_content) * 3 // 4
    (tmp_path / f"{model.filename}.part").write_bytes(full_content[:kept])

    class Response206(io.BytesIO):
        status = 206

    # Room for the last quarter but not for the whole file: the first 12 KB already sit
    # on the disk.
    room = (len(full_content) - kept) * 2
    with patch.object(
        shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10**6, 10**6 - room, room)
    ):
        download_model(
            model,
            destination,
            opener=lambda request, timeout: Response206(full_content[kept:]),
            chunk_size=1024,
        )
    assert destination.read_bytes() == full_content
    # Starting afresh with that little room is still refused.
    destination.unlink()
    with patch.object(
        shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10**6, 10**6 - room, room)
    ):
        with pytest.raises(ModelDownloadError, match="Not enough disk space"):
            download_model(model, destination)


def test_model_store_is_installed(tmp_path: Path):
    store = ModelStore(tmp_path)
    model = _synthetic_test_model(content=b"model payload")
    model_path = store.path_for(model)

    assert not store.is_installed(model)

    # Incomplete file size
    model_path.write_bytes(b"short")
    assert not store.is_installed(model)

    # Exact size and checksum match
    model_path.write_bytes(b"model payload")
    assert store.is_installed(model)

    # A same-size replacement must not be trusted merely because its length matches.
    model_path.write_bytes(b"evil! payload")
    assert not store.is_installed(model)


def test_default_model_directory(monkeypatch, tmp_path):
    monkeypatch.delenv("LOCALSR_MODEL_DIR", raising=False)
    dir_path = default_model_directory()
    assert isinstance(dir_path, Path)
    assert dir_path.name == "models"

    custom = tmp_path / "external-models"
    monkeypatch.setenv("LOCALSR_MODEL_DIR", str(custom))
    assert default_model_directory() == custom


def test_specialist_models_stay_out_of_the_presets():
    expected = {
        "bhi_dat2_real_x4",
        "realwebphoto_v4_dat2_x4",
        "birefnet_general",
        "migan",
        "cidnet_lowlight",
        "localsr_faces_x1",
        "localsr_diagnosis_v2",
        "localsr_anime_x4_v1",
        "localsr_illustration_x4_v1",
        "nafnet_reds_deblur",
        "winky_v2_fast_x4",
        "winky_v2_detailed_x4",
        "rawdenoise_treenet",
        "rawdenoise_treenet_xtrans",
    }
    assert {model.model_id for model in MODEL_CATALOG if not model.preset_eligible} == expected


@pytest.mark.parametrize("corrupt", [False, True])
def test_complete_partial_is_verified_before_request(tmp_path, corrupt):
    content = b"verified model bytes"
    model = _synthetic_test_model(content=content)
    destination = tmp_path / model.filename
    destination.with_name(f"{destination.name}.part").write_bytes(
        b"x" * len(content) if corrupt else content
    )
    requests = []

    def opener(request, timeout):
        requests.append(request)
        assert not request.has_header("Range")
        return io.BytesIO(content)

    assert download_model(model, destination, opener=opener).read_bytes() == content
    assert len(requests) == int(corrupt)


def test_no_catalog_text_promises_apple_hardware_unconditionally():
    import json
    import re

    from localsr.core.model_catalog import (
        AUDIO_MODEL_CATALOG,
        INTERPOLATION_MODEL_CATALOG,
        MODEL_CATALOG,
        PENDING_DIAGNOSIS_MODEL,
        PHOTO_MODEL_CATALOG,
        STEP_DOWNLOADS,
        VIDEO_MODEL_CATALOG,
    )

    apple_re = re.compile(
        r"\b(?:Apple|Neural Engine|Core\s*ML|Metal|Mac|macOS|M[1-4]|MLX)\b",
        re.IGNORECASE,
    )
    qualified_re = re.compile(
        r"\b(?:CUDA|ROCm|NVIDIA|AMD|CPU|Vulkan|DirectML|OpenVINO|"
        r"graphics\s+(?:card|memory)|on\s+(?:a\s+Mac|an\s+M[1-4])|Measured\s+on|"
        r"\d+\s*GB\s+(?:Apple\s+silicon\s+)?Macs?)\b",
        re.IGNORECASE,
    )

    root = Path(__file__).resolve().parents[1]
    raw_edit = json.loads(
        (root / "src" / "localsr" / "core" / "edit_catalog.json").read_text(encoding="utf-8")
    )
    edit_entries = raw_edit["models"] if isinstance(raw_edit, dict) else raw_edit
    desktop_manifest = json.loads(
        (root / "desktop" / "src-tauri" / "resources" / "model-catalog.json").read_text(
            encoding="utf-8"
        )
    )

    items: list[tuple[str, str, str]] = []
    for entry in (
        *MODEL_CATALOG,
        *STEP_DOWNLOADS.values(),
        PENDING_DIAGNOSIS_MODEL,
        *VIDEO_MODEL_CATALOG,
        *INTERPOLATION_MODEL_CATALOG,
        *AUDIO_MODEL_CATALOG,
        *PHOTO_MODEL_CATALOG,
    ):
        for field in ("name", "role", "summary", "description", "variant"):
            value = getattr(entry, field, "")
            if isinstance(value, str) and value:
                items.append((f"python:{entry.model_id}", field, value))

    for source_name, group in (
        ("edit_catalog.json", edit_entries),
        *(
            (f"model-catalog.json:{section}", desktop_manifest.get(section, ()))
            for section in (
                "models",
                "step_downloads",
                "video_models",
                "interpolation_models",
                "audio_models",
                "photo_models",
            )
        ),
    ):
        for entry in group:
            model_id = entry.get("model_id", "<unknown>")
            for field in ("name", "role", "summary", "description", "variant"):
                value = entry.get(field, "")
                if isinstance(value, str) and value:
                    items.append((f"{source_name}:{model_id}", field, value))

    unconditional: list[str] = []
    for where, field, text in items:
        for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
            if apple_re.search(sentence) and not qualified_re.search(sentence):
                unconditional.append(f"{where}.{field}: {sentence}")

    assert not unconditional, "\n".join(unconditional)


def test_download_model_refuses_unset_revision_placeholder_without_network(tmp_path: Path):
    from localsr.core.model_catalog import HELD_VINTAGE_MODELS

    film = HELD_VINTAGE_MODELS[0]
    requests = []

    def spy_opener(request, timeout: float):
        requests.append(request.full_url)
        raise AssertionError("unpublished placeholder URL must not open a network connection")

    with pytest.raises(ModelDownloadError, match="not available for download yet"):
        download_model(film, tmp_path / film.filename, opener=spy_opener, max_attempts=2)

    assert not requests
    assert not (tmp_path / film.filename).exists()
    assert not (tmp_path / f"{film.filename}.part").exists()


def test_open_download_refuses_https_to_http_redirect():
    import urllib.request

    from localsr.core.model_catalog import _HttpsOnlyRedirectHandler

    handler = _HttpsOnlyRedirectHandler()
    req = urllib.request.Request("https://example.test/models/a.safetensors")
    with pytest.raises(ModelDownloadError, match="left HTTPS"):
        handler.redirect_request(
            req, None, 302, "Found", {}, "http://cdn.example.test/models/a.safetensors"
        )
    redirected = handler.redirect_request(
        req, None, 302, "Found", {}, "https://cdn.example.test/models/a.safetensors"
    )
    assert redirected is not None
    assert redirected.full_url == "https://cdn.example.test/models/a.safetensors"


def test_download_model_rejects_invalid_206_content_range_and_removes_partial(tmp_path: Path):
    content = bytes(range(256))
    model = _synthetic_test_model(content=content)
    destination = tmp_path / model.filename
    partial = tmp_path / f"{model.filename}.part"
    partial.write_bytes(content[:64])

    class BadRange206(io.BytesIO):
        status = 206
        headers = {"Content-Range": "bytes 0-191/256"}

    with pytest.raises(ModelDownloadError, match="invalid resume range"):
        download_model(
            model,
            destination,
            opener=lambda _req, timeout: BadRange206(content[:192]),
            max_attempts=2,
            retry_wait_seconds=0.01,
        )

    assert not destination.exists()
    assert not partial.exists()


def test_download_model_does_not_retry_http_404_or_disk_full_or_read_only_folder(tmp_path: Path):
    import errno
    import os
    import sys
    import urllib.error

    model = _synthetic_test_model(content=b"x" * 128)

    # 1. HTTP 404 is permanent: fail on first attempt without sleeping/retrying.
    calls_404 = 0

    def opener_404(req, timeout: float):
        nonlocal calls_404
        calls_404 += 1
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    with pytest.raises(ModelDownloadError, match="HTTP 404"):
        download_model(
            model,
            tmp_path / "m404" / model.filename,
            opener=opener_404,
            max_attempts=4,
            retry_wait_seconds=0.05,
        )
    assert calls_404 == 1

    # 2. Mid-stream ENOSPC is immediate: fail on first attempt with plain disk-space message.
    calls_enospc = 0

    class EnospcStream:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read1(self, _n=-1):
            raise OSError(errno.ENOSPC, "No space left on device")

    def opener_enospc(_req, timeout: float):
        nonlocal calls_enospc
        calls_enospc += 1
        return EnospcStream()

    with pytest.raises(ModelDownloadError, match="Not enough disk space"):
        download_model(
            model,
            tmp_path / "enospc" / model.filename,
            opener=opener_enospc,
            max_attempts=4,
            retry_wait_seconds=0.05,
        )
    assert calls_enospc == 1

    # 3. Read-only folder raises ModelDownloadError immediately without retrying.
    if sys.platform != "win32" and os.geteuid() != 0:
        ro = tmp_path / "readonly"
        ro.mkdir()
        os.chmod(ro, 0o555)
        calls_ro = 0

        def opener_ro(_req, timeout: float):
            nonlocal calls_ro
            calls_ro += 1
            return io.BytesIO(b"x" * 128)

        try:
            with pytest.raises(ModelDownloadError, match="model folder"):
                download_model(
                    model,
                    ro / "sub" / model.filename,
                    opener=opener_ro,
                    max_attempts=4,
                    retry_wait_seconds=0.05,
                )
            assert calls_ro == 0
            with pytest.raises(ModelDownloadError, match="model folder"):
                download_model(
                    model,
                    ro / model.filename,
                    opener=opener_ro,
                    max_attempts=4,
                    retry_wait_seconds=0.05,
                )
            assert calls_ro <= 1
        finally:
            os.chmod(ro, 0o755)


def test_download_model_waits_between_early_eof_retries(tmp_path: Path):
    import time

    content = b"0123456789ABCDEF" * 8
    model = _synthetic_test_model(content=content)
    calls = 0

    def short_opener(_req, timeout: float):
        nonlocal calls
        calls += 1
        return io.BytesIO(content[:16])

    started = time.monotonic()
    with pytest.raises(ModelDownloadError, match="Incomplete model download"):
        download_model(
            model,
            tmp_path / model.filename,
            opener=short_opener,
            max_attempts=2,
            retry_wait_seconds=0.15,
        )
    assert calls == 2
    assert time.monotonic() - started >= 0.12


def test_seedvr2_descriptions_have_no_stale_dit_only_sizes_and_bundle_bytes_match():
    from localsr.core.model_catalog import PHOTO_MODEL_CATALOG

    seed_models = {m.model_id: m for m in VIDEO_MODEL_CATALOG if m.engine_kind == "seedvr2"}
    assert set(seed_models) == {
        "seedvr2_3b",
        "seedvr2_3b_fp8",
        "seedvr2_3b_q4",
        "seedvr2_7b_q4",
        "seedvr2_7b_sharp_q4",
    }

    # Fresh bundle byte totals: DiT + shared 501,324,814 B VAE.
    assert seed_models["seedvr2_3b_q4"].total_size_bytes == 1_995_344_224 + 501_324_814
    assert seed_models["seedvr2_7b_q4"].total_size_bytes == 4_758_306_592 + 501_324_814
    assert seed_models["seedvr2_7b_sharp_q4"].total_size_bytes == 4_758_306_592 + 501_324_814
    # 7B keeps its own family folder separate from 3B.
    assert seed_models["seedvr2_3b_q4"].family == "seedvr2_3b"
    assert seed_models["seedvr2_7b_q4"].family == "seedvr2_7b"
    assert seed_models["seedvr2_7b_sharp_q4"].family == "seedvr2_7b"

    # Seed descriptions must not hard-code stale DiT-only download numbers (2.0 GB / 4.8 GB).
    for model_id, model in seed_models.items():
        assert "2.0 GB" not in model.description, model_id
        assert "4.8 GB" not in model.description, model_id
        assert not re.search(r"\b\d+\.\d+\s*GB\b", model.description), (
            f"{model_id} hard-codes a decimal GB download size: {model.description}"
        )

    # Photo bundles whose descriptions state a weight size must match their full bundle bytes.
    for photo in PHOTO_MODEL_CATALOG:
        expected_gbs = (
            f"{photo.total_size_bytes / 1e9:.1f} GB",
            f"{photo.total_size_bytes / 1e9:.2f} GB",
        )
        if re.search(r"\b\d+\.\d+\s*GB\b", photo.description):
            assert any(gb in photo.description for gb in expected_gbs), (
                photo.model_id,
                expected_gbs,
            )


def test_model_store_bundle_missing_bytes_fresh_and_partial_shared_family_files(tmp_path: Path):
    from localsr.core.model_catalog import CatalogVideoModel, ModelFile

    shared_vae = b"shared-vae-content"
    dit_a = b"dit-a-payload-bytes"
    dit_b = b"dit-b-payload-bytes-longer"
    vae_file = ModelFile(
        role="vae",
        filename="ema_vae_fp16.safetensors",
        size_bytes=len(shared_vae),
        sha256=hashlib.sha256(shared_vae).hexdigest(),
        download_url="https://example.test/vae.safetensors",
    )
    bundle_3b_q4 = CatalogVideoModel(
        model_id="seedvr2_3b_q4_test",
        name="SeedVR2-3B Q4",
        description="Test 3B Q4",
        family="seedvr2_3b",
        engine_kind="seedvr2",
        files=(
            ModelFile(
                role="dit",
                filename="dit_3b_q4.gguf",
                size_bytes=len(dit_a),
                sha256=hashlib.sha256(dit_a).hexdigest(),
                download_url="https://example.test/dit_3b_q4.gguf",
            ),
            vae_file,
        ),
        license_name="Apache-2.0",
        author="Test",
        source_url="https://example.test",
        min_unified_memory_gb=16,
        min_vram_gb=8,
        temporal_window=9,
        temporal_overlap=2,
    )
    bundle_7b_q4 = dataclasses.replace(
        bundle_3b_q4,
        model_id="seedvr2_7b_q4_test",
        family="seedvr2_7b",
        files=(
            ModelFile(
                role="dit",
                filename="dit_7b_q4.gguf",
                size_bytes=len(dit_b),
                sha256=hashlib.sha256(dit_b).hexdigest(),
                download_url="https://example.test/dit_7b_q4.gguf",
            ),
            vae_file,
        ),
    )

    store = ModelStore(tmp_path)
    # Fresh install counts both DiT and VAE.
    assert store.bundle_missing_bytes(bundle_3b_q4) == len(dit_a) + len(shared_vae)
    assert store.bundle_missing_bytes(bundle_7b_q4) == len(dit_b) + len(shared_vae)

    # Installing the shared VAE inside seedvr2_3b reduces 3B Q4 missing bytes,
    # while leaving the separate seedvr2_7b family untouched.
    dir_3b = tmp_path / "seedvr2_3b"
    dir_3b.mkdir()
    (dir_3b / vae_file.filename).write_bytes(shared_vae)
    assert store.bundle_missing_bytes(bundle_3b_q4) == len(dit_a)
    assert store.bundle_missing_bytes(bundle_7b_q4) == len(dit_b) + len(shared_vae)

    # Once both 3B Q4 files are present, missing bytes drops to zero.
    (dir_3b / "dit_3b_q4.gguf").write_bytes(dit_a)
    assert store.bundle_missing_bytes(bundle_3b_q4) == 0
    assert store.is_bundle_installed(bundle_3b_q4) is True


def test_measured_untiled_steps_have_memory_estimates():
    for model_id in (
        "birefnet_general",
        "migan",
        "rawdenoise_treenet",
        "rawdenoise_treenet_xtrans",
        "localsr_diagnosis_v2",
    ):
        assert CATALOG_BY_ID[model_id].vram_estimate_mb > 0, model_id


def test_measured_fbcnn_fits_a_two_gib_card():
    assert 0 < CATALOG_BY_ID["fbcnn_color"].vram_estimate_mb <= 1500
