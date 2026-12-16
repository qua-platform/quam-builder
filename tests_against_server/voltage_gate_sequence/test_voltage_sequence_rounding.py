"""VoltageSequence level quantization (library side, independent of the hardware DAC).

``round_amplitude`` floors Python voltages to a 2**-16 grid, so r(-x) != -r(x) before the
program ever reaches the device (the observed plateaus match ``floor(x * 2**16) / 2**16``
exactly).

These tests use the QM SaaS simulator (``qmm`` fixture), exact equality on the raw
simulated samples, and finally the thing we care about most: the compensation pulse must
cancel what was actually output.

Expected today (floor): the symmetry tests FAIL for voltages that are not on the grid.
"""

import numpy as np
import pytest
from qm import qua

from validation_utils import SAMPLES_PER_NS, simulate_program

# Deliberately "ugly" voltages so the DAC code has a non-zero fractional part.
VOLTAGES = [0.01234567, 0.03141593, 0.07071068, 0.1234567]
HOLD_NS = 200
MARGIN = 40  # samples trimmed from each plateau edge


def _zero_attenuation(machine):
    for channel in machine.gate_set.channels.values():
        channel.attenuation = 0.0


def _plateau(sample, start, n_ns=HOLD_NS):
    """Samples strictly inside a plateau of n_ns starting at index `start`."""
    return np.asarray(sample[start + MARGIN : start + n_ns * SAMPLES_PER_NS - MARGIN])


def _first_nonzero(sample):
    return int(np.flatnonzero(np.asarray(sample) != 0)[0])


@pytest.mark.parametrize("voltage", VOLTAGES)
def test_plus_minus_channels_are_exact_negatives(qmm, machine, voltage):
    """ch1 steps to +V and ch2 steps to -V at the same time: the DAC samples must be
    exact negatives of each other (bit-exact, no tolerance)."""
    _zero_attenuation(machine)
    with qua.program() as program:
        seq = machine.gate_set.new_sequence()
        seq.step_to_voltages(voltages={"ch1": voltage, "ch2": -voltage}, duration=HOLD_NS)
        seq.step_to_voltages(voltages={"ch1": 0, "ch2": 0}, duration=16)

    _, samples = simulate_program(qmm, machine, program, simulation_duration=2000)
    ch1 = samples.con1.analog["5-6"]
    ch2 = samples.con1.analog["5-3"]

    p = _plateau(ch1, _first_nonzero(ch1))
    m = _plateau(ch2, _first_nonzero(ch2))
    assert np.array_equal(p, -m), (
        f"r(-x) != -r(x) for V={voltage}: "
        f"+ plateau={np.unique(p)}, - plateau={np.unique(m)}, "
        f"asymmetry={np.unique(p + m)}"
    )


@pytest.mark.parametrize("voltage", VOLTAGES)
def test_net_zero_pulse_integrates_to_zero(qmm, machine, voltage):
    """+V for HOLD_NS then -V for HOLD_NS is net-zero by construction, so the sum of
    the DAC samples must be exactly 0. Truncation leaves ~ -1/2 LSB * N_samples."""
    _zero_attenuation(machine)
    with qua.program() as program:
        seq = machine.gate_set.new_sequence()
        seq.step_to_voltages(voltages={"ch1": voltage, "ch2": voltage}, duration=HOLD_NS)
        seq.step_to_voltages(voltages={"ch1": -voltage, "ch2": -voltage}, duration=HOLD_NS)
        seq.step_to_voltages(voltages={"ch1": 0, "ch2": 0}, duration=16)

    _, samples = simulate_program(qmm, machine, program, simulation_duration=2000)

    for name, sample in samples.con1.analog.items():
        sample = np.asarray(sample)
        t0 = _first_nonzero(sample)
        pos = _plateau(sample, t0)
        neg = _plateau(sample, t0 + HOLD_NS * SAMPLES_PER_NS)
        assert np.array_equal(pos, -neg), (
            f"{name}: second half is not the exact negative of the first for V={voltage} "
            f"(+={np.unique(pos)}, -={np.unique(neg)})"
        )
        assert np.sum(sample) == pytest.approx(
            0.0, abs=1e-12
        ), f"{name}: net-zero pulse integrates to {np.sum(sample):.3e} (V*samples) for V={voltage}"


