from __future__ import annotations

import pytest

from scrapekit.config import parse_field
from scrapekit.extract import extract_field, extract_items, parse_html, parse_price

HTML = """
<html><body>
  <div class="card" data-id="7">
    <h2>  First
        card </h2>
    <a class="more" href="/items/7?ref=list">Read more</a>
    <span class="price">£1,299.50</span>
    <p class="stars star-rating Four"></p>
    <ul><li>red</li><li>green</li><li> </li></ul>
    <div class="body"><b>Bold</b> text</div>
    <span class="count">Qty: 12 units</span>
  </div>
  <div class="card" data-id="8">
    <h2>Second</h2>
    <span class="price">N/A</span>
  </div>
</body></html>
"""

BASE = "https://shop.example/catalogue/page-1.html"


@pytest.fixture
def card():
    return parse_html(HTML).select_one("div.card")


def field(spec, name="f"):
    return parse_field(name, spec, "test")


def test_text_is_whitespace_normalised(card):
    assert extract_field(card, field("h2"), BASE) == "First card"


def test_attribute(card):
    assert (
        extract_field(card, field({"css": "a.more", "attr": "href"}), BASE) == "/items/7?ref=list"
    )


def test_attribute_on_scope_itself(card):
    assert extract_field(card, field({"attr": "data-id", "type": "int"}), BASE) == 7


def test_url_type_resolves_relative_links(card):
    spec = field({"css": "a.more", "attr": "href", "type": "url"})
    assert extract_field(card, spec, BASE) == "https://shop.example/items/7?ref=list"


def test_multi_valued_attribute_regex_and_map(card):
    spec = field(
        {
            "css": "p.stars",
            "attr": "class",
            "regex": r"star-rating (\w+)",
            "map": {"Four": 4},
            "type": "int",
        }
    )
    assert extract_field(card, spec, BASE) == 4


def test_regex_without_group_returns_whole_match(card):
    assert extract_field(card, field({"css": ".count", "regex": r"\d+"}), BASE) == "12"


def test_regex_no_match_uses_default(card):
    spec = field({"css": ".count", "regex": "zzz", "type": "bool", "default": False})
    assert extract_field(card, spec, BASE) is False


def test_all_returns_list_and_skips_empty(card):
    assert extract_field(card, field({"css": "li", "all": True}), BASE) == ["red", "green"]


def test_all_with_join(card):
    spec = field({"css": "li", "all": True, "join": "|", "regex": r"\w+"})
    assert extract_field(card, spec, BASE) == "red|green"


def test_all_with_no_matches_is_empty_list(card):
    assert extract_field(card, field({"css": "nope", "all": True}), BASE) == []


def test_html_attr(card):
    assert extract_field(card, field({"css": ".body", "attr": "html"}), BASE) == "<b>Bold</b> text"


def test_missing_node_gives_default(card):
    assert extract_field(card, field({"css": ".nope", "default": "n/a"}), BASE) == "n/a"
    assert extract_field(card, field(".nope"), BASE) is None


def test_missing_attribute_gives_default(card):
    assert extract_field(card, field({"css": "h2", "attr": "title"}), BASE) is None


def test_failed_conversion_gives_default():
    second = parse_html(HTML).select("div.card")[1]
    spec = field({"css": ".price", "type": "price", "default": -1})
    assert extract_field(second, spec, BASE) == -1


def test_extract_items_without_selector_treats_page_as_one_item():
    soup = parse_html(HTML)
    items = extract_items(soup, None, [field("h2", "title")], BASE)
    assert len(items) == 1
    assert items[0][1] == {"title": "First card"}


def test_extract_items_with_selector():
    soup = parse_html(HTML)
    items = extract_items(soup, "div.card", [field("h2", "title")], BASE)
    assert [v["title"] for _, v in items] == ["First card", "Second"]


def test_bytes_honour_meta_charset():
    html = '<html><head><meta charset="utf-8"></head><body><p>£5 café</p></body></html>'
    soup = parse_html(html.encode("utf-8"))
    assert soup.p.get_text() == "£5 café"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("£51.77", 51.77),
        ("$1,299.00", 1299.0),
        ("1.299,00 €", 1299.0),
        ("12,5", 12.5),
        ("1,234", 1234.0),
        ("1.234.567", 1234567.0),
        ("-3.5", -3.5),
        (42, 42.0),
        ("Price: USD 19.99 incl. VAT", 19.99),
    ],
)
def test_parse_price(raw, expected):
    assert parse_price(raw) == pytest.approx(expected)


def test_parse_price_rejects_text():
    with pytest.raises(ValueError, match="no number"):
        parse_price("call us")


@pytest.mark.parametrize(
    ("ftype", "raw", "expected"),
    [
        ("int", "1,024 results", 1024),
        ("float", "3.25", 3.25),
        ("float", "1,000.5", 1000.5),
        ("bool", "yes", True),
        ("bool", "No", False),
        ("bool", "0", False),
        ("text", "plain", "plain"),
    ],
)
def test_types(ftype, raw, expected):
    soup = parse_html(f"<p>{raw}</p>")
    assert extract_field(soup, field({"css": "p", "type": ftype}), BASE) == expected


def test_map_to_number_then_float():
    soup = parse_html("<p>Three</p>")
    spec = field({"css": "p", "map": {"Three": 3}, "type": "float"})
    assert extract_field(soup, spec, BASE) == 3.0


def test_int_without_digits_is_default():
    soup = parse_html("<p>none</p>")
    assert extract_field(soup, field({"css": "p", "type": "int", "default": 0}), BASE) == 0
