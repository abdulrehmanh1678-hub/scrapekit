"""Declarative scrape configuration: loading, validation and data classes.

A config is a YAML (or dict) document describing *what* to scrape. The
:class:`~scrapekit.scraper.Scraper` decides *how*. Everything is validated up
front so a typo fails in milliseconds instead of halfway through a crawl.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from scrapekit import __version__

DEFAULT_USER_AGENT = f"scrapekit/{__version__} (+https://github.com/abdulrehmanh1678-hub/scrapekit)"

FIELD_TYPES = frozenset({"text", "int", "float", "price", "url", "bool", "html"})

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ConfigError(ValueError):
    """Raised when a scrape config is invalid. The message names the bad key."""


@dataclass(frozen=True)
class FieldSpec:
    """How to pull one value out of an HTML element.

    ``css`` selects a node inside the item (or the whole page when no item
    selector is set). ``attr`` picks an attribute instead of the text; the
    special values ``text`` and ``html`` give the text or inner HTML. Values
    then go through ``regex`` -> ``map`` -> ``type`` conversion, and fall back
    to ``default`` when nothing is found.
    """

    name: str
    css: str | None = None
    attr: str | None = None
    all: bool = False
    join: str | None = None
    regex: str | None = None
    type: str = "text"
    default: Any = None
    map: Mapping[str, Any] | None = None
    required: bool = False


@dataclass(frozen=True)
class Settings:
    """Politeness and runtime settings. The defaults are deliberately gentle."""

    user_agent: str = DEFAULT_USER_AGENT
    delay: float = 1.0
    timeout: float = 20.0
    retries: int = 3
    backoff: float = 1.0
    respect_robots: bool = True
    max_pages: int | None = 50
    max_items: int | None = None
    parser: str = "html.parser"
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Pagination:
    """Either follow a "next" link (``next``) or count pages (``url_template``)."""

    next: str | None = None
    url_template: str | None = None
    start: int = 1
    end: int | None = None
    stop_when_empty: bool = True


@dataclass(frozen=True)
class Follow:
    """Visit a detail page for every item and merge in extra fields.

    The link comes from an item field (``field``) or a CSS selector inside
    the item (``css``, using its ``href``).
    """

    fields: tuple[FieldSpec, ...]
    field: str | None = None
    css: str | None = None


@dataclass(frozen=True)
class Config:
    name: str
    start_urls: tuple[str, ...]
    fields: tuple[FieldSpec, ...]
    item_selector: str | None = None
    settings: Settings = field(default_factory=Settings)
    pagination: Pagination | None = None
    follow: Follow | None = None
    dedupe_on: str | None = None

    @property
    def field_names(self) -> list[str]:
        """Output columns in a stable order: item fields, then detail fields."""
        names = [f.name for f in self.fields]
        if self.follow:
            names += [f.name for f in self.follow.fields if f.name not in names]
        return names

    def with_settings(self, **overrides: Any) -> Config:
        """Return a copy with some settings replaced (``None`` values ignored)."""
        clean = {k: v for k, v in overrides.items() if v is not None}
        return replace(self, settings=replace(self.settings, **clean))


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def load_config(path: str | Path) -> Config:
    """Load and validate a YAML config file."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc.strerror}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    return parse_config(data, base_dir=path.parent, default_name=path.stem)


