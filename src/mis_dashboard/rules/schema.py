"""A finite rule language shared by the remote compiler and local executor."""
import json
import operator
import re

DATES = {"sap": ["posting_date", "due_date"], "tally": ["voucher_date"], "bank": ["txn_date", "value_date"]}
AMOUNTS = {"sap": ["gross_paise", "net_paise", "gst_paise"], "tally": ["movement_paise"], "bank": ["movement_paise"]}
SIDES = {"sap": ["sale", "purchase"], "tally": ["debit", "credit"], "bank": ["debit", "credit"]}
BASE = "source kind text ledger narration description cash_kind cheque direction amount_paise".split()
PARTY = BASE + ["party_id", "party_type", "party_name"]
OPS = {"eq": operator.eq, "ne": operator.ne, "gt": operator.gt, "gte": operator.ge,
       "lt": operator.lt, "lte": operator.le}


def require(ok, message):
    if not ok:
        raise ValueError("Invalid compiled rules: " + message)


def keys(value, names, where):
    require(isinstance(value, dict) and set(value) == set(names), f"{where} expects fields {', '.join(names)}")


def label(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 160 and value.isprintable()


def check_conjunction(terms):
    """Reject disjoint literal choices and empty integer intervals in a conjunction."""
    allowed = {}
    excluded = {}
    low, high = 0, None
    for op, *args in terms:
        if op in ("all", "any", "not"):
            continue
        field, value = args
        if op in ("eq", "in"):
            choices = {value} if op == "eq" else set(value)
            allowed[field] = choices if field not in allowed else choices & allowed[field]
        if op == "ne":
            excluded.setdefault(field, set()).add(value)
        if field == "amount_paise":
            if op in ("gt", "gte"):
                low = max(low, value + (op == "gt"))
            if op in ("lt", "lte"):
                limit = value - (op == "lt")
                high = limit if high is None else min(high, limit)
    require(high is None or low <= high, "contradictory amount limits")
    for field, choices in allowed.items():
        choices -= excluded.get(field, set())
        if field == "amount_paise":
            choices = {v for v in choices if v >= low and (high is None or v <= high)}
        require(choices, f"contradictory conditions on {field}")


def conjuncts(children):
    for child in children:
        if child[0] == "all":
            yield from conjuncts(child[1:])
        else:
            yield child


def check_condition(node, fields, depth=0):
    require(isinstance(node, list) and node and isinstance(node[0], str) and depth < 12, "invalid condition or nesting")
    op, *args = node
    if op in ("all", "any", "not"):
        require(0 < len(args) <= 64 and (op != "not" or len(args) == 1), f"invalid {op} operands")
        for child in args:
            check_condition(child, fields, depth + 1)
        if op == "all":
            check_conjunction(conjuncts(args))
        return
    require(len(args) == 2 and isinstance(args[0], str) and args[0] in fields, "unknown or unavailable field")
    field, value = args
    if field == "amount_paise":
        require(op in OPS and type(value) is int and value >= 0, "amount comparison needs integer paise")
    elif field == "cheque":
        require(op in ("eq", "ne") and type(value) is bool, "cheque needs a boolean")
    elif op in ("eq", "ne"):
        require(isinstance(value, str), "text comparison needs a string")
    else:
        require(op in ("in", "keywords") and isinstance(value, list) and 0 < len(value) <= 120
                and all(label(word) for word in value), "invalid text operator or word list")

    domains = {"source": DATES, "direction": ("in", "out"), "kind": ("sale", "purchase", "receipt", "payment", "journal", "bank"),
               "party_type": ("customer", "vendor", ""),
               "cash_kind": ("charge", "interest", "payroll", "rent", "loan", "gst", "tds", "pension", "")}
    if field in domains and op in ("eq", "ne", "in"):
        literals = value if op == "in" else [value]
        require(all(v in domains[field] for v in literals), f"unknown {field} literal")


def matches(node, record):
    op, *args = node
    if op == "all":
        return all(matches(part, record) for part in args)
    if op == "any":
        return any(matches(part, record) for part in args)
    if op == "not":
        return not matches(args[0], record)
    field, value = args
    actual = record[field]
    if op == "keywords":
        return any(word.casefold() in actual.casefold() for word in value)
    if op == "in":
        return actual in value
    return OPS[op](actual, value)


def decode_plan(text):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f"duplicate JSON key {key}")
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=unique_keys)


def validate(plan):
    keys(plan, ("sources", "blank_party_when", "categories", "fallback", "references", "flags"), "plan")
    keys(plan["sources"], DATES, "sources")
    for source, mapping in plan["sources"].items():
        keys(mapping, ("date", "amount", "direction"), source)
        require(mapping["date"] in DATES[source] and mapping["amount"] in AMOUNTS[source], f"invalid {source} date/amount")
        keys(mapping["direction"], SIDES[source], source + " direction")
        require(all(v in ("in", "out") for v in mapping["direction"].values()), "direction must be in/out")
    if plan["blank_party_when"] is not None:
        check_condition(plan["blank_party_when"], BASE)
    require(plan["fallback"] == "" or label(plan["fallback"]), "invalid fallback category")
    ref = plan["references"]
    keys(ref, ("mode", "customer", "vendor", "separator"), "references")
    require(ref["mode"] in ("none", "full", "abbreviated"), "unknown reference mode")
    require(ref["separator"] in (";", ",", "|", ", ", "; "), "invalid reference separator")
    for kind in ("vendor", "customer"):
        template = ref[kind]
        require(label(template), "empty reference template")
        remainder = re.sub(r"\{(?:original|prefix|number|year)\}", "", template)
        require(remainder != template and "{" not in remainder and "}" not in remainder, "invalid reference template")
    for group, fields in (("categories", PARTY + ["reference"]), ("flags", PARTY + ["reference", "category"])):
        clauses = plan[group]
        require(isinstance(clauses, list) and len(clauses) <= 128, f"invalid {group} list")
        seen = set()
        for rule in clauses:
            keys(rule, ("when", "value"), group)
            require(label(rule["value"]) and (group != "flags" or ";" not in rule["value"]), "invalid output label")
            check_condition(rule["when"], fields)
            signature = json.dumps(rule["when"], sort_keys=True)
            if group == "flags":
                signature = (signature, rule["value"])
            require(signature not in seen, f"duplicate or conflicting {group} condition")
            seen.add(signature)
    return plan
