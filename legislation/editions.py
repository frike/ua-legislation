"""Descriptive comparisons of two Rada doc-update exports. No network access."""

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import quote

from .rada import API


def edition_date(raw):
    """Preserve extended identifiers and symbolic dates as opaque keys."""
    if len(raw) != 8 or raw.startswith("3000"):
        return ""
    return date.fromisoformat(raw).isoformat()


def source(nreg, ed=""):
    day = edition_date(ed)
    return API + "show/" + quote(nreg) + ("/ed" + ed if day else "")


def read_index(data):
    lines = iter(data.decode("cp1251").splitlines())
    if next(lines, "") != "modified\tnreg\ted":
        raise ValueError("Unexpected doc-update header")
    rows = {}
    for line in lines:
        modified, nreg, ed = line.split("\t")
        if not re.fullmatch(r"[\w-]+(?:/[\w-]+)*", nreg) or not re.fullmatch("[0-9]+", ed):
            raise ValueError(f"Bad key {nreg!r} {ed!r}")
        if (nreg, ed) in rows:
            raise ValueError(f"Duplicate edition key {nreg} {ed}")
        if datetime.fromisoformat(modified).isoformat() != modified:
            raise ValueError(f"Unexpected time {modified}")
        edition_date(ed)
        rows[nreg, ed] = modified
    if not rows:
        raise ValueError("Empty doc-update export")
    return rows


def summary(rows):
    return dict(pairs=len(rows), documents=len({n for n, _ in rows}),
                extended=sum(len(ed) != 8 for _, ed in rows),
                symbolic=sum(len(ed) == 8 and ed.startswith("3000") for _, ed in rows),
                latest_modified=max(rows.values()))


def delta(before, after, titles):
    """Separate added/removed keys from changes to the modified field."""
    existing = {n for n, _ in before}
    changes = []
    for key in after:
        if before.get(key) != after[key]:
            changes.append(key)
    changes.extend(key for key in before if key not in after)
    result = []
    for key in changes:
        nreg, ed = key
        old, new = before.get(key, ""), after.get(key, "")
        if not old:
            kind = "added"
        elif not new:
            kind = "removed"
        else:
            kind = "time" if old[:10] == new[:10] else "date"
        result.append(dict(kind=kind, nreg=nreg, title=titles.get(nreg, ""),
                           ed=ed, edition=edition_date(ed), before=old, after=new,
                           in_previous_index=int(nreg in existing), source=source(nreg, ed)))
    return sorted(result, key=lambda x: (["added", "removed", "date", "time"].index(x["kind"]),
                                         x["nreg"], x["ed"]))


def daily(rows, end, days=28):
    """Two independent date distributions, including days with no matching rows."""
    dates = [(end - timedelta(days=i)).isoformat() for i in reversed(range(days))]
    counts = Counter()
    seen = defaultdict(set)
    window = set(dates)
    for (nreg, ed), modified in rows.items():
        for axis, day in (("modified", modified[:10]), ("edition", edition_date(ed))):
            if day in window:
                counts[axis, day] += 1
                seen[axis, day].add(nreg)
    return [dict(day=day, modified_pairs=counts["modified", day],
                 modified_docs=len(seen["modified", day]), edition_pairs=counts["edition", day],
                 edition_docs=len(seen["edition", day])) for day in dates]
