from localsr.core.model_catalog import MODEL_CATALOG, ModelPurpose
from localsr.core.presets import PresetMode, rank_models_for_preset


def test_quick_and_best_rank_distinct_catalog_models():
    quick = rank_models_for_preset(
        MODEL_CATALOG,
        PresetMode.QUICK_UPSCALE,
        purpose=ModelPurpose.PHOTO,
        output_scale=4,
    )
    best = rank_models_for_preset(
        MODEL_CATALOG,
        PresetMode.BEST_UPSCALE,
        purpose=ModelPurpose.PHOTO,
        output_scale=4,
    )

    assert quick[0].model_id == "localsr_quick_x4_v1"
    assert best[0].model_id == "realplksr_nomoswebphoto_x4"


def test_no_face_model_is_offered_and_no_model_pairs():
    ranked = rank_models_for_preset(
        MODEL_CATALOG,
        PresetMode.QUICK_UPSCALE,
        purpose=ModelPurpose.FACE,
        output_scale=4,
    )
    assert all(ModelPurpose.FACE not in model.purposes for model in ranked)
    assert all(not model.pair_with for model in MODEL_CATALOG)


def test_denoise_recipes_rank_fast_and_maximum_fidelity_models():
    quick = rank_models_for_preset(
        MODEL_CATALOG,
        PresetMode.QUICK_DENOISE,
        purpose=ModelPurpose.DENOISE,
        output_scale=1,
    )
    best = rank_models_for_preset(
        MODEL_CATALOG,
        PresetMode.BEST_DENOISE,
        purpose=ModelPurpose.DENOISE,
        output_scale=1,
    )

    assert quick[0].model_id == "denoise_realplksr_1x"
    # Best noise defaults to SCUNet on every device (GD-3 b1: +4.1-4.9 dB PSNR-Y over
    # NAFNet SIDD on noise, +1.5-3.4 dB on JPEG; 13 Dec real-photo check: 6/7 pairs won).
    assert best[0].model_id == "scunet_color_real_psnr"
