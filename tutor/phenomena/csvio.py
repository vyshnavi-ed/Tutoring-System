"""CSV import and export for the phenomena bank.

Columns are matched by header text, never by position, so a reordered spreadsheet still imports. Cells may hold line
breaks and commas (they are quoted). Columns the config doesn't know are reported and skipped, not fatal."""
from __future__ import annotations

import csv
import io
from pathlib import Path

from .config import FieldConfig


def parse(text: str, cfg: FieldConfig) -> tuple[list[dict], list[str], list[str]]:
    """Return (rows, unknown_columns, missing_columns). Each row is a dict keyed by field key; an absent or empty
    cell is "" (treated as 'not given')."""
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = [h.strip() for h in next(reader)]
    except StopIteration:
        return [], [], cfg.headers()
    column_key: dict[int, str] = {}
    unknown: list[str] = []
    for i, h in enumerate(header):
        field = cfg.by_header.get(h)
        if field is not None:
            column_key[i] = field["key"]
        elif h:
            unknown.append(h)
    missing = [f["header"] for f in cfg.fields if f["key"] not in column_key.values()]
    rows: list[dict] = []
    for raw in reader:
        if not any(cell.strip() for cell in raw):
            continue  # blank line
        row = {key: "" for key in cfg.by_key}
        for i, key in column_key.items():
            if i < len(raw):
                row[key] = raw[i].strip()
        rows.append(row)
    return rows, unknown, missing


def to_csv(entries: list[dict], cfg: FieldConfig) -> str:
    """Write entries with the same headers as the config, in config order."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(cfg.headers())
    for entry in entries:
        writer.writerow([str(entry.get(f["key"]) or "") for f in cfg.fields])
    return buf.getvalue()


def read_file(path: str | Path) -> str:
    # utf-8-sig: spreadsheets often save a byte-order mark at the start of the file.
    return Path(path).read_text(encoding="utf-8-sig")


def write_file(path: str | Path, text: str) -> None:
    # utf-8-sig so Excel opens Devanagari and Kannada correctly.
    Path(path).write_text(text, encoding="utf-8-sig", newline="")
