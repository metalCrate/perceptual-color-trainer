"""Color science primitives: CIELAB (D65), sRGB, CIEDE2000.

Ported unchanged in substance from ColorTrainingV2 app/color.py (tested against
Sharma, Wu & Dalal 2005 reference pairs)."""

import math

import numpy as np

XN = 0.95047
YN = 1.00000
ZN = 1.08883

RGB_TO_XYZ = (
    (0.4124564, 0.3575761, 0.1804375),
    (0.2126729, 0.7151522, 0.0721750),
    (0.0193339, 0.1191920, 0.9503041),
)

XYZ_TO_RGB = (
    (3.2404542, -1.5371385, -0.4985314),
    (-0.9692660, 1.8760108, 0.0415560),
    (0.0556434, -0.2040259, 1.0572252),
)

_EPSILON = 216.0 / 24389.0
_KAPPA = 24389.0 / 27.0


def _linear_to_encoded(v: float) -> float:
    if v <= 0.0031308:
        return 12.92 * v
    return 1.055 * v ** (1.0 / 2.4) - 0.055


def _encoded_to_linear(v: float) -> float:
    if v <= 0.04045:
        return v / 12.92
    return ((v + 0.055) / 1.055) ** 2.4


def _f(t: float) -> float:
    if t > _EPSILON:
        return t ** (1.0 / 3.0)
    return (_KAPPA * t + 16.0) / 116.0


def _f_inv(t: float) -> float:
    if t > 6.0 / 29.0:
        return t ** 3
    return 3.0 * (6.0 / 29.0) ** 2 * (t - 4.0 / 29.0)


def _matmul(m, v):
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _snap_boundary(c: float) -> float:
    # The supplied matrices are not exact inverses; absorb that roundoff.
    if -1e-6 <= c < 0.0:
        return 0.0
    if 1.0 < c <= 1.0 + 1e-6:
        return 1.0
    return c


