import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from legislation.analytics import csv_bytes, html, missing, tables, totals
from legislation.cases import decide, observation, state, validate
from legislation.checks import scan
from legislation.editions import daily, delta, edition_date, read_index
from legislation.graph import describe, import_graph, lookup, observe
from legislation.references import Locations
from legislation.tracker import checked, compare_exports, refresh
from tests.test_pilot import example, CLAUSE, WATCH

HEADER = "modified\tnreg\ted\n"
A = "2026-01-01T10:00:00\ta-1\t20241224\n"
B = "2026-01-02T10:00:00\tb-2\t20260102\n"
OLD = (HEADER + A).encode()
NEW = (HEADER + A.replace("10:00", "09:00") + B).encode()


class CaseTests(unittest.TestCase):
    def setUp(self):
        self.acts = {1: example(1, "Стаття 4. Тест\n" + CLAUSE), 2: example(2, "Стаття 1. Тест", True)}
        self.hit, = scan(self.acts, WATCH).values()
        self.initial = observation(self.hit.key, self.acts, self.hit)
        self.case = decide({"key": self.hit.key}, self.initial, "needs_review", "Test",
                           "Reviewer", "2026-01-01")

    def test_missing_is_not_closure_and_reappearance_reopens(self):
        self.acts[1] = example(1, "Стаття 4. Зміна\nІнший текст")
        self.acts[1].meta["source"] += "new"
        self.assertFalse(scan(self.acts, WATCH))
        facts = observation(self.hit.key, self.acts, None)
        self.assertEqual(state(self.case["history"][-1], facts), "absent")
        for cite in ("", "invented", facts["target_url"]):
            with self.assertRaises(ValueError):
                decide(self.case, facts, "resolved", "Fixed", "Reviewer", "2026-01-02", cite)
        closed = decide(self.case, facts, "resolved", "Changed source", "Reviewer", "2026-01-02",
                        facts["source_url"])
        last = closed["history"][-1]
        self.assertEqual(state(last, facts), "resolved")
        self.assertEqual(state(last, self.initial), "reopened")
        self.assertEqual(state(last, None), "untracked")
        self.assertEqual(len(closed["history"]), 2)
        self.assertEqual(len(self.case["history"]), 1)

    def test_equal_text_new_edition_is_quiet_but_inconsistent_hash_needs_review(self):
        updated = {**self.initial, "target_edition": "2026-01-02"}
        self.assertEqual(state(self.case["history"][-1], updated), "needs_review")
        self.assertEqual(state(self.initial, dict(self.initial, fingerprint="changed")), "reopened")
        with self.assertRaises(ValueError):
            decide(self.case, self.initial, "resolved", "No change", "Reviewer", "2026-01-02",
                   self.initial["source_url"])
        self.case["history"][0]["target_sha256"] = "altered"
        with self.assertRaises(ValueError):
            validate(self.case)

    def test_joint_titles_are_explicit_and_opt_in(self):
        form = "Цивільним та Господарським кодексами України"
        self.acts[1] = example(1, "Стаття 4. Приклад\n" + form)
        self.assertFalse(scan(self.acts, WATCH))
        hits = scan(self.acts, [WATCH[0], dict(WATCH[1], joint_aliases=[form])])
        self.assertEqual(hits[self.hit.key].reference, form)


