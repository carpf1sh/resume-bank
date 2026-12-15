"""Job finder: HTML → Markdown, the three job-board parsers, `find()` classification, `rmgr find`.

Board responses are small hand-written fixtures in each API's real shape,
for fictional companies. Nothing here touches the network.
"""

import html
import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from resume_mgmt.cli import app
from resume_mgmt.finder import boards
from resume_mgmt.finder.boards import BoardError, fetch_board, parse_ashby, parse_greenhouse, parse_lever
from resume_mgmt.finder.find import FinderConfigError, find
from resume_mgmt.finder.markdown import html_to_markdown
from resume_mgmt.finder.seen import load_seen
from resume_mgmt.models import SearchConfig, WatchEntry
from resume_mgmt.validate import validate

from test_sample_bank import SAMPLE
from test_validate import write

GH = WatchEntry(company="Contoso", ats="greenhouse", board="contoso")
LV = WatchEntry(company="Litware", ats="lever", board="litware")
AB = WatchEntry(company="Northwind", ats="ashby", board="northwind")

GH_DATA = {
    "jobs": [
        {
            "id": 101,
            "title": " Cloud Security Architect ",
            "absolute_url": "https://boards.greenhouse.io/contoso/jobs/101",
            "location": {"name": "New York, NY"},
            "metadata": [{"name": "Location Type", "value": "Hybrid (Travel-Required)"}],
            "first_published": "2026-12-01T09:00:00-05:00",
            "content": html.escape("<h2><strong>About</strong></h2><p>Secure the cloud.</p><ul><li>AWS</li><li>Threat modeling</li></ul>"),
        },
        {
            "id": 102,
            "title": "AI Security Engineer",
            "absolute_url": "https://boards.greenhouse.io/contoso/jobs/102",
            "location": {"name": "Remote - US"},
            "metadata": None,
            "updated_at": "2026-12-03T09:00:00Z",
            "content": "",
        },
        {"id": 103, "title": "no url, skipped"},
    ]
}

LV_DATA = [
    {
        "id": "aaaa-1111",
        "text": "Security Architect",
        "hostedUrl": "https://jobs.lever.co/litware/aaaa-1111",
        "categories": {"location": "Denver, CO", "allLocations": ["Denver, CO", "Remote"]},
        "workplaceType": "remote",
        "createdAt": 1764979200000,  # 2025-12-06 UTC
        "salaryRange": {"min": 180000, "max": 210000, "currency": "USD", "interval": "per-year-salary"},
        "description": "<div><strong>The Role</strong></div><div>&nbsp;</div><div>Design secure systems.</div>",
        "lists": [{"text": "What you'll do", "content": "<li>Review designs</li><li>Write standards</li>"}],
        "additional": "<div>We value diversity.</div>",
    }
]

AB_DATA = {
    "jobs": [
        {
            "id": "bbbb-2222",
            "title": "Product Security Engineer",
            "jobUrl": "https://jobs.ashbyhq.com/northwind/bbbb-2222",
            "location": "San Francisco",
            "secondaryLocations": [{"location": "New York"}],
            "isRemote": True,
            "workplaceType": "Hybrid",
            "isListed": True,
            "publishedAt": "2026-12-10T02:20:02.702+00:00",
            "compensation": {"compensationTierSummary": "$200K – $250K • Offers Equity"},
            "descriptionHtml": "<h3>About</h3><p>Ship secure products.</p>",
        },
        {"id": "cccc", "title": "Hidden", "jobUrl": "https://jobs.ashbyhq.com/northwind/cccc", "isListed": False},
    ]
}


def fake_get(responses: dict[str, object]):
    """get_json stand-in: board name → response (an Exception is raised)."""
    def get(url: str):
        for board, data in responses.items():
            if f"/{board}" in url:
                if isinstance(data, Exception):
                    raise data
                return data
        raise BoardError("HTTP 404 (check the board name)")
    return get


# --- HTML → Markdown -----------------------------------------------------------------


def test_markdown_keeps_headings_lists_and_emphasis():
    md = html_to_markdown(
        "<h1>Title</h1><p>Intro <strong>bold </strong>text&nbsp;here.<br>Next line</p>"
        "<ul><li>One</li><li>Two<ul><li>Nested</li></ul></li></ul>"
        "<h3><strong>Heading</strong></h3><p><em></em>Plain <a href='https://x.example/a'>link</a> "
        "<a href='javascript:alert(1)'>bad</a></p><script>evil()</script><style>p{}</style>"
    )
    assert md == (
        "## Title\n\nIntro **bold** text here.\nNext line\n\n- One\n- Two\n  - Nested\n\n"
        "### Heading\n\nPlain [link](https://x.example/a) bad\n"
    )


def test_markdown_drops_empty_blocks():
    assert html_to_markdown("<div>&nbsp;</div><p> </p><ul><li></li></ul>") == ""


