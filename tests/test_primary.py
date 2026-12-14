"""Small, offline Rada releases with a named link, duplicates and extra HTML."""

import csv
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from legislation import primary
from legislation.cases import combined, decide
from legislation.checks import body
from legislation.rada import Act
from legislation.screen import resolve_headings, screen
from legislation.tracker import linked_cases


LINK = '<a href="https://zakon.rada.gov.ua/laws/show/2-20#n1">Про приклади</a>'
SOURCE = ('<body><p>Стаття 24<sup>-1</sup>. Приклад</p>'
          f'<p><a name="n18"></a>Закон «{LINK}» та {LINK}.</p>'
          f'<p>{LINK}</p>'
          f'<p><a name="n20"></a>Внести зміни до {LINK}</p>'
          f'<p><a name="n21"></a>{LINK.replace("Про приклади", "№ 2")}</p>'
          f'<p>РОЗДІЛ ХХ. ПЕРЕХІДНІ ПОЛОЖЕННЯ</p><p><a name="n22"></a>{LINK}</p></body>')
TARGET = "<body><p>Стаття 1. Визначення</p><p>Приклади.</p></body>"


def release(root, source=SOURCE, edition="20250829", omit=False):
    cards, texts = [], []
    with ZipFile(root / "primary-texts.zip", "w") as archive:
        for i, body, title, day, status, history in [
                (1, source, "Про перевірку", edition, 5, edition + ":1:"),
                (2, TARGET, "Про приклади", "20250828", 1, "20250828:3:3-20")]:
            fields = dict(dokid=i, nreg=f"{i}-20")
            cards.append(dict(**fields, nazva=title, orgnum=f"{i}-IX", status=status,
                              perv=1 if i == 1 else 0, history=history))
            name = f"d{i}.htm"
            texts.append(dict(**fields, datred=int(day), file=name, size=len(body.encode()), format=2))
            if not (omit and i == 1):
                archive.writestr(name, body.encode())
        archive.writestr("d9.htm", b"unlisted")
    (root / "cards.json").write_text(json.dumps(cards))
    (root / "texts.json").write_text(json.dumps(texts))
    return cards, texts


