"""Exercise the local site offline, including ID aliases, evidence and CSV."""

import csv
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from legislation import library, regulations, site
from legislation.primary import read_index


class SiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dest = Path(tmp.name) / "index.sqlite3"
        cls.root = Path.cwd()
        cls.index = read_index(cls.root)
        cls.extra = list(regulations.load(cls.root))
        cls.cases = json.loads(Path("findings/index.json").read_bytes())
        library.build(cls.root, cls.dest)
        cls.db = library.connect(cls.dest)
        cls.addClassCleanup(cls.db.close)

    def test_rebuild_has_all_rows_and_is_read_only(self):
        self.assertTrue(library.current(self.root, self.dest))
        for table, count in (("law", len(self.index) + len(self.extra)),
                             ("regulation", len(self.extra)), ("citation", sum(r["links"] for r in self.index.values())),
                             ("finding", len(self.cases)), ("decision", sum(len(r["history"]) for r in self.cases))):
            self.assertEqual(self.db.execute("SELECT count(*) FROM " + table).fetchone()[0], count)
        with self.assertRaises(sqlite3.OperationalError):
            self.db.execute("DELETE FROM finding")

    def test_groups_filters_and_full_csv(self):
        for by in ("doc", "target", "category", "rule"):
            self.assertEqual(sum(r["n"] for r in library.groups(self.db, {}, by)), len(self.cases))
            self.assertIn('class="group"', site.route(self.db, "/?group=" + by))
        for name, mode in (("queue", ("automatic", "registered")), ("namesake", ("yes", "no")),
                           ("period", ("before", "on", "after"))):
            total = 0
            for value in mode:
                expected = library.counts(self.db, {name: value})[0]
                data = site.route(self.db, "/cases.csv?" + urlencode({name: value, "page": 2}))
                rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
                self.assertEqual(len(rows), expected)
                total += expected
                if name == "period":
                    for row in rows:
                        edition, day = row["source_edition"], row["event"]
                        self.assertEqual(value, "before" if edition < day else "after" if edition > day else "on")
            applicable = sum(bool(r["event"] and r["current"]) for r in self.cases)
            self.assertEqual(total, applicable if name == "period" else len(self.cases))
        case = self.cases[0]
        params = dict(q=case["id"].lower(), status=case["status"], article=case["article"],
                      doc=case["source_id"], target=case["target_id"])
        self.assertEqual([r["id"] for r in library.findings(self.db, params)], [case["id"]])
        self.assertEqual(library.counts(self.db, dict(params, article="9999999"))[0], 0)

    def test_category_filters_preserve_rows_and_evidence(self):
        all_ids = set()
        for group in library.groups(self.db, {}, "category"):
            query = urlencode({"category": group["id"]})
            data = site.route(self.db, "/cases.csv?" + query)
            rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
            self.assertEqual(len(rows), group["n"])
            for row in rows:
                self.assertEqual(row["category_label"], group["title"])
                self.assertEqual(row["category"], group["id"])
                self.assertNotIn(row["id"], all_ids)
                all_ids.add(row["id"])
                if row["category_origin"] == "current":
                    self.assertIn(row["category_cue"], row["quote"])
        self.assertEqual(all_ids, {r["id"] for r in self.cases})
        params = dict(namesake="yes", period="after")
        for g in library.groups(self.db, params, "category"):
            page = site.route(self.db, "/?" + urlencode(dict(params, category=g["id"])))
            self.assertIn("namesake=yes", page)
            rows = list(library.findings(self.db, dict(params, category=g["id"]), export=True))
            self.assertEqual(len(rows), g["n"])
            self.assertTrue(all(r["namesakes"] and r["current"]["source_edition"] > r["event"] for r in rows))
        self.assertEqual(library.counts(self.db, dict(category="' OR 1=1"))[0], 0)

    def test_update_view_and_csv_split_changes_by_key(self):
        revision, raw = self.db.execute("SELECT * FROM comparison").fetchone()
        view = site.route(self.db, "/?queue=updates")
        self.assertIn("Лише нові й змінені", site.route(self.db, "/"))
        if not revision:
            self.assertIn("Бракує попереднього зрізу", view)
            return
        self.assertIn(revision[:10], view)
        entries = json.loads(raw)
        active = {r["key"] for r in entries if r["change"] not in {"unrelated", "same"}}
        results = list(library.findings(self.db, {"queue": "updates"}, export=True))
        self.assertEqual({r["key"] for r in results}, active & {r["key"] for r in self.cases})
        for path, expected in (("/changes.csv", active), ("/changes.csv?all=1", {r["key"] for r in entries})):
            rows = csv.DictReader(io.StringIO(site.route(self.db, path).decode("utf-8-sig")))
            self.assertEqual({r["key"] for r in rows}, expected)
        self.assertEqual(len(site.route(self.db, "/cases.csv?queue=updates").splitlines()), len(results) + 1)

    def test_case_explains_which_target_is_checked(self):
        for case in self.cases:
            ref = (case["current"] or {}).get("context")
            if not ref:
                continue
            page = site.route(self.db, "/case/" + case["id"])
            self.assertIn("Що перевіряємо після оновлення", page)
            if ref["mode"] == "article" and case["scope"] == "primary":
                self.assertIn(f'/law/{case["target_id"]}?article={ref["article"]}', page)
            if ref["mode"] == "document":
                self.assertIn("Однозначно визначити", page)

    def test_excluded_permalinks_are_explained_separately(self):
        audit = json.loads(Path("findings/exclusions.json").read_bytes())
        listed = site.route(self.db, "/excluded")
        for old in audit["items"]:
            self.assertIn(old["id"], listed)
            if old["key"] not in {r["key"] for r in self.cases}:
                page = site.route(self.db, "/case/" + old["id"])
                self.assertIn("Виправлення розбору", page)
                self.assertIn(audit["revision"], page)
                self.assertIn("#L" + str(old["line"]), page)
                self.assertEqual(library.counts(self.db, {"q": old["id"]})[0], 0)

    def test_text_problems_have_anchors_on_both_sides_and_no_repeal_date(self):
        results = list(library.findings(self.db, {"rule": "text"}, export=True))
        self.assertEqual({r["key"] for r in results}, {r["key"] for r in self.cases if not r["event"]})
        self.assertEqual(library.counts(self.db, {"rule": "text", "period": "after"})[0], 0)
        self.assertEqual(library.counts(self.db, {"rule": "unknown"})[0], 0)
        for r in results:
            facts = r["current"] or {}
            self.assertFalse(r["event"] or r["basis"] or r["namesakes"])
            if not facts.get("matched"):
                continue
            page = site.route(self.db, "/case/" + r["id"])
            self.assertIn(r["rule_label"], page)
            self.assertNotIn("втратив чинність", page)
            self.assertIn(f'#L{facts["line"]}', page)
            other = facts["comparison"]
            if r["rule"] == "repeated_word":
                self.assertFalse(other["target_line"])
                continue
            self.assertIn(f'#L{other["target_line"]}', page)
            self.assertIn(other["target_reference"], other["target_quote"])
            body = self.db.execute("SELECT body FROM law WHERE id=?", (r["target_id"],)).fetchone()[0]
            self.assertEqual(body.splitlines()[other["target_line"]-1], other["target_quote"])
            self.assertEqual(library.counts(self.db, {"q": r["id"], "article": other["target_article"]})[0], 1)

    def test_plain_language_dates_and_permalinks(self):
        detail = site.route(self.db, "/case/UA-0005")
        self.assertIn("втратив чинність 28.08.2025", detail)
        self.assertNotIn("Подія в картці", detail)
        slug = self.db.execute("SELECT slug FROM finding WHERE id='UA-0005'").fetchone()[0]
        self.assertEqual(detail, site.route(self.db, "/case/" + slug))
        for edition, phrase in [("2026-08-24", "уже втратив"), ("2025-08-28", "дати збігаються"),
                                ("2024-01-01", "передує")]:
            row = dict(current=dict(source_edition=edition, matched=True), event="2025-08-28",
                       target="Акт <1>", basis=["4196-20"], article="41")
            message = site.explanation(self.db, row)
            self.assertIn(phrase, message)
            self.assertIn("Акт &lt;1&gt;", message)
            self.assertIn("/show/4196-20", message)
        for r in self.cases:
            facts = r["current"] or {}
            if facts.get("matched") and r["scope"] == "primary":
                body = self.db.execute("SELECT body FROM law WHERE id=?", (r["source_id"],)).fetchone()[0]
                self.assertEqual(body.splitlines()[facts["line"]-1], facts["quote"])

    def test_regulation_search_and_linked_passages(self):
        combined, _ = library.search(self.db, {})
        self.assertEqual(combined, len(self.index) + len(self.extra))
        self.assertEqual(library.search(self.db, {"collection": "primary"})[0], len(self.index))
        q = {"collection": "regulations"}
        self.assertEqual(library.search(self.db, q)[0], len(self.extra))
        self.assertEqual(library.search(self.db, dict(q, publisher="2"))[0],
                         sum(r["orgid"] == 2 for r, _, _ in self.extra))
        self.assertEqual(library.search(self.db, dict(q, code="yes"))[0], sum(bool(m) for _, _, m in self.extra))
        self.assertEqual(library.search(self.db, dict(q, code="no"))[0], sum(not m for _, _, m in self.extra))
        self.assertIn("Господарського кодексу", site.route(self.db, "/laws?collection=regulations"))
        for row, text, places in self.extra:
            total, result = library.search(self.db, dict(q, q=row["nreg"]))
            self.assertEqual((total, result[0]["id"]), (1, row["dokid"]))
            url = f"/law/{row['dokid']}"
            page = site.route(self.db, url)
            self.assertIn(site.e(row["source"]), page)
            self.assertIn(site.e(row["publisher"]), page)
            for hit in places:
                n = hit["line"]
                self.assertIn(f'?line={n}#L{n}', page)
                self.assertIn(f'id="L{n}"', site.route(self.db, url + f"?line={n}"))
                self.assertEqual(hit["quote"], text.splitlines()[n - 1])
        origin, target, n = self.db.execute(
            "SELECT doc,target,line FROM regulation_source ORDER BY doc,line LIMIT 1").fetchone()
        self.assertIn(f'/law/{target}', site.route(self.db, f'/law/{origin}'))
        self.assertIn(f'/law/{origin}?line={n}', site.route(self.db, f'/law/{target}'))

    def test_literal_search_and_bounded_routes(self):
        full, _ = library.search(self.db, {"q": "України"})
        self.assertGreater(full, 0)
        exact, rows = library.search(self.db, {"q": "675-19"})
        if any(r["nreg"] == "675-19" for r in self.index.values()):
            self.assertEqual(exact, 1)
            self.assertEqual(rows[0]["nreg"], "675-19")
            law = site.route(self.db, f"/law/{rows[0]['id']}?line=1")
            self.assertIn('id="L1"', law)
        for url in ("/", "/laws"):
            page = site.route(self.db, url + "?" + urlencode({"q": '<script>" OR *', "article": "' OR 1=1"}))
            self.assertNotIn("<script>", page)
            self.assertIn("&lt;script&gt;", page)
        for url in ("/.cache/library.sqlite3", "/case/UA-0000", "/law/../../index", "/law/0"):
            with self.assertRaises(LookupError):
                site.route(self.db, url)
