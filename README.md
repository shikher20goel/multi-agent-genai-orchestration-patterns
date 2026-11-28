# AgentOrchPatterns — Reproducibility Package

Executable reproducibility package for the IEEE Access submission
*"A Pattern Catalog for Multi-Agent Generative AI Orchestration Across
Enterprise CRM and Hyperscaler Cloud Platforms"* (S. Goel). It turns
the paper's prospective evaluation rig into an **executed, open,
deterministic measurement study**: seven orchestration patterns
(P1 Supervisor … P7 Federated Bridge) run against locally **mocked**
Salesforce Agentforce 360 and Amazon Bedrock/AgentCore platform
clients, under three synthetic scenarios (S1 RAG QA, S2 long-horizon
document generation, S3 bursty incident triage), with an open-loop
load generator, a 336-cell fault-injection campaign, a cost model, and
a pre-committed statistics pipeline (BCa bootstrap CIs, Mann–Whitney U
with effect sizes, Holm correction).

The **main reproduction path** (`run.sh`, the sweep, the fault campaign)
needs no network access and no cloud credentials: all platform behavior
is mocked locally and every run is seeded and deterministic (same seed →
identical output).

Two directories are deliberate exceptions, and are **not** part of the
deterministic path: `anchor/` (Tables 18-19, live-endpoint anchor) and
`anchor/p7/` (Tables 21-22, live bridge probe) each invoke real Salesforce
and Amazon Bedrock/AgentCore endpoints and therefore require the caller's
own credentials and network access. Their committed `results/` are
records of executed live runs, not regenerable offline; `anchor/p7/`
additionally ships an offline mock gate
(`anchor/p7/test_bridge_probe_mock.py`) that exercises the harness logic
with no credentials.

Repository: https://github.com/shikher20goel/multi-agent-genai-orchestration-patterns ·
Archived artifact DOI: minted at the tagged release (see the Releases page
and the badge below once the Zenodo deposit is live).

## Requirements

- Python ≥ 3.10 (developed on 3.10/3.11; no 3.11-only syntax).
- OS: Linux/macOS (any platform with a POSIX shell for `run.sh` /
  `demo.sh`; the Python package itself is cross-platform).
- Python packages (installed automatically in the Installation step):
  `numpy`, `scipy`, `statsmodels`, `pandas`, `matplotlib`, `simpy`,
  `pyyaml`; for development/testing: `pytest`, `pytest-cov`, `ruff`.
- Pinned versions: `environment/requirements.lock` (exact versions the
  results were produced with); a pinned `Dockerfile` is provided for a
  containerized environment (Docker optional).
- Hardware: any commodity machine. The full study completes in a few
  seconds of wall time (all timing is virtual-clock based; nothing
  sleeps). ~200 MB free disk.
- No GPU, no network, no cloud accounts.

## Installation

From the repository root:

```bash
python3 -m pip install -e ".[dev]"
```

or, to reproduce with the exact pinned environment:

```bash
python3 -m pip install -r environment/requirements.lock
python3 -m pip install -e . --no-deps
```

Optional containerized install (Docker):

```bash
docker build -t agentorch .
```

Verify the installation:

```bash
python3 -m pytest -q          # full test suite
```

## Usage

Single-command full reproduction (study → tables → figures):

```bash
bash run.sh
```

Quick end-to-end demo (< 40 s; smoke study + one figure + printed
summary table):

```bash
bash demo.sh
```

Individual steps:

```bash
python3 -m agentorch.study.run_study --out results/          # full study
python3 -m agentorch.study.run_study --smoke --out results/  # reduced smoke study
python3 -m agentorch.study.make_table3 --results results/ --out figures/table3.csv
python3 -m agentorch.study.make_table4 --results results/ --out figures/table4_supplementary.csv
python3 -m agentorch.study.make_fit_matrix --results results/ --out figures/fit_matrix.csv
python3 -m agentorch.study.figures_latency --results results/ --out figures/
python3 -m agentorch.study.figures_cost   --results results/ --out figures/
python3 -m agentorch.study.figures_fault  --results results/ --out figures/
python3 -m agentorch.study.decision_tree  --out figures/
python3 governance/hitl_example.py        # runnable HITL governance demo
```

