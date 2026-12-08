"""Dynamical decoupling (DD) during idle windows, as drop-in replacements for the ``delay`` macro.

Two macros fill an idle window of ``duration`` clock cycles (4 ns) on ``qubit.xy`` instead of waiting:

- ``DDMacro`` (``qubit.macros["dd"]``), pulsed DD: a train of evenly spaced pi pulses following a sequence (CPMG, XY4,
  XY8, XY16), with half-spacing ``tau``. Pulses are ``2 tau + t_pi`` apart (centre to centre); the train holds as many
  whole blocks of the sequence as fit, and the remaining time is split between the two ends, so the train stays
  symmetric (an echo). Its coherence is ``qubit.T2dd``.
- ``DDCwMacro`` (``qubit.macros["dd_cw"]``), continuous DD (spin locking): a constant resonant drive along the lock
  axis for the whole window, with an optional rotary echo (drive phase flipped by 180 deg halfway). The drive strength
  is the amplitude of the ``dd_cw`` operation on ``qubit.xy``. Its coherence is ``qubit.T2dd_cw``.

Both wait on the qubit's other channels for the same duration, so the qubit's timeline is the same as with ``delay``.
They are calibrated by the pulsed and continuous dynamical decoupling nodes (qua-libs 06c and 06d). Until calibrated
(``tau`` None, or no ``dd_cw`` operation), they simply wait.
"""

from contextlib import nullcontext
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple, Union

from qm.qua import strict_timing_, wait
from quam.components.macro import QubitMacro
from quam.core import quam_dataclass

