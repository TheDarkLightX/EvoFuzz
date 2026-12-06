import unittest

from benchmarks.finite_conformance import Model, check_projection, classes, models, quotient, suite


class FiniteConformanceTests(unittest.TestCase):
    def test_projection_matches_the_fixture_and_preserves_later_displays(self):
        for name, raw in models().items():
            with self.subTest(fixture=name):
                mapping, projected = quotient(raw)
                check_projection(name, raw, mapping, projected)
                self.assertEqual(len(projected.display) * 4, len(raw.display))

        raw = models()["layout"]
        mapping = classes(raw.display)
        representatives = [mapping.index(block) for block in range(len(set(mapping)))]
        screen_only = Model(
            raw.controls,
            tuple(raw.display[state] for state in representatives),
            tuple(tuple(mapping[target] for target in raw.successors[state])
                  for state in representatives),
        )
        with self.assertRaisesRegex(ValueError, "changes the display or a successor"):
            check_projection("layout", raw, mapping, screen_only)

    def test_suite_covers_each_model_with_fresh_resets_and_bounded_cases(self):
        for name, raw in models().items():
            with self.subTest(fixture=name):
                _, projected = quotient(raw)
                max_actions = len(projected.display)
                cases = suite(projected, max_actions, len(projected.display) * len(raw.controls))
                rows = set()
                for case in cases:
                    self.assertLessEqual(len(case), max_actions)
                    state = 0
                    for control in case:
                        action = projected.controls.index(control)
                        rows.add((state, action))
                        state = projected.successors[state][action]
                self.assertEqual(len(rows), len(projected.display) * len(raw.controls))

    def test_suite_stops_at_a_small_budget(self):
        _, projected = quotient(models()["palette"])
        cases = suite(projected, max_actions=2, budget=1)
        self.assertEqual(len(cases), 1)
        self.assertEqual(len(cases[0]), 2)


if __name__ == "__main__":
    unittest.main()
