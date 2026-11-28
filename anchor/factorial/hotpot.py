"""Public-benchmark arm: HotpotQA (distractor setting), seven call structures.

HotpotQA questions need facts from two of ten Wikipedia paragraphs, so they
give a multi-step structure something to do, which the harness's own
single-retrieval questions do not. Each pattern keeps the invocation count
frozen for it in ``tests/fixtures/pattern_signatures.json``; only the prompts
are those of a multi-hop reading task.

Grading follows the benchmark's own evaluation script: answers are normalized
(lower case, punctuation and articles removed), then scored by exact match
and token F1. Two more facts are recorded because replies do not always
follow the requested format: whether the reply parsed, and whether the
normalized gold answer occurs anywhere in it. Supporting-fact recall is the
share of the two gold paragraphs the reply cites.

``prepare`` draws a seeded sample from the development set, read from the
original JSON file or from the Hugging Face parquet copy (CC BY-SA 4.0; Yang
et al., EMNLP 2018). Timing is not measured: client
retries are on. No reply text is stored. Creates NO AWS resource.

Usage:
    python -m anchor.factorial.hotpot prepare --src hotpot_dev_distractor_v1.json
    python -m anchor.factorial.hotpot run --prefix hotpot1
    python -m anchor.factorial.hotpot analyze --prefix hotpot1

The sample file is not redistributed. ``data/hotpot/hotpot_dev_distractor_sample100.ids.json``
lists the hundred question ids and the checksum of the sample that ``prepare`` writes.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import string
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from anchor.factorial import harness as H

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "anchor" / "results"
SAMPLE = ROOT / "data" / "hotpot" / "hotpot_dev_distractor_sample100.json"
DEFAULT_MODELS = "us.amazon.nova-micro-v1:0,us.amazon.nova-lite-v1:0"
VARIANTS = ("P1", "P2", "P3", "P4", "P5", "P6", "P7")
FINAL = ("ROLE: final. Answer the question using only the passages; it needs facts from two of "
         "them. Reply with exactly one line and nothing else: "
         "ANSWER: <the shortest exact answer> || SOURCES: <ids of the passages you used, comma separated>")
PLAN = "ROLE: plan. In one sentence, say which two facts must be found to answer the question."
EXTRACT = ("ROLE: extract. From these passages only, quote the facts that help answer the question, "
           "each with its passage id. If none help, reply NONE.")
SELECT = "ROLE: select. Name the ids of the two passages needed to answer the question, and why."
BRIDGE = "ROLE: bridge. State the intermediate fact that links the two needed passages."


def normalize(s: str) -> str:
    s = "".join(ch for ch in s.lower() if ch not in set(string.punctuation))
    s = re.sub(r"\b(a|an|the)\b", " ", s)
    return " ".join(s.split())


def f1(pred: str, gold: str) -> float:
    p, g = normalize(pred).split(), normalize(gold).split()
    common = sum((Counter(p) & Counter(g)).values())
    if not p or not g or not common:
        return float(p == g)
    prec, rec = common / len(p), common / len(g)
    return 2 * prec * rec / (prec + rec)


def grade(task: H.Task, gold_ids: set[str], text: str) -> dict:
    m = re.search(r"ANSWER:\s*(.*?)\s*(?:\|\||\n|$)", text or "", re.DOTALL)
    pred = m.group(1) if m else (text or "")
    cited = {x.upper() for x in re.findall(r"DOC-\d+", text or "")}
    return {"parsed": bool(m and "||" in (text or "")), "em": normalize(pred) == normalize(task.gold_answer),
            "f1": round(f1(pred, task.gold_answer), 4),
            "gold_anywhere": normalize(task.gold_answer) in normalize(text or ""),
            "support_recall": round(len(cited & gold_ids) / len(gold_ids), 4),
            "cites_only_gold": bool(cited) and cited <= gold_ids, "empty": not (text or "").strip()}


def load(n: int | None = None) -> list[tuple[H.Task, set[str]]]:
    out = []
    for q in json.loads(SAMPLE.read_text())["questions"][:n]:
        passages = tuple((f"DOC-{k + 1}", f"[DOC-{k + 1}] {title}: {' '.join(sents)}")
                         for k, (title, sents) in enumerate(q["context"]))
        titles = [t for t, _ in q["context"]]
        gold = {f"DOC-{titles.index(t) + 1}" for t in q["supporting_titles"] if t in titles}
        out.append((H.Task(q["id"], q["type"], q["question"], passages, q["answer"], sorted(gold)[0]), gold))
    return out


def _p1(r):
    plan = r.call(PLAN, f"TASK: {r.task.task_id}\nQUESTION: {r.task.question}")
    ps = r.task.passages
    groups = [ps[0:4], ps[4:7], ps[7:10]]
    with ThreadPoolExecutor(max_workers=3) as pool:
        notes = list(pool.map(lambda g: r.call(EXTRACT, r.context(passages=g) + f"\nPLAN: {plan}"), groups))
    return r.outcome(r.call(FINAL, r.context() + "\nCOLLABORATOR NOTES:\n" + "\n".join(notes)))


def _p2(r):
    return r.outcome(r.call(FINAL, r.context()))


def _p3(r):
    out = ""
    for k, system in enumerate((SELECT, BRIDGE, FINAL)):
        r.service()
        out = r.call(system, r.context() + (f"\nUPSTREAM EVENT: {out[:400]}" if k else ""))
    return r.outcome(out)


def _p4(r):
    board, text = {"question": r.task.question}, ""
    r.service()
    for k, system in enumerate((SELECT, BRIDGE, FINAL)):
        r.service()
        text = r.call(system, r.context() + f"\nBLACKBOARD: {json.dumps(board)}")
        r.service()
        board[f"contribution_{k}"] = text[:400]
    r.service()
    return r.outcome(text)


def _p5(r):
    r.service(6)
    tools = "search: " + "\n".join(p for _, p in r.task.passages) + "\ncalculator: no additional data\ncrm_lookup: no additional data"
    return r.outcome(r.call(FINAL, r.context(passages=()) + "\nTOOL RESULTS:\n" + tools))


def _p6(r):
    text = r.call(FINAL, r.context())
    r.guard += 1
    return r.outcome(text)


def _p7(r):
    return r.outcome(r.call(FINAL, r.context(), region=r.env.remote_region))


RUN = {"P1": _p1, "P2": _p2, "P3": _p3, "P4": _p4, "P5": _p5, "P6": _p6, "P7": _p7}


def prepare(src: str, n: int, seed: int) -> None:
    if src.endswith(".parquet"):                                # the Hugging Face copy (hotpotqa/hotpot_qa)
        import pandas as pd
        data = [{"_id": r["id"], "question": r["question"], "answer": r["answer"], "type": r["type"],
                 "level": r["level"],
                 "context": [[t, [str(x) for x in ss]] for t, ss in
                             zip(r["context"]["title"], r["context"]["sentences"])],
                 "supporting_facts": [[t, int(i)] for t, i in
                                      zip(r["supporting_facts"]["title"], r["supporting_facts"]["sent_id"])]}
                for r in pd.read_parquet(src).to_dict("records")]
    else:
        data = json.loads(Path(src).read_text())
    data = sorted(data, key=lambda q: q["_id"])
    data = [q for q in data if len(q["context"]) == 10]
    pick = random.Random(seed).sample(data, n)
    qs = [{"id": q["_id"], "question": q["question"], "answer": q["answer"], "type": q["type"],
           "level": q["level"], "context": q["context"],
           "supporting_titles": sorted({t for t, _ in q["supporting_facts"]})} for q in pick]
    SAMPLE.parent.mkdir(parents=True, exist_ok=True)
    SAMPLE.write_text(json.dumps({
        "source": "HotpotQA development (validation) set, distractor setting",
        "url": "https://huggingface.co/datasets/hotpotqa/hotpot_qa (distractor/validation-00000-of-00001.parquet)",
        "license": "CC BY-SA 4.0",
        "citation": "Z. Yang et al., HotpotQA: A Dataset for Diverse, Explainable Multi-hop Question Answering, EMNLP 2018",
        "selection": f"questions with ten paragraphs, sorted by id, random.Random({seed}).sample(n={n})",
        "questions": qs}, indent=1) + "\n")
    print(f"wrote {len(qs)} questions; types {dict(Counter(q['type'] for q in qs))}")
    meta_path = SAMPLE.with_name(SAMPLE.stem + ".ids.json")
    if meta_path.exists() and (n, seed) == (100, 42):
        import hashlib
        meta = json.loads(meta_path.read_text())
        if [q["id"] for q in qs] != meta["ids"]:
            raise SystemExit("REFUSING: the sample drawn differs from the recorded question ids.")
        same = hashlib.sha256(SAMPLE.read_bytes()).hexdigest() == meta["sample_sha256"]
        print("question ids match the recorded sample; file checksum " + ("matches" if same else "differs (formatting)"))


def summarize(records: list[dict]) -> dict:
    out: dict = {"evidence_class": "live", "benchmark": "HotpotQA dev, distractor setting", "groups": {}}
    for k in sorted({(r["variant"], r["model"]) for r in records}):
        rs = [r for r in records if (r["variant"], r["model"]) == k]
        ok = [r for r in rs if r["status"] == "ok"]
        mean = lambda f: round(sum(float(r[f]) for r in ok) / len(ok), 4) if ok else None
        out["groups"]["|".join(k)] = {
            "n": len(rs), "n_completed": len(ok), "em": mean("em"), "f1": mean("f1"),
            "gold_anywhere": mean("gold_anywhere"), "parsed": mean("parsed"),
            "support_recall": mean("support_recall"), "cites_only_gold": mean("cites_only_gold"),
            "signature_ok": sum(bool(r["signature_ok"]) for r in ok),
            "mean_tokens": mean("tokens"), "mean_invocations": mean("invocations")}
    return out


def _boot(vals, seed: int = 42, B: int = 10000) -> list[float]:
    """Percentile 95% interval of the mean, questions resampled (within one run)."""
    import numpy as np
    x = np.asarray(vals, dtype=float)
    m = x[np.random.default_rng(seed).integers(0, len(x), size=(B, len(x)))].mean(axis=1)
    return [round(float(np.quantile(m, 0.025)), 6), round(float(np.quantile(m, 0.975)), 6)]


def analyze(prefix: str) -> dict:
    """Means with bootstrap intervals, and differences from the Pipeline paired by question."""
    recs = [json.loads(line) for line in (RESULTS / f"{prefix}_records.jsonl").read_text().splitlines()]
    short = lambda m: "lite" if "lite" in m else "micro"
    by: dict = {}
    for r in recs:
        by.setdefault((r["variant"], short(r["model"])), {})[r["task_id"]] = r
    ids = sorted({r["task_id"] for r in recs})
    mean = lambda xs: round(sum(xs) / len(xs), 6)
    out: dict = {"evidence_class": "live", "benchmark": "HotpotQA dev, distractor setting", "n_questions": len(ids),
                 "n_records": len(recs), "n_completed": sum(r["status"] == "ok" for r in recs),
                 "signature_ok": sum(bool(r.get("signature_ok")) for r in recs),
                 "types": dict(Counter(by[next(iter(by))][i]["type"] for i in ids)),
                 "interval": "95% percentile bootstrap over questions, seed 42, 10,000 resamples; within one run",
                 "design": {"max_output_tokens_per_call": 160, "temperature": 0.0, "handoff_chars": 400,
                            "region": "us-east-1; the Bridge's call in us-west-2",
                            "supervisor_final_call": "all ten paragraphs plus the three extractors' notes",
                            "three_stage_structures": "every stage reads all ten paragraphs"},
                 "cells": {}, "minus_pipeline": {}}
    for (v, m), d in sorted(by.items()):
        cell = {"invocations": int(d[ids[0]]["invocations"]), "mean_tokens": mean([d[i]["tokens"] for i in ids])}
        for f in ("em", "f1", "gold_anywhere", "support_recall", "parsed"):
            x = [float(d[i][f]) for i in ids]
            cell[f] = mean(x)
            cell[f + "_ci95"] = _boot(x)
        out["cells"][f"{v}|{m}"] = cell
        if v != "P2":
            base = by[("P2", m)]
            out["minus_pipeline"][f"{v}|{m}"] = {}
            for f in ("f1", "gold_anywhere", "em"):
                x = [float(d[i][f]) - float(base[i][f]) for i in ids]
                out["minus_pipeline"][f"{v}|{m}"][f] = {"mean": mean(x), "ci95": _boot(x)}
    meta_path = SAMPLE.with_name(SAMPLE.stem + ".ids.json")
    if meta_path.exists():                                      # was the Supervisor's deficit caused by its fan-out?
        grp = dict(zip(*(json.loads(meta_path.read_text())[k] for k in ("ids", "gold_paragraph_groups"))))
        out["supervisor_deficit_f1_by_gold_paragraph_groups"] = {
            m: {str(g): {"n": sum(grp[i] == g for i in ids),
                         "pipeline_minus_supervisor": mean([by[("P2", m)][i]["f1"] - by[("P1", m)][i]["f1"]
                                                            for i in ids if grp[i] == g])} for g in (1, 2)}
            for m in ("micro", "lite")}
    (RESULTS / f"{prefix}_analysis.json").write_text(json.dumps(out, indent=2) + "\n")
    return out


def run(a) -> int:
    from anchor.factorial.quality import PatientConverse
    out = RESULTS / f"{a.prefix}_records.jsonl"
    if out.exists():
        raise SystemExit(f"REFUSING: {out} exists; use a different --prefix.")
    RESULTS.mkdir(parents=True, exist_ok=True)
    items = load(a.n)

    class Echo:                                                 # offline stand-in
        def invoke(self, model_id, system, user, region=None):
            t = next(t for t, _ in items if f"TASK: {t.task_id}\n" in user)
            return H.ModelReply(f"ANSWER: {t.gold_answer} || SOURCES: {t.gold_source}", 100, 10)
    model = Echo() if a.fake else PatientConverse(a.region)
    records: list[dict] = []
    for m in [x for x in a.models.split(",") if x]:
        env = H.Env(model=model, model_id=m, region=a.region, remote_region=a.remote_region)
        for v in [x for x in a.variants.split(",") if x]:
            def one(item, v=v, env=env, m=m):
                task, gold = item
                rec = {"variant": v, "model": m, "task_id": task.task_id, "type": task.kind}
                try:
                    o = RUN[v](H._Req(env, task))
                    rec.update(status="ok", invocations=o.invocations, tokens=o.tokens_in + o.tokens_out,
                               signature_ok=H.signature_ok(v, o), **grade(task, gold, o.text))
                except Exception as exc:  # noqa: BLE001 - every failure is recorded
                    code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
                    rec.update(status=f"error:{type(exc).__name__}" + (f":{code}" if code else ""))
                return rec
            with ThreadPoolExecutor(max_workers=a.workers) as pool:
                recs = list(pool.map(one, items))
            records += recs
            with out.open("a") as fh:
                fh.write("".join(json.dumps(r) + "\n" for r in recs))
            print(f"hotpot {v} {m}: {sum(r['status'] == 'ok' for r in recs)}/{len(recs)} ok", flush=True)
    summary = summarize(records)
    summary.update({"n_questions": len(items), "fake_model": a.fake})
    (RESULTS / f"{a.prefix}_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: (v["em"], v["f1"], v["gold_anywhere"]) for k, v in summary["groups"].items()}))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--src", required=True)
    p.add_argument("--n", type=int, default=100)
    p.add_argument("--seed", type=int, default=42)
    r = sub.add_parser("run")
    r.add_argument("--models", default=DEFAULT_MODELS)
    r.add_argument("--variants", default=",".join(VARIANTS))
    r.add_argument("--n", type=int, default=None)
    r.add_argument("--workers", type=int, default=3)
    r.add_argument("--region", default="us-east-1")
    r.add_argument("--remote-region", default="us-west-2")
    r.add_argument("--prefix", default="hotpot")
    r.add_argument("--fake", action="store_true")
    z = sub.add_parser("analyze")
    z.add_argument("--prefix", default="hotpot1")
    a = ap.parse_args(argv)
    if a.cmd == "prepare":
        prepare(a.src, a.n, a.seed)
        return 0
    if a.cmd == "analyze":
        out = analyze(a.prefix)
        print(json.dumps({k: (v["em"], v["f1"], v["gold_anywhere"]) for k, v in out["cells"].items()}))
        return 0
    return run(a)


if __name__ == "__main__":
    raise SystemExit(main())
