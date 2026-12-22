"""Polite HTTP fetching: robots.txt, per-host rate limiting and retries."""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname
from urllib.robotparser import RobotFileParser

import requests

from scrapekit.config import Settings

log = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 120.0


class FetchError(Exception):
    """A page could not be fetched (after retries)."""


class RobotsDisallowed(FetchError):
    """robots.txt forbids fetching this URL for our user agent."""


@dataclass(frozen=True)
class Page:
    """A fetched document. ``encoding`` is set only when the server declared one."""

    url: str
    content: bytes
    status: int = 200
    encoding: str | None = None


class Fetcher:
    """Fetch pages the polite way.

    * Checks ``robots.txt`` once per site and honours ``Crawl-delay``.
    * Waits at least ``settings.delay`` seconds between requests to one host.
    * Retries connection errors and 429/5xx responses with exponential
      backoff, honouring ``Retry-After``.
    * Reads ``file://`` URLs from disk, handy for developing selectors
      against saved pages.

    ``sleep`` and ``clock`` are injectable so tests never really wait.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        session: requests.Session | None = None,
        *,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = self.settings.user_agent
        self.session.headers.update(self.settings.headers)
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._robots_unreadable: set[str] = set()
        self.stats: Counter[str] = Counter()

    # -- public API -------------------------------------------------------

    def get(self, url: str) -> Page:
        """Fetch ``url`` or raise :class:`FetchError` / :class:`RobotsDisallowed`."""
        if url.startswith("file://"):
            return self._read_file(url)
        if self.settings.respect_robots and not self.allowed(url):
            self.stats["robots_blocked"] += 1
            if _origin(url) in self._robots_unreadable:
                raise RobotsDisallowed(
                    f"skipped {url}: {_origin(url)}/robots.txt could not be read, "
                    "so the site is treated as off-limits"
                )
            raise RobotsDisallowed(f"robots.txt disallows {url}")

        retries = self.settings.retries
        last_problem = ""
        for attempt in range(retries + 1):
            self._throttle(url)
            response = None
            try:
                response = self.session.get(url, timeout=self.settings.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_problem = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code not in RETRY_STATUSES:
                    if response.status_code >= 400:
                        self.stats["http_errors"] += 1
                        raise FetchError(f"HTTP {response.status_code} for {url}")
                    self.stats["pages"] += 1
                    return Page(
                        url=response.url or url,
                        content=response.content,
                        status=response.status_code,
                        encoding=_declared_encoding(response),
                    )
                last_problem = f"HTTP {response.status_code}"

            if attempt < retries:
                wait = self._backoff(attempt, response)
                self.stats["retries"] += 1
                log.warning(
                    "%s for %s, retry %d/%d in %.1fs",
                    last_problem,
                    url,
                    attempt + 1,
                    retries,
                    wait,
                )
                self._sleep(wait)

        self.stats["failures"] += 1
        raise FetchError(f"giving up on {url} after {retries + 1} attempts ({last_problem})")

    def allowed(self, url: str) -> bool:
        """Does robots.txt allow our user agent to fetch ``url``?"""
        parser = self._robots_for(url)
        if parser is None:
            return True
        return parser.can_fetch(self.settings.user_agent, url)

    def delay_for(self, url: str) -> float:
        """Seconds to wait between requests to this URL's host."""
        delay = self.settings.delay
        if self.settings.respect_robots:
            parser = self._robots.get(_origin(url))
            if parser is not None:
                crawl_delay = parser.crawl_delay(self.settings.user_agent)
                if crawl_delay:
                    delay = max(delay, float(crawl_delay))
        return delay

    # -- internals --------------------------------------------------------

    def _robots_for(self, url: str) -> RobotFileParser | None:
        origin = _origin(url)
        if origin in self._robots:
            return self._robots[origin]

        robots_url = f"{origin}/robots.txt"
        parser = RobotFileParser(robots_url)
        try:
            self._throttle(robots_url)
            response = self.session.get(robots_url, timeout=self.settings.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            # Can't tell what the site wants, so assume the cautious answer.
            log.warning("could not read %s (%s); treating site as disallowed", robots_url, exc)
            parser.disallow_all = True
            self._robots_unreadable.add(origin)
        else:
            status = response.status_code
            if status in (401, 403):
                parser.disallow_all = True
            elif 400 <= status < 500:
                parser.allow_all = True
            elif status >= 500:
                log.warning("%s returned %d; treating site as disallowed", robots_url, status)
                parser.disallow_all = True
                self._robots_unreadable.add(origin)
            else:
                parser.parse(response.text.splitlines())
        self._robots[origin] = parser
        return parser

    def _throttle(self, url: str) -> None:
        host = urlsplit(url).netloc.lower()
        delay = self.delay_for(url)
        last = self._last_request.get(host)
        if last is not None:
            elapsed = self._clock() - last
            if elapsed < delay:
                self._sleep(delay - elapsed)
        self._last_request[host] = self._clock()

    def _backoff(self, attempt: int, response: requests.Response | None) -> float:
        wait = self.settings.backoff * (2**attempt)
        if response is not None:
            retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
            if retry_after is not None:
                wait = max(wait, min(retry_after, MAX_RETRY_AFTER))
        return wait

    def _read_file(self, url: str) -> Page:
        path = Path(url2pathname(unquote(urlsplit(url).path)))
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise FetchError(f"cannot read {path}: {exc.strerror}") from exc
        self.stats["pages"] += 1
        return Page(url=url, content=content)


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _declared_encoding(response: requests.Response) -> str | None:
    content_type = response.headers.get("Content-Type", "")
    if "charset=" in content_type.lower():
        return response.encoding
    return None


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:  # pragma: no cover - older Pythons return None
        return None
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