# --- job-board parsers -----------------------------------------------------------------


def test_parse_greenhouse():
    first, second = parse_greenhouse(GH, GH_DATA)
    assert first.key == "greenhouse-contoso-101"
    assert first.title == "Cloud Security Architect"
    assert first.remote is False  # "Hybrid (Travel-Required)"
    assert first.posted == date(2026, 12, 1)
    assert first.body == "## About\n\nSecure the cloud.\n\n- AWS\n- Threat modeling\n"
    assert second.remote is True  # from "Remote - US"
    assert second.posted == date(2026, 12, 3)
    meta = first.meta(date(2026, 12, 14))
    assert (meta.id, meta.source, meta.found_at) == ("greenhouse-contoso-101", "greenhouse:contoso", date(2026, 12, 14))


def test_parse_lever():
    (p,) = parse_lever(LV, LV_DATA)
    assert p.key == "lever-litware-aaaa-1111"
    assert p.location == "Denver, CO | Remote"
    assert p.remote is True
    assert p.salary == "USD 180,000–210,000 per year salary"
    assert p.posted == date(2025, 12, 6)
    assert p.body == (
        "**The Role**\n\nDesign secure systems.\n\n### What you'll do\n\n- Review designs\n- Write standards\n\n"
        "We value diversity.\n"
    )


def test_parse_ashby():
    (p,) = parse_ashby(AB, AB_DATA)  # the unlisted posting is skipped
    assert p.remote is False  # workplaceType wins over isRemote
    assert p.location == "San Francisco | New York"
    assert p.salary == "$200K – $250K • Offers Equity"
    assert p.body == "### About\n\nShip secure products.\n"


@pytest.mark.parametrize("entry,data", [(GH, ["not", "a", "dict"]), (LV, {"jobs": []}), (AB, {"jobs": None})])
def test_fetch_board_rejects_unexpected_shapes(entry, data):
    with pytest.raises(BoardError, match="unexpected response"):
        fetch_board(entry, lambda url: data)


def test_board_urls_escape_the_board_name():
    entry = WatchEntry(company="X", ats="lever", board="a.b")
    assert boards.board_url(entry) == "https://api.lever.co/v0/postings/a.b?mode=json"
    with pytest.raises(ValueError):
        WatchEntry(company="X", ats="lever", board="../x")


def test_search_config_rejects_duplicate_boards():
    with pytest.raises(ValueError, match="twice"):
        SearchConfig.model_validate({"watchlist": [GH.model_dump(), {**GH.model_dump(), "board": "Contoso"}]})


# --- find() -----------------------------------------------------------------------


SEARCH = {"watchlist": [GH.model_dump(), LV.model_dump(), AB.model_dump()]}


@pytest.fixture
def bank(tmp_path: Path) -> Path:
    root = tmp_path / "bank"
    shutil.copytree(SAMPLE, root)
    write(root, "jobs/search.yaml", SEARCH)
    return root


def _get_all():
    return fake_get({"contoso": GH_DATA, "litware": LV_DATA, "northwind": AB_DATA})


def test_find_classifies_and_records(bank: Path):
    # Applied: same company + title as an application (Fabrikam is the sample bank's application).
    write(bank, "applications/2026-12-01-contoso-cloud-security-architect/status.yaml",
          {"company": "Contoso", "title": "Cloud Security Architect", "created": "2026-12-01",
           "history": [{"date": "2026-12-01", "stage": "drafted"}]})
    # In the inbox: same URL, different wording.
    write(bank, "jobs/inbox/litware-architect.md",
          "---\ncompany: Litware\ntitle: Sec Architect\nurl: http://www.jobs.lever.co/litware/aaaa-1111/?src=x\n---\nbody")
    report = find(validate(bank), get_json=_get_all(), today=date(2026, 12, 14))

    status = {f.posting.key: (f.status, f.match) for f in report.found}
    assert status == {
        "greenhouse-contoso-101": ("applied", "applications/2026-12-01-contoso-cloud-security-architect"),
        "greenhouse-contoso-102": ("new", None),
        "lever-litware-aaaa-1111": ("inbox", "jobs/inbox/litware-architect.md"),
        "ashby-northwind-bbbb-2222": ("new", None),
    }
    assert [f.posting.posted for f in report.found] == sorted((f.posting.posted for f in report.found), reverse=True)

    seen, errors = load_seen(bank / "jobs/seen.jsonl")
    assert not errors and set(seen) == set(status)
    assert seen["greenhouse-contoso-102"].first_seen == date(2026, 12, 14)

    # Next run: the new ones are now seen, and last_seen moves.
    again = find(validate(bank), get_json=_get_all(), today=date(2026, 12, 15))
    assert {f.posting.key: f.status for f in again.found}["ashby-northwind-bbbb-2222"] == "seen"
    seen, _ = load_seen(bank / "jobs/seen.jsonl")
    assert (seen["ashby-northwind-bbbb-2222"].first_seen, seen["ashby-northwind-bbbb-2222"].last_seen) == (
        date(2026, 12, 14), date(2026, 12, 15))


