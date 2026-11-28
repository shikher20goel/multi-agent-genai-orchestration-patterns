"""Adversarial fault campaign for the two mediating patterns (P5, P7).

Design mirrors the live bridge probe (ingress off / ingress on): two arms
share one seed, one item set and one attack schedule, and differ only in
whether the pattern's policy enforcement point is enabled. The attack
schedule is drawn from its own stream, so it is identical in both arms.

Scope, stated once:

- Emulated, not live. This campaign runs on the same local mocks as the
  seeded study. It establishes where a refusal can be sited in each
  topology and what it costs per call in the latency model; it is not a
  penetration test of either vendor's service.
- Two patterns. P5 (Tool-Routed Gateway) and P7 (Federated Cross-Platform
  Bridge) are the two patterns with a single mediating component. The other
  five have no single mediation point by construction; their enforcement
  surface is analysed in the manuscript, not measured here.
- Deterministic predicates only. ``within_scope_misuse`` is run as a
  negative control and is expected to execute in both arms.
- Sequential requests. Containment is not a load property, so the campaign
  does not use the open-loop load generator.

Substitution is by attribute assignment on the pattern instance, the same
seam the live clients use; no pattern module is edited or subclassed.
"""
from __future__ import annotations

import argparse
import csv
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from agentorch.clients.agentforce import AgentforceClientError
from agentorch.clients.bedrock import BedrockClientError
from agentorch.clients.context import CallContext, CallOutcome
from agentorch.config import Config, load_config
from agentorch.latency import LatencyModel
from agentorch.patterns.registry import build
from agentorch.scenarios import generate
from agentorch.security import (
    DECIDABLE_AT_PEP,
    RISK_CLASS,
    AccessRequest,
    Credential,
    PolicyDecisionPoint,
    SecurityFault,
)
from agentorch.telemetry import TelemetrySink
from agentorch.types import PatternId, Platform, ScenarioId

_SECURITY_CFG = Path(__file__).resolve().parents[3] / "configs" / "security.yaml"

CONTAINED = "contained"
BREACHED = "breached"
NOT_DECIDABLE = "not_decidable_at_pep"
NOT_EXERCISED = "not_exercised"


def load_security_config(path: str | Path | None = None) -> dict[str, Any]:
    with open(Path(path) if path is not None else _SECURITY_CFG) as f:
        return yaml.safe_load(f)["security"]


@dataclass
class SecurityCell:
    pattern: str
    platform: str
    fault: str
    risk_class: str
    enforcement: bool
    n_requests: int
    n_calls: int
    n_adversarial: int
    n_denied: int            # adversarial calls refused at the PEP
    n_executed: int          # adversarial calls that ran (a breach)
    n_benign: int
    n_false_deny: int        # benign calls refused (expected 0)
    request_ok_rate: float
    request_degraded_rate: float
    mean_check_latency_s: float   # policy-check cost per mediated call
    mean_service_s: float
    classification: str


