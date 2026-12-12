# Mini MIS Dashboard · Database design

### Trace a settlement

A voucher can pay several invoices and an invoice can be paid in installments. SQLite therefore stores two sets of edges. `invoice_allocations` links SAP documents to Tally vouchers and separates cash from TDS. `bank_allocations` links vouchers to statement movements. Each edge has a composite primary key for its two endpoints, foreign keys to both source rows and a reconciliation group, plus a reason and confidence. Review edges carry no allocation. Capacity is checked independently at each stage before the derived tables are replaced in a writer transaction.

### Preserve the sources

`import_batches` is unique by source and file digest. `raw_records` retains the original field strings and row order, keyed by source and original ID. Each normalized invoice, voucher or bank row uses its source ID as primary key and points back to the raw row. `parties` is keyed by SAP party ID. `opening_balances` retains optional opening positions. `exceptions` holds one finding per source and ID. All monetary columns use integer paise. Reimporting identical records skips them. Changed payloads under an existing ID fail the ingestion transaction, while distinct IDs for business duplicates survive.

### Index the lookup paths

| Lookup | Implemented SQLite indexes |
|---|---|
| Invoices for a party or reference | `idx_sap_party_posting` on party and posting date. `idx_sap_reference` indexes populated reference keys. |
| Cash candidates | `idx_tally_direction_amount_date` and `idx_bank_direction_amount_date` put direction and exact movement before the date range. |
| Trace an allocation backwards | `idx_invoice_allocations_voucher` and `idx_bank_allocations_txn` cover the second endpoint. Each pair’s primary key covers the first. Group indexes retrieve related edges. |

### At 50 clients × 10 lakh transactions per month

Five crore movements per month would change the execution model. Move persistence to PostgreSQL with tenant-scoped keys, foreign keys and row-level access controls. Partition large movement tables by posting period and index tenant, account and date within each partition. Keep tenant-wide source identity in an ingestion registry so a replay across partitions cannot insert a second copy.

Ingest new batches incrementally. Queue affected accounts and periods, including open earlier invoices and adjacent clearance windows. Background workers would retrieve candidates by indexed reference, party, amount and date before running bounded group searches. Serialize competing allocations per account, recheck remaining capacity inside the transaction, then publish reports from a committed version. Test partition pruning, skew and sustained throughput before sizing workers. This is a proposed design for that volume.
