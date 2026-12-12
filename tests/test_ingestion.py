"""Synthetic ingestion and CLI tests."""

from contextlib import closing, redirect_stderr, redirect_stdout
import csv
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mis_dashboard.cli import main
from mis_dashboard.db.connection import connect_database, initialize_database
from mis_dashboard.ingestion.importer import import_dataset
from mis_dashboard.ingestion.parsers import IngestionError, parse_date, parse_paise


SAP_HEADER = [
    "Posting Date", "Document No", "Document Type", "Customer/Vendor ID", "Customer/Vendor Name",
    "Reference", "Net Amount", "GST Amount", "Gross Amount", "Due Date",
]
TALLY_HEADER = ["Date", "Voucher Type", "Voucher No", "Party Ledger", "Narration", "Debit", "Credit"]
BANK_HEADER = ["Txn Date", "Value Date", "Description", "Ref / Cheque No", "Debit", "Credit", "Balance", "Txn ID"]
SAP = ["30.06.2026", "0001", "Sales", "000C", "Example Client", " inv - 001 ", "100.01", "18.01",
       "118.02", "15.07.2026"]
PURCHASE = ["12.07.2026", "0002", "Purchase", "000V", "Example Client", "bill / 1", "10", "0", "10", ""]
RECEIPT = ["2-Jul-26", "Receipt", "R1", "  Client Alias ", "Payment, with comma", "1,00,000.01", ""]
PAYMENT = ["2026-07-02", "Payment", "P1", "Vendor Alias", "Purchase", "", "1.50"]
JOURNAL = ["3-Jul-26", "Journal", "J1", "Charges", "Monthly charges", "0.00", "0.75"]
BANK_A = ["02/07/2026", "03/07/2026", "Credit, with comma", " bank / 3 ", "", "130.01", "140.01", "Z1"]
BANK_B = ["02/07/2026", "02/07/2026", "Debit", "", "15.01", "", "125.00", "A1"]
OPENING_JSON = ('{"as_of":"2026-07-01","tally_bank_ledger_opening_balance":"9.99",'
                '"bank_statement_opening_balance":10.00,"note":"Synthetic opening"}')


