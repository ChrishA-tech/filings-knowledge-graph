# Design notes

## Draft

Build a small knowledge graph from structured SEC EDGAR fields only.
Companies, exchanges, industries, places, former names and filing
events come from the submissions JSON. People come from Form 4
ownership XML, where the reporting owner name, CIK and relationship
flags are structured. Nodes are keyed by CIK or accession number.
Every edge carries a source URL and, for filing level facts, an
accession number. Queries are neighbours, shortest path, degree and
a per company filing timeline.

## Fresh context challenge

- Names repeat and change, so a name must never be a primary key.
  Former names can normalise to the current name and would create
  false duplicates under name only matching.
- A company with many tickers repeats the same exchange, so edges
  must be deduplicated and the suppression counted, not hidden.
- The most recent filings window is skewed by whichever form a
  company files most often. The report must show the form mix.
- Person names in Form 4 documents are family name first and are
  stored as filed. Reordering risks corrupting multi part names.
- Officer status is only as complete as the sampled Form 4 filings.
  Absence from the graph is not evidence of holding no role.
- Source fidelity checks prove faithful copying of structured
  fields. They do not prove that the source itself is correct, and
  they are not a language model quality score.

## Decisions kept

Standard library only, one graph type, no database, no web layer.
Failures from EDGAR are loud errors with a nonzero exit code. There
is no fallback data.
