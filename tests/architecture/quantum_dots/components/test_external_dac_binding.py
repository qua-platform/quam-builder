import pytest

from quam_builder.architecture.quantum_dots.qpu import BaseQuamQD
from quam_builder.architecture.quantum_dots.components import VoltageGate
from quam_builder.architecture.quantum_dots.components.dac_spec import DacSpec, QdacSpec


class FakeOffsetParameter:
    def __init__(self, initial=0.0):
        self.value = float(initial)
        self.get_count = 0
        self.set_count = 0

    def __call__(self, value=None):
        if value is None:
            self.get_count += 1
        else:
            self.value = float(value)
            self.set_count += 1

        return self.value


class FakeDACChannel:
    def __init__(self):
        self.dc_constant_V = FakeOffsetParameter()


class FakeDAC:
    def __init__(self, name="fake_dac", address="TCPIP0::192.0.2.1::5025::SOCKET", visalib="@py"):
        self.name = name
        self.address = address
        self.visabackend = visalib.removeprefix("@")
        self.channels = {
            i: FakeDACChannel()
            for i in range(1, 5)
        }
        self.close_count = 0

    def channel(self, number):
        return self.channels[number]

    def close(self):
        self.close_count += 1


def make_machine(multiple_dacs=False, with_config=True, use_qdac_spec=False):
    machine = BaseQuamQD()

    dac_names = (
        ["qdac1", "qdac2"]
        if multiple_dacs
        else ["qdac1"]
    )

    if with_config:
        machine.set_dac_config({
            name: {
                "driver_module": __name__,
                "driver_class": "FakeDAC",
                "connection": {},
                "channel_method": "channel",
                "accessor": "dc_constant_V",
                "is_qdac": True,
                "close_method": "close",
            }
            for name in dac_names
        })
    else:
        machine.set_dac_config(None)

    spec_class = QdacSpec if use_qdac_spec else DacSpec

    p1 = VoltageGate(
        id="P1",
        opx_output=("con1", 1),
        dac_spec=spec_class(
            dac_name="qdac1",
            output_port=1,
        ),
    )

    p2 = VoltageGate(
        id="P2",
        opx_output=("con1", 2),
        dac_spec=spec_class(
            dac_name="qdac2" if multiple_dacs else "qdac1",
            output_port=2,
        ),
    )

    machine.create_virtual_gate_set(
        virtual_channel_mapping={
            "vP1": p1,
            "vP2": p2,
        },
        gate_set_id="main_qpu",
    )

    return machine, p1, p2


def test_bind_existing_driver():
    machine, p1, p2 = make_machine()
    dac = FakeDAC()

    machine.bind_external_source(dac)

    assert machine.dacs["qdac1"]["driver"] is dac

    assert p1.offset_parameter is dac.channel(1).dc_constant_V
    assert p2.offset_parameter is dac.channel(2).dc_constant_V


def test_binding_does_not_change_voltages():
    machine, p1, p2 = make_machine()
    dac = FakeDAC()

    dac.channel(1).dc_constant_V(-0.5)
    dac.channel(2).dc_constant_V(-0.3)

    machine.bind_external_source(dac)

    assert p1.offset_parameter() == -0.5
    assert p2.offset_parameter() == -0.3

    # Only the original user writes should have occurred.
    assert dac.channel(1).dc_constant_V.set_count == 1
    assert dac.channel(2).dc_constant_V.set_count == 1


def test_bind_multiple_dacs():
    machine, p1, p2 = make_machine(multiple_dacs=True)

    dac1 = FakeDAC()
    dac2 = FakeDAC()

    machine.bind_external_source(dac1, dac_name="qdac1")

    assert p1.offset_parameter is dac1.channel(1).dc_constant_V
    assert p2.offset_parameter is None

    machine.bind_external_source(dac2, dac_name="qdac2")

    assert p2.offset_parameter is dac2.channel(2).dc_constant_V

    assert machine.dacs["qdac1"]["driver"] is dac1
    assert machine.dacs["qdac2"]["driver"] is dac2


