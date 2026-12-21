---
id: "0998"
title: Export with false positive GWT substrings
status: ready
owner: dev@example.com
requires_approval_for: []
---

# Export with false positive GWT substrings

Negative fixture for verify_spec.py: the acceptance criterion only contains
GWT words as substrings ("whenever", "strengthen").

## Requirements

- R1: The export writes the usual columns.
  - AC1: Given the CSV source, whenever export runs, strengthen the columns.

## Out of scope

- Excel export.

## Risks

- None.
