# Application flow

The installed `run` command owns the local SQLite connection and coordinates the pipeline. Source IDs are strings throughout. Amounts are integer paise until export.

| Stage | Reads | Writes |
|---|---|---|
| Ingestion | Three CSVs and optional opening balances | File digests, original field strings, canonical parties and normalized rows in one transaction |
| Reconciliation | Normalized rows in original date order, with source order for voucher ties | Groups and two layers of allocation edges, with reasons and capacity checks |
| Exceptions and MIS | Reconciliation evidence, dated allocations and normalized amounts | One finding per flagged source record and a summary for each reporting month |
| Publication | Results from the same derived-data transaction | Staged CSV and JSON exports, restored on ordinary replacement failure |
| Dashboard | Monthly JSON, exception CSV and read-only SQLite dates | A month selector, KPIs, trend chart, vendor ranking and exception table |

The source import commits before the derived-data rebuild. If a later write is interrupted, rerun the command on the same inputs. Filesystem publication and SQLite commit are separate operations.

An optional rules file adds a compiler before ingestion and a deterministic standard-record export during publication. The compiler accepts rule text and a fixed schema. The executor reads local records and validated rules. Evaluation scripts compare completed exports to private fixtures outside the production pipeline.
