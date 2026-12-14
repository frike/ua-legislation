import unittest

from legislation.coverage import catalogue, compare


class CoverageTests(unittest.TestCase):
    def test_dates_are_unique_and_later_editions_are_excluded(self):
        item = catalogue({
            "nreg": "318/97-вр", "dokid": 9252, "datred": 20241115,
            "eds": [{"datred": n} for n in (20241115, 30000101, 20270101, 20241115, 20030101)]
        })
        self.assertIn("318/97-%D0%B2%D1%80.json", item["card"])
        saved, gaps, future, extra = compare(item, {"2024-11-15", "2010-01-01"})
        self.assertEqual(saved, {"2024-11-15"})
        self.assertEqual(gaps, {"2003-01-01"})
        self.assertEqual(future, {"2027-01-01", "3000-01-01"})
        self.assertEqual(extra, {"2010-01-01"})

    def test_reject_incomplete_edition_list(self):
        with self.assertRaises(ValueError):
            catalogue({"nreg": "100-10", "datred": 20241115, "eds": []})
