"""Read-only EDA for the Mini MIS data pack. Prints JSON to stdout."""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from itertools import combinations
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

SOURCES = {
    "sap": ("sap_invoices.csv", "Document No", ("Posting Date", "Due Date"),
            ("Net Amount", "GST Amount", "Gross Amount")),
    "tally": ("tally_vouchers.csv", "Voucher No", ("Date",), ("Debit", "Credit")),
    "bank": ("bank_statement.csv", "Txn ID", ("Txn Date", "Value Date"),
             ("Debit", "Credit", "Balance")),
}
MONTHS = {name: i for i, name in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
MONEY = re.compile(r"(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})\.\d{2}")
REF = re.compile(r"\bINV[\s/-]*(\d+)\b|\b([A-Z][A-Z0-9]*\s*/\s*\d+\s*/\s*\d{2}\s*-\s*\d{2})\b", re.I)
REF_HINT = re.compile(r"\b(?:inv(?:oice)?|bill|ref(?:erence)?)\b", re.I)
NON_INVOICE = {
    "charges": r"\b(?:charges?|chgs?|chg|sms fee|service fee)\b",
    "interest": r"\b(?:interest|int pd|int cr)\b",
    "payroll": r"\b(?:salar(?:y|ies)|payroll|wages)\b",
    "rent": r"\brent\b",
    "tax_or_contribution": r"\b(?:gst|tds|pf|esi|epf|esic|statutory)\b",
    "loan": r"\b(?:loan|emi|instalment|installment)\b",
}
Row = dict[str, str]


def read_csv(path: Path) -> tuple[list[str], list[Row]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames or []
        if not fields or len(set(fields)) != len(fields):
            raise ValueError(f"{path.name}: missing or duplicate column names")
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"{path.name}: wrong field count near line {reader.line_num}")
            rows.append({key: value.strip() for key, value in row.items()})
        return fields, rows


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal)


def parse_date(text: str, source: str) -> date:
    if source == "tally" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    if source == "tally" and (match := re.fullmatch(r"(\d{1,2})-([A-Z][a-z]{2})-(\d{2})", text)):
        day, month, year = match.groups()
        return date(2000 + int(year), MONTHS[month], int(day))
    delimiter = "." if source == "sap" else "/"
    if source == "tally" or not re.fullmatch(rf"\d{{2}}{re.escape(delimiter)}\d{{2}}{re.escape(delimiter)}\d{{4}}", text):
        raise ValueError("unexpected date format")
    day, month, year = map(int, text.split(delimiter))
    return date(year, month, day)


def money(text: str) -> Decimal:
    if not text:
        return Decimal(0)
    if not MONEY.fullmatch(text):
        raise ValueError("expected an unsigned amount with two decimal places")
    return Decimal(text.replace(",", ""))


def net_cash(row: Row, source: str) -> Decimal:
    debit, credit = money(row["Debit"]), money(row["Credit"])
    return debit - credit if source == "tally" else credit - debit


def excess(counts: Counter) -> int:
    return sum(count - 1 for count in counts.values() if count > 1)


def shape(text: str) -> str:
    return re.sub(r"[A-Za-z]+|[0-9]+|[^\x00-\x7f]+",
                  lambda part: "A" if part[0].isascii() and part[0].isalpha()
                  else "9" if part[0].isascii() else "U", text)


def date_profile(values: list[date]) -> dict:
    return {"min": min(values, default=None), "max": max(values, default=None),
            "months": Counter(day.isoformat()[:7] for day in values)}


