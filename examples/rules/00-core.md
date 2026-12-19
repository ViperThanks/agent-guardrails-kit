---
layer: global
applies_to: always
load: always
title: Core engineering rules
---

# Core engineering rules

Loaded for every session. Keep this file under 300 words; move language- or
directory-specific rules into `on-match` module files.

## Rules

- Work only from a spec whose status is `ready`. Why: draft specs encode
  unreviewed assumptions that turn into rework.
- Run `python3 scripts/verify_all.py` before reporting completion. Why: a green
  claim without deterministic gate output is unverified.
- Edit the smallest set of files that satisfies the spec. Why: unrelated diffs
  obscure code review and introduce cross-task regressions.
- Never weaken or skip a test to make CI pass; fix the implementation or stop
  and escalate. Why: a weakened test hides the defect it was written to catch.
- Keep context files within budget. Why: bloated root instructions crowd out
  task code and silently degrade instruction adherence.

## Commands

- All gates: `python3 scripts/verify_all.py`
- Verify spec: `python3 gates/policy-drift/verify_spec.py <spec.md>`

## Stop conditions

- The active spec is still `draft` or missing Given/When/Then criteria.
- The same verification gate fails twice in a row for the same root cause.
- Implementing the change requires modifying files outside the scoped paths.
