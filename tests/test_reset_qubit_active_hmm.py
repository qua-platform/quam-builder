import inspect
import typing
import warnings
from typing import Optional

import pytest
from qm import generate_qua_script
from qm.qua import program
from quam.components.channels import IQChannel
from quam.components.pulses import SquarePulse, SquareReadoutPulse

from quam_builder.architecture.superconducting.components.hmm_active_reset import (
    HMM_RESET_MACRO_NAME,
    HMM_RESET_TYPE,
    hmm_reset_constants,
)
from quam_builder.architecture.superconducting.components.readout_resonator import (
    ReadoutResonatorIQ,
)
from quam_builder.architecture.superconducting.custom_gates.single_qubit_gates import (
    HMM_RESET_FIELDS,
    HmmResetMacro,
    ResetMacro,
)
from quam_builder.architecture.superconducting.qubit.fixed_frequency_transmon import (
    FixedFrequencyTransmon,
)
from quam_builder.common.pulses import DrachmaReadoutPulse

# The L parameters, dead_time and max_attempts, with the defaults of HmmResetMacro.
_FILTER = dict(
    L_min=-4.0,
    L_max=7.5,
    L_clip=None,
    use_L_clip=False,
    L_init=0.0,
    L_flip=-2.0,
    L_stop=4.5,
    max_attempts=5,
    dead_time=400,
)
_BLOBS = dict(mu_g=-0.002, mu_e=0.002, sigma=0.001)
_SCALE = 0.004 / 0.001**2  # |mu_g - mu_e| / sigma**2


def _drachma(**kwargs) -> DrachmaReadoutPulse:
    params = dict(
        length=2000,
        amplitude=0.1,
        kappa_ground_hz=5e6,
        kappa_excited_hz=5e6,
        detuning_ground_hz=1e6,
        detuning_excited_hz=-1e6,
        threshold=0.0,
        **_BLOBS,
    )
    params.update(kwargs)
    return DrachmaReadoutPulse(**params)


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


def _constants(**kwargs) -> dict:
    params = {**_BLOBS, **_FILTER}
    params.update(kwargs)
    return hmm_reset_constants(**params)


def test_drachma_blob_defaults_and_serialisation():
    assert (
        DrachmaReadoutPulse(
            length=2000,
            amplitude=0.1,
            kappa_ground_hz=5e6,
            kappa_excited_hz=5e6,
            detuning_ground_hz=1e6,
            detuning_excited_hz=-1e6,
        ).mu_g
        is None
    )
    d = _transmon(_drachma()).resonator.operations["readout"].to_dict()
    assert (d["mu_g"], d["mu_e"], d["sigma"]) == (-0.002, 0.002, 0.001)


def test_macro_and_qubit_method_defaults_match():
    """The macro fields and reset_qubit_active_hmm share their defaults."""
    signature = inspect.signature(FixedFrequencyTransmon.reset_qubit_active_hmm).parameters
    macro = HmmResetMacro()
    for name in _FILTER:
        assert getattr(macro, name) == signature[name].default, name


def test_constants_mu_e_above_mu_g():
    """mu_e > mu_g: the update is I_mid - I and the bounds are divided by |slope|."""
    c = _constants()
    assert c["g_above_e"] is False
    assert c["I_mid"] == pytest.approx(0.0)
    assert c["L_flip"] == pytest.approx(-2.0 / _SCALE)
    assert "L_max" not in c  # validation only: L is never clamped to it in QUA


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(mu_g=None),
        dict(sigma=0.0),
        dict(L_flip=5.0),
        dict(L_flip=-4.0),  # == L_min: the strict L < L_flip could never fire
        dict(L_min=-5.0),  # |L_min| >= L_stop: a flip could end the reset unconfirmed
        dict(L_min=-5.0, use_L_clip=True, L_clip=1.0),  # same with the clip on
        dict(dead_time=10),
        dict(dead_time=400.5),  # fractional ns: rejected, not truncated
        dict(dead_time=True),
        dict(max_attempts=0),
        dict(use_L_clip=True),
        dict(use_L_clip=True, L_clip=-1.0),
    ],
)
def test_constants_reject_invalid(kwargs):
    with pytest.raises(ValueError):
        _constants(**kwargs)


def test_constants_reject_volts_scale():
    """Values far outside the raw-unit scale do not fit in a QUA fixed."""
    with pytest.raises(ValueError, match="fixed"):
        _constants(mu_g=0.0, mu_e=1e-3, sigma=1e-1)


