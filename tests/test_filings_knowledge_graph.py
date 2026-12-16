"""Tests. Fixtures below are tiny labelled test fixtures only.

They exist to exercise parsing and graph logic. They are never used
as project data and never contribute to reported metrics, which come
only from live EDGAR runs.
"""

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from filings_knowledge_graph.cli import build_report, main, render_markdown
from filings_knowledge_graph.edgar import EdgarClient, EdgarError, validate_cik, validate_ticker
from filings_knowledge_graph.evaluate import evaluate
from filings_knowledge_graph.extract import Extractor, entity_resolution_checks, normalise_name
from filings_knowledge_graph.graph import Graph

# Tiny labelled test fixture, shaped like a submissions payload.
FIXTURE_SUBMISSIONS = {
    "cik": "0000000001",
    "name": "Fixture Corp",
    "tickers": ["FIX"],
    "exchanges": ["Nasdaq", "Nasdaq"],
    "sic": "1234",
    "sicDescription": "Fixture Industry",
    "entityType": "operating",
    "formerNames": [{"name": "FIXTURE CORP", "from": "2000-01-01", "to": "2001-01-01"}],
    "addresses": {"business": {"city": "TESTVILLE", "stateOrCountry": "CA"}},
    "filings": {
        "recent": {
            "accessionNumber": ["0000000001-26-000001", "0000000001-26-000002"],
            "filingDate": ["2026-01-02", "2026-01-01"],
            "form": ["4", "10-K"],
            "primaryDocument": ["xslF345X06/form4.xml", "fixture-10k.htm"],
        }
    },
}

# Tiny labelled test fixture, shaped like a Form 4 ownership document.
FIXTURE_FORM4 = """<?xml version="1.0"?>
<ownershipDocument>
  <issuer><issuerCik>0000000001</issuerCik><issuerName>Fixture Corp</issuerName></issuer>
  <reportingOwner>
    <reportingOwnerId>
      <rptOwnerCik>0000000002</rptOwnerCik>
      <rptOwnerName>Example Jane</rptOwnerName>
    </reportingOwnerId>
    <reportingOwnerRelationship>
      <isDirector>false</isDirector>
      <isOfficer>true</isOfficer>
      <isTenPercentOwner>false</isTenPercentOwner>
      <officerTitle>Chief Fixture Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
</ownershipDocument>
"""


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def fake_client():
    def opener(request, timeout=None):
        url = request.full_url
        if url.endswith("company_tickers.json"):
            payload = {"0": {"cik_str": 1, "ticker": "FIX", "title": "Fixture Corp"}}
            return FakeResponse(json.dumps(payload).encode())
        if "submissions" in url:
            return FakeResponse(json.dumps(FIXTURE_SUBMISSIONS).encode())
        return FakeResponse(FIXTURE_FORM4.encode())

    return EdgarClient(pause_seconds=0, opener=opener, sleeper=lambda seconds: None)


class ValidationTests(unittest.TestCase):
    def test_validate_cik_pads_nothing_and_rejects_bad_values(self):
        self.assertEqual(validate_cik("0000320193"), 320193)
        for bad in ("", "abc", "0", "-1", "12345678901"):
            with self.assertRaises(EdgarError):
                validate_cik(bad)

    def test_validate_ticker(self):
        self.assertEqual(validate_ticker(" aapl "), "AAPL")
        for bad in ("", "bad ticker!", "toolongtickerx"):
            with self.assertRaises(EdgarError):
                validate_ticker(bad)


class GraphTests(unittest.TestCase):
    def test_merge_dedupe_neighbours_path_degree_timeline(self):
        graph = Graph()
        graph.add_node("company:1", "company", "One")
        graph.add_node("company:1", "company", "One Alias")
        graph.add_node("filing:a", "filing_event", "4", {"filing_date": "2026-01-02", "form": "4", "accession": "a"})
        graph.add_node("exchange:x", "exchange", "X")
        graph.add_edge("company:1", "FILED", "filing:a", "https://example.test", accession="a")
        graph.add_edge("company:1", "FILED", "filing:a", "https://example.test", accession="a")
        graph.add_edge("company:1", "LISTED_ON", "exchange:x", "https://example.test")
        self.assertEqual(graph.merged_nodes, 1)
        self.assertEqual(graph.duplicate_edges_suppressed, 1)
        self.assertIn("One Alias", graph.nodes["company:1"].aliases)
        self.assertEqual(len(graph.neighbours("company:1")), 2)
        self.assertEqual(graph.shortest_path("filing:a", "exchange:x"), ["filing:a", "company:1", "exchange:x"])
        self.assertEqual(graph.shortest_path("filing:a", "missing"), [])
        self.assertEqual(graph.degree()["company:1"], 2)
        self.assertEqual(graph.timeline("company:1")[0]["form"], "4")
        self.assertEqual(graph.counts_by_kind()["company"], 1)
        self.assertEqual(graph.counts_by_relation()["FILED"], 1)