def profile(fields: list[str], rows: list[Row], source: str) -> dict:
    _, id_field, dates, amounts = SOURCES[source]
    for field in (id_field, *dates, *amounts):
        if field not in fields:
            raise ValueError(f"{source}: missing required column {field}")
    ids = Counter(row[id_field] for row in rows if row[id_field])
    signatures = Counter(tuple(row[field] for field in fields if field != id_field) for row in rows)
    date_stats, amount_stats = {}, {}
    for field in dates:
        values, invalid = [], 0
        for row in rows:
            if row[field]:
                try:
                    values.append(parse_date(row[field], source))
                except (ValueError, KeyError):
                    invalid += 1
        date_stats[field] = {"invalid": invalid, **date_profile(values),
                             "format_shapes": Counter(shape(row[field]) for row in rows if row[field])}
    for field in amounts:
        values, formats, invalid = [], Counter(), 0
        for row in rows:
            text = row[field]
            if text:
                formats["comma_grouped" if "," in text else "ungrouped"] += 1
                try:
                    values.append(money(text))
                except ValueError:
                    invalid += 1
        amount_stats[field] = {"formats": formats, "invalid": invalid, "zero": values.count(0),
                               "min": min(values, default=None), "max": max(values, default=None)}
    return {
        "rows": len(rows),
        "columns": {field: "date" if field in dates else "decimal" if field in amounts else "text"
                    for field in fields},
        "missing": {field: sum(not row[field] for row in rows) for field in fields},
        "distinct_nonblank": {field: len({row[field] for row in rows if row[field]}) for field in fields},
        "dates": date_stats, "monetary": amount_stats,
        "duplicate_identifiers": excess(ids),
        "exact_non_id_duplicate_rows": excess(signatures),
        "exact_duplicate_rows": len(rows) - len({tuple(row.values()) for row in rows}),
    }


def refs(text: str) -> set[str]:
    return {f"INV-{sales}" if sales else re.sub(r"\s+", "", vendor.upper())
            for sales, vendor in REF.findall(text)}


def non_invoice_labels(rows: list[Row], field: str) -> Counter:
    return Counter({label: sum(bool(re.search(pattern, row[field], re.I)) for row in rows)
                    for label, pattern in NON_INVOICE.items()})


def sap_stats(rows: list[Row]) -> dict:
    types, party_names = defaultdict(list), defaultdict(set)
    for row in rows:
        types[row["Document Type"]].append(row)
        party_names[row["Customer/Vendor ID"]].add(row["Customer/Vendor Name"])
    return {
        "types": {kind: {
            "rows": len(group),
            "party_ids": len({row["Customer/Vendor ID"] for row in group if row["Customer/Vendor ID"]}),
            "party_names": len({row["Customer/Vendor Name"] for row in group if row["Customer/Vendor Name"]}),
            "posted": date_profile([parse_date(row["Posting Date"], "sap") for row in group]),
            "carry_in": sum(parse_date(row["Posting Date"], "sap") < date(2026, 7, 1) for row in group),
            "reference_shapes": Counter(shape(row["Reference"]) for row in group if row["Reference"]),
            "party_id_shapes": Counter(shape(value) for value in
                                       {row["Customer/Vendor ID"] for row in group if row["Customer/Vendor ID"]}),
            "name_markers": Counter({label: sum(bool(re.search(pattern, row["Customer/Vendor Name"], re.I))
                                                for row in group)
                                     for label, pattern in {"corporate_suffix": r"\b(?:pvt|private|ltd|limited|llp)\b",
                                                            "ampersand": r"&", "parentheses": r"\("}.items()}),
        } for kind, group in sorted(types.items())},
        "reference_repeat_excess": excess(Counter(row["Reference"] for row in rows if row["Reference"])),
        "party_reference_repeat_excess": excess(Counter((row["Customer/Vendor ID"], row["Reference"])
                                                        for row in rows if row["Reference"])),
        "party_ids_with_multiple_names": sum(len(names) > 1 for names in party_names.values()),
        "gross_equation_failures": sum(money(row["Net Amount"]) + money(row["GST Amount"]) !=
                                       money(row["Gross Amount"]) for row in rows),
        "gst_percent_on_net": Counter(str((100 * money(row["GST Amount"]) / money(row["Net Amount"]))
                                          .quantize(Decimal(".01"))) for row in rows if money(row["Net Amount"])),
        "due_lag_days": Counter((parse_date(row["Due Date"], "sap") -
                                 parse_date(row["Posting Date"], "sap")).days for row in rows
                                 if row["Due Date"] and row["Posting Date"]),
    }


