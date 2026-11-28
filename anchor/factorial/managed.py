"""Managed-service variants of four patterns, for the live factorial runner.

The first factorial ran every orchestration component inside the harness
process. These variants replace the stand-ins with AWS managed services:

    P3qe / P3qf  Choreography on Amazon SQS with AWS Lambda consumers. Each of
                 the three chained events is one SQS message handled by one
                 Lambda invocation. The two variants are two queues whose
                 event source mappings cap consumer concurrency at 8 (elastic,
                 four times the provisioned 2) and at 2 (fixed).
    P4d          Blackboard on an Amazon DynamoDB item: its eight store
                 operations are consistent reads and conditional-free writes.
    P5g          Gateway through the deployed Amazon Bedrock AgentCore Gateway:
                 each of the three tool hops is a SigV4-signed ``tools/call``
                 that the vendor's inbound authorizer admits or refuses.
    P6g          Human-in-the-Loop with Amazon Bedrock Guardrails: one
                 ApplyGuardrail call on the reply of every request.

P1, P2 and P7 have no stand-in to replace: they are model calls only (P7's to
a second Region). ``register`` adds the variants to the harness; nothing here
creates, changes or deletes an AWS resource (``anchor/managed/deploy.py`` does
the creating, once).

Latency of P3q* is taken when the harness sees the finished item, polled
every 0.1 s, so it overstates by at most that.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import Future
from pathlib import Path

from anchor.factorial import harness as H

HERE = Path(__file__).resolve().parent
RES_MANAGED = HERE.parent / "managed" / "resources_managed.json"
RES_ALL7 = HERE.parent / "agentcore" / "resources_all7.json"
SELECT_SYS = "ROLE: subscriber-select. Name the passage id whose account name matches exactly."
BB_ROLES = ("ROLE: specialist-select. Name the passage id whose account name matches exactly.",
            "ROLE: specialist-extract. State the field value that answers the question.",
            H.FINAL_SYS)
QUEUE_VARIANTS = {"P3qe": "elastic", "P3qf": "fixed"}
POLL_S, LOST_AFTER_S = 0.1, 240.0


class StageError(RuntimeError):
    """A managed stage failed; ``response`` carries the code the runner records."""

    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class Services:
    """The AWS clients and resource names the variants use."""

    def __init__(self, region: str):
        import boto3
        from botocore.config import Config
        cfg = Config(retries={"mode": "standard", "max_attempts": 1}, max_pool_connections=64)
        self.region = region
        self.session = boto3.Session(region_name=region)
        self.ddb = self.session.client("dynamodb", config=cfg)
        self.sqs = self.session.client("sqs", config=cfg)
        self.brt = self.session.client("bedrock-runtime", config=cfg)
        m = json.loads(RES_MANAGED.read_text())
        a = json.loads(RES_ALL7.read_text())
        self.table, self.queues = m["table"], m["queues"]
        self.gateway_url = a["gateway"]["url"]
        self.guardrail = (a["guardrail"]["id"], a["guardrail"]["version"])
        self.tool = self._first_tool()

    def _creds(self):
        return self.session.get_credentials().get_frozen_credentials()

    def _post(self, body: bytes):
        import requests

        from anchor.agentcore.run_gateway_authz_probe import _parse, signed_headers
        r = requests.post(self.gateway_url, data=body,
                          headers=signed_headers(self.gateway_url, body, self._creds(), self.region),
                          timeout=30)
        return r.status_code, _parse(r)

    def _first_tool(self) -> str:
        _, payload = self._post(json.dumps({"jsonrpc": "2.0", "id": 0, "method": "tools/list"}).encode())
        tools = [t["name"] for t in (payload or {}).get("result", {}).get("tools", [])]
        if not tools:
            raise SystemExit("gateway returned no tools")
        return tools[0]

    def gateway_call(self) -> bool:
        from anchor.agentcore.run_gateway_authz_probe import classify, rpc_body
        status, payload = self._post(rpc_body(self.tool, int(time.time() * 1000) % 10 ** 9))
        return classify(status, payload) == "admitted"

    def apply_guardrail(self, text: str) -> None:
        self.brt.apply_guardrail(guardrailIdentifier=self.guardrail[0],
                                 guardrailVersion=self.guardrail[1], source="OUTPUT",
                                 content=[{"text": {"text": text or " "}}])


class QueueBus:
    """Publish a request to an SQS queue; resolve its future from the table."""

    def __init__(self, svc: Services):
        self.svc, self.pending, self.lock, self.thread = svc, {}, threading.Lock(), None

    def publish(self, variant: str, env: H.Env, task: H.Task) -> Future:
        req, fut = uuid.uuid4().hex, Future()
        queue = self.svc.queues[QUEUE_VARIANTS[variant]]
        body = {"req": req, "stage": 0, "model": env.model_id, "region": env.region,
                "sys": [SELECT_SYS, H.FINAL_SYS], "context": H._Req(env, task).context(),
                "carry": "", "tin": 0, "tout": 0, "events": 0, "queue": queue}
        with self.lock:
            self.pending[req] = (fut, time.time())
            if self.thread is None:
                self.thread = threading.Thread(target=self._poll, daemon=True)
                self.thread.start()
        self.svc.sqs.send_message(QueueUrl=queue, MessageBody=json.dumps(body))
        return fut

    def _poll(self) -> None:
        while True:
            time.sleep(POLL_S)
            with self.lock:
                reqs = list(self.pending)[:100]
            if not reqs:
                continue
            try:
                got = self.svc.ddb.batch_get_item(RequestItems={self.svc.table: {
                    "Keys": [{"pk": {"S": r}} for r in reqs], "ConsistentRead": True}})
                items = got["Responses"].get(self.svc.table, [])
            except Exception:  # noqa: BLE001,S112 - a failed poll is retried on the next tick
                continue
            done = {it["pk"]["S"]: it for it in items}
            now = time.time()
            with self.lock:
                for r in reqs:
                    fut, t0 = self.pending[r]
                    if r in done:
                        del self.pending[r]
                        resolve(fut, done[r])
                    elif now - t0 > LOST_AFTER_S:
                        del self.pending[r]
                        fut.set_exception(StageError("LostRequest"))


def resolve(fut: Future, item: dict) -> None:
    status, events = item["status"]["S"], int(item["events"]["N"])
    if status != "ok":
        fut.set_exception(StageError(status))
        return
    fut.set_result(H.Outcome(item["text"]["S"], events, events, 0, False,
                             int(item["tin"]["N"]), int(item["tout"]["N"])))


def make_variants(svc):
    """The three in-process-replacing pattern functions, bound to ``svc``."""

    def p4d(r):
        key = {"pk": {"S": "bb-" + uuid.uuid4().hex}}
        ttl = {"N": str(int(time.time()) + 86400)}

        def put(field: str, value: str) -> None:
            r.service()
            svc.ddb.update_item(TableName=svc.table, Key=key,
                                UpdateExpression="SET #f = :v, #t = :t",
                                ExpressionAttributeNames={"#f": field, "#t": "ttl"},
                                ExpressionAttributeValues={":v": {"S": value[:300] or " "}, ":t": ttl})

        def get() -> dict:
            r.service()
            item = svc.ddb.get_item(TableName=svc.table, Key=key, ConsistentRead=True).get("Item", {})
            state = {k: v["S"] for k, v in item.items() if k not in ("pk", "ttl")}
            return dict(sorted(state.items(), key=lambda kv: (kv[0] != "question", kv[0])))

        put("question", r.task.question)
        text = ""
        for k, system in enumerate(BB_ROLES):
            state = get()
            text = r.call(system, r.context() + f"\nBLACKBOARD: {json.dumps(state)}")
            put(f"contribution_{k}", text)
        get()
        return r.outcome(text)

    def p5g(r):
        outputs = []
        for tool in H.TOOLS:
            r.service()                                         # gateway hop: the vendor decides
            if svc.gateway_call():
                r.service()                                     # tool executed behind the gateway
                outputs.append(f"{tool}: " + ("; ".join(p for _, p in r.task.passages)
                                              if tool == "search" else "no additional data"))
            else:
                outputs.append(f"{tool}: denied")
        return r.outcome(r.call(H.FINAL_SYS, r.context(passages=()) + "\nTOOL RESULTS:\n"
                                + "\n".join(outputs)))

    def p6g(r):
        text = r.call(H.FINAL_SYS, r.context())
        svc.apply_guardrail(text)
        r.guard += 1                                            # one live guardrail application
        _, _, conf = H.grade(r.task, text)
        if conf is None or conf < H.CONFIDENCE_THRESHOLD:
            r.escalated = True
            r.service()
        return r.outcome(text)

    return {"P4d": p4d, "P5g": p5g, "P6g": p6g}


def register(region: str, svc=None) -> None:
    """Add the managed variants to the harness (idempotent)."""
    svc = svc or Services(region)
    H._SIMPLE.update(make_variants(svc))
    for v in ("P3qe", "P3qf", "P4d", "P5g", "P6g"):
        if v not in H.VARIANTS:
            H.VARIANTS = H.VARIANTS + (v,)
    if not getattr(H.submit, "_managed", False):
        bus, plain = QueueBus(svc), H.submit

        def submit(variant, pool, env, task):
            if variant in QUEUE_VARIANTS:
                return bus.publish(variant, env, task)
            return plain(variant, pool, env, task)
        submit._managed = True
        H.submit = submit
        plain_sig = H.signature_ok
        # P6g follows P6's rule: its service-call count is 0 or 1 by whether it escalated.
        H.signature_ok = lambda v, o: plain_sig("P6" if v == "P6g" else v, o)
