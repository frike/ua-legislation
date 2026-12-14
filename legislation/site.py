"""Read-only local site. All routes use the SQLite snapshot, never arbitrary file paths."""

import argparse
import json
import re
from contextlib import closing
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import changes, library
from .analytics import FINDING_COLUMNS, csv_bytes, finding_rows
from .cases import STATUS
from .categories import TYPES
from .editions import source
from .impact import LABELS
from .issues import RULES

STYLE = Path(__file__).with_name("site.css")
STATES = {0: "Не визначено", 1: "Втратив чинність", 2: "Набирає чинності", 3: "Дію зупинено",
          4: "Дію відновлено", 5: "Чинний", 6: "Не набрав чинності", 7: "Не застосовується в Україні",
          8: "Частково набрав чинності", 9: "Втратив чинність крім окремих положень"}
FILTERS = ("doc", "target", "article", "status", "queue", "period", "sort", "q",
           "group", "page", "state", "fields", "cases", "line", "category", "namesake", "rule", "all",
           "collection", "publisher", "code")


def e(value):
    return escape(str(value if value is not None else ""))


def when(day):
    return ".".join(day.split("-")[::-1]) if day else "—"


def num(value):
    return f"{value:,}".replace(",", " ")


def noun(n, one, few, many):
    if 11 <= n % 100 <= 14:
        return many
    return one if n % 10 == 1 else few if 2 <= n % 10 <= 4 else many


def link(path, params, **changes):
    values = {**params, **changes}
    query = urlencode({k: v for k, v in values.items() if v and k in FILTERS})
    return path + ("?" + e(query) if query else "")


def external(url, label):
    if urlsplit(url).hostname not in ("data.rada.gov.ua", "zakon.rada.gov.ua"):
        return e(label)
    return f'<a target="_blank" rel="noopener noreferrer" href="{e(url)}">{e(label)} ↗</a>'


def page(title, text, view="cases"):
    return f"""<!doctype html><html lang="uk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} · Законодавство України</title>
<link rel="stylesheet" href="/site.css"></head><body>
<header><div class="wrap bar">
<a class="brand" href="/"><i></i>Законодавство України</a>
<nav><a class="{'active' if view == 'cases' else ''}" href="/">Знахідки</a>
<a class="{'active' if view == 'laws' else ''}" href="/laws">Тексти актів</a>
<a href="/report" target="_blank" rel="noopener">Аналітика ↗</a></nav>
</div></header>
<main class="wrap">{text}</main>
<footer class="wrap">Неофіційна копія · Джерело — {external("https://data.rada.gov.ua/open/data/perv", "Верховна Рада України")}
<span>Збіг потребує перевірки з урахуванням контексту.</span></footer>
</body></html>"""


def select(name, label, options, params):
    tags = "".join(f'<option value="{e(value)}"{" selected" if str(value) == params.get(name, "") else ""}>'
                   f'{e(title)}</option>' for value, title in options)
    return f'<label>{e(label)}<select name="{name}">{tags}</select></label>'


def box(p, label):
    return f'<input type="search" aria-label="Пошук" name="q" maxlength="240" placeholder="{label}" value="{e(p.get("q"))}">'


def navigation(path, p, count):
    pos = library.number(p.get("page", ""))
    pages = (count + 11) // 12
    if pages <= 1:
        return ""
    back = f'<a href="{link(path,p,page=pos-1)}">← Назад</a>' if pos > 1 else "<span></span>"
    more = f'<a href="{link(path,p,page=pos+1)}">Далі →</a>' if pos < pages else "<span></span>"
    return f'<div class="pager">{back}<span>{pos} з {pages}</span>{more}</div>'


def highlight(facts, short=False):
    text, ref = facts.get("quote", ""), facts.get("reference", "")
    if not text:
        return "Поточного збігу немає."
    if not ref or ref not in text:
        return e(text)
    before, _, after = text.partition(ref)
    if short:
        before = ("…" if len(before) > 85 else "") + before[-85:]
        after = after[:100] + ("…" if len(after) > 100 else "")
    return e(before) + "<mark>" + e(ref) + "</mark>" + e(after)


def type_link(r):
    if r["rule"] != "repealed":
        return f'<a class="kind" href="{link("/", {}, rule=r["rule"])}">{e(r["rule_label"])}</a>'
    kind = r["classification"]
    return f'<a class="kind" href="{link("/", {}, category=kind["code"])}">{e(kind["label"])}</a>'


