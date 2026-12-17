import numpy as np
from typing import Dict, List
from dataclasses import field
import warnings

from quam.core import quam_dataclass, macro
from quam.components import QuantumComponent
from .virtual_gate_set import VirtualizationLayer
from .voltage_gate import VoltageGate

from quam_builder.architecture.quantum_dots.components.gate_set import VoltageTuningPoint

__all__ = ["VirtualDCSet"]


@quam_dataclass
class VirtualDCSet(QuantumComponent):
    """
    A set of DC virtual gates that can be used to create a virtual gate layer independent of the OPX.
    A VirtualDCSet manages a collection of VoltageGate channels, and allows collective control of their
    DC offsets.

    The VirtualDCSet allows one to:
    - Add any number of virtualization layers onto any subset of physical or virtual gates,
      using user-defined matrices (square by default, or rectangular when enabled)
    - Define named voltage tuning points (macros), which can consist of any combination of
      physical and virtual gates, that can be reused across sequences
    - Resolve voltages for all gates, even if the input voltages contain both physical
      and virtual gates; with default fallbacks

    Attributes:
        layers: A list of `VirtualizationLayer` objects, applied sequentially.
        allow_rectangular_matrices: Enables pseudo-inverse based resolution so layers
            may use non-square matrices.
        channels: Physical channels are `VoltageGate` instances that the virtual
            gates ultimately resolve to.
        check_max_voltage: A bool option, whether to enforce a strict absolute voltage 
            limit on the PHYSICAL outputs of the DAC. The limits are defined as max_voltage, min_voltage, 
            and max_step_size in the limits Dict of the dac_spec. 

    Example:
        >>> from quam.components.channels import SingleChannel
        >>> # Create channels for a quantum dot
        >>> plunger_ch = VoltageGate("plunger", ...)
        >>> barrier_ch = VoltageGate("barrier", ...)
        >>>
        >>> # Create virtual DC set
        >>> dot_gates = VirtualDCSet(
        ...     id="Dots DC",
        ...     channels={"plunger": plunger_ch, "barrier": barrier_ch}
        ... )
        >>>
        >>> # Create any number of virtualization layers
        >>> dot_gates.add_layer(
        ...     source_gates = ["virtual1", "virtual2"],
        ...     target_gates=["plunger", "barrier"],
        ...     matrix = [[1, 0.3],[0.4, 1]]
        ... )
        >>>
        >>> # Add voltage tuning points
        >>> dot_gates.add_point("load", {"virtual1": 0.5, "barrier": -0.2}, 1000)
        >>> dot_gates.add_point("measure", {"plunger": 0.3, "virtual2": 0.1}, 500)
        >>>
    """

    id: str = None
    channels: Dict[str, VoltageGate]
    layers: List[VirtualizationLayer] = field(default_factory=list)
    allow_rectangular_matrices: bool = False

    check_max_voltage: bool = True

    _current_physical_voltages: Dict[str, float] = field(default_factory=dict)
    _current_levels: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self):
        # Checks removed for now. Once flow is more defined, will re-instate.

        # # Check for offset_parameter in all the channels
        # for channel in self.channels.values():
        #     if channel.offset_parameter is None:
        #         import warnings
        #         warnings.warn(f"Channel {channel.id} does not have an associated offset_parameter. Set this first")

        # # Instantiate all the physical voltages in full voltages dict
        # for name, channel in self.channels.items():
        #     self._current_physical_voltages[name] = channel.offset_parameter()
        # all_voltages = self.all_current_voltages
        # for name in self.valid_channel_names:
        #     self._current_levels[name] = all_voltages[name]
        pass

    @property
    def name(self):
        return self.id

    @property
    def current_physical_voltages(self) -> Dict[str, float]:
        """Query, update and return the current dict of all physical voltages"""
        for name, channel in self.channels.items():
            self._current_physical_voltages[name] = channel.offset_parameter()
        return self._current_physical_voltages

    def _populate_virtual_gate_voltages(self, physical_voltages_dict):
        """Use a dictionary of physical voltages to calculate the values of all virtual gates in the system."""
        full_voltages_dict = physical_voltages_dict.copy()

        # Build the dict layer by layer. First layer should always be mapped to the physical anyway
        # With each iteration, the new dict should be updated, so all the virtual values will be
        # updated depending on the current physical ones.
        for layer in self.layers:
            target_names = layer.target_gates
            source_names = layer.source_gates
            target_voltages_array = np.array([full_voltages_dict[name] for name in target_names])
            matrix_array = np.asarray(layer.matrix, dtype=float)
            source_voltages_array = matrix_array @ target_voltages_array
            for idx, name in enumerate(source_names):
                full_voltages_dict[name] = source_voltages_array[idx]
        self._current_levels = full_voltages_dict.copy()
        return full_voltages_dict

    @property
    def all_current_voltages(self) -> Dict[str, float]:
        """A property to return a dict of the current virtual voltages, as constructed by the current physical voltages"""
        full_voltages_dict = self.current_physical_voltages.copy()
        return self._populate_virtual_gate_voltages(full_voltages_dict)

    @property
    def valid_channel_names(self) -> list[str]:
        """Return physical and virtual gate names in their definition order."""
        virtual_channels = list(
            dict.fromkeys(ch for layer in self.layers for ch in layer.source_gates)
        )
        return list(self.channels) + virtual_channels

    def add_point(
        self,
        name: str,
        voltages: Dict[str, float],
        duration: int,
        relative_to_current: bool = False,
    ) -> None:
        """Register a named DC tuning point.

        By default, voltages are stored as absolute DC values.
        If relative_to_current is True, each supplied value is
        interpreted as an offset from the current DC coordinate
        of the corresponding physical or virtual gate.

        The resulting absolute coordinates are stored in the point.
        """
        invalid_channel_names = set(voltages) - set(self.valid_channel_names)

        if invalid_channel_names:
            raise ValueError(
                f"Channel(s) '{invalid_channel_names}' specified in voltages for point "
                f"'{name}' are not part of this VirtualDCSet."
            )

        if relative_to_current:
            current_voltages = self.all_current_voltages
            point_voltages = {
                gate: current_voltages[gate] + float(delta) for gate, delta in voltages.items()
            }
        else:
            point_voltages = {gate: float(value) for gate, value in voltages.items()}

        if not hasattr(self, "macros") or self.macros is None:
            self.macros: Dict[str, macro.QuamMacro] = {}

        self.macros[name] = VoltageTuningPoint(
            voltages=point_voltages,
            duration=duration,
        )

    def _validate_new_layer(
        self,
        layer_id: str,
        source_gates: List[str],
        target_gates: List[str],
        matrix: List[List[float]],
    ) -> None:
        """
        Validates the new layer to be added to the VirtualDCSet.

        Checks:
        - Each target gate must correspond to a lower layer source gate
          or physical channel
        - Target gates may be shared across multiple layers, enablingbranching virtual gate structures
        - Each source gate must not be a source gate in any previous layer
        - Each source gate must not be a target gate in any previous layer
        - Matrix dimensions match the number of source/target gates
        - Matrix is square and invertible unless ``allow_rectangular_matrices`` is True

        Args:
            source_gates: A list of names for the virtual gates in this layer.
            target_gates: A list of names for the physical (or underlying virtual)
                          gates that this layer maps to.
            matrix: Map from target gates to source gates. Shape
                ``(len(source_gates), len(target_gates))``, with
                ``V_source = M @ V_target``. Rows follow ``source_gates`` and
                columns follow ``target_gates``.

        Raises:
            ValueError: If any of the checks fail.
        """
        existing_layer_names = set()
        existing_source_gates = set()
        existing_target_gates = set()
        for lyr in self.layers:
            existing_source_gates.update(lyr.source_gates)
            existing_target_gates.update(lyr.target_gates)
            if lyr.id is not None:
                existing_layer_names.add(lyr.id)

        # Check 1: Each target gate must correspond to a lower layer source gate or
        # physical channel.
        # This check is implicitly handled if we consider that target_gates of the
        # first layer must be present in self.channels (physical gates).
        # For subsequent layers, target_gates must be source_gates of previous layers.
        if self.layers:  # Not the first layer
            # Get all source gates from previous layers
            all_previous_source_gates = set()
            for lyr in self.layers:  # Iterate through existing layers before adding the new one
                all_previous_source_gates.update(lyr.source_gates)

            # Combine with physical channels for the very first layer's target check
            valid_target_options = all_previous_source_gates.union(set(self.channels))
        else:  # First layer
            valid_target_options = set(self.channels)

        for tg in target_gates:
            if tg not in valid_target_options:
                raise ValueError(
                    f"Target gate '{tg}' in new layer does not correspond to any "
                    f"source gate of a previous layer or a physical channel. "
                    f"Valid options are: {valid_target_options}"
                )

        # Check 2: Each source gate must not be a source gate in any previous layer
        for sg in source_gates:
            if sg in existing_source_gates:
                raise ValueError(
                    f"Source gate '{sg}' in new layer is already a source gate in a "
                    f"previous layer. Existing source gates: {existing_source_gates}"
                )

        # Check 3: Each source gate must not be a target gate in any previous layer
        for sg in source_gates:
            if sg in existing_target_gates:
                raise ValueError(
                    f"Source gate '{sg}' in new layer is already a target gate in a "
                    f"previous layer. Existing target gates: {existing_target_gates}"
                )

        # Check 4: The layer name must be unique
        for lyr in self.layers:
            if layer_id == lyr.id:
                raise ValueError(f"Layer name '{layer_id}' is already used in a previous layer.")

        matrix_array = np.array(matrix, dtype=float)
        expected_shape = (len(source_gates), len(target_gates))
        if matrix_array.shape != expected_shape:
            raise ValueError(
                "Matrix dimensions do not match source/target gate counts. "
                f"Expected {expected_shape}, got {matrix_array.shape}"
            )

        is_square = matrix_array.shape[0] == matrix_array.shape[1]
        if not is_square and not self.allow_rectangular_matrices:
            raise ValueError(
                f"Matrix must be square when allow_rectangular_matrices is False. "
                f"Got shape {matrix_array.shape}"
            )

        if is_square:
            # Check 6: Matrix must be invertible (non-zero determinant)
            try:
                det = np.linalg.det(matrix_array)
                if abs(det) < 1e-10:  # Use small tolerance for floating point
                    raise ValueError(f"Matrix is not invertible (determinant ≈ 0): {det}")
            except np.linalg.LinAlgError as e:
                raise ValueError(f"Matrix inversion failed: {e}")

    def add_layer(
        self,
        source_gates: List[str],
        target_gates: List[str],
        matrix: List[List[float]],
        layer_id: str = None,
    ) -> VirtualizationLayer:
        """
        Adds a new virtualization layer to the VirtualDCSet.

        Args:
            source_gates: A list of names for the virtual gates in this layer.
            target_gates: A list of names for the physical (or underlying virtual)
                          gates that this layer maps to.
            matrix: Map from target gates to source gates. Shape
                ``(len(source_gates), len(target_gates))``, with
                ``V_source = M @ V_target``. Rows follow ``source_gates`` and
                columns follow ``target_gates``.

        Returns:
            The created VirtualizationLayer object.
        """
        self._validate_new_layer(layer_id, source_gates, target_gates, matrix)

        matrix_array = np.array(matrix, dtype=float)
        use_pseudoinverse = matrix_array.shape[0] != matrix_array.shape[1]

        virtualization_layer = VirtualizationLayer(
            id=layer_id,
            source_gates=source_gates,
            target_gates=target_gates,
            matrix=matrix,
            use_pseudoinverse=use_pseudoinverse,
        )
        self.layers.append(virtualization_layer)

        # Populate the new layer
        all_voltages = self.all_current_voltages
        self._current_levels.update(all_voltages)
        return virtualization_layer

    def add_to_layer(  # pylint: disable=too-many-statements
        self,
        layer_id: str,
        source_gates: List[str],
        target_gates: List[str],
        matrix: List[List[float]],
    ) -> VirtualizationLayer:
        if not self.allow_rectangular_matrices:
            raise ValueError(
                "add_to_layer requires allow_rectangular_matrices=True to enable "
                "non-square virtual gate layers."
            )

        if not self.layers:
            return self.add_layer(
                layer_id=layer_id,
                source_gates=source_gates,
                target_gates=target_gates,
                matrix=matrix,
            )

        # Check: matrix shape validation
        matrix_array = np.array(matrix, dtype=float)
        expected_shape = (len(source_gates), len(target_gates))
        if matrix_array.shape != expected_shape:
            raise ValueError(
                "Matrix dimensions do not match source/target gate counts. "
                f"Expected {expected_shape}, got {matrix_array.shape}"
            )

        target_overlap_layer = next((lyr for lyr in self.layers if lyr.id == layer_id), None)

        if target_overlap_layer is None:
            return self.add_layer(
                layer_id=layer_id,
                source_gates=source_gates,
                target_gates=target_gates,
                matrix=matrix,
            )

        layer = target_overlap_layer
        existing_targets = list(layer.target_gates)
        existing_sources = list(layer.source_gates)

        new_targets = []
        for target in target_gates:
            if target not in existing_targets:
                existing_targets.append(target)
                new_targets.append(target)

        full_matrix = np.asarray(layer.matrix, dtype=float)

        if new_targets:
            zeros_to_add = np.zeros((full_matrix.shape[0], len(new_targets)))
            full_matrix = np.hstack([full_matrix, zeros_to_add])

        source_rows: list[tuple[str, np.ndarray, list[tuple[str, float]]]] = []
        for idx, source in enumerate(source_gates):
            source_row = np.zeros((len(existing_targets),), dtype=float)
            target_value_pairs = []
            for col_idx, target in enumerate(target_gates):
                target_position = existing_targets.index(target)
                value = matrix_array[idx][col_idx]
                source_row[target_position] = value
                target_value_pairs.append((target, value))
            source_rows.append((source, source_row, target_value_pairs))

        rows_to_append = []
        sources_to_append = []
        for source, row_vector, target_pairs in source_rows:
            if source in existing_sources:
                row_idx = existing_sources.index(source)
                for target, value in target_pairs:
                    target_position = existing_targets.index(target)
                    old_value = full_matrix[row_idx, target_position]
                    if not np.isclose(old_value, value):
                        warnings.warn(
                            f"Overwriting virtualization matrix element for source '{source}' "
                            f"and target '{target}' in layer "
                            f"'{layer.id if hasattr(layer, 'id') else 'unnamed'}'.",
                            UserWarning,
                        )
                    full_matrix[row_idx, target_position] = value
            else:
                rows_to_append.append(row_vector)
                sources_to_append.append(source)

        if rows_to_append:
            full_matrix = np.vstack([full_matrix] + rows_to_append)
            existing_sources.extend(sources_to_append)

        layer.source_gates = existing_sources
        layer.target_gates = existing_targets
        layer.matrix = full_matrix.tolist()
        layer.use_pseudoinverse = True
        # Populate the new layer
        all_voltages = self.all_current_voltages
        self._current_levels.update(all_voltages)
        return layer

    def resolve_voltages(
        self, voltages: Dict[str, float], allow_extra_entries: bool = False
    ) -> Dict[str, float]:
        """
        Resolves all virtual gate voltages to physical gate voltages by applying
        all virtualization layers in reverse order.

        Args:
            voltages: A dictionary mapping gate names (virtual or physical) to
                      voltages.
            allow_extra_entries: If True, gates in `voltages` that are not
                part of this VirtualDCSet (neither physical nor virtual)
                will be ignored. If False, a ValueError will be raised.

        Returns:
            A dictionary mapping physical gate names to their fully resolved
            voltages.
        """

        # If not allowing extra entries, check that all keys in voltages are either
        # physical channels or virtual channels defined in any layer.
        if not allow_extra_entries:
            # Find any keys in voltages that are not recognized
            extra_channels = set(voltages) - set(self.valid_channel_names)
            if extra_channels:
                raise ValueError(
                    f"Channels {extra_channels} in voltages that are not part of the "
                    f"VirtualDCSet.channels: {self.channels}"
                )

        # Start with a copy of the input voltages to avoid mutating the original
        resolved_voltages = voltages.copy()

        # Apply each virtualization layer in reverse order (from highest to lowest)
        # Each layer resolves its virtual gates to the next lower layer
        for layer in reversed(self.layers):
            resolved_voltages = layer.resolve_voltages(resolved_voltages, allow_extra_entries=True)

        base_resolved_voltages = {}
        for ch_name in self.channels:
            base_resolved_voltages[ch_name] = resolved_voltages.get(ch_name, 0.0)

        return base_resolved_voltages

    def _validate_physical_deltas(
        self,
        current_voltages: Dict[str, float],
        physical_deltas: Dict[str, float],
    ) -> None:
        """Validate all resolved physical voltage changes before applying them."""

        for name, delta_v in physical_deltas.items():
            current_v = current_voltages[name]
            applied_total = current_v + delta_v

            if not np.isfinite(applied_total) or not np.isfinite(delta_v):
                raise ValueError(f"Non-finite voltage or voltage change on channel {name}.")

            if not self.check_max_voltage:
                continue

            dac_spec = getattr(self.channels[name], "dac_spec", None)

            if dac_spec is None:
                warnings.warn(f"dac_spec for channel {name} not found. Skipping.")
                continue

            limits = dac_spec.limits
            max_v = limits.get("max_voltage", None)
            min_v = limits.get("min_voltage", None)
            max_step_size = limits.get("max_step_size", None)

            if max_step_size is not None and abs(delta_v) > max_step_size:
                raise ValueError(
                    f"Resolved physical voltage change on channel {name} "
                    f"exceeds step size limit of ±{max_step_size}V. "
                    f"Tried to add {delta_v}V"
                )

            if max_v is not None and applied_total > max_v:
                raise ValueError(
                    f"Resolved physical voltage on channel {name} "
                    f"exceeds limit of +{max_v}V. "
                    f"Tried to apply {applied_total}V"
                )

            if min_v is not None and applied_total < min_v:
                raise ValueError(
                    f"Resolved physical voltage on channel {name} "
                    f"exceeds limit of {min_v}V. "
                    f"Tried to apply {applied_total}V"
                )

    def _apply_physical_deltas(
        self,
        current_voltages: Dict[str, float],
        physical_deltas: Dict[str, float],
        resync: bool = True,
    ) -> None:
        """Validate and apply physical voltage changes, then update the cache."""

        physical_voltages = {name: current_voltages[name] for name in self.channels}

        # Validate all channels before applying any voltage changes.
        self._validate_physical_deltas(
            current_voltages=physical_voltages,
            physical_deltas=physical_deltas,
        )

        try:
            for name, delta_v in physical_deltas.items():
                if delta_v == 0.0:
                    continue

                target_voltage = physical_voltages[name] + delta_v
                self.channels[name].offset_parameter(target_voltage)
                physical_voltages[name] = target_voltage

        # VISA communication error
        except Exception:
            self._current_physical_voltages.clear()
            self._current_levels.clear()

            for channel in self.channels.values():
                param = channel.offset_parameter
                if param is not None:
                    param.cache.invalidate()

            raise

        # Update the physical and virtual voltage caches.
        if resync:
            self._current_levels = self.all_current_voltages.copy()
        else:
            self._current_physical_voltages = physical_voltages.copy()
            self._current_levels = self._populate_virtual_gate_voltages(physical_voltages)

    def set_voltages(
        self,
        voltages: Dict[str, float],
        requery: bool = True,
        resync: bool = True,
    ) -> None:
        """Set absolute physical or virtual voltage coordinates.

        Args:
            voltages: Absolute target voltages for physical or virtual gates.
            requery: Query the DAC before calculating voltage changes.
                If False, use the current VirtualDCSet cache.
            resync: Query the DAC after applying the voltage changes.
                If False, update the cache using the calculated voltages.
        """

        if requery:
            current_volts_dict = self.all_current_voltages.copy()
        else:
            current_volts_dict = self._current_levels.copy()

        # Convert absolute target voltages into voltage displacements.
        deltas = {
            name: new_value - current_volts_dict.get(name, 0.0)
            for name, new_value in voltages.items()
        }

        physical_deltas = self.resolve_voltages(deltas)

        self._apply_physical_deltas(
            current_voltages=current_volts_dict,
            physical_deltas=physical_deltas,
            resync=resync,
        )

    def increment_voltages(
        self,
        voltages: Dict[str, float],
        requery: bool = True,
        resync: bool = True,
    ) -> None:
        """Apply relative voltage changes to physical or virtual gates.

        Args:
            voltages: Relative voltage displacements in volts.
                Contributions from multiple gates are added together.
            requery: Query the DAC before applying the voltage changes.
                If False, use the current VirtualDCSet cache.
            resync: Query the DAC after applying the voltage changes.
                If False, update the cache using the calculated voltages.
        """

        if requery:
            current_volts_dict = self.all_current_voltages.copy()
        else:
            current_volts_dict = self._current_levels.copy()

        # The input voltages are already relative displacements.
        physical_deltas = self.resolve_voltages(voltages)

        self._apply_physical_deltas(
            current_voltages=current_volts_dict,
            physical_deltas=physical_deltas,
            resync=resync,
        )

    def get_voltage(self, name: str, requery: bool = False) -> float:
        """
        Return the value of a particular voltage (physical or virtual) from the VirtualDCSet.
        If requery = True, then this will:
            1. Measure the physical outputs of the offset_parameter
            2. Calculate the virtual structure of the entire VirtualDCSet
            3. Return the relevant float value of the desired virtual gate name
        If requery = False, then the value will be extracted from the cached dict.
        """
        if name not in self.valid_channel_names:
            raise ValueError(f"Channel {name} not in list of valid channel names")
        if requery:
            return self.all_current_voltages[name]
        return self._current_levels.get(name, 0.0)

    def go_to_point(self, name: str) -> None:
        if name not in self.macros:
            raise ValueError(
                f"Point name {name} not in registered macros: {list(self.macros.keys())}"
            )
        point = self.macros[name]
        self.set_voltages(point.voltages)

    def sync_from_parameter_cache(
        self,
        *,
        query_if_invalid: bool = False,
    ) -> Dict[str, float]:
        """Synchronize physical and virtual voltages from QCoDeS parameter caches.

        Hardware queries are avoided unless query_if_invalid is enabled.
        """

        physical_voltages = {}

        for name, channel in self.channels.items():

            param = channel.offset_parameter

            if param is None:
                raise RuntimeError(f"No offset_parameter bound for {name!r}.")

            cache = param.cache
            value = cache.get(get_if_invalid=False) if cache.valid else None

            if value is None:
                if not query_if_invalid:
                    raise RuntimeError(f"No valid cached voltage for {name!r}.")

                value = param.get()

            value = float(value)

            if not np.isfinite(value):
                raise ValueError(f"Non-finite DC voltage for {name!r}.")

            physical_voltages[name] = value

        all_voltages = self._populate_virtual_gate_voltages(physical_voltages)
        self._current_physical_voltages = physical_voltages.copy()

        return all_voltages.copy()