def direction(row: Row, source: str) -> str:
    debit, credit = money(row["Debit"]), money(row["Credit"])
    if debit and credit:
        return "both"
    if not (debit or credit):
        return "neither"
    return "in" if net_cash(row, source) > 0 else "out"


def normalize_name(text: str) -> str:
    return " ".join(re.findall(r"[A-Z0-9]+", text.upper()))


def tally_stats(rows: list[Row]) -> dict:
    near = Counter((row["Voucher Type"], normalize_name(row["Party Ledger"]),
                    normalize_name(row["Narration"]), net_cash(row, "tally")) for row in rows)
    return {
        "types": Counter(row["Voucher Type"] for row in rows),
        "direction_by_type": {kind: Counter(direction(row, "tally") for row in rows if row["Voucher Type"] == kind)
                              for kind in sorted({row["Voucher Type"] for row in rows})},
        "ledger_shapes": {"parentheses": sum("(" in row["Party Ledger"] for row in rows),
                          "corporate_suffix": sum(bool(re.search(r"\b(?:pvt|private|ltd|limited|llp)\b",
                                                                row["Party Ledger"], re.I)) for row in rows)},
        "narration_markers": {label: sum(bool(re.search(pattern, row["Narration"], re.I)) for row in rows)
                              for label, pattern in {"invoice_hint": REF_HINT.pattern, "partial": r"\b(?:part|partial)\b",
                                                     "combined": r"\b(?:combined|clubbed|both|batch)\b|[&+]",
                                                     "cheque": r"\b(?:chq|cheque)\b",
                                                     "tds": r"\btds\b"}.items()},
        "narration_recognized_references": Counter(len(refs(row["Narration"])) for row in rows),
        "hint_without_structured_ref": sum(bool(REF_HINT.search(row["Narration"])) and not refs(row["Narration"])
                                            for row in rows),
        "non_invoice_ledger_indicators": non_invoice_labels(rows, "Party Ledger"),
        "non_invoice_text_indicators": non_invoice_labels(
            [{"text": f"{row['Party Ledger']} {row['Narration']}"} for row in rows], "text"),
        "duplicate_signature_extra_rows": excess(near),
        "same_amount_and_type_extra_rows": excess(Counter((row["Voucher Type"], net_cash(row, "tally"))
                                                          for row in rows)),
    }


def bank_stats(rows: list[Row], opening: dict) -> dict:
    initial = Decimal(str(opening["bank_statement_opening_balance"]))
    running = previous = initial
    cumulative, step, closes = [], [], {}
    month_cash_flows = defaultdict(Decimal)
    for line, row in enumerate(rows, 2):
        amount, stated = net_cash(row, "bank"), money(row["Balance"])
        running += amount
        if running != stated:
            cumulative.append({"csv_row": line, "delta_reported_minus_expected": stated - running})
        if previous + amount != stated:
            step.append({"csv_row": line, "delta_reported_minus_expected": stated - previous - amount})
        previous = stated
        month = parse_date(row["Txn Date"], "bank").isoformat()[:7]
        closes[month] = stated
        month_cash_flows[month] += amount
    channel_terms = {
        "NEFT": r"\bNEFT\b", "RTGS": r"\bRTGS\b", "IMPS": r"\bIMPS\b",
        "UPI": r"\bUPI\b", "cheque": r"\b(?:CHQ|CHEQUE)\b",
        "internal": r"\b(?:TRF|TRANSFER)\b", "charges": NON_INVOICE["charges"],
        "interest": NON_INVOICE["interest"],
    }
    channels = Counter(next((kind for kind, pattern in channel_terms.items()
                             if re.search(pattern, row["Description"], re.I)), "other") for row in rows)
    return {
        "direction": Counter(direction(row, "bank") for row in rows),
        "value_minus_txn_days": Counter((parse_date(row["Value Date"], "bank") -
                                         parse_date(row["Txn Date"], "bank")).days for row in rows),
        "channel_text_indicators": channels,
        "reference_shapes": Counter(shape(row["Ref / Cheque No"]) for row in rows if row["Ref / Cheque No"]),
        "description_reference_counts": Counter(len(refs(row["Description"])) for row in rows),
        "description_length": Counter(len(row["Description"]) for row in rows),
        "non_invoice_text_indicators": non_invoice_labels(rows, "Description"),
        "repeat_description_ref_amount_extra_rows": excess(Counter(
            (row["Description"], row["Ref / Cheque No"], net_cash(row, "bank")) for row in rows)),
        "effective_opening_date": date.fromisoformat(opening["as_of"]),
        "opening_bank": initial,
        "opening_tally": Decimal(str(opening["tally_bank_ledger_opening_balance"])),
        "bank_month_end_statement_balances": closes,
        "bank_net_cash_flow_by_month": month_cash_flows,
        "last_balance": previous, "cumulative_discrepancies": cumulative, "step_discrepancies": step,
        "out_of_order_date_steps": sum(parse_date(right["Txn Date"], "bank") < parse_date(left["Txn Date"], "bank")
                                       for left, right in zip(rows, rows[1:])),
    }


