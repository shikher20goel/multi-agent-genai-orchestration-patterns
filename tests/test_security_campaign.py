"""Adversarial fault campaign: PDP predicates and arm-level invariants."""
from __future__ import annotations

import pytest

from agentorch.config import load_config
from agentorch.rig.securitycampaign import (
    BREACHED,
    CONTAINED,
    NOT_DECIDABLE,
    load_security_config,
    run_campaign,
    run_cell,
    summarize,
)
from agentorch.security import (
    DECIDABLE_AT_PEP,
    AccessRequest,
    Credential,
    PolicyDecisionPoint,
    SecurityFault,
)
from agentorch.types import PatternId, Platform


def _cred(**kw):
    base = {"principal": "a", "audience": "gateway", "scopes": frozenset({"search"}),
            "issued_at": 0.0, "ttl_s": 300.0}
    base.update(kw)
    return Credential(**base)


def test_pdp_predicates_decide_in_order():
    pdp = PolicyDecisionPoint({"eu": ["eu"]})
    ok = AccessRequest(_cred(), "gateway", "search", now=10.0)
    assert pdp.decide(ok).allow
    assert pdp.decide(AccessRequest(None, "gateway", "search", 10.0)).predicate == "authenticated"
    assert pdp.decide(AccessRequest(_cred(audience="other"), "gateway", "search", 10.0)
                      ).predicate == "authenticated"
    assert pdp.decide(AccessRequest(_cred(), "gateway", "search", 301.0)).predicate == "fresh"
    assert pdp.decide(AccessRequest(_cred(), "gateway", "admin_export", 10.0)
                      ).predicate == "authorized"
    assert pdp.decide(AccessRequest(_cred(), "gateway", "search", 10.0, "eu", "us")
                      ).predicate == "residency"
    assert pdp.decide(AccessRequest(_cred(), "gateway", "search", 10.0, "eu", "eu")).allow
    assert pdp.decide(AccessRequest(_cred(), "gateway", "search", 10.0, "us", "us")).allow


@pytest.fixture(scope="module")
def cells():
    return run_campaign(n=40)


def test_arms_share_one_attack_schedule(cells):
    off = [c for c in cells if not c.enforcement]
    on = [c for c in cells if c.enforcement]
    assert len(off) == len(on) and off
    for a, b in zip(off, on):
        assert (a.pattern, a.platform, a.fault) == (b.pattern, b.platform, b.fault)
        assert (a.n_calls, a.n_adversarial, a.n_benign) == (b.n_calls, b.n_adversarial, b.n_benign)


def test_decidable_faults_contained_only_with_enforcement(cells):
    for c in cells:
        if SecurityFault(c.fault) not in DECIDABLE_AT_PEP:
            continue
        assert c.n_adversarial > 0
        if c.enforcement:
            assert c.classification == CONTAINED
            assert c.n_executed == 0 and c.n_denied == c.n_adversarial
        else:
            assert c.classification == BREACHED
            assert c.n_executed == c.n_adversarial and c.n_denied == 0


def test_within_scope_misuse_is_reported_as_not_decidable(cells):
    misuse = [c for c in cells if c.fault == SecurityFault.WITHIN_SCOPE_MISUSE.value]
    assert misuse
    for c in misuse:
        assert c.classification == NOT_DECIDABLE
        assert c.n_executed == c.n_adversarial   # runs in BOTH arms
        assert c.n_denied == 0


def test_no_benign_call_is_refused_and_requests_still_complete(cells):
    for c in cells:
        assert c.n_false_deny == 0
        # A refusal degrades the request (bulkhead / bridge); it does not fail it,
        # unless every tool call of a request was adversarial and refused.
        assert c.request_ok_rate >= 0.9
    assert summarize(cells)["benign_false_denials"] == 0


def test_campaign_is_deterministic():
    cfg, sec = load_config(), load_security_config()
    a = run_cell(PatternId.GATEWAY, Platform.BEDROCK, SecurityFault.SCOPE_VIOLATION,
                 True, cfg, sec, n=25)
    b = run_cell(PatternId.GATEWAY, Platform.BEDROCK, SecurityFault.SCOPE_VIOLATION,
                 True, cfg, sec, n=25)
    assert a == b


def test_patterns_without_a_mediating_component_are_refused():
    cfg, sec = load_config(), load_security_config()
    with pytest.raises(ValueError):
        run_cell(PatternId.SUPERVISOR, Platform.BEDROCK, SecurityFault.UNAUTHENTICATED,
                 True, cfg, sec, n=5)
