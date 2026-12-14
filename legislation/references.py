"""Source locations for the HTML link counts published by the benchmark."""

import hashlib
import re
from collections import Counter
from zipfile import ZipFile

from .benchmark import Signals, TARGET

BASE = "https://data.rada.gov.ua/ogd/zak/perv/text/"


class Locations(Signals):
    """Reuse the benchmark's exact URL test. Never guess a missing paragraph ID."""

    def __init__(self):
        super().__init__()
        self.anchor = ""
        self.open_link = None
        self.matches = []

    def handle_starttag(self, tag, attrs):
        count = self.links
        super().handle_starttag(tag, attrs)
        if not self.in_body or self.hidden:
            return
        if tag in {"p", "pre", "tr", "td"}:
            self.anchor = ""
        if tag == "a":
            name = dict(attrs).get("name") or ""
            if re.fullmatch(r"[on]\d+", name):
                self.anchor = name
            if self.links != count:
                self.open_link = self.anchor, len(self.chunks)

    def handle_endtag(self, tag):
        if tag == "a" and self.open_link is not None:
            self.matches.append((*self.open_link, len(self.chunks)))
            self.open_link = None
        if tag in {"p", "pre", "td", "tr"}:
            self.anchor = ""
        super().handle_endtag(tag)

    def locations(self):
        if self.links != len(self.matches):
            raise ValueError("Unclosed HTML link")
        for number, (anchor, start, end) in enumerate(self.matches, 1):
            label = " ".join("".join(self.chunks[start:end]).split())
            yield number, anchor, label


def references(path, benchmark, cards):
    if benchmark["target"]["nreg"] != TARGET:
        raise ValueError("Wrong link target")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != benchmark["sha256"]:
            raise ValueError("Different text archive. A matching benchmark is required.")
    rows = []
    with ZipFile(path) as archive:
        for group in ("both", "link_only"):
            for key in benchmark["dokid_by_signal"][group]:
                name = f"d{key}.htm"
                if archive.getinfo(name).file_size > 32_000_000:
                    raise ValueError(f"Oversized HTML {name}")
                raw = archive.read(name)
                try:
                    html = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    html = raw.decode("cp1251")
                parser = Locations()
                parser.feed(html)
                parser.close()
                if not parser.links or parser.has_title(benchmark["target"]["aliases"]) != (group == "both"):
                    raise ValueError(f"Different retrieval signals in {name}")
                names = Counter(re.findall(r'<a name="([on]\d+)"', html))
                nreg, title = cards[key]
                for number, anchor, label in parser.locations():
                    if names[anchor] != 1:
                        anchor = ""
                    rows.append(dict(dokid=key, nreg=nreg, title=title, signal=group,
                                     ordinal=number, label=label, anchor=anchor, target=TARGET,
                                     source=BASE + name + ("#" + anchor if anchor else "")))
    if len(rows) != benchmark["links"]:
        raise ValueError("Link count differs from the benchmark")
    return sorted(rows, key=lambda x: (x["dokid"], x["ordinal"]))