All tunables (seed, latency parameters, fault campaign grid, scenario
shapes) live in `configs/default.yaml`; cost-model unit prices live in
`configs/costs.yaml`. Master seed: 42.

## Expected Output

After `bash run.sh` completes (exit code 0):

- `results/latency.csv` — one row per request across all 42 baseline
  conditions (7 patterns × 2 platforms × 3 scenarios, n = 500 each)
  plus fault-mode windows; `submit_ts` and `complete_ts` recorded
  separately (open-loop, coordinated-omission correct).
- `results/cost.csv` — per-request cost records (model invocations,
  tokens, service calls, cost units).
- `results/faults.csv` — one row per fault-campaign cell
  (336 = 7 patterns × 2 platforms × 6 components × 4 fault types) with
  contained/propagated classification.
- `results/manifest.json` — provenance: seed, config hash, n per
  condition, git revision, timestamp, wall time.
- `figures/table3.csv` — simulated latency and cost (paper Table 10): p50/p95/
  p99 latency with 95% BCa CIs, error rate, throughput, cost/request.
- `figures/fit_matrix.csv` — fit-for-purpose matrix (paper Table 13): platform-independent Weak/Moderate/Strong per (pattern, scenario), pre-specified rule in `docs/FIT_RULE.md`.
- `figures/table4_supplementary.csv` — supplementary per-platform A/B/C quality grades (latency/reliability/cost/oversight); NOT the fit-for-purpose matrix.
- `figures/ccdf.png`, `figures/p99_ci.png` — latency figures.
- `figures/cost_per_1k.png`, `figures/cost_ledger.csv` — cost outputs.
- `figures/fault_matrix.png` — fault-isolation matrix.
- `figures/decision_tree.png` — pattern-selection decision tree.

Determinism check: rerunning `bash run.sh` with the same
`configs/default.yaml` reproduces identical CSV values (the manifest's
`config_hash` and `seed` pin the run). `scripts/verify_repro.py`
checks that the full output manifest is present.

Expected demo output (`bash demo.sh`): a smoke study in
`results_demo/`, one figure (`figures_demo/p99_ci.png`), and a printed
per-pattern summary table on stdout.

## License

Apache License 2.0 — see the `LICENSE` file. Copyright 2026 Shikher
Goel. (License choice pending final human confirmation; see
`progress.txt`.)

If you use this artifact, please cite the paper via `CITATION.cff`
(preferred-citation; the archived-artifact DOI is minted at the tagged
release and recorded there).

## Paper-table mapping (revised manuscript, resubmission of Access-2026-46443)

Every table and figure in the manuscript is labelled by evidence class: **analytic** (argued
from structure), **simulation** (computed on the emulated platforms in this repository) or
**live** (observed on vendor services). Nothing pools across classes.

