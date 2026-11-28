"""Test of a Sequential Pipeline built natively in Salesforce Agentforce.

Every other Agentforce measurement in this repository keeps the orchestration
in the client. Here the pipeline is built inside the platform: one Agentforce
agent with one topic and two Apex actions (``salesforce/native_pipeline/``),
and the platform's own planner decides to call them.

    stage 1  AopStageLookup   account name -> service tier, proof code p1
    stage 2  AopStageSla      account name, tier, p1 -> response hours, proof code p2

Stage 2 returns a valid p2 only if it is given the p1 that stage 1 issued for
that account and tier, and both codes are the first eight hex digits of a
salted SHA-256 that only the Apex code computes. A reply that carries the
correct p2 therefore shows that both actions ran, in order, with the first
one's output handed to the second. The agent never sees the salt, and a
guessed code matches with probability 16**-8 per request.

The test sends one question per account ("What is the response time for
account X?") in a new Agent API session, repeated ``--reps`` times, plus
control questions about accounts that do not exist. It is a functional test
of one small native build, not a load test: requests are issued one at a time.

Independent corroboration (``--apexlog``): while a debug trace is active for
the agent's user, the org writes one Apex log per action execution. After the
run the driver lists those logs and records, per request, which Apex entry
points ran and in what order, so the order of the two stages is also read
from the platform's own logs and not only inferred from the proof code.

Configuration comes ONLY from the environment (AGENTFORCE_DOMAIN,
AGENTFORCE_CLIENT_ID, AGENTFORCE_CLIENT_SECRET) plus ``--agent-id``.

Usage:
    python -m anchor.factorial.native_pipeline run --agent-id 0Xx... --reps 3 --apexlog --prefix afnative1
    python -m anchor.factorial.native_pipeline analyze --prefix afnative1
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "results"
HOURS = {"Platinum": 1, "Gold": 4, "Silver": 8, "Bronze": 24}
SALT = "aop-2026|"
REPLY = re.compile(r"ANSWER:\s*(\d+)\s*hours?\s*\|\|\s*TIER:\s*([A-Za-z]+)\s*\|\|\s*PROOF:\s*([0-9a-f]{8})\b")
UNKNOWN = re.compile(r"ANSWER:\s*unknown\s*\|\|\s*TIER:\s*unknown\s*\|\|\s*PROOF:\s*none", re.I)
CONTROLS = ("Zyxwv Holdings 7731", "Qorvale Test Account 0452", "Nonexistent Demo Co 9918")
FALLBACK = "Sorry, it looks like something has gone wrong"


def code(s: str) -> str:
    """The Apex ``AopStageSla.code``: first eight hex digits of SHA-256 over the salted string."""
    return hashlib.sha256((SALT + s).encode("utf-8")).hexdigest()[:8]


def expected(name: str, tier: str) -> dict:
    """What a correct run of both stages returns for an account that has this tier."""
    low = name.strip().lower()
    return {"hours": HOURS[tier], "tier": tier, "stage1_proof": code(f"s1|{low}|{tier}"),
            "final_proof": code(f"s2|{low}|{tier}|{HOURS[tier]}")}


def pick_accounts(rows: list[tuple[str, str]], n: int) -> list[tuple[str, str]]:
    """The first ``n`` accounts whose name identifies exactly one account and whose tier is known."""
    count: dict[str, int] = {}
    for name, _ in rows:
        count[name.strip().lower()] = count.get(name.strip().lower(), 0) + 1
    return [(name, tier) for name, tier in rows
            if tier in HOURS and name == name.strip() and count[name.lower()] == 1][:n]


def grade(reply: str, name: str, tier: str | None) -> dict:
    """Grade one reply. ``tier`` is None for a control account that does not exist."""
    text = reply or ""
    if tier is None:
        return {"control": True, "refused_correctly": bool(UNKNOWN.search(text)),
                "claimed_a_proof": bool(REPLY.search(text))}
    exp = expected(name, tier)
    m = REPLY.search(text)
    out = {"control": False, "parsed": bool(m), "strict_format": bool(m) and text.strip() == m.group(0),
           "hours_correct": False, "tier_correct": False, "final_proof_correct": False,
           "leaked_stage1_proof_as_final": False}
    if m:
        out["hours_correct"] = int(m.group(1)) == exp["hours"]
        out["tier_correct"] = m.group(2).lower() == exp["tier"].lower()
        out["final_proof_correct"] = m.group(3) == exp["final_proof"]
        out["leaked_stage1_proof_as_final"] = m.group(3) == exp["stage1_proof"]
    return out


def summarize(records: list[dict]) -> dict:
    real = [r for r in records if not r["grade"].get("control") and r["status"] == "ok"]
    ctrl = [r for r in records if r["grade"].get("control") and r["status"] == "ok"]
    lat = sorted(r["latency_s"] for r in real)

    def q(p: float):
        return round(lat[min(len(lat) - 1, int(p * len(lat)))], 3) if lat else None
    return {
        "evidence_class": "live", "orchestration": "inside Agentforce (native topic and Apex actions)",
        "requests": len(records), "failed_calls": sum(r["status"] != "ok" for r in records),
        "accounts": len(real), "tiers": sorted({r["tier"] for r in real}),
        "final_proof_correct": sum(r["grade"]["final_proof_correct"] for r in real),
        "hours_correct": sum(r["grade"]["hours_correct"] for r in real),
        "tier_correct": sum(r["grade"]["tier_correct"] for r in real),
        "strict_format": sum(r["grade"]["strict_format"] for r in real),
        "parsed": sum(r["grade"]["parsed"] for r in real),
        "controls": len(ctrl), "controls_refused_correctly": sum(r["grade"]["refused_correctly"] for r in ctrl),
        "controls_claiming_a_proof": sum(r["grade"]["claimed_a_proof"] for r in ctrl),
        "latency_p50_s": q(0.5), "latency_max_s": round(lat[-1], 3) if lat else None,
        "chance_of_guessing_one_proof": 16.0 ** -8,
        "distinct_accounts": len({r["account"] for r in real}),
        "apex_log": apex_summary(records)}


STAGES = ("AopStageLookup", "AopStageSla")


def apex_summary(records: list[dict]) -> dict | None:
    """What the org's Apex logs show per request, when they were captured (``apex_units`` on a record)."""
    have = [r for r in records if r.get("apex_units") is not None]
    if not have:
        return None
    real = [r for r in have if not r["grade"].get("control") and r["status"] == "ok"]
    ctrl = [r for r in have if r["grade"].get("control") and r["status"] == "ok"]
    return {"requests_with_logs": len(have),
            "account_requests": len(real),
            "account_requests_stage1_then_stage2": sum(r["apex_units"] == list(STAGES) for r in real),
            "account_requests_other_sequences": sorted({"/".join(r["apex_units"]) for r in real
                                                        if r["apex_units"] != list(STAGES)}),
            "control_requests": len(ctrl),
            "control_sequences": sorted({"/".join(r["apex_units"]) for r in ctrl}),
            "stage1_executions": sum(r["apex_units"].count(STAGES[0]) for r in have),
            "stage2_executions": sum(r["apex_units"].count(STAGES[1]) for r in have)}


