import pytest
from optics_ca import Procs


@pytest.fixture
def procs():
    p = Procs()
    yield p
    p.stop_all()


@pytest.fixture(scope="session")
def ca():
    from caproto.threading.client import Context

    return Context()
