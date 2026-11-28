# Sequential Pipeline built natively in Salesforce Agentforce

Everything else this repository runs against Agentforce keeps the orchestration
in the client. This folder is the one pattern that was built inside the
platform: one Agentforce agent, one topic, two Apex actions, sequenced by the
platform's own planner. The manuscript reports it in Section VI-S.

| File | What it is |
|---|---|
| `classes/AopStageLookup.cls` | Stage 1. Reads an Account by exact name; returns its service tier (`SLA__c`) and a proof code. |
| `classes/AopStageSla.cls` | Stage 2. Maps a tier to a response time; returns a second proof code only when given the code stage 1 issued for that account and tier. |
| `classes/AopStageTest.cls` | Apex tests of the two classes (3 tests). |
| `permissionsets/AOP_Native_Pipeline_Actions.permissionset-meta.xml` | What the agent's user needs: access to the two classes, read on Account and on `Account.SLA__c`. Read-only. |
| `mdapi/` | The agent as deployed through the Metadata API (API version 65.0): a `GenAiPlannerBundle` holding the topic, its six instructions and the two actions with their input and output schemas, and the `Bot` with one version. |
| `unpublished/AOP_Native_Pipeline.agent` | An Agent Script version of the same agent. It was **not** used: publishing a script needs a named-user session that the API credentials of this study do not give. Kept for reference only. |

## How the order of the two stages is verified

Both proof codes are the first eight hex digits of a salted SHA-256 computed in
Apex (`AopStageSla.code`). Stage 2 answers with a valid second code only if its
input carries the first code for the same account and tier. The agent's model
sees the codes as opaque action outputs and never sees the salt, so a reply
with the correct second code shows that stage 1 ran, then stage 2, with stage
1's output handed over. `anchor/factorial/native_pipeline.py` recomputes the
expected code for every account and grades each reply; with `--apexlog` it also
reads, from the org's Apex debug logs, which entry points ran during each
request.

## The test of 28 November 2026 (UTC)

`anchor/results/afnative1_records.jsonl` and `afnative1_summary.json`: 36
requests, one at a time, each in a new Agent API session. The 11 accounts of
the org that have a unique name and a service tier were each asked about three
times; three further questions named accounts that do not exist.

- 33 of 33 account requests: correct response time, tier and second proof code, in the required one-line format; the Apex logs show stage 1 then stage 2 in all 33.
- 3 of 3 control requests: the prescribed "unknown" reply, no proof code; the Apex logs show stage 1 only.
- Median latency of an account request 4.4 s, maximum 5.7 s.

This is the first and only full run. Six requests were issued while the agent
was being built and are not in these files: four failed because the agent's
user could not yet read Account (stage 1 raised `sObject type 'Account' is not
supported`), one that asked for stage 2 alone was declined by the agent, and
one, after read access was granted, succeeded.

What it does not show: only this one pattern was built natively; its stages
are deterministic lookups, not model calls; one org, one agent, one day, no
load.

## Reproducing it in another org

1. Deploy `classes/` and `permissionsets/`, and assign the permission set to the agent's user.
2. Set `<botUser>` in `mdapi/bots/AOP_Native_Pipeline.bot` to that user, deploy `mdapi/`, and activate the agent version.
3. With `AGENTFORCE_DOMAIN`, `AGENTFORCE_CLIENT_ID` and `AGENTFORCE_CLIENT_SECRET` in the environment:
   `python -m anchor.factorial.native_pipeline run --agent-id <agent id> --reps 3 --prefix mytest`
   (add `--apexlog` while a debug trace is active for the agent's user).

Accounts need the standard sample field `SLA__c` with one of Platinum, Gold,
Silver, Bronze.

A note for anyone deploying agent metadata: in the org used here, standalone
`GenAiFunction` components that point at an org-local Apex class or Flow were
rejected ("Specify a valid invocationTarget and invocationTargetType"), while
the same targets were accepted as local actions inside a `GenAiPlannerBundle`.
The bundle form is therefore what `mdapi/` contains.
