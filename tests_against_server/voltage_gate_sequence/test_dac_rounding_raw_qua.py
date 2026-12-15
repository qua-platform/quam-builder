"""PRD-2941, hardware-only view: no VoltageSequence, no GateSet, no software rounding.

A plain QUA program plays a constant baseband pulse scaled with ``amp(+a)`` and ``amp(-a)``
on one LF-FEM port. Whatever differs from the ideal ``WF_SAMPLE * a`` is introduced by the
output path itself (amp scaling -> requantization -> DAC), not by quam-builder.

Three questions, one test each:

a) ``test_simulator_exposes_dac_quantization``: does the simulator show requantization at all?
   (skips if the samples are returned as ideal floats, in which case b/c cannot be tested here)
b) ``test_negation_is_bit_exact``: is r(-x) == -r(x)?                      (PRD acceptance 1)
c) ``test_mean_requantization_error_is_zero``: is the mean error ~0 LSB?   (PRD acceptance 4)

Expected with truncation: (a) passes, (b) and (c) fail (mean error ~ -1/2 LSB).
Expected with symmetric round-to-nearest: all three pass.
"""

import numpy as np
import pytest
from qm import SimulationConfig, qua

SAMPLES_PER_NS = 2  # LF-FEM, upsampling_mode="pulse"
PLAY_NS = 100
WF_SAMPLE = 0.25
LSB = 2**-16  # 1 LSB in volts for LF-FEM direct mode (+-0.5 V, 16 bit)
MARGIN = 20  # samples trimmed on each side of a plateau
N_AMPS = 64
MEAN_ERR_TOL_LSB = 0.15  # ~6 sigma of the statistical spread of the mean for N_AMPS=64

_rng = np.random.default_rng(1234)
AMPS = np.round(0.1 + 1.8 * _rng.random(N_AMPS), 6)  # |amp * WF_SAMPLE| < 0.5 V
IDEAL = WF_SAMPLE * AMPS


def _config():
    return {
        "version": 1,
        "controllers": {
            "con1": {
                "type": "opx1000",
                "fems": {
                    5: {
                        "type": "LF",
                        "analog_outputs": {
                            1: {
                                "offset": 0.0,
                                "sampling_rate": 1e9,
                                "output_mode": "direct",
                                "upsampling_mode": "pulse",
                            }
                        },
                    }
                },
            }
        },
        "elements": {
            "el": {
                "singleInput": {"port": ("con1", 5, 1)},
                "operations": {"pulse": "pulse"},
            }
        },
        "pulses": {
            "pulse": {
                "operation": "control",
                "length": PLAY_NS,
                "waveforms": {"single": "wf"},
            }
        },
        "waveforms": {"wf": {"type": "constant", "sample": WF_SAMPLE}},
    }


@pytest.fixture(scope="module")
def plateaus(qmm_saas):
    """Simulate once; return the DAC plateau level of every amp(+a) and amp(-a) play."""
    with qua.program() as prog:
        for a in AMPS:
            qua.play("pulse" * qua.amp(float(a)), "el")
            qua.play("pulse" * qua.amp(float(-a)), "el")

    duration_ns = 2 * N_AMPS * PLAY_NS + 400
    job = qmm_saas.simulate(_config(), prog, SimulationConfig(duration=duration_ns // 4))
    job.wait_until("Done")
    sample = np.asarray(job.get_simulated_samples().con1.analog["5-1"])

    t0 = int(np.flatnonzero(sample != 0)[0])
    seg_len = PLAY_NS * SAMPLES_PER_NS
    plus, minus = [], []
    for k in range(2 * N_AMPS):
        seg = sample[t0 + k * seg_len + MARGIN : t0 + (k + 1) * seg_len - MARGIN]
        assert np.ptp(seg) == 0, f"play {k}: plateau is not constant ({np.unique(seg)})"
        (plus if k % 2 == 0 else minus).append(seg[0])
    return np.array(plus), np.array(minus)


def _residual_or_skip(plateaus):
    """Sign-normalised requantization error; skips when the simulator returns ideal samples,
    because b) and c) would then pass vacuously."""
    plus, minus = plateaus
    residual = np.concatenate([plus - IDEAL, minus + IDEAL])
    if np.allclose(residual, 0.0, atol=1e-9):
        pytest.skip(
            "Simulator returns ideal (unquantized) samples: DAC rounding is not observable here."
        )
    return residual


def test_simulator_exposes_dac_quantization(plateaus):
    residual = _residual_or_skip(plateaus)
    assert (
        np.max(np.abs(residual)) <= 1.01 * LSB
    ), f"requantization error up to {np.max(np.abs(residual)) / LSB:.2f} LSB (expected <= 1 LSB)"


def test_negation_is_bit_exact(plateaus):
    _residual_or_skip(plateaus)
    plus, minus = plateaus
    bad = plus != -minus
    assert not bad.any(), (
        f"r(-x) != -r(x) for {bad.sum()}/{len(AMPS)} amplitudes; "
        f"max |r(x)+r(-x)| = {np.max(np.abs(plus + minus)) / LSB:.2f} LSB"
    )


def test_mean_requantization_error_is_zero(plateaus):
    residual = _residual_or_skip(plateaus)
    mean_lsb = residual.mean() / LSB
    assert (
        abs(mean_lsb) < MEAN_ERR_TOL_LSB
    ), f"mean requantization error = {mean_lsb:+.3f} LSB (truncation gives about -0.5 LSB)"