| Manuscript item | Class | Artifact in this repository |
|---|---|---|
| Table 10 (simulated latency and cost, 42 conditions) | Simulation | `figures/table3.csv` (regenerated by `run.sh`) |
| Table 13 (fit-for-purpose matrix, per-cell provenance) | Simulation / analytic by cell | `figures/fit_matrix.csv` + `docs/FIT_RULE.md`; "Reproduced" means the pre-specified rule's computed grade reproduces the published grade |
| Table 14 (sensitivity sweep) | Simulation | `figures/sensitivity_sweep.csv`, `figures/sensitivity_summary.json` via `scripts/sensitivity_sweep.py` + `configs/sweep/` |
| Table 15 (mechanism ablation) | Simulation | `figures/mechanism_ablation.csv`, `figures/mechanism_ablation_summary.json` via `scripts/mechanism_ablation.py` |
| Table 16 (trace-shaped arrivals) | Simulation | `figures/trace_replay.csv`, `figures/trace_replay_summary.json` via `scripts/trace_replay.py`; windows in `data/traces/` |
| Table 17 (adversarial access campaign) | Simulation | `figures/security_campaign.csv`, `figures/security_summary.json` via `python -m agentorch.rig.securitycampaign` + `configs/security.yaml` |
| Table 7 (risk classification) | Analytic | `agentorch.security.RISK_CLASS`; written to every campaign record |
| Fig. 4 (cost relative to each platform's leanest pattern) | Simulation | `figures/cost_relative.png`, `figures/cost_relative.csv` via `python -m agentorch.study.figures_cost_relative` |
| Tables 18-19 (live timing anchor, P1 and P2) | Live | `anchor/results/` via `anchor/run_anchor.py` |
| Table 20 (all seven released modules on AgentCore Runtime) | Live | `anchor/results/all7final_summary.json` via `anchor/agentcore/run_all7.py`; bounds in `docs/ALL7_LIVE_BOUNDS.md` |
| Tables 21-22 (P7 live bridge probe) | Live | `anchor/p7/results/` via `anchor/p7/bridge_probe.py` and `anchor/p7/analyze_p7.py` |

Internal artifact filenames (`table3.csv`, `table4_supplementary.csv`) are historical and unchanged; the mapping above is authoritative. The supplementary per-platform quality rollup (`figures/table4_supplementary.csv`, `docs/GRADES.md`) is released here and is no longer reproduced in the manuscript.

### Reproducing the revision analyses

All four run offline from a clean clone at the master seed and need no credentials:

```bash
python -m agentorch.rig.securitycampaign --out figures/security_campaign.csv --summary figures/security_summary.json
python -m scripts.mechanism_ablation --figures figures/
python -m scripts.trace_replay --figures figures/
python -m agentorch.study.figures_cost_relative
python scripts/verify_revision_numbers.py        # numbers quoted in the manuscript vs. the files above
```

What these do and do not show is stated in each module's docstring and repeated in the
manuscript. In short: the access campaign's blocking result is true by construction (a
consistency check, not a penetration test); the ablation discloses which simulated behaviours
follow from one modelling parameter; the trace replay changes only the arrival process and uses
no trace payloads.

### Live runs of 20-21 November 2026 (evidence class: live)

Model calls are live (Amazon Bedrock Converse, `us-east-1`, Nova Micro and Nova Lite through
US inference profiles, temperature 0, client retries off). Orchestration runs in the harness
process: the event bus, shared store, gateway and bridge enforcement points are in-process
components, not managed services. None of these runs creates, changes or deletes an AWS resource,
and no record contains prompt or completion text.

| Manuscript | Run | Result files (`anchor/results/`) | Command |
|---|---|---|---|
| Tables 23-25 and 27, Section VI-L | Live factorial: 8 variants x 2 models x 2 concurrency levels x S1/S3, 30 requests per cell (1,920 requests) | `factorial1_records.jsonl`, `factorial1_summary.json`, `factorial1_analysis.json`, `factorial1_cells.csv` | `python -m anchor.factorial.run_factorial --prefix factorial1`, then `python scripts/analyze_factorial.py --prefix factorial1` |
| Table 27 (Parsed, Gold), Section VI-L | Grading check: each call sequence once per question, strict grade plus format-independent facts (420 requests) | `grading1_records.jsonl`, `grading1_summary.json` | `python -m anchor.factorial.run_grading_check --prefix grading1` |
| Table 26, Section VI-L | Burst follow-up, decided after the factorial was seen: Supervisor and both Choreography pools at concurrency 1, 90 requests per cell, S1 and S3, one run per model | `burst2_*` (Nova Micro), `burst3_*` (Nova Lite) | `python -m anchor.factorial.run_factorial --prefix burst2 --variants P1,P3e,P3f --models us.amazon.nova-micro-v1:0 --concurrency 1 --n 90` (and `burst3` with `us.amazon.nova-lite-v1:0`), then `python scripts/analyze_factorial.py --prefix burst2` |
| Section VI-L (empty completions) | Three-trial diagnostic of the one question that returned an empty completion | `empty_completion_diag.txt` | `python anchor/factorial/diagnose_empty_completion.py` |
| Table 28, Section VI-M | Gateway authorization probe: valid, unsigned, tampered, undeclared-tool calls, 30 each | `authz1_records.jsonl`, `authz1_summary.json` | `python anchor/agentcore/run_gateway_authz_probe.py --n 30 --prefix authz1` |

