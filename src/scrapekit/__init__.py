"""scrapekit: declarative, polite web scraping from YAML configs."""

__version__ = "0.1.0"

from scrapekit.config import Config, ConfigError, FieldSpec, Settings, load_config, parse_config
from scrapekit.exporters import open_exporter
from scrapekit.fetcher import Fetcher, FetchError, Page, RobotsDisallowed
from scrapekit.scraper import RunStats, Scraper

__all__ = [
    "Config",
    "ConfigError",
    "FetchError",
    "Fetcher",
    "FieldSpec",
    "Page",
    "RobotsDisallowed",
    "RunStats",
    "Scraper",
    "Settings",
    "__version__",
    "load_config",
    "open_exporter",
    "parse_config",
]