def parse_config(data: Any, *, base_dir: str | Path = ".", default_name: str = "scrape") -> Config:
    """Validate a config mapping (as loaded from YAML) into a :class:`Config`."""
    root = _mapping(data, "config")
    _no_unknown(
        root,
        {
            "name",
            "start_urls",
            "start_urls_file",
            "settings",
            "items",
            "pagination",
            "follow",
            "dedupe_on",
        },
        "config",
    )

    name = root.get("name", default_name)
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ConfigError("name: must be letters, digits and underscores, starting with a letter")

    start_urls = _start_urls(root, Path(base_dir))
    settings = _settings(root.get("settings", {}))
    pagination = _pagination(root.get("pagination"))
    if not start_urls and not (pagination and pagination.url_template):
        raise ConfigError(
            "start_urls: give at least one URL, a start_urls_file, or pagination.url_template"
        )

    items = _mapping(root.get("items"), "items")
    _no_unknown(items, {"selector", "fields"}, "items")
    selector = items.get("selector")
    if selector is not None and not _nonempty_str(selector):
        raise ConfigError("items.selector: must be a non-empty CSS selector")
    fields = _fields(items.get("fields"), "items.fields")

    follow = _follow(root.get("follow"), {f.name for f in fields})

    dedupe_on = root.get("dedupe_on")
    all_names = {f.name for f in fields} | ({f.name for f in follow.fields} if follow else set())
    if dedupe_on is not None and dedupe_on not in all_names:
        raise ConfigError(f"dedupe_on: {dedupe_on!r} is not a field name")

    return Config(
        name=name,
        start_urls=start_urls,
        fields=fields,
        item_selector=selector,
        settings=settings,
        pagination=pagination,
        follow=follow,
        dedupe_on=dedupe_on,
    )


def parse_field(name: str, spec: Any, where: str) -> FieldSpec:
    """Parse one field. A bare string is shorthand for ``{css: <string>}``."""
    if not NAME_RE.match(name):
        raise ConfigError(f"{where}: invalid field name {name!r}")
    if isinstance(spec, str):
        spec = {"css": spec}
    spec = _mapping(spec, f"{where}.{name}")
    _no_unknown(
        spec,
        {"css", "attr", "all", "join", "regex", "type", "default", "map", "required"},
        f"{where}.{name}",
    )
    loc = f"{where}.{name}"

    css = spec.get("css")
    if css is not None and not _nonempty_str(css):
        raise ConfigError(f"{loc}.css: must be a non-empty CSS selector")

    ftype = spec.get("type", "text")
    if ftype not in FIELD_TYPES:
        raise ConfigError(
            f"{loc}.type: unknown type {ftype!r} (choose from {', '.join(sorted(FIELD_TYPES))})"
        )

    regex = spec.get("regex")
    if regex is not None:
        try:
            re.compile(regex)
        except (re.error, TypeError) as exc:
            raise ConfigError(f"{loc}.regex: invalid pattern: {exc}") from exc

    mapping = spec.get("map")
    if mapping is not None:
        mapping = {str(k): v for k, v in _mapping(mapping, f"{loc}.map").items()}

    join = spec.get("join")
    if join is not None and not isinstance(join, str):
        raise ConfigError(f"{loc}.join: must be a string")

    attr = spec.get("attr")
    if attr is not None and not _nonempty_str(attr):
        raise ConfigError(f"{loc}.attr: must be a non-empty string")

    return FieldSpec(
        name=name,
        css=css,
        attr=attr,
        all=_bool(spec.get("all", False), f"{loc}.all"),
        join=join,
        regex=regex,
        type=ftype,
        default=spec.get("default"),
        map=mapping,
        required=_bool(spec.get("required", False), f"{loc}.required"),
    )


# --------------------------------------------------------------------------
# Section helpers
# --------------------------------------------------------------------------


def _start_urls(root: Mapping[str, Any], base_dir: Path) -> tuple[str, ...]:
    urls: list[str] = []
    raw = root.get("start_urls", [])
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not all(_nonempty_str(u) for u in raw):
        raise ConfigError("start_urls: must be a list of URLs")
    urls.extend(raw)

    url_file = root.get("start_urls_file")
    if url_file is not None:
        if not _nonempty_str(url_file):
            raise ConfigError("start_urls_file: must be a file path")
        path = Path(url_file)
        if not path.is_absolute():
            path = base_dir / path
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise ConfigError(f"start_urls_file: cannot read {path}: {exc.strerror}") from exc
        urls.extend(s for s in (line.strip() for line in lines) if s and not s.startswith("#"))

    for url in urls:
        if not re.match(r"^(https?|file)://", url):
            raise ConfigError(f"start_urls: {url!r} must start with http(s):// or file://")
    return tuple(dict.fromkeys(urls))


