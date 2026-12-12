"""Read financial exports and resolve exception dates without modifying the database."""
import csv
from datetime import date
from decimal import Decimal
from pathlib import Path
import json
import sqlite3
from contextlib import closing


METRICS = (
    ("revenue", "Revenue"),
    ("expenses", "Expenses"),
    ("net_cash_flow", "Net cash flow"),
    ("closing_bank_balance", "Closing bank balance"),
    ("receivables_outstanding", "Receivables outstanding"),
    ("payables_outstanding", "Payables outstanding"),
    ("unreconciled_count", "Unreconciled count"),
    ("unreconciled_amount", "Unreconciled amount"),
)

EXCEPTION_COLUMNS = ("source", "record_id", "exception_type", "note")
EXCEPTION_QUERIES = {
    "sap": "SELECT document_no, posting_date FROM sap_invoices",
    "tally": "SELECT voucher_no, voucher_date FROM tally_vouchers",
    "bank": "SELECT txn_id, txn_date FROM bank_transactions",
}


def month_label(month: str) -> str:
    return date.fromisoformat(month + "-01").strftime("%B %Y")


def format_inr(amount: int | Decimal) -> str:
    whole, cents = format(abs(amount), ".2f").split(".")
    groups = [whole[-3:]]
    prefix = whole[:-3]
    while prefix:
        groups.append(prefix[-2:])
        prefix = prefix[:-2]
    sign = "−" if amount < 0 else ""
    return f"{sign}₹{','.join(reversed(groups))}.{cents}"


def load_summary(folder: Path) -> dict:
    with (folder / "mis_summary.json").open(encoding="utf-8-sig") as stream:
        data = json.load(stream, parse_float=Decimal)
    if not isinstance(data, dict):
        raise ValueError("Expected a month-keyed report")
    for month, result in data.items():
        if len(month) != 7:
            raise ValueError("Expected YYYY-MM month keys")
        month_label(month)
        if not isinstance(result, dict):
            raise ValueError("Expected a report for every month")
        for key, _ in METRICS:
            value = result.get(key)
            if key == "unreconciled_count":
                if type(value) is not int or value < 0:
                    raise ValueError("Invalid unreconciled count")
            elif not _is_amount(value):
                raise ValueError(f"Invalid amount in {key}")
        vendors = result.get("top_5_vendors")
        if not isinstance(vendors, list) or len(vendors) > 5:
            raise ValueError("Invalid vendor list")
        for vendor in vendors:
            if (not isinstance(vendor, dict) or not isinstance(vendor.get("vendor"), str)
                    or not _is_amount(vendor.get("net_amount"))):
                raise ValueError("Invalid vendor entry")
    return data


def _is_amount(value):
    return type(value) is int or isinstance(value, Decimal) and value.is_finite()


def load_monthly_exceptions(folder: Path, database: Path | None = None) -> dict:
    with (folder / "exceptions.csv").open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != EXCEPTION_COLUMNS:
            raise ValueError("Unexpected exceptions.csv columns")
        rows = list(reader)
    if not rows:
        return {}
    if any(
        set(row) != set(EXCEPTION_COLUMNS)
        or row["source"] not in EXCEPTION_QUERIES
        or any(not isinstance(value, str) for value in row.values())
        for row in rows
    ):
        raise ValueError("Invalid exception record")

    database = database if database is not None else folder / "mis_dashboard.sqlite3"
    if not database.is_file():
        raise FileNotFoundError("The reporting SQLite database is required to date exceptions")
    sources = {row["source"] for row in rows}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        dates = {source: dict(db.execute(EXCEPTION_QUERIES[source])) for source in sources}

    groups = {}
    for row in rows:
        when = dates[row["source"]].get(row["record_id"])
        if when is None:
            raise ValueError("An exception has no matching source record in the database")
        month = date.fromisoformat(when).isoformat()[:7]
        groups.setdefault(month, []).append(row)
    return groups
