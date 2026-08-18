# Phase 5 — context-construction experiment

**Model: `gpt-5.6-luna`. Same 5 instances as Phase 4. Run 2026-08-18.**

| Strategy | Solve rate | Total cost | Cost/resolved instance |
|---|---|---|---|
| **naive** (full-file dump, no exploration tools) | 2/5 (40%) | $0.0237 | $0.0119 |
| **targeted** (grep-snippet dump, no exploration tools) | 1/5 (20%) | $0.0284 | $0.0284 |
| **iterative** (search/read tools, no pre-seeded context — this is exactly Phase 4's agent) | **3/5 (60%)** | $0.1807 | $0.0602 |

Full per-instance data: [`experiment_results.json`](experiment_results.json).
Iterative's numbers are **reused from Phase 4**, not re-run — it's the
identical agent, instances, and model, so re-spending on it would only
add cost with no new information.

## Method

All three strategies use the exact same `PatchLoopAgent`
([`agent/loop.py`](../agent/loop.py)) and model. What differs is how the
codebase content reaches the model:

- **Naive** and **targeted** both find "likely relevant" files the same
  way — by pulling identifier-like tokens out of the problem statement
  (backtick-quoted spans + long identifiers, common English words
  filtered) and grepping the codebase for them
  ([`agent/context_builder.py`](../agent/context_builder.py)) — so the
  comparison isolates *how much of a file* is shown, not *how relevance
  was decided*. Naive dumps the **full content** of the top-2 matching
  files (capped at 6,000 chars/file); targeted dumps only the
  **grep-matched lines ± 5 lines of context** from those same files
  (capped the same way). Both strategies **remove `search_codebase` and
  `read_file`** from the agent's tool set — it only gets `apply_patch` and
  `run_tests` — so it can't fall back on exploring; it has to work from
  what it was given.
- **Iterative** is the unmodified agent from Phases 2–4: no pre-seeded
  context, full four-tool set, explores via `search_codebase`/`read_file`
  before deciding what to read in full.

## Two real bugs found and fixed before this comparison was valid

Both surfaced as live failures during the first attempt, not from code
review — flagging that plainly rather than presenting the final numbers
as if they came out clean the first time.

**1. `build_targeted_context` had no size cap.** The first run produced a
217K-char targeted context for one instance (larger than naive's,
which should be structurally impossible for a "just the matching lines"
strategy) and a live OpenAI `429 Request too large` (257,676 tokens
requested against a 200K TPM limit) for another. Root cause: a candidate
token that happens to be a common word — the extractor only filters
natural-language stopwords, not programming-generic ones — can match
dozens of scattered lines in a large file, and merging those windows ends
up covering most of the file anyway, the opposite of "targeted." Fixed by
capping `build_targeted_context` to the same per-file budget as naive
(6,000 chars) and capping matches considered per token to 50, with tests
in [`tests/test_context_builder.py`](../tests/test_context_builder.py)
reproducing the blowup and asserting the cap holds.

**2. `run_tests` had no output cap at all.** Even after fixing #1, one
instance (`mwaskom__seaborn-3010`, under `targeted`) still hit a live 429
— this time **385,359 tokens requested**, despite the initial context
being small (7,466 chars). The cause was downstream of context
construction entirely: without `search_codebase`/`read_file` to find a
specific test file, the model ran an unscoped test command against
seaborn's full test suite, and the resulting output — sometimes hundreds
of KB — stayed in the conversation on every subsequent turn, compounding.
Fixed by capping `run_tests`'s output to 8,000 chars, biased toward the
**tail** (not the head), since pytest/unittest print their pass/fail
summary and tracebacks at the end — a head-only cap would keep collection
noise and cut off the one thing that answers "did it pass". Test in
[`tests/test_tools.py`](../tests/test_tools.py).

Both bugs disproportionately affected the no-exploration strategies for
the same underlying reason: **without tools to discover file/test paths,
the model has to guess a scope, and an unscoped guess (a whole file's
worth of grep matches; a whole test suite) is a much larger and more
common failure mode than for an agent that can look before it leaps.**
That's itself a real, if modest, finding about what exploration tools
buy you beyond just finding the right file.

## Per-instance comparison

| Instance | naive | targeted | iterative |
|---|---|---|---|
| `pytest-dev__pytest-6116` | ❌ (0 tool calls — gave up) | ❌ (0 tool calls — gave up) | ❌ (wrong fix, see Phase 4) |
| `mwaskom__seaborn-3010` | ✅ | ✅ | ✅ |
| `sympy__sympy-18057` | ✅ | ❌ | ✅ |
| `django__django-14915` | ❌ | ❌ | ✅ |
| `pylint-dev__pylint-7080` | ❌ (0 tool calls, naive) / ❌ (tool-use error, see Phase 4) | ❌ | ❌ (tool-use error, see Phase 4) |

## What actually explains the differences

**`pytest-dev__pytest-6116` fails under all three strategies, for two
different reasons.** Under naive and targeted, the agent gave up
immediately (0 tool calls) — not because the context was too small, but
because it was **irrelevant**. The issue text (*"pytest --collect-only
needs a one char shortcut command... not sure which char yet"*) is almost
entirely prose with no code identifiers in it. Extracting candidate
tokens from it yields mostly generic English words:

```
['find', 'very', 'collect', 'char', 'useful', 'pytest', 'shortcut',
 'command', 'myself', 'needing', 'often', 'argument', 'long', 'type', 'great']
```

— confirmed directly via `extract_candidate_tokens()`. Grepping those
tokens doesn't reliably land on `src/_pytest/main.py`'s option
registration (the actual fix site), so the agent was handed the wrong
files and, with no way to look further, said so honestly rather than
guessing. **Iterative doesn't have this problem** — it ran 5 different
`search_codebase` queries (`collect-only|collect_only`,
`addoption|pytest_addoption`, `collect`, `Parser|option`, and a broader
sweep) until it found the right file. But it then chose the wrong
specific character (`-c`, which collides with an existing pytest option)
instead of the gold patch's `--co` — a *different* failure, documented in
[`eval/phase4/RESULTS.md`](../eval/phase4/RESULTS.md). **Exploration got
it to the right place; it didn't make the final judgment call correct.**

**`django__django-14915` is the one instance only iterative resolved.**
Naive and targeted both applied a patch but got it wrong; iterative,
which could read more of the surrounding code before committing, got it
right. This is the closest thing in this small sample to direct evidence
that exploration-before-writing beats a fixed context dump — one data
point, not a trend, but the shape of the failure (naive/targeted commit
early with less code visibility; iterative reads more first) is exactly
the mechanism the experiment was designed to probe.

**`pylint-dev__pylint-7080` fails everywhere, but not for a context
reason.** Phase 4 traced this to `apply_patch`'s exact-substring hunk
matching being too strict for a non-contiguous multi-hunk fix — a tool
limitation, not a context-strategy difference. Consistent with that,
naive's failure here was 0 tool calls (context genuinely didn't include
the right location for a keyword match), while targeted spent 7 tool
calls actively trying and still hit the same patching wall Phase 4 found.
This instance is arguably not a fair test of context strategy at all
until the underlying tool limitation is addressed.

**Cost shape, not just solve rate, differs a lot.** Iterative costs
roughly 6–8× naive/targeted in total, but that buys it a materially
higher solve rate here (60% vs 40%/20%) — cost-per-resolved-instance is
closer than total cost alone suggests ($0.060 iterative vs $0.012 naive vs
$0.028 targeted), and naive is actually the cheapest per success in this
sample. Targeted, contrary to its design intent, wasn't cheaper than
naive in practice — the snippet format adds per-block header/range
overhead that partially offsets the smaller content, and its lower solve
rate makes its cost-per-success the worst of the three.

## Caveats

- **5 instances per strategy is a small-sample signal, not a capability
  claim** — same caveat as Phase 4, now cubed across three strategies.
  Every per-instance result here could plausibly flip on a different
  random instance selection.
- **Naive/targeted's file-selection heuristic is intentionally simple**
  (regex token extraction + grep + top-2-by-hit-count) — a stronger
  retrieval method (embeddings, an LLM-based relevance pass) would likely
  close some of the gap to iterative, and that gap is itself part of the
  finding: simple keyword retrieval is a real, common baseline, and this
  is how it actually performs against it, not an idealized version of it.
- **`pylint-dev__pylint-7080` is confounded by a tool limitation** — see
  above.
