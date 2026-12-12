# Monthly financial reporting

## Core outputs and cutoffs

The default command runs ingestion, reconciliation, exception classification and monthly reporting. Use the resulting month-keyed MIS JSON as the dashboard data source. The evaluator is a separate script with a separate input directory for the answer key. The production command requires only the three source CSVs and can also use opening balances.

Reporting begins with the earliest bank/book activity or opening date. Earlier SAP postings enter the opening invoice inventory. If the inputs contain invoices alone, use their earliest posting date. Continue through the latest activity or invoice posting month, filling intervening months. A cutoff is the first day of the following month, exclusive. This convention handles year boundaries.

| Field | Calculation |
|---|---|
| Revenue / expenses | Sum net SAP sales / purchases by posting month. GST is excluded. |
| Net cash flow | Sum statement credits less debits by bank transaction month. |
| Closing bank balance | Read the last stated balance through cutoff, ordered by transaction date, original import batch and statement sequence. Carry the prior close through a month with no bank activity. Use the latest available opening balance if there is no previous statement row. Fail explicitly if neither balance is available. Overlapping same-day slices require reliable source ordering. |
| Receivables / payables outstanding | Consider all posted sales / purchase invoices through cutoff. Sum confirmed cash and supported TDS per invoice from vouchers dated through cutoff. Carry the entire gross amount until the settlement reaches gross. Separate aggregation avoids multiplying invoices through many-to-many joins. Review and screened duplicate vouchers consume no money. |
| Top five vendors | Group monthly net purchases by canonical SAP vendor ID. Sort by total descending, then canonical name in binary order and ID. Return up to five objects with vendor and net_amount. |
| Unreconciled count / amount | Select the month's bank lines having no confirmed book link with a voucher dated through the cutoff. Count that same set and sum its positive movement amounts. This is a monthly statement-activity figure. It does not repeatedly count prior months' bank lines. A linked mismatch can remain a book exception while the bank line has a confirmed partner. |

All financial calculations use integer paise. At serialization, Decimal values become JSON number literals with exactly two fractional digits. A later settlement clears the invoice only in a sufficiently late month. For example, a 100-rupee invoice with 60 rupees of supported July settlement contributes 100 rupees to July outstanding. If an August voucher accounts for the final 40 rupees, the invoice contributes zero to August outstanding.

## Exception policy

The snapshot evaluates the full supplied horizon. Exported exceptions are assigned to the source record's own posting, voucher or transaction month for evaluation. This differs from the historical month-end bank metric: a July bank line booked in August may be unreconciled in July MIS but have a confirmed partner in the current exception snapshot.

Apply the following precedence once per (source, record ID).

1. **Duplicate.** Flag the later voucher identified by the duplicate screen. Retain both source records and the earlier voucher ID in the note.
2. **Amount mismatch.** Flag the Tally voucher when reconciliation confirms a bank movement but records an unexplained signed difference. Its note identifies the bank line and amount to investigate. Grouped payments and verified withholding alone do not create this finding.
3. **Needs review.** Flag endpoints of explicit review proposals, or a voucher whose bill relationship was independently corroborated but whose settlement residual is unexplained.
4. **Unmatched.** Flag a bank line without any confirmed voucher. Flag an unlinked voucher after the available statement extends beyond its normal or cheque clearance window. Until then, leave it pending. An unpaid SAP invoice and the absence of an invoice for a non-invoice cash movement have no exception by themselves.

## Changes to reconciliation

A tax remittance can use a tax-authority challan description instead of a ledger name. Recognize the ITNS 281 marker as a possible withholding-tax category. The existing bank matcher still requires compatible direction, date and cash or independently supported mismatch evidence.

After the primary matching passes, a unique exact bill reference, compatible party, direction, posting date and independently confirmed one-to-one bank movement can support a previously unresolved invoice relationship. Require a small positive remaining difference and use the cash allocation within both book and bank capacity. Keep that difference open unless the bank cash independently equals gross less a candidate tax deduction, its date is no later than the voucher date, and the same party has an earlier or same-day exact settlement supporting the rate. Record tax only once. Competing claims do not receive this fallback. Source dates and amounts remain intact.

## Publication and verification

The core command uses a write transaction for the derived tables and a consistent reporting snapshot. It prepares all exports in a temporary directory. On a normal file-replacement error it restores previously replaced files and exits with an error. The ingestion transaction commits separately. A process or storage failure cannot be made atomic across SQLite and multiple files; rerun the core command after an interruption. Use only outputs from an invocation that exited successfully.

The July key is used only for evaluation. Score source/ID/type triples for exceptions. Monetary tolerance is one rupee, counts must agree exactly, and top-five vendor names and order determine that field's score. The evaluator also reports each ranked amount difference. August and September reports have no supplied answer keys. Historical classifications can change when corrections or additional evidence arrive; settlement cutoffs still use voucher dates.
