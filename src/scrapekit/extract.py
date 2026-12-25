"""Turn HTML into values: CSS selection, regex, mapping and type conversion."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from scrapekit.config import FieldSpec

log = logging.getLogger(__name__)

_WS_RE = re.compile(r"\s+")
_FALSE_WORDS = frozenset({"", "0", "false", "no", "off", "none", "n"})


def parse_html(
    content: bytes | str, parser: str = "html.parser", encoding: str | None = None
) -> BeautifulSoup:
    """Parse a document. Passing bytes lets BeautifulSoup honour <meta charset>."""
    if isinstance(content, bytes):
        return BeautifulSoup(content, parser, from_encoding=encoding)
    return BeautifulSoup(content, parser)


def extract_items(
    soup: BeautifulSoup | Tag,
    item_selector: str | None,
    fields: Iterable[FieldSpec],
    base_url: str,
) -> list[tuple[Tag, dict[str, Any]]]:
    """Extract every item on a page as ``(element, values)`` pairs.

    Without an item selector the whole page is a single item, which is what
    you want when scraping a list of detail-page URLs.
    """
    fields = tuple(fields)
    scopes = soup.select(item_selector) if item_selector else [soup]
    return [(scope, extract_fields(scope, fields, base_url)) for scope in scopes]


def extract_fields(scope: Tag, fields: Iterable[FieldSpec], base_url: str) -> dict[str, Any]:
    return {spec.name: extract_field(scope, spec, base_url) for spec in fields}


def extract_field(scope: Tag, spec: FieldSpec, base_url: str) -> Any:
    """Extract one field from ``scope`` according to ``spec``."""
    if spec.css:
        nodes = scope.select(spec.css) if spec.all else [scope.select_one(spec.css)]
    else:
        nodes = [scope]

    values = []
    for node in nodes:
        if node is None:
            continue
        value = convert(node_value(node, spec.attr), spec, base_url)
        if value is None or (spec.all and value == ""):
            continue  # lists never carry blanks
        values.append(value)

    if spec.all:
        if spec.join is not None:
            return spec.join.join(str(v) for v in values) if values else spec.default
        return values if values else (spec.default if spec.default is not None else [])
    return values[0] if values else spec.default


def node_value(node: Tag, attr: str | None) -> str | None:
    """Raw string from a node: its text, inner HTML, or an attribute."""
    if attr is None or attr == "text":
        return clean_text(node.get_text(" "))
    if attr == "html":
        return node.decode_contents().strip()
    value = node.get(attr)
    if value is None:
        return None
    if isinstance(value, list):  # multi-valued attributes such as class
        return " ".join(value)
    return str(value).strip()


def clean_text(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def convert(raw: str | None, spec: FieldSpec, base_url: str = "") -> Any:
    """Apply regex -> map -> type to a raw string. Returns ``None`` on no match."""
    if raw is None:
        return None
    value: Any = raw
    if spec.regex:
        match = re.search(spec.regex, value)
        if not match:
            return None
        value = match.group(1) if match.re.groups else match.group(0)
        if value is None:
            return None
    if spec.map is not None:
        value = spec.map.get(str(value), value)
    try:
        return _to_type(value, spec.type, base_url)
    except (TypeError, ValueError):
        log.debug("field %s: cannot convert %r to %s", spec.name, value, spec.type)
        return None


def _to_type(value: Any, ftype: str, base_url: str) -> Any:
    if ftype in ("text", "html"):
        return value if isinstance(value, (int, float, bool)) else str(value)
    if ftype == "int":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return int(value)
        return int(_first_number(str(value)).partition(".")[0])
    if ftype == "float":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        return float(str(value).replace(",", "").strip())
    if ftype == "price":
        return parse_price(value)
    if ftype == "url":
        value = str(value).strip()
        return urljoin(base_url, value) if value else None
    if ftype == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() not in _FALSE_WORDS
    raise ValueError(f"unknown type {ftype}")  # pragma: no cover - validated earlier


# What some countries put between thousands: "1 299,50 €", "1'299.00 CHF".
_GAPS = " \u00a0\u2009\u202f'\u2019"
_NUMBER = re.compile(
    rf"\d{{1,3}}(?:[{_GAPS}]\d{{3}})+(?!\d)(?:[.,]\d{{1,2}}(?!\d))?"  # with gaps
    r"|\d(?:[\d.,]*\d)?"  # without
)


def parse_price(value: Any) -> float:
    """Parse prices like ``£51.77``, ``$1,299.00``, ``1.299,00 €``, ``1 299,50 €`` or ``12,5``.

    When both separators appear the last one is the decimal point. A lone one is too, unless three
    digits follow it: ``1,299`` and ``1.299`` are both one thousand two hundred and ninety-nine,
    since shops write that far more often than a price to a tenth of a cent. ``0.125`` stays below
    one.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(_first_number(str(value)))


def _first_number(text: str) -> str:
    """The first number in ``text``, with a point for decimals and nothing between thousands."""
    match = _NUMBER.search(text)
    if not match:
        raise ValueError(f"no number in {text!r}")
    before = text[: match.start()]
    sign = "-" if re.search(r"(?<!\w)[-\u2212]$", before) else ""
    number = re.sub(f"[{_GAPS}]", "", match[0])
    marks = re.findall(r"[.,]", number)
    if not marks:
        return sign + number
    whole, last, end = number.rpartition(marks[-1])
    if len(set(marks)) == 2:
        thousands = marks.count(last) > 1
    else:
        thousands = (len(end) == 3 and whole != "0") or (len(marks) > 1 and last == ",")
    digits = re.sub(r"[.,]", "", whole)
    return sign + (digits + end if thousands else f"{digits}.{end}")
