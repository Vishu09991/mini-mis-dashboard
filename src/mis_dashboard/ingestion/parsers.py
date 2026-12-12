"""Strict source parsing with no floating-point monetary conversions."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
import re
from typing import Callable, TypeVar


_MONTHS = {name: number for number, name in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".lower().split(), start=1
)}
_TALLY_TEXT_DATE = re.compile(r"([0-9]{1,2})-([A-Za-z]{3})-([0-9]{2})")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_AMOUNT = re.compile(
    r"-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3})"
    r"(?:\.[0-9]{1,2})?"
)
_MIN_RUPEES = Decimal("-92233720368547758.08")
_MAX_RUPEES = Decimal("92233720368547758.07")
_T = TypeVar("_T")


class IngestionError(ValueError):
    """An input cannot be imported without changing or guessing its contents."""


@dataclass(frozen=True, slots=True)
class SourceRow:
    file_name: str
    line_number: int
    record_number: int
    fields: dict[str, str]

    def invalid(self, field: str, message: str) -> IngestionError:
        return IngestionError(f"{self.file_name}, line {self.line_number}, {field}: {message}")

    def parse(self, field: str, parser: Callable[[str], _T]) -> _T:
        try:
            return parser(self.fields[field])
        except ValueError as exc:
            raise self.invalid(field, str(exc)) from exc

    def required_text(self, field: str) -> str:
        value = self.fields[field]
        if not value.strip():
            raise self.invalid(field, "a nonblank value is required")
        return value


def parse_date(value: str, source: str) -> str:
    """Parse a date using only the conventions for its source."""
    text = value.strip()
    formats = {
        "sap": "DD.MM.YYYY", "tally": "D-Mon-YY or YYYY-MM-DD",
        "bank": "DD/MM/YYYY", "opening": "YYYY-MM-DD",
    }
    try:
        if source in ("tally", "opening") and _ISO_DATE.fullmatch(text):
            return date.fromisoformat(text).isoformat()

        if source == "tally":
            match = _TALLY_TEXT_DATE.fullmatch(text)
            if match:
                day, month, year = match.groups()
                return date(2000 + int(year), _MONTHS[month.lower()], int(day)).isoformat()

        if source in ("sap", "bank"):
            separator = "." if source == "sap" else "/"
            if re.fullmatch(rf"[0-9]{{2}}{re.escape(separator)}[0-9]{{2}}{re.escape(separator)}[0-9]{{4}}", text):
                day, month, year = map(int, text.split(separator))
                return date(year, month, day).isoformat()
    except (KeyError, ValueError) as exc:
        raise ValueError(f"expected a valid calendar date in {formats[source]}") from exc

    raise ValueError(f"expected a valid calendar date in {formats[source]}")


def parse_paise(value: str, *, blank_zero: bool = False, signed: bool = False) -> int:
    """Accept ungrouped, Indian-grouped and western-grouped rupees with at most two decimals."""
    text = value.strip()
    if blank_zero and not text:
        return 0
    if not _AMOUNT.fullmatch(text):
        raise ValueError("expected a finite decimal amount with valid grouping and at most two decimal places")
    amount = Decimal(text.replace(",", ""))
    if not signed and amount < 0:
        raise ValueError("expected a nonnegative amount")
    if not _MIN_RUPEES <= amount <= _MAX_RUPEES:
        raise ValueError("amount is outside SQLite's integer paise range")
    with localcontext(prec=22):
        return int(amount * 100)


def reference_key(value: str) -> str | None:
    """Standardize case and spacing around separators while retaining the original in the raw row."""
    return re.sub(r"\s*([/-])\s*", r"\1", value.strip().upper()) or None
