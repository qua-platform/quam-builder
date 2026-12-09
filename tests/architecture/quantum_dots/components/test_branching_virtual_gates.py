import numpy as np
from quam.components.channels import SingleChannel
from quam_builder.architecture.quantum_dots.components.virtual_gate_set import (
    VirtualGateSet,
)


def make_gate_set():
    channels = {
        name: SingleChannel(id=name, opx_output=("con1", i + 1))
        for i, name in enumerate(["P1", "P2", "B12"])
    }
    return VirtualGateSet(id="test_branching_vgs", channels=channels)


def to_quam_matrix(apply_matrix):
    return np.linalg.inv(np.asarray(apply_matrix, dtype=float).T).tolist()


def make_branching_gate_set():
    vgs = make_gate_set()

    # Lowest virtual layer
    vgs.add_layer(
        layer_id="normalized",
        source_gates=["nP1", "nP2"],
        target_gates=["P1", "P2"],
        matrix=[
            [1.0, 0.0],
            [0.0, 1.0],
        ],
    )

    # Branch 1: detuning and common-mode axes
    vgs.add_layer(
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

    # Branch 2: barrier compensation, sharing nP1 and nP2
    vgs.add_layer(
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

    return vgs


def test_shared_targets_across_layers():
    vgs = make_branching_gate_set()

    r_e = vgs.resolve_voltages({"e": 0.1})
    r_j = vgs.resolve_voltages({"J12": 0.2})
    r_both = vgs.resolve_voltages({"e": 0.1, "J12": 0.2})

    # Check the individual branch contributions.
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

    # Check the combined physical voltages.
    np.testing.assert_allclose(
        [r_both["P1"], r_both["P2"], r_both["B12"]],
        [0.06, -0.16, 0.2],
        atol=1e-12,
    )

    # Check linear superposition across branches.
    for gate in ["P1", "P2", "B12"]:
        assert np.isclose(r_both[gate], r_e[gate] + r_j[gate])


def test_valid_channel_names_preserves_order():
    vgs = make_branching_gate_set()

    assert vgs.valid_channel_names == [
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
    vgs = make_gate_set()
    vgs.allow_rectangular_matrices = True

    vgs.add_layer(
        layer_id="normalized",
        source_gates=["nP1", "nP2"],
        target_gates=["P1", "P2"],
        matrix=[
            [1.0, 0.0],
            [0.0, 1.0],
        ],
    )

    vgs.add_layer(
        layer_id="branch_1",
        source_gates=["e"],
        target_gates=["nP1"],
        matrix=[[1.0]],
    )

    vgs.add_layer(
        layer_id="branch_2",
        source_gates=["J12"],
        target_gates=["B12"],
        matrix=[[1.0]],
    )

    # Extend branch_2 with a target already used by branch_1.
    vgs.add_to_layer(
        layer_id="branch_2",
        source_gates=["v_comp"],
        target_gates=["nP1"],
        matrix=[[1.0]],
    )

    resolved = vgs.resolve_voltages(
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