def second_quote(other, short=False):
    return highlight(dict(quote=other.get("target_quote", ""), reference=other.get("target_reference", "")), short)


def card(r):
    facts = r["current"] or {}
    title = e(r["source"])
    dest = f'/case/{e(r["id"])}'
    badge = '<span class="journal">З журналом</span>' if r["history"] else ""
    if r.get("delta"):
        badge += f'<span class="journal">{e(LABELS[r["delta"]])}</span>'
    namesake = '<span class="twin">Є однойменний акт</span>' if r["namesakes"] else ""
    if r["rule"] != "repealed":
        other = facts.get("comparison", {})
        pair = ""
        if other.get("target_quote"):
            pair = f'<p class="excerpt second">{second_quote(other, True)}</p>'
        heading = f'«{e(other["term"])}»' if other.get("term") else f'{title} · ст. {e(r["article"])}'
        if other.get("term"):
            context = f'{title} · ст. {e(r["article"])} ↔ {e(r["target"])} · ст. {e(other["target_article"])}'
        else:
            context = e(other.get("summary", "Поточного збігу немає."))
        return f"""<article class="card">
<div class="line"><small class="mono">{e(r['id'])}</small>{type_link(r)}{badge}<span class="tag">{e(r['label'])}</span></div>
<h2><a href="{dest}">{heading}</a></h2>
<p class="relation">{context}</p>
<p class="excerpt">{highlight(facts, True)}</p>{pair}
<div class="line meta"><a class="push" href="{dest}">Перевірити в тексті →</a></div>
</article>"""
    return f"""<article class="card">
<div class="line"><small class="mono">{e(r['id'])}</small>{type_link(r)}{namesake}{badge}<span class="tag">{e(r['label'])}</span></div>
<h2><a href="{dest}">{title} <span>· ст. {e(r["article"])}</span></a></h2>
<p class="relation">Посилання на акт «{e(r['target'])}»</p>
<p class="excerpt">{highlight(facts, True)}</p>
<div class="line meta"><span>Редакція документа від {when(facts.get('source_edition'))}</span>
<span>Згаданий акт втратив чинність {when(r['event'])}</span><a class="push" href="{dest}">Докази →</a></div>
</article>"""


def empty(path):
    return f'<div class="card"><h2>Збігів немає</h2><a href="{path}">Очистити фільтри</a></div>'


def comparison_note(db):
    revision, raw = db.execute("SELECT * FROM comparison").fetchone()
    if not revision:
        return ('<div class="card">Бракує попереднього зрізу в історії Git. '
                '<a href="/">Переглянути весь реєстр →</a></div>')
    rows = json.loads(raw)
    quiet = sum(r["change"] == "unrelated" for r in rows)
    same = sum(r["change"] == "same" for r in rows)
    gone = [r for r in rows if r["change"] == "gone" and not r["after_source"]]
    removed = ""
    if gone:
        links = "".join(f'<li><a href="https://github.com/frike/ua-legislation/blob/{revision}/'
                        f'findings/README.md#{e(r["id"].lower())}">{e(r["id"])} · {e(r["source"])} · '
                        f'ст. {e(r["article"])}</a></li>' for r in gone)
        removed = (f'<details><summary>Зникли з реєстру · {len(gone)}</summary>'
                   f'<p>Усунення потребує перевірки.</p><ul>{links}</ul></details>')
    return f"""<div class="card"><h2>Що змінилося з попереднього зрізу</h2>
<p>Показано нові знахідки, зміни доказів і випадки, де вплив треба з’ясувати.</p>
<p class="meta">У всьому реєстрі без змін · {same}. Редакція оновилась, перевірені фрагменти ті самі · {quiet}.</p>
{removed}<p class="meta">Зріз Git · {e(revision[:10])} · <a href="/changes.csv">Усі зміни у CSV</a>
 · <a href="/changes.csv?all=1">Звірка всіх ключів</a> · <a href="/">Весь реєстр</a></p></div>"""


