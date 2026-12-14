"""Mirror the Rada's primary-law HTML archive using its two matching inventories."""

import argparse
import csv
import hashlib
import io
import json
import re
import time
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile

from .rada import digest, iso

ROOT = Path("primary")
CACHE = Path(".cache/rada")
BASE = "https://data.rada.gov.ua/ogd/zak/perv/"
INPUTS = {
    "cards.json": ("cards.json", 10_000_000),
    "texts.json": ("texts.json", 2_000_000),
    "primary-texts.zip": ("text/texts.zip", 75_000_000),
}
FIELDS = ("dokid", "nreg", "title", "number", "edition", "status", "perv", "repealed_on",
          "basis", "format", "encoding", "lines", "links", "html_sha256", "text_sha256", "links_sha256")
NREG = re.compile(r"[\w-]+(?:/[\w-]+)*")
ANCHOR = re.compile(r"[no]\d+")


def normalize(s):
    return " ".join(s.split())


def destination(href):
    parsed = urlsplit(href)
    prefix = "/laws/show/"
    if parsed.hostname != "zakon.rada.gov.ua" or not parsed.path.startswith(prefix):
        return ""
    # Registration numbers can themselves contain a slash, e.g. 318/97-вр.
    target = unquote(parsed.path[len(prefix):]).rstrip("/")
    target = re.split(r"/(?:para|ed\d|print|text|card)", target, maxsplit=1)[0]
    return target if NREG.fullmatch(target) else ""


