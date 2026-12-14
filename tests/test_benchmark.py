import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from legislation.benchmark import benchmark


class BenchmarkTests(unittest.TestCase):
    def test_signals_include_numeric_references_but_are_not_legal_decisions(self):
        target = {"nreg": "436-15", "dokid": 1, "aliases": ["Господарським кодексом України"]}
        url = "https://zakon.rada.gov.ua/laws/show/436-15"
        examples = [
            f'<a href="{url}">self</a>',
            f'<a href="{url}#n1">Господарським</a> кодексом&nbsp;України',
            f'Цивільним та <a href="{url}/paran1">Господарським</a> кодексами України',
            f'{{Втрата чинності на підставі <a href="{url}">436-15</a>}}',
            f'<a href="{url}0">інший акт</a>',
            '<a href="https://example.org/laws/show/436-15">436-15</a>',
            'Господарським кодексом України',
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.zip"
            with ZipFile(path, "w") as archive:
                for i, body in enumerate(examples, 1):
                    html = f"<html><body>{body}</body></html>"
                    archive.writestr(f"d{i}.htm", html.encode("utf8" if i % 2 else "cp1251"))
            result = benchmark(path, target)
            self.assertEqual(result["links"], 3)
            self.assertTrue(result["target_excluded"])
            self.assertEqual(result["dokid_by_signal"], {
                "both": [2], "link_only": [3, 4], "title_only": [7],
            })
            self.assertEqual(result["documents_by_signal"]["neither"], 2)

    def test_published_sample_is_disjoint_and_accounts_for_every_file(self):
        report = json.loads(Path("docs/evidence/benchmark-2026-12-11.json").read_bytes())
        groups = report["dokid_by_signal"]
        unique = set()
        for key, ids in groups.items():
            self.assertEqual(len(ids), report["documents_by_signal"][key])
            unique.update(ids)
        self.assertNotIn(report["target"]["dokid"], unique)
        self.assertEqual(len(unique) + report["documents_by_signal"]["neither"] + 1,
                         report["documents"])
