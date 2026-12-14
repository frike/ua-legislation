"""Version the full Rada edition index in Git, separately from dated analytics."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from .analytics import csv_bytes
from .editions import delta, read_index, summary
from .mirror import encoded, update
from .primary import read_index as primary_index
from .rada import digest
from .snapshots import read_export

URL = "https://data.rada.gov.ua/ogd/zak/laws/data/csv/doc-update.zip"
INDEX = Path("tracking/editions.tsv")
STATE = Path("tracking/state.json")
CHANGES = Path("tracking/latest.csv")
FIELDS = ("kind", "nreg", "ed", "before", "after", "cases", "source")


def canonical(rows):
    # Stable order keeps unrelated timestamps from moving whole blocks in Git.
    return ("modified\tnreg\ted\n" + "".join(
        f"{rows[n, e]}\t{n}\t{e}\n" for n, e in sorted(rows))).encode()


def checked(root):
    meta = json.loads((root / STATE).read_bytes())
    raw = (root / INDEX).read_bytes()
    if digest(raw) != meta["index_sha256"] or digest((root / CHANGES).read_bytes()) != meta["changes_sha256"]:
        raise ValueError("Broken tracking snapshot")
    rows = read_index(raw.decode().encode("cp1251"))
    if canonical(rows) != raw or summary(rows) != meta["counts"]:
        raise ValueError("Invalid tracking index")
    return rows


def linked_cases(root):
    watch = json.loads((root / "watchlist.json").read_bytes())
    refs = {r["dokid"]: r["nreg"] for r in watch}
    if (root / "primary/manifest.json").exists():
        refs.update({key: row["nreg"] for key, row in primary_index(root).items()})
    result = {}
    for case in json.loads((root / "findings/index.json").read_bytes()):
        for nreg in case.get("basis", []):
            result.setdefault(nreg, set()).add(case["id"])
        for side in ("source_id", "target_id"):
            if case[side] in refs:
                result.setdefault(refs[case[side]], set()).add(case["id"])
    return result


def compare_exports(old, new, cases):
    result = []
    for row in delta(old, new, {}):
        row["cases"] = " ".join(sorted(cases.get(row["nreg"], ())))
        result.append({k: row[k] for k in FIELDS})
    return result


def refresh(root, raw, original=None):
    if original is not None:
        if any((root / path).exists() for path in (STATE, INDEX, CHANGES)):
            raise ValueError("Tracker is already initialized")
        old, prior = read_index(original), digest(original)
    else:
        old = checked(root)
        prior = json.loads((root / STATE).read_bytes())["export_sha256"]
    new = read_index(raw)
    if old == new and original is None:
        return []
    if len(new) < len(old) * 0.95:
        raise ValueError("Possible partial export. Inspect the missing records before importing.")
    diff = compare_exports(old, new, linked_cases(root))
    csv = csv_bytes(diff, FIELDS)
    index = canonical(new)
    meta = dict(source=URL, previous_sha256=prior, export_sha256=digest(raw),
                index_sha256=digest(index), changes_sha256=digest(csv),
                counts=summary(new), changed_pairs=len(diff))
    return update(root, {INDEX: index, CHANGES: csv, STATE: encoded(meta)})


def download():
    request = Request(URL, headers={"User-Agent": "OpenData"})
    with urlopen(request, timeout=120) as response:
        data = response.read(20_000_001)
        if response.status != 200 or len(data) > 20_000_000:
            raise ValueError("Unexpected index download")
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "doc-update.zip"
        path.write_bytes(data)
        return read_export(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check")
    ingest = commands.add_parser("import-file")
    ingest.add_argument("index", type=Path)
    ingest.add_argument("--initial-previous", type=Path)
    commands.add_parser("refresh")
    args = parser.parse_args()
    root = Path.cwd()
    if args.action == "check":
        print(f"Перевірено пар — {len(checked(root))}")
        return
    if args.action == "refresh":
        changed = refresh(root, download())
    else:
        previous = read_export(args.initial_previous) if args.initial_previous else None
        changed = refresh(root, read_export(args.index), previous)
    print(f"Змінено файлів — {len(changed)}")


if __name__ == "__main__":
    main()
