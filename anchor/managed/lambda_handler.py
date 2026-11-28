"""AWS Lambda consumer for the managed Choreography arm.

One invocation handles one event from the Amazon SQS queue: it runs one of
the pattern's three chained model calls (Amazon Bedrock Converse) and either
publishes the next event to the same queue or writes the finished request to
the Amazon DynamoDB table. Prompts and question context arrive in the event,
so this file holds no pattern logic of its own. Client retries are off so
throttling is observed. The reply text of a finished request is written to
the table only so the harness can grade it; items expire after a day.
"""
import json
import os
import time

import boto3
from botocore.config import Config

_CFG = Config(read_timeout=60, connect_timeout=10, retries={"mode": "standard", "max_attempts": 1})
_BR: dict = {}
_SQS = boto3.client("sqs")
_DDB = boto3.client("dynamodb")
TABLE = os.environ.get("TABLE", "")


def _bedrock(region: str):
    if region not in _BR:
        _BR[region] = boto3.client("bedrock-runtime", region_name=region, config=_CFG)
    return _BR[region]


def _finish(m: dict, status: str, text: str) -> None:
    _DDB.put_item(TableName=TABLE, Item={
        "pk": {"S": m["req"]}, "status": {"S": status}, "text": {"S": text},
        "tin": {"N": str(m["tin"])}, "tout": {"N": str(m["tout"])},
        "events": {"N": str(m["events"])}, "done_ts": {"N": repr(time.time())},
        "ttl": {"N": str(int(time.time()) + 86400)}})


def handler(event, context):
    for rec in event["Records"]:
        m = json.loads(rec["body"])
        k = int(m["stage"])
        try:
            m["events"] += 1                                   # one event delivered
            user = m["context"] + ("" if k == 0 else "\nUPSTREAM EVENT: " + m["carry"][:300])
            resp = _bedrock(m["region"]).converse(
                modelId=m["model"], system=[{"text": m["sys"][0 if k == 0 else 1]}],
                messages=[{"role": "user", "content": [{"text": user}]}],
                inferenceConfig={"maxTokens": 160, "temperature": 0.0})
            text = resp["output"]["message"]["content"][0]["text"]
            usage = resp.get("usage", {})
            m["tin"] += int(usage.get("inputTokens", 0))
            m["tout"] += int(usage.get("outputTokens", 0))
            if k < 2:
                m.update(stage=k + 1, carry=text)
                _SQS.send_message(QueueUrl=m["queue"], MessageBody=json.dumps(m))
            else:
                _finish(m, "ok", text)
        except Exception as exc:  # noqa: BLE001 - every failure is recorded, none retried
            code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
            _finish(m, code or type(exc).__name__, "")
    return {"ok": True}
