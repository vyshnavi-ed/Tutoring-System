"""Command line for the phenomena bank.

    python3 -m tutor.phenomena check   data/phenomena.csv
    python3 -m tutor.phenomena import  data/phenomena.csv --role reviewer
    python3 -m tutor.phenomena export  data/phenomena_export.csv
"""
from __future__ import annotations

import argparse
import os
import sys

from . import checks, csvio
from .bank import ROLES, Bank, BankError
from .config import FieldConfig


def _db_path() -> str:
    return os.environ.get("TUTOR_DB", "tutor.db")


def _print_issues(issues: list[dict], count: int) -> None:
    print(checks.summarise(issues, count))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m tutor.phenomena", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Check a CSV file without saving anything")
    p_check.add_argument("file")

    p_import = sub.add_parser("import", help="Import a CSV file (all or nothing)")
    p_import.add_argument("file")
    p_import.add_argument("--role", default="teacher", choices=ROLES,
                          help="Who is importing. Only a reviewer can set Ready, In pilot or Retired.")
    p_import.add_argument("--db", default=_db_path(), help="SQLite file (default: $TUTOR_DB or ./tutor.db)")

    p_export = sub.add_parser("export", help="Export the bank to a CSV file")
    p_export.add_argument("file")
    p_export.add_argument("--status", action="append", help="Only this status (repeat for several)")
    p_export.add_argument("--db", default=_db_path())

    args = parser.parse_args(argv)
    cfg = FieldConfig.load()

    if args.cmd == "check":
        rows, unknown, missing = csvio.parse(csvio.read_file(args.file), cfg)
        issues = checks.check_entries(rows, cfg, unknown, missing)
        _print_issues(issues, len(rows))
        return 1 if checks.has_errors(issues) else 0

    from ..store import Store  # imported here so `check` needs no database
    bank = Bank(Store(args.db), cfg)

    if args.cmd == "import":
        try:
            result = bank.import_csv(csvio.read_file(args.file), args.role)
        except BankError as err:
            print(f"Import refused: {err}")
            return 1
        _print_issues(result["issues"], result["checked"])
        if not result["ok"]:
            print("Nothing was imported. Fix the errors above and try again.")
            return 1
        print(f"Imported {result['written']} row(s): {len(result['created'])} new, "
              f"{len(result['updated'])} updated, {len(result['needs_review'])} sent to Needs review "
              f"(the tutor keeps their old live version).")
        if result["needs_review"]:
            print("  Needs review: " + ", ".join(result["needs_review"]))
        return 0

    if args.cmd == "export":
        text = bank.export_csv(args.status)
        csvio.write_file(args.file, text)
        count = len(bank.entries()) if not args.status else len(bank.entries_with_status(args.status))
        print(f"Exported {count} entries to {args.file}")
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
