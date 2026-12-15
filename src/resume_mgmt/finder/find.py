"""`rmgr find`: fetch every watched board, then sort each posting into

- `applied`: matches an application (URL, or company + title, per the contract)
- `inbox`:   matches a file already waiting in jobs/inbox/
- `seen`:    fetched by an earlier run (jobs/seen.jsonl, by key or URL)
- `new`:     none of the above

Phase 1 stops there: no filters, scores, or inbox files yet.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from ..application import DedupeIndex, normalize_url, read_inbox
from ..load import Bank
from ..models import SeenRecord, WatchEntry
from . import boards
from .boards import BoardError, FoundPosting, GetJson, fetch_board
from .seen import SEEN_PATH, load_seen, save_seen

Status = Literal["new", "seen", "inbox", "applied"]
WORKERS = 8


class FinderConfigError(Exception):
    """jobs/search.yaml is missing, invalid, or has no watchlist."""


@dataclass
class Found:
    posting: FoundPosting
    status: Status
    match: str | None = None  # the application folder, inbox file, or first-seen date it matched

    def to_dict(self, body: bool = False) -> dict:
        return {**self.posting.to_dict(body), "status": self.status, "match": self.match}


@dataclass
class BoardResult:
    entry: WatchEntry
    count: int = 0
    error: str | None = None

    def to_dict(self) -> dict:
        e = self.entry
        return {"company": e.company, "ats": e.ats, "board": e.board, "count": self.count, "error": self.error}


@dataclass
class FindReport:
    found: list[Found] = field(default_factory=list)
    boards: list[BoardResult] = field(default_factory=list)
    seen_written: bool = False

    @property
    def failed(self) -> list[BoardResult]:
        return [b for b in self.boards if b.error]

    def counts(self) -> dict[str, int]:
        out = {s: 0 for s in ("new", "seen", "inbox", "applied")}
        for f in self.found:
            out[f.status] += 1
        return out

    def to_dict(self, body: bool = False) -> dict:
        return {
            "counts": self.counts(),
            "boards": [b.to_dict() for b in self.boards],
            "postings": [f.to_dict(body) for f in self.found],
            "seen_written": self.seen_written,
        }


def _fetch_all(watchlist: list[WatchEntry], get_json: GetJson) -> list[tuple[BoardResult, list[FoundPosting]]]:
    def one(entry: WatchEntry) -> tuple[BoardResult, list[FoundPosting]]:
        try:
            postings = fetch_board(entry, get_json)
        except BoardError as e:
            return BoardResult(entry, error=str(e)), []
        return BoardResult(entry, count=len(postings)), postings

    with ThreadPoolExecutor(max_workers=min(WORKERS, len(watchlist)) or 1) as pool:
        return list(pool.map(one, watchlist))


def find(
    bank: Bank,
    get_json: GetJson | None = None,
    today: date | None = None,
    dry_run: bool = False,
    on_board: Callable[[BoardResult], None] | None = None,
) -> FindReport:
    """Fetch the watchlist and classify every posting. Unless dry_run, update jobs/seen.jsonl."""
    today = today or date.today()
    get_json = get_json or boards.http_get_json
    if bank.search is None:
        if (bank.root / "jobs" / "search.yaml").is_file():
            raise FinderConfigError("jobs/search.yaml is invalid; run `rmgr validate`")
        raise FinderConfigError("jobs/search.yaml not found; add one with a watchlist (see docs/job-finder.md)")
    if not bank.search.watchlist:
        raise FinderConfigError("jobs/search.yaml has an empty watchlist")

    seen_path = bank.root / SEEN_PATH
    seen, errors = load_seen(seen_path)
    if errors:
        raise FinderConfigError(f"{SEEN_PATH.as_posix()} is invalid: {errors[0]}")

    applied = DedupeIndex.from_applications(bank.statuses)
    inbox = DedupeIndex()
    for item in read_inbox(bank.root, bank.statuses):
        if item.meta is not None:
            inbox.add(item.path, item.meta.url, item.meta.company, item.meta.title)
    # Seen postings match by key or URL only: a company often lists the same title
    # more than once (one per location), and each is its own posting.
    seen_by_url = {normalize_url(rec.url): key for key, rec in seen.items()}

    report = FindReport()
    for board, postings in _fetch_all(bank.search.watchlist, get_json):
        report.boards.append(board)
        if on_board:
            on_board(board)
        for p in postings:
            if label := applied.match(p.url, p.company, p.title):
                found = Found(p, "applied", label)
            elif label := inbox.match(p.url, p.company, p.title):
                found = Found(p, "inbox", label)
            elif rec := seen.get(p.key) or seen.get(seen_by_url.get(normalize_url(p.url), "")):
                found = Found(p, "seen", rec.first_seen.isoformat())
            else:
                found = Found(p, "new")
            report.found.append(found)

    if not dry_run:
        for f in report.found:
            p = f.posting
            if (rec := seen.get(p.key)) is not None:
                rec.last_seen = today
                rec.url, rec.title = p.url, p.title
            else:
                seen[p.key] = SeenRecord(key=p.key, url=p.url, company=p.company, title=p.title,
                                         first_seen=today, last_seen=today)
        save_seen(seen_path, seen)
        report.seen_written = True

    report.found.sort(key=lambda f: (f.posting.posted or date.min, f.posting.company, f.posting.title), reverse=True)
    return report
