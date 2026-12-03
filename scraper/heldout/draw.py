"""Stages 2-4: the seeded stratified sample, the claim sheet with pre-drawn strategies, and heldout.csv.

Everything random goes through one `random.Random(seed)` per stage, over inputs sorted by `item_key`, so a stage
rebuilt from the same input and seed gives the same output. NEET writes no claims and no labels for them: the
claim sheet's claim cells are empty, and heldout.csv is built only from a claim sheet Oliver has filled."""
from __future__ import annotations

import csv
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

from .pool import CURB_COLUMNS, POOL_COLUMNS, PROVENANCE

# 20 Oct brief, section 3 (decided 11 Oct)
TARGETS = {("roadworks", "newcastle"): 18, ("transport", "newcastle"): 18, ("crime", "newcastle"): 17,
           ("weather", "newcastle"): 17, ("crime", "durham"): 10, ("weather", "durham"): 10, ("roadworks", "durham"): 10}

# The registered strategy mix per domain (OSF preregistration osf.io/ysvau, section 4, Table 1; counts per 7 or 8
# items, as in CURB). The one change from CURB's mix: location mismatch is a Not Enough Evidence strategy, and its
# Refuted slots go to the domain's other Refuted strategies.
MIX = {
    "crime": {"S": {"approximate_paraphrase": 7},
              "R": {"outcome_mismatch": 4, "negation": 3},
              "N": {"unsupported_extra_detail": 5, "location_mismatch": 2}},
    "roadworks": {"S": {"direct_support": 7},
                  "R": {"time_mismatch": 4, "outcome_mismatch": 3},
                  "N": {"unsupported_extra_detail": 2, "cause_mismatch": 1, "location_mismatch": 4}},
    "transport": {"S": {"direct_support": 5, "approximate_paraphrase": 3},
                  "R": {"negation": 8},
                  "N": {"cause_mismatch": 3, "unsupported_extra_detail": 1, "time_mismatch": 1, "location_mismatch": 3}},
    "weather": {"S": {"approximate_paraphrase": 7, "direct_support": 1},
                "R": {"negation": 8},
                "N": {"time_mismatch": 6, "unsupported_extra_detail": 1, "location_mismatch": 1}},
}
LABELS = {"S": "Supported", "R": "Refuted", "N": "Not Enough Evidence"}
SAMPLE_COLUMNS = ["item_id"] + POOL_COLUMNS[1:]
SHEET_COLUMNS = ["item_id", "domain", "city", "evidence_text", "date_time", "location",
                 "S_strategy", "S_label", "S_claim", "R_strategy", "R_label", "R_claim", "N_strategy", "N_label", "N_claim"]
HELDOUT_COLUMNS = CURB_COLUMNS + PROVENANCE + ["reserve_id", "replaced_item_key"]


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def draw_sample(pool: list[dict], seed: int, targets: Optional[dict] = None) -> tuple[list[dict], dict]:
    """Seeded stratified draw (domain x city). Weather draws model runs first and then one forecast step of each run,
    so no two items are near-identical hours of one run. A stratum smaller than its target is taken whole."""
    targets = targets or TARGETS
    rng = random.Random(seed)
    by = defaultdict(list)
    for r in pool:
        by[(r["domain"], r["city"])].append(r)
    out, report = [], {}
    for (domain, city), target in sorted(targets.items()):
        rows = sorted(by.get((domain, city), []), key=lambda r: r["item_key"])
        if domain == "weather":
            runs = defaultdict(list)
            for r in rows:
                runs[r["model_run"]].append(r)
            chosen_runs = rng.sample(sorted(runs), min(target, len(runs)))
            picked = [rng.choice(runs[run]) for run in chosen_runs]
            available = len(runs)
        else:
            picked = rng.sample(rows, min(target, len(rows)))
            available = len(rows)
        for n, r in enumerate(picked, 1):
            out.append({**r, "item_id": f"test_{city}_{domain}_{n:03d}"})
        report[f"{domain}/{city}"] = {"target": target, "available": available, "drawn": len(picked)}
    return out, report


RESERVE_N = 10


