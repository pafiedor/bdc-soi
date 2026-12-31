"""Shared fixtures. No test reaches the network."""
import socket

import pytest


def _refuse(*args, **kwargs):
    # pytest.fail raises outside the Exception hierarchy, so the code under test cannot swallow it.
    pytest.fail("a test tried to open a network connection")


@pytest.fixture(scope="session", autouse=True)
def no_network():
    """For the whole session, so that fixtures of module and session scope are covered as well as the tests."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", _refuse)
        patch.setattr(socket.socket, "connect_ex", _refuse)
        patch.setattr(socket, "getaddrinfo", _refuse)
        yield
