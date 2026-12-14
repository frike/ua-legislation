"""Rule precedence, textual evidence and independent same-title matches."""

import unittest
from types import SimpleNamespace

from legislation.categories import TYPES, add_namesakes, classify, role


class CategoryTests(unittest.TestCase):
    def test_examples_are_explained_outside_the_linked_title(self):
        target = 'Закону України "Про порядок дій"'
        examples = {
            "provision": "Відповідно до вимог частини третьої статті 26-1 ",
            "scope": "Не застосовуються положення ",
            "definition": "Інші терміни вживаються у значенні, наведеному в статтях ",
            "framework": "Законодавство складається з цього Закону та ",
            "powers": "Орган має право діяти відповідно до ",
            "requirements": "Статут повинен відповідати вимогам ",
            "procedure": "Договір укладається відповідно до ",
            "other": "Згадка ",
        }
        self.assertEqual(set(examples), set(TYPES) - {"none"})
        for expected, prefix in examples.items():
            with self.subTest(expected):
                code, cue = role(prefix + target, target)
                self.assertEqual(code, expected)
                self.assertIn(cue, prefix)
                self.assertEqual(bool(cue), code != "other")

    def test_context_does_not_leak_between_titles_or_sentences(self):
        name = '"Про доступ"'
        for phrase in ('Згадка "Про порядок дій" та ', "Особа має право діяти. Згадка ",
                       "Згідно зі статтею 3 цього Закону та ", "Вимоги іншого акта; згадка "):
            self.assertEqual(role(phrase + name, name), ("other", ""))
        self.assertEqual(role("Положення " + name + " не поширюються на договори.", name)[0], "scope")
        self.assertEqual(role("У значенні " + name + " та " + name, name), ("other", ""))
        self.assertEqual(role("Особа має право діяти", name), ("other", ""))

    def test_last_known_match_remains_classifiable_without_changing_review(self):
        prior = dict(matched=True, quote="У значенні Закону", reference="Закону", status="dismissed")
        no_match = dict(matched=False, quote="", reference="")
        self.assertEqual(classify(None, [prior, no_match])["code"], "definition")
        self.assertEqual(classify(no_match, [prior])["origin"], "history")
        current = dict(prior, quote="У порядку, встановленому Законом", reference="Законом")
        self.assertEqual(classify(current, [prior])["code"], "procedure")
        self.assertEqual(classify(current, [prior])["origin"], "current")
        self.assertEqual(prior["status"], "dismissed")
        self.assertEqual(classify(None, [])["code"], "other")

    def test_same_title_requires_another_active_identity(self):
        def doc(key, status, title):
            return SimpleNamespace(key=key, meta=dict(dokid=key, nreg=str(key), number=str(key), status=status,
                                                      title=title, edition="2026-01-01"))
        acts = {1: doc(1, 1, "Про зв’язок"), 2: doc(2, 5, "Про  зв'язок"), 3: doc(3, 1, "Про зв'язок"),
                4: doc(4, 5, "Про зв'язок і послуги")}
        cases = [dict(target_id=i, namesakes=[]) for i in [1, 2, 8]]
        add_namesakes(cases, acts)
        self.assertEqual([a["dokid"] for a in cases[0]["namesakes"]], [2])
        self.assertEqual(cases[1]["namesakes"], [])
        self.assertEqual(cases[2]["namesakes"], [])
