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
| `lambda_handler.py` | Lambda entry point, API Gateway style routing, request caps, JSON errors |
| `aws_adapters.py` | Optional S3 report storage and DynamoDB graph storage, lazy boto3 |

Design decisions and the challenge pass behind them are recorded in
[DESIGN.md](DESIGN.md).

## AWS-ready architecture

This repository is AWS-ready. It is not deployed, and no AWS
account was used to build or test this layer. Local tests use fake
AWS clients labelled test-only in `tests/test_aws_ready.py`. The
live SEC EDGAR data path is unchanged: the Lambda handler calls the
same `build_report` as the CLI, so a deployed run fetches EDGAR at
request time with the same pacing, validation and provenance.

| Piece | Choice | Why |
| --- | --- | --- |
| Compute | Lambda, Python 3.12, 512 MB, 60 second timeout | One request builds one graph, no server to run |
| API | API Gateway HTTP API, throttled at 2 requests per second, burst 5 | Simple routes, built in cost guardrail |
| Report storage | S3, encrypted, public access blocked, reports expire after 90 days | Report JSON is a document, not a query target |
| Graph storage | DynamoDB on demand, single table, pk run plus node, sk NODE or EDGE | Neighbours of one node in one query |
| Infrastructure | AWS SAM template, `template.yaml` | Smallest template that names every resource |
| Container | `Dockerfile` on the Lambda Python base image | Same handler, container deployment option |
| Logs | CloudWatch log group, 14 day retention | Bounded log cost |

Routes: `GET /health` returns status without calling EDGAR or
storage. `POST /graph` accepts JSON such as
`{"tickers": ["AAPL", "MSFT"], "filings_per_company": 25}` and
returns the report, plus storage receipts when `REPORT_BUCKET`
and `GRAPH_TABLE` are set. Request caps are cost and fair access
guardrails: at most 5 companies, 25 filings and 5 ownership
documents per company. Invalid input returns 400, storage failure
502, unknown route 404, always as JSON without a stack trace.

Deployment steps, for your own AWS account only:

1. Set an AWS Budgets alarm first. Nothing here needs spend to
   evaluate locally.
2. Install the AWS SAM CLI and configure credentials outside this
   repository. No credentials belong in code or template files.
3. Run `sam build` then `sam deploy --guided` and review every
   resource before confirming.
4. Call `GET /health`, then one small `POST /graph`, and check the
   S3 report, DynamoDB items and CloudWatch logs.
5. Delete the stack with `sam delete` when finished evaluating.

Cost guardrails in the template: API throttling, request caps in
the handler, DynamoDB on demand billing, S3 lifecycle expiry, log
retention, and least privilege policies scoped to the one bucket
and one table. These bound cost, they do not make it zero: Lambda,
API Gateway, S3, DynamoDB and CloudWatch can all bill beyond free
tier allowances, so the budget alarm in step 1 matters.

Error analysis for this layer: the main risks are a slow EDGAR
response hitting the 60 second Lambda timeout on a 5 company
request, DynamoDB item writes being one call per node and edge
(216 calls for the verified run size, fine at this scale, batch
writes are the next step if company count grows), and report JSON
size in the API response for large graphs, which is why S3 storage
exists. None of these were measured on AWS, because nothing was
deployed; they are stated as design limits, not results.

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

25 tests, all passing: 14 core tests plus 11 AWS layer tests with
fake AWS clients. The core package measured 86 percent statement
coverage with coverage.py before the AWS layer was added; coverage
was not remeasured for the AWS layer in the environment where it
was built, so no new coverage figure is claimed. Test fixtures are
tiny, labelled as fixtures or test-only in the test files, and
never used as project data or in reported metrics. CI runs the
tests, checks the SAM template parses, and builds the Lambda
container image on every push and pull request.

## Limitations

- People are extracted only from sampled Form 4 ownership documents,
  3 per company by default. This is a sample of reporting owners,
  not a full officer and director roster.
- Only the most recent filings window is used, so older
  relationships and events are absent.
- Relationships such as auditor, subsidiary and signatory are not
  extracted, because they are not available as reliable structured
  fields in the endpoints used here.
- The graph is held in memory and written as JSON. The AWS layer
  can store it in DynamoDB, but there is no deployed query server
  and nothing in this repository has been deployed to AWS.
- The AWS layer is untested against real AWS services. Adapters
  are verified against fake clients only, and the container image
  build is verified in CI, not by a deployed invocation.
- EDGAR data quality is taken as given. Provenance lets any edge be
  traced back to its source document for checking.

## Licence

MIT. See [LICENSE](LICENSE).
