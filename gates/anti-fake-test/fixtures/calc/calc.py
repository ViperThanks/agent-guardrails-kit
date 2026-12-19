#!/usr/bin/env python3
"""Tiny module used by mutation_smoke.sh to verify tests can fail."""


def add(a: int, b: int) -> int:
    return a + b


def divide(a: int, b: int) -> int:
    if b == 0:
        raise ValueError("division by zero")
    return a // b
