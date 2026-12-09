from __future__ import annotations

import unittest

from helpers import ROOT  # noqa: F401  确保 heartmuse 在 sys.path
from heartmuse.core.hand_io import matrix_is_invalid


def matrix(value):
    return [[[value] * 6 for _ in range(12)] for _ in range(5)]


class MatrixValidityTest(unittest.TestCase):
    def test_all_minus_one_is_invalid(self):
        self.assertTrue(matrix_is_invalid(matrix(-1)))

    def test_idle_zeros_are_valid(self):
        self.assertFalse(matrix_is_invalid(matrix(0)))

    def test_pressed_values_are_valid(self):
        m = matrix(0)
        m[1][5][2] = 200
        self.assertFalse(matrix_is_invalid(m))


if __name__ == "__main__":
    unittest.main()
