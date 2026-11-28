"""Open-loop live driver for deployed pattern runtimes.

Issues the study's own S1 (Poisson) and S3 (piecewise-Poisson burst)
arrival schedules against deployed AgentCore runtimes and records, per
request, status and latency measured from the SCHEDULED submit time, so a
stalled platform cannot hide queueing (coordinated-omission correct).

What it can and cannot show. It reports each pattern's S3-versus-S1 p99
inflation on a live runtime. It is a test of the simulated burst-absorption
result ONLY if the Choreography runtime it is pointed at is deployed with a
managed event bus and consumers that scale independently of the publisher.
The ``*rel`` runtimes of the August 2026 structure run are not: each runs
the whole pattern inside one runtime invocation, so against them this
driver measures the runtime's admission behaviour under a burst for
patterns that differ in model calls per request, and nothing about bus
elasticity. The summary records which case applies (``--p3-bus``).

Wall-clock latency of the released modules is not comparable ACROSS
patterns (their fan-out helper is sequential under the study's virtual
clock). Inflation compares a pattern with itself, which is why it is the
only quantity summarised.

It creates, changes and deletes NO AWS resource.

The analysis plan (``OPENLOOP_PLAN.md``) fixes the offered rates and the
prediction before the run; its sha256 is stored in the summary.

Usage:
    python anchor/agentcore/run_openloop_arm.py --smoke
    python anchor/agentcore/run_openloop_arm.py --patterns P1,P2,P3,P4,P5,P6,P7 \
        --n 90 --prefix rt1
    python anchor/agentcore/run_openloop_arm.py --n 90 --prefix rt1 --resume   # after a lost session
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results"
RUNTIMES = HERE / "runtimes_released.json"
PLAN = HERE / "OPENLOOP_PLAN.md"
# Model invocations per request (the structure run of August 2026); the plan fixes the offered
# rate of a pattern at 0.75 / k requests per second.
K = {"P1": 5, "P2": 1, "P3": 3, "P4": 3, "P5": 1, "P6": 1, "P7": 1}
KEEP = ("invocations", "service_calls", "guardrails_applied", "tokens_in", "tokens_out",
        "result_status", "in_runtime_wall_s", "detail")


def build_schedule(kind: str, n: int, rate_rps: float, seed: int = 42) -> np.ndarray:
    """The study's arrival process for S1 or S3 at time-averaged ``rate_rps``."""
    from agentorch.config import load_config
    from agentorch.rig.loadgen import bursty_arrivals, poisson_arrivals
    rng = np.random.default_rng([seed, 1 if kind == "s1" else 3])
    if kind == "s1":
        return poisson_arrivals(n, rate_rps, rng)
    if kind == "s3":
        s3 = load_config().scenarios.s3
        bf, frac = float(s3.burst_factor), float(s3.burst_fraction)
        base = rate_rps / (1.0 + frac * (bf - 1.0))
        return bursty_arrivals(n, base, rng, burst_factor=bf, burst_fraction=frac,
                               cycle_s=float(s3.get("burst_cycle_s", 60.0)))
    raise ValueError(kind)


def summarize(records: list[dict], p3_bus: bool) -> dict:
    out: dict = {"evidence_class": "live", "p3_deployed_with_event_bus": p3_bus,
                 "tests_bus_elasticity": p3_bus, "cells": {}, "inflation_p99": {}}
    for pid in sorted({r["pattern"] for r in records}):
        for kind in ("s1", "s3"):
            rs = [r for r in records if r["pattern"] == pid and r["schedule"] == kind]
            if not rs:
                continue
            ok = [r["latency_s"] for r in rs if r["status"] == "ok"]
            out["cells"][f"{pid}:{kind}"] = {
                "n": len(rs), "n_ok": len(ok),
                "n_throttled": sum("Throttl" in r["status"] for r in rs),
                "p50_s": round(float(np.median(ok)), 4) if ok else None,
                "p99_s": round(float(np.quantile(ok, 0.99)), 4) if ok else None}
        a, b = out["cells"].get(f"{pid}:s1"), out["cells"].get(f"{pid}:s3")
        if a and b and a["p99_s"] and b["p99_s"]:
            out["inflation_p99"][pid] = round(b["p99_s"] / a["p99_s"], 3)
    return out


