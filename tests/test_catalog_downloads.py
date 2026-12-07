import hashlib
import io

import pytest

from localsr.core.model_catalog import (
    CATALOG_REVISION,
    MODEL_CATALOG,
    CatalogModel,
    ModelDownloadError,
    ModelPurpose,
    ModelStore,
    download_model,
)


def _small_model(content=b"verified model"):
    return CatalogModel(
        model_id="test",
        name="Test",
        filename="test.pth",
        description="Test model",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        download_url="https://example.test/test.pth",
    )


def test_catalog_has_pinned_optional_downloads():
    assert [model.model_id for model in MODEL_CATALOG] == [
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
        "localsr_film_x4_v1",
        "localsr_film_m_x4_v1",
        "localsr_old_video_x4_v1",
        "localsr_old_video_m_x4_v1",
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
        "ddcolor_modelscope",
        "birefnet_general",
        "migan",
        "cidnet_lowlight",
        "localsr_faces_x1",
        "localsr_diagnosis_v2",
    ]
    assert len({model.filename for model in MODEL_CATALOG}) == 32
    upstream_hat = [
        model
        for model in MODEL_CATALOG
        if model.architecture == "HAT" and ModelPurpose.FACE not in model.purposes
    ]
    assert all(CATALOG_REVISION in model.download_url for model in upstream_hat)
    assert all(model.download_url.startswith("https://") for model in MODEL_CATALOG)
    assert {model.license_name for model in MODEL_CATALOG} == {
        "Apache-2.0",
        "CC BY 4.0",
        "BSD-3-Clause",
        "MIT",
        "PolyForm-Shield-1.0.0",
    }
    assert all(len(model.sha256) == 64 for model in MODEL_CATALOG)


def test_model_download_is_atomic_and_checksum_verified(tmp_path):
    content = b"verified model"
    model = _small_model(content)
    destination = tmp_path / model.filename
    progress = []

    def opener(_request, timeout):
        assert timeout == 15.0
        return io.BytesIO(content)

    result = download_model(
        model,
        destination,
        opener=opener,
        chunk_size=4,
        progress_callback=lambda done, total: progress.append((done, total)),
    )

    assert result == destination
    assert destination.read_bytes() == content
    assert progress[-1] == (len(content), len(content))
    assert not (tmp_path / "test.pth.part").exists()
    assert ModelStore(tmp_path).is_installed(model)


def test_bad_model_checksum_removes_partial_download(tmp_path):
    content = b"tampered"
    model = _small_model(b"expected")
    destination = tmp_path / model.filename

    with pytest.raises(ModelDownloadError, match="SHA-256"):
        download_model(
            model,
            destination,
            opener=lambda _request, timeout: io.BytesIO(content),
        )

    assert not destination.exists()
    assert not (tmp_path / "test.pth.part").exists()
