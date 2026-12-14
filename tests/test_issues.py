"""Text comparisons must have two real locations or one literal repetition."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from legislation.cases import catalogue, decide, observation, state
from legislation.issues import text_issues
from legislation.rada import Act, digest


def law(key, text, status=5):
    raw = text.encode()
    return Act(dict(dokid=key, nreg=f"{key}-20", number=f"{key}-IX", title=f"Приклад {key}",
                    status=status, perv=1, edition="2025-01-01", basis=[], sha256=digest(raw),
                    source=f"https://data.rada.gov.ua/laws/show/{key}-20/ed20250101"), raw)


def definition(key, meaning):
    return law(key, f"Стаття 1. Визначення термінів\n1) учасник - {meaning};")


class TextIssueTests(unittest.TestCase):
    def test_require_explicit_removal_without_reused_number_or_quoted_amendment(self):
        start = "Стаття 1. Приклад\nВідповідно до статті 2 цього Закону.\n"
        marker = "{Статтю 2 виключено на підставі Закону № 5-IX}"
        hit, = text_issues({1: law(1, start + marker)}).values()
        self.assertEqual(hit.key, "removed_article:1:1:1:2")
        self.assertEqual(hit.comparison["target_quote"], marker)
        self.assertEqual(hit.comparison["target_line"], 3)
        for text in [start, start + marker + "\nСтаття 2. Відновлена", start + marker + "\n" + marker,
                     start + "ПРИКІНЦЕВІ ТА ПЕРЕХІДНІ ПОЛОЖЕННЯ\n" + marker,
                     start.replace("цього", "іншого") + marker, start.replace("2 цього", "2-1 цього") + marker]:
            self.assertEqual(text_issues({1: law(1, text)}), {})
        self.assertFalse(text_issues({1: law(1, start + marker, status=1)}))

    def test_numbered_part_and_renumbering_guards(self):
        start = ("Стаття 1. Умови\nДіяти згідно з частиною третьою статті 2 цього Кодексу.\n"
                 "Стаття 2. Виконання\n1. Перша.\n2. Друга.\n")
        marker = "{Частину третю статті 2 виключено на підставі Закону № 5-IX}"
        hit, = text_issues({1: law(1, start + marker)}).values()
        self.assertEqual(hit.key, "removed_part:1:1:1:2.3")
        for text in (start + marker + "\n3. Нова частина.", start + marker.replace("третю", "першу"),
                     start + marker[:-1] + " - четверту вважати третьою}",
                     start.replace("1. Перша.\n2. Друга.", "Без номерів.") + marker):
            self.assertFalse(text_issues({1: law(1, text)}))

    def test_same_unit_with_different_endpoints_only(self):
        a = definition(1, "особа віком від 10 до 36 років")
        b = definition(2, "особа віком від 10 років до 35 років")
        hit, = text_issues({2:b, 1:a}).values()
        self.assertEqual(hit.rule, "different_limits")
        self.assertEqual(hit.reference, "від 10 до 36 років")
        self.assertEqual(hit.comparison["target_reference"], "від 10 років до 35 років")
        for meaning in ("особа віком від 10 років до 36 років", "особа зі стажем від 10 до 20 днів"):
            self.assertFalse(text_issues({1:a, 2:definition(2, meaning)}))

    def test_inserted_fragment_not_just_any_word_difference(self):
        a = definition(1, "особа віком до 18 років")
        b = definition(2, "особа віком до 18 років, якщо немає іншого обмеження")
        hits = text_issues({2:b, 1:a})
        hit, = hits.values()
        self.assertEqual(hit.rule, "extra_clause")
        self.assertEqual(hit.comparison["target_reference"], "якщо немає іншого обмеження")
        self.assertEqual(hit.key, next(iter(text_issues({1:a, 2:b}))))
        for meaning in ("особа віком до 18 років", "інший опис цього терміна з різними словами",
                        "особа віком до 18 років включно"):
            self.assertFalse(text_issues({1:a, 2:definition(2, meaning)}))
        self.assertFalse(text_issues({1:a, 2:law(2, b.text.decode() + "\n" + b.lines[1])}))

    def test_repeated_locator_and_not_an_arbitrary_repeated_noun(self):
        text = ("Стаття 3. Порядок\nДо статті статті 6 цього Закону.\n"
                "Приєднання до свого прізвища прізвища другого з подружжя.\n"
                "{У тексті частиною частиною не є самостійною нормою.}")
        found, = text_issues({1:law(1, text)}).values()
        self.assertEqual((found.rule, found.reference), ("repeated_word", "статті статті"))

    def test_review_and_resolution_use_both_edition_hashes(self):
        acts = {1: definition(1, "особа віком до 18 років"),
                2: definition(2, "особа віком до 18 років, яка подала відповідні документи")}
        hits = text_issues(acts)
        hit, = hits.values()
        facts = observation(hit.key, acts, hit)
        bad = replace(hit, comparison=dict(hit.comparison, target_quote="Підміна"))
        with self.assertRaises(ValueError):
            observation(hit.key, acts, bad)
        opened = decide(dict(key=hit.key, scope="primary"), facts, "needs_review", "Перевірка", "Тест", "2026-01-01")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "findings/reviews/UA-0099.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(opened))
            r, = catalogue(root, acts, hits, "primary")
            self.assertEqual((r["id"], r["event"], r["rule"]), ("UA-0099", "", "extra_clause"))
            acts[2] = definition(2, "особа віком до 18 років")
            missing, = catalogue(root, acts, text_issues(acts), "primary")
            self.assertEqual(missing["status"], "absent")
            with self.assertRaises(ValueError):
                decide(opened, missing["current"], "resolved", "Зміна", "Тест", "2026-01-02", acts[1].meta["source"])
            closed = decide(opened, missing["current"], "resolved", "Зміна", "Тест", "2026-01-02", acts[2].meta["source"])
            self.assertEqual(state(closed["history"][-1], facts), "reopened")