class CorpusTests(unittest.TestCase):
    def setUp(self):
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.root = Path(cache.name)
        self.cards, self.texts = release(self.root)
        primary.import_files(self.root, self.root)

    def test_inventory_and_same_date_correction(self):
        before = primary.check(self.root)
        self.assertEqual(set(before), {1, 2})
        self.assertIn("9,d9.htm", (self.root / "primary/unlisted.csv").read_text())
        self.assertEqual(primary.import_files(self.root, self.root, verify=True), [])
        release(self.root, SOURCE.replace("Закон", "Наказ"))
        with self.assertRaises(ValueError):
            primary.import_files(self.root, self.root, verify=True)
        primary.import_files(self.root, self.root)
        after = primary.check(self.root)
        self.assertEqual(before[1]["edition"], after[1]["edition"])
        self.assertNotEqual(before[1]["text_sha256"], after[1]["text_sha256"])
        path = self.root / "primary/links/1.jsonl"
        path.write_text("")
        with self.assertRaises(ValueError):
            primary.check(self.root)

    def test_missing_or_older_inputs_preserve_current_snapshot(self):
        before = primary.check(self.root)
        for kwargs in ({"omit": True}, {"edition": "20250820"}, {"source": "<body>"}):
            release(self.root, **kwargs)
            with self.assertRaises(ValueError):
                primary.import_files(self.root, self.root)
            self.assertEqual(before, primary.check(self.root))
        with self.assertRaises(ValueError):
            primary.inventory(self.cards * 2)
        with self.assertRaises(ValueError):
            primary.metadata(self.cards[0], self.texts[1])

    def test_repeal_must_match_date_status_and_basis(self):
        card, info = self.cards[1], self.texts[1]
        self.assertEqual(primary.metadata(card, info)["repealed_on"], "2025-08-28")
        for change in (dict(status=9), dict(history="20250828:3:"),
                       dict(history="20250828:3:3-20|20250828:3:4-20"),
                       dict(history="20250828:1:|20260101:3:4-20")):
            self.assertFalse(primary.metadata({**card, **change}, info)["repealed_on"])
        with self.assertRaises(ValueError):
            primary.metadata(card, dict(info, datred=20260101))

    def test_links_and_uppercase_sections(self):
        acts, hits, outputs = screen(self.root, [])
        self.assertEqual(list(hits), ["repealed:1:24-1:2:2025-08-28"])
        hit, = hits.values()
        self.assertEqual((hit.line, hit.anchor, hit.reference), (2, "n18", "Про приклади"))
        self.assertEqual(len(acts), 2)
        locations = csv.DictReader(outputs[Path("primary/locations.csv")].decode().splitlines())
        self.assertEqual([r["reason"] for r in locations],
                         ["named", "named", "no_anchor", "context", "indirect", "outside_body"])
        text, links, codec = primary.extract(SOURCE.replace("n20", "n18").encode("cp1251"))
        self.assertEqual(codec, "cp1251")
        self.assertIn("24-1.", text.decode())
        self.assertFalse(links[0][1])
        self.assertFalse(primary.destination("https://example.org/laws/show/2-20"))
        self.assertEqual(primary.destination("https://zakon.rada.gov.ua/laws/show/318/97-%D0%B2%D1%80/ed20250828"),
                         "318/97-вр")

    def test_promotion_keeps_a_single_key_and_tracks_all_three_acts(self):
        rows, _ = combined(self.root, [], {}, {})
        candidate, = rows
        self.assertTrue(candidate["id"].startswith("F-"))
        record = decide(dict(key=candidate["key"], scope="primary"), candidate["current"],
                        "needs_review", "Приклад", "Тест", "2026-01-01")
        reviews = self.root / "findings/reviews"
        reviews.mkdir(parents=True)
        (reviews / "UA-0010.json").write_text(json.dumps(record))
        rows, _ = combined(self.root, [], {}, {})
        self.assertEqual([r["id"] for r in rows], ["UA-0010"])
        (reviews.parent / "index.json").write_text(json.dumps(rows))
        (self.root / "watchlist.json").write_text("[]")
        self.assertEqual(linked_cases(self.root), {f"{i}-20": {"UA-0010"} for i in range(1, 4)})
        release(self.root, SOURCE.replace("Закон", "Наказ"))
        primary.import_files(self.root, self.root)
        self.assertEqual(combined(self.root, [], {}, {})[0][0]["status"], "reopened")

    def test_heading_requires_identical_date_and_caption(self):
        meta = dict(dokid=1, number="1-IX", edition="2025-08-29")
        plain = Act(meta, "Стаття 241. Перша\nСтаття 241. Інша\n".encode())
        html = Act(meta, plain.text.replace(b"241", b"24-1", 1))
        self.assertEqual([r["html"] for r in resolve_headings(plain, html)], ["24-1", "241"])
        other = Act(dict(meta, edition="2025-08-28"), html.text)
        self.assertTrue(all(r["result"] == "different_edition" for r in resolve_headings(plain, other)))
        revised = Act(meta, html.text.replace("Перша".encode(), "Зміна".encode()))
        self.assertEqual(resolve_headings(plain, revised)[0]["result"], "unverified")

    def test_final_sections_and_marked_blocks_do_not_inherit_articles(self):
        for heading in ("ПРИКІНЦЕВІ ТА ПЕРЕХІДНІ ПОЛОЖЕННЯ", "Перехідні і прикінцеві положення",
                        "Розділ VIII. ПРИКІНЦЕВІ ПОЛОЖЕННЯ"):
            text = "\n".join(["Стаття 1. Вступ", "Видимий текст.", "/*Стаття 2. Приклад",
                              "Прихований текст.", "{Кінець}*/", "Стаття 3. Продовження",
                              "Ще текст.", heading, "Скасувати попередній акт.",
                              "Стаття 1. Цитований закон", "Чужий текст."])
            rows, excluded = body(Act(dict(number="123"), text.encode()))
            self.assertEqual(rows, [("1", 2, "Видимий текст."), ("3", 7, "Ще текст.")])
            self.assertEqual(excluded, [])
