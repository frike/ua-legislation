"""Separate changes in the evidence of a finding from changes in the files."""

import json
import re
from collections import defaultdict
from functools import lru_cache

from .categories import role
from .checks import body
from .rada import Act, digest


LABELS = {
    "new": "Нова знахідка",
    "same": "Зміни відсутні",
    "unrelated": "Редакція оновилась, перевірені фрагменти без змін",
    "source": "Змінився текст у джерелі",
    "target": "Змінився пов’язаний фрагмент",
    "both": "Змінилися обидва фрагменти",
    "metadata": "Змінилася чинність, підстава або реквізити акта",
    "uncertain": "Змінився документ, вплив на норму потребує перевірки",
    "returned": "Збіг з’явився знову",
    "gone": "Збіг зник, усунення потребує перевірки",
    "unknown": "Бракує даних для порівняння",
}
QUIET = {"same", "unrelated"}


def checksum(data):
    return digest(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def clean(s):
    return " ".join(s.split())


@lru_cache(maxsize=32)
def articles(text, number):
    """Reuse the scanner's article boundaries. Omit positions and HTML anchors."""
    titles = {}
    rows, _ = body(Act({"number": number}, text), titles=titles)
    parts = defaultdict(list)
    for article, _, passage in rows:
        parts[article].append(clean(passage))
    return {k: (clean(titles[k]), tuple(v)) for k, v in parts.items()}


def section(act, article):
    return articles(act.text, act.meta["number"]).get(article)


def identity(act):
    m = act.meta
    # The basis of a routine revision can change even for an unrelated edit.
    return (m.get("nreg"), m.get("title"), m.get("number"), m.get("status"), m.get("perv"),
            m.get("in_force_from"), m.get("repealed_on"), sorted(m.get("basis", [])) if m.get("repealed_on") else [])


def cited_article(hit, source):
    """Accept only a single direct, unambiguous article reference."""
    if not source or not hit.reference or sum(t.count(hit.reference) for t in source[1]) != 1:
        return ""
    category, cue = role(hit.passage, hit.reference)
    if category != "provision" or not re.fullmatch(r"статт(?:і|ею|ю|я) \d+(?:-\d+)?", cue, re.I):
        return ""
    # A list such as "статті 4 та статті 6 ..." is not an exclusive locator.
    prefix = hit.passage.partition(hit.reference)[0].rsplit(cue, 1)[0]
    if re.search(r"\d\s*(?:,|і|та|або|чи)\s*(?:частин\w*\s+\S+\s+)?$", prefix, re.I):
        return ""
    return cue.split()[-1]


def context(key, source, target, hit):
    """Hash what this particular rule checks, keeping full file hashes separately."""
    rule, _, article, _, subject = key.split(":")
    a = section(source, article)
    mode, number, b = "document", "", None
    if rule == "repealed":
        number = cited_article(hit, a) if hit else ""
        if number and (b := section(target, number)):
            mode = "article"
        else:
            number = ""
    elif rule in ("extra_clause", "different_limits") and hit:
        other = hit.comparison
        number = other["target_article"]
        second = section(target, number)
        if a and second:
            # Other definitions often share the same lengthy article.
            a = (a[0], clean(hit.passage))
            b = (second[0], clean(other["target_quote"]))
            mode = "definition"
    elif rule in ("removed_article", "removed_part") and hit:
        number = subject.split(".")[0]
        note = clean(hit.comparison["target_quote"])
        if rule == "removed_article":
            mode, b = "marker", note
        elif cited := section(target, number):
            mode, b = "part", (cited, note)
    elif rule == "repeated_word":
        mode, b = "single", ()
    return dict(mode=mode, article=number, metadata=checksum([identity(source), identity(target)]),
                source=checksum(a) if a else source.meta["sha256"],
                target=checksum(b) if b is not None else target.meta["sha256"])


def same_versions(left, right):
    return all(left[k] == right[k] for k in ("fingerprint", "source_edition", "target_edition"))


def change(previous, current):
    if current is None:
        return "unknown"
    if not previous:
        return "new" if current["matched"] else "unknown"
    if current["matched"] != previous["matched"]:
        return "returned" if current["matched"] else "gone"
    quote_changed = clean(previous.get("quote", "")) != clean(current.get("quote", ""))
    a, b = previous.get("context"), current.get("context")
    if not a or not b:
        # Legacy decisions have only the hashes of the complete texts.
        if quote_changed:
            return "source"
        return "same" if same_versions(previous, current) else "uncertain"
    if a["metadata"] != b["metadata"]:
        return "metadata"
    if (a["mode"], a["article"]) != (b["mode"], b["article"]):
        return "uncertain"
    src = quote_changed or a["source"] != b["source"]
    dst = a["target"] != b["target"]
    if dst and b["mode"] == "document":
        return "uncertain"
    if src or dst:
        return "both" if src and dst else "source" if src else "target"
    if same_versions(previous, current):
        return "same"
    if (previous["fingerprint"] != current["fingerprint"] and
            all(previous[k] == current[k] for k in ("source_sha256", "target_sha256"))):
        return "uncertain"
    return "unrelated"
