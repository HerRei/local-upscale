"""Catalog texts decided in lane 454 (product calls): memory floors, Recover wording, SPAN role."""

from localsr.core.model_catalog import PHOTO_MODEL_CATALOG, all_catalog_models, all_video_models


def _by_id():
    out = {m.model_id: m for m in all_catalog_models()}
    out.update({m.model_id: m for m in all_video_models()})
    out.update({m.model_id: m for m in PHOTO_MODEL_CATALOG})
    return out


def test_kandinsky_vsr_and_vosr_state_their_memory_floors():
    models = _by_id()
    vsr = models["kandinsky_vsr_2_q8"].description
    assert "16 GB of memory" in vsr and "NVIDIA card with 8 GB" in vsr and "AMD card with 16 GB" in vsr
    vosr = models["vosr_2"].description
    assert "16 GB of memory" in vosr and "4 GB" in vosr and "8 GB of free RAM" in vosr


def test_recover_says_the_comparison_used_full_precision_and_three_minutes():
    text = _by_id()["seedvr2_recover_3b_q4"].description
    assert "full-precision SeedVR2-3B" in text
    assert "Q4 version used here was not part of that comparison" in text
    assert "4 MP result about 3 minutes" in text


def test_span_role_does_not_suggest_photo_s_needs_a_gpu():
    assert _by_id()["span_photo_x4"].role == "Older model for everyday photos"


def test_lowlight_description_says_gpu_memory():
    text = _by_id()["cidnet_lowlight"].description
    assert "GPU memory" in text and "graphics memory" not in text
