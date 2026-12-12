"""Regressions for exact dashboard values and source-date display."""
import csv
from decimal import Decimal
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from mis_dashboard.dashboard.data import (
    EXCEPTION_COLUMNS, METRICS, format_inr, load_monthly_exceptions, load_summary, month_label,
)


class DashboardDataTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)

    def test_summary_keeps_paise_rank_and_dynamic_months(self):
        metrics = ",".join(f'"{key}":{1 if key == "unreconciled_count" else "1.07"}' for key, _ in METRICS)
        (self.folder / "mis_summary.json").write_text(
            '{"2028-01":{' + metrics + ',"top_5_vendors":'
            '[{"vendor":"First","net_amount":5.09},{"vendor":"Second","net_amount":4.99}]}}',
            encoding="utf-8",
        )
        report = load_summary(self.folder)["2028-01"]
        self.assertEqual(report["revenue"], Decimal("1.07"))
        self.assertEqual([row["vendor"] for row in report["top_5_vendors"]], ["First", "Second"])
        self.assertEqual(month_label("2028-01"), "January 2028")
        self.assertEqual(format_inr(Decimal("-12345678.09")), "−₹1,23,45,678.09")
        self.assertEqual(format_inr(Decimal("0.01")), "₹0.01")

    def write_exceptions(self, rows):
        with (self.folder / "exceptions.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(EXCEPTION_COLUMNS)
            writer.writerows(rows)

    def test_exceptions_stay_with_source_month_and_use_configurable_database(self):
        db_path = self.folder / "database with spaces.sqlite3"
        with sqlite3.connect(db_path) as db:
            db.executescript("""
                CREATE TABLE sap_invoices (document_no, posting_date);
                CREATE TABLE tally_vouchers (voucher_no, voucher_date);
                CREATE TABLE bank_transactions (txn_id, txn_date);
                INSERT INTO sap_invoices VALUES ('same', '2026-10-30');
                INSERT INTO tally_vouchers VALUES ('same', '2026-11-01');
                INSERT INTO bank_transactions VALUES ('same', '2026-09-30');
            """)
        db.close()
        self.write_exceptions([
            ("sap", "same", "needs_review", "Review invoice"),
            ("tally", "same", "amount_mismatch", "Check voucher"),
            ("bank", "same", "unmatched", "Check statement"),
        ])
        groups = load_monthly_exceptions(self.folder, db_path)
        self.assertEqual({month: rows[0]["source"] for month, rows in groups.items()},
                         {"2026-10": "sap", "2026-11": "tally", "2026-09": "bank"})

    def test_missing_database_is_distinct_from_an_empty_report(self):
        self.write_exceptions([])
        self.assertEqual(load_monthly_exceptions(self.folder), {})
        self.write_exceptions([("bank", "unknown", "unmatched", "Check statement")])
        with self.assertRaises(FileNotFoundError):
            load_monthly_exceptions(self.folder)
