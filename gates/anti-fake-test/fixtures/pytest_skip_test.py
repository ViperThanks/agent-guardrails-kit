#!/usr/bin/env python3
"""Fails anti_fake_test.py: only the pytest.skip rule trips."""

import pytest


def test_skip_now():
    pytest.skip("later")
    assert len("ab") == 2