def independent_patterns(sap: list[Row], tally: list[Row], bank: list[Row]) -> dict:
    invoice_index = defaultdict(list)
    for row in sap:
        for ref in refs(row["Reference"]):
            invoice_index[ref].append(row)
    vouchers_by_invoice = defaultdict(list)
    recognized_counts, unmatched_reference_shapes = Counter(), Counter()
    tally_by_ref = defaultdict(list)
    for row in tally:
        ref_tokens = refs(row["Narration"])
        for token in ref_tokens:
            tally_by_ref[token].append(row)
        found = {invoice["Document No"] for ref in ref_tokens for invoice in invoice_index[ref]
                 if len(invoice_index[ref]) == 1}
        recognized_counts[len(found)] += 1
        for invoice_id in found:
            vouchers_by_invoice[invoice_id].append(row["Voucher No"])
        for ref in ref_tokens - invoice_index.keys():
            unmatched_reference_shapes[shape(ref)] += 1
    tally_by_day_amount = Counter((parse_date(row["Date"], "tally"), net_cash(row, "tally"))
                                  for row in tally)
    candidate_counts = Counter()
    reference_supported_bank_pair_candidates = 0
    for row in bank:
        day, amount = parse_date(row["Txn Date"], "bank"), net_cash(row, "bank")
        candidate_counts[sum(tally_by_day_amount[day + timedelta(days=offset), amount]
                             for offset in range(-3, 4))] += 1
        tokens = refs(row["Description"])
        if len(tokens) < 2:
            continue
        vouchers = {voucher["Voucher No"]: voucher for token in tokens for voucher in tally_by_ref[token]
                    if abs((day - parse_date(voucher["Date"], "tally")).days) <= 3}
        for first, second in combinations(vouchers.values(), 2):
            first_refs = refs(first["Narration"]) & tokens
            second_refs = refs(second["Narration"]) & tokens
            signed = [net_cash(voucher, "tally") for voucher in (first, second)]
            if first_refs and second_refs and first_refs.isdisjoint(second_refs) and all(
                value * amount > 0 for value in signed
            ) and sum(signed) == amount:
                reference_supported_bank_pair_candidates += 1
                break
    return {
        "unique_SAP_reference_targets_per_voucher": recognized_counts,
        "multiple_vouchers_mentioning_same_unique_invoice": sum(len(ids) > 1 for ids in vouchers_by_invoice.values()),
        "unknown_structured_reference_token_shapes": unmatched_reference_shapes,
        "bank_same_signed_amount_voucher_candidates_within_three_days": candidate_counts,
        "bank_lines_with_reference_supported_two_voucher_sum": reference_supported_bank_pair_candidates,
    }