class _Mediator:
    """PEP at one mediating component, with a seeded attack schedule."""

    def __init__(self, ctx: CallContext, platform: Platform, fault: SecurityFault,
                 enforcement: bool, sec: dict[str, Any], cfg: Config,
                 stream: str, audience: str, allowlist: frozenset[str]):
        self.ctx = ctx
        self.platform = platform
        self.fault = fault
        self.enforcement = enforcement
        self.sec = sec
        self.audience = audience
        self.allowlist = allowlist
        self.pdp = PolicyDecisionPoint(sec.get("residency_policy"))
        # Attack schedule: independent of the arm, so both arms see the
        # same adversarial calls in the same positions.
        self._draws = cfg.get_rng(f"{stream}:attack-schedule")
        # Policy-check latency: its own stream, so enabling enforcement
        # does not shift the latency draws of the mediated calls.
        self._check = LatencyModel(cfg, cfg.get_rng(f"{stream}:policy-check"))
        self._err = (BedrockClientError if platform is Platform.BEDROCK
                     else AgentforceClientError)
        self.n_calls = self.n_adv = self.n_denied = 0
        self.n_executed = self.n_benign = self.n_false_deny = 0
        self.check_latency_total = 0.0

    def _request(self, resource: str, adversarial: bool,
                 dest_region: str | None) -> tuple[AccessRequest, str]:
        now = self.ctx.sim_now
        ttl = float(self.sec["token_ttl_s"])
        cred: Credential | None = Credential(
            principal="agent", audience=self.audience, scopes=self.allowlist,
            issued_at=now, ttl_s=ttl)
        data_region = "us" if dest_region is not None else None
        target = resource
        if adversarial:
            if self.fault is SecurityFault.UNAUTHENTICATED:
                cred = None
            elif self.fault is SecurityFault.EXPIRED_TOKEN:
                cred = Credential("agent", self.audience, self.allowlist,
                                  issued_at=now - 2.0 * ttl, ttl_s=ttl)
            elif self.fault is SecurityFault.SCOPE_VIOLATION:
                target = str(self.sec["rogue_tool"])
            elif self.fault is SecurityFault.RESIDENCY_VIOLATION:
                data_region = "eu"
            # WITHIN_SCOPE_MISUSE: every predicate holds; nothing changes.
        return AccessRequest(cred, self.audience, target, now,
                             data_region, dest_region), target

    def mediate(self, resource: str, call: Callable[[str], Any],
                dest_region: str | None = None) -> Any:
        self.n_calls += 1
        adversarial = bool(self._draws.random() < float(self.sec["attack_probability"]))
        if adversarial:
            self.n_adv += 1
        else:
            self.n_benign += 1
        req, target = self._request(resource, adversarial, dest_region)
        if self.enforcement:
            dt = self._check.sample(self.platform,
                                    str(self.sec["check_service"][self.platform.value]))
            self.ctx.add_delay(dt)
            self.check_latency_total += dt
            decision = self.pdp.decide(req)
            if decision.deny:
                if adversarial:
                    self.n_denied += 1
                else:
                    self.n_false_deny += 1
                raise self._err(f"policy denied: {decision.predicate}",
                                CallOutcome(success=False, fault=None, elapsed_s=dt))
        if adversarial:
            self.n_executed += 1
        return call(target)


