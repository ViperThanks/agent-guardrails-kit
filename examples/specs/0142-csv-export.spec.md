---
id: "0142"
title: Export invoices as CSV
status: ready
owner: dev@example.com
requires_approval_for: []
---

# Export invoices as CSV

## Context

Finance reconciles monthly invoices in a spreadsheet. Today they copy rows
manually from the web table. This endpoint exports the same columns directly
as RFC 4180 CSV.

## Requirements

- R1: `GET /exports/invoices.csv` returns every invoice visible to the caller,
  ordered newest first.
  - AC1: Given 3 invoices exist, When the endpoint is called, Then the response
    has content type `text/csv`, status 200, 1 header line, and 3 data rows in
    newest-first order.
  - AC2: Given no invoices exist, When the endpoint is called, Then the
    response returns the header line only with status 200.
- R2: Columns are `id,issued_at,due_at,total_cents,currency,status` and fields
  containing commas or quotes are RFC 4180 escaped.
  - AC1: Given an invoice with status `paid, partial`, When exported, Then the
    field is serialized as `"paid, partial"`.
- R3: Callers lacking the `finance:read` scope are denied.
  - AC1: Given a caller without `finance:read`, When the endpoint is called,
    Then the response status is 403 and no CSV body is returned.

## Out of scope

- XLSX and PDF export formats (tracked in tickets 0143 and 0144).
- Streaming exports larger than 100,000 rows.
- Any database schema modification.

## Risks

- Large exports can hold database read transactions open; enforce a hard cap
  of 100,000 rows and return HTTP 413 if exceeded.
- Quoting regressions only trigger on embedded commas or quotes; tests must
  cover both characters explicitly.

## Rollout

Protected by the existing `finance:read` permission scope. Revert by removing
the route registration.
