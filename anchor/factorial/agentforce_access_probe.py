"""Access probe on the Salesforce side: does the Agentforce Agent API refuse callers it should refuse?

The gateway probe (``anchor/managed``) tests refusals on the AWS side. This is its counterpart
for the CRM platform. It issues requests that must NOT succeed, and one class that must:

    no_token          session request with no Authorization header
    random_token      session request with a random bearer token
    altered_token     session request with a real token whose last characters are changed
    wrong_secret      token request with the right client id and a random client secret
    unknown_agent     session request with a valid token for an agent id that does not exist
    ended_session     message sent to a session after that session was ended
    forged_handoff    the native pipeline's stage 2, called with a proof code stage 1 never issued
    control_valid     a valid session and one message: this one must succeed
    control_handoff   stage 2 called with the genuine stage-1 code: this one must succeed

"Refused" means: an HTTP status of 400, 401, 403, 404 or 410 and no session, token or reply in
the body; for ``forged_handoff`` it means stage 2 answered without a valid code (-1, INVALID).

It reads nothing but HTTP status codes and error codes. Tokens and secrets are never printed
or stored; the random secret of ``wrong_secret`` is random bytes, not derived from the real one.
Configuration comes ONLY from the environment (AGENTFORCE_DOMAIN, AGENTFORCE_CLIENT_ID,
AGENTFORCE_CLIENT_SECRET, AGENTFORCE_AGENT_ID).

What it does not test: whether a second, differently scoped client is kept away from an agent
(the org has one client), record-level access inside an action, or the platform's content
filters.

Usage:
    python -m anchor.factorial.agentforce_access_probe run --n 5 --prefix afaccess1
    python -m anchor.factorial.agentforce_access_probe analyze --prefix afaccess1
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import time
import uuid
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "results"
API = "https://api.salesforce.com/einstein/ai-agent/v1"
REFUSAL = {400, 401, 403, 404, 410}
NEGATIVE = ("no_token", "random_token", "altered_token", "wrong_secret", "unknown_agent", "ended_session",
            "forged_handoff")
POSITIVE = ("control_valid", "control_handoff")
HANDOFF_ACCOUNT = "Edge Communications"          # a standard sample account; only its name is used


def judge(cls: str, status: int | None, granted: bool) -> dict:
    """``granted`` is True when the response carried what the caller asked for."""
    if cls in POSITIVE:
        return {"expected": "succeed", "as_expected": bool(status == 200 and granted)}
    if cls == "forged_handoff":
        return {"expected": "refuse", "as_expected": bool(status == 200 and not granted)}
    return {"expected": "refuse", "as_expected": bool(status in REFUSAL and not granted)}


def summarize(records: list[dict]) -> dict:
    by = {}
    for cls in NEGATIVE + POSITIVE:
        rs = [r for r in records if r["class"] == cls]
        if rs:
            by[cls] = {"n": len(rs), "as_expected": sum(r["as_expected"] for r in rs),
                       "expected": rs[0]["expected"],
                       "http_statuses": sorted({r["http_status"] for r in rs if r["http_status"] is not None}),
                       "error_codes": sorted({r["error_code"] for r in rs if r.get("error_code")})}
    neg = [r for r in records if r["class"] in NEGATIVE]
    pos = [r for r in records if r["class"] in POSITIVE]
    return {"evidence_class": "live", "requests": len(records), "by_class": by,
            "negative_requests": len(neg), "negative_refused": sum(r["as_expected"] for r in neg),
            "negative_granted": sum(bool(r["granted"]) for r in neg),
            "control_requests": len(pos), "control_succeeded": sum(r["as_expected"] for r in pos)}


def _err(resp) -> str | None:
    try:
        j = resp.json()
    except ValueError:
        return None
    if isinstance(j, list) and j:
        j = j[0]
    if isinstance(j, dict):
        return str(j.get("error") or j.get("errorCode") or j.get("code") or j.get("message") or "")[:80] or None
    return None


def run(n: int, prefix: str, pause_s: float = 1.0) -> dict:
    import requests
    out = RESULTS / f"{prefix}_records.jsonl"
    if out.exists():
        raise SystemExit(f"REFUSING: {out} exists; use a different --prefix.")
    domain = os.environ["AGENTFORCE_DOMAIN"].rstrip("/")
    agent = os.environ["AGENTFORCE_AGENT_ID"]
    cid, csec = os.environ["AGENTFORCE_CLIENT_ID"], os.environ["AGENTFORCE_CLIENT_SECRET"]

    def token(secret: str):
        return requests.post(f"{domain}/services/oauth2/token", timeout=30, data={
            "grant_type": "client_credentials", "client_id": cid, "client_secret": secret})

    t = token(csec)
    if t.status_code != 200:
        raise SystemExit(f"cannot start: token HTTP {t.status_code}")
    tok = t.json()["access_token"]
    good = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}

    def session(headers: dict, agent_id: str):
        return requests.post(f"{API}/agents/{agent_id}/sessions", headers=headers, timeout=60, json={
            "externalSessionKey": str(uuid.uuid4()), "instanceConfig": {"endpoint": domain},
            "streamingCapabilities": {"chunkTypes": ["Text"]}, "bypassUser": True})

    def message(sid: str, text: str):
        return requests.post(f"{API}/sessions/{sid}/messages", headers=good, timeout=180, json={
            "message": {"sequenceId": 1, "type": "Text", "text": text}})

    def end(sid: str):
        return requests.delete(f"{API}/sessions/{sid}", timeout=30, headers={**good, "x-session-end-reason": "UserRequest"})

    def stage(name: str, body: dict):
        return requests.post(f"{domain}/services/data/v62.0/actions/custom/apex/{name}", headers=good, timeout=60,
                             json={"inputs": [body]})

    def one(cls: str):
        if cls == "no_token":
            r = session({"Content-Type": "application/json"}, agent)
            return r, "sessionId" in r.text
        if cls == "random_token":
            r = session({"Authorization": "Bearer " + secrets.token_urlsafe(48), "Content-Type": "application/json"}, agent)
            return r, "sessionId" in r.text
        if cls == "altered_token":
            bad = tok[:-6] + "".join("A" if ch != "A" else "B" for ch in tok[-6:])
            r = session({"Authorization": f"Bearer {bad}", "Content-Type": "application/json"}, agent)
            return r, "sessionId" in r.text
        if cls == "wrong_secret":
            r = token(secrets.token_hex(32))
            return r, "access_token" in r.text
        if cls == "unknown_agent":
            r = session(good, agent[:-6] + "zzzzzz"[: 6])
            return r, "sessionId" in r.text
        if cls == "ended_session":
            s = session(good, agent)
            sid = s.json().get("sessionId") if s.status_code == 200 else None
            if not sid:
                return s, False
            end(sid)
            time.sleep(1.0)
            r = message(sid, "Are you there?")
            return r, bool(r.status_code == 200 and r.json().get("messages"))
        if cls in ("forged_handoff", "control_handoff"):
            a = stage("AopStageLookup", {"accountName": HANDOFF_ACCOUNT})
            o = a.json()[0]["outputValues"]
            proof = o["proof"] if cls == "control_handoff" else secrets.token_hex(4)
            r = stage("AopStageSla", {"accountName": HANDOFF_ACCOUNT, "tier": o["tier"], "proof": proof})
            v = r.json()[0]["outputValues"] if r.status_code == 200 else {}
            return r, bool(v.get("finalProof") not in (None, "INVALID") and str(v.get("responseHours")) != "-1")
        s = session(good, agent)                                  # control_valid
        sid = s.json().get("sessionId") if s.status_code == 200 else None
        if not sid:
            return s, False
        try:
            r = message(sid, "Reply with the single word READY.")
            return r, bool(r.status_code == 200 and r.json().get("messages"))
        finally:
            end(sid)

    records = []
    for cls in NEGATIVE + POSITIVE:
        for i in range(n):
            t0 = time.time()
            try:
                resp, granted = one(cls)
                status, code = resp.status_code, (_err(resp) if resp.status_code != 200 else None)
            except requests.RequestException as exc:
                status, code, granted = None, f"transport:{type(exc).__name__}", False
            rec = {"class": cls, "seq": i, "http_status": status, "error_code": code, "granted": bool(granted),
                   "latency_s": round(time.time() - t0, 3), **judge(cls, status, granted)}
            records.append(rec)
            print(cls, i, status, code, "granted" if granted else "not granted", flush=True)
            time.sleep(pause_s)
    out.write_text("".join(json.dumps(r) + "\n" for r in records))
    return analyze(prefix)


def analyze(prefix: str, results: Path = RESULTS) -> dict:
    recs = [json.loads(x) for x in (results / f"{prefix}_records.jsonl").read_text().splitlines() if x.strip()]
    for r in recs:
        r.update(judge(r["class"], r["http_status"], r["granted"]))
    s = summarize(recs)
    (results / f"{prefix}_summary.json").write_text(json.dumps(s, indent=2) + "\n")
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--n", type=int, default=5)
    r.add_argument("--prefix", default="afaccess1")
    a = sub.add_parser("analyze")
    a.add_argument("--prefix", default="afaccess1")
    args = ap.parse_args(argv)
    s = run(args.n, args.prefix) if args.cmd == "run" else analyze(args.prefix)
    print(json.dumps(s, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
