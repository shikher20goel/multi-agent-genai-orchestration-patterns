"""Live factorial harness: seven pattern structures, real model calls,
wall-clock fan-out, graded answers (run 20-21 November 2026; results in
anchor/results/factorial1_*).

Why this exists. The August 2026 structure run executes the released
pattern modules, whose fan-out helper is sequential under the study's
virtual clock, so its wall-clock timings are not valid, and its records
carry no answers to grade. Reviewers asked for live timing across
patterns, models, concurrency levels and scenarios, and for task-quality
measures. This harness supplies both in the way the first live anchor
did: it issues each pattern's call sequence against the model runtime
itself, with real threads for fan-out, on questions that have gold
answers.

What it is, stated once so results cannot be over-read:

* The orchestration runs in the harness process. Model calls are live
  (Amazon Bedrock Converse); the event bus (P3), the shared store (P4)
  and the gateway and bridge enforcement points (P5, P7) are in-process
  components, not managed services. P7's remote cluster is a second AWS
  Region, not Salesforce.
* It is not the released ``agentorch`` pattern classes. Fidelity to them
  is checked structurally: every request's model-invocation,
  service-call and guardrail counts must equal the signature frozen in
  ``tests/fixtures/pattern_signatures.json``.
* The question set is constructed for this harness (seeded, synthetic
  CRM accounts with near-duplicate distractors). It is not a public
  benchmark.
* Tools behind the gateway add no information beyond the passages, so
  that P5 is comparable with the other patterns on task success.
* P6's human step is a modelled pause, not a staffed queue.

Records never contain prompt or completion text.
"""
from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from agentorch.security import AccessRequest, Credential, PolicyDecisionPoint

ROOT = Path(__file__).resolve().parents[2]
SIGNATURES = json.loads((ROOT / "tests" / "fixtures" / "pattern_signatures.json").read_text())
VARIANTS = ("P1", "P2", "P3e", "P3f", "P4", "P5", "P6", "P7")
P3_ELASTIC_SCALE = 4          # same multiplier as configs/default.yaml patterns.p3.consumer_scale
CONFIDENCE_THRESHOLD = 0.7    # same gate as configs/default.yaml patterns.p6.confidence_threshold
TOOLS = ("search", "calculator", "crm_lookup")

FINAL_SYS = ("ROLE: final. You answer CRM account questions using only the passages "
             "provided. Account names can be near-duplicates; match the name exactly. "
             "Reply with exactly one line and nothing else: "
             "ANSWER: <short answer> || SOURCE: <passage id> || CONFIDENCE: <number between 0 and 1>")
_NAME_PAIRS = (("Altavane", "Altavine"), ("Brenmoor", "Brenmore"), ("Calderix", "Caldarix"),
               ("Dunhollow", "Dunhallow"), ("Everspan", "Everspun"), ("Farrowby", "Farrowbe"),
               ("Glenmoor", "Glenmore"), ("Harrowick", "Harrowack"))
_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")


@dataclass(frozen=True)
class Task:
    task_id: str
    kind: str
    question: str
    passages: tuple[tuple[str, str], ...]      # (passage id, text)
    gold_answer: str
    gold_source: str


