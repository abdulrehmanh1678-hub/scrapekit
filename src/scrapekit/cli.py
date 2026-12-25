"""Command line interface: ``scrapekit run | check | preview | new``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Iterator, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scrapekit import __version__
from scrapekit.config import NAME_RE, ConfigError, Settings, load_config, parse_field
from scrapekit.exporters import FORMATS, open_exporter
from scrapekit.extract import extract_items, parse_html
from scrapekit.fetcher import Fetcher, FetchError
from scrapekit.scraper import Scraper

log = logging.getLogger("scrapekit")

EXIT_OK, EXIT_RUN_FAILED, EXIT_CONFIG, EXIT_INTERRUPTED = 0, 1, 2, 130

TEMPLATE = """\
# scrapekit config. Run with:  scrapekit run {name}.yaml -o {name}.csv
name: {name}

start_urls:
  - https://quotes.toscrape.com/

settings:
  delay: 1.0            # seconds between requests to the same site
  respect_robots: true  # obey robots.txt (please keep this on)
  max_pages: 10

items:
  selector: div.quote   # one match per record
  fields:
    text: span.text                        # shorthand: CSS selector -> text
    author: small.author
    tags: {{css: a.tag, all: true}}          # every match, as a list
    author_url: {{css: "span a", attr: href, type: url}}

