"""Command line entry point. Fetches live EDGAR data and writes a report."""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .edgar import EdgarClient, EdgarError, validate_cik, validate_ticker
from .evaluate import coverage, error_analysis, evaluate
from .extract import Extractor, company_id, entity_resolution_checks


def build_report(tickers, ciks, filings_per_company, ownership_per_company, client=None):
    if filings_per_company < 1 or ownership_per_company < 0:
        raise EdgarError("filings per company must be at least 1 and ownership per company at least 0")
    retrieved_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    client = client or EdgarClient()
    resolved = []
    for ticker in tickers:
        resolved.append((validate_ticker(ticker), client.ticker_to_cik(ticker, retrieved_at)))
    for cik in ciks:
        resolved.append(("", validate_cik(cik)))
    if not resolved:
        raise EdgarError("Give at least one ticker or CIK")

    extractor = Extractor()
    submissions_by_company = {}
    ownership_by_accession = {}
    companies = []
    for ticker, cik in resolved:
        source_url, submissions = client.submissions(cik, retrieved_at)
        node_id, rows = extractor.add_company(submissions, source_url, filings_per_company)
        submissions_by_company[node_id] = submissions
        companies.append(
            {"ticker_requested": ticker, "cik": f"{cik:010d}", "name": submissions["name"], "node": node_id}
        )
        taken = 0
        for accession, filing_date, form, primary_document in rows:
            if taken >= ownership_per_company:
                break
            if form != "4":
                continue
            document_url = client.filing_document_url(cik, accession, primary_document)
            xml_text = client.fetch_text(document_url, retrieved_at)
            extractor.add_filing_event(node_id, accession, filing_date, form, primary_document, source_url)
            person = extractor.add_ownership_document(xml_text, document_url, accession, node_id)
            if person is not None:
                relation = next(
                    edge.relation
                    for edge in extractor.graph.edges
                    if edge.source == person and edge.accession == accession and edge.relation != "REPORTED_IN"
                )
                ownership_by_accession[accession] = {"person_id": person, "relation": relation}
            taken += 1

    graph = extractor.graph
    evaluation = evaluate(graph, submissions_by_company, ownership_by_accession)
    resolution = entity_resolution_checks(graph)
    degree = graph.degree()
    top_degree = [
        {"node": node_id, "label": graph.nodes[node_id].label, "degree": count}
        for node_id, count in list(degree.items())[:10]
    ]
    company_ids = [company["node"] for company in companies]
    example_path = []
    if len(company_ids) >= 2:
        example_path = graph.shortest_path(company_ids[0], company_ids[1])
    return {
        "generated_at": retrieved_at,
        "sources": client.sources,
        "requests_made": client.requests_made,
        "parameters": {
            "tickers": tickers,
            "ciks": [str(cik) for cik in ciks],
            "filings_per_company": filings_per_company,
            "ownership_per_company": ownership_per_company,
        },
        "companies": companies,
        "coverage": coverage(graph, extractor, len(companies)),
        "evaluation": evaluation,
        "entity_resolution": resolution,
        "error_analysis": error_analysis(graph, extractor, evaluation, resolution),
        "queries": {
            "top_degree_nodes": top_degree,
            "example_shortest_path": example_path,
            "timelines": {node_id: graph.timeline(node_id) for node_id in company_ids},
            "neighbours_of_first_company": graph.neighbours(company_ids[0]) if company_ids else [],
        },
        "graph": graph.to_dict(),
    }


def render_markdown(report):
    cov = report["coverage"]
    ev = report["evaluation"]
    lines = [
        "# Filings knowledge graph report",
        "",
        f"Generated at {report['generated_at']} from live SEC EDGAR data.",
        f"Requests made: {report['requests_made']}.",
        "",
        "## Companies",
        "",
        "| Ticker requested | CIK | Name |",
        "| --- | --- | --- |",
    ]
    for company in report["companies"]:
        lines.append(f"| {company['ticker_requested'] or 'not given'} | {company['cik']} | {company['name']} |")
    lines += [
        "",
        "## Coverage",
        "",
        f"- Nodes: {cov['nodes']} ({cov['nodes_by_kind']})",
        f"- Edges: {cov['edges']} ({cov['edges_by_relation']})",
        f"- Filing forms: {cov['filing_forms']}",
        f"- People: {cov['people']}. Officer edges: {cov['officer_edges']}, "
        f"with a title: {cov['officer_edges_with_title']}.",
        f"- Missing fields: {cov['missing_fields'] or 'none counted'}",
        "",
        "## Evaluation",
        "",
        f"Source fidelity precision: {ev['verified']} of {ev['total']} edges verified "
        f"({ev['precision']}). {ev['method']}",
        "",
        "| Relation | Verified | Total | Precision |",
        "| --- | --- | --- | --- |",
    ]
    for relation, row in ev["per_relation"].items():
        lines.append(f"| {relation} | {row['verified']} | {row['total']} | {row['precision']} |")
    lines += ["", "## Error analysis", ""]
    lines += [f"- {finding}" for finding in report["error_analysis"]]
    lines += ["", "## Sources", ""]
    lines += [f"- {source['url']} retrieved at {source['retrieved_at']}" for source in report["sources"]]
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build a knowledge graph from live SEC EDGAR filings.")
    parser.add_argument("--tickers", default="AAPL,MSFT,JPM", help="Comma separated tickers")
    parser.add_argument("--ciks", default="", help="Comma separated CIK numbers")
    parser.add_argument("--filings-per-company", type=int, default=25)
    parser.add_argument("--ownership-per-company", type=int, default=3)
    parser.add_argument("--out", default="output/report.json")
    parser.add_argument("--markdown", default="output/report.md")
    args = parser.parse_args(argv)
    tickers = [item.strip() for item in args.tickers.split(",") if item.strip()]
    ciks = [item.strip() for item in args.ciks.split(",") if item.strip()]
    try:
        report = build_report(tickers, ciks, args.filings_per_company, args.ownership_per_company)
    except EdgarError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out_path = Path(args.out)
    markdown_path = Path(args.markdown)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    cov = report["coverage"]
    print(
        f"companies={len(report['companies'])} nodes={cov['nodes']} edges={cov['edges']} "
        f"people={cov['people']} precision={report['evaluation']['precision']} "
        f"requests={report['requests_made']}"
    )
    print(f"wrote {out_path} and {markdown_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
