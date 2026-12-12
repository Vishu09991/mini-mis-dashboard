"""Match Tally cash to SAP using canonical parties, reference evidence and remaining capacity."""
from collections import Counter, defaultdict
from itertools import combinations
import re

from .evidence import Link, day, nearby_reference, refs, similarity, withholding


def is_installment(voucher):
    return bool(re.search(r"\bpart(?:ial)?\b|instalment|installment", voucher["narration"], re.I))


def invoice_links(invoices, vouchers, parties, policy):
    by_party = defaultdict(list)
    by_ref = defaultdict(list)
    for inv in invoices:
        by_party[inv["party_id"]].append(inv)
        for ref in refs(inv["reference_key"] or ""):
            by_ref[ref].append(inv)
    aliases = defaultdict(set)
    last_installment = {}
    for v in vouchers:
        mentions = refs(v["narration"])
        if len(mentions) != 1:
            continue
        hits = by_ref[next(iter(mentions))]
        if len(hits) != 1:
            continue
        i = hits[0]
        pid = i["party_id"]
        if pid not in parties or not compatible(i, v) or similarity(v["party_ledger"], parties[pid]) < policy.party_min:
            continue
        supported = [r for r in policy.rates_per_thousand if
                     i["gross_paise"] - withholding(i["net_paise"], r) == v["movement_paise"]]
        if is_installment(v):
            last_installment[i["document_no"]] = v["voucher_no"]
            continue
        if len(supported) == 1:
            aliases[v["party_ledger"]].add(pid)

    party_cache = {}
    def resolve(v):
        key = (v["party_ledger"], v["direction"])
        if key not in party_cache:
            ranked = sorted(((similarity(key[0], name), pid) for pid, name in parties.items()
                             if any((i["invoice_type"] == "sale") == (key[1] == "in") for i in by_party[pid])),
                            reverse=True)
            learned = aliases[key[0]]
            if len(learned) == 1:
                result = list(learned)
            else:
                result = [pid for score, pid in ranked if score >= policy.party_min and
                          score >= ranked[0][0] - policy.party_margin]
            party_cache[key] = result
        return party_cache[key]

    cash = Counter()
    settled = set()
    done = set()
    links = []
    # Independent vouchers may both claim the entire same invoice. Source order
    # alone cannot choose between them once screened duplicates are removed.
    whole_claims = defaultdict(list)
    for v in vouchers:
        if v["voucher_type"] == "journal" or is_installment(v):
            continue
        mentions = refs(v["narration"])
        if len(mentions) != 1:
            continue
        hits = [i for i in by_ref[next(iter(mentions))] if compatible(i,v) and i["party_id"] in resolve(v)]
        if len(hits) == 1:
            i = hits[0]
            if any(i["gross_paise"] - withholding(i["net_paise"],r) == v["movement_paise"]
                   for r in policy.rates_per_thousand):
                whole_claims[i["document_no"]].append(v["voucher_no"])
    for doc, claimants in whole_claims.items():
        if len(claimants) > 1:
            for vid in claimants:
                links.append(Link(doc,vid,"review",.5,"Competing vouchers claim this invoice's full settlement"))
                done.add(vid)
    for stage in ("reference", "amount", "group", "partial", "completion", "regroup"):
        for v in vouchers:
            vid, amount = v["voucher_no"], v["movement_paise"]
            if vid in done or v["voucher_type"] == "journal":
                continue
            pids = resolve(v)
            pool = [i for pid in pids for i in by_party[pid]
                    if i["document_no"] not in settled and compatible(i, v)]
            mentions = refs(v["narration"])
            named_docs = {hit["document_no"] for ref in mentions for hit in by_ref[ref]}
            named = [i for i in pool if i["document_no"] in named_docs]
            candidates = named if stage == "reference" else pool
            solutions = {}
            partial = is_installment(v)
            if partial and len(named) <= 1 and stage not in ("partial", "completion"):
                continue
            if stage in ("reference", "amount", "completion"):
                for i in candidates:
                    doc = i["document_no"]
                    if stage == "completion" and not cash[doc]:
                        continue
                    for rate in policy.rates_per_thousand:
                        tax = withholding(i["net_paise"], rate)
                        if i["gross_paise"] - cash[doc] - tax == amount:
                            solutions[((doc, amount, tax),)] = True
            elif stage in ("group", "regroup"):
                # Explicit mentions can identify an arbitrarily large group. Bound only speculative subsets.
                explicit = [named] if len(named) >= 2 else []
                shortlist = sorted(pool, key=lambda i: (
                    i not in named, abs(day(i["due_date"] or i["posting_date"])-day(v["voucher_date"])),
                    i["document_no"]))[:policy.group_candidates]
                sizes = range(2, min(policy.group_size, len(shortlist)) + 1)
                def groups():
                    yield from explicit
                    for size in sizes:
                        yield from combinations(shortlist, size)
                for group in groups():
                    if len({i["party_id"] for i in group}) != 1:
                        continue
                    for rate in policy.rates_per_thousand:
                        parts = []
                        for i in group:
                            doc = i["document_no"]
                            tax = withholding(i["net_paise"], rate)
                            parts.append((doc, i["gross_paise"] - cash[doc] - tax, tax))
                        if min(p[1] for p in parts) > 0 and sum(p[1] for p in parts) == amount:
                            solutions[tuple(sorted(parts))] = True
                    if len(solutions) > 1:
                        break
            elif partial and len(named) == 1:
                i = named[0]
                doc = i["document_no"]
                residual = i["gross_paise"] - cash[doc] - amount
                if residual >= 0:
                    tax = 0
                    # A first installment alone cannot establish a withholding rate.
                    # Revisit tax on the final referenced installment after earlier cash.
                    if cash[doc] and last_installment.get(doc) == vid:
                        supported = {withholding(i["net_paise"], r) for r in policy.rates_per_thousand}
                        if residual in supported:
                            tax = residual
                    solutions[((doc, amount, tax),)] = True
            if not solutions:
                continue
            if len(solutions) != 1:
                for doc in sorted({doc for solution in solutions for doc, _, _ in solution}):
                    links.append(Link(doc, vid, "review", .5, f"Competing {stage} allocations for the same voucher"))
                done.add(vid)
                continue
            solution = next(iter(solutions))
            for doc, assigned, tax in solution:
                kind = "exact" if stage == "reference" else "fuzzy"
                reason = {"reference": "Invoice reference, party and expected cash agree",
                          "amount": "Compatible party, invoice date and unique TDS-adjusted cash",
                          "group": "Same-party invoice group sums to voucher cash after supported TDS",
                          "completion": "Unique same-party cash balance after a prior installment",
                          "regroup": "Grouped invoices including remaining installment capacity",
                          "partial": "Part-payment narration, same-party reference and remaining capacity"}[stage]
                candidate = next(i for i in pool if i["document_no"] == doc)
                if stage == "amount" and nearby_reference(candidate["reference_key"], mentions):
                    reason += "; one digit differs in the structured reference"
                links.append(Link(doc, vid, kind, 1. if kind == "exact" else .85, reason, assigned, tax))
                cash[doc] += assigned
                gross = candidate["gross_paise"]
                if cash[doc] + tax == gross:
                    settled.add(doc)
            done.add(vid)
    # Try pairs of outstanding installments only when their total independently
    # agrees with a single invoice's remaining cash under a candidate rate.
    proposals = defaultdict(set)
    for pid, pool in by_party.items():
        remaining = [v for v in vouchers if v["voucher_no"] not in done and resolve(v) == [pid]
                     and v["voucher_type"] != "journal"]
        for a, b in combinations(remaining, 2):
            if not any(re.search(r"\bpart(?:ial)?\b|instalment|installment", v["narration"], re.I)
                       for v in (a,b)):
                continue
            total = a["movement_paise"] + b["movement_paise"]
            for i in pool:
                doc = i["document_no"]
                if doc in settled or not all(compatible(i,v) for v in (a,b)):
                    continue
                for rate in policy.rates_per_thousand:
                    tax = withholding(i["net_paise"],rate)
                    if total + cash[doc] + tax == i["gross_paise"]:
                        proposals[doc].add((a["voucher_no"],b["voucher_no"],tax))
    claims = Counter(vid for solutions in proposals.values() for a,b,_ in solutions for vid in (a,b))
    values = {v["voucher_no"]:v["movement_paise"] for v in vouchers}
    for doc, solutions in proposals.items():
        for a,b,tax in sorted(solutions):
            certain = len(solutions) == 1 and claims[a] == claims[b] == 1
            for vid, charge in ((a,0),(b,tax)):
                links.append(Link(doc,vid,"fuzzy" if certain else "review",.85 if certain else .5,
                                  "Same-party installments with part-payment wording sum to expected remaining cash",
                                  values[vid] if certain else None,charge if certain else None))
    return list({(e.left,e.right):e for e in links}.values())


def compatible(i, v):
    return ((i["invoice_type"] == "sale") == (v["direction"] == "in") and
            i["posting_date"] <= v["voucher_date"])