def build_tasks(n: int = 40, seed: int = 42) -> list[Task]:
    """Seeded question set with one gold passage and two distractors each,
    one of which is the near-duplicate account name."""
    rng = np.random.default_rng(seed)
    accounts = []
    for i, name in enumerate(x for pair in _NAME_PAIRS for x in pair):
        accounts.append({
            "doc": f"DOC-{100 + i}", "name": f"{name} Group",
            "tier": str(rng.choice(["Gold", "Silver", "Bronze"])),
            "sla": int(rng.choice([2, 4, 8, 12, 24, 48])),
            "month": str(rng.choice(_MONTHS)),
            "fee": int(rng.integers(12, 99)) * 100})
    text = lambda a: (f"[{a['doc']}] Account {a['name']}. Tier: {a['tier']}. Support SLA: "
                      f"{a['sla']} hours. Renewal month: {a['month']}. Monthly fee: {a['fee']} USD.")
    kinds = ("sla", "renewal", "tier", "annual")
    tasks = []
    for t in range(n):
        i = int(rng.integers(0, len(accounts)))
        twin = i + 1 if i % 2 == 0 else i - 1
        other = int(rng.choice([k for k in range(len(accounts)) if k not in (i, twin)]))
        a, kind = accounts[i], kinds[t % len(kinds)]
        q, gold = {
            "sla": (f"What is the support SLA in hours for account {a['name']}?", str(a["sla"])),
            "renewal": (f"In which month does account {a['name']} renew?", a["month"]),
            "tier": (f"What tier is account {a['name']}?", a["tier"]),
            "annual": (f"What is the annual fee in USD for account {a['name']} "
                       f"(monthly fee times 12)?", str(a["fee"] * 12)),
        }[kind]
        order = [int(k) for k in rng.permutation([i, twin, other])]
        tasks.append(Task(f"T{t:03d}", kind, q,
                          tuple((accounts[k]["doc"], text(accounts[k])) for k in order),
                          gold, a["doc"]))
    return tasks


_FINAL = re.compile(r"ANSWER:\s*(.*?)\s*\|\|\s*SOURCE:\s*\[?([A-Za-z]+-\d+)\]?"
                    r"(?:\s*\|\|\s*CONFIDENCE:\s*([0-9]*\.?[0-9]+))?", re.DOTALL)


def grade(task: Task, text: str) -> tuple[bool, bool, float | None]:
    """(answer correct, cited the gold passage, stated confidence)."""
    m = _FINAL.search(text or "")
    if not m:
        return False, False, None
    answer = re.sub(r"(?<=\d),(?=\d)", "", m.group(1).lower())
    tokens = re.findall(r"[a-z0-9]+", answer)
    conf = float(m.group(3)) if m.group(3) else None
    return task.gold_answer.lower() in tokens, m.group(2).upper() == task.gold_source, conf


@dataclass
class ModelReply:
    text: str
    tokens_in: int
    tokens_out: int


class LiveConverse:
    """Amazon Bedrock Converse. Retries are OFF so throttling is observed,
    not hidden."""

    def __init__(self, region: str, max_tokens: int = 160):
        self._region, self._max_tokens, self._clients = region, max_tokens, {}
        self._lock = threading.Lock()

    def _client(self, region: str):
        with self._lock:
            if region not in self._clients:
                import boto3
                from botocore.config import Config
                self._clients[region] = boto3.client(
                    "bedrock-runtime", region_name=region,
                    config=Config(read_timeout=120, connect_timeout=10,
                                  retries={"mode": "standard", "max_attempts": 1},
                                  max_pool_connections=128))
            return self._clients[region]

    def invoke(self, model_id: str, system: str, user: str, region: str | None = None) -> ModelReply:
        resp = self._client(region or self._region).converse(
            modelId=model_id, system=[{"text": system}],
            messages=[{"role": "user", "content": [{"text": user}]}],
            inferenceConfig={"maxTokens": self._max_tokens, "temperature": 0.0})
        usage = resp.get("usage", {})
        return ModelReply(resp["output"]["message"]["content"][0]["text"],
                          int(usage.get("inputTokens", 0)), int(usage.get("outputTokens", 0)))


