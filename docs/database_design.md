# Database design

## Entity relationships

```mermaid
erDiagram
    IMPORT_BATCHES ||--o{ RAW_RECORDS : records
    IMPORT_BATCHES ||--o| OPENING_BALANCES : backs
    RAW_RECORDS ||--o| SAP_INVOICES : normalizes
    RAW_RECORDS ||--o| TALLY_VOUCHERS : normalizes
    RAW_RECORDS ||--o| BANK_TRANSACTIONS : normalizes
    PARTIES o|--o{ SAP_INVOICES : identifies
    PARTIES o|--o{ TALLY_VOUCHERS : identifies
    PARTIES o|--o{ BANK_TRANSACTIONS : identifies
    SAP_INVOICES ||--o{ INVOICE_ALLOCATIONS : settles
    TALLY_VOUCHERS ||--o{ INVOICE_ALLOCATIONS : allocates
    TALLY_VOUCHERS ||--o{ BANK_ALLOCATIONS : allocates
    BANK_TRANSACTIONS ||--o{ BANK_ALLOCATIONS : records
    RECONCILIATION_GROUPS ||--o{ INVOICE_ALLOCATIONS : groups
    RECONCILIATION_GROUPS ||--o{ BANK_ALLOCATIONS : groups
    RAW_RECORDS ||--o| EXCEPTIONS : flags
```

Each raw row belongs to exactly one source and can have a normalized row only in the corresponding table. The three optional links in the diagram represent mutually exclusive source types.

## Tables and constraints

| Table | Purpose and key | Foreign keys and uniqueness |
|---|---|---|
| `import_batches` | File provenance, digest and import time. Integer primary key `batch_id`. | Unique `(source, file_sha256)` detects repeated files. Unique `(batch_id, source)` supports source-checked child keys. |
| `raw_records` | Original field strings in a JSON payload, with a one-based source record number. Primary key `(source, record_id)`. | `(batch_id, source)` references the source-specific batch. `(batch_id, record_number)` is unique and preserves original order. |
| `parties` | SAP directory of customer and vendor IDs and names. Primary key `party_id`. | Party type is constrained. Names are text and may be shared. |
| `sap_invoices` | Posting/due date, type, normalized reference and net/GST/gross amounts. Primary key `document_no`. | `(source, document_no)` references the SAP raw record. Party FK may be null. Gross equals net plus GST. |
| `tally_vouchers` | Voucher date/type, ledger, narration and movement. Primary key `voucher_no`. | `(source, voucher_no)` references the Tally raw record. Party FK may be null. Exactly one positive debit/credit value. Receipts are inflows and payments outflows. |
| `bank_transactions` | Transaction/value date, description, normalized reference, movement and statement balance. Primary key `txn_id`. | `(source, txn_id)` references the bank raw record. Party FK may be null. Exactly one positive debit/credit value. |
| `opening_balances` | Bank and book starting positions as of a date, plus the original JSON payload. Primary key `as_of`. | Unique `batch_id` and source-checked FK to the opening file batch. One pair of balances per effective date for the assignment account. |
| `reconciliation_groups` | Stable text `group_id` shared by related invoice and bank edges. | Group membership is via foreign keys from both allocation tables. |
| `invoice_allocations` | SAP–Tally pairs with reason, confidence, match type and separate cash/TDS amounts. Primary key `(document_no, voucher_no)`. | Both endpoints and the group are foreign keys. The pair occurs once even across groups. |
| `bank_allocations` | Tally–bank pairs with the same evidence fields and a bank movement allocation. Primary key `(voucher_no, txn_id)`. | Both endpoints and the group are foreign keys. The pair occurs once even across groups. |
| `exceptions` | One actionable exception per source record. Primary key `(source, record_id)`. | References the raw record. Allowed types are `unmatched`, `duplicate`, `amount_mismatch` and `needs_review`. The four columns map directly to the export. |

Identifiers are stored as text, including leading zeros. Calendar dates use canonical ISO `YYYY-MM-DD`. Raw records preserve field values, with the original file and digest providing byte-level provenance. Nullable party IDs distinguish unresolved parties and non-party movements from known SAP parties. Ingestion validates party type against the SAP invoice type where a party is known.

## Amounts and allocations

Strict SQLite tables store money as signed or unsigned integer paise as appropriate. Use Decimal during source conversion, preserving raw strings. SQLite-generated movement and direction fields are derived from the original debit or credit side after conversion: Tally debit and bank credit are inflows. Opening and bank running balances can be negative. Confidence uses REAL solely for the nonmonetary 0–1 score.

Each allocation row represents a pair. Primary keys constrain the pair, so either endpoint can still occur in many rows. Both tables allow an unknown allocation amount. Invoice rows separate cash and TDS, while bank rows only allocate cash. The schema rejects any monetary allocation on `review` rows. Confirmed views expose only `exact` or `fuzzy` pairs. A confirmed pair with a null amount is evidence of a relationship. It cannot settle an outstanding invoice or consume a known balance until its allocation is resolved.

