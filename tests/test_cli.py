from __future__ import annotations

import csv
import io
import json

import pytest

from scrapekit import __version__
from scrapekit.cli import EXIT_CONFIG, EXIT_INTERRUPTED, EXIT_OK, EXIT_RUN_FAILED, main
from tests.conftest import EXAMPLES, FIXTURES, query


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_run_books_to_csv(offline, tmp_path, capsys):
    out = tmp_path / "books.csv"
    code = main(["run", str(EXAMPLES / "books.yaml"), "-o", str(out), "-q"])
    assert code == EXIT_OK
    rows = list(csv.DictReader(io.StringIO(out.read_text(encoding="utf-8-sig"))))
    assert len(rows) == 5  # dedupe_on: url removes the repeat on page 2
    first = rows[0]
    assert first["title"] == "The Quiet Compiler"
    assert first["price"] == "23.5"
    assert first["rating"] == "4"
    assert first["in_stock"] == "true"
    assert rows[2]["in_stock"] == "false"
    assert first["image"].startswith("https://books.toscrape.com/media/")
    assert "5 items" in capsys.readouterr().err


def test_run_defaults_to_jsonl_on_stdout(offline, capsys):
    code = main(["run", str(EXAMPLES / "quotes.yaml"), "--max-pages", "1", "-q"])
    assert code == EXIT_OK
    lines = capsys.readouterr().out.splitlines()
    first = json.loads(lines[0])
    assert first["text"] == (
        "Ship the small version first; the big version will tell you what it needs."
    )
    assert first["tags"] == ["work", "software"]
    assert first["author_url"] == "https://quotes.toscrape.com/author/Ada-Example"
    assert len(lines) == 3


def test_run_to_sqlite_with_timestamp(offline, tmp_path):
    db = tmp_path / "books.db"
    args = ["run", str(EXAMPLES / "books_detailed.yaml"), "-o", str(db), "--timestamp", "-q"]
    assert main(args) == EXIT_OK
    assert main(args) == EXIT_OK  # second run appends: a price history
    rows = query(db, "SELECT title, upc, stock_count, scraped_at FROM books_detailed")
    assert len(rows) == 10
    assert rows[0][1] == "a1b2c3d4e5f60001"
    assert rows[0][2] == 7
    assert rows[0][3].endswith("+00:00")


def test_run_sqlite_custom_table_and_replace(offline, tmp_path):
    db = tmp_path / "q.db"
    for _ in range(2):
        code = main(
            ["run", str(EXAMPLES / "quotes.yaml"), "-o", str(db), "--table", "q", "--replace", "-q"]
        )
        assert code == EXIT_OK
    assert query(db, "SELECT COUNT(*) FROM q") == [(5,)]


