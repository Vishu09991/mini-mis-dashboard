"""Database integrity checks using invented records and amounts."""

from contextlib import closing
import hashlib
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from mis_dashboard.db.connection import connect_database, initialize_database, transaction


TABLES = {
    "import_batches", "raw_records", "parties", "sap_invoices", "tally_vouchers",
    "bank_transactions", "opening_balances", "reconciliation_groups",
    "invoice_allocations", "bank_allocations", "exceptions",
}


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db = connect_database(":memory:")
        self.addCleanup(self.db.close)
        initialize_database(self.db)

    def scalar(self, sql, parameters=()):
        return self.db.execute(sql, parameters).fetchone()[0]

    def batch(self, source):
        digest = hashlib.sha256(source.encode()).hexdigest()
        self.db.execute(
            "INSERT INTO import_batches (source, file_name, file_sha256) VALUES (?, ?, ?)",
            (source, f"{source}.fixture", digest),
        )
        return self.scalar("SELECT batch_id FROM import_batches WHERE source = ?", (source,))

    def raw(self, source, record_id, record_number):
        batch_id = self.scalar("SELECT batch_id FROM import_batches WHERE source = ?", (source,))
        self.db.execute(
            """
            INSERT INTO raw_records (source, record_id, batch_id, record_number, payload_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (source, record_id, batch_id, record_number, '{"amount":"1,234.56"}'),
        )

    def invoice(self, document_no, record_number):
        self.raw("sap", document_no, record_number)
        self.db.execute(
            """
            INSERT INTO sap_invoices
                (document_no, invoice_type, posting_date, net_paise, gst_paise, gross_paise)
            VALUES (?, 'sale', '2026-06-28', 100000, 18000, 118000)
            """,
            (document_no,),
        )

    def voucher(self, voucher_no, record_number):
        self.raw("tally", voucher_no, record_number)
        self.db.execute(
            """
            INSERT INTO tally_vouchers
                (voucher_no, voucher_type, voucher_date, party_ledger, narration, debit_paise)
            VALUES (?, 'journal', '2026-07-02', 'Test ledger', 'Synthetic collection', 200000)
            """,
            (voucher_no,),
        )

    def bank(self, txn_id, record_number):
        self.raw("bank", txn_id, record_number)
        self.db.execute(
            """
            INSERT INTO bank_transactions
                (txn_id, txn_date, description, credit_paise, balance_paise)
            VALUES (?, '2026-07-03', 'Synthetic credit', 1000, ?)
            """,
            (txn_id, 1000 * record_number),
        )

    def group(self, group_id):
        self.db.execute("INSERT INTO reconciliation_groups (group_id) VALUES (?)", (group_id,))

    def invoice_link(self, invoice, voucher, group="g", match_type="exact", cash=500, tds=10):
        self.db.execute(
            """
            INSERT INTO invoice_allocations
                (document_no, voucher_no, group_id, match_type, confidence, reason, cash_paise, tds_paise)
            VALUES (?, ?, ?, ?, 0.9, 'Synthetic allocation evidence', ?, ?)
            """,
            (invoice, voucher, group, match_type, cash, tds),
        )

    def bank_link(self, voucher, bank, group="g", match_type="exact", amount=500):
        self.db.execute(
            """
            INSERT INTO bank_allocations
                (voucher_no, txn_id, group_id, match_type, confidence, reason, allocated_paise)
            VALUES (?, ?, ?, ?, 0.9, 'Synthetic allocation evidence', ?)
            """,
            (voucher, bank, group, match_type, amount),
        )

    def linked_records(self):
        for source in ("sap", "tally", "bank"):
            self.batch(source)
        self.invoice("0001", 1)
        self.voucher("V1", 1)
        self.bank("B1", 1)
        self.group("g")

    def test_creates_schema(self):
        tables = self.db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        self.assertEqual({row[0] for row in tables}, TABLES)
        self.assertEqual(self.scalar("PRAGMA user_version"), 1)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_repeated_initialization_preserves_existing_rows(self):
        self.linked_records()
        self.invoice_link("0001", "V1")
        initialize_database(self.db)
        initialize_database(self.db)
        self.assertEqual(self.scalar("SELECT count(*) FROM invoice_allocations"), 1)
        self.assertEqual(self.scalar("SELECT record_id FROM raw_records WHERE source = 'sap'"), "0001")

    def test_primary_keys_and_import_batch_hashes_are_unique(self):
        self.batch("sap")
        self.invoice("0001", 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.raw("sap", "0001", 2)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                """
                INSERT INTO sap_invoices
                    (document_no, invoice_type, posting_date, net_paise, gst_paise, gross_paise)
                SELECT document_no, invoice_type, posting_date, net_paise, gst_paise, gross_paise
                FROM sap_invoices
                """
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.batch("sap")

    def test_source_ids_can_repeat_in_different_sources(self):
        self.batch("sap")
        self.batch("tally")
        self.invoice("0001", 1)
        self.voucher("0001", 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM raw_records WHERE record_id = '0001'"), 2)

    def test_foreign_keys_on_each_file_connection(self):
        with TemporaryDirectory() as folder:
            path = f"{folder}/fixture.sqlite3"
            with closing(connect_database(path)) as first, closing(connect_database(path)) as second:
                self.assertEqual(first.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(second.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_invalid_foreign_keys_and_wrong_raw_source_are_rejected(self):
        self.batch("bank")
        self.bank("B1", 1)
        self.batch("sap")
        self.invoice("0001", 1)
        self.group("g")
        with self.assertRaises(sqlite3.IntegrityError):
            self.invoice_link("0001", "missing")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE sap_invoices SET party_id = ? WHERE document_no = ?", ("missing", "0001"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "UPDATE sap_invoices SET document_no = ? WHERE document_no = ?", ("B1", "0001")
            )
        wrong_batch = self.scalar("SELECT batch_id FROM import_batches WHERE source = 'bank'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                """
                INSERT INTO raw_records (source, record_id, batch_id, record_number, payload_json)
                VALUES ('sap', 'wrong-batch', ?, 2, '{}')
                """,
                (wrong_batch,),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.bank_link("missing", "B1")

    def test_amounts_stay_exact_and_direction_depends_on_source(self):
        self.linked_records()
        exact_paise = 9_007_199_254_740_993
        self.db.execute("UPDATE bank_transactions SET balance_paise = ?", (exact_paise,))
        result = self.db.execute("SELECT balance_paise, typeof(balance_paise) FROM bank_transactions").fetchone()
        self.assertEqual(tuple(result), (exact_paise, "integer"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE bank_transactions SET balance_paise = ?", (0.01,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE sap_invoices SET gross_paise = 1")
        self.assertEqual(self.scalar("SELECT direction FROM tally_vouchers"), "in")
        self.assertEqual(self.scalar("SELECT direction FROM bank_transactions"), "in")
        self.db.execute("UPDATE bank_transactions SET credit_paise = NULL, debit_paise = ?", (100,))
        self.assertEqual(self.scalar("SELECT direction FROM bank_transactions"), "out")
        self.db.execute("UPDATE tally_vouchers SET debit_paise = NULL, credit_paise = ?", (100,))
        self.assertEqual(self.scalar("SELECT direction FROM tally_vouchers"), "out")
        self.assertEqual(self.scalar("SELECT payload_json FROM raw_records WHERE source = 'sap'"),
                         '{"amount":"1,234.56"}')

    def test_dates_are_canonical_and_opening_balance_retains_raw_values(self):
        opening_batch = self.batch("opening")
        self.db.execute(
            """
            INSERT INTO opening_balances
                (as_of, batch_id, tally_balance_paise, bank_balance_paise, payload_json)
            VALUES ('2026-07-01', ?, 123, -7, '{"test":"opening balance"}')
            """,
            (opening_batch,),
        )
        self.assertEqual(self.scalar("SELECT bank_balance_paise FROM opening_balances"), -7)
        for invalid in ("01/07/2026", "2026-02-30", "2026-7-1"):
            with self.subTest(invalid=invalid), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE opening_balances SET as_of = ?", (invalid,))

    def test_many_to_many_invoice_and_bank_allocations(self):
        self.linked_records()
        self.invoice("0002", 2)
        self.voucher("V2", 2)
        self.bank("B2", 2)
        for voucher in ("V1", "V2"):
            for invoice in ("0001", "0002"):
                self.invoice_link(invoice, voucher)
            for bank in ("B1", "B2"):
                self.bank_link(voucher, bank)
        self.assertEqual(self.scalar("SELECT count(*) FROM invoice_allocations"), 4)
        self.assertEqual(self.scalar("SELECT count(*) FROM bank_allocations"), 4)
        self.assertEqual(self.scalar("SELECT sum(tds_paise) FROM invoice_allocations"), 40)

    def test_journal_can_link_to_81_bank_transactions(self):
        self.linked_records()
        with transaction(self.db):
            self.bank_link("V1", "B1")
            for number in range(2, 82):
                txn_id = f"B{number}"
                self.bank(txn_id, number)
                self.bank_link("V1", txn_id)
        self.assertEqual(self.scalar("SELECT count(*) FROM bank_allocations WHERE voucher_no = 'V1'"), 81)

    def test_duplicate_pairs_are_rejected_even_across_groups(self):
        self.linked_records()
        self.group("other")
        self.invoice_link("0001", "V1")
        self.bank_link("V1", "B1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.invoice_link("0001", "V1", group="other")
        with self.assertRaises(sqlite3.IntegrityError):
            self.bank_link("V1", "B1", group="other")

    def test_review_links_cannot_carry_money(self):
        self.linked_records()
        with self.assertRaises(sqlite3.IntegrityError):
            self.invoice_link("0001", "V1", match_type="review")
        with self.assertRaises(sqlite3.IntegrityError):
            self.bank_link("V1", "B1", match_type="review")
        self.invoice_link("0001", "V1", match_type="review", cash=None, tds=None)
        self.bank_link("V1", "B1", match_type="review", amount=None)
        self.assertIsNone(self.scalar("SELECT cash_paise FROM invoice_allocations"))
        self.assertIsNone(self.scalar("SELECT allocated_paise FROM bank_allocations"))
        self.assertEqual(self.scalar("SELECT count(*) FROM confirmed_invoice_allocations"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM confirmed_bank_allocations"), 0)
        self.db.execute("UPDATE invoice_allocations SET match_type = 'exact', cash_paise = 500, tds_paise = 10")
        self.assertEqual(self.scalar("SELECT sum(cash_paise) FROM confirmed_invoice_allocations"), 500)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE bank_allocations SET allocated_paise = 1")

    def test_exception_uniqueness_retains_separate_business_duplicates(self):
        self.batch("tally")
        self.voucher("V1", 1)
        self.voucher("V2", 2)
        sql = "INSERT INTO exceptions (source, record_id, exception_type, note) VALUES (?, ?, ?, ?)"
        self.db.execute(sql, ("tally", "V2", "duplicate", "Later copy of the same payment"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(sql, ("tally", "V2", "needs_review", "Another exception"))
        self.assertEqual(self.scalar("SELECT count(*) FROM tally_vouchers"), 2)
        self.assertEqual(self.scalar("SELECT count(*) FROM exceptions"), 1)

    def test_transaction_rolls_back_prior_writes(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with transaction(self.db):
                self.group("g")
                self.group("g")
        self.assertEqual(self.scalar("SELECT count(*) FROM reconciliation_groups"), 0)
        self.assertFalse(self.db.in_transaction)

    def test_initialize_refuses_to_commit_caller_transaction(self):
        with self.assertRaises(sqlite3.ProgrammingError):
            with transaction(self.db):
                self.group("g")
                initialize_database(self.db)
        self.assertEqual(self.scalar("SELECT count(*) FROM reconciliation_groups"), 0)
