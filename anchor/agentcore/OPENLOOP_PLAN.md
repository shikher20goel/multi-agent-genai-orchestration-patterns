# Analysis plan for the open-loop run on deployed AgentCore runtimes (written before the run)

Written 27 November 2026 (UTC), before any timed request of this run was
issued. The sha256 of this file is computed by the driver and stored in the
run's summary before the first timed request.

## Question

The live factorial and its follow-ons kept the orchestration in the client.
Here the seven released pattern modules run inside Amazon Bedrock AgentCore
Runtime, the deployments of the August 2026 structure run, so the pattern's
orchestration code executes in a managed agent runtime. Under the study's own
open-loop arrival schedules, do the seven patterns complete with their
structure intact, and does a bursty schedule (S3) inflate their latency
relative to a steady one (S1)?

## Design

- Seven runtimes, one per pattern (P1 to P7), unchanged since August 2026;
  model Amazon Nova Micro; Region us-east-1. No AWS resource is created,
  changed or deleted.
- Each request is one `invoke_agent_runtime` call with a fresh session id.
  Latency is measured from the SCHEDULED arrival time to the response.
- Schedules S1 (Poisson) and S3 (bursts at five times the base rate for the
  first 20% of each 60 s cycle), seed 42, 90 requests per cell, 14 cells.
- Offered rates are fixed here, in advance, and are the same for the two
  schedules of a pattern: 0.75 / k requests per second on average, where k is
  the pattern's number of model invocations per request (P1: 0.15; P3 and P4:
  0.25; P2, P5, P6 and P7: 0.75). At the burst peak this is about 125 model
  requests per minute, inside the account's quota of 200 per minute.
- One run. A cell is repeated only if the driver's own session is lost while
  it runs. Throttled and failed requests are kept and reported.

## Primary analysis

1. Structure. Every request should complete with status "ok" and with the
   invocation, service-call and guardrail counts of the August structure run.
2. Burst inflation. For each pattern, the S3/S1 ratio of the 90th-percentile
   latency with a percentile-bootstrap 95% interval (10,000 resamples of each
   cell, seed 42), computed by `scripts/analyze_openloop.py`.

Prediction, stated in advance: for every one of the seven patterns the interval
includes 1. The reason: the runtime gives each request its own session, so
capacity follows arrivals, and each of these deployments runs its whole pattern
inside one invocation. An interval wholly above 1 for a pattern is a failure of
the prediction for that pattern and will be reported as such.

## Secondary, descriptive

Median latency per cell, the time spent inside the runtime as the deployed code
reports it, and counts of throttled requests. A cell in which more than 5% of
requests fail is reported and its ratio is not interpreted.

## What this run cannot show

- It does not test the elasticity of an event bus: the Choreography runtime
  runs the whole pattern in one invocation.
- Latency is not compared ACROSS patterns as a property of their topologies:
  the released fan-out helper issues its branches in sequence.
- It is one Region, one small model, one run, at low offered rates.
