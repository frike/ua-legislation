"""Version-bound case decisions. The scanner never writes a human decision."""

import argparse
import json
import re
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .categories import add_namesakes, classify
from .checks import scan
from .rada import digest, validate_watchlist

STATUS = {
    "needs_review": "Потребує перевірки",
    "confirmed": "Підтверджено рецензентом",
    "dismissed": "Відхилено з поясненням",
    "resolved": "Усунено",
    "reopened": "Редакція змінилася, потрібна повторна перевірка",
    "absent": "Збігу немає, усунення не підтверджено",
    "untracked": "Немає даних для перевірки",
}
DECISIONS = ("needs_review", "confirmed", "dismissed", "resolved")


def observation(key, acts, hit):
    kind, src, article, dst, event = key.split(":")
    if kind != "repealed" or not re.fullmatch(r"\d+(?:-\d+)?", article):
        raise ValueError(f"Unknown rule {key}")
    date.fromisoformat(event)
    a, b = acts[int(src)].meta, acts[int(dst)].meta
    fp = digest("\n".join([key, a["sha256"], b["sha256"]]).encode())
    if hit and (hit.key != key or hit.fingerprint != fp):
        raise ValueError("Current texts and observation disagree")
    return dict(fingerprint=fp, matched=bool(hit), source_edition=a["edition"],
                anchor=hit.anchor if hit else "", storage=a.get("storage", "watch"),
                target_edition=b["edition"], source_url=a["source"], target_url=b["source"],
                source_sha256=a["sha256"], target_sha256=b["sha256"],
                line=hit.line if hit else None, quote=hit.passage if hit else "",
                reference=hit.reference if hit else "")


def validate(record):
    events = record["history"]
    if not events or events[0]["status"] != "needs_review" or not events[0]["matched"]:
        raise ValueError("A case opens with a documented match")
    previous = None
    last_seen = events[0]
    for event in events:
        status = event["status"]
        day = date.fromisoformat(event["on"])
        if previous and day < previous:
            raise ValueError("Out-of-order decision")
        previous = day
        fp = digest("\n".join([record["key"], event["source_sha256"], event["target_sha256"]]).encode())
        if (event["fingerprint"] != fp or status not in DECISIONS or not event["note"].strip()
                or not event["reviewer"].strip() or bool(event["quote"]) != event["matched"]):
            raise ValueError("Incomplete decision")
        if status == "resolved":
            side = "source" if event["evidence"] == event["source_url"] else "target"
            if event["matched"] or event[side + "_sha256"] == last_seen[side + "_sha256"]:
                raise ValueError("Cannot resolve without changed evidence and a missing match")
        elif status in {"confirmed", "dismissed"} and not event["matched"]:
            raise ValueError("No current match to adjudicate")
        if status != "needs_review" and event["evidence"] not in (event["source_url"], event["target_url"]):
            raise ValueError("Decision must cite a dated source or target")
        if event["matched"]:
            last_seen = event


def decide(record, facts, status, note, reviewer, on, evidence=""):
    event = dict(on=on, status=status, note=note, reviewer=reviewer, evidence=evidence, **facts)
    result = dict(key=record["key"], history=[*record.get("history", []), event])
    if "scope" in record:
        result["scope"] = record["scope"]
    validate(result)
    return result


def state(last, current):
    if current is None:
        return "untracked"
    if not current["matched"]:
        if last and last["status"] == "resolved" and same_versions(last, current):
            return "resolved"
        return "absent"
    if not last:
        return "needs_review"
    if not same_versions(last, current) or not last["matched"]:
        return "reopened"
    return last["status"]


def same_versions(left, right):
    return all(left[k] == right[k] for k in ("fingerprint", "source_edition", "target_edition"))


