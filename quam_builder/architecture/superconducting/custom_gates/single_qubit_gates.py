from typing import Literal, Optional, Union

from qm.qua import assign, declare, fixed, save, wait
from quam.components.macro import QubitMacro
from quam.components.pulses import Pulse, ReadoutPulse
from quam.core import quam_dataclass
from quam.utils.qua_types import QuaVariableBool, StreamType
from quam_builder.architecture.superconducting.components.readout_resonator import (
    ReadoutResonatorIQ,
)
from quam_builder.architecture.superconducting.components.hmm_active_reset import (
    HMM_RESET_TYPE,
    validate_hmm_reset_parameters,
)
from quam_builder.architecture.superconducting.custom_gates.flux_tunable_transmon_pair.utils import (
    get_pulse,
    get_pulse_name,
)
from quam_builder.architecture.superconducting.qubit import AnyTransmon


@quam_dataclass
class MeasureMacro(QubitMacro):
    """
    Macro for measuring a qubit.
    """

    pulse: Union[ReadoutPulse, str] = "readout"

    def apply(self, **kwargs) -> QuaVariableBool:

        pulse = get_pulse(self.pulse, self.qubit)
        resonator: ReadoutResonatorIQ = self.qubit.resonator

        qua_vars = kwargs.get("qua_vars", (declare(fixed), declare(fixed)))
        I, Q = qua_vars
        state: QuaVariableBool = kwargs.get("state", declare(bool))
        stream_I: Optional[StreamType] = kwargs.get("stream_I", None)
        stream_Q: Optional[StreamType] = kwargs.get("stream_Q", None)

        resonator.measure(get_pulse_name(pulse), qua_vars=(I, Q))
        wait(resonator.depletion_time // 4, resonator.name)
        assign(state, I > pulse.threshold)
        if stream_I is not None:
            save(I, stream_I)
        if stream_Q is not None:
            save(Q, stream_Q)

        return state

    @property
    def inferred_duration(self) -> float:
        readout_pulse: ReadoutPulse = (
            self.pulse
            if isinstance(self.pulse, ReadoutPulse)
            else get_pulse(self.pulse, self.qubit)
        )
        return readout_pulse.length * 1e-9


@quam_dataclass
class ResetMacro(QubitMacro):
    """
    Macro for resetting a qubit.

    For ``reset_type="active"``, ``max_attempts`` is forwarded to
    :meth:`~BaseTransmon.reset_qubit_active`. Use ``max_attempts=1`` for a
    single-shot active reset (one measure-and-conditional-pi cycle, no retry
    loop).

    For ``reset_type="active_gef"``, ``max_attempts`` is forwarded to
    :meth:`~BaseTransmon.reset_qubit_active_gef`. The macro always passes
    ``readout_pulse`` explicitly, so the ``"readout_GEF"`` default of
    ``reset_qubit_active_gef`` does not apply here: set
    ``readout_pulse="readout_GEF"`` (or another GEF readout pulse) yourself.
    """

    reset_type: Literal["thermalize", "active", "active_gef"] = "active"
    pi_pulse: Union[Pulse, str] = "x180"
    readout_pulse: Union[ReadoutPulse, str] = "readout"
    pi_12_pulse: Optional[Union[Pulse, str]] = None
    max_attempts: int = 5

    def __post_init__(self) -> None:
        if (
            not isinstance(self.max_attempts, int)
            or isinstance(self.max_attempts, bool)
            or self.max_attempts < 1
        ):
            raise ValueError("max_attempts must be a strictly positive integer")

    def apply(self, **kwargs) -> None:

        qubit: AnyTransmon = self.qubit
        pi_pulse = get_pulse(self.pi_pulse, self.qubit)
        pi_12_pulse = (
            get_pulse(self.pi_12_pulse, self.qubit) if self.pi_12_pulse is not None else None
        )
        readout_pulse = get_pulse(self.readout_pulse, self.qubit)
        if self.reset_type == "thermalize":
            qubit.reset_qubit_thermal()
        elif self.reset_type == "active":
            qubit.reset_qubit_active(
                kwargs.get("save_qua_var", None),
                pi_pulse_name=get_pulse_name(pi_pulse),
                readout_pulse_name=get_pulse_name(readout_pulse),
                max_attempts=self.max_attempts,
            )
        elif self.reset_type == "active_gef":
            if pi_12_pulse is None:
                raise ValueError("pi_12_pulse is required for active_gef reset")
            qubit.reset_qubit_active_gef(
                readout_pulse_name=get_pulse_name(readout_pulse),
                pi_01_pulse_name=get_pulse_name(pi_pulse),
                pi_12_pulse_name=get_pulse_name(pi_12_pulse),
                max_attempts=self.max_attempts,
            )

    @property
    def inferred_duration(self) -> float:
        """
        This property is used to get the duration of the reset macro (in seconds).
        We provide here a worst case estimate of the duration for the case where the reset is active.
        For the case where the reset is thermalize, we return the thermalization time of the qubit.
        When ``max_attempts`` is ``1`` (single-shot active reset), the estimate uses one
        measure-and-pulse cycle.
        """
        if self.reset_type == "active":
            pi_pulse_duration = get_pulse(self.pi_pulse, self.qubit).length
            readout_pulse_duration = get_pulse(self.readout_pulse, self.qubit).length
            return (
                (pi_pulse_duration + readout_pulse_duration) * self.max_attempts * 1e-9
            )  # convert to seconds
        elif self.reset_type == "thermalize":
            return self.qubit.thermalization_time * 1e-9  # convert to seconds
        else:  # active_gef
            raise ValueError(f"Reset type {self.reset_type} is not supported")


# The HmmResetMacro fields that are passed to BaseTransmon.reset_qubit_active_hmm unchanged.
HMM_RESET_FIELDS = (
    "max_attempts",
    "dead_time",
    "L_min",
    "L_max",
    "L_clip",
    "use_L_clip",
    "L_init",
    "L_flip",
    "L_stop",
)


@quam_dataclass
class HmmResetMacro(ResetMacro):
    """
    Macro for the HMM active reset: :meth:`~BaseTransmon.reset_qubit_active_hmm` with the
    calibrated filter parameters stored here.

    ``pi_pulse``, ``readout_pulse`` and ``max_attempts`` (the step limit) are inherited from
    :class:`ResetMacro`; ``pi_12_pulse`` is not used. ``dead_time`` and the ``L_*`` fields are
    described in :meth:`~BaseTransmon.reset_qubit_active_hmm`. The blob statistics ``mu_g``,
    ``mu_e`` and ``sigma`` are read from ``readout_pulse`` (for now only ``DrachmaReadoutPulse``
    has them).

    Store it as ``qubit.macros["reset_active_hmm"]`` (``HMM_RESET_MACRO_NAME``): there its
    parameters are also used by ``qubit.reset("active_hmm")``, so code that selects the reset by
    ``reset_type`` runs the calibrated HMM reset. ``qubit.macros["reset"]`` is left to the default
    reset.

    The parameters are validated when the macro is created; the blob statistics are checked when
    the QUA program is built.
    """

    reset_type: Literal["active_hmm"] = "active_hmm"  # type: ignore[assignment]
    dead_time: int = 400
    L_min: float = -4.0
    L_max: float = 7.5
    L_clip: Optional[float] = None
    use_L_clip: bool = False
    L_init: float = 0.0
    L_flip: float = -2.0
    L_stop: float = 4.5

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.reset_type != HMM_RESET_TYPE:
            raise ValueError(
                f"HmmResetMacro only performs the HMM active reset, so reset_type must be "
                f"{HMM_RESET_TYPE!r}, got {self.reset_type!r}. Use ResetMacro for other reset types."
            )
        validate_hmm_reset_parameters(
            **{name: getattr(self, name) for name in HMM_RESET_FIELDS},
            label="HmmResetMacro",
        )

    def hmm_reset_kwargs(self) -> dict:
        """The keyword arguments of :meth:`~BaseTransmon.reset_qubit_active_hmm` for this macro."""
        return {
            "pi_pulse_name": get_pulse_name(get_pulse(self.pi_pulse, self.qubit)),
            "readout_pulse_name": get_pulse_name(get_pulse(self.readout_pulse, self.qubit)),
            **{name: getattr(self, name) for name in HMM_RESET_FIELDS},
        }

    def apply(self, **kwargs) -> None:
        self.qubit.reset_qubit_active_hmm(
            kwargs.get("save_qua_var", None), **self.hmm_reset_kwargs()
        )

    @property
    def inferred_duration(self) -> float:
        """
        Worst-case duration of the reset (in seconds): ``max_attempts`` steps of a readout,
        ``dead_time`` and a pi pulse. A conditional pi pulse takes its full length even when it
        is not played.
        """
        pi_pulse_duration = get_pulse(self.pi_pulse, self.qubit).length
        readout_pulse_duration = get_pulse(self.readout_pulse, self.qubit).length
        step_duration = pi_pulse_duration + readout_pulse_duration + self.dead_time
        return step_duration * self.max_attempts * 1e-9  # convert to seconds


@quam_dataclass
class VirtualZMacro(QubitMacro):
    """
    Macro for applying a virtual Z gate to a qubit.
    """

    def apply(self, angle: float, **kwargs) -> None:
        qubit: AnyTransmon = self.qubit
        qubit.xy.frame_rotation(-angle)

    def __post_init__(self) -> None:
        self.fidelity = 1.0  # Virtual Z gate is assumed to be perfect

    @property
    def inferred_duration(self) -> float:
        return 0.0  # Virtual Z gate is assumed to be instantaneous


@quam_dataclass
class DelayMacro(QubitMacro):
    """
    Macro for delaying a qubit.
    """

    def apply(self, duration: int, **kwargs) -> None:
        qubit: AnyTransmon = self.qubit
        qubit.wait(duration)


@quam_dataclass
class IdMacro(QubitMacro):
    """
    Macro for applying an identity operation to a qubit.
    In QUA, we assimilate it to an align statement across all the channels of the qubit.
    """

    def apply(self, **kwargs) -> None:
        qubit: AnyTransmon = self.qubit
        qubit.align()

    @property
    def inferred_duration(self) -> float:
        return 0.0  # Identity operation is assumed to be instantaneous

    def __post_init__(self) -> None:
        self.fidelity = 1.0  # Identity operation is assumed to be perfect