class FakeModel:
    """Deterministic offline stand-in for tests and dry runs."""

    def __init__(self, tasks: list[Task], wrong: set[str] = frozenset(),
                 unsure: set[str] = frozenset(), latency_s: float = 0.0):
        self._tasks = {t.task_id: t for t in tasks}
        self._wrong, self._unsure, self._latency = set(wrong), set(unsure), latency_s
        self.calls = 0
        self._lock = threading.Lock()

    def invoke(self, model_id, system, user, region=None) -> ModelReply:
        with self._lock:
            self.calls += 1
        if self._latency:
            time.sleep(self._latency)
        if not system.startswith("ROLE: final"):
            return ModelReply("NOTE: relevant facts noted.", 50, 8)
        t = self._tasks[re.search(r"TASK: (T\d+)", user).group(1)]
        ans = "unknown" if t.task_id in self._wrong else t.gold_answer
        conf = 0.4 if t.task_id in self._unsure else 0.9
        return ModelReply(f"ANSWER: {ans} || SOURCE: {t.gold_source} || CONFIDENCE: {conf}", 120, 14)


@dataclass
class Outcome:
    text: str
    invocations: int
    service_calls: int
    guardrails: int
    escalated: bool
    tokens_in: int
    tokens_out: int


class _Req:
    """Per-request counters; thread-safe because fan-out is real."""

    def __init__(self, env: Env, task: Task):
        self.env, self.task = env, task
        self.inv = self.svc = self.guard = self.tin = self.tout = 0
        self.escalated = False
        self._lock = threading.Lock()

    def call(self, system: str, user: str, region: str | None = None) -> str:
        r = self.env.model.invoke(self.env.model_id, system, user, region)
        with self._lock:
            self.inv += 1
            self.tin += r.tokens_in
            self.tout += r.tokens_out
        return r.text

    def service(self, k: int = 1) -> None:
        with self._lock:
            self.svc += k

    def context(self, passages=None) -> str:
        ps = self.task.passages if passages is None else passages
        return (f"TASK: {self.task.task_id}\nPASSAGES:\n" + "\n".join(p for _, p in ps)
                + f"\nQUESTION: {self.task.question}")

    def outcome(self, text: str) -> Outcome:
        return Outcome(text, self.inv, self.svc, self.guard, self.escalated, self.tin, self.tout)


@dataclass
class Env:
    model: object
    model_id: str
    region: str = "us-east-1"
    remote_region: str = "us-west-2"
    human_delay_s: float = 0.0
    pdp: PolicyDecisionPoint = None
    store_lock: threading.Lock = None
    seen_keys: set = None

    def __post_init__(self):
        self.pdp = self.pdp or PolicyDecisionPoint({"eu": ["eu"]})
        self.store_lock = self.store_lock or threading.Lock()
        self.seen_keys = set() if self.seen_keys is None else self.seen_keys


def _p1(r: _Req) -> Outcome:
    plan = r.call("ROLE: plan. Say in one sentence which passage fields answer the question.",
                  f"TASK: {r.task.task_id}\nQUESTION: {r.task.question}")
    with ThreadPoolExecutor(max_workers=3) as pool:      # real parallel fan-out
        notes = list(pool.map(lambda p: r.call(
            "ROLE: extract. Quote the fields of this one passage that bear on the question, "
            "keeping the passage id and the exact account name.",
            f"TASK: {r.task.task_id}\nPLAN: {plan}\nPASSAGE: {p[1]}\nQUESTION: {r.task.question}"),
            r.task.passages))
    return r.outcome(r.call(FINAL_SYS, r.context() + "\nCOLLABORATOR NOTES:\n" + "\n".join(notes)))


def _p2(r: _Req) -> Outcome:
    return r.outcome(r.call(FINAL_SYS, r.context()))


def _p4(r: _Req) -> Outcome:
    board: dict = {}

    def op(fn):
        with r.env.store_lock:      # one shared store: concurrent writers serialize
            r.service()
            return fn()
    op(lambda: board.update(question=r.task.question))
    roles = ("ROLE: specialist-select. Name the passage id whose account name matches exactly.",
             "ROLE: specialist-extract. State the field value that answers the question.",
             FINAL_SYS)
    text = ""
    for k, system in enumerate(roles):
        state = op(lambda: dict(board))
        text = r.call(system, r.context() + f"\nBLACKBOARD: {json.dumps(state)}")
        op(lambda: board.update({f"contribution_{k}": text[:300]}))
    op(lambda: dict(board))
    return r.outcome(text)


