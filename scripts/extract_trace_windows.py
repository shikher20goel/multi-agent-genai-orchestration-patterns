"""Derive fixed inter-arrival windows from the public BurstGPT trace.

Usage::

    python -m scripts.extract_trace_windows path/to/BurstGPT_1.csv \
        [--out data/traces/burstgpt_v1_windows.json]

Selection is fixed in advance and does not look at any study outcome:
``N_WINDOWS`` windows of ``GAPS_PER_WINDOW`` consecutive requests, centred
at evenly spaced positions through the trace. Timestamps carry one-second
resolution, so each is displaced uniformly within its second (seeded)
before gaps are taken; see ``agentorch.rig.tracereplay``.

Source: Y. Wang et al., "BurstGPT: A Real-World Workload Dataset to
Optimize LLM Serving Systems," KDD 2025, doi 10.1145/3711896.3737413;
https://github.com/HPMLL/BurstGPT, file data/BurstGPT_1.csv, CC BY 4.0.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

N_WINDOWS = 8
GAPS_PER_WINDOW = 5000      # covers every n the sensitivity sweep uses
JITTER_SEED = 42


def extract(csv_path: Path) -> dict:
    ts = pd.read_csv(csv_path, usecols=["Timestamp"])["Timestamp"].to_numpy(float)
    if np.any(np.diff(ts) < 0):
        raise ValueError("trace timestamps are not non-decreasing")
    rng = np.random.default_rng(JITTER_SEED)
    total = len(ts)
    windows = []
    for k in range(N_WINDOWS):
        centre = int((k + 0.5) * total / N_WINDOWS)
        start = centre - GAPS_PER_WINDOW // 2
        seg = ts[start:start + GAPS_PER_WINDOW + 1]
        jittered = np.sort(seg + rng.uniform(0.0, 1.0, size=len(seg)))
        gaps = np.diff(jittered)
        windows.append({
            "window_id": f"W{k + 1}",
            "start_row": int(start),
            "span_s": round(float(seg[-1] - seg[0]), 3),
            "cv_first_500": round(float(gaps[:500].std() / gaps[:500].mean()), 4),
            "gaps_s": [round(float(g), 6) for g in gaps],
        })
    sha = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    return {
        "source": "BurstGPT_1.csv, https://github.com/HPMLL/BurstGPT",
        "source_sha256": sha,
        "license": "CC BY 4.0",
        "citation": ("Y. Wang et al., BurstGPT: A Real-World Workload "
                     "Dataset to Optimize LLM Serving Systems, KDD 2025, "
                     "doi:10.1145/3711896.3737413"),
        "selection": (f"{N_WINDOWS} windows of {GAPS_PER_WINDOW} consecutive "
                      "inter-arrival gaps centred at evenly spaced positions; "
                      "fixed before any study outcome was computed"),
        "jitter": f"uniform within-second, numpy default_rng({JITTER_SEED})",
        "trace_rows": int(total),
        "windows": windows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv")
    ap.add_argument("--out", default="data/traces/burstgpt_v1_windows.json")
    args = ap.parse_args(argv)
    doc = extract(Path(args.csv))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc))
    for w in doc["windows"]:
        print(w["window_id"], "start_row", w["start_row"], "span_s",
              w["span_s"], "cv(first 500)", w["cv_first_500"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
