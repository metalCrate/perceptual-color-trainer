import numpy as np
import pytest

from ctrainer import dither
from ctrainer.color import delta_e00
from ctrainer.deviant import solve_foil
from ctrainer.protocol import Protocol

P = Protocol.load()


def test_bayer_is_a_permutation_of_all_ranks():
    assert sorted(dither.BAYER.ravel().tolist()) == list(range(256))


def test_all_channels_share_one_bayer_arrangement():
    tile = dither.tile_for_lab((60.0, 12.0, -7.0))
    for c in range(3):
        ch = tile[:, :, c].astype(int)
        lo, hi = ch.min(), ch.max()
        if lo == hi:
            continue
        n_hi = int((ch == hi).sum())
        assert ((ch == hi) == (dither.BAYER < n_hi)).all()


def test_patch_repeats_tile_exactly_at_phase_zero():
    tile = dither.tile_for_lab((55.0, 3.0, 9.0))
    patch = dither.render_patch(tile)
    assert patch.shape == (256, 256, 3)
    for y in range(0, 256, 16):
        for x in range(0, 256, 16):
            assert (patch[y:y + 16, x:x + 16] == tile).all()


@pytest.mark.parametrize("rid", list(P.raw["regions"]) + list(P.raw["practice_regions"]))
def test_reference_patch_mean_matches_target(rid):
    region = P.region(rid)
    patch = dither.render_patch(dither.tile_for_lab(region.lab))
    assert delta_e00(dither.achieved_lab(patch), region.lab) < 0.01


def test_out_of_gamut_raises():
    with pytest.raises(dither.OutOfGamutError):
        dither.tile_for_lab((60.0, 120.0, 0.0))


@pytest.mark.parametrize("rid", list(P.raw["regions"]) + list(P.raw["practice_regions"]))
def test_quantization_gap_within_registered_limit(rid):
    """Computational re-check of the 0.05 dE00 criterion on a 0.25 dE00 grid
    from 0.5 to 12 plus the anchor level. Achieved dE00 is computed from the
    linear-light means of the full rendered patches."""
    region = P.region(rid)
    ref = dither.achieved_lab(dither.render_patch(dither.tile_for_lab(region.lab)))
    levels = list(np.arange(0.5, 12.0001, 0.25)) + [P.raw["anchors"]["level_de00"]]
    worst = 0.0
    for level in levels:
        dev_lab = solve_foil(region.lab, region.axis, region.direction, float(level))
        dev = dither.achieved_lab(dither.render_patch(dither.tile_for_lab(dev_lab)))
        worst = max(worst, abs(delta_e00(ref, dev) - level))
    assert worst <= P.raw["quantization_gap_max_de00"], worst
