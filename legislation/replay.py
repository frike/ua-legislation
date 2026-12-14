"""Two historical regression scenarios using Git snapshots or Rada editions."""

import difflib
import json
import subprocess
from datetime import date

from .checks import paragraphs, scan
from .impact import articles as provision_index
from .rada import Act, digest

EDUCATION = 429584
PUBLISHING = 9252
CODE = 119467
REPEAL_LAW = 543049


def git(*args):
    return subprocess.check_output(["git", *args])


def from_git(key, edition):
    prefix = f"acts/{key}/"
    commits = git("log", "--format=%H", "--", prefix + "edition.json")
    for sha in commits.decode().splitlines():
        meta = json.loads(git("show", f"{sha}:{prefix}edition.json"))
        if meta["edition"] == edition:
            data = git("show", f"{sha}:{prefix}text.txt")
            if digest(data) != meta["sha256"]:
                raise ValueError(f"Bad snapshot at {sha}")
            return Act(meta, data)
    raise ValueError(f"Missing {key} {edition}. Use full Git history or replay --source rada.")


def replay(watch, client=None):
    cards = {}
    snapshots = {}

    def read(key, day, edition=None):
        expected = edition or day
        if (key, expected) not in snapshots:
            if client is None:
                act = from_git(key, expected)
            else:
                if key not in cards:
                    cards[key] = client.card(next(i for i in watch if i["dokid"] == key))
                act = client.fetch(cards[key], date.fromisoformat(day), historical=True)
            if act.key != key or act.meta["edition"] != expected:
                raise ValueError(f"Unexpected edition for {key} on {day}")
            snapshots[key, expected] = act
        return snapshots[key, expected]

    days = ["2015-07-05", "2015-08-04"]
    articles = []
    indexes = []
    for day in days:
        act = read(EDUCATION, day)
        indexes.append(provision_index(act.text, act.meta["number"]))
        articles.append([text for article, _, text in paragraphs(act) if article == "31"])
    before, after = indexes
    modified = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    if "30" not in before or modified != {"31"}:
        raise ValueError(f"Unexpected provisions changed in the education law: {modified}")
    print(f"Про вищу освіту · без змін {len(before) - 1} з {len(before)} статей · змінилася ст. 31")
    if articles[0] == articles[1] or "релігійними організаціями" not in "\n".join(articles[1]):
        raise ValueError("Unexpected change to Article 31")
    print("Про вищу освіту · ст. 31")
    print("\n".join(difflib.unified_diff(*articles, *days, n=0, lineterm="")))

    subset = [i for i in watch if i["dokid"] in (PUBLISHING, CODE, REPEAL_LAW)]
    for day, code_edition in [("2025-08-27", "2025-02-28"), ("2025-08-28", "2025-08-28")]:
        acts = {
            PUBLISHING: read(PUBLISHING, day, "2024-11-15"),
            CODE: read(CODE, day, code_edition),
            REPEAL_LAW: read(REPEAL_LAW, day, "2025-01-09"),
        }
        hits = scan(acts, subset)
        expected = [] if day == "2025-08-27" else ["repealed:9252:4:119467:2025-08-28"]
        if list(hits) != expected:
            raise ValueError(f"Unexpected findings on {day}: {list(hits)}")
        print(f"{day} · збігів {len(hits)}", *hits)
