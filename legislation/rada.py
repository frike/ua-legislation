"""Read the Rada's card and dated TXT endpoints. No third-party dependencies."""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

API = "https://data.rada.gov.ua/laws/"
MAX_RESPONSE = 12_000_000


def validate_watchlist(items):
    for field in ("dokid", "nreg"):
        if len({item[field] for item in items}) != len(items):
            raise ValueError(f"Duplicate {field} in watchlist")
    if not items:
        raise ValueError("Empty watchlist")
    for item in items:
        if type(item["dokid"]) is not int or item["dokid"] <= 0:
            raise ValueError("Invalid dokid")
        if not re.fullmatch(r"[\w-]+(?:/[\w-]+)*", item["nreg"]):
            raise ValueError("Invalid nreg")
        for field in ("aliases", "joint_aliases"):
            aliases = item.get(field, [])
            if not isinstance(aliases, list) or not all(isinstance(s, str) and s.strip() for s in aliases):
                raise ValueError("Invalid alias")
    return items


def digest(data):
    return hashlib.sha256(data).hexdigest()


def iso(value):
    return date.fromisoformat(str(value)).isoformat()


class Client:
    """Network mode refreshes both cards and texts, including same-date corrections."""

    def __init__(self, cache: Path, offline=False, *, budget=60_000_000):
        self.cache = cache
        self.offline = offline
        self.last_request = None
        # The workflow also allocates 30 MB to other publishers, 87 MB to primary files and 20 MB to the index.
        self.remaining = budget
        self.timeout_retries = 2

    def read(self, path, mime, parse):
        local = self.cache / path
        if self.offline:
            return parse(local.read_bytes())
        if self.last_request is not None:
            hour = datetime.now(ZoneInfo("Europe/Kyiv")).hour
            interval = 8 if 8 <= hour < 20 else 2
            time.sleep(max(0, interval - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        limit = min(MAX_RESPONSE, self.remaining)
        if limit <= 0:
            raise ValueError("Run download budget exhausted")
        request = Request(API + quote(path), headers={"User-Agent": "OpenData"})
        try:
            with urlopen(request, timeout=60) as response:
                if response.status != 200 or response.headers.get_content_type() != mime:
                    raise ValueError(f"Unexpected response for {path}")
                data = response.read(limit + 1)
        except TimeoutError:
            if not self.timeout_retries:
                raise
            self.timeout_retries -= 1
            # A partial response may already have consumed bandwidth.
            self.remaining -= limit
            return self.read(path, mime, parse)
        if len(data) > limit:
            raise ValueError(f"Download limit exceeded for {path}")
        self.remaining -= len(data)
        result = parse(data)
        local.parent.mkdir(exist_ok=True, parents=True)
        tmp = local.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(local)
        return result

    def card(self, item):
        def parse(raw):
            card = json.loads(raw)
            if (card["dokid"], card["nreg"]) != (item["dokid"], item["nreg"]):
                raise ValueError(f"Unexpected document for {item['nreg']}")
            return card

        return self.read(f"card/{item['nreg']}.json", "application/json", parse)

    def fetch(self, card, today, *, historical=False):
        fields = metadata(card, today, historical=historical)
        path = f"show/{card['nreg']}/ed{fields['edition'].replace('-', '')}.txt"

        def parse(raw):
            text = normalize(raw, fields["number"])
            return Act({**fields, "source": API + quote(path), "sha256": digest(text)}, text)

        return self.read(path, "text/plain", parse)


def metadata(card, day: date, *, historical=False):
    """Support the simple effective / repeal histories of the pilot acts only."""
    today = int(day.strftime("%Y%m%d"))
    editions = {ed["datred"]: ed for ed in card["eds"]}
    current = card["datred"]
    if current > today and not historical:
        raise ValueError(f"Future edition marked as current for {card['nreg']}")
    # Future editions can have symbolic dates such as 30000101. Never pick
    # max(eds) for the live mirror, even when the publication date has passed.
    selected = current
    if historical:
        selected = max(d for d in editions if d <= min(current, today))
    ed = editions[selected]
    starts = [h["poddat"] for h in card["hist"] if h["podid"] == 1]
    ends = [h for h in card["hist"] if h["podid"] == 3 and h["poddat"] <= today]
    if len(starts) != 1 or starts[0] > today or len(ends) > 1:
        raise ValueError(f"Unsupported timeline for {card['nreg']}")
    if bool(ends) != (ed["podid"] == 3) or ed["podid"] not in (0, 3, 4):
        raise ValueError(f"Unsupported edition event for {card['nreg']}")
    if not historical and card["status"] != (1 if ends else 5):
        raise ValueError(f"Unexpected status for {card['nreg']}")
    if ends and (ends[0]["poddat"] != selected or ends[0]["pidstava"] != ed["pidstava"]):
        raise ValueError(f"Conflicting repeal dates or grounds for {card['nreg']}")
    return {
        "dokid": card["dokid"],
        "nreg": card["nreg"],
        "title": card["nazva"],
        "number": card["orgnum"],
        "edition": iso(selected),
        "basis": ed.get("pidstava", "").split(",") if ed.get("pidstava") else [],
        "in_force_from": iso(starts[0]),
        "repealed_on": iso(ends[0]["poddat"]) if ends else None,
    }


def normalize(raw, number):
    """Keep the text intact, normalizing only BOM, line endings and final newline."""
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    text = text.rstrip("\n") + "\n"
    if (len(text) < 100 or "<html" in text.lower() or "\0" in text
            or not text.endswith(f"\n№ {number}\n")):
        raise ValueError(f"Missing, mismatched or truncated text for № {number}")
    return text.encode("utf-8")


@dataclass(frozen=True)
class Act:
    meta: dict
    text: bytes

    @property
    def key(self):
        return self.meta["dokid"]

    @property
    def lines(self):
        return self.text.decode("utf-8").splitlines()