class ExtractTests(unittest.TestCase):
    def test_normalise_name(self):
        self.assertEqual(normalise_name("JPMORGAN CHASE & CO"), "JPMORGAN CHASE")
        self.assertEqual(normalise_name("Apple Inc."), "APPLE")

    def test_extract_company_and_person(self):
        extractor = Extractor()
        node_id, rows = extractor.add_company(FIXTURE_SUBMISSIONS, "https://example.test/sub", 2)
        person = extractor.add_ownership_document(
            FIXTURE_FORM4, "https://example.test/form4.xml", rows[0][0], node_id
        )
        graph = extractor.graph
        self.assertEqual(person, "person:0000000002")
        relations = graph.counts_by_relation()
        self.assertEqual(relations["OFFICER_OF"], 1)
        self.assertEqual(relations["REPORTED_IN"], 1)
        self.assertEqual(relations["LISTED_ON"], 1)
        self.assertEqual(graph.duplicate_edges_suppressed, 1)
        officer = [edge for edge in graph.edges if edge.relation == "OFFICER_OF"][0]
        self.assertEqual(officer.attributes["officer_title"], "Chief Fixture Officer")
        self.assertEqual(officer.accession, rows[0][0])

    def test_entity_resolution_flags_former_name_collision(self):
        extractor = Extractor()
        extractor.add_company(FIXTURE_SUBMISSIONS, "https://example.test/sub", 1)
        findings = entity_resolution_checks(extractor.graph)
        self.assertTrue(any("false duplicate" in finding for finding in findings))

    def test_bad_xml_is_loud(self):
        extractor = Extractor()
        with self.assertRaises(EdgarError):
            extractor.add_ownership_document("<broken", "https://example.test/x", "a", "company:1")

    def test_evaluation_verifies_edges(self):
        extractor = Extractor()
        node_id, rows = extractor.add_company(FIXTURE_SUBMISSIONS, "https://example.test/sub", 2)
        person = extractor.add_ownership_document(
            FIXTURE_FORM4, "https://example.test/form4.xml", rows[0][0], node_id
        )
        result = evaluate(
            extractor.graph,
            {node_id: FIXTURE_SUBMISSIONS},
            {rows[0][0]: {"person_id": person, "relation": "OFFICER_OF"}},
        )
        self.assertEqual(result["precision"], 1.0)
        self.assertEqual(result["failures"], [])


class EdgarClientTests(unittest.TestCase):
    def test_ticker_lookup_and_unknown_ticker(self):
        client = fake_client()
        self.assertEqual(client.ticker_to_cik("FIX", "2026-01-01T00:00:00Z"), 1)
        with self.assertRaises(EdgarError):
            client.ticker_to_cik("NOPE", "2026-01-01T00:00:00Z")

    def test_http_404_is_loud_and_not_retried_forever(self):
        def opener(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 404, "not found", None, None)

        client = EdgarClient(pause_seconds=0, opener=opener, sleeper=lambda seconds: None)
        with self.assertRaises(EdgarError):
            client.fetch_json("https://example.test/missing", "2026-01-01T00:00:00Z")

    def test_invalid_json_is_loud(self):
        client = EdgarClient(
            pause_seconds=0,
            opener=lambda request, timeout=None: FakeResponse(b"not json"),
            sleeper=lambda seconds: None,
        )
        with self.assertRaises(EdgarError):
            client.fetch_json("https://example.test/bad", "2026-01-01T00:00:00Z")

    def test_filing_document_url_strips_style_folder(self):
        client = fake_client()
        url = client.filing_document_url(320193, "0001140361-26-047716", "xslF345X06/form4.xml")
        self.assertEqual(
            url,
            "https://www.sec.gov/Archives/edgar/data/320193/000114036126047716/form4.xml",
        )


class ReportTests(unittest.TestCase):
    def test_build_report_with_fake_transport(self):
        report = build_report(["FIX"], [], 2, 1, client=fake_client())
        self.assertEqual(report["coverage"]["companies"], 1)
        self.assertEqual(report["coverage"]["people"], 1)
        self.assertEqual(report["evaluation"]["precision"], 1.0)
        self.assertTrue(report["sources"])
        markdown = render_markdown(report)
        self.assertIn("Source fidelity precision", markdown)

    def test_invalid_input_exits_nonzero(self):
        self.assertEqual(main(["--tickers", "bad ticker!"]), 2)
        self.assertEqual(main(["--tickers", "", "--ciks", "abc"]), 2)


if __name__ == "__main__":
    unittest.main()
