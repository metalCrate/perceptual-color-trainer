"""Deviant solver: find the Lab point at a requested CIEDE2000 distance along one axis.

Ported from ColorTrainingV2 app/foil.py (solve_foil)."""

import math

from ctrainer.color import delta_e00, is_in_gamut

_INITIAL_STEP = 0.5
_STEP_GROWTH = 1.5
_MAX_STEP = 50.0
_BOUNDARY_ITERATIONS = 40


class OutOfGamutError(Exception):
    """Raised when a requested ΔE₀₀ is not reachable in gamut."""


def _cylindrical_to_lab(l_star, c_star, h_deg):
    """Convert (L*, C*, h°) to (L*, a*, b*)."""
    radians = math.radians(h_deg)
    return (
        l_star,
        c_star * math.cos(radians),
        c_star * math.sin(radians),
    )


def _lab_to_cylindrical(lab):
    """Convert (L*, a*, b*) to (L*, C*, h°)."""
    l_star, a_star, b_star = lab
    c_star = math.hypot(a_star, b_star)
    h_deg = math.degrees(math.atan2(b_star, a_star)) % 360.0
    return (l_star, c_star, h_deg)


def _parameter_to_lab(parameter, axis, reference_lab):
    """Convert an axis-specific scalar parameter to a full Lab tuple,
    holding the other two coordinates at reference values."""
    l_ref, a_ref, b_ref = reference_lab
    l_star, c_star, h_deg = _lab_to_cylindrical(reference_lab)
    if axis == "hue":
        return _cylindrical_to_lab(l_star, c_star, parameter % 360.0)
    if axis == "lightness":
        return (parameter, a_ref, b_ref)
    return _cylindrical_to_lab(l_star, max(0.0, parameter), h_deg)


