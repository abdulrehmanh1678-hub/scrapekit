"""The examples come from RFC 9309 and from what real sites write."""

import time

import pytest

from scrapekit.robots import Robots

UA = "scrapekit/0.1.0 (+https://example.com/bot)"


def allows(rules, path, agent=UA):
    return Robots(f"User-agent: *\n{rules}", agent).allows(f"https://shop.test{path}")


@pytest.mark.parametrize(
    ("rules", "path", "allowed"),
    [
        ("Disallow: /*?sort=", "/list?sort=price", False),
        ("Disallow: /*?sort=", "/list?page=2", True),
        ("Disallow: /*.pdf$", "/files/a.pdf", False),
        ("Disallow: /*.pdf$", "/files/a.pdf?x=1", True),
        ("Disallow: /*.pdf$", "/files/a.pdf.html", True),
        ("Disallow: /fish*.php", "/fish/salmon.php?id=1", False),
        ("Disallow: /fish*.php", "/Fish.php", True),
        ("Disallow: /a*b*c$", "/a-b-b-c", False),
        ("Disallow: /a*b*c$", "/a-c", True),
        ("Disallow: /ab*ba$", "/aba", True),  # the two halves may not share a letter
        ("Disallow: /private$", "/private/x", True),
        ("Disallow: /private$", "/private", False),
        ("Disallow: /shop\nAllow: /shop/public", "/shop/public/1", True),  # the longest wins
        ("Allow: /shop/public\nDisallow: /shop", "/shop/secret", False),
        ("Allow: /page\nDisallow: /page", "/page", True),  # a tie allows
        ("Disallow: /", "/robots.txt", True),
        ("Disallow: /", "", False),
        ("Disallow:", "/anything", True),
        ("Disallow: /café", "/caf%C3%A9/menu", False),
        ("Disallow: /caf%c3%a9", "/café/menu", False),
        ("Disallow: /%7Ejoe", "/~joe/", False),
        ("Disallow: /a%2Fb", "/a/b", True),
        ("Disallow: /x # not this one", "/x", False),
        ("disallow : /x", "/x", False),
    ],
)
def test_paths(rules, path, allowed):
    assert allows(rules, path) is allowed


GROUPS = """\ufeff# Two groups for one robot, one shared group, and one for the rest
User-agent: ScrapeKit
Disallow: /a

User-agent: OtherBot
User-agent: scrapekit/2.0
Disallow: /b
Crawl-delay: 1.5

User-agent: *
Disallow: /
Crawl-delay: 60
Sitemap: https://shop.test/sitemap.xml
"""


@pytest.mark.parametrize(
    ("agent", "closed", "delay"),
    [
        (UA, "ab", 1.5),
        ("Mozilla/5.0 (compatible; scrapekit/0.1; +https://example.com)", "ab", 1.5),
        ("otherbot", "b", 1.5),
        ("SomebodyElse/1.0", "abc", 60.0),
    ],
)
def test_groups_that_name_a_robot_are_joined_and_replace_the_general_one(agent, closed, delay):
    robots = Robots(GROUPS, agent)
    assert "".join(p for p in "abc" if not robots.allows(f"https://shop.test/{p}")) == closed
    assert robots.crawl_delay == delay


@pytest.mark.parametrize(
    "text", ["", "not a robots file", "Disallow: /", "<html>User-agent</html>"]
)
def test_without_a_group_everything_is_allowed(text):
    robots = Robots(text, UA)
    assert robots.allows("https://shop.test/x")
    assert robots.crawl_delay is None


@pytest.mark.parametrize("delay", ["soon", "-1", "1,5", ""])
def test_a_delay_that_is_no_number_is_ignored(delay):
    assert Robots(f"User-agent: *\nCrawl-delay: {delay}", UA).crawl_delay is None


def test_a_spiteful_pattern_takes_no_time():
    started = time.perf_counter()
    assert allows("Disallow: /" + "a*" * 2000 + "b$", "/" + "a" * 5000)
    assert time.perf_counter() - started < 1
