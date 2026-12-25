from __future__ import annotations

import pytest

from scrapekit.config import Settings, load_config, parse_config
from scrapekit.scraper import Scraper
from tests.conftest import EXAMPLES, FIXTURES, ScriptedAdapter

BOOKS = "https://books.toscrape.com/catalogue/page-1.html"


def books_config(**extra):
    data = {
        "name": "books",
        "start_urls": [BOOKS],
        "settings": {"delay": 0},
        "items": {
            "selector": "article.product_pod",
            "fields": {
                "title": {"css": "h3 a", "attr": "title"},
                "price": {"css": ".price_color", "type": "price"},
                "url": {"css": "h3 a", "attr": "href", "type": "url"},
            },
        },
        "pagination": {"next": "li.next a"},
    }
    data.update(extra)
    return parse_config(data)


def run(config, make_fetcher, adapter):
    scraper = Scraper(config, make_fetcher(adapter, config.settings))
    return scraper, list(scraper.run())


def test_follows_next_links_across_pages(make_fetcher, sites):
    scraper, items = run(books_config(), make_fetcher, sites)
    assert [i["title"] for i in items] == [
        "The Quiet Compiler",
        "Rivers of the North",
        "Small Gardens, Big Ideas",
        "A Year of Bread",
        "Night Trains",
        "Small Gardens, Big Ideas",  # page 2 repeats it; no dedupe configured
    ]
    assert items[0]["price"] == 23.50
    assert items[3]["price"] == 1050.25
    assert items[0]["url"] == (
        "https://books.toscrape.com/catalogue/the-quiet-compiler_101/index.html"
    )
    assert scraper.stats.pages == 2
    assert scraper.stats.items == 6


def test_dedupe_on_field(make_fetcher, sites):
    scraper, items = run(books_config(dedupe_on="url"), make_fetcher, sites)
    assert len(items) == 5
    assert scraper.stats.duplicates == 1


def test_records_have_every_column_in_order(make_fetcher, sites):
    _, items = run(books_config(), make_fetcher, sites)
    assert list(items[0]) == ["title", "price", "url"]


def test_max_pages(make_fetcher, sites):
    config = books_config().with_settings(max_pages=1)
    scraper, items = run(config, make_fetcher, sites)
    assert len(items) == 3
    assert scraper.stats.pages == 1


def test_max_items_stops_early_without_fetching_more(make_fetcher, sites):
    config = books_config().with_settings(max_items=2)
    _, items = run(config, make_fetcher, sites)
    assert len(items) == 2
    assert "https://books.toscrape.com/catalogue/page-2.html" not in sites.urls


def test_follow_detail_pages(make_fetcher, sites):
    config = books_config(
        follow={
            "field": "url",
            "fields": {
                "upc": "table tr:nth-of-type(1) td",
                "description": "#product_description + p",
            },
        },
        dedupe_on="url",
    )
    scraper, items = run(config, make_fetcher, sites)
    assert len(items) == 5
    assert items[0]["upc"] == "a1b2c3d4e5f60001"
    assert items[0]["description"].startswith("A novel about a program")
    assert scraper.stats.detail_pages == 5  # the duplicate was skipped before following


def test_follow_by_css(make_fetcher, sites):
    config = books_config(follow={"css": "h3 a", "fields": {"upc": "table td"}})
    config = config.with_settings(max_pages=1)
    _, items = run(config, make_fetcher, sites)
    assert [i["upc"] for i in items] == [
        "a1b2c3d4e5f60001",
        "a1b2c3d4e5f60002",
        "a1b2c3d4e5f60003",
    ]


def test_dedupe_on_detail_field(make_fetcher, sites):
    config = books_config(follow={"field": "url", "fields": {"upc": "table td"}}, dedupe_on="upc")
    scraper, items = run(config, make_fetcher, sites)
    assert len(items) == 5
    assert scraper.stats.duplicates == 1


def test_detail_page_failure_keeps_item(make_fetcher):
    listing = """<div class="i"><a href="/gone">x</a><h2>Kept</h2></div>"""
    adapter = ScriptedAdapter([(200, listing, None), (404, "", None)])
    config = parse_config(
        {
            "start_urls": ["https://site.example/"],
            "settings": {"delay": 0, "respect_robots": False},
            "items": {"selector": "div.i", "fields": {"name": "h2"}},
            "follow": {"css": "a", "fields": {"extra": {"css": "p", "default": "?"}}},
        }
    )
    scraper, items = run(config, make_fetcher, adapter)
    assert items == [{"name": "Kept", "extra": "?"}]
    assert len(scraper.stats.errors) == 1


def test_follow_without_link_fills_defaults(make_fetcher):
    adapter = ScriptedAdapter([(200, "<div class='i'><h2>No link</h2></div>", None)])
    config = parse_config(
        {
            "start_urls": ["https://site.example/"],
            "settings": {"delay": 0, "respect_robots": False},
            "items": {"selector": "div.i", "fields": {"name": "h2"}},
            "follow": {"css": "a", "fields": {"extra": "p"}},
        }
    )
    _, items = run(config, make_fetcher, adapter)
    assert items == [{"name": "No link", "extra": None}]
    assert len(adapter.requests) == 1


