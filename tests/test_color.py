import numpy as np
import pytest

from ctrainer.color import (
    area_average_lab,
    delta_e00,
    is_in_gamut,
    lab_to_srgb8,
    linear_srgb_to_xyz,
    srgb8_to_lab,
    xyz_to_lab,
)

_SHARMA_PAIRS = [
    ((50.0000, 2.6772, -79.7751), (50.0000, 0.0000, -82.7485), 2.0425),
    ((50.0000, 3.1571, -77.2803), (50.0000, 0.0000, -82.7485), 2.8615),
    ((50.0000, 2.8361, -74.0200), (50.0000, 0.0000, -82.7485), 3.4412),
    ((50.0000, -1.3802, -84.2814), (50.0000, 0.0000, -82.7485), 1.0000),
    ((50.0000, -1.1848, -84.8006), (50.0000, 0.0000, -82.7485), 1.0000),
    ((50.0000, -0.9009, -85.5211), (50.0000, 0.0000, -82.7485), 1.0000),
    ((50.0000, 0.0000, 0.0000), (50.0000, -1.0000, 2.0000), 2.3669),
    ((50.0000, -1.0000, 2.0000), (50.0000, 0.0000, 0.0000), 2.3669),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0009), 7.1792),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0010), 7.1792),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0011), 7.2195),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0012), 7.2195),
    ((50.0000, -0.0010, 2.4900), (50.0000, 0.0009, -2.4900), 4.8045),
    ((50.0000, -0.0010, 2.4900), (50.0000, 0.0010, -2.4900), 4.8045),
    ((50.0000, -0.0010, 2.4900), (50.0000, 0.0011, -2.4900), 4.7461),
    ((50.0000, 2.5000, 0.0000), (50.0000, 0.0000, -2.5000), 4.3065),
    ((50.0000, 2.5000, 0.0000), (73.0000, 25.0000, -18.0000), 27.1492),
    ((50.0000, 2.5000, 0.0000), (61.0000, -5.0000, 29.0000), 22.8977),
    ((50.0000, 2.5000, 0.0000), (56.0000, -27.0000, -3.0000), 31.9030),
    ((50.0000, 2.5000, 0.0000), (58.0000, 24.0000, 15.0000), 19.4535),
    ((50.0000, 2.5000, 0.0000), (50.0000, 3.1736, 0.5854), 1.0000),
    ((50.0000, 2.5000, 0.0000), (50.0000, 3.2972, 0.0000), 1.0000),
    ((50.0000, 2.5000, 0.0000), (50.0000, 1.8634, 0.5757), 1.0000),
    ((50.0000, 2.5000, 0.0000), (50.0000, 3.2592, 0.3350), 1.0000),
    ((60.2574, -34.0099, 36.2677), (60.4626, -34.1751, 39.4387), 1.2644),
    ((63.0109, -31.0961, -5.8663), (62.8187, -29.7946, -4.0864), 1.2630),
    ((61.2901, 3.7196, -5.3901), (61.4292, 2.2480, -4.9620), 1.8731),
    ((35.0831, -44.1164, 3.7933), (35.0232, -40.0716, 1.5901), 1.8645),
    ((22.7233, 20.0904, -46.6940), (23.0331, 14.9730, -42.5619), 2.0373),
    ((36.4612, 47.8580, 18.3852), (36.2715, 50.5065, 21.2231), 1.4146),
    ((90.8027, -2.0831, 1.4410), (91.1528, -1.6435, 0.0447), 1.4441),
    ((90.9257, -0.5406, -0.9208), (88.6381, -0.8985, -0.7239), 1.5381),
    ((6.7747, -0.2908, -2.4247), (5.8714, -0.0985, -2.2286), 0.6377),
    ((2.0776, 0.0795, -1.1350), (0.9033, -0.0636, -0.5514), 0.9082),
]


