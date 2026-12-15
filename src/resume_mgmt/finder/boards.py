"""Fetch postings from public job-board APIs and normalize them.

Each board is one company's public job listing. These APIs are unauthenticated
JSON endpoints that return the full description, so nothing is scraped:

- Greenhouse: https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true
- Lever:      https://api.lever.co/v0/postings/{board}?mode=json
- Ashby:      https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true

Everything a board returns is untrusted text from the internet. It is only
ever stored as data (a posting body), never acted on.
"""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote

from ..models import Ats, PostingMeta, WatchEntry
from .markdown import html_to_markdown

USER_AGENT = "resume-mgmt-job-finder"  # generic on purpose: nothing that identifies the owner
TIMEOUT = 30

GetJson = Callable[[str], Any]


class BoardError(Exception):
    """A board could not be fetched or read."""


def http_get_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # only the https URLs in BOARDS
            return json.load(resp)
    except urllib.error.HTTPError as e:
        hint = " (check the board name)" if e.code == 404 else ""
        raise BoardError(f"HTTP {e.code}{hint}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise BoardError(f"network error: {getattr(e, 'reason', e)}") from e
    except json.JSONDecodeError as e:
        raise BoardError(f"not JSON: {e}") from e


@dataclass
class FoundPosting:
    """One posting from a board, normalized across job boards."""

    key: str  # stable id: <ats>-<board>-<job id>
    company: str
    title: str
    url: str
    ats: Ats
    board: str
    location: str | None = None
    remote: bool | None = None
    salary: str | None = None
    posted: date | None = None
    body: str = ""

    def meta(self, found_at: date) -> PostingMeta:
        """Frontmatter for a jobs/inbox/ file (docs/job-posting-contract.md)."""
        return PostingMeta(
            id=self.key, company=self.company, title=self.title, url=self.url, location=self.location,
            remote=self.remote, source=f"{self.ats}:{self.board}", found_at=found_at, salary=self.salary,
        )

    def to_dict(self, body: bool = False) -> dict:
        d = {
            "key": self.key, "company": self.company, "title": self.title, "url": self.url,
            "ats": self.ats, "board": self.board, "location": self.location, "remote": self.remote,
            "salary": self.salary, "posted": self.posted.isoformat() if self.posted else None,
        }
        if body:
            d["body"] = self.body
        return d


# --- helpers ---------------------------------------------------------------------


def posting_key(ats: str, board: str, job_id: object) -> str:
    return re.sub(r"[^a-z0-9]+", "-", f"{ats}-{board}-{job_id}".lower()).strip("-")


def _date(value: object) -> date | None:
    """ISO 8601 string or epoch milliseconds → date (UTC)."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value / 1000, tz=UTC).date()
        if isinstance(value, str) and value:
            return datetime.fromisoformat(value).date()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _workplace(value: object) -> bool | None:
    """'Remote' → True, on-site or hybrid → False, anything else → unknown."""
    v = re.sub(r"[^a-z]", "", str(value or "").lower())  # "Hybrid (Travel-Required)" -> "hybridtravelrequired"
    if v.startswith(("remote", "fullyremote")):
        return True
    if v.startswith(("onsite", "inoffice", "office", "hybrid")):
        return False
    return None


def _remote_from_location(location: str | None) -> bool | None:
    return True if location and re.search(r"\bremote\b", location, re.I) else None


def _str(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _join(*parts: str | None) -> str | None:
    seen: list[str] = []
    for p in parts:
        if p and p not in seen:
            seen.append(p)
    return " | ".join(seen) or None


def _require_list(data: Any, what: str) -> list:
    if not isinstance(data, list):
        raise BoardError(f"unexpected response: {what} is not a list")
    return data


# --- one parser per job board ----------------------------------------------------


def parse_greenhouse(entry: WatchEntry, data: Any) -> list[FoundPosting]:
    jobs = _require_list(data.get("jobs") if isinstance(data, dict) else None, "jobs")
    out = []
    for j in jobs:
        if not isinstance(j, dict) or not j.get("id") or not j.get("title") or not j.get("absolute_url"):
            continue
        location = _str((j.get("location") or {}).get("name"))
        workplace = next(
            (m.get("value") for m in j.get("metadata") or []
             if isinstance(m, dict) and re.search(r"(location|workplace|remote).*(type|status)", str(m.get("name")), re.I)),
            None,
        )
        remote = _workplace(workplace)
        out.append(FoundPosting(
            key=posting_key("greenhouse", entry.board, j["id"]),
            company=entry.company,
            title=j["title"].strip(),
            url=j["absolute_url"],
            ats="greenhouse",
            board=entry.board,
            location=location,
            remote=remote if remote is not None else _remote_from_location(location),
            posted=_date(j.get("first_published") or j.get("updated_at")),
            # Greenhouse sends the description as escaped HTML.
            body=html_to_markdown(html.unescape(j.get("content") or "")),
        ))
    return out


def _lever_salary(rng: object) -> str | None:
    if not isinstance(rng, dict) or rng.get("min") is None:
        return None
    cur = rng.get("currency") or ""
    lo, hi = rng.get("min"), rng.get("max")
    amount = f"{lo:,}" if hi in (None, lo) else f"{lo:,}–{hi:,}"
    interval = str(rng.get("interval") or "").replace("-", " ")
    return " ".join(x for x in (cur, amount, interval) if x)


def parse_lever(entry: WatchEntry, data: Any) -> list[FoundPosting]:
    out = []
    for j in _require_list(data, "postings"):
        if not isinstance(j, dict) or not j.get("id") or not j.get("text") or not j.get("hostedUrl"):
            continue
        cats = j.get("categories") or {}
        all_locations = [x for x in cats.get("allLocations") or [] if isinstance(x, str)]
        location = _join(*all_locations) if all_locations else _str(cats.get("location"))
        remote = _workplace(j.get("workplaceType"))
        sections = [j.get("description") or ""]
        for lst in j.get("lists") or []:
            if isinstance(lst, dict):
                sections.append(f"<h3>{html.escape(str(lst.get('text') or ''))}</h3><ul>{lst.get('content') or ''}</ul>")
        sections.append(j.get("additional") or "")
        out.append(FoundPosting(
            key=posting_key("lever", entry.board, j["id"]),
            company=entry.company,
            title=j["text"].strip(),
            url=j["hostedUrl"],
            ats="lever",
            board=entry.board,
            location=location,
            remote=remote if remote is not None else _remote_from_location(location),
            salary=_lever_salary(j.get("salaryRange")),
            posted=_date(j.get("createdAt")),
            body=html_to_markdown("".join(sections)),
        ))
    return out


def parse_ashby(entry: WatchEntry, data: Any) -> list[FoundPosting]:
    jobs = _require_list(data.get("jobs") if isinstance(data, dict) else None, "jobs")
    out = []
    for j in jobs:
        if not isinstance(j, dict) or not j.get("id") or not j.get("title") or not j.get("jobUrl"):
            continue
        if j.get("isListed") is False:
            continue
        secondary = [_str(s.get("location")) for s in j.get("secondaryLocations") or [] if isinstance(s, dict)]
        location = _join(_str(j.get("location")), *secondary)
        remote = _workplace(j.get("workplaceType"))
        if remote is None and isinstance(j.get("isRemote"), bool):
            remote = j["isRemote"]
        comp = j.get("compensation") or {}
        out.append(FoundPosting(
            key=posting_key("ashby", entry.board, j["id"]),
            company=entry.company,
            title=j["title"].strip(),
            url=j["jobUrl"],
            ats="ashby",
            board=entry.board,
            location=location,
            remote=remote,
            salary=_str(comp.get("scrapeableCompensationSalarySummary")) or _str(comp.get("compensationTierSummary")),
            posted=_date(j.get("publishedAt")),
            body=html_to_markdown(j.get("descriptionHtml") or ""),
        ))
    return out


BOARDS: dict[str, tuple[str, Callable[[WatchEntry, Any], list[FoundPosting]]]] = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true", parse_greenhouse),
    "lever": ("https://api.lever.co/v0/postings/{board}?mode=json", parse_lever),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true", parse_ashby),
}


def board_url(entry: WatchEntry) -> str:
    return BOARDS[entry.ats][0].format(board=quote(entry.board, safe=""))


def fetch_board(entry: WatchEntry, get_json: GetJson = http_get_json) -> list[FoundPosting]:
    """All open postings on one board. Raises BoardError."""
    data = get_json(board_url(entry))
    try:
        return BOARDS[entry.ats][1](entry, data)
    except BoardError:
        raise
    except (AttributeError, TypeError, KeyError, ValueError) as e:
        raise BoardError(f"unexpected response: {e}") from e
