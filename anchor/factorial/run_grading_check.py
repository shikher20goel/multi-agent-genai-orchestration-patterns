"""Grading check for the live factorial: is a low score a wrong answer or a
reply that does not follow the required one-line format?

The factorial grades strictly: a reply counts as correct only if it matches
``ANSWER: .. || SOURCE: .. || CONFIDENCE: ..`` and the answer field holds the
gold value. Its records keep no reply text, so they cannot tell a wrong
answer from an unparseable one. This run repeats each pattern's call
sequence once per question, sequentially paced, and records for every reply
both the strict grade and three format-independent facts:

    parsed            the reply matches the required format
    gold_anywhere     the gold answer occurs as a token anywhere in the reply
                      (an UPPER bound on correctness: a reply that lists
                      several accounts' values also satisfies it)
    distractor_cited  a passage id other than the gold one occurs in the reply

Strict success is therefore a lower bound and ``gold_anywhere`` an upper
bound on answer correctness. No reply text is stored.

Creates, changes and deletes NO AWS resource; it only calls Converse.

Usage:
    python -m anchor.factorial.run_grading_check --prefix grading1
"""
from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from anchor.factorial import harness as H

RESULTS = Path(__file__).resolve().parents[1] / "results"
DEFAULT_MODELS = "us.amazon.nova-micro-v1:0,us.amazon.nova-lite-v1:0"
VARIANTS = ("P1", "P2", "P3e", "P4", "P5", "P6", "P7")   # P3f issues the same calls as P3e


def facts(task: H.Task, text: str) -> dict:
    correct, grounded, conf = H.grade(task, text)
    norm = re.sub(r"(?<=\d),(?=\d)", "", (text or "").lower())
    tokens = re.findall(r"[a-z0-9]+", norm)
    ids = {m.upper() for m in re.findall(r"[A-Za-z]+-\d+", text or "")}
    others = {pid for pid, _ in task.passages if pid != task.gold_source}
    return {"strict_correct": correct, "strict_grounded": grounded,
            "parsed": bool(H._FINAL.search(text or "")),
            "confidence": conf,
            "gold_anywhere": task.gold_answer.lower() in tokens,
            "gold_source_anywhere": task.gold_source in ids,
            "distractor_cited": bool(ids & others),
            "has_separator": "||" in (text or ""),
            "n_lines": len([l for l in (text or "").splitlines() if l.strip()]),
            "n_chars": len(text or "")}


def summarize(records: list[dict]) -> dict:
    out: dict = {"evidence_class": "live", "by_variant_model": {}}
    rate = lambda xs: round(sum(xs) / len(xs), 4) if xs else None
    for key in sorted({(r["variant"], r["model"]) for r in records}):
        rs = [r for r in records if (r["variant"], r["model"]) == key]
        ok = [r for r in rs if r["status"] == "ok"]
        unparsed = [r for r in ok if not r["parsed"]]
        out["by_variant_model"]["|".join(key)] = {
            "n": len(rs), "n_ok": len(ok),
            "strict_success": rate([r["strict_correct"] for r in ok]),
            "parsed": rate([r["parsed"] for r in ok]),
            "gold_anywhere": rate([r["gold_anywhere"] for r in ok]),
            "distractor_cited": rate([r["distractor_cited"] for r in ok]),
            "unparsed_with_gold": sum(r["gold_anywhere"] for r in unparsed),
            "unparsed": len(unparsed),
            "parsed_but_wrong": sum(r["parsed"] and not r["strict_correct"] for r in ok),
            "low_confidence": sum(r["confidence"] is not None
                                  and r["confidence"] < H.CONFIDENCE_THRESHOLD for r in ok),
            "median_lines": sorted(r["n_lines"] for r in ok)[len(ok) // 2] if ok else None}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--models", default=DEFAULT_MODELS)
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--remote-region", default="us-west-2")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--prefix", default="grading")
    ap.add_argument("--fake", action="store_true")
    a = ap.parse_args(argv)
    out = RESULTS / f"{a.prefix}_records.jsonl"
    if out.exists():
        raise SystemExit(f"REFUSING: {out} exists; use a different --prefix.")
    RESULTS.mkdir(parents=True, exist_ok=True)
    tasks = H.build_tasks(seed=a.seed)[:a.n]
    model = H.FakeModel(tasks) if a.fake else H.LiveConverse(a.region)
    records: list[dict] = []
    for m in [x for x in a.models.split(",") if x]:
        env = H.Env(model=model, model_id=m, region=a.region, remote_region=a.remote_region)
        for v in [x for x in a.variants.split(",") if x]:
            with ThreadPoolExecutor(max_workers=a.workers) as pool:
                futs = [(t, H.submit(v, pool, env, t)) for t in tasks]
                recs = []
                for t, f in futs:
                    rec = {"variant": v, "model": m, "task_id": t.task_id, "kind": t.kind}
                    try:
                        o = f.result()
                        rec.update(status="ok", **facts(t, o.text))
                    except Exception as exc:  # noqa: BLE001 - every failure is recorded
                        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
                        rec.update(status=f"error:{type(exc).__name__}" + (f":{code}" if code else ""))
                    recs.append(rec)
            records += recs
            with out.open("a") as fh:
                fh.write("".join(json.dumps(r) + "\n" for r in recs))
            print(f"{v} {m}: {sum(r['status'] == 'ok' for r in recs)}/{len(recs)} ok", flush=True)
    summary = summarize(records)
    summary.update({"n_questions": a.n, "models": a.models.split(","), "fake_model": a.fake})
    (RESULTS / f"{a.prefix}_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary["by_variant_model"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
