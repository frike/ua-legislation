"""Run from the root of a ua-legislation checkout."""

import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .mirror import load_acts, render, update
from .rada import Client, validate_watchlist
from .replay import replay


def sync(root, watch, client, today):
    # Fetch and validate the full batch before touching any tracked file.
    acts = {}
    for item in watch:
        act = client.fetch(client.card(item), today)
        prior = root / "acts" / str(act.key) / "edition.json"
        if prior.exists() and json.loads(prior.read_bytes())["edition"] > act.meta["edition"]:
            raise ValueError(f"Refusing to roll back {item['nreg']}")
        acts[act.key] = act
    return update(root, render(root, acts, watch))


def main():
    parser = argparse.ArgumentParser(description="Mirror and check the Ukrainian legislation pilot")
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("sync", help="Refresh all watched acts and reports")
    fetch.add_argument("--offline", action="store_true", help="Use only .cache/rada")
    commands.add_parser("check", help="Verify texts, checksums and reports offline")
    commands.add_parser("report", help="Regenerate reports after a review")
    demo = commands.add_parser("replay", help="Reproduce the 2015 and 2025 cases")
    demo.add_argument("--source", choices=["git", "cache", "rada"], default="git")
    args = parser.parse_args()
    root = Path.cwd()
    cache = root / ".cache/rada"
    watch = validate_watchlist(json.loads((root / "watchlist.json").read_bytes()))
    if args.command == "replay":
        client = None if args.source == "git" else Client(cache, offline=args.source == "cache")
        replay(watch, client)
        return
    if args.command == "sync":
        changed = sync(root, watch, Client(cache, args.offline), datetime.now(ZoneInfo("Europe/Kyiv")).date())
    else:
        outputs = render(root, load_acts(root, watch), watch)
        changed = update(root, outputs, check=args.command == "check")
    print(f"Актів у пілоті TXT — {len(watch)} · файлів змінено — {len(changed)}")
    for path in changed:
        print(path)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Помилка: {exc}") from exc
