"""Compare two retrieval signals in the Rada primary-law ZIP, without extracting it."""

import argparse
import hashlib
import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

TARGET = "436-15"


class Signals(HTMLParser):
    """Match explicit links exactly. Keep inline text together across formatting."""

    def __init__(self):
        super().__init__()
        self.in_body = False
        self.hidden = False
        self.chunks = []
        self.links = 0

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.in_body = True
        if tag in {"style", "script"}:
            self.hidden = True
        if not self.in_body or self.hidden:
            return
        if tag in {"p", "br", "div", "tr", "td"}:
            self.chunks.append(" ")
        if tag == "a":
            href = dict(attrs).get("href") or ""
            url = urlsplit(href)
            if (url.hostname == "zakon.rada.gov.ua"
                    and url.path.split("/")[1:4] == ["laws", "show", TARGET]):
                self.links += 1

    def handle_endtag(self, tag):
        if tag == "body":
            self.in_body = False
        if tag in {"script", "style"}:
            self.hidden = False

    def handle_data(self, data):
        if self.in_body and not self.hidden:
            self.chunks.append(data)

    def has_title(self, aliases):
        text = " ".join("".join(self.chunks).casefold().split())
        return any(re.search(r"(?<!\w)" + re.escape(alias.casefold()) + r"(?!\w)", text)
                   for alias in aliases)


def benchmark(path, target):
    encodings = Counter()
    groups = {"both": [], "link_only": [], "title_only": []}
    links = 0
    other = 0
    with ZipFile(path) as archive:
        files = archive.infolist()
        if sum(f.file_size for f in files) > 700_000_000 or len(files) > 20_000:
            raise ValueError("Unexpected archive size")
        seen = set()
        for entry in files:
            match = re.fullmatch(r"d(\d+)\.htm", entry.filename)
            if not match or entry.file_size > 32_000_000 or entry.filename in seen:
                raise ValueError(f"Unexpected member {entry.filename}")
            seen.add(entry.filename)
            data = archive.read(entry)
            try:
                html = data.decode("utf-8-sig")
                encodings["utf8"] += 1
            except UnicodeDecodeError:
                html = data.decode("cp1251")
                encodings["cp1251"] += 1
            key = int(match[1])
            if key == target["dokid"]:
                continue
            parser = Signals()
            parser.feed(html)
            parser.close()
            if not parser.chunks:
                raise ValueError(f"No body in {entry.filename}")
            title = parser.has_title(target["aliases"])
            links += parser.links
            if title and parser.links:
                groups["both"].append(key)
            elif title:
                groups["title_only"].append(key)
            elif parser.links:
                groups["link_only"].append(key)
            else:
                other += 1
    with path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "source": "https://data.rada.gov.ua/ogd/zak/perv/text/texts.zip",
        "sha256": checksum,
        "documents": len(files),
        "decoding": dict(encodings),
        "target": target,
        "target_excluded": f"d{target['dokid']}.htm" in seen,
        "links": links,
        "documents_by_signal": {**{k: len(v) for k, v in groups.items()}, "neither": other},
        "dokid_by_signal": {k: sorted(v) for k, v in groups.items()},
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("zip", type=Path)
    args = cli.parse_args()
    watch = json.loads(Path("watchlist.json").read_bytes())
    target = next(item for item in watch if item["nreg"] == TARGET)
    print(json.dumps(benchmark(args.zip, target), ensure_ascii=False, indent=2))
