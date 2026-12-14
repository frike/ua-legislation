"""Deterministic files for Git. Human review records are never generated or edited."""

import json
from pathlib import Path
from urllib.parse import quote

from .checks import body, scan
from .impact import LABELS
from .rada import Act, digest, normalize

from .cases import combined, STATUS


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
                  "[Переглянути результати звірки за рядками](../primary/headings.csv)", "",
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


def register(rows):
    lines = [
        "# Реєстр можливих неузгодженостей", "",
        "У кожній справі окремо зафіксовано спостереження й оцінку. Згадка акта, який "
        "втратив чинність, може мати історичне або перехідне пояснення. "
        "Відсутність збігу після оновлення не закриває справу.", "",
        "[Дані JSON](index.json) · [Як перевірити й закрити справу](../CONTRIBUTING.md) · "
        "[Звіти](../reports/README.md)", "",
        "Ідентифікатори F- позначають автоматичні збіги. UA- позначає справи з журналом. "
        "Для пошуку за обома актами й цитатою є [локальний сайт](../docs/SITE.md).", "",
        "[Типи знахідок](../reports/README.md#типи-знахідок) · "
        "[Нові й змінені](http://127.0.0.1:8765/?queue=updates) · "
        "[Типи посилань](../reports/README.md#типи-посилань) · "
        "[Виправлення розбору](exclusions.json)", "",
        "| Справа | Джерело | З чим порівнюємо | Тип знахідки | Стан |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        key = row["id"]
        second = (row["current"] or {}).get("comparison", {}).get("target_article")
        target = row["target"] if row["source_id"] != row["target_id"] else "Той самий документ"
        lines.append(f"| [{key}](#{key.lower().replace(':', '')}) | {row['source']} · ст. {row['article']} "
                     f"| {target}{' · ст. ' + second if second else ''} | {row['rule_label']} | {row['label']} |")
    for row in rows:
        facts = row["current"]
        history = row["history"]
        key = row["id"]
        lines.extend(["", f"## {key}", "", f"**{row['label']}**", ""])
        kind = row["classification"]
        origin = " за попереднім уривком" if kind["origin"] == "history" else ""
        clue = f" · ознака «{kind['cue']}»" if kind["cue"] else ""
        lines += [f"**{row['rule_label']}**", ""]
        if row["rule"] == "repealed":
            lines += [f"Тип посилання{origin} — {kind['label']}{clue}.", ""]
        comparison = (facts or {}).get("comparison", {})
        if comparison:
            lines += [comparison["summary"], ""]
        if row["namesakes"]:
            links = ", ".join(f"[№ {n['number'] or n['nreg']}](../primary/text/{n['dokid']}.txt)"
                              for n in row["namesakes"])
            lines += [f"У корпусі є інший чинний акт з такою самою назвою — {links}. "
                      "Збіг назв не встановлює правонаступництва.", ""]
        if facts:
            anchor = f"#L{facts['line']}" if facts["line"] else ""
            filename = (f"primary/text/{row['source_id']}.txt" if row["scope"] == "primary"
                        else f"acts/{row['source_id']}/text.txt")
            lines.extend([
                f"[{row['source']} · ст. {row['article']}](../{filename}{anchor}) · "
                f"[Редакція {facts['source_edition']}]({facts['source_url']})", "",
            ])
            if row["event"]:
                lines += [f"[{row['target']} · редакція {facts['target_edition']}]({facts['target_url']}) · "
                          f"згаданий акт втратив чинність {row['event']}.", ""]
            if row["basis"]:
                lines += ["Підстава — " + ", ".join(
                    f"[{law}](https://zakon.rada.gov.ua/laws/show/{quote(law)})"
                    for law in row["basis"]), ""]
            if facts["quote"]:
                lines.extend([f"> {facts['quote']}", ""])
            if comparison.get("target_line"):
                where = f"../primary/text/{row['target_id']}.txt#L{comparison['target_line']}"
                lines += [f"[{row['target']} · ст. {comparison['target_article']}]({where}) · "
                          f"[Редакція {facts['target_edition']}]({facts['target_url']})", "",
                          f"> {comparison['target_quote']}", ""]
        if history:
            if row.get("review_change") and row["review_change"] != "same":
                lines += [f"Від останнього запису в журналі · {LABELS[row['review_change']]}.", ""]
            lines += [f"[Хронологія та відбитки обох текстів](reviews/{key}.json)", ""]
            for item in history:
                lines += [f"- {item['on']} · {STATUS[item['status']]} · {item['note']}"]
            lines += [""]
        lines += [f"Ключ `{row['key']}`", ""]
    return "\n".join(lines).rstrip() + "\n"


def render(root, acts, watch):
    hits = scan(acts, watch)
    result = {path: data for act in acts.values() for path, data in files(act).items()}
    result[Path("acts/README.md")] = catalogue(acts).encode()
    cases, extras = combined(root, watch, acts, hits)
    result.update(extras)
    result[Path("findings/README.md")] = register(cases).encode()
    result[Path("findings/index.json")] = encoded(cases)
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
