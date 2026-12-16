from pathlib import Path
from typing import (
    List,
    Dict,
    Union,
    ClassVar,
    Optional,
    Literal,
    Tuple,
    Callable,
    Sequence,
    Mapping,
    Any,
)
from dataclasses import field
import numpy as np
from collections import defaultdict
import importlib

from qm import QuantumMachinesManager, QuantumMachine
from qm.octave import QmOctaveConfig
from qm.qua.type_hints import QuaVariable, StreamType
from qm.qua import declare, fixed, declare_stream

from quam.serialisation import JSONSerialiser
from quam.components import Octave, FrequencyConverter
from quam.components import Channel, DigitalOutputChannel, pulses
from quam.components.ports import FEMPortsContainer, OPXPlusPortsContainer
from quam.core import quam_dataclass, QuamRoot, QuamBase

from quam_builder.architecture.quantum_dots.components import (
    VirtualGateSet,
    QuantumDot,
    VoltageGate,
    SensorDot,
    GlobalGate,
    BarrierGate,
    QuantumDotPair,
    ReadoutResonatorBase,
    ReservoirBase,
    DrainSingle,
    ReadoutTransportBase,
    VirtualDCSet,
)

from quam_builder.architecture.quantum_dots.components.global_gate import GlobalGate
from quam_builder.architecture.quantum_dots.components.dac_spec import QdacSpec
from quam_builder.architecture.quantum_dots.voltage_sequence import VoltageSequence
from quam_builder.architecture.quantum_dots.qubit import AnySpinQubit

__all__ = ["BaseQuamQD"]


