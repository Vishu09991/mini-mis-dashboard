"""Synthetic matching and write-integrity cases. No evaluation data is required."""
import csv
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from mis_dashboard.db.connection import connect_database, initialize_database
from mis_dashboard.reconciliation.bank import bank_links, duplicate_screen
from mis_dashboard.reconciliation.engine import check_capacity, group_rows, reconcile
from mis_dashboard.reconciliation.evidence import Link, Policy, refs, similarity, withholding
from mis_dashboard.reconciliation.invoices import invoice_links
from scripts.evaluate_reconciliation import pairs

P = Policy()
MASTER = {"X":"Orchid Industrial LLP"}


def invoice(doc="I1", amount=100000, number=10):
    return dict(document_no=doc, party_id="X", invoice_type="sale", posting_date="2026-06-01",
                due_date="2026-07-01", reference_key=f"INV-{number}", gross_paise=amount, net_paise=amount)


def voucher(vid="V1", amount=100000, narration="INV 10", kind="receipt"):
    return dict(voucher_no=vid, party_ledger="Orchid Industrial", direction="in", movement_paise=amount,
                narration=narration, voucher_type=kind, voucher_date="2026-07-30")


def bank(bid="B1", amount=100000, memo="Orchid Industrial INV-10"):
    return dict(txn_id=bid, direction="in", movement_paise=amount, description=memo, txn_date="2026-08-01")


