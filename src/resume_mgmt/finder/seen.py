"""jobs/seen.jsonl: every posting `rmgr find` has fetched, one JSON object per line.

It stops the same posting from coming back as new, and (in later phases)
records what was decided about it. Committed in the bank, sorted by key so
diffs stay small.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import ValidationError

from ..models import SeenRecord

SEEN_PATH = Path("jobs") / "seen.jsonl"


def load_seen(path: Path) -> tuple[dict[str, SeenRecord], list[str]]:
    """Records by key, and an error message per unreadable line."""
    records: dict[str, SeenRecord] = {}
    errors: list[str] = []
    if not path.is_file():
        return records, errors
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rec = SeenRecord.model_validate(json.loads(line))
        except json.JSONDecodeError as e:
            errors.append(f"line {n}: invalid JSON: {e.msg}")
            continue
        except ValidationError as e:
            msgs = "; ".join(f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}" for err in e.errors())
            errors.append(f"line {n}: {msgs}")
            continue
        if rec.key in records:
            errors.append(f"line {n}: duplicate key '{rec.key}'")
            continue
        records[rec.key] = rec
    return records, errors


def save_seen(path: Path, records: dict[str, SeenRecord]) -> None:
    """Write sorted by key, through a temporary file so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(records[k].model_dump(mode="json"), ensure_ascii=False) for k in sorted(records)]
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8", newline="\n")
    os.replace(tmp, path)
