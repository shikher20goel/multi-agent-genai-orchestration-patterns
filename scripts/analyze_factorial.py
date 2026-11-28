"""Analyse a live factorial run from its per-request records.

Reads ``anchor/results/<prefix>_records.jsonl`` (written by
``anchor.factorial.run_factorial``) and writes, next to it,

    <prefix>_analysis.json   every number the manuscript reports
    <prefix>_cells.csv       one row per cell

Nothing here calls a model or a cloud service. All intervals are seeded
(seed 42) so the file is reproducible from the records.

Statistics, and why these:
  * n is 30 per cell, so the tail estimate is the 90th percentile, not the
    99th; a p99 of 30 observations is the maximum.
  * Burst inflation is the S3/S1 ratio of a latency quantile within one
    (variant, model, concurrency) triple, with a percentile-bootstrap 95%
    interval (10,000 resamples of each cell, resampled independently).
  * Task success and grounding are proportions over completed requests.
    Each cell asks the same 30 questions at temperature 0, so the four
    cells of a (variant, model) pair are repeats of 30 questions, not 120
    independent trials: the 95% interval resamples QUESTIONS (cluster
    bootstrap), not requests.
  * The elastic-versus-fixed contrast for the choreography is the ratio of
    the two pools' p90 within one (model, concurrency, schedule) triple,
    with the same bootstrap.
  * Requests that failed are reported, never dropped silently: latency
    statistics use completed requests only and the completed count is given.

Usage:
    python scripts/analyze_factorial.py --prefix factorial1
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "anchor" / "results"
PATTERNS = ("P1", "P2", "P3e", "P3f", "P3qe", "P3qf", "P4", "P4d", "P5", "P5g", "P6", "P6g", "P7")
POOL_PAIRS = (("P3e", "P3f"), ("P3qe", "P3qf"))             # (elastic, fixed) consumer pools
SEED = 42
N_BOOT = 10_000


def cluster_ci(rows: list[dict], field: str, rng) -> list[float] | None:
    """95% interval for mean(field), resampling questions with replacement."""
    by_q: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by_q[r["task_id"]].append(float(r[field]))
    if len(by_q) < 5:
        return None
    sums = np.array([sum(v) for v in by_q.values()])
    cnts = np.array([len(v) for v in by_q.values()])
    idx = rng.integers(0, len(sums), size=(N_BOOT, len(sums)))
    m = sums[idx].sum(axis=1) / cnts[idx].sum(axis=1)
    return [float(np.quantile(m, 0.025)), float(np.quantile(m, 0.975))]


def q(xs, p: float) -> float | None:
    return float(np.quantile(np.asarray(xs, dtype=float), p)) if len(xs) else None


def boot_ratio(num, den, p: float, rng) -> tuple[float, float] | None:
    """Percentile-bootstrap 95% interval for q_p(num) / q_p(den)."""
    if len(num) < 5 or len(den) < 5:
        return None
    a, b = np.asarray(num, dtype=float), np.asarray(den, dtype=float)
    ia = rng.integers(0, len(a), size=(N_BOOT, len(a)))
    ib = rng.integers(0, len(b), size=(N_BOOT, len(b)))
    r = np.quantile(a[ia], p, axis=1) / np.quantile(b[ib], p, axis=1)
    return (float(np.quantile(r, 0.025)), float(np.quantile(r, 0.975)))


def kendall_tau(x, y) -> float:
    """Kendall tau-b; small n, so the O(n^2) form is fine."""
    n, conc, disc, tx, ty = len(x), 0, 0, 0, 0
    for i in range(n):
        for j in range(i + 1, n):
            dx, dy = x[i] - x[j], y[i] - y[j]
            if dx == 0 and dy == 0:
                continue
            if dx == 0:
                tx += 1
            elif dy == 0:
                ty += 1
            elif dx * dy > 0:
                conc += 1
            else:
                disc += 1
    den = math.sqrt((conc + disc + tx) * (conc + disc + ty))
    return (conc - disc) / den if den else float("nan")


def short(model: str) -> str:
    return model.split(".")[-1].replace("-v1:0", "").replace("nova-", "")


def analyse(records: list[dict]) -> tuple[dict, list[dict]]:
    rng = np.random.default_rng(SEED)
    cells: dict[tuple, list[dict]] = defaultdict(list)
    for r in records:
        cells[(r["variant"], r["model"], r["concurrency"], r["schedule"])].append(r)
    models = sorted({k[1] for k in cells})
    levels = sorted({k[2] for k in cells})
    variants = [v for v in PATTERNS if any(k[0] == v for k in cells)]

    rows, lat = [], {}
    for (v, m, c, s), rs in sorted(cells.items(), key=lambda kv: (
            PATTERNS.index(kv[0][0]), kv[0][1], kv[0][2], kv[0][3])):
        ok = [r for r in rs if r["status"] == "ok"]
        xs = [r["latency_s"] for r in ok]
        lat[(v, m, c, s)] = xs
        errs = Counter(r["status"] for r in rs if r["status"] != "ok")
        kc, kg = sum(r["correct"] for r in ok), sum(r["grounded"] for r in ok)
        rows.append({
            "variant": v, "model": short(m), "concurrency": c, "schedule": s,
            "n": len(rs), "n_ok": len(ok),
            "n_throttled": sum("Throttl" in r["status"] for r in rs),
            "errors": dict(errs),
            "offered_rate_rps": rs[0].get("offered_rate_rps"),
            "p50_s": q(xs, 0.50), "p90_s": q(xs, 0.90), "p95_s": q(xs, 0.95),
            "max_s": max(xs) if xs else None,
            "mean_s": float(np.mean(xs)) if xs else None,
            "task_success": kc / len(ok) if ok else None,
            "grounding": kg / len(ok) if ok else None,
            "escalation_rate": (sum(r["escalated"] for r in ok) / len(ok)) if ok else None,
            "signature_ok": sum(bool(r["signature_ok"]) for r in ok),
            "mean_invocations": float(np.mean([r["invocations"] for r in ok])) if ok else None,
            "mean_service_calls": float(np.mean([r["service_calls"] for r in ok])) if ok else None,
            "mean_tokens_in": float(np.mean([r["tokens_in"] for r in ok])) if ok else None,
            "mean_tokens_out": float(np.mean([r["tokens_out"] for r in ok])) if ok else None,
        })

    inflation = {}
    for v in variants:
        for m in models:
            for c in levels:
                a, b = lat.get((v, m, c, "s3"), []), lat.get((v, m, c, "s1"), [])
                if not a or not b:
                    continue
                e = {"n_s1": len(b), "n_s3": len(a)}
                for name, p in (("p50", 0.50), ("p90", 0.90)):
                    ci = boot_ratio(a, b, p, rng)
                    e[name] = q(a, p) / q(b, p)
                    e[name + "_ci95"] = list(ci) if ci else None
                inflation[f"{v}|{short(m)}|{c}"] = e

    # Any other schedule (S2, a trace window) against S1, same statistic.
    other = {}
    for sched in sorted({k[3] for k in cells} - {"s1", "s3"}):
        for v in variants:
            for m in models:
                for c in levels:
                    a, b = lat.get((v, m, c, sched), []), lat.get((v, m, c, "s1"), [])
                    if a and b:
                        ci = boot_ratio(a, b, 0.90, rng)
                        other.setdefault(sched, {})[f"{v}|{short(m)}|{c}"] = {
                            "p90": q(a, 0.9) / q(b, 0.9), "p90_ci95": list(ci) if ci else None,
                            "p50": q(a, 0.5) / q(b, 0.5), "n": len(a), "n_s1": len(b)}

    by_variant_model = {}
    for v in variants:
        for m in models:
            rs = [r for k, x in cells.items() if k[0] == v and k[1] == m for r in x]
            ok = [r for r in rs if r["status"] == "ok"]
            kc, kg = sum(r["correct"] for r in ok), sum(r["grounded"] for r in ok)
            ke = sum(r["escalated"] for r in ok)
            by_variant_model[f"{v}|{short(m)}"] = {
                "n": len(rs), "n_ok": len(ok),
                "n_questions": len({r["task_id"] for r in ok}),
                "task_success": kc / len(ok) if ok else None,
                "task_success_ci95": cluster_ci(ok, "correct", rng),
                "task_success_counting_failed_requests": kc / len(rs) if rs else None,
                "grounding": kg / len(ok) if ok else None,
                "grounding_ci95": cluster_ci(ok, "grounded", rng),
                "escalation_rate": ke / len(ok) if ok else None,
                "mean_tokens_in": float(np.mean([r["tokens_in"] for r in ok])) if ok else None,
                "mean_tokens_out": float(np.mean([r["tokens_out"] for r in ok])) if ok else None,
                "mean_invocations": float(np.mean([r["invocations"] for r in ok])) if ok else None,
            }

    # Success by task kind, pooled over variants (is one kind driving failures?)
    by_kind = {}
    for kind in sorted({r["kind"] for r in records}):
        ok = [r for r in records if r["kind"] == kind and r["status"] == "ok"]
        kc = sum(r["correct"] for r in ok)
        by_kind[kind] = {"n_ok": len(ok), "task_success": kc / len(ok) if ok else None}

    # Elastic versus fixed consumer pool for the choreography variant.
    p3 = {}
    for el, fx in POOL_PAIRS:
        tag = "" if el == "P3e" else "managed|"
        for m in models:
            for c in levels:
                e, f = inflation.get(f"{el}|{short(m)}|{c}"), inflation.get(f"{fx}|{short(m)}|{c}")
                ref = inflation.get(f"P1|{short(m)}|{c}")
                key = f"{tag}{short(m)}|{c}"
                if e and f:
                    p3[key] = {
                        "elastic_p90_inflation": e["p90"], "elastic_ci95": e["p90_ci95"],
                        "fixed_p90_inflation": f["p90"], "fixed_ci95": f["p90_ci95"],
                        "supervisor_p90_inflation": ref["p90"] if ref else None,
                        "supervisor_ci95": ref["p90_ci95"] if ref else None,
                        "elastic_p90_s3_s": q(lat[(el, m, c, "s3")], 0.9),
                        "fixed_p90_s3_s": q(lat[(fx, m, c, "s3")], 0.9)}
                for s in sorted({k[3] for k in cells}):
                    f_, e_ = lat.get((fx, m, c, s), []), lat.get((el, m, c, s), [])
                    if f_ and e_:
                        p3.setdefault(key, {})[f"fixed_over_elastic_p90_{s}"] = {
                            "ratio": q(f_, 0.9) / q(e_, 0.9),
                            "ci95": list(boot_ratio(f_, e_, 0.9, rng) or [])}

    # Tokens per completed request relative to the leanest pattern, per model.
    tokens = {}
    for m in models:
        tot = {v: float(np.mean([r["tokens_in"] + r["tokens_out"] for k, x in cells.items()
                                 if k[0] == v and k[1] == m for r in x if r["status"] == "ok"]))
               for v in variants}
        lean = min(tot.values())
        tokens[short(m)] = {v: {"tokens_per_request": tot[v], "relative": tot[v] / lean}
                            for v in variants}

    errors = Counter(r["status"] for r in records if r["status"] != "ok")
    ok_all = [r for r in records if r["status"] == "ok"]
    out = {
        "evidence_class": "live",
        "n_records": len(records), "n_ok": len(ok_all), "n_cells": len(cells),
        "errors": dict(errors),
        "n_throttled": sum("Throttl" in r["status"] for r in records),
        "signature_ok": sum(bool(r["signature_ok"]) for r in ok_all),
        "models": [short(m) for m in models], "concurrency": levels,
        "bootstrap": {"resamples": N_BOOT, "seed": SEED, "interval": "percentile 95%"},
        "inflation_s3_over_s1": inflation,
        "inflation_over_s1_other_schedules": other,
        "p3_elastic_vs_fixed": p3,
        "by_variant_model": by_variant_model,
        "tokens_relative_to_leanest": tokens,
        "success_by_task_kind": by_kind,
    }
    return out, rows


def rank_agreement(rows: list[dict]) -> dict:
    """Kendall tau between live and simulated median-latency orderings (S1).

    Simulated medians are the Bedrock rows of figures/table3.csv. P3e stands
    for P3, because the released simulation models an elastic consumer pool.
    """
    table = ROOT / "figures" / "table3.csv"
    if not table.exists():
        return {}
    sim = {r["pattern"]: float(r["p50_ms"]) for r in csv.DictReader(table.open())
           if r["platform"] == "bedrock" and r["scenario"] == "S1"}
    out = {}
    for m in sorted({r["model"] for r in rows}):
        for c in sorted({r["concurrency"] for r in rows}):
            live = {("P3" if r["variant"] == "P3e" else r["variant"]): r["p50_s"]
                    for r in rows if r["model"] == m and r["concurrency"] == c
                    and r["schedule"] == "s1" and r["variant"] != "P3f" and r["p50_s"]}
            keys = [p for p in sorted(sim) if p in live]
            if len(keys) >= 5:
                out[f"{m}|{c}"] = {
                    "tau": kendall_tau([live[k] for k in keys], [sim[k] for k in keys]),
                    "patterns": keys,
                    "live_order": sorted(keys, key=lambda k: live[k]),
                    "sim_order": sorted(keys, key=lambda k: sim[k])}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--prefix", default="factorial1")
    a = ap.parse_args(argv)
    src = RESULTS / f"{a.prefix}_records.jsonl"
    records = [json.loads(line) for line in src.read_text().splitlines() if line.strip()]
    out, rows = analyse(records)
    out["rank_agreement_with_simulation"] = rank_agreement(rows)
    out["source"] = src.name
    (RESULTS / f"{a.prefix}_analysis.json").write_text(json.dumps(out, indent=2) + "\n")
    cols = [k for k in rows[0] if k != "errors"] + ["errors"]
    with (RESULTS / f"{a.prefix}_cells.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({**r, "errors": json.dumps(r["errors"], sort_keys=True)})
    print(f"{out['n_ok']}/{out['n_records']} requests completed in {out['n_cells']} cells; "
          f"throttled {out['n_throttled']}; signatures ok {out['signature_ok']}/{out['n_ok']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
