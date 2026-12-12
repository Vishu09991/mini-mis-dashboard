"""Score confirmed pairs against a monthly key. This module is outside the application."""
import argparse
import csv
from pathlib import Path
import sqlite3


def pairs(path, dates, month, stages=None):
    result = {"sap-tally":set(), "tally-bank":set()}
    with path.open(encoding="utf-8-sig",newline="") as stream:
        for r in csv.DictReader(stream):
            if r["match_type"] == "review" or (stages and not stages(r)):
                continue
            endpoints = {r["left_source"]:r["left_id"],r["right_source"]:r["right_id"]}
            layer = "sap-tally" if "sap" in endpoints else "tally-bank"
            if any(dates[s][key].startswith(month+"-") for s,key in endpoints.items() if s != "sap"):
                result[layer].add(tuple(sorted(endpoints.items())))
    return result


def evaluate(db,predictions,key,month,stages=None):
    dates = {"tally":dict(db.execute("SELECT voucher_no,voucher_date FROM tally_vouchers")),
             "bank":dict(db.execute("SELECT txn_id,txn_date FROM bank_transactions"))}
    pred = pairs(predictions,dates,month,stages)
    expected = pairs(key,dates,month)
    metrics = {}
    for label in ("sap-tally","tally-bank","overall"):
        p = pred[label] if label in pred else set.union(*pred.values())
        e = expected[label] if label in expected else set.union(*expected.values())
        tp,fp,fn = len(e&p),len(p-e),len(e-p)
        precision,recall = tp/max(1,len(p)),tp/max(1,len(e))
        f1 = 2*tp/max(1,2*tp+fp+fn)
        metrics[label] = (tp,fp,fn,precision,recall,f1,40*f1)
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,required=True)
    parser.add_argument("--matches",type=Path,required=True)
    parser.add_argument("--key",type=Path,required=True)
    parser.add_argument("--month",default="2026-07")
    args = parser.parse_args()
    db = sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True)
    try:
        for name, values in evaluate(db,args.matches,args.key,args.month).items():
            print(name,"TP={} FP={} FN={} precision={:.5f} recall={:.5f} F1={:.5f} points={:.3f}".format(*values))
    finally:
        db.close()
