"""Dynamical decoupling (DD) during idle windows, as drop-in replacements for the ``delay`` macro.

Three macros fill an idle window of ``duration`` clock cycles (4 ns) on ``qubit.xy`` instead of waiting. A qubit can
hold several and a reference ``qubit.macros["dd"] = "#./<variant>"`` to the one in use (like a CZ pointing at one of its
implementations), so code calling ``dd`` never changes when the choice does:

- ``EchoMacro`` (``qubit.macros["dd_echo"]``): a fixed number of pi pulses (default 2, a double echo) spread evenly over
  any window. Needs no calibration beyond the pi pulse; its coherence is ``qubit.T2echo``.
- ``DDMacro`` (``qubit.macros["dd_pulsed"]``), pulsed DD: a train of evenly spaced pi pulses following a sequence (CPMG, XY4,
  XY8, XY16), with half-spacing ``tau``. Pulses are ``2 tau + t_pi`` apart (centre to centre); the train holds as many
  whole blocks of the sequence as fit, and the remaining time is split between the two ends, so the train stays
  symmetric (an echo). Its coherence is ``qubit.T2dd``.
- ``DDCwMacro`` (``qubit.macros["dd_cw"]``), continuous DD (spin locking): a constant resonant drive along the lock
  axis for the whole window, with an optional rotary echo (drive phase flipped by 180 deg halfway). The drive strength
  is the amplitude of the ``dd_cw`` operation on ``qubit.xy``. Its coherence is ``qubit.T2dd_cw``.

All three then align the qubit's other channels to the end of the drive, so the qubit's timeline is the same as with
``delay``, also when the drive shares a core with another channel (a wait on that channel would run first and double the
window).
``dd_pulsed`` and ``dd_cw`` are calibrated by the pulsed and continuous dynamical decoupling nodes (qua-libs 06c and 06d); the pulsed node
measures the same pulse train through ``play_dd_blocks``, and the continuous node the same drive through
``play_dd_cw_drive``. Until calibrated (``tau`` None, or no ``dd_cw`` operation),
they simply wait.

All three take a fixed ``duration`` (a Python int): the window is planned when the program is built, so unlike ``delay``
they do not accept a real-time (QUA) duration. For a real-time number of blocks or drive duration, use
``play_dd_blocks`` or ``play_dd_cw_drive``.
"""

from contextlib import nullcontext
from dataclasses import dataclass
from numbers import Integral
from typing import Dict, List, Optional, Tuple, Union

from qm.qua import align, assign, for_, strict_timing_
from quam.components.macro import QubitMacro
from quam.core import quam_dataclass

__all__ = [
    "DD_SEQUENCES",
    "DDSequence",
    "DDMacro",
    "DDCwMacro",
    "EchoMacro",
    "MIN_WAIT_CC",
    "dd_block_steps",
    "dd_pulse_steps",
    "get_dd_sequence",
    "play_dd",
    "play_dd_blocks",
    "play_dd_cw",
    "play_dd_cw_drive",
]

#: Shortest QUA wait, in clock cycles (16 ns).
MIN_WAIT_CC = 4

Pulse = Union[str, Tuple[str, float]]


