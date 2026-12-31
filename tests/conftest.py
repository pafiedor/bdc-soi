"""Shared fixtures. No test reaches the network."""
import socket

import pytest


def _refuse(*args, **kwargs):
    # pytest.fail raises outside the Exception hierarchy, so the code under test cannot swallow it.
    pytest.fail("a test tried to open a network connection")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse)
    monkeypatch.setattr(socket, "getaddrinfo", _refuse)
