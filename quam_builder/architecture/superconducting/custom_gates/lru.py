"""Microwave f-LRU (leakage reduction unit) gate for transmons.

An f-LRU returns a transmon leaked to |f> to the computational subspace. A pump on ``qubit.lru``
drives |f0> -> |g1> (transmon level, resonator photon number) at f_02 - f_r; the resonator photon
then decays at rate kappa and the qubit ends in |g0>.

The pump Stark-shifts the qubit while it plays, so ``LruMacro`` cancels the resulting phase with a
virtual Z on ``qubit.xy`` after the pump.
"""

from qm.qua import align
from quam.components.macro import QubitMacro
from quam.core import quam_dataclass

__all__ = [
    "LRU_OPERATION",
    "LRU_UPCONVERTER",
    "LruMacro",
    "lru_wait_ns",
    "play_lru",
    "validate_lru_qubits",
]

#: Upconverter of the qubit drive port that usually carries the LRU pump.
LRU_UPCONVERTER = 2

#: Name of the LRU pulse on ``qubit.lru``.
LRU_OPERATION = "lru"

#: Shortest wait QUA plays, in ns (4 clock cycles).
MIN_WAIT_NS = 16


def lru_wait_ns(qubit, wait_ns=None) -> int:
    """Wait after the pump as it is played, in ns: ``wait_ns``, or the resonator ``depletion_time`` when None.

    The wait lets the photon the pump leaves in the resonator decay before the next gate or the readout.
    It is rounded down to the 4 ns clock, and a wait under ``MIN_WAIT_NS`` is not played (0 is returned).

    Raises:
        ValueError: if ``wait_ns`` is None and the resonator has no ``depletion_time``.
    """
    if wait_ns is None:
        wait_ns = qubit.resonator.depletion_time
        if wait_ns is None:
            raise ValueError(
                f"{qubit.name}: resonator.depletion_time is None; set it or give "
                "LruMacro.wait_after_ns."
            )
    wait_ns = int(wait_ns) // 4 * 4
    return wait_ns if wait_ns >= MIN_WAIT_NS else 0


def play_lru(
    qubit, operation: str = LRU_OPERATION, phase_shift=None, amplitude_scale=None, wait_ns=None
) -> None:
    """Play the f-LRU pump of ``qubit``, wait for the resonator to empty, then rotate the qubit drive
    frame by ``phase_shift``.

    The pump is its own element, so it is aligned with the qubit drive before the pulse and after the
    wait; pulses on ``qubit.xy`` then never overlap it.

    Args:
        qubit: A qubit with an ``lru`` channel.
        operation: The pump pulse on ``qubit.lru``.
        phase_shift: Virtual Z on ``qubit.xy`` after the pump, in units of 2 pi; a float or a QUA
            expression. None or 0 plays no frame rotation.
        amplitude_scale: Optional factor on the pump amplitude; 0 plays the slot with no pump (a control).
        wait_ns: Wait after the pump, in ns; None waits the resonator ``depletion_time`` (see ``lru_wait_ns``).
    """
    align(qubit.xy.name, qubit.lru.name)
    qubit.lru.play(operation, amplitude_scale=amplitude_scale)
    wait = lru_wait_ns(qubit, wait_ns)
    if wait:
        qubit.lru.wait(wait // 4)  # clock cycles
    align(qubit.xy.name, qubit.lru.name)
    if phase_shift is not None and not (
        isinstance(phase_shift, (int, float)) and abs(phase_shift) < 1e-6
    ):
        qubit.xy.frame_rotation_2pi(phase_shift)


@quam_dataclass
class LruMacro(QubitMacro):
    """The f-LRU as a gate: the pump on ``qubit.lru``, a wait for the resonator to empty, then a virtual Z
    on ``qubit.xy``.

    Stored as ``qubit.macros["lru"]``.

    Attributes:
        operation (str): Pump pulse on ``qubit.lru``.
        phase_shift (float): Virtual Z applied to the qubit drive after the pump, in units of 2 pi;
            cancels the qubit phase the pump leaves (mostly its AC Stark shift).
        wait_after_ns (int): Wait after the pump, in ns, so the photon a removed leakage leaves in the
            resonator does not dephase the next gates. None waits the resonator ``depletion_time``;
            0 plays no wait.
    """

    operation: str = LRU_OPERATION
    phase_shift: float = 0.0
    wait_after_ns: int = None

    def apply(self, phase_shift=None, **kwargs) -> None:
        """Play the pump and the wait, then the virtual Z: ``phase_shift`` if given (float or QUA
        expression), else the stored one."""
        play_lru(
            self.qubit,
            self.operation,
            self.phase_shift if phase_shift is None else phase_shift,
            wait_ns=self.wait_after_ns,
        )

    @property
    def inferred_duration(self) -> float:
        """Pump duration plus the wait after it, in seconds."""
        pump_ns = self.qubit.lru.operations[self.operation].length
        return (pump_ns + lru_wait_ns(self.qubit, self.wait_after_ns)) * 1e-9


def validate_lru_qubits(qubits) -> None:
    """Raise if a qubit has no stored f-LRU pump.

    Raises:
        ValueError: for a qubit with no ``lru`` channel or no ``LRU_OPERATION`` pulse on it.
    """
    missing = [
        q.name
        for q in qubits
        if getattr(q, "lru", None) is None or LRU_OPERATION not in q.lru.operations
    ]
    if missing:
        raise ValueError(f"No f-LRU pump stored for {', '.join(missing)}: calibrate the LRU first.")
