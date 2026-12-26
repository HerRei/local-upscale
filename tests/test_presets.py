import random
from collections.abc import Sequence

import pytest

from localsr.core.model_catalog import (
    MODEL_CATALOG,
    CatalogModel,
    ModelPurpose,
    QualityTier,
    SpeedTier,
)
from localsr.core.presets import (
    NoCompatibleModelError,
    Preset,
    PresetMode,
    _balanced_score,
    _mode_category,
    _purpose_match,
    rank_models_for_preset,
    select_model_for_preset,
)


def _make_dummy_model(
    model_id: str,
    native_scale: int = 4,
    purposes: Sequence[ModelPurpose | str] = (ModelPurpose.GENERAL,),
    quality_tier: QualityTier = QualityTier.STANDARD,
    speed_tier: SpeedTier = SpeedTier.MEDIUM,
    memory_factor: float = 1.0,
    time_factor: float = 1.0,
    speed_factor: float = 0.5,
    recommended_halo: int = 16,
    size_bytes: int = 10_000_000,
) -> CatalogModel:
    return CatalogModel(
        model_id=model_id,
        name=f"Model {model_id}",
        filename=f"{model_id}.pth",
        description="Test model",
        size_bytes=size_bytes,
        sha256="0" * 64,
        download_url=f"https://example.test/{model_id}.pth",
        native_scale=native_scale,
        purposes=tuple(ModelPurpose(p) if isinstance(p, str) else p for p in purposes),
        quality_tier=quality_tier,
        speed_tier=speed_tier,
        memory_factor=memory_factor,
        time_factor=time_factor,
        speed_factor=speed_factor,
        recommended_halo=recommended_halo,
    )


class TestPurposeMatch:
    def test_exact_purpose_match_returns_2(self):
        m = _make_dummy_model("m1", purposes=(ModelPurpose.PHOTO,))
        assert _purpose_match(m, ModelPurpose.PHOTO) == 2
        assert _purpose_match(m, "photo") == 2

    def test_alias_purposes_match_returns_2(self):
        m_anime = _make_dummy_model("m_anime", purposes=(ModelPurpose.ANIME,))
        assert _purpose_match(m_anime, ModelPurpose.ILLUSTRATION) == 2
        assert _purpose_match(m_anime, "illustration") == 2

        m_deblur = _make_dummy_model("m_deblur", purposes=(ModelPurpose.DEBLUR,))
        assert _purpose_match(m_deblur, ModelPurpose.RESTORATION) == 2
        assert _purpose_match(m_deblur, "restoration") == 2

    def test_general_purpose_match_returns_1(self):
        m = _make_dummy_model("m1", purposes=(ModelPurpose.GENERAL,))
        assert _purpose_match(m, ModelPurpose.PHOTO) == 1
        assert _purpose_match(m, ModelPurpose.ILLUSTRATION) == 1
        assert _purpose_match(m, ModelPurpose.DENOISE) == 1

    def test_general_purpose_for_general_request_returns_2(self):
        m = _make_dummy_model("m1", purposes=(ModelPurpose.GENERAL,))
        assert _purpose_match(m, ModelPurpose.GENERAL) == 2

    def test_no_match_returns_0(self):
        m = _make_dummy_model("m1", purposes=(ModelPurpose.DENOISE,))
        assert _purpose_match(m, ModelPurpose.PHOTO) == 0
        assert _purpose_match(m, ModelPurpose.ILLUSTRATION) == 0

    def test_exact_overrides_general_when_both_present(self):
        m = _make_dummy_model("m1", purposes=(ModelPurpose.GENERAL, ModelPurpose.PHOTO))
        assert _purpose_match(m, ModelPurpose.PHOTO) == 2


class TestModeCategory:
    def test_all_preset_modes_map_to_categories(self):
        assert _mode_category(Preset.FAST) == "fast"
        assert _mode_category(PresetMode.QUICK_UPSCALE) == "fast"
        assert _mode_category(PresetMode.QUICK_DENOISE) == "fast"
        assert _mode_category("fast") == "fast"

        assert _mode_category(Preset.BALANCED) == "balanced"
        assert _mode_category("balanced") == "balanced"

        assert _mode_category(Preset.QUALITY) == "quality"
        assert _mode_category("quality") == "quality"

        assert _mode_category(Preset.ULTRA) == "ultra"
        assert _mode_category(PresetMode.BEST_UPSCALE) == "ultra"
        assert _mode_category(PresetMode.BEST_DENOISE) == "ultra"
        assert _mode_category(PresetMode.COMBO) == "ultra"
        assert _mode_category("ultra") == "ultra"


