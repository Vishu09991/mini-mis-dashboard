"""Load an input folder as one atomic SQLite import."""

import csv
from dataclasses import dataclass, field
import hashlib
from io import StringIO
import json
from pathlib import Path
import sqlite3
from typing import Iterator

from ..db.connection import transaction
from .parsers import IngestionError, SourceRow
from .validators import (
    BANK_COLUMNS, SAP_COLUMNS, TALLY_COLUMNS, OpeningBalance, Party, decode_opening,
    validate_bank, validate_opening, validate_sap, validate_tally,
)


@dataclass(frozen=True, slots=True)
class Source:
    name: str
    file_name: str
    id_field: str
    columns: tuple[str, ...]
    insert_sql: str


SOURCES = (
    Source("sap", "sap_invoices.csv", "Document No", SAP_COLUMNS, """
        INSERT INTO sap_invoices
            (document_no, party_id, invoice_type, posting_date, due_date, reference_key, net_paise, gst_paise, gross_paise)
        VALUES
            (:document_no, :party_id, :invoice_type, :posting_date, :due_date, :reference_key, :net_paise,
             :gst_paise, :gross_paise)
    """),
    Source("tally", "tally_vouchers.csv", "Voucher No", TALLY_COLUMNS, """
        INSERT INTO tally_vouchers
            (voucher_no, voucher_type, voucher_date, party_ledger, narration, debit_paise, credit_paise)
        VALUES (:voucher_no, :voucher_type, :voucher_date, :party_ledger, :narration, :debit_paise, :credit_paise)
    """),
    Source("bank", "bank_statement.csv", "Txn ID", BANK_COLUMNS, """
        INSERT INTO bank_transactions
            (txn_id, txn_date, value_date, description, reference_key, debit_paise, credit_paise, balance_paise)
        VALUES (:txn_id, :txn_date, :value_date, :description, :reference_key, :debit_paise, :credit_paise,
                :balance_paise)
    """),
)


@dataclass(slots=True)
class SourceCounts:
    read: int = 0
    inserted: int = 0
    skipped: int = 0


@dataclass(slots=True)
class BankAudit:
    checked: int = 0
    discrepancies: int = 0
    opening_check: str = "no transactions"
    sample_lines: list[int] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ImportSummary:
    sources: dict[str, SourceCounts]
    party_counts: dict[str, int]
    opening_status: str
    bank: BankAudit
    validation_failures: int = 0


def _load(path: Path, *, optional: bool = False) -> tuple[str, str] | None:
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        if optional:
            return None
        raise IngestionError(f"{path.name}: required file is missing from {path.parent}") from exc
    except OSError as exc:
        raise IngestionError(f"{path.name}: cannot read input file ({exc.strerror})") from exc
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError as exc:
        raise IngestionError(f"{path.name}: expected UTF-8 input") from exc
    return text, hashlib.sha256(data).hexdigest()


def _csv_rows(source: Source, text: str) -> Iterator[SourceRow]:
    reader = csv.reader(StringIO(text, newline=""), strict=True)
    try:
        header = next(reader)
    except StopIteration as exc:
        raise IngestionError(f"{source.file_name}, line 1: header is missing") from exc
    except csv.Error as exc:
        raise IngestionError(f"{source.file_name}, line 1: malformed CSV header ({exc})") from exc
    if any(not name.strip() for name in header) or len(set(header)) != len(header):
        raise IngestionError(f"{source.file_name}, line 1: blank or duplicate column names")
    missing = [name for name in source.columns if name not in header]
    if missing:
        raise IngestionError(f"{source.file_name}, line 1: missing required columns: {', '.join(missing)}")
    seen: dict[str, int] = {}
    record_number = 0
    while True:
        line_number = reader.line_num + 1
        try:
            values = next(reader)
        except StopIteration:
            return
        except csv.Error as exc:
            raise IngestionError(f"{source.file_name}, line {line_number}: malformed CSV ({exc})") from exc
        if len(values) != len(header):
            raise IngestionError(
                f"{source.file_name}, line {line_number}: expected {len(header)} fields, got {len(values)}"
            )
        record_number += 1
        row = SourceRow(source.file_name, line_number, record_number, dict(zip(header, values)))
        record_id = row.required_text(source.id_field)
        if record_id in seen:
            raise row.invalid(source.id_field, f"duplicate source ID (first seen on line {seen[record_id]})")
        seen[record_id] = line_number
        yield row


def _batch(db: sqlite3.Connection, source: str, name: str, digest: str) -> int:
    db.execute(
        """
        INSERT INTO import_batches (source, file_name, file_sha256) VALUES (?, ?, ?)
        ON CONFLICT (source, file_sha256) DO NOTHING
        """,
        (source, name, digest),
    )
    return db.execute(
        "SELECT batch_id FROM import_batches WHERE source = ? AND file_sha256 = ?", (source, digest)
    ).fetchone()[0]