def test_multiple_dacs_require_explicit_name():
    machine, _, _ = make_machine(multiple_dacs=True)

    with pytest.raises(ValueError, match="specify dac_name"):
        machine.bind_external_source(FakeDAC())


def test_unknown_dac_name():
    machine, _, _ = make_machine()

    with pytest.raises(ValueError, match="No DAC configuration"):
        machine.bind_external_source(
            FakeDAC(),
            dac_name="unknown",
        )


def test_disconnect_does_not_close_external_driver():
    machine, _, _ = make_machine()
    dac = FakeDAC()

    machine.bind_external_source(dac)
    machine.disconnect_from_external_source()

    assert dac.close_count == 0


def test_disconnect_can_close_external_driver():
    machine, _, _ = make_machine()
    dac = FakeDAC()

    machine.bind_external_source(
        dac,
        close_on_disconnect=True,
    )

    machine.disconnect_from_external_source()

    assert dac.close_count == 1


def test_reject_replacement_of_existing_driver():
    machine, _, _ = make_machine()

    dac1 = FakeDAC()
    dac2 = FakeDAC()

    machine.bind_external_source(dac1)

    with pytest.raises(ValueError, match="already registered"):
        machine.bind_external_source(dac2)

    assert machine.dacs["qdac1"]["driver"] is dac1
    assert dac1.close_count == 0
    assert dac2.close_count == 0


def test_bind_with_reset_voltages():
    machine, p1, p2 = make_machine()
    dac = FakeDAC()

    p1.current_external_voltage = -0.5
    p2.current_external_voltage = -0.3

    machine.bind_external_source(
        dac,
        reset_voltages=True,
    )

    assert dac.channel(1).dc_constant_V() == -0.5
    assert dac.channel(2).dc_constant_V() == -0.3

def test_bind_reset_skips_unsaved_voltages():
    machine, p1, p2 = make_machine()
    dac = FakeDAC()

    p1.current_external_voltage = None
    p2.current_external_voltage = None

    dac.channel(1).dc_constant_V(-0.5)
    dac.channel(2).dc_constant_V(-0.3)

    machine.bind_external_source(
        dac,
        reset_voltages=True,
    )

    assert dac.channel(1).dc_constant_V() == -0.5
    assert dac.channel(2).dc_constant_V() == -0.3

    assert dac.channel(1).dc_constant_V.set_count == 1
    assert dac.channel(2).dc_constant_V.set_count == 1


def test_bind_qdac_without_config():
    machine, p1, p2 = make_machine(with_config=False, use_qdac_spec=True)
    dac = FakeDAC()
    machine.bind_external_source(dac)
    assert p1.offset_parameter is dac.channel(1).dc_constant_V
    assert p2.offset_parameter is dac.channel(2).dc_constant_V
    assert machine.dacs["qdac1"]["driver"] is dac
    assert "main_qpu" in machine.virtual_dc_sets
    assert machine.dacs["qdac1"]["close_method"] is None


def test_generated_qdac_config():
    machine, _, _ = make_machine(with_config=False, use_qdac_spec=True)
    dac = FakeDAC()
    machine.bind_external_source(dac, save_config=True)
    assert machine.dac_config["qdac1"] == {
        "driver_module": __name__,
        "driver_class": "FakeDAC",
        "connection": {"address": dac.address, "visalib": "@py"},
        "channel_method": "channel",
        "accessor": "dc_constant_V",
        "is_qdac": True,
        "close_method": "close",
    }
    assert "qdac" not in machine.dac_config


def test_save_config_false_preserves_placeholder():
    machine, _, _ = make_machine(with_config=False, use_qdac_spec=True)
    machine.bind_external_source(FakeDAC(), save_config=False)
    assert machine.dac_config == {"qdac": None}
    assert "qdac1" in machine.dacs


