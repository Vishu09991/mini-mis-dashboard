"""Apply a validated plan to each normalized source row, preserving its source identity."""
from collections import defaultdict
import csv
import hashlib
import json
import re

from ..reconciliation.evidence import category as cash_kind, refs, similarity
from .schema import matches

HEADER = "source source_id txn_date party_id direction amount category reference flags".split()
TABLES = (("sap_invoices", "document_no"), ("tally_vouchers", "voucher_no"), ("bank_transactions", "txn_id"))
FULL = re.compile(r"(?<![A-Z0-9])(?:INV[\s/-]*\d+|[A-Z]+\s*/\s*\d+\s*/\s*\d\d\s*-\s*\d\d)(?![A-Z0-9])", re.I)
SHORT = re.compile(r"\b(?:bills?|invoices?|inv|refs?)\s*(?:nos?\.?|numbers?|#)?\s*[:#-]?\s*(\d+(?:\s*[,/&+]\s*\d+\b)*)(?![\w/-])", re.I)


def index_references(references):
    by_token = defaultdict(set)
    for ref in references:
        fields = parts(ref)
        by_token["", fields["number"]].add(ref)
        by_token[fields["prefix"], fields["number"]].add(ref)
    return references, by_token


def mentioned(text, index, settings, party_type, *, bank_memo=""):
    if not index or settings["mode"] == "none":
        return "", []
    catalog, by_token = index
    found = {ref for match in FULL.finditer(text) for ref in refs(match[0])} & catalog
    if settings["mode"] == "abbreviated":
        remainder = FULL.sub(" ", text)
        found.update(refs(text) & catalog)
        numbers = {n for m in SHORT.finditer(remainder) for n in re.findall(r"\d+", m[1])}
        # Transfer memos also carry bare invoice numbers after the counterparty name.
        # Exclude bank identifiers, cheque numbers, full references and numeric fragments.
        if bank_memo and not re.search(r"\b(?:chq|clg|cheque|check)\b", bank_memo, re.I):
            memo = FULL.sub(" ", bank_memo)
            numbers.update(re.findall(r"(?<![\w/#.-])\d{3,}(?![\w/.-])", memo))
        tokens = re.findall(r"(?<![A-Z0-9])([A-Z]+)[\s-]*(\d+)(?![\w/-])", remainder.upper())
        for key in [*tokens, *(("", n) for n in numbers)]:
            hits = by_token.get(key, set())
            if len(hits) == 1:
                found.update(hits)
    template = settings[party_type]
    rendered = {template.format_map(parts(ref)) for ref in found}
    return settings["separator"].join(sorted(rendered)), sorted(found)


def parts(ref):
    if "/" in ref:
        prefix, number, year = ref.split("/")
    else:
        prefix, number = ref.split("-")
        year = ""
    return dict(original=ref, prefix=prefix, number=number, year=year)


def unique(values):
    return next(iter(values)) if len(values) == 1 else ""


def name_match(text, master, expected):
    scores = sorted(((similarity(name, text), pid) for pid, (kind, name) in master.items()
                     if kind == expected), reverse=True)
    if scores and scores[0][0] >= .60 and (len(scores) == 1 or scores[0][0] - scores[1][0] >= .09):
        return scores[0][1]
    return ""


