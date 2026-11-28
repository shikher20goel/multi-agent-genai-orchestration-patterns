"""Mechanism ablation: which emulated results follow from which modelled
mechanism (reviewer response, R3-1 / R1-3).

Two of the emulation's latency behaviours are produced by a single
modelled mechanism each, set by one configuration parameter:

* ``patterns.p3.consumer_scale`` - choreography consumers are modelled as
  an elastic pool of ``consumer_scale`` x the provisioned concurrency.
* ``patterns.p4.contention_per_writer_s`` - each blackboard write pays
  this much extra latency per concurrent writer.

This script varies each parameter alone, everything else (seed included)
at the released defaults, and reports the behaviour the manuscript
attributes to it: P3's S3/S1 p99 inflation next to P1's and P2's, and
P4's S3 p99. The point is disclosure, not tuning: it shows how far each
reported behaviour is a consequence of its modelling assumption, so the
manuscript can label those behaviours as encoded rather than discovered.

Usage::

    python -m scripts.mechanism_ablation [--figures figures/] [--n 500]
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd

from agentorch.config import Config, load_config
from agentorch.rig.loadgen import run_condition
from agentorch.telemetry import TelemetrySink
from agentorch.types import PatternId, Platform, ScenarioId

CONSUMER_SCALES = (1, 2, 4, 8)          # 4 is the released default
CONTENTION_S = (0.0, 0.1, 0.2)          # 0.1 is the released default


def _p99(pid, pl, sc, n, cfg) -> float:
    sink = TelemetrySink()
    run_condition(pid, pl, sc, n=n, cfg=cfg, sink=sink)
    return float(np.quantile([r.latency_ms for r in sink.latency], 0.99))


def _cfg(path: tuple[str, ...], value) -> Config:
    data = copy.deepcopy(load_config().to_dict())
    node = data
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return Config(data)


def run(figures_dir: Path, n: int) -> dict:
    rows: list[dict] = []
    summary: dict = {"evidence_class": "simulation", "n": n,
                     "consumer_scale": {}, "contention_per_writer_s": {}}
    base = load_config()
    ref = {}
    for pl in Platform:
        for p in (PatternId.SUPERVISOR, PatternId.PIPELINE):
            ref[(p.value, pl.value)] = (_p99(p, pl, ScenarioId.S3, n, base)
                                        / _p99(p, pl, ScenarioId.S1, n, base))
    for scale in CONSUMER_SCALES:
        cfg = _cfg(("patterns", "p3", "consumer_scale"), scale)
        entry = {}
        for pl in Platform:
            s1 = _p99(PatternId.CHOREOGRAPHY, pl, ScenarioId.S1, n, cfg)
            s3 = _p99(PatternId.CHOREOGRAPHY, pl, ScenarioId.S3, n, cfg)
            infl = s3 / s1
            entry[pl.value] = {
                "p3_s1_p99_ms": round(s1, 1), "p3_s3_p99_ms": round(s3, 1),
                "p3_inflation": round(infl, 3),
                "p1_inflation": round(ref[("P1", pl.value)], 3),
                "p2_inflation": round(ref[("P2", pl.value)], 3),
                "below_p1_and_p2": bool(infl < ref[("P1", pl.value)]
                                        and infl < ref[("P2", pl.value)])}
            rows.append({"parameter": "patterns.p3.consumer_scale",
                         "value": scale, "platform": pl.value,
                         "metric": "P3 S3/S1 p99 inflation",
                         "result": round(infl, 3)})
        summary["consumer_scale"][str(scale)] = entry
    for c in CONTENTION_S:
        cfg = _cfg(("patterns", "p4", "contention_per_writer_s"), c)
        entry = {}
        for pl in Platform:
            s1 = _p99(PatternId.BLACKBOARD, pl, ScenarioId.S1, n, cfg)
            s3 = _p99(PatternId.BLACKBOARD, pl, ScenarioId.S3, n, cfg)
            entry[pl.value] = {"p4_s1_p99_ms": round(s1, 1),
                               "p4_s3_p99_ms": round(s3, 1)}
            rows.append({"parameter": "patterns.p4.contention_per_writer_s",
                         "value": c, "platform": pl.value,
                         "metric": "P4 S3 p99 ms", "result": round(s3, 1)})
        summary["contention_per_writer_s"][str(c)] = entry
    figures_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(figures_dir / "mechanism_ablation.csv",
                              index=False)
    (figures_dir / "mechanism_ablation_summary.json").write_text(
        json.dumps(summary, indent=2))
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--figures", default="figures/")
    ap.add_argument("--n", type=int, default=500)
    args = ap.parse_args(argv)
    print(json.dumps(run(Path(args.figures), args.n), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
