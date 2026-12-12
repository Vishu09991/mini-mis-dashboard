# Mini MIS Dashboard

A construction company sees the same settlement in three places. SAP records the invoice, Tally records cash in the bank book, and the statement records what cleared. This project links those records, explains discrepancies and produces monthly figures for a finance reviewer. The dashboard shows how revenue, purchases and cash flow change over time and which exceptions need investigation.

## Install and run

Use Python 3.11 and SQLite 3.38 or newer. The core uses Python's standard library, including sqlite3, Decimal and difflib. Setuptools builds the package. Streamlit with Vega-Lite charts is the optional dashboard.

From the repository root in PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
$env:Path = "$PWD\.venv\Scripts;$env:Path"
run --input data --output output/review
```

The required command is `run --input <folder> --output <folder>`. Supply `sap_invoices.csv`, `tally_vouchers.csv` and `bank_statement.csv`. An optional `opening_balances.json` enables the first-line balance check. The installed core runs offline. For an offline install, build a wheel on a prepared machine and install it in the fresh environment using `python -m pip install --no-index --no-deps <wheel-path>`. On Linux or macOS use `python3.11` and the environment’s `bin/` directory.

```text
SAP / Tally / bank CSVs → ingestion → SQLite → reconciliation → exceptions and monthly MIS
                                                                    ↓
                                                  CSV and JSON exports → dashboard
```

| File | Reviewer’s question |
|---|---|
| `matches.csv` | Which two records are linked? Each row includes both endpoints, group, match type, confidence and reason. |
| `exceptions.csv` | Which source record needs action, and why? Each flagged record has one type and investigation note. |
| `mis_summary.json` | What happened each month? Includes revenue, expenses, cash flow, closing balance, outstanding invoices, top-five vendors and unreconciled bank movements. |

For the dashboard, install its extra once. Point it at the **working output folder** so it can join exceptions to their dates using the matching SQLite database.

```powershell
.\.venv\Scripts\python.exe -m pip install ".[dashboard]"
.\.venv\Scripts\python.exe -m streamlit run src/mis_dashboard/dashboard/app.py -- --output output/review
```

## Matching and financial assumptions

1. Screen a later Tally voucher as a duplicate when its direction, amount, ledger and narration repeat within three days and only one compatible bank movement supports the pair. Preserve both source rows.
2. Match invoice references with party, date, direction and expected cash. When references vary or are missing, compare normalized name tokens, abbreviations, supported ledger aliases and remaining cash. This keeps equal amounts from unrelated parties separate.
3. Test TDS of 0%, 0.1%, 1%, 2% and 10% on the net invoice value. Round each candidate deduction to whole rupees, half up. Store cash and supported TDS separately in integer paise. Allocate installments against remaining capacity. Try named invoice groups and bounded same-party combinations for pooled payments.
4. Match Tally debits and bank credits as inflows, and the opposite sides as outflows. Use identity evidence and date windows of seven days, or fourteen for cheques. Try single movements, group sums and reference-backed groups. Monthly Journals can cover several same-category bank lines. Record supported small discrepancies against the voucher. Ambiguous allocations go to review and consume no money.
5. Calculate revenue, expenses and ranked vendor purchases before GST by SAP posting month. Calculate cash flow from bank credits less debits and take the last stated balance through month-end. Keep pre-period open invoices. An invoice contributes its **full gross** to outstanding until confirmed voucher cash plus verified TDS covers gross by cutoff.
6. A month ends immediately before the first day of the next month. Count that month’s bank lines without a confirmed book link by cutoff and sum their absolute movements. For link evaluation, SAP–Tally follows the voucher month and Tally–bank qualifies if either endpoint falls in the month. Exception precedence is duplicate, amount mismatch, needs review, then unmatched. Unpaid invoices alone do not trigger an exception.

## Optional AI rules

`run --input <folder> --output <folder> --rules <rules.md>` adds `standard_records.csv`, one row per source ID. On a cache miss, the compiler sends the supplied rules text and the rule-language specification to OpenAI Chat Completions. Only use rules approved for transmission. Supply `OPENAI_API_KEY` via the process environment and optionally set `$env:MIS_RULE_MODEL = "gpt-4.1-mini"` (the default). Financial rows and fixtures stay local.

The compiler validates a JSON plan and stores it under the rules file’s SHA-256 hash in the output folder. The local executor applies source mappings, comparisons, keyword and boolean conditions, ordered categories, reference templates and flags. A changed file selects a new plan. Row provenance records the rules and evidence used. An uncached run without credentials reports the missing key. The private reviewed sample plan is used only for offline evaluation.

## Verification

Run from the project root after installation. The bonus evaluation command reads the private four-file submission bundle prepared separately from the source repository.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts/evaluate_core.py --db output/review/mis_dashboard.sqlite3 --output output/review --key data/answer_key_july --month 2026-07
.\.venv\Scripts\python.exe scripts/evaluate_bonus.py --expected data/bonus/expected_july_standard_records.csv --generated output/final_submission/standard_records.csv --month 2026-07
```

| July development check | Measured result |
|---|---|
| Reconciliation | 591/591 links, 40/40 |
| Exceptions | 5/5 records and types, 20/20 |
| Monthly MIS | 9/9 fields, 30/30 |
| Combined core | 90/90 |
| Offline bonus executor | 874/874 July rows match across all nine fields using a **manually transcribed, reviewed sample plan**. The full export has 2,945 rows. |

The final suite passed 74 tests. A fresh Python 3.11 environment ran the installed core command twice with only the three CSVs and produced identical exports. The uncached compiler integration was tested using mocked API responses. Live compilation and hidden October accuracy are unverified. The bounded group search can miss larger ambiguous settlements. Single-company SQLite operation and in-memory candidate scans limit scale.

See [Database design and scaling](DESIGN_NOTE.md) and the [recording walkthrough](docs/recording.md).
