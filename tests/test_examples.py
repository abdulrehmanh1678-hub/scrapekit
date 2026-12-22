"""Every example config is valid, and the live-server path works end to end."""

from __future__ import annotations

import functools
import http.server
import threading

import pytest
import requests

from scrapekit.config import Settings, load_config, parse_config
from scrapekit.fetcher import Fetcher
from scrapekit.scraper import Scraper
from tests.conftest import EXAMPLES, FIXTURES


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("*.yaml")), ids=lambda p: p.name)
def test_example_configs_are_valid(path):
    config = load_config(path)
    assert config.fields
    assert config.settings.respect_robots is True


@pytest.fixture
def local_site():
    """Serve the books fixtures on a real local HTTP server."""
    handler = functools.partial(_QuietHandler, directory=str(FIXTURES / "books"))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def test_real_http_round_trip(local_site):
    config = parse_config(
        {
            "start_urls": [f"{local_site}/catalogue/page-1.html"],
            "settings": {"delay": 0},
            "items": {
                "selector": "article.product_pod",
                "fields": {
                    "title": {"css": "h3 a", "attr": "title"},
                    "price": {"css": ".price_color", "type": "price"},
                },
            },
            "pagination": {"next": "li.next a"},
            "dedupe_on": "title",
        }
    )
    session = requests.Session()
    session.trust_env = False  # ignore any proxy settings for localhost
    scraper = Scraper(config, Fetcher(Settings(delay=0), session))
    items = list(scraper.run())
    assert len(items) == 5
    assert items[0] == {"title": "The Quiet Compiler", "price": 23.5}
    assert scraper.stats.pages == 2
