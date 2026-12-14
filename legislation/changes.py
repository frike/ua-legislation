"""Compare committed finding snapshots by key, independently of reviewer decisions."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .impact import LABELS, QUIET, change

INDEX = "findings/index.json"
FIELDS = ("id", "change", "label", "source", "article", "target", "before_source", "after_source",
          "before_target", "after_target", "key")


def compare(before, after):
    """Promoting an F identifier to a journal must not create another alert."""
    old, new = ({row["key"]: row for row in rows} for rows in (before, after))
    for key in sorted(old.keys() | new.keys()):
        left, right = old.get(key), new.get(key)
        item = right or left
        past = left and left.get("current")
        now = right and right.get("current")
        if not right:
            reason = "gone"
        elif not left:
            reason = "new" if now and now["matched"] else "unknown"
        elif not past or not now:
            reason = "unknown" if past != now else "same"
        elif any(left.get(k) != right.get(k) for k in ("source", "target", "basis")):
            reason = "metadata"
        else:
            reason = change(past, now)
        yield dict(id=item["id"], change=reason, label=LABELS[reason], source=item["source"],
                   article=item["article"], target=item["target"], key=key,
                   before_source=(past or {}).get("source_edition", ""),
                   after_source=(now or {}).get("source_edition", ""),
                   before_target=(past or {}).get("target_edition", ""),
                   after_target=(now or {}).get("target_edition", ""))


def snapshot(root, rows, since=None):
    """Without a ref, skip commits that only change presentation or promote IDs."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE)

    if since:
        commits = [git("rev-parse", "--verify", "--end-of-options", since + "^{commit}").decode().strip()]
    else:
        if not (root / ".git").exists():
            return "", []
        commits = git("log", "--first-parent", "--format=%H", "--", INDEX).decode().splitlines()
    for sha in commits:
        previous = json.loads(git("show", sha + ":" + INDEX))
        if not isinstance(previous, list) or any("current" not in row for row in previous):
            if since:
                raise ValueError("Цей зріз ще не містить даних для порівняння.")
            break
        delta = list(compare(previous, rows))
        if since or any(r["change"] != "same" for r in delta):
            return sha, delta
    return "", []


def selected(delta, include_all=False):
    return [r for r in delta if include_all or r["change"] not in QUIET]


def export(rows):
    from .analytics import csv_bytes

    return csv_bytes(rows, FIELDS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", help="Compare with this Git commit, e.g. HEAD before an import is committed")
    parser.add_argument("--all", action="store_true", help="Include unchanged and unrelated rows in the audit")
    args = parser.parse_args()
    root = Path.cwd()
    try:
        sha, delta = snapshot(root, json.loads((root / INDEX).read_bytes()), args.since)
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        parser.error(f"Не вдалося прочитати попередній зріз реєстру. {exc}")
    if not sha:
        parser.error("Немає попереднього зрізу реєстру у доступній історії Git.")
    print(f"Зріз {sha[:12]} · для перегляду {len(selected(delta))} з {len(delta)}", file=sys.stderr)
    sys.stdout.buffer.write(export(selected(delta, args.all)))


if __name__ == "__main__":
    main()
