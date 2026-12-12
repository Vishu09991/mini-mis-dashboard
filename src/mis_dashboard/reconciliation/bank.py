"""Match bank movements using identity evidence, group sums and statement journals."""
from collections import defaultdict
from itertools import combinations
import re

from .evidence import Link, category, day, refs, similarity, words


def duplicate_screen(vouchers, banks, policy):
    signatures = defaultdict(list)
    excluded = {}
    for v in vouchers:
        sig = (v["direction"], v["movement_paise"], words(v["party_ledger"]),
               re.sub(r"\W+", "", v["narration"].casefold()))
        for prior in signatures[sig]:
            if abs(day(prior["voucher_date"]) - day(v["voucher_date"])) > 3:
                continue
            evidence = [b for b in banks if b["movement_paise"] == v["movement_paise"]
                        and b["direction"] == v["direction"]
                        and min(abs(day(b["txn_date"]) - day(w["voucher_date"])) for w in (v, prior)) <= policy.bank_days
                        and similarity(v["party_ledger"], b["description"]) >= policy.party_min]
            if len(evidence) == 1:
                excluded[v["voucher_no"]] = prior["voucher_no"]
                break
        if v["voucher_no"] not in excluded:
            signatures[sig].append(v)
    return excluded


def bank_links(vouchers, banks, policy):
    links = []
    used_v, used_b = set(), set()
    def add(v, b, kind, reason, amount, confidence=.85):
        links.append(Link(v["voucher_no"], b["txn_id"], kind, confidence, reason, amount))
        if kind != "review":
            used_v.add(v["voucher_no"])
            used_b.add(b["txn_id"])

    for v in vouchers:
        if v["voucher_type"] != "journal":
            continue
        cat = category(v["party_ledger"] + " " + v["narration"])
        peers = [w for w in vouchers if w["voucher_type"] == "journal" and w["direction"] == v["direction"]
                 and w["voucher_date"][:7] == v["voucher_date"][:7] and w["movement_paise"] == v["movement_paise"]
                 and category(w["party_ledger"] + " " + w["narration"]) == cat]
        if len(peers) != 1 or not cat:
            continue
        lines = [b for b in banks if b["txn_id"] not in used_b and b["direction"] == v["direction"]
                 and b["txn_date"][:7] == v["voucher_date"][:7] and category(b["description"]) == cat]
        residual = sum(b["movement_paise"] for b in lines) - v["movement_paise"]
        if residual:
            # Only a uniquely explainable single excess line can be excluded.
            extras = [b for b in lines if b["movement_paise"] == residual]
            if len(extras) != 1:
                continue
            lines = [b for b in lines if b != extras[0]]
        for b in lines:
            add(v, b, "fuzzy", f"Monthly {cat} journal equals aggregate in its direction and period",
                b["movement_paise"])

    neighbors = defaultdict(list)
    for v in vouchers:
        if v["voucher_no"] in used_v:
            continue
        for b in banks:
            if b["txn_id"] in used_b or b["direction"] != v["direction"]:
                continue
            memo = b["description"]
            window = policy.cheque_days if re.search(r"CHQ|CHEQUE", memo, re.I) else policy.bank_days
            lag = abs(day(v["voucher_date"]) - day(b["txn_date"]))
            if lag > window:
                continue
            score = similarity(v["party_ledger"], memo)
            shared = refs(v["narration"]) & refs(memo)
            common_numbers = set(re.findall(r"(?<!\w)\d{4,}(?!\w)", v["narration"])) & set(
                re.findall(r"(?<!\w)\d{4,}(?!\w)", memo))
            cat = category(v["party_ledger"])
            if shared or common_numbers or (cat and cat == category(memo)):
                score = max(score, .95)
            if score >= policy.party_min:
                neighbors[v["voucher_no"]].append((b, score, lag))

    for mismatch in (False, True):
        if mismatch:
            _groups(vouchers, neighbors, used_v, used_b, policy, add)
            _referenced_components(vouchers, neighbors, used_v, used_b, add)
        proposals = defaultdict(list)
        contested = set()
        for v in vouchers:
            vid = v["voucher_no"]
            if vid in used_v:
                continue
            possible = []
            for b, score, lag in neighbors[vid]:
                if b["txn_id"] in used_b:
                    continue
                diff = b["movement_paise"] - v["movement_paise"]
                if mismatch:
                    if not diff or score < .75 or lag > 3 or abs(diff)*10000 > policy.mismatch_basis_points*v["movement_paise"]:
                        continue
                elif diff:
                    continue
                possible.append((b, diff))
            if len(possible) == 1:
                b, diff = possible[0]
                proposals[b["txn_id"]].append((v, b, diff))
            elif len(possible) > 1:
                for b, _ in possible:
                    contested.add(b["txn_id"])
                    add(v, b, "review", "Multiple compatible bank movements in the date window", None, .5)
        for options in proposals.values():
            for v, b, diff in options:
                if len(options) > 1 or b["txn_id"] in contested:
                    add(v, b, "review", "Multiple vouchers compete for the same bank movement", None, .5)
                else:
                    reason = ("Party or reference, direction, date and cash agree" if not diff else
                              f"Independent identity evidence and nearby date; bank minus voucher = {diff} paise")
                    add(v, b, "fuzzy" if diff else "exact", reason,
                        min(v["movement_paise"], b["movement_paise"]), .85 if diff else 1.)
    confirmed = {(e.left, e.right) for e in links if e.kind != "review"}
    return list({(e.left, e.right): e for e in links if e.kind != "review" or
                 (e.left, e.right) not in confirmed}.values())


