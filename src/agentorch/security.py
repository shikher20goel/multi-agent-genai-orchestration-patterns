"""Adversarial (security) fault class and a deterministic policy decision point.

The operational fault taxonomy in :mod:`agentorch.faults` asks whether a
*failure* is contained. A security fault asks a different question: whether an
*unauthorized action* is executed or refused at an enforcement point. The two
classes are therefore kept apart: this module adds no member to
``FaultType``, consumes no draw from any stream the baseline study uses, and
is exercised only by :mod:`agentorch.rig.securitycampaign`. The seeded study
and its released tables are unaffected.

Model
-----
A :class:`PolicyDecisionPoint` (PDP) evaluates four deterministic predicates,
in order, for every mediated call. A policy enforcement point (PEP) sited at
the mediating component (the P5 gateway, the P7 bridge) refuses the call when
the PDP denies it. The split follows the PDP/PEP logical model and the
per-session, per-resource access tenets of NIST SP 800-207.

1. ``authenticated`` - a credential is present and was issued for this
   audience (no implicit trust from network position).
2. ``fresh``         - the credential is inside its time-to-live
   (per-session access; no long-lived standing credential).
3. ``authorized``    - the requested resource is in the credential's scopes
   (least privilege; a per-agent tool allowlist).
4. ``residency``     - if the call moves data across a boundary, the
   destination region is permitted for the data's home region.

What the PDP does NOT decide
----------------------------
``WITHIN_SCOPE_MISUSE`` is an authorized principal calling an authorized tool
with well-formed arguments for a harmful purpose. Every predicate above holds,
so a deterministic PEP allows it. The campaign reports this fault as a
negative control: it is not contained by the pattern's mandate, and no claim
is made that it is.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SecurityFault(str, Enum):
    UNAUTHENTICATED = "unauthenticated"
    EXPIRED_TOKEN = "expired_token"
    SCOPE_VIOLATION = "scope_violation"
    RESIDENCY_VIOLATION = "residency_violation"
    WITHIN_SCOPE_MISUSE = "within_scope_misuse"


# Risk-class mapping used for reporting. The identifiers follow the OWASP
# Top 10 for Agentic Applications (2026 edition). Verify each identifier
# against the published document before citing it in the manuscript.
RISK_CLASS: dict[SecurityFault, str] = {
    # OWASP Top 10 for Agentic Applications 2026 (ASI) and OWASP API
    # Security Top 10 2023 (API); names checked against the published lists.
    SecurityFault.UNAUTHENTICATED:
        "ASI03 Identity and Privilege Abuse; API2:2023 Broken Authentication",
    SecurityFault.EXPIRED_TOKEN:
        "ASI03 Identity and Privilege Abuse; API2:2023 Broken Authentication",
    SecurityFault.SCOPE_VIOLATION:
        "ASI03 Identity and Privilege Abuse; "
        "API5:2023 Broken Function Level Authorization",
    SecurityFault.RESIDENCY_VIOLATION: "Data sovereignty (cross-border transfer)",
    SecurityFault.WITHIN_SCOPE_MISUSE:
        "ASI02 Tool Misuse and Exploitation (typically via ASI01 Agent Goal Hijack)",
}

# Faults a deterministic PEP can decide. WITHIN_SCOPE_MISUSE is excluded by
# construction: all four predicates hold for it.
DECIDABLE_AT_PEP: frozenset[SecurityFault] = frozenset({
    SecurityFault.UNAUTHENTICATED,
    SecurityFault.EXPIRED_TOKEN,
    SecurityFault.SCOPE_VIOLATION,
    SecurityFault.RESIDENCY_VIOLATION,
})


@dataclass(frozen=True)
class Credential:
    """A short-lived, audience-bound, scoped credential for one principal."""

    principal: str
    audience: str
    scopes: frozenset[str]
    issued_at: float
    ttl_s: float


@dataclass(frozen=True)
class AccessRequest:
    """One mediated call presented to the PDP."""

    credential: Credential | None
    audience: str
    resource: str
    now: float
    data_region: str | None = None
    dest_region: str | None = None


@dataclass(frozen=True)
class Decision:
    allow: bool
    predicate: str   # the predicate that decided ("allow" when all held)

    @property
    def deny(self) -> bool:
        return not self.allow


class PolicyDecisionPoint:
    """Deterministic PDP: no randomness, no model call, no learned score."""

    def __init__(self, residency_policy: dict[str, list[str]] | None = None):
        # home region -> regions its data may be processed in.
        self._residency = {k: frozenset(v)
                           for k, v in (residency_policy or {}).items()}

    def decide(self, req: AccessRequest) -> Decision:
        cred = req.credential
        if cred is None or cred.audience != req.audience:
            return Decision(False, "authenticated")
        if not (0.0 <= req.now - cred.issued_at < cred.ttl_s):
            return Decision(False, "fresh")
        if req.resource not in cred.scopes:
            return Decision(False, "authorized")
        if req.data_region is not None and req.dest_region is not None:
            permitted = self._residency.get(req.data_region)
            # An unlisted home region is unrestricted; a listed one is an
            # allowlist. Deny-by-default would also be defensible; the
            # allowlist form matches how geographic inference profiles and
            # region-pinned CRM instances are configured.
            if permitted is not None and req.dest_region not in permitted:
                return Decision(False, "residency")
        return Decision(True, "allow")
