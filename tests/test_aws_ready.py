"""AWS-ready layer tests.

Fake AWS clients and fake reports below are test-only fixtures.
They verify routing, validation and adapter behaviour. They are
never project data and never appear in reported metrics.
"""

import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from filings_knowledge_graph.aws_adapters import (
    DynamoGraphStorage,
    S3ReportStorage,
    StorageError,
    storage_from_env,
)
from filings_knowledge_graph.lambda_handler import handler


class FakeS3:
    """Test-only fake S3 client."""

    def __init__(self, fail=False):
        self.objects = {}
        self.fail = fail

    def put_object(self, Bucket, Key, Body, ContentType):
        if self.fail:
            raise RuntimeError("fake s3 failure")
        self.objects[(Bucket, Key)] = Body
        return {}

    def get_object(self, Bucket, Key):
        if self.fail or (Bucket, Key) not in self.objects:
            raise RuntimeError("fake s3 missing key")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}


class FakeDynamo:
    """Test-only fake DynamoDB client."""

    def __init__(self, fail=False):
        self.items = []
        self.fail = fail

    def put_item(self, TableName, Item):
        if self.fail:
            raise RuntimeError("fake dynamo failure")
        self.items.append((TableName, Item))
        return {}

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues):
        pk = ExpressionAttributeValues[":pk"]["S"]
        prefix = ExpressionAttributeValues[":prefix"]["S"]
        found = [
            item
            for table, item in self.items
            if table == TableName
            and item["pk"]["S"] == pk
            and item["sk"]["S"].startswith(prefix)
        ]
        return {"Items": found}


def fake_report(tickers, ciks, filings, ownership):
    """Test-only fake report builder, no EDGAR call."""
    return {
        "generated_at": "test-only",
        "companies": [{"ticker_requested": t} for t in tickers],
        "graph": {
            "nodes": [{"id": "company:1", "kind": "company", "label": "Test Co"}],
            "edges": [
                {
                    "source": "company:1",
                    "relation": "LISTED_ON",
                    "target": "exchange:TEST",
                    "source_url": "https://example.invalid/test-only",
                    "accession": "",
                }
            ],
        },
    }


def event(method, path, body=None):
    return {
        "httpMethod": method,
        "path": path,
        "body": json.dumps(body) if body is not None else None,
    }


class HandlerTests(unittest.TestCase):
    def test_health(self):
        response = handler(event("GET", "/health"))
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"])["status"], "ok")

    def test_unknown_route_404(self):
        response = handler(event("GET", "/nope"))
        self.assertEqual(response["statusCode"], 404)

    def test_graph_with_storage(self):
        s3 = S3ReportStorage("test-bucket", client=FakeS3())
        dynamo = DynamoGraphStorage("test-table", client=FakeDynamo())
        response = handler(
            event("POST", "/graph", {"tickers": ["aapl"]}),
            report_builder=fake_report,
            storage=(s3, dynamo),
        )
        self.assertEqual(response["statusCode"], 200)
        payload = json.loads(response["body"])
        self.assertIn("s3", payload["stored"])
        self.assertEqual(payload["stored"]["dynamodb"]["items_written"], 2)

    def test_graph_without_storage(self):
        response = handler(
            event("POST", "/graph", {"tickers": ["MSFT"]}),
            report_builder=fake_report,
            storage=(None, None),
        )
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"])["stored"], {})

    def test_invalid_requests_400(self):
        cases = [
            {},
            {"tickers": ["bad ticker!"]},
            {"tickers": ["A", "B", "C", "D", "E", "F"]},
            {"tickers": ["AAPL"], "filings_per_company": 0},
            {"tickers": ["AAPL"], "filings_per_company": 999},
            {"tickers": ["AAPL"], "ownership_per_company": -1},
            {"tickers": "AAPL"},
        ]
        for body in cases:
            response = handler(
                event("POST", "/graph", body),
                report_builder=fake_report,
                storage=(None, None),
            )
            self.assertEqual(response["statusCode"], 400, body)

    def test_malformed_json_400(self):
        bad = {"httpMethod": "POST", "path": "/graph", "body": "{not json"}
        response = handler(bad, report_builder=fake_report, storage=(None, None))
        self.assertEqual(response["statusCode"], 400)

    def test_storage_failure_502(self):
        s3 = S3ReportStorage("test-bucket", client=FakeS3(fail=True))
        response = handler(
            event("POST", "/graph", {"tickers": ["AAPL"]}),
            report_builder=fake_report,
            storage=(s3, None),
        )
        self.assertEqual(response["statusCode"], 502)


class AdapterTests(unittest.TestCase):
    def test_s3_round_trip_and_key_validation(self):
        storage = S3ReportStorage("b", client=FakeS3())
        result = storage.put_report("reports/x.json", {"a": 1})
        self.assertEqual(result["key"], "reports/x.json")
        self.assertEqual(storage.get_report("reports/x.json"), {"a": 1})
        with self.assertRaises(StorageError):
            storage.put_report("../escape.json", {})
        with self.assertRaises(StorageError):
            storage.get_report("reports/missing.json")

    def test_dynamo_put_and_neighbours(self):
        storage = DynamoGraphStorage("t", client=FakeDynamo())
        graph = fake_report(["AAPL"], [], 25, 3)["graph"]
        result = storage.put_graph(graph, "run1")
        self.assertEqual(result["items_written"], 2)
        neighbours = storage.neighbours("run1", "company:1")
        self.assertEqual(len(neighbours), 1)
        self.assertEqual(neighbours[0]["relation"], "LISTED_ON")

    def test_storage_from_env_off_by_default(self):
        self.assertEqual(storage_from_env({}), (None, None))

    def test_missing_names_rejected(self):
        with self.assertRaises(StorageError):
            S3ReportStorage("")
        with self.assertRaises(StorageError):
            DynamoGraphStorage("")


if __name__ == "__main__":
    unittest.main()
