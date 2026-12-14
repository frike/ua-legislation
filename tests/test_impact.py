"""Changes outside the actual dependency must not create another alert."""

import json
import tempfile
import unittest
from pathlib import Path

from legislation import changes
from legislation.cases import catalogue, decide, observation, state
from legislation.checks import scan
from legislation.impact import change
from legislation.issues import text_issues
from tests.test_issues import definition, law
from tests.test_pilot import example, WATCH as PILOT


WATCH = [PILOT[0], dict(PILOT[1], aliases=["Господарського кодексу України"])]
SOURCE = "Стаття 4. Правила\nЗгідно з положеннями статті 2 Господарського кодексу України."
TARGET = "Стаття 1. Вступ\nЗагальний текст.\nСтаття 2. Предмет\n1. Зміст норми."


def linked(target=TARGET, source=SOURCE, **meta):
    acts = {1: example(1, source), 2: example(2, target, True)}
    acts[2].meta.update(meta)
    hit, = scan(acts, WATCH).values()
    return hit.key, observation(hit.key, acts, hit)


class ImpactTests(unittest.TestCase):
    def setUp(self):
        self.key, self.old = linked()
        self.assertEqual(self.old["context"]["mode"], "article")
        self.last = dict(self.old, status="dismissed")

    def test_move_lines_or_edit_another_article_on_either_side(self):
        for _, updated in [
            linked(edition="2026-02-02"),
            linked(target=TARGET.replace("Загальний текст.", "Новий вступ.\nДодано абзац.")),
            linked(source="Стаття 3. Вступ\nДоданий абзац.\n" + SOURCE),
        ]:
            self.assertEqual(change(self.old, updated), "unrelated")
            self.assertEqual(state(self.last, updated), "dismissed")
            self.assertEqual(state(dict(self.last, status="confirmed"), updated), "confirmed")

    def test_same_day_correction_repeal_basis_and_lost_target_are_not_quiet(self):
        for (_, current), reason in [
            (linked(target=TARGET.replace("Зміст", "Інший зміст")), "target"),
            (linked(source=SOURCE + "\nВиняток для цієї статті."), "source"),
            (linked(target=TARGET.replace("Стаття 2.", "Стаття 3.")), "uncertain"),
            (linked(basis=["111-20"]), "metadata"),
        ]:
            self.assertEqual(change(self.old, current), reason)
            self.assertEqual(state(self.last, current), "reopened")
        self.assertEqual(state(self.last, None), "untracked")
        self.assertEqual(state(self.last, dict(self.old, matched=False)), "absent")
        self.assertEqual(state(dict(self.last, matched=False, status="resolved"), self.old), "reopened")

    def test_ambiguous_or_general_reference_requires_check_if_text_changes(self):
        for passage in [SOURCE.replace("статті 2 ", ""), SOURCE.replace("статті 2", "статті 1 і статті 2"),
                        SOURCE + "\nТакож див. положення Господарського кодексу України."]:
            _, old = linked(source=passage)
            _, new = linked(source=passage, target=TARGET + "\nЗміна.")
            self.assertEqual(old["context"]["mode"], "document")
            self.assertEqual(change(old, new), "uncertain")

    def test_only_the_term_under_review_and_its_heading_matter(self):
        def terms(extra, other, heading="Визначення термінів"):
            acts = {1: definition(1, "особа віком до 18 років"),
                    2: law(2, f"Стаття 1. {heading}\n1) інший - {other};\n"
                              f"2) учасник - особа віком до 18 років, {extra};")}
            hit, = text_issues(acts).values()
            return observation(hit.key, acts, hit)

        prev = terms("якщо виконані додаткові умови", "один")
        self.assertEqual(change(prev, terms("якщо виконані додаткові умови", "два")), "unrelated")
        self.assertEqual(change(prev, terms("якщо дотримано інших вимог", "один")), "target")
        self.assertEqual(change(prev, terms("якщо виконані додаткові умови", "один", "Терміни")), "target")

    def test_removed_part_and_repetition_keep_their_own_context(self):
        def internal(appendix, word="виключено"):
            act = law(3, "Стаття 1. Приклад\nДив. частину другу статті 2 цього Закону.\n"
                         "Див. статті статті 5.\nСтаття 2. Ціль\n1. Текст.\n"
                         f"{{Частину другу статті 2 {word}}}\nСтаття 3. Додаток\n{appendix}")
            hits = text_issues({3: act})
            return {h.rule: observation(k, {3: act}, h) for k, h in hits.items()}

        prev, unrelated = internal("А"), internal("Б")
        self.assertEqual(set(prev), {"removed_part", "repeated_word"})
        self.assertTrue(all(change(prev[k], unrelated[k]) == "unrelated" for k in prev))
        new = internal("А", "виключено згідно із Законом")
        self.assertEqual(change(prev["removed_part"], new["removed_part"]), "target")

    def test_index_comparison_uses_key_and_preserves_audit_and_disappearance(self):
        def row(fact, name="F-test"):
            return dict(key=self.key, id=name, source="А", target="Б", article="4", current=fact)
        before = [row(self.old)]
        for new, code in [([row(self.old, "UA-0005")], "same"),
                          ([row(linked(edition="2026-03-01")[1])], "unrelated"),
                          ([row(linked(target=TARGET + "\nЗміна")[1])], "target"),
                          ([row(None)], "unknown"), ([], "gone")]:
            delta = list(changes.compare(before, new))
            self.assertEqual(delta[0]["change"], code)
            self.assertEqual(bool(changes.selected(delta)), code not in ("same", "unrelated"))
            self.assertEqual(changes.selected(delta, True), delta)
        self.assertEqual(next(changes.compare([], before))["change"], "new")

    def test_legacy_record_only_uses_exact_baseline_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "findings/reviews/UA-0024.json"
            path.parent.mkdir(parents=True)
            data = self.old.copy()
            context = data.pop("context")
            journal = decide({"key": self.key}, data, "needs_review", "Test", "Test", "2026-01-02")
            journal = decide(journal, data, "confirmed", "Test", "Test", "2026-01-03", data["target_url"])
            path.write_text(json.dumps(journal))
            acts = {1: example(1, SOURCE), 2: example(2, TARGET.replace("Вступ", "Інше"), True)}
            self.assertEqual(catalogue(root, acts, scan(acts, WATCH))[0]["status"], "reopened")
            (root / "findings/legacy-context.json").write_text(json.dumps({self.old["fingerprint"]: context}))
            r, = catalogue(root, acts, scan(acts, WATCH))
            self.assertEqual((r["status"], r["review_change"]), ("confirmed", "unrelated"))
            self.assertEqual(r["history"], journal["history"])
            self.assertEqual(path.read_text(), json.dumps(journal))
