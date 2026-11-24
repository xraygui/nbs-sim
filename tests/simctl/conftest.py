import pytest
from caproto.server.server import expand_macros


def _stock_caproto():
    try:
        expand_macros("a}b", {})
    except ValueError:
        return True
    return False


# Devices whose PV names have braces (the manipulator's "SampX}Mtr") need the
# caproto fork the sim runs on: git+https://github.com/cjtitus/caproto.git@no_macros
needs_no_macros = pytest.mark.skipif(
    _stock_caproto(), reason="needs the caproto no_macros fork (PV names with braces)"
)
