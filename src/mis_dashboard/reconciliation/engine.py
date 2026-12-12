"""Rebuild and export both reconciliation layers from normalized records."""
from collections import Counter, defaultdict
from contextlib import nullcontext
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..db.connection import transaction
from .bank import bank_links, duplicate_screen
from .evidence import Link, Policy, refs, similarity, withholding
from .invoices import invoice_links

HEADER = ("match_id","left_source","left_id","right_source","right_id","match_type","confidence","reason")


def check_capacity(edges, left_limit, right_limit):
    left, right = Counter(), Counter()
    pairs = set()
    for edge in edges:
        pair = (edge.left, edge.right)
        if pair in pairs:
            raise ValueError("Duplicate allocation pair")
        pairs.add(pair)
        if edge.kind == "review":
            if edge.cash is not None or edge.tds is not None:
                raise ValueError("Review proposal carries money")
            continue
        if edge.cash is None or edge.cash <= 0 or (edge.tds or 0) < 0:
            raise ValueError("Invalid confirmed allocation")
        left[edge.left] += edge.cash + (edge.tds or 0)
        right[edge.right] += edge.cash
    if any(value > left_limit[key] for key,value in left.items()) or any(
        value > right_limit[key] for key,value in right.items()
    ):
        raise ValueError("Confirmed allocation exceeds available capacity")