def test_constants_dead_time_cycles():
    """dead_time is returned in clock cycles; a whole-number float is cast to int."""
    assert _constants()["dead_time_cycles"] == 100
    cycles = _constants(dead_time=400.0)["dead_time_cycles"]
    assert cycles == 100 and isinstance(cycles, int)


def test_L_clip_used_only_with_flag():
    """Without use_L_clip the I clamp is the overflow guard; with it, L_clip in QUA units."""
    # Overflow guard: 8 - max(|L_min|, L_stop, |I_mid|) in QUA units, minus the margin.
    guard = _constants(L_clip=3.0)
    assert guard["dI_bound"] == pytest.approx(8.0 - 4.5 / _SCALE, abs=1e-4)
    clipped = _constants(L_clip=3.0, use_L_clip=True)
    assert clipped["dI_bound"] == pytest.approx(3.0 / _SCALE)
    for c in (guard, clipped):
        assert c["I_lo"] == pytest.approx(c["I_mid"] - c["dI_bound"])
        assert c["I_hi"] == pytest.approx(c["I_mid"] + c["dI_bound"])


def test_constants_reject_L_clip_above_overflow_guard():
    """An L_clip too large to keep L + dI inside the QUA fixed range is rejected."""
    with pytest.raises(ValueError, match="wrap"):
        _constants(L_clip=7.9999 * _SCALE, use_L_clip=True)


def test_constants_no_warning_for_raw_blobs():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _constants()


def test_constants_warn_when_blobs_reach_the_overflow_guard():
    """Blobs within 5 sigma of the guarded I range warn that clipping may affect the reset."""
    # scale = 6 / 2**2 = 1.5, so L_stop = 3 in QUA units and the guard is about I_mid +- 5,
    # while mu +- 5 sigma reaches 3 + 10 = 13.
    with pytest.warns(UserWarning, match="mu_g"):
        _constants(mu_g=-3.0, mu_e=3.0, sigma=2.0)


def _hmm_reset_script(blobs: Optional[dict] = None, **kwargs) -> str:
    transmon = _transmon(_drachma(**(blobs or {})))
    with program() as prog:
        transmon.reset_qubit_active_hmm(**kwargs)
    return generate_qua_script(prog)


@pytest.mark.parametrize("use_L_clip", [False, True])
def test_reset_qua_clamps_I_and_only_lower_bounds_L(use_L_clip):
    """Per step: the I clamp (2 conds), the L_min floor (1) and the flip negation (1)."""
    script = _hmm_reset_script(L_clip=3.0, use_L_clip=use_L_clip)
    assert script.count("Util.cond(") == 4
    # No upper clamp on L: L >= L_stop ends the loop.
    assert f"{7.5 / _SCALE}" not in script


@pytest.mark.parametrize("use_L_clip", [False, True])
@pytest.mark.parametrize("g_above_e", [False, True])
def test_reset_qua_loop(g_above_e, use_L_clip):
    """The generated QUA, line by line: sign of the update, I clamp, L_min floor, flip and stop.

    I_mid is nonzero, so the sign branch is visible in the dI line. The variables are numbered
    in declaration order: v1=I, v2=Q, v3=dI, v4=L, v5=flip, v6=steps.
    """
    # |mu_g - mu_e| / sigma**2 = _SCALE either way; I_mid = 0.001.
    blobs = dict(mu_g=0.003, mu_e=-0.001) if g_above_e else dict(mu_g=-0.001, mu_e=0.003)
    c = _constants(**blobs, L_clip=3.0, use_L_clip=use_L_clip)
    assert c["g_above_e"] is g_above_e and c["I_mid"] == pytest.approx(0.001)
    dI_bound = 3.0 / _SCALE if use_L_clip else 8.0 - 4.5 / _SCALE - 2.0**-16
    assert c["I_hi"] == pytest.approx(0.001 + dI_bound)
    assert c["I_lo"] == pytest.approx(0.001 - dI_bound)

    script = _hmm_reset_script(blobs, L_clip=3.0, use_L_clip=use_L_clip)
    lines = [line.strip() for line in script.splitlines()]

    I_mid, I_lo, I_hi = c["I_mid"], c["I_lo"], c["I_hi"]
    I_clamped = f"Util.cond((v1>{I_hi}),{I_hi},Util.cond((v1<{I_lo}),{I_lo},v1))"
    # A g-like I must raise L: +(I - I_mid) when mu_g > mu_e, -(I - I_mid) otherwise.
    dI = f"({I_clamped}-{I_mid})" if g_above_e else f"({I_mid}-{I_clamped})"
    L_min, L_flip, L_stop = c["L_min"], c["L_flip"], c["L_stop"]
    expected = [
        f"with while_(((v4<{L_stop})&(v6<{_FILTER['max_attempts']}))):",  # stop at L_stop or max_attempts
        f"wait({c['dead_time_cycles']}, 'q1.resonator')",
        f"assign(v3, {dI})",
        "assign(v4, (v4+v3))",
        f"assign(v4, Util.cond((v4<{L_min}),{L_min},v4))",  # L_min floor, no upper clamp
        f"assign(v5, (v4<{L_flip}))",
        "play('x180', 'q1.xy', condition=v5)",
        "assign(v4, Util.cond(v5,(0.0-v4),v4))",  # negate L after a flip
        "assign(v6, (v6+1))",
    ]
    positions = [lines.index(line) for line in expected]  # ValueError names a missing line
    assert positions == sorted(positions), "loop statements out of order"