class TestPresetRankingFormulas:
    def test_fast_preset_prioritizes_speed_speedfactor_memory_size_installed(self):
        m1 = _make_dummy_model(
            "m1",
            speed_tier=SpeedTier.FAST,
            speed_factor=0.9,
            memory_factor=0.5,
            size_bytes=5_000_000,
        )
        m2 = _make_dummy_model(
            "m2",
            speed_tier=SpeedTier.FAST,
            speed_factor=0.5,
            memory_factor=0.5,
            size_bytes=5_000_000,
        )
        m3 = _make_dummy_model(
            "m3",
            speed_tier=SpeedTier.MEDIUM,
            speed_factor=0.9,
            memory_factor=0.2,
            size_bytes=1_000_000,
        )

        ranked = rank_models_for_preset([m3, m2, m1], Preset.FAST)
        assert [m.model_id for m in ranked] == ["m1", "m2", "m3"]

    def test_balanced_score_and_ranking(self):
        m_heavy_slow = _make_dummy_model(
            "m_heavy_slow",
            quality_tier=QualityTier.MAXIMUM,
            speed_tier=SpeedTier.SLOW,
            speed_factor=0.3,
            memory_factor=1.8,
        )
        m_efficient_high = _make_dummy_model(
            "m_efficient_high",
            quality_tier=QualityTier.HIGH,
            speed_tier=SpeedTier.FAST,
            speed_factor=0.85,
            memory_factor=0.4,
        )

        score_heavy = _balanced_score(m_heavy_slow)
        score_eff = _balanced_score(m_efficient_high)
        assert score_eff > score_heavy

        ranked = rank_models_for_preset([m_heavy_slow, m_efficient_high], Preset.BALANCED)
        assert ranked[0].model_id == "m_efficient_high"

    def test_quality_preset_prioritizes_quality_then_speed_factor(self):
        m_q_fast = _make_dummy_model(
            "m_q_fast",
            quality_tier=QualityTier.HIGH,
            speed_factor=0.8,
        )
        m_q_slow = _make_dummy_model(
            "m_q_slow",
            quality_tier=QualityTier.HIGH,
            speed_factor=0.3,
        )

        ranked = rank_models_for_preset([m_q_slow, m_q_fast], Preset.QUALITY)
        assert ranked[0].model_id == "m_q_fast"

    def test_ultra_preset_prioritizes_quality_then_size_then_speed(self):
        m_large = _make_dummy_model(
            "m_large",
            quality_tier=QualityTier.MAXIMUM,
            size_bytes=150_000_000,
            speed_tier=SpeedTier.SLOW,
        )
        m_compact = _make_dummy_model(
            "m_compact",
            quality_tier=QualityTier.MAXIMUM,
            size_bytes=20_000_000,
            speed_tier=SpeedTier.MEDIUM,
        )

        ranked = rank_models_for_preset([m_compact, m_large], Preset.ULTRA)
        assert ranked[0].model_id == "m_large"

    def test_scale_filtering_and_auto_scale_inference(self):
        m_scale1 = _make_dummy_model("m_scale1", native_scale=1, purposes=(ModelPurpose.DENOISE,))
        m_scale4 = _make_dummy_model("m_scale4", native_scale=4, purposes=(ModelPurpose.PHOTO,))

        # Without explicit output_scale, deblur/denoise infer scale 1, photo infers scale 4
        ranked_denoise = rank_models_for_preset(
            [m_scale1, m_scale4], Preset.FAST, purpose=ModelPurpose.DENOISE
        )
        assert ranked_denoise[0].model_id == "m_scale1"

        ranked_photo = rank_models_for_preset(
            [m_scale1, m_scale4], Preset.FAST, purpose=ModelPurpose.PHOTO
        )
        assert ranked_photo[0].model_id == "m_scale4"

    def test_output_scale_less_than_1_raises_value_error(self):
        m = _make_dummy_model("m1")
        with pytest.raises(ValueError, match="Output scale must be at least 1"):
            rank_models_for_preset([m], PresetMode.QUICK_UPSCALE, output_scale=0)


