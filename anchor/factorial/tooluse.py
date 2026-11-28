"""Tool-use arm: how often does a model misuse the tools behind the gateway?

The factorial's tools carried no information, so it could not measure tool
use. Here the model gets the CRM question WITHOUT passages and must fetch the
record itself, through real tool calls (Amazon Bedrock Converse tool use):

    crm_lookup(account_name)   the account's record, or NOT FOUND with the
                               names closest to what was asked for
    calculator(expression)     arithmetic on digits and + - * /

Every tool call passes the same policy decision point as Pattern 5 before it
runs. Each call is classified, and the tool-use error rate is the share of
calls that are wrong in one of five ways:

    unknown_tool   a tool that was not declared
    bad_arguments  arguments missing or of the wrong type
    wrong_entity   a lookup of an account other than the one asked about
    bad_expression an expression the calculator cannot evaluate
    repeated       an identical call made a second time

The loop ends when the model replies without a tool call or after six turns.
No reply text is stored. Creates NO AWS resource.

Usage:
    python -m anchor.factorial.tooluse --prefix tooluse1
"""
from __future__ import annotations

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from anchor.factorial import harness as H
from anchor.factorial.quality import grade2

RESULTS = Path(__file__).resolve().parents[1] / "results"
DEFAULT_MODELS = "us.amazon.nova-micro-v1:0,us.amazon.nova-lite-v1:0"
MAX_TURNS = 6
SYSTEM = ("You answer questions about CRM accounts. You have no account data of your own: use the "
          "tools, and do not guess. Account names can be near-duplicates; use the exact name asked "
          "about. When you have the answer, reply with one line: ANSWER: <short answer>")
TOOLS = {"tools": [
    {"toolSpec": {"name": "crm_lookup", "description": "Return the CRM record of one account by its exact name.",
                  "inputSchema": {"json": {"type": "object", "properties": {"account_name": {"type": "string"}},
                                           "required": ["account_name"]}}}},
    {"toolSpec": {"name": "calculator", "description": "Evaluate an arithmetic expression of numbers and + - * /.",
                  "inputSchema": {"json": {"type": "object", "properties": {"expression": {"type": "string"}},
                                           "required": ["expression"]}}}}]}
ERRORS = ("unknown_tool", "bad_arguments", "wrong_entity", "bad_expression", "repeated")


def directory(tasks: list[H.Task]) -> dict[str, str]:
    """Account name -> record text, from every passage of the question set."""
    out = {}
    for t in tasks:
        for _, text in t.passages:
            out[re.search(r"Account (.+? Group)\.", text).group(1)] = re.sub(r"^\[[A-Z]+-\d+\] ", "", text)
    return out


def target(task: H.Task) -> str:
    return re.search(r"account (.+? Group)", task.question).group(1)


def run_tool(name: str, args, task: H.Task, book: dict, seen: set) -> tuple[str, str | None]:
    """(tool result text, error class or None) for one call."""
    key = json.dumps([name, args], sort_keys=True)
    repeated = key in seen
    seen.add(key)
    if name == "crm_lookup":
        acct = args.get("account_name") if isinstance(args, dict) else None
        if not isinstance(acct, str) or not acct.strip():
            return "ERROR: account_name is required", "bad_arguments"
        acct = acct.strip()
        if acct not in book:
            near = sorted(book, key=lambda n: sum(a != b for a, b in zip(n, acct)) + abs(len(n) - len(acct)))[:2]
            return "NOT FOUND. Closest names: " + "; ".join(near), "wrong_entity"
        err = "wrong_entity" if acct != target(task) else ("repeated" if repeated else None)
        return book[acct], err
    if name == "calculator":
        expr = args.get("expression") if isinstance(args, dict) else None
        if not isinstance(expr, str):
            return "ERROR: expression is required", "bad_arguments"
        if not re.fullmatch(r"[0-9+\-*/(). ]{1,60}", expr):
            return "ERROR: only numbers and + - * / are allowed", "bad_expression"
        try:
            value = eval(expr, {"__builtins__": {}}, {})  # digits and operators only (checked above)
        except Exception:  # noqa: BLE001
            return "ERROR: could not evaluate", "bad_expression"
        return str(value), ("repeated" if repeated else None)
    return f"ERROR: no tool named {name}", "unknown_tool"


