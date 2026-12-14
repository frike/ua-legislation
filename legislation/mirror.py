"""Deterministic files for Git. Human review records are never generated or edited."""

import json
from pathlib import Path
from urllib.parse import quote

from .checks import body, scan
from .rada import Act, digest, normalize

STATUS = {
    "needs_review": "Потребує перевірки",
    "confirmed": "Підтверджено рецензентом",
    "dismissed": "Відхилено з поясненням",
    "resolved": "Вирішено",
}


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


def files(act):
    prefix = Path("acts") / str(act.key)
    return {prefix / "text.txt": act.text, prefix / "edition.json": encoded(act.meta)}


def load_acts(root, watch):
    acts = {}
    for item in watch:
        path = root / "acts" / str(item["dokid"])
        meta = json.loads((path / "edition.json").read_bytes())
        text = (path / "text.txt").read_bytes()
        if (meta["dokid"], meta["nreg"]) != (item["dokid"], item["nreg"]):
            raise ValueError(f"Unexpected document in {path}")
        if digest(text) != meta["sha256"] or normalize(text, meta["number"]) != text:
            raise ValueError(f"Invalid content in {path}")
        acts[item["dokid"]] = Act(meta, text)
    return acts


def catalogue(acts):
    lines = [
        "# Тексти актів", "",
        "Джерело — [Верховна Рада України](https://data.rada.gov.ua/open/data/doc-update). "
        "Це неофіційна копія. Дата редакції та дата завантаження можуть відрізнятися.", "",
        "| Акт | Редакція ВРУ | Стан за карткою | Дані |",
        "| --- | --- | --- | --- |",
    ]
    for key, act in sorted(acts.items()):
        m = act.meta
        state = "Чинний" if not m["repealed_on"] else f"Втратив чинність {m['repealed_on']}"
        lines.append(
            f"| [{m['title']}]({key}/text.txt) № {m['number']} "
            f"| [{m['edition']}]({m['source']}) | {state} "
            f"| [Метадані]({key}/edition.json) |"
        )
    lines.extend(["", "## Нумерація, яка потребує звірки з HTML", "",
                  "Якщо номер статті повторюється або послідовність номерів порушена, "
                  "перевірка посилань пропускає такі статті. Посилання ведуть до рядків "
                  "у TXT. Номери в них можуть втратити надрядкові символи.", ""])
    for key, act in sorted(acts.items()):
        _, excluded = body(act)
        if excluded:
            links = ", ".join(f"[{label} · рядок {line}]({key}/text.txt#L{line})"
                              for label, line in excluded)
            lines.append(f"- № {act.meta['number']} — {links}")
    return "\n".join(lines).rstrip() + "\n"


def register(root, hits):
    lines = [
        "# Посилання, які варто перевірити", "",
        "Збіг означає, що в тексті згадано акт, який втратив чинність. "
        "Правові наслідки та можливі винятки потребують окремої оцінки.", "",
        f"Збігів у поточних редакціях — {len(hits)}.", "",
    ]
    reviews = {}
    for path in sorted((root / "findings/reviews").glob("*.json")):
        record = json.loads(path.read_bytes())
        key = record["key"]
        if key in reviews or record["status"] not in STATUS or not record["note"].strip():
            raise ValueError(f"Invalid or duplicate review in {path}")
        reviews[key] = (path, record)

    for key, hit in hits.items():
        name, status, note = key, STATUS["needs_review"], ""
        if key in reviews:
            path, review = reviews.pop(key)
            name = f"[{path.stem}](reviews/{path.name})"
            status = (STATUS[review["status"]] if review["fingerprint"] == hit.fingerprint
                      else "Редакція змінилася, потрібна повторна перевірка")
            note = review["note"]
        a, b = hit.source.meta, hit.target.meta
        grounds = ", ".join(f"[{law}](https://zakon.rada.gov.ua/laws/show/{quote(law)})"
                            for law in b["basis"])
        lines.extend([
            f"## {name} · {status}", "",
            f"**[{a['title']}](../acts/{a['dokid']}/text.txt#L{hit.line}), "
            f"стаття {hit.article}** · [Редакція від {a['edition']}]({a['source']})", "",
            f"> {hit.passage.replace(hit.reference, '**' + hit.reference + '**', 1)}", "",
            f"[{b['title']}]({b['source']}) втратив чинність {b['repealed_on']}. "
            f"Підстава — {grounds}.", "",
        ])
        if note:
            lines.extend([note, ""])
        lines.extend([f"Ключ \x60{key}\x60 · Відбиток \x60{hit.fingerprint}\x60", ""])

    if reviews:
        lines.extend(["## Раніше зареєстровані випадки без поточного збігу", "",
                      "Відсутність збігу не означає автоматичного вирішення.", ""])
        for path, _ in reviews.values():
            lines.append(f"- [{path.stem}](reviews/{path.name})")
    return "\n".join(lines).rstrip() + "\n"


def render(root, acts, watch):
    hits = scan(acts, watch)
    result = {path: data for act in acts.values() for path, data in files(act).items()}
    result[Path("acts/README.md")] = catalogue(acts).encode()
    result[Path("findings/README.md")] = register(root, hits).encode()
    return result


def update(root, outputs, *, check=False):
    changed = []
    for path, data in outputs.items():
        dest = root / path
        if not dest.exists() or dest.read_bytes() != data:
            changed.append(path)
    if check and changed:
        raise ValueError("Stale generated files: " + ", ".join(map(str, changed)))
    for path in changed:
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        tmp.write_bytes(outputs[path])
        tmp.replace(dest)
    return changed
