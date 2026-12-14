"""Build small dated tables from full public exports and two pinned Git histories."""

import json
import re
import unicodedata
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from zipfile import ZipFile

from .coverage import compare, stored_dates
from .editions import daily, delta, edition_date, read_index, source, summary
from .inventory import signatures
from .rada import digest
from .references import references
from .replay import git


def pilot(config):
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("Full history required for reports")
    revision = config["mirror"]
    cards = json.loads(Path(config["cards"]).read_bytes())
    rows = []
    for card in cards:
        key, nreg = card["dokid"], card["nreg"]
        meta = json.loads(git("show", f"{revision}:acts/{key}/edition.json"))
        if (key, nreg) != (meta["dokid"], meta["nreg"]):
            raise ValueError(f"Different document at {revision} for {nreg}")
        saved, gaps, later, extra = compare(card, stored_dates(card, revision))
        for kind, dates in [("saved", saved), ("gap", gaps), ("later", later), ("extra", extra)]:
            for day in sorted(dates):
                symbolic = day.startswith("3000-")
                status = "symbolic" if symbolic and kind == "later" else kind
                rows.append(dict(dokid=key, nreg=nreg, title=meta["title"], number=meta["number"],
                                 edition=day, status=status, current=card["current"],
                                 git_edition=meta["edition"], card=card["card"],
                                 source=card["card"] if kind == "later" else source(nreg, day.replace("-", ""))))
    return sorted(rows, key=lambda x: (x["dokid"], x["edition"]))


def legacy_dates(commit):
    # The original history has exactly one path and one date per text commit.
    log = git("-c", "core.quotepath=false", "log", "--format=%s", "--name-only", commit)
    lines = [line for line in log.decode().splitlines() if line]
    if len(lines) % 2:
        raise ValueError("Unexpected archive log")
    dates = defaultdict(set)
    for title, path in zip(lines[::2], lines[1::2]):
        if path == "README.md":
            continue
        if not path.endswith(".txt"):
            raise ValueError(f"Unexpected archive path {path}")
        day = datetime.strptime(title[-10:], "%d.%m.%Y").date().isoformat()
        dates[unicodedata.normalize("NFC", path)].add(day)
    return dates


def identify_archive(catalogue):
    by_number = defaultdict(set)
    exceptions = {item["nazva"]: item for item in
                  json.loads(Path("docs/evidence/archive-cards.json").read_bytes())}
    entries = {}
    folder = Path("archive/2015")
    for path in folder.rglob("*.txt"):
        name = unicodedata.normalize("NFC", path.relative_to(folder).as_posix())
        text = path.read_text(encoding="utf-8-sig")
        matches = signatures(text)
        if len(matches) == 1:
            key = matches[0][0]
            by_number[key] = set()
            entries[name] = ("number", key, None)
        elif not matches and path.stem in exceptions:
            card = exceptions[path.stem]
            if text.strip().splitlines()[0].strip().casefold() != card["nazva"].casefold():
                raise ValueError(f"Unexpected heading in {path}")
            entries[name] = ("card", card["orgnum"], card["dokid"])
            by_number[card["orgnum"]] = set()
        else:
            raise ValueError(f"No unique identity in {name}")
    cards = {}
    for line in catalogue.decode("cp1251").splitlines():
        dokid, nreg, title, _, _, organs, _, _, _ = line.split("\t")
        key = int(dokid)
        if key in cards:
            raise ValueError(f"Duplicate dokid {key}")
        cards[key] = nreg, title
        for issuer in organs.split("|"):
            fields = issuer.split(":", 2)
            if len(fields) == 3 and fields[2] in by_number:
                by_number[fields[2]].add(key)
    # 322-VIII is shared by the code, its approval act and a different 2015 law.
    # Require the verified ID and the unique exact title for both exceptions.
    for item in exceptions.values():
        key = item["dokid"]
        if (cards[key] != (item["nreg"], item["nazva"])
                or key not in by_number[item["orgnum"]]
                or sum(t == item["nazva"] for _, t in cards.values()) != 1):
            raise ValueError(f"Different archive card for {key}")
    mapping = {}
    for path, (method, number, key) in sorted(entries.items()):
        if key is None:
            if len(by_number[number]) != 1:
                raise ValueError(f"No unique Rada number for {path}")
            key, = by_number[number]
        if key in mapping:
            raise ValueError(f"Repeated archive identity {key}")
        mapping[key] = (path, method, number)
    return cards, mapping


