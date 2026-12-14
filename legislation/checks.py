"""Conservative title-based checks for selected Ukrainian acts."""

import re
from collections import Counter
from dataclasses import dataclass

from .rada import Act, digest

HEADING = re.compile(r"^Стаття\s+(\d+(?:-\d+)?)\.\s*(.*)")
TRANSITION = re.compile(
    r"(?:прикінцеві(?: (?:і|та|й) перехідні)?|перехідні(?: (?:і|та|й) прикінцеві)?) положення\b",
    re.IGNORECASE)


def body(act, *, markers=None, titles=None):
    """Return headings and paragraphs before the final or transitional section."""
    article = None
    note = False
    marked = False
    headings = []
    rows = []
    for line_no, line in enumerate(act.lines, 1):
        text = line.strip()
        if text in ("Президент України", "№ " + act.meta["number"]):
            break
        # Some Rada files put a whole provision, even its heading, inside
        # literal /* ... */ markers. Its text must not inherit the previous article.
        if marked or "/*" in text:
            if HEADING.match(text.removeprefix("/*").lstrip()):
                article = None
            marked = "*/" not in text
            continue
        if text.startswith("{") or note:
            if markers is not None and not note and text.endswith("}"):
                markers.append((line_no, text))
            note = not text.endswith("}")
            continue
        heading = HEADING.match(text)
        # The rest of the text may quote whole articles of other acts. Those
        # headings must not restart parsing under the identity of this act.
        structural = text.casefold().startswith(("розділ ", "глава ", "книга ", "частина "))
        if (TRANSITION.match(text) or (heading and TRANSITION.search(heading[2]))
                or (structural and TRANSITION.search(text))
                or re.match(r"^(?:додаток|додатки)(?:\s|$)", text, re.I)):
            break
        if heading:
            article = heading[1]
            headings.append((article, line_no))
            if titles is not None:
                titles[article] = heading[2]
        elif structural:
            article = None
        elif article and text:
            rows.append((article, line_no, text))

    # Plain text can collapse 24-1 and 241 to the same label. Never infer
    # the correct citation from order alone. Surface the exact lines instead.
    counts = Counter(label for label, _ in headings)
    ambiguous = {label for label, count in counts.items() if count > 1}
    next_number = None
    for label, _ in reversed(headings):
        number = int(label.split("-")[0])
        if next_number is not None and number > next_number:
            ambiguous.add(label)
        else:
            next_number = number
    excluded = [(label, line) for label, line in headings if label in ambiguous]
    return [row for row in rows if row[0] not in ambiguous], excluded


def paragraphs(act):
    yield from body(act)[0]


@dataclass(frozen=True)
class Finding:
    source: Act
    target: Act
    article: str
    line: int
    passage: str
    reference: str
    anchor: str = ""
    rule: str = "repealed"
    subject: str = ""
    comparison: dict | None = None

    @property
    def key(self):
        token = self.target.meta["repealed_on"] if self.rule == "repealed" else self.subject
        return f"{self.rule}:{self.source.key}:{self.article}:{self.target.key}:{token}"

    @property
    def fingerprint(self):
        # A change in the source or target makes the prior decision stale.
        parts = [self.key, self.source.meta["sha256"], self.target.meta["sha256"]]
        return digest("\n".join(parts).encode("utf-8"))


def scan(acts, watch):
    """One finding per provision, target and repeal event. Always rescan both sides."""
    targets = {}
    for item in watch:
        act = acts[item["dokid"]]
        if act.meta["repealed_on"] and item.get("aliases"):
            names = "|".join(re.escape(s) for s in item["aliases"] + item.get("joint_aliases", []))
            targets[act.key] = re.compile(rf"(?<!\w)({names})(?!\w)", re.IGNORECASE)

    results = {}
    for source in acts.values():
        if source.meta["repealed_on"]:
            continue
        for article, number, passage in paragraphs(source):
            folded = passage.casefold()
            if "визнати" in folded and "втратив чинність" in folded:
                continue
            for key, pattern in targets.items():
                match = pattern.search(passage)
                if match:
                    hit = Finding(source, acts[key], article, number, passage, match[0])
                    results.setdefault(hit.key, hit)
    return dict(sorted(results.items()))
