"""Synthetic core reporting, reconciliation evidence and publication regressions."""
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO
import csv
import json
from unittest import TestCase, mock

import test_ingestion as samples
from mis_dashboard.cli import main
from mis_dashboard.exceptions.detect import detect, HEADER
from mis_dashboard.reconciliation.bank import bank_links
from mis_dashboard.reconciliation.engine import corroborate_invoices
from mis_dashboard.reconciliation.evidence import Link, Policy
from mis_dashboard.reporting.monthly import calculate
from mis_dashboard.reporting.output import encode, publish
from test_reconciliation import bank, invoice, voucher, MASTER


def copy_row(row, updates):
    result = list(row)
    for index,value in updates.items():
        result[index] = value
    return result


class ReportingTests(TestCase):
    def setUp(self):
        self.fixture = samples.IngestionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db = self.fixture.db
        self.empty = {"duplicate_candidates":{}, "bank_minus_voucher_paise":[]}

    def load(self):
        self.fixture.load()
        self.db.execute("INSERT INTO reconciliation_groups VALUES ('g')")

    def invoice_link(self, doc, vid, cash, tds=0):
        self.db.execute("INSERT INTO invoice_allocations VALUES (?,?,'g','exact',1,'synthetic',?,?)",
                        (doc,vid,cash,tds))

    def bank_link(self, vid, bid, kind="exact", cash=10):
        self.db.execute("INSERT INTO bank_allocations VALUES (?,?,'g',?,1,'synthetic',?)",(vid,bid,kind,cash))

    def test_activity_and_opening_inventory(self):
        self.load()
        result = calculate(self.db)
        self.assertEqual(list(result),["2026-07"])
        july = result["2026-07"]
        self.assertEqual(july["receivables_outstanding"],Decimal("118.02"))
        self.assertEqual(july["payables_outstanding"],Decimal("10.00"))
        self.assertEqual(july["revenue"],0)
        self.assertEqual(july["expenses"],10)
        self.assertEqual(july["closing_bank_balance"],125)
        self.assertEqual(july["unreconciled_count"],2)
        self.assertEqual(july["unreconciled_amount"],Decimal("145.02"))

    def test_partial_tds_and_future_installment(self):
        self.load()
        self.db.execute("UPDATE tally_vouchers SET voucher_date='2026-08-01' WHERE voucher_no='P1'")
        self.invoice_link("0001","R1",11700)
        self.invoice_link("0001","P1",2,100)
        result = calculate(self.db)
        self.assertEqual(result["2026-07"]["receivables_outstanding"],Decimal("118.02"))
        self.assertEqual(result["2026-08"]["receivables_outstanding"],0)
        self.assertEqual(result["2026-08"]["closing_bank_balance"],125)
        self.assertEqual(result["2026-08"]["net_cash_flow"],0)

    def test_future_booking_is_not_a_historical_link(self):
        self.load()
        self.db.execute("UPDATE tally_vouchers SET voucher_date='2026-08-01' WHERE voucher_no='R1'")
        self.bank_link("R1","Z1")
        self.bank_link("P1","A1","review",None)
        result = calculate(self.db)
        self.assertEqual(result["2026-07"]["unreconciled_count"],2)
        self.assertEqual(result["2026-08"]["unreconciled_count"],0)
        exc = {(s,i):k for s,i,k,_ in detect(self.db,self.empty)}
        self.assertNotIn(("bank","Z1"),exc)
        self.assertEqual(exc["bank","A1"],"needs_review")

    def test_combined_payments_and_non_invoice_vouchers(self):
        other = copy_row(samples.SAP,{1:"inv-extra",6:"1",7:"0",8:"1"})
        self.fixture.write_csv("sap_invoices.csv",samples.SAP_HEADER,samples.SAP,other)
        self.load()
        self.invoice_link("0001","R1",11802)
        self.invoice_link("inv-extra","R1",100)
        self.bank_link("P1","A1")
        self.assertEqual(calculate(self.db)["2026-07"]["receivables_outstanding"],0)
        self.assertNotIn(("tally","P1"),[(s,i) for s,i,_,_ in detect(self.db,self.empty)])

    def test_precedence_and_unpaid_invoices(self):
        self.load()
        self.bank_link("R1","Z1","review",None)
        self.bank_link("P1","A1")
        evidence = {"duplicate_candidates":{"R1":"earlier"},
                    "bank_minus_voucher_paise":[("R1","Z1",10),("P1","A1",-20)]}
        exc = {(s,i):k for s,i,k,_ in detect(self.db,evidence)}
        self.assertEqual(exc["tally","R1"],"duplicate")
        self.assertEqual(exc["tally","P1"],"amount_mismatch")
        self.assertEqual(exc["bank","Z1"],"needs_review")
        self.assertNotIn(("bank","A1"),exc)
        self.assertFalse(any(s=="sap" for s,i in exc))

    def test_vendor_sorting_net_gst_future_and_negative_cash(self):
        rows = [copy_row(samples.PURCHASE,{1:f"p{n}",3:f"id{n}",4:f"Vendor {n}",6:"10",7:"2",8:"12"})
                for n in reversed(range(6))]
        rows += [copy_row(rows[0],{1:"repeat"}),copy_row(samples.SAP,{0:"01.08.2026"})]
        self.fixture.write_csv("sap_invoices.csv",samples.SAP_HEADER,*rows)
        self.fixture.write_csv("bank_statement.csv",samples.BANK_HEADER,samples.BANK_B)
        self.load()
        result = calculate(self.db)
        july = result["2026-07"]
        self.assertEqual(july["expenses"],70)
        self.assertEqual(july["net_cash_flow"],Decimal("-15.01"))
        self.assertEqual(july["receivables_outstanding"],0)
        self.assertEqual(result["2026-08"]["revenue"],Decimal("100.01"))
        self.assertEqual([r["vendor"] for r in july["top_5_vendors"]],
                         ["Vendor 5","Vendor 0","Vendor 1","Vendor 2","Vendor 3"])
        self.assertEqual(july["top_5_vendors"][0]["net_amount"],20)

    def test_unmatched_and_clearance_window(self):
        self.load()
        self.db.execute("UPDATE tally_vouchers SET voucher_date='2026-06-01' WHERE voucher_no='P1'")
        exc = {(s,i):k for s,i,k,_ in detect(self.db,self.empty)}
        self.assertEqual(exc["tally","P1"],"unmatched")
        self.assertNotIn(("tally","R1"),exc)
        self.assertEqual(exc["bank","A1"],"unmatched")

    def test_exact_decimal_json_and_cli_repeat(self):
        self.assertEqual(encode(Decimal("90071992547409.93")),"90071992547409.93")
        output = self.fixture.root/"results"
        args = ["--input",str(self.fixture.input),"--output",str(output)]
        names = ("matches.csv","exceptions.csv","mis_summary.json")
        with redirect_stdout(StringIO()):
            self.assertEqual(main(args),0)
            initial = [(output/name).read_bytes() for name in names]
            self.assertEqual(main(args),0)
        self.assertEqual(initial,[(output/name).read_bytes() for name in names])
        with (output/"exceptions.csv").open(newline="") as stream:
            self.assertEqual(tuple(next(csv.reader(stream))),HEADER)
        july = json.loads(initial[2],parse_float=Decimal)["2026-07"]
        self.assertEqual(set(july),set("revenue expenses net_cash_flow closing_bank_balance receivables_outstanding payables_outstanding top_5_vendors unreconciled_count unreconciled_amount".split()))
        self.assertIs(type(july["unreconciled_count"]),int)
        self.assertIs(type(july["expenses"]),Decimal)

    def test_partial_publication_failure_restores_previous_files(self):
        output = self.fixture.root/"results"
        output.mkdir()
        for name in ("matches.csv","exceptions.csv","mis_summary.json"):
            (output/name).write_text("previous")
        import os
        replace = os.replace
        def fail_once(src,dst):
            if dst == output/"mis_summary.json":
                raise OSError("simulated publication failure")
            return replace(src,dst)
        with mock.patch("os.replace",side_effect=fail_once),self.assertRaises(OSError):
            publish(output,[],self.empty,[],{})
        for name in ("matches.csv","exceptions.csv","mis_summary.json"):
            self.assertEqual((output/name).read_text(),"previous")

    def test_statutory_reference_needs_independent_cash_and_direction(self):
        v = dict(voucher(),party_ledger="TDS payable",direction="out",narration="tax remittance")
        b = dict(bank(memo="TAX PMT ITNS 281 CIN12345"),direction="out")
        self.assertEqual(len(bank_links([v],[b],Policy())),1)
        self.assertFalse(bank_links([v],[dict(b,direction="in")],Policy()))
        self.assertFalse(bank_links([v],[dict(b,description="generic payment")],Policy()))

    def test_unique_reference_relationship_and_prior_tax_evidence(self):
        inv = invoice(amount=100000)
        prior = invoice("prior",amount=200000,number=9)
        v = voucher(amount=99950)
        prior_v = voucher("old",199800,narration="INV 9")
        b = dict(bank(amount=99900),txn_date=v["voucher_date"])
        be = [Link("V1","B1","fuzzy",.85,"amount discrepancy",99900)]
        for historical,expected_tax in ((False,0),(True,100)):
            ie = [Link("prior","old","exact",1,"verified",199800,200)] if historical else []
            corroborate_invoices([inv,prior],[v,prior_v],[b],ie,be,MASTER,Policy())
            self.assertEqual((ie[-1].left,ie[-1].cash,ie[-1].tds),("I1",99900,expected_tax))
