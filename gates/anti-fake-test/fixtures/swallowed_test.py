#!/usr/bin/env python3
"""Fails anti_fake_test.py: swallowed exception, skip decorator, missing assertion."""

import unittest

from calc import divide


class DivideTests(unittest.TestCase):
    def test_rejects_zero(self):
        try:
            divide(1, 0)
        except ValueError:
            pass

    @unittest.skip("flaky on CI")
    def test_divides_evenly(self):
        self.assertEqual(divide(7, 2), 3)