class EvidenceTests(unittest.TestCase):
    def test_aliases_and_generic_words(self):
        self.assertGreater(similarity("Industrial Orchid Pvt Ltd","ORCHID INDUSTR"), .6)
        self.assertEqual(similarity("North Cement Services","South Cement Services"),0.)

    def test_bounded_references(self):
        self.assertEqual(refs("inv 12, 13 & ZX / 7 / 26-27"),
                         {"INV-12","INV-13","ZX/7/26-27"})
        self.assertNotIn("INV-12",refs("INV-123 INV-12A XINV12"))
        self.assertEqual(refs("UTR000000012"),set())

    def test_exact_and_fuzzy_tds(self):
        for rate in P.rates_per_thousand:
            amount = 100000 - withholding(100000,rate)
            for memo,kind in (("INV-10","exact"),("mistyped INV-109","fuzzy")):
                with self.subTest(rate=rate,memo=memo):
                    edge, = invoice_links([invoice()],[voucher(amount=amount,narration=memo)],MASTER,P)
                    self.assertEqual((edge.kind,edge.cash,edge.tds),(kind,amount,100000-amount))
        self.assertEqual(withholding(5000,10),100)
        self.assertEqual(withholding(4999,10),0)

    def test_ambiguous_parties_are_review(self):
        other = dict(invoice("I2",number=99),party_id="Y")
        v = dict(voucher(narration="collection"),party_ledger="Orchid")
        edges = invoice_links([invoice(),other],[v],dict(MASTER,Y="Orchid Metals"),P)
        self.assertEqual(len(edges),2)
        self.assertTrue(all(e.kind=="review" and e.cash is None for e in edges))

    def test_competing_full_invoice_claims_use_no_money(self):
        vs = [voucher("A"),voucher("B",narration="Receipt INV-10")]
        edges = invoice_links([invoice()],vs,MASTER,P)
        self.assertEqual(len(edges),2)
        self.assertTrue(all(e.kind == "review" and e.cash is None for e in edges))

    def test_partial_completion_and_single_tds(self):
        vs = [voucher("V1",40000,"part INV-10"),voucher("V2",58000,"part INV-10")]
        edges = invoice_links([invoice()],vs,MASTER,P)
        self.assertEqual(sum(e.cash for e in edges),98000)
        self.assertEqual(sum(e.tds for e in edges),2000)

    def test_installment_equal_to_candidate_tax_adjusted_total_keeps_invoice_open(self):
        first = voucher("A",90000,"part INV 10")
        second = voucher("B",10000,"part INV 10")
        self.assertFalse(invoice_links([invoice()],[voucher("A",90000,"part payment")],MASTER,P))
        interim, = invoice_links([invoice()],[first],MASTER,P)
        self.assertEqual((interim.cash,interim.tds),(90000,0))
        edges = invoice_links([invoice()],[first,second],MASTER,P)
        self.assertEqual([(e.right,e.cash,e.tds) for e in edges],[("A",90000,0),("B",10000,0)])

    def test_combined_invoices(self):
        invoices = [invoice("A",40000,10),invoice("B",60000,11)]
        edges = invoice_links(invoices,[voucher(narration="INV 10, 11")],MASTER,P)
        self.assertEqual(sorted(e.cash for e in edges),[40000,60000])

    def test_duplicate_and_legitimate_repeat(self):
        vs = [voucher(),voucher("V2")]
        self.assertEqual(duplicate_screen(vs,[bank()],P),{"V2":"V1"})
        self.assertFalse(duplicate_screen(vs,[bank(),bank("B2")],P))

    def test_cross_month_and_mismatch(self):
        for amount in (100000,100500):
            edge, = bank_links([voucher()],[bank(amount=amount)],P)
            self.assertEqual(edge.cash,100000)
            if amount != 100000:
                self.assertIn("500 paise",edge.reason)

    def test_combined_bank_and_vouchers(self):
        vs = [voucher("A",40000),voucher("B",60000)]
        self.assertEqual(sorted(e.cash for e in bank_links(vs,[bank()],P)),[40000,60000])
        bs = [bank("A",40000),bank("B",60000)]
        self.assertEqual(sorted(e.cash for e in bank_links([voucher()],bs,P)),[40000,60000])

    def test_many_to_many_referenced_cash(self):
        vs = [voucher("A",30000,"INV 10"),voucher("B",70000,"INV 11")]
        bs = [bank("X",50000,"Orchid INV 10, 11"),bank("Y",50000,"Orchid INV 11")]
        edges = bank_links(vs,bs,P)
        self.assertEqual(sorted(e.cash for e in edges),[20000,30000,50000])

    def test_monthly_journal_and_unbooked_charge(self):
        v = dict(voucher(amount=8100,kind="journal"),party_ledger="Bank Charges",direction="out")
        bs = [dict(bank(str(i),100,"RTGS CHGS"),direction="out",txn_date="2026-07-01") for i in range(81)]
        bs.append(dict(bs[0],txn_id="unbooked",movement_paise=321))
        edges = bank_links([v],bs,P)
        self.assertEqual((len(edges),sum(e.cash for e in edges)),(81,8100))
        self.assertNotIn("unbooked",{e.right for e in edges})

    def test_interest_and_unmatched(self):
        v = dict(voucher(kind="journal"),party_ledger="Interest Income")
        b = dict(bank(memo="INT PD"),txn_date="2026-07-12")
        self.assertEqual(len(bank_links([v],[b],P)),1)
        self.assertFalse(bank_links([voucher()],[bank(memo="Random Equipment")],P))

    def test_competing_bank_rows(self):
        edges = bank_links([voucher()],[bank(),bank("B2")],P)
        self.assertEqual([e.kind for e in edges],["review","review"])
        self.assertTrue(all(e.cash is None for e in edges))

    def test_capacity_and_stable_groups(self):
        edge = Link("I","V","exact",1.,"test",95,5)
        check_capacity([edge],{"I":100},{"V":95})
        for limits in ((99,95),(100,94)):
            with self.assertRaises(ValueError):
                check_capacity([edge],{"I":limits[0]},{"V":limits[1]})
        with self.assertRaises(ValueError):
            check_capacity([edge,edge],{"I":200},{"V":200})
        b = Link("V","B","exact",1.,"test",95)
        rows = list(group_rows([edge],[b]))
        self.assertEqual(rows,list(group_rows([edge],[b])))
        self.assertEqual(rows[0][0],rows[1][0])

    def test_rebuild_rollback(self):
        with closing(connect_database(":memory:")) as db:
            initialize_database(db)
            db.execute("INSERT INTO reconciliation_groups VALUES ('previous')")
            db.execute("""CREATE TRIGGER fail_rebuild BEFORE DELETE ON reconciliation_groups
                          BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                reconcile(db)
            self.assertEqual(db.execute("SELECT group_id FROM reconciliation_groups").fetchone()[0],"previous")

    def test_deterministic_transactional_rebuild(self):
        from test_ingestion import IngestionTests
        fixture = IngestionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.load()
        db = fixture.db
        db.execute("""UPDATE tally_vouchers SET party_ledger='Example Client', narration='INV-001',
                      debit_paise=11802 WHERE voucher_no='R1'""")
        first = reconcile(db)
        self.assertTrue(first[0])
        self.assertEqual(first,reconcile(db))
        db.execute("""CREATE TRIGGER abort_new_link BEFORE INSERT ON invoice_allocations
                      BEGIN SELECT RAISE(ABORT,'synthetic write failure'); END""")
        before = list(map(tuple,db.execute("SELECT * FROM invoice_allocations")))
        with self.assertRaises(sqlite3.IntegrityError):
            reconcile(db)
        self.assertEqual(before,list(map(tuple,db.execute("SELECT * FROM invoice_allocations"))))

    def test_july_pair_filter(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"pairs.csv"
            with path.open("w",newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["left_source","left_id","right_source","right_id","match_type"])
                writer.writerows([("sap","i","tally","a","exact"),("bank","b","tally","a","exact"),
                                  ("bank","b","tally","c","exact"),("bank","d","tally","c","review")])
            result = pairs(path,{"tally":{"a":"2026-07-30","c":"2026-08-01"},
                                 "bank":{"b":"2026-08-01","d":"2026-07-30"}},"2026-07")
            self.assertEqual([len(value) for value in result.values()],[1,1])
