from __future__ import annotations

import pytest
import requests

from scrapekit.config import Settings
from scrapekit.fetcher import Fetcher, FetchError, RobotsDisallowed, _retry_after_seconds
from tests.conftest import FIXTURES, ScriptedAdapter

ROBOTS_OK = (404, "", None)
PAGE = (200, "<html><body>ok</body></html>", {"Content-Type": "text/html"})


def test_fetches_page_and_sends_user_agent(make_fetcher, sites):
    fetcher = make_fetcher(sites, Settings(user_agent="test-bot/1.0"))
    page = fetcher.get("https://books.toscrape.com/catalogue/page-1.html")
    assert page.status == 200
    assert b"All products" in page.content
    assert page.encoding is None  # no charset header, so the <meta> tag decides
    assert all(r.headers["User-Agent"] == "test-bot/1.0" for r in sites.requests)
    assert sites.urls[0] == "https://books.toscrape.com/robots.txt"
    assert fetcher.stats["pages"] == 1


def test_custom_headers_are_sent(make_fetcher, sites):
    fetcher = make_fetcher(sites, Settings(headers={"Accept-Language": "en-GB"}))
    fetcher.get("https://books.toscrape.com/catalogue/page-1.html")
    assert sites.requests[-1].headers["Accept-Language"] == "en-GB"


def test_robots_txt_is_respected(make_fetcher, sites):
    fetcher = make_fetcher(sites)
    with pytest.raises(RobotsDisallowed):
        fetcher.get("https://books.toscrape.com/catalogue/private/index.html")
    assert fetcher.stats["robots_blocked"] == 1
    # robots.txt was read once, the private page never requested
    assert sites.urls == ["https://books.toscrape.com/robots.txt"]


def test_robots_txt_fetched_once_per_site(make_fetcher, sites):
    fetcher = make_fetcher(sites)
    fetcher.get("https://books.toscrape.com/catalogue/page-1.html")
    fetcher.get("https://books.toscrape.com/catalogue/page-2.html")
    assert sites.urls.count("https://books.toscrape.com/robots.txt") == 1


def test_robots_can_be_disabled(make_fetcher, sites):
    fetcher = make_fetcher(sites, Settings(respect_robots=False))
    page = fetcher.get("https://books.toscrape.com/catalogue/private/index.html")
    assert b"staff only" in page.content
    assert "https://books.toscrape.com/robots.txt" not in sites.urls


@pytest.mark.parametrize(
    ("robots_status", "allowed"),
    [(404, True), (410, True), (401, False), (403, False), (500, False)],
)
def test_robots_status_codes(make_fetcher, robots_status, allowed):
    adapter = ScriptedAdapter([(robots_status, "", None), PAGE])
    fetcher = make_fetcher(adapter)
    assert fetcher.allowed("https://site.example/page") is allowed


def test_robots_unreachable_means_disallowed(make_fetcher):
    adapter = ScriptedAdapter([requests.ConnectionError("down")])
    fetcher = make_fetcher(adapter)
    assert fetcher.allowed("https://site.example/page") is False
    with pytest.raises(RobotsDisallowed, match="could not be read"):
        fetcher.get("https://site.example/page")


def test_crawl_delay_from_robots(make_fetcher, clock):
    robots = (200, "User-agent: *\nCrawl-delay: 5\n", {"Content-Type": "text/plain"})
    adapter = ScriptedAdapter([robots, PAGE, PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=1))
    fetcher.get("https://site.example/a")
    fetcher.get("https://site.example/b")
    assert fetcher.delay_for("https://site.example/a") == 5.0
    assert clock.sleeps[-1] == pytest.approx(5.0)


def test_rate_limit_between_requests_to_same_host(make_fetcher, clock):
    adapter = ScriptedAdapter([ROBOTS_OK, PAGE, PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=2))
    fetcher.get("https://site.example/a")
    fetcher.get("https://site.example/b")
    # one wait after robots.txt, one between the two pages
    assert clock.sleeps == [pytest.approx(2.0), pytest.approx(2.0)]


def test_no_wait_when_enough_time_passed(make_fetcher, clock):
    adapter = ScriptedAdapter([PAGE, PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=2, respect_robots=False))
    fetcher.get("https://site.example/a")
    clock.now += 10
    fetcher.get("https://site.example/b")
    assert clock.sleeps == []


def test_different_hosts_do_not_wait_for_each_other(make_fetcher, clock):
    adapter = ScriptedAdapter([PAGE, PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=2, respect_robots=False))
    fetcher.get("https://one.example/")
    fetcher.get("https://two.example/")
    assert clock.sleeps == []


def test_retries_server_errors_with_exponential_backoff(make_fetcher, clock):
    adapter = ScriptedAdapter([(503, "", None), (502, "", None), PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=0, backoff=1, respect_robots=False))
    page = fetcher.get("https://site.example/")
    assert page.status == 200
    assert clock.sleeps == [1.0, 2.0]
    assert fetcher.stats["retries"] == 2


def test_retry_after_header_is_honoured(make_fetcher, clock):
    adapter = ScriptedAdapter([(429, "", {"Retry-After": "7"}), PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=0, backoff=1, respect_robots=False))
    fetcher.get("https://site.example/")
    assert clock.sleeps == [7.0]