def lab_to_xyz(lab: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert CIELAB to XYZ (0-1 scale) using the D65 reference white."""
    l, a, b = lab
    fy = (l + 16.0) / 116.0
    fx = fy + a / 500.0
    fz = fy - b / 200.0
    return (
        XN * _f_inv(fx),
        YN * _f_inv(fy),
        ZN * _f_inv(fz),
    )


def xyz_to_lab(xyz: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert XYZ (0-1 scale) to CIELAB using the D65 reference white."""
    x, y, z = xyz
    fx = _f(x / XN)
    fy = _f(y / YN)
    fz = _f(z / ZN)
    return (
        116.0 * fy - 16.0,
        500.0 * (fx - fy),
        200.0 * (fy - fz),
    )


def linear_srgb_to_xyz(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert linear sRGB (0-1) to XYZ (0-1)."""
    return _matmul(RGB_TO_XYZ, rgb)


def xyz_to_linear_srgb(xyz: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert XYZ (0-1) to linear sRGB (may be outside [0, 1])."""
    return _matmul(XYZ_TO_RGB, xyz)


def lab_to_srgb8(lab: tuple[float, float, float]) -> tuple[int, int, int] | None:
    """Convert CIELAB to 8-bit sRGB, or return None if out of gamut.

    Out of gamut means any linear channel would fall outside
    [-epsilon, 1+epsilon] with epsilon = 1e-7. Do not clip.
    Return None instead.
    """
    linear = xyz_to_linear_srgb(lab_to_xyz(lab))
    if not all(-1e-7 <= _snap_boundary(c) <= 1.0 + 1e-7 for c in linear):
        return None
    return (
        int(round(_linear_to_encoded(_snap_boundary(linear[0])) * 255.0)),
        int(round(_linear_to_encoded(_snap_boundary(linear[1])) * 255.0)),
        int(round(_linear_to_encoded(_snap_boundary(linear[2])) * 255.0)),
    )


def srgb8_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    """Convert 8-bit sRGB to CIELAB."""
    linear = tuple(_encoded_to_linear(c / 255.0) for c in rgb)
    return xyz_to_lab(linear_srgb_to_xyz(linear))


def is_in_gamut(lab: tuple[float, float, float], epsilon: float = 1e-7) -> bool:
    """Return True if lab maps to linear sRGB within [-epsilon, 1+epsilon]."""
    linear = xyz_to_linear_srgb(lab_to_xyz(lab))
    return all(-epsilon <= _snap_boundary(c) <= 1.0 + epsilon for c in linear)


def _hue_deg(b: float, a: float) -> float:
    return math.degrees(math.atan2(b, a)) % 360.0


def delta_e00(
    lab1: tuple[float, float, float],
    lab2: tuple[float, float, float],
) -> float:
    """CIEDE2000 color difference between two CIELAB points.

    Reference: Sharma, Wu & Dalal (2005), "The CIEDE2000 Color-Difference
    Formula: Implementation Notes, Supplementary Test Data, and Mathematical
    Observations", Color Research & Application 30(1), 21-30.

    Use kL = kC = kH = 1.0 (reference conditions). No keyword arguments.
    """
    l1, a1, b1 = lab1
    l2, a2, b2 = lab2

    c1 = math.hypot(a1, b1)
    c2 = math.hypot(a2, b2)
    c_bar = (c1 + c2) / 2.0
    c_bar7 = c_bar ** 7
    g = 0.5 * (1.0 - math.sqrt(c_bar7 / (c_bar7 + 25.0 ** 7)))

    a1p = (1.0 + g) * a1
    a2p = (1.0 + g) * a2
    c1p = math.hypot(a1p, b1)
    c2p = math.hypot(a2p, b2)
    h1p = _hue_deg(b1, a1p) if c1p != 0.0 else 0.0
    h2p = _hue_deg(b2, a2p) if c2p != 0.0 else 0.0

    dlp = l2 - l1
    dcp = c2p - c1p

    # Hue difference, wrapped into [-180, 180] (Sharma 2005 eq. 10).
    if c1p * c2p == 0.0:
        dhp = 0.0
    else:
        dhp = h2p - h1p
        if dhp > 180.0:
            dhp -= 360.0
        elif dhp < -180.0:
            dhp += 360.0
    dhp_term = 2.0 * math.sqrt(c1p * c2p) * math.sin(math.radians(dhp / 2.0))

    lbarp = (l1 + l2) / 2.0
    cbarp = (c1p + c2p) / 2.0

    if c1p * c2p == 0.0:
        hbarp = h1p + h2p
    elif abs(h1p - h2p) <= 180.0:
        hbarp = (h1p + h2p) / 2.0
    elif h1p + h2p < 360.0:
        hbarp = (h1p + h2p + 360.0) / 2.0
    else:
        hbarp = (h1p + h2p - 360.0) / 2.0

    t = (
        1.0
        - 0.17 * math.cos(math.radians(hbarp - 30.0))
        + 0.24 * math.cos(math.radians(2.0 * hbarp))
        + 0.32 * math.cos(math.radians(3.0 * hbarp + 6.0))
        - 0.20 * math.cos(math.radians(4.0 * hbarp - 63.0))
    )
    d_theta = 30.0 * math.exp(-(((hbarp - 275.0) / 25.0) ** 2))
    cbarp7 = cbarp ** 7
    rc = 2.0 * math.sqrt(cbarp7 / (cbarp7 + 25.0 ** 7))
    rt = -math.sin(math.radians(2.0 * d_theta)) * rc

    sl = 1.0 + (0.015 * (lbarp - 50.0) ** 2) / math.sqrt(
        20.0 + (lbarp - 50.0) ** 2
    )
    sc = 1.0 + 0.045 * cbarp
    sh = 1.0 + 0.015 * cbarp * t

    term_l = dlp / sl
    term_c = dcp / sc
    term_h = dhp_term / sh
    return math.sqrt(
        term_l ** 2 + term_c ** 2 + term_h ** 2 + rt * term_c * term_h
    )


def area_average_lab(pixels: np.ndarray) -> tuple[float, float, float]:
    """CIELAB of the linear-light area average of an array of 8-bit sRGB pixels.

    pixels: numpy array shape (H, W, 3), dtype uint8 or similar integer
            type, values 0-255.

    Steps:
        1. Cast pixels to float64 (avoid integer overflow in the mean).
        2. Normalize integer values to 0-1 encoded sRGB.
        3. Apply encoded_to_linear per channel.
        4. Average over all pixels (mean of linear RGB across H×W).
        5. Convert mean linear RGB to XYZ to Lab.

    Raises ValueError if pixels.shape != (H, W, 3) with H, W >= 1,
    or if pixels is empty.
    """
    if (
        pixels.ndim != 3
        or pixels.shape[2] != 3
        or pixels.shape[0] < 1
        or pixels.shape[1] < 1
    ):
        raise ValueError("pixels must have shape (H, W, 3) with H, W >= 1")

    encoded = pixels.astype(np.float64) / 255.0
    linear = np.where(
        encoded <= 0.04045,
        encoded / 12.92,
        ((encoded + 0.055) / 1.055) ** 2.4,
    )
    mean_linear = linear.mean(axis=(0, 1))
    xyz = linear_srgb_to_xyz(
        (float(mean_linear[0]), float(mean_linear[1]), float(mean_linear[2]))
    )
    return xyz_to_lab(xyz)
