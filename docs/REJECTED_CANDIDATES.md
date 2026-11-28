# Candidate topologies assessed and excluded

Section III-A of the manuscript states four admission criteria: a topology
must be (1) *recurring*, (2) *platform-independent*, (3) *structurally
distinct* in its coordination topology, and (4) have *distinct consequences*
in the latency, cost and fault-isolation trade-off space. Seven patterns are
admitted. The revised manuscript names six further topologies that were
assessed against the criteria and excluded; this file gives the rationale for
each.

Provenance, stated plainly: the first submitted version of the paper said that
six candidates had been rejected but did not name them. The list and the
rationales below were written down during the revision of November 2026 and
are the author's assessment. They are arguments from structure. None of the
six was implemented or measured.

| # | Candidate topology | Criterion not met | Rationale |
|---|---|---|---|
| 1 | **Debate or adversarial critique** (two or more agents argue; a judge agent selects) | Structurally distinct | The coordination is a coordinator fanning out to peer agents and aggregating their outputs: P1 (Supervisor–Collaborator Hierarchy) with a particular aggregation function, judging. |
| 2 | **Reflection or self-refinement loop** (an agent critiques and revises its own output) | Structurally distinct | With one agent looping on itself there is no inter-agent coordination. With a separate critic agent it is a two-stage P2 (Sequential Pipeline) executed repeatedly. It differs in prompt strategy, not in coordination topology. |
| 3 | **Swarm or marketplace** (many homogeneous agents bid for or claim work with no coordinator) | Distinct consequences | Peers reacting to a shared medium is the coordination structure of P3 (Event-Driven Choreography), and no argument made here separates its latency, cost or fault-isolation consequences from P3's. Neither platform exposes a primitive for unmediated agent-to-agent bidding. |
| 4 | **Hierarchical supervisor-of-supervisors** (a multi-level tree of supervisors) | Structurally distinct | Recursion over P1: every level is a supervisor fan-out, so the topology is P1 composed with P1 and inherits its consequences (deeper fan-out latency, multiplied invocation cost). |
| 5 | **Delegation to a platform's built-in planner** (handing the whole plan to one vendor's routing or planning service) | Platform-independent | It can be stated only in terms of one vendor's planner, so it is not platform-independent, although it recurs in practice. |
| 6 | **Replica voting** (N identical agents answer independently; majority vote) | Structurally distinct | A reliability tactic, not a coordination topology: structurally a P1 fan-out with a fixed vote as the aggregator, at N times the invocation cost. |

Rows 1, 4 and 6 are excluded as P1 with a particular aggregation or recursion,
row 2 as a repeated P2, row 3 as not separable from P3, and row 5 as not
platform-independent, which is how Section III-A of the manuscript groups
them. Compositions of admitted patterns are discussed in Section III-B of the
manuscript and are not evaluated.
