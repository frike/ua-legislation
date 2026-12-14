"""Build or verify the dated public reports from the repository root."""

import argparse
import csv
import io
import json
from collections import Counter
from pathlib import Path

from .categories import TYPES
from .editions import source
from .issues import RULES
from .mirror import encoded, update
from .primary import read_index as primary_index
from .rada import digest
from .snapshots import build, legacy_dates, pilot

REPORT = Path("reports")
DATA = REPORT / "data"
MANIFEST = REPORT / "manifest.json"
BULK = ("changes", "daily", "archive", "references")
CHANGE_COLUMNS = ("kind", "nreg", "title", "ed", "edition", "before", "after", "in_previous_index", "source")
FINDING_COLUMNS = ("id", "status", "label", "title", "article", "reference", "source_edition", "target",
                   "target_edition", "event", "matched", "quote", "source", "target_url", "fingerprint",
                   "source_id", "target_id", "basis", "category", "category_label", "category_cue",
                   "category_origin", "namesakes", "rule", "rule_label", "source_line", "target_article",
                   "target_line", "target_quote", "target_reference", "term", "summary")


def csv_bytes(rows, fields=None):
    if not rows and not fields:
        raise ValueError("Empty table without column names")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields or rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        if any(str(value).lstrip().startswith(("=", "+", "-", "@")) for value in row.values()):
            raise ValueError("Unsafe formula-like CSV cell")
        writer.writerow(row)
    return output.getvalue().encode()


def rows_from(data):
    return list(csv.DictReader(io.StringIO(data.decode(), newline="")))


def missing(archive, editions, history, primary=()):
    """Union of observed gaps, minus dates held by any of the three collections."""
    acts = {}
    absent = {}
    held = {(r["nreg"], r["edition"]) for r in primary}
    for row in archive:
        nreg = row["nreg"]
        acts[nreg] = row
        held.update((nreg, day) for day in history[row["path"]])
        for day in row["missing_dates"].split():
            absent[nreg, day] = "index"
    for row in editions:
        nreg = row["nreg"]
        if nreg in acts and acts[nreg]["dokid"] != row["dokid"]:
            raise ValueError(f"Different dokid for {nreg}")
        acts[nreg] = row
        key = nreg, row["edition"]
        if row["status"] in {"saved", "extra"}:
            held.add(key)
        elif row["status"] == "gap":
            absent[key] = "both" if key in absent else "card"
    return [dict(dokid=acts[nreg]["dokid"], nreg=nreg, title=acts[nreg]["title"], edition=day,
                 listed_by=absent[nreg, day], source=source(nreg, day.replace("-", "")))
            for nreg, day in sorted(absent.keys() - held)]


def finding_rows(cases):
    rows = []
    for r in cases:
        facts = r["current"] or {}
        kind = r["classification"]
        second = facts.get("comparison", {})
        rows.append(dict(id=r["id"], status=r["status"], label=r["label"], title=r["source"],
                         article=r["article"], reference=facts.get("reference", ""),
                         source_edition=facts.get("source_edition", ""),
                         target=r["target"], target_edition=facts.get("target_edition", ""),
                         event=r["event"], matched=str(facts.get("matched", "")),
                         quote=facts.get("quote", ""), source=facts.get("source_url", ""),
                         target_url=facts.get("target_url", ""), fingerprint=facts.get("fingerprint", ""),
                         source_id=str(r["source_id"]), target_id=str(r["target_id"]), basis=" ".join(r["basis"]),
                         category=kind["code"], category_label=kind["label"], category_cue=kind["cue"],
                         category_origin=kind["origin"], namesakes=" ".join(n["nreg"] for n in r["namesakes"]),
                         rule=r["rule"], rule_label=r["rule_label"], source_line=str(facts.get("line") or ""),
                         target_article=second.get("target_article", ""), target_line=str(second.get("target_line") or ""),
                         target_quote=second.get("target_quote", ""), target_reference=second.get("target_reference", ""),
                         term=second.get("term", ""), summary=second.get("summary", "")))
    return rows