def group_rows(invoice_edges, bank_edges):
    edges = [("sap", "tally", e) for e in invoice_edges] + [("tally","bank", e) for e in bank_edges]
    parent = {}
    def root(node):
        parent.setdefault(node,node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node
    for a,b,e in edges:
        if e.kind != "review":
            x,y = root((a,e.left)),root((b,e.right))
            parent[max(x,y)] = min(x,y)
    for a,b,e in sorted(edges,key=lambda item:(item[0],item[2].left,item[2].right)):
        identity = (("review",a,e.left,b,e.right) if e.kind == "review" else root((a,e.left)))
        gid = "M" + sha256(json.dumps(identity).encode()).hexdigest()[:20]
        yield gid,a,b,e


def corroborate_invoices(invoices, vouchers, banks, invoice_edges, bank_edges, parties, policy):
    """Recover a unique bill relationship using a confirmed independent bank movement."""
    by_ref = defaultdict(list)
    for invoice in invoices:
        for token in refs(invoice["reference_key"] or ""):
            by_ref[token].append(invoice)
    occupied_docs = {edge.left for edge in invoice_edges}
    occupied_vouchers = {edge.right for edge in invoice_edges}
    movement = defaultdict(list)
    movements_per_bank = Counter()
    for edge in bank_edges:
        if edge.kind != "review":
            movement[edge.left].append(edge)
            movements_per_bank[edge.right] += 1
    bank_rows = {row["txn_id"]: row for row in banks}
    invoice_by_id = {i["document_no"]:i for i in invoices}
    voucher_dates = {v["voucher_no"]:v["voucher_date"] for v in vouchers}
    observed = defaultdict(set)
    for link in invoice_edges:
        prior = invoice_by_id[link.left]
        if (link.kind == "exact" and link.tds and link.cash + link.tds == prior["gross_paise"]):
            for rate in policy.rates_per_thousand:
                if withholding(prior["net_paise"],rate) == link.tds:
                    observed[prior["party_id"],rate].add(voucher_dates[link.right])
    proposals = defaultdict(list)
    for v in vouchers:
        vid = v["voucher_no"]
        tokens = refs(v["narration"])
        if vid in occupied_vouchers or len(tokens) != 1 or len(movement[vid]) != 1:
            continue
        candidates = by_ref[next(iter(tokens))]
        if len(candidates) != 1:
            continue
        i = candidates[0]
        edge = movement[vid][0]
        b = bank_rows[edge.right]
        cash = edge.cash
        doc = i["document_no"]
        if (doc in occupied_docs or movements_per_bank[edge.right] != 1
                or i["posting_date"] > v["voucher_date"] or (i["invoice_type"] == "sale") != (v["direction"] == "in")
                or similarity(v["party_ledger"], parties.get(i["party_id"], "")) < .75
                or cash is None or cash >= i["gross_paise"]
                or (i["gross_paise"]-cash)*10000 > policy.mismatch_basis_points*i["gross_paise"]):
            continue
        # Book cash and actual bank cash must both fit. An unexplained difference
        # stays open unless independent evidence supports a specific deduction.
        taxes = {withholding(i["net_paise"],r) for r in policy.rates_per_thousand
                 if any(date <= v["voucher_date"] for date in observed[i["party_id"],r])}
        gap = i["gross_paise"] - cash
        verified = (cash == b["movement_paise"] and b["txn_date"] <= v["voucher_date"]
                    and gap in taxes and cash != v["movement_paise"])
        proposals[doc].append(Link(doc,vid,"fuzzy",.85,
            "Unique bill, party, direction and confirmed bank cash; " +
            ("bank amount corroborates net-based TDS" if verified else "unexplained invoice residual"),
            cash,gap if verified else 0))
    for alternatives in proposals.values():
        if len(alternatives) == 1:
            invoice_edges.extend(alternatives)


def reconcile(db, policy=Policy(), *, caller_transaction=False):
    if caller_transaction and not db.in_transaction:
        raise ValueError("A caller-owned transaction is required")
    with (nullcontext() if caller_transaction else transaction(db)):
        invoices = list(db.execute("SELECT * FROM sap_invoices ORDER BY posting_date, document_no"))
        vouchers = list(db.execute("""
            SELECT v.* FROM tally_vouchers v JOIN raw_records r ON r.source='tally' AND r.record_id=v.voucher_no
            ORDER BY v.voucher_date,r.batch_id,r.record_number,v.voucher_no"""))
        banks = list(db.execute("SELECT * FROM bank_transactions ORDER BY txn_date,txn_id"))
        parties = dict(db.execute("SELECT party_id,name FROM parties"))
        duplicates = duplicate_screen(vouchers,banks,policy)
        eligible = [v for v in vouchers if v["voucher_no"] not in duplicates]
        invoices_matched = invoice_links(invoices,eligible,parties,policy)
        bank_matched = bank_links(eligible,banks,policy)
        corroborate_invoices(invoices,eligible,banks,invoices_matched,bank_matched,parties,policy)
        voucher_limits = {v["voucher_no"]:v["movement_paise"] for v in eligible}
        bank_limits = {b["txn_id"]:b["movement_paise"] for b in banks}
        check_capacity(invoices_matched,{i["document_no"]:i["gross_paise"] for i in invoices},voucher_limits)
        check_capacity(bank_matched,voucher_limits,bank_limits)
        db.execute("DELETE FROM invoice_allocations")
        db.execute("DELETE FROM bank_allocations")
        db.execute("DELETE FROM reconciliation_groups")
        rows = []
        residuals = []
        for gid,a,b,e in group_rows(invoices_matched,bank_matched):
            db.execute("INSERT OR IGNORE INTO reconciliation_groups (group_id) VALUES (?)",(gid,))
            args = (e.left,e.right,gid,e.kind,e.confidence,e.reason,e.cash)
            if a == "sap":
                db.execute("INSERT INTO invoice_allocations VALUES (?,?,?,?,?,?,?,?)",(*args,e.tds))
            else:
                db.execute("INSERT INTO bank_allocations VALUES (?,?,?,?,?,?,?)",args)
                if "bank minus voucher" in e.reason:
                    residuals.append((e.left,e.right,bank_limits[e.right]-voucher_limits[e.left]))
            rows.append((gid,a,e.left,b,e.right,e.kind,e.confidence,e.reason))
    return rows, {"duplicate_candidates":duplicates,"bank_minus_voucher_paise":residuals}


def export(output: Path, rows, evidence):
    output.mkdir(parents=True,exist_ok=True)
    for name in ("matches.csv","reconciliation_evidence.json"):
        stream = NamedTemporaryFile("w", dir=output, newline="", encoding="utf-8", delete=False)
        path = Path(stream.name)
        try:
            with stream:
                if name == "matches.csv":
                    writer = csv.writer(stream)
                    writer.writerow(HEADER)
                    writer.writerows(rows)
                else:
                    json.dump(evidence, stream, sort_keys=True, indent=2)
            os.replace(path, output / name)
        finally:
            path.unlink(missing_ok=True)
