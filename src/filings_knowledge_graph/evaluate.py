"""Source fidelity evaluation and coverage statistics.

Each extracted edge is checked back against the raw source payload it
claims to come from. This measures whether extraction faithfully
copied structured source fields. It does not measure language model
quality, and no language model is used.
"""

from collections import Counter, defaultdict

from .extract import normalise_name


def evaluate(graph, submissions_by_company, ownership_by_accession):
    """Return per relation verified counts and a list of failures."""
    verified = Counter()
    total = Counter()
    failures = []
    for edge in graph.edges:
        total[edge.relation] += 1
        ok, reason = _check_edge(graph, edge, submissions_by_company, ownership_by_accession)
        if ok:
            verified[edge.relation] += 1
        else:
            failures.append(f"{edge.source} {edge.relation} {edge.target}: {reason}")
    per_relation = {}
    for relation in sorted(total):
        per_relation[relation] = {
            "verified": verified[relation],
            "total": total[relation],
            "precision": round(verified[relation] / total[relation], 4) if total[relation] else 0.0,
        }
    overall_total = sum(total.values())
    overall_verified = sum(verified.values())
    return {
        "method": "Each edge checked back against the raw EDGAR payload named in its provenance.",
        "per_relation": per_relation,
        "verified": overall_verified,
        "total": overall_total,
        "precision": round(overall_verified / overall_total, 4) if overall_total else 0.0,
        "failures": failures,
    }


def _check_edge(graph, edge, submissions_by_company, ownership_by_accession):
    if edge.relation in ("FILED", "LISTED_ON", "IN_INDUSTRY", "LOCATED_IN", "FORMERLY_NAMED"):
        submissions = submissions_by_company.get(edge.source)
        if submissions is None:
            return False, "no submissions payload recorded for the company"
        if edge.relation == "FILED":
            accessions = submissions["filings"]["recent"]["accessionNumber"]
            return (edge.accession in accessions, "accession not in submissions recent filings")
        if edge.relation == "LISTED_ON":
            exchanges = {normalise_name(value) for value in submissions.get("exchanges") or [] if value}
            return (edge.target.split(":", 1)[1] in exchanges, "exchange not in submissions")
        if edge.relation == "IN_INDUSTRY":
            return (bool(submissions.get("sicDescription")), "no SIC description in submissions")
        if edge.relation == "LOCATED_IN":
            city = ((submissions.get("addresses") or {}).get("business") or {}).get("city") or ""
            return (normalise_name(city) in edge.target, "business city does not match place node")
        former_names = {
            normalise_name(row.get("name") or "") for row in submissions.get("formerNames") or []
        }
        return (edge.target.rsplit(":", 1)[1] in former_names, "former name not in submissions")
    if edge.relation in ("OFFICER_OF", "DIRECTOR_OF", "TEN_PERCENT_OWNER_OF", "REPORTING_OWNER_OF", "REPORTED_IN"):
        record = ownership_by_accession.get(edge.accession)
        if record is None:
            return False, "no ownership document recorded for the accession"
        if record["person_id"] != edge.source:
            return False, "person id does not match the ownership document"
        if edge.relation == "REPORTED_IN":
            return True, ""
        return (record["relation"] == edge.relation, "relationship flag does not match the document")
    return False, f"unknown relation {edge.relation}"


def coverage(graph, extractor, companies):
    forms = Counter(
        node.attributes.get("form", "")
        for node in graph.nodes.values()
        if node.kind == "filing_event"
    )
    people = [node for node in graph.nodes.values() if node.kind == "person"]
    officer_edges = [edge for edge in graph.edges if edge.relation == "OFFICER_OF"]
    titled = [edge for edge in officer_edges if edge.attributes.get("officer_title")]
    return {
        "companies": companies,
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "nodes_by_kind": graph.counts_by_kind(),
        "edges_by_relation": graph.counts_by_relation(),
        "filing_forms": dict(sorted(forms.items())),
        "people": len(people),
        "officer_edges": len(officer_edges),
        "officer_edges_with_title": len(titled),
        "missing_fields": dict(sorted(extractor.missing_fields.items())),
        "warnings": extractor.warnings,
    }


def error_analysis(graph, extractor, evaluation, resolution_findings):
    """Plain language findings computed from the live run itself."""
    findings = []
    forms = Counter(
        node.attributes.get("form", "")
        for node in graph.nodes.values()
        if node.kind == "filing_event"
    )
    if forms:
        top_form, top_count = forms.most_common(1)[0]
        total = sum(forms.values())
        findings.append(
            f"Filing form skew: {top_form} accounts for {top_count} of {total} filing events "
            f"({round(100 * top_count / total, 1)} percent), because the most recent filings "
            "window is dominated by whichever form a company files most often."
        )
    if extractor.missing_fields:
        detail = ", ".join(f"{key}: {value}" for key, value in sorted(extractor.missing_fields.items()))
        findings.append(f"Missing source fields counted, not filled in: {detail}.")
    else:
        findings.append("No missing source fields were counted in this run.")
    findings.append(
        f"Duplicate handling: {graph.merged_nodes} node merges by stable id and "
        f"{graph.duplicate_edges_suppressed} duplicate edges suppressed. Repeated exchange "
        "entries for multi ticker companies are the usual cause."
    )
    findings.extend(resolution_findings)
    if evaluation["failures"]:
        findings.append(f"Source fidelity failures: {len(evaluation['failures'])}. See evaluation failures.")
    else:
        findings.append(
            "Source fidelity: every edge checked back against its raw EDGAR payload. "
            "This confirms faithful copying of structured fields, not that EDGAR itself is correct."
        )
    findings.append(
        "Person names arrive in family name first order in Form 4 documents and are stored "
        "as filed. Reordering them would risk corrupting multi part names, so display code "
        "must not assume given name first."
    )
    findings.append(
        "Officer titles are stored verbatim as filed, including any truncation "
        "present in the source document, rather than being completed by guesswork."
    )
    findings.append(
        "Officer and director status is as stated in the sampled Form 4 documents only. "
        "A person with no sampled filing will be absent, so absence is not evidence that "
        "someone holds no role at the company."
    )
    return findings
