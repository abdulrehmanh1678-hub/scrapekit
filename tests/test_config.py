from __future__ import annotations

import pytest

from scrapekit.config import (
    DEFAULT_USER_AGENT,
    ConfigError,
    Settings,
    load_config,
    parse_config,
)


def minimal(**extra):
    data = {
        "start_urls": ["https://example.com/"],
        "items": {"selector": "div.item", "fields": {"title": "h2"}},
    }
    data.update(extra)
    return data


def test_minimal_config_gets_polite_defaults():
    config = parse_config(minimal())
    assert config.name == "scrape"
    assert config.start_urls == ("https://example.com/",)
    assert config.item_selector == "div.item"
    assert config.settings == Settings()
    assert config.settings.respect_robots is True
    assert config.settings.delay == 1.0
    assert config.settings.user_agent == DEFAULT_USER_AGENT
    assert config.pagination is None
    assert config.follow is None


def test_string_field_is_shorthand_for_css():
    (field,) = parse_config(minimal()).fields
    assert field.name == "title"
    assert field.css == "h2"
    assert field.type == "text"
    assert field.attr is None


def test_full_field_spec():
    data = minimal()
    data["items"]["fields"] = {
        "rating": {
            "css": "p.star",
            "attr": "class",
            "regex": r"star (\w+)",
            "map": {"One": 1, "Two": 2},
            "type": "int",
            "default": 0,
            "required": True,
        }
    }
    (field,) = parse_config(data).fields
    assert field.attr == "class"
    assert field.map == {"One": 1, "Two": 2}
    assert field.type == "int"
    assert field.default == 0
    assert field.required is True


def test_field_names_include_follow_fields_once():
    data = minimal(
        follow={"css": "a", "fields": {"title": "h1", "upc": "td"}},
    )
    assert parse_config(data).field_names == ["title", "upc"]


def test_settings_are_parsed():
    config = parse_config(
        minimal(
            settings={
                "delay": 0,
                "timeout": 5,
                "retries": 0,
                "max_pages": None,
                "max_items": 10,
                "respect_robots": False,
                "headers": {"Accept-Language": "en"},
                "user_agent": "my-bot/1.0",
            }
        )
    )
    s = config.settings
    assert (s.delay, s.timeout, s.retries, s.max_pages, s.max_items) == (0.0, 5.0, 0, None, 10)
    assert s.respect_robots is False
    assert s.headers == {"Accept-Language": "en"}
    assert s.user_agent == "my-bot/1.0"


def test_with_settings_ignores_none():
    config = parse_config(minimal()).with_settings(max_pages=3, delay=None)
    assert config.settings.max_pages == 3
    assert config.settings.delay == 1.0


def test_url_template_can_replace_start_urls():
    data = minimal(pagination={"url_template": "https://example.com/p/{page}", "end": 3})
    del data["start_urls"]
    config = parse_config(data)
    assert config.start_urls == ()
    assert config.pagination.url_template == "https://example.com/p/{page}"
    assert config.pagination.end == 3


def test_start_urls_file(tmp_path):
    (tmp_path / "urls.txt").write_text(
        "# comment\nhttps://a.example/1\n\nhttps://a.example/2\nhttps://a.example/1\n"
    )
    (tmp_path / "job.yaml").write_text(
        "start_urls_file: urls.txt\nitems:\n  fields:\n    title: h1\n"
    )
    config = load_config(tmp_path / "job.yaml")
    assert config.name == "job"
    assert config.start_urls == ("https://a.example/1", "https://a.example/2")
    assert config.item_selector is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"start_urls": []}, "start_urls"),
        ({"start_urls": ["example.com"]}, "must start with http"),
        ({"bogus": 1}, "unknown key(s) bogus"),
        ({"name": "has spaces"}, "name:"),
        ({"items": None}, "items: is required"),
        ({"items": {"fields": {}}}, "define at least one field"),
        ({"items": {"fields": {"x": {"css": "a", "type": "money"}}}}, "unknown type 'money'"),
        ({"items": {"fields": {"x": {"css": "a", "regex": "("}}}}, "invalid pattern"),
        ({"items": {"fields": {"x": {"css": "a", "colour": "red"}}}}, "items.fields.x"),
        ({"items": {"fields": {"bad-name": "a"}}}, "invalid field name"),
        ({"items": {"fields": {"x": {"css": "a", "all": "yes"}}}}, "true or false"),
        ({"settings": {"delay": -1}}, "settings.delay"),
        ({"settings": {"delay": "fast"}}, "must be a number"),
        ({"settings": {"timeout": 0}}, "greater than 0"),
        ({"settings": {"retries": 1.5}}, "whole number"),
        ({"settings": {"max_pages": 0}}, ">= 1"),
        ({"settings": {"speed": 9}}, "settings: unknown key"),
        ({"pagination": {}}, "exactly one of 'next' or 'url_template'"),
        ({"pagination": {"next": "a", "url_template": "x{page}"}}, "exactly one"),
        ({"pagination": {"url_template": "https://x/no-placeholder"}}, "{page}"),
        ({"pagination": {"next": "a", "start": 3, "end": 2}}, "pagination.end"),
        ({"follow": {"fields": {"y": "b"}}}, "exactly one of 'field' or 'css'"),
        ({"follow": {"field": "nope", "fields": {"y": "b"}}}, "not an item field"),
        ({"dedupe_on": "missing"}, "dedupe_on"),
    ],
)
def test_invalid_configs_name_the_problem(change, message):
    with pytest.raises(ConfigError, match=_escape(message)):
        parse_config(minimal(**change))


def test_config_must_be_a_mapping():
    with pytest.raises(ConfigError, match="must be a mapping"):
        parse_config(["not", "a", "mapping"])


def test_load_config_reports_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="cannot read config"):
        load_config(tmp_path / "missing.yaml")


def test_load_config_reports_bad_yaml(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("items: [unclosed\n")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_config(path)


def test_missing_start_urls_file(tmp_path):
    with pytest.raises(ConfigError, match="start_urls_file: cannot read"):
        parse_config(
            {"start_urls_file": "nope.txt", "items": {"fields": {"a": "b"}}}, base_dir=tmp_path
        )


def _escape(text: str) -> str:
    import re

    return re.escape(text)
