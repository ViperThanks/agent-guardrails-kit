## Summary

<!-- What does this pull request change and why? Link related issues. -->

## Changes

- 
- 

## Verification

- [ ] `python3 scripts/verify_all.py` — all 13 checks pass
- [ ] `python3 scripts/privacy-audit.py` — exits 0 with no findings
- [ ] Python tests (if touched): `python3 -m unittest discover -s mcp-servers/python/tests -v`
- [ ] TypeScript checks (if touched): `cd mcp-servers/typescript && npm run typecheck && npm test`

## Checklist

- [ ] Policy JSON (`mcp-servers/mcp-tool-policy.json`) and both server sources stay in sync.
- [ ] Behavior changes have real tests (including negative/adversarial fixtures); no skipped, tautological, or mock-only tests.
- [ ] `CHANGELOG.md` updated under `[Unreleased]` for user-visible changes; no version bump without maintainer approval.
- [ ] No secrets, tokens, private/internal IPs, machine hostnames, or personal home-directory paths.
- [ ] Red-line directories respected: `examples/` templates are not edited for internal refactors; `mcp-servers/` logic is not changed without security-focused review.
- [ ] No new runtime dependencies for `gates/`; no Docker-based CI or large images.
