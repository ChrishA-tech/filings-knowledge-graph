"""Rule based extraction from structured EDGAR fields.

This is deliberately not a language model. Companies, exchanges,
industries, places, former names and filing events come from the
submissions JSON. People come from Form 4 ownership XML, where the
reporting owner name, CIK and relationship flags are structured
fields. Every extraction records where it came from.
"""

import re
import xml.etree.ElementTree as ET
from collections import defaultdict

from .edgar import EdgarError, validate_cik
from .graph import Graph

SUFFIXES = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "LLC", "PLC", "THE"}


def normalise_name(name):
    """Normalise a name for entity resolution comparison only."""
    text = re.sub(r"[^A-Z0-9 ]", " ", str(name).upper())
    words = [word for word in text.split() if word not in SUFFIXES]
    return " ".join(words)


def company_id(cik):
    return f"company:{validate_cik(cik):010d}"


def person_id(cik):
    return f"person:{validate_cik(cik):010d}"


def filing_id(accession):
    return f"filing:{accession}"


class Extractor:
    def __init__(self):
        self.graph = Graph()
        self.warnings = []
        self.missing_fields = defaultdict(int)

    def _warn(self, message):
        self.warnings.append(message)

    def add_company(self, submissions, source_url, filings_limit):
        cik = validate_cik(submissions["cik"])
        node_id = company_id(cik)
        name = str(submissions.get("name") or "").strip()
        if not name:
            self.missing_fields["company name"] += 1
            raise EdgarError(f"Submissions for CIK {cik} has an empty company name")
        tickers = [str(t) for t in submissions.get("tickers") or []]
        self.graph.add_node(
            node_id,
            "company",
            name,
            {
                "cik": f"{cik:010d}",
                "tickers": tickers,
                "entity_type": submissions.get("entityType") or "",
                "sic": str(submissions.get("sic") or ""),
            },
        )
        for exchange in submissions.get("exchanges") or []:
            if exchange:
                exchange_id = f"exchange:{normalise_name(exchange)}"
                self.graph.add_node(exchange_id, "exchange", str(exchange))
                self.graph.add_edge(node_id, "LISTED_ON", exchange_id, source_url)
        sic_description = str(submissions.get("sicDescription") or "").strip()
        if sic_description:
            industry_id = f"industry:{submissions.get('sic') or normalise_name(sic_description)}"
            self.graph.add_node(
                industry_id, "industry", sic_description, {"sic": str(submissions.get("sic") or "")}
            )
            self.graph.add_edge(node_id, "IN_INDUSTRY", industry_id, source_url)
        else:
            self.missing_fields["sicDescription"] += 1
        business = (submissions.get("addresses") or {}).get("business") or {}
        city = str(business.get("city") or "").strip()
        state = str(business.get("stateOrCountry") or "").strip()
        if city:
            place_id = f"place:{normalise_name(city)}-{normalise_name(state)}"
            self.graph.add_node(place_id, "place", f"{city.title()}, {state}" if state else city.title())
            self.graph.add_edge(node_id, "LOCATED_IN", place_id, source_url)
        else:
            self.missing_fields["business city"] += 1
        for former in submissions.get("formerNames") or []:
            former_name = str(former.get("name") or "").strip()
            if not former_name:
                self.missing_fields["former name"] += 1
                continue
            former_id = f"former_name:{cik:010d}:{normalise_name(former_name)}"
            self.graph.add_node(former_id, "former_name", former_name)
            self.graph.add_edge(
                node_id,
                "FORMERLY_NAMED",
                former_id,
                source_url,
                attributes={"from": former.get("from") or "", "to": former.get("to") or ""},
            )
        recent = submissions["filings"]["recent"]
        rows = list(zip(recent["accessionNumber"], recent["filingDate"], recent["form"], recent["primaryDocument"]))
        for accession, filing_date, form, primary_document in rows[:filings_limit]:
            self.add_filing_event(node_id, accession, filing_date, form, primary_document, source_url)
        return node_id, rows

    def add_filing_event(self, company_node_id, accession, filing_date, form, primary_document, source_url):
        if not accession or not form:
            self.missing_fields["filing accession or form"] += 1
            self._warn(f"Skipped a filing row with missing accession or form for {company_node_id}")
            return None
        node_id = filing_id(accession)
        self.graph.add_node(
            node_id,
            "filing_event",
            f"{form} filed {filing_date}",
            {
                "accession": accession,
                "filing_date": filing_date or "",
                "form": form,
                "primary_document": primary_document or "",
            },
        )
        if not filing_date:
            self.missing_fields["filing date"] += 1
        self.graph.add_edge(company_node_id, "FILED", node_id, source_url, accession=accession)
        return node_id

    def add_ownership_document(self, xml_text, source_url, accession, company_node_id):
        """Extract the reporting owner from one Form 4 ownership document."""
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise EdgarError(f"Ownership document at {source_url} is not valid XML: {exc}") from exc
        owner = root.find("reportingOwner")
        if owner is None:
            self.missing_fields["reportingOwner"] += 1
            self._warn(f"No reportingOwner element in {source_url}")
            return None
        name = _text(owner, "reportingOwnerId/rptOwnerName")
        owner_cik = _text(owner, "reportingOwnerId/rptOwnerCik")
        if not name or not owner_cik:
            self.missing_fields["reporting owner name or CIK"] += 1
            self._warn(f"Reporting owner without a name or CIK in {source_url}")
            return None
        node_id = person_id(owner_cik)
        relationship = owner.find("reportingOwnerRelationship")
        is_officer = _flag(relationship, "isOfficer")
        is_director = _flag(relationship, "isDirector")
        is_ten_percent = _flag(relationship, "isTenPercentOwner")
        title = _text(relationship, "officerTitle") if relationship is not None else ""
        if is_officer and not title:
            self.missing_fields["officer title"] += 1
        self.graph.add_node(node_id, "person", name, {"cik": f"{validate_cik(owner_cik):010d}"})
        if is_officer:
            relation = "OFFICER_OF"
        elif is_director:
            relation = "DIRECTOR_OF"
        elif is_ten_percent:
            relation = "TEN_PERCENT_OWNER_OF"
        else:
            relation = "REPORTING_OWNER_OF"
        self.graph.add_edge(
            node_id,
            relation,
            company_node_id,
            source_url,
            accession=accession,
            attributes={"officer_title": title, "is_director": is_director, "is_officer": is_officer},
        )
        self.graph.add_edge(node_id, "REPORTED_IN", filing_id(accession), source_url, accession=accession)
        issuer_cik = _text(root, "issuer/issuerCik")
        if issuer_cik and company_id(issuer_cik) != company_node_id:
            self._warn(
                f"Issuer CIK mismatch in {source_url}: document says {issuer_cik}, "
                f"submissions company is {company_node_id}"
            )
        return node_id