def registry(db, p):
    count = library.counts(db, p)[0]
    breakdown = library.groups(db, p, "rule")
    in_text = sum(item["n"] for item in breakdown if item["id"] != "repealed")
    def pick(by, label):
        options = [("", "Усі акти")] + [(r["id"], (r["title"] or str(r["id"])) + f' · {r["n"]}')
                                        for r in library.groups(db, {}, by)]
        return select(by, label, options, p)

    group = p.get("group", "")
    tabs = "".join(f'<a href="{link("/",p,group=k,page=None)}" class="{"selected" if k == group else ""}">{v}</a>'
                   for k, v in [("", "Список"), ("rule", "За проблемою"), ("category", "За роллю посилання"),
                                ("doc", "За джерелом"), ("target", "З чим порівнюємо")])
    search = box(p, "Назва, номер, фраза або ID…")
    rule = select("rule", "Що виявлено", [("", "Усі знахідки"), ("text", "Проблеми в тексті"),
                  *((code, item[0]) for code, item in RULES.items())], p)
    category = select("category", "Роль посилання", [("", "Усі типи"),
                      *((code, item[0]) for code, item in TYPES.items())], p)
    namesake = select("namesake", "Чинний акт з такою самою назвою",
                      [("", "Усі знахідки"), ("yes", "Є в корпусі"), ("no", "У корпусі не знайдено")], p)
    statuses = select("status", "Стан перевірки", [("", "Усі стани"), *STATUS.items()], p)
    queue = select("queue", "Облік", [("", "Усі знахідки"), ("updates", "Нові й змінені"), ("registered", "З журналом"),
                                      ("automatic", "Автоматичні")], p)
    period = select("period", "Дата редакції джерела", [("", "Усі дати"), ("before", "До втрати чинності"),
                    ("on", "У день втрати чинності"), ("after", "Після втрати чинності"),
                    ("since", "У цей день або пізніше")], p)
    sort = select("sort", "Порядок", [("issues", "Спочатку проблеми в тексті"),
                                     ("case", "Спочатку з журналом"), ("recent", "Новіші редакції"),
                                     ("event", "За датою втрати чинності ↓"), ("article", "За статтею")], p)
    side = f"""<aside><form class="filters" action="/" method="get">
<div class="line"><h2>Фільтри</h2><a class="push" href="/">Скинути</a></div>
{search}{rule}{pick('doc', 'Акт-джерело')}{pick('target', 'З чим порівнюємо')}
<label>Стаття<input name="article" value="{e(p.get('article'))}" placeholder="Наприклад, 41 або 26-1"></label>
{statuses}{sort}
<details class="more"{" open" if any(p.get(f) for f in ("queue","period","category","namesake")) else ""}>
<summary>Додаткові фільтри</summary>
{category}{namesake}{period}{queue}</details><input type="hidden" name="group" value="{e(group)}">
<button>Застосувати</button></form></aside>"""
    if group in ("doc", "target", "category", "rule"):
        items = []
        for g in (breakdown if group == "rule" else library.groups(db, p, group)):
            href = link("/", p, **{group: g["id"], "page": None, "group": None})
            items.append(f'<a class="group" href="{href}"><span>{e(g["title"] or g["id"])}'
                         f'<small>{e(g["description"] if group in ("category","rule") else g["nreg"])}</small>'
                         f'</span><b>{g["n"]} →</b></a>')
        results = "".join(items)
    else:
        results = "".join(map(card, library.findings(db, p))) + navigation("/", p, count)
    note = ""
    if group == "category" or p.get("category") in TYPES:
        note = '<p class="meta help">Тип визначено автоматично за уривком. Кожну знахідку враховано один раз.</p>'
    updates = p.get("queue") == "updates"
    if updates:
        note = comparison_note(db) + note
    else:
        note = ('<p class="meta"><a href="/?queue=updates">Лише нові й змінені знахідки →</a> · '
                '<a href="/laws?collection=regulations">Перевірка актів інших видавників →</a></p>') + note
    if updates and not results and not count:
        results = '<p class="meta">У цій вибірці немає рядків.</p>'
    return page("Знахідки", f"""
<div class="hero"><div><h1>Можливі неузгодженості</h1>
<p>Виключені норми, відмінності у визначеннях, повтори та застарілі посилання.</p></div>
<a class="button" href="{link('/cases.csv',p)}">↓ CSV вибірки</a></div>
<div class="layout">{side}<section>
<div class="summary"><span><strong>{count}</strong> {noun(count,"знахідка","знахідки","знахідок")}</span>
<span><strong>{in_text}</strong> <a href="{link('/',p,rule='text',page=None,group=None)}">у текстах</a></span>
<span><strong>{count-in_text}</strong> <a href="{link('/',p,rule='repealed',page=None,group=None)}">про втрату чинності</a></span></div>
<div class="tabs">{tabs}</div>{note}{results or empty('/')}
<a class="meta" href="/excluded">Які збіги вилучили через помилки розбору →</a></section></div>""")