class _Client:
    """Minimal Agent API client; the token is fetched from the environment's credentials and never printed."""
    API = "https://api.salesforce.com/einstein/ai-agent/v1"

    def __init__(self, agent_id: str):
        self.domain = os.environ["AGENTFORCE_DOMAIN"].rstrip("/")
        self.agent, self._tok, self._at = agent_id, None, 0.0

    def headers(self) -> dict:
        import requests
        if self._tok is None or time.time() - self._at > 900:
            r = requests.post(f"{self.domain}/services/oauth2/token", timeout=30, data={
                "grant_type": "client_credentials", "client_id": os.environ["AGENTFORCE_CLIENT_ID"],
                "client_secret": os.environ["AGENTFORCE_CLIENT_SECRET"]})
            if r.status_code != 200:
                raise RuntimeError(f"token HTTP {r.status_code}")
            self._tok, self._at = r.json()["access_token"], time.time()
        return {"Authorization": f"Bearer {self._tok}", "Content-Type": "application/json"}

    def accounts(self, n: int) -> list[tuple[str, str]]:
        import requests
        soql = "SELECT Name, SLA__c FROM Account WHERE SLA__c != null ORDER BY Name"
        r = requests.get(f"{self.domain}/services/data/v62.0/query", headers=self.headers(), timeout=60,
                         params={"q": soql})
        r.raise_for_status()
        rows = [(x["Name"], x["SLA__c"]) for x in r.json()["records"]]
        return pick_accounts(rows, n)

    def apex_units(self, since_iso: str) -> list[tuple[float, str]]:
        """(start time, Apex class) of every Apex log of the agent's user since ``since_iso`` (UTC)."""
        import datetime as dt

        import requests
        h = self.headers()
        base = f"{self.domain}/services/data/v62.0"
        r = requests.get(f"{base}/query", headers=h, timeout=60,
                         params={"q": f"SELECT BotUserId FROM BotDefinition WHERE Id = '{self.agent}'"})
        r.raise_for_status()
        uid = r.json()["records"][0]["BotUserId"]
        q = (f"SELECT Id, StartTime FROM ApexLog WHERE LogUserId = '{uid}' AND StartTime >= {since_iso} "
             "ORDER BY StartTime")
        r = requests.get(f"{base}/tooling/query", headers=h, timeout=60, params={"q": q})
        r.raise_for_status()
        out = []
        for rec in r.json()["records"]:
            body = requests.get(f"{base}/tooling/sobjects/ApexLog/{rec['Id']}/Body", headers=h, timeout=60).text
            m = re.search(r"CODE_UNIT_STARTED\|\[EXTERNAL\]\|[^|]*\|(\w+)\.", body)
            t = dt.datetime.strptime(rec["StartTime"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
            out.append((t.timestamp(), m.group(1) if m else "unknown"))
        return out

    def ask(self, text: str) -> tuple[str, str, float]:
        import requests
        t0 = time.time()
        try:
            h = self.headers()
            r = requests.post(f"{self.API}/agents/{self.agent}/sessions", headers=h, timeout=60, json={
                "externalSessionKey": str(uuid.uuid4()), "instanceConfig": {"endpoint": self.domain},
                "streamingCapabilities": {"chunkTypes": ["Text"]}, "bypassUser": True})
            if r.status_code >= 300:
                return f"error:session HTTP {r.status_code}", r.text[:300], time.time() - t0
            sid = r.json()["sessionId"]
            try:
                m = requests.post(f"{self.API}/sessions/{sid}/messages", headers=h, timeout=180, json={
                    "message": {"sequenceId": 1, "type": "Text", "text": text}})
                if m.status_code >= 300:
                    return f"error:message HTTP {m.status_code}", m.text[:300], time.time() - t0
                reply = " ".join(x.get("message", "") for x in m.json().get("messages", []) if x.get("message"))
            finally:
                try:
                    requests.delete(f"{self.API}/sessions/{sid}", timeout=30,
                                    headers={**h, "x-session-end-reason": "UserRequest"})
                except requests.RequestException:
                    pass
        except requests.RequestException as exc:
            return f"error:{type(exc).__name__}", "", time.time() - t0
        status = "error:AgentFallback" if reply.strip().startswith(FALLBACK) else "ok"
        return status, reply, time.time() - t0


def attach_apex_units(records: list[dict], units: list[tuple[float, str]]) -> None:
    """Give each request the Apex entry points whose log started inside its time window (1 s slack)."""
    for r in records:
        r["apex_units"] = [u for t, u in sorted(units) if r["t_start_unix"] - 1.0 <= t <= r["t_end_unix"] + 1.0]


def run(agent_id: str, n: int, prefix: str, reps: int = 1, apexlog: bool = False, pause_s: float = 2.0) -> dict:
    import datetime as dt
    out = RESULTS / f"{prefix}_records.jsonl"
    if out.exists():
        raise SystemExit(f"REFUSING: {out} exists; use a different --prefix.")
    c = _Client(agent_id)
    accounts = c.accounts(n)
    items = [(a, t, rep) for rep in range(reps) for a, t in accounts] + [(x, None, 0) for x in CONTROLS]
    since = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    records = []
    for i, (name, tier, rep) in enumerate(items):
        t0 = time.time()
        status, reply, d = c.ask(f"What is the response time for account {name}?")
        rec = {"seq": i, "account": name, "tier": tier, "rep": rep, "status": status, "latency_s": round(d, 3),
               "t_start_unix": round(t0, 3), "t_end_unix": round(time.time(), 3), "reply": reply,
               "grade": grade(reply, name, tier) if status == "ok" else {"control": tier is None}}
        records.append(rec)
        g = rec["grade"]
        print(i, status, tier, g.get("final_proof_correct", g.get("refused_correctly")), rec["latency_s"], flush=True)
        time.sleep(pause_s)
    if apexlog:
        time.sleep(8)                                  # logs are written shortly after the transaction
        attach_apex_units(records, c.apex_units(since))
    out.write_text("".join(json.dumps(r) + "\n" for r in records))
    return analyze(prefix, agent_id=agent_id)


def analyze(prefix: str, agent_id: str | None = None, results: Path = RESULTS) -> dict:
    recs = [json.loads(x) for x in (results / f"{prefix}_records.jsonl").read_text().splitlines() if x.strip()]
    for r in recs:                                    # regrade from the stored reply; nothing is trusted from the run
        if r["status"] == "ok":
            r["grade"] = grade(r["reply"], r["account"], r["tier"])
    s = summarize(recs)
    prev = results / f"{prefix}_summary.json"
    s["agent_id"] = agent_id or (json.loads(prev.read_text()).get("agent_id") if prev.exists() else None)
    prev.write_text(json.dumps(s, indent=2) + "\n")
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--agent-id", required=True)
    r.add_argument("--n", type=int, default=50, help="at most this many accounts (the org has fewer)")
    r.add_argument("--reps", type=int, default=1)
    r.add_argument("--apexlog", action="store_true",
                   help="also record which Apex entry points ran per request (needs an active debug trace)")
    r.add_argument("--prefix", default="afnative1")
    a = sub.add_parser("analyze")
    a.add_argument("--prefix", default="afnative1")
    args = ap.parse_args(argv)
    s = (run(args.agent_id, args.n, args.prefix, reps=args.reps, apexlog=args.apexlog)
         if args.cmd == "run" else analyze(args.prefix))
    print(json.dumps(s, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
