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
        digits = re.sub(r"[^\d\-]", "", str(value))
        if not digits or digits == "-":
            raise ValueError("no digits")
        return int(digits)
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


def parse_price(value: Any) -> float:
    """Parse prices like ``£51.77``, ``$1,299.00``, ``1.299,00 €`` or ``12,5``.

    When both separators appear the last one is the decimal point. A lone
    comma is treated as decimal only when followed by one or two digits.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = re.search(r"-?\d(?:[\d.,]*\d)?", str(value))
    if not match:
        raise ValueError(f"no number in {value!r}")
    text = match.group(0)
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        whole, _, frac = text.rpartition(",")
        if len(frac) in (1, 2) and text.count(",") == 1:
            text = f"{whole}.{frac}"
        else:
            text = text.replace(",", "")
    elif text.count(".") > 1:
        whole, _, frac = text.rpartition(".")
        text = whole.replace(".", "") + ("." + frac if len(frac) != 3 else frac)
    return float(text)
