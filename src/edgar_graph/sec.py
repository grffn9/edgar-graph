"""Polite access to sec.gov: a declared User-Agent, throttling, and quarterly downloads."""

import gzip
import http.client
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

USER_AGENT_ENV = "EDGAR_USER_AGENT"
DATASET_PAGE = "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets"
# The SEC moved newer quarters to a new folder in 2026, so the link is looked up on the
# data-set page first, falling back to both folders seen so far.
KNOWN_FOLDERS = (
    "https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/",
    "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/",
)


@dataclass(frozen=True)
class Dataset:
    """A family of quarterly zips: the page that lists them, their folders and file names."""

    page: str
    folders: tuple[str, ...]
    suffix: str
    label: str


INSIDERS = Dataset(DATASET_PAGE, KNOWN_FOLDERS, "form345", "insider data")
SUBMISSIONS_URL = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"
COMPANYFACTS_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
MIN_INTERVAL = 0.15  # seconds between requests: under 7 a second; the SEC allows 10

_QUARTER = re.compile(r"^(\d{4})q([1-4])$")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class SecError(Exception):
    """A problem reaching sec.gov, worded for the person running the tool."""


class NotFound(SecError):
    """sec.gov answered 404."""


def parse_quarter(text: str) -> str:
    """'2026Q3' -> '2026q3'. Rejects anything that isn't a quarter the data sets could have."""
    quarter = text.strip().lower()
    match = _QUARTER.match(quarter)
    if not match or int(match.group(1)) < 2006:
        raise ValueError(f"'{text}' is not a quarter like 2026q3 (the data sets start at 2006q1)")
    return quarter


def user_agent(explicit: str | None = None) -> str:
    """The SEC asks every automated client to identify itself with a name and contact email."""
    value = (explicit or os.environ.get(USER_AGENT_ENV, "")).strip()
    if not value:
        raise SecError(
            f'Set {USER_AGENT_ENV} to your name and email, e.g. "Jane Doe jane@example.com". '
            "The SEC requires a contact in the User-Agent of automated requests."
        )
    if not _EMAIL.search(value):
        raise SecError(f'{USER_AGENT_ENV} needs a contact email, e.g. "Jane Doe jane@example.com".')
    if "you@example.com" in value.lower():
        raise SecError(f"{USER_AGENT_ENV} is still the .env.example placeholder. Use your own.")
    return value


class SecClient:
    """GETs from sec.gov with a declared User-Agent, spacing requests out."""

    def __init__(
        self,
        agent: str,
        min_interval: float = MIN_INTERVAL,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> None:
        self.agent = agent
        self.min_interval = min_interval
        self._open = opener
        self._last = float("-inf")

    def get(self, url: str, sink: BinaryIO | None = None) -> bytes:
        """Fetch a page. With a sink, stream it there instead, for files too big for memory."""
        wait = self._last + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        encoding = "identity" if sink else "gzip"
        request = urllib.request.Request(
            url, headers={"User-Agent": self.agent, "Accept-Encoding": encoding}
        )
        try:
            with self._open(request, timeout=120) as response:
                if sink:
                    _stream(response, sink, url)
                    return b""
                body = response.read()
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    body = gzip.decompress(body)
                return body
        except urllib.error.HTTPError as err:
            if err.code == 404:
                raise NotFound(f"{url} was not found on sec.gov") from err
            if err.code in (403, 429):
                raise SecError(
                    f"sec.gov refused the request (HTTP {err.code}). Check that {USER_AGENT_ENV} "
                    "holds a real name and email. After many requests, wait 10 minutes."
                ) from err
            raise SecError(f"sec.gov returned HTTP {err.code} for {url}") from err
        except urllib.error.URLError as err:
            raise SecError(f"Could not reach sec.gov: {err.reason}") from err
        except (OSError, http.client.HTTPException, EOFError, zlib.error) as err:
            raise SecError(f"The connection to sec.gov broke ({type(err).__name__})") from err
        finally:
            self._last = time.monotonic()


def text(body: bytes) -> str:
    """Decode an EDGAR text file. Some index files are served as .gz; older text is Latin-1."""
    if body.startswith(b"\x1f\x8b"):
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError, zlib.error) as err:
            raise SecError("sec.gov sent a damaged .gz file") from err
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("latin-1")


def _stream(response: Any, sink: BinaryIO, url: str) -> None:
    start = sink.tell()
    shutil.copyfileobj(response, sink, 1024 * 1024)
    expected = response.headers.get("Content-Length")
    if expected and sink.tell() - start != int(expected):
        raise SecError(f"The download of {url} was cut short. Try again")


def find_zip_link(html: str, quarter: str, suffix: str = INSIDERS.suffix) -> str | None:
    """Pull a quarter's zip link out of an SEC data-set page (a few end in a number: _d_0.zip)."""
    name = rf"{re.escape(quarter)}_{re.escape(suffix)}(?:_\d+)?\.zip"
    match = re.search(rf'href="([^"]*/{name})"', html, re.IGNORECASE)
    if not match:
        return None
    link = match.group(1)
    return link if link.startswith("http") else "https://www.sec.gov" + link


def candidate_urls(client: SecClient, quarter: str, dataset: Dataset = INSIDERS) -> list[str]:
    try:
        page = client.get(dataset.page).decode("utf-8", errors="replace")
    except NotFound:
        page = ""
    found = find_zip_link(page, quarter, dataset.suffix)
    urls = [found] if found else []
    urls += [f"{folder}{quarter}_{dataset.suffix}.zip" for folder in dataset.folders]
    return list(dict.fromkeys(urls))


def download_quarter(
    client: SecClient, quarter: str, dest_dir: Path, dataset: Dataset = INSIDERS
) -> Path:
    """Download one quarter's zip into dest_dir. Later calls reuse the file."""
    dest = dest_dir / f"{quarter}_{dataset.suffix}.zip"
    if dest.exists():
        return dest
    for url in candidate_urls(client, quarter, dataset):
        try:
            body = client.get(url)
        except NotFound:
            continue
        if not body.startswith(b"PK"):
            raise SecError(f"sec.gov sent something other than a zip file for {url}")
        dest_dir.mkdir(parents=True, exist_ok=True)
        partial = dest.with_suffix(".part")
        partial.write_bytes(body)
        partial.replace(dest)
        return dest
    raise SecError(
        f"The SEC hasn't published {quarter} {dataset.label} yet. "
        f"Published quarters are listed at {dataset.page}"
    )


def download_submissions(client: SecClient, dest_dir: Path) -> Path:
    """Download tonight's submissions.zip (over 1 GB), replacing any earlier one when complete."""
    return download_bulk(client, SUBMISSIONS_URL, dest_dir)


def download_bulk(client: SecClient, url: str, dest_dir: Path) -> Path:
    """Stream a nightly bulk zip to dest_dir, replacing any earlier one when complete."""
    dest = dest_dir / url.rpartition("/")[2]
    dest_dir.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(".part")
    try:
        with partial.open("w+b") as file:
            client.get(url, sink=file)
            file.seek(0)
            if file.read(2) != b"PK":
                raise SecError(f"sec.gov sent something other than a zip file for {url}")
        partial.replace(dest)
    finally:
        partial.unlink(missing_ok=True)
    return dest