@pytest.mark.parametrize(
    "index,lab1,lab2,expected",
    [
        (index, lab1, lab2, expected)
        for index, (lab1, lab2, expected) in enumerate(_SHARMA_PAIRS)
    ],
    ids=[f"pair-{index}" for index in range(len(_SHARMA_PAIRS))],
)
def test_ciede2000_sharma(index, lab1, lab2, expected):
    actual = delta_e00(lab1, lab2)
    assert abs(actual - expected) < 1e-4, (
        f"pair {index}: lab1={lab1}, lab2={lab2}, "
        f"expected={expected}, actual={actual}"
    )


@pytest.mark.parametrize(
    "rgb",
    [
        (0, 0, 0),
        (128, 128, 128),
        (255, 255, 255),
        (255, 0, 0),
        (0, 255, 0),
        (0, 0, 255),
        (255, 255, 0),
        (255, 0, 255),
        (0, 255, 255),
    ],
)
def test_srgb8_roundtrip_exact(rgb):
    assert lab_to_srgb8(srgb8_to_lab(rgb)) == rgb


@pytest.mark.parametrize(
    "lab",
    [
        pytest.param((60.0, 22.657, 10.565), id="H1"),
        pytest.param((60.0, 8.550, 23.492), id="H2"),
        pytest.param((60.0, -10.565, 22.657), id="H3"),
        pytest.param((60.0, -23.492, 8.550), id="H4"),
        pytest.param((60.0, -22.657, -10.565), id="H5"),
        pytest.param((60.0, -8.550, -23.492), id="H6"),
        pytest.param((60.0, 10.565, -22.657), id="H7"),
        pytest.param((60.0, 23.492, -8.550), id="H8"),
        pytest.param((40.0, 0.0, 0.0), id="L1"),
        pytest.param((55.0, 0.0, 0.0), id="L2"),
        pytest.param((70.0, 0.0, 0.0), id="L3"),
        pytest.param((85.0, 0.0, 0.0), id="L4"),
        pytest.param((60.0, 5.657, 5.657), id="C1"),
        pytest.param((60.0, 10.607, 10.607), id="C2"),
        pytest.param((60.0, 15.556, 15.556), id="C3"),
        pytest.param((60.0, 20.506, 20.506), id="C4"),
    ],
)
def test_reference_color_roundtrip(lab):
    rgb = lab_to_srgb8(lab)
    assert rgb is not None, f"{lab} unexpectedly out of gamut"
    back = srgb8_to_lab(rgb)
    de = delta_e00(lab, back)
    assert de < 2.0, f"{lab}: round-trip delta_e00={de}"


@pytest.mark.parametrize(
    "lab",
    [
        (50.0, 100.0, 100.0),
        (50.0, -100.0, 100.0),
        (50.0, 100.0, -100.0),
    ],
)
def test_out_of_gamut_rejected(lab):
    assert lab_to_srgb8(lab) is None
    assert is_in_gamut(lab) is False


def test_area_average_uniform_patch():
    pixels = np.full((16, 16, 3), 128, dtype=np.uint8)
    avg = area_average_lab(pixels)
    expected = srgb8_to_lab((128, 128, 128))
    assert delta_e00(avg, expected) < 1e-6


def test_area_average_half_red_half_black():
    pixels = np.zeros((16, 16, 3), dtype=np.uint8)
    pixels[:, :8, 0] = 255
    avg = area_average_lab(pixels)
    linear_half = (0.5, 0.0, 0.0)
    expected = xyz_to_lab(linear_srgb_to_xyz(linear_half))
    assert delta_e00(avg, expected) < 1e-6


@pytest.mark.parametrize(
    "shape",
    [
        (10, 10),
        (10, 10, 3, 1),
        (0, 0, 3),
    ],
)
def test_area_average_invalid_shape(shape):
    with pytest.raises(ValueError):
        area_average_lab(np.zeros(shape, dtype=np.uint8))
