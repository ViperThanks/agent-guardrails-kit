---
id: "0000"
title: "[Verb] [object] [qualifier]"
status: draft
owner: "dev@example.com"
requires_approval_for: "[migrations, deps, ci]"
---

# [Title]

## Context

[Two or three concise sentences: who needs this change, what happens today,
and what behavior changes. Avoid implementation details here.]

## Requirements

- R1: [Single testable behavioral requirement.]
  - AC1: Given [initial state], When [action], Then [observable result with a
    concrete status code, value, or bound].
  - AC2: Given [failure or edge case], When [action], Then [expected denial or
    fallback].
- R2: [Next requirement.]

## Out of scope

- [Adjacent feature explicitly deferred to a follow-up ticket.]
- [Unmeasured optimization outside the acceptance criteria above.]

## Risks

- [Failure mode if implemented incorrectly, and the guardrail bounding blast
  radius.]

## Rollout

[Feature flag, permission scope, and rollback procedure.]

## Checklist before setting status: ready

- [ ] Every requirement has at least one Given/When/Then acceptance criterion
- [ ] Zero TBD, TODO, or vague placeholders remain
- [ ] Every acceptance criterion names a concrete value, bound, or status code
- [ ] Out of scope lists at least one adjacent tempting change
- [ ] `verify_spec.py` exits 0
