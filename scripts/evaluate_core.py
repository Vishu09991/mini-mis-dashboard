"""Evaluate a monthly key locally, independently of the runtime pipeline."""
import argparse
import csv
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from contextlib import closing

from evaluate_reconciliation import evaluate


def exception_keys(path, dates, month):
    with path.open(newline="",encoding="utf-8-sig") as stream:
        return {(r["source"],r["record_id"],r["exception_type"]) for r in csv.DictReader(stream)
                if dates[r["source"]][r["record_id"]].startswith(month+"-")}


def score(db, output, key, month):
    rec = evaluate(db,output/"matches.csv",key/"matches.csv",month)["overall"]
    dates = {"sap":dict(db.execute("SELECT document_no,posting_date FROM sap_invoices")),
             "bank":dict(db.execute("SELECT txn_id,txn_date FROM bank_transactions")),
             "tally":dict(db.execute("SELECT voucher_no,voucher_date FROM tally_vouchers"))}
    actual = exception_keys(output/"exceptions.csv",dates,month)
    expected = exception_keys(key/"exceptions.csv",dates,month)
    tp,fp,fn = len(actual & expected), len(actual-expected), len(expected-actual)
    precision, recall = tp/max(1,len(actual)), tp/max(1,len(expected))
    f1 = 2*tp/max(1,2*tp+fp+fn)
    print(f"Exceptions TP={tp} FP={fp} FN={fn} precision={precision:.5f} recall={recall:.5f} F1={f1:.5f}")
    def summary(folder):
        return json.loads((folder/"mis_summary.json").read_text(encoding="utf-8-sig"),parse_float=Decimal)[month]
    actual, expected = summary(output), summary(key)
    passed = 0
    for field,target in expected.items():
        value = actual[field]
        if field == "top_5_vendors":
            ok = [v["vendor"] for v in value] == [v["vendor"] for v in target]
            diff = [abs(a["net_amount"]-b["net_amount"]) for a,b in zip(value,target)]
        else:
            diff = abs(value-target)
            ok = diff <= (0 if field=="unreconciled_count" else 1)
        print(f"{field}: expected={target}, calculated={value}, absolute difference={diff}, {'PASS' if ok else 'FAIL'}")
        passed += ok
    mis = 30*passed/len(expected)
    print(f"Reconciliation {rec[-1]:.3f}/40; exceptions {20*f1:.3f}/20; MIS {mis:.3f}/30; combined {rec[-1]+20*f1+mis:.3f}/90")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--key",type=Path,required=True)
    parser.add_argument("--month",required=True)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        score(db,args.output,args.key,args.month)
