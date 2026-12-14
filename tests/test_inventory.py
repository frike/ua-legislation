import unittest

from legislation.inventory import render, signatures


class InventoryTests(unittest.TestCase):
    def test_signature_before_annex_and_older_inline_forms(self):
        examples = [
            ("м. Київ\n1 липня 2014 року\n№ 1556-VII\n\nДодаток № 13-IV", "1556-VII", 3),
            ("м. Київ, 27 лютого 1991 року N 791а-XII", "791а-XII", 1),
            ("м.Київ, 30 червня 1983 р. N 5464-X", "5464-X", 1),
            ("м. Київ,\n22 квітня 1996 року\n№ 123/96-ВР", "123/96-ВР", 3),
        ]
        for text, number, line in examples:
            with self.subTest(number=number):
                self.assertEqual(signatures(text), [(number, line)])

    def test_citations_and_approving_law_do_not_identify_text(self):
        text = "{Затверджується Законом № 322-VIII від 10.12.71}\n№ 2222-IV від 08.12.2004"
        self.assertEqual(signatures(text), [])

    def test_full_number_only_and_stable_order(self):
        meta = {"number": "1556-VII", "dokid": 429584, "nreg": "1556-18"}
        entries = {
            "2015/New [copy].txt": [("1556-VII", 12)],
            "2015/Про вищу освіту.txt": [("1556-VI", 10)],
            "2015/Unknown.txt": [],
        }
        rendered = render(entries, [meta])
        self.assertEqual(rendered, render(dict(reversed(entries.items())), [meta]))
        self.assertIn("2015/New%20%5Bcopy%5D.txt#L12", rendered)
        self.assertEqual(rendered.count("../acts/429584/edition.json"), 1)
        self.assertIn("1556-VI | Поза переліком", rendered)
        self.assertIn("Не знайдено | Звірити вручну", rendered)

    def test_ambiguity_in_either_collection_prevents_links(self):
        meta = {"number": "123-IV", "dokid": 1, "nreg": "123-15"}
        block = [("123-IV", 1)]
        for entries, watched in [
            ({"a": block * 2}, [meta]),
            ({"a": block, "b": block}, [meta]),
            ({"a": block}, [meta, {**meta, "dokid": 2}]),
        ]:
            with self.subTest(entries=entries, watched=watched):
                result = render(entries, watched)
                self.assertEqual(result.count("Неоднозначно, звірити вручну"), len(entries))
                self.assertNotIn("../acts/", result)
