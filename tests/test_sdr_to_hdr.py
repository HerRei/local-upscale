"""SDR to HDR (core/sdr_to_hdr.py) against the published ITU values.

Sources: Recommendation ITU-R BT.2100-3 (PQ and HLG), Recommendation ITU-R BT.2087-0 (M2),
Report ITU-R BT.2446-1 § 6 (Method C) and Report ITU-R BT.2408-9 (Table 1 nominal levels,
§ 5.1.2 example, § 6.2 reference peak).
"""

import itertools

import numpy as np
import pytest
import torch

from localsr.core import sdr_to_hdr as s
from localsr.core.hdr import hdr_to_linear_nits


def tensor(values):
    return torch.tensor(values, dtype=torch.float64)


def grey(nits):
    return tensor([nits, nits, nits])


# BT.2408-9 Table 1: nominal luminance (cd/m2), %PQ, %HLG on a 1 000 cd/m2 HLG display.
TABLE_1 = [(26, 38, 38), (162, 56, 71), (179, 57, 73), (203, 58, 75)]


@pytest.mark.parametrize("nits,pq,hlg", TABLE_1)
def test_pq_and_hlg_signals_match_the_bt2408_nominal_levels(nits, pq, hlg):
    assert float(s.pq_inverse_eotf(tensor(nits))) * 100 == pytest.approx(pq, abs=0.5)
    assert float(s.hlg_inverse_eotf(grey(nits))[0]) * 100 == pytest.approx(hlg, abs=0.5)


def test_pq_end_points_and_the_bt2408_scaling_example():
    assert float(s.pq_inverse_eotf(tensor(0.0))) == pytest.approx(0.0, abs=1e-6)
    assert float(s.pq_inverse_eotf(tensor(10000.0))) == pytest.approx(1.0)
    # BT.2408-9 § 5.1.2: "for scaling = 2.03, E'(V=1) = 0.58".
    assert float(s.pq_inverse_eotf(tensor(203.0))) == pytest.approx(0.58, abs=0.001)


def test_hlg_reaches_full_signal_at_the_reference_peak_and_its_gamma_follows_note_5f():
    assert float(s.hlg_inverse_eotf(grey(1000.0))[0]) == pytest.approx(1.0)
    assert float(s.hlg_inverse_eotf(grey(0.0))[0]) == 0.0
    # BT.2100-3 Note 5f: gamma 1.2 at 1 000 cd/m2, 1.2 + 0.42 log10(L/1000) elsewhere.
    signal = s.hlg_inverse_eotf(grey(400.0), peak=2000.0)
    gamma = 1.2 + 0.42 * np.log10(2.0)
    scene = (400.0 / 2000.0) ** (1 / gamma)
    expected = 0.17883277 * np.log(12 * scene - s.HLG_B) + s.HLG_C
    assert float(signal[0]) == pytest.approx(expected)


@pytest.mark.parametrize("transfer", [16, 18])
def test_the_encodings_invert_the_engines_own_hdr_decoder(transfer):
    # hdr.py decodes BT.2100 PQ and HLG (1 000 cd/m2 display) independently.
    light = tensor([[0.5, 2.0, 30.0], [120.0, 80.0, 10.0], [600.0, 640.0, 590.0]])
    signal = s.pq_inverse_eotf(light) if transfer == 16 else s.hlg_inverse_eotf(light)
    decoded = hdr_to_linear_nits(signal.numpy().astype(np.float32), transfer)
    np.testing.assert_allclose(decoded, light.numpy(), rtol=2e-3, atol=2e-3)


def test_bt709_to_bt2020_matches_bt2087_m2():
    printed = [[0.6274, 0.3293, 0.0433], [0.0691, 0.9195, 0.0114], [0.0164, 0.0880, 0.8956]]
    np.testing.assert_allclose(s.BT709_TO_BT2020, printed, atol=0.00006)
    np.testing.assert_allclose(s.BT709_TO_BT2020.sum(axis=1), 1.0, atol=1e-12)