`scripts/analyze_factorial.py` recomputes every reported statistic from the records, offline and
seeded. The live runs themselves are not reproducible to the digit: latencies vary, and replies
varied between repeats even at temperature 0. The factorial was interrupted by a lost session and completed with `--resume`, which keeps
cells that finished and redoes the rest; throttled requests are kept as observations. As a
result the 32 Nova Micro cells and one Nova Lite cell date from 20 November (UTC) and the other
31 Nova Lite cells from 21 November, so differences between models are confounded with session. The gateway probe's optional `--downscoped` class
was not run (it needs `sts:GetFederationToken`, unavailable to temporary credentials).

### Follow-on live arms of 24 November 2026 (evidence class: live)

These close limits the first factorial left open (manuscript Sections VI-N to VI-P, Tables 29 to
36). Result files are under `anchor/results/`; each run script refuses to overwrite an existing
prefix.

| Arm | What it adds | Result prefix | Command |
|---|---|---|---|
| Real-trace arrivals | The live harness driven by BurstGPT arrival windows W2 (smoothest) and W4 (burstiest) in place of the synthetic S3 schedule | `trace1` | `python -m anchor.factorial.run_factorial --prefix trace1 --variants P1,P3e,P3f --models us.amazon.nova-micro-v1:0 --concurrency 1 --schedules s1,w2,w4 --n 90` |
| Second Region | The S1/S3 grid at concurrency 1 issued to `us-west-2` | `west2` | `... run_factorial --prefix west2 --region us-west-2 --remote-region us-east-1 --concurrency 1` |
| Scenario S2 | Multi-step requests (chains of 4 to 8 pattern executions), concurrency 1 | `s2b` (Nova Micro), `s2c` (Nova Lite) | `... run_factorial --prefix s2b --schedules s2 --concurrency 1 --models us.amazon.nova-micro-v1:0` |
| Managed services | Choreography on Amazon SQS + AWS Lambda (elastic and fixed consumer concurrency); Blackboard on Amazon DynamoDB; Gateway through the deployed AgentCore Gateway; Human-in-the-Loop with Bedrock Guardrails | `managedq`, `manageds` | `python anchor/managed/deploy.py` once, then `... run_factorial --managed --prefix managedq --variants P3qe,P3qf --concurrency 2 --n 90` and `... --managed --prefix manageds --variants P4d,P5g,P6g` |
| Unauthorized caller | Signed gateway calls from an IAM identity with no permission (created and deleted by the script) | `authz2` | `python anchor/agentcore/run_gateway_unauthorized_probe.py --n 30 --prefix authz2` |
| Task quality | Correctness graded separately from format; prompt-injection test; recovery after injected call failures | `quality1`, `inject1`, `recover1` | `python -m anchor.factorial.quality --mode quality|inject|recover --prefix ...` |
| Tool use | Tool-use error rate with real Converse tool calls | `tooluse1` | `python -m anchor.factorial.tooluse --prefix tooluse1` |

`anchor/managed/deploy.py` is the only script here that creates AWS resources (one DynamoDB table,
two SQS queues, one IAM role, one Lambda function, two event source mappings); `--teardown`
removes exactly those, and it writes `anchor/managed/resources_managed.json`, which the managed
variants read. The analysis plan for the managed Choreography run was written before the run
(`anchor/managed/ANALYSIS_PLAN.md`).

