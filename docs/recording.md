# Five-minute recording script

Target length **4 minutes 35 seconds**. Record from the project root with the core and dashboard extra installed as in the README. Use a private recording and the authorized reviewer channel. Keep the working database alongside the exports in `output/review`. Have the terminal and browser ready.

**0:00–0:25 · Introduce the problem.** “SAP tells us what was invoiced. Tally tells us what was booked, and the bank tells us what cleared. I’ll follow the links between them and show the month-end figures a finance reviewer can use.”

**0:25–1:05 · Run the installed command.** Show the three source counts and the successful publication line. If the output folder already exists, explain that identical rows are skipped on reimport.

```powershell
$env:Path = "$PWD\.venv\Scripts;$env:Path"
run --input data --output output/review
```

**1:05–1:50 · Inspect the outputs.** Show the two ends of a link and its reason. Show one exception and the note explaining what to check. Show a month in the MIS file and point out the closing bank balance. These are private financial outputs.

```powershell
Import-Csv output/review/matches.csv | Select-Object -First 1 | Format-List
Import-Csv output/review/exceptions.csv | Select-Object -First 1 | Format-List
(Get-Content -Raw output/review/mis_summary.json | ConvertFrom-Json).'2026-07' | Format-List
```

**1:50–2:20 · Score July.** “The verifier compares the export with the supplied July key. It recovered 591 links, five exceptions and all nine MIS fields. That gives 90/90 on the July financial checks. October has a separate hidden key.”

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_core.py --db output/review/mis_dashboard.sqlite3 --output output/review --key data/answer_key_july --month 2026-07
```

**2:20–3:50 · Open the dashboard.** Open the local address printed by Streamlit. Select July, point to revenue, outstanding receivables and closing bank balance. Hover a trend bar for the exact amount, then show the top-five vendors and an exception note. Switch to September and show the rankings and exception list updating. “A July invoice can remain fully outstanding even after a partial payment. The voucher date determines when settlement enters the month-end report.”

```powershell
.\.venv\Scripts\python.exe -m streamlit run src/mis_dashboard/dashboard/app.py -- --output output/review
```

**3:50–4:35 · Explain the bonus and finish.** In a second terminal at the project root, run the offline comparison below. “For new rules, an LLM compiles the text to validated JSON. Python applies that plan locally and saves a trace. The manually transcribed, reviewed plan produced 2,945 records and matched all nine fields on all 874 July rows. The API request and error paths were tested with mocks. Live rule interpretation and October performance remain unverified.”

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_bonus.py --expected data/bonus/expected_july_standard_records.csv --generated output/final_submission/standard_records.csv --month 2026-07
```
