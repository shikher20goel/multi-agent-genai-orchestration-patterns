"""Analyze the managed-runtime load arm from its per-request records.

The arm (``anchor/agentcore/run_openloop_arm.py``) issues the study's S1
(Poisson) and S3 (burst) arrival schedules to the seven pattern runtimes that
were deployed on Amazon Bedrock AgentCore Runtime in August 2026. Each request
is one runtime invocation in a new runtime session; the released pattern
module runs inside the runtime and calls the live model and the other managed
services from there. Latency is measured by the client from the scheduled
arrival time, so a request that had to wait is charged for the wait.

What the numbers can and cannot support. Each runtime runs the whole pattern
inside one invocation, and the released modules run a pattern's parallel
branches one after another, so wall-clock latency is NOT comparable across
patterns. A pattern is compared only with itself: S3 against S1, and, within
S3, requests that arrived in a burst window against those that did not. The
runtimes have no event bus between stages, so this arm says nothing about the
elasticity of a bus consumer pool; it describes how a managed agent runtime
admits a burst of whole-pattern requests.

Statistics. With 60 requests per cell the 99th percentile is the largest
value, so the median and the 90th percentile are reported, with the maximum
shown as such. Ratios carry a percentile-bootstrap 95% interval (10,000
resamples of each cell, seed 42), which describes resampling within one run
of each cell. Nothing here calls a model or a cloud service.

Usage:
    python scripts/analyze_runtime_load.py --prefix rtload1
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

RESULTS = Path(__file__).resolve().parents[1] / "anchor" / "results"
ORDER = ("P1", "P2", "P3", "P4", "P5", "P6", "P7")
N_BOOT = 10000


def load(prefix: str, results: Path = RESULTS) -> list[dict]:
    """Records of one arm: ``<prefix>_records.jsonl`` and/or ``<prefix>_<pattern>_records.jsonl``."""
    files = [results / f"{prefix}_records.jsonl"] + [results / f"{prefix}_{p}_records.jsonl" for p in ORDER]
    out: list[dict] = []
    for f in files:
        if f.exists():
            out += [json.loads(x) for x in f.read_text().splitlines() if x.strip()]
    return out


def burst_params() -> dict:
    from agentorch.config import load_config
    s3 = load_config().scenarios.s3
    return {"burst_factor": float(s3.burst_factor), "burst_fraction": float(s3.burst_fraction),
            "burst_cycle_s": float(s3.get("burst_cycle_s", 60.0))}


def peak_in_flight(rs: list[dict]) -> int:
    """Largest number of requests in flight at once, from scheduled arrival to completion."""
    ev = sorted([(r["scheduled_offset_s"], 1) for r in rs] +
                [(r["scheduled_offset_s"] + r["latency_s"], -1) for r in rs], key=lambda e: (e[0], e[1]))
    cur = peak = 0
    for _, d in ev:
        cur += d
        peak = max(peak, cur)
    return peak


def boot_ratio(num, den, q: float, rng) -> list[float] | None:
    a, b = np.asarray(num, dtype=float), np.asarray(den, dtype=float)
    if len(a) < 2 or len(b) < 2:
        return None
    ia = rng.integers(0, len(a), size=(N_BOOT, len(a)))
    ib = rng.integers(0, len(b), size=(N_BOOT, len(b)))
    r = np.quantile(a[ia], q, axis=1) / np.quantile(b[ib], q, axis=1)
    return [round(float(np.quantile(r, 0.025)), 3), round(float(np.quantile(r, 0.975)), 3)]


def analyse(records: list[dict], bp: dict) -> dict:
    rng = np.random.default_rng(42)
    burst_len = bp["burst_fraction"] * bp["burst_cycle_s"]
    out: dict = {"evidence_class": "live", "burst": bp, "cells": {}, "s3_over_s1": {}, "s3_burst_over_rest_p50": {},
                 "comparable_across_patterns": False, "tests_bus_elasticity": False}
    for pid in [p for p in ORDER if any(r["pattern"] == p for r in records)]:
        lat: dict[str, list[float]] = {}
        for kind in ("s1", "s3"):
            rs = [r for r in records if r["pattern"] == pid and r["schedule"] == kind]
            if not rs:
                continue
            ok = [r["latency_s"] for r in rs if r["status"] == "ok"]
            lat[kind] = ok
            status: dict[str, int] = {}
            for r in rs:
                status[r["status"]] = status.get(r["status"], 0) + 1
            span = max(r["scheduled_offset_s"] for r in rs)
            out["cells"][f"{pid}:{kind}"] = {
                "n": len(rs), "n_ok": len(ok), "status": status,
                "p50_s": round(float(np.median(ok)), 3) if ok else None,
                "p90_s": round(float(np.quantile(ok, 0.9)), 3) if ok else None,
                "max_s": round(float(np.max(ok)), 3) if ok else None,
                "schedule_span_s": round(float(span), 1),
                "offered_rps": round(len(rs) / span, 4) if span > 0 else None,
                "peak_in_flight": peak_in_flight(rs)}
        if lat.get("s1") and lat.get("s3"):
            out["s3_over_s1"][pid] = {
                "p50": round(float(np.median(lat["s3"]) / np.median(lat["s1"])), 3),
                "p50_ci95": boot_ratio(lat["s3"], lat["s1"], 0.5, rng),
                "p90": round(float(np.quantile(lat["s3"], 0.9) / np.quantile(lat["s1"], 0.9)), 3),
                "p90_ci95": boot_ratio(lat["s3"], lat["s1"], 0.9, rng),
                "max": round(float(np.max(lat["s3"]) / np.max(lat["s1"])), 3)}
        s3 = [r for r in records if r["pattern"] == pid and r["schedule"] == "s3" and r["status"] == "ok"]
        inb = [r["latency_s"] for r in s3 if r["scheduled_offset_s"] % bp["burst_cycle_s"] < burst_len]
        rest = [r["latency_s"] for r in s3 if r["scheduled_offset_s"] % bp["burst_cycle_s"] >= burst_len]
        if len(inb) >= 2 and len(rest) >= 2:
            out["s3_burst_over_rest_p50"][pid] = {
                "n_burst": len(inb), "n_rest": len(rest),
                "ratio": round(float(np.median(inb) / np.median(rest)), 3),
                "ci95": boot_ratio(inb, rest, 0.5, rng)}
    cells = out["cells"].values()
    ratios = [v["p50"] for v in out["s3_over_s1"].values()]
    ratios90 = [v["p90"] for v in out["s3_over_s1"].values()]
    out["totals"] = {
        "patterns": len(out["s3_over_s1"]), "cells": len(out["cells"]),
        "requests": sum(c["n"] for c in cells), "ok": sum(c["n_ok"] for c in cells),
        "not_ok": sum(c["n"] - c["n_ok"] for c in cells),
        "throttled": sum(n for c in cells for s, n in c["status"].items() if "Throttl" in s),
        "peak_in_flight_max": max((c["peak_in_flight"] for c in cells), default=0),
        "s3_over_s1_p50_range": [min(ratios), max(ratios)] if ratios else None,
        "s3_over_s1_p90_range": [min(ratios90), max(ratios90)] if ratios90 else None}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--prefix", default="rtload1")
    a = ap.parse_args(argv)
    recs = load(a.prefix)
    if not recs:
        raise SystemExit(f"no records for prefix {a.prefix} in {RESULTS}")
    res = analyse(recs, burst_params())
    res["prefix"] = a.prefix
    (RESULTS / f"{a.prefix}_analysis.json").write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps({"totals": res["totals"], "s3_over_s1": res["s3_over_s1"],
                      "s3_burst_over_rest_p50": res["s3_burst_over_rest_p50"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
