"""Launch with Streamlit from the project root."""
import argparse
from decimal import Decimal
from html import escape
from pathlib import Path
import sqlite3

import streamlit as st

from mis_dashboard.dashboard.data import (
    METRICS, format_inr, load_monthly_exceptions, load_summary, month_label,
)


TRENDS = ("revenue", "expenses", "net_cash_flow")


def render_metrics(report):
    cards = []
    for key, label in METRICS:
        value = report[key]
        amount = f"{value:,}" if key == "unreconciled_count" else format_inr(value)
        style = " mis-negative" if value < 0 else ""
        cards.append(
            f'<div class="mis-card" role="listitem"><div class="mis-label">{label}</div>'
            f'<div class="mis-value{style}">{amount}</div></div>'
        )
    st.html('<div class="mis-kpis" role="list" aria-label="Financial metrics">' + "".join(cards) + "</div>")


def trend_chart(summary, months):
    labels = dict(METRICS)
    series = [labels[key] for key in TRENDS]
    rows = [
        {"month": month_label(month), "metric": labels[key],
         "crore": float(Decimal(summary[month][key]) / 10_000_000),
         "exact": format_inr(summary[month][key])}
        for month in months
        for key in TRENDS
    ]
    return {
        "description": "Revenue, expenses and net cash flow by reporting month.",
        "data": {"values": rows},
        "height": 240,
        "mark": {"type": "bar", "cornerRadiusEnd": 2},
        "encoding": {
            "x": {"field": "month", "type": "nominal", "sort": [month_label(month) for month in months],
                  "scale": {"paddingInner": 0.38},
                  "axis": {"title": None, "labelAngle": 0, "labelLimit": 85}},
            "xOffset": {"field": "metric", "type": "nominal", "sort": series},
            "y": {"field": "crore", "type": "quantitative", "axis": {"title": "₹ crore", "format": "~g"}},
            "color": {"field": "metric", "type": "nominal", "title": None, "sort": series,
                      "scale": {"domain": series, "range": ["#115E59", "#8AA39F", "#0D9488"]},
                      "legend": {"orient": "top", "symbolType": "square", "columns": 3, "labelLimit": 110}},
            "tooltip": [
                {"field": "month", "type": "nominal", "title": "Month"},
                {"field": "metric", "type": "nominal", "title": "Metric"},
                {"field": "exact", "type": "nominal", "title": "Amount"},
            ],
        },
        "config": {
            "view": {"stroke": None},
            "axis": {"gridColor": "#DFE7E4", "domainColor": "#AABCB7", "tickColor": "#AABCB7",
                     "labelColor": "#455D58", "titleColor": "#455D58", "labelFontSize": 11},
            "legend": {"labelColor": "#172B29", "labelFontSize": 11},
        },
    }


def render_table(title, headers, rows, variant):
    head = "".join(f'<th scope="col">{escape(name)}</th>' for name in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    st.html(
        f'<div class="mis-table-shell"><table class="mis-table mis-{variant}" aria-label="{title}">'
        f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
    )


def main(folder: Path, database: Path | None) -> None:
    st.set_page_config(page_title="MIS Dashboard", layout="wide")
    st.html(Path(__file__).with_name("style.css"))
    st.html(
        '<header class="mis-header"><div><h1>MIS Dashboard</h1>'
        '<p>Financial Overview</p></div><p class="mis-sources">SAP · Tally · Bank Statement</p></header>'
    )
    try:
        summary = load_summary(folder)
    except (OSError, ValueError):
        st.error("Could not read mis_summary.json. Run the core pipeline and point the dashboard at its output folder.")
        return
    if not summary:
        st.info("No reporting months are available in mis_summary.json.")
        return

    months = sorted(summary)
    with st.container(key="period"):
        month = st.selectbox("Reporting period", months, index=len(months) - 1, format_func=month_label)
    selected = summary[month]
    render_metrics(selected)

    st.subheader("Monthly financial trends")
    with st.container(border=True):
        st.vega_lite_chart(trend_chart(summary, months), theme=None, width="stretch")

    st.subheader("Top five vendors")
    vendors = selected["top_5_vendors"]
    if vendors:
        render_table(
            "Top five vendors", ("Rank", "Vendor", "Net purchases"),
            [(rank, row["vendor"], format_inr(row["net_amount"])) for rank, row in enumerate(vendors, 1)],
            "vendors",
        )
    else:
        st.info("No vendor purchases are available for this month.")

    st.subheader("Reconciliation exceptions")
    try:
        exceptions = load_monthly_exceptions(folder, database).get(month, [])
    except (OSError, ValueError, sqlite3.Error):
        st.warning("Exceptions are unavailable. Provide exceptions.csv and the SQLite database from the same pipeline run.")
    else:
        if exceptions:
            labels = {"sap": "SAP", "tally": "Tally", "bank": "Bank"}
            render_table(
                "Reconciliation exceptions", ("Source", "Record ID", "Exception type", "Note"),
                [(labels[row["source"]], row["record_id"], row["exception_type"].replace("_", " ").capitalize(),
                  row["note"]) for row in exceptions],
                "exceptions",
            )
        else:
            st.info("No reconciliation exceptions for this month.")

    st.html('<footer class="mis-footer">Mini MIS Dashboard · Internship assignment</footer>')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("output"), help="Core pipeline output directory")
    parser.add_argument("--db", type=Path, help="SQLite database from the same run (default: in the output folder)")
    args = parser.parse_args()
    main(args.output, args.db)
