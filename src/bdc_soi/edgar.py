"""Requests to the SEC: the User-Agent its fair-access policy asks for, pacing and back-off."""
from __future__ import annotations

import os
import time

import requests

from bdc_soi.workdir import UsageError

MIN_GAP = 0.2          # ~5 requests/s, half the SEC ceiling
# Answers that are worth asking again for. 429 and 503 are the reference behaviour; 500, 502 and 504 were added
# after the SEC's full-text search returned transient 500s to requests that succeeded when repeated.
RETRY_STATUS = (429, 503, 500, 502, 504)


def user_agent() -> str:
    """The value of SEC_USER_AGENT. There is no default, and messages never echo the value."""
    value = os.environ.get("SEC_USER_AGENT", "")
    if "@" not in value:
        raise UsageError("set SEC_USER_AGENT to your name and a contact email address; the SEC asks for one")
    # requests and http.client refuse these with errors that quote the value
    if value[0].isspace() or any(c in "\r\n" or ord(c) > 255 for c in value):
        raise UsageError("SEC_USER_AGENT cannot be sent: remove leading spaces, line breaks and non-Latin-1 characters")
    return value


class Client:
    def __init__(self, get=requests.get, sleep=time.sleep, clock=time.time):
        self._get = get
        self._sleep = sleep
        self._clock = clock
        self._last = 0.0

    def get(self, url, retries=6, **kw) -> requests.Response:
        headers = {"User-Agent": user_agent()}
        for attempt in range(retries):
            dt = self._clock() - self._last
            if dt < MIN_GAP:
                self._sleep(MIN_GAP - dt)
            r = self._get(url, headers=headers, timeout=120, **kw)
            self._last = self._clock()
            if r.status_code in RETRY_STATUS and attempt < retries - 1:
                self._sleep(15 * (attempt + 1))  # back off: 15, 30, 45 ... s
                continue
            r.raise_for_status()
            return r
