"""Conservative title-based checks for selected Ukrainian acts."""

import re
from dataclasses import dataclass

from .rada import Act, digest

HEADING = re.compile(r"^Стаття\s+(\d+(?:-\d+)?)\.\s*(.*)")
TRANSITION = re.compile(r"(прикінцеві|перехідні) положення", re.IGNORECASE)


def paragraphs(act):
    """Yield numbered body paragraphs, excluding editorial and transitional material."""
    article = None
    note = False
    for line_no, line in enumerate(act.lines, 1):
        text = line.strip()
        if text.startswith("{") or note:
            note = not text.endswith("}")
            continue
        heading = HEADING.match(text)
        if heading:
            article = None if TRANSITION.search(heading[2]) else heading[1]
        elif text.startswith(("Розділ ", "Глава ", "Книга ")) or TRANSITION.match(text):
            article = None
        elif article and text:
            yield article, line_no, text


@dataclass(frozen=True)
class Finding:
    source: Act
    target: Act
    article: str
    line: int
    passage: str
    reference: str

    @property
    def key(self):
        day = self.target.meta["repealed_on"]
        return f"repealed:{self.source.key}:{self.article}:{self.target.key}:{day}"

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
            names = "|".join(re.escape(s) for s in item["aliases"])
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
