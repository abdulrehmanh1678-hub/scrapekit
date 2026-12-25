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
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import url2pathname

import requests

from scrapekit.config import Settings
from scrapekit.robots import Robots

log = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 120.0  # a site that asks for more than this is left alone, not asked again sooner
MAX_REDIRECTS = 10
OFF_LIMITS = "User-agent: *\nDisallow: /"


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
      backoff, honouring ``Retry-After``. A site that asks for more than two
      minutes is left alone until then.
    * Follows redirects one step at a time, so robots.txt and the delay count
      for each address on the way.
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
        self._closed_until: dict[str, float] = {}
        self._robots: dict[str, Robots] = {}
        self._robots_unreadable: set[str] = set()
        self.stats: Counter[str] = Counter()

    # -- public API -------------------------------------------------------

    def get(self, url: str) -> Page:
        """Fetch ``url`` or raise :class:`FetchError` / :class:`RobotsDisallowed`."""
        if url.startswith("file://"):
            return self._read_file(url)
        asked = url
        for _ in range(MAX_REDIRECTS + 1):
            # A redirect is a new address with rules of its own: each step has to be allowed, and
            # waits for its turn at the host it leads to.
            page = self._get_one(url, secrets=_host(url) == _host(asked))
            if isinstance(page, Page):
                return page
            url = page
        raise FetchError(f"{asked} was redirected more than {MAX_REDIRECTS} times")

    def _get_one(self, url: str, secrets: bool) -> Page | str:
        """The page at ``url``, or the address that it redirects to.

        ``secrets`` says whether to send the login headers of the config, which are meant for the
        site that was asked and not for wherever it sends us.
        """
        if self._clock() < self._closed_until.get(_host(url), 0):
            raise FetchError(f"skipped {url}: the site asked for more time")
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
                response = self.session.get(
                    url,
                    timeout=self.settings.timeout,
                    allow_redirects=False,
                    headers=None if secrets else {"Authorization": None, "Cookie": None},
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_problem = f"{type(exc).__name__}: {exc}"
            else:
                if response.is_redirect:
                    target = urljoin(url, response.headers["Location"])
                    if urlsplit(target).scheme not in ("http", "https"):
                        raise FetchError(f"{url} redirects to {target}, which is no web address")
                    log.debug("%s redirects to %s", url, target)
                    return target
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
                rest = _retry_after_seconds(response.headers.get("Retry-After")) or 0
                if rest > MAX_RETRY_AFTER:
                    self._closed_until[_host(url)] = self._clock() + rest
                    self.stats["failures"] += 1
                    raise FetchError(f"{last_problem} for {url}, come back in {rest:.0f} s")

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
        return self._robots_for(url).allows(url)

    def delay_for(self, url: str) -> float:
        """Seconds to wait between requests to this URL's host."""
        delay = self.settings.delay
        if self.settings.respect_robots:
            robots = self._robots.get(_origin(url))
            if robots is not None and robots.crawl_delay is not None:
                delay = max(delay, robots.crawl_delay)
        return delay

    # -- internals --------------------------------------------------------

    def _robots_for(self, url: str) -> Robots:
        origin = _origin(url)
        if origin in self._robots:
            return self._robots[origin]

        robots_url = f"{origin}/robots.txt"
        text = ""  # allows everything
        try:
            self._throttle(robots_url)
            response = self.session.get(robots_url, timeout=self.settings.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            # Can't tell what the site wants, so assume the cautious answer.
            log.warning("could not read %s (%s); treating site as disallowed", robots_url, exc)
            text = OFF_LIMITS
            self._robots_unreadable.add(origin)
        else:
            status = response.status_code
            if status in (401, 403):
                text = OFF_LIMITS
            elif status >= 500:
                log.warning("%s returned %d; treating site as disallowed", robots_url, status)
                text = OFF_LIMITS
                self._robots_unreadable.add(origin)
            elif status < 400:
                text = response.content.decode("utf-8", errors="replace")
        robots = self._robots[origin] = Robots(text, self.settings.user_agent)
        return robots

    def _throttle(self, url: str) -> None:
        host = _host(url)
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
                wait = max(wait, retry_after)
        return wait

    def _read_file(self, url: str) -> Page:
        path = Path(url2pathname(unquote(urlsplit(url).path)))
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise FetchError(f"cannot read {path}: {exc.strerror}") from exc
        self.stats["pages"] += 1
        return Page(url=url, content=content)


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower()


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