def test_required_fields_drop_incomplete_items(make_fetcher):
    html = "<div class='i'><h2>A</h2><b>1</b></div><div class='i'><h2>B</h2></div>"
    adapter = ScriptedAdapter([(200, html, None)])
    config = parse_config(
        {
            "start_urls": ["https://site.example/"],
            "settings": {"respect_robots": False},
            "items": {
                "selector": "div.i",
                "fields": {"name": "h2", "num": {"css": "b", "type": "int", "required": True}},
            },
        }
    )
    scraper, items = run(config, make_fetcher, adapter)
    assert items == [{"name": "A", "num": 1}]
    assert scraper.stats.dropped == 1


def test_url_template_pagination_stops_on_empty_page(make_fetcher, sites):
    config = load_config(EXAMPLES / "quotes_numbered.yaml").with_settings(delay=0)
    scraper, items = run(config, make_fetcher, sites)
    assert len(items) == 5
    assert scraper.stats.pages == 3  # pages 1, 2 and the empty page 3
    assert "https://quotes.toscrape.com/page/4/" not in sites.urls


def numbered(make_fetcher, answers, **pagination):
    config = parse_config(
        {
            "settings": {"delay": 0, "respect_robots": False},
            "items": {"selector": "li", "fields": {"n": {}}},
            "pagination": {"url_template": "https://a.example/{page}", **pagination},
        }
    )
    scraper = Scraper(config, make_fetcher(ScriptedAdapter(answers), config.settings))
    return [item["n"] for item in scraper.run()], scraper.stats


def page(n):
    return (200, f"<li>{n}</li>", None)


GONE = (404, "", None)


def test_one_bad_page_does_not_end_the_run(make_fetcher):
    answers = [page(1), GONE, page(3), GONE, GONE, page(6)]
    found, stats = numbered(make_fetcher, answers, end=6)
    assert (found, stats.pages, len(stats.errors)) == (["1", "3", "6"], 3, 3)


def test_three_in_a_row_do(make_fetcher):
    found, stats = numbered(make_fetcher, [page(1), GONE, GONE, GONE, page(5)], end=100)
    assert (found, len(stats.errors)) == (["1"], 3)


def test_without_an_end_a_missing_page_is_the_end(make_fetcher):
    found, stats = numbered(make_fetcher, [page(1), GONE, page(3)])
    assert (found, len(stats.errors)) == (["1"], 1)


def test_url_template_respects_end(make_fetcher, sites):
    config = parse_config(
        {
            "settings": {"delay": 0},
            "items": {"selector": "div.quote", "fields": {"author": "small.author"}},
            "pagination": {"url_template": "https://quotes.toscrape.com/page/{page}/", "end": 1},
        }
    )
    scraper, items = run(config, make_fetcher, sites)
    assert len(items) == 3
    assert scraper.stats.pages == 1


def test_pagination_loops_are_not_followed(make_fetcher):
    looping = "<div class='i'>x</div><a class='next' href='/'>next</a>"
    adapter = ScriptedAdapter([(200, looping, None)] * 3)
    config = parse_config(
        {
            "start_urls": ["https://site.example/"],
            "settings": {"respect_robots": False},
            "items": {"selector": "div.i", "fields": {"t": "div"}},
            "pagination": {"next": "a.next"},
        }
    )
    scraper, _ = run(config, make_fetcher, adapter)
    assert scraper.stats.pages == 1


def test_robots_blocked_start_url_is_recorded(make_fetcher, sites):
    config = books_config(start_urls=["https://books.toscrape.com/catalogue/private/"])
    scraper, items = run(config, make_fetcher, sites)
    assert items == []
    assert "robots.txt disallows" in scraper.stats.errors[0]


def test_file_urls_work_offline(make_fetcher, sites):
    url = (FIXTURES / "quotes" / "index.html").as_uri()
    config = parse_config(
        {
            "start_urls": [url],
            "items": {"selector": "div.quote", "fields": {"author": "small.author"}},
        }
    )
    _, items = run(config, make_fetcher, sites)
    assert [i["author"] for i in items] == ["Ada Example", "Ben Placeholder", "Ada Example"]


def test_default_fetcher_built_from_settings():
    config = books_config(settings={"delay": 3})
    assert Scraper(config).fetcher.settings == Settings(delay=3)


@pytest.mark.parametrize("bad_status", [500, 503])
def test_failed_start_page_is_reported(make_fetcher, bad_status):
    adapter = ScriptedAdapter([(bad_status, "", None)] * 2)
    config = parse_config(
        {
            "start_urls": ["https://site.example/"],
            "settings": {"respect_robots": False, "retries": 1, "delay": 0},
            "items": {"fields": {"t": "h1"}},
        }
    )
    scraper, items = run(config, make_fetcher, adapter)
    assert items == []
    assert scraper.stats.as_dict()["errors"] == 1
