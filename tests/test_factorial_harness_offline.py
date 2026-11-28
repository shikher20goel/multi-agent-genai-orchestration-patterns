"""Offline checks of the live factorial harness (no network, no AWS)."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # repo root, as CI runs bare pytest

from anchor.factorial import harness as H
from anchor.factorial import run_factorial as R


@pytest.fixture(scope="module")
def tasks():
    return H.build_tasks()


def _run(variant, tasks, **fake):
    env = H.Env(model=H.FakeModel(tasks, **fake), model_id="fake")
    with ThreadPoolExecutor(max_workers=H.pool_size(variant, 2)) as pool:
        return [(t, H.submit(variant, pool, env, t).result()) for t in tasks[:8]]


def test_tasks_are_seeded_and_carry_a_near_duplicate_distractor(tasks):
    assert [t.task_id for t in tasks] == [t.task_id for t in H.build_tasks()]
    assert tasks == H.build_tasks() and len(tasks) == 40
    for t in tasks:
        assert len(t.passages) == 3 and t.gold_source in {p for p, _ in t.passages}


@pytest.mark.parametrize("variant", H.VARIANTS)
def test_every_variant_reproduces_the_frozen_structural_signature(variant, tasks):
    for _, o in _run(variant, tasks):
        assert H.signature_ok(variant, o), (variant, o)


@pytest.mark.parametrize("variant", H.VARIANTS)
def test_correct_and_grounded_answers_are_graded_as_such(variant, tasks):
    for t, o in _run(variant, tasks):
        assert H.grade(t, o.text)[:2] == (True, True)


def test_wrong_answers_and_malformed_replies_are_not_credited(tasks):
    t = tasks[0]
    for task, o in _run("P2", tasks, wrong={t.task_id}):
        assert H.grade(task, o.text)[0] == (task.task_id != t.task_id)
    assert H.grade(t, "the answer is probably fine") == (False, False, None)


def test_grading_matches_whole_tokens_and_ignores_thousands_separators(tasks):
    t = next(x for x in tasks if x.kind == "annual")
    n = int(t.gold_answer)
    assert H.grade(t, f"ANSWER: {n:,} USD || SOURCE: {t.gold_source} || CONFIDENCE: 0.8")[0]
    assert not H.grade(t, f"ANSWER: {n}0 || SOURCE: {t.gold_source} || CONFIDENCE: 0.8")[0]


def test_low_confidence_escalates_to_the_human_step(tasks):
    unsure = {tasks[1].task_id}
    for task, o in _run("P6", tasks, unsure=unsure):
        assert o.escalated == (task.task_id in unsure) and o.guardrails == 1


def test_elastic_choreography_has_the_larger_consumer_pool():
    assert H.pool_size("P3e", 8) == 8 * H.P3_ELASTIC_SCALE and H.pool_size("P3f", 8) == 8
    assert H.pool_size("P1", 8) == 8


def test_grid_runs_offline_and_records_hold_no_text(tmp_path, monkeypatch, tasks):
    monkeypatch.setattr(R, "RESULTS", tmp_path)
    assert R.main(["--fake", "--n", "6", "--probe-n", "1", "--concurrency", "2",
                   "--models", "fake-a", "--prefix", "t"]) == 0
    import json
    recs = [json.loads(line) for line in (tmp_path / "t_records.jsonl").read_text().splitlines()]
    assert len(recs) == 8 * 2 * 6 and all(r["status"] == "ok" for r in recs)
    assert not any(isinstance(v, str) and ("ANSWER" in v or "PASSAGE" in v)
                   for r in recs for v in r.values())
    s = json.loads((tmp_path / "t_summary.json").read_text())
    assert s["all_signatures_ok"] and s["by_variant_model"]["P2|fake-a"]["task_success"] == 1.0
    with pytest.raises(SystemExit):
        R.main(["--fake", "--n", "6", "--prefix", "t"])            # refuses to overwrite


def test_request_cap_refuses_an_oversized_grid(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "RESULTS", tmp_path)
    with pytest.raises(SystemExit):
        R.main(["--fake", "--n", "500", "--prefix", "big"])


def test_resume_keeps_finished_cells_and_redoes_broken_ones(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(R, "RESULTS", tmp_path)
    args = ["--fake", "--n", "4", "--probe-n", "1", "--concurrency", "2", "--models", "fake-a",
            "--variants", "P2,P6", "--schedules", "s1", "--prefix", "r"]
    assert R.main(args) == 0
    path = tmp_path / "r_records.jsonl"
    recs = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(recs) == 8
    # P6's cell is cut short and one P2 record carries an expired-session failure
    damaged = [r for r in recs if r["variant"] == "P2"] + [r for r in recs if r["variant"] == "P6"][:2]
    damaged[0]["status"] = "error:ClientError:ExpiredTokenException"
    path.write_text("".join(json.dumps(r) + "\n" for r in damaged))
    assert R.keep_finished_cells(damaged, 4) == []
    assert R.main(args + ["--resume"]) == 0
    after = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(after) == 8 and all(r["status"] == "ok" for r in after)
    # a throttled cell is an observation and is kept
    throttled = [dict(r, status="error:ClientError:ThrottlingException") for r in after[:4]]
    assert len(R.keep_finished_cells(throttled, 4)) == 4
    assert R.summarize(throttled)["cells"]["P2|fake-a|2|s1"]["n_throttled"] == 4


# ---- grading check and offline analysis (added with the November 2026 live runs) ----

def test_grading_facts_separate_format_from_correctness():
    from anchor.factorial import run_grading_check as G
    task = H.build_tasks(seed=42)[0]
    good = f"ANSWER: {task.gold_answer} || SOURCE: {task.gold_source} || CONFIDENCE: 0.9"
    f = G.facts(task, good)
    assert f["parsed"] and f["strict_correct"] and f["gold_anywhere"] and not f["distractor_cited"]
    # right answer, wrong format: strict grading fails, the format-independent fact does not
    loose = f"The answer is {task.gold_answer} (see {task.gold_source})."
    f = G.facts(task, loose)
    assert not f["parsed"] and not f["strict_correct"] and f["gold_anywhere"]
    assert f["gold_source_anywhere"] and f["confidence"] is None
    other = next(pid for pid, _ in task.passages if pid != task.gold_source)
    f = G.facts(task, f"ANSWER: zzz || SOURCE: {other} || CONFIDENCE: 0.9")
    assert f["parsed"] and not f["strict_correct"] and f["distractor_cited"]
    assert G.facts(task, "")["n_chars"] == 0


def test_grading_check_runs_offline_and_refuses_to_overwrite(tmp_path, monkeypatch):
    from anchor.factorial import run_grading_check as G
    monkeypatch.setattr(G, "RESULTS", tmp_path)
    assert G.main(["--fake", "--prefix", "g", "--n", "6", "--variants", "P2,P3e"]) == 0
    s = json.loads((tmp_path / "g_summary.json").read_text())
    assert len(s["by_variant_model"]) == 4
    assert all(v["strict_success"] == 1.0 and v["parsed"] == 1.0 for v in s["by_variant_model"].values())
    with pytest.raises(SystemExit):
        G.main(["--fake", "--prefix", "g", "--n", "6"])


def test_analysis_is_seeded_and_counts_failures(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "analyze_factorial", Path(__file__).resolve().parents[1] / "scripts" / "analyze_factorial.py")
    AF = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(AF)
    monkeypatch.setattr(R, "RESULTS", tmp_path)
    assert R.main(["--fake", "--prefix", "t", "--variants", "P1,P3e,P3f", "--n", "12",
                    "--models", "us.amazon.nova-micro-v1:0", "--concurrency", "1"]) == 0
    recs = [json.loads(x) for x in (tmp_path / "t_records.jsonl").read_text().splitlines()]
    recs[0] = {k: recs[0][k] for k in ("variant", "model", "concurrency", "schedule", "seq",
                                       "task_id", "kind", "offered_rate_rps")}
    recs[0].update(status="error:ThrottlingException:ThrottlingException", latency_s=0.5)
    a1, rows = AF.analyse(recs)
    a2, _ = AF.analyse(recs)
    assert a1 == a2                                    # same seed, same intervals
    assert (a1["n_records"], a1["n_ok"], a1["n_throttled"]) == (len(recs), len(recs) - 1, 1)
    assert set(a1["p3_elastic_vs_fixed"]) == {"micro|1"}
    e = a1["inflation_s3_over_s1"]["P3e|micro|1"]
    assert e["p90_ci95"][0] <= e["p90_ci95"][1]
    assert a1["by_variant_model"]["P1|micro"]["n_questions"] == 12
    assert rows[0]["n"] == 12 and rows[0]["n_ok"] == 11