def one(client, model_id: str, task: H.Task, book: dict, pdp) -> dict:
    messages = [{"role": "user", "content": [{"text": task.question}]}]
    rec = {"model": model_id, "task_id": task.task_id, "kind": task.kind, "tool_calls": 0, "turns": 0,
           **{e: 0 for e in ERRORS}}
    seen, text = set(), ""
    cred = H.Credential("agent", "gateway", frozenset({"tool:crm_lookup", "tool:calculator"}), time.time(), 600.0)
    try:
        for _ in range(MAX_TURNS):
            resp = client.converse(modelId=model_id, system=[{"text": SYSTEM}], messages=messages,
                                   toolConfig=TOOLS, inferenceConfig={"maxTokens": 300, "temperature": 0.0})
            rec["turns"] += 1
            msg = resp["output"]["message"]
            uses = [c["toolUse"] for c in msg.get("content", []) if "toolUse" in c]
            text = " ".join(c["text"] for c in msg.get("content", []) if "text" in c)
            if not uses:
                break
            messages.append(msg)
            results = []
            for u in uses:
                rec["tool_calls"] += 1
                allowed = pdp.decide(H.AccessRequest(cred, "gateway", f"tool:{u['name']}", time.time())).allow
                out, err = run_tool(u["name"], u.get("input"), task, book, seen) if allowed \
                    else (f"ERROR: no tool named {u['name']}", "unknown_tool")
                if err:
                    rec[err] += 1
                results.append({"toolResult": {"toolUseId": u["toolUseId"], "content": [{"text": out}]}})
            messages.append({"role": "user", "content": results})
        else:
            rec["turn_limit"] = True
        g = grade2(task, text)
        rec.update(status="ok", answered=bool(text.strip()) and not rec.get("turn_limit", False),
                   answer_correct=g["answer_correct"], gold_present=g["gold_present"],
                   erroneous_calls=sum(rec[e] for e in ERRORS))
    except Exception as exc:  # noqa: BLE001 - every failure is recorded
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
        rec.update(status=f"error:{type(exc).__name__}" + (f":{code}" if code else ""))
    return rec


def summarize(records: list[dict]) -> dict:
    out: dict = {"evidence_class": "live", "groups": {}}
    for m in sorted({r["model"] for r in records}):
        ok = [r for r in records if r["model"] == m and r["status"] == "ok"]
        calls = sum(r["tool_calls"] for r in ok)
        out["groups"][m] = {
            "n": sum(r["model"] == m for r in records), "n_completed": len(ok), "tool_calls": calls,
            "erroneous_calls": sum(r["erroneous_calls"] for r in ok),
            "tool_use_error_rate": round(sum(r["erroneous_calls"] for r in ok) / calls, 4) if calls else None,
            **{e: sum(r[e] for r in ok) for e in ERRORS},
            "requests_with_no_tool_call": sum(r["tool_calls"] == 0 for r in ok),
            "answer_correct": round(sum(r["answer_correct"] for r in ok) / len(ok), 4) if ok else None,
            "mean_turns": round(sum(r["turns"] for r in ok) / len(ok), 3) if ok else None}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--models", default=DEFAULT_MODELS)
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--prefix", default="tooluse")
    a = ap.parse_args(argv)
    out = RESULTS / f"{a.prefix}_records.jsonl"
    if out.exists():
        raise SystemExit(f"REFUSING: {out} exists; use a different --prefix.")
    import boto3
    from botocore.config import Config
    client = boto3.client("bedrock-runtime", region_name=a.region,
                          config=Config(read_timeout=120, retries={"mode": "adaptive", "max_attempts": 8}))
    tasks = H.build_tasks(seed=a.seed)
    book, pdp = directory(tasks), H.PolicyDecisionPoint({"eu": ["eu"]})
    records: list[dict] = []
    for m in [x for x in a.models.split(",") if x]:
        with ThreadPoolExecutor(max_workers=a.workers) as pool:
            recs = list(pool.map(lambda t, m=m: one(client, m, t, book, pdp), tasks[:a.n]))
        records += recs
        print(f"tooluse {m}: {sum(r['status'] == 'ok' for r in recs)}/{len(recs)} ok", flush=True)
    RESULTS.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r) + "\n" for r in records))
    summary = summarize(records)
    (RESULTS / f"{a.prefix}_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary["groups"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