def _settings(raw: Any) -> Settings:
    data = _mapping(raw, "settings")
    known = set(Settings.__dataclass_fields__)
    _no_unknown(data, known, "settings")
    out: dict[str, Any] = {}
    for key in ("delay", "timeout", "backoff"):
        if key in data:
            out[key] = _number(data[key], f"settings.{key}", minimum=0)
    if "timeout" in out and out["timeout"] == 0:
        raise ConfigError("settings.timeout: must be greater than 0")
    if "retries" in data:
        out["retries"] = _int(data["retries"], "settings.retries", minimum=0)
    for key in ("max_pages", "max_items"):
        if key in data:
            out[key] = None if data[key] is None else _int(data[key], f"settings.{key}", minimum=1)
    if "respect_robots" in data:
        out["respect_robots"] = _bool(data["respect_robots"], "settings.respect_robots")
    for key in ("user_agent", "parser"):
        if key in data:
            if not _nonempty_str(data[key]):
                raise ConfigError(f"settings.{key}: must be a non-empty string")
            out[key] = data[key]
    if "headers" in data:
        headers = _mapping(data["headers"], "settings.headers")
        out["headers"] = {str(k): str(v) for k, v in headers.items()}
    return Settings(**out)


def _pagination(raw: Any) -> Pagination | None:
    if raw is None:
        return None
    data = _mapping(raw, "pagination")
    _no_unknown(data, {"next", "url_template", "start", "end", "stop_when_empty"}, "pagination")
    nxt = data.get("next")
    template = data.get("url_template")
    if (nxt is None) == (template is None):
        raise ConfigError("pagination: set exactly one of 'next' or 'url_template'")
    if nxt is not None and not _nonempty_str(nxt):
        raise ConfigError("pagination.next: must be a CSS selector")
    if template is not None and (not _nonempty_str(template) or "{page}" not in template):
        raise ConfigError("pagination.url_template: must contain '{page}'")
    start = _int(data.get("start", 1), "pagination.start", minimum=0)
    end = data.get("end")
    if end is not None:
        end = _int(end, "pagination.end", minimum=start)
    return Pagination(
        next=nxt,
        url_template=template,
        start=start,
        end=end,
        stop_when_empty=_bool(data.get("stop_when_empty", True), "pagination.stop_when_empty"),
    )


def _follow(raw: Any, item_fields: set[str]) -> Follow | None:
    if raw is None:
        return None
    data = _mapping(raw, "follow")
    _no_unknown(data, {"field", "css", "fields"}, "follow")
    link_field = data.get("field")
    css = data.get("css")
    if (link_field is None) == (css is None):
        raise ConfigError("follow: set exactly one of 'field' or 'css'")
    if link_field is not None and link_field not in item_fields:
        raise ConfigError(f"follow.field: {link_field!r} is not an item field")
    if css is not None and not _nonempty_str(css):
        raise ConfigError("follow.css: must be a CSS selector")
    return Follow(fields=_fields(data.get("fields"), "follow.fields"), field=link_field, css=css)


def _fields(raw: Any, where: str) -> tuple[FieldSpec, ...]:
    data = _mapping(raw, where)
    if not data:
        raise ConfigError(f"{where}: define at least one field")
    return tuple(parse_field(str(name), spec, where) for name, spec in data.items())


# --------------------------------------------------------------------------
# Primitive validators
# --------------------------------------------------------------------------


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if value is None:
        raise ConfigError(f"{where}: is required")
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: must be a mapping")
    return value


def _no_unknown(data: Mapping[str, Any], known: set[str], where: str) -> None:
    unknown = sorted(set(map(str, data)) - known)
    if unknown:
        raise ConfigError(
            f"{where}: unknown key(s) {', '.join(unknown)} (expected: {', '.join(sorted(known))})"
        )


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: must be true or false")
    return value


def _number(value: Any, where: str, *, minimum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where}: must be a number")
    if value < minimum:
        raise ConfigError(f"{where}: must be >= {minimum}")
    return float(value)


def _int(value: Any, where: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}: must be a whole number")
    if value < minimum:
        raise ConfigError(f"{where}: must be >= {minimum}")
    return value
