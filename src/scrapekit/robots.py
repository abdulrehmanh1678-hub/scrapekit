"""Read robots.txt the way RFC 9309 describes it.

Python has a parser of its own, but up to version 3.12 it takes ``*`` and ``$`` in a path for
ordinary characters, lets the first rule win instead of the longest, and stops at the first group
for a user agent. A rule such as ``Disallow: /*?sort=`` then forbids nothing. In every version it
drops a ``Crawl-delay`` with a fraction.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

MAX_SIZE = 500 * 1024  # what the RFC asks a crawler to read at least
_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, path pattern)
    crawl_delay: float | None = None


class Robots:
    """The rules of one site for one user agent.

    >>> robots = Robots("User-agent: *\\nDisallow: /*?sort=\\nCrawl-delay: 2.5", "scrapekit/0.1")
    >>> robots.allows("https://shop.test/list?sort=price"), robots.crawl_delay
    (False, 2.5)
    """

    def __init__(self, text: str, user_agent: str) -> None:
        groups = _groups(text[:MAX_SIZE])
        # Every product in the string counts, so "Mozilla/5.0 (compatible; scrapekit/0.1)" also
        # obeys the group for scrapekit.
        products = {name.lower() for name in re.findall(r"[A-Za-z_-]+", user_agent)}
        ours = [group for group in groups if products.intersection(group.agents)]
        ours = ours or [group for group in groups if "*" in group.agents]
        self.rules = [rule for group in ours for rule in group.rules]
        delays = [group.crawl_delay for group in ours if group.crawl_delay is not None]
        self.crawl_delay = max(delays, default=None)

    def allows(self, url: str) -> bool:
        """The longest rule that fits decides. Between two of one length, the one that allows."""
        parts = urlsplit(url)
        path = _normal((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        if path == "/robots.txt":
            return True
        fitting = [(len(pattern), allow) for allow, pattern in self.rules if _fits(pattern, path)]
        return max(fitting, default=(0, True))[1]


def _groups(text: str) -> list[_Group]:
    groups: list[_Group] = []
    naming = False  # whether the last line was a User-agent line, so another one joins it
    for line in text.lstrip("\ufeff").splitlines():
        key, colon, value = line.partition("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not colon:
            continue
        if key == "user-agent":
            if not naming:
                groups.append(_Group())
            naming = True
            product = re.match(r"\*|[A-Za-z_-]+", value)
            if product:
                groups[-1].agents.append(product[0].lower())
        elif key in ("allow", "disallow", "crawl-delay") and groups:
            naming = False
            if key == "crawl-delay":
                if re.fullmatch(r"\d+(\.\d+)?|\.\d+", value):
                    groups[-1].crawl_delay = float(value)
            elif value:  # an empty Disallow forbids nothing
                groups[-1].rules.append((key == "allow", _normal(value)))
    return groups


def _fits(pattern: str, path: str) -> bool:
    """Whether ``path`` starts with ``pattern``, where * is anything and a final $ is the end."""
    to_the_end = pattern.endswith("$")
    first, *rest = pattern.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    if not rest:
        return not to_the_end or path == first
    at = len(first)
    for piece in rest[:-1]:
        found = path.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    if to_the_end:
        return len(path) - len(rest[-1]) >= at and path.endswith(rest[-1])
    return path.find(rest[-1], at) >= 0


def _normal(path: str) -> str:
    """One spelling for paths that mean the same: ``/caf%c3%a9``, ``/caf%C3%A9`` and ``/café``."""

    def spell(found: re.Match[str]) -> str:
        byte = int(found[0][1:], 16)
        return chr(byte) if byte in _UNRESERVED else found[0].upper()

    return re.sub(r"%[0-9A-Fa-f]{2}", spell, quote(path, safe="%/?#[]@!$&'()*+,;=:~"))
