#!/usr/bin/env python3
"""负例：只应触发 anti_fake_test.py 的 pytest.skip 规则。"""

import pytest


def test_skip_now():
    pytest.skip("later")
    assert len("ab") == 2
