"""Context builders for the naive and targeted strategies in Phase 5's
context-construction experiment (experiments/).

Both strategies find "likely relevant" files the same way -- by grepping
the codebase for identifier-like tokens pulled out of the problem
statement -- so the comparison isolates one variable (how much of a file
is handed to the model) rather than conflating it with how relevance was
decided. The third strategy ("iterative") is just the existing
PatchLoopAgent with its normal read_file/search_codebase tools -- no
separate builder needed, since "explore via tools" is what it already does.
"""
from __future__ import annotations

import re
from collections import Counter

from .executor import Executor
from .tools import WORKDIR

_STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "not",
    "are", "was", "were", "will", "would", "should", "could", "when",
    "what", "which", "there", "their", "then", "than", "some", "into",
    "your", "you", "but", "can", "has", "had", "does", "did", "his",
    "her", "its", "our", "who", "how", "why", "yet", "also", "such",
    "issue", "example", "description", "traceback", "error", "problem",
    "here", "still", "just", "only", "even", "like", "make", "made",
    "need", "needs", "want", "wanted", "think", "thought", "note",
}

# Backtick-quoted spans (`Foo.bar`), and standalone identifier-looking
# tokens of at least 4 chars.
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_IDENTIFIER_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")


def extract_candidate_tokens(problem_statement: str, max_tokens: int = 15) -> list[str]:
    """Pull plausible code identifiers out of a natural-language issue,
    ranked by how often they appear, without looking at the fix itself.
    """
    tokens: list[str] = []
    for span in _BACKTICK_RE.findall(problem_statement):
        # a backtick span like `Foo.bar()` -- split on non-identifier chars
        tokens.extend(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", span))
    tokens.extend(_IDENTIFIER_RE.findall(problem_statement))

    counts = Counter(t for t in tokens if t.lower() not in _STOPWORDS)
    return [tok for tok, _ in counts.most_common(max_tokens)]


def find_candidate_files(
    executor: Executor,
    problem_statement: str,
    workdir: str = WORKDIR,
    top_k: int = 2,
) -> dict[str, list[tuple[int, str]]]:
    """Grep the codebase for candidate tokens; return the top_k files by
    total hit count, each mapped to its (line_number, line_text) matches.
    """
    tokens = extract_candidate_tokens(problem_statement)
    hits_by_file: dict[str, list[tuple[int, str]]] = {}
    score_by_file: Counter[str] = Counter()

    for token in tokens:
        result = executor.run(
            ["grep", "-rn", "--include=*.py", "-e", token, "."],
            cwd=workdir,
        )
        if result.exit_code not in (0, 1):
            continue
        # A token that happens to be a generic word (only natural-language
        # stopwords are filtered, not code-common ones) can match hundreds
        # of scattered lines in a large file -- cap per-token matches so
        # one such token can't dominate the file ranking or the snippet
        # range list before the size cap downstream even applies.
        for line in result.output.splitlines()[:50]:
            # "./path/to/file.py:123:    the matching line"
            parts = line.split(":", 2)
            if len(parts) != 3:
                continue
            path, lineno_str, text = parts
            path = path[2:] if path.startswith("./") else path
            if "/test" in path or path.startswith("test"):
                continue  # bias toward source, not test files
            try:
                lineno = int(lineno_str)
            except ValueError:
                continue
            score_by_file[path] += 1
            hits_by_file.setdefault(path, []).append((lineno, text))

    top_files = [path for path, _ in score_by_file.most_common(top_k)]
    return {path: hits_by_file[path] for path in top_files}


def build_naive_context(executor: Executor, problem_statement: str, workdir: str = WORKDIR, max_chars_per_file: int = 6000) -> str:
    """Strategy A: dump full contents of the likely-relevant files."""
    candidates = find_candidate_files(executor, problem_statement, workdir)
    if not candidates:
        return ""
    blocks = []
    for path in candidates:
        content = executor.run(["cat", path], cwd=workdir).output
        truncated = content[:max_chars_per_file]
        suffix = "\n... (truncated)" if len(content) > max_chars_per_file else ""
        blocks.append(f"=== {path} (full file) ===\n{truncated}{suffix}")
    return "\n\n".join(blocks)


def build_targeted_context(executor: Executor, problem_statement: str, workdir: str = WORKDIR, context_lines: int = 5, max_chars_per_file: int = 6000) -> str:
    """Strategy B: dump only grep-matched snippets (+/- context_lines),
    not full files.

    Capped at the same max_chars_per_file as build_naive_context, for the
    same reason naive is capped: without a bound, a candidate token that
    happens to be a common word (the token extraction has no code-specific
    stoplist, only a natural-language one) can match dozens of scattered
    lines in a large file, and the merged snippet windows end up covering
    most of the file anyway -- the opposite of what "targeted" is supposed
    to mean, and observed for real in Phase 5's first run (one instance's
    targeted context reached 193K+ chars, larger than naive's, and another
    hit a live 429 "request too large" from the model provider). Capping
    both strategies to the same per-file budget keeps the comparison about
    *shape* (snippets vs. full sequential file) rather than accidentally
    also varying *size*.
    """
    candidates = find_candidate_files(executor, problem_statement, workdir)
    if not candidates:
        return ""
    blocks = []
    for path, hits in candidates.items():
        content_lines = executor.run(["cat", path], cwd=workdir).output.splitlines()
        ranges: list[tuple[int, int]] = []
        for lineno, _ in hits:
            start = max(1, lineno - context_lines)
            end = min(len(content_lines), lineno + context_lines)
            ranges.append((start, end))
        merged = _merge_ranges(ranges)
        snippet_parts = []
        total_chars = 0
        truncated = False
        for start, end in merged:
            snippet = "\n".join(content_lines[start - 1:end])
            block_text = f"L{start}-{end}:\n{snippet}"
            if total_chars + len(block_text) > max_chars_per_file:
                truncated = True
                break
            snippet_parts.append(block_text)
            total_chars += len(block_text)
        body = "\n...\n".join(snippet_parts)
        if truncated:
            body += "\n... (remaining matches truncated)"
        blocks.append(f"=== {path} (relevant snippets) ===\n{body}")
    return "\n\n".join(blocks)


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    ranges = sorted(ranges)
    merged = [ranges[0]]
    for start, end in ranges[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end + 1:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged
