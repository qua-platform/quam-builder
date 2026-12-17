import numpy as np
import pytest
from quam_builder.architecture.quantum_dots.components import (
    VirtualDCSet,
    VoltageGate,
)
from quam_builder.architecture.quantum_dots.components.dac_spec import DacSpec
from unittest.mock import Mock
from qcodes.parameters import ManualParameter


class FakeOffsetParameter:
    """Minimal in-memory parameter for testing without a DAC."""

    def __init__(self, initial=0.0):
        self._value = float(initial)

    def __call__(self, value=None):
        if value is not None:
            self._value = float(value)
        return self._value


def make_dc_set():
    channels = {}

    for i, name in enumerate(["P1", "P2", "B12"]):
        gate = VoltageGate(id=name, opx_output=("con1", i + 1))
        gate.offset_parameter = FakeOffsetParameter()
        channels[name] = gate

    return VirtualDCSet(id="test_vdc", channels=channels)

def make_cached_dc_set():
    """Create a DC set with in-memory QCoDeS parameters."""
    vds = make_dc_set()

    for i, (name, gate) in enumerate(vds.channels.items()):
        parameter = ManualParameter(
            name=name,
            initial_value=0.0,
        )

        mock_parameter = Mock(wraps=parameter)
        mock_parameter.cache = parameter.cache
        mock_parameter.get = Mock(wraps=parameter.get)

        gate.offset_parameter = mock_parameter
        gate.dac_spec = DacSpec(output_port=i + 1)

    vds.sync_from_parameter_cache()

    # Exclude initialization calls from test assertions.
    for channel in vds.channels.values():
        channel.offset_parameter.reset_mock()
        channel.offset_parameter.get.reset_mock()

    return vds

def to_quam_matrix(apply_matrix):
    return np.linalg.inv(np.asarray(apply_matrix, dtype=float).T).tolist()


def make_branching_dc_set():
    vds = make_dc_set()

    vds.add_layer(
        layer_id="normalized",
        source_gates=["nP1", "nP2"],
        target_gates=["P1", "P2"],
        matrix=[[1.0, 0.0], [0.0, 1.0]],
    )

    vds.add_layer(
        layer_id="detuning",
        source_gates=["e", "u"],
        target_gates=["nP1", "nP2"],
        matrix=to_quam_matrix(
            [
                [1.0, -1.0],
                [1.0, 1.0],
            ]
        ),
    )

    vds.add_layer(
        layer_id="barrier_compensation",
        source_gates=["J12", "y1", "y2"],
        target_gates=["B12", "nP1", "nP2"],
        matrix=to_quam_matrix(
            [
                [1.0, -0.2, -0.3],
                [0.0, 1.0, 0.0],
                [0.0, 0.0, 1.0],
            ]
        ),
    )

    return vds


def test_shared_targets_across_layers():
    vds = make_branching_dc_set()

    r_e = vds.resolve_voltages({"e": 0.1})
    r_j = vds.resolve_voltages({"J12": 0.2})
    r_both = vds.resolve_voltages({"e": 0.1, "J12": 0.2})

    np.testing.assert_allclose(
        [r_e["P1"], r_e["P2"], r_e["B12"]],
        [0.1, -0.1, 0.0],
        atol=1e-12,
    )

    np.testing.assert_allclose(
        [r_j["P1"], r_j["P2"], r_j["B12"]],
        [-0.04, -0.06, 0.2],
        atol=1e-12,
    )

    np.testing.assert_allclose(
        [r_both["P1"], r_both["P2"], r_both["B12"]],
        [0.06, -0.16, 0.2],
        atol=1e-12,
    )

    for gate in vds.channels:
        assert np.isclose(r_both[gate], r_e[gate] + r_j[gate])


def test_valid_channel_names_preserves_order():
    vds = make_branching_dc_set()

    assert vds.valid_channel_names == [
        "P1",
        "P2",
        "B12",
        "nP1",
        "nP2",
        "e",
        "u",
        "J12",
        "y1",
        "y2",
    ]


def test_add_to_layer_with_shared_targets():
    vds = make_dc_set()
    vds.allow_rectangular_matrices = True

    vds.add_layer(
        layer_id="normalized",
        source_gates=["nP1", "nP2"],
        target_gates=["P1", "P2"],
        matrix=[[1.0, 0.0], [0.0, 1.0]],
    )

    vds.add_layer(
        layer_id="branch_1",
        source_gates=["e"],
        target_gates=["nP1"],
        matrix=[[1.0]],
    )

    vds.add_layer(
        layer_id="branch_2",
        source_gates=["J12"],
        target_gates=["B12"],
        matrix=[[1.0]],
    )

    vds.add_to_layer(
        layer_id="branch_2",
        source_gates=["v_comp"],
        target_gates=["nP1"],
        matrix=[[1.0]],
    )

    resolved = vds.resolve_voltages(
        {
            "e": 0.1,
            "J12": 0.2,
            "v_comp": 0.3,
        }
    )

    np.testing.assert_allclose(
        [resolved["P1"], resolved["P2"], resolved["B12"]],
        [0.4, 0.0, 0.2],
        atol=1e-12,
    )


def test_populate_virtual_gate_voltages_with_branches():
    vds = make_branching_dc_set()

    physical_voltages = {
        "P1": 0.06,
        "P2": -0.16,
        "B12": 0.2,
    }

    for name, voltage in physical_voltages.items():
        vds.channels[name].offset_parameter(voltage)

    current = vds.all_current_voltages

    expected = {
        "P1": 0.06,
        "P2": -0.16,
        "B12": 0.2,
        "nP1": 0.06,
        "nP2": -0.16,
        "e": 0.11,
        "u": -0.05,
        "J12": 0.2,
        "y1": 0.1,
        "y2": -0.1,
    }

    for name, voltage in expected.items():
        np.testing.assert_allclose(
            current[name],
            voltage,
            atol=1e-12,
        )

        np.testing.assert_allclose(
            vds.get_voltage(name, requery=False),
            voltage,
            atol=1e-12,
        )


def test_add_absolute_voltage_point():
    vds = make_dc_set()

    vds.add_point(
        name="absolute_point",
        voltages={"P1": -0.1, "P2": 0.2},
        duration=1000,
    )

    point = vds.macros["absolute_point"]

    assert dict(point.voltages) == {"P1": -0.1, "P2": 0.2}
    assert point.duration == 1000


def test_add_relative_physical_voltage_point():
    vds = make_dc_set()

    vds.channels["P1"].offset_parameter(-0.5)
    vds.channels["P2"].offset_parameter(-0.3)

    vds.add_point(
        name="relative_point",
        voltages={"P1": 0.01, "P2": -0.02},
        duration=1000,
        relative_to_current=True,
    )

    point = vds.macros["relative_point"]

    np.testing.assert_allclose(
        [point.voltages["P1"], point.voltages["P2"]],
        [-0.49, -0.32],
        atol=1e-12,
    )

    # Registering a point must not change the physical voltages.
    assert vds.channels["P1"].offset_parameter() == -0.5
    assert vds.channels["P2"].offset_parameter() == -0.3


def test_add_relative_virtual_voltage_point():
    vds = make_branching_dc_set()

    vds.channels["P1"].offset_parameter(0.06)
    vds.channels["P2"].offset_parameter(-0.16)
    vds.channels["B12"].offset_parameter(0.2)

    # Current virtual coordinates:
    # e = 0.11 V
    # J12 = 0.2 V

    vds.add_point(
        name="virtual_point",
        voltages={"e": 0.01, "J12": -0.02},
        duration=1000,
        relative_to_current=True,
    )

    point = vds.macros["virtual_point"]

    np.testing.assert_allclose(
        [point.voltages["e"], point.voltages["J12"]],
        [0.12, 0.18],
        atol=1e-12,
    )

    # Stored coordinates must remain fixed after DC changes.
    vds.channels["P1"].offset_parameter(0.1)
    vds.channels["P2"].offset_parameter(0.1)

    np.testing.assert_allclose(
        [point.voltages["e"], point.voltages["J12"]],
        [0.12, 0.18],
        atol=1e-12,
    )


