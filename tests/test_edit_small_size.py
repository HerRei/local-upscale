"""Qwen Image Edit 2511 Small: a second, lighter size beside Q2_K, never its replacement.

The Q2_K size stays what the app starts with. When the free memory at the start of an edit is
too low for Q2_K but enough for Small, the refusal says so, in the words of the engine's other
"choose a smaller model" refusals; in every other case nothing changes.
"""

from __future__ import annotations

import threading
from dataclasses import replace

import pytest

from localsr.core import image_edit
from localsr.core.edit_memory import (
    GIB,
    MEASURED_UNIFIED_PEAKS,
    EditMemory,
    plan_edit,
    reserve_for,
    unified_peak_bytes,
)

Q2 = "qwen_edit_2511_q2_k"
SMALL = "qwen_edit_2511_small"


def entry(model_id):
    return next(m for m in image_edit.edit_catalog() if m["model_id"] == model_id)


def addon():
    return image_edit.speed_addon("qwen-image-edit-2511", "lightning")


def mac(free_bytes, total_gb=16):
    """A Mac whose macOS free level is exactly ``free_bytes``."""
    total = total_gb * GIB
    return EditMemory(
        total,
        free_bytes,
        unified=True,
        pressure="low",
        obtainable_ram=free_bytes,
    )


def free_needed(model_id, quick=False):
    """The least free memory that admits the size at 512 px on a 16 GB Mac."""
    return unified_peak_bytes(entry(model_id), addon() if quick else None) + reserve_for(
        16 * GIB, True
    )


def suggest(memory, quick=False, bundle_dir=None, model_id=Q2):
    data = {"max_dimension": 512}
    return image_edit.plan_or_suggest_alternative(
        entry(model_id), addon() if quick else None, memory, data, bundle_dir=bundle_dir
    )


def test_small_is_one_more_size_that_shares_the_family_files_with_q2_k():
    small, q2 = entry(SMALL), entry(Q2)
    assert small["family"] == q2["family"]
    own = [f for f in small["files"] if f["role"] == "diffusion"]
    assert len(own) == 1 and own[0]["filename"] == "qwen16-M-imat.gguf"
    assert (own[0]["size_bytes"], own[0]["sha256"]) == (
        6_861_712_576,
        "137c641553f851362b23871680a339540df287fe44f86321c275056058273fba",
    )
    assert "/HerRei/localsr-models/resolve/" in own[0]["download_url"]
    assert own[0]["download_url"].endswith("/qwen-image-edit-2511/qwen16-M-imat.gguf")
    # The text encoder, vision projector and VAE are the Q2_K bundle's own entries: one file
    # on disk, one download, whichever size is installed.
    for role in ("text_encoder", "vision", "vae"):
        assert next(f for f in small["files"] if f["role"] == role) == next(
            f for f in q2["files"] if f["role"] == role
        )
    assert (small["license_name"], small["commercial_use_allowed"]) == ("Apache-2.0", True)
    assert small["attribution_required"] and not small["terms_acceptance_required"]
    assert small["alternative_to"] == Q2 and small["variant_name"] == "Small"
    assert "alternative_to" not in q2


def test_small_needs_less_memory_than_q2_k_and_never_more_hardware():
    small, q2 = entry(SMALL), entry(Q2)
    assert SMALL in MEASURED_UNIFIED_PEAKS
    assert small["peak_unified_bytes"] < q2["peak_unified_bytes"]
    assert small["peak_unified_quick_bytes"] < q2["peak_unified_quick_bytes"]
    # The measured footprints: Best 6.76 GiB, Quick about 8.7 GiB, each plus the 2 % margin.
    assert small["peak_unified_bytes"] == pytest.approx(6.76 * GIB * 1.02, rel=1e-3)
    assert small["peak_unified_quick_bytes"] == pytest.approx(8.7 * GIB * 1.02, rel=1e-3)
    assert small["min_unified_memory_gb"] <= q2["min_unified_memory_gb"]
    assert small["min_vram_gb"] <= q2["min_vram_gb"]


def test_only_small_is_an_alternative_and_it_has_exactly_one_target():
    alternatives = [m for m in image_edit.edit_catalog() if m.get("alternative_to")]
    assert [m["model_id"] for m in alternatives] == [SMALL]
    assert image_edit.lighter_alternative(entry(Q2))["model_id"] == SMALL
    assert image_edit.lighter_alternative(entry(SMALL)) is None
    assert image_edit.lighter_alternative(entry("qwen_edit_2511_q4_k_m")) is None