def explanation(db, r):
    facts = r["current"] or {}
    basis = []
    for nreg in r["basis"]:
        law = db.execute("SELECT title, number FROM law WHERE nreg=?", (nreg,)).fetchone()
        name = f"№ {law['number']} «{law['title']}»" if law and law["number"] else nreg
        basis.append(external(source(nreg), name))
    links = "<p>Підстава за даними ВРУ — " + ", ".join(basis) + ".</p>" if basis else ""
    day = facts.get("source_edition")
    if not day:
        note = "Для повторної перевірки бракує даних про редакцію."
    elif not facts.get("matched"):
        note = f"У редакції від {when(day)} перевірка не виявила цього посилання."
    else:
        timing = ("Ця редакція передує втраті чинності згаданим актом." if day < r["event"] else
                  "На дату цієї редакції згаданий акт уже втратив чинність." if day > r["event"] else
                  "Обидві дати збігаються.")
        note = (f"Стаття {e(r['article'])} у редакції документа від <b>{when(day)}</b> "
                f"містить посилання на цей акт. {timing}")
    return (f"<p>Акт «{e(r['target'])}» <b>втратив чинність {when(r['event'])}</b>.</p>"
            f"<p>{note}</p>{links}")


def classification(r):
    kind = r["classification"]
    clue = f' Ознака в тексті — «{e(kind["cue"])}».' if kind["cue"] else ""
    origin = "за останнім збереженим збігом" if kind["origin"] == "history" else "за уривком"
    text = (f'<p class="meta">Тип визначено автоматично {origin}. '
            f'{e(TYPES[kind["code"]][1])}{clue}</p>')
    if r["namesakes"]:
        links = ", ".join(f'<a href="/law/{doc["dokid"]}">№ {e(doc["number"] or doc["nreg"])} '
                          f'· редакція від {when(doc["edition"])} →</a>' for doc in r["namesakes"])
        text += (f'<div class="related"><b>Та сама назва, інший акт</b>'
                 f'<p>У корпусі ВРУ є однойменний акт зі статусом «Чинний». '
                 f'{links}</p>'
                 f'<p class="meta">Збіг назв не встановлює, який саме акт мався на увазі.</p></div>')
    return text


def exclusions(db, name=None):
    sql = "SELECT revision,evidence FROM exclusion"
    rows = db.execute(sql + " WHERE id=?", (name,)) if name else db.execute(sql + " ORDER BY id")
    cards = []
    for rev, raw in rows:
        r = json.loads(raw)
        url = (f'https://github.com/frike/ua-legislation/blob/{rev}/primary/text/'
               f'{int(r["source_id"])}.txt')
        reason = ("Уривок розташований у прикінцевих і перехідних положеннях."
                  if r["reason"] == "transition" else
                  "Уривок міститься в окремому блоці між позначками /* і */.")
        cards.append(f"""<article class="card">
<a class="mono" href="/case/{e(r['id'])}">{e(r['id'])}</a>
<h2>{e(r["source"])}</h2><p>Згадано акт «{e(r["target"])}».</p>
<p>{reason} Попередній розбір помилково відніс його до статті {e(r["article"])}.</p>
<p><a href="{url}#L{int(r['boundary'])}">Початок блоку ↗</a> ·
<a href="{url}#L{int(r['line'])}">Уривок у редакції від {when(r["source_edition"])} ↗</a></p>
</article>""")
    if not cards and name:
        raise LookupError
    return page("Виправлення розбору", f"""<div class="detail"><a href="/">← До реєстру</a>
<h1>Виправлення розбору</h1>
<p>Ці збіги вилучили з черги після перевірки меж статей. Змінився спосіб обробки тексту.
Юридичної оцінки чи рішення про закриття не було.</p>{''.join(cards)}</div>""")


