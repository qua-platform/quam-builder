"""Idle-window dynamical decoupling: ``DDMacro`` (pulsed, ``macros["dd"]``) and ``DDCwMacro`` (continuous,
``macros["dd_cw"]``), and the ``T2dd`` / ``T2dd_cw`` transmon fields."""

import re

import pytest
from qm import generate_qua_script
from qm.qua import declare, program
from quam.components.channels import Channel
from quam.components.pulses import SquarePulse
from quam.core import quam_dataclass

from quam_builder.architecture.superconducting.custom_gates import DDCwMacro, DDMacro, EchoMacro
from quam_builder.architecture.superconducting.custom_gates.dynamical_decoupling import (
    DD_SEQUENCES,
    dd_block_steps,
    dd_pulse_steps,
    get_dd_sequence,
    play_dd_blocks,
    play_dd_cw_drive,
)
from quam_builder.architecture.superconducting.qubit import (
    FixedFrequencyTransmon,
    FluxTunableTransmon,
)

T_PI = 48  # ns


@quam_dataclass
class _NamedChannel(Channel):
    """Minimal named channel so tests can emit play/wait/frame without OPX ports."""


def _qubit(with_cw: bool = True) -> FixedFrequencyTransmon:
    qubit = FixedFrequencyTransmon(id="q0")
    qubit.xy = _NamedChannel(id="q0.xy")
    qubit.resonator = _NamedChannel(id="q0.rr")
    qubit.xy.operations["x180"] = SquarePulse(length=T_PI, amplitude=0.3)
    qubit.xy.operations["y180"] = SquarePulse(
        length=T_PI, amplitude=0.3, axis_angle=1.5707963267948966
    )
    if with_cw:
        qubit.xy.operations["dd_cw"] = SquarePulse(length=100, amplitude=0.05)
    return qubit


def _script(qubit, macro: str, duration: int) -> str:
    with program() as prog:
        qubit.apply(macro, duration=duration)
    return generate_qua_script(prog)


def _waits(steps):
    return [s[1] for s in steps if s[0] == "wait"]


def _aligned_after_drive(script):
    """The resonator is aligned to the end of the drive (after the last xy play), not waited on beforehand."""
    align = re.search(r"align\(['\"]q0\.xy['\"], ['\"]q0\.rr['\"]\)", script)
    last_play = max(m.end() for m in re.finditer(r"play\(", script))
    return (
        align is not None
        and align.start() > last_play
        and not re.search(r"wait\(\d+, ['\"]q0\.rr['\"]\)", script)
    )


# --- Fields ---------------------------------------------------------------------------------------------------------


def test_t2dd_fields_default_to_none_and_serialise():
    for cls in (FixedFrequencyTransmon, FluxTunableTransmon):
        q = cls(id="q")
        assert q.T2dd is None and q.T2dd_cw is None
    q = FixedFrequencyTransmon(id="q", T2dd=36e-6, T2dd_cw=38e-6)
    d = q.to_dict()
    assert d["T2dd"] == 36e-6 and d["T2dd_cw"] == 38e-6


# --- Pulsed: planning -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("sequence", list(DD_SEQUENCES))
@pytest.mark.parametrize("duration_cc", [500, 501, 777, 2000])
def test_train_fills_the_window_exactly(sequence, duration_cc):
    tau_cc, pi_cc = 12, T_PI // 4  # tau = 48 ns
    steps = dd_pulse_steps(duration_cc, sequence, tau_cc, pi_cc)
    seq = get_dd_sequence(sequence)
    block_cc = seq.pulses_per_block * (2 * tau_cc + pi_cc)
    n_blocks = duration_cc // block_cc
    if n_blocks == 0:  # e.g. one XY16 block (576 cc) does not fit in 500 cc
        assert steps is None
        return
    plays = [s for s in steps if s[0] == "play"]
    assert len(plays) == n_blocks * seq.pulses_per_block  # as many whole blocks as fit
    assert sum(_waits(steps)) + len(plays) * pi_cc == duration_cc  # exactly the window
    waits = _waits(steps)
    assert set(waits[1:-1]) == {2 * tau_cc}  # uniform spacing inside
    rest = duration_cc - n_blocks * block_cc
    assert (waits[0] - tau_cc) + (waits[-1] - tau_cc) == rest  # remainder at the ends...
    assert abs((waits[0] - tau_cc) - (waits[-1] - tau_cc)) <= 1  # ...split evenly (symmetric train)


def test_window_shorter_than_one_block_gives_no_train():
    assert dd_pulse_steps(10, "XY4", 12, 12) is None