def _groups(vouchers, neighbors, used_v, used_b, policy, add):
    reverse = defaultdict(list)
    pools = []
    for v in vouchers:
        if v["voucher_no"] in used_v:
            continue
        candidates = [b for b, _, _ in neighbors[v["voucher_no"]] if b["txn_id"] not in used_b]
        pools.append((v, candidates, True))
        for b in candidates:
            reverse[b["txn_id"]].append((v, b))
    for options in reverse.values():
        pools.append((options[0][1], [v for v, _ in options], False))
    proposals = []
    for single, candidates, voucher_first in pools:
        candidates = [r for r in candidates if r["movement_paise"] < single["movement_paise"]]
        if len(candidates) > policy.group_candidates:
            continue
        hits = []
        for size in range(2, min(len(candidates), policy.group_size)+1):
            for subset in combinations(candidates, size):
                if sum(r["movement_paise"] for r in subset) == single["movement_paise"]:
                    hits.append(subset)
        for hit in hits:
            proposals.append([(single, r) if voucher_first else (r, single) for r in hit])
    claimants = defaultdict(set)
    for idx, group in enumerate(proposals):
        for v,b in group:
            claimants["tally", v["voucher_no"]].add(idx)
            claimants["bank", b["txn_id"]].add(idx)
    for group in proposals:
        ambiguous = any(len(claimants["tally",v["voucher_no"]]) > 1 or len(claimants["bank",b["txn_id"]]) > 1
                        for v,b in group)
        for v,b in group:
            add(v,b,"review" if ambiguous else "fuzzy",
                "Competing grouped sums" if ambiguous else "Compatible party/reference and dates; grouped cash sums exactly",
                None if ambiguous else min(v["movement_paise"],b["movement_paise"]), .5 if ambiguous else .85)


def _referenced_components(vouchers, neighbors, used_v, used_b, add):
    """Allocate an isolated many-to-many reference graph only when leaf sums determine every edge."""
    records, adjacent = {}, defaultdict(set)
    for v in vouchers:
        if v["voucher_no"] in used_v:
            continue
        left = ("tally", v["voucher_no"])
        for b, _, _ in neighbors[v["voucher_no"]]:
            if b["txn_id"] in used_b or not refs(v["narration"]) & refs(b["description"]):
                continue
            right = ("bank", b["txn_id"])
            records[left], records[right] = v,b
            adjacent[left].add(right)
            adjacent[right].add(left)
    seen = set()
    for start in sorted(adjacent):
        if start in seen:
            continue
        stack, component = [start], set()
        while stack:
            node = stack.pop()
            if node not in component:
                component.add(node)
                stack.extend(adjacent[node] - component)
        seen.update(component)
        left = [node for node in component if node[0] == "tally"]
        if min(len(left),len(component)-len(left)) < 2:
            continue
        balance = {node:records[node]["movement_paise"] for node in component}
        if sum(balance[n] for n in left)*2 != sum(balance.values()):
            continue
        graph = {node:set(adjacent[node]) for node in component}
        allocations = {}
        while graph:
            leaves = sorted(node for node,others in graph.items() if len(others)==1)
            if not leaves:
                break
            node = leaves[0]
            peer = next(iter(graph.pop(node)))
            amount = balance[node]
            if not 0 <= amount <= balance[peer]:
                break
            a,b = (node,peer) if node[0]=="tally" else (peer,node)
            allocations[a,b] = amount
            balance[peer] -= amount
            balance[node] = 0
            graph[peer].remove(node)
            if not graph[peer]:
                del graph[peer]
        certain = not graph and not any(balance.values())
        for a in sorted(left):
            for b in sorted(adjacent[a]):
                amount = allocations.get((a,b),0)
                if certain and amount:
                    add(records[a],records[b],"fuzzy","Shared references uniquely allocate a balanced group",amount,.88)
                elif not certain:
                    add(records[a],records[b],"review","Reference group has an unresolved allocation",None,.5)
