"""Command-line entry point for ingestion and the future MIS pipeline."""

import argparse
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

from .reconciliation.engine import reconcile, export
from .exceptions.detect import detect
from .reporting.monthly import calculate
from .reporting.output import publish
from .db.connection import transaction
from .config import RunConfig
from .db.connection import connect_database, initialize_database
from .ingestion.importer import ImportSummary, import_dataset
from .ingestion.parsers import IngestionError


def parse_args(argv: Sequence[str] | None = None) -> RunConfig:
    parser = argparse.ArgumentParser(
        prog="run",
        description="Mini MIS Dashboard. Load, reconcile and export monthly financial reports.",
    )
    parser.add_argument("--input", type=Path, required=True, help="folder containing the source files")
    parser.add_argument("--output", type=Path, required=True, help="folder for the database and future exports")
    parser.add_argument("--rules", type=Path, help="compile rules and export one standard row per source record")
    parser.add_argument("--db", type=Path, help="SQLite path (default: MIS database in the output folder)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--reconcile", action="store_true", help="ingest and export reconciliation links")
    modes.add_argument("--ingest-only", action="store_true", help="import and validate data without producing MIS exports")
    args = parser.parse_args(argv)
    return RunConfig(
        input_dir=args.input,
        output_dir=args.output,
        database_path=args.db if args.db is not None else args.output / "mis_dashboard.sqlite3",
        rules_path=args.rules,
        ingest_only=args.ingest_only,
        reconcile=args.reconcile,
    )


def _print_summary(summary: ImportSummary, database_path: Path) -> None:
    print(f"Database: {database_path}")
    print("Source   Read   Inserted   Skipped")
    for source, counts in summary.sources.items():
        print(f"{source:<7}{counts.read:>6}{counts.inserted:>11}{counts.skipped:>10}")
    print(f"Validation failures: {summary.validation_failures}")
    customers, vendors = summary.party_counts["customer"], summary.party_counts["vendor"]
    print(f"Database parties: {customers} customers, {vendors} vendors")
    print(f"Opening balances: {summary.opening_status}")
    bank = summary.bank
    print(f"Bank balance: {bank.checked} rows checked, {bank.discrepancies} discrepancies "
          f"(first-row check: {bank.opening_check})")
    if bank.sample_lines:
        print("Bank statement discrepancy lines (up to 5): " + ", ".join(map(str, bank.sample_lines)))


def main(argv: Sequence[str] | None = None) -> int:
    config = parse_args(argv)
    if config.rules_path and (config.ingest_only or config.reconcile):
        print("--rules requires a complete pipeline run.", file=sys.stderr)
        return 2

    try:
        compiled = None
        if config.rules_path:
            from .rules.compiler import load_rules
            from .rules.executor import export_standard
            compiled = load_rules(config.rules_path, config.output_dir)
        database_path = config.database_path.resolve()
        database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_database(database_path)) as db:
            initialize_database(db)
            summary = import_dataset(db, config.input_dir)
            if config.reconcile:
                rows, evidence = reconcile(db)
                export(config.output_dir, rows, evidence)
                print(f"Exported {len(rows)} links to {config.output_dir / 'matches.csv'}")
            elif not config.ingest_only:
                with transaction(db):
                    rows, evidence = reconcile(db, caller_transaction=True)
                    exceptions = detect(db,evidence)
                    reports = calculate(db)
                    write_bonus = (lambda stage: export_standard(db, stage, compiled)) if compiled else None
                    publish(config.output_dir, rows, evidence, exceptions, reports, write_bonus=write_bonus)
                print(f"Published {len(rows)} links, {len(exceptions)} exceptions and {len(reports)} monthly reports.")
    except IngestionError as exc:
        print(f"Ingestion failed with 1 validation failure. No input records committed: {exc}", file=sys.stderr)
        return 1
    except (sqlite3.Error, OSError, ValueError) as exc:
        print(f"Command failed: {exc}", file=sys.stderr)
        return 1

    _print_summary(summary, database_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
