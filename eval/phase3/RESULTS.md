# Phase 3 — one real task end to end

**Instance: `django__django-15061`. Model: `gpt-5.6-luna`** (OpenAI, per
user direction — key in `.env` as `OPENAI_API_KEY`). Two live runs
(round 1 exposed a bug in `apply_patch`, which was fixed offline before
round 2). **Combined cost across both real API runs: $0.0700**
(round 1: $0.0266 — 128,273 prompt + 755 completion tokens; round 2:
$0.0434 — 214,294 prompt + 452 completion tokens). Rate confirmed live
from `developers.openai.com/api/docs/models/gpt-5.6-luna`, cross-checked
against OpenRouter's listing — $0.20/1M input, $1.20/1M output, not
estimated.

## Result: did not resolve, in either round

**Round 1: tool-use error, patch never applied.** **Round 2 (after the
`apply_patch` fix below): patch applied, but it's the wrong fix** — 3/3
FAIL_TO_PASS tests still fail. Reporting both honestly rather than
stopping at the first "looks better now" result.

## Round 1 — patch-format error

The agent's exploration was **correct**. In 8 tool calls
(`search_codebase` × 5, `read_file` × 3) it found `MultiWidget` in
`django/forms/widgets.py:793`, found `id_for_label` defined at multiple
places in the file, and correctly narrowed to the right one (~line 851,
inside `MultiWidget`), concluding: *"The required change is to remove
`MultiWidget.id_for_label()` from `django/forms/widgets.py`; this will
make it inherit `Widget.id_for_label()`, returning the original field ID
without appending `_0`."*

**Then it failed 5 straight times to apply a valid patch.** Every
`apply_patch` call was rejected by `git apply` with `unrecognized input`
or `corrupt patch`. The model kept emitting patches in **OpenAI's own
`apply_patch` pseudo-diff format** —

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
description asked for and `git apply` actually parses. This is the exact
convention used by OpenAI's own Codex/`apply_patch` CLI tool, not
malformed output — the model defaulted to its trained convention
regardless of what the tool schema said, and never self-corrected across
5 retries. **Failure category: tool-use / patch-format error** — the
agent's diagnosis was right, but it never got the chance to be graded on
the fix, because it couldn't produce output in the shape its own tool
required.

## Fix applied (offline, $0 cost)

Added a parser for OpenAI's `*** Begin Patch` format directly to
[`agent/tools.py`](../../agent/tools.py)'s `apply_patch` — it now accepts
either a real unified diff (via `git apply`) or this pseudo-format
(matched as a contiguous text block per hunk and replaced, since the
format carries no line numbers), rather than trying to force the model
away from its trained convention. 5 new offline tests added, including
the exact hunk shape from round 1
([`tests/test_tools.py`](../../tests/test_tools.py)), all passing,
$0 cost. 15/15 tests passing after the change.

## Round 2 — patch applied, but it's the wrong fix

With the fix in place, the agent applied a patch — 11 tool calls, 9 model
turns, 17s. The diff:

```diff
diff --git a/django/forms/widgets.py b/django/forms/widgets.py
index 00c19e2c55..7307f3b15b 100755
--- a/django/forms/widgets.py
+++ b/django/forms/widgets.py
@@ -848,11 +848,6 @@ class MultiWidget(Widget):
         context['widget']['subwidgets'] = subwidgets
         return context
 
-    def id_for_label(self, id_):
-        if id_:
-            id_ += '_0'
-        return id_
-
     def value_from_datadict(self, data, files, name):
```

This is exactly the location the gold patch touches. But the **gold
patch** doesn't delete the method — it changes its body:

```diff
     def id_for_label(self, id_):
-        if id_:
-            id_ += '_0'
-        return id_
+        return ''
```

**The difference matters.** Deleting the override makes `MultiWidget`
inherit `Widget.id_for_label()`, which returns `id_` unchanged — so a
`for="id_field1"` attribute is still rendered on the `<label>`, just
without the `_0` suffix. The test expects **no `for` attribute at all**
(`<label>Field1:</label>`). Confirmed directly in the post-patch test
output:

```
AssertionError: <tr>
<th>
<label for="id_field1">
Field1:
</label>
...
```

vs. the test's expected `<label>Field1:</label>` — still failing, all
3/3 FAIL_TO_PASS tests, same as round 1's baseline (just a different HTML
diff now). Confirmed via the official swebench harness — same one
verified in Phase 1 — not a self-check: `resolved: False`.

**Why this happened:** the agent followed the issue reporter's own
literal wording — *"I think it is better to remove completely
id_for_label method from MultiWidget Class"* — without tracing how
Django's label-rendering code actually consumes `id_for_label`'s return
value downstream (an empty string is falsy and suppresses the `for`
attribute; deleting the method and inheriting a non-empty ID does not).
The agent never read that downstream code — its exploration stopped once
it found a plausible-looking fix that matched the issue's own suggestion.

## Failure category

**Round 1: tool-use / patch-format error.** **Round 2: incomplete
reasoning** — correct fix location, followed the issue's own (not fully
correct) suggested approach instead of verifying the fix's actual
behavior against the failing tests' precise expectations.

## What this suggests for Phase 4+

- The `apply_patch` format fix is real and load-bearing — worth keeping
  regardless of what Phase 4 shows, since it removes an entire failure
  category the model would otherwise hit repeatedly.
- "Followed the issue's own suggestion literally, didn't verify against
  test expectations" is a plausible recurring failure mode worth watching
  for at scale — the fix here was one `run_tests` call away from being
  caught. In round 2 the agent's only `run_tests` call after applying the
  patch ran `forms_tests.widget_tests.test_multiwidget
  forms_tests.tests.test_forms` — neither is where the actual FAIL_TO_PASS
  tests live (`forms_tests.field_tests.test_multivaluefield` and
  `forms_tests.field_tests.test_splitdatetimefield`) — and one of those
  two modules doesn't exist, so the run errored on a bad module path. The
  agent read that error as "an environment import issue" and gave up on
  verification rather than re-checking which test module the issue
  actually referenced. It never once ran the specific tests it was trying
  to fix.