def solve_foil(
    reference_lab: tuple[float, float, float],
    axis: str,
    sign: int,
    target_delta_e: float,
    tolerance: float = 0.01,
    max_iterations: int = 24,
) -> tuple[float, float, float]:
    """Find a CIELAB point that differs from reference_lab by target_delta_e
    in CIEDE2000 along the given discrimination axis and direction.

    Parameters
    ----------
    reference_lab : tuple of (L*, a*, b*)
    axis : one of "hue", "lightness", "chroma"
    sign : +1 or -1, indicating direction along the axis
    target_delta_e : requested CIEDE2000 difference, > 0
    tolerance : accepted absolute error in ΔE₀₀ (default 0.01)
    max_iterations : upper bound on bisection iterations (default 24)

    Returns
    -------
    (L*, a*, b*) of the foil color.

    Raises
    ------
    ValueError if axis is not one of the three valid strings, sign is not
    +1 or -1, or target_delta_e <= 0.
    OutOfGamutError if the reference is out of gamut, or if no in-gamut
    point along the axis at the requested ΔE₀₀ exists within the maximum
    ΔE₀₀ range searched.
    """
    if axis not in ("hue", "lightness", "chroma"):
        raise ValueError("axis must be 'hue', 'lightness', or 'chroma'")
    if sign not in (1, -1):
        raise ValueError("sign must be +1 or -1")
    if target_delta_e <= 0:
        raise ValueError("target_delta_e must be > 0")
    if not is_in_gamut(reference_lab):
        raise OutOfGamutError("reference out of gamut")

    l_ref, a_ref, b_ref = reference_lab
    _, c_ref, h_ref = _lab_to_cylindrical(reference_lab)

    if axis == "hue":
        if c_ref < 1e-6:
            raise ValueError("hue axis is undefined for neutral colors")
        reference_parameter = h_ref
        # CIEDE2000 wraps the hue difference at ±180°, so offsets past the
        # half-circle move in the opposite direction.
        maximum_offset = 180.0
    elif axis == "lightness":
        reference_parameter = l_ref
        maximum_offset = (100.0 - l_ref) if sign > 0 else l_ref
    else:
        if c_ref < 1e-6 and sign < 0:
            raise OutOfGamutError(
                "cannot decrease chroma of a neutral reference"
            )
        reference_parameter = c_ref
        maximum_offset = 200.0 if sign > 0 else c_ref

    if maximum_offset <= 0.0:
        raise OutOfGamutError(
            f"no {axis} range available in the requested direction"
        )

    low_parameter = reference_parameter
    low_delta_e = 0.0
    high_parameter = None
    high_delta_e = None
    last_in_gamut_parameter = reference_parameter

    offset = 0.0
    step = _INITIAL_STEP
    while True:
        offset = min(offset + step, maximum_offset)
        parameter = reference_parameter + sign * offset
        candidate_lab = _parameter_to_lab(parameter, axis, reference_lab)
        if is_in_gamut(candidate_lab):
            candidate_delta_e = delta_e00(reference_lab, candidate_lab)
            if candidate_delta_e >= target_delta_e:
                high_parameter = parameter
                high_delta_e = candidate_delta_e
                break
            if candidate_delta_e >= low_delta_e:
                low_parameter = parameter
                low_delta_e = candidate_delta_e
            last_in_gamut_parameter = parameter
        elif axis != "hue":
            # Leaving the gamut ends the reachable ray; refine its boundary.
            in_parameter = last_in_gamut_parameter
            out_parameter = parameter
            for _ in range(_BOUNDARY_ITERATIONS):
                mid_parameter = (in_parameter + out_parameter) / 2.0
                mid_lab = _parameter_to_lab(
                    mid_parameter, axis, reference_lab
                )
                if is_in_gamut(mid_lab):
                    in_parameter = mid_parameter
                else:
                    out_parameter = mid_parameter
            boundary_parameter = in_parameter
            boundary_lab = _parameter_to_lab(
                boundary_parameter, axis, reference_lab
            )
            boundary_delta_e = delta_e00(reference_lab, boundary_lab)
            if boundary_delta_e >= target_delta_e:
                high_parameter = boundary_parameter
                high_delta_e = boundary_delta_e
            break

        if offset >= maximum_offset:
            break
        step = min(step * _STEP_GROWTH, _MAX_STEP)

    if high_parameter is None:
        raise OutOfGamutError(
            f"target ΔE00={target_delta_e:.4f} not reachable along "
            f"{axis} with sign {sign:+d}"
        )

    best_lab = None
    best_error = math.inf

    for _ in range(max_iterations):
        mid_parameter = (low_parameter + high_parameter) / 2.0
        mid_lab = _parameter_to_lab(mid_parameter, axis, reference_lab)
        if not is_in_gamut(mid_lab):
            high_parameter = mid_parameter
            continue
        mid_delta_e = delta_e00(reference_lab, mid_lab)
        mid_error = abs(mid_delta_e - target_delta_e)
        if mid_error < best_error:
            best_error = mid_error
            best_lab = mid_lab
        if mid_error <= tolerance:
            return mid_lab
        if mid_delta_e < target_delta_e:
            low_parameter = mid_parameter
            low_delta_e = mid_delta_e
        else:
            high_parameter = mid_parameter
            high_delta_e = mid_delta_e

    for parameter in (low_parameter, high_parameter):
        candidate_lab = _parameter_to_lab(parameter, axis, reference_lab)
        if not is_in_gamut(candidate_lab):
            continue
        candidate_delta_e = delta_e00(reference_lab, candidate_lab)
        candidate_error = abs(candidate_delta_e - target_delta_e)
        if candidate_error < best_error:
            best_error = candidate_error
            best_lab = candidate_lab

    if best_lab is not None and best_error <= 2.0 * tolerance:
        return best_lab

    raise OutOfGamutError(
        f"bisection did not converge within {max_iterations} iterations: "
        f"last bracket [target={target_delta_e:.4f}, "
        f"low={low_delta_e:.4f}, high={high_delta_e:.4f}]"
    )
