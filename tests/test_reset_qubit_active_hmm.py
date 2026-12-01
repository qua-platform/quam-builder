import pytest
from qm.qua import program
from quam.components.channels import IQChannel
from quam.components.pulses import SquarePulse, SquareReadoutPulse

from quam_builder.architecture.superconducting.components.pulses import (
    DrachmaResetReadoutPulse,
    SquareResetReadoutPulse,
)
from quam_builder.architecture.superconducting.components.readout_resonator import (
    ReadoutResonatorIQ,
)
from quam_builder.architecture.superconducting.qubit.fixed_frequency_transmon import (
    FixedFrequencyTransmon,
)


def _transmon(readout_pulse) -> FixedFrequencyTransmon:
    transmon = FixedFrequencyTransmon(id=1)
    transmon.xy = IQChannel(
        opx_output_I="{wiring_path}/opx_output_I",
        opx_output_Q="{wiring_path}/opx_output_Q",
        frequency_converter_up="{wiring_path}/frequency_converter_up",
        intermediate_frequency=-200e6,
    )
    transmon.resonator = ReadoutResonatorIQ(
        opx_input_I="",
        opx_input_Q="",
        opx_output_I="",
        opx_output_Q="",
        frequency_converter_up="",
    )
    transmon.xy.operations["x180"] = SquarePulse(amplitude=0.1, length=40)
    transmon.resonator.operations["readout"] = readout_pulse
    return transmon


def _hmm_pulse(**kwargs) -> SquareResetReadoutPulse:
    params = dict(length=2000, amplitude=0.01, threshold=0.0, mu_g=-0.002, mu_e=0.002, sigma=0.001)
    params.update(kwargs)
    return SquareResetReadoutPulse(**params)


def test_defaults():
    pulse = SquareResetReadoutPulse(length=2000, amplitude=0.01)
    assert (pulse.L_min, pulse.L_max, pulse.L_flip, pulse.L_stop) == (-7.5, 7.5, -2.0, 4.5)
    assert pulse.L_clip is None and pulse.mu_g is None and pulse.use_L_clip is False
    assert pulse.max_steps == 10


def test_drachma_reset_pulse_is_drachma():
    from quam_builder.common.pulses import DrachmaReadoutPulse

    assert issubclass(DrachmaResetReadoutPulse, DrachmaReadoutPulse)


def test_constants_mu_e_above_mu_g():
    """mu_e > mu_g: the update is I_mid - I and the bounds are divided by |slope|."""
    c = _hmm_pulse().hmm_reset_constants()
    scale = 0.004 / 0.001**2
    assert c["g_above_e"] is False
    assert c["I_mid"] == pytest.approx(0.0)
    assert c["L_max"] == pytest.approx(7.5 / scale)
    assert c["L_flip"] == pytest.approx(-2.0 / scale)
    assert c["dI_clip"] is None


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(mu_g=None),
        dict(sigma=0.0),
        dict(L_flip=5.0),
        dict(dead_time=10),
        dict(use_L_clip=True),
        dict(use_L_clip=True, L_clip=-1.0),
    ],
)
def test_constants_reject_invalid(kwargs):
    with pytest.raises(ValueError):
        _hmm_pulse(**kwargs).hmm_reset_constants()


def test_constants_reject_volts_scale():
    """Values far outside the raw-unit scale do not fit in a QUA fixed."""
    with pytest.raises(ValueError, match="fixed"):
        _hmm_pulse(mu_g=0.0, mu_e=1e-3, sigma=1e-1).hmm_reset_constants()


def test_reset_dispatches_active_hmm():
    transmon = _transmon(_hmm_pulse(L_clip=3.0, use_L_clip=True))
    with program():
        transmon.reset("active_hmm", max_steps=5)


def test_reset_active_hmm_rejects_plain_readout_pulse():
    transmon = _transmon(SquareReadoutPulse(length=2000, amplitude=0.01, threshold=0.0))
    with pytest.raises(TypeError, match="HMMActiveResetMixin"):
        with program():
            transmon.reset_qubit_active_hmm()


def test_serialisation_roundtrip():
    pulse = _hmm_pulse(L_clip=3.0, max_steps=30)
    transmon = _transmon(pulse)
    d = transmon.resonator.operations["readout"].to_dict()
    assert d["L_clip"] == 3.0 and d["max_steps"] == 30 and d["mu_e"] == 0.002


def test_reset_macro_active_hmm_forwards_pulse_names(monkeypatch):
    """active_hmm calls reset_qubit_active_hmm with the pulse names and no step override."""
    from quam_builder.architecture.superconducting.custom_gates.single_qubit_gates import (
        ResetMacro,
    )

    transmon = _transmon(_hmm_pulse())
    received = {}
    monkeypatch.setattr(
        FixedFrequencyTransmon,
        "reset_qubit_active_hmm",
        lambda self, *args, **kwargs: received.update(kwargs),
    )
    reset = ResetMacro(reset_type="active_hmm", pi_pulse="x180", readout_pulse="readout")
    transmon.macros["reset_hmm"] = reset
    reset.apply()
    assert received == {"pi_pulse_name": "x180", "readout_pulse_name": "readout"}


def test_reset_macro_active_hmm_inferred_duration():
    """Worst case: (x180 + readout + dead_time) * max_steps of the readout pulse."""
    from quam_builder.architecture.superconducting.custom_gates.single_qubit_gates import (
        ResetMacro,
    )

    transmon = _transmon(_hmm_pulse(max_steps=10, dead_time=400))
    reset = ResetMacro(reset_type="active_hmm", pi_pulse="x180", readout_pulse="readout")
    transmon.macros["reset_hmm"] = reset
    assert reset.inferred_duration == pytest.approx((40 + 2000 + 400) * 10 * 1e-9)


def test_reset_macro_active_hmm_duration_rejects_plain_pulse():
    from quam_builder.architecture.superconducting.custom_gates.single_qubit_gates import (
        ResetMacro,
    )

    transmon = _transmon(SquareReadoutPulse(length=2000, amplitude=0.01, threshold=0.0))
    reset = ResetMacro(reset_type="active_hmm", pi_pulse="x180", readout_pulse="readout")
    transmon.macros["reset_hmm"] = reset
    with pytest.raises(TypeError, match="HMMActiveResetMixin"):
        _ = reset.inferred_duration


def test_L_clip_used_only_with_flag():
    """L_clip is stored but ignored (single clamp) until use_L_clip is True."""
    scale = 0.004 / 0.001**2
    assert _hmm_pulse(L_clip=3.0).hmm_reset_constants()["dI_clip"] is None
    c = _hmm_pulse(L_clip=3.0, use_L_clip=True).hmm_reset_constants()
    assert c["dI_clip"] == pytest.approx(3.0 / scale)
