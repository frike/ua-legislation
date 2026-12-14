"""Reconcile archive signatures with the watched acts without network access."""

import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote

from .mirror import load_acts, update
from .rada import validate_watchlist

REPORT = Path("archive/INVENTORY.md")
# Annexes may follow the signature. Numbers within amendment notes are unrelated.
SIGNATURE = re.compile(
    r"^м\.\s*Київ,?\s+\d{1,2}\s+[а-яіїєґ]+\s+\d{4}\s+(?:року|р\.)\s+"
    r"[N№]\s*(\d+[а-яіїєґ]?(?:-[IVXLCDM]+|/\d{2}-ВР))[ \t]*$",
    re.MULTILINE,
)


def signatures(text):
    return [(m[1], text.count("\n", 0, m.start(1)) + 1) for m in SIGNATURE.finditer(text)]


def inventory(root):
    watch = validate_watchlist(json.loads((root / "watchlist.json").read_bytes()))
    acts = load_acts(root, watch)
    entries = {}
    for path in (root / "archive/2015").rglob("*.txt"):
        name = unicodedata.normalize("NFC", path.relative_to(root / "archive").as_posix())
        if name in entries:
            raise ValueError(f"Duplicate archive path: {name}")
        entries[name] = signatures(path.read_text(encoding="utf-8-sig"))
    if not entries:
        raise ValueError("No archived texts found")
    return render(entries, [act.meta for act in acts.values()])


def render(entries, records):
    watched = defaultdict(list)
    for meta in records:
        watched[meta["number"]].append(meta)
    counts = Counter(n for matches in entries.values() for n, _ in matches)
    missing = ambiguous = linked = 0
    rows = []
    for path, matches in sorted(entries.items()):
        label = path.removeprefix("2015/").removesuffix(".txt")
        label = label.replace("[", r"\[").replace("]", r"\]").replace("|", r"\|")
        href = quote(path)
        number = ", ".join(n for n, _ in matches) or "Не знайдено"
        if len(matches) == 1:
            href += f"#L{matches[0][1]}"
        if not matches:
            missing += 1
            result = "Звірити вручну"
        elif len(matches) > 1 or counts[number] > 1 or len(watched[number]) > 1:
            ambiguous += 1
            result = "Неоднозначно, звірити вручну"
        elif watched[number]:
            linked += 1
            meta = watched[number][0]
            result = f"[{meta['nreg']} · {meta['dokid']}](../acts/{meta['dokid']}/edition.json)"
        else:
            result = "Поза переліком"
        rows.append(f"| [{label}]({href}) | {number} | {result} |")

    unique = len(entries) - missing - ambiguous
    return "\n".join([
        "# Ідентифікатори актів з архіву 2015 року", "",
        f"Текстів — {len(entries)}. Однозначних номерів — {unique}. "
        f"У [переліку спостереження](../watchlist.json) — {linked}, поза ним — {unique - linked}. "
        f"Без розпізнаного номера — {missing}, неоднозначних — {ambiguous}.", "",
        "Зіставляємо повні номери актів біля дати після «м. Київ». "
        "Посилання на архівний текст веде до номера, якщо розпізнано один підпис. "
        "Збіг номера не підтверджує чинності чи збігу редакцій.", "",
        "Для двох текстів без номера в підписі окремо звірено картки ВРУ. "
        "[Усі 66 ідентифікаторів](../reports/data/archive.csv) · "
        "[Умови зіставлення](../reports/METHOD.md).", "",
        "Оновити перелік можна командою `python3 -m legislation.inventory`.", "",
        "| Архівний текст | Номер акта | Зіставлення (nreg · dokid) |",
        "| --- | --- | --- |", *rows, "",
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if the inventory is stale")
    args = parser.parse_args()
    root = Path.cwd()
    changed = update(root, {REPORT: inventory(root).encode("utf-8")}, check=args.check)
    print(f"{REPORT} · " + ("оновлено" if changed else "без змін"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