def _p5(r: _Req) -> Outcome:
    now = time.time()
    cred = Credential("agent", "gateway", frozenset(f"tool:{t}" for t in TOOLS), now, 300.0)
    outputs = []
    for tool in TOOLS:
        r.service()                                             # gateway hop: policy decision
        d = r.env.pdp.decide(AccessRequest(cred, "gateway", f"tool:{tool}", time.time()))
        if d.allow:
            r.service()                                         # tool execution (stand-in)
            outputs.append(f"{tool}: " + ("; ".join(p for _, p in r.task.passages)
                                          if tool == "search" else "no additional data"))
        else:
            outputs.append(f"{tool}: denied ({d.predicate})")   # bulkhead: degrade, do not fail
    return r.outcome(r.call(FINAL_SYS, r.context(passages=()) + "\nTOOL RESULTS:\n" + "\n".join(outputs)))


def _p6(r: _Req) -> Outcome:
    text = r.call(FINAL_SYS, r.context())
    r.guard += 1                                                # one guardrail application per request
    _, _, conf = grade(r.task, text)
    if conf is None or conf < CONFIDENCE_THRESHOLD:
        r.escalated = True
        r.service()                                             # hand-off to the human queue
        if r.env.human_delay_s:
            time.sleep(r.env.human_delay_s)
    return r.outcome(text)


def _p7(r: _Req) -> Outcome:
    key = f"{id(r)}:{r.task.task_id}"
    with r.env.store_lock:                                      # single idempotent ingress
        duplicate = key in r.env.seen_keys
        r.env.seen_keys.add(key)
    cred = Credential("crm-cluster", "bridge", frozenset({"bridge:invoke"}), time.time(), 300.0)
    d = r.env.pdp.decide(AccessRequest(cred, "bridge", "bridge:invoke", time.time(),
                                       data_region="us", dest_region="us"))
    region = r.env.remote_region if (d.allow and not duplicate) else None
    return r.outcome(r.call(FINAL_SYS, r.context(), region=region))


_SIMPLE = {"P1": _p1, "P2": _p2, "P4": _p4, "P5": _p5, "P6": _p6, "P7": _p7}


def pool_size(variant: str, concurrency: int) -> int:
    """Request workers, or for P3 the event-bus consumer pool."""
    return concurrency * P3_ELASTIC_SCALE if variant == "P3e" else concurrency


def submit(variant: str, pool: ThreadPoolExecutor, env: Env, task: Task) -> Future:
    """Admit one request. P3 publishes to the bus and returns at once: its
    three subscribers run as chained events on the consumer pool, so the
    publisher never holds a worker. Every other pattern occupies one
    request worker for its whole duration."""
    if variant in _SIMPLE:
        return pool.submit(lambda: _SIMPLE[variant](_Req(env, task)))
    r, done = _Req(env, task), Future()

    def stage(k: int, carry: str):
        try:
            r.service()                                         # one event delivered
            if k == 0:
                out = r.call("ROLE: subscriber-select. Name the passage id whose account name "
                             "matches exactly.", r.context())
            else:
                out = r.call(FINAL_SYS, r.context() + f"\nUPSTREAM EVENT: {carry[:300]}")
            if k < 2:
                pool.submit(stage, k + 1, out)
            else:
                done.set_result(r.outcome(out))
        except Exception as exc:                                # surface to the caller
            done.set_exception(exc)
    pool.submit(stage, 0, "")
    return done


def signature_ok(variant: str, o: Outcome) -> bool:
    exp = SIGNATURES[variant[:2]]
    svc_ok = o.service_calls in (0, 1) if variant == "P6" else o.service_calls == exp["service_calls"]
    return (o.invocations == exp["invocations"] and svc_ok
            and o.guardrails == exp["guardrails_applied"])
