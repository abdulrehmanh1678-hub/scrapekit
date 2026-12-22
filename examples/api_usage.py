"""Use scrapekit from Python instead of the CLI.

python examples/api_usage.py
"""

from scrapekit import Scraper, load_config, open_exporter

config = load_config("examples/quotes.yaml").with_settings(max_pages=2)
scraper = Scraper(config)

with open_exporter("quotes.csv", config.field_names) as out:
    for item in scraper.run():
        if "software" in item["tags"]:  # filter or enrich records however you like
            item["text"] = item["text"].upper()
        out.write(item)

print(f"saved {out.count} quotes", scraper.stats.as_dict())