def test_reset_dispatches_active_hmm():
    transmon = _transmon(_drachma())
    with program():
        transmon.reset("active_hmm", max_attempts=5, L_clip=3.0, use_L_clip=True)


def test_reset_active_hmm_rejects_pulse_without_blobs():
    """A pulse type without the blob fields says which pulse type has them."""
    transmon = _transmon(SquareReadoutPulse(length=2000, amplitude=0.01, threshold=0.0))
    with pytest.raises(ValueError, match="has no mu_g, mu_e, sigma.*only DrachmaReadoutPulse"):
        with program():
            transmon.reset_qubit_active_hmm()


def test_reset_active_hmm_rejects_unset_blobs():
    """A pulse with the blob fields but some left None says which ones to calibrate."""
    transmon = _transmon(_drachma(mu_g=None, sigma=None))
    with pytest.raises(ValueError, match="mu_g, sigma not set.*Calibrate"):
        with program():
            transmon.reset_qubit_active_hmm()


def test_reset_macro_active_hmm_forwards_parameters(monkeypatch):
    """active_hmm forwards the pulse names, max_attempts and every HMM field of the macro."""
    transmon = _transmon(_drachma())
    received = {}
    monkeypatch.setattr(
        FixedFrequencyTransmon,
        "reset_qubit_active_hmm",
        lambda self, *args, **kwargs: received.update(kwargs),
    )
    reset = HmmResetMacro(
        pi_pulse="x180",
        readout_pulse="readout",
        max_attempts=7,
        dead_time=200,
        L_clip=3.0,
        use_L_clip=True,
        L_stop=5.0,
    )
    transmon.macros["reset_hmm"] = reset
    reset.apply()
    assert received == {
        "pi_pulse_name": "x180",
        "readout_pulse_name": "readout",
        **_FILTER,
        "max_attempts": 7,
        "dead_time": 200,
        "L_clip": 3.0,
        "use_L_clip": True,
        "L_stop": 5.0,
    }


def test_reset_macro_active_hmm_compiles():
    transmon = _transmon(_drachma())
    reset = HmmResetMacro(pi_pulse="x180", readout_pulse="readout")
    transmon.macros["reset_hmm"] = reset
    with program():
        reset.apply()


def test_reset_macro_active_hmm_inferred_duration():
    """Worst case: (x180 + readout + dead_time) * max_attempts of the macro."""
    transmon = _transmon(_drachma())
    reset = HmmResetMacro(
        pi_pulse="x180",
        readout_pulse="readout",
        max_attempts=10,
        dead_time=400,
    )
    transmon.macros["reset_hmm"] = reset
    assert reset.inferred_duration == pytest.approx((40 + 2000 + 400) * 10 * 1e-9)


def test_reset_macro_hmm_fields_serialise():
    transmon = _transmon(_drachma())
    transmon.macros["reset_hmm"] = HmmResetMacro(L_clip=3.0, use_L_clip=True, max_attempts=30)
    d = transmon.macros["reset_hmm"].to_dict()
    assert d["L_clip"] == 3.0 and d["use_L_clip"] is True and d["max_attempts"] == 30


