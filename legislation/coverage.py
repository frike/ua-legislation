"""Compare dates listed by Rada with the dated, hashed snapshots in Git."""

import argparse
import json
import subprocess
from pathlib import Path
from urllib.parse import quote

from .rada import API, Client, digest, iso, validate_watchlist
from .replay import git

BASELINE = Path("docs/evidence/2026-12-14-pilot.json")


def catalogue(card):
    """The card's current edition is the cutoff, not the date of the last entry."""
    dates = sorted({iso(entry["datred"]) for entry in card["eds"]})
    current = iso(card["datred"])
    if current not in dates:
        raise ValueError(f"Current edition missing from card: {card['nreg']}")
    return {
        "dokid": card["dokid"],
        "nreg": card["nreg"],
        "card": API + "card/" + quote(card["nreg"]) + ".json",
        "current": current,
        "dates": dates,
    }


def stored_dates(item, revision="HEAD"):
    path = f"acts/{item['dokid']}/"
    dates = set()
    commits = git("log", "--diff-filter=AM", "--format=%H", revision, "--", path + "edition.json")
    for commit in commits.decode().splitlines():
        prefix = f"{commit}:{path}"
        meta = json.loads(git("show", prefix + "edition.json"))
        if (meta["dokid"], meta["nreg"]) != (item["dokid"], item["nreg"]):
            raise ValueError(f"Inconsistent identifier at {prefix}")
        if digest(git("show", prefix + "text.txt")) != meta["sha256"]:
            raise ValueError(f"Broken text hash at {prefix}")
        dates.add(meta["edition"])
    return dates


def compare(item, stored):
    listed = set(item["dates"])
    eligible = {day for day in listed if day <= item["current"]}
    return eligible & stored, eligible - stored, listed - eligible, stored - listed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=["baseline", "cache", "rada"], default="baseline")
    parser.add_argument("--gaps", action="store_true", help="List individual missing dates")
    parser.add_argument("--catalogue", action="store_true", help="Print source snapshot in JSON")
    args = parser.parse_args()
    if args.source == "baseline":
        items = json.loads(BASELINE.read_bytes())
        print_source = str(BASELINE)
    else:
        watch = validate_watchlist(json.loads(Path("watchlist.json").read_bytes()))
        client = Client(Path(".cache/rada"), offline=args.source == "cache")
        items = [catalogue(client.card(item)) for item in watch]
        print_source = args.source
    if args.catalogue:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("Coverage needs full Git history")
    print(f"Джерело — {print_source}. Враховано лише закомічені редакції з acts/.")
    total = found = 0
    for item in items:
        saved, missing, later, extra = compare(item, stored_dates(item))
        count = len(saved) + len(missing)
        print(f"{item['nreg']} · {len(saved)}/{count} · бракує {len(missing)}"
              f" · пізніших або умовних {len(later)} · поза переліком {len(extra)}")
        if args.gaps and missing:
            print("  " + ", ".join(sorted(missing)))
        found += len(saved)
        total += count
    print(f"Разом {found}/{total} · бракує {total - found}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from exc