def test_method_c_parameters_follow_from_the_reports_conditions():
    """Eqs. (6)-(9) with 75% HLG at 96% SDR give the printed eq. (10) values. The printed
    curve is slightly off continuity at the knee (58.535 cd/m2), so the derived one, which is
    continuous, differs in the third decimal."""
    derived = s.method_c_curve(1000 * s.hlg_inverse_oetf(0.75) ** 1.2, 100 * 0.96**2.4)
    printed = s.REPORT_CURVE
    assert derived.k1 == pytest.approx(printed.k1, abs=1e-5)
    for name in ("k2", "k3", "k4"):
        assert getattr(derived, name) == pytest.approx(getattr(printed, name), rel=2e-3)
    assert derived.tone_map(derived.inflection) == pytest.approx(58.5)


def test_the_reports_curve_puts_reference_white_and_skin_where_it_says():
    curve = s.REPORT_CURVE
    reference_white = 1000 * s.hlg_inverse_oetf(0.75) ** 1.2  # 75% HLG, 203 cd/m2
    assert reference_white == pytest.approx(203, abs=0.5)
    assert (curve.tone_map(reference_white) / 100) ** (1 / 2.4) == pytest.approx(0.96, abs=0.001)
    skin = 1000 * s.hlg_inverse_oetf(0.5) ** 1.2  # 50% HLG
    assert (curve.tone_map(skin) / 100) ** (1 / 2.4) == pytest.approx(0.70, abs=0.001)


@pytest.mark.parametrize("strength", [0.0, 0.5, 1.0])
def test_the_inverse_undoes_the_tone_mapping(strength):
    curve = s.curve_for_strength(strength)
    sdr = np.linspace(0.0, 100.0, 41)
    hdr = curve.inverse(tensor(sdr)).numpy()
    back = [curve.tone_map(value) for value in hdr]
    np.testing.assert_allclose(back, sdr, atol=1e-6)


def test_strength_moves_only_the_highlights():
    assert s.sdr_white_target(0) == pytest.approx(332.4, abs=0.1)
    assert s.sdr_white_target(1) == pytest.approx(1000.0)
    below_knee = tensor([1.0, 10.0, 42.5, 58.0])
    at = {strength: s.curve_for_strength(strength) for strength in (0.0, 0.5, 1.0)}
    expected = below_knee / s.REPORT_CURVE.k1
    for curve in at.values():
        torch.testing.assert_close(curve.inverse(below_knee), expected, rtol=2e-5, atol=0)
    whites = [float(curve.inverse(tensor(100.0))) for curve in at.values()]
    assert whites == sorted(whites)
    assert whites[-1] == pytest.approx(1000.0, rel=1e-6)


def test_white_black_and_strength_one_in_the_converter():
    convert = s.SdrToHdr("pq", strength=1.0)
    frame = np.zeros((2, 2, 3), np.uint8)
    frame[0] = 255
    out = convert(frame)
    assert out.dtype == np.float32 and out.shape == frame.shape
    np.testing.assert_allclose(out[0], float(s.pq_inverse_eotf(tensor(1000.0))), atol=2e-4)
    np.testing.assert_allclose(out[1], 0.0, atol=1e-6)
    assert convert.content_light.max_cll == pytest.approx(1000.0, rel=2e-3)
    assert convert.content_light.max_fall == pytest.approx(500.0, rel=2e-3)


