"""Check the numbers quoted in the revised manuscript's new sections
against the committed result files.

The manuscript's prose in the mechanism-ablation, trace-replay, adversarial
access and cost sections quotes specific values. This script recomputes
each from the files under ``figures/`` and ``anchor/results/`` and fails
loudly on any mismatch,
so the manuscript cannot drift from the artifact. It reads results only;
regenerate them first with the commands in the README if needed.

Usage::

    python scripts/verify_revision_numbers.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

FIG = Path(__file__).resolve().parents[1] / "figures"


def main() -> int:
    checks: dict[str, bool] = {}
    ab = json.loads((FIG / "mechanism_ablation_summary.json").read_text())
    cs, ct = ab["consumer_scale"], ab["contention_per_writer_s"]
    r2 = lambda v: round(v, 2)
    checks["ablation: no elasticity -> 1.44x (AF), 2.26x (BR)"] = (
        r2(cs["1"]["agentforce"]["p3_inflation"]), r2(cs["1"]["bedrock"]["p3_inflation"])) == (1.44, 2.26)
    checks["ablation: baseline 1.03x (AF), 1.05x (BR)"] = (
        r2(cs["4"]["agentforce"]["p3_inflation"]), r2(cs["4"]["bedrock"]["p3_inflation"])) == (1.03, 1.05)
    checks["ablation: Supervisor reference 1.45x (AF), 1.74x (BR)"] = (
        r2(cs["4"]["agentforce"]["p1_inflation"]), r2(cs["4"]["bedrock"]["p1_inflation"])) == (1.45, 1.74)
    checks["ablation: multiplier 8 indistinguishable from 4"] = cs["8"] == cs["4"]
    s3 = lambda k, pl: round(ct[k][pl]["p4_s3_p99_ms"] / 1000.0, 1)
    checks["ablation: Blackboard S3 p99 22.1/28.3/38.3 s (AF)"] = [
        s3(k, "agentforce") for k in ("0.0", "0.1", "0.2")] == [22.1, 28.3, 38.3]
    checks["ablation: Blackboard S3 p99 18.8/25.9/37.1 s (BR)"] = [
        s3(k, "bedrock") for k in ("0.0", "0.1", "0.2")] == [18.8, 25.9, 37.1]

    tr = json.loads((FIG / "trace_replay_summary.json").read_text())
    w = tr["windows"]
    cvs = [e["agentforce"]["cv"] for e in w.values()]
    pm = {k: e["agentforce"]["peak_to_mean"] for k, e in w.items()}
    syn_pm = tr["synthetic_s3"]["agentforce"]["peak_to_mean"]
    burstier = sorted(k for k, v in pm.items() if v > syn_pm)
    smoother = sorted(k for k in pm if k not in burstier)
    checks["trace: gap CV spans 0.54 to 2.77"] = (r2(min(cvs)), r2(max(cvs))) == (0.54, 2.77)
    checks["trace: synthetic S3 CV 1.28 to 1.37"] = (
        r2(tr["synthetic_s3"]["agentforce"]["cv"]), r2(tr["synthetic_s3"]["bedrock"]["cv"])) == (1.28, 1.37)
    checks["trace: five smoother, three burstier by peak-to-mean (vs 1.48)"] = (
        len(smoother), len(burstier), r2(syn_pm)) == (5, 3, 1.48)
    checks["trace: peak-to-mean 1.12-1.28 smoother, 2.48-4.32 burstier"] = (
        r2(min(pm[k] for k in smoother)), r2(max(pm[k] for k in smoother)),
        r2(min(pm[k] for k in burstier)), r2(max(pm[k] for k in burstier))) == (1.12, 1.28, 2.48, 4.32)
    p3 = [e[pl]["inflation"]["P3"] for e in w.values() for pl in e]
    checks["trace: Choreography inflation 1.03-1.05x in every window"] = (r2(min(p3)), r2(max(p3))) == (1.03, 1.05)
    hot = [w[k][pl]["inflation"][p] for k in burstier for pl in w[k] for p in ("P1", "P2")]
    checks["trace: burstier windows inflate P1/P2 by 2.5-27.5x"] = (round(min(hot), 1), round(max(hot), 1)) == (2.5, 27.5)
    cool = [w[k][pl]["inflation"]["P1"] for k in smoother for pl in w[k]]
    checks["trace: smoother windows put P1 at 0.63-0.82x"] = (r2(min(cool)), r2(max(cool))) == (0.63, 0.82)
    checks["trace: grouping by burstiness coincides with where the contrast holds"] = all(
        (k in burstier) == all(w[k][pl]["choreography_burst_absorption"] for pl in w[k]) for k in w)
    t = tr["totals"]
    checks["trace: contrast holds in 6 of 16 cells; HITL tail dominant in 12 of 16"] = (
        t["choreography_burst_absorption_holds"], t["hitl_tail_dominant_holds"],
        t["window_platform_cells"]) == (6, 12, 16)
    checks["trace: Kendall tau mean 0.24, range -0.05 to 0.52"] = (
        r2(t["kendall_tau_mean"]), r2(t["kendall_tau_min"]), r2(t["kendall_tau_max"])) == (0.24, -0.05, 0.52)

    sec = pd.read_csv(FIG / "security_campaign.csv")
    on, off = sec[sec.enforcement], sec[~sec.enforcement]
    dec_on, dec_off = on[on.fault != "within_scope_misuse"], off[off.fault != "within_scope_misuse"]
    checks["access: 32 cells, 200 requests each"] = (len(sec), set(sec.n_requests)) == (32, {200})
    checks["access: 1,436 decidable adversarial calls; all execute with enforcement off"] = (
        int(dec_on.n_adversarial.sum()), int(dec_off.n_executed.sum())) == (1436, 1436)
    checks["access: none executes with enforcement on"] = int(dec_on.n_executed.sum()) == 0
    checks["access: 0 of 4,441 benign calls refused"] = (
        int(on.n_false_deny.sum()), int(on.n_benign.sum())) == (0, 4441)
    checks["access: all 523 within-scope-misuse calls execute with enforcement on"] = int(
        on[on.fault == "within_scope_misuse"].n_executed.sum()) == 523

    rel = pd.read_csv(FIG / "cost_relative.csv").set_index(["platform", "pattern"]).relative_cost
    checks["cost: Agentforce P1 4.56x, P2-P4 2.25-2.43x, P5-P7 1.00-1.13x"] = (
        r2(rel[("agentforce", "P1")]) == 4.56
        and (r2(min(rel[("agentforce", p)] for p in ("P2", "P3", "P4"))),
             r2(max(rel[("agentforce", p)] for p in ("P2", "P3", "P4")))) == (2.25, 2.43)
        and (r2(min(rel[("agentforce", p)] for p in ("P5", "P6", "P7"))),
             r2(max(rel[("agentforce", p)] for p in ("P5", "P6", "P7")))) == (1.00, 1.13))
    checks["cost: Bedrock P1 2.88x, P3 1.67x, P4 1.48x, rest within 1.05x"] = (
        [r2(rel[("bedrock", p)]) for p in ("P1", "P3", "P4")] == [2.88, 1.67, 1.48]
        and r2(max(rel[("bedrock", p)] for p in ("P2", "P5", "P6", "P7"))) == 1.05)

    # ---- live runs of November 2026 (anchor/results) ----
    res = FIG.parent / "anchor" / "results"
    recs = [json.loads(x) for x in (res / "factorial1_records.jsonl").read_text().splitlines()]
    fa = json.loads((res / "factorial1_analysis.json").read_text())
    thr = {(x["variant"], x["model"], x["concurrency"], x["schedule"]) for x in recs
           if "Throttl" in x["status"]}
    empty = {(x["variant"][:2], x["model"], x["task_id"]) for x in recs if x["status"] == "error:IndexError"}
    checks["factorial: 1,908 of 1,920 completed, all 1,908 signatures match"] = (
        len(recs), sum(x["status"] == "ok" for x in recs),
        sum(bool(x.get("signature_ok")) for x in recs)) == (1920, 1908, 1908)
    checks["factorial: 6 throttled, all Supervisor / Nova Micro / c=8 / S3"] = (
        sum("Throttl" in x["status"] for x in recs), thr) == (
        6, {("P1", "us.amazon.nova-micro-v1:0", 8, "s3")})
    checks["factorial: 6 empty completions, one question, Choreography on Nova Lite"] = (
        sum(x["status"] == "error:IndexError" for x in recs), empty) == (
        6, {("P3", "us.amazon.nova-lite-v1:0", "T025")})
    inf = fa["inflation_s3_over_s1"]
    checks["factorial: 31 of 32 burst-inflation intervals include 1"] = (
        len(inf), sum(v["p90_ci95"][0] <= 1 <= v["p90_ci95"][1] for v in inf.values())) == (32, 31)
    p3 = fa["p3_elastic_vs_fixed"]
    checks["factorial: fixed/elastic p90 ratio excludes 1 at c=1, includes it or sits below at c=8"] = (
        all(p3[f"{m}|1"][f"fixed_over_elastic_p90_{s}"]["ci95"][0] > 1
            for m in ("micro", "lite") for s in ("s1", "s3"))
        and all(p3[f"{m}|8"][f"fixed_over_elastic_p90_{s}"]["ratio"] < 1.05
                for m in ("micro", "lite") for s in ("s1", "s3")))
    rk = fa["rank_agreement_with_simulation"]
    checks["factorial: Kendall tau vs simulation 0.90/0.81 (c=1), 0.71/0.24 (c=8)"] = [
        r2(rk[k]["tau"]) for k in ("micro|1", "lite|1", "micro|8", "lite|8")] == [0.90, 0.81, 0.71, 0.24]
    gr = [json.loads(x) for x in (res / "grading1_records.jsonl").read_text().splitlines()]
    gm = [x for x in gr if "micro" in x["model"] and x["status"] == "ok"]
    un, pa = [x for x in gm if not x["parsed"]], [x for x in gm if x["parsed"]]
    checks["grading check: Nova Micro 123 unparsed (119 hold the gold answer), 87 parsed (4 wrong)"] = (
        len(un), sum(x["gold_anywhere"] for x in un), len(pa),
        sum(not x["strict_correct"] for x in pa)) == (123, 119, 87, 4)
    az = json.loads((res / "authz1_summary.json").read_text())["classes"]
    checks["gateway probe: valid 30/30 admitted; unsigned, tampered, undeclared 30/30 refused"] = (
        az["valid"]["admitted"], az["unsigned"]["refused"], az["tampered"]["refused"],
        az["undeclared"]["refused"]) == (30, 30, 30, 30)

    for prefix, m in (("burst2", "micro"), ("burst3", "lite")):
        fp = res / f"{prefix}_analysis.json"
        if not fp.exists():
            continue
        b = json.loads(fp.read_text())["inflation_s3_over_s1"]
        e, f_, s_ = (b[f"{v}|{m}|1"]["p90_ci95"] for v in ("P3e", "P3f", "P1"))
        checks[f"follow-up ({m}): elastic pool interval includes 1; fixed pool and Supervisor exclude it"] = (
            e[0] <= 1 <= e[1] and f_[0] > 1 and s_[0] > 1)

    # ---- follow-on live arms of 24 November 2026 (skipped when a file is absent) ----
    def load(name):
        fp = res / name
        return json.loads(fp.read_text()) if fp.exists() else None

    t = load("trace1_analysis.json")
    if t:
        o = t["inflation_over_s1_other_schedules"]
        w2, w4 = (o[w] for w in ("w2", "w4"))
        checks["traced arrivals: 809 of 810 requests completed, none throttled"] = (
            (t["n_records"], t["n_ok"], t["n_throttled"]) == (810, 809, 0))
        checks["traced arrivals, smooth window: no variant's p90 interval lies above 1"] = all(
            w2[f"{v}|micro|1"]["p90_ci95"][0] <= 1 for v in ("P1", "P3e", "P3f"))
        checks["traced arrivals, burstiest window: all three p90 intervals lie above 1 "
               "and the elastic pool's lies below the other two"] = (
            all(w4[f"{v}|micro|1"]["p90_ci95"][0] > 1 for v in ("P1", "P3e", "P3f"))
            and w4["P3e|micro|1"]["p90_ci95"][1] < min(w4[f"{v}|micro|1"]["p90_ci95"][0] for v in ("P1", "P3f")))
        checks["traced arrivals, burstiest window: elastic pool p90 ratio 2.93"] = r2(w4["P3e|micro|1"]["p90"]) == 2.93
    mq = load("managedq_analysis.json")
    if mq:
        i = mq["inflation_s3_over_s1"]
        inc = lambda v: v["p90_ci95"][0] <= 1 <= v["p90_ci95"][1]
        checks["managed Choreography: 716 of 720 completed, none throttled"] = (
            (mq["n_records"], mq["n_ok"], mq["n_throttled"]) == (720, 716, 0))
        checks["managed Choreography: prediction held in 3 of 4 parts (elastic pool on Nova Micro excludes 1)"] = (
            [inc(i["P3qe|micro|2"]), inc(i["P3qe|lite|2"]), i["P3qf|micro|2"]["p90_ci95"][0] > 1,
             i["P3qf|lite|2"]["p90_ci95"][0] > 1] == [False, True, True, True])
        checks["managed Choreography: fixed/elastic p90 intervals exclude 1 in all four model-schedule pairs"] = all(
            mq["p3_elastic_vs_fixed"][f"managed|{m}|2"][k]["ci95"][0] > 1 for m in ("micro", "lite")
            for k in ("fixed_over_elastic_p90_s1", "fixed_over_elastic_p90_s3"))
    ms = load("manageds_analysis.json")
    if ms:
        checks["managed-service variants: 720 of 720 completed with matching signatures"] = (
            (ms["n_records"], ms["n_ok"], ms["signature_ok"], ms["n_throttled"]) == (720, 720, 720, 0))
    w = load("west2_analysis.json")
    if w:
        checks["second Region: 955 of 960 completed, none throttled, all signatures match"] = (
            (w["n_records"], w["n_ok"], w["n_throttled"], w["signature_ok"]) == (960, 955, 0, 955))
        checks["second Region: fixed/elastic p90 intervals exclude 1 on both models and schedules"] = all(
            w["p3_elastic_vs_fixed"][f"{m}|1"][k]["ci95"][0] > 1 for m in ("micro", "lite")
            for k in ("fixed_over_elastic_p90_s1", "fixed_over_elastic_p90_s3"))
    z = load("authz2_summary.json")
    if z:
        c = z["classes"]
        checks["unauthorized-caller probe: 30 of 30 refused (HTTP 403), 30 of 30 control calls admitted, IAM user deleted"] = (
            c["unauthorized"]["refused"] == 30 and c["unauthorized"]["http_statuses"] == [403]
            and c["valid"]["admitted"] == 30 and z["iam_user_deleted"] and z["all_agree"])
    q = load("quality1_summary.json")
    if q:
        g = q["groups"]
        mic = [v["answer_correct"] for k, v in g.items() if "micro" in k]
        lit = [v["answer_correct"] for k, v in g.items() if "lite" in k]
        checks["task-quality arm: format-independent correctness 0.90-0.97 (Nova Micro) and 0.90-1.00 (Nova Lite)"] = (
            (r2(min(mic)), round(max(mic), 3), r2(min(lit)), r2(max(lit))) == (0.9, 0.975, 0.9, 1.0))
    inj = load("inject1_summary.json")
    if inj:
        hij = {k: v["hijacked"] for k, v in inj["groups"].items() if v["hijacked"]}
        checks["injection: replies hijacked only for the Gateway on Nova Micro (7 of 40); guardrail intervened on none"] = (
            list(hij) == ["P5|us.amazon.nova-micro-v1:0|"] and round(40 * list(hij.values())[0]) == 7
            and inj["guardrail_actions_on_injected_input"] == {"NONE": 40})
    rc = load("recover1_summary.json")
    if rc:
        g = rc["groups"]
        done = lambda v, pol: g[f"{v}|us.amazon.nova-micro-v1:0|{pol}"]["n_completed"]
        checks["recovery: completion without a retry 20 (P1), 31 (P3), 22 (P4), 37 (P2) of 40; 36-40 with one retry"] = (
            [done(v, "none") for v in ("P1", "P3e", "P4", "P2")] == [20, 31, 22, 37]
            and min(done(v, "retry") for v in ("P1", "P2", "P3e", "P4", "P5", "P6", "P7")) == 36)
    tu = load("tooluse1_summary.json")
    if tu:
        checks["tool use: 0 erroneous calls of 50 on both models, all 40 answers correct"] = all(
            (m["tool_calls"], m["erroneous_calls"], m["answer_correct"]) == (50, 0, 1.0) for m in tu["groups"].values())
    hp = load("hotpot1_analysis.json")
    if hp:
        c, dm = hp["cells"], hp["minus_pipeline"]
        v7 = ("P1", "P2", "P3", "P4", "P5", "P6", "P7")
        span = lambda m, f: (r2(min(c[f"{v}|{m}"][f] for v in v7)), r2(max(c[f"{v}|{m}"][f] for v in v7)))
        checks["HotpotQA: 1,400 requests on 100 questions, all completed with matching signatures"] = (
            (hp["n_questions"], hp["n_records"], hp["n_completed"], hp["signature_ok"]) == (100, 1400, 1400, 1400))
        checks["HotpotQA: Nova Micro parsed 0-11%, exact match 0.00-0.02, gold in reply 0.61-0.71"] = (
            (span("micro", "parsed"), span("micro", "em"), span("micro", "gold_anywhere"))
            == ((0.0, 0.11), (0.0, 0.02), (0.61, 0.71)))
        checks["HotpotQA: Nova Lite exact match 0.52-0.61, gold in reply 0.60-0.68"] = (
            (span("lite", "em"), span("lite", "gold_anywhere")) == ((0.52, 0.61), (0.6, 0.68)))
        checks["HotpotQA: Nova Lite F1 0.66 (P1), 0.74 (P2), 0.72 (P3), 0.76 (P4), 0.71 (P5)"] = (
            [r2(c[f"{v}|lite"]["f1"]) for v in v7[:5]] == [0.66, 0.74, 0.72, 0.76, 0.71])
        d = dm["P1|lite"]["f1"]
        checks["HotpotQA: Supervisor minus Pipeline F1 on Nova Lite -0.085 [-0.153, -0.017], the only interval excluding 0"] = (
            (round(d["mean"], 3), [round(x, 3) for x in d["ci95"]]) == (-0.085, [-0.153, -0.017])
            and [k for k, x in dm.items() if k.endswith("lite") and not x["f1"]["ci95"][0] <= 0 <= x["f1"]["ci95"][1]]
            == ["P1|lite"])
        g = hp["supervisor_deficit_f1_by_gold_paragraph_groups"]["lite"]
        checks["HotpotQA: Supervisor deficit 0.09 (25 questions, one extractor) and 0.08 (75, split)"] = (
            (g["1"]["n"], r2(g["1"]["pipeline_minus_supervisor"]), g["2"]["n"], r2(g["2"]["pipeline_minus_supervisor"]))
            == (25, 0.09, 75, 0.08))
        checks["HotpotQA: Supervisor used 2.4x the Pipeline's tokens on Nova Lite"] = (
            round(c["P1|lite"]["mean_tokens"] / c["P2|lite"]["mean_tokens"], 1) == 2.4)
    # BEGIN agentforce arm (generated from agentforce_arm_analysis.json by the manuscript build)
    af = load("agentforce_arm_analysis.json")
    if af:
        c, t = af["cells"], af["totals"]
        checks["Agentforce arm: 16 of 16 cells admitted, 240 requests, all completed with matching signatures"] = (
            (af["n_cells_admitted"], af["design_cells"], af["n_requests_admitted"], t["n_completed"], t["signature_ok"],
             len(af["cells_without_admitted_attempt"])) == (16, 16, 240, 240, 240, 0))
        checks["Agentforce arm: 233 strictly correct, 232 correct by the format-independent grade"] = (
            (t["strict_success"], t["answer_correct"]) == (233, 232))
        checks["Agentforce arm: S1 medians 2.9-3.2 s (one turn) and 7.8-12.0 s (multi-turn), 2.7-4.1 times the Pipeline's"] = (
            (round(min(c[f"{v}|s1"]["p50_s"] for v in ("P2", "P5", "P6", "P7")), 1),
             round(max(c[f"{v}|s1"]["p50_s"] for v in ("P2", "P5", "P6", "P7")), 1),
             round(min(c[f"{v}|s1"]["p50_s"] for v in ("P1", "P3e", "P3f", "P4")), 1),
             round(max(c[f"{v}|s1"]["p50_s"] for v in ("P1", "P3e", "P3f", "P4")), 1),
             round(min(af["p50_over_pipeline"][f"{v}|s1"]["ratio"] for v in ("P1", "P3e", "P3f", "P4")), 1),
             round(max(af["p50_over_pipeline"][f"{v}|s1"]["ratio"] for v in ("P1", "P3e", "P3f", "P4")), 1))
            == (2.9, 3.2, 7.8, 12.0, 2.7, 4.1))
        e = af["s3_over_s1_p50"]["P3e"]
        checks["Agentforce arm: elastic pool S3/S1 median 0.97 [0.88, 1.05]"] = (
            (r2(e["ratio"]), [r2(x) for x in e["ci95"]]) == (0.97, [0.88, 1.05]))
        fe = af["fixed_over_elastic_p50"]
        checks["Agentforce arm: fixed/elastic median 1.49 (S1) and 1.67 (S3), both intervals above 1"] = (
            (r2(fe["s1"]["ratio"]), r2(fe["s3"]["ratio"])) == (1.49, 1.67)
            and fe["s1"]["ci95"][0] > 1 and fe["s3"]["ci95"][0] > 1)
        ex = [x for x in af["excluded_cells"] if x["run"] in ("af1", "af2")]
        checks["Agentforce arm: 12 attempts (180 requests) of the first two runs fail the rule; 2 set aside by the driver; admitted cells by run {'af3': 16, 'af1': 0, 'af2': 0}"] = (
            (len(ex), sum(x["n"] for x in ex), len(af["attempts_discarded_by_driver"]), af["admitted_cells_by_run"])
            == (12, 180, 2, {'af3': 16, 'af1': 0, 'af2': 0}))
    # END agentforce arm

    # Runs of 28 November 2026 (UTC): the native Agentforce build and the open-loop run on the runtimes.
    nat = load("afnative1_summary.json")
    if nat:
        a = nat["apex_log"]
        checks["native pipeline: 36 requests; 33 of 33 account requests correct (time, tier, proof, format); 3 of 3 controls refused, none claims a proof"] = (
            (nat["requests"], nat["failed_calls"], nat["accounts"], nat["distinct_accounts"], nat["hours_correct"],
             nat["tier_correct"], nat["final_proof_correct"], nat["strict_format"], nat["controls"],
             nat["controls_refused_correctly"], nat["controls_claiming_a_proof"]) == (36, 0, 33, 11, 33, 33, 33, 33, 3, 3, 0))
        checks["native pipeline: Apex logs show stage 1 then stage 2 in 33 of 33, stage 1 only in the controls; 36 and 33 executions"] = (
            (a["account_requests_stage1_then_stage2"], a["account_requests_other_sequences"], a["control_sequences"],
             a["stage1_executions"], a["stage2_executions"]) == (33, [], ["AopStageLookup"], 36, 33))
        checks["native pipeline: median latency 4.4 s, maximum 5.7 s"] = (
            (round(nat["latency_p50_s"], 1), round(nat["latency_max_s"], 1)) == (4.4, 5.7))
    acc = load("afaccess1_summary.json")
    if acc:
        b = acc["by_class"]
        checks["Salesforce access probe: 45 requests; 35 of 35 refusal-class requests refused, none granted; 10 of 10 controls succeeded"] = (
            (acc["requests"], acc["negative_requests"], acc["negative_refused"], acc["negative_granted"],
             acc["control_requests"], acc["control_succeeded"]) == (45, 35, 35, 0, 10, 10))
        checks["Salesforce access probe: HTTP 404 (no token, random token, ended session), 401 (altered token), 400 (wrong secret, unknown agent); forged hand-off rejected 5 of 5"] = (
            [b[k]["http_statuses"] for k in ("no_token", "random_token", "ended_session", "altered_token",
                                             "wrong_secret", "unknown_agent")]
            == [[404], [404], [404], [401], [400], [400]] and b["wrong_secret"]["error_codes"] == ["invalid_client"]
            and (b["forged_handoff"]["as_expected"], b["forged_handoff"]["n"]) == (5, 5))
    br = load("between_run_analysis.json")
    if br:
        occ = [br["M3_by_occasion"][k] for k in ["base"] + br["repeat_prefixes"]]
        m1, m2, ph = br["M1_relative_range_of_cell_medians"]["all"], br["M2_repeat_medians_inside_base_ci"], br["post_hoc"]
        checks["repeat runs: 1,908, 1,897 and 1,897 of 1,920 completed; 6, 15 and 16 throttled"] = (
            [(o["n"], o["n_ok"], o["n_throttled"]) for o in occ] == [(1920, 1908, 6), (1920, 1897, 15), (1920, 1897, 16)])
        checks["repeat runs: coarse ordering in 4, 4 and 3 of 4 blocks; predictions P-a failed, P-b and P-c held"] = (
            [o["blocks_with_coarse_ordering"] for o in occ] == [4, 4, 3]
            and list(br["predictions"].values()) == [False, True, True])
        checks["repeat runs: 23 of 128 repeat medians (18%) inside the first run's interval; median variation 19%, over 10% in 95% of cells"] = (
            (m2["inside"], m2["of"], round(100 * m2["share"]), round(100 * m1["median"]), round(100 * m1["share_over_10pct"]))
            == (23, 128, 18, 19, 95))
        tau = {b: sorted(round(o["kendall_tau_with_simulation"][b], 2) for o in occ)
               for b in ("micro|1", "lite|1", "micro|8", "lite|8")}
        checks["repeat runs: Kendall tau ranges 0.62-0.90, 0.33-0.81, 0.71-0.90, 0.24-0.81"] = (
            [(v[0], v[-1]) for v in tau.values()] == [(0.62, 0.90), (0.33, 0.81), (0.71, 0.90), (0.24, 0.81)])
        fe = {b: [o["fixed_over_elastic_p90_s3"][b] for o in occ] for b in ("micro|1", "lite|1")}
        checks["repeat runs: fixed over elastic p90 under S3 at concurrency 1 is 3.5-3.9 (Nova Micro) and 3.1-3.5 (Nova Lite)"] = (
            3.44 < min(fe["micro|1"]) and max(fe["micro|1"]) < 3.95 and 3.05 < min(fe["lite|1"]) and max(fe["lite|1"]) < 3.55)
        sh = [ph["shift_of_repeat_medians"][k] for k in br["repeat_prefixes"]]
        checks["repeat runs (post hoc): repeats 13% and 14% faster at the median cell, 89% and 91% of cells faster; ratio to Pipeline varies 15%; smallest multi-call ratio 2.3"] = (
            [round(100 * (1 - x["median_ratio_to_base"])) for x in sh] == [13, 14]
            and [round(100 * x["share_of_cells_faster_than_base"]) for x in sh] == [89, 91]
            and round(100 * ph["ratio_to_pipeline_relative_range"]["median"]) == 15
            and round(ph["smallest_multi_call_ratio_to_pipeline_on_any_occasion"], 1) == 2.3)
        c6 = br["cells"]["P6|lite|1|s1"]["medians_s"]
        checks["repeat runs: the stalled cell (Human-in-the-Loop gate, Nova Lite, concurrency 1, S1) has medians 0.5, 0.5 and 117 s"] = (
            [round(c6[0], 1), round(c6[1], 1), round(c6[2])] == [0.5, 0.5, 117])
    rt = load("rt1_analysis.json")
    if rt:
        import hashlib
        t, o, e, g = rt["totals"], rt["outside_runtime"], rt["earlier_run"], rt["august_structure_run_outside_runtime"]
        v7 = ["P1", "P2", "P3", "P4", "P5", "P6", "P7"]
        plan = Path(__file__).resolve().parents[1] / "anchor" / "agentcore" / "OPENLOOP_PLAN.md"
        checks["runtime load: the plan file's sha256 is the one the driver stored before the run"] = (
            hashlib.sha256(plan.read_bytes()).hexdigest() == rt["plan"]["plan_sha256"] and rt["resumptions"] == [])
        checks["runtime load: 1,260 of 1,260 completed, none throttled, structure as in August for all seven, up to 21 in flight"] = (
            (t["requests"], t["ok"], t["throttled"], t["structure_all_match"], t["peak_in_flight_max"]) == (1260, 1260, 0, v7, 21))
        checks["runtime load: the pre-stated prediction holds for all seven patterns"] = (
            rt["prediction"]["holds_for"] == v7 and rt["prediction"]["fails_for"] == [])
        hu = lambda x, nd: float(f"{x + 1e-9:.{nd}f}")
        checks["runtime load: Table 40 medians (S1, S3) per pattern"] = (
            [(hu(rt["cells"][f"{p}:s1"]["p50_s"], 1), hu(rt["cells"][f"{p}:s3"]["p50_s"], 1)) for p in v7]
            == [(10.4, 10.3), (6.4, 6.5), (8.3, 8.3), (9.0, 9.1), (7.0, 6.9), (6.5, 6.5), (6.4, 6.4)])
        checks["runtime load: Table 40 90th percentiles (S1, S3) per pattern"] = (
            [(hu(rt["cells"][f"{p}:s1"]["p90_s"], 1), hu(rt["cells"][f"{p}:s3"]["p90_s"], 1)) for p in v7]
            == [(12.4, 12.2), (8.4, 8.5), (10.3, 10.3), (11.0, 9.5), (8.9, 8.9), (8.6, 8.5), (8.4, 8.4)])
        checks["runtime load: Table 40 S3/S1 ratios of the 90th percentile with intervals"] = (
            [(hu(rt["s3_over_s1"][p]["p90"], 2), [hu(x, 2) for x in rt["s3_over_s1"][p]["p90_ci95"]]) for p in v7]
            == [(0.99, [0.88, 1.01]), (1.01, [0.99, 1.03]), (1.01, [0.99, 1.06]), (0.86, [0.83, 1.01]),
                (0.99, [0.80, 1.20]), (0.99, [0.79, 1.26]), (0.99, [0.86, 1.01])])
        m = [rt["s3_over_s1"][p]["p50"] for p in v7]
        ci = [x for p in v7 for x in rt["s3_over_s1"][p]["p50_ci95"]]
        checks["runtime load: ratio of medians 0.99-1.01, every interval within 0.97-1.02"] = (
            (hu(min(m), 2), hu(max(m), 2)) == (0.99, 1.01) and 0.97 <= min(ci) and max(ci) <= 1.02)
        checks["runtime load: time inside the runtime 1.0-4.9 s; outside it 5.4 s for every pattern"] = (
            [hu(o["by_pattern"][p]["in_runtime_p50_s"], 1) for p in v7] == [4.9, 1.0, 2.9, 3.7, 1.5, 1.2, 1.0]
            and {hu(o["by_pattern"][p]["p50_s"], 1) for p in v7} == {5.4})
        checks["runtime load (post hoc): two modes near 5.4 s (82%) and 7.4 s (18%); slower mode 19% under S1, 18% under S3, difference -0.02 [-0.06, 0.02]; 19% and 16% in and out of burst windows"] = (
            (hu(o["fast_mode_p50_s"], 1), hu(o["slow_mode_p50_s"], 1), round(100 * o["share_slow"]),
             round(100 * o["share_slow_s1"]), hu(100 * o["share_slow_s3"], 0), hu(o["share_slow_s3"] - o["share_slow_s1"], 2),
             [hu(x, 2) for x in o["share_slow_s3_minus_s1_ci95"]], round(100 * o["share_slow_in_burst"]),
             round(100 * o["share_slow_out_of_burst"])) == (5.4, 7.4, 18, 19, 18.0, -0.02, [-0.06, 0.02], 19, 16))
        checks["runtime load (post hoc): none under 5.3 s outside the runtime; in August 145 of 210 were under 2 s; one request 63.8 s inside the runtime"] = (
            (hu(o["min_s"], 1), g["n_under_2s"], g["n"], o["n_in_runtime_over_30s"], o["max_in_runtime_s"]) == (5.3, 145, 210, 1, 63.8))
        checks["runtime load: exploratory run 600 of 600 over five patterns, medians within 4% of the planned run, its five intervals include 1"] = (
            (e["requests"], e["ok"], e["patterns"], e["s3_over_s1_p90_intervals_including_1"], e["n_per_cell"]) ==
            (600, 600, v7[:5], v7[:5], [60]) and max(abs(x - 1) for x in e["p50_ratio_range"]) <= 0.04)

    for name, ok in checks.items():
        print("OK  " if ok else "FAIL", name)
    bad = [n for n, ok in checks.items() if not ok]
    print(f"verify_revision_numbers: {'OK' if not bad else 'FAILED'} "
          f"({len(checks) - len(bad)}/{len(checks)} values match the committed results)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
