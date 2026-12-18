import unittest

from estrategia import analyze_transitions


class StrategyTests(unittest.TestCase):
    def test_single_candidate_requires_three_occurrences(self):
        signal = analyze_transitions([2, 4, 2, 4, 2, 4, 2])
        self.assertIsNotNone(signal)
        self.assertEqual(signal.origin, 2)
        self.assertEqual(signal.candidates, (4,))
        self.assertEqual(signal.color, "AZUL")
        self.assertEqual(signal.confidence, 100)

    def test_same_color_tie_returns_only_one_number(self):
        signal = analyze_transitions([1, 3, 1, 5, 1, 3, 1, 5, 1])
        self.assertIsNotNone(signal)
        self.assertEqual(len(signal.candidates), 1)
        self.assertEqual(signal.candidates, (5,))
        self.assertEqual(signal.color, "VERMELHO")
        self.assertEqual(signal.confidence, 50)

    def test_different_color_tie_is_rejected(self):
        signal = analyze_transitions([1, 2, 1, 3, 1, 2, 1, 3, 1])
        self.assertIsNone(signal)

    def test_single_candidate_below_confidence_is_rejected(self):
        signal = analyze_transitions([2, 6, 2, 6, 2, 6, 2, 4, 2, 4, 2])
        self.assertIsNone(signal)

    def test_single_candidate_below_three_occurrences_is_rejected(self):
        self.assertIsNone(analyze_transitions([2, 4, 2, 4, 2]))

    def test_continuity_is_trimmed_before_filtering_by_origin(self):
        # The transition 2->4 occurs in separated positions in the original
        # sequence, so other transitions must prevent them being treated as
        # one uninterrupted run.
        signal = analyze_transitions(
            [2, 4, 2, 6, 2, 4, 2, 4, 2, 4, 2],
            minimum_occurrences=3,
            minimum_confidence=65,
        )
        self.assertIsNotNone(signal)
        self.assertEqual(signal.candidates, (4,))

    def test_requires_enough_history(self):
        self.assertIsNone(analyze_transitions([1]))


if __name__ == "__main__":
    unittest.main()
