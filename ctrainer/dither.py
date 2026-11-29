"""Shared-Bayer spatial dither, defined in linear light.

Every patch (reference and deviant) is a 16x16 tile repeated exactly across a
256x256 patch at phase (0, 0). All three channels use the same Bayer matrix.

Difference from ColorTrainingV2: V2 split each channel between two adjacent
8-bit codes using the fraction of the *encoded* value. The charter defines the
achieved colour as the mean of the *linear-light* pixels, so here the fraction
is computed in linear light. That makes the tile mean match the target to
within 1/256 of one code step in linear light, rather than carrying an extra
gamma-curvature error.

The achieved colour of a patch is always computed from its actual pixels with
``color.area_average_lab`` and never assumed equal to the requested colour.
"""

from __future__ import annotations

import hashlib
import math

import numpy as np

from ctrainer.color import (
    _encoded_to_linear,
    _snap_boundary,
    area_average_lab,
    lab_to_xyz,
    xyz_to_linear_srgb,
)

TILE = 16
PATCH = 256
_LEVELS = TILE * TILE


class OutOfGamutError(Exception):
    """The Lab value maps outside the sRGB gamut."""


def _bayer(n: int) -> list[list[int]]:
    if n == 1:
        return [[0]]
    half = n // 2
    sub = _bayer(half)
    out = [[0] * n for _ in range(n)]
    for i in range(half):
        for j in range(half):
            v = 4 * sub[i][j]
            out[i][j] = v
            out[i][j + half] = v + 2
            out[i + half][j] = v + 3
            out[i + half][j + half] = v + 1
    return out


BAYER = np.array(_bayer(TILE), dtype=np.int64)
assert sorted(BAYER.ravel().tolist()) == list(range(_LEVELS))

# Linear-light value of each 8-bit code.
_CODE_LINEAR = np.array([_encoded_to_linear(c / 255.0) for c in range(256)])


def lab_to_linear(lab) -> tuple[float, float, float]:
    """Lab -> linear sRGB in [0, 1]; raises OutOfGamutError otherwise."""
    linear = tuple(_snap_boundary(c) for c in xyz_to_linear_srgb(lab_to_xyz(lab)))
    if not all(-1e-7 <= c <= 1.0 + 1e-7 for c in linear):
        raise OutOfGamutError(f"Lab {tuple(lab)} is outside the sRGB gamut")
    return tuple(min(1.0, max(0.0, c)) for c in linear)


def _channel_split(target_linear: float) -> tuple[int, int, int]:
    """Return (lo_code, hi_code, n_hi) so the tile's linear mean is closest."""
    # Largest code whose linear value does not exceed the target.
    lo = int(np.searchsorted(_CODE_LINEAR, target_linear, side="right") - 1)
    lo = max(0, min(255, lo))
    if lo == 255:
        return 255, 255, 0
    hi = lo + 1
    span = _CODE_LINEAR[hi] - _CODE_LINEAR[lo]
    frac = (target_linear - _CODE_LINEAR[lo]) / span
    n_hi = int(math.floor(frac * _LEVELS + 0.5))
    n_hi = max(0, min(_LEVELS, n_hi))
    return lo, hi, n_hi


def tile_for_lab(lab) -> np.ndarray:
    """16x16x3 uint8 tile whose linear-light mean approximates ``lab``."""
    linear = lab_to_linear(lab)
    tile = np.empty((TILE, TILE, 3), dtype=np.uint8)
    for c in range(3):
        lo, hi, n_hi = _channel_split(linear[c])
        # Cells with Bayer rank < n_hi take the high code.
        tile[:, :, c] = np.where(BAYER < n_hi, hi, lo)
    return tile


def render_patch(tile: np.ndarray, size: int = PATCH) -> np.ndarray:
    """Repeat the tile exactly across a size x size patch at phase (0, 0)."""
    if tile.shape != (TILE, TILE, 3) or tile.dtype != np.uint8:
        raise ValueError("tile must be a (16, 16, 3) uint8 array")
    if size % TILE:
        raise ValueError("patch size must be a multiple of the tile size")
    reps = size // TILE
    return np.tile(tile, (reps, reps, 1))


def patch_sha256(patch: np.ndarray) -> str:
    """SHA-256 of the patch's RGB bytes in row-major order (no alpha)."""
    return hashlib.sha256(np.ascontiguousarray(patch, dtype=np.uint8).tobytes()).hexdigest()


def achieved_lab(patch: np.ndarray) -> tuple[float, float, float]:
    """Achieved colour = Lab of the linear-light mean over every pixel."""
    return area_average_lab(patch)
