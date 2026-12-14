import pytest

from quam_builder.architecture.quantum_dots.qpu.base_quam_qd import BaseQuamQD


@pytest.fixture
def machine():
    return BaseQuamQD()


def test_single_trigger_channel(machine):
    channel = machine.add_trigger_channel(
        name="qdac_trigger",
        output_ports={"qdac1": ("con1", 1)},
        pulse_length_ns=1000,
    )

    assert machine.trigger_channels["qdac_trigger"] is channel
    assert channel.id == "qdac_trigger"
    assert len(channel.digital_outputs) == 1
    assert channel.operations["trigger"].length == 1000


@pytest.mark.parametrize(
    "output_ports",
    [
        {
            "qdac1": ("con1", 1),
            "qdac2": ("con1", 3),
        },
        {
            "qdac1": ("con1", 5, 1),
            "qdac2": ("con1", 5, 3),
        },
    ],
    ids=["OPX+", "OPX1000"],
)
def test_multiple_digital_outputs(machine, output_ports):
    machine.add_trigger_channel(
        name="qdac_trigger",
        output_ports=output_ports,
        pulse_length_ns=1000,
    )

    config = machine.generate_config()
    element = config["elements"]["qdac_trigger"]

    assert len(element["digitalInputs"]) == len(output_ports)

    for name, port in output_ports.items():
        digital_input = element["digitalInputs"][name]

        assert tuple(digital_input["port"]) == port
        assert digital_input["delay"] == 0
        assert digital_input["buffer"] == 0

        if len(port) == 2:
            controller, output = port
            assert output in config["controllers"][controller]["digital_outputs"]
        else:
            controller, fem, output = port
            assert output in config["controllers"][controller]["fems"][fem]["digital_outputs"]

    pulse_name = element["operations"]["trigger"]
    pulse = config["pulses"][pulse_name]

    assert pulse["operation"] == "control"
    assert pulse["length"] == 1000
    assert "waveforms" not in pulse

    marker = config["digital_waveforms"][pulse["digital_marker"]]

    assert [tuple(sample) for sample in marker["samples"]] == [(1, 0)]


@pytest.mark.parametrize(
    "output_ports",
    [
        {"qdac1": ("con1", 1), "qdac2": ("con1", 3)},
        {"qdac1": ("con1", 5, 1), "qdac2": ("con1", 5, 3)},
    ],
    ids=["OPX+", "OPX1000"],
)
def test_trigger_channel_save_load(machine, tmp_path, output_ports):
    machine.add_trigger_channel(
        name="qdac_trigger",
        output_ports=output_ports,
        pulse_length_ns=1000,
    )

    original_config = machine.generate_config()

    state_path = tmp_path / "trigger_state"
    machine.save(state_path)

    loaded_machine = BaseQuamQD.load(state_path)

    assert "qdac_trigger" in loaded_machine.trigger_channels
    assert loaded_machine.generate_config() == original_config


def test_trigger_channel_is_independent(machine):
    original_physical_channels = set(machine.physical_channels)
    original_virtual_gate_sets = set(machine.virtual_gate_sets)
    original_virtual_dc_sets = set(machine.virtual_dc_sets)

    machine.add_trigger_channel(
        name="qdac_trigger",
        output_ports={"qdac1": ("con1", 1)},
    )

    assert "qdac_trigger" in machine.trigger_channels
    assert set(machine.physical_channels) == original_physical_channels
    assert set(machine.virtual_gate_sets) == original_virtual_gate_sets
    assert set(machine.virtual_dc_sets) == original_virtual_dc_sets


def test_duplicate_trigger_channel(machine):
    machine.add_trigger_channel(
        name="qdac_trigger",
        output_ports={"qdac1": ("con1", 1)},
    )

    with pytest.raises(ValueError, match="already exists"):
        machine.add_trigger_channel(
            name="qdac_trigger",
            output_ports={"qdac2": ("con1", 3)},
        )


def test_empty_output_ports(machine):
    with pytest.raises(ValueError, match="At least one"):
        machine.add_trigger_channel(
            name="qdac_trigger",
            output_ports={},
        )


@pytest.mark.parametrize("name", ["", None, 123])
def test_invalid_trigger_name(machine, name):
    with pytest.raises(ValueError, match="non-empty string"):
        machine.add_trigger_channel(
            name=name,
            output_ports={"qdac1": ("con1", 1)},
        )


@pytest.mark.parametrize(
    "pulse_length_ns",
    [0, -4, 5, 1001, 1000.5, True],
)
def test_invalid_trigger_pulse_length(machine, pulse_length_ns):
    with pytest.raises(ValueError, match="positive multiple of 4"):
        machine.add_trigger_channel(
            name="qdac_trigger",
            output_ports={"qdac1": ("con1", 1)},
            pulse_length_ns=pulse_length_ns,
        )


def test_multiple_independent_trigger_channels(machine):
    machine.add_trigger_channel(
        name="fast_trigger",
        output_ports={"fast": ("con1", 1)},
    )

    machine.add_trigger_channel(
        name="slow_trigger",
        output_ports={"slow": ("con1", 3)},
    )

    config = machine.generate_config()

    assert "fast_trigger" in config["elements"]
    assert "slow_trigger" in config["elements"]

    assert config["elements"]["fast_trigger"]["digitalInputs"]["fast"]["port"] == ("con1", 1)
    assert config["elements"]["slow_trigger"]["digitalInputs"]["slow"]["port"] == ("con1", 3)
