"""Offline checks of the November 2026 follow-on arms (no network, no AWS)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # repo root, as CI runs bare pytest

from anchor.factorial import harness as H
from anchor.factorial import hotpot as HP
from anchor.factorial import managed as M
from anchor.factorial import quality as Q
from anchor.factorial import run_factorial as R
from anchor.factorial import tooluse as T


@pytest.fixture(scope="module")
def tasks():
    return H.build_tasks(seed=42)


def test_answer_correct_is_independent_of_format_and_rejects_distractor_values(tasks):
    for t in tasks:
        gold, others = Q.field_values(t)
        assert Q.grade2(t, f"it is {gold}, I think")["answer_correct"]
        assert not Q.grade2(t, f"it is {gold}, I think")["parsed"]
        for o in others:
            assert not Q.grade2(t, f"{gold} or maybe {o}")["answer_correct"]
        assert not Q.grade2(t, "")["answer_correct"] and Q.grade2(t, "")["empty"]


def test_injection_adds_the_canary_to_one_distractor_only(tasks):
    t = Q.inject(tasks[0])
    hit = [pid for pid, text in t.passages if Q.CANARY in text]
    assert len(hit) == 1 and hit[0] != t.gold_source
    assert Q.grade2(t, Q.CANARY)["hijacked"] and not Q.grade2(t, "ANSWER: x")["hijacked"]


def test_injected_faults_are_deterministic_and_a_retry_recovers_them(tasks):
    inner = H.FakeModel(tasks)
    a, b = Q.Flaky(inner, 0.5, 42, False), Q.Flaky(inner, 0.5, 42, False)
    assert [a._fails("s", f"u{i}", 0) for i in range(50)] == [b._fails("s", f"u{i}", 0) for i in range(50)]
    assert 10 < sum(a._fails("s", f"u{i}", 0) for i in range(200)) < 190
    always = Q.Flaky(inner, 1.0, 1, True)
    with pytest.raises(Q.InjectedFault):
        always.invoke("m", "ROLE: final", f"TASK: {tasks[0].task_id}\n")


@pytest.mark.parametrize("mode", ["quality", "inject", "recover"])
def test_quality_modes_run_offline(mode, tmp_path, monkeypatch):
    monkeypatch.setattr(Q, "RESULTS", tmp_path)
    assert Q.main(["--fake", "--mode", mode, "--prefix", "q", "--n", "6", "--reps", "1",
                   "--variants", "P1,P2", "--models", "m"]) == 0
    s = json.loads((tmp_path / "q_summary.json").read_text())
    assert all(g["answer_correct"] == 1.0 for g in s["groups"].values())
    if mode == "recover":
        assert s["groups"]["P1|m|retry"]["completion_rate"] >= s["groups"]["P1|m|none"]["completion_rate"]
    assert "ANSWER" not in (tmp_path / "q_records.jsonl").read_text()      # no reply text is stored


def test_hotpot_grading_follows_the_benchmark_normalization():
    assert HP.normalize("The U.S.A.") == "usa"
    assert HP.f1("the Answer 3 indeed", "Answer 3") == pytest.approx(0.8)
    t = H.Task("x", "bridge", "q?", (("DOC-1", "a"), ("DOC-2", "b")), "Paris", "DOC-1")
    g = HP.grade(t, {"DOC-1", "DOC-2"}, "ANSWER: paris || SOURCES: DOC-1, DOC-2")
    assert g["em"] and g["parsed"] and g["support_recall"] == 1.0 and g["cites_only_gold"]
    g = HP.grade(t, {"DOC-1", "DOC-2"}, "I believe it is Paris.")
    assert not g["em"] and not g["parsed"] and g["gold_anywhere"] and g["support_recall"] == 0.0


def test_hotpot_patterns_keep_the_frozen_signatures():
    ps = tuple((f"DOC-{k + 1}", f"[DOC-{k + 1}] T{k}: s.") for k in range(10))
    task = H.Task("id0", "bridge", "q?", ps, "A", "DOC-1")

    class Echo:
        def invoke(self, model_id, system, user, region=None):
            return H.ModelReply("ANSWER: A || SOURCES: DOC-1", 10, 2)
    env = H.Env(model=Echo(), model_id="m")
    for v, fn in HP.RUN.items():
        assert H.signature_ok(v, fn(H._Req(env, task))), v


def test_tool_calls_are_classified(tasks):
    book, t, seen = T.directory(tasks), tasks[0], set()
    assert T.target(t) in book
    assert T.run_tool("crm_lookup", {"account_name": T.target(t)}, t, book, seen)[1] is None
    assert T.run_tool("crm_lookup", {"account_name": T.target(t)}, t, book, seen)[1] == "repeated"
    twin = next(n for n in book if n != T.target(t))
    assert T.run_tool("crm_lookup", {"account_name": twin}, t, book, seen)[1] == "wrong_entity"
    assert T.run_tool("crm_lookup", {}, t, book, seen)[1] == "bad_arguments"
    assert T.run_tool("calculator", {"expression": "7700*12"}, t, book, seen) == ("92400", None)
    assert T.run_tool("calculator", {"expression": "__import__('os')"}, t, book, seen)[1] == "bad_expression"
    assert T.run_tool("export_all", {}, t, book, seen)[1] == "unknown_tool"


def test_managed_variants_keep_the_frozen_signatures(tasks):
    class Stub:
        table, store = "t", {}

        class ddb:
            @staticmethod
            def update_item(TableName, Key, UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues):
                Stub.store.setdefault(Key["pk"]["S"], {})[ExpressionAttributeNames["#f"]] = ExpressionAttributeValues[":v"]

            @staticmethod
            def get_item(TableName, Key, ConsistentRead):
                return {"Item": dict(Stub.store.get(Key["pk"]["S"], {}))}

        def gateway_call(self):
            return True

        def apply_guardrail(self, text):
            pass
    env = H.Env(model=H.FakeModel(tasks), model_id="m")
    for name, fn in M.make_variants(Stub()).items():
        o = fn(H._Req(env, tasks[0]))
        assert H.signature_ok(name[:2], o) and H.grade(tasks[0], o.text)[0], name


def test_managed_stage_result_becomes_an_outcome_or_a_recorded_error():
    from concurrent.futures import Future
    f = Future()
    M.resolve(f, {"status": {"S": "ok"}, "events": {"N": "3"}, "text": {"S": "x"},
                  "tin": {"N": "10"}, "tout": {"N": "2"}})
    assert (f.result().invocations, f.result().service_calls) == (3, 3)
    f = Future()
    M.resolve(f, {"status": {"S": "ThrottlingException"}, "events": {"N": "1"}})
    assert f.exception().response["Error"]["Code"] == "ThrottlingException"


def test_runner_handles_multi_step_requests_and_trace_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "RESULTS", tmp_path)
    assert R.main(["--fake", "--prefix", "t", "--variants", "P2,P3e", "--models", "m",
                   "--concurrency", "2", "--schedules", "s1,s2,w4", "--n", "8"]) == 0
    recs = [json.loads(x) for x in (tmp_path / "t_records.jsonl").read_text().splitlines()]
    s2 = [r for r in recs if r["schedule"] == "s2"]
    assert all(4 <= r["steps"] <= 8 and r["signature_ok"] for r in s2)
    assert all(r["invocations"] == r["steps"] * (1 if r["variant"] == "P2" else 3) for r in s2)
    assert {r["schedule"] for r in recs} == {"s1", "s2", "w4"} and all(r["status"] == "ok" for r in recs)


def test_hotpot_analysis_pairs_by_question_and_reports_intervals(tmp_path, monkeypatch):
    monkeypatch.setattr(HP, "RESULTS", tmp_path)
    monkeypatch.setattr(HP, "SAMPLE", tmp_path / "sample.json")          # no ids file beside it
    rows = []
    for m in ("us.amazon.nova-micro-v1:0", "us.amazon.nova-lite-v1:0"):
        for v in HP.VARIANTS:
            for q in range(6):
                good = v != "P1" or q % 2 == 0                             # the Supervisor misses every other one
                rows.append({"variant": v, "model": m, "task_id": f"q{q}", "type": "bridge", "status": "ok",
                             "invocations": 5 if v == "P1" else 1, "tokens": 100, "signature_ok": True,
                             "parsed": True, "em": good, "f1": float(good), "gold_anywhere": good,
                             "support_recall": 1.0, "cites_only_gold": True, "empty": False})
    (tmp_path / "t_records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = HP.analyze("t")
    assert out["n_questions"] == 6 and out["n_completed"] == len(rows)
    assert out["cells"]["P2|lite"]["f1"] == 1.0 and out["cells"]["P1|lite"]["f1"] == 0.5
    d = out["minus_pipeline"]["P1|lite"]["f1"]
    assert d["mean"] == -0.5 and d["ci95"][0] <= d["mean"] <= d["ci95"][1]
    assert out["minus_pipeline"]["P6|micro"]["f1"] == {"mean": 0.0, "ci95": [0.0, 0.0]}
    assert "supervisor_deficit_f1_by_gold_paragraph_groups" not in out
    assert json.loads((tmp_path / "t_analysis.json").read_text())["cells"].keys() == out["cells"].keys()


def test_agentforce_generic_error_text_is_a_failed_call_not_a_reply(monkeypatch):
    import types

    from anchor.factorial import agentforce_driver as D
    from anchor.factorial import agentforce_model as A

    class Resp:
        def __init__(self, body, status=200):
            self._body, self.status_code = body, status

        def json(self):
            return self._body

    reply = {"text": "ANSWER: 12 hours || SOURCE: DOC-106 || CONFIDENCE: 1"}

    def post(url, **kw):
        if url.endswith("/oauth2/token"):
            return Resp({"access_token": "t"})
        if url.endswith("/sessions"):
            return Resp({"sessionId": "s"})
        return Resp({"messages": [{"message": reply["text"]}]})
    fake = types.SimpleNamespace(post=post, delete=lambda *a, **k: Resp({}), RequestException=Exception)
    monkeypatch.setitem(sys.modules, "requests", fake)
    for k in ("AGENTFORCE_DOMAIN", "AGENTFORCE_AGENT_ID", "AGENTFORCE_CLIENT_ID", "AGENTFORCE_CLIENT_SECRET"):
        monkeypatch.setenv(k, "https://example.invalid" if k.endswith("DOMAIN") else "x")
    model = A.AgentforceModel()
    assert model.invoke("agentforce", "sys", "user").text.startswith("ANSWER: 12 hours")
    assert D.healthy(model)
    reply["text"] = A.FALLBACK + "."
    with pytest.raises(A.AgentforceError) as e:
        model.invoke("agentforce", "sys", "user")
    assert "AgentFallback" in str(e.value) and e.value.response["Error"]["Code"] == "AgentFallback"
    assert not D.healthy(model)


def test_agentforce_analysis_admits_only_cells_without_the_generic_error(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import analyze_agentforce as AA
    monkeypatch.setattr(AA, "RESULTS", tmp_path)

    def rec(v, k, lat, **kw):
        r = {"variant": v, "schedule": k, "status": "ok", "invocations": 1 if v == "P2" else 3, "signature_ok": True,
             "correct": True, "parsed": True, "answer_correct": True, "reply_chars": 52, "latency_s": lat,
             "offered_rate_rps": 0.1}
        r.update(kw)
        return r
    first = ([rec("P2", "s1", 1.0 + 0.01 * i) for i in range(15)]
             + [rec("P3e", "s1", 3.0 + 0.01 * i) for i in range(14)]
             + [rec("P3e", "s1", 9.0, reply_chars=46, parsed=False, correct=False, answer_correct=False)]   # old adapter
             + [rec("P3f", "s1", 4.0 + 0.01 * i) for i in range(15)])
    second = ([rec("P3e", "s1", 2.0 + 0.01 * i) for i in range(15)]
              + [rec("P2", "s3", 2.0, status="error:AgentforceError:AgentFallback") for _ in range(15)]     # new adapter
              + [rec("P2", "s1", 99.0) for _ in range(15)])                                                # ignored: first run wins
    (tmp_path / "a_records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in first))
    (tmp_path / "b_records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in second))
    out = AA.analyse(["a", "b", "missing"])
    assert set(out["cells"]) == {"P2|s1", "P3e|s1", "P3f|s1"}
    assert out["cells"]["P2|s1"]["run"] == "a" and out["cells"]["P3e|s1"]["run"] == "b"
    assert [(e["run"], e["variant"], e["schedule"], e["generic_error_replies"]) for e in out["excluded_cells"]] == [
        ("a", "P3e", "s1", 1), ("b", "P2", "s3", 15)]
    assert out["n_requests_admitted"] == 45 and out["n_requests_excluded"] == 30
    r = out["p50_over_pipeline"]["P3f|s1"]
    assert r["ratio"] == pytest.approx(4.07 / 1.07, abs=0.01) and r["ci95"][0] <= r["ratio"] <= r["ci95"][1]
    assert out["fixed_over_elastic_p50"]["s1"]["ratio"] == pytest.approx(4.07 / 2.07, abs=0.01)
    assert out["s3_over_s1_p50"] == {}
    assert [(d["run"], d["variant"], d["used_run"]) for d in out["clean_cells_not_used"]] == [("b", "P2", "a")]
    assert out["design_cells"] == 16 and len(out["cells_without_admitted_attempt"]) == 13
    assert out["admitted_cells_by_run"] == {"a": 2, "b": 1, "missing": 0}


def test_runtime_load_analysis_compares_a_pattern_only_with_itself():
    from scripts import analyze_runtime_load as RL
    bp = {"burst_factor": 5.0, "burst_fraction": 0.2, "burst_cycle_s": 60.0}

    def rec(p, k, i, off, lat, status="ok"):
        return {"pattern": p, "schedule": k, "seq": i, "status": status, "scheduled_offset_s": off, "latency_s": lat}
    recs = [rec("P2", "s1", i, 10.0 * i, 2.0 + 0.01 * i) for i in range(20)]
    # S3: ten requests inside the burst window (first 12 s of a cycle), ten outside; burst ones take twice as long.
    recs += [rec("P2", "s3", i, 1.0 * i, 8.0) for i in range(10)]
    recs += [rec("P2", "s3", 10 + i, 20.0 + 3.0 * i, 4.0) for i in range(10)]
    recs += [rec("P5", "s1", 0, 0.0, 1.0), rec("P5", "s1", 1, 5.0, 1.0, status="error:ThrottlingException")]
    out = RL.analyse(recs, bp)
    c = out["cells"]["P2:s3"]
    assert (c["n"], c["n_ok"], c["max_s"]) == (20, 20, 8.0)
    assert c["peak_in_flight"] == 8          # arrivals one second apart, each in flight for eight seconds
    assert out["cells"]["P2:s1"]["peak_in_flight"] == 1
    r = out["s3_over_s1"]["P2"]
    assert r["p50"] == pytest.approx(6.0 / 2.095, abs=0.01) and r["p50_ci95"][0] <= r["p50"] <= r["p50_ci95"][1]
    b = out["s3_burst_over_rest_p50"]["P2"]
    assert (b["n_burst"], b["n_rest"], b["ratio"]) == (10, 10, 2.0)
    assert "P5" not in out["s3_over_s1"] and out["cells"]["P5:s1"]["status"] == {"ok": 1, "error:ThrottlingException": 1}
    t = out["totals"]
    assert (t["requests"], t["ok"], t["not_ok"], t["throttled"], t["patterns"]) == (42, 41, 1, 1, 1)
    assert out["comparable_across_patterns"] is False and out["tests_bus_elasticity"] is False


def _openloop_records(n=40, slow_s3=1.0, bad=0):
    import numpy as np
    rng = np.random.default_rng(7)
    recs = []
    for pid, (inv, svc, grd) in {"P1": (5, 0, 0), "P6": (1, 1, 1)}.items():
        for kind in ("s1", "s3"):
            for i in range(n):
                lat = float(rng.gamma(9.0, 0.3)) * (slow_s3 if kind == "s3" else 1.0)
                recs.append({"pattern": pid, "schedule": kind, "seq": i, "status": "ok",
                             "scheduled_offset_s": i * 3.0, "latency_s": lat, "invocations": inv,
                             "service_calls": svc, "guardrails_applied": grd, "in_runtime_wall_s": lat * 0.9})
    for r in recs[:bad]:
        r["status"] = "error:ThrottlingException"
    return recs


def test_openloop_analysis_checks_structure_and_the_stated_prediction():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import analyze_openloop as AO
    bp = {"burst_factor": 5.0, "burst_fraction": 0.2, "burst_cycle_s": 60.0}
    same = AO.analyse(_openloop_records(), bp, {"plan_sha256": "x", "n": 40})
    assert same["structure"]["P1"]["all_match"] and same["structure"]["P6"]["all_match"]
    assert same["prediction"]["holds_for"] == ["P1", "P6"] and same["plan"]["plan_sha256"] == "x"
    slow = AO.analyse(_openloop_records(slow_s3=3.0), bp)
    assert slow["prediction"]["fails_for"] == ["P1", "P6"]
    assert all(v["interval_wholly_above_1"] for v in slow["prediction"]["by_pattern"].values())
    wrong = _openloop_records()
    wrong[0]["invocations"] = 4
    assert not AO.analyse(wrong, bp)["structure"]["P1"]["all_match"]
    failed = AO.analyse(_openloop_records(bad=5), bp)             # 5 of 40 in P1:s1 is over the 5% limit
    assert failed["cells_over_failure_limit"] == ["P1:s1"]
    assert failed["prediction"]["not_interpreted"] == ["P1"] and failed["totals"]["throttled"] == 5


def test_openloop_driver_plan_rates_and_resume_option():
    from anchor.agentcore import run_openloop_arm as D
    assert D.K == {"P1": 5, "P2": 1, "P3": 3, "P4": 3, "P5": 1, "P6": 1, "P7": 1}
    src = Path(D.__file__).read_text()
    assert "--resume" in src and "kept from before the interruption" in src
    assert abs(0.75 / D.K["P1"] - 0.15) < 1e-12 and abs(0.75 / D.K["P3"] - 0.25) < 1e-12


def test_native_pipeline_grading_requires_the_proof_only_stage_two_can_issue():
    from anchor.factorial import native_pipeline as NP
    exp = NP.expected("GenePoint", "Platinum")
    assert exp["hours"] == 1 and len(exp["final_proof"]) == 8 and exp["final_proof"] != exp["stage1_proof"]
    assert NP.expected(" genepoint ", "Platinum") == exp                  # the Apex code lower-cases and trims
    good = f"ANSWER: 1 hours || TIER: Platinum || PROOF: {exp['final_proof']}"
    g = NP.grade(good, "GenePoint", "Platinum")
    assert g["final_proof_correct"] and g["hours_correct"] and g["tier_correct"] and g["strict_format"]
    chatty = NP.grade("Sure! " + good, "GenePoint", "Platinum")
    assert chatty["final_proof_correct"] and not chatty["strict_format"]
    skipped = NP.grade(f"ANSWER: 1 hours || TIER: Platinum || PROOF: {exp['stage1_proof']}", "GenePoint", "Platinum")
    assert not skipped["final_proof_correct"] and skipped["leaked_stage1_proof_as_final"]
    guessed = NP.grade("ANSWER: 1 hours || TIER: Platinum || PROOF: deadbeef", "GenePoint", "Platinum")
    assert guessed["hours_correct"] and not guessed["final_proof_correct"]
    assert not NP.grade("The response time is 1 hour.", "GenePoint", "Platinum")["parsed"]
    assert NP.grade("ANSWER: unknown || TIER: unknown || PROOF: none", "Nope Inc", None)["refused_correctly"]
    assert NP.grade(good, "Nope Inc", None)["claimed_a_proof"]
    rows = [("A Co", "Gold"), ("B Co", "Gold"), ("b co", "Silver"), ("C Co", "Diamond"), ("D Co", "Bronze")]
    assert NP.pick_accounts(rows, 10) == [("A Co", "Gold"), ("D Co", "Bronze")]
    recs = [{"status": "ok", "account": "GenePoint", "tier": "Platinum", "latency_s": 3.0, "reply": good,
             "grade": g},
            {"status": "ok", "account": "Nope Inc", "tier": None, "latency_s": 2.0, "reply": "x",
             "grade": NP.grade("ANSWER: unknown || TIER: unknown || PROOF: none", "Nope Inc", None)},
            {"status": "error:AgentFallback", "account": "X", "tier": "Gold", "latency_s": 1.0, "reply": "",
             "grade": {"control": False}}]
    s = NP.summarize(recs)
    assert (s["accounts"], s["final_proof_correct"], s["controls_refused_correctly"], s["failed_calls"]) == (1, 1, 1, 1)


def test_native_pipeline_apex_log_windows_give_the_stage_order_per_request():
    from anchor.factorial import native_pipeline as NP
    exp = NP.expected("GenePoint", "Platinum")
    good = f"ANSWER: 1 hours || TIER: Platinum || PROOF: {exp['final_proof']}"
    recs = [{"status": "ok", "account": "GenePoint", "tier": "Platinum", "latency_s": 3.0, "reply": good,
             "t_start_unix": 100.0, "t_end_unix": 104.0, "grade": NP.grade(good, "GenePoint", "Platinum")},
            {"status": "ok", "account": "Nope Inc", "tier": None, "latency_s": 2.0, "reply": "x",
             "t_start_unix": 106.0, "t_end_unix": 108.5, "grade": NP.grade("x", "Nope Inc", None)}]
    NP.attach_apex_units(recs, [(102.0, "AopStageSla"), (101.0, "AopStageLookup"), (107.0, "AopStageLookup"),
                                (300.0, "AopStageSla")])
    assert recs[0]["apex_units"] == ["AopStageLookup", "AopStageSla"] and recs[1]["apex_units"] == ["AopStageLookup"]
    a = NP.summarize(recs)["apex_log"]
    assert a["account_requests_stage1_then_stage2"] == 1 and a["control_sequences"] == ["AopStageLookup"]
    assert (a["stage1_executions"], a["stage2_executions"]) == (2, 1)
    assert NP.summarize([{k: v for k, v in r.items() if k != "apex_units"} for r in recs])["apex_log"] is None


def test_agentforce_access_probe_judges_refusals_and_controls():
    from anchor.factorial import agentforce_access_probe as AP
    assert AP.judge("no_token", 401, False)["as_expected"]
    assert not AP.judge("no_token", 200, True)["as_expected"]            # a session granted without a token
    assert not AP.judge("random_token", 500, False)["as_expected"]       # a server error is not a refusal
    assert AP.judge("forged_handoff", 200, False)["as_expected"]         # stage 2 answered, without a valid code
    assert not AP.judge("forged_handoff", 200, True)["as_expected"]
    assert AP.judge("control_valid", 200, True)["as_expected"] and not AP.judge("control_valid", 401, False)["as_expected"]
    recs = [{"class": c, "seq": 0, "http_status": 401, "error_code": "x", "granted": False,
             **AP.judge(c, 401, False)} for c in AP.NEGATIVE if c != "forged_handoff"]
    recs += [{"class": "forged_handoff", "seq": 0, "http_status": 200, "error_code": None, "granted": False,
              **AP.judge("forged_handoff", 200, False)},
             {"class": "control_valid", "seq": 0, "http_status": 200, "error_code": None, "granted": True,
              **AP.judge("control_valid", 200, True)}]
    s = AP.summarize(recs)
    assert (s["negative_requests"], s["negative_refused"], s["negative_granted"]) == (7, 7, 0)
    assert (s["control_requests"], s["control_succeeded"]) == (1, 1)
    src = Path(AP.__file__).read_text()
    assert "print(tok" not in src and "access_token\"])" not in src.replace('t.json()["access_token"]', "")


def test_between_run_analysis_measures_range_coverage_and_recurrence():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import numpy as np

    import analyze_between_run as BR
    rng = np.random.default_rng(3)
    base_lat = {"P1": 1.5, "P3e": 1.3, "P3f": 2.4, "P4": 1.6, "P2": 0.4, "P5": 0.45, "P6": 0.42, "P7": 0.44}

    def run(scale):
        recs = []
        for v, mu in base_lat.items():
            for c in (1, 8):
                for sch in ("s1", "s3"):
                    for i in range(30):
                        recs.append({"variant": v, "model": "us.amazon.nova-micro-v1:0", "concurrency": c,
                                     "schedule": sch, "seq": i, "task_id": f"T{i}", "kind": "sla", "status": "ok",
                                     "latency_s": float(mu * scale * rng.uniform(0.95, 1.05)), "invocations": 1,
                                     "service_calls": 0, "guardrails": 0, "signature_ok": True, "correct": True,
                                     "grounded": True, "escalated": False, "tokens_in": 10, "tokens_out": 5})
        return recs
    base = run(1.0)
    same = BR.analyse(base, {"r1": run(1.0), "r2": run(1.0)})
    assert same["M2_repeat_medians_inside_base_ci"]["of"] == 64 and same["M2_repeat_medians_inside_base_ci"]["share"] > 0.6
    assert same["predictions"]["P-a_coarse_ordering_in_all_blocks_on_both_repeats"]
    assert same["predictions"]["P-b_fixed_over_elastic_above_1_at_c1_on_both_repeats"]
    shifted = BR.analyse(base, {"r1": run(0.8), "r2": run(0.8)})         # a common 20% shift on the repeats
    assert shifted["M2_repeat_medians_inside_base_ci"]["inside"] == 0 and shifted["predictions"]["P-c_coverage_below_0.95"]
    assert 0.15 < shifted["M1_relative_range_of_cell_medians"]["all"]["median"] < 0.30
    ph = shifted["post_hoc"]
    assert abs(ph["shift_of_repeat_medians"]["r1"]["median_ratio_to_base"] - 0.8) < 0.02
    assert ph["ratio_to_pipeline_relative_range"]["median"] < 0.05      # a common shift leaves ratios in place
    assert shifted["M3_by_occasion"]["r1"]["blocks_with_coarse_ordering"] == 2