class ParserTests(unittest.TestCase):
    def test_observed_date_formats(self):
        for source, value, expected in (
            ("sap", "02.03.2026", "2026-03-02"),
            ("tally", "2-jUL-26", "2026-07-02"),
            ("tally", "2026-08-02", "2026-08-02"),
            ("bank", "02/08/2026", "2026-08-02"),
            ("opening", "2024-02-29", "2024-02-29"),
        ):
            with self.subTest(source=source, value=value):
                self.assertEqual(parse_date(value, source), expected)

    def test_rejects_invalid_or_wrong_source_dates(self):
        for source, value in (("sap", "31.06.2026"), ("tally", "29-Feb-26"), ("tally", "2026-02-30"),
                              ("bank", "07/31/2026"), ("bank", "2026-07-01"), ("tally", "01-07-26")):
            with self.subTest(source=source, value=value), self.assertRaises(ValueError):
                parse_date(value, source)

    def test_exact_paise_and_blank_cash_side(self):
        for value, expected in (("16,11,944.26", 161194426), ("1,234,567.89", 123456789),
                                ("0.29", 29), ("1.1", 110), ("90071992547409.93", 9007199254740993)):
            with self.subTest(value=value):
                self.assertEqual(parse_paise(value), expected)
        self.assertEqual(parse_paise("", blank_zero=True), 0)
        self.assertEqual(parse_paise("-1.05", signed=True), -105)
        self.assertEqual(parse_paise("92233720368547758.07"), 2**63 - 1)
        self.assertEqual(parse_paise("-92233720368547758.08", signed=True), -(2**63))

    def test_rejects_invalid_money_without_rounding(self):
        for value in ("", "1,2,345", "10.001", "10.000", "-1", "1e2", "NaN", "Infinity",
                      "92233720368547758.08"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_paise(value)


class IngestionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.input = self.root / "input folder"
        self.input.mkdir()
        self.write_csv("sap_invoices.csv", SAP_HEADER, SAP, PURCHASE)
        self.write_csv("tally_vouchers.csv", TALLY_HEADER, RECEIPT, PAYMENT, JOURNAL)
        self.write_csv("bank_statement.csv", BANK_HEADER, BANK_A, BANK_B)
        (self.input / "opening_balances.json").write_text(OPENING_JSON, encoding="utf-8")
        self.db = connect_database(":memory:")
        self.addCleanup(self.db.close)
        initialize_database(self.db)

    def write_csv(self, file, header, *rows):
        with (self.input / file).open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            writer.writerows(rows)

    def load(self):
        return import_dataset(self.db, self.input)

    def scalar(self, query, parameters=()):
        return self.db.execute(query, parameters).fetchone()[0]

    def test_raw_shapes_identifiers_and_normalized_fields(self):
        receipt = RECEIPT.copy()
        receipt[4] = 'Payment, "quoted"\nsecond line'
        self.write_csv("tally_vouchers.csv", TALLY_HEADER, receipt, PAYMENT, JOURNAL)
        summary = self.load()
        self.assertEqual(summary.party_counts, {"customer": 1, "vendor": 1})
        self.assertEqual(summary.validation_failures, 0)
        row = self.db.execute("SELECT * FROM sap_invoices WHERE document_no = ?", ("0001",)).fetchone()
        self.assertEqual((row["posting_date"], row["due_date"], row["reference_key"], row["gross_paise"]),
                         ("2026-06-30", "2026-07-15", "INV-001", 11802))
        raw = self.scalar("SELECT payload_json FROM raw_records WHERE source='tally' AND record_id='R1'")
        self.assertEqual(json.loads(raw), dict(zip(TALLY_HEADER, receipt)))
        self.assertEqual(self.scalar("SELECT record_number FROM raw_records WHERE record_id='P1'"), 2)
        self.assertEqual(self.scalar("SELECT value_date FROM bank_transactions WHERE txn_id='Z1'"), "2026-07-03")
        self.assertEqual(self.scalar("SELECT reference_key FROM bank_transactions WHERE txn_id='Z1'"), "BANK/3")
        self.assertIsNone(self.scalar("SELECT party_id FROM bank_transactions WHERE txn_id='Z1'"))
        self.assertIsNone(self.scalar("SELECT party_id FROM tally_vouchers WHERE voucher_no='R1'"))

    def test_directions_and_distinct_business_duplicates(self):
        duplicate = RECEIPT.copy()
        duplicate[2] = "R2"
        self.write_csv("tally_vouchers.csv", TALLY_HEADER, RECEIPT, PAYMENT, JOURNAL, duplicate)
        self.load()
        rows = self.db.execute("SELECT voucher_no, direction, movement_paise FROM tally_vouchers ORDER BY voucher_no")
        self.assertEqual([tuple(row) for row in rows],
                         [("J1", "out", 75), ("P1", "out", 150),
                          ("R1", "in", 10000001), ("R2", "in", 10000001)])
        rows = self.db.execute("SELECT txn_id, direction FROM bank_transactions ORDER BY txn_id")
        self.assertEqual([tuple(row) for row in rows], [("A1", "out"), ("Z1", "in")])

    def test_opening_and_same_date_bank_order(self):
        summary = self.load()
        row = self.db.execute("SELECT as_of, tally_balance_paise, bank_balance_paise, payload_json FROM opening_balances")
        self.assertEqual(tuple(row.fetchone()), ("2026-07-01", 999, 1000, OPENING_JSON))
        self.assertEqual(summary.opening_status, "inserted")
        self.assertEqual((summary.bank.checked, summary.bank.discrepancies), (2, 0))
        ids = self.db.execute("SELECT record_id FROM raw_records WHERE source='bank' ORDER BY record_number")
        self.assertEqual([row[0] for row in ids], ["Z1", "A1"])

    def test_missing_optional_opening_still_checks_later_balance(self):
        (self.input / "opening_balances.json").unlink()
        summary = self.load()
        self.assertEqual(summary.opening_status, "not supplied")
        self.assertEqual(summary.bank.opening_check, "opening file absent")
        self.assertEqual((summary.bank.checked, summary.bank.discrepancies), (1, 0))
        self.assertEqual(self.scalar("SELECT count(*) FROM opening_balances"), 0)

    def test_later_opening_date_cannot_anchor_earlier_transactions(self):
        opening = self.input / "opening_balances.json"
        opening.write_text(OPENING_JSON.replace("2026-07-01", "2026-07-03"), encoding="utf-8")
        summary = self.load()
        self.assertEqual(summary.opening_status, "inserted")
        self.assertEqual(summary.bank.opening_check, "opening date after first transaction")
        self.assertEqual((summary.bank.checked, summary.bank.discrepancies), (1, 0))

    def test_bank_discrepancy_is_reported_without_rewriting_balances(self):
        changed = BANK_B.copy()
        changed[-2] = "124.99"
        self.write_csv("bank_statement.csv", BANK_HEADER, BANK_A, changed)
        result = self.load()
        self.assertEqual((result.bank.checked, result.bank.discrepancies, result.bank.sample_lines), (2, 1, [3]))
        self.assertEqual(self.scalar("SELECT balance_paise FROM bank_transactions WHERE txn_id='A1'"), 12499)

    def test_identical_imports_do_not_add_rows_or_batches(self):
        first = self.load()
        second = self.load()
        for source, counts in second.sources.items():
            self.assertEqual(counts.skipped, first.sources[source].inserted)
            self.assertEqual(counts.inserted, 0)
        self.assertEqual(second.opening_status, "already present")
        self.assertEqual(self.scalar("SELECT count(*) FROM raw_records"), 7)
        self.assertEqual(self.scalar("SELECT count(*) FROM import_batches"), 4)

    def test_overlap_appends_new_rows_and_preserves_first_provenance(self):
        self.load()
        prior = self.scalar("SELECT batch_id FROM raw_records WHERE source='bank' AND record_id='Z1'")
        extension = ["02/10/2026", "", "October credit", "", "", "5.00", "130.00", "O1"]
        self.write_csv("bank_statement.csv", BANK_HEADER, BANK_A, BANK_B, extension)
        result = self.load()
        self.assertEqual((result.sources["bank"].inserted, result.sources["bank"].skipped), (1, 2))
        self.assertEqual(result.bank.discrepancies, 0)
        self.assertEqual(self.scalar("SELECT batch_id FROM raw_records WHERE source='bank' AND record_id='Z1'"), prior)
        self.assertEqual(self.scalar("SELECT record_number FROM raw_records WHERE record_id='O1'"), 3)

    def test_changed_record_rolls_back_new_rows_seen_earlier(self):
        self.load()
        appended = SAP.copy()
        appended[1] = "0009"
        appended[0] = "01.10.2026"
        changed = BANK_A.copy()
        changed[2] = "Edited memo"
        self.write_csv("sap_invoices.csv", SAP_HEADER, SAP, PURCHASE, appended)
        self.write_csv("bank_statement.csv", BANK_HEADER, changed, BANK_B)
        with self.assertRaisesRegex(IngestionError, r"bank_statement.csv, line 2, Txn ID: contents changed"):
            self.load()
        self.assertEqual(self.scalar("SELECT count(*) FROM sap_invoices"), 2)
        self.assertEqual(self.scalar("SELECT count(*) FROM import_batches"), 4)

    def test_changed_opening_for_same_date_is_rejected(self):
        self.load()
        (self.input / "opening_balances.json").write_text(OPENING_JSON.replace("10.00", "10.01"), encoding="utf-8")
        with self.assertRaisesRegex(IngestionError, "opening_balances.json, as_of"):
            self.load()
        self.assertEqual(self.scalar("SELECT bank_balance_paise FROM opening_balances"), 1000)

    def test_duplicate_id_within_one_source_rolls_back(self):
        self.write_csv("tally_vouchers.csv", TALLY_HEADER, RECEIPT, RECEIPT)
        with self.assertRaisesRegex(IngestionError, r"tally_vouchers.csv, line 3, Voucher No: duplicate"):
            self.load()
        self.assertEqual(self.scalar("SELECT count(*) FROM raw_records"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM opening_balances"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM parties"), 0)

    def test_rejects_missing_header_and_malformed_csv_rows(self):
        self.write_csv("bank_statement.csv", BANK_HEADER[:-1], BANK_A[:-1])
        with self.assertRaisesRegex(IngestionError, r"line 1: missing required columns: Txn ID"):
            self.load()
        self.write_csv("bank_statement.csv", BANK_HEADER, BANK_A[:-1])
        with self.assertRaisesRegex(IngestionError, r"line 2: expected 8 fields, got 7"):
            self.load()
        self.write_csv("bank_statement.csv", BANK_HEADER)
        with (self.input / "bank_statement.csv").open("a", encoding="utf-8") as stream:
            stream.write('"unterminated\n')
        with self.assertRaisesRegex(IngestionError, r"line 2: malformed CSV"):
            self.load()
        self.assertEqual(self.scalar("SELECT count(*) FROM import_batches"), 0)

    def test_field_errors_for_dates_amounts_and_direction(self):
        invalid = [
            ("bank_statement.csv", BANK_HEADER, BANK_A, 1, "31/06/2026", "Value Date"),
            ("tally_vouchers.csv", TALLY_HEADER, RECEIPT, 5, "100.001", "Debit"),
            ("tally_vouchers.csv", TALLY_HEADER, PAYMENT, 5, "10.00", "Debit/Credit"),
            ("tally_vouchers.csv", TALLY_HEADER, JOURNAL, 6, "", "Debit/Credit"),
            ("tally_vouchers.csv", TALLY_HEADER, PAYMENT, 1, "Receipt", "Debit"),
            ("sap_invoices.csv", SAP_HEADER, SAP, 8, "118.01", "Gross Amount"),
        ]
        for name, header, row, column, bad_value, field in invalid:
            with self.subTest(name=name, field=field, invalid=bad_value):
                modified = row.copy()
                modified[column] = bad_value
                self.write_csv(name, header, modified)
                with self.assertRaisesRegex(IngestionError, f"{name}, line 2, {field}:"):
                    self.load()
                self.write_csv(name, header, row)
        self.assertEqual(self.scalar("SELECT count(*) FROM raw_records"), 0)

    def test_sap_party_type_conflict_rolls_back(self):
        purchase = PURCHASE.copy()
        purchase[3] = SAP[3]
        self.write_csv("sap_invoices.csv", SAP_HEADER, SAP, purchase)
        with self.assertRaisesRegex(IngestionError, r"line 3, Customer/Vendor ID: party type or name conflicts"):
            self.load()

    def test_cli_configurable_paths_and_no_placeholder_exports(self):
        output_folder = self.root / "output folder"
        custom_db = self.root / "custom location" / "test records.sqlite3"
        stdout = StringIO()
        with redirect_stdout(stdout):
            status = main(["--ingest-only", "--input", str(self.input), "--output", str(output_folder),
                           "--db", str(custom_db)])
        self.assertEqual(status, 0)
        self.assertIn(str(custom_db.resolve()), stdout.getvalue())
        self.assertIn("0 discrepancies", stdout.getvalue())
        self.assertFalse(output_folder.exists())
        with closing(connect_database(custom_db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bank_transactions").fetchone()[0], 2)
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["--ingest-only", "--input", str(self.input), "--output", str(output_folder)]), 0)
        self.assertEqual([item.name for item in output_folder.iterdir()], ["mis_dashboard.sqlite3"])

    def test_cli_validation_failure_exits_nonzero(self):
        (self.input / "bank_statement.csv").unlink()
        diagnostics = StringIO()
        with redirect_stderr(diagnostics):
            status = main(["--ingest-only", "--input", str(self.input), "--output", str(self.root / "output")])
        self.assertEqual(status, 1)
        self.assertIn("bank_statement.csv", diagnostics.getvalue())
        self.assertIn("No input records committed", diagnostics.getvalue())
