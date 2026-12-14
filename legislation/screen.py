"""Find article-level links with a named target and a dated repeal event."""

import re

from .checks import HEADING, Finding, body
from .editions import source
from .primary import ROOT, content, csv_bytes, normalize, read_index
from .rada import Act

EXCLUDE = re.compile(
    r"втрат(?:ив|или|ила|а|и|ить|ило)\s+чинн|втрача\w*\s+чинн|внести\s+змін|"
    r"виключен|викласти|визнати|замінити|вважати таким|набра\w* чинності|"
    r"перехідні положення|введення в дію|порядку внесення змін", re.I)
LOCATIONS = ("source_id", "source_edition", "line", "anchor", "article", "target_id",
             "target_edition", "basis", "reason", "key")
HEADINGS = ("dokid", "edition", "line", "txt", "html", "result")


def comparable(text):
    return normalize(text).casefold().replace("’", "'").replace("ʼ", "'")


def resolve_headings(txt, html):
    """Match only the same edition, line, digits and heading caption."""
    out = []
    lines = html.lines if html else []
    original = txt.lines
    for label, number in body(txt)[1]:
        same = html and html.key == txt.key and html.meta["edition"] == txt.meta["edition"]
        reason = "different_edition" if not same else "unverified"
        result = ""
        if same and number <= len(lines) and len(lines) == len(original):
            one, two = HEADING.match(original[number-1]), HEADING.match(lines[number-1])
            if (one and two and label == two[1].replace("-", "")
                    and comparable(one[2]) == comparable(two[2])):
                reason, result = "matched", two[1]
        out.append(dict(dokid=txt.key, edition=txt.meta["edition"], line=number,
                        txt=label, html=result, result=reason))
    return out


def as_act(row, text):
    return Act({**row, "sha256": row["text_sha256"],
                "source": source(row["nreg"], row["edition"].replace("-", "")),
                "basis": row["basis"].split(",") if row["basis"] else [],
                "storage": "primary"}, text)


def named_reference(passage, label, title, forms):
    # Avoid numeric links, loose abbreviations, and names elsewhere in the paragraph.
    title_norm = comparable(title).strip('«»"')
    if len(title_norm) >= 8 and title_norm in comparable(label).strip('«»"'):
        return label
    for form in forms:
        match = re.search(r"(?<!\w)" + re.escape(form) + r"(?!\w)", passage, re.I)
        if match and len(label) >= 5 and comparable(label) in comparable(match[0]):
            return match[0]
    return ""


def screen(root, watch, pilot=None):
    rows = read_index(root)
    targets = {v["nreg"]: v for v in rows.values() if v["repealed_on"]}
    aliases = {v["nreg"]: v.get("aliases", []) + v.get("joint_aliases", []) for v in watch}
    acts, hits, locations, resolved = {}, {}, [], []
    pilot = pilot or {}
    for key, row in rows.items():
        text, links = content(root, row)
        acts[key] = act = as_act(row, text)
        if key in pilot:
            resolved.extend(resolve_headings(pilot[key], act))
        if row["status"] != 5 or row["perv"] not in (1, 2):
            continue
        selected = [(i, a, dest, label) for i, a, dest, label in links if dest in targets]
        if not selected:
            continue
        paragraphs = {i: (article, p) for article, i, p in body(act)[0]}
        for line, anchor, dest, label in selected:
            target = targets[dest]
            article, passage = paragraphs.get(line, ("", ""))
            reason, issue = "outside_body", ""
            if article:
                name = named_reference(passage, label, target["title"], aliases.get(dest, []))
                if not anchor:
                    reason = "no_anchor"
                elif EXCLUDE.search(passage) or "{" in passage or "}" in passage:
                    reason = "context"
                elif not name:
                    reason = "indirect"
                else:
                    reason = "named"
                    issue = f"repealed:{key}:{article}:{target['dokid']}:{target['repealed_on']}"
                    hits.setdefault(issue, (act, target["dokid"], article, line, passage, name, anchor))
            locations.append(dict(source_id=key, source_edition=row["edition"], line=line, anchor=anchor,
                                  article=article, target_id=target["dokid"], target_edition=target["edition"],
                                  basis=target["basis"], reason=reason, key=issue))
    results = {key: Finding(act, acts[target], *place)
               for key, (act, target, *place) in hits.items()}
    outputs = {ROOT / "locations.csv": csv_bytes(locations, LOCATIONS),
               ROOT / "headings.csv": csv_bytes(resolved, HEADINGS)}
    return acts, results, outputs