def test_add_point_rejects_unknown_gate():
    vds = make_dc_set()

    with pytest.raises(ValueError):
        vds.add_point(
            name="invalid_point",
            voltages={"unknown_gate": 0.1},
            duration=1000,
            relative_to_current=True,
        )

    assert "invalid_point" not in vds.macros


def test_set_voltages_absolute():
    vds = make_dc_set()

    vds.channels["P1"].offset_parameter(-0.5)
    vds.channels["P2"].offset_parameter(-0.3)

    vds.set_voltages({"P1": -0.4})

    assert np.isclose(vds.channels["P1"].offset_parameter(), -0.4)
    assert np.isclose(vds.channels["P2"].offset_parameter(), -0.3)
    assert np.isclose(vds.get_voltage("P1"), -0.4)


def test_increment_physical_voltages():
    vds = make_dc_set()

    vds.channels["P1"].offset_parameter(-0.5)
    vds.channels["P2"].offset_parameter(-0.3)

    vds.increment_voltages(
        {
            "P1": 0.01,
            "P2": -0.02,
        }
    )

    np.testing.assert_allclose(
        [
            vds.channels["P1"].offset_parameter(),
            vds.channels["P2"].offset_parameter(),
        ],
        [-0.49, -0.32],
        atol=1e-12,
    )

    assert np.isclose(vds.get_voltage("P1"), -0.49)
    assert np.isclose(vds.get_voltage("P2"), -0.32)


def test_increment_branching_virtual_voltages():
    vds = make_branching_dc_set()

    vds.channels["P1"].offset_parameter(-0.5)
    vds.channels["P2"].offset_parameter(-0.3)
    vds.channels["B12"].offset_parameter(0.1)

    vds.increment_voltages(
        {
            "e": 0.1,
            "J12": 0.2,
        }
    )

    expected = {
        "P1": -0.44,
        "P2": -0.46,
        "B12": 0.3,
    }

    for name, voltage in expected.items():
        np.testing.assert_allclose(
            vds.channels[name].offset_parameter(),
            voltage,
            atol=1e-12,
        )

        np.testing.assert_allclose(
            vds.get_voltage(name),
            voltage,
            atol=1e-12,
        )


def test_increment_voltages_cached_mode():
    vds = make_dc_set()

    vds.channels["P1"].offset_parameter(-0.5)

    # Initialize the VirtualDCSet cache from the DAC.
    _ = vds.all_current_voltages

    for _ in range(10):
        vds.increment_voltages(
            {"P1": 0.001},
            requery=False,
            resync=False,
        )

    np.testing.assert_allclose(
        vds.get_voltage("P1", requery=False),
        -0.49,
        atol=1e-12,
    )

    np.testing.assert_allclose(
        vds.channels["P1"].offset_parameter(),
        -0.49,
        atol=1e-12,
    )

    np.testing.assert_allclose(
        vds._current_physical_voltages["P1"],
        -0.49,
        atol=1e-12,
    )


@pytest.mark.parametrize(
    "method_name",
    ["set_voltages", "increment_voltages"],
)
@pytest.mark.parametrize(
    "limits, requested_voltage",
    [
        ({"max_voltage": 0.2}, 0.3),
        ({"min_voltage": -0.2}, -0.3),
        ({"max_step_size": 0.05}, 0.1),
    ],
)
def test_voltage_limits_prevent_partial_application(
    method_name,
    limits,
    requested_voltage,
):
    vds = make_dc_set()

    vds.channels["P1"].dac_spec = DacSpec(output_port=1)

    vds.channels["P2"].dac_spec = DacSpec(
        output_port=2,
        limits=limits,
    )

    vds.channels["B12"].dac_spec = DacSpec(output_port=3)

    method = getattr(vds, method_name)

    with pytest.raises(ValueError):
        method(
            {
                "P1": 0.01,
                "P2": requested_voltage,
            }
        )

    # No channel should be changed if any safety check fails.
    for channel in vds.channels.values():
        assert channel.offset_parameter() == 0.0