class Text(HTMLParser):
    """Paragraph-aligned plain text with links into the source HTML."""

    BLOCK = {"p", "pre", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6"}
    HIDDEN = {"style", "script", "noscript", "template"}

    def __init__(self):
        super().__init__()
        self.visible = False
        self.hidden = False
        self.lines = []
        self.links = []
        self.parts = []
        self.anchor = ""
        self.link = None
        self.pending = []
        self.names = Counter()

    def flush(self):
        line = normalize("".join(self.parts))
        if line:
            self.lines.append(line)
            for anchor, target, label in self.pending:
                self.links.append([len(self.lines), anchor, target, label])
        self.parts.clear()
        self.pending.clear()
        self.anchor = ""

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.visible = True
        if tag in self.HIDDEN:
            self.hidden = True
        if not self.visible or self.hidden:
            return
        if tag in self.BLOCK or tag == "br":
            if self.link:
                self.parts.append(" ")
            else:
                self.flush()
        if tag in {"td", "th"}:
            self.parts.append(" ")
        if tag == "a":
            attrs = dict(attrs)
            anchor = attrs.get("name") or attrs.get("id") or ""
            if ANCHOR.fullmatch(anchor):
                self.anchor = anchor
                self.names[anchor] += 1
            target = destination(attrs.get("href") or "")
            if target:
                self.link = self.anchor, target, len(self.parts)

    def handle_endtag(self, tag):
        if tag in self.HIDDEN:
            self.hidden = False
        if tag == "body":
            self.visible = False
        if tag == "a" and self.link:
            anchor, target, start = self.link
            self.pending.append((anchor, target, normalize("".join(self.parts[start:]))))
            self.link = None
        if tag in self.BLOCK and not self.link:
            self.flush()

    def handle_data(self, data):
        if self.visible and not self.hidden:
            self.parts.append(data)

    def result(self):
        self.close()
        self.flush()
        if not self.lines or self.link:
            raise ValueError("Empty HTML body or unclosed link")
        for item in self.links:
            if self.names[item[1]] != 1:
                item[1] = ""
        return ("\n".join(self.lines) + "\n").encode(), self.links


def extract(raw):
    try:
        html, codec = raw.decode("utf-8-sig"), "utf8"
    except UnicodeDecodeError:
        html, codec = raw.decode("cp1251"), "cp1251"
    if "\x00" in html or "</body>" not in html.lower():
        raise ValueError("Truncated or malformed HTML")
    parser = Text()
    parser.feed(html)
    text, links = parser.result()
    return text, links, codec


def inventory(rows):
    result = {}
    seen = set()
    for row in rows:
        key, nreg = row["dokid"], row["nreg"]
        if (type(key) is not int or key <= 0 or key in result or nreg in seen
                or not NREG.fullmatch(nreg)):
            raise ValueError(f"Bad or duplicate identity {key} {nreg}")
        result[key] = row
        seen.add(nreg)
    if not result:
        raise ValueError("Empty inventory")
    return result


def metadata(card, info):
    key, nreg = info["dokid"], info["nreg"]
    if (card["dokid"], card["nreg"], info["file"]) != (key, nreg, f"d{key}.htm"):
        raise ValueError(f"Different file or identifier for {nreg}")
    edition = str(info["datred"])
    if not re.fullmatch(r"[0-9]{8}", edition) or edition.startswith("3000"):
        raise ValueError(f"Non-calendar edition {nreg}")
    events = [part.split(":", 2) for part in card["history"].split("|")]
    if not any(ev[0] == edition for ev in events):
        raise ValueError(f"Date missing in card for {nreg}")
    ends = [ev for ev in events if len(ev) == 3 and ev[:2] == [edition, "3"]]
    repeal = card["status"] == 1 and len(ends) == 1 and bool(ends[0][2])
    return dict(dokid=key, nreg=nreg, title=normalize(card["nazva"]),
                number=normalize(str(card.get("orgnum", ""))), edition=iso(edition),
                status=card["status"], perv=card["perv"], repealed_on=iso(edition) if repeal else "",
                basis=ends[0][2] if repeal else "", format=info["format"])


def csv_bytes(rows, columns=FIELDS):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        if any(str(v).lstrip().startswith(("+", "-", "=", "@")) for v in row.values()):
            raise ValueError("Unsafe spreadsheet cell")
        writer.writerow(row)
    return buffer.getvalue().encode()


def paths(key):
    return ROOT / "text" / f"{key}.txt", ROOT / "links" / f"{key}.jsonl"


def inputs(folder):
    result = {}
    for filename, (suffix, limit) in INPUTS.items():
        path = folder / filename
        if path.stat().st_size > limit:
            raise ValueError(f"Unexpected size {filename}")
        with path.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        result[filename] = dict(url=BASE + suffix, sha256=sha)
    return result


def generate(folder):
    from .mirror import encoded
    sources = inputs(folder)
    cards = inventory(json.loads((folder / "cards.json").read_bytes()))
    texts = inventory(json.loads((folder / "texts.json").read_bytes()))
    if cards.keys() != texts.keys():
        raise ValueError("Card and text inventories disagree. Retry with a consistent release.")
    files = {}
    rows = []
    extras = []
    with ZipFile(folder / "primary-texts.zip") as archive:
        members = archive.infolist()
        if len(members) > 20_000 or sum(m.file_size for m in members) > 700_000_000:
            raise ValueError("Unexpected ZIP size")
        seen = set()
        for member in members:
            match = re.fullmatch(r"d([1-9][0-9]*)\.htm", member.filename)
            if not match or member.file_size > 32_000_000 or member.filename in seen:
                raise ValueError(f"Unexpected ZIP entry {member.filename}")
            seen.add(member.filename)
            key = int(match[1])
            if key not in texts:
                extras.append(dict(dokid=key, file=member.filename, html_sha256=digest(archive.read(member))))
        for key, info in sorted(texts.items()):
            row = metadata(cards[key], info)
            name = info["file"]
            if name not in seen or archive.getinfo(name).file_size != info["size"]:
                raise ValueError(f"Missing file or different size for {name}")
            raw = archive.read(name)
            try:
                text, links, codec = extract(raw)
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from exc
            validate_lines(key, text, links)
            path, sidecar = paths(key)
            files[path] = text
            files[sidecar] = b"".join((json.dumps(x, ensure_ascii=False) + "\n").encode() for x in links)
            rows.append(dict(**row, encoding=codec, lines=text.count(b"\n"), links=len(links),
                             html_sha256=digest(raw), text_sha256=digest(text),
                             links_sha256=digest(files[sidecar])))
    index = csv_bytes(rows)
    other = csv_bytes(sorted(extras, key=lambda x: x["dokid"]), ("dokid", "file", "html_sha256"))
    files[ROOT / "index.csv"] = index
    files[ROOT / "unlisted.csv"] = other
    files[ROOT / "manifest.json"] = encoded(dict(
        sources=sources, listed=len(rows), unlisted=len(extras), index_sha256=digest(index),
        unlisted_sha256=digest(other), links=sum(row["links"] for row in rows)))
    return files


def read_index(root=Path.cwd()):
    manifest = json.loads((root / ROOT / "manifest.json").read_bytes())
    for name in ("index", "unlisted"):
        raw = (root / ROOT / (name + ".csv")).read_bytes()
        if digest(raw) != manifest[name + "_sha256"]:
            raise ValueError(f"Modified primary {name}.csv")
    with (root / ROOT / "index.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        for field in ("dokid", "format", "status", "perv", "lines", "links"):
            row[field] = int(row[field])
    if len(rows) != manifest["listed"] or sum(r["links"] for r in rows) != manifest["links"]:
        raise ValueError("Incorrect primary inventory totals")
    return inventory(rows)


def content(root, row):
    path, sidecar = paths(row["dokid"])
    data = (root / path).read_bytes()
    links = (root / sidecar).read_bytes()
    if digest(data) != row["text_sha256"] or digest(links) != row["links_sha256"]:
        raise ValueError(f"Modified primary text or references for {row['nreg']}")
    return data, [json.loads(l) for l in links.splitlines()]


def validate_lines(key, text, links):
    lines = text.decode().splitlines()
    if (not lines or any(not 1 <= i <= len(lines) or (anchor and not ANCHOR.fullmatch(anchor))
                         or not NREG.fullmatch(target) or label not in lines[i-1]
                         for i, anchor, target, label in links)):
        raise ValueError(f"Invalid primary text or location in {key}")
    return len(lines)


def check(root):
    rows = read_index(root)
    for row in rows.values():
        text, links = content(root, row)
        count = validate_lines(row["dokid"], text, links)
        if count != row["lines"] or len(links) != row["links"]:
            raise ValueError(f"Invalid totals for {row['dokid']}")
    return rows


def import_files(root, folder, verify=False):
    from .mirror import update
    files = generate(folder)
    if (root / ROOT / "manifest.json").exists():
        old = read_index(root)
        new = {int(r["dokid"]): r for r in csv.DictReader(
            io.StringIO(files[ROOT / "index.csv"].decode()))}
        if len(new) < len(old) * 0.95:
            raise ValueError("Possible partial primary export")
        for key in old.keys() & new.keys():
            if old[key]["nreg"] != new[key]["nreg"] or old[key]["edition"] > new[key]["edition"]:
                raise ValueError(f"Reused dokid or rollback: {key}")
        # A missing card is not a repeal. Keep the last known text on disk but
        # exclude it from the current inventory, checks and candidate generation.
    return update(root, files, check=verify)


def download(folder):
    for i, (filename, (suffix, limit)) in enumerate(INPUTS.items()):
        if i:
            time.sleep(8)
        request = Request(BASE + suffix, headers={"User-Agent": "OpenData"})
        with urlopen(request, timeout=180) as response:
            data = response.read(limit + 1)
            if response.status != 200 or len(data) > limit:
                raise ValueError(f"Bad response for {suffix}")
        (folder / filename).write_bytes(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("import", "refresh", "check", "verify"))
    parser.add_argument("--folder", type=Path, default=CACHE)
    args = parser.parse_args()
    root = Path.cwd()
    changed = []
    if args.action == "refresh":
        with TemporaryDirectory() as tmp:
            download(Path(tmp))
            changed = import_files(root, Path(tmp))
    elif args.action != "check":
        changed = import_files(root, args.folder, args.action == "verify")
    rows = check(root)
    print(f"Текстів — {len(rows)} · посилань — {sum(r['links'] for r in rows.values())}"
          f" · змінено файлів — {len(changed)}")


if __name__ == "__main__":
    main()