__all__ = [
    "DD_SEQUENCES",
    "DDSequence",
    "DDMacro",
    "DDCwMacro",
    "MIN_WAIT_CC",
    "dd_pulse_steps",
    "get_dd_sequence",
    "play_dd",
    "play_dd_cw",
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


def dd_pulse_steps(
    duration_cc: int, sequence: str, tau_cc: int, pi_length_cc: int
) -> Optional[List[tuple]]:
    """Plan a DD train filling exactly ``duration_cc`` clock cycles, or None if not even one block fits.

    Pulses are 2 tau_cc + pi_length_cc apart: tau_cc - P - 2 tau_cc - P - ... - P - tau_cc for as many whole blocks as
    fit. The rest of the window is split between the two end waits. Returns a list of ("wait", cc) and
    ("play", operation, phase_deg) steps whose durations add up to duration_cc.
    """
    seq = get_dd_sequence(sequence)
    if tau_cc < MIN_WAIT_CC:
        raise ValueError(
            f"tau must be at least {4 * MIN_WAIT_CC} ns (pulses 2 tau apart), got {4 * tau_cc} ns."
        )
    block_cc = seq.pulses_per_block * (2 * tau_cc + pi_length_cc)
    n_blocks = duration_cc // block_cc
    if n_blocks == 0:
        return None
    rest = duration_cc - n_blocks * block_cc
    pad_start, pad_end = rest // 2, rest - rest // 2
    train = seq.pulse_train(n_blocks * seq.pulses_per_block)
    steps = []
    for i, (operation, phase) in enumerate(train):
        steps.append(("wait", tau_cc + pad_start if i == 0 else 2 * tau_cc))
        steps.append(("play", operation, phase))
    steps.append(("wait", tau_cc + pad_end))
    return steps


def _other_channel_names(qubit) -> List[str]:
    return [ch.name for ch in qubit.channels.values() if ch is not qubit.xy]


def play_dd(
    qubit,
    duration_cc: int,
    sequence: str,
    tau: Optional[float],
    pulse_names: Optional[Dict[str, str]] = None,
    strict: bool = True,
) -> None:
    """Pulsed DD on ``qubit.xy`` for ``duration_cc`` clock cycles; the qubit's other channels wait.

    Args:
        qubit: The transmon.
        duration_cc: Idle window in clock cycles (4 ns), a Python int.
        sequence: "CPMG", "XY4", "XY8" or "XY16".
        tau: Pulse half-spacing in s (rounded to the 4 ns clock). None waits instead.
        pulse_names: Maps the sequence's "x180"/"y180" to the qubit's operations (default: the same names).
        strict: Play the train under strict timing, so no gaps are added between pulses.
    """
    duration_cc = int(duration_cc)
    steps = None
    if tau is not None:
        names = {"x180": "x180", "y180": "y180", **(pulse_names or {})}
        pi_length_ns = int(qubit.xy.operations[names["x180"]].length)
        if pi_length_ns % 4:
            raise ValueError(
                f"{qubit.name}: the pi pulse length ({pi_length_ns} ns) must be a multiple of 4 ns."
            )
        steps = dd_pulse_steps(duration_cc, sequence, int(round(tau * 1e9 / 4)), pi_length_ns // 4)
    if steps is None:
        qubit.wait(duration_cc)
        return
    others = _other_channel_names(qubit)
    if others:
        wait(duration_cc, *others)
    with strict_timing_() if strict else nullcontext():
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


LOCK_PHASE = {"x": 0.0, "y": 0.25}  # in units of 2 pi


def play_dd_cw(
    qubit,
    duration_cc: int,
    operation: str = "dd_cw",
    lock_axis: str = "y",
    rotary_echo: bool = True,
) -> None:
    """Continuous DD (spin lock) on ``qubit.xy`` for ``duration_cc`` clock cycles; the qubit's other channels wait.

    The constant ``operation`` is stretched to the window, along ``lock_axis``; with ``rotary_echo`` its phase is
    flipped by 180 deg halfway (two halves differing by at most one clock cycle). Without the operation, or for a
    window too short for the pulse(s), it waits instead.
    """
    duration_cc = int(duration_cc)
    if lock_axis not in LOCK_PHASE:
        raise ValueError(f"lock_axis must be one of {list(LOCK_PHASE)}, got {lock_axis!r}.")
    n_parts = 2 if rotary_echo else 1
    if operation not in qubit.xy.operations or duration_cc < n_parts * MIN_WAIT_CC:
        qubit.wait(duration_cc)
        return
    others = _other_channel_names(qubit)
    if others:
        wait(duration_cc, *others)
    phase = LOCK_PHASE[lock_axis]
    if phase:
        qubit.xy.frame_rotation_2pi(phase)
    if rotary_echo:
        first = duration_cc // 2
        qubit.xy.play(operation, duration=first)
        qubit.xy.frame_rotation_2pi(0.5)
        qubit.xy.play(operation, duration=duration_cc - first)
        qubit.xy.frame_rotation_2pi(-0.5)
    else:
        qubit.xy.play(operation, duration=duration_cc)
    if phase:
        qubit.xy.frame_rotation_2pi(-phase)


@quam_dataclass
class DDMacro(QubitMacro):
    """Pulsed dynamical decoupling during an idle window. Stored as ``qubit.macros["dd"]``.

    ``apply(duration)`` replaces ``delay``: it fills ``duration`` clock cycles (4 ns) with whole blocks of
    ``sequence`` at half-spacing ``tau`` and splits the rest between the two ends. Its coherence is ``qubit.T2dd``.

    Attributes:
        sequence (str): "CPMG", "XY4", "XY8" or "XY16". Default is "XY4" (robust to pulse errors for any state).
        tau (float): Pulse half-spacing in s; pi pulses are 2 tau + t_pi apart. None (not calibrated) waits instead.
        pi_pulse (str): The qubit.xy operation used for X pi pulses. Default is "x180".
        pi_pulse_y (str): The qubit.xy operation used for Y pi pulses. Default is "y180".
        strict (bool): Play the train under strict timing. Default is True.
    """

    sequence: str = "XY4"
    tau: float = None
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
    refocused.

    Attributes:
        operation (str): Constant-envelope qubit.xy operation stretched over the window. Default is "dd_cw".
        rabi_frequency (float): Rabi frequency of that drive in Hz, for reference (set by the calibration).
        lock_axis (str): "x" or "y". Default is "y".
        rotary_echo (bool): Flip the drive phase by 180 deg halfway. Default is True.
    """

    operation: str = "dd_cw"
    rabi_frequency: float = None
    lock_axis: str = "y"
    rotary_echo: bool = True

    def apply(self, duration: int, **kwargs) -> None:
        play_dd_cw(self.qubit, duration, self.operation, self.lock_axis, self.rotary_echo)
