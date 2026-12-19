#!/usr/bin/env python3
"""Unit tests for calc.py."""

import unittest

from calc import add, divide


class AddTests(unittest.TestCase):
    def test_adds_two_numbers(self):
        self.assertEqual(add(2, 3), 5)

    def test_handles_negative_numbers(self):
        self.assertEqual(add(-4, 1), -3)


class DivideTests(unittest.TestCase):
    def test_divides_evenly(self):
        self.assertEqual(divide(7, 2), 3)

    def test_rejects_zero_divisor(self):
        with self.assertRaises(ValueError):
            divide(1, 0)


if __name__ == "__main__":
    unittest.main()
