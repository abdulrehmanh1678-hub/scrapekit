"""Write records to CSV, JSON, JSON Lines or SQLite, one item at a time."""

from __future__ import annotations

import csv
import json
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
        pass

    def __enter__(self) -> Exporter:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class _StreamExporter(Exporter):
    """Shared plumbing for text formats that write to a file or stdout."""

    def __init__(self, target: str | Path | IO[str], fieldnames: Sequence[str]) -> None:
        super().__init__(fieldnames)
        if isinstance(target, (str, Path)):
            if str(target) == "-":
                self._fh: IO[str] = sys.stdout
                self._owns = False
            else:
                path = Path(target)
                path.parent.mkdir(parents=True, exist_ok=True)
                self._fh = path.open("w", encoding="utf-8", newline="")
                self._owns = True
        else:
            self._fh = target
            self._owns = False

    def close(self) -> None:
        self._fh.flush()
        if self._owns:
            self._fh.close()


class CSVExporter(_StreamExporter):
    """CSV with a header row. Lists are joined with ``; ``, dicts become JSON."""

    def __init__(self, target: str | Path | IO[str], fieldnames: Sequence[str]) -> None:
        super().__init__(target, fieldnames)
        self._writer = csv.DictWriter(self._fh, fieldnames=self.fieldnames, extrasaction="ignore")
        self._writer.writeheader()

    def write(self, item: dict[str, Any]) -> None:
        self._writer.writerow({k: _cell(item.get(k)) for k in self.fieldnames})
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

    def close(self) -> None:
        self._fh.write("\n]\n" if self.count else "[]\n")
        super().close()


class SQLiteExporter(Exporter):
    """Append rows to a SQLite table, creating it (and new columns) as needed.

    Appending makes repeated runs build a history, which is exactly what a
    price tracker or listings monitor needs. Pass ``replace=True`` to start
    the table fresh instead.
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
        self._conn = sqlite3.connect(str(path))
        quoted = _ident(table)
        if replace:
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
        if self.count % 500 == 0:
            self._conn.commit()

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()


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
) -> Exporter:
    """Create the right exporter for ``path``."""
    fmt = fmt or detect_format(path)
    if fmt == "csv":
        return CSVExporter(path, fieldnames)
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
