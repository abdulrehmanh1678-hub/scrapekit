# Changelog

## 0.1.0 (2026-12-22)

First release.

- YAML configs with CSS selectors, attributes, regex, value maps and typed
  fields (`text`, `int`, `float`, `price`, `url`, `bool`, `html`).
- Pagination by "next" link or numbered URL template; detail-page follow-ups.
- robots.txt (with Crawl-delay), per-host rate limiting, retries with
  exponential backoff and Retry-After.
- CSV, JSON, JSON Lines and SQLite (append, auto-adds columns) exporters.
- `scrapekit run | check | preview | new` CLI and a small Python API.