def tables(config, cache=None):
    if cache:
        raw, meta = build(config, cache)
        payload = {name: csv_bytes(raw[name], CHANGE_COLUMNS if name == "changes" else None)
                   for name in BULK}
    else:
        meta = json.loads(MANIFEST.read_bytes())
        if config != meta["sources"]:
            raise ValueError("Changed inputs. Rebuild the snapshot with --rebuild")
        payload = {name: (DATA / f"{name}.csv").read_bytes() for name in BULK}
        for name, data in payload.items():
            if digest(data) != meta["tables"][name]:
                raise ValueError(f"{name}.csv differs from its manifest")
    payload["editions"] = csv_bytes(pilot(config))
    result = {name: rows_from(data) for name, data in payload.items()}
    bulk = primary_index()
    result["missing"] = missing(result["archive"], result["editions"], legacy_dates(config["archive"]),
                                bulk.values())
    meta["primary"] = json.loads(Path("primary/manifest.json").read_bytes())
    payload["missing"] = csv_bytes(result["missing"], ["dokid", "nreg", "title", "edition", "listed_by", "source"])
    result["cases"] = finding_rows(json.loads(Path("findings/index.json").read_bytes()))
    payload["cases"] = csv_bytes(result["cases"], FINDING_COLUMNS)
    meta["tables"] = {name: digest(data) for name, data in payload.items()}
    files = {DATA / f"{name}.csv": data for name, data in payload.items()}
    files[MANIFEST] = encoded(meta)
    return files, result, meta


def groups(rows, field):
    result = {}
    for row in rows:
        result.setdefault(row[field], []).append(row)
    return result


def totals(tables, meta):
    changes = tables["changes"]
    kinds = Counter(r["kind"] for r in changes)
    added = [r for r in changes if r["kind"] == "added"]
    dates = Counter(r["status"] for r in tables["editions"])
    references = tables["references"]
    counts = meta["counts"]
    if counts["previous"]["pairs"] + len(added) - kinds["removed"] != counts["index"]["pairs"]:
        raise ValueError("The changes do not reconcile the two indexes")
    archive = tables["archive"]
    benchmark = json.loads(Path(meta["sources"]["texts"]["benchmark"]).read_bytes())
    if (len(references) != benchmark["links"] or meta["sha256"]["texts"] != benchmark["sha256"]
            or any({int(row["dokid"]) for row in references if row["signal"] == signal}
                   != set(benchmark["dokid_by_signal"][signal]) for signal in ("both", "link_only"))):
        raise ValueError("The reference ledger and benchmark disagree")
    return dict(pairs=counts["index"]["pairs"], documents=counts["index"]["documents"],
                primary=meta["primary"]["listed"], primary_links=meta["primary"]["links"],
                case_docs=len(groups(tables["cases"], "source_id")),
                case_targets=len(groups(tables["cases"], "target_id")),
                missing=len(tables["missing"]), missing_docs=len(groups(tables["missing"], "nreg")),
                union_docs=len(groups(tables["archive"] + tables["editions"], "nreg")),
                changed_docs=len(groups(changes, "nreg")), added=len(added),
                added_docs=len(groups(added, "nreg")),
                new_docs=len({r["nreg"] for r in added if r["in_previous_index"] == "0"}),
                removed=kinds["removed"], time=kinds["time"], date=kinds["date"],
                earlier=sum(r["after"] < r["before"] for r in changes if r["kind"] in {"date", "time"}),
                archive_docs=len(archive), archive_missing=sum(int(r["missing"]) for r in archive),
                archive_newer=sum(int(r["newer"]) for r in archive),
                archive_total=sum(int(r["archived"]) for r in archive),
                overlap=sum(int(r["overlap"]) for r in archive),
                archive_incomplete=sum(int(r["missing"]) > 0 for r in archive),
                saved=dates["saved"], gaps=dates["gap"], later=dates["later"],
                symbolic=dates["symbolic"], extra=dates["extra"],
                watched=len(groups(tables["editions"], "nreg")),
                current=sum(r["current"] == r["git_edition"]
                            for r in (v[0] for v in groups(tables["editions"], "nreg").values())),
                links=len(references), linked_docs=len(groups(references, "dokid")),
                anchored=sum(bool(r["anchor"]) for r in references),
                only=len({r["dokid"] for r in references if r["signal"] == "link_only"}),
                corpus=benchmark["documents"] - int(benchmark["target_excluded"]))


