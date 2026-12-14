import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from legislation.__main__ import sync
from legislation.cases import catalogue, decide, observation
from legislation.checks import body, scan
from legislation.mirror import load_acts, register, render, update
from legislation.rada import Act, Client, digest, metadata, normalize, validate_watchlist

WATCH = [
    {"dokid": 1, "nreg": "100/97-вр"},
    {"dokid": 2, "nreg": "200-20", "aliases": ["Господарським кодексом України"]},
]
CLAUSE = "Відносини регулюються Господарським кодексом України."


def example(key, text, repealed=False):
    data = f"ЗАКОН УКРАЇНИ\nПриклад нормативного акта для тестів\n{text}\n№ 1\n".encode()
    return Act({
        **WATCH[key - 1], "edition": "2025-08-28", "title": "Приклад", "number": "1",
        "sha256": digest(data), "basis": ["100-20"], "source": "https://data.rada.gov.ua/",
        "repealed_on": "2025-08-28" if repealed else None,
    }, data)


def card():
    return {
        "dokid": 2, "nreg": "200-20", "orgnum": "200-IV", "nazva": "Кодекс",
        "datred": 20250828, "status": 1,
        "eds": [
            {"datred": 20250828, "podid": 3, "pidstava": "4196-20"},
            {"datred": 20250228, "podid": 0, "pidstava": "4000-20,4001-20"},
            {"datred": 30000101, "podid": 0},
        ],
        "hist": [
            {"poddat": 20040101, "podid": 1},
            {"poddat": 20250828, "podid": 3, "pidstava": "4196-20"},
        ],
    }