Two runs are released but not analysed, because they exceeded the account's applied quota of 200
model requests per minute: `west1` (second Region at concurrency 8; 377 of 960 requests throttled)
and `s2a` (S2 at concurrency 8; 162 of 240 chains throttled). `p4d_*.txt` are timing diagnostics
for the DynamoDB-backed Blackboard.

### Arms of 27 November 2026 (evidence class: live)

| Arm | What it adds | Result prefix | Command |
|---|---|---|---|
| Public benchmark (Section VI-R, Table 38) | HotpotQA (distractor setting), 100 development questions, the seven call structures on two models (1,400 requests); exact match, token F1, and two format-independent measures | `hotpot1` | `python -m anchor.factorial.hotpot prepare --src <parquet or json>`, `... hotpot run --prefix hotpot1`, `... hotpot analyze --prefix hotpot1` |
| Agentforce (Section VI-Q, Table 37) | The factorial's call structures issued to a live Agentforce agent through the Salesforce Agent API (one session and one message per model call; orchestration client-side; concurrency 1; 15 requests per cell) | `af1`, `af2`, `af3`; analysis in `agentforce_arm_analysis.json` | `python -m anchor.factorial.agentforce_driver --prefix af3 --cells P1:s1,...`, then `python scripts/analyze_agentforce.py --runs af3,af1,af2` |

The HotpotQA sample is not redistributed (CC BY-SA 4.0 text). `prepare` draws it from the
development set with a fixed seed, and `data/hotpot/hotpot_dev_distractor_sample100.ids.json`
lists the hundred question ids and the checksum of the sample file, which `prepare` checks.

The Agentforce arm is not a native build of the patterns: no topic, action or flow was authored
for a pattern, and every call is a full agent turn whose internals the harness cannot see.
Credentials are read only from the environment (`AGENTFORCE_DOMAIN`, `AGENTFORCE_AGENT_ID`,
`AGENTFORCE_CLIENT_ID`, `AGENTFORCE_CLIENT_SECRET`) and are never written to a file by the
harness. Partway through a run the agent begins to answer every message with a generic error
text under HTTP 200, and resumes after a wait; the likely cause is the free org's hourly model
allowance. The arm was therefore run three times in one day: `af1` (the S1 cells), `af2` (the S3
cells), and `af3` (cell by cell, with an adapter that recognises the text on any call and a driver
that repeats a cell until an attempt is clean). `scripts/analyze_agentforce.py` admits an attempt
at a cell only if none of its requests met that text, prefers `af3`, and lists everything it
excludes. Excluded attempts of `af1` and `af2` are released and not analysed. Attempts the driver
set aside are in `af3_discarded.jsonl`; the first such attempt was made before the driver kept
them, and only its counts survive, in `af3_driver_log.jsonl`. With client-side orchestration the
Pipeline, the Human-in-the-Loop gate and the Bridge send the identical message to the agent, so
the arm separates three classes of call structure, not seven patterns.

### Runs of 28 November 2026, UTC (evidence class: live)

| Run | What it adds | Result prefix | Command |
|---|---|---|---|
| Native build on Agentforce (Section VI-S, Table 39) | A Sequential Pipeline built inside Agentforce: one agent, one topic, two Apex actions sequenced by the platform's planner; 36 requests, with the stage order verified by a proof code and by the org's Apex logs | `afnative1` | `python -m anchor.factorial.native_pipeline run --agent-id <id> --reps 3 --apexlog --prefix afnative1` |
| Open-loop load on the deployed runtimes (Section VI-T, Table 40) | The seven released modules inside the Amazon Bedrock AgentCore Runtime deployments of August 2026, under S1 and S3, 90 requests per cell, a new runtime session per request (1,260 requests); structure, and the S3-to-S1 latency ratio under a plan stated before the run | `rt1` (planned), `rtload1` (exploratory) | `python anchor/agentcore/run_openloop_arm.py --n 90 --prefix rt1` then `python scripts/analyze_openloop.py --prefix rt1 --compare rtload1` |
| Access probe on the Salesforce side (Section VI-M) | Requests the Agentforce Agent API must refuse: no token, random token, altered token, wrong client secret, unknown agent, ended session; plus a forged hand-off to stage 2 of the native pipeline; and two control classes that must succeed. 45 requests | `afaccess1` | `python -m anchor.factorial.agentforce_access_probe run --n 5 --prefix afaccess1` |
| Repeat runs of the live factorial (Section VI-L) | The whole 64-cell grid run twice more, to measure how much a cell moves between occasions; plan in `anchor/factorial/REPEAT_PLAN.md` | `factrep1`, `factrep2` | `python -m anchor.factorial.run_factorial --prefix factrep1` then `python scripts/analyze_between_run.py` |