class TestStandardCatalogRankings:
    def test_photo_fast_preset_selects_localsr_quick_x4_v1(self):
        selected = select_model_for_preset(MODEL_CATALOG, Preset.FAST, purpose=ModelPurpose.PHOTO)
        assert selected.model_id == "localsr_quick_x4_v1"

        selected_quick = select_model_for_preset(
            MODEL_CATALOG, PresetMode.QUICK_UPSCALE, purpose=ModelPurpose.PHOTO
        )
        assert selected_quick.model_id == "localsr_quick_x4_v1"

    def test_photo_ultra_preset_selects_realplksr_nomos8k(self):
        selected = select_model_for_preset(MODEL_CATALOG, Preset.ULTRA, purpose=ModelPurpose.PHOTO)
        assert selected.model_id == "realplksr_nomoswebphoto_x4"

        selected_best = select_model_for_preset(
            MODEL_CATALOG, PresetMode.BEST_UPSCALE, purpose=ModelPurpose.PHOTO
        )
        assert selected_best.model_id == "realplksr_nomoswebphoto_x4"

    def test_photo_quality_preset_selects_realplksr(self):
        selected = select_model_for_preset(
            MODEL_CATALOG, Preset.QUALITY, purpose=ModelPurpose.PHOTO
        )
        assert selected.model_id == "realplksr_nomoswebphoto_x4"

    def test_illustration_presets_pick_the_illustration_models(self):
        quick = "realesrgan_x4plus_anime_6b"
        best = "esrgan_hfa2k_x4"
        for purpose in (ModelPurpose.ILLUSTRATION, "illustration", "anime"):
            assert (
                select_model_for_preset(MODEL_CATALOG, Preset.FAST, purpose=purpose).model_id
                == quick
            )
            assert (
                select_model_for_preset(MODEL_CATALOG, Preset.QUALITY, purpose=purpose).model_id
                == best
            )
            assert (
                select_model_for_preset(MODEL_CATALOG, Preset.ULTRA, purpose=purpose).model_id
                == best
            )
        for mode, expected in ((PresetMode.QUICK_UPSCALE, quick), (PresetMode.BEST_UPSCALE, best)):
            assert (
                select_model_for_preset(MODEL_CATALOG, mode, purpose="illustration").model_id
                == expected
            )
        # RealPLKSR HFA2k remains listed in the catalog for library users, not as a preset.
        assert any(m.model_id == "realplksr_hfa2k_anime_x4" for m in MODEL_CATALOG)

    def test_film_and_old_video_use_the_photo_models_while_their_own_are_held(self):
        for purpose in ("film", "old_video"):
            for mode in (PresetMode.QUICK_UPSCALE, PresetMode.BEST_UPSCALE):
                assert (
                    select_model_for_preset(MODEL_CATALOG, mode, purpose=purpose).model_id
                    == select_model_for_preset(MODEL_CATALOG, mode, purpose="photo").model_id
                )

    def test_film_and_old_video_presets_pick_their_domain_models(self):
        from localsr.core.model_catalog import HELD_VINTAGE_MODELS

        catalog = MODEL_CATALOG + HELD_VINTAGE_MODELS
        assert (
            select_model_for_preset(catalog, PresetMode.QUICK_UPSCALE, purpose="film").model_id
            == "localsr_film_x4_v1"
        )
        assert (
            select_model_for_preset(catalog, PresetMode.BEST_UPSCALE, purpose="film").model_id
            == "localsr_film_m_x4_v1"
        )
        assert (
            select_model_for_preset(catalog, PresetMode.QUICK_UPSCALE, purpose="old_video").model_id
            == "localsr_old_video_x4_v1"
        )
        assert (
            select_model_for_preset(catalog, PresetMode.BEST_UPSCALE, purpose="old_video").model_id
            == "localsr_old_video_m_x4_v1"
        )

    def test_photo_presets_never_pick_an_illustration_model(self):
        for mode in (PresetMode.QUICK_UPSCALE, PresetMode.BEST_UPSCALE):
            picked = select_model_for_preset(MODEL_CATALOG, mode, purpose=ModelPurpose.PHOTO)
            assert ModelPurpose.PHOTO in picked.purposes

    def test_face_purpose_never_selects_a_face_checkpoint(self):
        selected = select_model_for_preset(
            MODEL_CATALOG,
            PresetMode.QUICK_UPSCALE,
            purpose=ModelPurpose.FACE,
            output_scale=4,
        )
        assert ModelPurpose.FACE not in selected.purposes

    def test_denoise_quick_selects_realplksr(self):
        selected = select_model_for_preset(
            MODEL_CATALOG,
            PresetMode.QUICK_DENOISE,
            purpose=ModelPurpose.DENOISE,
            output_scale=1,
        )
        assert selected.model_id == "denoise_realplksr_1x"

    def test_denoise_best_selects_scunet(self):
        # Best noise picks SCUNet on every device: NAFNet SIDD blows up out of its
        # smartphone-noise domain (GD-3 b1: -166..+156 on sigma-25; 13 Dec real-photo
        # check: refused 3/8 photos, -5195..+4095 on night_01) and scores below SCUNet
        # (+4.1-4.9 dB PSNR-Y on noise, +1.5-3.4 dB on JPEG; SCUNet won 6/7 real pairs).
        selected = select_model_for_preset(
            MODEL_CATALOG,
            PresetMode.BEST_DENOISE,
            purpose=ModelPurpose.DENOISE,
            output_scale=1,
        )
        assert selected.model_id == "scunet_color_real_psnr"

    def test_slow_specialists_never_become_a_preset(self):
        from dataclasses import replace

        # Shipped choices exclude ineligible catalogue entries.
        for mode in Preset:
            for purpose in (ModelPurpose.PHOTO, ModelPurpose.GENERAL):
                ranked = rank_models_for_preset(MODEL_CATALOG, mode, purpose=purpose)
                assert all(model.preset_eligible for model in ranked)
        assert (
            select_model_for_preset(MODEL_CATALOG, Preset.FAST, purpose=ModelPurpose.PHOTO).model_id
            == "localsr_quick_x4_v1"
        )
        assert (
            select_model_for_preset(MODEL_CATALOG, Preset.QUALITY, purpose=ModelPurpose.PHOTO)
            is not None
        )
        # Even a higher tier and a larger file do not make one the Best preset.
        dat2 = next(model for model in MODEL_CATALOG if model.model_id == "bhi_dat2_real_x4")
        louder = replace(dat2, quality_tier=QualityTier.ULTRA, size_bytes=10**10)
        ranked = rank_models_for_preset([*MODEL_CATALOG, louder], Preset.QUALITY)
        assert louder not in ranked

    def test_deblur_selects_nafnet_gopro_deblur(self):
        for mode in (Preset.FAST, Preset.BALANCED, Preset.QUALITY, Preset.ULTRA):
            selected = select_model_for_preset(MODEL_CATALOG, mode, purpose=ModelPurpose.DEBLUR)
            assert selected.model_id == "nafnet_gopro_deblur"

        selected_restoration = select_model_for_preset(
            MODEL_CATALOG, Preset.QUALITY, purpose="restoration"
        )
        assert selected_restoration.model_id == "nafnet_gopro_deblur"

        ranked = rank_models_for_preset(MODEL_CATALOG, Preset.FAST, purpose=ModelPurpose.DEBLUR)
        assert ranked[0].model_id == "nafnet_gopro_deblur"
        assert "nafnet_reds_deblur" not in [model.model_id for model in ranked]


