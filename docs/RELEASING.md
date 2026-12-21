# Releasing

This repository is distributed as source. The TypeScript package is marked
`"private": true` and the MCP servers run directly from the tagged checkout; the
gates are stdlib-only scripts copied into downstream repositories. There is no
npm/PyPI publish step and no artifact-signing pipeline today.

## Versioning

Releases follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
(`MAJOR.MINOR.PATCH`) and are tagged `vMAJOR.MINOR.PATCH` (for example
`v0.1.0`).

- **MAJOR**: breaking changes to tool names/signatures, policy schema
  semantics, gate CLI flags, or gate exit-code contracts.
- **MINOR**: backwards-compatible tools, gates, policy fields, or gate options.
- **PATCH**: backwards-compatible fixes, documentation, tests, and CI changes.

Tags are annotated, point at the release commit on `main`, and are never moved
or reused once pushed.

## Release checklist

1. Start from a clean `main` with green checks: `verify` (full 13-check
   verification suite) and `ci` (`test` + `privacy-audit`).
2. Update `CHANGELOG.md` (Keep a Changelog format): move `[Unreleased]` entries
   into a new `## [MAJOR.MINOR.PATCH] - YYYY-MM-DD` section and update the
   compare links at the bottom of the file. Do not bump versions without a
   maintainer decision.
3. Re-run the local release checks:

   ```bash
   python3 scripts/verify_all.py
   python3 scripts/privacy-audit.py
   ```

   The optional local hook runs the same verification entrypoint:

   ```bash
   bash ci/pre-push.sh
   ```

4. Create and push the annotated tag (maintainer action; requires approval):

   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z — <short title>"
   git push origin vX.Y.Z
   ```

5. Publish the GitHub Release for the tag. Auto-generated release notes are
   grouped by `.github/release.yml`; paste the matching `CHANGELOG.md` section
   as the release body.

## Packaging and signing

No packaging or signing script exists in this repository; do not introduce
release logic in unrelated pull requests. The scripts relevant to a release are
existing repository assets:

| Script | Role in a release |
|---|---|
| `scripts/verify_all.py` | Single-command gate proving syntax, unit tests, stdio roundtrips, policy drift, rules budget, spec readiness, anti-fake-test, and mutation smoke all pass before tagging. |
| `scripts/privacy-audit.py` | Zero-dependency secret / private-IP / hostname / personal-path scan; must exit 0 before tagging. |
| `ci/pre-push.sh` | Local pre-push hook delegating to `scripts/verify_all.py`; optional but mirrors the required CI gate. |
| `gates/anti-fake-test/mutation_smoke.sh` | Mutation check (also invoked by `scripts/verify_all.py`) proving tests fail on an injected defect. |

The Python server installs from `mcp-servers/python/requirements.txt`; the
TypeScript server installs with `npm ci` from
`mcp-servers/typescript/package-lock.json`. Release artifacts are therefore the
tagged source tree plus the GitHub Release notes and `CHANGELOG.md` entry. If
binary artifacts, npm publishing, or signed distributions are added later, add
a dedicated workflow under `.github/workflows/` and document its signing inputs
and secret-handling rules here first; never commit keys, tokens, or personal
paths.
