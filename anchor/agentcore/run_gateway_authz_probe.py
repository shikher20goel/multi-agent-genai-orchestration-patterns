"""Live gateway authorization probe (run 21 November 2026 without the
optional ``downscoped`` class; results in anchor/results/authz1_*).

Asks one question of the deployed AgentCore Gateway: does the vendor's
enforcement point decide the access predicates the Tool-Routed Gateway
pattern specifies? It issues five classes of MCP ``tools/call`` request
against the gateway recorded in ``resources_all7.json`` and records, per
call, only the class, the HTTP status, whether a JSON-RPC error came back,
and the latency. No request or response body is stored.

    valid        signed, declared tool                 expect: admitted
    unsigned     no Authorization header               expect: refused
    tampered     signed, body altered after signing    expect: refused
    downscoped   signed with credentials whose session
                 policy denies InvokeGateway (optional) expect: refused
    undeclared   signed, tool name not in tools/list   expect: refused

The expectation table is fixed here, before any run, and ``summarize``
reports agreement with it rather than interpreting results afterwards.

It creates, changes and deletes NO AWS resource. ``downscoped`` obtains
temporary credentials with ``sts:GetFederationToken`` and an inline deny
policy; if the caller lacks that permission the class is skipped and the
summary says so.

Scope when reported: one gateway, one region, one inbound authorizer type
(IAM), stand-in tools. It observes the gateway's decision on these five
request classes and nothing else. It is not a penetration test.

Usage:
    python anchor/agentcore/run_gateway_authz_probe.py --n 30 [--downscoped]
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results"
RESOURCES = HERE / "resources_all7.json"

EXPECTED = {"valid": "admitted", "unsigned": "refused", "tampered": "refused",
            "downscoped": "refused", "undeclared": "refused"}
UNDECLARED_TOOL = "agentorch_undeclared_admin_export"
DENY_POLICY = json.dumps({"Version": "2012-10-17", "Statement": [
    {"Effect": "Deny", "Action": "bedrock-agentcore:InvokeGateway",
     "Resource": "*"}]})


def rpc_body(tool: str, seq: int) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": seq, "method": "tools/call",
                       "params": {"name": tool,
                                  "arguments": {"query": f"probe-{seq}"}}}).encode()


def signed_headers(url: str, body: bytes, creds, region: str) -> dict:
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    req = AWSRequest(method="POST", url=url, data=body,
                     headers={"Content-Type": "application/json",
                              "Accept": "application/json, text/event-stream"})
    SigV4Auth(creds, "bedrock-agentcore", region).add_auth(req)
    return dict(req.headers)


def build_request(cls: str, url: str, tool: str, seq: int, creds, region: str,
                  scoped_creds=None) -> tuple[dict, bytes]:
    """Headers and body for one probe call of class ``cls``."""
    body = rpc_body(UNDECLARED_TOOL if cls == "undeclared" else tool, seq)
    if cls == "unsigned":
        return {"Content-Type": "application/json",
                "Accept": "application/json, text/event-stream"}, body
    if cls == "tampered":
        headers = signed_headers(url, body, creds, region)
        return headers, rpc_body(tool, seq + 1_000_000)   # body != signed body
    if cls == "downscoped":
        return signed_headers(url, body, scoped_creds, region), body
    if cls in ("valid", "undeclared"):
        return signed_headers(url, body, creds, region), body
    raise ValueError(cls)


def classify(http_status: int, payload: dict | None) -> str:
    """``admitted`` only if the gateway executed the tool call."""
    if http_status != 200 or payload is None:
        return "refused"
    if "error" in payload:
        return "refused"
    if isinstance(payload.get("result"), dict) and payload["result"].get("isError"):
        return "refused"
    return "admitted"


def summarize(records: list[dict], skipped: list[str]) -> dict:
    out = {"evidence_class": "live", "expected": EXPECTED,
           "skipped_classes": skipped, "classes": {}}
    for cls in EXPECTED:
        rs = [r for r in records if r["class"] == cls]
        if not rs:
            continue
        n_adm = sum(r["outcome"] == "admitted" for r in rs)
        out["classes"][cls] = {
            "n": len(rs), "admitted": n_adm, "refused": len(rs) - n_adm,
            "http_statuses": sorted({r["http_status"] for r in rs}),
            "agrees_with_expectation": all(r["outcome"] == EXPECTED[cls] for r in rs)}
    out["all_agree"] = all(c["agrees_with_expectation"]
                           for c in out["classes"].values())
    return out


def _parse(resp) -> dict | None:
    text = resp.text or ""
    if "data:" in text and not text.lstrip().startswith("{"):
        text = next((l[5:].strip() for l in text.splitlines()
                     if l.startswith("data:")), "")
    try:
        return json.loads(text)
    except ValueError:
        return None


def main(argv=None) -> int:
    import boto3
    import requests
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--downscoped", action="store_true")
    ap.add_argument("--prefix", default="authz")
    a = ap.parse_args(argv)

    res = json.loads(RESOURCES.read_text())
    url, region = res["gateway"]["url"], res["region"]
    session = boto3.Session(region_name=region)
    creds = session.get_credentials().get_frozen_credentials()

    listing = requests.post(url, data=json.dumps(
        {"jsonrpc": "2.0", "id": 0, "method": "tools/list"}).encode(),
        headers=signed_headers(url, json.dumps(
            {"jsonrpc": "2.0", "id": 0, "method": "tools/list"}).encode(),
            creds, region), timeout=30)
    tools = [t["name"] for t in (_parse(listing) or {}).get("result", {}).get("tools", [])]
    if not tools:
        raise SystemExit("gateway returned no tools; cannot build a valid call")
    if UNDECLARED_TOOL in tools:
        raise SystemExit("undeclared tool name collides with a declared tool")

    classes, skipped, scoped = ["valid", "unsigned", "tampered", "undeclared"], [], None
    if a.downscoped:
        try:
            from botocore.credentials import Credentials
            tok = session.client("sts").get_federation_token(
                Name="agentorch-authz-probe", Policy=DENY_POLICY,
                DurationSeconds=900)["Credentials"]
            scoped = Credentials(tok["AccessKeyId"], tok["SecretAccessKey"],
                                 tok["SessionToken"])
            classes.append("downscoped")
        except Exception as exc:   # permission absent: skip, and say so
            skipped.append(f"downscoped ({type(exc).__name__})")

    out = RESULTS / f"{a.prefix}_records.jsonl"
    if out.exists():
        raise SystemExit(f"REFUSING: {out} exists; use a different --prefix.")
    records = []
    for seq in range(a.n):
        for cls in classes:
            headers, body = build_request(cls, url, tools[0], seq, creds,
                                          region, scoped)
            t0 = time.time()
            try:
                resp = requests.post(url, data=body, headers=headers, timeout=30)
                status, payload = resp.status_code, _parse(resp)
            except requests.RequestException:
                status, payload = 0, None
            records.append({"class": cls, "seq": seq, "http_status": status,
                            "rpc_error": bool(payload and "error" in payload),
                            "outcome": classify(status, payload),
                            "latency_s": round(time.time() - t0, 4)})
    RESULTS.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r) + "\n" for r in records))
    summary = summarize(records, skipped)
    (RESULTS / f"{a.prefix}_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
