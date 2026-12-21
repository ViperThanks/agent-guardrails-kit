#!/usr/bin/env python3
"""Fails anti_fake_test.py: only the unittest.skip decorator rule trips."""

import unittest


class SkipTests(unittest.TestCase):
    @unittest.skip("flaky")
    def test_skip_me(self):
        self.assertEqual(len("ab"), 2)