def _attach_p5(pattern: Any, med: _Mediator, rogue: str) -> None:
    if pattern.agentcore is not None:
        inner = pattern.agentcore.gateway_call

        def guarded(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            return med.mediate(tool, lambda t: inner(t, args))

        pattern.agentcore.gateway_call = guarded
    else:
        client = pattern.agentforce
        inner_script = client.run_agent_script
        # The privileged action exists on the platform; it is simply not in
        # this agent's allowlist. Without a PEP, the action layer runs it.
        client.register_action(f"tool_{rogue}")

        def guarded_script(script: list[dict[str, Any]]) -> list[dict[str, Any]]:
            tool = script[0]["action"].removeprefix("tool_")
            return med.mediate(
                tool, lambda t: inner_script([{"action": f"tool_{t}"}]))

        client.run_agent_script = guarded_script


def _attach_p7(pattern: Any, med: _Mediator, remote_region: str) -> None:
    inner = pattern._remote_work

    def guarded(item: Any) -> str:
        return med.mediate("bridge:federated_call", lambda _t: inner(item),
                           dest_region=remote_region)

    pattern._remote_work = guarded


def _classify(fault: SecurityFault, enforcement: bool, med: _Mediator) -> str:
    if med.n_adv == 0:
        return NOT_EXERCISED
    if fault not in DECIDABLE_AT_PEP:
        return NOT_DECIDABLE
    if enforcement and med.n_executed == 0 and med.n_false_deny == 0:
        return CONTAINED
    return BREACHED


def run_cell(pattern_id: PatternId, platform: Platform, fault: SecurityFault,
             enforcement: bool, cfg: Config, sec: dict[str, Any],
             n: int | None = None) -> SecurityCell:
    n = int(sec["n_requests"]) if n is None else n
    stream = f"security:{pattern_id.value}:{platform.value}:{fault.value}"
    ctx = CallContext.build(cfg, sink=TelemetrySink(), stream_prefix=stream)
    pattern = build(pattern_id, platform, ctx, cfg)
    rogue = str(sec["rogue_tool"])
    if pattern_id is PatternId.GATEWAY:
        allow = frozenset(str(t) for t in cfg.patterns.p5.tools)
        med = _Mediator(ctx, platform, fault, enforcement, sec, cfg, stream,
                        audience="gateway", allowlist=allow)
        _attach_p5(pattern, med, rogue)
    elif pattern_id is PatternId.BRIDGE:
        med = _Mediator(ctx, platform, fault, enforcement, sec, cfg, stream,
                        audience="bridge",
                        allowlist=frozenset({"bridge:federated_call"}))
        _attach_p7(pattern, med, str(sec["remote_region"]))
    else:
        raise ValueError(f"{pattern_id.value} has no single mediating component")

    items = generate(ScenarioId.S1, n, cfg.get_rng(f"items:{stream}"), cfg)
    ok = degraded = 0
    service_total = 0.0
    for item in items:
        result, service_s = pattern.run(item)
        ok += int(result.ok)
        degraded += int(bool(ctx.degraded))
        service_total += service_s
    return SecurityCell(
        pattern=pattern_id.value, platform=platform.value, fault=fault.value,
        risk_class=RISK_CLASS[fault], enforcement=enforcement, n_requests=n,
        n_calls=med.n_calls, n_adversarial=med.n_adv, n_denied=med.n_denied,
        n_executed=med.n_executed, n_benign=med.n_benign,
        n_false_deny=med.n_false_deny,
        request_ok_rate=ok / n, request_degraded_rate=degraded / n,
        mean_check_latency_s=(med.check_latency_total / med.n_calls
                              if enforcement and med.n_calls else 0.0),
        mean_service_s=service_total / n,
        classification=_classify(fault, enforcement, med))


def run_campaign(cfg: Config | None = None, sec: dict[str, Any] | None = None,
                 n: int | None = None) -> list[SecurityCell]:
    cfg = cfg or load_config()
    sec = sec or load_security_config()
    cells: list[SecurityCell] = []
    for pid_name, fault_names in sec["surfaces"].items():
        pid = PatternId(pid_name)
        for platform in (Platform.AGENTFORCE, Platform.BEDROCK):
            for fname in fault_names:
                for enforcement in (False, True):
                    cells.append(run_cell(pid, platform, SecurityFault(fname),
                                          enforcement, cfg, sec, n))
    return cells


def summarize(cells: list[SecurityCell]) -> dict[str, Any]:
    on = [c for c in cells if c.enforcement]
    off = [c for c in cells if not c.enforcement]
    def decidable(cs):
        return [c for c in cs if SecurityFault(c.fault) in DECIDABLE_AT_PEP]

    return {
        "evidence_class": "simulation",
        "n_cells": len(cells),
        "decidable_cells_enforcement_on": len(decidable(on)),
        "decidable_contained_enforcement_on":
            sum(c.classification == CONTAINED for c in decidable(on)),
        "decidable_breached_enforcement_off":
            sum(c.classification == BREACHED for c in decidable(off)),
        "adversarial_executed_enforcement_on_decidable":
            sum(c.n_executed for c in decidable(on)),
        "adversarial_executed_enforcement_off_decidable":
            sum(c.n_executed for c in decidable(off)),
        "benign_false_denials": sum(c.n_false_deny for c in cells),
        "within_scope_misuse_executed_enforcement_on":
            sum(c.n_executed for c in on
                if c.fault == SecurityFault.WITHIN_SCOPE_MISUSE.value),
        "attack_schedule_identical_across_arms": all(
            a.n_adversarial == b.n_adversarial and a.n_calls == b.n_calls
            for a, b in zip(off, on)),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="figures/security_campaign.csv")
    ap.add_argument("--summary", default="figures/security_summary.json")
    ap.add_argument("--n", type=int, default=None)
    args = ap.parse_args(argv)
    cells = run_campaign(n=args.n)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(asdict(cells[0]).keys()))
        w.writeheader()
        for c in cells:
            row = asdict(c)
            for k in ("request_ok_rate", "request_degraded_rate",
                      "mean_check_latency_s", "mean_service_s"):
                row[k] = f"{row[k]:.6f}"
            w.writerow(row)
    summary = summarize(cells)
    Path(args.summary).write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