class SourceTests(unittest.TestCase):
    def test_selects_current_and_historical_edition(self):
        before = metadata(card(), date(2025, 8, 27), historical=True)
        self.assertEqual(before["edition"], "2025-02-28")
        self.assertEqual(before["basis"], ["4000-20", "4001-20"])
        self.assertIsNone(before["repealed_on"])
        now = metadata(card(), date(2026, 12, 14))
        self.assertEqual(now["repealed_on"], "2025-08-28")
        self.assertEqual(now["edition"], "2025-08-28")

    def test_refuses_future_or_ambiguous_status(self):
        with self.assertRaises(ValueError):
            metadata(card(), date(2025, 8, 27))
        with self.assertRaises(ValueError):
            metadata({**card(), "status": 5}, date(2026, 1, 1))
        inconsistent = card()
        inconsistent["hist"][-1]["poddat"] = 20250827
        with self.assertRaises(ValueError):
            metadata(inconsistent, date(2026, 1, 1))

    def test_watchlist_paths_and_duplicates(self):
        self.assertEqual(validate_watchlist(WATCH), WATCH)
        for items in [[], WATCH * 2, [{"nreg": "../bad", "dokid": 4}]]:
            with self.assertRaises(ValueError):
                validate_watchlist(items)

    def test_normalization_and_invalid_downloads(self):
        data = example(1, CLAUSE + "\n" + CLAUSE).text
        self.assertEqual(normalize(b"\xef\xbb\xbf" + data.replace(b"\n", b"\r\n"), "1"), data)
        for raw in [b"", data[:-12], b"<html>" + data, data.replace(b"1\n", b"2\n")]:
            with self.assertRaises(ValueError):
                normalize(raw, "1")

    @patch("legislation.rada.time.sleep")
    @patch("legislation.rada.urlopen", side_effect=TimeoutError())
    def test_timeout_budget_does_not_replace_cache(self, request, sleep):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "prior").write_bytes(b"saved")
            with self.assertRaises(TimeoutError):
                Client(root).read("prior", "text/plain", bytes)
            self.assertEqual(request.call_count, 3)
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual((root / "prior").read_bytes(), b"saved")

    @patch("legislation.rada.urlopen")
    def test_rejects_wrong_card_before_caching(self, request):
        response = request.return_value.__enter__.return_value
        response.status = 200
        response.headers.get_content_type.return_value = "application/json"
        response.read.return_value = json.dumps(card()).encode()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                Client(Path(tmp)).card(WATCH[0])
            self.assertEqual(list(Path(tmp).iterdir()), [])
        req = request.call_args.args[0]
        self.assertEqual(req.get_header("User-agent"), "OpenData")
        self.assertTrue(req.full_url.endswith("/100/97-%D0%B2%D1%80.json"))


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.source = example(1, "Стаття 4. Джерела\n" + CLAUSE + "\n" + CLAUSE)
        self.target = example(2, "Стаття 1. Загальні положення\n" + CLAUSE, True)
        self.acts = {1: self.source, 2: self.target}

    def test_target_change_triggers_one_finding(self):
        active = replace(self.target, meta=dict(self.target.meta, repealed_on=None))
        self.assertFalse(scan({1: self.source, 2: active}, WATCH))
        hits = scan(self.acts, WATCH)
        self.assertEqual(list(hits), ["repealed:1:4:2:2025-08-28"])
        self.assertEqual(next(iter(hits.values())).line, 4)

    def test_excludes_editorial_repeal_and_transitional_text(self):
        source = example(1, "\n".join([
            "Стаття 1. Приклад", "{Примітка", CLAUSE, "}",
            "Визнати акт, пов’язаний з Господарським кодексом України, таким, що втратив чинність.",
            "Стаття 17. Прикінцеві та перехідні положення", CLAUSE,
            "Стаття 602. Цитований акт", CLAUSE,
        ]))
        self.assertFalse(scan({1: source, 2: self.target}, WATCH))

    def test_quarantines_duplicate_and_flattened_article_numbers(self):
        labels = ["9", "91", "92", "10", "24", "241", "25", "240", "241", "242", "242-1"]
        source = example(1, "\n".join(f"Стаття {s}. Приклад\n{CLAUSE}" for s in labels))
        rows, excluded = body(source)
        self.assertEqual([num for num, _ in excluded], ["91", "92", "241", "241"])
        self.assertEqual([num for num, _, _ in rows], ["9", "10", "24", "25", "240", "242", "242-1"])

    def test_changed_evidence_reopens_decision(self):
        hit, = scan(self.acts, WATCH).values()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "findings/reviews/UA-0005.json"
            path.parent.mkdir(parents=True)
            facts = observation(hit.key, self.acts, hit)
            case = decide({"key": hit.key}, facts, "needs_review", "Question", "Test", "2026-01-01")
            data = json.dumps(decide(case, facts, "dismissed", "Historical reference.",
                                     "Test", "2026-01-02", facts["source_url"]))
            path.write_text(data)
            self.assertIn("Відхилено", register(catalogue(root, self.acts, {hit.key: hit})))
            self.acts[1] = example(1, "Стаття 4. Зміни\n" + CLAUSE)
            self.assertIn("повторна перевірка", register(catalogue(root, self.acts, scan(self.acts, WATCH))))
            self.assertIn("UA-0005", register(catalogue(root, self.acts, {})))
            self.assertEqual(path.read_text(), data)

    def test_sync_idempotence_and_failed_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = Mock()
            today = date(2026, 1, 1)
            client.fetch.side_effect = [self.source, self.target] * 2
            self.assertTrue(sync(root, WATCH, client, today))
            self.assertEqual(sync(root, WATCH, client, today), [])
            client.fetch.side_effect = [example(1, "Зміна\n" + CLAUSE), TimeoutError()]
            with self.assertRaises(TimeoutError):
                sync(root, WATCH, client, today)
            self.assertEqual(load_acts(root, WATCH), self.acts)
            client.fetch.side_effect = [replace(self.source, meta=dict(self.source.meta, edition="2024-01-01"))]
            with self.assertRaises(ValueError):
                sync(root, WATCH, client, today)

    def test_offline_integrity_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = render(root, self.acts, WATCH)
            update(root, files)
            (root / "findings/README.md").write_text("stale")
            with self.assertRaises(ValueError):
                update(root, files, check=True)
            (root / "acts/1/text.txt").write_bytes(b"partial")
            with self.assertRaises(ValueError):
                load_acts(root, WATCH)