pagination:
  next: li.next a       # follow the "Next" link until it disappears
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scrapekit",
        description="Declarative, polite web scraping from YAML configs.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    run = sub.add_parser("run", help="run a scrape config and export the results")
    run.add_argument("config", type=Path, help="path to a YAML config")
    run.add_argument(
        "-o",
        "--output",
        default="-",
        help="output file (.csv .json .jsonl .db); '-' prints JSON Lines (default)",
    )
    run.add_argument("-f", "--format", choices=FORMATS, help="override the output format")
    run.add_argument("--table", help="SQLite table name (default: the config name)")
    run.add_argument(
        "--replace",
        action="store_true",
        help="SQLite: replace the table instead of appending",
    )
    run.add_argument(
        "--raw-csv",
        action="store_true",
        help="CSV: exactly the scraped text, without what makes it safe to open in Excel",
    )
    run.add_argument(
        "--timestamp",
        action="store_true",
        help="add a scraped_at column (UTC), useful for tracking changes over time",
    )
    run.add_argument("--max-pages", type=_positive_int, help="stop after this many list pages")
    run.add_argument("--max-items", type=_positive_int, help="stop after this many items")
    run.add_argument("--delay", type=_non_negative_float, help="seconds between requests")
    run.add_argument("--user-agent", help="override the User-Agent header")
    _add_verbosity(run)

    check = sub.add_parser("check", help="validate a config without fetching anything")
    check.add_argument("config", type=Path)
    _add_verbosity(check)

    preview = sub.add_parser(
        "preview", help="try selectors against one page and print what they match"
    )
    preview.add_argument("url", help="page URL (http(s):// or file://)")
    preview.add_argument("--items", help="CSS selector for each record")
    preview.add_argument(
        "--field",
        action="append",
        default=[],
        metavar="NAME=CSS[@ATTR]",
        help="field to extract, e.g. title='h3 a@title' (repeatable)",
    )
    preview.add_argument("--limit", type=_positive_int, default=5, help="records to show")
    preview.add_argument("--user-agent", help="override the User-Agent header")
    _add_verbosity(preview)

    new = sub.add_parser("new", help="write a commented starter config")
    new.add_argument("name", help="job name, e.g. 'competitor_prices'")
    new.add_argument("--dir", type=Path, default=Path("."), help="where to write it")
    _add_verbosity(new)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _setup_logging(args.verbose - args.quiet)
    handlers = {"run": cmd_run, "check": cmd_check, "preview": cmd_preview, "new": cmd_new}
    try:
        return handlers[args.command](args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED


# -- commands ----------------------------------------------------------------


def cmd_run(args: argparse.Namespace) -> int:
    config = load_config(args.config).with_settings(
        max_pages=args.max_pages,
        max_items=args.max_items,
        delay=args.delay,
        user_agent=args.user_agent,
    )
    scraper = Scraper(config)
    columns = config.field_names + (["scraped_at"] if args.timestamp else [])
    try:
        exporter = open_exporter(
            args.output,
            columns,
            fmt=args.format,
            table=args.table or config.name,
            replace=args.replace,
            raw_csv=args.raw_csv,
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    records: Iterator[dict[str, Any]] = scraper.run()
    if args.timestamp:
        stamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        records = ({**r, "scraped_at": stamp} for r in records)

    try:
        exporter.write_all(records)
    except BaseException as exc:
        left = exporter.abandon()
        if left:
            print(f"scrapekit: {exporter.count} items so far are in {left}", file=sys.stderr)
        if not isinstance(exc, KeyboardInterrupt):
            raise
        print("interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    stats = scraper.stats
    if stats.items == 0 and stats.errors:
        exporter.abandon()
        for problem in stats.errors[:3]:
            print(f"error: {problem}", file=sys.stderr)
        print(f"scrapekit: nothing scraped, {args.output} is as it was", file=sys.stderr)
        return EXIT_RUN_FAILED
    try:
        exporter.close()
    except OSError as exc:
        # Windows doesn't let anyone replace a file that is open in Excel.
        print(f"error: {exc}", file=sys.stderr)
        print(f"scrapekit: the items are in {args.output}.partial", file=sys.stderr)
        return EXIT_RUN_FAILED
    summary = ", ".join(f"{k}={v}" for k, v in stats.as_dict().items())
    where = "stdout" if args.output == "-" else args.output
    print(f"scrapekit: {exporter.count} items -> {where} ({summary})", file=sys.stderr)
    return EXIT_OK


def cmd_check(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    s = config.settings
    print(f"{args.config}: OK")
    print(f"  name:        {config.name}")
    print(f"  start urls:  {len(config.start_urls)}")
    print(f"  items:       {config.item_selector or '(whole page)'}")
    print(f"  fields:      {', '.join(config.field_names)}")
    if config.pagination:
        p = config.pagination
        how = f"next link '{p.next}'" if p.next else f"template {p.url_template}"
        print(f"  pagination:  {how}")
    if config.follow:
        src = config.follow.field or config.follow.css
        print(f"  follow:      detail page from {src}")
    robots = "respected" if s.respect_robots else "IGNORED"
    print(f"  politeness:  delay {s.delay}s, robots.txt {robots}, max_pages {s.max_pages}")
    return EXIT_OK


def cmd_preview(args: argparse.Namespace) -> int:
    fields = []
    for raw in args.field:
        name, sep, selector = raw.partition("=")
        if not sep or not name or not selector:
            raise ConfigError(f"--field {raw!r}: use NAME=CSS or NAME=CSS@ATTR")
        css, _, attr = selector.rpartition("@") if "@" in selector else (selector, "", "")
        spec: dict[str, Any] = {"css": css.strip()}
        if attr:
            spec["attr"] = attr.strip()
            if attr.strip() in ("href", "src"):
                spec["type"] = "url"
        fields.append(parse_field(name.strip(), spec, "--field"))

    settings = Settings(user_agent=args.user_agent) if args.user_agent else Settings()
    try:
        page = Fetcher(settings).get(args.url)
    except FetchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_RUN_FAILED
    soup = parse_html(page.content, settings.parser, page.encoding)

    if not fields:
        matches = soup.select(args.items) if args.items else []
        title = soup.title.get_text(strip=True) if soup.title else ""
        print(json.dumps({"url": page.url, "title": title, "item_matches": len(matches)}, indent=2))
        return EXIT_OK

    items = extract_items(soup, args.items, fields, page.url)
    print(f"# {len(items)} match(es) on {page.url}", file=sys.stderr)
    print(json.dumps([v for _, v in items[: args.limit]], indent=2, ensure_ascii=False))
    return EXIT_OK


def cmd_new(args: argparse.Namespace) -> int:
    name = args.name
    parse_config_name(name)
    path = args.dir / f"{name}.yaml"
    if path.exists():
        print(f"error: {path} already exists", file=sys.stderr)
        return EXIT_CONFIG
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.format(name=name), encoding="utf-8")
    print(f"wrote {path}. Edit it, then: scrapekit run {path} -o {name}.csv")
    return EXIT_OK


# -- helpers -----------------------------------------------------------------


def parse_config_name(name: str) -> None:
    if not NAME_RE.match(name):
        raise ConfigError("name must be letters, digits and underscores, starting with a letter")


def _add_verbosity(p: argparse.ArgumentParser) -> None:
    p.add_argument("-v", "--verbose", action="count", default=0, help="more logging")
    p.add_argument("-q", "--quiet", action="count", default=0, help="less logging")


def _setup_logging(level: int) -> None:
    levels = {-1: logging.ERROR, 0: logging.WARNING, 1: logging.INFO}
    logging.basicConfig(
        level=levels.get(max(-1, min(level, 2)), logging.DEBUG),
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _non_negative_float(text: str) -> float:
    value = float(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