def _party(db: sqlite3.Connection, party: Party, row: SourceRow) -> None:
    existing = db.execute(
        "SELECT party_type, name FROM parties WHERE party_id = ?", (party.party_id,)
    ).fetchone()
    if existing is None:
        db.execute(
            "INSERT INTO parties (party_id, party_type, name) VALUES (?, ?, ?)",
            (party.party_id, party.party_type, party.name),
        )
    elif tuple(existing) != (party.party_type, party.name):
        raise row.invalid("Customer/Vendor ID", "party type or name conflicts with the existing party")


def _save_row(db: sqlite3.Connection, source: Source, batch_id: int, row: SourceRow,
              normalized: dict, party: Party | None = None) -> bool:
    record_id = row.fields[source.id_field]
    existing = db.execute(
        "SELECT payload_json FROM raw_records WHERE source = ? AND record_id = ?", (source.name, record_id)
    ).fetchone()
    if existing is not None:
        if json.loads(existing[0]) != row.fields:
            raise row.invalid(source.id_field, "contents changed for an existing source ID; import rolled back")
        return False
    if party is not None:
        _party(db, party, row)
    db.execute(
        "INSERT INTO raw_records (source, record_id, batch_id, record_number, payload_json) VALUES (?, ?, ?, ?, ?)",
        (source.name, record_id, batch_id, row.record_number, json.dumps(row.fields, ensure_ascii=False)),
    )
    db.execute(source.insert_sql, normalized)
    return True


def _save_opening(db: sqlite3.Connection, opening: OpeningBalance, digest: str) -> str:
    existing = db.execute(
        "SELECT payload_json FROM opening_balances WHERE as_of = ?", (opening.as_of,)
    ).fetchone()
    if existing is not None:
        if decode_opening(existing[0]) != decode_opening(opening.payload):
            raise IngestionError("opening_balances.json, as_of: contents changed for an existing effective date")
        return "already present"
    batch_id = _batch(db, "opening", "opening_balances.json", digest)
    db.execute(
        """
        INSERT INTO opening_balances (as_of, batch_id, tally_balance_paise, bank_balance_paise, payload_json)
        VALUES (?, ?, ?, ?, ?)
        """,
        (opening.as_of, batch_id, opening.tally_paise, opening.bank_paise, opening.payload),
    )
    return "inserted"


def _check_bank_row(audit: BankAudit, row: SourceRow, normalized: dict, previous: int | None,
                    opening: OpeningBalance | None) -> int:
    if previous is None:
        if opening is None:
            audit.opening_check = "opening file absent"
        elif opening.as_of > normalized["txn_date"]:
            audit.opening_check = "opening date after first transaction"
        else:
            audit.opening_check = "checked"
            previous = opening.bank_paise
    stated = normalized["balance_paise"]
    if previous is not None:
        audit.checked += 1
        signed_movement = (normalized["credit_paise"] or 0) - (normalized["debit_paise"] or 0)
        if previous + signed_movement != stated:
            audit.discrepancies += 1
            if len(audit.sample_lines) < 5:
                audit.sample_lines.append(row.line_number)
    # Assess each transition against the prior stated balance to avoid cascading warnings.
    return stated


def _import_source(db: sqlite3.Connection, directory: Path, source: Source,
                   audit: BankAudit, opening: OpeningBalance | None) -> SourceCounts:
    input_file = _load(directory / source.file_name)
    assert input_file is not None  # Required input.
    text, digest = input_file
    batch_id = _batch(db, source.name, source.file_name, digest)
    counts = SourceCounts()
    previous_bank_balance = None

    for row in _csv_rows(source, text):
        counts.read += 1
        party = None
        if source.name == "sap":
            normalized, party = validate_sap(row)
        elif source.name == "tally":
            normalized = validate_tally(row)
        else:
            normalized = validate_bank(row)
            previous_bank_balance = _check_bank_row(audit, row, normalized, previous_bank_balance, opening)
        if _save_row(db, source, batch_id, row, normalized, party):
            counts.inserted += 1
        else:
            counts.skipped += 1
    return counts


def import_dataset(db: sqlite3.Connection, input_dir: Path) -> ImportSummary:
    """Import into an initialized database. Any hard failure rolls back all data writes."""
    optional_file = _load(input_dir / "opening_balances.json", optional=True)
    opening = validate_opening(optional_file[0]) if optional_file else None
    bank_audit = BankAudit()
    party_counts = {"customer": 0, "vendor": 0}
    with transaction(db):
        opening_status = "not supplied"
        if opening is not None and optional_file is not None:
            opening_status = _save_opening(db, opening, optional_file[1])
        sources = {source.name: _import_source(db, input_dir, source, bank_audit, opening)
                   for source in SOURCES}
        party_counts.update(dict(db.execute("SELECT party_type, count(*) FROM parties GROUP BY party_type")))
    return ImportSummary(sources, party_counts, opening_status, bank_audit)
