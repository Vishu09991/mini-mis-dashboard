"""Evaluate exported standard records against a private monthly fixture, offline."""
import argparse
from collections import Counter, defaultdict
import csv
from decimal import Decimal
import json
from pathlib import Path

FIELDS = "source source_id txn_date party_id direction amount category reference flags".split()


def read_rows(path, month):
    rows = defaultdict(list)
    counts = Counter()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != FIELDS:
            raise ValueError(f"{path.name} has an unexpected header")
        for row in reader:
            if row["txn_date"].startswith(month + "-"):
                rows[row["source"], row["source_id"]].append(row)
                counts[row["source"]] += 1
    return rows, counts


def evaluate(expected, generated, month):
    target, expected_counts = read_rows(expected, month)
    actual, actual_counts = read_rows(generated, month)
    if not target or any(len(rows) != 1 for rows in target.values()):
        raise ValueError("Expected fixture must contain unique records for the selected month")
    correct = dict.fromkeys(FIELDS, 0)
    exact = 0
    for key in target.keys() & actual.keys():
        if len(actual[key]) != 1:
            continue
        wanted, received = target[key][0], actual[key][0]
        hits = []
        for field in FIELDS:
            a, b = wanted[field], received[field]
            hit = Decimal(a) == Decimal(b) if field == "amount" else a == b
            correct[field] += hit
            hits.append(hit)
        exact += all(hits)
    return dict(month=month, expected=len(target), generated=sum(actual_counts.values()),
                expected_by_source=expected_counts, generated_by_source=actual_counts,
                missing=len(target.keys() - actual.keys()), unexpected=len(actual.keys() - target.keys()),
                duplicate_rows=sum(len(rows)-1 for rows in actual.values()), correct_by_field=correct,
                exact_rows=exact, exact_percent=round(100*exact/len(target), 2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", required=True, type=Path)
    parser.add_argument("--generated", required=True, type=Path)
    parser.add_argument("--month", required=True)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.expected, args.generated, args.month), indent=2))