def export_standard(db, folder, compiled):
    plan = compiled["plan"]
    master = {pid: (kind, name) for pid, kind, name in db.execute("SELECT party_id,party_type,name FROM parties")}
    catalog = defaultdict(set)
    for pid, ref in db.execute("SELECT party_id,reference_key FROM sap_invoices"):
        catalog[pid].update(refs(ref or ""))
    indices = {pid: index_references(values) for pid, values in catalog.items()}
    invoice_parties = defaultdict(set)
    for voucher, pid in db.execute("""SELECT a.voucher_no,i.party_id FROM confirmed_invoice_allocations a
                                      JOIN sap_invoices i USING(document_no)"""):
        invoice_parties[voucher].add(pid)
    bank_vouchers = defaultdict(list)
    for txn, voucher in db.execute("SELECT txn_id,voucher_no FROM confirmed_bank_allocations"):
        bank_vouchers[txn].append(voucher)
    voucher_party = {}
    name_cache = {}
    plan_hash = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    with (folder/"standard_records.csv").open("w", newline="", encoding="utf-8") as table, (
            folder/"standard_records_provenance.jsonl").open("w", encoding="utf-8") as audit:
        writer = csv.DictWriter(table, fieldnames=HEADER)
        writer.writeheader()
        for table_name, identifier in TABLES:
            for row in db.execute(f"SELECT * FROM {table_name} ORDER BY {identifier}"):
                item = dict(row)
                source, key = item["source"], item[identifier]
                mapping = plan["sources"][source]
                ledger = item.get("party_ledger", "")
                narration = item.get("narration", "")
                description = item.get("description", "")
                text = " ".join(filter(None, [ledger, narration, description, item.get("reference_key"),
                                               master.get(item["party_id"], ("", ""))[1]]))
                kind = item.get("invoice_type") or item.get("voucher_type") or source
                side = kind if source == "sap" else ("debit" if item["debit_paise"] else "credit")
                direction = mapping["direction"][side]
                amount = item[mapping["amount"]]
                cheque = bool(re.search(r"\b(?:chq|cheque|check)\s*(?:no[.: ]*|#)?\s*\d+", narration, re.I)
                              or re.search(r"\b(?:chq|cheque|check)\s+(?:paid|dep\w*|payment|clearing)|^CLG\b", description, re.I))
                context = dict(source=source, kind=kind, ledger=ledger, narration=narration, description=description,
                               text=text, cash_kind=cash_kind(ledger or description), cheque=cheque,
                               direction=direction, amount_paise=amount)
                pid = item["party_id"] or ""
                method = "master"
                if plan["blank_party_when"] is not None and matches(plan["blank_party_when"], context):
                    pid, method = "", "blank_party_when"
                elif not pid:
                    linked = (invoice_parties[key] if source == "tally" else
                              {voucher_party[v] for v in bank_vouchers[key] if voucher_party.get(v)})
                    pid = unique(linked)
                    method = "confirmed_link"
                    if not linked:
                        name_key = (ledger or description, "customer" if item["direction"] == "in" else "vendor")
                        if name_key not in name_cache:
                            name_cache[name_key] = name_match(name_key[0], master, name_key[1])
                        pid = name_cache[name_key]
                        method = "name" if pid else "unresolved"
                    elif not pid:
                        method = "ambiguous_links"
                if source == "tally":
                    voucher_party[key] = pid
                party_type, name = master.get(pid, ("", ""))
                reference, evidence = mentioned(text, indices.get(pid), plan["references"], party_type, bank_memo=description)
                context.update(party_type=party_type, party_id=pid, party_name=name, reference=reference)
                index = next((i for i, rule in enumerate(plan["categories"]) if matches(rule["when"], context)), None)
                category = plan["fallback"] if index is None else plan["categories"][index]["value"]
                context["category"] = category
                flag_indices = [i for i, rule in enumerate(plan["flags"]) if matches(rule["when"], context)]
                flags = ";".join(sorted({plan["flags"][i]["value"] for i in flag_indices}))
                date = item[mapping["date"]]
                if not date or amount <= 0:
                    raise ValueError(f"{source} {key}: selected date is missing or selected amount is not positive.")
                writer.writerow(dict(source=source, source_id=key, txn_date=date, party_id=pid, direction=direction,
                                     amount=f"{amount//100}.{amount%100:02}", category=category, reference=reference, flags=flags))
                trace = dict(source=source, source_id=key, rules_sha256=compiled["rules_sha256"], plan_sha256=plan_hash,
                             party_method=method, category_index=index, mentioned=evidence, flag_indices=flag_indices)
                audit.write(json.dumps(trace, ensure_ascii=False) + "\n")
