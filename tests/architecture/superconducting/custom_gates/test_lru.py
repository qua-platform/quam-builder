"""f-LRU: optional ``lru`` drive on transmons and ``LruMacro``."""

import re

import pytest
from qm import generate_qua_script
from qm.qua import program
from quam.components.ports import FEMPortsContainer
from quam.components.pulses import SquarePulse
from quam.config.models.quam import QuamConfig
from quam.config.resolvers import get_quam_config
from quam.config.vars import CONFIG_PATH_ENV_NAME

from quam_builder.architecture.superconducting.components.xy_drive import XYDriveMW
from quam_builder.architecture.superconducting.custom_gates import LruMacro
from quam_builder.architecture.superconducting.custom_gates.lru import (
    lru_wait_ns,
    validate_lru_qubits,
)
from quam_builder.architecture.superconducting.qpu import FixedFrequencyQuam
from quam_builder.architecture.superconducting.qubit import (
    FixedFrequencyTransmon,
    FluxTunableTransmon,
)
from quam_builder.builder.superconducting.modify_quam import add_qubit

PUMP_LENGTH = 200


@pytest.fixture(autouse=True)
def compatible_quam_config(tmp_path, monkeypatch):
    """Use a qualibrate config that matches the installed quam package version."""
    config_file = tmp_path / "config.toml"
    config_file.write_text(f"[quam]\nversion = {QuamConfig.version}\n")
    monkeypatch.setenv(CONFIG_PATH_ENV_NAME, str(config_file))
    if hasattr(get_quam_config, "cache_clear"):
        get_quam_config.cache_clear()


def _machine(with_lru: bool) -> FixedFrequencyQuam:
    """Two qubits; q0 gets an LRU pump on upconverter 2 of its xy port when ``with_lru``."""
    machine = FixedFrequencyQuam(ports=FEMPortsContainer())
    for qubit_id, base in (("q0", 1), ("q1", 3)):
        add_qubit(
            machine,
            qubit_id,
            {
                "xy": {"opx_output": f"#/ports/mw_outputs/con1/{base}/1"},
                "rr": {
                    "opx_output": f"#/ports/mw_outputs/con1/{base + 1}/1",
                    "opx_input": f"#/ports/mw_inputs/con1/{base + 1}/1",
                },
            },
        )
    for qubit in machine.qubits.values():
        qubit.xy.opx_output.band = 1
        qubit.xy.opx_output.upconverter_frequency = 4.5e9
        qubit.resonator.opx_output.band = 2
        qubit.resonator.opx_output.upconverter_frequency = 7e9
        qubit.resonator.depletion_time = 1000
    if with_lru:
        q0 = machine.qubits["q0"]
        q0.xy.opx_output.upconverters = {1: {"frequency": 4.5e9}, 2: {"frequency": 3.5e9}}
        q0.xy.opx_output.upconverter_frequency = None
        q0.xy.upconverter = 1
        q0.lru = XYDriveMW(
            opx_output=q0.xy.opx_output.get_reference(), upconverter=2, intermediate_frequency=50e6
        )
        q0.lru.operations["lru"] = SquarePulse(length=PUMP_LENGTH, amplitude=0.1)
        q0.macros["lru"] = LruMacro(phase_shift=-0.14)
    return machine


def test_lru_field_defaults_to_none():
    for cls in (FixedFrequencyTransmon, FluxTunableTransmon):
        assert cls(id="q").lru is None


def test_state_without_lru_is_unchanged():
    machine = _machine(with_lru=False)
    config = machine.generate_config()
    assert not any("lru" in name for name in config["elements"])
    assert machine.qubits["q0"].to_dict()["lru"] is None  # like other unset fields


def test_lru_survives_save_and_load(tmp_path):
    machine = _machine(with_lru=True)
    machine.save(tmp_path / "state")

    loaded = FixedFrequencyQuam.load(tmp_path / "state")
    q0, q1 = loaded.qubits["q0"], loaded.qubits["q1"]
    assert type(q0) is FixedFrequencyTransmon
    assert q0.lru.upconverter == 2
    assert "lru" in q0.lru.operations
    assert isinstance(q0.macros["lru"], LruMacro)
    assert q0.macros["lru"].phase_shift == pytest.approx(-0.14)
    assert q1.lru is None

    config = loaded.generate_config()
    assert "q0.lru" in config["elements"]
    assert "q1.lru" not in config["elements"]


def _script(machine, **kwargs) -> str:
    with program() as prog:
        machine.qubits["q0"].macros["lru"].apply(**kwargs)
    return generate_qua_script(prog)


def test_apply_plays_pump_wait_and_virtual_z():
    script = _script(_machine(with_lru=True))
    assert len(re.findall(r"^\s*align\('q0\.xy', 'q0\.lru'\)", script, re.MULTILINE)) == 2
    assert re.search(r"^\s*play\('lru', 'q0\.lru'\)", script, re.MULTILINE)
    assert re.search(r"^\s*wait\(250, 'q0\.lru'\)", script, re.MULTILINE)  # 1000 ns depletion time
    assert re.search(r"^\s*frame_rotation_2pi\(-0\.14, 'q0\.xy'\)", script, re.MULTILINE)


def test_apply_zero_phase_plays_no_frame_rotation():
    script = _script(_machine(with_lru=True), phase_shift=0.0)
    assert "frame_rotation_2pi" not in script


def test_inferred_duration():
    machine = _machine(with_lru=True)
    assert machine.qubits["q0"].macros["lru"].inferred_duration == pytest.approx(
        (PUMP_LENGTH + 1000) * 1e-9
    )


@pytest.mark.parametrize(
    "wait_ns, expected",
    [(None, 1000), (103, 100), (16, 16), (15, 0), (0, 0)],
)
def test_lru_wait_ns(wait_ns, expected):
    machine = _machine(with_lru=False)
    assert lru_wait_ns(machine.qubits["q0"], wait_ns) == expected


def test_lru_wait_ns_without_depletion_time():
    machine = _machine(with_lru=False)
    q0 = machine.qubits["q0"]
    q0.resonator.depletion_time = None
    with pytest.raises(ValueError, match="q0: resonator.depletion_time is None"):
        lru_wait_ns(q0)
    assert lru_wait_ns(q0, 100) == 100  # an explicit wait still works


def test_validate_lru_qubits():
    machine = _machine(with_lru=True)
    validate_lru_qubits([machine.qubits["q0"]])
    with pytest.raises(ValueError, match="q1"):
        validate_lru_qubits([machine.qubits["q0"], machine.qubits["q1"]])
