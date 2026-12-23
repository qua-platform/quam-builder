from dataclasses import field
from logging import getLogger
from typing import Any, Callable, Dict, Literal, Optional, Tuple, Union

from qm import QuantumMachine, logger
from qm.octave.octave_mixer_calibration import MixerCalibrationResults
from qm.qua import (
    Cast,
    Math,
    StreamType,
    Util,
    assign,
    declare,
    fixed,
    if_,
    save,
    update_frequency,
    wait,
    while_,
)
from qm.qua.type_hints import QuaVariable
from quam.components.quantum_components import Qubit
from quam.core import quam_dataclass
from quam_builder.architecture.superconducting.components.hmm_active_reset import (
    HMM_RESET_MACRO_NAME,
    HMM_RESET_TYPE,
    hmm_reset_constants,
    update_hmm_belief,
)
from quam_builder.architecture.superconducting.components.readout_resonator import (
    ReadoutResonatorIQ,
    ReadoutResonatorMW,
)
from quam_builder.architecture.superconducting.components.xy_drive import (
    XYDriveIQ,
    XYDriveMW,
)

__all__ = ["BaseTransmon"]


@quam_dataclass
class BaseTransmon(Qubit):
    """
    Example QUAM component for a transmon qubit.

    Attributes:
        id (Union[int, str]): The id of the Transmon, used to generate the name.
            Can be a string, or an integer in which case it will add `Channel._default_label`.
        xy (Union[MWChannel, IQChannel]): The xy drive component.
        resonator (Union[ReadoutResonatorIQ, ReadoutResonatorMW]): The readout resonator component.
        lru (XYDriveMW): Optional f-LRU (leakage reduction unit) pump driving |f0> -> |g1>, usually on the
            second upconverter of the xy port. Played by ``LruMacro``. Default is None.
        f_01 (float): The 0-1 transition frequency in Hz. Default is None.
        f_12 (float): The 1-2 transition frequency in Hz. Default is None.
        anharmonicity (int): The transmon anharmonicity in Hz. Default is None.
        T1 (float): The transmon T1 in seconds. Default is None.
        T2ramsey (float): The transmon T2* in seconds.
        T2echo (float): The transmon T2 in seconds.
        T2dd (float): Coherence time in s while idling under pulsed dynamical decoupling (``macros["dd_pulsed"]``):
            the state-averaged decay time, 2 / (1/T2_parallel + 1/T2_perpendicular) for states parallel and
            perpendicular to the pulse axis, at the macro's sequence and tau. Default is None.
        T2dd_cw (float): Coherence time in s while idling under continuous dynamical decoupling, i.e. spin
            locking (``macros["dd_cw"]``): the same state average, at the macro's drive. The parallel-state value
            alone is T1rho. Default is None.
        thermalization_time_factor (int): Thermalization time in units of T1. Default is 5.
        sigma_time_factor (int): Sigma time factor for pulse shaping. Default is 5.
        GEF_frequency_shift (int): The frequency shift for the GEF states. Default is None.
        chi (float): The dispersive shift in Hz. Default is None.
        grid_location (str): Qubit location in the plot grid as "column, row".
        gate_fidelity (Dict[str, Any]): Collection of single qubit gate fidelity.
        extras (Dict[str, Any]): Additional attributes for the transmon.

    Methods:
        name: Returns the name of the transmon.
        inferred_f_12: Returns the 0-2 (e-f) transition frequency in Hz, derived from f_01 and anharmonicity.
        inferred_anharmonicity: Returns the transmon anharmonicity in Hz, derived from f_01 and f_12.
        sigma: Returns the sigma value for a given pulse.
        thermalization_time: Returns the transmon thermalization time in ns.
        calibrate_octave: Calibrates the Octave channels (xy and resonator) linked to this transmon.
        set_gate_shape: Sets the shape of the single qubit gates.
        readout_state: Performs a readout of the qubit state using the specified pulse.
        reset_qubit: Reset the qubit to the ground state ('g') with the specified method.
        reset_qubit_thermal: Reset the qubit to the ground state ('g') using thermalization.
        reset_qubit_active: Reset the qubit to the ground state ('g') using active reset.
        reset_qubit_active_gef: Reset the qubit to the ground state ('g') using active reset with GEF state readout.
        readout_state_gef: Perform a GEF state readout using the specified pulse and update the state variable.
    """

    id: Union[int, str]

    xy: Union[XYDriveIQ, XYDriveMW] = None
    resonator: Union[ReadoutResonatorIQ, ReadoutResonatorMW] = None
    lru: XYDriveMW = None

    f_01: float = None
    f_12: float = None
    anharmonicity: float = None

    T1: float = None
    T2ramsey: float = None
    T2echo: float = None
    T2dd: float = None
    T2dd_cw: float = None
    thermalization_time_factor: int = 5
    sigma_time_factor: int = 5

    GEF_frequency_shift: int = None
    chi: float = None
    grid_location: str = None
    gate_fidelity: Dict[str, Any] = field(default_factory=dict)
    extras: Dict[str, Any] = field(default_factory=dict)

    @property
    def inferred_f_12(self) -> float:
        """The 0-2 (e-f) transition frequency in Hz, derived from f_01 and anharmonicity"""
        name = getattr(self, "name", self.__class__.__name__)
        if not isinstance(self.f_01, (float, int)):
            raise AttributeError(
                f"Error inferring f_12 for channel {name}: {self.f_01=} is not a number"
            )
        if not isinstance(self.anharmonicity, (float, int)):
            raise AttributeError(
                f"Error inferring f_12 for channel {name}: {self.anharmonicity=} is not a number"
            )
        return self.f_01 + self.anharmonicity

    @property
    def inferred_anharmonicity(self) -> float:
        """The transmon anharmonicity in Hz, derived from f_01 and f_12."""
        name = getattr(self, "name", self.__class__.__name__)
        if not isinstance(self.f_01, (float, int)):
            raise AttributeError(
                f"Error inferring anharmonicity for channel {name}: {self.f_01=} is not a number"
            )
        if not isinstance(self.f_12, (float, int)):
            raise AttributeError(
                f"Error inferring anharmonicity for channel {name}: {self.f_12=} is not a number"
            )
        return self.f_12 - self.f_01

    @property
    def thermalization_time(self):
        """The transmon thermalization time in ns."""
        default_thermalization_time = int(100e3)
        if self.T1 is None:
            return default_thermalization_time
        thermalize_time = int(self.thermalization_time_factor * self.T1 * 1e9 / 4) * 4
        return max(thermalize_time, default_thermalization_time)

    def calibrate_octave(
        self,
        QM: QuantumMachine,
        calibrate_drive: bool = True,
        calibrate_resonator: bool = True,
    ) -> Tuple[Union[None, MixerCalibrationResults], Union[None, MixerCalibrationResults]]:
        """Calibrate the Octave channels (xy and resonator) linked to this transmon for the LO frequency, intermediate
        frequency and Octave gain as defined in the state.

        Args:
            QM (QuantumMachine): the running quantum machine.
            calibrate_drive (bool): flag to calibrate xy line.
            calibrate_resonator (bool): flag to calibrate the resonator line.

        Return:
            The Octave calibration results as (resonator, xy_drive)
        """
        if calibrate_resonator and self.resonator is not None:
            if hasattr(self.resonator, "frequency_converter_up"):
                logger.info(f"Calibrating {self.resonator.name}")
                resonator_calibration_output = QM.calibrate_element(
                    self.resonator.name,
                    {
                        self.resonator.frequency_converter_up.LO_frequency: (
                            self.resonator.intermediate_frequency,
                        )
                    },
                )
            else:
                raise RuntimeError(
                    f"{self.resonator.name} doesn't have a 'frequency_converter_up' attribute, it is thus most likely "
                    "not connected to an Octave."
                )
        else:
            resonator_calibration_output = None

        if calibrate_drive and self.xy is not None:
            if hasattr(self.xy, "frequency_converter_up"):
                logger.info(f"Calibrating {self.xy.name}")
                xy_drive_calibration_output = QM.calibrate_element(
                    self.xy.name,
                    {
                        self.xy.frequency_converter_up.LO_frequency: (
                            self.xy.intermediate_frequency,
                        )
                    },
                )
            else:
                raise RuntimeError(
                    f"{self.xy.name} doesn't have a 'frequency_converter_up' attribute, it is thus most likely not "
                    "connected to an Octave."
                )
        else:
            xy_drive_calibration_output = None
        return resonator_calibration_output, xy_drive_calibration_output

    def set_gate_shape(self, gate_shape: str) -> None:
        """Set the shape fo the single qubit gates defined as ["x180", "x90" "-x90", "y180", "y90", "-y90"]"""
        for gate in ["x180", "x90", "-x90", "y180", "y90", "-y90"]:
            if f"{gate}_{gate_shape}" in self.xy.operations:
                self.xy.operations[gate] = f"#./{gate}_{gate_shape}"
            else:
                raise AttributeError(
                    f"The gate '{gate}_{gate_shape}' is not part of the existing operations for {self.xy.name} --> {self.xy.operations.keys()}."
                )

    def readout_state(self, state, pulse_name: str = "readout", threshold: Optional[float] = None):
        """
        Perform a readout of the qubit state using the specified pulse.

        This function measures the qubit state using the specified readout pulse and assigns the result to the given state variable.
        If no threshold is provided, the default threshold for the specified pulse is used.

        Args:
            state: The variable to assign the readout result to.
            pulse_name (str): The name of the readout pulse to use. Default is "readout".
            threshold (float, optional): The threshold value for the readout. If None, the default threshold for the pulse is used.

        Returns:
            None

        The function declares fixed variables I and Q, measures the qubit state using the specified pulse, and assigns the result to the state variable based on the threshold.
        It then waits for the resonator depletion time.
        """
        I = declare(fixed)
        Q = declare(fixed)
        if threshold is None:
            threshold = self.resonator.operations[pulse_name].threshold
        self.resonator.measure(pulse_name, qua_vars=(I, Q))
        assign(state, Cast.to_int(I > threshold))
        wait(self.resonator.depletion_time // 4, self.resonator.name)

    def reset(
        self,
        reset_type: Literal["thermal", "active", "active_gef", "active_hmm"] = "thermal",
        simulate: bool = False,
        log_callable: Optional[Callable] = None,
        **kwargs,
    ):
        """
        Reset the qubit with the specified method.

        This function resets the qubit using the specified method: thermal reset, active reset, active GEF reset,
        or HMM active reset.
        When simulating the QUA program, the qubit reset is skipped to save simulated samples.

        Args:
            reset_type (Literal["thermal", "active", "active_gef", "active_hmm"]): The type of reset to perform.
                Default is "thermal".
            simulate (bool): If True, the qubit reset is skipped for simulation purposes. Default is False.
            log_callable (optional): Logger instance to log warnings. If None, a default logger is used.
            **kwargs: Additional keyword arguments passed to the active reset methods.
                For ``reset_type="active"``, ``max_attempts=1`` selects a single-shot
                active reset (one measure-and-conditional-pi cycle, no retry loop).
                For ``reset_type="active_hmm"``, see :meth:`reset_qubit_active_hmm`. The parameters
                not given here are taken from ``self.macros["reset_active_hmm"]``
                (``HMM_RESET_MACRO_NAME``) when it is an ``HmmResetMacro``, so the calibrated
                values are used; otherwise the defaults of :meth:`reset_qubit_active_hmm` are
                used, with a warning.

        Returns:
            None

        Raises:
            Warning: If the function is called in simulation mode, a warning is issued indicating
                     that the qubit reset has been skipped.
        """
        if not simulate:
            if reset_type == "thermal":
                self.reset_qubit_thermal()
            elif reset_type == "active":
                self.reset_qubit_active(**kwargs)
            elif reset_type == "active_gef":
                self.reset_qubit_active_gef(**kwargs)
            elif reset_type == HMM_RESET_TYPE:
                self.reset_qubit_active_hmm(**self._active_hmm_reset_kwargs(kwargs, log_callable))
        else:
            if log_callable is None:
                log_callable = getLogger(__name__).warning
            log_callable("For simulating the QUA program, the qubit reset has been skipped.")

    def _active_hmm_reset_kwargs(
        self, kwargs: Dict[str, Any], log_callable: Optional[Callable] = None
    ) -> Dict[str, Any]:
        """The arguments of :meth:`reset_qubit_active_hmm` for :meth:`reset`: ``kwargs`` on top of
        the parameters of ``self.macros[HMM_RESET_MACRO_NAME]`` when it is an ``HmmResetMacro``."""
        # Imported here: the custom gates import the qubit classes.
        from quam_builder.architecture.superconducting.custom_gates.single_qubit_gates import (
            HMM_RESET_FIELDS,
            HmmResetMacro,
        )

        macro = self.macros.get(HMM_RESET_MACRO_NAME)
        if isinstance(macro, HmmResetMacro):
            return {**macro.hmm_reset_kwargs(), **kwargs}
        defaulted = [name for name in HMM_RESET_FIELDS if name not in kwargs]
        if defaulted:
            if log_callable is None:
                log_callable = getLogger(__name__).warning
            log_callable(
                f"{self.name}: reset({HMM_RESET_TYPE!r}) found no HmmResetMacro in "
                f"macros[{HMM_RESET_MACRO_NAME!r}], so "
                f"{', '.join(defaulted)} use the defaults of reset_qubit_active_hmm, not "
                "calibrated values."
            )
        return kwargs

    def reset_qubit_thermal(self):
        """
        Perform a thermal reset of the qubit.

        This function waits for a duration specified by the thermalization time
        to allow the qubit to return to its ground state through natural thermal
        relaxation.
        """
        self.wait(self.thermalization_time // 4)

    def reset_qubit_active(
        self,
        save_qua_var: Optional[StreamType] = None,
        pi_pulse_name: str = "x180",
        readout_pulse_name: str = "readout",
        max_attempts: int = 15,
    ):
        """
        Perform an active reset of the qubit.

        Measures the qubit state and applies a conditional pi pulse. When
        ``max_attempts > 1``, this measure-and-pulse cycle is repeated in a
        ``while_`` loop until the qubit is in the ground state or the attempt
        limit is reached. When ``max_attempts`` is ``1``, only a single
        measure-and-conditional-pi cycle is emitted (no ``while_`` loop), which
        avoids the extra QUA complexity of iterative active reset.

        Args:
            save_qua_var (Optional[StreamType]): The QUA variable to save the number of
                attempts to. Ignored when ``max_attempts`` is ``1`` (no attempt counter
                is declared).
            pi_pulse_name (str): The name of the pi pulse to use for the reset. Default is "x180".
            readout_pulse_name (str): The name of the readout pulse to use for measuring the qubit state. Default is "readout".
            max_attempts (int): Maximum number of reset attempts. Default is 15.
                Must be a strictly positive integer. Use ``1`` for a single-shot active
                reset with no retry loop.

        Returns:
            None

        The function measures the qubit state using the specified readout pulse and
        applies a pi pulse if the qubit is not in the ground state. For
        ``max_attempts > 1``, this process is repeated until the qubit is in the
        ground state or the maximum number of attempts is reached. If
        ``save_qua_var`` is provided and ``max_attempts > 1``, the number of
        attempts is saved to this variable.
        """

        pulse = self.resonator.operations[readout_pulse_name]

        I = declare(fixed)
        Q = declare(fixed)
        state = declare(bool)
        self.align()
        self.resonator.measure(readout_pulse_name, qua_vars=(I, Q))
        assign(state, I > pulse.threshold)
        wait(self.resonator.depletion_time // 2, self.resonator.name)
        self.xy.play(pi_pulse_name, condition=state)
        if max_attempts > 1:
            attempts = declare(int, value=1)
            assign(attempts, 1)
            with while_((I > pulse.rus_exit_threshold) & (attempts < max_attempts)):
                self.xy.align(self.resonator.name)
                self.resonator.measure(readout_pulse_name, qua_vars=(I, Q))
                assign(state, I > pulse.threshold)
                wait(self.resonator.depletion_time // 2, self.resonator.name)
                self.xy.play(pi_pulse_name, condition=state)
                self.xy.align(self.resonator.name)
                assign(attempts, attempts + 1)
            if save_qua_var is not None:
                save(attempts, save_qua_var)
        wait(500, self.xy.name)
        self.xy.align(self.resonator.name)

    def reset_qubit_active_hmm(
        self,
        save_qua_var: Optional[StreamType] = None,
        pi_pulse_name: str = "x180",
        readout_pulse_name: str = "readout",
        max_attempts: int = 5,
        dead_time: int = 400,
        L_min: float = -4.0,
        L_max: float = 7.5,
        L_clip: Optional[float] = None,
        use_L_clip: bool = False,
        L_init: float = 0.0,
        L_flip: float = -2.0,
        L_stop: float = 4.5,
    ):
        """
        Reset the qubit to the ground state ('g') with a real-time HMM belief filter.

        The belief L = ln P(g)/P(e) starts at ``L_init``. Until L reaches ``L_stop`` or
        ``max_attempts`` measurements have been made, the qubit is measured, the resonator waits
        ``dead_time``, L is updated with the clamped Gaussian log-likelihood ratio of I, and if
        L < ``L_flip`` an x180 is played and L is negated.

        Every step takes the same time whether or not it flips: a conditional ``play`` always
        takes the full pulse length on ``xy`` (it plays zeros when the condition is False). So
        consecutive measurements start ``t_readout + dead_time + t_pi`` apart, where ``t_pi`` is
        the length of ``pi_pulse_name``, and the HMM parameters (blob statistics and ``L_*``)
        must be calibrated at that same interval.

        The blob statistics ``mu_g``, ``mu_e`` and ``sigma`` are read from the readout pulse (for
        now only :class:`DrachmaReadoutPulse` has them). The other parameters are arguments here
        and fields of ``HmmResetMacro``, which forwards them. :meth:`reset` with
        ``reset_type="active_hmm"`` takes them from ``self.macros["reset_active_hmm"]`` when it is
        an ``HmmResetMacro``.

        Args:
            save_qua_var (Optional[StreamType]): Stream to save the number of measurements to.
            pi_pulse_name (str): The name of the pi pulse to use for the reset. Default is "x180".
            readout_pulse_name (str): The name of the readout pulse, which carries ``mu_g``,
                ``mu_e`` and ``sigma``. Default is "readout".
            max_attempts (int): Maximum number of measurements of one reset. Default is 5, the
                same as ``HmmResetMacro``.
            dead_time (int): Wait between the end of every measurement and the pi-pulse slot
                [ns], a multiple of 4: the resonator ring-down before the pi pulse may play. It is
                not the full interval between measurements, which also includes the readout and
                the pi-pulse slot (see above). Default is 400.
            L_min (float): Lower clamp of L, the strongest belief in e [nats]. Default is -4.
            L_max (float): The strongest belief in g the model can reach [nats], from
                calibration. Only checked against ``L_init`` and ``L_stop``; L is not clamped to
                it, since L >= ``L_stop`` ends the reset. Default is 7.5.
            L_clip (float, optional): Clip of |llr| of a single measurement [nats], applied only
                when ``use_L_clip`` is True. Default is None.
            use_L_clip (bool): Apply ``L_clip`` (double clamp). Default is False.
            L_init (float): L at the start of the reset [nats]. Default is 0.
            L_flip (float): Play x180 and negate L when L drops below this value [nats].
                Default is -2.
            L_stop (float): The reset ends once L reaches this value [nats]. Default is 4.5.

        Raises:
            ValueError: If the readout pulse type has no ``mu_g``, ``mu_e`` and ``sigma``, if they
                are not set, or if the parameters are invalid (see :func:`hmm_reset_constants`).
        """
        pulse = self.resonator.operations[readout_pulse_name]
        label = f"{self.name}.resonator.operations[{readout_pulse_name!r}] ({type(pulse).__name__})"
        # The blob statistics are read by name, not by pulse class, so any readout pulse that has
        # them works (they are planned to move to quam's ReadoutPulse).
        missing = [name for name in ("mu_g", "mu_e", "sigma") if not hasattr(pulse, name)]
        if missing:
            raise ValueError(
                f"{label}: this pulse type has no {', '.join(missing)}. The HMM active reset needs "
                "a readout pulse with mu_g, mu_e and sigma; for now only DrachmaReadoutPulse has "
                "them."
            )
        constants = hmm_reset_constants(
            mu_g=getattr(pulse, "mu_g"),
            mu_e=getattr(pulse, "mu_e"),
            sigma=getattr(pulse, "sigma"),
            L_min=L_min,
            L_max=L_max,
            L_clip=L_clip,
            use_L_clip=use_L_clip,
            L_init=L_init,
            L_flip=L_flip,
            L_stop=L_stop,
            max_attempts=max_attempts,
            dead_time=dead_time,
            label=label,
        )

        # Tests: the generated QUA of this loop is checked line by line (sign of the update for
        # both g_above_e branches, I clamp, L_min floor, flip and stop) in
        # tests/test_reset_qubit_active_hmm.py.

        I = declare(fixed)
        Q = declare(fixed)
        dI = declare(fixed)
        L = declare(fixed)
        flip = declare(bool)
        steps = declare(int)
        assign(L, constants["L_init"])
        assign(steps, 0)
        self.align()
        with while_((L < constants["L_stop"]) & (steps < max_attempts)):
            self.resonator.measure(readout_pulse_name, qua_vars=(I, Q))
            # dead_time: resonator ring-down before the pi-pulse slot. The belief update below
            # runs on the core in parallel with this wait, so its latency is hidden as long as
            # dead_time covers it.
            self.resonator.wait(constants["dead_time_cycles"])
            update_hmm_belief(L, I, dI, constants)
            assign(flip, L < constants["L_flip"])
            self.xy.align(self.resonator.name)
            # Takes the full pulse length even when flip is False, so every step lasts the same.
            self.xy.play(pi_pulse_name, condition=flip)
            assign(L, Util.cond(flip, -L, L))
            self.xy.align(self.resonator.name)
            assign(steps, steps + 1)
        if save_qua_var is not None:
            save(steps, save_qua_var)
        self.xy.align(self.resonator.name)

    def reset_qubit_active_gef(
        self,
        readout_pulse_name: str = "readout_GEF",
        pi_01_pulse_name: str = "x180",
        pi_12_pulse_name: str = "EF_x180",
        max_attempts: int = 15,
    ):
        """
        Reset the qubit to the ground state ('g') using active reset with GEF state readout.

        This function performs an active reset of the qubit by repeatedly measuring its state
        and applying appropriate pulses to bring it back to the ground state ('g'). The process
        continues until the qubit is measured in the ground state twice in a row to ensure high
        confidence in the reset, or until ``max_attempts`` measurements have been made.

        Args:
            readout_pulse_name (str, optional): The name of the pulse to use for the readout. Defaults to "readout_GEF".
            pi_01_pulse_name (str, optional): The name of the pulse to use for the 0-1 transition. Defaults to "x180".
            pi_12_pulse_name (str, optional): The name of the pulse to use for the 1-2 transition. Defaults to "EF_x180".
            max_attempts (int, optional): The maximum number of measurement rounds before giving up. Defaults to 15.

        Returns:
            None
        """
        res_ar = declare(int)
        success = declare(int)
        assign(success, 0)
        attempts = declare(int)
        assign(attempts, 0)
        self.align()
        with while_((success < 2) & (attempts < max_attempts)):
            # readout_state_gef already waits for the resonator depletion time.
            self.readout_state_gef(res_ar, readout_pulse_name)
            self.align()
            with if_(res_ar == 0):
                assign(
                    success, success + 1
                )  # we need to measure 'g' two times in a row to increase our confidence
            with if_(res_ar == 1):
                update_frequency(self.xy.name, int(self.xy.intermediate_frequency), keep_phase=True)
                self.xy.play(pi_01_pulse_name)
                assign(success, 0)
            with if_(res_ar == 2):
                update_frequency(
                    self.xy.name,
                    int(self.xy.intermediate_frequency - self.anharmonicity),
                    keep_phase=True,
                )
                self.xy.play(pi_12_pulse_name)
                update_frequency(self.xy.name, int(self.xy.intermediate_frequency), keep_phase=True)
                self.xy.play(pi_01_pulse_name)
                assign(success, 0)
            self.align()
            assign(attempts, attempts + 1)

    def readout_state_gef(self, state: QuaVariable, pulse_name: str = "readout_GEF"):
        """
        Perform a GEF state readout using the specified pulse and update the state variable.

        This function measures the 'I' and 'Q' quadrature components of the resonator's response
        to a given pulse, calculates the squared Euclidean distance between the measured
        (I, Q) values and the predefined GEF state centers, and assigns the state variable
        to the index of the closest GEF state.

        Args:
            state (QuaVariableBool): The variable to store the readout state (0 for 'g', 1 for 'e', 2 for 'f').
            pulse_name (str, optional): The name of the pulse to use for the readout. Defaults to "readout_GEF".

        Returns:
            None
        """
        I = declare(fixed)
        Q = declare(fixed)
        diff = declare(fixed, size=3)

        self.resonator.update_frequency(
            int(self.resonator.intermediate_frequency + self.resonator.GEF_frequency_shift)
        )
        self.resonator.measure(pulse_name, qua_vars=(I, Q))
        self.resonator.update_frequency(self.resonator.intermediate_frequency)

        gef_centers = [
            self.resonator.gef_centers[0],
            self.resonator.gef_centers[1],
            self.resonator.gef_centers[2],
        ]
        for p in range(3):
            assign(
                diff[p],
                Math.abs(I - gef_centers[p][0]) + Math.abs(Q - gef_centers[p][1]),
            )
        assign(state, Math.argmin(diff))
        wait(self.resonator.depletion_time // 4, self.resonator.name)

    def wait(self, duration: int):
        """Wait for a given duration on all channels of the qubit.

        Args:
            duration (int): The duration to wait for in unit of clock cycles (4ns).
        """
        channel_names = [channel.name for channel in self.channels.values()]
        wait(duration, *channel_names)