def follow_up(r):
    ref = (r["current"] or {}).get("context")
    if not ref:
        return ""
    article = e(ref["article"])
    description = {
        "article": f'Зіставляємо статтю {e(r["article"])} джерела і статтю {article} згаданого акта.',
        "definition": "Зіставляємо обидва визначення цього терміна й заголовки статей. Зміни інших визначень пропускаємо.",
        "marker": f'Зіставляємо статтю {e(r["article"])} та позначку про виключення статті {article}.',
        "part": f'Зіставляємо статті {e(r["article"])} і {article} та позначку про виключення частини.',
        "single": f'Зіставляємо текст статті {e(r["article"])} з повтором.',
        "document": (f'Зіставляємо статтю {e(r["article"])} джерела. Однозначно визначити окрему норму '
                     'пов’язаного акта не вдалося. Зміна його тексту потребує перевірки.'),
    }[ref["mode"]]
    decision = r.get("review_change")
    note = (f'<p><b>Від останнього запису в журналі</b> · {e(LABELS[decision])}</p>'
            if decision and decision != "same" else "")
    return (f'{note}<details><summary>Що перевіряємо після оновлення</summary>'
            f'<p>{description}</p><p class="meta">Також стежимо за чинністю і підставою втрати чинності. '
            'Сама дата редакції або зсув рядків не змінює рішення.</p></details>')


def detail(db, name):
    item = db.execute("SELECT evidence FROM finding WHERE id=? OR slug=?", (name, name)).fetchone()
    if not item:
        return exclusions(db, name)
    r = json.loads(item["evidence"])
    facts = r["current"] or {}
    article = e(r["article"])
    comparison = facts.get("comparison", {})
    original = r["rule"] == "repealed"
    term = comparison.get("term")
    if original:
        labels = ("Де знайшли посилання", "На що посилається стаття")
    elif term:
        labels = ("Перше визначення", "Друге визначення")
    else:
        labels = ("Текст статті", "Позначка про виключення")
    panels = []
    for side, label in zip(("source", "target"), labels):
        if side == "target" and not original and not comparison.get("target_line"):
            continue
        key = r[side+"_id"]
        day = facts.get(side+"_edition")
        doc = db.execute("SELECT * FROM law WHERE id=?", (key,)).fetchone()
        url = facts.get(side+"_url", "")
        local = ""
        if doc and day == doc["edition"]:
            loc = ""
            if original and side == "target" and facts.get("context", {}).get("article"):
                loc = "?article=" + e(facts["context"]["article"])
            line = facts.get("line") if side == "source" else comparison.get("target_line")
            if line:
                if line <= len(doc["body"].splitlines()):
                    loc = f'?line={line}#L{line}'
            read = f"Відкрити рядок {line}" if loc.startswith("?line=") else "Читати локально"
            if loc.startswith("?article="):
                read = "Відкрити статтю " + e(facts["context"]["article"])
            local = f'<a href="/law/{key}{loc}">{read} →</a>'
        role = "doc" if side == "source" else "target"
        excerpt, locator = "", ""
        if not original and comparison:
            locnum = article if side == "source" else e(comparison["target_article"])
            locator = f" · ст. {locnum}"
            excerpt = f'<blockquote>{highlight(facts) if side == "source" else second_quote(comparison)}</blockquote>'
        panels.append(f"""<div class="card"><div class="eyebrow">{label} · {e(doc['nreg'] if doc else key)}</div>
<h2>{e(r[side])}{locator}</h2><p>{external(url,"Редакція "+when(day))}</p>{excerpt}
<p>{local}</p><a href="/?{role}={key}">Знахідки за цим актом →</a></div>""")
    timeline = []
    for d in reversed(r["history"]):
        note = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", d["note"])
        prior = d.get("comparison", {}).get("target_quote", "")
        timeline.append(f"""<div class="step"><b>{e(STATUS[d['status']])}</b> · {when(d["on"])}<p>{e(d["reviewer"])}</p>
<p>{e(note)}</p>
{external(d["evidence"], "Доказ")}<details><summary>Зафіксовані докази</summary><p>{e(d["quote"])}</p><p>{e(prior)}</p></details></div>""")
    raw = ""
    if facts.get("anchor"):
        url = f'https://data.rada.gov.ua/ogd/zak/perv/text/d{r["source_id"]}.htm#{facts["anchor"]}'
        raw = external(url, "Абзац у файлі ВРУ")
    title = f'«{e(term)}»' if term else f'{e(r["source"])} · ст. {article}'
    if original:
        description = f"""<div class="card"><h2>Чому це варто перевірити</h2>
{explanation(db, r)}
<blockquote>{highlight(facts)}</blockquote>
{classification(r)}
<p>{raw}</p><p class="meta">Дата редакції стосується всього документа. Вона не вказує, коли додали посилання. Історичні згадки й перехідні правила можуть пояснювати його наявність.</p></div>"""
    else:
        summary = comparison.get("summary", "Поточного збігу немає. Попередні докази збережено в журналі.")
        note = ("Однаковий термін може мати різне значення для цілей різних законів." if term else
                "Перевірка спирається на текстовий витяг ВРУ. Чинність конкретної норми потребує окремої оцінки.")
        description = f'<div class="card"><h2>Що відрізняється</h2><p>{e(summary)}</p><p class="meta">{note}</p></div>'
    paired = "twins" if len(panels) == 2 else ""
    return page(r["id"], f"""<div class="detail">
<a href="/">← До реєстру</a><div class="line"><strong class="mono">{e(r['id'])}</strong>{type_link(r)}<span class="tag">{e(r["label"])}</span></div>
<h1>{title}</h1>{description}
<div class="{paired}">{''.join(panels)}</div>
<div class="card"><h2>Журнал справи</h2>{follow_up(r)}{''.join(timeline) or '<p>Збіг виявлено автоматично. Рішень рецензента поки немає.</p>'}
<details><summary>Ідентифікатори й контрольні суми</summary>
<p>Ключ <code>{e(r['key'])}</code></p><p>Джерело · SHA-256 <code>{e(facts.get("source_sha256"))}</code></p>
<p>Пов’язаний акт · SHA-256 <code>{e(facts.get("target_sha256"))}</code></p></details></div></div>""")