**Native build.** `salesforce/native_pipeline/` holds the Apex classes, the permission set and the
agent metadata as deployed, with its own README (what was built, how the order of the stages is
verified, the six development requests that are not counted, and how to reproduce it in another
org). Result: 33 of 33 account requests correct with the code that only the second stage issues;
3 of 3 control requests refused as prescribed. Only this one pattern was built natively.

**Access probe.** 35 of 35 requests that must be refused were refused and none was granted; 10 of
10 control requests succeeded. It shows that the platform authenticates callers of the Agent API
and does not serve an ended session. It does not test authorization (the org has one API client),
record-level access inside an action, or content filtering. The probe's classes were pushed to this
repository before it was run.

**Repeat runs.** The plan and its three predictions were pushed to this repository before the
repeats began. Result (`between_run_analysis.json`): two predictions held and one failed. The
fixed-pool Choreography was slower than the elastic pool under S3 at concurrency 1 on every
occasion, and the within-run intervals understate the movement between occasions (23 of 128
repeat medians fell inside the first run's 95% interval). The coarse ordering (multi-call slower
than single-call) held in seven of the eight blocks of the repeats; in the eighth, one model call
took about two minutes in a single-worker cell and the requests behind it queued. A cell's median
moved by 19% at the median cell across the three occasions. Neither repeat replaces `factorial1`
in any table, and no cell was run again.
The analysis script was changed after the runs in two ways only: Kendall tau is written to four
decimals instead of three, and two descriptions were added and marked `post_hoc` (the common
shift of the repeats, and movement relative to the Pipeline). The planned measures M1 to M3 are
computed as in the version pushed before the runs (commit 0f20e62).

**Open-loop run.** The analysis plan is `anchor/agentcore/OPENLOOP_PLAN.md`. The driver stores the
plan's sha256 in `rt1_plan.json` before the first timed request, and
`scripts/analyze_openloop.py` copies it into `rt1_analysis.json`. Three things about the order of
events, stated so that nobody has to infer them:

1. `rtload1` came first, on 27 November (20:17 to 21:24 UTC), with an earlier version of the driver
   that recorded status and latency only, 60 requests per cell at 0.2 requests per second. It had
   no plan. It ended after five patterns (P1 to P5) when the driver's session was lost.
2. The plan was written while `rtload1` was running, without reference to its results; they were
   analysed only after `rt1` was complete. The driver's `--resume` option was added after the plan
   was written and before `rt1`; the plan file did not change (same sha256), and `rt1` needed no
   resumption.
3. `rt1` ran on 28 November (02:29 to 03:44 UTC). One untimed request per pattern (`--smoke`) was
   issued first to confirm that the runtimes answered.

Result: 1,260 of 1,260 requests completed, none throttled, every structural signature as in
August; the pre-stated prediction (for every pattern the 95% interval of the S3/S1 ratio of the
90th-percentile latency includes 1) held for all seven. The analysis also reports, marked
`post_hoc`, that the time a request spends outside the pattern's code is about 5.4 s (82% of
requests) or 7.4 s (18%) whatever the pattern and schedule, which makes the 90th percentile an
unstable statistic here; the ratio of medians is 0.99 to 1.01. The run creates, changes and
deletes no AWS resource, is at low offered rates (at most 0.75 requests per second on average),
and says nothing about the elasticity of an event bus: each runtime runs its whole pattern inside
one invocation.
