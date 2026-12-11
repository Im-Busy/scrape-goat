name: Pull request
about: Use this template for all PRs against scrape-goat.
title: ""
---

## Summary

<!-- 1–3 sentences on what this PR does and why. -->

## Linked issues

<!-- e.g. Fixes #42, Closes #18, Refs #7 -->

## Type

- [ ] Bug fix (non-breaking)
- [ ] Feature (non-breaking, additive only)
- [ ] Breaking change (please call out below)
- [ ] Documentation only
- [ ] Refactor (no behaviour change)
- [ ] Build / CI / tooling

## What changed

<!-- Bullet list of the substantive changes, by file or module. -->

## Quality gate evidence

<!-- Paste the tail of the `uv run quality-gate/scripts/run-eval.py` run
     you performed locally, including the per-gate PASS lines. -->

- [ ] All 5 gates pass locally
- [ ] `uv run pytest` passes locally

## Breaking change details

<!-- Leave blank for non-breaking PRs. Otherwise describe the impact,
     migration path, and bumped-version recommendation. -->

## Checklist

- [ ] I read `CONTRIBUTING.md`
- [ ] My commits follow Conventional Commits with `Signed-off-by`
- [ ] New public functions have tests
- [ ] `CHANGELOG.md` updated (under `[Unreleased]`)
- [ ] No new dependency without a license-confirmed entry in
  `pyproject.toml`
