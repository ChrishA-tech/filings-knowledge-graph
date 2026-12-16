# Filings Knowledge Graph

A knowledge graph of companies, people, relationships and filing
events, built live from SEC EDGAR structured data. Every node is
keyed by a stable identifier and every edge carries its provenance:
the source URL it came from and, for filing level facts, the
accession number.

Extraction is rule based over structured fields. No language model
is used, and no performance claim is made for one.

## What it builds

| Node kind | Source | Key |
| --- | --- | --- |
| company | submissions JSON | CIK |
| person | Form 4 ownership XML | reporting owner CIK |
| filing_event | submissions recent filings | accession number |
| exchange | submissions JSON | normalised name |
| industry | submissions SIC description | SIC code |
| place | submissions business address | city and state |
| former_name | submissions former names | company CIK plus normalised name |

Relations: `FILED`, `LISTED_ON`, `IN_INDUSTRY`, `LOCATED_IN`,
`FORMERLY_NAMED`, `OFFICER_OF`, `DIRECTOR_OF`,
`TEN_PERCENT_OWNER_OF`, `REPORTING_OWNER_OF` and `REPORTED_IN`.

Graph queries included in the report: neighbours of a company,
shortest path between two companies, degree ranking and a per
company filing event timeline.

## Live sources

Data is fetched at run time, never bundled. There is no fallback
data: if EDGAR cannot be reached, or returns a schema the code does
not recognise, the run fails with a clear error and a nonzero exit
code.

- Ticker to CIK lookup: `https://www.sec.gov/files/company_tickers.json`
- Company facts and recent filings: `https://data.sec.gov/submissions/CIK##########.json`
- Filing documents: `https://www.sec.gov/Archives/edgar/data/...`

Requests carry a descriptive User-Agent header, are spaced out, and
retry a small number of times on rate limit or server errors, in
line with SEC fair access guidance. Each source URL and its
retrieval timestamp are recorded in the report.

## Run it

Python 3.10 or newer. Standard library only, nothing to install.

```bash
PYTHONPATH=src python3 -m filings_knowledge_graph \
  --tickers AAPL,MSFT,JPM \
  --filings-per-company 25 \
  --ownership-per-company 3 \
  --out output/report.json \
  --markdown output/report.md
```

CIKs can be given directly with `--ciks`. An unknown ticker, an
invalid CIK or an unreachable EDGAR exits nonzero with the reason on
stderr.

## Verified run

One live run on 2026-12-16 at 11:28 UTC, with the command above,
made 15 EDGAR requests and produced:

| Measure | Value |
| --- | --- |
| Companies | 3 (Apple Inc., MICROSOFT CORP, JPMORGAN CHASE & CO) |
| Nodes | 104 |
| Edges | 112 |
| Filing events | 78 |
| People | 8 |
| Former names | 7 |
| Officer edges | 6, all 6 with a title as filed |
| Director edges | 3 |
| Source fidelity precision | 112 of 112 edges verified, 1.0 |

Node mix: 3 companies, 78 filing events, 8 people, 7 former names,
3 industries, 3 places and 2 exchanges. Filing form mix: 40 Form 4,
24 Form 424B2, 4 Form 144, 4 Form 8-K, 3 FWP, 1 Form 10-K, 1 Form 3
and 1 Form 25-NSE. The shortest path between Apple and Microsoft in
this graph runs through their shared Nasdaq exchange node. Numbers
will change on later runs because the filings window moves.

## Evaluation

Each extracted edge is checked back against the raw EDGAR payload
named in its provenance. A `FILED` edge must name an accession that
exists in that company submissions payload. An `OFFICER_OF` edge
must match the person CIK and relationship flags in that Form 4
document. This measures faithful copying of structured source
fields. It does not prove EDGAR itself is correct.

A small sample was also checked by hand against the live documents:
the Apple Form 4 for accession 0001140361-26-047716 (reporting
owner, officer flag and title), the Microsoft Form 4 for accession
0000789019-26-000292 and the JPMorgan Chase Form 4 for accession
0001225208-26-008053 (director flag, no officer title element). All
matched the graph.

## Entity resolution checks

- Nodes merge by CIK or accession number, never by name. In the
  verified run there were 16 node merges and 14 suppressed duplicate
  edges, mostly repeated exchange entries for a multi ticker
  company.
- Normalised name collisions across distinct CIK keyed nodes are
  reported. None were found in the verified run.
- Former names that normalise to the current company name are
  flagged, because name only matching would create a false
  duplicate. The verified run flagged APPLE INC for Apple and
  JPMORGAN CHASE & CO for JPMorgan Chase.
- The same ticker appearing for two companies is reported. None was
  found in the verified run.

## Error analysis from the verified run

- Filing form skew: Form 4 accounts for 40 of 78 filing events
  (51.3 percent), because a most recent filings window is dominated
  by whichever form a company files most often. JPMorgan Chase
  contributed mostly 424B2 prospectus filings in its window, and its
  sampled Form 4 documents sat outside the first 25 filings, which
  is why the graph holds 78 filing events rather than 75.
- No missing source fields were counted in this run. Missing fields
  are counted and reported when they occur, never filled in.
- Person names arrive family name first in Form 4 documents and are
  stored as filed. Reordering them would risk corrupting multi part
  names.
- Officer titles are stored verbatim, including truncation present
  in a source document, rather than being completed by guesswork.
- Officer and director status is only as complete as the sampled
  Form 4 filings. Absence from the graph is not evidence that a
  person holds no role at a company.

## Architecture

| Module | Responsibility |
| --- | --- |
| `edgar.py` | Live EDGAR access, fair access pacing, retries, identifier and schema validation |
| `extract.py` | Rule based extraction and entity resolution checks |
| `graph.py` | Nodes, provenance carrying edges, neighbours, path, degree, timeline |
| `evaluate.py` | Source fidelity evaluation, coverage and error analysis |
| `cli.py` | Command line entry point, JSON and Markdown report output |

Design decisions and the challenge pass behind them are recorded in
[DESIGN.md](DESIGN.md).

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

14 tests, all passing, with 86 percent statement coverage of the
source package measured with coverage.py. Test fixtures are tiny,
labelled as fixtures in the test file, and never used as project
data or in reported metrics. CI runs the same test command on every
push and pull request.

## Limitations

- People are extracted only from sampled Form 4 ownership documents,
  3 per company by default. This is a sample of reporting owners,
  not a full officer and director roster.
- Only the most recent filings window is used, so older
  relationships and events are absent.
- Relationships such as auditor, subsidiary and signatory are not
  extracted, because they are not available as reliable structured
  fields in the endpoints used here.
- The graph is held in memory and written as JSON. There is no
  database or query server.
- EDGAR data quality is taken as given. Provenance lets any edge be
  traced back to its source document for checking.

## Licence

MIT. See [LICENSE](LICENSE).
