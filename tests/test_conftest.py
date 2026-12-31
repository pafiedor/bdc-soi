"""The harness itself: no test, and no fixture of any scope, reaches the network, and a warning fails a test."""
import socket
import warnings

import pytest


@pytest.fixture(scope="module")
def seen_by_a_module_fixture():
    """What a fixture that is set up once per module finds where it would connect."""
    return socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo


def test_a_test_cannot_open_a_connection():
    with socket.socket() as s, pytest.raises(pytest.fail.Exception, match="network connection"):
        s.connect(("127.0.0.1", 9))


def test_a_test_cannot_look_up_a_host():
    with pytest.raises(pytest.fail.Exception, match="network connection"):
        socket.create_connection(("localhost", 9))


def test_a_module_fixture_cannot_open_a_connection_either(seen_by_a_module_fixture):
    for function in seen_by_a_module_fixture:
        with pytest.raises(pytest.fail.Exception, match="network connection"):
            function()


def test_a_warning_fails_the_test():
    with pytest.raises(UserWarning):
        warnings.warn("a deprecation in a dependency, say", UserWarning, stacklevel=1)