def test_bind_multiple_qdacs_without_config():
    machine, p1, p2 = make_machine(multiple_dacs=True, with_config=False, use_qdac_spec=True)
    dac1 = FakeDAC()
    dac2 = FakeDAC(address="TCPIP0::192.0.2.2::5025::SOCKET")
    with pytest.raises(ValueError, match="specify dac_name"):
        machine.bind_external_source(dac1)
    machine.bind_external_source(dac1, dac_name="qdac1")
    assert p2.offset_parameter is None
    assert "main_qpu" not in machine.virtual_dc_sets
    machine.bind_external_source(dac2, dac_name="qdac2")
    assert p1.offset_parameter is dac1.channel(1).dc_constant_V
    assert p2.offset_parameter is dac2.channel(2).dc_constant_V
    assert set(machine.dac_config) == {"qdac1", "qdac2"}
    assert machine.dac_config["qdac2"]["connection"]["address"] == dac2.address
    assert "main_qpu" in machine.virtual_dc_sets


def test_explicit_config_takes_priority():
    machine, _, _ = make_machine(use_qdac_spec=True)
    original = dict(machine.dac_config["qdac1"])
    dac = FakeDAC(visalib="@ivi")
    machine.bind_external_source(dac, save_config=True)
    assert machine.dac_config["qdac1"] == original


def test_generic_dac_requires_config():
    machine, p1, _ = make_machine(with_config=False)
    with pytest.raises(ValueError, match="No DAC configuration"):
        machine.bind_external_source(FakeDAC())
    assert not machine.dacs
    assert p1.offset_parameter is None


def test_interface_only_config_with_save_false():
    machine, p1, _ = make_machine()
    machine.set_dac_config({"qdac1": {"channel_method": "channel", "accessor": "dc_constant_V", "is_qdac": False}})
    dac = FakeDAC()
    with pytest.raises(ValueError, match="complete connection information"):
        machine.bind_external_source(dac)
    assert not machine.dacs
    machine.bind_external_source(dac, save_config=False)
    assert p1.offset_parameter is dac.channel(1).dc_constant_V
    assert machine.dacs["qdac1"]["is_qdac"] is False


@pytest.mark.parametrize("address,visalib,message", [
    (None, "@py", "VISA address"),
    ("TCPIP0::192.0.2.1::5025::SOCKET", "@ivi", "PyVISA-py"),
])
def test_invalid_generated_config_leaves_machine_unchanged(address, visalib, message):
    machine, p1, p2 = make_machine(with_config=False, use_qdac_spec=True)
    dac = FakeDAC(address=address, visalib=visalib)
    with pytest.raises(ValueError, match=message):
        machine.bind_external_source(dac)
    assert not machine.dacs
    assert machine.dac_config == {"qdac": None}
    assert p1.offset_parameter is None
    assert p2.offset_parameter is None
    assert dac.channel(1).dc_constant_V.get_count == 0
    assert dac.channel(1).dc_constant_V.set_count == 0


def test_save_load_and_rebind(tmp_path):
    machine, _, _ = make_machine(with_config=False, use_qdac_spec=True)
    dac = FakeDAC()
    machine.bind_external_source(dac)
    machine.save(tmp_path)
    loaded = BaseQuamQD.load(tmp_path)
    assert loaded.dac_config == machine.dac_config
    assert not loaded.dacs
    assert loaded.physical_channels["P1"].offset_parameter is None
    loaded.bind_external_source(dac)
    assert loaded.physical_channels["P1"].offset_parameter is dac.channel(1).dc_constant_V


def test_reconnect_from_generated_config(tmp_path):
    machine, _, _ = make_machine(with_config=False, use_qdac_spec=True)
    dac = FakeDAC()
    machine.bind_external_source(dac)
    machine.save(tmp_path)
    loaded = BaseQuamQD.load(tmp_path)
    loaded.connect_to_external_source()
    new_dac = loaded.dacs["qdac1"]["driver"]
    assert new_dac is not dac
    assert new_dac.address == dac.address
    assert new_dac.visabackend == "py"
    assert loaded.physical_channels["P1"].offset_parameter is new_dac.channel(1).dc_constant_V
    loaded.disconnect_from_external_source()
    assert new_dac.close_count == 1
    assert dac.close_count == 0
