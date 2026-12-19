---
layer: module
applies_to: "src/**/*.test.ts"
load: on-match
title: Testing rules
---

# Testing rules

Load when adding or updating automated tests.

## Rules

- Assert an observable outcome in every test case: return value, thrown error,
  or state transition. Why: a test without an assertion only checks that code
  did not crash.
- Exercise failure and boundary paths before happy paths. Why: edge cases and
  denial paths are where silent regressions hide.
- Name each test after the behavior it guarantees, not the method name. Why:
  behavioral names double as a reviewable specification.
- Never assert directly on a mock's configured return value. Why: testing the
  mock verifies test wiring rather than production logic.

## Commands

- Test suite: `npm test`
- Fake-test gate: `python3 gates/anti-fake-test/anti_fake_test.py src/`

## Stop conditions

- Passing the suite would require weakening an assertion or adding `.skip`.
- A unit test requires live external network access or arbitrary sleeps.