def test_tau_below_minimum_is_rejected():
    with pytest.raises(ValueError, match="tau must be at least 16 ns"):
        dd_pulse_steps(1000, "CPMG", 3, 12)


def test_unknown_sequence_is_rejected():
    with pytest.raises(ValueError, match="Unknown DD sequence"):
        get_dd_sequence("UDD")


# --- Pulsed: macro --------------------------------------------------------------------------------------------------


def test_dd_macro_plays_the_sequence_and_other_channels_wait():
    q = _qubit()
    q.macros["dd"] = DDMacro(sequence="XY4", tau=48e-9)
    script = _script(q, "dd", 500)
    assert "strict_timing_()" in script
    plays = re.findall(r"play\(['\"]([^'\"]+)['\"], ['\"]q0\.xy['\"]\)", script)
    n = (500 // (4 * (24 + 12))) * 4  # whole XY4 blocks in 2 us
    assert plays == ["x180", "y180"] * (n // 2)
    assert _aligned_after_drive(script)  # resonator idles for the same window


def test_dd_macro_uses_the_qubit_pulse_names():
    q = _qubit()
    q.xy.operations["x180_alt"] = SquarePulse(length=T_PI, amplitude=0.3)
    q.macros["dd"] = DDMacro(sequence="CPMG", tau=48e-9, pi_pulse="x180_alt", pi_pulse_y="y180")
    plays = re.findall(r"play\(['\"]([^'\"]+)['\"], ['\"]q0\.xy['\"]\)", _script(q, "dd", 400))
    assert plays and set(plays) == {"y180"}  # CPMG only uses Y pulses


def test_dd_macro_waits_until_calibrated_or_if_window_too_short():
    q = _qubit()
    q.macros["dd"] = DDMacro()  # tau None
    script = _script(q, "dd", 500)
    assert "play(" not in script and "wait(500" in script
    q.macros["dd"] = DDMacro(tau=48e-9)
    script = _script(q, "dd", 20)  # shorter than one XY4 block
    assert "play(" not in script and "wait(20" in script


def test_dd_macro_rejects_pi_pulses_of_different_lengths():
    q = _qubit()
    q.xy.operations["y180"].length = T_PI + 8
    q.macros["dd"] = DDMacro(sequence="XY4", tau=48e-9)
    with pytest.raises(ValueError, match="pi pulses of XY4 must have the same length"):
        _script(q, "dd", 500)


def test_dd_macro_times_cpmg_with_the_y_pulse():
    """CPMG plays only y180, so its length sets the spacing even if x180 differs."""
    q = _qubit()
    q.xy.operations["x180"].length = T_PI + 8
    q.macros["dd"] = DDMacro(sequence="CPMG", tau=48e-9)
    plays = re.findall(r"play\(['\"]([^'\"]+)['\"], ['\"]q0\.xy['\"]\)", _script(q, "dd", 432))
    n = (432 // (2 * (24 + T_PI // 4))) * 2  # 6 blocks; 5 if timed with x180
    assert plays == ["y180"] * n


@pytest.mark.parametrize(
    "name, macro, real_time_function",
    [
        ("dd", DDMacro(tau=48e-9), "play_dd_blocks"),
        ("dd_cw", DDCwMacro(), "play_dd_cw_drive"),
    ],
)
def test_macros_reject_a_real_time_duration(name, macro, real_time_function):
    q = _qubit()
    q.macros[name] = macro
    with program():
        duration = declare(int)
        with pytest.raises(TypeError, match=f"{name} needs a fixed duration.*{real_time_function}"):
            q.macros[name].apply(duration)


# --- Continuous ------------------------------------------------------------------------------------------------------


def test_dd_cw_macro_rotary_echo():
    q = _qubit()
    q.macros["dd_cw"] = DDCwMacro(lock_axis="y", rotary_echo=True)
    script = _script(q, "dd_cw", 501)
    durations = [
        int(d)
        for d in re.findall(r"play\(['\"]dd_cw['\"], ['\"]q0\.xy['\"], duration=(\d+)\)", script)
    ]
    assert durations == [250, 251]  # two halves filling the window
    rotations = re.findall(r"frame_rotation_2pi\(([-0-9.]+), ['\"]q0\.xy['\"]\)", script)
    assert [float(r) for r in rotations] == [
        0.25,
        0.5,
        -0.5,
        -0.25,
    ]  # lock along y, echo flip, restore
    assert _aligned_after_drive(script)


def test_dd_cw_macro_without_echo_and_along_x():
    q = _qubit()
    q.macros["dd_cw"] = DDCwMacro(lock_axis="x", rotary_echo=False)
    script = _script(q, "dd_cw", 300)
    assert re.findall(r"play\(['\"]dd_cw['\"], ['\"]q0\.xy['\"], duration=(\d+)\)", script) == [
        "300"
    ]
    assert "frame_rotation_2pi" not in script


def test_dd_cw_macro_waits_without_its_operation():
    q = _qubit(with_cw=False)
    q.macros["dd_cw"] = DDCwMacro()
    script = _script(q, "dd_cw", 300)
    assert "play(" not in script and "wait(300" in script


# --- Pulsed: shared block playback (also used by the calibration) -----------------------------------------------------


@pytest.mark.parametrize("sequence", list(DD_SEQUENCES))
def test_one_block_is_tau_p_2tau_p_tau(sequence):
    p = get_dd_sequence(sequence).pulses_per_block
    assert _waits(dd_block_steps(1, sequence, 12)) == [12] + [24] * (p - 1) + [12]


def test_blocks_join_with_uniform_spacing_and_pad_only_at_the_ends():
    steps = dd_block_steps(3, "XY4", 12, pad_start_cc=2, pad_end_cc=3)
    assert _waits(steps) == [14] + [24] * 11 + [15]
    assert dd_block_steps(0, "XY4", 12) == [] and dd_block_steps(0, "XY4", 12, 4, 5) == [
        ("wait", 9)
    ]


def test_macro_train_is_whole_blocks_plus_end_padding():
    """The macro window train equals play_dd_blocks' train with the leftover at the ends."""
    duration_cc, tau_cc, pi_cc = 777, 12, 12
    block_cc = 4 * (2 * tau_cc + pi_cc)
    n = duration_cc // block_cc
    rest = duration_cc - n * block_cc
    assert dd_pulse_steps(duration_cc, "XY4", tau_cc, pi_cc) == dd_block_steps(
        n, "XY4", tau_cc, rest // 2, rest - rest // 2
    )


def test_play_dd_blocks_real_time_loop_repeats_one_block():
    from qm.qua import declare

    q = _qubit()
    with program() as prog:
        n, j = declare(int, value=5), declare(int)
        play_dd_blocks(q, n, "XY16", 48e-9, loop_var=j)
    script = generate_qua_script(prog)
    assert "strict_timing_()" in script and re.search(r"with for_\(", script)
    plays = re.findall(r"play\(['\"]([^'\"]+)['\"], ['\"]q0\.xy['\"]\)", script)
    assert plays == [
        op for op, _ in get_dd_sequence("XY16").pulse_train(16)
    ]  # one block in the loop body
    assert (
        script.count("frame_rotation_2pi(0.5,") == 8
        and script.count("frame_rotation_2pi(-0.5,") == 8
    )
    waits = [int(w) for w in re.findall(r"wait\((\d+), ['\"]q0\.xy['\"]\)", script)]
    assert waits == [12] + [24] * 15 + [12]
    assert "q0.rr" not in script  # only the drive is played


def test_play_dd_blocks_unrolled_and_needs_loop_var_for_qua():
    from qm.qua import declare

    q = _qubit()
    with program() as prog:
        play_dd_blocks(q, 2, "CPMG", 48e-9)
    plays = re.findall(r"play\(['\"]([^'\"]+)['\"], ['\"]q0\.xy['\"]\)", generate_qua_script(prog))
    assert plays == ["y180"] * 4
    with pytest.raises(ValueError, match="loop_var"):
        with program():
            play_dd_blocks(q, declare(int, value=2), "CPMG", 48e-9)


# --- Continuous: shared drive (also used by the calibration) -------------------------------------------------------


def test_play_dd_cw_drive_real_time_duration_with_echo_and_scale():
    from qm.qua import declare

    q = _qubit()
    with program() as prog:
        d, half = declare(int, value=500), declare(int)
        play_dd_cw_drive(
            q, d, "dd_cw", lock_axis="y", rotary_echo=True, amplitude_scale=0.5, half_var=half
        )
    script = generate_qua_script(prog)
    assert re.search(r"assign\(v\d+, \(v\d+>>1\)\)", script)  # first half computed in real time
    plays = re.findall(
        r"play\(['\"]dd_cw['\"], ['\"]q0\.xy['\"], duration=([^,]+), amplitude_scale=0\.5\)", script
    )
    assert len(plays) == 2 and "-" in plays[1]  # second half = duration - first half
    rotations = re.findall(r"frame_rotation_2pi\(([-0-9.]+), ['\"]q0\.xy['\"]\)", script)
    assert [float(r) for r in rotations] == [0.25, 0.5, -0.5, -0.25]
    assert "q0.rr" not in script  # only the drive


def test_play_dd_cw_drive_needs_half_var_for_qua_echo():
    from qm.qua import declare

    q = _qubit()
    with pytest.raises(ValueError, match="half_var"):
        with program():
            play_dd_cw_drive(q, declare(int, value=100), rotary_echo=True)


# --- Echo: a fixed number of pulses spread over any window ----------------------------------------------------------


def _plays(script):
    return re.findall(r"play\(['\"]([^'\"]+)['\"], ['\"]q0\.xy['\"]\)", script)


def _xy_steps(script):
    """xy waits and plays in program order (waits in clock cycles)."""
    return re.findall(
        r"(wait)\((\d+), ['\"]q0\.xy['\"]\)|(play)\(['\"]([^'\"]+)['\"], ['\"]q0\.xy['\"]\)", script
    )


def test_double_echo_is_centred():
    """2 pulses of 12 cc in 400 cc: tau = (400/2 - 12)/2 = 94 -> 94 - P - 188 - P - 94."""
    q = _qubit()
    q.macros["dd_echo"] = EchoMacro()
    waits = [int(w[1]) for w in _xy_steps(_script(q, "dd_echo", 400)) if w[0]]
    assert waits == [94, 188, 94]


@pytest.mark.parametrize("duration_cc", [250, 251, 1000, 4001])
@pytest.mark.parametrize("n_pulses", [1, 2, 3, 4, 6])
def test_echo_has_n_pulses_evenly_spread_over_the_window(n_pulses, duration_cc):
    q = _qubit()
    q.macros["dd_echo"] = EchoMacro(n_pulses=n_pulses)
    steps = _xy_steps(_script(q, "dd_echo", duration_cc))
    waits = [int(w[1]) for w in steps if w[0]]
    assert len([w for w in steps if w[2]]) == n_pulses
    assert sum(waits) + n_pulses * T_PI // 4 == duration_cc
    inner, first, last = waits[1:-1], waits[0], waits[-1]
    assert len(set(inner)) == (1 if n_pulses > 1 else 0)  # 2 tau apart
    assert abs(first - last) <= 1  # symmetric ends
    if inner:
        assert 2 * min(first, last) >= inner[0]  # each end at least tau


@pytest.mark.parametrize("n_pulses", [0, -1, 2.0])
def test_echo_needs_a_positive_int_number_of_pulses(n_pulses):
    q = _qubit()
    q.macros["dd_echo"] = EchoMacro(n_pulses=n_pulses)
    with pytest.raises(ValueError, match="n_pulses"):
        _script(q, "dd_echo", 400)


def test_hahn_echo_is_one_centred_pulse():
    """1 pulse of 12 cc in 400 cc: tau = (400 - 12) // 2 = 194 -> 194 - P - 194."""
    q = _qubit()
    q.macros["dd_echo"] = EchoMacro(n_pulses=1)
    steps = _xy_steps(_script(q, "dd_echo", 400))
    assert [int(w[1]) for w in steps if w[0]] == [194, 194]
    assert [w[3] for w in steps if w[2]] == ["y180"]


def test_echo_macro_plays_two_pulses_in_any_window():
    q = _qubit()
    q.macros["dd_echo"] = EchoMacro()
    for duration in (200, 2000, 20000):
        script = _script(q, "dd_echo", duration)
        assert _plays(script) == ["y180", "y180"]
        assert _aligned_after_drive(script)
    script = _script(q, "dd_echo", 30)  # too short for two pulses
    assert "play(" not in script and "wait(30" in script


def test_echo_macro_uses_its_pi_pulse():
    q = _qubit()
    q.macros["dd_echo"] = EchoMacro(n_pulses=4, pi_pulse="x180")
    assert _plays(_script(q, "dd_echo", 2000)) == ["x180"] * 4


def test_dd_reference_selects_the_variant():
    """macros["dd"] is a reference, like a CZ pointing at one of its implementations."""
    q = _qubit()
    q.macros["dd_echo"] = EchoMacro()
    q.macros["dd_pulsed"] = DDMacro(sequence="XY4", tau=48e-9)
    q.macros["dd_cw"] = DDCwMacro()
    q.macros["dd"] = "#./dd_echo"
    assert q.macros["dd"] is q.macros["dd_echo"] and _plays(_script(q, "dd", 1000)) == [
        "y180",
        "y180",
    ]
    q.macros["dd"] = "#./dd_pulsed"
    assert len(_plays(_script(q, "dd", 1000))) > 2
    q.macros["dd"] = "#./dd_cw"
    assert "dd_cw" in _script(q, "dd", 1000) and not _plays(
        _script(q, "dd", 1000)
    )  # the lock, no pi pulses
    assert q.macros.get_raw_value("dd") == "#./dd_cw"
