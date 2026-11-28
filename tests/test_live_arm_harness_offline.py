"""Offline checks of the planned live-arm harnesses (no network, no AWS)."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "anchor" / "agentcore" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


authz = _load("run_gateway_authz_probe")
burst = _load("run_openloop_arm")
URL = "https://example-gw.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp"


def _creds():
    pytest.importorskip("botocore")
    from botocore.credentials import Credentials
    return Credentials("TESTKEYIDNOTREAL0000", "x" * 40)


def test_unsigned_request_carries_no_authorization():
    headers, _ = authz.build_request("unsigned", URL, "search", 1, None, "us-east-1")
    assert "Authorization" not in headers


def test_tampered_body_differs_from_the_signed_body():
    headers, body = authz.build_request("tampered", URL, "search", 1, _creds(), "us-east-1")
    assert "Authorization" in headers and body != authz.rpc_body("search", 1)


def test_undeclared_call_names_a_tool_outside_the_listing():
    _, body = authz.build_request("undeclared", URL, "search", 1, _creds(), "us-east-1")
    assert json.loads(body)["params"]["name"] == authz.UNDECLARED_TOOL


def test_classification_admits_only_an_executed_call():
    assert authz.classify(200, {"result": {"content": []}}) == "admitted"
    assert authz.classify(200, {"result": {"isError": True}}) == "refused"
    assert authz.classify(200, {"error": {"code": -32602}}) == "refused"
    assert authz.classify(403, None) == "refused"


def test_summary_reports_agreement_against_the_fixed_expectation():
    recs = [{"class": c, "http_status": 200 if c == "valid" else 403,
             "outcome": "admitted" if c == "valid" else "refused"}
            for c in ("valid", "unsigned", "tampered", "undeclared") for _ in range(3)]
    s = authz.summarize(recs, ["downscoped (ClientError)"])
    assert s["all_agree"] and s["skipped_classes"] and "downscoped" not in s["classes"]
    recs[0]["outcome"] = "refused"
    assert not authz.summarize(recs, [])["all_agree"]


def test_schedules_share_a_time_averaged_rate_and_s3_is_burstier():
    s1, s3 = burst.build_schedule("s1", 4000, 2.0), burst.build_schedule("s3", 4000, 2.0)
    assert 4000 / s1[-1] == pytest.approx(2.0, rel=0.1)
    assert 4000 / s3[-1] == pytest.approx(2.0, rel=0.15)
    def cv(a):
        return np.diff(a).std() / np.diff(a).mean()

    assert cv(s3) > cv(s1)


def test_burst_summary_states_whether_it_tests_bus_elasticity():
    recs = [{"pattern": "P3", "schedule": k, "status": "ok", "latency_s": v}
            for k, v in (("s1", 1.0), ("s1", 1.2), ("s3", 2.0), ("s3", 2.4))]
    s = burst.summarize(recs, p3_bus=False)
    assert s["tests_bus_elasticity"] is False and s["inflation_p99"]["P3"] > 1
