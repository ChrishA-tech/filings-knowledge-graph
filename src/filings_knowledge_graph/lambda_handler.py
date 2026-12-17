"""AWS Lambda handler with API Gateway style routing.

Routes:
  GET  /health   service status, no EDGAR call, no storage call
  POST /graph    build a graph from live SEC EDGAR data

The live EDGAR path is the same build_report the CLI uses. Storage
is optional and environment driven: REPORT_BUCKET stores the report
JSON in S3, GRAPH_TABLE stores nodes and edges in DynamoDB. With
neither set, the report is returned in the response body only.

Request caps are cost and fair access guardrails: at most 5
companies, at most 25 filings and 5 ownership documents per
company. Errors return JSON with a status code and a plain reason,
never a stack trace.
"""

import json
import os
import re
import uuid

from .aws_adapters import StorageError, storage_from_env
from .cli import build_report
from .edgar import EdgarError

MAX_COMPANIES = 5
MAX_FILINGS_PER_COMPANY = 25
MAX_OWNERSHIP_PER_COMPANY = 5
_TICKER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9.\-]{0,9}$")


def _response(status, payload):
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(payload, sort_keys=True),
    }


def _parse_body(event):
    body = event.get("body")
    if body is None or body == "":
        return {}
    if event.get("isBase64Encoded"):
        raise EdgarError("base64 encoded bodies are not accepted; send plain JSON")
    try:
        parsed = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise EdgarError("request body must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise EdgarError("request body must be a JSON object")
    return parsed


def _validate_request(payload):
    tickers = payload.get("tickers", [])
    ciks = payload.get("ciks", [])
    filings = payload.get("filings_per_company", 25)
    ownership = payload.get("ownership_per_company", 3)
    if not isinstance(tickers, list) or not all(isinstance(t, str) for t in tickers):
        raise EdgarError("tickers must be a list of strings")
    if not isinstance(ciks, list) or not all(isinstance(c, (str, int)) for c in ciks):
        raise EdgarError("ciks must be a list of strings or integers")
    tickers = [t.strip().upper() for t in tickers if t.strip()]
    for ticker in tickers:
        if not _TICKER_RE.match(ticker):
            raise EdgarError(f"invalid ticker: {ticker}")
    if not tickers and not ciks:
        raise EdgarError("give at least one ticker or CIK")
    if len(tickers) + len(ciks) > MAX_COMPANIES:
        raise EdgarError(f"at most {MAX_COMPANIES} companies per request")
    if not isinstance(filings, int) or isinstance(filings, bool):
        raise EdgarError("filings_per_company must be an integer")
    if not isinstance(ownership, int) or isinstance(ownership, bool):
        raise EdgarError("ownership_per_company must be an integer")
    if filings < 1 or filings > MAX_FILINGS_PER_COMPANY:
        raise EdgarError(f"filings_per_company must be between 1 and {MAX_FILINGS_PER_COMPANY}")
    if ownership < 0 or ownership > MAX_OWNERSHIP_PER_COMPANY:
        raise EdgarError(
            f"ownership_per_company must be between 0 and {MAX_OWNERSHIP_PER_COMPANY}"
        )
    return tickers, ciks, filings, ownership


def handler(event, context=None, report_builder=None, storage=None):
    """Lambda entry point. report_builder and storage are test seams."""
    event = event or {}
    method = (
        event.get("requestContext", {}).get("http", {}).get("method")
        or event.get("httpMethod")
        or "GET"
    ).upper()
    path = event.get("rawPath") or event.get("path") or "/"

    try:
        if method == "GET" and path.rstrip("/") in ("", "/health"):
            return _response(
                200,
                {
                    "status": "ok",
                    "service": "filings-knowledge-graph",
                    "storage": {
                        "s3_reports": bool(os.environ.get("REPORT_BUCKET")),
                        "dynamodb_graph": bool(os.environ.get("GRAPH_TABLE")),
                    },
                },
            )
        if method == "POST" and path.rstrip("/") == "/graph":
            tickers, ciks, filings, ownership = _validate_request(_parse_body(event))
            builder = report_builder or build_report
            report = builder(tickers, ciks, filings, ownership)
            run_id = uuid.uuid4().hex[:16]
            stored = {}
            s3_storage, dynamo_storage = storage if storage is not None else storage_from_env()
            if s3_storage is not None:
                stored["s3"] = s3_storage.put_report(f"reports/{run_id}.json", report)
            if dynamo_storage is not None:
                stored["dynamodb"] = dynamo_storage.put_graph(report["graph"], run_id)
            return _response(200, {"run_id": run_id, "stored": stored, "report": report})
        return _response(404, {"error": f"no route for {method} {path}"})
    except EdgarError as exc:
        return _response(400, {"error": str(exc)})
    except StorageError as exc:
        return _response(502, {"error": f"storage failure: {exc}"})
    except Exception:
        return _response(500, {"error": "internal error; see function logs"})
