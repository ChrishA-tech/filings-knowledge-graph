"""Optional AWS storage adapters.

boto3 is imported lazily, only when an adapter is constructed without
an injected client. The core package stays standard library only, and
local runs never touch AWS. Tests inject fake clients, labelled
test-only in the test file, and never present mock data as project
data.
"""

import json
import os


class StorageError(RuntimeError):
    """Raised when a storage operation fails or is misconfigured."""


def _boto3_client(service):
    try:
        import boto3
    except ImportError as exc:
        raise StorageError(
            "boto3 is not installed; it is provided by the Lambda "
            "runtime, or install it to use AWS storage locally"
        ) from exc
    return boto3.client(service)


def _validate_key(key):
    if not isinstance(key, str) or not key.strip():
        raise StorageError("storage key must be a non-empty string")
    if key.startswith("/") or ".." in key.split("/"):
        raise StorageError("storage key must be a relative path without parent segments")
    return key


class S3ReportStorage:
    """Store report JSON and Markdown in one S3 bucket."""

    def __init__(self, bucket, client=None):
        if not bucket or not isinstance(bucket, str):
            raise StorageError("S3 bucket name is required")
        self.bucket = bucket
        self.client = client or _boto3_client("s3")

    def put_report(self, key, report):
        key = _validate_key(key)
        body = json.dumps(report, sort_keys=True).encode("utf-8")
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                ContentType="application/json",
            )
        except Exception as exc:
            raise StorageError(f"S3 put failed for key {key}: {exc}") from exc
        return {"bucket": self.bucket, "key": key, "bytes": len(body)}

    def get_report(self, key):
        key = _validate_key(key)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            payload = response["Body"].read()
        except Exception as exc:
            raise StorageError(f"S3 get failed for key {key}: {exc}") from exc
        try:
            return json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise StorageError(f"stored report at {key} is not valid JSON") from exc


class DynamoGraphStorage:
    """Store graph nodes and edges as DynamoDB items.

    Single table design: partition key pk is the node id for nodes
    and the source node id for edges, sort key sk is NODE or
    EDGE#relation#target. This supports neighbours of one node with
    a single query, which is the access pattern the report uses.
    """

    def __init__(self, table, client=None):
        if not table or not isinstance(table, str):
            raise StorageError("DynamoDB table name is required")
        self.table = table
        self.client = client or _boto3_client("dynamodb")

    @staticmethod
    def _item_to_plain(item):
        plain = {}
        for name, value in item.items():
            if "S" in value:
                plain[name] = value["S"]
            elif "N" in value:
                plain[name] = float(value["N"]) if "." in value["N"] else int(value["N"])
            elif "BOOL" in value:
                plain[name] = value["BOOL"]
            else:
                plain[name] = value
        return plain

    def put_graph(self, graph_dict, run_id):
        if not run_id or not isinstance(run_id, str):
            raise StorageError("run_id is required")
        written = 0
        try:
            for node in graph_dict.get("nodes", []):
                self.client.put_item(
                    TableName=self.table,
                    Item={
                        "pk": {"S": f"{run_id}#{node['id']}"},
                        "sk": {"S": "NODE"},
                        "kind": {"S": str(node.get("kind", ""))},
                        "label": {"S": str(node.get("label", ""))},
                    },
                )
                written += 1
            for edge in graph_dict.get("edges", []):
                self.client.put_item(
                    TableName=self.table,
                    Item={
                        "pk": {"S": f"{run_id}#{edge['source']}"},
                        "sk": {"S": f"EDGE#{edge['relation']}#{edge['target']}"},
                        "relation": {"S": str(edge["relation"])},
                        "target": {"S": str(edge["target"])},
                        "source_url": {"S": str(edge.get("source_url", ""))},
                        "accession": {"S": str(edge.get("accession", ""))},
                    },
                )
                written += 1
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError(f"DynamoDB write failed after {written} items: {exc}") from exc
        return {"table": self.table, "run_id": run_id, "items_written": written}

    def neighbours(self, run_id, node_id):
        if not run_id or not node_id:
            raise StorageError("run_id and node_id are required")
        try:
            response = self.client.query(
                TableName=self.table,
                KeyConditionExpression="pk = :pk AND begins_with(sk, :prefix)",
                ExpressionAttributeValues={
                    ":pk": {"S": f"{run_id}#{node_id}"},
                    ":prefix": {"S": "EDGE#"},
                },
            )
        except Exception as exc:
            raise StorageError(f"DynamoDB query failed: {exc}") from exc
        return [self._item_to_plain(item) for item in response.get("Items", [])]


def storage_from_env(env=None):
    """Build adapters from environment, or return None values.

    REPORT_BUCKET enables S3 report storage. GRAPH_TABLE enables
    DynamoDB graph storage. Neither set means storage is off and the
    handler returns the report in the response body only.
    """
    env = os.environ if env is None else env
    bucket = env.get("REPORT_BUCKET", "").strip()
    table = env.get("GRAPH_TABLE", "").strip()
    return (
        S3ReportStorage(bucket) if bucket else None,
        DynamoGraphStorage(table) if table else None,
    )
