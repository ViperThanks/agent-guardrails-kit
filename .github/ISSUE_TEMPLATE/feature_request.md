---
name: Feature request
about: Propose a new guardrail, gate, or MCP server capability
title: "feat: "
labels: enhancement
assignees: ""
---

## Problem

<!-- Which failure mode or gap should this close? -->

## Proposed solution

<!-- Describe the behavior, expected inputs/outputs, and affected paths. -->

## Which area does this touch?

- [ ] Policy (`mcp-servers/mcp-tool-policy.json`)
- [ ] MCP servers (`mcp-servers/python/`, `mcp-servers/typescript/`)
- [ ] Gates (`gates/policy-drift/`, `gates/anti-fake-test/`)
- [ ] Examples (`examples/`)
- [ ] Documentation / CI

## Alternatives considered

<!-- Other approaches and why they were rejected. -->

## Constraints check

- [ ] Gates remain Python-stdlib only and work offline (no new runtime dependencies).
- [ ] Proposal does not require Docker images or network access in CI.
- [ ] Proposal does not include secrets, tokens, private IPs, hostnames, or personal paths.
