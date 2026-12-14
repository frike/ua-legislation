"""The non-parliamentary set uses dated TXT files with supplements after the signature."""

import json
import tempfile
import unittest
from pathlib import Path

from legislation.rada import Client
from legislation.regulations import INDEX, ROOT, SELECTION, load, metadata, normalized, refresh, reports

ITEM = dict(dokid=42, orgid=2, nreg="123-2025-п", edition="20250801")
CARD = dict(ITEM, status=5, orgnum=123, orgdat=20250701, datred=20250801,
            nazva="Про затвердження Порядку", eds=[dict(datred=20250801), dict(datred=30000101)])
BODY = ("КАБІНЕТ МІНІСТРІВ УКРАЇНИ\r\nПОСТАНОВА\r\nвід 1 липня 2025 року № 123\r\n"
        "Про затвердження Порядку\r\nПідпис\r\nДодаток\r\nПоложення Господарського кодексу України.\r\n"
        "Норми Цивільного та Господарського кодексів України.\r\nГосподарського процесуального кодексу України.\r\n")


class RegulationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ROOT).mkdir()
        (self.root / SELECTION).write_text(json.dumps(dict(documents=[ITEM], publishers={"2": "КМУ"})))
        self.cache = self.root / "cache"
        self.card = self.cache / "card/123-2025-п.json"
        self.card.parent.mkdir(parents=True)
        self.card.write_text(json.dumps(CARD))
        self.txt = self.cache / "show/123-2025-п/ed20250801.txt"
        self.txt.parent.mkdir(parents=True)
        self.txt.write_bytes(BODY.encode())
        self.client = Client(self.cache, offline=True)

    def sync(self):
        return refresh(self.root, self.client, "2026-01-01")

    def test_strict_identity_publisher_and_current_edition(self):
        for fields in [dict(orgid=3), dict(nreg="345"), dict(dokid=13), dict(datred=30000101),
                       dict(eds=[]), dict(datred=20250701, eds=[dict(datred=20250701)])]:
            with self.assertRaises(ValueError):
                metadata(ITEM, dict(CARD, **fields), "2026-01-01")
        result = metadata(ITEM, CARD, "2026-01-01")
        for text in [BODY.replace("123", "1234"), BODY.replace("Порядку", "Звіту"), "<html>" + BODY]:
            with self.assertRaises(ValueError):
                normalized(text.encode(), result)

    def test_rebuild_keeps_supplements_and_does_not_match_the_procedural_code(self):
        self.assertTrue(self.sync())
        self.assertFalse(self.sync())
        records = list(load(self.root))
        row, text, places = records[0]
        self.assertTrue(row["source"].endswith("/ed20250801.txt"))
        self.assertIn("Додаток", text)
        self.assertEqual([x["line"] for x in places], [7, 8])
        for path, data in reports(records).items():
            self.assertEqual((self.root / path).read_bytes(), data)
        self.txt.write_bytes(BODY.replace("Положення", "Вимоги").encode())
        self.sync()
        revised = list(load(self.root))[0][0]
        self.assertEqual(row["edition"], revised["edition"])
        self.assertNotEqual(row["sha256"], revised["sha256"])
        (self.root / ROOT / "text/42.txt").write_text("Зміна")
        with self.assertRaises(ValueError):
            list(load(self.root))

    def test_bad_release_preserves_previous_files_and_missing_entry_fails(self):
        self.sync()
        snapshot = {p: p.read_bytes() for p in (self.root / ROOT).rglob("*") if p.is_file()}
        self.txt.write_text("Некоректний документ")
        with self.assertRaises(ValueError):
            self.sync()
        self.assertTrue(all(path.read_bytes() == data for path, data in snapshot.items()))
        (self.root / INDEX).write_text("[]")
        with self.assertRaises(ValueError):
            list(load(self.root))