def catalogue(root, acts, hits, scope="watch"):
    records = {}
    for path in sorted((root / "findings/reviews").glob("*.json")):
        record = json.loads(path.read_bytes())
        if record.get("scope", "watch") not in {"watch", "primary"}:
            raise ValueError(f"Unknown scope in {path}")
        if record.get("scope", "watch") != scope:
            continue
        key = record["key"]
        validate(record)
        if key in records or not re.fullmatch(r"UA-\d{4,}", path.stem):
            raise ValueError(f"Duplicate key or invalid case ID {path}")
        records[key] = (path.stem, record["history"])
    rows = []
    for key in sorted(set(hits) | records.keys()):
        name, history = records.get(key, ("F-" + digest(key.encode())[:10], []))
        last = history[-1] if history else None
        _, src, article, dst, event = key.split(":")
        a, b = acts.get(int(src)), acts.get(int(dst))
        facts = observation(key, acts, hits.get(key)) if a and b else None
        if facts and facts["matched"] and last and last["matched"] and same_versions(last, facts):
            if last["quote"] != facts["quote"] or last["line"] != facts["line"]:
                raise ValueError(f"Observation disagrees with saved passage for {name}")
        status = state(last, facts)
        rows.append(dict(id=name, key=key, scope=scope, status=status, label=STATUS[status],
                         article=article, event=event, source_id=int(src), target_id=int(dst),
                         source=a.meta["title"] if a else src, target=b.meta["title"] if b else dst,
                         basis=b.meta["basis"] if b else [], classification=classify(facts, history),
                         namesakes=[], current=facts, history=history))
    return sorted(rows, key=lambda row: row["id"])


def combined(root, watch, pilot, hits):
    """Keep the original TXT evidence for pilot keys and route new cases by provenance."""
    from .screen import screen

    watched = catalogue(root, pilot, hits)
    if not (root / "primary/manifest.json").exists():
        return watched, {}
    acts, matches, outputs = screen(root, watch, pilot)
    other = catalogue(root, acts, matches, "primary")
    registered = [r for r in watched + other if r["history"]]
    if len(registered) != len({r["key"] for r in registered}):
        raise ValueError("Duplicate case key across collections")
    rows = {r["key"]: r for r in other + watched}
    rows.update({r["key"]: r for r in registered})
    for k, item in rows.items():
        if k in matches and item["scope"] == "watch" and item["current"]:
            hit = matches[k]
            facts = item["current"]
            if (facts["source_edition"] == hit.source.meta["edition"]
                    and facts["target_edition"] == hit.target.meta["edition"] and facts["matched"]):
                facts["anchor"] = hit.anchor
    result = sorted(rows.values(), key=lambda r: (not r["history"], r["source"], r["article"], r["id"]))
    add_namesakes(result, acts)
    if len({r["id"] for r in result}) != len(result):
        raise ValueError("Nonunique finding ID")
    return result, outputs


def main():
    from .mirror import encoded, load_acts, update

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_id")
    parser.add_argument("status", choices=DECISIONS)
    parser.add_argument("--key", help="Required for a new case")
    parser.add_argument("--note", required=True)
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--cite", choices=("source", "target"))
    args = parser.parse_args()
    if not re.fullmatch(r"UA-\d{4,}", args.case_id):
        parser.error("Use a case ID such as UA-0001")
    root = Path.cwd()
    watch = validate_watchlist(json.loads(Path("watchlist.json").read_bytes()))
    acts = load_acts(root, watch)
    cases, _ = combined(root, watch, acts, scan(acts, watch))
    by_key = {r["key"]: r for r in cases}
    path = Path("findings/reviews") / (args.case_id + ".json")
    if path.exists():
        record = json.loads(path.read_bytes())
        if args.key and args.key != record["key"]:
            parser.error("Cannot change a case key")
    else:
        if not args.key or args.key not in by_key or not (by_key[args.key]["current"] or {}).get("matched"):
            parser.error("Opening a case requires a current match")
        if by_key[args.key]["history"]:
            parser.error("A case with this key already exists")
        record = {"key": args.key, "scope": by_key[args.key]["scope"]}
    key = record["key"]
    facts = by_key[key]["current"]
    if not facts:
        parser.error("Missing source or target for this case")
    evidence = facts[args.cite + "_url"] if args.cite else ""
    today = datetime.now(ZoneInfo("Europe/Kyiv")).date().isoformat()
    result = decide(record, facts, args.status, args.note, args.reviewer, today, evidence)
    update(root, {path: encoded(result)})
    print(path)


if __name__ == "__main__":
    main()