def masked_reconciliation_examples(edges: dict, indexed: dict) -> dict:
    """Summarize key-backed group evidence without printing account or record identifiers."""
    findings = defaultdict(Counter)
    examples = {}
    for (source, other, record_id), targets in edges.items():
        if len(targets) < 2:
            continue
        record = indexed[source][record_id]
        related = [indexed[other][target] for target in sorted(targets)]
        case = f"{source}-{other}"
        if case == "sap-tally":
            invoice_gross = money(record["Gross Amount"])
            cash = sum(abs(net_cash(voucher, "tally")) for voucher in related)
            compare = "below gross" if cash < invoice_gross else "equal to gross" if cash == invoice_gross else "above gross"
            comparison = {"voucher_date_span_days": (max(parse_date(row["Date"], "tally") for row in related)
                                                     - min(parse_date(row["Date"], "tally") for row in related)).days}
        elif case == "tally-sap":
            gross = sum(money(invoice["Gross Amount"]) for invoice in related)
            cash = abs(net_cash(record, "tally"))
            compare = "below combined gross" if cash < gross else "equal to combined gross" if cash == gross else "above combined gross"
            comparison = {"narration_structured_ref_count": len(refs(record["Narration"]))}
        else:
            if case == "tally-bank":
                case = f"tally-bank {record['Voucher Type']}"
            combined = sum(net_cash(row, other) for row in related)
            compare = "exact signed sum" if net_cash(record, source) == combined else "different signed sum"
            comparison = {}
        findings[case][compare] += 1
        examples.setdefault(case, {"linked_records": len(targets), "amount_relationship": compare, **comparison})
    return {"group_amount_checks": findings, "masked_group_examples": examples}


def one_digit_substitution(expected: str, mentioned: str) -> bool:
    if len(expected) != len(mentioned):
        return False
    differences = [(a, b) for a, b in zip(expected, mentioned) if a != b]
    return len(differences) == 1 and all(char.isdigit() for char in differences[0])


