"""Analyze the planned open-loop run on the deployed AgentCore runtimes.

This is the analysis named in ``anchor/agentcore/OPENLOOP_PLAN.md``. It reads
the per-request records of one run of ``anchor/agentcore/run_openloop_arm.py``
and reports, per the plan:

1. Structure. Whether every request completed and whether the invocation,
   service-call and guardrail counts the runtime reported equal those of the
   August 2026 structure run (``anchor/results/all7_summary.json``).
2. Burst inflation. For each pattern, the S3/S1 ratio of the 90th-percentile
   latency with a percentile-bootstrap 95% interval (10,000 resamples of each
   cell, seed 42), and whether that interval includes 1, which is the
   prediction the plan states in advance.

Secondary, descriptive: the median per cell, the time spent inside the runtime
as the deployed code reports it, throttled requests, and the in-burst against
out-of-burst median within S3. A cell in which more than 5% of requests failed
is flagged and its ratio is not interpreted.

Not in the plan, and labeled as such in the output (``post_hoc``): the time a
request spends OUTSIDE the pattern's code (client latency minus the in-runtime
time), which turned out to dominate latency and to fall into separate modes;
the share of requests in the slower mode by schedule; the same difference in
the August 2026 structure run, where requests were issued one after another;
and, with ``--compare``, the medians of an earlier exploratory run.

The run's ``<prefix>_plan.json`` carries the sha256 of the plan file as the
driver computed it before the first timed request, and any resumption after a
lost session; both are copied into the output. Nothing here calls a model or a
cloud service.

Usage:
    python scripts/analyze_openloop.py --prefix rt1
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_runtime_load as A

RESULTS = A.RESULTS
FAIL_LIMIT = 0.05
# Counts per request in the August 2026 structure run: (model invocations, service calls,
# guardrail applications). P6 makes one service call only when it pauses for a human.
EXPECTED = {"P1": ({5}, {0}, {0}), "P2": ({1}, {0}, {0}), "P3": ({3}, {3}, {0}),
            "P4": ({3}, {8}, {0}), "P5": ({1}, {6}, {0}), "P6": ({1}, {0, 1}, {1}),
            "P7": ({1}, {0}, {0})}
FIELDS = ("invocations", "service_calls", "guardrails_applied")


def structure(records: list[dict]) -> dict:
    out: dict = {}
    for pid in [p for p in A.ORDER if any(r["pattern"] == p for r in records)]:
        ok = [r for r in records if r["pattern"] == pid and r["status"] == "ok"]
        seen = {f: sorted({r[f] for r in ok if r.get(f) is not None}) for f in FIELDS}
        reported = sum(all(r.get(f) is not None for f in FIELDS) for r in ok)
        exp = EXPECTED[pid]
        match = [r for r in ok if all(r.get(f) in exp[i] for i, f in enumerate(FIELDS))]
        wall = [r["in_runtime_wall_s"] for r in ok if r.get("in_runtime_wall_s") is not None]
        out[pid] = {
            "n_ok": len(ok), "n_reporting_counts": reported, "n_matching": len(match),
            "observed": seen, "expected": {f: sorted(exp[i]) for i, f in enumerate(FIELDS)},
            "all_match": bool(ok) and len(match) == len(ok),
            "in_runtime_wall_p50_s": round(float(np.median(wall)), 3) if wall else None}
    return out


SLOW_START_S = 6.5      # post hoc: the gap between the two modes of the time outside the runtime


def outside(records: list[dict], bp: dict) -> dict | None:
    """Post hoc: client latency minus in-runtime time, per request that reports both."""
    rs = [r for r in records if r["status"] == "ok" and r.get("in_runtime_wall_s") is not None]
    if not rs:
        return None
    rng = np.random.default_rng(42)
    o = np.array([r["latency_s"] - r["in_runtime_wall_s"] for r in rs])
    slow = o > SLOW_START_S
    sched = np.array([r["schedule"] for r in rs])
    burst_len = bp["burst_fraction"] * bp["burst_cycle_s"]
    inb = np.array([r["schedule"] == "s3" and r["scheduled_offset_s"] % bp["burst_cycle_s"] < burst_len for r in rs])
    rest = (sched == "s3") & ~inb
    a, b = slow[sched == "s1"].astype(float), slow[sched == "s3"].astype(float)
    diff = [b[rng.integers(0, len(b), len(b))].mean() - a[rng.integers(0, len(a), len(a))].mean()
            for _ in range(A.N_BOOT)] if len(a) and len(b) else []
    by_pattern = {}
    for pid in [p for p in A.ORDER if any(r["pattern"] == p for r in rs)]:
        m = np.array([r["pattern"] == pid for r in rs])
        by_pattern[pid] = {"p50_s": round(float(np.median(o[m])), 2),
                           "in_runtime_p50_s": round(float(np.median([r["in_runtime_wall_s"] for r in rs
                                                                      if r["pattern"] == pid])), 2)}
    return {
        "post_hoc": True, "n": len(rs), "min_s": round(float(o.min()), 2), "p50_s": round(float(np.median(o)), 2),
        "p90_s": round(float(np.quantile(o, 0.9)), 2), "max_s": round(float(o.max()), 2),
        "fast_mode_p50_s": round(float(np.median(o[~slow])), 2),
        "slow_mode_p50_s": round(float(np.median(o[slow])), 2) if slow.any() else None,
        "slow_threshold_s": SLOW_START_S, "n_slow": int(slow.sum()), "share_slow": round(float(slow.mean()), 3),
        "share_slow_s1": round(float(a.mean()), 3) if len(a) else None,
        "share_slow_s3": round(float(b.mean()), 3) if len(b) else None,
        "share_slow_s3_minus_s1_ci95": ([round(float(np.quantile(diff, 0.025)), 3),
                                         round(float(np.quantile(diff, 0.975)), 3)] if diff else None),
        "share_slow_in_burst": round(float(slow[inb].mean()), 3) if inb.any() else None,
        "share_slow_out_of_burst": round(float(slow[rest].mean()), 3) if rest.any() else None,
        "n_in_runtime_over_30s": int(sum(r["in_runtime_wall_s"] > 30 for r in rs)),
        "max_in_runtime_s": round(float(max(r["in_runtime_wall_s"] for r in rs)), 1),
        "by_pattern": by_pattern}


def august_outside(results: Path = RESULTS) -> dict | None:
    """The same difference in the August 2026 structure run (sequential requests, a new session each)."""
    out = {}
    for pid in A.ORDER:
        f = results / f"all7_{pid}.jsonl"
        if not f.exists():
            return None
        rs = [json.loads(x) for x in f.read_text().splitlines() if x.strip()]
        o = [r["client_latency_s"] - r["in_runtime_wall_s"] for r in rs
             if r.get("client_latency_s") is not None and r.get("in_runtime_wall_s") is not None]
        if not o:
            return None
        out[pid] = {"n": len(o), "p50_s": round(float(np.median(o)), 2),
                    "share_under_2s": round(float(np.mean(np.array(o) < 2.0)), 3)}
    meds = [v["p50_s"] for v in out.values()]
    n = sum(v["n"] for v in out.values())
    under = sum(round(v["share_under_2s"] * v["n"]) for v in out.values())
    return {"post_hoc": True, "by_pattern": out, "p50_range_s": [min(meds), max(meds)], "n": n, "n_under_2s": int(under)}


def compare(res: dict, other_prefix: str, bp: dict) -> dict | None:
    """Post hoc: medians of this run against an earlier run of the same runtimes, cell by cell."""
    recs = A.load(other_prefix)
    if not recs:
        return None
    oth = A.analyse(recs, bp)
    cells = {}
    for k, c in oth["cells"].items():
        if k in res["cells"] and c["p50_s"] and res["cells"][k]["p50_s"]:
            cells[k] = {"other_p50_s": c["p50_s"], "this_p50_s": res["cells"][k]["p50_s"],
                        "other_over_this": round(c["p50_s"] / res["cells"][k]["p50_s"], 3)}
    ratios = [v["other_over_this"] for v in cells.values()]
    return {"post_hoc": True, "prefix": other_prefix, "patterns": sorted({k.split(":")[0] for k in cells}),
            "n_per_cell": sorted({c["n"] for c in oth["cells"].values()}), "requests": oth["totals"]["requests"],
            "ok": oth["totals"]["ok"], "cells": cells,
            "p50_ratio_range": [min(ratios), max(ratios)] if ratios else None,
            "s3_over_s1": oth["s3_over_s1"],
            "s3_over_s1_p90_intervals_including_1": sorted(
                p for p, v in oth["s3_over_s1"].items() if v["p90_ci95"] and v["p90_ci95"][0] <= 1 <= v["p90_ci95"][1])}


def analyse(records: list[dict], bp: dict, meta: dict | None = None) -> dict:
    res = A.analyse(records, bp)
    res["structure"] = structure(records)
    flagged = sorted(k for k, c in res["cells"].items() if c["n"] and (c["n"] - c["n_ok"]) / c["n"] > FAIL_LIMIT)
    res["cells_over_failure_limit"] = flagged
    pred: dict = {}
    for pid, v in res["s3_over_s1"].items():
        ci = v["p90_ci95"]
        usable = ci is not None and not any(k.startswith(pid + ":") for k in flagged)
        pred[pid] = {"p90_ratio": v["p90"], "p90_ci95": ci, "interpreted": usable,
                     "interval_includes_1": bool(usable and ci[0] <= 1.0 <= ci[1]),
                     "interval_wholly_above_1": bool(usable and ci[0] > 1.0),
                     "interval_wholly_below_1": bool(usable and ci[1] < 1.0)}
    res["prediction"] = {
        "statement": "for every pattern the 95% interval of the S3/S1 p90 ratio includes 1",
        "by_pattern": pred,
        "holds_for": sorted(p for p, v in pred.items() if v["interval_includes_1"]),
        "fails_for": sorted(p for p, v in pred.items() if v["interpreted"] and not v["interval_includes_1"]),
        "not_interpreted": sorted(p for p, v in pred.items() if not v["interpreted"])}
    res["outside_runtime"] = outside(records, bp)
    st = res["structure"]
    res["totals"].update({
        "structure_all_match": sorted(p for p, v in st.items() if v["all_match"]),
        "structure_mismatch": sorted(p for p, v in st.items() if not v["all_match"]),
        "prediction_holds": len(res["prediction"]["holds_for"]),
        "prediction_fails": len(res["prediction"]["fails_for"])})
    if meta:
        res["plan"] = {k: meta.get(k) for k in ("plan_sha256", "n", "rates_rps", "started_unix", "model_id", "region")}
        res["resumptions"] = meta.get("resumptions", [])
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--prefix", default="rt1")
    ap.add_argument("--compare", default=None, help="prefix of an earlier run of the same runtimes (post hoc)")
    a = ap.parse_args(argv)
    recs = A.load(a.prefix)
    if not recs:
        raise SystemExit(f"no records for prefix {a.prefix} in {RESULTS}")
    mp = RESULTS / f"{a.prefix}_plan.json"
    res = analyse(recs, A.burst_params(), json.loads(mp.read_text()) if mp.exists() else None)
    res["prefix"] = a.prefix
    res["august_structure_run_outside_runtime"] = august_outside()
    if a.compare:
        res["earlier_run"] = compare(res, a.compare, A.burst_params())
    (RESULTS / f"{a.prefix}_analysis.json").write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps({"totals": res["totals"], "prediction": res["prediction"]["by_pattern"],
                      "structure": {p: (v["n_matching"], v["n_ok"]) for p, v in res["structure"].items()}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
