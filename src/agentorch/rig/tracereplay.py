"""Trace-shaped arrivals for the emulated study (reviewer response, R3-5).

The seeded study drives every condition with a synthetic arrival process:
Poisson for S1/S2 and a piecewise-Poisson burst cycle for S3. Reviewers
asked whether the conclusions survive a realistically traced workload.
This module replaces ONLY the arrival process of a condition with the
inter-arrival structure of a public production trace and leaves every
other part of the rig (work items, latency model, service pool, seeds)
untouched, so a difference in outcome is attributable to arrival shape.

Source trace: BurstGPT (Wang et al., KDD 2025), a production LLM-serving
trace released under CC BY 4.0. ``scripts/extract_trace_windows.py``
derives fixed windows of consecutive inter-arrival gaps from it; the
windows are committed under ``data/traces/`` with attribution so this
analysis re-runs from a clean clone without the 68 MB source file.

Two transformations are applied, both stated in the manuscript:

* Time rescaling. The trace's absolute request rate is unrelated to an
  emulated condition's capacity, so each window's gaps are multiplied by
  one constant that makes the window's mean rate equal the condition's
  offered rate (``utilization_target`` x probed saturation). The trace
  authors recommend exactly this. Rescaling by a constant preserves the
  gap distribution's shape: its coefficient of variation and its
  dispersion are unchanged.
* Within-second jitter. BurstGPT timestamps have one-second resolution,
  so requests logged in the same second would otherwise arrive at the
  same instant. Each arrival is displaced uniformly inside its second by
  the extraction script (seeded), the standard treatment for
  second-resolution traces.

What this is NOT: a replay of trace payloads. Token counts, model
choices and session structure in the trace are not used; the work items
remain the scenario's synthetic items. The result is therefore
"synthetic work under a traced arrival process", not a production
workload.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_WINDOWS = REPO_ROOT / "data" / "traces" / "burstgpt_v1_windows.json"


@dataclass(frozen=True)
class TraceWindow:
    """A run of consecutive inter-arrival gaps (seconds) from the trace."""

    window_id: str
    start_row: int
    gaps_s: tuple[float, ...]

    @property
    def cv(self) -> float:
        g = np.asarray(self.gaps_s)
        return float(g.std() / g.mean())


def coefficient_of_variation(arrivals: np.ndarray) -> float:
    """CV of inter-arrival gaps: 1 for Poisson, above 1 for bursty."""
    g = np.diff(np.asarray(arrivals, dtype=float))
    return float(g.std() / g.mean()) if len(g) and g.mean() > 0 else 0.0


def peak_to_mean(arrivals: np.ndarray, bins: int = 20) -> float:
    """Peak-to-mean ratio of arrival counts over ``bins`` equal slices."""
    a = np.asarray(arrivals, dtype=float)
    counts, _ = np.histogram(a, bins=bins, range=(a[0], a[-1]))
    return float(counts.max() / counts.mean()) if counts.mean() > 0 else 0.0


def load_windows(path: str | Path = DEFAULT_WINDOWS) -> list[TraceWindow]:
    with open(path) as f:
        doc = json.load(f)
    return [TraceWindow(w["window_id"], int(w["start_row"]),
                        tuple(float(x) for x in w["gaps_s"]))
            for w in doc["windows"]]


def trace_arrivals(window: TraceWindow, n: int, rate_rps: float) -> np.ndarray:
    """``n`` arrival times with the window's gap shape at ``rate_rps``.

    The gaps are rescaled by one constant so that the mean rate over the
    ``n`` arrivals equals ``rate_rps``.
    """
    if rate_rps <= 0:
        raise ValueError("rate_rps must be positive")
    if n > len(window.gaps_s):
        raise ValueError(f"window {window.window_id} holds "
                         f"{len(window.gaps_s)} gaps; {n} requested")
    gaps = np.asarray(window.gaps_s[:n], dtype=float)
    if gaps.mean() <= 0:
        raise ValueError("window has zero mean gap")
    scale = (1.0 / rate_rps) / gaps.mean()
    return np.cumsum(gaps * scale)