@dataclass(frozen=True)
class DDSequence:
    """A DD sequence, defined by the pi pulses of one block (e.g. XY4 = X Y X Y).

    A pulse is the name of a qubit.xy operation (e.g. "y180") or an (operation, phase in degrees) pair; the phase is a
    virtual Z of the frame around that pulse only, so ("x180", 180) is a -X180.
    """

    name: str
    pulses: Tuple[Pulse, ...]

    @property
    def pulses_per_block(self) -> int:
        return len(self.pulses)

    @property
    def operations(self) -> List[str]:
        """Names of the qubit.xy operations used by the pi pulses."""
        return sorted({_split_pulse(p)[0] for p in self.pulses})

    def pulse_train(self, n_pulses: int) -> List[Tuple[str, float]]:
        """N pi pulses as (operation, phase_deg) pairs: the block repeated N / block size times."""
        if n_pulses <= 0 or n_pulses % self.pulses_per_block:
            raise ValueError(
                f"{self.name}: the number of pulses must be a multiple of {self.pulses_per_block}."
            )
        return [_split_pulse(p) for p in self.pulses] * (n_pulses // self.pulses_per_block)


def _split_pulse(pulse: Pulse) -> Tuple[str, float]:
    if isinstance(pulse, str):
        return pulse, 0.0
    operation, phase = pulse
    return operation, float(phase)


_XY4 = ("x180", "y180", "x180", "y180")
# XY4 followed by its time-reversed copy
_XY8 = _XY4 + _XY4[::-1]
# XY8 followed by XY8 with all pulses phase-inverted (-X, -Y)
_XY16 = _XY8 + tuple((p, 180) for p in _XY8)

DD_SEQUENCES: Dict[str, DDSequence] = {
    "CPMG": DDSequence("CPMG", ("y180", "y180")),
    "XY4": DDSequence("XY4", _XY4),
    "XY8": DDSequence("XY8", _XY8),
    "XY16": DDSequence("XY16", _XY16),
}


def get_dd_sequence(name: str) -> DDSequence:
    if name not in DD_SEQUENCES:
        raise ValueError(f"Unknown DD sequence '{name}'. Available: {list(DD_SEQUENCES)}")
    return DD_SEQUENCES[name]


def _check_tau_cc(tau_cc: int) -> None:
    if tau_cc < MIN_WAIT_CC:
        raise ValueError(
            f"tau must be at least {4 * MIN_WAIT_CC} ns (pulses 2 tau apart), got {4 * tau_cc} ns."
        )


def dd_block_steps(
    n_blocks: int, sequence: str, tau_cc: int, pad_start_cc: int = 0, pad_end_cc: int = 0
) -> List[tuple]:
    """``n_blocks`` whole blocks of ``sequence`` as one evenly spaced train.

    tau_cc + pad_start_cc - P - 2 tau_cc - P - ... - P - tau_cc + pad_end_cc: consecutive blocks join with a 2 tau_cc
    gap, so the spacing is uniform throughout. Returns ("wait", cc) and ("play", operation, phase_deg) steps; with
    n_blocks 0 only the padding (if any) as a single wait.
    """
    seq = get_dd_sequence(sequence)
    _check_tau_cc(tau_cc)
    if n_blocks <= 0:
        pad = pad_start_cc + pad_end_cc
        return [("wait", pad)] if pad else []
    train = seq.pulse_train(n_blocks * seq.pulses_per_block)
    steps: List[tuple] = []
    for i, (operation, phase) in enumerate(train):
        steps.append(("wait", tau_cc + pad_start_cc if i == 0 else 2 * tau_cc))
        steps.append(("play", operation, phase))
    steps.append(("wait", tau_cc + pad_end_cc))
    return steps


def dd_pulse_steps(
    duration_cc: int, sequence: str, tau_cc: int, pi_length_cc: int
) -> Optional[List[tuple]]:
    """Plan a DD train filling exactly ``duration_cc`` clock cycles, or None if not even one block fits.

    As many whole blocks as fit (dd_block_steps), with the rest of the window split between the two end waits so the
    train stays symmetric. The steps' durations add up to duration_cc.
    """
    seq = get_dd_sequence(sequence)
    _check_tau_cc(tau_cc)
    block_cc = seq.pulses_per_block * (2 * tau_cc + pi_length_cc)
    n_blocks = duration_cc // block_cc
    if n_blocks == 0:
        return None
    rest = duration_cc - n_blocks * block_cc
    return dd_block_steps(n_blocks, sequence, tau_cc, rest // 2, rest - rest // 2)


def _pulse_names(pulse_names: Optional[Dict[str, str]]) -> Dict[str, str]:
    return {"x180": "x180", "y180": "y180", **(pulse_names or {})}


def _tau_cc(tau: float) -> int:
    return int(round(tau * 1e9 / 4))


def _play_steps(qubit, steps: List[tuple], names: Dict[str, str]) -> None:
    for step in steps:
        if step[0] == "wait":
            qubit.xy.wait(step[1])
        else:
            _, operation, phase = step
            if phase:
                qubit.xy.frame_rotation_2pi(phase / 360)
            qubit.xy.play(names[operation])
            if phase:
                qubit.xy.frame_rotation_2pi(-phase / 360)


def play_dd_blocks(
    qubit,
    n_blocks,
    sequence: str,
    tau: float,
    pulse_names: Optional[Dict[str, str]] = None,
    loop_var=None,
    strict: bool = True,
) -> None:
    """Play ``n_blocks`` whole blocks of ``sequence`` at half-spacing ``tau`` on ``qubit.xy`` only.

    This is the pulse train of the ``dd`` macro, also used by the calibration to measure it. With a Python int the
    train is unrolled; with a QUA integer, one block (tau - P - 2tau - ... - P - tau) is repeated in a real-time loop
    on ``loop_var`` (a declared QUA int), which gives the same timeline. Other channels of the qubit are not touched.

    Args:
        qubit: The transmon.
        n_blocks: Number of blocks, a Python int or a QUA integer expression.
        sequence: "CPMG", "XY4", "XY8" or "XY16".
        tau: Pulse half-spacing in s (rounded to the 4 ns clock); pulses are 2 tau + t_pi apart.
        pulse_names: Maps the sequence's "x180"/"y180" to the qubit's operations (default: the same names).
        loop_var: QUA int used as loop counter when n_blocks is a QUA expression.
        strict: Play under strict timing, so no gaps are added between pulses.
    """
    names = _pulse_names(pulse_names)
    tau_cc = _tau_cc(tau)
    with strict_timing_() if strict else nullcontext():
        if isinstance(n_blocks, int):
            _play_steps(qubit, dd_block_steps(n_blocks, sequence, tau_cc), names)
            return
        if loop_var is None:
            raise ValueError(
                "loop_var (a declared QUA int) is needed when n_blocks is a QUA expression."
            )
        block = dd_block_steps(1, sequence, tau_cc)
        with for_(loop_var, 0, loop_var < n_blocks, loop_var + 1):
            _play_steps(qubit, block, names)


def _fixed_duration_cc(duration_cc, macro: str, real_time_function: str) -> int:
    """``duration_cc`` as an int; raise a clear error for a real-time (QUA) duration."""
    if not isinstance(duration_cc, Integral):
        raise TypeError(
            f"{macro} needs a fixed duration (a Python int, in clock cycles), got "
            f"{type(duration_cc).__name__}. For a real-time duration use {real_time_function}."
        )
    return int(duration_cc)


def _pi_length_cc(qubit, sequence: str, names: Dict[str, str]) -> int:
    """Length in clock cycles of the pi pulses ``sequence`` plays; they must all be equal and a multiple of 4 ns."""
    lengths = {
        names[op]: int(qubit.xy.operations[names[op]].length)
        for op in get_dd_sequence(sequence).operations
    }
    if len(set(lengths.values())) > 1:
        raise ValueError(
            f"{qubit.name}: the pi pulses of {sequence} must have the same length, got "
            + ", ".join(f"{op} {length} ns" for op, length in lengths.items())
            + "."
        )
    pi_length_ns = next(iter(lengths.values()))
    if pi_length_ns % 4:
        raise ValueError(
            f"{qubit.name}: the pi pulse length ({pi_length_ns} ns) must be a multiple of 4 ns."
        )
    return pi_length_ns // 4


def _other_channel_names(qubit) -> List[str]:
    return [ch.name for ch in qubit.channels.values() if ch is not qubit.xy]


def _align_other_channels(qubit) -> None:
    """Hold the qubit's other channels until the drive ends (like delay), whether or not they share its core."""
    others = _other_channel_names(qubit)
    if others:
        align(qubit.xy.name, *others)


def play_dd(
    qubit,
    duration_cc: int,
    sequence: str,
    tau: Optional[float],
    pulse_names: Optional[Dict[str, str]] = None,
    strict: bool = True,
) -> None:
    """Pulsed DD on ``qubit.xy`` for ``duration_cc`` clock cycles; the qubit's other channels are aligned to its end.

    Fills the window with as many whole blocks as fit (the train of play_dd_blocks) and splits the rest between the two
    ends. A window shorter than one block, or tau None, waits instead.

    Args:
        qubit: The transmon.
        duration_cc: Idle window in clock cycles (4 ns), a Python int (not a QUA expression; see play_dd_blocks).
        sequence: "CPMG", "XY4", "XY8" or "XY16".
        tau: Pulse half-spacing in s (rounded to the 4 ns clock). None waits instead.
        pulse_names: Maps the sequence's "x180"/"y180" to the qubit's operations (default: the same names).
        strict: Play the train under strict timing, so no gaps are added between pulses.
    """
    duration_cc = _fixed_duration_cc(duration_cc, "dd", "play_dd_blocks")
    steps = None
    names = _pulse_names(pulse_names)
    if tau is not None:
        steps = dd_pulse_steps(
            duration_cc, sequence, _tau_cc(tau), _pi_length_cc(qubit, sequence, names)
        )
    if steps is None:
        qubit.wait(duration_cc)
        return
    with strict_timing_() if strict else nullcontext():
        _play_steps(qubit, steps, names)
    _align_other_channels(qubit)


LOCK_PHASE = {"x": 0.0, "y": 0.25}  # in units of 2 pi


def play_dd_cw_drive(
    qubit,
    duration,
    operation: str = "dd_cw",
    lock_axis: str = "y",
    rotary_echo: bool = True,
    amplitude_scale=None,
    half_var=None,
) -> None:
    """Play the continuous DD (spin lock) drive on ``qubit.xy`` only, for ``duration`` clock cycles.

    This is the drive of the ``dd_cw`` macro, also used by the calibration to measure it. The constant ``operation`` is
    stretched along ``lock_axis``; with ``rotary_echo`` its phase is flipped by 180 deg halfway (two halves differing
    by at most one clock cycle). The frame is restored afterwards.

    Args:
        qubit: The transmon.
        duration: Clock cycles (4 ns), a Python int or a QUA integer expression. Each played part must be at least
            ``MIN_WAIT_CC`` long; the caller handles a duration of 0 (e.g. with ``if_``).
        operation: Constant-envelope operation on qubit.xy.
        lock_axis: "x" or "y".
        rotary_echo: Flip the drive phase halfway.
        amplitude_scale: Optional factor on the operation amplitude (float or QUA expression).
        half_var: Declared QUA int holding the first half, needed with rotary_echo when duration is a QUA expression.
    """
    if lock_axis not in LOCK_PHASE:
        raise ValueError(f"lock_axis must be one of {list(LOCK_PHASE)}, got {lock_axis!r}.")
    phase = LOCK_PHASE[lock_axis]
    if phase:
        qubit.xy.frame_rotation_2pi(phase)
    if rotary_echo:
        if isinstance(duration, int):
            first, second = duration // 2, duration - duration // 2
        else:
            if half_var is None:
                raise ValueError(
                    "half_var (a declared QUA int) is needed for the rotary echo with a QUA duration."
                )
            assign(half_var, duration >> 1)
            first, second = half_var, duration - half_var
        qubit.xy.play(operation, amplitude_scale=amplitude_scale, duration=first)
        qubit.xy.frame_rotation_2pi(0.5)
        qubit.xy.play(operation, amplitude_scale=amplitude_scale, duration=second)
        qubit.xy.frame_rotation_2pi(-0.5)
    else:
        qubit.xy.play(operation, amplitude_scale=amplitude_scale, duration=duration)
    if phase:
        qubit.xy.frame_rotation_2pi(-phase)


def play_dd_cw(
    qubit,
    duration_cc: int,
    operation: str = "dd_cw",
    lock_axis: str = "y",
    rotary_echo: bool = True,
) -> None:
    """Continuous DD (spin lock) on ``qubit.xy`` for ``duration_cc`` clock cycles; the qubit's other channels are aligned to its end.

    Plays play_dd_cw_drive over the whole window. Without the operation, or for a window too short for the pulse(s),
    it waits instead. ``duration_cc`` is a Python int (not a QUA expression; see play_dd_cw_drive).
    """
    duration_cc = _fixed_duration_cc(duration_cc, "dd_cw", "play_dd_cw_drive")
    if lock_axis not in LOCK_PHASE:
        raise ValueError(f"lock_axis must be one of {list(LOCK_PHASE)}, got {lock_axis!r}.")
    n_parts = 2 if rotary_echo else 1
    if operation not in qubit.xy.operations or duration_cc < n_parts * MIN_WAIT_CC:
        qubit.wait(duration_cc)
        return
    play_dd_cw_drive(qubit, duration_cc, operation, lock_axis, rotary_echo)
    _align_other_channels(qubit)


@quam_dataclass
class DDMacro(QubitMacro):
    """Pulsed dynamical decoupling during an idle window. Stored as ``qubit.macros["dd_pulsed"]``.

    ``apply(duration)`` replaces ``delay``: it fills ``duration`` clock cycles (4 ns) with whole blocks of
    ``sequence`` at half-spacing ``tau`` and splits the rest between the two ends. Its coherence is ``qubit.T2dd``.
    ``duration`` must be a Python int; for a real-time duration use ``play_dd_blocks``.

    Attributes:
        sequence (str): "CPMG", "XY4", "XY8" or "XY16". Default is "XY4" (robust to pulse errors for any state).
        tau (float): Pulse half-spacing in s; pi pulses are 2 tau + t_pi apart. None (not calibrated) waits instead.
        pi_pulse (str): The qubit.xy operation used for X pi pulses. Default is "x180".
        pi_pulse_y (str): The qubit.xy operation used for Y pi pulses. Default is "y180".
        strict (bool): Play the train under strict timing. Default is True.
    """

    sequence: str = "XY4"
    tau: Optional[float] = None
    pi_pulse: str = "x180"
    pi_pulse_y: str = "y180"
    strict: bool = True

    def apply(self, duration: int, **kwargs) -> None:
        play_dd(
            self.qubit,
            duration,
            self.sequence,
            self.tau,
            pulse_names={"x180": self.pi_pulse, "y180": self.pi_pulse_y},
            strict=self.strict,
        )


@quam_dataclass
class DDCwMacro(QubitMacro):
    """Continuous dynamical decoupling (spin locking) during an idle window. Stored as ``qubit.macros["dd_cw"]``.

    ``apply(duration)`` replaces ``delay``: a constant drive along ``lock_axis`` for ``duration`` clock cycles (4 ns),
    with a rotary echo by default. The drive strength is the amplitude of ``qubit.xy.operations[operation]``. Its
    coherence is ``qubit.T2dd_cw``. Note that only with the rotary echo is a state perpendicular to the lock axis
    refocused. ``duration`` must be a Python int; for a real-time duration use ``play_dd_cw_drive``.

    Attributes:
        operation (str): Constant-envelope qubit.xy operation stretched over the window. Default is "dd_cw".
        rabi_frequency (float): Rabi frequency of that drive in Hz, for reference (set by the calibration).
        lock_axis (str): "x" or "y". Default is "y".
        rotary_echo (bool): Flip the drive phase by 180 deg halfway. Default is True.
    """

    operation: str = "dd_cw"
    rabi_frequency: Optional[float] = None
    lock_axis: str = "y"
    rotary_echo: bool = True

    def apply(self, duration: int, **kwargs) -> None:
        play_dd_cw(self.qubit, duration, self.operation, self.lock_axis, self.rotary_echo)


@quam_dataclass
class EchoMacro(QubitMacro):
    """A fixed number of pi pulses spread evenly over an idle window. Stored as ``qubit.macros["dd_echo"]``.

    ``apply(duration)`` replaces ``delay``: ``n_pulses`` pi pulses, tau - P - 2 tau - ... - P - tau, with tau following
    the window, so any window gets the same echo. Two pulses (the default) are a double Hahn echo, which leaves the
    qubit where it started; it is the fallback when pulsed or continuous DD does not beat the echo. An odd number (e.g.
    one, the Hahn echo) leaves the qubit flipped by a pi rotation, which the caller has to track (e.g. in a Pauli
    frame). With 2 or more pulses this is CPMG with tau set by the window, where ``DDMacro`` keeps tau fixed and lets
    the number of pulses follow the window. Its coherence is ``qubit.T2echo``. ``duration`` must be a Python int.

    Attributes:
        n_pulses (int): Number of pi pulses, >= 1; odd numbers leave the qubit flipped. Default is 2.
        pi_pulse (str): The qubit.xy operation used for the pi pulses. Default is "y180".
        strict (bool): Play the pulses under strict timing. Default is True.
    """

    n_pulses: int = 2
    pi_pulse: str = "y180"
    strict: bool = True

    def apply(self, duration: int, **kwargs) -> None:
        n = self.n_pulses
        if not isinstance(n, Integral) or n < 1:
            raise ValueError(f"n_pulses must be an int >= 1, got {n!r}.")
        duration_cc = _fixed_duration_cc(duration, "dd_echo", "play_dd_blocks")
        pi_cc = _pi_length_cc(self.qubit, "CPMG", {"y180": self.pi_pulse})
        # Largest tau that fits: tau + rest/2 - P - 2 tau - ... - P - tau + rest/2
        tau_cc = (duration_cc - n * pi_cc) // (2 * n)
        if tau_cc < MIN_WAIT_CC:
            self.qubit.wait(duration_cc)
            return
        rest = duration_cc - n * (2 * tau_cc + pi_cc)
        steps: List[tuple] = [("wait", tau_cc + rest // 2)]
        for i in range(n):
            steps.append(("play", "pi", 0.0))
            steps.append(("wait", 2 * tau_cc if i < n - 1 else tau_cc + rest - rest // 2))
        with strict_timing_() if self.strict else nullcontext():
            _play_steps(self.qubit, steps, {"pi": self.pi_pulse})
        _align_other_channels(self.qubit)