def markdown(data, meta, s):
    cfg = meta["sources"]
    a, b = cfg["previous"]["date"], cfg["index"]["date"]
    daily = data["daily"]
    pairs = f"{s['pairs']:,}".replace(",", " ")
    documents = f"{s['documents']:,}".replace(",", " ")
    graph = json.loads((REPORT / "graph.json").read_bytes())
    lines = [
        "# Законодавство України · дані та звіти", "",
        "[Завантажити інтерактивний звіт](index.html?raw=1) · [Джерела та методика](METHOD.md) · "
        "[Контрольні суми](manifest.json)", "",
        "Збережіть HTML і відкрийте у браузері. Пошук, фільтри й експорт вибірки працюють без мережі. "
        "Онлайн потрібен для переходу до першоджерел.", "",
        "## Справи за редакціями", "",
        f"У [корпусі](../primary/README.md) {s['primary']:,} первинних актів і {s['primary_links']:,} ".replace(",", " ") +
        f"явних посилань. Знахідок у реєстрі — {len(data['cases'])}. "
        "Для пошуку є [сайт](../docs/SITE.md).", "",
        "[Реєстр з цитатами та хронологією](../findings/README.md) · [Рядки CSV](data/cases.csv)", "",
        "Окремо перевірено [акти інших видавників](../regulations/README.md). "
        "[Прямі згадки Господарського кодексу](../regulations/mentions.csv) обліковуються окремо від справ.", "",
        "### Типи знахідок", "",
        "Уривки показують розбіжності та можливі помилки. Визначення можуть мати різні сфери дії. "
        "Знахідки потребують перевірки в контексті обох положень.", "",
        "| Тип | Кількість | Приклад |", "| --- | ---: | --- |",
    ]
    for code, (label, _) in RULES.items():
        items = [r for r in data["cases"] if r["rule"] == code]
        if items:
            first = items[0]["id"]
            lines.append(f"| [{label}](http://127.0.0.1:8765/?rule={code}) | {len(items)} | "
                         f"[{first}](../findings/README.md#{first.lower()}) |")
    lines += [
        "", "### Типи посилань", "",
        "Тип визначено автоматично за одним уривком. У колонці про однойменні акти враховано "
        "інші документи зі статусом «Чинний» у поточному наборі ВРУ. Збіг назв не визначає, "
        "на який саме документ мав посилатися автор.", "",
        "| Тип | Знахідки | Редакція пізніша за втрату чинності | Є однойменний акт |",
        "| --- | ---: | ---: | ---: |",
    ]
    for kind, group in sorted(groups(data["cases"], "category").items(), key=lambda pair: (-len(pair[1]), pair[0])):
        later = sum(bool(r["event"]) and r["source_edition"] > r["event"] for r in group)
        same = sum(bool(r["namesakes"]) for r in group)
        lines.append(f"| [{TYPES[kind][0]}](http://127.0.0.1:8765/?category={kind}) | "
                     f"{len(group)} | {later} | {same} |")
    lines += [
        "", "Посилання на типи відкривають [локальний сайт](../docs/SITE.md). "
        "[Ознаки та пріоритет правил](../legislation/categories.py) · "
        "[Виправлення розбору](../findings/exclusions.json)", "",
        "### Справи з журналом", "",
        "| Справа | Джерело | Стаття | Тип знахідки | Стан |", "| --- | --- | --- | --- | --- |",
    ]
    for r in data["cases"]:
        if not r["id"].startswith("UA-"):
            continue
        lines.append(f"| {r['id']} | [{r['title']}]({r['source']}) | {r['article']} | "
                     f"[{r['rule_label']}](../findings/README.md#{r['id'].lower()}) | {r['label']} |")
    lines += [
        "", "## Карта зв’язків", "",
        f"Із {graph['document']} карток принаймні один зв’язок мають {graph['connected']}. "
        f"Файл ВРУ містить {graph['relation']} рядків зв’язків. Без відповідної картки з одного "
        f"боку залишилося {len(graph['unmatched'])} рядків. [Деталі зрізу](graph.json) · "
        "[Запити до локальної бази](METHOD.md#карта-звязків)", "",
        f"## Зміни в реєстрі редакцій · {a} → {b}", "",
        f"У другому файлі ВРУ **{documents}** документів. Кількість пар «документ і код редакції» "
        f"становить **{pairs}**. Відмінності між файлами є для **{s['changed_docs']}** документів. "
        "Один документ може потрапити до кількох рядків таблиці.", "",
        "| Що змінилося | Пар |", "| --- | ---: |",
        f"| З’явилася пара | {s['added']} |", f"| Зникла пара | {s['removed']} |",
        f"| Змінилася дата в полі modified | {s['date']} |",
        f"| Змінився лише час у межах доби | {s['time']} |", "",
        f"Нові пари належать {s['added_docs']} документам. Із них {s['new_docs']} не було в попередньому файлі. "
        f"У {s['earlier']} пар позначка часу стала ранішою. Зміна позначки не доводить зміни тексту.", "",
        "[Усі відмінності CSV](data/changes.csv) · [Розподіл за днями CSV](data/daily.csv)", "",
        "| Інтервал | За датою оновлення запису | За датою редакції |", "| --- | ---: | ---: |",
    ]
    for i in range(0, len(daily), 7):
        week = daily[i:i + 7]
        lines.append(f"| {week[0]['day']} — {week[-1]['day']} | "
                     f"{sum(int(r['modified_pairs']) for r in week)} | "
                     f"{sum(int(r['edition_pairs']) for r in week)} |")
    lines += [
        "", "Обидві колонки — розподіл пар з одного, пізнішого файлу за різними датами. "
        "Останній день охоплює лише час до публікації зрізу.", "",
        "## Прогалини в історії вибраних актів", "",
        f"Для {s['union_docs']} актів архіву та пілоту вилучено повтори й дати, наявні в архіві, "
        f"дзеркалі TXT або поточному корпусі HTML. Залишилося **{s['missing']}** пар "
        f"«акт і дата» для {s['missing_docs']} актів. [Завантажити окремі дати CSV](data/missing.csv). "
        "Для кожної пари є джерело та адреса для запиту тексту. Доступність файлів не перевіряли.", "",
        "## Архів 2015 року", "",
        f"Зіставлено {s['archive_docs']} текстів. Із {s['archive_total']} дат у заголовках комітів "
        f"{s['overlap']} є в реєстрі. Для {s['archive_incomplete']} актів у реєстрі є додаткові дати. "
        f"Разом їх **{s['archive_missing']}**, з них {s['archive_newer']} пізніші за найбільшу архівну "
        "дату відповідного акта.", "",
        "| Акт | Дат у Git | Спільних дат | Лише у ВРУ | З них пізніших |", "| --- | ---: | ---: | ---: | ---: |",
    ]
    for r in data["archive"][:5]:
        lines.append(f"| [{r['title']}]({r['source']}) | {r['archived']} | {r['overlap']} "
                     f"| {r['missing']} | {r['newer']} |")
    lines += ["", "[Зіставлення всіх архівних текстів і переліки дат CSV](data/archive.csv)", "",
              "## Нове дзеркало Git", "",
              f"Збігається дата останньої редакції для **{s['current']} з {s['watched']}** актів. "
              f"Збережено {s['saved']} з {s['saved'] + s['gaps']} дат до поточних редакцій включно. "
              f"Відсутні **{s['gaps']}**. Окремо враховано пізніші дати ({s['later']}), "
              f"умовні позначки ({s['symbolic']}) та дати поза картками ({s['extra']}).", "",
              "| № акта | Редакція в Git | Редакція в картці | Є в Git | Відсутні |",
              "| --- | --- | --- | ---: | ---: |"]
    for rows in groups(data["editions"], "nreg").values():
        r = rows[0]
        counts = Counter(j["status"] for j in rows)
        lines.append(f"| [{r['number']}]({r['card']}) | {r['git_edition']} | {r['current']} "
                     f"| {counts['saved']} | {counts['gap']} |")
    lines += [
        "", "[Усі дати й джерела CSV](data/editions.csv). Дати з архіву та нового дзеркала перетинаються. "
        "Їхні підсумки не можна додавати.", "",
        f"## Посилання на Господарський кодекс · {cfg['texts']['date']}", "",
        f"Серед {s['corpus']} інших HTML-документів **{s['linked_docs']}** містять посилання на 436-15. "
        f"Усього посилань — **{s['links']}**. Кількість документів із посиланням без жодної з п’яти "
        f"повних форм назви — {s['only']}. Для {s['anchored']} посилань відомий якір, для решти вказано "
        "документ і порядковий номер посилання. До підрахунку входять і примітки.", "",
        "[Усі посилання CSV](data/references.csv) · [Контрольний дослід](../docs/VALIDATION.md)", "",
        "Джерело — відкриті дані [Верховної Ради України](https://data.rada.gov.ua/open/data/docs). "
        "Звіт описує файли й дати. Він не встановлює чинності норм або наявності правових колізій.", "",
    ]
    return "\n".join(lines)


