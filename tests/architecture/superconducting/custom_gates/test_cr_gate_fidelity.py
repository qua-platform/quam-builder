"""CRGate.fidelity: a dict of benchmark results like CZGate.fidelity; a stored float still loads."""

import json

import pytest

from quam_builder.architecture.superconducting.custom_gates.fixed_transmon_pair.two_qubit_gates import (
    CRGate,
)
from quam_builder.architecture.superconducting.qpu import FixedFrequencyQuam
from quam_builder.architecture.superconducting.qubit.fixed_frequency_transmon import (
    FixedFrequencyTransmon,
)
from quam_builder.architecture.superconducting.qubit_pair.fixed_frequency_transmon_pair import (
    FixedFrequencyTransmonPair,
)


def _machine() -> FixedFrequencyQuam:
    machine = FixedFrequencyQuam()
    for name in ("q0", "q1"):
        machine.qubits[name] = FixedFrequencyTransmon(id=name)
    pair = FixedFrequencyTransmonPair(
        id="q0-q1", qubit_control="#/qubits/q0", qubit_target="#/qubits/q1"
    )
    pair.macros["cr"] = CRGate()
    machine.qubit_pairs["q0-q1"] = pair
    return machine


def test_default_fidelity_is_empty_dict():
    assert CRGate().fidelity == {}


def test_fidelity_dict_round_trip(tmp_path):
    machine = _machine()
    machine.qubit_pairs["q0-q1"].macros["cr"].fidelity["Bell_State"] = {"Fidelity": 0.95}
    machine.save(tmp_path / "state.json")

    loaded = FixedFrequencyQuam.load(tmp_path / "state.json")
    fidelity = loaded.qubit_pairs["q0-q1"].macros["cr"].fidelity
    assert fidelity["Bell_State"]["Fidelity"] == pytest.approx(0.95)
    fidelity["StandardRB"] = {"alpha": 0.9}
    loaded.save(tmp_path / "state.json")
    stored = json.loads((tmp_path / "state.json").read_text())
    assert stored["qubit_pairs"]["q0-q1"]["macros"]["cr"]["fidelity"] == {
        "Bell_State": {"Fidelity": 0.95},
        "StandardRB": {"alpha": 0.9},
    }


def test_legacy_float_fidelity_still_loads(tmp_path):
    machine = _machine()
    machine.save(tmp_path / "state.json")
    stored = json.loads((tmp_path / "state.json").read_text())
    stored["qubit_pairs"]["q0-q1"]["macros"]["cr"]["fidelity"] = 0.988
    (tmp_path / "state.json").write_text(json.dumps(stored))

    loaded = FixedFrequencyQuam.load(tmp_path / "state.json")
    assert loaded.qubit_pairs["q0-q1"].macros["cr"].fidelity == pytest.approx(0.988)
