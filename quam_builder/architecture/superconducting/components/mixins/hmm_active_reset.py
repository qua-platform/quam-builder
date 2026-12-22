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
"""

from typing import Optional

from qm.qua import Util, assign
from quam.core import quam_dataclass

__all__ = ["HMMActiveResetMixin"]

_FIXED_MAX = 8.0  # QUA fixed is a 4.28 number in [-8, 8)
_FIXED_LSB = 2.0**-28  # resolution of a QUA fixed
# A nonzero threshold smaller than this (100 LSB) is rounded by more than 1 % in QUA.
_FIXED_MIN = 100 * _FIXED_LSB


@quam_dataclass
class HMMActiveResetMixin:
    """Parameters of the HMM active reset, carried by the readout pulse used for it.

    Combine it with a readout pulse class (mixin first), e.g.
    ``class SquareResetReadoutPulse(HMMActiveResetMixin, SquareReadoutPulse)``. The reset itself is
    :meth:`BaseTransmon.reset_qubit_active_hmm`.

    Args:
        mu_g (float): Centre of the g blob on I, raw demodulation units (same units as `threshold`).
        mu_e (float): Centre of the e blob on I, raw demodulation units.
        sigma (float): Common width of both blobs on I, raw demodulation units.
        L_min (float): Lower clamp of L, i.e. the strongest belief in e [nats]. Without
            use_L_clip it must satisfy |L_min| < L_stop, so a flip (L -> -L) never ends the
            reset on its own and the result is always confirmed by a measurement. Default is -4.
        L_max (float): Upper clamp of L, i.e. the strongest belief in g [nats]. Default is 7.5.
        L_clip (float, optional): Clip of |llr| of a single measurement [nats], e.g. the log-odds of
            the thermal population ln(p_eg / p_ge). It limits an over-confident reset; it is applied
            only when use_L_clip is True. Default is None.
        use_L_clip (bool): Apply L_clip (double clamp). False (default) uses the single clamp even
            when L_clip is set.
        L_init (float): L at the start of the reset [nats], in [L_min, L_max] and below
            L_stop. Default is 0.
        L_flip (float): Play x180 and negate L when L drops below this value [nats]. Default is -2.
        L_stop (float): The reset ends once L reaches this value [nats]. Default is 4.5.
        max_steps (int): Maximum number of measurements of one reset, a positive integer.
            Default is 10.
        dead_time (int): Wait after every measurement [ns], a multiple of 4. It must match the
            spacing the HMM parameters were calibrated at. Default is 400.
    """

    mu_g: Optional[float] = None
    mu_e: Optional[float] = None
    sigma: Optional[float] = None
    L_min: float = -4.0
    L_max: float = 7.5
    L_clip: Optional[float] = None
    use_L_clip: bool = False
    L_init: float = 0.0
    L_flip: float = -2.0
    L_stop: float = 4.5
    max_steps: int = 10
    dead_time: int = 400

    def _hmm_label(self) -> str:
        """Pulse name for error messages, also when the pulse is not attached to a channel."""
        # getattr: the mixin has no name itself; the pulse class it is combined with does.
        return getattr(self, "name", type(self).__name__)

    def hmm_reset_constants(self) -> dict:
        """Constants of the filter in QUA units (L divided by |llr_slope|), computed in Python.

        Returns:
            dict with keys g_above_e (bool), I_mid, L_min, L_max, L_init, L_flip, L_stop and
            dI_clip (None unless use_L_clip).

        Raises:
            ValueError: If mu_g, mu_e or sigma is unset, the blobs coincide, the bounds are not
                ordered, L_init is out of range, |L_min| >= L_stop without use_L_clip, max_steps
                or dead_time is invalid, or a value does not fit in a QUA fixed (range or
                resolution).
        """
        label = self._hmm_label()
        if self.mu_g is None or self.mu_e is None or self.sigma is None:
            raise ValueError(
                f"{label}: mu_g, mu_e and sigma must be set to use the HMM active reset."
            )
        if self.sigma <= 0 or self.mu_g == self.mu_e:
            raise ValueError(f"{label}: needs sigma > 0 and mu_g != mu_e.")
        if not self.L_min <= self.L_flip < self.L_stop <= self.L_max:
            raise ValueError(
                f"{label}: needs L_min <= L_flip < L_stop <= L_max, got "
                f"{self.L_min}, {self.L_flip}, {self.L_stop}, {self.L_max}."
            )
        if not (self.L_min <= self.L_init <= self.L_max and self.L_init < self.L_stop):
            raise ValueError(
                f"{label}: needs L_min <= L_init <= L_max and L_init < L_stop, got "
                f"L_init={self.L_init}."
            )
        if not self.use_L_clip and abs(self.L_min) >= self.L_stop:
            # A flip maps L -> -L <= |L_min|; keeping that below L_stop forces at least one more
            # measurement after every flip, so the reset never ends on an unconfirmed x180.
            raise ValueError(
                f"{label}: without use_L_clip, needs |L_min| < L_stop, got "
                f"L_min={self.L_min}, L_stop={self.L_stop}."
            )
        if (
            not isinstance(self.max_steps, int)
            or isinstance(self.max_steps, bool)
            or self.max_steps < 1
        ):
            raise ValueError(f"{label}: max_steps must be a strictly positive integer.")
        if self.use_L_clip and (self.L_clip is None or self.L_clip <= 0):
            raise ValueError(f"{label}: use_L_clip is True, so L_clip must be set and positive.")
        if self.dead_time < 16 or self.dead_time % 4 != 0:
            raise ValueError(f"{label}: dead_time must be a multiple of 4 and at least 16 ns.")

        scale = abs(self.mu_g - self.mu_e) / self.sigma**2  # |llr_slope| [nats / raw]
        constants = {
            "g_above_e": self.mu_g > self.mu_e,
            "I_mid": (self.mu_g + self.mu_e) / 2,
            "L_min": self.L_min / scale,
            "L_max": self.L_max / scale,
            "L_init": self.L_init / scale,
            "L_flip": self.L_flip / scale,
            "L_stop": self.L_stop / scale,
            "dI_clip": (
                self.L_clip / scale if self.use_L_clip and self.L_clip is not None else None
            ),
        }
        for key, value in constants.items():
            if isinstance(value, float) and not -_FIXED_MAX <= value < _FIXED_MAX:
                raise ValueError(
                    f"{label}: {key}={value:.4g} in QUA units does not fit in a QUA fixed "
                    "[-8, 8). Check that mu_g, mu_e and sigma are in raw demodulation units."
                )
            # Resolution check, done in Python at program creation. I_mid is skipped: it is
            # compared with I on the same raw scale, and 0 is a legitimate value.
            if (
                key != "I_mid"
                and isinstance(value, float)
                and value != 0
                and abs(value) < _FIXED_MIN
            ):
                raise ValueError(
                    f"{label}: {key}={value:.4g} in QUA units is below {_FIXED_MIN:.2g} and would "
                    "be rounded by more than 1 % in a QUA fixed. Check mu_g, mu_e and sigma."
                )
        return constants


def _clamp(var, lo: float, hi: float):
    """var = clamp(var, lo, hi), branch-free."""
    assign(var, Util.cond(var > hi, hi, Util.cond(var < lo, lo, var)))


def update_hmm_belief(L, I, dI, constants: dict):
    """L = clamp(L + clip(dI), L_min, L_max), with dI = +-(I - I_mid) so a g-like I raises L.

    All arguments are QUA fixed variables except `constants`, from
    :meth:`HMMActiveResetMixin.hmm_reset_constants`.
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
