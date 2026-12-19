---
layer: module
applies_to: "src/web/**"
load: on-match
title: Security rules
---

# Security rules

Load when touching request handlers or external boundaries under `src/web/**`.

## Rules

- Validate every request field with a strict schema before reading it. Why:
  runtime HTTP boundaries cannot be verified by static types alone.
- Log opaque correlation IDs rather than raw payloads or tokens. Why: logs
  persist into observability pipelines and agent transcripts.
- Load credentials exclusively from environment variables, never committed
  files. Why: repo secrets leak immediately into git history and tool logs.
- Enforce default-deny authorization on every state-mutating route or tool.
  Why: forgotten allow checks turn into silent privilege escalation.

## Commands

- Policy check: `python3 gates/policy-drift/policy_check.py --policy mcp-servers/mcp-tool-policy.json mcp-servers/python/server.py mcp-servers/typescript/server.ts`
- Secret scan: `git diff --cached | grep -E "(sk-|AKIA|ghp_)"`

## Stop conditions

- A task modifies authentication, session tokens, or authorization policy.
- A change introduces a new secret environment variable or write tool.
