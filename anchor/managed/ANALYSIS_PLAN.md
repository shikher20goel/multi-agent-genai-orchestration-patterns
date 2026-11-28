# Analysis plan for the managed Choreography run (written before the run)

Written 24 November 2026 (UTC), after a four-request smoke test showed the
deployment works and before any timed request was issued. The sha256 of this
file is recorded in the run log before the run starts.

## Question

Does the burst-absorption contrast that the simulation predicts, and that the
client-side follow-up of 21 November reproduced, hold when the event bus and
its consumers are AWS managed services (Amazon SQS, AWS Lambda)?

## Design

- Variants: P3qe (event source mapping maximum concurrency 8) and P3qf
  (maximum concurrency 2). Provisioned concurrency for the offered-load rule
  is 2 in both, so the elastic pool is four times it, as in the simulation.
- Models: Amazon Nova Micro and Amazon Nova Lite. Schedules: S1 and S3.
- 90 requests per cell, offered at rho = 0.70 of capacity estimated from three
  sequential probe requests. One run. Seed 42.
- A cell is re-run only if the harness's own session was lost during it
  (the runner's infrastructure-failure rule). Throttled, failed and lost
  requests are kept and reported.

## Primary analysis

For each variant and model: the S3/S1 ratio of 90th-percentile latency, with a
percentile-bootstrap 95% interval (10,000 resamples, seed 42), computed by
`scripts/analyze_factorial.py` unchanged.

Prediction, stated in advance: the interval for P3qe includes 1 and the
interval for P3qf lies wholly above 1, on both models.

## Secondary analysis

The ratio of P3qf's to P3qe's 90th-percentile latency under S1 and under S3,
with the same bootstrap.

## Reporting

Every cell is reported whatever it shows. If the prediction fails on either
model the manuscript says so in the same place it would have reported success.