def test_reset_macro_saves_no_hmm_fields():
    """A plain ResetMacro is saved as in 0.10.0: the HMM fields live on HmmResetMacro only."""
    saved = ResetMacro(reset_type="active").to_dict()
    assert not set(HMM_RESET_FIELDS) - {"max_attempts"} & set(saved)
    hmm_saved = HmmResetMacro().to_dict()
    assert set(HMM_RESET_FIELDS) <= set(hmm_saved) and hmm_saved["reset_type"] == "active_hmm"


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(reset_type="active"),
        dict(dead_time=10),
        dict(L_flip=5.0),
        dict(L_min=-5.0),
        dict(use_L_clip=True),
        dict(max_attempts=0),
    ],
)
def test_hmm_reset_macro_validates_at_creation(kwargs):
    """An invalid HMM configuration fails when the macro is created, not when QUA is built."""
    with pytest.raises(ValueError):
        HmmResetMacro(**kwargs)


def _capture_reset_qubit_active_hmm(monkeypatch) -> dict:
    received: dict = {}
    monkeypatch.setattr(
        FixedFrequencyTransmon,
        "reset_qubit_active_hmm",
        lambda self, *args, **kwargs: received.update(kwargs),
    )
    return received


def test_qubit_reset_active_hmm_uses_the_reset_macro(monkeypatch):
    """qubit.reset("active_hmm") takes the HmmResetMacro parameters; kwargs override them."""
    transmon = _transmon(_drachma())
    transmon.macros[HMM_RESET_MACRO_NAME] = HmmResetMacro(dead_time=500, L_stop=5.0, max_attempts=7)
    received = _capture_reset_qubit_active_hmm(monkeypatch)
    messages: list = []
    transmon.reset("active_hmm", log_callable=messages.append, L_stop=4.8)
    assert received == {
        "pi_pulse_name": "x180",
        "readout_pulse_name": "readout",
        **_FILTER,
        "max_attempts": 7,
        "dead_time": 500,
        "L_stop": 4.8,
    }
    assert messages == []


def test_qubit_reset_active_hmm_without_macro_warns(monkeypatch):
    """Without an HmmResetMacro the method defaults are used, with a warning naming them."""
    transmon = _transmon(_drachma())
    transmon.macros["reset"] = ResetMacro(reset_type="active")
    received = _capture_reset_qubit_active_hmm(monkeypatch)
    messages: list = []
    transmon.reset("active_hmm", log_callable=messages.append, L_stop=4.8)
    assert received == {"L_stop": 4.8}
    assert len(messages) == 1 and "no HmmResetMacro" in messages[0]
    assert "dead_time" in messages[0] and "L_stop" not in messages[0]


def test_qubit_reset_active_hmm_without_macro_all_given_does_not_warn(monkeypatch):
    transmon = _transmon(_drachma())
    received = _capture_reset_qubit_active_hmm(monkeypatch)
    messages: list = []
    transmon.reset("active_hmm", log_callable=messages.append, **_FILTER)
    assert received == _FILTER and messages == []


def test_qubit_reset_active_hmm_with_macro_compiles():
    transmon = _transmon(_drachma())
    transmon.macros[HMM_RESET_MACRO_NAME] = HmmResetMacro()
    with program():
        transmon.reset("active_hmm")


def test_hmm_reset_type_matches_the_literals():
    """The Literal annotations spell the reset type out; they must match HMM_RESET_TYPE."""
    assert HMM_RESET_MACRO_NAME == f"reset_{HMM_RESET_TYPE}"
    reset_types = typing.get_args(
        inspect.signature(FixedFrequencyTransmon.reset).parameters["reset_type"].annotation
    )
    assert HMM_RESET_TYPE in reset_types
    macro_types = typing.get_args(typing.get_type_hints(HmmResetMacro)["reset_type"])
    assert macro_types == (HMM_RESET_TYPE,)
    assert HmmResetMacro().reset_type == HMM_RESET_TYPE


def test_qubit_reset_active_hmm_ignores_an_hmm_macro_under_reset(monkeypatch):
    """Only macros[HMM_RESET_MACRO_NAME] is read; an HmmResetMacro under "reset" is not."""
    transmon = _transmon(_drachma())
    transmon.macros["reset"] = HmmResetMacro(dead_time=500)
    received = _capture_reset_qubit_active_hmm(monkeypatch)
    messages: list = []
    transmon.reset(HMM_RESET_TYPE, log_callable=messages.append)
    assert received == {}
    assert len(messages) == 1 and HMM_RESET_MACRO_NAME in messages[0]