# Residual allowed after compensation, in V*ns. The compensation amplitude is quantised to
# 2**-10 V (INTEGRATED_VOLTAGE_BITSHIFT), so the best achievable residual is half a step times
# the compensation duration; COMP_SLACK_VNS covers the 2**-16 V level quantisation of the step.
COMP_AMP_STEP_V = 2**-10
COMP_SLACK_VNS = 0.01


@pytest.mark.parametrize("voltage", VOLTAGES)
def test_compensation_cancels_what_was_actually_output(qmm, machine, voltage):
    """Tight version of ``validate_compensation``: the integral of the *simulated output*
    (step + compensation pulse) must be ~0, not merely below the 1.0 V*sample used elsewhere."""
    _zero_attenuation(machine)
    with qua.program() as program:
        seq = machine.gate_set.new_sequence(track_integrated_voltage=True)
        seq.step_to_voltages(voltages={"ch1": voltage, "ch2": -voltage}, duration=HOLD_NS)
        seq.apply_compensation_pulse(max_voltage=0.05)
        seq.step_to_voltages(voltages={"ch1": 0, "ch2": 0}, duration=16)

    _, samples = simulate_program(qmm, machine, program, simulation_duration=3000)

    failures = []
    for name, sample in samples.con1.analog.items():
        sample = np.asarray(sample)
        t0 = _first_nonzero(sample)
        n_step = HOLD_NS * SAMPLES_PER_NS
        step_vns = float(np.sum(sample[t0 : t0 + n_step])) / SAMPLES_PER_NS
        rest_vns = float(np.sum(sample[t0 + n_step :])) / SAMPLES_PER_NS
        n_rest = int(np.count_nonzero(sample[t0 + n_step :]))
        residual_vns = step_vns + rest_vns
        comp = sample[t0 + n_step :]
        comp = comp[np.abs(comp) > 1e-9]
        comp_level = float(np.median(comp)) if comp.size else 0.0
        print(
            f"{name}: V={voltage} step={step_vns:+.4f} V*ns, comp+tail={rest_vns:+.4f} V*ns "
            f"({n_rest} non-zero samples = {n_rest / SAMPLES_PER_NS:.0f} ns at "
            f"{comp_level * 1024:+.3f}/1024 V), residual={residual_vns:+.3e} V*ns"
        )
        allowed_vns = 0.5 * COMP_AMP_STEP_V * (comp.size / SAMPLES_PER_NS) + COMP_SLACK_VNS
        if abs(residual_vns) >= allowed_vns:
            failures.append(f"{name}: {residual_vns:+.3e} V*ns (allowed {allowed_vns:.3e})")
    assert not failures, f"compensation residual for V={voltage}: {'; '.join(failures)}"


LONG_STEPS = [(0.3, 3000), (0.1, 4000), (-0.05, 2000), (0.2, 1000)]  # (V, ns), 1400 V*ns net


