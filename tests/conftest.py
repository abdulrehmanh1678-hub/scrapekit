"""Shared fixtures. Nothing here touches the network.

``FixtureAdapter`` plugs into a ``requests.Session`` and answers requests for
the practice sites from local files in ``tests/fixtures``, so the example
configs can be run unchanged.
"""

from __future__ import annotations

import sqlite3
from collections import deque
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import requests
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict
from requests.utils import get_encoding_from_headers

from scrapekit.config import Settings
from scrapekit.fetcher import Fetcher

FIXTURES = Path(__file__).parent / "fixtures"
EXAMPLES = Path(__file__).parent.parent / "examples"

SITES = {
    "books.toscrape.com": FIXTURES / "books",
    "quotes.toscrape.com": FIXTURES / "quotes",
}


def query(db, sql: str) -> list[tuple]:
    """Run a query and close the connection (keeps ResourceWarnings away)."""
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql).fetchall()


def make_response(request, status=200, body=b"", headers=None):
    resp = requests.Response()
    resp.status_code = status
    resp._content = body if isinstance(body, bytes) else body.encode("utf-8")
    resp.headers = CaseInsensitiveDict(headers or {"Content-Type": "text/html"})
    resp.encoding = get_encoding_from_headers(resp.headers)
    resp.url = request.url
    resp.request = request
    resp.reason = "OK" if status < 400 else "Error"
    return resp


class FixtureAdapter(BaseAdapter):
    """Serve ``SITES`` from disk. Records every request for assertions."""

    def __init__(self, sites=None):
        super().__init__()
        self.sites = sites or SITES
        self.requests: list[requests.PreparedRequest] = []

    def send(self, request, **kwargs):
        self.requests.append(request)
        parts = urlsplit(request.url)
        root = self.sites.get(parts.hostname or "")
        if root is None:
            return make_response(request, 404, b"unknown host")
        rel = parts.path.lstrip("/")
        if rel == "" or rel.endswith("/"):
            rel += "index.html"
        path = root / rel
        if not path.is_file():
            return make_response(request, 404, b"not found", {"Content-Type": "text/plain"})
        ctype = "text/plain" if path.suffix == ".txt" else "text/html"
        return make_response(request, 200, path.read_bytes(), {"Content-Type": ctype})

    def close(self):
        pass

    @property
    def urls(self) -> list[str]:
        return [r.url for r in self.requests]


class ScriptedAdapter(BaseAdapter):
    """Return queued responses (or raise queued exceptions) in order."""

    def __init__(self, script):
        super().__init__()
        self.script = deque(script)
        self.requests: list[requests.PreparedRequest] = []

    def send(self, request, **kwargs):
        self.requests.append(request)
        step = self.script.popleft() if self.script else (200, "<html></html>", None)
        if isinstance(step, Exception):
            raise step
        status, body, headers = step
        return make_response(request, status, body, headers)

    def close(self):
        pass


class FakeClock:
    """A clock that only moves when the fetcher sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def session_with(adapter: BaseAdapter) -> requests.Session:
    session = requests.Session()
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def sites() -> FixtureAdapter:
    return FixtureAdapter()


@pytest.fixture
def make_fetcher(clock: FakeClock) -> Callable[..., Fetcher]:
    """Build a Fetcher on a given adapter with a fake clock."""

    def build(adapter: BaseAdapter, settings: Settings | None = None) -> Fetcher:
        return Fetcher(
            settings or Settings(), session_with(adapter), sleep=clock.sleep, clock=clock
        )

    return build


@pytest.fixture
def offline(monkeypatch, sites: FixtureAdapter, clock: FakeClock) -> FixtureAdapter:
    """Route every requests.Session created by scrapekit to the fixtures."""
    real_init = requests.Session.__init__

    def patched_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        self.mount("http://", sites)
        self.mount("https://", sites)

    monkeypatch.setattr(requests.Session, "__init__", patched_init)
    monkeypatch.setattr("scrapekit.fetcher.time.sleep", clock.sleep)
    monkeypatch.setattr("scrapekit.fetcher.time.monotonic", clock)
    return sites