def test_the_suggestion_appears_exactly_in_the_gap_between_the_two_sizes():
    low, high = free_needed(SMALL), free_needed(Q2)
    assert low < high
    # Enough for Q2_K: admitted as before, no suggestion involved.
    assert suggest(mac(high)).required_ram == plan_edit(entry(Q2), mac(high)).required_ram
    # In the gap: refused, and the refusal names Small.
    with pytest.raises(MemoryError, match=r"Small size of Qwen Image Edit 2511 would fit") as gap:
        suggest(mac(high - 1))
    assert "Pick it under Change…" in str(gap.value)
    with pytest.raises(MemoryError, match="Small size"):
        suggest(mac(low))
    # Too little even for Small: the plain refusal, without a suggestion.
    with pytest.raises(MemoryError, match="GB is free now") as plain:
        suggest(mac(low - 1))
    assert "Small" not in str(plain.value)


def test_the_refusal_keeps_the_engines_own_words_and_adds_the_size_and_its_state(tmp_path):
    memory = mac(free_needed(Q2) - GIB // 4)
    with pytest.raises(MemoryError) as refused:
        plan_edit(entry(Q2), memory)
    with pytest.raises(MemoryError) as downloadable:
        suggest(memory, bundle_dir=str(tmp_path))
    text = str(downloadable.value)
    assert text.startswith(str(refused.value))
    assert "needs about 6.9 GiB (a 6.9 GB download)" in text
    # The file in the family folder, whole, is what "already downloaded" means.
    small_file = next(f for f in entry(SMALL)["files"] if f["role"] == "diffusion")
    (tmp_path / small_file["filename"]).write_bytes(b"short")
    assert "a 6.9 GB download" in str(_refusal(memory, tmp_path))
    with (tmp_path / small_file["filename"]).open("r+b") as stream:
        stream.truncate(small_file["size_bytes"])
    assert "(already downloaded)" in str(_refusal(memory, tmp_path))


def _refusal(memory, bundle_dir):
    with pytest.raises(MemoryError) as refused:
        suggest(memory, bundle_dir=str(bundle_dir))
    return refused.value


def test_quick_counts_the_speed_add_on_of_both_sizes():
    low, high = free_needed(SMALL, True), free_needed(Q2, True)
    assert low < high
    with pytest.raises(MemoryError, match="Small size"):
        suggest(mac(high - 1), quick=True)
    with pytest.raises(MemoryError, match="GB is free now") as plain:
        suggest(mac(low - 1), quick=True)
    assert "Small" not in str(plain.value)
    assert suggest(mac(high), quick=True).required_ram > suggest(mac(low), quick=False).required_ram


@pytest.mark.parametrize("total_gb", [16, 24, 32])
def test_nothing_changes_for_a_q2_k_user_with_enough_memory(total_gb):
    memory = mac(int(total_gb * 0.7 * GIB), total_gb)
    assert free_needed(Q2) <= memory.free_ram
    assert suggest(memory) == plan_edit(entry(Q2), memory)


@pytest.mark.parametrize("model_id", [SMALL, "qwen_edit_2511_q4_k_m", "flux2_klein_4b_q4_0"])
def test_a_size_without_an_alternative_names_fix(model_id):
    memory = mac(4 * GIB)
    with pytest.raises(MemoryError) as plain:
        plan_edit(entry(model_id), memory)
    with pytest.raises(MemoryError) as asked:
        suggest(memory, model_id=model_id)
    assert str(asked.value) == f"{plain.value} Use Fix."


def test_a_card_that_is_too_busy_for_q2_k_is_too_busy_for_small_too():
    # Beside a dedicated GPU admission does not depend on the transformer's size once the card
    # holds the tier, so there is no gap there: the plain refusal stands.
    card = EditMemory(32 * GIB, 24 * GIB, gpu_total=8 * GIB, gpu_free=3 * GIB)
    with pytest.raises(MemoryError, match="GB free GPU memory") as plain:
        suggest(card)
    assert "Small" not in str(plain.value)


def test_a_job_that_starts_in_the_gap_is_refused_with_the_suggestion(monkeypatch, tmp_path):
    memory = mac(free_needed(Q2) - GIB // 8)
    monkeypatch.setattr(
        image_edit, "check_runtime", lambda _: pytest.fail("the runtime must not start")
    )
    request = {
        "job_id": "gap",
        "model_id": Q2,
        "prompt": "Change the background.",
        "device": "mps",
        "bundle_dir": str(tmp_path),
    }
    with pytest.raises(MemoryError, match="Small size of Qwen Image Edit 2511 would fit"):
        image_edit.run_edit_job(
            request, threading.Event(), lambda _: None, sampler=lambda _: memory
        )
    # Far too little for either size: no suggestion.
    with pytest.raises(MemoryError) as plain:
        image_edit.run_edit_job(
            request,
            threading.Event(),
            lambda _: None,
            sampler=lambda _: replace(memory, available_ram=4 * GIB, obtainable_ram=4 * GIB),
        )
    assert "Small" not in str(plain.value)


def test_heavier_edit_refusal_names_a_fitting_model():
    with pytest.raises(MemoryError, match="Qwen Image Edit 2511.*would fit"):
        suggest(mac(int(11.2 * GIB)), model_id="qwen_edit_2511_q4_k_m")