def test_increment_virtual_voltage_checks_physical_limits():
    vds = make_branching_dc_set()

    for i, channel in enumerate(vds.channels.values()):
        channel.dac_spec = DacSpec(output_port=i + 1)

    vds.channels["P2"].dac_spec.update_limits(min_voltage=-0.12)

    # Resolved physical changes:
    # P1  = +0.06 V
    # P2  = -0.16 V  -> exceeds physical limit
    # B12 = +0.20 V

    with pytest.raises(ValueError):
        vds.increment_voltages(
            {
                "e": 0.1,
                "J12": 0.2,
            }
        )

    for channel in vds.channels.values():
        assert channel.offset_parameter() == 0.0


@pytest.mark.parametrize(
    "invalid_voltage",
    [np.nan, np.inf, -np.inf],
)
def test_increment_rejects_non_finite_voltage(invalid_voltage):
    vds = make_dc_set()

    with pytest.raises(ValueError):
        vds.increment_voltages(
            {
                "P1": invalid_voltage,
            }
        )

    assert vds.channels["P1"].offset_parameter() == 0.0


def test_sync_from_parameter_cache():
    vds = make_cached_dc_set()

    vds.add_layer(
        layer_id="compensation",
        source_gates=["vP1", "vP2"],
        target_gates=["P1", "P2"],
        matrix=[[1.0, 0.0], [0.2, 1.0]],
    )

    vds.channels["P1"].offset_parameter.cache.set(0.01)
    vds.channels["P2"].offset_parameter.cache.set(-0.002)

    for channel in vds.channels.values():
        channel.offset_parameter.reset_mock()

    voltages = vds.sync_from_parameter_cache()

    expected = {
        "P1": 0.01,
        "P2": -0.002,
        "B12": 0.0,
        "vP1": 0.01,
        "vP2": 0.0,
    }

    for name, value in expected.items():
        np.testing.assert_allclose(
            voltages[name], value, atol=1e-12, rtol=0
        )
        np.testing.assert_allclose(
            vds.get_voltage(name), value, atol=1e-12, rtol=0
        )

    for channel in vds.channels.values():
        channel.offset_parameter.assert_not_called()
        channel.offset_parameter.get.assert_not_called()

def test_sync_from_parameter_cache_rejects_invalid_cache():
    vds = make_cached_dc_set()

    parameter = vds.channels["P2"].offset_parameter
    parameter.cache.invalidate()

    with pytest.raises(RuntimeError, match="No valid cached voltage"):
        vds.sync_from_parameter_cache()

    for channel in vds.channels.values():
        channel.offset_parameter.assert_not_called()
        channel.offset_parameter.get.assert_not_called()

def test_increment_voltages_skips_zero_delta_writes():
    vds = make_cached_dc_set()

    vds.increment_voltages(
        {"P1": 0.001},
        requery=False,
        resync=False,
    )

    vds.channels["P1"].offset_parameter.assert_called_once_with(0.001)
    vds.channels["P2"].offset_parameter.assert_not_called()
    vds.channels["B12"].offset_parameter.assert_not_called()

    assert np.isclose(vds.get_voltage("P1"), 0.001)
    assert np.isclose(vds.get_voltage("P2"), 0.0)
    assert np.isclose(vds.get_voltage("B12"), 0.0)

def test_partial_write_failure_invalidates_caches():
    vds = make_cached_dc_set()

    expected_error = TimeoutError("Simulated communication failure")

    vds.channels["P2"].offset_parameter.side_effect = expected_error

    with pytest.raises(TimeoutError) as exc_info:
        vds.increment_voltages(
            {
                "P1": 0.001,
                "P2": 0.002,
                "B12": 0.003,
            },
            requery=False,
            resync=False,
        )

    assert exc_info.value is expected_error

    vds.channels["P1"].offset_parameter.assert_called_once_with(0.001)
    vds.channels["P2"].offset_parameter.assert_called_once_with(0.002)
    vds.channels["B12"].offset_parameter.assert_not_called()

    assert not vds._current_physical_voltages
    assert not vds._current_levels

    for channel in vds.channels.values():
        assert not channel.offset_parameter.cache.valid
        channel.offset_parameter.get.assert_not_called()

    with pytest.raises(RuntimeError, match="No valid cached voltage"):
        vds.sync_from_parameter_cache()

    for channel in vds.channels.values():
        channel.offset_parameter.get.assert_not_called()