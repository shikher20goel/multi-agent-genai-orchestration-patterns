"""Run the Agentforce arm cell by cell around interruptions of a free org.

Partway through a long run an agent in a free or trial org begins to answer every message with a
generic error text under HTTP 200, and resumes after a wait. The likely cause is the org's hourly
allowance of model generations and tokens; the API does not say. A long run therefore silently
turns into failures. This driver runs one cell at a time: it first sends one probe
message, waits and retries while the agent is in that state, runs the cell, and sets aside and
repeats a cell in which any call failed that way. Finished cells are appended to
``<prefix>_records.jsonl`` and attempts set aside to ``<prefix>_discarded.jsonl``. Credentials
come only from the environment (see agentforce_model).

Usage:
    python -m anchor.factorial.agentforce_driver --prefix af3 --cells P3e:s3,P3f:s3,P5:s1
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from anchor.factorial import harness as H
from anchor.factorial.agentforce_model import AgentforceModel

RESULTS = Path(__file__).resolve().parents[2] / "anchor" / "results"


def healthy(model) -> bool:
    task = H.build_tasks(seed=42)[0]
    try:
        model.invoke("agentforce", H.FINAL_SYS, task.question)
        return True
    except Exception:  # noqa: BLE001 - spent allowance, HTTP error, or a network failure: not healthy
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--cells", required=True, help="comma-separated variant:schedule pairs, in order")
    ap.add_argument("--n", type=int, default=15)
    ap.add_argument("--wait-s", type=int, default=600)
    ap.add_argument("--max-waits", type=int, default=30)
    a = ap.parse_args(argv)
    out = RESULTS / f"{a.prefix}_records.jsonl"
    log = RESULTS / f"{a.prefix}_driver_log.jsonl"
    done = set()
    if out.exists():
        done = {(r["variant"], r["schedule"]) for r in map(json.loads, out.read_text().splitlines())}
    model, waits = AgentforceModel(), 0
    for cell in a.cells.split(","):
        v, k = cell.split(":")
        if (v, k) in done:
            continue
        while True:
            while not healthy(model):
                waits += 1
                with log.open("a") as f:
                    f.write(json.dumps({"t": time.time(), "cell": cell, "event": "allowance_spent_wait"}) + "\n")
                if waits > a.max_waits:
                    print("giving up: allowance did not return", flush=True)
                    return 1
                time.sleep(a.wait_s)
            tmp = f"{a.prefix}_cell_{v}_{k}"
            for suffix in ("_records.jsonl", "_summary.json"):
                (RESULTS / f"{tmp}{suffix}").unlink(missing_ok=True)
            subprocess.run([sys.executable, "-m", "anchor.factorial.run_factorial", "--agentforce", "--prefix", tmp,
                            "--models", "agentforce", "--variants", v, "--concurrency", "1", "--schedules", k,
                            "--n", str(a.n)], check=False, stdout=subprocess.DEVNULL)
            recs = [json.loads(line) for line in (RESULTS / f"{tmp}_records.jsonl").read_text().splitlines()]
            bad = sum("AgentFallback" in r["status"] for r in recs)
            if bad:                                      # keep the discarded attempt; it is released, not analysed
                with (RESULTS / f"{a.prefix}_discarded.jsonl").open("a") as f:
                    f.write("".join(json.dumps(r) + "\n" for r in recs))
            with log.open("a") as f:
                f.write(json.dumps({"t": time.time(), "cell": cell, "event": "cell_done", "n": len(recs),
                                    "ok": sum(r["status"] == "ok" for r in recs), "fallback": bad}) + "\n")
            for suffix in ("_records.jsonl", "_summary.json"):
                (RESULTS / f"{tmp}{suffix}").unlink(missing_ok=True)
            if bad == 0:
                with out.open("a") as f:
                    f.write("".join(json.dumps(r) + "\n" for r in recs))
                print(f"{cell}: {sum(r['status'] == 'ok' for r in recs)}/{len(recs)} ok", flush=True)
                break
            print(f"{cell}: {bad} calls hit the spent allowance; cell discarded, waiting", flush=True)
            time.sleep(a.wait_s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