def laws(db, p):
    count, results = library.search(db, p)
    fields = select("fields", "Шукати у", [("", "Назвах і повних текстах"), ("title", "Назвах і номерах")], p)
    state = select("state", "Стан за карткою", [("", "Усі стани"), *STATES.items()], p)
    related = select("cases", "Зв’язок зі справами", [("", "Усі акти"), ("yes", "Є у знахідках")], p)
    search = box(p, "Фраза, назва або номер…")
    expanded = p.get("collection") == "regulations" or p.get("publisher") or p.get("code")
    extra = ""
    if expanded:
        orgs = db.execute("SELECT orgid,publisher,count(*) FROM regulation GROUP BY orgid,publisher ORDER BY 3 DESC,2")
        extra = select("publisher", "Видавник", [("", "Усі видавники"),
                       *((k, f"{title} · {n}") for k, title, n in orgs)], p)
        extra += select("code", "Господарський кодекс України",
                        [("", "Усі акти вибірки"), ("yes", "Назву знайдено"), ("no", "Назви не знайдено")], p)
    items = []
    for row in results:
        snippet = e(row["snippet"]).replace("\x01", "<mark>").replace("\x02", "</mark>")
        pub = ""
        summary = f"Знахідок · {row['n']}"
        if row["publisher"]:
            pub = f'<p class="meta">{e(row["publisher"])}</p>'
            summary = "Назви ГКУ не знайдено"
            if row["mentions"]:
                line = db.execute("SELECT min(line) FROM code_mention WHERE doc=?", (row["id"],)).fetchone()[0]
                summary = (f'<a href="/law/{row["id"]}?line={line}#L{line}">'
                           f'Згадок ГКУ · {row["mentions"]} →</a>')
        items.append(f"""<article class="card">
<div class="line meta"><b>{e(row['nreg'])}</b> · {when(row['edition'])} <span class="tag">{e(STATES.get(row['status'], '—'))}</span></div>
<h2><a href="/law/{row['id']}">{e(row['title'])}</a></h2>{pub}
<p>{snippet}</p><div class="line meta"><span>{summary}</span>
<a class="push" href="/law/{row['id']}">Читати →</a></div></article>""")
    total = db.execute("SELECT count(*) FROM law").fetchone()[0]
    amount, matched, mentions = db.execute("SELECT count(*),sum(mentions>0),sum(mentions) FROM regulation").fetchone()
    group = "regulations" if expanded else p.get("collection", "")
    tabs = "".join(f'<a href="{link("/laws",{},collection=k)}" class="{"selected" if k == group else ""}">{v}</a>'
                   for k, v in [("", "Усі тексти"), ("primary", "Первинні акти"),
                                ("regulations", f"Акти інших видавників · {amount}")])
    note = ""
    if expanded:
        note = f"""<div class="card"><h2>Чи є в тексті згадка Господарського кодексу?</h2>
<p>У всій вибірці з {amount} актів знайшли {mentions} згадок у
<a href="/laws?collection=regulations&amp;code=yes">{matched} документах</a>.
Ще у <a href="/laws?collection=regulations&amp;code=no">{amount-matched} документах</a>
є зв’язок за даними ВРУ, але повної назви кодексу в текстовому витягу не знайдено.</p>
<p class="meta">Згадка потребує перевірки в контексті норми. Підрахунок ведемо окремо від реєстру знахідок.</p></div>"""
    return page("Тексти актів", f"""<div class="hero"><div><h1>Тексти актів</h1>
<p>Для точного збігу введіть номер, наприклад 675-19 або v0307874-18.</p></div></div>
<div class="tabs">{tabs}</div>
<div class="layout"><aside><form class="filters" action="/laws">
<input type="hidden" name="collection" value="{e(group)}">
<div class="line"><h2>Пошук</h2><a class="push" href="{link('/laws',{},collection=group)}">Скинути</a></div>
{search}{fields}{extra}{state}{"" if expanded else related}<button>Знайти</button></form></aside>
<section>{note}<div class="summary"><span><strong>{num(count)}</strong> з {num(total)} актів</span></div>
{''.join(items) or empty('/laws')}{navigation("/laws",p,count)}</section></div>""", "laws")