class GraphTests(unittest.TestCase):
    def test_graph_history_direction_missing_endpoints_and_atomic_replay(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        docs = "1\ta-1\tАкт А\t5\t1\t1:1:1\t\t1\t20241224\n2\tb-2\tB\t5\t1\t1:1:2\t\t1\t20260102\n"
        import_graph(db, docs.encode("cp1251"), b"from,to,typ,vid\n1,2,p,6\n2,1,z,6\n1,3,p,1\n")
        self.assertEqual(observe(db, OLD, "2026-01-01"), 0)
        self.assertEqual(observe(db, NEW, "2026-01-02"), 2)
        self.assertEqual(observe(db, NEW, "2026-01-02"), 0)
        for raw, day in ((OLD, "2026-01-01"), (OLD, "2026-01-02"), (NEW + B.encode(), "2026-01-03")):
            with self.assertRaises(ValueError):
                observe(db, raw, day)
        summary = describe(db)
        self.assertEqual(summary["event"], 2)
        self.assertEqual(summary["related_documents"], 2)
        self.assertEqual(summary["connected"], 2)
        self.assertEqual([u["dst"] for u in summary["unmatched"]], [3])
        self.assertEqual(len(lookup(db, "a-1")["relations"]), 3)
        self.assertEqual(observe(db, OLD, "2026-01-03"), 2)
        self.assertEqual([r["kind"] for r in lookup(db, "b-2")["changes"]], ["added", "removed"])

    def test_git_tracker_is_idempotent_and_preserves_a_failed_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "watchlist.json").write_text("[]")
            (root / "findings").mkdir()
            (root / "findings/index.json").write_text("[]")
            self.assertEqual(len(refresh(root, NEW, OLD)), 3)
            self.assertEqual(refresh(root, NEW), [])
            with self.assertRaises(ValueError):
                refresh(root, b"incomplete")
            self.assertEqual(checked(root), read_index(NEW))

    def test_timestamps_are_not_new_editions(self):
        changes = compare_exports(read_index(OLD), read_index(NEW), {"a-1": {"UA-0002", "UA-0001"}})
        self.assertEqual([i["kind"] for i in changes], ["added", "time"])
        self.assertEqual(changes[1]["cases"], "UA-0001 UA-0002")
        updated = read_index(OLD.replace(b"01-01", b"01-02"))
        self.assertEqual(delta(read_index(OLD), updated, {})[0]["kind"], "date")
        values = daily(read_index(NEW), date(2026, 1, 2), 3)
        self.assertEqual([r["edition_pairs"] for r in values], [0, 0, 1])
        self.assertEqual([r["modified_pairs"] for r in values], [0, 1, 1])
        self.assertEqual(edition_date("30000101"), "")
        self.assertEqual(edition_date("1997051222"), "")


class ReportTests(unittest.TestCase):
    def test_archive_and_mirror_union_removes_duplicates_and_already_held_pairs(self):
        act = dict(dokid="1", nreg="a", title="A")
        archive = [dict(act, path="a.txt", missing_dates="2015-03-01 2026-01-01")]
        pilot = [dict(act, status="saved", edition="2026-01-01"),
                 dict(act, status="gap", edition="2015-02-01"),
                 dict(act, status="gap", edition="2015-03-01")]
        result = missing(archive, pilot, {"a.txt": {"2015-02-01"}})
        self.assertEqual([(r["edition"], r["listed_by"]) for r in result], [("2015-03-01", "both")])

    def test_unanchored_link_does_not_inherit_the_previous_paragraph(self):
        parser = Locations()
        link = '<a href="https://zakon.rada.gov.ua/laws/show/436-15"><b>test</b></a>'
        parser.feed('<body><p><a name="n1"></a>' + link + "</p><p>" + link + "</p></body>")
        self.assertEqual(list(parser.locations()), [(1, "n1", "test"), (2, "", "test")])

    def test_exports_are_safe_and_consistent(self):
        with self.assertRaises(ValueError):
            csv_bytes([{"title": "=cmd()"}])
        config = json.loads(Path("reports/sources.json").read_bytes())
        _, data, meta = tables(config)
        stats = totals(data, meta)
        self.assertEqual(stats["union_docs"], len({r["nreg"] for r in data["archive"] + data["editions"]}))
        for r in data["archive"]:
            self.assertEqual(int(r["indexed"]), int(r["overlap"]) + len(r["missing_dates"].split()))
            self.assertEqual(int(r["archived"]), int(r["overlap"]) + int(r["archive_only"]))
        data["changes"][0]["title"] = "</script><i>},{"
        output = html(data, meta, stats)
        self.assertNotIn("</script><i>", output)
        raw = output.split('type="application/json">')[1].split("</script>")[0]
        self.assertEqual(json.loads(raw)["changes"][0]["title"], "</script><i>},{")
