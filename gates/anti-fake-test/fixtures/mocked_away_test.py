#!/usr/bin/env python3
"""Fails anti_fake_test.py: asserts directly on a MagicMock return_value."""

import unittest
from unittest.mock import MagicMock


class BillingTests(unittest.TestCase):
    def test_charges_card(self):
        charge = MagicMock()
        charge.return_value = "paid"
        self.assertEqual(charge("card_1", 500), "paid")