def _fire(client, arn, pid, kind, seq, t_start, offset) -> dict:
    delay = t_start + offset - time.time()
    if delay > 0:
        time.sleep(delay)
    try:
        resp = client.invoke_agent_runtime(
            agentRuntimeArn=arn,
            runtimeSessionId=f"burst-{uuid.uuid4().hex}{uuid.uuid4().hex}"[:64],
            payload=json.dumps({"pattern": pid, "seq": seq}).encode())
        body = resp["response"].read()
        reply = json.loads(body) if body else {}
        status = reply.get("status", "ok")
    except Exception as exc:  # noqa: BLE001 - every failure is recorded
        reply, status = {}, f"error:{type(exc).__name__}"
    rec = {"pattern": pid, "schedule": kind, "seq": seq, "status": status,
           "scheduled_offset_s": round(float(offset), 4),
           "latency_s": round(time.time() - (t_start + offset), 4)}
    rec.update({k: reply[k] for k in KEEP if k in reply})
    return rec


def main(argv=None) -> int:
    import boto3
    from botocore.config import Config
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--patterns", default="P1,P2,P3,P4,P5,P6,P7")
    ap.add_argument("--n", type=int, default=90)
    ap.add_argument("--rate", type=float, default=None,
                    help="time-averaged rps for every pattern; default is the plan's 0.75 / k")
    ap.add_argument("--p3-bus", action="store_true",
                    help="assert the P3 runtime has a managed event bus with "
                         "independently scaled consumers")
    ap.add_argument("--prefix", default="burst")
    ap.add_argument("--smoke", action="store_true", help="one request per pattern; nothing is written")
    ap.add_argument("--resume", action="store_true",
                    help="continue a run whose session was lost: cells already in "
                         "<prefix>_records.jsonl are kept and skipped, the cell that was "
                         "running is repeated in full, and the resumption is recorded")
    a = ap.parse_args(argv)
    rt = json.loads(RUNTIMES.read_text())
    client = boto3.client("bedrock-agentcore", region_name=rt["region"],
                          config=Config(read_timeout=900, connect_timeout=15,
                                        retries={"mode": "standard", "max_attempts": 1},
                                        max_pool_connections=64))
    pids = [p.strip().upper() for p in a.patterns.split(",") if p.strip()]
    if a.smoke:
        for pid in pids:
            r = _fire(client, rt["runtimes"][pid], pid, "smoke", 0, time.time(), 0.0)
            print(pid, r["status"], r.get("invocations"), r.get("service_calls"), r["latency_s"],
                  str(r.get("detail", ""))[:120], flush=True)
        return 0
    out = RESULTS / f"{a.prefix}_records.jsonl"
    meta_path = RESULTS / f"{a.prefix}_plan.json"
    RESULTS.mkdir(parents=True, exist_ok=True)
    plan_sha = hashlib.sha256(PLAN.read_bytes()).hexdigest()
    rates = {pid: (a.rate if a.rate else 0.75 / K[pid]) for pid in pids}
    records: list[dict] = []
    if a.resume and meta_path.exists():
        meta = json.loads(meta_path.read_text())
        if meta["plan_sha256"] != plan_sha or meta["n"] != a.n:
            raise SystemExit("REFUSING: the plan file or --n differs from the run being resumed.")
        if out.exists():
            records = [json.loads(x) for x in out.read_text().splitlines() if x.strip()]
        done = sorted({f"{r['pattern']}:{r['schedule']}" for r in records})
        meta.setdefault("resumptions", []).append({"unix": time.time(), "cells_kept": done})
        rates = {pid: meta["rates_rps"].get(pid, rates[pid]) for pid in pids}
    else:
        if out.exists():
            raise SystemExit(f"REFUSING: {out} exists; use a different --prefix or --resume.")
        meta = {"plan_sha256": plan_sha, "n": a.n, "rates_rps": rates, "started_unix": time.time(),
                "model_id": rt.get("model_id"), "region": rt["region"]}
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    print("plan sha256", plan_sha, flush=True)
    have = {(r["pattern"], r["schedule"]) for r in records}
    for pid in pids:
        for kind in ("s1", "s3"):
            if (pid, kind) in have:
                print(f"{pid} {kind}: kept from before the interruption", flush=True)
                continue
            sched = build_schedule(kind, a.n, rates[pid])
            t_start = time.time() + 2.0
            with ThreadPoolExecutor(max_workers=64) as pool:
                futs = [pool.submit(_fire, client, rt["runtimes"][pid], pid, kind,
                                    i, t_start, float(sched[i])) for i in range(a.n)]
                cell = [f.result() for f in futs]
            records += cell
            with out.open("a") as fh:                       # a lost session keeps finished cells
                fh.write("".join(json.dumps(r) + "\n" for r in cell))
            print(f"{pid} {kind}: {sum(r['status'] == 'ok' for r in cell)}/{len(cell)} ok", flush=True)
            time.sleep(30)   # let the runtime drain between schedules
    summary = summarize(records, a.p3_bus)
    summary.update(meta)
    (RESULTS / f"{a.prefix}_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print("OPENLOOP-DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