def draw_reserve(pool: list[dict], sample: list[dict], seed: int, n: int = RESERVE_N,
                 targets: Optional[dict] = None) -> tuple[list[dict], dict]:
    """A seeded reserve of up to `n` items per stratum, in the order replacements are taken (protocol 4.2: an item
    that cannot carry its drawn strategy is replaced by the next reserve item of its stratum). It has its own RNG per
    stratum, so the main draw is the same with or without it. Reserve items are never in the sample; weather keeps
    one forecast step per model run and never reuses a sampled run."""
    targets = targets or TARGETS
    taken = {r["item_key"] for r in sample}
    runs_taken = {(r["domain"], r["city"], r["model_run"]) for r in sample if r["domain"] == "weather"}
    by = defaultdict(list)
    for r in pool:
        if r["item_key"] not in taken:
            by[(r["domain"], r["city"])].append(r)
    out, report = [], {}
    for (domain, city) in sorted(targets):
        rng = random.Random(f"{seed}/reserve/{domain}/{city}")
        rows = sorted(by.get((domain, city), []), key=lambda r: r["item_key"])
        if domain == "weather":
            runs = defaultdict(list)
            for r in rows:
                if (domain, city, r["model_run"]) not in runs_taken:
                    runs[r["model_run"]].append(r)
            order = sorted(runs)
            rng.shuffle(order)
            picked = [rng.choice(runs[run]) for run in order[:n]]
        else:
            order = list(rows)
            rng.shuffle(order)
            picked = order[:n]
        for k, r in enumerate(picked, 1):
            out.append({**r, "item_id": f"reserve_{city}_{domain}_{k:03d}"})
        report[f"{domain}/{city}"] = len(picked)
    return out, report


def apply_replacements(sample: list[dict], reserve: list[dict], replacements: list[dict]) -> tuple[list[dict], list[str]]:
    """The sample with replaced items swapped for reserve items. Each replacement row (`item_id`, `reserve_id`,
    `reason`) keeps the sampled item_id, so the item keeps its drawn strategies; the reserve item must be from the
    same stratum and be the next unused one in reserve order. A second row for the same item_id replaces the reserve
    item taken before it; `replaced_item_key` stays the sampled item's."""
    res = {r["item_id"]: r for r in reserve}
    by_id = {r["item_id"]: r for r in sample}
    problems, used = [], set()
    for rp in replacements:
        iid, rid = rp["item_id"], rp["reserve_id"]
        src, new = by_id.get(iid), res.get(rid)
        if src is None or new is None:
            problems.append(f"replacement {iid} -> {rid}: unknown item or reserve id"); continue
        if (src["domain"], src["city"]) != (new["domain"], new["city"]):
            problems.append(f"replacement {iid} -> {rid}: different stratum")
        if not (rp.get("reason") or "").strip():
            problems.append(f"replacement {iid} -> {rid}: no reason")
        stratum = [r["item_id"] for r in reserve if (r["domain"], r["city"]) == (new["domain"], new["city"])]
        expected = next((x for x in stratum if x not in used), None)
        if rid != expected:
            problems.append(f"replacement {iid} -> {rid}: out of reserve order (next is {expected})")
        used.add(rid)
        # a reserve item that cannot carry the strategy either is replaced in turn: keep the sampled item's key
        by_id[iid] = {**new, "item_id": iid, "replaced_item_key": src.get("replaced_item_key") or src["item_key"], "reserve_id": rid}
    return [by_id[r["item_id"]] for r in sample], problems


def allocate(mix: dict[str, int], n: int) -> list[str]:
    """`n` strategies in the mix's proportions (largest remainder; ties broken by name, so it is deterministic)."""
    total = sum(mix.values())
    exact = {k: n * v / total for k, v in mix.items()}
    alloc = {k: int(x) for k, x in exact.items()}
    for k in sorted(exact, key=lambda k: (-(exact[k] - alloc[k]), k))[: n - sum(alloc.values())]:
        alloc[k] += 1
    return [k for k in sorted(alloc) for _ in range(alloc[k])]


def claim_sheet(sample: list[dict], seed: int) -> tuple[list[dict], dict]:
    """One row per sampled item; S, R and N strategies drawn per domain (both cities together) in the registered mix. The
    label is fixed by the slot (time_mismatch is Refuted as R, Not Enough Evidence as N)."""
    rng = random.Random(seed)
    rows = sorted(sample, key=lambda r: r["item_id"])
    by_domain = defaultdict(list)
    for r in rows:
        by_domain[r["domain"]].append(r)
    drawn: dict[str, dict[str, str]] = defaultdict(dict)
    report: dict = {}
    for domain in sorted(by_domain):
        items = by_domain[domain]
        report[domain] = {}
        for slot in "SRN":
            strategies = allocate(MIX[domain][slot], len(items))
            rng.shuffle(strategies)
            for r, st in zip(items, strategies):
                drawn[r["item_id"]][slot] = st
            report[domain][slot] = dict(sorted(Counter(strategies).items()))
    out = []
    for r in rows:
        d = drawn[r["item_id"]]
        out.append({"item_id": r["item_id"], "domain": r["domain"], "city": r["city"], "evidence_text": r["evidence_text"],
                    "date_time": r["date_time"], "location": r["location"],
                    **{f"{slot}_{k}": v for slot in "SRN" for k, v in (("strategy", d[slot]), ("label", LABELS[slot]), ("claim", ""))}})
    return out, report