def test_compensation_is_not_short_for_long_sequence(qmm, machine):
    """Multi-us sequence, ~28 us compensation pulse. A fixed-ns correction of the pulse length
    must not turn into a systematic shortfall on long pulses: the residual has to stay within
    the amplitude-quantisation bound (half a 2**-10 V step times the duration) plus 0.2 % of
    the area for step-edge effects the tracker does not model."""
    _zero_attenuation(machine)
    max_voltage = 0.05
    with qua.program() as program:
        seq = machine.gate_set.new_sequence(track_integrated_voltage=True)
        for level, duration in LONG_STEPS:
            seq.step_to_voltages(voltages={"ch1": level, "ch2": -level}, duration=duration)
        seq.apply_compensation_pulse(max_voltage=max_voltage)
        seq.step_to_voltages(voltages={"ch1": 0, "ch2": 0}, duration=16)

    steps_ns = sum(d for _, d in LONG_STEPS)
    _, samples = simulate_program(qmm, machine, program, simulation_duration=60000)

    failures = []
    for name, sample in samples.con1.analog.items():
        sample = np.asarray(sample)
        t0 = _first_nonzero(sample)
        area_vns = abs(float(np.sum(sample[t0 : t0 + steps_ns * SAMPLES_PER_NS]))) / SAMPLES_PER_NS
        comp_ns = np.count_nonzero(sample[t0:]) / SAMPLES_PER_NS - steps_ns
        residual_vns = float(np.sum(sample)) / SAMPLES_PER_NS
        allowed_vns = 0.5 * COMP_AMP_STEP_V * comp_ns + 0.002 * area_vns
        print(
            f"{name}: steps area={area_vns:.3f} V*ns, comp={comp_ns:.0f} ns, "
            f"residual={residual_vns:+.3e} V*ns (allowed {allowed_vns:.3e})"
        )
        if abs(residual_vns) > allowed_vns:
            failures.append(f"{name}: {residual_vns:+.3e} V*ns (allowed {allowed_vns:.3e})")
    assert not failures, "; ".join(failures)


# (voltage, max_voltage, expected compensation duration in ns). The planned duration is the
# step area over max_voltage, rounded up to the next 4 ns, and never below 48 ns.
TIMING_CASES = [
    (0.01234567, 0.05, 52),  # a few cycles above the minimum
    (0.01234567, 0.5, 48),  # area/max_voltage is tiny: the 48 ns minimum applies
    (0.03141593, 0.05, 128),
    (0.1234567, 0.05, 496),
]
MIN_COMPENSATION_NS = 48


@pytest.mark.parametrize("voltage,max_voltage,expected_ns", TIMING_CASES)
def test_compensation_pulse_timing(qmm, machine, voltage, max_voltage, expected_ns):
    """The compensation pulse must oppose the step and last the planned duration, in whole clock
    cycles and never below the 48 ns minimum. A pulse 8 ns (2 cycles) too long is the
    variable-duration play overhead the commanded duration is shortened by, so the tolerance
    here is below that. (The 0 V gap between the step and the pulse, while the QUA program
    computes the compensation, is not checked: only the pulse itself is.)"""
    _zero_attenuation(machine)
    with qua.program() as program:
        seq = machine.gate_set.new_sequence(track_integrated_voltage=True)
        seq.step_to_voltages(voltages={"ch1": voltage, "ch2": -voltage}, duration=HOLD_NS)
        seq.apply_compensation_pulse(max_voltage=max_voltage)
        seq.step_to_voltages(voltages={"ch1": 0, "ch2": 0}, duration=16)

    _, samples = simulate_program(qmm, machine, program, simulation_duration=3000)

    n_step = HOLD_NS * SAMPLES_PER_NS
    failures = []
    for name, sample in samples.con1.analog.items():
        sample = np.asarray(sample)
        t0 = _first_nonzero(sample)
        step_sign = np.sign(sample[t0 + n_step // 2])
        after = sample[t0 + n_step :]
        comp_ns = np.count_nonzero(after) / SAMPLES_PER_NS
        # First and last sample of the compensation pulse, relative to the step end.
        nz = np.flatnonzero(after)
        start_ns = nz[0] / SAMPLES_PER_NS if nz.size else float("nan")
        print(
            f"{name}: V={voltage} max_voltage={max_voltage}: comp {comp_ns:.0f} ns "
            f"(expected {expected_ns}), starts {start_ns:.0f} ns after the step"
        )
        if comp_ns < MIN_COMPENSATION_NS:
            failures.append(
                f"{name}: {comp_ns:.0f} ns is below the {MIN_COMPENSATION_NS} ns minimum"
            )
        if abs(comp_ns - expected_ns) > 4:
            failures.append(f"{name}: lasts {comp_ns:.0f} ns, expected {expected_ns} ns")
        if comp_ns % 4:
            failures.append(f"{name}: {comp_ns:.2f} ns is not a whole number of clock cycles")
        if np.sign(after[nz[0]]) == step_sign:
            failures.append(f"{name}: compensation does not oppose the step")
    assert not failures, "; ".join(failures)
