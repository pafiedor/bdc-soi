"""The SEC client: the User-Agent rule, pacing and back-off. `get`, `sleep` and `clock` are injected."""
import itertools

import pytest
import requests

from bdc_soi.edgar import Client, user_agent
from bdc_soi.workdir import UsageError

AGENT = "Test Person test" + "@" + "example.org"


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", AGENT)
    return AGENT


def resp(status):
    r = requests.Response()
    r.status_code = status
    return r


def ticking():
    """A clock that moves one second per reading, so pacing never sleeps."""
    return itertools.count(1000).__next__


def answering(*statuses, calls=None):
    """A stand-in for requests.get that returns the given statuses in turn and records each call."""
    left = iter(statuses)

    def get(url, **kw):
        if calls is not None:
            calls.append((url, kw))
        return resp(next(left))

    return get


def test_user_agent_is_the_environment_value(agent):
    assert user_agent() == agent


@pytest.mark.parametrize("value", [None, "", "Test Person"])
def test_no_user_agent_is_refused_before_any_request(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    else:
        monkeypatch.setenv("SEC_USER_AGENT", value)
    calls = []
    with pytest.raises(UsageError, match="SEC_USER_AGENT") as err:
        Client(get=answering(200, calls=calls)).get("https://data.sec.gov/x")
    assert calls == []
    if value:
        assert value not in str(err.value)


# requests and http.client reject these themselves, and their messages quote the header value
@pytest.mark.parametrize("value", [" " + AGENT, AGENT + "\n", AGENT + "\r\nX: y", "Test \u0142 " + AGENT])
def test_user_agent_that_cannot_be_sent_is_refused_without_echoing_it(monkeypatch, value):
    monkeypatch.setenv("SEC_USER_AGENT", value)
    calls = []
    with pytest.raises(UsageError, match="SEC_USER_AGENT") as err:
        Client(get=answering(200, calls=calls)).get("https://data.sec.gov/x")
    assert calls == []
    assert "example" not in str(err.value)
    assert err.value.__context__ is None


def test_request_carries_user_agent_timeout_and_extra_arguments(agent):
    calls = []
    Client(get=answering(200, calls=calls), clock=ticking()).get("u", stream=True)
    assert calls == [("u", {"headers": {"User-Agent": agent}, "timeout": 120, "stream": True})]


def test_backs_off_on_429_and_503_then_succeeds(agent):
    slept = []
    client = Client(get=answering(429, 503, 200), sleep=slept.append, clock=ticking())
    assert client.get("u").status_code == 200
    assert slept == [15, 30]


@pytest.mark.parametrize("status", [500, 502, 504])
def test_backs_off_on_a_transient_server_error_then_succeeds(agent, status):
    slept = []
    client = Client(get=answering(status, status, 200), sleep=slept.append, clock=ticking())
    assert client.get("u").status_code == 200
    assert slept == [15, 30]


def test_a_server_error_that_lasts_is_raised_after_the_same_number_of_attempts(agent):
    slept, calls = [], []
    client = Client(get=answering(*[500] * 6, calls=calls), sleep=slept.append, clock=ticking())
    with pytest.raises(requests.HTTPError) as err:
        client.get("u")
    assert err.value.response.status_code == 500
    assert len(calls) == 6
    assert slept == [15, 30, 45, 60, 75]


def test_last_refusal_is_raised_after_the_retries(agent):
    slept, calls = [], []
    client = Client(get=answering(429, 429, 429, calls=calls), sleep=slept.append, clock=ticking())
    with pytest.raises(requests.HTTPError) as err:
        client.get("u", retries=3)
    assert err.value.response.status_code == 429
    assert len(calls) == 3
    assert slept == [15, 30]
    assert agent not in str(err.value)


@pytest.mark.parametrize("status", [403, 404, 501])
def test_other_errors_are_raised_at_once(agent, status):
    slept, calls = [], []
    client = Client(get=answering(status, calls=calls), sleep=slept.append, clock=ticking())
    with pytest.raises(requests.HTTPError):
        client.get("u")
    assert len(calls) == 1
    assert slept == []


def test_requests_are_spaced(agent):
    # readings: before and after the first request, then before and after the second, 0.05 s later
    times = iter([1000.0, 1000.0, 1000.05, 1000.2])
    slept = []
    client = Client(get=answering(200, 200), sleep=slept.append, clock=lambda: next(times))
    client.get("u")
    client.get("u")
    assert slept == [pytest.approx(0.15)]


def test_user_agent_is_not_in_the_client_repr(agent):
    client = Client(get=answering(200), clock=ticking())
    client.get("u")
    assert agent not in repr(client)
