"""Real-time hidden-Markov-model (HMM) active reset: a clamped log-likelihood-ratio filter on the
readout I quadrature.

The belief L = ln P(g)/P(e) (positive favours g) is updated after every measurement with the
equal-sigma Gaussian log-likelihood ratio

    llr(I) = (mu_g - mu_e) / sigma**2 * (I - I_mid),    I_mid = (mu_g + mu_e) / 2
    L      = max(L + llr(I), L_min)

where llr is clipped to +-L_clip first (double clamp) when use_L_clip is True. The lower clamp
stands in for the g <-> e transitions between measurements. When L < L_flip an x180 is played and
L -> -L. The reset ends once L >= L_stop.

L_max, the strongest belief in g the model can reach (from calibration), is not applied in the
loop: it is only used to check that L_stop <= L_max. An upper clamp would change nothing, since
any L above L_stop ends the reset at once, and after a flip -L <= |L_min| < L_stop.

In QUA, L is held in units of |llr_slope| nats, so every update is only +-(I - I_mid) and needs no
multiplication. The sign is resolved at compile time: the update is (I - I_mid) when mu_g > mu_e
and (I_mid - I) when mu_e > mu_g, so a g-like measurement always increases L.

Where the parameters live: the blob statistics (mu_g, mu_e, sigma) belong to the readout pulse
(for now only :class:`DrachmaReadoutPulse` has them); the L parameters, dead_time and the step
limit max_attempts belong to the ``HmmResetMacro``.
"""

import warnings
from typing import Optional, Union

from qm.qua import Util, assign

__all__ = [
    "HMM_RESET_TYPE",
    "HMM_RESET_MACRO_NAME",
    "hmm_reset_constants",
    "update_hmm_belief",
    "validate_hmm_reset_parameters",
]

# The reset_type of the HMM active reset, as passed to BaseTransmon.reset. The Literal annotations
# of BaseTransmon.reset and HmmResetMacro.reset_type must spell it out; a test keeps them in step.
HMM_RESET_TYPE = "active_hmm"
# The key of the HmmResetMacro in qubit.macros that BaseTransmon.reset(HMM_RESET_TYPE) reads.
HMM_RESET_MACRO_NAME = f"reset_{HMM_RESET_TYPE}"

_FIXED_MAX = 8.0  # QUA fixed is a 4.28 number in [-8, 8)
_FIXED_LSB = 2.0**-28  # resolution of a QUA fixed
# A nonzero threshold smaller than this (100 LSB) is rounded by more than 1 % in QUA.
_FIXED_MIN = 100 * _FIXED_LSB
# Headroom kept below the fixed range by the I clamp, for the rounding of the constants.
_FIXED_MARGIN = 2.0**-16
# The blobs should lie within the I clamp out to this many sigma, or the clamp distorts the llr.
_BLOB_SIGMAS = 5


def validate_hmm_reset_parameters(
    *,
    L_min: float,
    L_max: float,
    L_clip: Optional[float],
    use_L_clip: bool,
    L_init: float,
    L_flip: float,
    L_stop: float,
    max_attempts: int,
    dead_time: Union[int, float],
    label: str = "HMM active reset",
) -> int:
    """Validate the HMM active-reset parameters that do not depend on the readout pulse.

    These are the checks of :func:`hmm_reset_constants` that need no blob statistics, so they can
    run at config time (``HmmResetMacro.__post_init__``). See that function for the arguments.

    Returns:
        dead_time as an int (a whole-number float is cast).

    Raises:
        ValueError: If the bounds are not ordered as L_min < L_flip < L_stop <= L_max, L_init is
            out of range, |L_min| >= L_stop, max_attempts or dead_time is invalid, or use_L_clip
            is True without a positive L_clip.
    """
    # L_flip must be strictly above L_min: L is clamped to >= L_min and the flip test is the
    # strict L < L_flip, so L_flip == L_min would never flip.
    if not L_min < L_flip < L_stop <= L_max:
        raise ValueError(
            f"{label}: needs L_min < L_flip < L_stop <= L_max, got "
            f"{L_min}, {L_flip}, {L_stop}, {L_max}."
        )
    if not (L_min <= L_init <= L_max and L_init < L_stop):
        raise ValueError(
            f"{label}: needs L_min <= L_init <= L_max and L_init < L_stop, got L_init={L_init}."
        )
    if abs(L_min) >= L_stop:
        # A flip maps L -> -L <= |L_min|; keeping that below L_stop forces at least one more
        # measurement after every flip, so the reset never ends on an unconfirmed x180. This
        # holds with use_L_clip too: L_clip bounds one update, not how far L can sink over
        # several.
        raise ValueError(f"{label}: needs |L_min| < L_stop, got L_min={L_min}, L_stop={L_stop}.")
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or max_attempts < 1:
        raise ValueError(f"{label}: max_attempts must be a strictly positive integer.")
    if use_L_clip and (L_clip is None or L_clip <= 0):
        raise ValueError(f"{label}: use_L_clip is True, so L_clip must be set and positive.")
    # dead_time goes to wait() in clock cycles, which needs an int. A whole-number float (e.g.
    # 400.0 from JSON) is cast; a fractional one is rejected rather than silently truncated.
    if isinstance(dead_time, float) and dead_time.is_integer():
        dead_time = int(dead_time)
    if (
        not isinstance(dead_time, int)
        or isinstance(dead_time, bool)
        or dead_time < 16
        or dead_time % 4 != 0
    ):
        raise ValueError(
            f"{label}: dead_time must be a whole number of ns, a multiple of 4 and at least 16, "
            f"got {dead_time!r}."
        )
    return dead_time


