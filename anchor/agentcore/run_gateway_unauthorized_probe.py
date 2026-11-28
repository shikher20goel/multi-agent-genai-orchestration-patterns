"""Gateway probe, scope class: an authenticated caller with no permission.

The first probe (``run_gateway_authz_probe.py``) could not run its scope
class with temporary credentials. This one tests the same predicate another
way. It creates an IAM user with NO policy attached and one access key, waits
until AWS STS confirms the key authenticates as that user, and then sends
correctly SigV4-signed ``tools/call`` requests to the deployed gateway with
it. The caller is authenticated; it is not authorized to invoke the gateway.
Expectation, fixed here before any run: every such call is REFUSED. A valid
call with the operator's own credentials is interleaved as a control and is
expected to be ADMITTED.

The user and its key are deleted in a ``finally`` block. The secret key is
held in memory only: it is never printed, logged or written to disk. No
request or response body is stored.

Usage:
    python anchor/agentcore/run_gateway_unauthorized_probe.py --n 30 --prefix authz2
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results"
USER = "agentorch-authz-probe-nopolicy"
EXPECTED = {"valid": "admitted", "unauthorized": "refused"}


def main(argv=None) -> int:
    import sys
    sys.path.insert(0, str(HERE.parents[1]))
    import boto3
    import requests
    from botocore.credentials import Credentials

    from anchor.agentcore.run_gateway_authz_probe import _parse, classify, rpc_body, signed_headers
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--prefix", default="authz2")
    a = ap.parse_args(argv)
    out = RESULTS / f"{a.prefix}_records.jsonl"
    if out.exists():
        raise SystemExit(f"REFUSING: {out} exists; use a different --prefix.")
    res = json.loads((HERE / "resources_all7.json").read_text())
    url, region = res["gateway"]["url"], res["region"]
    session = boto3.Session(region_name=region)
    iam = session.client("iam")
    own = lambda: session.get_credentials().get_frozen_credentials()

    def post(body: bytes, creds):
        t0 = time.time()
        try:
            r = requests.post(url, data=body, headers=signed_headers(url, body, creds, region), timeout=30)
            status, payload = r.status_code, _parse(r)
        except requests.RequestException:
            status, payload = 0, None
        return status, payload, round(time.time() - t0, 4)

    _, listing, _ = post(json.dumps({"jsonrpc": "2.0", "id": 0, "method": "tools/list"}).encode(), own())
    tools = [t["name"] for t in (listing or {}).get("result", {}).get("tools", [])]
    if not tools:
        raise SystemExit("gateway returned no tools; cannot build a call")

    records, key_id, confirmed = [], None, False
    iam.create_user(UserName=USER)
    try:
        key = iam.create_access_key(UserName=USER)["AccessKey"]
        key_id = key["AccessKeyId"]
        probe = Credentials(key_id, key["SecretAccessKey"])
        del key
        sts = boto3.client("sts", region_name=region, aws_access_key_id=probe.access_key,
                           aws_secret_access_key=probe.secret_key)
        for _ in range(30):                                     # a new key takes seconds to propagate
            try:
                confirmed = sts.get_caller_identity()["Arn"].endswith(f":user/{USER}")
                break
            except Exception:  # noqa: BLE001 - not yet propagated
                time.sleep(3)
        if not confirmed:
            raise SystemExit("the new key never authenticated; nothing was probed")
        time.sleep(10)                                          # let the key reach the gateway's Region too
        for seq in range(a.n):
            for cls, creds in (("valid", own()), ("unauthorized", probe)):
                status, payload, lat = post(rpc_body(tools[0], seq), creds)
                records.append({"class": cls, "seq": seq, "http_status": status,
                                "rpc_error": bool(payload and "error" in payload),
                                "outcome": classify(status, payload), "latency_s": lat})
    finally:
        if key_id:
            iam.delete_access_key(UserName=USER, AccessKeyId=key_id)
        iam.delete_user(UserName=USER)
    RESULTS.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r) + "\n" for r in records))
    summary = {"evidence_class": "live", "expected": EXPECTED, "identity_confirmed_by_sts": confirmed,
               "iam_user_deleted": True, "classes": {}}
    for cls in EXPECTED:
        rs = [r for r in records if r["class"] == cls]
        adm = sum(r["outcome"] == "admitted" for r in rs)
        summary["classes"][cls] = {"n": len(rs), "admitted": adm, "refused": len(rs) - adm,
                                   "http_statuses": sorted({r["http_status"] for r in rs}),
                                   "agrees_with_expectation": all(r["outcome"] == EXPECTED[cls] for r in rs)}
    summary["all_agree"] = all(c["agrees_with_expectation"] for c in summary["classes"].values())
    (RESULTS / f"{a.prefix}_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
