# Plan for the repeat runs of the live factorial (written before they were run)

**Why.** Every interval reported for the live factorial (`factorial1`, 24 November 2026) is a
bootstrap within one run. It says nothing about how much a cell moves from one occasion to the
next. These runs measure that.

**What is run.** Two further complete runs of the same 64-cell grid, with the command that
produced `factorial1` and nothing changed: 8 variants x 2 models x concurrency 1 and 8 x S1 and S3,
30 requests per cell, rho 0.70, seed 42, us-east-1 (Bridge leg in us-west-2).

    python -m anchor.factorial.run_factorial --prefix factrep1
    python -m anchor.factorial.run_factorial --prefix factrep2

With `factorial1` that gives three occasions per cell, on two calendar days. No AWS resource is
created, changed or deleted.

**Rules fixed now.**
1. Both runs are reported whatever they show. Neither replaces `factorial1` in any table.
2. If a run is interrupted (the driver's shell session can time out), it is continued with
   `--resume`: cells already written are kept, the rest are run, and the interruption is stated.
   No cell is run again for any other reason.
3. Analysis: `scripts/analyze_between_run.py`, written before the runs.

**Measures.**
- M1. For each cell, the median latency on each occasion, and the relative range
  (largest minus smallest, divided by the mean of the three medians). Reported as the median and
  the maximum over the 64 cells, and separately for concurrency 1 and 8.
- M2. Coverage: of the 128 medians from the two repeats, the share that fall inside the 95%
  bootstrap interval that `factorial1` gives for the same cell's median.
- M3. Whether the three results the paper takes from the factorial recur on each repeat:
  (a) under S1, in each of the four model-by-concurrency blocks, every multi-call variant
  (P1, P3e, P3f, P4) has a larger median than every single-call variant (P2, P5, P6, P7);
  (b) Kendall tau between the live and the simulated ordering of the seven patterns, per block;
  (c) at concurrency 1, under S3, the fixed-pool Choreography's 90th-percentile latency exceeds
  the elastic-pool Choreography's (ratio above 1), for both models.

**Predictions.**
- P-a. M3(a) holds in all four blocks on both repeats.
- P-b. M3(c) holds for both models on both repeats.
- P-c. M2 is below 0.95: the within-run intervals understate occasion-to-occasion variation.
  If so, the paper must say that its within-run intervals are not intervals for a new occasion.

**What this cannot show.** Three occasions are few; they share one account, one Region pair and
two days. The result bounds the variation seen here, not the variation possible.
