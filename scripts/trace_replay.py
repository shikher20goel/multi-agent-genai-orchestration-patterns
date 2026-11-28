"""Emulated study under trace-shaped arrivals (reviewer response, R3-5).

Re-runs the bursty scenario S3 for all seven patterns on both emulated
platforms with the synthetic piecewise-Poisson arrival schedule replaced
by inter-arrival windows from the public BurstGPT production trace
(``agentorch.rig.tracereplay``). Everything else - work items, latency
model, service pool, probe, seeds, n, rho - is the seeded study's.

For each of the eight fixed trace windows it reports, against the
seeded-study values recomputed in the same process:

1. the burstiness of the offered schedule (CV of inter-arrival gaps and
   peak-to-mean arrival count) next to the synthetic S3 schedule's;
2. whether the two S3-dependent headline contrasts still hold:
   choreography burst absorption (P3's S3/S1 p99 inflation below P1's and
   P2's, per platform) and the human-step-bound tail (P6 highest p99);
3. Kendall tau between the traced and the synthetic S3 median-latency
   ordering of the seven patterns, per platform.

Nothing is tuned: windows were fixed by ``extract_trace_windows.py``
before any outcome was computed, and all eight are reported.

Usage::

    python -m scripts.trace_replay [--figures figures/] [--n 500]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import kendalltau

from agentorch.config import load_config
from agentorch.rig.loadgen import run_condition
from agentorch.rig.tracereplay import (coefficient_of_variation, load_windows,
                                       peak_to_mean, trace_arrivals)
from agentorch.telemetry import TelemetrySink
from agentorch.types import PatternId, Platform, ScenarioId


def _run(pattern_id, platform, scenario, n, cfg, arrivals_fn=None):
    sink = TelemetrySink()
    stats, _ = run_condition(pattern_id, platform, scenario, n=n, cfg=cfg,
                             sink=sink, arrivals_fn=arrivals_fn)
    lat = np.array([r.latency_ms for r in sink.latency])
    return {"p50_ms": float(np.median(lat)),
            "p99_ms": float(np.quantile(lat, 0.99)),
            "cv": coefficient_of_variation(np.array(stats.submit_ts)),
            "peak_to_mean": peak_to_mean(np.array(stats.submit_ts))}


def run(figures_dir: Path, n: int) -> dict:
    cfg = load_config()
    windows = load_windows()
    rows: list[dict] = []
    base: dict[tuple, dict] = {}
    for pid in PatternId:
        for pl in Platform:
            for sc in (ScenarioId.S1, ScenarioId.S3):
                base[(pid.value, pl.value, sc.value)] = _run(pid, pl, sc, n, cfg)
                rows.append({"arrival": "synthetic", "window": "",
                             "pattern": pid.value, "platform": pl.value,
                             "scenario": sc.value,
                             **base[(pid.value, pl.value, sc.value)]})
    traced: dict[tuple, dict] = {}
    for w in windows:
        fn = lambda n_, rate, w=w: trace_arrivals(w, n_, rate)
        for pid in PatternId:
            for pl in Platform:
                r = _run(pid, pl, ScenarioId.S3, n, cfg, arrivals_fn=fn)
                traced[(w.window_id, pid.value, pl.value)] = r
                rows.append({"arrival": "burstgpt", "window": w.window_id,
                             "pattern": pid.value, "platform": pl.value,
                             "scenario": "S3", **r})

    pats = [p.value for p in PatternId]
    summary: dict = {"evidence_class": "simulation", "n": n,
                     "trace": "BurstGPT_1 (CC BY 4.0), 8 fixed windows",
                     "synthetic_s3": {}, "windows": {}}
    for pl in Platform:
        any_p = base[("P1", pl.value, "S3")]
        summary["synthetic_s3"][pl.value] = {
            "cv": round(any_p["cv"], 3),
            "peak_to_mean": round(any_p["peak_to_mean"], 3),
            "inflation": {p: round(base[(p, pl.value, "S3")]["p99_ms"]
                                   / base[(p, pl.value, "S1")]["p99_ms"], 3)
                          for p in pats}}
    absorb_hold = hitl_hold = cells = 0
    taus: list[float] = []
    for w in windows:
        entry: dict = {}
        for pl in Platform:
            infl = {p: traced[(w.window_id, p, pl.value)]["p99_ms"]
                    / base[(p, pl.value, "S1")]["p99_ms"] for p in pats}
            p99 = {p: traced[(w.window_id, p, pl.value)]["p99_ms"] for p in pats}
            absorb = infl["P3"] < infl["P1"] and infl["P3"] < infl["P2"]
            hitl = p99["P6"] == max(p99.values())
            tau, _ = kendalltau(
                [base[(p, pl.value, "S3")]["p50_ms"] for p in pats],
                [traced[(w.window_id, p, pl.value)]["p50_ms"] for p in pats])
            any_p = traced[(w.window_id, "P1", pl.value)]
            entry[pl.value] = {
                "cv": round(any_p["cv"], 3),
                "peak_to_mean": round(any_p["peak_to_mean"], 3),
                "inflation": {p: round(v, 3) for p, v in infl.items()},
                "choreography_burst_absorption": bool(absorb),
                "hitl_tail_dominant": bool(hitl),
                "kendall_tau_vs_synthetic_s3": round(float(tau), 4)}
            cells += 1
            absorb_hold += int(absorb)
            hitl_hold += int(hitl)
            taus.append(float(tau))
        summary["windows"][w.window_id] = entry
    summary["totals"] = {
        "window_platform_cells": cells,
        "choreography_burst_absorption_holds": absorb_hold,
        "hitl_tail_dominant_holds": hitl_hold,
        "kendall_tau_mean": round(float(np.mean(taus)), 4),
        "kendall_tau_min": round(float(np.min(taus)), 4),
        "kendall_tau_max": round(float(np.max(taus)), 4)}
    figures_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).round(3).to_csv(figures_dir / "trace_replay.csv",
                                       index=False)
    (figures_dir / "trace_replay_summary.json").write_text(
        json.dumps(summary, indent=2))
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--figures", default="figures/")
    ap.add_argument("--n", type=int, default=500)
    args = ap.parse_args(argv)
    s = run(Path(args.figures), args.n)
    print(json.dumps(s["synthetic_s3"], indent=1))
    for wid, e in s["windows"].items():
        for pl, v in e.items():
            print(wid, pl, "cv", v["cv"], "P3/P1/P2 inflation",
                  v["inflation"]["P3"], v["inflation"]["P1"],
                  v["inflation"]["P2"], "absorb", v["choreography_burst_absorption"],
                  "hitl", v["hitl_tail_dominant"], "tau",
                  v["kendall_tau_vs_synthetic_s3"])
    print(json.dumps(s["totals"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
