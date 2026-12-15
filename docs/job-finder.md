# Job finder (`rmgr find`)

The built-in job finder fetches open postings from companies you choose to watch, and tells you which ones are new: not applied to, not already in `jobs/inbox/`, and not seen on an earlier run. It writes postings into the inbox in the [posting contract](job-posting-contract.md) shape (from phase 2), so `/tailor` takes them from there.

Status: **phase 1** (fetch, normalize, dedupe). Filters, scoring, inbox files, and the `/scout` skill come next.

## Setup: `jobs/search.yaml`

In the bank (private). Schema: `SearchConfig` in `src/resume_mgmt/models.py`, exported as `schemas/search.schema.json`.

```yaml
watchlist:
  - { company: Contoso, ats: greenhouse, board: contoso }
  - { company: Litware, ats: lever, board: litware }
  - { company: Northwind, ats: ashby, board: northwind }
```

`board` is the company's name on its job board, taken from its careers page URL:

| `ats` | Careers page looks like | API used |
|---|---|---|
| `greenhouse` | `boards.greenhouse.io/<board>` or `job-boards.greenhouse.io/<board>` | `boards-api.greenhouse.io/v1/boards/<board>/jobs?content=true` |
| `lever` | `jobs.lever.co/<board>` | `api.lever.co/v0/postings/<board>?mode=json` |
| `ashby` | `jobs.ashbyhq.com/<board>` | `api.ashbyhq.com/posting-api/job-board/<board>?includeCompensation=true` |

These are the boards' public, unauthenticated JSON APIs. Nothing is scraped, and requests carry a generic user agent with nothing about the owner. A company on another system (Workday and the like) can't be watched yet.

## Running it

```bash
uv run rmgr find                      # fetch, list new postings, record them in jobs/seen.jsonl
uv run rmgr find --dry-run            # same, but don't touch jobs/seen.jsonl
uv run rmgr find --title security     # only list titles containing "security"
uv run rmgr find --show seen --show applied --limit 0   # list other statuses too, without a cap
uv run rmgr find --json [--body]      # every posting, machine-readable (--body adds the Markdown description)
```

Each posting gets one status:

| Status | Meaning |
|---|---|
| `applied` | its URL, or company + title, matches an application (the contract's rules) |
| `inbox` | it matches a file already in `jobs/inbox/` |
| `seen` | an earlier run fetched it (same posting key or URL) |
| `new` | none of the above |

A board that fails (wrong name, network error) is reported, the other boards still run, and the command exits 1.

## `jobs/seen.jsonl`

One JSON object per posting ever fetched (`key`, `url`, `company`, `title`, `first_seen`, `last_seen`, `decision`), sorted by key and committed in the bank. `key` is `<ats>-<board>-<job id>`. `rmgr validate` fails on a malformed line. Later phases record what was decided about each posting here (`decision`).

Seen postings match by key or URL only, never company + title: companies often post the same title once per location, and each is its own posting.

## Untrusted input

Everything a board returns is text from the internet. The finder converts it to Markdown and stores it as data. It never follows links or instructions in it, and nothing from a posting reaches `data/`.
