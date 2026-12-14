"""Evidence pairs from the text itself, independent of repeal dates."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations

from .checks import Finding, body
from .rada import Act, digest

RULES = {
    "removed_article": ("Посилання на виключену статтю",
                        "У тексті є посилання на статтю, для якої знайдено позначку про виключення без нового заголовка."),
    "removed_part": ("Посилання на виключену частину",
                     "Стаття має нумеровані частини, але замість згаданої частини є позначка про виключення."),
    "different_limits": ("Різні числові межі",
                         "У визначеннях того самого терміна вказано різні межі в однакових одиницях."),
    "extra_clause": ("Додаткова умова або уточнення",
                     "У двох визначеннях одного терміна послідовність слів відрізняється одним фрагментом."),
    "repeated_word": ("Повтор слова в тексті",
                      "У позначенні норми чи року двічі поспіль стоїть одне слово."),
    "repealed": ("Посилання на акт, що втратив чинність",
                 "У статті згадано акт, у картці якого ВРУ зафіксувала втрату чинності."),
}
REF = re.compile(
    r"\b(?:(?:частин(?:и|ою|а|у|і) ([а-яіїєґ’ʼ'-]+)) )?"
    r"статт(?:і|ею|ю|я) (\d+(?:-\d+)?) цього (?:Кодексу|Закону)\b", re.I)
ARTICLE = re.compile(r"^\{Статтю (\d+(?:-\d+)?) виключено\b", re.I)
PART = re.compile(r"^\{Частину ([а-яіїєґ’ʼ'-]+) статті (\d+(?:-\d+)?) виключено\b", re.I)
ORDINAL = ("перш", "друг", "трет", "четверт", "п'ят", "шост", "сьом", "восьм", "дев'ят", "десят",
           "одинадцят", "дванадцят", "тринадцят", "чотирнадцят", "п'ятнадцят", "шістнадцят",
           "сімнадцят", "вісімнадцят", "дев'ятнадцят", "двадцят")
REPEAT = re.compile(r"\b((?:статт(?:і|я|ю|ею|ями|ей)|частин(?:а|і|ою|у|и)|(?:під)?пункт(?:у|ом|і|а)?|"
                    r"абзац(?:у|ом|і)?|(?<=\d\d\d\d )року)) \1\b", re.I)
DEFINITION = re.compile(r'^(?:\d+(?:-\d+)?[).] )?["«]?([а-яіїєґ’ʼ\'\- ]{3,68}?)[»"]? [-—–] (.+[;.])$', re.I)
DEFINITION_HEADING = re.compile(r"термін|понят[ть]|дефініц", re.I)
WORD = re.compile(r"\d+(?:[,.]\d+)?(?:[-–]\d+)?|[^\W\d_]+(?:[’ʼ'-][^\W\d_]+)*|[%<>≤≥±+]", re.UNICODE)
LIMIT = re.compile(
    r"(?<![\d.,-])(?:від \d+ до \d+|\d+\s*[-–]\s*\d+|\d+ і більше|(?:до|від|не більше|не менше|понад) \d+)"
    r"\s*(градусів|років|місяців|днів|метрів|годин|відсотків|%)(?!\w)", re.I)


def fold(s):
    return s.casefold().replace("’", "'").replace("ʼ", "'")


def ordinal(word):
    stem = re.sub("(?:ої|ою|у|ю|ій|а|я)$", "", fold(word)).rstrip("ь")
    return ORDINAL.index(stem) + 1 if stem in ORDINAL else 0


def pair(source, article, line, text, ref, rule, subject, summary, target=None,
         target_article="", target_line=None, target_quote="", target_ref="", term=""):
    comparison = dict(summary=summary, target_article=target_article, target_line=target_line,
                      target_quote=target_quote, target_reference=target_ref, term=term)
    return Finding(source, target or source, article, line, text, ref, rule=rule,
                   subject=subject, comparison=comparison)


def omissions(act, paragraphs, titles, markers):
    """A missing heading alone is insufficient. Require an explicit removal note."""
    deleted = defaultdict(list)
    for n, note in markers:
        if match := ARTICLE.match(note):
            deleted[match[1], 0].append((n, note, match[0][1:]))
        elif match := PART.match(note):
            index = ordinal(match[1])
            if index:
                deleted[match[2], index].append((n, note, match[0][1:]))
    if not deleted:
        return
    numbers = defaultdict(set)
    for article, _, text in paragraphs:
        if num := re.match(r"^(\d+)\.\s", text):
            numbers[article].add(int(num[1]))
    for article, n, text in paragraphs:
        if "цього " not in text or "{" in text or "}" in text:
            continue
        for match in REF.finditer(text):
            art = match[2]
            part = ordinal(match[1]) if match[1] else 0
            if match[1] and not part:
                continue
            notes = deleted.get((art, part), [])
            if len(notes) != 1:
                continue
            loc, note, highlighted = notes[0]
            if re.search("вважати|перенумер|поновлено|відновлено", note, re.I):
                continue
            if part:
                if not numbers[art] or part in numbers[art] or art not in titles:
                    continue
                rule = "removed_part"
                label = f"частину {part} статті {art}"
                token = f"{art}.{part}"
            else:
                if art in titles:
                    continue
                rule, label, token = "removed_article", f"статтю {art}", art
            summary = (f"Стаття {article} посилається на {label} цього ж документа. "
                       f"У цій редакції є позначка про виключення. "
                       f"Повторного використання номера в розпізнаному тексті не знайдено.")
            yield pair(act, article, n, text, match[0], rule, token, summary,
                       act, art, loc, note, highlighted)


@dataclass(frozen=True)
class Definition:
    act: Act
    article: str
    line: int
    passage: str
    term: str
    meaning: str


def extra_clause(a, b):
    """Check that the shorter token sequence is preserved with one contiguous insertion."""
    left, right = [list(WORD.finditer(item.meaning)) for item in (a, b)]
    first, second = [[fold(w[0]) for w in words] for words in (left, right)]
    if len(first) > len(second):
        return extra_clause(b, a)
    delta = len(second) - len(first)
    if len(first) < 4 or delta < 4:
        return
    start = next((i for i, t in enumerate(first) if second[i] != t), len(first))
    if first[start:] != second[start+delta:]:
        return
    lo, hi = right[start].start(), right[start+delta-1].end()
    if lo and b.meaning[lo-1] == "(" and ")" in b.meaning[lo:hi]:
        lo -= 1
    return b, b.meaning[lo:hi]


def limits(meaning):
    groups = defaultdict(list)
    for match in LIMIT.finditer(meaning):
        groups[fold(match[1])].append(match)
    return groups


def compare_definitions(a, b):
    """Orient the pair by stable IDs, including if the longer wording changes sides."""
    subject = digest(fold(a.term).encode())[:16]
    base = (a.act, a.article, a.line, a.passage)
    target = (b.act, b.article, b.line, b.passage)
    left, right = limits(a.meaning), limits(b.meaning)
    for unit in sorted(left.keys() & right.keys()):
        l, r = left[unit], right[unit]
        # "від 10 до 50 відсотків" and "від 10 відсотків до 50 відсотків"
        # express the same endpoints. Do not treat punctuation as a difference.
        def endpoints(matches):
            return {int(number) for m in matches for number in re.findall(r"\d+", m[0])}
        if endpoints(l) == endpoints(r):
            continue
        summary = (f"Для терміна «{a.term}» два документи задають різні числові межі. "
                   "Одиниці виміру збігаються. Сфери дії цих визначень можуть відрізнятися.")
        yield pair(*base, a.meaning[l[0].start():l[-1].end()], "different_limits", subject,
                   summary, *target, b.meaning[r[0].start():r[-1].end()], a.term)
        return
    if extra := extra_clause(a, b):
        longer, fragment = extra
        number = longer.act.meta["number"] or longer.act.meta["nreg"]
        summary = (f"У визначенні «{a.term}» в акті № {number} є додатковий фрагмент. "
                   "Решта слів у двох визначеннях збігається після нормалізації.")
        yield pair(*base, fragment if longer is a else a.term, "extra_clause", subject, summary,
                   *target, fragment if longer is b else b.term, a.term)


def text_issues(acts):
    terms = defaultdict(list)
    hits = {}
    for key in sorted(acts):
        act = acts[key]
        if act.meta["status"] != 5 or act.meta["perv"] != 1:
            continue
        titles, markers = {}, []
        paragraphs, _ = body(act, titles=titles, markers=markers)
        for hit in omissions(act, paragraphs, titles, markers):
            hits.setdefault(hit.key, hit)
        for article, n, text in paragraphs:
            if "{" in text or "}" in text:
                continue
            for match in REPEAT.finditer(text):
                word = fold(match[1])
                summary = (f"У статті {article} слово «{word}» стоїть двічі поспіль. "
                           "Це ознака можливого редакційного повтору в текстовому витягу.")
                hit = pair(act, article, n, text, match[0], "repeated_word", word, summary)
                hits.setdefault(hit.key, hit)
            if len(text) > 1150 or not DEFINITION_HEADING.search(titles[article]):
                continue
            if (m := DEFINITION.match(text)) and len(m[2]) > 15:
                term = fold(m[1])
                if not term.startswith(("для ", "які ", "включаючи ", "а також ", "у ", "за ", "інші ")):
                    terms[term].append(Definition(act, article, n, text, m[1], m[2]))
    for group in terms.values():
        counts = Counter(d.act.key for d in group)
        unique = (d for d in group if counts[d.act.key] == 1)
        for a, b in combinations(unique, 2):
            for hit in compare_definitions(a, b):
                hits[hit.key] = hit
    return hits
