"""Import the non-parliamentary documents selected by two independent sets of links."""

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .mirror import encoded, update
from .primary import CACHE, csv_bytes, inventory
from .rada import API, Client, digest, iso

ROOT = Path("regulations")
SELECTION = ROOT / "selection.json"
INDEX = ROOT / "index.json"
COLUMNS = ("dokid", "nreg", "publisher", "number", "title", "edition", "status", "lines",
           "mentions", "source", "card", "sha256")
MENTIONS = ("nreg", "edition", "line", "reference", "quote", "source", "dokid")
CODE = re.compile(
    r"\bгосподарськ(?:ий|ого|ому|ім|им)\s+"
    r"(?:(?:та|і|й)\s+цивільн(?:ий|ого|ому|ім|им)\s+)?"
    r"кодекс(?:у|ом|і|ах|ів|ами|и)?\s+України\b", re.I)


def selection(root):
    data = json.loads((root / SELECTION).read_bytes())
    items = inventory(data["documents"])
    for row in items.values():
        iso(row["edition"])
        if str(row["orgid"]) not in data["publishers"]:
            raise ValueError(f"Unknown publisher for {row['nreg']}")
    return items, data["publishers"]


def urls(nreg, day):
    return API + quote("card/" + nreg + ".json"), API + quote(f"show/{nreg}/ed{day}.txt")


def metadata(item, card, today):
    if any(item[k] != card[k] for k in ("dokid", "nreg", "orgid")):
        raise ValueError(f"Unexpected document or publisher for {item['nreg']}")
    stamp = card["datred"]
    edition = iso(stamp)
    current = [e for e in card["eds"] if e["datred"] == stamp]
    if len(current) != 1 or edition > today or edition < iso(item["edition"]):
        raise ValueError(f"Unverified edition {edition} for {item['nreg']}")
    address, source = urls(card["nreg"], stamp)
    return dict(dokid=card["dokid"], nreg=card["nreg"], orgid=card["orgid"], number=str(card["orgnum"]),
                title=card["nazva"], adopted=iso(card["orgdat"]), edition=edition, status=card["status"],
                card=address, source=source, version=current[0])


def normalized(raw, row):
    # Orders and resolutions can have multiple annexes after the signature.
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(s.rstrip(" \t") for s in text.split("\n")).rstrip("\n") + "\n"
    def words(value):
        return "".join(re.findall(r"[^\W_]", value.casefold()))
    title = words(row["title"])[:64]
    number = r"№\s*" + re.escape(row["number"]) + r"(?!\d)"
    if (len(text) < 100 or not title or "\0" in text or "<html" in text.lower()
            or title not in words(text[:5000]) or not re.search(number, text[:2000])):
        raise ValueError(f"Unexpected TXT title, number or format for {row['nreg']}")
    return text.encode()


def mentions(row, text):
    for line, passage in enumerate(text.splitlines(), 1):
        for match in CODE.finditer(passage):
            yield dict(nreg=row["nreg"], edition=row["edition"], line=line, reference=match[0],
                       quote=passage, source=row["source"], dokid=row["dokid"])


def load(root):
    items, publishers = selection(root)
    rows = inventory(json.loads((root / INDEX).read_bytes()))
    if rows.keys() != items.keys():
        raise ValueError("Incomplete regulation snapshot")
    for key, row in rows.items():
        item = items[key]
        day = row["edition"].replace("-", "")
        if (row["nreg"] != item["nreg"] or row["orgid"] != item["orgid"]
                or row["publisher"] != publishers[str(item["orgid"])]
                or iso(item["edition"]) > row["edition"] or iso(row["version"]["datred"]) != row["edition"]
                or (row["card"], row["source"]) != urls(item["nreg"], day)):
            raise ValueError(f"Invalid record for {key}")
        raw = (root / ROOT / "text" / f"{key}.txt").read_bytes()
        if digest(raw) != row["sha256"] or normalized(raw, row) != raw:
            raise ValueError(f"Invalid text for {key}")
        text = raw.decode()
        found = list(mentions(row, text))
        if row["lines"] != len(text.splitlines()) or row["mentions"] != len(found):
            raise ValueError(f"Stale counts for {key}")
        yield row, text, found


def reports(records):
    rows = [{k: row[k] for k in COLUMNS} for row, _, _ in records]
    found = [m for _, _, hits in records for m in hits]
    return {ROOT / "index.csv": csv_bytes(rows, COLUMNS), ROOT / "mentions.csv": csv_bytes(found, MENTIONS)}


def refresh(root, client, today):
    items, publishers = selection(root)
    previous = inventory(json.loads((root / INDEX).read_bytes())) if (root / INDEX).exists() else {}
    records, outputs = [], {}
    for key, item in items.items():
        row = metadata(item, client.card(item), today)
        if key in previous and previous[key]["edition"] > row["edition"]:
            raise ValueError(f"Refusing to roll back {item['nreg']}")
        path = f"show/{row['nreg']}/ed{row['edition'].replace('-', '')}.txt"
        raw = client.read(path, "text/plain", lambda data: normalized(data, row))
        text = raw.decode()
        found = list(mentions(row, text))
        row.update(publisher=publishers[str(row["orgid"])], sha256=digest(raw),
                   lines=len(text.splitlines()), mentions=len(found))
        outputs[ROOT / "text" / f"{key}.txt"] = raw
        records.append((row, text, found))
    outputs[INDEX] = encoded([r for r, _, _ in records])
    outputs.update(reports(records))
    return update(root, outputs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "import", "check"))
    args = parser.parse_args()
    root = Path.cwd()
    if args.action != "check":
        today = datetime.now(ZoneInfo("Europe/Kyiv")).date().isoformat()
        changed = refresh(root, Client(root / CACHE, offline=args.action == "import", budget=30_000_000), today)
        print(f"Змінено файлів · {len(changed)}")
    records = list(load(root))
    update(root, reports(records), check=True)
    by_org = Counter(r["orgid"] for r, _, _ in records)
    print(f"Актів · {len(records)} · видавників · {len(by_org)} · "
          f"згадок Господарського кодексу · {sum(len(m) for _, _, m in records)} "
          f"у {sum(bool(m) for _, _, m in records)} документах")


if __name__ == "__main__":
    main()
