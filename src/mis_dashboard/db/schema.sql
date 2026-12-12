CREATE TABLE IF NOT EXISTS import_batches (
    batch_id INTEGER PRIMARY KEY,
    source TEXT NOT NULL CHECK (source IN ('sap', 'tally', 'bank', 'opening')),
    file_name TEXT NOT NULL CHECK (trim(file_name) <> ''),
    file_sha256 TEXT NOT NULL CHECK (
        length(file_sha256) = 64 AND file_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    imported_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (source, file_sha256),
    UNIQUE (batch_id, source)
) STRICT;

CREATE TABLE IF NOT EXISTS raw_records (
    source TEXT NOT NULL CHECK (source IN ('sap', 'tally', 'bank')),
    record_id TEXT NOT NULL CHECK (trim(record_id) <> ''),
    batch_id INTEGER NOT NULL,
    record_number INTEGER NOT NULL CHECK (record_number > 0),
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (source, record_id),
    UNIQUE (batch_id, record_number),
    FOREIGN KEY (batch_id, source) REFERENCES import_batches (batch_id, source)
) STRICT;

CREATE TABLE IF NOT EXISTS parties (
    party_id TEXT PRIMARY KEY CHECK (trim(party_id) <> ''),
    party_type TEXT NOT NULL CHECK (party_type IN ('customer', 'vendor')),
    name TEXT NOT NULL CHECK (trim(name) <> '')
) STRICT;

CREATE TABLE IF NOT EXISTS sap_invoices (
    document_no TEXT PRIMARY KEY,
    source TEXT GENERATED ALWAYS AS ('sap') STORED,
    party_id TEXT REFERENCES parties (party_id),
    invoice_type TEXT NOT NULL CHECK (invoice_type IN ('sale', 'purchase')),
    posting_date TEXT NOT NULL CHECK (date(posting_date, '+0 days') IS posting_date),
    due_date TEXT CHECK (due_date IS NULL OR date(due_date, '+0 days') IS due_date),
    reference_key TEXT,
    net_paise INTEGER NOT NULL CHECK (net_paise >= 0),
    gst_paise INTEGER NOT NULL CHECK (gst_paise >= 0),
    gross_paise INTEGER NOT NULL CHECK (gross_paise = net_paise + gst_paise),
    FOREIGN KEY (source, document_no) REFERENCES raw_records (source, record_id)
) STRICT;

CREATE TABLE IF NOT EXISTS tally_vouchers (
    voucher_no TEXT PRIMARY KEY,
    source TEXT GENERATED ALWAYS AS ('tally') STORED,
    party_id TEXT REFERENCES parties (party_id),
    voucher_type TEXT NOT NULL CHECK (voucher_type IN ('receipt', 'payment', 'journal')),
    voucher_date TEXT NOT NULL CHECK (date(voucher_date, '+0 days') IS voucher_date),
    party_ledger TEXT NOT NULL,
    narration TEXT NOT NULL,
    debit_paise INTEGER CHECK (debit_paise > 0),
    credit_paise INTEGER CHECK (credit_paise > 0),
    direction TEXT GENERATED ALWAYS AS (CASE WHEN debit_paise IS NOT NULL THEN 'in' ELSE 'out' END) STORED,
    movement_paise INTEGER GENERATED ALWAYS AS (coalesce(debit_paise, credit_paise)) STORED,
    CHECK ((debit_paise IS NULL) <> (credit_paise IS NULL)),
    CHECK (voucher_type = 'journal'
           OR (voucher_type = 'receipt' AND direction = 'in')
           OR (voucher_type = 'payment' AND direction = 'out')),
    FOREIGN KEY (source, voucher_no) REFERENCES raw_records (source, record_id)
) STRICT;

CREATE TABLE IF NOT EXISTS bank_transactions (
    txn_id TEXT PRIMARY KEY,
    source TEXT GENERATED ALWAYS AS ('bank') STORED,
    party_id TEXT REFERENCES parties (party_id),
    txn_date TEXT NOT NULL CHECK (date(txn_date, '+0 days') IS txn_date),
    value_date TEXT CHECK (value_date IS NULL OR date(value_date, '+0 days') IS value_date),
    description TEXT NOT NULL,
    reference_key TEXT,
    debit_paise INTEGER CHECK (debit_paise > 0),
    credit_paise INTEGER CHECK (credit_paise > 0),
    direction TEXT GENERATED ALWAYS AS (CASE WHEN credit_paise IS NOT NULL THEN 'in' ELSE 'out' END) STORED,
    movement_paise INTEGER GENERATED ALWAYS AS (coalesce(credit_paise, debit_paise)) STORED,
    balance_paise INTEGER NOT NULL,
    CHECK ((debit_paise IS NULL) <> (credit_paise IS NULL)),
    FOREIGN KEY (source, txn_id) REFERENCES raw_records (source, record_id)
) STRICT;

CREATE TABLE IF NOT EXISTS opening_balances (
    as_of TEXT PRIMARY KEY CHECK (date(as_of, '+0 days') IS as_of),
    source TEXT GENERATED ALWAYS AS ('opening') STORED,
    batch_id INTEGER NOT NULL UNIQUE,
    tally_balance_paise INTEGER NOT NULL,
    bank_balance_paise INTEGER NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    FOREIGN KEY (batch_id, source) REFERENCES import_batches (batch_id, source)
) STRICT;

CREATE TABLE IF NOT EXISTS reconciliation_groups (
    group_id TEXT PRIMARY KEY CHECK (trim(group_id) <> '')
) STRICT;

CREATE TABLE IF NOT EXISTS invoice_allocations (
    document_no TEXT NOT NULL REFERENCES sap_invoices (document_no),
    voucher_no TEXT NOT NULL REFERENCES tally_vouchers (voucher_no),
    group_id TEXT NOT NULL REFERENCES reconciliation_groups (group_id),
    match_type TEXT NOT NULL CHECK (match_type IN ('exact', 'fuzzy', 'review')),
    confidence REAL NOT NULL CHECK (confidence BETWEEN 0.0 AND 1.0),
    reason TEXT NOT NULL CHECK (trim(reason) <> ''),
    cash_paise INTEGER CHECK (cash_paise >= 0),
    tds_paise INTEGER CHECK (tds_paise >= 0),
    CHECK (match_type <> 'review' OR (cash_paise IS NULL AND tds_paise IS NULL)),
    PRIMARY KEY (document_no, voucher_no)
) STRICT;

CREATE TABLE IF NOT EXISTS bank_allocations (
    voucher_no TEXT NOT NULL REFERENCES tally_vouchers (voucher_no),
    txn_id TEXT NOT NULL REFERENCES bank_transactions (txn_id),
    group_id TEXT NOT NULL REFERENCES reconciliation_groups (group_id),
    match_type TEXT NOT NULL CHECK (match_type IN ('exact', 'fuzzy', 'review')),
    confidence REAL NOT NULL CHECK (confidence BETWEEN 0.0 AND 1.0),
    reason TEXT NOT NULL CHECK (trim(reason) <> ''),
    allocated_paise INTEGER CHECK (allocated_paise > 0),
    CHECK (match_type <> 'review' OR allocated_paise IS NULL),
    PRIMARY KEY (voucher_no, txn_id)
) STRICT;

CREATE TABLE IF NOT EXISTS exceptions (
    source TEXT NOT NULL,
    record_id TEXT NOT NULL,
    exception_type TEXT NOT NULL CHECK (
        exception_type IN ('unmatched', 'duplicate', 'amount_mismatch', 'needs_review')
    ),
    note TEXT NOT NULL CHECK (trim(note) <> ''),
    PRIMARY KEY (source, record_id),
    FOREIGN KEY (source, record_id) REFERENCES raw_records (source, record_id)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_sap_posting_type ON sap_invoices (posting_date, invoice_type);
CREATE INDEX IF NOT EXISTS idx_sap_party_posting ON sap_invoices (party_id, posting_date);
CREATE INDEX IF NOT EXISTS idx_sap_reference ON sap_invoices (reference_key) WHERE reference_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_tally_direction_amount_date ON tally_vouchers (direction, movement_paise, voucher_date);
CREATE INDEX IF NOT EXISTS idx_tally_party_date ON tally_vouchers (party_id, voucher_date);
CREATE INDEX IF NOT EXISTS idx_tally_voucher_date ON tally_vouchers (voucher_date);
CREATE INDEX IF NOT EXISTS idx_bank_direction_amount_date ON bank_transactions (direction, movement_paise, txn_date);
CREATE INDEX IF NOT EXISTS idx_bank_reference_date ON bank_transactions (reference_key, txn_date)
    WHERE reference_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_bank_txn_date ON bank_transactions (txn_date);
CREATE INDEX IF NOT EXISTS idx_invoice_allocations_voucher ON invoice_allocations (voucher_no);
CREATE INDEX IF NOT EXISTS idx_invoice_allocations_group ON invoice_allocations (group_id);
CREATE INDEX IF NOT EXISTS idx_bank_allocations_txn ON bank_allocations (txn_id);
CREATE INDEX IF NOT EXISTS idx_bank_allocations_group ON bank_allocations (group_id);

CREATE VIEW IF NOT EXISTS confirmed_invoice_allocations AS
    SELECT document_no, voucher_no, group_id, match_type, confidence, reason, cash_paise, tds_paise
    FROM invoice_allocations
    WHERE match_type IN ('exact', 'fuzzy');

CREATE VIEW IF NOT EXISTS confirmed_bank_allocations AS
    SELECT voucher_no, txn_id, group_id, match_type, confidence, reason, allocated_paise
    FROM bank_allocations
    WHERE match_type IN ('exact', 'fuzzy');
