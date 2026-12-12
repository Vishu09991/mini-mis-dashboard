# Mini MIS Dashboard development guidelines

## 1. Objective and source precedence

- Build an original, reliable and explainable system that ingests SAP invoices, Tally vouchers and bank statements, reconciles them, detects exceptions, computes monthly MIS figures and presents them in a dashboard. Prioritize accuracy on unseen October 2026 data over visual complexity.
- Read `Zenalyst_Take-home_Mini_MIS_Dashboard.pdf` and `data/README.md` before implementing. Apply the updated data README wherever it corrects or clarifies the brief, including its corrected SAP document numbers.
- The supplied data covers July through September 2026, with earlier SAP invoices still open on July 1. The scoring run receives July through October and evaluates October. Keep reporting periods data-driven and preserve earlier records needed for carry-forward and cross-month matching.

## 2. Originality and academic integrity

- Develop independently from the requirements and supplied data. Do not search for other candidates' work or copy an existing GitHub project or third-party assignment solution.
- Use the July answer key solely for output contract checks, testing and evaluation. Keep it out of runtime inputs. Never hardcode transaction IDs, expected answers or data-specific exceptions to boost evaluation scores.
- Attribute external code and respect its license. Maintain genuine development history and document important decisions. Do not attempt to manipulate plagiarism or AI-detection tools.

## 3. Preferred stack

- Start with Python 3.11, Pandas where useful for exploration or processing, SQLite for relational persistence, and SQLAlchemy where it simplifies database operations.
- Prefer RapidFuzz for fuzzy matching, Streamlit for the dashboard, Plotly for charts and Pytest for tests. Revisit these choices after dataset analysis. Use Docker if it improves reproducibility and consider an LLM-based structured rule engine for the optional bonus.
- On this Windows machine, use `py -3.11` when the `python` alias is unavailable in the restricted shell. Keep dependencies and architecture minimal.

## 4. Engineering standards

- Separate ingestion and normalization, persistence, reconciliation, MIS calculation, export and presentation. Prefer small, readable modules, descriptive names and straightforward implementations. Use type hints where useful and comment on non-obvious business rules.
- Validate input structure and values. Give actionable errors with the file and field or row context where practical. Never silently swallow exceptions.
- Configure input and output paths, thresholds and tolerances outside business logic. Use stable ordering and deterministic tie handling. Verify that repeated executions produce equivalent results.

## 5. Financial accuracy and monthly MIS

- Use `Decimal` or integer paise for exact monetary arithmetic. Handle Indian digit grouping. Preserve identifiers as strings and parse each source's dates explicitly.
- Tally debits are inflows and credits are outflows. Bank credits are inflows and debits are outflows. Allow for date differences across sources and for Journal vouchers that hit the bank account.
- Use SAP net amounts before GST for monthly `revenue` (sales), `expenses` (purchases) and `top_5_vendors` (purchases grouped by SAP vendor name and ranked highest first). Calculate `net_cash_flow` from bank credits minus debits, and take `closing_bank_balance` from the last bank line of the month.
- Handle GST, TDS on the net base, applicable rate and rounding, partial settlements and grouped payments. An invoice is fully settled when Tally allocations through month end cover the amount due net of TDS. Until then, include its full gross amount in `receivables_outstanding` or `payables_outstanding`, including eligible carry-forward invoices. Unpaid status alone does not make an invoice an exception.
- Compute `unreconciled_count` from bank lines without a book link at month end and `unreconciled_amount` from the sum of their absolute amounts. Report money in rupees rounded to two decimals. Use the date source prescribed for each figure and document assumptions for unspecified edge cases.

## 6. Reconciliation and exceptions

- Trace invoices through SAP-to-Tally and Tally-to-bank links. Each exported row represents one pair at one of those two stages. Support one-to-one, one-to-many and many-to-many settlements, including a single Journal voucher covering several bank lines.
- Match in deterministic passes. Resolve strong reference, amount and party evidence first. Use corroborating party, reference, TDS-adjusted amount and date evidence for weaker candidates. Never match on amount alone.
- Track remaining amounts and allocations so later passes can complete legitimate partial settlements without reusing allocated money. Record the reason, confidence and type for every link. Mark genuine ambiguity for review and leave uncertain allocations unresolved.
- Follow the README's July convention when evaluating links: include SAP-to-Tally pairs whose voucher is dated in July and Tally-to-bank pairs where either side is dated in July. Apply the same convention to other reporting months.
- Report at most one exception per record, using the most specific applicable type and an actionable note. Report `amount_mismatch` on the Tally voucher and `duplicate` on the later copy. Preserve genuine Tally-to-bank activity that has no corresponding SAP invoice.

## 7. Persistence

