# Phase 3 — one real task end to end

**Run 2026-08-18. Instance: `django__django-15061`. Model: `gpt-5.6-luna`
(OpenAI, per user direction — key in `.env` as `OPENAI_API_KEY`). Cost:
$0.0266 (128,273 prompt + 755 completion tokens; rate confirmed live from
`developers.openai.com/api/docs/models/gpt-5.6-luna`, cross-checked against
OpenRouter's listing — $0.20/1M input, $1.20/1M output).**

## Result: did not resolve

**The agent did not fix the issue.** No diff was ever successfully applied,
so there was nothing to score against FAIL_TO_PASS/PASS_TO_PASS.

This is a real, unforced failure — reporting it as such per the project's
own non-negotiables, not spinning it.

## What actually happened

The agent's exploration was **correct**. In 8 tool calls
(`search_codebase` × 5, `read_file` × 3) it:
1. Found `MultiWidget` in `django/forms/widgets.py:793`
2. Found `id_for_label` defined at `django/forms/widgets.py` (multiple
   classes; correctly narrowed to the one at ~line 851, inside `MultiWidget`)
3. Read the file and correctly concluded: *"The required change is to
   remove `MultiWidget.id_for_label()` from `django/forms/widgets.py`; this
   will make it inherit `Widget.id_for_label()`, returning the original
   field ID without appending `_0`."*

That diagnosis is **exactly right** — it matches the actual issue and the
gold patch's intent.

**Then it failed 5 straight times to apply a valid patch.** Every
`apply_patch` call was rejected by `git apply` with `unrecognized input` or
`corrupt patch`. Looking at the raw tool-call arguments
([`trace_phase3_django_django_15061.json`](trace_phase3_django_django_15061.json)),
the model kept emitting patches in **OpenAI's own `apply_patch` pseudo-diff
format** —

```
*** Begin Patch
*** Update File: django/forms/widgets.py
@@
-    def id_for_label(self, id_):
...
*** End Patch
```

— instead of the real unified-diff format (`--- a/... / +++ b/... / @@
-N,M +N,M @@` with space-prefixed context lines) that `apply_patch`'s tool
description asked for and that `git apply` actually parses. This isn't a
git-syntax typo — it's a specific, recognizable format (`*** Begin Patch`)
that's the exact convention used by OpenAI's own Codex/`apply_patch` CLI
tool. The model appears to default to that convention regardless of what
the tool schema says, and never self-corrected across 5 retries. On the
5th attempt it gave up, wrote a final text summary of the *correct*
diagnosis, and (oddly) made one closing `run_tests` call with `test_command:
"true"` — a no-op, not an actual check.

## Failure category

**Tool-use / patch-format error** — not a reasoning failure. The agent
never got the chance to be graded on the fix itself, because it couldn't
produce output in the shape its own tool required.

## What this suggests for Phase 4+

This is a single data point, not a trend — but it's a plausible systemic
issue worth fixing before spending real money on a batch run: if
`apply_patch` only accepts strict unified diffs, and the model's trained
default is OpenAI's own pseudo-diff format, every instance could hit the
same wall regardless of whether the model's diagnosis is correct. Two
honest options, not yet decided:

1. Sharpen `apply_patch`'s tool description with a concrete example (may
   or may not override the model's trained default).
2. Make `apply_patch` accept *both* formats — parse the `*** Begin Patch`
   convention directly in addition to real unified diffs, since it's a
   real, documented OpenAI format, not malformed output.

Not implemented yet — flagging for a decision before Phase 4.