ANNOTATOR_COLUMNS = ["pair_id", "domain", "city", "evidence_text", "claim_text", "label", "note"]
ANNOTATOR_KEY_COLUMNS = ["pair_id", "item_id", "label", "claim_type"]


def annotator_sample(heldout: list[dict], seed: int) -> tuple[list[dict], list[dict], dict]:
    """The second annotator's pairs (protocol section 4: about 100 pairs drawn by the annotator-sample seed, across both
    cities and all four domains, on a sheet with no labels, strategies or outputs).

    The rule, fixed before the seed is used: one pair from every test item, so no evidence is shown twice and no pair
    hints at another's label. Within each stratum (domain x city, in sorted order) the slots are balanced: a stratum of
    n items gets n // 3 of each of S, R and N, plus n % 3 further slots drawn without replacement from S, R, N; the
    slots are then shuffled over the stratum's items (sorted by item_id). The pairs are finally shuffled and numbered
    P001..., so neither the order nor the ID says which item or slot a pair came from. One `random.Random(seed)` runs
    through all of it. Returns the sheet (label and note empty), the key that maps each pair back, and counts."""
    rng = random.Random(seed)
    items: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in heldout:
        item, slot = r["item_id"].rsplit("_", 1)
        items[item][slot] = r
    strata = defaultdict(list)
    for item in sorted(items):
        any_row = next(iter(items[item].values()))
        strata[(any_row["domain"], any_row["city"])].append(item)
    picked = []
    for stratum in sorted(strata):
        ids = strata[stratum]
        slots = list("SRN") * (len(ids) // 3) + rng.sample("SRN", len(ids) % 3)
        rng.shuffle(slots)
        picked += [items[i][s] for i, s in zip(ids, slots)]
    rng.shuffle(picked)
    sheet, key = [], []
    for k, r in enumerate(picked, 1):
        pid = f"P{k:03d}"
        sheet.append({"pair_id": pid, "domain": r["domain"], "city": r["city"], "evidence_text": r["evidence_text"],
                      "claim_text": r["claim_text"], "label": "", "note": ""})
        key.append({"pair_id": pid, "item_id": r["item_id"], "label": r["label"], "claim_type": r["claim_type"]})
    counts = {"pairs": len(sheet), "labels": dict(sorted(Counter(r["label"] for r in key).items())),
              "strata": {f"{d}/{c}": n for (d, c), n in sorted(Counter((r["domain"], r["city"]) for r in sheet).items())}}
    return sheet, key, counts


def heldout_rows(sheet: list[dict], sample: list[dict]) -> tuple[list[dict], list[str]]:
    """CURB-format rows (S, R, N per item) from a filled claim sheet; problems are returned, not raised."""
    by_id = {r["item_id"]: r for r in sample}
    out, problems = [], []
    for s in sorted(sheet, key=lambda r: r["item_id"]):
        src = by_id.get(s["item_id"])
        if src is None:
            problems.append(f"{s['item_id']}: not in the sample"); continue
        if s["evidence_text"] != src["evidence_text"]:
            problems.append(f"{s['item_id']}: evidence_text differs from the sample")
        for slot in "SRN":
            claim = (s.get(f"{slot}_claim") or "").strip()
            if not claim:
                problems.append(f"{s['item_id']}_{slot}: no claim yet")
            if s.get(f"{slot}_label") != LABELS[slot]:
                problems.append(f"{s['item_id']}_{slot}: label changed from {LABELS[slot]}")
            out.append({**{c: src.get(c, "") for c in HELDOUT_COLUMNS}, "item_id": f"{s['item_id']}_{slot}",
                        "claim_text": claim, "label": s.get(f"{slot}_label") or LABELS[slot], "claim_type": s.get(f"{slot}_strategy") or ""})
    return out, problems