def answer_key(root: Path, raw: dict[str, list[Row]]) -> dict:
    match_fields, links = read_csv(root / "matches.csv")
    exception_fields, exceptions = read_csv(root / "exceptions.csv")
    indexed = {source: {row[spec[1]]: row for row in raw[source]} for source, spec in SOURCES.items()}
    edges = defaultdict(set)
    groups, pairs, match_types, confidence, lags, month_cases = (Counter() for _ in range(6))
    effective_rates, tested_rate_agreement, journal_group_size = (Counter() for _ in range(3))
    distinct_party_spellings = 0
    changed_party_name_missed_or_variant_ref = Counter()
    reasons = Counter()
    reference_examples = {}
    bank_text_evidence = Counter()
    unique_pairs = set()
    for link in links:
        left, right = link["left_source"], link["right_source"]
        left_id, right_id = link["left_id"], link["right_id"]
        groups[link["match_id"]] += 1
        edges[left, right, left_id].add(right_id)
        edges[right, left, right_id].add(left_id)
        pairs[f"{left}-{right}"] += 1
        match_types[link["match_type"]] += 1
        confidence[link["confidence"]] += 1
        unique_pairs.add(tuple(sorted(((left, left_id), (right, right_id)))))
        label = re.sub(r"(?i)\breference .*? in narration", "Reference in narration", link["reason"])
        reasons[label] += 1
        if left == "tally" and right == "bank":
            voucher, statement = indexed[left][left_id], indexed[right][right_id]
            voucher_day = parse_date(voucher["Date"], left)
            bank_day = parse_date(statement["Txn Date"], right)
            lags[(bank_day - voucher_day).days] += 1
            name_words = set(normalize_name(voucher["Party Ledger"]).split())
            memo_words = set(normalize_name(statement["Description"]).split())
            for label, length in (("exact ledger token", 4), ("prefix overlap", 5)):
                overlap = (any(word in memo_words for word in name_words if len(word) >= length)
                           if label == "exact ledger token" else
                           any(word != piece and (word.startswith(piece) or piece.startswith(word))
                               for word in name_words for piece in memo_words
                               if min(len(word), len(piece)) >= length))
                bank_text_evidence[label] += overlap
            month_cases[f"tally-bank July={voucher_day.month == 7}/{bank_day.month == 7}"] += 1
        elif left == "sap" and right == "tally":
            invoice, voucher = indexed[left][left_id], indexed[right][right_id]
            tally_day = parse_date(voucher["Date"], right)
            month_cases[f"sap-tally voucher July={tally_day.month == 7}"] += 1
            changed_name = normalize_name(invoice["Customer/Vendor Name"]) != normalize_name(voucher["Party Ledger"])
            distinct_party_spellings += changed_name
            reference = refs(invoice["Reference"])
            mention = refs(voucher["Narration"])
            evidence = ("recognized invoice ref" if reference & mention else
                        "other structured refs" if mention else "no structured ref")
            changed_party_name_missed_or_variant_ref[evidence] += 1
            if evidence != "recognized invoice ref":
                if any(one_digit_substitution(expected, actual) for expected in reference for actual in mention):
                    changed_party_name_missed_or_variant_ref["one_digit_substitution_candidate"] += 1
                    reference_examples.setdefault("one digit changed", {"edit": "one digit substitution",
                                                                       "canonical_ref": False})
                digits = {token for ref in reference for token in re.findall(r"\d{3,}", ref)}
                if digits & set(re.findall(r"\d{3,}", voucher["Narration"])):
                    changed_party_name_missed_or_variant_ref["missing canonical ref but shared numeric fragment"] += 1
                    reference_examples.setdefault("numeric fragment",
                                                  {"canonical_ref": False, "numeric_fragment": True})
    for (source, other, record_id), targets in list(edges.items()):
        if (source, other) == ("tally", "bank") and indexed[source][record_id]["Voucher Type"] == "Journal":
            journal_group_size[len(targets)] += 1
        if (source, other) != ("sap", "tally") or len(targets) != 1:
            continue
        voucher_id = next(iter(targets))
        if len(edges["tally", "sap", voucher_id]) != 1:
            continue
        invoice, voucher = indexed["sap"][record_id], indexed["tally"][voucher_id]
        gross, net = money(invoice["Gross Amount"]), money(invoice["Net Amount"])
        cash = abs(net_cash(voucher, "tally"))
        if cash >= gross or not net:
            effective_rates[f"{invoice['Document Type']}: cash >= gross or zero net"] += 1
            continue
        gap = gross - cash
        effective = (100 * gap / net).quantize(Decimal(".01"))
        effective_rates[f"{invoice['Document Type']}: {effective}%"] += 1
        for rate in map(Decimal, ("0.1", "1", "2", "5", "10")):
            if (net * rate / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP) == gap:
                tested_rate_agreement[f"{invoice['Document Type']}: {rate}%"] += 1
    return {
        "schemas": {"matches": match_fields, "exceptions": exception_fields},
        "link_counts": pairs, "match_types": match_types, "confidence_scores": confidence,
        "unique_unordered_pairs": len(unique_pairs),
        "common_reason_labels": dict(reasons.most_common(30)),
        "match_id_size_distribution": Counter(groups.values()),
        "source_target_degree_distributions": {
            f"{left}-{right}": Counter(len(targets) for (src, dst, _), targets in edges.items()
                                      if (src, dst) == (left, right))
            for left, right in (("sap", "tally"), ("tally", "sap"), ("tally", "bank"), ("bank", "tally"))
        },
        "journal_to_bank_degree": journal_group_size, "tally_bank_date_lag": lags,
        "month_inclusion": month_cases,
        "sap_tally_different_normalized_party_names": distinct_party_spellings,
        "sap_tally_reference_evidence": changed_party_name_missed_or_variant_ref,
        "masked_reference_examples": reference_examples, "tally_bank_ledger_memo_evidence": bank_text_evidence,
        **masked_reconciliation_examples(edges, indexed),
        "tds_effective_rates_top": dict(effective_rates.most_common(16)),
        "tds_exact_rupee_rate_agreements": tested_rate_agreement,
        "exception_types": Counter(row["exception_type"] for row in exceptions),
        "exception_source_types": Counter(f"{row['source']}:{row['exception_type']}" for row in exceptions),
        "mis_summary": read_json(root / "mis_summary.json"),
    }


