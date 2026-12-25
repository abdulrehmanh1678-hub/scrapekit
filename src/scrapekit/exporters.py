"""Write records to CSV, JSON, JSON Lines or SQLite, one item at a time."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import IO, Any

FORMATS = ("csv", "json", "jsonl", "sqlite")
_EXTENSIONS = {
    ".csv": "csv",
    ".json": "json",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".db": "sqlite",
    ".sqlite": "sqlite",
    ".sqlite3": "sqlite",
}


class Exporter(ABC):
    """Base class. Use as a context manager so files are always closed."""

    def __init__(self, fieldnames: Sequence[str]) -> None:
        self.fieldnames = list(fieldnames)
        self.count = 0

    @abstractmethod
    def write(self, item: dict[str, Any]) -> None: ...

    def write_all(self, items: Iterable[dict[str, Any]]) -> int:
        for item in items:
            self.write(item)
        return self.count

    def close(self) -> None:  # noqa: B027 - optional hook
        """Finish the output and put it in place."""

    def abandon(self) -> Path | None:
        """Stop after a failure. Returns where the items so far are, if not in the output itself."""
        self.close()
        return None

    def __enter__(self) -> Exporter:
        return self

    def __exit__(self, kind: object, *exc: object) -> None:
        if kind is None:
            self.close()
        else:
            self.abandon()


class _StreamExporter(Exporter):
    """Shared plumbing for text formats that write to a file or stdout.

    A file is written next to its final place as ``name.partial`` and moved there when the run is
    over. So a run that fails half-way leaves the file of the last good run alone, and whoever
    reads the file never meets half of it.
    """

    def __init__(self, target: str | Path | IO[str], fieldnames: Sequence[str]) -> None:
        super().__init__(fieldnames)
        if isinstance(target, (str, Path)):
            if str(target) == "-":
                self._fh: IO[str] = sys.stdout
                self._owns = False
            else:
                self._path = Path(target)
                self._partial = self._path.with_name(self._path.name + ".partial")
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._fh = self._partial.open("w", encoding="utf-8", newline="")
                self._owns = True
        else:
            self._fh = target
            self._owns = False

    def _finish(self) -> None:
        """Write what comes after the last item."""

    def close(self) -> None:
        self._finish()
        self._fh.flush()
        if self._owns:
            self._fh.close()
            self._partial.replace(self._path)

    def abandon(self) -> Path | None:
        self._finish()
        self._fh.flush()
        if not self._owns:
            return None
        self._fh.close()
        if self.count:
            return self._partial
        self._partial.unlink()
        return None


class CSVExporter(_StreamExporter):
    """CSV with a header row. Lists are joined with ``; ``, dicts become JSON.

    It is made to be opened in a spreadsheet. A file starts with a byte order mark, or Excel shows
    ``Â£`` for ``£``. And text that a spreadsheet would run as a formula gets a ``'`` in front,
    because the text comes from somebody else's page. ``raw=True`` leaves both out.
    """

    def __init__(
        self, target: str | Path | IO[str], fieldnames: Sequence[str], *, raw: bool = False
    ) -> None:
        super().__init__(target, fieldnames)
        self.raw = raw
        if self._owns and not raw:
            self._fh.write("\ufeff")
        self._writer = csv.DictWriter(self._fh, fieldnames=self.fieldnames, extrasaction="ignore")
        self._writer.writeheader()

    def write(self, item: dict[str, Any]) -> None:
        cells = {k: _cell(item.get(k)) for k in self.fieldnames}
        if not self.raw:
            cells = {k: f"'{v}" if _is_formula(v) else v for k, v in cells.items()}
        self._writer.writerow(cells)
        self.count += 1


class JSONLinesExporter(_StreamExporter):
    """One JSON object per line. Safe to append to and easy to stream."""

    def write(self, item: dict[str, Any]) -> None:
        self._fh.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
        self.count += 1


class JSONExporter(_StreamExporter):
    """A single JSON array, written incrementally so memory stays flat."""

    def write(self, item: dict[str, Any]) -> None:
        self._fh.write("[\n  " if self.count == 0 else ",\n  ")
        self._fh.write(json.dumps(item, ensure_ascii=False, default=str))
        self.count += 1

    def _finish(self) -> None:
        self._fh.write("\n]\n" if self.count else "[]\n")


class SQLiteExporter(Exporter):
    """Append rows to a SQLite table, creating it (and new columns) as needed.

    Appending makes repeated runs build a history, which is exactly what a
    price tracker or listings monitor needs. Pass ``replace=True`` to start
    the table fresh instead. The old rows are only gone once the run is over.
    """

    def __init__(
        self,
        path: str | Path,
        fieldnames: Sequence[str],
        table: str = "items",
        *,
        replace: bool = False,
    ) -> None:
        super().__init__(fieldnames)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.table = table
        self.replace, self._path = replace, Path(path)
        self._conn = sqlite3.connect(str(path))
        quoted = _ident(table)
        if replace:
            self._conn.execute("BEGIN")  # one transaction from here to close()
            self._conn.execute(f"DROP TABLE IF EXISTS {quoted}")
        cols = ", ".join(f"{_ident(c)}" for c in self.fieldnames)
        self._conn.execute(f"CREATE TABLE IF NOT EXISTS {quoted} ({cols})")
        existing = {row[1] for row in self._conn.execute(f"PRAGMA table_info({quoted})")}
        for col in self.fieldnames:
            if col not in existing:
                self._conn.execute(f"ALTER TABLE {quoted} ADD COLUMN {_ident(col)}")
        placeholders = ", ".join("?" for _ in self.fieldnames)
        self._insert = f"INSERT INTO {quoted} ({cols}) VALUES ({placeholders})"

    def write(self, item: dict[str, Any]) -> None:
        self._conn.execute(self._insert, [_sql_value(item.get(c)) for c in self.fieldnames])
        self.count += 1
        if self.count % 500 == 0 and not self.replace:
            self._conn.commit()

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def abandon(self) -> Path | None:
        if self.replace:
            self._conn.rollback()
        self.close()
        return self._path if self.count and not self.replace else None


def detect_format(path: str | Path) -> str:
    """Guess the export format from a file extension (``-`` means JSON Lines)."""
    if str(path) == "-":
        return "jsonl"
    fmt = _EXTENSIONS.get(Path(path).suffix.lower())
    if fmt is None:
        raise ValueError(
            f"cannot tell the format of {path!s}; use an extension like "
            f"{', '.join(sorted(_EXTENSIONS))} or pass --format"
        )
    return fmt


def open_exporter(
    path: str | Path,
    fieldnames: Sequence[str],
    *,
    fmt: str | None = None,
    table: str = "items",
    replace: bool = False,
    raw_csv: bool = False,
) -> Exporter:
    """Create the right exporter for ``path``."""
    fmt = fmt or detect_format(path)
    if fmt == "csv":
        return CSVExporter(path, fieldnames, raw=raw_csv)
    if fmt == "json":
        return JSONExporter(path, fieldnames)
    if fmt == "jsonl":
        return JSONLinesExporter(path, fieldnames)
    if fmt == "sqlite":
        if str(path) == "-":
            raise ValueError("SQLite output needs a file path, not '-'")
        return SQLiteExporter(path, fieldnames, table=table, replace=replace)
    raise ValueError(f"unknown format {fmt!r} (choose from {', '.join(FORMATS)})")


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return value


# "+92 300 1234567" and "-20%" start with a sign too, and are no formulas. "- Free returns" isn't
# one either, but Excel takes it for one and shows #NAME?.
_FORMULA = re.compile(r"[=@\t\r]|[+-](?![\s\d().,/%-]*$)")


def _is_formula(value: Any) -> bool:
    return isinstance(value, str) and _FORMULA.match(value) is not None


def _sql_value(value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if value is None or isinstance(value, (int, float, str, bytes)):
        return value
    return str(value)


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