def test_run_url_list(offline, tmp_path):
    out = tmp_path / "details.json"
    assert main(["run", str(EXAMPLES / "books_from_url_list.yaml"), "-o", str(out), "-q"]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert [d["title"] for d in data] == ["The Quiet Compiler", "Night Trains"]
    assert data[1]["price"] == 8.75


def test_run_overrides(offline, tmp_path):
    out = tmp_path / "q.jsonl"
    code = main(
        [
            "run",
            str(EXAMPLES / "quotes.yaml"),
            "-o",
            str(out),
            "--max-items",
            "2",
            "--delay",
            "0",
            "--user-agent",
            "unit-test/1.0",
            "-q",
        ]
    )
    assert code == EXIT_OK
    assert len(out.read_text().splitlines()) == 2
    assert offline.requests[-1].headers["User-Agent"] == "unit-test/1.0"


def test_run_bad_output_extension(offline, tmp_path, capsys):
    code = main(["run", str(EXAMPLES / "quotes.yaml"), "-o", str(tmp_path / "x.xlsx")])
    assert code == EXIT_CONFIG
    assert "cannot tell the format" in capsys.readouterr().err


def test_run_fails_when_nothing_scraped(offline, tmp_path, capsys):
    cfg = tmp_path / "dead.yaml"
    cfg.write_text(
        "start_urls: [https://books.toscrape.com/nope.html]\n"
        "settings: {delay: 0}\n"
        "items: {fields: {t: h1}}\n"
    )
    assert main(["run", str(cfg), "-q"]) == EXIT_RUN_FAILED
    out = tmp_path / "out.csv"
    out.write_text("yesterday")
    capsys.readouterr()
    assert main(["run", str(cfg), "-q", "-o", str(out)]) == EXIT_RUN_FAILED
    assert out.read_text() == "yesterday"
    assert list(tmp_path.glob("*.partial")) == []
    says = capsys.readouterr().err
    assert "HTTP 404" in says
    assert "out.csv is as it was" in says


def test_a_file_that_cannot_be_replaced(offline, tmp_path, capsys):
    out = tmp_path / "books.csv"
    out.mkdir()  # stands in for a file that is open in Excel
    code = main(["run", str(EXAMPLES / "books.yaml"), "-o", str(out), "-q"])
    assert code == EXIT_RUN_FAILED
    assert "books.csv.partial" in capsys.readouterr().err
    assert (tmp_path / "books.csv.partial").stat().st_size > 100


def test_what_came_in_before_ctrl_c_is_kept(offline, tmp_path, capsys, monkeypatch):
    def run(self):
        yield {"title": "one"}
        raise KeyboardInterrupt

    monkeypatch.setattr("scrapekit.cli.Scraper.run", run)
    out = tmp_path / "books.csv"
    code = main(["run", str(EXAMPLES / "books.yaml"), "-o", str(out)])
    assert code == EXIT_INTERRUPTED
    assert "1 items so far are in" in capsys.readouterr().err
    assert not out.exists()
    assert "one" in (tmp_path / "books.csv.partial").read_text(encoding="utf-8")


def test_config_errors_exit_2(tmp_path, capsys):
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("start_urls: [https://x.example]\nitems: {fields: {t: {css: a, type: money}}}\n")
    assert main(["run", str(cfg)]) == EXIT_CONFIG
    assert "unknown type 'money'" in capsys.readouterr().err


def test_check(capsys):
    assert main(["check", str(EXAMPLES / "books_detailed.yaml")]) == EXIT_OK
    out = capsys.readouterr().out
    assert "OK" in out
    assert "title, price, url, upc, description, stock_count" in out
    assert "detail page from url" in out
    assert "robots.txt respected" in out


def test_check_numbered_pagination(capsys):
    assert main(["check", str(EXAMPLES / "quotes_numbered.yaml")]) == EXIT_OK
    assert "template https://quotes.toscrape.com/page/{page}/" in capsys.readouterr().out


def test_preview_fields(offline, capsys):
    code = main(
        [
            "preview",
            "https://books.toscrape.com/catalogue/page-1.html",
            "--items",
            "article.product_pod",
            "--field",
            "title=h3 a@title",
            "--field",
            "link=h3 a@href",
            "--field",
            "price=.price_color",
            "--limit",
            "2",
        ]
    )
    assert code == EXIT_OK
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert len(data) == 2
    assert data[0] == {
        "title": "The Quiet Compiler",
        "link": "https://books.toscrape.com/catalogue/the-quiet-compiler_101/index.html",
        "price": "£23.50",
    }
    assert "3 match(es)" in captured.err


def test_preview_counts_matches_without_fields(capsys):
    url = (FIXTURES / "quotes" / "index.html").as_uri()
    assert main(["preview", url, "--items", "div.quote"]) == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["item_matches"] == 3
    assert data["title"] == "Test Quotes"


def test_preview_bad_field_syntax(capsys):
    assert main(["preview", "file:///x", "--field", "oops"]) == EXIT_CONFIG
    assert "NAME=CSS" in capsys.readouterr().err


def test_preview_fetch_error(offline, capsys):
    code = main(["preview", "https://books.toscrape.com/missing.html", "--user-agent", "t/1"])
    assert code == EXIT_RUN_FAILED
    assert "HTTP 404" in capsys.readouterr().err


def test_new_writes_a_valid_config(tmp_path, capsys):
    assert main(["new", "competitor_prices", "--dir", str(tmp_path)]) == EXIT_OK
    path = tmp_path / "competitor_prices.yaml"
    assert path.exists()
    assert main(["check", str(path)]) == EXIT_OK
    assert main(["new", "competitor_prices", "--dir", str(tmp_path)]) == EXIT_CONFIG
    assert "already exists" in capsys.readouterr().err


def test_new_rejects_bad_name(tmp_path):
    assert main(["new", "bad name", "--dir", str(tmp_path)]) == EXIT_CONFIG


def test_bad_numbers_are_rejected():
    with pytest.raises(SystemExit):
        main(["run", "x.yaml", "--max-pages", "0"])
    with pytest.raises(SystemExit):
        main(["run", "x.yaml", "--delay", "-1"])