class TestEdgeCases:
    def test_invalid_or_unmatched_purpose_returns_empty_when_no_general(self):
        m_denoise_only = _make_dummy_model("m_denoise", purposes=(ModelPurpose.DENOISE,))
        ranked = rank_models_for_preset(
            [m_denoise_only],
            PresetMode.QUICK_UPSCALE,
            purpose=ModelPurpose.FACE,
            output_scale=4,
        )
        assert ranked == ()

        with pytest.raises(NoCompatibleModelError, match="No compatible model"):
            select_model_for_preset(
                [m_denoise_only],
                PresetMode.QUICK_UPSCALE,
                purpose=ModelPurpose.FACE,
                output_scale=4,
            )

    def test_unmatched_purpose_falls_back_to_general_model(self):
        m_gen = _make_dummy_model("m_gen", native_scale=4, purposes=(ModelPurpose.GENERAL,))
        ranked = rank_models_for_preset(
            [m_gen],
            PresetMode.QUICK_UPSCALE,
            purpose=ModelPurpose.FACE,
            output_scale=4,
        )
        assert len(ranked) == 1
        assert ranked[0].model_id == "m_gen"

    def test_empty_catalog(self):
        for mode in PresetMode:
            assert rank_models_for_preset([], mode) == ()
            with pytest.raises(NoCompatibleModelError):
                select_model_for_preset([], mode)

        for preset in Preset:
            assert rank_models_for_preset([], preset) == ()
            with pytest.raises(NoCompatibleModelError):
                select_model_for_preset([], preset)

    def test_rank_stability_across_shuffled_inputs(self):
        models = [
            _make_dummy_model(f"m_{i:02d}", speed_tier=SpeedTier.FAST, memory_factor=0.5)
            for i in range(25)
        ]
        expected_order = tuple(sorted(models, key=lambda m: m.model_id))

        for seed in range(50):
            shuffled = list(models)
            random.Random(seed).shuffle(shuffled)
            result = rank_models_for_preset(shuffled, PresetMode.QUICK_UPSCALE)
            assert result == expected_order

    def test_rank_stability_on_repeated_invocations(self):
        for mode in PresetMode:
            res1 = rank_models_for_preset(MODEL_CATALOG, mode, output_scale=1)
            res2 = rank_models_for_preset(MODEL_CATALOG, mode, output_scale=1)
            res3 = rank_models_for_preset(MODEL_CATALOG, mode, output_scale=1)
            assert res1 == res2 == res3

        for preset in Preset:
            res1 = rank_models_for_preset(MODEL_CATALOG, preset, output_scale=1)
            res2 = rank_models_for_preset(MODEL_CATALOG, preset, output_scale=1)
            res3 = rank_models_for_preset(MODEL_CATALOG, preset, output_scale=1)
            assert res1 == res2 == res3

    def test_property_based_random_catalog_stress(self):
        rng = random.Random(42)
        purposes = list(ModelPurpose)
        qualities = list(QualityTier)
        speeds = list(SpeedTier)

        for _ in range(20):
            models = []
            for i in range(15):
                m = _make_dummy_model(
                    model_id=f"synth_{i:02d}",
                    native_scale=rng.choice([1, 2, 4, 8]),
                    purposes=rng.sample(purposes, k=rng.randint(1, 3)),
                    quality_tier=rng.choice(qualities),
                    speed_tier=rng.choice(speeds),
                    memory_factor=round(rng.uniform(0.1, 2.5), 2),
                    speed_factor=round(rng.uniform(0.1, 1.0), 2),
                    size_bytes=rng.randint(1_000_000, 500_000_000),
                )
                models.append(m)

            for mode in (Preset.FAST, Preset.BALANCED, Preset.QUALITY, Preset.ULTRA):
                target_purpose = rng.choice(purposes)
                scale = rng.choice([1, 2, 4])
                ranked = rank_models_for_preset(
                    models,
                    mode,
                    purpose=target_purpose,
                    output_scale=scale,
                )
                assert all(m.native_scale >= scale for m in ranked)
                assert all(_purpose_match(m, target_purpose) > 0 for m in ranked)


