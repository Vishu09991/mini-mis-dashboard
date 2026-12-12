"""Classify exceptions against the full supplied statement horizon."""
from ..reconciliation.evidence import Policy, day

HEADER = ("source", "record_id", "exception_type", "note")


def detect(db, evidence, policy=Policy()):
    findings = {}
    def add(source, record_id, kind, note):
        findings.setdefault((source, record_id), (source, record_id, kind, note))

    for later, original in sorted(evidence["duplicate_candidates"].items()):
        add("tally", later, "duplicate", f"Later copy of {original}: matching ledger, narration, direction and amount with one compatible bank movement.")
    for vid, bid, delta in sorted(evidence["bank_minus_voucher_paise"]):
        add("tally", vid, "amount_mismatch", f"Compare voucher with bank line {bid}. Bank minus book is {delta:+d} paise; verify the residual.")
    for doc, vid in db.execute("SELECT document_no,voucher_no FROM invoice_allocations WHERE match_type='review'"):
        for source, identifier in (("sap", doc), ("tally", vid)):
            add(source, identifier, "needs_review", "Competing invoice allocations. Verify the bill reference and payment split.")
    for vid, bid in db.execute("SELECT voucher_no,txn_id FROM bank_allocations WHERE match_type='review'"):
        for source, identifier in (("tally", vid), ("bank", bid)):
            add(source, identifier, "needs_review", "Competing bank allocations. Verify the statement reference and settlement group.")
    for (vid,) in db.execute("SELECT voucher_no FROM confirmed_invoice_allocations WHERE reason LIKE '%unexplained invoice residual'"):
        add("tally", vid, "needs_review", "Bill identity is supported. Verify the unexplained settlement difference before closing the invoice.")
    for (bid,) in db.execute("""SELECT txn_id FROM bank_transactions
            WHERE txn_id NOT IN (SELECT txn_id FROM confirmed_bank_allocations)"""):
        add("bank", bid, "unmatched", "No confirmed voucher in the supplied books. Check booking or an outstanding bank adjustment.")
    horizon = db.execute("SELECT max(txn_date) FROM bank_transactions").fetchone()[0]
    for vid, when, memo in db.execute("""SELECT voucher_no,voucher_date,narration FROM tally_vouchers
            WHERE voucher_no NOT IN (SELECT voucher_no FROM confirmed_bank_allocations)"""):
        window = policy.cheque_days if any(word in memo.lower() for word in ("chq","cheque")) else policy.bank_days
        if horizon and day(horizon) - day(when) > window:
            add("tally", vid, "unmatched", "No confirmed bank line after the clearance window. Check posting and statement coverage.")
    rows = sorted(findings.values())
    db.execute("DELETE FROM exceptions")
    db.executemany("INSERT INTO exceptions(source,record_id,exception_type,note) VALUES (?,?,?,?)", rows)
    return rows
