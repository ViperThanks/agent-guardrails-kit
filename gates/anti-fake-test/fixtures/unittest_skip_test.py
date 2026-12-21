#!/usr/bin/env python3
"""负例：只应触发 anti_fake_test.py 的 unittest.skip 装饰器规则。"""

import unittest


class SkipTests(unittest.TestCase):
    @unittest.skip("flaky")
    def test_skip_me(self):
        self.assertEqual(len("ab"), 2)
