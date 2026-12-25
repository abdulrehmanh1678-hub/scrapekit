"""The crawl loop: pages -> items -> (optional) detail pages -> clean records."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from scrapekit.config import Config
from scrapekit.extract import extract_fields, extract_items, parse_html
from scrapekit.fetcher import Fetcher, FetchError, Page, RobotsDisallowed

log = logging.getLogger(__name__)

MISSES = 3  # numbered pages in a row that may fail before the site counts as gone


@dataclass
class RunStats:
    """What happened during a run. Useful for client reports and monitoring."""

    pages: int = 0
    items: int = 0
    detail_pages: int = 0
    dropped: int = 0
    duplicates: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "pages": self.pages,
            "items": self.items,
            "detail_pages": self.detail_pages,
            "dropped": self.dropped,
            "duplicates": self.duplicates,
            "errors": len(self.errors),
        }


class Scraper:
    """Run a :class:`~scrapekit.config.Config` and yield one dict per item.

    >>> scraper = Scraper(load_config("examples/quotes.yaml"))  # doctest: +SKIP
    >>> for item in scraper.run():  # doctest: +SKIP
    ...     print(item["author"], item["text"])
    """

    def __init__(self, config: Config, fetcher: Fetcher | None = None) -> None:
        self.config = config
        self.fetcher = fetcher or Fetcher(config.settings)
        self.stats = RunStats()

    def run(self) -> Iterator[dict[str, Any]]:
        self.stats = RunStats()
        seen_pages: set[str] = set()
        seen_keys: set[Any] = set()
        columns = self.config.field_names
        max_items = self.config.settings.max_items

        for start_url in self._start_urls():
            for page, soup in self._crawl(start_url, seen_pages):
                for element, item in extract_items(
                    soup, self.config.item_selector, self.config.fields, page.url
                ):
                    if self._is_duplicate(item, seen_keys):
                        continue
                    if self.config.follow:
                        item.update(self._follow(element, item, page.url))
                        if self._is_duplicate(item, seen_keys, after_follow=True):
                            continue
                    if not self._has_required(item):
                        continue
                    record = {name: item.get(name) for name in columns}
                    self.stats.items += 1
                    yield record
                    if max_items is not None and self.stats.items >= max_items:
                        log.info("reached max_items=%d, stopping", max_items)
                        return

    # -- crawling ---------------------------------------------------------

    def _start_urls(self) -> list[str]:
        pagination = self.config.pagination
        if pagination and pagination.url_template:
            first = pagination.url_template.format(page=pagination.start)
            return [first, *(u for u in self.config.start_urls if u != first)]
        return list(self.config.start_urls)

    def _crawl(self, url: str, seen: set[str]) -> Iterator[tuple[Page, BeautifulSoup]]:
        """Yield parsed pages, following pagination from ``url``."""
        pagination = self.config.pagination
        page_number = pagination.start if pagination else 1
        max_pages = self.config.settings.max_pages
        next_url: str | None = url
        missed = 0

        while next_url:
            if max_pages is not None and self.stats.pages >= max_pages:
                log.info("reached max_pages=%d, stopping pagination", max_pages)
                return
            if next_url in seen:
                log.debug("already visited %s", next_url)
                return
            seen.add(next_url)

            page = self._fetch(next_url)
            if page is None:
                # Numbered pages with a known end don't need this one to find the next.
                missed += 1
                known = pagination and pagination.url_template and pagination.end is not None
                if known and missed < MISSES:
                    next_url = self._numbered(page_number + 1)
                    page_number += 1
                    continue
                return
            missed = 0
            self.stats.pages += 1
            seen.add(page.url)  # after redirects
            soup = parse_html(page.content, self.config.settings.parser, page.encoding)
            log.info("page %d: %s", self.stats.pages, page.url)
            yield page, soup

            next_url = self._next_page(soup, page.url, page_number)
            page_number += 1

    def _next_page(self, soup: BeautifulSoup, current: str, page_number: int) -> str | None:
        pagination = self.config.pagination
        if pagination is None:
            return None
        if pagination.next:
            link = soup.select_one(pagination.next)
            href = link.get("href") if link is not None else None
            return urljoin(current, str(href)) if href else None

        # url_template mode
        selector = self.config.item_selector
        if pagination.stop_when_empty and selector and not soup.select_one(selector):
            log.info("no items on %s, stopping pagination", current)
            return None
        return self._numbered(page_number + 1)

    def _numbered(self, number: int) -> str | None:
        pagination = self.config.pagination
        assert pagination is not None
        assert pagination.url_template is not None
        if pagination.end is not None and number > pagination.end:
            return None
        return pagination.url_template.format(page=number)

    def _fetch(self, url: str) -> Page | None:
        try:
            return self.fetcher.get(url)
        except RobotsDisallowed as exc:
            log.warning("%s", exc)
            self.stats.errors.append(str(exc))
        except FetchError as exc:
            log.error("%s", exc)
            self.stats.errors.append(str(exc))
        return None

    # -- items ------------------------------------------------------------

    def _follow(self, element: Tag, item: dict[str, Any], base_url: str) -> dict[str, Any]:
        follow = self.config.follow
        assert follow is not None
        empty = {spec.name: spec.default for spec in follow.fields}

        if follow.field:
            link = item.get(follow.field)
        else:
            assert follow.css is not None
            node = element.select_one(follow.css)
            link = node.get("href") if node is not None else None
        if not link:
            return empty

        url = urljoin(base_url, str(link))
        page = self._fetch(url)
        if page is None:
            return empty
        self.stats.detail_pages += 1
        soup = parse_html(page.content, self.config.settings.parser, page.encoding)
        detail = extract_fields(soup, follow.fields, page.url)
        # Detail values fill gaps; they never blank out a value from the list page.
        return {k: v for k, v in detail.items() if v is not None or k not in item}

    def _is_duplicate(
        self, item: dict[str, Any], seen: set[Any], *, after_follow: bool = False
    ) -> bool:
        key_field = self.config.dedupe_on
        if key_field is None:
            return False
        is_item_field = any(f.name == key_field for f in self.config.fields)
        if is_item_field == after_follow:  # check each key exactly once
            return False
        key = item.get(key_field)
        if key is None:
            return False
        hashable = tuple(key) if isinstance(key, list) else key
        if hashable in seen:
            self.stats.duplicates += 1
            return True
        seen.add(hashable)
        return False

    def _has_required(self, item: dict[str, Any]) -> bool:
        specs = list(self.config.fields)
        if self.config.follow:
            specs += list(self.config.follow.fields)
        missing = [s.name for s in specs if s.required and item.get(s.name) in (None, "", [])]
        if missing:
            self.stats.dropped += 1
            log.debug("dropping item missing %s", ", ".join(missing))
            return False
        return True