def _text(parent, path):
    if parent is None:
        return ""
    element = parent.find(path)
    return (element.text or "").strip() if element is not None else ""


def _flag(parent, path):
    return _text(parent, path).lower() in ("true", "1")


def entity_resolution_checks(graph):
    """Checks that surface duplicate and collision risks in the graph."""
    findings = []
    by_normalised_name = defaultdict(list)
    ticker_owners = defaultdict(list)
    for node in graph.nodes.values():
        if node.kind in ("company", "person"):
            by_normalised_name[normalise_name(node.label)].append(node.node_id)
        if node.kind == "company":
            for ticker in node.attributes.get("tickers", []):
                ticker_owners[ticker.upper()].append(node.node_id)
            for alias in node.aliases:
                findings.append(
                    f"Company {node.node_id} also appeared as {alias!r}; kept one node keyed by CIK."
                )
        if node.kind == "person" and node.aliases:
            findings.append(
                f"Person {node.node_id} also appeared as {sorted(node.aliases)}; kept one node keyed by CIK."
            )
    for normalised, ids in sorted(by_normalised_name.items()):
        if len(ids) > 1:
            findings.append(
                f"Normalised name {normalised!r} maps to {len(ids)} distinct CIK keyed nodes: {sorted(ids)}."
            )
    for ticker, owners in sorted(ticker_owners.items()):
        if len(set(owners)) > 1:
            findings.append(f"Ticker {ticker} appears for more than one company: {sorted(set(owners))}.")
    company_names = {
        node.node_id: normalise_name(node.label) for node in graph.nodes.values() if node.kind == "company"
    }
    for edge in graph.edges:
        if edge.relation == "FORMERLY_NAMED":
            former = graph.nodes[edge.target]
            if normalise_name(former.label) == company_names.get(edge.source):
                findings.append(
                    f"Former name {former.label!r} for {edge.source} normalises to the current "
                    "company name, so name only matching would create a false duplicate."
                )
    findings.append(
        f"Node merges by stable id: {graph.merged_nodes}. "
        f"Duplicate edges suppressed: {graph.duplicate_edges_suppressed}."
    )
    return findings