def test_a_site_that_asks_for_a_long_rest_gets_it(make_fetcher, clock):
    adapter = ScriptedAdapter([(429, "", {"Retry-After": "600"}), PAGE, PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=0, respect_robots=False))
    with pytest.raises(FetchError, match="come back in 600 s"):
        fetcher.get("https://site.example/1")
    with pytest.raises(FetchError, match="asked for more time"):
        fetcher.get("https://site.example/2")
    assert (len(adapter.requests), clock.sleeps) == (1, [])
    assert fetcher.get("https://other.example/").status == 200
    clock.sleep(600)
    assert fetcher.get("https://site.example/2").status == 200


def redirect(target, status=302):
    return (status, "", {"Location": target})


def test_a_redirect_waits_its_turn_and_gives_the_final_address(make_fetcher, clock):
    adapter = ScriptedAdapter([redirect("/new", 301), redirect("https://b.example/x"), PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=2, respect_robots=False))
    assert fetcher.get("https://a.example/old").url == "https://b.example/x"
    assert [r.url for r in adapter.requests] == [
        "https://a.example/old",
        "https://a.example/new",
        "https://b.example/x",
    ]
    assert clock.sleeps == [2.0]  # between the two requests to a.example
    assert fetcher.stats["pages"] == 1


def test_a_redirect_does_not_get_round_robots_txt(make_fetcher):
    rules = (200, "User-agent: *\nDisallow: /private", None)
    adapter = ScriptedAdapter([rules, redirect("/private/list")])
    with pytest.raises(RobotsDisallowed, match="/private/list"):
        make_fetcher(adapter, Settings(delay=0)).get("https://a.example/list")
    adapter = ScriptedAdapter([(404, "", None), redirect("https://b.example/private"), rules])
    with pytest.raises(RobotsDisallowed, match=r"b\.example"):
        make_fetcher(adapter, Settings(delay=0)).get("https://a.example/list")


def test_a_login_stays_with_the_site_it_is_for(make_fetcher):
    adapter = ScriptedAdapter([redirect("/in"), redirect("https://b.example/"), PAGE])
    login = {"Authorization": "Bearer mine", "Cookie": "id=mine", "Accept-Language": "en"}
    fetcher = make_fetcher(adapter, Settings(delay=0, respect_robots=False, headers=login))
    fetcher.get("https://a.example/")
    sent = [(r.headers.get("Authorization"), r.headers.get("Cookie")) for r in adapter.requests]
    assert sent == [("Bearer mine", "id=mine")] * 2 + [(None, None)]
    assert adapter.requests[-1].headers["Accept-Language"] == "en"


@pytest.mark.parametrize(
    ("target", "says"), [("/again", "more than 10 times"), ("file:///etc/passwd", "no web address")]
)
def test_redirects_that_lead_nowhere(make_fetcher, target, says):
    adapter = ScriptedAdapter([redirect(target)] * 20)
    with pytest.raises(FetchError, match=says):
        make_fetcher(adapter, Settings(delay=0, respect_robots=False)).get("https://a.example/")
    assert len(adapter.requests) <= 11


def test_connection_errors_are_retried(make_fetcher, clock):
    adapter = ScriptedAdapter([requests.ConnectionError("reset"), requests.Timeout("slow"), PAGE])
    fetcher = make_fetcher(adapter, Settings(delay=0, respect_robots=False))
    assert fetcher.get("https://site.example/").status == 200


def test_gives_up_after_retries(make_fetcher):
    adapter = ScriptedAdapter([(500, "", None)] * 3)
    fetcher = make_fetcher(adapter, Settings(delay=0, retries=2, respect_robots=False))
    with pytest.raises(FetchError, match="after 3 attempts"):
        fetcher.get("https://site.example/")
    assert len(adapter.requests) == 3
    assert fetcher.stats["failures"] == 1


def test_client_errors_are_not_retried(make_fetcher):
    adapter = ScriptedAdapter([(404, "", None)])
    fetcher = make_fetcher(adapter, Settings(delay=0, respect_robots=False))
    with pytest.raises(FetchError, match="HTTP 404"):
        fetcher.get("https://site.example/missing")
    assert len(adapter.requests) == 1


def test_declared_charset_is_kept(make_fetcher):
    adapter = ScriptedAdapter([(200, "<p>x</p>", {"Content-Type": "text/html; charset=utf-8"})])
    fetcher = make_fetcher(adapter, Settings(respect_robots=False))
    assert fetcher.get("https://site.example/").encoding == "utf-8"


def test_file_urls_are_read_from_disk(make_fetcher, sites):
    fetcher = make_fetcher(sites)
    path = FIXTURES / "books" / "catalogue" / "page-1.html"
    page = fetcher.get(path.as_uri())
    assert b"All products" in page.content
    assert sites.requests == []


def test_missing_file_url(make_fetcher, sites, tmp_path):
    with pytest.raises(FetchError, match="cannot read"):
        make_fetcher(sites).get((tmp_path / "nope.html").as_uri())


def test_default_fetcher_uses_real_session():
    fetcher = Fetcher()
    assert isinstance(fetcher.session, requests.Session)
    assert fetcher.session.headers["User-Agent"].startswith("scrapekit/")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        ("12", 12.0),
        ("soon", None),
        ("Wed, 21 Oct 2015 07:28:00 GMT", 0.0),
    ],
)
def test_retry_after_parsing(value, expected):
    assert _retry_after_seconds(value) == expected