def references(db, key, regulation, lines):
    if regulation:
        rows = db.execute("""SELECT DISTINCT l.id,l.title,r.article,r.line FROM regulation_source r
                             JOIN law l ON l.id=r.doc WHERE r.target=? ORDER BY l.title,r.line""", (key,))
        heading = "Де на цей акт посилаються закони"
        links = [f'<li><a href="/law/{doc}?line={line}#L{line}">{e(title)} · ст. {e(article)} · рядок {line}</a></li>'
                 for doc, title, article, line in rows]
    else:
        rows = db.execute("""SELECT DISTINCT l.id,l.title,r.article,r.line FROM regulation_source r
                             JOIN law l ON l.id=r.target WHERE r.doc=? ORDER BY r.line,l.id""", (key,))
        heading = "Пов’язані акти інших видавників у вибірці"
        links = [f'<li><a href="?line={line}#L{line}">Ст. {e(article)} · рядок {line}</a> → '
                 f'<a href="/law/{doc}">{e(title)}</a></li>' for doc, title, article, line in rows]
    result = ""
    if links:
        result = f'<details class="card"><summary>{heading} · {len(links)}</summary><ul>{"".join(links)}</ul></details>'
    if not regulation:
        return result
    quotes = []
    for line, label in db.execute("SELECT DISTINCT line,phrase FROM code_mention WHERE doc=? ORDER BY line", (key,)):
        excerpt = highlight(dict(quote=lines[line-1], reference=label), True)
        quotes.append(f'<p class="excerpt"><a href="?line={line}#L{line}">Рядок {line} →</a> {excerpt}</p>')
    title = f'Згадок у тексті · {regulation["mentions"]}' if quotes else "Повної назви в тексті не знайдено"
    return (f'<div class="card"><h2><a href="/law/119467">Господарський кодекс України</a></h2>'
            f'<p>{title}</p>{"".join(quotes)}<p class="meta">ВРУ вказує зв’язок між актами. '
            'Для оцінки можливих розбіжностей потрібно звірити зміст норм.</p></div>' + result)


