"""Unit tests for Lease ownership generation calculations."""

import unittest

from lease_manager import calculate_next_generation


class CalculateNextGenerationTests(unittest.TestCase):
    def test_new_lease_starts_at_zero(self):
        self.assertEqual(
            calculate_next_generation(
                current_generation=0,
                current_holder="",
                candidate_holder="worker-a",
                has_previous_owner=False,
            ),
            0,
        )

    def test_different_holder_advances_generation(self):
        self.assertEqual(
            calculate_next_generation(
                current_generation=4,
                current_holder="worker-a",
                candidate_holder="worker-b",
                has_previous_owner=True,
            ),
            5,
        )

    def test_released_lease_advances_generation_for_new_owner(self):
        self.assertEqual(
            calculate_next_generation(
                current_generation=4,
                current_holder="",
                candidate_holder="worker-b",
                has_previous_owner=True,
            ),
            5,
        )

    def test_same_holder_does_not_advance_generation(self):
        self.assertEqual(
            calculate_next_generation(
                current_generation=4,
                current_holder="worker-a",
                candidate_holder="worker-a",
                has_previous_owner=True,
            ),
            4,
        )

    def test_missing_generation_defaults_to_zero(self):
        self.assertEqual(
            calculate_next_generation(
                current_generation=None,
                current_holder="",
                candidate_holder="worker-a",
                has_previous_owner=False,
            ),
            0,
        )


if __name__ == "__main__":
    unittest.main()