def html(data, meta, stats):
    template = Path("legislation/dashboard.html").read_text(encoding="utf-8")
    payload = dict(stats=stats, sources=meta["sources"], counts=meta["counts"], **data)
    graph = json.loads((REPORT / "graph.json").read_bytes())
    if (graph["history"][-1]["sha256"] != meta["sha256"]["index"]
            or graph["history"][-2]["sha256"] != meta["sha256"]["previous"]
            or graph["history"][-1]["changes"] != len(data["changes"])
            or {r["name"]: r["sha256"] for r in graph["inputs"]}["catalogue"] != meta["sha256"]["catalogue"]):
        raise ValueError("Graph and reports use different snapshots")
    payload["graph"] = graph
    payload["unmatched"] = [{k: str(v) if v is not None else "" for k, v in row.items()}
                            for row in graph["unmatched"]]
    payload["decisions"] = {r["id"]: r["history"] for r in json.loads(Path("findings/index.json").read_bytes())}
    payload["missing"] = [[r["nreg"], r["edition"], r["listed_by"]] for r in data["missing"]]
    # Keep one data record per line for Git diffs. Never interpolate markup from upstream.
    def compact(value):
        if isinstance(value, list):
            return "[" + ",\n".join(map(compact, value)) + "]"
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    raw = "{" + ",\n".join(json.dumps(k) + ":" + compact(v) for k, v in payload.items()) + "}"
    return template.replace("__PAYLOAD__", raw.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify without writing")
    parser.add_argument("--rebuild", action="store_true", help="Re-extract from the cached public files")
    args = parser.parse_args()
    cfg = json.loads((REPORT / "sources.json").read_bytes())
    outputs, data, meta = tables(cfg, Path(".cache/rada") if args.rebuild else None)
    stats = totals(data, meta)
    outputs[REPORT / "README.md"] = markdown(data, meta, stats).encode()
    outputs[REPORT / "index.html"] = html(data, meta, stats).encode()
    changed = update(Path.cwd(), outputs, check=args.check)
    print(" · ".join(f"{key} {len(rows)}" for key, rows in data.items()))
    print(f"Змінено файлів — {len(changed)}")


if __name__ == "__main__":
    main()
