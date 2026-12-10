"""Canonical names for quantum-dot voltage points, macros, and operations.

This module centralizes string identifiers used by default macro registration
and by user-facing override configuration.
"""

# enum.StrEnum was added in Python 3.11. This fallback keeps the package
# importable on 3.10 (requires-python >= 3.10). Remove it when 3.10 is dropped.
try:
    from enum import StrEnum
except ImportError:
    from enum import Enum

    class StrEnum(str, Enum):
        def __str__(self) -> str:
            return str(self.value)

        @staticmethod
        def _generate_next_value_(name, start, count, last_values):
            return name.lower()


__all__ = [
    "VoltagePointName",
    "SingleQubitMacroName",
    "TwoQubitMacroName",
    "DrivePulseName",
    "X_NEG_90_ALIAS",
    "Y_NEG_90_ALIAS",
    "SINGLE_QUBIT_MACRO_ALIASES",
    "SINGLE_QUBIT_MACRO_ALIAS_MAP",
    "SINGLE_QUBIT_MACRO_NAMES",
    "TWO_QUBIT_MACRO_NAMES",
]


class VoltagePointName(StrEnum):
    """Canonical voltage-point names used by default state macros."""

    INITIALIZE = "initialize"
    MEASURE = "measure"
    EMPTY = "empty"
    EXCHANGE = "exchange"
    CZ = "CZ"


class SingleQubitMacroName(StrEnum):
    """Canonical single-qubit macro names for built-in defaults."""

    INITIALIZE = "initialize"
    MEASURE = "measure"
    EMPTY = "empty"
    EXCHANGE = "exchange"

    XY_DRIVE = "xy_drive"
    X = "x"
    Y = "y"
    Z = "z"

    X_180 = "x180"
    X_90 = "x90"
    X_NEG_90 = "x_neg90"

    Y_180 = "y180"
    Y_90 = "y90"
    Y_NEG_90 = "y_neg90"

    Z_180 = "z180"
    Z_90 = "z90"
    Z_NEG_90 = "z_neg90"

    IDENTITY = "I"


class TwoQubitMacroName(StrEnum):
    """Canonical two-qubit macro names for built-in defaults."""

    INITIALIZE = "initialize"
    MEASURE = "measure"
    EMPTY = "empty"
    EXCHANGE = "exchange"

    CNOT = "cnot"
    CZ = "cz"
    CROT = "crot"
    SWAP = "swap"
    ISWAP = "iswap"


class DrivePulseName(StrEnum):
    """Canonical drive pulse operation names for XY drive channels.

    Each entry identifies a pulse envelope family registered in
    ``qubit.xy.operations``.  Operations follow the naming convention
    ``{family}_{gate}`` (e.g. ``gaussian_x90``, ``kaiser_x180``).

    The active family is selected globally via
    ``BaseQuamQD.pulse_family`` and propagated to macros via QuAM
    references.
    """

    GAUSSIAN = "gaussian"
    SQUARE = "square"
    KAISER = "kaiser"
    HERMITE = "hermite"
    DRAG = "drag"
    CROT = "crot"


X_NEG_90_ALIAS = "-x90"
Y_NEG_90_ALIAS = "-y90"
# Canonical supported alias spellings for fixed-angle rotations.

SINGLE_QUBIT_MACRO_ALIASES = (
    X_NEG_90_ALIAS,
    Y_NEG_90_ALIAS,
)
# Supported alias names that map onto canonical single-qubit defaults.

SINGLE_QUBIT_MACRO_ALIAS_MAP = {
    X_NEG_90_ALIAS: SingleQubitMacroName.X_NEG_90.value,
    Y_NEG_90_ALIAS: SingleQubitMacroName.Y_NEG_90.value,
}
# Alias -> canonical-name mapping used for default compatibility keys.

SINGLE_QUBIT_MACRO_NAMES = (
    SingleQubitMacroName.INITIALIZE.value,
    SingleQubitMacroName.MEASURE.value,
    SingleQubitMacroName.EMPTY.value,
    SingleQubitMacroName.EXCHANGE.value,
    SingleQubitMacroName.XY_DRIVE.value,
    SingleQubitMacroName.X.value,
    SingleQubitMacroName.Y.value,
    SingleQubitMacroName.Z.value,
    SingleQubitMacroName.X_180.value,
    SingleQubitMacroName.X_90.value,
    SingleQubitMacroName.X_NEG_90.value,
    X_NEG_90_ALIAS,
    SingleQubitMacroName.Y_180.value,
    SingleQubitMacroName.Y_90.value,
    SingleQubitMacroName.Y_NEG_90.value,
    Y_NEG_90_ALIAS,
    SingleQubitMacroName.Z_180.value,
    SingleQubitMacroName.Z_90.value,
    SingleQubitMacroName.Z_NEG_90.value,
    SingleQubitMacroName.IDENTITY.value,
)
# Supported single-qubit macro names for default LD qubits.

TWO_QUBIT_MACRO_NAMES = (
    TwoQubitMacroName.INITIALIZE.value,
    TwoQubitMacroName.MEASURE.value,
    TwoQubitMacroName.EMPTY.value,
    TwoQubitMacroName.CNOT.value,
    TwoQubitMacroName.CZ.value,
    TwoQubitMacroName.CROT.value,
    TwoQubitMacroName.SWAP.value,
    TwoQubitMacroName.ISWAP.value,
    TwoQubitMacroName.EXCHANGE.value,
)
# Supported two-qubit macro names for default LD qubit pairs.
