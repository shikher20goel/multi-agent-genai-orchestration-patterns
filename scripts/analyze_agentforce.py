"""Analyze the Agentforce arm from its per-request records.

The arm issues each pattern's call sequence against one activated Agentforce
agent through the Salesforce Agent API (``anchor.factorial.agentforce_model``).
It was made in more than one run, because partway through a run the agent
begins to return HTTP 200 with a generic error text and resumes only after a
wait; the likely cause is a free org's hourly model allowance. This script applies one rule to every cell of every run and reports
what the rule excluded.

Rule. A cell (variant, schedule) of a run is admitted only if none of its
requests met the agent's generic error text. The first two runs (af1, af2)
were made before the adapter recognized that text, so there it can be
identified only in a request's FINAL reply, by its length (46 characters)
together with a reply that does not parse; an intermediate call that returned
it would not show. The third run (af3) rejects the text on any call, which is
why it is listed first and its cells are preferred. Where more than one
run holds an admitted cell for the same (variant, schedule), the first in
``--runs`` order is used. Excluded cells are listed with their counts. The
cell-by-cell driver used for the later runs applies the same rule as it goes:
it throws away an attempt in which any call ended in that text and repeats the
cell. Those attempts are not in the records; their counts, from the driver's
log, are listed too.

Statistics. n is 15 per cell, so only medians are reported. Ratios of
medians carry a percentile-bootstrap 95% interval (10,000 resamples of each
cell, seed 42); it describes resampling within one run of each cell and is
wide at this sample size. Nothing here calls a model or a cloud service.

Usage:
    python scripts/analyze_agentforce.py --runs af3,af1,af2 --out agentforce_arm
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

RESULTS = Path(__file__).resolve().parents[1] / "anchor" / "results"
FALLBACK_CHARS = 46          # len("Sorry, it looks like something has gone wrong.")
N_BOOT = 10000
ORDER = ("P1", "P2", "P3e", "P3f", "P4", "P5", "P6", "P7")


def is_fallback(r: dict) -> bool:
    return "AgentFallback" in r.get("status", "") or (
        r.get("reply_chars") == FALLBACK_CHARS and not r.get("parsed", False))


def boot_ratio(num, den, rng) -> list[float]:
    a, b = np.asarray(num, dtype=float), np.asarray(den, dtype=float)
    ia = rng.integers(0, len(a), size=(N_BOOT, len(a)))
    ib = rng.integers(0, len(b), size=(N_BOOT, len(b)))
    r = np.median(a[ia], axis=1) / np.median(b[ib], axis=1)
    return [round(float(np.quantile(r, 0.025)), 3), round(float(np.quantile(r, 0.975)), 3)]


def analyse(runs: list[str]) -> dict:
    admitted: dict[tuple[str, str], tuple[str, list[dict]]] = {}
    excluded, duplicates = [], []
    for run in runs:
        path = RESULTS / f"{run}_records.jsonl"
        if not path.exists():
            continue
        cells: dict[tuple[str, str], list[dict]] = {}
        for line in path.read_text().splitlines():
            r = json.loads(line)
            cells.setdefault((r["variant"], r["schedule"]), []).append(r)
        for key, rs in cells.items():
            bad = sum(is_fallback(r) for r in rs)
            if bad:
                excluded.append({"run": run, "variant": key[0], "schedule": key[1], "n": len(rs),
                                 "generic_error_replies": bad})
            elif key not in admitted:
                admitted[key] = (run, rs)
            else:                       # a clean cell from a later-listed run: reported, not used
                x = [r["latency_s"] for r in rs if r["status"] == "ok"]
                duplicates.append({"run": run, "variant": key[0], "schedule": key[1], "n": len(rs),
                                   "strict_success": sum(bool(r.get("correct")) for r in rs),
                                   "p50_s": round(float(np.median(x)), 3) if x else None,
                                   "used_run": admitted[key][0]})
    discarded = []                 # attempts the cell-by-cell driver threw away and repeated; only their counts are kept
    for run in runs:
        log = RESULTS / f"{run}_driver_log.jsonl"
        for line in (log.read_text().splitlines() if log.exists() else []):
            e = json.loads(line)
            if e.get("event") == "cell_done" and e.get("fallback"):
                discarded.append({"run": run, "cell": e["cell"], "n": e["n"], "generic_error_replies": e["fallback"]})
    kept = sum(len((RESULTS / f"{run}_discarded.jsonl").read_text().splitlines())
               for run in runs if (RESULTS / f"{run}_discarded.jsonl").exists())
    rng = np.random.default_rng(42)
    lat = {k: [r["latency_s"] for r in rs if r["status"] == "ok"] for k, (_, rs) in admitted.items()}
    out: dict = {"evidence_class": "live", "platform": "Salesforce Agentforce (Agent API), one Developer Edition org",
                 "runs": runs, "n_cells_admitted": len(admitted), "n_requests_admitted": sum(len(rs) for _, rs in admitted.values()),
                 "interval": "95% percentile bootstrap of a ratio of medians, seed 42, 10,000 resamples; within one run",
                 "cells": {}, "excluded_cells": excluded,
                 "n_requests_excluded": sum(e["n"] for e in excluded),
                 "attempts_discarded_by_driver": discarded, "discarded_attempt_records_kept": kept,
                 "clean_cells_not_used": duplicates, "design_cells": 2 * len(ORDER),
                 "cells_without_admitted_attempt": [f"{v}|{k}" for k in ("s1", "s3") for v in ORDER
                                                    if (v, k) not in admitted],
                 "admitted_cells_by_run": {run: sum(1 for r, _ in admitted.values() if r == run) for run in runs}}
    for (v, k) in sorted(admitted, key=lambda x: (x[1], ORDER.index(x[0]))):
        run, rs = admitted[(v, k)]
        ok = [r for r in rs if r["status"] == "ok"]
        x = lat[(v, k)]
        out["cells"][f"{v}|{k}"] = {
            "run": run, "n": len(rs), "n_completed": len(ok),
            "invocations": int(ok[0]["invocations"]) if ok else None,
            "signature_ok": sum(bool(r.get("signature_ok")) for r in ok),
            "strict_success": sum(bool(r.get("correct")) for r in ok),
            "parsed": sum(bool(r.get("parsed")) for r in ok),
            "answer_correct": sum(bool(r.get("answer_correct")) for r in ok),
            "offered_rate_rps": rs[0].get("offered_rate_rps"),
            "p50_s": round(float(np.median(x)), 3) if x else None,
            "min_s": round(min(x), 3) if x else None, "max_s": round(max(x), 3) if x else None}
    def ratio(a, b):
        return {"ratio": round(float(np.median(lat[a]) / np.median(lat[b])), 3), "ci95": boot_ratio(lat[a], lat[b], rng)}

    out["p50_over_pipeline"] = {f"{v}|{k}": ratio((v, k), ("P2", k)) for (v, k) in admitted
                                if v != "P2" and ("P2", k) in admitted and lat[(v, k)] and lat[("P2", k)]}
    out["s3_over_s1_p50"] = {v: ratio((v, "s3"), (v, "s1")) for v in ORDER
                             if (v, "s1") in admitted and (v, "s3") in admitted and lat[(v, "s1")] and lat[(v, "s3")]}
    for v, x in out["s3_over_s1_p50"].items():          # the two cells of a ratio were offered different rates
        x["offered_rate_s3_over_s1"] = round(admitted[(v, "s3")][1][0]["offered_rate_rps"]
                                             / admitted[(v, "s1")][1][0]["offered_rate_rps"], 3)
    out["fixed_over_elastic_p50"] = {k: ratio(("P3f", k), ("P3e", k)) for k in ("s1", "s3")
                                     if ("P3f", k) in admitted and ("P3e", k) in admitted}
    done = [c for c in out["cells"].values() if c["n_completed"]]
    out["totals"] = {"n_completed": sum(c["n_completed"] for c in done), "signature_ok": sum(c["signature_ok"] for c in done),
                     "strict_success": sum(c["strict_success"] for c in done), "parsed": sum(c["parsed"] for c in done),
                     "answer_correct": sum(c["answer_correct"] for c in done)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", default="af3,af1,af2")
    ap.add_argument("--out", default="agentforce_arm")
    a = ap.parse_args(argv)
    out = analyse([r for r in a.runs.split(",") if r])
    (RESULTS / f"{a.out}_analysis.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({k: (c["n_completed"], c["strict_success"], c["p50_s"]) for k, c in out["cells"].items()}))
    print("excluded:", [(e["run"], e["variant"], e["schedule"], e["generic_error_replies"]) for e in out["excluded_cells"]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