def archive_rows(mapping, cards, index, history, end):
    if {a[0] for a in mapping.values()} != set(history):
        raise ValueError("Archive paths disagree with Git")
    dates = {cards[k][0]: set() for k in mapping}
    excluded = defaultdict(int)
    for nreg, ed in index:
        if nreg in dates:
            day = edition_date(ed)
            if day and day <= end:
                dates[nreg].add(day)
            else:
                excluded[nreg] += 1
    rows = []
    for key, (path, method, number) in mapping.items():
        nreg, title = cards[key]
        old, listed = history[path], dates[nreg]
        gaps = sorted(listed - old)
        rows.append(dict(dokid=key, nreg=nreg, title=title, path=path, matched_by=method,
                         number=number, archived=len(old), archive_max=max(old),
                         indexed=len(listed), index_max=max(listed, default=""),
                         overlap=len(old & listed), archive_only=len(old - listed),
                         archive_only_dates=" ".join(sorted(old - listed)),
                         missing=len(gaps), newer=sum(day > max(old) for day in gaps),
                         excluded=excluded[nreg], missing_dates=" ".join(gaps),
                         source=source(nreg)))
    return sorted(rows, key=lambda x: (-x["missing"], x["nreg"]))


def read_export(path):
    if path.suffix != ".zip":
        return path.read_bytes()
    with ZipFile(path) as archive:
        if archive.namelist() != ["doc-update.txt"] or archive.infolist()[0].file_size > 100_000_000:
            raise ValueError("Unexpected doc-update ZIP")
        return archive.read("doc-update.txt")


def build(config, cache):
    for name in ("mirror", "archive"):
        if not re.fullmatch("[a-f0-9]{40}", config[name]):
            raise ValueError(f"Need immutable Git ID for {name}")
    paths = {k: cache / config[k]["file"] for k in ("previous", "index", "catalogue", "texts")}
    end = date.fromisoformat(config["index"]["date"])
    if date.fromisoformat(config["previous"]["date"]) >= end:
        raise ValueError("Invalid snapshot order")
    hashes = {}
    tables = {}
    stats = {}
    catalogue = paths["catalogue"].read_bytes()
    hashes["catalogue"] = digest(catalogue)
    cards, mapping = identify_archive(catalogue)
    del catalogue
    titles = dict(cards.values())
    if len(titles) != len(cards):
        raise ValueError("Duplicate catalogue nreg")
    indexes = {}
    for name in ("previous", "index"):
        data = read_export(paths[name])
        hashes[name] = digest(data)
        indexes[name] = read_index(data)
        stats[name] = summary(indexes[name])
        if stats[name]["latest_modified"][:10] > config[name]["date"]:
            raise ValueError(f"Timestamp after {name} snapshot")
        del data
    index = indexes["index"]
    stats["unmatched_nreg"] = len(set(titles) ^ {k for k, _ in index})
    tables["changes"] = delta(indexes.pop("previous"), index, titles)
    tables["daily"] = daily(index, end)
    tables["archive"] = archive_rows(mapping, cards, index, legacy_dates(config["archive"]), end.isoformat())
    benchmark = json.loads(Path(config["texts"]["benchmark"]).read_bytes())
    hashes["texts"] = benchmark["sha256"]
    tables["references"] = references(paths["texts"], benchmark, cards)
    return tables, dict(sources=config, sha256=hashes, counts=stats)
