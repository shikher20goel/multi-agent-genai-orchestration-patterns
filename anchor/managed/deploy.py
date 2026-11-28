"""Create the AWS resources of the managed Choreography and Blackboard arms.

Creates, once and idempotently, in the caller's account and Region:

    1 Amazon DynamoDB table    agentorch-managed (on-demand, TTL on ``ttl``)
    2 Amazon SQS queues        agentorch-managed-elastic, agentorch-managed-fixed
    1 IAM role                 agentorch-managed-lambda-role (inline policy)
    1 AWS Lambda function      agentorch-managed-stage (lambda_handler.py)
    2 event source mappings    queue -> function, batch size 1, maximum
                               concurrency 8 (elastic) and 2 (fixed)

and writes their names to ``resources_managed.json``. It deletes nothing;
``--teardown`` removes exactly what it created. ``--dry-run`` only prints.

Usage:
    python anchor/managed/deploy.py --dry-run
    python anchor/managed/deploy.py
"""
from __future__ import annotations

import argparse
import io
import json
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "resources_managed.json"
TABLE, ROLE, FUNCTION = "agentorch-managed", "agentorch-managed-lambda-role", "agentorch-managed-stage"
QUEUES = {"elastic": ("agentorch-managed-elastic", 8), "fixed": ("agentorch-managed-fixed", 2)}
TRUST = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole",
                                                  "Principal": {"Service": "lambda.amazonaws.com"}}]}


def policy(queue_arns: list[str], table_arn: str) -> dict:
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["bedrock:InvokeModel"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["sqs:ReceiveMessage", "sqs:DeleteMessage",
                                        "sqs:GetQueueAttributes", "sqs:SendMessage"],
         "Resource": queue_arns},
        {"Effect": "Allow", "Action": ["dynamodb:PutItem"], "Resource": table_arn},
        {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream",
                                        "logs:PutLogEvents"], "Resource": "*"}]}


def handler_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("handler.py", (HERE / "lambda_handler.py").read_text())
    return buf.getvalue()


def deploy(region: str) -> dict:
    import boto3
    from botocore.exceptions import ClientError
    s = boto3.Session(region_name=region)
    ddb, sqs, iam, lam = (s.client(x) for x in ("dynamodb", "sqs", "iam", "lambda"))

    try:
        ddb.create_table(TableName=TABLE, BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}])
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceInUseException":
            raise
    ddb.get_waiter("table_exists").wait(TableName=TABLE)
    table_arn = ddb.describe_table(TableName=TABLE)["Table"]["TableArn"]
    try:
        ddb.update_time_to_live(TableName=TABLE, TimeToLiveSpecification={"Enabled": True, "AttributeName": "ttl"})
    except ClientError:
        pass                                                    # already enabled

    urls, arns = {}, {}
    for kind, (name, _) in QUEUES.items():
        urls[kind] = sqs.create_queue(QueueName=name, Attributes={"VisibilityTimeout": "90"})["QueueUrl"]
        arns[kind] = sqs.get_queue_attributes(QueueUrl=urls[kind], AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]

    try:
        role_arn = iam.create_role(RoleName=ROLE, AssumeRolePolicyDocument=json.dumps(TRUST),
                                   Description="agentorch managed arm: Lambda stage consumer")["Role"]["Arn"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
        role_arn = iam.get_role(RoleName=ROLE)["Role"]["Arn"]
    iam.put_role_policy(RoleName=ROLE, PolicyName="agentorch-managed-inline",
                        PolicyDocument=json.dumps(policy(list(arns.values()), table_arn)))

    code = handler_zip()
    for attempt in range(12):                                   # a new role takes a few seconds to be assumable
        try:
            lam.create_function(FunctionName=FUNCTION, Runtime="python3.13", Role=role_arn,
                                Handler="handler.handler", Code={"ZipFile": code}, Timeout=60,
                                MemorySize=512, Environment={"Variables": {"TABLE": TABLE}})
            break
        except ClientError as e:
            c = e.response["Error"]["Code"]
            if c == "ResourceConflictException":
                lam.update_function_code(FunctionName=FUNCTION, ZipFile=code)
                break
            if c != "InvalidParameterValueException" or attempt == 11:
                raise
            time.sleep(5)
    lam.get_waiter("function_active_v2").wait(FunctionName=FUNCTION)
    lam.get_waiter("function_updated_v2").wait(FunctionName=FUNCTION)

    mappings = {}
    for kind, (_, cap) in QUEUES.items():
        found = lam.list_event_source_mappings(EventSourceArn=arns[kind], FunctionName=FUNCTION)["EventSourceMappings"]
        if found:
            mappings[kind] = found[0]["UUID"]
            continue
        for attempt in range(12):                               # the role policy also propagates
            try:
                mappings[kind] = lam.create_event_source_mapping(
                    EventSourceArn=arns[kind], FunctionName=FUNCTION, BatchSize=1,
                    ScalingConfig={"MaximumConcurrency": cap})["UUID"]
                break
            except ClientError as e:
                if e.response["Error"]["Code"] != "InvalidParameterValueException" or attempt == 11:
                    raise
                time.sleep(5)
    limit = lam.get_account_settings()["AccountLimit"]["ConcurrentExecutions"]
    out = {"region": region, "table": TABLE, "queues": urls, "function": FUNCTION, "role": ROLE,
           "maximum_concurrency": {k: v[1] for k, v in QUEUES.items()}, "mappings": mappings,
           "account_concurrency_limit": limit, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    OUT.write_text(json.dumps(out, indent=2) + "\n")
    return out


def teardown(region: str) -> None:
    import boto3
    s = boto3.Session(region_name=region)
    ddb, sqs, iam, lam = (s.client(x) for x in ("dynamodb", "sqs", "iam", "lambda"))
    res = json.loads(OUT.read_text())
    for uuid_ in res["mappings"].values():
        lam.delete_event_source_mapping(UUID=uuid_)
    lam.delete_function(FunctionName=FUNCTION)
    for url in res["queues"].values():
        sqs.delete_queue(QueueUrl=url)
    iam.delete_role_policy(RoleName=ROLE, PolicyName="agentorch-managed-inline")
    iam.delete_role(RoleName=ROLE)
    ddb.delete_table(TableName=TABLE)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--teardown", action="store_true")
    a = ap.parse_args(argv)
    if a.dry_run:
        print(json.dumps({"would_create": {"table": TABLE, "queues": {k: v[0] for k, v in QUEUES.items()},
                                           "role": ROLE, "function": FUNCTION,
                                           "maximum_concurrency": {k: v[1] for k, v in QUEUES.items()}}}, indent=1))
        return 0
    if a.teardown:
        teardown(a.region)
        print("removed")
        return 0
    print(json.dumps(deploy(a.region), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
