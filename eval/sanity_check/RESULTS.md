# Phase 1 — Harness sanity check

**Verified 2026-08-18.** Before writing any agent code, this confirms the
evaluation harness itself is trustworthy: that FAIL_TO_PASS tests really
fail on the unmodified base commit, and that applying the instance's own
gold reference patch makes them pass without breaking PASS_TO_PASS tests.
Uses the official `swebench` PyPI package (v5.0.1,
`swebench.harness.run_evaluation`) against the official
`swebench/sweb.eval.x86_64.*` Docker images from Docker Hub — not a
hand-rolled harness.

**Environment note:** this machine is Apple Silicon (arm64); the official
images are x86_64-only. `docker pull --platform linux/amd64 <image>`
pulls them locally first (Docker Desktop runs them under emulation), which
lets `swebench`'s `client.images.get()` find the image in the local cache
before its own `images.pull()` call (which doesn't pass a `platform` and
would otherwise fail with "no matching manifest for linux/arm64").

## Instances checked

| Instance | Repo | FAIL_TO_PASS | PASS_TO_PASS |
|---|---|---|---|
| `pytest-dev__pytest-6116` | pytest-dev/pytest | 2 | 69 |
| `django__django-15061` | django/django | 3 | 14 |
| `mwaskom__seaborn-3010` | mwaskom/seaborn | 1 | 2 |

## Results

**1. Baseline (no code patch, only the instance's `test_patch` applied,
exactly as the harness does for scoring) — FAIL_TO_PASS tests must fail:**

- `pytest-dev__pytest-6116`: both FAIL_TO_PASS tests failed
  (`test_pytest_fs_collect_hooks_are_seen`,
  `test_pytest_collect_file_from_sister_dir`) with
  `pytest: error: unrecognized arguments: --co` — exactly the missing
  `--co`/`--collect-only` alias the gold patch adds. Ran directly inside
  the container via `docker run` with the instance's own `eval_script`.
- `django__django-15061`: `FAILED (failures=3, skipped=99)` — all 3
  FAIL_TO_PASS tests failed on the `<label for=...>` vs `<label>` HTML
  diff the gold patch fixes. Saved in
  [`django_baseline_test_output.txt`](django_baseline_test_output.txt).
- `mwaskom__seaborn-3010`: `1 failed, 2 passed` —
  `test_missing_data` FAILED, the two PASS_TO_PASS tests
  (`test_no_grouper`, `test_one_grouper`) PASSED. Saved in
  [`seaborn_baseline_test_output.txt`](seaborn_baseline_test_output.txt).

**2. Gold patch (via `swebench.harness.run_evaluation -p gold`, the
official harness's own gold-prediction mode) — FAIL_TO_PASS and
PASS_TO_PASS must both pass:**

- All 3/3 instances: `resolved_ids` includes all three,
  `unresolved_ids` is empty. Raw reports:
  [`gold.sanity_gold.json`](gold.sanity_gold.json) (pytest),
  [`gold.sanity_gold_2.json`](gold.sanity_gold_2.json) (django + seaborn).

## Conclusion

The harness's pass/fail signal is trustworthy on this setup: real bugs
produce real, expected FAIL_TO_PASS failures, and the real fix resolves
them without touching PASS_TO_PASS. Phase 2 (agent tool loop) can build
on top of this.

**Cost:** $0 — no LLM calls in this phase. Docker image pulls only
(~13GB total across the 3 instance images).
