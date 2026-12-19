#!/usr/bin/env python3
"""Passes anti_fake_test.py: every test asserts an observable outcome."""

import unittest

from calc import add, divide


class AddTests(unittest.TestCase):
    def test_adds_two_numbers(self):
        self.assertEqual(add(2, 3), 5)

    def test_handles_negative_numbers(self):
        self.assertEqual(add(-4, 1), -3)


class DivideTests(unittest.TestCase):
    def test_rejects_zero_divisor(self):
        with self.assertRaises(ValueError):
            divide(1, 0)
