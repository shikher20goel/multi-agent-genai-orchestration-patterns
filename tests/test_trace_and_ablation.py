"""Trace-shaped arrivals and the mechanism ablation (reviewer response)."""
import numpy as np
import pytest

from agentorch.config import load_config
from agentorch.rig.loadgen import run_condition
from agentorch.rig.tracereplay import coefficient_of_variation, load_windows, trace_arrivals
from agentorch.telemetry import TelemetrySink
from agentorch.types import PatternId, Platform, ScenarioId


def _lat(pid, sc, n=60, cfg=None, arrivals_fn=None):
    cfg = cfg or load_config()
    sink = TelemetrySink()
    run_condition(pid, Platform.BEDROCK, sc, n=n, cfg=cfg, sink=sink,
                  arrivals_fn=arrivals_fn)
    return [r.latency_ms for r in sink.latency]


def test_windows_are_committed_and_fixed():
    windows = load_windows()
    assert [w.window_id for w in windows] == [f"W{i}" for i in range(1, 9)]
    assert all(len(w.gaps_s) == 5000 for w in windows)
    assert all(g >= 0 for w in windows for g in w.gaps_s)


def test_rescaling_hits_the_offered_rate_and_keeps_shape():
    w = load_windows()[3]
    a = trace_arrivals(w, 500, rate_rps=2.0)
    assert len(a) == 500 and np.all(np.diff(a) >= 0)
    assert a[-1] / 500 == pytest.approx(1 / 2.0)
    raw = np.cumsum(np.asarray(w.gaps_s[:500]))
    assert coefficient_of_variation(a) == pytest.approx(
        coefficient_of_variation(raw))


def test_default_path_is_untouched_by_the_new_argument():
    assert _lat(PatternId.PIPELINE, ScenarioId.S3) == _lat(
        PatternId.PIPELINE, ScenarioId.S3, arrivals_fn=None)


def test_trace_arrivals_change_only_the_schedule():
    w = load_windows()[3]
    def fn(n, rate):
        return trace_arrivals(w, n, rate)

    synthetic = _lat(PatternId.PIPELINE, ScenarioId.S3)
    traced = _lat(PatternId.PIPELINE, ScenarioId.S3, arrivals_fn=fn)
    assert len(traced) == len(synthetic) and traced != synthetic


def test_bad_schedule_is_rejected():
    with pytest.raises(ValueError):
        _lat(PatternId.PIPELINE, ScenarioId.S3,
             arrivals_fn=lambda n, rate: np.zeros(n - 1))


def test_window_shorter_than_n_is_rejected():
    with pytest.raises(ValueError):
        trace_arrivals(load_windows()[0], 5001, 1.0)


def test_burst_absorption_follows_the_elastic_consumer_assumption():
    """With the elastic pool removed, choreography queues like the rest."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.mechanism_ablation import _cfg, _p99
    infl = {}
    for scale in (1, 4):
        cfg = _cfg(("patterns", "p3", "consumer_scale"), scale)
        infl[scale] = (
            _p99(PatternId.CHOREOGRAPHY, Platform.BEDROCK, ScenarioId.S3, 200, cfg)
            / _p99(PatternId.CHOREOGRAPHY, Platform.BEDROCK, ScenarioId.S1, 200, cfg))
    assert infl[1] > infl[4]