def law(db, key, p):
    row = db.execute("SELECT * FROM law WHERE id=?", (key,)).fetchone()
    if not row:
        raise LookupError
    regulation = db.execute("SELECT * FROM regulation WHERE doc=?", (key,)).fetchone()
    lines = row["body"].splitlines()
    current = min(library.number(p.get("line", "")), len(lines))
    if re.fullmatch(r"\d+(?:-\d+)?", p.get("article", "")):
        head = "Стаття " + p["article"] + "."
        current = next((i for i, t in enumerate(lines, 1) if t.startswith(head)), 0)
    start = max(0, current-6) if current else 0
    end = min(start+140, len(lines))
    text = "".join(f'<p id="L{i}"><a href="?line={i}#L{i}">{i}</a><span>{e(t)}</span></p>'
                   for i, t in enumerate(lines[start:end], start+1))
    prev = f'<a href="?line={max(1,start-134)}">← Попередні рядки</a>' if start else ""
    following = f'<a href="?line={end+6}">Продовжити →</a>' if end < len(lines) else ""
    nav = f'<div class="pager">{prev}<span>Рядки {start+1}–{end} / {len(lines)}</span>{following}</div>'
    related = []
    for name, title in (("doc", "У цьому акті"), ("target", "Посилаються на нього")):
        n = library.counts(db, {name: key})[0]
        if n:
            related.append(f'<a href="/?{name}={key}">{title} · {n}</a>')
    jump = f"""<form class="jump"><input name="article" aria-label="Номер статті" placeholder="Номер статті" value="{e(p.get('article'))}"><button>До статті</button></form>"""
    url = source(row["nreg"], row["edition"].replace("-", ""))
    notice = "" if current else '<p>Такого заголовка статті у тексті не знайдено.</p>'
    back = "/laws"
    info = "Текстовий витяг з HTML Верховної Ради України. Оформлення, зображення та структура таблиць можуть відрізнятися."
    if regulation:
        back += "?collection=regulations"
        jump = ""
        info = (f'{e(regulation["publisher"])} · {external(regulation["source"], "Текст ВРУ у форматі TXT")}. '
                'Таблиці, зображення та окремі додатки можуть бути неповними.')
    return page(row["nreg"], f"""<div class="detail"><a href="{back}">← Тексти актів</a>
<h1>{e(row["title"])}</h1>
<p>{e(row["nreg"])} · {external(url, 'Редакція '+when(row["edition"]))} · {e(STATES.get(row["status"]))}</p>
<div class="line">{' &nbsp; '.join(related)}{jump}</div>
<p class="meta">{info}</p>
{references(db, key, regulation, lines)}
{notice}{nav}<article class="card law">{text}</article>{nav}</div>""", "laws")


def route(db, url):
    parts = urlsplit(url)
    params = {k: v[:240] for k, v in parse_qsl(parts.query, max_num_fields=40) if k in FILTERS}
    path = parts.path
    if path == "/":
        return registry(db, params)
    if path == "/laws":
        return laws(db, params)
    if path == "/excluded":
        return exclusions(db)
    if match := re.fullmatch(r"/case/([a-zA-Z0-9-]+)", path):
        return detail(db, match[1])
    if match := re.fullmatch(r"/law/([0-9]{1,10})", path):
        return law(db, int(match[1]), params)
    if path == "/cases.csv":
        return b"\xef\xbb\xbf" + csv_bytes(finding_rows(library.findings(db, params, True)), FINDING_COLUMNS)
    if path == "/changes.csv":
        rev, entries = db.execute("SELECT * FROM comparison").fetchone()
        if not rev:
            raise LookupError
        rows = changes.selected(json.loads(entries), params.get("all") == "1")
        return b"\xef\xbb\xbf" + changes.export(rows)
    raise LookupError


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if self.headers.get("Host") not in {f"127.0.0.1:{self.server.server_port}",
                                            f"localhost:{self.server.server_port}"}:
            self.send_error(403)
            return
        mime = "text/html"
        try:
            if path == "/site.css":
                body, mime = STYLE.read_bytes(), "text/css"
            elif path == "/report":
                body = Path("reports/index.html").read_bytes()
            else:
                with closing(library.connect(self.server.db_path)) as db:
                    result = route(db, self.path)
                if isinstance(result, bytes):
                    body, mime = result, "text/csv"
                else:
                    body = result.encode()
        except LookupError:
            self.send_error(404)
            return
        except ValueError:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if mime == "text/csv":
            self.send_header("Content-Disposition", 'attachment; filename="findings.csv"')
        if path != "/report":
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        # Avoid recording search queries in server logs.
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("serve", "build", "check"), nargs="?", default="serve")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    root = Path.cwd()
    if args.action == "build" or args.action == "serve" and not library.current(root, library.DB):
        library.build(root, library.DB)
    if not library.current(root, library.DB):
        raise SystemExit("Rebuild with python3 -m legislation.site build")
    with closing(library.connect(library.DB)) as db:
        records = db.execute("SELECT count(*) FROM law").fetchone()[0]
        print(f"SQLite · {records} актів · {library.counts(db, {})[0]} знахідок", flush=True)
    if args.action == "serve":
        with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
            server.db_path = library.DB
            print(f"http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
