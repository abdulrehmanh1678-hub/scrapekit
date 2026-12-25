# scrapekit

[![CI](https://github.com/abdulrehmanh1678-hub/scrapekit/actions/workflows/ci.yml/badge.svg)](https://github.com/abdulrehmanh1678-hub/scrapekit/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

**Declarative, polite web scraping.** Describe the data you want in a short YAML
file, run one command, get a clean CSV, JSON or SQLite file.

```yaml
# books.yaml
start_urls: [https://books.toscrape.com/catalogue/page-1.html]

items:
  selector: article.product_pod
  fields:
    title: {css: "h3 a", attr: title}
    price: {css: .price_color, type: price}      # "£51.77" -> 51.77
    url:   {css: "h3 a", attr: href, type: url}  # relative -> absolute

pagination:
  next: li.next a
```

```console
$ scrapekit run books.yaml -o books.csv
scrapekit: 1000 items -> books.csv (pages=50, items=1000, detail_pages=0, dropped=0, duplicates=0, errors=0)
```

No spider classes, no boilerplate: the selectors live in config, so changing
what you collect is a one-line edit, and a non-programmer can read the job.

## Why scrapekit

- **Config, not code.** CSS selectors, attributes, regex, value maps and type
  conversion (`int`, `float`, `price`, `url`, `bool`) all in YAML.
- **Polite by default.** Reads and obeys `robots.txt` (including `Crawl-delay`),
  waits between requests to each host, sends an honest User-Agent, and backs
  off on `429`/`5xx` with `Retry-After` support.
- **Handles the boring parts.** "Next" links or numbered pages, detail-page
  follow-ups, de-duplication, required fields, loop detection, page and item
  limits, proper character encoding (`£` stays `£`).
- **Exports that clients can open.** CSV that Excel shows as it should, JSON, JSON Lines,
  or SQLite. SQLite runs *append*, so a scheduled job builds a history.
- **Validated up front.** A typo in a config fails in milliseconds with a
  message that names the key, before a single request is sent.
- **Tested offline.** 261 tests run against local HTML fixtures; nothing in the
  test suite touches the internet.

## Install

```bash
git clone https://github.com/abdulrehmanh1678-hub/scrapekit.git
cd scrapekit
pip install .            # or: pip install ".[fast]" to add the lxml parser
```

Requires Python 3.10+. Dependencies: `requests`, `beautifulsoup4`, `PyYAML`.

## Quick start

```bash
scrapekit new my_job                 # writes a commented starter config
scrapekit check my_job.yaml          # validate it, no network
scrapekit preview https://quotes.toscrape.com/ \
    --items div.quote --field text=span.text --field author=small.author
scrapekit run my_job.yaml -o out.csv
```

`preview` is the fastest way to build a config: point it at one page and try
selectors until the output looks right, then paste them into YAML.

## Use cases (the jobs people actually pay for)

These are the briefs that show up again and again on freelance boards, and
how scrapekit covers each one.

| Client asks for | How |
| --- | --- |
| "Export every product (name, price, stock) from this catalogue to Excel." | `items` + `pagination.next`, `-o products.csv` |
| "Track competitor prices daily and tell me what changed." | `-o prices.db --timestamp` on a cron job; each run appends rows, so `SELECT` gives you the price history |
| "Here are 500 product URLs, get me the details." | `start_urls_file: urls.txt` with no item selector: every page becomes one row ([example](examples/books_from_url_list.yaml)) |
| "I need the listing *and* the info on each detail page." | `follow:` opens each item's page and merges the extra fields ([example](examples/books_detailed.yaml)) |
| "Collect job / property / event listings into one sheet." | one config per site, same column names, concatenate the CSVs |
| "Feed this into our app." | `-o -` streams JSON Lines to stdout, or use the Python API |

Always check a site's terms of service, and do not collect personal data you
have no lawful reason to process. See [Responsible scraping](#responsible-scraping).

## Config reference

```yaml
name: books                 # used as the default SQLite table name

start_urls:                 # one or more pages to start from
  - https://books.toscrape.com/catalogue/page-1.html
start_urls_file: urls.txt   # optional: one URL per line, '#' comments allowed

settings:                   # all optional; these are the defaults
  user_agent: "scrapekit/0.1.0 (+https://github.com/abdulrehmanh1678-hub/scrapekit)"
  delay: 1.0                # seconds between requests to the same host
  timeout: 20               # seconds per request
  retries: 3                # extra attempts on connection errors, 429 and 5xx
  backoff: 1.0              # wait backoff * 2^attempt (or Retry-After, if longer)
  respect_robots: true
  max_pages: 50             # list pages per run (detail pages don't count); null = no limit
  max_items: null
  parser: html.parser       # or lxml with the [fast] extra
  headers: {}               # extra HTTP headers, e.g. Accept-Language

items:
  selector: article.product_pod   # one match per record; omit = whole page is one record
  fields:
    title: h3 a                    # shorthand for {css: "h3 a"}
    price: {css: .price_color, type: price}
    rating:
      css: p.star-rating
      attr: class                  # attribute instead of text ("text" and "html" are special)
      regex: 'star-rating (\w+)'   # first group (or whole match) is kept
      map: {One: 1, Two: 2, Three: 3, Four: 4, Five: 5}
      type: int
    in_stock: {css: .availability, regex: In stock, type: bool, default: false}
    tags: {css: a.tag, all: true}             # every match, as a list
    tag_line: {css: a.tag, all: true, join: ", "}
    sku: {css: .sku, required: true}          # drop records without it

pagination:                 # pick one style
  next: li.next a           # follow this link until it disappears
  # url_template: https://quotes.toscrape.com/page/{page}/
  # start: 1
  # end: 10                 # optional last page
  # stop_when_empty: true   # stop at the first page with no items

follow:                     # optional detail page per item
  field: url                # take the link from this item field...
  # css: "h3 a"             # ...or from this selector inside the item
  fields:
    upc: "table tr:nth-of-type(1) td"
    description: "#product_description + p"

dedupe_on: url              # skip records whose value was already seen
```

### Value pipeline

For every field: **select** (`css`, or the item itself) → **read** (`attr`, or
whitespace-normalised text) → **`regex`** → **`map`** → **`type`** →
**`default`** if nothing came out. A failed conversion (say, `price` on "Call
us") gives the default instead of crashing the run.

| `type` | Input | Output |
| --- | --- | --- |
| `text` | `"  Hello\n world "` | `"Hello world"` |
| `int` | `"1,024 results"`, `"4.5 stars"`, `"Page 2 of 10"` | `1024`, `4`, `2` |
| `float` | `"3.25"` | `3.25` |
| `price` | `"£1,299.50"`, `"1.299,50 €"`, `"1 299,50 €"`, `"Rp 15.000"`, `"USD 19.99 incl. VAT"` | `1299.5`, `1299.5`, `1299.5`, `15000`, `19.99` |
| `url` | `"../page-2.html"` | absolute URL |
| `bool` | `"yes"`, `"In stock"` / `"no"`, `"0"`, missing | `true` / `false` |
| `html` | element | inner HTML |

A price with one separator and three digits after it is read as thousands, so `"1.299 €"` is
1299. If a site gives prices to a tenth of a cent, use `float`.

## CLI

```text
scrapekit run CONFIG [-o OUT] [-f csv|json|jsonl|sqlite] [--table NAME] [--replace]
                     [--raw-csv] [--timestamp] [--max-pages N] [--max-items N] [--delay S]
                     [--user-agent UA] [-v|-q]
scrapekit check CONFIG
scrapekit preview URL [--items CSS] [--field NAME=CSS[@ATTR]]... [--limit N]
scrapekit new NAME [--dir DIR]
```

- The output format follows the extension: `.csv`, `.json`, `.jsonl`/`.ndjson`,
  `.db`/`.sqlite`. `-o -` (the default) prints JSON Lines.
- A CSV file is made to be opened in Excel. It starts with a byte order mark, or Excel would show
  `Â£` for `£`. Text that Excel would run as a formula, such as `=HYPERLINK(...)`, gets a `'` in
  front, since anybody can put that on a page. `--raw-csv` writes the plain text instead, for
  another program to read.
- A file is written as `out.csv.partial` and takes the place of `out.csv` when the run is over. A run
  that fails leaves yesterday's file as it was, and one that you stop keeps what it had so far in
  the partial file.
- SQLite appends to the table and adds new columns when your config grows.
  `--replace` starts the table fresh, once the new rows are complete.
- `--timestamp` adds a `scraped_at` column (UTC, ISO 8601).
- `file://` URLs work everywhere, so you can develop selectors against a saved page.
- Exit codes: `0` success, `1` nothing could be scraped, `2` bad config or arguments.

## Python API

```python
from scrapekit import Scraper, load_config, open_exporter

config = load_config("examples/quotes.yaml").with_settings(max_pages=2)
scraper = Scraper(config)

with open_exporter("quotes.csv", config.field_names) as out:
    for item in scraper.run():  # a generator: items arrive as pages are parsed
        item["text"] = item["text"].strip()
        out.write(item)

print(scraper.stats.as_dict())  # pages, items, detail_pages, dropped, duplicates, errors
```

Build configs in code with `parse_config({...})`, or pass your own
`Fetcher(settings, session=...)` to reuse a session with cookies or a proxy.

## Examples

All examples target [books.toscrape.com](https://books.toscrape.com) and
[quotes.toscrape.com](https://quotes.toscrape.com), public sandboxes made for
practising scraping.

| File | Shows |
| --- | --- |
| [`books.yaml`](examples/books.yaml) | full catalogue, price/rating/stock parsing, dedupe |
| [`books_detailed.yaml`](examples/books_detailed.yaml) | following each book to its detail page |
| [`books_from_url_list.yaml`](examples/books_from_url_list.yaml) | scraping a list of URLs from a file |
| [`quotes.yaml`](examples/quotes.yaml) | lists of tags, regex clean-up, "Next" links |
| [`quotes_numbered.yaml`](examples/quotes_numbered.yaml) | numbered pages with `url_template` |
| [`api_usage.py`](examples/api_usage.py) | using scrapekit as a library |

## Responsible scraping

scrapekit is built to be a good guest:

- `robots.txt` is obeyed by default, by the rules of RFC 9309: `*` and `$` in paths, the longest
  rule wins, and `Crawl-delay` may have a fraction. Every step of a redirect counts as an address
  of its own. If it can't be read because of a network
  error or a server error, the site is treated as off-limits rather than fair game.
- One request at a time per host, with at least `delay` seconds between them
  (or the site's `Crawl-delay`, if longer).
- Retries back off exponentially and respect `Retry-After`. A site that asks for more than two
  minutes isn't asked again before they are over.
- The default User-Agent says what the tool is and links here. Put your own
  contact details in `user_agent` for long-running jobs.

You are still responsible for how you use it: read the site's terms, keep
request rates low, avoid personal data unless you have a lawful basis for it,
and prefer an official API when one exists. `respect_robots: false` exists for
sites you own or have permission to crawl.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest --cov            # 261 tests, all offline
ruff check . && ruff format --check .
```

The tests use a `requests` transport adapter (`tests/conftest.py`) that serves
the practice-site URLs from `tests/fixtures/`, so the real example configs run
unchanged without a network. One test also spins up a local HTTP server to
check the full round trip.

### Project layout

```text
src/scrapekit/
  config.py     YAML loading and validation
  fetcher.py    rate limiting, redirects, retries, file:// support
  robots.py     what robots.txt allows
  extract.py    CSS selection and the value pipeline
  scraper.py    pagination, detail pages, dedupe, stats
  exporters.py  CSV / JSON / JSON Lines / SQLite writers
  cli.py        the scrapekit command
```

## Limitations

- Pages are fetched as served: content that only appears after JavaScript runs
  needs a browser tool (Playwright, Selenium) or the site's underlying JSON API.
- Requests are sequential by design. That is slower than a concurrent crawler,
  and much kinder to the sites you scrape.

## License

[MIT](LICENSE)