def test_no_channel_passes_the_peak_and_chromaticity_is_kept():
    levels = [0, 32, 96, 160, 224, 255]
    cube = np.array(list(itertools.product(levels, repeat=3)), np.uint8).reshape(-1, 1, 3)
    convert = s.SdrToHdr("pq", strength=1.0)
    light = convert.display_light(cube).double().numpy().reshape(-1, 3)
    assert light.max() <= 1000.0 * 1.001
    assert light.min() >= 0.0
    sdr = ((cube.reshape(-1, 3) / 255.0) ** 2.4 * 100) @ s.BT709_TO_BT2020.T
    lit = sdr.sum(axis=1) > 1.0

    def xy(rgb):
        xyz = rgb @ s.METHOD_C_RGB_TO_XYZ.T
        return xyz[:, :2] / xyz.sum(axis=1, keepdims=True)

    np.testing.assert_allclose(xy(light[lit]), xy(sdr[lit]), atol=2e-4)


def test_sixteen_bit_and_float_frames_match_eight_bit():
    convert = s.SdrToHdr("hlg", strength=0.5)
    rng = np.random.default_rng(0)
    eight = rng.integers(0, 256, (8, 8, 3), dtype=np.uint8)
    reference = convert(eight)
    np.testing.assert_allclose(convert(eight.astype(np.uint16) * 257), reference, atol=1e-5)
    np.testing.assert_allclose(convert(eight.astype(np.float32) / 255), reference, atol=1e-5)


def test_uint16_falls_back_to_int32_when_torch_lacks_uint16(monkeypatch):
    convert = s.SdrToHdr("hlg", strength=0.5)
    rng = np.random.default_rng(0)
    eight = rng.integers(0, 256, (8, 8, 3), dtype=np.uint8)
    reference = convert(eight)
    real_from_numpy = torch.from_numpy

    def legacy_from_numpy(array: np.ndarray) -> torch.Tensor:
        if array.dtype == np.uint16:
            raise TypeError("can't convert np.ndarray of type numpy.uint16.")
        return real_from_numpy(array)

    monkeypatch.delattr(torch, "uint16", raising=False)
    monkeypatch.setattr(torch, "from_numpy", legacy_from_numpy)
    np.testing.assert_allclose(convert(eight.astype(np.uint16) * 257), reference, atol=1e-5)


def test_bad_transfer_is_refused():
    with pytest.raises(ValueError):
        s.SdrToHdr("dolby")


def test_hdr10_metadata_for_each_encoder():
    light = s.ContentLight(max_cll=576.4, max_fall=40.2)
    metadata = s.SdrToHdr("pq").metadata()
    assert metadata is not None and s.SdrToHdr("hlg").metadata() is None
    metadata = s.HdrMetadata(light)
    assert metadata.light_levels() == (577, 41)
    assert metadata.x265_params() == [
        "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)",
        "max-cll=577,41",
    ]
    assert metadata.svtav1_params() == (
        "mastering-display=G(0.265,0.69)B(0.15,0.06)R(0.68,0.32)WP(0.3127,0.329)L(1000,0.0001)"
    )
    mastering, levels = metadata.sei_payloads()
    assert len(mastering) == 24
    assert int.from_bytes(mastering[0:2], "big") == 13250  # green x, 0.00002 units
    assert int.from_bytes(mastering[16:20], "big") == 10_000_000  # 1 000 cd/m2
    assert int.from_bytes(mastering[20:24], "big") == 1  # 0.0001 cd/m2
    assert levels == (577).to_bytes(2, "big") + (41).to_bytes(2, "big")
    unmeasured = s.HdrMetadata(s.ContentLight())
    assert unmeasured.light_levels() is None
    assert unmeasured.sei_payloads()[1] is None
    assert unmeasured.x265_params()[1:] == []


@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="no Metal device")
def test_the_converter_runs_on_metal_like_on_the_cpu():
    rng = np.random.default_rng(1)
    frame = rng.integers(0, 256, (64, 96, 3), dtype=np.uint8)
    for transfer in ("pq", "hlg"):
        cpu = s.SdrToHdr(transfer, 0.5)
        metal = s.SdrToHdr(transfer, 0.5, device="mps")
        np.testing.assert_allclose(metal(frame), cpu(frame), atol=2e-4)
        assert metal.content_light.max_cll == pytest.approx(cpu.content_light.max_cll, rel=1e-4)
