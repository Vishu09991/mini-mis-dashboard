"""Evidence extraction. All financial inputs and outputs are integer paise."""
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from functools import lru_cache
import re


@dataclass(frozen=True)
class Policy:
    party_min: float = .48
    party_margin: float = .10
    bank_days: int = 7
    cheque_days: int = 14
    group_candidates: int = 16
    group_size: int = 4
    mismatch_basis_points: int = 100
    rates_per_thousand: tuple = (0, 1, 10, 20, 100)


@lru_cache(maxsize=12000)
def words(text):
    return tuple(t for t in re.findall(r"[a-z]+", text.lower()) if t not in {
        "pvt", "private", "ltd", "limited", "llp", "and", "the", "p", "co"
    })


GENERIC = {"construction", "constructions", "cement", "cements", "services", "works",
           "builders", "contractors", "industries", "suppliers", "company", "steel", "bank"}


def similarity(left, right):
    a, b = words(left), words(right)
    if not a or not b:
        return 0.
    # A distinctive token or its abbreviation must survive. Ignore word order.
    def compatible(x, y):
        return x == y or (min(len(x), len(y)) >= 3 and (x.startswith(y) or y.startswith(x)))
    if not any(compatible(x, y) for x in a for y in b if x not in GENERIC and y not in GENERIC):
        compact_a, compact_b = "".join(a), "".join(b)
        if min(len(compact_a), len(compact_b)) < 7 or not (
            compact_a in compact_b or compact_b in compact_a
        ) or all(x in GENERIC for x in a):
            return 0.
    coverage = sum(any(compatible(x, y) for y in b) for x in a) / len(a)
    return max(coverage, SequenceMatcher(None, "".join(sorted(a)), "".join(sorted(b))).ratio())


@lru_cache(maxsize=12000)
def refs(text):
    found = set()
    for match in re.finditer(r"(?<![A-Z0-9])INV[\s/-]*(\d+)((?:\s*[,/&+]\s*\d+\b)*)(?![A-Z0-9])", text.upper()):
        for n in (match[1], *re.findall(r"\d+", match[2])):
            found.add("INV-" + n)
    for match in re.finditer(r"(?<![A-Z0-9])([A-Z]+)\s*/\s*(\d+)\s*/\s*(\d{2})\s*-\s*(\d{2})(?![A-Z0-9])", text.upper()):
        found.add(f"{match[1]}/{match[2]}/{match[3]}-{match[4]}")
    return frozenset(found)


def withholding(net, rate):
    return ((net * rate + 50000) // 100000) * 100


@lru_cache(maxsize=1024)
def day(text):
    return date.fromisoformat(text).toordinal()


def category(text):
    for name, pattern in (
        ("charge", r"\b(?:chgs?|charges?|fees?)\b"), ("interest", r"\b(?:interest|int[. ]+pd)\b"),
        ("payroll", r"\b(?:salar\w*|sal upload|payroll)\b"), ("rent", r"\brent\b"),
        ("loan", r"\b(?:loan|emi)\b"), ("gst", r"\bgst\b"), ("tds", r"\b(?:tds|itns\s*281)\b"),
        ("pension", r"\b(?:pf|esi|epfo)\b")
    ):
        if re.search(pattern, text, re.I):
            return name
    return ""


@dataclass(frozen=True)
class Link:
    left: str
    right: str
    kind: str
    confidence: float
    reason: str
    cash: int | None = None
    tds: int | None = None


def nearby_reference(candidate, mentions):
    """Recognize one differing digit only within the same structured reference format."""
    if not candidate:
        return False
    for ref in mentions:
        if len(ref) != len(candidate):
            continue
        differences = [(x, y) for x, y in zip(ref, candidate) if x != y]
        if len(differences) == 1 and all(ch.isdigit() for ch in differences[0]):
            return True
    return False
