"""Diagnose the IndexError seen on task T025 in the choreography variant.

Repeats the choreography's three chained calls for T025 on nova-lite and
prints only the response SHAPE (stop reason, number of content blocks,
token usage). No prompt or completion text is printed or stored.
"""
import sys

sys.path.insert(0, ".")
import boto3  # noqa: E402

from anchor.factorial import harness as H  # noqa: E402

MODEL = "us.amazon.nova-lite-v1:0"
task = next(t for t in H.build_tasks(seed=42) if t.task_id == "T025")
req = H._Req(H.Env(model=None, model_id=MODEL), task)
client = boto3.client("bedrock-runtime", region_name="us-east-1")


def call(system, user):
    resp = client.converse(
        modelId=MODEL, system=[{"text": system}],
        messages=[{"role": "user", "content": [{"text": user}]}],
        inferenceConfig={"maxTokens": 160, "temperature": 0.0})
    blocks = resp["output"]["message"]["content"]
    text = blocks[0]["text"] if blocks else ""
    return resp["stopReason"], len(blocks), len(text), resp["usage"]["outputTokens"], text


for trial in range(3):
    s0 = call("ROLE: subscriber-select. Name the passage id whose account name "
              "matches exactly.", req.context())
    print("trial", trial, "stage0", s0[:4])
    carry = s0[4]
    for k in (1, 2):
        s = call(H.FINAL_SYS, req.context() + f"\nUPSTREAM EVENT: {carry[:300]}")
        print("trial", trial, f"stage{k}", s[:4])
        carry = s[4]
