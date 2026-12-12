"""Map validated source rows to normalized records."""

from dataclasses import dataclass
from decimal import Decimal
import json

from .parsers import IngestionError, SourceRow, parse_date, parse_paise, reference_key


SAP_COLUMNS = (
    "Posting Date", "Document No", "Document Type", "Customer/Vendor ID", "Customer/Vendor Name",
    "Reference", "Net Amount", "GST Amount", "Gross Amount", "Due Date",
)
TALLY_COLUMNS = ("Date", "Voucher Type", "Voucher No", "Party Ledger", "Narration", "Debit", "Credit")
BANK_COLUMNS = ("Txn Date", "Value Date", "Description", "Ref / Cheque No", "Debit", "Credit", "Balance", "Txn ID")


@dataclass(frozen=True, slots=True)
class Party:
    party_id: str
    party_type: str
    name: str


@dataclass(frozen=True, slots=True)
class OpeningBalance:
    as_of: str
    tally_paise: int
    bank_paise: int
    payload: str


def _date(row: SourceRow, field: str, source: str, *, optional: bool = False) -> str | None:
    if optional and not row.fields[field].strip():
        return None
    return row.parse(field, lambda value: parse_date(value, source))


def _cash_sides(row: SourceRow) -> tuple[int | None, int | None]:
    debit, credit = (row.parse(field, lambda value: parse_paise(value, blank_zero=True))
                     for field in ("Debit", "Credit"))
    if bool(debit) == bool(credit):
        raise row.invalid("Debit/Credit", "expected exactly one positive amount")
    return debit or None, credit or None


def validate_sap(row: SourceRow) -> tuple[dict, Party]:
    kind = row.fields["Document Type"].strip().casefold()
    kind_map = {"sales": ("sale", "customer"), "purchase": ("purchase", "vendor")}
    if kind not in kind_map:
        raise row.invalid("Document Type", "expected Sales or Purchase")
    invoice_type, party_type = kind_map[kind]
    party = Party(row.required_text("Customer/Vendor ID"), party_type,
                  row.required_text("Customer/Vendor Name").strip())
    net, gst, gross = (row.parse(field, parse_paise)
                       for field in ("Net Amount", "GST Amount", "Gross Amount"))
    if net + gst != gross:
        raise row.invalid("Gross Amount", "net plus GST differs from gross at exact paise precision")
    return {
        "document_no": row.required_text("Document No"),
        "party_id": party.party_id,
        "invoice_type": invoice_type,
        "posting_date": _date(row, "Posting Date", "sap"),
        "due_date": _date(row, "Due Date", "sap", optional=True),
        "reference_key": reference_key(row.fields["Reference"]),
        "net_paise": net,
        "gst_paise": gst,
        "gross_paise": gross,
    }, party


def validate_tally(row: SourceRow) -> dict:
    kind = row.fields["Voucher Type"].strip().casefold()
    if kind not in ("receipt", "payment", "journal"):
        raise row.invalid("Voucher Type", "expected Receipt, Payment or Journal")
    debit, credit = _cash_sides(row)
    if kind == "receipt" and debit is None:
        raise row.invalid("Debit", "a Receipt requires a debit inflow")
    if kind == "payment" and credit is None:
        raise row.invalid("Credit", "a Payment requires a credit outflow")
    return {
        "voucher_no": row.required_text("Voucher No"),
        "voucher_type": kind,
        "voucher_date": _date(row, "Date", "tally"),
        "party_ledger": row.fields["Party Ledger"],
        "narration": row.fields["Narration"],
        "debit_paise": debit,
        "credit_paise": credit,
    }


def validate_bank(row: SourceRow) -> dict:
    debit, credit = _cash_sides(row)
    return {
        "txn_id": row.required_text("Txn ID"),
        "txn_date": _date(row, "Txn Date", "bank"),
        "value_date": _date(row, "Value Date", "bank", optional=True),
        "description": row.fields["Description"],
        "reference_key": reference_key(row.fields["Ref / Cheque No"]),
        "debit_paise": debit,
        "credit_paise": credit,
        "balance_paise": row.parse("Balance", lambda value: parse_paise(value, signed=True)),
    }


def decode_opening(payload: str) -> dict:
    def unique_fields(pairs: list[tuple[str, object]]) -> dict:
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError(f"duplicate JSON field '{key}'")
            fields[key] = value
        return fields

    def reject_nonfinite(_: str) -> None:
        raise ValueError("non-finite JSON numbers are invalid")

    try:
        data = json.loads(payload, parse_float=Decimal, parse_constant=reject_nonfinite,
                          object_pairs_hook=unique_fields)
    except ValueError as exc:
        raise IngestionError(f"opening_balances.json: {exc}") from exc
    if not isinstance(data, dict):
        raise IngestionError("opening_balances.json: expected an object")
    return data


def validate_opening(payload: str) -> OpeningBalance:
    data = decode_opening(payload)

    def field_text(field: str, types: tuple[type, ...]) -> str:
        value = data.get(field)
        if type(value) not in types:
            raise IngestionError(f"opening_balances.json, {field}: missing or invalid value")
        return str(value)

    def convert(field: str, parser, types: tuple[type, ...]):
        try:
            return parser(field_text(field, types))
        except IngestionError:
            raise
        except ValueError as exc:
            raise IngestionError(f"opening_balances.json, {field}: {exc}") from exc

    def signed_amount(value: str) -> int:
        return parse_paise(value, signed=True)

    money_types = (str, int, Decimal)
    return OpeningBalance(
        as_of=convert("as_of", lambda value: parse_date(value, "opening"), (str,)),
        tally_paise=convert("tally_bank_ledger_opening_balance", signed_amount, money_types),
        bank_paise=convert("bank_statement_opening_balance", signed_amount, money_types),
        payload=payload,
    )
