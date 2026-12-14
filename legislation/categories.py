"""Textual role of a reference. This metadata never enters a case key or decision."""

import re
from collections import defaultdict

from .screen import comparable

# First matching clue wins. Look outside the linked title, in the sentence
# that contains it. A reference to a numbered provision must be adjacent.
TYPES = {
    "provision": ("Конкретна стаття або глава",
                  "Біля назви згаданого акта вказано номер статті або глави."),
    "scope": ("Сфера дії та винятки",
              "Фрагмент описує, на що поширюються правила або де діє виняток."),
    "definition": ("Визначення термінів",
                   "Для пояснення терміна чи поняття текст посилається на інший акт."),
    "framework": ("Правові засади",
                  "Акт названо серед джерел регулювання або загальних правових засад."),
    "powers": ("Права й повноваження",
               "Текст описує право, обов’язок, завдання чи компетенцію особи або органу."),
    "requirements": ("Вимоги й обмеження",
                     "Уривок містить вимогу, критерій, обмеження або санкцію."),
    "procedure": ("Порядок дій",
                  "Уривок описує, як виконують дію, проводять процедуру чи укладають договір."),
    "other": ("Тип не визначено",
              "Для автоматичного визначення ролі посилання бракує однозначного формулювання."),
    "none": ("Без посилання", "Порівнюються формулювання в самих текстах."),
}

NUMBERED = re.compile(
    r"\b((?:статт(?:і|ею|ю|я|ями)|глав(?:и|ою|а|у))\s+\d+(?:-\d+)?)"
    r"\s*(?:закону України\s*)?[«\"“]?\s*$", re.I)
SCOPE_AFTER = re.compile(r"^[»\"”]?\s*((?:не )?поширю(?:ється|ються) на)\b", re.I)
CLUES = {
    "scope": r"не поширю(?:ється|ються)|не застосову(?:ється|ються)|не є предметом|"
             r"не належать до|крім (?:визначених|пільг)|винятком",
    "definition": r"[ув] (?:значенні|значеннях|визначенні|розумінні)|мають значення",
    "framework": r"(?:регулю|регламенту)(?:ється|ються)|правов[а-яіїє]* (?:основ[а-яіїє]*|засад[а-яіїє]*|регулювання)|"
                 r"законодавчу основу|регулювання відносин|складається (?:з|із)|"
                 r"(?:базується|ґрунтується|керується) на Конституції|керується Конституцією|"
                 r"діють відповідно до Конституції",
    "powers": r"права та обов[’'ʼ]язки|повноваження(?:ми)?|компетенці[яїю]|виконувати покладені|"
              r"(?:має|мають|надано|реалізувати|скористалися) (?:право|правом)|"
              r"інші завдання|обов[’'ʼ]язо?к|зобов[’'ʼ]язан(?:ий|і|а)",
    "requirements": r"вимог(?:и|ам|ами|у|ою)?|критері(?:ї|ям|їв)|(?:не )?допускається|"
                    r"забороняється|як санкція|інші заходи|інших заходів|застосування санкцій|"
                    r"інших умов",
    "procedure": r"поряд(?:ок|ку)|процедур(?:а|ою|и)|укладається|"
                 r"здійсню(?:ється|ються|ють)|провад(?:иться|яться|ять)|провод(?:иться|яться)|"
                 r"виконуються|звернутися|передаються|функціонує",
}
PATTERNS = [(key, re.compile(r"\b(?:" + pattern + r")\b", re.I)) for key, pattern in CLUES.items()]
QUOTED = re.compile(r'["«“][^"«»“”]*["»”]')


def role(quote, reference):
    before, found, after = quote.partition(reference) if reference else ("", "", "")
    if not found or quote.count(reference) != 1:
        return "other", ""
    if match := NUMBERED.search(before):
        return "provision", match[1]
    if match := SCOPE_AFTER.search(after):
        return "scope", match[1]
    # Avoid cues from the titles of other laws in the same list. Keep the
    # original string and offsets so the displayed cue is an exact substring.
    masked = QUOTED.sub(lambda match: " " * len(match[0]), before)
    start = max(masked.rfind(". "), masked.rfind("; "), masked.rfind("! "), masked.rfind("? "))
    for code, pattern in PATTERNS:
        if match := pattern.search(masked, start + 1):
            return code, before[match.start():match.end()]
    return "other", ""


def classify(current, history):
    facts = current or {}
    origin = "current"
    if not facts.get("matched"):
        facts = next((h for h in reversed(history) if h.get("matched")), {})
        origin = "history" if facts else "none"
    code, cue = role(facts.get("quote", ""), facts.get("reference", ""))
    return dict(code=code, label=TYPES[code][0], cue=cue, origin=origin)


def add_namesakes(cases, acts):
    """Same title in the current inventory is a clue, never a successor mapping."""
    titles = defaultdict(list)
    for act in acts.values():
        doc = act.meta
        if doc["status"] == 5:
            titles[comparable(doc["title"])].append(doc)
    for case in cases:
        if case.get("rule", "repealed") != "repealed":
            continue
        target = acts.get(case["target_id"])
        if not target:
            continue
        case["namesakes"] = [
            {field: doc[field] for field in ("dokid", "nreg", "number", "edition", "title")}
            for doc in titles[comparable(target.meta["title"])] if doc["dokid"] != target.key
        ]