def hmm_reset_constants(
    *,
    mu_g: Optional[float],
    mu_e: Optional[float],
    sigma: Optional[float],
    L_min: float,
    L_max: float,
    L_clip: Optional[float],
    use_L_clip: bool,
    L_init: float,
    L_flip: float,
    L_stop: float,
    max_attempts: int,
    dead_time: Union[int, float],
    label: str = "HMM active reset",
) -> dict:
    """Validate the HMM active-reset parameters and convert them to QUA units.

    The blob parameters come from the readout pulse; the others from the ``HmmResetMacro``
    (or the arguments of :meth:`BaseTransmon.reset_qubit_active_hmm`).

    Args:
        mu_g (float): Centre of the g blob on I, raw demodulation units (same units as `threshold`).
        mu_e (float): Centre of the e blob on I, raw demodulation units.
        sigma (float): Common width of both blobs on I, raw demodulation units.
        L_min (float): Lower clamp of L, i.e. the strongest belief in e [nats]. It must satisfy
            |L_min| < L_stop, so a flip (L -> -L) never ends the reset on its own and the result
            is always confirmed by a measurement.
        L_max (float): The strongest belief in g the model can reach [nats], from calibration.
            Used only to check L_init and L_stop against it; L is not clamped to it in the loop.
        L_clip (float, optional): Clip of |llr| of a single measurement [nats], e.g. the log-odds of
            the thermal population ln(p_eg / p_ge). Applied only when use_L_clip is True.
        use_L_clip (bool): Apply L_clip (double clamp).
        L_init (float): L at the start of the reset [nats], in [L_min, L_max] and below L_stop.
        L_flip (float): Play x180 and negate L when L drops below this value [nats].
        L_stop (float): The reset ends once L reaches this value [nats].
        max_attempts (int): Maximum number of measurements of one reset, a positive integer.
        dead_time (int): Wait between the end of every measurement and the pi-pulse slot [ns]
            (the resonator ring-down), a multiple of 4 and at least 16. A float with a
            whole-number value (e.g. 400.0) is accepted and cast to int. Measurements start
            t_readout + dead_time + t_pi apart, and the parameters must be calibrated at that
            interval.
        label (str): Prefix of error messages.

    Returns:
        dict with keys g_above_e (bool), I_mid, L_min, L_init, L_flip, L_stop (L values divided
        by |llr_slope|), dI_bound, I_lo and I_hi (the I clamp, see below) and dead_time_cycles
        (int), the wait after every measurement in 4 ns clock cycles.

        I is clamped to [I_lo, I_hi] = I_mid +- dI_bound before every update. With use_L_clip,
        dI_bound is L_clip in QUA units (the double clamp). Without it, dI_bound is the largest
        value for which no QUA fixed in the update can wrap around, a guard that leaves the
        filter unchanged in practice.

    Warns:
        UserWarning: If a blob reaches outside I_mid +- (that largest value) within 5 sigma, so
            the overflow guard may clip real measurements and affect the reset.

    Raises:
        ValueError: If mu_g, mu_e or sigma is unset, the blobs coincide, the bounds are not
            ordered as L_min < L_flip < L_stop <= L_max, L_init is out of range, |L_min| >= L_stop,
            max_attempts or dead_time is invalid, a value does not fit in a QUA fixed (range or
            resolution), or L_clip is too large to guard against a fixed-point wrap.
    """
    if mu_g is None or mu_e is None or sigma is None:  # written out so mypy narrows the types
        unset = [n for n, v in (("mu_g", mu_g), ("mu_e", mu_e), ("sigma", sigma)) if v is None]
        raise ValueError(
            f"{label}: {', '.join(unset)} not set on the readout pulse. Calibrate mu_g, mu_e and "
            "sigma before using the HMM active reset."
        )
    if sigma <= 0 or mu_g == mu_e:
        raise ValueError(f"{label}: needs sigma > 0 and mu_g != mu_e.")
    dead_time = validate_hmm_reset_parameters(
        L_min=L_min,
        L_max=L_max,
        L_clip=L_clip,
        use_L_clip=use_L_clip,
        L_init=L_init,
        L_flip=L_flip,
        L_stop=L_stop,
        max_attempts=max_attempts,
        dead_time=dead_time,
        label=label,
    )

    scale = abs(mu_g - mu_e) / sigma**2  # |llr_slope| [nats / raw]
    constants = {
        "g_above_e": mu_g > mu_e,
        "I_mid": (mu_g + mu_e) / 2,
        "L_min": L_min / scale,
        "L_init": L_init / scale,
        "L_flip": L_flip / scale,
        "L_stop": L_stop / scale,
    }
    if use_L_clip and L_clip is not None:
        constants["dI_bound"] = L_clip / scale
    for key, value in constants.items():
        if isinstance(value, float) and not -_FIXED_MAX <= value < _FIXED_MAX:
            raise ValueError(
                f"{label}: {key}={value:.4g} in QUA units does not fit in a QUA fixed "
                "[-8, 8). Check that mu_g, mu_e and sigma are in raw demodulation units."
            )
        # Resolution check, done in Python at program creation. I_mid is skipped: it is
        # compared with I on the same raw scale, and 0 is a legitimate value.
        if key != "I_mid" and isinstance(value, float) and value != 0 and abs(value) < _FIXED_MIN:
            raise ValueError(
                f"{label}: {key}={value:.4g} in QUA units is below {_FIXED_MIN:.2g} and would "
                "be rounded by more than 1 % in a QUA fixed. Check mu_g, mu_e and sigma."
            )

    # Overflow guard. QUA fixed wraps around outside [-8, 8) instead of saturating, and a wrap of
    # L would flip its sign and play a spurious x180. Before every update L is in
    # [L_min, L_stop): it starts at L_init < L_stop, the loop ends once L >= L_stop, and a flip
    # gives -L <= |L_min| < L_stop. So with |dI| <= dI_safe, L + dI stays inside the fixed range,
    # and so do the clamp bounds I_mid +- dI_safe.
    I_mid = constants["I_mid"]
    dI_safe = (
        _FIXED_MAX - max(abs(constants["L_min"]), constants["L_stop"], abs(I_mid)) - _FIXED_MARGIN
    )
    if dI_safe <= 0:
        raise ValueError(
            f"{label}: L_min, L_stop or I_mid in QUA units is too close to the QUA fixed range "
            "[-8, 8) to update L safely. Check mu_g, mu_e and sigma."
        )
    if "dI_bound" in constants:
        if constants["dI_bound"] > dI_safe:
            raise ValueError(
                f"{label}: L_clip={L_clip} is {constants['dI_bound']:.4g} in QUA units, above "
                f"{dI_safe:.4g}, so the update could wrap around in a QUA fixed. Lower L_clip."
            )
    else:
        constants["dI_bound"] = dI_safe
    constants["I_lo"] = I_mid - constants["dI_bound"]
    constants["I_hi"] = I_mid + constants["dI_bound"]
    for name, mu in (("mu_g", mu_g), ("mu_e", mu_e)):
        if abs(mu - I_mid) + _BLOB_SIGMAS * sigma > dI_safe:
            warnings.warn(
                f"{label}: {name} +- {_BLOB_SIGMAS} sigma reaches outside "
                f"[{I_mid - dI_safe:.4g}, {I_mid + dI_safe:.4g}], the I range the HMM reset keeps "
                "to avoid a QUA fixed overflow. Measurements outside it are clipped, which may "
                "affect the reset. Check that mu_g, mu_e and sigma are in raw demodulation units.",
                stacklevel=3,
            )

    constants["dead_time_cycles"] = dead_time // 4
    return constants


def update_hmm_belief(L, I, dI, constants: dict):
    """L = max(L + dI, L_min), with dI = +-(clamp(I, I_lo, I_hi) - I_mid) so a g-like I raises L.

    The I clamp is the L_clip double clamp with use_L_clip, and otherwise the overflow guard
    (see :func:`hmm_reset_constants`). I itself is not modified. There is no upper clamp on L:
    L >= L_stop ends the reset, so it would never change the result.

    All arguments are QUA fixed variables except `constants`, from
    :func:`hmm_reset_constants`.
    """
    I_lo, I_hi, I_mid = constants["I_lo"], constants["I_hi"], constants["I_mid"]
    I_clamped = Util.cond(I > I_hi, I_hi, Util.cond(I < I_lo, I_lo, I))
    if constants["g_above_e"]:
        assign(dI, I_clamped - I_mid)
    else:
        assign(dI, I_mid - I_clamped)
    assign(L, L + dI)
    assign(L, Util.cond(L < constants["L_min"], constants["L_min"], L))