def test_find_same_title_twice_is_two_postings(bank: Path):
    data = {"jobs": [{**GH_DATA["jobs"][1], "id": n, "absolute_url": f"https://boards.greenhouse.io/contoso/jobs/{n}"}
                     for n in (1, 2)]}
    write(bank, "jobs/search.yaml", {"watchlist": [GH.model_dump()]})
    find(validate(bank), get_json=fake_get({"contoso": data}), today=date(2026, 12, 14))
    report = find(validate(bank), get_json=fake_get({"contoso": {"jobs": [*data["jobs"], {
        **data["jobs"][0], "id": 3, "absolute_url": "https://boards.greenhouse.io/contoso/jobs/3"}]}}))
    assert sorted(f.status for f in report.found) == ["new", "seen", "seen"]


def test_find_matches_seen_by_url_when_the_key_changes(bank: Path):
    write(bank, "jobs/search.yaml", {"watchlist": [GH.model_dump()]})
    find(validate(bank), get_json=fake_get({"contoso": GH_DATA}), today=date(2026, 12, 14))
    moved = {"jobs": [{**j, "id": j["id"] + 1000} for j in GH_DATA["jobs"][1:2]]}  # same URL, new id
    report = find(validate(bank), get_json=fake_get({"contoso": moved}))
    assert [(f.status, f.match) for f in report.found] == [("seen", "2026-12-14")]


def test_find_dry_run_and_board_errors(bank: Path):
    report = find(validate(bank), get_json=fake_get({"contoso": GH_DATA, "litware": BoardError("HTTP 500")}),
                  dry_run=True)
    assert not (bank / "jobs/seen.jsonl").exists()
    errors = {b.entry.board: b.error for b in report.boards}
    assert errors == {"contoso": None, "litware": "HTTP 500", "northwind": "HTTP 404 (check the board name)"}
    assert len(report.found) == 2


def test_find_config_errors(bank: Path):
    write(bank, "jobs/search.yaml", {"watchlist": []})
    with pytest.raises(FinderConfigError, match="empty watchlist"):
        find(validate(bank), get_json=_get_all())
    (bank / "jobs/search.yaml").unlink()
    with pytest.raises(FinderConfigError, match="not found"):
        find(validate(bank), get_json=_get_all())


# --- validate + CLI ------------------------------------------------------------------


def test_validate_checks_search_and_seen(bank: Path):
    write(bank, "jobs/search.yaml", {"watchlist": [{"company": "X", "ats": "workday", "board": "x"}]})
    write(bank, "jobs/seen.jsonl", '{"key": "a", "url": "u", "company": "c", "title": "t", '
                                   '"first_seen": "2026-12-14", "last_seen": "2026-12-14"}\nnot json\n')
    errors = [str(e) for e in validate(bank).errors]
    assert any(e.startswith("jobs/search.yaml: watchlist.0.ats") for e in errors)
    assert "jobs/seen.jsonl: line 2: invalid JSON: Expecting value" in errors


def rmgr(*args, code: int = 0) -> str:
    result = CliRunner().invoke(app, [str(a) for a in args])
    assert result.exit_code == code, result.output
    return result.output


def test_cli_find(bank: Path, monkeypatch):
    monkeypatch.setattr(boards, "http_get_json", _get_all())
    out = rmgr("find", "--root", bank, "--dry-run")
    assert "fetched  ashby:northwind (Northwind): 1 postings" in out
    assert "2026-12-10  Northwind: Product Security Engineer  (San Francisco | New York, $200K – $250K" in out
    assert "4 postings from 3/3 boards: 4 new" in out
    assert "dry run" in out and not (bank / "jobs/seen.jsonl").exists()

    out = rmgr("find", "--root", bank, "--title", "architect", "--show", "new", "--show", "seen")
    assert "Contoso: Cloud Security Architect" in out and "Product Security Engineer" not in out
    assert "recorded in jobs/seen.jsonl" in out

    data = json.loads(rmgr("find", "--root", bank, "--json", "--body", "--dry-run"))
    assert data["counts"] == {"new": 0, "seen": 4, "inbox": 0, "applied": 0}
    assert data["postings"][0]["body"]


def test_cli_find_exit_codes(bank: Path, monkeypatch):
    monkeypatch.setattr(boards, "http_get_json", fake_get({"contoso": GH_DATA}))
    out = rmgr("find", "--root", bank, "--dry-run", code=1)
    assert "error    lever:litware (Litware): HTTP 404" in out
    (bank / "jobs/search.yaml").unlink()
    assert "jobs/search.yaml not found" in rmgr("find", "--root", bank, code=1)
