"""Run the live factorial: variants x models x concurrency x schedules.

Default grid: 8 variants (seven patterns, P3 with an elastic and with a
fixed consumer pool) x 2 models x 2 concurrency levels x 2 arrival
schedules (S1 Poisson, S3 burst) = 64 cells, 30 requests each.

Per cell the offered rate is set the way the seeded study sets it: probe
the mean service time on a few sequential requests, then offer
``rho`` x concurrency / mean service time, open loop. Latency is measured
from the SCHEDULED submit time. The S3 burst cycle is scaled so each run
spans three cycles at the study's burst factor and fraction.

Creates, changes and deletes NO AWS resource; it only calls Converse.
``--dry-run`` prints the planned request and model-call counts and exits.
``--fake`` runs the whole grid offline against a deterministic stand-in.

Usage:
    python -m anchor.factorial.run_factorial --dry-run
    python -m anchor.factorial.run_factorial --prefix factorial1
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from anchor.factorial import harness as H

RESULTS = Path(__file__).resolve().parents[1] / "results"
DEFAULT_MODELS = "us.amazon.nova-micro-v1:0,us.amazon.nova-lite-v1:0"


def schedule(kind: str, n: int, rate: float, seed: int) -> np.ndarray:
    from agentorch.config import load_config
    from agentorch.rig.loadgen import bursty_arrivals, poisson_arrivals
    if kind.lower().startswith("w"):               # a window of the public production trace
        from agentorch.rig.tracereplay import load_windows, trace_arrivals
        window = next(w for w in load_windows() if w.window_id.lower() == kind.lower())
        return trace_arrivals(window, n, rate)
    rng = np.random.default_rng([seed, 1 if kind in ("s1", "s2") else 3])
    if kind in ("s1", "s2"):
        return poisson_arrivals(n, rate, rng)
    s3 = load_config().scenarios.s3
    bf, frac = float(s3.burst_factor), float(s3.burst_fraction)
    return bursty_arrivals(n, rate / (1.0 + frac * (bf - 1.0)), rng, burst_factor=bf,
                           burst_fraction=frac, cycle_s=max(1e-6, (n / rate) / 3.0))


def run_cell(variant, model_id, c, kind, tasks, env, n, rho, probe_n, seed) -> list[dict]:
    recs: list[dict] = []
    with ThreadPoolExecutor(max_workers=H.pool_size(variant, c)) as pool:
        t0 = time.time()
        for k in range(probe_n):                       # sequential probe, not recorded
            try:
                H.submit(variant, pool, env, tasks[k % len(tasks)]).result()
            except Exception:
                pass
        mean_service = max(1e-3, (time.time() - t0) / max(1, probe_n))
        rate = rho * c / mean_service
        arrivals = schedule(kind, n, rate, seed)
        start = time.time() + 0.5
        pending = []
        for i in range(n):
            delay = start + float(arrivals[i]) - time.time()
            if delay > 0:
                time.sleep(delay)
            task = tasks[i % len(tasks)]
            fut = H.submit(variant, pool, env, task)
            sched = start + float(arrivals[i])
            fut.add_done_callback(lambda f, s=sched, hold=[]: hold.append(time.time()) or
                                  setattr(f, "_latency", hold[0] - s))
            pending.append((i, task, fut))
        for i, task, fut in pending:
            rec = {"variant": variant, "model": model_id, "concurrency": c, "schedule": kind,
                   "seq": i, "task_id": task.task_id, "kind": task.kind,
                   "offered_rate_rps": round(rate, 4)}
            try:
                o = fut.result()
                correct, grounded, _ = H.grade(task, o.text)
                from anchor.factorial.quality import grade2    # format-independent grade; no text is kept
                g2 = grade2(task, o.text)
                rec.update(status="ok", invocations=o.invocations, service_calls=o.service_calls,
                           guardrails=o.guardrails, signature_ok=H.signature_ok(variant, o),
                           correct=correct, grounded=grounded, escalated=o.escalated,
                           tokens_in=o.tokens_in, tokens_out=o.tokens_out,
                           parsed=g2["parsed"], answer_correct=g2["answer_correct"], empty=g2["empty"],
                           reply_chars=len(o.text or ""))
            except Exception as exc:
                code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
                rec.update(status=f"error:{type(exc).__name__}" + (f":{code}" if code else ""))
            for _ in range(2000):                      # done-callback may trail result()
                if hasattr(fut, "_latency"):
                    break
                time.sleep(0.001)
            rec["latency_s"] = round(getattr(fut, "_latency", float("nan")), 4)
            recs.append(rec)
    return recs


def run_cell_s2(variant, model_id, c, tasks, env, n, rho, probe_n, seed) -> list[dict]:
    """S2: each request is a chain of 4 to 8 steps (the study's bounds), every
    step one execution of the pattern on its own question, run in sequence.
    Arrivals are Poisson. Latency is from the scheduled arrival to the end of
    the last step; a request is correct only if every step is."""
    from agentorch.config import load_config
    s2 = load_config().scenarios.s2
    ks = np.random.default_rng([seed, 2]).integers(int(s2.min_steps), int(s2.max_steps) + 1,
                                                   size=n + probe_n)
    recs: list[dict] = []

    def chain(i: int, k: int):
        return [(tasks[(i * 7 + j) % len(tasks)],
                 H.submit(variant, pool, env, tasks[(i * 7 + j) % len(tasks)]).result())
                for j in range(k)]

    with ThreadPoolExecutor(max_workers=H.pool_size(variant, c)) as pool, \
            ThreadPoolExecutor(max_workers=max(64, n)) as drivers:
        t0 = time.time()
        for p in range(probe_n):
            try:
                chain(n + p, int(ks[n + p]))
            except Exception:  # noqa: BLE001,S110 - a failed probe only widens the rate estimate
                pass
        mean_service = max(1e-3, (time.time() - t0) / max(1, probe_n))
        rate = rho * c / mean_service
        arrivals = schedule("s2", n, rate, seed)
        start = time.time() + 0.5
        pending = []
        for i in range(n):
            delay = start + float(arrivals[i]) - time.time()
            if delay > 0:
                time.sleep(delay)
            fut = drivers.submit(chain, i, int(ks[i]))
            sched = start + float(arrivals[i])
            fut.add_done_callback(lambda f, s=sched, hold=[]: hold.append(time.time()) or
                                  setattr(f, "_latency", hold[0] - s))
            pending.append((i, fut))
        for i, fut in pending:
            rec = {"variant": variant, "model": model_id, "concurrency": c, "schedule": "s2",
                   "seq": i, "task_id": tasks[(i * 7) % len(tasks)].task_id, "kind": "chain",
                   "offered_rate_rps": round(rate, 4), "steps": int(ks[i])}
            try:
                steps = fut.result()
                grades = [H.grade(t, o.text) for t, o in steps]
                outs = [o for _, o in steps]
                rec.update(status="ok", invocations=sum(o.invocations for o in outs),
                           service_calls=sum(o.service_calls for o in outs),
                           guardrails=sum(o.guardrails for o in outs),
                           signature_ok=all(H.signature_ok(variant, o) for o in outs),
                           correct=all(g[0] for g in grades), grounded=all(g[1] for g in grades),
                           steps_correct=sum(g[0] for g in grades),
                           escalated=any(o.escalated for o in outs),
                           tokens_in=sum(o.tokens_in for o in outs),
                           tokens_out=sum(o.tokens_out for o in outs))
            except Exception as exc:  # noqa: BLE001 - every failure is recorded
                code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
                rec.update(status=f"error:{type(exc).__name__}" + (f":{code}" if code else ""))
            for _ in range(2000):
                if hasattr(fut, "_latency"):
                    break
                time.sleep(0.001)
            rec["latency_s"] = round(getattr(fut, "_latency", float("nan")), 4)
            recs.append(rec)
    return recs


def summarize(records: list[dict]) -> dict:
    out: dict = {"evidence_class": "live", "cells": {}, "inflation_p95": {}, "by_variant_model": {}}
    key = lambda r: (r["variant"], r["model"], r["concurrency"], r["schedule"])
    rate = lambda xs: round(float(np.mean(xs)), 4) if xs else None
    for k in sorted({key(r) for r in records}):
        rs = [r for r in records if key(r) == k]
        ok = [r for r in rs if r["status"] == "ok"]
        lat = [r["latency_s"] for r in ok]
        out["cells"]["|".join(map(str, k))] = {
            "n": len(rs), "n_ok": len(ok),
            "n_throttled": sum("Throttl" in r["status"] for r in rs),
            "p50_s": round(float(np.median(lat)), 4) if lat else None,
            "p95_s": round(float(np.quantile(lat, 0.95)), 4) if lat else None,
            "task_success": rate([r["correct"] for r in ok]),
            "grounding": rate([r["grounded"] for r in ok]),
            "escalation_rate": rate([r["escalated"] for r in ok]),
            "signature_ok_all": all(r["signature_ok"] for r in ok) if ok else None,
            "mean_invocations": rate([r["invocations"] for r in ok]),
            "tokens_in": sum(r["tokens_in"] for r in ok),
            "tokens_out": sum(r["tokens_out"] for r in ok)}
    for (v, m, c, _) in sorted({key(r) for r in records}):
        a = out["cells"].get(f"{v}|{m}|{c}|s1")
        b = out["cells"].get(f"{v}|{m}|{c}|s3")
        if a and b and a["p95_s"] and b["p95_s"]:
            out["inflation_p95"][f"{v}|{m}|{c}"] = round(b["p95_s"] / a["p95_s"], 3)
    for (v, m) in sorted({(r["variant"], r["model"]) for r in records}):
        ok = [r for r in records if r["variant"] == v and r["model"] == m and r["status"] == "ok"]
        out["by_variant_model"][f"{v}|{m}"] = {
            "n_ok": len(ok), "task_success": rate([r["correct"] for r in ok]),
            "grounding": rate([r["grounded"] for r in ok]),
            "escalation_rate": rate([r["escalated"] for r in ok])}
    out["all_signatures_ok"] = all(c["signature_ok_all"] is not False for c in out["cells"].values())
    return out


# Failures of the harness's own environment (an expired session, no route to the
# endpoint) say nothing about a pattern, so a cell that contains one is redone on
# --resume. Throttling is NOT in this list: it is an observation and is kept.
INFRASTRUCTURE_FAILURES = ("ExpiredToken", "UnrecognizedClient", "InvalidSignature",
                           "NoCredentials", "CredentialRetrieval", "EndpointConnection",
                           "ConnectTimeout", "ConnectionClosed")


def keep_finished_cells(records: list[dict], n: int) -> list[dict]:
    """Records of cells that ran to completion without an environment failure."""
    by_cell: dict[tuple, list[dict]] = {}
    for r in records:
        by_cell.setdefault((r["variant"], r["model"], r["concurrency"], r["schedule"]), []).append(r)
    kept: list[dict] = []
    for recs in by_cell.values():
        broken = any(f in r["status"] for r in recs for f in INFRASTRUCTURE_FAILURES)
        if len(recs) == n and not broken:
            kept += recs
    return kept


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--variants", default=",".join(H.VARIANTS))
    ap.add_argument("--models", default=DEFAULT_MODELS)
    ap.add_argument("--concurrency", default="1,8")
    ap.add_argument("--schedules", default="s1,s3")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--rho", type=float, default=0.70)
    ap.add_argument("--probe-n", type=int, default=3)
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--remote-region", default="us-west-2")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--max-requests", type=int, default=2500, help="hard cap; refuse above it")
    ap.add_argument("--prefix", default="factorial")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--fake", action="store_true", help="offline stand-in model")
    ap.add_argument("--managed", action="store_true",
                    help="register the managed-service variants (P3qe, P3qf, P4d, P5g, P6g)")
    ap.add_argument("--agentforce", action="store_true",
                    help="send every model call to the Agentforce Agent API instead of Bedrock")
    ap.add_argument("--resume", action="store_true",
                    help="continue an interrupted run: keep finished cells, redo the rest")
    a = ap.parse_args(argv)
    if a.managed:
        from anchor.factorial import managed
        managed.register(a.region)
    variants = [v for v in a.variants.split(",") if v]
    models = [m for m in a.models.split(",") if m]
    levels = [int(x) for x in a.concurrency.split(",")]
    kinds = [k for k in a.schedules.split(",") if k]
    bad = [v for v in variants if v not in H.VARIANTS]
    if bad:
        raise SystemExit(f"unknown variants {bad}")
    cells = len(variants) * len(models) * len(levels) * len(kinds)
    requests = cells * (a.n + a.probe_n)
    calls = sum(H.SIGNATURES[v[:2]]["invocations"] for v in variants) \
        * len(models) * len(levels) * len(kinds) * (a.n + a.probe_n)
    print(f"cells={cells} requests={requests} model_calls={calls}")
    if a.dry_run:
        return 0
    if requests > a.max_requests:
        raise SystemExit(f"REFUSING: {requests} requests exceeds --max-requests {a.max_requests}")
    out = RESULTS / f"{a.prefix}_records.jsonl"
    RESULTS.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    if out.exists():
        if not a.resume:
            raise SystemExit(f"REFUSING: {out} exists; use a different --prefix or --resume.")
        records = keep_finished_cells(
            [json.loads(line) for line in out.read_text().splitlines() if line.strip()], a.n)
        out.write_text("".join(json.dumps(r) + "\n" for r in records))
    done = {(r["variant"], r["model"], r["concurrency"], r["schedule"]) for r in records}
    tasks = H.build_tasks(seed=a.seed)
    if a.fake:
        model = H.FakeModel(tasks, latency_s=0.01)
    elif a.agentforce:
        from anchor.factorial.agentforce_model import AgentforceModel
        model = AgentforceModel()
    else:
        model = H.LiveConverse(a.region)
    for m in models:
        env = H.Env(model=model, model_id=m, region=a.region, remote_region=a.remote_region)
        for v in variants:
            for c in levels:
                for kind in kinds:
                    if (v, m, c, kind) in done:
                        continue
                    if kind == "s2":
                        recs = run_cell_s2(v, m, c, tasks, env, a.n, a.rho, a.probe_n, a.seed)
                    else:
                        recs = run_cell(v, m, c, kind, tasks, env, a.n, a.rho, a.probe_n, a.seed)
                    records += recs
                    with out.open("a") as f:           # a cell is durable as soon as it ends
                        f.write("".join(json.dumps(r) + "\n" for r in recs))
                    ok = sum(r["status"] == "ok" for r in recs)
                    print(f"{v} {m} c={c} {kind}: {ok}/{len(recs)} ok", flush=True)
    summary = summarize(records)
    summary.update({"n_per_cell": a.n, "rho": a.rho, "models": models, "fake_model": a.fake,
                    "region": a.region, "remote_region": a.remote_region})
    (RESULTS / f"{a.prefix}_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: summary[k] for k in ("by_variant_model", "inflation_p95",
                                              "all_signatures_ok")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