- Design relational tables around the business entities. Preserve raw records and source identifiers, then store normalized records separately from reconciliation links and derived results.
- Use appropriate primary keys, foreign keys, uniqueness constraints and indexes. Keep imports idempotent and transactional. Preserve evidence of genuine source duplicates while preventing repeat imports from adding another copy.
- Make results reproducible from source data, configuration and rules. Document relevant transaction boundaries and index choices.

## 8. Testing and evaluation

- Add appropriate automated tests for every implemented module. Cover input validation, date parsing, amount normalization and precision, debit and credit direction, idempotent ingestion, exact and fuzzy matching, TDS, partial and grouped payments, duplicates, ambiguity, month-end boundaries, MIS calculations, exact output schemas and repeated execution.
- Use small synthetic fixtures for edge cases and the July answer key for local evaluation. Measure and report precision, recall and F1 for reconciliation links and exceptions. Compare links as unordered record pairs, ignore `match_id` for scoring, apply the brief's neutral treatment of `review` links and compare exceptions by source, record ID and type.
- Compare the July MIS against the answer key using the brief's INR 1 tolerance for numeric figures and its exact vendor membership and order requirement for `top_5_vendors`. Report only measured scores and describe the evaluation coverage and any failures.

## 9. CLI, exports and dashboard

- Support `run --input <folder> --output <folder>` as a one-command entry point on a clean machine. Resolve the supplied inputs and opening balances from the input location. Keep the output location configurable.
- `matches.csv` columns, in order: `match_id,left_source,left_id,right_source,right_id,match_type,confidence,reason`. Use `sap`, `tally` and `bank` for sources and `Document No`, `Voucher No` and `Txn ID` for their IDs. Use `exact`, `fuzzy` or `review` for `match_type` and a confidence from 0 to 1. Share a stable `match_id` within a defined reconciliation group.
- `exceptions.csv` columns, in order: `source,record_id,exception_type,note`. Use `unmatched`, `duplicate`, `amount_mismatch` or `needs_review`.
- `mis_summary.json` is keyed by month (`YYYY-MM`). Each entry uses `revenue`, `expenses`, `net_cash_flow`, `closing_bank_balance`, `receivables_outstanding`, `payables_outstanding`, `top_5_vendors`, `unreconciled_count` and `unreconciled_amount`. Vendor entries use `vendor` and `net_amount`.
- Show MIS figures, monthly trends and exceptions with a month filter. Have the dashboard consume the same calculated results as the exports.
- If the bonus is approved, support `--rules <rules file>` and produce `standard_records.csv` with one row per source record. Its ordered columns are `source,source_id,txn_date,party_id,direction,amount,category,reference,flags`. Use `YYYY-MM-DD` dates, SAP party IDs or blank, `in` or `out` directions, positive two-decimal amounts and sorted, semicolon-separated flags.
- Compile natural-language rules into a reviewable representation and apply it deterministically. Flag unclear or conflicting rules, track rule versions and provenance, and reprocess consistently when rules change. Use the sample rules and expected July records for testing, with unseen rule files as the generalization target.

## 10. Confidentiality and security

- Keep the original brief, `data/`, `backups/` and generated financial outputs out of public version control. Never publish confidential assignment materials or datasets.
- Read API keys from environment variables and never commit credentials. Obtain explicit user authorization before sending financial records to external APIs. Obtain the user's approval before pushing to GitHub.
- Keep submission outputs and any recording that exposes financial data private. Use the authorized submission channel for materials intended for the evaluators.

## 11. Phase workflow

1. Explain the proposed implementation.
2. Implement only the approved scope.
3. Run the relevant automated tests.
4. Report actual results, including any checks that could not run.
5. Explain important technical decisions.
6. Identify limitations and unresolved issues.
7. Stop before beginning the next phase.

Keep changes focused. For ambiguous business cases, reconcile the brief with the updated README first, then document the chosen interpretation and the reason for it.

## 12. Learning and interview preparation

- At the end of each development phase, explain in beginner-friendly terms what was built, the purpose of each important file and the business logic behind it.
- Cover important algorithms and their complexity, alternatives and trade-offs, likely interview questions and a simple worked example. Explain why any complicated code is needed. The project owner should be able to explain and modify the solution during the review.

## 13. Documentation and submission

- Maintain documentation for architecture, database design, matching rules, financial assumptions, installation and one-command execution, test methodology, limitations and scalability. Record unresolved conventions, such as how groups are identified across stages or how month-end cases are handled when the sources give no rule.
- Prepare a design note of one page or less explaining the schema, index choices and what would change to serve 50 clients processing one million transactions each per month.
- For the final submission, prepare the project repository link, project README, design note, July through September output files and a screen recording of up to five minutes. Obtain approval before sharing or pushing.
