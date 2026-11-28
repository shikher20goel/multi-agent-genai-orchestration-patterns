"""Between-run variation of the live factorial: the analysis named in anchor/factorial/REPEAT_PLAN.md.

Reads the per-request records of the original run and of the repeat runs (same grid, same
command), and reports the three measures of the plan: the relative range of each cell's median
across occasions (M1), how many repeat medians fall inside the original run's within-run
bootstrap interval (M2), and whether the three results the paper takes from the factorial
recur on each occasion (M3). Nothing here calls a model or a cloud service.

Two further descriptions were added after the first repeat was seen and are marked ``post_hoc``
in the output: the common shift of a repeat's medians against the original run's, and how much
a cell's median moves once it is divided by the Pipeline's median on the same occasion (the
form in which the paper states its latency results).

Usage:
    python scripts/analyze_between_run.py --base factorial1 --repeats factrep1,factrep2
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_factorial as F  # noqa: E402

RESULTS = F.ROOT / "anchor" / "results"
MULTI, SINGLE = ("P1", "P3e", "P3f", "P4"), ("P2", "P5", "P6", "P7")
N_BOOT, SEED = 10_000, 42


def load(prefix: str, results: Path = RESULTS) -> list[dict]:
    p = results / f"{prefix}_records.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]


def cell_latencies(records: list[dict]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for r in records:
        if r["status"] == "ok":
            out.setdefault(f"{r['variant']}|{F.short(r['model'])}|{r['concurrency']}|{r['schedule']}", []).append(
                r["latency_s"])
    return out


def median_ci(xs: list[float], rng) -> list[float]:
    a = np.asarray(xs)
    b = np.median(a[rng.integers(0, len(a), (N_BOOT, len(a)))], axis=1)
    return [float(np.quantile(b, 0.025)), float(np.quantile(b, 0.975))]


def headline(records: list[dict]) -> dict:
    """M3 for one occasion."""
    lat = cell_latencies(records)
    med = {k: float(np.median(v)) for k, v in lat.items()}
    blocks = sorted({"|".join(k.split("|")[1:3]) for k in med})
    order = {}
    for b in blocks:
        m = [med.get(f"{v}|{b}|s1") for v in MULTI]
        s = [med.get(f"{v}|{b}|s1") for v in SINGLE]
        order[b] = bool(all(x is not None for x in m + s) and min(m) > max(s))
    _, rows = F.analyse(records)
    tau = {k: round(v["tau"], 4) for k, v in F.rank_agreement(rows).items()}
    pool = {}
    for b in blocks:
        f, e = lat.get(f"P3f|{b}|s3"), lat.get(f"P3e|{b}|s3")
        if f and e:
            pool[b] = round(float(np.quantile(f, 0.9) / np.quantile(e, 0.9)), 3)
    return {"n": len(records), "n_ok": sum(r["status"] == "ok" for r in records),
            "n_throttled": sum("Throttl" in r["status"] for r in records),
            "multi_call_slower_than_single_call_s1": order,
            "blocks_with_coarse_ordering": sum(order.values()), "blocks": len(order),
            "kendall_tau_with_simulation": tau,
            "fixed_over_elastic_p90_s3": pool,
            "fixed_over_elastic_above_1_at_c1": {b: pool[b] > 1 for b in pool if b.endswith("|1")}}


def post_hoc(lat0: dict, lats: dict[str, dict]) -> dict:
    """Not in the plan: the common shift per repeat, and the stability of ratios to the Pipeline."""
    med0 = {k: float(np.median(v)) for k, v in lat0.items()}
    shift = {}
    for name, lat in lats.items():
        r = np.array([float(np.median(lat[k])) / med0[k] for k in med0 if k in lat])
        shift[name] = {"median_ratio_to_base": round(float(np.median(r)), 3),
                       "share_of_cells_faster_than_base": round(float(np.mean(r < 1)), 3),
                       "q10": round(float(np.quantile(r, 0.1)), 3), "q90": round(float(np.quantile(r, 0.9)), 3),
                       "min": round(float(r.min()), 3), "max": round(float(r.max()), 3),
                       "largest": max(((k, round(float(np.median(lat[k])) / med0[k], 3)) for k in med0 if k in lat),
                                      key=lambda kv: abs(np.log(kv[1])))}
    occasions = [med0] + [{k: float(np.median(v)) for k, v in lat.items()} for lat in lats.values()]
    rel, rr = {}, []
    for k in med0:
        v, m, c, sched = k.split("|")
        if v == "P2":
            continue
        ref = f"P2|{m}|{c}|{sched}"
        x = [o[k] / o[ref] for o in occasions if k in o and ref in o]
        if len(x) > 1:
            rel[k] = {"ratio_to_pipeline": [round(a, 3) for a in x],
                      "relative_range": round((max(x) - min(x)) / float(np.mean(x)), 4)}
            rr.append(rel[k]["relative_range"])
    multi = {k: v["ratio_to_pipeline"] for k, v in rel.items() if k.split("|")[0] in MULTI}
    lo = min(min(v) for v in multi.values()) if multi else None
    return {"post_hoc": True, "shift_of_repeat_medians": shift,
            "ratio_to_pipeline_relative_range": {"cells": len(rr), "median": round(float(np.median(rr)), 3),
                                                 "max": round(float(max(rr)), 3),
                                                 "share_over_10pct": round(float(np.mean(np.array(rr) > 0.10)), 3),
                                                 "share_over_25pct": round(float(np.mean(np.array(rr) > 0.25)), 3)},
            "smallest_multi_call_ratio_to_pipeline_on_any_occasion": round(lo, 3) if lo else None,
            "ratio_to_pipeline_by_cell": rel}


def analyse(base: list[dict], repeats: dict[str, list[dict]]) -> dict:
    rng = np.random.default_rng(SEED)
    lat0 = cell_latencies(base)
    lats = {name: cell_latencies(r) for name, r in repeats.items()}
    cells, inside, total = {}, 0, 0
    for k in sorted(lat0):
        ci = median_ci(lat0[k], rng)
        meds = [float(np.median(lat0[k]))] + [float(np.median(lats[n][k])) for n in repeats if k in lats[n]]
        hit = [bool(ci[0] <= m <= ci[1]) for m in meds[1:]]
        inside, total = inside + sum(hit), total + len(hit)
        cells[k] = {"medians_s": [round(m, 4) for m in meds], "base_ci95": [round(x, 4) for x in ci],
                    "repeat_inside_base_ci": hit,
                    "relative_range": round((max(meds) - min(meds)) / float(np.mean(meds)), 4)
                    if len(meds) > 1 else None,
                    "ci_half_width_over_median": round((ci[1] - ci[0]) / 2 / meds[0], 4)}

    def rr(pred):
        v = [c["relative_range"] for k, c in cells.items() if pred(k) and c["relative_range"] is not None]
        return {"cells": len(v), "median": round(float(np.median(v)), 3), "max": round(float(max(v)), 3),
                "share_over_10pct": round(float(np.mean(np.array(v) > 0.10)), 3),
                "share_over_25pct": round(float(np.mean(np.array(v) > 0.25)), 3)} if v else None
    hw = [c["ci_half_width_over_median"] for c in cells.values()]
    occ = {"base": headline(base), **{n: headline(r) for n, r in repeats.items()}}
    reps = [occ[n] for n in repeats]
    return {
        "evidence_class": "live", "occasions": 1 + len(repeats), "repeat_prefixes": list(repeats),
        "M1_relative_range_of_cell_medians": {"all": rr(lambda k: True),
                                              "concurrency_1": rr(lambda k: k.split("|")[2] == "1"),
                                              "concurrency_8": rr(lambda k: k.split("|")[2] == "8")},
        "within_run_ci_half_width_over_median": {"median": round(float(np.median(hw)), 3),
                                                 "max": round(float(max(hw)), 3)},
        "M2_repeat_medians_inside_base_ci": {"inside": inside, "of": total,
                                             "share": round(inside / total, 3) if total else None},
        "M3_by_occasion": occ,
        "predictions": {
            "P-a_coarse_ordering_in_all_blocks_on_both_repeats":
                bool(reps) and all(o["blocks_with_coarse_ordering"] == o["blocks"] for o in reps),
            "P-b_fixed_over_elastic_above_1_at_c1_on_both_repeats":
                bool(reps) and all(all(o["fixed_over_elastic_above_1_at_c1"].values()) for o in reps),
            "P-c_coverage_below_0.95": bool(total) and inside / total < 0.95},
        "post_hoc": post_hoc(lat0, lats),
        "cells": cells}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="factorial1")
    ap.add_argument("--repeats", default="factrep1,factrep2")
    ap.add_argument("--out", default="between_run_analysis.json")
    a = ap.parse_args(argv)
    names = [x for x in a.repeats.split(",") if x]
    res = analyse(load(a.base), {n: load(n) for n in names})
    res["base_prefix"] = a.base
    (RESULTS / a.out).write_text(json.dumps(res, indent=2) + "\n")
    brief = {k: v for k, v in res.items() if k != "cells"}
    brief["post_hoc"] = {k: v for k, v in res["post_hoc"].items() if k != "ratio_to_pipeline_by_cell"}
    print(json.dumps(brief, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