def bonus_stats(root: Path, raw: dict[str, list[Row]]) -> dict:
    fields, rows = read_csv(root / "expected_july_standard_records.csv")
    expected_keys = {
        (source, row[id_field]) for source, (_, id_field, dates, _) in SOURCES.items()
        for row in raw[source] if parse_date(row[dates[0]], source).month == 7
        and parse_date(row[dates[0]], source).year == 2026
    }
    actual_keys = {(row["source"], row["source_id"]) for row in rows}
    flag_issues = Counter()
    for row in rows:
        flags = row["flags"].split(";") if row["flags"] else []
        if flags != sorted(set(flags)):
            flag_issues["unsorted_or_repeated_flags"] += 1
        if ("high_value" in flags) != (money(row["amount"]) >= Decimal("1000000")):
            flag_issues["high_value_threshold_disagreement"] += 1
        if money(row["amount"]) <= 0:
            flag_issues["nonpositive_amount"] += 1
    return {
        "schema": fields, "rows": len(rows), "sources": Counter(row["source"] for row in rows),
        "unexpected_source_ids": len(actual_keys - expected_keys),
        "missing_july_source_ids": len(expected_keys - actual_keys),
        "repeated_source_ids": len(rows) - len(actual_keys), "validation_issues": flag_issues,
        "direction": Counter(f"{row['source']}:{row['direction']}" for row in rows),
        "categories": Counter(row["category"] for row in rows),
        "flags": Counter(flag for row in rows for flag in row["flags"].split(";") if flag),
        "missing": {field: sum(not row[field] for row in rows) for field in fields},
        "rule_headings": re.findall(r"(?m)^\d+\.\s+\*\*(.*?)\*\*", (root / "rules_sample.md").read_text(encoding="utf-8-sig")),
    }


def explore(input_dir: Path) -> dict:
    profiles, raw = {}, {}
    for source, (filename, _, _, _) in SOURCES.items():
        fields, raw[source] = read_csv(input_dir / filename)
        profiles[source] = profile(fields, raw[source], source)
    result = {"profiles": profiles}
    malformed = any(stats["invalid"] for source in profiles.values()
                    for kind in ("dates", "monetary") for stats in source[kind].values())
    missing_required = any(
        profiles[source]["missing"][field] for source, fields in {
            "sap": ("Posting Date", "Net Amount", "GST Amount", "Gross Amount"),
            "tally": ("Date",), "bank": ("Txn Date", "Value Date", "Balance"),
        }.items() for field in fields
    )
    if malformed or missing_required:
        result["detail_status"] = "Skipped deep analysis because a date or amount failed validation"
        return result
    opening = read_json(input_dir / "opening_balances.json")
    result.update({
        "sap": sap_stats(raw["sap"]), "tally": tally_stats(raw["tally"]),
        "bank": bank_stats(raw["bank"], opening),
        "independent_cross_source": independent_patterns(raw["sap"], raw["tally"], raw["bank"]),
    })
    for name, subdir, analyze in (
        ("july_answer_key", "answer_key_july", lambda folder: answer_key(folder, raw)),
        ("bonus_expected", "bonus", lambda folder: bonus_stats(folder, raw)),
    ):
        folder = input_dir / subdir
        if folder.is_dir():
            result[name] = analyze(folder)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("data"), help="Folder containing the supplied data pack")
    args = parser.parse_args()
    try:
        result = explore(args.input)
    except (OSError, ValueError, KeyError, csv.Error) as exc:
        parser.exit(2, f"Exploration failed: {exc}\n")
    print(json.dumps(result, indent=2, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
