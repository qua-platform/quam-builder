"""Real-time hidden-Markov-model (HMM) active reset: a clamped log-likelihood-ratio filter on the
readout I quadrature.

The belief L = ln P(g)/P(e) (positive favours g) is updated after every measurement with the
equal-sigma Gaussian log-likelihood ratio

    llr(I) = (mu_g - mu_e) / sigma**2 * (I - I_mid),    I_mid = (mu_g + mu_e) / 2
    L      = clamp(L + llr(I), L_min, L_max)

where llr is clipped to +-L_clip first (double clamp) when use_L_clip is True. The global clamp stands in for the
g <-> e transitions between measurements. When L < L_flip an x180 is played and L -> -L.

In QUA, L is held in units of |llr_slope| nats, so every update is only +-(I - I_mid) and needs no
multiplication. The sign is resolved at compile time: the update is (I - I_mid) when mu_g > mu_e
and (I_mid - I) when mu_e > mu_g, so a g-like measurement always increases L.

Where the parameters live: the blob statistics (mu_g, mu_e, sigma) belong to the readout pulse
(for now only :class:`DrachmaReadoutPulse` has them); the L parameters, dead_time and the step
limit max_attempts belong to the ``ResetMacro``.
"""

from typing import Optional, Union

from qm.qua import Util, assign

__all__ = ["hmm_reset_constants", "update_hmm_belief"]

_FIXED_MAX = 8.0  # QUA fixed is a 4.28 number in [-8, 8)
_FIXED_LSB = 2.0**-28  # resolution of a QUA fixed
# A nonzero threshold smaller than this (100 LSB) is rounded by more than 1 % in QUA.
_FIXED_MIN = 100 * _FIXED_LSB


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

    The blob parameters come from the readout pulse; the others from the ``ResetMacro``
    (or the arguments of :meth:`BaseTransmon.reset_qubit_active_hmm`).

    Args:
        mu_g (float): Centre of the g blob on I, raw demodulation units (same units as `threshold`).
        mu_e (float): Centre of the e blob on I, raw demodulation units.
        sigma (float): Common width of both blobs on I, raw demodulation units.
        L_min (float): Lower clamp of L, i.e. the strongest belief in e [nats]. It must satisfy
            |L_min| < L_stop, so a flip (L -> -L) never ends the reset on its own and the result
            is always confirmed by a measurement.
        L_max (float): Upper clamp of L, i.e. the strongest belief in g [nats].
        L_clip (float, optional): Clip of |llr| of a single measurement [nats], e.g. the log-odds of
            the thermal population ln(p_eg / p_ge). Applied only when use_L_clip is True.
        use_L_clip (bool): Apply L_clip (double clamp).
        L_init (float): L at the start of the reset [nats], in [L_min, L_max] and below L_stop.
        L_flip (float): Play x180 and negate L when L drops below this value [nats].
        L_stop (float): The reset ends once L reaches this value [nats].
        max_attempts (int): Maximum number of measurements of one reset, a positive integer.
        dead_time (int): Wait after every measurement [ns], a multiple of 4 and at least 16. A
            float with a whole-number value (e.g. 400.0) is accepted and cast to int. It must
            match the spacing the HMM parameters were calibrated at.
        label (str): Prefix of error messages.

    Returns:
        dict with keys g_above_e (bool), I_mid, L_min, L_max, L_init, L_flip, L_stop,
        dI_clip (None unless use_L_clip), with L values divided by |llr_slope|, and
        dead_time_cycles (int), the wait after every measurement in 4 ns clock cycles.

    Raises:
        ValueError: If mu_g, mu_e or sigma is unset, the blobs coincide, the bounds are not
            ordered as L_min < L_flip < L_stop <= L_max, L_init is out of range, |L_min| >= L_stop,
            max_attempts or dead_time is invalid, or a value does not fit in a QUA fixed (range
            or resolution).
    """
    if mu_g is None or mu_e is None or sigma is None:
        raise ValueError(
            f"{label}: mu_g, mu_e and sigma must be set on the readout pulse to use the HMM "
            "active reset."
        )
    if sigma <= 0 or mu_g == mu_e:
        raise ValueError(f"{label}: needs sigma > 0 and mu_g != mu_e.")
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
        # several. Since L_stop <= L_max, it also keeps the negated L within L_max.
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

    scale = abs(mu_g - mu_e) / sigma**2  # |llr_slope| [nats / raw]
    constants = {
        "g_above_e": mu_g > mu_e,
        "I_mid": (mu_g + mu_e) / 2,
        "L_min": L_min / scale,
        "L_max": L_max / scale,
        "L_init": L_init / scale,
        "L_flip": L_flip / scale,
        "L_stop": L_stop / scale,
        "dI_clip": L_clip / scale if use_L_clip and L_clip is not None else None,
    }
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
    constants["dead_time_cycles"] = dead_time // 4
    return constants


def _clamp(var, lo: float, hi: float):
    """var = clamp(var, lo, hi), branch-free."""
    assign(var, Util.cond(var > hi, hi, Util.cond(var < lo, lo, var)))


def update_hmm_belief(L, I, dI, constants: dict):
    """L = clamp(L + clip(dI), L_min, L_max), with dI = +-(I - I_mid) so a g-like I raises L.

    All arguments are QUA fixed variables except `constants`, from
    :func:`hmm_reset_constants`.
    """
    # NOTE (overflow): QUA fixed wraps around outside [-8, 8) instead of saturating. Only the
    # constants are range-checked in Python; the intermediate values below are not:
    #   - dI = +-(I - I_mid) is unbounded by the filter when use_L_clip is False,
    #   - L + dI is formed before the clamp, so |L_max| + |dI| must stay below 8.
    # With raw demodulation values (~1e-3) this cannot happen, but a wrap would flip the sign of
    # L and cause a spurious x180. If this is ever used with larger I scales, either clip dI
    # (use_L_clip) or clamp I before the update.
    if constants["g_above_e"]:
        assign(dI, I - constants["I_mid"])
    else:
        assign(dI, constants["I_mid"] - I)
    if constants["dI_clip"] is not None:
        _clamp(dI, -constants["dI_clip"], constants["dI_clip"])
    assign(L, L + dI)
    _clamp(L, constants["L_min"], constants["L_max"])