class TestHardwareTierAlignment:
    def test_npu_ranks_native_architectures_first_then_cpu_capped_fallback(self):
        from localsr.core.presets import HardwareTier

        quick_npu = select_model_for_preset(
            MODEL_CATALOG,
            PresetMode.QUICK_UPSCALE,
            purpose=ModelPurpose.PHOTO,
            hardware_tier=HardwareTier.NPU,
        )
        best_npu = select_model_for_preset(
            MODEL_CATALOG,
            PresetMode.BEST_UPSCALE,
            purpose=ModelPurpose.PHOTO,
            hardware_tier=HardwareTier.NPU,
        )
        noise_npu = select_model_for_preset(
            MODEL_CATALOG,
            PresetMode.BEST_DENOISE,
            purpose=ModelPurpose.DENOISE,
            output_scale=1,
            hardware_tier=HardwareTier.NPU,
        )
        assert quick_npu.model_id == "localsr_quick_x4_v1"
        assert best_npu.model_id == "localsr_best_x4_v1"
        # NAFNet is native on the NPU (SPEC §9 / defaults table: A = NAFNet SIDD Width64).
        assert noise_npu.model_id == "nafnet_sidd_width64"

    def test_igpu_small_does_not_cap_best_photo_upscaler(self):
        from localsr.core.presets import HardwareTier

        # Desktop gives 8 GB Macs RealPLKSR (R) for Best, not Photo M (VERIFIED #7).
        best_small_mac = select_model_for_preset(
            MODEL_CATALOG,
            PresetMode.BEST_UPSCALE,
            purpose=ModelPurpose.PHOTO,
            hardware_tier=HardwareTier.IGPU_SMALL,
            device_memory_bytes=8 * 1024**3,
        )
        assert best_small_mac.model_id == "realplksr_nomoswebphoto_x4"