@quam_dataclass
class BaseQuamQD(QuamRoot):
    """
    Example QUAM root component for a Quantum Dot Device

    Attributes:
        octaves (Dict[str, Octave]): A dictionary of Octave components.
        mixers (Dict[str, FrequencyConverter]): A dictionary of frequency converters.
        quantum_dots (Dict[str, QuantumDot]): A dictionary of registered QuantumDot objects.
        sensor_dots (Dict[str, SensorDot]): A dictionary of the registered SensorDot objects.
        barrier_gates (Dict[str, BarrierGate]): A dictionary of the BarrierGate objects.
        virtual_gate_sets (Dict[str, VirtualGateSet]): A dictionary of the VirtualGateSet instances covering your QPU.
        voltage_sequences (Dict[str, VoltageSequence]): A dictionary of the VoltageSequence object associated to each VirtualGateSet. Uniquely mapped.
        global_gates (Dict[str, GlobalGate]): Global gate components associated with back gate, reservoirs, or splitter gates.
        wiring (dict): The wiring configuration.
        network (dict): The network configuration.
        dac_config (dict): Per-DAC driver settings (same structure as passed to :meth:`set_dac_config`),
            serialised alongside ``wiring`` and ``network`` in ``wiring.json``.
        ports (Union[FEMPortsContainer, OPXPlusPortsContainer]): The ports container.
        _data_handler (ClassVar[DataHandler]): The data handler.
        qmm (ClassVar[Optional[QuantumMachinesManager]]): The Quantum Machines Manager.

    Methods:
        get_serialiser: Get the serialiser for the QuamRoot class, which is the JSONSerialiser.
        get_octave_config: Return the Octave configuration.
        connect: Open a Quantum Machine Manager with the credentials ("host" and "cluster_name") as defined in the network file.
        connect_to_external_source: Open configured DAC drivers and bind channel offset parameters.
        disconnect_from_external_source: Close DAC drivers via each entry's configured ``close_method``.
        calibrate_octave_ports: Calibrate the Octave ports for all the active qubits.
        declare_qua_variables: Macro to declare the necessary QUA variables for all qubits.
        initialize_qpu: Initialize the QPU with the specified settings.
        create_virtual_gate_set: Creates a VirtualGateSet with the input physical channels, and layers a single compensation layer on top, with a default identity matrix.
        register_quantum_dots: Internally create QuantumDot objects from output physical channels.
        register_sensor_dots: Internally create SensorDot objects from output physical channels, and their associated ReadoutResonator objects.
        register_barrier_gates: Internally create BarrierGate objects from the output physical channels.
        register_channel_elements: Shortcut to run register_quantum_dots, register_sensor_dots, and register_barrier_gates, i.e. a shortcut to register all the HW channel outputs.
        add_point: Adds a named voltage point to a VirtualGateSet instance held internally.
        update_cross_compensation_submatrix: Write a block of the compensation matrix. Rows are virtual gates, columns are physical channels, the same layout as ``add_layer``.
        update_full_cross_compensation: Replace the compensation matrix of the first VirtualGateSet layer, in that same layout.
        step_to_voltage: Steps the associated VoltageSequence to a dict of voltages.
    """

    physical_channels: Dict[str, Channel] = field(default_factory=dict)
    trigger_channels: Dict[str, Channel] = field(default_factory=dict)
    global_gates: Dict[str, GlobalGate] = field(default_factory=dict)

    virtual_gate_sets: Dict[str, VirtualGateSet] = field(default_factory=dict)
    virtual_dc_sets: Dict[str, VirtualDCSet] = field(default_factory=dict)
    voltage_sequences: Dict[str, VoltageSequence] = field(
        default_factory=dict, metadata={"exclude": True}
    )
    reservoirs: Dict[str, ReservoirBase] = field(default_factory=dict)
    dacs: Dict[str, Dict] = field(default_factory=dict, metadata={"exclude": True})

    quantum_dots: Dict[str, QuantumDot] = field(default_factory=dict)
    quantum_dot_pairs: Dict[str, QuantumDotPair] = field(default_factory=dict)
    sensor_dots: Dict[str, SensorDot] = field(default_factory=dict)
    barrier_gates: Dict[str, BarrierGate] = field(default_factory=dict)

    octaves: Dict[str, Octave] = field(default_factory=dict)
    mixers: Dict[str, FrequencyConverter] = field(default_factory=dict)
    wiring: dict = field(default_factory=dict)
    network: dict = field(default_factory=dict)
    dac_config: Dict[str, Any] = field(default_factory=dict)

    DEFAULT_QDAC_CONFIG: ClassVar[Dict[str, Any]] = {
        "channel_method": "channel",
        "accessor": "dc_constant_V",
        "is_qdac": True,
        "close_method": "close",
    }

    ports: Union[FEMPortsContainer, OPXPlusPortsContainer] = None

    pulse_family: str = "gaussian"

    qmm: ClassVar[Optional[QuantumMachinesManager]] = None

    track_integrated_voltage: bool = False
    limit_play_commands: bool = False

    def set_pulse_family(self, family: str) -> None:
        """Switch all XY-drive macros to a new pulse envelope family.

        Updates ``self.pulse_family`` and propagates to every qubit's
        XY-drive macros that carry a ``pulse_family`` attribute.

        Args:
            family: One of ``"gaussian"``, ``"square"``, ``"kaiser"``,
                ``"hermite"``.
        """
        from quam_builder.architecture.quantum_dots.operations.names import DrivePulseName

        valid = {e.value for e in DrivePulseName}
        if family not in valid:
            raise ValueError(f"Unknown pulse family '{family}'. Choose from: {sorted(valid)}")
        self.pulse_family = family
        for qubit in getattr(self, "qubits", {}).values():
            for macro in getattr(qubit, "macros", {}).values():
                if hasattr(macro, "pulse_family"):
                    macro.pulse_family = family

    def add_trigger_channel(
        self,
        name: str,
        output_ports: Mapping[str, Union[Tuple[str, int], Tuple[str, int, int]]],
        pulse_length_ns: int = 1000,
    ) -> Channel:
        """Register an independent digital trigger channel.

        A single trigger operation activates all configured digital outputs.

        Args:
            name: Name of the trigger channel.
            output_ports: Mapping of digital output names to OPX port addresses.
                Use (controller, port) for OPX+ or
                (controller, fem, port) for OPX1000.
            pulse_length_ns: Duration of the digital trigger pulse in ns.

        Returns:
            The registered trigger channel.
        """
        if not isinstance(name, str) or not name:
            raise ValueError("Trigger channel name must be a non-empty string.")

        if name in self.trigger_channels or name in self.physical_channels:
            raise ValueError(f"Channel '{name}' already exists.")

        if not output_ports:
            raise ValueError("At least one digital output port is required.")

        if (
            not isinstance(pulse_length_ns, int)
            or isinstance(pulse_length_ns, bool)
            or pulse_length_ns <= 0
            or pulse_length_ns % 4 != 0
        ):
            raise ValueError("Pulse length must be a positive multiple of 4 ns.")

        channel = Channel(
            id=name,
            digital_outputs={
                output_name: DigitalOutputChannel(
                    opx_output=port,
                    delay=0,
                    buffer=0,
                )
                for output_name, port in output_ports.items()
            },
            operations={
                "trigger": pulses.Pulse(
                    length=pulse_length_ns,
                    digital_marker=[(1, 0)],
                ),
            },
        )

        self.trigger_channels[name] = channel

        return channel

    @classmethod
    def get_serialiser(cls) -> JSONSerialiser:
        """Get the serialiser for the QuamRoot class, which is the JSONSerialiser.

        This method can be overridden by subclasses to provide a custom serialiser.
        """
        return JSONSerialiser(
            content_mapping={
                "wiring": "wiring.json",
                "network": "wiring.json",
                "dac_config": "wiring.json",
            }
        )

    def get_voltage_sequence(self, gate_set_id: str) -> VoltageSequence:
        if gate_set_id not in self.voltage_sequences:
            gate_set = self.virtual_gate_sets[gate_set_id]
            seq = gate_set.new_sequence(
                track_integrated_voltage=self.track_integrated_voltage,
                enforce_qua_calcs=self.track_integrated_voltage,
                limit_play_commands=self.limit_play_commands,
            )

            for qd_id, qd in self.quantum_dots.items():
                try:
                    qd_gate_set_name = self._get_virtual_gate_set(qd.physical_channel).id
                    if qd_gate_set_name == gate_set.id:
                        seq.state_trackers[qd.id].current_level = qd.current_voltage
                except (AttributeError, ValueError, KeyError):
                    pass

            self.voltage_sequences[gate_set_id] = seq
        return self.voltage_sequences[gate_set_id]

    def declare_voltage_variables(self):
        """Call inside QUA programme to initialize the voltage variables."""
        for gate_set_id in self.virtual_gate_sets:
            seq = self.get_voltage_sequence(gate_set_id)
            seq.declare_qua_variables()

    def get_component(self, name: str) -> Union[AnySpinQubit, QuantumDot, SensorDot, BarrierGate]:
        """
        Retrieve a component object by name from qubits, qubit_pairs, quantum_dots, quantum_dot_pairs, sensor_dots, or barrier_gates

        Args:
            name: The name of the object
        """
        collections = [
            self.quantum_dots,
            self.sensor_dots,
            self.barrier_gates,
            self.quantum_dot_pairs,
        ]
        for collection in collections:
            if name in collection:
                return collection[name]

        raise ValueError(f"Element {name} not found in Quam")

    @staticmethod
    def _close_dac_driver(
        driver: Any,
        close_method: Optional[str],
        *,
        dac_name: str,
    ) -> None:
        """Call the configured close method on ``driver``, if any.

        ``close_method`` is the name of an instance method on the driver (e.g.
        ``"close"``). If it is ``None`` or empty, this is a no-op so drivers that
        do not need an explicit teardown can omit the key from ``dac_config``.
        """
        if driver is None or not close_method:
            return
        if not isinstance(close_method, str):
            raise TypeError(
                f"DAC {dac_name!r} close_method must be a string method name, "
                f"got {type(close_method).__name__}"
            )
        method = getattr(driver, close_method, None)
        if not callable(method):
            raise TypeError(
                f"DAC driver {type(driver).__name__!r} for {dac_name!r} has no "
                f"callable {close_method!r} method"
            )
        method()

    @classmethod
    def _generate_qdac_config(cls, driver: Any) -> Dict[str, Any]:
        """Generate a QDAC-II connection configuration from an existing driver."""

        address = getattr(driver, "address", None)
        backend = getattr(driver, "visabackend", None)

        if not isinstance(address, str) or not address:
            raise ValueError("Cannot determine the QDAC-II VISA address.")

        if backend != "py":
            raise ValueError(
                f"Automatic QDAC configuration requires the PyVISA-py backend. "
                f"Received {backend!r}. Please provide an explicit DAC configuration."
            )

        return {
            "driver_module": type(driver).__module__,
            "driver_class": type(driver).__name__,
            "connection": {
                "address": address,
                "visalib": f"@{backend}",
            },
            **cls.DEFAULT_QDAC_CONFIG,
        }

    def _get_dac_binding_config(self, dac_name: str) -> Dict[str, Any]:
        """Resolve the driver interface for an external DAC binding."""

        specs = [
            ch.dac_spec
            for ch in self.dc_channels.values()
            if getattr(ch, "dac_spec", None) is not None and ch.dac_spec.dac_name == dac_name
        ]

        if not specs:
            raise ValueError(f"No physical channels are mapped to DAC {dac_name!r}.")

        # Explicit user configuration takes priority.
        config = self.dac_config.get(dac_name)

        if config:
            return dict(config)

        # Use the built-in QDAC-II interface.
        if all(isinstance(spec, QdacSpec) for spec in specs):
            return dict(self.DEFAULT_QDAC_CONFIG)

        # Other DACs require an explicit driver interface.
        raise ValueError(
            f"No DAC configuration found for {dac_name!r}. "
            "Please provide a custom DAC configuration "
            "using set_dac_config(...)."
        )

    def bind_external_source(
        self,
        driver: Any,
        dac_name: Optional[str] = None,
        reset_voltages: bool = False,
        close_on_disconnect: bool = False,
        *,
        save_config: bool = True,
    ) -> None:
        """Bind an existing external DAC driver to the physical channels.

        Args:
            driver: An already-instantiated external DAC driver.

            dac_name: Logical DAC name defined in the physical channel
                dac_spec. Automatically inferred when exactly one DAC
                is mapped to the physical channels.

            reset_voltages: Restore the saved external voltages after
                binding. Defaults to False to avoid changing the
                existing device operating point.

            close_on_disconnect: Allow QuAM to close the supplied
                driver using its configured close_method.
                Defaults to False because the driver is externally owned.

            save_config: Generate and retain a reconnectable QDAC-II
                configuration in dac_config if no explicit configuration
                is provided. The configuration is persisted to wiring.json
                on the next machine.save().
                Defaults to True.
        """

        # Discover DAC names from all registered DC channels.
        available_dac_names = list(
            dict.fromkeys(
                ch.dac_spec.dac_name
                for ch in self.dc_channels.values()
            )
        )

        if not available_dac_names:
            raise ValueError("No DACs are mapped to DC channels.")

        # Infer the DAC name when only one DAC is mapped.
        if dac_name is None:
            if len(available_dac_names) == 1:
                dac_name = available_dac_names[0]
            else:
                raise ValueError(
                    "Multiple DACs are available. "
                    "Please specify dac_name. "
                    f"Available DACs: {available_dac_names}"
                )

        if dac_name not in available_dac_names:
            raise ValueError(
                f"No DAC configuration or physical channel mapping found for {dac_name!r}. "
                f"Available DACs: {available_dac_names}"
            )

        # Resolve explicit configuration or use the built-in QDAC defaults.
        config = self._get_dac_binding_config(dac_name)
        persistent_config = None

        if save_config:
            existing_config = self.dac_config.get(dac_name)

            if existing_config:
                required_keys = {
                    "driver_module",
                    "driver_class",
                    "connection",
                    "channel_method",
                    "accessor",
                }

                if not required_keys.issubset(existing_config):
                    raise ValueError(
                        f"Existing DAC configuration for {dac_name!r} "
                        "does not contain complete connection information."
                    )

            elif config.get("is_qdac", False):
                persistent_config = self._generate_qdac_config(driver)

            else:
                raise ValueError(
                    f"Cannot automatically generate configuration for "
                    f"{dac_name!r}. Please provide an explicit DAC configuration."
                )
        existing_info = self.dacs.get(dac_name)

        # Avoid silently replacing an existing driver connection.
        if existing_info is not None and existing_info["driver"] is not driver:
            raise ValueError(f"A different driver is already registered for {dac_name!r}.")

        channel_method = getattr(driver, config["channel_method"])

        # Step 1: Resolve and validate bindings before changing the machine.
        bindings = []

        for channel in self.dc_channels.values():
            dac_spec = getattr(channel, "dac_spec", None)

            if dac_spec is None or dac_spec.dac_name != dac_name:
                continue

            dac_channel = channel_method(dac_spec.output_port)
            parameter = getattr(dac_channel, config["accessor"])

            if not callable(parameter):
                raise TypeError(f"Offset parameter for {channel.id!r} must be callable.")

            bindings.append((channel, parameter))

        # Step 2: Register the existing driver without creating a connection.
        self.dacs[dac_name] = {
            "driver": driver,
            "channel_method": config["channel_method"],
            "accessor": config["accessor"],
            "is_qdac": config.get("is_qdac", False),
            "close_method": (config.get("close_method") if close_on_disconnect else None),
        }

        # Step 3: Bind all physical channels belonging to this DAC.
        for channel, parameter in bindings:
            # Preserve the saved voltage before binding, since assigning
            # offset_parameter queries the DAC and updates current_external_voltage.
            saved_voltage = channel.current_external_voltage

            channel.offset_parameter = parameter

            if reset_voltages and saved_voltage is not None:
                parameter(saved_voltage)
                channel.current_external_voltage = float(parameter())

        # Step 4: Initialize or refresh virtual DC sets.
        self._initialize_virtual_dc_sets()

        # Step 5: Retain the generated connection configuration.
        if persistent_config is not None:
            self.dac_config[dac_name] = persistent_config

            # Remove the empty default placeholder.
            if self.dac_config.get("qdac") is None:
                self.dac_config.pop("qdac", None)

    def connect_to_external_source(
        self,
        reset_voltages: bool = False,
    ) -> None:
        """
        Binds the channels to the correct external voltage source functions.

        Args:
            reset_voltages (bool): Whether to reset the voltages of each of the channels to the last-applied voltage, saved in the Quam state.

        DAC entries must be set on :attr:`dac_config` (e.g. via :meth:`set_dac_config`) and are
        stored in ``wiring.json`` when saving. Example entry:

        {
            "driver_module": "qcodes_contrib_drivers.drivers.QDevil.QDAC2",
            "driver_class": "QDac2",
            "connection": {"visalib": "@py", "address": "TCPIP::172.16.33.101::5025::SOCKET"},
            "channel_method": "channel",
            "accessor": "dc_constant_V",
            "is_qdac": true,
            "close_method": "close"
        }

        ``close_method`` is an optional string naming the driver method used to tear
        down the connection (QCoDeS instruments typically use ``"close"``). Omit it
        for drivers that do not need explicit teardown. Use
        :meth:`disconnect_from_external_source` to close connections when finished.
        """
        if not self.dac_config:
            raise ValueError(
                "No DAC configurations found. Set them with set_dac_config(...) or load from wiring.json."
            )

        dac_instances = self.dacs
        for dac_name, config in self.dac_config.items():
            if not config:
                continue
            module = importlib.import_module(config["driver_module"])
            dac_class = getattr(module, config["driver_class"])
            close_method = config.get("close_method")
            # Reuse an already registered DAC driver.
            if dac_name in dac_instances:
                continue
                # old_info = dac_instances[dac_name]
                # self._close_dac_driver(
                #     old_info.get("driver"),
                #     old_info.get("close_method"),
                #     dac_name=dac_name,
                # )
            driver = dac_class(dac_name, **config["connection"])
            dac_instances[dac_name] = {
                "driver": driver,
                "channel_method": config["channel_method"],
                "accessor": config["accessor"],
                "is_qdac": config.get("is_qdac", False),
                "close_method": close_method,
            }

        for ch in self.dc_channels.values():
            dac_spec = getattr(ch, "dac_spec", None)
            if dac_spec is None:
                continue
            dac_name = getattr(dac_spec, "dac_name", "main")
            if dac_name not in dac_instances:
                print(f"WARNING: {ch.id} references {dac_name}, but no config found. Skipping")
                continue
            dac_info = dac_instances[dac_name]
            dac_channel = getattr(dac_info["driver"], dac_info["channel_method"])(
                dac_spec.output_port
            )
            # Preserve the saved voltage before binding the offset parameter,
            # since the setter reads the current hardware voltage.
            saved_voltage = getattr(ch, "current_external_voltage", None)

            ch.offset_parameter = getattr(dac_channel, dac_info["accessor"])

            if reset_voltages and saved_voltage is not None and callable(ch.offset_parameter):
                ch.offset_parameter(saved_voltage)
                ch.current_external_voltage = float(ch.offset_parameter())
        self._initialize_virtual_dc_sets()

    def disconnect_from_external_source(self) -> None:
        """Release all external DAC bindings.

        Close drivers according to their runtime close_method.
        Externally managed drivers remain open by default.

        Preserve DAC configurations, last known external voltages,
        and virtual DC set definitions.
        """
        errors = []

        # Remove runtime voltage parameter bindings.
        for ch in self.dc_channels.values():
            ch.offset_parameter = None

        # Close all DAC drivers according to their lifecycle policy.
        for dac_name, info in list(self.dacs.items()):
            try:
                self._close_dac_driver(
                    info.get("driver"),
                    info.get("close_method"),
                    dac_name=dac_name,
                )
            except Exception as exc:
                errors.append((dac_name, exc))

        # Remove runtime DAC references.
        self.dacs.clear()

        if errors:
            details = "; ".join(
                f"{dac_name}: {exc}"
                for dac_name, exc in errors
            )
            raise RuntimeError(
                f"Failed to close one or more DAC drivers: {details}"
            ) from errors[0][1]

    def _get_virtual_gate_set(self, channel: Channel) -> VirtualGateSet:
        """Find the internal VirtualGateSet associated with a particular output channel"""
        virtual_gate_set = None
        for vgs in list(self.virtual_gate_sets.values()):
            if channel in list(vgs.channels.values()):
                virtual_gate_set = vgs
        if virtual_gate_set is None:
            raise ValueError(f"Channel {channel.id} not found in any VirtualGateSet")
        return virtual_gate_set

    def _get_virtual_name(self, channel: Channel) -> str:
        """Return the name of the virtual gate associated with e particular output channel"""
        vgs_name = None
        for name, vgs in list(self.virtual_gate_sets.items()):
            if channel in list(vgs.channels.values()):
                vgs_name = name
                break

        if vgs_name is None:
            raise ValueError(f"Channel {channel.id} not found in any VirtualGateSet")
        vgs = self.virtual_gate_sets[vgs_name]

        physical_name = None
        for key, val in vgs.channels.items():
            if val is channel:
                physical_name = key
                break  # Found it, exit loop

        if physical_name is None:
            raise ValueError(f"Channel {channel.id} not associated with VirtualGateSet {vgs_name}")

        virtual_name = vgs.layers[0].source_gates[vgs.layers[0].target_gates.index(physical_name)]
        return virtual_name

    def reset_voltage_sequence(
        self, gate_set_id: str, track_integrated_voltage: Optional[bool] = None
    ) -> None:
        """
        Refresh the voltage sequence of a particular gate-set.
        Particularly useful for ensuring that the Quam machine is ready to track the integrated voltage, as it is off by default.
        """
        if track_integrated_voltage is None:
            track_integrated_voltage = self.track_integrated_voltage

        self.voltage_sequences[gate_set_id] = self.virtual_gate_sets[gate_set_id].new_sequence(
            track_integrated_voltage=track_integrated_voltage,
            enforce_qua_calcs=track_integrated_voltage,
            limit_play_commands=self.limit_play_commands,
        )
        return

    def register_global_gates(
        self,
        global_channels: Union[List[VoltageGate], VoltageGate],
    ):
        if isinstance(global_channels, VoltageGate):
            global_channels = [global_channels]
        for ch in global_channels:
            if ch.opx_output is not None:
                virtual_name = self._get_virtual_name(ch)
                global_gate = GlobalGate(
                    id=virtual_name,
                    physical_channel=ch.get_reference(),
                )
                self.global_gates[virtual_name] = global_gate
            else:
                global_gate = GlobalGate(
                    id=ch.name,
                    physical_channel=ch,
                )
                self.global_gates[ch.name] = global_gate

    def register_channel_elements(
        self,
        plunger_channels: List[Channel],
        sensor_resonator_mappings: Dict[Channel, ReadoutResonatorBase],
        barrier_channels: List[Channel],
        sensor_drain_mappings: Dict[Channel, DrainSingle] = None,
        global_gates: Optional[List[VoltageGate]] = None,
    ) -> None:
        self.register_quantum_dots(plunger_channels)
        self.register_barrier_gates(barrier_channels)
        self.register_sensor_dots(sensor_resonator_mappings, sensor_drain_mappings)

        if global_gates is not None:
            self.register_global_gates(global_gates)

    def register_quantum_dots(
        self,
        plunger_channels: Union[List[Channel], Channel],
    ) -> None:
        """
        Creates QuantumDot objects from a list of plunger_channels Channel objects.

        The name of the QuantumDot will be found in the first layer of the corresponding VirtualGateSet.

        """
        if isinstance(plunger_channels, Channel):
            plunger_channels = [plunger_channels]

        for ch in plunger_channels:
            if ch.opx_output is not None:
                virtual_name = self._get_virtual_name(ch)
                quantum_dot = QuantumDot(
                    id=virtual_name,  # Should now be the same as the virtual gate name
                    physical_channel=ch.get_reference(),
                )
                self.quantum_dots[virtual_name] = quantum_dot
            else:
                raise NotImplementedError(
                    f"{ch.name} doesn't have an opx channel attached which is currently not supported."
                )

    def register_sensor_dots(
        self,
        sensor_resonator_mappings: Dict[Channel, ReadoutResonatorBase],
        sensor_drain_mappings: Dict[Channel, DrainSingle] = None,
    ) -> None:
        """
        Creates SensorDot objects from a dictionary mapping sensor channels to their readout channels.

        Args:
            sensor_resonator_mappings (Dict[Channel, ReadoutResonatorBase]):
                Dictionary where keys are sensor channels and values are their associated resonator.
            sensor_drain_mappings (Dict[Channel, DrainSingle]):
                Dictionary where keys are sensor channels and values are their associated transport reservoir objects.
        """
        for ch, res in sensor_resonator_mappings.items():
            if ch.opx_output is not None:
                virtual_name = self._get_virtual_name(ch)
                sensor_dot = SensorDot(
                    id=virtual_name,
                    physical_channel=ch.get_reference(),
                )
                self.sensor_dots[virtual_name] = sensor_dot
            else:
                sensor_dot = SensorDot(
                    id=ch.name,
                    physical_channel=ch,
                )
                self.sensor_dots[ch.name] = sensor_dot
            sensor_dot.physical_channel.readout = res

        if sensor_drain_mappings is not None:
            for ch, drain in sensor_drain_mappings.items():
                virtual_name = self._get_virtual_name(ch)
                if virtual_name in self.sensor_dots:
                    sensor_dot = self.sensor_dots[virtual_name]
                    # Set the reservoir to the drain, which should already have the readout element attached
                    sensor_dot.readout_reservoir = drain
                elif ch.name in self.sensor_dots:
                    sensor_dot = self.sensor_dots[ch.name]
                    # Set the reservoir to the drain, which should already have the readout element attached
                    sensor_dot.readout_reservoir = drain
                elif ch.name in self.sensor_dots:
                    sensor_dot = self.sensor_dots[ch.name]
                    # Set the reservoir to the drain, which should already have the readout element attached
                    sensor_dot.readout_reservoir = drain
                else:
                    if ch.opx_output is not None:
                        sensor_dot = SensorDot(
                            id=virtual_name,
                            physical_channel=ch.get_reference(),
                        )
                        sensor_dot.readout_reservoir = drain
                        self.sensor_dots[virtual_name] = sensor_dot
                    else:
                        sensor_dot = SensorDot(
                            id=ch.name,
                            physical_channel=ch,
                        )
                        sensor_dot.readout_reservoir = drain
                        self.sensor_dots[ch.name] = sensor_dot

    def register_barrier_gates(self, barrier_channels: List[Channel]) -> None:
        for ch in barrier_channels:
            if ch.opx_output is not None:
                virtual_name = self._get_virtual_name(ch)
                barrier_gate = BarrierGate(
                    id=virtual_name,
                    physical_channel=ch.get_reference(),
                )
                self.barrier_gates[virtual_name] = barrier_gate
            else:
                raise NotImplementedError(
                    f"{ch.name} doesn't have an opx channel attached which is currently not supported."
                )

    def wire_voltage_gate_qdac(
        self,
        voltage_gate: Union[VoltageGate, Channel],
        *,
        qdac_output_port: int,
        dac_name: str = "qdac",
        with_trigger_channel: bool = False,
        digital_output_key: str = "qdac_trig",
        qdac_trigger_in: Optional[int] = None,
    ) -> None:
        """Attach QDAC metadata and optionally move a digital trigger under a wrapper ``Channel``.

        Setting ``digital_outputs[...].parent = None`` before the line is registered under
        the Quam tree causes QUAM to resolve references on an orphan
        ``DigitalOutputChannel`` and emit ``get_root()`` warnings. This method registers
        ``QdacSpec`` (and the optional OPX trigger ``Channel``) **first**, then moves the
        existing digital line in a minimal second step.

        Args:
            voltage_gate: Physical gate (e.g. from ``virtual_gate_sets[id].channels``).
            qdac_output_port: QDAC channel index.
            dac_name: Key under ``machine.dacs`` for the driver.
            with_trigger_channel: If True, move ``digital_output_key`` into a wrapper
                ``Channel`` referenced by ``QdacSpec.opx_trigger_out``.
            digital_output_key: Name of the digital output on the gate (default wiring
                uses ``qdac_trig``).
            qdac_trigger_in: Optional QDAC external trigger port.
        """
        if with_trigger_channel:
            if digital_output_key not in voltage_gate.digital_outputs:
                raise KeyError(
                    f"{digital_output_key!r} missing from digital_outputs of "
                    f"{getattr(voltage_gate, 'name', voltage_gate)!r}"
                )
            dig = voltage_gate.digital_outputs[digital_output_key]
            voltage_gate.dac_spec = QdacSpec(
                dac_name=dac_name,
                output_port=qdac_output_port,
                opx_trigger_out=dig.get_reference(),
                qdac_trigger_in=qdac_trigger_in,
            )
        else:
            voltage_gate.dac_spec = QdacSpec(
                dac_name=dac_name,
                output_port=qdac_output_port,
            )

    def apply_qdac_channel_mapping(
        self,
        gate_set_id: str,
        qdac_mapping: Mapping[str, Mapping[str, Any]],
        *,
        digital_output_key: str = "qdac_trig",
        dac_name: str = "qdac",
        qdac_trigger_in: Optional[int] = None,
    ) -> None:
        """Apply :meth:`wire_voltage_gate_qdac` to every ``VoltageGate`` listed in ``qdac_mapping``.

        Keys of ``qdac_mapping`` must match :attr:`VoltageGate.name` (same as the prior
        ``quam_config`` loop). Values are dicts with at least ``"ch"`` (QDAC port index,
        or ``None`` to skip) and optional ``"trigger"`` (bool, default ``False``).

        Channel entries are resolved via ``virtual_gate_sets[gate_set_id].channels[key]``
        so ``#/`` references are followed while the gate set is already under this root.
        """
        vgs = self.virtual_gate_sets[gate_set_id]
        for channel_name in list(vgs.channels.keys()):
            gate = vgs.channels[channel_name]
            if not isinstance(gate, VoltageGate):
                continue
            if gate.name not in qdac_mapping:
                continue
            entry = qdac_mapping[gate.name]
            ch_nb = entry.get("ch")
            if ch_nb is None:
                continue
            self.wire_voltage_gate_qdac(
                gate,
                qdac_output_port=ch_nb,
                dac_name=dac_name,
                with_trigger_channel=bool(entry.get("trigger", False)),
                digital_output_key=digital_output_key,
                qdac_trigger_in=qdac_trigger_in,
            )

    def _ensure_default_detuning_axis_for_quantum_dot_pair(
        self,
        pair: QuantumDotPair,
        gate_set: VirtualGateSet,
    ) -> None:
        """Register the canonical inter-dot detuning axis on the pair's virtual gate set.

        Calls :meth:`QuantumDotPair.define_detuning_axis` with ``matrix=[[1.0, -1.0]]``
        and ``set_dc_virtual_axis=False`` (same defaults as test/example scripts).
        Skips if ``pair.id`` is already a channel on ``gate_set``.
        Refreshes the cached :class:`VoltageSequence` for that gate set afterward.
        """
        if pair.id in getattr(gate_set, "valid_channel_names", []):
            return
        pair.define_detuning_axis(
            matrix=[[1.0, -1.0]],
            set_dc_virtual_axis=False,
        )
        self.reset_voltage_sequence(gate_set.id)

    def register_quantum_dot_pair(
        self,
        quantum_dot_ids: List[str],
        sensor_dot_ids: List[str],
        barrier_gate_id: str = None,
        id: str = None,
        dot_coupling: float = 0.0,
    ) -> None:
        """
        Create and register a :class:`~quam_builder.architecture.quantum_dots.components.QuantumDotPair`.

        After registration, applies the default detuning axis for the pair (see
        :meth:`_ensure_default_detuning_axis_for_quantum_dot_pair`).
        """

        if len(quantum_dot_ids) != 2:
            raise ValueError(f"Must be 2 QuantumDot objects. Received {len(quantum_dot_ids)}")

        qd_names = quantum_dot_ids
        name_check = self.find_quantum_dot_pair(qd_names[0], qd_names[1])
        if name_check is not None:
            raise ValueError(f"Quantum Dot Pairing already exists with name {name_check}")

        for name in qd_names:
            if name not in self.quantum_dots:
                raise ValueError(f"Quantum Dot {name} not registered. Please register first")
        if id is None:
            id = f"{qd_names[0]}_{qd_names[1]}"

        sensor_names = sensor_dot_ids
        for name in sensor_names:
            if name not in self.sensor_dots:
                raise ValueError(f"Sensor Dot {name} not registered. Please register first")

        if barrier_gate_id is not None:
            barrier_name = barrier_gate_id
            if barrier_name not in self.barrier_gates:
                raise ValueError(
                    f"Barrier Gate {barrier_name} not registered. Please register first"
                )

        first_dot = self.quantum_dots[qd_names[0]]
        gate_set = self._get_virtual_gate_set(first_dot.physical_channel)

        quantum_dot_pair = QuantumDotPair(
            id=id,
            quantum_dots=[self.quantum_dots[m].get_reference() for m in qd_names],
            barrier_gate=(
                self.barrier_gates[barrier_name].get_reference()
                if barrier_gate_id is not None
                else None
            ),
            sensor_dots=[self.sensor_dots[n].get_reference() for n in sensor_names],
            dot_coupling=dot_coupling,
        )

        self.quantum_dot_pairs[id] = quantum_dot_pair

        self._ensure_default_detuning_axis_for_quantum_dot_pair(
            quantum_dot_pair,
            gate_set,
        )

    def find_quantum_dot_pair(self, dot1_name: str, dot2_name: str) -> Optional[str]:
        target_dots = {dot1_name, dot2_name}
        for pair_name, dot_pair in self.quantum_dot_pairs.items():
            pair_dots = {dot_pair.quantum_dots[0].id, dot_pair.quantum_dots[1].id}
            if pair_dots == target_dots:
                return pair_name
        return None

    def add_point(
        self,
        gate_set_id: str,
        name: str,
        voltages: Dict,
        duration: int,
        replace_existing_point: bool = False,
    ) -> None:
        """
        Method to add a point to the VirtualGateSet.
        Args:
            gate_set_id (str): The name of the associated VirtualGateSet
            name (str): The name of the added point
            duration (int): The duration that the point should be held
            replace_existing_point (bool): Whether to replace points of the same name in the VirtualGateSet

        Note:
            This method allows qubit names to be entered, and it will process the qubit names by referencing the qubit id. If the qubit id is not in the associated VirtualGateSet,
            this will result in an error.
        """

        if gate_set_id not in self.virtual_gate_sets:
            raise ValueError(
                f"VirtualGateSet id {gate_set_id} not found in list of VirtualGateSets: {list(self.virtual_gate_sets.keys())}"
            )

        if (
            name in list(self.virtual_gate_sets[gate_set_id].get_macros())
            and not replace_existing_point
        ):
            raise ValueError(
                f"Point already exists in VirtualGateSet {gate_set_id}. Please set replace_existing_point = True to replace"
            )

        processed_voltages = {}
        for gate_name, voltage in voltages.items():
            if gate_name in self.qubits:
                gate_name = self.qubits[gate_name].quantum_dot.id
            processed_voltages[gate_name] = voltage

        return self.virtual_gate_sets[gate_set_id].add_point(name, processed_voltages, duration)

    def _initialize_virtual_dc_sets(self) -> None:
        """Initialize missing virtual DC sets and refresh existing ones.

        Existing virtual DC sets retain their channels and virtualization layers.

        For a single VGS, the default VDS includes all registered DC channels.

        For multiple VGSs, each missing VDS is initialized from its corresponding
        VGS without automatically assigning additional DC-only gates.

        Initialization is deferred until all required channels are bound.
        """
        dc_channels = self.dc_channels
        single_vgs = len(self.virtual_gate_sets) == 1

        # Refresh existing virtual DC sets without modifying their structure.
        for vds in self.virtual_dc_sets.values():
            channels = list(vds.channels.values())

            if channels and all(
                callable(ch.offset_parameter)
                for ch in channels
            ):
                _ = vds.all_current_voltages

        # Initialize missing virtual DC sets.
        for gate_set_id, vgs in self.virtual_gate_sets.items():
            if gate_set_id in self.virtual_dc_sets:
                continue

            channels = list(vgs.channels.values())

            # All VGS channels must support DC control.
            if not channels or not all(
                dc_channels.get(ch.name) is ch
                for ch in channels
            ):
                continue

            additional_mapping = {}

            if single_vgs:
                existing_channels = {
                    ch.name for ch in channels
                }

                additional_mapping = {
                    f"virtual_{name}": gate
                    for name, gate in dc_channels.items()
                    if name not in existing_channels
                }

            # Wait until all required DC channels are bound.
            required_channels = channels + list(additional_mapping.values())

            if not all(
                callable(ch.offset_parameter)
                for ch in required_channels
            ):
                continue

            self.create_virtual_dc_set(
                gate_set_id=gate_set_id,
                additional_virtual_channel_mapping=additional_mapping or None,
            )

    def create_virtual_gate_set(
        self,
        virtual_channel_mapping: Dict[str, Channel],
        gate_set_id: str = None,
        compensation_matrix: List[List[float]] = None,
        allow_rectangular_matrices: bool = True,
        adjust_for_attenuation: bool = False,
    ) -> None:
        if gate_set_id is None:
            gate_set_id = f"virtual_gate_set_{len(self.virtual_gate_sets.keys())}"

        virtual_gate_names, physical_gate_names = [], []
        channel_mapping = {}
        for virtual_name, ch in virtual_channel_mapping.items():

            # Store list of virtual gate names and physical gate names to ensure correct indexing for the VirtualizationLayer
            virtual_gate_names.append(virtual_name)
            # physical_name = f"{virtual_name}_physical"
            physical_name = ch.id
            physical_gate_names.append(physical_name)

            # Add the channel to self.physical_channels if it does not already exist
            if ch not in list(self.physical_channels.values()):
                self.physical_channels[ch.id] = ch

            # Add to the channel mapping, which (for the VirtualGateSet) maps the physical channel names to the physical channel objects
            channel_mapping[physical_name] = ch.get_reference()

        # Register an empty gate set first, then fill ``channels`` while ``parent`` is set.
        # Otherwise QUAM may resolve ``#/`` references during construction while this
        # VirtualGateSet is still detached from the QuamRoot, triggering get_root() warnings.
        self.virtual_gate_sets[gate_set_id] = VirtualGateSet(
            id=gate_set_id,
            channels={},
            allow_rectangular_matrices=allow_rectangular_matrices,
            adjust_for_attenuation=adjust_for_attenuation,
        )
        vgs = self.virtual_gate_sets[gate_set_id]
        for physical_name, ref in channel_mapping.items():
            vgs.channels[physical_name] = ref

        if compensation_matrix is None:
            compensation_matrix = np.eye(len(virtual_gate_names)).tolist()

        vgs.add_to_layer(
            layer_id="compensation_layer",
            source_gates=virtual_gate_names,
            target_gates=physical_gate_names,
            matrix=compensation_matrix,
        )
        self.voltage_sequences[gate_set_id] = vgs.new_sequence(
            track_integrated_voltage=self.track_integrated_voltage,
            enforce_qua_calcs=self.track_integrated_voltage,
            limit_play_commands=self.limit_play_commands,
        )

    def create_virtual_dc_set(
        self,
        gate_set_id: str,
        matrix: List[List[float]] = None,
        check_max_voltage: bool = True,
        *,
        virtual_channel_mapping: Optional[Dict[str, VoltageGate]] = None,
        additional_virtual_channel_mapping: Optional[Dict[str, VoltageGate]] = None,
    ) -> None:
        """Create a VirtualDCSet from a VirtualGateSet or an independent DC mapping.

        By default, copy the channels and virtualization layers of the
        corresponding VirtualGateSet.

        additional_virtual_channel_mapping extends the copied compensation
        layer with additional DC channels.

        virtual_channel_mapping creates an independent VirtualDCSet.

        If initialization fails, the existing VirtualDCSet is preserved.
        """
        if virtual_channel_mapping is not None and additional_virtual_channel_mapping is not None:
            raise ValueError(
                "Provide either virtual_channel_mapping or "
                "additional_virtual_channel_mapping, not both."
            )

        layers = []

        if virtual_channel_mapping is not None:
            # Independent VirtualDCSet
            physical_names = [
                gate.name for gate in virtual_channel_mapping.values()
            ]

            if len(physical_names) != len(set(physical_names)):
                raise ValueError(
                    "Multiple virtual gates cannot map to the same physical gate "
                    "during compensation layer initialization."
                )

            conflicting_names = set(virtual_channel_mapping) & set(physical_names)

            if conflicting_names:
                raise ValueError(
                    f"Virtual and physical gate names overlap: {conflicting_names}"
                )

            channel_mapping = {
                gate.name: gate
                for gate in virtual_channel_mapping.values()
            }

            source_gates = list(virtual_channel_mapping)
            target_gates = physical_names

            allow_rectangular_matrices = True

            layers.append({
                "layer_id": "compensation_layer",
                "source_gates": source_gates,
                "target_gates": target_gates,
                "matrix": np.eye(len(source_gates)).tolist(),
            })

        else:
            # Backward-compatible initialization from VirtualGateSet
            if gate_set_id not in self.virtual_gate_sets:
                raise ValueError(
                    f"Gate set with ID {gate_set_id!r} not in quam."
                )

            vgs = self.virtual_gate_sets[gate_set_id]
            channel_mapping = dict(vgs.channels.items())
            allow_rectangular_matrices = vgs.allow_rectangular_matrices

            # Copy existing virtualization layers.
            for layer in vgs.layers:
                layers.append({
                    "layer_id": layer.id,
                    "source_gates": list(layer.source_gates),
                    "target_gates": list(layer.target_gates),
                    "matrix": [list(row) for row in layer.matrix],
                })

            # Extend the initial compensation layer with additional DC gates.
            if additional_virtual_channel_mapping:
                if not layers or layers[0]["layer_id"] != "compensation_layer":
                    raise ValueError("No initial compensation layer found.")

                first_layer = layers[0]

                existing_names = set(channel_mapping)
                existing_names.update(
                    name
                    for layer in layers
                    for name in layer["source_gates"]
                )

                for virtual_name, gate in additional_virtual_channel_mapping.items():
                    physical_name = gate.name

                    if physical_name in existing_names:
                        raise ValueError(
                            f"Gate {physical_name!r} already exists."
                        )

                    if virtual_name == physical_name or virtual_name in existing_names:
                        raise ValueError(
                            f"Virtual gate {virtual_name!r} already exists "
                            "or conflicts with a physical gate name."
                        )

                    channel_mapping[physical_name] = gate
                    first_layer["source_gates"].append(virtual_name)
                    first_layer["target_gates"].append(physical_name)

                    old_matrix = np.asarray(first_layer["matrix"], dtype=float)
                    n_rows, n_cols = old_matrix.shape

                    new_matrix = np.zeros((n_rows + 1, n_cols + 1))
                    new_matrix[:n_rows, :n_cols] = old_matrix
                    new_matrix[-1, -1] = 1.0

                    first_layer["matrix"] = new_matrix.tolist()

                    existing_names.update([physical_name, virtual_name])

        # Validate channel mapping.
        if not channel_mapping:
            raise ValueError("No channels provided for VirtualDCSet.")

        dc_channels = self.dc_channels

        for name, gate in channel_mapping.items():
            if dc_channels.get(gate.name) is not gate:
                raise ValueError(
                    f"Gate {name!r} is not a registered DC channel."
                )

            if not callable(gate.offset_parameter):
                raise ValueError(
                    f"DC channel {name!r} has no bound offset parameter."
                )

        # Override the initial compensation matrix if provided.
        if matrix is not None:
            if not layers:
                raise ValueError("No compensation layer found.")

            layers[0]["matrix"] = np.asarray(matrix, dtype=float).tolist()

        # Validate all matrices before modifying the machine.
        for layer in layers:
            matrix_array = np.asarray(layer["matrix"], dtype=float)

            expected_shape = (
                len(layer["source_gates"]),
                len(layer["target_gates"]),
            )

            if matrix_array.shape != expected_shape:
                raise ValueError(
                    f"Layer {layer['layer_id']!r}: expected matrix shape "
                    f"{expected_shape}, got {matrix_array.shape}."
                )

            if not np.all(np.isfinite(matrix_array)):
                raise ValueError(
                    f"Layer {layer['layer_id']!r} contains non-finite values."
                )

            if matrix_array.shape[0] == matrix_array.shape[1]:
                if np.linalg.matrix_rank(matrix_array) != matrix_array.shape[0]:
                    raise ValueError(
                        f"Layer {layer['layer_id']!r} is not invertible."
                    )

            elif not allow_rectangular_matrices:
                raise ValueError(
                    f"Layer {layer['layer_id']!r} requires rectangular matrices."
                )

        # Preserve the existing VirtualDCSet for rollback.
        previous_vds = self.virtual_dc_sets.get(gate_set_id)

        try:
            # Register the set before assigning QuAM references.
            self.virtual_dc_sets[gate_set_id] = VirtualDCSet(
                id=gate_set_id,
                channels={},
                allow_rectangular_matrices=allow_rectangular_matrices,
                check_max_voltage=check_max_voltage,
            )

            vds = self.virtual_dc_sets[gate_set_id]

            # Reference existing VoltageGate objects.
            for name, gate in channel_mapping.items():
                vds.channels[name] = gate.get_reference()

            # Initialize virtualization layers.
            for layer in layers:
                vds.add_layer(**layer)

        except Exception:
            # Restore the previous VirtualDCSet if initialization fails.
            if previous_vds is not None:
                self.virtual_dc_sets[gate_set_id] = previous_vds
            else:
                self.virtual_dc_sets.pop(gate_set_id, None)

            raise

    @property
    def voltage_gates(self) -> Dict[str, VoltageGate]:
        """Return all registered voltage gates without duplicating components."""
        gates = {}

        def add_gate(gate):
            if not isinstance(gate, VoltageGate):
                return

            name = gate.name

            if name in gates and gates[name] is not gate:
                raise ValueError(f"Duplicate voltage gate name: {name!r}")

            gates[name] = gate

        for gate in self.physical_channels.values():
            add_gate(gate)

        for collection in (
            self.global_gates,
            self.quantum_dots,
            self.barrier_gates,
            self.sensor_dots,
        ):
            for component in collection.values():
                add_gate(component.physical_channel)

        return gates

    @property
    def dc_channels(self) -> Dict[str, VoltageGate]:
        """Return voltage gates with an external DAC mapping."""
        return {
            name: gate
            for name, gate in self.voltage_gates.items()
            if gate.dac_spec is not None
        }

    def update_cross_compensation_submatrix(
        self,
        virtual_names: List[str],
        channels: List[Channel],
        matrix: Union[List[List[float]], np.ndarray],
        target: Literal["both", "opx", "dc"] = "both",
        *,
        virtual_gate_set_name: Optional[str] = None,
    ) -> None:
        """Update a block of the compensation layer.

        The matrix convention is V_virtual = M @ V_physical.
        Rows correspond to virtual_names and columns correspond to channels.
        """

        if target not in ("both", "opx", "dc"):
            raise ValueError(f"Invalid target: {target}")

        if not virtual_names or not channels:
            raise ValueError("Virtual names and channels must not be empty.")

        channel_names = [channel.name for channel in channels]

        if len(set(virtual_names)) != len(virtual_names):
            raise ValueError("Duplicate virtual gate names.")

        if len(set(channel_names)) != len(channel_names):
            raise ValueError("Duplicate physical channel names.")

        sub = np.asarray(matrix, dtype=float)
        expected_shape = (len(virtual_names), len(channel_names))

        if sub.shape != expected_shape:
            raise ValueError(
                f"Sub-matrix shape mismatch: expected {expected_shape}, got {sub.shape}"
            )

        if not np.all(np.isfinite(sub)):
            raise ValueError("Sub-matrix contains non-finite values.")

        def resolve_gate_set(gate_sets, set_type, set_name=None):
            if set_name is not None:
                if set_name not in gate_sets:
                    raise ValueError(f"No such {set_type}: {set_name}")
                return gate_sets[set_name]

            candidates = []

            for gate_set in gate_sets.values():
                if not gate_set.layers:
                    continue

                layer = gate_set.layers[0]

                if (
                    all(name in layer.source_gates for name in virtual_names)
                    and all(name in layer.target_gates for name in channel_names)
                ):
                    candidates.append(gate_set)

            if not candidates:
                raise ValueError(
                    f"No {set_type} contains all requested virtual gates and channels."
                )

            if len(candidates) > 1:
                raise ValueError(
                    f"Multiple {set_type}s match. Please specify virtual_gate_set_name."
                )

            return candidates[0]

        def prepare_matrix(gate_set):
            if not gate_set.layers:
                raise ValueError(f"Gate set {gate_set.id} has no compensation layer.")

            layer = gate_set.layers[0]

            row_index = {name: i for i, name in enumerate(layer.source_gates)}
            column_index = {name: i for i, name in enumerate(layer.target_gates)}

            missing_virtual = [name for name in virtual_names if name not in row_index]
            missing_physical = [name for name in channel_names if name not in column_index]

            if missing_virtual or missing_physical:
                raise ValueError(
                    f"Missing gates in {gate_set.id}: "
                    f"virtual={missing_virtual}, physical={missing_physical}"
                )

            full_matrix = np.asarray(layer.matrix, dtype=float).copy()

            rows = [row_index[name] for name in virtual_names]
            columns = [column_index[name] for name in channel_names]

            full_matrix[np.ix_(rows, columns)] = sub

            if not np.all(np.isfinite(full_matrix)):
                raise ValueError(f"Matrix in {gate_set.id} contains non-finite values.")

            if full_matrix.shape[0] != full_matrix.shape[1]:
                raise ValueError(f"Compensation matrix in {gate_set.id} must be square.")

            if np.linalg.matrix_rank(full_matrix) != full_matrix.shape[0]:
                raise ValueError(f"Compensation matrix in {gate_set.id} is singular.")

            return layer, full_matrix.tolist()

        updates = []

        if target in ("opx", "both"):
            vgs = resolve_gate_set(
                self.virtual_gate_sets, "VirtualGateSet", virtual_gate_set_name
            )
            updates.append(prepare_matrix(vgs))

        if target in ("dc", "both"):
            dc_set_name = vgs.id if target == "both" else virtual_gate_set_name

            vds = resolve_gate_set(
                self.virtual_dc_sets, "VirtualDCSet", dc_set_name
            )
            updates.append(prepare_matrix(vds))

        # Apply updates only after all candidate matrices have been validated.
        for layer, new_matrix in updates:
            layer.matrix = new_matrix

    def update_full_cross_compensation(
        self,
        compensation_matrix: Union[List[List[float]], np.ndarray],
        virtual_gate_set_name: Optional[str] = None,
        target: Literal["both", "opx", "dc"] = "both",
    ) -> None:
        """Replace the full compensation matrix of the selected gate set.

        The matrix convention is V_virtual = M @ V_physical.

        For target="opx" or target="both", the input matrix follows the
        VirtualGateSet source and target gate ordering.

        For target="dc", the input matrix follows the VirtualDCSet ordering.

        When target="both", only the coefficients shared with the
        VirtualGateSet are updated in the VirtualDCSet. Additional
        DC-only coefficients are preserved.
        """

        if target not in ("both", "opx", "dc"):
            raise ValueError(f"Invalid target: {target}")

        # Select the reference gate set.
        if target == "dc":
            gate_sets = self.virtual_dc_sets
            set_type = "VirtualDCSet"
        else:
            gate_sets = self.virtual_gate_sets
            set_type = "VirtualGateSet"

        if not gate_sets:
            raise ValueError(f"No {set_type} is available.")

        if virtual_gate_set_name is None:
            virtual_gate_set_name = next(iter(gate_sets))

        if virtual_gate_set_name not in gate_sets:
            raise ValueError(
                f"No such {set_type}: {virtual_gate_set_name}"
            )

        gate_set = gate_sets[virtual_gate_set_name]

        if not gate_set.layers:
            raise ValueError(
                f"Gate set {virtual_gate_set_name} has no compensation layer."
            )

        layer = gate_set.layers[0]

        virtual_names = list(layer.source_gates)
        channels = [
            gate_set.channels[name]
            for name in layer.target_gates
        ]

        # Reuse the validated submatrix update API.
        self.update_cross_compensation_submatrix(
            virtual_names=virtual_names,
            channels=channels,
            matrix=compensation_matrix,
            target=target,
            virtual_gate_set_name=virtual_gate_set_name,
        )

    def step_to_voltage(
        self, voltages: Dict, default_to_zero: bool = False, gate_set_name: str = None
    ) -> None:
        """
        Input a dict of {qubit_name : voltage}, which will be resolved internally.
        If default_to_zero = True, then all the unnamed qubit values will be defaulted to zero.
        If default_to_zero = False, then unnamed qubits will be kept at their last tracked level.
        """
        if gate_set_name is not None and gate_set_name not in list(self.virtual_gate_sets.keys()):
            raise ValueError("Gate Set not found in Quam")
        if gate_set_name is None:
            gate_set_name = list(self.virtual_gate_sets.keys())[0]
        new_sequence = self.virtual_gate_sets[gate_set_name].new_sequence(
            track_integrated_voltage=self.track_integrated_voltage,
            enforce_qua_calcs=self.track_integrated_voltage,
            limit_play_commands=self.limit_play_commands,
        )

        actual_voltages = {}
        for name, value in voltages.items():
            if name in self.qubits:
                actual_voltages[self.qubits[name].quantum_dot.id] = value
            else:
                actual_voltages[name] = value

        if not default_to_zero:
            for qubit, qubit_obj in self.qubits.items():
                if qubit in voltages:
                    continue
                else:
                    voltages[qubit] = qubit_obj.current_voltage

        new_sequence.step_to_voltages(actual_voltages)

    def initialise(self, qubit_name: str) -> None:
        if qubit_name not in self.qubits:
            raise ValueError(
                f"Qubit {qubit_name} not in registered qubits: {list(self.qubits.keys())}"
            )

        try:
            self.qubits[qubit_name].initialisation()
        except:
            raise RuntimeError(f"Failed to initialise qubit {qubit_name}")

    def connect(
        self, skip_dacs: bool = True, reset_voltages: bool = False, timeout: Optional[float] = None
    ) -> QuantumMachinesManager:
        """Open a Quantum Machine Manager with the credentials ("host" and "cluster_name") as defined in the network file.

        Args:
            skip_dacs (bool): Whether to connect to the registered DACs. Default is True.
            reset_voltages (bool): Whether to reset the voltages of each of the channels to the last-applied voltage, saved in the Quam state.
            skip_dacs (bool): Whether to connect to the registered DACs.
            timeout: Timeout in seconds for gRPC API calls including program compilation.
                Defaults to the QM SDK default (120 s). Increase for programs with many
                QUA variables that take longer to compile.

        Returns:
            QuantumMachinesManager: The opened Quantum Machine Manager.
        """
        settings = dict(
            host=self.network["host"],
            cluster_name=self.network["cluster_name"],
            octave=self.get_octave_config(),
        )
        if "port" in self.network:
            settings["port"] = self.network["port"]
        if timeout is not None:
            settings["timeout"] = timeout
        self.qmm = QuantumMachinesManager(**settings)

        ## TODO: need to also call self.create_virtual_dc_set("main_qpu") every time?
        if self.dac_config and not skip_dacs:
            self.connect_to_external_source(reset_voltages)
        return self.qmm

    def get_octave_config(self) -> QmOctaveConfig:
        """Return the Octave configuration."""
        octave_config = None
        for octave in self.octaves.values():
            if octave_config is None:
                octave_config = octave.get_octave_config()
        return octave_config

    def declare_qua_variables(
        self,
        num_IQ_pairs: Optional[int] = None,
    ) -> tuple[
        list[QuaVariable],
        list[StreamType],
        list[QuaVariable],
        list[StreamType],
        QuaVariable,
        StreamType,
    ]:
        """Macro to declare the necessary QUA variables for all qubits.

        Args:
            num_IQ_pairs (Optional[int]): Number of IQ pairs (I and Q variables) to declare.
                If None, it defaults to the number of qubits in `self.quantum_dots`.

        Returns:
            tuple: A tuple containing lists of QUA variables and streams.
        """
        if num_IQ_pairs is None:
            num_IQ_pairs = len(self.quantum_dots)

        n = declare(int)
        n_st = declare_stream()
        I = [declare(fixed) for _ in range(num_IQ_pairs)]
        Q = [declare(fixed) for _ in range(num_IQ_pairs)]
        I_st = [declare_stream() for _ in range(num_IQ_pairs)]
        Q_st = [declare_stream() for _ in range(num_IQ_pairs)]
        return I, I_st, Q, Q_st, n, n_st

    def initialize_qpu(self, **kwargs):
        """Initialize the QPU with the specified settings."""
        pass

    def to_dict(self, follow_references=False, include_defaults=False):
        # Ensure that all the current_external_voltage values in VoltageGates are synchronised to the actual value, right before serialisation. This
        # ensures that the right value is saved.
        for ch in self.dc_channels.values():
            if callable(ch.offset_parameter):
                ch.current_external_voltage = float(ch.offset_parameter())

        d = super().to_dict(
            follow_references=follow_references,
            include_defaults=include_defaults,
        )

        # We treat the voltage_sequences as a runtime helper, and not as a Quam component. That way, it does not get serialised.
        # All the relevant information about the sequence (points, macros) are stored on the QuantumDot/Qubit level and/or the VirtualGateSet level.
        d.pop("voltage_sequences", None)
        d.pop("dacs", None)

        return d

    def set_dac_config(self, config: Optional[Dict[str, Any]]) -> None:
        """Set DAC driver entries by name. Persisted in ``wiring.json`` (with ``wiring`` / ``network``).

        Pass a dict mapping logical DAC names (e.g. ``qdac1``, ``main``) to driver specs. If you
        pass a single-driver flat dict (with top-level ``driver_module``), it is wrapped as
        ``{"main": config}``.

        Each spec may include ``close_method``: a string naming the driver method used
        by :meth:`disconnect_from_external_source` (for example ``"close"``). Omit it
        if the driver does not need explicit teardown.
        """
        if not config:
            self.dac_config = {"qdac": None}
            return
        if "driver_module" in config:
            self.dac_config = {"main": dict(config)}
        else:
            self.dac_config = {
                k: dict(v) if isinstance(v, Mapping) else v for k, v in config.items()
            }

    @classmethod
    def load(
        cls,
        filepath_or_dict: Optional[Union[str, Path, dict]] = None,
        validate_type: bool = True,
        fix_attrs: bool = True,
    ):
        """Load machine, recreate runtime voltage sequences, and wire macros."""
        instance = super().load(
            filepath_or_dict=filepath_or_dict,
            validate_type=validate_type,
            fix_attrs=fix_attrs,
        )
        instance.voltage_sequences = {}

        # Recreate voltage sequences for each virtual gate set
        for gate_set_id, vgs in instance.virtual_gate_sets.items():
            instance.voltage_sequences[gate_set_id] = vgs.new_sequence(
                track_integrated_voltage=instance.track_integrated_voltage,
                enforce_qua_calcs=instance.track_integrated_voltage,
                limit_play_commands=instance.limit_play_commands,
            )

        # We can also update the state_tracker here to hold the value held by QuantumDot.current_voltage.

        from quam_builder.architecture.quantum_dots.macro_engine import (
            wire_machine_macros,
        )

        wire_machine_macros(instance, fill_only=True)

        return instance

    def save(
        self,
        path: Optional[Union[Path, str]] = None,
        content_mapping: Optional[Dict[str, str]] = None,
        include_defaults: bool = False,
        ignore: Optional[Sequence[str]] = None,
    ):
        super().save(
            path,
            content_mapping,
            include_defaults,
            ignore,
        )