A group can connect two installments, a pooled payment or a Journal with 81 bank lines. Each group may contain links at both stages. There is no direct SAP–bank allocation. A recorded duplicate retains its distinct voucher ID and can be flagged separately. The exception detector leaves a simply unpaid invoice unflagged and attaches an amount mismatch to the Tally record.

### Write-side safeguards

In one writer transaction, re-read confirmed known allocations and check capacity before publishing each proposed group. Cash allocated to invoices must fit each voucher's cash movement. Cash allocated to bank lines must fit each voucher and bank line independently. For each invoice, attributable cash plus verified TDS cannot exceed gross. The reconciliation writer enforces these limits across the rows in each layer. The same voucher cash can be traced at both stages. Keep stage totals separate to avoid counting it twice. If a mismatch can be linked but the allocated amount is unresolved, record the reason and retain a null amount. Review proposals carry no allocated money and do not enter confirmed totals.

## Indexes

| Index columns | Use |
|---|---|
| SAP `(posting_date, invoice_type)` | Monthly revenue and purchase scans by posting date. |
| SAP `(party_id, posting_date)` | Party-scoped candidates and dated invoice lookup. |
| SAP `(reference_key)` | Exact normalized-reference lookup for populated values. Multiple rows may share a reference. |
| Tally `(direction, movement_paise, voucher_date)` and bank `(direction, movement_paise, txn_date)` | Narrow by direction and amount before scanning a candidate date window. |
| Tally `(party_id, voucher_date)` | Find vouchers in a resolved party's time window. |
| Tally `(voucher_date)` and bank `(txn_date)` | Cutoffs and month selection. The final bank line also uses raw statement order. |
| Bank `(reference_key, txn_date)` | Find populated bank or cheque reference candidates within dates. |
| Invoice allocations `(voucher_no)` and bank allocations `(txn_id)` | Reverse lookup and capacity checks. Primary key indexes already lead with the other endpoint. |
| Both allocation tables `(group_id)` | Find and explain all links in a group without scanning all pairs. |

The primary and unique keys also index source identity, import digest and raw row order. Check plans on representative imports before adding more indexes. Memo and narration token indexing can wait until the reference extraction design is known.

## Idempotency and transactions

Every application connection enables SQLite foreign keys. The initializer applies the baseline inside an explicit transaction and accepts repeating the same schema version without erasing data. Future schema changes need migrations. The connection uses explicit transactions, so use `transaction()` for multi-statement writes. Bind record values as parameters.

Ingestion identifies file versions by source and digest and preserves one normalized row per source ID. Preserve the first accepted raw identity and order. Detect changed content under an existing ID and require an explicit import policy instead of silently replacing it. Separate imports from derived data. After additional or changed input is accepted, rebuild groups, allocations and exceptions from a consistent set of source records, ordered inputs, algorithm version and chosen configuration. Replace the derived tables' contents together in one transaction. Clear dependent allocations before removing old groups. Keep provenance digests and record the future matching configuration with run artifacts for reproducibility.

## Month-end reporting

- Sum monthly sales and purchases on SAP posting date and use vendor net purchases for the ranked vendor list. Preserve pre-July invoices for outstanding calculations.
- Use confirmed invoice allocations on Tally voucher dates through the month end. Recognize full settlement only when dated cash covers the amount due after verified TDS. Until then, carry the invoice's full gross amount in receivables or payables. Later vouchers cannot settle a prior month's MIS.
- Use bank transaction dates to calculate monthly cash movement and select the final statement balance. Use the preserved statement sequence for same-day ties. If overlapping statement files are introduced, define their ordering before relying on same-day balances.
- Publish SAP–Tally links in the month of the voucher. Include a Tally–bank pair if either side is in the export month. That export rule is separate from month-end unreconciled amounts and counts. A bank line booked in Tally after cutoff remains unreconciled at that cutoff. Its unsettled value must use the absolute bank movement.

## Initial scale and interview example

One SQLite file covers the assignment company and account. At 50 clients and one million transactions each per month, start by measuring import throughput, candidate-block skew, database size and query latency. Consider a server database with tenant-scoped keys and constraints, account/month partitioning, incremental batches, durable jobs and independently runnable reporting reads. Use blocking on reference, party, direction and dates before any grouped search. Single-key lookups and index-backed range queries keep work tied to the candidate set. Group subset search can grow exponentially, so bound candidates and defer ambiguous cases to review.

For a synthetic example, an invoice for 10,000 paise can have two voucher links carrying 4,000 and 5,500 paise of cash plus 500 paise of verified TDS. Each link records its own portion. A second allocation table can trace the vouchers to bank movements. Ask which table stores each portion, how to stop counting it twice and why July outstanding must ignore an August voucher. A single foreign key from invoice to voucher would make installments and combined payments hard to represent. The two pair tables keep each amount and reason visible.
