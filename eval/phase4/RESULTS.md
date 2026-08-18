# Phase 4 — eval harness at scale (5 instances)

**Model: `gpt-5.6-luna`. Run 2026-08-18. Solve rate: 3/5 (60%). Total real
cost: $0.1807** (882,408 prompt + 3,522 completion tokens, summed across
5 instances, pulled from the OpenAI API's own `usage` field per turn — not
estimated). One instance hit a transient OpenAI rate limit mid-batch on
the first attempt; fixed with retry-with-backoff in
[`agent/loop.py`](../../agent/loop.py) (real reliability fix, not
speculative — see the git history for this phase) and the batch was
re-run clean.

**Categorization method:** heuristic first pass (empty diff → tool-use
error; diff touches none of the gold patch's files → wrong file; hit
`max_turns` → ran out of turns; otherwise → incomplete/incorrect fix),
**then manually reviewed against each unresolved instance's actual trace**
before writing the table below — the heuristic alone mislabeled the
turn-count case (see pytest-6116 below). This is semi-manual, not fully
automated, and that's stated plainly rather than implied otherwise.

## Instance selection

Chosen for small gold patches (300–450 chars) across 5 different repos, so
runs stay fast and cheap: `pytest-dev__pytest-6116`,
`mwaskom__seaborn-3010`, `sympy__sympy-18057`, `django__django-14915`,
`pylint-dev__pylint-7080`.

## Results

| Instance | Result | Tool calls | Cost | Category (manually reviewed) |
|---|---|---|---|---|
| `mwaskom__seaborn-3010` | ✅ resolved | 7 | $0.0038 | — |
| `sympy__sympy-18057` | ✅ resolved | 8 | $0.0320 | — |
| `django__django-14915` | ✅ resolved | 16 | $0.0585 | — |
| `pytest-dev__pytest-6116` | ❌ unresolved | 17 | $0.0343 | incorrect fix (see below) |
| `pylint-dev__pylint-7080` | ❌ unresolved (empty patch) | 13 | $0.0521 | tool-use error: `apply_patch` matching too strict (see below) |

All three resolved instances confirmed via the same official swebench
harness verified in Phase 1 (`swebench.harness.run_evaluation`), not a
self-check. Raw per-instance traces and the harness report:
[`batch_results.json`](batch_results.json),
[`patchloop-gpt-5.6-luna.phase4_batch.json`](patchloop-gpt-5.6-luna.phase4_batch.json).

## Unresolved: `pytest-dev__pytest-6116` — incorrect fix

**Heuristic said "ran out of turns" (17 tool calls ≥ `max_turns`=15).
That's wrong on manual review** — the agent used exactly 15 model turns
(within budget) and its 15th turn was a genuine final text answer, not a
forced cutoff. Correcting the label: this is a **reasoning/fix-quality
failure**.

The issue (*"pytest --collect-only needs a one char shortcut"*) is itself
ambiguous — the reporter explicitly says *"not sure which char yet"*. The
gold patch adds `--co` as a long-option alias. The agent instead added
`-c` as a new short option — which **collides with pytest's existing
`-c`** (used for the config file path). It spent the next several tool
calls discovering and fighting that exact collision (`apply_patch`
correctly rejecting an ambiguous match against 10 identical
`group.addoption(` occurrences, then over-correcting by deleting the
wrong `-c` entirely), and never arrived at `--co` or any other
non-colliding character. Its only two `run_tests` calls both used a
broken invocation (`pytest -q --disable-warnings --maxfail=1`, no target
path — the config-side error even names the omission:
`the following arguments are required: file, file_or_dir`), so it never
actually validated its own fix before giving up. **Two compounding
failures: a plausible-but-wrong specific choice, and a verification step
that couldn't have caught the mistake even if it were run.**

## Unresolved: `pylint-dev__pylint-7080` — tool-use error, not empty patch by choice

The agent's exploration was reasonable: found `_is_ignored_file` and its
call site in `pylint/lint/pylinter.py` and `expand_modules.py`. **All 4
`apply_patch` attempts failed** with `context block not found` — not
because the model picked the wrong location, but because
[`agent/tools.py`](../../agent/tools.py)'s OpenAI-format patch handler
requires each hunk's `-`/` ` lines to match file content as an **exact
contiguous substring**. The model's multi-hunk patches here had
context/indentation that didn't exactly line up with the real file
(this fix spans a non-contiguous, multi-location change across two
files), so every attempt was rejected. The agent then correctly gave up
rather than guessing further, and ran the *existing* test suite (which
passed, since nothing changed) rather than fabricating success.
**Category: tool-use error — exact-match patching is too brittle for
multi-hunk, non-trivial-context fixes.**

## What this suggests for Phase 5+

- **Solve rate 3/5 (60%) is a small-sample signal, not a claim about the
  model's general capability** — 5 instances, one context/prompting
  strategy. Phase 5's whole point is testing whether that number moves
  under different context strategies.
- Both failure modes here are different from Phase 3's failure
  (which was a total format mismatch, now fixed). Neither recurred in
  this batch — the `apply_patch` format fix from Phase 3 held up across
  10 successful applies (7 resolved-path + 3 failed-path). What's left is
  narrower: (a) exact-match hunk matching is too strict for
  non-contiguous multi-hunk edits, (b) no mechanism catches "test command
  that can't possibly have run" before the agent gives up.
- A concrete, scoped improvement worth considering before Phase 5: make
  `run_tests` failures that look like *invocation* errors (missing
  args, `ModuleNotFoundError` on the test runner itself) visibly distinct
  from *test* failures in the tool result, since both `pytest-6116`
  (Phase 4) and the round-2 `django-15061` run (Phase 3) show the agent
  conflating "my test command was wrong" with "the tests still fail" and
  giving up instead of retrying the command.
