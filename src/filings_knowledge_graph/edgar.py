"""Live SEC EDGAR access with fair access behaviour.

Sources used:
- https://www.sec.gov/files/company_tickers.json for ticker to CIK lookup
- https://data.sec.gov/submissions/CIK##########.json for company facts
  and the recent filings list
- https://www.sec.gov/Archives/edgar/data/... for filing documents

Requests carry a descriptive User-Agent, are spaced out, and fail
loudly. There is no fallback data anywhere in this project.
"""

import json
import time
import urllib.error
import urllib.request

USER_AGENT = "filings-knowledge-graph/0.1 (research project; contact chrish@example.com)"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"


class EdgarError(RuntimeError):
    """Raised when live EDGAR data cannot be fetched or trusted."""


class EdgarClient:
    def __init__(self, pause_seconds=0.2, timeout=30, opener=None, sleeper=time.sleep):
        self.pause_seconds = pause_seconds
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen
        self.sleeper = sleeper
        self.requests_made = 0
        self.sources = []

    def _fetch(self, url, retrieved_at):
        last_error = None
        for attempt in range(3):
            request = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/xml"}
            )
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    body = response.read()
                    status = getattr(response, "status", 200)
                if status != 200:
                    raise EdgarError(f"EDGAR returned HTTP {status} for {url}")
                self.requests_made += 1
                self.sources.append({"url": url, "retrieved_at": retrieved_at})
                self.sleeper(self.pause_seconds)
                return body
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code in (403, 404):
                    raise EdgarError(
                        f"EDGAR returned HTTP {exc.code} for {url}. "
                        "Check the identifier and the User-Agent header."
                    ) from exc
                if exc.code == 429 or exc.code >= 500:
                    self.sleeper(1.0 * (attempt + 1))
                    continue
                raise EdgarError(f"EDGAR returned HTTP {exc.code} for {url}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last_error = exc
                self.sleeper(1.0 * (attempt + 1))
        raise EdgarError(f"Could not fetch {url} after retries: {last_error}")

    def fetch_json(self, url, retrieved_at):
        body = self._fetch(url, retrieved_at)
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise EdgarError(f"EDGAR returned invalid JSON for {url}: {exc}") from exc

    def fetch_text(self, url, retrieved_at):
        body = self._fetch(url, retrieved_at)
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise EdgarError(f"EDGAR document at {url} is not UTF-8 text: {exc}") from exc

    def ticker_to_cik(self, ticker, retrieved_at):
        ticker = validate_ticker(ticker)
        data = self.fetch_json(TICKERS_URL, retrieved_at)
        if not isinstance(data, dict):
            raise EdgarError("company_tickers.json schema drift: expected a JSON object")
        for row in data.values():
            if isinstance(row, dict) and str(row.get("ticker", "")).upper() == ticker:
                return validate_cik(row.get("cik_str"))
        raise EdgarError(f"Ticker {ticker} was not found in the live EDGAR ticker list")

    def submissions(self, cik, retrieved_at):
        cik = validate_cik(cik)
        url = SUBMISSIONS_URL.format(cik=cik)
        data = self.fetch_json(url, retrieved_at)
        validate_submissions(data, url)
        return url, data

    def filing_document_url(self, cik, accession, primary_document):
        document = str(primary_document).split("/")[-1]
        if not document:
            raise EdgarError(f"Filing {accession} has no primary document name")
        return ARCHIVES_URL.format(
            cik=validate_cik(cik), accession=str(accession).replace("-", ""), document=document
        )


def validate_ticker(ticker):
    value = str(ticker).strip().upper()
    if not value or len(value) > 12 or not all(ch.isalnum() or ch in ".-" for ch in value):
        raise EdgarError(f"Invalid ticker: {ticker!r}")
    return value


def validate_cik(cik):
    text = str(cik).strip()
    if not text.isdigit() or int(text) <= 0 or len(text) > 10:
        raise EdgarError(f"Invalid CIK: {cik!r}. A CIK is a positive number of up to 10 digits.")
    return int(text)


def validate_submissions(data, url):
    if not isinstance(data, dict):
        raise EdgarError(f"Submissions schema drift at {url}: expected a JSON object")
    for key in ("cik", "name", "tickers", "filings"):
        if key not in data:
            raise EdgarError(f"Submissions schema drift at {url}: missing field {key!r}")
    recent = data.get("filings", {}).get("recent")
    if not isinstance(recent, dict):
        raise EdgarError(f"Submissions schema drift at {url}: filings.recent is missing")
    lengths = {len(value) for value in recent.values() if isinstance(value, list)}
    if len(lengths) > 1:
        raise EdgarError(
            f"Submissions schema drift at {url}: recent filing arrays have different lengths {sorted(lengths)}"
        )
    for key in ("accessionNumber", "filingDate", "form", "primaryDocument"):
        if key not in recent:
            raise EdgarError(f"Submissions schema drift at {url}: recent filings missing {key!r}")
