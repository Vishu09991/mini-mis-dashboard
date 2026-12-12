"""Calculate month-end MIS using half-open intervals and exact integer paise."""
from decimal import Decimal


def next_month(month):
    year, number = map(int, month.split("-"))
    return f"{year + (number == 12):04d}-{number % 12 + 1:02d}"


def reporting_months(db):
    opening = db.execute("SELECT min(as_of) FROM opening_balances").fetchone()[0]
    cash_dates = db.execute("""SELECT min(d),max(d) FROM (
        SELECT txn_date AS d FROM bank_transactions UNION ALL SELECT voucher_date FROM tally_vouchers)""").fetchone()
    invoice_dates = db.execute("SELECT min(posting_date),max(posting_date) FROM sap_invoices").fetchone()
    start = min((d for d in (opening,cash_dates[0]) if d),default=invoice_dates[0])
    end = max((d for d in (start,cash_dates[1],invoice_dates[1]) if d),default=None)
    if start:
        month = start[:7]
        while month <= end[:7]:
            yield month
            month = next_month(month)


def rupees(paise):
    return Decimal(paise).scaleb(-2)


def calculate(db):
    result = {}
    for month in reporting_months(db):
        start, stop = month + "-01", next_month(month) + "-01"
        activity = dict(db.execute("""SELECT invoice_type,sum(net_paise) FROM sap_invoices
            WHERE posting_date>=? AND posting_date<? GROUP BY invoice_type""",(start,stop)))
        vendors = db.execute("""SELECT p.name,sum(i.net_paise) AS total FROM sap_invoices i
            JOIN parties p ON p.party_id=i.party_id WHERE i.invoice_type='purchase'
            AND i.posting_date>=? AND i.posting_date<? GROUP BY p.party_id
            ORDER BY total DESC,p.name COLLATE BINARY,p.party_id LIMIT 5""",(start,stop))
        cash_flow = db.execute("""SELECT coalesce(sum(coalesce(credit_paise,0)-coalesce(debit_paise,0)),0)
            FROM bank_transactions WHERE txn_date>=? AND txn_date<?""",(start,stop)).fetchone()[0]
        closing = db.execute("""SELECT b.balance_paise FROM bank_transactions b JOIN raw_records r
            ON r.source='bank' AND r.record_id=b.txn_id WHERE b.txn_date<?
            ORDER BY b.txn_date DESC,r.batch_id DESC,r.record_number DESC LIMIT 1""",(stop,)).fetchone()
        if closing is None:
            closing = db.execute("""SELECT bank_balance_paise FROM opening_balances WHERE as_of<?
                                    ORDER BY as_of DESC LIMIT 1""",(stop,)).fetchone()
        if closing is None:
            raise ValueError(f"No statement or opening balance supports a closing balance for {month}")
        outstanding = dict(db.execute("""WITH settled AS (
            SELECT a.document_no,sum(coalesce(a.cash_paise,0)+coalesce(a.tds_paise,0)) AS amount
            FROM confirmed_invoice_allocations a JOIN tally_vouchers v ON v.voucher_no=a.voucher_no
            WHERE v.voucher_date<? GROUP BY a.document_no)
            SELECT i.invoice_type,sum(i.gross_paise) FROM sap_invoices i
            LEFT JOIN settled s ON s.document_no=i.document_no
            WHERE i.posting_date<? AND coalesce(s.amount,0)<i.gross_paise GROUP BY i.invoice_type""",(stop,stop)))
        count, unlinked = db.execute("""SELECT count(*),coalesce(sum(b.movement_paise),0)
            FROM bank_transactions b WHERE b.txn_date>=? AND b.txn_date<?
            AND NOT EXISTS (SELECT 1 FROM confirmed_bank_allocations a
                JOIN tally_vouchers v ON v.voucher_no=a.voucher_no
                WHERE a.txn_id=b.txn_id AND v.voucher_date<?)""",(start,stop,stop)).fetchone()
        result[month] = {
            "revenue": rupees(activity.get("sale",0)), "expenses": rupees(activity.get("purchase",0)),
            "net_cash_flow": rupees(cash_flow), "closing_bank_balance": rupees(closing[0]),
            "receivables_outstanding": rupees(outstanding.get("sale",0)),
            "payables_outstanding": rupees(outstanding.get("purchase",0)),
            "top_5_vendors": [{"vendor":name,"net_amount":rupees(net)} for name,net in vendors],
            "unreconciled_count":count,"unreconciled_amount":rupees(unlinked),
        }
    return result
